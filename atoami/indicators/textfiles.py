# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The text files of a file collection as blocks of whole lines (docs/mcp/06-evidence-access.md「テキストのファイルの走査」).

gzip, bzip2 and xz files are decompressed while they are read, with the standard library and in bounded pieces, so that the limits
hold before the output grows. The bytes read from the file are hashed on the way, which is what shows that the bytes searched are
the bytes that were verified.
"""

from __future__ import annotations

import bz2
import hashlib
import lzma
import tarfile
import zlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, BinaryIO, Protocol

from atoami.mcp.evidence_text import SAMPLE_BYTES, classify

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

MAX_DECOMPRESSED_BYTES = 8 * 1024**3
MAX_XZ_MEMORY = 512 * 1024**2
MAX_LINE_BYTES = 64 * 1024**2
#: The most bytes of whole lines in one block (one longer line is a block of its own).
BLOCK_BYTES = 8 * 1024**2
_PIECE = 64 * 1024
_OUTPUT_PIECE = 1024 * 1024

_GZIP = b"\x1f\x8b"
_BZIP2 = b"BZh"
_XZ = b"\xfd7zXZ\x00"
_ARCHIVES = (b"PK\x03\x04", b"PK\x05\x06", b"7z\xbc\xaf\x27\x1c", b"Rar!\x1a\x07")
_TAR_MAGIC_AT = 257
_NEWLINE = {"utf-8": b"\n", "utf-16le": b"\n\x00", "utf-16be": b"\x00\n", "cp932": b"\n"}

ARCHIVE = "archive"
BINARY = "binary"
TEXT = "text"
DECOMPRESS_FAILED = "decompress_failed"
DECOMPRESS_LIMIT = "decompress_limit"
LINE_TOO_LONG = "line_too_long"


class _Decompressor(Protocol):
    @property
    def eof(self) -> bool: ...
    def take(self, data: bytes) -> tuple[bytes, bool]:
        """Output of at most one bounded piece, and whether more can be had without more input."""
        ...

    def rest(self) -> bytes:
        """Input that follows the end of the stream."""
        ...


class _Gzip:
    def __init__(self) -> None:
        self._inner = zlib.decompressobj(wbits=31)

    @property
    def eof(self) -> bool:
        return self._inner.eof

    def take(self, data: bytes) -> tuple[bytes, bool]:
        output = self._inner.decompress(self._inner.unconsumed_tail + data, _OUTPUT_PIECE)
        return output, not self._inner.eof and (bool(self._inner.unconsumed_tail) or len(output) == _OUTPUT_PIECE)

    def rest(self) -> bytes:
        return self._inner.unused_data


class _Buffered:
    """``bz2`` and ``lzma`` decompressors, which keep their unread input themselves."""

    def __init__(self, inner: bz2.BZ2Decompressor | lzma.LZMADecompressor) -> None:
        self._inner = inner

    @property
    def eof(self) -> bool:
        return self._inner.eof

    def take(self, data: bytes) -> tuple[bytes, bool]:
        output = self._inner.decompress(data, _OUTPUT_PIECE)
        return output, not self._inner.eof and not self._inner.needs_input

    def rest(self) -> bytes:
        return self._inner.unused_data


def _decompressor(head: bytes) -> tuple[bytes, Callable[[], _Decompressor]] | None:
    """The magic and the decompressor of the single-file compression ``head`` begins with, if any."""
    if head.startswith(_GZIP):
        return _GZIP, _Gzip
    if head.startswith(_BZIP2) and head[3:4].isdigit():
        return _BZIP2, lambda: _Buffered(bz2.BZ2Decompressor())
    if head.startswith(_XZ):
        return _XZ, lambda: _Buffered(lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=MAX_XZ_MEMORY))
    return None


class _ContentError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def is_archive(head: bytes) -> bool:
    return head.startswith(_ARCHIVES) or _is_tar(head)


def _is_tar(head: bytes) -> bool:
    """Whether ``head`` begins with a tar header: the magic, and the checksum, which a text that only says "ustar" there has not."""
    if head[_TAR_MAGIC_AT : _TAR_MAGIC_AT + 5] != b"ustar":
        return False
    try:
        tarfile.TarInfo.frombuf(head[: tarfile.BLOCKSIZE], "utf-8", "surrogateescape")
    except tarfile.HeaderError:
        return False
    return True


@dataclass(slots=True)
class Block:
    """Whole lines of a text: the number of the first (from 1), where it begins in the (decompressed) content, and the bytes."""

    first_line: int
    offset: int
    data: bytes

    def lines(self, newline: bytes) -> list[tuple[int, int, bytes]]:
        """``(line number, offset, bytes without the line end)`` of each line."""
        found: list[tuple[int, int, bytes]] = []
        start = 0
        number = self.first_line
        while start < len(self.data):
            end = _line_end(self.data, newline, start)
            line = self.data[start:] if end < 0 else self.data[start:end]
            found.append((number, self.offset + start, line))
            start = len(self.data) if end < 0 else end + len(newline)
            number += 1
        return found


def _line_end(data: bytes | bytearray, newline: bytes, start: int) -> int:
    """The index of the first line end at or after ``start`` that sits on a code unit of ``data``, which begins on one."""
    index = data.find(newline, start)
    while index >= 0 and index % len(newline):
        index = data.find(newline, index + 1)
    return index


def _last_line_end(data: bytes, newline: bytes) -> int:
    index = data.rfind(newline)
    while index >= 0 and index % len(newline):
        index = data.rfind(newline, 0, index + len(newline) - 1)
    return index


@dataclass(slots=True)
class _Cursor:
    """Where the cutting of blocks stands: what is read and not yet cut, and the place of its first byte."""

    buffer: bytearray
    offset: int
    newline: bytes
    line: int = 1
    #: Inside a line that is too long to search, whose end has not been read yet.
    skipping: bool = False

    def take(self, length: int) -> bytes:
        data = bytes(self.buffer[:length])
        del self.buffer[:length]
        self.offset += length
        return data

    def pass_long_line(self) -> bool:
        """Drop what is buffered of the long line; whether its end was among it."""
        end = _line_end(self.buffer, self.newline, 0)
        if end < 0:
            self.take(len(self.buffer) - len(self.buffer) % len(self.newline))
            return False
        self.take(end + len(self.newline))
        self.line += 1
        self.skipping = False
        return True


class TextFileReader:
    """One file read once, from the first byte to the last: what it is, its blocks of lines, and what went wrong.

    :meth:`open` reads enough to say what the file is (``kind``); :meth:`blocks` yields its lines when it is text; :meth:`finish`
    reads whatever is left of the file and returns the sha256 of its bytes.
    """

    def __init__(self, handle: BinaryIO, check: Callable[[], None]) -> None:
        self._handle = handle
        self._check = check
        self._digest = hashlib.sha256()
        self._content: Iterator[bytes] = iter(())
        self._head = b""
        self._failed: str | None = None
        self.kind = BINARY
        self.compressed = False
        self.charset = "utf-8"
        self.bom_length = 0
        self.problem: str | None = None

    def _read(self, size: int) -> bytes:
        self._check()
        data = self._handle.read(size)
        self._digest.update(data)
        return data

    def open(self) -> None:
        first = self._read(_PIECE)
        compression = _decompressor(first)
        self.compressed = compression is not None
        self._content = self._plain(first) if compression is None else self._decompressed(first, *compression)
        head = bytearray()
        for piece in self._guarded():
            head += piece
            if len(head) >= SAMPLE_BYTES:
                break
        self._head = bytes(head)
        if is_archive(self._head):
            self.kind = ARCHIVE
            return
        sample = self._head[:SAMPLE_BYTES]
        # The classification only asks whether the sample is the whole content.
        verdict = classify(sample, len(sample) if len(self._head) <= SAMPLE_BYTES else SAMPLE_BYTES + 1) if sample or not self._failed else None
        if verdict is not None and verdict.is_text and verdict.charset is not None:
            self.kind, self.charset, self.bom_length = TEXT, verdict.charset, verdict.bom_length
            self.problem = self._failed
        else:
            # Not shown to be a binary when it stopped before the sample was whole, so it is not passed over as one.
            self.problem = self._failed if len(self._head) < SAMPLE_BYTES else None

    @property
    def newline(self) -> bytes:
        return _NEWLINE[self.charset]

    def _plain(self, first: bytes) -> Iterator[bytes]:
        data = first
        while data:
            yield data
            data = self._read(_OUTPUT_PIECE)

    def _decompressed(self, first: bytes, magic: bytes, create: Callable[[], _Decompressor]) -> Iterator[bytes]:
        total = 0
        pending = first
        while pending:
            stream = create()
            data, pending = pending, b""
            while not stream.eof:
                try:
                    output, more = stream.take(data)
                except lzma.LZMAError as exc:
                    # A valid stream that needs more memory than allowed is over a limit, not damaged.
                    raise _ContentError(DECOMPRESS_LIMIT if "Memory usage limit" in str(exc) else DECOMPRESS_FAILED) from None
                except (zlib.error, OSError, EOFError, MemoryError):
                    raise _ContentError(DECOMPRESS_FAILED) from None
                data = b""
                if output:
                    allowed = MAX_DECOMPRESSED_BYTES - total
                    total += len(output)
                    if len(output) > allowed:
                        if allowed:
                            yield output[:allowed]  # what is within the limit is searched
                        raise _ContentError(DECOMPRESS_LIMIT)
                    yield output
                self._check()
                if not more and not stream.eof:
                    data = self._read(_PIECE)
                    if not data:
                        raise _ContentError(DECOMPRESS_FAILED)  # cut off before the end of the stream
            pending = self._next_stream(stream.rest(), magic)

    def _next_stream(self, rest: bytes, magic: bytes) -> bytes:
        """What follows the end of a stream, its NUL padding skipped: the next stream, or ``b""`` at the end of the file."""
        padding = 0
        while True:
            stripped = rest.lstrip(b"\0")
            padding += len(rest) - len(stripped)
            rest = stripped
            if len(rest) >= len(magic):
                break
            data = self._read(_PIECE)
            if not data:
                break
            rest += data
        # xz pads in multiples of four bytes; gzip by any number; bzip2 not at all.
        if (magic == _XZ and padding % 4) or (magic == _BZIP2 and padding):
            raise _ContentError(DECOMPRESS_FAILED)
        if rest and not rest.startswith(magic):
            raise _ContentError(DECOMPRESS_FAILED)
        return rest

    def _guarded(self) -> Iterator[bytes]:
        """The content from where the last reading stopped up to where it fails, the reason kept.

        It takes the pieces one by one, so that a caller that stops early (:meth:`open`) does not close the content.
        """
        while True:
            try:
                piece = next(self._content)
            except StopIteration:
                return
            except _ContentError as exc:
                self._failed = exc.reason
                return
            yield piece

    def blocks(self) -> Iterator[Block]:
        """The lines of a text file. A line the content breaks off in is left out, as is one over :data:`MAX_LINE_BYTES`."""
        cursor = _Cursor(bytearray(self._head[self.bom_length :]), self.bom_length, self.newline)
        pieces = self._guarded()
        ended = False
        while not ended:
            piece = next(pieces, None)
            if piece is None:
                ended = True
            else:
                cursor.buffer += piece
            if cursor.skipping and not cursor.pass_long_line():
                continue
            while (block := self._cut(cursor, ended=ended)) is not None:
                yield block
        if self._failed is not None:
            self.problem = self._failed

    def _cut(self, cursor: _Cursor, *, ended: bool) -> Block | None:
        """The next block of whole lines of what is buffered, or ``None`` until there is more (or nothing is left)."""
        newline = cursor.newline
        while cursor.buffer and (ended or len(cursor.buffer) >= BLOCK_BYTES):
            end = _last_line_end(bytes(cursor.buffer[:BLOCK_BYTES]), newline)
            if end < 0:
                end = _line_end(cursor.buffer, newline, 0)
            if end >= 0:
                length = end + len(newline)
            elif len(cursor.buffer) > MAX_LINE_BYTES:
                self.problem = LINE_TOO_LONG
                cursor.skipping = True
                return None
            elif not ended:
                return None
            elif self._failed is not None:
                cursor.buffer.clear()  # the content broke off inside this line
                return None
            else:
                length = len(cursor.buffer)
            if length > MAX_LINE_BYTES:
                self.problem = LINE_TOO_LONG
                cursor.take(length)
                cursor.line += 1
                continue
            first_line, offset = cursor.line, cursor.offset
            block = Block(first_line, offset, cursor.take(length))
            cursor.line += block.data.count(newline) if len(newline) == 1 else len(block.lines(newline))
            return block
        return None

    def finish(self) -> str:
        """The sha256 of the file's bytes, what the reading left unread included."""
        while self._read(_OUTPUT_PIECE):
            pass
        return self._digest.hexdigest()


def read_text_file(path: Path, check: Callable[[], None]) -> tuple[TextFileReader, BinaryIO]:
    """An opened reader of ``path``; the caller closes the handle."""
    handle = path.open("rb")
    try:
        reader = TextFileReader(handle, check)
        reader.open()
    except BaseException:
        handle.close()
        raise
    return reader, handle
