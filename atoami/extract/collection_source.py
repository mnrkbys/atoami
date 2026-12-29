# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A collection folder as the input of an extraction: each drive folder is a volume (docs/design/15-disk-image-extraction.md 15.13).

The files are presented at the original paths the collector recorded, so the extraction profiles apply unchanged.
Nothing the analysis host's filesystem says about a file but its size and content is passed on.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
from typing import TYPE_CHECKING, BinaryIO

from atoami.extract.collection import list_files, open_member, read_member, read_records
from atoami.extract.image_source import FileRef, ImageSource, VolumeRef

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.extract.collection import CollectedFile, CollectionLayout

_DRIVE = re.compile(r"[A-Za-z]")
#: The methods that save what a collector noted about a file instead of its content.
_NOT_CONTENT = frozenset({"AppExecLink", "VssAppExecLink"})


def _sha256(folder: Path, path: Path) -> str:
    with open_member(folder, path) as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _broken_seal(folder: Path, present: set[str]) -> Iterator[str]:
    """The record files whose hash is not the one Kumade's ``Seal.json`` holds; its signature is not checked."""
    if "Kumade/Seal.json" not in present:
        return
    try:
        seal = json.loads(read_member(folder, "Kumade/Seal.json"))
        sealed = dict(seal.get("MetadataSHA256") or {})
        if seal.get("ManifestSHA256"):
            sealed["Kumade/Manifest.jsonl"] = seal["ManifestSHA256"]
    except (ValueError, TypeError, AttributeError):
        yield "Kumade/Seal.json"
        return
    for name, expected in sorted(sealed.items()):
        # Only a file found by listing the folder is opened, whatever the seal names.
        if name not in present or _sha256(folder, folder / name) != str(expected).lower():
            yield name


def _one_computer(records: dict[str, CollectedFile]) -> str | None:
    computers = {record.computer for record in records.values() if record.computer}
    return computers.pop() if len(computers) == 1 else None


def _unmet_records(records: dict[str, CollectedFile], present: set[str]) -> Iterator[tuple[str, str]]:
    """The acquisitions the records call failed, and those they call done whose file is not in the folder."""
    for output, record in records.items():
        name = f"{record.volume}:/{record.path}"
        if record.status not in (None, "Acquired"):
            yield name, f"the collector recorded it as {record.status}"
        elif output not in present:
            yield name, "recorded as acquired, but not in the folder"


class CollectionSource(ImageSource):
    """The volumes of a collection folder. ``incomplete`` lists what is left out, each with the reason."""

    collected = True

    def __init__(self, folder: Path, layout: CollectionLayout) -> None:
        from dissect.target.filesystem import VirtualFilesystem  # noqa: PLC0415 -- as image_source, kept local

        self.image_path = folder
        self.members: list[Path] = []
        self.layout = layout
        self.incomplete: list[tuple[str, str]] = []
        #: By (volume, folded path): the host file of the unnamed stream, those of the named ones, the recorded MFT number.
        self._content: dict[tuple[str, str], Path] = {}
        self._streams: dict[tuple[str, str], dict[str, Path]] = {}
        self._inodes: dict[tuple[str, str], int] = {}
        #: By (volume, folded path, stream): the sha256 the collector recorded.
        self._recorded: dict[tuple[str, str, str | None], str] = {}
        mapped: list[tuple[str, str, Path]] = []
        records = read_records(folder, layout)
        letters: dict[str, str] = {}
        #: The computer the records name; None when they name none or several.
        self.hostname = _one_computer(records)
        files = list_files(folder)
        self.incomplete.extend(_unmet_records(records, set(files)))
        self.broken_seal = list(_broken_seal(folder, set(files)))
        taken: dict[tuple[str, str, str], list[tuple[str, CollectedFile]]] = {}
        for relative in files:
            top, _, rest = relative.partition("/")
            if not rest:
                continue
            if not _DRIVE.fullmatch(top):
                if top != "Kumade" and (top, reason := "not a drive folder") not in self.incomplete:
                    self.incomplete.append((top, reason))
                continue
            record = records.get(relative)
            if record is None:
                self.incomplete.append((relative, "no record gives its original path"))
            elif record.method in _NOT_CONTENT:
                self.incomplete.append((relative, f"holds a record of the file, not its content ({record.method})"))
            elif record.volume.casefold() != top.casefold():
                self.incomplete.append((relative, f"its record names another volume ({record.volume})"))
            else:
                key = f"drive-{top.lower()}"
                taken.setdefault((key, record.path.casefold(), (record.stream or "").casefold()), []).append((relative, record))
                letters.setdefault(top, key)
        for key, relative, record in self._without_collisions(taken):
            self._add(key, folder / relative, record, mapped)
        self._volumes = [
            VolumeRef(partition_key=key, index=index, fs_type=layout.fs_type, mount_hint=f"{letter.upper()}:")
            for index, (letter, key) in enumerate(sorted(letters.items()))
        ]
        self._filesystems = {volume.partition_key: VirtualFilesystem(case_sensitive=False) for volume in self._volumes}
        for key, original, host in mapped:
            self._filesystems[key].map_file(original, str(host))

    def _without_collisions(self, taken: dict[tuple[str, str, str], list[tuple[str, CollectedFile]]]) -> Iterator[tuple[str, str, CollectedFile]]:
        """``(volume, output file, record)`` of the files whose original path is theirs alone; the rest go to ``incomplete``."""
        #: The folders the records put files in; a file of the same name cannot be presented beside them.
        folders = {(key, "/".join(parts[:end])) for key, path, _ in taken for parts in [path.split("/")] for end in range(1, len(parts))}
        for (key, path, _), outputs in taken.items():
            if len(outputs) > 1 or (key, path) in folders:
                self.incomplete.extend((relative, "its original path collides with another record's") for relative, _record in outputs)
            else:
                yield key, *outputs[0]

    def _add(self, key: str, host: Path, record: CollectedFile, mapped: list[tuple[str, str, Path]]) -> None:
        folded = (key, record.path.casefold())
        stream = (record.stream or "").casefold()
        if record.sha256:
            self._recorded[(*folded, stream)] = record.sha256.lower()
        if folded not in self._content and folded not in self._streams:
            mapped.append((key, record.path, host))
        if record.stream:
            self._streams.setdefault(folded, {})[record.stream] = host
        else:
            self._content[folded] = host
        if record.inode is not None:
            self._inodes[folded] = record.inode

    def hash_mismatch(self, volume_key: str, source_path: str, stream: str | None) -> bool:
        """Whether the file read for ``source_path`` (``<path>:<stream>`` for a named stream) differs from the hash the collector recorded.

        A file without a recorded hash does not.
        """
        path = source_path.removesuffix(f":{stream}") if stream else source_path
        folded = (volume_key, path.strip("/").casefold())
        recorded = self._recorded.get((*folded, (stream or "").casefold()))
        host = self._host(VolumeRef(partition_key=volume_key, index=0, fs_type="", mount_hint=""), path, stream)
        return recorded is not None and host is not None and _sha256(self.image_path, host) != recorded

    def close(self) -> None:
        self._filesystems.clear()

    def _ref(self, volume_ref: VolumeRef, ref: FileRef) -> FileRef:
        folded = (volume_ref.partition_key, ref.path.strip("/").casefold())
        if ref.is_dir:
            return FileRef(path=ref.path, is_dir=True)
        host = self._content.get(folded)
        inode = self._inodes.get(folded)
        return FileRef(
            path=ref.path,
            is_dir=False,
            size=0 if host is None else host.stat().st_size,
            inode=None if inode is None else str(inode),
        )

    def iter_files(self, volume_ref: VolumeRef, pattern: str) -> Iterator[FileRef]:
        for ref in super().iter_files(volume_ref, pattern):
            yield self._ref(volume_ref, ref)

    def iter_tree(self, volume_ref: VolumeRef, directory: str) -> Iterator[FileRef]:
        for ref in super().iter_tree(volume_ref, directory):
            yield self._ref(volume_ref, ref)

    def _host(self, volume_ref: VolumeRef, path: str, stream: str | None) -> Path | None:
        folded = (volume_ref.partition_key, path.strip("/").casefold())
        if not stream:
            return self._content.get(folded)
        return next((host for name, host in self._streams.get(folded, {}).items() if name.casefold() == stream.casefold()), None)

    def iter_streams(self, volume_ref: VolumeRef, path: str, pattern: str, *, strict: bool = False) -> Iterator[str]:
        del strict
        for name in self._streams.get((volume_ref.partition_key, path.strip("/").casefold()), {}):
            if fnmatch.fnmatchcase(name.lower(), pattern.lower()):
                yield name

    def exists(self, volume_ref: VolumeRef, path: str, *, stream: str | None = None) -> bool:
        if stream is not None:
            return self._host(volume_ref, path, stream) is not None
        return super().exists(volume_ref, path)

    def open_file(self, volume_ref: VolumeRef, path: str, *, stream: str | None = None) -> BinaryIO:
        host = self._host(volume_ref, path, stream)
        if host is None:
            target = path if stream is None else f"{path}:{stream}"
            msg = f"E_EXTRACT_IO_FAILED: cannot read {target} on {volume_ref.partition_key}: the collection does not hold it"
            raise RuntimeError(msg)
        return open_member(self.image_path, host)

    def free_cluster_ranges(self, volume_ref: VolumeRef) -> list[tuple[int, int]]:
        msg = f"E_EXTRACT_IO_FAILED: a collection folder has no filesystem to read on {volume_ref.partition_key}"
        raise RuntimeError(msg)
