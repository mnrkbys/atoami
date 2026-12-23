# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The frames and form controls of a session navigation's page state (BRW-059, ADR-0124; docs/design/10-normalized-schema.md 10.11).

The page states are made by tests/fixtures/browser/page_state_files.py, with the places of the mojo fields written out by hand.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import page_state_files as ps
from tests.fixtures.browser import snss_files as sn
from tests.fixtures.browser import synthetic as fx
from tests.fixtures.browser import v8_serialization as v8s

if TYPE_CHECKING:
    from pathlib import Path

FRAMES = "chromium_session_frames"
CONTROLS = "chromium_session_form_controls"
NAVIGATIONS = "chromium_session_navigations"
PROFILE = "alice/AppData/Local/Google/Chrome/User Data/Default"
TIME_ISO = "2024-06-19T20:43:11.354559Z"
UNPARSED = "W_BROWSER_PAGE_STATE_UNPARSED"


def _run(tmp_path: Path, artifact: Path, capability: str) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=capability, output_dir=tmp_path / capability
    )
    runner = BrowserRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / f"{capability}.json"
    BrowserRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _codes(context: RunContext) -> list[str]:
    return [warning.split(":", 1)[0] for warning in context.warnings]


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _session(root: Path, *page_states: bytes) -> None:
    """A ``Session_1`` file whose navigations (tab 17, indexes 0, 1, ...) carry ``page_states``."""
    commands = [sn.command(6, sn.navigation_pickle(index=index, page_state=state)) for index, state in enumerate(page_states)]
    path = root / PROFILE / "Sessions" / "Session_1"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(sn.snss(*commands))


def _frames(tmp_path: Path, root: Path) -> tuple[RunContext, list[dict[str, Any]]]:
    return _run(tmp_path, root, FRAMES)


def test_a_url_only_state_is_one_frame(tmp_path: Path, chrome: Path) -> None:
    _session(chrome, ps.url_only("https://old.test/"))

    context, rows = _frames(tmp_path, chrome)

    assert context.warnings == []
    assert len(rows) == 1
    row = rows[0]
    assert (row["page_state_version"], row["url"], row["depth"], row["parent_frame_index"], row["frame_index"]) == (
        -1,
        "https://old.test/",
        0,
        None,
        0,
    )
    assert (row["file_kind"], row["tab_id"], row["nav_index"], row["navigation_time"], row["nav_row_id"]) == ("session", 17, 0, TIME_ISO, 0)
    assert row["referenced_files"] == []


def test_the_frames_of_a_version_23_state_are_read_in_pre_order(tmp_path: Path, chrome: Path) -> None:
    grandchild = ps.FrameSpec(url="https://example.test/gc", target="gc")
    first = ps.FrameSpec(url="https://example.test/c1", target="c1", children=[grandchild])
    second = ps.FrameSpec(url="https://example.test/c2", target="c2")
    top = ps.FrameSpec(
        url="https://example.test/top",
        referrer="https://example.test/ref",
        scroll=(10, 20),
        viewport=(1.5, 2.5),
        scale=2.0,
        item_sequence=7,
        document_sequence=8,
        referrer_policy=3,
        restoration=1,
        content_type="text/plain",
        children=[first, second],
    )
    _session(chrome, ps.legacy(23, top, referenced=["C:\\a.txt", None, "C:\\a.txt"]))

    context, rows = _frames(tmp_path, chrome)

    assert context.warnings == []
    assert [(row["frame_index"], row["parent_frame_index"], row["depth"], row["target"]) for row in rows] == [
        (0, None, 0, None),
        (1, 0, 1, "c1"),
        (2, 1, 2, "gc"),
        (3, 0, 1, "c2"),
    ]
    assert [row["row_id"] for row in rows] == [0, 1, 2, 3]
    top_row = rows[0]
    assert (top_row["referrer"], top_row["scroll_x"], top_row["scroll_y"], top_row["page_scale_factor"]) == ("https://example.test/ref", 10, 20, 2.0)
    assert (top_row["visual_viewport_x"], top_row["visual_viewport_y"], top_row["item_sequence_number"], top_row["document_sequence_number"]) == (
        1.5,
        2.5,
        7,
        8,
    )
    assert (top_row["referrer_policy"], top_row["scroll_restoration_type"], top_row["http_content_type"], top_row["page_state_version"]) == (
        3,
        1,
        "text/plain",
        23,
    )
    # The list is read as written with a repeat of the one before dropped; only the top frame carries it.
    assert top_row["referenced_files"] == ["C:\\a.txt", None, "C:\\a.txt"]
    assert all(row["referenced_files"] is None for row in rows[1:])
    assert top_row["initiator_origin"] is None


def test_a_version_25_state_without_scroll_or_scale_has_no_such_values(tmp_path: Path, chrome: Path) -> None:
    _session(chrome, ps.legacy(25, ps.FrameSpec(), did_save=False), ps.legacy(25, ps.FrameSpec(scroll=(3, 4), viewport=(0.25, 0.5)), did_save=True))

    _, rows = _frames(tmp_path, chrome)

    plain, saved = rows
    assert (plain["scroll_x"], plain["scroll_y"], plain["page_scale_factor"], plain["visual_viewport_x"]) == (None, None, None, None)
    assert (saved["scroll_x"], saved["scroll_y"], saved["visual_viewport_x"], saved["visual_viewport_y"]) == (3, 4, 0.25, 0.5)
    assert (plain["nav_index"], saved["nav_index"], saved["nav_row_id"]) == (0, 1, 1)


def test_a_version_33_state_has_the_fields_of_every_mojo_version(tmp_path: Path, chrome: Path) -> None:
    child = ps.FrameSpec(url="https://example.test/child", target="kid")
    top = ps.FrameSpec(
        url="https://example.test/top",
        referrer="https://example.test/ref",
        state_object=None,
        scroll=(5, 6),
        viewport=(0.5, 1.5),
        scale=1.25,
        item_sequence=11,
        document_sequence=12,
        referrer_policy=2,
        restoration=1,
        content_type="application/x-www-form-urlencoded",
        initiator_origin="https://initiator.test",
        initiator_base_url="https://initiator.test/base",
        anchor=("#main", (3.0, 4.5), 2**63 + 5),
        navigation_api=("nav-key", "nav-id", "nav-state"),
        protect_url=True,
        children=[child],
    )
    _session(chrome, ps.modern(33, top, referenced=["C:\\f.txt"]))

    context, rows = _frames(tmp_path, chrome)

    assert context.warnings == []
    top_row, child_row = rows
    assert (top_row["page_state_version"], top_row["url"], top_row["referrer"], top_row["scroll_x"], top_row["scroll_y"]) == (
        33,
        "https://example.test/top",
        "https://example.test/ref",
        5,
        6,
    )
    assert (top_row["visual_viewport_x"], top_row["visual_viewport_y"], top_row["page_scale_factor"]) == (0.5, 1.5, 1.25)
    assert (top_row["item_sequence_number"], top_row["document_sequence_number"], top_row["referrer_policy"], top_row["scroll_restoration_type"]) == (
        11,
        12,
        2,
        1,
    )
    assert (top_row["initiator_origin"], top_row["initiator_base_url"], top_row["scroll_anchor_selector"]) == (
        "https://initiator.test",
        "https://initiator.test/base",
        "#main",
    )
    assert (top_row["navigation_api_key"], top_row["navigation_api_id"], top_row["navigation_api_state"]) == ("nav-key", "nav-id", "nav-state")
    assert top_row["fields"] == {"protect_url_in_navigation_api": 1, "scroll_anchor_offset": [3.0, 4.5], "scroll_anchor_simhash": 2**63 + 5}
    assert top_row["contains_passwords"] == 0
    assert top_row["referenced_files"] == ["C:\\f.txt"]
    assert (child_row["parent_frame_index"], child_row["depth"], child_row["target"], child_row["referenced_files"]) == (0, 1, "kid", None)


@pytest.mark.parametrize(("frame_version", "view_version"), [(1, 0), (2, 1), (3, 1), (4, 1), (5, 1)])
def test_a_field_newer_than_the_struct_header_is_absent(tmp_path: Path, chrome: Path, frame_version: int, view_version: int) -> None:
    top = ps.FrameSpec(
        initiator_origin="https://initiator.test",
        initiator_base_url="https://base.test",
        navigation_api=("k", "i", "s"),
        anchor=("#a", (1.0, 2.0), 9),
        protect_url=True,
        scroll=(1, 2),
    )
    _session(chrome, ps.modern(30, top, version=frame_version, view_version=view_version))

    context, rows = _frames(tmp_path, chrome)

    assert context.warnings == []
    row = rows[0]
    assert (row["url"], row["scroll_x"], row["scroll_y"]) == ("https://example.test/", 1, 2)
    assert row["initiator_origin"] == ("https://initiator.test" if frame_version >= 2 else None)
    assert row["navigation_api_key"] == ("k" if frame_version >= 3 else None)
    assert row["navigation_api_state"] == ("s" if frame_version >= 4 else None)
    assert row["initiator_base_url"] is None  # the version 6 field is never in these
    assert row["scroll_anchor_selector"] == ("#a" if view_version >= 1 else None)
    assert (row["fields"] or {}).get("protect_url_in_navigation_api") == (1 if frame_version >= 5 else None)


def test_a_state_without_view_state_has_no_scroll_or_scale(tmp_path: Path, chrome: Path) -> None:
    _session(chrome, ps.modern(26, ps.FrameSpec(), did_save=False))

    _, rows = _frames(tmp_path, chrome)

    assert (rows[0]["scroll_x"], rows[0]["page_scale_factor"], rows[0]["visual_viewport_x"]) == (None, None, None)


def test_a_post_body_keeps_its_data_files_and_blobs_and_the_password_mark(tmp_path: Path, chrome: Path) -> None:
    elements = [("data", b"user=alice&pw=secret"), ("data", b"\xff\xfe"), ("file", "C:\\up\\a.bin", 4, 100, 1_700_000_000), ("blob", "uuid-1")]
    body = ps.Body(elements=[*elements[:3]], identifier=42, contains_passwords=True, sensitive=True)
    legacy_body = ps.Body(elements=elements, identifier=42, contains_passwords=True)
    _session(chrome, ps.modern(33, ps.FrameSpec(body=body, content_type="multipart/form-data")), ps.legacy(25, ps.FrameSpec(body=legacy_body)))

    context, rows = _frames(tmp_path, chrome)

    assert context.warnings == []
    modern, old = rows
    assert modern["contains_passwords"] == 1
    assert modern["http_body"] == {
        "elements": [
            {"bytes": b"user=alice&pw=secret".hex(), "text": "user=alice&pw=secret"},
            {"bytes": "fffe", "text": None},
            {"file": {"path": "C:\\up\\a.bin", "offset": 4, "length": 100, "modification_time": 1_700_000_000}},
        ],
        "identifier": 42,
    }
    assert modern["fields"]["contains_sensitive_info"] == 1
    assert old["contains_passwords"] == 1
    assert old["http_body"]["elements"][3] == {"blob_uuid": "uuid-1"}
    assert old["http_body"]["elements"][2]["file"]["modification_time"] == 1_700_000_000.0


def test_a_frame_without_a_body_has_a_null_body_and_a_content_type_still(tmp_path: Path, chrome: Path) -> None:
    _session(chrome, ps.legacy(25, ps.FrameSpec(content_type="text/html")), ps.modern(33, ps.FrameSpec(content_type="text/html")))

    _, rows = _frames(tmp_path, chrome)

    assert [(row["http_body"], row["http_content_type"]) for row in rows] == [(None, "text/html"), (None, "text/html")]
    assert [row["contains_passwords"] for row in rows] == [None, 0]


def test_a_state_object_is_read_as_an_indexeddb_value(tmp_path: Path, chrome: Path) -> None:
    value = v8s.envelope(21, trailer=(0, 0)) + v8s.v8(v8s.obj(v8s.utf8("page"), v8s.utf8("two"), v8s.utf8("n"), b"I" + v8s.zigzag(3)), version=16)
    wire = value + (b"\0" if len(value) % 2 else b"")
    _session(chrome, ps.legacy(25, ps.FrameSpec(state_object=wire)), ps.modern(33, ps.FrameSpec(state_object=wire)))

    context, rows = _frames(tmp_path, chrome)

    assert context.warnings == []
    assert [row["state_object"] for row in rows] == [{"page": "two", "n": 3}] * 2


def test_a_state_object_that_cannot_be_read_is_null_and_kept_as_bytes(tmp_path: Path, chrome: Path) -> None:
    _session(chrome, ps.modern(33, ps.FrameSpec(state_object=b"\x01\x02\x03\x04")))

    context, rows = _frames(tmp_path, chrome)

    assert _codes(context) == [UNPARSED]
    assert rows[0]["state_object"] is None
    assert rows[0]["details"] == {"unparsed_state_object": "01020304"}


@pytest.mark.parametrize(
    "state",
    [
        b"",
        ps.PickleWriter().int32(34).bytes(),
        ps.PickleWriter().int32(10).bytes(),
        ps.PickleWriter().int32(0).bytes(),
        ps.legacy(25, ps.FrameSpec())[:-8],
        ps.modern(33, ps.FrameSpec())[:-20],
        ps.PickleWriter().int32(33).data(b"\x00\x01\x02").bytes(),
        ps.PickleWriter().int32(-1).bytes(),
    ],
    ids=["empty", "newer", "older", "zero", "truncated pickle", "truncated mojo", "garbage mojo", "no url"],
)
def test_a_page_state_that_cannot_be_read_makes_no_row(tmp_path: Path, chrome: Path, state: bytes) -> None:
    _session(chrome, state, ps.legacy(25, ps.FrameSpec(url="https://example.test/ok")))

    for capability in (FRAMES, CONTROLS):
        context, rows = _run(tmp_path, chrome, capability)

        assert _codes(context) == ([UNPARSED] if state else [])
        assert [row["nav_index"] for row in rows] == ([1] if capability == FRAMES else [])
    # The navigation row keeps the bytes whatever they are.
    _, navigations = _run(tmp_path, chrome, NAVIGATIONS)
    assert navigations[0]["page_state"] == state.hex()


FORM = [
    (
        "https://example.test/login #0",
        [
            ("user", "text", ["alice"]),
            ("pass", "password", ["hunter2"]),
            ("remember", "checkbox", ["on"]),
            ("choice", "select-one", ["b", "a"]),
            ("upload", "file", ["C:\\docs\\a.txt", "a.txt", "", "C:\\docs\\b.txt", "b.txt", ""]),
            ("empty", "text", []),
        ],
    ),
    ("No owner", [("q", "search", ["term"])]),
]


@pytest.mark.parametrize("signature", [9, 10])
def test_the_controls_of_a_form_state_are_rows(tmp_path: Path, chrome: Path, signature: int) -> None:
    frame = ps.FrameSpec(
        url="https://example.test/login",
        document_state=ps.form_state(FORM, signature=signature),
        children=[ps.FrameSpec(url="https://example.test/inner")],
    )
    _session(chrome, ps.modern(33, frame))

    context, controls = _run(tmp_path, chrome, CONTROLS)
    _, frames = _run(tmp_path, chrome, FRAMES)

    assert context.warnings == []
    assert [(row["control_index"], row["form_key"], row["name"], row["type"], row["value"]) for row in controls] == [
        (0, "https://example.test/login #0", "user", "text", "alice"),
        (1, "https://example.test/login #0", "pass", "password", "hunter2"),
        (2, "https://example.test/login #0", "remember", "checkbox", "on"),
        (3, "https://example.test/login #0", "choice", "select-one", "b"),
        (4, "https://example.test/login #0", "upload", "file", "C:\\docs\\a.txt"),
        (5, "https://example.test/login #0", "empty", "text", None),
        (6, "No owner", "q", "search", "term"),
    ]
    assert controls[3]["values"] == ["b", "a"]
    assert controls[4]["values"] == ["C:\\docs\\a.txt", "a.txt", "", "C:\\docs\\b.txt", "b.txt", ""]
    assert controls[5]["values"] == []
    assert {(row["frame_index"], row["frame_url"], row["navigation_time"], row["nav_row_id"], row["row_id"] >= 0) for row in controls} == {
        (0, "https://example.test/login", TIME_ISO, 0, True)
    }
    assert [row["row_id"] for row in controls] == list(range(7))
    assert [(row["form_control_count"], row["details"] or None) for row in frames] == [(7, None), (0, None)]


def test_the_files_of_a_file_control_are_the_referenced_files_of_a_state_before_version_14(tmp_path: Path, chrome: Path) -> None:
    body = ps.Body(elements=[("file", "C:\\up.bin", 0, 1, 0.0)])
    frame = ps.FrameSpec(document_state=ps.form_state(FORM), body=body)
    _session(chrome, ps.legacy(13, frame))

    _, rows = _frames(tmp_path, chrome)

    assert rows[0]["referenced_files"] == ["C:\\up.bin", "C:\\docs\\a.txt", "C:\\docs\\b.txt"]
    assert rows[0]["form_control_count"] == 7


@pytest.mark.parametrize(
    "vector",
    [
        ["\n\r?% Blink serialized form state version 8 \n\r=&", "key", "1", "name", "text", "1", "v"],
        [*ps.form_state(FORM)[:-1]],
        [*ps.form_state(FORM), "extra"],
        [ps.FORM_SIGNATURE.format(10), "key", "0"],
        [ps.FORM_SIGNATURE.format(10), "key", "1", "name", "", "0"],
        [None, "key"],
    ],
    ids=["version 8", "cut short", "extra string", "no controls", "empty type", "null signature"],
)
def test_a_form_state_that_is_not_read_is_kept_as_its_strings_on_the_frame(tmp_path: Path, chrome: Path, vector: list[str | None]) -> None:
    _session(chrome, ps.modern(33, ps.FrameSpec(document_state=vector)))

    frames_context, frames = _frames(tmp_path, chrome)
    controls_context, controls = _run(tmp_path, chrome, CONTROLS)

    assert frames_context.warnings == controls_context.warnings == []
    assert controls == []
    assert frames[0]["form_control_count"] == 0
    assert frames[0]["details"] == {"unparsed_document_state": vector}


def test_a_frame_in_a_second_session_file_and_the_other_file_kinds(tmp_path: Path, chrome: Path) -> None:
    state = ps.legacy(25, ps.FrameSpec(url="https://example.test/tab"))
    path = chrome / PROFILE / "Sessions" / "Tabs_1"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(sn.snss(sn.command(1, sn.navigation_pickle(page_state=state))))
    _session(chrome, ps.legacy(25, ps.FrameSpec(url="https://example.test/session")))

    _, rows = _frames(tmp_path, chrome)

    assert sorted((row["file_kind"], row["url"]) for row in rows) == [
        ("session", "https://example.test/session"),
        ("tab_restore", "https://example.test/tab"),
    ]
    assert {row["source_file"].rsplit("/", 1)[-1] for row in rows} == {"Session_1", "Tabs_1"}


def test_a_custom_element_type_with_unicode_is_a_valid_type(tmp_path: Path, chrome: Path) -> None:
    forms = [("key", [("a", "text", ["one"]), ("b", "x-ü", ["two"]), ("c", "Bad1", ["bad"])])]
    valid = [("key", [("a", "text", ["one"]), ("b", "x-ü", ["two"]), ("c", "my.el_1-β", []), ("d", "x-@", ["at"]), ("e", "x-:y", [])])]
    _session(
        chrome, ps.modern(33, ps.FrameSpec(document_state=ps.form_state(valid))), ps.modern(33, ps.FrameSpec(document_state=ps.form_state(forms)))
    )

    _, controls = _run(tmp_path, chrome, CONTROLS)
    _, frames = _frames(tmp_path, chrome)

    assert [(row["nav_index"], row["name"], row["type"]) for row in controls] == [
        (0, "a", "text"),
        (0, "b", "x-ü"),
        (0, "c", "my.el_1-β"),
        (0, "d", "x-@"),
        (0, "e", "x-:y"),
    ]
    # A type with a capital letter is neither a lower-case word nor a custom element name, so Blink does not read the second form state.
    assert [row["form_control_count"] for row in frames] == [5, 0]
    assert "unparsed_document_state" in frames[1]["details"]


@pytest.mark.parametrize("num_bytes", [8, 96, 120, 136], ids=["header only", "version 0 size", "short", "version 5 size"])
def test_a_struct_whose_size_does_not_match_its_version_is_not_read(tmp_path: Path, chrome: Path, num_bytes: int) -> None:
    mojo = bytearray(ps.mojo(ps.FrameSpec(url="https://example.test/kept")))
    mojo[24:28] = num_bytes.to_bytes(4, "little")  # the top FrameState follows the 24-byte PageState
    broken = ps.PickleWriter().int32(33).data(bytes(mojo)).bytes()
    _session(chrome, broken, ps.legacy(25, ps.FrameSpec(url="https://example.test/ok")))

    context, rows = _frames(tmp_path, chrome)

    assert _codes(context) == [UNPARSED]
    assert [row["nav_index"] for row in rows] == [1]


def test_a_count_too_large_to_read_makes_an_unread_form_state_and_the_next_navigation_is_kept(tmp_path: Path, chrome: Path) -> None:
    vector = [ps.FORM_SIGNATURE.format(10), "form", "9" * 4400]
    _session(chrome, ps.modern(33, ps.FrameSpec(document_state=vector)), ps.legacy(25, ps.FrameSpec(url="https://example.test/next")))

    context, rows = _frames(tmp_path, chrome)

    assert context.warnings == []
    assert [(row["nav_index"], row["url"]) for row in rows] == [(0, "https://example.test/"), (1, "https://example.test/next")]
    assert rows[0]["details"] == {"unparsed_document_state": vector}


@pytest.mark.parametrize("name", ["x y-z", "x-y/z", "x-y>z", "x-y\x00z", "1-x", "x-Y", "x_y"])
def test_a_type_that_is_not_a_custom_element_name_leaves_the_form_state_unread(tmp_path: Path, chrome: Path, name: str) -> None:
    _session(chrome, ps.modern(33, ps.FrameSpec(document_state=ps.form_state([("key", [("a", name, ["v"])])]))))

    _, controls = _run(tmp_path, chrome, CONTROLS)

    assert controls == []


@pytest.mark.parametrize("offset", ["visual", "scroll"])
def test_a_point_whose_size_does_not_match_is_not_read(tmp_path: Path, chrome: Path, offset: str) -> None:
    mojo = bytearray(ps.mojo(ps.FrameSpec(url="https://example.test/kept", scroll=(4, 5))))
    # The ViewState's pointer to the Point is read back from the buffer, then its num_bytes is cut to the header.
    top = 24
    view = top + ps.FRAME_OFFSETS["view_state"]
    view_at = view + int.from_bytes(mojo[view : view + 8], "little")
    field = view_at + ps.VIEW_OFFSETS[offset]
    point_at = field + int.from_bytes(mojo[field : field + 8], "little")
    mojo[point_at : point_at + 4] = (8).to_bytes(4, "little")
    broken = ps.PickleWriter().int32(33).data(bytes(mojo)).bytes()
    _session(chrome, broken, ps.legacy(25, ps.FrameSpec(url="https://example.test/ok")))

    context, rows = _frames(tmp_path, chrome)

    assert _codes(context) == [UNPARSED]
    assert [row["nav_index"] for row in rows] == [1]
