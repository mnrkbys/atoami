# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Task definitions, Defender logs and PSReadLine history, read by ``juntei parse-file`` (docs/design/10-normalized-schema.md 10.13).

The tool's values are stored as they are. A time gets a ``timestamp`` only when the tool says its zone.
"""

from __future__ import annotations

import codecs
import gzip
import json
import re
import shutil
import zlib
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
    #: Fields among them that only some kinds of record carry.
    optional: ClassVar[frozenset[str]] = frozenset()
    #: What Juntei prints when it read its input files and none of them held a record. It then exits 1 and writes no file.
    nothing_message: ClassVar[str | None] = None
    #: False for logs in which a file without any record is ordinary.
    warns_files_without_records: ClassVar[bool] = True

    @staticmethod
    def is_input(path: Path) -> bool:
        raise NotImplementedError

    def _records(self, context: RunContext, *, tool_path: Path, artifact_path: Path) -> Iterator[dict[str, Any]]:
        """Run Juntei over ``artifact_path`` and yield its records with snake_case names and ``row_index``."""
        require_tool(tool_path, "juntei")
        require_input_dir(artifact_path, self.label)
        inputs = {path.relative_to(artifact_path).as_posix() for path in artifact_path.rglob("*") if path.is_file() and self.is_input(path)}
        # With nothing to read Juntei exits 1 and writes no file, which is not a failure of this task.
        if not inputs:
            return
        outputs = self._outputs(context, tool_path=tool_path, artifact_path=artifact_path, inputs=inputs)
        if outputs is None:
            return

        row_indexes: Counter[str] = Counter()
        problems: list[tuple[str, str]] = []
        invalid_lines: list[int] = []
        unknown: Counter[str] = Counter()
        records = ((o, r) for o in outputs for r in iter_json_objects_from_file(o, invalid_lines=invalid_lines, objects_only=True))
        for output, source in records:
            if missing_fields := sorted(self.fields - self.optional - source.keys()):
                msg = f"E_TOOL_OUTPUT_INVALID: juntei wrote a record without {', '.join(missing_fields)}: {output}"
                raise RuntimeError(msg)
            unknown.update(source.keys() - self.fields)
            record = {self.renamed.get(key, _column(key)): value for key, value in source.items() if key in self.fields}
            record["unknown_fields"] = {key: value for key, value in source.items() if key not in self.fields}
            source_file = self._source_name_of(str(record.get("source_file") or "").replace("\\", "/"), output)
            record["source_file"] = source_file
            if record.get("problems"):
                problems.append((source_file, str(record["problems"][0])))
            record["problems"] = _value(record.get("problems"))
            record["row_index"] = row_indexes[source_file]
            row_indexes[source_file] += 1
            yield record

        if invalid_lines:
            msg = f"E_TOOL_OUTPUT_INVALID: juntei wrote {len(invalid_lines)} lines that are not JSON, first at line {invalid_lines[0]}: {outputs[0].parent}"
            raise RuntimeError(msg)
        if problems:
            first, reason = problems[0]
            context.warnings.append(self._warning(W_PROBLEMS, context, reason=reason, count=len(problems), first=first))
        if unknown:
            names = sorted(unknown)
            context.warnings.append(
                self._warning(W_UNKNOWN_FIELDS, context, reason="Juntei wrote a field this runner does not know", count=len(names), first=names[0])
            )
        self._check_coverage(context, artifact_path=artifact_path, inputs=inputs, row_counts=row_indexes)
        if self.warns_files_without_records and (missing := sorted(inputs - row_indexes.keys())):
            context.warnings.append(
                self._warning(W_NO_RECORDS, context, reason="Juntei wrote no record for a file", count=len(missing), first=missing[0])
            )

    def _outputs(self, context: RunContext, *, tool_path: Path, artifact_path: Path, inputs: set[str]) -> list[Path] | None:
        """Run Juntei and return the JSON Lines files it wrote; None when there is nothing to read in them."""
        output = self.raw_dir(context, "juntei") / f"{self.subcommand}.jsonl"  # type: ignore[attr-defined]
        output.unlink(missing_ok=True)
        launched = self._launch(context, tool_path=tool_path, artifact_path=artifact_path, output=output, inputs=inputs)
        return [output] if launched else None

    def _source_name_of(self, source_file: str, output: Path) -> str:
        """The artifact's own name for the file Juntei calls ``source_file`` in ``output``."""
        del output
        return source_file

    def _check_coverage(self, context: RunContext, *, artifact_path: Path, inputs: set[str], row_counts: Counter[str]) -> None:
        """Warn about what Juntei left out without saying so; nothing for the parsers that report it themselves."""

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

    def _warning(self, code: str, context: RunContext, *, reason: str, count: int, first: str | None = None) -> str:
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

    #: 2: ``enabled``, ``hidden`` and ``path_matches_uri`` are stored; version 1 left them null.
    runner_version = 2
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


PCA_COLUMNS = (
    "log",
    "event_type",
    "record_type",
    "path",
    "path_user",
    "description",
    "vendor",
    "version",
    "program_id",
    "exit_code",
    "message",
    "time",
    "time_zone",
    "line",
    "problems",
    "source_file",
    "row_index",
)


class PcaRunner(_FlatJunteiRunner):
    """``pca_dir`` -> pca_entries: the Program Compatibility Assistant logs of Windows 11 (design 10.21)."""

    supported_artifact_types = (ArtifactType.PCA_DIR,)
    merge_operation = "juntei pca merge"
    subcommand = "pca"
    label = "pca_dir"
    nothing_message = "No supported PCA records were found"
    fields = frozenset(
        {
            "Time",
            "TimeZone",
            "Log",
            "EventType",
            "RecordType",
            "Path",
            "PathUser",
            "Description",
            "Vendor",
            "Version",
            "ProgramID",
            "ExitCode",
            "Message",
            "SourceFile",
            "Line",
            "Problems",
        }
    )
    columns = PCA_COLUMNS
    time_column = "time"

    @staticmethod
    def is_input(path: Path) -> bool:
        name = path.name.lower()
        return name == "pcaapplaunchdic.txt" or re.fullmatch(r"pcageneraldb[0-9]+\.txt", name) is not None


# Windows Search, Timeline, CryptnetUrlCache and IIS/HTTPERR logs (design 10.16). Juntei ends with 0 after reading only part of a
# database or of a log, and says so on its standard output or not at all: the runners turn what it says into warnings and count the
# lines of a log themselves.

W_DATABASE_INCOMPLETE = "W_JUNTEI_DATABASE_INCOMPLETE"
W_DATABASE_UNREADABLE = "W_JUNTEI_DATABASE_UNREADABLE"
W_ESE_DIRTY = "W_ESE_DATABASE_DIRTY"
W_LOG_UNREADABLE = "W_WEB_LOG_UNREADABLE"
W_LOG_ROWS_SKIPPED = "W_WEB_LOG_ROWS_SKIPPED"

#: The largest file a compressed log rotation may expand to.
MAX_EXPANDED_LOG_BYTES = 4 * 1024**3
_COPY_CHUNK_BYTES = 1024 * 1024

# The wording of Juntei 1.5.1; tests/test_juntei_real_tool.py fails when a new version words it differently.
_NOT_READ = re.compile(r"^Not read as an? .+?: (?P<file>[^:]+): (?P<reason>.+)$")
#: An input file Juntei could not open or read, counted apart from the files that are no database.
_READ_FAILED = re.compile(r"^Could not read (?P<file>[^:]+(?i:\.e?db)): (?P<reason>.+)$")
_READ_FAILED_COUNT = re.compile(r"^Could not read: (?P<count>\d+)$", re.MULTILINE)
#: A notice starts with the database's name; below the artifact's root it is ``folder/name`` in some and ``folder: name`` in others.
_IN_FOLDER = r"^(?:(?P<folder>[^:]+): )?(?P<file>[^:]+(?i:\.e?db))"
_DATABASE_NOTICES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (W_ESE_DIRTY, re.compile(_IN_FOLDER + r": (?P<reason>(?:dirty shutdown|log replay refused).*)$")),
    (W_DATABASE_INCOMPLETE, re.compile(_IN_FOLDER + r"-wal: (?P<reason>.+)$")),
    (W_DATABASE_INCOMPLETE, re.compile(_IN_FOLDER + r": (?P<reason>.*(?:-wal\b|WAL|read without it|read alone|gatherer database).*)$")),
)
#: Juntei prints only the first ten messages about files; its summary still counts every file it did not read.
_NOT_PRINTED = re.compile(r"^(?P<count>\d+) more messages were not printed$", re.MULTILINE)
_NOT_READ_COUNT = re.compile(r"^Not Windows (?:Search indexes|Timeline databases): (?P<count>\d+)$", re.MULTILINE)
_NONE_READ = re.compile(r"^Databases read: 0$", re.MULTILINE)
_WRITE_FAILED = re.compile(r"^Could not (?:write|create|finish writing|prepare|clear) ", re.MULTILINE)


class _DatabaseRunner(_JunteiParser, ChildTableRunner):
    """One parent row per record and one child per time; the fields that are not columns go to ``details``."""

    tool_version_args = ("--version",)
    columns: ClassVar[tuple[str, ...]]
    time_kinds: ClassVar[tuple[str, ...]]

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        records = self._records(context, tool_path=tool_path, artifact_path=artifact_path)
        return self._merge_and_export(context=context, incoming=(self._row(context, record) for record in records))

    def _row(self, context: RunContext, record: dict[str, Any]) -> dict[str, Any]:
        row = self._common(context)
        row.update({column: _value(record.get(column)) for column in self.columns})
        row["details"] = json.dumps(
            {
                **{k: v for k, v in record.items() if k not in (*self.columns, "unknown_fields") and v not in (None, "", [], {})},
                **record["unknown_fields"],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        row["events"] = [(None, instant[0], kind) for kind in self.time_kinds if (instant := _utc(record.get(kind)))]
        return row

    def _run_database(self, context: RunContext, *, tool_path: Path, artifact_path: Path, command: str, output: Path, inputs: set[str]) -> list[str]:  # noqa: PLR0913 -- the run context and what one invocation reads and writes
        """Run one ``parse-*`` command over ``inputs``, warn about what it says it could not read, and return the files not read."""
        output.unlink(missing_ok=True)
        completed = run_tool(
            [str(tool_path), command, self.subcommand, "-d", str(artifact_path), "-t", "jsonl", "-o", str(output), "-C", "-q", "-K"],
            tool_name="juntei",
            accepted_exit_codes=(0, 1),
        )
        unreadable: dict[str, str] = {}
        notices: dict[str, dict[str, str]] = {}
        for line in completed.stdout.splitlines():
            if match := _NOT_READ.match(line) or _READ_FAILED.match(line):
                unreadable[match["file"]] = match["reason"]
                continue
            for code, pattern in _DATABASE_NOTICES:
                if match := pattern.match(line):
                    name = f"{match['folder']}/{match['file']}" if match["folder"] else match["file"]
                    notices.setdefault(code, {}).setdefault(name, match["reason"])
                    break
        counts = [match["count"] for pattern in (_NOT_READ_COUNT, _READ_FAILED_COUNT) if (match := pattern.search(completed.stdout))]
        not_read = max(sum(map(int, counts)), len(unreadable))
        if completed.returncode:
            # Exit 1 is also how Juntei reports a missing folder or a failed write: only a summary saying that it read no
            # database, with no write failure, makes it an answer about the files.
            if not (not_read and _NONE_READ.search(completed.stdout)) or _WRITE_FAILED.search(completed.stdout):
                msg = f"E_TOOL_EXEC_FAILED: juntei exited with code {completed.returncode}: {completed.stdout.strip()[-500:]}"
                raise RuntimeError(msg)
        else:
            require_tool_output(output, "juntei")
        for code, files in notices.items():
            first = min(files)
            context.warnings.append(self._warning(code, context, reason=files[first], count=len(files), first=first))
        if not_read:
            # Only a file Juntei named: with its messages cut off, any of the inputs would be a guess.
            named = min(unreadable, default=None)
            reason = unreadable[named] if named else "Juntei did not name the file"
            context.warnings.append(self._warning(W_DATABASE_UNREADABLE, context, reason=reason, count=not_read, first=named))
        if match := _NOT_PRINTED.search(completed.stdout):
            reason = f"Juntei did not print {match['count']} messages about these databases"
            context.warnings.append(self._warning(W_DATABASE_INCOMPLETE, context, reason=reason, count=int(match["count"])))
        # With exit 1 none was read, named or not.
        return sorted(inputs if completed.returncode else unreadable)

    def _require_one_read(self, inputs: set[str], unreadable: list[str]) -> None:
        if inputs <= set(unreadable):
            msg = f"E_TOOL_EXEC_FAILED: juntei read none of the {self.label} databases: {', '.join(unreadable)[:500]}"
            raise RuntimeError(msg)


SEARCH_COLUMNS = (
    "document_id",
    "in_tables",
    "item_path",
    "item_url",
    "name",
    "item_type",
    "kind",
    "store",
    "is_folder",
    "is_deleted",
    "size",
    "file_owner",
    "comp_name",
    "title",
    "author",
    "auto_summary",
    "target_url",
    "activity_app",
    "activity_text",
    "activity_content_uri",
    "user",
    "problems",
    "source_file",
    "row_index",
)


class SearchIndexRunner(_DatabaseRunner):
    """``windows_search_dir`` -> search_index_items: ``Windows.edb`` and the SQLite pair of Windows 11 22H2 and later."""

    supported_artifact_types = (ArtifactType.WINDOWS_SEARCH_DIR,)
    merge_operation = "juntei windows search merge"
    subcommand = "windows-search"
    label = "windows_search_dir"
    fields = frozenset(
        {
            "DocumentID",
            "InTables",
            "ItemPath",
            "ItemURL",
            "GatherPath",
            "Name",
            "ItemType",
            "ItemTypeText",
            "Kind",
            "MimeType",
            "Store",
            "IsFolder",
            "IsDeleted",
            "DeletedCount",
            "Size",
            "FileAttributes",
            "FileOwner",
            "DateCreated",
            "DateModified",
            "DateAccessed",
            "ItemDate",
            "GatherTime",
            "GatherLastModified",
            "Title",
            "Author",
            "AutoSummary",
            "CompName",
            "TargetURL",
            "DateVisited",
            "ActivityApp",
            "ActivityText",
            "ActivityContentURI",
            "ActivityStartTime",
            "ActivityEndTime",
            "User",
            "UserSource",
            "ScopeID",
            "SDID",
            "CrawlNumber",
            "GatherFlags",
            "Priority",
            "PropertyCount",
            "Properties",
            "Gather",
            "SourceFile",
            "Problems",
        }
    )
    columns = SEARCH_COLUMNS
    time_kinds = (
        "date_created",
        "date_modified",
        "date_accessed",
        "item_date",
        "gather_time",
        "gather_last_modified",
        "date_visited",
        "activity_start_time",
        "activity_end_time",
    )

    @staticmethod
    def is_input(path: Path) -> bool:
        name = path.name.lower()
        if name == "windows-gather.db":
            # Read with Windows.db beside it, whose name the rows then carry.
            return not any(sibling.name.lower() == "windows.db" for sibling in path.parent.iterdir())
        return name in {"windows.edb", "windows.db"}

    def _outputs(self, context: RunContext, *, tool_path: Path, artifact_path: Path, inputs: set[str]) -> list[Path]:
        outputs: list[Path] = []
        unreadable: list[str] = []
        ese = {name for name in inputs if name.lower().endswith(".edb")}
        for command, files in (("parse-ese", ese), ("parse-sqlite", inputs - ese)):
            if not files:
                continue
            output = self.raw_dir(context, "juntei") / f"{self.subcommand}-{command.removeprefix('parse-')}.jsonl"
            unreadable += self._run_database(context, tool_path=tool_path, artifact_path=artifact_path, command=command, output=output, inputs=files)
            if output.is_file():
                outputs.append(output)
        self._require_one_read(inputs, unreadable)
        # Already warned about as unreadable.
        inputs -= set(unreadable)
        if alone := sorted(name for name in inputs if name.lower().endswith("windows-gather.db")):
            context.warnings.append(self._warning(W_DATABASE_INCOMPLETE, context, reason="no Windows.db beside it", count=len(alone), first=alone[0]))
        return outputs


TIMELINE_COLUMNS = (
    "record_type",
    "status",
    "activity_id",
    "parent_activity_id",
    "app_activity_id",
    "activity_group",
    "platform_device_id",
    "account_folder",
    "is_local_only",
    "operation_type_name",
    "activity_type",
    "activity_type_name",
    "app",
    "app_display_name",
    "app_path",
    "display_text",
    "description",
    "content_uri",
    "payload_type",
    "activity_status",
    "active_duration_seconds",
    "user_timezone",
    "recovered_from",
    "confidence",
    "problems",
    "source_file",
    "row_index",
)


class ActivityTimelineRunner(_DatabaseRunner):
    """``activity_timeline_dir`` -> activity_timeline."""

    supported_artifact_types = (ArtifactType.ACTIVITY_TIMELINE_DIR,)
    merge_operation = "juntei activities cache merge"
    subcommand = "activities-cache"
    label = "activity_timeline_dir"
    renamed: ClassVar[dict[str, str]] = {"ID": "activity_id", "Group": "activity_group", "ETag": "etag"}
    fields = frozenset(
        {
            "SourceFile",
            "RecordType",
            "Status",
            "Confidence",
            "RecoveredFrom",
            "StartTime",
            "EndTime",
            "ActiveDurationSeconds",
            "ActivityType",
            "ActivityTypeName",
            "App",
            "AppDisplayName",
            "AppPath",
            "AppPlatform",
            "PayloadType",
            "UserTimezone",
            "DisplayText",
            "Description",
            "ContentURI",
            "Group",
            "GroupAppActivityID",
            "Tag",
            "ParentActivityID",
            "ActivityStatus",
            "ActivityStatusName",
            "IsLocalOnly",
            "PlatformDeviceID",
            "CreatedTime",
            "CreatedInCloud",
            "LastModifiedTime",
            "LastModifiedOnClient",
            "OriginalLastModifiedOnClient",
            "ExpirationTime",
            "LocalExpirationTime",
            "OperationExpirationTime",
            "OperationType",
            "OperationTypeName",
            "OperationOrder",
            "ID",
            "AppActivityID",
            "PackageID-Hash",
            "Priority",
            "ETag",
            "UserActionState",
            "IsRead",
            "AppID",
            "PackageIDs",
            "Payload",
            "OriginalPayload",
            "ClipboardPayload",
            "ClipboardText",
            "EnterpriseID",
            "MatchID",
            "AccountFolder",
            "User",
            "UserSource",
            "LostColumns",
            "OtherColumns",
            "Problems",
        }
    )
    columns = TIMELINE_COLUMNS
    time_kinds = (
        "start_time",
        "end_time",
        "created_time",
        "last_modified_time",
        "last_modified_on_client",
        "original_last_modified_on_client",
        "expiration_time",
        "local_expiration_time",
        "operation_expiration_time",
    )

    @staticmethod
    def is_input(path: Path) -> bool:
        return path.name.lower() == "activitiescache.db"

    def _outputs(self, context: RunContext, *, tool_path: Path, artifact_path: Path, inputs: set[str]) -> list[Path]:
        output = self.raw_dir(context, "juntei") / f"{self.subcommand}.jsonl"
        unreadable = self._run_database(
            context, tool_path=tool_path, artifact_path=artifact_path, command="parse-sqlite", output=output, inputs=inputs
        )
        self._require_one_read(inputs, unreadable)
        inputs -= set(unreadable)
        return [output] if output.is_file() else []


URL_CACHE_COLUMNS = (
    "url",
    "host",
    "profile",
    "package",
    "object_type",
    "content_kind",
    "content_size",
    "md5",
    "sha1",
    "sha256",
    "etag",
    "response_type",
    "content_file",
    "problems",
    "source_file",
    "row_index",
)


class CryptnetUrlCacheRunner(_DatabaseRunner):
    """``cryptnet_url_cache_dir`` -> cryptnet_url_cache: one parent per MetaData file."""

    supported_artifact_types = (ArtifactType.CRYPTNET_URL_CACHE_DIR,)
    merge_operation = "juntei cryptnet url cache merge"
    subcommand = "cryptnet-url-cache"
    label = "cryptnet_url_cache_dir"
    nothing_message = "No CryptnetUrlCache folders"
    renamed: ClassVar[dict[str, str]] = {"ETag": "etag"}
    fields = frozenset(
        {
            "LastSyncTime",
            "URL",
            "Host",
            "Profile",
            "Package",
            "ObjectType",
            "ContentKind",
            "ContentSize",
            "MD5",
            "SHA1",
            "SHA256",
            "ETag",
            "LastModified",
            "MaxAge",
            "ResponseType",
            "ResponseFlags",
            "ThisUpdate",
            "NextUpdate",
            "PublishTime",
            "PreFetchStatus",
            "ExpireTime",
            "FlushExemptSeconds",
            "ProxyID",
            "NameMatchesURL",
            "SourceFile",
            "ContentFile",
            "Problems",
        }
    )
    columns = URL_CACHE_COLUMNS
    time_kinds = ("last_sync_time", "last_modified", "this_update", "next_update", "publish_time", "expire_time")

    @staticmethod
    def is_input(path: Path) -> bool:
        return path.parent.name.lower() == "metadata"


WEB_LOG_COLUMNS = (
    "log_type",
    "site",
    "server_computer",
    "client_ip",
    "client_port",
    "server_ip",
    "server_port",
    "host_header",
    "method",
    "uri_stem",
    "uri_query",
    "status",
    "substatus",
    "win32_status",
    "bytes_sent",
    "bytes_received",
    "time_taken",
    "user",
    "user_agent",
    "referer",
    "error_reason",
    "source_line",
    "source_file",
    "row_index",
)


class WebAccessLogsRunner(_JunteiParser, BaseRunner):
    """``web_log_dir`` -> web_access_logs: one row per request of an IIS W3C or HTTPERR log, plain or gzip-compressed."""

    tool_version_args = ("--version",)
    supported_artifact_types = (ArtifactType.WEB_LOG_DIR,)
    merge_operation = "juntei iis merge"
    subcommand = "iis"
    label = "web_log_dir"
    renamed: ClassVar[dict[str, str]] = {"Timestamp": "time"}
    #: Written on HTTPERR rows only.
    optional = frozenset({"ClientPort", "ErrorReason", "HTTPVersion", "LoggedURI", "QueueName", "SiteID", "StreamID"})
    fields = frozenset(
        {
            "Timestamp",
            "LogType",
            "Comp",
            "Site",
            "ClientIP",
            "ClientPort",
            "ServerIP",
            "ServerPort",
            "Method",
            "URIStem",
            "URIQuery",
            "Status",
            "Substatus",
            "Win32Status",
            "User",
            "UserAgent",
            "Referer",
            "HostHeader",
            "ServerComputer",
            "BytesSent",
            "BytesReceived",
            "TimeTaken",
            "ErrorReason",
            "HTTPVersion",
            "LoggedURI",
            "QueueName",
            "SiteID",
            "StreamID",
            "Fields",
            "SourceFile",
            "SourceLine",
        }
    )

    @staticmethod
    def is_input(path: Path) -> bool:
        return path.name.lower().endswith((".log", ".log.gz"))

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        staging = self.raw_dir(context, "juntei") / "_tmp"
        shutil.rmtree(staging, ignore_errors=True)
        #: The staged name of each expanded rotation -> its name in the artifact.
        self._staged: dict[str, str] = {}
        try:
            records = self._records(context, tool_path=tool_path, artifact_path=artifact_path)
            return self._merge_and_export(context=context, incoming=(self._row(context, record) for record in records))
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _row(self, context: RunContext, record: dict[str, Any]) -> dict[str, Any]:
        row = self._common(context)
        row.update({column: _value(record.get(column)) for column in WEB_LOG_COLUMNS})
        row["timestamp"], row["timestamp_unix_ms"] = _utc(record.get("time")) or (None, None)
        row["time_kind"] = "request"
        row["details"] = json.dumps(
            {**{k: record[k] for k in ("fields", "comp") if record.get(k) not in (None, "", {})}, **record["unknown_fields"]},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return row

    def _source_name_of(self, source_file: str, output: Path) -> str:
        # Only the second invocation reads the staged copies; a plain file may have the same name as one of them.
        return self._staged.get(source_file, source_file) if output.parent.name == f"{self.subcommand}-expanded" else source_file

    def _outputs(self, context: RunContext, *, tool_path: Path, artifact_path: Path, inputs: set[str]) -> list[Path]:
        raw = self.raw_dir(context, "juntei")
        staging = raw / "_tmp"
        compressed = sorted(name for name in inputs if name.lower().endswith(".gz"))
        failed: dict[str, str] = {}
        for number, name in enumerate(compressed):
            staged = f"{number}/{name.rsplit('/', 1)[-1][: -len('.gz')]}"
            try:
                _expand(artifact_path / name, staging / staged)
            except ValueError as error:
                (staging / staged).unlink(missing_ok=True)
                failed[name] = str(error)
                continue
            self._staged[staged] = name
        if failed:
            first = min(failed)
            context.warnings.append(self._warning(W_LOG_UNREADABLE, context, reason=failed[first], count=len(failed), first=first))
        inputs.difference_update(failed)

        outputs: list[Path] = []
        for label, folder, wanted in (("plain", artifact_path, inputs - set(compressed)), ("expanded", staging, set(self._staged))):
            if not wanted:
                continue
            output_dir = raw / f"{self.subcommand}-{label}"
            shutil.rmtree(output_dir, ignore_errors=True)
            completed = run_tool(
                [str(tool_path), "parse-file", self.subcommand, "-d", str(folder), "-t", "jsonl", "-o", str(output_dir), "-C", "-q", "-K"],
                tool_name="juntei",
                accepted_exit_codes=(0, 1),
            )
            output = output_dir / "IIS-Requests.jsonl"
            if completed.returncode:
                if output.is_file() or not re.search(r"No (supported )?IIS W3C ", completed.stdout):
                    msg = f"E_TOOL_EXEC_FAILED: juntei exited with code {completed.returncode}: {completed.stdout.strip()[-500:]}"
                    raise RuntimeError(msg)
                continue
            require_tool_output(output, "juntei")
            outputs.append(output)
        return outputs

    def _check_coverage(self, context: RunContext, *, artifact_path: Path, inputs: set[str], row_counts: Counter[str]) -> None:
        """Juntei counts malformed rows only on screen and passes over unsupported headers in silence, so count here."""
        staging = self.raw_dir(context, "juntei") / "_tmp"
        expanded = {name: staging / staged for staged, name in self._staged.items()}
        skipped: dict[str, int] = {}
        utf16: list[str] = []
        for name in sorted(inputs):
            with expanded.get(name, artifact_path / name).open("rb") as handle:
                if handle.read(2) in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
                    utf16.append(name)
                    continue
                handle.seek(0)
                lines = sum(1 for line in handle if (text := line.removeprefix(codecs.BOM_UTF8).strip()) and not text.startswith(b"#"))
            if lines > row_counts[name]:
                skipped[name] = lines - row_counts[name]
        if utf16:
            context.warnings.append(self._warning(W_LOG_UNREADABLE, context, reason="a UTF-16 file", count=len(utf16), first=utf16[0]))
        if skipped:
            first = min(skipped)
            context.warnings.append(
                self._warning(W_LOG_ROWS_SKIPPED, context, reason=f"{skipped[first]} lines gave no row", count=len(skipped), first=first)
            )


def _expand(source: Path, target: Path) -> None:
    """Write the gzip file ``source`` to ``target``.

    ValueError says that ``source`` cannot be read or expands past :data:`MAX_EXPANDED_LOG_BYTES`. A failure to write ``target``
    stays an OSError, so that a full disk fails the task.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with target.open("wb") as writer:
        for chunk in _gzip_chunks(source):
            written += len(chunk)
            if written > MAX_EXPANDED_LOG_BYTES:
                msg = f"expands past {MAX_EXPANDED_LOG_BYTES} bytes"
                raise ValueError(msg)
            writer.write(chunk)


def _gzip_chunks(source: Path) -> Iterator[bytes]:
    try:
        with gzip.open(source, "rb") as reader:
            while chunk := reader.read(_COPY_CHUNK_BYTES):
                yield chunk
    except (OSError, EOFError, zlib.error) as error:
        raise ValueError(str(error)) from error
