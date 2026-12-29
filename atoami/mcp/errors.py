# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Tool-error vocabulary and the exception that carries it.

docs/mcp/03-error-model.md is the contract: nearly every failure of this server is a
tool error (``isError: true``) whose body is one error object, so that the model reads
the reason and the next step instead of a bare protocol failure.

:data:`ERROR_CODES` is the whole vocabulary of that chapter, including the codes of
tools that are not implemented yet. A handler cannot raise a code the chapter does not
define, and the contract test compares this set with the chapter's tables.
"""

from __future__ import annotations

import difflib
import logging
import sqlite3
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from atoami.core.failure import (
    DISK_FULL_FREE_BYTES,
    LOCATION_CASE,
    LOCATION_TEMP,
    FullPlace,
    full_disk_message,
    holds_errno_full_disk,
    is_disk_full,
    locate_full_place,
    sqlite_temp_directory,
    temp_directory,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

logger = logging.getLogger(__name__)

ERROR_CODES: frozenset[str] = frozenset(
    {
        # Query
        "E_QUERY_INVALID_PARAM",
        "E_QUERY_CASE_NOT_FOUND",
        "E_QUERY_CAPABILITY_NOT_FOUND",
        "E_QUERY_INTENT_NOT_FOUND",
        "E_QUERY_CATEGORY_INVALID",
        "E_QUERY_FIELD_UNKNOWN",
        "E_QUERY_CURSOR_INVALID",
        "E_QUERY_STORE_CHANGED",
        "E_QUERY_STORE_OUTDATED",
        "E_QUERY_CASE_MANIFEST_CHANGED",
        "E_QUERY_CASE_SET_CHANGED",
        "E_QUERY_STORE_BUSY",
        "E_QUERY_LOCK_UNREADABLE",
        "E_QUERY_DATETIME_INVALID",
        "E_QUERY_FILTER_UNSUPPORTED",
        "E_QUERY_TOO_MANY_GROUPS",
        "E_QUERY_TOOL_UNAVAILABLE",
        # Investigation record
        "E_RECORD_CONFLICT",
        "E_RECORD_INVALID",
        "E_RECORD_LIMIT",
        "E_RECORD_NOT_FOUND",
        "E_RECORD_UNAVAILABLE",
        # Evidence access
        "E_EVIDENCE_ACCESS_DISABLED",
        "E_EVIDENCE_NOT_FOUND",
        "E_EVIDENCE_PATH_INVALID",
        "E_EVIDENCE_NOT_MATERIALIZED",
        "E_INPUT_HASH_MISMATCH",
        "E_EVIDENCE_BINARY_NOT_READABLE",
        "E_EVIDENCE_TOO_LARGE",
        "E_EVIDENCE_DECODE_FAILED",
        "E_EVIDENCE_SEARCH_TIMEOUT",
        "E_EVIDENCE_UNREADABLE",
        # Ad-hoc query
        "E_ADHOC_TOOL_UNAVAILABLE",
        "E_ADHOC_PARAM_INVALID",
        "E_ADHOC_REF_INVALID",
        "E_ADHOC_TIMEOUT",
        "E_ADHOC_RESULT_TOO_LARGE",
        "E_ADHOC_MEMORY_NOT_ANALYZED",
        "E_ADHOC_JOB_LIMIT",
        "E_ADHOC_RESULT_NOT_READY",
        "E_ADHOC_RESULT_UNAVAILABLE",
        "E_ADHOC_RESULT_DELETED",
        "E_ADHOC_DUMP_TOO_LARGE",
        "E_ADHOC_DUMP_OUTPUT_INVALID",
        "E_ADHOC_DUMP_NOTHING_WRITTEN",
        "E_ADHOC_OUTPUT_NOT_TEXT",
        "E_ADHOC_OUTPUT_TOO_LARGE",
        "E_ADHOC_RULES_INVALID",
        "E_ADHOC_INPUT_UNPARSEABLE",
        "E_ADHOC_PASSWORD_REQUIRED",
        "E_TOOL_EXEC_FAILED",
        # Start / cancel
        "E_TOOL_PARAM_UNSUPPORTED",
        "E_STATE_CONFLICT_RUNNING",
        "E_STATE_NOT_RUNNING",
        "E_OPERATION_NOT_FOUND",
        "E_OPERATION_NOT_CURRENT",
        "E_OPERATION_NOT_ACCEPTED",
        "E_OPERATION_RECORD_INCOMPLETE",
        "E_OPERATION_WORKER_SPAWN_FAILED",
        "E_OPERATION_WORKER_EXITED_BEFORE_START",
        "E_INPUT_NOT_FOUND",
        "E_NO_SUPPORTED_ARTIFACT",
        "E_ARTIFACT_REQUIRES_EXTRACT",
        "E_SECRETS_FILE_UNREADABLE",
        "E_SECRETS_FILE_INVALID",
        "E_IMAGE_OPEN_FAILED",
        "E_IMAGE_UNSUPPORTED_CONTAINER",
        "E_COLLECTION_LAYOUT_UNKNOWN",
        "E_COLLECTION_UNSAFE_ENTRY",
        "E_EXTRACT_LAYOUT_CHANGED",
        "E_EXTRACT_PROFILE_INVALID",
        "E_EXTRACT_IO_FAILED",
        # Resources
        "E_DISK_FULL",
        "E_RESOURCE_EXHAUSTED",
        # Internal
        "E_INTERNAL",
    }
)


class ErrorObject(BaseModel):
    """The body of a tool error (docs/mcp/03-error-model.md「ツールエラーの形」)."""

    model_config = ConfigDict(extra="forbid")

    error_code: str
    message: str
    #: Extra keys are the point: ``details`` carries the machine-readable next step.
    details: dict[str, Any] = Field(default_factory=dict)


class ToolFailure(Exception):  # noqa: N818 -- named for the contract's "tool error", not as a generic *Error
    """A business-level failure a tool reports as ``isError: true``."""

    def __init__(self, *, error_code: str, message: str, details: dict[str, Any] | None = None) -> None:
        if error_code not in ERROR_CODES:
            msg = f"{error_code!r} is not an error code of docs/mcp/03-error-model.md"
            raise ValueError(msg)
        super().__init__(f"{error_code}: {message}")
        self.error_object = ErrorObject(error_code=error_code, message=message, details=details or {})


def store_outdated(column: str, path: Path) -> ToolFailure:
    """``E_QUERY_STORE_OUTDATED``: the store was made before the column a query names existed, so the column has no values to filter or return.

    The store's rows are not wrong; it is a store a runner of an older version wrote. Answering ``0 rows`` would read as "nothing matches",
    so the call fails and says how to get the column (docs/mcp/03-error-model.md, ADR-0250). The store's place is read from its path
    (``<case>/<host>/<artifact>/<capability>/normalized.sqlite``).
    """
    capability_dir = path.parent
    return ToolFailure(
        error_code="E_QUERY_STORE_OUTDATED",
        message=(
            f"the store of {capability_dir.name!r} for artifact {capability_dir.parent.name!r} has no column {column!r}: "
            "it was analyzed by an older version of the runner; reanalyze it (start_analysis with mode=force) or leave the column out of the query"
        ),
        details={
            "host_id": capability_dir.parent.parent.name,
            "artifact_id": capability_dir.parent.name,
            "capability": capability_dir.name,
            "column": column,
            "remedy": "start_analysis",
            "remedy_arguments": {"mode": "force", "capabilities": [capability_dir.name]},
        },
    )


_MAX_SUGGESTED_FIELDS = 5


def suggested_fields(name: str, available: list[str]) -> list[str]:
    """Up to five of ``available`` close to ``name``: those containing it (any case, in order), then the nearest spellings."""
    lowered = name.lower()
    contained = [field for field in available if lowered in field.lower()]
    rest = [field for field in available if field not in contained]
    close = difflib.get_close_matches(name, rest, n=_MAX_SUGGESTED_FIELDS, cutoff=0.6)
    return [*contained, *close][:_MAX_SUGGESTED_FIELDS]


def unknown_field_failure(*, message: str, field: str, available_fields: list[str]) -> ToolFailure:
    """``E_QUERY_FIELD_UNKNOWN`` with the names to choose from and the ones close to ``field`` (docs/mcp/03-error-model.md, ADR-0189)."""
    return ToolFailure(
        error_code="E_QUERY_FIELD_UNKNOWN",
        message=message,
        details={"field": field, "available_fields": available_fields, "suggested_fields": suggested_fields(field, available_fields)},
    )


def memory_exhausted_failure(artifact_id: str, reason: str) -> ToolFailure:
    """``E_RESOURCE_EXHAUSTED`` for a read the host could not make for want of memory (docs/mcp/03-error-model.md「資源」, ADR-0186).

    The evidence is unchanged and nothing about it caused this; the same call can be sent again once other work on the host has finished.
    """
    return ToolFailure(
        error_code="E_RESOURCE_EXHAUSTED",
        message=(
            f"the host ran out of memory while reading artifact {artifact_id!r} ({reason}); the evidence is unchanged, "
            "and the same call can be sent again once other work on the host has finished"
        ),
        details={"resource": "memory", "artifact_id": artifact_id, "reason": reason},
    )


def _full_disk_failure(full: FullPlace) -> ToolFailure:
    """``E_DISK_FULL`` for the place that is full: what it is, whose it is to fix, and no server path (docs/mcp/03-error-model.md「資源」, ADR-0214)."""
    return ToolFailure(
        error_code="E_DISK_FULL",
        message=full_disk_message(full.location),
        details={"location": full.location, "free_bytes": full.free_bytes, "required_free_bytes": DISK_FULL_FREE_BYTES},
    )


def disk_full_failure(exc: BaseException, directory: Path, *, spill: bool = False) -> ToolFailure | None:
    """The resource failure for a read stopped by space, or ``None`` when it was not space.

    Either signal decides (docs/mcp/03-error-model.md「資源」, ADR-0089): the exception
    chain itself reports a full disk, or the failure is an open/read error -- a
    ``sqlite3.Error`` or ``OSError`` -- while the filesystem holding ``directory`` or the
    temporary directory is below ``DISK_FULL_FREE_BYTES`` free.  The threshold fallback stops
    at the exception kind: corrupt JSON or a failed parse is not cured by free space, and only
    the chain itself can call that kind of failure a full disk.  A read-only open of a WAL
    store still creates ``-shm``, and SQLite reports the space failure under no fixed code --
    hence the probe.  ``spill`` says the read was an aggregation, whose ``GROUP BY`` writes
    SQLite's temporary B-tree: the temporary directory is then the place to name when nothing
    else tells the two apart (ADR-0214).  ``None`` means the caller keeps its own classification.
    """
    spilled = sqlite_temp_directory()
    if spill and spilled is None:
        # A spill's explicit SQLITE_FULL is the temporary directory's, though SQLite's search found none to measure: say so with the space
        # unknown, and let nothing about the case's space decide an error that names no file (ADR-0214).
        if not is_disk_full(exc):
            return None
        if not holds_errno_full_disk(exc):
            logger.error("a full disk stopped a spill and no temp directory could be found to measure: location=temp free_bytes=-1")
            return _full_disk_failure(FullPlace(LOCATION_TEMP, -1))
    temp = [] if spilled is None else [(LOCATION_TEMP, spilled)]
    places = [*temp, (LOCATION_CASE, directory)] if spill else [(LOCATION_CASE, directory), *temp]
    full = locate_full_place(exc, places, probed=1 if isinstance(exc, (sqlite3.Error, OSError)) else 0)
    return None if full is None else _full_disk_failure(full)


def tool_disk_full_failure(exc: BaseException, places: Sequence[tuple[str, Path]]) -> ToolFailure | None:
    """``E_DISK_FULL`` for a child tool that failed while ``places`` were the directories it wrote to, or ``None`` when none is full.

    The tool's own words are not read: a tool that could not write exits non-zero without an ``ENOSPC`` for the server to see, so
    what decides is the free space of the places it was writing to, or the chain when the failure is the server's own write (ADR-0214).
    """
    full = locate_full_place(exc, places, probed=len(places))
    return None if full is None else _full_disk_failure(full)


def unattributed_disk_full_failure(exc: BaseException, cases_dir: Path) -> ToolFailure | None:
    """``E_DISK_FULL`` for a space failure a handler tied to no store or tool: the case root, and the directory each temp writer selected.

    The place is named by the failed file when the error has one, else by whichever of them is below the threshold, else it is ``case``.
    """
    temp = [(LOCATION_TEMP, path) for path in dict.fromkeys((temp_directory(), sqlite_temp_directory())) if path is not None]
    full = locate_full_place(exc, [(LOCATION_CASE, cases_dir), *temp])
    return None if full is None else _full_disk_failure(full)
