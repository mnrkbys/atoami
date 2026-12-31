# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""Logs of remote access tools read by ``juntei parse-file remote-access`` (design 10.22). Values as Juntei writes them."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, ClassVar

from atoami.runners.juntei.juntei import _DatabaseRunner
from atoami.runners.tool_exec import require_tool_output, run_tool
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.runners.base import RunContext

W_LOG_UNREAD = "W_REMOTE_ACCESS_LOG_UNREAD"

# The wording of Juntei 1.5.1; the real-tool tests fail when a new version words it differently.
_NOT_READ = re.compile(r"^Not read: (?P<file>[^:]+): (?P<reason>.+)$", re.MULTILINE)
_NOT_PRINTED = re.compile(r"^(?P<count>\d+) more messages were not printed$", re.MULTILINE)
_UNREAD_COUNT = re.compile(r"^Not in a known log format: (?P<count>\d+)$", re.MULTILINE)
_NONE_PARSED = re.compile(r"^Logs parsed: 0$", re.MULTILINE)
_NO_LOGS = "No AnyDesk, TeamViewer, Splashtop, RustDesk, Atera or ScreenConnect logs were found"
_WRITE_FAILED = re.compile(r"^Could not (?:write|create|finish writing|prepare|clear) ", re.MULTILINE)

#: The names Juntei takes, with the folder a general name has to be under.
_INPUT = re.compile(
    r"""(?:^|/)(?:
        (?:connection_trace|file_transfer_trace)\.txt | [^/]*\.trace(?:\.old)?
        | teamviewer/(?:[^/]+/)*connections(?:_incoming)?\.txt | teamviewer\d*_logfile(?:_old)?\.log
        | (?:splog|ftclog)[^/]*\.txt
        | rustdesk/(?:[^/]+/)*[^/]+\.log
        | agentpackage[^/]*/log\.txt
        | screenconnect\ client[^/]*/(?:[^/]+/)*user\.config
    )$""",
    re.IGNORECASE | re.VERBOSE,
)

REMOTE_ACCESS_COLUMNS = (
    "tool",
    "log",
    "event_type",
    "direction",
    "remote_id",
    "remote_name",
    "remote_address",
    "local_id",
    "local_address",
    "local_user",
    "profile_user",
    "authentication",
    "connection_type",
    "connection_id",
    "file",
    "file_action",
    "time",
    "end_time",
    "time_written",
    "time_zone",
    "detail",
    "message",
    "line",
    "problems",
    "source_file",
    "row_index",
)


class RemoteAccessLogsRunner(_DatabaseRunner):
    """``remote_access_dir`` -> remote_access_logs: one parent per event, a child for each time that is UTC."""

    supported_artifact_types = (ArtifactType.REMOTE_ACCESS_DIR,)
    merge_operation = "juntei remote access merge"
    subcommand = "remote-access"
    label = "remote_access_dir"
    warns_files_without_records = False
    fields = frozenset(
        {
            "Time",
            "EndTime",
            "TimeWritten",
            "TimeZone",
            "Tool",
            "EventType",
            "Direction",
            "RemoteID",
            "RemoteName",
            "RemoteAddress",
            "LocalID",
            "LocalAddress",
            "LocalUser",
            "ProfileUser",
            "Authentication",
            "ConnectionType",
            "ConnectionID",
            "File",
            "FileAction",
            "Detail",
            "Message",
            "Log",
            "SourceFile",
            "Line",
            "Problems",
        }
    )
    columns: ClassVar[tuple[str, ...]] = REMOTE_ACCESS_COLUMNS
    time_kinds: ClassVar[tuple[str, ...]] = ("time", "end_time")

    @staticmethod
    def is_input(path: Path) -> bool:
        return _INPUT.search(path.as_posix()) is not None

    def _launch(self, context: RunContext, *, tool_path: Path, artifact_path: Path, output: Path, inputs: set[str]) -> bool:
        del inputs
        # Never ``-a``: every line would include every setting of a user.config, secrets too.
        command = [str(tool_path), "parse-file", self.subcommand, "-d", str(artifact_path), "-t", "jsonl", "-o", str(output), "-C", "-q", "-K"]
        completed = run_tool(command, tool_name="juntei", accepted_exit_codes=(0, 1))
        said = completed.stdout
        unread = {match["file"]: match["reason"] for match in _NOT_READ.finditer(said)}
        count = max(len(unread), sum(int(match["count"]) for match in _UNREAD_COUNT.finditer(said)))
        if completed.returncode:
            # Exit 1 is also how Juntei reports a missing folder or a failed write: only "no log" and "no log parsed" are answers.
            if _WRITE_FAILED.search(said) or not (_NO_LOGS in said or _NONE_PARSED.search(said)):
                msg = f"E_TOOL_EXEC_FAILED: juntei exited with code {completed.returncode}: {said.strip()[-500:]}"
                raise RuntimeError(msg)
        else:
            require_tool_output(output, "juntei")
        if count:
            first = min(unread, default=None)
            reason = unread[first] if first else "Juntei did not name the file"
            context.warnings.append(self._warning(W_LOG_UNREAD, context, reason=reason, count=count, first=first))
        if match := _NOT_PRINTED.search(said):
            reason = f"Juntei did not print {match['count']} messages about these logs"
            context.warnings.append(self._warning(W_LOG_UNREAD, context, reason=reason, count=int(match["count"])))
        return completed.returncode == 0
