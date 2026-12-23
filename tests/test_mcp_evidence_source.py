# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""SRC-004..008: the place of an extracted file on its source volume, returned by ``list_evidence_files`` (ADR-0117).

The case is made by the CLI from a synthetic image; the manifest's inode and sequence are then set to made-up values, because the
synthetic image is a tar archive and has no MFT. Every name and number is invented.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from atoami.cli import main
from atoami.extract.manifest import MANIFEST_FILENAME
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, evidence_case, extracted_case, write_files
from tests.mcp_harness import error, ok, write_store

if TYPE_CHECKING:
    from pathlib import Path

SOURCE_ID = "disk_image-001"


def _derived_id(case_dir: Path, artifact_type: str) -> str:
    match = re.search(rf"artifact_id: ({artifact_type}-\d+)", (case_dir / "case.yaml").read_text(encoding="utf-8"))
    assert match
    return match.group(1)


def _set_sources(case_dir: Path, **by_relative_path: tuple[str | None, int | None]) -> None:
    """Give the manifest's files the inode and sequence a real NTFS extraction would have recorded."""
    path = case_dir / HOST_ID / "extracted" / SOURCE_ID / MANIFEST_FILENAME
    manifest = json.loads(path.read_text(encoding="utf-8"))
    seen = set()
    for volume in manifest["volumes"]:
        for derived in volume["derived_artifacts"]:
            for entry in derived["files"]:
                if entry["relative_path"] in by_relative_path:
                    entry["inode"], entry["mft_sequence"] = by_relative_path[entry["relative_path"]]
                    seen.add(entry["relative_path"])
    assert seen == set(by_relative_path)
    path.write_text(json.dumps(manifest), encoding="utf-8")


def _add_artifact(tmp_path: Path, artifact_type: str, path: Path) -> None:
    argv = ["add-artifact", "--case-id", CASE_ID, "--cases-dir", str(tmp_path / "cases"), "--host-id", HOST_ID, "--type", artifact_type]
    assert main([*argv, "--path", str(path)]) == 0


def _list(context: Any, artifact_id: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return ok(context, "list_evidence_files", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact_id, **arguments})


def _first_file(context: Any, artifact_id: str) -> str:  # noqa: ANN401 -- an McpContext
    items = _list(context, artifact_id, glob="**/*")["items"]
    return next(item["path"] for item in items if not item["is_dir"])


def test_a_listed_file_carries_its_place_on_the_volume_and_a_directory_does_not(tmp_path: Path) -> None:
    """SRC-004."""
    context, case_dir = extracted_case(tmp_path)
    artifact_id = _derived_id(case_dir, "evtx_dir")
    relative = _first_file(context, artifact_id)
    _set_sources(case_dir, **{relative: ("1234", 7)})

    items = _list(context, artifact_id, glob="**/*")["items"]
    files = [item for item in items if not item["is_dir"]]
    assert files
    target = next(item for item in files if item["path"] == relative)
    assert target["source"]["inode"] == "1234"
    assert target["source"]["mft_sequence"] == 7
    assert target["source"]["path"].startswith("/")
    assert all("source" in item for item in files)
    assert all("source" not in item for item in items if item["is_dir"])

    # The root listing, and a single file named by path, say the same.
    assert _list(context, artifact_id, path=relative)["items"][0]["source"] == target["source"]
    root = _list(context, artifact_id)["items"]
    assert all(("source" in item) != item["is_dir"] for item in root)


def test_a_file_that_was_not_taken_from_ntfs_has_a_null_sequence(tmp_path: Path) -> None:
    """SRC-008: the inode is returned as text and the sequence is null, so ``file_timeline`` is looked up by ``inode``."""
    context, case_dir = extracted_case(tmp_path)
    artifact_id = _derived_id(case_dir, "evtx_dir")
    relative = _first_file(context, artifact_id)
    _set_sources(case_dir, **{relative: ("12", None)})
    mount = tmp_path / "bodyfile"
    write_files(mount, {"bodyfile.txt": "x"})
    _add_artifact(tmp_path, "bodyfile", mount / "bodyfile.txt")
    timeline_id = _derived_id(case_dir, "bodyfile")
    write_store(
        case_dir,
        HOST_ID,
        timeline_id,
        "file_timeline",
        [
            {"timestamp": "2024-01-01T00:00:00Z", "time_kind": "M", "path": "/logs/a.evtx", "inode": "12"},
            {"timestamp": "2024-01-02T00:00:00Z", "time_kind": "M", "path": "/logs/b.evtx", "inode": "13"},
        ],
    )

    source = next(item["source"] for item in _list(context, artifact_id, path=relative)["items"])
    assert source["mft_sequence"] is None
    rows = ok(
        context,
        "query_records",
        {"case_id": CASE_ID, "host_id": HOST_ID, "capability": "file_timeline", "where": {"inode": source["inode"]}},
    )["items"]
    assert [row["path"] for row in rows] == ["/logs/a.evtx"]


def test_the_mft_number_in_source_finds_the_entry_and_a_name_narrows_a_hard_link(tmp_path: Path) -> None:
    """SRC-006: ``source`` -> ``mft_entries`` by entry and sequence, by ``file_name`` for a hard link, and an ADS row."""
    context, case_dir = extracted_case(tmp_path)
    artifact_id = _derived_id(case_dir, "evtx_dir")
    relative = _first_file(context, artifact_id)
    _set_sources(case_dir, **{relative: ("500", 3)})
    mft_dir = write_files(tmp_path / "evidence" / "mft", {"$MFT": b"x"})
    _add_artifact(tmp_path, "ntfs_metadata_dir", mft_dir)
    mft_id = _derived_id(case_dir, "ntfs_metadata_dir")
    write_store(
        case_dir,
        HOST_ID,
        mft_id,
        "mft_entries",
        [
            {"mft_entry": 500, "sequence": 3, "parent_mft_entry": 5, "file_name": "primary.evtx", "other_attribute_id": 0},
            {"mft_entry": 500, "sequence": 3, "parent_mft_entry": 9, "file_name": "alias.evtx", "other_attribute_id": 1},
            {"mft_entry": 500, "sequence": 3, "parent_mft_entry": 5, "file_name": "primary.evtx:stream", "other_attribute_id": 2},
            {"mft_entry": 500, "sequence": 2, "parent_mft_entry": 5, "file_name": "reused.evtx", "other_attribute_id": 0},
            {"mft_entry": 501, "sequence": 3, "parent_mft_entry": 5, "file_name": "other.evtx", "other_attribute_id": 0},
        ],
    )

    source = next(item["source"] for item in _list(context, artifact_id, path=relative)["items"])

    def names(**where: Any) -> set[str]:  # noqa: ANN401 -- where values are JSON
        body = ok(
            context,
            "query_records",
            {"case_id": CASE_ID, "host_id": HOST_ID, "capability": "mft_entries", "where": where, "fields": ["file_name"], "limit": 50},
        )
        return {row["file_name"] for row in body["items"]}

    entry = {"mft_entry": int(source["inode"]), "sequence": source["mft_sequence"]}
    # The sequence keeps out the entry's earlier occupant; the hard link and the stream are still separate rows.
    assert names(**entry) == {"primary.evtx", "alias.evtx", "primary.evtx:stream"}
    assert names(**entry, file_name="alias.evtx") == {"alias.evtx"}
    assert names(**entry, file_name="primary.evtx:stream") == {"primary.evtx:stream"}


def test_a_directly_registered_artifact_and_a_derived_files_have_no_source(tmp_path: Path) -> None:
    """SRC-005."""
    context, _, _ = evidence_case(tmp_path, {"a.txt": "x"})
    items = _list(context, "file_collection-001")["items"]
    assert items
    assert all("source" not in item for item in items)
    dump_context, _, _ = evidence_case(tmp_path / "dump", {"pid.1.dmp": b"x"}, artifact_type="derived_files", artifact_id="derived_files-001")
    dumped = _list(dump_context, "derived_files-001")["items"]
    assert dumped
    assert all("source" not in item for item in dumped)


def test_a_relative_source_file_is_a_path_and_an_absolute_one_still_needs_a_glob(tmp_path: Path) -> None:
    """SRC-007: a row's ``source_file`` is the file's path in the artifact, so it gives ``source`` as it is.

    The exception is a row the runner could not place under the artifact root (``W_SOURCE_FILE_OUTSIDE_ARTIFACT``): the
    tool's absolute path is refused, and the file name found by ``glob`` gives ``source``.
    """
    context, case_dir = extracted_case(tmp_path)
    artifact_id = _derived_id(case_dir, "evtx_dir")
    relative = _first_file(context, artifact_id)
    name = relative.rsplit("/", 1)[-1]
    by_path = _list(context, artifact_id, path=relative)["items"]
    assert [item["path"] for item in by_path] == [relative]
    assert "source" in by_path[0]
    refused = _refused(context, artifact_id, "C:\\Windows\\System32\\winevt\\Logs\\" + name)
    assert refused["error_code"] == "E_EVIDENCE_PATH_INVALID"
    found = _list(context, artifact_id, glob=f"**/{name}")["items"]
    assert [item["path"] for item in found] == [relative]


def _refused(context: Any, artifact_id: str, path: str) -> dict[str, Any]:  # noqa: ANN401 -- an McpContext
    return error(context, "list_evidence_files", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact_id, "path": path})
