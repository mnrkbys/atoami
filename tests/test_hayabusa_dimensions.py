# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""HBD-001 to HBD-012 and HBD-014: the dimension columns of Hayabusa rows, the output profile and the default fields (ADR-0268)."""

# ruff: noqa: S101

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import yaml

from atoami.runners.capabilities import CAPABILITY_SPECS
from atoami.runners.evtx import hayabusa
from atoami.runners.evtx.dimensions import DIMENSION_COLUMNS
from atoami.tool_setup.handlers.hayabusa import HayabusaSetupHandler
from atoami.vocabulary import Capability
from tests.mcp_harness import error, host_entry, make_context, ok, write_case, write_store
from tests.test_event_timeline_columns import HAYABUSA, _hayabusa, _rows, _run_hayabusa

TS_RCM = "Microsoft-Windows-TerminalServices-RemoteConnectionManager/Operational"
TS_LSM = "Microsoft-Windows-TerminalServices-LocalSessionManager/Operational"
RDP_CLIENT = "Microsoft-Windows-TerminalServices-RDPClient/Operational"

#: What Hayabusa 4.5.2 prints, colored, when it has no such profile; it exits 0.
_ERROR_OUTPUT = "\x1b[0m\x1b[38;2;255;0;0m[ERROR] Invalid profile specified: atoami\x1b[0m\nPlease specify one of\n"


def _row(root: Path, record_id: int, all_fields: object, **fields: object) -> str:
    return _hayabusa(RecordID=record_id, RuleID="r", EvtxFile=str(root / "Security.evtx"), AllFieldInfo=all_fields, **fields)


def test_hbd_001_to_003_the_columns_come_from_all_field_info_which_is_not_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "evtx"
    lines = [
        _row(
            root,
            1,
            {"SubjectUserName": "-", "TargetUserName": "DOM\\alice", "IpAddress": "::ffff:192.0.2.1", "WorkstationName": "kali"},
            Details={"TgtUser": "alice"},
        ),
        _row(root, 2, {"User": "DOM\\bob", "Address": "192.0.2.2"}, Channel=TS_LSM, EventID=21),
        _row(root, 3, {"Param1": "carol", "Param3": "192.0.2.3"}, Channel=TS_RCM, EventID=1149),
        _row(root, 4, {"Name": "Server Name", "Value": "dc01"}, Channel=RDP_CLIENT, EventID=1024),
        _row(root, 5, {"TargetUserName": 1234, "Workstation": 42}, EventID=4776),
        _row(root, 6, {"": ""}),
        _row(root, 7, {"IpAddress": "192.0.2.9"}, EventID=9999),
    ]
    _, db_path = _run_hayabusa(tmp_path, monkeypatch, lines)

    found = [dict(zip(DIMENSION_COLUMNS, row, strict=True)) for row in _rows(db_path, *DIMENSION_COLUMNS)]
    assert [{name: value for name, value in row.items() if value is not None} for row in found] == [
        {"target_user": "alice", "src_ip": "192.0.2.1", "src_host": "kali"},
        {"target_user": "bob", "src_ip": "192.0.2.2"},
        {"target_user": "carol", "src_ip": "192.0.2.3"},
        {"dst_host": "dc01"},
        {"target_user": "1234", "src_host": "42"},
        {},
        {},
    ]
    (first,) = _rows(db_path, "details")[:1]
    assert json.loads(first[0]) == {"Details": {"TgtUser": "alice"}}


@pytest.mark.parametrize("all_fields", [None, "%AllFieldInfo%", ["TargetUserName"]])
def test_hbd_004_a_row_without_all_field_info_fails_with_what_to_do(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, all_fields: object) -> None:
    event = json.loads(_hayabusa(RecordID=1, EvtxFile=str(tmp_path / "evtx" / "Security.evtx")))
    del event["AllFieldInfo"]
    if all_fields is not None:
        event["AllFieldInfo"] = all_fields
    line = json.dumps(event)
    with pytest.raises(ValueError, match=r"E_PARSE_FAILED.*setup-tools install --tool hayabusa"):
        _run_hayabusa(tmp_path, monkeypatch, [line])


@pytest.mark.parametrize(
    ("stdout", "said"),
    [
        (_ERROR_OUTPUT, "[ERROR] Invalid profile specified: atoami; "),
        ("", ""),
    ],
)
def test_hbd_005_and_006_no_output_reports_the_tools_error_and_the_profile_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdout: str, said: str
) -> None:
    executable = tmp_path / "hayabusa"
    executable.write_text("", encoding="utf-8")
    (tmp_path / "evtx").mkdir()
    seen: list[str] = []

    def _run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401 -- run_tool's own keywords
        seen.extend(command)
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(hayabusa, "run_tool", _run)
    with pytest.raises(RuntimeError) as raised:
        hayabusa.run_hayabusa_on_evtx_dir(hayabusa_path=executable, evtx_dir=tmp_path / "evtx", output_path=tmp_path / "raw" / "out.jsonl")

    message = str(raised.value)
    assert message.startswith("E_TOOL_OUTPUT_MISSING")
    assert f"({said}run `atoami setup-tools install --tool hayabusa`" in message
    assert "\x1b" not in message
    assert seen[seen.index("-p") + 1] == "atoami"


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
@pytest.mark.parametrize("ends_with_newline", [False, True])
def test_hbd_007_and_008_the_profile_is_added_once_in_the_files_line_ends(tmp_path: Path, newline: bytes, ends_with_newline: bool) -> None:
    profiles = tmp_path / "profiles.yaml"
    original = newline.join([b"verbose:", b'    Timestamp: "%Timestamp%"']) + (newline if ends_with_newline else b"")
    profiles.write_bytes(original)

    HayabusaSetupHandler._add_output_profile(profiles)  # noqa: SLF001 -- the step install runs on each fresh extraction

    content = profiles.read_bytes()
    assert content.startswith(original)
    assert content.count(b"\n") == content.count(newline)
    loaded = yaml.safe_load(content.decode("utf-8"))
    assert list(loaded) == ["verbose", "atoami"]
    assert loaded["atoami"]["AllFieldInfo"] == "%AllFieldInfo%"


def test_hbd_009_a_distribution_without_profiles_is_refused(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="E_SETUP_INSTALL_FAILED"):
        HayabusaSetupHandler._add_output_profile(tmp_path / "config" / "profiles.yaml")  # noqa: SLF001 -- see above


def test_hbd_010_the_profile_in_chapter_8_is_the_one_added() -> None:
    chapter = Path("docs/design/08-runner-contract.md").read_text(encoding="utf-8")
    block = re.search(r"```yaml\n(atoami:\n.*?)```", chapter, re.DOTALL)
    assert block is not None
    assert block[1] == hayabusa.PROFILE_YAML


def _case(tmp_path: Path) -> tuple[Path, Path]:
    cases = tmp_path / "cases"
    return cases, write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"), ("evtx-002", "evtx_dir")))])


def _stored(record_id: int, **fields: object) -> dict[str, Any]:
    return {
        "timestamp": "2026-01-01T00:00:00Z",
        "timestamp_unix_ms": 1767225600000,
        "channel": "Security",
        "event_id": 4624,
        "record_id": record_id,
        "source_file": "Security.evtx",
        **fields,
    }


def test_hbd_011_and_012_hayabusa_rows_are_grouped_and_returned_with_the_columns(tmp_path: Path) -> None:
    cases, case_dir = _case(tmp_path)
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_stored(1, src_ip="192.0.2.1")], source=HAYABUSA)
    context = make_context(cases)
    query = {"case_id": "IR-1", "capability": "event_timeline", "source": HAYABUSA}

    groups = ok(context, "summarize_records", {**query, "group_by": ["src_ip"]})["items"]
    (item,) = ok(context, "query_records", query)["items"]

    assert [(group["src_ip"], group["count"]) for group in groups] == [("192.0.2.1", 1)]
    assert set(DIMENSION_COLUMNS) <= item.keys()
    assert item["target_user"] is None


@pytest.mark.parametrize("mixed", [False, True])
def test_hbd_014_a_store_without_a_default_column_is_read_and_its_rows_lack_the_key(tmp_path: Path, mixed: bool) -> None:
    cases, case_dir = _case(tmp_path)
    old = write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_stored(1)], source=HAYABUSA)
    with closing(sqlite3.connect(old)) as conn:
        conn.execute("ALTER TABLE records DROP COLUMN target_resource")
        conn.commit()
    if mixed:
        write_store(case_dir, "DC01", "evtx-002", "event_timeline", [_stored(2)], source=HAYABUSA)
    context = make_context(cases)
    # No shipped intent reads event_timeline; a deployment's may.
    tags = context.mcp_config.capability_tags
    tags[Capability("event_timeline")] = tags[Capability("prefetch_execution")]
    query = {"case_id": "IR-1", "capability": "event_timeline", "source": HAYABUSA}

    result = ok(context, "query_records", query)
    by_intent = ok(context, "query_by_intent", {"case_id": "IR-1", "intent": "program_execution"})

    assert set(CAPABILITY_SPECS["event_timeline"].default_fields) <= set(result["applied_fields"])
    for items in (result["items"], [entry["record"] for entry in by_intent["items"] if entry["capability"] == "event_timeline"]):
        keys = {item["record_id"]: "target_resource" in item for item in items}
        assert keys == ({1: False, 2: True} if mixed else {1: False})
    for named in ({"fields": ["target_resource"]}, {"where": {"target_resource": {"eq": "x"}}}):
        assert error(context, "query_records", {**query, **named})["error_code"] == "E_QUERY_STORE_OUTDATED"
    grouped = error(context, "summarize_records", {**query, "group_by": ["target_resource"]})
    assert grouped["error_code"] == "E_QUERY_STORE_OUTDATED"
