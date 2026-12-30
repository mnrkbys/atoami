# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Collection layouts and Kumade's records (docs/design/15-disk-image-extraction.md 15.13), on records written here."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
import yaml

from atoami.cli import main
from atoami.cli.artifact_commands import _record_integrity_table
from atoami.core.case import ArtifactEntry, verify_artifact_integrity
from atoami.extract.collection import check_collection, detect_layout, list_files, load_layouts, open_member, read_records
from atoami.extract.collection_source import CollectionSource
from atoami.extract.profile import ExtractTarget
from atoami.extract.request import ADHOC_FORBIDDEN_TYPES
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator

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


def test_a_link_is_refused(tmp_path: Path) -> None:
    folder = _collection(tmp_path)
    (folder / "C" / "link").symlink_to("/etc")

    with pytest.raises(ValueError, match="E_COLLECTION_UNSAFE_ENTRY: the folder holds a link"):
        list_files(folder)


def test_a_case_clash_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _collection(tmp_path)
    scandir = os.scandir

    # A case-insensitive file system cannot hold "C" and "c", so the second name is added to the listing.
    @contextmanager
    def listing_two_names(directory: Path) -> Iterator[list[object]]:
        with scandir(directory) as entries:
            found: list[object] = list(entries)
        if directory == folder:
            found.append(SimpleNamespace(name="c", path=str(folder / "c")))
        yield found

    monkeypatch.setattr("atoami.extract.collection.os.scandir", listing_two_names)

    with pytest.raises(ValueError, match="E_COLLECTION_UNSAFE_ENTRY: two names differ only in case"):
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


def test_a_collection_is_extracted_with_the_image_profiles(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = _collection(tmp_path)
    events = folder / "C" / "Windows" / "System32" / "winevt" / "Logs"
    events.mkdir(parents=True)
    (folder / "C" / "a%254.evtx").rename(events / "a%254.evtx")
    plan = {"SchemaVersion": 1, "Files": [{"Id": "1", "SourceId": "C", "RelativePath": "Windows\\System32\\winevt\\Logs\\a%4.evtx"}]}
    (folder / "Kumade" / "Plan.json").write_text(json.dumps(plan), encoding="utf-8")
    row = {"SchemaVersion": 1, "ObservationId": "1", "RelativeOutputPath": "C/Windows/System32/winevt/Logs/a%254.evtx", "Computer": "WS-9"}
    (folder / "Kumade" / "Manifest.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    (folder / "Volume-2").mkdir()
    (folder / "Volume-2" / "x").write_bytes(b"x")
    case = ["--case-id", "IR-2026-041", "--cases-dir", str(tmp_path / "cases")]
    host = ["--host-id", "windows-host-001"]
    assert main(["create-case", *case]) == 0
    assert main(["add-host", *case, *host, "--os", "windows"]) == 0
    assert main(["add-artifact", *case, *host, "--type", "collection_dir", "--path", str(folder)]) == 0

    assert main(["extract", *case, *host, "--artifact-id", "collection_dir-001", "--profile", "windows-default"]) == 0, capsys.readouterr().err

    root = tmp_path / "cases" / "IR-2026-041" / "windows-host-001" / "extracted" / "collection_dir-001"
    manifest = json.loads((root / "extract_manifest.json").read_text(encoding="utf-8"))
    assert (manifest["collection"]["layout"]["name"], manifest["collection"]["hostname"]) == ("kumade", "WS-9")
    assert [item["type"] for item in manifest["volumes"][0]["derived_artifacts"]] == ["evtx_dir"]
    warnings = manifest["warnings"] + manifest["volumes"][0]["warnings"]
    assert any(warning.startswith("W_EXTRACT_COLLECTION_INCOMPLETE: Volume-2") for warning in warnings)
    assert any(warning.startswith("W_EXTRACT_NOT_COLLECTED") for warning in warnings)
    assert not any(warning.startswith("W_EXTRACT_TARGET_MISSING") for warning in warnings)

    manifest["collection"]["layout"]["fingerprint"] = "another"
    (root / "extract_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    for extra in ([], ["--dry-run"], ["--force", "--confirm"]):
        capsys.readouterr()
        assert main(["extract", *case, *host, "--artifact-id", "collection_dir-001", "--profile", "windows-default", *extra]) != 0
        assert "E_EXTRACT_LAYOUT_CHANGED" in capsys.readouterr().err


def test_a_file_that_differs_from_the_record_and_a_broken_seal_are_seen(tmp_path: Path) -> None:
    folder = _collection(tmp_path)
    row = json.loads((folder / "Kumade" / "Manifest.jsonl").read_text(encoding="utf-8"))
    (folder / "Kumade" / "Manifest.jsonl").write_text(json.dumps({**row, "SHA-256": "0" * 64}) + "\n", encoding="utf-8")
    (folder / "Kumade" / "Seal.json").write_text(json.dumps({"ManifestSHA256": "0" * 64}), encoding="utf-8")
    source = CollectionSource(folder, detect_layout(folder, LAYOUTS))

    assert source.hash_mismatch("drive-c", "/DIR/a%4.evtx", None)
    assert source.broken_seal == ["Kumade/Manifest.jsonl"]


def test_extraction_verification_refuses_a_link_before_reading(tmp_path: Path) -> None:
    folder = _collection(tmp_path)
    (tmp_path / "outside").write_text("secret", encoding="utf-8")
    (folder / "C" / "link").symlink_to(tmp_path / "outside")
    entry = ArtifactEntry(
        artifact_id="collection_dir-001", type=ArtifactType.COLLECTION_DIR, path=str(folder), sha256="0" * 64, registered_at=datetime.now(UTC)
    )

    with pytest.raises(ValueError, match="E_COLLECTION_UNSAFE_ENTRY"):
        verify_artifact_integrity(entry, tmp_path, "host-1")


@pytest.mark.parametrize(
    ("second", "left_out", "reason"),
    [
        ({"SourceId": "C", "RelativePath": "Dir\\A%4.evtx"}, "C/second", "collides"),
        ({"SourceId": "C", "RelativePath": "dir\\a%4.evtx\\below"}, "C/a%254.evtx", "collides"),
        ({"SourceId": "D", "RelativePath": "other"}, "C/second", "another volume"),
    ],
)
def test_records_that_do_not_fit_are_left_out(tmp_path: Path, second: dict[str, str], left_out: str, reason: str) -> None:
    folder = _collection(tmp_path)
    records = folder / "Kumade"
    plan = json.loads((records / "Plan.json").read_text(encoding="utf-8"))
    plan["Files"].append({"Id": "2", "Stream": None, **second})
    (records / "Plan.json").write_text(json.dumps(plan), encoding="utf-8")
    row = json.loads((records / "Manifest.jsonl").read_text(encoding="utf-8"))
    other = {**row, "ObservationId": "2", "RelativeOutputPath": "C/second"}
    (records / "Manifest.jsonl").write_text(f"{json.dumps(row)}\n{json.dumps(other)}\n", encoding="utf-8")
    (folder / "C" / "second").write_bytes(b"x")

    with CollectionSource(folder, check_collection(folder)) as source:
        assert any(name == left_out and reason in why for name, why in source.incomplete)


def test_a_named_stream_is_compared_with_its_recorded_hash(tmp_path: Path) -> None:
    folder = _collection(tmp_path)
    records = folder / "Kumade"
    plan = json.loads((records / "Plan.json").read_text(encoding="utf-8"))
    plan["Files"][0]["Stream"] = "Zone.Identifier"
    (records / "Plan.json").write_text(json.dumps(plan), encoding="utf-8")
    row = json.loads((records / "Manifest.jsonl").read_text(encoding="utf-8"))
    (records / "Manifest.jsonl").write_text(json.dumps({**row, "SHA-256": "0" * 64}) + "\n", encoding="utf-8")

    with CollectionSource(folder, check_collection(folder)) as source:
        assert source.hash_mismatch("drive-c", "/DIR/a%4.evtx:zone.identifier", "zone.identifier")


def test_collection_dir_is_not_an_extraction_type() -> None:
    assert ArtifactType.COLLECTION_DIR in ADHOC_FORBIDDEN_TYPES
    with pytest.raises(ValueError, match="E_EXTRACT_PROFILE_INVALID"):
        ExtractTarget(artifact_type=ArtifactType.COLLECTION_DIR, paths=["/a"])


def test_a_member_reached_through_a_link_made_after_the_listing_is_not_read(tmp_path: Path) -> None:
    folder = _collection(tmp_path)
    member = folder / "C" / "a%254.evtx"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / member.name).write_text("secret", encoding="utf-8")

    with CollectionSource(folder, check_collection(folder)) as source:
        (folder / "C").rename(folder / "moved")
        (folder / "C").symlink_to(outside)
        with pytest.raises(ValueError, match="E_COLLECTION_UNSAFE_ENTRY"):
            source.open_file(source.volumes()[0], "dir/a%4.evtx")
    with pytest.raises(ValueError, match="E_COLLECTION_UNSAFE_ENTRY"):
        open_member(folder, member)


def _link_in_as_it_is_opened(monkeypatch: pytest.MonkeyPatch, outside: Path) -> None:
    """Swap the folder of the evtx file for a link just before the file is opened, after the folder was listed."""

    def swapping(folder: Path, path: Path) -> object:
        if path.name == "a%254.evtx" and not (folder / "moved").exists():
            path.parent.rename(folder / "moved")
            path.parent.symlink_to(outside)
        return open_member(folder, path)

    monkeypatch.setattr("atoami.core.case.open_member", swapping)


@pytest.mark.parametrize("path_of_reading", ["add", "replace", "table", "verify"])
def test_every_reading_of_the_whole_folder_refuses_a_link_made_after_the_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path_of_reading: str
) -> None:
    folder = _collection(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a%254.evtx").write_text("secret", encoding="utf-8")
    case = ["--case-id", "IR-2026-042", "--cases-dir", str(tmp_path / "cases")]
    host = ["--host-id", "windows-host-001"]
    add = ["add-artifact", *case, *host, "--type", "collection_dir", "--path", str(folder)]
    assert main(["create-case", *case]) == 0
    assert main(["add-host", *case, *host, "--os", "windows"]) == 0
    if path_of_reading == "replace":
        assert main(add) == 0
    _link_in_as_it_is_opened(monkeypatch, outside)
    entry = ArtifactEntry(
        artifact_id="collection_dir-001", type=ArtifactType.COLLECTION_DIR, path=str(folder), sha256="0" * 64, registered_at=datetime.now(UTC)
    )

    if path_of_reading == "add":
        assert main(add) != 0
    elif path_of_reading == "replace":
        assert main(["replace-artifact", *case, *host, "--artifact-id", "collection_dir-001", "--path", str(folder), "--confirm"]) != 0
    elif path_of_reading == "table":
        _record_integrity_table(tmp_path, "host-1", entry, folder)
        assert not (tmp_path / "integrity").exists()
    else:
        with pytest.raises(ValueError, match="E_COLLECTION_UNSAFE_ENTRY"):
            verify_artifact_integrity(entry, tmp_path, "host-1")
    assert (folder / "moved").exists()


@pytest.mark.parametrize("name", ["Plan.json", "Manifest.jsonl"])
def test_records_that_name_one_thing_twice_are_refused(tmp_path: Path, name: str) -> None:
    folder = _collection(tmp_path)
    records = folder / "Kumade" / name
    if name == "Plan.json":
        plan = json.loads(records.read_text(encoding="utf-8"))
        plan["Files"] *= 2
        records.write_text(json.dumps(plan), encoding="utf-8")
    else:
        records.write_text(records.read_text(encoding="utf-8") * 2, encoding="utf-8")

    with pytest.raises(ValueError, match="E_COLLECTION_LAYOUT_UNKNOWN"):
        check_collection(folder)
