# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Reading a CIM repository into neutral dictionaries.

This is the only module that imports ``dissect.cim``.  Everything the WMI runners
(``wmi_subscriptions`` and ``ccm_recently_used_apps``) need from the parser arrives
here as plain JSON-safe values, so the normalization logic can be written -- and
tested -- without a parser or a real repository (docs/design/08-runner-contract.md
「外部プロセスを持たないRunnerのraw出力規約」).  The isolation also bounds what a
parser swap would touch: ``dissect.cim`` is AGPL-3.0-or-later while the project's
licensing is still being decided, so the dependency is kept to one file.

Which classes to collect is the caller's choice; this module holds no capability
vocabulary.  What it does own is how a repository-wide walk fails, because that rule
is the same for both capabilities: a namespace that cannot be walked is a warning,
and a repository where none of them can be is a failure (:func:`scan_repository`).
"""

from __future__ import annotations

import hashlib
import re
import struct
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from dissect.cim.cim import CIM, Class, Instance, Namespace
from dissect.cim.exceptions import Error as CimError
from dissect.cim.exceptions import ReferenceNotFoundError
from dissect.util.sid import read_sid

from atoami.core.operation_control import raise_if_canceled

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

__all__ = [
    "DEFAULT_KEY_TEXT",
    "E_INVALID_DATABASE",
    "KEY_STATUS_ABSENT",
    "KEY_STATUS_RESOLVED",
    "KEY_STATUS_UNRESOLVED",
    "UNRESOLVED_KEY_PREFIX",
    "W_INSTANCE_KEY_UNRESOLVED",
    "W_NAMESPACE_PARSE_FAILED",
    "NamespaceScan",
    "RepositoryFiles",
    "RepositoryScan",
    "format_sid",
    "iter_namespace_scans",
    "resolve_repository_files",
    "scan_repository",
]

#: Raised when the CIM database cannot be read at all: the open failed, or it opened
#: but no namespace inside it survived a walk
#: (docs/design/14-quality-and-ops.md 14.2「既定retryableの例外」).
E_INVALID_DATABASE = "E_PARSE_CIM_INVALID_DATABASE"

#: One namespace could not be walked.  The remaining ones still produce records, so
#: this is a warning rather than a failure (docs/design/14-quality-and-ops.md 14.2,
#: 「warning code定義」のWMI系Runner).
W_NAMESPACE_PARSE_FAILED = "W_WMI_NAMESPACE_PARSE_FAILED"

#: At least one instance's key properties could not be decoded, so its ``instance_key``
#: is a provisional identity rather than its key.  Aggregated into one warning per run
#: (docs/design/14-quality-and-ops.md 14.2, 「warning code定義」のWMI系Runner).
W_INSTANCE_KEY_UNRESOLVED = "W_WMI_INSTANCE_KEY_UNRESOLVED"

#: How ``instance_key`` was arrived at.  ``resolved``: read from the instance's key
#: properties.  ``absent``: the class defines none, so every instance of it shares the
#: ``default`` spelling -- expected, not a defect.  ``unresolved``: they could not be
#: decoded and ``instance_key`` holds a digest instead
#: (docs/adr/0020-provisional-identity-for-unresolved-wmi-keys.md).
KEY_STATUS_RESOLVED = "resolved"
KEY_STATUS_ABSENT = "absent"
KEY_STATUS_UNRESOLVED = "unresolved"

#: What ``dissect.cim`` renders a key-less instance as.  Reused so a stored identity
#: matches what other WMI tooling prints for the same instance.
DEFAULT_KEY_TEXT = "default"

#: Marks an ``instance_key`` that digests the instance's stored bytes rather than its
#: key properties.  The colon cannot occur in the ``name=value;...`` spelling of a real
#: key, so the two value spaces stay separable.
UNRESOLVED_KEY_PREFIX = "unresolved:"

#: Repository member files, mapped to the accepted spellings (case-insensitive).
_MEMBER_FILES = MappingProxyType(
    {
        "INDEX.BTR": ("INDEX.BTR",),
        "OBJECTS.DATA": ("OBJECTS.DATA",),
    },
)

#: ``MAPPING1.MAP`` .. ``MAPPING3.MAP``.  The count is not fixed: XP-era repositories
#: ship two plus ``MAPPING.VER``, so the directory is scanned instead of being probed
#: for a hardcoded range the way ``CIM.from_directory()`` does.
_MAPPING_RE = re.compile(r"^MAPPING(\d+)\.MAP$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class RepositoryFiles:
    """The member files of a ``wmi_repository_dir``, already resolved on disk."""

    index: Path
    objects: Path
    #: ``MAPPING<n>.MAP`` in ascending ``n``; the parser picks the current one by version.
    mappings: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class NamespaceScan:
    """Result of walking one CIM namespace.

    A namespace that fails to parse carries ``error`` and no instances.  Reporting it
    rather than raising is what lets the runner skip that namespace and keep the rest
    (docs/design/08-runner-contract.md, docs/design/14-quality-and-ops.md 14.2).
    """

    namespace: str
    instances: tuple[dict[str, Any], ...] = ()
    #: ``<ExceptionType>: <message>`` when the namespace could not be walked.
    error: str | None = None


@dataclass(frozen=True, slots=True)
class RepositoryScan:
    """Everything one repository-wide walk produced: its instances and its warnings.

    The warnings travel with the instances rather than being appended to a context the
    reader would have to know about, which is what keeps this module free of the runner
    contract.
    """

    instances: tuple[dict[str, Any], ...]
    warnings: tuple[str, ...]


def resolve_repository_files(repository_dir: Path) -> RepositoryFiles:
    """Resolve the repository member files, ignoring filename case.

    ``CIM.from_directory()`` hardcodes the upper-case spellings, so it cannot open a
    repository a collection tool wrote in lower case on a case-sensitive filesystem.
    The resolution mirrors ``runners/disk/ntfs_files.py``: build the directory listing
    once, then look each accepted spelling up by its lower-cased name.
    """
    if not repository_dir.exists() or not repository_dir.is_dir():
        msg = f"E_INPUT_NOT_FOUND: wmi_repository_dir not found or not directory: {repository_dir}"
        raise FileNotFoundError(msg)

    entries = {entry.name.lower(): entry for entry in repository_dir.iterdir() if entry.is_file()}

    resolved: dict[str, Path] = {}
    for role, aliases in _MEMBER_FILES.items():
        entry = next((found for alias in aliases if (found := entries.get(alias.lower())) is not None), None)
        if entry is None:
            msg = f"E_INPUT_NOT_FOUND: {role} not found in {repository_dir}"
            raise FileNotFoundError(msg)
        resolved[role] = entry

    numbered = sorted(
        ((int(match.group(1)), entry) for entry in entries.values() if (match := _MAPPING_RE.match(entry.name))),
        key=lambda pair: pair[0],
    )
    if not numbered:
        msg = f"E_INPUT_NOT_FOUND: no MAPPING<n>.MAP found in {repository_dir}"
        raise FileNotFoundError(msg)

    return RepositoryFiles(
        index=resolved["INDEX.BTR"],
        objects=resolved["OBJECTS.DATA"],
        mappings=tuple(entry for _, entry in numbered),
    )


def scan_repository(repository_dir: Path, *, classes: Sequence[str]) -> RepositoryScan:
    """Collect every instance of ``classes`` in one repository, with its warnings.

    Both WMI capabilities read the whole repository the same way and differ only in
    which classes they ask for, so the failure rule lives here rather than in each
    runner: one unwalkable namespace is a warning, and a repository where every
    namespace failed is ``E_PARSE_CIM_INVALID_DATABASE`` -- unusable in the same way a
    failed open is, and equally unaffected by a re-run
    (docs/design/14-quality-and-ops.md 14.2).
    """
    files = resolve_repository_files(repository_dir)

    instances: list[dict[str, Any]] = []
    warnings: list[str] = []
    scanned = 0
    failed = 0
    for scan in iter_namespace_scans(files, classes=classes):
        scanned += 1
        if scan.error is not None:
            failed += 1
            warnings.append(f"{W_NAMESPACE_PARSE_FAILED}: {scan.namespace}: {scan.error}")
            continue
        instances.extend(scan.instances)

    if scanned and failed == scanned:
        msg = f"{E_INVALID_DATABASE}: every namespace of {repository_dir} failed to parse ({failed} of {scanned})"
        raise RuntimeError(msg)

    unresolved = sum(1 for instance in instances if instance["key_status"] == KEY_STATUS_UNRESOLVED)
    if unresolved:
        # Aggregated: one repository can hold hundreds of instances, and the per-instance
        # detail is already in the raw JSONL (docs/design/14-quality-and-ops.md 14.2).
        warnings.append(
            f"{W_INSTANCE_KEY_UNRESOLVED}: {unresolved} of {len(instances)} instances carry key "
            f"properties that could not be decoded; each is stored under a provisional "
            f"{UNRESOLVED_KEY_PREFIX}<digest> instance_key",
        )

    return RepositoryScan(instances=tuple(instances), warnings=tuple(warnings))


def iter_namespace_scans(files: RepositoryFiles, *, classes: Sequence[str]) -> Iterator[NamespaceScan]:
    """Yield one :class:`NamespaceScan` per namespace in the repository.

    Opening the database is a repository-level failure and is raised; anything that
    goes wrong inside a single namespace is reported on that namespace's scan.
    """
    with ExitStack() as stack:
        try:
            cim = CIM(
                stack.enter_context(files.index.open("rb")),
                stack.enter_context(files.objects.open("rb")),
                [stack.enter_context(mapping.open("rb")) for mapping in files.mappings],
            )
        except (CimError, EOFError, OSError, ValueError, KeyError, IndexError, struct.error) as exc:
            msg = f"{E_INVALID_DATABASE}: cannot open CIM repository at {files.objects.parent}: {type(exc).__name__}: {exc}"
            raise RuntimeError(msg) from exc

        yield from _walk(cim, classes=classes)


def format_sid(value: object) -> str | None:
    """Format a WMI ``CreatorSID`` property as ``S-1-5-...``.

    The property is a ``uint8`` array, so it reaches the normalizer as a list of
    integers.  Returns None when the value is absent or is not a decodable SID --
    an undecodable one is "not observed", not an empty owner.
    """
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
    elif isinstance(value, (list, tuple)):
        try:
            raw = bytes(int(item) & 0xFF for item in value)
        except (TypeError, ValueError):
            return None
    else:
        return None
    return read_sid(raw) or None


def _walk(cim: CIM, *, classes: Sequence[str]) -> Iterator[NamespaceScan]:
    """Walk every namespace reachable from ``root``, deepest-last, without repeats."""
    pending: list[Namespace] = [cim.root]
    seen: set[str] = set()

    while pending:
        # Outside the handler below, which turns the failure of one namespace into a warning and goes on.
        raise_if_canceled("walking the CIM repository")
        namespace = pending.pop()
        name = namespace.name
        if name.lower() in seen:
            continue
        seen.add(name.lower())

        try:
            instances = tuple(_iter_instances(namespace, classes=classes))
            children = list(namespace.namespaces)
        except Exception as exc:  # noqa: BLE001 -- one namespace must not end the walk (docs/design/08)
            yield NamespaceScan(namespace=name, error=f"{type(exc).__name__}: {exc}")
            continue

        yield NamespaceScan(namespace=name, instances=instances)
        pending.extend(children)


def _iter_instances(namespace: Namespace, *, classes: Sequence[str]) -> Iterator[dict[str, Any]]:
    """Yield the neutral form of every instance of ``classes`` in one namespace."""
    for class_name in classes:
        try:
            class_ = namespace.class_(class_name)
        except (ReferenceNotFoundError, IndexError):
            # The class is simply not defined here; most namespaces define none of
            # them.  Other failures are corruption and belong to the caller's handler.
            continue
        for instance in class_.instances:
            yield _to_neutral(namespace=namespace, class_=class_, instance=instance)


def _to_neutral(*, namespace: Namespace, class_: Class, instance: Instance) -> dict[str, Any]:
    """Convert one parsed instance into JSON-safe plain data."""
    class_instance = instance.class_instance
    key, key_status = _key_properties(instance)
    return {
        "namespace": namespace.name,
        "class_name": class_.name,
        "instance_key": _instance_identity(instance=instance, key=key, status=key_status),
        "key_status": key_status,
        "instance_key_properties": _safe(key),
        # ts1/ts2 have no documented meaning; both forms are kept so the raw output
        # stays a superset of what normalization uses (docs/design/10 10.7).
        "ts1": _safe(class_instance.ts1),
        "ts2": _safe(class_instance.ts2),
        "ts1_raw": int(class_instance.header.ts1),
        "ts2_raw": int(class_instance.header.ts2),
        "properties": _properties(instance),
    }


def _properties(instance: Instance) -> dict[str, Any]:
    """Return the properties this instance actually carries a value for.

    ``ClassInstanceProperty.value`` *raises* when the instance never set the property,
    which is simply how an optional property is absent -- a ``CommandLineEventConsumer``
    leaves ``ScriptFileName`` uninitialized, and real ``root\\subscription`` instances
    leave several such properties unset.  Letting that propagate would fail the whole
    namespace, so an unset property is omitted: its absence is the fact to record.
    """
    values: dict[str, Any] = {}
    for name, prop in instance.properties.items():
        try:
            if not prop.is_initialized:
                continue
            values[name] = _safe(prop.value)
        except (CimError, ValueError, KeyError, IndexError, struct.error):
            # A property whose value cannot be decoded is dropped rather than being
            # allowed to cost the caller every other instance in this namespace.
            continue
    return values


def _key_properties(instance: Instance) -> tuple[dict[str, Any], str]:
    """Return the instance's key properties together with how reading them went."""
    try:
        key = dict(instance.key)
    except (CimError, ValueError, KeyError, IndexError, struct.error):
        return {}, KEY_STATUS_UNRESOLVED
    return key, KEY_STATUS_RESOLVED if key else KEY_STATUS_ABSENT


def _instance_identity(*, instance: Instance, key: dict[str, Any], status: str) -> str:
    """Render the identity of one instance, never letting two of them share a spelling.

    A resolved key is spelled the way ``InstanceKey.__str__`` does, rebuilt from the
    already-extracted dict rather than read a second time.  A key that could not be
    decoded is *not* degraded to :data:`DEFAULT_KEY_TEXT`: that spelling is a constant,
    so two undecodable instances of one class would produce the same normalized unique
    key and the second row would overwrite the first -- distinct evidence merged into
    one entity, in a store that looks complete.  They get a provisional identity
    instead (docs/adr/0020-provisional-identity-for-unresolved-wmi-keys.md).
    """
    if status == KEY_STATUS_UNRESOLVED:
        return f"{UNRESOLVED_KEY_PREFIX}{_payload_digest(instance)}"
    if not key:
        return DEFAULT_KEY_TEXT
    return ";".join(f"{name}={value}" for name, value in key.items())


def _payload_digest(instance: Instance) -> str:
    """Digest the bytes the instance is stored as, as a stand-in for its key.

    ``remaining_data`` is this instance's own record body, read off ``OBJECTS.DATA``
    before any property is decoded, so it survives exactly the failures that cost us
    the key and is the same on every re-run.  Two instances digest alike only when
    their stored bytes are identical, at which point no part of the repository tells
    them apart either.
    """
    return hashlib.sha256(bytes(instance.class_instance.header.remaining_data)).hexdigest()


def _safe(value: object) -> Any:  # noqa: ANN401 -- returns whatever JSON-safe shape the input maps to
    """Return ``value`` as something ``json.dumps`` can encode."""
    if isinstance(value, (list, tuple)):
        return [_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _safe(item) for key, item in value.items()}
    return _safe_scalar(value)


def _safe_scalar(value: object) -> Any:  # noqa: ANN401 -- see _safe
    """Return one non-container value in a JSON-encodable form.

    CIM string properties come from evidence and may hold lone surrogates or control
    characters; leaving them in would make ``details`` fail the strict-JSON rule the
    normalized store depends on (docs/design/10-normalized-schema.md「detailsカラムの共通仕様」).
    """
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    text = value if isinstance(value, str) else str(value)
    return text.encode("utf-8", "replace").decode("utf-8")
