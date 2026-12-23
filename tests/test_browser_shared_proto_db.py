# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Chromium's shared proto database (BRW-061, ADR-0125; docs/design/10-normalized-schema.md 10.11「Chromiumの共有protoデータベース」).

Every record is made here from the field numbers of the .proto files the ADR names; no real profile's record is used.
"""

from __future__ import annotations

import json
import struct
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import leveldb_files as ldb
from tests.fixtures.browser import protobuf_messages as pm
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "chromium_shared_proto_db"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
WEBKIT = fx.WEBKIT_TRAP
WEBKIT_MS = WEBKIT // 1000
ISO_MS = "2024-06-19T20:43:11.354000Z"
ISO_US = fx.WEBKIT_TRAP_ISO
ISO_LATER_MS = "2024-06-19T20:43:12.354000Z"
NO_TIME = (1 << 64) - 1  # -1 as a protobuf varint


def _run(
    tmp_path: Path, data: list[tuple[bytes, bytes]], metadata: list[tuple[bytes, bytes]] | None = None
) -> tuple[RunContext, list[dict[str, Any]]]:
    artifact = tmp_path / "artifact"
    fx.chromium_tree(artifact)
    for directory, records in (("shared_proto_db", data), ("shared_proto_db/metadata", metadata or [])):
        if records:
            path = artifact / PROFILE / directory / "000003.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(ldb.log(ldb.batch(1, *(("put", key, value) for key, value in records))))
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=CAPABILITY, output_dir=tmp_path / "out"
    )
    runner = BrowserChildTableRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=CAPABILITY)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _pickled(payload: bytes) -> bytes:
    return struct.pack("<I", len(payload)) + payload


def windows_path(text: str) -> bytes:
    """``FilePath::WriteToPickle`` on Windows: the length in characters and the UTF-16LE characters, padded to 4 bytes."""
    raw = text.encode("utf-16-le")
    return _pickled(struct.pack("<i", len(text)) + raw + b"\0" * (-len(raw) % 4))


def posix_path(text: str) -> bytes:
    """The same elsewhere: the length in bytes and the bytes."""
    raw = text.encode()
    return _pickled(struct.pack("<i", len(raw)) + raw + b"\0" * (-len(raw) % 4))


def _download(guid: str = "guid-1", **progress: bytes) -> bytes:
    """A ``DownloadDBEntry``: ``DownloadInfo`` (1) with the guid, an id, ``UkmInfo`` and the ``InProgressInfo`` made of ``progress``."""
    in_progress = (
        pm.string_field(1, "https://a.test/redirect")
        + pm.string_field(1, "https://a.test/file.bin")
        + pm.string_field(2, "https://a.test/ref")
        + pm.string_field(4, "https://a.test/tab")
        + pm.varint_field(10, 4096)
        + pm.string_field(11, "application/zip")
        + pm.varint_field(15, 1024)
        + pm.varint_field(21, 1)
        + pm.varint_field(22, 3)
        + pm.varint_field(23, 5)
        + pm.bytes_field(18, pm.varint_field(1, 0) + pm.varint_field(2, 1024) + pm.varint_field(3, 1))
        + pm.string_field(19, "\x01\x02")
        + b"".join(progress.values())
    )
    info = (
        pm.string_field(1, guid)
        + pm.varint_field(2, 7)
        + pm.bytes_field(3, pm.varint_field(1, 2) + pm.varint_field(2, 99))
        + pm.bytes_field(4, in_progress)
    )
    return pm.bytes_field(1, info)


def _times(rows: list[dict[str, Any]]) -> dict[str, str]:
    return {row["time_kind"]: row["timestamp"] for row in rows if row["time_kind"]}


def test_a_download_db_record_has_its_columns_its_times_and_the_rest_in_fields(tmp_path: Path) -> None:
    value = _download(
        current_path=pm.bytes_field(13, windows_path("C:\\Users\\alice\\Downloads\\file.bin.crdownload")),
        target_path=pm.bytes_field(14, windows_path("C:\\Users\\alice\\Downloads\\file.bin")),
        start=pm.varint_field(16, WEBKIT_MS),
        end=pm.varint_field(17, WEBKIT_MS + 1000),
    )

    context, rows = _run(tmp_path, [(b"21_guid-1", value)])

    assert context.warnings == []
    assert _times(rows) == {"download_start_time": ISO_MS, "download_end_time": ISO_LATER_MS}
    row = rows[0]
    assert (row["record_kind"], row["client_id"], row["client"], row["entry_key"], row["value"]) == ("data", 21, "DownloadDB", "guid-1", None)
    assert (row["download_guid"], row["download_id"], row["url"], row["url_chain"]) == (
        "guid-1",
        7,
        "https://a.test/file.bin",
        ["https://a.test/redirect", "https://a.test/file.bin"],
    )
    assert (row["referrer_url"], row["tab_url"], row["mime_type"], row["total_bytes"], row["received_bytes"]) == (
        "https://a.test/ref",
        "https://a.test/tab",
        "application/zip",
        4096,
        1024,
    )
    assert (row["state"], row["danger_type"], row["interrupt_reason"]) == (1, 3, 5)
    assert row["current_path"] == "C:\\Users\\alice\\Downloads\\file.bin.crdownload"
    assert row["target_path"] == "C:\\Users\\alice\\Downloads\\file.bin"
    assert row["fields"] == {
        "ukm_info": {"download_source": 2, "ukm_download_id": 99},
        "in_progress_info": {"received_slices": [{"offset": 0, "received_bytes": 1024, "finished": True}], "hash": "0102"},
    }


def test_a_time_of_minus_one_is_no_time_and_is_not_an_unconvertible_one(tmp_path: Path) -> None:
    value = _download(start=pm.varint_field(16, WEBKIT_MS), end=pm.varint_field(17, NO_TIME))

    _, rows = _run(tmp_path, [(b"21_guid-1", value)])

    assert _times(rows) == {"download_start_time": ISO_MS}
    assert rows[0]["details"] == {}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (windows_path("C:\\Users\\alice\\f.bin"), "C:\\Users\\alice\\f.bin"),
        (posix_path("/home/alice/f.bin"), "/home/alice/f.bin"),
        (posix_path("/a"), "/a"),
        (windows_path("é"), "é"),
        (posix_path("é.txt"), "é.txt"),
        (windows_path(""), ""),
    ],
    ids=[
        "windows",
        "linux",
        "short linux, which fits both layouts",
        "windows non-ascii",
        "linux non-ascii",
        "empty, which both layouts read to the same text",
    ],
)
def test_a_pickled_path_is_read_in_the_layout_that_fits_and_is_text(tmp_path: Path, raw: bytes, expected: str) -> None:
    _, rows = _run(tmp_path, [(b"21_guid-1", _download(target_path=pm.bytes_field(14, raw)))])

    assert rows[0]["target_path"] == expected
    assert rows[0]["details"] == {}


@pytest.mark.parametrize(
    "raw",
    [
        # Both layouts fit and both are text: 'ab' as bytes and U+6261 U+6463 as UTF-16.
        _pickled(struct.pack("<i", 2) + b"abcd"),
        # The size of the pickle is not the one it says.
        windows_path("C:\\x")[:-2],
        struct.pack("<I", 100) + b"abcd",
        # Text in neither layout.
        posix_path("x")[:5] + b"\xff\xff\xff",
        b"",
        _pickled(struct.pack("<i", -1)),
        _pickled(struct.pack("<i", 4) + b"a\0b\0"),
    ],
    ids=["both", "short", "size", "not text", "empty bytes", "negative", "nul"],
)
def test_a_path_that_is_not_exactly_one_reading_is_null_with_its_bytes(tmp_path: Path, raw: bytes) -> None:
    _, rows = _run(tmp_path, [(b"21_guid-1", _download(target_path=pm.bytes_field(14, raw)))])

    assert rows[0]["target_path"] is None
    assert rows[0]["details"] == {"undecodable_columns": {"target_path": raw.hex()}}


def test_an_old_put_of_a_deleted_download_is_a_row_that_is_not_the_latest(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact"
    fx.chromium_tree(artifact)
    path = artifact / PROFILE / "shared_proto_db" / "000003.log"
    path.parent.mkdir(parents=True)
    path.write_bytes(
        ldb.log(ldb.batch(1, ("put", b"21_guid-1", _download(start=pm.varint_field(16, WEBKIT_MS)))), ldb.batch(2, ("delete", b"21_guid-1")))
    )
    context = RunContext(host_id="h", artifact_id="a", artifact_type=ArtifactType.BROWSER_DIR, capability=CAPABILITY, output_dir=tmp_path / "out")
    runner = BrowserChildTableRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=CAPABILITY)
    rows = json.loads(json_path.read_text(encoding="utf-8"))

    assert sorted((row["operation"], row["is_latest"], row["download_guid"]) for row in rows) == [("delete", 1, None), ("put", 0, "guid-1")]


def test_a_download_service_entry_has_its_url_path_and_webkit_microsecond_times(tmp_path: Path) -> None:
    request = pm.bytes_field(4, pm.string_field(1, "https://models.test/m.bin") + pm.string_field(2, "GET"))
    base = pm.varint_field(1, 9) + pm.string_field(2, "svc-guid") + request + pm.varint_field(5, 4) + pm.string_field(6, "C:\\models\\m.bin")
    base += (
        pm.varint_field(7, WEBKIT)
        + pm.varint_field(8, WEBKIT + 1_000_000)
        + pm.varint_field(11, 77)
        + pm.bytes_field(20, pm.string_field(1, "k") + pm.string_field(2, "v"))
    )
    chained = base + pm.string_field(16, "https://models.test/redirect") + pm.string_field(16, "https://models.test/final.bin")

    context, rows = _run(tmp_path, [(b"9_chain", chained), (b"9_nochain", base)])

    assert context.warnings == []
    chain = [row for row in rows if row["entry_key"] == "chain"]
    plain = [row for row in rows if row["entry_key"] == "nochain"]
    assert _times(chain) == {"entry_create_time": ISO_US, "entry_completion_time": "2024-06-19T20:43:12.354559Z"}
    assert (chain[0]["client"], chain[0]["download_guid"], chain[0]["target_path"]) == ("DownloadService", "svc-guid", "C:\\models\\m.bin")
    assert (chain[0]["url"], chain[0]["url_chain"]) == (
        "https://models.test/final.bin",
        ["https://models.test/redirect", "https://models.test/final.bin"],
    )
    assert (plain[0]["url"], plain[0]["url_chain"]) == ("https://models.test/m.bin", None)
    # The state is the service's own, and stays in fields.
    assert chain[0]["state"] is None
    assert chain[0]["fields"] == {
        "name_space": 9,
        "request_params": {"url": "https://models.test/m.bin", "method": "GET"},
        "state": 4,
        "bytes_downloaded": 77,
        "custom_data": [{"key": "k", "value": "v"}],
    }


def test_feature_engagement_records_have_the_feature_name_and_keep_their_days_as_numbers(tmp_path: Path) -> None:
    event = (
        pm.string_field(1, "IPH_Download")
        + pm.bytes_field(2, pm.varint_field(1, 19000) + pm.varint_field(2, 3) + pm.varint_field(3, 1))
        + pm.varint_field(4, 1)
    )
    availability = pm.string_field(1, "IPH_Download") + pm.varint_field(2, 18900)

    context, rows = _run(tmp_path, [(b"3_IPH_Download", event), (b"4_IPH_Download", availability)])

    assert context.warnings == []
    by_client = {row["client"]: row for row in rows}
    assert by_client["FeatureEngagementTrackerEventStore"]["feature_name"] == "IPH_Download"
    assert by_client["FeatureEngagementTrackerEventStore"]["fields"] == {
        "events": [{"day": 19000, "count": 3, "snooze_count": 1}],
        "snooze_dismissed": True,
    }
    assert by_client["FeatureEngagementTrackerAvailabilityStore"]["feature_name"] == "IPH_Download"
    assert by_client["FeatureEngagementTrackerAvailabilityStore"]["fields"] == {"day": 18900}
    assert all(row["time_kind"] is None for row in rows)


def test_the_other_clients_the_unknown_numbers_and_keys_of_no_shape(tmp_path: Path) -> None:
    records = [
        (b"37_segment", b"\x0a\x01x"),
        (b"99_future", b"\x01\x02"),
        (b"21_\xff\xfe", _download()),
        (b"no-underscore", b"\x07"),
        (b"_x", b"\x08"),
    ]

    context, rows = _run(tmp_path, records)

    assert context.warnings == []
    by_key = {(row["entry_key"], row["raw_key"]): row for row in rows}
    segment = by_key[("segment", None)]
    assert (segment["client"], segment["value"], segment["record_kind"]) == ("SegmentInfoDatabase", "0a0178", "data")
    future = by_key[("future", None)]
    assert (future["client_id"], future["client"], future["value"]) == (99, None, "0102")
    # A key of a decoded client that is not text keeps its bytes as the raw key.
    binary = by_key[(None, b"21_\xff\xfe".hex())]
    assert (binary["client"], binary["record_kind"], binary["download_guid"]) == ("DownloadDB", "data", "guid-1")
    for key in (b"no-underscore", b"_x"):
        other = by_key[(None, key.hex())]
        assert (other["record_kind"], other["client_id"], other["value"]) == ("other", None, None)


def test_the_metadata_directory_has_a_record_for_each_client_and_the_global_one(tmp_path: Path) -> None:
    state = pm.varint_field(1, 2) + pm.varint_field(3, 1) + pm.varint_field(4, 5)
    metadata = [(b"21_", state), (b"9_", pm.varint_field(3, 3)), (b"__global", pm.varint_field(1, 7)), (b"weird", b"\x01")]

    context, rows = _run(tmp_path, [(b"21_guid-1", _download())], metadata)

    assert context.warnings == []
    by_kind = {(row["record_kind"], row["client"]): row for row in rows}
    assert by_kind[("metadata", "DownloadDB")]["fields"] == {"corruptions": 2, "migration_status": 1, "failure_count": 5}
    assert by_kind[("metadata", "DownloadService")]["fields"] == {"migration_status": 3}
    assert by_kind[("global_metadata", None)]["fields"] == {"corruptions": 7}
    assert by_kind[("other", None)]["raw_key"] == b"weird".hex()
    assert ("data", "DownloadDB") in by_kind
    assert {row["source_file"].rsplit("/", 2)[-2] for row in rows} == {"shared_proto_db", "metadata"}


def test_a_value_that_cannot_be_read_stays_hexadecimal_without_a_warning_and_an_unknown_field_is_a_detail(tmp_path: Path) -> None:
    broken = b"\x0a\xff"
    unknown = pm.string_field(1, "IPH_X") + pm.varint_field(15, 4)

    context, rows = _run(tmp_path, [(b"21_bad", broken), (b"3_unknown", unknown)])

    assert context.warnings == []
    bad = next(row for row in rows if row["entry_key"] == "bad")
    odd = next(row for row in rows if row["entry_key"] == "unknown")
    assert (bad["value"], bad["download_guid"], bad["details"]) == (None, None, {"unparsed_value": broken.hex()})
    assert odd["feature_name"] == "IPH_X"
    assert "unknown_fields" in odd["details"]


@pytest.mark.parametrize("number", ["9223372036854775808", "9" * 4400, "2147483648"])
def test_a_key_with_a_number_too_large_for_a_client_is_a_key_of_no_shape_and_the_records_after_it_are_read(tmp_path: Path, number: str) -> None:
    key = f"{number}_key".encode()
    state = pm.varint_field(1, 2)

    context, rows = _run(tmp_path, [(key, b"\x01"), (b"99_good", b"\x02")], [(f"{number}_".encode(), state), (b"21_", state)])

    assert context.warnings == []
    others = [row for row in rows if row["record_kind"] == "other"]
    assert sorted(row["raw_key"] for row in others) == sorted([key.hex(), f"{number}_".encode().hex()])
    assert all(row["client_id"] is None and row["value"] is None and row["fields"] is None for row in others)
    assert {(row["record_kind"], row["client_id"]) for row in rows if row["record_kind"] != "other"} == {("data", 99), ("metadata", 21)}
