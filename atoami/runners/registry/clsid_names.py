# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The naming rule of a CLSID, shared by the host values, ``ShellBagRunner`` and the names table (docs/design/10-normalized-schema.md「CLSIDの名前」).

The rule walks from the CLSID key itself into the SOFTWARE hive's ``Explorer`` keys, so it takes yarp keys and stays a
small set of functions: ``shell_folders`` uses it when building the host values (ADR-0075), ``shellbag_access`` uses it
when looking up a ``UsrClass.dat`` CLSID (docs/design/10-normalized-schema.md 10.5節「GUIDの名前」), and the reference
table is generated with it too.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from yarp.Registry import RegistryKey, RegistryValue

#: ``Explorer`` of the naming rule: SOFTWARE's ``Microsoft\\Windows\\CurrentVersion\\Explorer`` (design 10「CLSIDの名前」).
SOFTWARE_EXPLORER_PATH = "Microsoft\\Windows\\CurrentVersion\\Explorer"

#: A key name that carries a GUID: ``{...}``. Group keys are these names lower-cased (design 10「グループ」).
GUID_KEY_PATTERN = re.compile(r"^\{[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\}$")

#: A string that is such a GUID is not a name: it points at another key instead of naming this one.
_GUID_TEXT_PATTERN = re.compile(r"^\{[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\}$")


def guid_name(key_name: str) -> str | None:
    """The GUID of a ``{...}`` key name, lower-cased; ``None`` when the name carries no GUID."""
    return key_name.lower() if GUID_KEY_PATTERN.match(key_name) else None


def is_folder_name(text: str) -> bool:
    """Whether a registry string names a folder (design 10「CLSIDの名前」: the strings that name nothing)."""
    return bool(text) and not text.startswith(("@", "CLSID_")) and not _GUID_TEXT_PATTERN.match(text)


def string_value(value: RegistryValue | None) -> str | None:
    """A value's string with the terminating NUL removed; ``None`` when there is no value or it holds no text."""
    if value is None:
        return None
    data = value.data()
    if isinstance(data, bytes):
        return None
    return str(data).rstrip("\x00") if isinstance(data, str) else None


def subkey(key: RegistryKey | None, name: str) -> RegistryKey | None:
    """The named child of a yarp key, or ``None`` when the key or the child is missing."""
    return None if key is None else key.subkey(name)


def explorer_key(software_root: RegistryKey | None) -> RegistryKey | None:
    """The SOFTWARE root's ``Explorer`` key of the naming rule; yarp keys are walked, not searched by path."""
    key = software_root
    for part in SOFTWARE_EXPLORER_PATH.split("\\"):
        key = subkey(key, part)
    return key


@dataclass(frozen=True, slots=True)
class NameSource:
    """A CLSID's name and where it was taken: ``Explorer``'s rule always reads one value of one key."""

    name: str
    value_name: str
    key: RegistryKey


def folder_description_name(explorer: RegistryKey | None, guid: str) -> NameSource | None:
    """The ``FolderDescriptions\\{GUID}`` key's ``Name``, when that key exists and the string is a name."""
    key = subkey(subkey(explorer, "FolderDescriptions"), guid)
    if key is None:
        return None
    name = string_value(key.value("Name"))
    return None if name is None or not is_folder_name(name) else NameSource(name=name, value_name="Name", key=key)


def clsid_name(clsid_key: RegistryKey, software_root: RegistryKey | None) -> NameSource | None:
    """The name of one ``CLSID\\{GUID}`` key by the four-step rule; ``None`` when no step yields a name.

    ``software_root`` is the SOFTWARE hive's root key, or ``None`` when the caller has no SOFTWARE: the rule then
    settles for the steps that read the CLSID key's own hive alone.
    """
    default = string_value(clsid_key.value(""))
    if default is not None and is_folder_name(default):
        return NameSource(name=default, value_name="", key=clsid_key)

    explorer = explorer_key(software_root)
    if explorer is not None:
        bag = subkey(subkey(clsid_key, "Instance"), "InitPropertyBag")
        target = None if bag is None else string_value(bag.value("TargetKnownFolder"))
        if target is not None:
            known_folder = guid_name(target.strip())
            if known_folder is not None:
                named = folder_description_name(explorer, known_folder)
                if named is not None:
                    return named
        guid = guid_name(clsid_key.name())
        if guid is not None:
            named = folder_description_name(explorer, guid)
            if named is not None:
                return named
        for namespace in ("Desktop", "MyComputer"):
            key = subkey(subkey(subkey(explorer, namespace), "NameSpace"), clsid_key.name())
            default = None if key is None else string_value(key.value(""))
            if default is not None and is_folder_name(default):
                return NameSource(name=default, value_name="", key=key)
    return None


__all__ = [
    "GUID_KEY_PATTERN",
    "SOFTWARE_EXPLORER_PATH",
    "NameSource",
    "clsid_name",
    "explorer_key",
    "folder_description_name",
    "guid_name",
    "is_folder_name",
    "string_value",
    "subkey",
]
