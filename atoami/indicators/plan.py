# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Which sources a search reads, which it cannot, and what each looked like (docs/mcp/06「探す範囲」「世代の確認」)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from atoami.core.meta import NORMALIZED_DB_FILENAME, load_meta_json
from atoami.indicators import textfiles
from atoami.indicators.sources import CHANGED, UNREADABLE, Source, Unit, file_stamp
from atoami.mcp.catalog import load_catalog
from atoami.mcp.errors import ToolFailure
from atoami.mcp.evidence_target import kind_of, open_target, trusted_table, verify_files
from atoami.mcp.read_scope import INCOMPLETE_STATUSES, Store, check_write_scope, store_digest
from atoami.mcp.search_strings import UNALLOCATED_TSVS, UNALLOCATED_TYPE, artifact_files, extract_record, tsv_targets
from atoami.runners.capabilities import CAPABILITY_SPECS

if TYPE_CHECKING:
    from collections.abc import Callable

    from atoami.mcp.context import McpContext
    from atoami.mcp.evidence_target import EvidenceTarget

# Why a source was not read (docs/mcp/06-evidence-access.md「値ごとの状態」「結果」).
INCOMPLETE = "incomplete"
NOT_ANALYZED = "not_analyzed"
ANALYSIS_RUNNING = "analysis_running"
EXTRACTION_RUNNING = "extraction_running"
INTEGRITY_MISMATCH = "integrity_mismatch"
NOT_MATERIALIZED = "not_materialized"
NO_ARTIFACTS = "no_artifacts"
EVIDENCE_FILES = "evidence_files"
STRINGS_NOT_EXTRACTED = "strings_not_extracted"

#: The reasons that do not make a value ``partial``: what a search decided not to read, and hosts and artifacts with nothing to read.
NOT_PARTIAL = frozenset({textfiles.ARCHIVE, textfiles.BINARY, EVIDENCE_FILES, STRINGS_NOT_EXTRACTED, NO_ARTIFACTS})

_BINARY_STRINGS = "binary_strings"
_FILE_COLLECTION = "file_collection"
_MEMORY_DIR = "memory_dir"


@dataclass(frozen=True)
class _CaseOnly:
    """What the read helpers of the MCP tools ask of a context: where the cases are."""

    cases_dir: Path


def case_context(case_dir: Path) -> McpContext:
    return cast("McpContext", _CaseOnly(case_dir.parent))


@dataclass(frozen=True, slots=True)
class Skipped:
    """A source (or a whole artifact) that was not read, or a condition of one that was (``incomplete``)."""

    host_id: str
    artifact_id: str | None
    reason: str
    name: str | None = None


@dataclass(slots=True)
class Plan:
    units: list[Unit] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    hosts: list[str] = field(default_factory=list)


class _Checked:
    def __init__(self, check: Callable[[], None]) -> None:
        self.check = check


def _busy(context: McpContext, case_id: str, host_id: str) -> bool:
    try:
        check_write_scope(context, case_id, host_id)
    except ToolFailure:
        return True
    return False


def _derived_by_extraction(artifacts: dict[str, dict[str, Any]], artifact_id: str) -> bool:
    """Whether ``artifact_id`` is, or is a ``derived_files`` below, an artifact an extraction derived."""
    seen: set[str] = set()
    while artifact_id not in seen and (entry := artifacts.get(artifact_id)) is not None:
        seen.add(artifact_id)
        derived = entry.get("derived_from")
        if not derived:
            return False
        if entry["type"] != "derived_files":
            return True
        artifact_id = str(derived.get("artifact_id"))
    return False


def build_plan(case_dir: Path, *, expected: list[list[str]], skips_extraction: bool, check: Callable[[], None], verify: bool = True) -> Plan:
    """Every source of the case, as a unit to read or with why it is not read.

    Without ``verify`` no file is read: the units of a ``file_collection`` then carry no hash, which is enough to compare what is there.
    """
    context = case_context(case_dir)
    case_id = case_dir.name
    catalog = load_catalog(context.cases_dir, case_id)
    wanted: dict[tuple[str, str], dict[str, set[str]]] = {}
    for host_id, artifact_id, capability, runner in expected:
        wanted.setdefault((host_id, artifact_id), {}).setdefault(capability, set()).add(runner)

    plan = Plan(hosts=[host.host_id for host in catalog.hosts])
    for host in catalog.hosts:
        if not host.artifacts:
            plan.skipped.append(Skipped(host.host_id, None, NO_ARTIFACTS))
            continue
        busy = _busy(context, case_id, host.host_id)
        targets = {
            artifact.artifact_id: open_target(context, case_id=case_id, host_id=host.host_id, artifact_id=artifact.artifact_id)
            for artifact in host.artifacts
        }
        lineage = {artifact_id: {"type": str(target.artifact_type), "derived_from": target.derived_from} for artifact_id, target in targets.items()}
        for artifact_id, target in targets.items():
            check()
            if skips_extraction and _derived_by_extraction(lineage, artifact_id):
                plan.skipped.append(Skipped(host.host_id, artifact_id, EXTRACTION_RUNNING))
                continue
            _plan_artifact(plan, context, case_dir, target, wanted.get((host.host_id, artifact_id), {}), busy=busy, check=check, verify=verify)
    return plan


def _plan_artifact(  # noqa: PLR0913 -- the plan, where the case is, the artifact and what the search knows of it
    plan: Plan,
    context: McpContext,
    case_dir: Path,
    target: EvidenceTarget,
    expected: dict[str, set[str]],
    *,
    busy: bool,
    check: Callable[[], None],
    verify: bool,
) -> None:
    host_id, artifact_id, case_id = target.host_id, target.artifact_id, case_dir.name

    def skip(reason: str, name: str | None = None) -> None:
        plan.skipped.append(Skipped(host_id, artifact_id, reason, name))

    stores: list[Unit] = []
    for capability in sorted(CAPABILITY_SPECS):
        source = Source(host_id, artifact_id, "store", capability=capability)
        unit = _plan_store(case_dir, source, expected.get(capability, set()), busy=busy, skip=skip)
        if unit is not None:
            stores.append(unit)
    plan.units += stores

    kind = str(target.artifact_type)
    if kind == UNALLOCATED_TYPE:
        _plan_unallocated(plan, target, case_id, skip)
    elif kind == _FILE_COLLECTION:
        _plan_files(plan, target, case_id, skip, check, verify=verify)
    else:
        skip(EVIDENCE_FILES)
        binary_strings = next((unit for unit in stores if unit.source.capability == _BINARY_STRINGS), None)
        if binary_strings is not None:
            _plan_strings(plan, context, target, case_id, generation=binary_strings.generation, skip=skip)
        elif kind == _MEMORY_DIR and _BINARY_STRINGS not in expected:
            skip(STRINGS_NOT_EXTRACTED)


def _runner_statuses(meta_path: Path) -> dict[str, str]:
    meta = load_meta_json(meta_path) if meta_path.is_file() else {}
    entries = meta.get("runners")
    return {str(entry.get("runner")): str(entry.get("status")) for entry in (entries if isinstance(entries, list) else [])}


def _plan_store(case_dir: Path, source: Source, expected: set[str], *, busy: bool, skip: Callable[..., None]) -> Unit | None:
    """The unit of one Capability's store, after noting what its runners left undone."""
    case_id, capability = case_dir.name, str(source.capability)
    capability_dir = case_dir / source.host_id / source.artifact_id / capability
    store = capability_dir / NORMALIZED_DB_FILENAME
    ran: dict[str, str] = {}
    try:
        ran = _runner_statuses(capability_dir / "_meta.json")
    except (OSError, ValueError, AttributeError):
        skip(UNREADABLE, capability)
    if any(status in INCOMPLETE_STATUSES for status in ran.values()):
        skip(INCOMPLETE, capability)
    if expected - set(ran):
        skip(NOT_ANALYZED, capability)
    if not store.is_file():
        if "completed" in ran.values():
            skip(UNREADABLE, capability)  # a run that completed left a store, so this one is lost, not empty
        return None
    if busy:
        skip(ANALYSIS_RUNNING, capability)
        return None
    try:
        generation = store_digest(Store(source.host_id, source.artifact_id, store), case_id)
    except ToolFailure:
        skip(UNREADABLE, capability)
        return None
    return Unit(source, str(store), case_id, generation=generation)


def _plan_strings(  # noqa: PLR0913 -- the plan, the artifact and the store whose rows name the TSVs
    plan: Plan, context: McpContext, target: EvidenceTarget, case_id: str, *, generation: str, skip: Callable[..., None]
) -> None:
    arguments = {"case_id": case_id, "host_id": target.host_id, "artifact_id": target.artifact_id}
    try:
        found = tsv_targets(context, arguments, [target])
    except (ToolFailure, OSError):
        skip(UNREADABLE, _BINARY_STRINGS)
        return
    for tsv in found.values():
        space = "compressed_store" if tsv.owners is not None else "physical" if tsv.physical else None
        source = Source(target.host_id, target.artifact_id, "strings", path=tsv.file, offset_space=space)
        plan.units.append(Unit(source, str(tsv.path), case_id, generation=generation, store_id=tsv.store_id, size=tsv.size))


def _plan_unallocated(plan: Plan, target: EvidenceTarget, case_id: str, skip: Callable[..., None]) -> None:
    if kind_of(target, target.root) is None:
        skip(NOT_MATERIALIZED)
        return
    record = extract_record(target)
    if record is not None and record[0] != target.expected_sha256:
        skip(CHANGED)  # an extraction is between publishing the files and registering them
        return
    root = Path(target.root).resolve()
    for name in UNALLOCATED_TSVS:
        if record is None or name not in record[1]:
            skip(UNREADABLE, name)
            continue
        source = Source(target.host_id, target.artifact_id, "strings", path=name)
        plan.units.append(Unit(source, str(root / name), case_id, generation=f"{record[0]}/{record[2].get(name)}", size=record[1][name]))


def _plan_files(  # noqa: PLR0913 -- the plan, the artifact and how the search reads it
    plan: Plan, target: EvidenceTarget, case_id: str, skip: Callable[..., None], check: Callable[[], None], *, verify: bool
) -> None:
    try:
        if kind_of(target, target.root) is None:
            skip(NOT_MATERIALIZED)
            return
        files = artifact_files(target, {}, _Checked(check))
    except ToolFailure:
        skip(UNREADABLE)
        return
    if not verify:
        for name, path in sorted(files.items()):
            source = Source(target.host_id, target.artifact_id, "file", path=name)
            plan.units.append(Unit(source, str(path), case_id, generation=str(target.expected_sha256)))
        return
    hashes = _verified(target, files, skip, check)
    for name, path in sorted(files.items()):
        if path in hashes:
            source = Source(target.host_id, target.artifact_id, "file", path=name)
            plan.units.append(Unit(source, str(path), case_id, generation=str(target.expected_sha256), sha256=hashes[path]))


def _verified(target: EvidenceTarget, files: dict[str, Path], skip: Callable[..., None], check: Callable[[], None]) -> dict[Path, str]:
    """The sha256 of each file that is what was registered; the others are skipped."""
    try:
        return verify_files(target, list(files.values()), check)
    except ToolFailure:
        # With a table of per-file hashes the other files can still be read; without one the artifact is one thing.
        per_file = trusted_table(target, check) is not None
    hashes: dict[Path, str] = {}
    for name, path in sorted(files.items()):
        if not per_file:
            skip(INTEGRITY_MISMATCH, name)
            continue
        try:
            hashes |= verify_files(target, [path], check)
        except ToolFailure as exc:
            skip(INTEGRITY_MISMATCH if exc.error_object.error_code == "E_INPUT_HASH_MISMATCH" else UNREADABLE, name)
    return hashes


def holder_unknown(holder: dict[str, Any] | None) -> bool:
    """Whether the case is locked by an operation that cannot be told, which may be one that changes what a search reads."""
    return holder is not None and not (isinstance(operation := holder.get("operation"), str) and operation.strip())


def fingerprint(unit: Unit) -> tuple[str, str | None, int]:
    """What of a planned unit says which content it names: a unit planned again of changed content differs in it."""
    return (unit.generation, unit.store_id, unit.size)


def planned_observation(case_dir: Path, unit: Unit) -> dict[str, Any]:
    """What a search records of the source it is about to read: the generation its references are made of."""
    if unit.source.kind == "store":
        return {"generation": unit.generation}
    return observe(case_dir, unit)


def observe(case_dir: Path, unit: Unit) -> dict[str, Any]:
    """What a unit's source looks like now; a difference from what the search recorded is a changed source."""
    source = unit.source
    try:
        if source.kind == "store":
            return {"generation": store_digest(Store(source.host_id, source.artifact_id, Path(unit.file)), case_dir.name)}
        if source.kind == "file":
            return {"generation": unit.generation, "stat": file_stamp(unit.file)}
        return {"generation": unit.generation, "size": Path(unit.file).stat().st_size, "store_id": unit.store_id, "stat": file_stamp(unit.file)}
    except (ToolFailure, OSError):
        return {}
