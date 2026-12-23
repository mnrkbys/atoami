# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""MDP-022 (b)-(g): the pages a region dump could not read, from the helper's second run to ``list_evidence_files`` (ADR-0217)."""

# ruff: noqa: S101

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.memory import dump_job
from atoami.runners.memory.adhoc_worker import AdhocJobEnd
from tests.test_adhoc_worker import _run
from tests.test_dump_worker import _accept, _case, _dumped, _dumps, _fake_dump_vol, _finish
from tests.test_mcp_dump_files import MEMMAP, MEMMAP_HEADER, PEDUMP, PEDUMP_HEADER, _body, _dump
from tests.test_vadinfo_dump import ADDRESS, ARGS, END, NAME, REGION_BYTES, START, VADINFO, VADINFO_HEADER, _plan, _row

if TYPE_CHECKING:
    from pathlib import Path

PAGE = 4096
PAGES = REGION_BYTES // PAGE  # the region of NAME: 4 pages


def _entry(**overrides: Any) -> dict[str, Any]:  # noqa: ANN401 -- the sidecar entry's own fields
    return {
        "file": NAME,
        "start": START,
        "end": END,
        "pages": PAGES,
        "absent_pages": 3,
        "ranges": [{"offset": 0, "pages": 1}, {"offset": 2 * PAGE, "pages": 2}],
        "ranges_omitted": 0,
        **overrides,
    }


def _vadinfo_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **plan: Any) -> tuple[Path, Any]:  # noqa: ANN401 -- the stub's plan
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, _plan(rows=[_row(NAME)], files={NAME: REGION_BYTES}, named=[NAME], **plan))
    _accept(case_dir, "op-1", tool=VADINFO, args=ARGS, max_bytes=1 << 20)
    return case_dir, _run(case_dir, "op-1", tmp_path, vol)


def _manifest_body(case_dir: Path) -> dict[str, Any]:
    return json.loads((_dumped(case_dir) / "derived_files-001.json").read_text(encoding="utf-8"))


def test_a_vadinfo_dump_lists_the_pages_the_mapping_did_not_report_and_the_zeros_they_leave(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-022 (b): the helper's sidecar becomes the manifest's ``absent_pages`` and the file's three fields; the page that reads as zero without being absent is counted apart."""
    argv_file = tmp_path / "absent-argv.jsonl"
    # Pages 0, 2 and 3 are absent (written as zeros); page 1 is present and written as zeros too: 4 zero pages, 3 absent, 1 present-zero.
    case_dir, result = _vadinfo_job(tmp_path, monkeypatch, fill="\0", absent_entries=[_entry()], absent_argvfile=str(argv_file))

    assert result.end is AdhocJobEnd.COMPLETED
    assert _manifest_body(case_dir)["absent_pages"] == {NAME: {"pages": 3, "ranges": _entry()["ranges"], "ranges_omitted": 0}}
    (item,) = _body(tmp_path)["items"]
    assert (item["zero_pages"], item["absent_pages"], item["absent_ranges"], item["absent_ranges_omitted"], item["present_zero_pages"]) == (
        4,
        3,
        [{"offset": 0, "pages": 1}, {"offset": 2 * PAGE, "pages": 2}],
        0,
        1,
    )
    argv = json.loads(argv_file.read_text(encoding="utf-8").splitlines()[0])
    assert argv[argv.index("vad_absent.VadAbsent") :][0] == "vad_absent.VadAbsent"
    assert "--pid=7" in argv
    assert f"--address={ADDRESS}" in argv
    assert any(arg.startswith("--coverage-file=") and arg.endswith("vad_absent.json") for arg in argv)
    assert "-o" not in argv  # the helper writes no file into the output


def test_the_sidecar_is_never_promoted_as_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, result = _vadinfo_job(tmp_path, monkeypatch, absent_entries=[_entry()])

    assert result.end is AdhocJobEnd.COMPLETED
    assert sorted(entry.name for entry in (_dumped(case_dir) / "derived_files-001").iterdir()) == [NAME]
    assert not (case_dir / "adhoc" / "op-1" / dump_job.ABSENT_FILENAME).exists()


def test_a_region_with_nothing_absent_has_zero_and_an_empty_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _vadinfo_job(tmp_path, monkeypatch, fill="\0", absent_entries=[_entry(absent_pages=0, ranges=[])])

    (item,) = _body(tmp_path)["items"]
    assert (item["absent_pages"], item["absent_ranges"], item["absent_ranges_omitted"], item["present_zero_pages"]) == (0, [], 0, PAGES)


def test_runs_beyond_the_ones_listed_are_counted_in_omitted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _vadinfo_job(tmp_path, monkeypatch, absent_entries=[_entry(absent_pages=3, ranges=[{"offset": 0, "pages": 1}], ranges_omitted=1)])

    (item,) = _body(tmp_path)["items"]
    assert (item["absent_pages"], item["absent_ranges"], item["absent_ranges_omitted"]) == (3, [{"offset": 0, "pages": 1}], 1)


_BAD_ENTRIES = {
    "another_shape": {"surprise": 1},
    "bounds_of_another_name": _entry(start=START + PAGE),
    "length_does_not_fit_the_name": _entry(end=END + PAGE),
    "pages_do_not_fit_the_length": _entry(pages=PAGES + 1),
    "absent_beyond_the_pages": _entry(absent_pages=PAGES + 1, ranges=[], ranges_omitted=1),
    "negative_count": _entry(absent_pages=-1),
    "run_past_the_end": _entry(absent_pages=2, ranges=[{"offset": 3 * PAGE, "pages": 2}]),
    "run_not_aligned": _entry(absent_pages=1, ranges=[{"offset": 100, "pages": 1}]),
    "run_of_no_pages": _entry(absent_pages=0, ranges=[{"offset": 0, "pages": 0}]),
    "runs_out_of_order": _entry(ranges=[{"offset": 2 * PAGE, "pages": 2}, {"offset": 0, "pages": 1}]),
    "runs_overlap": _entry(absent_pages=3, ranges=[{"offset": 0, "pages": 2}, {"offset": PAGE, "pages": 1}]),
    "runs_adjacent": _entry(absent_pages=3, ranges=[{"offset": 0, "pages": 1}, {"offset": PAGE, "pages": 2}]),
    "runs_do_not_add_up": _entry(absent_pages=2),
    "omitted_without_room": _entry(absent_pages=3, ranges=[{"offset": 0, "pages": 3}], ranges_omitted=1),
    "too_many_runs": _entry(absent_pages=65, pages=130, ranges=[{"offset": 2 * index * PAGE, "pages": 1} for index in range(65)]),
    "file_not_written": _entry(file=f"pid.7.vad.{START:#x}-{START + 0x10FFF:#x}.dmp", end=START + 0x10FFF, pages=17),
}


@pytest.mark.parametrize("name", sorted(_BAD_ENTRIES))
def test_a_sidecar_that_does_not_fit_the_files_is_the_schema_mismatch_and_nothing_is_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """MDP-022 (c): the geometry check; the output is deleted and no artifact is registered."""
    case_dir, result = _vadinfo_job(tmp_path, monkeypatch, absent_entries=[_BAD_ENTRIES[name]])

    assert result.error_code == "E_TOOL_OUTPUT_SCHEMA_MISMATCH"
    assert _dumps(case_dir) == []
    assert not (case_dir / "adhoc" / "op-1" / "files").exists()


@pytest.mark.parametrize("mode", ["missing", "bad_json"])
def test_a_missing_or_unreadable_sidecar_of_a_helper_that_succeeded_is_the_schema_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    case_dir, result = _vadinfo_job(tmp_path, monkeypatch, absent_mode=mode)

    assert result.error_code == "E_TOOL_OUTPUT_SCHEMA_MISMATCH"
    assert _dumps(case_dir) == []


def test_a_sidecar_that_does_not_name_every_file_the_dump_wrote_is_the_schema_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, result = _vadinfo_job(tmp_path, monkeypatch, absent_entries=[])

    assert result.error_code == "E_TOOL_OUTPUT_SCHEMA_MISMATCH"
    assert _dumps(case_dir) == []


def test_a_helper_that_exits_non_zero_keeps_its_own_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, result = _vadinfo_job(tmp_path, monkeypatch, absent_mode="exit1")

    assert result.error_code == "E_TOOL_EXEC_FAILED"
    assert _dumps(case_dir) == []


def test_a_helper_that_outlasts_the_jobs_time_keeps_the_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, _plan(rows=[_row(NAME)], files={NAME: REGION_BYTES}, named=[NAME], absent_mode="hang"))
    _accept(case_dir, "op-1", tool=VADINFO, args=ARGS, max_bytes=1 << 20)

    result = _run(case_dir, "op-1", tmp_path, vol, timeout_seconds=3.0)

    assert result.error_code == "E_ADHOC_TIMEOUT"
    assert _dumps(case_dir) == []


def test_a_cancel_during_the_helper_ends_the_job_without_promoting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, _plan(rows=[_row(NAME)], files={NAME: REGION_BYTES}, named=[NAME]))
    _accept(case_dir, "op-1", tool=VADINFO, args=ARGS, max_bytes=1 << 20)
    real = dump_job.run_tool_streaming

    def canceled_helper(command: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- the runner's own signature
        if dump_job.VAD_ABSENT_PLUGIN in command:
            message = "E_CANCELED_DURING_TOOL_RUN: the operation was canceled while vad_absent.VadAbsent ran"
            raise RuntimeError(message)
        return real(command, **kwargs)

    monkeypatch.setattr(dump_job, "run_tool_streaming", canceled_helper)

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert result.error_code == "E_CANCELED_DURING_TOOL_RUN"
    assert _dumps(case_dir) == []


def test_the_helper_is_not_started_when_the_dump_is_too_large_or_wrote_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-022 (c): ``E_ADHOC_DUMP_TOO_LARGE`` and ``E_ADHOC_DUMP_NOTHING_WRITTEN`` never reach the second run."""
    argv_file = tmp_path / "absent-argv.jsonl"
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, _plan(rows=[_row(NAME)], files={NAME: REGION_BYTES}, named=[NAME], absent_argvfile=str(argv_file)))
    _accept(case_dir, "op-1", tool=VADINFO, args=ARGS, max_bytes=100)
    assert _run(case_dir, "op-1", tmp_path, vol).error_code == "E_ADHOC_DUMP_TOO_LARGE"

    nothing = tmp_path / "nothing"
    nothing.mkdir()
    vol = _fake_dump_vol(nothing, monkeypatch, _plan(rows=[], files={}, named=[], absent_argvfile=str(argv_file)))
    _accept(case_dir, "op-2", tool=VADINFO, args=ARGS, max_bytes=1 << 20)
    assert _run(case_dir, "op-2", nothing, vol).error_code == "E_ADHOC_DUMP_NOTHING_WRITTEN"

    assert not argv_file.exists()


def test_a_memmap_file_has_none_absent_because_it_holds_only_mapped_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-022 (d): 0, an empty list, no run left out; the zero pages are all of the present kind (no claim that a read succeeded)."""
    argv_file = tmp_path / "absent-argv.jsonl"
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(
        tmp_path,
        monkeypatch,
        {
            "header": MEMMAP_HEADER,
            "rows": [[1, 2, 3, 0, "pid.4321.dmp"]],
            "files": {"pid.4321.dmp": PAGE * 2},
            "fill": "\0",
            "absent_argvfile": str(argv_file),
        },
    )
    _accept(case_dir, "op-1", tool=MEMMAP, args={"pid": 4321}, max_bytes=1 << 20)
    assert _run(case_dir, "op-1", tmp_path, vol).end is AdhocJobEnd.COMPLETED

    (item,) = _body(tmp_path)["items"]
    assert (item["zero_pages"], item["absent_pages"], item["absent_ranges"], item["absent_ranges_omitted"], item["present_zero_pages"]) == (
        2,
        0,
        [],
        0,
        2,
    )
    assert not argv_file.exists()


def test_a_pedump_file_has_no_page_map_so_the_fields_are_null_and_omitted_is_left_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-022 (e): ``null`` says not known; ``absent_ranges_omitted`` is not returned for an unknown coverage."""
    _dump(tmp_path, monkeypatch, PEDUMP, {"pid": [4321], "base": 0x1000}, PEDUMP_HEADER, [[4321, "calc.exe", "PE.dmp"]], {"PE.dmp": PAGE}, fill="\0")

    (item,) = _body(tmp_path)["items"]
    assert (item["absent_pages"], item["absent_ranges"], item["present_zero_pages"]) == (None, None, None)
    assert "absent_ranges_omitted" not in item
    assert item["zero_pages"] == 1


@pytest.mark.parametrize("damage", ["no_map", "not_a_map", "bad_entry", "unreadable"])
def test_a_manifest_without_the_map_lists_null(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str) -> None:
    """MDP-022 (f): an artifact registered before this ADR, a malformed map and an unreadable manifest."""
    case_dir = _dump(tmp_path, monkeypatch, VADINFO, ARGS, VADINFO_HEADER, [_row(NAME)], {NAME: REGION_BYTES}, fill="\0")
    path = _dumped(case_dir) / "derived_files-001.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    body.pop("absent_pages", None)
    if damage == "not_a_map":
        body["absent_pages"] = [1]
    elif damage == "bad_entry":
        body["absent_pages"] = {NAME: {"pages": "3", "ranges": [], "ranges_omitted": 0}}
    path.write_text("{not json" if damage == "unreadable" else json.dumps(body), encoding="utf-8")

    (item,) = _body(tmp_path)["items"]

    assert (item.get("absent_pages"), item.get("absent_ranges"), item.get("present_zero_pages")) == (None, None, None)
    assert "absent_ranges_omitted" not in item


def test_a_manifest_whose_zero_count_is_below_its_absent_count_gives_no_present_zero_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MDP-022 (g): the files are padded with zeros, so a smaller zero count is a contradiction, not a negative number."""
    case_dir = _dump(tmp_path, monkeypatch, VADINFO, ARGS, VADINFO_HEADER, [_row(NAME)], {NAME: REGION_BYTES}, fill="x")
    path = _dumped(case_dir) / "derived_files-001.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    body["absent_pages"] = {NAME: {"pages": 3, "ranges": [{"offset": 0, "pages": 3}], "ranges_omitted": 0}}
    path.write_text(json.dumps(body), encoding="utf-8")

    (item,) = _body(tmp_path)["items"]

    assert (item["zero_pages"], item["absent_pages"], item["present_zero_pages"]) == (0, 3, None)


def test_another_artifact_type_has_none_of_the_fields(tmp_path: Path) -> None:
    from atoami.mcp import evidence_files  # noqa: PLC0415
    from tests.mcp_evidence_harness import evidence_case  # noqa: PLC0415

    context, _, _ = evidence_case(tmp_path, {"a.txt": "hello"})
    body = json.loads(
        evidence_files.LIST_EVIDENCE_FILES_TOOL.handler(
            context, {"case_id": "IR-EV", "host_id": "DC01", "artifact_id": "file_collection-001"}
        ).model_dump_json()
    )

    assert {"absent_pages", "absent_ranges", "absent_ranges_omitted", "present_zero_pages"}.isdisjoint(body["items"][0])


def test_the_finish_record_of_a_completed_vadinfo_job_is_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, result = _vadinfo_job(tmp_path, monkeypatch, absent_entries=[_entry()])

    assert result.end is AdhocJobEnd.COMPLETED
    assert _finish(case_dir, "op-1")[0] == "success"


@pytest.mark.parametrize(
    "bad",
    [
        {"pages": 2, "ranges": [{"offset": 100, "pages": 1}], "ranges_omitted": 1},  # unaligned
        {"pages": 3, "ranges": [{"offset": 0, "pages": 0}], "ranges_omitted": 3},  # no pages
        {"pages": 3, "ranges": [{"offset": 0, "pages": 2}, {"offset": PAGE, "pages": 1}], "ranges_omitted": 0},  # overlap
        {"pages": 2, "ranges": [{"offset": 0, "pages": 5000}], "ranges_omitted": 0},  # more than the file holds
        {"pages": 99, "ranges": [], "ranges_omitted": 0},  # a count above the file's pages
        {"pages": 2, "ranges": [{"offset": 0, "pages": 1}], "ranges_omitted": 0},  # does not add up
    ],
)
def test_a_manifest_whose_runs_do_not_fit_the_file_lists_the_coverage_as_unknown_and_keeps_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: dict[str, Any]
) -> None:
    """The reader applies the worker's rule to the actual file: integer-valued but impossible coverage is not shown as known."""
    case_dir = _dump(tmp_path, monkeypatch, VADINFO, ARGS, VADINFO_HEADER, [_row(NAME)], {NAME: REGION_BYTES}, fill="\0")
    path = _dumped(case_dir) / "derived_files-001.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    body["absent_pages"] = {NAME: bad}
    path.write_text(json.dumps(body), encoding="utf-8")

    (item,) = _body(tmp_path)["items"]

    assert (item["absent_pages"], item["absent_ranges"], item["present_zero_pages"]) == (None, None, None)
    assert "absent_ranges_omitted" not in item
    assert item["zero_pages"] == PAGES  # the rest of the manifest is still used
    assert item["dump"] is not None


def test_the_schema_mismatch_of_a_missing_sidecar_carries_no_server_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The end record is readable through ``get_operation_status``: it holds the code and no job-directory path."""
    case_dir, result = _vadinfo_job(tmp_path, monkeypatch, absent_mode="missing")

    assert result.error_code == "E_TOOL_OUTPUT_SCHEMA_MISMATCH"
    finish = _finish_text(case_dir)
    assert str(tmp_path) not in finish
    assert "vad_absent.json" not in finish


def _finish_text(case_dir: Path) -> str:
    import sqlite3  # noqa: PLC0415
    from contextlib import closing  # noqa: PLC0415

    from atoami.core.operation_log import operation_log_path  # noqa: PLC0415

    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        rows = conn.execute("SELECT message, details FROM operation_entries WHERE event_type = 'adhoc_derivation_finish'").fetchall()
    return json.dumps(rows)


def test_a_cancel_between_the_two_launches_does_not_start_the_helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A request that arrives after the stock dump, during final validation, must not start a second subprocess for a canceled job."""
    from atoami.core import operation_control  # noqa: PLC0415
    from atoami.core.operation_control import request_cancel  # noqa: PLC0415

    argv_file = tmp_path / "absent-argv.jsonl"
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, _plan(rows=[_row(NAME)], files={NAME: REGION_BYTES}, named=[NAME], absent_argvfile=str(argv_file)))
    _accept(case_dir, "op-1", tool=VADINFO, args=ARGS, max_bytes=1 << 20)
    # The check re-reads the request at most every poll interval; a test that cancels a moment after the last look must not wait for it.
    monkeypatch.setattr(operation_control, "_POLL_INTERVAL_SECONDS", 0.0)
    real = dump_job.run_dump

    def dump_then_cancel(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- the runner's own signature
        rows = real(*args, **kwargs)
        assert request_cancel(case_dir=case_dir, operation_id="op-1", actor_username="tester")
        return rows

    monkeypatch.setattr("atoami.runners.memory.adhoc_worker.run_dump", dump_then_cancel)

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert result.error_code == "E_CANCELED_BY_USER"
    assert not argv_file.exists()
    assert _dumps(case_dir) == []
