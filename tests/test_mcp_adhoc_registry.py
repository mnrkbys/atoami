# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``query_registry_adhoc`` (docs/mcp/06-evidence-access.md「アドホッククエリ」, ADR-0040, 14.8 adhoc rules).

RECmd is replaced by a stand-in that prints the lines and writes the JSON a real RECmd printed for the same questions
(the formats were taken from real runs, see ADR-0040) and that records how it was called.
"""

from __future__ import annotations

import contextlib
import inspect
import io
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from jsonschema import Draft202012Validator
from yarp import Registry

from atoami.mcp import adhoc_registry
from atoami.mcp.access_log import access_log_path
from atoami.mcp.adhoc_registry import key_rows, read_search_output, search_rows
from atoami.mcp.registry_key_times import KeyTable
from atoami.mcp.server import TOOLS
from tests.mcp_evidence_harness import (
    CASE_ID,
    HOST_ID,
    access_entries,
    artifact_entry,
    install_fake_recmd,
    with_tools,
    write_files,
)
from tests.mcp_harness import error, make_context, ok, write_case
from tests.synthetic_hive import Key, build_hive, build_transaction_log

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

#: A clean hive whose root is ``ROOT``: a search that matches opens it with yarp, so it has to be a hive.
HIVE_BYTES = build_hive(Key("ROOT"))

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the RECmd stand-in is a POSIX script")

RUN_KEY = {
    "KeyPath": "ROOT\\Software\\Microsoft\\Windows\\CurrentVersion\\Run",
    "KeyName": "Run",
    "LastWriteTimestamp": "2026-01-15T09:01:00.0000000Z",
    "SubKeys": [
        {
            "KeyPath": "ROOT\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\Sub",
            "KeyName": "Sub",
            "LastWriteTimestamp": "2026-01-16T10:00:00.0000000Z",
            "SubKeys": [],
            "Values": [{"ValueName": "n", "ValueType": "RegDword", "ValueData": "1", "DataRaw": "AQAAAA==", "Slack": ""}],
        },
        {
            "KeyPath": "ROOT\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\Empty",
            "KeyName": "Empty",
            "LastWriteTimestamp": "2026-01-17T00:00:00.0000000Z",
            "SubKeys": [],
            "Values": [],
        },
    ],
    "Values": [{"ValueName": "Updater", "ValueType": "RegSz", "ValueData": "C:\\Temp\\update.ps1", "DataRaw": "QwA=", "Slack": ""}],
}
KEY_QUERY = "Software\\Microsoft\\Windows\\CurrentVersion\\Run"


def _registry_case(tmp_path: Path, *, hives: dict[str, bytes] | None = None, kind: str = "registry_dir") -> tuple[Any, Path, Path]:
    files = (
        hives if hives is not None else {"SOFTWARE": HIVE_BYTES, "SYSTEM": HIVE_BYTES, "Users/jdoe/NTUSER.DAT": HIVE_BYTES, "SOFTWARE.LOG1": b"log"}
    )
    root = write_files(tmp_path / "evidence" / "reg", files)
    if kind == "registry_hive":
        root = root / next(iter(files))
    cases = tmp_path / "cases"
    case_dir = write_case(
        cases, CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry("registry-001", kind, root)]}]
    )
    return make_context(cases), case_dir, root


def _ask(server: Any, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return ok(server, "query_registry_adhoc", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "registry-001", **arguments})


def _refused(server: Any, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return error(server, "query_registry_adhoc", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "registry-001", **arguments})


def _setup(tmp_path: Path, scenario: dict[str, dict[str, Any]], **fake_options: Any) -> tuple[Any, Path, Any]:  # noqa: ANN401 -- harness options
    context, case_dir, _ = _registry_case(tmp_path)
    fake = install_fake_recmd(tmp_path, scenario, **fake_options)
    return with_tools(context, fake), case_dir, fake


# --- reading RECmd's output (pure) ----------------------------------------------------------------------------------


def test_a_key_lookups_json_becomes_one_row_per_value_with_everything_recmd_gave() -> None:
    rows = key_rows(RUN_KEY, "SOFTWARE", recursive=False)
    assert [row.model_dump() for row in rows] == [
        {
            "hive_path": "SOFTWARE",
            "key_path": "ROOT\\Software\\Microsoft\\Windows\\CurrentVersion\\Run",
            "value_name": "Updater",
            "value_type": "RegSz",
            "value_data": "C:\\Temp\\update.ps1",
            "last_written": "2026-01-15T09:01:00.000000Z",
            "is_deleted": False,
            "value_data_length": None,
            "value_data_truncated": False,
        }
    ]


def test_recursion_flattens_the_subkeys_and_a_key_without_values_is_one_empty_row() -> None:
    rows = key_rows(RUN_KEY, "SOFTWARE", recursive=True)
    assert [(row.key_path.rsplit("\\", 1)[-1], row.value_name, row.value_type) for row in rows] == [
        ("Run", "Updater", "RegSz"),
        ("Sub", "n", "RegDword"),
        ("Empty", None, None),
    ]
    assert rows[2].last_written == "2026-01-17T00:00:00.000000Z"
    assert rows[2].value_data is None


def _hits(text: str) -> list[str]:
    """The hit lines of ``text`` printed under RECmd's count line for a hive given as ``H``."""
    count = sum(line.lstrip("\t ").startswith("Key: ") for line in text.splitlines())
    output = read_search_output(f"Processing hive H\n\tFound {count} search hits in H\n{text}", "H")
    assert output is not None
    return output.lines


def test_a_key_search_line_is_the_whole_key_and_is_never_split() -> None:
    rows = search_rows(_hits("\tKey: Odd, Value: name\\Key\n"), "SOFTWARE", "search_key")
    assert [(row.key_path, row.value_name, row.raw) for row in rows] == [("Odd, Value: name\\Key", None, None)]


def test_a_value_search_line_is_split_only_when_the_split_is_unambiguous() -> None:
    text = "Key: A, Value: Updater\nKey: B, Value: has, Value: inside\nKey: C\n"
    clean, ambiguous, no_value = search_rows(_hits(text), "SOFTWARE", "search_value")
    assert (clean.key_path, clean.value_name, clean.raw) == ("A", "Updater", None)
    assert (ambiguous.key_path, ambiguous.value_name, ambiguous.raw) == (None, None, "Key: B, Value: has, Value: inside")
    assert no_value.raw == "Key: C"


def test_a_data_search_line_needs_both_separators_exactly_once() -> None:
    text = "Key: A, Value: Updater, Data: C:\\Temp\\x.ps1\nKey: B, Value: v, Data: a, Data: b\nKey: C, Value: only\n"
    clean, ambiguous, missing = search_rows(_hits(text), "SOFTWARE", "search_data")
    assert (clean.key_path, clean.value_name, clean.value_data, clean.raw) == ("A", "Updater", "C:\\Temp\\x.ps1", None)
    assert ambiguous.raw is not None
    assert missing.raw is not None
    assert all(row.value_type is None and row.last_written is None for row in (clean, ambiguous, missing))


# --- availability ----------------------------------------------------------------------------------------------------


def _capabilities_adhoc(server: Any, *capabilities: str) -> Any:  # noqa: ANN401 -- an McpContext
    """``adhoc`` of each named Capability (``registry_entries`` by default): only a call that names one returns it (ADR-0173)."""
    return {name: ok(server, "list_capabilities", {"capability": name})["items"][0]["adhoc"] for name in capabilities or ("registry_entries",)}


def test_availability_follows_the_analysis_runs_conditions_not_the_os(tmp_path: Path) -> None:
    context, _, _ = _registry_case(tmp_path)
    fake = install_fake_recmd(tmp_path, {})
    available = with_tools(context, fake)
    assert _capabilities_adhoc(available)["registry_entries"] == {"tool": "query_registry_adhoc", "available": True}
    assert _capabilities_adhoc(available, "event_timeline", "prefetch_execution", "mft_entries") == {
        "event_timeline": None,
        "prefetch_execution": None,
        "mft_entries": None,
    }


def test_without_recmd_configured_the_tool_is_listed_but_unavailable(tmp_path: Path) -> None:
    context, case_dir, _ = _registry_case(tmp_path)
    (tmp_path / "tools.yaml").write_text("tools:\n  hayabusa: /x\n", encoding="utf-8")
    from dataclasses import replace  # noqa: PLC0415

    context = replace(context, tools_config_path=tmp_path / "tools.yaml")
    assert _capabilities_adhoc(context)["registry_entries"] == {"tool": "query_registry_adhoc", "available": False}
    assert _refused(context, mode="key", query="X")["error_code"] == "E_ADHOC_TOOL_UNAVAILABLE"
    entry = access_entries(case_dir)[-1]
    assert (entry["event_type"], entry["result_status"], entry["failure_phase"], entry["tool"], entry["tool_version"]) == (
        "adhoc_query",
        "error",
        "tool_unavailable",
        "RECmd",
        None,
    )


def test_a_dll_without_a_dotnet_runtime_is_unavailable(tmp_path: Path) -> None:
    context, _, _ = _registry_case(tmp_path)
    fake = install_fake_recmd(tmp_path, {}, as_dll=True)
    fake.tools_config.write_text(f"tools:\n  recmd: {fake.script}\n", encoding="utf-8")
    assert _refused(with_tools(context, fake), mode="key", query="X")["error_code"] == "E_ADHOC_TOOL_UNAVAILABLE"


def test_switching_the_tool_off_makes_it_unavailable(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {})
    context.mcp_config.mcp.adhoc.registry.enabled = False
    assert _refused(context, mode="key", query="X")["error_code"] == "E_ADHOC_TOOL_UNAVAILABLE"
    assert _capabilities_adhoc(context)["registry_entries"]["available"] is False


def test_a_binary_that_cannot_be_started_is_unavailable(tmp_path: Path) -> None:
    context, _, fake = _setup(tmp_path, {})
    fake.script.write_text("#!/nonexistent/interpreter\n", encoding="utf-8")
    adhoc_registry._versions.clear()
    assert _refused(context, mode="key", query="X")["error_code"] == "E_ADHOC_TOOL_UNAVAILABLE"


# --- key lookups ------------------------------------------------------------------------------------------------------


def test_a_key_lookup_returns_the_rows_with_provenance_and_the_tool_version(tmp_path: Path) -> None:
    context, _, fake = _setup(tmp_path, {"SOFTWARE": {"kn": {KEY_QUERY: RUN_KEY}}})
    body = _ask(context, path="SOFTWARE", mode="key", query=KEY_QUERY)
    assert (body["content_trust"], body["provenance"], body["tool"], body["truncated"], body["warnings"]) == (
        "untrusted_evidence",
        "adhoc",
        {"name": "RECmd", "version": "2.0.0.0"},
        False,
        [],
    )
    [row] = body["items"]
    assert (row["hive_path"], row["value_name"], row["value_type"], row["value_data"]) == ("SOFTWARE", "Updater", "RegSz", "C:\\Temp\\update.ps1")
    assert "raw" not in row
    import hashlib  # noqa: PLC0415

    assert body["input"] == {"artifact_id": "registry-001", "path": "SOFTWARE", "sha256": hashlib.sha256(HIVE_BYTES).hexdigest()}
    call, without_recovery = fake.asked()
    assert call[0] == "-f"
    assert call[2:4] == ["--kn", KEY_QUERY]
    assert "--json" in call
    assert "--dt" in call
    assert "--recover" not in call
    assert without_recovery[without_recovery.index("--recover") + 1] == "false"


def test_a_key_that_does_not_exist_is_an_empty_result_with_a_warning_not_an_error(tmp_path: Path) -> None:
    """RKR-002: RECmd's ``Key ... not found`` is the only sign of a missing key."""
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {}})
    body = _ask(context, path="SOFTWARE", mode="key", query="No\\Such\\Key")
    assert (body["items"], body["truncated"], body["warnings"]) == ([], False, ["W_REGISTRY_KEY_NOT_FOUND"])
    assert "unread_hives" not in body


def test_recursive_includes_the_subkeys(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"kn": {KEY_QUERY: RUN_KEY}}})
    flat = _ask(context, path="SOFTWARE", mode="key", query=KEY_QUERY)["items"]
    deep = _ask(context, path="SOFTWARE", mode="key", query=KEY_QUERY, recursive=True)["items"]
    assert len(flat) == 1
    assert len(deep) == 3


# --- searches -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "flag", "lines", "expected"),
    [
        ("search_key", "--sk", ["Key: Run"], {"key_path": "ROOT\\Run", "value_name": None, "value_data": None}),
        ("search_value", "--sv", ["Key: Run, Value: Updater"], {"key_path": "ROOT\\Run", "value_name": "Updater", "value_data": None}),
        (
            "search_data",
            "--sd",
            ["Key: Run, Value: Updater, Data: x.ps1"],
            {"key_path": "ROOT\\Run", "value_name": "Updater", "value_data": "x.ps1"},
        ),
    ],
)
def test_each_search_mode_returns_only_what_its_line_says(tmp_path: Path, mode: str, flag: str, lines: list[str], expected: dict[str, Any]) -> None:
    context, _, fake = _setup(tmp_path, {"SOFTWARE": {flag: lines}})
    [row] = _ask(context, path="SOFTWARE", mode=mode, query="Updater")["items"]
    assert {key: row[key] for key in expected} == expected
    assert (row["value_type"], row["last_written"]) == (None, None)
    call, without_recovery = fake.asked()
    assert call[2:4] == [flag, "Updater"]
    assert without_recovery[2:4] == [flag, "Updater"]
    assert without_recovery[without_recovery.index("--recover") + 1] == "false"
    assert "--regex" not in call
    assert "--literal" not in call


def test_rsc_001_the_description_and_schema_say_searches_ignore_case_and_path_narrows_the_hive() -> None:
    from atoami.mcp.adhoc_registry import QUERY_REGISTRY_ADHOC_TOOL  # noqa: PLC0415

    description = QUERY_REGISTRY_ADHOC_TOOL.description
    assert "検索は大文字小文字を区別しない。" in description
    assert "大文字小文字を区別するには `regex=true` で式の先頭に `(?-i)` を付ける" in description
    assert "`path` にハイブかディレクトリのパスを渡す" in description
    properties = QUERY_REGISTRY_ADHOC_TOOL.properties
    assert "(?-i)" in properties["regex"]["description"]
    assert "ディレクトリ" in properties["path"]["description"]


def test_rsc_001_a_case_sensitive_regex_reaches_recmd_unchanged(tmp_path: Path) -> None:
    context, _, fake = _setup(tmp_path, {"SOFTWARE": {"--sd": ["Key: Run, Value: v, Data: IEX"]}})
    _ask(context, path="SOFTWARE", mode="search_data", query="(?-i)IEX", regex=True)
    call = fake.asked()[0]
    assert call[2:5] == ["--sd", "(?-i)IEX", "--regex"]


def test_rsc_001_a_word_boundary_regex_reaches_recmd_unchanged(tmp_path: Path) -> None:
    context, _, fake = _setup(tmp_path, {"SOFTWARE": {"--sd": ["Key: Run, Value: v, Data: IEX"]}})
    _ask(context, path="SOFTWARE", mode="search_data", query=r"\bIEX\b", regex=True)
    call = fake.asked()[0]
    assert call[2:5] == ["--sd", r"\bIEX\b", "--regex"]


def test_rsc_001_the_description_and_schema_tell_how_to_search_a_word() -> None:
    from atoami.mcp.adhoc_registry import QUERY_REGISTRY_ADHOC_TOOL  # noqa: PLC0415

    description = QUERY_REGISTRY_ADHOC_TOOL.description
    assert r"語として探すには `regex=true` で語を `\b` で囲む" in description
    assert "取りこぼす" in description
    assert r"`\b`で囲み" in QUERY_REGISTRY_ADHOC_TOOL.properties["regex"]["description"]


def test_regex_passes_the_regex_flag_and_only_then(tmp_path: Path) -> None:
    context, _, fake = _setup(tmp_path, {"SOFTWARE": {"--sk": ["Key: Run"]}})
    _ask(context, path="SOFTWARE", mode="search_key", query="Run$", regex=True)
    _ask(context, path="SOFTWARE", mode="search_key", query="Run", regex=False)
    first, _, second, _ = fake.asked()
    assert "--regex" in first
    assert "--regex" not in second
    assert "--literal" not in first + second


def test_an_ambiguous_search_line_comes_back_whole_with_a_warning(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"--sv": ["Key: A, Value: ok", "Key: B, Value: a, Value: b"]}})
    body = _ask(context, path="SOFTWARE", mode="search_value", query="x")
    assert [row["value_name"] for row in body["items"]] == ["ok", None]
    assert body["items"][1]["raw"] == "Key: B, Value: a, Value: b"
    assert body["warnings"] == ["W_ADHOC_ROW_UNPARSED"]


def test_a_search_line_in_the_console_code_page_is_decoded_as_the_runner_decodes_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows RECmd may print in the OEM code page; cp932 stands in for it here, as in the runner's own test (F-0056)."""
    monkeypatch.setattr("atoami.runners.registry.recmd._CONSOLE_FALLBACK_ENCODING", "cp932")
    monkeypatch.setenv("PYTHONIOENCODING", "cp932")
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"--sk": ["Key: 証拠\\実行"]}})
    [row] = _ask(context, path="SOFTWARE", mode="search_key", query="実行")["items"]
    assert row["key_path"] == "ROOT\\証拠\\実行"


def test_a_search_output_that_cannot_be_decoded_is_a_failure_not_a_changed_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Where the console code page is UTF-8 (Linux), cp932 bytes are neither: the key must not come back with replacement characters."""
    monkeypatch.setenv("PYTHONIOENCODING", "cp932")
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"--sk": ["Key: 証拠\\実行"]}})
    body = _refused(context, path="SOFTWARE", mode="search_key", query="実行")
    assert body["error_code"] == "E_INTERNAL"


# --- a value name RECmd could not read (ADR-0044) ----------------------------------------------------------------------

UNREADABLE = "(Unable to determine name)"


def test_a_key_lookups_unreadable_value_name_is_null_and_the_row_says_so() -> None:
    node = {
        "KeyPath": "ROOT\\日本語キー",
        "LastWriteTimestamp": "2026-01-15T09:01:00.0000000Z",
        "SubKeys": [],
        "Values": [
            {"ValueName": UNREADABLE, "ValueType": "RegSz", "ValueData": "データ"},
            {"ValueName": "Readable", "ValueType": "RegSz", "ValueData": "x"},
        ],
    }
    unreadable, readable = key_rows(node, "NTUSER.DAT", recursive=False)
    assert (unreadable.value_name, unreadable.value_data, unreadable.name_unreadable) == (None, "データ", True)
    assert (readable.value_name, readable.name_unreadable) == ("Readable", False)
    assert "name_unreadable" not in unreadable.model_dump()  # not part of the response


def test_a_data_searchs_unreadable_value_name_is_null_and_the_row_says_so() -> None:
    text = f"\tKey: 日本語キー, Value: {UNREADABLE}, Data: データ\n\tKey: K, Value: Readable, Data: y\n"
    unreadable, readable = search_rows(_hits(text), "NTUSER.DAT", "search_data")
    assert (unreadable.key_path, unreadable.value_name, unreadable.value_data, unreadable.name_unreadable) == (
        "日本語キー",
        None,
        "データ",
        True,
    )
    assert (readable.value_name, readable.name_unreadable) == ("Readable", False)


def test_the_response_warns_once_when_a_returned_row_has_an_unreadable_value_name(tmp_path: Path) -> None:
    node = {
        **RUN_KEY,
        "Values": [
            {"ValueName": UNREADABLE, "ValueType": "RegSz", "ValueData": "a"},
            {"ValueName": UNREADABLE, "ValueType": "RegSz", "ValueData": "b"},
        ],
    }
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"kn": {KEY_QUERY: node}}})
    body = _ask(context, path="SOFTWARE", mode="key", query=KEY_QUERY)
    assert [item["value_name"] for item in body["items"]] == [None, None]
    assert [item["value_data"] for item in body["items"]] == ["a", "b"]
    assert body["warnings"] == ["W_RECMD_VALUE_NAME_UNREADABLE"]


def test_a_search_for_the_data_reports_the_unreadable_value_name_too(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"--sd": [f"Key: Run, Value: {UNREADABLE}, Data: x.ps1"]}})
    body = _ask(context, path="SOFTWARE", mode="search_data", query="x.ps1")
    assert [(item["key_path"], item["value_name"], item["value_data"]) for item in body["items"]] == [("ROOT\\Run", None, "x.ps1")]
    assert body["warnings"] == ["W_RECMD_VALUE_NAME_UNREADABLE"]


def test_no_warning_when_every_returned_name_was_read(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"kn": {KEY_QUERY: RUN_KEY}}})
    assert _ask(context, path="SOFTWARE", mode="key", query=KEY_QUERY)["warnings"] == []


def test_the_tool_description_tells_a_client_to_leave_search_value() -> None:
    from atoami.mcp.adhoc_registry import QUERY_REGISTRY_ADHOC_TOOL  # noqa: PLC0415

    description = QUERY_REGISTRY_ADHOC_TOOL.description
    assert "value_name: null" in description
    assert "search_data" in description
    assert "mode=key" in description


# --- which hives, and how RECmd is started --------------------------------------------------------------------------


def test_every_hive_of_a_directory_is_asked_separately_and_named_by_its_path(tmp_path: Path) -> None:
    sk = {"--sk": ["Key: Run"]}
    context, _, fake = _setup(tmp_path, {"SOFTWARE": sk, "SYSTEM": sk, "NTUSER.DAT": sk})
    body = _ask(context, mode="search_key", query="Run")
    assert [row["hive_path"] for row in body["items"]] == ["SOFTWARE", "SYSTEM", "Users/jdoe/NTUSER.DAT"]
    assert len(fake.asked()) == 6  # each hive twice: with the recovery and without it
    assert all(call[0] == "-f" and "-d" not in call for call in fake.asked())
    assert body["input"]["path"] is None
    assert body["input"]["sha256"]  # the whole artifact's hash: several hives were asked


def test_a_path_narrows_the_question_to_one_hive_or_one_directory(tmp_path: Path) -> None:
    sk = {"--sk": ["Key: Run"]}
    context, _, fake = _setup(tmp_path, {"SOFTWARE": sk, "SYSTEM": sk, "NTUSER.DAT": sk})
    assert [row["hive_path"] for row in _ask(context, path="Users", mode="search_key", query="Run")["items"]] == ["Users/jdoe/NTUSER.DAT"]
    assert [row["hive_path"] for row in _ask(context, path="SYSTEM", mode="search_key", query="Run")["items"]] == ["SYSTEM"]
    assert len(fake.asked()) == 4


def test_a_dirty_hive_without_logs_is_not_asked_and_is_reported(tmp_path: Path) -> None:
    dirty = bytearray(HIVE_BYTES)
    dirty[4:8] = (2).to_bytes(4, "little")  # the two sequence numbers disagree: the hive was not closed cleanly
    context, case_dir, _ = _registry_case(tmp_path, hives={"SOFTWARE": bytes(dirty), "SYSTEM": HIVE_BYTES})
    fake = install_fake_recmd(tmp_path, {"SYSTEM": {"--sk": ["Key: Run"]}, "SOFTWARE": {"--sk": ["Key: Hidden"]}})
    body = _ask(with_tools(context, fake), mode="search_key", query="Run")
    assert [row["hive_path"] for row in body["items"]] == ["SYSTEM"]
    assert body["warnings"] == ["W_REGISTRY_DIRTY_HIVE_NO_LOGS"]
    assert len(fake.asked()) == 2


@pytest.mark.parametrize("query", ["a b", "x; rm -rf /", "q & whoami | cat", "`id` $(id)", "line\nbreak", "quote\"and'apostrophe", "--json /tmp/x"])
def test_a_query_is_always_one_argument_element(tmp_path: Path, query: str) -> None:
    context, _, fake = _setup(tmp_path, {"SOFTWARE": {}})
    _ask(context, path="SOFTWARE", mode="search_value", query=query)
    [call] = fake.asked()
    assert call[call.index("--sv") + 1] == query
    assert call.count(query) == 1


def test_a_dll_is_started_through_the_dotnet_runtime(tmp_path: Path) -> None:
    context, _, _ = _registry_case(tmp_path)
    fake = install_fake_recmd(tmp_path, {"SOFTWARE": {"--sk": ["Key: Run"]}}, as_dll=True)
    body = _ask(with_tools(context, fake), path="SOFTWARE", mode="search_key", query="Run")
    assert [row["key_path"] for row in body["items"]] == ["ROOT\\Run"]
    assert body["tool"]["version"] == "2.0.0.0"


def test_the_version_is_read_from_the_tool_and_remembered(tmp_path: Path) -> None:
    context, _, fake = _setup(tmp_path, {"SOFTWARE": {}}, version_text="RECmd version 3.1.0.7\nAuthor: someone")
    assert _ask(context, path="SOFTWARE", mode="key", query="K")["tool"]["version"] == "3.1.0.7"
    _ask(context, path="SOFTWARE", mode="key", query="K")
    assert fake.calls().count(["--version"]) == 1


# --- limits ---------------------------------------------------------------------------------------------------------------


def test_rows_are_cut_at_the_limit_and_the_result_says_so(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"--sk": [f"Key: K{index}" for index in range(5)]}})
    body = _ask(context, path="SOFTWARE", mode="search_key", query="K", limit=3)
    assert (len(body["items"]), body["truncated"]) == (3, True)
    assert _ask(context, path="SOFTWARE", mode="search_key", query="K", limit=5)["truncated"] is False


def test_a_limit_over_the_ceiling_is_refused_and_the_default_is_the_ceiling(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"--sk": [f"Key: K{index}" for index in range(5)]}})
    context.mcp_config.mcp.adhoc.registry.max_rows = 4
    context.mcp_config.mcp.adhoc.registry.default_rows = None  # the repository's mcp.yaml states it; an omitted one follows the ceiling
    refused = _refused(context, path="SOFTWARE", mode="search_key", query="K", limit=5)
    assert (refused["error_code"], refused["details"]["limit"]) == ("E_ADHOC_RESULT_TOO_LARGE", 4)
    body = _ask(context, path="SOFTWARE", mode="search_key", query="K")
    assert (len(body["items"]), body["truncated"]) == (4, True)


def test_the_default_limit_is_default_rows_and_stays_within_a_lowered_ceiling(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"--sk": [f"Key: K{index}" for index in range(150)]}})
    body = _ask(context, path="SOFTWARE", mode="search_key", query="K")
    assert (len(body["items"]), body["truncated"]) == (100, True)
    context.mcp_config.mcp.adhoc.registry.default_rows = 120
    assert len(_ask(context, path="SOFTWARE", mode="search_key", query="K")["items"]) == 120


def test_a_question_that_takes_too_long_is_stopped_and_names_the_tool_version(tmp_path: Path) -> None:
    context, case_dir, _ = _setup(tmp_path, {"SOFTWARE": {}}, sleep=30)
    context.mcp_config.mcp.adhoc.registry.timeout_seconds = 1
    body = _refused(context, path="SOFTWARE", mode="search_key", query="x")
    assert (body["error_code"], body["details"]["tool_version"]) == ("E_ADHOC_TIMEOUT", "2.0.0.0")
    entry = access_entries(case_dir)[-1]
    assert (entry["result_status"], entry["failure_phase"], entry["tool_version"]) == ("error", "execution_failed", "2.0.0.0")


# --- what is refused --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "field"),
    [
        ({"mode": "search_key", "query": "x", "recursive": True}, "recursive"),
        ({"mode": "key", "query": "x", "regex": True}, "regex"),
        ({"mode": "key", "query": "  "}, "query"),
        ({"mode": "key", "query": "x", "path": "../x"}, "path"),
    ],
)
def test_a_combination_a_mode_cannot_take_is_refused_before_anything_runs(tmp_path: Path, arguments: dict[str, Any], field: str) -> None:
    context, _, fake = _setup(tmp_path, {})
    body = _refused(context, **arguments)
    assert body["details"]["field"] == field
    assert body["error_code"] in {"E_ADHOC_PARAM_INVALID", "E_EVIDENCE_PATH_INVALID"}
    assert fake.asked() == []


def test_only_a_registry_artifact_can_be_asked(tmp_path: Path) -> None:
    root = write_files(tmp_path / "evidence" / "other", {"a.txt": "x"})
    cases = tmp_path / "cases"
    write_case(
        cases,
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry("registry-001", "file_collection", root)]}],
    )
    context = with_tools(make_context(cases), install_fake_recmd(tmp_path, {}))
    assert _refused(context, mode="key", query="x")["error_code"] == "E_ADHOC_PARAM_INVALID"


def test_a_single_hive_is_asked_alone_and_a_log_beside_it_is_not_part_of_it(tmp_path: Path) -> None:
    """A registry_hive is one file (ADR-0043, F-0055): a dirty one is reported even when a log sits next to it, and RECmd never gets the log."""
    dirty = bytearray(HIVE_BYTES)
    dirty[4:8] = (2).to_bytes(4, "little")
    context, _, root = _registry_case(tmp_path, hives={"SOFTWARE": bytes(dirty)}, kind="registry_hive")
    (root.parent / "SOFTWARE.LOG1").write_bytes(b"a log nobody registered")
    fake = install_fake_recmd(tmp_path, {"SOFTWARE": {"--sk": ["Key: Hidden"]}})
    body = _ask(with_tools(context, fake), mode="search_key", query="Hidden")
    assert (body["items"], body["warnings"]) == ([], ["W_REGISTRY_DIRTY_HIVE_NO_LOGS"])
    assert fake.asked() == []


def test_recmd_is_handed_a_single_hive_in_a_directory_of_its_own(tmp_path: Path) -> None:
    context, _, root = _registry_case(tmp_path, hives={"SOFTWARE": HIVE_BYTES}, kind="registry_hive")
    (root.parent / "SOFTWARE.LOG1").write_bytes(b"a log nobody registered")
    fake = install_fake_recmd(tmp_path, {"SOFTWARE": {"--sk": ["Key: Run"]}})
    _ask(with_tools(context, fake), mode="search_key", query="Run")
    call = fake.asked()[0]
    handed = Path(call[1])
    assert handed.name == "hive"  # a name the server chose (ADR-0237); without logs, as test_hive_state checks
    assert handed.parent != root.parent  # not the evidence directory, whose other files RECmd could look at


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_transaction_log_that_leads_out_of_the_artifact_is_refused(tmp_path: Path) -> None:
    """The log is an input RECmd would read, so it must lie inside the artifact like the hive does (F-0055)."""
    context, _, root = _registry_case(tmp_path)
    outside = tmp_path / "outside.LOG1"
    outside.write_bytes(b"not part of the artifact")
    (root / "SOFTWARE.LOG1").unlink()
    (root / "SOFTWARE.LOG1").symlink_to(outside)
    fake = install_fake_recmd(tmp_path, {"SOFTWARE": {"--sk": ["Key: Run"]}})
    assert _refused(with_tools(context, fake), path="SOFTWARE", mode="search_key", query="Run")["error_code"] == "E_EVIDENCE_PATH_INVALID"
    assert fake.asked() == []


def test_a_single_hive_artifact_takes_no_path(tmp_path: Path) -> None:
    context, _, _ = _registry_case(tmp_path, hives={"SOFTWARE": HIVE_BYTES}, kind="registry_hive")
    fake = install_fake_recmd(tmp_path, {"SOFTWARE": {"--sk": ["Key: Run"]}})
    server = with_tools(context, fake)
    assert [row["hive_path"] for row in _ask(server, mode="search_key", query="Run")["items"]] == ["SOFTWARE"]
    assert _refused(server, path="SOFTWARE", mode="search_key", query="Run")["error_code"] == "E_ADHOC_PARAM_INVALID"


def test_a_changed_hive_artifact_is_not_asked(tmp_path: Path) -> None:
    context, _, root = _registry_case(tmp_path)
    fake = install_fake_recmd(tmp_path, {})
    (root / "SOFTWARE").write_bytes(HIVE_BYTES + b"x")
    assert _refused(with_tools(context, fake), mode="key", query="x")["error_code"] == "E_INPUT_HASH_MISMATCH"
    assert fake.asked() == []


def test_nothing_is_written_to_the_case(tmp_path: Path) -> None:
    context, case_dir, _ = _setup(tmp_path, {"SOFTWARE": {"kn": {KEY_QUERY: RUN_KEY}}})
    before = sorted(str(path.relative_to(case_dir)) for path in case_dir.rglob("*"))
    _ask(context, path="SOFTWARE", mode="key", query=KEY_QUERY)
    after = sorted(
        str(path.relative_to(case_dir))
        for path in case_dir.rglob("*")
        if path.name != "access_log.sqlite" and not path.name.startswith("access_log.sqlite-")
    )
    assert after == before
    assert not list(case_dir.rglob("normalized.sqlite"))


# --- contract -----------------------------------------------------------------------------------------------------------------


def test_the_result_conforms_to_its_output_schema(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"kn": {KEY_QUERY: RUN_KEY}}})
    schema = next(spec.result_model for spec in TOOLS if spec.name == "query_registry_adhoc").model_json_schema()
    Draft202012Validator(schema).validate(_ask(context, path="SOFTWARE", mode="key", query=KEY_QUERY))


def test_a_query_is_recorded_with_the_tool_the_version_the_arguments_and_the_count(tmp_path: Path) -> None:
    context, case_dir, _ = _setup(tmp_path, {"SOFTWARE": {"kn": {KEY_QUERY: RUN_KEY}}})
    _ask(context, path="SOFTWARE", mode="key", query=KEY_QUERY, recursive=True)
    entry = access_entries(case_dir)[-1]
    assert (entry["event_type"], entry["result_status"], entry["requested_scope"]) == ("adhoc_query", "success", "artifact")
    assert (entry["tool"], entry["tool_version"], entry["result_count"], entry["relative_path"]) == ("RECmd", "2.0.0.0", 3, "SOFTWARE")
    assert (entry["requested_host_id"], entry["requested_artifact_id"], entry["artifact_id"]) == (HOST_ID, "registry-001", "registry-001")
    import json  # noqa: PLC0415

    assert json.loads(entry["args"]) == {"mode": "key", "query": KEY_QUERY, "recursive": True}
    _ask(context, path="SOFTWARE", mode="key", query=KEY_QUERY, max_value_chars=10, value_offset=2)
    assert json.loads(access_entries(case_dir)[-1]["args"]) == {"mode": "key", "query": KEY_QUERY, "max_value_chars": 10, "value_offset": 2}


@pytest.mark.parametrize(
    ("arguments", "status", "phase", "code"),
    [
        ({"mode": "search_key", "query": "x", "recursive": True}, "denied", "input_invalid", "E_ADHOC_PARAM_INVALID"),
        ({"mode": "key", "query": "x", "path": "nope"}, "error", "target_not_found", "E_EVIDENCE_NOT_FOUND"),
    ],
)
def test_a_refused_query_is_recorded_with_the_tool_and_its_version(
    tmp_path: Path, arguments: dict[str, Any], status: str, phase: str, code: str
) -> None:
    context, case_dir, _ = _setup(tmp_path, {})
    _refused(context, **arguments)
    entry = access_entries(case_dir)[-1]
    assert (entry["event_type"], entry["result_status"], entry["failure_phase"], entry["error_code"]) == ("adhoc_query", status, phase, code)
    assert (entry["tool"], entry["tool_version"]) == ("RECmd", "2.0.0.0")


def test_a_result_that_is_too_large_to_ask_for_is_recorded_as_denied_at_execution(tmp_path: Path) -> None:
    context, case_dir, _ = _setup(tmp_path, {"SOFTWARE": {}})
    _refused(context, path="SOFTWARE", mode="search_key", query="x", limit=10**6)
    entry = access_entries(case_dir)[-1]
    assert (entry["result_status"], entry["failure_phase"], entry["error_code"]) == ("denied", "execution_failed", "E_ADHOC_RESULT_TOO_LARGE")


def test_a_binary_hive_read_points_at_the_ad_hoc_query_when_it_is_available(tmp_path: Path) -> None:
    context, _, _ = _registry_case(tmp_path)
    fake = install_fake_recmd(tmp_path, {})
    arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "registry-001", "path": "SOFTWARE"}
    body = error(with_tools(context, fake), "read_evidence_file", arguments)
    suggestion = body["details"]["suggested_adhoc"]
    assert suggestion["tool"] == "query_registry_adhoc"
    assert suggestion["input"] == {
        **{key: arguments[key] for key in ("case_id", "host_id", "artifact_id", "path")},
        "mode": "search_key",
        "query": ".",
        "regex": True,
    }
    (tmp_path / "none.yaml").write_text("tools:\n  hayabusa: /x\n", encoding="utf-8")
    from dataclasses import replace  # noqa: PLC0415

    assert "suggested_adhoc" not in error(replace(context, tools_config_path=tmp_path / "none.yaml"), "read_evidence_file", arguments)["details"]


# --- a real RECmd, when one is at hand -------------------------------------------------------------------------------------------


@pytest.mark.skipif(
    not (__import__("os").environ.get("ATOAMI_RECMD_TOOLS") and __import__("os").environ.get("ATOAMI_RECMD_HIVE")),
    reason="set ATOAMI_RECMD_TOOLS (a tools.yaml with recmd) and ATOAMI_RECMD_HIVE (a real hive) to run",
)
def test_a_real_recmd_answers_a_search_and_a_key_lookup(tmp_path: Path) -> None:
    import os  # noqa: PLC0415
    import shutil  # noqa: PLC0415
    from dataclasses import replace  # noqa: PLC0415

    hive = tmp_path / "evidence" / "reg" / "NTUSER.DAT"
    hive.parent.mkdir(parents=True)
    shutil.copy(os.environ["ATOAMI_RECMD_HIVE"], hive)
    cases = tmp_path / "cases"
    write_case(
        cases,
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry("registry-001", "registry_dir", hive.parent)]}],
    )
    context = replace(make_context(cases), tools_config_path=Path(os.environ["ATOAMI_RECMD_TOOLS"]))
    found = _ask(context, mode="search_key", query="Software")
    assert found["items"]
    assert all(row["value_type"] is None for row in found["items"])
    assert any(row["last_written"] and row["last_written"].endswith("Z") for row in found["items"])
    # Look the hits up until one has values: a key lookup carries what the search lines do not.
    for row in found["items"]:
        looked_up = _ask(context, mode="key", query=row["key_path"].removeprefix("ROOT\\"))["items"]
        with_values = [item for item in looked_up if item["value_name"] is not None]
        if with_values:
            assert with_values[0]["value_type"].startswith("Reg")
            assert with_values[0]["last_written"].endswith("Z")
            assert with_values[0]["key_path"].startswith("ROOT\\")
            break
    else:
        pytest.fail("no key that the search found had a value")
    value_search = _ask(context, mode="search_data", query=with_values[0]["value_data"] or with_values[0]["value_name"])
    assert value_search["items"]


# --- review round 1 ----------------------------------------------------------------------------------------------------


def test_a_success_records_the_hash_of_what_was_asked(tmp_path: Path) -> None:
    import hashlib  # noqa: PLC0415

    context, case_dir, _ = _setup(tmp_path, {"SOFTWARE": {"--sk": ["Key: Run"]}, "SYSTEM": {"--sk": ["Key: Run"]}, "NTUSER.DAT": {}})
    one = _ask(context, path="SOFTWARE", mode="search_key", query="Run")
    assert access_entries(case_dir)[-1]["sha256"] == one["input"]["sha256"] == hashlib.sha256(HIVE_BYTES).hexdigest()
    many = _ask(context, mode="search_key", query="Run")
    assert access_entries(case_dir)[-1]["sha256"] == many["input"]["sha256"]
    assert many["input"]["sha256"] != one["input"]["sha256"]


def test_the_first_version_check_is_paid_out_of_the_requests_own_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time  # noqa: PLC0415

    from atoami.mcp import adhoc_registry  # noqa: PLC0415

    given: list[float] = []
    run = adhoc_registry.run_tool

    def observed(command: list[str], **kwargs: Any) -> Any:  # noqa: ANN401 -- run_tool's own signature
        given.append(kwargs["timeout_seconds"])
        return run(command, **kwargs)

    monkeypatch.setattr(adhoc_registry, "run_tool", observed)

    # The version check would take far longer than the bound below, which only leaves room for a loaded machine.
    context, case_dir, fake = _setup(tmp_path, {"SOFTWARE": {}}, version_sleep=60, sleep=5)
    context.mcp_config.mcp.adhoc.registry.timeout_seconds = 1
    started = time.monotonic()
    body = _refused(context, path="SOFTWARE", mode="search_key", query="x")
    assert body["error_code"] == "E_ADHOC_TIMEOUT"
    # The bound leaves room for a loaded machine; what the check was given is what says it came out of the request's second.
    assert time.monotonic() - started < 30
    assert [seconds <= 1 for seconds in given] == [True]
    assert fake.asked() == []
    # The version was never obtained, so none is claimed (docs/design/03-data-model.md 3.7節).
    assert "tool_version" not in body["details"]
    entry = access_entries(case_dir)[-1]
    assert (entry["failure_phase"], entry["tool"], entry["tool_version"]) == ("execution_failed", "RECmd", None)


def test_a_version_that_is_already_known_costs_the_request_nothing(tmp_path: Path) -> None:
    context, _, fake = _setup(tmp_path, {"SOFTWARE": {"--sk": ["Key: Run"]}}, version_sleep=1)
    context.mcp_config.mcp.adhoc.registry.timeout_seconds = 5
    _ask(context, path="SOFTWARE", mode="search_key", query="Run")
    context.mcp_config.mcp.adhoc.registry.timeout_seconds = 1
    assert len(_ask(context, path="SOFTWARE", mode="search_key", query="Run")["items"]) == 1
    assert fake.calls().count(["--version"]) == 1


def test_output_that_recmd_wrote_and_cannot_be_read_is_a_failure_not_a_missing_key(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"kn": {"Software": {"KeyName": "Software", "raw": "{truncated"}}}})
    body = _refused(context, path="SOFTWARE", mode="key", query="Software")
    assert body["error_code"] == "E_INTERNAL"
    assert body["details"]["tool_version"] == "2.0.0.0"
    absent = _ask(context, path="SOFTWARE", mode="key", query="Not\\There")
    assert (absent["items"], absent["warnings"]) == ([], ["W_REGISTRY_KEY_NOT_FOUND"])


def test_output_that_is_not_an_object_is_a_failure_too(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"kn": {"Software": {"KeyName": "Software", "raw": "[1, 2]"}}}})
    assert _refused(context, path="SOFTWARE", mode="key", query="Software")["error_code"] == "E_INTERNAL"


# --- integrity: only what RECmd reads is checked (ADR-0041) -----------------------------------------------------------


def test_an_adhoc_query_checks_the_hive_and_its_transaction_logs_and_nothing_else(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.core import case as core_case  # noqa: PLC0415
    from atoami.core import integrity  # noqa: PLC0415
    from atoami.mcp import evidence_target  # noqa: PLC0415
    from tests.mcp_evidence_harness import give_table  # noqa: PLC0415

    context, case_dir, root = _registry_case(tmp_path)
    give_table(case_dir, root, "registry-001")
    fake = install_fake_recmd(tmp_path, {"SOFTWARE": {"--sk": ["Key: Run"]}})
    context = with_tools(context, fake)
    hashed: list[str] = []
    real = integrity.sha256_of_file

    def spy(path: Path, check: Callable[[], None] | None = None) -> str:
        hashed.append(Path(path).name)
        return real(path, check)

    for module in (integrity, core_case, evidence_target):
        monkeypatch.setattr(module, "sha256_of_file", spy)
    _ask(context, path="SOFTWARE", mode="key", query="Run")
    assert sorted(hashed) == ["SOFTWARE", "SOFTWARE.LOG1"]


def test_a_changed_transaction_log_is_refused_with_its_path(tmp_path: Path) -> None:
    from tests.mcp_evidence_harness import give_table  # noqa: PLC0415

    context, case_dir, root = _registry_case(tmp_path)
    give_table(case_dir, root, "registry-001")
    context = with_tools(context, install_fake_recmd(tmp_path, {"SOFTWARE": {"--sk": ["Key: Run"]}}))
    (root / "SOFTWARE.LOG1").write_bytes(b"tampered")
    body = _refused(context, path="SOFTWARE", mode="key", query="Run")
    assert body["error_code"] == "E_INPUT_HASH_MISMATCH"
    assert body["details"]["path"] == "SOFTWARE.LOG1"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_registry_directory_containing_a_link_is_verified_whole(tmp_path: Path) -> None:
    """Whatever a hive or log is named through, a link anywhere in the artifact sends the check to the whole artifact (ADR-0041)."""
    from atoami.core import case as core_case  # noqa: PLC0415
    from tests.mcp_evidence_harness import give_table  # noqa: PLC0415

    other_hive = b"regf" + b"\x00" * 100 + b"B" + b"\x00" * 3991
    context, case_dir, root = _registry_case(
        tmp_path, hives={"real/A": HIVE_BYTES, "real/A.LOG1": b"real log", "B": other_hive, "aliases/A.LOG1": b"an unrelated log"}
    )
    (root / "aliases" / "A").symlink_to("../real/A")
    manifest = case_dir / "case.yaml"
    old = next(line.split(": ")[1] for line in manifest.read_text(encoding="utf-8").splitlines() if "sha256" in line)
    manifest.write_text(manifest.read_text(encoding="utf-8").replace(old, core_case._sha256_for_path(root)), encoding="utf-8")
    give_table(case_dir, root, "registry-001")
    context = with_tools(context, install_fake_recmd(tmp_path, {"A": {"--sk": ["Key: A"]}, "B": {"--sk": ["Key: B"]}}))
    arguments = {"path": "aliases/A", "mode": "key", "query": "Run"}
    assert _ask(context, **arguments)["input"]["path"] == "aliases/A"
    (root / "aliases" / "A").unlink()
    (root / "aliases" / "A").symlink_to("../B")
    assert _refused(context, **arguments)["error_code"] == "E_INPUT_HASH_MISMATCH"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_link_out_of_the_artifact_is_not_opened_when_looking_for_hives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PATH-008: hive discovery neither opens the link's target nor hands it to RECmd; an explicit path at the link is refused."""
    from atoami.core import case as core_case  # noqa: PLC0415
    from tests.mcp_evidence_harness import give_table  # noqa: PLC0415

    context, case_dir, root = _registry_case(tmp_path, hives={"SOFTWARE": HIVE_BYTES})
    outside = tmp_path / "outside" / "SECRET"
    outside.parent.mkdir()
    outside.write_bytes(HIVE_BYTES)  # a real hive, so opening it would find it
    (root / "escape").symlink_to(outside)
    # The link changes what the artifact hashes to, so the recorded hash and table are brought up to date.
    manifest = case_dir / "case.yaml"
    old = next(line.split(": ")[1] for line in manifest.read_text(encoding="utf-8").splitlines() if "sha256" in line)
    manifest.write_text(manifest.read_text(encoding="utf-8").replace(old, core_case._sha256_for_path(root)), encoding="utf-8")
    give_table(case_dir, root, "registry-001")
    fake = install_fake_recmd(tmp_path, {"SOFTWARE": {"--sk": ["Key: Run"]}})
    server = with_tools(context, fake)

    # Only the search for hives is watched: the integrity check before the read is a separate step and hashes what a link leads to.
    opened: list[Path] = []
    discovering = False
    real_open = Path.open

    def recording_open(self: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- Path.open's own signature
        if discovering:
            opened.append(Path(os.path.realpath(self)))
        return real_open(self, *args, **kwargs)

    def watched(function: Any) -> Any:  # noqa: ANN401 -- wraps either discovery function
        def wrapper(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            nonlocal discovering
            discovering = True
            try:
                return list(function(*args, **kwargs)) if inspect.isgeneratorfunction(function) else function(*args, **kwargs)
            finally:
                discovering = False

        return wrapper

    monkeypatch.setattr(Path, "open", recording_open)
    monkeypatch.setattr(adhoc_registry, "iter_hives", watched(adhoc_registry.iter_hives))
    monkeypatch.setattr(adhoc_registry, "_require_candidates_readable", watched(adhoc_registry._require_candidates_readable))
    rows = _ask(server, mode="search_key", query="Run")["items"]
    monkeypatch.undo()

    assert [row["hive_path"] for row in rows] == ["SOFTWARE"]
    assert opened  # the discovery was watched
    assert Path(os.path.realpath(outside)) not in opened
    assert all(Path(os.path.realpath(outside)).name not in call[1] for call in fake.asked())
    assert _refused(server, path="escape", mode="search_key", query="Run")["error_code"] == "E_EVIDENCE_PATH_INVALID"


# --- the length of a value (ADR-0191, 14.62) -----------------------------------------------------------------------


def _key_of(*values: tuple[str, str | None]) -> dict[str, Any]:
    return {
        "KeyPath": "ROOT\\V",
        "KeyName": "V",
        "LastWriteTimestamp": "2026-01-15T09:01:00.0000000Z",
        "SubKeys": [],
        "Values": [{"ValueName": name, "ValueType": "RegSz", "ValueData": data} for name, data in values],
    }


def _values_case(tmp_path: Path, *values: tuple[str, str | None]) -> Any:  # noqa: ANN401 -- an McpContext
    return _setup(tmp_path, {"SOFTWARE": {"kn": {"V": _key_of(*values)}}})[0]


def test_rvc_001_a_value_is_cut_to_the_default_and_says_how_long_it_was(tmp_path: Path) -> None:
    context = _values_case(tmp_path, ("long", "a" * 300), ("exact", "b" * 256), ("empty", ""))
    body = _ask(context, path="SOFTWARE", mode="key", query="V")
    long, exact, empty = body["items"]
    assert (long["value_data"], long["value_data_length"], long["value_data_truncated"]) == ("a" * 256, 300, True)
    assert (exact["value_data"], exact["value_data_length"], exact["value_data_truncated"]) == ("b" * 256, 256, False)
    assert (empty["value_data"], empty["value_data_length"], empty["value_data_truncated"]) == ("", 0, False)
    assert body["warnings"] == ["W_ADHOC_VALUE_TRUNCATED"]


def test_rvc_001_a_key_without_values_has_no_length_and_no_warning(tmp_path: Path) -> None:
    context = _values_case(tmp_path)
    (row,) = _ask(context, path="SOFTWARE", mode="key", query="V")["items"]
    assert (row["value_data"], row["value_data_length"], row["value_data_truncated"]) == (None, None, False)
    assert _ask(context, path="SOFTWARE", mode="key", query="V")["warnings"] == []


def test_rvc_002_a_long_value_is_read_in_parts_that_join_to_the_whole(tmp_path: Path) -> None:
    whole = "".join(chr(ord("a") + index % 26) for index in range(100_000))
    context = _values_case(tmp_path, ("long", whole))
    first = _ask(context, path="SOFTWARE", mode="key", query="V", max_value_chars=65536)["items"][0]
    second = _ask(context, path="SOFTWARE", mode="key", query="V", max_value_chars=65536, value_offset=65536)["items"][0]
    assert len(second["value_data"]) == 34_464
    assert first["value_data"] + second["value_data"] == whole
    assert (first["value_data_truncated"], second["value_data_truncated"], second["value_data_length"]) == (True, True, 100_000)
    past = _ask(context, path="SOFTWARE", mode="key", query="V", value_offset=100_000)["items"][0]
    assert (past["value_data"], past["value_data_truncated"]) == ("", True)


def test_rvc_003_characters_are_counted_in_code_points(tmp_path: Path) -> None:
    value = "\U0001f600" * 5
    context = _values_case(tmp_path, ("emoji", value))
    row = _ask(context, path="SOFTWARE", mode="key", query="V", max_value_chars=2, value_offset=1)["items"][0]
    assert (row["value_data"], row["value_data_length"], row["value_data_truncated"]) == ("\U0001f600" * 2, 5, True)


def test_rvc_004_a_search_row_and_a_raw_row_follow_the_same_rule(tmp_path: Path) -> None:
    long_name = "n" * 400
    lines = [
        f"Key: {long_name}, Value: v, Data: " + "d" * 300,
        "Key: B, Value: has, Value: inside, Data: " + "r" * 300,
    ]
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"--sd": lines, "--sk": ["Key: K"]}})
    data, raw = _ask(context, path="SOFTWARE", mode="search_data", query="x")["items"]
    assert (len(data["value_data"]), data["value_data_length"], data["value_data_truncated"]) == (256, 300, True)
    assert data["key_path"] == f"ROOT\\{long_name}"
    assert (raw["value_data"], len(raw["raw"]), raw["value_data_truncated"]) == (None, 256, True)
    whole = lines[1]
    assert raw["value_data_length"] == len(whole)
    rest = _ask(context, path="SOFTWARE", mode="search_data", query="x", value_offset=256)["items"][1]
    assert raw["raw"] + rest["raw"] == whole
    (key_row,) = _ask(context, path="SOFTWARE", mode="search_key", query="K")["items"]
    assert (key_row["value_data_length"], key_row["value_data_truncated"]) == (None, False)


@pytest.mark.parametrize(
    ("arguments", "code", "field"),
    [
        ({"max_value_chars": 0}, "E_ADHOC_RESULT_TOO_LARGE", "max_value_chars"),
        ({"max_value_chars": 65537}, "E_ADHOC_RESULT_TOO_LARGE", "max_value_chars"),
        ({"limit": 0}, "E_ADHOC_RESULT_TOO_LARGE", "limit"),
        ({"limit": 1001}, "E_ADHOC_RESULT_TOO_LARGE", "limit"),
        ({"value_offset": -1}, "E_ADHOC_PARAM_INVALID", None),
    ],
)
def test_rvc_005_arguments_out_of_range_are_refused(tmp_path: Path, arguments: dict[str, Any], code: str, field: str | None) -> None:
    context = _values_case(tmp_path, ("v", "x"))
    refused = _refused(context, path="SOFTWARE", mode="key", query="V", **arguments)
    assert refused["error_code"] == code
    assert refused["details"]["field"] == (field or next(iter(arguments)))
    if field:
        assert refused["details"][field] == {"max_value_chars": 65536, "limit": 1000}[field]


def test_rvc_007_defaults_are_checked_against_the_maxima_and_follow_a_lowered_maximum() -> None:
    from pydantic import ValidationError  # noqa: PLC0415

    from atoami.config import McpAdhocRegistryConfig  # noqa: PLC0415

    for bad in (
        {"default_rows": 1001},
        {"default_value_chars": 65537},
        {"default_rows": 0},
        {"default_value_chars": 0},
        {"max_value_chars": 0},
        {"max_rows": 0},
    ):
        with pytest.raises(ValidationError):
            McpAdhocRegistryConfig(**bad)
    lowered = McpAdhocRegistryConfig(max_rows=50, max_value_chars=100)
    assert (lowered.effective_default_rows, lowered.effective_default_value_chars) == (50, 100)
    assert McpAdhocRegistryConfig().effective_default_rows == 100
    assert McpAdhocRegistryConfig().effective_default_value_chars == 256


def test_rvc_007_a_lowered_maximum_alone_bounds_what_an_omitted_argument_returns(tmp_path: Path) -> None:
    context = _values_case(tmp_path, ("long", "a" * 300))
    context.mcp_config.mcp.adhoc.registry.max_value_chars = 100
    context.mcp_config.mcp.adhoc.registry.default_value_chars = None
    row = _ask(context, path="SOFTWARE", mode="key", query="V")["items"][0]
    assert (len(row["value_data"]), row["value_data_length"]) == (100, 300)


def test_rvc_008_the_description_matches_the_catalog_and_the_schema_has_the_new_fields() -> None:
    from atoami.mcp.adhoc_registry import QUERY_REGISTRY_ADHOC_TOOL  # noqa: PLC0415

    properties = QUERY_REGISTRY_ADHOC_TOOL.result_model.model_json_schema()["$defs"]["RegistryRow"]["properties"]
    assert {"value_data_length", "value_data_truncated"} <= set(properties)
    assert {"value_data_length", "value_data_truncated"} <= set(
        QUERY_REGISTRY_ADHOC_TOOL.result_model.model_json_schema()["$defs"]["RegistryRow"]["required"]
    )
    assert {"max_value_chars", "value_offset"} <= set(QUERY_REGISTRY_ADHOC_TOOL.properties)
    assert "value_data_truncated" in QUERY_REGISTRY_ADHOC_TOOL.description


# --- RWT: the key's last-write time (ADR-0197, 14.67) -----------------------------------------------------------------

T0 = 1_700_000_000  # 2023-11-14T22:13:20Z
RUN = "Software\\Microsoft\\Windows\\CurrentVersion\\Run"


def _at(seconds: int, micro: int = 0) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{micro:06d}Z"


def _tree(keys: dict[str, int], *, root: str = "ROOT", root_time: int = T0 - 1000) -> Key:
    """A hive root with one key per path (``a\\b``), each written at the given second; the keys on the way are written at ``root_time``."""
    top = Key(root, last_written=root_time)
    for path, written in keys.items():
        key = top
        for part in path.split("\\"):
            key = key.add(part, last_written=root_time)
        key.last_written = written
    return top


def _times_case(tmp_path: Path, hives: dict[str, bytes], scenario: dict[str, dict[str, Any]] | None = None) -> tuple[Any, Path, Any]:
    context, case_dir, _ = _registry_case(tmp_path, hives=hives)
    fake = install_fake_recmd(tmp_path, scenario or {})
    return with_tools(context, fake), case_dir, fake


def _watch_yarp(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every hive yarp is asked to open."""
    opened: list[str] = []
    real = adhoc_registry.open_hive

    def spy(hive: Path, logs: dict[str, Path]) -> Any:  # noqa: ANN401 -- yarp's hive
        opened.append(hive.name)
        return real(hive, logs)

    monkeypatch.setattr(adhoc_registry, "open_hive", spy)
    return opened


def test_rwt_001_the_range_is_read_as_query_records_reads_it(tmp_path: Path) -> None:
    software = build_hive(_tree({RUN: T0, "Software\\Other": T0 + 3600}))
    context, _, _ = _times_case(tmp_path, {"SOFTWARE": software}, {"SOFTWARE": {"--sk": ["Key: " + RUN, "Key: Software\\Other"]}})
    for field, bad in (("from", "2023-11-14T22:13:20"), ("to", "yesterday")):
        refused = _refused(context, mode="search_key", query="x", **{field: bad})
        assert (refused["error_code"], refused["details"]["field"]) == ("E_QUERY_DATETIME_INVALID", field)
    # +09:00 is the same instant as 22:13:20Z; either end alone is accepted; both ends are included.
    at = lambda **bounds: [row["key_path"] for row in _ask(context, mode="search_key", query="x", **bounds)["items"]]  # noqa: E731
    assert at(**{"from": "2023-11-15T07:13:20+09:00", "to": "2023-11-14T22:13:20Z"}) == ["ROOT\\" + RUN]
    assert at(**{"from": "2023-11-14T23:13:20Z"}) == ["ROOT\\Software\\Other"]
    assert at(to="2023-11-14T22:13:20Z") == ["ROOT\\" + RUN]
    assert at(**{"from": "2023-11-14T23:13:21Z", "to": "2023-11-14T22:13:20Z"}) == []


def test_rwt_002_a_key_lookup_with_a_range_keeps_the_subkeys_recmd_wrote_in_it(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"kn": {KEY_QUERY: RUN_KEY}}})
    body = _ask(
        context, path="SOFTWARE", mode="key", query=KEY_QUERY, recursive=True, **{"from": "2026-01-16T10:00:00Z", "to": "2026-01-17T00:00:00Z"}
    )
    assert [row["key_path"].rsplit("\\", 1)[1] for row in body["items"]] == ["Sub", "Empty"]
    assert "time_tool" not in body
    assert body["tool"] == {"name": "RECmd", "version": "2.0.0.0"}


def test_rwt_003_a_search_with_a_range_gets_the_key_times_from_the_hive(tmp_path: Path) -> None:
    software = build_hive(_tree({RUN: T0, "Software\\Other": T0 + 3600}))
    lines = [
        f"Key: {RUN}, Value: Updater, Data: powershell",
        "Key: Software\\Other, Value: n, Data: powershell",
        "Key: Software\\Gone, Value: n, Data: powershell",
        "Key: not a split line",
    ]
    node = {"KeyPath": "ROOT\\" + RUN, "KeyName": "Run", "LastWriteTimestamp": "2023-11-14T22:13:20.0000000Z", "SubKeys": [], "Values": []}
    context, _, _ = _times_case(tmp_path, {"SOFTWARE": software}, {"SOFTWARE": {"--sd": lines, "kn": {RUN: node}}})
    body = _ask(context, path="SOFTWARE", mode="search_data", query="powershell", **{"from": _at(T0), "to": _at(T0)})
    assert [(row["key_path"], row["last_written"]) for row in body["items"]] == [("ROOT\\" + RUN, _at(T0))]
    assert body["time_tool"] == {"name": "yarp", "version": adhoc_registry.yarp_version()}
    assert body["warnings"] == []
    by_key = _ask(context, path="SOFTWARE", mode="key", query=RUN)["items"]
    assert by_key[0]["last_written"] == body["items"][0]["last_written"]


def test_rwt_004_a_search_without_a_range_opens_only_the_hives_that_matched_and_gives_times(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened = _watch_yarp(monkeypatch)
    hives = {"SOFTWARE": build_hive(_tree({RUN: T0})), "SYSTEM": build_hive(_tree({RUN: T0 + 5}))}
    context, _, _ = _times_case(tmp_path, hives, {"SOFTWARE": {"--sk": ["Key: " + RUN]}, "SYSTEM": {"--sk": []}})
    body = _ask(context, mode="search_key", query="Run")
    assert opened == ["SOFTWARE"]
    assert [(row["key_path"], row["last_written"]) for row in body["items"]] == [("ROOT\\" + RUN, _at(T0))]
    assert body["time_tool"] == {"name": "yarp", "version": adhoc_registry.yarp_version()}
    assert "key_times_unread_hives" not in body


def test_rwt_005_written_keys_lists_the_keys_of_the_range_in_order_without_recmd(tmp_path: Path) -> None:
    software = build_hive(_tree({RUN: T0 + 20, "Software\\Late": T0 + 40, "Software\\Early": T0 + 10, "Outside": T0 + 9000}))
    odd = build_hive(_tree({"Child": T0 + 30}, root="SyntheticRoot"))
    context, _, fake = _times_case(tmp_path, {"SOFTWARE": software, "Users/jdoe/NTUSER.DAT": odd})
    window = {"from": _at(T0 + 10), "to": _at(T0 + 40)}
    body = _ask(context, mode="written_keys", **window)
    assert fake.calls() == []
    assert body["tool"] == {"name": "yarp", "version": adhoc_registry.yarp_version()}
    assert [(row["last_written"], row["hive_path"], row["key_path"]) for row in body["items"]] == [
        (_at(T0 + 10), "SOFTWARE", "ROOT\\Software\\Early"),
        (_at(T0 + 20), "SOFTWARE", "ROOT\\" + RUN),
        (_at(T0 + 30), "Users/jdoe/NTUSER.DAT", "SyntheticRoot\\Child"),
        (_at(T0 + 40), "SOFTWARE", "ROOT\\Software\\Late"),
    ]
    assert all(row[name] is None for row in body["items"] for name in ("value_name", "value_type", "value_data", "value_data_length"))
    assert [row["key_path"] for row in _ask(context, mode="written_keys", path="Users", **window)["items"]] == ["SyntheticRoot\\Child"]
    cut = _ask(context, mode="written_keys", limit=2, **window)
    assert (len(cut["items"]), cut["truncated"]) == (2, True)
    assert fake.calls() == []


def test_rwt_006_written_keys_takes_no_query_and_needs_a_range(tmp_path: Path) -> None:
    context, _, _ = _times_case(tmp_path, {"SOFTWARE": build_hive(_tree({RUN: T0}))})
    assert _refused(context, mode="written_keys", query="x", to=_at(T0))["error_code"] == "E_ADHOC_PARAM_INVALID"
    assert _refused(context, mode="written_keys")["error_code"] == "E_ADHOC_PARAM_INVALID"
    assert _refused(context, mode="search_key")["error_code"] == "E_ADHOC_PARAM_INVALID"


def test_rwt_007_a_time_is_cut_to_microseconds_not_rounded(tmp_path: Path) -> None:
    key = _tree({RUN: T0})
    key.find(RUN).last_written_ticks = 11  # 1.1 microseconds: yarp's float conversion gives 2
    hive = build_hive(key)
    assert Registry.RegistryHive(io.BytesIO(hive)).find_key(RUN).last_written_timestamp().microsecond == 2
    node = {
        "KeyPath": "ROOT\\" + RUN,
        "KeyName": "Run",
        "LastWriteTimestamp": "2023-11-14T22:13:20.0000011Z",
        "SubKeys": [],
        "Values": [],
    }
    context, _, _ = _times_case(tmp_path, {"SOFTWARE": hive}, {"SOFTWARE": {"--sk": ["Key: " + RUN], "kn": {RUN: node}}})
    window = {"from": _at(T0, 1), "to": _at(T0, 1)}
    written = _ask(context, mode="written_keys", **window)["items"][0]["last_written"]
    searched = _ask(context, mode="search_key", query="Run", **window)["items"][0]["last_written"]
    assert written == searched == _at(T0, 1) == _ask(context, path="SOFTWARE", mode="key", query=RUN)["items"][0]["last_written"]


def test_rwt_008_a_hive_yarp_cannot_read_gives_no_times_and_says_so_once(tmp_path: Path) -> None:
    good = build_hive(_tree({RUN: T0}))
    dirty = build_hive(_tree({"Software\\Old": T0}), dirty=True)
    hives = {"SOFTWARE": good, "BROKEN": b"regf" + b"\xff" * 4092, "SYSTEM": dirty, "SYSTEM.LOG1": b"regf" + b"\xff" * 600}
    lines = {"--sk": ["Key: " + RUN, "Key: Software\\Old"]}
    context, _, _ = _times_case(tmp_path, hives, {"SOFTWARE": lines, "BROKEN": lines, "SYSTEM": lines})
    window = {"from": _at(T0), "to": _at(T0)}
    for body in (_ask(context, mode="written_keys", **window), _ask(context, mode="search_key", query="x", **window)):
        assert [row["hive_path"] for row in body["items"]] == ["SOFTWARE"]
        assert body["warnings"] == ["W_REGISTRY_KEY_TIMES_UNREADABLE"]
        assert body["key_times_unread_hives"] == ["BROKEN", "SYSTEM"]
    clean = _ask(context, path="SOFTWARE", mode="written_keys", **window)
    assert clean["warnings"] == []
    assert "key_times_unread_hives" not in clean


def test_rwt_009_a_dirty_hive_without_logs_is_skipped_before_either_tool_reads_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened = _watch_yarp(monkeypatch)
    dirty = build_hive(_tree({RUN: T0}), dirty=True)
    context, _, fake = _times_case(tmp_path, {"SOFTWARE": dirty}, {"SOFTWARE": {"--sk": ["Key: " + RUN]}})
    window = {"from": _at(T0), "to": _at(T0)}
    for body in (_ask(context, mode="written_keys", **window), _ask(context, mode="search_key", query="x", **window)):
        assert (body["items"], body["warnings"]) == ([], ["W_REGISTRY_DIRTY_HIVE_NO_LOGS"])
    assert opened == []
    assert fake.asked() == []


def test_rwt_010_the_log_and_the_description_name_every_reader(tmp_path: Path) -> None:
    software = build_hive(_tree({RUN: T0}))
    context, case_dir, _ = _times_case(tmp_path, {"SOFTWARE": software}, {"SOFTWARE": {"--sk": ["Key: " + RUN]}})
    window = {"from": _at(T0), "to": _at(T0, 5)}
    version = adhoc_registry.yarp_version()
    _ask(context, mode="written_keys", **window)
    entry = access_entries(case_dir)[-1]
    assert (entry["tool"], entry["tool_version"], entry["result_count"]) == ("yarp", version, 1)
    assert json.loads(entry["args"]) == {"mode": "written_keys", "from": _at(T0), "to": _at(T0, 5)}
    _ask(context, mode="search_key", query="Run", **window)
    entry = access_entries(case_dir)[-1]
    assert (entry["tool"], entry["tool_version"]) == ("RECmd+yarp", f"2.0.0.0+{version}")
    _ask(context, mode="search_key", query="Run")
    assert (access_entries(case_dir)[-1]["tool"], access_entries(case_dir)[-1]["tool_version"]) == ("RECmd+yarp", f"2.0.0.0+{version}")
    _ask(context, path="SOFTWARE", mode="key", query=RUN)
    assert (access_entries(case_dir)[-1]["tool"], access_entries(case_dir)[-1]["tool_version"]) == ("RECmd", "2.0.0.0")
    _refused(context, mode="written_keys")
    assert access_entries(case_dir)[-1]["tool"] == "yarp"
    spec = next(spec for spec in TOOLS if spec.name == "query_registry_adhoc")
    assert "written_keys" in spec.properties["mode"]["enum"]
    assert {"from", "to"} <= set(spec.properties)
    assert "query" not in spec.required


def test_rwt_012_a_line_equal_to_the_roots_name_is_the_root_unless_a_subkey_has_that_name(tmp_path: Path) -> None:
    ambiguous = _tree({}, root_time=T0)
    ambiguous.add("ROOT", last_written=T0 + 100)
    plain = _tree({"Child": T0}, root_time=T0 + 50)
    hives = {"AMBIGUOUS": build_hive(ambiguous), "PLAIN": build_hive(plain)}
    lines = {"--sk": ["Key: ROOT"]}
    context, _, _ = _times_case(tmp_path, hives, {"AMBIGUOUS": lines, "PLAIN": lines})
    body = _ask(context, mode="search_key", query="ROOT", **{"from": _at(T0), "to": _at(T0 + 200)})
    assert [(row["hive_path"], row["last_written"]) for row in body["items"]] == [("PLAIN", _at(T0 + 50))]


def test_rwt_013_a_single_log_is_replayed_into_a_dirty_hive_and_ignored_by_a_clean_one(tmp_path: Path) -> None:
    base = _tree({"Software\\Old": T0})
    updated = _tree({"Software\\Old": T0, "Software\\OnlyInLog": T0 + 60})
    log = build_transaction_log(build_hive(updated), sequence=2)
    clean_log = build_hive(_tree({"Software\\Old": T0}))
    hives = {
        "ONE": build_hive(base, dirty=True),
        "ONE.LOG1": log,
        "TWO": build_hive(base, dirty=True),
        "TWO.LOG2": log,
        "CLEAN": clean_log,
        "CLEAN.LOG1": log,
    }
    context, _, _ = _times_case(tmp_path, hives, {name: {"--sk": ["Key: Software\\OnlyInLog"]} for name in ("ONE", "TWO", "CLEAN")})
    window = {"from": _at(T0 + 60), "to": _at(T0 + 60)}
    written = _ask(context, mode="written_keys", **window)
    assert [(row["hive_path"], row["key_path"]) for row in written["items"]] == [
        ("ONE", "ROOT\\Software\\OnlyInLog"),
        ("TWO", "ROOT\\Software\\OnlyInLog"),
    ]
    searched = _ask(context, mode="search_key", query="OnlyInLog", **window)
    assert [row["hive_path"] for row in searched["items"]] == ["ONE", "TWO"]
    assert written["warnings"] == searched["warnings"] == []


def test_rwt_013_both_logs_are_replayed_with_the_automatic_scheme(tmp_path: Path) -> None:
    updated = _tree({"Software\\OnlyInLog": T0 + 60})
    hives = {
        "SOFTWARE": build_hive(_tree({"Software\\Old": T0}), dirty=True),
        "SOFTWARE.LOG1": build_transaction_log(build_hive(updated), sequence=2),
        "SOFTWARE.LOG2": build_transaction_log(build_hive(updated), sequence=3),
    }
    context, _, _ = _times_case(tmp_path, hives)
    body = _ask(context, mode="written_keys", **{"from": _at(T0 + 60)})
    assert [row["key_path"] for row in body["items"]] == ["ROOT\\Software\\OnlyInLog"]
    assert body["warnings"] == []


def test_rwt_014_a_recovered_key_is_selected_by_the_time_recmd_wrote(tmp_path: Path) -> None:
    deleted = {"KeyPath": "ROOT\\" + RUN, "KeyName": "Run", "LastWriteTimestamp": "2026-01-16T10:00:00.0000000Z", "SubKeys": [], "Values": []}
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"kn": {KEY_QUERY: deleted}}})
    body = _ask(context, path="SOFTWARE", mode="key", query=KEY_QUERY, **{"from": "2026-01-16T00:00:00Z"})
    assert [row["last_written"] for row in body["items"]] == ["2026-01-16T10:00:00.000000Z"]


def test_rwt_015_written_keys_is_refused_when_recmd_is_not_configured(tmp_path: Path) -> None:
    context, _, _ = _registry_case(tmp_path, hives={"SOFTWARE": build_hive(_tree({RUN: T0}))})
    from dataclasses import replace  # noqa: PLC0415

    unconfigured = tmp_path / "empty-tools.yaml"
    unconfigured.write_text("tools:\n  hayabusa: /x\n", encoding="utf-8")
    context = replace(context, tools_config_path=unconfigured)
    assert _refused(context, mode="written_keys", **{"from": _at(T0)})["error_code"] == "E_ADHOC_TOOL_UNAVAILABLE"
    assert any(spec.name == "query_registry_adhoc" for spec in TOOLS)
    assert _capabilities_adhoc(context)["registry_entries"]["available"] is False


# --- LWCHANGE 1 -------------------------------------------------------------------------------------------------------


def test_rwt_017_a_request_that_runs_past_its_time_while_yarp_reads_is_not_answered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time  # noqa: PLC0415

    context, _, _ = _times_case(tmp_path, {"SOFTWARE": build_hive(_tree({RUN: T0}))}, {"SOFTWARE": {"--sk": ["Key: " + RUN]}})
    context.mcp_config.mcp.adhoc.registry.timeout_seconds = 1
    real = adhoc_registry.open_hive

    def slow(hive: Path, logs: dict[str, Path]) -> Any:  # noqa: ANN401 -- yarp's hive
        time.sleep(1.5)
        return real(hive, logs)

    monkeypatch.setattr(adhoc_registry, "open_hive", slow)
    assert _refused(context, mode="written_keys", **{"from": _at(T0)})["error_code"] == "E_ADHOC_TIMEOUT"
    assert _refused(context, mode="search_key", query="Run", **{"from": _at(T0)})["error_code"] == "E_ADHOC_TIMEOUT"


def test_rwt_018_written_keys_keeps_only_the_rows_it_can_return(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    keys = {f"K{index:02d}": T0 + index for index in range(20)}
    context, _, _ = _times_case(tmp_path, {"A": build_hive(_tree(keys)), "B": build_hive(_tree({"Late": T0 + 100}))})
    calls: list[int] = []
    real = adhoc_registry._row

    def counted(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- the row builder's own signature
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(adhoc_registry, "_row", counted)
    body = _ask(context, mode="written_keys", limit=2, **{"from": _at(T0)})
    assert [row["key_path"] for row in body["items"]] == ["ROOT\\K00", "ROOT\\K01"]
    assert body["truncated"] is True
    assert len(calls) <= 3


def test_rwt_019_a_key_written_at_filetime_zero_is_listed_and_found_as_recmd_reports_it(tmp_path: Path) -> None:
    key = _tree({RUN: T0})
    key.find(RUN).last_written = -11_644_473_600  # FILETIME 0
    context, _, _ = _times_case(tmp_path, {"SOFTWARE": build_hive(key)}, {"SOFTWARE": {"--sk": ["Key: " + RUN]}})
    window = {"from": "1601-01-01T00:00:00Z", "to": "1601-01-01T00:00:00Z"}
    written = _ask(context, mode="written_keys", **window)
    searched = _ask(context, mode="search_key", query="Run", **window)
    assert [row["last_written"] for row in written["items"] + searched["items"]] == ["1601-01-01T00:00:00.000000Z"] * 2


def test_rwt_020_a_search_that_found_only_raw_lines_still_opens_the_hive_that_matched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened = _watch_yarp(monkeypatch)
    lines = {"--sd": ["Key: a, Value: b, Value: c, Data: d"]}
    context, _, _ = _times_case(tmp_path, {"SOFTWARE": build_hive(_tree({RUN: T0}))}, {"SOFTWARE": lines})
    ranged = _ask(context, mode="search_data", query="d", **{"from": _at(T0)})
    assert (ranged["items"], opened) == ([], ["SOFTWARE"])  # a raw line has no time, so a range does not return it
    whole = _ask(context, mode="search_data", query="d")
    assert [(row.get("raw"), row["key_path"], row["is_deleted"]) for row in whole["items"]] == [("Key: a, Value: b, Value: c, Data: d", None, False)]
    assert whole["warnings"] == ["W_ADHOC_ROW_UNPARSED"]


# --- RDR: recovered rows and the root's name (ADR-0198, 14.68) ---------------------------------------------------------

MARK = " (Deleted: True)"


def _recovered_case(tmp_path: Path, keys: dict[str, int], scenario: dict[str, Any], **tree: Any) -> tuple[Any, Any]:  # noqa: ANN401 -- the keyword arguments of ``_tree``
    """One hive ``SOFTWARE`` holding ``keys``, and RECmd's two answers: ``scenario`` with the recovery, its ``norecover`` entries without."""
    context, _, fake = _times_case(tmp_path, {"SOFTWARE": build_hive(_tree(keys, **tree))}, {"SOFTWARE": scenario})
    return context, fake


def _summary(body: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [(row["key_path"], row["value_name"], row["value_data"], row["is_deleted"]) for row in body["items"]]


def test_rdr_001_a_deleted_keys_lines_lose_the_mark_once_and_say_so(tmp_path: Path) -> None:
    scenario = {
        "--sk": ["Key: Live", f"Key: Gone{MARK}"],
        "--sv": ["Key: Live, Value: v", f"Key: Gone, Value: old{MARK}"],
        "--sd": ["Key: Live, Value: v, Data: d", f"Key: Gone, Value: n, Data: x{MARK}"],
        "norecover": {"--sk": ["Key: Live"], "--sv": ["Key: Live, Value: v"], "--sd": ["Key: Live, Value: v, Data: d"]},
    }
    context, _ = _recovered_case(tmp_path, {"Live": T0}, scenario)
    assert _summary(_ask(context, mode="search_key", query="x")) == [("ROOT\\Live", None, None, False), ("ROOT\\Gone", None, None, True)]
    assert _summary(_ask(context, mode="search_value", query="x")) == [("ROOT\\Live", "v", None, False), ("ROOT\\Gone", "old", None, True)]
    data = _ask(context, mode="search_data", query="x")
    assert _summary(data) == [("ROOT\\Live", "v", "d", False), ("ROOT\\Gone", "n", "x", True)]
    assert [row["last_written"] for row in data["items"]] == [_at(T0), None]


def test_rdr_002_an_allocated_record_that_ends_with_the_words_is_never_cut(tmp_path: Path) -> None:
    both = {
        "--sk": [f"Key: Live{MARK}"],
        "--sv": [f"Key: Live{MARK}, Value: v{MARK}"],
        "--sd": [f"Key: Live{MARK}, Value: v, Data: d{MARK}"],
    }
    context, _ = _recovered_case(tmp_path, {f"Live{MARK}": T0}, both)
    assert _summary(_ask(context, mode="search_key", query="x")) == [(f"ROOT\\Live{MARK}", None, None, False)]
    assert _summary(_ask(context, mode="search_value", query="x")) == [(f"ROOT\\Live{MARK}", f"v{MARK}", None, False)]
    assert _summary(_ask(context, mode="search_data", query="x")) == [(f"ROOT\\Live{MARK}", "v", f"d{MARK}", False)]


def test_rdr_003_a_recovered_line_without_the_mark_that_cannot_be_placed_is_raw(tmp_path: Path) -> None:
    scenario = {
        "--sk": ["Key: Gone"],
        "--sd": ["Key: Nowhere, Value: n, Data: x"],
        "norecover": {"--sk": [], "--sd": []},
    }
    context, _ = _recovered_case(tmp_path, {"Live": T0}, scenario)
    for mode, line in (("search_key", "Key: Gone"), ("search_data", "Key: Nowhere, Value: n, Data: x")):
        body = _ask(context, mode=mode, query="x")
        assert [(row.get("raw"), row["key_path"], row["is_deleted"]) for row in body["items"]] == [(line, None, True)]
        assert body["warnings"] == ["W_ADHOC_ROW_UNPARSED"]


def test_rdr_004_lines_are_counted_as_a_multiset(tmp_path: Path) -> None:
    line = "Key: Live, Value: v, Data: d"
    context, _ = _recovered_case(tmp_path, {"Live": T0}, {"--sd": [line, line], "norecover": {"--sd": [line]}})
    assert _summary(_ask(context, mode="search_data", query="x")) == [("ROOT\\Live", "v", "d", False), ("ROOT\\Live", "v", "d", True)]


def test_rdr_005_a_key_lookup_marks_the_rows_the_second_run_does_not_return(tmp_path: Path) -> None:
    def node(*children: str) -> dict[str, Any]:
        return {
            "KeyPath": "ROOT\\K",
            "KeyName": "K",
            "LastWriteTimestamp": "2026-01-15T09:01:00.0000000Z",
            "Values": [{"ValueName": "a", "ValueType": "RegSz", "ValueData": "1"}],
            "SubKeys": [
                {"KeyPath": f"ROOT\\K\\{name}", "KeyName": name, "LastWriteTimestamp": "2026-01-16T09:01:00.0000000Z", "SubKeys": [], "Values": []}
                for name in children
            ],
        }

    context, _ = _recovered_case(tmp_path, {"K": T0}, {"kn": {"K": node("53", "54")}, "norecover": {"kn": {"K": node("53")}}})
    body = _ask(context, path="SOFTWARE", mode="key", query="K", recursive=True)
    assert [(row["key_path"], row["is_deleted"]) for row in body["items"]] == [("ROOT\\K", False), ("ROOT\\K\\53", False), ("ROOT\\K\\54", True)]


def test_rdr_006_written_keys_are_never_deleted(tmp_path: Path) -> None:
    context, _ = _recovered_case(tmp_path, {"Live": T0}, {})
    body = _ask(context, mode="written_keys", **{"from": _at(T0)})
    assert [row["is_deleted"] for row in body["items"]] == [False]


def test_rdr_007_a_search_rows_path_starts_with_the_roots_own_name(tmp_path: Path) -> None:
    node = {
        "KeyPath": "SyntheticRoot\\Child\\Leaf",
        "KeyName": "Leaf",
        "LastWriteTimestamp": "2023-11-14T22:13:20.0000000Z",
        "SubKeys": [],
        "Values": [],
    }
    scenario = {"--sk": ["Key: Child\\Leaf"], "kn": {"Child\\Leaf": node}}
    context, _ = _recovered_case(tmp_path, {"Child\\Leaf": T0}, scenario, root="SyntheticRoot")
    found = _ask(context, path="SOFTWARE", mode="search_key", query="Leaf")["items"][0]
    looked_up = _ask(context, path="SOFTWARE", mode="key", query="Child\\Leaf")["items"][0]
    assert found["key_path"] == looked_up["key_path"] == "SyntheticRoot\\Child\\Leaf"
    assert found["last_written"] == looked_up["last_written"]


def test_rdr_007_the_roots_name_is_read_after_the_logs_are_applied(tmp_path: Path) -> None:
    updated = _tree({"Child": T0})
    primary = bytearray(build_hive(_tree({"Child": T0}), dirty=True))
    primary[36:40] = (0xFFFFFFFF).to_bytes(4, "little")  # the primary file's root cell is not where a reader can find it
    checksum = 0
    for index in range(127):
        checksum ^= int.from_bytes(primary[index * 4 : index * 4 + 4], "little")
    primary[508:512] = checksum.to_bytes(4, "little")
    hives = {"SOFTWARE": bytes(primary), "SOFTWARE.LOG1": build_transaction_log(build_hive(updated), sequence=2)}
    context, _, _ = _times_case(tmp_path, hives, {"SOFTWARE": {"--sk": ["Key: Child"]}})
    body = _ask(context, mode="search_key", query="Child")
    assert _summary(body) == [("ROOT\\Child", None, None, False)]
    assert body["warnings"] == []


def test_rdr_008_a_hive_yarp_cannot_read_gives_its_lines_whole_or_none_with_a_range(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened = _watch_yarp(monkeypatch)
    hives = {"BROKEN": b"regf" + b"\xff" * 4092, "QUIET": build_hive(_tree({"K": T0}))}
    lines = {"--sk": ["Key: K", f"Key: Gone{MARK}"]}
    context, _, _ = _times_case(tmp_path, hives, {"BROKEN": lines, "QUIET": {"--sk": []}})
    plain = _ask(context, mode="search_key", query="K")
    assert [(row["hive_path"], row.get("raw"), row["key_path"], row["is_deleted"]) for row in plain["items"]] == [
        ("BROKEN", "Key: K", None, False),
        ("BROKEN", f"Key: Gone{MARK}", None, False),
    ]
    assert plain["warnings"] == ["W_ADHOC_ROW_UNPARSED", "W_REGISTRY_KEY_TIMES_UNREADABLE"]
    assert plain["key_times_unread_hives"] == ["BROKEN"]
    assert "time_tool" not in plain
    ranged = _ask(context, mode="search_key", query="K", **{"from": _at(T0)})
    assert ranged["items"] == []
    assert (ranged["warnings"], ranged["key_times_unread_hives"]) == (["W_REGISTRY_KEY_TIMES_UNREADABLE"], ["BROKEN"])
    assert "QUIET" not in opened  # no match, no yarp


def test_rdr_009_each_hive_is_asked_twice_and_the_log_names_the_count_of_returned_rows(tmp_path: Path) -> None:
    context, case_dir, fake = _times_case(
        tmp_path,
        {"SOFTWARE": build_hive(_tree({"Live": T0}))},
        {"SOFTWARE": {"--sk": ["Key: Live", f"Key: Gone{MARK}"], "norecover": {"--sk": ["Key: Live"]}}},
    )
    _ask(context, mode="search_key", query="x")
    first, second = fake.asked()
    assert ("--recover" in first, second[second.index("--recover") + 1]) == (False, "false")
    entries = [entry for entry in access_entries(case_dir) if entry["event_type"] == "adhoc_query"]
    assert len(entries) == 1
    assert entries[0]["result_count"] == 2


def test_rdr_010_the_description_and_the_schema_name_is_deleted() -> None:
    spec = next(spec for spec in TOOLS if spec.name == "query_registry_adhoc")
    assert "`is_deleted` は、RECmd がハイブの未割り当て領域から復元した削除済みのキー・値の行で `true`。" in spec.description
    assert "is_deleted" in spec.result_model.model_json_schema()["$defs"]["RegistryRow"]["properties"]


def test_rdr_012_a_value_recovered_under_a_living_key_keeps_its_words_and_that_keys_time(tmp_path: Path) -> None:
    line = f"Key: Live, Value: v, Data: x{MARK}"
    context, _ = _recovered_case(tmp_path, {"Live": T0}, {"--sd": [line], "norecover": {"--sd": []}})
    for bounds in ({}, {"from": _at(T0), "to": _at(T0)}):
        body = _ask(context, mode="search_data", query="x", **bounds)
        assert _summary(body) == [("ROOT\\Live", "v", f"x{MARK}", True)]
        assert body["items"][0]["last_written"] == _at(T0)


def test_rdr_013_a_value_recovered_under_a_living_key_is_selected_by_its_keys_time(tmp_path: Path) -> None:
    context, _ = _recovered_case(
        tmp_path, {"Live": T0}, {"--sv": ["Key: Live, Value: old"], "--sd": ["Key: Live, Value: old, Data: x"], "norecover": {"--sv": [], "--sd": []}}
    )
    for mode, expected in (("search_value", ("ROOT\\Live", "old", None, True)), ("search_data", ("ROOT\\Live", "old", "x", True))):
        for bounds in ({}, {"from": _at(T0)}):
            assert _summary(_ask(context, mode=mode, query="x", **bounds)) == [expected]
        assert _ask(context, mode=mode, query="x", **{"from": _at(T0 + 1)})["items"] == []


def test_rdr_014_a_recovered_value_line_naming_the_root_cannot_be_placed(tmp_path: Path) -> None:
    line = f"Key: ROOT, Value: OldValue, Data: old marker{MARK}{MARK}"
    context, _ = _recovered_case(tmp_path, {"Live": T0}, {"--sd": [line], "norecover": {"--sd": []}})
    body = _ask(context, mode="search_data", query="x")
    assert [(row.get("raw"), row["key_path"], row["is_deleted"]) for row in body["items"]] == [(line, None, True)]
    assert body["warnings"] == ["W_ADHOC_ROW_UNPARSED"]
    assert _ask(context, mode="search_data", query="x", **{"from": _at(T0)})["items"] == []


def test_rwt_012_without_a_range_an_ambiguous_root_line_is_raw_and_a_plain_one_is_the_root(tmp_path: Path) -> None:
    ambiguous = _tree({}, root_time=T0)
    ambiguous.add("ROOT", last_written=T0 + 100)
    plain = _tree({"Child": T0}, root_time=T0 + 50)
    lines = {"--sk": ["Key: ROOT"]}
    context, _, _ = _times_case(tmp_path, {"AMBIGUOUS": build_hive(ambiguous), "PLAIN": build_hive(plain)}, {"AMBIGUOUS": lines, "PLAIN": lines})
    body = _ask(context, mode="search_key", query="ROOT")
    assert [(row["hive_path"], row["key_path"], row.get("raw"), row["last_written"]) for row in body["items"]] == [
        ("AMBIGUOUS", None, "Key: ROOT", None),
        ("PLAIN", "ROOT", None, _at(T0 + 50)),
    ]
    assert body["warnings"] == ["W_ADHOC_ROW_UNPARSED"]


# --- LWCHANGE 1 --------------------------------------------------------------------------------------------------------


def test_rdr_015_the_roots_other_subkeys_are_not_read_for_a_line_that_does_not_name_the_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any) -> bool:  # noqa: ANN401 -- stands in for a root whose subkeys cannot be listed
        raise adhoc_registry.UnreadableHiveError

    monkeypatch.setattr(KeyTable, "has_root_subkey", broken)
    context, _ = _recovered_case(tmp_path, {"AAlive": T0}, {"--sd": ["Key: AAlive, Value: End, Data: good marker"]})
    for bounds in ({}, {"from": _at(T0)}):
        body = _ask(context, mode="search_data", query="marker", **bounds)
        assert _summary(body) == [("ROOT\\AAlive", "End", "good marker", False)]
        assert (body["items"][0]["last_written"], body["warnings"]) == (_at(T0), [])


def test_rdr_016_only_recmds_line_ends_separate_lines(tmp_path: Path) -> None:
    assert _hits("Key: a\r\n\tKey: b\x85c\n") == ["Key: a", "Key: b\x85c"]
    context, _ = _recovered_case(tmp_path, {"LivePar": T0}, {"--sk": ["Key: LivePar\x85nt"]})
    body = _ask(context, mode="search_key", query="nt$", regex=True)
    assert [(row["key_path"], row["last_written"]) for row in body["items"]] == [("ROOT\\LivePar\x85nt", None)]


def test_rdr_017_a_line_yarp_cannot_place_costs_no_other_line_its_path_or_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any) -> bool:  # noqa: ANN401 -- stands in for a root whose subkeys cannot be listed
        raise adhoc_registry.UnreadableHiveError

    monkeypatch.setattr(KeyTable, "has_root_subkey", broken)
    lines = ["Key: ROOT, Value: v, Data: marker", "Key: AAlive, Value: v, Data: marker"]
    context, _ = _recovered_case(tmp_path, {"AAlive": T0}, {"--sd": lines})
    plain = _ask(context, mode="search_data", query="marker")
    assert [(row.get("raw"), row["key_path"], row["last_written"]) for row in plain["items"]] == [
        (lines[0], None, None),
        (None, "ROOT\\AAlive", _at(T0)),
    ]
    assert plain["warnings"] == ["W_ADHOC_ROW_UNPARSED"]
    assert "key_times_unread_hives" not in plain
    ranged = _ask(context, mode="search_data", query="marker", **{"from": _at(T0)})
    assert [row["key_path"] for row in ranged["items"]] == ["ROOT\\AAlive"]


def test_rdr_018_many_hits_are_placed_from_one_walk_of_the_hive_not_one_lookup_each(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time  # noqa: PLC0415

    count = 20_000
    keys = {f"Group{index % 20}\\K{index}": T0 + index for index in range(count)}
    lines = [f"Key: Group{index % 20}\\K{index}, Value: (default)" for index in range(count)]
    context, _ = _recovered_case(tmp_path, keys, {"--sv": lines})

    def lookup(*_args: Any) -> Any:  # noqa: ANN401 -- stands in for the per-line lookup the table replaced
        message = "a line was looked up in the hive"
        raise AssertionError(message)

    monkeypatch.setattr(Registry.RegistryHive, "find_key", lookup)
    context.mcp_config.mcp.adhoc.registry.max_rows = 100_000
    # What is measured is the walk, not the response-size bound (ADR-0238), so every row fits.
    context.mcp_config.mcp.query.max_response_chars = 100_000_000
    for bounds in ({}, {"from": _at(T0), "to": _at(T0 + count)}):
        started = time.monotonic()
        body = _ask(context, mode="search_value", query="x", limit=100_000, **bounds)
        assert len(body["items"]) == count
        assert body["items"][5]["last_written"] == _at(T0 + 5)
        assert time.monotonic() - started < 30


def test_rdr_019_a_key_whose_subkeys_cannot_be_listed_leaves_its_neighbours_placed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = Registry.RegistryKey.subkeys

    def subkeys(self: Any) -> Any:  # noqa: ANN401 -- yarp's key
        if self.name() == "Bad":
            message = "Key node does not have a valid name"
            raise Registry.WalkException(message)
        yield from real(self)

    monkeypatch.setattr(Registry.RegistryKey, "subkeys", subkeys)
    lines = ["Key: Live, Value: v", "Key: Bad\\Child, Value: v", "Key: Bad, Value: v"]
    context, _ = _recovered_case(tmp_path, {"Live": T0, "Bad\\Child": T0 + 1}, {"--sv": lines})
    body = _ask(context, mode="search_value", query="v")
    assert [(row.get("raw"), row["key_path"], row["last_written"]) for row in body["items"]] == [
        (None, "ROOT\\Live", _at(T0)),
        (lines[1], None, None),
        (None, "ROOT\\Bad", _at(T0 - 1000)),
    ]


def test_rdr_020_names_are_compared_as_windows_compares_them(tmp_path: Path) -> None:
    emoji = "\U0001f600" * 16  # 64 bytes in UTF-16: a legal name that is longer than twice its character count
    keys = {"ß": T0 + 100, "SS": T0, "Mixed": T0 + 5, emoji: T0 + 7}
    context, _ = _recovered_case(tmp_path, keys, {"--sk": ["Key: SS", "Key: ß", "Key: MIXED", f"Key: {emoji}"]})
    body = _ask(context, mode="search_key", query="x")
    assert [(row["key_path"], row["last_written"]) for row in body["items"]] == [
        ("ROOT\\SS", _at(T0)),
        ("ROOT\\ß", _at(T0 + 100)),
        ("ROOT\\MIXED", _at(T0 + 5)),  # the registry ignores case, so the line finds the key
        (f"ROOT\\{emoji}", _at(T0 + 7)),
    ]
    ranged = _ask(context, mode="search_key", query="x", **{"from": _at(T0 + 100)})
    assert [row["key_path"] for row in ranged["items"]] == ["ROOT\\ß"]


def test_rdr_021_a_search_with_one_hit_lists_only_the_directories_on_the_way_to_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    keys = {f"Group{index}\\Inner{index}": T0 for index in range(50)}
    context, _ = _recovered_case(tmp_path, keys, {"--sk": ["Key: Group7\\Inner7"]})
    listed: list[str] = []
    real = Registry.RegistryKey.subkeys

    def subkeys(self: Any) -> Any:  # noqa: ANN401 -- yarp's key
        listed.append(self.name())
        return real(self)

    monkeypatch.setattr(Registry.RegistryKey, "subkeys", subkeys)
    body = _ask(context, mode="search_key", query="Inner7")
    assert [row["last_written"] for row in body["items"]] == [_at(T0)]
    assert listed == ["ROOT", "Group7"]


# --- the root's name, missing keys and unreadable hives (ADR-0237, 14.81) ----------------------------------------------

#: What the hives of a directory hold for the RECmd stand-in: SOFTWARE has the key, SYSTEM and NTUSER.DAT do not.
_ONLY_SOFTWARE = {"SOFTWARE": {"kn": {KEY_QUERY: RUN_KEY}}, "SYSTEM": {}, "NTUSER.DAT": {}}


def test_rkr_002_a_key_in_only_some_hives_is_no_missing_key(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, _ONLY_SOFTWARE)
    body = _ask(context, mode="key", query=KEY_QUERY)
    assert [row["hive_path"] for row in body["items"]] == ["SOFTWARE"]
    assert body["warnings"] == []


def test_rkr_002_a_key_no_hive_has_is_missing(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, _ONLY_SOFTWARE)
    body = _ask(context, mode="key", query="CsiTool-CreateHive-{00000000-0000-0000-0000-000000000000}\\" + KEY_QUERY)
    assert (body["items"], body["warnings"]) == ([], ["W_REGISTRY_KEY_NOT_FOUND"])


def test_rkr_003_a_key_whose_rows_the_range_removes_is_no_missing_key(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"kn": {KEY_QUERY: RUN_KEY}}})
    body = _ask(context, path="SOFTWARE", mode="key", query=KEY_QUERY, **{"from": "2030-01-01T00:00:00Z"})
    assert (body["items"], body["warnings"]) == ([], [])


def test_rkr_003_a_key_only_recmd_recovered_is_no_missing_key(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"kn": {KEY_QUERY: RUN_KEY}, "norecover": {"kn": {}}}})
    body = _ask(context, path="SOFTWARE", mode="key", query=KEY_QUERY)
    assert body["items"]
    assert all(row["is_deleted"] for row in body["items"])
    assert body["warnings"] == []


def test_rkr_004_a_dirty_or_unreadable_hive_alone_is_no_missing_key(tmp_path: Path) -> None:
    dirty = bytearray(HIVE_BYTES)
    dirty[4:8] = (2).to_bytes(4, "little")
    context, _, _ = _registry_case(tmp_path, hives={"SOFTWARE": bytes(dirty), "SYSTEM": HIVE_BYTES})
    fake = install_fake_recmd(tmp_path, {"SYSTEM": {"unreadable": True}})
    body = _ask(with_tools(context, fake), mode="key", query=KEY_QUERY)
    assert body["items"] == []
    assert sorted(body["warnings"]) == ["W_REGISTRY_DIRTY_HIVE_NO_LOGS", "W_REGISTRY_HIVE_UNREADABLE"]
    assert body["unread_hives"] == ["SYSTEM"]


def test_rkr_004_with_a_hive_that_lacks_the_key_the_key_is_missing(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"unreadable": True}, "SYSTEM": {}, "NTUSER.DAT": {}})
    body = _ask(context, mode="key", query=KEY_QUERY)
    assert sorted(body["warnings"]) == ["W_REGISTRY_HIVE_UNREADABLE", "W_REGISTRY_KEY_NOT_FOUND"]
    assert body["unread_hives"] == ["SOFTWARE"]


@pytest.mark.parametrize("mode", ["search_key", "search_value", "search_data"])
def test_rkr_005_a_search_without_hits_is_no_missing_key(tmp_path: Path, mode: str) -> None:
    context, _, _ = _setup(tmp_path, {})
    body = _ask(context, mode=mode, query="Nothing")
    assert (body["items"], body["warnings"]) == ([], [])


@pytest.mark.parametrize(("mode", "flag", "line"), [("search_key", "--sk", "Key: Run"), ("search_value", "--sv", "Key: Run, Value: Updater")])
def test_rkr_008_a_search_names_the_hive_recmd_could_not_read_and_returns_the_others(tmp_path: Path, mode: str, flag: str, line: str) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"unreadable": True}, "SYSTEM": {flag: [line]}})
    body = _ask(context, mode=mode, query="Run")
    assert [row["hive_path"] for row in body["items"]] == ["SYSTEM"]
    assert body["warnings"] == ["W_REGISTRY_HIVE_UNREADABLE"]
    assert body["unread_hives"] == ["SOFTWARE"]


def test_rkr_008_written_keys_does_not_start_recmd_and_keeps_yarps_warning(tmp_path: Path) -> None:
    context, _, fake = _times_case(
        tmp_path, {"SOFTWARE": HIVE_BYTES[:4096], "SYSTEM": build_hive(_tree({"a": T0}))}, {"SOFTWARE": {"unreadable": True}}
    )
    body = _ask(context, mode="written_keys", **{"from": _at(T0 - 10), "to": _at(T0 + 10)})
    assert fake.asked() == []
    assert "W_REGISTRY_HIVE_UNREADABLE" not in body["warnings"]
    assert "unread_hives" not in body
    assert body["warnings"] == ["W_REGISTRY_KEY_TIMES_UNREADABLE"]
    assert body["key_times_unread_hives"] == ["SOFTWARE"]


def test_rkr_009_a_key_lookup_recmd_says_nothing_about_is_a_failure(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"silent": True}})
    assert _refused(context, path="SOFTWARE", mode="key", query=KEY_QUERY)["error_code"] == "E_INTERNAL"


def _installed_recmd_tools() -> Path | None:
    """The repository's ``config/tools.yaml`` when it names a RECmd that exists, as ``setup-tools`` installs it."""
    import yaml  # noqa: PLC0415

    config = Path(__file__).resolve().parents[1] / "config" / "tools.yaml"
    if not config.is_file():
        return None
    tools = (yaml.safe_load(config.read_text(encoding="utf-8")) or {}).get("tools", {})
    recmd = tools.get("recmd")
    if not recmd or not (config.parents[1] / recmd).exists():
        return None
    return config


@pytest.mark.skipif(_installed_recmd_tools() is None, reason="needs RECmd installed by setup-tools (config/tools.yaml)")
def test_rkr_001_and_004_a_real_recmd_reads_the_paths_and_tells_a_missing_key_from_an_unreadable_hive(tmp_path: Path) -> None:
    """RKR-001, RKR-004: the server passes ``query`` unchanged, so the forms are RECmd's own rule (RECmd 2026.11.0)."""
    from dataclasses import replace  # noqa: PLC0415

    root_name = "CsiTool-CreateHive-{00000000-0000-0000-0000-000000000000}"
    root = Key(root_name)
    root.add("Software").add("Vendor").values["V"] = (1, "x".encode("utf-16-le") + b"\x00\x00")
    context, _, _ = _registry_case(tmp_path, hives={"SOFTWARE": build_hive(root), "SYSTEM": HIVE_BYTES[:4096]})
    tools = _installed_recmd_tools()
    assert tools is not None
    context = replace(context, tools_config_path=tools)

    for query in (f"{root_name}\\Software\\Vendor", "Software\\Vendor", f"{root_name.lower()}\\SOFTWARE\\vendor", "\\\\Software\\Vendor\\/"):
        body = _ask(context, path="SOFTWARE", mode="key", query=query)
        assert [(row["key_path"], row["value_name"]) for row in body["items"]] == [(f"{root_name}\\Software\\Vendor", "V")], query
        assert body["warnings"] == [], query
    assert _ask(context, path="SOFTWARE", mode="key", query="ROOT")["items"][0]["key_path"] == root_name
    missing = _ask(context, path="SOFTWARE", mode="key", query="ROOT\\Software\\Vendor")
    assert (missing["items"], missing["warnings"]) == ([], ["W_REGISTRY_KEY_NOT_FOUND"])
    unread = _ask(context, path="SYSTEM", mode="key", query="Software\\Vendor")
    assert (unread["items"], unread["warnings"], unread["unread_hives"]) == ([], ["W_REGISTRY_HIVE_UNREADABLE"], ["SYSTEM"])


@pytest.mark.skipif(_installed_recmd_tools() is None, reason="needs RECmd installed by setup-tools (config/tools.yaml)")
def test_rvn_001_a_real_recmd_reads_and_finds_non_ascii_value_names(tmp_path: Path) -> None:
    """RVN-001: names stored as UTF-16 come back as they are from a search by name, a search by data and a key lookup."""
    from dataclasses import replace  # noqa: PLC0415

    names = ["値の名前", "中文名称", "Полиморфизм", "Abc値"]
    root = Key("ROOT")
    values = root.add("Software").add("Vendor").values
    for name in names:
        values[name] = (1, "データ".encode("utf-16-le") + b"\x00\x00")
    context, _, _ = _registry_case(tmp_path, hives={"SOFTWARE": build_hive(root)})
    tools = _installed_recmd_tools()
    assert tools is not None
    context = replace(context, tools_config_path=tools)

    for arguments in (
        {"mode": "search_value", "query": ".", "regex": True},
        {"mode": "search_data", "query": "データ"},
        {"mode": "key", "query": "Software\\Vendor"},
    ):
        body = _ask(context, path="SOFTWARE", **arguments)
        assert sorted(row["value_name"] for row in body["items"]) == sorted(names), arguments
        assert body["warnings"] == [], arguments
    for name in names:
        body = _ask(context, path="SOFTWARE", mode="search_value", query=name)
        assert [row["value_name"] for row in body["items"]] == [name]
        assert body["warnings"] == [], name


@pytest.mark.parametrize(
    ("scenario", "arguments"),
    [
        ({"kn": {KEY_QUERY: RUN_KEY}}, {"mode": "key", "query": KEY_QUERY}),
        ({"--sk": ["Key: Run"]}, {"mode": "search_key", "query": "Run"}),
    ],
)
def test_rkr_008_a_hive_the_second_run_cannot_read_is_unread_not_all_deleted(
    tmp_path: Path, scenario: dict[str, Any], arguments: dict[str, Any]
) -> None:
    """Review: the run without recovery alone tells recovered rows apart, so a hive it cannot read is not answered."""
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {**scenario, "norecover": {"unreadable": True}}})
    body = _ask(context, path="SOFTWARE", **arguments)
    assert (body["items"], body["warnings"], body["unread_hives"]) == ([], ["W_REGISTRY_HIVE_UNREADABLE"], ["SOFTWARE"])


@pytest.mark.skipif(_installed_recmd_tools() is None, reason="needs RECmd installed by setup-tools (config/tools.yaml)")
def test_rkr_008_recmds_diagnostic_is_its_own_count_line_not_the_same_words_elsewhere(tmp_path: Path) -> None:
    """Review: the words in a key's name, in a hit and in the echoed query do not make a readable hive unreadable."""
    from dataclasses import replace  # noqa: PLC0415

    words = "1 hive(s) could not be processed"
    root = Key("ROOT")
    root.add(words).values["V"] = (1, "x".encode("utf-16-le") + b"\x00\x00")
    context, _, _ = _registry_case(tmp_path, hives={"SOFTWARE": build_hive(root)})
    tools = _installed_recmd_tools()
    assert tools is not None
    context = replace(context, tools_config_path=tools)

    looked_up = _ask(context, path="SOFTWARE", mode="key", query=words)
    assert [row["key_path"] for row in looked_up["items"]] == [f"ROOT\\{words}"]
    assert looked_up["warnings"] == []
    searched = _ask(context, path="SOFTWARE", mode="search_key", query="could not be processed")
    assert [row["key_path"] for row in searched["items"]] == [f"ROOT\\{words}"]
    assert searched["warnings"] == []
    for query in (f"Missing {words}", f"Missing\n{words}"):
        missing = _ask(context, path="SOFTWARE", mode="key", query=query)
        assert (missing["items"], missing["warnings"]) == ([], ["W_REGISTRY_KEY_NOT_FOUND"]), query


@pytest.mark.skipif(_installed_recmd_tools() is None, reason="needs RECmd installed by setup-tools (config/tools.yaml)")
def test_rkr_008_the_echoed_query_is_neither_a_hit_nor_recmds_account_of_the_hive(tmp_path: Path) -> None:
    """Review: a query with line breaks puts RECmd's own words into its echo; removed whole, they decide nothing."""
    from dataclasses import replace  # noqa: PLC0415

    context, _, _ = _registry_case(tmp_path, hives={"SOFTWARE": HIVE_BYTES, "SYSTEM": HIVE_BYTES[:4096]})
    tools = _installed_recmd_tools()
    assert tools is not None
    context = replace(context, tools_config_path=tools)

    readable = _ask(
        context, path="SOFTWARE", mode="search_key", query="Missing\nProcessing hive example\n1 hive(s) could not be processed\nmore text"
    )
    assert (readable["items"], readable["warnings"]) == ([], [])
    unreadable = _ask(context, path="SYSTEM", mode="search_key", query="Missing\nKey: example\nmore text")
    assert (unreadable["items"], unreadable["warnings"], unreadable["unread_hives"]) == ([], ["W_REGISTRY_HIVE_UNREADABLE"], ["SYSTEM"])


@pytest.mark.skipif(_installed_recmd_tools() is None, reason="needs RECmd installed by setup-tools (config/tools.yaml)")
def test_rkr_010_a_hive_file_name_holding_recmds_words_reaches_recmd_under_a_name_the_server_chose(tmp_path: Path) -> None:
    """Review: RECmd prints the path it processes; a file name with RECmd's lines in it decides nothing."""
    from dataclasses import replace  # noqa: PLC0415

    name = "SOFTWARE\n1 hive(s) could not be processed\nProcessing hive x\nKey: Fake"
    root = Key("ROOT")
    root.add("Run").values["V"] = (1, "x".encode("utf-16-le") + b"\x00\x00")
    context, _, _ = _registry_case(tmp_path, hives={name: build_hive(root)})
    tools = _installed_recmd_tools()
    assert tools is not None
    context = replace(context, tools_config_path=tools)

    missing = _ask(context, mode="search_key", query="Absent")
    assert (missing["items"], missing["warnings"]) == ([], [])
    found = _ask(context, mode="search_key", query="Run")
    assert [(row["hive_path"], row["key_path"]) for row in found["items"]] == [(name, "ROOT\\Run")]
    looked_up = _ask(context, mode="key", query="Run")
    assert [(row["hive_path"], row["value_name"]) for row in looked_up["items"]] == [(name, "V")]
    assert looked_up["warnings"] == []


def test_recmd_reads_the_logs_that_were_verified_not_one_added_after(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review: the logs RECmd is handed are those the request checked, as yarp's are."""
    context, _, root = _registry_case(tmp_path)
    (root / "SOFTWARE.LOG2").unlink(missing_ok=True)
    fake = install_fake_recmd(tmp_path, {"SOFTWARE": {"--sk": ["Key: Run"]}})
    verify = adhoc_registry.verify_files
    handed: list[list[str]] = []

    def verify_then_add(target: Any, files: Any) -> Any:  # noqa: ANN401 -- the target and files as the handler passes them
        measured = verify(target, files)
        (root / "SOFTWARE.LOG2").write_bytes(b"not verified")
        return measured

    named = adhoc_registry.named_input

    @contextlib.contextmanager
    def recording(hive: Path, logs: dict[str, Path]) -> Iterator[Path]:
        with named(hive, logs) as path:
            handed.append(sorted(entry.name for entry in path.parent.iterdir()))
            yield path

    monkeypatch.setattr(adhoc_registry, "verify_files", verify_then_add)
    monkeypatch.setattr(adhoc_registry, "named_input", recording)
    _ask(with_tools(context, fake), path="SOFTWARE", mode="search_key", query="Run")
    assert handed
    assert all("hive.LOG2" not in names for names in handed)


# --- the size of a response (ADR-0238) -----------------------------------------------------------------------------


def _size(body: dict[str, Any]) -> int:
    """The length of the text the server returns for ``body``."""
    return len(json.dumps(body, ensure_ascii=False))


def _many_values_key(count: int) -> dict[str, Any]:
    values = [{"ValueName": f"V{index:03d}", "ValueType": "RegSz", "ValueData": "d" * 200, "DataRaw": "", "Slack": ""} for index in range(count)]
    return {**RUN_KEY, "SubKeys": [], "Values": values}


def _wide_keys(count: int) -> dict[str, int]:
    return {f"K{index:03d}{'x' * 100}": T0 + index for index in range(count)}


def _size_case(tmp_path: Path, mode: str) -> tuple[Any, dict[str, Any]]:
    """A hive and RECmd's answer that give 30 rows of a few hundred characters in ``mode``, and the arguments that ask for them."""
    keys = _wide_keys(30)
    if mode == "written_keys":
        context, _ = _recovered_case(tmp_path, keys, {})
        return context, {"mode": mode, "from": _at(T0), "to": _at(T0 + 100)}
    if mode == "key":
        context, _ = _recovered_case(tmp_path, keys, {"kn": {KEY_QUERY: _many_values_key(30)}})
        return context, {"mode": mode, "query": KEY_QUERY}
    lines = [f"Key: {key}, Value: v, Data: {'d' * 200}" for key in keys]
    context, _ = _recovered_case(tmp_path, keys, {"--sd": lines})
    return context, {"mode": mode, "query": "d"}


@pytest.mark.parametrize("mode", ["written_keys", "key", "search_data"])
def test_rrs_001_and_002_rows_end_before_the_response_exceeds_the_bound(tmp_path: Path, mode: str) -> None:
    context, arguments = _size_case(tmp_path, mode)
    whole = _ask(context, **arguments)
    assert (len(whole["items"]), whole["truncated"]) == (30, False)
    assert "W_QUERY_PAGE_SIZE_LIMITED" not in whole["warnings"]

    bound = _size(whole) // 2
    context.mcp_config.mcp.query.max_response_chars = bound
    cut = _ask(context, **arguments)
    assert _size(cut) <= bound
    assert 0 < len(cut["items"]) < 30
    assert cut["items"] == whole["items"][: len(cut["items"])]
    assert cut["truncated"] is True
    assert "W_QUERY_PAGE_SIZE_LIMITED" in cut["warnings"]
    # One more row would not have fitted in the bound less the room of the access-log warning.
    assert _size({**cut, "items": whole["items"][: len(cut["items"]) + 1]}) > bound - len(', "W_ACCESS_LOG_WRITE_FAILED"')


def test_rrs_003_a_row_alone_over_the_bound_is_returned_alone(tmp_path: Path) -> None:
    context, arguments = _size_case(tmp_path, "written_keys")
    context.mcp_config.mcp.query.max_response_chars = 1
    body = _ask(context, **arguments)
    assert (len(body["items"]), body["truncated"]) == (1, True)
    assert "W_QUERY_PAGE_SIZE_LIMITED" in body["warnings"]


def test_rrs_004_the_row_warnings_are_those_of_the_rows_returned(tmp_path: Path) -> None:
    keys = _wide_keys(20)
    # The last line cannot be split (two ", Value: "), so it alone is a raw row; its value is cut.
    lines = [*(f"Key: {key}, Value: v, Data: {'d' * 200}" for key in keys), f"Key: a, Value: b, Value: c, Data: {'d' * 300}"]
    context, _ = _recovered_case(tmp_path, keys, {"--sd": lines})
    whole = _ask(context, mode="search_data", query="d")
    assert {"W_ADHOC_ROW_UNPARSED", "W_ADHOC_VALUE_TRUNCATED"} <= set(whole["warnings"])
    context.mcp_config.mcp.query.max_response_chars = _size(whole) - 200
    cut = _ask(context, mode="search_data", query="d")
    assert len(cut["items"]) == 20
    assert cut["warnings"] == ["W_QUERY_PAGE_SIZE_LIMITED"]


def test_rrs_005_written_keys_rereads_from_the_last_instant_and_cannot_pass_one_that_does_not_fit(tmp_path: Path) -> None:
    keys = {**{f"Same{index}{'x' * 100}": T0 for index in range(5)}, "Later": T0 + 10}
    context, _ = _recovered_case(tmp_path, keys, {})
    window = {"from": _at(T0), "to": _at(T0 + 100)}
    whole = _ask(context, mode="written_keys", **window)
    two = _size({**whole, "items": whole["items"][:2], "truncated": True, "warnings": [*whole["warnings"], "W_QUERY_PAGE_SIZE_LIMITED"]})
    context.mcp_config.mcp.query.max_response_chars = two + len(', "W_ACCESS_LOG_WRITE_FAILED"')
    first = _ask(context, mode="written_keys", **window)
    assert first["items"] == whole["items"][:2]
    again = _ask(context, mode="written_keys", **{**window, "from": first["items"][-1]["last_written"]})
    assert again["items"] == first["items"]
    past = _ask(context, mode="written_keys", **{**window, "from": _at(T0, 1)})
    assert [row["key_path"] for row in past["items"]] == ["ROOT\\Later"]


def test_rrs_006_rows_with_the_access_log_warning_stay_within_the_bound(tmp_path: Path) -> None:
    """The warning is added after the rows are fitted, so its room is kept (ADR-0238)."""
    context, case_dir, _ = _times_case(tmp_path, {"SOFTWARE": build_hive(_tree(_wide_keys(30)))})
    access_log_path(case_dir).mkdir()  # every append fails
    arguments = {"mode": "written_keys", "from": _at(T0), "to": _at(T0 + 100)}
    size = _size(_ask(context, **arguments))
    for bound in range(size // 2 - 60, size // 2 + 60):
        context.mcp_config.mcp.query.max_response_chars = bound
        body = _ask(context, **arguments)
        assert "W_ACCESS_LOG_WRITE_FAILED" in body["warnings"]
        assert _size(body) <= bound, bound


# --- RECmd's lines read by their place (ADR-0240, 14.83) ----------------------------------------------------------------------

_FAILED = "1 hive(s) could not be processed"
_AMBIGUOUS = "W_RECMD_HITS_AMBIGUOUS"


def _one(tmp_path: Path, scenario: dict[str, Any], **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    """``SOFTWARE`` alone asked with the stand-in printing ``scenario`` for it."""
    context, _, _ = _setup(tmp_path, {"SOFTWARE": scenario})
    return _ask(context, path="SOFTWARE", **arguments)


def test_rop_001_a_key_line_before_the_count_line_is_no_hit(tmp_path: Path) -> None:
    forged = "Key: Fake\\Path, Value: v, Data: d"
    nothing = _one(tmp_path / "a", {"before": [forged], "--sd": []}, mode="search_data", query="d")
    assert (nothing["items"], nothing["warnings"]) == ([], [])
    assert "unread_hives" not in nothing
    hits = _one(tmp_path / "b", {"before": [forged], "--sd": ["Key: Run, Value: v, Data: d"]}, mode="search_data", query="d")
    assert [(row["key_path"], row["value_name"], row["value_data"]) for row in hits["items"]] == [("ROOT\\Run", "v", "d")]
    assert hits["warnings"] == []


def test_rop_002_the_failure_line_counts_only_at_the_end_and_only_without_a_file_or_a_count(tmp_path: Path) -> None:
    after_file = _one(tmp_path / "a", {"kn": {KEY_QUERY: RUN_KEY}, "after": [_FAILED]}, mode="key", query=KEY_QUERY)
    assert after_file["items"]
    assert "unread_hives" not in after_file
    assert after_file["warnings"] == []
    before_missing = _one(tmp_path / "b", {"before": [_FAILED]}, mode="key", query=KEY_QUERY)
    assert (before_missing["items"], before_missing["warnings"]) == ([], ["W_REGISTRY_KEY_NOT_FOUND"])
    before_nothing = _one(tmp_path / "c", {"before": [_FAILED], "--sk": []}, mode="search_key", query="x")
    assert (before_nothing["items"], before_nothing["warnings"]) == ([], [])
    for index, mode in enumerate(("key", "search_key")):
        unread = _one(tmp_path / f"d{index}", {"unreadable": True}, mode=mode, query=KEY_QUERY)
        assert (unread["items"], unread["warnings"], unread["unread_hives"]) == ([], ["W_REGISTRY_HIVE_UNREADABLE"], ["SOFTWARE"])


def test_rop_003_a_missing_key_is_read_only_from_recmds_last_lines(tmp_path: Path) -> None:
    earlier = _one(tmp_path / "a", {"before": [f"Key {KEY_QUERY} not found"], "unreadable": True}, mode="key", query=KEY_QUERY)
    assert (earlier["warnings"], earlier["unread_hives"]) == (["W_REGISTRY_HIVE_UNREADABLE"], ["SOFTWARE"])
    multi_line = _one(tmp_path / "b", {}, mode="key", query="Software\nMissing")
    assert (multi_line["items"], multi_line["warnings"]) == ([], ["W_REGISTRY_KEY_NOT_FOUND"])


_HITS = ["Key: Run, Value: a, Data: d", "Key: Run, Value: b, Data: d"]


@pytest.mark.parametrize(
    "scenario",
    [
        {"--sd": _HITS, "found_count": 3},
        {"--sd": _HITS, "norecover": {"found_count": 1}},
        {"--sd": _HITS, "found_count": 1, "norecover": {"found_count": 1}},
        {"--sd": [*_HITS[:1], "Key: inside the data", *_HITS[1:]], "found_count": 2},
        {"--sd": _HITS, "after": [_FAILED]},
        {"--sd": _HITS, "norecover": {"after": [_FAILED]}},
    ],
    ids=["first-count", "second-count", "both-counts", "continuation", "first-ends-failed", "second-ends-failed"],
)
def test_rop_004_a_hive_whose_hits_the_output_does_not_settle_is_ambiguous(tmp_path: Path, scenario: dict[str, Any]) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": scenario, "SYSTEM": {"--sd": ["Key: Run, Value: c, Data: d"]}})
    body = _ask(context, mode="search_data", query="d")
    software = [row for row in body["items"] if row["hive_path"] == "SOFTWARE"]
    assert software
    assert all(row["raw"] is not None and row["key_path"] is None and row["is_deleted"] is None for row in software)
    system = [row for row in body["items"] if row["hive_path"] == "SYSTEM"]
    assert [(row["value_name"], row["is_deleted"]) for row in system] == [("c", False)]
    assert body["ambiguous_hives"] == ["SOFTWARE"]
    assert "unread_hives" not in body
    assert set(body["warnings"]) == {_AMBIGUOUS, "W_ADHOC_ROW_UNPARSED"}


def test_rop_004_one_hit_and_a_thousand_hits_are_counted_as_recmd_writes_them(tmp_path: Path) -> None:
    one = _one(tmp_path / "a", {"--sd": _HITS[:1]}, mode="search_data", query="d")
    assert (len(one["items"]), one["warnings"]) == (1, [])
    lines = [f"Key: Run, Value: v{index}, Data: d" for index in range(1000)]
    many = _one(tmp_path / "b", {"--sd": lines}, mode="search_data", query="d", limit=10)
    assert _AMBIGUOUS not in many["warnings"]
    assert all(row.get("raw") is None for row in many["items"])


def test_rop_004_a_count_line_naming_another_path_is_not_recmds(tmp_path: Path) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"--sd": _HITS, "found_path": "/elsewhere/SOFTWARE"}})
    assert _refused(context, path="SOFTWARE", mode="search_data", query="d")["error_code"] == "E_INTERNAL"


@pytest.mark.parametrize("scenario", [{"--sd": _HITS, "no_count": True}, {"--sd": [], "no_count": True}])
def test_rop_005_a_search_output_without_a_count_or_an_ending_is_a_failure(tmp_path: Path, scenario: dict[str, Any]) -> None:
    context, _, _ = _setup(tmp_path, {"SOFTWARE": scenario})
    assert _refused(context, path="SOFTWARE", mode="search_data", query="d")["error_code"] == "E_INTERNAL"


def test_rop_006_lines_after_the_count_that_are_no_hits_are_passed_over(tmp_path: Path) -> None:
    lines = ["Key: Run, Value: a, Data: first", "second line of a", "Key: Run, Value: b, Data: d", "last line of b"]
    body = _one(tmp_path, {"--sd": lines}, mode="search_data", query="d")
    assert [(row["value_name"], row["value_data"]) for row in body["items"]] == [("a", "first"), ("b", "d")]
    assert body["warnings"] == []


def test_rop_010_the_hives_warning_stays_when_a_range_leaves_none_of_its_rows(tmp_path: Path) -> None:
    context, _ = _recovered_case(tmp_path, {"Run": T0}, {"--sd": _HITS, "found_count": 3})
    body = _ask(context, mode="search_data", query="d", **{"from": _at(T0 - 10), "to": _at(T0 + 10)})
    assert (body["items"], body["warnings"], body["ambiguous_hives"]) == ([], [_AMBIGUOUS], ["SOFTWARE"])


def test_rop_010_the_hives_warning_stays_when_the_size_bound_leaves_none_of_its_rows(tmp_path: Path) -> None:
    clean = [f"Key: Run, Value: v{index}, Data: {'d' * 200}" for index in range(20)]
    context, _, _ = _setup(tmp_path, {"SOFTWARE": {"--sd": clean}, "SYSTEM": {"--sd": [f"Key: x, Value: y, Data: {'d' * 300}"], "found_count": 2}})
    whole = _ask(context, mode="search_data", query="d")
    assert (len(whole["items"]), whole["ambiguous_hives"]) == (21, ["SYSTEM"])
    assert "W_ADHOC_ROW_UNPARSED" in whole["warnings"]
    context.mcp_config.mcp.query.max_response_chars = _size({**whole, "items": whole["items"][:20]}) + 50
    cut = _ask(context, mode="search_data", query="d")
    assert all(row.get("raw") is None for row in cut["items"])
    assert (cut["ambiguous_hives"], set(cut["warnings"])) == (["SYSTEM"], {_AMBIGUOUS, "W_QUERY_PAGE_SIZE_LIMITED"})


def _overcount(hive: bytes, name: str, count: int) -> bytes:
    """``hive`` with the key ``name`` claiming ``count`` values: RECmd's parse then warns with the key's name in it."""
    import struct  # noqa: PLC0415

    data = bytearray(hive)
    encoded = name.encode("ascii")
    at = data.index(b"nk", 4096)
    while bytes(data[at + 76 : at + 76 + struct.unpack_from("<H", data, at + 72)[0]]) != encoded:
        at = data.index(b"nk", at + 2)
    struct.pack_into("<I", data, at + 36, count)
    return bytes(data)


def _break_value(hive: bytes, name: str) -> bytes:
    """``hive`` with the value ``name`` claiming 16 KiB of data at a cell that is no big-data block: RECmd fails to write its key's JSON."""
    import struct  # noqa: PLC0415

    data = bytearray(hive)
    encoded = name.encode("ascii")
    at = data.index(b"vk", 4096)
    while bytes(data[at + 20 : at + 20 + struct.unpack_from("<H", data, at + 2)[0]]) != encoded:
        at = data.index(b"vk", at + 2)
    struct.pack_into("<II", data, at + 4, 0x4000, 0x20)
    return bytes(data)


def _real_recmd_case(tmp_path: Path, hive: bytes) -> Any:  # noqa: ANN401 -- an McpContext
    from dataclasses import replace  # noqa: PLC0415

    context, _, _ = _registry_case(tmp_path, hives={"SOFTWARE": hive})
    tools = _installed_recmd_tools()
    assert tools is not None
    return replace(context, tools_config_path=tools)


def _warning_hive(forged: str, *, target: Key | None = None) -> bytes:
    """A readable hive whose parse warning prints a key name holding ``forged`` on a line of its own."""
    name = f"a\n{forged}\nz"
    root = Key("ROOT")
    root.add(name).values["v"] = (3, b"\x01\x02\x03\x04\x05")
    software = root.add("Software")
    software.values["s"] = (1, "needle".encode("utf-16-le") + b"\x00\x00")
    if target is not None:
        software.subkeys.append(target)
    return _overcount(build_hive(root), name, 5)


@pytest.mark.skipif(_installed_recmd_tools() is None, reason="needs RECmd installed by setup-tools (config/tools.yaml)")
def test_rop_007_a_real_recmds_parse_warning_forges_no_hit(tmp_path: Path) -> None:
    context = _real_recmd_case(tmp_path, _warning_hive("Key: FakePath, Value: v, Data: d"))
    nothing = _ask(context, path="SOFTWARE", mode="search_data", query="NoSuchThing")
    assert (nothing["items"], nothing["warnings"]) == ([], [])
    found = _ask(context, path="SOFTWARE", mode="search_data", query="needle")
    assert [(row["key_path"], row["value_name"], row["value_data"]) for row in found["items"]] == [("ROOT\\Software", "s", "needle")]
    assert found["warnings"] == []


@pytest.mark.skipif(_installed_recmd_tools() is None, reason="needs RECmd installed by setup-tools (config/tools.yaml)")
def test_rop_008_a_real_recmds_parse_warning_does_not_make_a_readable_hive_unread(tmp_path: Path) -> None:
    context = _real_recmd_case(tmp_path, _warning_hive(_FAILED))
    body = _ask(context, path="SOFTWARE", mode="search_data", query="NoSuchThing")
    assert (body["items"], body["warnings"]) == ([], [])
    assert "unread_hives" not in body


@pytest.mark.skipif(_installed_recmd_tools() is None, reason="needs RECmd installed by setup-tools (config/tools.yaml)")
def test_rop_009_a_real_recmd_that_fails_on_the_key_is_unread_not_missing(tmp_path: Path) -> None:
    target = Key("Target")
    target.values["bad"] = (3, b"ABCDEFGHIJ")
    context = _real_recmd_case(tmp_path, _break_value(_warning_hive("Key Software\\Target not found", target=target), "bad"))
    body = _ask(context, path="SOFTWARE", mode="key", query="Software\\Target")
    assert (body["items"], body["warnings"], body["unread_hives"]) == ([], ["W_REGISTRY_HIVE_UNREADABLE"], ["SOFTWARE"])


@pytest.mark.skipif(_installed_recmd_tools() is None, reason="needs RECmd installed by setup-tools (config/tools.yaml)")
def test_rop_011_a_real_recmds_last_hit_ending_like_its_failure_line_is_ambiguous(tmp_path: Path) -> None:
    root = Key("ROOT")
    root.add("Software").values["v"] = (1, f"needle\n{_FAILED}".encode("utf-16-le") + b"\x00\x00")
    context = _real_recmd_case(tmp_path, build_hive(root))
    body = _ask(context, path="SOFTWARE", mode="search_data", query="needle")
    assert [(row["raw"], row["is_deleted"]) for row in body["items"]] == [("Key: Software, Value: v, Data: needle", None)]
    assert (body["ambiguous_hives"], set(body["warnings"])) == (["SOFTWARE"], {_AMBIGUOUS, "W_ADHOC_ROW_UNPARSED"})
    assert "unread_hives" not in body


@pytest.mark.parametrize(
    "count", ["1,001", "1.001", "1\u202f001", "1\u00a0001", "1'001", "1\u066c001", "1001", "1,0,01", "\u0661\u066c\u0660\u0660\u0661"]
)
def test_rop_004_the_count_is_read_in_the_grouping_of_any_culture(count: str) -> None:
    hits = "".join(f"\tKey: Run, Value: v{index}, Data: d\n" for index in range(1001))
    output = read_search_output(f"Processing hive H\n\tFound {count} search hits in H\n{hits}\n", "H")
    assert output is not None
    assert (len(output.lines), output.ambiguous) == (1001, False)


def test_rop_002_with_a_file_the_output_is_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review: what RECmd prints after the file (the key's values) cannot fail a lookup the file answers, even when it cannot be decoded."""
    monkeypatch.setenv("PYTHONIOENCODING", "cp932")
    body = _one(tmp_path, {"kn": {KEY_QUERY: RUN_KEY}, "after": ["証拠の値", _FAILED]}, mode="key", query=KEY_QUERY)
    assert body["items"]
    assert body["warnings"] == []


# --- a key name yarp rejects (ADR-0241, 14.84) -------------------------------------------------------------------------------


@pytest.mark.parametrize("place", ["root", "deep"])
def test_ykn_002_a_hive_with_a_key_name_yarp_rejects_has_no_key_times_and_the_others_do(tmp_path: Path, place: str) -> None:
    # The walk to a hit lists the keys on its way: the rejected name sits among them.
    hit = "Run" if place == "root" else "Deep\\Run"
    bad = _tree({hit: T0})
    (bad if place == "root" else next(key for key in bad.subkeys if key.name == "Deep")).add("Bad\\Name")
    context, _, _ = _times_case(
        tmp_path,
        {"SOFTWARE": build_hive(bad), "SYSTEM": build_hive(_tree({hit: T0}))},
        {"SOFTWARE": {"--sk": [f"Key: {hit}"]}, "SYSTEM": {"--sk": [f"Key: {hit}"]}},
    )
    lines = _ask(context, mode="search_key", query="Run")
    assert [(row["hive_path"], row["key_path"], row.get("raw"), row["last_written"]) for row in lines["items"]] == [
        ("SOFTWARE", None, f"Key: {hit}", None),
        ("SYSTEM", f"ROOT\\{hit}", None, _at(T0)),
    ]
    assert lines["key_times_unread_hives"] == ["SOFTWARE"]
    assert "W_REGISTRY_KEY_TIMES_UNREADABLE" in lines["warnings"]
    ranged = _ask(context, mode="search_key", query="Run", **{"from": _at(T0), "to": _at(T0)})
    assert [row["hive_path"] for row in ranged["items"]] == ["SYSTEM"]
    assert ranged["key_times_unread_hives"] == ["SOFTWARE"]
    written = _ask(context, mode="written_keys", **{"from": _at(T0), "to": _at(T0)})
    assert {row["hive_path"] for row in written["items"]} == {"SYSTEM"}
    assert written["key_times_unread_hives"] == ["SOFTWARE"]
