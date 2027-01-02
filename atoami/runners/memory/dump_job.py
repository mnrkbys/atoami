# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The dump half of a job's worker: run the plugin into ``files/``, hold it to ``max_bytes``, check what it wrote.

docs/mcp/06-evidence-access.md「Volatilityによるファイルのダンプ」「ジョブの実行」6-8 (ADR-0092). Volatility writes into the job's
``files/`` while its rows stream to ``rows.jsonl``; the size of ``files/`` is looked at every second, and once more after
Volatility exits, because a plugin can write past the last look and still exit 0. Anything over the cap, or any entry
that is not a plain file, ends the job and deletes the output: nothing partial is ever promoted.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.core.absent_pages import PAGE_SIZE, is_count, ranges_problem
from atoami.core.adhoc_jobs import DUMP_FILES_DIRNAME
from atoami.runners.memory.adhoc import AdhocJobFailure, convert_adhoc_rows, typedjsonl_records
from atoami.runners.memory.convert import E_SCHEMA_MISMATCH
from atoami.runners.memory.volatility import build_volatility_command
from atoami.runners.tool_exec import run_tool_streaming

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from atoami.runners.memory.inputs import MemoryInputs

E_ADHOC_DUMP_TOO_LARGE = "E_ADHOC_DUMP_TOO_LARGE"
E_ADHOC_DUMP_OUTPUT_INVALID = "E_ADHOC_DUMP_OUTPUT_INVALID"
E_ADHOC_DUMP_NOTHING_WRITTEN = "E_ADHOC_DUMP_NOTHING_WRITTEN"

ROWS_FILENAME = "rows.jsonl"
#: Where a dumpfiles job spools the plugin's log lines until the files it registered are known; deleted with the run.
PLUGIN_LOG_FILENAME = "plugin_log.txt"
DUMP_MANIFEST_FILENAME = "dump_manifest.json"
DUMP_MANIFEST_SCHEMA_VERSION = "1.0"

#: How often the size of the output is looked at while Volatility runs (06章「書き出しの上限」).
SIZE_CHECK_SECONDS = 1.0

#: The pid pedump reports the kernel module under (the System process).
_KERNEL_PID = 4

#: The column of each plugin's rows that names the file the row's dump wrote (after 10.1's column naming, ``File output`` kept as
#: ``file_output``). A file no row names is one Volatility opened and could not fill (06章「ジョブの実行」7).
FILE_COLUMN = {
    "windows.dumpfiles.DumpFiles": "result",
    "windows.pedump.PEDump": "file_output",
    "windows.memmap.Memmap": "file_output",
    "windows.vadinfo.VadInfo": "file_output",
    "memprocfs.vad_dump": "file_output",
    "carve.range": "file_output",
    "sevenzip.extract": "file_output",
    "outlook.attachment": "file_output",
}


@dataclass(slots=True)
class DumpRows:
    """What the plugin's rows came to: the columns its first line declared and how many rows were stored."""

    columns: list[dict[str, str]]
    count: int = 0
    #: The file names the rows name, the files the output held when Volatility exited, the ones no row named (deleted), and
    #: the lines of the plugin's own log (06章「書き出せなかった対象」).
    named: set[str] = field(default_factory=set)
    present: set[str] = field(default_factory=set)
    discarded_files: list[str] = field(default_factory=list)
    tool_messages: list[str] = field(default_factory=list)


def files_dir(job_directory: Path) -> Path:
    return job_directory / DUMP_FILES_DIRNAME


def output_size(directory: Path) -> int:
    """The bytes of every file under ``directory``, links not followed; a file that vanishes while it is counted counts for nothing."""
    total = 0
    pending: list[str | Path] = [directory]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                    else:
                        try:
                            # Not ``entry.stat``: on Windows the directory listing can hold the old size of a file still being written.
                            total += os.stat(entry.path, follow_symlinks=False).st_size  # noqa: PTH116
                        except FileNotFoundError:
                            continue
        except FileNotFoundError:
            continue
    return total


def too_large(max_bytes: int, written: int) -> AdhocJobFailure:
    """The end of a job that wrote more than it may; the output is deleted by whoever catches this."""
    msg = f"the dump wrote {written} bytes, over the limit of {max_bytes}; narrow the request"
    return AdhocJobFailure(E_ADHOC_DUMP_TOO_LARGE, msg, {"max_bytes": max_bytes, "written_bytes": written})


class _SizeWatch:
    """The look at the output's size, taken at most once per ``SIZE_CHECK_SECONDS``; it raises once the output passes the cap."""

    def __init__(self, directory: Path, max_bytes: int) -> None:
        self._directory = directory
        self._max_bytes = max_bytes
        self._next = time.monotonic() + SIZE_CHECK_SECONDS

    def __call__(self) -> None:
        now = time.monotonic()
        if now < self._next:
            return
        self._next = now + SIZE_CHECK_SECONDS
        written = output_size(self._directory)
        if written > self._max_bytes:
            raise too_large(self._max_bytes, written)


class _StderrSink:
    """Where each stderr line of Volatility goes: this process's own stderr, which the server opened onto
    ``.operations/<operation_id>/stderr.log`` when it started the worker (06章「ジョブの実行」6), and the plugin's log filter.

    The whole stream is kept there, as the analysis run's is, while the result keeps only the filtered lines.
    """

    def __init__(self, plugin_log: Callable[[str], None]) -> None:
        self._plugin_log = plugin_log

    def __call__(self, line: str) -> None:
        with contextlib.suppress(OSError, ValueError):
            sys.stderr.write(line)
        self._plugin_log(line)


#: A Volatility log line: the level (``DEBUG``, or ``DETAIL 3`` for a ``-vvvvv`` detail line, where a number follows the name), then the
#: logger's name and a colon (``DEBUG    volatility3.plugins.windows.pedump: ...``).
_LOG_LINE = re.compile(r"^\S+(?:\s+\d+)?\s+(?P<logger>[\w.]+): ")

#: How much of the plugin's log a result keeps (06章「書き出せなかった対象」).
MAX_TOOL_MESSAGES = 20
MAX_TOOL_MESSAGE_CHARS = 1000

#: The plugin that says which file it stored on a line of its own for each file; the lines naming a registered file are no help
#: in finding out why another was not written, and enough of them fill the result (06章「書き出せなかった対象」).
_DROPS_LINES_OF_STORED_FILES = frozenset({"windows.dumpfiles.DumpFiles"})

#: How many unwritten targets a result lists; its count is of all of them.
MAX_FAILURE_TARGETS = 100


class _PluginLog:
    """The lines of stderr the dump plugin's own module logger wrote, as they came; nothing in them is interpreted.

    The reason a target could not be written is only there, and its wording belongs to Volatility's version, so the lines are
    kept verbatim (each cut at ``MAX_TOOL_MESSAGE_CHARS``) and never matched to a target. The result keeps the first
    ``MAX_TOOL_MESSAGES``. ``dumpfiles`` logs a line for every file it stores, and which of those lines the result leaves out
    depends on the files registered, which are known only when it has ended; its lines are therefore spooled to a file, of
    which memory holds nothing, and read back by :func:`_first_lines_not_naming`.
    """

    def __init__(self, plugin: str, messages: list[str], spool_path: Path | None) -> None:
        self._logger = f"volatility3.plugins.{plugin.rpartition('.')[0]}"
        self._messages = messages
        self._spool = spool_path.open("w", encoding="utf-8") if spool_path is not None and plugin in _DROPS_LINES_OF_STORED_FILES else None

    def __call__(self, line: str) -> None:
        if self._spool is None and len(self._messages) >= MAX_TOOL_MESSAGES:
            return
        match = _LOG_LINE.match(line)
        if match is None or match.group("logger") != self._logger:
            return
        text = line.rstrip("\r\n")[:MAX_TOOL_MESSAGE_CHARS]
        if self._spool is not None:
            self._spool.write(f"{text}\n")
        else:
            self._messages.append(text)

    def close(self) -> None:
        if self._spool is not None:
            self._spool.close()


def run_dump(  # noqa: PLR0913 -- the command and the job's three paths and bounds are separate facts
    command: Sequence[str],
    *,
    plugin: str,
    tool_name: str,
    job_directory: Path,
    max_bytes: int,
    timeout_seconds: float,
) -> DumpRows:
    """Run Volatility into ``files/`` and its rows into ``rows.jsonl``, then check the output (06章「ジョブの実行」6-7).

    Volatility refuses an output directory that does not exist, so ``files/`` is made first. Raises
    :class:`AdhocJobFailure` for an over-large or malformed output; the caller deletes ``files/`` on any failure.
    """
    output = files_dir(job_directory)
    output.mkdir()
    rows = DumpRows(columns=[])
    rows_path = job_directory / ROWS_FILENAME
    spool_path = job_directory / PLUGIN_LOG_FILENAME
    plugin_log = _PluginLog(plugin, rows.tool_messages, spool_path)

    def consume(lines: Iterator[str]) -> bool:
        columns, converted = convert_adhoc_rows(plugin, typedjsonl_records(plugin, lines), keep_file_output=True)
        rows.columns = columns
        file_column = FILE_COLUMN.get(plugin)
        with rows_path.open("w", encoding="utf-8") as sink:
            for record in converted:
                sink.write(f"{json.dumps(record, ensure_ascii=False)}\n")
                rows.count += 1
                if file_column is not None and isinstance(record.get(file_column), str):
                    rows.named.add(record[file_column])
        return False

    try:
        run_tool_streaming(
            command,
            tool_name=f"{tool_name} {plugin}",
            consume=consume,
            timeout_seconds=timeout_seconds,
            timeout_error_code="E_ADHOC_TIMEOUT",
            between_lines=_SizeWatch(output, max_bytes),
            on_stderr_line=_StderrSink(plugin_log),
        )
    finally:
        plugin_log.close()
    _require_plain_files(output)
    rows.present = {entry.name for entry in os.scandir(output)}
    rows.discarded_files = _discard_unnamed_files(output, rows.named)
    if plugin in _DROPS_LINES_OF_STORED_FILES:
        rows.tool_messages[:] = _first_lines_not_naming(spool_path, {entry.name for entry in os.scandir(output)}, MAX_TOOL_MESSAGES)
        spool_path.unlink(missing_ok=True)
    written = output_size(output)
    if written > max_bytes:
        raise too_large(max_bytes, written)
    return rows


def _first_lines_not_naming(spool_path: Path, names: set[str], limit: int) -> list[str]:
    """The first ``limit`` lines of the spooled log that contain none of ``names``, in order; the lines are not read for what they mean.

    The spool is read as far as it takes to find ``limit`` lines, so a long run of ``Stored <name>`` lines is passed over
    without being held. A line is tested by looking up, at each place a name could begin, the slice of every length a name has.
    """
    kept: list[str] = []
    by_length: dict[int, set[str]] = {}
    for name in names:
        by_length.setdefault(len(name), set()).add(name)
    first_characters = {name[0] for name in names}
    with spool_path.open(encoding="utf-8") as source:
        for raw in source:
            line = raw.rstrip("\n")
            if not _names_one_of(line, by_length, first_characters):
                kept.append(line)
                if len(kept) >= limit:
                    break
    return kept


def _names_one_of(line: str, by_length: dict[int, set[str]], first_characters: set[str]) -> bool:
    return any(
        line[start : start + length] in group
        for start, character in enumerate(line)
        if character in first_characters
        for length, group in by_length.items()
    )


def _discard_unnamed_files(output: Path, named: set[str]) -> list[str]:
    """Delete the files no row names and return their names: Volatility reports only what it could write.

    A plugin that fails to fill a file it opened leaves it behind without a row (``pedump`` leaves an empty one when the PE's
    header page is not resident), and such a file is not a dump of anything the rows can say where it came from.
    """
    discarded: list[str] = []
    for entry in sorted(os.scandir(output), key=lambda item: item.name):
        if entry.name not in named:
            Path(entry.path).unlink()
            discarded.append(entry.name)
    return discarded


def _require_plain_files(output: Path) -> None:
    """The output's top level holds plain files only: a subdirectory, a link or anything else cannot be an artifact's content."""
    for entry in os.scandir(output):
        if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
            msg = f"the dump wrote {entry.name!r}, which is not a plain file"
            raise AdhocJobFailure(E_ADHOC_DUMP_OUTPUT_INVALID, msg, {"entry": entry.name})


def write_dump_manifest(  # noqa: PLR0913 -- the manifest's header facts, each a separate field of 09章「dumped/」
    job_directory: Path,
    *,
    operation_id: str,
    source_artifact_id: str,
    input_sha256: str | None,
    tool_version: str | None,
    tool: str,
    args: dict[str, Any],
    columns: list[dict[str, str]],
    zero_pages: Mapping[str, int],
    absent_pages: Mapping[str, Mapping[str, Any]] | None = None,
    source_path: str | None = None,
) -> Path:
    """Write ``dump_manifest.json`` from the job's ``rows.jsonl``, streaming the rows so a memmap's millions never sit in memory.

    The body does not name the artifact: it is written before numbering and outside the lock, and the file name it is moved
    to carries the id (docs/design/09-result-store.md「`dumped/`」).
    """
    header = {
        "schema_version": DUMP_MANIFEST_SCHEMA_VERSION,
        "operation_id": operation_id,
        "source_artifact_id": source_artifact_id,
        **({"source_path": source_path} if source_path is not None else {}),
        "input_sha256": input_sha256,
        "tool_version": tool_version,
        "tool": tool,
        "args": args,
        "columns": columns,
        "zero_pages": dict(zero_pages),
        **({"absent_pages": {name: dict(entry) for name, entry in absent_pages.items()}} if absent_pages else {}),
    }
    path = job_directory / DUMP_MANIFEST_FILENAME
    rows_path = job_directory / ROWS_FILENAME
    with path.open("w", encoding="utf-8", newline="\n") as sink:
        sink.write(json.dumps(header, ensure_ascii=False)[:-1])
        sink.write(', "rows": [')
        if rows_path.is_file():
            with rows_path.open(encoding="utf-8") as source:
                for index, line in enumerate(source):
                    sink.write(("," if index else "") + line.rstrip("\n"))
        sink.write("]}\n")
    return path


def delete_output(job_directory: Path) -> None:
    """Delete everything the job wrote into ``files/`` and the log lines it spooled; the rows stay with the job until it is deleted."""
    shutil.rmtree(files_dir(job_directory), ignore_errors=True)
    (job_directory / PLUGIN_LOG_FILENAME).unlink(missing_ok=True)


def dump_failures(plugin: str, args: dict[str, Any], rows: DumpRows, rows_path: Path) -> dict[str, Any] | None:
    """The targets the dump could not write, with the plugin's log lines, or ``None`` when every target was written.

    docs/mcp/06-evidence-access.md「書き出せなかった対象」. Three kinds, in this order, up to ``MAX_FAILURE_TARGETS`` listed and
    all counted: a file no row named (deleted), a row that names no file of the output, and an explicit target of the request
    (an address, a pid, the kernel module) that no row naming a written file answers. A request that names no target -- a
    ``dumpfiles`` by ``pid`` or ``filter`` -- looks for what matches and has nothing to fail at.
    """
    targets: list[dict[str, Any]] = []
    count = 0

    def add(target: dict[str, Any]) -> None:
        nonlocal count
        count += 1
        if len(targets) < MAX_FAILURE_TARGETS:
            targets.append(target)

    for name in rows.discarded_files:
        add({"discarded_file": name})
    written_objects: set[int] = set()
    written_pids: set[int] = set()
    any_written = False
    file_column = FILE_COLUMN[plugin]
    for record in _stored_rows(rows_path):
        if record.get(file_column) in rows.present:
            any_written = True
            written_objects.update(_address(record.get("file_object")))
            if isinstance(record.get("pid"), int):
                written_pids.add(record["pid"])
        else:
            add({"row": record})
    for requested in _unanswered_targets(plugin, args, written_objects, written_pids, any_written=any_written):
        add({"requested": requested})
    if count == 0:
        return None
    return {"count": count, "targets": targets, "tool_messages": rows.tool_messages}


def _stored_rows(rows_path: Path) -> Iterator[dict[str, Any]]:
    if not rows_path.is_file():
        return
    with rows_path.open(encoding="utf-8") as source:
        for line in source:
            record = json.loads(line)
            if isinstance(record, dict):
                yield record


def _address(value: object) -> list[int]:
    """The integer a converted hex column (``"0x0000fa8001234560"``) holds, as a list so that a value that holds none adds none."""
    try:
        return [int(value, 16)] if isinstance(value, str) else []
    except ValueError:
        return []


#: The plugins whose request names one target, and the argument that names it; any row naming a written file answers it.
_SINGLE_TARGET = {"windows.memmap.Memmap": "pid", "windows.vadinfo.VadInfo": "address", "memprocfs.vad_dump": "address"}


def _unanswered_targets(
    plugin: str, args: dict[str, Any], written_objects: set[int], written_pids: set[int], *, any_written: bool
) -> Iterator[dict[str, Any]]:
    """The explicit targets of the request that no row naming a written file answers (06章の表: 明示した対象と対応する行)."""
    if plugin == "windows.dumpfiles.DumpFiles":
        for argument in ("virtaddr", "physaddr"):
            for address in args.get(argument, []):
                if address not in written_objects:
                    yield {argument: address}
    elif plugin == "windows.pedump.PEDump":
        for pid in args.get("pid", []):
            if pid not in written_pids:
                yield {"pid": pid}
        if args.get("kernel_module") is True and _KERNEL_PID not in written_pids:
            yield {"kernel_module": True}
    elif plugin in _SINGLE_TARGET and not any_written:
        # One process (``memmap``) or one region (``vadinfo``) is asked for, so any row that names a written file answers it.
        yield {_SINGLE_TARGET[plugin]: args[_SINGLE_TARGET[plugin]]}


#: The plugin that measures, after a ``windows.vadinfo.VadInfo`` dump, which pages of the region the mapping does not report (ADR-0217).
VAD_ABSENT_PLUGIN = "vad_absent.VadAbsent"
ABSENT_FILENAME = "vad_absent.json"
#: A region the mapping lists as fully readable: the entry ``memmap`` files get (they hold only mapped pages) and a ``vadinfo`` file with no absent run.
NONE_ABSENT: dict[str, Any] = {"pages": 0, "ranges": [], "ranges_omitted": 0}

_VAD_FILE = re.compile(r"^pid\.\d+\.vad\.0x([0-9a-f]+)-0x([0-9a-f]+)\.dmp$")
_ENTRY_KEYS = frozenset({"file", "start", "end", "pages", "absent_pages", "ranges", "ranges_omitted"})


def memmap_absent_pages(files: Sequence[str]) -> dict[str, dict[str, Any]]:
    """The absent pages of ``memmap``'s files: none, because it writes only the stretches the mapping reports (ADR-0217)."""
    return {name: dict(NONE_ABSENT, ranges=[]) for name in files}


def measure_absent_pages(  # noqa: PLR0913 -- the run's inputs, the job's two bounds and where the files are
    *,
    vol_path: Path,
    inputs: MemoryInputs,
    args: Mapping[str, Any],
    job_directory: Path,
    tool_name: str,
    timeout_seconds: float,
) -> dict[str, dict[str, Any]]:
    """Run the absent-page plugin once on the files a ``vadinfo`` dump wrote, and return what it measured by file name (ADR-0217).

    The sidecar is written beside ``files/``, never in it, so it cannot be promoted as evidence. A timeout, a cancel or a non-zero
    exit of the plugin keeps its own failure; only a plugin that succeeded and left a sidecar that is missing, not JSON, of
    another shape, or whose geometry does not fit the files, is the schema mismatch.
    """
    sidecar = job_directory / ABSENT_FILENAME
    sidecar.unlink(missing_ok=True)
    command = build_volatility_command(vol_path=vol_path, inputs=inputs, plugin=VAD_ABSENT_PLUGIN)
    command += [f"--pid={args['pid']}", f"--address={args['address']}", f"--coverage-file={sidecar}"]

    def drain(lines: Iterator[str]) -> bool:
        for _ in lines:
            pass
        return False

    run_tool_streaming(
        command, tool_name=f"{tool_name} {VAD_ABSENT_PLUGIN}", consume=drain, timeout_seconds=timeout_seconds, timeout_error_code="E_ADHOC_TIMEOUT"
    )
    try:
        document = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        # Generic: the OSError names the job directory, which an end record must not carry; the cause stays on the exception.
        msg = f"{E_SCHEMA_MISMATCH}: {VAD_ABSENT_PLUGIN}: the sidecar is missing or is not JSON"
        raise ValueError(msg) from exc
    finally:
        with contextlib.suppress(OSError):
            sidecar.unlink(missing_ok=True)
    found = absent_pages_of(document, files_dir(job_directory))
    if isinstance(found, str):
        msg = f"{E_SCHEMA_MISMATCH}: {VAD_ABSENT_PLUGIN}: the sidecar {found}"
        raise ValueError(msg)  # noqa: TRY004 -- the documented schema mismatch, which the worker names by this prefix
    return found


def absent_pages_of(document: object, directory: Path) -> dict[str, dict[str, Any]] | str:
    """The manifest's ``absent_pages`` entries from a sidecar, or what is wrong with it; it must account for exactly the files in ``directory``.

    The geometry is checked against the files: the name's inclusive bounds and the file's length agree, the counts are within the
    file's pages, and the runs are ordered, aligned, inside the file, neither overlapping nor adjacent, at most 64, adding up to
    ``absent_pages`` (or to less than it by at least ``ranges_omitted`` runs when some are left out).
    """
    if not isinstance(document, dict) or set(document) != {"files"} or not isinstance(document["files"], list):
        return "does not have exactly a files list"
    found: dict[str, dict[str, Any]] = {}
    for entry in document["files"]:
        problem = _entry_problem(entry, directory)
        if problem is not None:
            return problem
        found[entry["file"]] = {"pages": entry["absent_pages"], "ranges": entry["ranges"], "ranges_omitted": entry["ranges_omitted"]}
    if len(found) != len(document["files"]) or set(found) != {entry.name for entry in os.scandir(directory)}:
        return "does not name exactly the files the dump wrote"
    return found


def _entry_problem(entry: object, directory: Path) -> str | None:
    """What is wrong with one sidecar entry against its file, or ``None``."""
    if not isinstance(entry, dict) or set(entry) != _ENTRY_KEYS or not isinstance(entry["file"], str):
        return "has an entry of another shape"
    match = _VAD_FILE.match(entry["file"])
    if match is None or int(match.group(1), 16) != entry["start"] or int(match.group(2), 16) != entry["end"]:
        return f"has an entry whose bounds are not those of {entry['file']}"
    try:
        length = (directory / entry["file"]).stat().st_size
    except OSError:
        return f"names {entry['file']}, which the dump did not write"
    pages = -(-length // PAGE_SIZE)
    numbers = (entry["start"], entry["end"], entry["pages"], entry["absent_pages"], entry["ranges_omitted"])
    if not all(is_count(value) for value in numbers) or entry["end"] - entry["start"] + 1 != length or entry["pages"] != pages:
        return f"has geometry that does not fit {entry['file']}"
    problem = ranges_problem(entry["absent_pages"], entry["ranges"], entry["ranges_omitted"], pages)
    return None if problem is None else f"{problem} for {entry['file']}"
