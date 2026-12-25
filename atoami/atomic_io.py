# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Atomic JSON/file write helpers shared by core, runners and extract.

Kept outside ``core`` so importing it from a runner does not pull in
``core/__init__`` -> ``core.scheduler``, which imports the runners back.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path
    from typing import IO

# On Windows the rename fails with PermissionError (WinError 5 / 32) while another
# handle on the target is still open - typically an antivirus or indexer scanning the
# file we just wrote, or a reader of it. Such a hold can last longer than a few tens of
# milliseconds, so Windows waits about two seconds in all before it gives up; an error
# that waiting cannot clear (a read-only target) is reported that much later. POSIX
# rename does not fail this way, and a PermissionError there is kept to 0.2 seconds.
_WINDOWS_DELAYS = (0.02, 0.04, 0.08, 0.16, *(0.2,) * 8)
_POSIX_DELAYS = (0.02, 0.04, 0.06, 0.08)
#: On Windows a reader can also find no file for a moment while the file is being replaced. These are the waits for a file
#: that is expected to be there: one that is really missing is reported 0.3 seconds later.
_WINDOWS_MISSING_WAITS = (0.02, 0.04, 0.08, 0.16)
#: For a file whose absence is ordinary (no lock, say): one short look again. The gap measured was 13 ms.
BRIEF_MISSING_WAIT = (0.02,)

_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def _dumps(data: Any) -> str:  # noqa: ANN401 -- any JSON-serializable payload
    """Indented JSON text; a lone surrogate, which UTF-8 cannot hold, stays as a ``\\uXXXX`` escape."""
    text = json.dumps(data, ensure_ascii=False, indent=2)
    return text if text.isascii() or not _LONE_SURROGATE.search(text) else _LONE_SURROGATE.sub(lambda m: f"\\u{ord(m.group()):04x}", text)


def utc_now() -> datetime:
    """Return the current time as an aware UTC datetime.

    Every stored timestamp is UTC (docs/design/03-data-model.md), so the clock lives
    in one place rather than being re-derived per module.
    """
    return datetime.now(UTC)


def utc_now_z() -> str:
    """Return the current time as the trailing-Z text the JSON stores are written with."""
    return utc_now().isoformat().replace("+00:00", "Z")


def flush_to_disk(handle: IO[Any]) -> None:
    """Push everything written to ``handle`` out to durable storage.

    ``flush()`` alone only moves Python's userspace buffer into the OS, which is enough
    for another process to read the file but not for it to survive the machine going
    down. The atomic rename that follows then reports success over data the platform
    may still be holding in its cache, so a crash can leave the destination empty,
    truncated, absent, or older than the operation the application already reported
    complete. ``status.json`` has a recovery path for that; ``case.yaml`` and
    ``extract_manifest.json`` carry provenance that cannot be rebuilt without the
    operator (docs/design/07-job-scheduler.md「状態ファイルの責務分離」).
    """
    handle.flush()
    os.fsync(handle.fileno())


def sync_directory(path: Path) -> None:
    """Make the rename itself durable, on the platforms where that is expressible.

    Best effort by design: Windows does not allow a directory to be opened as a file,
    and some filesystems reject the sync. Neither is a reason to fail a write that has
    already reached its destination, so the directory entry is left to the platform's
    own ordering there.
    """
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _retry_delays() -> tuple[float, ...]:
    return _WINDOWS_DELAYS if sys.platform == "win32" else _POSIX_DELAYS


def read_text_with_retry(path: Path, *, missing_waits: tuple[float, ...] | None = None) -> str:
    """Read a UTF-8 file that is rewritten by replacing it: Windows can refuse, or not find, it while it is being replaced.

    Without ``missing_waits``, for ``case.yaml``: a refusal is retried on every platform, and on Windows a missing file for
    0.3 seconds. With it, for a reader that otherwise reads once: POSIX reads once, and Windows retries a refusal and waits
    ``missing_waits`` for a file it does not find (``()`` for a file that is often not there).
    """
    windows = sys.platform == "win32"
    if missing_waits is not None and not windows:
        return path.read_text(encoding="utf-8")
    refused = iter(_retry_delays())
    missing = iter((_WINDOWS_MISSING_WAITS if missing_waits is None else missing_waits) if windows else ())
    while True:
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if (delay := next(refused, None)) is None:
                raise
        except FileNotFoundError:
            if (delay := next(missing, None)) is None:
                raise
        time.sleep(delay)


def unlink_with_retry(path: Path, *, look_again: Callable[[], Literal["remove", "leave", "wait", "gone"]]) -> bool:
    """Remove a file that others read: Windows refuses while one of them holds it open. A file already gone is no error.

    While this waits, another process can remove the file and write a new one at the same path, so ``look_again`` is asked
    before every further attempt: ``"remove"`` tries again, ``"leave"`` keeps the file and returns ``False``, ``"wait"`` (it
    cannot be told just now) waits more, and ``"gone"`` returns ``True`` with nothing left to remove. ``look_again`` must not
    wait itself: the delays here are all the time a removal takes. Returns whether the file is gone.
    """
    refusal: PermissionError
    try:
        path.unlink(missing_ok=True)
    except PermissionError as exc:
        if sys.platform != "win32":
            raise
        refusal = exc
    else:
        return True
    for delay in _WINDOWS_DELAYS:
        time.sleep(delay)
        found = look_again()
        if found in {"leave", "gone"}:
            return found == "gone"
        if found == "wait":
            continue
        try:
            path.unlink(missing_ok=True)
        except PermissionError as exc:
            refusal = exc
        else:
            return True
    raise refusal


def replace_with_retry(tmp_path: Path, path: Path) -> None:
    for delay in _retry_delays():
        try:
            tmp_path.replace(path)
        except PermissionError:
            time.sleep(delay)
        else:
            return
    tmp_path.replace(path)


def atomic_write_json_array(path: Path, items: Iterable[Any]) -> None:
    """Replace ``path`` with a JSON array of ``items``, written one item at a time.

    The bytes are exactly what ``atomic_write_json(path, list(items))`` writes, but only the item being
    written is held, so an export of millions of records takes constant memory. The temporary file and
    the rename are the same, so a failure part-way leaves ``path`` as it was and no draft behind.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write("[")
            written = False
            for item in items:
                # ``json.dump(list, indent=2)`` indents every line of an item by one level and separates items with ",\n".
                text = _dumps(item).replace("\n", "\n  ")
                handle.write(f",\n  {text}" if written else f"\n  {text}")
                written = True
            handle.write("\n]\n" if written else "]\n")
            flush_to_disk(handle)
        replace_with_retry(tmp_path, path)
        sync_directory(path.parent)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, data: Any, *, make_parents: bool = True) -> None:  # noqa: ANN401 -- writes any JSON-serializable payload (status dict, record list, manifest)
    """Replace ``path`` with ``data`` as JSON; ``make_parents=False`` raises ``FileNotFoundError`` instead of creating a missing directory."""
    if make_parents:
        path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(_dumps(data))
            handle.write("\n")
            flush_to_disk(handle)
        replace_with_retry(tmp_path, path)
        sync_directory(path.parent)
    except BaseException:
        # Never leave a stray .tmp behind: callers list case directories.
        tmp_path.unlink(missing_ok=True)
        raise
