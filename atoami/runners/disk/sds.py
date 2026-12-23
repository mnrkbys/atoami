# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``$Secure:$SDS`` reader and the runners built on it (ADR-0061).

``$SDS`` holds every security descriptor of the volume in 256 KiB (0x40000) blocks, each primary block
followed by its mirror. An entry is a 20-byte header (hash, security ID, its own position in the stream,
length) and a self-relative descriptor. The reader finds entries by scanning 16-byte boundaries for
headers that point at their own position, so it does not depend on ``$SII``/``$SDH``
(docs/design/10-normalized-schema.md 10.6「$SDSの読み取り」).
"""

from __future__ import annotations

import json
import struct
import uuid
from typing import TYPE_CHECKING, NamedTuple

from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.common import name_bits
from atoami.runners.disk.ntfs_files import find_ntfs_file, optional_file_missing_warning, require_ntfs_dir
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

W_SDS_DESCRIPTORS_UNREADABLE = "W_SDS_DESCRIPTORS_UNREADABLE"

_BLOCK_SIZE = 0x40000
_ALIGNMENT = 16
_ENTRY_HEADER = struct.Struct("<IIQI")
_ENTRY_HEADER_SIZE = 20
#: A descriptor is at least its 20-byte self-relative header.
_DESCRIPTOR_HEADER = struct.Struct("<BBHIIII")
_DESCRIPTOR_HEADER_SIZE = 20
_ACL_HEADER = struct.Struct("<BBHHH")
_ACL_HEADER_SIZE = 8
_ACE_HEADER = struct.Struct("<BBH")
_ACE_HEADER_SIZE = 4

_SE_DACL_PRESENT = 0x0004
_SE_SACL_PRESENT = 0x0010

#: ACE type -> name ([MS-DTYP] 2.4.4.1).
ACE_TYPE_NAMES = {
    0x00: "AccessAllowed",
    0x01: "AccessDenied",
    0x02: "SystemAudit",
    0x03: "SystemAlarm",
    0x04: "AccessAllowedCompound",
    0x05: "AccessAllowedObject",
    0x06: "AccessDeniedObject",
    0x07: "SystemAuditObject",
    0x08: "SystemAlarmObject",
    0x09: "AccessAllowedCallback",
    0x0A: "AccessDeniedCallback",
    0x0B: "AccessAllowedCallbackObject",
    0x0C: "AccessDeniedCallbackObject",
    0x0D: "SystemAuditCallback",
    0x0E: "SystemAlarmCallback",
    0x0F: "SystemAuditCallbackObject",
    0x10: "SystemAlarmCallbackObject",
    0x11: "SystemMandatoryLabel",
    0x12: "SystemResourceAttribute",
    0x13: "SystemScopedPolicyId",
    0x14: "SystemProcessTrustLabel",
    0x15: "SystemAccessFilter",
}
_ACE_MANDATORY_LABEL = 0x11
#: ACE types whose body is the access mask followed by the SID (plus, for some, trailing application data).
_BASIC_TYPES = frozenset({0x00, 0x01, 0x02, 0x03, 0x09, 0x0A, 0x0D, 0x0E, 0x11, 0x12, 0x13, 0x14, 0x15})
#: ACE types whose body is the mask, a flags word naming the GUIDs that follow, and the SID.
_OBJECT_TYPES = frozenset({0x05, 0x06, 0x07, 0x08, 0x0B, 0x0C, 0x0F, 0x10})
_OBJECT_TYPE_PRESENT = 0x1
_INHERITED_OBJECT_TYPE_PRESENT = 0x2

ACE_FLAG_NAMES = {
    0x01: "ObjectInherit",
    0x02: "ContainerInherit",
    0x04: "NoPropagateInherit",
    0x08: "InheritOnly",
    0x10: "Inherited",
    0x40: "SuccessfulAccess",
    0x80: "FailedAccess",
}
CONTROL_NAMES = {
    0x0001: "OwnerDefaulted",
    0x0002: "GroupDefaulted",
    0x0004: "DaclPresent",
    0x0008: "DaclDefaulted",
    0x0010: "SaclPresent",
    0x0020: "SaclDefaulted",
    0x0040: "DaclTrusted",
    0x0080: "ServerSecurity",
    0x0100: "DaclComputedInheritanceRequired",
    0x0200: "SaclComputedInheritanceRequired",
    0x0400: "DaclAutoInherited",
    0x0800: "SaclAutoInherited",
    0x1000: "DaclProtected",
    0x2000: "SaclProtected",
    0x4000: "RmControlValid",
    0x8000: "SelfRelative",
}
ACCESS_MASK_NAMES = {
    0x00000001: "ReadData",
    0x00000002: "WriteData",
    0x00000004: "AppendData",
    0x00000008: "ReadEa",
    0x00000010: "WriteEa",
    0x00000020: "Execute",
    0x00000040: "DeleteChild",
    0x00000080: "ReadAttributes",
    0x00000100: "WriteAttributes",
    0x00010000: "Delete",
    0x00020000: "ReadControl",
    0x00040000: "WriteDac",
    0x00080000: "WriteOwner",
    0x00100000: "Synchronize",
    0x01000000: "AccessSystemSecurity",
    0x02000000: "MaximumAllowed",
    0x10000000: "GenericAll",
    0x20000000: "GenericExecute",
    0x40000000: "GenericWrite",
    0x80000000: "GenericRead",
}
MANDATORY_LABEL_MASK_NAMES = {0x1: "NoWriteUp", 0x2: "NoReadUp", 0x4: "NoExecuteUp"}


def ace_type_name(ace_type: int) -> str:
    return ACE_TYPE_NAMES.get(ace_type, f"0x{ace_type:02X}")


def format_sid(raw: bytes | memoryview) -> str:
    """Render a binary SID as ``S-1-5-32-544`` ([MS-DTYP] 2.4.2.1)."""
    revision, count = raw[0], raw[1]
    authority = int.from_bytes(raw[2:8], "big")
    text = f"S-{revision}-{authority}" if authority < 1 << 32 else f"S-{revision}-0x{authority:012x}"
    return text + "".join(f"-{value}" for value in struct.unpack_from(f"<{count}I", raw, 8))


def descriptor_hash(descriptor: bytes | memoryview) -> int:
    """The hash stored in an entry header: each little-endian dword is added after a 3-bit left rotation of the sum."""
    total = 0
    for (word,) in struct.iter_unpack("<I", descriptor[: len(descriptor) // 4 * 4]):
        total = (((total << 3) | (total >> 29)) + word) & 0xFFFFFFFF
    return total


class Ace(NamedTuple):
    acl: str
    index: int  # type: ignore[assignment]  # the field is the ACE's own position; tuple.index is not used
    ace_type: int
    flags: int
    #: None for a type whose layout is not known.
    mask: int | None
    sid: str | None
    object_type: str | None
    inherited_object_type: str | None
    #: The bytes after the SID (callback conditions, resource attributes), or the whole body of an unknown layout.
    application_data: bytes


class Descriptor(NamedTuple):
    owner_sid: str | None
    group_sid: str | None
    control: int
    #: None when the descriptor has no such ACL; an empty tuple is an ACL without entries.
    dacl: tuple[Ace, ...] | None
    sacl: tuple[Ace, ...] | None


class SdsEntry(NamedTuple):
    security_id: int
    #: Position of the entry in the primary block.
    offset: int
    hash: int
    mirror: bool
    descriptor: Descriptor


def _sid_at(descriptor: bytes, offset: int, limit: int) -> tuple[str, int]:
    """Read the SID at ``offset`` and return it with its size; it must fit before ``limit``."""
    if offset + 8 > limit:
        msg = "SID header outside the descriptor"
        raise ValueError(msg)
    size = 8 + 4 * descriptor[offset + 1]
    if offset + size > limit:
        msg = "SID outside the descriptor"
        raise ValueError(msg)
    return format_sid(descriptor[offset : offset + size]), size


def _parse_ace(descriptor: bytes, acl: str, index: int, offset: int, limit: int) -> tuple[Ace, int]:
    if offset + _ACE_HEADER_SIZE > limit:
        msg = "ACE header outside the ACL"
        raise ValueError(msg)
    ace_type, flags, size = _ACE_HEADER.unpack_from(descriptor, offset)
    end = offset + size
    if size < _ACE_HEADER_SIZE or end > limit:
        msg = "ACE outside the ACL"
        raise ValueError(msg)
    body = offset + _ACE_HEADER_SIZE
    mask: int | None = None
    sid: str | None = None
    object_type: str | None = None
    inherited_object_type: str | None = None
    rest = body
    if ace_type in _BASIC_TYPES or ace_type in _OBJECT_TYPES:
        if body + 4 > end:
            msg = "ACE too short for an access mask"
            raise ValueError(msg)
        (mask,) = struct.unpack_from("<I", descriptor, body)
        rest = body + 4
        if ace_type in _OBJECT_TYPES:
            if rest + 4 > end:
                msg = "object ACE too short for its flags"
                raise ValueError(msg)
            (object_flags,) = struct.unpack_from("<I", descriptor, rest)
            rest += 4
            if object_flags & _OBJECT_TYPE_PRESENT:
                object_type = _guid_at(descriptor, rest, end)
                rest += 16
            if object_flags & _INHERITED_OBJECT_TYPE_PRESENT:
                inherited_object_type = _guid_at(descriptor, rest, end)
                rest += 16
        sid, sid_size = _sid_at(descriptor, rest, end)
        rest += sid_size
    return Ace(acl, index, ace_type, flags, mask, sid, object_type, inherited_object_type, bytes(descriptor[rest:end])), end


def _guid_at(descriptor: bytes, offset: int, limit: int) -> str:
    if offset + 16 > limit:
        msg = "object GUID outside the ACE"
        raise ValueError(msg)
    return str(uuid.UUID(bytes_le=bytes(descriptor[offset : offset + 16])))


def _parse_acl(descriptor: bytes, acl: str, offset: int) -> tuple[Ace, ...]:
    """Decode the ACL at ``offset``; its ACEs must lie inside the size its header declares."""
    if offset + _ACL_HEADER_SIZE > len(descriptor):
        msg = "ACL header outside the descriptor"
        raise ValueError(msg)
    _revision, _sbz1, size, count, _sbz2 = _ACL_HEADER.unpack_from(descriptor, offset)
    end = offset + size
    if size < _ACL_HEADER_SIZE or end > len(descriptor):
        msg = "ACL extent outside the descriptor"
        raise ValueError(msg)
    aces = []
    position = offset + _ACL_HEADER_SIZE
    for index in range(count):
        ace, position = _parse_ace(descriptor, acl, index, position, end)
        aces.append(ace)
    return tuple(aces)


def parse_descriptor(descriptor: bytes) -> Descriptor:
    """Decode a self-relative descriptor; ``ValueError`` when its version or any position does not fit."""
    if len(descriptor) < _DESCRIPTOR_HEADER_SIZE:
        msg = "descriptor shorter than its header"
        raise ValueError(msg)
    revision, _sbz1, control, owner, group, sacl, dacl = _DESCRIPTOR_HEADER.unpack_from(descriptor)
    if revision != 1:
        msg = f"unsupported descriptor revision {revision}"
        raise ValueError(msg)
    owner_sid = _sid_at(descriptor, owner, len(descriptor))[0] if owner else None
    group_sid = _sid_at(descriptor, group, len(descriptor))[0] if group else None
    dacl_aces = _parse_acl(descriptor, "DACL", dacl) if control & _SE_DACL_PRESENT and dacl else None
    sacl_aces = _parse_acl(descriptor, "SACL", sacl) if control & _SE_SACL_PRESENT and sacl else None
    return Descriptor(owner_sid, group_sid, control, dacl_aces, sacl_aces)


class _Copy(NamedTuple):
    """One copy of an entry, in the block it sits in."""

    mirror: bool
    block: bytes
    local: int
    hash: int
    security_id: int
    length: int


def _copies(block: bytes, block_start: int, *, mirror: bool) -> Iterator[tuple[int, _Copy]]:
    """The entries of one block as ``(position, copy)``.

    An entry is a 16-byte boundary whose header names the position it sits at (the primary position, for the mirror).
    It must hold a descriptor header, end inside the block and lie wholly in the file.
    """
    for local in range(0, len(block) - _ENTRY_HEADER_SIZE + 1, _ALIGNMENT):
        entry_hash, security_id, position, length = _ENTRY_HEADER.unpack_from(block, local)
        if length < _ENTRY_HEADER_SIZE + _DESCRIPTOR_HEADER_SIZE or local + length > len(block):
            continue
        if position == block_start + local:
            yield position, _Copy(mirror, block, local, entry_hash, security_id, length)


def _descriptor_of(block: bytes, local: int, length: int, expected_hash: int) -> Descriptor | None:
    """Decode the descriptor of the entry at ``local``; None when the hash or the structure does not hold."""
    descriptor = block[local + _ENTRY_HEADER_SIZE : local + length]
    if descriptor_hash(descriptor) != expected_hash:
        return None
    try:
        return parse_descriptor(descriptor)
    except (ValueError, struct.error):
        return None


class SdsReader:
    """Reads a collected ``$SDS`` one primary/mirror pair of blocks at a time.

    ``entries()`` yields the readable descriptors in position order, so memory stays at one pair of blocks whatever
    the size of the stream. Once it is exhausted ``unreadable`` counts the positions where neither copy could be read.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self.unreadable = 0

    def entries(self) -> Iterator[SdsEntry]:
        with self._path.open("rb") as handle:
            while pair := handle.read(2 * _BLOCK_SIZE):
                start = handle.tell() - len(pair)
                yield from self._pair(pair, start)

    def _pair(self, pair: bytes, start: int) -> Iterator[SdsEntry]:
        copies: dict[int, list[_Copy]] = {}
        for mirror, block in ((False, pair[:_BLOCK_SIZE]), (True, pair[_BLOCK_SIZE:])):
            for position, copy in _copies(block, start, mirror=mirror):
                copies.setdefault(position, []).append(copy)
        for position in sorted(copies):
            # The primary is preferred; the mirror is the fallback.
            for copy in sorted(copies[position], key=lambda found: found.mirror):
                descriptor = _descriptor_of(copy.block, copy.local, copy.length, copy.hash)
                if descriptor is not None:
                    yield SdsEntry(copy.security_id, position, copy.hash, copy.mirror, descriptor)
                    break
            else:
                self.unreadable += 1


def _types_of(aces: tuple[Ace, ...] | None) -> str | None:
    if not aces:
        return None
    return "|".join(ace_type_name(ace_type) for ace_type in sorted({ace.ace_type for ace in aces}))


def security_row(entry: SdsEntry, common: dict[str, object]) -> dict[str, object]:
    descriptor = entry.descriptor
    details: dict[str, object] = {"hash": f"{entry.hash:08x}", "offset": entry.offset}
    if entry.mirror:
        details["mirror"] = True
    return {
        **common,
        "security_id": entry.security_id,
        "owner_sid": descriptor.owner_sid,
        "group_sid": descriptor.group_sid,
        "control_flags": name_bits(descriptor.control, CONTROL_NAMES, 4),
        "dacl_ace_count": None if descriptor.dacl is None else len(descriptor.dacl),
        "dacl_ace_types": _types_of(descriptor.dacl),
        "sacl_ace_count": None if descriptor.sacl is None else len(descriptor.sacl),
        "sacl_ace_types": _types_of(descriptor.sacl),
        "details": json.dumps(details, separators=(",", ":")),
    }


def ace_rows(entry: SdsEntry, common: dict[str, object]) -> Iterator[dict[str, object]]:
    for aces in (entry.descriptor.dacl, entry.descriptor.sacl):
        for ace in aces or ():
            names = MANDATORY_LABEL_MASK_NAMES if ace.ace_type == _ACE_MANDATORY_LABEL else ACCESS_MASK_NAMES
            details: dict[str, object] = {}
            if ace.object_type is not None:
                details["object_type"] = ace.object_type
            if ace.inherited_object_type is not None:
                details["inherited_object_type"] = ace.inherited_object_type
            if ace.application_data:
                details["application_data"] = ace.application_data.hex()
            yield {
                **common,
                "security_id": entry.security_id,
                "acl": ace.acl,
                "ace_index": ace.index,
                "ace_type": ace_type_name(ace.ace_type),
                "ace_flags": name_bits(ace.flags, ACE_FLAG_NAMES, 2),
                "access_mask": ace.mask,
                "access_rights": None if ace.mask is None else name_bits(ace.mask, names, 8),
                "sid": ace.sid,
                "details": json.dumps(details, separators=(",", ":")),
            }


class _SdsRunner(BaseRunner):
    """Shared plumbing: each runner reads ``$SDS`` itself and writes its own capability."""

    supported_artifact_types = (ArtifactType.NTFS_METADATA_DIR,)

    def _rows(self, entries: Iterator[SdsEntry], common: dict[str, object]) -> Iterator[dict[str, object]]:
        raise NotImplementedError

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: $SDS is read directly (docs/design/10-normalized-schema.md 10.6).
        del tool_path
        require_ntfs_dir(artifact_path)
        sds_path = find_ntfs_file(artifact_path, "$SDS")
        if sds_path is None:
            context.warnings.append(optional_file_missing_warning("$SDS", artifact_path))
            return self._merge_and_export(context=context, incoming=[])

        common: dict[str, object] = {
            "_host_id": context.host_id,
            "_artifact_id": context.artifact_id,
            "_source": self.source_name,
            "action": None,
        }
        reader = SdsReader(sds_path)
        result = self._merge_and_export(context=context, incoming=self._rows(reader.entries(), common))
        if reader.unreadable:
            context.warnings.append(
                f"{W_SDS_DESCRIPTORS_UNREADABLE}: {reader.unreadable} descriptor(s) of $SDS could not be read in the primary or the mirror"
            )
        return result


class SdsDescriptorRunner(_SdsRunner):
    """Runner for the ``ntfs_security_descriptors`` capability: one row per security descriptor."""

    merge_operation = "sds descriptor merge"

    def _rows(self, entries: Iterator[SdsEntry], common: dict[str, object]) -> Iterator[dict[str, object]]:
        return (security_row(entry, common) for entry in entries)


class SdsAceRunner(_SdsRunner):
    """Runner for the ``ntfs_security_aces`` capability: one row per ACE."""

    merge_operation = "sds ace merge"

    def _rows(self, entries: Iterator[SdsEntry], common: dict[str, object]) -> Iterator[dict[str, object]]:
        for entry in entries:
            yield from ace_rows(entry, common)
