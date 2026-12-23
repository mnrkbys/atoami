# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Windows calendar check in front of EZ Tools (docs/design/08「.NETツールのカルチャ」).

The Win32 reader and the platform are both replaced, so every case runs on any OS.
"""

from __future__ import annotations

import pytest

from atoami.runners import regional_format
from atoami.runners.regional_format import UserLocale, calendar_problem, check_ez_tools_regional_format

CAL_GREGORIAN = 1
CAL_JAPAN = 3
CAL_THAI = 7
CAL_PERSIAN = 22

#: CAL_GREGORIAN, _US, _ME_FRENCH, _ARABIC, _XLIT_ENGLISH and _XLIT_FRENCH.
GREGORIAN_VARIANTS = (1, 2, 9, 10, 11, 12)

EN_US = UserLocale(name="en-US", calendar_type=CAL_GREGORIAN)


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(regional_format, "_IS_WINDOWS", True)


def _serve(monkeypatch: pytest.MonkeyPatch, locale: UserLocale) -> list[UserLocale]:
    """Replace the Win32 reader with one returning ``locale``; the list records each read."""
    reads: list[UserLocale] = []

    def _read() -> UserLocale:
        reads.append(locale)
        return locale

    monkeypatch.setattr(regional_format, "read_user_locale", _read)
    return reads


@pytest.mark.parametrize("calendar_type", GREGORIAN_VARIANTS)
def test_every_gregorian_calendar_variant_is_accepted(calendar_type: int) -> None:
    assert calendar_problem(UserLocale(name="ar-EG", calendar_type=calendar_type)) is None


@pytest.mark.parametrize(
    ("calendar_type", "calendar_name"),
    [(CAL_JAPAN, "Japanese era"), (CAL_THAI, "Thai Buddhist"), (CAL_PERSIAN, "Persian"), (99, "a non-Gregorian calendar")],
)
def test_a_non_gregorian_calendar_is_refused(calendar_type: int, calendar_name: str) -> None:
    problem = calendar_problem(UserLocale(name="ja-JP", calendar_type=calendar_type))

    assert problem is not None
    assert f"its calendar is {calendar_name} (calendar type {calendar_type})" in problem
    assert "Gregorian" in problem


@pytest.mark.usefixtures("windows")
def test_a_gregorian_locale_lets_the_run_start(monkeypatch: pytest.MonkeyPatch) -> None:
    reads = _serve(monkeypatch, EN_US)

    check_ez_tools_regional_format(["recmd", "hayabusa"])

    assert reads == [EN_US]


@pytest.mark.usefixtures("windows")
def test_a_time_separator_other_than_a_colon_no_longer_matters(monkeypatch: pytest.MonkeyPatch) -> None:
    """fi-FI writes "23.30.22" for "HH:mm:ss"; the tools' --dt quotes ":" so it never reaches them."""
    _serve(monkeypatch, UserLocale(name="fi-FI", calendar_type=CAL_GREGORIAN))

    check_ez_tools_regional_format(["amcache_parser", "jlecmd"])


@pytest.mark.usefixtures("windows")
def test_a_non_gregorian_calendar_refuses_the_run_naming_the_cause_and_the_fix(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, UserLocale(name="ja-JP", calendar_type=CAL_JAPAN))

    with pytest.raises(ValueError, match=r"^E_SYSTEM_REGIONAL_FORMAT_UNSUPPORTED: ") as excinfo:
        check_ez_tools_regional_format(["lecmd"])

    message = str(excinfo.value)
    assert "regional format ja-JP" in message
    assert "Japanese era (calendar type 3)" in message
    assert "Control Panel > Region > Additional settings > Date" in message


@pytest.mark.usefixtures("windows")
def test_a_format_that_cannot_be_read_refuses_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def _unreadable() -> UserLocale:
        msg = "GetLocaleInfoEx failed"
        raise OSError(msg)

    monkeypatch.setattr(regional_format, "read_user_locale", _unreadable)

    with pytest.raises(ValueError, match=r"^E_SYSTEM_REGIONAL_FORMAT_UNSUPPORTED: could not read .*GetLocaleInfoEx failed"):
        check_ez_tools_regional_format(["mftecmd"])


@pytest.mark.usefixtures("windows")
def test_a_run_without_ez_tools_does_not_read_the_format(monkeypatch: pytest.MonkeyPatch) -> None:
    reads = _serve(monkeypatch, UserLocale(name="th-TH", calendar_type=CAL_THAI))

    check_ez_tools_regional_format(["hayabusa", "volatility3", None])

    assert reads == []


def test_only_windows_is_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(regional_format, "_IS_WINDOWS", False)
    reads = _serve(monkeypatch, UserLocale(name="th-TH", calendar_type=CAL_THAI))

    check_ez_tools_regional_format(["recmd", "pecmd"])

    assert reads == []


def test_the_datetime_format_quotes_the_time_separator_and_carries_the_offset() -> None:
    """An unquoted ":" is the culture's separator; --mp would replace the whole format."""
    assert regional_format.EZ_TOOLS_DATETIME_ARGS == ("--dt", "yyyy-MM-dd HH':'mm':'ss.fffffffK")
