# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Simple-format caches through the HTTP cache capability (BRW-038; docs/design/14-quality-and-ops.md 14.27).

The caches are written by tests/fixtures/browser/simple_files.py and the response infos by response_pickles.py; every value is made up.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

import pytest

from tests.fixtures.browser import blockfile_files as bf
from tests.fixtures.browser import response_pickles as rp
from tests.fixtures.browser import simple_files as sf
from tests.fixtures.browser import synthetic as fx
from tests.test_browser_cache import CACHE, PROFILE, _run

if TYPE_CHECKING:
    from pathlib import Path

SCRIPT_CACHE = f"{PROFILE}/Service Worker/ScriptCache"
KEY = b"1/0/https://a.test/index.html"
USED, USED_ISO = 13363303400000000, "2024-06-19T20:43:20.000000Z"
BLOCKFILE_ONLY = ("entry_address", "reuse_count", "refetch_count", "entry_state", "entry_flags")


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _info(status: str = "HTTP/1.1 200 OK") -> bytes:
    pickle = rp.Pickle().int(rp.VERSION).int64(rp.REQUESTED).int64(rp.RESPONDED).string(rp.headers(status, "Content-Type: text/html"))
    return pickle.string("93.184.216.34").uint16(443).build()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rows(rows: list[dict[str, Any]], url: str) -> list[dict[str, Any]]:
    return [row for row in rows if row["url"] == url]


def test_a_simple_http_entry_is_a_row_with_its_response_info_and_streams(tmp_path: Path, chrome: Path) -> None:
    info, body, extra = _info(), b"<html>", b"side"
    files = {sf.name(0xAB): sf.entry_file(KEY, info, body), sf.name(0xAB, "1"): sf.companion_file(KEY, extra)}
    sf.write(chrome / CACHE, files, real_index=sf.index_file({0xAB: USED}))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    row = next(row for row in rows if row["time_kind"] == "last_used")
    assert (row["cache_format"], row["entry_hash"], row["key_hash"], row["record_kind"]) == ("simple", "00000000000000ab", sf.KEY_HASH, "http")
    assert (row["url"], row["http_status_code"], row["content_type"], row["socket_port"]) == ("https://a.test/index.html", 200, "text/html", 443)
    assert row["timestamp"] == USED_ISO
    assert all(row[name] is None for name in (*BLOCKFILE_ONLY, "service_worker_resource_id"))
    key_end = 24 + len(KEY)
    zero_file, one_file = f"{CACHE}/{sf.name(0xAB)}", f"{CACHE}/{sf.name(0xAB, '1')}"
    assert row["streams"] == [
        {"stream": 0, "size": len(info), "file": zero_file, "offset": key_end + len(body) + 24, "sha256": _sha(info)},
        {"stream": 1, "size": len(body), "file": zero_file, "offset": key_end, "sha256": _sha(body)},
        {"stream": 2, "size": len(extra), "file": one_file, "offset": key_end, "sha256": _sha(extra)},
    ]
    assert (row["body_size"], row["body_sha256"]) == (len(body), _sha(body))


def test_the_key_sha256_of_a_version_5_entry_is_skipped_over(tmp_path: Path, chrome: Path) -> None:
    info = _info()
    sf.write(chrome / CACHE, {sf.name(1): sf.entry_file(KEY, info, b"x", key_sha256=True)})

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert rows[0]["http_status_code"] == 200
    assert {stream["stream"]: stream["sha256"] for stream in rows[0]["streams"]} == {0: _sha(info), 1: _sha(b"x")}


def test_a_companion_file_without_its_entry_file_is_not_a_row_and_a_sparse_file_is_one_stream(tmp_path: Path, chrome: Path) -> None:
    sparse = b"\x01" * 40
    files = {
        sf.name(1): sf.entry_file(KEY, _info()),
        sf.name(1, "s"): sparse,
        sf.name(2, "1"): sf.companion_file(b"orphan", b"data"),
        sf.name(3, "s"): sparse,
    }
    sf.write(chrome / CACHE, files)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert {row["entry_hash"] for row in rows} == {sf.name(1)[:16]}
    assert rows[0]["streams"][-1] == {
        "stream": "sparse",
        "size": 40,
        "file": f"{CACHE}/{sf.name(1, 's')}",
        "offset": 0,
        "sha256": _sha(sparse),
    }


@pytest.mark.parametrize(
    "bad",
    [
        sf.entry_file(KEY, b"x", magic=1),
        sf.entry_file(KEY, b"x", version=4),
        sf.entry_file(KEY, b"x", eof_magic=1),
        sf.entry_file(KEY, b"x")[:30],
        sf.entry_file(KEY, b"x")[:-1],
        b"",
    ],
    ids=["magic", "version", "eof-magic", "short", "cut", "empty"],
)
def test_an_entry_file_that_cannot_be_read_is_skipped_with_a_warning_and_the_others_stay(tmp_path: Path, chrome: Path, bad: bytes) -> None:
    sf.write(chrome / CACHE, {sf.name(1): bad, sf.name(2): sf.entry_file(b"1/0/https://b.test/", _info())})

    context, rows = _run(tmp_path, chrome)

    assert {row["url"] for row in rows} == {"https://b.test/"}
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_BROWSER_CACHE_INVALID"]


@pytest.mark.parametrize(
    ("version", "listed", "expected"),
    [(8, True, USED_ISO), (9, True, USED_ISO), (8, False, None), (9, False, None)],
    ids=["v8", "v9", "v8-unlisted", "v9-unlisted"],
)
def test_the_last_use_time_is_the_indexs_and_an_entry_the_index_does_not_list_is_still_read(
    tmp_path: Path, chrome: Path, version: int, listed: bool, expected: str | None
) -> None:
    sf.write(chrome / CACHE, {sf.name(1): sf.entry_file(KEY, _info())}, real_index=sf.index_file({1: USED} if listed else {2: USED}, version=version))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert [row["timestamp"] for row in rows if row["time_kind"] == "last_used"] == ([expected] if expected else [])
    assert {row["url"] for row in rows} == {"https://a.test/index.html"}


@pytest.mark.parametrize("real_index", [None, b"", b"junk" * 20, sf.index_file({1: USED}, magic=7), sf.index_file({1: USED}, version=7)])
def test_an_index_that_is_absent_or_unreadable_gives_no_times_and_no_warning(tmp_path: Path, chrome: Path, real_index: bytes | None) -> None:
    sf.write(chrome / CACHE, {sf.name(1): sf.entry_file(KEY, _info())}, real_index=real_index)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert "last_used" not in {row["time_kind"] for row in rows}
    assert {row["url"] for row in rows} == {"https://a.test/index.html"}


def test_script_cache_entries_are_service_worker_scripts_keyed_by_resource_id_and_a_version_9_index_has_no_time_for_them(
    tmp_path: Path, chrome: Path
) -> None:
    files = {sf.name(1): sf.entry_file(b"37", _info(), b"script"), sf.name(2): sf.entry_file(b"not-a-number", b"x")}
    sf.write(chrome / SCRIPT_CACHE, files, real_index=sf.index_file({1: USED, 2: USED}, version=9))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert not [row for row in rows if row["time_kind"] == "last_used"]
    script = next(row for row in rows if row["entry_hash"] == sf.name(1)[:16])
    assert (script["record_kind"], script["service_worker_resource_id"], script["cache_key"], script["url"]) == (
        "service_worker_script",
        37,
        "37",
        None,
    )
    assert (script["cache_format"], script["http_status_code"], script["content_type"], script["body_size"]) == ("simple", 200, "text/html", 6)
    other = next(row for row in rows if row["entry_hash"] == sf.name(2)[:16])
    assert (other["record_kind"], other["service_worker_resource_id"]) == ("other", None)


def test_a_version_8_index_gives_a_script_cache_entry_its_time(tmp_path: Path, chrome: Path) -> None:
    sf.write(chrome / SCRIPT_CACHE, {sf.name(1): sf.entry_file(b"5", _info())}, real_index=sf.index_file({1: USED}, version=8))

    _, rows = _run(tmp_path, chrome)

    assert [(row["time_kind"], row["timestamp"]) for row in rows if row["time_kind"] == "last_used"] == [("last_used", USED_ISO)]


def test_the_format_follows_the_index_magic_number(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(KEY, {0: _info(), 1: b"body"}))
    cache.write(chrome / CACHE)
    sf.write(chrome / SCRIPT_CACHE, {sf.name(1): sf.entry_file(b"5", _info())})

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert {(row["cache_format"], row["record_kind"]) for row in rows} == {("blockfile", "http"), ("simple", "service_worker_script")}
    blockfile_row = next(row for row in rows if row["cache_format"] == "blockfile")
    assert blockfile_row["entry_hash"] is None
    assert blockfile_row["entry_address"] is not None


def test_a_directory_without_an_index_is_not_a_cache_and_is_not_warned_about(tmp_path: Path, chrome: Path) -> None:
    directory = sf.write(chrome / SCRIPT_CACHE, {sf.name(1): sf.entry_file(b"5", _info())})
    (directory / "index").unlink()

    context, rows = _run(tmp_path, chrome)

    assert rows == []
    assert context.warnings == []


def test_a_cache_with_more_entries_than_file_descriptors_is_read_whole(tmp_path: Path, chrome: Path) -> None:
    resource = pytest.importorskip("resource")  # Unix only: Windows has no descriptor limit to lower

    files = {sf.name(number): sf.entry_file(b"1/0/https://a.test/%d" % number, _info(), b"body") for number in range(100)}
    sf.write(chrome / CACHE, files)
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(soft, 64), hard))
    try:
        context, rows = _run(tmp_path, chrome)
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))

    assert context.warnings == []
    assert len({row["entry_hash"] for row in rows}) == 100


@pytest.mark.parametrize(
    "companion",
    [b"X" * 80, sf.companion_file(b"other-key", b"data"), sf.companion_file(KEY, b"data")[:-1], sf.companion_file(KEY, b"data")[:-24] + b"\0" * 24],
    ids=["junk", "other-key", "cut", "end-magic"],
)
def test_a_companion_file_that_is_not_the_entrys_is_reported_and_has_no_stream(tmp_path: Path, chrome: Path, companion: bytes) -> None:
    sf.write(chrome / CACHE, {sf.name(1): sf.entry_file(KEY, _info(), b"body"), sf.name(1, "1"): companion})

    context, rows = _run(tmp_path, chrome)

    assert [warning.split(":")[0] for warning in context.warnings] == ["W_BROWSER_CACHE_INVALID"]
    assert {stream["stream"] for stream in rows[0]["streams"]} == {0, 1}


@pytest.mark.parametrize("key", [b"9223372036854775808", b"9" * 5000, b"-1", b"1 2"])
def test_a_script_cache_key_that_is_no_resource_id_is_other_and_the_good_entries_stay(tmp_path: Path, chrome: Path, key: bytes) -> None:
    sf.write(chrome / SCRIPT_CACHE, {sf.name(1): sf.entry_file(b"37", _info()), sf.name(2): sf.entry_file(key, _info())})

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    kinds = {row["entry_hash"]: (row["record_kind"], row["service_worker_resource_id"]) for row in rows}
    assert kinds == {sf.name(1)[:16]: ("service_worker_script", 37), sf.name(2)[:16]: ("other", None)}
    assert next(row for row in rows if row["entry_hash"] == sf.name(2)[:16])["cache_key"] == key.decode()
