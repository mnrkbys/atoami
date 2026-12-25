# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Derivations by ``input_ref`` (14.71 REF-005 for derivations, REF-007): ``carve.range`` runs for real, ``cyberchef.bake`` and ``speakeasy.emulate`` are accepted.

The values come from the two forms that have readers: a column of a normalized row (``record``), also of a ``memory_dir`` artifact, and a
column of a completed analysis job (``adhoc``). A derivation by reference is registered under the artifact the value came from.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.core import adhoc_launch
from atoami.core.adhoc_jobs import job_dir, read_job
from atoami.core.operation_log import operation_log_path
from atoami.mcp import adhoc_derivation, adhoc_memory
from atoami.mcp.errors import ToolFailure
from atoami.runners.files.ref_input import REF_INPUT_FILE
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.cyberchef_support import stand_in_install
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, write_files
from tests.mcp_harness import ok, write_store
from tests.test_file_jobs import (  # noqa: PLC2701 -- the shared stub and its helpers
    ARTIFACT_ID,
    _arguments,
    _fake_yr,
    _file_case,
    _scan_line,
    _with_tools,
)
from tests.test_mcp_adhoc_memory import _spawn_with  # noqa: PLC2701

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

VALUE = "Security-VALUE-0123456789"
EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
VOLATILITY = "atoami.runners.memory.volatility.VolatilityRunner"
MALFIND = "vol_windows_malware_malfind"
MEMORY = "memory_dir-001"
TIME = {"timestamp": "2024-01-15T09:00:00.000000Z", "timestamp_unix_ms": 1705309200000}


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_launch, "_START_POLL_SECONDS", 0.02)


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[McpContext, Path]:
    return build_case(tmp_path, monkeypatch)


def build_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[McpContext, Path]:
    """A file case with a stub ``yr``, a store of events, a ``memory_dir`` artifact with a store, and the stand-ins of CyberChef and speakeasy."""
    yr, _argvfile = _fake_yr(
        tmp_path,
        monkeypatch,
        {"output": [_scan_line([{"identifier": "r", "tags": [], "strings": [{"identifier": "$a", "offset": 0, "match": VALUE}]}])]},
    )
    context, case_dir, _root = _file_case(tmp_path, yr)
    memory_root = write_files(tmp_path / "evidence" / MEMORY, {"mem.raw": b"\0"})
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    manifest["hosts"][0]["artifacts"].append(artifact_entry(MEMORY, "memory_dir", memory_root))
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    rows = [{"channel": VALUE, "event_id": 4104, "record_id": 1, "rule_title": "r", "computer": "dc01", "details": "{}", **TIME}]
    write_store(case_dir, HOST_ID, ARTIFACT_ID, "event_timeline", rows, source=EVTX_DUMP)
    write_store(
        case_dir,
        HOST_ID,
        MEMORY,
        MALFIND,
        [{"source_plugin": "windows.malware.malfind.Malfind", "row_index": 0, "pid": 1, "start_vpn": 0, "process": VALUE}],
        source=VOLATILITY,
    )
    context = _with_tools(context, tmp_path, {"yara_x": str(yr), "speakeasy": "/tools/speakeasy", **stand_in_install(tmp_path)})
    context.mcp_config.mcp.adhoc.files.max_concurrent = 1000
    return context, case_dir


def _ref_of(context: McpContext, capability: str, **where: Any) -> str:  # noqa: ANN401 -- the where of the query
    body = ok(
        context,
        "query_records",
        {"case_id": CASE_ID, "capability": capability, "source": "all", "fields": ["_source"], **({"where": where} if where else {})},
    )
    return str(body["items"][0]["_ref"])


def _start(context: McpContext, monkeypatch: pytest.MonkeyPatch, **arguments: Any) -> str:  # noqa: ANN401 -- the request
    request = {"case_id": CASE_ID, "host_id": HOST_ID, **arguments}
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        return str(adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(context, request).operation_id)


def _carve(offset: int, length: int, **input_ref: Any) -> dict[str, Any]:  # noqa: ANN401 -- the form
    return {"tool": "carve.range", "args": {"offset": offset, "length": length}, "input_ref": input_ref}


def _run(context: McpContext, case_dir: Path, operation_id: str) -> Any:  # noqa: ANN401 -- the worker's end
    return run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="t",
        actor_origin="api",
        timeout_seconds=30.0,
        max_rows=1000,
    )


def _definitions(case_dir: Path) -> dict[str, Any]:
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    return {artifact["artifact_id"]: artifact for artifact in manifest["hosts"][0]["artifacts"]}


def test_carve_range_of_a_normalized_value_registers_the_bytes_under_the_artifact_the_value_came_from(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = case
    ref = _ref_of(context, "event_timeline")
    operation_id = _start(context, monkeypatch, **_carve(2, 8, record={"ref": ref, "field": "channel"}))
    end = _run(context, case_dir, operation_id)
    assert end.end is AdhocJobEnd.COMPLETED
    new = [name for name in _definitions(case_dir) if name.startswith("derived_files-")]
    assert len(new) == 1
    definition = _definitions(case_dir)[new[0]]
    carved = case_dir / HOST_ID / "dumped" / ARTIFACT_ID / new[0] / "carve.2.8.bin"
    assert carved.read_bytes() == VALUE.encode()[2:10]
    derived = definition["metadata"]["derived_from"]
    assert derived["artifact_id"] == ARTIFACT_ID
    assert "path" not in derived
    assert (derived["input_sha256"], derived["input_length"]) == (hashlib.sha256(VALUE.encode()).hexdigest(), len(VALUE))
    assert derived["input_ref"]["record"]["ref"]["row_id"] >= 1
    assert derived["input_ref"]["record"]["ref"]["source"] == EVTX_DUMP  # the full name, though the _ref wrote the class name
    assert VALUE not in json.dumps(derived)
    assert not (job_dir(case_dir, operation_id) / REF_INPUT_FILE).exists()
    assert not list((case_dir / HOST_ID / "dumped").rglob(REF_INPUT_FILE))  # the value is not registered, only the range the tool wrote


def test_a_value_of_a_memory_dir_artifact_is_derived_onto_that_artifacts_host(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = case
    ref = _ref_of(context, MALFIND)
    operation_id = _start(context, monkeypatch, **_carve(0, 8, record={"ref": ref, "field": "process"}))
    assert read_job(case_dir, operation_id)["artifact_id"] == MEMORY
    assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
    new = [name for name in _definitions(case_dir) if name.startswith("derived_files-")]
    assert len(new) == 1
    assert _definitions(case_dir)[new[0]]["metadata"]["derived_from"]["artifact_id"] == MEMORY
    assert (case_dir / HOST_ID / "dumped" / MEMORY / new[0] / "carve.0.8.bin").read_bytes() == VALUE.encode()[:8]


def test_carve_range_of_a_value_of_an_analysis_job(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = case
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        source = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments()).operation_id
    assert _run(context, case_dir, source).end is AdhocJobEnd.COMPLETED
    operation_id = _start(context, monkeypatch, **_carve(0, 6, adhoc={"operation_id": source, "row": 0, "field": "match"}))
    assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
    new = next(name for name in _definitions(case_dir) if name.startswith("derived_files-"))
    derived = _definitions(case_dir)[new]["metadata"]["derived_from"]
    assert derived["input_ref"] == {"adhoc": {"operation_id": source, "row": 0, "field": "match"}}
    assert derived["input_sha256"] == hashlib.sha256(VALUE.encode()).hexdigest()


def test_a_range_past_the_end_of_the_value_fails_the_job_and_registers_nothing(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = case
    before = set(_definitions(case_dir))
    ref = _ref_of(context, "event_timeline")
    operation_id = _start(context, monkeypatch, **_carve(5, len(VALUE), record={"ref": ref, "field": "channel"}))
    end = _run(context, case_dir, operation_id)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_PARAM_INVALID")
    assert set(_definitions(case_dir)) == before
    assert not (job_dir(case_dir, operation_id) / "files").exists()
    assert not (job_dir(case_dir, operation_id) / REF_INPUT_FILE).exists()


@pytest.mark.parametrize("extra", [{"path": "dir/sample.bin"}, {"artifact_id": ARTIFACT_ID}], ids=["path", "artifact_id"])
def test_a_derivation_takes_a_reference_or_a_file_never_both(case, extra: dict[str, Any]) -> None:
    context, _case_dir = case
    request = {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        **_carve(0, 1, record={"ref": _ref_of(context, "event_timeline"), "field": "channel"}),
        **extra,
    }
    with pytest.raises(ToolFailure) as caught:
        adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(context, request)
    assert caught.value.error_object.error_code == "E_ADHOC_PARAM_INVALID"


def test_cyberchef_bake_and_speakeasy_emulate_are_accepted_by_reference_as_analyses_and_derivations(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = case
    reference = {"record": {"ref": _ref_of(context, "event_timeline"), "field": "channel"}}
    recipe = {"recipe": [{"op": "To Hex", "args": ["Space", 0]}]}
    for tool, args, start in (
        ("cyberchef.bake", recipe, adhoc_derivation.START_ADHOC_DERIVATION_TOOL),
        ("cyberchef.bake", recipe, adhoc_memory.START_MEMORY_PLUGIN_TOOL),
        ("speakeasy.emulate", {"format": "pe"}, adhoc_derivation.START_ADHOC_DERIVATION_TOOL),
        ("speakeasy.emulate", {"format": "pe"}, adhoc_memory.START_MEMORY_PLUGIN_TOOL),
    ):
        with monkeypatch.context() as patched:
            _spawn_with(patched, "idle")
            accepted = start.handler(context, {"case_id": CASE_ID, "host_id": HOST_ID, "tool": tool, "args": args, "input_ref": reference})
        job = read_job(case_dir, accepted.operation_id)
        assert (job["tool"], job["artifact_id"]) == (tool, ARTIFACT_ID)
        assert "path" not in job
        assert job["input_ref"]["record"]["field"] == "channel"
        assert job["input_ref"]["record"]["ref"]["host_id"] == HOST_ID


def test_cyberchef_refuses_its_own_range_beside_a_reference_in_a_derivation_too(case) -> None:
    context, _case_dir = case
    reference = {"record": {"ref": _ref_of(context, "event_timeline"), "field": "channel"}}
    for name in ("input", "offset", "length"):
        request = {
            "case_id": CASE_ID,
            "host_id": HOST_ID,
            "tool": "cyberchef.bake",
            "args": {"recipe": [{"op": "To Hex"}], name: 1},
            "input_ref": reference,
        }
        with pytest.raises(ToolFailure) as caught:
            adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(context, request)
        assert caught.value.error_object.details["conflicts_with"] == f"args.{name}"


def test_a_derivation_by_reference_does_not_take_the_volatility_dump_tools(case) -> None:
    context, _case_dir = case
    request = {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        "tool": "windows.vadinfo.VadInfo",
        "args": {"pid": 1, "address": 0},
        "input_ref": {"record": {"ref": "x", "field": "f"}},
    }
    with pytest.raises(ToolFailure) as caught:
        adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(context, request)
    assert caught.value.error_object.error_code == "E_ADHOC_PARAM_INVALID"


def test_a_ref_input_that_cannot_be_removed_fails_the_derivation_before_anything_is_registered(case, monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path as _Path  # noqa: PLC0415

    context, case_dir = case
    before = set(_definitions(case_dir))
    operation_id = _start(context, monkeypatch, **_carve(0, 4, record={"ref": _ref_of(context, "event_timeline"), "field": "channel"}))
    real_unlink = _Path.unlink

    def refuse(self: _Path, missing_ok: bool = False) -> None:  # noqa: FBT001, FBT002 -- Path.unlink's own signature
        if self.name == REF_INPUT_FILE:
            raise PermissionError(13, "denied")
        real_unlink(self, missing_ok=missing_ok)

    with monkeypatch.context() as patched:
        patched.setattr(_Path, "unlink", refuse)
        end = _run(context, case_dir, operation_id)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_INTERNAL")
    assert set(_definitions(case_dir)) == before  # the file went before the registration, which cannot be undone
    assert "dump_artifact_id" not in {key for key, value in read_job(case_dir, operation_id).items() if value}
    assert not (job_dir(case_dir, operation_id) / "files").exists()


def test_a_cyberchef_error_that_quotes_the_referenced_value_is_not_recorded(case, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.runners.files import cyberchef_job  # noqa: PLC0415

    context, case_dir = case
    operation_id = _start(
        context,
        monkeypatch,
        tool="cyberchef.bake",
        args={"recipe": [{"op": "To Hex", "args": ["Space", 0]}]},
        input_ref={"record": {"ref": _ref_of(context, "event_timeline"), "field": "channel"}},
    )
    progress = type("Progress", (), {"extra_fields": {}})()
    result = {"ok": False, "kind": "error", "operation": "To Hex", "error_name": "OperationError", "message": f"cannot read {VALUE}"}
    for keep, recorded in ((True, True), (False, False)):
        progress.extra_fields.clear()
        with pytest.raises(Exception, match="rejected the operation"):
            cyberchef_job._outcome(  # noqa: SLF001 -- the failure branch is checked on its own: Node.js is not installed here
                job_dir(case_dir, operation_id),
                result,
                progress,
                max_memory_mb=1,
                max_output=1,
                max_files=1,
                derivation=True,
                server_paths=[],
                keep_tool_error=keep,
            )
        assert ("tool_error" in progress.extra_fields) is recorded


def _carve_with_unlink(case: Any, monkeypatch: pytest.MonkeyPatch, works: int) -> tuple[Any, Path, str, set[str]]:  # noqa: ANN401 -- the fixture's pair
    """Run a carve by reference in which the unlink of ``ref-input.bin`` works ``works`` times and then fails; returns the end, case, operation and the artifacts before."""
    from pathlib import Path as _Path  # noqa: PLC0415

    context, case_dir = case
    before = set(_definitions(case_dir))
    operation_id = _start(context, monkeypatch, **_carve(0, 4, record={"ref": _ref_of(context, "event_timeline"), "field": "channel"}))
    real_unlink = _Path.unlink
    attempts = {"n": 0}

    def flaky(self: _Path, missing_ok: bool = False) -> None:  # noqa: FBT001, FBT002 -- Path.unlink's own signature
        if self.name == REF_INPUT_FILE:
            attempts["n"] += 1
            if attempts["n"] > works:
                raise PermissionError(13, "denied")
        real_unlink(self, missing_ok=missing_ok)

    with monkeypatch.context() as patched:
        patched.setattr(_Path, "unlink", flaky)
        end = _run(context, case_dir, operation_id)
    assert attempts["n"] == 1  # the one handle removes the file once, whichever path reaches it first
    return end, case_dir, operation_id, before


def test_a_failed_removal_is_counted_once_whichever_paths_reach_the_file(case, monkeypatch: pytest.MonkeyPatch) -> None:
    end, case_dir, operation_id, before = _carve_with_unlink(case, monkeypatch, works=0)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_INTERNAL")
    assert set(_definitions(case_dir)) == before
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        details = conn.execute(
            "SELECT details FROM operation_entries WHERE operation_id = ? AND event_type = 'adhoc_derivation_finish'", (operation_id,)
        ).fetchone()[0]
    assert json.loads(details)["temporary_files_left"] == 1


def test_a_removal_that_worked_before_the_promotion_leaves_nothing_to_fail_after_it(case, monkeypatch: pytest.MonkeyPatch) -> None:
    end, case_dir, _operation_id, before = _carve_with_unlink(case, monkeypatch, works=1)
    assert end.end is AdhocJobEnd.COMPLETED  # no second, fallible cleanup runs after the registration
    assert len(set(_definitions(case_dir)) - before) == 1
