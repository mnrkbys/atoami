# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``carve.range`` (docs/design/14-quality-and-ops.md 14.54: CRV-001 to CRV-007, CRV-010, CRV-012 to CRV-014).

Acceptance goes through ``start_adhoc_derivation`` with the detached worker replaced; the worker runs in this process.
The input is a ``file_collection`` or ``derived_files`` registered over real files, since no run is needed to carve.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.core import adhoc_jobs, adhoc_launch, operation_control
from atoami.core.adhoc_jobs import read_job
from atoami.core.case import load_case_manifest
from atoami.core.integrity import integrity_table_path
from atoami.core.operation_control import request_cancel
from atoami.core.operation_log import operation_log_path
from atoami.mcp import adhoc_derivation, adhoc_memory
from atoami.mcp.evidence_files import LIST_EVIDENCE_FILES_TOOL
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, give_table, write_files
from tests.mcp_harness import make_context, operation_status, write_case, write_lock
from tests.test_file_job_exclusion import _file_job
from tests.test_mcp_adhoc_memory import _access_rows, _dispatched, _failure, _spawn_with

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

COLLECTION = "file_collection-001"
DERIVED = "derived_files-001"
EXTRACTED = "file_collection-002"
CONTENT = bytes(range(256)) * 4  # 1024 bytes, each position holding a distinguishable value
PATH = "dir/sample.bin"


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the 5-second start watch from costing the suite real time."""
    monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_launch, "_START_POLL_SECONDS", 0.02)


def _case(tmp_path: Path) -> tuple[McpContext, Path, dict[str, Path]]:
    """A case with a direct ``file_collection``, a ``derived_files`` (both holding the file), an extraction's ``file_collection``, a ``registry_dir``, a ``disk_image`` and a ``memory_dir``."""
    roots = {
        name: write_files(tmp_path / "evidence" / name, {PATH: CONTENT})
        for name in (COLLECTION, DERIVED, EXTRACTED, "registry_dir-001", "memory_dir-001")
    }
    image = tmp_path / "evidence" / "disk.raw"
    image.write_bytes(CONTENT)
    artifacts = [
        artifact_entry(COLLECTION, "file_collection", roots[COLLECTION]),
        artifact_entry(
            DERIVED,
            "derived_files",
            roots[DERIVED],
            metadata={"derived_from": {"artifact_id": "memory_dir-001", "operation_id": "op-0", "tool": "windows.vadinfo.VadInfo", "args": {}}},
        ),
        artifact_entry(
            EXTRACTED,
            "file_collection",
            roots[EXTRACTED],
            metadata={"derived_from": {"artifact_id": "disk_image-001", "partition_key": "p1"}},
        ),
        artifact_entry("registry_dir-001", "registry_dir", roots["registry_dir-001"]),
        artifact_entry("disk_image-001", "disk_image", image),
        artifact_entry("memory_dir-001", "memory_dir", roots["memory_dir-001"]),
    ]
    case_dir = write_case(tmp_path / "cases", CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": artifacts}])
    for name in (COLLECTION, DERIVED):
        give_table(case_dir, roots[name], name)
    return make_context(tmp_path / "cases"), case_dir, roots


def _with_volatility(context: McpContext, tmp_path: Path) -> McpContext:
    """``context`` with a ``tools.yaml`` that names an empty file as Volatility: acceptance looks for the executable and no test runs it."""
    stub = tmp_path / "stub-volatility"
    stub.write_text("", encoding="utf-8")
    path = tmp_path / "tools.yaml"
    path.write_text(yaml.safe_dump({"tools": {"volatility3": str(stub)}}), encoding="utf-8")
    return replace(context, tools_config_path=path)


def _arguments(offset: int = 16, length: int = 100, **overrides: object) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        "artifact_id": COLLECTION,
        "path": PATH,
        "tool": "carve.range",
        "args": {"offset": offset, "length": length},
    }
    arguments.update(overrides)
    return arguments


def _start(context: McpContext, **overrides: object) -> Any:  # noqa: ANN401 -- the tool's result model
    return _dispatched(adhoc_derivation.START_ADHOC_DERIVATION_TOOL, context, _arguments(**overrides))


def _nothing_accepted(case_dir: Path) -> bool:
    return adhoc_jobs._job_directories(case_dir) == []  # noqa: SLF001


def _run(case_dir: Path, operation_id: str, tmp_path: Path) -> Any:  # noqa: ANN401 -- the worker's result
    return run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=tmp_path / "tools.yaml",
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=30.0,
        max_rows=1000,
    )


def _accept_and_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **overrides: object) -> tuple[McpContext, Path, str, Any]:
    context, case_dir, _ = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, **overrides).operation_id
    return context, case_dir, operation_id, _run(case_dir, operation_id, tmp_path)


def _definitions(case_dir: Path) -> dict[str, Any]:
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    return {artifact["artifact_id"]: artifact for artifact in manifest["hosts"][0]["artifacts"]}


def _finish(case_dir: Path, operation_id: str) -> tuple[str, str | None, dict[str, Any]]:
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        status, code, details = conn.execute(
            "SELECT result_status, error_code, details FROM operation_entries WHERE operation_id = ? AND event_type = 'adhoc_derivation_finish'",
            (operation_id,),
        ).fetchone()
    return status, code, json.loads(details) if details else {}


# --- CRV-001: the arguments -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        pytest.param({"length": 10}, id="no-offset"),
        pytest.param({"offset": 0}, id="no-length"),
        pytest.param({"offset": -1, "length": 10}, id="negative-offset"),
        pytest.param({"offset": 0, "length": 0}, id="zero-length"),
        pytest.param({"offset": "0", "length": 10}, id="offset-not-an-integer"),
        pytest.param({"offset": 0, "length": 1.5}, id="length-not-an-integer"),
        pytest.param({"offset": True, "length": 10}, id="boolean-offset"),
        pytest.param({"offset": 0, "length": 10, "end": 10}, id="argument-not-in-the-table"),
        pytest.param({"offset": 0, "length": len(CONTENT) + 1}, id="one-past-the-end"),
        pytest.param({"offset": len(CONTENT), "length": 1}, id="starts-at-the-end"),
    ],
)
def test_arguments_the_table_or_the_file_refuses_accept_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: dict[str, Any]) -> None:
    context, case_dir, _ = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")

    failure = _failure(lambda: _start(context, args=args))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert _nothing_accepted(case_dir)


def test_a_range_past_the_end_names_the_file_size_and_is_not_cut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")

    failure = _failure(lambda: _start(context, args={"offset": 1000, "length": 25}))

    assert failure.error_object.details["file_size"] == len(CONTENT)
    assert _nothing_accepted(case_dir)
    # The last byte is inside the file: the range that ends exactly at the end is accepted.
    assert _start(context, args={"offset": 1000, "length": 24}).operation_id


def test_max_bytes_bounds_the_length_and_cannot_be_raised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = _case(tmp_path)
    context = replace(context, mcp_config=context.mcp_config.model_copy(deep=True))
    context.mcp_config.mcp.adhoc.carve.max_bytes = 50
    _spawn_with(monkeypatch, "idle")

    for overrides in ({"args": {"offset": 0, "length": 51}}, {"max_bytes": 51}, {"max_bytes": 0}, {"max_bytes": "9"}, {"max_bytes": 10}):
        assert _failure(lambda overrides=overrides: _start(context, **overrides)).error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert _nothing_accepted(case_dir)

    operation_id = _start(context, args={"offset": 0, "length": 50}).operation_id
    assert read_job(case_dir, operation_id)["max_bytes"] == 50
    assert read_job(case_dir, _start(context, args={"offset": 0, "length": 5}, max_bytes=5).operation_id)["max_bytes"] == 5


# --- CRV-002: the target ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        pytest.param({"path": None}, "E_ADHOC_PARAM_INVALID", id="no-path"),
        pytest.param({"path": "dir"}, "E_ADHOC_PARAM_INVALID", id="directory"),
        pytest.param({"path": "dir/missing.bin"}, "E_EVIDENCE_NOT_FOUND", id="missing"),
        pytest.param({"path": "dir/../dir/sample.bin"}, "E_EVIDENCE_PATH_INVALID", id="dot-dot"),
        pytest.param({"tool": "windows.memmap.Memmap", "args": {"pid": 4}}, "E_ADHOC_PARAM_INVALID", id="path-with-a-volatility-tool"),
    ],
)
def test_a_target_that_is_not_one_file_of_the_artifact_accepts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overrides: dict[str, Any], code: str
) -> None:
    context, case_dir, _ = _case(tmp_path)
    context = _with_volatility(context, tmp_path)
    _spawn_with(monkeypatch, "idle")
    arguments = _arguments(**overrides)
    if arguments["path"] is None:
        del arguments["path"]

    failure = _failure(lambda: _dispatched(adhoc_derivation.START_ADHOC_DERIVATION_TOOL, context, arguments))

    assert failure.error_object.error_code == code
    assert _nothing_accepted(case_dir)


def test_the_analysis_tool_does_not_take_carve_range(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = _case(tmp_path)
    context = _with_volatility(context, tmp_path)
    _spawn_with(monkeypatch, "idle")

    assert "carve.range" not in adhoc_memory.START_MEMORY_PLUGIN_TOOL.properties["tool"]["enum"]
    assert "carve.range" in adhoc_derivation.START_ADHOC_DERIVATION_TOOL.properties["tool"]["enum"]
    failure = _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments()))
    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert _nothing_accepted(case_dir)


# --- CRV-003: the input -----------------------------------------------------------------------------------------------------


def test_any_artifact_an_analysis_reads_can_be_carved_from_an_extraction_included_but_not_a_disk_image_or_memory_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CRV-003 / REF-010: the input is what a file analysis reads (ADR-0201), so an extraction's files are in; a ``disk_image`` and a ``memory_dir`` are not read as a file."""
    context, case_dir, roots = _case(tmp_path)
    context = replace(context, mcp_config=context.mcp_config.model_copy(deep=True))
    context.mcp_config.mcp.adhoc.files.max_concurrent = 5
    _spawn_with(monkeypatch, "idle")
    names = (COLLECTION, DERIVED, EXTRACTED, "registry_dir-001")

    accepted = [_start(context, artifact_id=name).operation_id for name in names]
    assert {read_job(case_dir, operation_id)["artifact_id"] for operation_id in accepted} == set(names)

    for refused in ("disk_image-001", "memory_dir-001"):
        failure = _failure(lambda refused=refused: _start(context, artifact_id=refused))
        assert (failure.error_object.error_code, failure.error_object.details["field"]) == ("E_ADHOC_PARAM_INVALID", "artifact_id")
    assert len(adhoc_jobs._job_directories(case_dir)) == len(names)  # noqa: SLF001

    # The type is refused before the files are looked for: the same answer when the registered memory image is gone.
    shutil.rmtree(roots["memory_dir-001"])
    failure = _failure(lambda: _start(context, artifact_id="memory_dir-001"))
    assert (failure.error_object.error_code, failure.error_object.details["field"]) == ("E_ADHOC_PARAM_INVALID", "artifact_id")


# --- CRV-004, CRV-005: the output and its registration -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("offset", "length"),
    [
        pytest.param(16, 100, id="in-the-middle"),
        pytest.param(0, len(CONTENT), id="the-whole-file"),
        pytest.param(len(CONTENT) - 1, 1, id="the-last-byte"),
    ],
)
def test_the_range_is_written_byte_for_byte_and_registered_under_the_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offset: int, length: int
) -> None:
    context, case_dir, operation_id, end = _accept_and_run(tmp_path, monkeypatch, args={"offset": offset, "length": length}, basis=[])

    assert end.end is AdhocJobEnd.COMPLETED
    entity = case_dir / HOST_ID / "dumped" / COLLECTION / "derived_files-002"
    assert [path.name for path in entity.iterdir()] == [f"carve.{offset}.{length}.bin"]
    assert (entity / f"carve.{offset}.{length}.bin").read_bytes() == CONTENT[offset : offset + length]
    manifest = json.loads((entity.parent / "derived_files-002.json").read_text(encoding="utf-8"))
    (row,) = manifest["rows"]
    assert row["offset"] == offset
    assert row["length"] == length
    assert row["file_output"] == f"carve.{offset}.{length}.bin"
    import hashlib  # noqa: PLC0415 -- used by this test only

    assert row["sha256"] == hashlib.sha256(CONTENT[offset : offset + length]).hexdigest()
    assert (manifest["source_artifact_id"], manifest["source_path"], manifest["tool"]) == (COLLECTION, PATH, "carve.range")
    assert manifest["input_sha256"] == hashlib.sha256(CONTENT).hexdigest()


def test_the_definition_names_the_input_the_path_and_the_basis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CRV-005 (and the status of CRV-014): ``derived_artifact_ids`` in the status, the scope still the input."""
    context, case_dir, _ = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    # What a basis names is checked against the stored analyses of the case (06章「根拠の記録」); that check is not this test's subject.
    monkeypatch.setattr(adhoc_memory, "_validated_basis", lambda _case_dir, basis: [dict(entry) for entry in basis])
    operation_id = _start(context, basis=[{"operation_id": "op-seen", "row": 3}]).operation_id

    assert _run(case_dir, operation_id, tmp_path).end is AdhocJobEnd.COMPLETED

    entry = _definitions(case_dir)["derived_files-002"]
    assert entry["type"] == "derived_files"
    assert entry["path"] == f"{HOST_ID}/dumped/{COLLECTION}/derived_files-002"
    assert entry["metadata"]["path_base"] == "case_root"
    assert entry["metadata"]["derived_from"] == {
        "artifact_id": COLLECTION,
        "operation_id": operation_id,
        "tool": "carve.range",
        "path": PATH,
        "args": {"offset": 16, "length": 100},
        "basis": [{"operation_id": "op-seen", "row": 3}],
    }
    assert integrity_table_path(case_dir, HOST_ID, "derived_files-002").exists()
    status = operation_status(context, CASE_ID, operation_id)
    assert (status.state, status.derived_artifact_ids, status.scope.artifact_id) == ("completed", ["derived_files-002"], COLLECTION)
    assert read_job(case_dir, operation_id)["artifact_id"] == COLLECTION


def test_a_carve_from_a_carve_is_accepted_and_registered_under_the_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CRV-011 (the chain): the second job reads the file the first one wrote."""
    context, case_dir, _, end = _accept_and_run(tmp_path, monkeypatch, args={"offset": 16, "length": 100})
    assert end.end is AdhocJobEnd.COMPLETED
    carved = "derived_files-002"

    follow = _start(context, artifact_id=carved, path="carve.16.100.bin", args={"offset": 4, "length": 10}).operation_id

    assert _run(case_dir, follow, tmp_path).end is AdhocJobEnd.COMPLETED
    chained = "derived_files-003"
    assert _definitions(case_dir)[chained]["metadata"]["derived_from"]["artifact_id"] == carved
    assert (case_dir / HOST_ID / "dumped" / carved / chained / "carve.4.10.bin").read_bytes() == CONTENT[16 + 4 : 16 + 14]


# --- CRV-006: the integrity of the input ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("change", ["bytes", "size"])
def test_an_input_that_changed_after_acceptance_ends_the_job_and_registers_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    context, case_dir, roots = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context).operation_id
    target = roots[COLLECTION] / PATH
    target.write_bytes(b"\xff" * len(CONTENT) if change == "bytes" else CONTENT[:-1])

    end = _run(case_dir, operation_id, tmp_path)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_INPUT_HASH_MISMATCH")
    assert set(_definitions(case_dir)) == {COLLECTION, DERIVED, EXTRACTED, "registry_dir-001", "disk_image-001", "memory_dir-001"}
    assert not (case_dir / HOST_ID / "dumped").exists()
    assert not (adhoc_jobs.job_dir(case_dir, operation_id) / "files").exists()


# --- CRV-007: where the file came from -----------------------------------------------------------------------------------------


def test_list_evidence_files_names_the_input_file_and_the_range(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, operation_id, end = _accept_and_run(tmp_path, monkeypatch)
    assert end.end is AdhocJobEnd.COMPLETED
    carved = next(name for name in _definitions(case_dir) if name.startswith("derived_files") and name != DERIVED)
    import hashlib  # noqa: PLC0415 -- used by this test only

    listed = LIST_EVIDENCE_FILES_TOOL.handler(context, {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": carved})
    dumped = listed.model_dump(mode="json")

    assert dumped["dump"]["source_artifact_id"] == COLLECTION
    assert dumped["dump"]["source_path"] == PATH
    assert dumped["dump"]["source_sha256"] == hashlib.sha256(CONTENT).hexdigest()
    assert dumped["dump"]["tool"] == "carve.range"
    assert dumped["dump"]["args"] == {"offset": 16, "length": 100}
    assert dumped["dump"]["basis"] == []
    (item,) = dumped["items"]
    assert (item["path"], item["dump"]) == ("carve.16.100.bin", {"offset": 16, "length": 100})
    assert item["zero_pages"] == 0  # the bytes of ``CONTENT`` below the carved range are not all zero
    assert operation_id


# --- CRV-010, CRV-012: exclusion, availability and the limit -------------------------------------------------------------------


def test_a_job_is_refused_while_a_delete_or_replace_holds_the_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    write_lock(case_dir, operation="replace-artifact", write_hosts=[HOST_ID])

    failure = _failure(lambda: _start(context))

    assert failure.error_object.error_code == "E_STATE_CONFLICT_RUNNING"
    assert _nothing_accepted(case_dir)


def test_extract_does_not_hold_a_carve_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The input of a carve is not an extraction, so ``extract`` and ``prune-extracted`` do not exclude it."""
    context, case_dir, _ = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    write_lock(case_dir, operation="extract", write_hosts=[])

    assert _start(context).operation_id


def test_the_tool_is_unavailable_when_switched_off_and_needs_no_tool_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    assert _start(context).operation_id  # tools.yaml is not even read

    off = replace(context, mcp_config=context.mcp_config.model_copy(deep=True))
    off.mcp_config.mcp.adhoc.carve.enabled = False
    failure = _failure(lambda: _start(off))

    assert failure.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert len(adhoc_jobs._job_directories(case_dir)) == 1  # noqa: SLF001


def test_carve_jobs_count_with_the_file_jobs_against_files_max_concurrent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = _case(tmp_path)
    limited = replace(context, mcp_config=context.mcp_config.model_copy(deep=True))
    limited.mcp_config.mcp.adhoc.files.max_concurrent = 2
    _spawn_with(monkeypatch, "idle")
    _file_job(case_dir, "op-scan", COLLECTION, host_id=HOST_ID, finished=False, path=PATH)

    first = _start(limited).operation_id
    full = _failure(lambda: _start(limited))

    assert full.error_object.error_code == "E_ADHOC_JOB_LIMIT"
    assert sorted(full.error_object.details["running_operation_ids"]) == sorted(["op-scan", first])


# --- CRV-013, CRV-014: cancellation and the records ----------------------------------------------------------------------------


def test_a_request_to_stop_before_the_copy_ends_the_job_with_nothing_registered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context).operation_id
    request_cancel(case_dir=case_dir, operation_id=operation_id, actor_username="tester")

    end = _run(case_dir, operation_id, tmp_path)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_CANCELED_BY_USER")
    assert set(_definitions(case_dir)) == {COLLECTION, DERIVED, EXTRACTED, "registry_dir-001", "disk_image-001", "memory_dir-001"}
    assert not (adhoc_jobs.job_dir(case_dir, operation_id) / "files").exists()


def test_a_request_to_stop_between_two_chunks_is_seen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The copy asks before every chunk, so a long carve stops: the second question is the one answered with a stop."""
    from atoami.runners.files import carve  # noqa: PLC0415 -- the chunk size is this test's subject

    context, case_dir, _ = _case(tmp_path)
    monkeypatch.setattr(carve, "CHUNK_BYTES", 10)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, args={"offset": 0, "length": 100}).operation_id
    asked: list[int] = []
    from atoami.runners.memory import adhoc_worker  # noqa: PLC0415 -- the worker's own check is replaced

    real = adhoc_worker._raise_if_canceled_before  # noqa: SLF001

    def stop_on_the_third_question(what: str) -> None:
        asked.append(len(asked))
        if len(asked) == 3:
            request_cancel(case_dir=case_dir, operation_id=operation_id, actor_username="tester")
            # The worker looks at the request at most once per poll interval; the request is to be seen at this question.
            operation_control._poll_cache.reset()  # noqa: SLF001
        real(what)

    monkeypatch.setattr(adhoc_worker, "_raise_if_canceled_before", stop_on_the_third_question)

    end = _run(case_dir, operation_id, tmp_path)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_CANCELED_BY_USER")
    assert len(asked) == 3  # asked before every chunk; the third question saw the request
    assert set(_definitions(case_dir)) == {COLLECTION, DERIVED, EXTRACTED, "registry_dir-001", "disk_image-001", "memory_dir-001"}
    assert not (adhoc_jobs.job_dir(case_dir, operation_id) / "files").exists()


def test_the_records_name_the_package_as_the_tool_and_carry_the_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.version import get_version  # noqa: PLC0415 -- used by this test only

    context, case_dir, _ = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context, max_bytes=500).operation_id
    assert _run(case_dir, operation_id, tmp_path).end is AdhocJobEnd.COMPLETED

    (access,) = [row for row in _access_rows(case_dir) if row["event_type"] == "adhoc_query"]
    assert access["tool"] == "atoami"
    assert access["args"] == {
        "tool": "carve.range",
        "path": PATH,
        "args": {"offset": 16, "length": 100},
        "max_bytes": 500,
        "operation_id": operation_id,
    }
    status, code, details = _finish(case_dir, operation_id)
    import hashlib  # noqa: PLC0415 -- used by this test only

    assert (status, code) == ("success", None)
    assert details["tool"] == "carve.range"
    assert details["tool_version"] == get_version()
    assert details["input_sha256"] == hashlib.sha256(CONTENT).hexdigest()
    assert (details["dump_artifact_id"], details["file_count"], details["total_bytes"]) == ("derived_files-002", 1, 100)
    job = read_job(case_dir, operation_id)
    assert (job["dump_artifact_id"], job["file_count"], job["total_bytes"], job["tool_version"]) == ("derived_files-002", 1, 100, get_version())
    assert load_case_manifest(case_dir / "case.yaml", base_dir=case_dir.parent) is not None


def test_list_artifacts_names_the_input_of_a_carve_without_its_path_or_arguments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CRV-011: the path names a file of the evidence and the arguments are long; both are in ``list_evidence_files`` only."""
    from tests.mcp_harness import ok  # noqa: PLC0415 -- used by this test only

    context, case_dir, operation_id, end = _accept_and_run(tmp_path, monkeypatch)
    assert end.end is AdhocJobEnd.COMPLETED

    items = ok(context, "list_artifacts", {"case_id": CASE_ID, "host_id": HOST_ID, "type": "derived_files"})["items"]

    carved = next(item for item in items if item["artifact_id"] == "derived_files-002")
    assert carved["derived_from"] == {"artifact_id": COLLECTION, "operation_id": operation_id, "tool": "carve.range"}


# --- what the copy blames: the evidence for a failure of the input, the write for a failure of the output ------------------------


def _fail_open(monkeypatch: pytest.MonkeyPatch, *, mode: str, name_starts: str, error: OSError) -> None:
    """Make ``Path.open`` raise ``error`` for files whose name starts with ``name_starts`` opened in ``mode``, once the input was verified."""
    from pathlib import Path as RealPath  # noqa: PLC0415 -- the class whose method is replaced

    from atoami.runners.memory import adhoc_worker  # noqa: PLC0415 -- the worker's input check marks "after verification"

    real_open, real_verified = RealPath.open, adhoc_worker.verified_input
    verified: list[bool] = []

    def verified_input(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- forwards the worker's own call
        result = real_verified(*args, **kwargs)
        verified.append(True)
        return result

    def failing_open(self: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- forwards pathlib's own call
        opened_in = kwargs.get("mode", args[0] if args else "r")
        if verified and opened_in == mode and self.name.startswith(name_starts):
            raise error
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(adhoc_worker, "verified_input", verified_input)
    monkeypatch.setattr(RealPath, "open", failing_open)


@pytest.mark.parametrize(
    ("mode", "name", "error", "code"),
    [
        pytest.param("rb", "sample.bin", PermissionError(13, "Permission denied"), "E_EVIDENCE_UNREADABLE", id="the-input-cannot-be-read"),
        pytest.param("wb", "carve.", PermissionError(13, "Permission denied"), "E_INTERNAL", id="the-output-cannot-be-written"),
        pytest.param("wb", "carve.", OSError(28, "No space left on device"), "E_DISK_FULL", id="the-disk-is-full"),
    ],
)
def test_a_failure_is_blamed_on_the_evidence_only_when_the_input_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, name: str, error: OSError, code: str
) -> None:
    context, case_dir, _ = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    operation_id = _start(context).operation_id
    _fail_open(monkeypatch, mode=mode, name_starts=name, error=error)

    end = _run(case_dir, operation_id, tmp_path)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, code)
    assert set(_definitions(case_dir)) == {COLLECTION, DERIVED, EXTRACTED, "registry_dir-001", "disk_image-001", "memory_dir-001"}
    assert not (adhoc_jobs.job_dir(case_dir, operation_id) / "files").exists()
