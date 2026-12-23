# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The value an ``input_ref`` points at, read in the job and written to ``ref-input.bin`` (docs/mcp/06-evidence-access.md, ADR-0201).

The acceptance (:mod:`atoami.mcp.input_ref`) checked what the request and the case's records say; this module reads the
value itself, which is the job's work. The tool then runs on ``ref-input.bin`` exactly as it runs on a file of an artifact: the file
is wrapped in a target whose root is that one file, so the checks every file job makes (the file exists, its hash is the one recorded)
are made on it, and the job's ``path`` is empty, which names the artifact itself. The file is removed when the job ends, whatever
way, and what the records keep is the reference and the value's SHA-256 and length, never the value.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.core.adhoc_jobs import job_dir, result_jsonl_path
from atoami.mcp.errors import ToolFailure
from atoami.mcp.evidence_target import EvidenceTarget, check_relative_path, kind_of, resolve_inside, unreadable_as_failure, verify_files
from atoami.mcp.registry_value_ref import RegistryValueRefError, read_registry_value
from atoami.mcp.row_ref import RowRef
from atoami.mcp.row_value import RefChanged, RefRowMissing, read_row_value
from atoami.runners.memory.adhoc import AdhocJobFailure
from atoami.runners.registry.hive_state import HIVE_SIGNATURE, TRANSACTION_LOG_SUFFIXES, hive_logs

if TYPE_CHECKING:
    from collections.abc import Iterator

    from atoami.runners.files.file_job import JobProgress

REF_INPUT_FILE = "ref-input.bin"
#: An array index of RFC 6901: ASCII digits without a leading zero. Bounded in length, so the number converted is always small.
_ARRAY_INDEX = re.compile(r"0|[1-9][0-9]{0,18}")
_E_REF_INVALID = "E_ADHOC_REF_INVALID"
_E_INTERNAL = "E_INTERNAL"


def _invalid(*, reason: str, message: str) -> AdhocJobFailure:
    return AdhocJobFailure(_E_REF_INVALID, message, {"reason": reason})


def _child(value: Any, step: str) -> Any:  # noqa: ANN401 -- a JSON value
    """The member ``step`` of an object, or the element it indexes in an array (RFC 6901: no sign, no leading zero); ``not_found`` otherwise."""
    if isinstance(value, dict) and step in value:
        return value[step]
    if isinstance(value, list) and _ARRAY_INDEX.fullmatch(step) and int(step) < len(value):
        return value[int(step)]
    raise _invalid(reason="not_found", message=f"the pointer has no value at {step!r}")


#: The columns the file tools store as JSON text (06章): a pointer reads the document in them. Any other text column is never parsed.
JSON_TEXT_COLUMNS = frozenset({"event_data", "user_data", "args", "incomplete_fields"})


def _string_at(value: Any, pointer: str | None, field: str = "") -> str:  # noqa: ANN401 -- a stored column value is whatever the row held
    """The string ``value`` of column ``field`` is, or the one ``pointer`` (RFC 6901) selects inside it; anything else is ``not_text`` or ``not_found``."""
    if pointer is not None:
        if isinstance(value, str) and field in JSON_TEXT_COLUMNS:
            try:
                value = json.loads(value)
            except ValueError:
                raise _invalid(reason="not_found", message=f"the column {field!r} does not hold a JSON document") from None
        # Otherwise the column's own JSON value (``details``): a text column is never read as a JSON document, so a pointer into one finds nothing.
        for step in (part.replace("~1", "/").replace("~0", "~") for part in pointer.split("/")[1:]):
            value = _child(value, step)
    if not isinstance(value, str):
        raise _invalid(
            reason="not_text",
            message="the value is not a string; a number, a boolean, null, or JSON that a pointer does not narrow to a string is refused",
        )
    return value


def _adhoc_value(case_dir: Path, body: dict[str, Any]) -> str:
    """The string at ``field`` (and ``pointer``) of row ``row`` of a stored analysis result."""
    wanted = int(body["row"])
    try:
        with result_jsonl_path(case_dir, body["operation_id"]).open("rb") as handle:
            for number, line in enumerate(handle):
                if number == wanted:
                    stored = json.loads(line)
                    break
            else:
                raise _invalid(reason="not_found", message=f"row {wanted} is not in the result of job {body['operation_id']!r}")
    except (OSError, ValueError) as exc:
        if isinstance(exc, AdhocJobFailure):
            raise
        raise _invalid(reason="not_found", message=f"the result of job {body['operation_id']!r} cannot be read") from None
    if body["field"] not in stored:
        raise _invalid(reason="not_found", message=f"the row has no column {body['field']!r}")
    return _string_at(stored[body["field"]], body.get("pointer"), body["field"])


def _record_value(case_dir: Path, body: dict[str, Any]) -> str:
    """The string at ``field`` (and ``pointer``) of the normalized row the reference names, read inside one observed read of its store."""
    try:
        value = read_row_value(case_dir.parent, RowRef(**body["ref"]), body["field"])
    except RefChanged:
        raise _invalid(
            reason="stale", message="the store changed (or is being written) while the value was read; query again and use the new _ref"
        ) from None
    except RefRowMissing:
        raise _invalid(reason="not_found", message="the store has no such row at the generation of the _ref") from None
    return _string_at(value, body.get("pointer"), body["field"])


def _registry_value(source: EvidenceTarget, body: dict[str, Any]) -> bytes:
    """The stored bytes of a registry value, read from the hive with yarp after the hive and its logs are checked against the recorded evidence.

    A ``registry_hive`` is one hive and its logs are not part of the artifact (ADR-0043); a ``registry_dir`` names the hive by ``path`` and
    its logs beside it are read (ADR-0197). ``query_registry_adhoc`` verifies the same files before it asks.
    """
    root = Path(source.root)
    if kind_of(source, root) == "file":
        hive = root
    else:
        try:
            hive = resolve_inside(source, check_relative_path(body.get("path", "")))
        except ToolFailure as failure:
            if failure.error_object.error_code != "E_EVIDENCE_NOT_FOUND":
                raise
            raise _invalid(reason="not_found", message="the artifact has no file at that path") from None
        if not hive.is_file() or hive.name.lower().endswith(tuple(suffix.lower() for suffix in TRANSACTION_LOG_SUFFIXES)):
            # A transaction log is no hive of a directory (discovery skips it too): it has no primary hive to be read.
            raise _invalid(reason="not_found", message="the artifact has no hive at that path")
    logs = hive_logs(hive, with_logs=source.artifact_type == "registry_dir")
    for log in logs.values():
        try:
            Path(os.path.realpath(log)).relative_to(Path(os.path.realpath(source.root)))
        except ValueError:
            raise _invalid(reason="unreadable", message="a transaction log of the hive leads out of the artifact") from None
    # Verified first, as query_registry_adhoc does: a file that changed is a hash mismatch, whatever it has become.
    verify_files(source, [hive, *logs.values()])
    if hive != root:
        # A file of a registry_dir is a candidate until its signature says it is a hive; a registry_hive is the registered hive itself and the reader diagnoses it.
        with unreadable_as_failure(source, fallback=hive), hive.open("rb") as handle:
            signature = handle.read(len(HIVE_SIGNATURE))
        if signature != HIVE_SIGNATURE:
            raise _invalid(reason="not_found", message="the file is not a registry hive")
    try:
        return read_registry_value(hive, logs, body["key_path"], body["value_name"])
    except RegistryValueRefError as exc:
        raise _invalid(reason=exc.reason, message=str(exc)) from exc


def read_value(case_dir: Path, job: dict[str, Any], source: EvidenceTarget | None = None) -> bytes:
    """The referenced value as bytes (a string as UTF-8), within the job's ``ref_max_bytes``; ``source`` is the artifact the value comes from."""
    form, body = next(iter(job["input_ref"].items()))
    if form == "adhoc":
        value = _adhoc_value(case_dir, body).encode("utf-8", errors="surrogatepass")
    elif form == "record":
        value = _record_value(case_dir, body).encode("utf-8", errors="surrogatepass")
    elif form == "registry" and source is not None:
        value = _registry_value(source, body)
    else:
        msg = f"the {form!r} form of input_ref cannot be read by this worker"
        raise AdhocJobFailure(_E_INTERNAL, msg)
    limit = int(job["ref_max_bytes"])
    if len(value) > limit:
        raise _invalid(
            reason="too_large", message=f"the value is {len(value)} bytes; the most an input_ref may point at is {limit} (mcp.adhoc.refs.max_bytes)"
        )
    return value


class StagedInput:
    """The ``ref-input.bin`` of one job and whether its removal has been dealt with, so that every path that removes it agrees.

    The file is removed once: explicitly (:meth:`release`, before an output is promoted) or when the block ends. A removal that was
    attempted is never attempted or counted again, and one that succeeded leaves nothing for the end of the block to do.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._settled = False

    def release(self, progress: JobProgress) -> None:
        """Remove the file now, as a failure if it cannot be: never a clean report over a value left behind (a no-op once it is settled)."""
        if self._settled:
            return
        self._settled = True
        if not _remove(self.path, progress):
            msg = f"{REF_INPUT_FILE}, which holds the referenced value, could not be removed from the job directory; it stays there until the job is deleted"
            raise AdhocJobFailure(_E_INTERNAL, msg)

    def discard(self, progress: JobProgress) -> None:
        """Remove the file for a job that is failing: its own failure stays; the finish record says if the file stayed (a no-op once it is settled)."""
        if not self._settled:
            self._settled = True
            _remove(self.path, progress)


@contextlib.contextmanager
def referenced_input(
    case_dir: Path, operation_id: str, job: dict[str, Any], progress: JobProgress, source: EvidenceTarget
) -> Iterator[tuple[EvidenceTarget, dict[str, Any], StagedInput]]:
    """Write the value to ``ref-input.bin`` and give the target, the job the tool runs on and the handle of the file; the file is gone when the block ends.

    A job that registers an output calls ``release`` on the handle before the registration, which cannot be undone, so that a job that
    ends as a failure never leaves a registered artifact behind.
    """
    value = read_value(case_dir, job, source)
    destination = job_dir(case_dir, operation_id) / REF_INPUT_FILE
    sha256 = hashlib.sha256(value).hexdigest()
    staged = StagedInput(destination)
    try:
        destination.write_bytes(value)
        progress.input_sha256 = sha256
        progress.extra_fields.update(input_length=len(value))
        target = EvidenceTarget(
            case_dir=case_dir,
            case_id=case_dir.name,
            host_id=str(job["host_id"]),
            artifact_id=str(job["artifact_id"]),
            artifact_type="file_collection",
            expected_sha256=sha256,
            root=destination,
            derived_from=None,
            metadata={},
        )
        yield target, {**job, "path": ""}, staged
    except BaseException:
        staged.discard(progress)
        raise
    staged.release(progress)


def _remove(destination: Path, progress: JobProgress) -> bool:
    """Remove ``ref-input.bin``; ``False`` (and a fact for the finish record, which never shows the value) when it could not be."""
    try:
        destination.unlink(missing_ok=True)
    except OSError:
        progress.facts["temporary_files_left"] = progress.facts.get("temporary_files_left", 0) + 1  # added to what a tool already counted
        return False
    return True
