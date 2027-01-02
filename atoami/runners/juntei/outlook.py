# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Outlook PST, OST, MSG and OFT files, read by ``juntei parse-file outlook`` (docs/design/10-normalized-schema.md 10.23).

Juntei writes every table of a file into one JSON Lines output. The item rows take their recipients, and the values only some kinds of
item have, from the other tables. Nothing here extracts an attachment.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from typing import TYPE_CHECKING, Any, ClassVar

from atoami.runners.base import BaseRunner, ChildTableRunner, RunContext
from atoami.runners.common import iter_json_objects_from_file
from atoami.runners.juntei.juntei import W_PROBLEMS, W_UNKNOWN_FIELDS, _column, _JunteiParser, _utc, _value
from atoami.runners.tool_exec import require_input_dir, require_tool, require_tool_output, run_tool
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator
    from pathlib import Path

W_FILE_UNREADABLE = "W_JUNTEI_FILE_UNREADABLE"

OUTLOOK_SUFFIXES = (".pst", ".ost", ".msg", ".oft")

# The wording of Juntei 1.5.1; tests/test_juntei_real_tool.py fails when a new version words it differently.
_NOT_PARSED = re.compile(r"^Could not parse (?P<file>.+?(?i:\.(?:pst|ost|msg|oft))): (?P<reason>.+)$")

#: The tables whose record adds values to the item it names, and the key they get in the item's ``details``.
_KIND_TABLES = {"Calendar": "calendar", "Contacts": "contact", "Tasks": "task"}
#: Fields of those records that say again what the item's own record says.
_KIND_REPEATS = frozenset({"SourceFile", "Table", "User", "FolderPath", "ItemID", "ItemType", "Subject", "CreationTime", "LastModifiedTime"})

_ITEM_FIELDS = frozenset(
    {
        "SourceFile",
        "Table",
        "User",
        "FolderPath",
        "ItemID",
        "Hidden",
        "EmbeddedIn",
        "ItemType",
        "MessageClass",
        "SubmitTime",
        "DeliveryTime",
        "CreationTime",
        "LastModifiedTime",
        "Subject",
        "SenderName",
        "SenderAddressType",
        "SenderAddress",
        "SenderSMTP-Address",
        "SentRepresentingName",
        "SentRepresentingAddress",
        "To",
        "Cc",
        "Bcc",
        "InternetMessageID",
        "InReplyTo",
        "ConversationTopic",
        "Importance",
        "Sensitivity",
        "Read",
        "Flags",
        "Size",
        "Recipients",
        "Attachments",
        "Categories",
        "BodyPreview",
        "Problems",
    }
)

_ATTACHMENT_FIELDS = frozenset(
    {
        "SourceFile",
        "Table",
        "User",
        "ItemID",
        "Index",
        "Method",
        "Filename",
        "Extension",
        "MimeType",
        "ContentID",
        "Inline",
        "Hidden",
        "Size",
        "DataSize",
        "SHA256",
        "Pathname",
        "CreationTime",
        "LastModifiedTime",
        "EmbeddedSubject",
        "ExtractedFile",
        "Problems",
    }
)

#: The parent columns of ``outlook_items``; every other field of the item's record goes to ``details``.
ITEM_COLUMNS = (
    "source_file",
    "item_id",
    "folder_path",
    "item_type",
    "message_class",
    "hidden",
    "subject",
    "sender_name",
    "sender_address",
    "to",
    "cc",
    "bcc",
    "internet_message_id",
    "in_reply_to",
    "size",
    "attachment_count",
    "body_preview",
    "problems",
    "row_index",
)

ATTACHMENT_COLUMNS = (
    "source_file",
    "item_id",
    "attachment_index",
    "method",
    "filename",
    "extension",
    "mime_type",
    "content_id",
    "inline",
    "hidden",
    "size",
    "data_size",
    "sha256",
    "pathname",
    "embedded_subject",
    "problems",
    "row_index",
)

ITEM_TIME_KINDS = ("submit_time", "delivery_time", "creation_time")


class _OutlookRunner(_JunteiParser):
    """Runs Juntei over the Outlook files of the artifact and reads the tables of its one output."""

    subcommand = "outlook"
    label = "outlook_dir"
    #: The table whose records become rows.
    table: ClassVar[str]
    renamed: ClassVar[dict[str, str]] = {}

    @staticmethod
    def is_input(path: Path) -> bool:
        return path.name.lower().endswith(OUTLOOK_SUFFIXES)

    def _read_output(self, context: RunContext, *, tool_path: Path, artifact_path: Path) -> Path | None:
        """Run Juntei and warn about the files it did not read; None when the artifact holds no Outlook file."""
        require_tool(tool_path, "juntei")
        require_input_dir(artifact_path, self.label)
        inputs = {path.relative_to(artifact_path).as_posix() for path in artifact_path.rglob("*") if path.is_file() and self.is_input(path)}
        if not inputs:
            return None
        output = self.raw_dir(context, "juntei") / "outlook.jsonl"  # type: ignore[attr-defined]
        output.unlink(missing_ok=True)
        # Exit 1 means that no file could be read, which fails the task: run_tool raises it.
        completed = run_tool(
            [str(tool_path), "parse-file", self.subcommand, "-d", str(artifact_path), "-t", "jsonl", "-o", str(output), "-C", "-q", "-K"],
            tool_name="juntei",
        )
        require_tool_output(output, "juntei")

        reasons = {
            self._relative(match["file"], artifact_path): match["reason"]
            for line in completed.stdout.splitlines()
            if (match := _NOT_PARSED.match(line))
        }
        seen: set[str] = set()
        problems: dict[str, int] = {}
        for record in self._table(output, "Files"):
            name = self._relative(record.get("SourceFile"), artifact_path)
            seen.add(name)
            if record.get("Problems"):
                problems[name] = record["Problems"]
        # A file Juntei does not recognize appears neither in the table nor in a message.
        if unread := sorted(inputs - seen):
            reason = reasons.get(unread[0], "Juntei did not recognize the file")
            context.warnings.append(self._warning(W_FILE_UNREADABLE, context, reason=reason, count=len(unread), first=unread[0]))
        if problems:
            first = min(problems)
            reason = f"Juntei counted {problems[first]} problems in a file"
            context.warnings.append(self._warning(W_PROBLEMS, context, reason=reason, count=len(problems), first=first))
        return output

    @staticmethod
    def _relative(source_file: object, artifact_path: Path) -> str:
        """Juntei names a file with the folder it was given in front."""
        folder = str(artifact_path).replace("\\", "/").rstrip("/") + "/"
        return str(source_file or "").replace("\\", "/").removeprefix(folder)

    @staticmethod
    def _table(output: Path, *tables: str) -> Iterator[dict[str, Any]]:
        invalid_lines: list[int] = []
        for record in iter_json_objects_from_file(output, invalid_lines=invalid_lines, objects_only=True):
            if record.get("Table") in tables:
                yield record
        if invalid_lines:
            msg = f"E_TOOL_OUTPUT_INVALID: juntei wrote {len(invalid_lines)} lines that are not JSON, first at line {invalid_lines[0]}: {output}"
            raise RuntimeError(msg)

    def _rows_of_table(self, context: RunContext, *, output: Path, artifact_path: Path) -> Iterator[dict[str, Any]]:
        """The records of :attr:`table` with snake_case names, the artifact's own file names and ``row_index``."""
        row_indexes: Counter[str] = Counter()
        unknown: Counter[str] = Counter()
        for source in self._table(output, self.table):
            if missing := sorted(self.fields - source.keys()):
                msg = f"E_TOOL_OUTPUT_INVALID: juntei wrote a record without {', '.join(missing)}: {output}"
                raise RuntimeError(msg)
            unknown.update(source.keys() - self.fields)
            record = {self.renamed.get(key, _column(key)): value for key, value in source.items() if key != "Table"}
            record["source_file"] = self._relative(source["SourceFile"], artifact_path)
            record["item_id"] = str(source["ItemID"])
            record["row_index"] = row_indexes[record["source_file"]]
            row_indexes[record["source_file"]] += 1
            yield record
        if unknown:
            names = sorted(unknown)
            context.warnings.append(
                self._warning(W_UNKNOWN_FIELDS, context, reason="Juntei wrote a field this runner does not know", count=len(names), first=names[0])
            )


def _address(record: dict[str, Any], name: str, address: str, smtp: str) -> str:
    """``Name <address>``, with the SMTP address where the file holds one."""
    shown = record.get(smtp) or record.get(address)
    if not shown:
        return str(record.get(name) or "")
    return f"{record[name]} <{shown}>" if record.get(name) else f"<{shown}>"


class OutlookItemsRunner(_OutlookRunner, ChildTableRunner):
    """``outlook_dir`` -> outlook_items: one parent per item of any kind, one child per time."""

    tool_version_args = ("--version",)
    supported_artifact_types = (ArtifactType.OUTLOOK_DIR,)
    merge_operation = "juntei outlook items merge"
    table = "Items"
    fields = _ITEM_FIELDS
    renamed: ClassVar[dict[str, str]] = {
        "To": "display_to",
        "Cc": "display_cc",
        "Bcc": "display_bcc",
        "Recipients": "recipient_count",
        "Attachments": "attachment_count",
    }

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        output = self._read_output(context, tool_path=tool_path, artifact_path=artifact_path)
        if output is None:
            return self._merge_and_export(context=context, incoming=())
        # Closed here, so that the lookup file goes when writing the rows fails and not when the error is dropped.
        with closing(self._item_rows(context, output=output, artifact_path=artifact_path)) as rows:
            return self._merge_and_export(context=context, incoming=rows)

    def _item_rows(self, context: RunContext, *, output: Path, artifact_path: Path) -> Generator[dict[str, Any]]:
        # The other tables can be as large as the stores, so they are looked up on disk and not held in memory.
        lookup = self.raw_dir(context, "juntei") / "lookup.sqlite"
        lookup.unlink(missing_ok=True)
        try:
            with closing(sqlite3.connect(lookup)) as conn:
                self._fill_lookup(conn, output=output, artifact_path=artifact_path)
                yield from self._joined_rows(context, conn, output=output, artifact_path=artifact_path)
        finally:
            lookup.unlink(missing_ok=True)

    def _fill_lookup(self, conn: sqlite3.Connection, *, output: Path, artifact_path: Path) -> None:
        """Store each recipient and each kind record under the file and the item it belongs to, in Juntei's order."""
        conn.execute("CREATE TABLE added (source_file TEXT, item_id TEXT, name TEXT, value TEXT)")

        def values() -> Iterator[tuple[str, str, str, str]]:
            for record in self._table(output, "Recipients", *_KIND_TABLES):
                if record["Table"] == "Recipients":
                    name = str(record.get("RecipientType") or "").lower()
                    value: object = _address(record, "Name", "Address", "SMTP-Address")
                else:
                    name = _KIND_TABLES[record["Table"]]
                    value = {_column(k): v for k, v in record.items() if k not in _KIND_REPEATS and v not in (None, "", [], {})}
                key = (self._relative(record.get("SourceFile"), artifact_path), str(record.get("ItemID")))
                yield (*key, name, json.dumps(value, ensure_ascii=False))

        conn.executemany("INSERT INTO added VALUES (?, ?, ?, ?)", values())
        conn.execute("CREATE INDEX added_item ON added (source_file, item_id)")

    def _joined_rows(self, context: RunContext, conn: sqlite3.Connection, *, output: Path, artifact_path: Path) -> Iterator[dict[str, Any]]:
        for record in self._rows_of_table(context, output=output, artifact_path=artifact_path):
            recipients: dict[str, list[str]] = {}
            kinds: dict[str, Any] = {}
            query = "SELECT name, value FROM added WHERE source_file = ? AND item_id = ? ORDER BY rowid"
            for name, value in conn.execute(query, (record["source_file"], record["item_id"])):
                if name in _KIND_TABLES.values():
                    kinds[name] = json.loads(value)
                else:
                    recipients.setdefault(name, []).append(json.loads(value))
            record.update({kind: "; ".join(names) or None for kind, names in recipients.items() if kind in ("to", "cc", "bcc")})
            record["sender_address"] = record.get("sender_smtp_address") or record.get("sender_address")
            row = self._common(context)
            row.update({column: _value(record.get(column)) for column in ITEM_COLUMNS})
            details = {k: v for k, v in record.items() if k not in ITEM_COLUMNS and v not in (None, "", [], {})}
            details.update(kinds)
            row["details"] = json.dumps(details, ensure_ascii=False, separators=(",", ":"))
            row["events"] = [(None, instant[0], kind) for kind in ITEM_TIME_KINDS if (instant := _utc(record.get(kind)))]
            yield row


class OutlookAttachmentsRunner(_OutlookRunner, BaseRunner):
    """``outlook_dir`` -> outlook_attachments: one row per attachment, without its content."""

    tool_version_args = ("--version",)
    supported_artifact_types = (ArtifactType.OUTLOOK_DIR,)
    merge_operation = "juntei outlook attachments merge"
    table = "Attachments"
    fields = _ATTACHMENT_FIELDS
    renamed: ClassVar[dict[str, str]] = {"Index": "attachment_index"}

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        output = self._read_output(context, tool_path=tool_path, artifact_path=artifact_path)
        records = self._rows_of_table(context, output=output, artifact_path=artifact_path) if output else iter(())
        return self._merge_and_export(context=context, incoming=(self._row(context, record) for record in records))

    def _row(self, context: RunContext, record: dict[str, Any]) -> dict[str, Any]:
        row = self._common(context)
        row.update({column: _value(record.get(column)) for column in ATTACHMENT_COLUMNS})
        details = {k: v for k, v in record.items() if k not in ATTACHMENT_COLUMNS and v not in (None, "", [], {})}
        row["details"] = json.dumps(details, ensure_ascii=False, separators=(",", ":"))
        return row
