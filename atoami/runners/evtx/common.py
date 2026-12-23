# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Shared helpers for EVTX-based runners."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from atoami.runners.base import BaseRunner
from atoami.runners.common import _utc_timestamp_and_unix_ms

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

    from atoami.runners.base import RunContext

#: The vocabulary ``level`` stores, before ``unknown``
#: (docs/design/10-normalized-schema.md「channelとlevelの正規化」).
TIMELINE_LEVELS = {"critical", "high", "medium", "low", "info"}

# Hayabusa's rule severities mapped onto TIMELINE_LEVELS. Both of the tool's spellings
# are listed: `-b` makes it write Sigma's own words (`informational`) and without the
# flag it abbreviates them (`med`, `crit`), and neither set matches the stored
# vocabulary outright. Covering both keeps `-b` load-bearing for `channel` alone, so
# dropping it from the command line cannot quietly collapse the severities into
# `unknown` again -- which is what `med` and `crit` did before (ADR-0017).
HAYABUSA_LEVELS = {
    "crit": "critical",
    "critical": "critical",
    "high": "high",
    "med": "medium",
    "medium": "medium",
    "low": "low",
    "info": "info",
    "informational": "info",
}

ETW_STANDARD_LEVEL_NAMES = {
    0: "LogAlways",
    1: "Critical",
    2: "Error",
    3: "Warning",
    4: "Information",
    5: "Verbose",
}


def format_raw_event_level(level_value: int) -> str:
    """Format ETW raw level value per design spec.

    Levels 0-5: "<value> (<standard_name>)"
    Levels 6+: numeric only
    Always returns a string.
    """
    if level_value in ETW_STANDARD_LEVEL_NAMES:
        return f"{level_value} ({ETW_STANDARD_LEVEL_NAMES[level_value]})"
    return str(level_value)


# evtx_dump does not resolve Windows message-table references, so EventData values
# can retain raw "%%NNNN" codes from the msobjs.dll message table. This is a partial,
# verified subset only: each entry's value matched across two independent sources
# below, cross-checking Microsoft's own event-4624 XML example against a manual
# msobjs.dll string-table extraction. Not exhaustive; unknown codes are left as-is.
# Sources:
# - https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-10/security/threat-protection/auditing/event-4624
#   (raw XML shows ImpersonationLevel=%%1833, VirtualAccount=%%1843, ElevatedToken=%%1842)
# - https://learn.microsoft.com/en-us/archive/msdn-technet-forums/340632d1-60f0-4cc5-ad6f-f8c841107d0d
#   (msobjs.dll message-table extract confirming %%1832-%%1849, and %%1842=Yes/%%1843=No)
# - https://gist.github.com/brianreitz/d5b9397a2e8b3d52ceb9359897e07c3f
#   (independent msobjs.dll extraction, used to cross-check the 1537-1808 range)
EVTX_PERCENT_CODE_TABLE: dict[int, str] = {
    1537: "DELETE",
    1538: "READ_CONTROL",
    1539: "WRITE_DAC",
    1540: "WRITE_OWNER",
    1541: "SYNCHRONIZE",
    1542: "ACCESS_SYS_SEC",
    1543: "MAX_ALLOWED",
    1801: "Granted by",
    1802: "Denied by",
    1804: "Granted by Ownership",
    1805: "Not granted",
    1806: "Granted by NULL DACL",
    1807: "Denied by Empty DACL",
    1808: "Granted by NULL Security Descriptor",
    1825: "True",
    1826: "False",
    1827: "Invalid",
    1832: "Identification",
    1833: "Impersonation",
    1840: "Delegation",
    1841: "Denied by Process Trust Label ACE",
    1842: "Yes",
    1843: "No",
    1844: "System",
    1845: "Not Available",
    1846: "Default",
    1847: "DisallowMmConfig",
    1848: "Off",
    1849: "Auto",
}

_PERCENT_CODE_PATTERN = re.compile(r"%%(\d+)")


def expand_percent_codes(text: str) -> str:
    """Expand known "%%NNNN" message table references into readable text.

    Unknown codes are left untouched; known codes keep the original code
    parenthesized (e.g. "Impersonation (%%1833)") for traceability.
    """

    def _replace(match: re.Match[str]) -> str:
        code = int(match.group(1))
        label = EVTX_PERCENT_CODE_TABLE.get(code)
        return f"{label} (%%{code})" if label is not None else match.group(0)

    return _PERCENT_CODE_PATTERN.sub(_replace, text)


def resolve_event_data_percent_codes(value: Any) -> Any:  # noqa: ANN401 -- recursively converts an arbitrarily nested EventData value
    """Recursively expand "%%NNNN" codes in EventData string values."""
    if isinstance(value, str):
        return expand_percent_codes(value)
    if isinstance(value, dict):
        return {key: resolve_event_data_percent_codes(item) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_event_data_percent_codes(item) for item in value]
    return value


def first_present_value(payload: dict[str, object], keys: tuple[str, ...]) -> object | None:
    for key in keys:
        if key in payload and payload[key] is not None:
            return payload[key]
    return None


def normalize_level(value: str) -> str:
    """Map a tool's rule severity onto the vocabulary ``level`` stores.

    Anything the table does not cover becomes ``unknown``, which chapter 10 reserves
    for a record no detection rule evaluated.
    """
    return HAYABUSA_LEVELS.get(value.strip().lower(), "unknown")


def utc_timestamp_and_unix_ms(value: str) -> tuple[str, int]:
    """Return (UTC ISO8601 Z text, unix_ms) for EVTX timestamps.

    EVTX contract requires timezone-aware input, so this wrapper always
    delegates with ``require_tz=True``.
    """
    return _utc_timestamp_and_unix_ms(value, require_tz=True)


def _event_id_from_evtx_value(value: object) -> int:
    if isinstance(value, dict):
        for key in ("#text", "value"):
            text = value.get(key)
            if text is not None:
                return int(str(text))
        msg = "E_PARSE_EVENT_ID_FAILED: unsupported EventID structure"
        raise ValueError(msg)
    return int(str(value))


def event_id_from_value(value: object, *, default: int = 0) -> int:
    if value is None:
        return default
    try:
        return _event_id_from_evtx_value(value)
    except (TypeError, ValueError):
        return default


def record_id_from_value(value: object) -> int | None:
    """Return the EVTX record number as int, or None when absent or unparsable.

    ``record_id`` is part of the event_timeline UNIQUE key, so an unusable value has
    to stay NULL rather than collapse onto a shared sentinel.
    """
    if value is None:
        return None
    try:
        return _event_id_from_evtx_value(value)
    except (TypeError, ValueError):
        return None


#: A process ID as the logs write it: decimal digits, or ``0x`` and hexadecimal digits (Security 4624 writes ``0x1f4``).
#: At most 19 significant decimal digits and 16 hexadecimal ones can fit SQLite's 64 bits, so a longer text is out of range without
#: being converted (Python refuses to convert a string of thousands of digits); leading zeros are skipped, not converted.
_DECIMAL_NUMBER = re.compile(r"0*([0-9]{1,19})", re.ASCII)
_HEX_NUMBER = re.compile(r"0[xX]0*([0-9a-fA-F]{1,16})", re.ASCII)
_INT64_MAX = (1 << 63) - 1


def process_id_from_value(value: object) -> int | None:
    """A process ID as an integer: a decimal number and a ``0x`` hexadecimal string give the same one (``0x1f4`` is 500).

    Anything else is None, as is a number past SQLite's 64 bits: the column holds an integer or nothing
    (docs/design/10-normalized-schema.md 10.2「process_id」).
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        number: int | None = value
    elif (hexadecimal := _HEX_NUMBER.fullmatch(str(value).strip())) is not None:
        number = int(hexadecimal.group(1), 16)
    elif (decimal := _DECIMAL_NUMBER.fullmatch(str(value).strip())) is not None:
        number = int(decimal.group(1))
    else:
        number = None
    return number if number is not None and 0 <= number <= _INT64_MAX else None


def _extract_flat_evtx_core_fields(event: dict[str, Any]) -> dict[str, Any]:
    raw_timestamp = first_present_value(event, ("Timestamp", "timestamp", "TimeCreated", "time_created"))
    if raw_timestamp is None:
        msg = "E_PARSE_DATETIME_TZ_UNKNOWN: timezone offset is required"
        raise ValueError(msg)

    channel = str(first_present_value(event, ("Channel", "channel", "Provider", "provider")) or "")
    event_id = event_id_from_value(first_present_value(event, ("EventID", "event_id", "eventid", "Id", "id")), default=0)
    computer = str(first_present_value(event, ("Computer", "computer", "Hostname", "hostname")) or "")

    # Deliberately no username fallback: process_id holds a process ID or nothing.
    # Usernames reach the canonical columns through extract_dimensions() as
    # subject_user / target_user, and mixing the two kinds of value here makes the
    # column useless as a summarize_records group_by axis. The mapping table in
    # docs/design/10-normalized-schema.md defines evtx_dump's process_id as ProcessId
    # alone -- HayabusaRunner documents the same rule for its own path.
    process_id = first_present_value(event, ("ProcessId", "process_id", "ProcessID", "processid"))

    return {
        "timestamp": str(raw_timestamp),
        "channel": channel,
        "event_id": event_id,
        "record_id": record_id_from_value(first_present_value(event, ("EventRecordID", "RecordID", "event_record_id", "record_id"))),
        "computer": computer,
        "process_id": process_id_from_value(process_id),
    }


def extract_evtx_core_fields(event: dict[str, Any]) -> dict[str, Any]:  # noqa: C901
    # Handle both direct Event payloads and already-unwrapped records.
    root = event.get("Event") if isinstance(event.get("Event"), dict) else event
    system = root.get("System") if isinstance(root, dict) else None
    if not isinstance(system, dict):
        return _extract_flat_evtx_core_fields(event)

    raw_timestamp = None
    time_created = system.get("TimeCreated")
    if isinstance(time_created, dict):
        attributes = time_created.get("#attributes")
        if isinstance(attributes, dict) and attributes.get("SystemTime") is not None:
            raw_timestamp = attributes.get("SystemTime")
        elif time_created.get("SystemTime") is not None:
            raw_timestamp = time_created.get("SystemTime")
    if raw_timestamp is None and system.get("TimeCreated_attributes") is not None:
        attrs = system.get("TimeCreated_attributes")
        if isinstance(attrs, dict):
            raw_timestamp = attrs.get("SystemTime")
    if raw_timestamp is None and event.get("Timestamp") is not None:
        raw_timestamp = event.get("Timestamp")
    if raw_timestamp is None:
        msg = "E_PARSE_DATETIME_TZ_UNKNOWN: timezone offset is required"
        raise ValueError(msg)

    channel = str(system.get("Channel") or event.get("Channel") or "")
    event_id = event_id_from_value(system.get("EventID") if system.get("EventID") is not None else event.get("EventID"), default=0)
    computer = str(system.get("Computer") or event.get("Computer") or "")

    event_data = root.get("EventData") if isinstance(root, dict) else None

    # No username fallback here either; see _extract_flat_evtx_core_fields.
    process_id = None
    if isinstance(event_data, dict):
        # The first key that is there, not the first that is truthy: a ProcessId of 0 is a process ID.
        process_id = first_present_value(event_data, ("ProcessId", "ProcessID"))
    if process_id is None:
        process_id = first_present_value(event, ("ProcessId", "process_id", "ProcessID", "processid"))

    return {
        "timestamp": str(raw_timestamp),
        "channel": channel,
        "event_id": event_id,
        "record_id": record_id_from_value(system.get("EventRecordID") if system.get("EventRecordID") is not None else event.get("RecordID")),
        "computer": computer,
        "process_id": process_id_from_value(process_id),
    }


def collect_evtx_files(evtx_dir: Path) -> list[Path]:
    candidates = [
        path
        for path in evtx_dir.rglob("*")
        if path.is_file() and path.suffix.lower() == ".evtx" and "vss" not in {part.lower() for part in path.relative_to(evtx_dir).parts}
    ]
    return sorted(candidates)


class EvtxRunner(BaseRunner):
    """Shared base for runners that turn EVTX events into event_timeline records.

    Subclasses provide :meth:`_timeline_record`; the capability routing is identical
    across evtx_dump and Hayabusa.
    """

    def _timeline_record(self, event: dict[str, Any], context: RunContext) -> dict[str, Any]:
        """Convert one raw tool event into a normalized event_timeline record."""
        raise NotImplementedError

    def build_event_timeline_records(self, events: Iterable[dict[str, Any]], context: RunContext) -> Iterator[dict[str, Any]]:
        """Convert every raw tool event into a normalized event_timeline record, one at a time.

        ``event_timeline`` is the only capability these runners serve: event counts are
        not persisted, MCP's ``summarize_records`` aggregates them at query time
        instead (design ch.10). ``events`` may be a generator, and so is the result: a large
        EVTX set has millions of events and neither side may be held whole
        (docs/design/08-runner-contract.md「ツール出力の逐次処理とメモリ」).
        """
        for event in events:
            yield self._timeline_record(event=event, context=context)
