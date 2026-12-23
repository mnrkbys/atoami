# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Chromium session capabilities of the browser runners: one row per command of an SNSS file (ADR-0094).

``chromium_session_navigations`` takes the navigation commands and ``chromium_session_commands`` the other ones; each run
reads the files itself and keeps its own rows. The file is opened for reading only, never copied.

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumのセッション」.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import snss
from atoami.runners.browser.decrypt import ChromiumDecryptor, note_failure
from atoami.runners.browser.rows import (
    W_SESSION_COMMAND_UNPARSED,
    W_SESSION_ENCRYPTED,
    W_SESSION_INVALID,
    W_SESSION_UNKNOWN_COMMAND,
    Fields,
    Read,
    fill_time,
    shape,
)
from atoami.runners.browser.session_page_state import PAGE_STATE_CAPABILITIES, page_state_rows

if TYPE_CHECKING:
    from collections.abc import Iterator

NAVIGATIONS = "chromium_session_navigations"


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _flag(value: bool | None) -> int | None:  # noqa: FBT001 -- a decoded value
    return None if value is None else int(value)


def _navigation_fields(read: Read, command: snss.Command, kind: str) -> Fields:
    nav = snss.decode_navigation(command.payload)
    if not nav.ok:
        read.notes.add(W_SESSION_COMMAND_UNPARSED, f"file_kind={kind} command_id={command.command_id}", read.source.relative)
    fields = Fields()
    values = fields.values
    values.update(
        tab_id=nav.tab_id,
        nav_index=nav.nav_index,
        url=nav.url,
        title=nav.title,
        page_state=nav.page_state,
        transition=nav.transition,
        type_mask=nav.type_mask,
        referrer_url=nav.referrer_url,
        obsolete_referrer_policy=nav.obsolete_referrer_policy,
        original_request_url=nav.original_request_url,
        is_overriding_user_agent=_flag(nav.is_overriding_user_agent),
        search_terms=nav.search_terms,
        http_status_code=nav.http_status_code,
        referrer_policy=nav.referrer_policy,
        extended_info=None if nav.extended_info is None else _dump(nav.extended_info),
        task_id=nav.task_id,
        parent_task_id=nav.parent_task_id,
        root_task_id=nav.root_task_id,
        children_task_ids=None if nav.children_task_ids is None else _dump(nav.children_task_ids),
    )
    columns = {column.name: column for column in read.capability.columns}
    if nav.navigation_time is not None:
        fill_time(fields, columns["navigation_time"], nav.navigation_time)
    for name, held in nav.undecodable.items():
        fields.note("undecodable_columns", name, held)
    if nav.unparsed_payload is not None:
        fields.details["unparsed_payload"] = nav.unparsed_payload
    return fields


def _command_fields(read: Read, command: snss.Command, kind: str) -> Fields:
    decoded = snss.decode_command(kind, command.command_id, command.payload, read.source.profile.browser)
    if decoded.status == "unknown":
        read.notes.add(W_SESSION_UNKNOWN_COMMAND, f"file_kind={kind} command_id={command.command_id}", read.source.relative)
    elif decoded.status == "unparsed":
        read.notes.add(W_SESSION_COMMAND_UNPARSED, f"file_kind={kind} command_id={command.command_id}", read.source.relative)
    fields = Fields()
    fields.values.update(
        command_id=command.command_id,
        command=decoded.name,
        tab_id=decoded.tab_id,
        window_id=decoded.window_id,
        fields=None if decoded.fields is None else _dump(decoded.fields),
        payload=command.payload.hex(),
    )
    if decoded.command_time is not None:
        fill_time(fields, next(column for column in read.capability.columns if column.name == "command_time"), decoded.command_time)
    return fields


def _opener(read: Read) -> snss.CommandOpener | None:
    """Opens a version 5 command with the profile's key in a run with ``--secrets``; ``None`` (the file is reported as encrypted) without it.

    A command that does not open is reported with a bounded reason, never with its bytes, and is skipped (10.11「Chromiumのセッション」).
    """
    decryptor = read.decryptor
    if not isinstance(decryptor, ChromiumDecryptor):
        return None
    profile = read.source.profile

    def open_command(ciphertext: bytes) -> bytes | None:
        outcome = decryptor.decrypt_raw(ciphertext, profile)
        note_failure(read.notes, outcome, read.source)
        return outcome.data

    return open_command


def session_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of one SNSS file for ``read.capability``; a file that is not read in full gives the commands before the break."""
    source, notes = read.source, read.notes
    kind = snss.file_kind(source.relative)
    if kind is None:
        return
    try:
        listing = snss.list_commands(source.path.read_bytes(), _opener(read))
    except OSError as error:
        notes.add(W_SESSION_INVALID, error.strerror or "read failed", source.relative)
        return
    if listing.encrypted:
        notes.add(W_SESSION_ENCRYPTED, f"version={listing.version}", source.relative)
        return
    if listing.invalid is not None:
        notes.add(W_SESSION_INVALID, listing.invalid, source.relative)
    version = None if listing.version is None else str(listing.version)
    if read.capability.capability in PAGE_STATE_CAPABILITIES:
        yield from page_state_rows(read, kind, listing, version)
        return
    navigations = read.capability.capability == NAVIGATIONS
    for command in listing.commands:
        if snss.is_navigation(kind, command.command_id) != navigations:
            continue
        fields = _navigation_fields(read, command, kind) if navigations else _command_fields(read, command, kind)
        fields.values.update(
            file_kind=kind,
            command_offset=command.offset,
            in_initial_state=_flag(command.in_initial_state),
        )
        yield shape(read, command.position, version, fields)
