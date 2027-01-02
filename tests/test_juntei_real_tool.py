# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pinned Juntei itself over small files written here: the fields it writes and the number of rows.

Skipped where the tool is not installed. A new version that renames or drops a field, or reads less, fails here.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from atoami.runners.base import RunContext
from atoami.runners.juntei.juntei import DefenderLogsRunner, PcaRunner, PowerShellHistoryRunner, ScheduledTasksRunner, WebAccessLogsRunner
from atoami.runners.juntei.outlook import OutlookAttachmentsRunner, OutlookItemsRunner
from atoami.vocabulary import ArtifactType
from tests.msg_files import msg_file

_ROOT = Path(__file__).resolve().parents[1]
_VERSION = yaml.safe_load((_ROOT / "config/setup-tools.lock.yaml").read_text(encoding="utf-8"))["tools"]["juntei"]["linux-x86_64"]["version"]
_TOOL = _ROOT / "tools" / "juntei" / _VERSION / "juntei"

pytestmark = pytest.mark.skipif(not _TOOL.is_file(), reason=f"juntei {_VERSION} is not installed")

_TASK = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Date>2026-01-02T03:04:05+09:00</Date><URI>\\sample</URI></RegistrationInfo>
  <Principals><Principal id="Author"><UserId>S-1-5-18</UserId></Principal></Principals>
  <Actions Context="Author">
    <Exec><Command>C:\\a.exe</Command><Arguments>-x</Arguments></Exec>
    <Exec><Command>C:\\b.exe</Command></Exec>
  </Actions>
</Task>
"""
_MPLOG = (
    "2026-01-02T03:04:05.000Z [ProcessExclusion] C:\\sample\\b.exe -> \\Device\\HarddiskVolume3\\sample\\b.exe\r\n"
    "2026-01-02T03:04:06.000Z DETECTIONEVENT MPSOURCE_REALTIME Trojan:Win32/Sample file:C:\\sample\\a.exe\r\n"
)


def _run(tmp_path: Path, runner: Any, artifact_type: ArtifactType, capability: str, files: dict[str, str]) -> list[dict[str, Any]]:  # noqa: ANN401
    artifact = tmp_path / "artifact"
    for name, text in files.items():
        (artifact / name).parent.mkdir(parents=True, exist_ok=True)
        (artifact / name).write_bytes(text.encode("utf-16" if text.startswith("<?xml") or "MPLog" in name else "utf-8"))
    context = RunContext(host_id="host-1", artifact_id="a-001", artifact_type=artifact_type, capability=capability, output_dir=tmp_path / "out")
    db_path = runner.run(context=context, tool_path=_TOOL, artifact_path=artifact)
    # A field this runner does not know, or a file the tool wrote nothing for, would show here.
    assert context.warnings == []
    json_path = tmp_path / "readback.json"
    runner.export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    return json.loads(json_path.read_text(encoding="utf-8"))


def test_scheduled_task(tmp_path: Path) -> None:
    rows = _run(tmp_path, ScheduledTasksRunner(), ArtifactType.SCHEDULED_TASKS_DIR, "scheduled_tasks", {"Windows/System32/Tasks/sample": _TASK})

    assert [(row["command"], row["action_index"], row["timestamp"]) for row in rows] == [
        ("C:\\a.exe", 0, "2026-01-01T18:04:05.000000Z"),
        ("C:\\b.exe", 1, "2026-01-01T18:04:05.000000Z"),
    ]


def test_defender_log(tmp_path: Path) -> None:
    rows = _run(tmp_path, DefenderLogsRunner(), ArtifactType.DEFENDER_LOG_DIR, "defender_log_entries", {"MPLog-20260102-030405.log": _MPLOG})

    assert [(row["line"], row["timestamp"]) for row in rows] == [
        (1, "2026-01-02T03:04:05.000000Z"),
        (2, "2026-01-02T03:04:06.000000Z"),
    ]


def test_powershell_history(tmp_path: Path) -> None:
    name = "Users/alice/AppData/Roaming/Microsoft/Windows/PowerShell/PSReadLine/ConsoleHost_history.txt"

    rows = _run(tmp_path, PowerShellHistoryRunner(), ArtifactType.POWERSHELL_HISTORY_DIR, "powershell_history", {name: "whoami\nif (1) {`\n}\n"})

    assert [(row["line_number"], row["entry_start_line"], row["user"]) for row in rows] == [(1, 1, "alice"), (2, 2, "alice"), (3, 2, "alice")]


def test_a_log_without_a_supported_entry(tmp_path: Path) -> None:
    """The tool's exit 1 and message for "no record", which the runner turns into a warning."""
    artifact = tmp_path / "artifact"
    artifact.mkdir()
    (artifact / "MPLog-20260102-030405.log").write_text("hello\n", encoding="utf-8")
    context = RunContext(
        host_id="host-1",
        artifact_id="a-001",
        artifact_type=ArtifactType.DEFENDER_LOG_DIR,
        capability="defender_log_entries",
        output_dir=tmp_path / "out",
    )

    DefenderLogsRunner().run(context=context, tool_path=_TOOL, artifact_path=artifact)

    assert [warning.split(":")[0] for warning in context.warnings] == ["W_JUNTEI_NO_RECORDS"]


_IIS = "#Software: Microsoft Internet Information Services 10.0\n#Fields: date time c-ip cs-method cs-uri-stem sc-status\n"
_REQUEST = "2026-01-02 03:04:05 192.0.2.1 GET /a 200\n"


def test_web_logs_plain_and_compressed_and_the_lines_left_out(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact"
    artifact.mkdir()
    (artifact / "u_ex1.log").write_text(_IIS + _REQUEST, encoding="utf-8")
    (artifact / "u_ex1.log.gz").write_bytes(gzip.compress((_IIS + _REQUEST.replace("/a", "/b")).encode()))
    (artifact / "u_ex2.log").write_text("before the header\n" + _IIS + _REQUEST, encoding="utf-8")
    (artifact / "u_ex3.log").write_text(_IIS + _REQUEST, encoding="utf-16")
    (artifact / "u_ex4.log.gz").write_bytes(b"not gzip")
    context = RunContext(
        host_id="host-1", artifact_id="a-001", artifact_type=ArtifactType.WEB_LOG_DIR, capability="web_access_logs", output_dir=tmp_path / "out"
    )
    runner = WebAccessLogsRunner()

    db_path = runner.run(context=context, tool_path=_TOOL, artifact_path=artifact)
    runner.export_db_to_json(db_path=db_path, json_path=tmp_path / "rows.json", capability="web_access_logs")
    rows = json.loads((tmp_path / "rows.json").read_text(encoding="utf-8"))

    assert sorted((row["source_file"], row["uri_stem"], row["status"], row["timestamp"]) for row in rows) == [
        ("u_ex1.log", "/a", 200, "2026-01-02T03:04:05.000000Z"),
        ("u_ex1.log.gz", "/b", 200, "2026-01-02T03:04:05.000000Z"),
        ("u_ex2.log", "/a", 200, "2026-01-02T03:04:05.000000Z"),
    ]
    codes = sorted({warning.split(":")[0] for warning in context.warnings})
    assert codes == ["W_JUNTEI_NO_RECORDS", "W_WEB_LOG_ROWS_SKIPPED", "W_WEB_LOG_UNREADABLE"]
    assert not (context.output_dir / "raw" / "juntei" / "_tmp").exists()


@pytest.mark.parametrize(
    "wording",
    [
        "dirty shutdown",
        "log replay refused",
        "Not read as a",
        "WAL ignored",
        "no gatherer database",
        "This database uses WAL mode",
        "from the first checksum or salt mismatch",
        "more messages were not printed",
        "Databases read",
        "Windows Timeline databases",
        "Windows Search indexes",
        "Could not write",
        "Could not read",
        "no -wal file beside it",
        "could not read its -wal file (read without it)",
    ],
)
def test_the_wording_the_runners_read_is_still_in_the_tool(wording: str) -> None:
    # A damaged ESE index cannot be written here, so the notices are looked for in the program itself.
    assert wording.encode() in _TOOL.read_bytes()


def test_pca_logs(tmp_path: Path) -> None:
    """``PcaAppLaunchDic.txt`` with CRLF and LF, the UTF-16 ``PcaGeneralDb``, a line without a time and an empty file."""
    artifact = tmp_path / "artifact"
    artifact.mkdir()
    (artifact / "PcaAppLaunchDic.txt").write_bytes(b"C:\\a.exe|2024-03-05 09:12:44.120\r\nC:\\b.exe|2024-03-05 09:15:02.007\nC:\\c.exe\n")
    general = "2024-03-05 09:44:03.218|2|\\tools\\d.exe|d|vendor|1.0|0006aa|Abnormal process exit with code 0x1\r\n"
    (artifact / "PcaGeneralDb0.txt").write_bytes(general.encode("utf-16-le"))
    (artifact / "PcaGeneralDb1.txt").write_bytes(b"")
    context = RunContext(
        host_id="host-1", artifact_id="a-001", artifact_type=ArtifactType.PCA_DIR, capability="pca_entries", output_dir=tmp_path / "out"
    )

    db_path = PcaRunner().run(context=context, tool_path=_TOOL, artifact_path=artifact)

    PcaRunner().export_db_to_json(db_path=db_path, json_path=tmp_path / "readback.json", capability="pca_entries")
    rows = json.loads((tmp_path / "readback.json").read_text(encoding="utf-8"))
    assert [(row["event_type"], row["path"], row["timestamp"]) for row in rows] == [
        ("LastLaunch", "C:\\a.exe", "2024-03-05T09:12:44.120000Z"),
        ("LastLaunch", "C:\\b.exe", "2024-03-05T09:15:02.007000Z"),
        ("LastLaunch", "C:\\c.exe", None),
        ("AbnormalExit", "\\tools\\d.exe", "2024-03-05T09:44:03.218000Z"),
    ]
    assert rows[3]["message"] == "Abnormal process exit with code 0x1"
    assert rows[3]["exit_code"] == "0x1"
    # No W_JUNTEI_UNKNOWN_FIELDS: the runner declares every field this version writes.
    assert sorted(warning.split(":")[0] for warning in context.warnings) == ["W_JUNTEI_NO_RECORDS", "W_JUNTEI_PROBLEMS"]


def _outlook(tmp_path: Path, runner: Any, capability: str, artifact: Path) -> tuple[list[dict[str, Any]], list[str]]:  # noqa: ANN401
    context = RunContext(
        host_id="host-1", artifact_id="a-001", artifact_type=ArtifactType.OUTLOOK_DIR, capability=capability, output_dir=tmp_path / "out"
    )
    db_path = runner.run(context=context, tool_path=_TOOL, artifact_path=artifact)
    json_path = tmp_path / f"{capability}.json"
    runner.export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    return json.loads(json_path.read_text(encoding="utf-8")), context.warnings


def test_outlook_items_and_attachments(tmp_path: Path) -> None:
    """A made-up message with each recipient type and two attachments, and an appointment for the table of its own."""
    artifact = tmp_path / "artifact"
    (artifact / "user").mkdir(parents=True)
    message = msg_file(
        sent=datetime(2024, 3, 5, 9, 12, 44, tzinfo=UTC),
        body="word " * 100,
        recipients=((1, "To Person", "to@example.com"), (2, "Cc Person", "cc@example.com"), (3, "Bcc Person", "bcc@example.com")),
        attachments=(("a.txt", b"alpha"), ("big.bin", b"B" * 6000)),
    )
    (artifact / "user" / "mail.msg").write_bytes(message)
    (artifact / "user" / "meeting.msg").write_bytes(msg_file(message_class="IPM.Appointment", subject="meeting"))

    rows, warnings = _outlook(tmp_path, OutlookItemsRunner(), "outlook_items", artifact)
    # No W_JUNTEI_UNKNOWN_FIELDS: the runner declares every field this version writes.
    assert warnings == []
    mail = {row["time_kind"]: row for row in rows if row["source_file"] == "user/mail.msg"}
    assert sorted(mail) == ["creation_time", "submit_time"]
    row = mail["submit_time"]
    assert row["timestamp"] == "2024-03-05T09:12:44.000000Z"
    assert (row["subject"], row["sender_address"], row["attachment_count"]) == ("synthetic subject", "sender@example.com", 2)
    assert (row["to"], row["cc"], row["bcc"]) == (
        "To Person <to@example.com>",
        "Cc Person <cc@example.com>",
        "Bcc Person <bcc@example.com>",
    )
    assert row["body_preview"] == ("word " * 100)[:256]
    [meeting] = [row for row in rows if row["source_file"] == "user/meeting.msg"]
    assert meeting["details"]["calendar"]

    rows, warnings = _outlook(tmp_path, OutlookAttachmentsRunner(), "outlook_attachments", artifact)
    assert warnings == []
    assert [(row["filename"], row["size"], row["sha256"]) for row in rows] == [
        ("a.txt", 5, hashlib.sha256(b"alpha").hexdigest()),
        ("big.bin", 6000, hashlib.sha256(b"B" * 6000).hexdigest()),
    ]


def test_outlook_files_that_cannot_be_read(tmp_path: Path) -> None:
    """A truncated store and a file of another content: a warning beside a readable file, a failed task without one."""
    artifact = tmp_path / "artifact"
    artifact.mkdir()
    (artifact / "truncated.pst").write_bytes(b"!BDN cut short")
    (artifact / "other.pst").write_bytes(b"not a store")

    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED"):
        _outlook(tmp_path, OutlookItemsRunner(), "outlook_items", artifact)

    (artifact / "mail.msg").write_bytes(msg_file())
    rows, warnings = _outlook(tmp_path, OutlookItemsRunner(), "outlook_items", artifact)
    assert {row["source_file"] for row in rows} == {"mail.msg"}
    [warning] = warnings
    assert warning.startswith("W_JUNTEI_FILE_UNREADABLE")
    assert "count=2 " in warning
