# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Shared datetime and tool-output parsing utilities for all runners."""

from __future__ import annotations

import csv
import ipaddress
import json
import re
from datetime import UTC, datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path
    from typing import TextIO

# Maximum fractional seconds digits to store (microsecond precision)
_MAX_FRAC_DIGITS = 6

# ISO 8601 datetime pattern with timezone (Z or ±HH:MM) — strict mode (TZ required)
_ISO_DATETIME_STRICT_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$",
)

# ISO 8601 datetime pattern — lenient mode (PECmd runner, TZ optional)
_ISO_DATETIME_LENIENT_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})?$",
)


def _truncate_iso_at_7(value: str, *, require_tz: bool = True) -> str:
    """Truncate ISO 8601 datetime at the 7th decimal place.

    Per design spec, fractional seconds beyond the 7th digit are truncated,
    so stored values contain at most 6 fractional digits. This also resolves
    Python's ``datetime.fromisoformat()`` limitation (microseconds = 6 digits).

    Args:
        value: ISO 8601 datetime string to truncate.
        require_tz: If True (default), reject naive datetimes without timezone offset.
                    If False, accept naive datetimes (PECmd runner behavior).

    Returns:
        The input string with fractional seconds truncated to at most 6 digits.

    Raises:
        ValueError: If the input does not match the expected ISO 8601 format.

    Examples::

        >>> _truncate_iso_at_7("2024-01-15T09:00:00.123456")
        '2024-01-15T09:00:00.123456'
        >>> _truncate_iso_at_7("2024-01-15T09:00:00.1234567")
        '2024-01-15T09:00:00.123456'
        >>> _truncate_iso_at_7("2024-01-15T09:00:00.12345678")
        '2024-01-15T09:00:00.123456'
    """
    # Validate ISO 8601 format using regex based on timezone requirement
    if require_tz:
        if not _ISO_DATETIME_STRICT_RE.match(value):
            msg = "E_PARSE_DATETIME_FORMAT_INCORRECT: datetime string format is incorrect"
            raise ValueError(msg)
    elif not _ISO_DATETIME_LENIENT_RE.match(value):
        msg = "E_PARSE_DATETIME_FORMAT_INCORRECT: datetime string format is incorrect"
        raise ValueError(msg)

    # Find the fractional-second separator (.)
    frac_idx = value.find(".")
    if frac_idx == -1:
        return value  # no fractional seconds — nothing to truncate

    # Find where the fractional digits end (first non-digit after the dot)
    digit_start = frac_idx + 1
    digit_end = digit_start
    while digit_end < len(value) and value[digit_end].isdigit():
        digit_end += 1

    num_digits = digit_end - digit_start
    if num_digits <= _MAX_FRAC_DIGITS:
        return value  # no truncation needed

    # Keep first `_MAX_FRAC_DIGITS` fractional digits, preserve everything after (e.g. timezone offset)
    return value[: frac_idx + _MAX_FRAC_DIGITS + 1] + value[digit_end:]


def _normalize_to_iso_z(value: str | None) -> str | None:
    """Normalize a datetime string to ISO 8601 with trailing Z, always 6-digit microseconds.

    Handles JLECmd/LECcmd/PecMD style inputs in both formats:
      - Space-separated: ``"2024-01-15 09:00:00.0000000"``
      - T-separated:     ``"2024-01-15T09:00:00.123456Z"``
      - With TZ offset:  ``"2024-01-15T09:00:00+09:00"``
      - Naive (no TZ):   ``"2024-01-15 09:00:00"`` → treated as UTC

    All outputs use ``%Y-%m-%dT%H:%M:%S.%fZ`` format (microseconds always present,
    even when zero).  This avoids the ``datetime.isoformat()`` pitfall where
    ``microsecond == 0`` causes ``.000000`` to be omitted.

    Returns ``None`` for empty / unparseable input.
    """
    if value is None:
        return None

    try:
        utc_timestamp, _ = _utc_timestamp_and_unix_ms(value, require_tz=False)
    except ValueError:
        return None
    return utc_timestamp


def format_utc_iso(moment: datetime) -> str:
    """``moment`` as ``YYYY-MM-DDTHH:MM:SS.ffffffZ`` with a four-digit year, whatever the platform.

    ``strftime("%Y")`` does not zero-pad a year below 1000 on glibc, so it writes ``1-01-01T...`` for year 1 and nothing
    can read that back. The fields are written out instead (docs/design/10-normalized-schema.md「共通規約」). ``moment``
    is taken as UTC as it stands; convert it first when it carries another offset.
    """
    return (
        f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}T{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}.{moment.microsecond:06d}Z"
    )


def _utc_timestamp_and_unix_ms(value: str, *, require_tz: bool) -> tuple[str, int]:
    """Parse datetime text and return (UTC ISO8601 Z text, unix_ms).

    Fractional seconds are truncated at the 7th decimal place per design spec.
    When ``require_tz`` is True, naive datetimes are rejected.
    """
    text = value.strip()
    if not text:
        msg = "E_PARSE_DATETIME_FORMAT_INCORRECT: datetime string format is incorrect"
        raise ValueError(msg)

    normalized = _truncate_iso_at_7(text, require_tz=require_tz)
    normalized = normalized.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)

    if parsed.tzinfo is None:
        if require_tz:
            msg = "E_PARSE_DATETIME_TZ_UNKNOWN: timezone offset is required"
            raise ValueError(msg)
        parsed = parsed.replace(tzinfo=UTC)

    try:
        utc_dt = parsed.astimezone(UTC)
    except OverflowError as exc:
        # An offset that moves the instant before year 1 or past year 9999 leaves no UTC time to name.
        msg = "E_PARSE_DATETIME_FORMAT_INCORRECT: datetime string format is incorrect"
        raise ValueError(msg) from exc
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    delta = utc_dt - epoch
    total_us = (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds
    unix_ms = int(total_us / 1_000)
    return format_utc_iso(utc_dt), unix_ms


def _to_unix_ms(utc_z_text: str) -> int:
    """Convert an ISO 8601 UTC Z string to UNIX epoch milliseconds."""
    _, unix_ms = _utc_timestamp_and_unix_ms(utc_z_text, require_tz=False)
    return unix_ms


# ---------------------------------------------------------------------------
# Tool output parsing
# ---------------------------------------------------------------------------


#: Text read from the stream at a time while scanning a tool's JSON output.
_READ_CHARS = 1 << 16

_JSON_DECODER = json.JSONDecoder()

#: What a number may go on with after the part that has been read (digits, a decimal point, an exponent and its sign).
_NUMBER_CONTINUATION = re.compile(r"[0-9eE+\-.]*")

#: The characters a literal or number is made of: a token that runs up to the end of what is held may be cut by the read.
_TOKEN_CHARACTERS = re.compile(r"[0-9A-Za-z+\-.]*")

#: The longest token a read can be taken to have cut. The longest literal is nine characters and no number
#: has a suffix like this many, so a longer run of such characters is text, not a value waiting for its end.
_MAX_CUT_TOKEN = 64


class _Scanner:
    """Walk a stream of JSON output value by value, holding the value being decoded and one read, no more.

    ``buffer[index]`` is the next character, on line ``line``. Text that has been consumed is dropped when the
    next read is taken, so what is held is bounded by the value in hand plus a read however long the output
    or its lines are.
    """

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self.buffer = ""
        self.index = 0
        self.line = 1
        self._at_end = False

    def _fill(self) -> bool:
        """Read more after what is held (reading at least as much as is held, so a long value is not decoded over and over)."""
        if self._at_end:
            return False
        more = self._stream.read(max(_READ_CHARS, len(self.buffer) - self.index))
        if not more:
            self._at_end = True
            return False
        self.buffer = self.buffer[self.index :] + more
        self.index = 0
        return True

    def advance(self, to: int) -> None:
        """Move to ``to``, counting the line breaks passed."""
        self.line += self.buffer.count("\n", self.index, to)
        self.index = to

    def skip_whitespace(self) -> bool:
        """Move to the next character that is not whitespace; False when the output ends first."""
        while True:
            index = self.index
            while index < len(self.buffer) and self.buffer[index].isspace():
                index += 1
            self.advance(index)
            if index < len(self.buffer):
                return True
            if not self._fill():
                return False

    def skip_line(self) -> None:
        """Move to the start of the next line, discarding the rest of this one."""
        while True:
            newline = self.buffer.find("\n", self.index)
            if newline >= 0:
                self.advance(newline + 1)
                return
            self.advance(len(self.buffer))
            if not self._fill():
                return

    def _error_may_be_the_read(self, error: json.JSONDecodeError) -> bool:
        """Whether more text could turn this decode error into a success, because the read cut the value short.

        True when the text ran out, a string or a ``\\uXXXX`` escape is cut off, or the error is at a token (a
        number or literal) that runs to the end of what is held. An error at a character that is there, and
        cannot be the rest of a token, is final however near the end it is.
        """
        if error.msg.startswith("Unterminated string"):
            return True
        if error.msg.startswith("Invalid \\u") and len(self.buffer) - error.pos <= 6:  # noqa: PLR2004 -- the length of \uXXXX
            return True
        return len(self.buffer) - error.pos <= _MAX_CUT_TOKEN and _TOKEN_CHARACTERS.fullmatch(self.buffer, error.pos) is not None

    def _success_may_be_the_read(self, value: Any, end: int) -> bool:  # noqa: ANN401 -- any JSON value
        """Whether a value that decoded is only the part of a number (or literal) the read let through.

        ``raw_decode`` stops at the first character that cannot go on a number, so ``1e`` of ``1e3`` decodes as
        ``1`` with the ``e`` still ahead. A number is complete only when what follows it in the buffer is not
        more of a number; if the buffer ends inside such a run, the rest may still be unread.
        """
        if isinstance(value, (dict, list, str)):
            return False  # closed by its own delimiter
        return len(self.buffer) - end <= _MAX_CUT_TOKEN and _NUMBER_CONTINUATION.fullmatch(self.buffer, end) is not None

    def decode(self) -> tuple[Any, json.JSONDecodeError | None]:
        """Decode the value at the position and move past it; on failure return the error and stay where it began."""
        while True:
            try:
                value, end = _JSON_DECODER.raw_decode(self.buffer, self.index)
            except json.JSONDecodeError as error:
                if self._error_may_be_the_read(error) and self._fill():
                    continue
                return None, error
            if self._success_may_be_the_read(value, end) and self._fill():
                continue
            self.advance(end)
            return value, None


def _object_or_none(value: Any, *, objects_only: bool) -> dict[str, Any] | None:  # noqa: ANN401 -- any JSON value
    if isinstance(value, dict):
        return value
    if objects_only:
        msg = "the tool's output must contain JSON objects only"
        raise TypeError(msg)
    return None


def _refuse(scanner: _Scanner, error: json.JSONDecodeError, invalid_lines: list[int] | None, *, line_position: int | None = None) -> None:
    """Fail on ``error``, or (when the caller collects bad lines) record the line it is on and move past that line.

    ``line_position`` is where the bad line is taken from: the start of the value that did not decode, unless the
    caller knows better (the separator of an array that is wrong).
    """
    if invalid_lines is None:
        raise error
    if line_position is not None:
        scanner.advance(line_position)
    invalid_lines.append(scanner.line)
    scanner.skip_line()


def _array_error(scanner: _Scanner, message: str) -> json.JSONDecodeError:
    return json.JSONDecodeError(message, scanner.buffer, scanner.index)


def _iter_array_elements(scanner: _Scanner, invalid_lines: list[int] | None, *, objects_only: bool) -> Iterator[dict[str, Any]]:
    """Yield the objects of the array the scanner is at the ``[`` of, one element at a time, checking its separators.

    An element comes first or after a comma, and a comma only after an element, as in the JSON grammar; an array
    that breaks that, or ends before its ``]``, is an error (or, collecting bad lines, one bad line).
    """
    scanner.advance(scanner.index + 1)
    expect = "first"  # "first": a value or the end; "comma": a comma or the end; "value": a value
    while True:
        if not scanner.skip_whitespace():
            error = _array_error(scanner, "Unterminated JSON array")
            if invalid_lines is None:
                raise error
            invalid_lines.append(scanner.line)
            return
        character = scanner.buffer[scanner.index]
        if character == "]" and expect != "value":
            scanner.advance(scanner.index + 1)
            return
        if expect == "comma":
            if character != ",":
                _refuse(scanner, _array_error(scanner, "Expecting ',' delimiter"), invalid_lines, line_position=scanner.index)
                return
            scanner.advance(scanner.index + 1)
            expect = "value"
            continue
        if character in ",]":
            _refuse(scanner, _array_error(scanner, "Expecting value"), invalid_lines, line_position=scanner.index)
            return
        value, decode_error = scanner.decode()
        if decode_error is not None:
            _refuse(scanner, decode_error, invalid_lines, line_position=decode_error.pos)
            return
        element = _object_or_none(value, objects_only=objects_only)
        if element is not None:
            yield element
        expect = "comma"


def iter_json_objects_in(stream: TextIO, *, invalid_lines: list[int] | None = None, objects_only: bool = False) -> Iterator[dict[str, Any]]:
    """Yield the objects of a tool's JSON output one at a time, without holding the output.

    The EZTools-family exporters emit either JSON Lines (one object per line, which is what current
    versions write) or a single JSON array, depending on the tool and its version. The output is read as
    a run of JSON values, whatever lines they are on (an object may spread over several lines, and several
    may share one), and a first value that is an array is read element by element. Non-object values are
    dropped, or raise ``TypeError`` with ``objects_only`` (a tool whose output is objects and nothing else,
    where another value means the output is not what it should be).

    Passing a list as ``invalid_lines`` accepts text that is not JSON instead of raising: the line it starts
    on is recorded (1-based, as in the file) and reading goes on from the next line. RECmd needs this because
    it interleaves non-JSON diagnostics into its output; the line numbers let the caller report how many
    lines that cost rather than dropping them without a trace. A complete object is recognized before any
    of its lines is taken for a diagnostic, and a broken record costs only its own lines. The list is complete
    once the iterator is exhausted. Without it, text that is not JSON raises ``JSONDecodeError``.

    ``stream`` is read with ``read`` only, in bounded pieces, so a caller can open it with ``utf-8-sig`` (RECmd
    writes a BOM, and U+FEFF is not whitespace: left on the first line it would fail to parse).
    """
    scanner = _Scanner(stream)
    first = True
    while scanner.skip_whitespace():
        if first and scanner.buffer[scanner.index] == "[":
            first = False
            yield from _iter_array_elements(scanner, invalid_lines, objects_only=objects_only)
            continue
        first = False
        value, error = scanner.decode()
        if error is not None:
            _refuse(scanner, error, invalid_lines)
            continue
        found = _object_or_none(value, objects_only=objects_only)
        if found is not None:
            yield found


def iter_json_objects_from_file(
    json_path: Path,
    *,
    invalid_lines: list[int] | None = None,
    objects_only: bool = False,
) -> Iterator[dict[str, Any]]:
    """Stream a tool's JSON output one object at a time (:func:`iter_json_objects_in` over the file).

    MFTECmd writes JSON Lines, and its ``$MFT`` output reaches hundreds of megabytes
    (815 MB for a 754 MB ``$MFT``), so the file must not be read into memory whole; neither must any
    other Runner's (docs/design/08-runner-contract.md「ツール出力の逐次処理とメモリ」).
    ``utf-8-sig`` tolerates the BOM RECmd writes.
    """
    with json_path.open(encoding="utf-8-sig") as handle:
        yield from iter_json_objects_in(handle, invalid_lines=invalid_lines, objects_only=objects_only)


def write_raw_jsonl(raw_path: Path, records: Iterable[dict[str, Any]]) -> None:
    """Write one JSON object per line as a runner's raw evidence output.

    A runner that parses in-process has no tool output to preserve, so it produces the
    raw artefact itself: one line per record, written as the walk proceeds, so a
    truncated file still reads up to the break (docs/design/08-runner-contract.md
    「外部プロセスを持たないRunnerのraw出力規約」).  An empty input still creates the
    file -- its absence would read as "the runner never ran".
    """
    try:
        with raw_path.open("w", encoding="utf-8", newline="\n") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    except (OSError, TypeError, ValueError) as exc:
        msg = f"E_RAW_WRITE_FAILED: cannot write {raw_path}: {type(exc).__name__}: {exc}"
        raise RuntimeError(msg) from exc


def newest_file(paths: Iterable[Path]) -> Path | None:
    """Return the most recently written of ``paths``, or None when there are none.

    Every EZTools-family runner has to pick its tool's output out of a directory the
    tool named itself. ``st_mtime_ns`` rather than ``st_mtime``: one run's outputs land
    within the same second, and the coarser value ties between them.
    """
    candidates = list(paths)
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime_ns)


def iter_csv_rows(csv_path: Path) -> Iterator[dict[str, str]]:
    """Yield a tool-generated CSV file's rows one at a time as dicts (BOM tolerated), without reading it whole.

    The file is opened with the default newline handling, as ``read_text`` does, so a line break inside a
    quoted cell comes out the same as it did when the whole text was read first.
    """
    with csv_path.open(encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            yield dict(row)


def parse_hex_int(value: object) -> int | None:
    """Parse ``TargetVCN``-style hex text (``0x22D45``) into an int."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return int(text, 16) if text.lower().startswith("0x") else int(text)
    except ValueError:
        return None


def safe_int(value: object, default: int | None = None) -> int | None:
    """Convert a CSV cell to int, returning ``default`` when it is absent or non-numeric."""
    if value is None:
        return default
    text = value.strip() if isinstance(value, str) else str(value).strip()
    if not text:
        return default
    try:
        return int(text)
    except ValueError:
        return default


#: Boolean spellings the .NET-based tools write into CSV cells, lowercased.
_BOOL_TEXT = MappingProxyType({"true": 1, "false": 0, "1": 1, "0": 0, "yes": 1, "no": 0})


def safe_bool_int(value: object, default: int | None = None) -> int | None:
    """Convert a CSV cell holding a boolean to 0/1, or ``default`` when it holds neither.

    ``safe_int`` is not enough for these: AmcacheParser writes ``True`` / ``False``
    rather than digits, and ``int("True")`` raises, so a numeric conversion nulls
    every row (docs/design/10-normalized-schema.md 10.3).
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return int(value)
    return _BOOL_TEXT.get(str(value).strip().lower(), default)


def unwrap_ipv4_mapped(text: str | None) -> str | None:
    """Reduce an IPv4-mapped IPv6 address to its IPv4 part, keeping anything else as-is.

    The single spelling rule shared by every IP-valued column
    (docs/design/10-normalized-schema.md「IPアドレス値の正規化」).  Two spellings of one
    address would split into two groups under ``GROUP BY``, which the read side cannot
    undo, so they are folded here.  Loopback (``::1`` and ``127.0.0.1`` stay distinct)
    and unparseable values (hostnames) are left alone: being unable to classify a value
    is not a reason to lose it.  Callers pass text that already went through their own
    tool's "no value" handling.
    """
    if text is None:
        return None
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return text
    mapped = getattr(address, "ipv4_mapped", None)
    return str(mapped) if mapped is not None else text


def collect_present(source: dict[str, Any], keys: tuple[str, ...], *, strip: bool = False) -> dict[str, Any]:
    """Return the subset of ``keys`` whose value is present and truthy.

    Used to build the optional ``details`` payloads: every runner maps a flat list
    of tool columns into ``details`` and drops the empty ones.  ``strip`` stores the
    whitespace-trimmed value, which the CSV-backed runners rely on.
    """
    collected: dict[str, Any] = {}
    for key in keys:
        value = source.get(key)
        if strip and isinstance(value, str):
            value = value.strip()
        if value:
            collected[key] = value
    return collected


def name_bits(value: int, names: dict[int, str], width: int) -> str | None:
    """Join the names of the bits set in ``value``, smallest first, with the unnamed bits as one trailing hex.

    ``width`` is the value's size in hex digits. A value without any bit set has no name.
    """
    parts = [name for bit, name in sorted(names.items()) if value & bit]
    unnamed = value & ~sum(names)
    if unnamed:
        parts.append(f"0x{unnamed:0{width}X}")
    return "|".join(parts) or None


def source_warning(code: str, *, capability: str, source: str, reason: str, count: int, first: str | None = None) -> str:  # noqa: PLR0913 -- the fields are the warning's own columns
    """Format one aggregated warning of an in-process runner (docs/design/14-quality-and-ops.md 14.2).

    The shape follows ``W_LECMD_ERROR``: ``capability=<capability> source=<Runner> reason=<reason> count=<count>``,
    then ``first=<artifact-relative path>`` when the reason names a file. Only the path is quoted from the evidence;
    a warning never carries the file's content.
    """
    suffix = "" if first is None else f" first={first}"
    return f"{code}: capability={capability} source={source} reason={reason} count={count}{suffix}"
