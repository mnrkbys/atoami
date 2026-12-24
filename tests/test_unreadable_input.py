# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101, PLR0913
"""14.29: evidence that cannot be read is rejected with E_INPUT_UNREADABLE (docs/design/03「保存済みアーティファクトの完全性再検証」, ADR-0109).

A path is made unreadable by taking its permissions away. Where that has no effect (root, Windows) the read is made to
fail instead, at the same two places the hash reads: opening a file and listing a directory.
"""

from __future__ import annotations

import errno
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Self

import pytest

from atoami.cli import main
from atoami.core import integrity
from atoami.core.case import _sha256_for_path, load_case_manifest, verify_artifact_integrity
from atoami.core.integrity import list_tree
from tests.installed_tools import stub_tools_config
from tests.scandir_faults import fault_entries, raise_eio
from tests.synthetic_image import build_disk_image
from tests.unreadable_support import REAL_SCANDIR, permissions_work

if TYPE_CHECKING:
    from collections.abc import Callable

CASE_ID = "IR-UNREADABLE"
HOST_ID = "host-1"


def _case(tmp_path: Path) -> Path:
    cases_dir = tmp_path / "cases"
    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--os", "windows"]) == 0
    return cases_dir


def _add(cases_dir: Path, artifact_type: str, path: Path, artifact_id: str | None = None) -> int:
    command = [
        "add-artifact",
        "--case-id",
        CASE_ID,
        "--cases-dir",
        str(cases_dir),
        "--host-id",
        HOST_ID,
        "--type",
        artifact_type,
        "--path",
        str(path),
    ]
    if artifact_id is not None:
        command += ["--artifact-id", artifact_id]
    return main(command)


def _evtx_dir(tmp_path: Path, name: str = "evtx") -> Path:
    directory = tmp_path / "evidence" / name
    (directory / "sub").mkdir(parents=True)
    (directory / "a.evtx").write_bytes(b"AAA")
    (directory / "sub" / "b.evtx").write_bytes(b"BBB")
    return directory


def _state(cases_dir: Path) -> dict[str, bytes]:
    """Everything under the case that a rejected command must leave as it was (case.yaml, integrity tables, results)."""
    case_dir = cases_dir / CASE_ID
    # The operations log records the rejected command itself, so it is not part of "nothing changed".
    return {
        path.relative_to(case_dir).as_posix(): path.read_bytes()
        for path in sorted(case_dir.rglob("*"))
        if path.is_file() and not path.name.startswith("operations_log.sqlite")
    }


def _assert_rejected(capsys: pytest.CaptureFixture[str], unreadable: Path) -> None:
    err = capsys.readouterr().err
    assert f"ERROR: E_INPUT_UNREADABLE: cannot read {unreadable}: " in err
    assert "Permission denied" in err
    assert "Traceback" not in err


def test_add_artifact_rejects_a_file_in_the_directory_that_cannot_be_read(
    tmp_path: Path, deny: Callable[[Path], Callable[[], None]], capsys: pytest.CaptureFixture[str]
) -> None:
    """UNR-001: the message names the file and the OS's reason, there is no traceback, and the case is untouched."""
    cases_dir = _case(tmp_path)
    directory = _evtx_dir(tmp_path)
    deny(directory / "sub" / "b.evtx")
    before = _state(cases_dir)
    capsys.readouterr()

    assert _add(cases_dir, "evtx_dir", directory) == 1

    _assert_rejected(capsys, directory / "sub" / "b.evtx")
    assert _state(cases_dir) == before
    assert load_case_manifest(cases_dir / CASE_ID / "case.yaml").hosts[0].artifacts == []


def test_add_artifact_rejects_a_subdirectory_that_cannot_be_listed(
    tmp_path: Path, deny: Callable[[Path], Callable[[], None]], capsys: pytest.CaptureFixture[str]
) -> None:
    """UNR-002: the directory is not registered with a hash that leaves out what is inside the subdirectory."""
    cases_dir = _case(tmp_path)
    directory = _evtx_dir(tmp_path)
    deny(directory / "sub")
    before = _state(cases_dir)
    capsys.readouterr()

    assert _add(cases_dir, "evtx_dir", directory) == 1

    _assert_rejected(capsys, directory / "sub")
    assert _state(cases_dir) == before


def test_add_artifact_rejects_a_single_file_that_cannot_be_read(
    tmp_path: Path, deny: Callable[[Path], Callable[[], None]], capsys: pytest.CaptureFixture[str]
) -> None:
    """UNR-003."""
    cases_dir = _case(tmp_path)
    hive = tmp_path / "evidence" / "SYSTEM"
    hive.parent.mkdir(parents=True)
    hive.write_bytes(b"regf" + bytes(100))
    deny(hive)
    before = _state(cases_dir)
    capsys.readouterr()

    assert _add(cases_dir, "registry_hive", hive) == 1

    _assert_rejected(capsys, hive)
    assert _state(cases_dir) == before


def test_replace_artifact_rejects_new_input_that_cannot_be_read_and_keeps_the_old_definition(
    tmp_path: Path, deny: Callable[[Path], Callable[[], None]], capsys: pytest.CaptureFixture[str]
) -> None:
    """UNR-004: the old definition and its results stay."""
    cases_dir = _case(tmp_path)
    old = _evtx_dir(tmp_path, "old")
    assert _add(cases_dir, "evtx_dir", old, "evtx-001") == 0
    result = cases_dir / CASE_ID / HOST_ID / "evtx-001" / "event_timeline" / "normalized.sqlite"
    result.parent.mkdir(parents=True)
    result.write_bytes(b"results of the old input")
    new = _evtx_dir(tmp_path, "new")
    deny(new / "a.evtx")
    before = _state(cases_dir)
    capsys.readouterr()

    rc = main(
        [
            "replace-artifact",
            "--case-id",
            CASE_ID,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            HOST_ID,
            "--artifact-id",
            "evtx-001",
            "--path",
            str(new),
            "--confirm",
        ],
    )

    assert rc == 1
    _assert_rejected(capsys, new / "a.evtx")
    assert _state(cases_dir) == before
    assert result.is_file()


@pytest.mark.parametrize("what", ["file", "subdirectory"])
def test_run_stops_before_any_task_when_registered_evidence_became_unreadable_and_goes_on_once_it_is_readable(
    tmp_path: Path, deny: Callable[[Path], Callable[[], None]], capsys: pytest.CaptureFixture[str], what: str
) -> None:
    """UNR-005: E_INPUT_UNREADABLE, not a mismatch; with the access restored the hash is what was recorded."""
    cases_dir = _case(tmp_path)
    directory = _evtx_dir(tmp_path)
    assert _add(cases_dir, "evtx_dir", directory, "evtx-001") == 0
    target = directory / "sub" / "b.evtx" if what == "file" else directory / "sub"
    restore = deny(target)
    capsys.readouterr()

    rc = main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--tools-config", str(stub_tools_config(tmp_path))])

    assert rc == 1
    _assert_rejected(capsys, target)
    assert not (cases_dir / CASE_ID / HOST_ID / "evtx-001").exists(), "a task started"
    restore()
    manifest = load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir)
    verify_artifact_integrity(manifest.hosts[0].artifacts[0], cases_dir / CASE_ID, HOST_ID)


def test_extract_rejects_a_source_image_that_cannot_be_read_before_extracting(
    tmp_path: Path, deny: Callable[[Path], Callable[[], None]], capsys: pytest.CaptureFixture[str]
) -> None:
    """UNR-006."""
    cases_dir = _case(tmp_path)
    image = tmp_path / "evidence" / "disk.raw"
    image.parent.mkdir(parents=True)
    image.write_bytes(build_disk_image())
    assert _add(cases_dir, "disk_image", image) == 0
    deny(image)
    before = _state(cases_dir)
    capsys.readouterr()

    rc = main(
        [
            "extract",
            "--case-id",
            CASE_ID,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            HOST_ID,
            "--artifact-id",
            "disk_image-001",
            "--profiles-dir",
            str(Path("config/extract_profiles")),
        ],
    )

    assert rc == 1
    _assert_rejected(capsys, image)
    assert _state(cases_dir) == before


def test_a_read_that_fails_for_lack_of_space_stays_a_full_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """UNR-007: ENOSPC is not an unreadable input."""
    cases_dir = _case(tmp_path)
    directory = _evtx_dir(tmp_path)

    def _no_space(path: Path, _check: object = None) -> str:
        raise OSError(errno.ENOSPC, "No space left on device", str(path))

    monkeypatch.setattr(integrity, "sha256_of_file", _no_space)
    capsys.readouterr()

    assert _add(cases_dir, "evtx_dir", directory) == 1

    err = capsys.readouterr().err
    assert "E_DISK_FULL" in err
    assert "E_INPUT_UNREADABLE" not in err


# --- the walk the MCP evidence reads share keeps skipping what it cannot list (chapter 12) -------------------------------


@pytest.mark.skipif(not permissions_work(), reason="needs a directory that really cannot be listed; permissions do not bind root or Windows")
def test_the_lenient_walk_is_unchanged_for_the_evidence_reads(tmp_path: Path) -> None:
    """``list_tree`` and ``_sha256_for_path(strict=False)`` are what MCP calls; only the hash path is strict."""
    directory = _evtx_dir(tmp_path)
    readable = _sha256_for_path(directory, strict=False)
    (directory / "sub").chmod(0)
    try:
        assert "sub" in [path for path, _kind in list_tree(directory)]
        assert _sha256_for_path(directory, strict=False) != readable  # the contents of sub are left out, as before
        with pytest.raises(ValueError, match="^E_INPUT_UNREADABLE"):
            _sha256_for_path(directory)
        with pytest.raises(ValueError, match="^E_INPUT_UNREADABLE"):
            list_tree(directory, strict=True)
    finally:
        (directory / "sub").chmod(0o755)


# --- a read that opens and then fails, and metadata that cannot be read -------------------------------------------------


class _FailsWhileListing:
    """A directory listing that opens fine and then fails with an I/O error when read."""

    def __init__(self, entries: object) -> None:
        self._entries = entries

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self._entries.close()  # type: ignore[attr-defined]

    def __iter__(self) -> Self:
        return self

    def __next__(self) -> object:
        raise OSError(errno.EIO, "Input/output error")

    def close(self) -> None:
        self._entries.close()  # type: ignore[attr-defined]


def test_a_listing_that_fails_part_way_is_not_taken_for_a_complete_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Opening the directory proves nothing: an I/O error while its entries are read has to reject the walk, not shorten it."""
    directory = _evtx_dir(tmp_path)
    target = str(directory / "sub")

    def scandir(path: object = ".") -> object:
        entries = REAL_SCANDIR(path)  # type: ignore[arg-type]
        return _FailsWhileListing(entries) if str(path) == target else entries

    monkeypatch.setattr(os, "scandir", scandir)

    with pytest.raises(ValueError, match=rf"^E_INPUT_UNREADABLE: cannot read {re.escape(str(target))}: Input/output error"):
        integrity.scan_tree(directory)


def test_a_file_whose_size_cannot_be_read_after_it_was_hashed_is_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The size is read from the file after its hash, and it is part of reading the file."""
    directory = _evtx_dir(tmp_path)
    target = directory / "a.evtx"
    real_stat = Path.stat
    hashed: list[str] = []
    real_hash = integrity.sha256_of_file

    def hashing(path: Path, check: Callable[[], None] | None = None) -> str:
        hashed.append(str(path))
        return real_hash(path, check)

    def stat(self: Path, *args: object, **kwargs: object) -> os.stat_result:
        if self == target and hashed:
            raise OSError(errno.EIO, "Input/output error", str(self))
        return real_stat(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(integrity, "sha256_of_file", hashing)
    monkeypatch.setattr(Path, "stat", stat)

    with pytest.raises(ValueError, match=rf"^E_INPUT_UNREADABLE: cannot read {re.escape(str(target))}: Input/output error"):
        integrity.scan_tree(directory)


@pytest.mark.parametrize("which", ["root", "entry"])
def test_what_a_path_is_cannot_be_asked_without_being_able_to_read_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, which: str) -> None:
    """Classifying the artifact's own path, or an entry of it, fails as unreadable and not as a raw OSError."""
    directory = _evtx_dir(tmp_path)
    target = directory if which == "root" else directory / "a.evtx"
    real_is_file = Path.is_file

    def is_file(self: Path, *args: object, **kwargs: object) -> bool:
        if self == target:
            raise OSError(errno.EIO, "Input/output error", str(self))
        return real_is_file(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "is_file", is_file)
    if which == "entry":  # the listing is asked first; when it cannot answer, the path is asked
        fault_entries(monkeypatch, {target: {"is_file": raise_eio}})

    with pytest.raises(ValueError, match=rf"^E_INPUT_UNREADABLE: cannot read {re.escape(str(target))}: Input/output error"):
        _sha256_for_path(directory)


def test_a_missing_path_is_still_not_found_and_not_unreadable(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="^E_INPUT_NOT_FOUND"):
        _sha256_for_path(tmp_path / "absent")


# --- the operations' own first look at the evidence ---------------------------------------------------------------------


def _fail_stat_of(monkeypatch: pytest.MonkeyPatch, target: Path) -> Callable[[], None]:
    """From now on ``Path.stat`` of ``target`` fails with an I/O error; returns the function that lets it work again."""
    real_stat = Path.stat
    failing = {"on": True}

    def stat(self: Path, *args: object, **kwargs: object) -> os.stat_result:
        if failing["on"] and self == target:
            raise OSError(errno.EIO, "Input/output error", str(self))
        return real_stat(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "stat", stat)

    def lift() -> None:
        failing["on"] = False

    return lift


def test_add_artifact_rejects_evidence_whose_existence_cannot_be_examined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The first look at the path is part of reading it: an I/O error there is E_INPUT_UNREADABLE, not a traceback and not "not found"."""
    cases_dir = _case(tmp_path)
    directory = _evtx_dir(tmp_path)
    _fail_stat_of(monkeypatch, directory)
    before = _state(cases_dir)
    capsys.readouterr()

    assert _add(cases_dir, "evtx_dir", directory) == 1

    err = capsys.readouterr().err
    assert f"ERROR: E_INPUT_UNREADABLE: cannot read {directory}: Input/output error" in err
    assert "Traceback" not in err
    assert "E_INPUT_NOT_FOUND" not in err
    assert _state(cases_dir) == before


def test_replace_artifact_rejects_new_input_whose_existence_cannot_be_examined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cases_dir = _case(tmp_path)
    assert _add(cases_dir, "evtx_dir", _evtx_dir(tmp_path, "old"), "evtx-001") == 0
    new = _evtx_dir(tmp_path, "new")
    _fail_stat_of(monkeypatch, new)
    before = _state(cases_dir)
    capsys.readouterr()

    rc = main(
        [
            "replace-artifact",
            "--case-id",
            CASE_ID,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            HOST_ID,
            "--artifact-id",
            "evtx-001",
            "--path",
            str(new),
            "--confirm",
        ],
    )

    assert rc == 1
    err = capsys.readouterr().err
    assert f"ERROR: E_INPUT_UNREADABLE: cannot read {new}: Input/output error" in err
    assert "Traceback" not in err
    assert _state(cases_dir) == before


def test_run_and_the_integrity_check_reject_registered_evidence_whose_existence_cannot_be_examined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """After registration the artifact's root cannot be examined: nothing starts, and once it can be, the hash is what was recorded."""
    cases_dir = _case(tmp_path)
    directory = _evtx_dir(tmp_path)
    assert _add(cases_dir, "evtx_dir", directory, "evtx-001") == 0
    manifest = load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir)
    artifact = manifest.hosts[0].artifacts[0]
    restore = _fail_stat_of(monkeypatch, directory)
    capsys.readouterr()

    with pytest.raises(ValueError, match=rf"^E_INPUT_UNREADABLE: cannot read {re.escape(str(directory))}: Input/output error"):
        verify_artifact_integrity(artifact, cases_dir / CASE_ID, HOST_ID)
    assert main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 1

    err = capsys.readouterr().err
    assert f"E_INPUT_UNREADABLE: cannot read {directory}: Input/output error" in err
    assert "Traceback" not in err
    assert not (cases_dir / CASE_ID / HOST_ID / "evtx-001").exists(), "a task started"
    restore()
    verify_artifact_integrity(artifact, cases_dir / CASE_ID, HOST_ID)
