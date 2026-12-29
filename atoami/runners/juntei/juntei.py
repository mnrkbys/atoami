# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Task definitions, Defender logs and PSReadLine history, read by ``juntei parse-file`` (docs/design/10-normalized-schema.md 10.13).

The tool's values are stored as they are. A time gets a ``timestamp`` only when the tool says its zone.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import TYPE_CHECKING, Any, ClassVar

from atoami.runners.base import BaseRunner, ChildTableRunner, RunContext
from atoami.runners.common import _utc_timestamp_and_unix_ms, iter_json_objects_from_file, source_warning
from atoami.runners.tool_exec import require_input_dir, require_tool, require_tool_output, run_tool
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

W_PROBLEMS = "W_JUNTEI_PROBLEMS"
W_NO_RECORDS = "W_JUNTEI_NO_RECORDS"
W_UNKNOWN_FIELDS = "W_JUNTEI_UNKNOWN_FIELDS"

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _column(name: str) -> str:
    """Juntei's field name in snake_case (``COM-ClassID`` -> ``com_class_id``, ``ProcessID`` -> ``process_id``)."""
    return _CAMEL.sub("_", re.sub(r"[^0-9A-Za-z]+", "_", name)).lower()


def _value(value: object) -> object:
    """A list or an object as JSON text, an empty one as null; a boolean as 0 or 1, which the integer columns store."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")) if value else None
    return value


def _utc(value: object) -> tuple[str, int] | None:
    """The instant ``value`` names, or None when it is not a time that states its zone."""
    if not isinstance(value, str):
        return None
    try:
        return _utc_timestamp_and_unix_ms(value, require_tz=True)
    except ValueError:
        return None


class _JunteiParser:
    """What the three runners share: the run, the columns and the warnings."""

    subcommand: ClassVar[str]
    label: ClassVar[str]
    #: Juntei's field names renamed because the normalized name is taken by another column.
    renamed: ClassVar[dict[str, str]] = {}
    #: The fields Juntei 1.5.1 writes on every record. A missing one fails the task; another one is kept and warned about.
    fields: ClassVar[frozenset[str]]
    #: What Juntei prints when it read its input files and none of them held a record. It then exits 1 and writes no file.
    nothing_message: ClassVar[str | None] = None

    @staticmethod
    def is_input(path: Path) -> bool:
        raise NotImplementedError

    def _records(self, context: RunContext, *, tool_path: Path, artifact_path: Path) -> Iterator[dict[str, Any]]:
        """Run Juntei over ``artifact_path`` and yield its records with snake_case names and ``row_index``."""
        require_tool(tool_path, "juntei")
        require_input_dir(artifact_path, self.label)
        output = self.raw_dir(context, "juntei") / f"{self.subcommand}.jsonl"  # type: ignore[attr-defined]
        output.unlink(missing_ok=True)
        inputs = {path.relative_to(artifact_path).as_posix() for path in artifact_path.rglob("*") if path.is_file() and self.is_input(path)}
        # With nothing to read Juntei exits 1 and writes no file, which is not a failure of this task.
        if not inputs:
            return
        if not self._launch(context, tool_path=tool_path, artifact_path=artifact_path, output=output, inputs=inputs):
            return

        row_indexes: Counter[str] = Counter()
        problems: list[tuple[str, str]] = []
        invalid_lines: list[int] = []
        unknown: Counter[str] = Counter()
        for source in iter_json_objects_from_file(output, invalid_lines=invalid_lines, objects_only=True):
            if missing_fields := sorted(self.fields - source.keys()):
                msg = f"E_TOOL_OUTPUT_INVALID: juntei wrote a record without {', '.join(missing_fields)}: {output}"
                raise RuntimeError(msg)
            unknown.update(source.keys() - self.fields)
            record = {self.renamed.get(key, _column(key)): value for key, value in source.items() if key in self.fields}
            record["unknown_fields"] = {key: value for key, value in source.items() if key not in self.fields}
            source_file = str(record.get("source_file") or "").replace("\\", "/")
            record["source_file"] = source_file
            if record.get("problems"):
                problems.append((source_file, str(record["problems"][0])))
            record["problems"] = _value(record.get("problems"))
            record["row_index"] = row_indexes[source_file]
            row_indexes[source_file] += 1
            yield record

        if invalid_lines:
            msg = f"E_TOOL_OUTPUT_INVALID: juntei wrote {len(invalid_lines)} lines that are not JSON, first at line {invalid_lines[0]}: {output}"
            raise RuntimeError(msg)
        if problems:
            first, reason = problems[0]
            context.warnings.append(self._warning(W_PROBLEMS, context, reason=reason, count=len(problems), first=first))
        if unknown:
            names = sorted(unknown)
            context.warnings.append(
                self._warning(W_UNKNOWN_FIELDS, context, reason="Juntei wrote a field this runner does not know", count=len(names), first=names[0])
            )
        if missing := sorted(inputs - row_indexes.keys()):
            context.warnings.append(
                self._warning(W_NO_RECORDS, context, reason="Juntei wrote no record for a file", count=len(missing), first=missing[0])
            )

    def _launch(self, context: RunContext, *, tool_path: Path, artifact_path: Path, output: Path, inputs: set[str]) -> bool:
        """Run Juntei; False when it says the inputs hold no record, which is warned about here."""
        completed = run_tool(
            [str(tool_path), "parse-file", self.subcommand, "-d", str(artifact_path), "-t", "jsonl", "-o", str(output), "-C", "-q", "-K"],
            tool_name="juntei",
            accepted_exit_codes=(0, 1),
        )
        if completed.returncode:
            # Exit 1 is also how Juntei reports a missing folder, among others: only the message above means "no record".
            if output.exists() or self.nothing_message is None or self.nothing_message not in completed.stdout:
                msg = f"E_TOOL_EXEC_FAILED: juntei exited with code {completed.returncode}: {completed.stdout.strip()[-500:]}"
                raise RuntimeError(msg)
            first = min(inputs)
            context.warnings.append(self._warning(W_NO_RECORDS, context, reason="Juntei wrote no record for a file", count=len(inputs), first=first))
            return False
        require_tool_output(output, "juntei")
        return True

    def _warning(self, code: str, context: RunContext, *, reason: str, count: int, first: str) -> str:
        return source_warning(code, capability=context.capability, source=self.source_name, reason=reason, count=count, first=first)  # type: ignore[attr-defined]

    def _common(self, context: RunContext) -> dict[str, object]:
        return {"_source": self.source_name, "_artifact_id": context.artifact_id, "_host_id": context.host_id, "action": None}  # type: ignore[attr-defined]


#: The parent columns of ``scheduled_tasks`` taken from Juntei's record; every other field goes to ``details``.
TASK_COLUMNS = (
    "task_name",
    "enabled",
    "hidden",
    "action_index",
    "action_count",
    "action_type",
    "command",
    "args",
    "working_directory",
    "com_class_id",
    "action_data",
    "user",
    "user_source",
    "logon_type",
    "run_level",
    "triggers",
    "registration_date",
    "registration_time_zone",
    "last_run_time",
    "last_run_time_zone",
    "exit_code",
    "status",
    "author",
    "description",
    "uri",
    "path_matches_uri",
    "security_descriptor",
    "format",
    "problems",
    "source_file",
    "row_index",
)


class ScheduledTasksRunner(_JunteiParser, ChildTableRunner):
    """``scheduled_tasks_dir`` -> scheduled_tasks: one parent per record, one child per time that states its zone."""

    tool_version_args = ("--version",)
    supported_artifact_types = (ArtifactType.SCHEDULED_TASKS_DIR,)
    merge_operation = "juntei scheduled tasks merge"
    subcommand = "scheduled-tasks"
    label = "scheduled_tasks_dir"
    nothing_message = "No scheduled tasks were found"
    fields = frozenset(
        {
            "RegistrationDate",
            "RegistrationTimeZone",
            "LastRunTime",
            "LastRunTimeZone",
            "TaskName",
            "Enabled",
            "Hidden",
            "ActionIndex",
            "ActionCount",
            "ActionType",
            "Command",
            "Args",
            "WorkingDirectory",
            "COM-ClassID",
            "ActionData",
            "User",
            "UserSource",
            "LogonType",
            "RunLevel",
            "Triggers",
            "ExitCode",
            "Status",
            "Author",
            "Description",
            "URI",
            "PathMatchesURI",
            "TaskSource",
            "TaskVersion",
            "Documentation",
            "SecurityDescriptor",
            "Context",
            "UserID",
            "GroupID",
            "Settings",
            "TriggerDetails",
            "PrincipalDetails",
            "ActionDetails",
            "TaskData",
            "JobDetails",
            "UnknownXML",
            "Format",
            "FormatVersion",
            "SourceFile",
            "Problems",
        }
    )

    @staticmethod
    def is_input(path: Path) -> bool:
        del path
        return True

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        records = self._records(context, tool_path=tool_path, artifact_path=artifact_path)
        return self._merge_and_export(context=context, incoming=(self._row(context, record) for record in records))

    def _row(self, context: RunContext, record: dict[str, Any]) -> dict[str, Any]:
        row = self._common(context)
        row.update({column: _value(record.get(column)) for column in TASK_COLUMNS})
        row["details"] = json.dumps(
            {
                **{k: v for k, v in record.items() if k not in (*TASK_COLUMNS, "unknown_fields") and v not in (None, "", [], {})},
                **record["unknown_fields"],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        row["events"] = [(None, instant[0], kind) for kind in ("registration_date", "last_run_time") if (instant := _utc(record.get(kind)))]
        return row


class _FlatJunteiRunner(_JunteiParser, BaseRunner):
    """A pattern-A capability: the record's columns plus ``timestamp`` from :attr:`time_column` when it states its zone."""

    tool_version_args = ("--version",)
    columns: ClassVar[tuple[str, ...]]
    time_column: ClassVar[str | None] = None

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        records = self._records(context, tool_path=tool_path, artifact_path=artifact_path)
        return self._merge_and_export(context=context, incoming=(self._row(context, record) for record in records))

    def _row(self, context: RunContext, record: dict[str, Any]) -> dict[str, Any]:
        row = self._common(context)
        row.update({column: _value(record.get(column)) for column in self.columns})
        # Design 10.13: only a time Juntei calls UTC, whatever the string itself says.
        utc = record.get("time_zone") == "UTC"
        instant = _utc(record.get(self.time_column)) if utc and self.time_column else None
        row["timestamp"], row["timestamp_unix_ms"] = instant or (None, None)
        row["details"] = json.dumps(record["unknown_fields"], ensure_ascii=False, separators=(",", ":"))
        return row


DEFENDER_COLUMNS = (
    "time",
    "time_zone",
    "log",
    "entry_type",
    "threat_name",
    "process",
    "process_id",
    "path",
    "command_line",
    "sha1",
    "sha256",
    "defender_action",
    "entry_details",
    "line",
    "problems",
    "source_file",
    "row_index",
)


class DefenderLogsRunner(_FlatJunteiRunner):
    """``defender_log_dir`` -> defender_log_entries."""

    supported_artifact_types = (ArtifactType.DEFENDER_LOG_DIR,)
    merge_operation = "juntei defender logs merge"
    subcommand = "defender-logs"
    label = "defender_log_dir"
    nothing_message = "No supported Defender log entries were found"
    fields = frozenset(
        {
            "Time",
            "TimeZone",
            "Log",
            "EntryType",
            "ThreatName",
            "Process",
            "ProcessID",
            "Path",
            "CommandLine",
            "SHA1",
            "SHA256",
            "Action",
            "Details",
            "SourceFile",
            "Line",
            "Problems",
        }
    )
    columns = DEFENDER_COLUMNS
    time_column = "time"
    renamed: ClassVar[dict[str, str]] = {"Action": "defender_action", "Details": "entry_details"}

    @staticmethod
    def is_input(path: Path) -> bool:
        name = path.name.lower()
        return name.startswith(("mplog-", "mpdetection-")) and name.endswith(".log")


POWERSHELL_COLUMNS = ("line_number", "entry_start_line", "command", "shell_host", "user", "encoding", "problems", "source_file", "row_index")


class PowerShellHistoryRunner(_FlatJunteiRunner):
    """``powershell_history_dir`` -> powershell_history. No time: the file's modification time is not an execution time."""

    supported_artifact_types = (ArtifactType.POWERSHELL_HISTORY_DIR,)
    merge_operation = "juntei powershell history merge"
    subcommand = "powershell-history"
    label = "powershell_history_dir"
    fields = frozenset(
        {
            "SourceFile",
            "User",
            "ShellHost",
            "LineNumber",
            "EntryStartLine",
            "Command",
            "FileLastWriteTime",
            "FileSize",
            "Encoding",
            "Problems",
        }
    )
    columns = POWERSHELL_COLUMNS

    @staticmethod
    def is_input(path: Path) -> bool:
        return path.name.lower().endswith("_history.txt")
