# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""Remote access tool logs (design 10.22). The logs here are written for the tests, not taken from a tool."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from atoami.runners.base import RunContext
from atoami.runners.juntei.remote_access import W_LOG_UNREAD, RemoteAccessLogsRunner
from atoami.vocabulary import ArtifactType

JUNTEI = Path(__file__).resolve().parent.parent / "tools" / "juntei" / "1.5.1" / "juntei"
needs_juntei = pytest.mark.skipif(not os.access(JUNTEI, os.X_OK), reason="juntei is not installed")

CONNECTION_TRACE = "Incoming     2026-10-01, 09:15    User            123456789    123456789\r\n"
USER_CONFIG = """<?xml version="1.0" encoding="utf-8"?>
<configuration><userSettings><ScreenConnect.ApplicationSettings>
<setting name="Constraints" serializeAs="String"><value>h=relay.example.invalid&amp;p=8041</value></setting>
<setting name="Password" serializeAs="String"><value>do-not-store-this</value></setting>
</ScreenConnect.ApplicationSettings></userSettings></configuration>
"""


@pytest.mark.parametrize(
    ("name", "taken"),
    [
        ("Users/a/AppData/Roaming/AnyDesk/connection_trace.txt", True),
        ("ProgramData/AnyDesk/ad_svc.trace.old", True),
        ("Program Files/TeamViewer/Connections_incoming.txt", True),
        ("other/Connections.txt", False),
        ("Program Files/TeamViewer/Connections_notes.txt", False),
        ("Program Files/TeamViewer/TeamViewer15_Logfile_OLD.log", True),
        ("ProgramData/ScreenConnect Client (0a1b)/settings/user.config", True),
        ("Packages/AgentPackageX/sub/log.txt", False),
        ("Program Files/TeamViewer/TeamViewer15_Logfile.log", True),
        ("Users/a/AppData/Roaming/RustDesk/log/server/x.log", True),
        ("other/x.log", False),
        ("Program Files/ATERA Networks/AteraAgent/Packages/AgentPackageX/log.txt", True),
        ("other/log.txt", False),
        ("ProgramData/ScreenConnect Client (0a1b)/user.config", True),
        ("other/user.config", False),
        ("ProgramData/AnyDesk/service.conf", False),
    ],
)
def test_general_names_need_their_folder(name: str, taken: bool) -> None:
    assert RemoteAccessLogsRunner.is_input(Path("/case") / name) is taken


def _run(tmp_path: Path, files: dict[str, str]) -> tuple[list[dict], RunContext]:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    for name, text in files.items():
        (artifacts / name).parent.mkdir(parents=True, exist_ok=True)
        (artifacts / name).write_text(text, encoding="utf-8", newline="")
    context = RunContext(
        host_id="host-1",
        artifact_id="a-001",
        artifact_type=ArtifactType.REMOTE_ACCESS_DIR,
        capability="remote_access_logs",
        output_dir=tmp_path / "out",
    )
    runner = RemoteAccessLogsRunner()
    records = runner._records(context, tool_path=JUNTEI, artifact_path=artifacts)
    return [runner._row(context, record) for record in records], context


@needs_juntei
def test_a_local_time_stays_text_and_has_no_child(tmp_path: Path) -> None:
    rows, _ = _run(tmp_path, {"ProgramData/AnyDesk/connection_trace.txt": CONNECTION_TRACE})

    assert rows
    row = rows[0]
    assert (row["tool"], row["remote_id"]) == ("AnyDesk", "123456789")
    assert row["time"]
    assert [kind for _, _, kind in row["events"]] == (["time"] if row["time"].endswith("Z") else [])


@needs_juntei
def test_a_secret_of_user_config_is_in_no_row(tmp_path: Path) -> None:
    rows, _ = _run(tmp_path, {"ProgramData/ScreenConnect Client (0a1b)/user.config": USER_CONFIG})

    assert "do-not-store-this" not in str(rows)


@needs_juntei
def test_a_file_that_is_no_log_is_warned_about_and_not_a_failure(tmp_path: Path) -> None:
    rows, context = _run(tmp_path, {"ProgramData/AnyDesk/ad.trace": "not a trace\n"})

    assert rows == []
    assert len(context.warnings) == 1
    assert W_LOG_UNREAD in context.warnings[0]


@needs_juntei
def test_no_log_in_the_folder_is_nothing_to_report(tmp_path: Path) -> None:
    rows, context = _run(tmp_path, {"other/notes.txt": "x\n"})

    assert (rows, context.warnings) == ([], [])
