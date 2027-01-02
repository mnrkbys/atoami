# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The worker that runs one accepted ad-hoc job (docs/mcp/06-evidence-access.md「ジョブの実行」, docs/design/09-result-store.md「adhoc/」).

Started detached by ``start_adhoc_analysis`` or ``start_adhoc_derivation`` with ``python -m atoami.runners.memory.adhoc_worker`` -- not a
CLI subcommand, because a worker the operator can launch by hand would run jobs the accept lock never published.

What every job shares is here: it takes the job lock without waiting, starts only what ``worker_start_check`` still allows,
records the start, runs the job's body, leaves the finish fields in ``job.json`` and one finish record, and only then releases
the lock (:func:`_run_locked`). The body is one of three, chosen by the job's operation and its tool's declaration:

* an analysis of a ``memory_dir`` (:func:`_execute_job`): verifies the image and the page files it hands to Volatility and
  streams the plugin's ``typedjsonl`` into ``result.jsonl`` line by line; its records are ``adhoc_analysis_start`` and
  ``adhoc_analysis_finish``;
* a dump job (:func:`_execute_dump_job`; the one whose ``job.json`` holds ``max_bytes``): runs Volatility into ``files/``, holds
  the output to that cap, and promotes it into a ``derived_files`` artifact (docs/mcp/06-evidence-access.md「Volatilityによるファイルのダンプ」);
  its records are ``adhoc_derivation_start`` and ``adhoc_derivation_finish``;
* an analysis of one file of an artifact (:func:`_execute_file_job`, the body in :mod:`atoami.runners.files.file_job`):
  verifies that file and stores the rows of the tool run on it, with the same records as an analysis of a ``memory_dir``.
"""

from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import shutil
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.config import load_tool_path
from atoami.core.adhoc_jobs import (
    WorkerStart,
    accept_lock,
    job_dir,
    job_lock_path,
    read_job,
    result_jsonl_path,
    update_job,
    worker_start_check,
)
from atoami.core.case import find_artifact, find_host, load_case_manifest, resolve_artifact_path
from atoami.core.dump_promotion import measure_output, promote_dump
from atoami.core.failure import (
    LOCATION_CASE,
    LOCATION_TEMP,
    error_code_from_message,
    full_disk_message,
    locate_full_place,
    out_of_memory_reason,
    pyinstaller_temp_candidates,
    pyinstaller_temp_directory,
    temp_directory,
)
from atoami.core.integrity import UnreadableInputError, sha256_of_file
from atoami.core.operation_control import bind_current_operation, clear_cancel_request, current_operation_canceled
from atoami.core.operation_log import append_operation_entry
from atoami.core.output_links import require_no_links
from atoami.core.server_log import configure_logging
from atoami.mcp.adhoc_catalog import is_file_job
from atoami.mcp.evidence_target import EvidenceTarget, check_relative_path, evidence_unreadable, resolve_inside, verify_files
from atoami.runners.file_lock import try_hold_exclusive
from atoami.runners.files import capa, carve, cyberchef, floss, outlook_attachment, sevenzip, speakeasy, speakeasy_dump, speakeasy_job, yara_rule_sets
from atoami.runners.files.cyberchef_files import hash_file
from atoami.runners.files.cyberchef_files import place as place_items
from atoami.runners.files.cyberchef_job import BakeOutput, run_bake
from atoami.runners.files.cyberchef_job import run_analysis as run_cyberchef_analysis
from atoami.runners.files.cyberchef_ops import sanitise
from atoami.runners.files.file_job import run_file_job, verified_input
from atoami.runners.files.outlook_attachment_job import run_attachment as run_outlook_attachment
from atoami.runners.files.ref_input import StagedInput, referenced_input
from atoami.runners.files.sevenzip_job import run_extract as run_sevenzip_extract
from atoami.runners.files.sevenzip_job import run_list as run_sevenzip_list
from atoami.runners.files.speakeasy_job import run_analysis as run_speakeasy_analysis
from atoami.runners.files.speakeasy_job import run_emulation as run_speakeasy_emulation
from atoami.runners.memory import memprocfs_owner, memprocfs_regions, memprocfs_yara
from atoami.runners.memory.adhoc import (
    COVERAGE_FILE_PLUGINS,
    COVERAGE_FILENAME,
    MEMMAP_PLUGIN,
    STRING_MAPPINGS_HEADER,
    STRINGS_FILENAME,
    VADINFO_PLUGIN,
    AdhocJobFailure,
    build_adhoc_command,
    build_dump_command,
    convert_adhoc_rows,
    read_coverage_file,
    require_job_file,
    sha256_of_job_file,
    typedjsonl_records,
    unowned_string_record,
    validate_strings_files,
    write_strings_file,
)
from atoami.runners.memory.convert import E_SCHEMA_MISMATCH
from atoami.runners.memory.dump_job import (
    E_ADHOC_DUMP_NOTHING_WRITTEN,
    ROWS_FILENAME,
    DumpRows,
    absent_pages_of,
    delete_output,
    dump_failures,
    files_dir,
    measure_absent_pages,
    memmap_absent_pages,
    output_size,
    run_dump,
    too_large,
    write_dump_manifest,
)
from atoami.runners.memory.inputs import MemoryInputs, has_hibernation_main_image, scanned_files
from atoami.runners.memory.memprocfs import DRIVER_PATH, MemProcFSInputs, MemProcFSRunner, resolve_memprocfs_inputs
from atoami.runners.memory.unsupported import unsupported_reason
from atoami.runners.memory.volatility import VolatilityRunner, resolve_job_inputs
from atoami.runners.strings.expand import expanded_files
from atoami.runners.tool_exec import require_tool, run_tool_streaming
from atoami.version import get_version

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from atoami.core.dump_promotion import MeasuredOutput

#: The tool key in ``tools.yaml`` and the name failures are worded under, as in the analysis runner.
TOOL_NAME = "volatility3"

#: The failure the finish carries when the worker hit something no error code models (docs/design/14-quality-and-ops.md 14.2).
E_INTERNAL = "E_INTERNAL"
_E_ADHOC_PARAM_INVALID = "E_ADHOC_PARAM_INVALID"
_E_ADHOC_RULES_INVALID = "E_ADHOC_RULES_INVALID"
_E_ADHOC_TOOL_UNAVAILABLE = "E_ADHOC_TOOL_UNAVAILABLE"

#: A job that ran out of space on the case filesystem ends with this (docs/design/14-quality-and-ops.md 14.2節「容量不足の判定」, ADR-0089).
E_ADHOC_TIMEOUT = "E_ADHOC_TIMEOUT"
E_DISK_FULL = "E_DISK_FULL"
E_RESOURCE_EXHAUSTED = "E_RESOURCE_EXHAUSTED"

#: How the finish words the two ends the worker reaches by its own decision (docs/design/14-quality-and-ops.md 14.2 CANCEL).
E_CANCELED_BY_USER = "E_CANCELED_BY_USER"


class AdhocJobEnd(StrEnum):
    """How :func:`run_adhoc_job` ended, which is what the module entry maps onto an exit code."""

    LOCKED = "locked"
    NOT_STARTED = "not_started"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True)
class AdhocJobResult:
    """The end of one worker run and, when it failed, the ``error_code`` the finish record carries."""

    end: AdhocJobEnd
    error_code: str | None = None


@dataclass
class _RunState:
    """What the run learned so far, which is what the finish fields and the finish record report."""

    tool_version: str | None = None
    input_sha256: str | None = None
    #: The sha256 of the rules a ``yara_x.scan`` job compiled from a rule set; ``None`` for a job that gave its own rules.
    rule_set_sha256: str | None = None
    #: A ``yara_x.scan`` job over a directory: its input is the files below it (``file_count``, ``total_bytes``), not one file's sha256.
    scanned_directory: bool = False
    #: A job that reads many files and reports each (``prefetch.*``): the ``coverage`` of its result, kept in ``job.json`` (06章「結果の網羅性」).
    coverage: dict[str, Any] | None = None
    columns: list[dict[str, str]] = field(default_factory=list)
    result_count: int = 0
    truncated: bool = False
    #: The size and sha256 of the finished ``result.jsonl``; ``None`` until an analysis job has stored it whole.
    result_bytes: int | None = None
    result_sha256: str | None = None
    #: A dump job'"'"'s end: the artifact it registered (``None`` when it wrote no file), what it wrote, how it was numbered.
    dump_artifact_id: str | None = None
    file_count: int = 0
    total_bytes: int = 0
    assignment: dict[str, Any] | None = None
    #: What a dump could not write: its count, its targets and the plugin's log lines; ``None`` when every target was written (06章「書き出せなかった対象」).
    dump_failures: dict[str, Any] | None = None
    #: The machine-readable facts of a failure the worker named (an over-large dump'"'"'s ``max_bytes``), kept in the finish record.
    failure_details: dict[str, Any] = field(default_factory=dict)
    #: ``cyberchef.bake``: what ``job.json`` also gets at the finish (the range its input was), and the facts the finish record adds (the output's sha256).
    extra_fields: dict[str, Any] = field(default_factory=dict)
    facts: dict[str, Any] = field(default_factory=dict)


def run_adhoc_job(  # noqa: PLR0913 -- the worker's whole address: where the job is and which server settings it must honor
    case_dir: Path,
    operation_id: str,
    *,
    tools_config_path: Path,
    actor_username: str,
    actor_origin: str,
    timeout_seconds: float,
    max_rows: int,
    now: datetime | None = None,
) -> AdhocJobResult:
    """Run the job accepted for ``operation_id``, end to end; safe to call twice for one job.

    ``tools_config_path`` is the ``tools.yaml`` the server loaded. ``timeout_seconds`` and ``max_rows`` are
    the server's ``mcp.adhoc.memory`` values: the server holds that section, so it hands both to the worker
    rather than the worker reading a configuration file of its own.
    """
    try:
        with try_hold_exclusive(job_lock_path(case_dir, operation_id)) as held:
            if not held:
                return AdhocJobResult(AdhocJobEnd.LOCKED)
            result = _run_locked(
                case_dir,
                operation_id,
                tools_config_path=tools_config_path,
                actor_username=actor_username,
                actor_origin=actor_origin,
                timeout_seconds=timeout_seconds,
                max_rows=max_rows,
                now=now,
            )
    except FileNotFoundError:
        # The case or its adhoc/ directory is gone: the job was deleted while this worker was
        # still getting here, and the operation's outcome belongs to whoever deleted it.
        return AdhocJobResult(AdhocJobEnd.NOT_STARTED)
    if result.end in (AdhocJobEnd.COMPLETED, AdhocJobEnd.FAILED):
        # A request filed after this worker's last check would otherwise outlive the job it
        # addressed, and a stale request is exactly what 07章 forbids; after the release only a
        # cancel that races this return can still land, and the cancel side answers by state.
        clear_cancel_request(case_dir, operation_id)
    return result


def _run_locked(  # noqa: PLR0913 -- one parameter per thing the caller handed the worker
    case_dir: Path,
    operation_id: str,
    *,
    tools_config_path: Path,
    actor_username: str,
    actor_origin: str,
    timeout_seconds: float,
    max_rows: int,
    now: datetime | None,
) -> AdhocJobResult:
    """Do the work the job lock bought: start check, start record, run, finish fields, finish record."""
    bind_current_operation(case_dir=case_dir, operation_id=operation_id)
    with accept_lock(case_dir):
        # A job that has already started has a worker (or had one): starting it again would run the
        # tool a second time, rewrite result.jsonl, and leave a second finish under one operation_id.
        # An abandoned one is left to the start check below, which writes the record of its abandonment
        # if the process that wrote ``abandoned_at`` died before it did.
        started = read_job(case_dir, operation_id)
        if started is not None and any(key in started for key in ("started_at", "finished_at")):
            return AdhocJobResult(AdhocJobEnd.NOT_STARTED)
        start = worker_start_check(
            case_dir, case_id=case_dir.name, operation_id=operation_id, actor_username=actor_username, actor_origin=actor_origin, now=now
        )
    if start is not WorkerStart.STARTED:
        # Gone or abandoned: both left their own answer in job.json, and an operation that
        # never reached Volatility gets no adhoc_analysis_start (docs/design/09-result-store.md).
        return AdhocJobResult(AdhocJobEnd.NOT_STARTED)
    job = read_job(case_dir, operation_id)
    if job is None:
        return AdhocJobResult(AdhocJobEnd.NOT_STARTED)

    operation = _operation_of(job)
    _record_job_event(case_dir, job, event=f"{operation}_start", actor_username=actor_username, actor_origin=actor_origin)
    state = _RunState()
    error_code: str | None = None
    message: str | None = None
    try:
        _execute_body(
            case_dir, operation_id, job, tools_config_path=tools_config_path, timeout_seconds=timeout_seconds, max_rows=max_rows, state=state
        )
    except AdhocJobFailure as exc:
        error_code, message = exc.error_code, str(exc)
        state.failure_details = exc.details
    except Exception as exc:  # noqa: BLE001 -- whatever escaped the run is the job's failure: the finish must say E_INTERNAL, not leave an unfinished job
        error_code, message = classify_failure(exc, tool=job["tool"], case_dir=case_dir, details=state.failure_details)
    if error_code is None:
        try:
            _write_finish_fields(case_dir, operation_id, state, dump=operation == "adhoc_derivation", now=now)
        except OSError as exc:
            # job.json did not take the finish: the run cannot publish a completed it cannot show.
            error_code, message = classify_failure(exc, tool=job["tool"], case_dir=case_dir, details=state.failure_details)
            if error_code != E_DISK_FULL:
                error_code, message = E_INTERNAL, str(exc)
    else:
        # The failed job's record matters even when job.json itself could not be rewritten.
        with contextlib.suppress(OSError):
            _write_finish_fields(case_dir, operation_id, state, dump=operation == "adhoc_derivation", now=now, error_code=error_code)
    # The finish fields went into job.json first, so a get_operation_status that answers completed
    # already sees every field it reads from the finish (docs/mcp/06-evidence-access.md「ジョブの実行」8).
    _record_job_event(
        case_dir,
        job,
        event=f"{operation}_finish",
        result_status="failed" if error_code is not None else "success",
        actor_username=actor_username,
        actor_origin=actor_origin,
        error_code=error_code,
        message=message,
        state=state,
    )
    if error_code is not None:
        return AdhocJobResult(AdhocJobEnd.FAILED, error_code)
    return AdhocJobResult(AdhocJobEnd.COMPLETED)


def _execute_file_derivation(  # noqa: PLR0913 -- the job's coordinates, the tool config, and the run's bound
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    state: _RunState,
) -> None:
    """Run a derivation that reads one file: the artifact's own, or the value an input_ref points at (written to ref-input.bin for the job)."""
    with _reading(case_dir, operation_id, job, state) as reading:
        tool = job.get("tool")
        if tool == sevenzip.EXTRACT_TOOL:
            _execute_sevenzip_derivation(
                case_dir,
                operation_id,
                job,
                reading,
                tools_config_path=tools_config_path,
                timeout_seconds=timeout_seconds,
                state=state,
            )
        elif tool == outlook_attachment.TOOL:
            _execute_outlook_derivation(
                case_dir, operation_id, job, reading, tools_config_path=tools_config_path, timeout_seconds=timeout_seconds, state=state
            )
        elif tool == speakeasy.TOOL:
            _execute_speakeasy_derivation(
                case_dir, operation_id, job, reading, tools_config_path=tools_config_path, timeout_seconds=timeout_seconds, state=state
            )
        elif tool == cyberchef.TOOL:
            _execute_cyberchef_derivation(
                case_dir, operation_id, job, reading, tools_config_path=tools_config_path, timeout_seconds=timeout_seconds, state=state
            )
        else:
            _execute_carve_job(case_dir, operation_id, job, reading, state=state)


def _execute_body(  # noqa: PLR0913 -- the job's coordinates, the tool config, and the two limits
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    max_rows: int,
    state: _RunState,
) -> None:
    """Run the body of the job's kind: a dump, an analysis of one file, or an analysis of a ``memory_dir`` (the module's three bodies)."""
    if _operation_of(job) == "adhoc_derivation" and is_file_job(job):
        # A derivation that reads one file: the artifact's own, or the value an input_ref points at (written to ref-input.bin for the job).
        _execute_file_derivation(case_dir, operation_id, job, tools_config_path=tools_config_path, timeout_seconds=timeout_seconds, state=state)
    elif job.get("tool") == memprocfs_regions.VAD_DUMP_TOOL:
        _execute_memprocfs_vad_dump(case_dir, operation_id, job, tools_config_path=tools_config_path, timeout_seconds=timeout_seconds, state=state)
    elif _operation_of(job) == "adhoc_derivation":
        _execute_dump_job(case_dir, operation_id, job, tools_config_path=tools_config_path, timeout_seconds=timeout_seconds, state=state)
    elif job.get("tool") == memprocfs_regions.PE_HEADERS_TOOL:
        _execute_memprocfs_pe_headers(
            case_dir, operation_id, job, tools_config_path=tools_config_path, timeout_seconds=timeout_seconds, max_rows=max_rows, state=state
        )
    elif job.get("tool") == memprocfs_owner.TOOL:
        _execute_memprocfs_string_owner(
            case_dir, operation_id, job, tools_config_path=tools_config_path, timeout_seconds=timeout_seconds, state=state
        )
    elif job.get("tool") == memprocfs_yara.TOOL:
        _execute_memprocfs_yara(
            case_dir, operation_id, job, tools_config_path=tools_config_path, timeout_seconds=timeout_seconds, max_rows=max_rows, state=state
        )
    elif is_file_job(job):
        _execute_file_job(
            case_dir, operation_id, job, tools_config_path=tools_config_path, timeout_seconds=timeout_seconds, max_rows=max_rows, state=state
        )
    else:
        _execute_job(
            case_dir, operation_id, job, tools_config_path=tools_config_path, timeout_seconds=timeout_seconds, max_rows=max_rows, state=state
        )


@dataclass(frozen=True)
class _Prepared:
    """What both kinds of job have once their inputs are verified: the artifact, what Volatility reads, and the tool."""

    target: EvidenceTarget
    inputs: MemoryInputs
    vol_path: Path
    swap_files: dict[str, str] | None


def _prepare(case_dir: Path, job: dict[str, Any], *, tools_config_path: Path, state: _RunState) -> _Prepared:
    """Resolve the job's ``memory_dir``, verify the image and page files it hands to Volatility, and find the tool."""
    host_id = str(job["host_id"])
    artifact_id = str(job["artifact_id"])
    target = _resolve_target(case_dir, host_id=host_id, artifact_id=artifact_id)
    swap_files = target.metadata.get("swap_files")
    swap_files = swap_files if isinstance(swap_files, dict) else None
    if has_hibernation_main_image(Path(target.root), swap_files=swap_files, resolve=_inside(target)):
        # The same check acceptance made, against the files the job reads.
        msg = "Volatility 3 cannot read a hibernation file, which is the main image of this memory_dir"
        raise AdhocJobFailure(_E_ADHOC_TOOL_UNAVAILABLE, msg)
    require_no_links(case_dir, case_dir / host_id / artifact_id, tree=True)
    inputs = resolve_job_inputs(root=target.root, swap_files=swap_files, output_dir=case_dir / host_id / artifact_id, warnings=[])
    read_files = [inputs.image_path, *[path for path in inputs.swap_paths if path is not None]]
    state.input_sha256 = verify_files(target, read_files)[inputs.image_path]
    vol_path = load_tool_path(
        tools_config_path, TOOL_NAME, missing_error=f"E_CONFIG_TOOL_{TOOL_NAME.upper()}_REQUIRED: config.tools.{TOOL_NAME} is required"
    )
    require_tool(vol_path, TOOL_NAME)
    return _Prepared(target, inputs, vol_path, swap_files)


def _operation_of(job: dict[str, Any]) -> str:
    """The operation a job is, as its acceptance stored it (docs/design/09-result-store.md「adhoc/」)."""
    return str(job["operation"])


@dataclass(frozen=True, slots=True)
class _Reading:
    """What a derivation reads and where it came from: ``target`` and ``read_job`` (whose ``path`` names the file) are read; ``source`` is the artifact it is attributed to.

    For a file of an artifact they are the artifact and the job itself. For an ``input_ref`` the tool reads ``ref-input.bin`` (a target
    whose root is that file), and the source is the artifact the value came from: it decides the host and what the promotion checks.
    """

    target: EvidenceTarget
    read_job: dict[str, Any]
    source: EvidenceTarget
    #: The ref-input.bin of an ``input_ref``; ``None`` for a file of an artifact.
    staged: StagedInput | None = None

    def release(self, progress: _RunState) -> None:
        """End the read before the output is promoted: the referenced value's file is removed first (a failure to remove it fails the job, nothing promoted)."""
        if self.staged is not None:
            self.staged.release(progress)


def _require_ref_fits(job: dict[str, Any], target: EvidenceTarget) -> None:
    """Refuse a range or an offset that lies past the end of the referenced value, as acceptance refuses one past the end of a file.

    The size of a value is known only once it is read, so what acceptance checks against a file is checked here for a reference.
    """
    size = target.root.stat().st_size
    args = job.get("args") or {}
    if job.get("tool") == carve.TOOL and int(args["offset"]) + int(args["length"]) > size:
        msg = f"offset {args['offset']} + length {args['length']} is past the end of the value, which is {size} bytes; the range is not cut to fit"
        raise AdhocJobFailure(_E_ADHOC_PARAM_INVALID, msg, {"field": "args", "file_size": size})
    if job.get("tool") == speakeasy.TOOL:
        try:
            speakeasy.check_offset(args, size)
        except speakeasy.OffsetPastFileError as exc:
            raise AdhocJobFailure(_E_ADHOC_PARAM_INVALID, exc.reason, {"field": exc.field, **exc.details}) from exc


@contextlib.contextmanager
def _reading(case_dir: Path, operation_id: str, job: dict[str, Any], state: _RunState) -> Iterator[_Reading]:
    source = _resolve_target(case_dir, host_id=str(job["host_id"]), artifact_id=str(job["artifact_id"]))
    if "input_ref" not in job:
        yield _Reading(source, job, source)
        return
    with referenced_input(case_dir, operation_id, job, state, source) as (target, read_job, staged):
        _require_ref_fits(job, target)
        yield _Reading(target, read_job, source, staged)


def _execute_file_job(  # noqa: PLR0913 -- the job's coordinates, the tool config, and the two limits
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    max_rows: int,
    state: _RunState,
) -> None:
    """Run the tool on the one file the job names, or on the value its ``input_ref`` points at (06章「ファイルを対象にする解析」の「ジョブの実行」2-4)."""
    if "input_ref" in job:
        # The value is written to ref-input.bin and the tool runs on that one file; the file is removed when the block ends.
        source = _resolve_target(case_dir, host_id=str(job["host_id"]), artifact_id=str(job["artifact_id"]))
        with referenced_input(case_dir, operation_id, job, state, source) as (target, file_job, _staged):
            _require_ref_fits(job, target)
            _run_file_tool(case_dir, operation_id, file_job, target, tools_config_path, timeout_seconds, max_rows, state)
        return
    target = _resolve_target(case_dir, host_id=str(job["host_id"]), artifact_id=str(job["artifact_id"]))
    _run_file_tool(case_dir, operation_id, job, target, tools_config_path, timeout_seconds, max_rows, state)


def _run_file_tool(  # noqa: PLR0913, PLR0917 -- the job, the target it reads and the run's bounds
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    target: EvidenceTarget,
    tools_config_path: Path,
    timeout_seconds: float,
    max_rows: int,
    state: _RunState,
) -> None:
    """Dispatch to the body of the job's tool, which reads ``job["path"]`` of ``target``."""
    if job.get("tool") == cyberchef.TOOL:
        # A value in the request reads no file, so the artifact only places the job; the recipe runs under Node.js (06章「CyberChef」).
        run_cyberchef_analysis(
            case_dir,
            operation_id,
            job,
            target if "path" in job else None,
            tools_config_path=tools_config_path,
            timeout_seconds=timeout_seconds,
            max_rows=max_rows,
            check_canceled=_raise_if_canceled_before,
            progress=state,
        )
        return
    if job.get("tool") == sevenzip.LIST_TOOL:
        run_sevenzip_list(
            case_dir,
            operation_id,
            job,
            target,
            tools_config_path=tools_config_path,
            timeout_seconds=timeout_seconds,
            max_rows=max_rows,
            check_canceled=_raise_if_canceled_before,
            progress=state,
        )
        return
    if job.get("tool") == speakeasy.TOOL:
        run_speakeasy_analysis(
            case_dir,
            operation_id,
            job,
            target,
            tools_config_path=tools_config_path,
            timeout_seconds=timeout_seconds,
            max_rows=max_rows,
            check_canceled=_raise_if_canceled_before,
            progress=state,
        )
        return
    run_file_job(
        case_dir,
        operation_id,
        job,
        target,
        tools_config_path=tools_config_path,
        timeout_seconds=timeout_seconds,
        max_rows=max_rows,
        check_canceled=_raise_if_canceled_before,
        progress=state,
    )


def _execute_dump_job(  # noqa: PLR0913 -- the job's coordinates, the resolved tool config, and the run's bound
    case_dir: Path, operation_id: str, job: dict[str, Any], *, tools_config_path: Path, timeout_seconds: float, state: _RunState
) -> None:
    """Dump the job's files into ``files/``, check them, and promote them into a ``derived_files`` (06章「ジョブの実行」6-10).

    Whatever way it fails, nothing of the output stays: Volatility's files are deleted, and a promotion that did not
    complete has undone its own moves.
    """
    tool = str(job["tool"])
    args = job["args"] if isinstance(job.get("args"), dict) else {}
    max_bytes = int(job["max_bytes"])
    prepared = _prepare(case_dir, job, tools_config_path=tools_config_path, state=state)
    job_directory = job_dir(case_dir, operation_id)
    try:
        command = build_dump_command(vol_path=prepared.vol_path, inputs=prepared.inputs, tool=tool, args=args, output_dir=files_dir(job_directory))
        _raise_if_canceled_before("Volatility was started")
        state.tool_version = _tool_version(prepared.vol_path)
        started = time.monotonic()
        rows = run_dump(command, plugin=tool, tool_name=TOOL_NAME, job_directory=job_directory, max_bytes=max_bytes, timeout_seconds=timeout_seconds)
        state.dump_failures = dump_failures(tool, args, rows, job_directory / ROWS_FILENAME)
        if not any(files_dir(job_directory).iterdir()):
            delete_output(job_directory)
            if state.dump_failures is not None:
                msg = f"the dump wrote none of the {state.dump_failures['count']} target(s) that could not be written; see dump_failures"
                raise AdhocJobFailure(E_ADHOC_DUMP_NOTHING_WRITTEN, msg, {"dump_failures": state.dump_failures})  # noqa: TRY301 -- the enclosing except deletes the output and re-raises
            # Nothing matched and nothing was asked for by name (a ``dumpfiles`` by pid or filter): a correct empty result.
            return
        absent = _absent_pages(tool, args, prepared, job_directory, started=started, timeout_seconds=timeout_seconds)
        _promote_dump(
            case_dir,
            operation_id,
            job,
            source_sha256=prepared.target.expected_sha256,
            columns=rows.columns,
            absent=absent,
            state=state,
        )
    except BaseException:
        delete_output(job_directory)
        raise


def _promote_dump(  # noqa: PLR0913 -- the job, the source's hash, what the manifest records and the run's state
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    *,
    source_sha256: str,
    columns: list[dict[str, str]],
    absent: dict[str, dict[str, Any]] | None,
    state: _RunState,
) -> None:
    """Measure the files of ``files/``, write the dump manifest and promote them into a ``derived_files`` (06章「ジョブの実行」8-10); the caller deletes ``files/`` on a failure."""
    job_directory = job_dir(case_dir, operation_id)
    _raise_if_canceled_before("the dump was promoted")
    # From here the request to stop is ignored: stopping half-way would leave a definition without its files or the reverse.
    measured = measure_output(files_dir(job_directory))
    manifest = write_dump_manifest(
        job_directory,
        operation_id=operation_id,
        source_artifact_id=str(job["artifact_id"]),
        input_sha256=state.input_sha256,
        tool_version=state.tool_version,
        tool=str(job["tool"]),
        args=job["args"] if isinstance(job.get("args"), dict) else {},
        columns=columns,
        zero_pages=measured.zero_pages,
        absent_pages=absent,
    )
    _promote_output(case_dir, operation_id, job, source_sha256=source_sha256, manifest=manifest, measured=measured, state=state)


def _absent_pages(  # noqa: PLR0913 -- the tool, its request, what the run resolved, the job's directory and the job's clock
    tool: str,
    args: dict[str, Any],
    prepared: _Prepared,
    job_directory: Path,
    *,
    started: float,
    timeout_seconds: float,
) -> dict[str, dict[str, Any]] | None:
    """What the dump's files say about the pages the mapping did not report, for the tools that have a page-by-page map (ADR-0217).

    ``memmap`` writes only mapped pages, so each of its files has none absent; ``vadinfo`` is measured by a run of its own, inside what
    is left of the job's timeout; every other tool's files have no such map (``None``).
    """
    if tool == MEMMAP_PLUGIN:
        return memmap_absent_pages([entry.name for entry in files_dir(job_directory).iterdir()])
    if tool != VADINFO_PLUGIN:
        return None
    _raise_if_canceled_before("the pages the mapping did not report were measured")
    remaining = timeout_seconds - (time.monotonic() - started)
    if remaining <= 0:
        msg = "the job's time ran out before the pages the mapping did not report could be measured"
        raise AdhocJobFailure(E_ADHOC_TIMEOUT, msg)
    return measure_absent_pages(
        vol_path=prepared.vol_path,
        inputs=prepared.inputs,
        args=args,
        job_directory=job_directory,
        tool_name=TOOL_NAME,
        timeout_seconds=remaining,
    )


def _execute_cyberchef_derivation(  # noqa: PLR0913 -- the job's coordinates, what it reads, the resolved tool config, and the run's bound
    case_dir: Path, operation_id: str, job: dict[str, Any], reading: _Reading, *, tools_config_path: Path, timeout_seconds: float, state: _RunState
) -> None:
    """Run the recipe, write its output into ``files/`` as ``cyberchef.bin`` and promote it (06章「CyberChef」の「出力」「ジョブの実行」).

    Whatever way it fails, nothing of the output stays, and the four temporary files are gone. The definition the promotion registers
    carries the recipe by its operations, hash and size, never its arguments, and a request's value by its hash and size.
    """
    job_directory = job_dir(case_dir, operation_id)
    output = files_dir(job_directory)
    path = job.get("path")
    try:
        output.mkdir(parents=True, exist_ok=True)
        with run_bake(
            case_dir,
            operation_id,
            reading.read_job,
            reading.target if "path" in reading.read_job else None,
            tools_config_path=tools_config_path,
            timeout_seconds=timeout_seconds,
            check_canceled=_raise_if_canceled_before,
            progress=state,
            derivation=True,
        ) as produced:
            rows = _place_cyberchef_output(produced, output, unzip=sanitise(str(job["args"]["recipe"][-1]["op"])) == "unzip")
            state.dump_failures = rows.failures
        if not rows.lines:
            # Nothing was written (an empty list, only directories, or only names that could not be written): no artifact is made.
            delete_output(job_directory)
            if state.dump_failures is not None:
                msg = f"none of the {state.dump_failures['count']} item(s) of the list could be written; see dump_failures"
                raise AdhocJobFailure(E_ADHOC_DUMP_NOTHING_WRITTEN, msg, {"dump_failures": state.dump_failures})  # noqa: TRY301 -- the enclosing except deletes the output and re-raises
            return
        (job_directory / ROWS_FILENAME).write_text("".join(f"{json.dumps(row)}\n" for row in rows.lines), encoding="utf-8")
        _raise_if_canceled_before("the output was promoted")
        # From here the request to stop is ignored, as for a dump.
        measured = measure_output(output)
        # A single output is hashed as the file; a list of files by the tree that is registered, which leaves out what was not written.
        state.facts["output_sha256"] = measured.sha256 if produced.kind == "files" else produced.sha256
        manifest = write_dump_manifest(
            job_directory,
            operation_id=operation_id,
            source_artifact_id=str(job["artifact_id"]),
            input_sha256=state.input_sha256,
            tool_version=state.tool_version,
            tool=str(job["tool"]),
            args=cyberchef.job_summary(job["args"], path, by_ref="input_ref" in job),
            columns=[{"name": name, "type": kind} for name, kind in cyberchef.DERIVATION_COLUMNS],
            zero_pages=measured.zero_pages,
            source_path=path,
        )
        reading.release(state)
        _promote_output(case_dir, operation_id, job, source_sha256=reading.source.expected_sha256, manifest=manifest, measured=measured, state=state)
    except BaseException:
        delete_output(job_directory)
        raise


def _execute_sevenzip_derivation(  # noqa: PLR0913 -- the job's coordinates, what it reads, the resolved tool config, and the run's bound
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    reading: _Reading,
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    state: _RunState,
) -> None:
    """Extract the selected items into ``files/`` and promote them (06章「7-Zip」の「展開」). Whatever way it fails, nothing of the output stays."""
    job_directory = job_dir(case_dir, operation_id)
    output = files_dir(job_directory)
    try:
        output.mkdir(parents=True, exist_ok=True)
        extraction = run_sevenzip_extract(
            job_directory,
            reading.read_job,
            reading.target,
            output,
            tools_config_path=tools_config_path,
            timeout_seconds=timeout_seconds,
            check_canceled=_raise_if_canceled_before,
            progress=state,
        )
        state.dump_failures = extraction.dump_failures
        if not extraction.rows:
            # No file was written (nothing selected that has contents, only directories, or only items that cannot be written).
            delete_output(job_directory)
            if state.dump_failures is not None:
                msg = f"none of the selected items could be written ({state.dump_failures['count']} failure(s)); see dump_failures"
                raise AdhocJobFailure(E_ADHOC_DUMP_NOTHING_WRITTEN, msg, {"dump_failures": state.dump_failures})  # noqa: TRY301 -- the enclosing except deletes the output and re-raises
            return
        (job_directory / ROWS_FILENAME).write_text("".join(f"{json.dumps(row)}\n" for row in extraction.rows), encoding="utf-8")
        _raise_if_canceled_before("the output was promoted")
        # From here the request to stop is ignored, as for a dump.
        measured = measure_output(output)
        manifest = write_dump_manifest(
            job_directory,
            operation_id=operation_id,
            source_artifact_id=str(job["artifact_id"]),
            input_sha256=state.input_sha256,
            tool_version=state.tool_version,
            tool=str(job["tool"]),
            args=_registered_args(job),
            columns=[{"name": name, "type": kind} for name, kind in sevenzip.DERIVATION_COLUMNS],
            zero_pages=measured.zero_pages,
            source_path=job.get("path"),
        )
        reading.release(state)
        _promote_output(case_dir, operation_id, job, source_sha256=reading.source.expected_sha256, manifest=manifest, measured=measured, state=state)
    except AdhocJobFailure as exc:
        # The items an extraction could not read reach the finish record, as a dump's unwritten targets do.
        state.dump_failures = exc.details.get("dump_failures", state.dump_failures)
        delete_output(job_directory)
        raise
    except BaseException:
        delete_output(job_directory)
        raise


def _execute_outlook_derivation(  # noqa: PLR0913 -- the job's coordinates, what it reads, the resolved tool config, and the run's bound
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    reading: _Reading,
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    state: _RunState,
) -> None:
    """Write one attachment into ``files/`` and promote it (06章「Outlookの添付の書き出し」). Whatever way it fails, nothing of the output stays."""
    job_directory = job_dir(case_dir, operation_id)
    output = files_dir(job_directory)
    try:
        output.mkdir(parents=True, exist_ok=True)
        row = run_outlook_attachment(
            job_directory,
            reading.read_job,
            reading.target,
            output,
            tools_config_path=tools_config_path,
            timeout_seconds=timeout_seconds,
            check_canceled=_raise_if_canceled_before,
            progress=state,
        )
        (job_directory / ROWS_FILENAME).write_text(f"{json.dumps(row)}\n", encoding="utf-8")
        _raise_if_canceled_before("the output was promoted")
        measured = measure_output(output)
        manifest = write_dump_manifest(
            job_directory,
            operation_id=operation_id,
            source_artifact_id=str(job["artifact_id"]),
            input_sha256=state.input_sha256,
            tool_version=state.tool_version,
            tool=str(job["tool"]),
            args=_registered_args(job),
            columns=[{"name": name, "type": kind} for name, kind in outlook_attachment.DERIVATION_COLUMNS],
            zero_pages=measured.zero_pages,
            source_path=job.get("path"),
        )
        reading.release(state)
        _promote_output(case_dir, operation_id, job, source_sha256=reading.source.expected_sha256, manifest=manifest, measured=measured, state=state)
    except BaseException:
        delete_output(job_directory)
        raise


def _execute_speakeasy_derivation(  # noqa: PLR0913 -- the job's coordinates, what it reads, the resolved tool config, and the run's bound
    case_dir: Path, operation_id: str, job: dict[str, Any], reading: _Reading, *, tools_config_path: Path, timeout_seconds: float, state: _RunState
) -> None:
    """Emulate the file, write the dynamic code and the files the sample wrote into ``files/`` and promote them (06章「エミュレーション」の「派生で登録するもの」).

    Whatever way it fails, nothing of the output stays. Nothing written and nothing that could not be: the job succeeds without an artifact.
    """
    job_directory = job_dir(case_dir, operation_id)
    output = files_dir(job_directory)
    try:
        output.mkdir(parents=True, exist_ok=True)
        report = run_speakeasy_emulation(
            case_dir,
            operation_id,
            reading.read_job,
            reading.target,
            tools_config_path=tools_config_path,
            timeout_seconds=timeout_seconds,
            check_canceled=_raise_if_canceled_before,
            progress=state,
            derivation=True,
            dropped_files=speakeasy_job.DROPPED_FILES,
        )
        budget = speakeasy_dump.Budget(int(job["max_bytes"]))
        document = speakeasy_job.read_checked_report(report)
        _raise_if_canceled_before("the contents were read")
        dump = speakeasy_dump.collect(
            document,
            job_directory / speakeasy_job.DROPPED_FILES,
            output,
            budget=budget,
            max_report_bytes=int(job["max_report_bytes"]),
            max_files=int(job["max_output_files"]),
            check_canceled=_raise_if_canceled_before,
        )
        state.dump_failures = dump.failures.as_dump_failures()
        # The rows stay with the job whatever follows: also the items that were left out on purpose (speakeasy's own answers).
        (job_directory / ROWS_FILENAME).write_text("".join(f"{json.dumps(row)}\n" for row in dump.rows), encoding="utf-8")
        # A stop request is seen after the rows are written too, whether or not anything is registered.
        _raise_if_canceled_before("the rows were kept")
        if not dump.written:
            delete_output(job_directory)
            if state.dump_failures is not None:
                msg = f"none of the {state.dump_failures['count']} item(s) could be written; see dump_failures"
                raise AdhocJobFailure(E_ADHOC_DUMP_NOTHING_WRITTEN, msg, {"dump_failures": state.dump_failures})  # noqa: TRY301 -- the enclosing except deletes the output and re-raises
            return
        _raise_if_canceled_before("the output was promoted")
        # From here the request to stop is ignored, as for a dump.
        measured = measure_output(output)
        manifest = write_dump_manifest(
            job_directory,
            operation_id=operation_id,
            source_artifact_id=str(job["artifact_id"]),
            input_sha256=state.input_sha256,
            tool_version=state.tool_version,
            tool=str(job["tool"]),
            args=job["args"],
            columns=[{"name": name, "type": kind} for name, kind in speakeasy.DERIVATION_COLUMNS],
            zero_pages=measured.zero_pages,
            source_path=job.get("path"),
        )
        reading.release(state)
        _promote_output(case_dir, operation_id, job, source_sha256=reading.source.expected_sha256, manifest=manifest, measured=measured, state=state)
    except BaseException:
        delete_output(job_directory)
        raise
    finally:
        # Whatever the emulator, the report or the contents did, a zip over the budget is not kept (the first failure stays the job's own).
        with contextlib.suppress(OSError):
            zip_path = job_directory / speakeasy_job.DROPPED_FILES
            if zip_path.is_file() and zip_path.stat().st_size > int(job["max_bytes"]):
                zip_path.unlink()


@dataclass(frozen=True, slots=True)
class _CyberchefRows:
    """What was written into ``files/`` for a ``cyberchef.bake`` derivation: the row of each file, and the items that could not be written."""

    lines: list[dict[str, Any]]
    failures: dict[str, Any] | None


def _place_cyberchef_output(produced: BakeOutput, output: Path, *, unzip: bool) -> _CyberchefRows:
    """Move the script's output into ``files/``: the one file as ``cyberchef.bin``, or the items of a list under the names they are given."""
    if produced.kind != "files":
        shutil.move(produced.path, output / cyberchef.OUTPUT_FILE)
        return _CyberchefRows([cyberchef.derivation_row(produced.size, produced.sha256)], None)
    placement = place_items(produced.items, output, same_name_ambiguous=unzip)
    lines = [
        cyberchef.derivation_row((output / relative).stat().st_size, hash_file(output / relative), relative) for relative, _item in placement.written
    ]
    return _CyberchefRows(lines, placement.dump_failures())


def _promote_output(  # noqa: PLR0913 -- the job, what it read, and what it wrote are separate facts
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    *,
    source_sha256: str,
    manifest: Path,
    measured: MeasuredOutput,
    state: _RunState,
) -> None:
    """Register the job's output as a ``derived_files`` (06章「昇格」) and keep what the finish reports in ``state``."""
    promotion = promote_dump(
        case_dir,
        host_id=str(job["host_id"]),
        input_id=str(job["artifact_id"]),
        operation_id=operation_id,
        source_sha256=source_sha256,
        tool=str(job["tool"]),
        args=_registered_args(job),
        basis=job.get("basis") or [],
        files_dir=files_dir(job_dir(case_dir, operation_id)),
        manifest_file=manifest,
        measured=measured,
        path=job.get("path"),
        # A value from the request is only attributed to its artifact, whatever type that is (06章「CyberChef」の「入力」).
        any_input_type=("input_ref" in job) or (job.get("tool") == cyberchef.TOOL and "input" in job["args"]),
        input_ref=_registered_input_ref(job, state),
    )
    state.dump_artifact_id = promotion.artifact_id
    state.file_count, state.total_bytes = promotion.file_count, promotion.total_bytes
    state.assignment = {
        "candidate": promotion.assignment.candidate_id,
        "collision_count": promotion.assignment.collision_count,
        "assigned": promotion.assignment.assigned_id,
    }


def _execute_carve_job(case_dir: Path, operation_id: str, job: dict[str, Any], reading: _Reading, *, state: _RunState) -> None:
    """Copy the range of the one file the job names into ``files/`` and promote it (06章「ファイルの範囲の切り出し」の「ジョブの実行」2-5).

    No external tool runs, so there is no timeout; a request to stop is looked at before every chunk and, as for a dump, not after
    the promotion has begun. Whatever way it fails, nothing of the output stays.
    """
    args = job["args"]
    offset, length = int(args["offset"]), int(args["length"])
    target = reading.target
    source = verified_input(target, str(reading.read_job["path"]), state)
    state.tool_version = get_version()
    job_directory = job_dir(case_dir, operation_id)
    output = files_dir(job_directory)
    try:
        output.mkdir(parents=True, exist_ok=True)
        try:
            sha256 = carve.copy_range(
                source, output / carve.output_name(offset, length), offset=offset, length=length, check_canceled=_raise_if_canceled_before
            )
        except UnreadableInputError as exc:
            # Only the input's own failures are the evidence's; a failure writing the output is classified as any write failure is.
            raise evidence_unreadable(target, exc.path, exc.reason) from exc
        (job_directory / ROWS_FILENAME).write_text(f"{json.dumps(carve.row(offset, length, sha256))}\n", encoding="utf-8")
        _raise_if_canceled_before("the range was promoted")
        # From here the request to stop is ignored, as for a dump.
        measured = measure_output(output)
        manifest = write_dump_manifest(
            job_directory,
            operation_id=operation_id,
            source_artifact_id=str(job["artifact_id"]),
            input_sha256=state.input_sha256,
            tool_version=state.tool_version,
            tool=str(job["tool"]),
            args=args,
            columns=[{"name": name, "type": kind} for name, kind in carve.COLUMNS],
            zero_pages=measured.zero_pages,
            source_path=job.get("path"),
        )
        reading.release(state)
        _promote_output(case_dir, operation_id, job, source_sha256=reading.source.expected_sha256, manifest=manifest, measured=measured, state=state)
    except BaseException:
        delete_output(job_directory)
        raise


def _registered_input_ref(job: dict[str, Any], state: _RunState) -> dict[str, Any] | None:
    """What a registered definition keeps of an ``input_ref``: the reference and the value's SHA-256 and length (never the value); ``None`` for any other input."""
    if "input_ref" not in job:
        return None
    return {"input_ref": job["input_ref"], "input_sha256": state.input_sha256, "input_length": state.extra_fields.get("input_length")}


def _registered_args(job: dict[str, Any]) -> dict[str, Any]:
    """The arguments the registered definition keeps: the request's, except that a ``cyberchef.bake`` recipe and value are only summarised (06章「CyberChef」)."""
    args = job["args"] if isinstance(job.get("args"), dict) else {}
    if job.get("tool") == cyberchef.TOOL:
        return cyberchef.job_summary(args, job.get("path"), by_ref="input_ref" in job)
    if job.get("tool") in sevenzip.TOOLS:
        return sevenzip.public_args(args)
    return args


def _raise_if_canceled_before(what: str) -> None:
    if current_operation_canceled():
        msg = f"cancellation was requested before {what}"
        raise AdhocJobFailure(E_CANCELED_BY_USER, msg)


def _store_converted_rows(  # noqa: PLR0913 -- the job's coordinates, the records, the limit and the run's state
    case_dir: Path, operation_id: str, tool: str, records: Iterator[dict[str, Any]], *, max_rows: int, state: _RunState
) -> bool:
    """Convert a plugin's records into the job's result, up to ``max_rows``; True when the rows were cut there."""
    columns, rows = convert_adhoc_rows(tool, records)
    state.columns = columns
    with result_jsonl_path(case_dir, operation_id).open("w", encoding="utf-8") as sink:
        for record in rows:
            sink.write(f"{json.dumps(record, ensure_ascii=False)}\n")
            state.result_count += 1
            if state.result_count >= max_rows:
                state.truncated = True
                return True
    return False


def _inside(target: EvidenceTarget) -> Callable[[Path], Path]:
    """Where a file of the artifact really is, refused when its links lead outside it."""
    return lambda path: resolve_inside(target, check_relative_path(path.relative_to(Path(target.root)).as_posix()))


def _split_expanded_strings(
    case_dir: Path, job: dict[str, Any], args: dict[str, Any], *, state: _RunState
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """``args`` with only the positions Volatility is asked about, and the unowned records of those in expanded files.

    With an expanded main image no position is asked about. The files are checked and, when nothing is left to run, the image
    is verified here, as a run would have verified it.
    """
    target = _resolve_target(case_dir, host_id=str(job["host_id"]), artifact_id=str(job["artifact_id"]))
    swap_files = target.metadata.get("swap_files")
    swap_files = swap_files if isinstance(swap_files, dict) else None
    root = Path(target.root)
    validate_strings_files(args, {path.relative_to(root).as_posix() for path in scanned_files(root, swap_files=swap_files)})
    image, expanded = expanded_files(root, resolve=_inside(target), swap_files=swap_files)
    skipped = [entry for entry in args["strings"] if image in expanded or entry["file"] in expanded]
    asked = [entry for entry in args["strings"] if entry not in skipped]
    if not asked:
        state.input_sha256 = verify_files(target, [root / image])[root / image]
    return {**args, "strings": asked}, [unowned_string_record(entry) for entry in skipped]


def _execute_job(  # noqa: PLR0913 -- the job's coordinates, the resolved tool config, and the two limits
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    max_rows: int,
    state: _RunState,
) -> None:
    """Verify the inputs, run the plugin, and store its converted rows; everything the finish reports goes into ``state``."""
    tool = str(job["tool"])
    args = job["args"] if isinstance(job.get("args"), dict) else {}
    unowned: list[dict[str, Any]] = []
    asked = args
    if "strings" in args:
        asked, unowned = _split_expanded_strings(case_dir, job, args, state=state)
        if not asked["strings"]:
            # Nothing Volatility is to be asked about: the answer needs neither it nor a warm-up.
            _store_converted_rows(case_dir, operation_id, tool, iter((STRING_MAPPINGS_HEADER, *unowned)), max_rows=max_rows, state=state)
            if (result_path := result_jsonl_path(case_dir, operation_id)).is_file():
                state.result_bytes, state.result_sha256 = result_path.stat().st_size, sha256_of_file(result_path)
            return
    prepared = _prepare(case_dir, job, tools_config_path=tools_config_path, state=state)
    target, inputs, vol_path, swap_files = prepared.target, prepared.inputs, prepared.vol_path, prepared.swap_files
    if "strings" in args:
        # The same check acceptance made, now against the files the job reads (the worker re-validates, as it does the rest).
        root = Path(target.root)
        validate_strings_files(args, {path.relative_to(root).as_posix() for path in scanned_files(root, swap_files=swap_files)})
    strings_file = write_strings_file(asked["strings"], job_dir(case_dir, operation_id) / STRINGS_FILENAME) if "strings" in args else None
    coverage_file = job_dir(case_dir, operation_id) / COVERAGE_FILENAME if tool in COVERAGE_FILE_PLUGINS else None
    if coverage_file is not None:
        # A file of an earlier attempt must not stand in for this run's.
        coverage_file.unlink(missing_ok=True)
    command = build_adhoc_command(vol_path=vol_path, inputs=inputs, tool=tool, args=asked, strings_file=strings_file, coverage_file=coverage_file)
    _raise_if_canceled_before("Volatility was started")
    state.tool_version = _tool_version(vol_path)
    result_path = result_jsonl_path(case_dir, operation_id)

    def consume(lines: Iterator[str]) -> bool:
        records = itertools.chain(typedjsonl_records(tool, lines), unowned)
        return _store_converted_rows(case_dir, operation_id, tool, records, max_rows=max_rows, state=state)

    run_tool_streaming(
        command,
        tool_name=f"{TOOL_NAME} {tool}",
        consume=consume,
        timeout_seconds=timeout_seconds,
        timeout_error_code="E_ADHOC_TIMEOUT",
    )
    if result_path.is_file():
        state.result_bytes, state.result_sha256 = result_path.stat().st_size, sha256_of_file(result_path)
    if coverage_file is not None:
        # Only a run that otherwise completed gets here: a timeout or a cancellation leaves its own error and no coverage.
        state.coverage = read_coverage_file(tool, coverage_file, args.get("pid", []))


def _write_memprocfs_rules(rules_path: Path, args: dict[str, Any], stored: dict[str, Any] | None, state: _RunState) -> None:
    """Write the one file MemProcFS is given: the request's ``rules``, or the files of its rule set read once and joined (06章「MemProcFSのYARA走査」).

    A rule set whose files hold ``include`` cannot be run (the recorded hash would not describe what was scanned), and one whose files are gone cannot be read.
    """
    rule_files = yara_rule_sets.rule_files(Path(stored["path"])) if stored is not None else []
    if stored is not None and not rule_files:
        msg = f"the rule files of rule set {stored['name']!r} are not on this server (antivirus software may have removed them)"
        raise AdhocJobFailure(_E_ADHOC_TOOL_UNAVAILABLE, msg)
    try:
        text = memprocfs_yara.rules_text(args, rule_files)
    except OSError:
        # Only a rule set's files are read here: the request's own rules are in ``args``.
        name = stored["name"] if stored is not None else None
        msg = f"a rule file of rule set {name!r} cannot be opened; antivirus software may have removed or blocked it"
        raise AdhocJobFailure(_E_ADHOC_TOOL_UNAVAILABLE, msg) from None
    if stored is not None and memprocfs_yara.contains_include(text):
        msg = f"rule set {stored['name']!r} holds the text 'include', which memprocfs.yara cannot run: the one file it is given must be what the recorded hash describes"
        raise AdhocJobFailure(_E_ADHOC_RULES_INVALID, msg)
    # Written as it is hashed: MemProcFS is given this file, and the rule set's own files may change after the scan.
    rules_path.write_bytes(text.encode("utf-8"))
    if stored is None:
        require_job_file(rules_path)
    else:
        state.rule_set_sha256 = sha256_of_job_file(rules_path)


def _check_memprocfs_rules_failure(exc: RuntimeError, rules_path: Path, stored: dict[str, Any] | None) -> None:
    """Name the failures of the driver's scan that are about ``rules.yar``; any other one is the caller's to raise."""
    if str(exc).startswith("E_TOOL_EXEC_FAILED:"):
        require_job_file(rules_path)
    if memprocfs_yara.RULES_NOT_LOADED_MARK in str(exc):
        # No diagnostic is returned: MemProcFS gives none, and what it would say names the server's paths.
        msg = f"MemProcFS could not load the rules of {'rule set ' + repr(stored['name']) if stored is not None else 'the request'}; check them"
        raise AdhocJobFailure(_E_ADHOC_RULES_INVALID, msg) from None


def _execute_memprocfs_yara(  # noqa: PLR0913 -- the job's coordinates, the resolved tool config, and the two limits
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    max_rows: int,
    state: _RunState,
) -> None:
    """Verify the image and page files, write the one ``rules.yar``, run the driver's scan and store its rows (06章「MemProcFSのYARA走査」)."""
    args = job["args"] if isinstance(job.get("args"), dict) else {}
    target = _resolve_target(case_dir, host_id=str(job["host_id"]), artifact_id=str(job["artifact_id"]))
    swap_files = target.metadata.get("swap_files")
    # The warnings of a task's run have nowhere to go in a job; the page files that are not passed are the ones the Runner's warning names.
    inputs = resolve_memprocfs_inputs(Path(target.root), swap_files=swap_files if isinstance(swap_files, dict) else None, warnings=[])
    state.input_sha256 = verify_files(target, [inputs.image_path, *inputs.page_files.values()])[inputs.image_path]
    python_path = load_tool_path(
        tools_config_path,
        memprocfs_yara.TOOLS_KEY,
        missing_error=f"E_CONFIG_TOOL_{memprocfs_yara.TOOLS_KEY.upper()}_REQUIRED: config.tools.{memprocfs_yara.TOOLS_KEY} is required",
    )
    require_tool(python_path, memprocfs_yara.TOOLS_KEY)

    rules_path = job_dir(case_dir, operation_id) / memprocfs_yara.RULES_FILENAME
    stored = job.get("rule_set") if isinstance(job.get("rule_set"), dict) else None
    _write_memprocfs_rules(rules_path, args, stored, state)

    _raise_if_canceled_before("MemProcFS was started")
    state.tool_version = MemProcFSRunner.read_tool_version(tool_path=python_path, dotnet_path=None) or "unknown"
    max_results = max_rows + 1
    command = memprocfs_yara.build_scan_command(
        python_path=python_path, driver_path=DRIVER_PATH, inputs=inputs, rules_path=rules_path, args=args, max_results=max_results
    )
    state.columns = [{"name": name, "type": kind} for name, kind in memprocfs_yara.COLUMNS]
    result_path = result_jsonl_path(case_dir, operation_id)
    matches = 0

    def consume(lines: Iterator[str]) -> bool:
        nonlocal matches

        def counted() -> Iterator[str]:
            nonlocal matches
            for line in lines:
                matches += 1
                yield line

        with result_path.open("w", encoding="utf-8") as sink:
            for record in memprocfs_yara.rows(counted(), pid=args.get("pid")):
                if state.result_count >= max_rows:
                    # The row past the bound: it proves there is more, and is not stored.
                    state.truncated = True
                    return True
                sink.write(f"{json.dumps(record, ensure_ascii=False)}\n")
                state.result_count += 1
        return False

    try:
        run_tool_streaming(
            command, tool_name=f"{memprocfs_yara.TOOL}", consume=consume, timeout_seconds=timeout_seconds, timeout_error_code="E_ADHOC_TIMEOUT"
        )
    except RuntimeError as exc:
        _check_memprocfs_rules_failure(exc, rules_path, stored)
        raise
    if matches >= min(max_results, memprocfs_yara.MAX_RESULTS_LIMIT):
        # MemProcFS stops at the number of matches it was asked for, so one that reached it may have left more unfound.
        state.truncated = True
    if result_path.is_file():
        state.result_bytes, state.result_sha256 = result_path.stat().st_size, sha256_of_file(result_path)


def _execute_memprocfs_string_owner(  # noqa: PLR0913 -- the job's coordinates, the resolved tool config and the run's state
    case_dir: Path, operation_id: str, job: dict[str, Any], *, tools_config_path: Path, timeout_seconds: float, state: _RunState
) -> None:
    """Verify the image and page files, write the positions, run the driver's ``owner`` and store its rows (06章「MemProcFSの文字列の持ち主」).

    One row comes back for each position, so ``max_rows`` does not apply: the request's own bound (10,000 positions) is the most there can be.
    """
    args = job["args"] if isinstance(job.get("args"), dict) else {}
    target = _resolve_target(case_dir, host_id=str(job["host_id"]), artifact_id=str(job["artifact_id"]))
    swap_files = target.metadata.get("swap_files")
    inputs = resolve_memprocfs_inputs(Path(target.root), swap_files=swap_files if isinstance(swap_files, dict) else None, warnings=[])
    # The one VMware companion that decides the layout is chosen here and verified with the image (verify_files keeps it inside the artifact);
    # the driver is given that path and reads nothing else.
    companion = memprocfs_owner.companion_file(inputs.image_path)
    if companion is not None:
        # resolved inside the artifact, links followed, before it is verified and given to the driver (verify_files alone does not refuse a path outside it)
        companion = resolve_inside(target, check_relative_path(companion.relative_to(Path(target.root)).as_posix()))
    verified = verify_files(target, [inputs.image_path, *inputs.page_files.values(), *([companion] if companion is not None else [])])
    state.input_sha256 = verified[inputs.image_path]
    root = Path(target.root)
    # ``file`` is spelled relative to the memory_dir, as the request spelled it (06章「対象とするプラグインと引数」).
    image_name = inputs.image_path.relative_to(root).as_posix()
    _, expanded = expanded_files(root, resolve=_inside(target), swap_files=swap_files if isinstance(swap_files, dict) else None)
    asked = [] if image_name in expanded else [entry for entry in args["strings"] if entry["file"] not in expanded]
    state.columns = [{"name": name, "type": kind} for name, kind in memprocfs_owner.COLUMNS]
    answered: list[dict[str, Any]] = []
    if asked:
        python_path = load_tool_path(
            tools_config_path,
            memprocfs_owner.TOOLS_KEY,
            missing_error=f"E_CONFIG_TOOL_{memprocfs_owner.TOOLS_KEY.upper()}_REQUIRED: config.tools.{memprocfs_owner.TOOLS_KEY} is required",
        )
        require_tool(python_path, memprocfs_owner.TOOLS_KEY)
        strings_file = write_strings_file(asked, job_dir(case_dir, operation_id) / STRINGS_FILENAME)

        _raise_if_canceled_before("MemProcFS was started")
        state.tool_version = MemProcFSRunner.read_tool_version(tool_path=python_path, dotnet_path=None) or "unknown"
        command = memprocfs_owner.build_owner_command(
            python_path=python_path,
            driver_path=DRIVER_PATH,
            inputs=inputs,
            strings_file=strings_file,
            image_name=image_name,
            companion=companion,
        )

        def consume(lines: Iterator[str]) -> bool:
            answered.extend(memprocfs_owner.rows(lines))
            return False

        run_tool_streaming(
            command, tool_name=memprocfs_owner.TOOL, consume=consume, timeout_seconds=timeout_seconds, timeout_error_code="E_ADHOC_TIMEOUT"
        )
    if len(answered) != len(asked):
        msg = f"{E_SCHEMA_MISMATCH}: {memprocfs_owner.TOOL}: {len(answered)} rows for {len(asked)} positions"
        raise ValueError(msg)
    remaining = iter(answered)
    result_path = result_jsonl_path(case_dir, operation_id)
    with result_path.open("w", encoding="utf-8") as sink:
        # One row per position, in the order of the request: the driver's, or what is known without asking it.
        for entry in args["strings"]:
            asks = image_name not in expanded and entry["file"] not in expanded
            record = next(remaining) if asks else memprocfs_owner.unasked_row(entry, in_expanded=entry["file"] in expanded, image=image_name)
            sink.write(f"{json.dumps(record, ensure_ascii=False)}\n")
            state.result_count += 1
    state.result_bytes, state.result_sha256 = result_path.stat().st_size, sha256_of_file(result_path)


def _memprocfs_inputs(
    case_dir: Path, job: dict[str, Any], *, tools_config_path: Path, state: _RunState
) -> tuple[EvidenceTarget, MemProcFSInputs, Path]:
    """The ``memory_dir`` the job names, the image and page files MemProcFS is given (verified against the integrity table) and the venv's Python."""
    target = _resolve_target(case_dir, host_id=str(job["host_id"]), artifact_id=str(job["artifact_id"]))
    swap_files = target.metadata.get("swap_files")
    inputs = resolve_memprocfs_inputs(Path(target.root), swap_files=swap_files if isinstance(swap_files, dict) else None, warnings=[])
    state.input_sha256 = verify_files(target, [inputs.image_path, *inputs.page_files.values()])[inputs.image_path]
    python_path = load_tool_path(
        tools_config_path,
        memprocfs_regions.TOOLS_KEY,
        missing_error=f"E_CONFIG_TOOL_{memprocfs_regions.TOOLS_KEY.upper()}_REQUIRED: config.tools.{memprocfs_regions.TOOLS_KEY} is required",
    )
    require_tool(python_path, memprocfs_regions.TOOLS_KEY)
    state.tool_version = MemProcFSRunner.read_tool_version(tool_path=python_path, dotnet_path=None) or "unknown"
    return target, inputs, python_path


def _execute_memprocfs_vad_dump(  # noqa: PLR0913 -- the job's coordinates, the resolved tool config and the run's state
    case_dir: Path, operation_id: str, job: dict[str, Any], *, tools_config_path: Path, timeout_seconds: float, state: _RunState
) -> None:
    """Run the driver's ``vad-dump`` into ``files/``, check what it wrote and promote it as a ``windows.vadinfo.VadInfo`` dump is (06章「MemProcFSによる領域のダンプ」, ADR-0218).

    The page record comes from the same pass that wrote the file, so there is no second run. A region over ``max_bytes`` is refused by the driver before it
    writes anything, and the size of ``files/`` is checked again afterwards.
    """
    args = job["args"] if isinstance(job.get("args"), dict) else {}
    max_bytes = int(job["max_bytes"])
    target, inputs, python_path = _memprocfs_inputs(case_dir, job, tools_config_path=tools_config_path, state=state)
    job_directory = job_dir(case_dir, operation_id)
    output = files_dir(job_directory)
    try:
        output.mkdir()
        command = memprocfs_regions.build_vad_dump_command(
            python_path=python_path, driver_path=DRIVER_PATH, inputs=inputs, args=args, output_dir=output, max_bytes=max_bytes
        )
        _raise_if_canceled_before("MemProcFS was started")
        captured: list[memprocfs_regions.VadDumpOutcome] = []

        def consume(lines: Iterator[str]) -> bool:
            captured.append(memprocfs_regions.vad_dump_outcome(lines))
            return False

        run_tool_streaming(
            command, tool_name=memprocfs_regions.VAD_DUMP_TOOL, consume=consume, timeout_seconds=timeout_seconds, timeout_error_code="E_ADHOC_TIMEOUT"
        )
        outcome = captured[0] if captured else memprocfs_regions.VadDumpOutcome()
        if outcome.too_large is not None:
            raise too_large(max_bytes, outcome.too_large)  # noqa: TRY301 -- the enclosing except deletes the output and re-raises
        rows = DumpRows(columns=[{"name": name, "type": kind} for name, kind in memprocfs_regions.VAD_DUMP_COLUMNS])
        rows_path = job_directory / ROWS_FILENAME
        if outcome.row is not None:
            rows_path.write_text(f"{json.dumps(outcome.row, ensure_ascii=False)}\n", encoding="utf-8")
            rows.count = 1
            rows.named.add(outcome.row["file_output"])
            rows.present = {entry.name for entry in output.iterdir()}
        written = output_size(output)
        if written > max_bytes:
            raise too_large(max_bytes, written)  # noqa: TRY301 -- as above
        state.dump_failures = dump_failures(memprocfs_regions.VAD_DUMP_TOOL, args, rows, rows_path)
        if outcome.row is None or outcome.coverage is None:
            delete_output(job_directory)
            count = state.dump_failures["count"] if state.dump_failures is not None else 1
            msg = f"the dump wrote none of the {count} target(s) that could not be written; see dump_failures"
            raise AdhocJobFailure(E_ADHOC_DUMP_NOTHING_WRITTEN, msg, {"dump_failures": state.dump_failures})  # noqa: TRY301 -- as above
        absent = absent_pages_of({"files": [outcome.coverage]}, output)
        if isinstance(absent, str):
            msg = f"{E_SCHEMA_MISMATCH}: {memprocfs_regions.VAD_DUMP_TOOL}: the page record {absent}"
            raise ValueError(msg)  # noqa: TRY301, TRY004 -- the documented schema mismatch, which the finish names by this prefix
        _promote_dump(case_dir, operation_id, job, source_sha256=target.expected_sha256, columns=rows.columns, absent=absent, state=state)
    except BaseException:
        delete_output(job_directory)
        raise


def _execute_memprocfs_pe_headers(  # noqa: PLR0913 -- the job's coordinates, the resolved tool config and the run's state and bound
    case_dir: Path,
    operation_id: str,
    job: dict[str, Any],
    *,
    tools_config_path: Path,
    timeout_seconds: float,
    max_rows: int,
    state: _RunState,
) -> None:
    """Run the driver's ``pe-headers``, store its rows and keep the coverage it wrote (06章「MemProcFSによる領域のダンプとPEヘッダー」, ADR-0218, ADR-0212)."""
    args = job["args"] if isinstance(job.get("args"), dict) else {}
    pids = list(args["pid"])
    _target, inputs, python_path = _memprocfs_inputs(case_dir, job, tools_config_path=tools_config_path, state=state)
    coverage_file = job_dir(case_dir, operation_id) / COVERAGE_FILENAME
    coverage_file.unlink(missing_ok=True)
    command = memprocfs_regions.build_pe_headers_command(
        python_path=python_path, driver_path=DRIVER_PATH, inputs=inputs, pids=pids, coverage_file=coverage_file
    )
    _raise_if_canceled_before("MemProcFS was started")
    state.columns = [{"name": name, "type": kind} for name, kind in memprocfs_regions.PE_HEADERS_COLUMNS]
    result_path = result_jsonl_path(case_dir, operation_id)

    def consume(lines: Iterator[str]) -> bool:
        with result_path.open("w", encoding="utf-8") as sink:
            for record in memprocfs_regions.pe_header_rows(lines):
                sink.write(f"{json.dumps(record, ensure_ascii=False)}\n")
                state.result_count += 1
                if state.result_count >= max_rows:
                    state.truncated = True
                    return True
        return False

    run_tool_streaming(
        command, tool_name=memprocfs_regions.PE_HEADERS_TOOL, consume=consume, timeout_seconds=timeout_seconds, timeout_error_code="E_ADHOC_TIMEOUT"
    )
    if result_path.is_file():
        state.result_bytes, state.result_sha256 = result_path.stat().st_size, sha256_of_file(result_path)
    state.coverage = read_coverage_file(memprocfs_regions.PE_HEADERS_TOOL, coverage_file, pids)


def _resolve_target(case_dir: Path, *, host_id: str, artifact_id: str) -> EvidenceTarget:
    """The artifact the job names, addressed the way the manifest registered it.

    ``open_target`` needs the server's ``McpContext``; the worker has only the case directory, so it loads the
    manifest and resolves the registered path by the same ``path_base`` rule (:func:`resolve_artifact_path`).
    """
    manifest = load_case_manifest(case_dir / "case.yaml", base_dir=case_dir.parent)
    host = find_host(manifest, host_id)
    entry = find_artifact(host, artifact_id)
    derived = entry.metadata.get("derived_from")
    return EvidenceTarget(
        case_dir=case_dir,
        case_id=manifest.case_id,
        host_id=host_id,
        artifact_id=artifact_id,
        artifact_type=entry.type.value,
        expected_sha256=entry.sha256,
        # A derived artifact is registered relative to the case directory (``path_base: case_root``); the rest by absolute path.
        root=resolve_artifact_path(entry, case_dir),
        derived_from=dict(derived) if isinstance(derived, dict) else None,
        metadata=entry.metadata,
    )


def _tool_version(vol_path: Path) -> str:
    """The version string the tool self-reports (the retrieval a run uses), or ``unknown`` when it cannot be read (docs/mcp/07-tool-catalog.md)."""
    return VolatilityRunner.read_tool_version(tool_path=vol_path, dotnet_path=None) or "unknown"


#: The tools that unpack themselves into the temporary directory on every start: capa and FLOSS are PyInstaller one-file executables,
#: and when that directory is full they die before they run ("Failed to extract ... decompression resulted in return code -1", exit
#: 255), so a failure of theirs with the temp directory below the threshold is its full disk (ADR-0216).
_EXTRACTS_TO_TEMP = frozenset({capa.TOOL, floss.TOOL})


def classify_failure(exc: Exception, *, tool: str, case_dir: Path | None = None, details: dict[str, Any] | None = None) -> tuple[str, str]:
    """The ``error_code`` and message the finish carries for a failure that escaped the run.

    A runner failure already names its code at the front of its message, which is the rule the
    scheduler classifies by (docs/design/14-quality-and-ops.md 14.2). The one translation the
    ad-hoc job adds: a plugin that exited non-zero because Volatility does not implement it is
    the documented E_TOOL_PLUGIN_UNSUPPORTED, decided from the traceback exactly as the
    analysis runner decides it (docs/design/08-runner-contract.md「対応していないプラグイン」).
    """
    text = str(exc)
    code = error_code_from_message(text) or E_INTERNAL
    # A space failure the worker saw is E_DISK_FULL, whatever stage reported it. A tool that exited non-zero without one is E_DISK_FULL only
    # when the case, where every job tool writes its output, is below the threshold: the tool's own words are not read. The temp directory
    # is probed too for a tool known to extract itself there (``_EXTRACTS_TO_TEMP``), and not for one that does not write there (a named
    # ENOSPC still identifies it). ``text`` holds a path, so the message omits it (ADR-0214).
    places = [(LOCATION_CASE, case_dir if case_dir is not None else Path.cwd())]
    if (temp := temp_directory()) is not None:
        places.append((LOCATION_TEMP, temp))
    probed = 0 if code != "E_TOOL_EXEC_FAILED" else 1
    # It unpacks before it runs and writes no output until then, so when both places are low and no file is named, the failure of an
    # extracting tool is the unpacking directory's: the root the bootloader chose, first. Any root it may try names a failed file of
    # the tool's, whatever the exit and whether a fresh probe can still make a directory there (ADR-0216).
    named_only: list[tuple[str, Path]] = []
    if tool in _EXTRACTS_TO_TEMP:
        named_only = [(LOCATION_TEMP, root) for root in pyinstaller_temp_candidates()]
        if code == "E_TOOL_EXEC_FAILED" and (unpacked := pyinstaller_temp_directory()) is not None:
            places.insert(0, (LOCATION_TEMP, unpacked))
            probed = 2
    full = locate_full_place(exc, places, probed=probed, named_only=named_only)
    if full is not None:
        if details is not None:
            details["location"] = full.location
        return E_DISK_FULL, f"{E_DISK_FULL}: {full_disk_message(full.location)}"
    if code == E_RESOURCE_EXHAUSTED:
        return code, text  # an evidence read already said so, with what to do
    if (reason := out_of_memory_reason(exc)) is not None:
        # The OS's reason only: ``text`` holds the file name an OSError was given and what an outer exception wrapped around it (ADR-0186).
        return (
            E_RESOURCE_EXHAUSTED,
            f"{E_RESOURCE_EXHAUSTED}: the host ran out of memory ({reason}); the evidence is unchanged and the same request can be sent again once other work on the host has finished",
        )
    if code == "E_TOOL_EXEC_FAILED" and unsupported_reason(text, kernel_known=True) is not None:
        return "E_TOOL_PLUGIN_UNSUPPORTED", f"E_TOOL_PLUGIN_UNSUPPORTED: {tool} is not implemented by this Volatility: {text}"
    return code, text


def _write_finish_fields(  # noqa: PLR0913 -- the job's address, the run's state, which kind it is, the clock, and how it failed
    case_dir: Path, operation_id: str, state: _RunState, *, dump: bool, now: datetime | None, error_code: str | None = None
) -> None:
    """Add the finish fields to ``job.json`` inside the accept lock, as every rewrite of it is done.

    A job.json the deletion removed in the meantime is not recreated: the job directory is gone
    and its outcome belongs to whoever removed it.
    """
    fields: dict[str, Any] = {"finished_at": now or datetime.now(UTC), "tool_version": state.tool_version, "input_sha256": state.input_sha256}
    if dump:
        fields.update(dump_artifact_id=state.dump_artifact_id, file_count=state.file_count, total_bytes=state.total_bytes)
    else:
        fields.update(columns=state.columns, result_count=state.result_count, truncated=state.truncated)
        if state.scanned_directory:
            fields.update(file_count=state.file_count, total_bytes=state.total_bytes)
        if error_code is None:
            fields.update(result_bytes=state.result_bytes, result_sha256=state.result_sha256)
            if state.coverage is not None:
                fields["coverage"] = state.coverage
    fields.update(state.extra_fields)
    if error_code is not None:
        fields["error_code"] = error_code
    try:
        with accept_lock(case_dir):
            if state.rule_set_sha256 is not None:
                stored = (read_job(case_dir, operation_id) or {}).get("rule_set")
                fields["rule_set"] = {**(stored if stored is not None else {}), "sha256": state.rule_set_sha256}
            update_job(case_dir, operation_id, **fields)
    except FileNotFoundError:
        pass


def _finish_details(job: dict[str, Any], state: _RunState) -> dict[str, Any]:
    """What a finish record keeps: the plugin run's rows, or the dump's artifact, size and numbering (09章「enum規約」)."""
    details: dict[str, Any] = {"tool": job["tool"], "tool_version": state.tool_version, "input_sha256": state.input_sha256}
    if "input_ref" in job:
        # The reference, and what was learned of the value once it was read; a job that ended before reading it has neither.
        details["input_ref"] = job["input_ref"]
        if state.input_sha256 is None:
            del details["input_sha256"]
        else:
            details["input_length"] = state.extra_fields.get("input_length")
    if job.get("tool") == cyberchef.TOOL:
        # What the acceptance record kept of the request, and the facts the run obtained since (the output's hash).
        details.update(cyberchef.job_summary(job["args"], job.get("path"), by_ref="input_ref" in job), **state.facts)
    if _operation_of(job) == "adhoc_derivation":
        details.update(
            dump_artifact_id=state.dump_artifact_id,
            file_count=state.file_count,
            total_bytes=state.total_bytes,
            dump_failures=state.dump_failures,
        )
        if state.assignment is not None:
            details["artifact_id_assignment"] = state.assignment
    else:
        details.update(result_count=state.result_count, truncated=state.truncated, result_sha256=state.result_sha256)
        if state.scanned_directory:
            details.update(file_count=state.file_count, total_bytes=state.total_bytes)
        stored = job.get("rule_set")
        if state.rule_set_sha256 is not None and stored is not None:
            # The rule files' own path stays in job.json: the log is for reading, and the server's paths are not.
            details["rule_set"] = {"name": stored["name"], "version": stored.get("version"), "sha256": state.rule_set_sha256}
    return {**details, **state.facts, **state.failure_details}


def _record_job_event(  # noqa: PLR0913 -- the log columns a job event carries
    case_dir: Path,
    job: dict[str, Any],
    *,
    event: str,
    actor_username: str,
    actor_origin: str,
    result_status: str = "success",
    error_code: str | None = None,
    message: str | None = None,
    state: _RunState | None = None,
) -> None:
    """Append one ``adhoc_analysis_start`` / ``_finish`` or ``adhoc_derivation_start`` / ``_finish``; best-effort like every operation record."""
    details = None if state is None else _finish_details(job, state)
    with contextlib.suppress(OSError):
        append_operation_entry(
            case_dir=case_dir,
            case_id=case_dir.name,
            event_type=event,
            result_status=result_status,
            actor_username=actor_username,
            actor_origin=actor_origin,
            operation_id=str(job["operation_id"]),
            host_id=str(job["host_id"]),
            artifact_id=str(job["artifact_id"]),
            error_code=error_code,
            message=message,
            details=details,
        )


def main(argv: list[str] | None = None) -> int:
    """The module entry the detached worker is started with; exit 1 only for a job that failed."""
    parser = argparse.ArgumentParser(
        prog="python -m atoami.runners.memory.adhoc_worker",
        description="Run one accepted ad-hoc job; started by start_adhoc_analysis or start_adhoc_derivation, not by hand.",
    )
    parser.add_argument("--case-dir", type=Path, required=True, help="the directory of the case that accepted the job")
    parser.add_argument("--operation-id", required=True, help="the operation the acceptance published")
    parser.add_argument("--tools", type=Path, required=True, help="tools.yaml the server loaded (tools.volatility3, tools.yara_x)")
    parser.add_argument("--actor-username", required=True, help="the actor the acceptance was recorded under")
    parser.add_argument("--actor-origin", required=True, help="the channel the acceptance arrived on")
    parser.add_argument(
        "--timeout-seconds", type=float, required=True, help="the timeout_seconds of the job's mcp.adhoc section the server accepted the job under"
    )
    parser.add_argument("--max-rows", type=int, required=True, help="the max_rows of the job's mcp.adhoc section the server accepted the job under")
    args = parser.parse_args(argv)
    # Its stdout and stderr are in the case, which a full disk can stop: the per-user log file is where the path is kept (ADR-0214).
    configure_logging()
    try:
        result = run_adhoc_job(
            args.case_dir,
            args.operation_id,
            tools_config_path=args.tools,
            actor_username=args.actor_username,
            actor_origin=args.actor_origin,
            timeout_seconds=args.timeout_seconds,
            max_rows=args.max_rows,
        )
    except Exception as exc:  # noqa: BLE001 -- the detached worker's traceback would reach no one; leave the fact in its exit code
        print(f"adhoc worker for {args.operation_id} ended unexpectedly: {exc}", file=sys.stderr)
        return 2
    return 1 if result.end is AdhocJobEnd.FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
