# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What a cited result is pinned to, and the comparison a read makes (ADR-0260, docs/mcp/07-tool-catalog.md「観測の`locator`」).

A citation is pinned by an identity the case already keeps; nothing is run and nothing new is invented:

- a summary: the generation fingerprint of the normalized stores its call reads (``pinned``, recorded when it is cited);
- a hit in a compressed store: the ``store_id`` the hit already names (it is the run that wrote that store);
- a read of an evidence file: the digest the integrity table (or the registration of a single-file artifact) records for that file
  (``pinned.file_sha256``; ``null`` when none is recorded, which a citation says instead of inventing one).

Anything else is not pinned (the table in 07 lists each, with the reason).
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

from atoami.core.integrity import integrity_table_path, load_integrity_table
from atoami.mcp.errors import ToolFailure
from atoami.mcp.evidence_target import check_relative_path, kind_of, open_target
from atoami.mcp.read_scope import fingerprint, participating_stores
from atoami.mcp.record_sql import open_store

if TYPE_CHECKING:
    from atoami.core.integrity import TableFold
    from atoami.mcp.context import McpContext

#: What a read remembers while it answers: each question is asked once, by its own kind of key (a row's single digest and a summary's map of
#: digests are different answers about the same store and never share an entry).
Cache = dict[tuple[str, ...], Any]

_UNANSWERED = "\x00unanswered"
#: Not a change: the pin could not be checked now. The citation stays reopenable and says so.
UNVERIFIABLE = "pin_unverifiable"
_FOLDS: frozenset[TableFold] = frozenset({"tree", "image", "file"})

#: The tools whose cited result is a file (or a directory) of an artifact.
_FILE_TOOLS = ("read_evidence_file", "search_strings", "query_registry_adhoc", "list_evidence_files")


def _file_path(tool: str, locator: dict[str, Any], arguments: dict[str, Any]) -> str | None:
    """The cited file's path inside its artifact as the integrity table spells it (the tools' own normalization), or ``None`` for no file."""
    given = locator["path"] if tool in {"search_strings", "list_evidence_files"} else arguments.get("path")
    if not isinstance(given, str) or not given:
        return None
    try:
        return "/".join(check_relative_path(given))
    except ToolFailure:
        return None


class Unverifiable(Exception):  # noqa: N818 -- not an error of the record: the question has no answer right now
    """The registration or its table cannot be read or trusted at the moment, which says nothing about whether the file changed."""


def _file_digest(context: McpContext, case_id: str, host_id: str, artifact_id: str, path: str | None) -> str | None:
    """The digest the case records for ``path`` of the artifact now: from the integrity table of the current registration, or the registration
    of a single-file artifact. ``None`` when the registration says there is none (the artifact or the entry is gone, a directory, or the table
    belongs to another registration, which is a change).

    Raises :class:`Unverifiable` or :class:`ToolFailure` when the answer cannot be had at all right now (a table that cannot be read or does not
    parse, nothing to check a single file against, an unreadable file system): that is not a change.
    """
    try:
        target = open_target(context, case_id=case_id, host_id=host_id, artifact_id=artifact_id)
    except ToolFailure as failure:
        if failure.error_object.error_code == "E_INPUT_NOT_FOUND":
            return None
        raise
    table = load_integrity_table(target.case_dir, host_id, artifact_id)
    if table is None:
        if os.path.lexists(integrity_table_path(target.case_dir, host_id, artifact_id)):
            raise Unverifiable  # a table is there that cannot be read: it says nothing either way
    elif table.fold not in _FOLDS or not table.adds_up():
        raise Unverifiable  # a table whose rows do not fold into its own header cannot be trusted, either way
    elif table.artifact_sha256 != target.expected_sha256:
        return None  # a sound table of another registration: what was cited belongs to an artifact that has been replaced
    elif path is not None and table.files.get(path):
        return table.files[path]
    if kind_of(target, target.root) == "file":
        return target.expected_sha256 or None
    if table is None:
        raise Unverifiable  # no table and no single file: nothing to check against
    return None


def pin_for(context: McpContext, case_id: str, tool: str, locator: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any] | None:
    """What to record when ``tool``'s result is cited, or ``None`` when the citation carries its own identity or is not pinned."""
    if tool == "summarize_records":
        return {"stores": fingerprint(context, case_id, arguments["capability"], arguments.get("host_id"), arguments.get("artifact_id"))}
    if tool in _FILE_TOOLS and not (tool == "search_strings" and "store_id" in locator):
        artifact_id = locator["artifact_id"] if tool == "search_strings" else arguments.get("artifact_id")
        host_id = arguments.get("host_id")
        if not isinstance(host_id, str) or not isinstance(artifact_id, str):
            return {"file_sha256": None}
        try:
            return {"file_sha256": _file_digest(context, case_id, host_id, artifact_id, _file_path(tool, locator, arguments))}
        except (ToolFailure, Unverifiable):
            return {"file_sha256": None}  # nothing can be read now, so none is recorded
    return None


def _store_ids(context: McpContext, case_id: str, host_id: str, artifact_id: str) -> set[str] | None:
    """The ``store_id`` of every compression store the artifact's strings come from now (``None`` when they cannot be read)."""
    ids: set[str] = set()
    try:
        for store in participating_stores(context, case_id, "binary_strings", host_id, artifact_id):
            with closing(open_store(store.path)) as conn:
                columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(records)")}
                if "offset_space" not in columns:
                    continue
                for (raw_file,) in conn.execute("SELECT raw_file FROM records WHERE offset_space = 'compressed_store'"):
                    ids.add(_store_id(str(raw_file)))
    except (ToolFailure, sqlite3.Error, OSError):
        return None
    return ids


def _store_id(raw_file: str) -> str:
    """The mark of the run that published the TSV (``search_strings`` names a store by it)."""
    name = raw_file.rsplit("/", 1)[-1]
    return name.removesuffix(".tsv").rsplit(".", 1)[-1]


def _remembered(cache: Cache, key: tuple[str, ...], ask: Any) -> Any:  # noqa: ANN401 -- whatever the question answers
    if key not in cache:
        cache[key] = ask()
    return cache[key]


def changed(  # noqa: C901, PLR0911, PLR0913, PLR0917 -- one citation is fully described by these
    context: McpContext,
    case_id: str,
    tool: str,
    locator: dict[str, Any],
    arguments: dict[str, Any],
    pinned: dict[str, Any] | None,
    cache: Cache,
) -> str | None:
    """The reopen marker for a non-row citation whose pinned identity no longer holds, else ``None``. A file pin that cannot be checked now is :data:`UNVERIFIABLE`, which is not a change."""
    if tool == "summarize_records" and pinned is not None and "stores" in pinned:
        key = ("summary", arguments["capability"], str(arguments.get("host_id")), str(arguments.get("artifact_id")))

        def ask() -> str | None:
            try:
                return json.dumps(
                    fingerprint(context, case_id, arguments["capability"], arguments.get("host_id"), arguments.get("artifact_id")), sort_keys=True
                )
            except ToolFailure:
                return None

        now = _remembered(cache, key, ask)
        return "store_generation_changed" if now is not None and now != json.dumps(pinned["stores"], sort_keys=True) else None
    if tool == "search_strings" and "store_id" in locator:
        host_id = arguments.get("host_id")
        if not isinstance(host_id, str):
            return None
        ids = _remembered(
            cache, ("store_ids", host_id, locator["artifact_id"]), lambda: _store_ids(context, case_id, host_id, locator["artifact_id"])
        )
        return "store_generation_changed" if ids is not None and locator["store_id"] not in ids else None
    if tool in _FILE_TOOLS and pinned is not None and pinned.get("file_sha256"):
        host_id = arguments.get("host_id")
        artifact_id = locator["artifact_id"] if tool == "search_strings" else arguments.get("artifact_id")
        path = _file_path(tool, locator, arguments)
        if not isinstance(host_id, str) or not isinstance(artifact_id, str):
            return None

        def ask() -> str | None:
            try:
                return _file_digest(context, case_id, host_id, artifact_id, path)
            except (ToolFailure, Unverifiable):
                return _UNANSWERED  # cannot be checked now: neither the same nor changed

        now = _remembered(cache, ("file", host_id, artifact_id, path or ""), ask)
        if now == _UNANSWERED:
            return UNVERIFIABLE
        return "artifact_changed" if now != pinned["file_sha256"] else None
    return None


def row_key(capability: str, host_id: str, artifact_id: str) -> tuple[str, ...]:
    return ("row", capability, host_id, artifact_id)


__all__ = ["UNVERIFIABLE", "Cache", "changed", "pin_for", "row_key"]
