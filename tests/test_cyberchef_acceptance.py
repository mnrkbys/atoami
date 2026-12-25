# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Acceptance of ``cyberchef.bake`` (docs/design/14-quality-and-ops.md 14.58: CCF-001, CCF-002, and the records of CCF-009 up to the acceptance).

A stand-in install gives acceptance the installed CyberChef's list of operations; nothing is run (the detached worker is replaced).
"""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.core import adhoc_launch
from atoami.core.adhoc_jobs import read_job
from atoami.core.operation_log import operation_log_path
from atoami.mcp import adhoc_derivation, adhoc_memory
from tests.cyberchef_support import stand_in_install
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, give_table, write_files
from tests.mcp_harness import make_context, write_case
from tests.test_mcp_adhoc_memory import _access_rows, _dispatched, _failure, _spawn_with

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

COLLECTION = "file_collection-001"
DERIVED = "derived_files-001"
EXTRACTED = "file_collection-002"
CONTENT = bytes(range(256)) * 4  # 1024 bytes
PATH = "dir/sample.bin"
RECIPE = [{"op": "From Base64", "args": ["A-Za-z0-9+/=", True, False]}, {"op": "Gunzip", "args": []}]
SECRET_ARG = "SECRET-KEY-ARGUMENT-0123"  # noqa: S105 -- a marker that must never reach a permanent record
SECRET_VALUE = "SECRET-VALUE-COPIED-FROM-AN-EVENT"  # noqa: S105 -- a marker that must never reach a permanent record


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_launch, "_START_POLL_SECONDS", 0.02)


def _case(tmp_path: Path) -> tuple[McpContext, Path]:
    roots = {name: write_files(tmp_path / "evidence" / name, {PATH: CONTENT}) for name in (COLLECTION, DERIVED, EXTRACTED, "registry_dir-001")}
    artifacts = [
        artifact_entry(COLLECTION, "file_collection", roots[COLLECTION]),
        artifact_entry(
            DERIVED,
            "derived_files",
            roots[DERIVED],
            metadata={"derived_from": {"artifact_id": "memory_dir-001", "operation_id": "op-0", "tool": "windows.vadinfo.VadInfo", "args": {}}},
        ),
        artifact_entry(
            EXTRACTED, "file_collection", roots[EXTRACTED], metadata={"derived_from": {"artifact_id": "disk_image-001", "partition_key": "p1"}}
        ),
        artifact_entry("registry_dir-001", "registry_dir", roots["registry_dir-001"]),
    ]
    case_dir = write_case(tmp_path / "cases", CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": artifacts}])
    for name in (COLLECTION, DERIVED, EXTRACTED):
        give_table(case_dir, roots[name], name)
    tools_yaml = tmp_path / "tools.yaml"
    tools_yaml.write_text(yaml.safe_dump({"tools": stand_in_install(tmp_path)}), encoding="utf-8")
    context = replace(make_context(tmp_path / "cases"), tools_config_path=tools_yaml)
    # A test that starts several jobs in one case is about acceptance, not about the concurrency limit (the tests that are set it themselves),
    # and a started job that has not ended yet counts against it: the default limit would make those tests depend on how fast workers end.
    context.mcp_config.mcp.adhoc.files.max_concurrent = 1000
    return context, case_dir


def _analysis(**overrides: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's arguments
    arguments: dict[str, Any] = {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        "artifact_id": COLLECTION,
        "path": PATH,
        "tool": "cyberchef.bake",
        "args": {"recipe": RECIPE, "offset": 16, "length": 100},
    }
    return arguments | overrides


def _value(**overrides: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's arguments
    arguments = _analysis(args={"recipe": RECIPE, "input": "H4sIAAAA", "input_encoding": "base64"})
    del arguments["path"]
    return arguments | overrides


def _start(context: McpContext, arguments: dict[str, Any], *, derivation: bool = False) -> Any:  # noqa: ANN401 -- the tool's result model
    spec = adhoc_derivation.START_ADHOC_DERIVATION_TOOL if derivation else adhoc_memory.START_MEMORY_PLUGIN_TOOL
    return _dispatched(spec, context, arguments)


def _refused(context: McpContext, arguments: dict[str, Any], *, derivation: bool = False) -> Any:  # noqa: ANN401 -- the failure's error object
    spec = adhoc_derivation.START_ADHOC_DERIVATION_TOOL if derivation else adhoc_memory.START_MEMORY_PLUGIN_TOOL
    return _failure(lambda: _dispatched(spec, context, arguments)).error_object


def _accepted_details(case_dir: Path, operation_id: str) -> dict[str, Any]:
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        (details,) = conn.execute(
            "SELECT details FROM operation_entries WHERE operation_id = ? AND event_type = 'operation_accepted'", (operation_id,)
        ).fetchone()
    return json.loads(details)


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


# --- CCF-001: the recipe ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("derivation", [False, True])
@pytest.mark.parametrize(
    ("recipe", "unknown"),
    [
        pytest.param([{"op": "HTTP request", "args": []}], ["HTTP request"], id="http"),
        pytest.param([{"op": "DNS over HTTPS", "args": []}], ["DNS over HTTPS"], id="dns"),
        pytest.param([{"op": "To Hex"}, {"op": "Fork", "args": ["\\n", "\\n", False]}], ["Fork"], id="fork-not-in-the-node-api"),
        pytest.param([{"op": "Jump", "args": ["x", 10]}, {"op": "Syntax highlighter"}], ["Jump", "Syntax highlighter"], id="control-and-browser"),
        pytest.param([{"op": "No Such Operation", "args": [SECRET_ARG]}], ["No Such Operation"], id="unknown"),
        pytest.param([{"op": "Magic", "args": [3, False, False, ""]}], ["Magic"], id="flow-control-the-node-api-refuses-in-a-recipe"),
    ],
)
def test_an_operation_the_pinned_version_lacks_or_the_code_excludes_is_refused_with_its_name(
    tmp_path: Path, recipe: list[Any], unknown: list[str], derivation: bool
) -> None:
    """CCF-001."""
    context, _ = _case(tmp_path)
    arguments = _analysis(args={**_analysis()["args"], "recipe": recipe}, artifact_id=DERIVED if derivation else COLLECTION)

    error = _refused(context, arguments, derivation=derivation)

    assert error.error_code == "E_ADHOC_PARAM_INVALID"
    assert (error.details["field"], error.details["unknown_ops"]) == ("recipe", unknown)


@pytest.mark.parametrize("derivation", [False, True])
@pytest.mark.parametrize(
    ("given", "kind"),
    [
        pytest.param(256, "number", id="number-for-a-listed-string"),
        pytest.param("257", "string", id="string-not-listed"),
        pytest.param(None, "null", id="null"),
    ],
)
def test_an_option_argument_that_is_not_one_of_the_listed_strings_is_refused_naming_the_choices(
    tmp_path: Path,
    given: object,
    kind: str,
    derivation: bool,
) -> None:
    """CCF-001: CyberChef compares an option with ``===`` and runs another choice without an error (SHA2 with ``256`` is not SHA-256)."""
    context, _ = _case(tmp_path)
    recipe = [{"op": "From Base64", "args": ["A-Za-z0-9+/=", True, False]}, {"op": "SHA2", "args": [given, 64, 160]}]
    arguments = _analysis(args={**_analysis()["args"], "recipe": recipe}, artifact_id=DERIVED if derivation else COLLECTION)

    error = _refused(context, arguments, derivation=derivation)

    assert error.error_code == "E_ADHOC_PARAM_INVALID"
    assert {key: error.details[key] for key in ("field", "op", "arg_index", "arg_name", "received", "received_type", "valid_choices_total")} == {
        "field": "recipe",
        "op": "SHA2",
        "arg_index": 0,
        "arg_name": "Size",
        "received": given,
        "received_type": kind,
        "valid_choices_total": 6,
    }
    assert error.details["valid_choices"] == ["512", "384", "256", "224", "512/256", "512/224"]
    assert "write the choice as a string" in error.message
    if given == 256:
        assert 'a number, not the string "256"' in error.message


def test_a_refused_option_argument_is_not_written_to_the_access_log(tmp_path: Path) -> None:
    """CCF-001, CCF-009: the refusal's message goes to the access log, which keeps no value of the request; ``details`` goes back to the caller only."""
    context, case_dir = _case(tmp_path)
    recipe = [{"op": "SHA2", "args": [SECRET_ARG, 64, 160]}]

    error = _refused(context, _analysis(args={**_analysis()["args"], "recipe": recipe}))

    assert error.error_code == "E_ADHOC_PARAM_INVALID"
    assert error.details["received"] == SECRET_ARG
    assert SECRET_ARG not in error.message
    (row,) = _access_rows(case_dir)
    assert row["error_code"] == "E_ADHOC_PARAM_INVALID"
    assert SECRET_ARG not in json.dumps(row)


def test_an_option_argument_given_as_one_of_the_listed_strings_is_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-001: the same recipe with ``"256"`` is accepted, and so is an operation that gives no arguments (CyberChef's defaults)."""
    context, _ = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    for recipe in (
        [{"op": "From Base64", "args": ["A-Za-z0-9+/=", True, False]}, {"op": "SHA2", "args": ["256", 64, 160]}],
        [{"op": "SHA2"}],
        [{"op": "SHA2", "args": []}],
    ):
        _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, _analysis(args={**_analysis()["args"], "recipe": recipe}))


def test_the_node_apis_own_spelling_of_a_name_is_accepted_whatever_its_case_or_spacing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-001: ``To Base64``, ``toBase64`` and ``to-base64`` are one operation to CyberChef's Node API, and so they are here."""
    context, _ = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")  # only the acceptance is checked: no worker is started

    for name in ("To Base64", "toBase64", "TOBASE64", "to-base64", "to.base 64"):
        assert _start(context, _analysis(args={**_analysis()["args"], "recipe": [{"op": name}]}), derivation=False).operation_id


@pytest.mark.parametrize(
    "recipe",
    [
        pytest.param([], id="empty"),
        pytest.param("To Hex", id="not-an-array"),
        pytest.param([{"op": "To Hex"}] * 33, id="33-operations"),
        pytest.param([{"args": []}], id="no-op"),
        pytest.param([{"op": ""}], id="empty-name"),
        pytest.param(["To Hex"], id="an-operation-that-is-a-string"),
        pytest.param([{"op": "To Hex", "args": "x"}], id="args-not-an-array"),
        pytest.param([{"op": "To Hex", "extra": 1}], id="another-key"),
    ],
)
def test_a_recipe_that_is_not_one_to_thirty_two_operations_of_op_and_args_is_refused(tmp_path: Path, recipe: object) -> None:
    """CCF-001."""
    context, _ = _case(tmp_path)

    error = _refused(context, _analysis(args={**_analysis()["args"], "recipe": recipe}))

    assert (error.error_code, error.details["field"]) == ("E_ADHOC_PARAM_INVALID", "recipe")


def test_thirty_two_operations_are_accepted_and_a_missing_recipe_is_refused(tmp_path: Path) -> None:
    """CCF-001."""
    context, _ = _case(tmp_path)

    assert _start(context, _analysis(args={**_analysis()["args"], "recipe": [{"op": "To Hex"}] * 32})).operation_id
    args = {key: value for key, value in _analysis()["args"].items() if key != "recipe"}
    assert _refused(context, _analysis(args=args)).details["field"] == "recipe"


def test_a_recipe_over_max_recipe_bytes_is_refused_before_any_record_holds_its_body(tmp_path: Path) -> None:
    """CCF-001: ``details.limit``; and the access log keeps no body of a refused request."""
    context, case_dir = _case(tmp_path)
    context.mcp_config.mcp.adhoc.cyberchef.max_recipe_bytes = 200
    recipe = [{"op": "XOR", "args": [{"option": "UTF8", "string": SECRET_ARG * 20}, "Standard", False]}]

    error = _refused(context, _analysis(args={**_analysis()["args"], "recipe": recipe}))

    assert (error.details["field"], error.details["limit"]) == ("recipe", 200)
    assert SECRET_ARG not in json.dumps(_access_rows(case_dir))
    assert not operation_log_path(case_dir).exists()  # nothing was accepted, so nothing was recorded there


def test_a_refused_request_is_logged_by_its_operations_count_and_never_by_name_or_body(tmp_path: Path) -> None:
    """CCF-001 / CCF-009: the name of an operation is a string the caller chose, so a refusal keeps a count."""
    context, case_dir = _case(tmp_path)

    _refused(context, _analysis(args={**_analysis()["args"], "recipe": [{"op": "To Hex"}, {"op": f"Bad {SECRET_ARG}", "args": [SECRET_ARG]}]}))

    (row,) = _access_rows(case_dir)
    assert row["tool"] == "cyberchef"
    assert row["args"]["operation_count"] == 2
    assert "operations" not in row["args"]
    assert SECRET_ARG not in json.dumps(row)


# --- CCF-002: the input -----------------------------------------------------------------------------------------------------


def _with_args(arguments: dict[str, Any], **args: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's arguments
    return arguments | {"args": {**arguments["args"], **args}}


@pytest.mark.parametrize("derivation", [False, True])
def test_exactly_one_input_is_required(tmp_path: Path, derivation: bool) -> None:
    """CCF-002: both a file range and a value, and neither."""
    context, _ = _case(tmp_path)

    both = _refused(context, _with_args(_analysis(), input="aGk=", input_encoding="base64"), derivation=derivation)
    neither_arguments = _analysis(args={"recipe": RECIPE})
    del neither_arguments["path"]
    neither = _refused(context, neither_arguments, derivation=derivation)

    assert (both.error_code, both.details["field"]) == ("E_ADHOC_PARAM_INVALID", "path")
    assert (neither.error_code, neither.details["field"]) == ("E_ADHOC_PARAM_INVALID", "input")


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        pytest.param({"input_encoding": "latin1"}, "input_encoding", id="encoding-not-in-the-enum"),
        pytest.param({"input": "abc", "input_encoding": "hex"}, "input", id="hex-odd-digits"),
        pytest.param({"input": "zz", "input_encoding": "hex"}, "input", id="hex-not-hex"),
        pytest.param({"input": "ab cd", "input_encoding": "hex"}, "input", id="hex-with-a-space"),
        pytest.param({"input": "a*b=", "input_encoding": "base64"}, "input", id="base64-invalid"),
        pytest.param({"input": "abc", "input_encoding": "base64"}, "input", id="base64-bad-padding"),
        pytest.param({"input": 5}, "input", id="input-not-a-string"),
        pytest.param({"offset": 1}, "offset", id="a-range-argument-with-a-value"),
        pytest.param({"length": 1}, "length", id="a-length-with-a-value"),
    ],
)
def test_a_value_the_encoding_cannot_read_is_refused(tmp_path: Path, overrides: dict[str, Any], field: str) -> None:
    """CCF-002."""
    context, _ = _case(tmp_path)
    args = {"recipe": RECIPE, "input": "H4sIAAAA", "input_encoding": "base64", **overrides}

    error = _refused(context, _value(args=args))

    assert (error.error_code, error.details["field"]) == ("E_ADHOC_PARAM_INVALID", field)


def test_a_text_input_encoding_is_refused_naming_utf8(tmp_path: Path) -> None:
    """CCF-002, ADR-0220: there is no ``text`` value, and the refusal says how a string is given."""
    context, _ = _case(tmp_path)
    refused = _refused(context, _value(args={"recipe": RECIPE, "input": "abc", "input_encoding": "text"}))
    assert (refused.error_code, refused.details["field"]) == ("E_ADHOC_PARAM_INVALID", "input_encoding")
    assert "utf8" in refused.message
    assert "a string given as it is is utf8" in refused.message


def test_a_value_over_max_input_bytes_is_refused_by_its_decoded_size(tmp_path: Path) -> None:
    """CCF-002: the size that counts is the bytes the encoding gives, so hex and base64 of the limit are the limit."""
    context, _ = _case(tmp_path)
    context.mcp_config.mcp.adhoc.cyberchef.max_input_bytes = 10

    assert _start(context, _value(args={"recipe": RECIPE, "input": "41" * 10, "input_encoding": "hex"})).operation_id
    assert _start(context, _value(args={"recipe": RECIPE, "input": "A" * 10})).operation_id
    for args in (
        {"input": "41" * 11, "input_encoding": "hex"},
        {"input": base64.b64encode(b"A" * 11).decode(), "input_encoding": "base64"},
        {"input": "A" * 11},
    ):
        error = _refused(context, _value(args={"recipe": RECIPE, **args}))
        assert (error.details["field"], error.details["limit"]) == ("input", 10)


@pytest.mark.parametrize("derivation", [False, True])
def test_a_file_range_is_bounded_by_the_limit_and_by_the_file(tmp_path: Path, derivation: bool) -> None:
    """CCF-002: ``length`` over ``max_file_bytes`` (``details.limit``); ``offset + length`` past the end of the file (never cut)."""
    context, _ = _case(tmp_path)
    context.mcp_config.mcp.adhoc.cyberchef.max_file_bytes = 500
    base = _analysis(artifact_id=COLLECTION)

    too_long = _refused(context, _with_args(base, offset=0, length=501), derivation=derivation)
    past = _refused(context, _with_args(base, offset=1000, length=100), derivation=derivation)
    rest_too_long = _refused(context, _with_args(base, offset=0, length=None) | {"args": {"recipe": RECIPE}}, derivation=derivation)

    assert (too_long.details["field"], too_long.details["limit"]) == ("length", 500)
    assert (past.error_code, past.details["field"], past.details["file_size"]) == ("E_ADHOC_PARAM_INVALID", "args", len(CONTENT))
    assert (rest_too_long.details["field"], rest_too_long.details["limit"]) == ("length", 500)  # no length: to the end of the 1,024-byte file
    assert _start(context, _with_args(base, offset=524, length=500), derivation=derivation).operation_id  # exactly the end of the file
    assert _start(context, _with_args(base, offset=600), derivation=derivation).operation_id  # no length: 424 bytes to the end


def test_a_range_of_a_missing_file_a_directory_and_an_unknown_argument_are_refused(tmp_path: Path) -> None:
    """CCF-002."""
    context, _ = _case(tmp_path)

    assert _refused(context, _analysis(path="nope.bin")).error_code == "E_EVIDENCE_NOT_FOUND"
    assert _refused(context, _analysis(path="dir")).details["field"] == "path"
    assert _refused(context, _with_args(_analysis(), colour="red")).details["field"] == "colour"


# --- which artifacts the input may come from ----------------------------------------------------------------------------------


def test_an_analysis_range_and_a_derivation_range_read_what_read_evidence_file_reads(tmp_path: Path) -> None:
    """06章「入力」(ADR-0201): an extracted ``file_collection`` can be analysed and derived from (the disk image is refused in test_carve_range)."""
    context, _ = _case(tmp_path)

    for derivation in (False, True):
        assert _start(context, _analysis(artifact_id=EXTRACTED), derivation=derivation).operation_id
        assert _start(context, _analysis(artifact_id=DERIVED), derivation=derivation).operation_id


@pytest.mark.parametrize("derivation", [False, True])
def test_a_value_names_any_registered_artifact_only_to_place_it(tmp_path: Path, derivation: bool) -> None:
    """06章「入力」: the artifact decides the host and provenance and is not checked for the value; one that is not registered is refused."""
    context, case_dir = _case(tmp_path)

    for artifact in ("registry_dir-001", EXTRACTED, COLLECTION):
        accepted = _start(context, _value(artifact_id=artifact), derivation=derivation)
        assert read_job(case_dir, accepted.operation_id)["artifact_id"] == artifact
    assert _refused(context, _value(artifact_id="registry_dir-404"), derivation=derivation).error_code == "E_INPUT_NOT_FOUND"


@pytest.mark.parametrize("derivation", [False, True])
def test_a_value_is_counted_with_the_file_jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, derivation: bool) -> None:
    """06章: the concurrency of a request value is ``mcp.adhoc.files.max_concurrent``."""
    context, _ = _case(tmp_path)
    context.mcp_config.mcp.adhoc.files.max_concurrent = 1
    _spawn_with(monkeypatch, "idle")

    assert _start(context, _value(), derivation=derivation).operation_id
    assert _refused(context, _value(), derivation=derivation).error_code == "E_ADHOC_JOB_LIMIT"


# --- availability -------------------------------------------------------------------------------------------------------------


def test_the_tool_is_unavailable_without_node_cyberchef_or_when_switched_off(tmp_path: Path) -> None:
    """CCF-001 / 06章「受理の条件」: ``E_ADHOC_TOOL_UNAVAILABLE`` and nothing is accepted."""
    context, _ = _case(tmp_path)
    context.tools_config_path.write_text(yaml.safe_dump({"tools": {}}), encoding="utf-8")  # type: ignore[union-attr]
    assert _refused(context, _analysis()).error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert _refused(context, _value(), derivation=True).error_code == "E_ADHOC_TOOL_UNAVAILABLE"

    context, _ = _case(tmp_path / "again")
    context.mcp_config.mcp.adhoc.cyberchef.enabled = False
    assert _refused(context, _analysis()).error_code == "E_ADHOC_TOOL_UNAVAILABLE"


# --- CCF-009 up to the acceptance: what is kept where ---------------------------------------------------------------------------


def test_job_json_keeps_the_recipe_and_the_value_and_the_permanent_records_keep_neither(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-009: the bodies are in ``job.json`` alone; the acceptance record and the access log have names, hash, size, and a value's hash and size."""
    context, case_dir = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    recipe = [{"op": "XOR", "args": [{"option": "UTF8", "string": SECRET_ARG}, "Standard", False]}, {"op": "To Hex"}]
    body = json.dumps(recipe, ensure_ascii=False, separators=(",", ":")).encode()

    accepted = _start(context, _value(args={"recipe": recipe, "input": SECRET_VALUE}), derivation=True)

    job = read_job(case_dir, accepted.operation_id)
    assert job["args"] == {"recipe": recipe, "input": SECRET_VALUE}
    assert job["max_output_bytes"] == job["max_bytes"] == context.mcp_config.mcp.adhoc.cyberchef.max_output_bytes
    assert job["max_memory_mb"] == context.mcp_config.mcp.adhoc.cyberchef.max_memory_mb
    expected = {
        "operations": ["XOR", "To Hex"],
        "recipe_sha256": _sha(body),
        "recipe_bytes": len(body),
        "input": {"input_encoding": "utf8", "input_bytes": len(SECRET_VALUE), "input_sha256": _sha(SECRET_VALUE.encode())},
    }
    assert {key: value for key, value in _accepted_details(case_dir, accepted.operation_id).items() if key in expected} == expected
    (row,) = _access_rows(case_dir)
    assert row["tool"] == "cyberchef"
    assert {key: value for key, value in row["args"].items() if key in expected} == expected
    assert row["args"]["operation_id"] == accepted.operation_id
    for permanent in (json.dumps(row), operation_log_path(case_dir).read_bytes().decode("latin-1")):
        assert SECRET_ARG not in permanent
        assert SECRET_VALUE not in permanent


def test_a_file_range_is_logged_by_where_it_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-009."""
    context, case_dir = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")

    accepted = _start(context, _analysis(basis=[]))

    assert _accepted_details(case_dir, accepted.operation_id)["input"] == {"path": PATH, "offset": 16, "length": 100}
    (row,) = _access_rows(case_dir)
    assert row["args"]["input"] == {"path": PATH, "offset": 16, "length": 100}
    assert row["args"]["path"] == PATH
    assert row["args"]["basis"] == []


def test_a_derivation_may_lower_but_not_raise_the_output_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """06章「出力」: ``max_bytes`` of a derivation lowers ``max_output_bytes`` and is refused above it."""
    context, case_dir = _case(tmp_path)
    context.mcp_config.mcp.adhoc.cyberchef.max_output_bytes = 1000
    _spawn_with(monkeypatch, "idle")

    lowered = _start(context, _value(max_bytes=10), derivation=True)
    raised = _refused(context, _value(max_bytes=1001), derivation=True)
    invalid = _refused(context, _value(max_bytes=0), derivation=True)

    assert (read_job(case_dir, lowered.operation_id)["max_output_bytes"], read_job(case_dir, lowered.operation_id)["max_bytes"]) == (10, 10)
    assert (raised.details["field"], raised.details["limit"]) == ("max_bytes", 1000)
    assert invalid.details["field"] == "max_bytes"
    analysis = _start(context, _value())
    assert read_job(case_dir, analysis.operation_id)["max_output_bytes"] == 1000


# --- reviewer findings: canonical names, the audit by outcome, nothing stranded -----------------------------------------------------


def test_the_records_keep_the_names_cyberchef_shows_not_the_spelling_of_the_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-009: ``to-base64`` is accepted as the Node API accepts it, and the acceptance record and the log say ``To Base64``."""
    context, case_dir = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    recipe = [{"op": "from-base64"}, {"op": "TOHEX"}, {"op": "gunzip"}]

    accepted = _start(context, _value(args={"recipe": recipe, "input": "aGk="}))

    assert _accepted_details(case_dir, accepted.operation_id)["operations"] == ["From Base64", "To Hex", "Gunzip"]
    (row,) = _access_rows(case_dir)
    assert row["args"]["operations"] == ["From Base64", "To Hex", "Gunzip"]
    assert "from-base64" not in json.dumps(row)
    assert read_job(case_dir, accepted.operation_id)["args"]["recipe"] == recipe  # job.json keeps the request as it was


def test_a_valid_recipe_in_a_request_refused_for_another_reason_is_logged_by_count_only(tmp_path: Path) -> None:
    """CCF-009: the log's shape follows whether the request was accepted, not whether its recipe is valid."""
    context, case_dir = _case(tmp_path)

    error = _refused(context, _with_args(_analysis(args={"recipe": [{"op": "to-base64"}, {"op": "to hex"}]}), offset=5000, length=10))

    assert error.error_code == "E_ADHOC_PARAM_INVALID"
    (row,) = _access_rows(case_dir)
    assert row["args"]["operation_count"] == 2
    assert not {"operations", "recipe_sha256", "input"} & set(row["args"])
    assert "to-base64" not in json.dumps(row)


def test_nothing_of_the_installation_is_read_after_the_job_is_made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The acceptance record's contents are worked out before ``job.json`` is written, so a failure of that cannot strand a job; and the
    log is built without reading the installation."""
    context, case_dir = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    from atoami.runners.files import cyberchef  # noqa: PLC0415

    def failing(*_args: object, **_kwargs: object) -> object:
        message = "the record could not be worked out"
        raise OSError(message)

    monkeypatch.setattr(cyberchef, "logged_input", failing)
    with pytest.raises(OSError, match="could not be worked out"):
        adhoc_memory.start_adhoc_analysis(context, _analysis())

    from atoami.core import adhoc_jobs  # noqa: PLC0415

    assert adhoc_jobs._job_directories(case_dir) == []  # noqa: SLF001
    monkeypatch.undo()
    _spawn_with(monkeypatch, "idle")
    # The installation going away (a setup update moves it) changes neither a request's check nor its log.
    for path in (tmp_path / "stand-in-cyberchef").rglob("package.json"):
        path.unlink()
    error = _refused(context, _analysis())
    assert error.error_code == "E_ADHOC_TOOL_UNAVAILABLE"  # acceptance asks whether the tool is there first, and says so
    assert _access_rows(case_dir)[-1]["error_code"] == "E_ADHOC_TOOL_UNAVAILABLE"


def test_a_request_whose_acceptance_record_could_not_be_written_is_logged_as_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-009: ``E_OPERATION_NOT_ACCEPTED`` carries the id it had allocated, but the job was removed: the log has the count, not the names."""
    context, case_dir = _case(tmp_path)
    _spawn_with(monkeypatch, "idle")
    monkeypatch.setattr(adhoc_memory, "append_operation_accepted", lambda **_kwargs: "the operations log is not writable")

    error = _refused(context, _analysis(args={"recipe": [{"op": "to-base64"}, {"op": "to hex"}], "offset": 0, "length": 10}))

    assert error.error_code == "E_OPERATION_NOT_ACCEPTED"
    assert error.details["operation_id"]  # the id is kept for diagnostics
    from atoami.core import adhoc_jobs  # noqa: PLC0415

    assert adhoc_jobs._job_directories(case_dir) == []  # noqa: SLF001
    (row,) = _access_rows(case_dir)
    assert row["args"]["operation_count"] == 2
    assert not {"operations", "recipe_sha256", "input"} & set(row["args"])
