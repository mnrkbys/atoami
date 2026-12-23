# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Prefetch-related runners."""

from __future__ import annotations

import json
import re
from pathlib import Path, PureWindowsPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from atoami.runners.base import ChildTableRunner, RunContext
from atoami.runners.common import _normalize_to_iso_z, iter_json_objects_from_file, safe_int
from atoami.runners.ez_tools import PARTIAL_EXIT_CODES, console_log_written, console_logs, record_incomplete, tool_errors
from atoami.runners.regional_format import EZ_TOOLS_DATETIME_ARGS
from atoami.runners.source_files import SourceFiles
from atoami.runners.tool_exec import require_input_dir, require_tool, require_tool_output, run_tool
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Iterable, Iterator


#: Recorded when PECmd reports an error on stdout: a Prefetch file it could not open or parse
#: (a zero-length one included), or output it could not write. Those files are missing from the
#: JSON (docs/design/14 14.2, the PECmd runner warning codes). The lines have LECmd's form.
W_TOOL_ERROR = "W_PECMD_ERROR"

#: "Error opening <file>. Message: <message>", one per Prefetch file PECmd could not read.
_FILE_VERBS = ("opening",)
#: How many distinct errors a run with no output at all quotes in its failure.
_QUOTED_ERRORS = 5

# Minimum number of candidates to consider ambiguous (design doc 10-normalized-schema.md)
_PATH_MATCH_AMBIGUOUS_THRESHOLD = 2

#: PECmd writes one numbered field group per referenced volume: Volume0Serial,
#: Volume0Name, Volume0Created, Volume1Serial, ...  The groups are read off the keys
#: rather than counted up from zero, so a gap in the numbering cannot truncate the list.
_VOLUME_SERIAL_KEY = re.compile(r"^Volume(\d+)Serial$")


#: PECmd writes ``PreviousRun0`` to ``PreviousRun6`` after ``LastRun``: a Prefetch file records eight run times.
_PREVIOUS_RUN_COUNT = 7


def _volume_references(source: dict[str, Any]) -> list[dict[str, object]]:
    """Return every volume the Prefetch file references, in PECmd's own order.

    The first entry is not the volume the executable ran from, nor necessarily the
    collected one, so callers correlate against all of them
    (docs/design/10-normalized-schema.md「参照ボリューム」, ADR-0018).
    """
    indexes = sorted(int(match.group(1)) for key in source if (match := _VOLUME_SERIAL_KEY.match(key)))

    volumes: list[dict[str, object]] = []
    for index in indexes:
        serial = str(source.get(f"Volume{index}Serial") or "")
        name = str(source.get(f"Volume{index}Name") or "")
        if not serial and not name:
            continue
        volumes.append(
            {
                "serial": serial,
                "name": name,
                "created": _normalize_to_iso_z(source.get(f"Volume{index}Created")),
            },
        )
    return volumes


#: PECmd joins the entries of FilesLoaded and Directories with ", ". Every entry is a path
#: that starts at a device name with a backslash (``\VOLUME{...}\`` from Windows 10 on,
#: ``\DEVICE\HARDDISKVOLUME1\`` before), so only a ", " followed by a backslash separates
#: two entries; a comma inside a name, with a space or without, does not
#: (docs/design/10-normalized-schema.md「prefetch_execution」).
_LOADED_PATH_SEPARATOR = re.compile(r", (?=\\)")


def _split_loaded_paths(value: object) -> list[str]:
    if not isinstance(value, str):
        return []
    return [item for item in _LOADED_PATH_SEPARATOR.split(value) if item]


def _is_executable_extension(filename: str) -> bool:
    """Return True if the filename has an executable extension."""
    return PureWindowsPath(filename).suffix.lower() in {".exe", ".scr", ".com"}


#: PECmd names the version-17 format with this string, which is the only one whose hash
#: algorithm differs (docs/design/10-normalized-schema.md「パスのハッシュによる確認」).
#: It matches scca's ``_VERSION_NAMES`` for version 17; scca imports from here, so this
#: module does not import from scca.
_XP_VERSION_NAME = "Windows XP or Windows Server 2003"

#: Windows 10+ records ``\VOLUME{...}`` device names; the hash Windows used was over
#: ``\DEVICE\HARDDISKVOLUME<n>`` with ``n`` from 1 to 255, and the number is not kept
#: (docs/design/10-normalized-schema.md「パスのハッシュによる確認」, ADR-0113).
_VOLUME_PREFIX = "\\VOLUME{"
_DEVICE_PREFIX = "\\DEVICE\\HARDDISKVOLUME"
_MAX_VOLUME_NUMBER = 255

#: PECmd's vocabulary for the format versions, so both runners pick the hash algorithm
#: from a name alone: the XP string means version 17, every other name means 23 or later.
_XP_FORMAT_VERSION = 17
_VISTA_FORMAT_VERSION = 23

#: The 32-bit accumulator above this value reads as negative, and the XP hash negates it.
_XP_NEGATION_THRESHOLD = 0x80000000

#: The path is hashed as it was recorded, with only ASCII ``a``-``z`` folded to ``A``-``Z``.
#: Windows already upper-cased what it wrote (none of the reference image's 47,136
#: recorded paths has a lower-case letter outside the volume GUID), so no case table is
#: consulted -- not Python's, whose Unicode version moves with the runtime, and not
#: .NET's, which the review found disagrees for characters such as ``U+0264``. A stray
#: lower-case non-ASCII letter left in a record only makes the hash not match
#: (docs/design/10-normalized-schema.md「パスのハッシュによる確認」).
_ASCII_LOWER_TO_UPPER = str.maketrans("abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ")


def _hashed_utf16(path: str) -> bytes:
    """The path as it reaches the hash: its recorded characters in UTF-16LE, ASCII letters upper-cased."""
    return path.translate(_ASCII_LOWER_TO_UPPER).encode("utf-16-le")


def _parse_pf_hash(value: object) -> int | None:
    """The recorded ``Hash`` -- PECmd's upper-case hex without padding -- as an int; None if absent."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return int(text, 16)
    except ValueError:
        return None


def _prefetch_path_hash(path: str, *, format_version: int) -> int:
    """The hash Windows puts in the file name and header of a version-``format_version`` prefetch.

    Windows hashes the executable's upper-case NT device path, the bytes of its UTF-16LE
    encoding (low byte then high byte) folded into one 32-bit unsigned value that wraps
    around on overflow. Version 17 folds the result into ``mod 1000000007``; versions 23
    and later keep the accumulator as it is
    (docs/design/10-normalized-schema.md「パスのハッシュによる確認」).
    """
    accumulator = 0 if format_version == _XP_FORMAT_VERSION else 314159
    for byte in _hashed_utf16(path):
        accumulator = (accumulator * 37 + byte) & 0xFFFFFFFF
    if format_version == _XP_FORMAT_VERSION:
        accumulator = (accumulator * 314159269) & 0xFFFFFFFF
        if accumulator > _XP_NEGATION_THRESHOLD:
            accumulator = (0 - accumulator) & 0xFFFFFFFF
        return accumulator % 1000000007
    return accumulator


def _candidate_hash_paths(path: str) -> Iterator[str]:
    r"""Yield every path Windows could have hashed for ``path``.

    The path itself (versions before 10 recorded the device path), and for a
    ``\VOLUME{...}`` path also the same path under every ``\DEVICE\HARDDISKVOLUME<n>``
    with ``n`` from 1 to 255, since the number the hash was made over is not recorded.
    """
    yield path
    if not path.upper().startswith(_VOLUME_PREFIX):
        return
    name_end = path.find("}")
    if name_end < 0 or name_end + 1 >= len(path):
        return
    rest = path[name_end + 1 :]
    for number in range(1, _MAX_VOLUME_NUMBER + 1):
        yield f"{_DEVICE_PREFIX}{number}{rest}"


def _hashes_candidate(candidate: str, *, pf_hash: int, format_version: int) -> bool:
    """Whether the recorded ``pf_hash`` is the hash of any path Windows could have used."""
    return any(_prefetch_path_hash(path, format_version=format_version) == pf_hash for path in _candidate_hash_paths(candidate))


def _find_prefetch_matches(  # noqa: C901
    *,
    executable_name: str,
    files_loaded: list[str],
    pf_hash: int | None,
    format_version: int,
) -> tuple[str | None, bool | None, list[str]]:
    """Return (detected_full_path_or_none, full_path_validated_or_none, path_match_candidates).

    Candidate selection -- the executable extensions, the name equality, the prefix for a
    name cut at the 30-character limit -- is unchanged; the hash then decides among the
    candidates (docs/design/10-normalized-schema.md「パスのハッシュによる確認」). The third
    element lists every candidate only when there are two or more, so callers keep storing
    it under the same rule as before; a missing ``pf_hash`` matches nothing.
    """
    target_name = executable_name.strip().lower()
    if not target_name:
        return (None, None, [])

    # FilesLoaded holds Windows paths whatever the analysis host is: a POSIX Path would
    # not split them at the backslashes and would compare the whole path as the name.
    exact_matches = []
    for loaded in files_loaded:
        candidate = PureWindowsPath(loaded).name.lower()
        if candidate == target_name and loaded not in exact_matches:
            exact_matches.append(loaded)

    candidates = exact_matches
    if not candidates:
        prefix_matches = []
        for loaded in files_loaded:
            candidate = PureWindowsPath(loaded).name.lower()
            if not _is_executable_extension(loaded):
                continue
            if candidate.startswith(target_name) and loaded not in prefix_matches:
                prefix_matches.append(loaded)
        candidates = prefix_matches

    if not candidates:
        return (None, None, [])

    if pf_hash is None:
        matches = []
    else:
        matches = [candidate for candidate in candidates if _hashes_candidate(candidate, pf_hash=pf_hash, format_version=format_version)]

    if len(candidates) == 1:
        return (candidates[0], bool(matches), [])
    if len(matches) == 1:
        return (matches[0], True, sorted(candidates))
    return (None, None, sorted(candidates))


def run_pecmd_on_prefetch_dir(*, pecmd_path: Path, prefetch_dir: Path, output_path: Path) -> subprocess.CompletedProcess[str]:
    """Execute PECmd against a prefetch directory, which writes its JSON to ``output_path``.

    Exit code 1 (a file or folder it could not open) is accepted, as the rest of the files are
    still written; whether there is output is the caller's to judge (docs/design/08「EZ Toolsの終了コード」).
    """
    require_tool(pecmd_path, "pecmd")
    require_input_dir(prefetch_dir, "prefetch_dir")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    return run_tool(
        [
            str(pecmd_path),
            "-d",
            str(prefetch_dir),
            "--json",
            str(output_path.parent),
            "--jsonf",
            output_path.name,
            *EZ_TOOLS_DATETIME_ARGS,
        ],
        tool_name="pecmd",
        accepted_exit_codes=PARTIAL_EXIT_CODES,
        keep_line_ends=True,
    )


class PECmdRunner(ChildTableRunner):
    """Runner for transforming PECmd output into prefetch_execution records."""

    tool_version_args = ("--version",)
    supported_artifact_types = (ArtifactType.PREFETCH_DIR,)
    pending_artifact_types = MappingProxyType({ArtifactType.DISK_IMAGE: "disk_image support is not implemented yet"})
    merge_operation = "pecmd merge"
    runner_version = 6

    def read_pecmd_records(self, pecmd_output_path: Path) -> Iterator[dict[str, Any]]:
        """Stream PECmd's JSON output one object at a time."""
        return iter_json_objects_from_file(pecmd_output_path)

    def _prefetch_record(self, source: dict[str, Any], context: RunContext) -> dict[str, object]:
        executable_name = str(source.get("ExecutableName", ""))
        files_loaded = _split_loaded_paths(source.get("FilesLoaded"))
        source_filename = str(source.get("SourceFilename", ""))
        # PreviousRun<N> keeps its field number as ``time_kind`` whatever the empty ones before it, and a time equal to
        # another one is its own event (docs/design/10-normalized-schema.md「prefetch_execution」, ADR-0133).
        execution_timestamps: list[tuple[str, str]] = []
        for time_kind, field in [
            ("last_run", "LastRun"),
            *((f"previous_run_{index}", f"PreviousRun{index}") for index in range(_PREVIOUS_RUN_COUNT)),
        ]:
            timestamp = _normalize_to_iso_z(source.get(field))
            if timestamp is not None:
                execution_timestamps.append((timestamp, time_kind))

        detected_path, path_validated, candidates = _find_prefetch_matches(
            executable_name=executable_name,
            files_loaded=files_loaded,
            pf_hash=_parse_pf_hash(source.get("Hash")),
            format_version=_XP_FORMAT_VERSION if str(source.get("Version", "")) == _XP_VERSION_NAME else _VISTA_FORMAT_VERSION,
        )

        record: dict[str, object] = {
            "_source": self.source_name,
            "_artifact_id": context.artifact_id,
            "_host_id": context.host_id,
            "executable_name": executable_name,
            "pf_hash": str(source.get("Hash", "")),
            "size": safe_int(source.get("Size"), 0),
            "run_count": safe_int(source.get("RunCount"), 0),
            "volumes": _volume_references(source),
            "source_file": source_filename,
            "files_loaded": files_loaded,
            "directories": _split_loaded_paths(source.get("Directories")),
            "detected_full_path": detected_path,
            "execution_timestamps": execution_timestamps,
        }

        details: dict[str, object] = {}
        # Kept whatever their value: ParsingError=false is PECmd reporting that it
        # parsed the file, which is not the same as an older PECmd reporting nothing
        # (docs/design/10-normalized-schema.md「pf_files table」).
        for key in ("Version", "ParsingError"):
            if key in source:
                details[key] = source[key]
        # PECmd caps its JSON at two volume groups and reports the overflow here, so
        # the note is what tells a reader that `volumes` is a truncated view.
        note = str(source.get("Note") or "").strip()
        if note:
            details["Note"] = note
        # Only where a path was chosen: false means it was chosen by the name alone
        # (docs/design/10-normalized-schema.md「パスのハッシュによる確認」).
        if path_validated is not None:
            details["full_path_validated"] = path_validated
        if len(candidates) >= _PATH_MATCH_AMBIGUOUS_THRESHOLD:
            details["path_match_candidates"] = sorted(candidates)

        if details:
            record["details"] = json.dumps(details, ensure_ascii=False, separators=(",", ":"))

        return record

    def build_prefetch_execution_records(self, rows: Iterable[dict[str, Any]], context: RunContext) -> Iterator[dict[str, object]]:
        for row in rows:
            yield self._prefetch_record(source=row, context=context)

    def run_from_prefetch_dir(self, context: RunContext, *, pecmd_path: Path, prefetch_dir: Path) -> Path:
        require_input_dir(prefetch_dir, "prefetch_dir")

        raw_dir = self.raw_dir(context, "pecmd")

        raw_output_path = raw_dir / "pecmd_output.json"
        logs_before = console_logs(raw_dir)
        completed = run_pecmd_on_prefetch_dir(pecmd_path=pecmd_path, prefetch_dir=prefetch_dir, output_path=raw_output_path)
        errors = tool_errors(f"{completed.stdout or ''}\n{completed.stderr or ''}", input_dir=prefetch_dir, file_verbs=_FILE_VERBS)
        context.warnings.extend(f"{W_TOOL_ERROR}: capability={context.capability} source={self.source_name} {error}" for error in errors)
        record_incomplete(
            context,
            source=self.source_name,
            returncode=completed.returncode,
            console_log=console_log_written(raw_dir, logs_before),
        )
        try:
            require_tool_output(raw_output_path, "pecmd")
        except RuntimeError as exc:
            # Every file failed. A failed task keeps no warnings, so the failure
            # carries what PECmd said about them.
            if not errors:
                raise
            msg = f"{exc} (PECmd errors: {' | '.join(errors[:_QUOTED_ERRORS])})"
            raise RuntimeError(msg) from exc

        rows = self.read_pecmd_records(pecmd_output_path=raw_output_path)
        source_files = SourceFiles(prefetch_dir)
        incoming = source_files.relocate(self.build_prefetch_execution_records(rows=rows, context=context))
        db_path = self._merge_and_export(context=context, incoming=incoming)
        if warning := source_files.warning(capability=context.capability, source=self.source_name):
            context.warnings.append(warning)
        return db_path

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        return self.run_from_prefetch_dir(context=context, pecmd_path=tool_path, prefetch_dir=artifact_path)
