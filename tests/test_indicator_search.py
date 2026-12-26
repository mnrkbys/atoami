# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``start_indicator_search`` from the call to the rows of its result, with the real worker and ripgrep (docs/mcp/06「IOCの一括検索」)."""

from __future__ import annotations

import bz2
import gzip
import io
import json
import lzma
import os
import tarfile
import zipfile
from typing import TYPE_CHECKING, Any

import pytest

from atoami.cli import main
from atoami.core.adhoc_jobs import accept_lock, create_job, job_dir, purge_target_jobs
from atoami.core.operation_control import request_cancel
from atoami.indicators import result as result_module
from atoami.indicators import scan
from atoami.indicators.job import run_job
from atoami.indicators.scan import Tally
from atoami.indicators.sources import Scanned, Source
from atoami.indicators.values import interpret
from atoami.mcp import indicator_search
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, access_entries, artifact_entry, evidence_case, requires_rg, with_rg, write_files
from tests.mcp_harness import error, make_context, ok, write_case, write_store
from tests.test_mcp_store_strings import _build, _context

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = requires_rg

_LOG = "10.0.0.5 - - GET http://evil.example/a\n10.0.0.50 - - GET /\nstraße marker\n"


def _zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("inside.txt", "evil.example\n")
    return buffer.getvalue()


def _tar_gz() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = b"evil.example\n"
        info = tarfile.TarInfo("inside.txt")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _files() -> dict[str, bytes | str]:
    return {
        "access.log": _LOG,
        "utf16.log": "﻿host 10.0.0.5\r\n日本語マーカー\r\n".encode("utf-16le"),
        "cp932.log": "古い記録 日本語マーカー\r\n".encode("cp932"),
        "a.log.gz": gzip.compress(b"one\n") + gzip.compress(b"from 10.0.0.5\n"),
        "b.log.bz2": bz2.compress(b"from 10.0.0.5\n"),
        "c.log.xz": lzma.compress(b"from 10.0.0.5\n") + b"\0" * 8 + lzma.compress(b"two\n"),
        "bundle.zip": _zip(),
        "bundle.tar.gz": _tar_gz(),
        "blob.bin": bytes(range(256)) * 16,
    }


def _search(context: Any, *values: str) -> dict[str, Any]:  # noqa: ANN401 -- the server's context
    started = ok(context, "start_indicator_search", {"case_id": CASE_ID, "indicators": [{"value": value} for value in values]})
    for _ in range(20):
        status = ok(context, "get_operation_status", {"case_id": CASE_ID, "operation_ids": [started["operation_id"]], "wait_seconds": 30})
        if status["operations"][0]["state"] not in ("accepted", "running"):
            break
    assert status["operations"][0]["state"] == "completed", status
    return ok(context, "get_adhoc_result", {"case_id": CASE_ID, "operation_id": started["operation_id"]})


def _rows(result: dict[str, Any], row_type: str) -> list[dict[str, Any]]:
    return [row for row in result["items"] if row["row_type"] == row_type]


@pytest.fixture
def case(tmp_path: Path) -> tuple[Any, Path, Path]:
    root = write_files(tmp_path / "evidence" / "file_collection-001", _files())
    logs = write_files(tmp_path / "evidence" / "evtx_dir-001", {"Security.evtx": "not read by a search"})
    artifacts = [artifact_entry("file_collection-001", "file_collection", root), artifact_entry("evtx_dir-001", "evtx_dir", logs)]
    case_dir = write_case(tmp_path / "cases", CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": artifacts}])
    write_store(case_dir, HOST_ID, "evtx_dir-001", "event_timeline", [{"dst_ip": "10.0.0.5", "details": '{"Host":"evil.example"}'}])
    return with_rg(make_context(tmp_path / "cases"), tmp_path), case_dir, root


def test_values_are_found_in_stores_and_text_files(case: tuple[Any, Path, Path]) -> None:
    context, _, _ = case
    result = _search(context, "10.0.0.5", "evil[.]example", "日本語マーカー", "STRASSE marker", "nowhere.example")

    status = {row["value"]: (row["status"], row["match_count"]) for row in _rows(result, "value")}
    # access.log, utf16.log, the three compressed files and the store; 10.0.0.50 is not 10.0.0.5.
    assert status["10.0.0.5"] == ("found", 6), result["items"]
    assert status["evil.example"] == ("found", 2)
    assert status["日本語マーカー"] == ("found", 2)
    assert status["STRASSE marker"] == ("found", 1)
    # The event log was not analyzed by this case's own runners, so what was not seen is not ``not_found``.
    assert status["nowhere.example"] == ("partial", 0)
    assert result["tool"]["name"] == "ripgrep"
    assert result["input"] is None
    assert result["coverage"]["complete"] is False
    assert "stale" not in result

    sources = {(row["reason"], tuple(row["names"] or ())) for row in _rows(result, "source")}
    assert ("archive", ("bundle.tar.gz", "bundle.zip")) in sources
    assert ("binary", ("blob.bin",)) in sources


def test_a_value_in_none_of_the_files_of_a_file_collection_is_not_found(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, {"a.log": "10.0.0.50\n", "blob.bin": bytes(range(256)) * 16})
    result = _search(with_rg(context, tmp_path), "10.0.0.5")

    assert [(row["status"], row["complete"]) for row in _rows(result, "value")] == [("not_found", True)]


def test_a_text_file_larger_than_the_sample_is_searched_to_its_end(tmp_path: Path) -> None:
    filler = "".join(f"line {number}\n" for number in range(2_000_000))
    context, _, _ = evidence_case(tmp_path, {"big.log": filler + "10.0.0.5\n", "big.log.gz": gzip.compress((filler + "10.0.0.5\n").encode())})
    result = _search(with_rg(context, tmp_path), "10.0.0.5")

    assert [(row["status"], row["match_count"]) for row in _rows(result, "value")] == [("found", 2)]
    assert [row["samples"][0]["line"] for row in _rows(result, "match")] == [2_000_001, 2_000_001]


def test_a_match_leads_back_to_its_row_and_line(case: tuple[Any, Path, Path]) -> None:
    context, _, _ = case
    result = _search(context, "10.0.0.5", "STRASSE marker")
    matches = _rows(result, "match")

    store = next(row for row in matches if row["capability"] == "event_timeline")
    found = ok(context, "query_records", store["query"]["arguments"])
    assert len(found["items"]) == 1
    for row in matches:
        if row["path"] is None:
            continue
        if row["offset_space"] == "decompressed":
            assert row["query"] is None
            continue
        hit = ok(context, "search_strings", row["query"]["arguments"])
        assert hit["items"], row


def test_a_damaged_compressed_file_makes_the_answer_partial_and_keeps_what_was_read(tmp_path: Path) -> None:
    whole = gzip.compress(b"from 10.0.0.5\n" + b"x" * 100_000 + b"\n")
    context, _, _ = evidence_case(tmp_path, {"cut.log.gz": whole[:-20]})
    result = _search(with_rg(context, tmp_path), "10.0.0.5", "absent.example")

    status = {row["value"]: row["status"] for row in _rows(result, "value")}
    assert status == {"10.0.0.5": "found", "absent.example": "partial"}
    assert [row["reason"] for row in _rows(result, "source") if row["reason"]] == ["decompress_failed"]


def test_a_changed_source_is_stale_and_a_deleted_artifact_takes_the_result(case: tuple[Any, Path, Path]) -> None:
    context, case_dir, root = case
    started = _search(context, "10.0.0.5")
    (root / "access.log").write_text("replaced\n", encoding="utf-8")
    (root / "new.log").write_text("10.0.0.5\n", encoding="utf-8")

    again = ok(context, "get_adhoc_result", {"case_id": CASE_ID, "operation_id": started["operation_id"]})

    assert again["warnings"] == ["W_ADHOC_SEARCH_STALE"]
    assert (again["stale"]["changed"]["count"], again["stale"]["added"]["count"]) == (1, 1)
    listed = ok(context, "list_adhoc_jobs", {"case_id": CASE_ID})["items"]
    assert [(item["operation"], item["host_id"], item["result_count"] > 0) for item in listed] == [("indicator_search", None, True)]


def test_the_values_are_logged_as_a_count_and_a_hash(case: tuple[Any, Path, Path]) -> None:
    context, case_dir, _ = case
    _search(context, "10.0.0.5")

    logged = [entry for entry in access_entries(case_dir) if entry["event_type"] == "adhoc_query"]

    assert len(logged) == 1
    assert "10.0.0.5" not in str(logged)
    assert (logged[0]["tool"], logged[0]["requested_scope"]) == ("ripgrep", "case")


def test_a_bad_value_is_refused_by_its_place(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, {"a.log": "x\n"})

    refused = error(with_rg(context, tmp_path), "start_indicator_search", {"case_id": CASE_ID, "indicators": [{"value": "abc"}, {"value": "a"}]})

    assert (refused["error_code"], refused["details"]["index"]) == ("E_ADHOC_PARAM_INVALID", 1)


def test_a_search_result_goes_with_an_artifact_it_read(case: tuple[Any, Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    context, case_dir, _ = case
    operation_id = _search(context, "10.0.0.5")["operation_id"]
    delete = ["delete-artifact", "--cases-dir", str(case_dir.parent), "--case-id", CASE_ID, "--host-id", HOST_ID]
    delete += ["--artifact-id", "file_collection-001"]

    assert main(delete) != 0
    assert "1 indicator search result(s)" in capsys.readouterr().err
    assert main([*delete, "--confirm"]) == 0

    assert not job_dir(case_dir, operation_id).exists()


@pytest.mark.parametrize("extraction", [True, False])
def test_an_extraction_is_not_stopped_by_a_search_accepted_while_it_ran(tmp_path: Path, extraction: bool) -> None:
    (tmp_path / "adhoc").mkdir()
    with accept_lock(tmp_path):
        create_job(
            tmp_path,
            operation_id="01SEARCH",
            host_id=None,
            artifact_id=None,
            operation="indicator_search",
            tool="indicator_search",
            args={"indicators": []},
            extra={"skips_extraction": True},
        )
        result = purge_target_jobs(tmp_path, case_id="c", actor_username="a", host_id="H", artifact_ids={"x-001"}, extraction=extraction)

    assert result.active == ([] if extraction else ["01SEARCH"])


def test_the_deadline_ends_the_job_and_leaves_nothing_behind(case: tuple[Any, Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = case
    monkeypatch.setattr(indicator_search, "_launch", lambda *_args: None)
    started = ok(context, "start_indicator_search", {"case_id": CASE_ID, "indicators": [{"value": "10.0.0.5"}]})
    operation_id = started["operation_id"]

    code = run_job(case_dir, operation_id, tools_config_path=context.tools_config_path, actor=("a", "cli"), timeout_seconds=-1)

    assert code == 1
    assert sorted(path.name for path in job_dir(case_dir, operation_id).iterdir()) == ["job.json", "job.lock"]
    (status,) = ok(context, "get_operation_status", {"case_id": CASE_ID, "operation_ids": [operation_id], "wait_seconds": 0})["operations"]
    assert (status["state"], status["error_code"]) == ("failed", "E_ADHOC_TIMEOUT")


def test_a_second_search_is_refused_and_a_cancellation_ends_the_first(case: tuple[Any, Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = case
    monkeypatch.setattr(indicator_search, "_launch", lambda *_args: None)
    started = ok(context, "start_indicator_search", {"case_id": CASE_ID, "indicators": [{"value": "10.0.0.5"}]})
    operation_id = started["operation_id"]
    second = error(context, "start_indicator_search", {"case_id": CASE_ID, "indicators": [{"value": "10.0.0.5"}]})

    request_cancel(case_dir=case_dir, operation_id=operation_id, actor_username="a")
    run_job(case_dir, operation_id, tools_config_path=context.tools_config_path, actor=("a", "cli"))

    assert second["error_code"] == "E_ADHOC_JOB_LIMIT"
    (status,) = ok(context, "get_operation_status", {"case_id": CASE_ID, "operation_ids": [operation_id], "wait_seconds": 0})["operations"]
    assert status["state"] == "canceled"


def test_a_value_counted_to_the_limit_does_not_hide_the_others(tmp_path: Path) -> None:
    lines = "".join(f"10.0.0.5 line {number}\n" for number in range(30_000)) + "10.0.0.5 and evil.example\n"
    context, _, _ = evidence_case(tmp_path, {"big.log": lines, "other.log": "10.0.0.5\n"})
    result = _search(with_rg(context, tmp_path), "10.0.0.5", "evil.example")

    values = {row["value"]: (row["match_count"], row["count_capped"]) for row in _rows(result, "value")}

    assert values == {"10.0.0.5": (10_001, True), "evil.example": (1, False)}


def test_both_string_tables_of_an_image_are_searched_and_neither_is_taken_for_the_other(tmp_path: Path) -> None:
    case_dir = _build(tmp_path / "cases")
    context = _context(tmp_path / "cases", tmp_path)

    started = ok(context, "start_indicator_search", {"case_id": "IR-1", "indicators": [{"value": "needle"}]})
    target = {"case_id": "IR-1", "operation_ids": [started["operation_id"]], "wait_seconds": 30}
    (status,) = ok(context, "get_operation_status", target)["operations"]
    result = ok(context, "get_adhoc_result", {"case_id": "IR-1", "operation_id": started["operation_id"]})

    assert status["state"] == "completed", status
    matches = _rows(result, "match")
    assert {row["offset_space"] for row in matches} == {None, "compressed_store"}
    assert not result.get("warnings")
    assert not (case_dir / "adhoc" / started["operation_id"] / "tmp").exists()


def test_a_value_is_found_inside_the_json_a_cell_holds(tmp_path: Path) -> None:
    context, case_dir, _ = evidence_case(tmp_path, {"x": "x"}, artifact_type="evtx_dir", artifact_id="evtx_dir-001")
    nested = json.dumps({"CommandLine": json.dumps({"exe": "C:\\Tools\\evil.exe"}), "198.51.100.7": 1})
    write_store(case_dir, HOST_ID, "evtx_dir-001", "event_timeline", [{"details": nested}], source="atoami.runners.evtx.hayabusa.HayabusaRunner")

    result = _search(with_rg(context, tmp_path), "C:\\Tools\\evil.exe", "198.51.100.7")

    assert {row["value"]: row["match_count"] for row in _rows(result, "value")} == {"C:\\Tools\\evil.exe": 1, "198.51.100.7": 1}


def test_a_ripgrep_that_fails_is_not_an_answer_of_not_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = evidence_case(tmp_path, {"a.log": "nothing here\n"})
    monkeypatch.setattr(indicator_search, "_launch", lambda *_args: None)
    context = with_rg(context, tmp_path)
    started = ok(context, "start_indicator_search", {"case_id": CASE_ID, "indicators": [{"value": "10.0.0.5"}]})

    def fail(*_args: object, **_options: object) -> None:
        msg = "rg exited with 2"
        raise RuntimeError(msg)

    monkeypatch.setattr(scan, "run_tool", fail)

    run_job(case_dir, started["operation_id"], tools_config_path=context.tools_config_path, actor=("a", "cli"))
    result = ok(context, "get_adhoc_result", {"case_id": CASE_ID, "operation_id": started["operation_id"]})

    (value,) = _rows(result, "value")
    assert (value["status"], value["complete"]) == ("partial", False)


def test_a_file_replaced_with_its_size_and_time_kept_is_changed(tmp_path: Path) -> None:
    context, _, root = evidence_case(tmp_path, {"a.log": "from 10.0.0.5\n"})
    context = with_rg(context, tmp_path)
    operation_id = _search(context, "10.0.0.5")["operation_id"]
    path = root / "a.log"
    before = path.stat()
    (root / "new").write_text("from 10.0.0.6\n", encoding="utf-8")
    os.utime(root / "new", ns=(before.st_atime_ns, before.st_mtime_ns))
    (root / "new").replace(path)

    result = ok(context, "get_adhoc_result", {"case_id": CASE_ID, "operation_id": operation_id})

    assert result["stale"]["changed"]["count"] == 1


def test_every_value_keeps_its_rows_when_the_matches_are_too_many(monkeypatch: pytest.MonkeyPatch) -> None:
    indicators = interpret([{"value": f"10.0.0.{number}"} for number in range(1, 4)])
    scanned = [
        Scanned(Source(HOST_ID, "a", "file", path=f"{number}.log"), read=True, rows=1, hits={index: Tally(count=1) for index in range(3)})
        for number in range(5)
    ]
    monkeypatch.setattr(result_module, "MAX_MATCH_ROWS", 6)

    assembled = result_module.assemble(indicators, [[]] * 3, scanned, [], [HOST_ID])

    rows = assembled.rows
    matches = [row["value"] for row in rows if row["row_type"] == "match"]
    assert assembled.truncated
    assert sorted(set(matches)) == [indicator.value for indicator in indicators]
    assert [row["match_count"] for row in rows if row["row_type"] == "value"] == [5, 5, 5]


@pytest.mark.parametrize("command", [["delete-artifact", "--artifact-id", "file_collection-001"], ["delete-host"]])
def test_a_search_that_has_not_ended_refuses_a_delete(case: tuple[Any, Path, Path], monkeypatch: pytest.MonkeyPatch, command: list[str]) -> None:
    context, case_dir, _ = case
    monkeypatch.setattr(indicator_search, "_launch", lambda *_args: None)
    ok(context, "start_indicator_search", {"case_id": CASE_ID, "indicators": [{"value": "10.0.0.5"}]})

    code = main([command[0], "--cases-dir", str(case_dir.parent), "--case-id", CASE_ID, "--host-id", HOST_ID, *command[1:], "--confirm"])

    assert code != 0
    assert (case_dir / HOST_ID).exists() or "file_collection-001" in (case_dir / "case.yaml").read_text(encoding="utf-8")
