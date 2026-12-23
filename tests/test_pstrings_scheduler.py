# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A pstrings run that fails after its rows are committed, through the scheduler (BST-006, BST-007).

The committed rows point at the new TSV and the earlier TSV is already gone, so ``_meta.json`` has to name the new one even
though the task failed: a cleanup of an orphan source deletes the TSVs the marker names, and a marker that still named the
earlier TSV would leave the new one on disk for good. The runner never writes ``_meta.json`` itself; the scheduler does, from
what the runner reports in ``RunContext.raw_output_paths``.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from atoami.config import CapabilityMappingConfig
from atoami.core import orphan_cleanup, scheduler
from atoami.core.case import CaseManifest, canonicalize_case_request
from atoami.core.orphan_cleanup import CleanupRequest, cleanup_orphan_sources
from atoami.core.scheduler import run_case_schedule
from atoami.runners.base import BaseRunner
from tests.fake_tool import patch_tool_launch

RUNNER = "atoami.runners.strings.pstrings.PstringsRunner"
TOOL = Path(__file__)


def _line(offset: int, string: str) -> str:
    return f"{offset:020d}\tASCII\t{string}\n"


def _mapping(*, enabled: bool) -> CapabilityMappingConfig:
    return CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                "binary_strings": {"artifact_types": ["memory_dir"], "runners": [{"class": RUNNER, "os": ["windows"], "enabled": enabled}]}
            }
        },
    )


def _case(tmp_path: Path, image: str = "mem.raw") -> tuple[Path, CaseManifest]:
    memory = tmp_path / "evidence"
    memory.mkdir()
    (memory / image).write_bytes(b"image")
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-PSTR",
            "name": "IR-PSTR",
            "hosts": [{"host_id": "host-1", "os": "windows", "artifacts": [{"artifact_id": "mem-001", "type": "memory_dir", "path": str(memory)}]}],
        },
        creation_operation_id="op-create",
    )
    case_dir = tmp_path / "cases" / "IR-PSTR"
    case_dir.mkdir(parents=True)
    return case_dir, manifest


def _run(case_dir: Path, manifest: CaseManifest, *, force: bool = False) -> None:
    run_case_schedule(
        case_id="IR-PSTR",
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths={"pstrings": TOOL},
        capability_mapping=_mapping(enabled=True),
        export_normalized_json=True,
        force=force,
    )


def _capability_dir(case_dir: Path) -> Path:
    return case_dir / "host-1" / "mem-001" / "binary_strings"


def _tsvs(case_dir: Path) -> list[str]:
    return sorted(path.name for path in (_capability_dir(case_dir) / "raw" / "pstrings").glob("*.tsv"))


def _entry(case_dir: Path) -> dict[str, Any]:
    meta = json.loads((_capability_dir(case_dir) / "_meta.json").read_text(encoding="utf-8"))
    (entry,) = [item for item in meta["runners"] if item["runner"] == RUNNER]
    return entry


def _orphan_cleanup(case_dir: Path, manifest: CaseManifest) -> None:
    request = CleanupRequest(
        case_id="IR-PSTR",
        case_dir=case_dir,
        capability_mapping=_mapping(enabled=False),
        actor_username="tester",
        actor_origin="cli",
        operation_id="op-cleanup",
    )
    cleanup_orphan_sources(request, case_manifest=manifest, host_id=None, artifact_id=None)


@pytest.fixture
def two_runs_outputs(monkeypatch: pytest.MonkeyPatch) -> dict[str, str | bytes]:
    outputs: dict[str, str | bytes] = {"mem.raw": _line(10, "first")}

    def launch(command: list[str], _stdout: object) -> tuple[int, str, str]:
        if command[-1] == "--version":  # the scheduler asks the tool for its version once per run
            return 0, "pstrings test\n", ""
        content = outputs[Path(command[-1]).name]
        Path(command[command.index("-o") + 1]).write_bytes(content if isinstance(content, bytes) else content.encode())
        return 0, "", ""

    patch_tool_launch(monkeypatch, launch)
    return outputs


def _failing_after_the_commit(monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    def failing(*_args: object, **_kwargs: object) -> None:
        msg = "simulated failure after the commit"
        raise OSError(msg)

    monkeypatch.setattr(BaseRunner, "export_db_to_json", failing) if how == "json" else monkeypatch.setattr(
        scheduler, "_write_meta_for_completed_runner", failing
    )


@pytest.mark.parametrize("how", ["json", "meta"])
@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_run_that_fails_after_its_commit_still_names_the_tsv_its_rows_point_at_and_a_cleanup_removes_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    two_runs_outputs: dict[str, str | bytes],
    how: str,
) -> None:
    case_dir, manifest = _case(tmp_path)
    _run(case_dir, manifest)
    (first,) = _tsvs(case_dir)
    two_runs_outputs["mem.raw"] = _line(10, "second") + _line(20, "again")

    _failing_after_the_commit(monkeypatch, how)
    with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        _run(case_dir, manifest, force=True)
    monkeypatch.undo()

    # The rows are the second run's and point at its TSV; the first run's TSV is gone; the marker names the second.
    store = _capability_dir(case_dir) / "normalized.sqlite"
    with closing(sqlite3.connect(store)) as conn:
        ((raw_file, string_count),) = conn.execute("SELECT raw_file, string_count FROM records").fetchall()
    (second,) = _tsvs(case_dir)
    assert second != first
    assert (raw_file, string_count) == (f"raw/pstrings/{second}", 2)
    entry = _entry(case_dir)
    # A failed task leaves ``failed``; a completion that could not be written leaves the ``running`` the run began with.
    assert entry["status"] == ("failed" if how == "json" else "running")
    assert entry["raw_output_paths"] == [raw_file]

    # Disabling the source and cleaning up removes the rows, the marker's entry and the TSV: nothing is left behind.
    _orphan_cleanup(case_dir, manifest)
    assert _tsvs(case_dir) == []
    with closing(sqlite3.connect(store)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0


def _break_the_metadata_after_the_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The metadata I/O fails for good once the rows are committed (the state the cleanup tests start from)."""
    armed = {"on": False}
    real_export = BaseRunner.export_db_to_json
    real_write = scheduler.atomic_write_json  # noqa: SLF001

    def export_then_break(_runner: BaseRunner, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401 -- BaseRunner's own signature
        real_export(*args, **kwargs)
        armed["on"] = True

    def write(*args: Any, **kwargs: Any) -> None:  # noqa: ANN401 -- the scheduler's own signature
        if armed["on"]:
            msg = "simulated persistent metadata I/O failure"
            raise OSError(msg)
        real_write(*args, **kwargs)

    monkeypatch.setattr(BaseRunner, "export_db_to_json", export_then_break)
    monkeypatch.setattr(scheduler, "atomic_write_json", write)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_cleanup_removes_the_tsv_even_when_the_marker_could_not_be_written_at_all(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    two_runs_outputs: dict[str, str | bytes],
) -> None:
    """The metadata I/O keeps failing after the commit, so the marker still names the earlier run's (deleted) TSV.

    The cleanup deletes what ``raw/pstrings/`` holds under a published name, so it does not depend on the marker; the I/O is
    restored before it runs, as it would be by the operator.
    """
    case_dir, manifest = _case(tmp_path)
    _run(case_dir, manifest)
    (first,) = _tsvs(case_dir)
    two_runs_outputs["mem.raw"] = _line(10, "second")
    _break_the_metadata_after_the_commit(monkeypatch)
    with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        _run(case_dir, manifest, force=True)
    monkeypatch.undo()

    (second,) = _tsvs(case_dir)
    assert second != first
    assert _entry(case_dir)["raw_output_paths"] != [f"raw/pstrings/{second}"], "the marker could not be updated"

    _orphan_cleanup(case_dir, manifest)

    assert _tsvs(case_dir) == []


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_cleanup_interrupted_after_the_rows_went_is_finished_by_the_next_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    two_runs_outputs: dict[str, str | bytes],
) -> None:
    """Metadata I/O keeps failing, the rows go, and the cleanup stops before it removes the TSV: nothing names the new TSV any more.

    The marker's element goes last, so the source is still an orphan and the retry sweeps ``raw/pstrings/`` by the published names.
    """
    case_dir, manifest = _case(tmp_path)
    _run(case_dir, manifest)
    two_runs_outputs["mem.raw"] = _line(10, "second")
    _break_the_metadata_after_the_commit(monkeypatch)
    with pytest.raises(RuntimeError, match="E_CASE_RUN_FAILED"):
        _run(case_dir, manifest, force=True)
    monkeypatch.undo()
    (second,) = _tsvs(case_dir)
    assert _entry(case_dir)["raw_output_paths"] != [f"raw/pstrings/{second}"], "the marker names the earlier run's TSV"

    def interrupted(*_args: object, **_kwargs: object) -> None:
        msg = "the cleanup was interrupted"
        raise KeyboardInterrupt(msg)

    monkeypatch.setattr(orphan_cleanup, "_sweep_published_tsvs", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _orphan_cleanup(case_dir, manifest)
    monkeypatch.undo()
    store = _capability_dir(case_dir) / "normalized.sqlite"
    with closing(sqlite3.connect(store)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0, "the rows went"
    assert _tsvs(case_dir) == [second], "and the new TSV is still there, named by nothing"

    _orphan_cleanup(case_dir, manifest)

    assert _tsvs(case_dir) == []
    meta = json.loads((_capability_dir(case_dir) / "_meta.json").read_text(encoding="utf-8"))
    assert [item["runner"] for item in meta["runners"]] == []


@pytest.mark.usefixtures("two_runs_outputs")
@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_the_sweep_leaves_what_is_not_a_published_tsv_a_directory_or_a_link(tmp_path: Path) -> None:
    case_dir, manifest = _case(tmp_path)
    _run(case_dir, manifest)
    raw_dir = _capability_dir(case_dir) / "raw" / "pstrings"
    outside = tmp_path / "outside.tsv"
    outside.write_bytes(b"not ours")
    other = raw_dir / "notes.txt"
    other.write_bytes(b"an examiner's note")
    directory = raw_dir / "01-dir.20260101T000000Z-1-abcdef12.tsv"
    directory.mkdir()
    link = raw_dir / "02-link.20260101T000000Z-1-abcdef12.tsv"
    try:
        link.symlink_to(outside)
    except OSError:
        link = None

    _orphan_cleanup(case_dir, manifest)

    assert other.exists()
    assert directory.is_dir()
    assert outside.read_bytes() == b"not ours"
    if link is not None:
        assert link.is_symlink()
    assert not [path for path in raw_dir.glob("*.tsv") if path.is_file() and not path.is_symlink()], "the published TSV went"


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_an_image_whose_name_holds_a_colon_leaves_nothing_behind_after_a_cleanup(tmp_path: Path, two_runs_outputs: dict[str, str | bytes]) -> None:
    """A Linux image can be called ``Memory-03:00.raw``; its TSV is published and swept like any other."""
    image = "Memory-03:00.raw"
    try:
        case_dir, manifest = _case(tmp_path, image)
    except OSError:
        pytest.skip("this file system cannot hold a colon in a file name")
    if image not in {path.name for path in (tmp_path / "evidence").iterdir()}:
        # NTFS reads the colon as an alternate data stream of "Memory-03", so the write succeeds
        # without the name ever appearing in the directory.
        pytest.skip("this file system cannot hold a colon in a file name")
    two_runs_outputs[image] = _line(10, "kept")

    _run(case_dir, manifest)
    assert len(_tsvs(case_dir)) == 1

    _orphan_cleanup(case_dir, manifest)

    assert _tsvs(case_dir) == []
