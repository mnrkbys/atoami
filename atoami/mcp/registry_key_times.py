# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The last-write time of a registry key, read with yarp (ADR-0197).

``query_registry_adhoc`` asks RECmd to match, and asks this module when a row's key was written: RECmd prints no time for a
search, and cannot list a hive's keys by time without writing the whole hive out. The hive is opened with the transaction
logs RECmd is given, and the time is the key node's FILETIME divided by 10 as an integer -- not yarp's
``last_written_timestamp()``, which goes through a float and rounds. Only allocated keys are read: yarp's recovery of
deleted keys does not give RECmd's answer.

A hive that cannot be opened, or whose logs cannot be applied, gives no time at all rather than a time from a hive that
differs from the one RECmd read.
"""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from yarp import Registry, RegistryFile, RegistryUnicode

from atoami.core.yarp_key_names import InvalidKeyNameError
from atoami.runners.common import format_utc_iso
from atoami.runners.registry.hive_state import TRANSACTION_LOG_SUFFIXES, is_dirty

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from pathlib import Path

#: What a read of a damaged hive raises. ``struct.error`` and ``ValueError`` are what a cell that cannot be decoded gives.
UNREADABLE = (OSError, RegistryFile.RegistryException, struct.error, ValueError)
#: The inclusive bounds of a ``from`` / ``to`` pair as stored text (chapter 10's form); either may be absent.
type TimeWindow = tuple[str | None, str | None]
_FILETIME_ORIGIN = datetime(1601, 1, 1, tzinfo=UTC)
_LOG_FILE_TYPE_OFFSET = 28
_CHECK_EVERY = 1024


class UnreadableHiveError(Exception):
    """yarp could not open the hive, apply its logs, or read a key of it."""


def open_hive(hive: Path, logs: dict[str, Path]) -> Registry.RegistryHive:
    """The hive as RECmd reads it: the logs are replayed into a dirty hive only, and a single log is replayed alone.

    ``logs`` is the hive's ``.LOG1`` / ``.LOG2`` as ``hive_logs`` found them (empty for a hive read without its logs).
    ``recover_auto`` refuses a single log, but RECmd replays it, so it is replayed with ``recover_new`` (``recover_old``
    for a log that is not in the new format). A clean hive is read as it is whatever lies beside it.
    """
    try:
        registry = Registry.RegistryHive(io.BytesIO(hive.read_bytes()))
        if is_dirty(hive):
            _replay(registry, hive, logs)
    except UNREADABLE as exc:
        raise UnreadableHiveError(str(exc)) from exc
    return registry


def _replay(registry: Registry.RegistryHive, hive: Path, logs: dict[str, Path]) -> None:
    contents = [logs[name].read_bytes() for suffix in TRANSACTION_LOG_SUFFIXES if (name := f"{hive.name}{suffix}") in logs]
    present = [content for content in contents if content]
    if len(present) == 2:  # noqa: PLR2004 -- both logs of the dual-logging scheme
        registry.recover_auto(None, io.BytesIO(present[0]), io.BytesIO(present[1]))
    elif len(present) == 1:
        (content,) = present
        file_type = struct.unpack_from("<I", content, _LOG_FILE_TYPE_OFFSET)[0] if len(content) >= _LOG_FILE_TYPE_OFFSET + 4 else None
        if file_type == RegistryFile.FILE_TYPE_LOG_NEW:
            registry.recover_new(io.BytesIO(content))
        else:
            registry.recover_old(io.BytesIO(content))
    else:
        msg = "the hive is dirty and has no transaction log to replay"
        raise UnreadableHiveError(msg)


def in_window(time: str | None, window: TimeWindow) -> bool:
    """Whether ``time`` lies in the window, both ends included. A row without a time is in no window."""
    low, high = window
    return time is not None and (low is None or time >= low) and (high is None or time <= high)


def key_time(key: Registry.RegistryKey) -> str | None:
    """The key's last-write time in the form chapter 10 uses (microseconds, the 7th digit dropped); ``None`` past the end of the calendar.

    FILETIME 0 is ``1601-01-01T00:00:00.000000Z``, as RECmd writes it for ``mode=key``: it is a time like any other here.
    """
    try:
        return format_utc_iso(_FILETIME_ORIGIN + timedelta(microseconds=key.key_node.get_last_written_timestamp() // 10))
    except OverflowError:
        return None


def _normalized(name: str) -> str:
    """A name as the registry compares it: the Windows upper-casing table, not Python's (``ß`` stays ``ß``, as ``SS`` is another key)."""
    return RegistryUnicode.Upper(name)


@dataclass(slots=True)
class KeyTable:
    """The time of each key a search asked about, read by walking only the directories on the way to them.

    Paths are from the root without its name, normalized as the registry compares names. A key whose subkeys could not all
    be listed (a damaged cell) is recorded in ``unlisted``: a path below it that is not in the table cannot be told from a
    key the walk never reached, so it is not placed. A key name yarp rejects makes the whole hive unreadable (ADR-0241).
    """

    root_name: str
    root_time: str | None
    times: dict[str, str | None] = field(default_factory=dict)
    root_children: set[str] = field(default_factory=set)
    unlisted: list[str] = field(default_factory=list)

    def lookup(self, key_path: str) -> tuple[bool, str | None]:
        """``(allocated, time)`` of the key at ``key_path``; raises ``UnreadableHiveError`` for a path the walk could not rule out."""
        normalized = "\\".join(_normalized(part) for part in key_path.split("\\"))
        if normalized in self.times:
            return True, self.times[normalized]
        if any(not path or normalized.startswith(f"{path}\\") for path in self.unlisted):
            raise UnreadableHiveError(key_path)
        return False, None

    def has_root_subkey(self, name: str) -> bool:
        """Whether the root has a direct subkey named exactly ``name`` (a search line names it by the same text as the root)."""
        if name in self.root_children:
            return True
        if "" in self.unlisted:
            raise UnreadableHiveError(name)
        return False


def _paths_trie(key_paths: Iterable[str]) -> dict[str, Any]:
    """The paths as a tree of normalized names, so that each directory on the way to them is listed once."""
    wanted: dict[str, Any] = {}
    for key_path in key_paths:
        node = wanted
        for part in key_path.split("\\"):
            node = node.setdefault(_normalized(part), {})
    return wanted


def build_key_table(registry: Registry.RegistryHive, key_paths: Iterable[str], check: Callable[[], None]) -> KeyTable:
    """Look up ``key_paths`` in the hive by listing each directory on the way to them once, and no other.

    A search with few hits then reads a few directories, and one with many reads each directory of a hit once, never the same
    directory for every hit and never the keys nobody asked about. ``check`` is called now and then so that the walk stays
    inside the request's time.
    """
    wanted = _paths_trie(key_paths)
    try:
        root = registry.root_key()
        table = KeyTable(root.name(), key_time(root))
    except UNREADABLE as exc:
        raise UnreadableHiveError(str(exc)) from exc
    stack: list[tuple[Registry.RegistryKey, str, dict[str, Any]]] = [(root, "", wanted)]
    seen = 0
    while stack:
        key, path, node = stack.pop()
        if path and not node:
            continue  # a key that was asked about, with nothing below it that was
        for child, name in _children(key, path, table):
            seen += 1
            if seen % _CHECK_EVERY == 0:
                check()
            if not path:
                table.root_children.add(name)
            normalized = _normalized(name)
            if normalized not in node:
                continue
            child_path = f"{path}\\{normalized}" if path else normalized
            try:
                table.times[child_path] = key_time(child)
            except UNREADABLE:
                table.unlisted.append(path)
                continue
            stack.append((child, child_path, node[normalized]))
    return table


def _children(key: Registry.RegistryKey, path: str, table: KeyTable) -> list[tuple[Registry.RegistryKey, str]]:
    """The subkeys of ``key`` with their names; those read before a damaged cell, and ``path`` recorded in ``unlisted``, when one stops the list."""
    children: list[tuple[Registry.RegistryKey, str]] = []
    try:
        # Appended one by one: the children read before a damaged cell keep their times.
        children.extend((child, child.name()) for child in key.subkeys())
    except InvalidKeyNameError as exc:
        # yarp's tree then differs from the one RECmd read: no time of this hive is read from it (ADR-0241).
        raise UnreadableHiveError(str(exc)) from exc
    except UNREADABLE:
        table.unlisted.append(path)
    return children


def written_keys(registry: Registry.RegistryHive, window: TimeWindow, check: Callable[[], None]) -> Iterator[tuple[str, str]]:
    """``(key_path, last_written)`` of every allocated key in the window, ``key_path`` starting with the root's own name.

    ``check`` is called now and then so that a walk of a large hive stays inside the request's time.
    """
    try:
        root = registry.root_key()
        stack = [(root, root.name())]
        seen = 0
        while stack:
            key, path = stack.pop()
            seen += 1
            if seen % _CHECK_EVERY == 0:
                check()
            time = key_time(key)
            if time is not None and in_window(time, window):
                yield path, time
            stack.extend((child, f"{path}\\{child.name()}") for child in key.subkeys())
    except UNREADABLE as exc:
        raise UnreadableHiveError(str(exc)) from exc
