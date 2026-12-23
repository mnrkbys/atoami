# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``input_ref`` at acceptance: the shape of the reference, what it may be combined with, and the facts the acceptance can check.

docs/mcp/06-evidence-access.md, the section on `input_ref`; ADR-0201. A reference replaces ``path`` as the input of a tool that reads
one file; the value it points at is read later, in the job (``ref-input.bin``). The acceptance decides only what the request and
the case's records already say: the form, the combinations, and that a job named by an ``adhoc`` reference is a completed
analysis job of this host with that row and column. It runs inside the job accept lock, so the job it points at cannot be
deleted before the new job is published.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from atoami.core.adhoc_jobs import read_job, result_jsonl_path
from atoami.mcp.access_log import _bounded
from atoami.mcp.adhoc_catalog import ANALYSIS
from atoami.mcp.errors import ToolFailure
from atoami.mcp.evidence_target import check_relative_path, open_target
from atoami.mcp.operation_status import ENDED_WITHOUT_RESULT, job_state_and_error
from atoami.mcp.query_profile import query_profile
from atoami.mcp.read_scope import fingerprint
from atoami.mcp.row_ref import decode_row_ref, parts_of
from atoami.mcp.row_value import is_consistent

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

ADHOC = "adhoc"
RECORD = "record"
REGISTRY = "registry"

#: Each form's keys: the ones it needs, and the ones it may add.
_FORMS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    ADHOC: (frozenset({"operation_id", "row", "field"}), frozenset({"pointer"})),
    RECORD: (frozenset({"ref", "field"}), frozenset({"pointer"})),
    REGISTRY: (frozenset({"artifact_id", "key_path", "value_name"}), frozenset({"path"})),
}
#: RFC 6901: the empty pointer, or tokens after ``/`` in which ``~`` is only the escape ``~0`` or ``~1``.
_JSON_POINTER = re.compile(r"(?:/(?:[^/~]|~[01])*)*")
_TEXT_KEYS = frozenset({"operation_id", "field", "pointer", "ref", "artifact_id", "path", "key_path", "value_name"})
_REGISTRY_TYPES = frozenset({"registry_hive", "registry_dir"})
#: Arguments of ``cyberchef.bake`` that name or cut its own input, which a reference replaces.
_CYBERCHEF_INPUT_ARGUMENTS = ("input", "offset", "length")


@dataclass(frozen=True, slots=True)
class InputRef:
    """A reference that passed the shape check: its form and the keys it gave."""

    form: str
    body: dict[str, Any]

    def as_request(self) -> dict[str, Any]:
        """The reference as the request wrote it (``{"adhoc": {...}}``), which is how ``job.json`` keeps it."""
        return {self.form: dict(self.body)}


def invalid_param(*, message: str, **details: Any) -> ToolFailure:  # noqa: ANN401 -- details are whatever the caller needs to correct the call
    return ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=message, details={"field": "input_ref", **details})


def ref_invalid(*, reason: str, message: str, **details: Any) -> ToolFailure:  # noqa: ANN401 -- details are what the reason adds
    return ToolFailure(error_code="E_ADHOC_REF_INVALID", message=message, details={"reason": reason, **details})


def parse(arguments: dict[str, Any], *, reads_file: bool) -> InputRef | None:
    """The request's ``input_ref`` after the shape and combination checks, or ``None`` when it gives none.

    ``reads_file`` is whether the tool reads one file of an artifact, which is the only kind that takes a reference.
    Every refusal is ``E_ADHOC_PARAM_INVALID``: a malformed request is the request's fault, whatever the reference
    would have pointed at.
    """
    if "input_ref" not in arguments:
        return None
    if not reads_file:
        raise invalid_param(message="input_ref is for the tools that read one file; this tool reads the whole memory_dir")
    for name in ("path", "artifact_id"):
        if name in arguments:
            raise invalid_param(message=f"input_ref replaces path and artifact_id; do not give {name} with it", conflicts_with=name)
    args = arguments.get("args")
    if isinstance(args, dict):
        for name in _CYBERCHEF_INPUT_ARGUMENTS:
            if name in args and arguments.get("tool") == "cyberchef.bake":
                raise invalid_param(
                    message=f"input_ref replaces the input of cyberchef.bake; do not give args.{name} with it", conflicts_with=f"args.{name}"
                )
    given = arguments["input_ref"]
    if not isinstance(given, dict) or len(given) != 1 or next(iter(given)) not in _FORMS:
        raise invalid_param(message=f"input_ref must be an object with exactly one of {', '.join(_FORMS)}")
    form, body = next(iter(given.items()))
    return InputRef(form, _checked_body(form, body))


def _checked_body(form: str, body: object) -> dict[str, Any]:
    needed, optional = _FORMS[form]
    if not isinstance(body, dict) or not needed <= body.keys() or not body.keys() <= needed | optional:
        raise invalid_param(
            message=f"input_ref.{form} needs {', '.join(sorted(needed))} and may have {', '.join(sorted(optional)) or 'nothing else'}"
        )
    for key, value in body.items():
        if key in _TEXT_KEYS and not isinstance(value, str):
            raise invalid_param(message=f"input_ref.{form}.{key} must be a string")
    row = body.get("row")
    if form == ADHOC and (isinstance(row, bool) or not isinstance(row, int) or row < 0):
        raise invalid_param(message="input_ref.adhoc.row must be a non-negative integer (the _row of a result row)")
    pointer = body.get("pointer")
    if isinstance(pointer, str) and not _JSON_POINTER.fullmatch(pointer):
        raise invalid_param(
            message="input_ref pointer must be a JSON Pointer (RFC 6901): empty, or '/'-separated tokens in which '~' is '~0' or '~1'"
        )
    return dict(body)


@dataclass(frozen=True, slots=True)
class Resolved:
    """What the acceptance learned of a reference: the artifact the value comes from (which places the job), and the reference as the records keep it.

    The stored form is the request's, except that a ``_ref`` is replaced by its parts.
    """

    source_artifact_id: str
    stored: dict[str, Any]


def resolve(context: McpContext, case_dir: Path, host_id: str, ref: InputRef) -> Resolved:
    """Check the reference against the case's records, under the accept lock; ``E_ADHOC_REF_INVALID`` with its ``reason`` otherwise."""
    if ref.form == ADHOC:
        return _resolve_adhoc(case_dir, host_id, ref)
    if ref.form == RECORD:
        return _resolve_record(context, case_dir, host_id, ref)
    return _resolve_registry(context, case_dir, host_id, ref)


def _resolve_registry(context: McpContext, case_dir: Path, host_id: str, ref: InputRef) -> Resolved:
    """The artifact is a registry artifact of this host, and ``path`` is given exactly when it is a ``registry_dir`` (the hive inside it).

    The hive, the key and the value are looked for in the job, which opens the hive (6 s for a large one); acceptance does not.
    """
    body = ref.body
    try:
        target = open_target(context, case_id=case_dir.name, host_id=host_id, artifact_id=body["artifact_id"])
    except ToolFailure as failure:
        if failure.error_object.error_code != "E_INPUT_NOT_FOUND":
            raise
        raise ref_invalid(reason="not_found", message=f"artifact {_bounded(body['artifact_id'])!r} is not registered on this host") from None
    if target.artifact_type not in _REGISTRY_TYPES:
        raise ref_invalid(
            reason="not_found", message=f"artifact {target.artifact_id!r} is a {target.artifact_type}, not a registry_hive or registry_dir"
        )
    if target.artifact_type == "registry_hive" and "path" in body:
        raise invalid_param(message="path is for a registry_dir; a registry_hive is one hive", conflicts_with="path")
    if target.artifact_type == "registry_dir" and not body.get("path"):
        raise invalid_param(
            message="a registry_dir needs the path of the hive inside it (the hive_path of a query_registry_adhoc row)",
            field="input_ref.registry.path",
        )
    if "path" in body:
        check_relative_path(body["path"])
    return Resolved(target.artifact_id, ref.as_request())


def _resolve_record(context: McpContext, case_dir: Path, host_id: str, ref: InputRef) -> Resolved:
    """The ``_ref`` is one this server issued, of this case and host, for a published column, and its store has not changed since."""
    row = decode_row_ref(ref.body["ref"])
    if row.case_id != case_dir.name or row.host_id != host_id:
        raise ref_invalid(reason="not_found", message="the _ref belongs to another case or host")
    try:
        profile = query_profile(row.capability)
    except KeyError:
        raise ref_invalid(reason="not_found", message=f"the _ref names no capability of this server ({_bounded(row.capability)!r})") from None
    if ref.body["field"] not in profile.fields:
        raise ref_invalid(
            reason="not_found", message=f"{_bounded(ref.body['field'])!r} is not a published column of {row.capability}; list_capabilities names them"
        )
    if not is_consistent(row):
        raise ref_invalid(reason="not_found", message="the _ref has a child id for a capability whose rows have none")
    try:
        current = fingerprint(context, case_dir.name, row.capability, row.host_id, row.artifact_id)
    except ToolFailure as failure:
        if failure.error_object.error_code != "E_INPUT_NOT_FOUND":
            raise  # an unreadable store is the store's failure, as query_records reports it
        raise ref_invalid(reason="not_found", message="the artifact of the _ref is not registered in this case") from None
    if current.get(f"{row.host_id}/{row.artifact_id}") != row.generation:
        raise ref_invalid(reason="stale", message="the store changed since this _ref was returned; query again and use the new _ref")
    return Resolved(row.artifact_id, {RECORD: {**ref.body, "ref": parts_of(row)}})


def _resolve_adhoc(case_dir: Path, host_id: str, ref: InputRef) -> Resolved:
    body = ref.body
    operation_id = body["operation_id"]
    try:
        job = read_job(case_dir, operation_id)
    except ValueError:
        job = None  # not usable as a directory name, so no job of this case has it
    ours = job is not None and job.get("operation") == ANALYSIS and job.get("host_id") == host_id
    # ``None`` without an acceptance record: a ``job.json`` that a failed acceptance left behind is no job and never completes.
    state = job_state_and_error(case_dir, operation_id, accept_locked=True) if ours else None
    if job is None or state is None:
        raise ref_invalid(reason="not_found", message=f"operation_id {_bounded(operation_id)!r} is not an ad-hoc analysis job of this case and host")
    if state[0] in ENDED_WITHOUT_RESULT:
        raise ref_invalid(
            reason="no_result",
            message=(
                f"the job {operation_id!r} ended without a result; the job is {state[0]}. Check it with get_operation_status "
                "(its error_code, where there is one) and run the job again if its result is needed"
            ),
            state=state[0],
        )
    if state[0] != "completed":
        raise ref_invalid(
            reason="not_completed", message=f"the job {operation_id!r} is not completed; wait for get_operation_status to say completed"
        )
    if not result_jsonl_path(case_dir, operation_id).is_file():
        raise ref_invalid(reason="not_found", message=f"the result of job {operation_id!r} is deleted")
    if body["row"] >= int(job.get("result_count", 0)):
        raise ref_invalid(reason="not_found", message=f"row {body['row']} is outside the {job.get('result_count', 0)} rows of job {operation_id!r}")
    columns = [column.get("name") for column in job.get("columns", []) if isinstance(column, dict)]
    if body["field"] not in columns:
        raise ref_invalid(
            reason="not_found", message=f"{_bounded(body['field'])!r} is not a column of job {operation_id!r}; get_adhoc_result lists its columns"
        )
    return Resolved(str(job["artifact_id"]), ref.as_request())


def logged(value: object) -> dict[str, Any] | None:
    """The reference as the access log keeps it: the form and its keys, strings bounded, never the value.

    A refusal is recorded from what was asked, so a reference of the wrong shape keeps only the entries of the right type. A string the
    log's bound changes (a control character escaped, a long text cut) is followed by its SHA-256 as ``<key>_sha256``, so the record
    cannot be read as the reference itself. The acceptance record keeps the accepted reference whole (:meth:`InputRef.as_request`).
    """
    if not isinstance(value, dict) or len(value) != 1:
        return None
    form, body = next(iter(value.items()))
    if form not in _FORMS or not isinstance(body, dict):
        return None
    kept: dict[str, Any] = {}
    for key, item in body.items():
        if form == RECORD and key == "ref" and isinstance(item, str) and (parts := _logged_row_ref(item)) is not None:
            kept[key] = parts
            continue
        if key in _TEXT_KEYS and isinstance(item, str):
            kept[key] = _bounded(item)
            if kept[key] != item:
                kept[f"{key}_sha256"] = hashlib.sha256(item.encode("utf-8", errors="surrogatepass")).hexdigest()
        elif key == "row" and isinstance(item, int) and not isinstance(item, bool):
            kept[key] = item
    return {form: kept}


def _logged_row_ref(text: str) -> dict[str, Any] | None:
    """A ``_ref`` as the log keeps it: its parts, each bounded and marked as any logged string is; ``None`` for a text that is not one."""
    try:
        parts = parts_of(decode_row_ref(text))
    except ToolFailure:
        return None
    logged: dict[str, Any] = {}
    for key, item in parts.items():
        logged[key] = _bounded(item) if isinstance(item, str) else item
        if isinstance(item, str) and logged[key] != item:
            logged[f"{key}_sha256"] = hashlib.sha256(item.encode("utf-8", errors="surrogatepass")).hexdigest()
    return logged
