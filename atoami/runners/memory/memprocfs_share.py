# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Running MemProcFS's forensic mode once per artifact and sharing its CSVs between the tasks (docs/design/08-runner-contract.md, ADR-0208).

Forensic mode reads the whole image to write every CSV, so the tasks of one ``memory_dir`` -- one per CSV -- must not each run it. The first task
that finds the shared CSVs missing or made for other inputs makes them, under an OS file lock; the others wait for the lock and read what it made.
The files live in ``<artifact_id>/_memprocfs/`` (docs/design/09-result-store.md), the same shape as the shared ESE replay (ADR-0080):

- ``forensic.json`` -- the identity of the inputs, the ``memprocfs`` version the driver reported, the operation that made the CSVs and the names
  and sizes of the CSVs; written last, removed first. The tasks read only the CSVs it lists
- ``forensic.lock`` -- the lock's file
- ``csv/`` -- the CSVs, untouched; made in ``csv.new/`` and renamed when complete
- ``attempt.json`` -- the attempt being made (inputs, the operation, and the failure once it failed), so that the other tasks of the same
  operation fail with it instead of each running forensic mode again

A failed rebuild leaves no ``forensic.json``; the next operation runs again whatever ``attempt.json`` says.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from atoami.core.failure import DEFAULT_ERROR_CODE, runner_failure_class, runner_failure_message
from atoami.core.integrity import sha256_of_file
from atoami.runners import file_lock

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

#: Raised when the way forensic mode is run or its CSVs are copied changes (docs/design/08-runner-contract.md).
FORENSIC_VERSION: Final = 3

RECORD_FILE: Final = "forensic.json"
LOCK_FILE: Final = "forensic.lock"
ATTEMPT_FILE: Final = "attempt.json"
CSV_DIR: Final = "csv"
NEW_CSV_DIR: Final = "csv.new"

E_TOOL_EXEC_FAILED: Final = DEFAULT_ERROR_CODE


@dataclass(frozen=True, slots=True)
class SharedCsvs:
    """The shared CSVs: their directory and the names the record lists. A file in the directory the record does not list was not written by this run."""

    directory: Path
    names: frozenset[str]


def file_identity(path: Path) -> dict[str, Any]:
    """A file as the identity of an input sees it: its name (the directory may move with the case), size and modification time."""
    info = path.stat()
    return {"name": path.name, "size": info.st_size, "mtime_ns": info.st_mtime_ns}


def input_identity(
    *, image: Path, page_files: dict[str, Path], accept_elastic_license_2_0: bool, yara_libraries: list[Path], reader_libraries: list[Path]
) -> dict[str, Any]:
    """What decides what forensic mode writes, apart from the package version.

    The files it reads, the license choice, the YARA libraries it may load (whether there is one decides whether ``yara.csv`` and the ``YR_*``
    detections are written, and another build may write others), the libraries that expand compressed memory and read symbols
    (``reader_libraries``, left out when there are none so that such a record stays what it was) and this procedure's version.
    """
    identity: dict[str, Any] = {
        "image": file_identity(image),
        "page_files": {option: file_identity(path) for option, path in sorted(page_files.items())},
        "accept_elastic_license_2_0": accept_elastic_license_2_0,
        "yara_libraries": _libraries(yara_libraries),
        "forensic_version": FORENSIC_VERSION,
    }
    if reader_libraries:
        identity["reader_libraries"] = _libraries(reader_libraries)
    return identity


def _libraries(paths: list[Path]) -> list[dict[str, str]]:
    return [{"name": path.name, "sha256": sha256_of_file(path)} for path in sorted(paths)]


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def _write_json(path: Path, document: dict[str, Any]) -> None:
    """Replace ``path`` in one step, so a reader sees the old file or the whole new one."""
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(json.dumps(document, sort_keys=True), encoding="utf-8")
    temporary.replace(path)


def _current_record(share_dir: Path, identity: dict[str, Any], memprocfs_version: str | None, operation_id: str | None) -> dict[str, Any] | None:
    """The record when it was made for exactly ``identity`` and every CSV it lists is in ``csv/`` at the size it recorded; None otherwise.

    The version asked of the venv is compared with the one the driver reported. When it could not be asked, nothing says the package is the same,
    so the record is current only for the operation that made it: the package does not change while a run goes on.
    """
    record = _read_json(share_dir / RECORD_FILE)
    if record is None or record.get("input") != identity or not isinstance(record.get("csv"), dict):
        return None
    if memprocfs_version is not None:
        if record.get("memprocfs_version") != memprocfs_version:
            return None
    elif operation_id is None or record.get("operation_id") != operation_id:
        return None
    for name, size in record["csv"].items():
        try:
            if (share_dir / CSV_DIR / name).stat().st_size != size:
                return None
        except OSError:
            return None
    return record


def _fail_with_the_attempt_of_this_operation(share_dir: Path, identity: dict[str, Any], operation_id: str | None) -> None:
    """Fail without running when another task of this operation already tried these inputs and failed (or was stopped while trying).

    An attempt with no recorded failure belongs to a worker that was killed while it made the CSVs; it is a failure all the same.
    """
    attempt = _read_json(share_dir / ATTEMPT_FILE)
    if attempt is None or operation_id is None or attempt.get("operation_id") != operation_id or attempt.get("input") != identity:
        return
    code = attempt.get("error_code")
    detail = attempt.get("error")
    msg = (
        f"{code if isinstance(code, str) else E_TOOL_EXEC_FAILED}: MemProcFS forensic mode already failed in this run, so it was not run again"
        f"{f': {detail}' if isinstance(detail, str) else ''}"
    )
    raise RuntimeError(msg)


def _record_failure(share_dir: Path, attempt: dict[str, Any], exc: Exception) -> None:
    """Add the failure to the attempt, classified as the scheduler classifies the task that failed, so that the other tasks of the operation keep its class.

    A full disk is not retried by a re-run and a host out of memory is, whichever stage noticed it. When even this cannot be written (the disk is the
    reason), the failure being raised stays the one raised and the attempt has no class, which the others read as ``E_TOOL_EXEC_FAILED``.
    """
    message = runner_failure_message(exc)
    try:
        _write_json(share_dir / ATTEMPT_FILE, {**attempt, "error_code": runner_failure_class(exc, message)[0], "error": message})
    except OSError:
        return


def _shared(share_dir: Path, record: dict[str, Any]) -> SharedCsvs:
    return SharedCsvs(directory=share_dir / CSV_DIR, names=frozenset(record["csv"]))


def shared_csv_dir(
    share_dir: Path,
    *,
    identity: dict[str, Any],
    memprocfs_version: str | None,
    operation_id: str | None,
    make: Callable[[Path], str | None],
) -> SharedCsvs:
    """The shared CSVs for ``identity``, made by ``make(directory)`` first if there are none or they are another input's or another version's.

    ``make`` runs forensic mode, writes the CSVs into the directory it is given and returns the ``memprocfs`` version the driver reported; it raises
    when it fails. ``memprocfs_version`` is what the venv says now (None when it could not be asked). At most one task makes the CSVs at a time (the
    others wait on ``forensic.lock`` and then read them), and a task of the same ``operation_id`` that finds a failed attempt for these inputs fails
    with it instead of running again. The attempt does not depend on ``memprocfs_version``, which a task may fail to ask where another did not.
    """
    record = _current_record(share_dir, identity, memprocfs_version, operation_id)
    if record is not None:
        return _shared(share_dir, record)
    share_dir.mkdir(parents=True, exist_ok=True)
    with file_lock.exclusive(share_dir / LOCK_FILE):
        # Another task may have made them while this one waited for the lock.
        record = _current_record(share_dir, identity, memprocfs_version, operation_id)
        if record is not None:
            return _shared(share_dir, record)
        _fail_with_the_attempt_of_this_operation(share_dir, identity, operation_id)
        # The record goes first, so the CSVs about to be replaced are never described by a record that still looks valid.
        (share_dir / RECORD_FILE).unlink(missing_ok=True)
        attempt = {"input": identity, "operation_id": operation_id}
        _write_json(share_dir / ATTEMPT_FILE, attempt)
        new_dir = share_dir / NEW_CSV_DIR
        shutil.rmtree(new_dir, ignore_errors=True)
        try:
            reported = make(new_dir)
            shutil.rmtree(share_dir / CSV_DIR, ignore_errors=True)
            new_dir.rename(share_dir / CSV_DIR)
            sizes = {path.name: path.stat().st_size for path in sorted((share_dir / CSV_DIR).iterdir()) if path.is_file()}
            record = {"input": identity, "memprocfs_version": reported, "operation_id": operation_id, "csv": sizes}
            _write_json(share_dir / RECORD_FILE, record)
        except Exception as exc:
            shutil.rmtree(new_dir, ignore_errors=True)
            _record_failure(share_dir, attempt, exc)
            raise
        (share_dir / ATTEMPT_FILE).unlink(missing_ok=True)
    return _shared(share_dir, record)
