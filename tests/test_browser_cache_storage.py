# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Cache Storage capability through the browser runner (BRW-039, the Cache Storage part; docs/design/14-quality-and-ops.md 14.27).

The caches are written by tests/fixtures/browser/simple_files.py and the protocol buffers by protobuf_messages.py; every value is made up.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import protobuf_messages as pm
from tests.fixtures.browser import simple_files as sf
from tests.fixtures.browser import synthetic as fx
from tests.test_browser_cache import PROFILE

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "chromium_cache_storage"
ORIGIN_DIR = f"{PROFILE}/Service Worker/CacheStorage/" + "ab" * 20
CACHE_DIR = "cd" * 20
CACHE = f"{ORIGIN_DIR}/{CACHE_DIR}"
URL = "https://a.test/style.css"
RESPONDED, RESPONDED_ISO = 13363303391999999, "2024-06-19T20:43:11.999999Z"
ENTRY, ENTRY_ISO = 13363303391354559, "2024-06-19T20:43:11.354559Z"
USED, USED_ISO = 13363303400000000, "2024-06-19T20:43:20.000000Z"
STORAGE_KEY = "https://a.test/"


def _run(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=CAPABILITY, output_dir=tmp_path / "out"
    )
    db_path = BrowserChildTableRunner().run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    BrowserChildTableRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=CAPABILITY)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _header(name: str, value: str) -> bytes:
    return pm.string_field(1, name) + pm.string_field(2, value)


def _metadata(*, entry_time: int | None = ENTRY, response_time: int = RESPONDED, response_extra: bytes = b"", request_extra: bytes = b"") -> bytes:
    request = pm.string_field(1, "GET") + pm.bytes_field(2, _header("Accept", "text/css")) + request_extra
    response = (
        pm.varint_field(1, 200)
        + pm.string_field(2, "OK")
        + pm.varint_field(3, 1)
        + pm.bytes_field(4, _header("Content-Type", "text/css"))
        + pm.varint_field(6, response_time)
        + pm.string_field(8, "https://a.test/first")
        + pm.string_field(8, URL)
        + pm.varint_field(10, 6)
        + pm.string_field(11, "h2")
        + pm.string_field(13, "text/css")
        + pm.varint_field(15, 7)
        + response_extra
    )
    return pm.bytes_field(1, request) + pm.bytes_field(2, response) + (b"" if entry_time is None else pm.varint_field(3, entry_time))


def _metadata_with_header(header: bytes) -> bytes:
    """A metadata whose response has ``header`` as its only header, written as given."""
    request = pm.string_field(1, "GET")
    response = pm.varint_field(1, 200) + pm.string_field(2, "OK") + pm.varint_field(3, 0) + pm.bytes_field(4, header)
    return pm.bytes_field(1, request) + pm.bytes_field(2, response)


def _metadata_without(number: int) -> bytes:
    """A metadata whose response has every required field but the one with this number."""
    required = {1: pm.varint_field(1, 200), 2: pm.string_field(2, "OK"), 3: pm.varint_field(3, 0)}
    required[number] = b""
    return pm.bytes_field(1, pm.string_field(1, "GET")) + pm.bytes_field(2, b"".join(required.values()))


def test_empty_strings_that_are_written_are_valid(tmp_path: Path, chrome: Path) -> None:
    request = pm.string_field(1, "")
    response = (
        pm.varint_field(1, 200) + pm.string_field(2, "") + pm.varint_field(3, 0) + pm.bytes_field(4, pm.string_field(1, "X") + pm.string_field(2, ""))
    )
    _build(chrome, {sf.name(1): sf.entry_file(URL.encode(), pm.bytes_field(1, request) + pm.bytes_field(2, response))}, index_txt=_index())

    _, rows = _run(tmp_path, chrome)

    assert (rows[0]["request_method"], rows[0]["response_status_text"], rows[0]["response_headers"]) == ("", "", [["X", ""]])
    assert "unparsed_metadata" not in rows[0]["details"]


def _index(
    *, name: str = "static", cache_dir: str = CACHE_DIR, wide: str | bytes | None = None, key_field: int = 3, bucket: int | None = 12
) -> bytes:
    cache = pm.string_field(1, name) + pm.string_field(2, cache_dir)
    if wide is not None:
        cache += pm.bytes_field(7, wide if isinstance(wide, bytes) else wide.encode("utf-16-le"))
    index = pm.bytes_field(1, cache) + pm.string_field(key_field, STORAGE_KEY)
    return index + (b"" if bucket is None else pm.varint_field(4, bucket))


def _build(root: Path, files: dict[str, bytes], *, index_txt: bytes | None = None, version: int = 8, where: str = CACHE) -> Path:
    directory = sf.write(root / where, files, real_index=sf.index_file({1: USED}, version=version))
    if index_txt is not None:
        (directory.parent / "index.txt").write_bytes(index_txt)
    return directory


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_an_entry_is_a_row_with_its_cache_request_response_and_streams(tmp_path: Path, chrome: Path) -> None:
    metadata, body, side = _metadata(), b"body{}", b"side"
    files = {sf.name(1): sf.entry_file(URL.encode(), metadata, body), sf.name(1, "1"): sf.companion_file(URL.encode(), side)}
    _build(chrome, files, index_txt=_index())

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert {(row["time_kind"], row["timestamp"]) for row in rows} == {
        ("response_time", RESPONDED_ISO),
        ("entry_time", ENTRY_ISO),
        ("last_used", USED_ISO),
    }
    row = rows[0]
    assert (row["storage_key"], row["bucket_id"], row["cache_name"], row["cache_dir"]) == (STORAGE_KEY, 12, "static", CACHE_DIR)
    assert (row["url"], row["raw_key"], row["entry_hash"], row["key_hash"]) == (URL, None, sf.name(1)[:16], sf.KEY_HASH)
    assert (row["request_method"], row["request_headers"]) == ("GET", [["Accept", "text/css"]])
    assert (row["response_status_code"], row["response_status_text"], row["response_type"]) == (200, "OK", 1)
    assert (row["response_headers"], row["response_url_list"]) == ([["Content-Type", "text/css"]], ["https://a.test/first", URL])
    assert (row["mime_type"], row["connection_info"], row["alpn_protocol"], row["padding"]) == ("text/css", 6, "h2", 7)
    key_end = 24 + len(URL)
    assert row["streams"] == [
        {"stream": 0, "size": len(metadata), "file": f"{CACHE}/{sf.name(1)}", "offset": key_end + len(body) + 24, "sha256": _sha(metadata)},
        {"stream": 1, "size": len(body), "file": f"{CACHE}/{sf.name(1)}", "offset": key_end, "sha256": _sha(body)},
        {"stream": 2, "size": len(side), "file": f"{CACHE}/{sf.name(1, '1')}", "offset": key_end, "sha256": _sha(side)},
    ]
    assert (row["body_size"], row["body_sha256"]) == (len(body), _sha(body))
    assert "body{}" not in json.dumps(rows)


def test_the_names_the_index_gives_come_from_the_u16_name_the_old_origin_and_the_matching_cache(tmp_path: Path, chrome: Path) -> None:
    _build(
        chrome, {sf.name(1): sf.entry_file(URL.encode(), _metadata())}, index_txt=_index(name="utf8-name", wide="Wide ✓", key_field=2, bucket=None)
    )

    _, rows = _run(tmp_path, chrome)

    assert (rows[0]["cache_name"], rows[0]["storage_key"], rows[0]["bucket_id"]) == ("Wide ✓", STORAGE_KEY, None)


def test_a_u16_name_that_does_not_decode_is_not_replaced_by_the_utf8_name(tmp_path: Path, chrome: Path) -> None:
    _build(chrome, {sf.name(1): sf.entry_file(URL.encode(), _metadata())}, index_txt=_index(name="replacement-name", wide=b"\x00\xd8"))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    row = rows[0]
    assert (row["cache_name"], row["storage_key"], row["bucket_id"], row["cache_dir"]) == (None, STORAGE_KEY, 12, CACHE_DIR)
    assert row["details"]["undecodable_columns"] == {"cache_name": "00d8"}
    assert "replacement-name" not in json.dumps(rows)


@pytest.mark.parametrize(
    "index_txt",
    [
        None,
        b"",
        b"\xff\xff\xff",
        _index(cache_dir="other"),
        pm.bytes_field(1, pm.string_field(1, "x") + pm.string_field(2, CACHE_DIR)) + pm.bytes_field(3, b"\xff"),
    ],
    ids=["absent", "empty", "junk", "no-match", "bad-key"],
)
def test_without_a_matching_index_entry_the_names_are_null_and_nothing_is_warned(tmp_path: Path, chrome: Path, index_txt: bytes | None) -> None:
    _build(chrome, {sf.name(1): sf.entry_file(URL.encode(), _metadata())}, index_txt=index_txt)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert (rows[0]["storage_key"], rows[0]["cache_name"], rows[0]["bucket_id"], rows[0]["cache_dir"]) == (None, None, None, CACHE_DIR)
    assert rows[0]["response_status_code"] == 200


def test_a_cache_of_a_non_default_bucket_is_read_too(tmp_path: Path, chrome: Path) -> None:
    where = f"{PROFILE}/WebStorage/7/CacheStorage/{CACHE_DIR}"
    _build(chrome, {sf.name(1): sf.entry_file(URL.encode(), _metadata())}, index_txt=_index(), where=where)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert (rows[0]["cache_name"], rows[0]["source_file"]) == ("static", f"{where}/index")


@pytest.mark.parametrize(
    "stream0",
    [
        b"",
        b"\xff\xff\xff",
        pm.bytes_field(1, pm.string_field(1, "GET")),
        pm.bytes_field(1, b"\xff") + pm.bytes_field(2, b""),
        pm.bytes_field(1, b"") + pm.bytes_field(2, b""),
        _metadata_with_header(pm.string_field(1, "X-Missing")),
        _metadata_with_header(pm.string_field(2, "no-name")),
        _metadata_without(1),
        _metadata_without(2),
        _metadata_without(3),
    ],
    ids=[
        "empty",
        "junk",
        "no-response",
        "truncated-request",
        "empty-messages",
        "header-no-value",
        "header-no-name",
        "no-status",
        "no-text",
        "no-type",
    ],
)
def test_metadata_that_cannot_be_read_leaves_the_columns_null_and_the_hex_in_details(tmp_path: Path, chrome: Path, stream0: bytes) -> None:
    _build(chrome, {sf.name(1): sf.entry_file(URL.encode(), stream0, b"body")}, index_txt=_index())

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    row = rows[0]
    assert (row["url"], row["cache_name"], row["request_method"], row["response_status_code"], row["mime_type"]) == (URL, "static", None, None, None)
    assert row["details"]["unparsed_metadata"] == stream0.hex()
    assert {row["time_kind"] for row in rows} == {"last_used"}
    assert row["body_size"] == 4


def test_a_missing_entry_time_and_a_zero_response_time_give_no_time_rows(tmp_path: Path, chrome: Path) -> None:
    _build(chrome, {sf.name(1): sf.entry_file(URL.encode(), _metadata(entry_time=None, response_time=0))}, index_txt=_index())

    _, rows = _run(tmp_path, chrome)

    assert {row["time_kind"] for row in rows} == {"last_used"}


def test_fields_without_a_column_and_unknown_fields_go_to_details(tmp_path: Path, chrome: Path) -> None:
    extra_response = pm.varint_field(16, 9) + pm.string_field(7, "X-Exposed") + pm.varint_field(19, 1) + pm.varint_field(99, 5)
    extra_request = pm.string_field(3, "frag") + pm.varint_field(4, 1)
    metadata = _metadata(response_extra=extra_response, request_extra=extra_request)
    _build(chrome, {sf.name(1): sf.entry_file(URL.encode(), metadata)}, index_txt=_index())

    _, rows = _run(tmp_path, chrome)

    assert rows[0]["details"] == {
        "request_fragment": "frag",
        "request_is_reload_navigation": True,
        "response_side_data_padding": 9,
        "response_cors_exposed_header_names": ["X-Exposed"],
        "response_has_range_requested": True,
        "unknown_fields": {"2.99": [5]},
    }


@pytest.mark.parametrize(("version", "expected"), [(8, [USED_ISO]), (9, [])], ids=["v8", "v9"])
def test_the_last_use_time_is_the_indexs_and_a_version_9_index_has_none(tmp_path: Path, chrome: Path, version: int, expected: list[str]) -> None:
    _build(chrome, {sf.name(1): sf.entry_file(URL.encode(), _metadata())}, index_txt=_index(), version=version)

    _, rows = _run(tmp_path, chrome)

    assert [row["timestamp"] for row in rows if row["time_kind"] == "last_used"] == expected


def test_a_key_that_is_not_utf8_has_its_bytes_in_raw_key_and_an_unreadable_entry_file_is_skipped(tmp_path: Path, chrome: Path) -> None:
    files = {sf.name(1): sf.entry_file(b"\xff\xfe", _metadata()), sf.name(2): b"junk"}
    _build(chrome, files, index_txt=_index())

    context, rows = _run(tmp_path, chrome)

    assert {(row["entry_hash"], row["url"], row["raw_key"]) for row in rows} == {(sf.name(1)[:16], None, "fffe")}
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_BROWSER_CACHE_INVALID"]
