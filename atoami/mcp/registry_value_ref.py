# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A registry value's stored bytes, read from the hive with yarp (ADR-0201 Decision 4).

The bytes are what the value cell holds -- not a decoded string -- so that a tool that reads the value reads what the registry
stored. The hive is opened by ADR-0197's rule (:func:`~atoami.mcp.registry_key_times.open_hive`: the logs are
replayed into a dirty hive only), and only the allocated key and value are looked up: a value that exists only as a recovered,
deleted record is not found. RECmd is not used, because it shows the unnamed default value and a value literally named
``(default)`` alike, so its output cannot say which one it printed.

Names are compared as Windows compares them, upper-cased with yarp's ``RegistryUnicode.Upper``; yarp's own ``subkey()`` and
``value()`` use Python's ``upper()``, which turns ``ß`` into ``SS``, so they are not used.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from atoami.mcp.registry_key_times import UNREADABLE, UnreadableHiveError, _normalized, open_hive

if TYPE_CHECKING:
    from pathlib import Path

    from yarp import Registry

type RefFailureReason = Literal["not_found", "unreadable"]


class RegistryValueRefError(Exception):
    """The value cannot be read; ``reason`` is the ``details.reason`` of ``E_ADHOC_REF_INVALID`` (ADR-0201 Decision 5)."""

    def __init__(self, message: str, *, reason: RefFailureReason) -> None:
        super().__init__(message)
        self.reason: RefFailureReason = reason


def read_registry_value(hive: Path, logs: dict[str, Path], key_path: str, value_name: str) -> bytes:
    """The stored data bytes of the value ``value_name`` of the key ``key_path`` in ``hive``.

    ``logs`` is the hive's ``.LOG1`` / ``.LOG2`` as ``hive_logs`` finds them (empty for a hive read without its logs).
    ``key_path`` is backslash-separated and is read as RECmd's ``--kn`` reads it (ADR-0237): what ``query_registry_adhoc``
    returns, whose first component is the root key's own name (``ROOT``, ``CsiTool-CreateHive-{...}``,
    ``S-1-5-21-..._Classes`` for ``UsrClass.dat``), or the path below the root without it. An empty ``value_name`` is the unnamed default value;
    any other string is the name of exactly that value, so ``(default)`` is a value literally so named. Components and names
    are compared as Windows does.

    Raises :class:`RegistryValueRefError`: ``not_found`` when there is no such allocated key or value, ``unreadable`` when yarp
    cannot open the hive or apply its logs (a dirty hive without logs is that too, as ``query_registry_adhoc`` reads none of
    such a hive), or fails on a cell on the way.
    """
    try:
        registry = open_hive(hive, logs)
    except UnreadableHiveError as exc:
        message = f"the hive cannot be read: {exc}"
        raise RegistryValueRefError(message, reason="unreadable") from exc
    try:
        key = _find_key(registry, key_path)
        if key is None:
            # The job's end record carries this as evidence (content_trust), where a name read from the hive may appear; an MCP error response may not carry one (docs/mcp/03-error-model.md).
            message = f"the hive has no key {key_path!r} (its root key is named {registry.root_key().name()!r})"
            raise RegistryValueRefError(message, reason="not_found")
        wanted = _normalized(value_name)
        for value in key.values():
            if _normalized(value.name()) == wanted:
                data = bytes(value.data_raw())
                # yarp slices a cell to the size the value declares and does not mind a cell that holds less.
                if len(data) != value.data_size():
                    message = f"the value {value_name!r} of {key_path!r} declares {value.data_size()} bytes and its cells hold {len(data)}"
                    raise RegistryValueRefError(message, reason="unreadable")
                return data
    except UNREADABLE as exc:
        message = f"the hive cannot be read at {key_path!r}: {exc}"
        raise RegistryValueRefError(message, reason="unreadable") from exc
    message = f"the key {key_path!r} has no value {value_name!r}"
    raise RegistryValueRefError(message, reason="not_found")


def _find_key(registry: Registry.RegistryHive, key_path: str) -> Registry.RegistryKey | None:
    """The allocated key at ``key_path``, or ``None``, found in the order RECmd's ``--kn`` finds one (ADR-0237).

    Every leading and trailing ``\\`` and ``/`` is trimmed (a ``/`` inside is part of a name). The path is looked up as
    starting with the root's own name, then as a path below the root; failing both, ``key_path`` as given that is ``ROOT``
    in any case is the root (RECmd's alias, which a real subkey named ``ROOT`` takes precedence over).
    """
    parts = key_path.strip("\\/").split("\\")
    root = registry.root_key()
    found = _walk(root, parts[1:]) if _normalized(parts[0]) == _normalized(root.name()) else None
    if found is None:
        found = _walk(root, parts)
    if found is None and _normalized(key_path) == "ROOT":
        found = root
    return found


def _walk(key: Registry.RegistryKey, parts: list[str]) -> Registry.RegistryKey | None:
    """The allocated key reached from ``key`` through the subkeys named ``parts``, or ``None``."""
    for part in parts:
        wanted = _normalized(part)
        found = next((child for child in key.subkeys() if _normalized(child.name()) == wanted), None)
        if found is None:
            return None
        key = found
    return key
