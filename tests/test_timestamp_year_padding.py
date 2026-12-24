# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The normalized time text always has a four-digit year, so a year below 1000 reads back (docs/design/10 「共通規約」).

``strftime("%Y")`` does not zero-pad such a year on glibc: ``0001-01-01`` became ``1-01-01``, and ``_to_unix_ms`` raised on it.
"""

# ruff: noqa: S101, SLF001

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from atoami.mcp.evidence_files import _modified_at
from atoami.runners.common import _normalize_to_iso_z, _to_unix_ms, format_utc_iso
from atoami.runners.disk.bodyfile_timeline import epoch_to_iso_z
from atoami.runners.srum.srum import _iso as srum_iso
from atoami.runners.ual.ual import _boot_time, _place_days

if TYPE_CHECKING:
    from pathlib import Path

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _expected_unix_ms(year: int) -> int:
    return (datetime(year, 1, 1, tzinfo=UTC) - _EPOCH) // timedelta(milliseconds=1)


@pytest.mark.parametrize("year", [1, 999, 1000, 1601, 9999])
def test_a_year_of_any_size_is_four_digits_and_has_an_exact_unix_ms(year: int) -> None:
    text = _normalize_to_iso_z(f"{year:04d}-01-01 00:00:00.0000000+00:00")

    assert text == f"{year:04d}-01-01T00:00:00.000000Z"
    assert _to_unix_ms(text) == _expected_unix_ms(year)


@pytest.mark.parametrize("year", [1, 999, 1000, 9999])
def test_the_t_separated_and_z_forms_give_the_same_text(year: int) -> None:
    assert _normalize_to_iso_z(f"{year:04d}-12-31T23:59:59.1234567Z") == f"{year:04d}-12-31T23:59:59.123456Z"


def test_the_evtx_and_memory_conversions_return_the_padded_text_with_its_unix_ms() -> None:
    """They hand the normalizer's text and milliseconds on as they are, so a year-1 event no longer completes with ``1-01-01``."""
    from atoami.runners.evtx.common import utc_timestamp_and_unix_ms  # noqa: PLC0415
    from atoami.runners.memory.convert import _utc_instant  # noqa: PLC0415

    expected = ("0001-01-01T00:00:00.000000Z", -62135596800000)
    assert utc_timestamp_and_unix_ms("0001-01-01T00:00:00Z") == expected
    assert _utc_instant("0001-01-01T00:00:00+00:00") == expected


@pytest.mark.parametrize("text", ["0001-01-01 00:00:00+09:00", "9999-12-31T23:59:59-05:00"])
def test_an_offset_that_leaves_no_utc_time_is_not_a_time(text: str) -> None:
    assert _normalize_to_iso_z(text) is None


def test_the_shared_formatter_pads_the_year_and_keeps_the_microseconds() -> None:
    assert format_utc_iso(datetime(1, 2, 3, 4, 5, 6, 7, tzinfo=UTC)) == "0001-02-03T04:05:06.000007Z"
    assert format_utc_iso(datetime(2024, 1, 15, 9, 0, 0, tzinfo=UTC)) == "2024-01-15T09:00:00.000000Z"


def test_the_converters_that_can_see_a_small_year_use_the_shared_formatter() -> None:
    assert srum_iso(datetime(1, 1, 1, tzinfo=UTC)) == "0001-01-01T00:00:00.000000Z"
    assert epoch_to_iso_z("-62135596800") == "0001-01-01T00:00:00.000000Z"
    assert _boot_time("00010101000000.000000+000")[0] == "0001-01-01T00:00:00.000000Z"
    placed, _ = _place_days({"Day1": 3}, 5)
    assert placed == [("0005-01-01T00:00:00.000000Z", 3)]


def test_an_evidence_file_modified_before_1970_is_listed_with_that_time(tmp_path: Path) -> None:
    """Windows refuses such a time in ``datetime.fromtimestamp``."""
    path = tmp_path / "old.txt"
    path.write_text("x", encoding="utf-8")
    os.utime(path, (-86400, -86400))

    assert _modified_at(path) == "1969-12-31T00:00:00Z"
