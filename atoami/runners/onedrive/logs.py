# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""OneDrive activity log (ODL) runner (docs/design/10-normalized-schema.md 10.14, ADR-0295).

The file format and the de-obfuscation follow ydkhatri/OneDrive's ``odl.py`` (MIT License, Copyright (c) 2022 Yogesh
Khatri; see THIRD_PARTY_NOTICES.md). Every record becomes a row. Keys and maps are never written to rows or warnings.
"""

from __future__ import annotations

import base64
import io
import json
import struct
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from typing import TYPE_CHECKING

from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

from atoami.core.operation_control import raise_if_canceled
from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.onedrive.files import E_INVALID, Notes, account_of, artifact_files, relative
from atoami.runners.tool_exec import require_input_path
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

W_LOG_UNREADABLE = "W_ONEDRIVE_LOG_UNREADABLE"
W_LOG_TRUNCATED = "W_ONEDRIVE_LOG_TRUNCATED"
W_KEY_UNREADABLE = "W_ONEDRIVE_KEY_UNREADABLE"

LOG_SUFFIXES = (".odl", ".odlgz", ".odlsent", ".aodl")
KEYSTORE = "general.keystore"
STRING_MAP = "obfuscationstringmap.txt"

_SIGNATURE = b"EBFGONED"
_HEADER_SIZE = 0x100
_RECORD_SIGNATURE = b"\xcc\xdd\xee\xff"
_GZIP = b"\x1f\x8b\x08"
_V2 = struct.Struct("<4sIQII20sIII")
_V3 = struct.Struct("<4sHHQIIII")
_V3_NO_CONTEXT = 24
_DELIMITERS = frozenset(":\\.@%#&*|{}!?<>;~()/\"'")
_MIN_TOKEN = 22


class _TruncatedError(Exception):
    """The records stop before the end of the file does."""


def _records(data: bytes, version: int) -> Iterator[tuple[int, int, bytes, bytes]]:
    """(timestamp in ms, header flag, context data, payload) of each record."""
    header = _V3 if version == 3 else _V2  # noqa: PLR2004 -- the format's version
    offset = 0
    while offset < len(data):
        if not any(data[offset : offset + header.size]) and not any(data[offset:]):
            return  # zero padding
        if len(data) - offset < header.size or data[offset : offset + 4] != _RECORD_SIGNATURE:
            raise _TruncatedError
        fields = header.unpack_from(data, offset)
        offset += header.size
        context = b""
        if version == 3:  # noqa: PLR2004
            _, context_length, flag, timestamp, _, _, length, _ = fields
            skip = context_length or _V3_NO_CONTEXT
        else:
            _, flag, timestamp, _, _, _, _, length, _ = fields
            context_length, skip = 0, 0
        if length < skip or offset + length > len(data):
            raise _TruncatedError
        if context_length:
            context = data[offset : offset + context_length]
        yield timestamp, flag, context, data[offset + skip : offset + length]
        offset += length


def _string(payload: bytes, offset: int) -> tuple[str, int]:
    """A length-prefixed string and the offset after it."""
    if offset + 4 > len(payload):
        return "", len(payload)
    (length,) = struct.unpack_from("<I", payload, offset)
    end = offset + 4 + length
    if end > len(payload):
        return "", len(payload)
    return payload[offset + 4 : end].decode("utf-8", errors="replace"), end


def parameter_strings(data: bytes) -> list[str]:
    """The length-prefixed strings of the parameter area; numbers and structures between them are skipped."""
    found: list[str] = []
    offset = 0
    while offset + 4 <= len(data):
        (length,) = struct.unpack_from("<I", data, offset)
        if 2 <= length <= len(data) - offset - 4:  # noqa: PLR2004 -- one byte after a small integer is noise
            try:
                text = data[offset + 4 : offset + 4 + length].decode("utf-8").rstrip("\r\n")
            except UnicodeDecodeError:
                text = ""
            if text and all(character.isprintable() or character in "\t\r\n" for character in text):
                found.append(text)
                offset += 4 + length
                continue
        offset += 1
    return found


def _tokens(text: str) -> Iterator[tuple[bool, str]]:
    """``text`` split into words and runs of delimiters."""
    start = 0
    for index in range(1, len(text) + 1):
        if index == len(text) or (text[index] in _DELIMITERS) != (text[start] in _DELIMITERS):
            yield text[start] not in _DELIMITERS, text[start:index]
            start = index


@dataclass(slots=True)
class Deobfuscator:
    """The key and the string map that apply to one log folder."""

    key: bytes | None = None
    encoding: str = "utf-16-le"
    words: dict[str, str] = field(default_factory=dict)
    decrypt: Callable[[str], str | None] = field(init=False)

    def __post_init__(self) -> None:
        self.decrypt = lru_cache(maxsize=65536)(self._decrypt)

    @property
    def state(self) -> str:
        return "+".join(name for name, present in (("keystore", self.key), ("map", self.words)) if present) or "none"

    def _decrypt(self, word: str) -> str | None:
        if self.key is None or len(word) < _MIN_TOKEN or len(word) % 4 == 1:
            return None
        padded = word.replace("_", "/").replace("-", "+") + "=" * (-len(word) % 4)
        try:
            data = base64.b64decode(padded, validate=True)
            if len(data) % AES.block_size:
                return None
            cipher = AES.new(self.key, AES.MODE_CBC, iv=bytes(AES.block_size))
            return unpad(cipher.decrypt(data), AES.block_size).decode(self.encoding) or None
        except ValueError:
            return None

    def reveal(self, text: str) -> str:
        out = []
        for is_word, part in _tokens(text):
            plain = (self.decrypt(part) or self.words.get(part)) if is_word else None
            out.append(part if plain is None else plain)
        return "".join(out)


def _key_text(path: Path) -> str:
    """The file in UTF-16LE, as Windows writes it, or UTF-8."""
    data = path.read_bytes()
    if data.startswith(b"\xff\xfe"):
        return data[2:].decode("utf-16-le")
    if len(data) >= 4 and data[0] and not data[1] and data[2] and not data[3]:  # noqa: PLR2004
        return data.decode("utf-16-le")
    return data.decode("utf-8-sig")


def read_keystore(path: Path) -> tuple[bytes, str]:
    """The AES key and the encoding of the plain text."""
    value = json.loads(_key_text(path))[0]["Key"]
    key = base64.b64decode(value)
    AES.new(key, AES.MODE_CBC, iv=bytes(AES.block_size))  # rejects a key of the wrong length here
    return key, "utf-32-le" if value.endswith("\\u0000\\u0000") else "utf-16-le"


def read_string_map(path: Path) -> dict[str, str]:
    """``ObfuscationStringMap.txt``: the distinct values of each word joined by ``|``."""
    values: dict[str, list[str]] = {}
    last: list[str] | None = None
    for line in _key_text(path).splitlines():
        terms = line.split("\t")
        if len(terms) == 2:  # noqa: PLR2004 -- word and value
            last = values.setdefault(terms[0], [])
            last.append(terms[1])
        elif last:
            last[-1] += "\n" + line
    return {word: "|".join(dict.fromkeys(found)) for word, found in values.items()}


def _open_log(path: Path) -> tuple[bytes, int, bytes, bool] | str:
    """(file content, version, record bytes, cut off) of a log, or why it cannot be read."""
    try:
        content = path.read_bytes()
    except OSError:
        return "a log file could not be read"
    if len(content) < _HEADER_SIZE or not content.startswith(_SIGNATURE):
        return "a file has no ODL header"
    (version,) = struct.unpack_from("<I", content, len(_SIGNATURE))
    if version not in (2, 3):
        return f"ODL version {version} is not supported"
    body = content[_HEADER_SIZE:]
    if not body.startswith(_GZIP):
        return content, version, body, False
    stream = zlib.decompressobj(31)
    try:
        # In chunks, so that what precedes the end of a cut-off file is kept.
        body = b"".join(stream.decompress(chunk) for chunk in iter(io.BytesIO(body).read1, b""))
    except zlib.error:
        return "a log could not be decompressed"
    return content, version, body, not stream.eof


class OneDriveLogsRunner(BaseRunner):
    """Reads the ``.odl``, ``.odlgz``, ``.odlsent`` and ``.aodl`` files into onedrive_logs."""

    supported_artifact_types = (ArtifactType.ONEDRIVE_DIR,)
    merge_operation = "onedrive logs merge"

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        del tool_path  # read in-process
        require_input_path(artifact_path, "onedrive_dir")
        notes = Notes()
        files = artifact_files(artifact_path, lambda name: name.endswith(LOG_SUFFIXES))
        read: list[str] = []
        records = self._log_rows(context, artifact_path, files, notes, read)

        def all_rows() -> Iterator[dict[str, object]]:
            yield from records
            if files and not read:
                msg = f"{E_INVALID}: none of the {len(files)} log files in {artifact_path} could be read; first: {relative(files[0], artifact_path)}"
                raise RuntimeError(msg)
            notes.flush(context, self.source_name)

        return self._merge_and_export(context=context, incoming=all_rows())

    def _log_rows(
        self,
        context: RunContext,
        artifact_path: Path,
        files: list[Path],
        notes: Notes,
        read: list[str],
    ) -> Iterator[dict[str, object]]:
        keys = self._deobfuscators(artifact_path, files, notes)
        for path in files:
            raise_if_canceled(f"reading {path.name}")
            source_file = relative(path, artifact_path)
            common = {
                "_source": self.source_name,
                "_artifact_id": context.artifact_id,
                "_host_id": context.host_id,
                "action": None,
                "account": account_of(path),
                "log_type": path.name.split("-", 1)[0],
                "source_file": source_file,
            }
            for row in self._file_rows(path, source_file, keys[path.parent], notes, read):
                yield {**common, **row}

    @staticmethod
    def _deobfuscators(artifact_path: Path, files: list[Path], notes: Notes) -> dict[Path, Deobfuscator]:
        """A key from the folder itself; a map from the folder or else from another log folder of the same user."""
        maps: dict[Path, dict[str, str]] = {}
        keystores: dict[Path, tuple[bytes, str]] = {}
        for path in artifact_files(artifact_path, lambda name: name in (KEYSTORE, STRING_MAP)):
            try:
                if path.name.lower() == KEYSTORE:
                    keystores[path.parent] = read_keystore(path)
                else:
                    maps[path.parent] = read_string_map(path)
            except (OSError, ValueError, LookupError, TypeError):
                notes.add(W_KEY_UNREADABLE, f"{path.name} could not be read", relative(path, artifact_path))

        def user_of(folder: Path) -> Path:
            """The ``logs`` folder above ``folder``, one per user and collection."""
            return next((parent for parent in (folder, *folder.parents) if parent.name.lower() == "logs"), folder)

        found = {}
        for folder in {path.parent for path in files}:
            key, encoding = keystores.get(folder, (None, "utf-16-le"))
            words = maps.get(folder) or next((words for other, words in sorted(maps.items()) if user_of(other) == user_of(folder)), {})
            found[folder] = Deobfuscator(key, encoding, words)
        return found

    @staticmethod
    def _file_rows(path: Path, source_file: str, keys: Deobfuscator, notes: Notes, read: list[str]) -> Iterator[dict[str, object]]:
        opened = _open_log(path)
        if isinstance(opened, str):
            notes.add(W_LOG_UNREADABLE, opened, source_file)
            return
        content, version, body, truncated = opened
        read.append(source_file)

        def header_text(start: int) -> str:
            return content[start : start + 0x40].split(b"\x00", 1)[0].decode("utf-8", errors="replace")

        versions = {"onedrive_version": header_text(0x1C), "windows_version": header_text(0x5C)}
        try:
            for index, (milliseconds, flag, context, payload) in enumerate(_records(body, version)):
                raise_if_canceled("reading a OneDrive log")
                code_file, offset = _string(payload, 0)
                flags = struct.unpack_from("<I", payload, offset)[0] if offset + 4 <= len(payload) else None
                function, offset = _string(payload, offset + 4)
                stored = parameter_strings(payload[offset:])
                shown = [keys.reveal(value) for value in stored]
                details = {"flags": flags, "header_flag": flag}
                if context:
                    details["context_data"] = context.hex()
                try:
                    moment = datetime.fromtimestamp(milliseconds / 1000, tz=UTC) if milliseconds else None
                except (OverflowError, OSError, ValueError):
                    moment = None
                    details["timestamp_raw"] = milliseconds
                yield {
                    "record_index": index,
                    "timestamp": moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{milliseconds % 1000:03d}Z" if moment else None,
                    "timestamp_unix_ms": milliseconds if moment else None,
                    "code_file": code_file,
                    "function": function,
                    "params": json.dumps(shown, ensure_ascii=False),
                    "params_raw": json.dumps(stored, ensure_ascii=False) if shown != stored else None,
                    "key_state": keys.state,
                    "details": json.dumps(details, separators=(",", ":")),
                    **versions,
                }
        except _TruncatedError:
            truncated = True
        if truncated:
            notes.add(W_LOG_TRUNCATED, "a log ends in the middle of its records", source_file)
