# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Shared scaffolding for the MCP server tests: case fixtures and an in-process client.

The server is exercised through the SDK's in-process client, which is the same ``tools/list``
and ``tools/call`` path an external client takes, minus the transport
(docs/design/14-quality-and-ops.md 14.8「テスト方式」).
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio
import yaml
from mcp import Client, types

from atoami.mcp.context import McpContext, load_context
from atoami.mcp.server import build_server

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
MCP_CONFIG_PATH = REPO_ROOT / "config" / "mcp.yaml"


def make_context(
    cases_dir: Path, *, default_limit: int | None = None, max_limit: int | None = None, max_response_chars: int | None = None
) -> McpContext:
    """Load the repository's own config, with the page-size bounds optionally lowered so paging needs few fixtures."""
    context = load_context(config_path=CONFIG_PATH, mcp_config_path=MCP_CONFIG_PATH, cases_dir=cases_dir)
    mcp_config = context.mcp_config.model_copy(deep=True)
    if default_limit is not None:
        mcp_config.mcp.query.default_limit = default_limit
    if max_limit is not None:
        mcp_config.mcp.query.max_limit = max_limit
    if max_response_chars is not None:
        mcp_config.mcp.query.max_response_chars = max_response_chars
    return replace(context, mcp_config=mcp_config)


def host_entry(host_id: str, *, os: str = "windows", hostname: str | None = None, artifacts: tuple[tuple[str, str], ...] = ()) -> dict[str, Any]:
    """A ``hosts[]`` element; ``artifacts`` is ``(artifact_id, type)`` pairs. Artifact files are not created: discovery never opens them."""
    return {
        "host_id": host_id,
        "hostname": hostname,
        "os": os,
        "artifacts": [
            {
                "artifact_id": artifact_id,
                "type": artifact_type,
                "path": f"/evidence/{artifact_id}",
                "sha256": "0" * 64,
                "registered_at": "2026-01-01T00:00:00Z",
            }
            for artifact_id, artifact_type in artifacts
        ],
    }


def write_case(
    cases_dir: Path,
    case_id: str,
    *,
    name: str | None = None,
    creation_operation_id: str | None = None,
    hosts: list[dict[str, Any]] | None = None,
    updated_at: str = "2026-01-01T00:00:00Z",
) -> Path:
    """Write ``{cases_dir}/{case_id}/case.yaml`` and return the case directory."""
    case_dir = cases_dir / case_id
    case_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": "1.0",
        "case_id": case_id,
        "name": name or case_id,
        "creation_operation_id": creation_operation_id or f"op-{case_id}",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": updated_at,
        "hosts": hosts or [],
    }
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest, allow_unicode=True), encoding="utf-8")
    return case_dir


def write_meta(case_dir: Path, host_id: str, artifact_id: str, capability: str, runners: list[tuple[str, str]]) -> None:
    """Write ``_meta.json`` recording ``(runner, status)`` entries, as the scheduler does."""
    capability_dir = case_dir / host_id / artifact_id / capability
    capability_dir.mkdir(parents=True, exist_ok=True)
    (capability_dir / "_meta.json").write_text(
        json.dumps({"runners": [{"runner": runner, "status": status} for runner, status in runners]}),
        encoding="utf-8",
    )


def with_client[T](context: McpContext, scenario: Callable[[Client], Awaitable[T]], *, mode: str = "auto", client_name: str | None = None) -> T:
    """Run ``scenario`` against a server built for ``context``, connected by the in-process client."""

    async def run() -> T:
        info = types.Implementation(name=client_name, version="0") if client_name else None
        async with Client(build_server(context), mode=mode, client_info=info) as client:  # type: ignore[arg-type]
            return await scenario(client)

    return anyio.run(run)


def call_tool(context: McpContext, name: str, arguments: dict[str, Any] | None = None, *, client_name: str | None = None) -> types.CallToolResult:
    async def scenario(client: Client) -> types.CallToolResult:
        return await client.call_tool(name, arguments or {})

    return with_client(context, scenario, client_name=client_name)


def ok(context: McpContext, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call a tool that must succeed and return its ``structuredContent``."""
    result = call_tool(context, name, arguments)
    assert not result.is_error, result.structured_content
    assert result.structured_content is not None
    return result.structured_content


def operation_status(context: McpContext, case_id: str, operation_id: str) -> Any:  # noqa: ANN401 -- the status tool's element model
    """The ``get_operation_status`` element of one operation, asked without waiting, through the handler itself.

    The handler is a coroutine function, so a test that wants the model and not the wire result runs it here.
    """
    from atoami.mcp.operation_status import GET_OPERATION_STATUS_TOOL  # noqa: PLC0415

    result = anyio.run(GET_OPERATION_STATUS_TOOL.handler, context, {"case_id": case_id, "operation_ids": [operation_id], "wait_seconds": 0})
    (element,) = result.operations
    return element


def error(context: McpContext, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call a tool that must fail as a tool error and return the error object."""
    result = call_tool(context, name, arguments)
    assert result.is_error
    assert result.structured_content is None
    (content,) = result.content
    assert isinstance(content, types.TextContent)
    return json.loads(content.text)


# --- normalized stores ---------------------------------------------------------------------------


def _now() -> str:
    return "2026-01-01T00:00:00Z"


def write_meta_for_store(
    case_dir: Path, host_id: str, artifact_id: str, capability: str, counts: dict[str, int], *, updated_at: str | None = None
) -> None:
    """Write ``_meta.json`` for a store: one completed ``runners[]`` entry per ``{runner: record_count}``."""
    capability_dir = case_dir / host_id / artifact_id / capability
    capability_dir.mkdir(parents=True, exist_ok=True)
    (capability_dir / "_meta.json").write_text(
        json.dumps(
            {
                "updated_at": updated_at or _now(),
                "runners": [
                    {"runner": runner, "status": "completed", "record_count": count, "parent_record_count": None} for runner, count in counts.items()
                ],
            }
        ),
        encoding="utf-8",
    )


def write_store(
    case_dir: Path,
    host_id: str,
    artifact_id: str,
    capability: str,
    rows: list[dict[str, Any]],
    *,
    source: str = "atoami.runners.test.TestRunner",
    version: int = 1,
) -> Path:
    """Create a pattern-A ``normalized.sqlite`` the way a runner lays it out, holding ``rows``.

    A row lists the columns it sets; the provenance columns default to the store's own and ``_source`` to
    ``source``. ``_meta.json`` is written to match, with the counts the real scheduler would record.
    """
    from atoami.runners.base import BaseRunner  # noqa: PLC0415
    from atoami.runners.schema import CAPABILITY_COLUMNS, COMMON_COLUMNS  # noqa: PLC0415

    path = case_dir / host_id / artifact_id / capability / "normalized.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    columns = [*COMMON_COLUMNS, *CAPABILITY_COLUMNS[capability]]
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        cursor = conn.cursor()
        BaseRunner._create_records_table(cursor, capability)
        for row in rows:
            values = {"_host_id": host_id, "_artifact_id": artifact_id, "_source": source, **row}
            cursor.execute(
                f"INSERT INTO records ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
                [values.get(column) for column in columns],
            )
        cursor.execute(f"PRAGMA user_version = {version}")
        conn.commit()
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.get("_source", source)] = counts.get(row.get("_source", source), 0) + 1
    write_meta_for_store(case_dir, host_id, artifact_id, capability, counts or {source: 0})
    return path


def write_registry_store(case_dir: Path, host_id: str, artifact_id: str, rows: list[dict[str, Any]], *, source: str, version: int = 1) -> Path:
    """Create a ``registry_entries`` store (pattern B) from flat rows: a row's ``timestamp`` becomes its ``key_last_write_timestamp`` child.

    A row without a ``timestamp`` is stored alone, as a row whose key write time RECmd did not give.
    """
    parents = []
    for row in rows:
        parent = {name: value for name, value in row.items() if name not in {"timestamp", "timestamp_unix_ms", "action"}}
        if row.get("timestamp") is not None:
            parent["events"] = [(None, row["timestamp"], row.get("timestamp_unix_ms"), "key_last_write_timestamp")]
        parents.append(parent)
    return write_pattern_b_store(case_dir, host_id, artifact_id, "registry_entries", parents, source=source, version=version)


def write_pattern_b_store(
    case_dir: Path,
    host_id: str,
    artifact_id: str,
    capability: str,
    parents: list[dict[str, Any]],
    *,
    source: str,
    version: int = 1,
) -> Path:
    """Create a pattern-B store. A parent dict sets parent columns and ``events`` as ``(action, timestamp, unix_ms, *record column values)``.

    A parent with no ``events`` is stored alone: a row with no time.
    """
    from atoami.runners.schema import CHILD_TABLE_SPECS  # noqa: PLC0415

    spec = CHILD_TABLE_SPECS[capability]

    path = case_dir / host_id / artifact_id / capability / "normalized.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        cursor = conn.cursor()
        cursor.execute(spec.create_parent_table_sql())
        cursor.execute(spec.create_records_table_sql())
        for statement in spec.create_index_sql():
            cursor.execute(statement)
        event_count = 0
        for parent in parents:
            record = {"_host_id": host_id, "_artifact_id": artifact_id, "_source": source, **{k: v for k, v in parent.items() if k != "events"}}
            values = spec.row_values(record)
            names = list(values)
            cursor.execute(f"INSERT INTO {spec.parent_table} ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})", list(values.values()))
            parent_id = cursor.lastrowid
            for event in parent.get("events", []):
                cursor.execute(spec.insert_event_sql(), (parent_id, *event))
                event_count += 1
        cursor.execute(f"PRAGMA user_version = {version}")
        conn.commit()
    write_meta_for_store(case_dir, host_id, artifact_id, capability, {source: event_count})
    return path


def write_prefetch_store(
    case_dir: Path,
    host_id: str,
    artifact_id: str,
    files: list[dict[str, Any]],
    *,
    source: str = "atoami.runners.prefetch.scca.SccaPrefetchRunner",
    version: int = 1,
) -> Path:
    """Create a pattern-B ``prefetch_execution`` store. A file dict sets parent columns and ``events`` as ``(action, timestamp, unix_ms, time_kind)``."""
    return write_pattern_b_store(case_dir, host_id, artifact_id, "prefetch_execution", files, source=source, version=version)


def rewrite_store(path: Path, *, extra_row: dict[str, Any] | None = None, bump: bool = True) -> None:
    """Simulate a writer: add a row (optionally) and advance the store generation counter in the same commit."""
    with closing(sqlite3.connect(path)) as conn:
        if extra_row is not None:
            columns = list(extra_row)
            conn.execute(f"INSERT INTO records ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})", list(extra_row.values()))
        if bump:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            conn.execute(f"PRAGMA user_version = {version + 1}")
        conn.commit()


def write_lock(case_dir: Path, **fields: object) -> Path:
    """Create ``run.lock`` as the scheduler does, with the given holder fields (``write_hosts`` among them)."""
    holder = {
        "case_id": case_dir.name,
        "operation": "run",
        "operation_id": "op-test",
        "pid": 1,
        "hostname": "h",
        "actor_username": "u",
        "acquired_at": _now(),
        **fields,
    }
    path = case_dir / "run.lock"
    path.write_text(json.dumps(holder), encoding="utf-8")
    return path
