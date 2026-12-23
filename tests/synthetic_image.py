# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Build synthetic disk images for extract-stage tests.

Two layouts are produced, matching the two shapes the extract stage must handle:

* :func:`build_disk_image` - a GPT disk with EFI / MSR / data / recovery
  partitions, i.e. the normal Windows layout. Only the data partition carries a
  readable filesystem; the others exercise the "unsupported filesystem" path.
* :func:`build_volume_image` - an image of a single partition with no partition
  table, i.e. an image whose first byte is already filesystem content.

The filesystem payload is a tar archive. dissect detects it as a real filesystem,
so tests exercise the genuine container -> volume -> filesystem -> glob path
rather than a stub.
"""

from __future__ import annotations

import binascii
import io
import struct
import tarfile
import uuid

SECTOR = 512
ENTRY_COUNT = 128
ENTRY_SIZE = 128
ENTRY_SECTORS = (ENTRY_COUNT * ENTRY_SIZE) // SECTOR

EFI_SYSTEM = uuid.UUID("C12A7328-F81F-11D2-BA4B-00A0C93EC93B")
MSR = uuid.UUID("E3C9E316-0B5C-4DB8-817D-F92DF00215AE")
BASIC_DATA = uuid.UUID("EBD0A0A2-B9E5-4433-87C0-68B6B72699C7")
WIN_RE = uuid.UUID("DE94BBA4-06D1-4D40-A16A-BFD50179D6AC")

WINDOWS_VOLUME_FILES = {
    "Windows/System32/config/SYSTEM": b"SYSTEM-hive",
    # SYSTEM carries its transaction logs and SOFTWARE/SAM do not, so one image covers
    # both a replayable dirty hive and a hive whose logs are missing (15.4節).
    "Windows/System32/config/SYSTEM.LOG1": b"SYSTEM-log1",
    "Windows/System32/config/SYSTEM.LOG2": b"SYSTEM-log2",
    "Windows/System32/config/SOFTWARE": b"SOFTWARE-hive",
    "Windows/System32/config/SAM": b"SAM-hive",
    "Windows/System32/winevt/Logs/Security.evtx": b"security-events",
    "Windows/System32/winevt/Logs/System.evtx": b"system-events",
    "Windows/Prefetch/NOTEPAD.EXE-1234ABCD.pf": b"prefetch-notepad",
    "Windows/AppCompat/Programs/Amcache.hve": b"amcache",
    "Windows/AppCompat/Programs/Amcache.hve.LOG1": b"amcache-log1",
    "Windows/AppCompat/Programs/Amcache.hve.LOG2": b"amcache-log2",
    "Users/jdoe/NTUSER.DAT": b"ntuser-jdoe",
    "Users/jdoe/NTUSER.DAT.LOG1": b"ntuser-jdoe-log1",
    "Users/jdoe/NTUSER.DAT.LOG2": b"ntuser-jdoe-log2",
    "Users/asmith/NTUSER.DAT": b"ntuser-asmith",
    "Users/jdoe/AppData/Roaming/Microsoft/Windows/Recent/report.lnk": b"lnk-report",
    "Users/jdoe/AppData/Roaming/Microsoft/Windows/Recent/AutomaticDestinations/1b4dd67f29cb1962.automaticDestinations-ms": b"auto-jumplist",
    "Users/asmith/AppData/Roaming/Microsoft/Windows/Recent/CustomDestinations/5f7b5f1e01b83767.customDestinations-ms": b"custom-jumplist",
}


def build_tar_filesystem(files: dict[str, bytes]) -> bytes:
    """Return a tar archive that dissect can open as a filesystem."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _protective_mbr(total_sectors: int) -> bytes:
    mbr = bytearray(SECTOR)
    entry = bytearray(16)
    entry[1:4] = b"\x00\x02\x00"
    entry[4] = 0xEE
    entry[5:8] = b"\xff\xff\xff"
    struct.pack_into("<I", entry, 8, 1)
    struct.pack_into("<I", entry, 12, min(total_sectors - 1, 0xFFFFFFFF))
    mbr[446:462] = entry
    mbr[510:512] = b"\x55\xaa"
    return bytes(mbr)


def _partition_entries(placed: list[tuple[uuid.UUID, int, int, str]]) -> bytes:
    buf = bytearray(ENTRY_COUNT * ENTRY_SIZE)
    for i, (type_guid, first_lba, last_lba, name) in enumerate(placed):
        off = i * ENTRY_SIZE
        buf[off : off + 16] = type_guid.bytes_le
        buf[off + 16 : off + 32] = uuid.uuid4().bytes_le
        struct.pack_into("<Q", buf, off + 32, first_lba)
        struct.pack_into("<Q", buf, off + 40, last_lba)
        encoded = name.encode("utf-16-le")[:70]
        buf[off + 56 : off + 56 + len(encoded)] = encoded
    return bytes(buf)


def _gpt_header(*, my_lba, alt_lba, first_usable, last_usable, entry_lba, disk_guid, entries_crc) -> bytes:
    header = bytearray(92)
    header[0:8] = b"EFI PART"
    struct.pack_into("<I", header, 8, 0x00010000)
    struct.pack_into("<I", header, 12, 92)
    struct.pack_into("<Q", header, 24, my_lba)
    struct.pack_into("<Q", header, 32, alt_lba)
    struct.pack_into("<Q", header, 40, first_usable)
    struct.pack_into("<Q", header, 48, last_usable)
    header[56:72] = disk_guid.bytes_le
    struct.pack_into("<Q", header, 72, entry_lba)
    struct.pack_into("<I", header, 80, ENTRY_COUNT)
    struct.pack_into("<I", header, 84, ENTRY_SIZE)
    struct.pack_into("<I", header, 88, entries_crc)
    struct.pack_into("<I", header, 16, binascii.crc32(bytes(header)) & 0xFFFFFFFF)
    return bytes(header).ljust(SECTOR, b"\x00")


def build_disk_image(payload: bytes | None = None) -> bytes:
    """Build a GPT disk whose third partition (index 2) holds a filesystem.

    The layout mirrors a real Windows install: EFI system partition, Microsoft
    reserved partition, the OS volume, and a recovery partition.
    """
    if payload is None:
        payload = build_tar_filesystem(WINDOWS_VOLUME_FILES)

    data_sectors = (len(payload) + SECTOR - 1) // SECTOR + 16
    sizes = [
        (EFI_SYSTEM, 200, "EFI system partition"),
        (MSR, 32, "Microsoft reserved partition"),
        (BASIC_DATA, data_sectors, "Basic data partition"),
        (WIN_RE, 64, "Windows RE tools"),
    ]

    first_usable = 2 + ENTRY_SECTORS
    placed: list[tuple[uuid.UUID, int, int, str]] = []
    cursor = first_usable
    for type_guid, size, name in sizes:
        placed.append((type_guid, cursor, cursor + size - 1, name))
        cursor += size
    last_usable = cursor - 1
    total = cursor + ENTRY_SECTORS + 1

    entries = _partition_entries(placed)
    entries_crc = binascii.crc32(entries) & 0xFFFFFFFF
    disk_guid = uuid.uuid4()
    backup_entry_lba = total - 1 - ENTRY_SECTORS

    image = bytearray(total * SECTOR)
    image[0:SECTOR] = _protective_mbr(total)
    image[SECTOR : SECTOR * 2] = _gpt_header(
        my_lba=1,
        alt_lba=total - 1,
        first_usable=first_usable,
        last_usable=last_usable,
        entry_lba=2,
        disk_guid=disk_guid,
        entries_crc=entries_crc,
    )
    image[SECTOR * 2 : SECTOR * 2 + len(entries)] = entries
    image[backup_entry_lba * SECTOR : backup_entry_lba * SECTOR + len(entries)] = entries
    image[(total - 1) * SECTOR : total * SECTOR] = _gpt_header(
        my_lba=total - 1,
        alt_lba=1,
        first_usable=first_usable,
        last_usable=last_usable,
        entry_lba=backup_entry_lba,
        disk_guid=disk_guid,
        entries_crc=entries_crc,
    )

    data_offset = placed[2][1] * SECTOR
    image[data_offset : data_offset + len(payload)] = payload
    return bytes(image)


def build_volume_image(payload: bytes | None = None) -> bytes:
    """Build an image of a single partition, with no partition table."""
    if payload is None:
        payload = build_tar_filesystem(WINDOWS_VOLUME_FILES)
    return payload
