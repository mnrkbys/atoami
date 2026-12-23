# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The listings that a search verifies and walks with (``list_tree``, ``contains_link``, ``_artifact_files``) give what they gave before.

They were made faster (scandir entries and strings instead of a ``Path`` per entry, no ``realpath`` of a file whose way holds no link).
Each test builds a tree, asks the current code and a copy of the earlier implementation kept here, and compares the answers and the failures.
"""

from __future__ import annotations

import os
import stat
import sys
import time
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core import integrity
from atoami.core.integrity import UnreadableInputError, contains_link, list_tree, read_checked
from atoami.mcp import search_strings as search_module
from atoami.mcp.evidence_target import EvidenceTarget
from tests.mcp_evidence_harness import requires_rg, write_files

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

WINDOWS = sys.platform == "win32"

# --- the earlier implementations -------------------------------------------------------------------------------------


def _old_strict_children(root: Path) -> list[Path]:
    children: list[Path] = []
    pending = [root]
    while pending:
        directory = pending.pop()

        def read_directory(directory: Path = directory) -> None:
            with os.scandir(directory) as entries:
                for entry in entries:
                    child = Path(entry.path)
                    children.append(child)
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(child)

        read_checked(directory, read_directory)
    return children


def _old_list_tree(root: Path) -> list[tuple[str, str]]:
    def key(item: Path) -> str:
        return item.relative_to(root).as_posix()

    entries: list[tuple[str, str]] = []
    for child in sorted(_old_strict_children(root), key=key):
        read_checked(child, child.lstat)
        entries.append((child.relative_to(root).as_posix(), read_checked(child, partial(integrity._kind, child))))  # noqa: SLF001
    return entries


def _old_contains_link(root: Path) -> bool:
    top = root if root.is_absolute() else Path.cwd() / root
    return any(integrity._is_link(path) for path in (top, *top.parents)) or any(integrity._is_link(child) for child in top.rglob("*"))  # noqa: SLF001


def _old_artifact_files(root: Path) -> dict[str, Path]:
    real_root = Path(os.path.realpath(root))

    def refuse(exc: OSError) -> None:
        raise exc

    found: dict[str, Path] = {}
    for directory, _names, files in os.walk(real_root, onerror=refuse):
        for name in files:
            resolved = Path(os.path.realpath(Path(directory, name)))
            if resolved.is_file() and real_root in resolved.parents:
                found[resolved.relative_to(real_root).as_posix()] = resolved
    return found


# --- the current ones, called as the code calls them -----------------------------------------------------------------


def _target(root: Path) -> EvidenceTarget:
    return EvidenceTarget(
        case_dir=root.parent, case_id="c", host_id="h", artifact_id="a-001", artifact_type="file_collection", expected_sha256="0" * 64,
        root=root, derived_from=None, metadata={},
    )  # fmt: skip


def _new_artifact_files(root: Path) -> dict[str, Path]:
    budget = search_module._Budget(deadline=time.monotonic() + 3600, timeout_seconds=1)  # noqa: SLF001
    return search_module._artifact_files(_target(root), {}, budget)  # noqa: SLF001


def _outcome(call: Callable[[], Any]) -> tuple[str, Any]:
    """What a call gives, or the failure it raises (its kind, the path it names and why)."""
    try:
        return "ok", call()
    except UnreadableInputError as exc:
        return "unreadable", (str(exc.path), exc.reason)
    except Exception as exc:  # noqa: BLE001 -- the failure of either implementation is what is compared
        return type(exc).__name__, getattr(exc, "details", None) or getattr(exc, "error_code", None)


def _same_failure_or_result(old: tuple[str, Any], new: tuple[str, Any]) -> None:
    assert new == old


FILES = {
    "a.txt": "a",
    "B.txt": "b",
    "a-b.txt": "x",
    "a/b.txt": "x",
    "a/c d/e.bin": "x",
    "Zeta/é/ü.log": "x",
    "z/.hidden": "x",
    "empty": "",
    f"deep/{'/'.join(f'd{n}' for n in range(60))}/leaf.txt": "x",
}


def _tree(tmp_path: Path) -> Path:
    root = write_files(tmp_path / "root", FILES)
    (root / "emptydir").mkdir()
    (root / "a" / "hollow").mkdir()
    return root


def _links(root: Path) -> None:
    (root / "filelink").symlink_to(root / "a.txt")
    (root / "dirlink").symlink_to(root / "a", target_is_directory=True)
    (root / "broken").symlink_to(root / "nowhere")
    (root / "loop").symlink_to(root / "loop")
    outside = root.parent / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s", encoding="utf-8")
    (root / "out").symlink_to(outside, target_is_directory=True)
    (root / "a" / "up").symlink_to(root, target_is_directory=True)


# --- list_tree -------------------------------------------------------------------------------------------------------


def test_list_tree_of_a_plain_tree_is_what_it_was(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert list_tree(root, strict=True) == _old_list_tree(root)
    assert any(path.startswith("deep/d0/d1/") for path, _ in list_tree(root, strict=True))


@pytest.mark.skipif(WINDOWS, reason="needs symbolic links")
def test_list_tree_with_links_is_what_it_was(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    _links(root)
    listing = list_tree(root, strict=True)
    assert listing == _old_list_tree(root)
    assert dict(listing)["dirlink"] == "dir"
    assert dict(listing)["broken"] == "other"
    assert "dirlink/b.txt" not in dict(listing)  # a link to a directory is not entered


@pytest.mark.skipif(WINDOWS or os.geteuid() == 0, reason="needs a directory that cannot be listed")
def test_list_tree_with_a_directory_that_cannot_be_listed_fails_as_it_did(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    locked = root / "a" / "c d"
    locked.chmod(0)
    try:
        old = _outcome(lambda: _old_list_tree(root))
        new = _outcome(lambda: list_tree(root, strict=True))
    finally:
        locked.chmod(stat.S_IRWXU)
    assert old[0] == "unreadable"
    _same_failure_or_result(old, new)


def test_list_tree_of_a_missing_root_fails_as_it_did(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    old = _outcome(lambda: _old_list_tree(missing))
    assert old[0] == "unreadable"
    _same_failure_or_result(old, _outcome(lambda: list_tree(missing, strict=True)))


def test_list_tree_order_is_the_order_of_the_relative_names(tmp_path: Path) -> None:
    """``a-b.txt`` sorts before ``a/b.txt`` ('-' < '/'), and an upper-case name before a lower-case one."""
    root = _tree(tmp_path)
    names = [name for name, _ in list_tree(root, strict=True)]
    assert names == sorted(names)
    assert names.index("a-b.txt") < names.index("a/b.txt")
    assert names.index("B.txt") < names.index("a.txt")


# --- contains_link ---------------------------------------------------------------------------------------------------


def test_contains_link_of_a_plain_tree_is_what_it_was(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert contains_link(root) is _old_contains_link(root) is False


@pytest.mark.skipif(WINDOWS, reason="needs symbolic links")
@pytest.mark.parametrize("where", ["filelink", "a/deeplink", "deep/d0/d1/d2/link", "emptydir/broken"])
def test_contains_link_finds_a_link_anywhere_under_the_root(tmp_path: Path, where: str) -> None:
    root = _tree(tmp_path)
    (root / where).symlink_to(root / "a.txt")
    assert contains_link(root) is _old_contains_link(root) is True


@pytest.mark.skipif(WINDOWS, reason="needs symbolic links")
def test_contains_link_sees_a_link_on_the_way_to_the_root(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (tmp_path / "bridge").symlink_to(tmp_path, target_is_directory=True)
    assert contains_link(tmp_path / "bridge" / "root") is _old_contains_link(tmp_path / "bridge" / "root") is True


@pytest.mark.skipif(WINDOWS or os.geteuid() == 0, reason="needs a directory that cannot be listed")
def test_contains_link_passes_over_a_directory_that_cannot_be_listed(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / "a" / "c d" / "link").symlink_to(root / "a.txt")
    locked = root / "a" / "c d"
    locked.chmod(0)
    try:
        assert contains_link(root) is _old_contains_link(root) is False
    finally:
        locked.chmod(stat.S_IRWXU)


@pytest.mark.skipif(not WINDOWS, reason="junctions are made on Windows")
def test_contains_link_sees_a_junction(tmp_path: Path) -> None:
    import subprocess  # noqa: PLC0415

    root = _tree(tmp_path)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "junction"), str(root / "a")], check=True, capture_output=True)  # noqa: S603, S607
    assert contains_link(root) is _old_contains_link(root) is True


# --- the files of an artifact ----------------------------------------------------------------------------------------


def _listed(files: dict[str, Path]) -> dict[str, str]:
    return {name: str(path) for name, path in files.items()}


def test_artifact_files_of_a_plain_tree_are_what_they_were(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    new = _new_artifact_files(root)
    assert _listed(new) == _listed(_old_artifact_files(root))
    assert "deep/" + "/".join(f"d{n}" for n in range(60)) + "/leaf.txt" in new


@pytest.mark.skipif(WINDOWS, reason="needs symbolic links")
def test_artifact_files_with_links_are_what_they_were(tmp_path: Path) -> None:
    """A file reached through a link is reported once under its real name; what leads out of the artifact is left out."""
    root = _tree(tmp_path)
    _links(root)
    new = _new_artifact_files(root)
    assert _listed(new) == _listed(_old_artifact_files(root))
    assert "secret.txt" not in {Path(name).name for name in new}
    assert "filelink" not in new
    assert "a.txt" in new


@pytest.mark.skipif(WINDOWS, reason="needs symbolic links")
def test_artifact_files_of_a_root_reached_through_a_link_are_what_they_were(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (tmp_path / "bridge").symlink_to(root, target_is_directory=True)
    assert _listed(_new_artifact_files(tmp_path / "bridge")) == _listed(_old_artifact_files(tmp_path / "bridge"))


@pytest.mark.skipif(WINDOWS or os.geteuid() == 0, reason="needs a directory that cannot be listed")
def test_artifact_files_with_a_directory_that_cannot_be_listed_fail_as_they_did(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    locked = root / "a" / "c d"
    locked.chmod(0)
    try:
        old = _outcome(lambda: _old_artifact_files(root))
        new = _outcome(lambda: _new_artifact_files(root))
    finally:
        locked.chmod(stat.S_IRWXU)
    assert old[0] == "OSError" or old[0].endswith("Error")
    assert new[0] != "ok"


@pytest.mark.skipif(WINDOWS, reason="needs a FIFO")
def test_artifact_files_leave_out_what_is_not_a_regular_file(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    os.mkfifo(root / "pipe")
    new = _new_artifact_files(root)
    assert "pipe" not in new
    assert _listed(new) == _listed(_old_artifact_files(root))


def test_the_names_are_walked_without_a_path_per_entry(tmp_path: Path) -> None:
    """The walk hands out strings; a name is given only for a path that is its own real path."""
    root = _tree(tmp_path)
    budget = search_module._Budget(deadline=time.monotonic() + 3600, timeout_seconds=1)  # noqa: SLF001
    walked: Iterator[tuple[str, str | None]] = search_module._walk(root, budget)  # noqa: SLF001
    assert all(isinstance(path, str) and name is not None for path, name in walked)


def test_a_file_whose_way_holds_no_link_is_not_resolved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """For a plain tree each directory is resolved once and no file is; a link is what makes a file need ``realpath``."""
    root = _tree(tmp_path)
    resolved: list[str] = []
    real = os.path.realpath

    def counting(path: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- os.path.realpath's own signature
        resolved.append(os.fspath(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", counting)
    _new_artifact_files(root)
    assert all(Path(path).is_dir() for path in resolved)
    assert len(resolved) <= sum(1 for _ in root.rglob("*") if _.is_dir()) + 2
    if not WINDOWS:
        (root / "filelink").symlink_to(root / "a.txt")
        resolved.clear()
        _new_artifact_files(root)
        assert str(root / "filelink") in resolved


@pytest.mark.skipif(WINDOWS, reason="needs symbolic links")
@requires_rg
def test_a_directory_that_becomes_a_link_while_it_is_listed_is_not_read_through(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The root of the artifact is not left: ``sub`` was an empty directory when its parent was listed and is a link to outside when it is read."""
    from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, make_context, with_rg  # noqa: PLC0415
    from tests.mcp_harness import ok, write_case  # noqa: PLC0415

    root = write_files(tmp_path / "evidence" / "root", {"marker.txt": "inside"})
    (root / "sub").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("needle OUTSIDE-ARTIFACT\n", encoding="utf-8")
    write_case(
        tmp_path / "cases",
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "linux", "artifacts": [artifact_entry("file_collection-001", "file_collection", root)]}],
    )
    context = with_rg(make_context(tmp_path / "cases"), tmp_path)
    real = os.scandir

    def scandir(path: Any) -> Any:  # noqa: ANN401 -- os.scandir's own signature
        if os.fspath(path) == str(root / "sub"):
            (root / "sub").rmdir()
            (root / "sub").symlink_to(outside, target_is_directory=True)
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)

    body = ok(
        context, "search_strings", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "file_collection-001", "pattern": "OUTSIDE-ARTIFACT"}
    )

    assert body["items"] == []
    assert "secret.txt" not in _new_artifact_files(root)


@pytest.mark.skipif(WINDOWS, reason="needs symbolic links")
def test_a_directory_above_the_one_listed_that_becomes_a_link_is_not_read_through(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``a/b`` is still a directory when it is opened, but ``a`` has been made a link to outside: the file is not in the artifact."""
    root = write_files(tmp_path / "root", {"marker.txt": "inside"})
    (root / "a" / "b").mkdir(parents=True)
    outside = tmp_path / "outside"
    write_files(outside, {"b/secret.txt": "needle OUTSIDE-ARTIFACT\n"})
    expected = _old_artifact_files(root)
    real = os.scandir

    def scandir(path: Any) -> Any:  # noqa: ANN401 -- os.scandir's own signature
        if os.fspath(path) == str(root / "a" / "b"):
            (root / "a" / "b").rmdir()
            (root / "a").rmdir()
            (root / "a").symlink_to(outside, target_is_directory=True)
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)

    assert _listed(_new_artifact_files(root)) == _listed(expected) == {"marker.txt": str(root / "marker.txt")}
