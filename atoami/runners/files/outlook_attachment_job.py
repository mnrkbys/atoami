# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The body of the ``outlook.attachment`` job (docs/mcp/06-evidence-access.md「Outlookの添付の書き出し」, ADR-0309).

Juntei cannot pick one attachment: it writes every attachment of the store into a directory of the job, under their SHA-256. This
module publishes the one the request names, after checking its hash, and removes everything else the run wrote.
"""

from __future__ import annotations

import collections
import re
import shutil
from typing import TYPE_CHECKING, Any, Final

from atoami.runners.common import iter_json_objects_from_file
from atoami.runners.files.cyberchef_files import hash_file
from atoami.runners.files.file_job import JobProgress, _tool_executable, verified_input
from atoami.runners.files.outlook_attachment import TOOLS_KEY, WORK_DIR
from atoami.runners.memory.adhoc import AdhocJobFailure
from atoami.runners.memory.dump_job import E_ADHOC_DUMP_NOTHING_WRITTEN, E_ADHOC_DUMP_TOO_LARGE, output_size
from atoami.runners.tool_exec import run_tool, run_tool_streaming

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from atoami.mcp.evidence_target import EvidenceTarget

_E_TOOL_EXEC_FAILED: Final = "E_TOOL_EXEC_FAILED"
_E_ADHOC_TIMEOUT: Final = "E_ADHOC_TIMEOUT"
_E_ADHOC_INPUT_UNPARSEABLE: Final = "E_ADHOC_INPUT_UNPARSEABLE"


def _too_large(max_bytes: int, written: int) -> AdhocJobFailure:
    msg = f"the attachments of this file are more than max_bytes {max_bytes}; all of them are written before one is picked"
    return AdhocJobFailure(E_ADHOC_DUMP_TOO_LARGE, msg, {"max_bytes": max_bytes, "written_bytes": written})


def run_attachment(  # noqa: PLR0913 -- the job, what it reads, where it writes, the bounds and the worker's hooks
    job_directory: Path,
    job: dict[str, Any],
    target: EvidenceTarget,
    files: Path,
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    check_canceled: Callable[[str], None],
    progress: JobProgress,
) -> dict[str, Any]:
    """Write the attachment the request names into ``files`` and return its row."""
    executable = _tool_executable(tools_config_path, TOOLS_KEY)
    source = verified_input(target, str(job["path"]), progress).absolute()
    wanted = str(job["args"]["sha256"]).lower()
    max_bytes = int(job["max_bytes"])
    work = job_directory.resolve() / WORK_DIR
    extracted = work / "attachments"
    report = work / "outlook.jsonl"
    check_canceled("Juntei was started")

    def watch() -> None:
        if (written := output_size(extracted)) > max_bytes:
            raise _too_large(max_bytes, written)

    def drain(lines: Iterator[str]) -> bool:
        # Juntei's summary names senders: it is read and dropped.
        collections.deque(lines, maxlen=0)
        return False

    try:
        # Every attachment of the file lands here, not only the one asked for: the owner alone reads it.
        work.mkdir(mode=0o700)
        extracted.mkdir(mode=0o700)
        version = run_tool([str(executable), "--version"], tool_name="juntei").stdout.strip().splitlines()
        progress.tool_version = version[0][:100] if version else "unknown"
        command = [str(executable), "parse-file", "outlook", "-f", str(source), "-t", "jsonl", "-o", str(report)]
        command += ["-C", "-q", "-K", "--extract-attachments", str(extracted)]
        try:
            run_tool_streaming(
                command,
                tool_name="juntei",
                consume=drain,
                timeout_seconds=timeout_seconds,
                timeout_error_code=_E_ADHOC_TIMEOUT,
                between_lines=watch,
                cwd=work,
            )
        except RuntimeError as exc:
            # The tool's own words can name what is in the mail, so they are not kept.
            if str(exc).startswith(f"{_E_ADHOC_TIMEOUT}:"):
                raise AdhocJobFailure(_E_ADHOC_TIMEOUT, f"the job exceeded {timeout_seconds} seconds") from None
            if str(exc).startswith(f"{_E_TOOL_EXEC_FAILED}:"):
                msg = "Juntei could not read the file as an Outlook file"
                raise AdhocJobFailure(_E_ADHOC_INPUT_UNPARSEABLE, msg) from None
            raise
        watch()
        return _publish(extracted, report, files, wanted)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _publish(extracted: Path, report: Path, files: Path, wanted: str) -> dict[str, Any]:
    """Move the file whose content hashes to ``wanted`` below ``files``."""
    # Juntei names a file by its hash and the attachment's extension; the name is kept only when it is that and nothing odd.
    named = re.compile(rf"{wanted}(\.[0-9A-Za-z_-]{{1,16}})?")
    held = next(
        (
            path
            for path in sorted(extracted.iterdir())
            if path.name.lower().startswith(wanted) and path.is_file() and not path.is_symlink() and hash_file(path) == wanted
        ),
        None,
    )
    if held is None:
        msg = "the file holds no attachment with this sha256; take sha256 and source_file from one row of outlook_attachments"
        raise AdhocJobFailure(E_ADHOC_DUMP_NOTHING_WRITTEN, msg)
    name = held.name if named.fullmatch(held.name) else wanted
    invalid_lines: list[int] = []
    first: dict[str, Any] = {}
    occurrences = 0
    for record in iter_json_objects_from_file(report, invalid_lines=invalid_lines, objects_only=True):
        if record.get("Table") == "Attachments" and str(record.get("SHA256") or "").lower() == wanted:
            first = first or record
            occurrences += 1
    if invalid_lines or not occurrences:
        # The row could not say which attachment this is, or how many there are. The report's own text is not quoted.
        msg = "Juntei's report of the file's attachments is incomplete"
        raise AdhocJobFailure(_E_ADHOC_INPUT_UNPARSEABLE, msg)
    length = held.stat().st_size
    held.replace(files / name)
    return {
        "length": length,
        "sha256": wanted,
        "file_output": name,
        "item_id": None if first.get("ItemID") is None else str(first["ItemID"]),
        "attachment_index": first.get("Index"),
        "filename": first.get("Filename"),
        "mime_type": first.get("MimeType"),
        "occurrences": occurrences,
    }
