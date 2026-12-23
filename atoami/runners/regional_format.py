# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The date format EZ Tools are launched with, and the Windows calendar check before them.

EZ Tools format their timestamp columns with the process's .NET culture, and even the
fixed ``yyyy-MM-dd HH:mm:ss.fffffff`` pattern follows its time separator and its
calendar: fi-FI writes ``23.30.22``, th-TH writes the year as 2569. The separator is
fixed by the format the tools are given. The calendar is not: on Linux ``tool_exec``
pins the culture through ``LC_ALL``, and .NET on Windows takes it from the user's
regional format alone, so a run that includes an EZ Tools task checks that calendar
before it starts (docs/design/08-runner-contract.md「.NETツールのカルチャ」, ADR-0033).

The check reproduces .NET 10.0.14 rather than ask it, since nothing short of starting a
.NET process could. Each helper names the member it follows, all under
``src/libraries/System.Private.CoreLib/src/System/Globalization/`` in dotnet/runtime.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

_IS_WINDOWS = sys.platform == "win32"

if _IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    _kernel32.GetLocaleInfoEx.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID, ctypes.c_int)
    _kernel32.GetLocaleInfoEx.restype = ctypes.c_int

    # winnls.h
    _LOCALE_SNAME = 0x0000005C
    _LOCALE_ICALENDARTYPE = 0x00001009
    _LOCALE_RETURN_NUMBER = 0x20000000
    _LOCALE_NAME_MAX_LENGTH = 85

#: Passed to every EZ Tool, and never together with ``--mp``, which makes the tools ignore
#: ``--dt`` for their own pattern. The quoted ``:`` is written as is rather than as the
#: culture's time separator, the fraction keeps seven digits, and ``K`` appends the offset
#: the value carries, so the output says it is UTC (ADR-0033).
EZ_TOOLS_DATETIME_ARGS = ("--dt", "yyyy-MM-dd HH':'mm':'ss.fffffffK")

REGIONAL_FORMAT_UNSUPPORTED = "E_SYSTEM_REGIONAL_FORMAT_UNSUPPORTED"

#: ``config/tools.yaml`` keys of the EZ Tools the runners drive, all .NET programs.
EZ_TOOLS_KEYS = frozenset({"amcache_parser", "jlecmd", "lecmd", "mftecmd", "pecmd", "recmd"})

#: ``CAL_GREGORIAN``, ``CAL_GREGORIAN_US``, ``CAL_GREGORIAN_ME_FRENCH``,
#: ``CAL_GREGORIAN_ARABIC``, ``CAL_GREGORIAN_XLIT_ENGLISH`` and
#: ``CAL_GREGORIAN_XLIT_FRENCH``: the calendar types .NET builds a ``GregorianCalendar``
#: for (``CultureInfo.GetCalendarInstanceRare``). They count years alike and differ only
#: in the language of the month and day names.
_GREGORIAN_CALENDAR_TYPES = frozenset({1, 2, 9, 10, 11, 12})

#: Names for the calendars a user can select instead; any other type is reported by number.
_CALENDAR_NAMES = {
    3: "Japanese era",
    4: "Taiwan",
    5: "Korean Tangun era",
    6: "Hijri",
    7: "Thai Buddhist",
    8: "Hebrew",
    22: "Persian",
    23: "Um Al Qura",
}


@dataclass(frozen=True, slots=True)
class UserLocale:
    """The user's default locale, read the way .NET reads it for the current culture."""

    name: str
    calendar_type: int


def check_ez_tools_regional_format(tool_keys: Iterable[str | None]) -> None:
    """Refuse a run whose EZ Tools would count years in another calendar.

    Only Windows is checked, and only when one of ``tool_keys`` is an EZ Tool: elsewhere
    ``tool_exec`` pins the culture, and no other tool the runners drive is .NET.
    """
    if not _IS_WINDOWS or EZ_TOOLS_KEYS.isdisjoint(tool_keys):
        return
    try:
        locale = read_user_locale()
    except OSError as exc:
        msg = f"{REGIONAL_FORMAT_UNSUPPORTED}: could not read the Windows regional format EZ Tools format timestamps with: {exc}"
        raise ValueError(msg) from exc
    problem = calendar_problem(locale)
    if problem is not None:
        msg = f"{REGIONAL_FORMAT_UNSUPPORTED}: EZ Tools format timestamps with the Windows regional format {locale.name}, and {problem}"
        raise ValueError(msg)


def calendar_problem(locale: UserLocale) -> str | None:
    """Describe why the locale's calendar would give EZ Tools the wrong years, or None."""
    if locale.calendar_type in _GREGORIAN_CALENDAR_TYPES:
        return None
    calendar = _CALENDAR_NAMES.get(locale.calendar_type, "a non-Gregorian calendar")
    return (
        f"its calendar is {calendar} (calendar type {locale.calendar_type}), which EZ Tools would count years in; "
        "set the calendar type to Gregorian in Control Panel > Region > Additional settings > Date"
    )


def read_user_locale() -> UserLocale:
    """Read the user's default locale from Win32, with the user's own overrides applied.

    The name comes from ``LOCALE_NAME_USER_DEFAULT`` (``CultureInfo.GetUserDefaultLocaleName``),
    and the calendar is read for that name without ``LOCALE_NOUSEROVERRIDE``, as .NET reads
    it for the current culture (``CultureData._bUseOverrides``,
    ``CalendarData.GetCalendarsCore``). Raises ``OSError`` when either cannot be read.
    """
    name = _locale_string(None, _LOCALE_SNAME, _LOCALE_NAME_MAX_LENGTH)
    calendar_type = wintypes.DWORD()
    length = ctypes.sizeof(calendar_type) // ctypes.sizeof(ctypes.c_wchar)
    if _kernel32.GetLocaleInfoEx(name, _LOCALE_ICALENDARTYPE | _LOCALE_RETURN_NUMBER, ctypes.byref(calendar_type), length) == 0:
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined,unused-ignore]
    return UserLocale(name=name, calendar_type=calendar_type.value)


def _locale_string(locale_name: str | None, lctype: int, length: int) -> str:
    """One string value of ``GetLocaleInfoEx``; an empty one counts as unreadable."""
    buffer = ctypes.create_unicode_buffer(length)
    if _kernel32.GetLocaleInfoEx(locale_name, lctype, buffer, length) == 0:
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined,unused-ignore]
    if not buffer.value:
        msg = f"GetLocaleInfoEx returned an empty value for LCTYPE {lctype:#x}"
        raise OSError(msg)
    return buffer.value
