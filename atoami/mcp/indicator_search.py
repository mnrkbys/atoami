# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF001 -- the tool description is the catalog's own Japanese string
"""``start_indicator_search``: accept a search of the whole case and start its worker (docs/mcp/06「受理・実行・記録」)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import shutil
from typing import TYPE_CHECKING, Any

from atoami.config import DEFAULT_TOOLS_CONFIG_PATH, current_platform, load_tool_path
from atoami.core.adhoc_jobs import SEARCH_OPERATION, accept_lock, create_job, find_active_jobs, is_search, job_dir, purge_expired_jobs
from atoami.core.adhoc_launch import AcceptedJob, StartFailure, WorkerStartError, start_worker
from atoami.core.case import load_case_manifest
from atoami.core.operation_log import append_operation_accepted
from atoami.core.resolver import resolve_case_tasks
from atoami.core.run_lock import read_lock_holder
from atoami.core.spawn import new_operation_id
from atoami.indicators import values
from atoami.indicators.job import TIMEOUT_SECONDS
from atoami.indicators.plan import holder_unknown
from atoami.mcp.access_log import AccessRequestScope
from atoami.mcp.adhoc_memory import StartMemoryPluginResult, audit_start
from atoami.mcp.catalog import existing_case_dir
from atoami.mcp.errors import ToolFailure, disk_full_failure
from atoami.mcp.tools import AUDITED_READ_ANNOTATIONS, CASE_ID_PROPERTY, ToolSpec
from atoami.runners.catalog import runner_accepted_artifact_types, runner_input_refusal

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic import BaseModel

    from atoami.mcp.access_log import AccessEntry
    from atoami.mcp.context import McpContext

_WORKER_MODULE = "atoami.indicators.job"
_LOGGED_TOOL = "ripgrep"
#: Operations that take what a search reads away from under it (06章「受理の条件」); ``extract`` is not one, the search then skips what it derives.
_REFUSED_HOLDERS = frozenset({"delete-case", "delete-host", "delete-artifact", "replace-artifact", "prune-extracted"})
_EXTRACT = "extract"


def _require_rg(context: McpContext) -> None:
    config = context.tools_config_path or DEFAULT_TOOLS_CONFIG_PATH
    try:
        path = load_tool_path(config, "rg", missing_error="E_CONFIG_TOOL_RG_REQUIRED")
    except (OSError, ValueError, TypeError):
        path = None
    if path is None or not path.is_file():
        raise ToolFailure(
            error_code="E_ADHOC_TOOL_UNAVAILABLE", message="ripgrep (tools.rg) is not available; install it with setup-tools", details={"tool": "rg"}
        )


def _indicators(arguments: dict[str, Any]) -> list[values.Indicator]:
    entries = arguments.get("indicators")
    if not isinstance(entries, list) or not 1 <= len(entries) <= values.MAX_INDICATORS:
        raise ToolFailure(
            error_code="E_ADHOC_PARAM_INVALID",
            message=f"indicators must be an array of 1 to {values.MAX_INDICATORS} objects",
            details={"field": "indicators"},
        )
    try:
        return values.interpret(entries)
    except values.IndicatorError as exc:
        raise ToolFailure(
            error_code="E_ADHOC_PARAM_INVALID", message=f"indicators[{exc.index}]: {exc}", details={"field": "indicators", "index": exc.index}
        ) from exc


def _expected_tasks(context: McpContext, case_dir: Path) -> list[list[str]]:
    """What ``start_analysis`` of the whole case would run now; a source a task would make and has not is ``not_analyzed``."""
    manifest = load_case_manifest(case_dir / "case.yaml", require_inputs=False)
    resolution = resolve_case_tasks(
        manifest,
        context.runtime_config,
        case_dir=case_dir,
        runner_artifact_types=runner_accepted_artifact_types(),
        platform=current_platform(),
        runner_input_refusal=runner_input_refusal,
    )
    return sorted([task.host_id, task.artifact_id, task.capability, task.runner_name] for task in resolution.runnable_tasks)


def _refused_holder(case_dir: Path) -> bool:
    """Refuse while an operation that removes what would be read holds the case; returns whether ``extract`` does."""
    holder = read_lock_holder(case_dir)
    if holder is None:
        return False
    if holder_unknown(holder):
        # It may be one of the operations refused below.
        raise ToolFailure(
            error_code="E_QUERY_LOCK_UNREADABLE",
            message=(
                "the run lock of the case exists but cannot be read, so whether an operation is changing the case cannot be told; "
                "ask the investigator on the analysis host to check for a running operation"
            ),
            details={"required_operation": "operator_intervention"},
        )
    operation = holder["operation"]
    if operation in _REFUSED_HOLDERS:
        raise ToolFailure(
            error_code="E_STATE_CONFLICT_RUNNING",
            message=f"a {operation} operation is changing the case right now; wait for it to finish, then retry",
            details={"running_operation_id": holder.get("operation_id")},
        )
    return operation == _EXTRACT


def _start_search(context: McpContext, arguments: dict[str, Any]) -> StartMemoryPluginResult:
    indicators = _indicators(arguments)
    _require_rg(context)
    case_id = str(arguments.get("case_id", ""))
    case_dir = existing_case_dir(context.cases_dir, case_id)
    not_found = ToolFailure(
        error_code="E_QUERY_CASE_NOT_FOUND",
        message=f"case {case_id!r} does not exist; call list_cases for the registered cases",
        details={"case_id": case_id},
    )
    if case_dir is None:
        raise not_found
    purge_expired_jobs(case_dir, case_id=case_id, actor_username=context.actor_username)
    try:
        with accept_lock(case_dir):
            skips_extraction = _refused_holder(case_dir)
            active = find_active_jobs(case_dir, include=is_search)
            if active:
                raise ToolFailure(
                    error_code="E_ADHOC_JOB_LIMIT",
                    message="the case already has a running indicator search; wait for it with get_operation_status, then retry",
                    details={"running_operation_ids": active, "max_concurrent": 1},
                )
            expected = _expected_tasks(context, case_dir)
            operation_id = new_operation_id()
            job = create_job(
                case_dir,
                operation_id=operation_id,
                host_id=None,
                artifact_id=None,
                operation=SEARCH_OPERATION,
                tool=SEARCH_OPERATION,
                args={"indicators": [indicator.to_json() for indicator in indicators]},
                extra={
                    "expected": expected,
                    "skips_extraction": skips_extraction,
                    "max_pattern_length": context.mcp_config.mcp.evidence_access.search.max_pattern_length,
                },
            )
            warning = append_operation_accepted(
                case_dir=case_dir,
                case_id=case_id,
                operation=SEARCH_OPERATION,
                operation_id=operation_id,
                actor_username=context.actor_username,
                actor_origin=context.actor_origin,
                actor_client=context.actor_client,
            )
            if warning is not None:
                # Nothing may accept what the operation log cannot show; the job never went public.
                shutil.rmtree(job_dir(case_dir, operation_id), ignore_errors=True)
                raise ToolFailure(
                    error_code="E_OPERATION_NOT_ACCEPTED",
                    message=f"the acceptance record could not be stored: {warning}",
                    details={"operation_id": operation_id},
                )
    except FileNotFoundError as exc:
        raise not_found from exc
    _launch(context, case_dir, case_id, operation_id)
    return StartMemoryPluginResult(operation_id=operation_id, accepted_at=str(job["accepted_at"]), warnings=[])


def _launch(context: McpContext, case_dir: Path, case_id: str, operation_id: str) -> None:
    def resource_failure(exc: OSError) -> StartFailure | None:
        full_disk = disk_full_failure(exc, case_dir)
        if full_disk is None:
            return None
        body = full_disk.error_object
        return StartFailure(body.error_code, body.message, body.details)

    try:
        start_worker(
            AcceptedJob(case_dir, case_id, operation_id, context.actor_username, context.actor_origin),
            tools_config_path=context.tools_config_path or DEFAULT_TOOLS_CONFIG_PATH,
            timeout_seconds=TIMEOUT_SECONDS,
            max_rows=None,
            resource_failure=resource_failure,
            module=_WORKER_MODULE,
        )
    except WorkerStartError as exc:
        failure = exc.failure
        raise ToolFailure(
            error_code=failure.error_code, message=failure.message, details={**failure.details, "operation_id": operation_id}
        ) from exc.__cause__


def _logged(arguments: dict[str, Any]) -> dict[str, Any]:
    """What the access log keeps of a request: how many values it named and a hash of them, never the values."""
    entries = arguments.get("indicators")
    named = [entry.get("value") if isinstance(entry, dict) else None for entry in entries] if isinstance(entries, list) else []
    encoded = json.dumps(named, ensure_ascii=True, default=repr).encode("ascii")
    return {"tool": SEARCH_OPERATION, "indicator_count": len(named), "indicators_sha256": hashlib.sha256(encoded).hexdigest()}


def audit_indicator_search(context: McpContext, arguments: dict[str, Any], outcome: BaseModel | ToolFailure) -> AccessEntry:
    entry = audit_start(
        context,
        {"case_id": arguments.get("case_id", "")},
        outcome,
        table={},
        tool_name=_LOGGED_TOOL,
        logged=_logged(arguments),
    )
    return dataclasses.replace(entry, requested_scope=AccessRequestScope.CASE)


START_INDICATOR_SEARCH_TOOL = ToolSpec(
    name="start_indicator_search",
    description=(
        "多数のIOC（IP・ドメイン・URL・ハッシュ・ファイル名・パス・その他の文字列）を、ケースの全ホストの解析結果・抽出済みの文字列・`file_collection`のテキストのファイルから一度に探すジョブを開始する。\n"
        "値は `indicators` に並べる。`hxxp`・`[.]` 等の表記は元に戻し、重複を除く。`type` を省くと値の形から決めるので、拡張子と紛れるドメイン（`.zip` 等）やスラッシュを含む文字列は指定する。\n"
        "テキストのファイルは gzip・bzip2・xz も展開して読む。アーカイブ、バイナリ、ほかの型のアーティファクトのファイルは走査せず、`source` の行に示す。\n"
        "処理は非同期で、受理と同時に `operation_id` を返す。`get_operation_status` が `completed` になったら `get_adhoc_result` で読む。\n"
        '結果は、値の行（`row_type: "value"`）、走査した・できなかった資料の行（`source`）、一致の行（`match`）の順に並ぶ。\n'
        "値の行の `status` は `found`・`partial`（探すはずの資料の一部を探せなかった）・`not_searchable`（その値を持ちうる資料が無かった）・`not_found`。**`not_found` は、`source` の行で `searched` の資料の中に無かったことだけを示す。** メモリと未確保領域の文字列はASCIIだけで切れ目もあり、0件は弱い根拠である。\n"
        "一致の行の `query` で、当たった行へ進む（境界を見ないので、一致より広い行も返りうる）。"
    ),
    properties={
        "case_id": CASE_ID_PROPERTY,
        "indicators": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"value": {"type": "string"}, "type": {"type": "string", "enum": list(values.TYPES)}},
                "required": ["value"],
            },
        },
    },
    required=("case_id", "indicators"),
    result_model=StartMemoryPluginResult,
    handler=_start_search,
    annotations=AUDITED_READ_ANNOTATIONS,
    audit=audit_indicator_search,
)
