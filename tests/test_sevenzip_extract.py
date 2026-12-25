# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``sevenzip.extract`` (docs/mcp/06-evidence-access.md「7-Zip」の「展開」, ADR-0224, docs/design/14-quality-and-ops.md 14.78 SZP-006 to SZP-012, SZP-015).

The selection and the cutting of the stream need no 7-Zip. The jobs use the installed one and skip without it.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import random
import stat
import sys
import tarfile
import time
import zipfile
import zlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.core.adhoc_jobs import job_dir
from atoami.mcp import adhoc_derivation, evidence_files
from atoami.runners import tool_exec
from atoami.runners.files import sevenzip
from atoami.runners.files.cyberchef_files import Item
from atoami.runners.files.cyberchef_files import place as place_items
from atoami.runners.memory.adhoc import AdhocParamError
from atoami.runners.memory.adhoc_worker import run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID, HOST_ID
from tests.sevenzip_support import installed, make
from tests.test_mcp_adhoc_memory import _access_rows, _dispatched, _failure, _spawn_with
from tests.test_sevenzip_list import COLLECTION, SECRET, _case, _fast_start_watch, _records_text, _status

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext

SEVENZIP = installed()
WRONG = "not-the-password"  # noqa: S105 -- a password that opens nothing
needs_sevenzip = pytest.mark.skipif(SEVENZIP is None, reason="7-Zip is not installed (setup-tools install --tool sevenzip)")
__all__ = ["_fast_start_watch"]  # the fixture applies to this module's tests too


def _entry(name: str, *, kind: str = "file", size: int | None = 1, crc: int | None = None, raw: bytes | None = None) -> sevenzip.Entry:
    return sevenzip.Entry(raw=name.encode() if raw is None else raw, name=name, exact=True, kind=kind, size=size, crc=crc, record={})


def _picked(items: list[sevenzip.Entry], paths: list[str]) -> tuple[set[bytes], list[sevenzip.Entry]]:
    """The two readings of a listing for ``paths``: the items kept, then which of their names have items below them."""
    wanted = sevenzip.Wanted(paths, name_encoding=None, input_name="a.zip")
    selected = [item for item in items if wanted.take({b"Path": item.raw or b""})]
    children = sevenzip.Children(sevenzip.names_to_check(selected), windows=False)
    assert not any(children.take({b"Path": item.raw or b""}) for item in items)
    return children.found, selected


# --- the selection and the stream --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("paths", "field"),
    [([], "paths"), (["a"] * 101, "paths"), ([""], "paths"), (["a\0"], "paths"), ([1], "paths"), ("a", "paths"), (["x" * 16385], "paths")],
)
def test_paths_outside_the_table_are_refused(paths: object, field: str) -> None:
    """SZP-001."""
    with pytest.raises(AdhocParamError) as caught:
        sevenzip.validate_args("sevenzip.extract", {"paths": paths})
    assert caught.value.field == field


def test_a_selection_never_names_a_directory_or_a_name_with_items_below_it() -> None:
    """SZP-007: 7-Zip given such a name would print what lies below it too, which an empty file below would not even show."""
    items = [
        _entry("folder", kind="directory", size=0),
        _entry("folder/a"),
        _entry("folder", size=1),
        _entry("p"),
        _entry("p/q", size=0),
        _entry("z"),
        _entry("z"),
    ]

    paths = ["folder", "p", "z", "nothing", "nothing"]
    below, selected = _picked(items, paths)

    selection = sevenzip.select(selected, paths, with_children=below)

    assert selection.names == [b"z"]
    assert [item.name for item in selection.streamed] == ["z", "z"]
    assert selection.refused == [("nothing", "not_found"), ("folder", "conflict"), ("p", "conflict")]


def test_a_selection_with_nothing_to_print_names_nothing_and_streams_nothing() -> None:
    """SZP-007: an empty list of names, which must not become a run without names."""
    items = [_entry("folder", kind="directory", size=0), _entry("folder/a")]

    below, selected = _picked(items, ["folder", "no"])

    selection = sevenzip.select(selected, ["folder", "no"], with_children=below)

    assert (selection.names, selection.streamed) == ([], [])


def test_many_items_of_one_name_are_picked_and_refused_without_comparing_them_to_each_other() -> None:
    """SZP-010: 20,000 items of one stored name: each is looked at once."""
    items = [_entry("same") for _ in range(20_000)] + [_entry("same/below")]
    started = time.monotonic()
    below, selected = _picked(items, ["same"])

    selection = sevenzip.select(selected, ["same"], with_children=below)

    assert time.monotonic() - started < 5
    assert (selection.names, len(selection.refused)) == ([], 20_000)


def test_names_below_others_are_remembered_only_for_the_selected_ones() -> None:
    """SZP-010: 4,000 different stored names that are all shown alike, none of them selected: nothing is kept of them."""
    children = sevenzip.Children({b"chosen"}, windows=False)
    for number in range(4000):
        children.take({b"Path": bytes([0x80 + number % 64, 0x80 + number // 64]) + b"/below"})
    children.take({b"Path": b"chosen/below"})

    assert children.found == {b"chosen"}


@pytest.mark.parametrize("step", [1, 3, 100])
def test_the_stream_is_cut_by_the_sizes_and_checked(step: int) -> None:
    """SZP-009."""
    items = [_entry("a", size=3, crc=zlib.crc32(b"abc")), _entry("empty", size=0, crc=0), _entry("b", size=2, crc=zlib.crc32(b"de"))]
    got: dict[int, bytes] = {}

    def sink(index: int, data: bytes) -> None:
        got[index] = got.get(index, b"") + data

    def cut(stream: bytes, entries: list[sevenzip.Entry] = items) -> None:
        got.clear()
        splitter = sevenzip.Splitter(entries, sink, single_file=False)
        for start in range(0, len(stream), step):
            splitter.feed(stream[start : start + step])
        splitter.finish()

    cut(b"abcde")
    assert got == {0: b"abc", 2: b"de"}
    for broken, message in [(b"abcd", "less"), (b"abcdef", "more"), (b"abXde", "CRC")]:
        with pytest.raises(sevenzip.StreamError, match=message):
            cut(broken)
    with pytest.raises(sevenzip.StreamError, match="no size"):
        sevenzip.Splitter([_entry("a", size=None), _entry("b")], sink, single_file=False)


def test_a_single_compressed_file_takes_the_whole_stream() -> None:
    got: list[bytes] = []
    splitter = sevenzip.Splitter([_entry("a", size=None)], lambda _index, data: got.append(data), single_file=True)
    splitter.feed(b"any length")
    splitter.finish()
    assert b"".join(got) == b"any length"


# --- acceptance ---------------------------------------------------------------------------------------------------------------


def _request(path: str, *, max_bytes: int | None = None, **args: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's arguments
    request: dict[str, Any] = {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        "artifact_id": COLLECTION,
        "path": path,
        "tool": "sevenzip.extract",
        "args": args,
    }
    return request if max_bytes is None else request | {"max_bytes": max_bytes}


def _accept(context: McpContext, monkeypatch: pytest.MonkeyPatch, request: dict[str, Any]) -> str:
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        return _dispatched(adhoc_derivation.START_ADHOC_DERIVATION_TOOL, context, request).operation_id


def test_the_bounds_and_the_records_of_an_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-006, SZP-010: ``max_bytes`` lowers and never raises; the log keeps the paths and that a password was given."""
    context, case_dir = _case(tmp_path, {"a.7z": b"x"})
    context.mcp_config.mcp.adhoc.sevenzip.max_output_bytes = 100

    operation_id = _accept(context, monkeypatch, _request("a.7z", max_bytes=50, password=SECRET, paths=["x"]))
    error = _failure(lambda: _accept(context, monkeypatch, _request("a.7z", max_bytes=101))).error_object

    job = json.loads((job_dir(case_dir, operation_id) / "job.json").read_text(encoding="utf-8"))
    assert (job["max_bytes"], job["max_output_files"], job["args"]) == (50, 10_000, {"password": SECRET, "paths": ["x"]})
    assert (error.error_code, error.details["limit"]) == ("E_ADHOC_PARAM_INVALID", 100)
    first = _access_rows(case_dir)[0]
    assert (first["tool"], first["args"]["args"], first["args"]["max_bytes"]) == ("sevenzip", {"password_given": True, "paths": ["x"]}, 50)
    assert SECRET not in _records_text(case_dir)


# --- jobs that run 7-Zip ------------------------------------------------------------------------------------------------------


def _run(context: McpContext, case_dir: Path, monkeypatch: pytest.MonkeyPatch, path: str, **request: Any) -> str:  # noqa: ANN401
    operation_id = _accept(context, monkeypatch, _request(path, **request))
    run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=120.0,
        max_rows=1000,
    )
    return operation_id


def _derived(case_dir: Path) -> list[tuple[Path, dict[str, Any]]]:
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    return [(case_dir / a["path"], a) for a in manifest["hosts"][0]["artifacts"] if a["type"] == "derived_files"]


def _output(case_dir: Path) -> tuple[dict[str, bytes], list[dict[str, Any]], dict[str, Any]]:
    """The files, the manifest rows and the definition of the one registered artifact."""
    ((root, definition),) = _derived(case_dir)
    files = {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}
    return files, json.loads(root.with_suffix(".json").read_text(encoding="utf-8"))["rows"], definition


def _no_leftovers(case_dir: Path, operation_id: str) -> None:
    job_directory = job_dir(case_dir, operation_id)
    assert not [name for name in ("sevenzip-input", "sevenzip-output", "files") if (job_directory / name).exists()]


FILES = {"dir/a.txt": b"hello\n", "dir/sub/b.txt": b"world world\n" * 1000, "empty": b""}


@needs_sevenzip
@pytest.mark.parametrize(
    ("name", "switches"),
    [("s.7z", ()), ("z.zip", ()), ("t.tar", ()), ("e.7z", (f"-p{SECRET}", "-mhe=on")), ("a.zip", (f"-p{SECRET}", "-mem=AES256"))],
)
def test_every_item_is_written_with_its_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, switches: tuple[str, ...]) -> None:
    """SZP-005, SZP-006, SZP-007: solid 7z, zip, tar and encrypted ones; the files are the originals and the rows say what the archive says."""
    assert SEVENZIP is not None
    archive = make(SEVENZIP, tmp_path / "made" / name, FILES, *switches)
    context, case_dir = _case(tmp_path, {name: archive.read_bytes()}, executable=SEVENZIP)
    args = {"password": SECRET} if switches else {}

    operation_id = _run(context, case_dir, monkeypatch, name, **args)

    status = _status(context, operation_id)
    assert status.state == "completed", (status.error_code, status.message, status.tool_error)
    files, rows, definition = _output(case_dir)
    assert files == FILES
    by_name = {row["file_output"]: row for row in rows}
    assert by_name["dir/a.txt"]["path"] == "dir/a.txt"
    assert (by_name["dir/a.txt"]["length"], by_name["dir/a.txt"]["sha256"]) == (6, hashlib.sha256(b"hello\n").hexdigest())
    assert by_name["dir/a.txt"]["modified"].endswith("Z")
    assert by_name["dir/a.txt"]["encrypted"] is bool(switches)
    listed = evidence_files.LIST_EVIDENCE_FILES_TOOL.handler(
        context, {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": definition["artifact_id"]}
    )
    assert listed.dump.args == ({"password_given": True} if switches else {})
    # What the archive says of the item is read from the file listing: its name and times travel with the file.
    below = evidence_files.LIST_EVIDENCE_FILES_TOOL.handler(
        context, {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": definition["artifact_id"], "path": "dir/a.txt"}
    )
    (item,) = below.items
    assert (item.dump["path"], item.dump["encrypted"]) == ("dir/a.txt", bool(switches))
    assert item.dump["modified"].endswith("Z")
    assert SECRET not in listed.model_dump_json()
    expected = {"password_given": True} if switches else {}
    assert definition["metadata"]["derived_from"]["args"] == expected
    assert definition["metadata"]["derived_from"]["path"] == name
    root = _derived(case_dir)[0][0]
    assert SECRET.encode() not in root.with_suffix(".json").read_bytes()
    assert SECRET not in _records_text(case_dir) + (case_dir / "case.yaml").read_text(encoding="utf-8")
    _no_leftovers(case_dir, operation_id)


@needs_sevenzip
def test_paths_take_those_items_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-007: a directory beside a file takes the file only; a name that matches nothing is reported."""
    assert SEVENZIP is not None
    archive = make(SEVENZIP, tmp_path / "made" / "s.7z", FILES)
    context, case_dir = _case(tmp_path, {"s.7z": archive.read_bytes()}, executable=SEVENZIP)

    operation_id = _run(context, case_dir, monkeypatch, "s.7z", paths=["dir", "dir/a.txt", "nope"])

    status = _status(context, operation_id)
    assert (status.state, status.warnings) == ("completed", ["W_ADHOC_DUMP_PARTIAL"]), status.message
    assert list(_output(case_dir)[0]) == ["dir/a.txt"]
    assert status.dump_failures.model_dump()["targets"] == [{"name": "nope", "reason": "not_found"}]


@needs_sevenzip
def test_a_selection_of_a_directory_alone_runs_nothing_and_registers_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-007: no name is left to give 7-Zip, so it is not run without one."""
    assert SEVENZIP is not None
    archive = make(SEVENZIP, tmp_path / "made" / "s.7z", FILES)
    context, case_dir = _case(tmp_path, {"s.7z": archive.read_bytes()}, executable=SEVENZIP)

    operation_id = _run(context, case_dir, monkeypatch, "s.7z", paths=["dir"])

    assert (_status(context, operation_id).state, _derived(case_dir)) == ("completed", [])


def _crafted_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for number, name in enumerate(
            ["ok.txt", "../up.txt", "/abs.txt", "C:\\win.txt", "a\\..\\..\\b", "ctl\x01", "dup.txt", "dup.txt", "Case.txt", "case.txt"]
        ):
            info = zipfile.ZipInfo("x")
            info.filename = name
            archive.writestr(info, f"content{number}")
        link = zipfile.ZipInfo("link")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, "/etc/passwd")
    return buffer.getvalue()


@needs_sevenzip
def test_crafted_names_and_kinds_write_nothing_outside_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-008."""
    with pytest.warns(UserWarning, match="Duplicate name"):
        content = _crafted_zip()
    context, case_dir = _case(tmp_path, {"evil.zip": content}, executable=SEVENZIP)

    operation_id = _run(context, case_dir, monkeypatch, "evil.zip")

    status = _status(context, operation_id)
    assert (status.state, status.warnings) == ("completed", ["W_ADHOC_DUMP_PARTIAL"]), (status.message, status.tool_error)
    files = _output(case_dir)[0]
    assert files == {"ok.txt": b"content0", "dup.txt": b"content6", "Case.txt": b"content8"}
    reasons = {(target["name"], target["reason"]) for target in status.dump_failures.model_dump()["targets"]}
    assert reasons >= {
        ("../up.txt", "invalid_name"),
        ("/abs.txt", "invalid_name"),
        # The Windows 7-Zip reads a "\\" of a zip name as a separator, and the name is shown with "/".
        ("C:/win.txt" if sys.platform == "win32" else "C:\\win.txt", "invalid_name"),
        ("ctl\x01", "invalid_name"),
        ("dup.txt", "conflict"),
        ("case.txt", "conflict"),
        ("link", "unsupported_type"),
    }
    assert not [path for path in tmp_path.rglob("*") if path.is_symlink()]
    assert not list(tmp_path.rglob("up.txt"))


@needs_sevenzip
def test_links_and_devices_of_a_tar_are_not_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-008: a symbolic link and a file through it, a hard link, a device and a FIFO."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, kind, target in [
            ("out", tarfile.SYMTYPE, "/tmp"),
            ("hl", tarfile.LNKTYPE, "/etc/hostname"),
            ("dev", tarfile.CHRTYPE, ""),
            ("fifo", tarfile.FIFOTYPE, ""),
        ]:  # noqa: S108 -- the target stored in the crafted link
            info = tarfile.TarInfo(name)
            info.type, info.linkname = kind, target
            archive.addfile(info)
        through = tarfile.TarInfo("out/through.txt")
        through.size = 7
        archive.addfile(through, io.BytesIO(b"through"))
    context, case_dir = _case(tmp_path, {"evil.tar": buffer.getvalue()}, executable=SEVENZIP)

    operation_id = _run(context, case_dir, monkeypatch, "evil.tar")

    status = _status(context, operation_id)
    assert status.state == "completed", (status.error_code, status.message, status.tool_error)
    # ``out`` was a link, which is not written: the file below it goes into a plain directory.
    assert _output(case_dir)[0] == {"out/through.txt": b"through"}
    assert {target["reason"] for target in status.dump_failures.model_dump()["targets"]} == {"unsupported_type"}
    assert status.dump_failures.count == 4


@needs_sevenzip
def test_a_cp932_name_is_written_when_the_encoding_is_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-015: the decoded name selects it and names the file; 7-Zip is given the stored bytes."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(zipfile.ZipInfo("AAAA.txt"), "japanese")
        archive.writestr(zipfile.ZipInfo("other"), "o")
    context, case_dir = _case(tmp_path, {"j.zip": buffer.getvalue().replace(b"AAAA", "日本".encode("cp932"))}, executable=SEVENZIP)

    without = _status(context, _run(context, case_dir, monkeypatch, "j.zip", paths=["��{.txt"]))
    selected = _run(context, case_dir, monkeypatch, "j.zip", name_encoding="cp932", paths=["日本.txt"])

    assert _status(context, selected).state == "completed", _status(context, selected).message
    assert _output(case_dir)[0] == {"日本.txt": b"japanese"}
    assert without.error_code == "E_ADHOC_DUMP_NOTHING_WRITTEN"


@needs_sevenzip
@pytest.mark.parametrize("broken", ["crc", "short", "long", "method", "truncated", "junk"])
def test_a_broken_archive_registers_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    """SZP-009: and the item that can be read is taken with ``paths``."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in ("a", "b", "c"):
            archive.writestr(name, name.upper() * 100)
    data = bytearray(buffer.getvalue())
    # The fields of ``b`` in its local header and its central record: CRC, uncompressed size, method.
    for signature, name_at, crc_at, size_at, method_at in ((b"PK\x03\x04", 30, 14, 22, 8), (b"PK\x01\x02", 46, 16, 24, 10)):
        start = 0
        while (start := data.find(signature, start)) >= 0:
            if data[start + name_at : start + name_at + 1] == b"b":
                if broken == "crc":
                    data[start + crc_at : start + crc_at + 4] = (1).to_bytes(4, "little")
                if broken in {"short", "long"}:
                    data[start + size_at : start + size_at + 4] = (10 if broken == "short" else 5000).to_bytes(4, "little")
                if broken == "method":
                    data[start + method_at : start + method_at + 2] = (77).to_bytes(2, "little")
            start += 4
    content = bytes(data[: len(data) // 2]) if broken == "truncated" else b"junk" * 50 if broken == "junk" else bytes(data)
    context, case_dir = _case(tmp_path, {"x.zip": content}, executable=SEVENZIP)

    operation_id = _run(context, case_dir, monkeypatch, "x.zip")

    status = _status(context, operation_id)
    assert (status.state, status.error_code, _derived(case_dir)) == ("failed", "E_ADHOC_INPUT_UNPARSEABLE", [])
    assert str(case_dir) not in status.message + (status.tool_error or "")
    _no_leftovers(case_dir, operation_id)
    # A file that cannot even be listed has no item to choose; the others tell the caller to narrow the selection.
    assert ("args.paths" in status.message) == (broken not in {"truncated", "junk"})
    if broken in {"crc", "method"}:
        assert status.dump_failures.model_dump()["targets"] == [{"name": "b", "reason": "unreadable"}]
        assert _status(context, _run(context, case_dir, monkeypatch, "x.zip", paths=["a", "c"])).state == "completed"


@needs_sevenzip
def test_passwords_of_an_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-005: data-only encryption needs the password to extract."""
    assert SEVENZIP is not None
    archive = make(SEVENZIP, tmp_path / "made" / "d.7z", FILES, f"-p{SECRET}")
    context, case_dir = _case(tmp_path, {"d.7z": archive.read_bytes()}, executable=SEVENZIP)

    for args, reason in [({}, "missing"), ({"password": "no"}, "wrong")]:
        status = _status(context, _run(context, case_dir, monkeypatch, "d.7z", **args))
        assert status.error_code == "E_ADHOC_PASSWORD_REQUIRED", status.message
        assert f"reason: {reason}" in status.message
    assert _derived(case_dir) == []


@needs_sevenzip
def test_the_list_bound_does_not_bound_what_an_extraction_chooses_from(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-010: an archive of more items than ``max_rows`` and ``max_output_files`` gives the one item ``paths`` names."""
    assert SEVENZIP is not None
    archive = make(SEVENZIP, tmp_path / "made" / "s.7z", FILES)
    context, case_dir = _case(tmp_path, {"s.7z": archive.read_bytes()}, executable=SEVENZIP)
    context.mcp_config.mcp.adhoc.sevenzip.max_rows = 2
    context.mcp_config.mcp.adhoc.sevenzip.max_output_files = 1
    operation_id = _accept(context, monkeypatch, _request("s.7z", paths=["dir/sub/b.txt"]))

    run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=120.0,
        max_rows=2,
    )

    status = _status(context, operation_id)
    assert status.state == "completed", (status.error_code, status.message)
    assert list(_output(case_dir)[0]) == ["dir/sub/b.txt"]


@needs_sevenzip
def test_a_directory_name_ending_in_a_doubled_separator_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-008: the empty element is not stripped away into another name.

    The Windows 7-Zip does not take a "\\\\" of a tar name for a separator: it prints U+F05C in its place, so there the name
    has no empty element and the directory is written under that name, inside ``files/``.
    """
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name in ("bad\\\\", "fine"):
            info = tarfile.TarInfo(name)
            info.type = tarfile.DIRTYPE
            archive.addfile(info)
        info = tarfile.TarInfo("f")
        info.size = 1
        archive.addfile(info, io.BytesIO(b"1"))
    context, case_dir = _case(tmp_path, {"d.tar": buffer.getvalue()}, executable=SEVENZIP)

    operation_id = _run(context, case_dir, monkeypatch, "d.tar")

    status = _status(context, operation_id)
    assert status.state == "completed", (status.error_code, status.message)
    root = _derived(case_dir)[0][0]
    written = sorted(path.name for path in root.iterdir())
    if sys.platform == "win32":
        assert (status.dump_failures, written) == (None, ["bad\uf05c\uf05c", "f", "fine"])
    else:
        assert status.dump_failures.model_dump()["targets"] == [{"name": "bad\\\\", "reason": "invalid_name"}]
        assert written == ["f", "fine"]


@needs_sevenzip
def test_the_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-010: the number of items and the declared size before anything runs, and the bytes really printed."""
    assert SEVENZIP is not None
    archive = make(SEVENZIP, tmp_path / "made" / "s.7z", FILES)
    gz = make(SEVENZIP, tmp_path / "made" / "big.gz", {"big": bytes(100_000)})
    context, case_dir = _case(tmp_path, {"s.7z": archive.read_bytes(), "big.gz": gz.read_bytes()}, executable=SEVENZIP)

    declared = _status(context, _run(context, case_dir, monkeypatch, "s.7z", max_bytes=100))
    context.mcp_config.mcp.adhoc.sevenzip.max_output_files = 2
    counted = _status(context, _run(context, case_dir, monkeypatch, "s.7z"))
    # A gzip's declared size is not trusted: the last four bytes are rewritten to 1, and the stream is stopped past max_bytes.
    lying = gz.read_bytes()[:-4] + (1).to_bytes(4, "little")
    (tmp_path / "evidence" / "lie").mkdir()
    printed_context, printed_case = _case(tmp_path / "second", {"lie.gz": lying}, executable=SEVENZIP)
    printed = _status(printed_context, _run(printed_context, printed_case, monkeypatch, "lie.gz", max_bytes=1000))

    assert [item.error_code for item in (declared, counted, printed)] == ["E_ADHOC_DUMP_TOO_LARGE"] * 3, [
        declared.message,
        counted.message,
        printed.message,
    ]
    assert _derived(case_dir) == [] == _derived(printed_case)


@needs_sevenzip
def test_nested_archives_are_opened_one_level_at_a_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-012: a ``.tar.gz`` gives its tar, which is extracted again from the ``derived_files``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("inner.txt")
        info.size = 5
        archive.addfile(info, io.BytesIO(b"inner"))
    context, case_dir = _case(tmp_path, {"n.tar.gz": buffer.getvalue()}, executable=SEVENZIP)

    first = _run(context, case_dir, monkeypatch, "n.tar.gz")
    assert _status(context, first).state == "completed", _status(context, first).message
    files, _rows, definition = _output(case_dir)
    ((tar_name, _content),) = files.items()
    second = _accept(context, monkeypatch, _request(tar_name) | {"artifact_id": definition["artifact_id"]})
    run_adhoc_job(
        case_dir,
        second,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=120.0,
        max_rows=1000,
    )

    assert _status(context, second).state == "completed", _status(context, second).message
    roots = [root for root, _definition in _derived(case_dir)]
    assert any((root / "inner.txt").is_file() for root in roots)


# --- the items that could not be read (SZP-016) --------------------------------------------------------------------------------


def _named(streamed: list[sevenzip.Entry], stderr: bytes, step: int = 5) -> set[int]:
    named = sevenzip.Named(streamed)
    for start in range(0, len(stderr), step):
        named.feed(stderr[start : start + step])
    named.close()
    return named.found


@pytest.mark.parametrize("step", [1, 7, 100_000])
def test_error_lines_name_selected_items_however_they_arrive_and_past_the_kept_diagnostics(step: int) -> None:
    """A name past 64 KiB of diagnostics counts, a line over 64 KiB names nothing, and a name may hold `` : ``."""
    streamed = [_entry("a"), _entry("x : y"), _entry("late"), _entry("a"), _entry("other"), _entry("cr\r")]
    stderr = (
        b"ERROR: CRC Failed : x : y\n"
        + b"ERROR: CRC Failed : nobody\n" * 4000
        + b"ERROR: Data Error : "
        + b"z" * 70_000
        + b"\nERRORS:\nUnexpected end of archive\n"
    )
    stderr += b"ERROR: Data Error : late\nERROR: CRC Failed : cr\r\nERROR: Unsupported Method : a"

    assert _named(streamed, stderr, step) == {0, 1, 2, 3, 5}


def test_unreadable_failures_are_gathered_by_path_before_they_are_changed_for_showing() -> None:
    long = "n" * 1024
    streamed = [
        _entry("same"),
        _entry("same"),
        _entry(long + "1"),
        _entry(long + "2"),
        _entry(f"key-{SECRET}"),
        *(_entry(f"f{n:03}") for n in range(200)),
    ]

    failures = sevenzip.unreadable_failures(streamed, set(range(len(streamed))), SECRET)

    assert failures["count"] == 204
    assert len(failures["targets"]) == 100
    assert [target["name"] for target in failures["targets"][:4]] == ["same", long, long, "key-<password>"]
    assert {target["reason"] for target in failures["targets"]} == {"unreadable"}
    assert sevenzip.unreadable_failures(streamed, set(), None) is None


def _damaged(executable: Path, tmp_path: Path, name: str, *switches: str) -> bytes:
    """Five files of 20,000 hardly compressible bytes in an archive, with 40 bytes changed in the middle of the third."""
    source = random.Random(1)  # noqa: S311 -- the same bytes every run, not a secret
    files = {f"f{n}": bytes(source.randrange(32, 40) for _ in range(20_000)) for n in range(5)}
    data = bytearray(make(executable, tmp_path / "made" / name, files, *switches).read_bytes())
    for at in range(len(data) * 2 // 5, len(data) * 2 // 5 + 40):
        data[at] ^= 0x5A
    return bytes(data)


@needs_sevenzip
@pytest.mark.parametrize(("name", "switches", "expected"), [("ns.7z", ("-ms=off",), ["f2"]), ("z.zip", (), ["f2"]), ("s.7z", (), None)])
def test_the_damaged_items_are_returned_and_the_others_can_be_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, switches: tuple[str, ...], expected: list[str] | None
) -> None:
    """SZP-016: a solid archive names the later items of the damaged block too."""
    assert SEVENZIP is not None
    context, case_dir = _case(tmp_path, {name: _damaged(SEVENZIP, tmp_path, name, *switches)}, executable=SEVENZIP)

    status = _status(context, _run(context, case_dir, monkeypatch, name))

    assert (status.state, status.error_code, status.warnings) == ("failed", "E_ADHOC_INPUT_UNPARSEABLE", [])
    assert "dump_failures" in status.message
    names = [target["name"] for target in status.dump_failures.model_dump()["targets"]]
    assert status.dump_failures.count == len(names)
    if expected is None:
        assert len(names) > 1
        assert names == sorted(names)
        assert "f0" not in names
    else:
        assert names == expected
    others = [f"f{n}" for n in range(5) if f"f{n}" not in names]
    again = _run(context, case_dir, monkeypatch, name, paths=others)
    assert _status(context, again).state == "completed", _status(context, again).message
    assert sorted(_output(case_dir)[0]) == others


@needs_sevenzip
def test_a_truncated_archive_that_names_nothing_returns_no_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo("a")
        info.size = 100_000
        archive.addfile(info, io.BytesIO(bytes(100_000)))
    context, case_dir = _case(tmp_path, {"t.tar.gz": gzip.compress(buffer.getvalue())[:60]}, executable=SEVENZIP)

    status = _status(context, _run(context, case_dir, monkeypatch, "t.tar.gz"))

    assert (status.state, status.error_code) == ("failed", "E_ADHOC_INPUT_UNPARSEABLE")
    if status.dump_failures is None:
        assert "no item that could not be read can be named" in status.message


@needs_sevenzip
def test_the_items_of_a_referenced_value_and_of_a_decoded_name_are_returned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-016: ``name_encoding`` applies to the returned name."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(zipfile.ZipInfo("AAAA"), "Q" * 100)
    data = buffer.getvalue().replace(b"AAAA", "日本".encode("cp932")).replace(b"Q" * 100, b"R" * 100)
    context, case_dir = _case(tmp_path, {"j.zip": data}, executable=SEVENZIP)

    status = _status(context, _run(context, case_dir, monkeypatch, "j.zip", name_encoding="cp932"))

    assert status.dump_failures.model_dump()["targets"] == [{"name": "日本", "reason": "unreadable"}], status.message


_FAKE = """#!{python}
import sys
LISTING = b"7-Zip (z) 26.06 (x64)\\n\\n--\\nType = 7z\\n\\n----------\\nPath = good\\nSize = 4\\nCRC = {good:08X}\\n\\nPath = bad\\nSize = 4\\nCRC = 00000001\\n\\n"
sys.stdin.readline()
sys.stdout.buffer.write(LISTING if sys.argv[1] == "l" else {stream!r})
"""


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in is a script run by its first line")
@pytest.mark.parametrize(("stream", "expected"), [(b"goodbad!", [{"name": "bad", "reason": "unreadable"}]), (b"goodba", None)])
def test_a_run_that_ends_with_0_names_items_by_crc_only_when_the_lengths_add_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stream: bytes, expected: list[dict[str, str]] | None
) -> None:
    """SZP-016: a stand-in 7-Zip, since 7-Zip itself reports a checksum it can see."""
    fake = tmp_path / "fake-7zz"
    fake.write_text(_FAKE.format(python=sys.executable, good=zlib.crc32(b"good"), stream=stream), encoding="utf-8")
    fake.chmod(0o755)
    context, case_dir = _case(tmp_path, {"x.7z": b"x"}, executable=fake)

    status = _status(context, _run(context, case_dir, monkeypatch, "x.7z"))

    assert (status.error_code, _derived(case_dir)) == ("E_ADHOC_INPUT_UNPARSEABLE", []), status.message
    got = None if status.dump_failures is None else status.dump_failures.model_dump()["targets"]
    assert got == expected


# --- a failure reported as a wrong password (SZP-017) ----------------------------------------------------------------------------


@needs_sevenzip
@pytest.mark.parametrize(("name", "switches"), [("ns.7z", ("-ms=off",)), ("a.zip", ("-mem=AES256",))])
def test_a_damaged_encrypted_item_is_returned_though_the_password_is_right(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, switches: tuple[str, ...]
) -> None:
    assert SEVENZIP is not None
    context, case_dir = _case(tmp_path, {name: _damaged(SEVENZIP, tmp_path, name, f"-p{SECRET}", *switches)}, executable=SEVENZIP)

    status = _status(context, _run(context, case_dir, monkeypatch, name, password=SECRET))

    assert (status.state, status.error_code) == ("failed", "E_ADHOC_PASSWORD_REQUIRED"), status.message
    assert "reason: wrong" in status.message
    assert "damaged encrypted data" in status.message
    assert "args.paths" in status.message
    assert status.dump_failures.model_dump()["targets"] == [{"name": "f2", "reason": "unreadable"}]
    others = ["f0", "f1", "f3", "f4"]
    again = _run(context, case_dir, monkeypatch, name, password=SECRET, paths=others)
    assert _status(context, again).state == "completed", _status(context, again).message
    assert SECRET not in _records_text(case_dir)


@needs_sevenzip
def test_a_wrong_password_names_what_was_selected_and_a_missing_one_names_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """And an encrypted header, which fails at the listing, names nothing either."""
    assert SEVENZIP is not None
    data = make(SEVENZIP, tmp_path / "made" / "d.zip", {"a": b"1" * 100, "b": b"2" * 100}, f"-p{SECRET}", "-mem=AES256")
    header = make(SEVENZIP, tmp_path / "made" / "h.7z", {"a": b"1" * 100}, f"-p{SECRET}", "-mhe=on")
    context, case_dir = _case(tmp_path, {"d.zip": data.read_bytes(), "h.7z": header.read_bytes()}, executable=SEVENZIP)

    selected = _status(context, _run(context, case_dir, monkeypatch, "d.zip", password=WRONG, paths=["b"]))
    missing = _status(context, _run(context, case_dir, monkeypatch, "d.zip"))
    listing = _status(context, _run(context, case_dir, monkeypatch, "h.7z", password=WRONG))

    assert [item.error_code for item in (selected, missing, listing)] == ["E_ADHOC_PASSWORD_REQUIRED"] * 3
    assert selected.dump_failures.model_dump()["targets"] == [{"name": "b", "reason": "unreadable"}]
    assert (missing.dump_failures, listing.dump_failures) == (None, None)


_LATE = """#!{python}
import sys
sys.stdin.readline()
if sys.argv[1] == "l":
    sys.stdout.buffer.write(b"--\\nType = zip\\n\\n----------\\nPath = a\\nSize = 4\\nEncrypted = +\\n\\n")
    sys.exit(0)
sys.stderr.buffer.write(b"WARNING: something else about the archive\\n" * 5000 + b"ERROR: Wrong password : a\\n")
sys.exit(2)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in is a script run by its first line")
def test_a_password_line_past_the_kept_diagnostics_still_decides_the_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "fake-7zz"
    fake.write_text(_LATE.format(python=sys.executable), encoding="utf-8")
    fake.chmod(0o755)
    context, case_dir = _case(tmp_path, {"x.zip": b"x"}, executable=fake)

    status = _status(context, _run(context, case_dir, monkeypatch, "x.zip", password=WRONG))

    assert status.error_code == "E_ADHOC_PASSWORD_REQUIRED", status.message
    assert "reason: wrong" in status.message
    assert status.dump_failures.model_dump()["targets"] == [{"name": "a", "reason": "unreadable"}]


@pytest.mark.parametrize("step", [1000, 200_000])
def test_a_password_line_too_long_to_name_anything_is_still_a_password_line(step: int) -> None:
    named = sevenzip.Named([_entry("a")])
    stderr = b"ERROR: Wrong password : " + b"z" * 70_000 + b"\n"
    for start in range(0, len(stderr), step):
        named.feed(stderr[start : start + step])
    named.close()

    assert (named.password_error, named.found) == (True, set())


def test_the_rest_of_a_line_given_up_is_never_read_as_the_start_of_one() -> None:
    """The same bytes whole or in pieces: a line that merely holds the words further on is no password line."""
    stderr = b"WARNING: " + b"z" * 70_000 + b"ERROR: Wrong password : a\n"
    for step in (len(stderr), 65_546, 1000):
        named = sevenzip.Named([_entry("a")])
        for start in range(0, len(stderr), step):
            named.feed(stderr[start : start + step])
        named.close()
        assert (named.password_error, named.found) == (False, set()), step


def test_a_repeated_line_of_a_name_many_items_share_is_taken_once() -> None:
    streamed = [_entry("same") for _ in range(8000)]
    started = time.monotonic()

    assert len(_named(streamed, b"ERROR: CRC Failed : same\n" * 8000, 4096)) == 8000
    assert time.monotonic() - started < 2


def test_a_password_across_the_cut_of_a_long_name_is_replaced_before_the_name_is_cut(tmp_path: Path) -> None:
    name = "../" + "n" * 1010 + SECRET + "tail"
    held = tmp_path / "held"
    held.write_bytes(b"")

    placed = place_items([Item(0, name, 0, held)], tmp_path / "files", shown=lambda value: sevenzip.shown_name(value, SECRET))

    ((target,),) = [placed.failures]
    assert SECRET[:8] not in target["name"]
    assert len(target["name"]) <= 1024


def test_standard_error_is_read_to_its_end_within_the_runs_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow reader of standard error is waited for beyond the short drain, and the run's timeout still bounds it."""
    monkeypatch.setattr(tool_exec, "_FINAL_DRAIN_SECONDS", 0.05)
    seen: list[bytes] = []

    def slow(chunk: bytes) -> None:
        time.sleep(1.0)
        seen.append(chunk)

    command = [sys.executable, "-c", "import sys; sys.stderr.write('x' * 10)"]
    tool_exec.run_tool_piped(command, tool_name="t", stdin_data=b"", consume=lambda _chunk: True, on_stderr=slow, timeout_seconds=30.0)
    assert b"".join(seen) == b"x" * 10
    with pytest.raises(RuntimeError, match=r"^E_TOOL_TIMEOUT"):
        tool_exec.run_tool_piped(command, tool_name="t", stdin_data=b"", consume=lambda _chunk: True, on_stderr=slow, timeout_seconds=0.5)


def test_a_tool_that_outlives_the_timeout_is_reported_as_timed_out_after_its_input_was_closed() -> None:
    """Both runs that feed standard input stop a tool still running with that input already closed."""
    command = [sys.executable, "-c", "import time; time.sleep(60)"]
    with pytest.raises(RuntimeError, match=r"^E_TOOL_TIMEOUT"):
        tool_exec.run_tool_piped(command, tool_name="t", stdin_data=b"", consume=lambda _chunk: True, timeout_seconds=0.5)
    with pytest.raises(RuntimeError, match=r"^E_TOOL_TIMEOUT"):
        tool_exec.run_tool_with_input(command, tool_name="t", chunks=[], timeout_seconds=0.5)


@pytest.mark.parametrize("cut", [0, 1, 2, None])
def test_a_line_of_exactly_the_longest_length_is_matched_wherever_its_end_is_split(cut: int | None) -> None:
    """A CRLF line whose body is 64 KiB: whole, and split before the CR, between CR and LF, and after the LF."""
    name = "n" * (64 * 1024 - len("ERROR: CRC Failed : "))
    line = b"ERROR: CRC Failed : " + name.encode() + b"\r\n"
    assert len(line) == 64 * 1024 + 2
    named = sevenzip.Named([_entry(name)])
    parts = [line] if cut is None else [line[: len(line) - 2 + cut], line[len(line) - 2 + cut :]]
    for part in parts:
        named.feed(part)
    named.close()

    assert named.found == {0}


def test_a_repeated_line_never_reaches_a_name_that_differs_by_a_carriage_return() -> None:
    streamed = [_entry("a"), _entry("a\r"), _entry("b\r")]

    assert _named(streamed, b"ERROR: CRC Failed : a\n" * 3) == {0}
    # Only the name with the carriage return is there: the line's end took it, and it is still that item however often.
    assert _named(streamed, b"ERROR: CRC Failed : b\r\n" * 3) == {2}
