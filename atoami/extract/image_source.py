# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Read-only access to disk images for the extract stage.

This module is the only place that depends on ``dissect``. Isolating it keeps the
FDE key handling in one place and leaves room to swap in an alternative backend
(for example TSK) for bodyfile generation without touching the runner contract.
See docs/design/15-disk-image-extraction.md section 15.2.
"""

from __future__ import annotations

import fnmatch
from datetime import datetime
from pathlib import Path  # noqa: TC003 -- the annotations are evaluated by pydantic models in this module
from typing import TYPE_CHECKING, Any, BinaryIO, Self

from dissect.util.stream import AlignedStream
from pydantic import BaseModel, ConfigDict

from atoami.core.image_files import (
    ImageOpenError,
    UnverifiedImageFileError,
    close_container,
    compare_with_verified,
    open_container,
    opened_files,
    recording_opens,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator
    from types import TracebackType

__all__ = ["ImageOpenError", "ImageSource", "UnverifiedImageFileError", "open_image"]

#: dissect ships no type information, so its filesystems, entries and NTFS records are untyped to mypy.
type _Untyped = Any

SECTOR_SIZE = 512


class SnapshotRef(BaseModel):
    """Identifies a volume snapshot (VSS or LVM) within a disk image."""

    model_config = ConfigDict(extra="forbid")

    kind: str
    generation: int
    created_at: datetime | None = None
    identifier: str | None = None


class VolumeRef(BaseModel):
    """A volume discovered inside a disk image.

    ``partition_key`` is the short, stable identifier used for directory names
    under ``extracted/`` and for the ``--partition`` CLI option.
    """

    model_config = ConfigDict(extra="forbid")

    partition_key: str
    index: int
    start_sector: int | None = None
    end_sector: int | None = None
    fs_type: str | None = None
    label: str | None = None
    mount_hint: str | None = None
    snapshot: SnapshotRef | None = None
    encrypted: bool = False
    unlocked: bool = True

    @property
    def has_filesystem(self) -> bool:
        """Return whether a supported filesystem was detected on this volume."""
        return self.fs_type is not None

    def partition_metadata(self) -> dict[str, object]:
        """Return the ``_partition`` provenance object (docs/design/10, 15.3)."""
        return {
            "index": self.index,
            "start_sector": self.start_sector,
            "end_sector": self.end_sector,
            "fs_type": self.fs_type,
            "label": self.label,
            "mount_hint": self.mount_hint,
            "snapshot": None if self.snapshot is None else self.snapshot.model_dump(mode="json"),
        }


class FileRef(BaseModel):
    """A filesystem entry inside a volume."""

    model_config = ConfigDict(extra="forbid")

    path: str
    is_dir: bool
    size: int | None = None
    inode: str | None = None
    #: The sequence number of the MFT record ``inode`` is the entry number of: NTFS only, None elsewhere (docs/design/15 15.6).
    mft_sequence: int | None = None


class ImageSource:
    """Read-only view over a disk image and the volumes it contains.

    Volume discovery covers both layouts encountered in practice:

    * A full disk with an MBR/GPT partition table (the normal Windows case,
      typically EFI + MSR + OS + recovery partitions).
    * An image of a single partition with no partition table, where the image
      starts directly with a filesystem boot sector. Such an image is exposed
      as one volume with ``partition_key='p0'`` and ``start_sector=0``.
    """

    #: True for a collection folder: it holds only the files a collector took, and no filesystem of its own.
    collected = False

    def __init__(self, image_path: Path, *, covered: Collection[Path] | None = None) -> None:
        """Open the image. ``covered`` is the set of files whose hash was verified for it (ADR-0248): a reader that opens another
        file, or fails to open one of them, is refused, so what the extraction reads is what the verification covered."""
        self.image_path = image_path
        self._volumes: list[VolumeRef] = []
        self._filesystems: dict[str, _Untyped] = {}
        self._handles: dict[str, BinaryIO] = {}
        with recording_opens() as recorded:
            self._container = open_container(image_path)
            try:
                self._discover_volumes()
            except BaseException:
                self.close()
                raise
        #: The files the reader opened to construct itself, one name per logical member (what a preview compares its records with).
        self.members: list[Path] = opened_files(recorded, image_path=image_path)
        if covered is not None:
            unverified, missing = compare_with_verified(recorded, covered, image_path=image_path)
            if unverified or missing:
                self.close()
                found = ", ".join(str(file) for file in unverified)
                gone = ", ".join(str(file) for file in missing)
                msg = "E_INPUT_HASH_MISMATCH: the image reader's files are not the files that were verified"
                msg += f"; opened but not verified: {found}" if unverified else ""
                msg += f"; verified but not opened: {gone}" if missing else ""
                raise UnverifiedImageFileError(msg)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Release the underlying container handle."""
        self._filesystems.clear()
        self._handles.clear()
        close_container(self._container)

    def volumes(self) -> list[VolumeRef]:
        """Return the discovered volumes in deterministic enumeration order."""
        return list(self._volumes)

    def _discover_volumes(self) -> None:
        from dissect.target import volume  # noqa: PLC0415 -- keep the dissect import local to this module
        from dissect.target.exceptions import VolumeSystemError  # noqa: PLC0415

        try:
            raw_volumes = list(volume.open(self._container).volumes)
        except VolumeSystemError:
            # No partition table: the image is a single partition (or a volume dump).
            raw_volumes = []

        if raw_volumes:
            for index, raw in enumerate(raw_volumes):
                self._register_volume(index=index, handle=raw, offset=raw.offset, size=raw.size, name=raw.name)
            return

        size = getattr(self._container, "size", None)
        self._register_volume(index=0, handle=self._container, offset=0, size=size, name=None)

    def _register_volume(
        self,
        *,
        index: int,
        handle: BinaryIO,
        offset: int | None,
        size: int | None,
        name: str | None,
    ) -> None:
        partition_key = f"p{index}"
        fs = self._open_filesystem(handle)

        start_sector = None if offset is None else offset // SECTOR_SIZE
        end_sector = None
        if offset is not None and size:
            end_sector = (offset + size) // SECTOR_SIZE - 1

        self._volumes.append(
            VolumeRef(
                partition_key=partition_key,
                index=index,
                start_sector=start_sector,
                end_sector=end_sector,
                fs_type=None if fs is None else str(getattr(fs, "__type__", "unknown")),
                label=_volume_label(fs, name),
                mount_hint=None,
            ),
        )
        if fs is not None:
            self._filesystems[partition_key] = fs
            self._handles[partition_key] = handle

    @staticmethod
    def _open_filesystem(handle: BinaryIO) -> _Untyped | None:
        from dissect.target import filesystem  # noqa: PLC0415 -- keep the dissect import local to this module

        try:
            return filesystem.open(handle)
        except Exception:  # noqa: BLE001 -- unsupported or absent filesystem is an expected outcome
            return None

    def _require_filesystem(self, volume_ref: VolumeRef) -> _Untyped:
        fs = self._filesystems.get(volume_ref.partition_key)
        if fs is None:
            msg = f"E_EXTRACT_IO_FAILED: no supported filesystem on volume {volume_ref.partition_key}"
            raise RuntimeError(msg)
        return fs

    def free_cluster_ranges(self, volume_ref: VolumeRef) -> list[tuple[int, int]]:
        """``(offset, length)`` in bytes on the volume of each run of clusters ``$Bitmap`` marks free, in order (docs/design/15.4「未確保領域の文字列」).

        NTFS only. An unreadable ``$Bitmap`` stops with ``E_EXTRACT_IO_FAILED``.
        """
        # Imported here because it pulls in the tool configuration, which the rest of this module does not need.
        from atoami.extract.unallocated import free_byte_ranges  # noqa: PLC0415

        fs = self._require_filesystem(volume_ref)
        try:
            ntfs = fs.ntfs
            bitmap = ntfs.mft.get("$Bitmap").open().read()
            cluster_size = ntfs.cluster_size
            filesystem_size = ntfs.boot_sector.NumberSectors * ntfs.sector_size
        except Exception as exc:
            msg = f"E_EXTRACT_IO_FAILED: cannot read $Bitmap on {volume_ref.partition_key}: {exc}"
            raise RuntimeError(msg) from exc
        # The clusters the filesystem has, which the bitmap must describe: a partition may be larger than its filesystem.
        return free_byte_ranges(bitmap, cluster_size, min(volume_size(volume_ref), filesystem_size))

    def read_volume(self, volume_ref: VolumeRef, offset: int, length: int) -> bytes:
        """Read up to ``length`` bytes at ``offset`` of the volume itself, below the filesystem (b"" at its end)."""
        handle = self._handles.get(volume_ref.partition_key)
        if handle is None:
            msg = f"E_EXTRACT_IO_FAILED: no volume {volume_ref.partition_key} to read"
            raise RuntimeError(msg)
        try:
            handle.seek(offset)
            return handle.read(length)
        except Exception as exc:
            msg = f"E_EXTRACT_IO_FAILED: cannot read {length} bytes at {offset} of volume {volume_ref.partition_key}: {exc}"
            raise RuntimeError(msg) from exc

    def iter_files(self, volume_ref: VolumeRef, pattern: str) -> Iterator[FileRef]:
        """Yield entries matching a glob pattern rooted at the volume root.

        Both files and directories are returned; callers distinguish them via
        ``FileRef.is_dir``. Directories are needed to expand the ``{username}``
        placeholder in ``per_user_paths``.

        Case semantics are not applied here: dissect resolves each path with its own
        filesystem's rules, so NTFS matches case-insensitively and ext4/XFS do not
        (docs/design/15-disk-image-extraction.md「パス指定規約」). Callers must not
        fold case themselves -- doing so would break the filesystem that does care.
        """
        fs = self._require_filesystem(volume_ref)
        normalized_pattern = pattern.lstrip("/")
        root = fs.path("/")
        matched = False
        for entry in root.glob(normalized_pattern):
            matched = True
            yield _to_file_ref(entry)

        # dissect resolves NTFS metadata files such as $Secure and $UsnJrnl via
        # fs.get(), but does not expose them through the normal glob namespace.
        if matched or any(character in normalized_pattern for character in "*?["):
            return
        try:
            entry = fs.get(normalized_pattern)
        except Exception:  # noqa: BLE001 -- an absent literal path is an empty match
            return
        yield _to_file_ref(entry, path=f"/{normalized_pattern}")

    def iter_tree(self, volume_ref: VolumeRef, directory: str) -> Iterator[FileRef]:
        """Yield every file below ``directory``, in a fixed order, without following links.

        A link is not a file of the tree: a symbolic link to a directory would lead out of it or loop, and the
        link itself holds no content of its own (docs/design/15.4「木の複製」). Alternate data streams are not
        listed; the default stream of each file is what is copied. A directory that cannot be listed stops the
        extraction rather than dropping what is below it.
        """
        fs = self._require_filesystem(volume_ref)
        pending = [fs.path(directory.strip("/"))]
        while pending:
            current = pending.pop()
            try:
                children = sorted(current.iterdir(), key=lambda child: child.name)
                subdirectories = []
                for child in children:
                    if child.is_symlink():
                        continue
                    if child.is_dir():
                        subdirectories.append(child)
                    elif child.is_file():
                        yield _to_file_ref(child)
            except Exception as exc:
                msg = f"E_EXTRACT_IO_FAILED: cannot list {current} on {volume_ref.partition_key}: {exc}"
                raise RuntimeError(msg) from exc
            pending.extend(reversed(subdirectories))

    def iter_streams(self, volume_ref: VolumeRef, path: str, pattern: str, *, strict: bool = False) -> Iterator[str]:
        """Yield the named data streams of one file whose name matches ``pattern``.

        The unnamed stream is never yielded: it is what ``open_file()`` reads without a
        stream name, and the ADS notation exists precisely to reach the other ones.

        Matching happens here rather than in the caller for the same reason
        ``iter_files()`` leaves case folding to dissect: it is a filesystem semantic,
        not an extraction policy. Stream globs only apply to NTFS, whose name
        comparison is case-insensitive (docs/design/15.4「パス指定規約」).

        An entry whose attributes cannot be read has no streams to match, and that is all a search needs to know. A caller
        that must tell "no streams" from "could not look" (the emptiness test of docs/design/15.4「短い名前の形の空のファイル」)
        passes ``strict`` and gets ``E_EXTRACT_IO_FAILED`` instead.
        """
        fs = self._filesystems.get(volume_ref.partition_key)
        if fs is None:
            return
        try:
            entry = fs.get(path.lstrip("/"))
            attributes = entry.lattr().DATA
        except Exception as exc:  # a file without readable attributes simply has no streams, unless the caller asked to know
            if strict:
                msg = f"E_EXTRACT_IO_FAILED: cannot list the streams of {path} on {volume_ref.partition_key}: {exc}"
                raise RuntimeError(msg) from exc
            return

        folded = pattern.lower()
        seen: set[str] = set()
        for attribute in attributes:
            # One stream can span several $DATA attributes when the record uses an
            # attribute list, so the same name may appear more than once.
            name = attribute.name
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            if fnmatch.fnmatchcase(name.lower(), folded):
                yield name

    def exists(self, volume_ref: VolumeRef, path: str, *, stream: str | None = None) -> bool:
        """Return whether a path (optionally a named data stream) exists on the volume."""
        fs = self._filesystems.get(volume_ref.partition_key)
        if fs is None:
            return False
        try:
            if stream is None:
                return fs.path(path.lstrip("/")).exists()
            with fs.get(path.lstrip("/")).open(stream):
                return True
        except Exception:  # noqa: BLE001 -- treat any lookup failure as "absent"
            return False

    def open_file(self, volume_ref: VolumeRef, path: str, *, stream: str | None = None) -> BinaryIO:
        """Open a file, or one of its alternate data streams, for binary reading.

        ``$UsnJrnl:$J`` and ``$Secure:$SDS`` keep their contents in a named stream and
        are unreachable without this (docs/design/15.4). The stream-less path keeps
        using ``fs.path()`` so non-NTFS filesystems behave exactly as before.

        An NTFS stream reads as zeros past its valid data length, as Windows reads it
        (docs/design/15.2, ADR-0036).
        """
        fs = self._require_filesystem(volume_ref)
        try:
            if volume_ref.fs_type == "ntfs":
                return _open_ntfs_stream(fs.get(path.lstrip("/")), stream or "")
            if stream is None:
                return fs.path(path.lstrip("/")).open("rb")
            return fs.get(path.lstrip("/")).open(stream)
        except Exception as exc:
            target = path if stream is None else f"{path}:{stream}"
            msg = f"E_EXTRACT_IO_FAILED: cannot read {target} on {volume_ref.partition_key}: {exc}"
            raise RuntimeError(msg) from exc


def _open_ntfs_stream(entry: _Untyped, name: str) -> BinaryIO:
    """Open one NTFS data stream, reading zeros from its valid data length onwards.

    dissect.ntfs sizes the stream by the file size and ignores the valid data length,
    so the clusters past it -- data left over from whatever used them before -- would
    be copied as part of the file (docs/adr/0036-zero-fill-past-the-valid-data-length.md).
    """
    if entry.is_symlink():
        entry = entry.readlink_ext()
    source = entry.open(name)
    valid_length = _valid_data_length(entry.entry, name)
    if valid_length is None or valid_length >= source.size:
        return source
    return _ZeroedPastValidData(source, source.size, valid_length)


def _valid_data_length(record: _Untyped, name: str) -> int | None:
    """Return the valid data length of a non-resident ``$DATA`` stream, or None if resident.

    Only the attribute starting at VCN 0 carries the stream's lengths; the later ones
    an attribute list splits the stream into do not.
    """
    from dissect.ntfs.c_ntfs import ATTRIBUTE_TYPE_CODE  # noqa: PLC0415 -- keep the dissect import local to this module

    headers = [attribute.header for attribute in record.attributes.find(name, ATTRIBUTE_TYPE_CODE.DATA)]
    if not headers or headers[0].resident:
        return None
    first = min(headers, key=lambda header: header.lowest_vcn)
    return int(first.header.Form.Nonresident.ValidDataLength)


class _ZeroedPastValidData(AlignedStream):
    """A stream that reads its source up to ``valid_length`` and zeros after it."""

    def __init__(self, source: BinaryIO, size: int, valid_length: int) -> None:
        super().__init__(size)
        self._source = source
        self._valid_length = valid_length

    def _read(self, offset: int, length: int) -> bytes:
        valid = min(length, max(self._valid_length - offset, 0))
        data = b""
        if valid:
            self._source.seek(offset)
            data = self._source.read(valid)
            if len(data) < valid:
                # A short read stays short, so the length check still sees it (docs/design/15.5).
                return data
        return data + bytes(length - valid)


def volume_size(volume_ref: VolumeRef) -> int:
    """The size of the volume in bytes, from its sector range."""
    if volume_ref.start_sector is None or volume_ref.end_sector is None:
        msg = f"E_EXTRACT_IO_FAILED: the size of volume {volume_ref.partition_key} is unknown"
        raise RuntimeError(msg)
    return (volume_ref.end_sector - volume_ref.start_sector + 1) * SECTOR_SIZE


def _volume_label(fs: object | None, partition_name: str | None) -> str | None:
    """Prefer the filesystem volume label, fall back to the partition table name."""
    if fs is not None:
        for attribute in ("volume_name", "volume_label", "label"):
            value = getattr(fs, attribute, None)
            if isinstance(value, str) and value:
                return value
    if partition_name:
        return partition_name
    return None


def _to_file_ref(entry: _Untyped, *, path: str | None = None) -> FileRef:
    is_dir = bool(entry.is_dir())
    size: int | None = None
    inode: str | None = None
    try:
        stat_result = entry.stat()
    except Exception:  # noqa: BLE001 -- stat failures must not abort enumeration
        stat_result = None
    record_entry = _ntfs_record_entry(entry)
    if stat_result is not None:
        if not is_dir:
            size = int(stat_result.st_size)
        # Elsewhere an inode of 0 means the filesystem has none; on NTFS it is the entry number of ``$MFT`` itself.
        if stat_result.st_ino or record_entry is not None:
            inode = str(stat_result.st_ino)
    mft_sequence = _mft_sequence(record_entry) if inode is not None else None
    return FileRef(path=str(entry) if path is None else path, is_dir=is_dir, size=size, inode=inode, mft_sequence=mft_sequence)


def _ntfs_record_entry(entry: _Untyped) -> object | None:
    """The NTFS entry whose MFT record ``stat()`` of ``entry`` reports the entry number of; None off NTFS.

    ``entry`` is a path of the filesystem, or, for a name looked up directly (``$Extend/$UsnJrnl``), the filesystem's own entry. A link is
    followed as ``stat()`` follows it, so the number and the sequence number come from the same record.
    """
    from dissect.target.filesystem import FilesystemEntry  # noqa: PLC0415 -- keep the dissect import local to this module
    from dissect.target.filesystems.ntfs import NtfsFilesystemEntry  # noqa: PLC0415

    try:
        found = entry if isinstance(entry, FilesystemEntry) else entry.get()
        record_entry = found.readlink_ext() if found.is_symlink() else found
    except Exception:  # noqa: BLE001 -- an entry that cannot be looked at has no record to name
        return None
    return record_entry if isinstance(record_entry, NtfsFilesystemEntry) else None


def _mft_sequence(record_entry: object | None) -> int | None:
    """The sequence number in the header of the MFT record of an NTFS entry; None for anything else or a header that cannot be read.

    It tells a file from a later one that reused the record, which the entry number alone cannot (docs/design/15 15.6, ADR-0117).
    """
    try:
        sequence = record_entry.entry.header.SequenceNumber  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001 -- a record whose header cannot be read has no sequence number to report
        return None
    return sequence if isinstance(sequence, int) else None


def open_image(image_path: Path, *, covered: Collection[Path] | None = None) -> ImageSource:
    """Open a disk image for read-only access; ``covered`` is the set of files whose hash was verified (see :class:`ImageSource`)."""
    return ImageSource(image_path, covered=covered)
