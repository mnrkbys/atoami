# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The SNSS reader of the browser runner (the part of BRW-014 to BRW-017 the module settles; docs/design/14-quality-and-ops.md 14.27).

The files are made by ``tests/fixtures/browser/snss_files.py``; no value comes from a real user.
"""

from __future__ import annotations

import struct

import pytest

from atoami.runners.browser import snss
from tests.fixtures.browser import snss_files as fx


def _nav(**changes: object) -> bytes:
    return fx.command(6, fx.navigation_pickle(**changes))  # type: ignore[arg-type]


# ----------------------------------------------------------------------
# Files (BRW-014, BRW-017)
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("relative", "kind"),
    [
        ("Default/Sessions/Session_13363303016250534", "session"),
        ("Default/Sessions_Encrypted/Apps_1", "app"),
        ("Default/Sessions/Tabs_13363329020189545", "tab_restore"),
        ("Default/Current Session", "session"),
        ("Default/Last Session", "session"),
        ("Default/Current Tabs", "tab_restore"),
        ("Default/Last Tabs", "tab_restore"),
        ("Default/History", None),
        ("Default/Sessions/TABS_1~1", None),
    ],
)
def test_the_file_kind_follows_the_name(relative: str, kind: str | None) -> None:
    assert snss.file_kind(relative) == kind


def test_positions_count_the_marker_and_offsets_point_at_the_size_field() -> None:
    first, second = _nav(), fx.id_and_index(7, 17, 0)
    data = fx.snss(first, fx.marker(), second)
    listing = snss.list_commands(data)

    assert listing.version == 3
    assert listing.invalid is None
    assert [(c.position, c.offset, c.command_id, c.in_initial_state) for c in listing.commands] == [
        (0, 8, 6, True),
        (2, 8 + len(first) + len(fx.marker()), 7, False),
    ]
    command = listing.commands[1]
    assert struct.unpack_from("<H", data, command.offset)[0] == len(command.payload) + 1


def test_version_one_has_no_marker_and_in_initial_state_is_unknown() -> None:
    listing = snss.list_commands(fx.snss(_nav(), fx.id_and_index(7, 17, 0), version=1))
    assert listing.version == 1
    assert [c.in_initial_state for c in listing.commands] == [None, None]


def test_a_version_three_file_cut_before_the_marker_has_no_initial_state() -> None:
    listing = snss.list_commands(fx.snss(_nav()))
    assert [c.in_initial_state for c in listing.commands] == [None]


def test_a_second_marker_is_not_listed() -> None:
    listing = snss.list_commands(fx.snss(fx.marker(), _nav(), fx.marker(), _nav()))
    assert [(c.position, c.in_initial_state) for c in listing.commands] == [(1, False), (3, False)]


@pytest.mark.parametrize(
    ("data", "version", "invalid"),
    [
        (b"", None, None),
        (b"\0" * 64, None, "signature"),
        (b"SNS", None, "signature"),
        (b"XXXX" + struct.pack("<i", 3), None, "signature"),
        (fx.snss(version=2), 2, "version=2"),
        (fx.snss(version=4), 4, "version=4"),
        (fx.snss(), 3, None),
    ],
)
def test_a_file_without_commands(data: bytes, version: int | None, invalid: str | None) -> None:
    listing = snss.list_commands(data)
    assert (listing.version, listing.invalid, listing.commands, listing.encrypted) == (version, invalid, [], False)


def test_version_five_is_reported_as_encrypted_and_not_read() -> None:
    listing = snss.list_commands(fx.snss(b"\x10\x00\x06" + b"x" * 15, version=5))
    assert (listing.version, listing.encrypted, listing.invalid, listing.commands) == (5, True, None, [])


@pytest.mark.parametrize(
    "tail",
    [
        pytest.param(b"\x00\x00" + b"\x01\x02\x03\x04", id="size zero with bytes after"),
        pytest.param(b"\x00\x00\x00\x00\x00\x00", id="zeros"),
        pytest.param(b"\x09\x00\x06abc", id="runs past the end"),
        pytest.param(b"\x01", id="half a size field"),
    ],
)
def test_reading_stops_where_chromium_stops_and_keeps_the_commands_before(tail: bytes) -> None:
    good = _nav()
    listing = snss.list_commands(fx.snss(good, fx.id_and_index(7, 17, 0), tail))
    assert listing.invalid == f"offset={8 + len(good) + len(fx.id_and_index(7, 17, 0))}"
    assert [c.command_id for c in listing.commands] == [6, 7]


# ----------------------------------------------------------------------
# Navigations (BRW-015)
# ----------------------------------------------------------------------


def test_a_navigation_with_every_value() -> None:
    nav = snss.decode_navigation(fx.navigation_pickle(children=(11, 12)).bytes())
    assert nav.ok
    assert (nav.tab_id, nav.nav_index, nav.url, nav.title) == (fx.SESSION_ID, 0, "https://example.test/a", "Title A")
    assert nav.page_state == "0102ff"
    assert (nav.transition, nav.type_mask, nav.obsolete_referrer_policy, nav.referrer_policy) == (0x08000001, 1, 2, 3)
    assert (nav.referrer_url, nav.original_request_url) == ("https://example.test/ref", "https://example.test/orig")
    assert (nav.is_overriding_user_agent, nav.navigation_time, nav.search_terms, nav.http_status_code) == (True, fx.TIME, "", 200)
    assert nav.extended_info == {"k": "v"}
    assert (nav.task_id, nav.parent_task_id, nav.root_task_id, nav.children_task_ids) == (5, 4, 3, [11, 12])
    assert (nav.unparsed_payload, nav.undecodable) == (None, {})


@pytest.mark.parametrize("last", fx.NAVIGATION_STAGES)
def test_a_pickle_of_an_older_chromium_leaves_the_later_values_null(last: str) -> None:
    nav = snss.decode_navigation(fx.navigation_pickle(last=last).bytes())
    assert nav.ok
    assert (nav.tab_id, nav.url, nav.transition) == (fx.SESSION_ID, "https://example.test/a", 0x08000001)
    cut = fx.NAVIGATION_STAGES.index(last)
    values = [
        nav.type_mask,
        nav.referrer_url,
        nav.obsolete_referrer_policy,
        nav.original_request_url,
        nav.is_overriding_user_agent,
        nav.navigation_time,
        nav.search_terms,
        nav.http_status_code,
        nav.referrer_policy,
        nav.extended_info,
        nav.task_id,
        nav.parent_task_id,
        nav.root_task_id,
        nav.children_task_ids,
    ]
    assert [value is None for value in values] == [index + 1 > cut for index in range(len(values))]


def test_bytes_left_after_the_last_value_are_kept() -> None:
    nav = snss.decode_navigation(_extend(fx.navigation_pickle(), b"\x01\x02\x03\x04\x05\x06\x07\x08"))
    assert nav.ok
    assert nav.unparsed_payload == "0102030405060708"


def _extend(pickle: fx.Pickle, extra: bytes) -> bytes:
    pickle.body += extra
    return pickle.bytes()


def test_text_that_is_not_utf8_or_utf16_is_null_with_its_bytes() -> None:
    nav = snss.decode_navigation(fx.navigation_pickle(url=b"\xff\xfe", title=b"\x00\xd8\x41\x00").bytes())
    assert nav.ok
    assert (nav.url, nav.title) == (None, None)
    assert nav.undecodable == {"url": "fffe", "title": "00d84100"}


def test_a_pickle_that_stops_before_the_transition_is_not_ok_and_keeps_what_was_read() -> None:
    nav = snss.decode_navigation(fx.Pickle().int32(9).int32(2).string("https://example.test/").bytes())
    assert not nav.ok
    assert (nav.tab_id, nav.nav_index, nav.url, nav.title, nav.transition) == (9, 2, "https://example.test/", None, None)


@pytest.mark.parametrize("payload", [b"", b"\x01\x02", struct.pack("<I", 100) + b"\0" * 8, struct.pack("<I", 5) + b"\0" * 5])
def test_a_payload_that_is_no_pickle_is_not_ok(payload: bytes) -> None:
    assert not snss.decode_navigation(payload).ok


def test_an_undecodable_extended_info_pair_does_not_shift_the_values_after_it() -> None:
    pickle = fx.navigation_pickle(extended=(("first", b"\xff"), ("second", "value")))
    nav = snss.decode_navigation(pickle.bytes())
    assert nav.ok
    assert nav.extended_info == {"first": None, "second": "value"}
    assert nav.undecodable == {"extended_info.value0": "ff"}
    assert (nav.task_id, nav.parent_task_id, nav.root_task_id, nav.children_task_ids) == (5, 4, 3, [])


@pytest.mark.parametrize("count", [10_000, 2**31 - 1])
def test_a_child_count_larger_than_the_pickle_stops_at_the_first_missing_id(count: int) -> None:
    pickle = fx.navigation_pickle(last="root_task_id").int32(count)
    nav = snss.decode_navigation(pickle.bytes())
    assert nav.ok
    assert (nav.root_task_id, nav.children_task_ids) == (3, None)


def test_a_tab_data_size_larger_than_the_pickle_stops_at_the_first_missing_pair() -> None:
    decoded = _decode("session", 30, fx.Pickle().int32(4).int32(2**31 - 1).string("a").string("1"))
    assert (decoded.status, decoded.tab_id) == ("unparsed", 4)
    assert (decoded.fields or {})["data"] is None


def test_the_tab_restore_navigation_is_the_same_pickle() -> None:
    assert snss.is_navigation("tab_restore", 1)
    assert not snss.is_navigation("tab_restore", 6)
    assert snss.is_navigation("session", 6)
    assert snss.is_navigation("app", 6)
    assert not snss.is_navigation("session", 1)


# ----------------------------------------------------------------------
# Other commands (BRW-016)
# ----------------------------------------------------------------------


def _decode(kind: str, command_id: int, payload: bytes | fx.Pickle) -> snss.Decoded:
    return snss.decode_command(kind, command_id, payload.bytes() if isinstance(payload, fx.Pickle) else payload)


def test_closing_commands_carry_the_close_time() -> None:
    tab = _decode("session", 16, struct.pack("<i4xq", 4, fx.TIME))
    window = _decode("app", 17, struct.pack("<i4xq", 2, fx.TIME))
    assert (tab.name, tab.status, tab.tab_id, tab.window_id, tab.command_time) == ("TabClosed", "ok", 4, None, fx.TIME)
    assert (window.name, window.tab_id, window.window_id, window.command_time) == ("WindowClosed", None, 2, fx.TIME)
    assert tab.fields == {"tab_id": 4, "close_time": fx.TIME}


def test_last_active_time_is_the_time_of_the_tab() -> None:
    decoded = _decode("session", 21, struct.pack("<i4xq", 4, fx.TIME))
    assert (decoded.name, decoded.tab_id, decoded.command_time) == ("LastActiveTime", 4, fx.TIME)


@pytest.mark.parametrize(
    ("command_id", "payload", "name", "tab_id", "window_id", "fields"),
    [
        (0, struct.pack("<ii", 2, 4), "SetTabWindow", 4, 2, {"window_id": 2, "tab_id": 4}),
        (2, struct.pack("<ii", 4, 1), "SetTabIndexInWindow", 4, None, {"tab_id": 4, "index": 1}),
        (8, struct.pack("<ii", 2, 1), "SetSelectedTabInIndex", None, 2, {"window_id": 2, "index": 1}),
        (9, struct.pack("<ii", 2, 1), "SetWindowType", None, 2, {"window_id": 2, "index": 1}),
        (12, struct.pack("<ib3x", 4, 1), "SetPinnedState", 4, None, {"tab_id": 4, "pinned_state": 1}),
        (14, struct.pack("<6i", 2, 1, 2, 3, 4, 3), "SetWindowBounds3", None, 2, {"window_id": 2, "x": 1, "y": 2, "w": 3, "h": 4, "show_state": 3}),
        (20, struct.pack("<i", 2), "SetActiveWindow", None, 2, {"window_id": 2}),
        (24, struct.pack("<3i", 4, 1, 2), "TabNavigationPathPruned", 4, None, {"tab_id": 4, "index": 1, "count": 2}),
        (32, struct.pack("<ib3x", 2, 1), "SetWindowVisibleOnAllWorkspaces", None, 2, {"window_id": 2, "visible_on_all_workspaces": 1}),
    ],
)
def test_commands_written_as_structs(
    command_id: int, payload: bytes, name: str, tab_id: int | None, window_id: int | None, fields: dict[str, object]
) -> None:  # noqa: PLR0913
    decoded = _decode("session", command_id, payload)
    assert (decoded.name, decoded.status, decoded.tab_id, decoded.window_id, decoded.command_time) == (name, "ok", tab_id, window_id, None)
    assert decoded.fields == fields


def test_a_group_and_a_split_are_tokens_of_32_hex_digits() -> None:
    group = _decode("session", 25, struct.pack("<i4xQQb7x", 4, 0x1122334455667788, 0x99, 1))
    assert group.fields == {"tab_id": 4, "group": "112233445566778800000000000000" + "99", "has_group": True}
    split = _decode("session", 36, struct.pack("<i4xQQb7x", 4, 1, 2, 0))
    assert split.fields == {"tab_id": 4, "split": "00000000000000010000000000000002", "has_split": False}


@pytest.mark.parametrize("size", [0, 7, 9, 12])
def test_a_struct_of_the_wrong_length_gives_no_values(size: int) -> None:
    decoded = _decode("session", 0, b"\0" * size)
    assert (decoded.name, decoded.status, decoded.tab_id, decoded.window_id) == ("SetTabWindow", "unparsed", None, None)
    assert decoded.fields == {"window_id": None, "tab_id": None}


def test_commands_written_as_pickles() -> None:
    title = fx.Pickle().int32(2).string("app-name")
    assert _decode("session", 15, title).fields == {"window_id": 2, "app_name": "app-name"}
    assert _decode("session", 15, title).window_id == 2
    assert _decode("session", 13, fx.Pickle().int32(4).string("ext")).tab_id == 4
    assert _decode("session", 35, fx.Pickle().string("platform")).fields == {"platform_session_id": "platform"}
    extra = _decode("session", 34, fx.Pickle().int32(2).string("k").string("v"))
    assert (extra.window_id, extra.fields) == (2, {"window_id": 2, "key": "k", "extra_data": "v"})
    data = _decode("session", 30, fx.Pickle().int32(4).int32(2).string("a").string("1").string("b").string("2"))
    assert (data.tab_id, data.fields) == (4, {"tab_id": 4, "size": 2, "data": {"a": "1", "b": "2"}})


def test_user_agent_override_2_reads_the_metadata_only_when_there_is_one() -> None:
    with_metadata = _decode("session", 29, fx.Pickle().int32(4).string("ua").boolean(value=True).string("meta"))
    without = _decode("session", 29, fx.Pickle().int32(4).string("ua").boolean(value=False))
    assert with_metadata.fields["opaque_ua_metadata_override"] == "meta"
    assert "opaque_ua_metadata_override" not in (without.fields or {})
    assert (with_metadata.status, without.status) == ("ok", "ok")


def test_tab_group_metadata_orders_collapsed_and_saved_as_the_session_writer_does() -> None:
    saved = fx.Pickle().token(1, 2).string16("Group").uint32(7).boolean(value=True).boolean(value=True).string("guid")
    decoded = _decode("session", 27, saved)
    assert decoded.fields == {
        "group": "00000000000000010000000000000002",
        "title": "Group",
        "color": 7,
        "is_collapsed": True,
        "is_saved": True,
        "saved_guid": "guid",
    }
    old = _decode("session", 27, fx.Pickle().token(1, 2).string16("Group").uint32(7))
    assert old.status == "ok"
    assert (old.fields or {})["is_collapsed"] is None


@pytest.mark.parametrize("ratio", [float("nan"), float("inf"), float("-inf")])
def test_a_double_that_is_not_finite_is_not_read(ratio: float) -> None:
    session = _decode("session", 37, fx.Pickle().token(1, 2).double(ratio).string("Vertical"))
    split_data = _decode("tab_restore", 16, fx.Pickle().token(1, 2).double(ratio).int32(0))
    # The ratio of CreateSplit is optional in the pickle, yet a value that is there and not finite is not read either.
    split = _decode("tab_restore", 15, fx.Pickle().token(1, 2).int32(5).int64(fx.TIME).double(ratio).int32(0))
    for decoded in (session, split_data, split):
        assert decoded.status == "unparsed"
        assert (decoded.fields or {})["split_ratio"] is None


def test_split_tab_data() -> None:
    decoded = _decode("session", 37, fx.Pickle().token(1, 2).double(0.25).string("Vertical"))
    assert decoded.fields == {"split": "00000000000000010000000000000002", "split_ratio": 0.25, "split_layout": "Vertical"}


@pytest.mark.parametrize(("command_id", "name"), [(1, "SetWindowBounds"), (22, "SetWindowWorkspace"), (26, "SetTabGroupMetadata")])
def test_obsolete_numbers_are_named_and_not_read(command_id: int, name: str) -> None:
    decoded = _decode("session", command_id, b"\x01\x02")
    assert (decoded.name, decoded.status, decoded.fields) == (name, "named", None)


@pytest.mark.parametrize("command_id", [44, 132, 38, 254])
def test_an_unknown_number_has_no_name(command_id: int) -> None:
    decoded = _decode("session", command_id, b"\x01")
    assert (decoded.name, decoded.status, decoded.fields, decoded.tab_id, decoded.command_time) == (None, "unknown", None, None, None)


def test_a_short_pickle_keeps_the_values_before_the_missing_one() -> None:
    decoded = _decode("session", 33, fx.Pickle().int32(4).string("key"))
    assert (decoded.status, decoded.tab_id) == ("unparsed", 4)
    assert decoded.fields == {"tab_id": 4, "key": "key", "extra_data": None}


def test_a_command_with_no_payload_is_unparsed() -> None:
    assert _decode("session", 16, b"").status == "unparsed"
    assert _decode("session", 15, b"").status == "unparsed"


def test_the_same_number_means_something_else_in_a_tab_restore_file() -> None:
    assert _decode("session", 1, b"").name == "SetWindowBounds"
    assert _decode("tab_restore", 1, b"").name is None  # the navigation is read by decode_navigation
    assert _decode("tab_restore", 2, struct.pack("<i", 9)).fields == {"entry_id": 9}
    assert _decode("session", 2, struct.pack("<ii", 4, 1)).name == "SetTabIndexInWindow"


def test_selected_navigation_in_tab_has_a_time_only_in_the_new_form() -> None:
    new = _decode("tab_restore", 4, struct.pack("<iiq", 4, 1, fx.TIME))
    old = _decode("tab_restore", 4, struct.pack("<ii", 4, 1))
    assert (new.tab_id, new.command_time, new.status) == (4, fx.TIME, "ok")
    assert (old.tab_id, old.command_time, old.status, old.fields) == (4, None, "ok", {"tab_id": 4, "index": 1})


def test_a_window_has_a_time_in_the_pickle_and_the_newer_struct_only() -> None:
    pickle = fx.Pickle().int32(2).int32(0).int32(3).int64(fx.TIME).int32(1).int32(2).int32(3).int32(4).int32(1).string("ws")
    window = _decode("tab_restore", 9, pickle)
    assert (window.window_id, window.command_time, window.status) == (2, fx.TIME, "ok")
    assert (window.fields or {})["type"] is None  # written by Chromium before M104 has no type
    assert _decode("tab_restore", 9, pickle.int32(1)).fields["type"] == 1  # type: ignore[index]

    newer = _decode("tab_restore", 3, struct.pack("<iiixxxxq", 2, 0, 3, fx.TIME))
    older = _decode("tab_restore", 3, struct.pack("<iii", 2, 0, 3))
    assert (newer.window_id, newer.command_time, newer.status) == (2, fx.TIME, "ok")
    assert (older.window_id, older.command_time, older.status) == (2, None, "ok")
    assert _decode("tab_restore", 3, b"\0" * 16).status == "unparsed"


def test_group_and_split_commands_carry_the_time_the_group_or_split_was_closed() -> None:
    group = fx.Pickle().token(1, 2).int32(5).int32(2).int32(3).string16("G").uint32(1).boolean(value=False).int64(fx.TIME)
    decoded = _decode("tab_restore", 13, group)
    assert (decoded.status, decoded.command_time, (decoded.fields or {})["session_id"]) == ("ok", fx.TIME, 5)
    saved = fx.Pickle().token(1, 2).int32(5).int32(2).int32(3).string16("G").uint32(1).boolean(value=True).string("id").int64(fx.TIME)
    assert _decode("tab_restore", 13, saved).command_time == fx.TIME
    split = _decode("tab_restore", 15, fx.Pickle().token(1, 2).int32(5).int64(fx.TIME).double(0.5).int32(0))
    assert (split.status, split.command_time) == ("ok", fx.TIME)
    assert _decode("tab_restore", 15, fx.Pickle().token(1, 2).int32(5).int64(fx.TIME)).status == "ok"
    assert _decode("tab_restore", 13, fx.Pickle().token(1, 2).int32(5)).status == "unparsed"


def test_tab_group_data_of_a_closed_tab_reads_saved_before_collapsed() -> None:
    decoded = _decode("tab_restore", 10, fx.Pickle().token(1, 2).string16("G").uint32(1).boolean(value=True).string("id").boolean(value=True))
    assert decoded.fields == {
        "group": "00000000000000010000000000000002",
        "title": "G",
        "color": 1,
        "is_saved": True,
        "saved_id": "id",
        "is_collapsed": True,
    }


def test_undecodable_text_in_a_command_is_null() -> None:
    decoded = _decode("session", 31, fx.Pickle().int32(2).string(b"\xff"))
    assert decoded.fields == {"window_id": 2, "user_title": None}
    assert decoded.undecodable == {"user_title": "ff"}


# ----------------------------------------------------------------------
# Edge's commands (BRW-016, ADR-0095)
# ----------------------------------------------------------------------

#: The payload of a tab_restore command 10 written by Edge 156 (a pickle: group token, title, color, three Edge values,
#: is_saved, saved_id, is_collapsed).
EDGE_GROUP_DATA = bytes.fromhex(
    "94000000 a31ea506 a716532f 94482d93 8fa94bb1 0e000000 42006f00 73007400 6f006e00 20005200 65006400 20005300 6f007800"
    " 01000000 24000000 30303030 30303031 2d303030 302d3030 30302d30 3030302d 30303030 30303030 30303030 00000000 00000000"
    " 01000000 24000000 34333864 39366363 2d336664 342d3438 39392d61 3338362d 35333665 65353463 39653334 00000000".replace(" ", "")
)


def _edge(kind: str, command_id: int, payload: bytes | fx.Pickle) -> snss.Decoded:
    return snss.decode_command(kind, command_id, payload.bytes() if isinstance(payload, fx.Pickle) else payload, "edge")


def test_edge_reads_command_34_as_the_tab_orientation_and_chrome_as_the_window_extra_data() -> None:
    payload = struct.pack("<ii", 2, 1)
    edge, chrome = _edge("session", 34, payload), snss.decode_command("session", 34, payload, "chrome")
    assert (edge.name, edge.status, edge.window_id, edge.tab_id) == ("EdgeSetWindowTabOrientation", "ok", 2, None)
    assert edge.fields == {"window_id": 2, "tab_orientation": 1}
    assert (chrome.name, chrome.status) == ("AddWindowExtraData", "unparsed")
    assert snss.decode_command("session", 34, payload).name == "AddWindowExtraData"


def test_edge_split_commands_read_like_chromiums_36_and_37() -> None:
    tab = struct.pack("<i4xQQb7x", 4, 1, 2, 1)
    split = fx.Pickle().token(1, 2).double(0.5).string("Vertical")
    edge_tab, edge_data = _edge("app", 136, tab), _edge("session", 137, split)
    assert (edge_tab.name, edge_tab.tab_id) == ("EdgeSetSplitTab", 4)
    assert edge_tab.fields == snss.decode_command("session", 36, tab).fields
    assert edge_data.name == "EdgeSetSplitTabData"
    assert edge_data.fields == snss.decode_command("session", 37, split.bytes()).fields
    assert edge_data.fields["split_layout"] == "Vertical"


def test_edge_numbers_are_unknown_in_a_file_of_chrome() -> None:
    assert snss.decode_command("session", 136, b"", "chrome").status == "unknown"
    assert snss.decode_command("tab_restore", 116, b"", "chrome").status == "unknown"
    assert _edge("session", 39, b"\x01").status == "unknown"


def test_edge_tab_restore_116_reads_like_chromiums_16() -> None:
    # tab_restore 16 (ReadSplitTabVisualData) holds the layout as an int32, unlike session 37.
    split = fx.Pickle().token(1, 2).double(0.5).int32(0)
    decoded = _edge("tab_restore", 116, split)
    assert (decoded.name, decoded.status) == ("EdgeSetTabSplitData", "ok")
    assert decoded.fields == {"split": "00000000000000010000000000000002", "split_ratio": 0.5, "split_layout": 0}
    assert decoded.fields == snss.decode_command("tab_restore", 16, split.bytes()).fields


def test_edge_tab_restore_10_holds_the_three_edge_values_after_the_color() -> None:
    decoded = _edge("tab_restore", 10, EDGE_GROUP_DATA)
    assert (decoded.name, decoded.status) == ("SetTabGroupData", "ok")
    assert decoded.fields == {
        "group": "2f5316a706a51ea3b14ba98f932d4894",
        "title": "Boston Red Sox",
        "color": 1,
        "edge_value1": "00000001-0000-0000-0000-000000000000",
        "edge_value2": 0,
        "edge_value3": 0,
        "is_saved": True,
        "saved_id": "438d96cc-3fd4-4899-a386-536ee54c9e34",
        "is_collapsed": False,
    }
    # Chromium's reader takes the string's length as is_saved and goes wrong, so the Chrome table must not be used for Edge.
    assert snss.decode_command("tab_restore", 10, EDGE_GROUP_DATA, "chrome").fields != decoded.fields
