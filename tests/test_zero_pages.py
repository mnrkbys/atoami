# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""MDP-021: the zero pages of each derived file, counted while the file is hashed and listed from the dump manifest (ADR-0189)."""

# ruff: noqa: S101

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core.dump_promotion import measure_output
from atoami.core.integrity import ZERO_PAGE_SIZE, sha256_and_zero_pages, sha256_of_file
from tests.test_dump_worker import _dumped
from tests.test_mcp_dump_files import (
    MEMMAP,
    MEMMAP_HEADER,
    _body,
    _dump,
)
from tests.test_vadinfo_dump import ADDRESS, NAME, REGION_BYTES, VADINFO, VADINFO_HEADER, _row

if TYPE_CHECKING:
    from pathlib import Path

PAGE = ZERO_PAGE_SIZE


def _file(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


@pytest.mark.parametrize(
    ("content", "pages"),
    [
        (b"", 0),
        (bytes(PAGE * 3), 3),
        (bytes(PAGE * 2 + 100), 3),  # a last page shorter than 4096 bytes counts when it is all zero
        (b"x" + bytes(PAGE * 2), 2),  # the first page holds a byte
        (bytes(PAGE) + b"x" * PAGE + bytes(PAGE - 1) + b"y", 1),
        (bytes(PAGE * 2) + b"x", 2),  # a last page of one non-zero byte does not count
        (bytes(1024 * 1024 + PAGE * 2) + b"x", 256 + 2),  # across a read chunk, ending in a short non-zero page
        (bytes(1024 * 1024) + b"x" * PAGE + bytes(10), 256 + 1),
    ],
)
def test_the_zero_pages_of_a_file_are_counted_in_the_read_that_hashes_it(tmp_path: Path, content: bytes, pages: int) -> None:
    path = _file(tmp_path / "f.bin", content)

    assert sha256_and_zero_pages(path) == (hashlib.sha256(content).hexdigest(), pages)
    assert sha256_and_zero_pages(path)[0] == sha256_of_file(path)


def test_the_measured_output_counts_each_file_under_its_relative_path_and_keeps_two_files_of_one_name_apart(tmp_path: Path) -> None:
    root = tmp_path / "files"
    _file(root / "a" / "same.bin", bytes(PAGE * 2))
    _file(root / "b" / "same.bin", b"x" * PAGE)
    _file(root / "top.bin", b"")
    (root / "empty").mkdir()

    measured = measure_output(root)

    assert measured.zero_pages == {"a/same.bin": 2, "b/same.bin": 0, "top.bin": 0}
    assert measured.file_count == 3


def test_a_dumped_file_lists_its_zero_pages_and_the_manifest_keys_them_by_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = _dump(tmp_path, monkeypatch, VADINFO, {"pid": 7, "address": ADDRESS}, VADINFO_HEADER, [_row(NAME)], {NAME: REGION_BYTES}, fill="\0")

    body = _body(tmp_path)

    assert [(item["path"], item["zero_pages"]) for item in body["items"]] == [(NAME, REGION_BYTES // PAGE)]
    manifest = json.loads((_dumped(case_dir) / "derived_files-001.json").read_text(encoding="utf-8"))
    assert manifest["zero_pages"] == {NAME: REGION_BYTES // PAGE}


def test_a_dumped_file_with_no_zero_page_has_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _dump(tmp_path, monkeypatch, VADINFO, {"pid": 7, "address": ADDRESS}, VADINFO_HEADER, [_row(NAME)], {NAME: REGION_BYTES})

    assert [item["zero_pages"] for item in _body(tmp_path)["items"]] == [0]


@pytest.mark.parametrize("damage", ["no_zero_pages", "not_a_map", "not_a_count", "unreadable"])
def test_a_manifest_without_a_count_for_the_file_lists_null(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str) -> None:
    case_dir = _dump(tmp_path, monkeypatch, MEMMAP, {"pid": 4321}, MEMMAP_HEADER, [[1, 2, 3, 0, "pid.4321.dmp"]], {"pid.4321.dmp": 12}, fill="\0")
    path = _dumped(case_dir) / "derived_files-001.json"
    body: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    if damage == "unreadable":
        path.write_text("{not json", encoding="utf-8")
    else:
        body.pop("zero_pages")
        if damage == "not_a_map":
            body["zero_pages"] = [1]
        elif damage == "not_a_count":
            body["zero_pages"] = {"pid.4321.dmp": "1"}
        path.write_text(json.dumps(body), encoding="utf-8")

    listed = _body(tmp_path)

    assert [item["zero_pages"] for item in listed["items"]] == [None]


def test_another_artifact_type_has_no_zero_pages(tmp_path: Path) -> None:
    from atoami.mcp import evidence_files  # noqa: PLC0415
    from tests.mcp_evidence_harness import evidence_case  # noqa: PLC0415

    context, _, _ = evidence_case(tmp_path, {"a.txt": "hello"})

    body = json.loads(
        evidence_files.LIST_EVIDENCE_FILES_TOOL.handler(
            context, {"case_id": "IR-EV", "host_id": "DC01", "artifact_id": "file_collection-001"}
        ).model_dump_json()
    )

    assert "zero_pages" not in body["items"][0]
