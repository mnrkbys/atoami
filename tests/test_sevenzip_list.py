# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``sevenzip.list`` (docs/mcp/06-evidence-access.md「7-Zip」, ADR-0224, docs/design/14-quality-and-ops.md 14.78 SZP-001 to SZP-006, SZP-009 to SZP-011, SZP-015).

The reading of 7-Zip's output and the records need no 7-Zip. The jobs that run it use the installed one and skip without it.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3
import tarfile
import zipfile
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.core import adhoc_launch
from atoami.core.adhoc_jobs import job_dir, read_job
from atoami.core.operation_log import operation_log_path
from atoami.mcp import adhoc_memory, adhoc_result, operation_status
from atoami.runners.files import sevenzip
from atoami.runners.memory.adhoc import AdhocParamError
from atoami.runners.memory.adhoc_worker import run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, give_table, write_files
from tests.mcp_harness import make_context, write_case
from tests.sevenzip_support import installed, make
from tests.test_mcp_adhoc_memory import _access_rows, _dispatched, _failure, _spawn_with

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext

COLLECTION = "file_collection-001"
SECRET = "SECRET-archive-password-0123"  # noqa: S105 -- a marker that must reach job.json and no other record
SEVENZIP = installed()
needs_sevenzip = pytest.mark.skipif(SEVENZIP is None, reason="7-Zip is not installed (setup-tools install --tool sevenzip)")


@pytest.fixture(autouse=True)
def _fast_start_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adhoc_launch, "_START_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(adhoc_launch, "_START_POLL_SECONDS", 0.02)


def _case(tmp_path: Path, files: dict[str, bytes], *, executable: Path | None = None) -> tuple[McpContext, Path]:
    root = write_files(tmp_path / "evidence", files)
    case_dir = write_case(
        tmp_path / "cases",
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry(COLLECTION, "file_collection", root)]}],
    )
    give_table(case_dir, root, COLLECTION)
    if executable is None:
        executable = tmp_path / "stand-in-7zz"
        executable.write_text("", encoding="utf-8")
    tools_yaml = tmp_path / "tools.yaml"
    tools_yaml.write_text(yaml.safe_dump({"tools": {"sevenzip": str(executable)}}), encoding="utf-8")
    context = replace(make_context(tmp_path / "cases"), tools_config_path=tools_yaml)
    context.mcp_config.mcp.adhoc.files.max_concurrent = 100
    return context, case_dir


def _request(path: str, **args: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's arguments
    request = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": COLLECTION, "path": path, "tool": "sevenzip.list"}
    return request | ({"args": args} if args else {})


def _accept(context: McpContext, monkeypatch: pytest.MonkeyPatch, request: dict[str, Any]) -> str:
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        return _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, request).operation_id


def _run(context: McpContext, case_dir: Path, monkeypatch: pytest.MonkeyPatch, path: str, *, max_rows: int = 1000, **args: Any) -> str:  # noqa: ANN401
    operation_id = _accept(context, monkeypatch, _request(path, **args))
    run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=120.0,
        max_rows=max_rows,
    )
    return operation_id


def _result(context: McpContext, operation_id: str) -> Any:  # noqa: ANN401 -- the tool's result model
    return adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id, "limit": 100})


def _rows(context: McpContext, operation_id: str) -> dict[str, dict[str, Any]]:
    return {row["path"]: row for row in _result(context, operation_id).items}


def _status(context: McpContext, operation_id: str) -> Any:  # noqa: ANN401 -- the tool's result model
    return asyncio.run(operation_status.GET_OPERATION_STATUS_TOOL.handler(context, {"case_id": CASE_ID, "operation_ids": [operation_id]})).operations[
        0
    ]


def _records_text(case_dir: Path) -> str:
    """Every record that outlives the job's directory, as text."""
    text = []
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        text += [json.dumps(row, default=str) for row in conn.execute("SELECT * FROM operation_entries")]
    text.append(json.dumps(_access_rows(case_dir), default=str))
    return "\n".join(text)


# --- the pure parts ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "field"),
    [
        ({"password": ""}, "password"),
        ({"password": "x" * 1025}, "password"),
        ({"password": "a\nb"}, "password"),
        ({"password": "a\rb"}, "password"),
        ({"password": "a\0b"}, "password"),
        ({"password": "\ud800"}, "password"),
        ({"password": 1}, "password"),
        ({"name_encoding": "utf-16"}, "name_encoding"),
        ({"name_encoding": ["cp932"]}, "name_encoding"),
        ({"paths": ["a"]}, "paths"),
        ([], "args"),
    ],
)
def test_arguments_outside_the_table_are_refused(args: object, field: str) -> None:
    """SZP-001: and the refusal never quotes the password."""
    with pytest.raises(AdhocParamError) as caught:
        sevenzip.validate_args("sevenzip.list", args)
    assert caught.value.field == field
    assert "x" * 20 not in caught.value.reason


def test_a_password_is_shown_as_given_and_never_by_value_or_hash() -> None:
    assert sevenzip.public_args({"password": SECRET, "name_encoding": "cp932"}) == {"name_encoding": "cp932", "password_given": True}
    assert sevenzip.public_args({}) == {}
    assert sevenzip.stdin_data({"password": " a b "}) == b" a b \n"
    assert sevenzip.stdin_data({}) == b"\n"
    assert all("password" not in part and not part.startswith("-p") for part in sevenzip.build_list_command(Path("7zz"), Path("a.7z")))


_LISTING = (
    b"\n7-Zip (z) 26.06 (x64) : Copyright\n\n--\nPath = a.zip\nType = zip\nPhysical Size = 1\nComment = \n{\nType = 7z\n----------\nPath = fake\n\n}\n\n"
    b"----------\nPath = real\nFolder = -\nSize = 3\nModified = 2020-01-02 03:04:06Z\nAttributes = V 01800000 0rw-------\nCRC = 00000001\nEncrypted = -\n"
    b"Characteristics = \n\nPath = utc\nFolder = -\nSize = 4\nModified = 2023-11-14 22:13:20.1234567Z\nCharacteristics = UT:M:1\nEncrypted = +\n"
)


@pytest.mark.parametrize("step", [1, 7, 4096])
def test_the_listing_is_read_from_the_last_separator_however_it_arrives(step: int) -> None:
    """SZP-004: a comment of the archive that holds a separator and a fake item adds nothing; chunks may split any line."""
    listing = sevenzip.Listing(max_items=10)
    for start in range(0, len(_LISTING), step):
        assert listing.feed(_LISTING[start : start + step])
    listing.close()

    assert (listing.format, listing.version, listing.truncated) == ("zip", "26.06", False)
    records = sevenzip.records(listing, input_name="a.zip", name_encoding=None)
    assert [record["path"] for record in records] == ["real", "utc"]
    # A DOS time has no zone: nothing is claimed as UTC. The entry with an extra field that stores UTC has it.
    assert (records[0]["modified"], records[0]["modified_local"]) == (None, "2020-01-02 03:04:06")
    assert (records[1]["modified"], records[1]["modified_local"]) == ("2023-11-14T22:13:20.123456Z", None)
    assert [record["encrypted"] for record in records] == [False, True]


@pytest.mark.parametrize("step", [1, 7, 4096])
def test_more_items_than_kept_inside_a_comment_do_not_end_the_reading(step: int) -> None:
    """SZP-004 with SZP-010: a comment with a separator and more fake items than are kept; the items after the real separator are the result."""
    output = _LISTING.replace(b"Path = fake\n\n", b"Path = fake\n\nPath = fake2\n\nPath = fake3\n\n")
    listing = sevenzip.Listing(max_items=1)
    for start in range(0, len(output), step):
        assert listing.feed(output[start : start + step])
    listing.close()

    assert [item[b"Path"] for item in listing.items] == [b"real"]
    assert listing.truncated  # the real items are two
    assert listing.format == "zip"


def test_a_comment_alone_over_the_bound_does_not_mark_the_result_truncated() -> None:
    listing = sevenzip.Listing(max_items=1)
    listing.feed(b"--\nType = zip\nComment = \n{\n----------\nPath = x\n\nPath = y\n\n}\n\n----------\nPath = real\n\n")
    listing.close()

    assert ([item[b"Path"] for item in listing.items], listing.truncated) == ([b"real"], False)


@pytest.mark.parametrize(
    ("item", "kind"),
    [
        ({b"Attributes": b"D drwxr-xr-x"}, "directory"),
        ({b"Attributes": b"D"}, "directory"),
        ({b"Folder": b"+"}, "directory"),
        ({b"Folder": b"-", b"Attributes": b" lrwxrwxrwx"}, "symlink"),
        ({b"Mode": b"lrw-r--r--", b"Symbolic Link": b"/tmp"}, "symlink"),
        ({b"Hard Link": b"a"}, "hardlink"),
        ({b"Mode": b"crw-r--r--"}, "device"),
        ({b"Mode": b"brw-r--r--"}, "device"),
        ({b"Mode": b"prw-r--r--"}, "fifo"),
        ({b"Folder": b"-", b"Attributes": b"V 01800000 0rw-------"}, "file"),
        ({}, "file"),
    ],
)
def test_the_type_of_an_item(item: dict[bytes, bytes], kind: str) -> None:
    assert sevenzip.entry_type(item) == kind


def test_a_name_that_is_not_utf_8_keeps_its_bytes_and_is_read_in_the_encoding_asked_for() -> None:
    """SZP-015: a UTF-8 name is never reread; one the encoding cannot read is shown with replacement characters."""
    raw = "日本.txt".encode("cp932")
    assert sevenzip.decode_name(raw, "cp932") == ("日本.txt", raw.hex(), True)
    assert sevenzip.decode_name("日本.txt".encode(), "cp932") == ("日本.txt", None, True)
    name, path_hex, exact = sevenzip.decode_name(raw, None)
    assert ("�" in name, path_hex, exact) == (True, raw.hex(), False)
    assert sevenzip.decode_name(b"\x81\x20", "cp932")[2] is False


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        (b"ERROR: Wrong password : a\n", True),
        (b"ERROR: Data Error in encrypted file. Wrong password? : a\n", True),
        (b"ERROR: CRC Failed in encrypted file. Wrong password? : a\n", True),
        (b"ERROR: /x/a.7z : Cannot open encrypted archive. Wrong password?\n", True),
        (b"ERROR: /x/a.7z\nCannot open encrypted archive. Wrong password?\n", True),
        (b"ERROR: CRC Failed : Wrong password.txt\n", False),
        (b"ERROR: /x/a : Cannot open the file as archive\n", False),
    ],
)
def test_a_password_failure_is_told_by_7_zips_own_lines(stderr: bytes, expected: bool) -> None:
    assert sevenzip.is_password_error(stderr) is expected


# --- acceptance (a stand-in executable: nothing is run) ----------------------------------------------------------------------


def test_the_password_is_kept_in_job_json_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-006: the acceptance record, the access log and the job list say at most that one was given; deleting the job removes it."""
    context, case_dir = _case(tmp_path, {"a.7z": b"x"})

    operation_id = _accept(context, monkeypatch, _request("a.7z", password=SECRET, name_encoding="cp932"))

    job = read_job(case_dir, operation_id)
    assert job is not None
    assert job["args"] == {"password": SECRET, "name_encoding": "cp932"}
    assert job["max_memory_mb"] == context.mcp_config.mcp.adhoc.sevenzip.max_memory_mb
    (entry,) = _access_rows(case_dir)
    assert entry["tool"] == "sevenzip"
    assert entry["args"]["args"] == {"password_given": True, "name_encoding": "cp932"}
    listed = adhoc_result.LIST_ADHOC_JOBS_TOOL.handler(context, {"case_id": CASE_ID})
    assert SECRET not in _records_text(case_dir) + listed.model_dump_json()
    holders = [path for path in case_dir.rglob("*") if path.is_file() and SECRET.encode() in path.read_bytes()]
    assert holders == [job_dir(case_dir, operation_id) / "job.json"]


def test_a_refused_request_does_not_record_the_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path, {"a.7z": b"x"})

    error = _failure(lambda: _accept(context, monkeypatch, _request("a.7z", password=SECRET, name_encoding="nope"))).error_object

    assert error.error_code == "E_ADHOC_PARAM_INVALID"
    assert SECRET not in json.dumps(_access_rows(case_dir)) + error.model_dump_json()


def test_the_tool_is_unavailable_without_7_zip_or_when_switched_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _case_dir = _case(tmp_path, {"a.7z": b"x"})
    context.mcp_config.mcp.adhoc.sevenzip.enabled = False
    assert _failure(lambda: _accept(context, monkeypatch, _request("a.7z"))).error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"

    context.mcp_config.mcp.adhoc.sevenzip.enabled = True
    context.tools_config_path.write_text("tools: {}\n", encoding="utf-8")
    assert _failure(lambda: _accept(context, monkeypatch, _request("a.7z"))).error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"


# --- jobs that run 7-Zip ----------------------------------------------------------------------------------------------------

FILES = {"dir/a.txt": b"hello\n", "dir/sub/b.txt": b"world world\n", "empty": b""}


def _archives(tmp_path: Path) -> dict[str, bytes]:
    assert SEVENZIP is not None
    made = {
        "plain.7z": make(SEVENZIP, tmp_path / "made" / "plain.7z", FILES),
        "plain.zip": make(SEVENZIP, tmp_path / "made" / "plain.zip", FILES),
        "plain.tar": make(SEVENZIP, tmp_path / "made" / "plain.tar", FILES),
        "data.7z": make(SEVENZIP, tmp_path / "made" / "data.7z", FILES, f"-p{SECRET}"),
        "head.7z": make(SEVENZIP, tmp_path / "made" / "head.7z", FILES, f"-p{SECRET}", "-mhe=on"),
    }
    return {name: path.read_bytes() for name, path in made.items()}


@needs_sevenzip
@pytest.mark.parametrize("name", ["plain.7z", "plain.zip", "plain.tar"])
def test_a_listing_gives_the_items_and_the_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """SZP-002, SZP-003: sizes, types, UTC times, and what the archive is."""
    context, case_dir = _case(tmp_path, _archives(tmp_path), executable=SEVENZIP)

    operation_id = _run(context, case_dir, monkeypatch, name)

    assert _status(context, operation_id).state == "completed", _status(context, operation_id).message
    result = _result(context, operation_id)
    rows = {row["path"]: row for row in result.items}
    assert (rows["dir"]["type"], rows["dir/a.txt"]["type"], rows["dir/a.txt"]["size"], rows["empty"]["size"]) == ("directory", "file", 6, 0)
    assert rows["dir/a.txt"]["modified"].endswith("Z")
    assert rows["dir/a.txt"]["modified_unix_ms"] > 0
    assert rows["dir/a.txt"]["modified_local"] is None
    assert result.archive["type"] == name.rsplit(".", 1)[1]
    assert result.archive["headers_encrypted"] is False
    assert result.tool.name == "7-Zip"
    assert result.tool.version not in (None, "unknown")
    assert not (job_dir(case_dir, operation_id) / "sevenzip-input").exists()


@needs_sevenzip
def test_passwords(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-005: data-only encryption lists without one; an encrypted header says missing or wrong and opens with the right one."""
    context, case_dir = _case(tmp_path, _archives(tmp_path), executable=SEVENZIP)

    data = _run(context, case_dir, monkeypatch, "data.7z")
    assert _rows(context, data)["dir/a.txt"]["encrypted"] == 1
    assert _result(context, data).archive["headers_encrypted"] is False

    for args, reason in [({}, "missing"), ({"password": "not-it"}, "wrong")]:
        failed = _run(context, case_dir, monkeypatch, "head.7z", **args)
        status = _status(context, failed)
        assert (status.state, status.error_code) == ("failed", "E_ADHOC_PASSWORD_REQUIRED")
        assert f"reason: {reason}" in status.message
        with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
            (details,) = conn.execute(
                "SELECT details FROM operation_entries WHERE operation_id = ? AND event_type = 'adhoc_analysis_finish'", (failed,)
            ).fetchone()
        assert json.loads(details)["reason"] == reason
        assert str(case_dir) not in (status.tool_error or "")

    opened = _run(context, case_dir, monkeypatch, "head.7z", password=SECRET)
    result = _result(context, opened)
    assert result.archive["headers_encrypted"] is True
    assert result.args == {"password_given": True}
    assert "dir/a.txt" in {row["path"] for row in result.items}
    assert SECRET not in _records_text(case_dir) + result.model_dump_json()


@needs_sevenzip
def test_a_cp932_name_is_read_when_asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-015: a ZIP entry without the UTF-8 flag, beside one with a UTF-8 name."""
    raw = "日本".encode("cp932")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        # A ``ZipInfo`` of its own name carries the date 1980-01-01 00:00:00 and no extra field: a DOS time alone.
        archive.writestr(zipfile.ZipInfo("AAAA.txt"), "x")
        archive.writestr(zipfile.ZipInfo("héllo.txt"), "y")
    context, case_dir = _case(tmp_path, {"j.zip": buffer.getvalue().replace(b"AAAA", raw)}, executable=SEVENZIP)

    plain = _rows(context, _run(context, case_dir, monkeypatch, "j.zip"))
    read = _rows(context, _run(context, case_dir, monkeypatch, "j.zip", name_encoding="cp932"))

    if os.name == "nt":  # 06章「名前の文字コード」: ``path_hex`` is Linux's
        assert "日本.txt" in read
        return
    expected_hex = (raw + b".txt").hex()
    assert [(row["path_hex"], "�" in path) for path, row in plain.items() if row["path_hex"]] == [(expected_hex, True)]
    assert read["日本.txt"]["path_hex"] == expected_hex
    assert read["héllo.txt"]["path_hex"] is None
    # A DOS time: no zone, so the wall clock and no UTC.
    assert read["日本.txt"]["modified"] is None
    assert read["日本.txt"]["modified_local"] == "1980-01-01 00:00:00"


@needs_sevenzip
def test_other_volumes_beside_the_file_are_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-011: the first volume of a split archive is listed alone, whatever lies beside it in the artifact."""
    assert SEVENZIP is not None
    make(SEVENZIP, tmp_path / "made" / "v.7z", {"big": bytes(range(256)) * 40}, "-v1k", "-mx=0")
    volumes = {path.name: path.read_bytes() for path in sorted((tmp_path / "made").glob("v.7z.*"))}
    assert len(volumes) > 1
    context, case_dir = _case(tmp_path, volumes, executable=SEVENZIP)

    operation_id = _run(context, case_dir, monkeypatch, "v.7z.001")

    assert _status(context, operation_id).error_code == "E_ADHOC_INPUT_UNPARSEABLE"


@needs_sevenzip
def test_a_file_that_is_no_archive_fails_with_7_zips_lines_and_no_server_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-009."""
    context, case_dir = _case(tmp_path, {"junk.bin": b"not an archive " * 20}, executable=SEVENZIP)

    status = _status(context, _run(context, case_dir, monkeypatch, "junk.bin"))

    assert (status.state, status.error_code) == ("failed", "E_ADHOC_INPUT_UNPARSEABLE")
    assert "ERROR" in status.tool_error
    assert str(case_dir) not in status.tool_error + status.message


@needs_sevenzip
def test_no_diagnostic_holds_the_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-006: a file named like the password, which 7-Zip's own line quotes."""
    context, case_dir = _case(tmp_path, {f"{SECRET}.bin": b"not an archive " * 20}, executable=SEVENZIP)

    status = _status(context, _run(context, case_dir, monkeypatch, f"{SECRET}.bin", password=SECRET))

    assert status.error_code == "E_ADHOC_INPUT_UNPARSEABLE"
    assert "<password>" in status.tool_error
    assert SECRET not in status.tool_error + status.message


@needs_sevenzip
def test_the_input_is_copied_where_no_link_can_be_made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-011: the one verified file is copied alone."""

    def refused(*_args: object, **_kwargs: object) -> None:
        raise PermissionError

    context, case_dir = _case(tmp_path, _archives(tmp_path), executable=SEVENZIP)
    monkeypatch.setattr(Path, "symlink_to", refused)

    operation_id = _run(context, case_dir, monkeypatch, "plain.7z")

    assert "dir/a.txt" in _rows(context, operation_id)
    assert not (job_dir(case_dir, operation_id) / "sevenzip-input").exists()


@needs_sevenzip
def test_a_listing_is_cut_at_max_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-010."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for number in range(3000):
            archive.addfile(tarfile.TarInfo(f"f{number:05}"))
    context, case_dir = _case(tmp_path, {"many.tar": buffer.getvalue()}, executable=SEVENZIP)

    operation_id = _run(context, case_dir, monkeypatch, "many.tar", max_rows=5)

    result = _result(context, operation_id)
    assert (result.result_count, result.truncated) == (5, True)


_FORGED_COMMENT = b"line1\n--\nType = X\nComment = \n{\n----------\nPath = fake\n\nlast"


def _listing_of(output: bytes, step: int = 4096) -> sevenzip.Listing:
    listing = sevenzip.Listing(max_items=10)
    for start in range(0, len(output), step):
        listing.feed(output[start : start + step])
    listing.close()
    return listing


@pytest.mark.parametrize("step", [1, 7, 4096])
def test_a_comment_line_that_looks_like_a_header_does_not_change_the_header(step: int) -> None:
    """KPL-007: ``--``, ``Type = X`` and ``Comment = `` between the braces are the comment's text; the archive's ``Type`` stays."""
    output = b"\n7-Zip (z) 26.06 (x64) : Copyright\n\n--\nPath = a.zip\nType = zip\nPhysical Size = 1\nComment = \n{\n" + _FORGED_COMMENT
    output += b"\n}\n\n----------\nPath = real\nFolder = -\nSize = 3\n\n"

    listing = _listing_of(output, step)

    assert (listing.format, listing.header[b"Path"]) == ("zip", b"a.zip")
    assert [item[b"Path"] for item in listing.items] == [b"real"]


def test_a_closing_brace_inside_the_comment_does_not_reopen_the_header() -> None:
    """KPL-007: the header is frozen from the empty ``Comment = `` until the items, whatever the comment holds."""
    listing = _listing_of(b"--\nType = zip\nComment = \n{\n}\n--\nType = X\nPath = other\n}\n\n----------\nPath = real\n\n")

    assert (listing.format, listing.header[b"Type"]) == ("zip", b"zip")
    assert [item[b"Path"] for item in listing.items] == [b"real"]


def test_a_comment_line_cannot_clear_the_header_before_the_type_is_known() -> None:
    """KPL-007: without the skip, the ``--`` line of the comment emptied the header and the format was lost (7-Zip 26.06)."""
    listing = _listing_of(b"--\nType = 7z\nComment = \n{\n--\n}\n\n----------\nPath = real\n\n")

    assert listing.format == "7z"


@needs_sevenzip
def test_the_real_7zip_prints_a_forged_comment_between_braces_and_the_format_survives(tmp_path: Path) -> None:
    """KPL-007: a zip whose comment holds header-shaped lines, listed by the installed 7-Zip."""
    import subprocess
    import zipfile

    archive = tmp_path / "comment.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("a.txt", b"hi")
        handle.comment = _FORGED_COMMENT
    assert SEVENZIP is not None
    completed = subprocess.run(  # noqa: S603 -- the test's own archive
        sevenzip.build_list_command(SEVENZIP, archive), capture_output=True, check=True, stdin=subprocess.DEVNULL
    )

    listing = _listing_of(completed.stdout)

    assert listing.format == "zip"
    assert [item[b"Path"] for item in listing.items] == [b"a.txt"]


@pytest.mark.parametrize(("windows", "shown"), [(True, "dir/a.txt"), (False, "dir\\a.txt")])
def test_a_backslash_is_a_separator_only_in_the_listing_of_windows_7_zip(monkeypatch: pytest.MonkeyPatch, *, windows: bool, shown: str) -> None:
    """06章「7-Zip」: one spelling of a name for ``path``, ``link_target`` and ``paths``; the stored name goes back to 7-Zip as printed."""
    monkeypatch.setattr(sevenzip, "_WINDOWS", windows)
    wanted = sevenzip.Wanted([shown], name_encoding=None, input_name="a.zip")
    listing = sevenzip.Listing(10, wanted)
    listing.feed(b"----------\nPath = dir\\a.txt\nHard Link = dir\\b.txt\n\n")
    listing.close()

    rows = sevenzip.records(listing, input_name="a.zip", name_encoding=None)

    assert [(row["path"], row["link_target"]) for row in rows] == [(shown, shown.replace("a.txt", "b.txt"))]
    assert sevenzip.entries(listing, rows, name_encoding=None)[0].raw == b"dir\\a.txt"


def test_a_tar_read_one_character_a_byte_gives_back_its_stored_names() -> None:
    """SZP-021: what the Windows 7-Zip prints under ``-mcp=28591`` -- ``\\`` separates, ``U+F05C`` is a backslash of the name."""
    printed = {
        "Path": "\x95\uf05c\x8e\xa6.txt",  # 表示.txt in cp932, whose first character ends in 0x5C
        "Symbolic Link": "x\\y/\x95\\",  # a link's target is printed as stored
    }
    listing = sevenzip.Listing(10, byte_names=True)
    block = "".join(f"{key} = {value}\n" for key, value in printed.items())
    listing.feed(f"----------\n{block}\nPath = d\\\xee\xbe\x95\n\n".encode())
    listing.close()

    rows = sevenzip.records(listing, input_name="a.tar", name_encoding="cp932")

    assert [(row["path"], row["path_hex"], row["link_target"]) for row in rows] == [
        ("表示.txt", "955c8ea62e747874", "x\\y/表"),
        ("d/\uef95", None, None),  # a name that really is U+EF95 in UTF-8 stays itself
    ]
    assert sevenzip.entries(listing, rows, name_encoding="cp932")[0].raw == printed["Path"].encode()
