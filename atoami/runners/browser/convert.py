# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Turning the values of browser files into column values (docs/design/10-normalized-schema.md 10.11「列の変換規則」).

Times are converted with integer arithmetic only: the Hindsight converter goes through ``float`` and is off by up to 2 µs
(ADR-0093). The encoding of a time column comes from the catalog and is never guessed from the size of the value.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from atoami.runners.common import format_utc_iso

#: 1601-01-01 UTC in microseconds before the Unix epoch.
WEBKIT_EPOCH_OFFSET_US = 11_644_473_600 * 1_000_000
_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_US_PER_UNIT = {"webkit_us": 1, "webkit_ms": 1_000, "unix_us": 1, "unix_ms": 1_000, "unix_s": 1_000_000}
#: A FILETIME counts 100 ns from 1601-01-01 UTC, so ten of them are a microsecond and anything below is dropped.
_FILETIME_PER_US = 10
_DECIMAL = re.compile(r"\s*[+-]?\d+(?:\.\d*)?(?:[eE][+-]?\d+)?\s*")
_INTEGER = re.compile(r"\s*[+-]?\d+\s*")
_MICROSECONDS_PER_SECOND = 1_000_000


class SqliteText(bytes):
    """A TEXT value of a SQLite database, which ``text_factory`` hands over as the stored bytes.

    A BLOB arrives as plain ``bytes``, so the subclass is what tells the two apart without a ``typeof`` column.
    """

    __slots__ = ()


class JsonNumber(str):
    """The literal of a JSON number with a fraction or an exponent, as written in the file.

    A time given in seconds (``active_time``) is read from its digits rather than from the float they round to.
    """

    __slots__ = ()


def load_json(text: str | bytes) -> Any:  # noqa: ANN401 -- JSON
    """Parse JSON keeping the literal of every non-integer number."""
    return json.loads(text, parse_float=JsonNumber)


@dataclass(frozen=True, slots=True)
class Instant:
    """A converted time: its UTC ISO 8601 text and its Unix milliseconds."""

    text: str
    unix_ms: int


def _scaled(number: int, form: str) -> int:
    """An integer of the encoding ``form`` in microseconds since the encoding's own epoch."""
    return number // _FILETIME_PER_US if form == "filetime" else number * _US_PER_UNIT[form]


def _text_microseconds(text: str, form: str) -> int | None:
    """A number written as text: an integer of any encoding, or a decimal of seconds."""
    if _INTEGER.fullmatch(text):
        return _scaled(int(text), form)
    if form == "unix_s" and _DECIMAL.fullmatch(text):
        # The digits are read as written, not through a float, and the 7th decimal place and beyond are dropped.
        return int(Decimal(text) * _MICROSECONDS_PER_SECOND)
    return None


def _microseconds(value: object, form: str) -> int | None:
    """The value in microseconds since the encoding's own epoch; None when the value is not a number of that encoding."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return _scaled(value, form)
    if isinstance(value, float):
        # A REAL stored by SQLite: only seconds are ever fractional (10.11), and the shortest decimal of the double is used.
        return int(Decimal(repr(value)) * _US_PER_UNIT[form]) if form == "unix_s" else None
    text = value.decode("utf-8", errors="strict") if isinstance(value, bytes) else value
    return _text_microseconds(text, form) if isinstance(text, str) else None


def convert_time(value: object, form: str) -> tuple[Instant | None, bool]:
    """A time column's value as ``(instant, unconvertible)``.

    ``instant`` is None for a value of 0 (Chromium writes "no time" as 0), and for a value that is negative or does not fit a
    ``datetime``; those two cases differ in ``unconvertible``, which is True when the value is kept in
    ``details.unconvertible_times``. A value that is not a number of the declared encoding is unconvertible too.
    """
    try:
        micros = _microseconds(value, form)
    except (UnicodeDecodeError, ValueError, ArithmeticError):
        # A text that is no number, and a REAL that is infinite or whose decimal does not fit.
        return None, True
    if micros is None:
        return None, True
    if micros == 0:
        return None, False
    if micros < 0:
        return None, True
    unix_us = micros - WEBKIT_EPOCH_OFFSET_US if form in ("webkit_us", "webkit_ms", "filetime") else micros
    try:
        moment = _UNIX_EPOCH + timedelta(microseconds=unix_us)
    except OverflowError:
        return None, True
    return Instant(text=format_utc_iso(moment), unix_ms=unix_us // 1_000), False


def hex_text(raw: bytes) -> str:
    """Bytes as lowercase hexadecimal without separators."""
    return raw.hex()


def sqlite_value(value: object, declared: str) -> tuple[object, str | None]:
    """A non-time SQLite value as ``(column value, bytes held back as hex)``.

    The second element is set when a TEXT value is not UTF-8: the column is then null and the bytes go to
    ``details.undecodable_columns``. The value is NOT checked against ``declared`` here (:func:`sqlite_mismatch` does that).
    """
    if value is None:
        return None, None
    if isinstance(value, SqliteText):
        try:
            return bytes(value).decode("utf-8"), None
        except UnicodeDecodeError:
            return None, hex_text(bytes(value))
    if isinstance(value, bytes):
        return hex_text(value), None
    if declared == "REAL" and isinstance(value, int) and not isinstance(value, bool):
        return float(value), None
    return value, None


def sqlite_mismatch(value: object, declared: str) -> bool:
    """Whether the storage class of ``value`` differs from the catalog's declared type (10.11「カタログと実際のファイルの違い」)."""
    if value is None:
        return False
    if declared == "INTEGER":
        return not isinstance(value, int)
    if declared == "REAL":
        return not isinstance(value, (int, float))
    if declared == "TEXT":
        return not isinstance(value, SqliteText)
    return isinstance(value, SqliteText) or not isinstance(value, bytes)  # BLOB
