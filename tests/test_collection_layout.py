# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Collection layouts and Kumade's records (docs/design/15-disk-image-extraction.md 15.13), on records written here."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from atoami.cli import main
from atoami.extract.collection import detect_layout, list_files, load_layouts, read_records
from atoami.extract.collection_source import CollectionSource

LAYOUTS = load_layouts(Path(__file__).resolve().parents[1] / "config" / "collection_layouts")


def _collection(tmp_path: Path, *, version: int = 1) -> Path:
    folder = tmp_path / "collection"
    records = folder / "Kumade"
    records.mkdir(parents=True)
    (folder / "C").mkdir()
    (folder / "C" / "a%254.evtx").write_bytes(b"x")
    (records / "Run.json").write_text(json.dumps({"SchemaVersion": version}), encoding="utf-8")
    item = {"Id": "1", "SourceId": "C", "RelativePath": "dir\\a%4.evtx", "Stream": None}
    (records / "Plan.json").write_text(json.dumps({"SchemaVersion": 1, "Files": [item]}), encoding="utf-8")
    row = {"SchemaVersion": 1, "ObservationId": "1", "RelativeOutputPath": "C/a%254.evtx", "SourceFileId": "ntfs-record:42"}
    (records / "Manifest.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    return folder


def test_the_original_path_comes_from_the_records(tmp_path: Path) -> None:
    folder = _collection(tmp_path)
    layout = detect_layout(folder, LAYOUTS)

    found = read_records(folder, layout)["C/a%254.evtx"]

    assert layout.name == "kumade"
    assert (found.volume, found.path, found.stream, found.inode) == ("C", "dir/a%4.evtx", None, 42)


def test_a_folder_without_records_and_an_unread_version_are_refused(tmp_path: Path) -> None:
    (tmp_path / "plain" / "C").mkdir(parents=True)
    with pytest.raises(ValueError, match="E_COLLECTION_LAYOUT_UNKNOWN"):
        detect_layout(tmp_path / "plain", LAYOUTS)

    folder = _collection(tmp_path, version=2)
    with pytest.raises(ValueError, match="E_COLLECTION_LAYOUT_UNKNOWN.*SchemaVersion 2"):
        read_records(folder, detect_layout(folder, LAYOUTS))


@pytest.mark.parametrize("make", [lambda f: (f / "C" / "link").symlink_to("/etc"), lambda f: (f / "c").mkdir()], ids=["link", "case"])
def test_a_link_and_a_case_clash_are_refused(tmp_path: Path, make: object) -> None:
    folder = _collection(tmp_path)
    make(folder)  # type: ignore[operator]

    with pytest.raises(ValueError, match="E_COLLECTION_UNSAFE_ENTRY"):
        list_files(folder)


def test_a_drive_folder_is_read_at_the_original_paths(tmp_path: Path) -> None:
    folder = _collection(tmp_path)
    (folder / "C" / "unrecorded").write_bytes(b"y")
    (folder / "Volume-2").mkdir()
    (folder / "Volume-2" / "f").write_bytes(b"z")

    with CollectionSource(folder, detect_layout(folder, LAYOUTS)) as source:
        (volume,) = source.volumes()
        (found,) = source.iter_files(volume, "/DIR/*.evtx")
        with source.open_file(volume, found.path) as handle:
            content = handle.read()

    assert (volume.partition_key, volume.mount_hint, volume.fs_type) == ("drive-c", "C:", "ntfs")
    assert (found.path.casefold(), found.size, found.inode, found.mft_sequence) == ("/dir/a%4.evtx", 1, "42", None)
    assert content == b"x"
    assert [name for name, _ in source.incomplete] == ["C/unrecorded", "Volume-2"]


def test_add_artifact_registers_a_collection_and_refuses_a_folder_without_records(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    case = ["--case-id", "IR-2026-040", "--cases-dir", str(tmp_path / "cases")]
    assert main(["create-case", *case]) == 0
    assert main(["add-host", *case, "--host-id", "windows-host-001", "--os", "windows"]) == 0
    add = ["add-artifact", *case, "--host-id", "windows-host-001", "--type", "collection_dir", "--path"]
    (tmp_path / "plain" / "C").mkdir(parents=True)

    assert main([*add, str(tmp_path / "plain")]) != 0
    assert "E_COLLECTION_LAYOUT_UNKNOWN" in capsys.readouterr().err
    assert main([*add, str(_collection(tmp_path))]) == 0
    [artifact] = yaml.safe_load((tmp_path / "cases" / "IR-2026-040" / "case.yaml").read_text(encoding="utf-8"))["hosts"][0]["artifacts"]
    assert artifact["type"] == "collection_dir"
