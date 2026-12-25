# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``cyberchef.bake`` jobs run by the worker (docs/design/14-quality-and-ops.md 14.58: CCF-003 to CCF-009, CCF-013).

They run the real Node.js and CyberChef that ``setup-tools install --tool cyberchef`` put under ``tools/`` and are skipped without them
(CCF-012, with real evidence, is by hand). The worker runs in this process; acceptance is as in ``test_cyberchef_acceptance.py``.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.core import adhoc_launch
from atoami.core.adhoc_jobs import job_dir, read_job, result_jsonl_path
from atoami.core.operation_log import operation_log_path
from atoami.mcp import adhoc_derivation, adhoc_memory, adhoc_result
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.cyberchef_support import installed
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, give_table, write_files
from tests.mcp_harness import make_context, operation_status, write_case
from tests.test_mcp_adhoc_memory import _access_rows, _dispatched, _failure, _spawn_with, unavailable_message

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext

pytestmark = pytest.mark.skipif(installed() is None, reason="Node.js and CyberChef are not installed (setup-tools install --tool cyberchef)")

COLLECTION = "file_collection-001"
PATH = "dir/sample.bin"
SECRET_ARG = "SECRET-KEY-ARGUMENT-0123"  # noqa: S105 -- a marker that must never reach a permanent record
SECRET_VALUE = "SECRET-VALUE-COPIED-FROM-AN-EVENT"  # noqa: S105 -- a marker that must never reach a permanent record
#: The limit of a job whose test is not about the limit. Node.js and CyberChef take seconds to start, and many times that when
#: every worker of a parallel run starts them at once (over 60 seconds on Windows with ten).
_JOB_SECONDS = 300.0


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_launch, "_START_POLL_SECONDS", 0.02)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _case(tmp_path: Path, files: dict[str, bytes] | None = None) -> tuple[McpContext, Path]:
    """A case holding a directly registered ``file_collection`` with ``files``, and the real Node.js and CyberChef in ``tools.yaml``."""
    root = write_files(tmp_path / "evidence" / COLLECTION, files or {PATH: b"x" * 64})
    case_dir = write_case(
        tmp_path / "cases",
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry(COLLECTION, "file_collection", root)]}],
    )
    give_table(case_dir, root, COLLECTION)
    node, directory = installed()  # type: ignore[misc]
    tools_yaml = tmp_path / "tools.yaml"
    tools_yaml.write_text(yaml.safe_dump({"tools": {"node": str(node), "cyberchef": str(directory)}}), encoding="utf-8")
    context = replace(make_context(tmp_path / "cases"), tools_config_path=tools_yaml)
    context.mcp_config.mcp.adhoc.files.max_concurrent = 1000  # these tests start several jobs in one case; the limit is not what they check
    return context, case_dir


def _arguments(recipe: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's arguments
    arguments: dict[str, Any] = {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        "artifact_id": COLLECTION,
        "tool": "cyberchef.bake",
        "args": {"recipe": recipe, "input": "", **overrides.pop("args", {})},
    }
    return arguments | overrides


def _value(recipe: list[dict[str, Any]], data: bytes, **overrides: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's arguments
    return _arguments(recipe, args={"input": _b64(data), "input_encoding": "base64"}, **overrides)


def _file(recipe: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's arguments
    arguments = _arguments(recipe, path=PATH, **overrides)
    arguments["args"].pop("input")
    return arguments


def _start(context: McpContext, arguments: dict[str, Any], *, derivation: bool = False) -> str:
    """Accept the request with the detached worker replaced for the span of the acceptance only: the job itself starts Node.js in this process."""
    spec = adhoc_derivation.START_ADHOC_DERIVATION_TOOL if derivation else adhoc_memory.START_MEMORY_PLUGIN_TOOL
    with pytest.MonkeyPatch.context() as patched:
        _spawn_with(patched, "idle")
        return str(_dispatched(spec, context, arguments).operation_id)


def _run(case_dir: Path, operation_id: str, tmp_path: Path, *, timeout: float = _JOB_SECONDS, max_rows: int = 100_000) -> Any:  # noqa: ANN401 -- the worker's result
    return run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=tmp_path / "tools.yaml",
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=timeout,
        max_rows=max_rows,
    )


def _bake(
    tmp_path: Path, arguments: dict[str, Any], *, derivation: bool = False, files: dict[str, bytes] | None = None, **limits: float
) -> tuple[McpContext, Path, str, Any]:
    """Accept the request, apply the config ``limits`` (``timeout`` and ``max_rows`` are the worker's), and run the job."""
    context, case_dir = _case(tmp_path, files)
    for name, value in limits.items():
        if name not in {"timeout", "max_rows"}:
            setattr(context.mcp_config.mcp.adhoc.cyberchef, name, int(value))
    operation_id = _start(context, arguments, derivation=derivation)
    result = _run(case_dir, operation_id, tmp_path, timeout=limits.get("timeout", _JOB_SECONDS), max_rows=int(limits.get("max_rows", 100_000)))
    return context, case_dir, operation_id, result


def _rows(case_dir: Path, operation_id: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in result_jsonl_path(case_dir, operation_id).read_text(encoding="utf-8").splitlines()]


def _finish(case_dir: Path, operation_id: str, kind: str = "adhoc_analysis") -> tuple[str, str | None, str | None, dict[str, Any]]:
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        status, code, message, details = conn.execute(
            "SELECT result_status, error_code, message, details FROM operation_entries WHERE operation_id = ? AND event_type = ?",
            (operation_id, f"{kind}_finish"),
        ).fetchone()
    return status, code, message, json.loads(details) if details else {}


def _no_temporary_files(case_dir: Path, operation_id: str) -> bool:
    return not [
        path for path in job_dir(case_dir, operation_id).iterdir() if path.name.startswith("cyberchef-") and path.suffix in {".json", ".bin", ""}
    ]


# --- CCF-003: an analysis, from a value and from a file range ---------------------------------------------------------------------

UTF16 = [{"op": "From Base64", "args": ["A-Za-z0-9+/=", True, False]}, {"op": "Decode text", "args": ["UTF-16LE (1200)"]}]


def test_the_same_bytes_as_a_value_and_as_a_file_range_give_the_same_rows(tmp_path: Path) -> None:
    """CCF-003: ``From Base64`` then ``Decode text`` (UTF-16LE); ``line`` and ``part`` start at 1, ``text`` is the output's line."""
    text = "first line\nsecond line\n\nfourth"
    encoded = _b64(text.encode("utf-16le")).encode()
    context, case_dir = _case(tmp_path, {PATH: b"..." + encoded + b"..."})
    from_value = _start(context, _arguments(UTF16, args={"input": encoded.decode()}))
    from_file = _start(context, _file(UTF16, args={"offset": 3, "length": len(encoded)}))

    results = [_run(case_dir, operation_id, tmp_path) for operation_id in (from_value, from_file)]

    assert [result.end for result in results] == [AdhocJobEnd.COMPLETED] * 2
    expected = [
        {"line": 1, "part": 1, "text": "first line"},
        {"line": 2, "part": 1, "text": "second line"},
        {"line": 3, "part": 1, "text": ""},
        {"line": 4, "part": 1, "text": "fourth"},
    ]
    assert _rows(case_dir, from_value) == _rows(case_dir, from_file) == expected
    value_result = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": from_value}).model_dump()
    file_result = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": from_file}).model_dump()
    assert value_result["input"] == {
        "artifact_id": COLLECTION,
        "source": "request",
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "length": len(encoded),
    }
    assert value_result["args"]["recipe"] == UTF16
    assert "input" not in value_result["args"]  # the value is shown by what it was, not by itself
    assert (value_result["args"]["input_encoding"], value_result["args"]["input_bytes"], value_result["args"]["input_sha256"]) == (
        "utf8",
        len(encoded),
        hashlib.sha256(encoded).hexdigest(),
    )
    assert file_result["input"]["path"] == PATH
    assert (file_result["input"]["offset"], file_result["input"]["length"]) == (3, len(encoded))
    assert file_result["tool"]["name"] == "CyberChef"
    assert file_result["tool"]["version"].startswith("CyberChef 11.7.0 (Node.js v")
    assert [column["name"] for column in value_result["columns"]] == ["line", "part", "text"]
    assert value_result["content_trust"] == "untrusted_evidence"


def _status_message(context: McpContext, operation_id: str) -> tuple[str, str | None]:
    body = operation_status(context, CASE_ID, operation_id)
    return body.state, body.message


def _status_tool_error(context: McpContext, operation_id: str) -> str | None:
    return operation_status(context, CASE_ID, operation_id).tool_error


TEXT = {"op": "Decode text", "args": ["UTF-8 (65001)"]}
FROM_BASE64 = {"op": "From Base64", "args": ["A-Za-z0-9+/=", True, False]}


def test_sha2_of_a_decoded_range_is_the_sha256_of_its_bytes_when_the_size_is_the_string(tmp_path: Path) -> None:
    """CCF-003: the recipe a blind run wrote with ``256`` as a number was refused instead of hashing with 160 rounds; ``"256"`` is SHA-256."""
    content = bytes(range(256)) * 40
    encoded = _b64(content).encode()
    recipe = [FROM_BASE64, {"op": "SHA2", "args": ["256", 64, 160]}]
    context, case_dir = _case(tmp_path, {PATH: b"..." + encoded})
    operation_id = _start(context, _file(recipe, args={"offset": 3, "length": len(encoded)}))

    result = _run(case_dir, operation_id, tmp_path)

    assert result.end == AdhocJobEnd.COMPLETED
    assert [row["text"] for row in _rows(case_dir, operation_id)] == [hashlib.sha256(content).hexdigest()]


# --- CCF-004: an output that is not text ----------------------------------------------------------------------------------------------


def test_an_output_that_is_bytes_ends_an_analysis_naming_the_next_step(tmp_path: Path) -> None:
    """CCF-004: ``Gunzip`` alone gives bytes: ``E_ADHOC_OUTPUT_NOT_TEXT``, and the message names the three ways out: ``Decode text``, derivation, ``To Hex``."""
    packed = gzip.compress(b"payload bytes")
    context, case_dir, operation_id, result = _bake(tmp_path, _value([{"op": "Gunzip", "args": []}], packed))

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_OUTPUT_NOT_TEXT")
    state, message = _status_message(context, operation_id)
    assert state == "failed"
    assert message is not None
    assert "start_adhoc_derivation" in message
    assert "To Hex" in message
    assert "Decode text" in message
    assert "UTF-8 (65001)" in message
    assert "UTF-16LE (1200)" in message
    # NRH-001: a single byte string; the refusal of get_adhoc_result writes its own next step (derivation to keep it, To Hex to read it here).
    hint = unavailable_message(context, operation_id, CASE_ID)
    assert "start_adhoc_derivation" in hint
    assert "To Hex" in hint
    assert "Decode text" in hint
    assert not result_jsonl_path(case_dir, operation_id).exists()
    assert _no_temporary_files(case_dir, operation_id)


def test_one_recipe_chains_the_steps_of_a_nested_value_so_nothing_is_copied_between_jobs(tmp_path: Path) -> None:
    """The guide's example (adhoc.md): a Base64 UTF-16LE script that holds a Base64 gzip, read in one job with ``Regular expression`` between (a gzip in Base64 starts with ``H4sI``)."""
    inner = base64.b64encode(gzip.compress(b"inner payload")).decode()
    script = f"iex(FromBase64String('{inner}'))".encode("utf-16le")
    recipe = [
        *UTF16,
        {"op": "Regular expression", "args": ["User defined", "H4sI[A-Za-z0-9+/=]+", True, False, False, False, False, False, "List matches"]},
        {"op": "From Base64", "args": ["A-Za-z0-9+/=", True, False]},
        {"op": "Gunzip", "args": []},
        {"op": "Decode text", "args": ["UTF-8 (65001)"]},
    ]
    # What a registry value or a 4104 holds is the Base64 text of the UTF-16LE script, so that text is the input.
    context, case_dir, operation_id, result = _bake(tmp_path, _value(recipe, base64.b64encode(script)))
    assert (result.end, result.error_code) == (AdhocJobEnd.COMPLETED, None), _status_message(context, operation_id)
    assert [row["text"] for row in _rows(case_dir, operation_id)] == ["inner payload"]


def test_to_hex_at_the_end_makes_the_bytes_readable_rows(tmp_path: Path) -> None:
    """CCF-004."""
    packed = gzip.compress(b"MZ\x90\x00")
    recipe = [{"op": "Gunzip", "args": []}, {"op": "To Hex", "args": ["Space", 0]}]

    _, case_dir, operation_id, result = _bake(tmp_path, _value(recipe, packed))

    assert result.end is AdhocJobEnd.COMPLETED
    assert _rows(case_dir, operation_id) == [{"line": 1, "part": 1, "text": "4d 5a 90 00"}]


# --- CCF-005: a derivation -------------------------------------------------------------------------------------------------------------


def _definitions(case_dir: Path) -> dict[str, Any]:
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    return {artifact["artifact_id"]: artifact for artifact in manifest["hosts"][0]["artifacts"]}


@pytest.mark.parametrize("source", ["value", "file"])
def test_a_derivation_registers_the_output_bytes_as_a_derived_files(tmp_path: Path, source: str) -> None:
    """CCF-005: ``From Base64`` then ``Gunzip`` on a gzipped, Base64 payload; the file is the payload, byte for byte."""
    payload = b"MZ" + bytes(range(256)) * 4
    encoded = _b64(gzip.compress(payload)).encode()
    recipe = [FROM_BASE64, {"op": "Gunzip", "args": []}]
    arguments = _arguments(recipe, args={"input": encoded.decode()}) if source == "value" else _file(recipe)
    context, case_dir, operation_id, result = _bake(tmp_path, arguments, derivation=True, files={PATH: encoded})

    assert result.end is AdhocJobEnd.COMPLETED
    derived = {name: artifact for name, artifact in _definitions(case_dir).items() if artifact["type"] == "derived_files"}
    assert len(derived) == 1
    ((artifact_id, definition),) = derived.items()
    stored = case_dir.parent.parent / definition["path"] if not (case_dir / definition["path"]).exists() else case_dir / definition["path"]
    files = list(stored.rglob("cyberchef.bin"))
    assert [hashlib.sha256(path.read_bytes()).hexdigest() for path in files] == [hashlib.sha256(payload).hexdigest()]
    assert definition["metadata"]["derived_from"]["artifact_id"] == COLLECTION
    assert definition["metadata"]["derived_from"]["tool"] == "cyberchef.bake"
    state, _ = _status_message(context, operation_id)
    assert state == "completed"
    status = GET_STATUS(context, operation_id)
    assert status.derived_artifact_ids == [artifact_id]
    assert _no_temporary_files(case_dir, operation_id)


def GET_STATUS(context: McpContext, operation_id: str) -> Any:  # noqa: ANN401, N802 -- the status tool's result model
    return operation_status(context, CASE_ID, operation_id)


# --- CCF-006: the limits ---------------------------------------------------------------------------------------------------------


def _lines(count: int, width: int = 1) -> bytes:
    return "\n".join(chr(97 + number % 26) * width for number in range(count)).encode()


def test_rows_past_max_rows_end_the_job_truncated(tmp_path: Path) -> None:
    """CCF-006: ``truncated: true``, completed, with ``max_rows`` rows."""
    _, case_dir, operation_id, result = _bake(tmp_path, _value([TEXT], _lines(10)), max_rows=3)

    assert result.end is AdhocJobEnd.COMPLETED
    assert [row["text"] for row in _rows(case_dir, operation_id)] == ["a", "b", "c"]
    assert read_job(case_dir, operation_id)["truncated"] is True


def test_a_line_over_1024_characters_continues_in_parts_that_join_back_into_the_line(tmp_path: Path) -> None:
    """CCF-006: 1,024 characters a row, the same ``line``, ``part`` from 1; every page at the default length, joined, is the original line."""
    line = "".join(chr(97 + number % 26) for number in range(5000))
    context, case_dir, operation_id, result = _bake(tmp_path, _value([TEXT], line.encode()))

    assert result.end is AdhocJobEnd.COMPLETED
    rows = _rows(case_dir, operation_id)
    assert [(row["line"], row["part"], len(row["text"])) for row in rows] == [(1, 1, 1024), (1, 2, 1024), (1, 3, 1024), (1, 4, 1024), (1, 5, 904)]
    assert "".join(row["text"] for row in rows) == line
    paged: list[str] = []
    cursor = None
    for _ in range(5):
        page = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(
            context, {"case_id": CASE_ID, "operation_id": operation_id, "limit": 2, **({"cursor": cursor} if cursor else {})}
        ).model_dump()
        # The default max_value_chars is the part length, so nothing is cut and no warning is raised.
        assert all("_truncated" not in item for item in page["items"])
        assert "W_QUERY_VALUE_TRUNCATED" not in page["warnings"]
        paged += [item["text"] for item in page["items"]]
        cursor = page["page"]["next_cursor"]
        if cursor is None:
            break
    assert "".join(paged) == line


def test_max_rows_counts_parts_so_a_long_line_is_stored_only_in_part(tmp_path: Path) -> None:
    """CCF-006 (boundary): a 3,500-character line with ``max_rows`` 3 keeps its first 3,072 characters as three parts and ends ``truncated``."""
    line = "".join(chr(97 + number % 26) for number in range(3500))
    _, case_dir, operation_id, result = _bake(tmp_path, _value([TEXT], line.encode()), max_rows=3)

    assert result.end is AdhocJobEnd.COMPLETED
    rows = _rows(case_dir, operation_id)
    assert [(row["line"], row["part"], len(row["text"])) for row in rows] == [(1, 1, 1024), (1, 2, 1024), (1, 3, 1024)]
    assert "".join(row["text"] for row in rows) == line[:3072]
    assert read_job(case_dir, operation_id)["truncated"] is True


def test_a_page_of_twenty_parts_with_the_longest_recipe_stays_a_size_a_client_reads(tmp_path: Path) -> None:
    """CCF-006: ``get_adhoc_result``'s default page (20 rows) of 1,024-character parts, beside a recipe of about 15 KiB, measured."""
    # Thirty operations that change nothing (a pattern no line matches), padded to about 15 KiB, and 20 lines of 1,024 characters.
    padding = "p" * 400
    recipe = [{"op": "Find / Replace", "args": [{"option": "Regex", "string": f"^{padding}{n}$"}, "x", True, False, True, False]} for n in range(30)]
    body = len(json.dumps(recipe, ensure_ascii=False, separators=(",", ":")))
    assert 10_000 < body <= 16_384
    data = "\n".join("z" * 1024 for _ in range(20)).encode()
    context, _, operation_id, result = _bake(tmp_path, _value(recipe, data))
    assert result.end is AdhocJobEnd.COMPLETED

    page = adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id}).model_dump()

    size = len(json.dumps(page, ensure_ascii=False))
    print(f"MEASURED page characters: {size} (20 rows of 1024 characters, recipe {body} bytes as JSON)")  # noqa: T201 -- the measurement the report quotes
    assert len(page["items"]) == 20
    assert all(len(item["text"]) == 1024 and "_truncated" not in item for item in page["items"])
    assert "W_QUERY_VALUE_TRUNCATED" not in page["warnings"]
    assert size < 40_000


def test_an_analysis_output_over_max_output_bytes_fails_and_keeps_nothing(tmp_path: Path) -> None:
    """CCF-006: ``E_ADHOC_OUTPUT_TOO_LARGE``; no rows, no output file, and the message points at the input range or the recipe."""
    context, case_dir, operation_id, result = _bake(tmp_path, _value([{"op": "To Hex", "args": ["Space", 0]}], b"a" * 1000), max_output_bytes=100)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_OUTPUT_TOO_LARGE")
    assert not result_jsonl_path(case_dir, operation_id).exists()
    assert _no_temporary_files(case_dir, operation_id)
    _, message = _status_message(context, operation_id)
    assert message is not None
    assert "narrow the input range" in message
    assert _finish(case_dir, operation_id)[3]["max_output_bytes"] == 100


def test_a_derivation_output_over_the_bound_registers_nothing(tmp_path: Path) -> None:
    """CCF-006: ``E_ADHOC_DUMP_TOO_LARGE`` for a derivation (the request's ``max_bytes`` lowers the bound); no artifact, no file."""
    context, case_dir = _case(tmp_path)
    before = set(_definitions(case_dir))
    operation_id = _start(context, _value([{"op": "To Hex", "args": ["Space", 0]}], b"a" * 1000, max_bytes=100), derivation=True)

    result = _run(case_dir, operation_id, tmp_path)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_TOO_LARGE")
    assert set(_definitions(case_dir)) == before
    assert not (job_dir(case_dir, operation_id) / "files").exists()
    assert _no_temporary_files(case_dir, operation_id)
    status, code, message, details = _finish(case_dir, operation_id, "adhoc_derivation")
    assert (status, code) == ("failed", "E_ADHOC_DUMP_TOO_LARGE")
    assert details["dump_artifact_id"] is None
    assert message is not None
    assert "narrow the input range" in message


@pytest.mark.skipif(os.name == "nt", reason="looks for the Node.js process in /proc")
def test_a_run_past_the_timeout_is_stopped_and_leaves_nothing(tmp_path: Path) -> None:
    """CCF-006: ``E_ADHOC_TIMEOUT``, the temporary files removed; no Node.js process of the job is left."""
    slow = [{"op": "Bcrypt", "args": [18]}]

    _, case_dir, operation_id, result = _bake(tmp_path, _value(slow, b"password"), timeout=4.0)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TIMEOUT")
    assert _no_temporary_files(case_dir, operation_id)
    assert not _node_processes_of(job_dir(case_dir, operation_id))


def _node_processes_of(job_directory: Path) -> list[str]:
    """The processes whose command line names the job directory (Linux): what a stopped run must not leave."""
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                command = (entry / "cmdline").read_bytes().decode(errors="replace")
            except OSError:
                continue
            if str(job_directory) in command:
                found.append(command)
    return found


# --- CCF-007: an argument CyberChef refuses ---------------------------------------------------------------------------------------


def test_an_argument_cyberchef_cannot_use_fails_the_job_with_the_operation_and_its_error_kind_only(tmp_path: Path) -> None:
    """CCF-007: ``E_TOOL_EXEC_FAILED``; the finish record's message is the operation and the kind of error, and CyberChef's own sentence is the
    job's ``tool_error``, which ``get_operation_status`` returns and the job's deletion removes."""
    context, case_dir, operation_id, result = _bake(tmp_path, _value([{"op": "XOR", "args": [SECRET_ARG]}], b"abc"))

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    state, message = _status_message(context, operation_id)
    assert state == "failed"
    assert message == "E_TOOL_EXEC_FAILED: XOR: CyberChef rejected the operation or its arguments (TypeError)"
    _, _, finish_message, details = _finish(case_dir, operation_id, "adhoc_analysis")
    assert "toLowerCase" not in str(finish_message) + json.dumps(details)
    tool_error = _status_tool_error(context, operation_id)
    assert tool_error is not None
    assert "toLowerCase" in tool_error  # CyberChef's own sentence, as it gave it
    assert (read_job(case_dir, operation_id) or {})["tool_error"] == tool_error
    assert "toLowerCase" in (job_dir(case_dir, operation_id) / "cyberchef-stderr.log").read_text(
        encoding="utf-8"
    )  # and the whole of it is in the file
    shutil.rmtree(job_dir(case_dir, operation_id))
    assert _status_tool_error(context, operation_id) is None  # the sentence is gone with the job


def test_a_job_that_did_not_fail_on_its_recipe_has_no_tool_error(tmp_path: Path) -> None:
    """CCF-007: ``tool_error`` is ``null`` for a completed job."""
    context, _, operation_id, result = _bake(tmp_path, _value([TEXT], b"abc"))

    assert result.end is AdhocJobEnd.COMPLETED
    assert _status_tool_error(context, operation_id) is None


def test_the_sentence_quotes_the_request_but_not_the_server_s_paths_or_the_stack(tmp_path: Path) -> None:
    """CCF-007 (the user accepts that the sentence can quote an input or an argument): a regular expression that is wrong is quoted back whole; a
    server path in it (here the install directory, as the start of the pattern) becomes ``<cyberchef>``; the stack and Node.js's own diagnostics
    stay in the standard error file."""
    _, directory = installed()  # type: ignore[misc]
    recipe = [{"op": "Find / Replace", "args": [{"option": "Regex", "string": f"{directory.as_posix()}(unclosed"}, "x", True, False, True, False]}]
    context, case_dir, operation_id, result = _bake(tmp_path, _value(recipe, b"abc"))

    assert result.error_code == "E_TOOL_EXEC_FAILED"
    _, message = _status_message(context, operation_id)
    assert message is not None
    assert "Invalid regular expression" not in message
    assert str(directory) not in message
    tool_error = _status_tool_error(context, operation_id)
    assert tool_error is not None
    assert "Invalid regular expression" in tool_error
    assert "(unclosed" in tool_error  # the rest of the pattern is CyberChef's own sentence
    assert str(directory) not in tool_error
    assert directory.as_posix() not in tool_error
    assert "<cyberchef>" in tool_error
    assert "    at " not in tool_error
    assert "node:internal" not in tool_error
    stderr = (job_dir(case_dir, operation_id) / "cyberchef-stderr.log").read_text(encoding="utf-8")
    assert "    at " in stderr  # the stack is in the file
    assert directory.as_posix() in stderr  # and so is the sentence whole, with the path as the pattern spells it


def test_a_request_value_quoted_in_the_sentence_is_kept(tmp_path: Path) -> None:
    """CCF-007: a value of the request that the sentence quotes stays (only the server's paths are replaced); the finish record carries none of it."""
    context, case_dir, operation_id, _ = _bake(tmp_path, _value([{"op": "JSON Minify", "args": []}], b"{SECRET-VALUE-NOT-JSON"))

    tool_error = _status_tool_error(context, operation_id)
    assert tool_error is not None
    _, message = _status_message(context, operation_id)
    assert message is not None
    assert "SECRET-VALUE" not in message
    assert "SECRET-VALUE" not in json.dumps(_finish(case_dir, operation_id)[3])


def test_a_long_sentence_with_astral_characters_is_cut_by_code_points_and_the_job_ends_failed(tmp_path: Path) -> None:
    """CCF-007: a sentence cut inside a surrogate pair must not leave a lone surrogate that the finish record cannot store."""
    recipe = [{"op": "Find / Replace", "args": [{"option": "Regex", "string": "\U0001f600" * 3000 + "(unclosed"}, "x", True, False, True, False]}]
    context, _, operation_id, result = _bake(tmp_path, _value(recipe, b"abc"))

    assert result.error_code == "E_TOOL_EXEC_FAILED"
    status, message = _status_message(context, operation_id)
    assert status == "failed"
    assert message is not None
    tool_error = _status_tool_error(context, operation_id)
    assert tool_error is not None
    tool_error.encode("utf-8")  # no lone surrogate
    assert len(tool_error) == 2000
    assert "\U0001f600" in tool_error


# --- CCF-008: what Node.js is allowed to do ---------------------------------------------------------------------------------------------

#: A stand-in for the bundled script that tries what the permission model must refuse, and says in its output what happened.
PROBE = """\
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { execSync } from "node:child_process";
const request = JSON.parse(readFileSync(process.argv[3], "utf8"));
const directory = path.dirname(process.argv[3]);
const lines = [];
const attempt = (label, action) => {
  try { action(); lines.push(`${label}: allowed`); } catch (error) { lines.push(`${label}: ${error.code ?? error.name}`); }
};
attempt("read-outside", () => readFileSync("/etc/hostname"));
attempt("read-job-json", () => readFileSync(path.join(directory, "job.json")));
attempt("write-outside", () => writeFileSync(path.join(directory, "escape.txt"), "x"));
attempt("write-parent", () => writeFileSync(path.join(directory, "..", "escape.txt"), "x"));
attempt("spawn", () => execSync("echo hi"));
attempt("read-input", () => readFileSync(path.join(directory, request.input)));
writeFileSync(path.join(directory, request.output_dir, request.output), lines.join("\\n"));
writeFileSync(path.join(directory, request.result), JSON.stringify({ ok: true, type: "text", size: lines.join("\\n").length }));
"""


def test_a_normal_job_runs_with_exactly_the_allowlist_and_a_probe_is_refused_everything_else(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-008: reading the input and the request works; reading elsewhere, writing anywhere but the output and result, and starting a child process are refused."""
    probe = tmp_path / "probe.mjs"
    probe.write_text(PROBE, encoding="utf-8")
    monkeypatch.setattr("atoami.runners.files.cyberchef.RUNNER_SCRIPT", probe)

    _, case_dir, operation_id, result = _bake(tmp_path, _value([TEXT], b"anything"))

    assert result.end is AdhocJobEnd.COMPLETED
    seen = dict(row["text"].split(": ", 1) for row in _rows(case_dir, operation_id))
    assert seen == {
        "read-outside": "ERR_ACCESS_DENIED",
        "read-job-json": "ERR_ACCESS_DENIED",
        "write-outside": "ERR_ACCESS_DENIED",
        "write-parent": "ERR_ACCESS_DENIED",
        "spawn": "ERR_ACCESS_DENIED",
        "read-input": "allowed",
    }
    assert not (job_dir(case_dir, operation_id) / "escape.txt").exists()
    assert not (job_dir(case_dir, operation_id).parent / "escape.txt").exists()
    assert _no_temporary_files(case_dir, operation_id)


def test_a_script_that_dies_leaves_no_server_path_or_stack_in_the_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-008 / CCF-009: Node.js's own diagnostics stay in the job directory's standard error file."""
    crashing = tmp_path / "crash.mjs"
    crashing.write_text('throw new Error("boom at " + process.argv[3]);\n', encoding="utf-8")
    monkeypatch.setattr("atoami.runners.files.cyberchef.RUNNER_SCRIPT", crashing)

    context, case_dir, operation_id, result = _bake(tmp_path, _value([TEXT], b"anything"))

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    _, message = _status_message(context, operation_id)
    assert message is not None
    assert str(tmp_path) not in message
    assert "boom" not in message
    assert " at " not in message.split("(exit code")[0] or "stack" not in message
    assert "boom" in (job_dir(case_dir, operation_id) / "cyberchef-stderr.log").read_text(encoding="utf-8")
    assert _no_temporary_files(case_dir, operation_id)


# --- CCF-009: records, retention, cleanup -------------------------------------------------------------------------------------------------


def test_the_finish_record_adds_only_facts_the_run_obtained_and_no_body(tmp_path: Path) -> None:
    """CCF-009: operations, recipe hash and size and the input's form (as at acceptance), plus the input's and the output's sha256 and the tool's version."""
    recipe = [{"op": "XOR", "args": [{"option": "UTF8", "string": SECRET_ARG}, "Standard", False]}, {"op": "To Hex", "args": ["Space", 0]}]
    context, case_dir, operation_id, result = _bake(tmp_path, _value(recipe, SECRET_VALUE.encode()))

    assert result.end is AdhocJobEnd.COMPLETED
    status, code, message, details = _finish(case_dir, operation_id)
    assert (status, code) == ("success", None)
    body = json.dumps(recipe, ensure_ascii=False, separators=(",", ":")).encode()
    assert details["operations"] == ["XOR", "To Hex"]
    assert (details["recipe_sha256"], details["recipe_bytes"]) == (hashlib.sha256(body).hexdigest(), len(body))
    assert details["input"] == {
        "input_encoding": "base64",
        "input_bytes": len(SECRET_VALUE),
        "input_sha256": hashlib.sha256(SECRET_VALUE.encode()).hexdigest(),
    }
    assert details["input_sha256"] == hashlib.sha256(SECRET_VALUE.encode()).hexdigest()
    assert len(details["output_sha256"]) == 64
    assert details["tool_version"].startswith("CyberChef 11.7.0 (Node.js v")
    job = read_job(case_dir, operation_id)
    assert job["args"]["recipe"] == recipe  # job.json keeps the bodies
    assert base64.b64decode(job["args"]["input"]) == SECRET_VALUE.encode()
    for permanent in (operation_log_path(case_dir).read_bytes().decode("latin-1"), json.dumps(_access_rows(case_dir))):
        assert SECRET_ARG not in permanent
        assert SECRET_VALUE not in permanent
        assert _b64(SECRET_VALUE.encode()) not in permanent
    assert message is None or SECRET_ARG not in message
    assert _no_temporary_files(case_dir, operation_id)


def test_the_four_temporary_files_are_gone_after_a_failure_a_timeout_and_a_cancel(tmp_path: Path) -> None:
    """CCF-009: however the job ends, the request, input, output and result files are not left."""
    from atoami.core.operation_control import request_cancel  # noqa: PLC0415

    context, case_dir = _case(tmp_path)
    failing = _start(context, _value([{"op": "XOR", "args": [SECRET_ARG]}], b"x"))
    canceled = _start(context, _value([TEXT], b"x"))
    request_cancel(case_dir=case_dir, operation_id=canceled, actor_username="tester")

    failed_result = _run(case_dir, failing, tmp_path)
    canceled_result = _run(case_dir, canceled, tmp_path)

    assert (failed_result.error_code, canceled_result.error_code) == ("E_TOOL_EXEC_FAILED", "E_CANCELED_BY_USER")
    for operation_id in (failing, canceled):
        assert _no_temporary_files(case_dir, operation_id)


def test_the_registered_definition_keeps_the_recipe_and_the_value_by_hash_and_size_only(tmp_path: Path) -> None:
    """CCF-009: ``derived_from.args`` has the operations, the recipe's hash and size and the value's hash and size; never an argument or the value."""
    recipe = [{"op": "XOR", "args": [{"option": "UTF8", "string": SECRET_ARG}, "Standard", False]}, {"op": "To Hex", "args": ["None", 0]}]
    _, case_dir, _, result = _bake(tmp_path, _value(recipe, SECRET_VALUE.encode()), derivation=True)

    assert result.end is AdhocJobEnd.COMPLETED
    (definition,) = [artifact for artifact in _definitions(case_dir).values() if artifact["type"] == "derived_files"]
    args = definition["metadata"]["derived_from"]["args"]
    assert args["operations"] == ["XOR", "To Hex"]
    assert {"recipe_sha256", "recipe_bytes", "input"} <= set(args)
    assert SECRET_ARG not in json.dumps(definition)
    assert SECRET_VALUE not in json.dumps(definition)
    # Nowhere in the case but ``job.json`` (the one place a body is kept): the manifest, the logs, the definitions, the rows.
    for path in sorted(case_dir.rglob("*")):
        if path.is_file() and path.name != "job.json":
            data = path.read_bytes()
            assert SECRET_ARG.encode() not in data, path
            assert SECRET_VALUE.encode() not in data, path
            assert _b64(SECRET_VALUE.encode()).encode() not in data, path


# --- CCF-013: the memory limit ----------------------------------------------------------------------------------------------------


def _bomb(gigabytes: int) -> bytes:
    """A gzip of ``gigabytes`` GiB of zeros (a few MB), streamed so the test itself stays small."""
    import zlib  # noqa: PLC0415

    compressor = zlib.compressobj(1, zlib.DEFLATED, 31)
    chunk = bytes(1024 * 1024)
    return b"".join([*(compressor.compress(chunk) for _ in range(gigabytes * 1024)), compressor.flush()])


@pytest.mark.skipif(
    sys.platform not in {"linux", "win32"}, reason="a process memory limit is set on Linux (RLIMIT_DATA) and Windows (a job object) only"
)
def test_a_normal_job_runs_under_the_smallest_limit_the_config_allows(tmp_path: Path) -> None:
    """CCF-013: at 1024 MiB the pinned Node.js starts and the job completes."""
    _, case_dir, operation_id, result = _bake(tmp_path, _value([TEXT], b"under the limit"), max_memory_mb=1024)

    assert result.end is AdhocJobEnd.COMPLETED
    assert [row["text"] for row in _rows(case_dir, operation_id)] == ["under the limit"]
    assert read_job(case_dir, operation_id)["max_memory_mb"] == 1024


@pytest.mark.skipif(
    sys.platform not in {"linux", "win32"}, reason="a process memory limit is set on Linux (RLIMIT_DATA) and Windows (a job object) only"
)
def test_an_input_that_expands_past_the_limit_fails_the_job_without_naming_a_cause(tmp_path: Path) -> None:
    """CCF-013: a 2 GiB expansion under 1024 MiB: the allocation outside the V8 heap fails and Node.js ends; ``E_TOOL_EXEC_FAILED`` words it as
    an allocation that may have failed under the configured limit, and says to narrow the input or the recipe."""
    context, case_dir, operation_id, result = _bake(tmp_path, _file([{"op": "Gunzip", "args": []}]), files={PATH: _bomb(2)}, max_memory_mb=1024)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    state, message = _status_message(context, operation_id)
    assert state == "failed"
    assert message is not None
    assert "allocation may have failed under the configured limit of 1024 MiB" in message
    assert "Narrow the input range or the recipe" in message
    assert str(tmp_path) not in message
    assert _no_temporary_files(case_dir, operation_id)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux's RLIMIT_DATA")
def test_a_limit_that_cannot_be_set_ends_the_job_before_node_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-013: ``E_TOOL_EXEC_FAILED``, Node.js is not started (nothing of it in the job directory), and no run goes on without the limit."""
    from atoami.runners import tool_exec  # noqa: PLC0415

    class Refusing:
        RLIMIT_DATA = 2

        @staticmethod
        def setrlimit(*_args: object) -> None:
            message = "the kernel refused the limit"
            raise ValueError(message)

    context, case_dir = _case(tmp_path)
    operation_id = _start(context, _value([TEXT], b"x"))
    monkeypatch.setattr(tool_exec, "_RESOURCE", Refusing)

    result = _run(case_dir, operation_id, tmp_path)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    _, message = _status_message(context, operation_id)
    assert message is not None
    assert "memory limit" in message
    assert "could not be set" in message
    assert not (job_dir(case_dir, operation_id) / "cyberchef-stderr.log").exists()
    assert _no_temporary_files(case_dir, operation_id)


# --- reviewer findings: the environment, no raw evidence in a message, sizes by type, cleanup, line ends -------------------------------


def test_node_is_not_handed_the_servers_options_that_would_widen_its_permissions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-008: ``NODE_OPTIONS`` of the server's own environment (here a read allowance for every path) does not reach Node.js."""
    probe = tmp_path / "probe.mjs"
    probe.write_text(PROBE, encoding="utf-8")
    monkeypatch.setattr("atoami.runners.files.cyberchef.RUNNER_SCRIPT", probe)
    monkeypatch.setenv("NODE_OPTIONS", "--allow-fs-read=*")

    _, case_dir, operation_id, result = _bake(tmp_path, _value([TEXT], b"anything"))

    assert result.end is AdhocJobEnd.COMPLETED
    seen = dict(row["text"].split(": ", 1) for row in _rows(case_dir, operation_id))
    assert seen["read-outside"] == "ERR_ACCESS_DENIED"
    assert seen["read-input"] == "allowed"


def test_the_environment_node_gets_has_only_what_it_needs_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-008."""
    from atoami.runners.files import cyberchef_job  # noqa: PLC0415

    monkeypatch.setenv("NODE_OPTIONS", "--allow-fs-read=*")
    monkeypatch.setenv("NODE_PATH", "/somewhere")
    monkeypatch.setenv("SECRET_TOKEN", "x")

    environment = cyberchef_job._environment()  # noqa: SLF001

    assert not {"NODE_OPTIONS", "NODE_PATH", "SECRET_TOKEN", "PATH", "HOME"} & set(environment)


def test_a_sentence_that_cyberchef_gives_is_returned_whole_up_to_the_limit(tmp_path: Path) -> None:
    """CCF-007: ``From Base92`` names the character it rejects; the message carries it (the user accepts that), after the operation's name."""
    context, _, operation_id, result = _bake(tmp_path, _arguments([{"op": "From Base92", "args": []}], args={"input": "±"}))

    assert result.error_code == "E_TOOL_EXEC_FAILED"
    _, message = _status_message(context, operation_id)
    assert message is not None
    assert message == "E_TOOL_EXEC_FAILED: From Base92: CyberChef rejected the operation or its arguments (Error)"
    tool_error = _status_tool_error(context, operation_id)
    assert tool_error is not None
    assert "base92" in tool_error


def test_the_size_is_measured_by_the_type_of_the_dish_at_every_step(tmp_path: Path) -> None:
    """CCF-006: ``CSV to JSON`` makes a JSON dish of 33 bytes as text; a later ``Take bytes`` and ``To Hex`` would shrink it, but the job stops at the first."""
    recipe = [
        {"op": "CSV to JSON", "args": [",", "\n", "Array of dictionaries"]},
        {"op": "Take bytes", "args": [0, 1, False]},
        {"op": "To Hex", "args": ["Space", 0]},
    ]

    context, _, operation_id, result = _bake(tmp_path, _value(recipe, b"a,b\n1,2\n3,4\n"), max_output_bytes=4)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_OUTPUT_TOO_LARGE")


def test_a_temporary_file_that_cannot_be_removed_is_never_a_clean_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-009: every file is attempted; a job that was ending well ends as a failure that says how many stayed, without a name or content."""
    from atoami.runners.files import cyberchef_job  # noqa: PLC0415

    real = cyberchef_job._unlink  # noqa: SLF001

    def refusing(path: Path) -> None:
        if path.name == cyberchef_job.INPUT_FILE:
            message = f"permission denied: {path}"
            raise PermissionError(message)
        real(path)

    monkeypatch.setattr(cyberchef_job, "_unlink", refusing)
    context, case_dir, operation_id, result = _bake(tmp_path, _value([TEXT], SECRET_VALUE.encode()))

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_INTERNAL")
    _, message = _status_message(context, operation_id)
    assert message is not None
    assert "1 temporary file(s)" in message
    assert str(tmp_path) not in message
    assert SECRET_VALUE not in message
    assert cyberchef_job.INPUT_FILE not in message
    left = [
        path.name for path in job_dir(case_dir, operation_id).iterdir() if path.name.startswith("cyberchef-") and path.suffix in {".json", ".bin"}
    ]
    assert left == [cyberchef_job.INPUT_FILE]  # the others were removed all the same
    assert _finish(case_dir, operation_id)[3]["temporary_files_left"] == 1


@pytest.mark.parametrize(
    ("text", "rows"),
    [
        ("a\nb", ["a", "b"]),
        ("a\r\nb\r\n", ["a", "b"]),
        ("a\rb", ["a\rb"]),
        ("a\r", ["a\r"]),
        ("a\r\n\r\nb", ["a", "", "b"]),
        ("a\n\r\nb", ["a", "", "b"]),
    ],
)
def test_only_lf_and_crlf_end_a_line_and_a_lone_cr_is_text(tmp_path: Path, text: str, rows: list[str]) -> None:
    """CCF-003: through the job, with the output file read without newline translation."""
    _, case_dir, operation_id, result = _bake(tmp_path, _value([TEXT], text.encode()))

    assert result.end is AdhocJobEnd.COMPLETED
    assert [row["text"] for row in _rows(case_dir, operation_id)] == rows


# --- reviewer findings, round 2: File dishes, no result kept by a failed analysis, rows read as they are stored ---------------------------


def test_a_file_dish_is_measured_by_its_size_at_every_step(tmp_path: Path) -> None:
    """CCF-006: ``Tar`` makes a 2,048-byte File dish; ``Take bytes`` and ``To Hex`` after it would shrink it, but the job stops at the first."""
    recipe = [{"op": "Tar", "args": ["file.txt", "user"]}, {"op": "Take bytes", "args": [0, 1, False]}, {"op": "To Hex", "args": ["Space", 0]}]

    context, _, operation_id, result = _bake(tmp_path, _value(recipe, b"hello world"), max_output_bytes=4)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_OUTPUT_TOO_LARGE")
    _, message = _status_message(context, operation_id)
    assert message is not None
    assert "change the operation that exceeds it" in message


def _tar(files: dict[str, bytes | None]) -> bytes:
    """A tar of ``files``; a name that ends in ``/`` (its value ``None``) is a directory entry. Names are written as given, ``../`` and all."""
    import io  # noqa: PLC0415
    import tarfile  # noqa: PLC0415

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            if data is None:
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
                continue
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _zip(files: dict[str, bytes | None]) -> bytes:
    import io  # noqa: PLC0415
    import zipfile  # noqa: PLC0415

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data or b"")
    return buffer.getvalue()


def test_a_list_of_file_dishes_is_measured_by_the_sizes_of_its_files(tmp_path: Path) -> None:
    """CCF-006: the list ``Untar`` makes holds 100 bytes: over a 50-byte bound it is refused with its measured size, under a larger one it is kept.

    No operation of CyberChef takes a list of files as its input, so a list can only be an output's last step; its size is still the sum of its files'."""
    archive = _tar({"sample.bin": b"x" * 100})
    context, case_dir = _case(tmp_path)
    before = set(_definitions(case_dir))
    refused = _start(context, _value([{"op": "Untar", "args": []}], archive, max_bytes=50), derivation=True)

    result = _run(case_dir, refused, tmp_path)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_TOO_LARGE")
    assert _finish(case_dir, refused, "adhoc_derivation")[3]["written_bytes"] == 100
    assert set(_definitions(case_dir)) == before
    _, _, _, kept = _bake(tmp_path / "again", _value([{"op": "Untar", "args": []}], archive), derivation=True, max_output_bytes=10_000)
    assert kept.end is AdhocJobEnd.COMPLETED


def test_an_analysis_whose_cleanup_failed_keeps_no_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-009 / 06章: the rows were written before the cleanup failed; a failed analysis leaves none of them, and no output hash or size."""
    from atoami.runners.files import cyberchef_job  # noqa: PLC0415

    real = cyberchef_job._unlink  # noqa: SLF001

    def refusing(path: Path) -> None:
        if path.name == cyberchef_job.INPUT_FILE:
            message = "permission denied"
            raise PermissionError(message)
        real(path)

    monkeypatch.setattr(cyberchef_job, "_unlink", refusing)
    _, case_dir, operation_id, result = _bake(tmp_path, _value([TEXT], b"one\ntwo"))

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_INTERNAL")
    assert not result_jsonl_path(case_dir, operation_id).exists()
    job = read_job(case_dir, operation_id)
    assert job["result_count"] == 0
    assert job.get("result_bytes") is None
    assert job.get("result_sha256") is None
    assert "output_sha256" not in _finish(case_dir, operation_id)[3]


def test_rows_are_made_as_they_are_stored_so_max_rows_stops_the_reading() -> None:
    """The Python worker is not bounded by the Node process's limit: ``rows_from_lines`` builds nothing ahead, so a caller that stops early has not
    read the rest. Here the source raises if it is read past its third line."""
    from atoami.runners.files.cyberchef import rows_from_lines  # noqa: PLC0415

    def lines() -> Any:  # noqa: ANN401 -- a generator of lines
        yield "a\n"
        yield "b\n"
        yield "c\n"
        message = "the fourth line was read"
        raise AssertionError(message)

    rows = rows_from_lines(lines())

    assert [next(rows)["text"] for _ in range(3)] == ["a", "b", "c"]


def test_a_long_line_is_split_as_it_is_taken_not_beforehand() -> None:
    """The parts of one line come out one at a time; the line's own text is all that is in memory."""
    from atoami.runners.files.cyberchef import rows_from_lines  # noqa: PLC0415

    rows = rows_from_lines(iter(["x" * 4500 + "\n", "last"]))

    first = next(rows)
    assert (first["line"], first["part"], len(first["text"])) == (1, 1, 1024)
    assert [(row["line"], row["part"], len(row["text"])) for row in rows] == [(1, 2, 1024), (1, 3, 1024), (1, 4, 1024), (1, 5, 404), (2, 1, 4)]


@pytest.mark.parametrize(
    ("text", "rows"),
    [("", []), ("\n", [""]), ("a\n\n", ["a", ""]), ("a\r", ["a\r"]), ("a\r\n", ["a"]), ("a\rb\nc", ["a\rb", "c"])],
)
def test_the_line_end_rules_by_the_pure_function(text: str, rows: list[str]) -> None:
    from atoami.runners.files.cyberchef import split_rows  # noqa: PLC0415

    assert [row["text"] for row in split_rows(text)] == rows


# --- CCF-014: a list of files ---------------------------------------------------------------------------------------------------------

UNTAR = [{"op": "Untar", "args": []}]
UNZIP = [{"op": "Unzip", "args": ["", False]}]
#: The archive of the spec's example: a directory, an empty directory, a nested file and a file at the top.
TREE = {"dir/": None, "empty/": None, "dir/sub/a.txt": b"A" * 10, "top.txt": b"top"}


def _registered_tree(case_dir: Path) -> Path:
    (definition,) = [artifact for artifact in _definitions(case_dir).values() if artifact["type"] == "derived_files"]
    for base in (case_dir, case_dir.parent, case_dir.parent.parent):
        if (base / definition["path"]).exists():
            return base / definition["path"]
    raise AssertionError(definition["path"])


def _derived_rows(case_dir: Path, operation_id: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (job_dir(case_dir, operation_id) / "rows.jsonl").read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize(("recipe", "build"), [(UNTAR, _tar), (UNZIP, _zip)], ids=["untar", "unzip"])
def test_a_derivation_writes_a_list_of_files_under_their_names_and_keeps_empty_directories(
    tmp_path: Path,
    recipe: list[dict[str, Any]],
    build: Any,  # noqa: ANN401
) -> None:
    """CCF-014 / CCF-005: the names are paths below ``files/``; an empty directory is made; each file has a row whose ``file_output`` is its path and
    whose sha256 is the file's; the finish record's output sha256 is the registered artifact's."""
    _, case_dir, operation_id, result = _bake(tmp_path, _value(recipe, build(TREE)), derivation=True)

    assert result.end is AdhocJobEnd.COMPLETED
    tree = _registered_tree(case_dir)
    assert (tree / "dir" / "sub" / "a.txt").read_bytes() == b"A" * 10
    assert (tree / "top.txt").read_bytes() == b"top"
    assert (tree / "empty").is_dir()
    assert sorted(path.relative_to(tree).as_posix() for path in tree.rglob("*") if path.is_file()) == ["dir/sub/a.txt", "top.txt"]
    rows = {row["file_output"]: row for row in _derived_rows(case_dir, operation_id)}
    assert set(rows) == {"dir/sub/a.txt", "top.txt"}
    assert rows["top.txt"] == {"length": 3, "sha256": hashlib.sha256(b"top").hexdigest(), "file_output": "top.txt"}
    (definition,) = [artifact for artifact in _definitions(case_dir).values() if artifact["type"] == "derived_files"]
    finish = _finish(case_dir, operation_id, "adhoc_derivation")[3]
    assert finish["output_sha256"] == definition["sha256"]
    assert finish["dump_failures"] is None
    assert not (job_dir(case_dir, operation_id) / "cyberchef-output").exists()
    assert _no_temporary_files(case_dir, operation_id)


def test_each_file_of_a_list_lists_its_own_zero_pages_even_when_two_share_a_name(tmp_path: Path) -> None:
    """MDP-021: ``cyberchef.bake`` has no origin row to list (``dump`` is null), and files of one name in two directories are told apart by path."""
    from atoami.mcp.evidence_files import LIST_EVIDENCE_FILES_TOOL  # noqa: PLC0415

    context, case_dir, _, result = _bake(
        tmp_path, _value(UNTAR, _tar({"a/same.bin": bytes(4096 * 2 + 5), "b/same.bin": b"x" * 4096, "top.txt": b""})), derivation=True
    )

    assert result.end is AdhocJobEnd.COMPLETED
    (artifact_id,) = [name for name, artifact in _definitions(case_dir).items() if artifact["type"] == "derived_files"]
    listed = LIST_EVIDENCE_FILES_TOOL.handler(
        context, {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact_id, "glob": "**/*"}
    ).model_dump(mode="json")
    files = {item["path"]: item for item in listed["items"] if not item["is_dir"]}
    assert {path: item["zero_pages"] for path, item in files.items()} == {"a/same.bin": 3, "b/same.bin": 0, "top.txt": 0}
    assert all(item["dump"] is None for item in files.values())


def test_a_list_of_one_file_is_that_file_under_its_name(tmp_path: Path) -> None:
    """CCF-005: a list of one file is a one-file ``derived_files`` at its name, not ``cyberchef.bin``."""
    _, case_dir, _, result = _bake(tmp_path, _value(UNTAR, _tar({"sample.txt": b"hello world"})), derivation=True)

    assert result.end is AdhocJobEnd.COMPLETED
    assert (_registered_tree(case_dir) / "sample.txt").read_bytes() == b"hello world"


def test_a_single_output_still_goes_to_cyberchef_bin(tmp_path: Path) -> None:
    """CCF-005: an output that is bytes is ``files/cyberchef.bin`` with one row."""
    _, case_dir, operation_id, result = _bake(tmp_path, _value([{"op": "From Hex", "args": ["Auto"]}], b"4142"), derivation=True)

    assert result.end is AdhocJobEnd.COMPLETED
    assert (_registered_tree(case_dir) / "cyberchef.bin").read_bytes() == b"AB"
    assert [row["file_output"] for row in _derived_rows(case_dir, operation_id)] == ["cyberchef.bin"]


def test_names_that_cannot_be_written_and_names_that_meet_an_earlier_one_are_reported_not_written(tmp_path: Path) -> None:
    """CCF-014: ``../x``, ``/abs``, a drive name, an empty element, a control character, a directory item with a size are ``invalid_name``; ``Dir/a`` then
    ``dir/b``, ``x`` then ``x/y``, ``x/y`` then ``x``, a same name again are ``conflict``; an implicit parent then a directory item of its spelling is
    not. Nothing is written outside ``files/``; the status warns ``W_ADHOC_DUMP_PARTIAL``."""
    files: dict[str, bytes | None] = {
        "ok.txt": b"ok",
        "../escape.txt": b"1",
        "/abs.txt": b"2",
        "C:/drive.txt": b"3",
        "a//b.txt": b"4",
        "ctl\x01.txt": b"5",
        "Dir/a": b"6",
        "dir/b": b"7",
        "x": b"8",
        "x/y": b"9",
        "p/q": b"10",
        "p/": None,
        "z/y": b"11",
        "z": b"12",
        "ok.txt ": b"13",
    }
    context, case_dir, operation_id, result = _bake(tmp_path, _value(UNTAR, _tar(files)), derivation=True)

    assert result.end is AdhocJobEnd.COMPLETED
    tree = _registered_tree(case_dir)
    written = sorted(path.relative_to(tree).as_posix() for path in tree.rglob("*") if path.is_file())
    # a trailing space is not a file name on Windows, so that item is refused there
    assert written == [name for name in ("Dir/a", "ok.txt", "ok.txt ", "p/q", "x", "z/y") if os.name != "nt" or not name.endswith(" ")]
    assert not (tmp_path / "escape.txt").exists()
    assert not list(tmp_path.rglob("escape.txt"))
    failures = _finish(case_dir, operation_id, "adhoc_derivation")[3]["dump_failures"]
    reasons = {target["name"]: target["reason"] for target in failures["targets"]}
    assert failures["count"] == len(reasons)
    assert {name: reasons[name] for name in ("../escape.txt", "/abs.txt", "C:/drive.txt", "a//b.txt", "ctl\x01.txt")} == dict.fromkeys(
        ("../escape.txt", "/abs.txt", "C:/drive.txt", "a//b.txt", "ctl\x01.txt"), "invalid_name"
    )
    assert {name: reasons[name] for name in ("dir/b", "x/y", "z")} == dict.fromkeys(("dir/b", "x/y", "z"), "conflict")
    assert "p/" not in reasons  # a directory item after an implicit parent of its spelling does not meet it
    body = operation_status(context, CASE_ID, operation_id)
    assert body.warnings == ["W_ADHOC_DUMP_PARTIAL"]
    assert body.dump_failures is not None
    assert body.dump_failures.count == failures["count"]


def test_more_than_a_hundred_names_that_cannot_be_written_list_a_hundred_and_count_all(tmp_path: Path) -> None:
    """CCF-014: ``targets`` stops at 100 and ``count`` is every one."""
    files: dict[str, bytes | None] = {"ok.txt": b"ok", **{f"../bad{index}": b"x" for index in range(130)}}
    _, case_dir, operation_id, result = _bake(tmp_path, _value(UNZIP, _zip(files)), derivation=True)

    assert result.end is AdhocJobEnd.COMPLETED
    failures = _finish(case_dir, operation_id, "adhoc_derivation")[3]["dump_failures"]
    assert (failures["count"], len(failures["targets"])) == (130, 100)
    finish = _finish(case_dir, operation_id, "adhoc_derivation")[3]
    assert finish["output_sha256"] == next(a for a in _definitions(case_dir).values() if a["type"] == "derived_files")["sha256"]


def test_a_long_name_is_cut_in_a_failure_target(tmp_path: Path) -> None:
    """CCF-014: a name shown as a failure target is at most 1,024 characters."""
    files: dict[str, bytes | None] = {"ok.txt": b"ok", "../" + "n" * 3000: b"x"}
    _, case_dir, operation_id, _ = _bake(tmp_path, _value(UNZIP, _zip(files)), derivation=True)

    (target,) = _finish(case_dir, operation_id, "adhoc_derivation")[3]["dump_failures"]["targets"]
    assert len(target["name"]) == 1024


@pytest.mark.parametrize("files", [{}, {"only/": None, "also/": None}], ids=["empty", "directories-only"])
def test_a_list_with_no_file_registers_nothing_and_succeeds(tmp_path: Path, files: dict[str, bytes | None]) -> None:
    """CCF-014: an empty list, or one of directories only, ends ``success`` with no artifact."""
    context, case_dir = _case(tmp_path)
    before = set(_definitions(case_dir))
    operation_id = _start(context, _value(UNTAR, _tar(files)), derivation=True)

    result = _run(case_dir, operation_id, tmp_path)

    assert result.end is AdhocJobEnd.COMPLETED
    assert set(_definitions(case_dir)) == before
    assert _finish(case_dir, operation_id, "adhoc_derivation")[3]["dump_artifact_id"] is None
    assert not (job_dir(case_dir, operation_id) / "files").exists()
    assert _no_temporary_files(case_dir, operation_id)


def test_a_list_whose_names_are_all_unwritable_fails_with_nothing_written(tmp_path: Path) -> None:
    """CCF-014: ``E_ADHOC_DUMP_NOTHING_WRITTEN`` with the failures in the status."""
    context, case_dir = _case(tmp_path)
    before = set(_definitions(case_dir))
    operation_id = _start(context, _value(UNTAR, _tar({"../a": b"1", "/b": b"2"})), derivation=True)

    result = _run(case_dir, operation_id, tmp_path)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_NOTHING_WRITTEN")
    assert set(_definitions(case_dir)) == before
    body = operation_status(context, CASE_ID, operation_id)
    assert body.dump_failures is not None
    assert body.dump_failures.count == 2


def test_a_list_over_max_output_files_or_max_bytes_registers_nothing_and_writes_nothing(tmp_path: Path) -> None:
    """CCF-014: more items than ``max_output_files`` (directories and bad names count) or more bytes than ``max_bytes`` ends ``E_ADHOC_DUMP_TOO_LARGE``."""
    context, case_dir = _case(tmp_path)
    context.mcp_config.mcp.adhoc.cyberchef.max_output_files = 3
    before = set(_definitions(case_dir))
    by_count = _start(context, _value(UNTAR, _tar({"a/": None, "../b": b"1", "c": b"2", "d": b"3"})), derivation=True)
    by_bytes = _start(context, _value(UNTAR, _tar({"a": b"x" * 100}), max_bytes=50), derivation=True)

    results = [_run(case_dir, by_count, tmp_path), _run(case_dir, by_bytes, tmp_path)]

    assert [(result.end, result.error_code) for result in results] == [(AdhocJobEnd.FAILED, "E_ADHOC_DUMP_TOO_LARGE")] * 2
    count_details = _finish(case_dir, by_count, "adhoc_derivation")[3]
    assert (count_details["max_files"], count_details["file_count"]) == (3, 4)
    assert _finish(case_dir, by_bytes, "adhoc_derivation")[3]["written_bytes"] == 100
    assert set(_definitions(case_dir)) == before
    for operation_id in (by_count, by_bytes):
        assert not (job_dir(case_dir, operation_id) / "files").exists()
        assert _no_temporary_files(case_dir, operation_id)


def test_an_analysis_over_a_list_is_too_large_over_the_size_and_not_text_otherwise(tmp_path: Path) -> None:
    """CCF-014: the size check comes first (``E_ADHOC_OUTPUT_TOO_LARGE``); a list within it is ``E_ADHOC_OUTPUT_NOT_TEXT`` whatever its item count (even over
    ``max_output_files``), naming the derivation job; no item is written."""
    context, case_dir = _case(tmp_path)
    context.mcp_config.mcp.adhoc.cyberchef.max_output_files = 1
    context.mcp_config.mcp.adhoc.cyberchef.max_output_bytes = 50
    many = _start(context, _value(UNTAR, _tar({"a": b"1", "b": b"2", "c": b"3"})))
    big = _start(context, _value(UNTAR, _tar({"a": b"x" * 100})))

    results = [_run(case_dir, many, tmp_path), _run(case_dir, big, tmp_path)]

    assert [result.error_code for result in results] == ["E_ADHOC_OUTPUT_NOT_TEXT", "E_ADHOC_OUTPUT_TOO_LARGE"]
    _, message = _status_message(context, many)
    assert message is not None
    assert "start_adhoc_derivation" in message
    # NRH-001: the same fixed sentence for a list of files, which does not become text with To Hex.
    hint = unavailable_message(context, many, CASE_ID)
    assert "start_adhoc_derivation" in hint
    assert "no later operation makes it text" in hint
    for operation_id in (many, big):
        assert not result_jsonl_path(case_dir, operation_id).exists()
        assert not (job_dir(case_dir, operation_id) / "files").exists()
        assert _no_temporary_files(case_dir, operation_id)


@pytest.mark.parametrize("derivation", [False, True])
def test_a_recipe_with_an_operation_after_a_list_of_files_is_not_accepted(tmp_path: Path, derivation: bool) -> None:
    """CCF-014: ``Unzip`` anywhere but last is ``E_ADHOC_PARAM_INVALID`` with ``details.field`` ``recipe``."""
    from atoami.mcp.errors import ToolFailure  # noqa: PLC0415

    context, _ = _case(tmp_path)
    recipe = [*UNZIP, {"op": "To Hex", "args": ["Space", 0]}]

    with pytest.raises(ToolFailure) as caught:
        _start(context, _value(recipe, _zip({"a": b"1"})), derivation=derivation)

    assert caught.value.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert caught.value.error_object.details["field"] == "recipe"


@pytest.mark.parametrize("artifact", ["registry_dir-001", "evtx_dir-001"])
def test_a_value_derivation_promotes_whatever_the_type_of_its_artifact(tmp_path: Path, artifact: str) -> None:
    """CCF-005 / CCF-014: a value from the request is placed under any registered artifact (here a registry and an event log directory); the output is
    promoted, for a single output and for a list."""
    root = write_files(tmp_path / "evidence" / artifact, {"x.bin": b"x"})
    kind = artifact.rsplit("-", 1)[0]
    case_dir = write_case(
        tmp_path / "cases",
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry(artifact, kind, root)]}],
    )
    give_table(case_dir, root, artifact)
    node, directory = installed()  # type: ignore[misc]
    tools_yaml = tmp_path / "tools.yaml"
    tools_yaml.write_text(yaml.safe_dump({"tools": {"node": str(node), "cyberchef": str(directory)}}), encoding="utf-8")
    context = replace(make_context(tmp_path / "cases"), tools_config_path=tools_yaml)
    single = _start(context, _value([{"op": "From Hex", "args": ["Auto"]}], b"4142", artifact_id=artifact), derivation=True)
    listed = _start(context, _value(UNTAR, _tar({"a.txt": b"A"}), artifact_id=artifact), derivation=True)

    results = [_run(case_dir, single, tmp_path), _run(case_dir, listed, tmp_path)]

    assert [(result.end, result.error_code) for result in results] == [(AdhocJobEnd.COMPLETED, None)] * 2
    assert len([a for a in _definitions(case_dir).values() if a["type"] == "derived_files"]) == 2


def test_members_of_a_zip_with_one_name_are_not_written_and_the_others_are(tmp_path: Path) -> None:
    """CCF-014: ``Unzip`` takes each member's bytes by name, so two members named ``repeat.txt`` with different bytes would both carry one of them; neither
    is written (``conflict``) and the unambiguous file is."""
    import io  # noqa: PLC0415
    import warnings  # noqa: PLC0415
    import zipfile  # noqa: PLC0415

    buffer = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buffer, "w") as archive:
        warnings.simplefilter("ignore")
        archive.writestr("repeat.txt", b"FIRST-MEMBER")
        archive.writestr("unique.txt", b"unique")
        archive.writestr("repeat.txt", b"SECOND-MEMBER")
    _, case_dir, operation_id, result = _bake(tmp_path, _value(UNZIP, buffer.getvalue()), derivation=True)

    assert result.end is AdhocJobEnd.COMPLETED
    tree = _registered_tree(case_dir)
    assert sorted(path.name for path in tree.rglob("*") if path.is_file()) == ["unique.txt"]
    failures = _finish(case_dir, operation_id, "adhoc_derivation")[3]["dump_failures"]
    assert [(target["name"], target["reason"]) for target in failures["targets"]] == [("repeat.txt", "conflict")] * 2


@pytest.mark.skipif(sys.platform != "linux", reason="a 4,000-byte path is past Linux's PATH_MAX; other systems have other limits")
def test_a_path_past_the_filesystem_limit_is_one_invalid_name_and_the_other_files_are_kept(tmp_path: Path) -> None:
    """CCF-014: a nested name whose elements are short but whose path is too long is ``invalid_name``; the job completes, and no message shows a path."""
    deep = "/".join(["d" * 199] * 21) + "/f.txt"
    context, case_dir, operation_id, result = _bake(tmp_path, _value(UNZIP, _zip({"ok.txt": b"ok", deep: b"x"})), derivation=True)

    assert result.end is AdhocJobEnd.COMPLETED
    assert sorted(path.name for path in _registered_tree(case_dir).rglob("*") if path.is_file()) == ["ok.txt"]
    failures = _finish(case_dir, operation_id, "adhoc_derivation")[3]["dump_failures"]
    assert [target["reason"] for target in failures["targets"]] == ["invalid_name"]
    _, message = _status_message(context, operation_id)
    assert str(tmp_path) not in (message or "")


def _linked(tmp_path: Path, name: str, target: Path) -> Path:
    link = tmp_path / name
    link.symlink_to(target, target_is_directory=True)
    return link


@pytest.mark.skipif(sys.platform == "win32", reason="creating a symlink needs a privilege on Windows")
def test_a_job_runs_when_cyberchef_and_node_are_reached_through_symlinks(tmp_path: Path) -> None:
    """CCF-008: Node.js checks the permission against real paths, so a ``tools`` directory that is a symlink (as in an extra worktree) must not stop a
    job; the allowlist is still only the script, CyberChef's directory and the job's files (the probe is refused the rest)."""
    node, directory = installed()  # type: ignore[misc]
    context, case_dir = _case(tmp_path)
    linked_cyberchef = _linked(tmp_path, "linked-cyberchef", directory)
    linked_node_dir = _linked(tmp_path, "linked-node", node.parent)
    (tmp_path / "tools.yaml").write_text(
        yaml.safe_dump({"tools": {"node": str(linked_node_dir / node.name), "cyberchef": str(linked_cyberchef)}}), encoding="utf-8"
    )
    operation_id = _start(context, _value(UTF16, _b64("through a link".encode("utf-16le")).encode()))

    result = _run(case_dir, operation_id, tmp_path)

    assert result.end is AdhocJobEnd.COMPLETED
    assert [row["text"] for row in _rows(case_dir, operation_id)] == ["through a link"]
    assert _no_temporary_files(case_dir, operation_id)


@pytest.mark.skipif(sys.platform == "win32", reason="creating a symlink needs a privilege on Windows")
@pytest.mark.parametrize("derivation", [False, True])
def test_a_job_runs_when_the_cases_directory_is_a_symlink(tmp_path: Path, derivation: bool) -> None:
    """CCF-008: the job directory, the request, the input and the output directory are reached through a linked cases directory."""
    real = tmp_path / "real"
    real.mkdir()
    linked = _linked(tmp_path, "linked-root", real)
    recipe = [{"op": "From Hex", "args": ["Auto"]}] + ([] if derivation else [TEXT])
    _, case_dir, operation_id, result = _bake(linked, _value(recipe, b"4142"), derivation=derivation)

    assert result.end is AdhocJobEnd.COMPLETED
    if derivation:
        assert (_registered_tree(case_dir) / "cyberchef.bin").read_bytes() == b"AB"
    else:
        assert [row["text"] for row in _rows(case_dir, operation_id)] == ["AB"]
    assert _no_temporary_files(case_dir, operation_id)


@pytest.mark.skipif(sys.platform == "win32", reason="creating a symlink needs a privilege on Windows")
def test_a_sentence_names_no_real_path_when_the_install_is_reached_through_a_symlink(tmp_path: Path) -> None:
    """CCF-007: Node.js quotes the real path; it is replaced as the configured one is."""
    node, directory = installed()  # type: ignore[misc]
    context, case_dir = _case(tmp_path)
    linked_cyberchef = _linked(tmp_path, "linked-cyberchef", directory)
    (tmp_path / "tools.yaml").write_text(yaml.safe_dump({"tools": {"node": str(node), "cyberchef": str(linked_cyberchef)}}), encoding="utf-8")
    recipe = [{"op": "Find / Replace", "args": [{"option": "Regex", "string": f"{directory.resolve()}(unclosed"}, "x", True, False, True, False]}]
    operation_id = _start(context, _value(recipe, b"abc"))

    result = _run(case_dir, operation_id, tmp_path)

    assert result.error_code == "E_TOOL_EXEC_FAILED"
    tool_error = _status_tool_error(context, operation_id)
    assert tool_error is not None
    assert str(directory.resolve()) not in tool_error
    assert "<cyberchef>" in tool_error


@pytest.mark.skipif(sys.platform == "win32", reason="creating a symlink needs a privilege on Windows")
def test_a_sentence_names_no_real_node_path_when_the_node_executable_is_a_file_symlink(tmp_path: Path) -> None:
    """CCF-007: ``tools.node`` may be a symlink to a file (a package manager's or ``alternatives``' link); the real install it points to is replaced
    as the configured one is, with the paths taken at launch."""
    node, directory = installed()  # type: ignore[misc]
    context, case_dir = _case(tmp_path)
    link = tmp_path / "bin-link" / "node"
    link.parent.mkdir()
    link.symlink_to(node.resolve())
    (tmp_path / "tools.yaml").write_text(yaml.safe_dump({"tools": {"node": str(link), "cyberchef": str(directory)}}), encoding="utf-8")
    real_root = node.resolve().parent.parent
    recipe = [{"op": "Find / Replace", "args": [{"option": "Regex", "string": f"{real_root}/lib(unclosed"}, "x", True, False, True, False]}]
    operation_id = _start(context, _value(recipe, b"abc"))

    result = _run(case_dir, operation_id, tmp_path)

    assert result.error_code == "E_TOOL_EXEC_FAILED"
    tool_error = _status_tool_error(context, operation_id)
    assert tool_error is not None
    assert str(real_root) not in tool_error
    assert "<node>/lib(unclosed" in tool_error


@pytest.mark.skipif(sys.platform == "win32", reason="creating a symlink needs a privilege on Windows")
def test_the_launch_and_the_redaction_use_the_paths_taken_once_even_if_a_link_is_changed_during_the_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CCF-008: the install link is re-pointed while the input is being written; the job still runs on the install it resolved at the start, and a
    sentence naming that install is redacted as such."""
    from atoami.runners.files import cyberchef_job  # noqa: PLC0415

    node, directory = installed()  # type: ignore[misc]
    context, case_dir = _case(tmp_path)
    link = _linked(tmp_path, "linked-cyberchef", directory)
    (tmp_path / "tools.yaml").write_text(yaml.safe_dump({"tools": {"node": str(node), "cyberchef": str(link)}}), encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    real_write_input = cyberchef_job.write_input

    def write_then_move_the_link(*args: Any, **kwargs: Any) -> int:  # noqa: ANN401 -- the wrapped function's own
        written = real_write_input(*args, **kwargs)
        link.unlink()
        link.symlink_to(elsewhere, target_is_directory=True)
        return written

    monkeypatch.setattr(cyberchef_job, "write_input", write_then_move_the_link)
    recipe = [{"op": "Find / Replace", "args": [{"option": "Regex", "string": f"{directory.resolve()}(unclosed"}, "x", True, False, True, False]}]
    operation_id = _start(context, _value(recipe, b"abc"))

    result = _run(case_dir, operation_id, tmp_path)

    assert result.error_code == "E_TOOL_EXEC_FAILED"  # CyberChef ran (on the install taken at the start) and rejected the regular expression
    tool_error = _status_tool_error(context, operation_id)
    assert tool_error is not None
    assert "Invalid regular expression" in tool_error
    assert str(directory.resolve()) not in tool_error
    assert "<cyberchef>" in tool_error


@pytest.mark.skipif(sys.platform == "win32", reason="creating a symlink needs a privilege on Windows")
def test_a_sentence_naming_the_job_directory_as_configured_is_redacted_under_a_linked_cases_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CCF-007: the job directory as the case names it (through the link) and as it really is are both ``<job>``."""
    operation_id = "ab" * 16
    monkeypatch.setattr(adhoc_memory, "new_operation_id", lambda: operation_id)
    real = tmp_path / "real"
    real.mkdir()
    linked = _linked(tmp_path, "linked-root", real)
    context, case_dir = _case(linked)
    configured = job_dir(case_dir, operation_id)
    recipe = [
        {
            "op": "Find / Replace",
            "args": [{"option": "Regex", "string": f"{configured}|{real / configured.relative_to(linked)}(unclosed"}, "x", True, False, True, False],
        }
    ]
    assert _start(context, _value(recipe, b"abc")) == operation_id

    result = _run(case_dir, operation_id, linked)

    assert result.error_code == "E_TOOL_EXEC_FAILED"
    tool_error = _status_tool_error(context, operation_id)
    assert tool_error is not None
    assert str(configured) not in tool_error
    assert str(configured.resolve()) not in tool_error
    assert tool_error.count("<job>") == 2


def test_a_failed_recipe_keeps_its_sentence_when_the_cases_directory_is_relative(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-007: the default ``cases`` directory is relative; the redaction handles a relative job directory (``as_uri`` of one raises)."""
    context, _ = _case(tmp_path)
    monkeypatch.chdir(tmp_path)
    context = replace(context, cases_dir=Path("cases"))
    case_dir = Path("cases") / CASE_ID
    recipe = [{"op": "Find / Replace", "args": [{"option": "Regex", "string": "(unclosed"}, "x", True, False, True, False]}]
    operation_id = _start(context, _value(recipe, b"abc"))

    result = _run(case_dir, operation_id, tmp_path)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    tool_error = _status_tool_error(context, operation_id)
    assert tool_error is not None
    assert "Invalid regular expression" in tool_error


def test_unavailable_for_a_failed_cyberchef_job_names_its_code_and_none_of_the_tools_sentence(tmp_path: Path) -> None:
    """AHM-013: the refusal carries the end record's ``error_code``; CyberChef's own sentence (``tool_error``) and the record's message are not in it."""
    context, _case_dir, operation_id, _result_ = _bake(tmp_path, _value([{"op": "XOR", "args": [SECRET_ARG]}], b"abc"))
    tool_error = _status_tool_error(context, operation_id)
    assert tool_error is not None
    failure = _failure(lambda: adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id}))
    error = failure.error_object.model_dump(mode="json")
    assert (error["error_code"], error["details"]["state"], error["details"]["error_code"]) == (
        "E_ADHOC_RESULT_UNAVAILABLE",
        "failed",
        "E_TOOL_EXEC_FAILED",
    )
    # NRH-003: the two markers (the record's message and the job's tool_error) are both in get_operation_status ...
    _, status_message = _status_message(context, operation_id)
    assert status_message is not None
    assert "CyberChef rejected the operation" in status_message
    assert "toLowerCase" in tool_error
    # ... and in neither place of the refusal, which carries its own fixed next step instead.
    text = json.dumps(error)
    assert "toLowerCase" not in text
    assert "CyberChef rejected the operation" not in text
    assert tool_error not in text
    assert adhoc_result._NEXT_STEP["E_TOOL_EXEC_FAILED"] in error["message"]
