# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The placement rules of a CyberChef list of files (docs/mcp/06-evidence-access.md「ファイルの並びの出力」, CCF-014), without Node.js."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pytest

from atoami.runners.files.cyberchef_files import CONFLICT, INVALID_NAME, Item, parse_name, place

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    "name",
    ["", "/", "\\a", "/a", "C:/a", "c:a", "a/../b", "..", ".", "a//b", "a\\\\b", "a/./b", "a\x00b", "a\x1fb", "a\x7fb", "x" * 256, "é" * 128],
)
def test_names_that_are_never_a_path_below_the_output(name: str) -> None:
    assert parse_name(name, 1, windows=False) is None


@pytest.mark.parametrize(
    "name",
    [
        "CON",
        "con.txt",
        "a/NUL",
        "COM1.x",
        "a<b",
        "d/a:b",
        'a"b',
        "a|b",
        "a?b",
        "a*b",
        "dir./x",
        "x ",
        "a/b.",
        "COM\u00b9.txt",
        "LPT\u00b2.txt",
        "CON .txt",
        "CONIN$",
        "CONOUT$",
        "nul.tar.gz",
        "COM3 ",
    ],
)
def test_names_that_windows_cannot_write_are_refused_only_on_windows(name: str) -> None:
    assert parse_name(name, 1, windows=True) is None
    assert parse_name(name, 1, windows=False) is not None


def test_a_trailing_separator_marks_an_empty_directory_and_nothing_else() -> None:
    assert parse_name("a/b/", 0, windows=False) == (("a", "b"), True)
    assert parse_name("a\\b\\", 0, windows=False) == (("a", "b"), True)
    assert parse_name("a/", 3, windows=False) is None  # a directory with content cannot be written
    assert parse_name("a/b", 3, windows=False) == (("a", "b"), False)
    assert parse_name("a//", 0, windows=False) is None  # only one trailing separator is the mark


def _items(tmp_path: Path, names: list[tuple[str, int]]) -> list[Item]:
    source = tmp_path / "source"
    source.mkdir()
    items = []
    for index, (name, size) in enumerate(names):
        (source / str(index)).write_bytes(b"x" * size)
        items.append(Item(index, name, size, source / str(index)))
    return items


@pytest.mark.parametrize(
    ("names", "written", "failed"),
    [
        ([("Dir/a", 1), ("dir/b", 1)], ["Dir/a"], {"dir/b": CONFLICT}),
        ([("a/b", 1), ("a", 1)], ["a/b"], {"a": CONFLICT}),
        ([("a", 1), ("a/b", 1)], ["a"], {"a/b": CONFLICT}),
        ([("a", 1), ("a", 1)], ["a"], {"a": CONFLICT}),
        ([("a", 1), ("A", 1)], ["a"], {"A": CONFLICT}),
        ([("p/q", 1), ("p/", 0)], ["p/q"], {}),
        ([("p/", 0), ("p/q", 1)], ["p/q"], {}),
        ([("p/", 0), ("P/", 0)], [], {"P/": CONFLICT}),
        ([("a", 1), ("a/", 0)], ["a"], {"a/": CONFLICT}),
        ([("a/", 0), ("a", 1)], [], {"a": CONFLICT}),
        ([("../a", 1), ("ok", 1)], ["ok"], {"../a": INVALID_NAME}),
        ([("d/", 5), ("ok", 1)], ["ok"], {"d/": INVALID_NAME}),
    ],
)
def test_the_rules_run_in_the_order_of_the_list(tmp_path: Path, names: list[tuple[str, int]], written: list[str], failed: dict[str, str]) -> None:
    out = tmp_path / "files"
    out.mkdir()

    placement = place(_items(tmp_path, names), out, windows=False)

    assert sorted(relative for relative, _ in placement.written) == sorted(written)
    assert {target["name"]: target["reason"] for target in placement.failures} == failed
    assert sorted(path.relative_to(out).as_posix() for path in out.rglob("*") if path.is_file()) == sorted(written)


def test_an_empty_directory_item_is_created_and_a_conflict_adds_nothing(tmp_path: Path) -> None:
    out = tmp_path / "files"
    out.mkdir()

    placement = place(_items(tmp_path, [("keep/", 0), ("x", 1), ("x/y/z", 1)]), out, windows=False)

    assert (out / "keep").is_dir()
    assert not (out / "x" / "y").exists()  # the refused item left no directory behind
    assert placement.failure_count == 1


def test_a_failure_target_names_are_cut_and_listed_up_to_a_hundred(tmp_path: Path) -> None:
    out = tmp_path / "files"
    out.mkdir()
    names = [("../" + "n" * 2000, 1)] + [(f"../b{index}", 1) for index in range(120)]

    placement = place(_items(tmp_path, names), out, windows=False)

    assert placement.failure_count == 121
    assert len(placement.failures) == 100
    assert len(placement.failures[0]["name"]) == 1024
    assert placement.dump_failures() == {"count": 121, "targets": placement.failures, "tool_messages": []}


def test_same_name_items_of_an_unzip_are_all_refused_and_the_others_written(tmp_path: Path) -> None:
    out = tmp_path / "files"
    out.mkdir()

    placement = place(_items(tmp_path, [("r.txt", 1), ("keep", 1), ("r.txt", 2)]), out, windows=False, same_name_ambiguous=True)

    assert [relative for relative, _ in placement.written] == ["keep"]
    assert [(target["name"], target["reason"]) for target in placement.failures] == [("r.txt", CONFLICT)] * 2
    assert not (out / "r.txt").exists()


def test_same_name_items_keep_the_first_in_other_operations(tmp_path: Path) -> None:
    out = tmp_path / "files"
    out.mkdir()

    placement = place(_items(tmp_path, [("r.txt", 1), ("r.txt", 2)]), out, windows=False)

    assert [relative for relative, _ in placement.written] == ["r.txt"]
    assert (out / "r.txt").read_bytes() == b"x"


@pytest.mark.skipif(sys.platform != "linux", reason="a 5,000-byte path is past Linux's PATH_MAX; other systems have other limits")
def test_a_path_the_filesystem_cannot_hold_is_that_items_invalid_name_and_leaves_no_directory(tmp_path: Path) -> None:
    out = tmp_path / "files"
    out.mkdir()
    deep = "/".join(["d" * 200] * 25) + "/f"  # every element is short; the path is past PATH_MAX (4096)

    placement = place(_items(tmp_path, [("ok", 1), (deep, 1), ("after", 1)]), out, windows=False)

    assert sorted(relative for relative, _ in placement.written) == ["after", "ok"]
    assert [(target["name"][:3], target["reason"]) for target in placement.failures] == [("ddd", INVALID_NAME)]
    assert sorted(path.name for path in out.iterdir()) == ["after", "ok"]  # the directories made on the way were removed again


@pytest.mark.parametrize("error", ["posix", "windows"])
def test_the_filesystems_own_name_too_long_error_is_the_items_invalid_name_on_any_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: str
) -> None:
    """The result of the filesystem decides, not a fixed length: ``ENAMETOOLONG`` and Windows' ``ERROR_FILENAME_EXCED_RANGE`` (206) are the item's; another failure is not."""
    import errno  # noqa: PLC0415

    def too_long(*_args: object, **_kwargs: object) -> None:
        exc = OSError(errno.ENAMETOOLONG, "name too long") if error == "posix" else OSError(errno.ENOENT, "too long")
        if error == "windows":
            exc.winerror = 206  # type: ignore[attr-defined]
        raise exc

    out = tmp_path / "files"
    out.mkdir()
    monkeypatch.setattr("atoami.runners.files.cyberchef_files.shutil.move", too_long)

    placement = place(_items(tmp_path, [("a/b", 1)]), out, windows=False)

    assert placement.written == []
    assert placement.failures[0]["reason"] == INVALID_NAME
    assert list(out.iterdir()) == []


def test_another_filesystem_failure_is_not_an_invalid_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import errno  # noqa: PLC0415

    def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EIO, "input/output error")

    out = tmp_path / "files"
    out.mkdir()
    monkeypatch.setattr("atoami.runners.files.cyberchef_files.shutil.move", broken)

    with pytest.raises(OSError, match="input/output error"):
        place(_items(tmp_path, [("a", 1)]), out, windows=False)
