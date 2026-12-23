# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Hives a registry tool cannot parse, detected before the tool runs.

RECmd and AmcacheParser abort a dirty hive whose transaction logs are absent, at
exit code 0 and with no output, so the pipeline used to report the same zero
records for "this hive was unreadable" and "this host has no such evidence"
(docs/design/14, the registry runner warning codes).
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

import pytest

from atoami.runners.registry.hive_state import (
    E_DIRTY_HIVE_NO_LOGS,
    W_DIRTY_HIVE_NO_LOGS,
    hive_logs,
    iter_hives,
    named_input,
    require_parsable_hives,
    tool_input,
    transaction_logs,
)

#: Creating a symbolic link needs a privilege on Windows, where the links are not made anyway.
needs_symlinks = pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need a privilege on Windows")


def _write_hive(path: Path, *, primary: int, secondary: int) -> Path:
    """Write a file with a registry hive header carrying the given sequence numbers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"regf" + struct.pack("<II", primary, secondary) + bytes(500))
    return path


def _clean_hive(path: Path) -> Path:
    return _write_hive(path, primary=42, secondary=42)


def _dirty_hive(path: Path) -> Path:
    """A hive whose newest changes are still in its transaction logs."""
    return _write_hive(path, primary=42, secondary=41)


def test_a_clean_hive_needs_no_transaction_logs(tmp_path: Path) -> None:
    """Nothing is pending, so the tool parses the hive as it stands."""
    warnings: list[str] = []

    require_parsable_hives(_clean_hive(tmp_path / "SYSTEM"), warnings=warnings)

    assert warnings == []


def test_a_dirty_hive_with_its_logs_is_not_reported(tmp_path: Path) -> None:
    """The tool replays the logs, so this is the healthy case and must stay quiet."""
    hive = _dirty_hive(tmp_path / "SYSTEM")
    (tmp_path / "SYSTEM.LOG1").write_bytes(b"regf")
    warnings: list[str] = []

    require_parsable_hives(hive, warnings=warnings, with_logs=True)

    assert warnings == []


def test_a_dirty_hive_without_logs_is_reported(tmp_path: Path) -> None:
    hive = _dirty_hive(tmp_path / "amcache" / "Amcache.hve")
    warnings: list[str] = []

    with pytest.raises(ValueError, match=E_DIRTY_HIVE_NO_LOGS):
        require_parsable_hives(hive, warnings=warnings, with_logs=True)

    assert warnings == [f"{W_DIRTY_HIVE_NO_LOGS}: Amcache.hve is dirty and has no .LOG1/.LOG2 beside it"]


def test_log_matching_ignores_case(tmp_path: Path) -> None:
    """Collection kits vary the spelling, and so does the tools' own matching."""
    hive = _dirty_hive(tmp_path / "SYSTEM")
    (tmp_path / "system.log2").write_bytes(b"regf")
    warnings: list[str] = []

    require_parsable_hives(hive, warnings=warnings, with_logs=True)

    assert warnings == []


def test_a_partly_unusable_directory_warns_and_continues(tmp_path: Path) -> None:
    """The hives that can still be read carry evidence, so the run has to go ahead."""
    registry_dir = tmp_path / "registry_dir"
    _clean_hive(registry_dir / "SAM")
    _dirty_hive(registry_dir / "SYSTEM")
    _dirty_hive(registry_dir / "john" / "NTUSER.DAT")
    warnings: list[str] = []

    require_parsable_hives(registry_dir, warnings=warnings)

    # Per-user hives all share one file name, so the warning names the path inside
    # the artifact rather than the file alone.
    assert sorted(warnings) == [
        f"{W_DIRTY_HIVE_NO_LOGS}: SYSTEM is dirty and has no .LOG1/.LOG2 beside it",
        f"{W_DIRTY_HIVE_NO_LOGS}: john/NTUSER.DAT is dirty and has no .LOG1/.LOG2 beside it",
    ]


def test_a_directory_of_only_unusable_hives_fails(tmp_path: Path) -> None:
    """Zero records would otherwise be indistinguishable from a host with no registry."""
    registry_dir = tmp_path / "registry_dir"
    _dirty_hive(registry_dir / "SYSTEM")
    _dirty_hive(registry_dir / "SOFTWARE")
    warnings: list[str] = []

    with pytest.raises(ValueError, match=E_DIRTY_HIVE_NO_LOGS) as failure:
        require_parsable_hives(registry_dir, warnings=warnings)

    assert "SOFTWARE" in str(failure.value)
    assert "SYSTEM" in str(failure.value)
    assert len(warnings) == 2


def test_transaction_logs_are_not_counted_as_hives(tmp_path: Path) -> None:
    """A log carries the "regf" signature too, and is dirty by nature.

    Counting them as hives would warn about every log beside a clean hive, and would
    make a directory of clean hives look partly unusable.
    """
    registry_dir = tmp_path / "registry_dir"
    _clean_hive(registry_dir / "SYSTEM")
    _dirty_hive(registry_dir / "SYSTEM.LOG1")
    _dirty_hive(registry_dir / "SYSTEM.LOG2")
    warnings: list[str] = []

    require_parsable_hives(registry_dir, warnings=warnings)

    assert [hive.name for hive in iter_hives(registry_dir)] == ["SYSTEM"]
    assert warnings == []


def test_files_that_are_not_hives_are_ignored(tmp_path: Path) -> None:
    """An artifact directory holds whatever the collection put there."""
    registry_dir = tmp_path / "registry_dir"
    registry_dir.mkdir()
    (registry_dir / "collection.log").write_text("not a hive", encoding="utf-8")
    warnings: list[str] = []

    require_parsable_hives(registry_dir, warnings=warnings)

    assert list(iter_hives(registry_dir)) == []
    assert warnings == []


# ---------------------------------------------------------------------------
# The logs the tools are handed: the same ones the check above counted
# ---------------------------------------------------------------------------


def test_logs_are_keyed_by_the_name_the_tools_look_for(tmp_path: Path) -> None:
    """Windows writes NTUSER.DAT's logs in lower case; the tools look for ``<hive>.LOG1``."""
    hive = _dirty_hive(tmp_path / "NTUSER.DAT")
    (tmp_path / "ntuser.dat.LOG1").write_bytes(b"regf")
    (tmp_path / "NTUSER.DAT.log2").write_bytes(b"regf")

    assert transaction_logs(hive) == {"NTUSER.DAT.LOG1": tmp_path / "ntuser.dat.LOG1", "NTUSER.DAT.LOG2": tmp_path / "NTUSER.DAT.log2"}


def test_of_two_spellings_the_one_the_tools_find_is_taken(tmp_path: Path) -> None:
    hive = _dirty_hive(tmp_path / "NTUSER.DAT")
    (tmp_path / "ntuser.dat.LOG1").write_bytes(b"regf")
    (tmp_path / "NTUSER.DAT.LOG1").write_bytes(b"regf")

    assert transaction_logs(hive) == {"NTUSER.DAT.LOG1": tmp_path / "NTUSER.DAT.LOG1"}


def test_a_directory_is_handed_over_as_it_is_whatever_the_spelling_of_its_logs(tmp_path: Path) -> None:
    """The 2026.10 tools find the logs in any case (ADR-0107), so no link or temporary directory stands between them and the artifact."""
    registry_dir = tmp_path / "registry_dir"
    _dirty_hive(registry_dir / "SYSTEM")
    (registry_dir / "SYSTEM.LOG1").write_bytes(b"regf")
    _dirty_hive(registry_dir / "users" / "NTUSER.DAT")
    (registry_dir / "users" / "ntuser.dat.LOG1").write_bytes(b"regf")
    (registry_dir / "users" / "ntuser.dat.LOG2").write_bytes(b"regf")
    before = sorted(path.relative_to(registry_dir).as_posix() for path in registry_dir.rglob("*"))

    with tool_input(registry_dir) as (handed, linked):
        assert handed == registry_dir
        assert linked == {}

    assert sorted(path.relative_to(registry_dir).as_posix() for path in registry_dir.rglob("*")) == before


def test_a_single_hive_of_a_directory_artifact_is_handed_over_as_it_is(tmp_path: Path) -> None:
    """AmcacheParser is given the hive found inside an amcache_dir: the logs beside it belong to that directory, so it is not moved."""
    hive = _dirty_hive(tmp_path / "amcache_dir" / "Amcache.hve")
    (tmp_path / "amcache_dir" / "amcache.hve.LOG1").write_bytes(b"regf")

    with tool_input(hive, with_logs=True) as (handed, linked):
        assert handed == hive
        assert linked == {}


def test_a_single_hive_is_its_whole_input_so_a_log_beside_it_is_not_counted(tmp_path: Path) -> None:
    """A registry_hive is one file (ADR-0043): logs that merely sit beside it are not part of it, and the message says where to put them."""
    hive = _dirty_hive(tmp_path / "SYSTEM")
    (tmp_path / "SYSTEM.LOG1").write_bytes(b"regf")
    warnings: list[str] = []

    with pytest.raises(ValueError, match=E_DIRTY_HIVE_NO_LOGS) as caught:
        require_parsable_hives(hive, warnings=warnings)

    assert "register a directory artifact (registry_dir) holding the hive and its .LOG1/.LOG2" in str(caught.value)
    assert warnings == [
        f"{W_DIRTY_HIVE_NO_LOGS}: SYSTEM is dirty and has no .LOG1/.LOG2 beside it (a single hive file is read without its transaction logs; register a directory artifact (registry_dir) holding the hive and its .LOG1/.LOG2)"
    ]


@needs_symlinks
def test_a_single_hive_is_handed_over_alone(tmp_path: Path) -> None:
    """The tool looks for logs beside the hive it is given, so it is given a directory holding the hive and nothing else (F-0055)."""
    hive = _dirty_hive(tmp_path / "evidence" / "SYSTEM")
    (tmp_path / "evidence" / "SYSTEM.LOG1").write_bytes(b"regf")
    (tmp_path / "evidence" / "other.txt").write_bytes(b"x")

    with tool_input(hive) as (handed, linked):
        assert handed.name == "SYSTEM"
        assert handed.resolve() == hive.resolve()
        assert [entry.name for entry in handed.parent.iterdir()] == ["SYSTEM"]
        assert linked == {str(handed): hive}
    assert not handed.exists()


def test_a_single_hive_is_copied_where_links_cannot_be_made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hive = _clean_hive(tmp_path / "evidence" / "SYSTEM")

    def refuse(self: Path, target: object, target_is_directory: bool = False) -> None:  # noqa: FBT001, FBT002, ARG001 -- mirrors Path.symlink_to
        raise OSError("symbolic links are not permitted")  # noqa: EM101, TRY003

    monkeypatch.setattr(Path, "symlink_to", refuse)

    with tool_input(hive) as (handed, linked):
        assert handed.read_bytes() == hive.read_bytes()
        assert not handed.is_symlink()
        assert linked == {str(handed): hive}


def test_the_hives_it_reported_are_returned(tmp_path: Path) -> None:
    """RECmd aborts the same hives, and the runner must not report them a second time."""
    registry_dir = tmp_path / "registry_dir"
    _clean_hive(registry_dir / "SYSTEM")
    dirty = _dirty_hive(registry_dir / "users" / "NTUSER.DAT")

    assert require_parsable_hives(registry_dir, warnings=[]) == [dirty]


def test_named_input_hands_the_hive_and_the_given_logs_under_the_names_the_server_chose(tmp_path: Path) -> None:
    # A name Windows accepts too; names holding line breaks are checked against the real RECmd (RKR-010).
    hive = tmp_path / "odd name.DAT"
    hive.write_bytes(b"regf")
    (tmp_path / "odd name.dat.log1").write_bytes(b"one")
    logs = hive_logs(hive, with_logs=True)
    (tmp_path / "odd name.DAT.LOG2").write_bytes(b"added after the logs were listed")
    with named_input(hive, logs) as handed:
        assert handed.name == "hive"
        assert sorted(entry.name for entry in handed.parent.iterdir()) == ["hive", "hive.LOG1"]
        assert (handed.read_bytes(), (handed.parent / "hive.LOG1").read_bytes()) == (b"regf", b"one")
    with named_input(hive, {}) as handed:
        assert [entry.name for entry in handed.parent.iterdir()] == ["hive"]
    assert not handed.parent.exists()
