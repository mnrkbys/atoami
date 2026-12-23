# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""REG-001 to REG-005: ``registry_entries`` keys a row on its hive, batch and place, and keeps the value type and deletion as columns (ADR-0138)."""

# ruff: noqa: S101

from __future__ import annotations

import json
import sqlite3
import struct
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.runners.base import RunContext
from atoami.runners.registry.recmd import BatchRun, RECmdRunner
from atoami.runners.source_files import W_SOURCE_FILE_OUTSIDE_ARTIFACT
from atoami.vocabulary import ArtifactType
from tests.mcp_harness import host_entry, make_context, ok, write_case, write_pattern_b_store

if TYPE_CHECKING:
    import pytest

RECMD = "atoami.runners.registry.recmd.RECmdRunner"
CLEAN_HIVE = b"regf" + struct.pack("<II", 7, 7) + bytes(500)
NO_DUPLICATES = "W_STORE_DUPLICATE_RECORDS"


def _event(hive: str, **fields: object) -> dict[str, Any]:
    """A RECmd row; ``hive`` is the hive's place under the input, turned into the path RECmd prints by ``_run``."""
    return {
        "hive": hive,
        "HiveType": "Software",
        "Category": "Program Execution",
        "Description": "Run",
        "KeyPath": "ROOT\\Run",
        "ValueName": "v",
        "ValueType": "RegSz",
        "ValueData": "x",
        "LastWriteTimestamp": "2026-06-25 06:58:28.3420590",
        **fields,
    }


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry_input: Path, batches: dict[str, list[dict[str, Any]]]) -> tuple[RunContext, Path]:
    """Run RECmdRunner with RECmd replaced by a stand-in that writes ``batches`` (batch file -> rows) to one output file each."""

    def _fake_recmd(*, recmd_path: Path, registry_input: Path, output_dir: Path, batch_filenames: list[str]) -> list[BatchRun]:
        del recmd_path
        output_dir.mkdir(parents=True, exist_ok=True)
        runs = []
        for batch in batch_filenames:
            output = output_dir / f"{Path(batch).stem}.json"
            lines = []
            for row in batches[batch]:
                row = dict(row)  # noqa: PLW2901
                hive = row.pop("hive")
                # The directory is walked in place; a single hive is the input itself, linked into a directory of its own.
                row.setdefault("HivePath", str(registry_input / hive) if registry_input.is_dir() else str(registry_input))
                lines.append(json.dumps(row))
            output.write_text("\n".join(lines) + "\n", encoding="utf-8")
            log_lines = [f"[2026-06-25 06:58:28.0000000 INF] Processing hive {row['HivePath']}" for row in map(json.loads, lines)]
            log = output_dir / f"{Path(batch).stem}.log"
            log.write_text(
                "RECmd version 2026.5.0\n\n"
                + "\n".join([*dict.fromkeys(log_lines), "[2026-06-25 06:58:29.0000000 DBG] Hive processing complete!"])
                + "\n"
            )
            runs.append(BatchRun(batch=batch, output_path=output, log_path=log))
        return runs

    monkeypatch.setattr("atoami.runners.registry.recmd.run_recmd_on_registry_input", _fake_recmd)
    from atoami.config import RunnerConfig  # noqa: PLC0415

    config = RunnerConfig.model_validate({"class": RECMD, "os": ["windows"], "enabled": True, "recmd": {"batches": list(batches)}})
    context = RunContext(
        host_id="host-01",
        artifact_id="art-001",
        artifact_type=ArtifactType.REGISTRY_DIR,
        capability="registry_entries",
        output_dir=tmp_path / "output",
        export_normalized_json=False,
        runner_config=config,
    )
    db_path = RECmdRunner().run_from_registry_input(context=context, recmd_path=tmp_path / "RECmd.exe", registry_input=registry_input)
    return context, db_path


def _hives(root: Path, *names: str) -> Path:
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(CLEAN_HIVE)
    return root


def _rows(db_path: Path, *columns: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute(f"SELECT {', '.join(columns)} FROM registry_items ORDER BY id").fetchall()  # noqa: S608 -- literal column names


def test_hive_path_is_the_hives_place_in_the_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """REG-001: a hive in a subdirectory, a single hive that went through a temporary directory, and a path outside the artifact."""
    root = _hives(tmp_path / "registry_dir", "SOFTWARE", "users/alice/NTUSER.DAT")
    outside = tmp_path / "elsewhere" / "SYSTEM"
    rows = [_event("SOFTWARE"), _event("users/alice/NTUSER.DAT"), _event("SOFTWARE", HivePath=str(outside), KeyPath="ROOT\\Other")]

    context, db_path = _run(tmp_path / "dir", monkeypatch, root, {"DFIRBatch.reb": rows})
    single = tmp_path / "evidence" / "SYSTEM"
    single.parent.mkdir()
    single.write_bytes(CLEAN_HIVE)
    single_context, single_db = _run(tmp_path / "single", monkeypatch, single, {"DFIRBatch.reb": [_event("SYSTEM")]})

    assert [path for (path,) in _rows(db_path, "hive_path")] == ["SOFTWARE", "users/alice/NTUSER.DAT", str(outside)]
    [warning] = [warning for warning in context.warnings if warning.startswith(W_SOURCE_FILE_OUTSIDE_ARTIFACT)]
    assert warning == f"{W_SOURCE_FILE_OUTSIDE_ARTIFACT}: capability=registry_entries source={RECMD} count=1 first={outside}"
    assert _rows(single_db, "hive_path") == [("SYSTEM",)]
    assert not any(W_SOURCE_FILE_OUTSIDE_ARTIFACT in warning for warning in single_context.warnings)


def test_a_file_beside_a_single_hive_artifact_is_not_part_of_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """REG-001: an artifact that is one hive is that file; a sibling the tool printed keeps its path and is counted."""
    system = tmp_path / "evidence" / "SYSTEM"
    software = tmp_path / "evidence" / "SOFTWARE"
    system.parent.mkdir()
    system.write_bytes(CLEAN_HIVE)
    software.write_bytes(CLEAN_HIVE)
    rows = [_event("SYSTEM"), _event("SYSTEM", HivePath=str(software), KeyPath="ROOT\\Sibling")]

    context, db_path = _run(tmp_path, monkeypatch, system, {"DFIRBatch.reb": rows})

    assert _rows(db_path, "hive_path") == [("SYSTEM",), (str(software),)]
    [warning] = [warning for warning in context.warnings if warning.startswith(W_SOURCE_FILE_OUTSIDE_ARTIFACT)]
    assert warning == f"{W_SOURCE_FILE_OUTSIDE_ARTIFACT}: capability=registry_entries source={RECMD} count=1 first={software}"


def test_row_index_is_the_place_among_the_rows_of_the_hive_whatever_the_interleaving(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """REG-002: RECmd enumerates hives in parallel; where one hive's rows land in a shared output changes, their order does not."""
    root = _hives(tmp_path / "registry_dir", "SOFTWARE", "NTUSER.DAT")

    def places(order: list[tuple[str, str]], name: str) -> dict[tuple[str, str], int]:
        _, db_path = _run(tmp_path / name, monkeypatch, root, {"DFIRBatch.reb": [_event(hive, KeyPath=key) for hive, key in order]})
        return {(hive, key): index for (hive, key, index) in _rows(db_path, "hive_path", "key_path", "row_index")}

    software, ntuser = [("SOFTWARE", "a"), ("SOFTWARE", "b")], [("NTUSER.DAT", "c"), ("NTUSER.DAT", "d")]
    mixed = places([software[0], ntuser[0], software[1], ntuser[1]], "mixed")
    other = places([ntuser[0], ntuser[1], software[0], software[1]], "other")

    assert mixed == other == {("SOFTWARE", "a"): 0, ("SOFTWARE", "b"): 1, ("NTUSER.DAT", "c"): 0, ("NTUSER.DAT", "d"): 1}


def test_rows_equal_in_every_attribute_are_all_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """REG-003: the same row twice, a row with no time, a row with an unreadable name, and one value read in two batches."""
    root = _hives(tmp_path / "registry_dir", "SOFTWARE")
    same = _event("SOFTWARE")
    first = [same, dict(same), _event("SOFTWARE", LastWriteTimestamp=""), _event("SOFTWARE", ValueName="(Unable to determine name)")]
    second = [dict(same)]

    context, db_path = _run(tmp_path, monkeypatch, root, {"DFIRBatch.reb": first, "wmi-persistence.reb": second})

    assert _rows(db_path, "batch", "row_index") == [
        ("DFIRBatch.reb", 0),
        ("DFIRBatch.reb", 1),
        ("DFIRBatch.reb", 2),
        ("DFIRBatch.reb", 3),
        ("wmi-persistence.reb", 0),
    ]
    assert not any(NO_DUPLICATES in warning for warning in context.warnings)


def test_value_type_and_deletion_are_columns_and_leave_details(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """REG-004: ``ValueType`` as written, ``Deleted`` as 1, 0 or null."""
    root = _hives(tmp_path / "registry_dir", "SOFTWARE")
    rows = [
        _event("SOFTWARE", ValueType="RegSz", Deleted=True, KeyPath="a"),
        _event("SOFTWARE", ValueType="(plugin)", Deleted=False, KeyPath="b"),
        _event("SOFTWARE", KeyPath="c"),
    ]
    rows[2].pop("ValueType")

    _, db_path = _run(tmp_path, monkeypatch, root, {"DFIRBatch.reb": rows})

    assert _rows(db_path, "value_type", "is_deleted") == [("RegSz", 1), ("(plugin)", 0), (None, None)]
    assert not any("Deleted" in json.loads(details) for (details,) in _rows(db_path, "details"))


def test_the_batch_is_the_batch_file_and_leaves_details(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """REG-005."""
    root = _hives(tmp_path / "registry_dir", "SOFTWARE")

    _, db_path = _run(
        tmp_path, monkeypatch, root, {"DFIRBatch.reb": [_event("SOFTWARE", KeyPath="a")], "wmi-persistence.reb": [_event("SOFTWARE", KeyPath="b")]}
    )

    assert _rows(db_path, "key_path", "batch") == [("a", "DFIRBatch.reb"), ("b", "wmi-persistence.reb")]
    assert not any("map_source" in json.loads(details) for (details,) in _rows(db_path, "details"))


def test_is_deleted_is_a_boolean_and_value_type_and_batch_are_summarizable(tmp_path: Path) -> None:
    """MCP 08: ``where`` takes true and false for ``is_deleted``; the three columns are axes of ``summarize_records``."""
    cases = tmp_path / "cases"
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("reg-001", "registry_dir"),))])
    base = {
        "events": [(None, "2024-01-15T09:00:00.000000Z", 1705309200000, "key_last_write_timestamp")],
        "hive_path": "SOFTWARE",
        "category": "execution",
    }
    rows = [
        {**base, "key_path": "a", "row_index": 0, "batch": "DFIRBatch.reb", "value_type": "RegSz", "is_deleted": 1},
        {**base, "key_path": "b", "row_index": 1, "batch": "DFIRBatch.reb", "value_type": "RegDword", "is_deleted": 0},
        {**base, "key_path": "c", "row_index": 2, "batch": "wmi-persistence.reb", "value_type": "RegSz", "is_deleted": None},
    ]
    write_pattern_b_store(case_dir, "DC01", "reg-001", "registry_entries", rows, source=RECMD)
    context = make_context(cases)

    deleted = ok(
        context, "query_records", {"case_id": "IR-1", "capability": "registry_entries", "where": {"is_deleted": True}, "fields": ["key_path"]}
    )
    summary = ok(context, "summarize_records", {"case_id": "IR-1", "capability": "registry_entries", "group_by": ["value_type", "batch"]})

    assert [item["key_path"] for item in deleted["items"]] == ["a"]
    assert {(item["value_type"], item["batch"]): item["count"] for item in summary["items"]} == {
        ("RegSz", "DFIRBatch.reb"): 1,
        ("RegDword", "DFIRBatch.reb"): 1,
        ("RegSz", "wmi-persistence.reb"): 1,
    }


# --- REG-006: a plugin line is checked against the row it was paired with (ADR-0140) ---


def _plugin_rows(tmp_path: Path, lines: list[dict[str, Any]], rows: list[dict[str, Any]]) -> tuple[RunContext, list[dict[str, Any]]]:
    """Build the records of ``(plugin)`` rows paired with the lines of one plugin file; return the context and the records."""
    plugin_file = tmp_path / "DFIRBatch_UnInstall.json"
    plugin_file.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
    events = [
        {
            "HivePath": f"{tmp_path}/{row.get('hive', 'SOFTWARE')}",
            "HiveType": "Software",
            "ValueType": "(plugin)",
            "ValueName": "(default)",
            "ValueData": f"data-{index}",
            "PluginDetailFile": str(plugin_file),
            "LastWriteTimestamp": "2026-06-25 06:58:28.3420590",
            "KeyPath": row["KeyPath"],
        }
        for index, row in enumerate(rows)
    ]
    context = RunContext(
        host_id="host-01",
        artifact_id="art-001",
        artifact_type=ArtifactType.REGISTRY_DIR,
        capability="registry_entries",
        output_dir=tmp_path / "out",
    )
    return context, list(RECmdRunner().build_registry_entries_records(events, context))


def _stored(record: dict[str, Any]) -> dict[str, Any]:
    return json.loads(record["details"])


def test_a_plugin_line_naming_the_rows_key_or_a_key_below_it_is_stored(tmp_path: Path) -> None:
    """REG-006: equal, a subkey, a difference of case only, and an empty or missing ``BatchKeyPath`` (not checked)."""
    key = "ROOT\\Microsoft\\Windows\\CurrentVersion\\Uninstall"
    lines = [
        {"Name": "equal", "BatchKeyPath": key},
        {"Name": "subkey", "BatchKeyPath": f"{key}\\{{GUID}}"},
        {"Name": "case", "BatchKeyPath": key.upper()},
        {"Name": "empty", "BatchKeyPath": ""},
        {"Name": "missing"},
    ]

    context, records = _plugin_rows(tmp_path, lines, [{"KeyPath": key}] * len(lines))

    assert [_stored(record)["Name"] for record in records] == ["equal", "subkey", "case", "empty", "missing"]
    assert not any("W_RECMD_PLUGIN_LINE_MISMATCH" in warning for warning in context.warnings)


def test_a_key_that_only_starts_like_the_rows_key_is_not_a_subkey(tmp_path: Path) -> None:
    key = "ROOT\\Run"

    context, records = _plugin_rows(tmp_path, [{"Name": "x", "BatchKeyPath": "ROOT\\RunOnce"}], [{"KeyPath": key}])

    assert _stored(records[0])["ValueData"] == "data-0"
    assert any("W_RECMD_PLUGIN_LINE_MISMATCH" in warning for warning in context.warnings)


def test_a_line_of_another_key_is_not_used_and_the_rows_after_it_pair_as_before(tmp_path: Path) -> None:
    """REG-006: two hives feeding one plugin whose rows and lines are in different orders; one warning per plugin file."""
    software = "ROOT\\Microsoft\\Windows\\CurrentVersion\\Uninstall"
    ntuser = "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall"
    lines = [
        {"Name": "ntuser-line", "BatchKeyPath": ntuser},
        {"Name": "software-line", "BatchKeyPath": software},
        {"Name": "later", "BatchKeyPath": software},
    ]
    rows = [{"KeyPath": software, "hive": "SOFTWARE"}, {"KeyPath": ntuser, "hive": "NTUSER.DAT"}, {"KeyPath": software, "hive": "SOFTWARE"}]

    context, records = _plugin_rows(tmp_path, lines, rows)

    # The first two lines were swapped against their rows: both are left unused and keep their own ValueData.
    assert [_stored(record).get("Name") for record in records] == [None, None, "later"]
    assert [_stored(record)["ValueData"] for record in records[:2]] == ["data-0", "data-1"]
    assert "ValueData" not in _stored(records[2])
    [warning] = [warning for warning in context.warnings if "W_RECMD_PLUGIN_LINE_MISMATCH" in warning]
    assert warning.endswith(f"name=DFIRBatch_UnInstall.json count=2 first={software}")
    assert "capability=registry_entries source=atoami.runners.registry.recmd.RECmdRunner" in warning
