# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""ADR-0259: a large file that a link alone keeps from being reused is said so, where evidence is registered or its verification is asked about."""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from atoami.cli import main
from atoami.core import file_stamp, integrity
from atoami.core.case import ArtifactEntry, sha256_for_artifact, verify_artifact_integrity
from atoami.core.integrity import artifact_files, link_reuse_warning
from atoami.vocabulary import ArtifactType
from tests.synthetic_image import build_disk_image
from tests.test_extract_command import CASE_ID, HOST_ID, _extract_argv, _prepare_case

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="a reusable verification exists only on Linux")

LARGE = 4096
CODE = "W_VERIFY_REUSE_BLOCKED_BY_LINK"


@pytest.fixture(autouse=True)
def small_threshold_and_local_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_stamp, "REUSE_MIN_BYTES", LARGE)
    monkeypatch.setattr(file_stamp, "storage_of", lambda _path, _mounts=None: "ext4")


def _linked_directory(tmp_path: Path) -> Path:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    return link


def _file(path: Path, size: int = LARGE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def _new_case(tmp_path: Path) -> list[str]:
    where = ["--case-id", CASE_ID, "--cases-dir", str(tmp_path / "cases")]
    assert main(["create-case", *where]) == 0
    assert main(["add-host", *where, "--host-id", HOST_ID, "--os", "windows"]) == 0
    return [*where, "--host-id", HOST_ID]


def _rows(capsys: pytest.CaptureFixture[str], where: list[str]) -> list[dict]:
    capsys.readouterr()
    assert main(["verify-artifact", *where[:4]]) == 0
    return json.loads(capsys.readouterr().out)["results"]


def test_a_large_file_reached_through_a_link_is_named_with_its_real_path(tmp_path):
    linked = _linked_directory(tmp_path)
    behind_directory = _file(linked / "memory.raw")
    itself = tmp_path / "itself.raw"
    itself.symlink_to(behind_directory.resolve())

    for path in (behind_directory, itself):
        warning = link_reuse_warning([path])
        assert warning is not None
        assert warning.startswith(f"{CODE}: {path} ")
        assert str(tmp_path / "real" / "memory.raw") in warning


def test_nothing_is_said_where_the_link_is_not_what_prevents_reuse(tmp_path, monkeypatch):
    linked = _linked_directory(tmp_path)
    small = _file(linked / "small.raw", LARGE - 1)
    plain = _file(tmp_path / "plain.raw")

    assert link_reuse_warning([small, plain]) is None
    large = _file(linked / "large.raw")
    monkeypatch.setattr(file_stamp, "storage_of", lambda _path, _mounts=None: None)
    assert link_reuse_warning([large]) is None


def test_a_directory_gets_one_warning_whether_it_or_a_file_in_it_is_linked(tmp_path):
    linked = _linked_directory(tmp_path)
    _file(linked / "a.raw")
    _file(linked / "b.raw")
    plain = tmp_path / "plain"
    target = _file(tmp_path / "elsewhere.raw")
    plain.mkdir()
    (plain / "linked.raw").symlink_to(target)

    for root in (linked, plain):
        assert str(link_reuse_warning(artifact_files(root))).count(CODE) == 1


def test_add_and_verify_say_it_without_changing_their_outcome(tmp_path, capsys):
    where = _new_case(tmp_path)
    linked = _linked_directory(tmp_path)
    _file(linked / "mem" / "memory.raw")
    _file(tmp_path / "plain" / "memory.raw")
    capsys.readouterr()

    assert main(["add-artifact", *where, "--type", "memory_dir", "--path", str(linked / "mem")]) == 0
    assert capsys.readouterr().err.count(CODE) == 1
    assert main(["add-artifact", *where, "--type", "memory_dir", "--path", str(tmp_path / "plain")]) == 0
    assert CODE not in capsys.readouterr().err

    first, second = _rows(capsys, where)
    assert first["status"] == second["status"] == "verified_now"
    assert first["warnings"][0].startswith(CODE)
    assert "warnings" not in second


def test_replace_says_it_in_the_preview_and_in_the_run(tmp_path, capsys):
    where = _new_case(tmp_path)
    linked = _linked_directory(tmp_path)
    _file(linked / "mem" / "memory.raw")
    _file(tmp_path / "plain" / "memory.raw")
    assert main(["add-artifact", *where, "--type", "memory_dir", "--path", str(tmp_path / "plain")]) == 0
    replace = ["replace-artifact", *where, "--artifact-id", "memory_dir-001", "--path", str(linked / "mem")]
    capsys.readouterr()

    assert main([*replace, "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["warnings"][0].startswith(CODE)
    assert main([*replace, "--confirm"]) == 0
    assert CODE in capsys.readouterr().err


def test_extract_says_it_of_its_source_image(tmp_path, capsys):
    linked = _linked_directory(tmp_path)
    cases_dir, _ = _prepare_case(linked, build_disk_image())
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--dry-run")) == 0
    out, err = capsys.readouterr()
    assert any(warning.startswith(CODE) for warning in json.loads(out)["warnings"])
    assert CODE in err
    assert main(_extract_argv(cases_dir)) == 0
    assert CODE in capsys.readouterr().err

    with sqlite3.connect(cases_dir / CASE_ID / "operations_log.sqlite") as connection:
        (details,) = connection.execute("SELECT details FROM operation_entries WHERE event_type = 'artifact_extract'").fetchone()
    assert any(warning.startswith(CODE) for warning in json.loads(details)["warnings"])
    (manifest,) = (cases_dir / CASE_ID).glob(f"{HOST_ID}/**/extract_manifest.json")
    assert CODE not in manifest.read_text(encoding="utf-8")


def test_a_listing_that_fails_for_the_warning_leaves_the_registration_as_it_succeeded(tmp_path, monkeypatch, capsys):
    where = _new_case(tmp_path)
    linked = _linked_directory(tmp_path)
    _file(linked / "mem" / "memory.raw")

    real = integrity.list_tree

    def unreadable(root: Path, *, strict: bool = False, check: object = None) -> object:
        if not strict:  # the listing only the warning asks for; the registration's own walk is the strict one
            msg = "EIO"
            raise OSError(msg)
        return real(root, strict=strict, check=check)  # type: ignore[arg-type]

    monkeypatch.setattr(integrity, "list_tree", unreadable)
    capsys.readouterr()

    assert main(["add-artifact", *where, "--type", "memory_dir", "--path", str(linked / "mem")]) == 0
    assert CODE not in capsys.readouterr().err


def test_a_verification_looks_for_links_only_when_asked_to(tmp_path):
    linked = _linked_directory(tmp_path)
    path = _file(linked / "memory.raw")
    artifact = ArtifactEntry(
        artifact_id="memory_dir-001",
        type=ArtifactType.MEMORY_DIR,
        path=linked,
        sha256=sha256_for_artifact(linked, ArtifactType.MEMORY_DIR),
        registered_at=datetime.now(UTC),
    )

    assert verify_artifact_integrity(artifact, tmp_path / "case", HOST_ID).link_warning is None
    assert str(path) in str(verify_artifact_integrity(artifact, tmp_path / "case", HOST_ID, warn_link=True).link_warning)
