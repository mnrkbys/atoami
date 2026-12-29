# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Collection layouts and the collector's records for ``collection_dir`` (docs/design/15-disk-image-extraction.md 15.13).

The folder is untrusted: files are found by listing it, and the records are only looked up for a file that was found.
No path written in a record is ever opened.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict

from atoami.vocabulary import HostOS

if TYPE_CHECKING:
    from collections.abc import Callable
    from io import BufferedReader

E_UNKNOWN = "E_COLLECTION_LAYOUT_UNKNOWN"
E_UNSAFE = "E_COLLECTION_UNSAFE_ENTRY"
#: Relative to the working directory, like the extraction profiles.
DEFAULT_LAYOUTS_DIR = Path("config/collection_layouts")
#: The version of each record reader, part of the layout fingerprint. Raise it when a reader maps a file differently.
_READER_VERSIONS = {"kumade": 1}


class _Detect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    require_paths: list[str]


class _Volumes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    drive_letter_folders: bool
    other_folder_patterns: list[str] = []


class CollectionLayout(BaseModel):
    """One collector's output layout."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"]
    name: str
    os: HostOS
    fs_type: str
    detect: _Detect
    volumes: _Volumes
    records: Literal["kumade"]
    fingerprint: str = ""


@dataclass(frozen=True)
class CollectedFile:
    """What the records say about one file of the collection."""

    volume: str
    #: The path on that volume, with ``/`` separators and no leading one.
    path: str
    stream: str | None
    sha256: str | None
    method: str | None
    status: str | None
    #: The MFT record number, where the collector recorded one.
    inode: int | None
    #: The computer name the record carries, if any.
    computer: str | None = None


def load_layouts(directory: Path) -> list[CollectionLayout]:
    """Every ``*.yaml`` layout of ``directory``, each with the fingerprint of its file and its reader."""
    layouts = []
    for path in sorted(directory.glob("*.yaml")):
        data = path.read_bytes()
        layout = CollectionLayout.model_validate(yaml.safe_load(data))
        layout.fingerprint = f"{hashlib.sha256(data).hexdigest()}:{_READER_VERSIONS[layout.records]}"
        layouts.append(layout)
    return layouts


def list_files(folder: Path) -> list[str]:
    """The relative POSIX paths of the files under ``folder``; a link, a special file or a case clash is refused."""
    files: list[str] = []
    pending = [folder]
    while pending:
        directory = pending.pop()
        seen: dict[str, str] = {}
        with os.scandir(directory) as entries:
            for entry in entries:
                relative = Path(entry.path).relative_to(folder).as_posix()
                if other := seen.get(entry.name.casefold()):
                    msg = f"{E_UNSAFE}: two names differ only in case: {other} and {entry.name} in {directory}"
                    raise ValueError(msg)
                seen[entry.name.casefold()] = entry.name
                if entry.is_symlink() or os.path.isjunction(entry.path):
                    msg = f"{E_UNSAFE}: the folder holds a link: {relative}"
                    raise ValueError(msg)
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    files.append(relative)
                else:
                    msg = f"{E_UNSAFE}: the folder holds a special file: {relative}"
                    raise ValueError(msg)
    return sorted(files)


def _is_direct_regular_file(folder: Path, path: Path, descriptor: int) -> bool:
    """Whether ``descriptor`` is the regular file named ``path`` itself, reached through no link below ``folder``."""
    opened = os.fstat(descriptor)
    direct = os.path.realpath(path) == os.path.join(os.path.realpath(folder), os.path.relpath(path, folder))  # noqa: PTH118 -- compared as strings
    return direct and stat.S_ISREG(opened.st_mode) and os.path.samestat(opened, os.lstat(path))


def open_member(folder: Path, path: Path) -> BufferedReader:
    """Open a file of the collection for reading, refusing it when a link leads to it now, whatever the listing saw (15.13)."""
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    stream = os.fdopen(descriptor, "rb")
    safe = False
    try:
        safe = _is_direct_regular_file(folder, path, descriptor)
    finally:
        if not safe:
            stream.close()
    if not safe:
        msg = f"{E_UNSAFE}: the folder holds a link or a special file: {path}"
        raise ValueError(msg)
    return stream


def read_member(folder: Path, name: str) -> str:
    """The text of one record file, opened as :func:`open_member` opens it."""
    with open_member(folder, folder / name) as stream:
        return stream.read().decode("utf-8-sig")


def detect_layout(folder: Path, layouts: list[CollectionLayout]) -> CollectionLayout:
    """The one layout whose ``require_paths`` are all files of ``folder``; none and several are both refused."""
    files = set(list_files(folder))
    matched = [layout for layout in layouts if files.issuperset(layout.detect.require_paths)]
    if len(matched) != 1:
        names = ", ".join(layout.name for layout in matched) or "none"
        msg = f"{E_UNKNOWN}: exactly one collection layout must match the folder, matched: {names}"
        raise ValueError(msg)
    return matched[0]


def _json(folder: Path, name: str) -> Any:  # noqa: ANN401 -- a JSON document
    try:
        return json.loads(read_member(folder, name))
    except (OSError, ValueError) as exc:
        msg = f"{E_UNKNOWN}: {name} could not be read: {exc}"
        raise ValueError(msg) from exc


def _require_version(document: object, name: str) -> None:
    version = document.get("SchemaVersion") if isinstance(document, dict) else None
    if version != 1:
        msg = f"{E_UNKNOWN}: {name} has SchemaVersion {version!r}; only 1 is read"
        raise ValueError(msg)


def _read_kumade(folder: Path) -> dict[str, CollectedFile]:
    _require_version(_json(folder, "Kumade/Run.json"), "Kumade/Run.json")
    plan = _json(folder, "Kumade/Plan.json")
    _require_version(plan, "Kumade/Plan.json")
    name = "Kumade/Manifest.jsonl"
    records: dict[str, CollectedFile] = {}
    try:
        planned = {item["Id"]: item for item in plan["Files"]}
        if len(planned) != len(plan["Files"]):
            msg = f"{E_UNKNOWN}: Kumade/Plan.json names one Id twice"
            raise ValueError(msg)
        for number, line in enumerate(read_member(folder, name).split("\n"), start=1):
            if not line.strip():
                continue
            row = json.loads(line)
            _require_version(row, f"{name} line {number}")
            output = row["RelativeOutputPath"] or ""
            item = planned.get(row["ObservationId"])
            if item is None:
                continue
            source_id = item["SourceId"]
            relative = item["RelativePath"].replace("\\", "/").lstrip("/")
            identity = str(row.get("SourceFileId") or "")
            if output and output.replace("\\", "/") in records:
                msg = f"{E_UNKNOWN}: {name} line {number} names an output file a second time"
                raise ValueError(msg)
            # A row without an output file is a failed acquisition; it is kept under a key no file can have.
            records[output.replace("\\", "/") if output else f"//{number}"] = CollectedFile(
                volume=source_id,
                path=relative,
                stream=item.get("Stream") or None,
                sha256=row.get("SHA-256") or None,
                method=row.get("Method"),
                status=row.get("Status"),
                inode=int(identity.removeprefix("ntfs-record:")) if identity.startswith("ntfs-record:") else None,
                computer=row.get("Computer") or None,
            )
    except (OSError, KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        msg = f"{E_UNKNOWN}: the records of the collection are incomplete or broken: {type(exc).__name__}: {exc}"
        raise ValueError(msg) from exc
    return records


_READERS: dict[str, Callable[[Path], dict[str, CollectedFile]]] = {"kumade": _read_kumade}


def read_records(folder: Path, layout: CollectionLayout) -> dict[str, CollectedFile]:
    """The collector's records, keyed by the path of the output file relative to ``folder``."""
    return _READERS[layout.records](folder)


def check_collection(folder: Path, layouts_dir: Path = DEFAULT_LAYOUTS_DIR) -> CollectionLayout:
    """What registering a ``collection_dir`` requires: exactly one layout, readable records and no unsafe entry."""
    if not folder.is_dir():
        msg = f"E_INPUT_TYPE_MISMATCH: artifact type collection_dir requires a directory: {folder}"
        raise ValueError(msg)
    layout = detect_layout(folder, load_layouts(layouts_dir))
    read_records(folder, layout)
    return layout
