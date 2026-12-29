# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What a normalized-store read must establish before it may return a page.

The MCP read tools take no lock (a 60-minute ``run`` and a query must never wait on each other),
so a read observes the writers instead, in the order docs/mcp/02-query-contract.md
「読み取り区間の観測プロトコル」 fixes:

1. the case run lock: is a writer active over the stores this read touches (:func:`check_write_scope`);
2. the fingerprint of every participating store before the read and again after it
   (:func:`fingerprint`).

Neither check alone is enough. The lock says a writer is active now; the fingerprint says one
started and finished while the read was in progress. A page that mixes generations is never
returned (ADR-0024), and the lock is looked at first because a fingerprint match across an
interval in which a writer was active proves nothing: the generation counter advances per merge,
not per row.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from atoami.atomic_io import read_text_with_retry
from atoami.core.meta import NORMALIZED_DB_FILENAME, load_meta_json
from atoami.core.run_lock import read_lock_holder
from atoami.mcp.catalog import HostRecord, load_catalog
from atoami.mcp.envelopes import IncompleteSource
from atoami.mcp.errors import ToolFailure, disk_full_failure
from atoami.mcp.record_sql import open_store, store_holds_rows
from atoami.vocabulary import ArtifactType, Capability

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from atoami.mcp.context import McpContext

#: The ``_meta.json.runners[].status`` values that say a runner's last run did not complete (docs/design/07-job-scheduler.md「差分実行」).
INCOMPLETE_STATUSES = ("canceled", "failed", "running", "skipped")
SOURCE_NOT_COMPLETED = "W_QUERY_SOURCE_NOT_COMPLETED"
SOURCE_EMPTY = "W_QUERY_SOURCE_EMPTY"
#: No artifact of a type the Capability reads is registered, although the host's disk image was extracted with a profile: the extraction registered none
#: (whether the profile targets the type is not checked).
ARTIFACT_NOT_FOUND = "W_QUERY_ARTIFACT_NOT_FOUND"
#: No artifact of a type the Capability reads is registered, and nothing says an extraction could have found one (not extracted yet, or an input
#: that is registered by hand, such as a memory image).
ARTIFACT_NOT_REGISTERED = "W_QUERY_ARTIFACT_NOT_REGISTERED"
#: Types an extraction never makes: inputs registered by hand, and the derived files a dump job registers.
_NOT_EXTRACTED_TYPES = frozenset({ArtifactType.MEMORY_DIR, ArtifactType.DISK_IMAGE, ArtifactType.DERIVED_FILES})


@dataclass(frozen=True, slots=True)
class Store:
    """One ``<host>/<artifact>/<capability>/normalized.sqlite`` a read draws on."""

    host_id: str
    artifact_id: str
    path: Path

    @property
    def key(self) -> str:
        return f"{self.host_id}/{self.artifact_id}"


def check_write_scope(context: McpContext, case_id: str, host_id: str | None) -> None:
    """Refuse the read while the lock's write scope covers the stores it would draw on.

    The scope is the lock's ``write_hosts`` (ADR-0024): the lock is held and either it publishes no
    scope, or the read names no host and the scope is not empty, or the read's host is in it. No
    lock means no writer. A lock that exists but cannot be read gives no scope to compare, so the
    read is refused with a different error than "wait": nothing says whether a writer is running.
    """
    holder = read_lock_holder(context.cases_dir / case_id)
    if holder is None:
        return
    if not holder:
        raise ToolFailure(
            error_code="E_QUERY_LOCK_UNREADABLE",
            message=(
                f"the run lock of case {case_id!r} exists but cannot be read, so whether a writer is active cannot be told; "
                "ask the investigator on the analysis host to check for a running operation"
            ),
            details={"case_id": case_id, "required_operation": "operator_intervention"},
        )
    raw = holder.get("write_hosts")
    write_hosts = list(raw) if isinstance(raw, list) and all(isinstance(item, str) for item in raw) else None
    if write_hosts is not None and (not write_hosts or (host_id is not None and host_id not in write_hosts)):
        return
    raise ToolFailure(
        error_code="E_QUERY_STORE_BUSY",
        message=(
            f"case {case_id!r} is being written by {holder.get('operation')!r}; retry after the operation finishes, "
            "or narrow host_id to a host it is not writing. If this stopped a paged read, it is not the end of the results: "
            "the rows already returned are what was read before, and the same cursor is tried again once the operation has finished "
            "(if the stores changed meanwhile, E_QUERY_STORE_CHANGED says to read again from the first page)"
        ),
        details={
            "operation_id": holder.get("operation_id"),
            "operation": holder.get("operation"),
            "write_hosts": write_hosts,
            "retry_after_operation": True,
        },
    )


def _scoped_artifacts(context: McpContext, case_id: str, host_id: str | None, artifact_id: str | None) -> list[tuple[str, str]]:
    """The registered ``(host_id, artifact_id)`` pairs the request names, ascending.

    A host or artifact that is not registered is an error and not an empty result: an empty result
    reads as "nothing was found there".
    """
    catalog = load_catalog(context.cases_dir, case_id)
    hosts = [host for host in catalog.hosts if host_id is None or host.host_id == host_id]
    if host_id is not None and not hosts:
        raise _not_registered(case_id, host_id=host_id)
    pairs = [
        (host.host_id, artifact.artifact_id)
        for host in hosts
        for artifact in host.artifacts
        if artifact_id is None or artifact.artifact_id == artifact_id
    ]
    if artifact_id is not None and not pairs:
        raise _not_registered(case_id, host_id=host_id, artifact_id=artifact_id)
    return pairs


def participating_stores(context: McpContext, case_id: str, capability: str, host_id: str | None, artifact_id: str | None) -> list[Store]:
    """The stores a read of ``capability`` draws on, ascending by ``(host_id, artifact_id)``.

    Registered hosts and artifacts (narrowed by the request) that hold a store for the Capability.
    """
    stores: list[Store] = []
    for host, artifact in _scoped_artifacts(context, case_id, host_id, artifact_id):
        path = context.cases_dir / case_id / host / artifact / capability / NORMALIZED_DB_FILENAME
        if path.is_file():
            stores.append(Store(host, artifact, path))
    return stores


def incomplete_sources(  # noqa: PLR0913 -- the scope of a read and the sources it reads are separate by nature
    context: McpContext,
    *,
    case_id: str,
    capability: str,
    host_id: str | None,
    artifact_id: str | None,
    sources: list[str] | None,
) -> list[IncompleteSource]:
    """The sources this read draws on whose last run did not complete, ascending by ``(host, artifact, source)``.

    Decided from ``_meta.json`` of every registered artifact in scope and not from the participating stores:
    a Runner writes its store at the end of a run, so one that failed or was canceled on its first run, before that commit, has none
    (docs/mcp/02-query-contract.md「最後の実行が完了していないソース」). ``sources`` is what the read selects by
    ``_source``; ``None`` means every source.
    """
    scope = ReadScope(case_id=case_id, capability=capability, host_id=host_id, artifact_id=artifact_id, sources=sources)
    found = [
        IncompleteSource(host_id=host, artifact_id=artifact, capability=capability, source=entry["runner"], status=entry["status"])
        for host, artifact, entry in _read_entries(context, scope)
        if entry.get("status") in INCOMPLETE_STATUSES
    ]
    return sorted(found, key=lambda item: (item.host_id, item.artifact_id, item.capability, item.source))


@dataclass(frozen=True, slots=True)
class ReadScope:
    """What one read of one Capability draws on: the scope narrowed by the request, and the sources it selects (``None``: every one)."""

    case_id: str
    capability: str
    host_id: str | None
    artifact_id: str | None
    sources: list[str] | None


@dataclass(frozen=True, slots=True)
class SourceState:
    """What the sources a read draws on are in."""

    #: The sources whose last run did not complete.
    unfinished: list[IncompleteSource]
    #: Every source read completed and produced no rows.
    empty: bool
    #: The warning codes of the hosts that have no artifact of a type the read needs; empty unless that holds for every Capability read.
    missing: tuple[str, ...]


def source_state(context: McpContext, scopes: list[ReadScope]) -> SourceState:
    """What the sources of the scopes are in: not completed, completed without rows, or no artifact of their type at all.

    One pass over the ``_meta.json`` of the scopes decides the first two (docs/mcp/02-query-contract.md「最後の実行が完了していないソース」
    「行を1件も出さなかったソース」). Only when the entries say every source is empty are the participating stores asked
    for a row of those sources, because a store can keep rows whose entry is missing. The third needs no entry: it is the
    absence of any registered artifact of the type (docs/mcp/02-query-contract.md「型のアーティファクトが無いソース」).
    """
    unfinished: list[IncompleteSource] = []
    seen = has_rows = False
    for scope in scopes:
        for host, artifact, entry in _read_entries(context, scope):
            seen = True
            if entry.get("status") in INCOMPLETE_STATUSES:
                unfinished.append(
                    IncompleteSource(host_id=host, artifact_id=artifact, capability=scope.capability, source=entry["runner"], status=entry["status"])
                )
            elif entry.get("status") != "completed" or entry.get("record_count") != 0 or entry.get("parent_record_count") not in (0, None):
                has_rows = True
    unfinished.sort(key=lambda item: (item.host_id, item.artifact_id, item.capability, item.source))
    empty = seen and not has_rows and not unfinished and not any(_stores_hold_rows(context, scope) for scope in scopes)
    return SourceState(unfinished, empty, () if seen else _missing_artifacts(context, scopes))


def _missing_artifacts(context: McpContext, scopes: list[ReadScope]) -> tuple[str, ...]:
    """The warning codes for hosts with no artifact of the type, when that holds for every scope; else none.

    A scope counts only when it is a whole host or case (no ``artifact_id``) of a Capability that config.yaml maps to artifact types,
    and no participating store exists: a store means analysis ran, with ``_meta.json`` or its entry lost or the types configured since.
    A host is "extracted" when each disk image registered on it has an extraction that applied a profile, and the type is one an extraction can make.
    """
    codes: set[str] = set()
    for scope in scopes:
        mapping = context.runtime_config.capabilities.get(Capability(scope.capability)) if scope.capability in Capability else None
        if mapping is None or scope.artifact_id is not None or participating_stores(context, scope.case_id, scope.capability, scope.host_id, None):
            return ()
        types = set(mapping.artifact_types)
        hosts = [host for host in load_catalog(context.cases_dir, scope.case_id).hosts if scope.host_id in (None, host.host_id)]
        if not hosts or any(artifact.type in types for host in hosts for artifact in host.artifacts):
            return ()
        extractable = not types <= _NOT_EXTRACTED_TYPES
        codes.update(ARTIFACT_NOT_FOUND if extractable and _extracted(context, scope.case_id, host) else ARTIFACT_NOT_REGISTERED for host in hosts)
    return tuple(sorted(codes))


def _extracted(context: McpContext, case_id: str, host: HostRecord) -> bool:
    """Whether the host has a disk image and every one was extracted with a profile (not only by ad-hoc paths).

    ``extract_manifest.json`` records, per volume, the profile the last profile extraction applied (empty or absent when none did).
    A path-only extraction registers files without searching for any type, so it says nothing about a type's absence.
    """
    images = [artifact.artifact_id for artifact in host.artifacts if artifact.type in (ArtifactType.DISK_IMAGE, ArtifactType.COLLECTION_DIR)]
    return bool(images) and all(
        _profile_applied(context.cases_dir / case_id / host.host_id / "extracted" / image / "extract_manifest.json") for image in images
    )


def _profile_applied(manifest: Path) -> bool:
    try:
        volumes = json.loads(read_text_with_retry(manifest, missing_waits=()))["volumes"]
        return any(volume.get("profile_name") is not None and bool(volume.get("profile_sha256")) for volume in volumes)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def _stores_hold_rows(context: McpContext, scope: ReadScope) -> bool:
    stores = participating_stores(context, scope.case_id, scope.capability, scope.host_id, scope.artifact_id)
    return any(store_holds_rows(store.path, scope.capability, scope.sources) for store in stores)


def source_warnings(state: SourceState) -> list[str]:
    """The warnings that say what the sources read are in: not completed, completed without rows, or without an artifact (none hold together)."""
    if state.unfinished:
        return [SOURCE_NOT_COMPLETED]
    return [SOURCE_EMPTY] if state.empty else list(state.missing)


def _read_entries(context: McpContext, scope: ReadScope) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """``(host, artifact, entry)`` for each ``runners[]`` entry of the scope's sources in the ``_meta.json`` of the scope."""
    case_id, capability, sources = scope.case_id, scope.capability, scope.sources
    for host, artifact in _scoped_artifacts(context, case_id, scope.host_id, scope.artifact_id):
        try:
            meta = load_meta_json(context.cases_dir / case_id / host / artifact / capability / "_meta.json")
        except (OSError, ValueError) as exc:
            raise ToolFailure(
                error_code="E_INTERNAL",
                message=f"the _meta.json of {host}/{artifact}/{capability} in case {case_id!r} cannot be read ({type(exc).__name__})",
                details={"case_id": case_id, "host_id": host, "artifact_id": artifact},
            ) from exc
        runners = meta.get("runners")
        for entry in runners if isinstance(runners, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("runner"), str) and (sources is None or entry["runner"] in sources):
                yield host, artifact, entry


def _not_registered(case_id: str, *, host_id: str | None, artifact_id: str | None = None) -> ToolFailure:
    named = {
        "case_id": case_id,
        **({"host_id": host_id} if host_id is not None else {}),
        **({"artifact_id": artifact_id} if artifact_id is not None else {}),
    }
    what = f"artifact {artifact_id!r}" if artifact_id is not None else f"host {host_id!r}"
    return ToolFailure(
        error_code="E_INPUT_NOT_FOUND",
        message=f"{what} is not registered in case {case_id!r}; call list_hosts / list_artifacts for the registered ones",
        details=named,
    )


def store_digest(store: Store, case_id: str) -> str:
    """A short digest of everything that says this store's rows may have changed.

    The store's own generation counter is the row-level signal; ``_meta.json``'s ``updated_at`` and
    ``runners[]`` counts catch the changes the counter does not describe (docs/mcp/02-query-contract.md
    「参加ストアの世代指紋」). ``_meta.json`` alone could not stand in for the counter: its update is
    allowed to fail after the rows have committed.
    """
    try:
        with closing(open_store(store.path)) as conn:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        meta = load_meta_json(store.path.parent / "_meta.json")
    except (sqlite3.Error, OSError, ValueError) as exc:
        # A filesystem without room cannot even create the store's ``-shm``, so a completed store reads
        # as unreadable; that is the resource failure of 03章「資源」, not an internal one.
        failure = disk_full_failure(exc, store.path.parent)
        if failure is not None:
            raise failure from exc
        raise ToolFailure(
            error_code="E_INTERNAL",
            message=f"the store {store.key} of case {case_id!r} cannot be read ({type(exc).__name__})",
            details={"case_id": case_id, "host_id": store.host_id, "artifact_id": store.artifact_id},
        ) from exc
    runners = meta.get("runners")
    summary: list[Any] = sorted(
        ([item.get("runner"), item.get("record_count"), item.get("parent_record_count")] for item in runners if isinstance(item, dict))
        if isinstance(runners, list)
        else [],
        key=json.dumps,
    )
    material = json.dumps([version, meta.get("updated_at"), summary], separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]


def fingerprint(context: McpContext, case_id: str, capability: str, host_id: str | None, artifact_id: str | None) -> dict[str, str]:
    """The ``host/artifact -> digest`` map of the participating stores right now.

    The set of stores is part of it: a store that appeared or vanished during a read changes the
    keys, which is how a new artifact's analysis finishing mid-read is caught.
    """
    return {store.key: store_digest(store, case_id) for store in participating_stores(context, case_id, capability, host_id, artifact_id)}


def changed_stores(before: dict[str, str], after: dict[str, str], capability: str | None) -> list[dict[str, str]]:
    """Name the stores whose digest differs (or that exist on one side only), as ``details`` wants them.

    A key is ``host/artifact`` when the read is of one Capability (``capability`` says which) and
    ``capability/host/artifact`` when it spans several (``capability`` is ``None``).
    """
    keys = sorted(key for key in before.keys() | after.keys() if before.get(key) != after.get(key))
    named = []
    for key in keys:
        parts = key.split("/")
        named.append({"host_id": parts[-2], "artifact_id": parts[-1], "capability": capability if capability is not None else parts[0]})
    return named


def store_changed(before: dict[str, str], after: dict[str, str], capability: str | None, *, detected_at: str) -> ToolFailure:
    """``E_QUERY_STORE_CHANGED``: the page is not returned, and the caller starts over."""
    stores = changed_stores(before, after, capability)
    return ToolFailure(
        error_code="E_QUERY_STORE_CHANGED",
        message="a store this query reads changed while it was being read; restart from the first page",
        details={**stores[0], "changed_stores": stores, "restart_from_first_page": True, "detected_at": detected_at},
    )


def observed_read[T](  # noqa: PLR0913 -- the protocol's inputs are separate by nature
    context: McpContext,
    *,
    case_id: str,
    host_id: str | None,
    capability: str | None,
    snapshot: Callable[[], dict[str, str]],
    bound: dict[str, str] | None,
    read: Callable[[], T],
) -> tuple[T, dict[str, str]]:
    """Run ``read`` under the observation protocol and return its result with the fingerprint it was read at.

    The order is the contract's (docs/mcp/02-query-contract.md「読み取り区間の観測プロトコル」): the writers
    first, then the stores before the read -- compared with the cursor's if there is one -- then the read,
    then the writers and the stores again. A read that saw a writer, or a store that moved, is never returned:
    the page would mix generations. ``capability`` is ``None`` for a read that spans Capabilities.
    """
    check_write_scope(context, case_id, host_id)
    before = snapshot()
    if bound is not None and bound != before:
        raise store_changed(bound, before, capability, detected_at="page_boundary")
    result = read()
    check_write_scope(context, case_id, host_id)
    after = snapshot()
    if after != before:
        raise store_changed(before, after, capability, detected_at="read_interval")
    return result, before
