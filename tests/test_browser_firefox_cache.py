# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Firefox cache capability through the browser runner (BRW-032; docs/design/14-quality-and-ops.md 14.27).

The cache files are written by tests/fixtures/browser/cache2_files.py; every key and body is made up here.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import cache2_files as c2
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CAPABILITY = "firefox_cache"
LOCAL = "alice/AppData/Local/Mozilla/Firefox/Profiles/abcd1234.default"
CACHE2 = f"{LOCAL}/cache2"
KEY = b"a,:https://a.test/index.html"
FETCHED, MODIFIED = 1_718_829_791, 1_718_829_000
FETCHED_ISO, MODIFIED_ISO, EXPIRES_ISO = "2024-06-19T20:43:11.000000Z", "2024-06-19T20:30:00.000000Z", "2024-06-20T16:13:20.000000Z"
HEAD = "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\ncontent-length: 5\r\nContent-Encoding: gzip\r\n\r\n"


def _run(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=CAPABILITY, output_dir=tmp_path / "out"
    )
    db_path = BrowserChildTableRunner().run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    BrowserChildTableRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=CAPABILITY)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


@pytest.fixture
def artifact(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    (root / LOCAL).mkdir(parents=True)
    return root


def _put(root: Path, location: str, name: str, content: bytes) -> Path:
    return c2.write(root / CACHE2 / location, name, content)


def _entry(root: Path, key: bytes = KEY, data: bytes = b"hello", **options: Any) -> Path:  # noqa: ANN401 -- the options of entry_file
    return _put(root, "entries", c2.hash_name(key), c2.entry_file(key, data, **options))


def test_an_entry_file_has_its_key_header_times_response_and_data_hash(tmp_path: Path, artifact: Path) -> None:
    body_elements = c2.elements(**{"request-method": "GET", "response-head": HEAD, "net-response-time-onstart": "12"})
    path = _entry(artifact, body_elements=body_elements)

    context, rows = _run(tmp_path, artifact)

    assert context.warnings == []
    assert {(row["time_kind"], row["timestamp"]) for row in rows} == {
        ("last_fetched", FETCHED_ISO),
        ("last_modified", MODIFIED_ISO),
        ("expiration_time", EXPIRES_ISO),
    }
    row = rows[0]
    assert row["source_file"] == f"{CACHE2}/entries/{path.name}"
    assert (row["record_kind"], row["location"], row["entry_hash"]) == ("entry", "entries", c2.hash_name(KEY))
    assert (row["cache_key"], row["raw_key"], row["url"], row["anonymous"], row["private_browsing"]) == (
        KEY.decode(),
        None,
        "https://a.test/index.html",
        1,
        0,
    )
    assert (row["origin_attributes"], row["id_enhance"]) == (None, None)
    assert [row[name] for name in ("cache_version", "fetch_count", "frecency", "entry_flags")] == [4, 3, 77, 0]
    assert (row["request_method"], row["http_status_code"], row["response_head"]) == ("GET", 200, HEAD)
    assert (row["content_type"], row["content_length"], row["content_encoding"]) == ("text/html; charset=utf-8", "5", "gzip")
    assert row["elements"] == {"request-method": "GET", "response-head": HEAD, "net-response-time-onstart": "12"}
    assert (row["data_size"], row["data_sha256"]) == (5, hashlib.sha256(b"hello").hexdigest())
    assert (row["index_fetch_count"], row["index_flags"]) == (None, None)


def test_the_profile_is_the_roaming_profiles_name_and_the_browser_is_firefox(tmp_path: Path, artifact: Path) -> None:
    _entry(artifact)
    fx.firefox_places(artifact / "alice/AppData/Roaming/Mozilla/Firefox/Profiles/abcd1234.default/places.sqlite")

    _, rows = _run(tmp_path, artifact)

    assert {(row["browser"], row["profile"]) for row in rows} == {("firefox", "Profiles/abcd1234.default")}


@pytest.mark.parametrize("version", [1, 2, 3, 4])
def test_the_entry_versions_one_to_four_are_read_with_their_trailers(tmp_path: Path, artifact: Path, version: int) -> None:
    _entry(artifact, version=version, body_elements=c2.elements(**{"response-head": HEAD}))

    context, rows = _run(tmp_path, artifact)

    assert context.warnings == []
    row = rows[0]
    assert (row["cache_version"], row["fetch_count"], row["url"], row["http_status_code"]) == (version, 3, "https://a.test/index.html", 200)
    assert (row["entry_flags"], row["data_size"]) == (0 if version > 1 else None, 5)


def test_a_zero_time_and_an_expiration_of_all_ones_are_no_time(tmp_path: Path, artifact: Path) -> None:
    _entry(artifact, last_fetched=0, last_modified=0, expiration=0xFFFFFFFF)

    _, rows = _run(tmp_path, artifact)

    (row,) = rows
    assert (row["timestamp"], row["time_kind"]) == (None, None)


@pytest.mark.parametrize(
    ("key", "url", "anonymous", "private", "attributes", "enhance"),
    [
        (b":https://a.test/", "https://a.test/", 0, 0, None, None),
        (b"a,:https://a.test/", "https://a.test/", 1, 0, None, None),
        (b"a,p,:https://a.test/", "https://a.test/", 1, 1, None, None),
        (b"O^partitionKey=%28https%2Cexample.com%29,:https://a.test/", "https://a.test/", 0, 0, "^partitionKey=%28https%2Cexample.com%29", None),
        (b"O^userContextId=2,,x,:https://a.test/", "https://a.test/", 0, 0, "^userContextId=2,x", None),
        (b"O^firstPartyDomain=a.test,a,~12345,:https://a.test/post", "https://a.test/post", 1, 0, "^firstPartyDomain=a.test", "12345"),
        (b"~FETCH,:https://a.test/f", "https://a.test/f", 0, 0, None, "FETCH"),
        (b"~predictor-origin,:https://a.test/", "https://a.test/", 0, 0, None, "predictor-origin"),
        (b"b,i1234,:https://a.test/", "https://a.test/", 0, 0, None, None),
        (b"a,:https://a.test/x:y,z", "https://a.test/x:y,z", 1, 0, None, None),
    ],
)
def test_the_key_tags_and_the_url(
    tmp_path: Path, artifact: Path, key: bytes, url: str, anonymous: int, private: int, attributes: str | None, enhance: str | None
) -> None:
    _entry(artifact, key)

    context, rows = _run(tmp_path, artifact)

    assert context.warnings == []
    row = rows[0]
    assert (row["url"], row["anonymous"], row["private_browsing"], row["origin_attributes"], row["id_enhance"]) == (
        url,
        anonymous,
        private,
        attributes,
        enhance,
    )


def test_a_key_that_is_not_utf8_keeps_its_bytes_and_a_key_that_does_not_read_is_other(tmp_path: Path, artifact: Path) -> None:
    _put(artifact, "entries", "A" * 40, c2.entry_file(b"a,:https://a.test/\xff\xfe", b"d"))
    _put(artifact, "entries", "B" * 40, c2.entry_file(b"no tags here", b"d"))
    _put(artifact, "entries", "C" * 40, c2.entry_file(b"p,a,:https://a.test/", b"d"))  # the tags are not in order

    context, rows = _run(tmp_path, artifact)

    by_name = {row["entry_hash"]: row for row in rows}
    assert (by_name["A" * 40]["record_kind"], by_name["A" * 40]["cache_key"], by_name["A" * 40]["raw_key"]) == (
        "entry",
        None,
        b"a,:https://a.test/\xff\xfe".hex(),
    )
    assert (by_name["B" * 40]["record_kind"], by_name["B" * 40]["url"], by_name["B" * 40]["data_size"]) == ("other", None, None)
    assert by_name["C" * 40]["record_kind"] == "other"
    assert len(context.warnings) == 2  # noqa: PLR2004


def test_the_data_may_be_larger_than_one_chunk(tmp_path: Path, artifact: Path) -> None:
    data = b"x" * (c2.CHUNK + 10)
    _entry(artifact, data=data)

    _, rows = _run(tmp_path, artifact)

    assert (rows[0]["data_size"], rows[0]["data_sha256"]) == (len(data), hashlib.sha256(data).hexdigest())


def test_an_entry_with_the_encryption_flag_is_a_row_with_its_data_size_only(tmp_path: Path, artifact: Path) -> None:
    _entry(artifact, data=b"secret!", encrypted=True)

    context, rows = _run(tmp_path, artifact)

    assert context.warnings == []
    (row,) = rows
    assert (row["record_kind"], row["data_size"], row["data_sha256"], row["url"], row["cache_version"], row["timestamp"]) == (
        "encrypted",
        7,
        None,
        None,
        None,
        None,
    )


def test_doomed_and_trash_files_are_rows_with_their_location_and_the_name_is_a_hash_only_when_it_is_one(tmp_path: Path, artifact: Path) -> None:
    key = b"a,:https://a.test/doomed"
    _put(artifact, "doomed", "1234567890", c2.entry_file(key, b"d"))
    _put(artifact, "trash7/entries", c2.hash_name(key), c2.entry_file(key, b"t"))
    _put(artifact, "trash7/other-dir/deep", "ABCDEF", c2.entry_file(b"a,:https://a.test/deep", b"x"))
    _entry(artifact)

    context, rows = _run(tmp_path, artifact)

    assert context.warnings == []
    by_location = {(row["location"], row["url"]): row["entry_hash"] for row in rows}
    assert by_location == {
        ("doomed", "https://a.test/doomed"): None,
        ("trash7", "https://a.test/doomed"): c2.hash_name(key),
        ("trash7", "https://a.test/deep"): None,
        ("entries", "https://a.test/index.html"): c2.hash_name(KEY),
    }


def test_the_files_of_other_directories_of_cache2_are_not_entries(tmp_path: Path, artifact: Path) -> None:
    _entry(artifact)
    c2.write(artifact / CACHE2, "index", b"\0" * 100)
    c2.write(artifact / CACHE2 / "other", "file", c2.entry_file(b"a,:https://a.test/no", b"d"))

    _, rows = _run(tmp_path, artifact)

    assert {row["url"] for row in rows} == {"https://a.test/index.html"}


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\0\0\0",  # shorter than the trailer
        b"x" * 10 + b"\xff\xff\xff\xff",  # an offset beyond the file
        b"x" * 40 + b"\0\0\0\x30" + b"\0\0\0\x04"[::-1],  # a trailer that points inside itself
        c2.entry_file(b"a,:https://a.test/", b"d")[:-9] + c2.entry_file(b"a,:https://a.test/", b"d")[-8:],  # a byte missing from the metadata
        c2.entry_file(b"a,:https://a.test/", b"d", c2.elements(x="y"))[:-9] + b"\x01" + c2.entry_file(b"a,:https://a.test/", b"d")[-8:],
    ],
)
def test_a_file_that_is_no_entry_is_an_other_row_with_a_warning_and_the_other_entries_stay(tmp_path: Path, artifact: Path, content: bytes) -> None:
    _put(artifact, "entries", "F" * 40, content)
    _entry(artifact)

    context, rows = _run(tmp_path, artifact)

    broken = next(row for row in rows if row["entry_hash"] == "F" * 40)
    assert (broken["record_kind"], broken["url"], broken["data_size"]) == ("other", None, None)
    assert next(row for row in rows if row["url"] == "https://a.test/index.html")["record_kind"] == "entry"
    assert len([warning for warning in context.warnings if warning.startswith("W_BROWSER_CACHE_INVALID")]) == 1


def test_a_metadata_that_runs_outside_the_file_or_has_an_unknown_version_is_other(tmp_path: Path, artifact: Path) -> None:
    good = c2.entry_file(KEY, b"hello", c2.elements(a="b"))
    wrong_version = bytearray(good)
    offset = 5 + 4  # the data, then the metadata's hash: the header's version word follows
    wrong_version[offset : offset + 4] = (9).to_bytes(4, "big")
    _put(artifact, "entries", "E" * 40, bytes(wrong_version))
    odd = c2.entry_file(KEY, b"hello", b"name\0value-without-name-terminator")
    _put(artifact, "entries", "D" * 40, odd)
    pairless = c2.entry_file(KEY, b"hello", b"onlyname\0")
    _put(artifact, "entries", "9" * 40, pairless)

    context, rows = _run(tmp_path, artifact)

    assert {row["entry_hash"]: row["record_kind"] for row in rows} == {"E" * 40: "other", "D" * 40: "other", "9" * 40: "other"}
    assert len(context.warnings) == 3  # noqa: PLR2004


def test_a_response_head_without_a_status_leaves_the_status_null_and_binary_element_values_are_hexadecimal(tmp_path: Path, artifact: Path) -> None:
    body_elements = c2.elements(**{"response-head": "garbage\r\nX-Header: 1\r\n", "security-info": b"\xff\xfe"})
    _entry(artifact, body_elements=body_elements)

    _, rows = _run(tmp_path, artifact)

    row = rows[0]
    assert (row["http_status_code"], row["content_type"]) == (None, None)
    assert row["elements"]["security-info"] == "fffe"


def test_a_file_that_is_a_link_out_of_the_artifact_is_not_read(tmp_path: Path, artifact: Path) -> None:
    outside = tmp_path / "outside"
    outside.write_bytes(c2.entry_file(b"a,:https://a.test/secret", b"d"))
    link = artifact / CACHE2 / "entries" / ("A" * 40)
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside)
    _entry(artifact)

    context, rows = _run(tmp_path, artifact)

    assert context.warnings == []
    assert {row["url"] for row in rows} == {"https://a.test/index.html"}


# ----------------------------------------------------------------------
# The local profile
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("place", "name"),
    [
        ("alice/AppData/Local/Mozilla/Firefox/Profiles/abcd1234.default", "Profiles/abcd1234.default"),
        ("alice/.cache/mozilla/firefox/abcd1234.default", "abcd1234.default"),
        ("alice/snap/firefox/common/.cache/mozilla/firefox/abcd1234.default", "abcd1234.default"),
        ("alice/.var/app/org.mozilla.firefox/cache/mozilla/firefox/abcd1234.default", "abcd1234.default"),
    ],
)
def test_a_directory_that_holds_cache2_is_a_firefox_profile_in_each_local_place(tmp_path: Path, place: str, name: str) -> None:
    from atoami.runners.browser.profiles import find_profiles  # noqa: PLC0415

    root = tmp_path / "artifact"
    (root / place / "cache2" / "entries").mkdir(parents=True)

    (profile,) = find_profiles(root)

    assert (profile.engine, profile.browser, profile.name, profile.directory) == ("firefox", "firefox", name, root / place)


def test_the_roaming_and_the_local_profile_are_two_profiles_of_the_same_name_under_two_roots(tmp_path: Path) -> None:
    from atoami.runners.browser.profiles import find_profiles  # noqa: PLC0415

    root = tmp_path / "artifact"
    fx.firefox_places(root / "alice/AppData/Roaming/Mozilla/Firefox/Profiles/abcd1234.default/places.sqlite")
    (root / LOCAL / "cache2").mkdir(parents=True)

    profiles = find_profiles(root)

    assert sorted((profile.name, profile.root.relative_to(root).as_posix()) for profile in profiles) == [
        ("Profiles/abcd1234.default", "alice/AppData/Local/Mozilla/Firefox"),
        ("Profiles/abcd1234.default", "alice/AppData/Roaming/Mozilla/Firefox"),
    ]


# ----------------------------------------------------------------------
# What the reader must not accept or lose
# ----------------------------------------------------------------------


def test_an_encrypted_entry_must_hold_its_data_and_metadata_in_the_file(tmp_path: Path, artifact: Path) -> None:
    import struct  # noqa: PLC0415

    _put(artifact, "entries", "A" * 40, struct.pack(">II", 4, 0x80000000 | 123456))  # the trailer alone
    _put(artifact, "entries", "B" * 40, b"x" * 50 + struct.pack(">II", 4, 0x80000000 | 40))  # the data is there, the encrypted overhead is not
    _put(artifact, "entries", "D" * 40, b"\0" * 68 + struct.pack(">II", 4, 0x80000000 | 40))  # the data and its overhead, no metadata block
    _put(artifact, "entries", "E" * 40, struct.pack(">II", 4, 0x80000000))  # no data and no metadata
    healthy = b"\0" * (40 + 28 + 40) + struct.pack(">II", 4, 0x80000000 | 40)  # one chunk: 40 bytes and 28 of overhead, then metadata
    _put(artifact, "entries", "C" * 40, healthy)
    _entry(artifact)

    context, rows = _run(tmp_path, artifact)

    kinds = {row["entry_hash"]: row["record_kind"] for row in rows}
    assert (kinds["A" * 40], kinds["B" * 40], kinds["C" * 40], kinds["D" * 40], kinds["E" * 40]) == ("other", "other", "encrypted", "other", "other")
    assert next(row for row in rows if row["entry_hash"] == c2.hash_name(KEY))["record_kind"] == "entry"
    assert sum(warning.startswith("W_BROWSER_CACHE_INVALID") for warning in context.warnings) == 4  # noqa: PLR2004


def test_a_user_directory_called_cache2_does_not_hide_the_profiles_below_it(tmp_path: Path) -> None:
    from atoami.runners.browser.profiles import find_profiles  # noqa: PLC0415

    root = tmp_path / "artifact"
    fx.chromium_tree(root, user="cache2")

    profiles = find_profiles(root)

    assert [(profile.engine, profile.browser) for profile in profiles] == [("chromium", "chrome")]


def test_a_cache2_directory_outside_the_places_of_firefox_is_not_a_profile(tmp_path: Path) -> None:
    from atoami.runners.browser.profiles import find_profiles  # noqa: PLC0415

    root = tmp_path / "artifact"
    (root / "alice/Documents/project/cache2/entries").mkdir(parents=True)

    assert find_profiles(root) == []


def test_a_cache_that_cannot_be_listed_is_a_warning_and_the_readable_directories_stay(
    tmp_path: Path, artifact: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os  # noqa: PLC0415

    _entry(artifact)
    c2.write(artifact / CACHE2 / "doomed", "123", c2.entry_file(b"a,:https://a.test/doomed", b"d"))
    original = os.walk

    def failing(top: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- the signature of os.walk
        if str(top).endswith("doomed"):
            kwargs["onerror"](PermissionError(13, "Permission denied"))
            return iter(())
        return original(top, *args, **kwargs)

    monkeypatch.setattr(os, "walk", failing)

    context, rows = _run(tmp_path, artifact)

    assert {row["url"] for row in rows} == {"https://a.test/index.html"}
    assert any("doomed cannot be listed" in warning for warning in context.warnings)


def test_a_cache2_directory_that_cannot_be_listed_is_a_warning(tmp_path: Path, artifact: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path as PathClass  # noqa: PLC0415

    _entry(artifact)
    original = PathClass.iterdir

    def failing(self: Path) -> Any:  # noqa: ANN401 -- the signature of Path.iterdir
        if self.name == "cache2":
            raise PermissionError(13, "Permission denied")
        return original(self)

    monkeypatch.setattr(PathClass, "iterdir", failing)

    context, rows = _run(tmp_path, artifact)

    assert rows == []
    assert any("cache2 cannot be listed" in warning for warning in context.warnings)


def test_a_file_that_cannot_be_checked_is_a_warning_and_the_neighbours_stay(tmp_path: Path, artifact: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path as PathClass  # noqa: PLC0415

    _entry(artifact)
    c2.write(artifact / CACHE2 / "doomed", "1234567", c2.entry_file(b"a,:https://a.test/doomed", b"d"))
    c2.write(artifact / CACHE2 / "doomed", "7654321", c2.entry_file(b"a,:https://a.test/other", b"d"))
    original_is_file, original_resolve = PathClass.is_file, PathClass.resolve

    def is_file(self: Path) -> bool:
        if self.name == "1234567":
            raise PermissionError(13, "Permission denied")
        return original_is_file(self)

    def resolve(self: Path, *args: Any, **kwargs: Any) -> Path:  # noqa: ANN401 -- the signature of Path.resolve
        if self.name == "7654321":
            raise PermissionError(13, "Permission denied")
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(PathClass, "is_file", is_file)
    monkeypatch.setattr(PathClass, "resolve", resolve)

    context, rows = _run(tmp_path, artifact)

    assert {row["url"] for row in rows} == {"https://a.test/index.html"}
    assert sum("cannot be checked" in warning for warning in context.warnings) == 2  # noqa: PLR2004


# ----------------------------------------------------------------------
# The index and its journal
# ----------------------------------------------------------------------

INDEX_FETCHED_ISO = "2024-06-20T16:13:20.000000Z"


def _cache_with_index(artifact: Path, *, index: bytes | None, journal: bytes | None = None, extra: tuple[bytes, ...] = ()) -> None:
    _entry(artifact)
    for key in extra:
        _entry(artifact, key)
    if index is not None:
        c2.write(artifact / CACHE2, "index", index)
    if journal is not None:
        c2.write(artifact / CACHE2, "index.log", journal)


def _stats(rows: list[dict[str, Any]], url: str = "https://a.test/index.html") -> dict[str, Any]:
    row = next(row for row in rows if row["url"] == url)
    stamp = next((r["timestamp"] for r in rows if r["url"] == url and r["time_kind"] == "index_last_fetched"), None)
    return {name: row[name] for name in ("index_fetch_count", "index_frecency", "index_content_type", "index_flags")} | {"index_last_fetched": stamp}


def test_the_index_gives_the_latest_statistics_to_the_files_of_entries(tmp_path: Path, artifact: Path) -> None:
    _cache_with_index(artifact, index=c2.index_file(c2.record(KEY, frecency=11, fetch_count=40, content_type=3, flags=0x80000123)))

    context, rows = _run(tmp_path, artifact)

    assert context.warnings == []
    assert _stats(rows) == {
        "index_fetch_count": 40,
        "index_frecency": 11,
        "index_content_type": 3,
        "index_flags": 0x80000123,
        "index_last_fetched": INDEX_FETCHED_ISO,
    }
    assert next(row for row in rows if row["time_kind"] == "last_fetched")["fetch_count"] == 3  # the file's own value stays


def test_the_journal_replaces_the_records_of_a_clean_index_and_a_removed_record_leaves_no_statistics(tmp_path: Path, artifact: Path) -> None:
    other = b"a,:https://a.test/other"
    gone = b"a,:https://a.test/gone"
    _cache_with_index(
        artifact,
        index=c2.index_file(c2.record(KEY, fetch_count=1), c2.record(other, fetch_count=2), c2.record(gone, fetch_count=3)),
        journal=c2.journal_file(c2.record(KEY, fetch_count=50), c2.record(gone, flags=0x80000000 | c2.REMOVED)),
        extra=(other, gone),
    )

    context, rows = _run(tmp_path, artifact)

    assert context.warnings == []
    assert _stats(rows)["index_fetch_count"] == 50
    assert _stats(rows, "https://a.test/other")["index_fetch_count"] == 2
    assert _stats(rows, "https://a.test/gone") == {
        "index_fetch_count": None,
        "index_frecency": None,
        "index_content_type": None,
        "index_flags": None,
        "index_last_fetched": None,
    }


def test_a_dirty_index_is_used_without_its_journal(tmp_path: Path, artifact: Path) -> None:
    _cache_with_index(artifact, index=c2.index_file(c2.record(KEY, fetch_count=1), dirty=1), journal=c2.journal_file(c2.record(KEY, fetch_count=50)))

    context, rows = _run(tmp_path, artifact)

    assert context.warnings == []
    assert _stats(rows)["index_fetch_count"] == 1


@pytest.mark.parametrize(
    "journal",
    [c2.journal_file(c2.record(KEY, flags=0x80000000 | c2.DIRTY)), c2.journal_file(c2.record(KEY, flags=0x80000000 | c2.FRESH)), b"x" * 50, b"x"],
)
def test_a_journal_that_cannot_be_used_leaves_the_index_values_and_is_a_warning(tmp_path: Path, artifact: Path, journal: bytes) -> None:
    _cache_with_index(artifact, index=c2.index_file(c2.record(KEY, fetch_count=1)), journal=journal)

    context, rows = _run(tmp_path, artifact)

    assert _stats(rows)["index_fetch_count"] == 1
    assert len([warning for warning in context.warnings if warning.startswith("W_BROWSER_CACHE_INVALID")]) == 1


@pytest.mark.parametrize(
    ("index", "warned"),
    [
        (None, False),
        (c2.index_file(c2.record(KEY), version=0x0C), False),
        (c2.index_file(c2.record(KEY), encrypted=1), False),
        (b"\0\0", True),
        (c2.index_file(c2.record(KEY))[:-3], True),
        (c2.index_file(c2.record(KEY))[:10], True),
    ],
)
def test_an_index_that_is_absent_of_another_version_or_encrypted_gives_no_statistics_and_one_that_does_not_fit_is_a_warning(
    tmp_path: Path, artifact: Path, index: bytes | None, warned: bool
) -> None:
    _cache_with_index(artifact, index=index, journal=c2.journal_file(c2.record(KEY, fetch_count=50)))

    context, rows = _run(tmp_path, artifact)

    assert _stats(rows) == {
        "index_fetch_count": None,
        "index_frecency": None,
        "index_content_type": None,
        "index_flags": None,
        "index_last_fetched": None,
    }
    assert next(row for row in rows if row["url"] == "https://a.test/index.html")["record_kind"] == "entry"
    assert bool(context.warnings) is warned


def test_the_statistics_belong_to_entries_files_only(tmp_path: Path, artifact: Path) -> None:
    _cache_with_index(artifact, index=c2.index_file(c2.record(KEY)))
    c2.write(artifact / CACHE2 / "doomed", "123", c2.entry_file(KEY, b"d"))
    c2.write(artifact / CACHE2 / "trash5", c2.hash_name(KEY), c2.entry_file(KEY, b"t"))

    _, rows = _run(tmp_path, artifact)

    counts = {row["location"]: row["index_fetch_count"] for row in rows}
    assert counts == {"entries": 9, "doomed": None, "trash5": None}


def test_an_index_that_cannot_be_read_is_a_warning_and_every_entry_stays(tmp_path: Path, artifact: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path as PathClass  # noqa: PLC0415

    _cache_with_index(artifact, index=c2.index_file(c2.record(KEY)))
    original = PathClass.read_bytes

    def refusing(self: Path) -> bytes:
        if self.name == "index":
            raise PermissionError(13, "Permission denied")
        return original(self)

    monkeypatch.setattr(PathClass, "read_bytes", refusing)

    context, rows = _run(tmp_path, artifact)

    assert _stats(rows)["index_fetch_count"] is None
    assert any("index cannot be read" in warning for warning in context.warnings)
    assert {row["record_kind"] for row in rows} == {"entry"}


@pytest.mark.parametrize("flag", [c2.DIRTY, c2.FRESH])
def test_a_journal_record_that_is_dirty_or_fresh_rejects_the_journal_also_when_a_later_record_replaces_it(
    tmp_path: Path, artifact: Path, flag: int
) -> None:
    journal = c2.journal_file(c2.record(KEY, fetch_count=7, flags=0x80000000 | flag), c2.record(KEY, fetch_count=50))
    _cache_with_index(artifact, index=c2.index_file(c2.record(KEY, fetch_count=1)), journal=journal)

    context, rows = _run(tmp_path, artifact)

    assert _stats(rows)["index_fetch_count"] == 1
    assert len([warning for warning in context.warnings if warning.startswith("W_BROWSER_CACHE_INVALID")]) == 1


def test_an_encrypted_entry_gets_no_statistics_from_the_index(tmp_path: Path, artifact: Path) -> None:
    _put(artifact, "entries", c2.hash_name(KEY), c2.entry_file(KEY, b"x" * 40, b"", encrypted=True) + b"\0" * 0)
    _cache_with_index_only(artifact, c2.index_file(c2.record(KEY, fetch_count=42)))

    _, rows = _run(tmp_path, artifact)

    (row,) = rows
    assert (row["record_kind"], row["index_fetch_count"], row["index_frecency"], row["time_kind"]) == ("encrypted", None, None, None)


def _cache_with_index_only(artifact: Path, index: bytes) -> None:
    c2.write(artifact / CACHE2, "index", index)
