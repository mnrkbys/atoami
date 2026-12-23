# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The response info of the HTTP cache capability through the browser runner (BRW-031; docs/design/14-quality-and-ops.md 14.27).

The caches are written by tests/fixtures/browser/blockfile_files.py and the response infos by response_pickles.py; every value is
made up here.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

import pytest

from tests.fixtures.browser import blockfile_files as bf
from tests.fixtures.browser import response_pickles as rp
from tests.fixtures.browser import synthetic as fx
from tests.test_browser_cache import CACHE, KEY, _run

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from atoami.runners.base import RunContext

REQUEST_ISO, RESPONSE_ISO, ORIGINAL_ISO = "2024-06-19T20:43:11.354559Z", "2024-06-19T20:43:11.999999Z", "2024-06-19T20:41:40.000000Z"


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _read(tmp_path: Path, chrome: Path, stream: bytes) -> tuple[RunContext, dict[str, Any]]:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(KEY, {0: stream, 1: b"body"}))
    cache.write(chrome / CACHE)
    context, rows = _run(tmp_path, chrome)
    return context, rows[0]


def _basic(
    flags: int = rp.VERSION, *, status: str = "HTTP/1.1 200 OK", lines: tuple[str, ...] = ("Content-Type: text/html", "Content-Length: 4")
) -> rp.Pickle:
    return rp.Pickle().int(flags).int64(rp.REQUESTED).int64(rp.RESPONDED).string(rp.headers(status, *lines))


def _tail(pickle: rp.Pickle, host: str = "93.184.216.34", port: int = 443) -> bytes:
    return pickle.string(host).uint16(port).build()


def test_a_plain_response_has_its_times_status_headers_and_server(tmp_path: Path, chrome: Path) -> None:
    context, row = _read(tmp_path, chrome, _tail(_basic()))

    assert context.warnings == []
    assert row["response_info_flags"] == rp.VERSION
    assert (row["http_status_code"], row["content_type"], row["content_length"], row["content_encoding"]) == (200, "text/html", "4", None)
    assert row["response_headers"] == "HTTP/1.1 200 OK\nContent-Type: text/html\nContent-Length: 4\n\n"
    assert (row["socket_address"], row["socket_port"]) == ("93.184.216.34", 443)
    assert row["details"] == {}


def test_the_request_and_response_times_are_children_and_the_original_response_time_follows_the_extra_flag(tmp_path: Path, chrome: Path) -> None:
    pickle = rp.Pickle().int(rp.VERSION | rp.HAS_EXTRA).int(rp.EXTRA_ORIGINAL).int64(rp.REQUESTED).int64(rp.RESPONDED).int64(rp.ORIGINAL)
    pickle.string(rp.headers())
    cache = bf.Cache()
    cache.link(0, cache.add_entry(KEY, {0: _tail(pickle)}))
    cache.write(chrome / CACHE)

    _, rows = _run(tmp_path, chrome)

    assert {(row["time_kind"], row["timestamp"]) for row in rows} >= {
        ("request_time", REQUEST_ISO),
        ("response_time", RESPONSE_ISO),
        ("original_response_time", ORIGINAL_ISO),
    }


def test_the_header_values_are_the_first_of_their_name_whatever_the_case_and_the_status_line_gives_the_code(tmp_path: Path, chrome: Path) -> None:
    lines = ("content-TYPE:  image/png ", "Content-Type: text/plain", "Content-Encoding: gzip", "X-Other: 1")
    _, row = _read(tmp_path, chrome, _tail(_basic(status="HTTP/1.0 404 Not Found", lines=lines)))

    assert (row["http_status_code"], row["content_type"], row["content_encoding"], row["content_length"]) == (404, "image/png", "gzip", None)


def test_the_certificate_chain_is_the_sha256_of_each_der_from_the_leaf_and_the_status_is_read(tmp_path: Path, chrome: Path) -> None:
    leaf, issuer = b"\x30\x82leaf-certificate", b"\x30\x82issuer"
    pickle = _basic(rp.VERSION | rp.HAS_CERT | rp.HAS_CERT_STATUS | rp.HAS_SECURITY_BITS | rp.HAS_SSL_STATUS)
    pickle.int(2).string(leaf).string(issuer).uint32(0x2000).int(256).int(0x303C00A8)
    context, row = _read(tmp_path, chrome, _tail(pickle))

    assert context.warnings == []
    assert row["certificate_sha256"] == [hashlib.sha256(leaf).hexdigest(), hashlib.sha256(issuer).hexdigest()]
    assert (row["cert_status"], row["ssl_connection_status"]) == (0x2000, 0x303C00A8)


def test_signed_certificate_timestamps_are_skipped_over(tmp_path: Path, chrome: Path) -> None:
    pickle = _basic(rp.VERSION | rp.HAS_SCTS)
    pickle.int(2)
    for _ in range(2):
        pickle.int(0).string(b"\x01" * 32).int64(13363303391354559).string(b"").int(4).int(3).string(b"signature!").int(1).string("log").uint16(1)
    context, row = _read(tmp_path, chrome, _tail(pickle))

    assert context.warnings == []
    assert row["socket_address"] == "93.184.216.34"


@pytest.mark.parametrize("old", [False, True])
def test_the_vary_data_is_a_typed_hash_or_the_bare_md5_of_2018(tmp_path: Path, chrome: Path, old: bool) -> None:
    pickle = _basic(rp.VERSION | rp.HAS_VARY)
    pickle.bytes(b"\xab" * 16) if old else pickle.int(1).bytes(b"\xcd" * 32)
    context, row = _read(tmp_path, chrome, _tail(pickle, "2001:db8::1", 80))

    assert context.warnings == []
    assert (row["socket_address"], row["socket_port"], row["details"]) == ("2001:db8::1", 80, {})


def test_alpn_the_connection_kind_the_dns_aliases_and_the_fields_that_are_only_skipped(tmp_path: Path, chrome: Path) -> None:
    flags = rp.VERSION | rp.WAS_SPDY | rp.WAS_ALPN | rp.HAS_ALPN | rp.HAS_CONNECTION_INFO | rp.HAS_KEY_EXCHANGE | rp.HAS_STALENESS
    flags |= rp.HAS_PEER_SIGNATURE | rp.HAS_DNS_ALIASES | rp.BROWSER_RUN_ID
    pickle = _basic(flags)
    pickle.string("cdn.example.net").uint16(8443)
    pickle.string("h2").int(7).int(29).int64(13363303391354559).int(2052).int(2).string("a.example.net").string("b.example.net").int64(5)
    context, row = _read(tmp_path, chrome, pickle.build())

    assert context.warnings == []
    assert (row["socket_address"], row["socket_port"], row["alpn_protocol"], row["connection_info"]) == ("cdn.example.net", 8443, "h2", 7)
    assert row["dns_aliases"] == ["a.example.net", "b.example.net"]
    assert row["response_info_flags"] == flags


def test_the_proxy_chain_and_the_body_sizes_are_read_over(tmp_path: Path, chrome: Path) -> None:
    pickle = rp.Pickle().int(rp.VERSION | rp.HAS_EXTRA).int(rp.EXTRA_PROXY | rp.EXTRA_ENCODED | rp.EXTRA_ZSTD)
    pickle.int64(rp.REQUESTED).int64(rp.RESPONDED).string(rp.headers())
    pickle.string("1.2.3.4").uint16(8080)
    pickle.int(0).int(2).int(2).string("proxy-one:3128").int(4).string("proxy-two:443").int64(1234).int64(5678)
    context, row = _read(tmp_path, chrome, pickle.build())

    assert context.warnings == []
    assert (row["socket_address"], row["socket_port"], row["details"]) == ("1.2.3.4", 8080, {})
    assert row["response_info_flags"] == (rp.VERSION | rp.HAS_EXTRA)


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: rp.Pickle().int(2).int64(1).int64(2).string(rp.headers()).string("h").uint16(1).build(), id="an unknown version"),
        pytest.param(lambda: rp.Pickle().int(rp.VERSION).int64(1).build()[:-3], id="a payload that ends in the middle of a time"),
        pytest.param(lambda: b"\xff\xff\x00\x00" + b"\0" * 8, id="a size larger than the stream"),
        pytest.param(lambda: _basic(status="not a status line").string("h").uint16(1).build(), id="no status code"),
        pytest.param(lambda: _basic(rp.VERSION | rp.HAS_CERT).int(3).string(b"only-one").build(), id="a certificate chain that is cut off"),
        pytest.param(lambda: _basic().build(), id="no server address"),
        pytest.param(lambda: b"\x01", id="a stream shorter than its size header"),
    ],
)
def test_a_response_info_that_stops_keeps_what_was_read_and_the_stream_in_details_without_a_warning(
    tmp_path: Path, chrome: Path, build: Callable[[], bytes]
) -> None:
    stream = build()

    context, row = _read(tmp_path, chrome, stream)

    assert context.warnings == []
    assert row["details"] == {"unparsed_response_info": stream.hex()}
    assert row["body_size"] == 4


def test_an_entry_without_a_stream_zero_has_no_response_info_and_nothing_in_details(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(KEY, {1: b"body"}))
    cache.write(chrome / CACHE)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert (rows[0]["http_status_code"], rows[0]["details"]) == (None, {})


def test_what_was_read_before_the_pickle_stopped_stays_in_its_columns(tmp_path: Path, chrome: Path) -> None:
    stream = _basic(rp.VERSION | rp.HAS_CERT).int(3).string(b"only-one").build()

    _, row = _read(tmp_path, chrome, stream)

    assert (row["http_status_code"], row["content_type"], row["certificate_sha256"], row["socket_address"]) == (200, "text/html", None, None)
    assert row["details"] == {"unparsed_response_info": stream.hex()}
    assert row["timestamp"] is not None


def test_only_an_http_entry_has_its_stream_zero_read(tmp_path: Path, chrome: Path) -> None:
    cache = bf.Cache()
    cache.link(0, cache.add_entry(b"quicserverinfo:https://a.test:443", {0: _tail(_basic())}))
    cache.link(1, cache.add_entry(b"Range_x\xff", {0: _tail(_basic())}))
    cache.write(chrome / CACHE)

    _, rows = _run(tmp_path, chrome)

    assert {row["http_status_code"] for row in rows} == {None}
    assert {row["details"].get("unparsed_response_info") for row in rows} == {None}


def test_a_modern_record_that_stops_is_not_taken_for_the_old_vary_form_when_the_retry_would_leave_bytes_over(tmp_path: Path, chrome: Path) -> None:
    pickle = _basic(rp.VERSION | rp.HAS_VARY).int(0).bytes(b"\x11" * 12 + b"\0" * 4).string("93.184.216.34")  # the port is missing
    stream = pickle.build()

    context, row = _read(tmp_path, chrome, stream)

    assert context.warnings == []
    assert (row["socket_address"], row["socket_port"]) == ("93.184.216.34", None)
    assert row["details"] == {"unparsed_response_info": stream.hex()}


def test_what_was_read_in_the_old_vary_layout_stays_when_a_later_field_is_cut_off(tmp_path: Path, chrome: Path) -> None:
    pickle = _basic(rp.VERSION | rp.HAS_VARY | rp.HAS_ALPN).bytes(b"\xab" * 16).string("93.184.216.34").uint16(443)  # the ALPN is missing
    stream = pickle.build()

    _, row = _read(tmp_path, chrome, stream)

    assert (row["socket_address"], row["socket_port"], row["alpn_protocol"]) == ("93.184.216.34", 443, None)
    assert row["details"] == {"unparsed_response_info": stream.hex()}


@pytest.mark.parametrize("code", ["9" * 30, "9" * 5000, "1" * 10])
def test_a_status_code_too_long_for_a_number_makes_the_response_info_unreadable_and_a_neighbour_stays(
    tmp_path: Path, chrome: Path, code: str
) -> None:
    bad = _tail(_basic(status=f"HTTP/1.1 {code} Oops"))
    cache = bf.Cache()
    cache.link(0, cache.add_entry(KEY, {0: bad, 1: b"body"}))
    cache.link(1, cache.add_entry(b"1/0/https://a.test/fine", {0: _tail(_basic()), 1: b"x"}))
    cache.write(chrome / CACHE)

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    first = next(row for row in rows if row["url"] == "https://a.test/index.html")
    assert (first["http_status_code"], first["details"], first["timestamp"] is not None) == (None, {"unparsed_response_info": bad.hex()}, True)
    assert next(row for row in rows if row["url"] == "https://a.test/fine")["http_status_code"] == 200


def test_a_typed_vary_hash_that_is_cut_off_is_not_taken_for_the_old_form(tmp_path: Path, chrome: Path) -> None:
    pickle = _basic(rp.VERSION | rp.HAS_VARY).int(1).bytes(b"\x11" * 12 + b"\0" * 4 + b"\x0d\x00\x00\x00" + b"TAIL")
    stream = pickle.build()

    context, row = _read(tmp_path, chrome, stream)

    assert context.warnings == []
    assert (row["socket_address"], row["socket_port"]) == (None, None)
    assert row["details"] == {"unparsed_response_info": stream.hex()}
