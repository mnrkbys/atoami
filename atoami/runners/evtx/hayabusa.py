# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Hayabusa EVTX runner."""

from __future__ import annotations

import re
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from atoami.runners.common import iter_json_objects_from_file
from atoami.runners.evtx.common import (
    EvtxRunner,
    event_id_from_value,
    first_present_value,
    normalize_level,
    process_id_from_value,
    record_id_from_value,
    utc_timestamp_and_unix_ms,
)
from atoami.runners.evtx.dimensions import extract_dimensions
from atoami.runners.source_files import PATH_FLAGS, SourceFiles, path_alternatives, printed_file, printed_files
from atoami.runners.tool_exec import require_input_dir, require_tool, require_tool_output, run_tool
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.config import RunnerConfig
    from atoami.runners.base import RunContext

#: What an older Hayabusa writes to stderr: 3.x has no dfir-timeline, and 4.0 to 4.5 have no -L.
_TOO_OLD = ("unrecognized subcommand 'dfir-timeline'", "unexpected argument '-L'")
#: What Hayabusa writes to its error log for each EVTX file it could not open, followed by the path it was given.
_EVTX_OPEN_FAILED = "Failed to open evtx file: "
W_EVTX_FILE_UNREADABLE = "W_EVTX_FILE_UNREADABLE"
_ERROR_LOG_GLOB = "logs/errorlog-*.log"
_UPDATE_HINT = "Hayabusa 4.6 or later is required; update it with: atoami setup-tools update --tool hayabusa"

_COMMIT_ID = re.compile(r"[0-9a-f]{40}")

#: The output profile ``setup-tools`` appends to Hayabusa's ``config/profiles.yaml``: the fields of ``verbose`` and ``AllFieldInfo``, which
#: names every field of the event as Windows does and feeds the dimension columns (docs/design/08「Hayabusaの起動」, ADR-0268).
PROFILE_NAME = "atoami"
_PROFILE_FIELDS = (
    "Timestamp",
    "RuleTitle",
    "Level",
    "Computer",
    "Channel",
    "EventID",
    "MitreTactics",
    "MitreTags",
    "OtherTags",
    "RecordID",
    "Details",
    "ExtraFieldInfo",
    "AllFieldInfo",
    "RuleFile",
    "RuleID",
    "EvtxFile",
)
PROFILE_YAML = "".join((f"{PROFILE_NAME}:\n", *(f'    {name}: "%{name}%"\n' for name in _PROFILE_FIELDS)))

_PROFILE_ADVICE = (
    f"run `atoami setup-tools install --tool hayabusa`, which adds the {PROFILE_NAME} profile to config/profiles.yaml"
    " (a hand-placed Hayabusa needs it added by hand, docs/design/08)"
)
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")
_MAX_ERROR_LINE = 500


def _missing_output_detail(stdout: str) -> str:
    """What Hayabusa said before writing nothing (its first ``[ERROR]`` line, which it prints with exit code 0), and what to do."""
    line = next((line for line in _ANSI_ESCAPE.sub("", stdout).splitlines() if "[ERROR]" in line), "")
    return f"{line.strip()[:_MAX_ERROR_LINE]}; {_PROFILE_ADVICE}" if line else _PROFILE_ADVICE


def read_rules_commit(rules_dir: Path) -> str | None:
    """The commit ``update-rules`` left ``rules/`` at, or None when it cannot be read.

    ``rules/`` is a git checkout of hayabusa-rules, so ``.git/HEAD`` names the commit
    directly or through a branch ref, loose or packed. Read from the files, so no git
    executable is needed.
    """
    git_dir = rules_dir / ".git"
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return head if _COMMIT_ID.fullmatch(head) else None
        ref = head.removeprefix("ref: ")
        loose = git_dir / ref
        if loose.is_file():
            commit = loose.read_text(encoding="utf-8").strip()
        else:
            packed = (git_dir / "packed-refs").read_text(encoding="utf-8").splitlines()
            commit = next((line.split(" ", 1)[0] for line in packed if line.endswith(f" {ref}")), "")
    except (OSError, UnicodeDecodeError):
        return None
    return commit if _COMMIT_ID.fullmatch(commit) else None


def unreadable_evtx_files(raw_dir: Path, evtx_dir: Path) -> list[str]:
    """The EVTX files Hayabusa's error logs under ``raw_dir`` say it could not open, once each, in the order they appear.

    Only a file under ``evtx_dir`` (the directory Hayabusa was given) counts, by its path in the artifact. The log is
    read as one text and not by line, because the tool writes a path as it is, line breaks included: a line that
    names no such file is not a report, and the line break of a real file's name does not cut its path (ADR-0242).
    Of several files that fit at one place the longest path is taken.
    """
    names = printed_files(evtx_dir)
    failed = re.compile(rf"^{re.escape(_EVTX_OPEN_FAILED)}({path_alternatives(names)})(?=\r?\n|\Z)", PATH_FLAGS)
    files: dict[str, None] = {}
    for log in sorted(raw_dir.glob(_ERROR_LOG_GLOB)):
        # As bytes: reading as text would turn a CR in a file name into a line end.
        for match in failed.finditer(log.read_bytes().decode("utf-8", "replace")):
            files[printed_file(names, match[1])] = None
    return list(files)


def run_hayabusa_on_evtx_dir(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
    """Execute Hayabusa against an EVTX directory and write JSONL output.

    Hayabusa runs in ``output_path``'s directory so that the error log it writes under its working directory stays with
    the raw output (docs/design/08「Hayabusaの起動」, ADR-0161). Its paths are absolute for that reason.
    """
    require_tool(hayabusa_path, "hayabusa")
    require_input_dir(evtx_dir, "evtx_dir")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    # -b keeps Channel as the name Windows records. Hayabusa otherwise substitutes the
    # abbreviations its rules ship in channel_abbreviations.txt (Security -> Sec), and
    # channel is part of the capability's UNIQUE key, so an abbreviated row cannot meet
    # the EvtxDumpRunner row for the same record (ADR-0017).
    try:
        completed = run_tool(
            [
                str(hayabusa_path.absolute()),
                "dfir-timeline",
                "-d",
                str(evtx_dir.absolute()),
                "-o",
                str(output_path.absolute()),
                "-t",
                "jsonl",
                "-O",
                "-p",
                PROFILE_NAME,
                "-w",
                # 4.6.0 leaves the rules that need file or registry auditing (SACL) off unless asked; every rule is used.
                "-L",
                "-b",
            ],
            tool_name="hayabusa",
            cwd=output_path.parent,
        )
    except RuntimeError as exc:
        # The fix for an old Hayabusa is an update, not a second code path for the old
        # command (docs/design/08, ADR-0281). The E_TOOL_EXEC_FAILED message carries the
        # tool's stderr, which is where these texts appear.
        if not any(text in str(exc) for text in _TOO_OLD):
            raise
        msg = f"{exc} ({_UPDATE_HINT})"
        raise RuntimeError(msg) from exc
    require_tool_output(output_path, "hayabusa", detail=_missing_output_detail(completed.stdout))


class HayabusaRunner(EvtxRunner):
    """Runner for transforming Hayabusa JSON output into normalized records."""

    tool_version_args = ("help",)
    supported_artifact_types = (ArtifactType.EVTX_DIR,)
    pending_artifact_types = MappingProxyType({ArtifactType.DISK_IMAGE: "disk_image support is not implemented yet"})
    #: 4: the dimension columns are filled from ``AllFieldInfo`` of the atoami profile (ADR-0268).
    runner_version = 4

    @classmethod
    def current_rules_digest(cls, *, tool_path: Path, runner_config: RunnerConfig | None) -> str | None:  # noqa: ARG003 -- runner_config is unused for Hayabusa
        """The commit ``update-rules`` left ``rules/`` at, beside the Hayabusa executable (docs/design/08「外部ルールのダイジェスト」)."""
        return read_rules_commit(tool_path.parent / "rules")

    @staticmethod
    def _details_payload(event: dict[str, Any]) -> dict[str, Any] | None:
        """Collect Hayabusa's detail fields into the shared ``details`` JSON object.

        Keys keep the tool's own field names and values keep their original JSON
        types, so ``json_extract()`` can reach them (docs/design/10-normalized-schema.md).
        ``BaseRunner`` serializes the returned mapping.
        """
        detail_keys = ("Details", "ExtraFieldInfo", "MitreTactics", "OtherTags")
        payload: dict[str, Any] = {}
        for key in detail_keys:
            value = first_present_value(event, (key, key.lower()))
            if value is not None:
                payload[key] = value
        return payload or None

    def read_hayabusa_events(self, hayabusa_output_path: Path) -> Iterator[dict[str, Any]]:
        """Stream Hayabusa events from JSONL, or from JSON objects written one after another, one at a time.

        Only objects are events: any other JSON value in the output is an error.
        """
        return iter_json_objects_from_file(hayabusa_output_path, objects_only=True)

    def _timeline_record(self, event: dict[str, Any], context: RunContext) -> dict[str, Any]:
        details = self._details_payload(event)
        # A correlation or count rule's row carries {"": ""}, which gives nulls; a row without the object was written by another profile.
        all_fields = event.get("AllFieldInfo")
        if not isinstance(all_fields, dict):
            msg = f"E_PARSE_FAILED: a Hayabusa row has no AllFieldInfo object; {_PROFILE_ADVICE}"
            raise ValueError(msg)  # noqa: TRY004 -- E_PARSE_FAILED, as the other rows that cannot be read

        raw_timestamp = first_present_value(event, ("Timestamp", "timestamp", "TimeCreated", "time_created"))
        if raw_timestamp is None:
            msg = "E_PARSE_DATETIME_TZ_UNKNOWN: timezone offset is required"
            raise ValueError(msg)

        timestamp, timestamp_unix_ms = utc_timestamp_and_unix_ms(str(raw_timestamp))
        raw_level = first_present_value(event, ("Level", "level", "Severity", "severity"))
        channel = str(first_present_value(event, ("Channel", "channel", "Provider", "provider")) or "")
        event_id = event_id_from_value(first_present_value(event, ("EventID", "event_id", "eventid", "Id", "id")), default=0)
        record_id = record_id_from_value(first_present_value(event, ("RecordID", "record_id", "EventRecordID", "event_record_id")))
        dimensions = extract_dimensions(channel=channel, event_id=event_id, details={"EventData": all_fields, "UserData": all_fields})
        # The tool's path of the EVTX file; run_from_evtx_dir makes it the file's path in the artifact. The profile
        # always writes it, and it is part of the row's identity, so a row without it is not read as a record.
        source_file = first_present_value(event, ("EvtxFile", "evtx_file"))
        if not isinstance(source_file, str) or not source_file.strip():
            msg = "E_PARSE_FAILED: a Hayabusa row has no EvtxFile, which the profile writes and which names the record's file"
            raise ValueError(msg)
        rule_title = str(first_present_value(event, ("RuleTitle", "rule_title", "RuleName", "rule_name")) or f"{channel}:{event_id}")
        rule_id = first_present_value(event, ("RuleID", "rule_id", "RuleId"))
        computer = str(first_present_value(event, ("Computer", "computer", "Hostname", "hostname")) or "")
        process_id = first_present_value(event, ("ProcessId", "process_id", "ProcessID", "processid"))

        # The dimension columns of these rows count rule hits, one row per matching rule, not events (docs/design/10-normalized-schema.md).
        # A process ID column holds a process ID or nothing: never a username, which would make it useless as a group_by axis.
        return {
            "_source": self.source_name,
            "_artifact_id": context.artifact_id,
            "_host_id": context.host_id,
            "action": None,
            "timestamp": timestamp,
            "timestamp_unix_ms": timestamp_unix_ms,
            "level": normalize_level(str(raw_level or "info")),
            "channel": channel,
            "event_id": event_id,
            "record_id": record_id,
            "source_file": source_file,
            "rule_title": rule_title,
            "rule_id": str(rule_id) if rule_id is not None else None,
            "computer": computer,
            "process_id": process_id_from_value(process_id),
            **dimensions,
            "details": details,
        }

    def run_from_evtx_dir(self, context: RunContext, *, hayabusa_path: Path, evtx_dir: Path) -> Path:
        """Execute Hayabusa against evtx_dir and merge normalized records."""
        require_input_dir(evtx_dir, "evtx_dir")

        raw_dir = self.raw_dir(context, "hayabusa")

        raw_output_path = raw_dir / "hayabusa_timeline.jsonl"
        run_hayabusa_on_evtx_dir(hayabusa_path=hayabusa_path, evtx_dir=evtx_dir, output_path=raw_output_path)
        events = self.read_hayabusa_events(hayabusa_output_path=raw_output_path)
        source_files = SourceFiles(evtx_dir)
        incoming = source_files.relocate(self.build_event_timeline_records(events=events, context=context))
        db_path = self._merge_and_export(context=context, incoming=incoming)
        if warning := source_files.warning(capability=context.capability, source=self.source_name):
            context.warnings.append(warning)
        context.warnings.extend(
            f"{W_EVTX_FILE_UNREADABLE}: capability={context.capability} source={self.source_name} file={file}"
            for file in unreadable_evtx_files(raw_dir, evtx_dir)
        )
        return db_path

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        return self.run_from_evtx_dir(context=context, hayabusa_path=tool_path, evtx_dir=artifact_path)
