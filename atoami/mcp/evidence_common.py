# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What the three evidence tools share: the availability switch and the access-log entry of a call.

docs/mcp/06-evidence-access.md「アクセスログ」「失敗した参照の記録」. A refused or failed reference is recorded as
well as a served one: "someone tried to reach evidence and could not" is the more valuable fact, so the entry is
built from what the caller *asked for* and from what was resolved only as far as the call got.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from atoami.mcp.access_log import (
    AccessEntry,
    AccessEventType,
    AccessFailurePhase,
    AccessRequestScope,
    AccessResultStatus,
    _bounded,
)
from atoami.mcp.errors import ToolFailure

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import BaseModel

    from atoami.mcp.context import McpContext

#: error code -> (result status, failure phase), the table of 06章「失敗した参照の記録」.
_FAILURES: dict[str, tuple[AccessResultStatus, AccessFailurePhase]] = {
    "E_EVIDENCE_ACCESS_DISABLED": (AccessResultStatus.DENIED, AccessFailurePhase.ACCESS_DENIED),
    "E_EVIDENCE_PATH_INVALID": (AccessResultStatus.DENIED, AccessFailurePhase.INPUT_INVALID),
    "E_EVIDENCE_NOT_FOUND": (AccessResultStatus.ERROR, AccessFailurePhase.TARGET_NOT_FOUND),
    "E_EVIDENCE_NOT_MATERIALIZED": (AccessResultStatus.ERROR, AccessFailurePhase.NOT_MATERIALIZED),
    "E_INPUT_HASH_MISMATCH": (AccessResultStatus.DENIED, AccessFailurePhase.INTEGRITY_FAILED),
    "E_EVIDENCE_BINARY_NOT_READABLE": (AccessResultStatus.ERROR, AccessFailurePhase.READ_FAILED),
    "E_EVIDENCE_TOO_LARGE": (AccessResultStatus.DENIED, AccessFailurePhase.INPUT_INVALID),
    "E_EVIDENCE_DECODE_FAILED": (AccessResultStatus.ERROR, AccessFailurePhase.READ_FAILED),
    "E_EVIDENCE_SEARCH_TIMEOUT": (AccessResultStatus.ERROR, AccessFailurePhase.READ_FAILED),
    "E_EVIDENCE_UNREADABLE": (AccessResultStatus.ERROR, AccessFailurePhase.READ_FAILED),
    "E_RESOURCE_EXHAUSTED": (AccessResultStatus.ERROR, AccessFailurePhase.READ_FAILED),
    "E_ADHOC_TOOL_UNAVAILABLE": (AccessResultStatus.ERROR, AccessFailurePhase.TOOL_UNAVAILABLE),
    "E_ADHOC_PARAM_INVALID": (AccessResultStatus.DENIED, AccessFailurePhase.INPUT_INVALID),
    "E_ADHOC_REF_INVALID": (AccessResultStatus.DENIED, AccessFailurePhase.INPUT_INVALID),
    "E_ADHOC_TIMEOUT": (AccessResultStatus.ERROR, AccessFailurePhase.EXECUTION_FAILED),
    "E_ADHOC_RESULT_TOO_LARGE": (AccessResultStatus.DENIED, AccessFailurePhase.EXECUTION_FAILED),
    "E_ADHOC_MEMORY_NOT_ANALYZED": (AccessResultStatus.ERROR, AccessFailurePhase.TOOL_UNAVAILABLE),
    "E_ADHOC_JOB_LIMIT": (AccessResultStatus.DENIED, AccessFailurePhase.EXECUTION_FAILED),
    "E_ADHOC_RESULT_NOT_READY": (AccessResultStatus.ERROR, AccessFailurePhase.READ_FAILED),
    "E_ADHOC_RESULT_UNAVAILABLE": (AccessResultStatus.ERROR, AccessFailurePhase.READ_FAILED),
    "E_ADHOC_RESULT_DELETED": (AccessResultStatus.ERROR, AccessFailurePhase.NOT_MATERIALIZED),
    "E_STATE_CONFLICT_RUNNING": (AccessResultStatus.DENIED, AccessFailurePhase.ACCESS_DENIED),
    "E_OPERATION_NOT_ACCEPTED": (AccessResultStatus.ERROR, AccessFailurePhase.EXECUTION_FAILED),
    "E_OPERATION_WORKER_SPAWN_FAILED": (AccessResultStatus.ERROR, AccessFailurePhase.EXECUTION_FAILED),
    "E_OPERATION_WORKER_EXITED_BEFORE_START": (AccessResultStatus.ERROR, AccessFailurePhase.EXECUTION_FAILED),
    "E_QUERY_INVALID_PARAM": (AccessResultStatus.DENIED, AccessFailurePhase.INPUT_INVALID),
    "E_QUERY_CURSOR_INVALID": (AccessResultStatus.DENIED, AccessFailurePhase.INPUT_INVALID),
    "E_QUERY_STORE_BUSY": (AccessResultStatus.ERROR, AccessFailurePhase.READ_FAILED),
    "E_QUERY_STORE_CHANGED": (AccessResultStatus.ERROR, AccessFailurePhase.READ_FAILED),
    "E_QUERY_LOCK_UNREADABLE": (AccessResultStatus.ERROR, AccessFailurePhase.READ_FAILED),
    "E_QUERY_TOOL_UNAVAILABLE": (AccessResultStatus.ERROR, AccessFailurePhase.TOOL_UNAVAILABLE),
    "E_QUERY_CASE_NOT_FOUND": (AccessResultStatus.ERROR, AccessFailurePhase.TARGET_NOT_FOUND),
    "E_INPUT_NOT_FOUND": (AccessResultStatus.ERROR, AccessFailurePhase.TARGET_NOT_FOUND),
    "E_INTERNAL": (AccessResultStatus.ERROR, AccessFailurePhase.READ_FAILED),
}
_DEFAULT_FAILURE = (AccessResultStatus.ERROR, AccessFailurePhase.INPUT_INVALID)

#: Phases that end before the artifact was resolved: the entry then carries only what was asked for.
_UNRESOLVED = frozenset({AccessFailurePhase.INPUT_INVALID, AccessFailurePhase.TARGET_NOT_FOUND, AccessFailurePhase.ACCESS_DENIED})


def require_enabled(context: McpContext) -> None:
    """Refuse the call when the operator has switched evidence access off; the tool stays listed (the list is static)."""
    if not context.mcp_config.mcp.evidence_access.enabled:
        raise ToolFailure(
            error_code="E_EVIDENCE_ACCESS_DISABLED",
            message="evidence access is switched off on this server (mcp.evidence_access.enabled)",
        )


def audit_evidence(
    event_type: AccessEventType,
    *,
    logged_arguments: tuple[str, ...],
    tool: str | Callable[[dict[str, Any]], str] | None = None,
    # The outcome is the result model of the tool the audit belongs to, so each ``success`` reads its own fields.
    success: Callable[[McpContext, dict[str, Any], Any], dict[str, Any]],
    scope: Callable[[dict[str, Any]], AccessRequestScope] = lambda _arguments: AccessRequestScope.ARTIFACT,
) -> Callable[[McpContext, dict[str, Any], BaseModel | ToolFailure], AccessEntry]:
    """Build the ``audit`` of a tool: an allowlist of logged arguments, and what a success adds to the entry."""

    def build(context: McpContext, arguments: dict[str, Any], outcome: BaseModel | ToolFailure) -> AccessEntry:
        host_id, artifact_id = arguments.get("host_id"), arguments.get("artifact_id")
        common: dict[str, Any] = {
            "case_id": arguments.get("case_id", ""),
            "event_type": event_type,
            "requested_scope": scope(arguments),
            "actor_username": context.actor_username,
            "actor_origin": context.actor_origin,
            "actor_client": context.actor_client,
            "requested_host_id": host_id,
            "requested_artifact_id": artifact_id,
            "relative_path": arguments.get("path"),
            # The external tool an ad-hoc query tried to start is recorded even when it never started (3.7節).
            "tool": tool(arguments) if callable(tool) else tool,
            # An allowlist, never "everything but": what is not named cannot reach the log.
            "args": {
                key: _bounded(arguments[key]) if isinstance(arguments[key], str) else arguments[key] for key in logged_arguments if key in arguments
            },
        }
        if isinstance(outcome, ToolFailure):
            error = outcome.error_object
            status, phase = _FAILURES.get(error.error_code, _DEFAULT_FAILURE)
            resolved = phase not in _UNRESOLVED
            return AccessEntry(
                **common,
                result_status=status,
                failure_phase=phase,
                host_id=host_id if resolved else None,
                artifact_id=artifact_id if resolved else None,
                # The measured hash is the only trace of what the evidence became (3.7節).
                sha256=error.details.get("actual_sha256") if phase is AccessFailurePhase.INTEGRITY_FAILED else None,
                # What a search had found before it was cut off (3.7節: recorded when there is one).
                result_count=error.details.get("matches_found"),
                tool_version=error.details.get("tool_version"),
                error_code=error.error_code,
                message=error.message,
            )
        # What a success reports about the tool (a response that names the readers it used) replaces the name given up front.
        return AccessEntry(**{**common, "result_status": AccessResultStatus.SUCCESS, "host_id": host_id, **success(context, arguments, outcome)})

    return build
