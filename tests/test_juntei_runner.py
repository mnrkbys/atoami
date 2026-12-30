# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Juntei runners (docs/design/10-normalized-schema.md 10.13), with the external program replaced by a fake.

The fake writes JSON Lines in the shape Juntei 1.5.1 writes them.
"""

from __future__ import annotations

import errno
import gzip
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from atoami.core.failure import is_disk_full
from atoami.mcp.query_profile import field_types
from atoami.runners.base import RunContext
from atoami.runners.juntei import juntei
from atoami.runners.juntei.juntei import (
    ActivityTimelineRunner,
    DefenderLogsRunner,
    PowerShellHistoryRunner,
    ScheduledTasksRunner,
    SearchIndexRunner,
    WebAccessLogsRunner,
)
from atoami.vocabulary import ArtifactType


def _context(tmp_path: Path, artifact_type: ArtifactType, capability: str) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id=f"{artifact_type.value}-001",
        artifact_type=artifact_type,
        capability=capability,
        output_dir=tmp_path / "out",
    )


def _fake(monkeypatch: pytest.MonkeyPatch, runner: type, records: list[dict[str, Any]]) -> list[list[str]]:
    calls: list[list[str]] = []
    records = [dict.fromkeys(runner.fields) | {"Problems": []} | record for record in records]

    def run_tool(command: list[str], *, tool_name: str, accepted_exit_codes: tuple[int, ...]) -> subprocess.CompletedProcess[str]:
        assert (tool_name, accepted_exit_codes) == ("juntei", (0, 1))
        calls.append(command)
        Path(command[command.index("-o") + 1]).write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(juntei, "run_tool", run_tool)
    return calls


def _run(tmp_path: Path, runner: Any, context: RunContext, artifact: Path) -> list[dict[str, Any]]:  # noqa: ANN401 -- any of the three runners
    tool = tmp_path / "juntei"
    tool.write_bytes(b"")
    db_path = runner.run(context=context, tool_path=tool, artifact_path=artifact)
    json_path = tmp_path / "readback.json"
    runner.export_db_to_json(db_path=db_path, json_path=json_path, capability=context.capability)
    return json.loads(json_path.read_text(encoding="utf-8"))


def _files(tmp_path: Path, *names: str) -> Path:
    artifact = tmp_path / "artifact"
    for name in names:
        (artifact / name).parent.mkdir(parents=True, exist_ok=True)
        (artifact / name).write_bytes(b"x")
    return artifact


def test_task_times_without_a_zone_get_no_event(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = {"ActionIndex": 0, "Enabled": True, "COM-ClassID": None, "Triggers": [], "UnknownXML": [], "Problems": []}
    records = [
        base | {"TaskName": "\\zoned", "RegistrationDate": "2005-06-23T13:48:00-08:00", "SourceFile": "Tasks/zoned", "TaskData": "d"},
        base | {"TaskName": "\\local", "RegistrationDate": "2010-09-30T14:53:37.9516706", "SourceFile": "Tasks/local"},
        base | {"TaskName": "\\broken", "ActionIndex": None, "SourceFile": "Tasks/broken", "Problems": ["not well-formed"]},
    ]
    calls = _fake(monkeypatch, ScheduledTasksRunner, records)
    artifact = _files(tmp_path, "Tasks/zoned", "Tasks/local", "Tasks/broken", "Tasks/silent")
    context = _context(tmp_path, ArtifactType.SCHEDULED_TASKS_DIR, "scheduled_tasks")

    rows = _run(tmp_path, ScheduledTasksRunner(), context, artifact)

    assert calls[0][1:5] == ["parse-file", "scheduled-tasks", "-d", str(artifact)]
    by_name = {row["task_name"]: row for row in rows}
    assert by_name["\\zoned"]["timestamp"] == "2005-06-23T21:48:00.000000Z"
    assert by_name["\\zoned"]["time_kind"] == "registration_date"
    assert by_name["\\local"].get("timestamp") is None
    assert by_name["\\local"]["registration_date"] == "2010-09-30T14:53:37.9516706"
    assert by_name["\\broken"]["action_index"] is None
    # Structured values come back as JSON values, not as quoted text.
    assert by_name["\\broken"]["problems"] == ["not well-formed"]
    assert {field_types("scheduled_tasks")[name] for name in ("triggers", "problems")} == {"json"}
    assert field_types("defender_log_entries")["entry_details"] == "json"
    assert {row["action"] for row in rows} == {None}
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_JUNTEI_PROBLEMS", "W_JUNTEI_NO_RECORDS"]
    assert "first=Tasks/silent" in context.warnings[1]


def test_defender_times_of_unknown_zone_stay_as_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = {"SourceFile": "MPLog-1.log", "Action": "quarantine", "Details": {"Id": "1"}, "ProcessID": 4, "SHA256": None, "Problems": []}
    records = [
        base | {"Time": "2020-09-18T21:42:40.805Z", "TimeZone": "UTC", "Line": 1},
        base | {"Time": "2020-09-17 22:42:00", "TimeZone": "Unknown", "Line": 193},
    ]
    _fake(monkeypatch, DefenderLogsRunner, records)
    context = _context(tmp_path, ArtifactType.DEFENDER_LOG_DIR, "defender_log_entries")

    rows = _run(tmp_path, DefenderLogsRunner(), context, _files(tmp_path, "MPLog-1.log", "other.bin"))

    assert [row["timestamp"] for row in rows] == ["2020-09-18T21:42:40.805000Z", None]
    assert rows[1]["time"] == "2020-09-17 22:42:00"
    assert rows[0]["defender_action"] == "quarantine"
    assert rows[0]["entry_details"] == {"Id": "1"}
    assert rows[0]["process_id"] == 4
    assert [row["row_index"] for row in rows] == [0, 1]
    assert context.warnings == []


def test_history_has_no_time_and_keeps_repeated_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    name = "Users/a/PSReadLine/ConsoleHost_history.txt"
    record = {"SourceFile": name, "User": "a", "Command": "whoami", "FileLastWriteTime": "2026-12-29T05:39:01Z", "FileSize": 7, "Problems": []}
    _fake(monkeypatch, PowerShellHistoryRunner, [record | {"LineNumber": 1}, record | {"LineNumber": 2}])
    context = _context(tmp_path, ArtifactType.POWERSHELL_HISTORY_DIR, "powershell_history")

    rows = _run(tmp_path, PowerShellHistoryRunner(), context, _files(tmp_path, name))

    assert [row["command"] for row in rows] == ["whoami", "whoami"]
    assert {row["timestamp"] for row in rows} == {None}
    assert "2026-12-29" not in json.dumps(rows)


def test_nothing_to_read_does_not_launch_the_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Juntei exits 1 when it finds no file of its kind.
    calls = _fake(monkeypatch, PowerShellHistoryRunner, [])
    context = _context(tmp_path, ArtifactType.POWERSHELL_HISTORY_DIR, "powershell_history")

    rows = _run(tmp_path, PowerShellHistoryRunner(), context, _files(tmp_path, "readme.md"))

    assert rows == []
    assert calls == []


def test_a_field_that_is_gone_fails_and_a_new_one_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake(monkeypatch, DefenderLogsRunner, [{"SourceFile": "MPLog-1.log", "Line": 1, "NewThing": "v"}])
    context = _context(tmp_path, ArtifactType.DEFENDER_LOG_DIR, "defender_log_entries")
    artifact = _files(tmp_path, "MPLog-1.log")

    rows = _run(tmp_path, DefenderLogsRunner(), context, artifact)

    assert rows[0]["details"] == {"NewThing": "v"}
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_JUNTEI_UNKNOWN_FIELDS"]

    def without_time(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        Path(command[command.index("-o") + 1]).write_text('{"SourceFile": "MPLog-1.log"}\n', encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(juntei, "run_tool", without_time)
    with pytest.raises(RuntimeError, match="E_TOOL_OUTPUT_INVALID.*Time"):
        _run(tmp_path, DefenderLogsRunner(), context, artifact)
    assert len(calls) == 1


@pytest.mark.parametrize("zone", ["Unknown", "Local", None])
def test_a_defender_time_gets_no_timestamp_unless_its_zone_is_utc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, zone: str | None) -> None:
    _fake(monkeypatch, DefenderLogsRunner, [{"SourceFile": "MPLog-1.log", "Time": "2026-01-02T03:04:05+09:00", "TimeZone": zone}])
    context = _context(tmp_path, ArtifactType.DEFENDER_LOG_DIR, "defender_log_entries")

    rows = _run(tmp_path, DefenderLogsRunner(), context, _files(tmp_path, "MPLog-1.log"))

    assert (rows[0]["timestamp"], rows[0]["time"]) == (None, "2026-01-02T03:04:05+09:00")


def test_exit_1_is_no_record_only_with_the_tools_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    printed = ["No supported Defender log entries were found\n"]

    def exit_1(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, printed[0], "")

    monkeypatch.setattr(juntei, "run_tool", exit_1)
    context = _context(tmp_path, ArtifactType.DEFENDER_LOG_DIR, "defender_log_entries")
    artifact = _files(tmp_path, "MPLog-1.log")

    assert _run(tmp_path, DefenderLogsRunner(), context, artifact) == []
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_JUNTEI_NO_RECORDS"]
    printed[0] = "The directory does not exist\n"
    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED"):
        _run(tmp_path, DefenderLogsRunner(), context, artifact)


def _says(monkeypatch: pytest.MonkeyPatch, stdout: str, records: list[dict[str, Any]], runner: type, returncode: int = 0) -> None:
    records = [dict.fromkeys(runner.fields) | {"Problems": []} | record for record in records]

    def run_tool(command: list[str], *, tool_name: str, accepted_exit_codes: tuple[int, ...]) -> subprocess.CompletedProcess[str]:
        assert (tool_name, accepted_exit_codes) == ("juntei", (0, 1))
        Path(command[command.index("-o") + 1]).write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
        return subprocess.CompletedProcess(command, returncode, stdout, "")

    monkeypatch.setattr(juntei, "run_tool", run_tool)


@pytest.mark.parametrize(
    ("line", "code"),
    [
        ("Windows.edb: dirty shutdown: changes still only in the transaction log files are missing", "W_ESE_DATABASE_DIRTY"),
        ("Windows.edb: log replay refused: a page does not match", "W_ESE_DATABASE_DIRTY"),
        ("Windows.edb-wal: missing. This database uses WAL mode.", "W_JUNTEI_DATABASE_INCOMPLETE"),
        ("Windows.edb-wal: ignored 3 of 9 frames", "W_JUNTEI_DATABASE_INCOMPLETE"),
        ("Windows.edb: WAL ignored: magic number 0x1", "W_JUNTEI_DATABASE_INCOMPLETE"),
        ("Windows.edb: no gatherer database (Windows-gather.db) beside it", "W_JUNTEI_DATABASE_INCOMPLETE"),
    ],
)
def test_what_juntei_says_about_a_database_becomes_a_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str, code: str) -> None:
    _says(monkeypatch, f"Parsing\n{line}\n", [{"SourceFile": "Windows.edb", "DocumentID": 1, "IsFolder": False}], SearchIndexRunner)
    context = _context(tmp_path, ArtifactType.WINDOWS_SEARCH_DIR, "search_index_items")

    rows = _run(tmp_path, SearchIndexRunner(), context, _files(tmp_path, "Windows.edb"))

    assert [(row["document_id"], row["is_folder"]) for row in rows] == [(1, False)]
    assert [warning.split(":")[0] for warning in context.warnings] == [code]


def test_reading_none_of_the_timeline_databases_fails_and_one_of_them_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    refused = "Not read as a Windows Timeline database: a/ActivitiesCache.db: not an SQLite database\n"
    none_read = refused + "Databases read: 0\nNot Windows Timeline databases: 1\n"
    _says(monkeypatch, none_read, [], ActivityTimelineRunner, returncode=1)
    context = _context(tmp_path, ArtifactType.ACTIVITY_TIMELINE_DIR, "activity_timeline")
    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED"):
        _run(tmp_path, ActivityTimelineRunner(), context, _files(tmp_path, "a/ActivitiesCache.db"))

    record = {"SourceFile": "b/ActivitiesCache.db", "ID": "g", "StartTime": "2026-01-02T03:04:05Z", "ExpirationTime": "2026-02-01T00:00:00Z"}
    _says(monkeypatch, refused, [record], ActivityTimelineRunner)
    context = _context(tmp_path, ArtifactType.ACTIVITY_TIMELINE_DIR, "activity_timeline")
    rows = _run(tmp_path, ActivityTimelineRunner(), context, _files(tmp_path, "b/ActivitiesCache.db"))

    assert [(row["time_kind"], row["activity_id"]) for row in rows] == [("start_time", "g"), ("expiration_time", "g")]
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_JUNTEI_DATABASE_UNREADABLE"]


def test_task_flags_are_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    record = {"SourceFile": "Tasks/a", "Enabled": True, "Hidden": False, "PathMatchesURI": True}
    _fake(monkeypatch, ScheduledTasksRunner, [record])
    context = _context(tmp_path, ArtifactType.SCHEDULED_TASKS_DIR, "scheduled_tasks")

    [row] = _run(tmp_path, ScheduledTasksRunner(), context, _files(tmp_path, "Tasks/a"))

    assert (row["enabled"], row["hidden"], row["path_matches_uri"]) == (True, False, True)


@pytest.mark.parametrize(
    "stdout",
    [
        "Databases read: 0\nNot Windows Timeline databases: 12\n2 more messages were not printed\nCould not write the records: full\n",
        "Not read as a Windows Timeline database: a/ActivitiesCache.db: broken\n",
    ],
)
def test_exit_1_without_a_complete_answer_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdout: str) -> None:
    _says(monkeypatch, stdout, [], ActivityTimelineRunner, returncode=1)
    context = _context(tmp_path, ArtifactType.ACTIVITY_TIMELINE_DIR, "activity_timeline")

    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED"):
        _run(tmp_path, ActivityTimelineRunner(), context, _files(tmp_path, "a/ActivitiesCache.db"))


def test_no_database_read_fails_although_not_every_file_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stdout = "Databases read: 0\nNot Windows Timeline databases: 2\n1 more messages were not printed\n"
    _says(monkeypatch, stdout, [], ActivityTimelineRunner, returncode=1)
    context = _context(tmp_path, ArtifactType.ACTIVITY_TIMELINE_DIR, "activity_timeline")

    with pytest.raises(RuntimeError, match="read none"):
        _run(tmp_path, ActivityTimelineRunner(), context, _files(tmp_path, "a/ActivitiesCache.db", "b/ActivitiesCache.db"))


def test_a_notice_names_a_database_in_a_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _says(monkeypatch, "a/b: Windows.db-wal: ignored 3 of 9 frames\n", [{"SourceFile": "a/b/Windows.db"}], SearchIndexRunner)
    context = _context(tmp_path, ArtifactType.WINDOWS_SEARCH_DIR, "search_index_items")

    _run(tmp_path, SearchIndexRunner(), context, _files(tmp_path, "a/b/Windows.db"))

    [warning] = context.warnings
    assert warning.startswith("W_JUNTEI_DATABASE_INCOMPLETE")
    assert "a/b/Windows.db" in warning


_IIS_LINE = "2026-01-02 03:04:05 192.0.2.1 GET /a 200"


def _iis(monkeypatch: pytest.MonkeyPatch) -> None:
    """Juntei writing one row for each log line of each ``.log`` file under the folder it is given."""

    def run_tool(command: list[str], *, tool_name: str, accepted_exit_codes: tuple[int, ...]) -> subprocess.CompletedProcess[str]:
        del tool_name, accepted_exit_codes
        folder = Path(command[command.index("-d") + 1])
        output = Path(command[command.index("-o") + 1])
        output.mkdir(parents=True)
        rows = [
            dict.fromkeys(WebAccessLogsRunner.fields - WebAccessLogsRunner.optional)
            | {"SourceFile": path.relative_to(folder).as_posix(), "SourceLine": number}
            for path in sorted(folder.rglob("*.log"))
            for number, _ in enumerate(path.read_bytes().splitlines(), start=1)
        ]
        (output / "IIS-Requests.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(juntei, "run_tool", run_tool)


def _web_logs(tmp_path: Path, files: dict[str, bytes]) -> tuple[RunContext, Path]:
    artifact = tmp_path / "in"
    for name, content in files.items():
        (artifact / name).parent.mkdir(parents=True, exist_ok=True)
        (artifact / name).write_bytes(content)
    return _context(tmp_path, ArtifactType.WEB_LOG_DIR, "web_access_logs"), artifact


def test_a_plain_log_keeps_its_name_beside_a_staged_one_of_the_same_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    line = _IIS_LINE.encode() + b"\n"
    context, artifact = _web_logs(tmp_path, {"0/u_ex1.log": line, "u_ex1.log.gz": gzip.compress(line)})
    _iis(monkeypatch)

    rows = _run(tmp_path, WebAccessLogsRunner(), context, artifact)

    assert sorted((row["source_file"], row["row_index"]) for row in rows) == [("0/u_ex1.log", 0), ("u_ex1.log.gz", 0)]
    assert context.warnings == []


def test_a_broken_rotation_is_warned_about_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, artifact = _web_logs(tmp_path, {"u_ex1.log": _IIS_LINE.encode(), "u_ex2.log.gz": b"not gzip\nat all\n"})
    _iis(monkeypatch)

    _run(tmp_path, WebAccessLogsRunner(), context, artifact)

    assert [warning.split(":")[0] for warning in context.warnings] == ["W_WEB_LOG_UNREADABLE"]


def test_a_full_disk_while_expanding_fails_the_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, artifact = _web_logs(tmp_path, {"u_ex1.log.gz": gzip.compress(_IIS_LINE.encode())})
    _iis(monkeypatch)
    real_open = Path.open

    def full(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- Path.open's own signature
        if "_tmp" in path.parts and mode == "wb":
            raise OSError(errno.ENOSPC, "No space left on device", str(path))
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", full)

    with pytest.raises(Exception) as raised:  # noqa: PT011 -- whatever the runner wraps it in
        _run(tmp_path, WebAccessLogsRunner(), context, artifact)

    assert is_disk_full(raised.value)


@pytest.mark.parametrize(
    "line",
    [
        "a: ActivitiesCache.db: WAL ignored: magic number 0x1",
        "a/ActivitiesCache.db: no -wal file beside it: the database is in WAL mode",
        "a/ActivitiesCache.db: could not read its -wal file (read without it): Permission denied (os error 13)",
    ],
)
def test_a_timeline_wal_notice_becomes_a_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str) -> None:
    summary = "Read with their write-ahead log (-wal): 1\nUncommitted WAL rows: 2\n"
    _says(monkeypatch, f"{line}\n{summary}", [{"SourceFile": "a/ActivitiesCache.db"}], ActivityTimelineRunner)
    context = _context(tmp_path, ArtifactType.ACTIVITY_TIMELINE_DIR, "activity_timeline")

    _run(tmp_path, ActivityTimelineRunner(), context, _files(tmp_path, "a/ActivitiesCache.db"))

    [warning] = context.warnings
    assert warning.startswith("W_JUNTEI_DATABASE_INCOMPLETE")
    assert "a/ActivitiesCache.db" in warning


def test_a_file_that_could_not_be_read_is_warned_about_with_its_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stdout = "Could not read a/ActivitiesCache.db: Permission denied (os error 13)\nDatabases read: 1\nCould not read: 1\n"
    _says(monkeypatch, stdout, [{"SourceFile": "b/ActivitiesCache.db"}], ActivityTimelineRunner)
    context = _context(tmp_path, ArtifactType.ACTIVITY_TIMELINE_DIR, "activity_timeline")

    _run(tmp_path, ActivityTimelineRunner(), context, _files(tmp_path, "a/ActivitiesCache.db", "b/ActivitiesCache.db"))

    [warning] = context.warnings
    assert warning.startswith("W_JUNTEI_DATABASE_UNREADABLE")
    assert "Permission denied" in warning


def test_one_unreadable_search_index_keeps_the_other_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def run_tool(command: list[str], *, tool_name: str, accepted_exit_codes: tuple[int, ...]) -> subprocess.CompletedProcess[str]:
        del tool_name, accepted_exit_codes
        if command[1] == "parse-ese":
            stdout = "Could not read Windows.edb: Permission denied (os error 13)\nDatabases read: 0\nCould not read: 1\n"
            return subprocess.CompletedProcess(command, 1, stdout, "")
        record = dict.fromkeys(SearchIndexRunner.fields) | {"Problems": [], "SourceFile": "Windows.db"}
        Path(command[command.index("-o") + 1]).write_text(json.dumps(record) + "\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(juntei, "run_tool", run_tool)
    context = _context(tmp_path, ArtifactType.WINDOWS_SEARCH_DIR, "search_index_items")

    rows = _run(tmp_path, SearchIndexRunner(), context, _files(tmp_path, "Windows.edb", "Windows.db"))

    assert [row["source_file"] for row in rows] == ["Windows.db"]
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_JUNTEI_DATABASE_UNREADABLE"]


def test_a_diagnostic_names_a_database_whatever_the_case_of_its_extension(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stdout = (
        "a/ActivitiesCache.DB: no -wal file beside it: the database is in WAL mode\n"
        "Could not read b/ActivitiesCache.DB: Permission denied (os error 13)\nDatabases read: 1\nCould not read: 1\n"
    )
    _says(monkeypatch, stdout, [{"SourceFile": "a/ActivitiesCache.DB"}], ActivityTimelineRunner)
    context = _context(tmp_path, ArtifactType.ACTIVITY_TIMELINE_DIR, "activity_timeline")

    _run(tmp_path, ActivityTimelineRunner(), context, _files(tmp_path, "a/ActivitiesCache.DB", "b/ActivitiesCache.DB"))

    incomplete, unreadable = context.warnings
    assert incomplete.endswith("first=a/ActivitiesCache.DB")
    assert unreadable.endswith("first=b/ActivitiesCache.DB")


def test_no_file_is_named_when_juntei_printed_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stdout = "Databases read: 1\nNot Windows Timeline databases: 2\n3 more messages were not printed\n"
    _says(monkeypatch, stdout, [{"SourceFile": "a/ActivitiesCache.db"}], ActivityTimelineRunner)
    context = _context(tmp_path, ArtifactType.ACTIVITY_TIMELINE_DIR, "activity_timeline")

    _run(tmp_path, ActivityTimelineRunner(), context, _files(tmp_path, "a/ActivitiesCache.db"))

    assert [warning.split(":")[0] for warning in context.warnings] == ["W_JUNTEI_DATABASE_UNREADABLE", "W_JUNTEI_DATABASE_INCOMPLETE"]
    assert not any("first=" in warning for warning in context.warnings)
