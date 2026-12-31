# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Clearing the rows of sources that are no longer configured (docs/design/08-runner-contract.md「Runner構成変更時のクリーンアップ規約」).

A runner that is turned off, replaced or retired leaves its rows in the capability store, and the next run writes the new
runner's rows beside them. ``run`` and ``reanalyze`` therefore start by deleting the rows of every *orphan* source: one the
store (or its ``_meta.json``) holds that the current configuration does not assign to the capability and enable.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

from atoami.atomic_io import atomic_write_json, utc_now_z
from atoami.core.meta import NORMALIZED_DB_FILENAME
from atoami.core.operation_log import append_operation_entry
from atoami.core.store import append_case_warnings, remove_runner_status
from atoami.runners.base import BaseRunner, bump_store_generation, normalized_db_connection
from atoami.runners.schema import CHILD_TABLE_SPECS

if TYPE_CHECKING:
    from atoami.config import CapabilityConfig, CapabilityMappingConfig
    from atoami.core.case import CaseManifest
    from atoami.runners.schema import ChildTableSpec

EVENT_TYPE = "runner_cleanup_orphan_sources"
_META = "_meta.json"
_JSON_EXPORT = "normalized.json"

#: The runner whose published raw files are swept by name, and where it publishes them under ``raw/``.
PSTRINGS_RUNNER = "atoami.runners.strings.pstrings.PstringsRunner"
_PSTRINGS_RAW_DIR = "pstrings"
#: The same for the tile sheets: ``raw/juntei/sheets-<mark>/`` (docs/design/10-normalized-schema.md 10.17).
RDP_CACHE_RUNNER = "atoami.runners.juntei.rdp_cache.RdpCacheTilesRunner"
_PUBLISHED_SHEET = re.compile(r"[0-9]{3,}-[0-9]{5,}\.(rtl|ltr)\.png")
_SHEET_DIR = re.compile(r"sheets-[0-9]{8}T[0-9]{6}Z-[0-9]+-[0-9a-f]{8}")

#: ``<NN>-<file name>.<UTC time>-<pid>-<random>.tsv``, the form ``PstringsRunner`` publishes a TSV under.
_PUBLISHED_TSV = re.compile(r"[0-9]{2}-.+\.[0-9]{8}T[0-9]{6}Z-[0-9]+-[0-9a-f]{8}(\.owners)?\.tsv", re.DOTALL)
_RAW = "raw"


@dataclass(frozen=True, slots=True)
class CleanupRequest:
    """Who runs the cleanup, for which case, and what the run is told to keep."""

    case_id: str
    case_dir: Path
    capability_mapping: CapabilityMappingConfig
    actor_username: str
    actor_origin: str
    operation_id: str
    #: ``--keep-orphan-sources <reason>``: leave the rows and only record that they were kept.
    keep_reason: str | None = None
    #: ``(host_id, artifact_id)`` whose outputs go through a link: nothing under them is read or changed (ADR-0305).
    refused: frozenset[tuple[str, str]] = frozenset()


@dataclass(slots=True)
class _SourceReport:
    """What the cleanup did for one orphan source of one store."""

    records: int = 0
    parent_records: int | None = None
    raw_deleted: list[str] = field(default_factory=list)
    raw_kept: list[dict[str, str]] = field(default_factory=list)

    def as_details(self) -> dict[str, object]:
        details: dict[str, object] = {"records": self.records}
        if self.parent_records is not None:
            details["parent_records"] = self.parent_records
        if self.raw_deleted:
            details["raw_deleted"] = self.raw_deleted
        if self.raw_kept:
            details["raw_not_deleted"] = self.raw_kept
        return details


def cleanup_orphan_sources(request: CleanupRequest, *, case_manifest: CaseManifest, host_id: str | None, artifact_id: str | None) -> None:
    """Clean every store inside the scope; raise ``E_NORMALIZED_WRITE_FAILED`` after all were tried if any failed."""
    failures: list[str] = []
    for host in case_manifest.hosts:
        if host_id is not None and host.host_id != host_id:
            continue
        for artifact in host.artifacts:
            if artifact_id is not None and artifact.artifact_id != artifact_id:
                continue
            if (host.host_id, artifact.artifact_id) in request.refused:
                continue
            for capability, configured in sorted(request.capability_mapping.capabilities.items(), key=lambda item: str(item[0])):
                capability_dir = request.case_dir / host.host_id / artifact.artifact_id / str(capability)
                if not capability_dir.is_dir():
                    continue
                target = (host.host_id, artifact.artifact_id, str(capability))
                try:
                    _clean_store(request, target, capability_dir, configured)
                except (OSError, ValueError, RuntimeError, sqlite3.DatabaseError) as exc:
                    failures.append(f"{'/'.join(target)}: {exc}")
                    _record(request, target, result_status="failed", error_code="E_NORMALIZED_WRITE_FAILED", message=str(exc))
    if failures:
        msg = f"E_NORMALIZED_WRITE_FAILED: the rows of sources that are no longer configured could not be cleared ({'; '.join(failures)})"
        raise RuntimeError(msg)


@dataclass(frozen=True, slots=True)
class _Store:
    """One capability store being cleaned: where it is, its layout and what ``_meta.json`` says."""

    request: CleanupRequest
    target: tuple[str, str, str]
    capability_dir: Path
    spec: ChildTableSpec | None
    meta: dict[str, object] | None

    @property
    def path(self) -> Path:
        return self.capability_dir / NORMALIZED_DB_FILENAME


def _clean_store(request: CleanupRequest, target: tuple[str, str, str], capability_dir: Path, configured: CapabilityConfig) -> None:
    valid = {runner.class_name for runner in configured.runners if runner.enabled}
    store = _Store(request, target, capability_dir, CHILD_TABLE_SPECS.get(target[2]), _read_meta(capability_dir / _META))
    orphans = sorted({*_sources_in_store(store.path, store.spec), *(str(entry["runner"]) for entry in _meta_entries(store.meta))} - valid)
    if not orphans:
        return
    reports = {source: _SourceReport() for source in orphans}
    _count_rows(store.path, store.spec, reports)
    if request.keep_reason is not None:
        _record(request, target, result_status="success", details={"kept_reason": request.keep_reason, "sources": _details(reports)})
        return

    _clear(store, reports)
    _record(request, target, result_status="success", details={"sources": _details(reports)})


def _clear(store: _Store, reports: dict[str, _SourceReport]) -> None:
    """Clear the orphans in the order of docs/design/08-runner-contract.md「順序」.

    A failure before the rows go leaves the source an orphan the next run finds again; after they went, no stale
    ``normalized.json`` or ``status.json`` is left, and the raw files can still be reached through the ``_meta.json``
    element, which goes last.
    """
    host_id, artifact_id, capability = store.target
    orphans = list(reports)
    export = store.capability_dir / _JSON_EXPORT
    had_export = export.is_file()
    if had_export:
        export.unlink()
    for source in orphans:
        remove_runner_status(case_dir=store.request.case_dir, case_id=store.request.case_id, target=(host_id, artifact_id, capability, source))
    if store.path.is_file():
        _delete_rows(store.path, store.spec, reports)
        if had_export:
            BaseRunner.export_store_to_json(store.path, export, capability=capability, child_spec=store.spec)
    for entry in _meta_entries(store.meta):
        if entry["runner"] in reports:
            _delete_raw_outputs(store.capability_dir, entry.get("raw_output_paths"), reports[str(entry["runner"])])
    if PSTRINGS_RUNNER in reports:
        _sweep_published_tsvs(store.capability_dir, reports[PSTRINGS_RUNNER])
    if RDP_CACHE_RUNNER in reports:
        remove_published_sheets(store.capability_dir, keep=set(), report=reports[RDP_CACHE_RUNNER])
    if store.meta is not None:
        _rewrite_meta(store.capability_dir, store.meta, orphans, store.path)


def _read_meta(path: Path) -> dict[str, object] | None:
    """The parsed ``_meta.json``, or None when there is none to update (absent, or not a JSON object)."""
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _meta_entries(meta: dict[str, object] | None) -> list[dict[str, object]]:
    runners = None if meta is None else meta.get("runners")
    return [item for item in runners if isinstance(item, dict) and isinstance(item.get("runner"), str)] if isinstance(runners, list) else []


def _sources_in_store(store: Path, spec: ChildTableSpec | None) -> set[str]:
    """Every ``_source`` the store's rows carry: of ``records``, or of the parent table in pattern B."""
    if not store.is_file():
        return set()
    table = "records" if spec is None else spec.parent_table
    try:
        return _distinct_sources(store, table)
    except sqlite3.DatabaseError:
        # An unreadable store names no source. Whether it can be run over is the scheduler's check of the completed
        # marker (docs/design/07 「完了マーカーの検証」), which fails it visibly; nothing here is to be cleared from it.
        return set()


def _distinct_sources(store: Path, table: str) -> set[str]:
    with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as conn:
        # A layout that predates ``_source`` names no source; the runner that rewrites the store (``--force``) replaces it whole.
        if "_source" not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
            return set()
        return {str(row[0]) for row in conn.execute(f"SELECT DISTINCT _source FROM {table}") if row[0] is not None}  # noqa: S608 -- our own table name


def _count_rows(store: Path, spec: ChildTableSpec | None, reports: dict[str, _SourceReport]) -> None:
    if not store.is_file():
        return
    with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as conn:
        for source, report in reports.items():
            if spec is None:
                report.records = int(conn.execute("SELECT COUNT(*) FROM records WHERE _source = ?", (source,)).fetchone()[0])
            else:
                report.records = int(conn.execute(spec.count_source_sql(), (source,)).fetchone()[0])
                report.parent_records = int(conn.execute(spec.count_source_parent_sql(), (source,)).fetchone()[0])


def _delete_rows(store: Path, spec: ChildTableSpec | None, reports: dict[str, _SourceReport]) -> None:
    """Delete the orphans' rows in one transaction, moving the store's generation in the same commit."""
    with normalized_db_connection(store, operation="orphan source cleanup") as conn:
        cursor = conn.cursor()
        for source in reports:
            if spec is None:
                cursor.execute("DELETE FROM records WHERE _source = ?", (source,))
            else:
                events_sql, parents_sql = spec.delete_source_sql()
                cursor.execute(events_sql, (source,))
                cursor.execute(parents_sql, (source,))
        bump_store_generation(cursor)
        conn.commit()


def _delete_raw_outputs(capability_dir: Path, recorded: object, report: _SourceReport) -> None:
    """Delete the regular files under ``raw/`` the orphan's entry names; everything else is left and recorded.

    ``_meta.json`` is local metadata that nothing validated for this entry, so a path in it is a request to delete
    only when it names a regular file inside this capability's own ``raw/``, reached without a symbolic link.
    """
    if not isinstance(recorded, list):
        return
    for item in recorded:
        if not isinstance(item, str) or not item:
            report.raw_kept.append({"path": str(item), "reason": "not a path"})
            continue
        path, reason = _deletion_target(capability_dir, item)
        if path is None:
            report.raw_kept.append({"path": item, "reason": str(reason)})
            continue
        path.unlink()
        report.raw_deleted.append(item)


def _sweep_published_tsvs(capability_dir: Path, report: _SourceReport) -> None:
    """Delete every TSV ``PstringsRunner`` published, whatever any row or marker says: the file names are the authority.

    A marker whose write kept failing names an earlier run's TSV, and a cleanup interrupted after the rows went leaves no row
    to read the new TSV from. ``raw/pstrings/`` belongs to this runner alone, so what is there in the shape of a published
    name goes; anything else (another name, a directory, a link) is left, under the same safety rules as any recorded path
    (docs/design/08-runner-contract.md「rawの公開」).
    """
    directory = capability_dir / _RAW / _PSTRINGS_RAW_DIR
    if capability_dir.is_symlink() or directory.is_symlink() or not directory.is_dir():
        return
    for entry in sorted(directory.iterdir()):
        if _PUBLISHED_TSV.fullmatch(entry.name) is None:
            continue
        item = f"{_RAW}/{_PSTRINGS_RAW_DIR}/{entry.name}"
        path, reason = _deletion_target(capability_dir, item)
        if path is None:
            report.raw_kept.append({"path": item, "reason": str(reason)})
            continue
        path.unlink()
        report.raw_deleted.append(item)


def remove_published_sheets(capability_dir: Path, *, keep: set[str], report: _SourceReport | None = None) -> None:
    """Delete the sheets ``RdpCacheTilesRunner`` published, but those of the ``keep`` directories, and the directories left empty.

    Only files and directories with the published names, reached through no link, are touched.
    """
    report = _SourceReport() if report is None else report
    directory = capability_dir / _RAW / "juntei"
    if is_link(capability_dir) or _first_link(capability_dir / _RAW, ("juntei",)) is not None or not directory.is_dir():
        return
    for generation in sorted(directory.iterdir()):
        if generation.name in keep or _SHEET_DIR.fullmatch(generation.name) is None or is_link(generation) or not generation.is_dir():
            continue
        for entry in sorted(generation.iterdir()):
            if _PUBLISHED_SHEET.fullmatch(entry.name) is None:
                continue
            item = f"{_RAW}/juntei/{generation.name}/{entry.name}"
            path, reason = _deletion_target(capability_dir, item)
            if path is None:
                report.raw_kept.append({"path": item, "reason": str(reason)})
                continue
            path.unlink()
            report.raw_deleted.append(item)
        if not any(generation.iterdir()):
            generation.rmdir()


def _plain_parts(item: str) -> tuple[str, ...] | None:
    """The names of a recorded relative path, or None unless every one is a plain name.

    Only a form that is allowed gets through: a name is not empty, is not ``.`` or ``..``, and holds none of ``/``, ``\\`` and
    ``:`` (a drive designator or an alternate data stream names something else on Windows than the text says), nor anything
    that Windows reads as a drive or a root.
    """
    parts = tuple(item.split("/"))
    for part in parts:
        if not part or part in (".", "..") or any(character in part for character in "\\:"):
            return None
        if PureWindowsPath(part).drive or PureWindowsPath(part).anchor:
            return None
    return parts


def _lexical_target(capability_dir: Path, item: str) -> tuple[Path, tuple[str, ...]] | str:
    """The path ``item`` names under this capability's ``raw/`` and its names below it, or why it names nothing deletable."""
    if is_link(capability_dir):
        return "the capability directory is a symbolic link or junction"
    if not item.startswith(f"{_RAW}/"):
        return "outside raw/"
    parts = _plain_parts(item)
    if parts is None:
        return "not a plain path inside raw/"
    raw = capability_dir / _RAW
    path = raw.joinpath(*parts[1:])
    # Not resolved: the path rules of this environment must already put it under raw/ (a join that drops its prefix does not).
    if not path.is_relative_to(raw) or path == raw:
        return "not a plain path inside raw/"
    return path, parts[1:]


def _deletion_target(capability_dir: Path, item: str) -> tuple[Path | None, str | None]:
    """``(the path to delete, None)``, or ``(None, why not)``. The path checked is the path that is deleted."""
    lexical = _lexical_target(capability_dir, item)
    if isinstance(lexical, str):
        return None, lexical
    path, names = lexical
    if (linked := _first_link(capability_dir / _RAW, names)) is not None:
        return None, "a symbolic link or junction" if linked == path else "reached through a symbolic link or junction"
    if not path.exists():
        return None, "does not exist"
    if not path.is_file():
        return None, "not a regular file"
    return path, None


def _first_link(raw: Path, names: tuple[str, ...]) -> Path | None:
    """The first of ``raw/`` and the names below it that is a symbolic link or a junction."""
    here = raw
    if is_link(here):
        return here
    for name in names:
        here /= name
        if is_link(here):
            return here
    return None


def is_link(path: Path) -> bool:
    """Whether ``path`` leads elsewhere: a symbolic link, or a Windows junction."""
    return path.is_symlink() or path.is_junction()


def _rewrite_meta(capability_dir: Path, meta: dict[str, object], orphans: list[str], store: Path) -> None:
    """Drop the orphans' ``runners[]`` elements and bring ``record_count`` to what the store now holds."""
    runners = meta.get("runners")
    kept = [item for item in runners if not (isinstance(item, dict) and item.get("runner") in orphans)] if isinstance(runners, list) else runners
    count = meta.get("record_count")
    if store.is_file():
        with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as conn:
            count = int(conn.execute("SELECT COUNT(*) FROM records").fetchone()[0])
    atomic_write_json(capability_dir / _META, {**meta, "runners": kept, "record_count": count, "updated_at": utc_now_z()})


def _details(reports: dict[str, _SourceReport]) -> dict[str, object]:
    return {source: report.as_details() for source, report in reports.items()}


def _record(  # noqa: PLR0913 -- the log columns an event may carry
    request: CleanupRequest,
    target: tuple[str, str, str],
    *,
    result_status: str,
    details: dict[str, object] | None = None,
    error_code: str | None = None,
    message: str | None = None,
) -> None:
    """Log one store's cleanup; a log that cannot be written becomes a case warning (docs/design/03-data-model.md)."""
    host_id, artifact_id, capability = target
    warning = append_operation_entry(
        case_dir=request.case_dir,
        case_id=request.case_id,
        event_type=EVENT_TYPE,
        result_status=result_status,
        actor_username=request.actor_username,
        actor_origin=request.actor_origin,
        operation_id=request.operation_id,
        host_id=host_id,
        artifact_id=artifact_id,
        capability=capability,
        error_code=error_code,
        retryable=False if error_code else None,
        message=message,
        details=details,
    )
    if warning is not None:
        append_case_warnings(case_dir=request.case_dir, case_id=request.case_id, warnings=[warning])
