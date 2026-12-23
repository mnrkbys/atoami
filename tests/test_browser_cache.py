# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The HTTP cache capability through the browser runner (BRW-031; docs/design/14-quality-and-ops.md 14.27).

The caches are written by tests/fixtures/browser/blockfile_files.py; every key and body is made up here.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import blockfile_files as bf
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "chromium_cache"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
CACHE = f"{PROFILE}/Cache/Cache_Data"
CREATED, USED, MODIFIED = 13363303391354559, 13363303400000000, 13363303400000001
CREATED_ISO, USED_ISO, MODIFIED_ISO = "2024-06-19T20:43:11.354559Z", "2024-06-19T20:43:20.000000Z", "2024-06-19T20:43:20.000001Z"
KEY = b"1/0/https://a.test/index.html"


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


def _write(root: Path, cache: bf.Cache, **options: Any) -> Path:  # noqa: ANN401 -- the options of Cache.write
    directory = root / CACHE
    cache.write(directory, **options)
    return directory


def _urls(rows: list[dict[str, Any]]) -> list[str | None]:
    return sorted({row["url"] for row in rows}, key=str)


def _entry(rows: list[dict[str, Any]], url: str) -> dict[str, Any]:
    return next(row for row in rows if row["url"] == url)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_the_entries_the_hash_table_and_the_chains_reach_are_rows_in_either_version(tmp_path: Path, chrome: Path) -> None:
    for version in (0x20001, 0x30000):
        cache = bf.Cache(version=version)
        third = cache.add_entry(b"1/0/https://a.test/3")
        second = cache.add_entry(b"1/0/https://a.test/2", following=third)
        first = cache.add_entry(b"1/0/https://a.test/1", following=second)
        cache.link(0, first)
        cache.link(9, cache.add_entry(b"1/0/https://a.test/other-bucket"))
        _write(chrome, cache)

        context, rows = _run(tmp_path / f"v{version}", chrome)

        assert context.warnings == []
        assert {row["url"] for row in rows} == {"https://a.test/1", "https://a.test/2", "https://a.test/3", "https://a.test/other-bucket"}
        assert sorted(row["row_id"] for row in rows if row["time_kind"] == "creation_time") == [0, 1, 2, 3]


def test_a_chain_that_returns_to_an_entry_it_has_seen_stops_and_an_entry_in_two_chains_is_one_row(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    first = cache.add_entry(b"1/0/https://a.test/1")
    # The second entry's next is the first, and the first's next is patched to the second below.
    second = cache.add_entry(b"1/0/https://a.test/2", following=first)
    blocks = cache.blocks[1]
    start = (first & 0xFFFF) * 256 + bf.HEADER
    blocks[start + 4 : start + 8] = second.to_bytes(4, "little")
    cache.link(0, first)
    cache.link(1, second)
    cache.link(2, first)
    _write(chrome, cache)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert sorted({row["url"] for row in rows}) == ["https://a.test/1", "https://a.test/2"]


def test_an_entry_has_its_counts_hash_state_and_address_and_two_times_from_its_rankings_node(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    address = cache.add_entry(KEY, creation=CREATED, last_used=USED, modified=MODIFIED, key_hash=0x1234ABCD, reuse=7, refetch=2, state=1, flags=3)
    cache.link(0, address)
    _write(chrome, cache)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert {(row["time_kind"], row["timestamp"]) for row in rows} == {
        ("creation_time", CREATED_ISO),
        ("last_used", USED_ISO),
        ("no_longer_used_last_modified", MODIFIED_ISO),
    }
    row = rows[0]
    assert [row[name] for name in ("entry_address", "key_hash", "reuse_count", "refetch_count", "entry_state", "entry_flags")] == [
        address,
        0x1234ABCD,
        7,
        2,
        1,
        3,
    ]
    assert row["source_file"] == f"{CACHE}/index"
    assert (row["record_kind"], row["cache_key"], row["url"], row["isolation_key"], row["raw_key"]) == (
        "http",
        KEY.decode(),
        "https://a.test/index.html",
        None,
        None,
    )


def test_a_zero_time_is_no_time(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(KEY, creation=0, last_used=0, modified=0))
    _write(chrome, cache)

    _, rows = _run(tmp_path, chrome)

    (row,) = rows
    assert (row["timestamp"], row["time_kind"]) == (None, None)


@pytest.mark.parametrize(
    ("key", "kind", "url", "isolation"),
    [
        (b"1/0/https://a.test/", "http", "https://a.test/", None),
        (b"0/0/https://a.test/x?y=1", "http", "https://a.test/x?y=1", None),
        (b"1/1234567/https://a.test/upload", "http", "https://a.test/upload", None),
        (b"1524768426405401/https://github.com/session", "http", "https://github.com/session", None),
        (b"1/2/3/https://a.test/", "other", None, None),
        (b"7/_dk_https://top.test https://a.test/x", "http", "https://a.test/x", "https://top.test"),
        (b"1/0/_dk_https://top.test https://top.test https://a.test/x", "http", "https://a.test/x", "https://top.test https://top.test"),
        (b"1/0/_dk_s_https://top.test https://top.test https://a.test/x", "http", "https://a.test/x", "s_https://top.test https://top.test"),
        (
            b"1/0/_dk_cn_s_https://top.test https://a.test https://a.test/x%20y",
            "http",
            "https://a.test/x%20y",
            "cn_s_https://top.test https://a.test",
        ),
        (b"1/0/_dk_nospace", "other", None, None),
        (b"Range_1/0/https://a.test/video:052af76:4", "other", None, None),
        (b"1/0/Range_1/0/https://a.test/video:052af76:4", "other", None, None),
        (b"1/0/not a url", "other", None, None),
        (b"1/0/data:text/plain,hello", "http", "data:text/plain,hello", None),
        (b"quicserverinfo:https://a.test:443", "quic_server_info", "https://a.test:443", None),
        (b"https://a.test/no-prefix", "http", "https://a.test/no-prefix", None),
        (b"_dk_https://top.test https://a.test/old-double", "http", "https://a.test/old-double", "https://top.test"),
        (b"", "other", None, None),
    ],
)
def test_the_key_is_split_into_the_kind_the_url_and_the_isolation_key(
    tmp_path: Path, chrome: Path, key: bytes, kind: str, url: str | None, isolation: str | None
) -> None:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(key))
    _write(chrome, cache)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    row = rows[0]
    assert (row["record_kind"], row["url"], row["isolation_key"], row["cache_key"]) == (kind, url, isolation, key.decode())


def test_a_key_that_is_not_utf8_is_other_with_its_bytes(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(b"1/0/https://a.test/\xff\xfe"))
    _write(chrome, cache)

    _, rows = _run(tmp_path, chrome)

    row = rows[0]
    assert (row["record_kind"], row["cache_key"], row["url"], row["raw_key"]) == ("other", None, None, b"1/0/https://a.test/\xff\xfe".hex())


def test_a_key_that_is_longer_than_the_first_block_runs_on_in_the_next_blocks_or_in_a_long_key(tmp_path: Path, chrome: Path) -> None:
    long_url = "https://a.test/" + "x" * 500
    very_long = "https://a.test/" + "y" * 3000
    cache = bf.Cache()
    cache.link(0, cache.add_entry(b"1/0/" + long_url.encode(), blocks=3))
    key = b"1/0/" + very_long.encode()
    in_block = cache.put_block(4, key)
    cache.link(1, cache.add_entry(key, long_key=in_block))
    outside = b"1/0/https://a.test/" + b"z" * 6000
    cache.link(2, cache.add_entry(outside, long_key=cache.put_external(outside)))
    _write(chrome, cache)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert sorted(len(url) for url in {row["url"] for row in rows}) == [len(long_url), len(very_long), 15 + 6000]


def test_every_stream_gets_its_file_offset_size_and_sha256_and_the_body_is_the_first_stream(tmp_path: Path, chrome: Path) -> None:
    small, medium, large, block_4k = b"headers" * 3, b"b" * 2000, b"c" * 5000, b"d" * 3000
    cache = bf.Cache()
    entry = cache.add_entry(KEY, {0: small, 1: large, 2: medium, 3: (cache.put_block(4, block_4k), len(block_4k))})
    cache.link(0, entry)
    _write(chrome, cache)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    row = rows[0]
    streams = {item["stream"]: item for item in row["streams"]}
    assert sorted(streams) == [0, 1, 2, 3]
    cache_dir = CACHE
    assert (streams[0]["size"], streams[0]["file"], streams[0]["sha256"]) == (len(small), f"{cache_dir}/data_1", _sha(small))
    assert streams[1]["file"].startswith(f"{cache_dir}/f_")
    assert (streams[1]["offset"], streams[1]["sha256"]) == (0, _sha(large))
    assert (streams[2]["file"], streams[2]["sha256"]) == (f"{cache_dir}/data_2", _sha(medium))
    assert (streams[3]["file"], streams[3]["size"], streams[3]["sha256"]) == (f"{cache_dir}/data_3", len(block_4k), _sha(block_4k))
    assert (row["body_size"], row["body_sha256"]) == (len(large), _sha(large))
    # The offset and file name are those of the evidence: the bytes are really there.
    start = streams[0]["offset"]
    assert (chrome / streams[0]["file"]).read_bytes()[start : start + streams[0]["size"]] == small


def test_a_stream_of_size_zero_is_left_out_and_an_entry_without_streams_has_none(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(KEY, {1: b"x"}))
    cache.link(1, cache.add_entry(b"1/0/https://a.test/none"))
    _write(chrome, cache)

    _, rows = _run(tmp_path, chrome)

    assert [item["stream"] for item in _entry(rows, "https://a.test/index.html")["streams"]] == [1]
    empty = _entry(rows, "https://a.test/none")
    assert (empty["streams"], empty["body_size"], empty["body_sha256"]) == (None, None, None)


def test_an_external_file_that_is_gone_has_a_null_hash_and_is_named_in_details_without_a_warning(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    gone = cache.put_external(b"x" * 5000, write=False)
    cache.link(0, cache.add_entry(KEY, {1: b"b" * 5000, 2: (gone, 5000)}))
    _write(chrome, cache)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    row = rows[0]
    missing = [item for item in row["streams"] if item["sha256"] is None]
    assert [item["stream"] for item in missing] == [2]
    assert row["details"] == {"missing_files": [f"f_{gone & 0xFFFFFF:06x}"]}


def _warning_count(context: RunContext) -> int:
    return sum(warning.startswith("W_BROWSER_CACHE_INVALID") for warning in context.warnings)


def test_a_block_that_cannot_be_read_skips_its_entry_or_stream_with_a_warning_and_the_other_entries_stay(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(b"1/0/https://a.test/good", {1: b"ok"}))
    cache.link(1, bf.address(2, 1, 60000))  # an entry address beyond the end of data_1
    cache.link(2, bf.address(3, 2, 1))  # an address of the wrong type for an entry
    cache.link(3, cache.add_entry(b"1/0/https://a.test/far", {1: (bf.address(2, 1, 50000), 10), 2: (bf.address(2, 5, 1), 10), 3: (0x12345678, 10)}))
    cache.link(4, cache.add_entry(b"1/0/https://a.test/no-node", rankings=bf.address(1, 0, 9000)))
    cache.link(5, cache.add_entry(b"1/0/https://a.test/oversize", {1: (cache.put_block(2, b"x"), 5000)}))
    _write(chrome, cache)

    context, rows = _run(tmp_path, chrome)

    assert _urls(rows) == ["https://a.test/far", "https://a.test/good", "https://a.test/no-node", "https://a.test/oversize"]
    assert _entry(rows, "https://a.test/far")["streams"] is None
    assert (_entry(rows, "https://a.test/no-node")["timestamp"], _entry(rows, "https://a.test/no-node")["time_kind"]) == (
        CREATED_ISO,
        "creation_time",
    )
    assert _entry(rows, "https://a.test/oversize")["streams"] is None
    # One warning for each block that could not be read: the entry beyond data_1, the entry of the wrong type, three streams, the
    # rankings node and the stream larger than its blocks.
    assert _warning_count(context) == 7  # noqa: PLR2004
    assert all("Cache_Data" in warning for warning in context.warnings)


def test_a_block_file_that_is_absent_skips_the_entries_in_it(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(b"1/0/https://a.test/a", {1: b"ok", 2: b"y" * 2000}))
    _write(chrome, cache)
    (chrome / CACHE / "data_2").unlink()

    context, rows = _run(tmp_path, chrome)

    assert [item["stream"] for item in rows[0]["streams"]] == [1]
    assert _warning_count(context) == 1


@pytest.mark.parametrize("case", ["bad magic", "unknown version", "short header", "short table"])
def test_an_index_that_cannot_be_read_gives_no_rows_and_a_warning(tmp_path: Path, chrome: Path, case: str) -> None:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(KEY))
    index = {
        "bad magic": cache.index(magic=0x12345678),
        "unknown version": cache.index(version=0x40000),
        "short header": cache.index()[:100],
        "short table": cache.index()[:-8],
    }[case]
    _write(chrome, cache, index=index)

    context, rows = _run(tmp_path, chrome)

    assert rows == []
    assert _warning_count(context) == 1


def test_a_directory_that_only_holds_the_cache_is_not_a_cache_and_old_chromium_keeps_its_cache_in_cache(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(KEY))
    cache.write(chrome / PROFILE / "Cache" / "Cache_Data")
    old = bf.Cache()
    old.link(0, old.add_entry(b"1/0/https://old.test/"))

    context, rows = _run(tmp_path / "new", chrome)

    assert context.warnings == []
    assert _urls(rows) == ["https://a.test/index.html"]
    (chrome / PROFILE / "Cache" / "Cache_Data" / "index").unlink()
    old.write(chrome / PROFILE / "Cache")
    context, rows = _run(tmp_path / "old", chrome)
    assert _urls(rows) == ["https://old.test/"]


def test_a_cache_directory_without_an_index_but_with_block_files_is_a_cache_that_cannot_be_read(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(KEY))
    _write(chrome, cache)
    (chrome / CACHE / "index").unlink()

    context, rows = _run(tmp_path, chrome)

    assert rows == []
    assert _warning_count(context) == 1


def test_a_file_that_is_a_link_out_of_the_artifact_is_not_read(tmp_path: Path, chrome: Path) -> None:
    outside = tmp_path / "outside"
    outside.write_bytes(b"secret" * 1000)
    cache = bf.Cache()
    cache.link(0, cache.add_entry(KEY, {1: b"b" * 5000}))
    directory = _write(chrome, cache)
    external = next(directory.glob("f_*"))
    external.unlink()
    external.symlink_to(outside)

    context, rows = _run(tmp_path, chrome)

    row = rows[0]
    assert context.warnings == []
    assert [item["sha256"] for item in row["streams"]] == [None]
    assert row["details"] == {"missing_files": [external.name]}


def test_an_entry_whose_key_cannot_be_read_does_not_cut_its_chain(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    last = cache.add_entry(b"1/0/https://a.test/survivor")
    broken = cache.add_entry(b"1/0/https://a.test/broken", following=last, key_length=-1)
    cache.link(0, cache.add_entry(b"1/0/https://a.test/head", following=broken))
    _write(chrome, cache)

    context, rows = _run(tmp_path, chrome)

    assert _urls(rows) == ["https://a.test/head", "https://a.test/survivor"]
    assert _warning_count(context) == 1


def test_a_long_key_in_blocks_is_bounded_by_the_blocks_it_was_given(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    block = cache.put_block(2, b"1/0/https://a.test/" + b"k" * 40)
    cache.put_block(2, b"NEIGHBOUR-BLOCK-THE-KEY-MUST-NOT-RUN-INTO".ljust(256, b"."))
    cache.link(0, cache.add_entry(b"x" * 300, long_key=block))
    cache.link(1, cache.add_entry(b"1/0/https://a.test/fine"))
    _write(chrome, cache)

    context, rows = _run(tmp_path, chrome)

    assert _urls(rows) == ["https://a.test/fine"]
    assert all("NEIGHBOUR" not in str(row["cache_key"]) for row in rows)
    assert _warning_count(context) == 1


def test_an_external_file_that_exists_but_cannot_be_read_is_a_warning_and_its_stream_is_left_out(
    tmp_path: Path, chrome: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(KEY, {1: b"b" * 5000}))
    cache.link(1, cache.add_entry(b"1/0/https://a.test/second", {1: b"s" * 5000}))
    directory = _write(chrome, cache)
    unreadable = min(directory.glob("f_*"))
    original = type(unreadable).open

    def refusing(self: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- the signature of Path.open
        if self.name == unreadable.name:
            raise PermissionError(13, "Permission denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(type(unreadable), "open", refusing)

    context, rows = _run(tmp_path, chrome)

    broken = next(row for row in rows if row["url"] == "https://a.test/index.html")
    assert (broken["streams"], broken["details"]) == (None, {})
    assert _warning_count(context) == 1
    other = next(row for row in rows if row["url"] == "https://a.test/second")
    assert [item["stream"] for item in other["streams"]] == [1]


def test_an_external_file_whose_bytes_cannot_be_read_is_a_warning_not_a_missing_file(
    tmp_path: Path, chrome: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from atoami.runners.browser import blockfile  # noqa: PLC0415

    cache = bf.Cache()
    cache.link(0, cache.add_entry(KEY, {1: b"b" * 5000}))
    _write(chrome, cache)
    monkeypatch.setattr(blockfile.Cache, "sha256", lambda *_: None)

    context, rows = _run(tmp_path, chrome)

    assert rows[0]["streams"] is None
    assert rows[0]["details"] == {}
    assert _warning_count(context) == 1


def test_an_entry_whose_continuation_blocks_are_missing_does_not_cut_its_chain(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    survivor = cache.add_entry(b"1/0/https://a.test/survivor")
    cache.link(0, cache.add_entry(b"1/0/" + b"https://a.test/" + b"x" * 480, following=survivor, blocks=3))
    directory = _write(chrome, cache)
    data = directory / "data_1"
    survivor_blocks = (survivor & 0xFFFF) * 256 + bf.HEADER + 256
    first_block_end = (cache.table[0] & 0xFFFF) * 256 + bf.HEADER + 256
    # Keep the survivor (written first) and only the first block of the long entry (written after it).
    data.write_bytes(data.read_bytes()[: max(survivor_blocks, first_block_end)])

    context, rows = _run(tmp_path, chrome)

    assert _urls(rows) == ["https://a.test/survivor"]
    assert _warning_count(context) == 1
