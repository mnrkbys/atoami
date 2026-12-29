# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Which artifact an evidence call is about, which file under it, and whether the artifact is still what it was.

docs/mcp/06-evidence-access.md「アドレッシング規約」「対象範囲とパス閉包」. The caller names an artifact and a path
inside it; the real file system path never travels in either direction. The artifact's root is resolved the way
the pipeline resolves it (``metadata.path_base``), and every path under it is resolved *after* following links and
refused if it leaves that root: following a link is allowed, ending up outside is not.

The case manifest is read as raw YAML rather than through ``load_case_manifest``, which refuses the whole case when
any one registered artifact's file is gone. One missing artifact must not make every other one unreadable.
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from atoami.core.case import (
    PATH_BASE_CASE_ROOT,
    _resolve_input_path,
    _sha256_for_path,
    reaches_extraction,
    require_artifact_id,
    require_path_within,
    sha256_and_files_for_path,
)
from atoami.core.failure import is_disk_full, out_of_memory_reason
from atoami.core.file_stamp import stamp_of
from atoami.core.integrity import (
    IntegrityTable,
    UnreadableInputError,
    contains_link,
    list_tree,
    load_integrity_table,
    load_trusted_table,
    refresh_verification,
    sha256_of_file,
)
from atoami.core.run_lock import read_lock_holder
from atoami.mcp.catalog import _read_mapping, existing_case_dir
from atoami.mcp.errors import ToolFailure, memory_exhausted_failure
from atoami.mcp.evidence_text import SAMPLE_BYTES, Classification, classify
from atoami.mcp.operation_status import status_handle

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from atoami.core.file_stamp import FileStamp
    from atoami.mcp.context import McpContext

_DRIVE_LETTER = re.compile(r"^[A-Za-z]:")
#: On Windows ``:`` inside a name selects an NTFS named stream, which the artifact's hash does not cover; elsewhere it is an ordinary name character.
_REFUSE_STREAM_SEPARATOR = sys.platform == "win32"


@dataclass(frozen=True, slots=True)
class EvidenceTarget:
    """One registered artifact as an evidence call sees it."""

    case_dir: Path
    case_id: str
    host_id: str
    artifact_id: str
    artifact_type: str
    #: The ``sha256`` the manifest recorded for the artifact as a whole (file or directory).
    expected_sha256: str
    #: Where the artifact lives; may not exist (a derived artifact whose entity was pruned).
    root: Path
    #: ``metadata.derived_from`` when the artifact was extracted from a disk image.
    derived_from: dict[str, Any] | None
    metadata: dict[str, Any]
    #: Whether the artifact is made by extraction or is a ``derived_files`` made (further down) from one: ``extract`` and ``prune-extracted`` can remove it.
    extraction_rooted: bool = False
    #: The case's ``creation_operation_id`` when this was opened: the identity of the case's lifetime (a deleted case made again under its name has another).
    case_identity: str | None = None

    @property
    def is_derived(self) -> bool:
        return self.derived_from is not None


def _artifact_not_found(case_dir: Path, *, case_id: str, host_id: str, artifact_id: str) -> ToolFailure:
    """``E_INPUT_NOT_FOUND`` for an artifact that is not registered; while an extraction runs, it also says what to wait for.

    An extraction registers its artifacts when it ends. The lock cannot say which ones, so this names the run, not the artifact.
    """
    message = f"artifact {artifact_id!r} is not registered on host {host_id!r}; call list_artifacts"
    details: dict[str, Any] = {"field": "artifact_id", "case_id": case_id, "host_id": host_id}
    holder = read_lock_holder(case_dir)
    if holder is not None and holder.get("operation") == "extract":
        message += "; an extract operation is running, and the artifacts it registers appear when it ends"
        running = status_handle(case_dir, holder)
        if running is None:
            message += ": wait for it to finish, then call list_artifacts"
        else:
            details["running_operation_id"] = running
            message += ": wait for it with get_operation_status on running_operation_id (wait_seconds), then call list_artifacts"
    return ToolFailure(error_code="E_INPUT_NOT_FOUND", message=message, details=details)


def _artifact_root(entry: dict[str, Any], metadata: dict[str, Any], *, case_dir: Path, cases_dir: Path) -> Path:
    """Where a registered artifact lives, resolved the way the pipeline resolves it (``metadata.path_base``)."""
    path_value = entry.get("path")
    if not isinstance(path_value, str | Path):
        raise ToolFailure(error_code="E_INTERNAL", message="the artifact's registration is damaged; the server log has the cause")
    if metadata.get("path_base") == PATH_BASE_CASE_ROOT:
        portable = str(path_value).replace("\\", "/")
        try:
            return require_path_within(case_dir, case_dir / portable, label=f"artifact {entry.get('artifact_id')} path")
        except ValueError as exc:
            raise ToolFailure(error_code="E_INTERNAL", message="the artifact's registration is damaged; the server log has the cause") from exc
    return _resolve_input_path(path_value, cases_dir)


def open_target(context: McpContext, *, case_id: str, host_id: str, artifact_id: str) -> EvidenceTarget:
    """Resolve ``(host_id, artifact_id)`` in a visible case; unknown identifiers are ``E_INPUT_NOT_FOUND``."""
    if existing_case_dir(context.cases_dir, case_id) is None:
        raise ToolFailure(
            error_code="E_QUERY_CASE_NOT_FOUND",
            message=f"case {case_id!r} does not exist; call list_cases for the registered cases",
            details={"case_id": case_id},
        )
    mapping = _read_mapping(context.cases_dir, case_id) or {}
    case_dir = context.cases_dir / case_id
    host = next((item for item in mapping.get("hosts") or [] if isinstance(item, dict) and item.get("host_id") == host_id), None)
    if host is None:
        raise ToolFailure(
            error_code="E_INPUT_NOT_FOUND",
            message=f"host {host_id!r} is not registered in case {case_id!r}; call list_hosts",
            details={"field": "host_id", "case_id": case_id},
        )
    entry = next((item for item in host.get("artifacts") or [] if isinstance(item, dict) and item.get("artifact_id") == artifact_id), None)
    if entry is None:
        raise _artifact_not_found(case_dir, case_id=case_id, host_id=host_id, artifact_id=artifact_id)
    try:
        # The registration is read from ``case.yaml`` by this reader on its own, so the rule of the loader is applied here too.
        require_artifact_id(entry.get("artifact_id"))
    except (ValueError, TypeError) as exc:
        raise ToolFailure(error_code="E_INTERNAL", message="the artifact's registration is damaged; the server log has the cause") from exc
    raw_metadata = entry.get("metadata")
    metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
    root = _artifact_root(entry, metadata, case_dir=case_dir, cases_dir=context.cases_dir)
    # Only well-formed rows are indexed: a damaged row of another artifact must not fail this one's open.
    artifacts = {
        item["artifact_id"]: item.get("metadata")
        for item in host.get("artifacts") or []
        if isinstance(item, dict) and isinstance(item.get("artifact_id"), str)
    }

    def metadata_of(source_id: str) -> dict[str, Any] | None:
        found = artifacts.get(source_id)
        return found if isinstance(found, dict) else None

    derived = metadata.get("derived_from")
    return EvidenceTarget(
        case_dir=case_dir,
        case_id=case_id,
        host_id=host_id,
        artifact_id=artifact_id,
        artifact_type=str(entry.get("type")),
        expected_sha256=str(entry.get("sha256") or ""),
        root=root,
        derived_from=derived if isinstance(derived, dict) else None,
        metadata=metadata,
        extraction_rooted=reaches_extraction(metadata, metadata_of),
        case_identity=str(mapping.get("creation_operation_id") or "") or None,
    )


def kind_of(target: EvidenceTarget, path: Path) -> str | None:
    """What ``path`` is, ``"dir"``, ``"file"`` or ``"other"``; ``None`` only when it is not there.

    A path that cannot be examined at all (a permission, an I/O error) is ``E_EVIDENCE_UNREADABLE``: it is not "absent",
    and ``Path.exists`` / ``is_dir`` / ``is_file`` would answer it as absent on some Pythons and raise it raw on others.
    """
    with unreadable_as_failure(target, fallback=path):
        try:
            mode = path.stat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            return None
    return "dir" if stat.S_ISDIR(mode) else "file" if stat.S_ISREG(mode) else "other"


def require_materialized(target: EvidenceTarget) -> None:
    """Refuse an artifact whose bytes are not there: pruned if it was extracted, missing if it was registered."""
    if kind_of(target, target.root) is not None:
        return
    if target.is_derived:
        raise ToolFailure(
            error_code="E_EVIDENCE_NOT_MATERIALIZED",
            message=f"the extracted files of {target.artifact_id!r} were pruned; extract them again to read them",
            details={
                "artifact_id": target.artifact_id,
                "source_artifact_id": target.derived_from.get("artifact_id") if target.derived_from else None,
                "required_operation": "start_extraction",
            },
        )
    raise ToolFailure(
        error_code="E_EVIDENCE_NOT_FOUND",
        message=f"the registered evidence of artifact {target.artifact_id!r} is not at its recorded location",
        details={"artifact_id": target.artifact_id},
    )


def _inside_artifact(target: EvidenceTarget, path: Path) -> str:
    """``path`` as the artifact spells it (``/`` separated, ``.`` for the artifact itself); never a path of this machine."""
    try:
        return Path(os.path.realpath(path)).relative_to(Path(os.path.realpath(target.root))).as_posix()
    except ValueError:
        return "."


def evidence_unreadable(target: EvidenceTarget, path: Path, reason: str) -> ToolFailure:
    """``E_EVIDENCE_UNREADABLE`` for a file that cannot be read or a directory that cannot be listed (ADR-0115).

    ``path`` is the artifact-relative path of what could not be read, and ``reason`` is what the OS said. The absolute
    path of the analysis host appears in neither the message nor ``details``.
    """
    return unreadable_failure(target.artifact_id, _inside_artifact(target, path), reason)


def unreadable_failure(artifact_id: str, relative: str, reason: str) -> ToolFailure:
    """``E_EVIDENCE_UNREADABLE`` from what is already known: the artifact, the artifact-relative path and the OS's reason."""
    return ToolFailure(
        error_code="E_EVIDENCE_UNREADABLE",
        message=f"{relative!r} of artifact {artifact_id!r} cannot be read ({reason}); evidence that cannot be read is not returned",
        details={"artifact_id": artifact_id, "path": relative, "reason": reason},
    )


@contextlib.contextmanager
def unreadable_as_failure(target: EvidenceTarget, *, fallback: Path | None = None) -> Iterator[None]:
    """Answer a read or a listing that the OS refuses as ``E_EVIDENCE_UNREADABLE`` instead of letting it become ``E_INTERNAL``.

    Whatever the OS names in the error is what is reported; ``fallback`` (default: the artifact itself) is for an error that
    names nothing. A full disk is left alone: it is not a property of the evidence. A ``ToolFailure`` passes through.
    """
    try:
        yield
    except UnreadableInputError as exc:
        raise evidence_unreadable(target, exc.path, exc.reason) from exc
    except ValueError as exc:
        if not str(exc).startswith("E_COLLECTION_UNSAFE_ENTRY"):
            raise
        raise evidence_unreadable(target, target.root, "the collection folder holds a link or a special file") from exc
    except (OSError, MemoryError) as exc:
        if (reason := out_of_memory_reason(exc)) is not None:
            # Not a property of the evidence: the host is short of memory (ADR-0186).
            raise memory_exhausted_failure(target.artifact_id, reason) from exc
        if not isinstance(exc, OSError) or is_disk_full(exc):
            raise
        named = Path(str(exc.filename)) if exc.filename else (fallback or target.root)
        raise evidence_unreadable(target, named, str(exc.strerror or exc)) from exc


def verify_integrity(target: EvidenceTarget, check: Callable[[], None] | None = None) -> str:
    """Recompute the artifact's whole hash and compare it with the recorded one (ADR-0002); returns the measured value.

    The check for a call that consumes the artifact as a whole, and the fallback of the per-file checks below. A
    mismatch carries both values: the measured one is the only trace of what the evidence became. A file that cannot be
    read, or a directory that cannot be listed, is ``E_EVIDENCE_UNREADABLE``, never a hash that leaves it out (ADR-0115).
    ``check`` is a caller's deadline, called for each entry and each chunk read; by default nothing is.
    """
    require_materialized(target)
    before = stamp_of(target.root) if kind_of(target, target.root) == "file" else None
    with unreadable_as_failure(target):
        actual = _sha256_for_path(target.root, check=check, artifact_type=target.artifact_type)
    _require_recorded_hash(target, actual)
    refresh_whole_file(target, before, actual)
    return actual


def registration_unchanged(target: EvidenceTarget) -> bool:
    """Whether ``case.yaml`` still says the same case (its ``creation_operation_id``) registers the artifact under the hash this call verified against.

    Read again, now (ADR-0253). Any failure to establish it is ``False``: the refresh that asks is optional, and a manifest that cannot be read
    now must not turn the evidence verification that succeeded into a failure.
    """
    try:
        mapping = _read_mapping(target.case_dir.parent, target.case_id) or {}
    except (ToolFailure, OSError, ValueError):
        return False
    if target.case_identity is not None and (str(mapping.get("creation_operation_id") or "") != target.case_identity):
        return False
    hosts = mapping.get("hosts")
    host = (
        next((item for item in hosts if isinstance(item, dict) and item.get("host_id") == target.host_id), None) if isinstance(hosts, list) else None
    )
    entries = host.get("artifacts") if isinstance(host, dict) else None
    entry = (
        next((item for item in entries if isinstance(item, dict) and item.get("artifact_id") == target.artifact_id), None)
        if isinstance(entries, list)
        else None
    )
    return isinstance(entry, dict) and entry.get("sha256") == target.expected_sha256


def refresh_whole_file(target: EvidenceTarget, before: FileStamp | None, actual: str) -> None:
    """Refresh the ``verified`` record of a stand-alone file artifact whose whole hash was just read and matched the registered one (ADR-0253).

    ``before`` is the file's stamp from before the read. Only an existing trusted table of the file is refreshed (a large file's ``fold: file``
    table, whose one entry is the file's own name); no table is made from here, and a stamp that is not the same after the read refreshes nothing.
    """
    refresh_verification(
        target.case_dir,
        target.host_id,
        target.artifact_id,
        recorded_sha256=target.expected_sha256,
        key=target.root.name,
        path=target.root,
        before=before,
        actual=actual,
        still_registered=lambda: registration_unchanged(target),
    )


def refresh_table_file(target: EvidenceTarget, relative: str, file: Path, before: FileStamp | None, actual: str) -> None:
    """Refresh the ``verified`` record of ``file`` (``relative`` to the directory artifact) after it was read whole and matched its table entry (ADR-0253)."""
    refresh_verification(
        target.case_dir,
        target.host_id,
        target.artifact_id,
        recorded_sha256=target.expected_sha256,
        key=relative,
        path=file,
        before=before,
        actual=actual,
        still_registered=lambda: registration_unchanged(target),
    )


def _require_recorded_hash(target: EvidenceTarget, actual: str) -> None:
    if actual != target.expected_sha256:
        raise ToolFailure(
            error_code="E_INPUT_HASH_MISMATCH",
            message=f"artifact {target.artifact_id!r} no longer matches the hash recorded for it",
            details={"artifact_id": target.artifact_id, "expected_sha256": target.expected_sha256, "actual_sha256": actual},
        )


def trusted_table(target: EvidenceTarget, check: Callable[[], None] | None = None) -> IntegrityTable | None:
    """The artifact's integrity table when it can stand in for hashing the whole artifact (ADR-0041), else ``None``.

    Three things must hold, and none of them reads a file's bytes: the table's entries fold to the hash ``case.yaml``
    recorded (so the table is the one that was recorded, unedited), and the artifact's entries -- names and kinds --
    are exactly the table's (so no file was added or removed). The caller then only has to hash the files it uses.
    ``None`` -- no table, an unreadable one, one that does not add up, or an artifact that is, or is reached through, a link -- sends the
    caller back to the whole artifact. A link is a name whose bytes can change without any entry of the table changing,
    and a name used to reach a file is not always the name the table holds, so the table is not used where one exists.
    """
    if kind_of(target, target.root) != "dir":
        return None
    with unreadable_as_failure(target):
        if contains_link(target.root, check):
            return None
    table = load_integrity_table(target.case_dir, target.host_id, target.artifact_id)
    if table is None or table.artifact_sha256 != target.expected_sha256 or not table.adds_up():
        return None
    # The names and kinds have to be listed completely: a directory that cannot be listed would otherwise drop out of the
    # inventory and leave it looking unchanged (an empty one), or hide what was added beneath it (ADR-0115).
    with unreadable_as_failure(target):
        listing = list_tree(target.root, strict=True, check=check)
    if [(entry.path, entry.kind) for entry in table.entries] != listing:
        return None
    return table


def relative_to_artifact(target: EvidenceTarget, file: Path) -> str:
    """``file``'s path inside the artifact, as the table spells it."""
    return Path(os.path.realpath(file)).relative_to(Path(os.path.realpath(target.root))).as_posix()


def file_mismatch(artifact_id: str, relative: str, *, expected: str | None, actual: str) -> ToolFailure:
    """The failure for one file that differs from its table entry (or is not in the table at all)."""
    return ToolFailure(
        error_code="E_INPUT_HASH_MISMATCH",
        message=f"file {relative!r} of artifact {artifact_id!r} no longer matches the hash recorded for it",
        details={"artifact_id": artifact_id, "path": relative, "expected_sha256": expected, "actual_sha256": actual},
    )


def reused_whole_hash(target: EvidenceTarget) -> str | None:
    """The recorded hash of a stand-alone file artifact when a verification of at most 24 hours ago still covers it, else ``None`` (ADR-0249).

    Only a single-file artifact has such a record (a ``fold: file`` table, bound to the file's own name); a directory's files are asked of
    :func:`trusted_table`. Nothing is read from the file, and nothing is written.
    """
    if kind_of(target, target.root) != "file":
        return None
    table = load_trusted_table(target.case_dir, target.host_id, target.artifact_id, target.expected_sha256, frozenset({"file"}))
    reused = table.reuse()(target.root.name, target.root) if table is not None else None
    return None if reused is None else reused.sha256


def verify_files(target: EvidenceTarget, files: list[Path], check: Callable[[], None] | None = None) -> dict[Path, str]:
    """Check only ``files`` against the recorded evidence (ADR-0041); returns each file's measured hash.

    With a trusted table that is one hash per file, or none for a large file that a verification of at most 24 hours ago still covers
    (a large file that was read whole and matched has its record refreshed, ADR-0253). Without a trusted table it is the whole artifact, as before, and the files'
    hashes are then measured too. Like :func:`verify_integrity` this runs before anything of the file is returned.
    ``check`` is a caller's deadline or stop request, called for each entry and each chunk read; by default nothing is.
    """
    require_materialized(target)
    table = trusted_table(target, check)
    if table is None and (whole_reused := reused_whole_hash(target)) is not None:
        if check:
            check()
        return {file: whole_reused for file in files if file == target.root or Path(os.path.realpath(file)) == Path(os.path.realpath(target.root))}
    if table is None:
        # The whole artifact is read once: the walk that makes its hash also gives each file's, so a file it covers is not read again.
        before = stamp_of(target.root) if kind_of(target, target.root) == "file" else None
        with unreadable_as_failure(target):
            whole, measured = sha256_and_files_for_path(target.root, check=check, artifact_type=target.artifact_type)
        _require_recorded_hash(target, whole)
        refresh_whole_file(target, before, whole)
        with unreadable_as_failure(target):
            return {file: _measured_hash(target, file, whole, measured, check) for file in files}
    recorded = table.files
    reuse = table.reuse()
    hashes: dict[Path, str] = {}
    for file in files:
        relative = relative_to_artifact(target, file)
        # A large file whose whole hash was checked less than 24 hours ago and whose attributes are unchanged is not read again; one that is read
        # whole and matches its entry has the record refreshed, so the next 24 hours reuse it (ADR-0249, ADR-0253).
        reused = reuse(relative, file)
        if reused is not None:
            if check:
                check()  # the caller's deadline and stop request are kept for a file that is not read, as for one that is
            hashes[file] = reused.sha256 or ""
            continue
        before = stamp_of(file)
        with unreadable_as_failure(target, fallback=file):
            actual = sha256_of_file(file, check)
        if recorded.get(relative) != actual:
            raise file_mismatch(target.artifact_id, relative, expected=recorded.get(relative), actual=actual)
        refresh_table_file(target, relative, file, before, actual)
        hashes[file] = actual
    return hashes


def _measured_hash(target: EvidenceTarget, file: Path, whole: str, measured: dict[str, str], check: Callable[[], None] | None) -> str:
    """``file``'s hash from the walk of the whole artifact, or by reading it when the walk did not name it (a file reached through a link)."""
    if file == target.root or Path(os.path.realpath(file)) == Path(os.path.realpath(target.root)):
        return whole  # the artifact is this one file (reached by its own name or through a link): the walk measured it
    try:
        relative = relative_to_artifact(target, file)
    except ValueError:
        return sha256_of_file(file, check)
    return measured[relative] if relative in measured else sha256_of_file(file, check)


def check_relative_path(path: str, *, field: str = "path") -> list[str]:
    """Validate an artifact-relative path and return its segments (empty for the artifact itself).

    ``/`` is the only separator, so a backslash is not accepted as one. An absolute path, a drive letter, a ``..``
    segment, a NUL or (on Windows) a ``:`` is refused; ``.`` and empty segments are dropped.
    """
    reason = None
    if "\x00" in path:
        reason = "contains a NUL"
    elif "\\" in path:
        reason = "uses a backslash; the separator is '/'"
    elif path.startswith("/") or _DRIVE_LETTER.match(path):
        reason = "is absolute"
    elif ".." in PurePosixPath(path).parts:
        reason = "contains '..'"
    elif _REFUSE_STREAM_SEPARATOR and ":" in path:
        reason = "contains ':' (a named stream is not part of the registered artifact)"
    if reason is not None:
        raise ToolFailure(
            error_code="E_EVIDENCE_PATH_INVALID",
            message=f"the path {reason}; give a path relative to the artifact, separated by '/'",
            details={"field": field},
        )
    return [segment for segment in path.split("/") if segment not in {"", "."}]


def resolve_inside(target: EvidenceTarget, segments: list[str]) -> Path:
    """The real path of ``segments`` under the artifact, links followed, refused when it ends outside the artifact."""
    root = Path(os.path.realpath(target.root))
    resolved = Path(os.path.realpath(root.joinpath(*segments)))
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ToolFailure(
            error_code="E_EVIDENCE_PATH_INVALID",
            message="the path leads out of the artifact",
            details={"field": "path"},
        ) from exc
    if not _present(target, resolved):
        details: dict[str, Any] = {"artifact_id": target.artifact_id, "path": "/".join(segments)}
        if found_in := _also_registered_at(target, segments):
            details["found_in"] = found_in
        raise ToolFailure(
            error_code="E_EVIDENCE_NOT_FOUND",
            message="no such file or directory in the artifact; call list_evidence_files"
            + ("; the same path exists in the artifacts of details.found_in" if found_in else ""),
            details=details,
        )
    return resolved


def _also_registered_at(target: EvidenceTarget, segments: list[str]) -> list[str]:
    """The other artifacts of this host that hold exactly ``segments``, in registration order; empty when there is none.

    Only for the answer to a path that is not there (ADR-0269): a caller that named the right path under the wrong
    artifact is shown where it is, and nothing is read or substituted. The match is the same relative path, spelled the
    same (each component is an entry's own name, whatever the file system's rule for case), existing under the artifact's
    own root (a link that leaves it does not count); no name is guessed from another.

    Nothing here may turn the original ``E_EVIDENCE_NOT_FOUND`` into another failure. The manifest is read again, so it is
    checked like any raw read (``registration_unchanged``): a manifest that cannot be read, a case made again under the name
    since the target was opened, a container of the wrong type, and a row without a valid ``artifact_id`` give no candidate.
    """
    if not segments:
        return []
    cases_dir = target.case_dir.parent
    try:
        mapping = _read_mapping(cases_dir, target.case_id) or {}
    except (ToolFailure, OSError, ValueError):
        return []
    if target.case_identity is not None and str(mapping.get("creation_operation_id") or "") != target.case_identity:
        return []
    hosts = mapping.get("hosts")
    host = (
        next((item for item in hosts if isinstance(item, dict) and item.get("host_id") == target.host_id), None) if isinstance(hosts, list) else None
    )
    entries = host.get("artifacts") if isinstance(host, dict) else None
    found: list[str] = []
    for entry in entries if isinstance(entries, list) else []:
        artifact_id = entry.get("artifact_id") if isinstance(entry, dict) else None
        if not isinstance(artifact_id, str) or artifact_id == target.artifact_id:
            continue
        try:
            require_artifact_id(artifact_id)
        except (ValueError, TypeError):
            continue
        if _holds_exactly(entry, segments, case_dir=target.case_dir, cases_dir=cases_dir):
            found.append(artifact_id)
    return found


def _holds_exactly(entry: dict[str, Any], segments: list[str], *, case_dir: Path, cases_dir: Path) -> bool:
    """Whether the registered artifact ``entry`` has ``segments`` under its own root; an artifact that cannot be examined holds nothing."""
    metadata = entry.get("metadata")
    try:
        root = _artifact_root(entry, metadata if isinstance(metadata, dict) else {}, case_dir=case_dir, cases_dir=cases_dir)
        real_root = Path(os.path.realpath(root))
        resolved = Path(os.path.realpath(root.joinpath(*segments)))
        resolved.relative_to(real_root)
        resolved.stat()  # a link that points nowhere holds nothing
        return _spelled_exactly(root, segments)
    except (ToolFailure, ValueError, TypeError, OSError):
        return False


def _spelled_exactly(root: Path, segments: list[str]) -> bool:
    """Whether each of ``segments`` is the name of an entry of the directory before it, compared as written.

    A file system that ignores case (Windows, the default on macOS) finds ``D/X`` for ``d/x``; this does not. The names are
    read from the directory itself, so a name that is a link is the entry's name and what it points to is the closure check's.
    """
    current = root
    for segment in segments:
        try:
            with os.scandir(current) as entries:
                if not any(entry.name == segment for entry in entries):
                    return False
        except OSError:  # not a directory, or not listable: nothing is shown for what cannot be examined
            return False
        current = current / segment
    return True


def _present(target: EvidenceTarget, resolved: Path) -> bool:
    """Whether ``resolved`` exists. A path under a directory that cannot be listed is not "absent": it is unreadable (ADR-0115)."""
    try:
        resolved.stat()
    except (FileNotFoundError, NotADirectoryError) as exc:
        refused = unlistable_ancestor(target, resolved)
        if refused is None:
            return False
        raise evidence_unreadable(target, refused[0], refused[1]) from exc
    except MemoryError as exc:
        raise memory_exhausted_failure(target.artifact_id, "out of memory") from exc
    except OSError as exc:
        if (reason := out_of_memory_reason(exc)) is not None:
            raise memory_exhausted_failure(target.artifact_id, reason) from exc
        if exc.errno in {errno.ENAMETOOLONG, errno.ELOOP}:
            # A name the file system cannot hold (too long, or a loop of links) names nothing in the artifact.
            return False
        refused = unlistable_ancestor(target, resolved)
        raise evidence_unreadable(target, refused[0] if refused else resolved, refused[1] if refused else str(exc.strerror or exc)) from exc
    return True


def unlistable_ancestor(target: EvidenceTarget, resolved: Path) -> tuple[Path, str] | None:
    """The first directory above ``resolved``, from the artifact down, that exists and cannot be listed, with the OS's reason."""
    root = Path(os.path.realpath(target.root))
    parts = resolved.relative_to(root).parts
    for depth in range(len(parts)):
        directory = root.joinpath(*parts[:depth])
        try:
            with os.scandir(directory):
                pass
        except (FileNotFoundError, NotADirectoryError):
            return None
        except (OSError, MemoryError) as exc:
            if (reason := out_of_memory_reason(exc)) is not None:
                # Not a directory that cannot be listed: the host has no memory to ask with (ADR-0186).
                raise memory_exhausted_failure(target.artifact_id, reason) from exc
            if not isinstance(exc, OSError):
                raise
            return directory, str(exc.strerror or exc)
    return None


def classify_file(path: Path, size: int) -> Classification:
    with path.open("rb") as handle:
        return classify(handle.read(SAMPLE_BYTES), size)


def host_artifact_ids(context: McpContext, *, case_id: str, host_id: str) -> list[str]:
    """The registered artifacts of a host, ascending by id (the scope of a host-wide search)."""
    if existing_case_dir(context.cases_dir, case_id) is None:
        raise ToolFailure(
            error_code="E_QUERY_CASE_NOT_FOUND",
            message=f"case {case_id!r} does not exist; call list_cases for the registered cases",
            details={"case_id": case_id},
        )
    mapping = _read_mapping(context.cases_dir, case_id) or {}
    host = next((item for item in mapping.get("hosts") or [] if isinstance(item, dict) and item.get("host_id") == host_id), None)
    if host is None:
        raise ToolFailure(
            error_code="E_INPUT_NOT_FOUND",
            message=f"host {host_id!r} is not registered in case {case_id!r}; call list_hosts",
            details={"field": "host_id", "case_id": case_id},
        )
    return sorted(str(item["artifact_id"]) for item in host.get("artifacts") or [] if isinstance(item, dict) and "artifact_id" in item)


def derived_artifact_ids(context: McpContext, *, case_id: str, host_id: str, source_artifact_id: str) -> list[str]:
    """The artifacts ``case.yaml`` records as derived from ``source_artifact_id``, ascending; none of them is opened."""
    mapping = _read_mapping(context.cases_dir, case_id) or {}
    derived = []
    for host in mapping.get("hosts") or []:
        if not isinstance(host, dict) or host.get("host_id") != host_id:
            continue
        for item in host.get("artifacts") or []:
            metadata = item.get("metadata") if isinstance(item, dict) else None
            origin = metadata.get("derived_from") if isinstance(metadata, dict) else None
            if isinstance(origin, dict) and origin.get("artifact_id") == source_artifact_id and "artifact_id" in item:
                derived.append(str(item["artifact_id"]))
    return sorted(derived)


def check_glob(glob: str) -> None:
    """Validate a glob: the path convention, and that ``pathlib`` can read it as a pattern."""
    check_relative_path(glob, field="glob")
    try:
        list(Path("/nonexistent-atoami-root").glob(glob))
    except (ValueError, NotImplementedError, OSError) as exc:
        raise ToolFailure(error_code="E_EVIDENCE_PATH_INVALID", message="the glob is not a valid pattern", details={"field": "glob"}) from exc
