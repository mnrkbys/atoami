# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of ``sevenzip.list`` and ``sevenzip.extract`` (docs/mcp/06-evidence-access.md, section "7-Zip", ADR-0224).

The arguments, the columns, the argv of 7-Zip, the reading of ``l -slt`` into items and the items into rows, which items an
extraction takes, the cutting of the one ``x -so`` stream into them, and what a record may say of a request that holds a
password. Nothing here opens a job, a case or a process:
:mod:`atoami.runners.files.sevenzip_job` runs the commands.
"""

from __future__ import annotations

import re
import sys
import zlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from atoami.runners.files.cyberchef_files import MAX_FAILURE_TARGETS, MAX_NAME_CHARS
from atoami.runners.memory.adhoc import AdhocParamError, ArgSpec

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

#: The catalog's name of the tool, the key ``tools.yaml`` and the access log know it by, and the name a result gives it.
LIST_TOOL: Final = "sevenzip.list"
EXTRACT_TOOL: Final = "sevenzip.extract"
TOOLS: Final = (LIST_TOOL, EXTRACT_TOOL)
TOOLS_KEY: Final = "sevenzip"
DISPLAY_NAME: Final = "7-Zip"

_ARGS: Final = "args"
_PASSWORD: Final = "password"  # noqa: S105 -- the argument's name
_NAME_ENCODING: Final = "name_encoding"
MAX_PASSWORD_CHARS: Final = 1024
_PATHS: Final = "paths"
MAX_PATHS: Final = 100
#: The bytes of ``paths``, and of the stored names given to 7-Zip for them: they go on its command line.
MAX_PATHS_BYTES: Final = 16384

#: The encodings a name that is not UTF-8 may be read in, and the code page 7-Zip on Windows is told with ``-mcp`` (06章「名前の文字コード」).
CODE_PAGES: Final[dict[str, int]] = {
    **{f"cp{page}": page for page in (437, 850, 852, 866, 874, 932, 936, 949, 950, *range(1250, 1259))},
    "euc_jp": 20932,
    "gb18030": 54936,
    "iso-8859-1": 28591,
}

#: The arguments, for the catalog; :func:`validate_args` checks them.
LIST_ARGS: Final[dict[str, ArgSpec]] = {_PASSWORD: ArgSpec("string"), _NAME_ENCODING: ArgSpec("enum", choices=tuple(CODE_PAGES))}

EXTRACT_ARGS: Final[dict[str, ArgSpec]] = {**LIST_ARGS, _PATHS: ArgSpec("string_array", max_items=MAX_PATHS)}
_ARGUMENTS: Final = {LIST_TOOL: LIST_ARGS, EXTRACT_TOOL: EXTRACT_ARGS}

#: The columns of a row of ``rows.jsonl``: the file that was written, and what the archive says of the item it is.
_ITEM_COLUMNS: Final = ("path", "path_hex", "modified", "created", "accessed", "modified_local", "attributes", "crc", "encrypted", "method")

COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("path", "text"),
    ("path_hex", "text"),
    ("is_directory", "boolean"),
    ("type", "text"),
    ("size", "integer"),
    ("packed_size", "integer"),
    ("modified", "datetime"),
    ("created", "datetime"),
    ("accessed", "datetime"),
    ("modified_local", "text"),
    ("attributes", "text"),
    ("crc", "text"),
    ("encrypted", "boolean"),
    ("method", "text"),
    ("link_target", "text"),
)

DERIVATION_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("length", "integer"),
    ("sha256", "text"),
    ("file_output", "text"),
    *((name, kind) for name, kind in COLUMNS if name in _ITEM_COLUMNS),
)

#: The formats whose times are stored with their zone (or are UTC by definition); a ZIP entry also is when it carries such an extra field.
_ZONED_FORMATS: Final = frozenset({"7z", "tar", "gzip", "Rar5", "wim", "NTFS", "Udf"})
#: The formats that are one compressed file, whose item may carry no name.
SINGLE_FILE_FORMATS: Final = frozenset({"gzip", "bzip2", "xz", "zstd", "lzma", "Z"})

_SEPARATOR: Final = b"----------"
_TIME: Final = re.compile(rb"(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})(\.\d+)?Z?")
_UNIX_MODE: Final = re.compile(r"(?:^|\s)([-dlcbps])[-rwxsStT]{9}(?:\s|$)")
_MODE_TYPES: Final = {"d": "directory", "l": "symlink", "c": "device", "b": "device", "p": "fifo", "s": "device"}
_VERSION: Final = re.compile(rb"7-Zip(?: \([a-z]\))? (\d+\.\d+)")
#: The lines 7-Zip prints for a password that is missing or wrong. A name never starts a line: 7-Zip replaces a newline in it.
_PASSWORD_ERROR: Final = re.compile(rb"ERROR: (?:Wrong password|(?:Data Error|CRC Failed) in encrypted file\. Wrong password\?)")
_PASSWORD_ERROR_END: Final = b"Cannot open encrypted archive. Wrong password?"
#: ``ERROR: <reason> : <stored name>``, what 7-Zip prints for an item it could not give; no reason holds a colon.
_ITEM_ERROR: Final = re.compile(rb"ERROR: [^:]+ : (.*)")
#: The longest line of standard error that is held to be compared; a longer one names nothing.
_MAX_ERROR_LINE: Final = 64 * 1024
UNREADABLE: Final = "unreadable"
#: The dot and the six digits of a fraction of a second a timestamp keeps (7-Zip prints seven digits for an NTFS time).
_FRACTION_CHARS: Final = 7


def validate_args(tool: object, args: object) -> None:
    """Refuse a request 7-Zip cannot be given, as :class:`AdhocParamError` naming the argument. A password is never quoted."""
    if args is None:
        return
    if not isinstance(args, dict):
        msg = "args must be an object of argument names and values"
        raise AdhocParamError(_ARGS, msg)
    for name in args:
        if name not in _ARGUMENTS.get(str(tool), LIST_ARGS):
            msg = f"{name!r} is not an argument of {tool}"
            raise AdhocParamError(str(name), msg)
    if _PASSWORD in args:
        value = args[_PASSWORD]
        if not isinstance(value, str) or not 0 < len(value) <= MAX_PASSWORD_CHARS or any(char in value for char in "\r\n\0") or not _encodable(value):
            msg = f"password must be a string of 1 to {MAX_PASSWORD_CHARS} characters without a newline or NUL"
            raise AdhocParamError(_PASSWORD, msg)
    if _NAME_ENCODING in args and (not isinstance(args[_NAME_ENCODING], str) or args[_NAME_ENCODING] not in CODE_PAGES):
        msg = f"name_encoding must be one of {', '.join(CODE_PAGES)}"
        raise AdhocParamError(_NAME_ENCODING, msg)
    if _PATHS in args:
        _validate_paths(args[_PATHS])


def _validate_paths(paths: object) -> None:
    if (
        not isinstance(paths, list)
        or not 0 < len(paths) <= MAX_PATHS
        or not all(isinstance(path, str) and path and "\0" not in path and _encodable(path) for path in paths)
    ):
        msg = f"paths must be an array of 1 to {MAX_PATHS} non-empty strings, each the path of an item as sevenzip.list gives it"
        raise AdhocParamError(_PATHS, msg)
    if sum(len(path.encode("utf-8")) for path in paths) > MAX_PATHS_BYTES:
        msg = f"paths must be at most {MAX_PATHS_BYTES} bytes in all"
        raise AdhocParamError(_PATHS, msg)


def _encodable(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def public_args(args: dict[str, Any]) -> dict[str, Any]:
    """The arguments as anything but ``job.json`` may show them: that a password was given, never the password or a hash of it."""
    shown = {name: value for name, value in args.items() if name != _PASSWORD}
    if _PASSWORD in args:
        shown["password_given"] = True
    return shown


def stdin_data(args: dict[str, Any]) -> bytes:
    """The one line 7-Zip reads its password from: the request's, or an empty line so that it fails instead of waiting."""
    return f"{args.get(_PASSWORD, '')}\n".encode()


#: The code page the Windows 7-Zip is made to read a tar's names in: ISO 8859-1, one character for each byte, so that the stored bytes
#: come back out of the listing. Without it a byte that is no UTF-8 is printed as ``U+EF00`` plus the byte, which a name that really
#: holds that character cannot be told from (06章「名前の文字コード」).
BYTE_NAMES_CODE_PAGE: Final = 28591

#: Keys of an item of a listing read with :data:`BYTE_NAMES_CODE_PAGE`: the stored bytes of its name and of its link's target.
#: 7-Zip's own keys are capitalized.
_STORED_PATH: Final = b"stored path"
_STORED_LINK: Final = b"stored link"
_LINK_KEYS: Final = (b"Symbolic Link", b"Hard Link", b"Copy Link")

#: What the Windows 7-Zip prints for a ``\`` inside a name of a tar: ``/`` there separates, and is printed as ``\``.
_PRINTED_BACKSLASH: Final = "\uf05c"


def stored_bytes(printed: bytes, *, is_path: bool) -> bytes:
    r"""The stored bytes of a name printed by the Windows 7-Zip under :data:`BYTE_NAMES_CODE_PAGE`.

    A path's separators are printed as ``\`` and its own ``\`` as ``U+F05C``; a link's target is printed as it is stored.
    """
    text = printed.decode("utf-8")
    if is_path:
        text = text.replace("\\", "/").replace(_PRINTED_BACKSLASH, "\\")
    return text.encode("latin-1")


def build_list_command(executable: Path, archive: Path, *, utc: bool = True, code_page: int | None = None) -> list[str]:
    """``7z l -slt``: one block of ``key = value`` lines per item. The password is not here: it is read from standard input."""
    command = [str(executable), "l", "-slt", "-bd", "-sccUTF-8", "-scsUTF-8"]
    if utc:
        command.append("-slmu")
    if code_page is not None:
        command.append(f"-mcp={code_page}")
    return [*command, "--", str(archive)]


class Wanted:
    """The items ``paths`` names, picked out of a listing as it is read. Nothing else of an item is remembered."""

    def __init__(self, paths: list[str], *, name_encoding: str | None, input_name: str) -> None:
        self._paths = frozenset(paths)
        self._encoding = name_encoding
        self._default = default_name(input_name)

    def reset(self) -> None:
        """Nothing is remembered between items."""

    def take(self, item: dict[bytes, bytes]) -> bool:
        return (item_name(item, self._encoding)[0] if b"Path" in item else self._default) in self._paths


class Children:
    """Which of the selected stored names have items below them, from a second reading of the listing; no item is kept.

    A name given to 7-Zip also selects what lies below ``<name>/``. What is remembered is a part of ``names``, the selection's own,
    however many items the archive holds and however many of their stored names are shown alike.
    """

    def __init__(self, names: set[bytes], *, windows: bool) -> None:
        self._names = names
        self._longest = max((len(name) for name in names), default=0)
        self._separator = re.compile(rb"[/\\]" if windows else rb"/")
        self.found: set[bytes] = set()

    def reset(self) -> None:
        self.found = set()

    def take(self, item: dict[bytes, bytes]) -> bool:
        raw = item.get(b"Path", b"")
        for separator in self._separator.finditer(raw):
            if separator.start() > self._longest:
                break
            if (leading := raw[: separator.start()]) in self._names:
                self.found.add(leading)
        return False


@dataclass
class Listing:
    """The reading of ``l -slt`` as it arrives: the archive's own block, then one dictionary of raw values per item.

    The items begin after the **last** line of ten hyphens: a comment of the whole archive is printed over several lines, which can
    hold such a line, while a newline in a value of an item is replaced by 7-Zip. Whatever was read as items before a later
    separator is dropped, so no number of items can end the reading: only the output's end says which separator was the last. What
    is kept is bounded by ``max_items``. Header keys are read until a multi-line comment begins, and each block's own keys replace
    an outer one's.
    """

    max_items: int
    #: Which items to keep (an extraction's selection, or none at all for :class:`Children`); ``None`` keeps every one.
    wanted: Wanted | Children | None = None
    #: The listing is the Windows 7-Zip's of a tar under :data:`BYTE_NAMES_CODE_PAGE`: each item also gets its stored bytes.
    byte_names: bool = False
    #: The items that are (or would be) kept, those past ``max_items`` included.
    matched: int = 0
    header: dict[bytes, bytes] = field(default_factory=dict)
    items: list[dict[bytes, bytes]] = field(default_factory=list)
    version: str | None = None
    #: More items than ``max_items`` follow the separator; the rest were not kept.
    truncated: bool = False
    _in_items: bool = False
    #: Set by an empty ``Comment = ``: the comment's lines follow, and the header takes no line until the items begin.
    _in_comment: bool = False
    _item: dict[bytes, bytes] = field(default_factory=dict)
    _pending: bytes = b""

    def feed(self, chunk: bytes) -> bool:
        """Take the next bytes of standard output; always ``True``, as the whole output is read."""
        *lines, self._pending = (self._pending + chunk).split(b"\n")
        for line in lines:
            self._line(line.removesuffix(b"\r"))
        return True

    def close(self) -> None:
        """The output has ended: take a last line without a newline, and the item no blank line closed."""
        if self._pending:
            self._line(self._pending.removesuffix(b"\r"))
            self._pending = b""
        self._end_item()

    def _line(self, line: bytes) -> None:
        if line == _SEPARATOR:
            self._in_comment = False
            self._in_items, self.truncated = True, False
            self.items, self._item, self.matched = [], {}, 0
            if self.wanted is not None:
                self.wanted.reset()
            return
        if self._in_items:
            if not line:
                self._end_item()
                return
            key, found, value = line.partition(b" = ")
            if found:
                self._item[key] = value
            return
        self._header_line(line)

    def _header_line(self, line: bytes) -> None:
        """A line before the items: the archive's header, frozen once its comment starts (ADR-0242)."""
        if self._in_comment:
            # The comment is the archive's own text, ``--`` included; the header is complete before it.
            return
        if self.version is None and (match := _VERSION.search(line)):
            self.version = match.group(1).decode()
        if line == b"--":
            self.header = {}
            return
        key, found, value = line.partition(b" = ")
        if found:
            self.header[key] = value
            if key == b"Comment" and not value:
                self._in_comment = True

    def _end_item(self) -> None:
        if not self._item:
            return
        if self.byte_names:
            self._item[_STORED_PATH] = stored_bytes(self._item.get(b"Path", b""), is_path=True)
            if link := next((self._item[key] for key in _LINK_KEYS if self._item.get(key)), None):
                self._item[_STORED_LINK] = stored_bytes(link, is_path=False)
        if self.wanted is not None and not self.wanted.take(self._item):
            self._item = {}
            return
        self.matched += 1
        if len(self.items) >= self.max_items:
            self.truncated = True
        else:
            self.items.append(self._item)
        self._item = {}

    @property
    def format(self) -> str | None:
        value = self.header.get(b"Type")
        return None if value is None else value.decode("utf-8", "replace")


#: Whether the 7-Zip that prints the listing is the Windows one, which puts ``\`` between the names of a path. Elsewhere a ``\``
#: is part of a name.
_WINDOWS = sys.platform == "win32"


def shown_item_name(raw: bytes, encoding: str | None) -> tuple[str, str | None, bool]:
    """:func:`decode_name` of a name in a listing, with ``/`` between the names of a path on every platform (06章「7-Zip」)."""
    name, path_hex, exact = decode_name(raw, encoding)
    return (name.replace("\\", "/") if _WINDOWS else name), path_hex, exact


def item_name(item: dict[bytes, bytes], encoding: str | None) -> tuple[str, str | None, bool]:
    r""":func:`decode_name` of an item's name: from the stored bytes when the listing gives them, else from the name as printed.

    Stored bytes are read as Linux reads them: ``/`` alone separates, and a ``\`` is part of the name.
    """
    if (stored := item.get(_STORED_PATH)) is not None:
        return decode_name(stored, encoding)
    return shown_item_name(item[b"Path"], encoding)


def _link_name(item: dict[bytes, bytes], encoding: str | None) -> str | None:
    if (stored := item.get(_STORED_LINK)) is not None:
        return decode_name(stored, encoding)[0]
    link = next((item[key] for key in _LINK_KEYS if item.get(key)), None)
    return shown_item_name(link, encoding)[0] if link else None


def decode_name(raw: bytes, encoding: str | None) -> tuple[str, str | None, bool]:
    """``(name, path_hex, exact)`` of a stored name (06章「名前の文字コード」).

    A name that is UTF-8 is itself. Any other keeps its bytes as hexadecimal, and is read in ``encoding`` when that decodes it;
    ``exact`` is ``False`` when it had to be shown with replacement characters, and such a name is never written to disk.
    """
    try:
        return raw.decode("utf-8"), None, True
    except UnicodeDecodeError:
        pass
    if encoding is not None:
        try:
            return raw.decode(encoding), raw.hex(), True
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", "replace"), raw.hex(), False


def entry_type(item: dict[bytes, bytes]) -> str:
    """``file`` / ``directory`` / ``symlink`` / ``hardlink`` / ``device`` / ``fifo``, from the link fields and the Unix mode."""
    if item.get(b"Symbolic Link"):
        return "symlink"
    if item.get(b"Hard Link") or item.get(b"Copy Link"):
        return "hardlink"
    attributes = _text(item.get(b"Attributes") or item.get(b"Mode")) or ""
    mode = _UNIX_MODE.search(attributes)
    if mode is not None and mode.group(1) != "-":
        return _MODE_TYPES[mode.group(1)]
    if item.get(b"Folder") == b"+" or (b"Folder" not in item and attributes.startswith("D")):
        return "directory"
    return "file"


def zone_known(archive_format: str | None, item: dict[bytes, bytes]) -> bool:
    """Whether the item's times are stored with their zone, so that they may be given as UTC (06章「時刻」)."""
    if archive_format == "zip":
        return any(token in {b"NTFS", b"UX"} or token.startswith(b"UT") for token in item.get(b"Characteristics", b"").split())
    return archive_format in _ZONED_FORMATS


def _timestamp(value: bytes | None) -> str | None:
    """ISO 8601 UTC of a time ``-slmu`` printed, or ``None`` for none or one that is no four-digit year."""
    match = None if value is None else _TIME.fullmatch(value)
    if match is None:
        return None
    fraction = (match.group(3) or b"")[:_FRACTION_CHARS]
    return f"{match.group(1).decode()}T{match.group(2).decode()}{fraction.decode()}Z"


def wall_clock(value: bytes | None) -> str | None:
    """``YYYY-MM-DD HH:MM:SS`` as stored, for a time whose zone nobody knows."""
    match = None if value is None else _TIME.fullmatch(value)
    return None if match is None else f"{match.group(1).decode()} {match.group(2).decode()}"


def _integer(value: bytes | None) -> int | None:
    return int(value) if value is not None and value.isdigit() else None


def _text(value: bytes | None) -> str | None:
    return value.decode("utf-8", "replace") if value else None


def default_name(input_name: str) -> str:
    """The name of the one item of a compressed file that stores none: the input's name without its last extension."""
    stem, dot, _extension = input_name.rpartition(".")
    return stem if dot and stem else input_name


def records(listing: Listing, *, input_name: str, name_encoding: str | None, local_times: list[bytes | None] | None = None) -> list[dict[str, Any]]:
    """The record of each item, for :func:`atoami.runners.files.table.convert`.

    ``local_times`` is the ``Modified`` of each item from a listing without ``-slmu`` (Windows, where ``TZ`` does not apply): the
    wall clock of a time of unknown zone. Without it the printed value is the wall clock, the run's zone being UTC.
    """
    rows = []
    for index, item in enumerate(listing.items):
        if item.get(b"Path"):
            name, path_hex, _exact = item_name(item, name_encoding)
        else:
            name, path_hex, _exact = shown_item_name(default_name(input_name).encode("utf-8", "surrogateescape"), name_encoding)
        kind = entry_type(item)
        zoned = zone_known(listing.format, item)
        modified = item.get(b"Modified")
        if local_times is not None and index < len(local_times) and not zoned:
            modified = local_times[index]
        rows.append(
            {
                "path": name,
                "path_hex": path_hex,
                "is_directory": kind == "directory",
                "type": kind,
                "size": _integer(item.get(b"Size")),
                "packed_size": _integer(item.get(b"Packed Size")),
                "modified": _timestamp(item.get(b"Modified")) if zoned else None,
                "created": _timestamp(item.get(b"Created")) if zoned else None,
                "accessed": _timestamp(item.get(b"Accessed")) if zoned else None,
                "modified_local": None if zoned else wall_clock(modified),
                "attributes": _text(item.get(b"Attributes") or item.get(b"Mode")),
                "crc": _text(item.get(b"CRC")),
                "encrypted": item.get(b"Encrypted") == b"+",
                "method": _text(item.get(b"Method")),
                "link_target": _link_name(item, name_encoding),
            }
        )
    return rows


def archive_summary(listing: Listing, *, headers_encrypted: bool) -> dict[str, Any]:
    """The result's ``archive``: what the whole archive is."""
    solid = listing.header.get(b"Solid")
    return {
        "type": listing.format,
        "solid": None if solid is None else solid == b"+",
        "headers_encrypted": headers_encrypted,
        "method": _text(listing.header.get(b"Method")),
    }


def error_lines(stderr: bytes) -> list[bytes]:
    return [line.removesuffix(b"\r") for line in stderr.split(b"\n") if line.strip()]


def is_password_error(stderr: bytes) -> bool:
    """Whether 7-Zip says the password is missing or wrong (it cannot tell damaged encrypted data from a wrong one)."""
    return any(_PASSWORD_ERROR.match(line) is not None or line.endswith(_PASSWORD_ERROR_END) for line in error_lines(stderr))


def build_extract_command(executable: Path, archive: Path, names: list[str] | None, *, code_page: int | None = None) -> list[str]:
    """``7z x -so``: the contents of the items one after another on standard output; 7-Zip writes no file.

    ``names`` selects items by their stored names, with wildcards off and the case significant; ``None`` is every item, so a
    caller whose selection came out empty must not run this at all.
    """
    command = [str(executable), "x", "-so", "-bd", "-sccUTF-8", "-scsUTF-8", "-spd", "-ssc"]
    if code_page is not None:
        command.append(f"-mcp={code_page}")
    return [*command, "--", str(archive), *(names or [])]


#: Why an item of an extraction was not written, beside the rules of a list of files (``invalid_name``, ``conflict``).
UNSUPPORTED_TYPE: Final = "unsupported_type"
NOT_FOUND: Final = "not_found"
_CONFLICT: Final = "conflict"


@dataclass(frozen=True, slots=True)
class Entry:
    """One item of a listing as an extraction sees it."""

    #: The stored name as 7-Zip printed it; ``None`` for the one item of a compressed file that stores none.
    raw: bytes | None
    #: The name shown, and whether it is the stored name rather than one with replacement characters.
    name: str
    exact: bool
    kind: str
    size: int | None
    #: The CRC-32 the item's bytes must have, when the listing gives one that is of the plain bytes.
    crc: int | None
    record: dict[str, Any]


def entries(listing: Listing, rows: list[dict[str, Any]], *, name_encoding: str | None) -> list[Entry]:
    """The items of ``listing`` with their records (:func:`records` of the same listing, in the same order)."""
    # A single compressed file's size and CRC are of its last member alone, so neither is held against the stream.
    checks_crc = listing.format not in SINGLE_FILE_FORMATS
    plain_crc = listing.format in {"7z", "zip"}
    result = []
    for item, record in zip(listing.items, rows, strict=True):
        raw = item.get(b"Path")
        crc = item.get(b"CRC", b"")
        known = checks_crc and re.fullmatch(rb"[0-9A-Fa-f]{8}", crc) is not None and (plain_crc or item.get(b"Encrypted") != b"+")
        exact = raw is None or item_name(item, name_encoding)[2]
        result.append(Entry(raw, record["path"], exact, record["type"], record["size"], int(crc, 16) if known else None, record))
    return result


@dataclass(frozen=True, slots=True)
class Selection:
    """What an extraction takes: the items it concerns, those whose bytes 7-Zip is to print, and what is refused before it runs."""

    #: Every item the request selected, in the listing's order, whether or not it can be written.
    selected: list[Entry]
    #: The items whose contents the stream holds, in the listing's order; empty when 7-Zip must not be run.
    streamed: list[Entry]
    #: The stored names to give 7-Zip; ``None`` to give it none (every item).
    names: list[bytes] | None
    #: ``(name, reason)`` of what is not written, decided from the listing alone.
    refused: list[tuple[str, str]]


def names_to_check(selected: list[Entry]) -> set[bytes]:
    """The stored names of the selected items that would be given to 7-Zip, were nothing below them."""
    return {item.raw for item in selected if item.kind != "directory" and item.raw is not None}


def select(selected: list[Entry], paths: list[str] | None, *, with_children: set[bytes] | frozenset[bytes] = frozenset()) -> Selection:
    """What to print of the selected items: every item of an archive without ``paths``, else those :class:`Wanted` picked.

    7-Zip is never given a name that would also select the items below it (``with_children``, and a directory's own name).
    """
    if paths is None:
        return Selection(selected, [item for item in selected if item.kind != "directory"], None, [])
    shown = {item.name for item in selected}
    refused = [(path, NOT_FOUND) for path in dict.fromkeys(paths) if path not in shown]
    directories = {item.raw for item in selected if item.kind == "directory"}
    #: The names to give, in order and once each.
    names: dict[bytes, None] = {}
    unnamed = False
    for item in selected:
        if item.kind == "directory":
            continue
        if item.raw is None:
            unnamed = True
            continue
        if item.raw in directories or item.raw in with_children:
            refused.append((item.name, _CONFLICT))
        else:
            names[item.raw] = None
    if unnamed:
        # The one item of a compressed file that stores no name: there is nothing to name, and nothing else to take.
        return Selection(selected, [item for item in selected if item.kind != "directory"], None, refused)
    streamed = [item for item in selected if item.kind != "directory" and item.raw in names]
    return Selection(selected, streamed, list(names), refused)


class StreamError(ValueError):
    """The stream cannot be cut into the items: nothing of it can be trusted.

    ``bad`` holds the places, among the streamed items, of those whose CRC did not match, when the lengths added up.
    """

    def __init__(self, message: str, bad: tuple[int, ...] = ()) -> None:
        super().__init__(message)
        self.bad = bad


class Named:
    """Which streamed items 7-Zip names in its ``ERROR`` lines, and whether one says a password is wrong, read as standard error arrives.

    What is held is the places of selected items and one unfinished line, however much 7-Zip prints. Items of one stored name cannot
    be told apart, so each of them is taken for one line.
    """

    def __init__(self, streamed: list[Entry]) -> None:
        self._places: dict[bytes, list[int]] = {}
        for index, item in enumerate(streamed):
            if item.raw is not None:
                self._places.setdefault(item.raw, []).append(index)
        #: The one item of a compressed file that stores no name: whatever name a line gives is its.
        self._unnamed = 0 if len(streamed) == 1 and streamed[0].raw is None else None
        self.found: set[int] = set()
        self._taken: set[bytes] = set()
        #: A line said the password is missing or wrong, wherever in the diagnostics it came.
        self.password_error = False
        self._pending = b""
        self._overlong = False

    def feed(self, chunk: bytes) -> None:
        first, *rest = chunk.split(b"\n")
        self._pending += first
        for part in rest:
            if not self._overlong:
                self._line(self._pending.removesuffix(b"\r"))
            self._pending, self._overlong = part, False
        if self._overlong:
            self._pending = b""  # the rest of a line already given up: never read as the start of one
        elif len(self._pending.removesuffix(b"\r")) > _MAX_ERROR_LINE:  # a last CR may be the first half of the line's end
            self._begins_overlong(self._pending)
            self._pending, self._overlong = b"", True

    def close(self) -> None:
        if self._pending and not self._overlong:
            self._line(self._pending.removesuffix(b"\r"))
        self._pending = b""

    def _begins_overlong(self, line: bytes) -> None:
        """A line too long to be compared with a name: how it begins still says whether it is about the password."""
        self.password_error = self.password_error or _PASSWORD_ERROR.match(line) is not None

    def _line(self, line: bytes) -> None:
        if len(line) > _MAX_ERROR_LINE:
            self._begins_overlong(line)
            return
        self.password_error = self.password_error or is_password_error(line)
        if (match := _ITEM_ERROR.fullmatch(line)) is None:
            return
        # A name may end in a carriage return of its own, which the stripping above would have taken for the line's end.
        name = match.group(1)
        key = name if name in self._places else name + b"\r"
        if key in self._places:
            # Each stored name is taken once, however many lines repeat it and however many items share it. What a line names
            # does not change when it is repeated: the exact name still comes first.
            if key not in self._taken:
                self._taken.add(key)
                self.found.update(self._places[key])
        elif self._unnamed is not None:
            self.found.add(self._unnamed)


def unreadable_failures(streamed: list[Entry], places: set[int], password: str | None) -> dict[str, Any] | None:
    """``dump_failures`` of the items at ``places``: one per value of ``path``, in the listing's order; ``None`` for none.

    Values are gathered and counted before they are changed for showing (a password replaced, then cut at 1,024 characters).
    """
    paths = list(dict.fromkeys(streamed[index].name for index in sorted(places)))
    if not paths:
        return None
    targets = [{"name": shown_name(path, password), "reason": UNREADABLE} for path in paths[:MAX_FAILURE_TARGETS]]
    return {"count": len(paths), "targets": targets, "tool_messages": []}


def shown_name(name: str, password: str | None) -> str:
    """A member's name as a record may hold it: the request's password replaced wherever the name spells it, then cut."""
    return (name.replace(password, "<password>") if password else name)[:MAX_NAME_CHARS]


class Splitter:
    """Cut the one ``x -so`` stream into the items it holds, in order, and check what can be checked.

    ``sink(index, data)`` gets the bytes of the item at ``index`` of ``items``. A compressed file that is one item takes the whole
    stream; otherwise each item takes its listed size. ``total`` counts every byte, written or not.
    """

    def __init__(self, items: list[Entry], sink: Callable[[int, bytes], None], *, single_file: bool) -> None:
        self._items = items
        self._sink = sink
        self._whole = single_file and len(items) == 1
        if not self._whole and any(item.size is None for item in items):
            msg = "the listing gives no size for an item, so the output cannot be cut into the items"
            raise StreamError(msg)
        self._index = 0
        self._taken = 0
        self._crc = 0
        self._bad: list[int] = []
        self.total = 0

    def feed(self, data: bytes) -> None:
        view = memoryview(data)
        self.total += len(view)
        if self._whole:
            self._sink(0, bytes(view))
            return
        while view:
            self._skip_finished()
            if self._index >= len(self._items):
                msg = "7-Zip printed more than the listed sizes of the items"
                raise StreamError(msg)
            size = self._items[self._index].size or 0
            part = view[: size - self._taken]
            view = view[len(part) :]
            self._sink(self._index, bytes(part))
            self._crc = zlib.crc32(part, self._crc)
            self._taken += len(part)

    def _skip_finished(self) -> None:
        while self._index < len(self._items) and self._taken == (self._items[self._index].size or 0):
            item = self._items[self._index]
            if item.crc is not None and item.crc != self._crc:
                self._bad.append(self._index)
            self._index, self._taken, self._crc = self._index + 1, 0, 0

    def finish(self) -> None:
        """Refuse a stream that ended short of the items, or whose bytes are not what the listing's checksums say."""
        if self._whole:
            return
        self._skip_finished()
        if self._index < len(self._items):
            msg = "7-Zip printed less than the listed sizes of the items"
            raise StreamError(msg)
        if self._bad:
            msg = "an item's CRC does not match the bytes 7-Zip printed for it"
            raise StreamError(msg, tuple(self._bad))


def derivation_row(entry: Entry, *, length: int, sha256: str, file_output: str) -> dict[str, Any]:
    """The row of one written file: the file, and what the archive says of the item."""
    return {"length": length, "sha256": sha256, "file_output": file_output, **{name: entry.record[name] for name in _ITEM_COLUMNS}}
