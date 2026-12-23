# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""RecentFileCache.bcf runner that reads the file in-process, with no external tool.

The file layout and the rows it becomes are in docs/design/10-normalized-schema.md「recentfilecache_entries」;
why the file is parsed here instead of by RecentFileCacheParser is ADR-0068. The runner writes no raw output: the
``.bcf`` is the input itself, so the same information stays reachable without it
(docs/design/08-runner-contract.md「外部プロセスを持たないRunnerのraw出力規約」).
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from atoami.core.operation_control import raise_if_canceled
from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.common import source_warning
from atoami.runners.tool_exec import require_input_path
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from pathlib import Path

#: The first 16 bytes of every RecentFileCache.bcf.
SIGNATURE = bytes.fromhex("FEFFEEFF112200000300000001000000")

#: The 4 bytes after the signature whose meaning is not known; kept as the file has them.
_HEADER_SIZE = 0x14
_LENGTH_SIZE = 4
_TERMINATOR_SIZE = 2

#: Part of a file could not be read; the task still completes (docs/design/14-quality-and-ops.md 14.2).
W_UNREADABLE = "W_RECENTFILECACHE_UNREADABLE"

#: Not one ``.bcf`` was read. Completing with no row would read as "nothing was recorded", and a re-run reads the
#: same bytes (14.2「既定retryableの例外」).
E_INVALID = "E_PARSE_RECENTFILECACHE_INVALID"

_BAD_SIGNATURE = "the file does not start with the RecentFileCache signature"
_TRUNCATED = "an entry is cut off by the end of the file"


@dataclass(slots=True)
class _ParsedCache:
    """What one ``.bcf`` held: the paths it could be read down to, and why it stopped if it did."""

    header_unknown: int = 0
    paths: list[str] = field(default_factory=list)
    problem: str | None = None
    #: How much of the file was left when it stopped, quoted from the first file of a warning.
    problem_detail: str | None = None


def _parse(data: bytes) -> _ParsedCache:
    parsed = _ParsedCache()
    if len(data) < len(SIGNATURE) or data[: len(SIGNATURE)] != SIGNATURE:
        parsed.problem = _BAD_SIGNATURE
        return parsed
    if len(data) < _HEADER_SIZE:
        parsed.problem = _TRUNCATED
        parsed.problem_detail = f"{len(data) - len(SIGNATURE)} bytes left in the header"
        return parsed
    (parsed.header_unknown,) = struct.unpack_from("<I", data, len(SIGNATURE))

    offset = _HEADER_SIZE
    while offset < len(data):
        remaining = len(data) - offset
        if remaining < _LENGTH_SIZE:
            parsed.problem = _TRUNCATED
            parsed.problem_detail = f"{remaining} bytes left"
            break
        (characters,) = struct.unpack_from("<I", data, offset)
        end = offset + _LENGTH_SIZE + characters * 2 + _TERMINATOR_SIZE
        if end > len(data):
            parsed.problem = _TRUNCATED
            parsed.problem_detail = f"{remaining} bytes left"
            break
        text = data[offset + _LENGTH_SIZE : end - _TERMINATOR_SIZE]
        # Not filtered: the path is stored as the file has it. Unpaired surrogates cannot be stored, so they become U+FFFD.
        parsed.paths.append(text.decode("utf-16-le", errors="replace"))
        offset = end
    return parsed


def _bcf_files(artifact_path: Path) -> list[Path]:
    """A file input is read whatever its name; a directory yields its ``.bcf`` files, case-insensitively."""
    if artifact_path.is_file():
        return [artifact_path]
    return sorted(path for path in artifact_path.rglob("*") if path.suffix.lower() == ".bcf" and path.is_file())


class RecentFileCacheRunner(BaseRunner):
    """Reads ``recentfilecache_dir`` directly into recentfilecache_entries records."""

    supported_artifact_types = (ArtifactType.RECENTFILECACHE_DIR,)
    merge_operation = "recentfilecache merge"

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: the file is parsed in-process (see module docstring).
        del tool_path
        require_input_path(artifact_path, "recentfilecache_dir")
        files = _bcf_files(artifact_path)
        if not files:
            msg = f"E_INPUT_NOT_FOUND: no .bcf file in {artifact_path}"
            raise FileNotFoundError(msg)

        records: list[dict[str, object]] = []
        problems: dict[str, list[tuple[str, str | None]]] = {}
        read_cleanly = 0
        for path in files:
            raise_if_canceled(f"reading {path.name}")
            source_file = path.name if artifact_path.is_file() else path.relative_to(artifact_path).as_posix()
            try:
                parsed = _parse(path.read_bytes())
            except OSError as exc:
                problems.setdefault("the file could not be read", []).append((source_file, type(exc).__name__))
                continue
            details = json.dumps({"header_unknown": f"0x{parsed.header_unknown:08x}"}, separators=(",", ":"))
            records.extend(
                {
                    "_source": self.source_name,
                    "_artifact_id": context.artifact_id,
                    "_host_id": context.host_id,
                    "path": text,
                    "entry_index": index,
                    "source_file": source_file,
                    "details": details,
                }
                for index, text in enumerate(parsed.paths)
            )
            if parsed.problem is None:
                read_cleanly += 1
            else:
                problems.setdefault(parsed.problem, []).append((source_file, parsed.problem_detail))

        if not read_cleanly and not records:
            first_reason, first_files = next(iter(problems.items()))
            msg = f"{E_INVALID}: none of the {len(files)} .bcf files in {artifact_path} could be read; first: {first_files[0][0]}: {first_reason}"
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
