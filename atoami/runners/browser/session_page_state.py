# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The page state capabilities of the browser runners: the frames and the form controls of each session navigation's ``page_state`` (ADR-0124).

Both read the same SNSS files as ``chromium_session_navigations`` (after the same decryption of a version 5 file) and make their rows
from each navigation's ``page_state``; the navigation row keeps it as hexadecimal.

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumのセッションのページの状態」.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from atoami.runners.browser import idb_values, page_state, snss
from atoami.runners.browser.indexeddb_keys import dumps
from atoami.runners.browser.rows import W_PAGE_STATE_UNPARSED, Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

FRAMES = "chromium_session_frames"
FORM_CONTROLS = "chromium_session_form_controls"
PAGE_STATE_CAPABILITIES = frozenset({FRAMES, FORM_CONTROLS})


def _text(fields: Fields, name: str, raw: bytes | None) -> str | None:
    """A string of the page state (UTF-16LE bytes); one that is not text is null with its bytes in ``details.undecodable_columns``."""
    if raw is None:
        return None
    try:
        return raw.decode("utf-16-le")
    except UnicodeDecodeError:
        fields.note("undecodable_columns", name, raw.hex())
        return None


def _storable(fields: Fields, name: str, text: str | None) -> str | None:
    """A string read from the form state: a lone surrogate cannot be stored as UTF-8, so such a string is null with its bytes in the details."""
    if text is None:
        return None
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        fields.note("undecodable_columns", name, text.encode("utf-16-le", "surrogatepass").hex())
        return None
    return text


def _flag(value: bool | None) -> int | None:  # noqa: FBT001 -- a decoded value
    return None if value is None else int(value)


def _navigation_values(read: Read, kind: str, command: snss.Command, nav: snss.Navigation) -> Fields:
    """The columns both capabilities take from the navigation command."""
    fields = Fields()
    fields.values.update(file_kind=kind, tab_id=nav.tab_id, nav_index=nav.nav_index, nav_row_id=command.position)
    if nav.navigation_time is not None:
        fill_time(fields, next(column for column in read.capability.columns if column.name == "navigation_time"), nav.navigation_time)
    return fields


def _state_object(read: Read, fields: Fields, raw: bytes | None) -> None:
    """``state_object``: the ``SerializedScriptValue`` bytes packed into a UTF-16 string, read as an IndexedDB value (ADR-0097)."""
    if not raw:
        return
    decoded = idb_values.decode_serialized(raw)
    if decoded.reason is not None:
        fields.details["unparsed_state_object"] = raw.hex()
        read.notes.add(W_PAGE_STATE_UNPARSED, f"state_object: {decoded.reason}", read.source.relative)
        return
    fields.values["state_object"] = dumps(decoded.value)


def _frame_row(
    read: Read,
    base: Fields,
    state: page_state.PageState,
    position: tuple[page_state.Frame, int | None, int, int],
    controls: Sequence[page_state.Control] | None,
) -> Fields:
    frame, parent, depth, index = position
    fields = Fields(values=dict(base.values), times=dict(base.times), details={})
    extra: dict[str, Any] = {}
    values = fields.values
    values.update(
        page_state_version=state.version,
        frame_index=index,
        parent_frame_index=parent,
        depth=depth,
        url=_text(fields, "url", frame.url_string),
        referrer=_text(fields, "referrer", frame.referrer),
        target=_text(fields, "target", frame.target),
        initiator_origin=frame.initiator_origin,
        initiator_base_url=_text(fields, "initiator_base_url", frame.initiator_base_url_string),
        referrer_policy=frame.referrer_policy,
        scroll_restoration_type=frame.scroll_restoration_type,
        item_sequence_number=frame.item_sequence_number,
        document_sequence_number=frame.document_sequence_number,
        scroll_x=frame.scroll_x,
        scroll_y=frame.scroll_y,
        visual_viewport_x=frame.visual_viewport_x,
        visual_viewport_y=frame.visual_viewport_y,
        page_scale_factor=frame.page_scale_factor,
        scroll_anchor_selector=_text(fields, "scroll_anchor_selector", frame.scroll_anchor_selector),
        navigation_api_key=_text(fields, "navigation_api_key", frame.navigation_api_key),
        navigation_api_id=_text(fields, "navigation_api_id", frame.navigation_api_id),
        navigation_api_state=_text(fields, "navigation_api_state", frame.navigation_api_state),
        http_content_type=_text(fields, "http_content_type", frame.http_content_type),
        contains_passwords=_flag(frame.contains_passwords),
        form_control_count=len(controls) if controls is not None else 0,
    )
    _state_object(read, fields, frame.state_object)
    if frame.http_body is not None:
        values["http_body"] = dumps({"elements": frame.http_body.elements, "identifier": frame.http_body.identifier})
        if frame.http_body.contains_sensitive_info is not None:
            extra["contains_sensitive_info"] = int(frame.http_body.contains_sensitive_info)
    if parent is None:
        values["referenced_files"] = dumps([_text(fields, "referenced_files", item) for item in state.referenced_files])
    if frame.protect_url_in_navigation_api is not None:
        extra["protect_url_in_navigation_api"] = int(frame.protect_url_in_navigation_api)
    if frame.scroll_anchor_offset is not None:
        extra["scroll_anchor_offset"] = list(frame.scroll_anchor_offset)
    if frame.scroll_anchor_simhash is not None:
        extra["scroll_anchor_simhash"] = frame.scroll_anchor_simhash
    if extra:
        values["fields"] = dumps(extra)
    if controls is None:  # a form state that is not read is kept as the vector of its strings
        fields.details["unparsed_document_state"] = [
            None if item is None else item.decode("utf-16-le", "surrogatepass") for item in frame.document_state
        ]
    return fields


def _control_row(base: Fields, frame_url: str | None, frame_index: int, control_index: int, control: page_state.Control) -> Fields:
    fields = Fields(values=dict(base.values), times=dict(base.times), details={})
    fields.values.update(
        frame_index=frame_index,
        frame_url=frame_url,
        form_key=_storable(fields, "form_key", control.form_key),
        control_index=control_index,
        name=_storable(fields, "name", control.name),
        type=_storable(fields, "type", control.type),
        value=_storable(fields, "value", control.values[0]) if control.values else None,
        values=dumps(control.values),
    )
    return fields


def page_state_rows(read: Read, kind: str, listing: snss.Listing, version: str | None) -> Iterator[dict[str, Any]]:
    """The rows of one SNSS file for ``chromium_session_frames`` or ``chromium_session_form_controls``."""
    frames = read.capability.capability == FRAMES
    row_id = 0
    for command in listing.commands:
        if not snss.is_navigation(kind, command.command_id):
            continue
        nav = snss.decode_navigation(command.payload)
        if not nav.ok or not nav.page_state:
            continue
        try:
            state = page_state.decode(bytes.fromhex(nav.page_state))
        except page_state.PageStateError as error:
            read.notes.add(W_PAGE_STATE_UNPARSED, str(error), read.source.relative)
            continue
        base = _navigation_values(read, kind, command, nav)
        if frames:
            base.values["command_offset"] = command.offset
        for index, (frame, parent, depth) in enumerate(page_state.flatten(state.top)):
            controls = page_state.parse_document_state(frame.document_state)
            if frames:
                yield shape(read, row_id, version, _frame_row(read, base, state, (frame, parent, depth, index), controls))
                row_id += 1
            else:
                frame_url = _text(Fields(), "frame_url", frame.url_string)
                for control_index, control in enumerate(controls or []):
                    yield shape(read, row_id, version, _control_row(base, frame_url, index, control_index, control))
                    row_id += 1


__all__ = ["FORM_CONTROLS", "FRAMES", "PAGE_STATE_CAPABILITIES", "page_state_rows"]
