# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""SRC-001..003: the MFT sequence number of an extracted file (docs/design/15 15.6, docs/design/14 14.34, ADR-0117).

The NTFS entries are dissect's own ``NtfsFilesystemEntry`` over MFT records written here; the image of the end-to-end cases is a stand-in
that offers the methods extraction uses. Every number, name and byte is made up.
"""

from __future__ import annotations

import fnmatch
import io
import json
import struct
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, Self

import pytest
from dissect.ntfs.mft import MftRecord
from dissect.target.filesystems.ntfs import NtfsFilesystemEntry

from atoami.cli import main
from atoami.extract.image_source import FileRef, ImageSource, VolumeRef, open_image
from atoami.extract.manifest import MANIFEST_FILENAME, ExtractedFile, ExtractManifest
from tests.synthetic_image import build_disk_image, build_volume_image
from tests.test_extract_command import CASE_ID, HOST_ID, _extract_argv, _prepare_case
from tests.test_extract_image_source import _mft_record, _resident_data

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


NTFS = VolumeRef(partition_key="p2", index=2, fs_type="ntfs")


def _record(segment: int, sequence: int) -> MftRecord:
    """An MFT record whose entry number is ``segment`` and whose header carries ``sequence``."""
    data = bytearray(_mft_record(_resident_data(b"x")))
    struct.pack_into("<H", data, 16, sequence)  # SequenceNumber in _FILE_RECORD_SEGMENT_HEADER
    record = MftRecord.from_bytes(bytes(data), SimpleNamespace(fh=io.BytesIO(b""), cluster_size=512, mft=None))
    record.segment = segment
    return record


class _Link(NtfsFilesystemEntry):
    """A symbolic link entry: it reads as a link and resolves to another entry, as dissect's own does."""

    def __init__(self, record: MftRecord, target: NtfsFilesystemEntry) -> None:
        super().__init__(SimpleNamespace(alt_separator="\\"), "/link", record)
        self._target = target

    def is_symlink(self) -> bool:
        return True

    def readlink_ext(self) -> NtfsFilesystemEntry:
        return self._target


class _Path:
    """What ``fs.path(...)`` gives: it stats like the entry does (the entry number is the inode) and ``get`` returns the entry."""

    def __init__(self, name: str, entry: NtfsFilesystemEntry, *, resolves_to: MftRecord | None = None) -> None:
        self._name = name
        self._entry = entry
        self._resolved = resolves_to or entry.entry

    def __str__(self) -> str:
        return self._name

    def is_dir(self) -> bool:
        return False

    def stat(self) -> Any:  # noqa: ANN401 -- a stat result
        return SimpleNamespace(st_size=10, st_ino=self._resolved.segment)

    def get(self) -> NtfsFilesystemEntry:
        return self._entry


def _image(*paths: _Path) -> ImageSource:
    class Root:
        def glob(self, _pattern: str) -> list[_Path]:
            return list(paths)

    class Filesystem:
        def path(self, _path: str) -> Root:
            return Root()

    image = ImageSource.__new__(ImageSource)
    image._filesystems = {"p2": Filesystem()}  # noqa: SLF001
    return image


def _entry(record: MftRecord) -> NtfsFilesystemEntry:
    return NtfsFilesystemEntry(SimpleNamespace(alt_separator="\\"), "/file", record)


def test_an_ntfs_file_reports_the_entry_number_and_the_sequence_of_its_record() -> None:
    """SRC-001: the inode is the entry number and the sequence number is the one in that record's header."""
    record = _record(88412, 3)
    image = _image(_Path("/Windows/Temp/update.ps1", _entry(record)))

    [file] = image.iter_files(NTFS, "/Windows/Temp/*")

    assert (file.inode, file.mft_sequence) == ("88412", 3)


def test_two_names_of_one_record_have_the_same_entry_and_sequence() -> None:
    """SRC-001: a hard link is two names for one MFT record."""
    record = _record(500, 7)
    image = _image(_Path("/Windows/Temp/a.ps1", _entry(record)), _Path("/Windows/Temp/b.ps1", _entry(record)))

    files = list(image.iter_files(NTFS, "/Windows/Temp/*"))

    assert [(file.path, file.inode, file.mft_sequence) for file in files] == [
        ("/Windows/Temp/a.ps1", "500", 7),
        ("/Windows/Temp/b.ps1", "500", 7),
    ]


def test_a_link_is_followed_so_the_sequence_belongs_to_the_record_the_inode_does() -> None:
    """The inode is that of the entry a link resolves to, and so is the sequence number (docs/design/15 15.6)."""
    target = _record(900, 12)
    link = _Link(_record(901, 99), _entry(target))
    image = _image(_Path("/Users/link", link, resolves_to=target))

    [file] = image.iter_files(NTFS, "/Users/*")

    assert (file.inode, file.mft_sequence) == ("900", 12)


def _resident(type_code: int, value: bytes) -> bytes:
    """A resident attribute of ``type_code`` holding ``value``, as an MFT record carries it."""
    value_offset = 0x18
    length = (value_offset + len(value) + 7) & ~7
    attribute = bytearray(length)
    struct.pack_into("<IIBBHHHIHBB", attribute, 0, type_code, length, 0, 0, value_offset, 0, 0, len(value), value_offset, 0, 0)
    attribute[value_offset : value_offset + len(value)] = value
    return bytes(attribute)


def _native_entry(segment: int, sequence: int) -> NtfsFilesystemEntry:
    """A real ``NtfsFilesystemEntry`` over a record with a ``$STANDARD_INFORMATION`` and a ``$DATA``, so that dissect's own ``stat`` runs."""
    data = bytearray(_mft_record(_resident(0x10, bytes(72)), _resident_data(b"x")))
    struct.pack_into("<H", data, 16, sequence)
    record = MftRecord.from_bytes(bytes(data), SimpleNamespace(fh=io.BytesIO(b""), cluster_size=512, mft=None))
    record.segment = segment
    return _entry(record)


def test_a_name_looked_up_directly_gives_the_filesystems_own_entry_and_its_sequence_is_still_read() -> None:
    """``$Extend/$UsnJrnl`` is not in the glob namespace: ``iter_files`` falls back to ``fs.get``, which returns the native entry."""
    native = _native_entry(42, 7)

    class Root:
        def glob(self, _pattern: str) -> list[object]:
            return []

    class Filesystem:
        def path(self, _path: str) -> Root:
            return Root()

        def get(self, _path: str) -> NtfsFilesystemEntry:
            return native

    image = ImageSource.__new__(ImageSource)
    image._filesystems = {"p2": Filesystem()}  # noqa: SLF001

    [file] = image.iter_files(NTFS, "/$Extend/$UsnJrnl")

    assert (file.path, file.inode, file.mft_sequence) == ("/$Extend/$UsnJrnl", "42", 7)


@pytest.mark.parametrize("route", ["path", "native entry"])
def test_the_entry_number_zero_of_the_mft_itself_is_kept_with_its_sequence(route: str) -> None:
    """On NTFS 0 is a real entry number (``$MFT``), not the "no inode" of a filesystem that has none."""
    native = _native_entry(0, 7)
    image = _image(_Path("/$MFT", native)) if route == "path" else _image(native)  # type: ignore[arg-type]

    [file] = image.iter_files(NTFS, "/$MFT")

    assert (file.inode, file.mft_sequence) == ("0", 7)


def test_an_inode_of_zero_on_another_filesystem_still_means_there_is_none() -> None:
    class Tar(_Path):
        def stat(self) -> Any:  # noqa: ANN401 -- a stat result
            return SimpleNamespace(st_size=10, st_ino=0)

        def get(self) -> object:
            return SimpleNamespace(is_symlink=lambda: False)

    image = _image(Tar("/x", _entry(_record(1, 1))))

    [file] = image.iter_files(NTFS, "/*")

    assert (file.inode, file.mft_sequence) == (None, None)


def test_a_record_whose_header_cannot_be_read_has_no_sequence_but_keeps_its_inode() -> None:
    broken = _entry(_record(77, 1))
    broken.entry.header = None  # type: ignore[assignment]
    image = _image(_Path("/x", broken))

    [file] = image.iter_files(NTFS, "/*")

    assert (file.inode, file.mft_sequence) == ("77", None)


def test_a_file_that_cannot_be_stat_has_neither_inode_nor_sequence() -> None:
    class Unreadable(_Path):
        def stat(self) -> Any:  # noqa: ANN401 -- a stat result
            message = "cannot stat"
            raise OSError(message)

    image = _image(Unreadable("/x", _entry(_record(77, 1))))

    [file] = image.iter_files(NTFS, "/*")

    assert (file.inode, file.mft_sequence) == (None, None)


def test_a_file_of_another_filesystem_has_an_inode_and_no_sequence(tmp_path: Path) -> None:
    """SRC-002: dissect's tar filesystem stands in for a non-NTFS one; its entries are not MFT records."""
    image_path = tmp_path / "volume.raw"
    image_path.write_bytes(build_volume_image())

    with open_image(image_path) as image:
        volume = image.volumes()[0]
        files = [file for file in image.iter_files(volume, "/Windows/System32/config/*") if not file.is_dir]

    assert files
    assert all(file.mft_sequence is None for file in files)


# --- the manifest ----------------------------------------------------------------------------------------------------


class _FakeNtfsImage:
    """An NTFS volume with a file, a hard link to it and a file with a named stream, offering what extraction asks of an image."""

    #: ``path -> (content, entry number, sequence, named streams)``
    files: ClassVar[dict[str, tuple[bytes, int, int, dict[str, bytes]]]] = {
        "/Windows/Temp/update.ps1": (b"write-host 1", 88412, 3, {}),
        "/Windows/Temp/link.ps1": (b"write-host 1", 88412, 3, {}),
        "/Windows/Temp/host.txt": (b"host", 500, 7, {"payload.ps1": b"stream bytes"}),
    }

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def volumes(self) -> list[VolumeRef]:
        return [NTFS]

    def iter_files(self, _volume: VolumeRef, pattern: str) -> Iterator[FileRef]:
        for path, (content, number, sequence, _streams) in self.files.items():
            if fnmatch.fnmatchcase(path, pattern):
                yield FileRef(path=path, is_dir=False, size=len(content), inode=str(number), mft_sequence=sequence)

    def iter_streams(self, _volume: VolumeRef, path: str, pattern: str) -> Iterator[str]:
        yield from (name for name in self.files[path][3] if fnmatch.fnmatchcase(name, pattern))

    def exists(self, _volume: VolumeRef, path: str, *, stream: str | None = None) -> bool:
        return path in self.files and (stream is None or stream in self.files[path][3])

    def open_file(self, _volume: VolumeRef, path: str, *, stream: str | None = None) -> io.BytesIO:
        content, _number, _sequence, streams = self.files[path]
        return io.BytesIO(content if stream is None else streams[stream])

    def iter_tree(self, _volume: VolumeRef, _directory: str) -> Iterator[FileRef]:
        return iter(())


def _extracted_files(cases_dir: Path) -> list[dict[str, Any]]:
    manifest = json.loads((cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    return [file for volume in manifest["volumes"] for derived in volume["derived_artifacts"] for file in derived["files"]]


def test_the_manifest_records_the_entry_and_sequence_of_each_ntfs_file_including_a_hard_link_and_a_named_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SRC-001: both names of the hard link carry the record's values, and the stream carries those of the file that holds it."""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    monkeypatch.setattr("atoami.cli.extract_command.open_image", lambda _path, **_options: _FakeNtfsImage())

    assert main(_extract_argv(cases_dir, "--path", "/Windows/Temp/*.ps1", "--path", "/Windows/Temp/host.txt:payload.ps1")) == 0

    files = {file["source_path"]: file for file in _extracted_files(cases_dir)}
    assert {path: (file["inode"], file["mft_sequence"]) for path, file in files.items()} == {
        "/Windows/Temp/update.ps1": ("88412", 3),
        "/Windows/Temp/link.ps1": ("88412", 3),
        "/Windows/Temp/host.txt:payload.ps1": ("500", 7),
    }
    assert all(file["sha256"] for file in files.values())


def test_a_manifest_written_before_the_sequence_was_recorded_still_loads_with_no_sequence() -> None:
    """SRC-003: the field is optional, and an older manifest's files read as null."""
    file = {"relative_path": "a/b", "source_path": "/a/b", "size": 1, "sha256": "ab" * 32, "inode": "5", "link_target": None, "origin": "profile"}

    parsed = ExtractedFile.model_validate(file)

    assert (parsed.inode, parsed.mft_sequence) == ("5", None)
    assert "mft_sequence" not in file
    assert ExtractedFile.model_validate({**file, "mft_sequence": 4}).mft_sequence == 4


def test_a_whole_old_manifest_file_loads(tmp_path: Path) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    path = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME
    document = json.loads(path.read_text(encoding="utf-8"))
    for volume in document["volumes"]:
        for derived in volume["derived_artifacts"]:
            for file in derived["files"]:
                del file["mft_sequence"]

    manifest = ExtractManifest.model_validate(document)

    files = [file for volume in manifest.volumes for derived in volume.derived_artifacts for file in derived.files]
    assert files
    assert all(file.mft_sequence is None for file in files)


def test_a_file_extracted_from_a_non_ntfs_volume_has_a_null_sequence_in_the_manifest(tmp_path: Path) -> None:
    """SRC-002: the synthetic image is not NTFS, so every file's ``mft_sequence`` is null (and the key is there)."""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    files = _extracted_files(cases_dir)

    assert files
    assert all("mft_sequence" in file and file["mft_sequence"] is None for file in files)
