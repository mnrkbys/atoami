# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Case manifest models and canonicalization helpers."""

from __future__ import annotations

import contextlib
import math
import re
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import Enum
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NoReturn

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from atoami.atomic_io import BRIEF_MISSING_WAIT, flush_to_disk, read_text_with_retry, replace_with_retry, sync_directory, utc_now
from atoami.core.file_stamp import utc_text
from atoami.core.image_files import entry_key, file_from_key, image_file_set
from atoami.core.integrity import (
    IntegrityTable,
    TreeEntry,
    UnreadableInputError,
    drop_verifications,
    hash_entry,
    image_sha256,
    link_reuse_warning,
    load_trusted_table,
    path_exists,
    read_checked,
    record_integrity_table,
    scan_tree,
    sha256_of_file,
    tree_sha256,
)
from atoami.core.manifest_lock import manifest_lock
from atoami.extract.collection import check_collection, list_files, open_member
from atoami.vocabulary import ArtifactType, HostOS, load_yaml

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class ArtifactEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_id: str
    type: ArtifactType
    path: Path
    sha256: str
    registered_at: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("registered_at")
    @classmethod
    def _registered_at_must_be_utc(cls, value: datetime) -> datetime:
        return _ensure_utc(value)


class HostEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host_id: str
    hostname: str | None = None
    os: HostOS
    artifacts: list[ArtifactEntry] = Field(default_factory=list)


class CaseManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    case_id: str
    name: str
    #: The ``operation_id`` of the operation that created the case, written once in the
    #: staging directory and never changed afterwards (3.3節). A ``case_id`` can be
    #: deleted and reused, so this is what tells a case apart from a later case
    #: published under the same name (ADR-0021).
    creation_operation_id: str = Field(min_length=1)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    description: str | None = None
    hosts: list[HostEntry] = Field(default_factory=list)

    def model_post_init(self, __context: Any, /) -> None:  # noqa: ANN401 -- Any is required by Pydantic's model_post_init contract
        """No-op. Timestamps are controlled by callers."""

    @field_validator("created_at")
    @classmethod
    def _created_at_must_be_utc(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @field_validator("updated_at")
    @classmethod
    def _updated_at_must_be_utc(cls, value: datetime) -> datetime:
        return _ensure_utc(value)


def _require_str(value: Any, field_name: str) -> str:  # noqa: ANN401 -- this function validates an arbitrary raw JSON value
    if not isinstance(value, str) or not value.strip():
        msg = f"E_CASE_SCHEMA_INVALID: {field_name} must be a non-empty string"
        raise TypeError(msg)
    return value.strip()


#: Names Windows resolves to a device rather than to a file, whatever the extension.
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{index}" for index in range(1, 10)), *(f"LPT{index}" for index in range(1, 10))},
)


def _identifier_rejection(identifier: str) -> str | None:
    r"""Return why ``identifier`` cannot be one directory name, or None when it can.

    A case, host or artifact id is composed straight onto a root to build the directory
    that holds that scope's results, so anything the OS reads as more than one path
    component escapes the scope it names: ``..`` reaches the parent, ``a/b`` reaches a
    nested directory, and an absolute path or a drive letter replaces the root outright.

    Unlike the names the extract stage takes from evidence (15.4節), these are chosen by
    the operator, so the rules are applied on every platform rather than only on the one
    that enforces them. Rejecting a backslash or ``CON`` on POSIX discards nothing: it
    refuses to create a case that cannot be opened on Windows, and cases are moved
    between hosts.
    """
    rejections = (
        ("/" in identifier or "\\" in identifier, "path separator"),
        (identifier in {".", ".."}, "relative path component"),
        # Drive letter, UNC or NTFS stream: each of them re-roots the composed path.
        (":" in identifier, "drive or stream separator"),
        (identifier.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES, "Windows reserved device name"),
        # Windows drops a trailing dot and surrounding whitespace silently, so two
        # distinct ids become one directory: "IR-1 " opens the existing "IR-1". The
        # value is refused rather than trimmed, so that a caller reading the raw input
        # and a caller reading the validated one always name the same directory.
        (identifier != identifier.strip(), "surrounding whitespace"),
        (identifier.endswith("."), "trailing dot"),
        (any(character < " " or character == "\x7f" for character in identifier), "control character"),
    )
    return next((reason for rejected, reason in rejections if rejected), None)


def require_case_scoped_identifier(value: Any, field_name: str) -> str:  # noqa: ANN401 -- validates an arbitrary raw input value
    """Return ``value`` unchanged once it is confirmed to name exactly one directory.

    Applied wherever a ``case_id``, ``host_id`` or ``artifact_id`` enters the system --
    CLI arguments, case requests and manifests alike -- because each of them is joined
    onto a root to build a directory that is written to and, on delete, removed
    recursively (4.9節).

    This validator rejects rather than normalizes, and so returns the value it was
    given. That is the whole contract: an accepted identifier is already the directory
    name it will produce, so a caller that keeps the raw input -- the CLI hands argparse
    values straight to its handlers, and manifest loading validates in place -- is as
    safe as one that keeps the return value. A validator that quietly trimmed would
    split those two callers apart, and the untrimmed side would be the one composing
    the path.
    """
    if not isinstance(value, str) or not value.strip():
        msg = f"E_CASE_SCHEMA_INVALID: {field_name} must be a non-empty string"
        raise TypeError(msg)
    rejection = _identifier_rejection(value)
    if rejection is not None:
        msg = f"E_CASE_SCHEMA_INVALID: {field_name} must name a single directory ({rejection}): {value!r}"
        raise ValueError(msg)
    return value


#: What lies directly under a host directory besides the artifacts' result directories: the extract stage's store (15.5節),
#: the dumps a memory dump promotion moves out of a memory image (9章) and the host values file (9章). An artifact whose id
#: is one of these would put its results where the store is.
EXTRACTED_DIR_NAME = "extracted"
DUMPED_DIRNAME = "dumped"
HOST_VALUES_FILE_NAME = "_host_values.json"
RESERVED_ARTIFACT_IDS = frozenset({EXTRACTED_DIR_NAME, DUMPED_DIRNAME, HOST_VALUES_FILE_NAME})


def require_artifact_id(value: Any, field_name: str = "artifact_id") -> str:  # noqa: ANN401 -- validates an arbitrary raw input value
    """Return ``value`` once it is confirmed to name one directory that no part of the host directory already uses.

    :func:`require_case_scoped_identifier`, and then the reservation of :data:`RESERVED_ARTIFACT_IDS` (docs/design/04
    「登録時の検証とno-op判定」). Compared without regard to case, since the directories of a case are moved between hosts
    whose file systems do not tell ``Extracted`` from ``extracted``.
    """
    identifier = require_case_scoped_identifier(value, field_name)
    if identifier.casefold() in RESERVED_ARTIFACT_IDS:
        msg = f"E_CASE_SCHEMA_INVALID: {field_name} {identifier!r} is reserved for what the host directory holds besides the artifacts"
        raise ValueError(msg)
    return identifier


#: Audit archive area for the logs of deleted cases (4.7節・9章). It lives beside the
#: case directories rather than inside one, so it survives the deletion it records.
AUDIT_ARCHIVE_DIR_NAME = "_audit_archive"

#: Prefix of the directory a case is built in before it exists (4.1節). A staging
#: directory holds a complete case just before it is published, ``case.yaml`` included,
#: so a command that reached one by name would find something that looks like a case
#: and take it -- deleting the work of a creation still in progress.
STAGING_DIR_PREFIX = ".creating-"

#: Prefix of the directory a case is moved to when it is deleted (4.7節). Deletion is
#: the reverse of publication: the case stops existing the moment its directory leaves
#: the case's name, and only then is the tree taken apart. Removing it in place would
#: empty it -- ``run.lock`` included -- while it still answered to the case's name, and
#: whatever slipped in there before the last ``rmdir`` failed the deletion partway.
WITHDRAWN_DIR_PREFIX = ".deleting-"

#: Names under the cases root that belong to case creation and deletion, not to a case.
RESERVED_CASE_ID_PREFIXES = (STAGING_DIR_PREFIX, WITHDRAWN_DIR_PREFIX)


def require_addressable_case_id(case_id: str) -> None:
    """Refuse the names under the cases root that are not cases (4.1節).

    Some names beside the cases are not addressable as one: the audit archive, the
    directory a case is built in before it exists, and the one a deleted case is moved
    to before its bytes are gone. All are refused wherever a ``case_id`` becomes a
    path, not only in ``create-case``: the point of putting a case out of reach is lost
    if any other command can name the place it was put.

    What is reserved is the *name*, and a name is only as distinct as the filesystem
    that resolves it. Windows resolves ``.CREATING-abc`` and ``.creating-abc`` to one
    directory, so comparing the strings exactly let the alias through and
    ``delete-case`` reached -- and archived -- a case still being built, which by 4.1節
    does not yet exist. Every casing of these names is therefore refused, on every
    platform. Nothing legitimate is lost: these are the program's own internal names,
    not evidence names, so refusing their variants costs a case ID nobody may use. And
    a rule that does not ask about the host cannot be wrong about it -- a
    case-insensitive share mounted on Linux included.

    ``casefold()`` is deliberately wider than the ordinal case mapping a Windows volume
    resolves names with (:mod:`atoami.extract.extractor` turns to the host
    itself where that difference matters in the opposite direction). Here wider only
    means refusing more spellings of a name that is reserved anyway.
    """
    folded = case_id.casefold()
    if folded == AUDIT_ARCHIVE_DIR_NAME.casefold():
        # 4.1節: 監査アーカイブ領域と同名のケースを作ると、削除時に退避先が自分自身になる
        msg = f"E_CASE_SCHEMA_INVALID: case_id is reserved for the audit archive: {AUDIT_ARCHIVE_DIR_NAME}"
        raise ValueError(msg)
    for prefix in RESERVED_CASE_ID_PREFIXES:
        if folded.startswith(prefix.casefold()):
            msg = f"E_CASE_SCHEMA_INVALID: case_id is reserved for case creation and deletion: {prefix}*"
            raise ValueError(msg)


def require_links_followable(root: Path, candidate: Path) -> None:
    """Follow every link from ``candidate`` up to ``root``; one that leads nowhere or back to itself raises.

    A non-strict ``resolve`` does not say so everywhere: on Windows it returns a circular link's path as it is.
    """
    for part in (candidate, *candidate.parents):
        if part == root:
            return
        if part.is_symlink() or part.is_junction():
            part.resolve(strict=True)


def require_path_within(root: Path, candidate: Path, *, label: str) -> Path:
    """Return ``candidate`` once it is confirmed to resolve inside ``root``.

    The second line of defence behind :func:`require_case_scoped_identifier`: a manifest
    can be hand-edited, ``path_base: case_root`` carries a relative path of its own, and
    an output tree can be symlinked. Reaching outside the case is not something to warn
    about and continue past -- the write would land in another case or outside the store
    entirely, and the provenance shown for it would still say ``case_root``.
    """
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root.resolve())
        # A link whose target does not exist yet is not refused here, a circular one is.
        with contextlib.suppress(FileNotFoundError):
            require_links_followable(root, candidate)
    except (ValueError, OSError) as exc:
        msg = f"E_CASE_SCHEMA_INVALID: {label} resolves outside {root}: {candidate}"
        raise ValueError(msg) from exc
    return candidate


def _optional_str(value: Any, field_name: str) -> str | None:  # noqa: ANN401 -- this function validates an arbitrary raw JSON value
    if value is None:
        return None
    if not isinstance(value, str):
        msg = f"E_CASE_SCHEMA_INVALID: {field_name} must be a string or null"
        raise TypeError(msg)
    return value


def _optional_mapping(value: Any, field_name: str) -> dict[str, Any]:  # noqa: ANN401 -- this function validates an arbitrary raw JSON value
    if value is None:
        return {}
    if not isinstance(value, dict):
        msg = f"E_CASE_SCHEMA_INVALID: {field_name} must be an object"
        raise TypeError(msg)
    return dict(value)


def _validate_schema_version(schema_version: str) -> None:
    if not re.fullmatch(r"\d+\.\d+", schema_version):
        msg = f"E_INPUT_SCHEMA_VERSION_INVALID: invalid schema_version: {schema_version}"
        raise ValueError(msg)
    major = int(schema_version.split(".", 1)[0])
    if major != 1:
        msg = f"E_INPUT_SCHEMA_VERSION_INVALID: unsupported schema_version: {schema_version}"
        raise ValueError(msg)


def _resolve_input_path(path_value: str | Path, base_dir: Path | None) -> Path:
    path = Path(path_value)
    if path.is_absolute() or base_dir is None:
        return path
    return base_dir / path


def scan_artifact_tree(  # noqa: PLR0913 -- the switches of scan_tree it passes on
    path: Path,
    artifact_type: str | None,
    *,
    strict: bool = True,
    check: Callable[[], None] | None = None,
    reuse: Callable[[str, Path], TreeEntry | None] | None = None,
    stamped: bool = False,
) -> list[TreeEntry]:
    """:func:`scan_tree` of a directory artifact: the one way a whole artifact is read.

    A ``collection_dir`` is listed first, which refuses an unsafe entry before anything is read, and each file is checked again for a
    link as it is opened (docs/design/15-disk-image-extraction.md 15.13「安全性」).
    """
    opener = None
    if artifact_type == ArtifactType.COLLECTION_DIR:
        list_files(path)
        opener = partial(open_member, path)
    return scan_tree(path, strict=strict, check=check, reuse=reuse, stamped=stamped, opener=opener)


def _sha256_for_directory(path: Path, artifact_type: str | None = None, *, strict: bool = True, check: Callable[[], None] | None = None) -> str:
    return tree_sha256(scan_artifact_tree(path, artifact_type, strict=strict, check=check))


def sha256_and_files_for_path(path: Path, *, check: Callable[[], None] | None = None, artifact_type: str | None = None) -> tuple[str, dict[str, str]]:
    """What :func:`_sha256_for_path` (strict) returns, with the hash of every file it read on the way: ``(hash, {relative path: sha256})``.

    One read of each byte gives both. A file artifact has no entries (its hash is its one file's); a directory has one per file, spelled
    as the artifact's table spells them. Failures are those of :func:`_sha256_for_path`.
    """

    def kind() -> str | None:
        return "file" if path.is_file() else "dir" if path.is_dir() else None

    found = read_checked(path, kind)
    if found == "file":
        return read_checked(path, lambda: sha256_of_file(path, check)), {}
    if found == "dir":
        entries = scan_artifact_tree(path, artifact_type, check=check)
        return tree_sha256(entries), {entry.path: entry.sha256 for entry in entries if entry.kind == "file" and entry.sha256 is not None}
    msg = f"E_INPUT_NOT_FOUND: path not found or unsupported type: {path}"
    raise FileNotFoundError(msg)


def _sha256_for_path(path: Path, *, strict: bool = True, check: Callable[[], None] | None = None, artifact_type: str | None = None) -> str:
    """The hash ``case.yaml`` records for ``path``.

    A file that cannot be read, or a directory that cannot be listed, is rejected with ``E_INPUT_UNREADABLE``
    instead of being left out (ADR-0109). ``strict=False`` keeps the lenient walk, for the MCP evidence reads,
    whose handling of an unreadable path is chapter 12's open question. ``check`` is a caller's deadline (see ``scan_tree``).
    """

    # Asking what the path is can fail too (a permission, an I/O error), and is a failure to read it.
    def kind() -> str | None:
        return "file" if path.is_file() else "dir" if path.is_dir() else None

    found = read_checked(path, kind) if strict else kind()
    if found == "file":
        return read_checked(path, lambda: sha256_of_file(path, check)) if strict else sha256_of_file(path, check)
    if found == "dir":
        return _sha256_for_directory(path, artifact_type, strict=strict, check=check)
    msg = f"E_INPUT_NOT_FOUND: path not found or unsupported type: {path}"
    raise FileNotFoundError(msg)


@dataclass(frozen=True, slots=True)
class ImageMeasure:
    """What hashing a ``disk_image`` found: the hash ``case.yaml`` records, its per-file entries and the files, as absolute paths."""

    sha256: str
    entries: list[TreeEntry]
    files: list[Path]

    @property
    def is_single_file(self) -> bool:
        return len(self.files) == 1


def _image_entries(
    image_path: Path,
    files: list[Path],
    *,
    check: Callable[[], None] | None = None,
    reuse: Callable[[str, Path], TreeEntry | None] | None = None,
    stamped: bool = False,
) -> list[TreeEntry]:
    """The entries of an image's files, in the order the fold takes them: each file's key and sha256 (``E_INPUT_NOT_FOUND``/``E_INPUT_UNREADABLE`` if it cannot be read).

    ``reuse`` and ``stamped`` are those of :func:`atoami.core.integrity.hash_entry` (ADR-0249).
    """
    entries: list[TreeEntry] = []
    for file in files:
        if not path_exists(file):
            msg = f"E_INPUT_NOT_FOUND: path not found: {file}"
            raise FileNotFoundError(msg)
        entries.append(hash_entry(entry_key(file, image_path), file, check=check, reuse=reuse, stamped=stamped))
    entries.sort(key=lambda entry: entry.path)
    return entries


def measure_image(
    image_path: Path,
    files: list[Path] | None = None,
    *,
    check: Callable[[], None] | None = None,
    reuse: Callable[[str, Path], TreeEntry | None] | None = None,
    stamped: bool = False,
) -> ImageMeasure:
    """Hash the files a disk image's reader opens, and fold them into the value ``case.yaml`` records for it (ADR-0248).

    ``files`` is the set to hash; by default it is asked of the reader (``image_file_set``). An image of one file is recorded by
    that file's own sha256, as before; an image of several by the fold of their sha256 values, each under its key.
    """
    found = image_file_set(image_path) if files is None else files
    entries = _image_entries(image_path, found, check=check, reuse=reuse, stamped=stamped)
    sha256 = entries[0].sha256 if len(entries) == 1 else image_sha256(entries)
    return ImageMeasure(sha256=sha256 or "", entries=entries, files=found)


def sha256_for_artifact(path: Path, artifact_type: ArtifactType) -> str:
    """The hash ``case.yaml`` records for an artifact of ``artifact_type`` at ``path``: a ``disk_image`` covers every file its reader opens."""
    if artifact_type is ArtifactType.DISK_IMAGE:
        return measure_image(path).sha256
    return _sha256_for_path(path, artifact_type=artifact_type)


def _artifact_id_prefix(artifact_type: ArtifactType) -> str:
    return artifact_type.value


SEQUENCE_RETRY_LIMIT = 1000


@dataclass(frozen=True, slots=True)
class SequenceAssignment:
    """Outcome of one auto-numbering pass, carried to the operations log (13.1節)."""

    assigned_id: str
    candidate_id: str
    collision_count: int


def _assign_sequence_id(existing_ids: set[str], prefix: str) -> SequenceAssignment:
    """Assign ``<prefix>-<max+1>``.

    Gaps are never reused: a deleted id must not be handed to a different entity,
    or the operations log and result directories that reference it would point at
    something else (13.1節「空き番号の非再利用」).
    """
    pattern = re.compile(rf"^{re.escape(prefix)}-(\d+)$")
    max_seq = max((int(match.group(1)) for item in existing_ids if (match := pattern.fullmatch(item))), default=0)

    # max+1 cannot collide with an id that matches `pattern`, so this loop runs once
    # in practice. It is kept as a guard because a duplicate identifier would make the
    # operations log and result directories point at the wrong evidence (13.1節).
    for offset in range(SEQUENCE_RETRY_LIMIT):
        candidate = f"{prefix}-{max_seq + 1 + offset:03d}"
        if candidate not in existing_ids:
            return SequenceAssignment(assigned_id=candidate, candidate_id=f"{prefix}-{max_seq + 1:03d}", collision_count=offset)
    msg = f"E_INPUT_ARTIFACT_ID_EXHAUSTED: no free identifier for prefix {prefix} after {SEQUENCE_RETRY_LIMIT} retries"
    raise ValueError(msg)


def _next_host_id(existing_hosts: list[HostEntry], os_value: HostOS) -> str:
    return _assign_sequence_id({host.host_id for host in existing_hosts}, f"{os_value.value}-host").assigned_id


def _assign_artifact_id(existing_artifacts: list[ArtifactEntry], artifact_type: ArtifactType) -> SequenceAssignment:
    return _assign_sequence_id({artifact.artifact_id for artifact in existing_artifacts}, _artifact_id_prefix(artifact_type))


def _canonical_manifest_data(manifest: CaseManifest) -> dict[str, Any]:
    data = _to_plain_data(manifest.model_dump(mode="python"))
    for host in data.get("hosts", []):
        for artifact in host.get("artifacts", []):
            metadata = artifact.get("metadata", {})
            if metadata.get("path_base") == PATH_BASE_CASE_ROOT:
                artifact["path"] = artifact["path"].replace("\\", "/")
        host["artifacts"] = sorted(host.get("artifacts", []), key=lambda item: item["artifact_id"])
    data["hosts"] = sorted(data.get("hosts", []), key=lambda item: item["host_id"])
    return data


def _to_plain_data(value: Any) -> Any:  # noqa: ANN401 -- recursively converts an arbitrarily nested JSON-like value
    if isinstance(value, dict):
        return {key: _to_plain_data(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_to_plain_data(item) for item in value]
    if isinstance(value, datetime):
        return _iso_z(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    return value


def _iso_z(value: datetime) -> str:
    return _ensure_utc(value).isoformat().replace("+00:00", "Z")


# Splitting this further would mean threading the duplicate-detection mutable state
# (artifacts/seen_artifact_ids/seen_paths) through more parameters, hurting readability
# more than it helps -- the complexity overage is accepted here.
#: A path of the kernel's paging-file table as ``metadata.swap_files`` writes it: a drive letter, then ``\``.
_DRIVE_PATH = re.compile(r"^[A-Za-z]:\\")


def _validate_swap_files(value: Any, *, artifact_type: ArtifactType, memory_dir: Path | None) -> None:  # noqa: ANN401 -- validates an arbitrary raw input value
    """Check the shape of ``metadata.swap_files`` (docs/design/04-case-artifact-management.md 4.3節).

    Registration passes the directory and so checks that the files exist; loading a hand-edited ``case.yaml``
    passes ``None``, because a file may be moved or collected later and analysis reports a missing one. Whether
    the paths are in the memory image's table is only known at analysis time either way.
    """
    if artifact_type is not ArtifactType.MEMORY_DIR:
        msg = f"E_CASE_SCHEMA_INVALID: metadata.swap_files is only valid for memory_dir, not {artifact_type.value}"
        raise ValueError(msg)
    if not isinstance(value, dict):
        msg = "E_CASE_SCHEMA_INVALID: metadata.swap_files must be an object mapping paging-file table paths to file names"
        raise TypeError(msg)

    seen_paths: set[str] = set()
    seen_names: set[str] = set()
    for path, name in value.items():
        if not isinstance(path, str) or not _DRIVE_PATH.match(path):
            msg = f"E_CASE_SCHEMA_INVALID: metadata.swap_files key must be a path starting with a drive such as C:\\: {path!r}"
            raise ValueError(msg)
        if path.lower() in seen_paths:
            msg = f"E_CASE_SCHEMA_INVALID: metadata.swap_files has the path twice (case-insensitive): {path!r}"
            raise ValueError(msg)
        seen_paths.add(path.lower())
        if not isinstance(name, str) or not name or Path(name).name != name or "\\" in name:
            msg = f"E_CASE_SCHEMA_INVALID: metadata.swap_files value must be a file name directly in the memory_dir: {name!r}"
            raise ValueError(msg)
        if memory_dir is not None and not (memory_dir / name).is_file():
            msg = f"E_CASE_SCHEMA_INVALID: metadata.swap_files names a file that is not in {memory_dir}: {name!r}"
            raise ValueError(msg)
        if name.lower() in seen_names:
            msg = f"E_CASE_SCHEMA_INVALID: metadata.swap_files names the file twice: {name!r}"
            raise ValueError(msg)
        seen_names.add(name.lower())


def _validate_hand_edited_metadata(metadata: Any, *, artifact_type: ArtifactType) -> None:  # noqa: ANN401 -- validates an arbitrary raw YAML value
    """Check the metadata keys a user may write into ``case.yaml`` by hand (docs/design/04-case-artifact-management.md 4.3節)."""
    if isinstance(metadata, dict) and "swap_files" in metadata:
        # The file's existence is left to analysis: it may be collected or moved after the edit.
        _validate_swap_files(metadata["swap_files"], artifact_type=artifact_type, memory_dir=None)


def _refuse_job_registered_type(artifact_type: ArtifactType) -> None:
    """Only a dump job registers ``derived_files``, from the files it wrote itself (4.8節), and only extract registers ``unallocated_strings`` (3.1.13節); a request cannot name their input."""
    if artifact_type is ArtifactType.DERIVED_FILES:
        msg = f"E_CASE_SCHEMA_INVALID: {artifact_type.value} is registered by the memory dump job, not by a request"
        raise ValueError(msg)
    if artifact_type is ArtifactType.UNALLOCATED_STRINGS:
        msg = f"E_CASE_SCHEMA_INVALID: {artifact_type.value} is registered by extract, not by a request"
        raise ValueError(msg)


def _registration_sha256(resolved_path: Path, artifact_type: ArtifactType, measurements: dict[Path, ImageMeasure] | None) -> str:
    """The hash to record for a path being registered; a ``disk_image``'s measurement is also handed to ``measurements`` when given."""
    if artifact_type is ArtifactType.COLLECTION_DIR:
        check_collection(resolved_path)  # what registering a collection folder requires, before it is hashed
    if artifact_type is not ArtifactType.DISK_IMAGE:
        return sha256_for_artifact(resolved_path, artifact_type)
    measured = measure_image(resolved_path)
    if measurements is not None:
        measurements[resolved_path] = measured
    return measured.sha256


def _canonicalize_artifact_entries(  # noqa: C901
    artifacts_input: list[Any],
    *,
    base_dir: Path | None,
    created_at: datetime,
    measurements: dict[Path, ImageMeasure] | None = None,
) -> list[ArtifactEntry]:
    artifacts: list[ArtifactEntry] = []
    seen_artifact_ids: set[str] = set()
    seen_paths: dict[Path, str] = {}

    for artifact_input in artifacts_input:
        if not isinstance(artifact_input, dict):
            msg = "E_CASE_SCHEMA_INVALID: artifact entries must be objects"
            raise TypeError(msg)

        artifact_type_text = _require_str(artifact_input.get("type"), "type")
        try:
            artifact_type = ArtifactType(artifact_type_text)
        except ValueError as exc:
            msg = f"E_CASE_SCHEMA_INVALID: unsupported artifact type: {artifact_type_text}"
            raise ValueError(msg) from exc
        _refuse_job_registered_type(artifact_type)

        raw_path = artifact_input.get("path")
        if not isinstance(raw_path, (str, Path)):
            msg = "E_CASE_SCHEMA_INVALID: path must be a string"
            raise TypeError(msg)

        resolved_path = _resolve_input_path(raw_path, base_dir)
        if not path_exists(resolved_path):
            msg = f"E_INPUT_NOT_FOUND: path not found: {resolved_path}"
            raise FileNotFoundError(msg)

        computed_sha256 = _registration_sha256(resolved_path, artifact_type, measurements)
        previous_sha256 = seen_paths.get(resolved_path)
        if previous_sha256 is not None:
            if previous_sha256 == computed_sha256:
                continue
            msg = f"E_INPUT_HASH_MISMATCH: path changed during registration: {resolved_path}"
            raise ValueError(msg)

        artifact_id_raw = artifact_input.get("artifact_id")
        artifact_id = _assign_artifact_id(artifacts, artifact_type).assigned_id if artifact_id_raw is None else require_artifact_id(artifact_id_raw)
        if artifact_id in seen_artifact_ids:
            msg = f"E_CASE_SCHEMA_INVALID: duplicate artifact_id: {artifact_id}"
            raise ValueError(msg)

        metadata = _optional_mapping(artifact_input.get("metadata"), "metadata")
        if "swap_files" in metadata:
            _validate_swap_files(metadata["swap_files"], artifact_type=artifact_type, memory_dir=resolved_path)
        registered_at_raw = artifact_input.get("registered_at")
        if registered_at_raw is None:
            registered_at = created_at
        else:
            if not isinstance(registered_at_raw, datetime):
                msg = "E_CASE_SCHEMA_INVALID: registered_at must be datetime"
                raise TypeError(msg)
            registered_at = _ensure_utc(registered_at_raw)

        artifact = ArtifactEntry(
            artifact_id=artifact_id,
            type=artifact_type,
            path=resolved_path,
            sha256=computed_sha256,
            registered_at=registered_at,
            metadata=metadata,
        )
        artifacts.append(artifact)
        seen_artifact_ids.add(artifact_id)
        seen_paths[resolved_path] = computed_sha256

    artifacts.sort(key=lambda item: item.artifact_id)
    return artifacts


def _canonicalize_host_entry(
    host_input: Any,  # noqa: ANN401 -- receives an arbitrary raw JSON value prior to validation
    *,
    base_dir: Path | None,
    created_at: datetime,
    seen_host_ids: set[str],
    measurements: dict[Path, ImageMeasure] | None = None,
) -> HostEntry:
    if not isinstance(host_input, dict):
        msg = "E_CASE_SCHEMA_INVALID: host entries must be objects"
        raise TypeError(msg)

    host_id = require_case_scoped_identifier(host_input.get("host_id"), "host_id")
    if host_id in seen_host_ids:
        msg = f"E_CASE_SCHEMA_INVALID: duplicate host_id: {host_id}"
        raise ValueError(msg)
    seen_host_ids.add(host_id)

    hostname = _optional_str(host_input.get("hostname"), "hostname")
    os_value = _require_str(host_input.get("os"), "os")
    try:
        host_os = HostOS(os_value)
    except ValueError as exc:
        msg = f"E_CASE_SCHEMA_INVALID: unsupported os: {os_value}"
        raise ValueError(msg) from exc

    artifacts_input = host_input.get("artifacts")
    if artifacts_input is None:
        artifacts_input = []
    if not isinstance(artifacts_input, list):
        msg = "E_CASE_SCHEMA_INVALID: artifacts must be a list"
        raise TypeError(msg)

    artifacts = _canonicalize_artifact_entries(artifacts_input, base_dir=base_dir, created_at=created_at, measurements=measurements)
    return HostEntry(host_id=host_id, hostname=hostname, os=host_os, artifacts=artifacts)


def canonicalize_case_request(
    request_data: dict[str, Any],
    *,
    creation_operation_id: str,
    base_dir: Path | None = None,
    received_at: datetime | None = None,
    measurements: dict[Path, ImageMeasure] | None = None,
) -> CaseManifest:
    """Build the canonical manifest for a request received by ``creation_operation_id``.

    ``measurements`` collects, by resolved path, what hashing each ``disk_image`` found (its files and their hashes), so a caller that
    keeps a table of them does not read the image a second time (ADR-0248).

    Like ``created_at``, the creating operation is something the Case Manager knows and
    the request does not get to say (3.3節, the ``case.request.yaml`` input format):
    a value carried by ``request_data`` is ignored in favour of the caller's.
    """
    if not isinstance(request_data, dict):
        msg = "E_CASE_SCHEMA_INVALID: case request must be a mapping"
        raise TypeError(msg)

    schema_version = _require_str(request_data.get("schema_version"), "schema_version")
    _validate_schema_version(schema_version)
    case_id = require_case_scoped_identifier(request_data.get("case_id"), "case_id")
    name = _require_str(request_data.get("name"), "name")
    description = _optional_str(request_data.get("description"), "description")
    hosts_input = request_data.get("hosts")
    if not isinstance(hosts_input, list):
        msg = "E_CASE_SCHEMA_INVALID: hosts must be a list"
        raise TypeError(msg)

    created_at = _ensure_utc(received_at or utc_now())
    seen_host_ids: set[str] = set()
    hosts = [
        _canonicalize_host_entry(host_input, base_dir=base_dir, created_at=created_at, seen_host_ids=seen_host_ids, measurements=measurements)
        for host_input in hosts_input
    ]

    hosts.sort(key=lambda item: item.host_id)
    return CaseManifest(
        schema_version=schema_version,
        case_id=case_id,
        name=name,
        creation_operation_id=creation_operation_id,
        created_at=created_at,
        updated_at=created_at,
        description=description,
        hosts=hosts,
    )


def _manifest_artifact_sha256(resolved_path: Path, expected_sha256: str | None, *, artifact_type: ArtifactType, verify_hashes: bool) -> str:
    """Return the sha256 to record for one manifest artifact.

    When verifying, the recomputed value wins and a recorded value that disagrees is
    rejected. When not verifying, the recorded value is the only sha256 there is, so a
    canonical manifest missing it is a schema error rather than something to silently
    fill in by hashing (ADR-0002).
    """
    if verify_hashes:
        computed_sha256 = sha256_for_artifact(resolved_path, artifact_type)
        if expected_sha256 is not None and expected_sha256 != computed_sha256:
            msg = f"E_INPUT_HASH_MISMATCH: sha256 mismatch for {resolved_path}"
            raise ValueError(msg)
        return computed_sha256
    if expected_sha256 is None:
        msg = f"E_CASE_SCHEMA_INVALID: sha256 is required for artifact at {resolved_path}"
        raise TypeError(msg)
    return expected_sha256


def _pruned_artifact_sha256(resolved_path: Path, expected_sha256: str | None, *, verify_hashes: bool) -> str:
    """Return the recorded hash of a derived artifact whose entity was pruned (15.9節).

    ``prune-extracted`` keeps the definition and deletes the bytes, so the manifest
    has to stay loadable with nothing on disk. There is nothing left to rehash, which
    is why an explicit ``verify_hashes`` request is refused rather than quietly
    accepting the recorded value.
    """
    if verify_hashes:
        msg = f"E_ARTIFACT_NOT_MATERIALIZED: extracted entity is missing; re-run extract: {resolved_path}"
        raise FileNotFoundError(msg)
    if expected_sha256 is None:
        msg = f"E_CASE_SCHEMA_INVALID: sha256 is required for artifact at {resolved_path}"
        raise TypeError(msg)
    return expected_sha256


def _is_there(path: Path, *, require_inputs: bool) -> bool:
    """Whether a registered input exists. A path that cannot be examined is a reason to refuse the case when inputs are required; a caller
    that reads the definition without them (a verification that reports each artifact's own failure) takes it as not there, and the
    artifact's own check says why."""
    try:
        return path_exists(path)
    except UnreadableInputError:
        if require_inputs:
            raise
        return False


def _normalize_manifest_artifact(  # noqa: PLR0913 -- the loader's two switches and the case context each travel down to the one artifact
    artifact_input: Any,  # noqa: ANN401 -- receives an arbitrary raw YAML value prior to validation
    *,
    base_dir: Path | None,
    case_dir: Path | None = None,
    verify_hashes: bool = True,
    require_inputs: bool = True,
    normalized_artifacts: list[dict[str, Any]],
) -> dict[str, Any]:
    if not isinstance(artifact_input, dict):
        msg = "E_CASE_SCHEMA_INVALID: artifact entries must be objects"
        raise TypeError(msg)

    # Before anything reads it: an absent or unknown type otherwise escaped as a bare
    # ValueError from ArtifactType(), which 4.9節 forbids -- an exception carrying no
    # E_ prefix leaves CLI and API with nothing to classify the failure by.
    artifact_type_text = _require_str(artifact_input.get("type"), "type")
    try:
        artifact_type = ArtifactType(artifact_type_text)
    except ValueError as exc:
        msg = f"E_CASE_SCHEMA_INVALID: unsupported artifact type: {artifact_type_text}"
        raise ValueError(msg) from exc

    path_value = artifact_input.get("path")
    if not isinstance(path_value, (str, Path)):
        msg = "E_CASE_SCHEMA_INVALID: path must be a string"
        raise TypeError(msg)

    # Derived artifacts (extract stage) store a case-root relative path so the
    # case directory stays relocatable; they must not be rewritten to absolute.
    metadata_input = artifact_input.get("metadata")
    _validate_hand_edited_metadata(metadata_input, artifact_type=artifact_type)
    is_case_root = isinstance(metadata_input, dict) and metadata_input.get("path_base") == PATH_BASE_CASE_ROOT

    if is_case_root:
        if case_dir is None:
            msg = "E_CASE_SCHEMA_INVALID: path_base=case_root requires a case directory"
            raise ValueError(msg)
        portable_path = str(path_value).replace("\\", "/")
        resolved_path = require_path_within(case_dir, case_dir / Path(portable_path), label=f"artifact path {portable_path!r}")
    else:
        resolved_path = _resolve_input_path(path_value, base_dir)

    # A derived artifact keeps its definition after prune-extracted deletes the entity
    # (15.9節), so a missing path is a documented state for it and a broken
    # registration for everything else.
    is_derived = isinstance(metadata_input, dict) and "derived_from" in metadata_input
    materialized = _is_there(resolved_path, require_inputs=require_inputs)
    if not materialized and not is_derived and require_inputs:
        msg = f"E_INPUT_NOT_FOUND: path not found: {resolved_path}"
        raise FileNotFoundError(msg)

    expected_sha256 = artifact_input.get("sha256")
    artifact = dict(artifact_input)
    artifact["type"] = artifact_type
    artifact["path"] = Path(portable_path) if is_case_root else resolved_path
    artifact.setdefault("metadata", {})
    artifact.setdefault("registered_at", utc_now())
    if expected_sha256 is not None and not isinstance(expected_sha256, str):
        msg = "E_CASE_SCHEMA_INVALID: sha256 must be a string"
        raise TypeError(msg)
    artifact["sha256"] = (
        _manifest_artifact_sha256(resolved_path, expected_sha256, artifact_type=artifact_type, verify_hashes=verify_hashes)
        if materialized
        else _pruned_artifact_sha256(resolved_path, expected_sha256, verify_hashes=verify_hashes)
    )
    if "artifact_id" in artifact and isinstance(artifact.get("artifact_id"), str) and artifact["artifact_id"].strip():
        require_artifact_id(artifact["artifact_id"])
    if "artifact_id" not in artifact or not isinstance(artifact.get("artifact_id"), str) or not artifact["artifact_id"].strip():
        artifact["artifact_id"] = _assign_artifact_id(
            [
                ArtifactEntry(
                    artifact_id=item.get("artifact_id", ""),
                    type=item["type"],
                    path=resolved_path,
                    sha256="",
                    registered_at=utc_now(),
                    metadata={},
                )
                for item in normalized_artifacts
                if isinstance(item.get("artifact_id"), str)
            ],
            artifact_type,
        ).assigned_id
    return artifact


def _normalize_manifest_host(
    host_input: Any,  # noqa: ANN401 -- receives an arbitrary raw YAML value prior to validation
    *,
    base_dir: Path | None,
    case_dir: Path | None = None,
    verify_hashes: bool = True,
    require_inputs: bool = True,
) -> dict[str, Any]:
    if not isinstance(host_input, dict):
        msg = "E_CASE_SCHEMA_INVALID: host entries must be objects"
        raise TypeError(msg)
    host = dict(host_input)
    require_case_scoped_identifier(host.get("host_id"), "host_id")
    host.setdefault("hostname", None)
    host.setdefault("artifacts", [])
    artifacts_input = host.get("artifacts")
    if not isinstance(artifacts_input, list):
        msg = "E_CASE_SCHEMA_INVALID: artifacts must be a list"
        raise TypeError(msg)

    normalized_artifacts: list[dict[str, Any]] = []
    for artifact_input in artifacts_input:
        normalized_artifacts.append(
            _normalize_manifest_artifact(
                artifact_input,
                base_dir=base_dir,
                case_dir=case_dir,
                verify_hashes=verify_hashes,
                require_inputs=require_inputs,
                normalized_artifacts=normalized_artifacts,
            ),
        )

    host["artifacts"] = normalized_artifacts
    return host


def _require_owning_case_id(case_id_value: Any, case_manifest_path: Path) -> None:  # noqa: ANN401 -- validates a raw YAML value
    """Refuse a manifest whose ``case_id`` is not the directory holding it.

    ``{cases_dir}/{case_id}/case.yaml`` is where a case lives (4.1節), and every
    command resolves the directory from the requested ``case_id``. A manifest that
    names a different case is therefore reachable only by copy or hand edit, and
    loading it presents another investigation's hosts, artifacts and evidence hashes
    as this case's definition -- while the results, status and audit log written
    beside it keep the directory's identity.

    The absent case is not this failure: it is filled in from the directory name just
    above, which is the same value this then agrees with.

    The comparison is against the value as recorded, not a trimmed reading of it. The
    manifest keeps whatever it holds, so a loader that compared ``"IR-1 "`` as ``"IR-1"``
    would return a ``case_id`` that agrees with no directory -- and the invariant this
    exists to establish is that the loaded identity *is* the owning directory.
    """
    if not isinstance(case_id_value, str) or not case_id_value.strip():
        msg = "E_CASE_SCHEMA_INVALID: case_id must be a non-empty string"
        raise TypeError(msg)
    owning_case_id = case_manifest_path.parent.name
    if case_id_value != owning_case_id:
        msg = f"E_CASE_SCHEMA_INVALID: case manifest declares case_id {case_id_value!r} but belongs to case {owning_case_id!r}: {case_manifest_path}"
        raise ValueError(msg)


def read_recorded_case_id(case_manifest_path: Path) -> str | None:
    """Return the ``case_id`` a manifest records, or ``None`` when it records none readably.

    :func:`load_case_manifest` refuses a manifest that names a case other than the
    directory holding it, so it cannot answer *which* case a foreign manifest claims --
    the refusal and an unreadable file both reach the caller as the same exception. A
    caller that has to tell "this names another case" from "this case is damaged", such
    as the deletion ownership guard (4.7節), needs the recorded value on its own.

    This reads the identity and nothing else: no schema validation, no host or artifact
    normalization, no ownership comparison. ``None`` means the file could not be read,
    could not be parsed, or holds no string ``case_id`` -- every case in which there is
    no recorded identity to compare against.
    """
    try:
        raw_text = read_text_with_retry(case_manifest_path, missing_waits=BRIEF_MISSING_WAIT)
        loaded = load_yaml(raw_text)
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    if not isinstance(loaded, dict):
        return None
    recorded = loaded.get("case_id")
    return recorded if isinstance(recorded, str) else None


def load_case_manifest(
    case_manifest_path: Path, *, base_dir: Path | None = None, verify_hashes: bool = False, require_inputs: bool = True
) -> CaseManifest:
    """Load and validate a case manifest.

    Every failure below surfaces as ``E_CASE_SCHEMA_INVALID`` (4.9節). Without the
    wrapping, a hand-edited case.yaml reaches the operator as a raw yaml/pydantic
    traceback carrying no error code.

    Loading validates schema and path representation but does not rehash the
    artifacts: rehashing a 34.7 GB disk image on every ``status`` or definition edit
    makes metadata-only work proportional to the evidence size. Operations that
    consume evidence content call :py:func:`verify_artifact_integrity` immediately
    before reading it instead (ADR-0002, docs/design/03-data-model.md).

    ``require_inputs=False`` accepts an artifact whose input is not on disk, the way a pruned derived artifact is accepted. Only
    a writer that has just deleted what its own change removes from the manifest needs it: the input of a deleted host or
    artifact may live under the directory it deleted (4.5節).
    """
    try:
        raw_text = read_text_with_retry(case_manifest_path)
    except UnicodeDecodeError as exc:
        msg = f"E_CASE_SCHEMA_INVALID: case manifest is not valid UTF-8: {case_manifest_path}: {exc}"
        raise ValueError(msg) from exc

    try:
        loaded = load_yaml(raw_text)
    except yaml.YAMLError as exc:
        msg = f"E_CASE_SCHEMA_INVALID: cannot parse case manifest {case_manifest_path}: {exc}"
        raise ValueError(msg) from exc

    if not isinstance(loaded, dict):
        msg = f"E_CASE_SCHEMA_INVALID: case manifest must be a mapping: {case_manifest_path}"
        raise TypeError(msg)

    normalized = dict(loaded)
    normalized.setdefault("schema_version", "1.0")
    _validate_schema_version(_require_str(normalized.get("schema_version"), "schema_version"))
    normalized.setdefault("case_id", case_manifest_path.parent.name)
    require_case_scoped_identifier(normalized.get("case_id"), "case_id")
    _require_owning_case_id(normalized.get("case_id"), case_manifest_path)
    normalized.setdefault("name", normalized.get("case_id", case_manifest_path.parent.name))
    # Not filled in like the fields around it: a value invented on each read would make
    # one case look like a new case every time it is read (3.3節「creation_operation_idの規約」).
    _require_str(normalized.get("creation_operation_id"), "creation_operation_id")
    normalized.setdefault("description", None)
    normalized.setdefault("created_at", utc_now())
    normalized.setdefault("updated_at", normalized["created_at"])
    normalized.setdefault("hosts", [])

    hosts_input = normalized.get("hosts")
    if not isinstance(hosts_input, list):
        msg = "E_CASE_SCHEMA_INVALID: hosts must be a list"
        raise TypeError(msg)

    case_dir = case_manifest_path.parent
    normalized["hosts"] = [
        _normalize_manifest_host(host_input, base_dir=base_dir, case_dir=case_dir, verify_hashes=verify_hashes, require_inputs=require_inputs)
        for host_input in hosts_input
    ]
    try:
        return CaseManifest.model_validate(normalized)
    except ValidationError as exc:
        msg = f"E_CASE_SCHEMA_INVALID: case manifest failed validation: {case_manifest_path}: {exc}"
        raise ValueError(msg) from exc


def save_case_manifest(manifest: CaseManifest, case_manifest_path: Path) -> None:
    case_manifest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = case_manifest_path.with_name(f"{case_manifest_path.name}.{uuid.uuid4().hex}.tmp")
    data = _canonical_manifest_data(manifest)
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as handle:
            yaml.safe_dump(data, handle, sort_keys=False, allow_unicode=True, width=math.inf)
            # The same durability sequence as the shared JSON writer: the case definition is
            # the one file a crash must not roll back (atoami/atomic_io.py).
            flush_to_disk(handle)
        replace_with_retry(tmp_path, case_manifest_path)
        sync_directory(case_manifest_path.parent)
    except BaseException:
        # A failed write, fsync or rename leaves no .tmp behind and keeps the previous
        # case.yaml, the same shape as atomic_write_json (ADR-0089 decision 6).
        tmp_path.unlink(missing_ok=True)
        raise


def commit_case_manifest(
    case_manifest_path: Path, apply: Callable[[CaseManifest], bool | None], *, base_dir: Path | None = None, inputs_may_be_gone: bool = False
) -> bool:
    """Apply one change to ``case.yaml`` as it is now, under the manifest lock, and write it back atomically.

    ``apply`` receives the manifest read again inside the lock and changes only what the caller owns, so a
    change another writer made since the caller's first read stays (docs/design/07-job-scheduler.md「ケース定義の書き込みロック」).
    It raises the operation's ordinary error for a change the fresh manifest cannot take, and returns
    ``False`` to say nothing changed, in which case the file is left alone. Returns whether it wrote.

    ``inputs_may_be_gone`` is for ``delete-host``, which deletes the host directory before committing and may have deleted a registered input with it; see
    :func:`load_case_manifest`.
    """
    with manifest_lock(case_manifest_path.parent):
        fresh = load_case_manifest(case_manifest_path, base_dir=base_dir, require_inputs=not inputs_may_be_gone)
        if apply(fresh) is False:
            return False
        fresh.updated_at = datetime.now(UTC)
        save_case_manifest(fresh, case_manifest_path)
    return True


PATH_BASE_CASE_ROOT = "case_root"


def resolve_artifact_path(artifact: ArtifactEntry, case_dir: Path) -> Path:
    """Resolve an artifact path against its ``metadata.path_base``.

    Derived artifacts produced by the extract stage live inside the case
    directory and record ``path_base: case_root`` so that moving or archiving the
    case directory does not break their references. Everything else keeps the
    historical absolute-path semantics.
    """
    if artifact.metadata.get("path_base") == PATH_BASE_CASE_ROOT:
        return require_path_within(case_dir, case_dir / artifact.path, label=f"artifact {artifact.artifact_id} path")
    return artifact.path


def require_artifact_present(artifact: ArtifactEntry, case_dir: Path) -> Path:
    """Return the artifact's resolved path, rejecting one that does not exist (no hashing).

    A preview that reads no evidence content still has to name a missing artifact (ADR-0247).
    """
    resolved_path = resolve_artifact_path(artifact, case_dir)
    if not path_exists(resolved_path):
        if "derived_from" in artifact.metadata:
            # A derived artifact keeps its definition after prune-extracted drops the
            # bytes (15.9節), so a missing path here is the documented "抽出済み・実体
            # なし" state rather than a mistyped registration: the remedy is re-running
            # extract, and the code has to say so (docs/design/14-quality-and-ops.md).
            msg = f"E_ARTIFACT_NOT_MATERIALIZED: extracted entity is missing for {artifact.artifact_id}; re-run extract: {resolved_path}"
            raise FileNotFoundError(msg)
        msg = f"E_INPUT_NOT_FOUND: path not found: {resolved_path}"
        raise FileNotFoundError(msg)
    return resolved_path


IntegrityStatus = Literal["verified_now", "reused"]


@dataclass(frozen=True, slots=True)
class Verification:
    """How an artifact was found to match its recorded hash: read now, or by a verification of at most 24 hours ago that still stood (ADR-0249).

    ``verified_at`` is the time of the oldest whole-file hash the answer rests on, so a verification with one reused file is ``reused`` and
    as old as that file's last read; with none it is ``verified_now`` and the time of the check.
    """

    status: IntegrityStatus
    verified_at: datetime
    #: ``W_VERIFY_REUSE_BLOCKED_BY_LINK`` when a link alone keeps a file of this artifact from ever being reused (ADR-0259).
    link_warning: str | None = None

    def as_record(self) -> dict[str, str]:
        """The two fields every surface that reports a verification uses (an operation's record, a preview, ``verify-artifact``)."""
        return {"integrity_status": self.status, "integrity_verified_at": utc_text(self.verified_at)}


@dataclass(frozen=True, slots=True)
class ImageVerification:
    """What verifying a ``disk_image`` found: the files that were verified, for the extractor to check its own opens against, and how."""

    files: frozenset[Path]
    verification: Verification


class _ReuseLog:
    """What a verification took from the table instead of reading, so it can say it did."""

    def __init__(self, table: IntegrityTable | None, *, enabled: bool) -> None:
        self._lookup = table.reuse() if table is not None and enabled else None
        self.taken: list[TreeEntry] = []

    @property
    def lookup(self) -> Callable[[str, Path], TreeEntry | None] | None:
        return None if self._lookup is None else self._record

    def _record(self, key: str, path: Path) -> TreeEntry | None:
        assert self._lookup is not None  # noqa: S101 -- only reachable through ``lookup``
        entry = self._lookup(key, path)
        if entry is not None:
            self.taken.append(entry)
        return entry

    def verification(self, now: datetime) -> Verification:
        times = [datetime.fromisoformat(entry.verified.at) for entry in self.taken if entry.verified is not None]
        return Verification("reused", min(times)) if times else Verification("verified_now", now)


def verify_artifact_integrity(artifact: ArtifactEntry, case_dir: Path, host_id: str, *, reuse: bool = True, warn_link: bool = False) -> Verification:
    """Recompute an artifact's sha256 and reject it if it no longer matches.

    Called immediately before an operation consumes the artifact's bytes -- ``run``
    and ``reanalyze`` per task artifact, ``extract`` on its source ``disk_image``.
    Loading the manifest deliberately does not do this (ADR-0002). A directory that
    verifies also gets its per-file integrity table written or refreshed (ADR-0041).

    A large file that an earlier verification covered, and whose attributes are unchanged, is not read again (ADR-0249); ``reuse=False``
    reads every file, for a verification that is asked for as one. The result says which it was.
    """
    resolved_path = require_artifact_present(artifact, case_dir)
    if artifact.type is ArtifactType.DISK_IMAGE:
        return verify_image_integrity(artifact, case_dir, host_id, reuse=reuse, warn_link=warn_link).verification
    now = datetime.now(UTC)
    if read_checked(resolved_path, resolved_path.is_dir):
        table = load_trusted_table(case_dir, host_id, artifact.artifact_id, artifact.sha256, frozenset({"tree"}))
        log = _ReuseLog(table, enabled=reuse)
        entries = scan_artifact_tree(resolved_path, artifact.type, reuse=log.lookup, stamped=True)
        if tree_sha256(entries) != artifact.sha256:
            _reject_changed(artifact, case_dir, host_id, resolved_path)
        record_integrity_table(case_dir, host_id, artifact.artifact_id, artifact.sha256, entries)
        files = (resolved_path / item.path for item in entries if item.kind == "file")
        return replace(log.verification(now), link_warning=link_reuse_warning(files) if warn_link else None)
    if not read_checked(resolved_path, resolved_path.is_file):
        _sha256_for_path(resolved_path)  # neither a file nor a directory: its error says what the path is
    table = load_trusted_table(case_dir, host_id, artifact.artifact_id, artifact.sha256, frozenset({"file"}))
    log = _ReuseLog(table, enabled=reuse)
    entry = hash_entry(resolved_path.name, resolved_path, reuse=log.lookup, stamped=True)
    if entry.sha256 != artifact.sha256:
        _reject_changed(artifact, case_dir, host_id, resolved_path)
    if entry.verified is not None:
        record_integrity_table(case_dir, host_id, artifact.artifact_id, artifact.sha256, [entry], fold="file")
    return replace(log.verification(now), link_warning=link_reuse_warning([resolved_path]) if warn_link else None)


def _reject_changed(  # noqa: PLR0913 -- the artifact and where its table is, what changed, how to say so, and whether a preview
    artifact: ArtifactEntry, case_dir: Path, host_id: str, changed: Path, detail: str = "", *, record: bool = True
) -> NoReturn:
    """Refuse a changed artifact; the verifications its table recorded are dropped, so no later verification reuses anything recorded before the change (ADR-0249).

    A preview (``record=False``) refuses without touching the case.
    """
    if record:
        drop_verifications(case_dir, host_id, artifact.artifact_id)
    msg = f"E_INPUT_HASH_MISMATCH: sha256 mismatch for {changed}{detail}"
    raise ValueError(msg)


def _image_files_to_verify(
    artifact: ArtifactEntry, case_dir: Path, host_id: str, image_path: Path, *, rediscover: bool = False
) -> tuple[list[Path], dict[str, str], IntegrityTable | None]:
    """The files to hash for a ``disk_image``, the per-file hashes the case recorded for them, and the table they came from.

    A table that folds to the recorded hash names the files, so a changed file can be named and a large one that still stands need not
    be read; otherwise the reader is asked, which also finds a file added since (ADR-0248). With ``rediscover`` (a verification that is
    asked for as one) the reader is asked in any case, after the table's own files are known to be there (so a missing one is still named),
    and a membership that is not the table's is a change of the image.
    """
    table = load_trusted_table(case_dir, host_id, artifact.artifact_id, artifact.sha256, frozenset({"image", "file"}))
    # A table that does not name the registered image is another image's, or an edited one: the reader is asked instead.
    if table is not None and entry_key(image_path, image_path) in {entry.path for entry in table.entries}:
        listed = [file_from_key(entry.path, image_path) for entry in table.entries]
        if not rediscover:
            return listed, table.files, table
        for file in listed:
            if not path_exists(file):
                msg = f"E_INPUT_NOT_FOUND: path not found: {file}"
                raise FileNotFoundError(msg)
        found = image_file_set(image_path)
        if {entry_key(file, image_path) for file in found} != {entry.path for entry in table.entries}:
            added = sorted(set(map(str, found)) - set(map(str, listed)))
            _reject_changed(
                artifact,
                case_dir,
                host_id,
                image_path,
                f" (the files the reader opens are not the registered ones; added: {', '.join(added) or 'none'})",
            )
        return found, table.files, table
    return image_file_set(image_path), {}, None


def verify_image_integrity(  # noqa: PLR0913 -- the image and its case, and what each caller does with the verification
    artifact: ArtifactEntry, case_dir: Path, host_id: str, *, record: bool = True, reuse: bool = True, warn_link: bool = False
) -> ImageVerification:
    """Hash every file the image's reader opens and reject the image if the fold differs from the recorded hash (ADR-0248).

    A file that a table of this artifact records as verified, and whose stamp is unchanged within 24 hours, is not read again (ADR-0249);
    ``reuse=False`` reads every file. Returns the files that were verified, as absolute paths, for the extractor to check its own opened
    set against (a file the reader opens now that the verification did not cover is refused when it is opened), and how the image was
    verified. An image of several files that verifies also gets its table (the per-file hashes, folded back into the recorded one); an
    image of one file gets one when its stamp was taken. ``record=False`` leaves the case untouched, for a preview. A table is kept when a
    file fails (it names the file that changed or went missing in the next verification), without the verifications it recorded.
    """
    image_path = resolve_artifact_path(artifact, case_dir)
    if not path_exists(image_path):
        msg = f"E_INPUT_NOT_FOUND: path not found: {image_path}"
        raise FileNotFoundError(msg)
    files, recorded, table = _image_files_to_verify(artifact, case_dir, host_id, image_path, rediscover=not reuse)
    now = datetime.now(UTC)
    log = _ReuseLog(table, enabled=reuse)
    measured = measure_image(image_path, files, reuse=log.lookup, stamped=True)
    for entry in measured.entries:
        if recorded and recorded.get(entry.path) != entry.sha256:
            _reject_changed(artifact, case_dir, host_id, file_from_key(entry.path, image_path), record=record)
    if measured.sha256 != artifact.sha256:
        several = "" if measured.is_single_file else f" ({len(measured.files)} files; an image registered before ADR-0248 must be registered again)"
        _reject_changed(artifact, case_dir, host_id, image_path, several, record=record)
    if record and not measured.is_single_file:
        record_integrity_table(case_dir, host_id, artifact.artifact_id, artifact.sha256, measured.entries, fold="image")
    elif record and measured.entries[0].verified is not None:
        record_integrity_table(case_dir, host_id, artifact.artifact_id, artifact.sha256, measured.entries, fold="file")
    link_warning = link_reuse_warning(measured.files) if warn_link else None
    return ImageVerification(frozenset(measured.files), replace(log.verification(now), link_warning=link_warning))


def preview_integrity(artifact: ArtifactEntry, case_dir: Path, host_id: str, members: list[Path]) -> dict[str, str | None]:
    """What a preview says about the image's verification without reading a byte of it or writing anything (ADR-0247, ADR-0249).

    ``reused`` when every file of the image has a record that still stands (so a real extraction would not read any of them), with the
    time of the oldest of those verifications; otherwise ``not_verified`` and no time. ``members`` are the files the preview's own reader
    opened: a record that does not name exactly those (a segment added since) says nothing about this image. A preview never claims more
    than the records say.
    """
    image_path = resolve_artifact_path(artifact, case_dir)
    table = load_trusted_table(case_dir, host_id, artifact.artifact_id, artifact.sha256, frozenset({"image", "file"}))
    if table is None or {entry_key(member, image_path) for member in members} != {entry.path for entry in table.entries}:
        return {"integrity_status": "not_verified", "integrity_verified_at": None}
    lookup = table.reuse()
    standing = [lookup(entry.path, file_from_key(entry.path, image_path)) for entry in table.entries]
    times = [datetime.fromisoformat(entry.verified.at) for entry in standing if entry is not None and entry.verified is not None]
    if len(times) != len(standing):
        return {"integrity_status": "not_verified", "integrity_verified_at": None}
    return {"integrity_status": "reused", "integrity_verified_at": utc_text(min(times))}


def find_host_or_none(manifest: CaseManifest, host_id: str) -> HostEntry | None:
    """Return the host entry for ``host_id``, or None when it is not registered."""
    return next((host for host in manifest.hosts if host.host_id == host_id), None)


def find_artifact_or_none(host: HostEntry, artifact_id: str) -> ArtifactEntry | None:
    """Return the artifact entry for ``artifact_id`` on ``host``, or None."""
    return next((artifact for artifact in host.artifacts if artifact.artifact_id == artifact_id), None)


def derived_source_id(artifact: ArtifactEntry) -> str | None:
    """Return the ``artifact_id`` this artifact was extracted from, or None.

    ``metadata.derived_from`` is written by :func:`register_derived_artifact` alone, but
    a manifest is an operator-editable YAML file, so the shape is checked rather than
    assumed: an artifact registered by hand carries no ``derived_from`` at all.
    """
    derived_from = artifact.metadata.get("derived_from")
    if not isinstance(derived_from, dict):
        return None
    source_artifact_id = derived_from.get("artifact_id")
    return source_artifact_id if isinstance(source_artifact_id, str) else None


def is_extraction_derived(metadata: Mapping[str, Any]) -> bool:
    """Whether artifact ``metadata`` says the artifact was extracted from a disk image, as opposed to dumped from a memory image.

    An extraction records the ``partition_key`` of the volume it came from; a dump records the operation that wrote it.
    These are the artifacts ``extract`` and ``prune-extracted`` write and remove (docs/design/07-job-scheduler.md「入力を消す・置き換える操作」).
    """
    derived_from = metadata.get("derived_from")
    return isinstance(derived_from, dict) and "partition_key" in derived_from


def extraction_source_id(artifact: ArtifactEntry) -> str | None:
    """Return the disk image ``artifact`` was extracted from, or None for anything else.

    A ``derived_files`` that a CyberChef value made may also name a disk image in ``derived_from.artifact_id`` (the value's
    source), but it was not extracted from it: ``extract`` owns the definitions that carry the extraction's ``partition_key``
    and no others, and neither writes nor removes the rest.
    """
    return derived_source_id(artifact) if is_extraction_derived(artifact.metadata) else None


def downstream_of(host: HostEntry, artifact_id: str) -> list[ArtifactEntry]:
    """Return the artifacts derived from ``artifact_id``, and from those in turn, along ``metadata.derived_from`` (4.8節).

    A disk image has its extractions; a memory_dir, a derived_files and a directly registered file_collection have the
    derived_files that jobs wrote from them, each of which may have more. The order is that of the host's artifacts.
    """
    reached = {artifact_id}
    pending = [artifact_id]
    while pending:
        source = pending.pop()
        for artifact in host.artifacts:
            if artifact.artifact_id not in reached and derived_source_id(artifact) == source:
                reached.add(artifact.artifact_id)
                pending.append(artifact.artifact_id)
    reached.discard(artifact_id)
    return [artifact for artifact in host.artifacts if artifact.artifact_id in reached]


def downstream_ids(host: HostEntry, artifact_ids: Collection[str]) -> list[str]:
    """The ``artifact_id``s derived from any of ``artifact_ids`` (and from those in turn), not counting ``artifact_ids`` themselves."""
    reached: dict[str, None] = {}
    for artifact_id in artifact_ids:
        reached.update(dict.fromkeys(derived.artifact_id for derived in downstream_of(host, artifact_id)))
    return [artifact_id for artifact_id in reached if artifact_id not in artifact_ids]


def reaches_extraction(metadata: Mapping[str, Any], metadata_of: Callable[[str], Mapping[str, Any] | None]) -> bool:
    """Whether an artifact is made by extraction, or is a ``derived_files`` made (directly or further down) from one.

    ``metadata_of`` returns the ``metadata`` of the artifact an ``artifact_id`` names on the same host, or ``None``. A chain goes
    with its root: when ``extract`` removes the extracted artifact's definition, everything downstream goes too, so a job that reads
    any link of the chain counts as reading the extracted artifact (docs/design/07-job-scheduler.md「入力を消す・置き換える操作」).
    A manifest is operator-editable, so a cycle in ``derived_from`` ends the walk rather than looping.
    """
    seen: set[str] = set()
    current: Mapping[str, Any] | None = metadata
    while current is not None:
        if is_extraction_derived(current):
            return True
        derived_from = current.get("derived_from")
        source = derived_from.get("artifact_id") if isinstance(derived_from, dict) else None
        if not isinstance(source, str) or source in seen:
            return False
        seen.add(source)
        current = metadata_of(source)
    return False


def extraction_rooted_ids(host: HostEntry) -> set[str]:
    """The ``artifact_id``s on ``host`` for which :func:`reaches_extraction` holds."""
    by_id = {artifact.artifact_id: artifact.metadata for artifact in host.artifacts}
    return {artifact_id for artifact_id, metadata in by_id.items() if reaches_extraction(metadata, by_id.get)}


def adopt_derived_artifacts(host: HostEntry, source_artifact_id: str, derived: list[ArtifactEntry]) -> None:
    """Make the artifacts derived from ``source_artifact_id`` on ``host`` exactly ``derived``, and touch nothing else.

    The extract stage owns the definitions derived from its source image and no others. Applying them to a
    ``case.yaml`` read again under the manifest lock keeps whatever another writer added meanwhile, such as a
    promoted ``derived_files`` (docs/design/15-disk-image-extraction.md 15.7節). An entry that stays keeps its place.
    """
    incoming = {artifact.artifact_id: artifact for artifact in derived}
    kept: list[ArtifactEntry] = []
    for artifact in host.artifacts:
        if extraction_source_id(artifact) != source_artifact_id:
            kept.append(artifact)
        elif artifact.artifact_id in incoming:
            kept.append(incoming.pop(artifact.artifact_id))
    host.artifacts = [*kept, *incoming.values()]


def find_host(manifest: CaseManifest, host_id: str) -> HostEntry:
    """Return a host entry or raise when it is not registered."""
    host = find_host_or_none(manifest, host_id)
    if host is None:
        msg = f"E_INPUT_NOT_FOUND: host_id not found in case manifest: {host_id}"
        raise ValueError(msg)
    return host


def find_artifact(host: HostEntry, artifact_id: str) -> ArtifactEntry:
    """Return an artifact entry or raise when it is not registered."""
    artifact = find_artifact_or_none(host, artifact_id)
    if artifact is None:
        msg = f"E_INPUT_NOT_FOUND: artifact_id not found on host {host.host_id}: {artifact_id}"
        raise ValueError(msg)
    return artifact


def assign_artifact_id(host: HostEntry, artifact_type: ArtifactType) -> SequenceAssignment:
    """Assign the next artifact_id for a type within a host, with its audit trail."""
    return _assign_artifact_id(host.artifacts, artifact_type)


def register_derived_artifact(  # noqa: PLR0913 -- keyword-only provenance fields recorded on the derived artifact
    host: HostEntry,
    *,
    artifact_type: ArtifactType,
    relative_path: str,
    sha256: str,
    source_artifact_id: str,
    partition_key: str,
    partition: dict[str, Any],
    user_map: list[dict[str, str]] | None = None,
    artifact_id: str | None = None,
) -> ArtifactEntry:
    """Add (or replace) a derived artifact produced by the extract stage.

    Re-extraction reuses the existing ``artifact_id`` for the same
    ``(source_artifact_id, partition_key, type)`` triple so that repeated runs do
    not accumulate duplicate entries.
    """
    existing = _find_derived_artifact(host, source_artifact_id, partition_key, artifact_type)
    # An id handed in comes from the extract manifest of a recovery, which is evidence-side input like ``case.yaml``.
    resolved_id = (
        require_artifact_id(artifact_id)
        if artifact_id
        else (existing.artifact_id if existing else _assign_artifact_id(host.artifacts, artifact_type).assigned_id)
    )

    metadata: dict[str, Any] = {
        "path_base": PATH_BASE_CASE_ROOT,
        "derived_from": {"artifact_id": source_artifact_id, "partition_key": partition_key},
        "partition": partition,
    }
    if user_map:
        metadata["user_map"] = user_map

    entry = ArtifactEntry(
        artifact_id=resolved_id,
        type=artifact_type,
        path=Path(relative_path),
        sha256=sha256,
        registered_at=utc_now(),
        metadata=metadata,
    )

    if existing is not None:
        host.artifacts[host.artifacts.index(existing)] = entry
    else:
        host.artifacts.append(entry)
    return entry


def _find_derived_artifact(
    host: HostEntry,
    source_artifact_id: str,
    partition_key: str,
    artifact_type: ArtifactType,
) -> ArtifactEntry | None:
    for artifact in host.artifacts:
        if artifact.type != artifact_type:
            continue
        derived_from = artifact.metadata.get("derived_from")
        if not isinstance(derived_from, dict):
            continue
        if derived_from.get("artifact_id") == source_artifact_id and derived_from.get("partition_key") == partition_key:
            return artifact
    return None
