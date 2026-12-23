# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What a ``speakeasy.emulate`` derivation registers: the code a sample built and ran, and the files it wrote (ADR-0200, decisions 4, 5 and 8).

A report's contents (``data``) are zlib and Base64, keyed by the SHA-256 of what they inflate to, and are used only when the declared
size and that hash agree. The zip of dropped files is laid out by speakeasy in one way, which is checked, and its central directory
counted by this module, before ``zipfile`` is handed the file, since ``zipfile`` reads records up to the directory's size and not the
end record's count. One budget counts every byte inflated and every byte read from the zip, written or not. Nothing here runs a process.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import json
import ntpath
import re
import struct
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from atoami.runners.memory.adhoc import AdhocJobFailure

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

E_ADHOC_DUMP_TOO_LARGE: Final = "E_ADHOC_DUMP_TOO_LARGE"
MANIFEST_NAME: Final = "speakeasy_manifest.json"
DYNAMIC_CODE: Final = "dynamic_code"
DROPPED_FILE: Final = "dropped_file"
UNMATCHED: Final = "unmatched"
INCONSISTENT: Final = "inconsistent"
#: The most failure targets listed (``count`` is all of them), as for the other dumps, and the longest guest path one shows.
MAX_FAILURE_TARGETS: Final = 100
MAX_GUEST_PATH_CHARS: Final = 1024
#: A received chunk shorter than this is not used to recognise speakeasy's own answers: short byte strings occur by chance (ADR-0200, decision 5).
MIN_RECEIVED_CHUNK: Final = 8

_EOCD = struct.Struct("<4s4H2LH")
_EOCD_SIGNATURE: Final = b"PK\x05\x06"
_RECORD_SIGNATURE: Final = b"PK\x01\x02"
_RECORD_FIXED: Final = 46
_ZIP64_EXTRA: Final = 1
#: What a 16-bit count and a 32-bit offset hold when the real value is in a ZIP64 record.
_ZIP64_COUNT: Final = 0xFFFF
_ZIP64_OFFSET: Final = 0xFFFFFFFF
_STORED, _DEFLATED = 0, 8
_COPY_CHUNK: Final = 1024 * 1024
_HEX_DIGEST_LENGTH: Final = 64
_HEX = frozenset("0123456789abcdef")


class Budget:
    """The one budget of a derivation: bytes inflated and bytes read, whether or not they are written; over it, nothing is registered."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    @property
    def remaining(self) -> int:
        return self.limit - self.used

    def require(self, amount: int) -> None:
        """Fail before opening what would not fit in what is left."""
        if amount > self.remaining:
            raise self._too_large(self.used + amount)

    def spend(self, amount: int) -> None:
        self.used += amount
        if self.used > self.limit:
            raise self._too_large(self.used)

    def _too_large(self, needed: int) -> AdhocJobFailure:
        msg = (
            f"the contents to read come to at least {needed} bytes, over the limit of {self.limit} (mcp.adhoc.speakeasy.max_output_bytes, or max_bytes); "
            "nothing was registered; lower emulation_seconds or narrow the input"
        )
        return AdhocJobFailure(E_ADHOC_DUMP_TOO_LARGE, msg, {"max_bytes": self.limit, "needed_bytes": needed})


@dataclass(slots=True)
class Failures:
    """The items that could not be written, as the finish record keeps them: all counted, the first hundred listed."""

    count: int = 0
    targets: list[dict[str, Any]] = field(default_factory=list)

    def add(  # noqa: PLR0913 -- the fields of one target
        self,
        source: str,
        reason: str,
        *,
        run: int | None = None,
        region: str | None = None,
        snapshot: int | None = None,
        guest_path: str | None = None,
    ) -> None:
        self.count += 1
        if len(self.targets) < MAX_FAILURE_TARGETS:
            self.targets.append(
                {
                    "source": source,
                    "run": run,
                    "region": region,
                    "snapshot": snapshot,
                    "guest_path": None if guest_path is None else guest_path[:MAX_GUEST_PATH_CHARS],
                    "reason": reason,
                },
            )

    def as_dump_failures(self) -> dict[str, Any] | None:
        return {"count": self.count, "targets": self.targets, "tool_messages": []} if self.count else None


@dataclass(slots=True)
class Dump:
    """What a derivation found: a row for each item, and the items that could not be written."""

    rows: list[dict[str, Any]] = field(default_factory=list)
    failures: Failures = field(default_factory=Failures)

    @property
    def written(self) -> int:
        return sum(1 for row in self.rows if row.get("file_output") is not None)


# --- the report's contents -----------------------------------------------------------------------------------------------------


def read_content(data: object, key: object, budget: Budget) -> bytes | None:
    """The bytes the report's ``data[key]`` holds, or ``None`` when they cannot be used.

    They are used only when they inflate to exactly the declared size, without more input left, and hash to ``key``. The inflation
    stops at the declared size (a stream that would give more is refused having given one byte past it), and every byte counts.
    """
    entry = data.get(key) if isinstance(data, dict) and isinstance(key, str) else None
    if not isinstance(entry, dict) or entry.get("compression") != "zlib" or entry.get("encoding") != "base64":
        return None
    size, text = entry.get("size"), entry.get("data")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0 or not isinstance(text, str):
        return None
    budget.require(size)
    try:
        raw = base64.b64decode(text, validate=True)
        inflater = zlib.decompressobj()
        content = inflater.decompress(raw, size + 1)
        finished = inflater.eof and not inflater.unused_data and not inflater.unconsumed_tail
    except (binascii.Error, zlib.error, ValueError):
        return None
    budget.spend(len(content))
    return content if finished and len(content) == size and hashlib.sha256(content).hexdigest() == key else None


def received_chunks(document: dict[str, Any], budget: Budget, check_canceled: Callable[[str], None]) -> list[bytes] | None:
    """The received data (``net_traffic`` events of type ``data_in``) of 8 bytes or more, once each; ``None`` when one cannot be used.

    Every reference an event gives is read and checked (its declared size and its hash), whatever its size: one that cannot be used
    is ``None``, and no snapshot of the report can then be judged. A chunk that proves shorter than 8 bytes is not used to judge.
    An event with no reference has no bytes to check.
    """
    chunks: dict[bytes, None] = {}
    seen: set[str] = set()
    for record in document["runs"]:
        for event in record["events"]:
            if event.get("event") != "net_traffic" or event.get("type") != "data_in" or event.get("data_ref") is None:
                continue
            check_canceled("the received data was read")
            ref = event["data_ref"]
            if not isinstance(ref, str):
                return None
            if ref in seen:
                continue
            seen.add(ref)
            content = read_content(document.get("data"), ref, budget)
            if content is None:
                return None
            if len(content) >= MIN_RECEIVED_CHUNK:
                chunks[content] = None
    return list(chunks)


_CANCEL_CHECK_MATCHES: Final = 4096


def _mask(content: bytes, chunks: list[bytes], check_canceled: Callable[[str], None]) -> bytearray:
    """One byte per byte of ``content``: 1 where it lies inside an occurrence of a received chunk (overlapping ones too), else 0.

    Occurrences are found in ``content`` as it is, and none is kept as an object: the mask is as long as the content and no longer.
    """
    mask = bytearray(len(content))
    for chunk in chunks:
        ones = b"\x01" * len(chunk)
        start, found = content.find(chunk), 0
        while start != -1:
            mask[start : start + len(chunk)] = ones
            found += 1
            if found % _CANCEL_CHECK_MATCHES == 0:
                check_canceled("the received data was looked for")
            start = content.find(chunk, start + 1)
    return mask


def emulated_response(content: bytes, chunks: list[bytes], check_canceled: Callable[[str], None] = lambda _what: None) -> str:
    """``only`` when the region holds speakeasy's answer and nothing else, ``partly`` when an answer and other bytes, ``none`` when no answer.

    The bytes taken as the answer are those inside an occurrence of a received chunk *in the region as it is*: the occurrences are found
    first and nothing is removed, so removing one never makes another where there was none, and overlapping ones cover what they cover.
    What lies outside them in an answer's region is the zeros it is padded with, or the region holds more than the answer.
    """
    mask = _mask(content, chunks, check_canceled)
    if 1 not in mask:
        return "none"
    for gap in re.finditer(rb"\x00+", mask):
        if content[gap.start() : gap.end()].strip(b"\x00"):
            return "partly"
        check_canceled("the received data was looked for")
    return "only"


# --- dynamic code ------------------------------------------------------------------------------------------------------------


def _region(value: object) -> int | None:
    if isinstance(value, str) and value[:2].lower() == "0x":
        with contextlib.suppress(ValueError):
            number = int(value, 16)
            return number if number >= 0 else None
    return None


def _snapshots(document: dict[str, Any]) -> list[tuple[int, str | None, int | None, int, dict[str, Any], bool]]:
    """Each snapshot of each region of each run, in the report's order: run, region as written, region number, index, the snapshot and ``limit_reached``."""
    found = []
    for run, record in enumerate(document["runs"]):
        regions = record.get("dynamic_code")
        for region in regions if isinstance(regions, list) else []:
            if not isinstance(region, dict):
                continue
            written = region.get("region") if isinstance(region.get("region"), str) else None
            contents = region.get("contents")
            for index, snapshot in enumerate(contents if isinstance(contents, list) else []):
                found.append(
                    (run, written, _region(written), index, snapshot if isinstance(snapshot, dict) else {}, region.get("limit_reached") is True)
                )
    return found


def collect_dynamic_code(document: dict[str, Any], output: Path, budget: Budget, dump: Dump, check_canceled: Callable[[str], None]) -> None:
    """Write each snapshot of dynamic code that is not speakeasy's own answer, and record a row for each judged one (ADR-0200, decisions 4 and 5)."""
    snapshots = _snapshots(document)
    if not snapshots:
        return
    chunks = received_chunks(document, budget, check_canceled)
    names: set[str] = set()
    for run, region_text, region, index, snapshot, limit_reached in snapshots:
        check_canceled("the snapshots were read")
        content = None if chunks is None or region is None else read_content(document.get("data"), snapshot.get("data_ref"), budget)
        tick = snapshot.get("pos", {}).get("tick") if isinstance(snapshot.get("pos"), dict) else None
        name = None if region is None else f"{DYNAMIC_CODE}/{run}.{region:x}.{index}.bin"
        if content is None or name is None or name in names:
            dump.failures.add(DYNAMIC_CODE, INCONSISTENT, run=run, region=region_text, snapshot=index)
            continue
        names.add(name)
        judged = emulated_response(content, chunks or [], check_canceled)
        row = {
            "source": DYNAMIC_CODE,
            "run": run,
            "region": f"0x{region:016x}",
            "snapshot": index,
            "tick": tick if isinstance(tick, int) and not isinstance(tick, bool) else None,
            "limit_reached": limit_reached,
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "file_output": None,
            "guest_path": None,
            "emulated_response": judged,
        }
        if judged != "only":
            target = output / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            row["file_output"] = name
        dump.rows.append(row)


# --- the zip of files the sample wrote ---------------------------------------------------------------------------------------


def _zip_layout(path: Path, size: int, *, max_directory_bytes: int, max_files: int) -> int | None:
    """The number of records in the zip's central directory, counted here, or ``None`` when the zip is not laid out as speakeasy writes it.

    The end record is at the file's end without a comment, the directory ends right before it (its declared start and size meet the end
    record's position), and every record is a plain stored or deflated, unencrypted, single-disk one with no ZIP64 field. More than
    ``max_files`` records end the job (``E_ADHOC_DUMP_TOO_LARGE``) before ``zipfile`` has seen the file.
    """
    if size < _EOCD.size:
        return None
    with path.open("rb") as handle:
        handle.seek(size - _EOCD.size)
        signature, disk, directory_disk, on_disk, total, directory_size, directory_start, comment = _EOCD.unpack(handle.read(_EOCD.size))
        if (
            signature != _EOCD_SIGNATURE
            or comment != 0
            or disk != 0
            or directory_disk != 0
            or on_disk != total
            or _ZIP64_COUNT in {on_disk, total}
            or _ZIP64_OFFSET in {directory_size, directory_start}
            or directory_start + directory_size != size - _EOCD.size
        ):
            return None
        if directory_size > max_directory_bytes:
            msg = (
                f"the central directory of the zip of the sample's files is {directory_size} bytes, over the limit of {max_directory_bytes} "
                "(mcp.adhoc.speakeasy.max_report_bytes); nothing was registered"
            )
            raise AdhocJobFailure(E_ADHOC_DUMP_TOO_LARGE, msg, {"max_report_bytes": max_directory_bytes, "directory_bytes": directory_size})
        handle.seek(directory_start)
        directory = handle.read(directory_size)
    count = _count_records(directory, max_files)
    return count if count == total else None


def _count_records(directory: bytes, max_files: int) -> int | None:
    position, count = 0, 0
    while position < len(directory):
        if directory[position : position + 4] != _RECORD_SIGNATURE or position + _RECORD_FIXED > len(directory):
            return None
        flags, method = struct.unpack_from("<HH", directory, position + 8)
        name_length, extra_length, comment_length, start_disk = struct.unpack_from("<HHHH", directory, position + 28)
        end = position + _RECORD_FIXED + name_length + extra_length + comment_length
        extra = directory[position + _RECORD_FIXED + name_length : position + _RECORD_FIXED + name_length + extra_length]
        if end > len(directory) or flags & 1 or method not in {_STORED, _DEFLATED} or start_disk != 0 or _has_zip64(extra):
            return None
        count += 1
        if count > max_files:
            msg = f"the zip of the sample's files has more than {max_files} records (mcp.adhoc.speakeasy.max_output_files); nothing was registered"
            raise AdhocJobFailure(E_ADHOC_DUMP_TOO_LARGE, msg, {"max_files": max_files})
        position = end
    return count


def _has_zip64(extra: bytes) -> bool:
    position = 0
    while position + 4 <= len(extra):
        identifier, length = struct.unpack_from("<HH", extra, position)
        if identifier == _ZIP64_EXTRA:
            return True
        position += 4 + length
    return False


def _manifest(archive: zipfile.ZipFile, members: list[zipfile.ZipInfo], budget: Budget, max_report_bytes: int) -> list[dict[str, Any]] | None:
    """The manifest the zip's last member is, or ``None`` when that member is not one that reads: named so, no larger than the bound, a list of entries."""
    if not members or members[-1].filename != MANIFEST_NAME or members[-1].file_size > max_report_bytes:
        return None
    budget.require(members[-1].file_size)
    try:
        with archive.open(members[-1]) as stream:
            body = stream.read(members[-1].file_size + 1)
        budget.spend(len(body))
        parsed = json.loads(body)
    except (OSError, ValueError, zipfile.BadZipFile, zlib.error):
        return None
    valid = isinstance(parsed, list) and all(
        isinstance(entry, dict)
        and isinstance(entry.get("path"), str)
        and isinstance(entry.get("file_name"), str)
        and isinstance(entry.get("size"), int)
        and not isinstance(entry.get("size"), bool)
        and isinstance(entry.get("sha256"), str)
        and len(entry["sha256"]) == _HEX_DIGEST_LENGTH
        and set(entry["sha256"]) <= _HEX
        for entry in parsed
    )
    return parsed if valid and len(body) == members[-1].file_size else None


def _copy_member(
    archive: zipfile.ZipFile, member: zipfile.ZipInfo, target: Path, budget: Budget, check_canceled: Callable[[str], None]
) -> str | None:
    """Write the member to ``target`` and return its SHA-256; ``None`` (and no file) when it cannot be read as the zip declares."""
    digest, total = hashlib.sha256(), 0
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with archive.open(member) as stream, target.open("wb") as sink:
            while chunk := stream.read(min(_COPY_CHUNK, member.file_size + 1 - total)):
                check_canceled("the files the sample wrote were read")
                budget.spend(len(chunk))
                total += len(chunk)
                digest.update(chunk)
                sink.write(chunk)
    except (OSError, zipfile.BadZipFile, zlib.error):
        target.unlink(missing_ok=True)
        return None
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    if total != member.file_size:
        target.unlink(missing_ok=True)
        return None
    return digest.hexdigest()


def collect_dropped_files(  # noqa: PLR0913 -- the zip, where files go, the budget, the dump, two bounds and the cancel hook
    zip_path: Path, output: Path, budget: Budget, dump: Dump, *, max_report_bytes: int, max_files: int, check_canceled: Callable[[str], None]
) -> None:
    """Write the files of the zip speakeasy made, each matched to the manifest by its place and checked by name, size and SHA-256 (decision 4).

    A file that does not match is not written and is counted ``unmatched``; so is the whole zip when it is not laid out as speakeasy
    writes it or has no readable manifest, and each member before the manifest with it. No zip means the sample wrote no file.
    """
    if not zip_path.is_file():
        return
    size = zip_path.stat().st_size
    try:
        budget.require(size)
        count = _zip_layout(zip_path, size, max_directory_bytes=max_report_bytes, max_files=max_files)
    except AdhocJobFailure:
        # A zip over a limit (its size, its directory, its records) is not kept, and nothing of it has been opened.
        zip_path.unlink(missing_ok=True)
        raise
    if count is None:
        dump.failures.add(DROPPED_FILE, UNMATCHED)
        return
    try:
        archive = zipfile.ZipFile(zip_path)
    except (OSError, zipfile.BadZipFile):
        dump.failures.add(DROPPED_FILE, UNMATCHED)
        return
    with archive:
        members = archive.infolist()
        manifest = _manifest(archive, members, budget, max_report_bytes)
        if manifest is None or len(manifest) != len(members) - 1:
            dump.failures.add(DROPPED_FILE, UNMATCHED)
            for _ in members[:-1]:
                dump.failures.add(DROPPED_FILE, UNMATCHED)
            return
        for index, (member, entry) in enumerate(zip(members[:-1], manifest, strict=True)):
            _write_member(archive, member, entry, index, output, (budget, dump, check_canceled))


def _write_member(  # noqa: PLR0913, PLR0917 -- the member, its manifest entry, its place, where it goes and the run's hooks
    archive: zipfile.ZipFile,
    member: zipfile.ZipInfo,
    entry: dict[str, Any],
    index: int,
    output: Path,
    run: tuple[Budget, Dump, Callable[[str], None]],
) -> None:
    budget, dump, check_canceled = run
    # speakeasy names a member by the guest path's Windows basename, so the manifest's own path must say the same name the member has.
    if member.filename != entry["file_name"] or ntpath.basename(entry["path"]) != member.filename or member.file_size != entry["size"]:
        dump.failures.add(DROPPED_FILE, UNMATCHED, guest_path=entry["path"])
        return
    budget.require(member.file_size)
    name = f"dropped/{index}.bin"
    digest = _copy_member(archive, member, output / name, budget, check_canceled)
    if digest != entry["sha256"]:
        (output / name).unlink(missing_ok=True)
        dump.failures.add(DROPPED_FILE, UNMATCHED, guest_path=entry["path"])
        return
    dump.rows.append(
        {
            "source": DROPPED_FILE,
            "run": None,
            "region": None,
            "snapshot": None,
            "tick": None,
            "limit_reached": None,
            "size": member.file_size,
            "sha256": digest,
            "file_output": name,
            "guest_path": entry["path"][:MAX_GUEST_PATH_CHARS],
            "emulated_response": "none",
        },
    )


def collect(  # noqa: PLR0913 -- the report, the zip, where files go, the three bounds and the cancel hook
    document: dict[str, Any],
    zip_path: Path,
    output: Path,
    *,
    budget: Budget,
    max_report_bytes: int,
    max_files: int,
    check_canceled: Callable[[str], None],
) -> Dump:
    """Everything a derivation registers: the dynamic code first, then the files the sample wrote.

    ``check_canceled`` is told at each step of the loops that read, so a stop request is seen during them, and again when they end.
    """
    dump = Dump()
    collect_dynamic_code(document, output, budget, dump, check_canceled)
    collect_dropped_files(zip_path, output, budget, dump, max_report_bytes=max_report_bytes, max_files=max_files, check_canceled=check_canceled)
    check_canceled("the contents were checked")
    return dump
