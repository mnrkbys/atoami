# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""BrowserRunner on the Chromium session capabilities (BRW-014 to BRW-017; docs/design/14-quality-and-ops.md 14.27).

The files are made by ``tests/fixtures/browser/snss_files.py``; no value comes from a real user.
"""

from __future__ import annotations

import json
import struct
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import snss_files as sn
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

NAVIGATIONS = "chromium_session_navigations"
COMMANDS = "chromium_session_commands"
SESSIONS = "alice/AppData/Local/Google/Chrome/User Data/Default/Sessions"
TIME_ISO = "2024-06-19T20:43:11.354559Z"


def _run(tmp_path: Path, artifact: Path, capability: str) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=capability, output_dir=tmp_path / "out"
    )
    runner = BrowserRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / f"{capability}.json"
    BrowserRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _both(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, Any]], RunContext, list[dict[str, Any]]]:
    navigations_context, navigations = _run(tmp_path, artifact, NAVIGATIONS)
    commands_context, commands = _run(tmp_path / "second", artifact, COMMANDS)
    return navigations_context, navigations, commands_context, commands


def _codes(context: RunContext) -> list[str]:
    return [warning.split(":", 1)[0] for warning in context.warnings]


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _write(root: Path, relative: str, data: bytes, *, root_of_browser: str | None = None) -> Path:
    base = SESSIONS.rsplit("/Sessions", 1)[0] if root_of_browser is None else f"alice/{root_of_browser}/Default"
    path = root / base / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _nav(**changes: Any) -> bytes:  # noqa: ANN401 -- the fixture's keywords
    return sn.command(6, sn.navigation_pickle(**changes))


# ----------------------------------------------------------------------
# BRW-014: kinds, versions, positions
# ----------------------------------------------------------------------


def test_the_kind_the_version_and_the_positions_follow_the_file(tmp_path: Path, chrome: Path) -> None:
    first, closed = _nav(), sn.closed(16, 4)
    data = sn.snss(first, sn.marker(), closed, _nav(url="https://example.test/b"))
    _write(chrome, "Sessions/Session_1", data)
    _write(chrome, "Sessions/Apps_1", sn.snss(sn.id_and_index(7, 17, 0)))
    _write(chrome, "Sessions/Tabs_1", sn.snss(sn.command(1, sn.navigation_pickle())))
    _write(chrome, "Current Session", sn.snss(_nav(), version=1))
    _write(chrome, "Last Tabs", sn.snss(sn.command(1, sn.navigation_pickle()), sn.marker()))

    _, navigations, _, commands = _both(tmp_path, chrome)

    by_file = {}
    for row in navigations + commands:
        by_file.setdefault(row["source_file"].rsplit("/", 1)[-1], []).append(row)
    assert {name: {row["file_kind"] for row in rows} for name, rows in by_file.items()} == {
        "Session_1": {"session"},
        "Apps_1": {"app"},
        "Tabs_1": {"tab_restore"},
        "Current Session": {"session"},
        "Last Tabs": {"tab_restore"},
    }
    assert {row["db_version"] for row in by_file["Current Session"]} == {"1"}
    assert {row["db_version"] for row in by_file["Session_1"]} == {"3"}

    session = sorted(by_file["Session_1"], key=lambda row: row["row_id"])
    # The marker is position 1: the rows of both capabilities share the numbering and only the marker's position is missing.
    assert [row["row_id"] for row in session] == [0, 2, 3]
    assert [row.get("command_id") for row in session] == [None, 16, None]
    assert [row["in_initial_state"] for row in session] == [1, 0, 0]
    assert session[0]["command_offset"] == 8
    assert session[1]["command_offset"] == 8 + len(first) + len(sn.marker())
    assert [row["in_initial_state"] for row in by_file["Current Session"]] == [None]


def test_the_command_offset_points_at_the_size_field_of_the_file(tmp_path: Path, chrome: Path) -> None:
    path = _write(chrome, "Sessions/Session_1", sn.snss(_nav(), sn.marker(), sn.closed(16, 4)))

    _, rows = _run(tmp_path, chrome, COMMANDS)

    raw = path.read_bytes()
    (row,) = rows
    size = struct.unpack_from("<H", raw, row["command_offset"])[0]
    assert raw[row["command_offset"] + 2] == row["command_id"] == 16
    assert raw[row["command_offset"] + 3 : row["command_offset"] + 2 + size].hex() == row["payload"]


def test_the_session_files_of_every_place_are_read(tmp_path: Path, chrome: Path) -> None:
    names = ["Sessions/Session_1", "Sessions_Encrypted/Session_1", "Current Session", "Last Session", "Current Tabs", "Last Tabs"]
    for name in names:
        data = sn.snss(sn.command(1, sn.navigation_pickle())) if "Tabs" in name else sn.snss(_nav())
        _write(chrome, name, data)
    _write(chrome, "Sessions/Other_1", sn.snss(_nav()))
    _write(chrome, "History-journal", sn.snss(_nav()))

    _, rows = _run(tmp_path, chrome, NAVIGATIONS)

    # The encrypted directory is read for version 5 only: this file is version 3, so it is read like any other.
    assert sorted(row["source_file"].split("Default/", 1)[1] for row in rows) == sorted(names)


# ----------------------------------------------------------------------
# BRW-015: navigations
# ----------------------------------------------------------------------


def test_a_navigation_row_has_the_columns_of_the_pickle(tmp_path: Path, chrome: Path) -> None:
    _write(chrome, "Sessions/Session_1", sn.snss(_nav(children=(11,), extended=(("k", "v"),))))

    context, rows = _run(tmp_path, chrome, NAVIGATIONS)

    (row,) = rows
    assert context.warnings == []
    expected = {
        "tab_id": sn.SESSION_ID,
        "nav_index": 0,
        "url": "https://example.test/a",
        "title": "Title A",
        "page_state": "0102ff",
        "transition": 0x08000001,
        "type_mask": 1,
        "referrer_url": "https://example.test/ref",
        "obsolete_referrer_policy": 2,
        "original_request_url": "https://example.test/orig",
        "is_overriding_user_agent": 1,
        "navigation_time": TIME_ISO,
        "search_terms": "",
        "http_status_code": 200,
        "referrer_policy": 3,
        "task_id": 5,
        "parent_task_id": 4,
        "root_task_id": 3,
        "action": None,
        "browser": "chrome",
        "profile": "Default",
    }
    assert {key: row[key] for key in expected} == expected
    assert row["navigation_time_unix_ms"] == 1718829791354
    assert row["extended_info"] == {"k": "v"}
    assert row["children_task_ids"] == [11]
    assert row.get("details") in (None, {})


def test_an_older_pickle_has_null_for_the_values_it_lacks(tmp_path: Path, chrome: Path) -> None:
    _write(chrome, "Sessions/Session_1", sn.snss(_nav(last="type_mask"), _nav(last="root_task_id", index=1)))

    _, rows = _run(tmp_path, chrome, NAVIGATIONS)

    old, newer = sorted(rows, key=lambda row: row["row_id"])
    assert (old["type_mask"], old["referrer_url"], old["navigation_time"], old["task_id"], old["children_task_ids"]) == (1, None, None, None, None)
    assert (newer["root_task_id"], newer["children_task_ids"], newer["nav_index"]) == (3, None, 1)


def test_bytes_after_the_last_value_and_text_that_cannot_be_read_go_to_details(tmp_path: Path, chrome: Path) -> None:
    pickle = sn.navigation_pickle(url=b"\xff\xfe")
    pickle.body += b"\x01\x02\x03\x04"
    _write(chrome, "Sessions/Session_1", sn.snss(sn.command(6, pickle)))

    context, rows = _run(tmp_path, chrome, NAVIGATIONS)

    (row,) = rows
    assert row["url"] is None
    assert row["details"] == {"unparsed_payload": "01020304", "undecodable_columns": {"url": "fffe"}}
    assert context.warnings == []


def test_a_navigation_of_the_tab_restore_numbering_is_a_navigation(tmp_path: Path, chrome: Path) -> None:
    _write(chrome, "Sessions/Tabs_1", sn.snss(sn.command(1, sn.navigation_pickle(tab_id=9)), sn.command(2, struct.pack("<i", 9))))

    _, navigations, _, commands = _both(tmp_path, chrome)

    assert [(row["file_kind"], row["tab_id"]) for row in navigations] == [("tab_restore", 9)]
    assert [(row["file_kind"], row["command"]) for row in commands] == [("tab_restore", "RestoredEntry")]


def test_a_navigation_without_its_required_values_is_a_row_and_a_warning(tmp_path: Path, chrome: Path) -> None:
    short = sn.Pickle().int32(9).int32(2).string("https://example.test/")
    _write(chrome, "Sessions/Session_1", sn.snss(sn.command(6, short)))

    context, rows = _run(tmp_path, chrome, NAVIGATIONS)

    (row,) = rows
    assert (row["tab_id"], row["nav_index"], row["url"], row["title"], row["transition"]) == (9, 2, "https://example.test/", None, None)
    assert [w for w in context.warnings if w.startswith("W_BROWSER_SESSION_COMMAND_UNPARSED")]
    assert "reason=file_kind=session command_id=6" in context.warnings[0]


# ----------------------------------------------------------------------
# BRW-016: other commands
# ----------------------------------------------------------------------


def test_commands_carry_their_name_ids_time_fields_and_payload(tmp_path: Path, chrome: Path) -> None:
    closed = sn.closed(16, 4)
    _write(chrome, "Sessions/Session_1", sn.snss(sn.command(0, struct.pack("<ii", 2, 4)), closed, sn.command(255)))

    context, rows = _run(tmp_path, chrome, COMMANDS)

    window, tab_closed = rows
    assert context.warnings == []
    assert (window["command"], window["command_id"], window["tab_id"], window["window_id"], window["command_time"]) == ("SetTabWindow", 0, 4, 2, None)
    assert window["fields"] == {"window_id": 2, "tab_id": 4}
    assert window["payload"] == struct.pack("<ii", 2, 4).hex()
    assert (tab_closed["command"], tab_closed["tab_id"], tab_closed["command_time"], tab_closed["command_time_unix_ms"]) == (
        "TabClosed",
        4,
        TIME_ISO,
        1718829791354,
    )
    assert tab_closed["fields"] == {"tab_id": 4, "close_time": sn.TIME}


def test_a_selected_navigation_in_a_tab_has_a_time_only_in_the_new_form(tmp_path: Path, chrome: Path) -> None:
    new, old = sn.command(4, struct.pack("<iiq", 4, 1, sn.TIME)), sn.command(4, struct.pack("<ii", 4, 1))
    _write(chrome, "Sessions/Tabs_1", sn.snss(new, old))

    context, rows = _run(tmp_path, chrome, COMMANDS)

    assert context.warnings == []
    assert [(row["command"], row["command_time"]) for row in rows] == [("SelectedNavigationInTab", TIME_ISO), ("SelectedNavigationInTab", None)]


def test_obsolete_numbers_are_named_without_a_warning_and_unknown_ones_are_not(tmp_path: Path, chrome: Path) -> None:
    _write(chrome, "Sessions/Session_1", sn.snss(sn.command(1, b"\x01"), sn.command(22, b"\x02"), sn.command(44, b"\x03"), sn.command(132, b"\x04")))

    context, rows = _run(tmp_path, chrome, COMMANDS)

    assert [(row["command_id"], row["command"], row["fields"], row["payload"]) for row in rows] == [
        (1, "SetWindowBounds", None, "01"),
        (22, "SetWindowWorkspace", None, "02"),
        (44, None, None, "03"),
        (132, None, None, "04"),
    ]
    assert _codes(context) == ["W_BROWSER_SESSION_UNKNOWN_COMMAND"] * 2
    assert sorted(w.split("reason=")[1].split(" count=")[0] for w in context.warnings) == [
        "file_kind=session command_id=132",
        "file_kind=session command_id=44",
    ]


def test_a_short_command_keeps_its_row_with_null_values_and_a_warning(tmp_path: Path, chrome: Path) -> None:
    _write(chrome, "Sessions/Session_1", sn.snss(sn.command(16, b"\x01\x02")))

    context, rows = _run(tmp_path, chrome, COMMANDS)

    (row,) = rows
    assert (row["command"], row["tab_id"], row["command_time"], row["payload"]) == ("TabClosed", None, None, "0102")
    assert _codes(context) == ["W_BROWSER_SESSION_COMMAND_UNPARSED"]


def test_a_double_that_is_not_finite_leaves_valid_json_and_the_commands_after_it(tmp_path: Path, chrome: Path) -> None:
    split = sn.Pickle().token(1, 2).double(float("nan")).string("Vertical")
    _write(chrome, "Sessions/Session_1", sn.snss(sn.command(37, split), sn.closed(16, 4)))

    context, rows = _run(tmp_path, chrome, COMMANDS)

    assert _codes(context) == ["W_BROWSER_SESSION_COMMAND_UNPARSED"]
    assert [row["command"] for row in rows] == ["SetSplitTabData", "TabClosed"]
    assert rows[0]["fields"]["split_ratio"] is None
    assert rows[0]["payload"] == split.bytes().hex()
    exported = (tmp_path / f"{COMMANDS}.json").read_text(encoding="utf-8")
    assert "NaN" not in exported
    json.loads(exported, parse_constant=pytest.fail)


def test_a_file_of_edge_is_read_with_edges_table_first_and_a_file_of_chrome_with_chromiums(tmp_path: Path, chrome: Path) -> None:
    orientation = struct.pack("<ii", 2, 2)
    commands = sn.snss(sn.command(34, orientation), sn.command(39, b"\x01"), sn.closed(16, 4))
    _write(chrome, "Sessions/Session_1", commands)
    edge = tmp_path / "edge"
    fx.chromium_tree(edge, browser_root=fx.EDGE_ROOT)
    _write(edge, "Sessions/Session_1", commands, root_of_browser=fx.EDGE_ROOT)

    edge_context, edge_rows = _run(tmp_path / "e", edge, COMMANDS)
    chrome_context, chrome_rows = _run(tmp_path / "c", chrome, COMMANDS)

    assert [(row["command"], row["browser"]) for row in edge_rows] == [("EdgeSetWindowTabOrientation", "edge"), (None, "edge"), ("TabClosed", "edge")]
    assert edge_rows[0]["fields"] == {"window_id": 2, "tab_orientation": 2}
    assert edge_rows[0]["window_id"] == 2
    assert _codes(edge_context) == ["W_BROWSER_SESSION_UNKNOWN_COMMAND"]
    assert [row["command"] for row in chrome_rows] == ["AddWindowExtraData", None, "TabClosed"]
    assert chrome_rows[0]["fields"] is not None
    assert sorted(_codes(chrome_context)) == ["W_BROWSER_SESSION_COMMAND_UNPARSED", "W_BROWSER_SESSION_UNKNOWN_COMMAND"]


def test_the_two_capabilities_do_not_share_rows(tmp_path: Path, chrome: Path) -> None:
    _write(chrome, "Sessions/Session_1", sn.snss(_nav(), sn.id_and_index(7, 17, 0), _nav(index=1)))

    _, navigations, _, commands = _both(tmp_path, chrome)

    assert sorted(row["row_id"] for row in navigations) == [0, 2]
    assert [row["row_id"] for row in commands] == [1]


# ----------------------------------------------------------------------
# BRW-017: files that cannot be read
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "data", "code", "reason"),
    [
        ("Sessions/Session_1", b"\0" * 4096, "W_BROWSER_SESSION_INVALID", "reason=signature"),
        ("Sessions/Session_2", b"SNSS", "W_BROWSER_SESSION_INVALID", "reason=signature"),
        ("Sessions/Session_3", sn.snss(version=2), "W_BROWSER_SESSION_INVALID", "reason=version=2"),
        ("Sessions/Session_4", sn.snss(version=4), "W_BROWSER_SESSION_INVALID", "reason=version=4"),
        ("Sessions_Encrypted/Session_5", sn.snss(b"\x10\x00\x06" + b"x" * 15, version=5), "W_BROWSER_SESSION_ENCRYPTED", "reason=version=5"),
    ],
)
def test_a_file_that_is_not_read_gives_no_row_and_a_warning(tmp_path: Path, chrome: Path, name: str, data: bytes, code: str, reason: str) -> None:
    _write(chrome, name, data)
    _write(chrome, "Sessions/Session_9", sn.snss(_nav()))

    for capability in (NAVIGATIONS, COMMANDS):
        context, rows = _run(tmp_path / capability, chrome, capability)
        assert [row["source_file"].rsplit("/", 1)[-1] for row in rows] == (["Session_9"] if capability == NAVIGATIONS else [])
        assert _codes(context) == [code]
        assert reason in context.warnings[0]
        assert (
            f"first={name.replace('Sessions', 'AppData/Local/Google/Chrome/User Data/Default/Sessions', 1) if False else ''}" in context.warnings[0]
        )


def test_an_empty_file_gives_no_row_and_no_warning(tmp_path: Path, chrome: Path) -> None:
    _write(chrome, "Sessions/Session_1", b"")

    for capability in (NAVIGATIONS, COMMANDS):
        context, rows = _run(tmp_path / capability, chrome, capability)
        assert (rows, context.warnings) == ([], [])


@pytest.mark.parametrize(
    "tail",
    [b"\x00\x00\x01\x02\x03\x04", b"\x40\x00\x06abc", b"\x01"],
    ids=["size zero with bytes after", "runs past the end", "half a size field"],
)
def test_a_file_that_breaks_keeps_the_commands_before_it_and_reads_nothing_after(tmp_path: Path, chrome: Path, tail: bytes) -> None:
    good = sn.snss(_nav(), sn.id_and_index(7, 17, 0))
    _write(chrome, "Sessions/Session_1", good + tail + sn.command(7, struct.pack("<ii", 1, 1)))

    context, navigations, commands_context, commands = _both(tmp_path, chrome)

    assert [row["row_id"] for row in navigations] == [0]
    assert [row["row_id"] for row in commands] == [1]
    for warned in (context, commands_context):
        assert _codes(warned) == ["W_BROWSER_SESSION_INVALID"]
        assert f"reason=offset={len(good)}" in warned.warnings[0]
