# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``$Boot`` (NTFS BIOS Parameter Block) parsing and the ``volume_info`` capability.

The BPB carries two things the other NTFS capabilities cannot derive on their own:

* the cluster geometry, which converts ``$LogFile``'s physical position within the
  ``$MFT`` into an MFT entry number (docs/design/10-normalized-schema.md 10.6)
* the volume serial, which tells a reader whether a LNK / Prefetch / jump list record
  refers to the volume that was actually collected

The structure is read directly rather than through MFTECmd. It is a handful of fixed
offsets in the first 0x60 bytes, and a runner that already drives another tool would
otherwise have to require a second one.
"""

from __future__ import annotations

import json
import struct
from typing import TYPE_CHECKING, NamedTuple

from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.disk.ntfs_files import find_ntfs_file, optional_file_missing_warning, require_ntfs_dir
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from pathlib import Path

BPB_LENGTH = 0x60

_OEM_ID = slice(0x03, 0x0B)
_BYTES_PER_SECTOR = 0x0B
_SECTORS_PER_CLUSTER = 0x0D
_RESERVED_SECTORS = 0x0E
_TOTAL_SECTORS = 0x28
_MFT_CLUSTER = 0x30
_MFT_MIRROR_CLUSTER = 0x38
_MFT_ENTRY_SIZE = 0x40
_INDEX_ENTRY_SIZE = 0x44
_VOLUME_SERIAL = 0x48
_ENTRY_POINT = slice(0x00, 0x03)
_SECTOR_SIGNATURE = slice(0x1FE, 0x200)

#: ``ClusterBlockOffset`` counts 512-byte units on every volume (docs/design/10-normalized-schema.md 10.6).
CLUSTER_BLOCK_UNIT = 512

#: ``mft_entry_source`` values (docs/design/10-normalized-schema.md 10.6).
SOURCE_BOOT_GEOMETRY = "boot_geometry"
SOURCE_UNRESOLVED = "unresolved"


class VolumeGeometry(NamedTuple):
    """The BPB fields, with the sizing rules already applied."""

    file_system: str
    bytes_per_sector: int
    sectors_per_cluster: int
    cluster_size: int
    mft_entry_size: int
    index_entry_size: int
    total_sectors: int
    reserved_sectors: int
    mft_cluster: int
    mft_mirror_cluster: int
    volume_serial: str
    volume_serial_32: str
    entry_point: str
    sector_signature: str

    @property
    def max_mft_entries(self) -> int:
        """Entries the volume could hold if it were nothing but ``$MFT``."""
        return self.total_sectors * self.bytes_per_sector // self.mft_entry_size

    def mft_entry_for(self, target_vcn: int | None, mft_cluster_index: int | None) -> int | None:
        """Convert a ``$LogFile`` position inside the ``$MFT`` to an entry number.

        ``mft_cluster_index`` is ``ClusterBlockOffset``: the offset within the cluster in
        512-byte units, whatever the sector size. It is *not* a record index: the observed
        values are 0/2/4/6 for a 1,024-byte MFT record, which become records 0-3 only after
        scaling by 512. A 4Kn volume keeps the 512-byte unit, so scaling by the sector size
        would be wrong there.

        Returns None when the position cannot be an ``$MFT`` offset at all. Not every
        log record targets the ``$MFT``, and ``TargetVCN`` is then a VCN inside some
        other file; the volume's own capacity is the bound that rejects those (measured:
        156 of 24,776 records, none of which carried a file name).
        """
        if target_vcn is None or mft_cluster_index is None or self.mft_entry_size <= 0:
            return None
        entry = (target_vcn * self.cluster_size + mft_cluster_index * CLUSTER_BLOCK_UNIT) // self.mft_entry_size
        return entry if entry <= self.max_mft_entries else None


def _sized(raw: int, cluster_size: int) -> int:
    """Resolve a BPB size field: positive is a cluster count, negative is 2^-n bytes."""
    return raw * cluster_size if raw > 0 else 1 << -raw


def parse_boot_sector(data: bytes) -> VolumeGeometry:
    """Parse the BPB out of a ``$Boot`` file."""
    if len(data) < BPB_LENGTH:
        msg = f"E_PARSE_FAILED: $Boot is {len(data)} bytes, need at least {BPB_LENGTH}"
        raise ValueError(msg)

    bytes_per_sector = struct.unpack_from("<H", data, _BYTES_PER_SECTOR)[0]
    sectors_per_cluster = data[_SECTORS_PER_CLUSTER]
    if bytes_per_sector <= 0 or sectors_per_cluster <= 0:
        msg = f"E_PARSE_FAILED: $Boot has an unusable geometry (bytes_per_sector={bytes_per_sector}, sectors_per_cluster={sectors_per_cluster})"
        raise ValueError(msg)

    cluster_size = bytes_per_sector * sectors_per_cluster
    serial = struct.unpack_from("<Q", data, _VOLUME_SERIAL)[0]
    signature = data[_SECTOR_SIGNATURE] if len(data) >= _SECTOR_SIGNATURE.stop else b""

    return VolumeGeometry(
        file_system=data[_OEM_ID].decode("ascii", errors="replace"),
        bytes_per_sector=bytes_per_sector,
        sectors_per_cluster=sectors_per_cluster,
        cluster_size=cluster_size,
        mft_entry_size=_sized(struct.unpack_from("<b", data, _MFT_ENTRY_SIZE)[0], cluster_size),
        index_entry_size=_sized(struct.unpack_from("<b", data, _INDEX_ENTRY_SIZE)[0], cluster_size),
        total_sectors=struct.unpack_from("<Q", data, _TOTAL_SECTORS)[0],
        reserved_sectors=struct.unpack_from("<H", data, _RESERVED_SECTORS)[0],
        mft_cluster=struct.unpack_from("<Q", data, _MFT_CLUSTER)[0],
        mft_mirror_cluster=struct.unpack_from("<Q", data, _MFT_MIRROR_CLUSTER)[0],
        volume_serial=f"0x{serial:X}",
        volume_serial_32=f"{serial & 0xFFFFFFFF:08X}",
        entry_point=" ".join(f"0x{byte:02X}" for byte in data[_ENTRY_POINT]),
        sector_signature=" ".join(f"{byte:02X}" for byte in signature),
    )


def read_boot_sector(artifact_path: Path) -> VolumeGeometry | None:
    """Return the geometry of the artifact's ``$Boot``, or None when it was not collected."""
    boot_path = find_ntfs_file(artifact_path, "$Boot")
    if boot_path is None:
        return None
    with boot_path.open("rb") as handle:
        return parse_boot_sector(handle.read(_SECTOR_SIGNATURE.stop))


class VolumeInfoRunner(BaseRunner):
    """Parses ``$Boot`` into the single-row ``volume_info`` reference table."""

    supported_artifact_types = (ArtifactType.NTFS_METADATA_DIR,)
    merge_operation = "volume_info merge"

    def build_volume_records(self, geometry: VolumeGeometry, context: RunContext) -> list[dict[str, object]]:
        """Build the one ``volume_info`` record describing this volume."""
        details = {
            "EntryPoint": geometry.entry_point,
            "SectorSignature": geometry.sector_signature,
            "ReservedSectors": geometry.reserved_sectors,
        }
        return [
            {
                "_host_id": context.host_id,
                "_artifact_id": context.artifact_id,
                "_source": self.source_name,
                "action": None,
                "file_system": geometry.file_system,
                "bytes_per_sector": geometry.bytes_per_sector,
                "sectors_per_cluster": geometry.sectors_per_cluster,
                "cluster_size": geometry.cluster_size,
                "mft_entry_size": geometry.mft_entry_size,
                "index_entry_size": geometry.index_entry_size,
                "total_sectors": geometry.total_sectors,
                "mft_cluster": geometry.mft_cluster,
                "mft_mirror_cluster": geometry.mft_mirror_cluster,
                "volume_serial": geometry.volume_serial,
                "volume_serial_32": geometry.volume_serial_32,
                "details": json.dumps(details, ensure_ascii=False, separators=(",", ":")),
            },
        ]

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: $Boot is read directly (see module docstring).
        del tool_path
        require_ntfs_dir(artifact_path)
        geometry = read_boot_sector(artifact_path)
        if geometry is None:
            context.warnings.append(optional_file_missing_warning("$Boot", artifact_path))
            return self._merge_and_export(context=context, incoming=[])
        return self._merge_and_export(context=context, incoming=self.build_volume_records(geometry, context))
