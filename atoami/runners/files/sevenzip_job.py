# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The bodies of the ``sevenzip.list`` and ``sevenzip.extract`` jobs (docs/mcp/06-evidence-access.md「7-Zip」, ADR-0224).

The worker (:mod:`atoami.runners.memory.adhoc_worker`) owns what every job shares. This module is what only this tool
does between the start and the finish: put the one verified file alone in a directory of the job, so that 7-Zip finds no other
volume beside it to read, run 7-Zip with the password on standard input, and store what it listed, or cut what it printed into the
items and write them below ``files/`` under names this module checks (7-Zip itself writes no file).
"""

from __future__ import annotations

import contextlib
import functools
import os
import shutil
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from atoami.core.adhoc_jobs import job_dir, result_jsonl_path
from atoami.runners.files import sevenzip, table
from atoami.runners.files.cyberchef_files import INVALID_NAME, MAX_FAILURE_TARGETS, Item, Placement, hash_file, place
from atoami.runners.files.file_job import JobProgress, _Deadline, _store_rows, _tool_executable, verified_input
from atoami.runners.memory.adhoc import AdhocJobFailure
from atoami.runners.tool_exec import PIPED_STDERR_BYTES, PipedToolRun, run_tool_piped

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path
    from typing import IO

    from atoami.mcp.evidence_target import EvidenceTarget

#: The directory of the job that holds the input alone, removed when the job is over.
INPUT_DIR = "sevenzip-input"
#: Where an extraction holds each item, under a number, until its name has been checked; removed when the job is over.
OUTPUT_DIR = "sevenzip-output"
_E_ADHOC_DUMP_TOO_LARGE = "E_ADHOC_DUMP_TOO_LARGE"
_E_ADHOC_PARAM_INVALID = "E_ADHOC_PARAM_INVALID"

_E_TOOL_EXEC_FAILED = "E_TOOL_EXEC_FAILED"
_E_TOOL_TIMEOUT = "E_TOOL_TIMEOUT"
_E_ADHOC_TIMEOUT = "E_ADHOC_TIMEOUT"
_E_ADHOC_INPUT_UNPARSEABLE = "E_ADHOC_INPUT_UNPARSEABLE"
_E_ADHOC_PASSWORD_REQUIRED = "E_ADHOC_PASSWORD_REQUIRED"  # noqa: S105 -- an error code
_MIB = 1024 * 1024
_MAX_TOOL_ERROR_CHARS = 2000
#: The fixed sentences of an extraction that read not every item: ``get_adhoc_result`` does not take a derivation, so the next step is here.
_NAMED_ITEMS = "dump_failures names items that could not be read; send the request again with args.paths naming the others"
_NO_NAMED_ITEM = "no item that could not be read can be named; narrow the selection with args.paths"
#: An extraction told the password is wrong, with the items it was told of: 7-Zip says the same of damaged encrypted data.
_WRONG_PASSWORD_ITEMS = (
    "7-Zip says the password is wrong for the items in dump_failures (reason: wrong); a wrong password cannot be told from damaged "  # noqa: S105 -- a message about a password
    "encrypted data. Check args.password, or send the request again with args.paths naming the other items"
)
#: What Windows needs to start a process; nothing else of the server's environment is handed to 7-Zip.
_KEPT_ENVIRONMENT = ("SYSTEMROOT", "SystemRoot", "WINDIR", "TEMP", "TMP", "TMPDIR")

_PASSWORD_MESSAGES = {
    "missing": "the archive needs a password and the request gave none (reason: missing); send the request again with args.password",
    "wrong": (
        "the password does not open the archive (reason: wrong); send the request again with the right args.password "
        "(damaged encrypted data cannot be told from a wrong password)"
    ),
}


def environment() -> dict[str, str]:
    """7-Zip's environment: ``TZ`` fixed to UTC, so that a time stored without a zone is printed as stored wherever ``TZ`` applies."""
    return {**{name: os.environ[name] for name in _KEPT_ENVIRONMENT if name in os.environ}, "TZ": "UTC0"}


@contextlib.contextmanager
def isolated_input(job_directory: Path, source: Path) -> Iterator[Path]:
    """``source`` alone in a directory of the job, under its own name: a link where one can be made (a hard link on Windows), else a copy.

    7-Zip reads the other volumes of a split archive from beside the one it is given; those have not been verified.
    """
    directory = job_directory / INPUT_DIR
    directory.mkdir()
    try:
        placed = directory / source.name
        try:
            if sys.platform == "win32":
                os.link(source, placed)
            else:
                placed.symlink_to(source.resolve())
        except OSError:
            shutil.copy2(source, placed)
        yield placed
    finally:
        shutil.rmtree(directory, ignore_errors=True)


class Runs:
    """The runs of 7-Zip of one job: one deadline, one memory limit, one password, and what a failure tells the caller."""

    def __init__(self, job: dict[str, Any], job_directory: Path, deadline: _Deadline, progress: JobProgress) -> None:
        self.job = job
        self.args: dict[str, Any] = job.get("args") or {}
        self._job_directory = job_directory
        self._deadline = deadline
        self._memory_limit = int(job["max_memory_mb"]) * _MIB
        self._progress = progress
        #: A line of 7-Zip names members of the archive: no record may hold what a referenced value contains.
        self._keep_tool_error = "input_ref" not in job

    def run(
        self, command: list[str], consume: Callable[[bytes], bool], *, password: bool, on_stderr: Callable[[bytes], None] | None = None
    ) -> PipedToolRun:
        """One run; ``password`` is whether the request's password is given to it, an empty line otherwise."""
        try:
            return run_tool_piped(
                command,
                tool_name=sevenzip.DISPLAY_NAME,
                stdin_data=sevenzip.stdin_data(self.args if password else {}),
                consume=consume,
                timeout_seconds=self._deadline.remaining(),
                cwd=self._job_directory,
                memory_limit_bytes=self._memory_limit,
                env=environment(),
                on_stderr=on_stderr,
            )
        except RuntimeError as exc:
            text = str(exc)
            if text.startswith(f"{_E_TOOL_TIMEOUT}:"):
                raise AdhocJobFailure(_E_ADHOC_TIMEOUT, text.removeprefix(f"{_E_TOOL_TIMEOUT}:").strip()) from exc
            if text.startswith(f"{_E_TOOL_EXEC_FAILED}:"):
                raise AdhocJobFailure(_E_TOOL_EXEC_FAILED, text.removeprefix(f"{_E_TOOL_EXEC_FAILED}:").strip()) from exc
            raise

    def keep_errors(self, stderr: bytes) -> None:
        """7-Zip's ``ERROR`` lines for ``tool_error``, the server's path and the request's password replaced.

        A line names members and the file, and a name can spell the password: no diagnostic may hold its value.
        """
        if not self._keep_tool_error:
            return
        if len(stderr) >= PIPED_STDERR_BYTES:
            # The kept head may end inside a line, and inside a password that the line spells: drop that unfinished line.
            stderr = stderr[: stderr.rfind(b"\n") + 1]
        lines = [line.decode("utf-8", "replace") for line in sevenzip.error_lines(stderr) if line.startswith((b"ERROR", b"Cannot"))]
        text = "\n".join(lines)
        for form in {str(self._job_directory), self._job_directory.as_posix()}:
            text = text.replace(form, "<job>")
        if password := self.args.get("password"):
            text = text.replace(password, "<password>")
        if text:
            self._progress.extra_fields["tool_error"] = text[:_MAX_TOOL_ERROR_CHARS]

    def password_failure(self, stderr: bytes, streamed: list[sevenzip.Entry] | None = None, places: set[int] | None = None) -> AdhocJobFailure:
        """A password's failure; an extraction that was given one also names the items 7-Zip named, as ``dump_failures``."""
        self.keep_errors(stderr)
        reason = "wrong" if "password" in self.args else "missing"
        message = _PASSWORD_MESSAGES[reason]
        details: dict[str, Any] = {"reason": reason}
        if reason == "wrong" and streamed is not None:
            failures = sevenzip.unreadable_failures(streamed, places or set(), self.args.get("password"))
            if failures is not None:
                message = _WRONG_PASSWORD_ITEMS
                details["dump_failures"] = failures
        return AdhocJobFailure(_E_ADHOC_PASSWORD_REQUIRED, message, details)

    def failure(self, run: PipedToolRun, message: str) -> AdhocJobFailure:
        """What a run that did not end with 0 is: a password's failure, or an archive 7-Zip cannot read."""
        if sevenzip.is_password_error(run.stderr):
            return self.password_failure(run.stderr)
        self.keep_errors(run.stderr)
        return AdhocJobFailure(_E_ADHOC_INPUT_UNPARSEABLE, f"{message} (7-Zip exit code {run.returncode}; see tool_error)")


def list_archive(
    runs: Runs, executable: Path, archive: Path, *, max_items: int, wanted: sevenzip.Wanted | sevenzip.Children | None = None
) -> tuple[sevenzip.Listing, bool, list[str]]:
    """The listing, whether its headers needed the password, and the command that gave it.

    The archive is first listed with an empty line for a password: only a listing that fails on an encrypted header is run again
    with the request's, which is how ``headers_encrypted`` is known. On Windows 7-Zip converts names itself, so a ZIP asked to be
    read in ``name_encoding`` is listed again with ``-mcp``, and a tar always is, with one that gives back its stored bytes.
    """
    command = sevenzip.build_list_command(executable, archive)
    headers_encrypted = False
    listing, run = _listed(runs, command, max_items=max_items, wanted=wanted, password=False)
    if run.returncode != 0 and sevenzip.is_password_error(run.stderr):
        headers_encrypted = True
        if "password" not in runs.args:
            raise runs.password_failure(run.stderr)
        listing, run = _listed(runs, command, max_items=max_items, wanted=wanted, password=True)
    if run.returncode != 0:
        raise runs.failure(run, "7-Zip could not list the file as an archive")
    encoding = runs.args.get("name_encoding")
    if sys.platform == "win32" and encoding is not None and listing.format == "zip":
        command = sevenzip.build_list_command(executable, archive, code_page=sevenzip.CODE_PAGES[encoding])
        listing, run = _listed(runs, command, max_items=max_items, wanted=wanted, password=headers_encrypted)
        if run.returncode != 0:
            raise runs.failure(run, "7-Zip could not list the file with the code page of name_encoding")
    elif sys.platform == "win32" and listing.format == "tar":
        command = sevenzip.build_list_command(executable, archive, code_page=sevenzip.BYTE_NAMES_CODE_PAGE)
        listing, run = _listed(runs, command, max_items=max_items, wanted=wanted, password=headers_encrypted, byte_names=True)
        if run.returncode != 0:
            raise runs.failure(run, "7-Zip could not list the tar file's names as bytes")
    return listing, headers_encrypted, command


def _listed(  # noqa: PLR0913 -- the command and how its listing is read
    runs: Runs, command: list[str], *, max_items: int, wanted: sevenzip.Wanted | sevenzip.Children | None, password: bool, byte_names: bool = False
) -> tuple[sevenzip.Listing, PipedToolRun]:
    listing = sevenzip.Listing(max_items, wanted, byte_names=byte_names)
    run = runs.run(command, listing.feed, password=password)
    listing.close()
    return listing, run


def _local_times(runs: Runs, command: list[str], listing: sevenzip.Listing, *, password: bool) -> list[bytes | None] | None:
    """Windows only: ``TZ`` does not apply there, so the wall clock of a time of unknown zone is read without ``-slmu``."""
    if sys.platform != "win32" or all(sevenzip.zone_known(listing.format, item) or not item.get(b"Modified") for item in listing.items):
        return None
    local, run = _listed(runs, [part for part in command if part != "-slmu"], max_items=listing.max_items, wanted=listing.wanted, password=password)
    if run.returncode != 0:
        raise runs.failure(run, "7-Zip could not list the file's local times")
    return [item.get(b"Modified") for item in local.items]


def run_list(  # noqa: PLR0913 -- the job's coordinates, the tool config, the two limits and the worker's hooks
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    target: EvidenceTarget,
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    max_rows: int,
    check_canceled: Callable[[str], None],
    progress: JobProgress,
) -> None:
    """List the one file the job names and store a row per item, and what the whole archive is as the result's ``archive``."""
    job_directory = job_dir(case_dir, operation_id).resolve()
    deadline = _Deadline(timeout_seconds)
    executable = _tool_executable(tools_config_path, sevenzip.TOOLS_KEY)
    source = verified_input(target, str(job["path"]), progress)
    runs = Runs(job, job_directory, deadline, progress)
    check_canceled("7-Zip was started")
    with isolated_input(job_directory, source) as archive:
        listing, headers_encrypted, command = list_archive(runs, executable, archive, max_items=max_rows)
        progress.tool_version = listing.version or "unknown"
        local_times = _local_times(runs, command, listing, password=headers_encrypted)
    records = sevenzip.records(listing, input_name=source.name, name_encoding=runs.args.get("name_encoding"), local_times=local_times)
    progress.extra_fields["archive"] = sevenzip.archive_summary(listing, headers_encrypted=headers_encrypted)
    _store_rows(
        table.convert(sevenzip.LIST_TOOL, sevenzip.COLUMNS, records),
        result_jsonl_path(case_dir, operation_id),
        table.result_columns(sevenzip.COLUMNS),
        max_rows=max_rows,
        check_canceled=check_canceled,
        progress=progress,
    )
    progress.truncated = progress.truncated or listing.truncated


@dataclass(slots=True)
class Extraction:
    """What an extraction wrote below ``files/``: a row per file, and what it could not write (``None`` when nothing was refused)."""

    rows: list[dict[str, Any]]
    dump_failures: dict[str, Any] | None


def _too_large(message: str, **details: int) -> AdhocJobFailure:
    return AdhocJobFailure(_E_ADHOC_DUMP_TOO_LARGE, f"{message}; narrow the selection with args.paths", dict(details))


def run_extract(  # noqa: PLR0913 -- the job, what it reads, where it writes, the bounds and the worker's hooks
    job_directory: Path,
    job: dict[str, Any],
    target: EvidenceTarget,
    files: Path,
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    check_canceled: Callable[[str], None],
    progress: JobProgress,
) -> Extraction:
    """Extract the items the request selects from the one file the job names into ``files``.

    Any failure of 7-Zip, and a stream that cannot be cut into the items, is the whole job's: which bytes belong to which item is
    not known after a failure. The caller registers nothing then, and deletes ``files``.
    """
    job_directory = job_directory.resolve()
    deadline = _Deadline(timeout_seconds)
    executable = _tool_executable(tools_config_path, sevenzip.TOOLS_KEY)
    source = verified_input(target, str(job["path"]), progress)
    runs = Runs(job, job_directory, deadline, progress)
    held = job_directory / OUTPUT_DIR
    check_canceled("7-Zip was started")
    try:
        with isolated_input(job_directory, source) as archive:
            encoding, paths, max_files = runs.args.get("name_encoding"), runs.args.get("paths"), int(job["max_output_files"])
            wanted = None if paths is None else sevenzip.Wanted(paths, name_encoding=encoding, input_name=source.name)
            # No more is kept than one extraction takes, however many items the archive holds; the rest are only counted.
            listing, headers_encrypted, command = list_archive(runs, executable, archive, max_items=max_files, wanted=wanted)
            progress.tool_version = listing.version or "unknown"
            if listing.matched > max_files:
                msg = f"{listing.matched} items were selected, more than the {max_files} one extraction takes"
                raise _too_large(msg, max_files=max_files, file_count=listing.matched)
            local_times = _local_times(runs, command, listing, password=headers_encrypted)
            records = sevenzip.records(listing, input_name=source.name, name_encoding=encoding, local_times=local_times)
            selected = sevenzip.entries(listing, records, name_encoding=encoding)
            below = set() if paths is None else _with_children(runs, command, sevenzip.names_to_check(selected), password=headers_encrypted)
            selection = sevenzip.select(selected, paths, with_children=below)
            _require_within_bounds(job, selection, byte_names=listing.byte_names)
            held.mkdir()
            command = _extract_command(runs, executable, archive, listing, selection)
            sizes = _stream(runs, command, selection, held, single_file=listing.format in sevenzip.SINGLE_FILE_FORMATS)
        check_canceled("the extracted items were placed")
        return _place(selection, sizes, held, files, password=runs.args.get("password"))
    finally:
        shutil.rmtree(held, ignore_errors=True)


def _with_children(runs: Runs, command: list[str], names: set[bytes], *, password: bool) -> set[bytes]:
    """Which of the selected stored names other items lie below, read from the listing once more now that the names are known."""
    if not names:
        return set()
    children = sevenzip.Children(names, windows=sys.platform == "win32")
    _listing, run = _listed(runs, command, max_items=0, wanted=children, password=password)
    if run.returncode != 0:
        raise runs.failure(run, "7-Zip could not list the file as an archive")
    return children.found


def _require_within_bounds(job: dict[str, Any], selection: sevenzip.Selection, *, byte_names: bool) -> None:
    """The sizes the archive declares and the names to give 7-Zip, refused before anything is extracted (06章「展開の上限」)."""
    max_bytes = int(job["max_bytes"])
    declared = sum(item.size or 0 for item in selection.streamed)
    if declared > max_bytes:
        msg = f"the selected items are {declared} bytes by the archive's own account, over max_bytes {max_bytes}"
        raise _too_large(msg, max_bytes=max_bytes, written_bytes=0)
    # A name printed one character for each stored byte is longer in UTF-8 than what is stored.
    if sum(len(name.decode("utf-8")) if byte_names else len(name) for name in selection.names or []) > sevenzip.MAX_PATHS_BYTES:
        msg = f"the stored names paths selects are over {sevenzip.MAX_PATHS_BYTES} bytes; give fewer paths"
        raise AdhocJobFailure(_E_ADHOC_PARAM_INVALID, msg, {"field": "paths"})


class _Held:
    """The streamed items under ``held/<index>``: only a regular file is kept, and each one's size is counted as it is written.

    A link's target, or anything else that is never written to disk under its name, is read to keep the items apart and dropped.
    """

    def __init__(self, held: Path, streamed: list[sevenzip.Entry]) -> None:
        self._held = held
        self.sizes: dict[int, int] = {index: 0 for index, item in enumerate(streamed) if item.kind == "file"}
        self._open: tuple[int, IO[bytes]] | None = None

    def write(self, index: int, data: bytes) -> None:
        if index not in self.sizes:
            return
        if self._open is None or self._open[0] != index:
            self.close()
            self._open = (index, (self._held / str(index)).open("ab"))
        self._open[1].write(data)
        self.sizes[index] += len(data)

    def close(self) -> None:
        if self._open is not None:
            handle, self._open = self._open[1], None
            handle.close()

    def finish(self) -> dict[int, int]:
        """Every kept item as a file, one with no bytes included, and their sizes."""
        for index in self.sizes:
            (self._held / str(index)).touch()
        return self.sizes


class _Consumer:
    """The consumer of ``x -so``: counts against ``max_bytes`` whatever the listing declared, cuts the rest, and remembers why it stopped."""

    def __init__(self, splitter: sevenzip.Splitter, max_bytes: int) -> None:
        self.splitter = splitter
        self._max_bytes = max_bytes
        self.over = False
        self.problem: str | None = None

    def __call__(self, chunk: bytes) -> bool:
        if self.splitter.total + len(chunk) > self._max_bytes:
            self.over = True
            return False
        try:
            self.splitter.feed(chunk)
        except sevenzip.StreamError as exc:
            self.problem = str(exc)
            return False
        return True


def _extract_command(runs: Runs, executable: Path, archive: Path, listing: sevenzip.Listing, selection: sevenzip.Selection) -> list[str]:
    """``x -so`` with the stored names of the selection, and on Windows the code page the archive was listed in."""
    encoding = runs.args.get("name_encoding")
    code_page = sevenzip.CODE_PAGES[str(encoding)] if sys.platform == "win32" and encoding is not None and listing.format == "zip" else None
    if listing.byte_names:
        code_page = sevenzip.BYTE_NAMES_CODE_PAGE
    names = None if selection.names is None else [os.fsdecode(name) for name in selection.names]
    return sevenzip.build_extract_command(executable, archive, names, code_page=code_page)


def _stream(
    runs: Runs,
    command: list[str],
    selection: sevenzip.Selection,
    held: Path,
    *,
    single_file: bool,
) -> dict[int, int]:
    """Run ``x -so`` and cut its output into ``held/<index>``, one file per streamed item that is a regular file; each one's size.

    The bytes are counted as they arrive, whatever the listing declared, and 7-Zip is stopped once they pass ``max_bytes``.
    A selection with nothing to print runs nothing: 7-Zip given no name would print every item.
    """
    if not selection.streamed or selection.names == []:
        return {}
    max_bytes = int(runs.job["max_bytes"])
    kept = _Held(held, selection.streamed)
    try:
        consumer = _Consumer(sevenzip.Splitter(selection.streamed, kept.write, single_file=single_file), max_bytes)
    except sevenzip.StreamError as exc:
        raise AdhocJobFailure(_E_ADHOC_INPUT_UNPARSEABLE, str(exc)) from None
    named = sevenzip.Named(selection.streamed)
    try:
        run = runs.run(command, consumer, password=True, on_stderr=named.feed)
    finally:
        kept.close()
    named.close()
    if consumer.over:
        msg = f"7-Zip printed more than max_bytes {max_bytes}, whatever the archive declared"
        raise _too_large(msg, max_bytes=max_bytes, written_bytes=consumer.splitter.total)
    if run.returncode != 0 and not run.stopped_early:
        # Read from the whole of standard error: ``run.stderr`` is only its head.
        if named.password_error:
            raise runs.password_failure(run.stderr, selection.streamed, named.found)
        runs.keep_errors(run.stderr)
        raise _unreadable(runs, selection.streamed, named.found, f"7-Zip exit code {run.returncode}; see tool_error")
    _require_cut(runs, selection.streamed, consumer, run)
    return kept.finish()


def _unreadable(runs: Runs, streamed: list[sevenzip.Entry], places: set[int], what: str) -> AdhocJobFailure:
    """The failure of an extraction that read not every item, with the items it can name as ``dump_failures``."""
    failures = sevenzip.unreadable_failures(streamed, places, runs.args.get("password"))
    sentence = _NO_NAMED_ITEM if failures is None else _NAMED_ITEMS
    return AdhocJobFailure(_E_ADHOC_INPUT_UNPARSEABLE, f"{sentence} ({what})", {} if failures is None else {"dump_failures": failures})


def _require_cut(runs: Runs, streamed: list[sevenzip.Entry], consumer: _Consumer, run: PipedToolRun) -> None:
    """The stream was cut into the items: the lengths add up and every known checksum matches.

    Only a checksum names items: where the lengths do not add up, it is not known where the cutting went wrong.
    """
    problem = consumer.problem
    bad: tuple[int, ...] = ()
    if problem is None:
        try:
            consumer.splitter.finish()
        except sevenzip.StreamError as exc:
            problem, bad = str(exc), exc.bad
    if problem is not None:
        runs.keep_errors(run.stderr)
        raise _unreadable(runs, streamed, set(bad), problem)


def _place(selection: sevenzip.Selection, sizes: dict[int, int], held: Path, files: Path, *, password: str | None) -> Extraction:
    """Move the held items under their names, by the rules of a list of files, and collect the rows and the failures."""
    held_index = {id(item): index for index, item in enumerate(selection.streamed)}
    shown = functools.partial(sevenzip.shown_name, password=password)
    placement = Placement(shown=shown)
    items: list[Item] = []
    by_item: dict[int, sevenzip.Entry] = {}
    for position, entry in enumerate(selection.selected):
        index = held_index.get(id(entry))
        if entry.kind == "directory":
            # One trailing separator is the mark of a directory; a name that already ends in one keeps it, so that a doubled one is
            # seen by the rules as the empty element it is.
            name, size, source = entry.name if entry.name.endswith(("/", "\\")) else entry.name + "/", 0, held
        elif index is None:
            continue  # refused before the run (``selection.refused``)
        else:
            name, size, source = entry.name, sizes.get(index, 0), held / str(index)
        item = Item(position, name, size, source)
        if not entry.exact:
            placement.fail(item, INVALID_NAME)
        elif entry.kind not in {"file", "directory"}:
            placement.fail(item, sevenzip.UNSUPPORTED_TYPE)
        else:
            items.append(item)
            by_item[position] = entry
    placed = place(items, files, shown=shown)
    for name, reason in selection.refused:
        placement.fail(Item(0, name, 0, held), reason)
    failure_count = placement.failure_count + placed.failure_count
    targets = (placement.failures + placed.failures)[:MAX_FAILURE_TARGETS]
    rows = [
        sevenzip.derivation_row(
            by_item[item.index], length=(files / relative).stat().st_size, sha256=hash_file(files / relative), file_output=relative
        )
        for relative, item in placed.written
    ]
    return Extraction(rows, {"count": failure_count, "targets": targets, "tool_messages": []} if failure_count else None)
