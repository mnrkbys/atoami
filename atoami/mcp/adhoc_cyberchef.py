# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Acceptance of ``cyberchef.bake``, for both job kinds (docs/mcp/06-evidence-access.md「CyberChef」, ADR-0183).

``start_adhoc_analysis`` and ``start_adhoc_derivation`` accept it as a job that reads one file of an artifact -- the same deletion
refusal, the limit of ``mcp.adhoc.files`` -- except that the input may also be a value in the request, which needs no file. What
the acceptance checks is the recipe and the one input (:mod:`atoami.runners.files.cyberchef`); what the worker does
with them is in :mod:`atoami.runners.files.cyberchef_job`. The recipe's body and a request's value are kept in
``job.json`` alone: the acceptance record and the access log keep the recipe by its operations' names, hash and size, and a
value by its hash and size.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from atoami.mcp import input_ref
from atoami.mcp.adhoc_catalog import ANALYSIS, DERIVATION, InputUnit
from atoami.mcp.adhoc_memory import (
    JobKind,
    JobLimits,
    _bounded,
    _configured_tool_path,
    _logged_basis,
    _refuse_during_extraction,
    _validated_file_target,
    audit_start,
    derivable_file_target,
    prepare_file,
)
from atoami.mcp.errors import ToolFailure
from atoami.mcp.evidence_target import check_relative_path, open_target, resolve_inside, unreadable_as_failure
from atoami.runners.files import cyberchef
from atoami.runners.files.cyberchef_ops import INSTALLED_PACKAGE, allowed_operations
from atoami.runners.memory.adhoc import AdhocParamError

if TYPE_CHECKING:
    from pydantic import BaseModel

    from atoami.mcp.access_log import AccessEntry
    from atoami.mcp.context import McpContext
    from atoami.mcp.evidence_target import EvidenceTarget

#: The ``tools.yaml`` keys the job needs: the Node.js executable and the directory CyberChef's packages are installed in.
NODE_KEY = "node"
CYBERCHEF_KEY = "cyberchef"

_PATH_FIELD_MESSAGE = "path must be a string: the path of one file of the artifact, as list_evidence_files returns it"
_MAX_BYTES_FIELD = "max_bytes"

UnavailableReason = Literal["disabled", "tool_not_configured", "tool_not_found"]


def _settings(context: McpContext) -> Any:  # noqa: ANN401 -- the ``mcp.adhoc.cyberchef`` section
    return context.mcp_config.mcp.adhoc.cyberchef


def unavailable_reason(context: McpContext) -> UnavailableReason | None:
    """Why the job cannot start on this server: switched off, then Node.js or CyberChef not recorded, then recorded but not there (06章)."""
    if not _settings(context).enabled:
        return "disabled"
    node, cyberchef_dir = _configured_tool_path(context, NODE_KEY), _configured_tool_path(context, CYBERCHEF_KEY)
    if node is None or cyberchef_dir is None:
        return "tool_not_configured"
    return None if node.is_file() and (cyberchef_dir / INSTALLED_PACKAGE).is_file() else "tool_not_found"


def available(context: McpContext, _arguments: dict[str, Any]) -> bool:
    """Whether ``cyberchef.bake`` is switched on and ``tools.node`` and ``tools.cyberchef`` name what is installed."""
    return unavailable_reason(context) is None


def _unavailable_message(_arguments: dict[str, Any]) -> str:
    return f"{cyberchef.TOOL} is not available on this server (mcp.adhoc.cyberchef.enabled, or tools.node and tools.cyberchef: setup-tools install --tool cyberchef)"


def _refused(exc: AdhocParamError) -> ToolFailure:
    details = {"field": exc.field, **getattr(exc, "details", {})}
    return ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=exc.reason, details=details)


def _limits(context: McpContext) -> cyberchef.Limits:
    settings = _settings(context)
    return cyberchef.Limits(settings.max_input_bytes, settings.max_file_bytes, settings.max_recipe_bytes)


def _request(arguments: dict[str, Any], context: McpContext) -> cyberchef.Request:
    """The request as checked: the recipe's operations against the pinned version's roster, and exactly one input.

    Nothing of the installation is read here (the roster is packaged), so what is accepted, and what the records and the log say of it,
    cannot change under a setup run that is moving the installation.
    """
    if "path" in arguments and not isinstance(arguments["path"], str):
        raise ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=_PATH_FIELD_MESSAGE, details={"field": "path"})
    try:
        return cyberchef.validate_args(
            arguments.get("args"), path_given="path" in arguments or "input_ref" in arguments, allowed=allowed_operations(), limits=_limits(context)
        )
    except AdhocParamError as exc:
        raise _refused(exc) from exc


def _output_bound(arguments: dict[str, Any], context: McpContext) -> int:
    """The most the job's output may be: the server's ``max_output_bytes``, lowered (never raised) by a derivation's ``max_bytes``."""
    limit = int(_settings(context).max_output_bytes)
    requested = arguments.get(_MAX_BYTES_FIELD)
    return limit if requested is None else int(requested)


def _validated(arguments: dict[str, Any], context: McpContext, *, derivation: bool) -> None:
    _request(arguments, context)
    requested = arguments.get(_MAX_BYTES_FIELD)
    if not derivation or requested is None:
        return
    limit = int(_settings(context).max_output_bytes)
    if isinstance(requested, bool) or not isinstance(requested, int) or requested < 1:
        msg = "max_bytes must be an integer of at least 1"
        raise ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=msg, details={"field": _MAX_BYTES_FIELD})
    if requested > limit:
        msg = f"max_bytes must be at most {limit}, the most one cyberchef.bake job may write"
        raise ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=msg, details={"field": _MAX_BYTES_FIELD, "limit": limit})


def _analysis_target(context: McpContext, arguments: dict[str, Any]) -> EvidenceTarget:
    """The artifact: for a file range what ``read_evidence_file`` reads; for a value any registered artifact (06章「入力」)."""
    if "path" in arguments:
        return _validated_file_target(context, arguments)
    return _any_target(context, arguments)


def _derivation_target(context: McpContext, arguments: dict[str, Any]) -> EvidenceTarget:
    """The artifact: for a file range what a derivation reads; for a value any registered artifact."""
    if "path" in arguments:
        return derivable_file_target(context, arguments)
    return _any_target(context, arguments)


def _any_target(context: McpContext, arguments: dict[str, Any]) -> EvidenceTarget:
    """A value in the request reads no file, so the artifact only decides the host and the provenance, whatever its type.

    The artifact is still what a derivation is registered under (``derived_from`` points at it) and what an extraction counts the job
    against, so one that ``extract`` or ``prune-extracted`` would remove is refused while they run, for an analysis too, which
    those operations count as an active job (docs/design/07-job-scheduler.md「入力を消す・置き換える操作」).
    """
    target = open_target(
        context,
        case_id=str(arguments.get("case_id", "")),
        host_id=str(arguments.get("host_id", "")),
        artifact_id=str(arguments.get("artifact_id", "")),
    )
    _refuse_during_extraction(target)
    return target


def _prepare(context: McpContext, target: EvidenceTarget, arguments: dict[str, Any]) -> None:
    """For a file range: the file is a regular file of the artifact, and the range lies inside it (a range past the end is refused, never cut)."""
    if "path" not in arguments:
        return
    prepare_file(context, target, arguments)
    request = _request(arguments, context)
    file = resolve_inside(target, check_relative_path(str(arguments["path"])))
    with unreadable_as_failure(target, fallback=file):
        size = file.stat().st_size
    try:
        cyberchef.check_range(request, size, max_file_bytes=int(_settings(context).max_file_bytes))
    except AdhocParamError as exc:
        raise _refused(exc) from exc


def _stored_fields(arguments: dict[str, Any], context: McpContext, *, derivation: bool) -> dict[str, Any]:
    """What ``job.json`` keeps beside the request (which holds the recipe and a value): the path, and the bounds the detached worker runs under.

    A derivation job also carries ``max_bytes`` like every derivation job does (it is what marks one), the same value as its output bound.
    """
    bound = _output_bound(arguments, context)
    fields: dict[str, Any] = {
        "max_output_bytes": bound,
        "max_memory_mb": int(_settings(context).max_memory_mb),
        "max_output_files": int(_settings(context).max_output_files),
    }
    if derivation:
        fields["max_bytes"] = bound
    if "path" in arguments:
        fields["path"] = "/".join(check_relative_path(str(arguments["path"])))
    return fields


def _path_of(arguments: dict[str, Any]) -> str | None:
    return "/".join(check_relative_path(str(arguments["path"]))) if "path" in arguments else None


def accepted_details(arguments: dict[str, Any], context: McpContext) -> dict[str, Any]:
    """What the acceptance record keeps of the request: the recipe by its operations' names, hash and size, and the input's form."""
    request = _request(arguments, context)
    if "input_ref" in arguments:
        return cyberchef.logged_recipe(request)  # the input is the reference, which the acceptance record keeps as such
    return {**cyberchef.logged_recipe(request), "input": cyberchef.logged_input(request, path=_path_of(arguments))}


def _job_limits(context: McpContext, _arguments: dict[str, Any]) -> JobLimits:
    settings = _settings(context)
    return JobLimits(context.mcp_config.mcp.adhoc.files.max_concurrent, settings.timeout_seconds, settings.max_rows)


def _kind(operation: str, target: Any, *, derivation: bool) -> JobKind:  # noqa: ANN401 -- the target resolver of the kind
    return JobKind(
        operation=operation,
        validate=lambda arguments, context: _validated(arguments, context, derivation=derivation),
        validate_files=None,
        require_launchable=lambda _context, _arguments, _prepared, _job: None,
        stored_fields=lambda arguments, context: _stored_fields(arguments, context, derivation=derivation),
        available=available,
        unavailable_message=_unavailable_message,
        limits=_job_limits,
        target=target,
        prepare=_prepare,
        unit=InputUnit.FILE,
        accepted_details=accepted_details,
    )


#: ``cyberchef.bake`` as an analysis (rows of text) and as a derivation (a ``derived_files``): both counted with the file jobs.
ANALYSIS_JOB = _kind(ANALYSIS, _analysis_target, derivation=False)
DERIVATION_JOB = _kind(DERIVATION, _derivation_target, derivation=True)


#: The denial that carries an operation id although no job exists: the acceptance record could not be written, so the job was removed.
_NOT_ACCEPTED = "E_OPERATION_NOT_ACCEPTED"


def _was_accepted(outcome: BaseModel | ToolFailure) -> bool:
    """Whether the request was accepted: it was, or it failed after a job was made and published for it (the failure then names the operation).

    An id in the failure does not prove it: ``E_OPERATION_NOT_ACCEPTED`` names the id it had allocated for a job it then removed.
    """
    if not isinstance(outcome, ToolFailure):
        return True
    error = outcome.error_object
    return error.error_code != _NOT_ACCEPTED and error.details.get("operation_id") is not None


def _logged_arguments(arguments: dict[str, Any], context: McpContext, *, accepted: bool) -> dict[str, Any]:
    """The request as the access log keeps it: no recipe body and no value.

    The operations' names are kept only when the request was accepted; a refused request, whatever refused it, has only their count
    (a name is a string the caller chose).
    """
    logged: dict[str, Any] = {}
    if isinstance(arguments.get("tool"), str):
        logged["tool"] = _bounded(arguments["tool"])
    if isinstance(arguments.get("path"), str):
        logged["path"] = _bounded(arguments["path"])
    args = arguments.get("args")
    recipe = args.get("recipe") if isinstance(args, dict) else None
    try:
        request = _request(arguments, context) if accepted else None
    except ToolFailure:
        request = None
    if request is not None:
        logged |= cyberchef.logged_recipe(request)
        if "input_ref" not in arguments:
            logged["input"] = cyberchef.logged_input(request, path=logged.get("path"))
    elif isinstance(recipe, list):
        logged["operation_count"] = len(recipe)
    if "input_ref" in arguments:
        logged["input_ref"] = input_ref.logged(arguments["input_ref"])
    if "basis" in arguments:
        logged["basis"] = _logged_basis(arguments["basis"])
    return logged


def audit_cyberchef_start(context: McpContext, arguments: dict[str, Any], outcome: BaseModel | ToolFailure, *, derivation: bool) -> AccessEntry:
    """The ``adhoc_query`` entry of a ``cyberchef.bake`` request: ``tool`` is ``cyberchef``, and the recipe and a value are never recorded."""
    return audit_start(
        context,
        arguments,
        outcome,
        table={},
        extra_keys=("max_bytes",) if derivation else (),
        tool_name=cyberchef.TOOLS_KEY,
        file_job=True,
        logged=_logged_arguments(arguments, context, accepted=_was_accepted(outcome)),
    )
