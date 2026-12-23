# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Recycle Bin runner that reads the ``$I`` and ``INFO2`` files in-process, with no external tool.

The file layouts and the rows they become are in docs/design/10-normalized-schema.md「recycle_bin_entries」;
why they are parsed here instead of by RBCmd is ADR-0068. The runner writes no raw output: the management files
are the input itself, so the same information stays reachable without it
(docs/design/08-runner-contract.md「外部プロセスを持たないRunnerのraw出力規約」).
"""

from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING

from atoami.core.operation_control import raise_if_canceled
from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.common import source_warning
from atoami.runners.disk.ntfs_logfile.events import filetime_to_iso, filetime_to_unix_ms
from atoami.runners.tool_exec import require_input_path
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from pathlib import Path

#: A management file could not be read in whole or in part; the task still completes (14.2).
W_UNREADABLE = "W_RECYCLE_BIN_UNREADABLE"

#: Not one management file was read. Completing with no row would read as "nothing was ever deleted", and a
#: re-run reads the same bytes (14.2「既定retryableの例外」).
E_INVALID = "E_PARSE_RECYCLE_BIN_INVALID"

FORMAT_I_V1 = "$I v1"
FORMAT_I_V2 = "$I v2"
FORMAT_INFO2 = "INFO2"

#: The parent directory of a management file names its owner when it has the form of a SID.
_SID = re.compile(r"S-1-[0-9-]+")

_I_VERSION_1 = 1
_I_VERSION_2 = 2
_I_HEADER = struct.Struct("<QQQ")
_INT64_MAX = (1 << 63) - 1
_I_V1_PATH_OFFSET = 0x18
_I_V1_PATH_SIZE = 520
_I_V2_LENGTH_OFFSET = 0x18
_I_V2_PATH_OFFSET = 0x1C

_INFO2_HEADER_SIZE = 0x14
_INFO2_RECORD_SIZE_OFFSET = 0x0C
_INFO2_RECORD_SIZE = 800
_INFO2_ANSI_PATH_SIZE = 260
_INFO2_FIELDS = struct.Struct("<IIQI")
_INFO2_FIELDS_OFFSET = 0x104
_INFO2_UNICODE_PATH_OFFSET = 0x118
_INFO2_UNICODE_PATH_SIZE = 520
_DRIVE_LETTERS = 26

_I_SHORT = "a $I file is shorter than its layout"
_I_VERSION = "a $I file has a version other than 1 and 2"
_I_SIZE = "a $I file holds a size no integer column can store"
_INFO2_SHORT = "an INFO2 file is shorter than its header"
_INFO2_RECORD_LENGTH = "an INFO2 file has a record length other than 800"
_INFO2_CUT_OFF = "the last INFO2 record is cut off by the end of the file"


@dataclass(slots=True)
class _ParsedFile:
    """The rows one management file gave, and why it stopped early if it did."""

    rows: list[dict[str, object]]
    problem: str | None = None
    #: The value behind the problem, quoted from the first file of a warning.
    problem_detail: str | None = None


def _text(data: bytes) -> str:
    """UTF-16LE up to the first NUL character. Unpaired surrogates cannot be stored, so they become U+FFFD."""
    units = [data[index : index + 2] for index in range(0, len(data) - 1, 2)]
    end = next((index for index, unit in enumerate(units) if unit == b"\x00\x00"), len(units))
    return b"".join(units[:end]).decode("utf-16-le", errors="replace")


def _time_columns(filetime: int) -> dict[str, object]:
    """The deletion time; a FILETIME of 0 is "never written" and stays null."""
    return {"timestamp": filetime_to_iso(filetime), "timestamp_unix_ms": filetime_to_unix_ms(filetime)}


def _i_path(data: bytes, version: int) -> tuple[str, str] | _ParsedFile:
    """The original path and the format name of a ``$I`` file, or why the file cannot be read."""
    if version == _I_VERSION_1:
        if len(data) < _I_V1_PATH_OFFSET + _I_V1_PATH_SIZE:
            return _ParsedFile([], _I_SHORT, f"{len(data)} bytes")
        return _text(data[_I_V1_PATH_OFFSET : _I_V1_PATH_OFFSET + _I_V1_PATH_SIZE]), FORMAT_I_V1
    if len(data) < _I_V2_PATH_OFFSET:
        return _ParsedFile([], _I_SHORT, f"{len(data)} bytes")
    (characters,) = struct.unpack_from("<I", data, _I_V2_LENGTH_OFFSET)
    end = _I_V2_PATH_OFFSET + characters * 2
    if end > len(data):
        return _ParsedFile([], _I_SHORT, f"{len(data)} bytes")
    return _text(data[_I_V2_PATH_OFFSET:end]), FORMAT_I_V2


def _parse_i(data: bytes, name: str) -> _ParsedFile:
    if len(data) < _I_V1_PATH_OFFSET:
        return _ParsedFile([], _I_SHORT, f"{len(data)} bytes")
    version, size, deleted = _I_HEADER.unpack_from(data)
    if version not in {_I_VERSION_1, _I_VERSION_2}:
        return _ParsedFile([], _I_VERSION, f"version {version}")
    if size > _INT64_MAX:
        return _ParsedFile([], _I_SIZE, f"size {size}")
    path = _i_path(data, version)
    if isinstance(path, _ParsedFile):
        return path

    original_path, record_format = path
    # The content file has the management file's name with its leading $I replaced by $R.
    content_name = f"$R{name[2:]}" if name.lower().startswith("$i") else None
    row = {
        **_time_columns(deleted),
        "original_path": original_path,
        "size": size,
        "format": record_format,
        "content_name": content_name,
        "record_index": None,
        "drive_number": None,
        "record_offset": 0,
        "details": None,
    }
    return _ParsedFile([row])


def _extension(path: str) -> str:
    """The extension of the last component of a Windows path, with its dot and in its own case."""
    last = path.rsplit("\\", 1)[-1]
    dot = last.rfind(".")
    return "" if dot <= 0 else last[dot:]


def _parse_info2(data: bytes) -> _ParsedFile:
    if len(data) < _INFO2_HEADER_SIZE:
        return _ParsedFile([], _INFO2_SHORT, f"{len(data)} bytes")
    (record_size,) = struct.unpack_from("<I", data, _INFO2_RECORD_SIZE_OFFSET)
    if record_size != _INFO2_RECORD_SIZE:
        return _ParsedFile([], _INFO2_RECORD_LENGTH, f"record length {record_size}")

    parsed = _ParsedFile([])
    offset = _INFO2_HEADER_SIZE
    while offset < len(data):
        if len(data) - offset < _INFO2_RECORD_SIZE:
            parsed.problem = _INFO2_CUT_OFF
            parsed.problem_detail = f"{len(data) - offset} bytes left"
            break
        record = data[offset : offset + _INFO2_RECORD_SIZE]
        index, drive, deleted, size = _INFO2_FIELDS.unpack_from(record, _INFO2_FIELDS_OFFSET)
        path = _text(record[_INFO2_UNICODE_PATH_OFFSET : _INFO2_UNICODE_PATH_OFFSET + _INFO2_UNICODE_PATH_SIZE])
        ansi = record[:_INFO2_ANSI_PATH_SIZE].split(b"\x00", 1)[0]
        details: dict[str, object] = {"ansi_path": ansi.hex()}
        if not ansi:
            details["ansi_path_cleared"] = True
        content_name = f"D{chr(ord('A') + drive)}{index}{_extension(path)}" if drive < _DRIVE_LETTERS else None
        parsed.rows.append(
            {
                **_time_columns(deleted),
                "original_path": path,
                "size": size,
                "format": FORMAT_INFO2,
                "content_name": content_name,
                "record_index": index,
                "drive_number": drive,
                "record_offset": offset,
                "details": json.dumps(details, separators=(",", ":")),
            },
        )
        offset += _INFO2_RECORD_SIZE
    return parsed


def _is_management_file(name: str) -> bool:
    lowered = name.lower()
    return lowered.startswith("$i") or lowered == "info2"


def _management_files(artifact_path: Path) -> list[Path]:
    """A file input is read as the management file it is; a directory yields its ``$I*`` and ``INFO2`` files."""
    if artifact_path.is_file():
        return [artifact_path]
    return sorted(path for path in artifact_path.rglob("*") if path.is_file() and _is_management_file(path.name))


class RecycleBinRunner(BaseRunner):
    """Reads ``recycle_bin_dir`` directly into recycle_bin_entries records."""

    supported_artifact_types = (ArtifactType.RECYCLE_BIN_DIR,)
    merge_operation = "recycle bin merge"

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: the files are parsed in-process (see module docstring).
        del tool_path
        require_input_path(artifact_path, "recycle_bin_dir")
        files = _management_files(artifact_path)

        records: list[dict[str, object]] = []
        problems: dict[str, list[tuple[str, str | None]]] = {}
        read_cleanly = 0
        for path in files:
            raise_if_canceled(f"reading {path.name}")
            source_file = path.name if artifact_path.is_file() else path.relative_to(artifact_path).as_posix()
            try:
                data = path.read_bytes()
            except OSError as exc:
                problems.setdefault("a management file could not be read", []).append((source_file, type(exc).__name__))
                continue
            parsed = _parse_info2(data) if path.name.lower() == "info2" else _parse_i(data, path.name)
            sid = path.parent.name if _SID.fullmatch(path.parent.name) else None
            records.extend(
                {
                    "_source": self.source_name,
                    "_artifact_id": context.artifact_id,
                    "_host_id": context.host_id,
                    "action": "DELETE",
                    "sid": sid,
                    "source_file": source_file,
                    **row,
                }
                for row in parsed.rows
            )
            if parsed.problem is None:
                read_cleanly += 1
            else:
                problems.setdefault(parsed.problem, []).append((source_file, parsed.problem_detail))

        if files and not read_cleanly and not records:
            first_reason, first_files = next(iter(problems.items()))
            msg = (
                f"{E_INVALID}: none of the {len(files)} management files in {artifact_path} could be read; first: {first_files[0][0]}: {first_reason}"
            )
            raise RuntimeError(msg)
        for reason, occurrences in problems.items():
            first, detail = occurrences[0]
            context.warnings.append(
                source_warning(
                    W_UNREADABLE,
                    capability=context.capability,
                    source=self.source_name,
                    reason=reason if detail is None else f"{reason} ({detail})",
                    count=len(occurrences),
                    first=first,
                ),
            )
        return self._merge_and_export(context=context, incoming=records)
