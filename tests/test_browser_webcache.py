# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Internet Explorer's WebCacheV01.dat through the browser runners (BRW-078; docs/design/14-quality-and-ops.md 14.27; ADR-0160).

The databases are the synthetic ones tests/fixtures/browser/webcache/generate.py wrote with the Windows ESE engine; the tests compare against
the script's module-level data.
"""

from __future__ import annotations

import io
import json
import lzma
from pathlib import Path
from typing import Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser import webcache
from atoami.runners.browser.browser import BrowserChildTableRunner
from atoami.runners.browser.rows import Fields
from atoami.runners.browser.webcache import _TableReader
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser.webcache import generate

FIXTURES = Path(__file__).parent / "fixtures" / "browser" / "webcache"
WEBCACHE = Path("alice/AppData/Local/Microsoft/Windows/WebCache")
ENTRIES, COOKIES, HSTS = "ie_webcache_entries", "ie_webcache_cookies", "ie_webcache_hsts"
DIRTY_URL = "Visited: alice@https://dirty.example.test/committed"


def _artifact(root: Path, *, dirty: bool = False, logs: bool = False) -> Path:
    """An artifact directory holding the clean database, or the dirty one with or without its transaction logs."""
    folder = root / "artifact" / WEBCACHE
    folder.mkdir(parents=True)
    name = "WebCacheV01.dirty.dat.xz" if dirty else "WebCacheV01.dat.xz"
    (folder / "WebCacheV01.dat").write_bytes(lzma.decompress((FIXTURES / name).read_bytes()))
    if logs:
        for log in (FIXTURES / "dirty_logs").glob("*.xz"):
            (folder / log.stem).write_bytes(lzma.decompress(log.read_bytes()))
    return root / "artifact"


def _run(root: Path, artifact: Path, capability: str) -> tuple[RunContext, list[dict[str, Any]]]:
    """Run ``capability``; every run of one test shares ``root / "out"``, as the capabilities of one artifact do."""
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=capability, output_dir=root / "out"
    )
    runner = BrowserChildTableRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = root / f"{capability}.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _codes(context: RunContext) -> list[str]:
    return [warning.split(":", 1)[0] for warning in context.warnings]


def _records(rows: list[dict[str, Any]], table: str) -> dict[int, list[dict[str, Any]]]:
    """The rows of one source table by ``row_id`` (a row has one output row per time)."""
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        if row["source_table"] == table:
            grouped.setdefault(row["row_id"], []).append(row)
    return grouped


def _times(rows: list[dict[str, Any]]) -> dict[str, str]:
    return {row["time_kind"]: row["timestamp"] for row in rows if row["timestamp"] is not None}


def _details(row: dict[str, Any]) -> dict[str, Any]:
    held = row["details"]
    return json.loads(held) if isinstance(held, str) else (held or {})


def test_a_clean_database_gives_the_rows_of_every_container_that_has_a_table(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _artifact(tmp_path), ENTRIES)
    tables = {row["source_table"] for row in rows}
    assert tables == {"Container_1", "Container_2", "Container_3", "Container_4", "Container_7", "Container_9"}  # containers 5 and 6 have no table
    assert {table: len(_records(rows, table)) for table in sorted(tables)} == {
        f"Container_{number}": len(entries) for number, entries in generate.ROWS.items()
    }
    # Row numbers are per table, from 0, in the order the table is read.
    assert all(sorted(_records(rows, table)) == list(range(len(_records(rows, table)))) for table in tables)
    assert {row["container_name"] for row in rows} == {name for number, name, *_ in generate.CONTAINERS if number in generate.ROWS}
    assert not [code for code in _codes(context) if code != "W_BROWSER_UNDECLARED_COLUMN"]


def test_the_columns_of_a_container_row_are_kept_as_the_table_holds_them(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _artifact(tmp_path), ENTRIES)
    content = _records(rows, "Container_3")[0][0]
    assert content["container_id"] == 3
    assert content["container_directory"] == generate.ROOT + "INetCache\\IE\\"
    assert content["partition_id"] is None
    assert (content["entry_id"], content["url"], content["filename"], content["file_extension"]) == (4, "https://example.test/c.js", "c[1].js", "js")
    assert content["redirect_url"] == "https://example.test/c2.js"
    assert (content["request_headers"], content["group"], content["extra_data"]) == (
        b"GET /c.js HTTP/1.1\r\n".hex(),
        "0102",
        "deadbeef",
    )
    app = _records(rows, "Container_7")[0][0]
    assert app["partition_id"] == generate.APP_PARTITION
    assert app["file_extension"] is None


def test_the_times_are_utc_and_a_zero_or_impossible_time_gives_none(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _artifact(tmp_path), ENTRIES)
    first, second = _records(rows, "Container_1")[0], _records(rows, "Container_1")[1]
    assert _times(first) == {
        "sync_time": "2026-10-01T12:00:00.123456Z",
        "creation_time": "2026-10-01T12:00:00.123456Z",
        "expiry_time": "2026-10-03T23:59:59.000000Z",
        "modified_time": "2026-10-02T08:30:15.000000Z",
        "accessed_time": "2026-10-02T08:30:15.000000Z",
        "post_check_time": "2026-10-03T23:59:59.000000Z",
    }
    # ExpiryTime 0 is no time; PostCheckTime of the largest int64 is not one either, and is kept.
    assert "expiry_time" not in _times(second)
    assert "post_check_time" not in _times(second)
    assert _details(second[0])["unconvertible_times"] == {"post_check_time": 0x7FFFFFFFFFFFFFFF}


def test_the_modified_time_of_a_daily_history_container_is_the_local_calendar_time(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _artifact(tmp_path), ENTRIES)
    history = _records(rows, "Container_2")[0]
    assert "modified_time" not in _times(history)
    assert {row["local_modified_time"] for row in history} == {"2026-10-01T07:00:00.123456"}  # five hours behind the UTC times
    assert "accessed_time" in _times(history)
    assert all(row["local_modified_time"] is None for row in _records(rows, "Container_1")[0])


def test_a_column_the_catalog_does_not_declare_is_kept_in_details_and_warned_once(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _artifact(tmp_path), ENTRIES)
    assert _details(_records(rows, "Container_3")[0][0])["undeclared_columns"] == {"UnknownColumn": 77}
    undeclared = [w for w in context.warnings if w.startswith("W_BROWSER_UNDECLARED_COLUMN")]
    assert len(undeclared) == 1
    assert "table=Container_3 column=UnknownColumn" in undeclared[0]


DOWNLOAD_COLUMNS = (
    "download_referrer",
    "download_mime_type",
    "download_publisher",
    "download_temp_path",
    "download_url",
    "download_target_path",
)


def _downloads(row: dict[str, Any]) -> dict[str, Any]:
    return {name: row[name] for name in DOWNLOAD_COLUMNS}


def test_an_ie_iedownload_row_has_the_mime_type_before_the_temporary_file_and_no_publisher(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _artifact(tmp_path), ENTRIES)
    downloads = _records(rows, "Container_4")
    expected = {
        "download_referrer": "https://example.test/ref",
        "download_mime_type": "application/zip",
        "download_publisher": None,
        "download_temp_path": generate.DOWNLOAD_PATH + "f.zip.partial",
        "download_url": "https://example.test/f.zip",
        "download_target_path": generate.DOWNLOAD_PATH + "f.zip",
    }
    assert _downloads(downloads[0][0]) == expected
    assert _downloads(downloads[2][0]) == expected  # a stray last byte is dropped
    assert downloads[0][0]["response_headers"] == generate.RESPONSE_IE.hex()


def test_a_legacy_edge_iedownload_row_has_the_publisher_before_the_referrer_and_no_mime_type(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _artifact(tmp_path), ENTRIES)
    downloads = _records(rows, "Container_9")
    assert downloads[0][0]["container_directory"] == generate.EDGE_DOWNLOADS
    assert downloads[0][0]["partition_id"] == generate.EDGE_PARTITION
    expected = {
        "download_referrer": "https://example.test/eref",
        "download_mime_type": None,
        "download_publisher": "Example Publisher",
        "download_temp_path": generate.DOWNLOAD_PATH + "e.zip.partial",
        "download_url": "https://example.test/e.zip",
        "download_target_path": generate.DOWNLOAD_PATH + "e.zip",
    }
    assert _downloads(downloads[0][0]) == expected
    assert _downloads(downloads[1][0]) == expected | {"download_publisher": ""}  # an empty publisher is kept as it is


def test_an_iedownload_row_with_fewer_than_five_strings_or_none_has_no_download_value(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _artifact(tmp_path), ENTRIES)
    downloads = _records(rows, "Container_4")
    for row_id in (1, 3):  # four elements, and no ResponseHeaders
        assert set(_downloads(downloads[row_id][0]).values()) == {None}
    assert downloads[1][0]["response_headers"] == generate.RESPONSE_FOUR.hex()
    assert set(_downloads(_records(rows, "Container_1")[0][0]).values()) == {None}  # another container


_TAIL = (generate.DOWNLOAD_PATH + "t.partial", "https://example.test/t.zip", generate.DOWNLOAD_PATH + "t.zip")


def _shaped(fourth: str, fifth: str) -> dict[str, Any]:
    """``download_columns`` of a ResponseHeaders whose fifth and fourth strings from the end are ``fifth`` and ``fourth``."""
    return webcache.download_columns(generate.head() + generate.strings(fifth, fourth, *_TAIL))


@pytest.mark.parametrize(
    ("fourth", "fifth", "referrer", "mime", "publisher"),
    [
        ("application/zip", "https://example.test/ref", "https://example.test/ref", "application/zip", None),  # IE's layout
        ("application/x-msdos-program", "http://194.61.24.102/", "http://194.61.24.102/", "application/x-msdos-program", None),  # legacy Edge, same
        ("text/html; charset=utf-8", "https://example.test/ref", "https://example.test/ref", "text/html; charset=utf-8", None),
        ("application/vnd.ms-excel+xml", "", "", "application/vnd.ms-excel+xml", None),  # an empty referrer stays empty
        ("https://example.test/eref", "Example Publisher", "https://example.test/eref", None, "Example Publisher"),
        ("https://example.test/eref", "", "https://example.test/eref", None, ""),  # an empty publisher stays empty
        ("", "https://example.test/ref", "https://example.test/ref", None, None),  # IE with no MIME type
        ("", "Example Publisher", None, None, None),  # the fifth is not a URL
        ("", "", None, None, None),
        ("Contoso Ltd", "https://example.test/ref", None, None, None),  # neither shape
        ("1abc", "https://example.test/ref", None, None, None),
        ("application/", "https://example.test/ref", None, None, None),
        ("text/html\nx", "https://example.test/ref", None, None, None),
        ("://example.test/", "https://example.test/ref", None, None, None),
    ],
)
def test_the_fourth_and_fifth_download_strings_are_named_by_the_shape_of_the_fourth(
    fourth: str, fifth: str, referrer: str | None, mime: str | None, publisher: str | None
) -> None:
    """BRW-078: no container takes part; the last three strings and the values are the same whatever the shape."""
    columns = _shaped(fourth, fifth)

    assert (columns["download_referrer"], columns["download_mime_type"], columns["download_publisher"]) == (referrer, mime, publisher)
    assert (columns["download_temp_path"], columns["download_url"], columns["download_target_path"]) == _TAIL


def test_cookies_are_read_from_every_cookie_table(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _artifact(tmp_path), COOKIES)
    assert not context.warnings
    assert {table: len(_records(rows, table)) for table in ("CookieEntryEx_1", "CookieEntryEx_2")} == {"CookieEntryEx_1": 2, "CookieEntryEx_2": 1}
    first = _records(rows, "CookieEntryEx_1")[0]
    assert (first[0]["rdomain"], first[0]["path"], first[0]["name"], first[0]["value"]) == ("com.example.www", "/", "NAME", "value")
    assert first[0]["cookie_hash"] == "0102030405060708"
    assert _times(first) == {"expires": "2026-10-03T23:59:59.000000Z", "last_modified": "2026-10-02T08:30:15.000000Z"}
    # A value that is not UTF-8 is kept as hex in details, and an Expires of 0 gives no time.
    odd = _records(rows, "CookieEntryEx_1")[1]
    assert odd[0]["name"] == "bin"
    assert odd[0]["value"] is None
    assert _details(odd[0])["undecodable_columns"] == {"value": "fffe00"}
    assert set(_times(odd)) == {"last_modified"}
    assert _records(rows, "CookieEntryEx_2")[0][0]["value"] == ""


def test_hsts_entries_are_read_and_the_version_row_has_no_time(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _artifact(tmp_path), HSTS)
    assert not context.warnings
    version, entry = _records(rows, "HstsEntryEx_1")[0], _records(rows, "HstsEntryEx_1")[1]
    assert version[0]["rdomain"] == ":version"
    assert _times(version) == {}
    assert _details(version[0])["unconvertible_times"] == {"expires": 0x7FFFFFFFFFFFFFFF, "last_time_used": 0x7FFFFFFFFFFFFFFF}
    assert (entry[0]["rdomain"], entry[0]["include_subdomains"]) == ("com.example", 1)
    assert _times(entry) == {"expires": "2026-10-03T23:59:59.000000Z", "last_time_used": "2026-10-02T08:30:15.000000Z"}


def test_a_dirty_database_without_its_logs_is_read_as_it_is_and_warned(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _artifact(tmp_path, dirty=True), ENTRIES)
    assert "W_ESE_DATABASE_DIRTY" in _codes(context)
    assert "Container_8" not in {row["source_table"] for row in rows}  # the container is only in the logs
    assert DIRTY_URL not in {row["url"] for row in rows}


def test_a_dirty_database_with_its_logs_has_them_applied_and_the_open_transaction_undone(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _artifact(tmp_path, dirty=True, logs=True), ENTRIES)
    assert "W_ESE_DATABASE_DIRTY" not in _codes(context)
    added = _records(rows, "Container_8")
    assert list(added) == [0]
    assert (added[0][0]["container_name"], added[0][0]["entry_id"], added[0][0]["url"]) == ("DirtyOnly", 10, DIRTY_URL)
    assert 11 not in {row["entry_id"] for row in rows}  # the row of the transaction that was open when the process exited


def test_the_capabilities_of_one_artifact_share_one_replay(tmp_path: Path) -> None:
    artifact = _artifact(tmp_path, dirty=True, logs=True)
    _run(tmp_path, artifact, ENTRIES)
    shared = tmp_path / "out" / "_ese"
    replays = sorted(path for path in shared.rglob("*") if path.is_file() and path.suffix == ".dat")
    assert len(replays) == 1
    stamp = replays[0].stat().st_mtime_ns
    for capability in (COOKIES, HSTS):
        context, _ = _run(tmp_path, artifact, capability)
        assert "W_ESE_DATABASE_DIRTY" not in _codes(context)
    assert sorted(path for path in shared.rglob("*") if path.is_file() and path.suffix == ".dat") == replays
    assert replays[0].stat().st_mtime_ns == stamp


@pytest.mark.parametrize("capability", [ENTRIES, COOKIES, HSTS])
def test_a_file_that_is_not_an_ese_database_gives_no_rows_and_a_warning(tmp_path: Path, capability: str) -> None:
    folder = tmp_path / "artifact" / WEBCACHE
    folder.mkdir(parents=True)
    (folder / "WebCacheV01.dat").write_bytes(b"not an ese database" * 100)
    context, rows = _run(tmp_path, tmp_path / "artifact", capability)
    assert rows == []
    assert "W_BROWSER_DATABASE_UNREADABLE" in _codes(context)


@pytest.mark.parametrize(
    ("value", "kept", "unconvertible"), [(0, None, None), (-1, None, -1), (1 << 62, None, 1 << 62), (3 * 10**17, "2551-08-31T05:20:00", None)]
)
def test_a_local_modified_time_of_zero_or_a_negative_or_impossible_value_is_no_time(value: int, kept: str | None, unconvertible: int | None) -> None:
    """The ``ModifiedTime`` of a daily history container follows the column rule: 0 is none; a negative or too large value is kept unconverted."""
    fields = Fields(source_table="Container_2")
    _TableReader._local_modified(fields, value)  # noqa: SLF001 -- the unit that applies the rule; the fixtures hold no such value
    held = fields.values.get("local_modified_time")
    assert (held is None) == (kept is None)
    if kept is not None:
        assert str(held).startswith(kept)
    assert fields.details.get("unconvertible_times", {}).get("local_modified_time") == unconvertible


def test_the_container_id_of_a_record_without_values_is_the_one_of_the_containers_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real table often starts with a record whose columns are all null, ``ContainerId`` too; the id comes from ``Containers`` (10.11)."""
    original = webcache.read_rows

    def emptied(table: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- wraps read_rows with its own signature
        for index, (values, raws) in enumerate(original(table, **kwargs)):
            if table.name == "Container_1" and index == 0:
                values = {name: value for name, value in values.items() if name == "EntryId"}  # noqa: PLW2901 -- the row as a null record has it
            yield values, raws

    monkeypatch.setattr(webcache, "read_rows", emptied)
    context, rows = _run(tmp_path, _artifact(tmp_path), ENTRIES)
    record = _records(rows, "Container_1")[0]
    assert {row["container_id"] for row in record} == {1}
    assert record[0]["container_name"] == "History"
    assert not [w for w in context.warnings if "ContainerId" in w]
    assert {row["container_id"] for row in _records(rows, "Container_3")[0]} == {3}


def _with_a_page_cycle(data: bytes, table: str) -> bytes:
    """The database with the root of ``table`` made a branch page whose children are the page itself (a loop in the page tree, F-0076)."""
    from dissect.database.ese import ESE  # noqa: PLC0415
    from dissect.database.ese.c_ese import PAGE_FLAG, c_ese  # noqa: PLC0415

    database = ESE(io.BytesIO(data))
    root = next(item for item in database.tables() if item.name == table).root
    out = bytearray(data)
    start = (root.num + 1) * database.page_size
    data_start = len(c_ese.PGHDR) + (0 if root.is_small_page else len(c_ese.PGHDR2))
    flags_at = start + c_ese.PGHDR.fields["fFlags"].offset
    out[flags_at : flags_at + 4] = (root.flags & ~PAGE_FLAG.Leaf).to_bytes(4, "little")
    for node in list(root.nodes()):
        # The leaf node's data now reads as a branch node's, whose first four bytes are the child page number.
        at = start + data_start + node.tag.offset + (len(node.tag.data) - len(node.data))
        out[at : at + 4] = root.num.to_bytes(4, "little")
    return bytes(out)


def _with_a_leaf_then_a_loop(data: bytes, table: str) -> bytes:
    """The database with the root of ``table`` made a branch page whose first child is the table's own leaf (a copy of the old root, appended
    to the file) and whose second child is the root itself: the leaf is read, then the walk comes back to an ancestor (F-0076)."""
    from dissect.database.ese import ESE  # noqa: PLC0415
    from dissect.database.ese.c_ese import PAGE_FLAG, c_ese  # noqa: PLC0415

    database = ESE(io.BytesIO(data))
    root = next(item for item in database.tables() if item.name == table).root
    size = database.page_size
    new_number = len(data) // size - 1  # the logical page just past the end of the file
    leaf = bytearray(data[(root.num + 1) * size : (root.num + 2) * size])
    flags_at = c_ese.PGHDR.fields["fFlags"].offset
    leaf[flags_at : flags_at + 4] = (root.flags & ~PAGE_FLAG.Root).to_bytes(4, "little")
    if not root.is_small_page:
        leaf[len(c_ese.PGHDR) + 24 : len(c_ese.PGHDR) + 28] = new_number.to_bytes(4, "little")  # the page number a large page also holds
    looped = bytearray(_with_a_page_cycle(data, table))
    start = (root.num + 1) * size
    data_start = len(c_ese.PGHDR) + (0 if root.is_small_page else len(c_ese.PGHDR2))
    first = next(iter(root.nodes()))
    at = start + data_start + first.tag.offset + (len(first.tag.data) - len(first.data))
    looped[at : at + 4] = new_number.to_bytes(4, "little")  # the first node now leads to the copy of the leaf; the others still to the root
    return bytes(looped) + bytes(leaf)


def test_a_loop_in_the_page_tree_of_one_table_keeps_the_other_tables_and_files(tmp_path: Path) -> None:
    """F-0076: the loop is a failed read of that table (its earlier rows kept, a warning), not the end of the task."""
    artifact = _artifact(tmp_path)
    clean = (artifact / WEBCACHE / "WebCacheV01.dat").read_bytes()
    _, clean_rows = _run(tmp_path / "clean", _artifact(tmp_path / "clean"), ENTRIES)
    (artifact / WEBCACHE / "WebCacheV01.dat").write_bytes(_with_a_page_cycle(clean, "Container_1"))
    other = tmp_path / "artifact" / "bob" / "AppData/Local/Microsoft/Windows/WebCache"
    other.mkdir(parents=True)
    (other / "WebCacheV01.dat").write_bytes(clean)

    context, rows = _run(tmp_path, artifact, ENTRIES)

    assert "W_BROWSER_DATABASE_UNREADABLE" in _codes(context)
    assert any("table=Container_1" in warning for warning in context.warnings)

    # The loop is in the root, so Container_1 gives nothing; every other table of that file and the whole second file are as in a clean run.
    def kept(source: list[dict[str, Any]], folder: str, *, without: str | None = None) -> list[tuple[str, int, object]]:
        return [(row["source_table"], row["row_id"], row["url"]) for row in source if folder in row["source_file"] and row["source_table"] != without]

    assert kept(rows, "alice/", without="Container_1") == kept(clean_rows, "alice/", without="Container_1") != []
    assert [row for row in rows if "alice/" in row["source_file"] and row["source_table"] == "Container_1"] == []
    assert kept(rows, "bob/") == kept(clean_rows, "alice/") != []


def test_a_loop_after_a_readable_leaf_keeps_each_row_of_the_leaf_once(tmp_path: Path) -> None:
    """F-0076: the walk used to yield the leaf again on every pass until the recursion limit; it stops at the page it has already been through."""
    artifact = _artifact(tmp_path)
    clean = (artifact / WEBCACHE / "WebCacheV01.dat").read_bytes()
    _, clean_rows = _run(tmp_path / "clean", _artifact(tmp_path / "clean"), ENTRIES)
    (artifact / WEBCACHE / "WebCacheV01.dat").write_bytes(_with_a_leaf_then_a_loop(clean, "Container_1"))

    context, rows = _run(tmp_path, artifact, ENTRIES)

    def of(source: list[dict[str, Any]], table: str) -> list[tuple[int, object]]:
        return [(row["row_id"], row["url"]) for row in source if row["source_table"] == table]

    assert of(rows, "Container_1") == of(clean_rows, "Container_1") != []
    assert [of(rows, name) for name in sorted({row["source_table"] for row in rows})] == [
        of(clean_rows, name) for name in sorted({row["source_table"] for row in clean_rows})
    ]
    assert _codes(context).count("W_BROWSER_DATABASE_UNREADABLE") == 1
    assert any("table=Container_1" in warning for warning in context.warnings)
