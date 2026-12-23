# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Placing the page files of a memory_dir by the kernel's table (docs/design/14-quality-and-ops.md 14.20 PGF-001 to PGF-004).

The table is the plugin's output replaced by fixed data, because the memory images are not in the repository.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from atoami.runners.memory.inputs import PagingFile, place_swap_files, resolve_memory_inputs

if TYPE_CHECKING:
    from pathlib import Path

STANDARD = (
    PagingFile(0, "\\??\\C:\\pagefile.sys", 4096),
    PagingFile(1, "\\??\\C:\\swapfile.sys", 2048),
    PagingFile(2, "", 512),
)


def _place(
    tmp_path: Path,
    files: tuple[str, ...],
    table: tuple[PagingFile, ...] | None,
    swap_files: dict[str, str] | None = None,
) -> tuple[list[str | None], list[str]]:
    memory_dir = tmp_path / "memory_dir-001"
    memory_dir.mkdir()
    (memory_dir / "memory.raw").write_bytes(b"image")
    for name in files:
        (memory_dir / name).write_bytes(b"page-file-bytes")
    warnings: list[str] = []
    inputs = place_swap_files(
        resolve_memory_inputs(memory_dir, swap_files=swap_files, warnings=warnings), table=table, swap_files=swap_files, warnings=warnings
    )
    return [None if path is None else path.name for path in inputs.swap_paths], warnings


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (("pagefile.sys", "swapfile.sys"), ["pagefile.sys", "swapfile.sys"]),
        (("PageFile.SYS", "SWAPFILE.sys"), ["PageFile.SYS", "SWAPFILE.sys"]),
        # Only swapfile.sys was collected: it is still number 1, and number 0 is left empty.
        (("swapfile.sys",), [None, "swapfile.sys"]),
        (("pagefile.sys",), ["pagefile.sys"]),
        ((), []),
    ],
)
def test_the_files_are_placed_at_the_numbers_of_the_standard_table(tmp_path: Path, files: tuple[str, ...], expected: list[str | None]) -> None:
    placed, warnings = _place(tmp_path, files, STANDARD)

    assert placed == expected
    assert warnings == []


def test_a_table_with_gaps_in_its_numbers_leaves_the_gaps_empty(tmp_path: Path) -> None:
    table = (PagingFile(1, "\\??\\C:\\pagefile.sys", 10), PagingFile(4, "\\??\\C:\\swapfile.sys", 10))

    placed, warnings = _place(tmp_path, ("pagefile.sys", "swapfile.sys"), table)

    assert placed == [None, "pagefile.sys", None, None, "swapfile.sys"]
    assert warnings == []


def test_a_page_file_that_is_in_no_table_element_is_not_passed_and_the_warning_carries_the_table(tmp_path: Path) -> None:
    table = (PagingFile(0, "\\??\\C:\\pagefile.sys", 4096),)

    placed, warnings = _place(tmp_path, ("pagefile.sys", "swapfile.sys"), table)

    assert placed == ["pagefile.sys"]
    (warning,) = warnings
    assert warning.startswith("W_MEMORY_SWAP_FILE_UNMATCHED")
    details = json.loads(warning.partition(": page files matched to no element of the kernel's paging-file table: ")[2])
    assert details["table"] == [{"number": 0, "path": "\\??\\C:\\pagefile.sys", "size": 4096}]
    assert details["unmatched_files"] == [{"name": "swapfile.sys", "size": len(b"page-file-bytes")}]


def test_two_elements_with_one_file_name_cannot_be_told_apart_by_it(tmp_path: Path) -> None:
    table = (PagingFile(0, "\\??\\C:\\pagefile.sys", 10), PagingFile(1, "\\??\\D:\\pagefile.sys", 10))

    placed, warnings = _place(tmp_path, ("pagefile.sys",), table)

    assert placed == []
    assert [warning.split(":")[0] for warning in warnings] == ["W_MEMORY_SWAP_FILE_UNMATCHED"]


def test_a_swap_files_path_that_is_not_in_the_table_is_reported(tmp_path: Path) -> None:
    placed, warnings = _place(tmp_path, ("pagefile.sys", "pagefile_e.sys"), STANDARD, {"E:\\pagefile.sys": "pagefile_e.sys"})

    assert placed == ["pagefile.sys"]
    (warning,) = warnings
    assert warning.startswith("W_MEMORY_SWAP_FILE_UNMATCHED")
    assert '"unused_swap_files_paths": ["E:\\\\pagefile.sys"]' in warning


TWO_DRIVES = (PagingFile(0, "\\??\\C:\\pagefile.sys", 10), PagingFile(1, "\\??\\D:\\pagefile.sys", 10))


def test_swap_files_maps_both_elements_of_a_table_with_one_file_name_twice(tmp_path: Path) -> None:
    mapping = {"C:\\pagefile.sys": "pagefile.sys", "D:\\pagefile.sys": "pagefile_d.sys"}

    placed, warnings = _place(tmp_path, ("pagefile.sys", "pagefile_d.sys"), TWO_DRIVES, mapping)

    assert placed == ["pagefile.sys", "pagefile_d.sys"]
    assert warnings == []


def test_swap_files_naming_one_element_leaves_the_other_unmatched_for_want_of_a_unique_name(tmp_path: Path) -> None:
    placed, warnings = _place(tmp_path, ("pagefile.sys", "pagefile_d.sys"), TWO_DRIVES, {"D:\\pagefile.sys": "pagefile_d.sys"})

    assert placed == [None, "pagefile_d.sys"]
    (warning,) = warnings
    assert warning.startswith("W_MEMORY_SWAP_FILE_UNMATCHED")
    assert '"name": "pagefile.sys"' in warning


def test_swap_files_can_send_a_standard_name_to_another_element_and_its_path_is_compared_without_case(tmp_path: Path) -> None:
    table = (PagingFile(0, "\\??\\C:\\pagefile.sys", 10), PagingFile(1, "\\??\\D:\\pagefile.sys", 10))

    placed, warnings = _place(tmp_path, ("pagefile.sys",), table, {"d:\\PAGEFILE.SYS": "pagefile.sys"})

    assert placed == [None, "pagefile.sys"]
    assert warnings == []


def test_an_unreadable_table_falls_back_to_the_default_order_and_ignores_swap_files(tmp_path: Path) -> None:
    placed, warnings = _place(tmp_path, ("pagefile.sys", "swapfile.sys", "other.sys"), None, {"D:\\pagefile.sys": "other.sys"})

    assert placed == ["pagefile.sys", "swapfile.sys"]
    assert [warning.split(":")[0] for warning in warnings] == ["W_MEMORY_SWAP_TABLE_UNREADABLE"]


def test_an_unreadable_table_with_only_swapfile_builds_no_swap_layer(tmp_path: Path) -> None:
    placed, warnings = _place(tmp_path, ("swapfile.sys",), None)

    assert placed == []
    assert [warning.split(":")[0] for warning in warnings] == ["W_MEMORY_SWAP_TABLE_UNREADABLE", "W_MEMORY_SWAP_INDEX_UNKNOWN"]


def test_a_swap_files_value_whose_file_is_not_in_the_directory_is_not_used_and_is_reported(tmp_path: Path) -> None:
    placed, warnings = _place(tmp_path, ("pagefile.sys",), STANDARD, {"C:\\swapfile.sys": "moved.sys"})

    assert placed == ["pagefile.sys"]
    (warning,) = warnings
    assert warning.startswith("W_MEMORY_SWAP_FILE_UNMATCHED")
    assert '"unused_swap_files_paths": ["C:\\\\swapfile.sys"]' in warning


def test_a_mapped_file_that_is_missing_leaves_its_element_empty_even_if_the_default_file_is_there(tmp_path: Path) -> None:
    table = (PagingFile(0, "\\??\\C:\\pagefile.sys", 4096),)

    placed, warnings = _place(tmp_path, ("pagefile.sys",), table, {"C:\\pagefile.sys": "missing.sys"})

    assert placed == []
    [warning] = warnings
    assert warning.startswith("W_MEMORY_SWAP_FILE_UNMATCHED")
    assert json.loads(warning.split(": ", 2)[2])["unused_swap_files_paths"] == ["C:\\pagefile.sys"]


def test_a_renamed_page_file_is_not_a_candidate_for_the_primary_image(tmp_path: Path) -> None:
    table = (PagingFile(0, "\\??\\D:\\pagefile.sys", 4096),)

    for name in ("pagefile_d.bin", "pagefile_d.raw"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "memory.mem").write_bytes(b"image")
        (directory / name).write_bytes(b"page-file-bytes")
        swap_files = {"D:\\pagefile.sys": name}
        inputs = place_swap_files(
            resolve_memory_inputs(directory, swap_files=swap_files, warnings=[]), table=table, swap_files=swap_files, warnings=[]
        )

        assert inputs.image_path.name == "memory.mem"
        assert [path.name for path in inputs.swap_paths if path] == [name]
