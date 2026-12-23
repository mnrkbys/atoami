# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Which field of a RECmd plugin's output names what the row is about (docs/design/10-normalized-schema.md 10.3, ADR-0250).

A ``registry_entries`` row of a ``(plugin)`` value keeps the plugin's output in ``details``, which cannot be filtered. For most plugins the
row's own ``value_name`` is no help in finding it: it is a constant (``AppCompatCache``), a position in a list (``0``..``30``), or written
encoded (UserAssist's ROT13). What the investigator looks for -- the program, file, service, task or rule -- is one field of the plugin's
output, and this module declares which, once, by the plugin's name and the field's name as RECmd writes it.

The value is copied as the plugin wrote it, without conversion (ADR-0150): UserAssist's ``ProgramName`` is already decoded by the plugin.
The declaration holds one field per plugin on purpose, the one that names the row; every other value stays in ``details``.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

#: Plugin -> the name of the field of its output that names what the row is about. The plugin's name is the one RECmd puts in its
#: output file's name (``<jsonf stem>_<Plugin>.json``), which is not the batch's ``Description`` (``sub_category``).
PLUGIN_MAIN_NAME_FIELDS: Final[Mapping[str, str]] = MappingProxyType(
    {
        # A program, as the plugin read it from the hive.
        "UserAssist": "ProgramName",  # ROT13 in the hive, decoded by the plugin
        "AppCompat": "ProgramName",  # ShimCache: ``value_name`` is the constant ``AppCompatCache``
        "AppCompatFlags2": "Path",
        "AppPaths": "FileName",
        "RADAR": "Filename",
        "RunMRU": "Executable",
        "CIDSizeMRU": "Executable",
        "FirstFolder": "Executable",
        "LastVisitedPidlMRU": "Executable",
        "Taskband": "Executable",
        "UnInstall": "DisplayName",
        "Products": "DisplayName",
        # A file, folder or archive that was opened.
        "RecentDocs": "TargetName",
        "OpenSavePidlMRU": "AbsolutePath",
        "OfficeMRU": "FileName",
        "SevenZip": "ArchiveName",
        "Adobe": "FullPath",
        "FileExts": "Extension",
        # A service, a scheduled task, a firewall rule: ``value_name`` is a constant or null.
        "Services": "Name",
        "TaskCache": "Path",
        "FirewallRules": "Name",
        # What a user typed or searched for.
        "TypedURLs": "Url",
        "WordWheelQuery": "SearchTerm",
    }
)


def plugin_name_of(detail_file_name: str, batch_stem: str) -> str | None:
    """The plugin a detail file belongs to, from its file name, whether or not anything is declared for it; else ``None``.

    RECmd names the file ``<jsonf's stem>_<Plugin>.json`` (older versions append the hive's name after the plugin). ``batch_stem`` is the stem
    of the batch's output file, which is the ``--jsonf`` stem: the plugin is the first underscore-separated word after it. A name that does
    not begin with the stem belongs to no plugin.
    """
    prefix = f"{batch_stem}_"
    if not detail_file_name.startswith(prefix):
        return None
    return detail_file_name.removeprefix(prefix).removesuffix(".json").split("_", 1)[0] or None


def main_name_of(plugin: str | None, details: Mapping[str, object]) -> str | None:
    """The declared main name of a plugin row, copied as the plugin wrote it; ``None`` for an undeclared plugin or a row without a text value.

    An empty string is no name, and a value that is not text (a number, a list) is left in ``details`` rather than turned into text here.
    """
    field = None if plugin is None else PLUGIN_MAIN_NAME_FIELDS.get(plugin)
    value = None if field is None else details.get(field)
    return value if isinstance(value, str) and value else None
