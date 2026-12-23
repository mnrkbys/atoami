# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The site characteristics capability through the browser runner (BRW-028; docs/design/14-quality-and-ops.md 14.27).

The LevelDB files are written by tests/fixtures/browser/leveldb_files.py and the protocol buffers by protobuf_messages.py; every key and
value is made up here.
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

CAPABILITY = "chromium_site_characteristics"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
HOST = "0123456789abcdef0123456789abcdef"
LOADED, USED = 1_718_829_791, 1_718_829_800
LOADED_ISO, USED_ISO = "2024-06-19T20:43:11.000000Z", "2024-06-19T20:43:20.000000Z"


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


def _log(root: Path, *operations: tuple[str, ...]) -> None:
    path = root / PROFILE / "Site Characteristics Database/000003.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ldb.log(ldb.batch(1, *operations)))


def _feature(duration: int | None = None, stamp: int | None = None) -> bytes:
    return (pm.varint_field(1, duration) if duration is not None else b"") + (pm.varint_field(2, stamp) if stamp is not None else b"")


def _float(number: float) -> bytes:
    return struct.pack("<f", number)


def test_a_site_record_has_its_times_as_child_rows_and_its_durations_and_estimates_as_columns(tmp_path: Path, chrome: Path) -> None:
    value = (
        pm.varint_field(1, LOADED)
        + pm.bytes_field(2, _feature(30, USED))
        + pm.bytes_field(3, _feature(0, USED + 1))
        + pm.bytes_field(4, _feature(7, 0))
        + pm.bytes_field(5, _feature(None, USED + 3))
        + pm.bytes_field(6, pm.fixed32_field(1, _float(1.5)) + pm.fixed32_field(2, _float(2048.0)) + pm.fixed32_field(3, _float(250000.5)))
    )
    _log(chrome, ("put", HOST.encode(), value))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert {(row["time_kind"], row["timestamp"]) for row in rows} == {
        ("last_loaded", LOADED_ISO),
        ("updates_favicon_in_background_time", USED_ISO),
        ("updates_title_in_background_time", "2024-06-19T20:43:21.000000Z"),
        ("uses_notifications_in_background_time", "2024-06-19T20:43:23.000000Z"),
    }
    row = rows[0]
    assert (row["record_kind"], row["host_md5"]) == ("site", HOST)
    assert [
        row[name]
        for name in ("updates_favicon_in_background_observed_s", "updates_title_in_background_observed_s", "uses_audio_in_background_observed_s")
    ] == [30, 0, 7]
    assert row["uses_notifications_in_background_observed_s"] is None
    assert row["load_time_estimates"] == {"avg_cpu_usage_us": 1.5, "avg_footprint_kb": 2048.0, "avg_load_duration_us": 250000.5}
    assert row["details"] == {}


def test_the_database_version_and_a_key_that_is_not_an_md5_are_their_own_kinds(tmp_path: Path, chrome: Path) -> None:
    _log(
        chrome,
        ("put", b"database_metadata", b"2"),
        ("put", HOST.upper().encode(), b""),
        ("put", b"0123", b""),
        ("put", (HOST + "0").encode(), b""),
    )

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    assert [(row["record_kind"], row["value"], row["host_md5"]) for row in rows] == [
        ("db_version", "2", None),
        ("other", None, None),
        ("other", None, None),
        ("other", None, None),
    ]
    assert [row["raw_key"] for row in rows[1:]] == [HOST.upper().encode().hex(), b"0123".hex(), (HOST + "0").encode().hex()]


def test_a_record_with_no_times_is_one_row_and_unknown_fields_are_kept_by_their_path(tmp_path: Path, chrome: Path) -> None:
    value = pm.bytes_field(2, _feature(5) + pm.varint_field(9, 1)) + pm.bytes_field(6, pm.varint_field(8, 3)) + pm.varint_field(50, 2)
    _log(chrome, ("put", HOST.encode(), value))

    _, rows = _run(tmp_path, chrome)

    (row,) = rows
    assert (row["timestamp"], row["updates_favicon_in_background_observed_s"]) == (None, 5)
    assert row["details"] == {"unknown_fields": {"2.9": [1], "6.8": [3], "50": [2]}}


@pytest.mark.parametrize(
    "value",
    [b"\x08", pm.bytes_field(1, b"x"), pm.bytes_field(2, b"\x08"), pm.bytes_field(6, pm.fixed32_field(1, b"ab"))[:-1], pm.varint_field(2, 1)],
)
def test_a_record_that_cannot_be_read_is_hexadecimal_and_the_value_columns_are_null_without_a_warning(
    tmp_path: Path, chrome: Path, value: bytes
) -> None:
    _log(chrome, ("put", HOST.encode(), value))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    (row,) = rows
    assert row["details"] == {"unparsed_value": value.hex()}
    assert (row["timestamp"], row["load_time_estimates"]) == (None, None)


def test_writes_and_deletes_are_rows_and_the_newest_of_a_key_is_latest(tmp_path: Path, chrome: Path) -> None:
    path = chrome / PROFILE / "Site Characteristics Database/000003.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ldb.log(ldb.batch(1, ("put", HOST.encode(), pm.varint_field(1, LOADED))), ldb.batch(2, ("delete", HOST.encode()))))

    _, rows = _run(tmp_path, chrome)

    assert sorted((row["operation"], row["is_latest"]) for row in rows) == [("delete", 1), ("put", 0)]


@pytest.mark.parametrize(("bad", "text"), [(float("nan"), "NaN"), (float("inf"), "Infinity"), (float("-inf"), "-Infinity")])
def test_an_estimate_that_is_not_a_finite_number_is_its_name_as_a_string_and_the_record_stays_readable(
    tmp_path: Path, chrome: Path, bad: float, text: str
) -> None:
    value = pm.varint_field(1, LOADED) + pm.bytes_field(6, pm.fixed32_field(1, _float(1.0)) + pm.fixed32_field(2, _float(bad)))
    _log(chrome, ("put", HOST.encode(), value))

    context, rows = _run(tmp_path, chrome)

    assert context.warnings == []
    (row,) = rows
    assert (row["timestamp"], row["time_kind"]) == (LOADED_ISO, "last_loaded")
    assert row["load_time_estimates"] == {"avg_cpu_usage_us": 1.0, "avg_footprint_kb": text}
    assert row["details"] == {}
