# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""ADR-0255: a file carried forward by an extraction keeps its recorded hash while its verification stands, and is hashed once per run."""

from __future__ import annotations

import errno
import json
import os
import sqlite3
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from atoami.cli import main
from atoami.core import file_stamp, integrity
from atoami.extract import publication
from atoami.extract.extractor import ExtractError
from atoami.extract.tree_hashes import TreeHashes
from tests.synthetic_image import WINDOWS_VOLUME_FILES, build_disk_image, build_tar_filesystem
from tests.test_extract_command import CASE_ID, HOST_ID, _extract_argv, _prepare_case

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="a reusable verification exists only on Linux")

LARGE = 4096
BIG = "/Windows/big.bin"
SMALL = "/Windows/System32/config/SAM"


@pytest.fixture(autouse=True)
def small_threshold_and_local_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_stamp, "REUSE_MIN_BYTES", LARGE)
    monkeypatch.setattr(file_stamp, "storage_of", lambda _path, _mounts=None: "ext4")


@pytest.fixture
def hashed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The names of the files whose bytes are read to hash them."""
    names: list[str] = []
    real = integrity.sha256_of_file

    def spy(path: Path, check: object = None) -> str:
        names.append(path.name)
        return real(path, check)  # type: ignore[arg-type]

    monkeypatch.setattr(integrity, "sha256_of_file", spy)
    return names


def _case(tmp_path: Path) -> Path:
    files = {**WINDOWS_VOLUME_FILES, "Windows/big.bin": b"B" * (LARGE * 2)}
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image(build_tar_filesystem(files)))
    return cases_dir


def _run(cases_dir: Path, *paths: str) -> None:
    argv = [arg for path in paths for arg in ("--path", path)]
    assert main(_extract_argv(cases_dir, *argv, "--partition", "p2")) == 0


def _reused(cases_dir: Path) -> dict[str, object] | None:
    with sqlite3.connect(cases_dir / CASE_ID / "operations_log.sqlite") as connection:
        rows = connection.execute("SELECT details FROM operation_entries WHERE event_type = 'artifact_extract' ORDER BY id").fetchall()
    return json.loads(rows[-1][0]).get("reused_hashes")


def _big(cases_dir: Path) -> Path:
    return cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2" / "file_collection" / "Windows" / "big.bin"


def test_a_large_file_carried_forward_is_not_read_again(tmp_path, hashed):
    cases_dir = _case(tmp_path)
    _run(cases_dir, BIG)
    first = hashed.count("big.bin")
    hashed.clear()

    _run(cases_dir, SMALL)

    assert first >= 1
    assert "big.bin" not in hashed
    reused = _reused(cases_dir)
    assert reused is not None
    assert reused["files"] == 1
    assert reused["bytes"] == LARGE * 2


def test_every_file_is_read_once_per_run_for_all_the_records_that_need_it(tmp_path, hashed):
    cases_dir = _case(tmp_path)

    _run(cases_dir, BIG)

    assert hashed.count("big.bin") == 1


def test_the_time_of_the_last_whole_hash_is_not_extended_by_reuse(tmp_path, hashed):
    cases_dir = _case(tmp_path)
    _run(cases_dir, BIG)
    _run(cases_dir, SMALL)
    second = _reused(cases_dir)
    hashed.clear()

    _run(cases_dir, "/Windows/System32/config/SOFTWARE")

    third = _reused(cases_dir)
    assert "big.bin" not in hashed
    assert second is not None
    assert third is not None
    assert third["oldest_verified_at"] == second["oldest_verified_at"]


def test_a_file_whose_attributes_changed_is_read_again(tmp_path, hashed):
    cases_dir = _case(tmp_path)
    _run(cases_dir, BIG)
    hashed.clear()
    big = _big(cases_dir)
    os.utime(big, ns=(big.stat().st_atime_ns, big.stat().st_mtime_ns + 1_000_000_000))

    _run(cases_dir, SMALL)

    assert hashed.count("big.bin") == 1
    assert _reused(cases_dir) is None


def test_an_expired_verification_is_read_again(tmp_path, hashed, monkeypatch):
    cases_dir = _case(tmp_path)
    _run(cases_dir, BIG)
    hashed.clear()
    monkeypatch.setattr(file_stamp, "REUSE_MAX_AGE", timedelta(0))

    _run(cases_dir, SMALL)

    assert hashed.count("big.bin") == 1
    assert _reused(cases_dir) is None


def test_a_copied_file_has_no_verification_to_carry(tmp_path, hashed, monkeypatch):
    cases_dir = _case(tmp_path)
    _run(cases_dir, BIG)
    hashed.clear()

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr(publication.os, "link", refuse)
    _run(cases_dir, SMALL)

    assert hashed.count("big.bin") == 1
    assert _reused(cases_dir) is None


def test_a_file_extracted_again_is_always_read(tmp_path, hashed):
    cases_dir = _case(tmp_path)
    _run(cases_dir, BIG)
    hashed.clear()

    _run(cases_dir, BIG, SMALL)

    assert hashed.count("big.bin") == 1
    assert _reused(cases_dir) is None


def test_the_recorded_hashes_still_fold_to_the_published_tree(tmp_path):
    """Reusing a hash records the same tree hash a full read does: the next manifest load verifies it."""
    cases_dir = _case(tmp_path)
    _run(cases_dir, BIG)
    _run(cases_dir, SMALL)

    assert main(["verify-artifact", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0


def test_a_failed_extraction_still_says_which_hashes_it_took_from_records(tmp_path, monkeypatch):
    cases_dir = _case(tmp_path)
    _run(cases_dir, BIG)

    def refuse(*_args: object, **_kwargs: object) -> None:
        error = "E_EXTRACT_IO_FAILED: injected publish failure"
        raise ExtractError(error)

    monkeypatch.setattr(publication, "_publish_staging", refuse)
    assert main(_extract_argv(cases_dir, "--path", SMALL, "--partition", "p2")) == 1

    with sqlite3.connect(cases_dir / CASE_ID / "operations_log.sqlite") as connection:
        rows = connection.execute(
            "SELECT details FROM operation_entries WHERE event_type = 'artifact_extract' AND result_status = 'failed'"
        ).fetchall()
    assert json.loads(rows[-1][0])["reused_hashes"]["files"] == 1


def _stamped_entry(path: Path) -> integrity.TreeEntry:
    stamp = file_stamp.stamp_of(path)
    assert stamp is not None
    return integrity.TreeEntry(path.name, "file", "0" * 64, stamp.size, file_stamp.Verified("2026-12-14T00:00:00.000000Z", stamp))


def test_only_a_linked_file_may_have_its_ctime_absorbed_after_publishing(tmp_path):
    """A file the publication did not touch keeps its record only when its stamp is exactly the recorded one."""
    linked, untouched = tmp_path / "linked", tmp_path / "untouched"
    for path in (linked, untouched):
        path.write_bytes(b"x" * (LARGE * 2))
    entries = [_stamped_entry(linked), _stamped_entry(untouched)]
    for path in (linked, untouched):
        path.chmod(0o600)  # moves ctime only
        path.chmod(0o644)
    hashes = TreeHashes()
    hashes.mark_linked(tmp_path, "linked", linked)

    by_name = {entry.path: entry for entry in publication._restamped(tmp_path, entries, hashes)}

    assert by_name["linked"].verified is not None
    assert by_name["linked"].verified.at == "2026-12-14T00:00:00.000000Z"
    assert by_name["untouched"].verified is None


def test_a_linked_name_that_was_replaced_by_another_file_gets_no_exception(tmp_path):
    """The mark is bound to the file that was linked: another file under the same name is not covered."""
    path = tmp_path / "file"
    path.write_bytes(b"x" * (LARGE * 2))
    hashes = TreeHashes()
    hashes.mark_linked(tmp_path, "file", path)
    other = tmp_path / "other"
    other.write_bytes(b"y" * (LARGE * 2))
    other.replace(path)  # the old file still exists when this one is made, so it cannot share its inode
    entry = _stamped_entry(path)
    path.chmod(0o600)
    path.chmod(0o644)

    (result,) = publication._restamped(tmp_path, [entry], hashes)

    assert result.verified is None


def test_a_name_this_run_wrote_again_is_forgotten_even_if_it_got_the_old_inode(tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"x" * (LARGE * 2))
    hashes = TreeHashes()
    hashes.mark_linked(tmp_path, "file", path)

    hashes.forget_link(tmp_path, "file")

    assert not hashes.was_linked(tmp_path, "file", path)


def test_a_kept_file_keeps_its_link_mark_and_a_written_one_loses_it(tmp_path):
    """A planned file that is kept (profile-owned holdover) was not written: its staged name is still the link."""
    from types import SimpleNamespace  # noqa: PLC0415

    volume = SimpleNamespace(partition_key="p2", index=2)
    kept = SimpleNamespace(relative_path="SYSTEM", reuse=True)
    written = SimpleNamespace(relative_path="SAM", reuse=False)
    artifact = SimpleNamespace(artifact_type="registry_dir", files=[kept, written])
    plan = SimpleNamespace(planned_artifacts=lambda: [(SimpleNamespace(volume=volume), artifact)])
    root = tmp_path / "root"
    base = publication.artifact_output_dir(root, volume, "registry_dir")
    base.mkdir(parents=True)
    for name in ("SYSTEM", "SAM"):
        (base / name).write_bytes(b"x" * LARGE)
    hashes = TreeHashes()
    for name in ("SYSTEM", "SAM"):
        hashes.mark_linked(base, name, base / name)

    publication._forget_links_of_written_files(plan, root, hashes)

    assert hashes.was_linked(base, "SYSTEM", base / "SYSTEM")
    assert not hashes.was_linked(base, "SAM", base / "SAM")
