# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.evtx.hayabusa import HayabusaRunner, run_hayabusa_on_evtx_dir, unreadable_evtx_files
from atoami.vocabulary import ArtifactType
from tests.fake_tool import patch_tool_launch
from tests.hayabusa_support import write_verbose
from tests.tool_output import hayabusa_event


def _expected_details() -> dict[str, object]:
    """details is a JSON object keyed by the tool's own field names (design 10)."""
    return {
        "Details": {"foo": "bar"},
        "ExtraFieldInfo": {"key": "value"},
        "MitreTactics": ["Execution"],
        "OtherTags": ["TagA", "TagB"],
    }


#: event_timeline records table as it looked before the normalized dimensions
#: (subject_user / target_user / src_ip / target_resource) and channel were added
_PRE_CHANGE_EVENT_TIMELINE_COLUMNS = (
    "id",
    "_host_id",
    "_artifact_id",
    "_source",
    "action",
    "_partition",
    "timestamp",
    "timestamp_unix_ms",
    "level",
    "event_id",
    "record_id",
    "rule_title",
    "computer",
    "process_id",
    "details",
)


def _write_pre_change_event_timeline_db(output_dir: Path) -> Path:
    """Create a pre-change normalized.sqlite seeded with one row from another runner.

    The UNIQUE index deliberately omits ``channel``, so a runner that does not rebuild
    the schema would collapse same-record_id rows from different channels.
    """
    capability_dir = output_dir / "event_timeline"
    capability_dir.mkdir(parents=True, exist_ok=True)
    db_path = capability_dir / "normalized.sqlite"
    with sqlite3.connect(db_path) as conn:
        column_defs = ", ".join(
            f"{column} INTEGER PRIMARY KEY"
            if column == "id"
            else f"{column} INTEGER"
            if column in {"timestamp_unix_ms", "event_id", "record_id"}
            else f"{column} TEXT"
            for column in _PRE_CHANGE_EVENT_TIMELINE_COLUMNS
        )
        conn.execute(f"CREATE TABLE records ({column_defs})")
        conn.execute(
            'CREATE UNIQUE INDEX "records_unique_event_timeline" ON records ("_host_id", "_artifact_id", "_source", "record_id", "rule_title")',
        )
        conn.execute(
            "INSERT INTO records (_host_id, _artifact_id, _source, timestamp, timestamp_unix_ms, "
            "level, event_id, record_id, rule_title, computer) VALUES "
            "('host-1', 'evtx-001', 'other.Runner', '2026-03-30T00:00:00.000000Z', 1774828800000, "
            "'info', 4624, 99, 'Old Rule', 'h1')",
        )
        conn.commit()
    return db_path


def _table_names(db_path: Path) -> set[str]:
    with sqlite3.connect(db_path) as conn:
        return {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _column_names(db_path: Path, table: str) -> list[str]:
    with sqlite3.connect(db_path) as conn:
        return [str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")]


def _read_records_from_db(path: Path) -> list[dict[str, object]]:
    json_path = path.parent / "_test_readback.json"
    BaseRunner.export_db_to_json(db_path=path, json_path=json_path)
    try:
        return json.loads(json_path.read_text(encoding="utf-8"))
    finally:
        if json_path.exists():
            json_path.unlink()


def test_run_hayabusa_on_evtx_dir_executes_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hayabusa_path = tmp_path / "hayabusa.exe"
    hayabusa_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    output_path = tmp_path / "out" / "hayabusa_timeline.jsonl"

    def _fake_hayabusa(command: list[str], stdout: object) -> tuple[int, str, str]:
        assert stdout == subprocess.PIPE
        # Hayabusa 4's command (ADR-0037); -L keeps the SACL rules that 4.6.0 leaves off (ADR-0281).
        assert command == [
            str(hayabusa_path),
            "dfir-timeline",
            "-d",
            str(evtx_dir),
            "-o",
            str(output_path),
            "-t",
            "jsonl",
            "-O",
            "-p",
            "atoami",
            "-w",
            "-L",
            "-b",
        ]
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","ProcessId":1234,"Details":{"foo":"bar"},"ExtraFieldInfo":{"key":"value"},"MitreTactics":["Execution"],"OtherTags":["TagA","TagB"]}\n',
            encoding="utf-8",
        )
        return 0, "", ""

    patch_tool_launch(monkeypatch, _fake_hayabusa)

    run_hayabusa_on_evtx_dir(hayabusa_path=hayabusa_path, evtx_dir=evtx_dir, output_path=output_path)

    assert output_path.exists()


def test_run_hayabusa_on_evtx_dir_raises_on_nonzero_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hayabusa_path = tmp_path / "hayabusa.exe"
    hayabusa_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    output_path = tmp_path / "out" / "hayabusa_timeline.jsonl"

    patch_tool_launch(monkeypatch, lambda _command, _stdout: (2, "", "bad args"))

    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED") as excinfo:
        run_hayabusa_on_evtx_dir(hayabusa_path=hayabusa_path, evtx_dir=evtx_dir, output_path=output_path)

    # Only an older Hayabusa's refusal of the command earns the update hint.
    assert "setup-tools update" not in str(excinfo.value)


@pytest.mark.parametrize(
    "stderr",
    [
        # What Hayabusa 3.9.0 writes when given dfir-timeline.
        "error: unrecognized subcommand 'dfir-timeline'\n\n  tip: a similar subcommand exists: 'csv-timeline'\n\nUsage: hayabusa [COMMAND]\n",
        # What Hayabusa 4.5.2 writes when given -L.
        "error: unexpected argument '-L' found\n\nUsage: hayabusa dfir-timeline [OPTIONS]\n",
    ],
    ids=["3.x", "4.5"],
)
def test_an_older_hayabusa_names_the_update_it_needs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stderr: str) -> None:
    """The failure stays E_TOOL_EXEC_FAILED and says how to update."""
    hayabusa_path = tmp_path / "hayabusa.exe"
    hayabusa_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    output_path = tmp_path / "out" / "hayabusa_timeline.jsonl"

    patch_tool_launch(monkeypatch, lambda _command, _stdout: (2, "", stderr))

    with pytest.raises(RuntimeError, match=r"^E_TOOL_EXEC_FAILED: hayabusa exited with code 2: error: ") as excinfo:
        run_hayabusa_on_evtx_dir(hayabusa_path=hayabusa_path, evtx_dir=evtx_dir, output_path=output_path)

    message = str(excinfo.value)
    assert stderr.splitlines()[0] in message
    assert "Hayabusa 4.6 or later is required" in message
    assert message.endswith("atoami setup-tools update --tool hayabusa)")


def test_hayabusa_runner_run_from_evtx_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hayabusa_path = tmp_path / "hayabusa.exe"
    hayabusa_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1,"RuleID":"rid-1","ProcessId":1234,"Details":{"foo":"bar"},"ExtraFieldInfo":{"key":"value"},"MitreTactics":["Execution"],"OtherTags":["TagA","TagB"]}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    context = RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )

    runner = HayabusaRunner()
    normalized_path = runner.run_from_evtx_dir(context=context, hayabusa_path=hayabusa_path, evtx_dir=evtx_dir)

    assert normalized_path.exists()
    records = _read_records_from_db(normalized_path)
    assert len(records) == 1
    assert records[0]["_source"] == "atoami.runners.evtx.hayabusa.HayabusaRunner"
    assert records[0]["process_id"] == 1234
    assert records[0]["details"] == _expected_details()
    assert records[0]["rule_id"] == "rid-1"

    # Stored as strict JSON so json_extract() can reach it
    with sqlite3.connect(normalized_path) as conn:
        stored, extracted = conn.execute(
            "SELECT details, json_extract(details, '$.ExtraFieldInfo.key') FROM records",
        ).fetchone()
    assert json.loads(stored) == _expected_details()
    assert extracted == "value"


def test_hayabusa_runner_keeps_every_rule_match_of_one_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One EVTX record matching several rules yields one row per rule.

    Hayabusa emits one row per matched detection rule, so the rows share timestamp,
    event_id and computer and differ only in rule_title / level.  Row identity is
    (channel, record_id, rule_title) (docs/design/10-normalized-schema.md).
    """
    hayabusa_path = tmp_path / "hayabusa.exe"
    hayabusa_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)

    shared = '"Timestamp":"2026-04-22T01:38:39.254364Z","Computer":"h1","Channel":"Sec","EventID":4699,"RecordID":8659438'

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            f'{{{shared},"RuleTitle":"Task Deleted","Level":"info"}}\n{{{shared},"RuleTitle":"Scheduled Task Deletion","Level":"low"}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    context = RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )

    runner = HayabusaRunner()
    normalized_path = runner.run_from_evtx_dir(context=context, hayabusa_path=hayabusa_path, evtx_dir=evtx_dir)

    records = _read_records_from_db(normalized_path)
    assert {str(record["rule_title"]) for record in records} == {"Task Deleted", "Scheduled Task Deletion"}
    assert {record["record_id"] for record in records} == {8659438}
    assert context.warnings == []


def test_hayabusa_runner_reports_repeated_rule_match_as_duplicate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same rule firing twice on one record is impossible, so it stays a warning."""
    hayabusa_path = tmp_path / "hayabusa.exe"
    hayabusa_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)

    # Hayabusa prints the full path of the file it read.
    evtx_file = json.dumps(str(evtx_dir / "Security.evtx"))
    line = (
        '{"Timestamp":"2026-04-22T01:38:39.254364Z","Computer":"h1","Channel":"Sec","EventID":4699,"RecordID":8659438,'
        f'"EvtxFile":{evtx_file},"RuleTitle":"Task Deleted","RuleID":"rid-4699","Level":"info"}}'
    )

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, f"{line}\n{line}\n", encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    context = RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )

    runner = HayabusaRunner()
    normalized_path = runner.run_from_evtx_dir(context=context, hayabusa_path=hayabusa_path, evtx_dir=evtx_dir)

    assert len(_read_records_from_db(normalized_path)) == 1
    assert context.warnings == [
        "W_STORE_DUPLICATE_RECORDS: capability=event_timeline source=atoami.runners.evtx.hayabusa.HayabusaRunner count=1",
    ]


def test_hayabusa_runner_leaves_normalized_dimensions_null(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hayabusa_path = tmp_path / "hayabusa.exe"
    hayabusa_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1",'
            '"Channel":"Security","EventID":4624,"Details":{"TargetUserName":"alice","IpAddress":"10.1.1.50"}}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    context = RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )

    runner = HayabusaRunner()
    normalized_path = runner.run_from_evtx_dir(context=context, hayabusa_path=hayabusa_path, evtx_dir=evtx_dir)
    records = _read_records_from_db(normalized_path)

    # Detection-only, so it is no count denominator; dimensions stay null (design 10)
    record = records[0]
    assert [record["subject_user"], record["target_user"], record["src_ip"], record["target_resource"]] == [None] * 4
    # Raw values stay in details
    assert record["details"]["Details"]["TargetUserName"] == "alice"


def test_hayabusa_runner_event_timeline_rebuilds_outdated_schema(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hayabusa_path = tmp_path / "hayabusa.exe"
    hayabusa_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)

    db_path = _write_pre_change_event_timeline_db(tmp_path / "out")

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        # Same RecordID and RuleID, different EVTX file: separable only once the
        # rebuilt UNIQUE index is on the file (ADR-0137).
        payload = "\n".join(
            [
                '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":4624,"RecordID":11,"EvtxFile":'
                + json.dumps(str(evtx_dir / "Security.evtx"))
                + ',"RuleID":"r-1"}',
                '{"Timestamp":"2026-03-31T23:14:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"System","EventID":7045,"RecordID":11,"EvtxFile":'
                + json.dumps(str(evtx_dir / "System.evtx"))
                + ',"RuleID":"r-1"}',
            ],
        )
        write_verbose(output_path, evtx_dir, f"{payload}\n", encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    context = RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )

    runner = HayabusaRunner()
    normalized_path = runner.run_from_evtx_dir(context=context, hayabusa_path=hayabusa_path, evtx_dir=evtx_dir)
    records = _read_records_from_db(normalized_path)

    # A stale UNIQUE index would collapse these into one row via INSERT OR REPLACE
    hayabusa_records = [record for record in records if record["_source"].endswith("HayabusaRunner")]
    assert {record["channel"] for record in hayabusa_records} == {"Security", "System"}
    assert {record["source_file"] for record in hayabusa_records} == {"Security.evtx", "System.evtx"}

    # ALTER TABLE can only append, so the column order is rebuilt to match the schema
    assert _column_names(normalized_path, "records") == [
        "id",
        "_host_id",
        "_artifact_id",
        "_source",
        "action",
        "_partition",
        "timestamp",
        "timestamp_unix_ms",
        "level",
        "channel",
        "event_id",
        "record_id",
        "source_file",
        "rule_title",
        "rule_id",
        "computer",
        "process_id",
        "subject_user",
        "target_user",
        "src_ip",
        "src_host",
        "dst_ip",
        "dst_host",
        "target_resource",
        "details",
    ]
    assert "records_rebuild_src" not in _table_names(db_path)

    # The rebuild leaves rows from another runner (different _source) intact
    carried = [record for record in records if record["_source"] == "other.Runner"]
    assert len(carried) == 1
    assert carried[0]["rule_title"] == "Old Rule"
    assert carried[0]["event_id"] == 4624
    # Columns added by the rebuild are null on the carried row
    assert carried[0]["channel"] is None
    assert carried[0]["target_user"] is None
    assert [carried[0][name] for name in ("src_host", "dst_ip", "dst_host")] == [None] * 3


def test_hayabusa_runner_event_timeline_rebuild_rolls_back_when_interrupted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hayabusa_path = tmp_path / "hayabusa.exe"
    hayabusa_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)

    db_path = _write_pre_change_event_timeline_db(tmp_path / "out")

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":4624}\n',
            encoding="utf-8",
        )

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    # Interrupt mid-rebuild, right after the old table is renamed
    def _fail_create_records_table(cls: type[BaseRunner], cursor: object, capability: str) -> None:
        _ = (cls, cursor, capability)
        msg = "interrupted mid-rebuild"
        raise RuntimeError(msg)

    monkeypatch.setattr(BaseRunner, "_create_records_table", classmethod(_fail_create_records_table))

    context = RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )

    runner = HayabusaRunner()
    with pytest.raises(RuntimeError, match="interrupted mid-rebuild"):
        runner.run_from_evtx_dir(context=context, hayabusa_path=hayabusa_path, evtx_dir=evtx_dir)

    # An interrupt leaves no renamed leftovers and the original table survives
    assert "records_rebuild_src" not in _table_names(db_path)
    assert _column_names(db_path, "records") == list(_PRE_CHANGE_EVENT_TIMELINE_COLUMNS)
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT count(*) FROM records").fetchone()[0] == 1


def test_hayabusa_runner_rejects_disk_image_for_now(tmp_path: Path) -> None:
    hayabusa_path = tmp_path / "hayabusa.exe"
    hayabusa_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)

    context = RunContext(
        host_id="host-1",
        artifact_id="disk-001",
        artifact_type=ArtifactType.DISK_IMAGE,
        capability="event_timeline",
        output_dir=tmp_path / "out",
    )

    runner = HayabusaRunner()
    with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
        runner.run(context=context, tool_path=hayabusa_path, artifact_path=evtx_dir)


def _event_timeline_context(tmp_path: Path) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )


def _run_with_hayabusa_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: str) -> list[dict[str, object]]:
    """Run the capability over `payload` as if Hayabusa had written it, and read it back."""
    hayabusa_path = tmp_path / "hayabusa.exe"
    hayabusa_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)

    def _fake_hayabusa_run(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = (hayabusa_path, evtx_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, payload, encoding="utf-8")

    monkeypatch.setattr("atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir", _fake_hayabusa_run)

    normalized_path = HayabusaRunner().run_from_evtx_dir(
        context=_event_timeline_context(tmp_path),
        hayabusa_path=hayabusa_path,
        evtx_dir=evtx_dir,
    )
    return _read_records_from_db(normalized_path)


def test_run_hayabusa_on_evtx_dir_disables_abbreviations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without -b, Channel is abbreviated and cannot meet evtx_dump's rows (ADR-0017)."""
    hayabusa_path = tmp_path / "hayabusa.exe"
    hayabusa_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(parents=True)
    output_path = tmp_path / "out" / "hayabusa_timeline.jsonl"

    def _fake_hayabusa(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        assert "-b" in command
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("", encoding="utf-8")
        return 0, "", ""

    patch_tool_launch(monkeypatch, _fake_hayabusa)

    run_hayabusa_on_evtx_dir(hayabusa_path=hayabusa_path, evtx_dir=evtx_dir, output_path=output_path)


def test_hayabusa_event_timeline_maps_both_level_spellings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """med and crit used to reach the store as unknown, colliding with evtx_dump's rows.

    Hayabusa abbreviates the severity without -b and writes Sigma's own words with it,
    so both spellings have to land on the stored vocabulary.
    """
    #: (Level as Hayabusa emits it, level as the capability stores it)
    spellings = (
        ("crit", "critical"),
        ("med", "medium"),
        ("info", "info"),
        ("critical", "critical"),
        ("medium", "medium"),
        ("informational", "info"),
        ("high", "high"),
        ("low", "low"),
        # Outside the table: no rule severity was observed.
        ("emergency", "unknown"),
    )
    payload = "".join(f"{hayabusa_event(index, emitted)}\n" for index, (emitted, _) in enumerate(spellings))

    records = _run_with_hayabusa_output(tmp_path, monkeypatch, payload)

    stored_by_record_id = {record["record_id"]: record["level"] for record in records}
    assert stored_by_record_id == {index: stored for index, (_, stored) in enumerate(spellings)}


def test_hayabusa_event_timeline_keeps_the_full_channel_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """channel is part of the UNIQUE key, so it has to be the name evtx_dump stores."""
    channel = "Microsoft-Windows-TerminalServices-RDPClient/Operational"

    records = _run_with_hayabusa_output(tmp_path, monkeypatch, f"{hayabusa_event(3996, 'informational', channel)}\n")

    assert [record["channel"] for record in records] == [channel]


def test_current_rules_digest_matches_read_rules_commit(tmp_path: Path) -> None:
    """HayabusaRunner.current_rules_digest reads the same commit beside the executable (ADR-0130)."""
    tool_path = tmp_path / "hayabusa"
    rules_dir = tool_path.parent / "rules"
    git_dir = rules_dir / ".git"
    git_dir.mkdir(parents=True)
    commit = "0123456789abcdef0123456789abcdef01234567"
    (git_dir / "HEAD").write_text(commit, encoding="utf-8")

    assert HayabusaRunner.current_rules_digest(tool_path=tool_path, runner_config=None) == commit


def test_current_rules_digest_is_none_without_a_git_checkout(tmp_path: Path) -> None:
    """No ``.git`` beside the executable means the current value cannot be determined (ADR-0130)."""
    tool_path = tmp_path / "hayabusa"
    (tool_path.parent / "rules").mkdir(parents=True)

    assert HayabusaRunner.current_rules_digest(tool_path=tool_path, runner_config=None) is None


def _context(tmp_path: Path) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="evtx-001",
        artifact_type=ArtifactType.EVTX_DIR,
        capability="event_timeline",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )


def _fake_hayabusa_with_error_log(launches: list[dict[str, object]], evtx_dir: Path, log_lines: list[str]):
    """A Hayabusa stand-in that, like the tool, writes its error log under the working directory it was started in."""

    def _fake_hayabusa(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        cwd = launches[-1]["cwd"]
        assert isinstance(cwd, Path)
        output_path = Path(command[command.index("-o") + 1])
        write_verbose(
            output_path,
            evtx_dir,
            '{"Timestamp":"2026-03-31T23:13:04.893666Z","RuleTitle":"Rule A","Level":"info","Computer":"h1","Channel":"Security","EventID":1}\n',
            encoding="utf-8",
        )
        if log_lines:
            (cwd / "logs").mkdir(exist_ok=True)
            (cwd / "logs" / "errorlog-20261113_120256.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8")
        return 0, "", ""

    return _fake_hayabusa


def _run_runner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    log_lines: list[str],
    evtx_files: tuple[str, ...] = (),
) -> tuple[RunContext, list[dict[str, object]]]:
    hayabusa_path = tmp_path / "hayabusa.exe"
    hayabusa_path.write_text("", encoding="utf-8")
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    for name in evtx_files:
        (evtx_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (evtx_dir / name).write_bytes(b"")

    def _fake_hayabusa(command: list[str], stdout: object) -> tuple[int, str, str]:
        return _fake_hayabusa_with_error_log(launches, evtx_dir, log_lines)(command, stdout)

    launches = patch_tool_launch(monkeypatch, _fake_hayabusa)
    context = _context(tmp_path)
    HayabusaRunner().run_from_evtx_dir(context=context, hayabusa_path=hayabusa_path, evtx_dir=evtx_dir)
    return context, launches


def test_hayabusa_runs_in_its_raw_directory_and_keeps_the_error_log_there(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HBL-003: the error log lands under raw/hayabusa, not in the process's working directory."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    raw_dir = tmp_path / "out" / "event_timeline" / "raw" / "hayabusa"

    context, _ = _run_runner(tmp_path, monkeypatch, ["Failed to open evtx file: x"])

    assert (raw_dir / "logs" / "errorlog-20261113_120256.log").is_file()
    assert not (elsewhere / "logs").exists()
    assert context.output_dir == tmp_path / "out"


def test_hayabusa_launch_uses_absolute_paths_and_raw_directory_as_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HBL-003: with a relative configuration the tool still finds its executable, input and output from the new cwd."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "hayabusa.exe").write_text("", encoding="utf-8")
    (tmp_path / "evtx").mkdir()
    commands: list[list[str]] = []

    def _record(command: list[str], stdout: object) -> tuple[int, str, str]:
        _ = stdout
        commands.append(command)
        Path(command[command.index("-o") + 1]).write_text("", encoding="utf-8")
        return 0, "", ""

    launches = patch_tool_launch(monkeypatch, _record)
    run_hayabusa_on_evtx_dir(hayabusa_path=Path("hayabusa.exe"), evtx_dir=Path("evtx"), output_path=Path("out/raw/hayabusa/hayabusa_timeline.jsonl"))

    command = commands[0]
    assert Path(command[0]).is_absolute()
    assert command[command.index("-d") + 1] == str(tmp_path / "evtx")
    assert command[command.index("-o") + 1] == str(tmp_path / "out/raw/hayabusa/hayabusa_timeline.jsonl")
    assert launches[0]["cwd"] == Path("out/raw/hayabusa")
    assert "-Q" not in command


def test_hayabusa_reports_each_unreadable_evtx_file_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HBL-001, HBL-002: one warning per file, named by its path in the artifact; other log lines are not reported."""
    evtx_dir = tmp_path / "evtx"
    log_lines = [
        f"user input: {tmp_path / 'hayabusa.exe'} dfir-timeline",
        f"Failed to open evtx file: {evtx_dir / 'Security.evtx'}",
        f"Failed to open evtx file: {evtx_dir / 'sub' / 'System.evtx'}",
        f"Failed to open evtx file: {evtx_dir / 'Security.evtx'}",
        "Failed to open evtx file: /elsewhere/Other.evtx",
        "some other diagnostic",
    ]

    context, _ = _run_runner(tmp_path, monkeypatch, log_lines, evtx_files=("Security.evtx", "sub/System.evtx"))

    source = "atoami.runners.evtx.hayabusa.HayabusaRunner"
    prefix = f"W_EVTX_FILE_UNREADABLE: capability=event_timeline source={source} file="
    # A path that is no file of the input (/elsewhere/Other.evtx) is not a report (ADR-0242).
    assert [w for w in context.warnings if w.startswith("W_EVTX_FILE_UNREADABLE")] == [
        f"{prefix}Security.evtx",
        f"{prefix}sub/System.evtx",
    ]


def _error_log(raw_dir: Path, text: str) -> None:
    (raw_dir / "logs").mkdir(parents=True)
    (raw_dir / "logs" / "errorlog-20261206_010101.log").write_text(text, encoding="utf-8", newline="")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names cannot hold a line break, a CR or a colon")
def test_a_forged_failed_to_open_line_in_a_file_name_is_not_a_report(tmp_path: Path) -> None:
    """KPL-003: a name with a line break and a line of the log's form names no file of the input."""
    evtx_dir = tmp_path / "evtx"
    forged = "x\nFailed to open evtx file: C:\\forged\\Security.evtx\ny.evtx"
    for name in (forged, "real.evtx"):
        (evtx_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (evtx_dir / name).write_bytes(b"")
    raw_dir = tmp_path / "raw"
    # Hayabusa writes the path as it is, line breaks included.
    _error_log(raw_dir, f"Failed to open evtx file: {evtx_dir / forged}\nFailed to open evtx file: {evtx_dir / 'real.evtx'}\n")

    assert unreadable_evtx_files(raw_dir, evtx_dir) == [forged, "real.evtx"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names cannot hold a line break, a CR or a colon")
def test_a_short_name_and_a_longer_name_that_continues_it_are_told_apart(tmp_path: Path) -> None:
    """KPL-003: ``s.evtx`` (readable) is not reported for the unreadable ``s.evtx`` + line break + more."""
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    long_name = "s.evtx\nvariant.evtx"
    for name in ("s.evtx", long_name):
        (evtx_dir / name).write_bytes(b"")
    raw_dir = tmp_path / "raw"
    _error_log(raw_dir, f"Failed to open evtx file: {evtx_dir / long_name}\n")

    assert unreadable_evtx_files(raw_dir, evtx_dir) == [long_name]


def test_a_failed_line_naming_a_file_outside_the_input_is_not_a_report(tmp_path: Path) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "a.evtx").write_bytes(b"")
    raw_dir = tmp_path / "raw"
    _error_log(raw_dir, "Failed to open evtx file: /elsewhere/Other.evtx\nFailed to open evtx file: " + str(evtx_dir / "a.evtx") + "\n")

    assert unreadable_evtx_files(raw_dir, evtx_dir) == ["a.evtx"]


def test_hayabusa_without_an_error_log_records_no_unreadable_file_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HBL-002: no log, no warning."""
    context, _ = _run_runner(tmp_path, monkeypatch, [])

    assert not [w for w in context.warnings if w.startswith("W_EVTX_FILE_UNREADABLE")]


def test_hayabusa_raw_output_is_declared_as_its_directory_and_its_timeline() -> None:
    """HBL-006: cleanup covers logs/ through the directory; the completion check still requires the timeline."""
    from atoami.runners.catalog import RUNNER_DISPATCH_TABLE

    spec = RUNNER_DISPATCH_TABLE["atoami.runners.evtx.hayabusa.HayabusaRunner"]
    assert spec.raw_output_paths == ("raw/hayabusa", "raw/hayabusa/hayabusa_timeline.jsonl")


def test_a_rerun_does_not_keep_the_previous_error_log(tmp_path: Path) -> None:
    """HBL-005: the cleanup before a run removes logs/ with the timeline, so an old log cannot be reported again."""
    from atoami.core.scheduler import _cleanup_runner_outputs_before_execution
    from atoami.runners.catalog import RUNNER_DISPATCH_TABLE

    context = _context(tmp_path)
    old_log = BaseRunner.raw_dir(context, "hayabusa") / "logs" / "errorlog-20261112_010101.log"
    old_log.parent.mkdir()
    old_log.write_text("Failed to open evtx file: /old/Security.evtx\n", encoding="utf-8")
    spec = RUNNER_DISPATCH_TABLE["atoami.runners.evtx.hayabusa.HayabusaRunner"]

    _cleanup_runner_outputs_before_execution(context=context, raw_output_paths=list(spec.raw_output_paths))

    assert not old_log.exists()
    assert unreadable_evtx_files(tmp_path / "out" / "event_timeline" / "raw" / "hayabusa", tmp_path) == []


@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names cannot hold a line break, a CR or a colon")
def test_a_carriage_return_in_a_file_name_is_kept_when_the_error_log_is_read(tmp_path: Path) -> None:
    """KPL-003: reading the log as text would turn the CR of the name into a line end, and the real report would be lost."""
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    name = "a\rb.evtx"
    (evtx_dir / name).write_bytes(b"")
    raw_dir = tmp_path / "raw"
    _error_log(raw_dir, f"Failed to open evtx file: {evtx_dir / name}\n")

    assert unreadable_evtx_files(raw_dir, evtx_dir) == [name]
