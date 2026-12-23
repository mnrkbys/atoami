# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Building ``<host_id>/_host_values.json`` from the host's SOFTWARE hives (docs/design/07-job-scheduler.md「ホスト共通の値の構築」).

The values the analysis of one artifact reads out of another artifact -- the SOFTWARE hive -- are collected here before
any task runs, because a runner reads only its own artifact and the task list stays unordered (ADR-0075). The groups,
their keys and their naming rule are docs/design/10-normalized-schema.md「ホスト共通の値による名前」; the file's shape
is docs/design/09-result-store.md「`_host_values.json`」. The Scheduler calls this at the start of every run
(``run`` and ``reanalyze``) and passes a runner only the groups it declares; a runner never reads this file.

A SOFTWARE hive is recognised by its content -- a root holding ``Microsoft\\Windows NT\\CurrentVersion`` -- not by its
file name, because collection kits rename files. The hives are read in-process with yarp and their transaction logs are
applied in memory; evidence is never written.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import struct
from dataclasses import dataclass, field
from datetime import UTC
from pathlib import Path
from typing import TYPE_CHECKING, Any

from yarp import Registry, RegistryFile

from atoami.atomic_io import atomic_write_json, utc_now_z
from atoami.core import yarp_key_names  # noqa: F401 -- yarp's key names without its recursion (ADR-0241)
from atoami.core.case import HOST_VALUES_FILE_NAME
from atoami.runners.registry.clsid_names import (
    clsid_name,
    guid_name,
    is_folder_name,
    string_value,
    subkey,
)
from atoami.runners.registry.hive_state import HIVE_SIGNATURE, display_name, transaction_logs, uses_logs

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from datetime import datetime

    from yarp.Registry import RegistryKey, RegistryValue

#: The file's name under the host's directory (design 09「`_host_values.json`」).

#: Every group the file holds, even where the host has no SOFTWARE hive (design 09「groups」).
GROUP_NAMES = ("srum_extensions", "wlan_profiles", "known_folders", "shell_folders")

#: What makes a hive a SOFTWARE hive: this key under its root, whatever the file is named (design 07「SOFTWAREハイブの見分け方」).
SOFTWARE_MARKER_KEY = "Microsoft\\Windows NT\\CurrentVersion"

SRUM_EXTENSIONS_KEY = "Microsoft\\Windows NT\\CurrentVersion\\SRUM\\Extensions"
WLAN_INTERFACES_KEY = "Microsoft\\WlanSvc\\Interfaces"
FOLDER_DESCRIPTIONS_KEY = "Microsoft\\Windows\\CurrentVersion\\Explorer\\FolderDescriptions"
CLSID_KEY = "Classes\\CLSID"

#: The old single log and the two of the new format, as ``ShellBagRunner`` looks them up.
_LOG_SUFFIXES = (".LOG", ".LOG1", ".LOG2")
_LOG_NAME_SUFFIXES = tuple(suffix.lower() for suffix in _LOG_SUFFIXES)

#: A ``Channel Hints`` value: a 32-bit little-endian length, then a 32-byte SSID area (design 10「グループ」).
_CHANNEL_HINTS_MIN_SIZE = 36
_CHANNEL_HINTS_AREA = 32

_ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

_HIVE_ERRORS = (RegistryFile.RegistryException, OSError, ValueError, OverflowError, struct.error)

#: One key read out of one SOFTWARE hive: the group key, the value, and where this copy was read.
_Occurrence = tuple[str, dict[str, str | None], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class RegistryArtifactInput:
    """One ``registry_dir`` or ``registry_hive`` artifact the host holds.

    ``materialized`` is False for a derived artifact whose entity ``prune-extracted`` deleted: its definition stays in
    the manifest, but there is nothing to read (design 15 15.9節).
    """

    artifact_id: str
    path: Path
    materialized: bool = True


#: Per group, the occurrences of each entry key: the value found and where it was found.
_GroupOccurrences = dict[str, dict[str, list[tuple[dict[str, str | None], dict[str, Any]]]]]


@dataclass(slots=True)
class _HiveRead:
    """What reading one candidate hive gave: its status for ``sources[]`` and the occurrences it contributed."""

    status: str  # read | log_recovery_failed | unreadable | not_software
    reason: str | None
    occurrences: _GroupOccurrences = field(default_factory=dict)


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.replace(tzinfo=UTC).strftime(_ISO_FORMAT)


def _walk_key(root: RegistryKey | None, path: str) -> RegistryKey | None:
    """The yarp key at a hive-relative path, or ``None`` (yarp's own search starts at the root, which is never named)."""
    key = root
    for part in path.split("\\"):
        key = subkey(key, part)
    return key


def _source(key: RegistryKey, artifact_id: str, source_file: str, value_name: str) -> dict[str, Any]:
    """One provenance entry: where in which artifact the value was read (design 09「entries」)."""
    return {
        "artifact_id": artifact_id,
        "source_file": source_file,
        "key_path": key.path(show_root=False),
        "value_name": value_name,
        "last_written": _iso(key.last_written_timestamp()),
    }


def _collect_srum_extensions(root: RegistryKey, artifact_id: str, source_file: str) -> list[_Occurrence]:
    """Provider GUID to name and ``DllName``; a key with neither is no entry (design 10「グループ」)."""
    entries: list[_Occurrence] = []
    extensions = _walk_key(root, SRUM_EXTENSIONS_KEY)
    if extensions is None:
        return entries
    for provider in extensions.subkeys():
        key = guid_name(provider.name())
        if key is None:
            continue
        name = string_value(provider.value(""))
        dll_name = string_value(provider.value("DllName"))
        if name is None and dll_name is None:
            continue
        entries.append((key, {"name": name, "dll_name": dll_name}, _source(provider, artifact_id, source_file, "")))
    return entries


def _collect_wlan_profiles(root: RegistryKey, artifact_id: str, source_file: str) -> list[_Occurrence]:
    """``ProfileIndex`` to SSID and the two key GUIDs; a mis-shaped profile is no entry (design 10「グループ」)."""
    entries: list[_Occurrence] = []
    interfaces = _walk_key(root, WLAN_INTERFACES_KEY)
    if interfaces is None:
        return entries
    for interface in interfaces.subkeys():
        profiles = subkey(interface, "Profiles")
        if profiles is None:
            continue
        interface_guid = interface.name().lower()
        for profile in profiles.subkeys():
            index = _profile_index(profile)
            metadata = subkey(profile, "MetaData")
            hints = None if metadata is None else _binary_value(metadata.value("Channel Hints"))
            if index is None or hints is None:
                continue
            ssid = _decode_ssid(hints)
            if ssid is None:
                continue
            value = {"ssid": ssid, "interface_guid": interface_guid, "profile_guid": profile.name().lower()}
            entries.append((index, value, _source(metadata, artifact_id, source_file, "Channel Hints")))
    return entries


def _profile_index(profile: RegistryKey) -> str | None:
    """The key a wlan profile is stored under: its ``ProfileIndex`` as a decimal string, without leading zeros."""
    value = profile.value("ProfileIndex")
    data = None if value is None else value.data()
    if isinstance(data, int):
        return str(data)
    text = string_value(value)
    return str(int(text.strip())) if text is not None and text.strip().isdigit() else None


def _binary_value(value: RegistryValue | None) -> bytes | None:
    data = None if value is None else value.data()
    return data if isinstance(data, bytes) else None


def _decode_ssid(hints: bytes) -> str | None:
    """The SSID inside ``Channel Hints``: text when it is valid UTF-8, lowercase hex when it is not."""
    if len(hints) < _CHANNEL_HINTS_MIN_SIZE:
        return None
    (length,) = struct.unpack_from("<I", hints, 0)
    if length > _CHANNEL_HINTS_AREA:
        return None
    ssid = hints[4 : 4 + length]
    try:
        return ssid.decode("utf-8")
    except UnicodeDecodeError:
        return ssid.hex()


def _collect_known_folders(root: RegistryKey, artifact_id: str, source_file: str) -> list[_Occurrence]:
    """Known folder GUID to ``Name``; a name-less string is no entry (design 10「グループ」)."""
    entries: list[_Occurrence] = []
    descriptions = _walk_key(root, FOLDER_DESCRIPTIONS_KEY)
    if descriptions is None:
        return entries
    for description in descriptions.subkeys():
        key = guid_name(description.name())
        name = string_value(description.value("Name"))
        if key is None or name is None or not is_folder_name(name):
            continue
        entries.append((key, {"name": name}, _source(description, artifact_id, source_file, "Name")))
    return entries


def _collect_shell_folders(root: RegistryKey, artifact_id: str, source_file: str) -> list[_Occurrence]:
    """CLSID to the naming rule's result; a CLSID the rule leaves nameless is no entry (design 10「グループ」)."""
    entries: list[_Occurrence] = []
    clsids = _walk_key(root, CLSID_KEY)
    if clsids is None:
        return entries
    for clsid in clsids.subkeys():
        key = guid_name(clsid.name())
        if key is None:
            continue
        named = clsid_name(clsid, root)
        if named is None:
            continue
        entries.append((key, {"name": named.name}, _source(named.key, artifact_id, source_file, named.value_name)))
    return entries


def _read_software_hive(hive_path: Path, logs: dict[str, Path], artifact_id: str, source_file: str) -> _HiveRead:
    """Read one candidate hive and take its group occurrences; the status says what became of it.

    A hive whose logs could not be applied is read as it is; a hive that cannot be opened or breaks halfway gives up
    its values (design 07「読めないハイブ」), and a hive without the SOFTWARE marker is not read at all.
    """
    status, reason = "read", None
    try:
        data = hive_path.read_bytes()
        registry = Registry.RegistryHive(io.BytesIO(data))
    except _HIVE_ERRORS as exc:
        return _HiveRead("unreadable", f"the file could not be opened as a hive: {exc}")
    if logs:
        try:
            registry.recover_auto(
                *(
                    io.BytesIO(logs[f"{hive_path.name}{suffix}"].read_bytes()) if f"{hive_path.name}{suffix}" in logs else None
                    for suffix in _LOG_SUFFIXES
                )
            )
        except (RegistryFile.RegistryException, OSError) as exc:
            status, reason = "log_recovery_failed", f"the transaction logs could not be applied: {exc}"
            try:
                registry = Registry.RegistryHive(io.BytesIO(data))
            except (RegistryFile.RegistryException, OSError) as retry_exc:
                return _HiveRead("unreadable", f"the file could not be opened as a hive after its logs failed: {retry_exc}")
    try:
        root = registry.root_key()
        if _walk_key(root, SOFTWARE_MARKER_KEY) is None:
            return _HiveRead("not_software", None)
        occurrences: _GroupOccurrences = {
            "srum_extensions": {},
            "wlan_profiles": {},
            "known_folders": {},
            "shell_folders": {},
        }
        for group, found in (
            ("srum_extensions", _collect_srum_extensions(root, artifact_id, source_file)),
            ("wlan_profiles", _collect_wlan_profiles(root, artifact_id, source_file)),
            ("known_folders", _collect_known_folders(root, artifact_id, source_file)),
            ("shell_folders", _collect_shell_folders(root, artifact_id, source_file)),
        ):
            for entry_key, value, source in found:
                occurrences[group].setdefault(entry_key, []).append((value, source))
    except _HIVE_ERRORS as exc:
        return _HiveRead("unreadable", f"the hive broke while it was being read: {exc}")
    return _HiveRead(status, reason, occurrences)


def _merge_occurrences(occurrences: dict[str, list[tuple[dict[str, str | None], dict[str, Any]]]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split one group's keys into ``entries`` and ``conflicts`` (design 10「出所が複数ある場合」).

    A key whose every source agrees becomes an entry carrying all of them; a key that disagrees joins none of them,
    and each competing value keeps the sources that held it.
    """
    entries: dict[str, Any] = {}
    conflicts: dict[str, Any] = {}
    for key, found in occurrences.items():
        by_value: dict[str, dict[str, Any]] = {}
        for value, source in found:
            group = by_value.setdefault(json.dumps(value, sort_keys=True, ensure_ascii=False), {"value": value, "sources": []})
            group["sources"].append(source)
        if len(by_value) == 1:
            agreed = next(iter(by_value.values()))
            entries[key] = {"value": agreed["value"], "sources": agreed["sources"]}
        else:
            conflicts[key] = list(by_value.values())
    return dict(sorted(entries.items())), dict(sorted(conflicts.items()))


def _group_digest(entries: dict[str, Any], conflicts: dict[str, Any]) -> str:
    """The group's SHA-256 over its entries' values and the conflicting keys, sources excluded (design 09「digest」).

    The conflicting keys belong to the digest because a key turning into -- or out of -- a conflict changes whether a
    runner records ``W_HOST_VALUE_CONFLICT`` (ADR-0075).
    """
    digest_input = {
        "entries": {key: entry["value"] for key, entry in entries.items()},
        "conflicts": sorted(conflicts),
    }
    canonical = json.dumps(digest_input, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_host_values(
    case_id: str,
    host_id: str,
    artifacts: Sequence[RegistryArtifactInput],
    *,
    built_at: str | None = None,
) -> dict[str, Any]:
    """Collect the host values of one host from its registry artifacts, as the content of ``_host_values.json``."""
    sources: list[dict[str, Any]] = []
    merged: _GroupOccurrences = {group: {} for group in GROUP_NAMES}
    for artifact in artifacts:
        if not artifact.materialized:
            # The status is the reason: the entity of a derived artifact is gone (prune-extracted), design 07「完全性」.
            sources.append({"artifact_id": artifact.artifact_id, "source_file": None, "status": "not_materialized", "reason": None})
            continue
        with_logs = uses_logs(artifact.path, None)
        for hive_path, discovery_error in _candidate_hives(artifact.path):
            if hive_path is None or discovery_error is not None:
                # Nothing was read, so there is no source file to name (design 09「sources」).
                sources.append({"artifact_id": artifact.artifact_id, "source_file": None, "status": "unreadable", "reason": discovery_error})
                continue
            read = _read_software_hive(
                hive_path,
                transaction_logs(hive_path, _LOG_SUFFIXES) if with_logs else {},
                artifact.artifact_id,
                display_name(hive_path, artifact.path),
            )
            if read.status == "not_software":
                continue
            if read.status == "unreadable":
                # Nothing was read, so the file is not named as a source (design 09「sources[]」: unread artifacts carry null).
                sources.append({"artifact_id": artifact.artifact_id, "source_file": None, "status": read.status, "reason": read.reason})
            else:
                sources.append(
                    {
                        "artifact_id": artifact.artifact_id,
                        "source_file": display_name(hive_path, artifact.path),
                        "status": read.status,
                        "reason": read.reason,
                    }
                )
            for group, found in read.occurrences.items():
                for entry_key, pairs in found.items():
                    merged[group].setdefault(entry_key, []).extend(pairs)
    groups: dict[str, Any] = {}
    for group in GROUP_NAMES:
        entries, conflicts = _merge_occurrences(merged[group])
        groups[group] = {"digest": _group_digest(entries, conflicts), "entries": entries, "conflicts": conflicts}
    return {
        "case_id": case_id,
        "host_id": host_id,
        "built_at": built_at or utc_now_z(),
        "sources": sources,
        "groups": groups,
    }


def _artifact_candidates(artifact_path: Path) -> tuple[list[Path], list[str]]:
    """The files one artifact holds, and one reason per part of it the file system would not let us see.

    ``Path.rglob`` hides a directory it cannot search; ``os.walk`` hands that error to its ``onerror`` callback
    instead, and the artifact's own ``stat`` lives inside the same boundary (design 07「読めないハイブ」).
    """
    reasons: list[str] = []
    try:
        kind = artifact_path.stat()
    except OSError as exc:
        return [], [f"the artifact could not be examined: {exc}"]
    if stat.S_ISREG(kind.st_mode):
        return [artifact_path], reasons
    if not stat.S_ISDIR(kind.st_mode):
        return [], reasons

    def lost_directory(exc: OSError) -> None:
        reasons.append(f"a directory of the artifact could not be searched for hives: {exc}")

    candidates = sorted(
        (Path(directory) / file_name for directory, _, names in os.walk(artifact_path, onerror=lost_directory) for file_name in names),
        key=str,
    )
    return candidates, reasons


def _candidate_hives(artifact_path: Path) -> Iterator[tuple[Path | None, str | None]]:
    """The hive files of one artifact, and one ``(None, reason)`` per part of it the file system would not let us see.

    Transaction logs are excluded (an old-format log carries the hive signature too), and so are non-regular entries
    that ``os.walk`` lists but no reader should block on. A candidate that cannot be examined is recorded, never
    skipped quietly: a candidate never looked at is not a candidate looked at and found without SOFTWARE.
    """
    candidates, reasons = _artifact_candidates(artifact_path)
    for candidate in candidates:
        if candidate.name.lower().endswith(_LOG_NAME_SUFFIXES):
            continue
        try:
            if not stat.S_ISREG(candidate.stat().st_mode):
                continue
        except OSError as exc:
            yield None, f"the candidate could not be examined to tell whether it is a hive: {exc}"
            continue
        try:
            with candidate.open("rb") as handle:
                signature = handle.read(len(HIVE_SIGNATURE))
        except OSError as exc:
            yield None, f"the file could not be opened to tell whether it is a hive: {exc}"
            continue
        if signature == HIVE_SIGNATURE:
            yield candidate, None
    yield from ((None, reason) for reason in reasons)


def write_host_values(case_dir: Path, content: dict[str, Any]) -> Path:
    """Write the file into the host's directory; it is rebuilt at every run and replaced atomically (ADR-0075)."""
    path = case_dir / content["host_id"] / HOST_VALUES_FILE_NAME
    atomic_write_json(path, content)
    return path


__all__ = [
    "CLSID_KEY",
    "FOLDER_DESCRIPTIONS_KEY",
    "GROUP_NAMES",
    "HOST_VALUES_FILE_NAME",
    "SOFTWARE_MARKER_KEY",
    "SRUM_EXTENSIONS_KEY",
    "WLAN_INTERFACES_KEY",
    "RegistryArtifactInput",
    "build_host_values",
    "write_host_values",
]
