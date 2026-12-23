# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Applying the transaction logs of a dirty ESE database to a copy of it (docs/design/08-runner-contract.md, ADR-0074)."""

from __future__ import annotations

import shutil
import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING

from atoami.core.operation_control import OperationCanceledError, raise_if_canceled
from atoami.runners.ese_replay import database, logfile
from atoami.runners.ese_replay.engine import Replay, ReplayAbortError
from atoami.runners.ese_replay.records import UnknownRecordTypeError

if TYPE_CHECKING:
    from pathlib import Path

LOG_SUFFIX = ".log"


@dataclass(frozen=True, slots=True)
class Outcome:
    """The result of trying to replay the logs on a database.

    ``path`` is the replayed copy, or None when the database is to be read as it is, in which case ``reason`` says why. A
    replay that did not use every log it found names the ones it left out in ``unused``.
    """

    path: Path | None
    reason: str | None = None
    unused: str | None = None
    #: The replay failed on reading or writing a file, not on what the files hold, so a later try may succeed.
    transient: bool = False


def _logs_of(original: Path, header: database.DatabaseHeader) -> dict[int, tuple[logfile.LogHeader, bytes]]:
    """The logs lying beside ``original`` that carry the database's log signature, by generation; chosen by their headers, not their names.

    A log that cannot be read raises ``OSError``: leaving it out would read as a missing generation.
    """
    found: dict[int, tuple[logfile.LogHeader, bytes]] = {}
    for path in sorted(original.parent.iterdir()):
        if path.suffix.lower() != LOG_SUFFIX or not path.is_file():
            continue
        raise_if_canceled("reading the ESE transaction logs")
        data = path.read_bytes()
        log_header = logfile.read_header(data)
        if log_header is not None and log_header.sign_log == header.sign_log:
            found.setdefault(log_header.generation, (log_header, data))
    return found


def _selected_logs(original: Path, header: database.DatabaseHeader) -> tuple[list[tuple[logfile.LogHeader, bytes]], str | None, str | None]:
    """The logs to replay, the reason none can be, and a note on the logs left out; chosen by their headers, not their names."""
    found = _logs_of(original, header)
    if not found:
        return [], "no transaction log of the database's signature lies beside it", None
    first = header.generation_min
    if first <= 0:
        return [], "the database header names no log generation to start from", None
    required_last = max(header.generation_max, first)
    # Only the first missing generation is reported, and the scan stops there: the range comes from the database header, but the
    # generations present are the logs found, so the scan is at most one step more than their number.
    missing = next((generation for generation in range(first, required_last + 1) if generation not in found), None)
    if missing is not None:
        return [], f"the required log generation {missing} is missing", None
    chosen = []
    last = first - 1
    stopped = None
    while last + 1 in found:
        raise_if_canceled("checking that each ESE transaction log generation is complete")
        last += 1
        log_header, data = found[last]
        chosen.append(found[last])
        if last + 1 in found and not logfile.is_complete(data, log_header):
            # The log ends before its file does, yet a later one follows: what lies between them is not in the logs.
            if last <= required_last:
                return [], f"the log generation {last} ends before its last segment, and later generations follow it", None
            stopped = f"the incomplete generation {last}"
            break
    unused = sorted(generation for generation in found if generation > last)
    note = f"generations {unused[0]} to {unused[-1]} follow {stopped or f'a missing generation {last + 1}'}" if unused else None
    return chosen, None, note


def _trusted_header(data: bytes) -> tuple[database.DatabaseHeader | None, str]:
    """The database header of the file's bytes, or why the replay cannot start from it.

    The signatures and the generations the replay trusts come from this header, and the copy's headers are made from it, so a
    header that fails its own checksum is not used.
    """
    header = database.read_header(data[:4096])
    if header is None:
        return None, "the file has no ESE database header"
    if header.page_size not in database.PAGE_SIZES:
        return None, f"the database header declares a page size of {header.page_size} bytes, which the engine does not use"
    if not database.has_valid_header_checksum(data, header.page_size):
        return None, "the database header's checksum does not match its contents"
    return header, ""


def replay(original: Path, directory: Path, name: str) -> Outcome:
    """Copy ``original`` into ``directory`` and apply the transaction logs lying beside it to the copy.

    The original is only read. On success the copy is returned with its header marked clean; on any failure the copy is
    removed and the outcome says why the database is to be read as it is.
    """
    try:
        header, header_reason = _trusted_header(original.read_bytes())
        if header is None:
            return Outcome(None, header_reason)
        logs, reason, unused = _selected_logs(original, header)
    except OSError as error:
        return Outcome(None, f"the database or its transaction logs cannot be read: {error.strerror or error}", transient=True)
    if reason is not None:
        return Outcome(None, reason)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    try:
        raise_if_canceled("copying the ESE database to apply its transaction logs")
        shutil.copyfile(original, target)
        pages = database.PageFile(target, header.page_size)
        try:
            Replay(pages, header).run((log_header, logfile.read_records(data, log_header)) for log_header, data in logs)
            pages.flush()
            pages.mark_clean_shutdown()
        finally:
            pages.close()
    except OperationCanceledError:
        # A copy with only some of the logs applied must not be taken for a finished replay.
        target.unlink(missing_ok=True)
        raise
    except (
        ReplayAbortError,
        UnknownRecordTypeError,
        database.PageFormatError,
        struct.error,
        IndexError,
        KeyError,
        ValueError,
        OverflowError,
    ) as error:
        target.unlink(missing_ok=True)
        return Outcome(None, str(error) or type(error).__name__)
    except OSError as error:
        target.unlink(missing_ok=True)
        return Outcome(None, error.strerror or str(error), transient=True)
    return Outcome(target, None, unused)
