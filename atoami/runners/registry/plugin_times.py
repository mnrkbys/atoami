# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Which fields of a RECmd plugin's output are times, and how one is read (docs/design/10-normalized-schema.md 10.3, ADR-0187).

``registry_entries`` is pattern B: a row's times are child rows. The key's ``LastWriteTimestamp`` is one; the others are the times a
``(plugin)`` row's plugin file writes. Which of the plugin file's fields are times is declared here, once, by the plugin's name and the
field's name as RECmd writes it, so that a time is never guessed from a value that merely looks like one: a time RECmd writes in the
machine's local zone, a date without a time and a culture-formatted string are not times of the UTC axis.

The three tables below and :func:`undeclared_time_shaped` are what the tests hold the declaration to, over synthetic plugin output
and, where samples exist, over RECmd's own.
"""

from __future__ import annotations

import re
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from atoami.runners.common import _utc_timestamp_and_unix_ms

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

#: The ``time_kind`` of the key's own ``LastWriteTimestamp`` child (as the Amcache capabilities name it).
KEY_LAST_WRITE: Final = "key_last_write_timestamp"

#: Plugin -> ((RECmd's field name, ``time_kind``), ...). The time kind is RECmd's field name in snake case.
PLUGIN_TIME_FIELDS: Final[Mapping[str, tuple[tuple[str, str], ...]]] = MappingProxyType(
    {
        "AppCompat": (("ModifiedTime", "modified_time"),),
        "AppPaths": (("Timestamp", "timestamp"),),
        "BamDam": (("ExecutionTime", "execution_time"),),
        "CIDSizeMRU": (("OpenedOn", "opened_on"),),
        "DeviceClasses": (("Timestamp", "timestamp"),),
        "JumplistData": (("ExecutedOn", "executed_on"),),
        "LastVisitedPidlMRU": (("OpenedOn", "opened_on"),),
        "NetworkAdapters": (("Timestamp", "timestamp"),),
        "OfficeMRU": (("LastOpened", "last_opened"),),
        "OpenSavePidlMRU": (("OpenedOn", "opened_on"),),
        "Products": (("Timestamp", "timestamp"),),
        "ProfileList": (("Timestamp", "timestamp"), ("LastLogonTime", "last_logon_time"), ("LastLogoffTime", "last_logoff_time")),
        "RADAR": (("LastDetectionTime", "last_detection_time"),),
        "RecentDocs": (("OpenedOn", "opened_on"), ("ExtensionLastOpened", "extension_last_opened")),
        "SCSI": (
            ("Timestamp", "timestamp"),
            ("InitialTimestamp", "initial_timestamp"),
            ("Installed", "installed"),
            ("FirstInstalled", "first_installed"),
            ("LastConnected", "last_connected"),
        ),
        "Services": (("NameKeyLastWrite", "name_key_last_write"), ("ParametersKeyLastWrite", "parameters_key_last_write")),
        "TaskCache": (("CreatedOn", "created_on"), ("LastStart", "last_start"), ("LastStop", "last_stop")),
        "UnInstall": (("Timestamp", "timestamp"),),
        "USB": (("Installed", "installed"), ("FirstInstalled", "first_installed"), ("LastConnected", "last_connected")),
        "USBSTOR": (
            ("Timestamp", "timestamp"),
            ("Installed", "installed"),
            ("FirstInstalled", "first_installed"),
            ("LastConnected", "last_connected"),
        ),
        "UserAccounts": (
            ("CreatedOn", "created_on"),
            ("LastPasswordChange", "last_password_change"),
            ("LastLoginTime", "last_login_time"),
            ("LastIncorrectPassword", "last_incorrect_password"),
        ),
        "UserAssist": (("LastExecuted", "last_executed"),),
        "VolumeInfoCache": (("Timestamp", "timestamp"),),
        "WindowsApp": (("InstallTime", "install_time"),),
        "WindowsPortableDevices": (("Timestamp", "timestamp"),),
    }
)

#: Fields that may look like a time and are left off the axis on purpose, by plugin and field name, whatever value they hold: a value
#: that happens to look like a UTC datetime is still not promoted (the zone is the machine's, or there is no time of day, or the string is
#: the host's culture format).
LEFT_OFF_THE_AXIS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "KnownNetworks": frozenset({"FirstConnectLOCAL", "LastConnectedLOCAL"}),
        "Products": frozenset({"InstallDate"}),
        "UnInstall": frozenset({"InstallDate"}),
        "ETW": frozenset({"LastWriteTimestamp"}),
        "UserAccounts": frozenset({"ExpiresOn"}),
    }
)

#: Fields known not to be times of a row, by plugin and field name, that can still be shaped like one. None yet.
NOT_TIMES: Final[Mapping[str, frozenset[str]]] = MappingProxyType({})

_TIME_SHAPE: Final = re.compile(r"^\d{4}-\d\d-\d\d[ T]\d\d:\d\d")
#: A datetime with an explicit ``Z`` or numeric offset: the two forms RECmd writes (8章「.NETツールのカルチャ」).
_ZONED: Final = re.compile(
    r"^(?P<y>\d{4})-(?P<mo>\d\d)-(?P<d>\d\d)[T ](?P<h>\d\d):(?P<mi>\d\d):(?P<s>\d\d)(?:\.(?P<frac>\d+))?(?P<zone>Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$"
)
#: 1601-01-01T00:00:00Z, the FILETIME zero, as the shared reader writes it.
_ZERO_FILETIME_TEXT: Final = "1601-01-01T00:00:00.000000Z"


def declared_time_fields(plugin: str | None) -> tuple[tuple[str, str], ...]:
    """The (field, ``time_kind``) pairs declared for ``plugin``; none for a plugin without times or an unknown one."""
    return () if plugin is None else PLUGIN_TIME_FIELDS.get(plugin, ())


def plugin_of(detail_file_name: str, batch_stem: str) -> str | None:
    """The declared plugin a plugin detail file belongs to, from its file name, else ``None``.

    RECmd names the file ``<jsonf's stem>_<Plugin>.json`` (older versions append the hive's name after the plugin). ``batch_stem`` is the stem
    of the batch's output file, which is the ``--jsonf`` stem: the plugin is the first underscore-separated word after it, and only when that
    word is a declared plugin. A name that does not begin with the stem, or a plugin nobody declared, belongs to none.
    """
    prefix = f"{batch_stem}_"
    if not detail_file_name.startswith(prefix):
        return None
    word = detail_file_name.removeprefix(prefix).removesuffix(".json").split("_", 1)[0]
    return word if word in PLUGIN_TIME_FIELDS else None


def utc_instant(text: object) -> tuple[str, int] | None:
    """``(ISO 8601 UTC with six fractional digits, epoch milliseconds)`` of a datetime with an explicit ``Z`` or numeric offset, else ``None``.

    Read by the same function every runner reads a time with, so the text and the milliseconds are the ones it gives. A datetime without an
    offset, a date alone, a malformed offset and anything unreadable are ``None``: a zone is never guessed. The zero FILETIME
    (``1601-01-01T00:00:00``) is RECmd's "never set" and is no time. A time that cannot have existed (``1619-01-28T...`` from a FILETIME) is
    kept as RECmd wrote it.
    """
    match = _ZONED.match(text.strip()) if isinstance(text, str) else None  # match.string is the stripped text
    if match is None:
        return None
    try:
        instant = _utc_timestamp_and_unix_ms(match.string, require_tz=True)
    except (ValueError, OverflowError):
        return None
    # Zero is judged on the exact value: the digits RECmd wrote (seven), not the milliseconds they round to.
    is_zero = instant[0] == _ZERO_FILETIME_TEXT and not (match["frac"] or "").strip("0")
    return None if is_zero else instant


def undeclared_time_shaped(plugin: str, fields: Iterable[tuple[str, object]]) -> list[str]:
    """The names of ``plugin``'s fields that look like a time and are in none of the three tables.

    A field is accounted for when it is declared, left off the axis on purpose, or known not to be a time. Anything else that is shaped
    like a datetime is a time nobody has decided about, which the tests turn into a failure naming it.
    """
    declared = {name for name, _ in declared_time_fields(plugin)}
    known = declared | LEFT_OFF_THE_AXIS.get(plugin, frozenset()) | NOT_TIMES.get(plugin, frozenset())
    return sorted({name for name, value in fields if isinstance(value, str) and _TIME_SHAPE.match(value) and name not in known})
