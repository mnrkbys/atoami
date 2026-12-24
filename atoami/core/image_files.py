# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The files a disk image reader opens (ADR-0248).

A ``disk_image`` is registered by one path, but a reader may open more than that file: the later segments of an E01, the
``.002`` of a split raw image, the extents and the parent of a VMDK, the backing file of a qcow2. The hash ``case.yaml``
records has to cover all of them, so the set is taken from the reader itself, by recording the files it opens while it is
constructed. A table of per-format naming rules would repeat what the reader does and drift from it, which is the gap this
module closes.

This module is a leaf below ``core.case``: the registered hash, the verification and the extractor all ask it.
"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from atoami.core.integrity import read_checked

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from types import FrameType


class ImageOpenError(RuntimeError):
    """Raised when the disk image container cannot be opened."""


class UnverifiedImageFileError(ValueError):
    """The image reader opened a file that the verification did not cover (``E_INPUT_HASH_MISMATCH``)."""


def absolute(path: str | os.PathLike[str]) -> Path:
    """``path`` anchored at the working directory, and otherwise as the reader wrote it.

    A ``..`` is kept and no link is followed: the operating system resolves a link before the ``..`` after it, so folding the ``..``
    first can name a different file from the one that was opened.
    """
    return Path(path).absolute()


_state = threading.local()
_hook_lock = threading.Lock()
_hook_installed = False


def _importing() -> bool:
    """Whether the calling thread is inside an import: a module imported on first use reads its own files and data (a time zone database), and no reader opens an image from there."""
    frame: FrameType | None = sys._getframe(2)  # noqa: SLF001 -- the audit hook's caller; there is no public way to look at the stack
    while frame is not None:
        if frame.f_code.co_filename.startswith("<frozen importlib"):
            return True
        frame = frame.f_back
    return False


def _audit(event: str, args: tuple[Any, ...]) -> None:
    recorder = getattr(_state, "recorder", None)
    if recorder is None or event != "open" or _importing():
        return
    path, _mode, flags = args
    # ``flags`` is the ``os.open`` flag word; a file opened for writing is not something a reader reads.
    if not isinstance(path, (str, os.PathLike)) or (isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR)):
        return
    recorder.append(str(absolute(os.fspath(path))))


def _install_hook() -> None:
    global _hook_installed  # noqa: PLW0603 -- an audit hook cannot be removed, so it is installed once
    with _hook_lock:
        if not _hook_installed:
            sys.addaudithook(_audit)
            _hook_installed = True


@contextlib.contextmanager
def recording_opens() -> Iterator[list[str]]:
    """Collect the paths this thread opens for reading inside the ``with`` block; the list fills as the block runs.

    Only the calling thread is recorded: other threads of a server process open their own files at the same time.
    """
    _install_hook()
    recorded: list[str] = []
    previous = getattr(_state, "recorder", None)
    _state.recorder = recorded
    try:
        yield recorded
    finally:
        _state.recorder = previous


def _members(names: Iterable[Path], *, primary: Path) -> list[Path]:
    """The logical members among the names the reader opened: one name for the registered path and the name the reader resolved it to.

    A reader opens the registered path to detect the format and then, for some formats, reopens the same file under the name it
    resolved it to (a registered symlink, or a path through a linked directory). That second open is not another member. Nothing else
    is merged: two segment names that lead to one file (hard links, or a symlink to another segment) are two members, because the
    reader reads both. Where that cannot be told apart (the registered path is reached through a link and two other names lead to the
    same file) the image is refused rather than guessed at.
    """
    unique = sorted(set(names))
    primary_real = os.path.realpath(primary)
    if primary_real == str(primary):
        return unique
    aliases = [name for name in unique if name != primary and os.path.realpath(name) == primary_real]
    if len(aliases) > 1:
        listed = ", ".join(str(name) for name in aliases)
        msg = f"E_IMAGE_OPEN_FAILED: the image {primary} is reached through a link and the reader opened several names for the same file ({listed}); register the image by its real path"
        raise ImageOpenError(msg)
    return [name for name in unique if name not in aliases]


def opened_files(recorded: Iterable[str], *, image_path: Path) -> list[Path]:
    """The files among ``recorded`` that belong to the image: the regular files the reader opened, one name per logical member, sorted by path.

    What the interpreter reads to import a module is left out when it is recorded (by where it was asked from, not by where the file is), so
    nothing the reader opened is dropped for being stored near the interpreter. The registered path is always among them; a reader that
    did not open it is not reading the image that was named.
    """
    primary = absolute(image_path)
    found = {Path(path) for path in recorded if Path(path).is_file()}
    if primary not in found:
        msg = f"E_IMAGE_OPEN_FAILED: the image reader did not open the registered path: {image_path}"
        raise ImageOpenError(msg)
    return _members(found, primary=primary)


def compare_with_verified(recorded: Iterable[str], covered: Iterable[Path], *, image_path: Path) -> tuple[list[Path], list[Path]]:
    """``(opened but not verified, verified but not opened)``, comparing the logical members and not the names the reader reached them by."""
    primary = absolute(image_path)
    opened = set(_members({Path(path) for path in recorded if Path(path).is_file()}, primary=primary))
    verified = set(_members({absolute(file) for file in covered}, primary=primary))
    return sorted(opened - verified), sorted(verified - opened)


def open_container(image_path: Path) -> Any:  # noqa: ANN401 -- a dissect.target container
    """Open ``image_path`` as a ``dissect.target`` container, with the image errors the extract stage reports."""
    from dissect.target import container  # noqa: PLC0415 -- keep the dissect import local
    from dissect.target.exceptions import ContainerError  # noqa: PLC0415

    try:
        return container.open(image_path)
    except ContainerError as exc:
        if str(exc).startswith("Failed to detect container"):
            msg = f"E_IMAGE_UNSUPPORTED_CONTAINER: unsupported disk image container: {image_path}"
        else:
            msg = f"E_IMAGE_OPEN_FAILED: cannot open disk image {image_path}: {exc}"
        raise ImageOpenError(msg) from exc
    except Exception as exc:
        msg = f"E_IMAGE_OPEN_FAILED: cannot open disk image {image_path}: {exc}"
        raise ImageOpenError(msg) from exc


def close_container(handle: Any) -> None:  # noqa: ANN401 -- a dissect.target container
    """Close a container and every file it holds open."""
    close = getattr(handle, "close", None)
    if callable(close):
        close()
    for segment in getattr(handle, "_fhs", ()):  # dissect's split raw container closes nothing itself
        segment.close()


def image_file_set(image_path: Path) -> list[Path]:
    """The files the reader opens for ``image_path``, as absolute paths in path order (the image's own path among them).

    Opens the image and closes it again; the volumes are not read.
    """
    # A file that cannot be read is unreadable evidence (``E_INPUT_UNREADABLE``, ADR-0109), not an image that failed to open.
    read_checked(image_path, lambda: image_path.open("rb").close())
    with recording_opens() as recorded:
        close_container(open_container(image_path))
    return opened_files(recorded, image_path=image_path)


def entry_key(file: Path, image_path: Path) -> str:
    """How an image file is named in the table and the fold: relative to the image's directory when it is inside it, else as opened.

    A segment beside the image keeps its name when the directory is moved; any other file (a VMDK parent) is named by where it is, as
    ``/``-separated text, with a ``..`` kept as written. A name that goes through a ``..`` is never shortened into a relative one.
    """
    directory = absolute(image_path).parent
    opened = absolute(file)
    try:
        relative = opened.relative_to(directory)
    except ValueError:
        return opened.as_posix()
    return opened.as_posix() if ".." in relative.parts else PurePosixPath(*relative.parts).as_posix()


def file_from_key(key: str, image_path: Path) -> Path:
    """The inverse of :func:`entry_key`."""
    directory = absolute(image_path).parent
    return Path(key) if PurePosixPath(key).is_absolute() or Path(key).is_absolute() else directory.joinpath(*PurePosixPath(key).parts)
