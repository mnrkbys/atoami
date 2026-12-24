# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""pstrings runner: the strings of a memory image, its page files and its hibernation file (ADR-0085, ADR-0087, ADR-0227).

Each scanned file is handed to pstrings once and its output, a TSV, is kept as raw output; ``binary_strings`` holds one row per
scanned file and ``search_strings`` reads the TSV. A TSV is checked in ``_tmp/`` and then published under a name no earlier run
used, just before the rows that point at it are committed, so a reader never meets a TSV that was not checked and a failed rerun
leaves the last committed rows with the TSVs they point at (docs/design/08-runner-contract.md「rawの公開」).
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import shutil
import sqlite3
import time
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from atoami.config import PstringsOptions
from atoami.core.meta import NORMALIZED_DB_FILENAME
from atoami.core.operation_control import raise_if_canceled
from atoami.runners.base import BaseRunner
from atoami.runners.memory.inputs import scanned_files
from atoami.runners.memory.memprocfs import resolve_memprocfs_inputs
from atoami.runners.strings.expand import (
    HIBERFIL_NAME,
    HIBERNATION,
    HIBERNATION_SIGNATURES,
    ExpandError,
    container_of,
    merged_ranges,
    open_expansion,
)
from atoami.runners.strings.owners import PAGE_BYTES, OwnersError, check_owners
from atoami.runners.strings.tsv import TsvError, TsvStats, check_tsv
from atoami.runners.tool_exec import (
    ToolLaunchError,
    require_tool,
    run_tool,
    run_tool_to_file,
    run_tool_with_input,
    tool_output_chunks,
)
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from atoami.runners.base import RunContext

_TOOL_NAME = "pstrings"

W_HIBERFIL_NOT_SCANNED = "W_MEMORY_HIBERFIL_NOT_SCANNED"
E_MEMPROCFS_REQUIRED = "E_CONFIG_TOOL_MEMPROCFS_REQUIRED"
W_STORE_NOT_SCANNED = "W_MEMORY_COMPRESSED_STORE_NOT_SCANNED"
W_STORE_PARTIAL = "W_MEMORY_COMPRESSED_STORE_PARTIAL"

#: The ``offset_space`` of the row of the compression store's strings (docs/design/10-normalized-schema.md 10.10, ADR-0232).
COMPRESSED_STORE = "compressed_store"
#: The most processes a warning names.
_NAMED_PROCESSES = 10

#: The driver that reads a hibernation file with LeechCore, in the ``memprocfs`` venv.
_DRIVER_PATH = Path(__file__).parent.parent / "memory" / "memprocfs_driver" / "driver.py"
#: What a ``hibr://`` device string cuts a path at.
_DEVICE_SEPARATORS = ",;="
#: ``MAX_PATH``: the field LeechCore takes the device string in, with its terminator.
_DEVICE_FIELD_BYTES = 260

#: The encodings and, by omission, the minimum length are fixed: the rest costs several times the volume and is
#: mostly noise (docs/design/10-normalized-schema.md 10.10, ADR-0085).
_ENCODINGS = "ascii,utf16le-ascii"

#: The directory of the Capability that holds pstrings' output and temporary files while it runs.
TEMP_DIR_NAME = "_tmp"

#: Where the published TSVs are, relative to the Capability directory.
RAW_DIR = PurePosixPath("raw", _TOOL_NAME)


#: What a published name may not carry on from the file's own name: a character no file name may hold on Windows, and the
#: control characters. A Linux image can be called ``Memory-03:00.raw``; the published name replaces what the cleanup's rules for
#: a recorded path would refuse (a colon is a drive or a stream on Windows), so that a cleanup can always delete it.
_UNSAFE_IN_NAME = re.compile(r'[\x00-\x1f\\/:*?"<>|]')


@dataclass(frozen=True, slots=True)
class _Scan:
    """One scanned file and its checked TSV, still in ``_tmp/``."""

    file: str
    temporary: Path
    #: The name it is published under, in ``RAW_DIR``.
    name: str
    stats: TsvStats
    #: The format the file was expanded from, whose offsets are then physical addresses; ``None``: read as it is.
    container: str | None = None
    #: The compression store's owners table, still in ``_tmp/``, the name it is published under and its size; the other
    #: rows have none.
    owners: Path | None = None
    owners_name: str | None = None
    owners_size: int | None = None

    @property
    def offset_space(self) -> str:
        if self.owners is not None:
            return COMPRESSED_STORE
        return "file" if self.container is None else "physical"


class PstringsRunner(BaseRunner):
    """Runner producing ``binary_strings``, a row per scanned file, from pstrings' output."""

    tool_version_args = ("--version",)
    supported_artifact_types = (ArtifactType.MEMORY_DIR,)

    #: Version 4 (ADR-0227): compressed images and ``hiberfil.sys`` are expanded, and the rows say what their offsets are.
    #: Version 5 (ADR-0232): the strings of the main image's compressed-memory pages, as a row of their own.
    runner_version = 5

    def __init__(self) -> None:
        super().__init__()
        #: The TSVs this run has published, so a run that fails before its commit can remove them.
        self._published: list[Path] = []
        #: What the committed rows pointed at before this run, as ``raw/pstrings/<name>`` (``None``: the store could not be read).
        self._previous: set[str] | None = None
        self._raw_dir = Path()

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        require_tool(tool_path, _TOOL_NAME)
        options = (context.runner_config.pstrings if context.runner_config is not None else None) or PstringsOptions()
        scanned = scanned_files(artifact_path, swap_files=context.swap_files)

        capability_dir = context.output_dir / context.capability
        self._raw_dir = self.raw_dir(context, _TOOL_NAME)
        store = capability_dir / NORMALIZED_DB_FILENAME
        _discard_legacy_store(store)
        self._previous = _referenced_tsvs(store)
        self._remove_unreferenced()

        temp_dir = capability_dir / TEMP_DIR_NAME
        # Emptied first and removed whatever happens, so a failed or canceled scan leaves nothing on the analysis host.
        shutil.rmtree(temp_dir, ignore_errors=True)
        temp_dir.mkdir(parents=True)
        try:
            # The start time and the process say when and by whom; the random part keeps two runs of one process in one second apart.
            mark = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
            image = scanned[0]
            scans = []
            for number, path in enumerate(scanned, start=1):
                container = container_of(path, image=image, swap_files=context.swap_files)
                relative = path.relative_to(artifact_path).as_posix()
                try:
                    scans.append(
                        self._scan(
                            path,
                            number=number,
                            relative=relative,
                            mark=mark,
                            temp_dir=temp_dir,
                            tool_path=tool_path,
                            options=options,
                            container=container,
                            memprocfs_path=context.memprocfs_path,
                        )
                    )
                except (ExpandError, _MemProcFSMissingError) as exc:
                    if path != image:
                        # A companion that was not scanned before this must not cost the others their strings.
                        context.warnings.append(f"{W_HIBERFIL_NOT_SCANNED}: {relative} ({container}) was not scanned: {exc}")
                        continue
                    if isinstance(exc, _MemProcFSMissingError):
                        msg = f"{E_MEMPROCFS_REQUIRED}: {relative} is a hibernation file, which is read with config.tools.memprocfs"
                        raise ValueError(msg) from exc  # noqa: TRY004 -- the coded failure of a runner
                    msg = f"E_PARSE_FAILED: {relative} ({container}) cannot be expanded: {exc}"
                    raise ValueError(msg) from exc
            store_scan = self._store_scan(
                context,
                artifact_path=artifact_path,
                image=image,
                number=len(scanned) + 1,
                mark=mark,
                temp_dir=temp_dir,
                tool_path=tool_path,
                options=options,
            )
            if store_scan is not None:
                scans.append(store_scan)
            normalized_path = self._merge_and_export(context=context, incoming=self._rows(context, scans))
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
        return normalized_path

    def _scan(  # noqa: PLR0913 -- one scan is fully described by these
        self,
        path: Path,
        *,
        number: int,
        relative: str,
        mark: str,
        temp_dir: Path,
        tool_path: Path,
        options: PstringsOptions,
        container: str | None,
        memprocfs_path: Path | None,
    ) -> _Scan:
        """Run pstrings over one file, or over what it expands to, into ``_tmp/`` and check what it wrote."""
        temporary = temp_dir / f"{number:02d}-{path.name}.tsv"
        arguments = _pstrings_arguments(options, temp_dir, temporary)
        if container is None:
            run_tool([str(tool_path), *arguments, str(path)], tool_name=_TOOL_NAME, timeout_seconds=options.timeout_seconds)
        else:
            # One deadline for the file: working out its map, asking LeechCore and running pstrings share it.
            budget = _Budget(options.timeout_seconds, path.name)
            with _expanded(path, container, memprocfs_path=memprocfs_path, temp_dir=temp_dir, budget=budget) as (ranges, chunks):
                table = temp_dir / f"{number:02d}-segments.tsv"
                # One segment per range of physical memory, so a string's offset is its address and none runs across a gap.
                table.write_text("".join(f"{start}\t{length}\t0\n" for start, length in ranges), encoding="ascii", newline="")
                run_tool_with_input(
                    [str(tool_path), "-", "--segments", str(table), *arguments],
                    chunks,
                    tool_name=_TOOL_NAME,
                    timeout_seconds=budget.remaining(),
                )
        try:
            stats = check_tsv(temporary)
        except TsvError as exc:
            msg = f"E_PARSE_FAILED: {temporary.name} {exc}"
            raise ValueError(msg) from exc
        name = f"{number:02d}-{_UNSAFE_IN_NAME.sub('_', path.name)}.{mark}.tsv"
        return _Scan(file=relative, temporary=temporary, name=name, stats=stats, container=container)

    def _store_scan(  # noqa: PLR0913 -- one scan is fully described by these
        self,
        context: RunContext,
        *,
        artifact_path: Path,
        image: Path,
        number: int,
        mark: str,
        temp_dir: Path,
        tool_path: Path,
        options: PstringsOptions,
    ) -> _Scan | None:
        """The strings of the main image's compressed-memory pages and their owners, or ``None`` with the warning that says why.

        What cannot be done costs only this row (docs/design/08-runner-contract.md「圧縮メモリのストア」); a cancellation, a
        timeout, a full disk and a failure of pstrings end the task as they do for any file.
        """
        budget = _Budget(options.timeout_seconds, "the compressed-memory pages")
        pages, owners = temp_dir / "store-pages.bin", temp_dir / "store-owners.tsv"
        scan = None
        try:
            report = _store_report(context, artifact_path, pages=pages, owners=owners, temp_dir=temp_dir, budget=budget)
            if report.pages:
                temporary = temp_dir / f"{number:02d}-{image.name}.tsv"
                _scan_store_pages(report, pages, temporary, tool_path=tool_path, options=options, temp_dir=temp_dir, budget=budget)
                stats, owners_size = _check_store(report, pages, temporary, owners)
                stem = f"{number:02d}-{_UNSAFE_IN_NAME.sub('_', image.name)}.{mark}"
                scan = _Scan(
                    file=image.relative_to(artifact_path).as_posix(),
                    temporary=temporary,
                    name=f"{stem}.tsv",
                    stats=stats,
                    owners=owners,
                    owners_name=f"{stem}.owners.tsv",
                    owners_size=owners_size,
                )
        except _StoreSkippedError as exc:
            context.warnings.append(f"{W_STORE_NOT_SCANNED}: the compressed-memory pages were not scanned: {exc}")
            return None
        if report.unread or report.unlisted:
            context.warnings.append(f"{W_STORE_PARTIAL}: {report.shortfall()}")
        return scan

    def _rows(self, context: RunContext, scans: Iterable[_Scan]) -> Iterator[dict[str, Any]]:
        """The rows, and then, as the last step before the merge commits them, the publication of the TSVs they point at."""
        scans = list(scans)
        for scan in scans:
            yield {
                "_host_id": context.host_id,
                "_artifact_id": context.artifact_id,
                "_source": self.source_name,
                "action": None,
                "file": scan.file,
                "raw_file": str(RAW_DIR / scan.name),
                "raw_size": scan.stats.size,
                "string_count": scan.stats.string_count,
                "offset_space": scan.offset_space,
                "container": scan.container,
                "owners_file": None if scan.owners_name is None else str(RAW_DIR / scan.owners_name),
                "owners_size": scan.owners_size,
            }
        for scan in scans:
            files = [(scan.temporary, scan.name)]
            if scan.owners is not None and scan.owners_name is not None:
                files.append((scan.owners, scan.owners_name))
            for source, name in files:
                target = self._raw_dir / name
                if target.exists():
                    # A name is never used twice, so that no file a committed row points at can be replaced.
                    msg = f"E_NORMALIZED_WRITE_FAILED: {target.name} already exists"
                    raise FileExistsError(msg)
                # The same file system as ``_tmp/``, so this is a rename and never a copy.
                source.replace(target)
                self._published.append(target)

    # ------------------------------------------------------------------
    # The commit boundary of the TSVs
    # ------------------------------------------------------------------

    def _merge_records(self, *, normalized_db_path: Path, incoming: Iterable[dict[str, Any]], context: RunContext) -> None:
        """Commit the rows; a failure before the commit takes the published TSVs back, a success lets the earlier ones go.

        A failure after this returns (the compatibility JSON, the ``_meta.json`` sync) leaves the new TSVs where they are: the committed
        rows point at them and a reader reads them (docs/design/08-runner-contract.md「rawの公開」).
        """
        try:
            super()._merge_records(normalized_db_path=normalized_db_path, incoming=incoming, context=context)
        except BaseException:
            self._unpublish()
            raise
        # The rows are committed: what they point at is this run's raw output from here on, whatever fails after this, so the
        # scheduler records it in ``_meta.json`` even for a failed task and a later cleanup deletes it (docs/design/08「rawの公開」).
        context.raw_output_paths = [(RAW_DIR / path.name).as_posix() for path in self._published]
        self._remove_previous()

    def _unpublish(self) -> None:
        for path in self._published:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
        self._published.clear()

    def _remove_previous(self) -> None:
        """Delete the TSVs the rows of the earlier run pointed at, now that no committed row does."""
        current = {str(RAW_DIR / path.name) for path in self._published}
        for name in (self._previous or set()) - current:
            relative = PurePosixPath(name)
            # Only a TSV directly under ``raw/pstrings``: what a row says is read as a name here, never as a path to follow.
            if relative.parent == RAW_DIR:
                with contextlib.suppress(OSError):
                    (self._raw_dir / relative.name).unlink(missing_ok=True)

    def _remove_unreferenced(self) -> None:
        """Delete the TSVs no committed row points at: what a run killed after its commit left (8章「rawの公開」)."""
        if self._previous is None:
            return
        for entry in self._raw_dir.iterdir():
            if entry.is_file() and str(RAW_DIR / entry.name) not in self._previous:
                with contextlib.suppress(OSError):
                    entry.unlink()


def _pstrings_arguments(options: PstringsOptions, temp_dir: Path, output: Path) -> list[str]:
    """The arguments every scan shares (docs/design/08-runner-contract.md「起動」)."""
    return ["-e", _ENCODINGS, "--line-ending", "lf", "-j", str(options.jobs), "--temp-dir", str(temp_dir), "-o", str(output)]


@dataclass(frozen=True, slots=True)
class _StoreReport:
    """What the driver's ``store-pages`` found."""

    pages: int
    candidates: int
    unread: int
    listed: int
    #: ``(pid, name)`` of each process whose pages could not be listed.
    unlisted: tuple[tuple[int, str], ...]

    def shortfall(self) -> str:
        parts = []
        if self.unread:
            parts.append(f"{self.unread} of {self.candidates} compressed pages could not be read")
        if self.unlisted:
            named = ", ".join(f"{name} (pid {pid})" for pid, name in self.unlisted[:_NAMED_PROCESSES])
            more = len(self.unlisted) - _NAMED_PROCESSES
            parts.append(f"the pages of {named}{f' and {more} more processes' if more > 0 else ''} could not be listed")
        return "; ".join(parts) + "; a string that is not found may still have been in memory"


def _read_store(  # noqa: PLR0913 -- the inputs and outputs of one child process
    memprocfs_path: Path, vmm_arguments: list[str], pages: Path, owners: Path, *, temp_dir: Path, budget: _Budget
) -> _StoreReport:
    """Run the driver's ``store-pages``; a ``RuntimeError`` or ``ValueError`` is a driver that failed or said something else."""
    command = [str(memprocfs_path), "-I", str(_DRIVER_PATH), "store-pages", "--pages", str(pages), "--owners", str(owners), "--", *vmm_arguments]
    output = temp_dir / "store-report.json"
    run_tool_to_file(command, tool_name="memprocfs", stdout_path=output, timeout_seconds=budget.remaining())
    # Native libraries may print to the same stream; the report is the last line.
    lines = output.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    try:
        report = json.loads(lines[-1])
        return _StoreReport(
            pages=int(report["pages"]),
            candidates=int(report["candidates"]),
            unread=int(report["unread"]),
            listed=int(report["listed"]),
            unlisted=tuple((int(item["pid"]), str(item["name"])) for item in report["unlisted"]),
        )
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        msg = f"the driver's report could not be read: {exc}"
        raise ValueError(msg) from exc


class _StoreSkippedError(Exception):
    """Why the compression store has no row in this run."""


def _store_report(  # noqa: PLR0913 -- the inputs and outputs of one child process
    context: RunContext, artifact_path: Path, *, pages: Path, owners: Path, temp_dir: Path, budget: _Budget
) -> _StoreReport:
    """The pages and owners MemProcFS gives for the main image; what cannot be done raises :class:`_StoreSkippedError`."""
    if context.memprocfs_path is None:
        msg = "config.tools.memprocfs is not set"
        raise _StoreSkippedError(msg)
    try:
        require_tool(context.memprocfs_path, "memprocfs")
        # The swap-file warnings are the MemProcFS capabilities' own; here they would say nothing new.
        inputs = resolve_memprocfs_inputs(artifact_path, swap_files=context.swap_files, warnings=[])
        report = _read_store(context.memprocfs_path, inputs.scan_arguments(), pages, owners, temp_dir=temp_dir, budget=budget)
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise
        msg = f"MemProcFS could not be run: {exc}"
        raise _StoreSkippedError(msg) from exc
    except (RuntimeError, ValueError) as exc:
        _raise_unless_driver_failure(exc)
        msg = f"MemProcFS could not read them: {exc}"
        raise _StoreSkippedError(msg) from exc
    if report.listed == 0:
        msg = "MemProcFS listed the pages of no process"
        raise _StoreSkippedError(msg)
    if report.candidates and not report.pages:
        msg = f"none of the {report.candidates} compressed pages could be read"
        raise _StoreSkippedError(msg)
    return report


def _scan_store_pages(  # noqa: PLR0913 -- one run of pstrings is fully described by these
    report: _StoreReport, pages: Path, output: Path, *, tool_path: Path, options: PstringsOptions, temp_dir: Path, budget: _Budget
) -> None:
    table = temp_dir / "store-segments.tsv"
    # One segment per page, so a string's offset says its page and none runs from one page into an unrelated one.
    table.write_text("".join(f"{page * PAGE_BYTES}\t{PAGE_BYTES}\t0\n" for page in range(report.pages)), encoding="ascii", newline="")
    run_tool_with_input(
        [str(tool_path), "-", "--segments", str(table), *_pstrings_arguments(options, temp_dir, output)],
        _chunks_of(pages),
        tool_name=_TOOL_NAME,
        timeout_seconds=budget.remaining(),
    )


def _check_store(report: _StoreReport, pages: Path, tsv: Path, owners: Path) -> tuple[TsvStats, int]:
    """What the TSV holds and the owners table's size, once both agree with the pages: they come from two programs."""
    try:
        written = pages.stat().st_size
        stats = check_tsv(tsv)
        owners_size = check_owners(owners, report.pages)
    except (TsvError, OwnersError, FileNotFoundError) as exc:
        msg = f"what was extracted does not agree with the pages read: {exc}"
        raise _StoreSkippedError(msg) from exc
    if written != report.pages * PAGE_BYTES or stats.highest >= report.pages * PAGE_BYTES:
        msg = "what was extracted does not agree with the pages read: the pages written or a string's offset do not fit their number"
        raise _StoreSkippedError(msg)
    return stats, owners_size


def _chunks_of(path: Path) -> Iterator[bytes]:
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            yield chunk


class _MemProcFSMissingError(Exception):
    """A hibernation file with no ``tools.memprocfs`` to read it with."""


class _Budget:
    """What is left of the ``timeout_seconds`` of one expanded file."""

    def __init__(self, seconds: float, name: str) -> None:
        self._seconds = seconds
        self._name = name
        self._deadline = time.monotonic() + seconds

    def remaining(self) -> float:
        """The seconds left; ``E_TOOL_TIMEOUT`` when none are, and the cancellation when one was asked for."""
        raise_if_canceled(f"expanding {self._name}")
        left = self._deadline - time.monotonic()
        if left <= 0:
            msg = f"E_TOOL_TIMEOUT: expanding and scanning {self._name} exceeded {self._seconds} seconds"
            raise RuntimeError(msg)
        return left

    def check(self) -> None:
        self.remaining()


def _require_hibernation_signature(path: Path) -> None:
    """Refuse a file that does not start as a hibernation file, so that LeechCore is not asked about it.

    What LeechCore does not take as a hibernation file has no physical addresses to give. A file that cannot be read is the
    same failure of this one file; a full disk is not.
    """
    try:
        with path.open("rb") as handle:
            signature = handle.read(4)
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise
        msg = f"it cannot be read: {exc}"
        raise ExpandError(msg) from exc
    if signature not in HIBERNATION_SIGNATURES:
        msg = f"it does not start with a hibernation signature (a wiped {HIBERFIL_NAME}, for one)"
        raise ExpandError(msg)


@contextlib.contextmanager
def _expanded(
    path: Path, container: str, *, memprocfs_path: Path | None, temp_dir: Path, budget: _Budget
) -> Iterator[tuple[list[tuple[int, int]], Iterator[bytes]]]:
    """The physical ranges of a compressed image and their bytes; what cannot be expanded raises :class:`ExpandError`.

    A failure while the bytes are read comes out of the block that consumes them, as the same error.
    """
    if container != HIBERNATION:
        with open_expansion(path, container, check=budget.check) as expansion:
            yield expansion.ranges, expansion.chunks()
        return
    _require_hibernation_signature(path)
    if any(character in str(path) for character in _DEVICE_SEPARATORS):
        msg = f"its path holds one of {_DEVICE_SEPARATORS!r}, which LeechCore's device string cannot carry"
        raise ExpandError(msg)
    if (length := len(os.fsencode(f"hibr://file={path.absolute()}"))) >= _DEVICE_FIELD_BYTES:
        msg = f"its device string is {length} bytes, and LeechCore takes fewer than {_DEVICE_FIELD_BYTES}"
        raise ExpandError(msg)
    if memprocfs_path is None:
        msg = "config.tools.memprocfs is not set"
        raise _MemProcFSMissingError(msg)
    try:
        require_tool(memprocfs_path, "memprocfs")
    except (OSError, RuntimeError, ValueError) as exc:
        msg = f"config.tools.memprocfs cannot be run: {exc}"
        raise ExpandError(msg) from exc
    command = [str(memprocfs_path), "-I", str(_DRIVER_PATH), "hibernation", "--file", str(path.absolute())]
    report = temp_dir / "hibernation-size.txt"
    try:
        run_tool_to_file(command, tool_name="leechcore", stdout_path=report, timeout_seconds=budget.remaining())
        size = int(report.read_text(encoding="ascii").strip())
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise
        msg = f"LeechCore could not be started: {exc}"
        raise ExpandError(msg) from exc
    except (RuntimeError, ValueError) as exc:
        _raise_unless_driver_failure(exc)
        msg = f"LeechCore could not open it: {exc}"
        raise ExpandError(msg) from exc
    ranges = merged_ranges([(0, size)])
    try:
        with tool_output_chunks([*command, "--read"], tool_name="leechcore") as output:
            yield ranges, _exactly_the_memory(output, size)
    except ToolLaunchError as exc:
        msg = f"LeechCore could not be started: {exc}"
        raise ExpandError(msg) from exc


def _raise_unless_driver_failure(exc: Exception) -> None:
    """A cancellation, a timeout and a full disk end the task whatever file they met."""
    if str(exc).startswith(("E_CANCELED", "E_TOOL_TIMEOUT", "E_DISK_FULL")):
        raise exc


def _exactly_the_memory(output: Iterator[bytes], size: int) -> Iterator[bytes]:
    """The driver's output, which must be ``size`` bytes and end well."""
    received = 0
    try:
        for chunk in output:
            received += len(chunk)
            yield chunk
    except RuntimeError as exc:
        msg = f"LeechCore could not read it: {exc}"
        raise ExpandError(msg) from exc
    if received != size:
        msg = f"LeechCore gave {received} of {size} bytes"
        raise ExpandError(msg)


def _discard_legacy_store(store: Path) -> None:
    """Delete a store written by an earlier layout of ``binary_strings`` (a row per string, with its FTS5 index).

    Its rows are not files, and the index and its allocation would stay in the file for good: converting the table leaves
    ``records_fts`` and its shadow tables behind. This runner is the only writer of the Capability, so every row is its own and
    the run rebuilds them; the TSVs the old rows did not name are then removed as unreferenced (docs/design/08「rawの公開」).
    """
    if not store.is_file():
        return
    try:
        with closing(sqlite3.connect(f"file:{store.as_posix()}?mode=ro", uri=True)) as conn:
            tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(records)")}
    except sqlite3.Error:
        return
    if "records_fts" in tables or ("records" in tables and "raw_file" not in columns):
        try:
            store.unlink()
        except OSError as exc:
            # The journals stay: a main file that is still there may depend on the frames of its WAL.
            msg = f"E_NORMALIZED_WRITE_FAILED: the store of the earlier layout could not be removed: {exc}"
            raise RuntimeError(msg) from exc
        for suffix in ("-wal", "-shm"):
            with contextlib.suppress(OSError):
                store.with_name(store.name + suffix).unlink(missing_ok=True)


def _referenced_tsvs(store: Path) -> set[str] | None:
    """The ``raw_file`` of every committed row, or ``None`` when the store cannot be read (then nothing is deleted)."""
    if not store.is_file():
        return set()
    try:
        with closing(sqlite3.connect(f"file:{store.as_posix()}?mode=ro", uri=True)) as conn:
            columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(records)")}
            named = {str(row[0]) for row in conn.execute("SELECT raw_file FROM records") if row[0] is not None}
            if "owners_file" in columns:
                named |= {str(row[0]) for row in conn.execute("SELECT owners_file FROM records") if row[0] is not None}
            return named
    except sqlite3.Error:
        return None
