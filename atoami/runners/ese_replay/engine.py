# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Applying the records of ESE transaction logs to a copy of a database, as the engine's own recovery does.

Recovery works in two steps: it redoes every logged change to a page whose ``dbtime`` shows it has not had the change, and
it then undoes the transactions still open at the end of the log. This module does the same for the record types listed as
:data:`~atoami.runners.ese_replay.records.Class.APPLY`. The procedure is the one the Extensible Storage Engine
source documents (``_log/logredo.cxx``, ``ver.cxx``, ``node.cxx``, ``bt.cxx``).

Where the engine's page layout is an implementation detail that nothing reading rows depends on (how much free space a page
keeps between lines, which prefix a page shares), this module chooses its own; the rows are the same.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from atoami.core.operation_control import raise_if_canceled
from atoami.runners.ese_replay import compression
from atoami.runners.ese_replay import records as rec
from atoami.runners.ese_replay.page import (
    FLAG_EMPTY,
    FLAG_LEAF,
    FLAG_ROOT,
    FLAG_SPACE_TREE,
    FLAGS_OF_A_NEW_PAGE,
    NODE_COMPRESSED,
    NODE_DELETED,
    NODE_VERSION,
    Line,
    Page,
    PageFormatError,
)
from atoami.runners.ese_replay.records import Class

if TYPE_CHECKING:
    from collections.abc import Iterable

    from atoami.runners.ese_replay.database import DatabaseHeader, PageFile
    from atoami.runners.ese_replay.logfile import LogHeader, LogRecord

# --- record fields (offsets from the start of the record) ----------------------------------------------------------------
_PAGE_FLAG_VERSIONED = 0x01
_PAGE_FLAG_UNIQUE = 0x04
_OPER_INSERT, _OPER_REPLACE, _OPER_FLAG_DELETE, _OPER_DELTA, _OPER_DELTA64 = 1, 2, 3, 4, 9
_SPLIT_VERTICAL, _SPLIT_RIGHT, _SPLIT_APPEND = 0, 1, 2
_SPLIT_NONE, _SPLIT_INSERT, _SPLIT_REPLACE, _SPLIT_FLAG_INSERT_AND_REPLACE = 0, 1, 2, 3
_SMALL_SPACE_PAGES = 32  # the most pages a tree of a single extent maps with its bit map


class ReplayAbortError(Exception):
    """The replay cannot continue; the text is the reason the warning gives."""


def _u16(data: bytes, offset: int) -> int:
    return struct.unpack_from("<H", data, offset)[0]


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


def _u64(data: bytes, offset: int) -> int:
    return struct.unpack_from("<Q", data, offset)[0]


@dataclass(slots=True)
class _Node:
    """The fields every record that names a node shares (``LRNODE_``)."""

    procid: int
    dbid: int
    pgno: int
    dbtime: int
    dbtime_before: int
    level: int
    iline: int
    flags: int
    rceid: int
    pgno_fdp: int

    @property
    def versioned(self) -> bool:
        return bool(self.flags & _PAGE_FLAG_VERSIONED)

    @property
    def unique(self) -> bool:
        return bool(self.flags & _PAGE_FLAG_UNIQUE)


def _node(data: bytes) -> _Node:
    return _Node(
        procid=_u16(data, 1),
        dbid=data[3],
        pgno=_u32(data, 4),
        dbtime=_u64(data, 8),
        dbtime_before=_u64(data, 16),
        level=data[28],
        iline=_u16(data, 29),
        flags=data[31],
        rceid=_u32(data, 32),
        pgno_fdp=_u32(data, 36),
    )


@dataclass(slots=True)
class _Rce:
    """What is needed to undo one operation of a transaction that has not committed (the engine's version store entry)."""

    rceid: int
    oper: int
    level: int
    pgno_fdp: int
    key: bytes
    data: bytes = b""
    before: bytes | None = None
    delta: int = 0
    offset: int = 0
    #: The operation was found already on its page, so the value to restore is in a later ``UndoInfo`` record.
    pending: bool = False


@dataclass(slots=True)
class _Session:
    """The state the engine keeps per session (process id): its transaction level and the operations it can still undo."""

    level: int = 0
    started: bool = False
    rces: list[_Rce] = field(default_factory=list)
    macros: dict[int, list[bytes]] = field(default_factory=dict)


# --- lines -----------------------------------------------------------------------------------------------------------------
def line_parts(page: Page, line: Line) -> tuple[bytes, bytes]:
    """(full key, data) of a line."""
    data = line.data
    offset = 0
    prefix = b""
    if line.flags & NODE_COMPRESSED:
        prefix = page.key_prefix[: _u16(data, 0) & 0x1FFF]
        offset = 2
    suffix_length = _u16(data, offset) & 0x1FFF
    suffix = data[offset + 2 : offset + 2 + suffix_length]
    return prefix + suffix, data[offset + 2 + suffix_length :]


def build_line(page: Page, key: bytes, data: bytes, flags: int) -> Line:
    """A line holding ``key`` and ``data``, compressed against the page's key prefix when the keys share enough."""
    shared = _common(key, page.key_prefix)
    if shared > 2:  # noqa: PLR2004 -- a shorter prefix costs more than it saves
        return Line((flags | NODE_COMPRESSED), struct.pack("<HH", shared, len(key) - shared) + key[shared:] + data)
    return Line(flags & ~NODE_COMPRESSED, struct.pack("<H", len(key)) + key + data)


def _common(left: bytes, right: bytes) -> int:
    count = 0
    for a, b in zip(left, right, strict=False):
        if a != b:
            break
        count += 1
    return count


def _recompress(page: Page, entries: list[tuple[bytes, bytes, int]], prefix: bytes = b"") -> None:
    """Set the lines of a page from full keys, compressing each against the page's key prefix (a non-root page's tag 0)."""
    if not page.is_root:
        page.external_header = prefix
    page.lines = [build_line(page, key, data, flags) for key, data, flags in entries]


def page_entries(page: Page) -> list[tuple[bytes, bytes, int]]:
    """The lines of a page as (full key, data, node flags)."""
    out = []
    for line in page.lines:
        key, data = line_parts(page, line)
        out.append((key, data, line.flags & ~NODE_COMPRESSED))
    return out


class Replay:
    """Replays log records onto the pages of one database."""

    def __init__(self, pages: PageFile, header: DatabaseHeader) -> None:
        self.pages = pages
        self.header = header
        self._attached: dict[int, bytes] = {}
        self._sessions: dict[int, _Session] = {}
        self._lgpos = (0, 0, 0)
        self._pending_info: dict[int, _Rce] = {}

    # ---- driving -------------------------------------------------------------------------------------------------------
    def run(self, logs: Iterable[tuple[LogHeader, Iterable[LogRecord]]]) -> None:
        """Redo every record of ``logs`` in order, then undo what is left open."""
        for log_header, records in logs:
            raise_if_canceled("replaying the ESE transaction logs")
            self._attached = dict(log_header.attached)
            for record in records:
                self._lgpos = (record.generation, record.segment, record.offset)
                self.apply(record.data)
        self._undo_open_transactions()

    def apply(self, data: bytes) -> None:
        """Redo one record."""
        record_type = data[0]
        record_class = rec.CLASSES.get(record_type)
        if record_class is None:
            msg = f"the log holds a record of type {record_type}, which the engine does not define"
            raise ReplayAbortError(msg)
        if record_class is Class.SKIP:
            return
        if record_class is Class.ATTACH:
            self._attach(data)
        elif record_class is Class.DELIMIT:
            self._delimit(data)
        elif record_class is Class.UNSUPPORTED:
            if self._record_is_ours(data):
                msg = f"the log holds a record of type {record_type} ({rec.NAMES[record_type]}), which is not applied"
                raise ReplayAbortError(msg)
        else:
            self._redo(data)

    # ---- which database a record is for ---------------------------------------------------------------------------------
    def _is_ours(self, dbid: int) -> bool:
        return self._attached.get(dbid) == self.header.sign_db and self._lgpos > self.header.attach

    def _record_is_ours(self, data: bytes) -> bool:
        """Whether a record of a type that is not applied is for the database being replayed (it matters only then)."""
        dbid = data[9] if data[0] == rec.ROOT_PAGE_MOVE else data[3]
        return self._attached.get(dbid) == self.header.sign_db

    def _attach(self, data: bytes) -> None:
        record_type = data[0]
        if record_type == rec.CREATE_DB:
            self._attached[data[3]] = bytes(data[12:40])
        elif record_type == rec.ATTACH_DB:
            self._attached[data[3]] = bytes(data[16:44])
        elif record_type == rec.DETACH_DB:
            self._attached.pop(data[3], None)

    # ---- transactions --------------------------------------------------------------------------------------------------
    def _session(self, procid: int) -> _Session:
        return self._sessions.setdefault(procid, _Session())

    def _delimit(self, data: bytes) -> None:  # noqa: C901 -- one branch for each kind of transaction record
        record_type = data[0]
        session = self._session(_u16(data, 1))
        if record_type in {rec.BEGIN, rec.BEGIN0, rec.BEGIN_DT}:
            begin_from, count = data[3] & 0x0F, data[3] >> 4
            if session.started or begin_from == 0:
                session.started = True
                session.level = begin_from + count
        elif record_type == rec.REFRESH:
            if session.started:
                session.level = 1
        elif record_type in {rec.COMMIT, rec.COMMIT0}:
            if session.started:
                self._commit_to(session, data[3])
        elif record_type == rec.ROLLBACK:
            if session.started:
                self._rollback(session, data[3])
        elif record_type == rec.MACRO_BEGIN:
            session.macros[_u64(data, 3)] = []
        elif record_type in {rec.MACRO_COMMIT, rec.MACRO_ABORT}:
            dbtime = _u64(data, 3)
            stored = session.macros.pop(dbtime, [])
            if record_type == rec.MACRO_COMMIT and session.started and stored:
                self._run_macro(session, stored)

    @staticmethod
    def _commit_to(session: _Session, level: int) -> None:
        session.level = min(session.level, level)
        if level == 0:
            session.rces.clear()
            return
        for rce in session.rces:
            rce.level = min(rce.level, level)

    @staticmethod
    def _rollback(session: _Session, levels: int) -> None:
        new_level = max(0, session.level - levels)
        session.rces = [rce for rce in session.rces if rce.level <= new_level]
        session.level = new_level

    # ---- page operations -----------------------------------------------------------------------------------------------
    def _redo(self, data: bytes) -> None:  # noqa: PLR0911 -- the kinds of record that are not a node operation each return early
        record_type = data[0]
        if record_type == rec.NEW_PAGE:
            self._new_page(data)
            return
        if record_type in {rec.SPLIT2, rec.MERGE2}:
            self._store_macro(data)
            return
        if record_type in {rec.CREATE_SINGLE_EXTENT_FDP, rec.CREATE_MULTI_EXTENT_FDP}:
            self._create_fdp(data)
            return
        if record_type == rec.CONVERT_FDP2:
            self._convert_fdp(data)
            return
        node = _node(data)
        if not self._is_ours(node.dbid):
            return
        if record_type == rec.UNDO_INFO:
            self._undo_info(node, data)  # written by whichever session flushed the page, not by the operation's own
            return
        session = self._session(node.procid)
        if not session.started:
            return
        if node.dbtime in session.macros:
            session.macros[node.dbtime].append(data)
            return
        self._node_operation(session, node, data)

    def _create_fdp(self, data: bytes) -> None:
        """A new tree: its root page, and for a tree of several extents the roots of its two space trees."""
        procid, dbid, root, dbtime = _u16(data, 1), data[3], _u32(data, 4), _u64(data, 8)
        if not self._is_ours(dbid) or not self._session(procid).started:
            return
        unique = bool(data[31] & _PAGE_FLAG_UNIQUE)
        objid, parent = _u32(data, 32), _u32(data, 36 if data[0] == rec.CREATE_SINGLE_EXTENT_FDP else 44)
        multiple = data[0] == rec.CREATE_MULTI_EXTENT_FDP
        pgno_oe, pgno_ae = (_u32(data, 36), _u32(data, 40)) if multiple else (0, 0)
        extents, page_flags = (_u32(data, 48), _u32(data, 52)) if multiple else (_u32(data, 40), _u32(data, 44))
        page = self.pages.get(root)
        if page.dbtime < dbtime:
            header = struct.pack(
                "<iIBxxxI", extents, parent, (0x01 if multiple else 0) | (0 if unique else 0x02), pgno_oe if multiple else _avail_bits(extents)
            )
            fresh = Page(
                size=page.size,
                dbtime=dbtime,
                objid=objid,
                flags=page_flags | FLAG_ROOT | FLAG_LEAF | FLAGS_OF_A_NEW_PAGE,
                number=root,
                external_header=header,
            )
            self.pages.put(root, fresh)
        if multiple:
            self._create_space_tree(pgno_oe, objid, dbtime, page_flags, last=root + extents - 1, count=extents)
            self._create_space_tree(pgno_ae, objid, dbtime, page_flags, last=root + extents - 1, count=extents - 3)

    def _convert_fdp(self, data: bytes) -> None:
        """A tree of one extent becomes a tree of several: it gets the two space trees and a new space header."""
        procid, dbid, root, dbtime, dbtime_before = _u16(data, 1), data[3], _u32(data, 4), _u64(data, 8), _u64(data, 16)
        if not self._is_ours(dbid) or not self._session(procid).started:
            return
        objid, pgno_oe, pgno_ae, parent, secondary_first = (_u32(data, offset) for offset in (32, 36, 40, 44, 48))
        primary, secondary, avail, page_flags = (_u32(data, offset) for offset in (52, 56, 60, 64))
        unique = bool(data[31] & _PAGE_FLAG_UNIQUE)
        root_page = self.pages.get(root)
        if _redo_needed(root_page, dbtime, dbtime_before, root):
            flags = 0x01 | (0 if unique else 0x02)
            root_page.external_header = struct.pack("<iIBxxxI", primary, parent, flags, secondary_first)
            root_page.dbtime = dbtime
            self.pages.touch(root)
        last_secondary = secondary_first + secondary - 1
        oe_nodes = [(last_secondary, secondary), (root + primary - 1, primary)]
        ae_nodes = [(root + primary - 1 - 0, 0)][:0] + _convert_extents(primary, root, avail)
        if secondary - 2:
            ae_nodes.append((last_secondary, secondary - 2))
        for number, nodes in ((pgno_oe, oe_nodes), (pgno_ae, ae_nodes)):
            page = self.pages.get(number)
            if page.dbtime >= dbtime:
                continue
            fresh = Page(
                size=page.size,
                dbtime=dbtime,
                objid=objid,
                flags=page_flags | FLAG_ROOT | FLAG_LEAF | FLAG_SPACE_TREE | FLAGS_OF_A_NEW_PAGE,
                number=number,
                external_header=bytes(16),
            )
            for last, count in sorted(nodes):
                fresh.lines.append(build_line(fresh, struct.pack(">I", last), struct.pack("<I", count), 0))
            self.pages.put(number, fresh)

    def _create_space_tree(self, number: int, objid: int, dbtime: int, page_flags: int, *, last: int, count: int) -> None:  # noqa: PLR0913 -- the fields of a new tree's page
        page = self.pages.get(number)
        if page.dbtime >= dbtime:
            return
        fresh = Page(
            size=page.size,
            dbtime=dbtime,
            objid=objid,
            flags=page_flags | FLAG_ROOT | FLAG_LEAF | FLAG_SPACE_TREE | FLAGS_OF_A_NEW_PAGE,
            number=number,
            external_header=bytes(16),
        )
        if count:
            fresh.lines.append(build_line(fresh, struct.pack(">I", last), struct.pack("<I", count), 0))
        self.pages.put(number, fresh)

    def _store_macro(self, data: bytes) -> None:
        procid, dbid, dbtime = _u16(data, 1), data[3], _u64(data, 8)
        session = self._session(procid)
        if not session.started or not self._is_ours(dbid):
            return
        if dbtime not in session.macros:
            msg = "a page split or merge outside a macro operation"
            raise ReplayAbortError(msg)
        session.macros[dbtime].append(data)

    def _page_state(self, number: int, node: _Node) -> tuple[Page, bool]:
        """The page and whether the record still has to be applied to it; a ``dbtime`` that fits neither way aborts."""
        try:
            page = self.pages.get(number)
        except PageFormatError as error:
            msg = f"page {number} cannot be read: {error}"
            raise ReplayAbortError(msg) from error
        if page.dbtime >= node.dbtime:
            return page, False
        if page.dbtime != node.dbtime_before:
            msg = (
                f"dbtime of page {number} is {page.dbtime}, which is neither the record's before ({node.dbtime_before}) nor its after ({node.dbtime})"
            )
            raise ReplayAbortError(msg)
        return page, True

    def _node_operation(self, session: _Session, node: _Node, data: bytes) -> None:
        record_type = data[0]
        page, needed = self._page_state(node.pgno, node)
        handler = self._HANDLERS[record_type]
        handler(self, session, node, data, page, needed)
        if needed:
            page.dbtime = node.dbtime
            self.pages.touch(node.pgno)

    def _line(self, page: Page, node: _Node) -> Line:
        if node.iline >= len(page.lines):
            msg = f"page {node.pgno} has no line {node.iline}"
            raise ReplayAbortError(msg)
        return page.lines[node.iline]

    def register(self, session: _Session, node: _Node, oper: int, key: bytes, **fields: object) -> _Rce:
        rce = _Rce(rceid=node.rceid, oper=oper, level=node.level, pgno_fdp=node.pgno_fdp, key=key, **fields)  # type: ignore[arg-type]
        session.rces.append(rce)
        return rce

    def bookmark(self, node: _Node, key: bytes, data: bytes) -> tuple[bytes, bytes]:
        return key, (b"" if node.unique else data)

    def _insert(self, session: _Session, node: _Node, data: bytes, page: Page, needed: bool) -> None:  # noqa: FBT001
        suffix_length, prefix_length, data_length = _u16(data, 44), _u16(data, 46), _u16(data, 48)
        body = data[50:]
        key = body[: prefix_length + suffix_length]
        value = body[prefix_length + suffix_length : prefix_length + suffix_length + data_length]
        if node.versioned:
            bm_key, bm_data = self.bookmark(node, key, value)
            self.register(session, node, _OPER_INSERT, bm_key, data=bm_data)
        if needed:
            flags = NODE_VERSION if node.versioned else 0
            page.lines.insert(node.iline, build_line(page, key, value, flags))

    def _flag_insert(self, session: _Session, node: _Node, data: bytes, page: Page, needed: bool) -> None:  # noqa: FBT001
        key_length, data_length = _u16(data, 44), _u16(data, 46)
        key = data[48 : 48 + key_length]
        value = data[48 + key_length : 48 + key_length + data_length]
        if node.versioned:
            bm_key, bm_data = self.bookmark(node, key, value)
            self.register(session, node, _OPER_INSERT, bm_key, data=bm_data)
        if needed:
            line = self._line(page, node)
            line.flags = (line.flags & ~NODE_DELETED) | (NODE_VERSION if node.versioned else 0)

    def _flag_insert_and_replace(self, session: _Session, node: _Node, data: bytes, page: Page, needed: bool) -> None:  # noqa: FBT001
        key_length, data_length = _u16(data, 44), _u16(data, 46)
        rceid_replace = _u32(data, 48)
        key = data[52 : 52 + key_length]
        value = data[52 + key_length : 52 + key_length + data_length]
        if node.versioned:
            bm_key, bm_data = self.bookmark(node, key, value)
            self.register(session, node, _OPER_INSERT, bm_key, data=bm_data)
        if needed:
            line = self._line(page, node)
            old_key, old_value = line_parts(page, line)
            if node.versioned:
                replace = _Rce(rceid_replace, _OPER_REPLACE, node.level, node.pgno_fdp, old_key, before=old_value)
                session.rces.append(replace)
            page.lines[node.iline] = build_line(page, old_key, value, (line.flags & ~NODE_DELETED) | (NODE_VERSION if node.versioned else 0))
        elif node.versioned:
            self.defer(session, _Rce(rceid_replace, _OPER_REPLACE, node.level, node.pgno_fdp, b"", pending=True))

    def _replace(self, session: _Session, node: _Node, data: bytes, page: Page, needed: bool) -> None:  # noqa: FBT001
        size = _u16(data, 44) & 0x7FFF
        diff2 = bool(_u16(data, 44) & 0x8000)
        new_size = _u16(data, 48)
        body = data[50 : 50 + size]
        if not needed:
            if node.versioned:
                self.defer(session, _Rce(node.rceid, _OPER_REPLACE, node.level, node.pgno_fdp, b"", pending=True))
            return
        line = self._line(page, node)
        key, old_value = line_parts(page, line)
        new_value = apply_diff(body, old_value, diff2=diff2) if data[0] == rec.REPLACE_D else body
        if len(new_value) != new_size:
            msg = f"the replaced data of page {node.pgno} has {len(new_value)} bytes, not the {new_size} the record states"
            raise ReplayAbortError(msg)
        if node.versioned:
            bm_key, bm_data = self.bookmark(node, key, old_value)
            self.register(session, node, _OPER_REPLACE, bm_key, data=bm_data, before=old_value)
        page.lines[node.iline] = build_line(page, key, new_value, line.flags | (NODE_VERSION if node.versioned else 0))

    def _flag_delete(self, session: _Session, node: _Node, data: bytes, page: Page, needed: bool) -> None:  # noqa: ARG002, FBT001
        if not needed:
            if node.versioned:
                self.defer(session, _Rce(node.rceid, _OPER_FLAG_DELETE, node.level, node.pgno_fdp, b"", pending=True))
            return
        line = self._line(page, node)
        key, value = line_parts(page, line)
        if node.versioned:
            bm_key, bm_data = self.bookmark(node, key, value)
            self.register(session, node, _OPER_FLAG_DELETE, bm_key, data=bm_data)
        line.flags |= NODE_DELETED | (NODE_VERSION if node.versioned else 0)

    def _delete(self, session: _Session, node: _Node, data: bytes, page: Page, needed: bool) -> None:  # noqa: ARG002, FBT001
        if needed:
            self._line(page, node)
            del page.lines[node.iline]

    def _delta(self, session: _Session, node: _Node, data: bytes, page: Page, needed: bool) -> None:  # noqa: FBT001
        wide = data[0] == rec.DELTA64
        key_length, data_length = _u16(data, 44), _u16(data, 46)
        delta = struct.unpack_from("<q" if wide else "<i", data, 48)[0]
        size = 8 if wide else 4
        offset = _u16(data, 48 + size)
        tail = data[50 + size :]
        if node.versioned:
            self.register(
                session,
                node,
                _OPER_DELTA64 if wide else _OPER_DELTA,
                tail[:key_length],
                data=tail[key_length : key_length + data_length] if not node.unique else b"",
                delta=delta,
                offset=offset,
            )
        if needed:
            self._apply_delta(page, node.iline, offset, delta, wide=wide)

    def _apply_delta(self, page: Page, iline: int, offset: int, delta: int, *, wide: bool) -> None:
        line = page.lines[iline]
        key, value = line_parts(page, line)
        size = 8 if wide else 4
        if offset + size > len(value):
            msg = f"a delta reaches past the data of a line of page {page.number}"
            raise ReplayAbortError(msg)
        fmt = "<q" if wide else "<i"
        current = struct.unpack_from(fmt, value, offset)[0]
        bits = size * 8
        updated = (current + delta + (1 << (bits - 1))) % (1 << bits) - (1 << (bits - 1))
        patched = value[:offset] + struct.pack(fmt, updated) + value[offset + size :]
        page.lines[iline] = build_line(page, key, patched, line.flags)

    def _set_external_header(self, session: _Session, node: _Node, data: bytes, page: Page, needed: bool) -> None:  # noqa: ARG002, FBT001
        if needed:
            page.external_header = bytes(data[46 : 46 + _u16(data, 44)])

    def _undo(self, session: _Session, node: _Node, data: bytes, page: Page, needed: bool) -> None:  # noqa: ARG002, FBT001
        rce = next((candidate for candidate in session.rces if candidate.rceid == node.rceid), None)
        if rce is None:
            if needed:
                msg = f"an undo record names the operation {node.rceid}, which the replay did not see"
                raise ReplayAbortError(msg)
            return
        if needed:
            self._undo_on_page(page, node.iline, rce)
        session.rces.remove(rce)

    def _undo_info(self, node: _Node, data: bytes) -> None:
        # The record gives the value to restore for an operation the replay found already applied (its rceid was deferred).
        rce = self._pending_info.pop(node.rceid, None)
        if rce is None:
            return
        key_length, data_length, oper = _u16(data, 44), _u16(data, 46), _u16(data, 48)
        before_length = _u16(data, 54)
        body = data[56:]
        rce.key = bytes(body[:key_length])
        rce.data = bytes(body[key_length : key_length + data_length])
        if oper == _OPER_REPLACE:
            start = key_length + data_length
            rce.before = bytes(body[start : start + before_length])
        rce.pending = False

    def defer(self, session: _Session, rce: _Rce) -> None:
        session.rces.append(rce)
        self._pending_info[rce.rceid] = rce

    # ---- undoing -------------------------------------------------------------------------------------------------------
    def _undo_on_page(self, page: Page, iline: int, rce: _Rce) -> None:
        line = page.lines[iline]
        if rce.oper == _OPER_INSERT:
            line.flags |= NODE_DELETED
        elif rce.oper == _OPER_FLAG_DELETE:
            line.flags &= ~NODE_DELETED
        elif rce.oper == _OPER_REPLACE:
            if rce.before is None:
                msg = "the value to restore for an operation is not in the log"
                raise ReplayAbortError(msg)
            key, _ = line_parts(page, line)
            page.lines[iline] = build_line(page, key, rce.before, line.flags)
        else:
            self._apply_delta(page, iline, rce.offset, -rce.delta, wide=rce.oper == _OPER_DELTA64)
        self.pages.touch(page.number)

    def _undo_open_transactions(self) -> None:
        for session in self._sessions.values():
            for rce in reversed(session.rces):
                if rce.pending:
                    msg = "a transaction left open at the end of the log has an operation whose value is not in the log"
                    raise ReplayAbortError(msg)
                self._undo_by_bookmark(rce)
            session.rces.clear()

    def _undo_by_bookmark(self, rce: _Rce) -> None:
        located = self._seek(rce.pgno_fdp, rce.key, rce.data)
        if located is None:
            msg = "an operation to undo names a node the tree does not hold"
            raise ReplayAbortError(msg)
        page, iline = located
        self._undo_on_page(page, iline, rce)

    def _seek(self, root: int, key: bytes, bookmark_data: bytes) -> tuple[Page, int] | None:
        """The leaf page and line of the node with ``key`` (and ``bookmark_data`` in a tree whose keys repeat)."""
        number = root
        for _ in range(64):
            try:
                page = self.pages.get(number)
            except PageFormatError:
                return None
            if page.is_leaf:
                for index, line in enumerate(page.lines):
                    line_key, line_data = line_parts(page, line)
                    if line_key == key and (not bookmark_data or line_data == bookmark_data):
                        return page, index
                return None
            child = None
            for line in page.lines:
                line_key, line_data = line_parts(page, line)
                if not line_key or key < line_key:  # a node's key bounds the keys of its child from above, exclusively
                    child = _u32(line_data, 0)
                    break
            if child is None:
                return None
            number = child
        return None

    # ---- new pages, splits ---------------------------------------------------------------------------------------------
    def _new_page(self, data: bytes) -> None:
        procid, dbid, pgno, objid, dbtime = _u16(data, 1), data[3], _u32(data, 4), _u32(data, 8), _u64(data, 12)
        if not self._is_ours(dbid) or not self._session(procid).started:
            return
        page = self.pages.get(pgno)
        if page.dbtime < dbtime:
            fresh = Page(size=page.size, dbtime=dbtime, objid=objid, flags=FLAGS_OF_A_NEW_PAGE, number=pgno)
            self.pages.put(pgno, fresh)

    def _run_macro(self, session: _Session, stored: list[bytes]) -> None:
        splits = [data for data in stored if data[0] == rec.SPLIT2]
        merges = [data for data in stored if data[0] == rec.MERGE2]
        others = [data for data in stored if data[0] not in {rec.SPLIT2, rec.MERGE2}]
        if merges and not splits and not others:
            run_merge_macro(self, merges)
        elif splits and not merges:
            run_split_macro(self, session, splits, others)
        else:
            msg = "a macro operation of a kind that is not applied"
            raise ReplayAbortError(msg)

    _HANDLERS = {  # noqa: RUF012 -- a table of the class
        rec.INSERT: _insert,
        rec.FLAG_INSERT: _flag_insert,
        rec.FLAG_INSERT_AND_REPLACE_DATA: _flag_insert_and_replace,
        rec.REPLACE: _replace,
        rec.REPLACE_D: _replace,
        rec.FLAG_DELETE: _flag_delete,
        rec.DELETE: _delete,
        rec.DELTA: _delta,
        rec.DELTA64: _delta,
        rec.SET_EXTERNAL_HEADER: _set_external_header,
        rec.UNDO: _undo,
    }


def _convert_extents(primary: int, root: int, avail: int) -> list[tuple[int, int]]:
    """The runs of free pages a single-extent tree records in its bit map, as (last page, page count); the engine's order."""
    extents: list[list[int]] = []
    bit = 0x80000000
    if primary - 1 > _SMALL_SPACE_PAGES:
        extents.append([root + primary - 1, primary - _SMALL_SPACE_PAGES - 1])
        page = root + _SMALL_SPACE_PAGES
    else:
        page = root + _SMALL_SPACE_PAGES
        while bit and not extents:
            if bit & avail:
                extents.append([page, 1])
            page -= 1
            bit >>= 1
    while bit:
        if bit & avail:
            first = extents[-1][0] - extents[-1][1] + 1
            if first - 1 == page:
                extents[-1][1] += 1
            else:
                extents.append([page, 1])
        page -= 1
        bit >>= 1
    return [(last, count) for last, count in extents]


def _avail_bits(extents: int) -> int:
    """The bit map of the free pages of a tree made of one extent: one bit for each page after the root, set from the top."""
    if extents > 32:  # noqa: PLR2004 -- the most pages the single-extent format can map
        return 0xFFFFFFFF
    bits = 0
    for _ in range(extents - 1):
        bits = (bits << 1) + 1
    return bits


def apply_diff(diff: bytes, old: bytes, *, diff2: bool) -> bytes:
    """The data a ``ReplaceD`` record produces from the node's current ``old`` data and its ``diff``.

    A diff is a list of runs, each a header, the length of the new bytes and, for a replacement, the length of the old bytes
    it replaces, then the new bytes; what lies between runs is copied from ``old``.
    """
    out = bytearray()
    cursor = 0  # in old
    position = 0
    while position < len(diff):
        if diff2:
            offset, flags = _u16(diff, position), diff[position + 2]
            position += 3
            two_bytes, same_length, insert = bool(flags & 0x80), bool(flags & 0x20), bool(flags & 0x40)
        else:
            bits = _u16(diff, position)
            position += 2
            offset = bits & 0x1FFF
            two_bytes, same_length, insert = bool(bits & 0x8000), bool(bits & 0x2000), bool(bits & 0x4000)
        out += old[cursor:offset]
        cursor = max(cursor, offset)
        new_length = _u16(diff, position) if two_bytes else diff[position]
        position += 2 if two_bytes else 1
        if insert:
            old_length = 0
        elif same_length:
            old_length = new_length
        else:
            old_length = _u16(diff, position) if two_bytes else diff[position]
            position += 2 if two_bytes else 1
        out += diff[position : position + new_length]
        position += new_length
        cursor += old_length
    out += old[cursor:]
    return bytes(out)


@dataclass(slots=True)
class _Split:
    """One ``Split2`` record: a page of the path from the root to the leaf that is split, or only receives a separator."""

    record: bytes
    pgno: int
    dbtime: int
    dbtime_before: int
    pgno_new: int
    pgno_right: int
    dbtime_right_before: int
    split_type: int
    split_oper: int
    iline_oper: int
    iline_split: int
    lines: int
    new_page_flags: int
    split_page_flags: int
    objid: int
    parent_key: bytes
    prefix_new: bytes
    prefix_line_new: int
    before_image: bytes
    image_flags: int

    @classmethod
    def parse(cls, data: bytes) -> _Split:
        key_length, old_prefix, new_prefix = _u16(data, 100), _u16(data, 96), _u16(data, 98)
        image_length = _u32(data, 106)
        tail = 110
        return cls(
            record=data,
            pgno=_u32(data, 4),
            dbtime=_u64(data, 8),
            dbtime_before=_u64(data, 16),
            pgno_new=_u32(data, 32),
            pgno_right=_u32(data, 36),
            dbtime_right_before=_u64(data, 40),
            split_type=data[68],
            split_oper=data[69],
            iline_oper=_u16(data, 70),
            iline_split=_u16(data, 72),
            lines=_u16(data, 74),
            new_page_flags=_u32(data, 76),
            split_page_flags=_u32(data, 80),
            objid=_u32(data, 64),
            parent_key=bytes(data[tail : tail + key_length]),
            prefix_new=bytes(data[tail + key_length + old_prefix : tail + key_length + old_prefix + new_prefix]),
            prefix_line_new=struct.unpack_from("<i", data, 92)[0],
            before_image=bytes(data[tail + key_length + old_prefix + new_prefix : tail + key_length + old_prefix + new_prefix + image_length]),
            image_flags=_u32(data, 102),
        )


def run_split_macro(replay: Replay, session: _Session, split_records: list[bytes], others: list[bytes]) -> None:
    """Apply a macro operation made of page splits (the path from the root to the leaf) and the node operation that caused them."""
    splits = [_Split.parse(data) for data in split_records]
    leaf_operation = _leaf_operation(replay, session, others)
    for index, split in enumerate(splits):
        child = splits[index + 1] if index + 1 < len(splits) else None
        if split.pgno_new == 0:
            _insert_separator(replay, split, child)
        else:
            _split_page(replay, session, split, child, leaf_operation if child is None else None)


@dataclass(slots=True)
class _LeafOperation:
    """The node operation a split carries out on the leaf: its record's fields and the line it produces."""

    node: _Node
    key: bytes
    data: bytes
    flags: int
    #: For an operation that also replaces the node's data: the id of that replace, and the node's key
    rceid_replace: int = 0


def _leaf_operation(replay: Replay, session: _Session, others: list[bytes]) -> _LeafOperation | None:
    operation = None
    for data in others:
        node = _node(data)
        flags = NODE_VERSION if node.versioned else 0
        record_type = data[0]
        if record_type == rec.INSERT:
            suffix_length, prefix_length, data_length = _u16(data, 44), _u16(data, 46), _u16(data, 48)
            body = data[50:]
            key = bytes(body[: prefix_length + suffix_length])
            value = bytes(body[prefix_length + suffix_length : prefix_length + suffix_length + data_length])
            if node.versioned:
                bm_key, bm_data = replay.bookmark(node, key, value)
                replay.register(session, node, _OPER_INSERT, bm_key, data=bm_data)
            operation = _LeafOperation(node, key, value, flags)
        elif record_type == rec.REPLACE:
            size = _u16(data, 44) & 0x7FFF
            operation = _LeafOperation(node, b"", bytes(data[50 : 50 + size]), flags)
        elif record_type == rec.FLAG_INSERT_AND_REPLACE_DATA:
            key_length, data_length = _u16(data, 44), _u16(data, 46)
            key = bytes(data[52 : 52 + key_length])
            value = bytes(data[52 + key_length : 52 + key_length + data_length])
            if node.versioned:
                bm_key, bm_data = replay.bookmark(node, key, value)
                replay.register(session, node, _OPER_INSERT, bm_key, data=bm_data)
            operation = _LeafOperation(node, key, value, flags, rceid_replace=_u32(data, 48))
        else:
            msg = f"a {rec.NAMES.get(record_type, record_type)} record inside a page split, which is not applied"
            raise ReplayAbortError(msg)
    return operation


_IMAGE_DEHYDRATED, _IMAGE_COMPRESSED = 0x1, 0x2


def _page_from_image(image: bytes, flags: int, size: int, number: int) -> Page:
    """The page a record carries a copy of, which the engine may have stored without its free space or compressed."""
    if flags & _IMAGE_COMPRESSED:
        try:
            image = compression.decompress(image)
        except compression.CompressionError as error:
            raise ReplayAbortError(str(error)) from error
    if flags & _IMAGE_DEHYDRATED or len(image) < size:
        tag_bytes = 4 * (struct.unpack_from("<H", image, 34)[0] & 0x0FFF)
        image = image[: len(image) - tag_bytes] + bytes(size - len(image)) + image[len(image) - tag_bytes :]
    return Page.parse(image, number)


def _redo_needed(page: Page, dbtime: int, dbtime_before: int, number: int) -> bool:
    if page.dbtime >= dbtime:
        return False
    if page.dbtime != dbtime_before:
        msg = f"dbtime of page {number} is {page.dbtime}, which is neither the record's before ({dbtime_before}) nor its after ({dbtime})"
        raise ReplayAbortError(msg)
    return True


def _insert_separator(replay: Replay, split: _Split, child: _Split | None) -> None:
    """The page above a split page, which is not itself split: it gets the separator for the split page."""
    if child is None:
        msg = "a page split record without a page below it"
        raise ReplayAbortError(msg)
    page = replay.pages.get(split.pgno)
    if not _redo_needed(page, split.dbtime, split.dbtime_before, split.pgno):
        return
    position = next((index for index, line in enumerate(page.lines) if _u32(line_parts(page, line)[1], 0) == child.pgno), None)
    if position is None:
        msg = f"page {split.pgno} has no entry for the page {child.pgno} below it that is split"
        raise ReplayAbortError(msg)
    old = page.lines[position]
    old_key, _ = line_parts(page, old)
    page.lines[position : position + 1] = [
        build_line(page, child.parent_key, struct.pack("<I", child.pgno), 0),
        build_line(page, old_key, struct.pack("<I", child.pgno_new), old.flags & ~NODE_COMPRESSED),
    ]
    page.dbtime = split.dbtime
    replay.pages.touch(split.pgno)


def _split_page(  # noqa: C901, PLR0912 -- the cases of the engine's split, one after the other
    replay: Replay, session: _Session, split: _Split, child: _Split | None, operation: _LeafOperation | None
) -> None:
    pages = replay.pages
    source = pages.get(split.pgno)
    new = pages.get(split.pgno_new)
    redo_source = _redo_needed(source, split.dbtime, split.dbtime_before, split.pgno)
    redo_new = new.dbtime < split.dbtime
    if not redo_source and not redo_new:
        _register_replacements(replay, session, [], split, operation, redo_source=False)  # still to be undone, if it is left open
        return
    only_inserted = not redo_source and not split.before_image and _only_the_inserted_line_moves(split, child, operation)
    if redo_source:
        entries = page_entries(source)
    elif split.before_image:
        entries = page_entries(_page_from_image(split.before_image, split.image_flags, source.size, split.pgno))
    elif only_inserted:
        entries = []
    else:
        msg = f"page {split.pgno_new} of a split lacks the page it was split from, which is not in the log"
        raise ReplayAbortError(msg)
    _register_replacements(replay, session, entries, split, operation, redo_source=redo_source)
    if only_inserted:
        # The split page is already as the split left it, whatever came after; the new page holds the inserted line alone.
        assert operation is not None  # noqa: S101 -- _only_the_inserted_line_moves checked it
        left, right = [], [(operation.key, operation.data, operation.flags)]
    else:
        combined = _combine(entries, split, child, operation)
        left, right = combined[: split.iline_split], combined[split.iline_split :]
    leaf = bool(split.new_page_flags & FLAG_LEAF)
    if redo_new:
        fresh = Page(size=new.size, dbtime=split.dbtime, objid=split.objid, flags=split.new_page_flags | FLAGS_OF_A_NEW_PAGE, number=split.pgno_new)
        _recompress(fresh, right, right[split.prefix_line_new][0] if 0 <= split.prefix_line_new < len(right) else b"")
        pages.put(split.pgno_new, fresh)
    if redo_source:
        if split.split_type == _SPLIT_VERTICAL:
            source.flags = split.split_page_flags
            source.lines = [build_line(source, b"", struct.pack("<I", split.pgno_new), 0)]
        elif split.split_type == _SPLIT_APPEND and split.iline_oper >= split.iline_split:
            # An append split leaves the lines and the key prefix of the page it splits as they are.
            del source.lines[split.iline_split :]
        else:
            _recompress(source, left, split.prefix_new)
        source.dbtime = split.dbtime
        pages.touch(split.pgno)
    if leaf and split.split_type != _SPLIT_VERTICAL:
        _fix_siblings(replay, split, redo_source=redo_source, redo_new=redo_new)


def _only_the_inserted_line_moves(split: _Split, child: _Split | None, operation: _LeafOperation | None) -> bool:
    """Whether the split moves only the inserted line to the new page (an append split, or a hotpoint split).

    The engine logs no copy of the page being split then: losing the new page loses only that line.
    """
    return (
        split.split_type in {_SPLIT_APPEND, _SPLIT_RIGHT}
        and child is None
        and operation is not None
        and split.split_oper == _SPLIT_INSERT
        and split.iline_oper == split.iline_split == split.lines - 1
    )


def _register_replacements(  # noqa: PLR0913 -- the split, the operation and the state of the page they are applied to
    replay: Replay, session: _Session, entries: list[tuple[bytes, bytes, int]], split: _Split, operation: _LeafOperation | None, *, redo_source: bool
) -> None:
    """Register the undo of a replace a split carries out, with the value it replaces."""
    if operation is None or not operation.node.versioned or split.split_oper not in {_SPLIT_REPLACE, _SPLIT_FLAG_INSERT_AND_REPLACE}:
        return
    node = operation.node
    rceid = operation.rceid_replace or node.rceid
    if not redo_source:
        replay.defer(session, _Rce(rceid, _OPER_REPLACE, node.level, node.pgno_fdp, b"", pending=True))
        return
    key, value, _ = entries[split.iline_oper]
    bm_key, bm_data = replay.bookmark(node, key, value)
    session.rces.append(_Rce(rceid, _OPER_REPLACE, node.level, node.pgno_fdp, bm_key, data=bm_data, before=value))


def _combine(
    entries: list[tuple[bytes, bytes, int]], split: _Split, child: _Split | None, operation: _LeafOperation | None
) -> list[tuple[bytes, bytes, int]]:
    """The lines of the split page with the operation that caused the split applied."""
    combined = list(entries)
    position = split.iline_oper
    if child is not None:
        combined.insert(position, (child.parent_key, struct.pack("<I", child.pgno), 0))
        old_key, _, old_flags = combined[position + 1]
        combined[position + 1] = (old_key, struct.pack("<I", child.pgno_new), old_flags)
    elif operation is None or split.split_oper == _SPLIT_NONE:
        pass
    elif split.split_oper == _SPLIT_INSERT:
        combined.insert(position, (operation.key, operation.data, operation.flags))
    elif split.split_oper == _SPLIT_REPLACE:
        old_key, _, old_flags = combined[position]
        combined[position] = (old_key, operation.data, old_flags | operation.flags)
    elif split.split_oper == _SPLIT_FLAG_INSERT_AND_REPLACE:
        old_key, _, old_flags = combined[position]
        combined[position] = (old_key, operation.data, (old_flags & ~NODE_DELETED) | operation.flags)
    return combined


def _fix_siblings(replay: Replay, split: _Split, *, redo_source: bool, redo_new: bool) -> None:
    pages = replay.pages
    if redo_new:
        new = pages.get(split.pgno_new)
        new.previous = split.pgno
        new.next = split.pgno_right
        pages.touch(split.pgno_new)
    if redo_source:
        source = pages.get(split.pgno)
        source.next = split.pgno_new
        pages.touch(split.pgno)
    if split.pgno_right:
        right = pages.get(split.pgno_right)
        if _redo_needed(right, split.dbtime, split.dbtime_right_before, split.pgno_right):
            right.previous = split.pgno_new
            right.dbtime = split.dbtime
            pages.touch(split.pgno_right)


@dataclass(slots=True)
class _Merge:
    """One ``Merge2`` record: a page of the path from the root to the merged leaf, the last record being the leaf's."""

    pgno: int
    dbtime: int
    dbtime_before: int
    iline: int
    pgno_right: int
    dbtime_right_before: int
    pgno_left: int
    dbtime_left_before: int
    iline_merge: int
    key_change: bool
    delete_node: bool
    empty_page: bool
    merge_type: int
    separator: bytes
    before_image: bytes
    image_flags: int

    @classmethod
    def parse(cls, data: bytes) -> _Merge:
        separator_length, image_length = _u16(data, 86), _u32(data, 92)
        return cls(
            pgno=_u32(data, 4),
            dbtime=_u64(data, 8),
            dbtime_before=_u64(data, 16),
            iline=_u16(data, 29),
            pgno_right=_u32(data, 32),
            dbtime_right_before=_u64(data, 36),
            pgno_left=_u32(data, 44),
            dbtime_left_before=_u64(data, 48),
            iline_merge=_u16(data, 82),
            key_change=bool(data[84] & 0x01),
            delete_node=bool(data[84] & 0x02),
            empty_page=bool(data[84] & 0x04),
            merge_type=data[85],
            separator=bytes(data[96 : 96 + separator_length]),
            before_image=bytes(data[96 + separator_length : 96 + separator_length + image_length]),
            image_flags=_u32(data, 88),
        )


_MERGE_EMPTY, _MERGE_FULL_RIGHT, _MERGE_PARTIAL_RIGHT, _MERGE_FULL_LEFT, _MERGE_PARTIAL_LEFT = 1, 2, 3, 5, 6


def run_merge_macro(replay: Replay, records: list[bytes]) -> None:
    """Apply a page merge: the leaf's lines move to a sibling or are dropped, and the pages above lose or change a pointer."""
    path = [_Merge.parse(data) for data in records]
    leaf = path[-1]
    for merge in path[:-1]:
        _merge_internal(replay, merge, leaf)
    _merge_leaf(replay, leaf)


def _merge_leaf(replay: Replay, leaf: _Merge) -> None:  # noqa: C901, PLR0912 -- the five kinds of merge
    pages = replay.pages
    source = pages.get(leaf.pgno)
    right = pages.get(leaf.pgno_right) if leaf.pgno_right else None
    left = pages.get(leaf.pgno_left) if leaf.pgno_left else None
    redo_source = _redo_needed(source, leaf.dbtime, leaf.dbtime_before, leaf.pgno)
    to_right = leaf.merge_type in {_MERGE_FULL_RIGHT, _MERGE_PARTIAL_RIGHT} or leaf.merge_type == _MERGE_EMPTY
    destination = (
        right
        if leaf.merge_type in {_MERGE_FULL_RIGHT, _MERGE_PARTIAL_RIGHT}
        else left
        if leaf.merge_type in {_MERGE_FULL_LEFT, _MERGE_PARTIAL_LEFT}
        else None
    )
    redo_destination = False
    if destination is not None:
        before = leaf.dbtime_right_before if destination is right else leaf.dbtime_left_before
        number = leaf.pgno_right if destination is right else leaf.pgno_left
        redo_destination = _redo_needed(destination, leaf.dbtime, before, number)
    if redo_destination and not redo_source:
        if not leaf.before_image:
            msg = f"page {leaf.pgno} of a merge is already merged and the log does not hold the page it was merged from"
            raise ReplayAbortError(msg)
        entries = page_entries(_page_from_image(leaf.before_image, leaf.image_flags, source.size, leaf.pgno))
    elif redo_source or redo_destination:
        entries = page_entries(source)
    else:
        entries = []
    moved = _moved_lines(entries, leaf)
    if redo_destination and destination is not None:
        lines = [build_line(destination, key, data, flags) for key, data, flags in moved if not flags & NODE_DELETED]
        destination.lines[:0] = lines if to_right and destination is right else []
        if destination is left:
            destination.lines.extend(lines)
        destination.dbtime = leaf.dbtime
        pages.touch(destination.number)
    if redo_source:
        if leaf.merge_type == _MERGE_PARTIAL_RIGHT:
            del source.lines[leaf.iline_merge :]
        elif leaf.merge_type == _MERGE_PARTIAL_LEFT:
            del source.lines[: leaf.iline_merge + 1]
        if leaf.empty_page:
            _empty_page(source)
        source.dbtime = leaf.dbtime
        pages.touch(leaf.pgno)
    if leaf.merge_type not in {_MERGE_PARTIAL_RIGHT, _MERGE_PARTIAL_LEFT}:
        if left is not None and left.dbtime < leaf.dbtime and _redo_needed(left, leaf.dbtime, leaf.dbtime_left_before, leaf.pgno_left):
            left.next = leaf.pgno_right
            left.dbtime = leaf.dbtime
            pages.touch(leaf.pgno_left)
        if right is not None and right.dbtime < leaf.dbtime and _redo_needed(right, leaf.dbtime, leaf.dbtime_right_before, leaf.pgno_right):
            right.previous = leaf.pgno_left
            right.dbtime = leaf.dbtime
            pages.touch(leaf.pgno_right)


def _moved_lines(entries: list[tuple[bytes, bytes, int]], leaf: _Merge) -> list[tuple[bytes, bytes, int]]:
    if leaf.merge_type in {_MERGE_FULL_RIGHT, _MERGE_PARTIAL_RIGHT}:
        return entries[leaf.iline_merge :]
    if leaf.merge_type in {_MERGE_FULL_LEFT, _MERGE_PARTIAL_LEFT}:
        return entries[: leaf.iline_merge + 1]
    return []


def _empty_page(page: Page) -> None:
    """Remove every line of a page, forget its key prefix and mark it empty."""
    page.lines.clear()
    if not page.is_root:
        page.external_header = b""
    page.flags |= FLAG_EMPTY


def _merge_internal(replay: Replay, merge: _Merge, leaf: _Merge) -> None:
    page = replay.pages.get(merge.pgno)
    if not _redo_needed(page, merge.dbtime, merge.dbtime_before, merge.pgno):
        return
    iline = merge.iline
    if leaf.merge_type == _MERGE_FULL_LEFT and merge.delete_node and merge.key_change:
        key, _ = line_parts(page, page.lines[iline])
        page.lines[iline] = build_line(page, key, struct.pack("<I", leaf.pgno_left), 0)
        del page.lines[iline - 1]
    elif merge.delete_node:
        key, _ = line_parts(page, page.lines[iline])
        del page.lines[iline]
        if not key and iline > 0:
            _change_key(page, iline - 1, b"")
    elif merge.key_change:
        _change_key(page, iline - 1 if leaf.merge_type == _MERGE_PARTIAL_LEFT else iline, leaf.separator)
    if merge.empty_page:
        _empty_page(page)
    page.dbtime = merge.dbtime
    replay.pages.touch(merge.pgno)


def _change_key(page: Page, iline: int, key: bytes) -> None:
    old = page.lines[iline]
    _, data = line_parts(page, old)
    page.lines[iline] = build_line(page, key, data, old.flags & ~NODE_COMPRESSED)
