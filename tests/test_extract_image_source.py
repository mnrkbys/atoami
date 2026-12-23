# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""ImageSource volume discovery against synthetic disk images."""

from __future__ import annotations

import io
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest
from dissect.ntfs.mft import MftRecord
from dissect.target.exceptions import ContainerError
from dissect.target.filesystems.ntfs import NtfsFilesystemEntry

from atoami.extract.image_source import ImageOpenError, ImageSource, VolumeRef, open_image
from tests.synthetic_image import build_disk_image, build_volume_image


def _write_image(tmp_path: Path, data: bytes, name: str = "disk.raw") -> Path:
    image_path = tmp_path / name
    image_path.write_bytes(data)
    return image_path


def test_multi_partition_disk_enumerates_every_partition(tmp_path):
    image_path = _write_image(tmp_path, build_disk_image())

    with open_image(image_path) as image:
        volumes = image.volumes()

    assert [v.partition_key for v in volumes] == ["p0", "p1", "p2", "p3"]
    assert [v.index for v in volumes] == [0, 1, 2, 3]


def test_unsupported_container_has_specific_error_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    image_path = _write_image(tmp_path, b"unsupported")

    def fail_detection(_path: Path) -> None:
        error = "Failed to detect container for fixture"
        raise ContainerError(error)

    monkeypatch.setattr("dissect.target.container.open", fail_detection)
    with pytest.raises(ImageOpenError, match="E_IMAGE_UNSUPPORTED_CONTAINER"):
        open_image(image_path)


def test_detected_container_open_failure_keeps_open_error_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    image_path = _write_image(tmp_path, b"broken")

    def fail_open(_path: Path) -> None:
        error = "Failed to open container fixture"
        raise ContainerError(error)

    monkeypatch.setattr("dissect.target.container.open", fail_open)
    with pytest.raises(ImageOpenError, match="E_IMAGE_OPEN_FAILED"):
        open_image(image_path)


def test_only_the_data_partition_exposes_a_filesystem(tmp_path):
    image_path = _write_image(tmp_path, build_disk_image())

    with open_image(image_path) as image:
        volumes = {v.partition_key: v for v in image.volumes()}

    # EFI / MSR / recovery carry no readable filesystem in the fixture.
    assert not volumes["p0"].has_filesystem
    assert not volumes["p1"].has_filesystem
    assert not volumes["p3"].has_filesystem
    assert volumes["p2"].has_filesystem
    assert volumes["p2"].fs_type == "tar"


def test_partition_offsets_are_recorded(tmp_path):
    image_path = _write_image(tmp_path, build_disk_image())

    with open_image(image_path) as image:
        volumes = image.volumes()

    # First usable LBA is 34 (protective MBR + header + 32 entry sectors).
    assert volumes[0].start_sector == 34
    for volume in volumes:
        assert volume.start_sector is not None
        assert volume.end_sector is not None
        assert volume.end_sector > volume.start_sector


def test_partition_metadata_matches_normalized_schema(tmp_path):
    image_path = _write_image(tmp_path, build_disk_image())

    with open_image(image_path) as image:
        data_volume = image.volumes()[2]

    partition = data_volume.partition_metadata()
    assert set(partition) == {
        "index",
        "start_sector",
        "end_sector",
        "fs_type",
        "label",
        "mount_hint",
        "snapshot",
    }
    assert partition["index"] == 2
    assert partition["snapshot"] is None


def test_volume_image_without_partition_table_is_one_volume(tmp_path):
    image_path = _write_image(tmp_path, build_volume_image(), name="volume.raw")

    with open_image(image_path) as image:
        volumes = image.volumes()

    assert len(volumes) == 1
    assert volumes[0].partition_key == "p0"
    assert volumes[0].index == 0
    assert volumes[0].start_sector == 0
    assert volumes[0].has_filesystem


def test_iter_files_matches_glob_patterns(tmp_path):
    image_path = _write_image(tmp_path, build_disk_image())

    with open_image(image_path) as image:
        data_volume = image.volumes()[2]
        matches = sorted(e.path for e in image.iter_files(data_volume, "/Windows/System32/winevt/Logs/*.evtx"))

    assert matches == [
        "/Windows/System32/winevt/Logs/Security.evtx",
        "/Windows/System32/winevt/Logs/System.evtx",
    ]


def test_iter_files_returns_directories_for_user_expansion(tmp_path):
    image_path = _write_image(tmp_path, build_disk_image())

    with open_image(image_path) as image:
        data_volume = image.volumes()[2]
        entries = list(image.iter_files(data_volume, "/Users/*"))

    assert sorted(e.path for e in entries) == ["/Users/asmith", "/Users/jdoe"]
    assert all(e.is_dir for e in entries)


def test_iter_files_falls_back_to_direct_lookup_for_ntfs_metadata():
    class MetadataEntry:
        def is_dir(self):
            return False

        def stat(self):
            return type("Stat", (), {"st_size": 123, "st_ino": 42})()

    class Root:
        def glob(self, pattern):
            assert pattern == "$Extend/$UsnJrnl"
            return []

    class Filesystem:
        def path(self, path):
            assert path == "/"
            return Root()

        def get(self, path):
            assert path == "$Extend/$UsnJrnl"
            return MetadataEntry()

    image = ImageSource.__new__(ImageSource)
    image._filesystems = {"p2": Filesystem()}
    volume = VolumeRef(partition_key="p2", index=2, fs_type="ntfs")

    entries = list(image.iter_files(volume, "/$Extend/$UsnJrnl"))

    assert [entry.model_dump() for entry in entries] == [
        {"path": "/$Extend/$UsnJrnl", "is_dir": False, "size": 123, "inode": "42", "mft_sequence": None},
    ]


class _Attribute:
    """One ``$DATA`` attribute, as dissect exposes it (``name`` is "" when unnamed)."""

    def __init__(self, name: str) -> None:
        self.name = name


class _StreamEntry:
    def __init__(self, *attributes: str) -> None:
        self._attributes = [_Attribute(name) for name in attributes]

    def lattr(self):
        return type("AttributeMap", (), {"DATA": self._attributes})()


def _stream_image(entries: dict[str, _StreamEntry]) -> ImageSource:
    class Filesystem:
        def get(self, path):
            return entries[path]

    image = ImageSource.__new__(ImageSource)
    image._filesystems = {"p2": Filesystem()}
    return image


NTFS_VOLUME = VolumeRef(partition_key="p2", index=2, fs_type="ntfs")


def test_iter_streams_returns_only_named_streams_matching_the_pattern():
    """Prefetch for an ADS-hosted executable lands in a named stream (docs/design/15.4)."""
    image = _stream_image(
        {
            "Windows/Prefetch/HOST.TXT": _StreamEntry("", "PAYLOAD.EXE-A1B2C3D4.pf", "Zone.Identifier"),
        },
    )

    streams = list(image.iter_streams(NTFS_VOLUME, "/Windows/Prefetch/HOST.TXT", "*.pf"))

    # The unnamed stream is what open_file() reads without a stream name, and
    # Zone.Identifier does not match the pattern.
    assert streams == ["PAYLOAD.EXE-A1B2C3D4.pf"]


def test_iter_streams_matches_case_insensitively_like_ntfs():
    image = _stream_image({"Windows/Prefetch/HOST.TXT": _StreamEntry("", "Payload.Exe-A1B2C3D4.PF")})

    streams = list(image.iter_streams(NTFS_VOLUME, "/Windows/Prefetch/HOST.TXT", "*.pf"))

    # The yielded name keeps the on-disk casing; only the comparison folds case.
    assert streams == ["Payload.Exe-A1B2C3D4.PF"]


def test_iter_streams_reports_a_split_stream_once():
    """An attribute list can spread one stream over several $DATA attributes."""
    image = _stream_image({"Windows/Prefetch/HOST.TXT": _StreamEntry("BIG.EXE-1234ABCD.pf", "BIG.EXE-1234ABCD.pf")})

    streams = list(image.iter_streams(NTFS_VOLUME, "/Windows/Prefetch/HOST.TXT", "*.pf"))

    assert streams == ["BIG.EXE-1234ABCD.pf"]


def test_iter_streams_is_empty_for_unreadable_entries():
    class Filesystem:
        def get(self, path):
            raise FileNotFoundError(path)

    image = ImageSource.__new__(ImageSource)
    image._filesystems = {"p2": Filesystem()}

    assert list(image.iter_streams(NTFS_VOLUME, "/Windows/Prefetch/GONE.TXT", "*.pf")) == []
    # A volume without a filesystem yields nothing rather than raising.
    assert list(image.iter_streams(VolumeRef(partition_key="p9", index=9), "/anything", "*.pf")) == []


def test_exists_and_open_file(tmp_path):
    image_path = _write_image(tmp_path, build_disk_image())

    with open_image(image_path) as image:
        data_volume = image.volumes()[2]
        efi_volume = image.volumes()[0]

        assert image.exists(data_volume, "/Windows/System32/config/SYSTEM")
        assert not image.exists(data_volume, "/Windows/System32/config/MISSING")
        # A volume without a filesystem never reports a path as present.
        assert not image.exists(efi_volume, "/Windows/System32/config/SYSTEM")

        with image.open_file(data_volume, "/Windows/System32/config/SYSTEM") as handle:
            assert handle.read() == b"SYSTEM-hive"


# ---------------------------------------------------------------------------
# NTFS valid data length (docs/design/15.2「NTFSの有効データ長（ValidDataLength）」)
# ---------------------------------------------------------------------------

CLUSTER_SIZE = 512
DATA_LCN = 4
LIVE = b"L"
STALE = b"S"


def _nonresident_data(*, name: str = "", lcn: int, clusters: int, file_size: int, valid_length: int) -> bytes:
    """A non-resident ``$DATA`` attribute holding one run of ``clusters`` clusters at ``lcn``."""
    encoded = name.encode("utf-16-le")
    name_offset = 0x40
    runs_offset = (name_offset + len(encoded) + 7) & ~7
    runs = bytes([0x11, clusters, lcn, 0])
    length = (runs_offset + len(runs) + 7) & ~7
    attribute = bytearray(length)
    struct.pack_into("<IIBBHHH", attribute, 0, 0x80, length, 1, len(name), name_offset, 0, 0)
    struct.pack_into("<QQHB5xqqq", attribute, 16, 0, clusters - 1, runs_offset, 0, clusters * CLUSTER_SIZE, file_size, valid_length)
    attribute[name_offset : name_offset + len(encoded)] = encoded
    attribute[runs_offset : runs_offset + len(runs)] = runs
    return bytes(attribute)


def _resident_data(value: bytes) -> bytes:
    value_offset = 0x18
    length = (value_offset + len(value) + 7) & ~7
    attribute = bytearray(length)
    struct.pack_into("<IIBBHHHIHBB", attribute, 0, 0x80, length, 0, 0, value_offset, 0, 0, len(value), value_offset, 0, 0)
    attribute[value_offset : value_offset + len(value)] = value
    return bytes(attribute)


def _mft_record(*attributes: bytes) -> bytes:
    """A 1 KiB in-use FILE record carrying ``attributes``, with a valid update sequence array."""
    record = bytearray(1024)
    first_attribute = 0x38
    body = b"".join(attributes) + struct.pack("<I", 0xFFFFFFFF)
    struct.pack_into("<4sHHQHHHHII", record, 0, b"FILE", 0x30, 3, 0, 1, 1, first_attribute, 1, first_attribute + len(body), 1024)
    record[first_attribute : first_attribute + len(body)] = body
    # The sequence number 1 stands in the last two bytes of each sector; the array
    # keeps the bytes it replaced (zeros here).
    struct.pack_into("<HHH", record, 0x30, 1, 0, 0)
    for sector_end in (510, 1022):
        struct.pack_into("<H", record, sector_end, 1)
    return bytes(record)


def _ntfs_image(record: bytes, volume: bytes) -> ImageSource:
    """An ImageSource whose NTFS volume resolves every path to the one record."""
    ntfs = SimpleNamespace(fh=io.BytesIO(volume), cluster_size=CLUSTER_SIZE, mft=None)
    entry = NtfsFilesystemEntry(SimpleNamespace(alt_separator="\\"), "/file", MftRecord.from_bytes(record, ntfs))

    class Filesystem:
        def get(self, _path):
            return entry

        def path(self, _path):
            return SimpleNamespace(open=lambda _mode: entry.open())

    image = ImageSource.__new__(ImageSource)
    image._filesystems = {"p2": Filesystem()}
    return image


def _clusters(data: bytes) -> bytes:
    """The volume: ``DATA_LCN`` empty clusters, then ``data``."""
    return bytes(DATA_LCN * CLUSTER_SIZE) + data


def test_an_ntfs_stream_reads_zeros_past_its_valid_data_length():
    """The clusters past the VDL hold another file's old data; Windows reads them as zeros."""
    record = _mft_record(_nonresident_data(lcn=DATA_LCN, clusters=4, file_size=2000, valid_length=700))
    image = _ntfs_image(record, _clusters(LIVE * 700 + STALE * 1348))

    with image.open_file(NTFS_VOLUME, "/Windows/System32/winevt/Logs/Example.evtx") as handle:
        data = handle.read()

    assert len(data) == 2000
    assert data == LIVE * 700 + bytes(1300)


def test_an_ntfs_stream_read_from_the_middle_is_zeroed_from_the_valid_data_length():
    record = _mft_record(_nonresident_data(lcn=DATA_LCN, clusters=4, file_size=2048, valid_length=700))
    image = _ntfs_image(record, _clusters(LIVE * 700 + STALE * 1348))

    with image.open_file(NTFS_VOLUME, "/file") as handle:
        handle.seek(690)
        assert handle.read(20) == LIVE * 10 + bytes(10)


def test_an_ntfs_stream_written_to_its_end_is_read_unchanged():
    record = _mft_record(_nonresident_data(lcn=DATA_LCN, clusters=4, file_size=2000, valid_length=2000))
    image = _ntfs_image(record, _clusters(LIVE * 700 + STALE * 1348))

    with image.open_file(NTFS_VOLUME, "/file") as handle:
        assert handle.read() == LIVE * 700 + STALE * 1300


def test_a_named_ntfs_stream_reads_zeros_past_its_own_valid_data_length():
    """The unnamed stream is fully written; only the ADS stops short of its size."""
    record = _mft_record(
        _nonresident_data(lcn=DATA_LCN, clusters=1, file_size=512, valid_length=512),
        _nonresident_data(name="Payload.pf", lcn=DATA_LCN + 1, clusters=2, file_size=1024, valid_length=100),
    )
    image = _ntfs_image(record, _clusters(LIVE * 512 + LIVE * 100 + STALE * 924))

    with image.open_file(NTFS_VOLUME, "/Windows/Prefetch/HOST.TXT", stream="Payload.pf") as handle:
        assert handle.read() == LIVE * 100 + bytes(924)
    with image.open_file(NTFS_VOLUME, "/Windows/Prefetch/HOST.TXT") as handle:
        assert handle.read() == LIVE * 512


def test_a_resident_ntfs_stream_is_read_unchanged():
    image = _ntfs_image(_mft_record(_resident_data(b"resident-bytes")), _clusters(b""))

    with image.open_file(NTFS_VOLUME, "/file") as handle:
        assert handle.read() == b"resident-bytes"


def test_iter_streams_strict_raises_for_an_entry_whose_streams_cannot_be_read():
    """An empty answer is not proof of absence: the emptiness test of ADR-0155 must stop instead of reading it as "no streams"."""

    class Entry:
        def lattr(self):
            message = "unreadable attribute list"
            raise OSError(message)

    class Filesystem:
        def get(self, path):
            return Entry()

    image = ImageSource.__new__(ImageSource)
    image._filesystems = {"p2": Filesystem()}

    assert list(image.iter_streams(NTFS_VOLUME, "/d/EXPAND~1.PF", "*")) == []
    with pytest.raises(RuntimeError, match="E_EXTRACT_IO_FAILED"):
        list(image.iter_streams(NTFS_VOLUME, "/d/EXPAND~1.PF", "*", strict=True))
