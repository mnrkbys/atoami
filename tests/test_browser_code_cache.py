# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The code cache capability through the browser runner (BRW-039, the code cache part; docs/design/14-quality-and-ops.md 14.27).

The caches are written by tests/fixtures/browser/simple_files.py; every key and byte is made up.
"""

from __future__ import annotations

import hashlib
import json
import struct
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import simple_files as sf
from tests.fixtures.browser import synthetic as fx
from tests.test_browser_cache import PROFILE

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "chromium_code_cache"
JS = f"{PROFILE}/Code Cache/js"
RESPONDED, RESPONDED_ISO = 13363303391999999, "2024-06-19T20:43:11.999999Z"
USED, USED_ISO = 13363303400000000, "2024-06-19T20:43:20.000000Z"
URL = "https://a.test/app.js"
LOCK = "https://a.test"
CHECKSUM = "AB" * 32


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


def _head(data_size: int, time: int = RESPONDED) -> bytes:
    return struct.pack("<qI", time, data_size)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _resource(url: str = URL, *context: str) -> bytes:
    return b"_key" + " \n".join([url, *context]).encode()


def test_the_three_shapes_of_stream_0_give_the_data_kind_and_size(tmp_path: Path, chrome: Path) -> None:
    inline, big = b"bytecode", b"B" * 5000
    files = {
        sf.name(1): sf.entry_file(_resource(URL, LOCK), _head(len(inline)) + inline, b""),
        sf.name(2): sf.entry_file(_resource("https://a.test/big.js", LOCK), _head(len(big)), big),
        sf.name(3): sf.entry_file(_resource("https://a.test/dup.js", LOCK), _head(20000) + CHECKSUM.encode()),
        sf.name(4): sf.entry_file(CHECKSUM.encode(), b"", b"C" * 20000),
    }
    sf.write(chrome / JS, files, real_index=sf.index_file({1: USED}, version=8))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    by_url = {row["url"]: row for row in rows if row["time_kind"] == "response_time" and row["url"]}
    small = by_url[URL]
    assert (small["cache_type"], small["record_kind"], small["origin_lock"], small["isolation_key"]) == ("js", "resource", LOCK, None)
    assert (small["data_size"], small["data_kind"], small["data_checksum"], small["timestamp"]) == (len(inline), "inline", None, RESPONDED_ISO)
    assert (small["entry_hash"], small["key_hash"], small["cache_key"]) == (sf.name(1)[:16], sf.KEY_HASH, _resource(URL, LOCK).decode())
    assert (by_url["https://a.test/big.js"]["data_size"], by_url["https://a.test/big.js"]["data_kind"]) == (5000, "dedicated")
    dup = by_url["https://a.test/dup.js"]
    assert (dup["data_size"], dup["data_kind"], dup["data_checksum"]) == (20000, "checksum", CHECKSUM)
    assert [(row["time_kind"], row["timestamp"]) for row in rows if row["time_kind"] == "last_used"] == [("last_used", USED_ISO)]
    # A checksum entry's stream 0 is empty: it is a row, with no response time and nothing in details.
    assert not [row for row in rows if row["record_kind"] == "checksum" and row["time_kind"] == "response_time"]
    target = next(row for row in rows if row["record_kind"] == "checksum")
    assert (target["cache_key"], target["url"], target["data_kind"], target["data_size"]) == (CHECKSUM, None, None, None)
    key_end = 24 + len(_resource(URL, LOCK))
    assert small["streams"] == [
        {"stream": 0, "size": 12 + len(inline), "file": f"{JS}/{sf.name(1)}", "offset": key_end + 24, "sha256": _sha(_head(len(inline)) + inline)}
    ]


def test_the_context_of_a_resource_key_is_the_origin_lock_and_the_isolation_key(tmp_path: Path, chrome: Path) -> None:
    files = {
        sf.name(1): sf.entry_file(_resource(URL, LOCK, "https://top.test"), _head(0)),
        sf.name(2): sf.entry_file(_resource(URL), _head(0)),
    }
    sf.write(chrome / JS, files)

    _, rows = _run(tmp_path, chrome)

    got = {(row["origin_lock"], row["isolation_key"]) for row in rows}
    assert got == {(LOCK, "https://top.test"), (None, None)}


def test_a_digest_key_and_other_keys(tmp_path: Path, chrome: Path) -> None:
    files = {
        sf.name(1): sf.entry_file(b"_digest\x00\xff\x01", b""),
        sf.name(2): sf.entry_file(b"\xff\xfe", b""),
        sf.name(3): sf.entry_file(b"something else", b""),
    }
    sf.write(chrome / JS, files)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    kinds = {row["entry_hash"]: (row["record_kind"], row["cache_key"], row["raw_key"]) for row in rows}
    assert kinds == {
        sf.name(1)[:16]: ("digest", None, b"_digest\x00\xff\x01".hex()),
        sf.name(2)[:16]: ("other", None, "fffe"),
        sf.name(3)[:16]: ("other", "something else", None),
    }


@pytest.mark.parametrize(
    "stream0",
    [
        b"",
        b"\x01" * 11,
        _head(10) + b"short",
        _head(4096) + b"x",
        _head(5000) + b"x" * 7,
        _head(5000) + b"\xff" * 64,
        _head(20000) + b"PAYLOAD!" * 8,
        _head(20000) + b"ab" * 32,
    ],
    ids=["empty", "short", "inline-mismatch", "inline-limit-mismatch", "odd-rest", "non-ascii-checksum", "ascii-payload", "lowercase-checksum"],
)
def test_a_stream_0_that_fits_no_shape_keeps_only_its_first_12_bytes_in_details(tmp_path: Path, chrome: Path, stream0: bytes) -> None:
    sf.write(chrome / JS, {sf.name(1): sf.entry_file(_resource(URL, LOCK), stream0, b"one")})

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    row = rows[0]
    assert (row["data_size"], row["data_kind"], row["data_checksum"]) == (None, None, None)
    assert row["details"]["unparsed_header"] == stream0[:12].hex()
    assert row["details"]["stream0_size"] == len(stream0)
    assert len(row["details"]["unparsed_header"]) <= 24
    assert {stream["stream"] for stream in row["streams"]} == ({0, 1} if stream0 else {1})
    assert (row["time_kind"] == "response_time") == (len(stream0) >= 12)


def test_a_64_byte_ascii_tail_that_is_no_checksum_key_is_not_stored(tmp_path: Path, chrome: Path) -> None:
    sf.write(chrome / JS, {sf.name(1): sf.entry_file(_resource(URL, LOCK), _head(20000) + b"PAYLOAD!" * 8)})

    _, rows = _run(tmp_path, chrome)

    assert "PAYLOAD" not in json.dumps(rows)
    assert rows[0]["data_checksum"] is None


def test_the_bytes_of_the_data_are_nowhere_in_a_row(tmp_path: Path, chrome: Path) -> None:
    secret = b"SECRETBYTECODE"
    sf.write(chrome / JS, {sf.name(1): sf.entry_file(_resource(URL, LOCK), _head(5000) + secret, b"")})

    _, rows = _run(tmp_path, chrome)

    assert secret.decode() not in json.dumps(rows)
    assert secret.hex() not in json.dumps(rows)


def test_each_cache_directory_is_a_cache_type_and_a_directory_that_is_not_simple_is_skipped(tmp_path: Path, chrome: Path) -> None:
    for kind in ("js", "wasm", "webui_js"):
        sf.write(chrome / PROFILE / "Code Cache" / kind, {sf.name(1): sf.entry_file(_resource(f"https://{kind}.test/"), _head(0))})
    (chrome / PROFILE / "Code Cache" / "other").mkdir()

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert {row["cache_type"] for row in rows} == {"js", "wasm", "webui_js"}


def test_an_entry_file_that_cannot_be_read_is_skipped_with_a_warning(tmp_path: Path, chrome: Path) -> None:
    sf.write(chrome / JS, {sf.name(1): b"junk", sf.name(2): sf.entry_file(_resource(URL, LOCK), _head(0))})

    context, rows = _run(tmp_path, chrome)

    assert {row["entry_hash"] for row in rows} == {sf.name(2)[:16]}
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_BROWSER_CACHE_INVALID"]
