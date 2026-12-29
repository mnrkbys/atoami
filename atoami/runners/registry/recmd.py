# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""RECmd runner for the registry_entries capability."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.config import DEFAULT_RECMD_BATCH, DEFAULT_RECMD_BATCH_DIR
from atoami.runners.base import ChildTableRunner, RunContext
from atoami.runners.common import _normalize_to_iso_z, iter_json_objects_from_file, safe_bool_int
from atoami.runners.ez_tools import PARTIAL_EXIT_CODES, console_log_written, console_logs, record_incomplete
from atoami.runners.regional_format import EZ_TOOLS_DATETIME_ARGS
from atoami.runners.registry.hive_state import display_name, iter_hives, require_parsable_hives, tool_input
from atoami.runners.registry.plugin_names import main_name_of, plugin_name_of
from atoami.runners.registry.plugin_times import KEY_LAST_WRITE, declared_time_fields, plugin_of, utc_instant
from atoami.runners.source_files import SourceFiles
from atoami.runners.tool_exec import require_input_path, require_tool, run_tool_to_file_with_exit_code
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
    from typing import IO

    from atoami.config import RunnerConfig

#: Recorded when a batch ran cleanly but matched no key in these hives.
W_BATCH_NO_RESULTS = "W_RECMD_BATCH_NO_RESULTS"

#: Recorded when a batch's output holds a line that is not JSON. RECmd interleaves its
#: own diagnostics into the file and there is no documented pattern that separates one
#: from a truncated evidence row, so every such line is counted (docs/design/14 14.2).
W_INVALID_JSON_LINE = "W_RECMD_INVALID_JSON_LINE"

#: Recorded when ``LastWriteTimestamp`` is absent or unreadable. The record is kept
#: with a null timestamp instead of vanishing (docs/design/14 14.2).
W_TIMESTAMP_UNPARSED = "W_RECMD_TIMESTAMP_UNPARSED"

#: What RECmd (its Registry library) writes as ``ValueName`` for a value whose name it cannot read; older builds do
#: so for every non-ASCII name. It is not a name: it is stored as NULL and reported
#: (docs/design/10 registry_entries, docs/adr/0044, docs/adr/0277).
UNREADABLE_VALUE_NAME = "(Unable to determine name)"
W_VALUE_NAME_UNREADABLE = "W_RECMD_VALUE_NAME_UNREADABLE"

#: Recorded once per plugin file whose next line named another key than the row it was paired with, so its values were not used
#: (docs/design/10 10.3「registry_entries」, ADR-0140).
W_PLUGIN_LINE_MISMATCH = "W_RECMD_PLUGIN_LINE_MISMATCH"

#: Set on each event to the batch whose output it was read from, which becomes
#: ``details.map_source``. RECmd writes no such field, so the key cannot collide.
BATCH_KEY = "_batch"
E_TOOL_EXEC_FAILED = "E_TOOL_EXEC_FAILED"

#: Recorded once per hive RECmd did not parse (docs/design/14 14.2節).
W_HIVE_SKIPPED = "W_RECMD_HIVE_SKIPPED"

#: A line RECmd writes under ``--debug``: ``[<timestamp> <level>] <message>``. The
#: timestamp follows the process culture, so only the level and the message are read.
_LOG_LINE = re.compile(r"^\[[^\]]* (?P<level>VRB|DBG|INF|WRN|ERR|FTL)\] (?P<message>.*)$")
_PROCESSING_HIVE = "Processing hive "
#: Logged by RECmd's registry library once it has parsed a hive, and never otherwise.
_HIVE_PARSED = "Hive processing complete!"
#: ``There was an error: <message>``, and from 2026.10 ``There was an error processing <hive>: <message>``.
_HIVE_ERROR = re.compile(r"^There was an error(?: processing .*?)?: ")
#: A directory RECmd could not enumerate is read by ``_known_path_markers``: ``Could not access all files in <dir>``, and from
#: 2026.10 ``Unable to read folder <dir>: <reason>``. The latter may name the directory given to ``-d``
#: rather than the unreadable subdirectory beneath it (ADR-0106).

#: What a hive's section says about why it was not parsed, most specific first
#: (docs/design/14 14.2節). A section matching none of these is ``not_parsed``.
_SKIP_REASONS = (
    ("in_use", re.compile(r"^Could not access .+ because it is in use$")),
    ("not_a_hive", re.compile(r"^Data in byte array is not a Registry hive")),
    ("dirty_no_logs", re.compile(r"^Registry hive is dirty and no transaction logs were found")),
    ("missing", re.compile(r" does not exist\. Skipping$")),
    ("error", _HIVE_ERROR),
)

#: How many of RECmd's own errors a non-zero exit quotes; the rest stay in the log.
_QUOTED_ERRORS = 5

#: .NET writes redirected console output in the console's code page on Windows, which
#: is the OEM code page (cp932 on Japanese Windows) rather than UTF-8 by default.
_CONSOLE_FALLBACK_ENCODING = "oem" if sys.platform == "win32" else "utf-8"

#: Extensions RECmd never treats as hives (its ``ignoreMasks``); a file carrying one is
#: a transaction log or the like, not a hive RECmd failed to find.
_IGNORED_EXTENSIONS = frozenset({".blf", ".csv", ".dll", ".exe", ".ini", ".log", ".log1", ".log2", ".regtrans-ms", ".txt"})


@dataclass(frozen=True, slots=True)
class HiveSkip:
    """Why RECmd did not parse one hive, and the line that says so."""

    reason: str
    detail: str | None = None


def read_recmd_log(
    log_path: Path,
    *,
    hives: Collection[str],
    directories: Collection[str],
) -> tuple[dict[str, HiveSkip | None], list[tuple[str, str]]]:
    """Split one run's log into per-hive outcomes, keyed by the path RECmd printed.

    A hive maps to None when every section of it records ``Hive processing complete!`` and no
    ``There was an error``; the second list holds the directories RECmd could not
    enumerate, each with the line that says so (docs/design/08「RECmdが解析しなかったハイブ」).

    ``hives`` and ``directories`` are the paths, as RECmd prints them, of the files and directories the server
    gave it. A ``Processing hive`` line starts a section, and a directory line counts, only where the text
    after the marker is one of them followed by the end of the line, found in the whole log rather than line
    by line: a key name or a file name can hold a line break, so a line of this form that names no known
    path is only a message (ADR-0242). Of several known paths that fit at one place the longest is taken.
    """
    sections: dict[str, list[list[str]]] = {}
    inaccessible: list[tuple[str, str]] = []
    current: list[str] | None = None
    text = _console_text(log_path) if log_path.exists() else ""
    position = 0
    for marker in _known_path_markers(hives, directories).finditer(text):
        if current is not None:
            current.extend(_messages(text[position : marker.start()]))
        position = marker.end()
        if marker["hive"] is not None:
            current = []
            sections.setdefault(marker["hive"], []).append(current)
        else:
            directory = marker["directory"] if marker["directory"] is not None else marker["folder"]
            inaccessible.append((directory, marker["line"]))
    if current is not None:
        current.extend(_messages(text[position:]))
    return {hive: _all_sections_outcome(parts) for hive, parts in sections.items()}, inaccessible


def _known_path_markers(hives: Collection[str], directories: Collection[str]) -> re.Pattern[str]:
    """The lines that name a path the server gave RECmd, with the path taken whole (longest first) up to the line end."""

    def alternatives(paths: Collection[str]) -> str:
        return "|".join(re.escape(path) for path in sorted(paths, key=len, reverse=True)) or "(?!)"

    level = r"^\[[^\]\r\n]* (?:VRB|DBG|INF|WRN|ERR|FTL)\] "
    end = r"(?=\r?\n|\Z)"
    return re.compile(
        rf"{level}(?:{re.escape(_PROCESSING_HIVE)}(?P<hive>{alternatives(hives)}){end}"
        rf"|(?P<line>Could not access all files in (?P<directory>{alternatives(directories)}){end}"
        rf"|Unable to read folder (?P<folder>{alternatives(directories)}): [^\r\n]*))",
        re.MULTILINE,
    )


def _messages(text: str) -> list[str]:
    matches = (_LOG_LINE.match(line) for line in text.splitlines())
    return [match["message"] for match in matches if match is not None]


def _all_sections_outcome(sections: list[list[str]]) -> HiveSkip | None:
    """A hive is parsed only if each of its sections says so; the first that does not gives the reason."""
    return next((skip for skip in map(_hive_outcome, sections) if skip is not None), None)


def _levelled_lines(log_path: Path) -> list[tuple[str, str]]:
    """The ``(level, message)`` of every levelled line; the rest carry no verdict."""
    if not log_path.exists():
        return []
    matches = (_LOG_LINE.match(line) for line in _console_text(log_path).splitlines())
    return [(match["level"], match["message"]) for match in matches if match is not None]


def _hive_outcome(messages: list[str]) -> HiveSkip | None:
    if _HIVE_PARSED in messages and not any(_HIVE_ERROR.match(message) for message in messages):
        return None
    for reason, pattern in _SKIP_REASONS:
        detail = next((message for message in messages if pattern.search(message)), None)
        if detail is not None:
            return HiveSkip(reason, detail)
    return HiveSkip("not_parsed")


def _console_text(log_path: Path) -> str:
    """RECmd's stdout as text.

    A path with non-ASCII characters in the wrong encoding would never match the hive
    it names, so output that is not UTF-8 is read in the console's code page.
    """
    return decode_console_output(log_path.read_bytes())


def decode_console_output(data: bytes, *, errors: str = "replace") -> str:
    """RECmd's stdout as text: UTF-8, else the console's code page (``errors`` applies to the latter).

    ``errors="strict"`` raises ``UnicodeDecodeError`` for output that is neither, for a caller that must not
    return a value it had to guess at.
    """
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode(_CONSOLE_FALLBACK_ENCODING, errors=errors)


@dataclass(frozen=True, slots=True)
class BatchRun:
    """One batch's invocation: where its rows landed, and RECmd's account of the run."""

    batch: str
    #: None when RECmd wrote no file, which is how it reports "nothing matched".
    output_path: Path | None
    #: RECmd's stdout, run with ``--debug``: which hives it parsed and why others were not.
    log_path: Path
    #: 0, or 1 when RECmd could not open a file or folder but still wrote what it could
    #: (docs/design/08「EZ Toolsの終了コード」).
    exit_code: int = 0
    #: The ConsoleLog this batch's run wrote beside its output, if it wrote one.
    console_log: Path | None = None


def resolve_batch_file(batch_filename: str, *, recmd_path: Path, batch_dir: Path = DEFAULT_RECMD_BATCH_DIR) -> Path:
    """Locate one batch file, preferring the repository's own copies.

    ``batch_dir`` is searched before RECmd's ``BatchExamples/`` so this project can
    ship batches for keys DFIRBatch.reb does not cover: ``BatchExamples/`` lives
    under the gitignored ``tools/`` tree that setup-tools overwrites, so a batch
    placed there would be neither version-controlled nor durable (design ch.5).
    """
    candidates = (batch_dir / batch_filename, recmd_path.parent / "BatchExamples" / batch_filename)
    resolved = next((candidate for candidate in candidates if candidate.is_file()), None)
    if resolved is None:
        searched = ", ".join(str(candidate) for candidate in candidates)
        msg = f"E_BATCH_NOT_FOUND: {batch_filename} not found in any of: {searched}"
        raise FileNotFoundError(msg)
    return resolved


def batch_output_path(output_dir: Path, batch_filename: str) -> Path:
    """Return the raw output file one batch writes.

    Named after the batch so a multi-batch run keeps each batch's rows separately
    reviewable; ``recmd.batches`` rejects duplicate names, so these cannot collide.
    """
    return output_dir / f"{Path(batch_filename).stem}.json"


def batch_log_path(output_dir: Path, batch_filename: str) -> Path:
    """Return where one batch's RECmd stdout is kept, beside its rows."""
    return output_dir / f"{Path(batch_filename).stem}.log"


def run_recmd_on_registry_input(
    *,
    recmd_path: Path,
    registry_input: Path,
    output_dir: Path,
    batch_filenames: Sequence[str] = (DEFAULT_RECMD_BATCH,),
    batch_dir: Path = DEFAULT_RECMD_BATCH_DIR,
) -> list[BatchRun]:
    """Execute RECmd once per batch and report what each one wrote.

    ``--bn`` accepts a single batch, so each entry is a separate run over the same
    hives. A batch whose keys are absent from these hives makes RECmd exit 0 without
    writing anything at all; that is reported rather than raised, because a narrowly
    scoped batch finding nothing is a normal outcome (design ch.5).

    ``registry_input`` is either one hive or a directory of them; the switch is picked
    from what the path is rather than from the declared artifact type, which nothing
    validates at registration time (design ch.8).

    ``--debug`` makes RECmd log which hives it finished parsing, and its stdout is kept
    as ``<batch>.log``; ``--dedupe`` is not passed, so every copy of a hive is parsed
    under its own path (docs/design/08「RECmdが解析しなかったハイブ」, ADR-0034).
    """
    require_tool(recmd_path, "recmd")
    require_input_path(registry_input, "registry_input")
    input_switch = "-f" if registry_input.is_file() else "-d"
    output_dir.mkdir(parents=True, exist_ok=True)

    runs: list[BatchRun] = []
    for batch_filename in batch_filenames:
        batch_file = resolve_batch_file(batch_filename, recmd_path=recmd_path, batch_dir=batch_dir)
        output_path = batch_output_path(output_dir, batch_filename)
        log_path = batch_log_path(output_dir, batch_filename)
        logs_before = console_logs(output_dir)
        exit_code = _run_recmd(
            [
                str(recmd_path),
                input_switch,
                str(registry_input),
                "--bn",
                str(batch_file),
                "--json",
                str(output_dir),
                "--jsonf",
                output_path.name,
                "--debug",
                *EZ_TOOLS_DATETIME_ARGS,
            ],
            log_path=log_path,
        )
        runs.append(
            BatchRun(
                batch=batch_filename,
                output_path=output_path if output_path.exists() else None,
                log_path=log_path,
                exit_code=exit_code,
                console_log=console_log_written(output_dir, logs_before),
            ),
        )
    return runs


def _run_recmd(command: list[str], *, log_path: Path) -> int:
    """Run RECmd with its stdout streamed to ``log_path``, and return its exit code (0, or 1 for a partial result).

    RECmd reports its errors on stdout, so any other exit would otherwise carry only
    the empty stderr; the failure names the log and quotes its errors instead. A failed
    task lists no raw output, so the message is the only way to reach the log.
    """
    try:
        return run_tool_to_file_with_exit_code(command, tool_name="recmd", stdout_path=log_path, accepted_exit_codes=PARTIAL_EXIT_CODES).returncode
    except RuntimeError as exc:
        if not str(exc).startswith(E_TOOL_EXEC_FAILED):
            raise
        errors = list(dict.fromkeys(message for level, message in _levelled_lines(log_path) if level in {"ERR", "FTL"}))
        quoted = "" if not errors else f" ({' | '.join(errors[:_QUOTED_ERRORS])})"
        msg = f"{exc}; RECmd log: {log_path}{quoted}"
        raise RuntimeError(msg) from exc


def unparsed_hives(
    runs: Sequence[BatchRun],
    registry_input: Path,
    *,
    reported_dirty: Sequence[Path] = (),
    linked_hives: Mapping[str, Path] | None = None,
) -> dict[str, HiveSkip]:
    """Return every hive (or directory) RECmd did not parse, keyed by its name in the artifact.

    Hives are matched by path, never by where they appear in the log: RECmd enumerates
    in parallel and its order changes between runs. A hive skipped by several batches
    keeps the first batch's reason. ``reported_dirty`` are the hives the header
    pre-check already reported, whose abort is not recorded again (docs/design/14 14.2節).
    ``linked_hives`` maps the path RECmd was handed for a single hive to the hive it stands for
    (``hive_state.tool_input``); the log names that path, the artifact holds the hive.
    """
    originals = linked_hives or {}
    skipped: dict[Path, HiveSkip] = {}
    seen: set[Path] = set()
    found = list(iter_hives(registry_input))
    hives = {printed for file in _input_files(registry_input) for printed in _printed_forms(file)} | set(originals)
    directories = {printed for directory in _directories(registry_input) for printed in _printed_forms(directory)}
    for run in runs:
        outcomes, inaccessible = read_recmd_log(run.log_path, hives=hives, directories=directories)
        for printed, outcome in outcomes.items():
            hive = originals.get(printed) or Path(printed)
            seen.add(hive)
            if outcome is None or hive in skipped:
                continue
            if outcome.reason == "dirty_no_logs" and hive in reported_dirty:
                continue
            skipped[hive] = outcome
        for directory, message in inaccessible:
            skipped.setdefault(Path(directory), HiveSkip("inaccessible", message))
    for hive in found:
        if hive not in seen and hive.suffix.lower() not in _IGNORED_EXTENSIONS:
            skipped.setdefault(hive, HiveSkip("not_found"))
    return {display_name(path, registry_input): skip for path, skip in skipped.items()}


def _printed_forms(path: Path) -> set[str]:
    """How RECmd may print ``path``: as written, and with the other kind of separator (Windows takes both)."""
    text = str(path)
    return {text, text.replace("\\", "/"), text.replace("/", "\\")} if sys.platform == "win32" else {text}


def _input_files(registry_input: Path) -> list[Path]:
    """Every file RECmd may examine under the input, hive or not: it also names files it then finds are no hive."""
    if registry_input.is_file():
        return [registry_input]
    return sorted(entry for entry in registry_input.rglob("*") if entry.is_file()) if registry_input.is_dir() else []


def _directories(registry_input: Path) -> list[Path]:
    """The input directory and every directory under it, which RECmd's directory messages may name."""
    if not registry_input.is_dir():
        return []
    return [registry_input, *sorted(entry for entry in registry_input.rglob("*") if entry.is_dir())]


class _PluginLineReader:
    """The lines of one plugin detail file, handed out one at a time and in order.

    A ``(plugin)`` row takes the next line of its plugin file, so a file is read forward once. Keeping the
    open file here rather than every line of it keeps the memory to the number of files in use, however long
    they are. Blank lines are skipped and each line is stripped, as when the lines were all read first. The
    file is read as bytes and each line decoded on its own, so a line that is not UTF-8 ends the lines the file
    gives at that line (the rows after it use ``ValueData``) and the lines before it are still used. A file that
    cannot be opened gives no lines at all.
    """

    _BOM = b"\xef\xbb\xbf"

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lines: Iterator[bytes] | None = None
        self._handle: IO[bytes] | None = None
        self._first = True
        self._finished = False

    def next_line(self) -> str | None:
        """The next non-blank line, or None when there are no more (or the file cannot be read)."""
        if self._finished:
            return None
        try:
            if self._lines is None:
                self._handle = self._path.open("rb")
                self._lines = iter(self._handle)
            for raw in self._lines:
                if self._first:
                    # The optional BOM RECmd writes in a plugin file.
                    raw = raw.removeprefix(self._BOM)  # noqa: PLW2901
                    self._first = False
                text = raw.decode("utf-8").strip()
                if text:
                    return text
        except (OSError, UnicodeDecodeError):
            pass
        self.close()
        return None

    def close(self) -> None:
        self._finished = True
        if self._handle is not None:
            self._handle.close()
            self._handle = None


@dataclass(slots=True)
class _PluginMismatch:
    """The rows of one plugin file whose paired line named another key: how many, and the first one's ``KeyPath``."""

    name: str
    first_key_path: str
    count: int = 0


def _names_key_or_subkey(batch_key_path: str, key_path: str) -> bool:
    """Whether a plugin line's ``BatchKeyPath`` is the row's ``KeyPath`` or a key below it, ignoring case."""
    batch, key = batch_key_path.casefold(), key_path.casefold()
    return batch == key or batch.startswith(f"{key}\\")


#: The version number in what ``RECmd --version`` prints; the ad-hoc query reads the same text the same way (``mcp/adhoc_registry.py``).
RECMD_VERSION = re.compile(r"\d+(?:\.\d+){1,3}")


class RECmdRunner(ChildTableRunner):
    """Runner for transforming RECmd DFIRBatch.reb JSON output into registry_entries records (pattern B: a row, and a child per time it carries)."""

    tool_version_args = ("--version",)
    supported_artifact_types = (ArtifactType.REGISTRY_HIVE, ArtifactType.REGISTRY_DIR)
    merge_operation = "recmd merge"
    #: 3: a plugin line that names another key than its row is not used (ADR-0140).
    #: 4: registry_entries is pattern B, with the key's last write and the plugins' declared times as child rows (ADR-0187).
    #: 5: a row has ``main_name``, the declared field of its plugin's output that names what it is about (ADR-0250).
    #: 6: the persistence batch is run by default, so that completed tasks run again (ADR-0293).
    #: 7: the persistence batch reads the Office locations too.
    runner_version = 7

    @classmethod
    def parse_tool_version(cls, output: str) -> str | None:
        """The version number RECmd printed, else its first line (the text the ad-hoc query reads too)."""
        match = RECMD_VERSION.search(output)
        return match.group(0) if match else super().parse_tool_version(output)

    @classmethod
    def current_rules_digest(cls, *, tool_path: Path, runner_config: RunnerConfig | None) -> str | None:
        """SHA-256 over the configured batch files' content, in configuration order (docs/design/08「外部ルールのダイジェスト」).

        Resolved the same way the run itself resolves them (``resolve_batch_file``), so this reflects the
        project's own ``config/recmd_batches/`` copies ahead of RECmd's own ``BatchExamples/``. ``None`` when
        any configured batch cannot be resolved.
        """
        recmd_options = runner_config.recmd if runner_config is not None else None
        batch_filenames = recmd_options.batches if recmd_options is not None else [DEFAULT_RECMD_BATCH]
        digest = hashlib.sha256()
        try:
            for batch_filename in batch_filenames:
                resolved = resolve_batch_file(batch_filename, recmd_path=tool_path)
                digest.update(resolved.name.encode("utf-8"))
                digest.update(b"\x00")
                digest.update(resolved.read_bytes())
        except (FileNotFoundError, OSError):
            return None
        return digest.hexdigest()

    def read_recmd_events(self, recmd_output_path: Path, invalid_lines: list[int]) -> Iterator[dict[str, Any]]:
        """Stream RECmd's events from its JSON file (lines or an array), one at a time.

        RECmd interleaves non-JSON diagnostics into its output, so a line that fails to
        parse cannot fail the whole run. It also cannot be told apart from a truncated
        evidence row, so the line numbers are appended to ``invalid_lines`` instead of
        discarded: the caller turns them into a warning (docs/design/14 14.2). The list is
        complete once the iterator is exhausted.

        The file is read as ``utf-8-sig`` because RECmd writes a UTF-8 BOM, and U+FEFF is
        not whitespace: it stays attached to the first line, whose parse then fails and
        -- because a skipped line cannot tell a BOM from a diagnostic -- is skipped. The
        first record of every run was being dropped silently.
        """
        return iter_json_objects_from_file(recmd_output_path, invalid_lines=invalid_lines)

    def _merge_value_data(
        self,
        event: dict[str, Any],
        plugin_readers: dict[str, _PluginLineReader] | None = None,
        plugin_mismatches: dict[str, _PluginMismatch] | None = None,
    ) -> tuple[dict[str, Any], str | None]:
        """Merge ValueData fields and plugin details into a single details dict, with the name of the plugin file the details came from (else ``None``).

        When the event is plugin-backed ("(plugin)" ValueType with a non-empty
        PluginDetailFile), return ONLY the plugin file content (excluding
        BatchKeyPath/BatchValueName).  Otherwise, fall back to
        ValueData/ValueData2/ValueData3 fields.  ValueName is not part of the
        condition: it is "Multiple" for some plugins only, and every "(plugin)"
        row consumes one plugin-file line regardless of its ValueName.

        A ``(plugin)`` row takes the next line of its plugin file: rows arrive in the order RECmd wrote them, which is the order
        it wrote the file's lines in. A line whose non-empty ``BatchKeyPath`` is neither the row's ``KeyPath`` nor a key below
        it belongs to another row: its values are not used, the mismatch is counted in ``plugin_mismatches``, and the line stays
        consumed so the rows after it pair as before (docs/design/10-normalized-schema.md「registry_entries」, ADR-0140).
        """
        # Check if plugin detail should be used
        plugin_detail_file = event.get("PluginDetailFile")
        value_type = str(event.get("ValueType") or "")

        if value_type == "(plugin)" and plugin_detail_file:
            readers = plugin_readers if plugin_readers is not None else {}
            # As RECmd reported it: relative to the directory RECmd ran in (the process's own) when ``--json`` was relative, absolute otherwise.
            plugin_path = Path(plugin_detail_file)
            plugin_key = str(plugin_path)
            if plugin_key not in readers:
                readers[plugin_key] = _PluginLineReader(plugin_path)
            # The row consumes the next line whatever it holds; a line that is not an object, or
            # no line left (or the file unreadable from here on), falls through to ValueData.
            line = readers[plugin_key].next_line()
            if line is not None:
                try:
                    parsed = json.loads(line)
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, dict):
                    batch_key_path = parsed.get("BatchKeyPath")
                    key_path = str(event.get("KeyPath") or "")
                    if isinstance(batch_key_path, str) and batch_key_path and not _names_key_or_subkey(batch_key_path, key_path):
                        if plugin_mismatches is not None:
                            mismatch = plugin_mismatches.setdefault(plugin_key, _PluginMismatch(plugin_path.name, key_path))
                            mismatch.count += 1
                    else:
                        # Remove schema-excluded fields from plugin detail
                        parsed.pop("BatchKeyPath", None)
                        parsed.pop("BatchValueName", None)
                        return parsed, plugin_path.name

        # Fallback: merge ValueData/ValueData2/ValueData3 fields
        details_dict: dict[str, Any] = {}
        for key in ("ValueData", "ValueData2", "ValueData3"):
            value = event.get(key)
            if value is not None:
                details_dict[key] = str(value)
        return details_dict, None

    def _enrich_details(self, details_dict: dict[str, Any], event: dict[str, Any]) -> str:
        """Add the map's name and the recursive flag, then serialize to JSON."""
        details_dict["map_name"] = event.get("Category", "unknown")
        recursive = event.get("Recursive")
        if recursive is not None:
            details_dict["Recursive"] = bool(recursive)

        return json.dumps(details_dict, ensure_ascii=False, separators=(",", ":"))

    def _build_entry(  # noqa: PLR0913, PLR0917
        self,
        event: dict[str, Any],
        context: RunContext,
        plugin_readers: dict[str, _PluginLineReader] | None = None,
        category_map: dict[str, str] | None = None,
        unknown_category_counts: dict[str, int] | None = None,
        plugin_mismatches: dict[str, _PluginMismatch] | None = None,
    ) -> dict[str, Any]:
        """Build a single normalized registry_entries record from a RECmd event row.

        A row whose ``LastWriteTimestamp`` is absent or unreadable keeps its record with
        a null ``timestamp``: the key path, value name and data are the evidence, and
        dropping the whole row over one column makes a damaged hive indistinguishable
        from a clean one (docs/design/14 14.2). The caller counts those rows.
        """
        raw_timestamp = event.get("LastWriteTimestamp")
        raw_timestamp_text = "" if raw_timestamp is None else str(raw_timestamp)
        timestamp = _normalize_to_iso_z(raw_timestamp_text) if raw_timestamp_text.strip() else None

        # Extract scalar fields
        hive_path = str(event.get("HivePath") or "")
        hive_type = str(event.get("HiveType") or "")
        raw_category = str(event.get("Category") or "")
        if not raw_category:
            category = "unknown"
        elif category_map is None:
            category = raw_category
        elif raw_category in category_map:
            category = category_map[raw_category]
        else:
            # recmd.maps is configured but doesn't cover this RECmd category:
            # store the fixed "unknown" sentinel and let the caller record a warning
            # (see the recmd.maps category rules in docs/design/05-configuration.md).
            category = "unknown"
            if unknown_category_counts is not None:
                unknown_category_counts[raw_category] = unknown_category_counts.get(raw_category, 0) + 1
        sub_category = str(event.get("Description") or "")
        key_path = str(event.get("KeyPath") or "")
        raw_value_name = event.get("ValueName")
        # NULL means RECmd could not read the name; the empty string still means there was no ValueName.
        value_name = None if raw_value_name == UNREADABLE_VALUE_NAME else str(raw_value_name or "")
        comment = event.get("Comment")
        if comment and isinstance(comment, str) and not comment.strip():
            comment = None

        # Build details via helper methods
        details_dict, plugin_file = self._merge_value_data(event, plugin_readers=plugin_readers, plugin_mismatches=plugin_mismatches)
        # Each time the row carries is a child: the key's last write, then the times the plugin's file writes that are declared as times.
        events: list[tuple[None, str, str]] = [] if timestamp is None else [(None, timestamp, KEY_LAST_WRITE)]
        batch_stem = Path(str(event.get(BATCH_KEY) or "")).stem
        for field_name, time_kind in declared_time_fields(plugin_of(plugin_file, batch_stem) if plugin_file else None):
            if (instant := utc_instant(details_dict.get(field_name))) is not None:
                events.append((None, instant[0], time_kind))
        if timestamp is None:
            # Whatever RECmd wrote is kept verbatim so the column is still reviewable,
            # even when it could not be read as a datetime.
            details_dict["LastWriteTimestamp"] = raw_timestamp_text
        details_json = self._enrich_details(details_dict, event)

        return {
            "_source": self.source_name,
            "_artifact_id": context.artifact_id,
            "_host_id": context.host_id,
            "events": events,
            "hive_path": hive_path,
            # The batch the row's output file belongs to; null for an event that does not say, never guessed (10.3).
            "batch": event.get(BATCH_KEY) or None,
            "hive_type": hive_type,
            "category": category,
            "sub_category": sub_category,
            "key_path": key_path,
            "value_name": value_name,
            "value_type": None if event.get("ValueType") is None else str(event["ValueType"]),
            "is_deleted": safe_bool_int(event.get("Deleted")),
            "comment": comment,
            # What the plugin's output names, copied as written (ADR-0250); the details keep every other value.
            "main_name": main_name_of(plugin_name_of(plugin_file, batch_stem) if plugin_file else None, details_dict),
            "details": details_json,
        }

    def build_registry_entries_records(
        self,
        events: Iterable[dict[str, Any]],
        context: RunContext,
    ) -> Iterator[dict[str, Any]]:
        """Yield normalized registry_entries records from RECmd's events, one at a time.

        ``events`` may be a generator. Rows are taken in the order RECmd wrote them, because a
        ``(plugin)`` row takes the next line of its plugin file. What a run adds up (rows with an
        unknown category, an unreadable timestamp or value name) is reported as warnings when the
        last event is done, which is before the merge reports its own
        (docs/design/08-runner-contract.md「ツール出力の逐次処理とメモリ」).
        """
        plugin_readers: dict[str, _PluginLineReader] = {}
        # How many rows each hive has written to each batch's output so far, whether or not the configuration keeps them.
        rows_seen: dict[tuple[str | None, str], int] = {}
        # None (no config wired at all) leaves RECmd's raw categories untouched; a
        # configured block replaces anything its maps do not cover with "unknown".
        recmd_options = context.runner_config.recmd if context.runner_config is not None else None
        category_map = recmd_options.category_map if recmd_options is not None else None
        include_categories = recmd_options.included_categories if recmd_options is not None else None
        unknown_category_counts: dict[str, int] = {}
        plugin_mismatches: dict[str, _PluginMismatch] = {}
        unparsed_timestamps = 0
        unreadable_value_names = 0
        try:
            for event in events:
                record = self._build_entry(
                    event,
                    context,
                    plugin_readers=plugin_readers,
                    category_map=category_map,
                    unknown_category_counts=unknown_category_counts,
                    plugin_mismatches=plugin_mismatches,
                )
                # The position among the rows this hive wrote to this batch's output, counted before the category filter:
                # the order within one hive is stable where the interleaving of hives is not (ADR-0035, ADR-0138).
                place = (record["batch"], str(event.get("HivePath") or ""))
                record["row_index"] = rows_seen.get(place, 0)
                rows_seen[place] = record["row_index"] + 1
                # "unknown" is always kept regardless of include_categories so unmapped
                # RECmd categories stay visible (see docs/design/05-configuration.md).
                if include_categories is not None and record["category"] != "unknown" and record["category"] not in include_categories:
                    continue
                # Counted after the category filter: a record the configuration excludes is
                # not in the store, so reporting its timestamp would point at nothing.
                if not any(kind == KEY_LAST_WRITE for _, _, kind in record["events"]):
                    unparsed_timestamps += 1
                if record["value_name"] is None:
                    unreadable_value_names += 1
                yield record
        finally:
            for reader in plugin_readers.values():
                reader.close()

        for name, count in sorted(unknown_category_counts.items()):
            context.warnings.append(
                f"W_RECMD_UNKNOWN_CATEGORY: capability={context.capability} source={self.source_name} name={name} count={count}",
            )

        for mismatch in sorted(plugin_mismatches.values(), key=lambda item: item.name):
            context.warnings.append(
                f"{W_PLUGIN_LINE_MISMATCH}: capability={context.capability} source={self.source_name} name={mismatch.name} "
                f"count={mismatch.count} first={mismatch.first_key_path}",
            )

        if unreadable_value_names:
            context.warnings.append(
                f"{W_VALUE_NAME_UNREADABLE}: capability={context.capability} source={self.source_name} count={unreadable_value_names}",
            )

        if unparsed_timestamps:
            context.warnings.append(
                f"{W_TIMESTAMP_UNPARSED}: capability={context.capability} source={self.source_name} count={unparsed_timestamps}",
            )

    def _iter_batch_events(
        self,
        runs: Sequence[BatchRun],
        linked_hives: Mapping[str, Path],
        context: RunContext,
        registry_input: Path,
    ) -> Iterator[dict[str, Any]]:
        """Yield the events of every batch's output in turn, one at a time, with the warnings each batch earns.

        A batch that wrote nothing, and a batch's lines that were not JSON, are reported when that batch is
        done, so the warnings come in batch order and before any the records earn.
        """
        for run in runs:
            if run.output_path is None:
                context.warnings.append(f"{W_BATCH_NO_RESULTS}: {run.batch} matched no key in {registry_input} (RECmd log: {run.log_path})")
                continue
            invalid_lines: list[int] = []
            for event in self.read_recmd_events(run.output_path, invalid_lines):
                # Each batch writes its own file, so the file says which batch a row came from.
                event[BATCH_KEY] = run.batch
                original = linked_hives.get(str(event.get("HivePath") or ""))
                if original is not None:
                    event["HivePath"] = str(original)
                yield event
            if invalid_lines:
                context.warnings.append(
                    f"{W_INVALID_JSON_LINE}: capability={context.capability} source={self.source_name} "
                    f"name={run.batch} count={len(invalid_lines)} first_line={invalid_lines[0]}",
                )

    def run_from_registry_input(self, context: RunContext, *, recmd_path: Path, registry_input: Path) -> Path:
        """Execute every configured batch against one hive or a directory of them."""
        require_input_path(registry_input, "registry_input")
        # RECmd logs each hive by its full path however it was named, and the log is matched against what it was given.
        # resolve(), not a lexical abspath: ".." after a link must still name the directory that was checked. A single
        # hive needs neither: it is handed over under the absolute path of a temporary directory (``tool_input``).
        if registry_input.is_dir():
            registry_input = registry_input.resolve()
        # RECmd aborts a dirty hive whose transaction logs are absent, per hive. A directory
        # where only some hives are affected still yields the
        # rest, so this warns and continues unless nothing is left (docs/design/14 14.2節).
        reported_dirty = require_parsable_hives(registry_input, warnings=context.warnings)

        raw_dir = self.raw_dir(context, "recmd")
        recmd_options = context.runner_config.recmd if context.runner_config is not None else None
        batch_filenames = recmd_options.batches if recmd_options is not None else [DEFAULT_RECMD_BATCH]

        # A directory is handed over as it is; a single hive goes alone into a directory of its own
        # (ADR-0043), and the rows then name the hive as the artifact holds it.
        with tool_input(registry_input) as (tool_registry_input, linked_hives):
            runs = run_recmd_on_registry_input(
                recmd_path=recmd_path,
                registry_input=tool_registry_input,
                output_dir=raw_dir,
                batch_filenames=batch_filenames,
            )

        skipped = unparsed_hives(runs, registry_input, reported_dirty=reported_dirty, linked_hives=linked_hives)
        for name, skip in sorted(skipped.items()):
            detail = "" if skip.detail is None else f" detail={skip.detail}"
            context.warnings.append(
                f"{W_HIVE_SKIPPED}: capability={context.capability} source={self.source_name} name={name} reason={skip.reason}{detail}",
            )

        # Exit code 1 is RECmd's own verdict that something could not be read, kept whether or not
        # that batch wrote rows (a batch matching no key writes none).
        for run in runs:
            record_incomplete(context, source=self.source_name, returncode=run.exit_code, console_log=run.console_log, batch=run.batch)

        if not any(run.output_path is not None for run in runs):
            # Every batch came back empty. One narrow batch finding nothing is normal;
            # all of them finding nothing means RECmd did not read these hives, and
            # completing with zero rows would be indistinguishable from a clean host.
            # A failed task keeps no warnings, so the hives RECmd did not parse go here.
            hives = "; ".join(f"{name}: {skip.reason}" for name, skip in sorted(skipped.items())) or "none"
            logs = ", ".join(str(run.log_path) for run in runs)
            msg = f"E_TOOL_OUTPUT_MISSING: recmd wrote no output for any batch in {raw_dir} (hives not parsed: {hives}; RECmd logs: {logs})"
            raise FileNotFoundError(msg)

        events = self._iter_batch_events(runs, linked_hives, context, registry_input)
        # The rows name the hive as the tool printed it (the original, after the temporary-directory remap). The artifact is
        # the directory, or the single hive itself: a file beside it is not part of the artifact.
        source_files = SourceFiles(registry_input)
        incoming = source_files.relocate(self.build_registry_entries_records(events=events, context=context), column="hive_path")
        db_path = self._merge_and_export(context=context, incoming=incoming)
        if warning := source_files.warning(capability=context.capability, source=self.source_name):
            context.warnings.append(warning)
        return db_path

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        return self.run_from_registry_input(context=context, recmd_path=tool_path, registry_input=artifact_path)
