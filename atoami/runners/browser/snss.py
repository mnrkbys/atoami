# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Reading the session files Chromium writes (SNSS): the commands of a file, and what each command holds.

The format is read from the Chromium source at commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``
(``components/sessions/core/`` and ``base/pickle.cc``); the comment on each entry of the command tables names the function that
reads it. Commands are not replayed into windows and tabs: every command is one row (ADR-0094).

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumのセッション」.
"""

from __future__ import annotations

import math
import struct
from collections.abc import Callable
from dataclasses import dataclass, field, replace

FILE_SESSION = "session"
FILE_APP = "app"
FILE_TAB_RESTORE = "tab_restore"

#: SessionFileReader::ReadHeader: the file signature "SNSS" read as a little-endian int32 is 0x53534E53.
SIGNATURE = b"SNSS"
VERSION_WITHOUT_MARKER = 1
VERSION_WITH_MARKER = 3
VERSION_ENCRYPTED = 5
#: CommandStorageBackend: kInitialStateMarkerCommandId.
MARKER_COMMAND_ID = 255

_HEADER_SIZE = 8
_SIZE_FIELD = 2
_ENCRYPTED_SIZE_FIELD = 4
_PICKLE_HEADER = 4
_SESSION_PREFIXES = {"Session_": FILE_SESSION, "Apps_": FILE_APP, "Tabs_": FILE_TAB_RESTORE}
_SESSION_NAMES = {
    "Current Session": FILE_SESSION,
    "Last Session": FILE_SESSION,
    "Current Tabs": FILE_TAB_RESTORE,
    "Last Tabs": FILE_TAB_RESTORE,
}


def file_kind(relative: str) -> str | None:
    """The kind of session file a path names (10.11「Chromiumのセッション」), or None for any other file."""
    name = relative.rsplit("/", 1)[-1]
    if name in _SESSION_NAMES:
        return _SESSION_NAMES[name]
    for prefix, kind in _SESSION_PREFIXES.items():
        if name.startswith(prefix):
            return kind
    return None


@dataclass(frozen=True, slots=True)
class Command:
    """One command of a file: its position (the marker counts), where it starts and its bytes."""

    position: int
    #: The offset of the command's size field from the start of the file.
    offset: int
    command_id: int
    payload: bytes
    #: True before the version 3 marker and False after it; None when the file has no marker.
    in_initial_state: bool | None


@dataclass(frozen=True, slots=True)
class Listing:
    """What the commands of a file are, and why reading stopped early if it did.

    ``invalid`` is the reason the file was not read in full (``signature``, ``version=<n>``, ``offset=<n>``); a file that was
    not read at all has no commands. An empty file and an encrypted file (version 5) are not invalid.
    """

    version: int | None
    commands: list[Command]
    encrypted: bool = False
    invalid: str | None = None


#: Opens the OSCrypt ciphertext of one version 5 command into its bytes (the id, then the contents); ``None`` when it cannot be opened.
CommandOpener = Callable[[bytes], bytes | None]

_RawCommand = tuple[int, int, bytes] | None


def _plain_commands(data: bytes) -> tuple[list[_RawCommand], str | None]:
    """The commands of a version 1 or 3 file as (offset, id, contents), and where reading stopped early."""
    raw: list[_RawCommand] = []
    pos = _HEADER_SIZE
    while pos < len(data):
        # GetSerializedSize needs the 2-byte size, and the size covers the id byte and the contents.
        if len(data) - pos < _SIZE_FIELD:
            return raw, f"offset={pos}"
        (size,) = struct.unpack_from("<H", data, pos)
        if size == 0 or pos + _SIZE_FIELD + size > len(data):
            return raw, f"offset={pos}"
        raw.append((pos, data[pos + _SIZE_FIELD], data[pos + _SIZE_FIELD + 1 : pos + _SIZE_FIELD + size]))
        pos += _SIZE_FIELD + size
    return raw, None


def _encrypted_commands(data: bytes, open_command: CommandOpener) -> tuple[list[_RawCommand], str | None]:
    """The commands of a version 5 file: a 32-bit size and that many bytes of OSCrypt ciphertext, each opened on its own.

    A command that does not open is skipped by its size and still holds its position; reading stops, as for the other versions,
    at a size of 0 or one that runs past the end of the file.
    """
    raw: list[_RawCommand] = []
    pos = _HEADER_SIZE
    while pos < len(data):
        if len(data) - pos < _ENCRYPTED_SIZE_FIELD:
            return raw, f"offset={pos}"
        (size,) = struct.unpack_from("<I", data, pos)
        if size == 0 or pos + _ENCRYPTED_SIZE_FIELD + size > len(data):
            return raw, f"offset={pos}"
        opened = open_command(data[pos + _ENCRYPTED_SIZE_FIELD : pos + _ENCRYPTED_SIZE_FIELD + size])
        raw.append((pos, opened[0], opened[1:]) if opened else None)
        pos += _ENCRYPTED_SIZE_FIELD + size
    return raw, None


def list_commands(data: bytes, open_command: CommandOpener | None = None) -> Listing:
    """The commands of a session file (SessionFileReader::ReadHeader, ReadCommand).

    Reading stops at a command whose size is 0 or runs past the end of the file, as Chromium does: what follows is not read.
    The marker command (255) is not listed, but its position is counted in ``Command.position``. A version 5 file is read only
    with ``open_command``; without it the file is reported as encrypted and has no commands.
    """
    if not data:
        return Listing(None, [])
    if len(data) < _HEADER_SIZE or data[:4] != SIGNATURE:
        return Listing(None, [], invalid="signature")
    (version,) = struct.unpack_from("<i", data, 4)
    if version == VERSION_ENCRYPTED:
        if open_command is None:
            return Listing(version, [], encrypted=True)
        raw, invalid = _encrypted_commands(data, open_command)
    elif version in (VERSION_WITHOUT_MARKER, VERSION_WITH_MARKER):
        raw, invalid = _plain_commands(data)
    else:
        return Listing(version, [], invalid=f"version={version}")

    marker = next((index for index, entry in enumerate(raw) if entry is not None and entry[1] == MARKER_COMMAND_ID), None)
    commands = [
        Command(index, entry[0], entry[1], entry[2], None if marker is None else index < marker)
        for index, entry in enumerate(raw)
        if entry is not None and entry[1] != MARKER_COMMAND_ID
    ]
    return Listing(version, commands, invalid=invalid)


# ----------------------------------------------------------------------
# base::Pickle
# ----------------------------------------------------------------------


class Pickle:
    """The values of a ``base::Pickle`` in order (PickleIterator::WithData and its Read* functions).

    A read that does not fit leaves the reader at the end, so every later read fails too, as in Chromium. A value that does
    not fit is None; ``failed`` tells that a value was missing. A value that cannot be decoded as text is None as well and is
    listed in ``undecodable`` with its bytes.
    """

    def __init__(self, data: bytes) -> None:
        self._body = b""
        self._pos = 0
        self.failed = True
        self.undecodable: dict[str, str] = {}
        if len(data) >= _PICKLE_HEADER:
            (payload_size,) = struct.unpack_from("<I", data, 0)
            header_size = len(data) - payload_size
            if payload_size <= len(data) - _PICKLE_HEADER and header_size % 4 == 0:
                self._body = data[header_size:]
                self.failed = False

    @property
    def remaining(self) -> bytes:
        return b"" if self.failed else self._body[self._pos :]

    def _take(self, size: int) -> bytes | None:
        """``size`` bytes, aligned to 4 afterwards (ReadBytesAndAlign)."""
        if self.failed or size < 0 or self._pos + size > len(self._body):
            self.failed = True
            return None
        raw = self._body[self._pos : self._pos + size]
        self._pos = min(len(self._body), self._pos + ((size + 3) & ~3))
        return raw

    def _number(self, fmt: str) -> int | float | None:
        raw = self._take(struct.calcsize(fmt))
        return None if raw is None else struct.unpack(fmt, raw)[0]

    def int32(self) -> int | None:
        return self._number("<i")  # type: ignore[return-value]

    def uint32(self) -> int | None:
        return self._number("<I")  # type: ignore[return-value]

    def int64(self) -> int | None:
        return self._number("<q")  # type: ignore[return-value]

    def uint64(self) -> int | None:
        return self._number("<Q")  # type: ignore[return-value]

    def double(self) -> float | None:
        return self._number("<d")

    def boolean(self) -> bool | None:
        raw = self._take(1)
        return None if raw is None else raw[0] != 0

    def _text(self, name: str, unit: int, encoding: str) -> str | None:
        length = self.int32()
        if length is None:
            return None
        raw = self._take(length * unit)
        if raw is None:
            return None
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            self.undecodable[name] = raw.hex()
            return None

    def string(self, name: str = "") -> str | None:
        """ReadString: a 32-bit length and that many UTF-8 bytes."""
        return self._text(name, 1, "utf-8")

    def string16(self, name: str = "") -> str | None:
        """ReadString16: a 32-bit count of UTF-16 units and the units, little-endian."""
        return self._text(name, 2, "utf-16-le")

    def raw_string(self) -> str | None:
        """ReadString for bytes that are not text (the page state): lowercase hexadecimal."""
        length = self.int32()
        raw = None if length is None else self._take(length)
        return None if raw is None else raw.hex()

    def token(self) -> str | None:
        """ReadTokenFromPickle (base::Token): the high and the low 64 bits, as 32 lowercase hexadecimal digits."""
        high = self.uint64()
        low = self.uint64()
        return None if high is None or low is None else f"{high:016x}{low:016x}"


# ----------------------------------------------------------------------
# Navigations
# ----------------------------------------------------------------------


@dataclass(slots=True)
class Navigation:
    """The values of a navigation command (SerializedNavigationEntry::ReadFromPickle); a value the pickle lacks is None."""

    tab_id: int | None = None
    nav_index: int | None = None
    url: str | None = None
    title: str | None = None
    page_state: str | None = None
    transition: int | None = None
    type_mask: int | None = None
    referrer_url: str | None = None
    obsolete_referrer_policy: int | None = None
    original_request_url: str | None = None
    is_overriding_user_agent: bool | None = None
    navigation_time: int | None = None
    search_terms: str | None = None
    http_status_code: int | None = None
    referrer_policy: int | None = None
    extended_info: dict[str, str | None] | None = None
    task_id: int | None = None
    parent_task_id: int | None = None
    root_task_id: int | None = None
    children_task_ids: list[int] | None = None
    #: The bytes left after the last value, in hexadecimal.
    unparsed_payload: str | None = None
    #: Columns whose text could not be decoded, with their bytes in hexadecimal.
    undecodable: dict[str, str] = field(default_factory=dict)
    #: False when a value the reader requires (up to the transition) is missing.
    ok: bool = True


def decode_navigation(payload: bytes) -> Navigation:
    """RestoreUpdateTabNavigationCommand: the tab id and the navigation pickle.

    The values up to ``transition`` are required (the reader fails without them); the ones after are optional, and a pickle
    written by an older Chromium stops before them. Values read before a missing one are kept.
    """
    pickle = Pickle(payload)
    nav = Navigation()
    nav.tab_id = pickle.int32()
    nav.nav_index = pickle.int32()
    nav.url = pickle.string("url")
    nav.title = pickle.string16("title")
    nav.page_state = pickle.raw_string()
    nav.transition = pickle.int32()
    nav.ok = not pickle.failed
    if nav.ok:
        _read_optional_navigation(pickle, nav)
        if not pickle.failed:
            rest = pickle.remaining
            nav.unparsed_payload = rest.hex() if rest else None
    nav.undecodable = pickle.undecodable
    return nav


def _read_optional_navigation(pickle: Pickle, nav: Navigation) -> None:
    """The values SerializedNavigationEntry added after the transition; reading stops at the first one that is missing."""
    nav.type_mask = pickle.int32()
    nav.referrer_url = pickle.string("referrer_url")
    nav.obsolete_referrer_policy = pickle.int32()
    nav.original_request_url = pickle.string("original_request_url")
    nav.is_overriding_user_agent = pickle.boolean()
    nav.navigation_time = pickle.int64()
    nav.search_terms = pickle.string16("search_terms")
    nav.http_status_code = pickle.int32()
    nav.referrer_policy = pickle.int32()
    count = pickle.int32()
    if count is not None:
        extended: dict[str, str | None] = {}
        for index in range(max(count, 0)):
            key = pickle.string(f"extended_info.key{index}")
            value = pickle.string(f"extended_info.value{index}")
            if pickle.failed:
                break
            # A pair whose text cannot be decoded is consumed so that the values after it stay in place; its bytes are in
            # ``undecodable``, and a key that cannot be decoded has no place in the map.
            if key is not None:
                extended[key] = value
        nav.extended_info = extended
    nav.task_id = pickle.int64()
    nav.parent_task_id = pickle.int64()
    nav.root_task_id = pickle.int64()
    children = pickle.int32()
    if children is not None:
        # The count of child task ids, each an int64; the current Chromium writes 0.
        # The count is the file's own: reading stops at the first id the pickle lacks, however large the count is.
        ids: list[int] = []
        for _ in range(max(children, 0)):
            task_id = pickle.int64()
            if task_id is None:
                break
            ids.append(task_id)
        if not pickle.failed:
            nav.children_task_ids = ids


# ----------------------------------------------------------------------
# Other commands
# ----------------------------------------------------------------------


@dataclass(slots=True)
class Decoded:
    """What a command that is not a navigation holds.

    ``fields`` has every value of the command in the order it is read, with the ids named ``tab_id`` and ``window_id``; a
    value that could not be read is None. ``fields`` is None for a command the reader does not decode.
    """

    #: Chromium's constant without ``kCommand``; None for a number the reader does not know.
    name: str | None
    #: "ok", "unknown" (not in the table), "unparsed" (known, but a required value is missing) or "named" (obsolete and not read).
    status: str
    tab_id: int | None = None
    window_id: int | None = None
    command_time: int | None = None
    fields: dict[str, object] | None = None
    undecodable: dict[str, str] = field(default_factory=dict)


class _Reader:
    """Collects the values of one command in the order they are read; once a value is missing, the rest are None."""

    def __init__(self, payload: bytes, *, pickled: bool) -> None:
        self.payload = payload
        self.fields: dict[str, object] = {}
        self.pickle = Pickle(payload) if pickled else None
        self.failed = False

    def put(self, name: str, value: object, *, optional: bool = False) -> None:
        self.fields[name] = value
        if value is None and not optional:
            self.failed = True

    def _p(self) -> Pickle:
        assert self.pickle is not None  # noqa: S101 -- a table entry that reads a pickle declares it
        return self.pickle

    def int32(self, name: str, *, optional: bool = False) -> None:
        self.put(name, self._p().int32(), optional=optional)

    def uint32(self, name: str, *, optional: bool = False) -> None:
        self.put(name, self._p().uint32(), optional=optional)

    def int64(self, name: str, *, optional: bool = False) -> None:
        self.put(name, self._p().int64(), optional=optional)

    def double(self, name: str, *, optional: bool = False) -> None:
        value = self._p().double()
        if value is not None and not math.isfinite(value):
            # Any IEEE-754 pattern can be in the file; NaN and infinity are no JSON, so the value is not read (the bytes stay in the payload).
            self.put(name, None)
            self.failed = True
            return
        self.put(name, value, optional=optional)

    def boolean(self, name: str, *, optional: bool = False) -> None:
        self.put(name, self._p().boolean(), optional=optional)

    def string(self, name: str, *, optional: bool = False) -> None:
        self.put(name, self._p().string(name), optional=optional)

    def string16(self, name: str, *, optional: bool = False) -> None:
        self.put(name, self._p().string16(name), optional=optional)

    def token(self, name: str) -> None:
        self.put(name, self._p().token())

    def struct(self, fmt: str, names: tuple[str, ...]) -> None:
        """A C struct in the x86-64 and arm64 layout (``fmt`` carries the padding); a length that differs gives no values."""
        if len(self.payload) != struct.calcsize(fmt):
            for name in names:
                self.put(name, None)
            return
        for name, value in zip(names, struct.unpack(fmt, self.payload), strict=True):
            self.put(name, value)


@dataclass(frozen=True, slots=True)
class Entry:
    """A command of the table: Chromium's name, how to read it and which of its values are the time.

    ``read`` is None for a command Chromium no longer reads: it is named and its payload kept.
    """

    name: str
    read: Callable[[_Reader], None] | None = None
    pickled: bool = True
    #: The key of ``fields`` that is the command's time (webkit_us).
    time: str | None = None
    #: The key of ``fields`` that is the tab and the window the command names (``Decoded.tab_id``, ``Decoded.window_id``).
    tab: str | None = "tab_id"
    window: str | None = None


def _tab_and_string(name: str) -> Callable[[_Reader], None]:
    def read(reader: _Reader) -> None:
        reader.int32("tab_id")
        reader.string(name)

    return read


def _window_and_string(name: str) -> Callable[[_Reader], None]:
    def read(reader: _Reader) -> None:
        reader.int32("window_id")
        reader.string(name)

    return read


def _struct(fmt: str, *names: str) -> Callable[[_Reader], None]:
    def read(reader: _Reader) -> None:
        reader.struct(fmt, names)

    return read


def _id_and_index(id_name: str) -> Callable[[_Reader], None]:
    # IDAndIndexPayload: { SessionID::id_type id; int32_t index; }
    return _struct("<ii", id_name, "index")


def _token_group_visual(reader: _Reader, *, collapsed_last: bool) -> None:
    """The tab group's title, color, collapsed and saved state, in the order the two writers differ in."""
    reader.string16("title")
    reader.uint32("color")
    if collapsed_last:
        # tab_restore kCommandSetTabGroupData: is_saved [saved_id] is_collapsed
        _saved(reader, "saved_id")
        reader.boolean("is_collapsed", optional=True)
    else:
        # session kCommandSetTabGroupMetadata2: is_collapsed is_saved [saved_guid]
        reader.boolean("is_collapsed", optional=True)
        _saved(reader, "saved_guid")


def _saved(reader: _Reader, name: str) -> None:
    reader.boolean("is_saved", optional=True)
    if reader.fields["is_saved"]:
        reader.string(name)


def _read_set_tab_group_metadata2(reader: _Reader) -> None:  # CreateTabsAndWindows kCommandSetTabGroupMetadata2
    reader.token("group")
    _token_group_visual(reader, collapsed_last=False)


def _read_set_split_tab_data(reader: _Reader) -> None:  # CreateTabsAndWindows kCommandSetSplitTabData
    reader.token("split")
    reader.double("split_ratio")
    reader.string("split_layout")


def _read_user_agent_override2(reader: _Reader) -> None:  # RestoreSetTabUserAgentOverrideCommand2
    reader.int32("tab_id")
    reader.string("user_agent_override")
    reader.boolean("has_ua_metadata_override")
    if reader.fields["has_ua_metadata_override"]:
        reader.string("opaque_ua_metadata_override")


def _read_add_extra_data(id_name: str) -> Callable[[_Reader], None]:  # RestoreAddExtraDataCommand
    def read(reader: _Reader) -> None:
        reader.int32(id_name)
        reader.string("key")
        reader.string("extra_data")

    return read


def _read_set_tab_data(reader: _Reader) -> None:  # CreateTabsAndWindows kCommandSetTabData
    reader.int32("tab_id")
    reader.int32("size")
    size = reader.fields["size"]
    data: dict[str, object] = {}
    pickle = reader._p()  # noqa: SLF001 -- the repeated part of this command is read straight from the pickle
    for index in range(size if isinstance(size, int) and size > 0 else 0):
        key = pickle.string(f"data.key{index}")
        value = pickle.string(f"data.value{index}")
        if pickle.failed:
            reader.failed = True
            break
        if key is not None:
            data[key] = value
    reader.fields["data"] = data if not reader.failed else None


def _read_window_payload(reader: _Reader) -> None:  # CreateWindowEntryFromCommand, kCommandWindowDeprecated
    # WindowPayloadObsolete2 { int window_id, selected_tab_index, num_tabs; int64 timestamp } (24) or WindowPayloadObsolete (12).
    if len(reader.payload) == struct.calcsize("<iiixxxxq"):
        reader.struct("<iiixxxxq", ("window_id", "selected_tab_index", "num_tabs", "timestamp"))
    else:
        reader.struct("<iii", ("window_id", "selected_tab_index", "num_tabs"))


def _read_selected_navigation_in_tab(reader: _Reader) -> None:  # LoadPersistedEntries, kCommandSelectedNavigationInTab
    # SelectedNavigationInTabPayload2 { int id; int index; int64 timestamp } (16) or SelectedNavigationInTabPayload (8).
    if len(reader.payload) == struct.calcsize("<iiq"):
        reader.struct("<iiq", ("tab_id", "index", "timestamp"))
    else:
        reader.struct("<ii", ("tab_id", "index"))


def _read_window(reader: _Reader) -> None:  # CreateWindowEntryFromCommand, kCommandWindow
    reader.int32("window_id")
    reader.int32("selected_tab_index")
    reader.int32("num_tabs")
    reader.int64("timestamp")
    reader.int32("window_x")
    reader.int32("window_y")
    reader.int32("window_width")
    reader.int32("window_height")
    reader.int32("window_show_state")
    reader.string("workspace")
    reader.int32("type", optional=True)  # added in M104


def _read_create_group(reader: _Reader) -> None:  # CreateGroupEntryFromCommand
    reader.token("group")
    reader.int32("session_id")
    reader.int32("num_tabs")
    reader.int32("browser_id")
    reader.string16("title")
    reader.uint32("color")
    reader.boolean("is_saved", optional=True)
    if reader.fields["is_saved"]:
        reader.string("saved_id")
    reader.int64("timestamp")


def _read_create_split(reader: _Reader) -> None:  # CreateSplitEntryFromCommand
    reader.token("split")
    reader.int32("session_id")
    reader.int64("timestamp")
    reader.double("split_ratio", optional=True)
    reader.int32("split_layout", optional=True)


def _read_set_tab_group_data(reader: _Reader) -> None:  # LoadPersistedEntries, kCommandSetTabGroupData
    reader.token("group")
    _token_group_visual(reader, collapsed_last=True)


def _read_edge_set_tab_group_data(reader: _Reader) -> None:
    """Edge's tab_restore command 10: Chromium's SetTabGroupData with a string and two int32 after the color (ADR-0095)."""
    reader.token("group")
    reader.string16("title")
    reader.uint32("color")
    reader.string("edge_value1")
    reader.int32("edge_value2")
    reader.int32("edge_value3")
    _saved(reader, "saved_id")
    reader.boolean("is_collapsed", optional=True)


def _read_set_tab_split_data(reader: _Reader) -> None:  # LoadPersistedEntries, kCommandSetTabSplitData
    reader.token("split")
    reader.double("split_ratio", optional=True)
    reader.int32("split_layout", optional=True)


def _read_pinned_state(reader: _Reader) -> None:  # LoadPersistedEntries, kCommandPinnedState (the payload is not read)
    reader.put("pinned_state", bool(reader.payload[0]) if reader.payload else None)


_SESSION_ENTRIES: dict[int, Entry] = {
    0: Entry("SetTabWindow", _struct("<ii", "window_id", "tab_id"), pickled=False, window="window_id"),  # CreateTabsAndWindows
    1: Entry("SetWindowBounds"),  # obsolete: superseded by SetWindowBounds3
    2: Entry("SetTabIndexInWindow", _id_and_index("tab_id"), pickled=False),  # CreateTabsAndWindows
    5: Entry("TabNavigationPathPrunedFromBack", _id_and_index("tab_id"), pickled=False),  # CreateTabsAndWindows
    7: Entry("SetSelectedNavigationIndex", _id_and_index("tab_id"), pickled=False),  # CreateTabsAndWindows
    8: Entry("SetSelectedTabInIndex", _id_and_index("window_id"), pickled=False, tab=None, window="window_id"),
    9: Entry("SetWindowType", _id_and_index("window_id"), pickled=False, tab=None, window="window_id"),
    10: Entry(  # CreateTabsAndWindows: kCommandSetWindowBounds2, "forward migration only"
        "SetWindowBounds2",
        _struct("<iiiiib3x", "window_id", "x", "y", "w", "h", "is_maximized"),
        pickled=False,
        tab=None,
        window="window_id",
    ),
    11: Entry("TabNavigationPathPrunedFromFront", _id_and_index("tab_id"), pickled=False),  # CreateTabsAndWindows
    12: Entry("SetPinnedState", _struct("<ib3x", "tab_id", "pinned_state"), pickled=False),  # CreateTabsAndWindows
    13: Entry("SetExtensionAppID", _tab_and_string("extension_app_id")),  # RestoreSetTabExtensionAppIDCommand
    14: Entry(  # CreateTabsAndWindows
        "SetWindowBounds3",
        _struct("<iiiiii", "window_id", "x", "y", "w", "h", "show_state"),
        pickled=False,
        tab=None,
        window="window_id",
    ),
    15: Entry("SetWindowAppName", _window_and_string("app_name"), tab=None, window="window_id"),  # RestoreSetWindowAppNameCommand
    16: Entry("TabClosed", _struct("<i4xq", "tab_id", "close_time"), pickled=False, time="close_time"),  # CreateTabsAndWindows
    17: Entry(  # CreateTabsAndWindows
        "WindowClosed", _struct("<i4xq", "window_id", "close_time"), pickled=False, time="close_time", tab=None, window="window_id"
    ),
    18: Entry("SetTabUserAgentOverride", _tab_and_string("user_agent_override")),  # RestoreSetTabUserAgentOverrideCommand
    19: Entry("SessionStorageAssociated", _tab_and_string("session_storage_persistent_id")),  # CreateTabsAndWindows
    20: Entry("SetActiveWindow", _struct("<i", "window_id"), pickled=False, tab=None, window="window_id"),  # CreateTabsAndWindows
    21: Entry("LastActiveTime", _struct("<i4xq", "tab_id", "last_active_time"), pickled=False, time="last_active_time"),
    22: Entry("SetWindowWorkspace"),  # obsolete: superseded by SetWindowWorkspace2
    23: Entry("SetWindowWorkspace2", _window_and_string("workspace"), tab=None, window="window_id"),  # CreateTabsAndWindows
    24: Entry("TabNavigationPathPruned", _struct("<iii", "tab_id", "index", "count"), pickled=False),  # CreateTabsAndWindows
    25: Entry(  # CreateTabsAndWindows: TabGroupPayload { int tab_id; Token {uint64 high, low}; bool has_group }
        "SetTabGroup", lambda reader: _read_token_struct(reader, "group", "has_group"), pickled=False
    ),
    26: Entry("SetTabGroupMetadata"),  # obsolete: superseded by SetTabGroupMetadata2
    27: Entry("SetTabGroupMetadata2", _read_set_tab_group_metadata2, tab=None),
    28: Entry("SetTabGuid", _tab_and_string("guid")),  # CreateTabsAndWindows
    29: Entry("SetTabUserAgentOverride2", _read_user_agent_override2),
    30: Entry("SetTabData", _read_set_tab_data),
    31: Entry("SetWindowUserTitle", _window_and_string("user_title"), tab=None, window="window_id"),
    32: Entry(  # CreateTabsAndWindows: VisibleOnAllWorkspacesPayload { int window_id; bool visible_on_all_workspaces }
        "SetWindowVisibleOnAllWorkspaces",
        _struct("<ib3x", "window_id", "visible_on_all_workspaces"),
        pickled=False,
        tab=None,
        window="window_id",
    ),
    33: Entry("AddTabExtraData", _read_add_extra_data("tab_id")),
    34: Entry("AddWindowExtraData", _read_add_extra_data("window_id"), tab=None, window="window_id"),
    35: Entry("SetPlatformSessionId", lambda reader: reader.string("platform_session_id"), tab=None),
    36: Entry(  # CreateTabsAndWindows: SplitTabPayload { int tab_id; Token {uint64 high, low}; bool has_split }
        "SetSplitTab", lambda reader: _read_token_struct(reader, "split", "has_split"), pickled=False
    ),
    37: Entry("SetSplitTabData", _read_set_split_tab_data, tab=None),
}


def _read_token_struct(reader: _Reader, token_name: str, flag_name: str) -> None:
    if len(reader.payload) != struct.calcsize("<i4xQQb7x"):
        for name in ("tab_id", token_name, flag_name):
            reader.put(name, None)
        return
    tab_id, high, low, flag = struct.unpack("<i4xQQb7x", reader.payload)
    reader.put("tab_id", tab_id)
    reader.put(token_name, f"{high:016x}{low:016x}")
    reader.put(flag_name, bool(flag))


_TAB_RESTORE_ENTRIES: dict[int, Entry] = {
    2: Entry("RestoredEntry", _struct("<i", "entry_id"), pickled=False, tab=None),  # LoadPersistedEntries
    3: Entry("WindowDeprecated", _read_window_payload, pickled=False, time="timestamp", tab=None, window="window_id"),
    4: Entry("SelectedNavigationInTab", _read_selected_navigation_in_tab, pickled=False, time="timestamp"),
    5: Entry("PinnedState", _read_pinned_state, pickled=False, tab=None),
    6: Entry("SetExtensionAppID", _tab_and_string("extension_app_id")),  # RestoreSetTabExtensionAppIDCommand
    7: Entry("SetWindowAppName", _window_and_string("app_name"), tab=None, window="window_id"),
    8: Entry("SetTabUserAgentOverride", _tab_and_string("user_agent_override")),  # RestoreSetTabUserAgentOverrideCommand
    9: Entry("Window", _read_window, time="timestamp", tab=None, window="window_id"),
    10: Entry("SetTabGroupData", _read_set_tab_group_data, tab=None),
    11: Entry("SetTabUserAgentOverride2", _read_user_agent_override2),
    12: Entry("SetWindowUserTitle", _window_and_string("user_title"), tab=None, window="window_id"),
    13: Entry("CreateGroup", _read_create_group, time="timestamp", tab=None),
    14: Entry("AddTabExtraData", _read_add_extra_data("tab_id")),
    15: Entry("CreateSplit", _read_create_split, time="timestamp", tab=None),
    16: Entry("SetTabSplitData", _read_set_tab_split_data, tab=None),
}

#: The commands Edge numbers or lays out differently, read before Chromium's table for a file of Edge (ADR-0095). The names are
#: inferred from a controlled experiment on Edge 156, so they start with ``Edge`` (a layout Chromium has keeps its name).
_EDGE_SESSION_ENTRIES: dict[int, Entry] = {
    34: Entry("EdgeSetWindowTabOrientation", _struct("<ii", "window_id", "tab_orientation"), pickled=False, tab=None, window="window_id"),
    136: replace(_SESSION_ENTRIES[36], name="EdgeSetSplitTab"),
    137: replace(_SESSION_ENTRIES[37], name="EdgeSetSplitTabData"),
}

_EDGE_TAB_RESTORE_ENTRIES: dict[int, Entry] = {
    10: Entry("SetTabGroupData", _read_edge_set_tab_group_data, tab=None),
    116: replace(_TAB_RESTORE_ENTRIES[16], name="EdgeSetTabSplitData"),
}

#: The number of the navigation command in each numbering (kCommandUpdateTabNavigation).
_NAVIGATION_ID = {FILE_SESSION: 6, FILE_APP: 6, FILE_TAB_RESTORE: 1}


def is_navigation(kind: str, command_id: int) -> bool:
    return _NAVIGATION_ID[kind] == command_id


def decode_command(kind: str, command_id: int, payload: bytes, browser: str | None = None) -> Decoded:
    """What a command that is not a navigation holds; ``kind`` picks the numbering (session and app files share one).

    A file of Edge (``browser == "edge"``) is read with Edge's table first, then Chromium's.
    """
    tab_restore = kind == FILE_TAB_RESTORE
    entry = None
    if browser == "edge":
        entry = (_EDGE_TAB_RESTORE_ENTRIES if tab_restore else _EDGE_SESSION_ENTRIES).get(command_id)
    if entry is None:
        entry = (_TAB_RESTORE_ENTRIES if tab_restore else _SESSION_ENTRIES).get(command_id)
    if entry is None:
        return Decoded(None, "unknown")
    if entry.read is None:
        return Decoded(entry.name, "named")
    reader = _Reader(payload, pickled=entry.pickled)
    entry.read(reader)
    decoded = Decoded(
        entry.name,
        "unparsed" if reader.failed else "ok",
        tab_id=_int(reader.fields.get(entry.tab)) if entry.tab else None,
        window_id=_int(reader.fields.get(entry.window)) if entry.window else None,
        command_time=_int(reader.fields.get(entry.time)) if entry.time else None,
        fields=reader.fields,
    )
    if reader.pickle is not None:
        decoded.undecodable = reader.pickle.undecodable
    return decoded


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
