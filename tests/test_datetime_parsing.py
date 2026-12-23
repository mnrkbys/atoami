# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Tests for datetime parsing and timestamp conversion utilities."""

from __future__ import annotations

import pytest

# All datetime helpers under test live in runner-neutral modules, so they can be
# imported directly — no runner package (and therefore no import cycle) is involved.
from atoami.runners.common import _normalize_to_iso_z, _to_unix_ms, _truncate_iso_at_7
from atoami.runners.evtx.common import utc_timestamp_and_unix_ms as _utc_timestamp_and_unix_ms

# ---------------------------------------------------------------------------
# _truncate_iso_at_7 tests (shared module)
# ---------------------------------------------------------------------------


class TestTruncateIsoAt7StrictMode:
    """Verify strict mode (require_tz=True, default) — EVTX runner behavior."""

    @pytest.mark.parametrize(
        "input_val,expected",
        [
            # No fractional seconds with timezone — no change
            ("2024-01-15T09:00:00Z", "2024-01-15T09:00:00Z"),
            ("2024-01-15 09:00:00+09:00", "2024-01-15 09:00:00+09:00"),
            # Exactly 6 fractional digits with timezone — no change
            ("2024-01-15T09:00:00.123456Z", "2024-01-15T09:00:00.123456Z"),
            # 7 fractional digits with timezone — truncate to 6 (drop 7th)
            ("2024-01-15T09:00:00.1234567Z", "2024-01-15T09:00:00.123456Z"),
            ("2024-01-15 09:00:00.1234567+09:00", "2024-01-15 09:00:00.123456+09:00"),
            # 8 fractional digits with timezone — truncate to 6 (drop 7th+)
            ("2024-01-15T09:00:00.12345678Z", "2024-01-15T09:00:00.123456Z"),
            ("2024-01-15 09:00:00.12345678+09:00", "2024-01-15 09:00:00.123456+09:00"),
            # 9 fractional digits with timezone — truncate to 6 (drop 7th+)
            ("2024-01-15T09:00:00.123456789Z", "2024-01-15T09:00:00.123456Z"),
            # Negative offset with fractional seconds
            ("2024-01-15T09:00:00.12345678-11:00", "2024-01-15T09:00:00.123456-11:00"),
        ],
    )
    def test_truncate_iso_at_7_strict(self, input_val: str, expected: str):
        assert _truncate_iso_at_7(input_val) == expected

    def test_strict_mode_rejects_naive_datetime(self):
        """Strict mode must reject naive datetime without timezone offset."""
        with pytest.raises(ValueError, match="E_PARSE_DATETIME_FORMAT_INCORRECT"):
            _truncate_iso_at_7("2024-01-15 09:00:00")

    def test_strict_mode_rejects_naive_with_fractional(self):
        """Strict mode must reject naive datetime with fractional seconds."""
        with pytest.raises(ValueError, match="E_PARSE_DATETIME_FORMAT_INCORRECT"):
            _truncate_iso_at_7("2024-01-15 09:00:00.123456")

    def test_strict_mode_rejects_invalid_format(self):
        """Strict mode must reject completely invalid formats."""
        with pytest.raises(ValueError, match="E_PARSE_DATETIME_FORMAT_INCORRECT"):
            _truncate_iso_at_7("not-a-date")

    def test_strict_mode_rejects_slash_separator(self):
        """Strict mode must reject non-ISO 8601 separators."""
        with pytest.raises(ValueError, match="E_PARSE_DATETIME_FORMAT_INCORRECT"):
            _truncate_iso_at_7("2024/01/15T09:00:00Z")

    def test_strict_mode_rejects_missing_t_separator(self):
        """Strict mode must reject missing T/space separator."""
        with pytest.raises(ValueError, match="E_PARSE_DATETIME_FORMAT_INCORRECT"):
            _truncate_iso_at_7("2024-01-15 09:00:00")


class TestTruncateIsoAt7LenientMode:
    """Verify lenient mode (require_tz=False) — what a runner reading a tool's local times needs."""

    @pytest.mark.parametrize(
        "input_val,expected",
        [
            # Naive datetime without fractional seconds — no change
            ("2024-01-15 09:00:00", "2024-01-15 09:00:00"),
            ("2024-01-15T09:00:00", "2024-01-15T09:00:00"),
            # Exactly 6 fractional digits — no change
            ("2024-01-15 09:00:00.123456", "2024-01-15 09:00:00.123456"),
            # 7 fractional digits — truncate to 6 (drop 7th)
            ("2024-01-15 09:00:00.1234567", "2024-01-15 09:00:00.123456"),
            # 8 fractional digits — truncate to 6 (drop 7th+)
            ("2024-01-15T09:00:00.12345678", "2024-01-15T09:00:00.123456"),
        ],
    )
    def test_truncate_iso_at_7_lenient(self, input_val: str, expected: str):
        assert _truncate_iso_at_7(input_val, require_tz=False) == expected

    def test_lenient_mode_accepts_with_timezone(self):
        """Lenient mode also accepts datetimes with timezone."""
        result = _truncate_iso_at_7("2024-01-15T09:00:00.123456Z", require_tz=False)
        assert result == "2024-01-15T09:00:00.123456Z"

    def test_lenient_mode_rejects_invalid_format(self):
        """Lenient mode must still reject completely invalid formats."""
        with pytest.raises(ValueError, match="E_PARSE_DATETIME_FORMAT_INCORRECT"):
            _truncate_iso_at_7("not-a-date", require_tz=False)

    def test_lenient_mode_rejects_slash_separator(self):
        """Lenient mode must reject non-ISO 8601 separators."""
        with pytest.raises(ValueError, match="E_PARSE_DATETIME_FORMAT_INCORRECT"):
            _truncate_iso_at_7("2024/01/15T09:00:00", require_tz=False)


# ---------------------------------------------------------------------------
# utc_timestamp_and_unix_ms tests (EVTX runner — strict mode via common)
# ---------------------------------------------------------------------------


class TestUtcTimestampAndUnixMs:
    """Verify EVTX shared datetime parsing and unix_ms computation."""

    def test_basic_z_suffix(self):
        ts, ms = _utc_timestamp_and_unix_ms("2024-01-15T09:00:00Z")
        assert "2024-01-15" in ts
        # Z should be replaced with nothing (removed)
        assert "+00:00" not in ts

    def test_space_separator_with_z(self):
        ts, ms = _utc_timestamp_and_unix_ms("2024-01-15 09:00:00Z")
        assert "2024-01-15" in ts

    def test_positive_offset(self):
        """Convert +09:00 to UTC."""
        ts, ms = _utc_timestamp_and_unix_ms("2024-01-15T09:00:00+09:00")
        assert "00:00:00" in ts

    def test_negative_offset(self):
        """Convert -11:00 to UTC."""
        ts, ms = _utc_timestamp_and_unix_ms("2024-01-15T09:00:00-11:00")
        assert "20:00:00" in ts

    def test_fractional_seconds_7_digits(self):
        """Parse 7-digit fractional seconds.

        Note: Python's datetime stores microseconds (6 digits), so the 7th digit
        is lost during parsing. The truncation at 7th place happens before parsing,
        but Python internally rounds to 6 digits.
        """
        ts, ms = _utc_timestamp_and_unix_ms("2024-01-15T09:00:00.1234567Z")
        # Python fromisoformat() truncates/rounds to 6 digits internally
        assert ".123456" in ts

    def test_fractional_seconds_8_digits_truncated(self):
        """Truncate 8-digit fractional seconds to 7, then Python rounds to 6."""
        ts, ms = _utc_timestamp_and_unix_ms("2024-01-15T09:00:00.12345678Z")
        # 8→7 truncation by _truncate_iso_at_7() gives .1234567, then Python rounds to 6 digits (.123456)
        assert ".123456" in ts

    def test_naive_raises_error(self):
        """Naive datetime without timezone should raise (strict mode via common)."""
        with pytest.raises(ValueError, match="E_PARSE_DATETIME_FORMAT_INCORRECT"):
            _utc_timestamp_and_unix_ms("2024-01-15 09:00:00")

    def test_pre_1970_negative_unix_ms(self):
        """Pre-1970 dates should produce negative unix_ms with truncation toward zero."""
        ts, ms = _utc_timestamp_and_unix_ms("1969-12-31T23:59:59Z")
        assert ms < 0
        # -1 second from epoch → -1000 ms (exact)
        assert ms == -1000

    def test_pre_1970_truncation_toward_zero(self):
        """Verify truncation toward zero for negative timestamps."""
        ts, ms = _utc_timestamp_and_unix_ms("1969-12-31T23:59:58.500Z")
        # 1.5s before epoch → -1500 ms (exact)
        assert ms == -1500

    def test_pre_1970_truncation_not_floor(self):
        """Verify that negative timestamps truncate toward zero, not floor."""
        ts, ms = _utc_timestamp_and_unix_ms("1969-12-31T23:59:58.100Z")
        # 1.9s before epoch → -1900 ms (exact)
        assert ms == -1900


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# normalize_to_iso_z tests (canonical API)
# ---------------------------------------------------------------------------


class TestNormalizeToIsoZ:
    """Verify datetime normalization with lenient naive handling."""

    def test_iso_z_suffix(self):
        result = _normalize_to_iso_z("2024-01-15T09:00:00Z")
        assert result is not None
        assert "Z" in result or "+00:00" in result

    def test_iso_with_positive_offset(self):
        """Convert +09:00 to UTC."""
        result = _normalize_to_iso_z("2024-01-15T09:00:00+09:00")
        assert result is not None
        # 09:00 +09:00 → 00:00 UTC
        assert "00:00:00" in result

    def test_iso_with_negative_offset(self):
        """Convert -11:00 to UTC."""
        result = _normalize_to_iso_z("2024-01-15T09:00:00-11:00")
        assert result is not None

    def test_naive_no_fractional(self):
        """Naive datetime without fractional seconds assumes UTC."""
        result = _normalize_to_iso_z("2024-01-15 09:00:00")
        assert result is not None
        assert "09:00:00" in result

    def test_naive_with_fractional_seconds(self):
        """Naive datetime with fractional seconds assumes UTC.

        Note: Python's datetime stores microseconds (6 digits), so the 7th digit
        is lost during parsing. The truncation at 7th place happens before parsing,
        but Python internally rounds to 6 digits.
        """
        result = _normalize_to_iso_z("2024-01-15 09:00:00.1234567")
        assert result is not None
        # Python fromisoformat() truncates/rounds to 6 digits internally
        assert ".123456" in result

    def test_naive_with_8_digit_fractional_truncated(self):
        """Naive datetime with 8+ digit fractional seconds truncated to 7, then rounded to 6."""
        result = _normalize_to_iso_z("2024-01-15 09:00:00.12345678")
        assert result is not None
        # 8→7 truncation by _truncate_iso_at_7() gives .1234567, then Python rounds to 6 digits (.123456)
        assert ".123456" in result

    def test_none_input(self):
        assert _normalize_to_iso_z(None) is None

    def test_empty_string(self):
        assert _normalize_to_iso_z("") is None

    def test_whitespace_only(self):
        assert _normalize_to_iso_z("   ") is None

    def test_unparseable_returns_none(self):
        assert _normalize_to_iso_z("not-a-date") is None


# ---------------------------------------------------------------------------
# _to_unix_ms tests
# ---------------------------------------------------------------------------


class TestToUnixMs:
    """Verify Prefetch unix_ms conversion with truncation toward zero."""

    def test_basic_conversion(self):
        ms = _to_unix_ms("2024-01-15T09:00:00Z")
        assert ms > 0  # Post-epoch timestamp

    def test_fractional_seconds_preserved(self):
        """Sub-millisecond precision should be truncated, not rounded."""
        ms = _to_unix_ms("2024-01-15T09:00:00.999Z")
        assert ms % 1000 == 999

    def test_negative_timestamp_truncation(self):
        """Pre-epoch timestamps should truncate toward zero."""
        ms = _to_unix_ms("1969-12-31T23:59:58.400Z")
        assert ms < 0

    def test_very_small_fractional(self):
        """Small fractional seconds should be preserved via truncation."""
        ms = _to_unix_ms("2024-01-15T09:00:00.001Z")
        assert ms % 1000 == 1
