# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ``registry`` form of ``input_ref``: the wiring of the hive reader into acceptance and the worker (14.71 REF-004, REF-005, REF-008 for this form).

The reader itself is checked in ``test_registry_value_ref``; here a synthetic hive is registered as a ``registry_dir`` and as a ``registry_hive``,
and what is checked is that the value's stored bytes become the input, and how a reference to a hive, key or value that is not there fails.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.core import adhoc_launch
from atoami.core.adhoc_jobs import job_dir, read_job
from atoami.core.operation_log import operation_log_path
from atoami.mcp import adhoc_derivation, adhoc_memory, adhoc_result
from atoami.mcp.errors import ToolFailure
from atoami.runners.files.ref_input import REF_INPUT_FILE
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, write_files
from tests.synthetic_hive import REG_BINARY, Key, build_hive
from tests.test_file_jobs import _arguments, _fake_yr, _file_case  # noqa: PLC2701 -- the shared stub and its helpers
from tests.test_mcp_adhoc_memory import _spawn_with  # noqa: PLC2701

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

REG_SZ = 1
ROOT = "ROOT"
DIR_ARTIFACT = "registry_dir-001"
HIVE_ARTIFACT = "registry_hive-001"
SCRIPT = ("powershell -enc SECRET-REGISTRY-0123".encode("utf-16-le")) + b"\x00\x00"
KEY = f"{ROOT}\\Software\\Vendor"


def _hive() -> bytes:
    root = Key(ROOT)
    vendor = root.add("Software").add("Vendor")
    vendor.values.update(
        {"Script": (REG_SZ, SCRIPT), "Blob": (REG_BINARY, bytes(range(30))), "": (REG_SZ, b"d\x00\x00\x00"), "(default)": (REG_BINARY, b"literal")}
    )
    return build_hive(root)


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_launch, "_START_POLL_SECONDS", 0.02)


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[McpContext, Path, Path]:
    """A file case with a stub ``yr``, plus a ``registry_dir`` (hives under ``config/``) and a ``registry_hive``; returns the context, the case and the dir's root."""
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {"output": []})
    context, case_dir, _root = _file_case(tmp_path, yr)
    directory = write_files(tmp_path / "evidence" / DIR_ARTIFACT, {"config/SOFTWARE": _hive(), "config/notes.txt": b"not a hive"})
    single = write_files(tmp_path / "evidence" / HIVE_ARTIFACT, {"NTUSER.DAT": _hive()}) / "NTUSER.DAT"
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    manifest["hosts"][0]["artifacts"] += [
        artifact_entry(DIR_ARTIFACT, "registry_dir", directory),
        artifact_entry(HIVE_ARTIFACT, "registry_hive", single),
    ]
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    context.mcp_config.mcp.adhoc.files.max_concurrent = 1000
    return context, case_dir, directory


def _registry(artifact: str = DIR_ARTIFACT, *, path: str | None = "config/SOFTWARE", key: str = KEY, name: str = "Script") -> dict[str, Any]:
    body = {"artifact_id": artifact, "key_path": key, "value_name": name, **({"path": path} if path is not None else {})}
    return {"registry": body}


def _analysis(context: McpContext, monkeypatch: pytest.MonkeyPatch, reference: dict[str, Any]) -> str:
    request = {k: v for k, v in _arguments().items() if k not in {"artifact_id", "path"}}
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        return str(adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, {**request, "input_ref": reference}).operation_id)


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


def _finish(case_dir: Path, operation_id: str) -> dict[str, Any]:
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        details = conn.execute(
            "SELECT details FROM operation_entries WHERE operation_id = ? AND event_type = 'adhoc_analysis_finish'", (operation_id,)
        ).fetchone()[0]
    return json.loads(details)


def _refused(context: McpContext, reference: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    request = {k: v for k, v in _arguments().items() if k not in {"artifact_id", "path"}}
    with pytest.raises(ToolFailure) as caught:
        adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, {**request, "input_ref": reference})
    return caught.value.error_object.error_code, caught.value.error_object.details


def test_the_stored_bytes_of_a_value_in_a_registry_dir_become_the_input_of_a_derivation(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _root = case
    request = {"case_id": CASE_ID, "host_id": HOST_ID, "tool": "carve.range", "args": {"offset": 0, "length": len(SCRIPT)}, "input_ref": _registry()}
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(context, request).operation_id
    assert read_job(case_dir, operation_id)["artifact_id"] == DIR_ARTIFACT
    assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    derived = next(a for a in manifest["hosts"][0]["artifacts"] if a["artifact_id"].startswith("derived_files-"))
    carved = case_dir / HOST_ID / "dumped" / DIR_ARTIFACT / derived["artifact_id"] / f"carve.0.{len(SCRIPT)}.bin"
    assert carved.read_bytes() == SCRIPT  # the stored UTF-16 bytes with their terminator, not a decoded string
    assert (derived["metadata"]["derived_from"]["input_sha256"], derived["metadata"]["derived_from"]["input_length"]) == (
        hashlib.sha256(SCRIPT).hexdigest(),
        len(SCRIPT),
    )
    assert derived["metadata"]["derived_from"]["input_ref"] == _registry()


def test_a_registry_hive_is_one_hive_and_takes_no_path(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _root = case
    operation_id = _analysis(context, monkeypatch, _registry(HIVE_ARTIFACT, path=None, name="Blob"))
    assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
    job = read_job(case_dir, operation_id)
    assert (job["input_sha256"], job["input_length"]) == (hashlib.sha256(bytes(range(30))).hexdigest(), 30)
    assert not (job_dir(case_dir, operation_id) / REF_INPUT_FILE).exists()
    assert _finish(case_dir, operation_id)["input_ref"] == _registry(HIVE_ARTIFACT, path=None, name="Blob")
    result = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id}).model_dump()["input"]
    assert (result["source"], result["artifact_id"], result["length"]) == ("ref", HIVE_ARTIFACT, 30)


@pytest.mark.parametrize(
    ("name", "expected"),
    [("", b"d\x00\x00\x00"), ("(default)", b"literal")],
    ids=["unnamed default value", "value literally named (default)"],
)
def test_an_empty_name_is_the_unnamed_default_value_and_default_in_parentheses_is_a_name(
    case, monkeypatch: pytest.MonkeyPatch, name: str, expected: bytes
) -> None:
    context, case_dir, _root = case
    operation_id = _analysis(context, monkeypatch, _registry(name=name))
    assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
    assert read_job(case_dir, operation_id)["input_sha256"] == hashlib.sha256(expected).hexdigest()


@pytest.mark.parametrize(
    ("reference", "reason"),
    [
        (_registry(key=f"{ROOT}\\Missing"), "not_found"),
        (_registry(name="NoSuchValue"), "not_found"),
        (_registry(path="config/missing"), "not_found"),
        (_registry(path="config/notes.txt"), "not_found"),
        (_registry(path="config"), "not_found"),
    ],
    ids=["no key", "no value", "no file", "not a hive", "a directory"],
)
def test_a_key_value_or_hive_that_is_not_there_fails_the_job_as_not_found(
    case, monkeypatch: pytest.MonkeyPatch, reference: dict[str, Any], reason: str
) -> None:
    context, case_dir, _root = case
    operation_id = _analysis(context, monkeypatch, reference)
    end = _run(context, case_dir, operation_id)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_REF_INVALID")
    details = _finish(case_dir, operation_id)
    assert details["reason"] == reason
    assert "input_sha256" not in details


def test_a_key_path_without_the_root_name_reads_the_same_value(case, monkeypatch: pytest.MonkeyPatch) -> None:
    """RKR-006: the path below the root is accepted as RECmd's ``--kn`` accepts it."""
    context, case_dir, _root = case
    operation_id = _analysis(context, monkeypatch, _registry(key="Software\\Vendor"))
    assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED


def test_a_missing_key_names_the_hives_root_in_the_end_record(case, monkeypatch: pytest.MonkeyPatch) -> None:
    """RKR-007: the reader's message reaches the investigator as the failed job's end-record message."""
    context, case_dir, _root = case
    operation_id = _analysis(context, monkeypatch, _registry(key="Software\\Missing"))
    assert _run(context, case_dir, operation_id).error_code == "E_ADHOC_REF_INVALID"
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        message = conn.execute(
            "SELECT message FROM operation_entries WHERE operation_id = ? AND event_type = 'adhoc_analysis_finish'", (operation_id,)
        ).fetchone()[0]
    assert f"its root key is named {ROOT!r}" in message


def test_a_dirty_hive_without_logs_is_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    yr, _argvfile = _fake_yr(tmp_path, monkeypatch, {"output": []})
    context, case_dir, _root = _file_case(tmp_path, yr)
    root = Key(ROOT)
    root.add("K").values["V"] = (REG_BINARY, b"x")
    dirty = write_files(tmp_path / "evidence" / "dirty", {"SYSTEM": build_hive(root, dirty=True)}) / "SYSTEM"
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    manifest["hosts"][0]["artifacts"].append(artifact_entry("registry_hive-002", "registry_hive", dirty))
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    operation_id = _analysis(context, monkeypatch, _registry("registry_hive-002", path=None, key=f"{ROOT}\\K", name="V"))
    assert _run(context, case_dir, operation_id).error_code == "E_ADHOC_REF_INVALID"
    assert _finish(case_dir, operation_id)["reason"] == "unreadable"


def test_a_hive_that_changed_after_registration_is_a_hash_mismatch(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, root = case
    operation_id = _analysis(context, monkeypatch, _registry())
    (root / "config" / "SOFTWARE").write_bytes(b"regf" + b"\0" * 4096)
    assert _run(context, case_dir, operation_id).error_code == "E_INPUT_HASH_MISMATCH"


@pytest.mark.parametrize(
    ("reference", "code", "reason"),
    [
        (_registry("registry_dir-999"), "E_ADHOC_REF_INVALID", "not_found"),
        (_registry("file_collection-001", path=None), "E_ADHOC_REF_INVALID", "not_found"),
        (_registry(HIVE_ARTIFACT, path="NTUSER.DAT"), "E_ADHOC_PARAM_INVALID", None),
        (_registry(DIR_ARTIFACT, path=None), "E_ADHOC_PARAM_INVALID", None),
    ],
    ids=["unregistered", "not a registry artifact", "a hive with a path", "a directory without a path"],
)
def test_the_registry_reference_is_checked_at_acceptance(case, reference: dict[str, Any], code: str, reason: str | None) -> None:
    context, _case_dir, _root = case
    refused, details = _refused(context, reference)
    assert refused == code
    assert details.get("reason") == reason


def test_a_reference_to_another_hosts_artifact_is_not_found(case) -> None:
    context, _case_dir, _root = case
    request = {k: v for k, v in _arguments().items() if k not in {"artifact_id", "path"}}
    with pytest.raises(ToolFailure) as caught:
        adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, {**request, "host_id": "OTHER", "input_ref": _registry()})
    assert caught.value.error_object.error_code in {"E_ADHOC_REF_INVALID", "E_INPUT_NOT_FOUND"}


def test_the_records_never_hold_the_value(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _root = case
    operation_id = _analysis(context, monkeypatch, _registry())
    _run(context, case_dir, operation_id)
    secret = b"SECRET-REGISTRY-0123"
    secret_utf16 = secret.decode().encode("utf-16-le")
    for log in (operation_log_path(case_dir), case_dir / "access_log.sqlite"):
        assert not log.exists() or (secret not in log.read_bytes() and secret_utf16 not in log.read_bytes())
    assert secret.decode() not in json.dumps(read_job(case_dir, operation_id))


def _singleton(tmp_path: Path, case_dir: Path, artifact_id: str, file_name: str) -> Path:
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    hive = write_files(tmp_path / "evidence" / artifact_id, {file_name: _hive()}) / file_name
    manifest["hosts"][0]["artifacts"].append(artifact_entry(artifact_id, "registry_hive", hive))
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return hive


def test_a_registered_hive_is_read_whatever_its_file_is_called(case, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _root = case
    _singleton(tmp_path, case_dir, "registry_hive-003", "NTUSER.DAT.LOG1")  # the name of a transaction log, but the registered hive
    operation_id = _analysis(context, monkeypatch, _registry("registry_hive-003", path=None))
    assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
    assert read_job(case_dir, operation_id)["input_sha256"] == hashlib.sha256(SCRIPT).hexdigest()


def test_a_registered_hive_whose_header_changed_is_a_hash_mismatch_not_an_unreadable_hive(
    case, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, case_dir, _root = case
    hive = _singleton(tmp_path, case_dir, "registry_hive-003", "SAM")
    operation_id = _analysis(context, monkeypatch, _registry("registry_hive-003", path=None))
    data = bytearray(hive.read_bytes())
    data[:4] = b"XXXX"
    hive.write_bytes(bytes(data))
    assert _run(context, case_dir, operation_id).error_code == "E_INPUT_HASH_MISMATCH"


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs a file the process is not allowed to read")
def test_a_hive_the_os_will_not_let_us_read_is_unreadable_evidence_not_a_missing_one(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, root = case
    operation_id = _analysis(context, monkeypatch, _registry())
    hive = root / "config" / "SOFTWARE"
    hive.chmod(0)
    try:
        end = _run(context, case_dir, operation_id)
    finally:
        hive.chmod(0o644)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_EVIDENCE_UNREADABLE")


def test_a_transaction_log_of_a_registry_dir_is_no_hive_to_read(case, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, root = case
    (root / "config" / "SOFTWARE.LOG1").write_bytes(_hive())  # begins with regf, as a real log does
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    for artifact in manifest["hosts"][0]["artifacts"]:
        if artifact["artifact_id"] == DIR_ARTIFACT:
            artifact.update(artifact_entry(DIR_ARTIFACT, "registry_dir", root))  # registered with the log in place
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    operation_id = _analysis(context, monkeypatch, _registry(path="config/SOFTWARE.LOG1"))
    end = _run(context, case_dir, operation_id)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_REF_INVALID")
    assert _finish(case_dir, operation_id)["reason"] == "not_found"
