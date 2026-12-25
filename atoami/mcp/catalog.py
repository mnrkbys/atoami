# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Reading the case catalog: which cases exist and which hosts and artifacts they hold.

The discovery tools read ``case.yaml`` and nothing else. They do not go through
:func:`atoami.core.case.load_case_manifest`, which resolves every evidence path
and fails when an artifact's file is gone: a case whose evidence was moved is still a case,
and ``list_artifacts`` is the call an investigator makes to find out what is registered.

Each ``case.yaml`` is read once per observation, by path and with the handle closed again,
because the file is replaced by rename and a held handle would keep reading the replaced
file (docs/mcp/02-query-contract.md「各ケースの標本」).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

import yaml

from atoami.atomic_io import BRIEF_MISSING_WAIT, read_text_with_retry
from atoami.core.case import require_addressable_case_id, require_artifact_id, require_case_scoped_identifier
from atoami.mcp.errors import ToolFailure
from atoami.vocabulary import ArtifactType, HostOS, load_yaml

if TYPE_CHECKING:
    from pathlib import Path

CASE_MANIFEST_NAME = "case.yaml"


@dataclass(frozen=True, slots=True)
class CaseSample:
    """One visible case as read from its ``case.yaml``; the material of the case-set generation."""

    case_id: str
    name: str
    creation_operation_id: str


@dataclass(frozen=True, slots=True)
class ArtifactRecord:
    artifact_id: str
    type: ArtifactType
    #: Where a derived artifact came from, from ``metadata.derived_from``: an extraction's ``{artifact_id, partition_key}``, a dump's
    #: ``{artifact_id, operation_id, tool}`` (its arguments are not kept here); ``None`` for an artifact that is not derived.
    derived_from: dict[str, str] | None = None


@dataclass(frozen=True, slots=True)
class HostRecord:
    host_id: str
    hostname: str | None
    os: HostOS
    artifacts: tuple[ArtifactRecord, ...]


@dataclass(frozen=True, slots=True)
class CaseCatalog:
    """The registered hosts and artifacts of one case, as of one read of its ``case.yaml``."""

    case_id: str
    #: Binds the continuation cursors of ``list_hosts`` / ``list_artifacts``.
    updated_at: str
    hosts: tuple[HostRecord, ...]


def _unusable(case_id: str, reason: str) -> ToolFailure:
    """A visible case whose ``case.yaml`` opened but cannot be used.

    Renaming a case into or out of existence never produces this state (4.1節・4.7節), so it
    is a damaged case and not a race, and it must not be skipped: skipping would make the
    case look as if it did not exist.
    """
    return ToolFailure(error_code="E_INTERNAL", message=f"case.yaml of case {case_id!r} cannot be used: {reason}", details={"case_id": case_id})


def _read_mapping(cases_dir: Path, case_id: str) -> dict[str, Any] | None:
    """Read ``case.yaml`` once, refusing one that names another case. ``None`` means the case is not visible (no ``case.yaml``)."""
    try:
        text = read_text_with_retry(cases_dir / case_id / CASE_MANIFEST_NAME, missing_waits=BRIEF_MISSING_WAIT)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise _unusable(case_id, f"cannot be read ({type(exc).__name__})") from exc
    try:
        loaded = load_yaml(text)
    except yaml.YAMLError as exc:
        raise _unusable(case_id, "is not valid YAML") from exc
    if not isinstance(loaded, dict):
        raise _unusable(case_id, "is not a mapping")
    # A manifest naming another case is reachable only by copying or hand editing, and
    # would present that case's identity under this directory's name.
    if _required_str(loaded, "case_id", case_id, default=case_id) != case_id:
        raise _unusable(case_id, "case_id does not match the directory that holds it")
    return loaded


def _required_str(mapping: dict[str, Any], key: str, case_id: str, *, default: str | None = None) -> str:
    value = mapping.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise _unusable(case_id, f"{key} is missing or not a non-empty string")
    return value


#: What of ``metadata.derived_from`` a discovery answer carries, by the artifact's type: identifiers, the operation handle and the tool name.
_DERIVED_FROM_KEYS = {ArtifactType.DERIVED_FILES: ("artifact_id", "operation_id", "tool")}
_EXTRACT_DERIVED_FROM_KEYS = ("artifact_id", "partition_key")


def _derived_from(artifact: dict[str, Any], artifact_type: ArtifactType) -> dict[str, str] | None:
    """The provenance an artifact carries, cut to the keys discovery returns; ``None`` when it has none this server can read.

    The manifest is hand-editable, so the shape is checked rather than assumed; a value that is not text is left out.
    """
    metadata = artifact.get("metadata")
    origin = metadata.get("derived_from") if isinstance(metadata, dict) else None
    if not isinstance(origin, dict) or not isinstance(origin.get("artifact_id"), str):
        return None
    keys = _DERIVED_FROM_KEYS.get(artifact_type, _EXTRACT_DERIVED_FROM_KEYS)
    return {key: origin[key] for key in keys if isinstance(origin.get(key), str)}


def _identifier(mapping: dict[str, Any], key: str, case_id: str) -> str:
    """Read a ``host_id`` / ``artifact_id``: these become path segments under the case, so a value no command would accept is damage."""
    value = _required_str(mapping, key, case_id)
    try:
        return (require_artifact_id if key == "artifact_id" else require_case_scoped_identifier)(value, key)
    except (ValueError, TypeError) as exc:
        raise _unusable(case_id, f"{key} {value!r} is not a valid identifier") from exc


def _sample(mapping: dict[str, Any], case_id: str) -> CaseSample:
    return CaseSample(
        case_id=case_id,
        name=_required_str(mapping, "name", case_id),
        creation_operation_id=_required_str(mapping, "creation_operation_id", case_id),
    )


def _is_case_name(name: str) -> bool:
    try:
        require_addressable_case_id(name)
    except ValueError:
        return False
    return True


def sample_visible_cases(cases_dir: Path) -> list[CaseSample]:
    """Enumerate the visible cases, ascending by ``case_id``, each sampled from one read of its ``case.yaml``.

    A visible case is a directory under ``cases_dir`` holding ``case.yaml`` whose name is
    not one the program reserves for case creation, deletion and the audit archive. A case
    deleted between the listing and the read is simply absent: that is a normal outcome,
    which the generation comparison turns into ``E_QUERY_CASE_SET_CHANGED`` where it matters.
    """
    try:
        names = sorted(entry.name for entry in cases_dir.iterdir() if entry.is_dir() and _is_case_name(entry.name))
    except FileNotFoundError:
        return []
    samples: list[CaseSample] = []
    for case_id in names:
        mapping = _read_mapping(cases_dir, case_id)
        if mapping is not None:
            samples.append(_sample(mapping, case_id))
    return samples


def case_set_generation(samples: list[CaseSample]) -> str:
    """Derive the visible-case-set generation from ``(case_id, name, creation_operation_id)``.

    ``creation_operation_id`` is what makes a deleted and re-created case with the same
    ``case_id`` and ``name`` a different generation: it is a ``uuid4`` written once when
    the case is created (3.3節).
    """
    material = [[sample.case_id, sample.name, sample.creation_operation_id] for sample in samples]
    return hashlib.sha256(json.dumps(material, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _updated_at(mapping: dict[str, Any], case_id: str) -> str:
    value = mapping.get("updated_at")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str) and value.strip():
        return value
    raise _unusable(case_id, "updated_at is missing")


def _list_of_mappings(value: Any, what: str, case_id: str) -> list[dict[str, Any]]:  # noqa: ANN401 -- validates a raw YAML value
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise _unusable(case_id, f"{what} must be a list of mappings")
    return value


def _enum_value[E: (ArtifactType, HostOS)](enum: type[E], mapping: dict[str, Any], key: str, case_id: str) -> E:
    value: Any = mapping.get(key)
    try:
        return enum(value)
    except ValueError as exc:
        raise _unusable(case_id, f"{key} {mapping.get(key)!r} is not a supported value") from exc


def existing_case_dir(cases_dir: Path, case_id: str) -> Path | None:
    """The directory of ``case_id`` if it names a visible case, else ``None``; never a path outside ``cases_dir``.

    For callers that write next to a case (the access log) and must not create anything for a case
    that does not exist, or follow an identifier that would leave ``cases_dir``.
    """
    try:
        require_case_scoped_identifier(case_id, "case_id")
        require_addressable_case_id(case_id)
    except (ValueError, TypeError):
        return None
    case_dir = cases_dir / case_id
    return case_dir if (case_dir / CASE_MANIFEST_NAME).is_file() else None


def case_creation_operation_id(cases_dir: Path, case_id: str) -> str:
    """The ``creation_operation_id`` of ``case_id``'s ``case.yaml``: the identity of this generation of the case (ADR-0021).

    A case that does not exist (or whose identifier cannot name one) is ``E_QUERY_CASE_NOT_FOUND``, as in :func:`load_catalog`.
    """
    not_found = ToolFailure(
        error_code="E_QUERY_CASE_NOT_FOUND",
        message=f"case {case_id!r} does not exist; call list_cases for the registered cases",
        details={"case_id": case_id},
    )
    try:
        require_case_scoped_identifier(case_id, "case_id")
        require_addressable_case_id(case_id)
    except (ValueError, TypeError):
        raise not_found from None
    mapping = _read_mapping(cases_dir, case_id)
    if mapping is None:
        raise not_found
    return _sample(mapping, case_id).creation_operation_id


def load_catalog(cases_dir: Path, case_id: str) -> CaseCatalog:
    """Read the hosts and artifacts of ``case_id``, each list ascending by identifier.

    A ``case_id`` that cannot name a case (an identifier the program never accepts, a
    reserved name, a path that would leave ``cases_dir``) is reported as not found without
    touching the filesystem: it never resolves to a case, and echoing a path back would
    help nobody.
    """
    not_found = ToolFailure(
        error_code="E_QUERY_CASE_NOT_FOUND",
        message=f"case {case_id!r} does not exist; call list_cases for the registered cases",
        details={"case_id": case_id},
    )
    try:
        require_case_scoped_identifier(case_id, "case_id")
        require_addressable_case_id(case_id)
    except (ValueError, TypeError):
        raise not_found from None
    mapping = _read_mapping(cases_dir, case_id)
    if mapping is None:
        raise not_found
    _sample(mapping, case_id)
    hosts: list[HostRecord] = []
    for host in _list_of_mappings(mapping.get("hosts"), "hosts", case_id):
        hostname = host.get("hostname")
        if hostname is not None and not isinstance(hostname, str):
            raise _unusable(case_id, "hostname must be a string")
        artifacts = [
            ArtifactRecord(
                artifact_id=_identifier(artifact, "artifact_id", case_id),
                type=_enum_value(ArtifactType, artifact, "type", case_id),
                derived_from=_derived_from(artifact, _enum_value(ArtifactType, artifact, "type", case_id)),
            )
            for artifact in _list_of_mappings(host.get("artifacts"), "artifacts", case_id)
        ]
        hosts.append(
            HostRecord(
                host_id=_identifier(host, "host_id", case_id),
                hostname=hostname,
                os=_enum_value(HostOS, host, "os", case_id),
                artifacts=tuple(sorted(artifacts, key=lambda item: item.artifact_id)),
            )
        )
    return CaseCatalog(case_id=case_id, updated_at=_updated_at(mapping, case_id), hosts=tuple(sorted(hosts, key=lambda item: item.host_id)))
