# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Resolving the member files of a ``memory_dir`` artifact.

A memory image is analysed together with files that were collected beside it:
the page files supply paged-out memory, and a VMware ``.vmem`` is unreadable
without its ``.vmsn``/``.vmss`` metadata. Picking those apart lives here so the
capability runners only deal with normalization (docs/design/03-data-model.md 3.1.2).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

#: Files that are never the primary image even though they live in the directory.
COMPANION_NAMES = frozenset({"pagefile.sys", "swapfile.sys", "hiberfil.sys"})

#: Suffixes of side-car metadata for a VMware snapshot.
VMWARE_METADATA_SUFFIXES = (".vmss", ".vmsn")

#: Candidate suffixes for the primary image, most explicit first. Volatility itself
#: identifies the format from magic bytes, so this only decides which file in the
#: directory is handed over -- never how it is parsed.
#:
#: ``.lime.compressed`` is AVML's compressed format despite the name, and Volatility
#: can only open it where the snappy shared library is present (it is not on Windows
#: by default).  It stays a candidate anyway so an unreadable image fails as such
#: instead of as "no memory image found" (docs/design/03-data-model.md 3.1.2).
IMAGE_SUFFIX_TIERS: tuple[tuple[str, ...], ...] = (
    (".raw",),
    (".lime", ".lime.compressed", ".vmem"),
    (".mem", ".bin", ".dd", ".img", ".dmp", ".dump", ".core", ".crash", ""),
)

#: Page files in Windows' own creation order, used as their numbers only when the kernel's table cannot be read.
DEFAULT_SWAP_ORDER = ("pagefile.sys", "swapfile.sys")

#: Prefix of a kernel object path (``\??\C:\pagefile.sys``) that ``metadata.swap_files`` keys leave out.
_NT_PATH_PREFIX = "\\??\\"

#: Companions no currently shipped Volatility layer can read.
UNSUPPORTED_COMPANION_NAMES = frozenset({"hiberfil.sys"})

#: The Windows hibernation file: a companion beside another image, and the main image when there is no other (ADR-0228).
HIBERFIL_NAME = "hiberfil.sys"
#: The signatures LeechCore's hibernation reader accepts.
HIBERNATION_SIGNATURES = (b"HIBR", b"WAKE")

W_VMWARE_METADATA_MISSING = "W_MEMORY_VMWARE_METADATA_MISSING"
W_SWAP_INDEX_UNKNOWN = "W_MEMORY_SWAP_INDEX_UNKNOWN"
W_SWAP_TABLE_UNREADABLE = "W_MEMORY_SWAP_TABLE_UNREADABLE"
W_SWAP_FILE_UNMATCHED = "W_MEMORY_SWAP_FILE_UNMATCHED"
W_UNSUPPORTED_COMPANION = "W_INPUT_UNSUPPORTED_COMPANION"


@dataclass(frozen=True, slots=True)
class MemoryInputs:
    """The files of one ``memory_dir`` that are handed to Volatility."""

    image_path: Path
    #: Page files by page-file number: index 0 is what a PTE calls page file 0, and ``None`` is a number
    #: without a collected file, which Volatility leaves without a layer.
    swap_paths: tuple[Path | None, ...]


@dataclass(frozen=True, slots=True)
class PagingFile:
    """One element of the kernel's paging-file table (docs/design/08-runner-contract.md「ページファイルの表」)."""

    number: int
    #: Full kernel path (``\??\C:\pagefile.sys``); empty for the unnamed virtual store.
    name: str
    #: In pages.
    size: int


def require_memory_dir(artifact_dir: Path) -> None:
    """Raise the documented error when the artifact directory is absent."""
    if not artifact_dir.exists() or not artifact_dir.is_dir():
        msg = f"E_INPUT_NOT_FOUND: memory_dir not found or not directory: {artifact_dir}"
        raise FileNotFoundError(msg)


def resolve_memory_inputs(
    artifact_dir: Path,
    *,
    swap_files: Mapping[str, str] | None = None,
    warnings: list[str] | None = None,
) -> MemoryInputs:
    """Resolve the primary image inside ``artifact_dir``; the page files are placed later by :func:`place_swap_files`.

    A file ``swap_files`` names is a page file whatever it is called, so it is never a candidate for the image. With no
    other candidate, ``hiberfil.sys`` is the image (ADR-0228).
    """
    require_memory_dir(artifact_dir)
    collected: list[str] = [] if warnings is None else warnings

    entries = [entry for entry in sorted(artifact_dir.iterdir()) if entry.is_file()]
    mapped = {name.lower() for name in (swap_files or {}).values()}
    image_path = _select_primary_image([entry for entry in entries if entry.name.lower() not in mapped], artifact_dir=artifact_dir)
    _warn_missing_vmware_metadata(image_path, entries=entries, warnings=collected)
    _warn_unsupported_companions([entry for entry in entries if entry != image_path], warnings=collected)
    return MemoryInputs(image_path=image_path, swap_paths=())


def is_hibernation_image(image_path: Path, *, read_from: Path | None = None) -> bool:
    """Whether a main image is a hibernation main image: ``hiberfil.sys``, or a file that starts as a hibernation file (3.1.2).

    The name is the image's own; ``read_from`` is where its signature is read, for a caller that resolves the file inside the
    artifact first. A file that cannot be read is not one here; whatever reads it next reports that.
    """
    if image_path.name.lower() == HIBERFIL_NAME:
        return True
    try:
        with (read_from or image_path).open("rb") as handle:
            return handle.read(4) in HIBERNATION_SIGNATURES
    except OSError:
        return False


def has_hibernation_main_image(
    artifact_dir: Path, *, swap_files: Mapping[str, str] | None = None, resolve: Callable[[Path], Path] | None = None
) -> bool:
    """Whether the main image of a ``memory_dir`` is a hibernation one; ``False`` when no main image can be decided.

    ``resolve`` gives where the image really is, refusing one outside the artifact; the MCP paths pass it, so that no
    byte outside the artifact is read.
    """
    try:
        image_path = resolve_memory_inputs(artifact_dir, swap_files=swap_files, warnings=[]).image_path
    except (OSError, ValueError):
        return False
    return is_hibernation_image(image_path, read_from=None if resolve is None else resolve(image_path))


#: The page files of a ``memory_dir`` by name; ``metadata.swap_files`` adds the ones collected under another name.
PAGE_FILE_NAMES = ("pagefile.sys", "swapfile.sys")


def scanned_files(artifact_dir: Path, *, swap_files: Mapping[str, str] | None = None) -> list[Path]:
    """The files the strings extraction scans: the main image, the page files in path order, then ``hiberfil.sys``.

    ``.vmsn`` and ``.vmss`` are never scanned, and the page files' table is not read: a string's position does
    not depend on the number a page file has (docs/design/08-runner-contract.md, the PstringsRunner section).
    ``search_strings`` returns the positions of these files, and the ad-hoc ``string_mappings`` accepts no others. A
    ``hiberfil.sys`` that ``swap_files`` names is a page file, and comes among them.
    """
    image = resolve_memory_inputs(artifact_dir, swap_files=swap_files, warnings=[]).image_path
    page_names = {*PAGE_FILE_NAMES, *(name.lower() for name in (swap_files or {}).values())}
    page_files = sorted(entry for entry in artifact_dir.iterdir() if entry.is_file() and entry != image and entry.name.lower() in page_names)
    hibernation = sorted(
        entry
        for entry in artifact_dir.iterdir()
        if entry.is_file() and entry.name.lower() == HIBERFIL_NAME and entry != image and entry not in page_files
    )
    return [image, *page_files, *hibernation]


def _suffix_of(path: Path) -> str:
    """Return the lowercase suffix used for tier matching (``.lime.compressed`` counts as one)."""
    lowered = path.name.lower()
    if lowered.endswith(".lime.compressed"):
        return ".lime.compressed"
    return path.suffix.lower()


def _is_companion(path: Path) -> bool:
    lowered = path.name.lower()
    return lowered in COMPANION_NAMES or path.suffix.lower() in VMWARE_METADATA_SUFFIXES


def _select_primary_image(entries: list[Path], *, artifact_dir: Path) -> Path:
    """Pick the one image file, or fail loudly when the choice is not unambiguous."""
    candidates = [entry for entry in entries if not _is_companion(entry)]
    for tier in IMAGE_SUFFIX_TIERS:
        matches = [entry for entry in candidates if _suffix_of(entry) in tier]
        if not matches:
            continue
        if len(matches) > 1:
            names = ", ".join(entry.name for entry in matches)
            # Choosing one by an arbitrary rule would silently analyse the wrong
            # evidence, so an ambiguous directory is an input error, not a default.
            msg = f"E_INPUT_AMBIGUOUS_MEMORY_IMAGE: several memory images in {artifact_dir}: {names}"
            raise ValueError(msg)
        return matches[0]

    hibernation = [entry for entry in entries if entry.name.lower() == HIBERFIL_NAME]
    if len(hibernation) > 1:
        names = ", ".join(entry.name for entry in hibernation)
        msg = f"E_INPUT_AMBIGUOUS_MEMORY_IMAGE: several hibernation files in {artifact_dir}: {names}"
        raise ValueError(msg)
    if hibernation:
        return hibernation[0]

    msg = f"E_INPUT_NOT_FOUND: no memory image found in {artifact_dir}"
    raise FileNotFoundError(msg)


def _warn_missing_vmware_metadata(image_path: Path, *, entries: list[Path], warnings: list[str]) -> None:
    """Warn when a ``.vmem`` has no side-car metadata beside it.

    Volatility only logs a warning in that case and carries on treating the file as
    a flat image, which yields wrong or empty results rather than a failure.
    """
    if image_path.suffix.lower() != ".vmem":
        return
    expected = {(image_path.stem + suffix).lower() for suffix in VMWARE_METADATA_SUFFIXES}
    if any(entry.name.lower() in expected for entry in entries):
        return
    names = " / ".join(image_path.stem + suffix for suffix in VMWARE_METADATA_SUFFIXES)
    warnings.append(f"{W_VMWARE_METADATA_MISSING}: {image_path.name} has no {names} beside it")


def _warn_unsupported_companions(entries: list[Path], *, warnings: list[str]) -> None:
    warnings.extend(
        f"{W_UNSUPPORTED_COMPANION}: {entry.name} is not analysable by Volatility 3"
        for entry in entries
        if entry.name.lower() in UNSUPPORTED_COMPANION_NAMES
    )


def place_swap_files(
    inputs: MemoryInputs,
    *,
    table: Sequence[PagingFile] | None,
    swap_files: Mapping[str, str] | None,
    warnings: list[str],
) -> MemoryInputs:
    """Place the page files of ``inputs.image_path``'s directory at their page-file numbers.

    Volatility resolves a swapped PTE through ``swap_layers<n>`` where ``n`` is the page-file number stored in
    the entry, so the position on the command line is the mapping itself: getting it wrong reads the wrong file
    without any error. The numbers come from the kernel's table; ``None`` for the table means it could not be
    read (docs/design/03-data-model.md 3.1.2).
    """
    entries = [entry for entry in sorted(inputs.image_path.parent.iterdir()) if entry.is_file()]
    by_name = {entry.name.lower(): entry for entry in entries}
    if table is None:
        return replace(inputs, swap_paths=_default_order(by_name, warnings=warnings))

    mapping = {_path_key(path): name.lower() for path, name in (swap_files or {}).items()}
    names = [_file_name(item.name) for item in table]
    placed: dict[int, Path] = {}
    claimed: set[str] = set()

    for item in table:
        explicit = mapping.get(_path_key(item.name))
        if explicit is not None and explicit in by_name:
            placed[item.number] = by_name[explicit]
            claimed.add(explicit)
    for item in table:
        file_name = _file_name(item.name)
        # An element the mapping names stays empty when its file is missing: falling back to the file name could
        # place another file there. Two elements with one file name (``C:\pagefile.sys`` and ``D:\pagefile.sys``)
        # cannot be told apart by it.
        if item.number in placed or _path_key(item.name) in mapping or not file_name or names.count(file_name) > 1 or file_name in claimed:
            continue
        if file_name in by_name:
            placed[item.number] = by_name[file_name]
            claimed.add(file_name)

    candidates = {name for name in DEFAULT_SWAP_ORDER if name in by_name} | {name for name in mapping.values() if name in by_name}
    unmatched = sorted(candidates - claimed)
    table_paths = {_path_key(item.name) for item in table}
    # A mapping that is not used: its path is not in the table, or the file it names is not in the directory.
    unused_paths = sorted(path for path, name in (swap_files or {}).items() if _path_key(path) not in table_paths or name.lower() not in by_name)
    if unmatched or unused_paths:
        warnings.append(_unmatched_warning(table, by_name=by_name, unmatched=unmatched, unused_paths=unused_paths))

    size = max(placed, default=-1) + 1
    return replace(inputs, swap_paths=tuple(placed.get(number) for number in range(size)))


def _default_order(by_name: Mapping[str, Path], *, warnings: list[str]) -> tuple[Path | None, ...]:
    """The fixed order of Windows' own creation, used when the table cannot be read."""
    warnings.append(f"{W_SWAP_TABLE_UNREADABLE}: the kernel's paging-file table could not be read, so the default page file order is used")
    present = [name for name in DEFAULT_SWAP_ORDER if name in by_name]
    if present and present[0] != DEFAULT_SWAP_ORDER[0]:
        # Only a secondary page file was collected; its number cannot be derived, and
        # passing it as index 0 would attribute another page file's contents to it.
        warnings.append(
            f"{W_SWAP_INDEX_UNKNOWN}: {present[0]} was collected without {DEFAULT_SWAP_ORDER[0]}, so no swap layer is used",
        )
        return ()
    return tuple(by_name[name] for name in present)


def _path_key(path: str) -> str:
    """The comparison form of a table path: no ``\\??\\`` prefix, case-insensitive."""
    return path.removeprefix(_NT_PATH_PREFIX).lower()


def _file_name(path: str) -> str:
    return path.rsplit("\\", 1)[-1].lower()


def _unmatched_warning(
    table: Sequence[PagingFile],
    *,
    by_name: Mapping[str, Path],
    unmatched: Sequence[str],
    unused_paths: Sequence[str],
) -> str:
    """The warning with everything an examiner needs to write ``metadata.swap_files``: the whole table and the leftover files."""
    details = {
        "table": [{"number": item.number, "path": item.name, "size": item.size} for item in table],
        "unmatched_files": [{"name": by_name[name].name, "size": by_name[name].stat().st_size} for name in unmatched],
        "unused_swap_files_paths": list(unused_paths),
    }
    return f"{W_SWAP_FILE_UNMATCHED}: page files matched to no element of the kernel's paging-file table: {json.dumps(details, ensure_ascii=False)}"
