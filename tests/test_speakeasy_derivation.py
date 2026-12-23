# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``speakeasy.emulate`` as a derivation (docs/design/14-quality-and-ops.md 14.70: EMU-004 to EMU-006, EMU-011, EMU-014 to EMU-016, EMU-018).

The stub of ``tests.test_speakeasy_emulate`` stands in for ``speakeasy``: it writes the report and the zip the plan gives. The reports and
zips here are made by hand, and a zip that is not laid out as speakeasy writes it is built byte by byte.
"""

# ruff: noqa: S101

from __future__ import annotations

import base64
import hashlib
import io
import json
import struct
import zipfile
import zlib
from pathlib import Path
from typing import Any

import pytest
import yaml

from atoami.core.adhoc_jobs import job_dir, read_job
from atoami.mcp import adhoc_derivation
from atoami.runners.files import speakeasy_dump
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID
from tests.mcp_harness import operation_status
from tests.test_file_jobs import (
    _fast_start_watch,  # noqa: F401 -- an autouse fixture the module's tests rely on
)
from tests.test_mcp_adhoc_memory import _dispatched, _failure, _spawn_with
from tests.test_speakeasy_emulate import FILES, SHELLCODE_FILE, TOOL, _accepting_context, _event, _fake, _request, _runs

ANSWER = bytes.fromhex("08000000") + b"\x90" * 7 + b"\xcc"
RECEIVED = b"\x90" * 7 + b"\xcc"  # speakeasy's 8-byte answer


def _content(data: bytes, *, compression: str = "zlib") -> tuple[str, dict[str, Any]]:
    """The report's ``data`` entry for ``data``: its key (the SHA-256) and the zlib, Base64 form."""
    key = hashlib.sha256(data).hexdigest()
    return key, {"compression": compression, "encoding": "base64", "size": len(data), "data": base64.b64encode(zlib.compress(data)).decode()}


def _document(*regions: tuple[str, list[bytes]], received: list[bytes] | None = None, entries: dict[str, Any] | None = None) -> dict[str, Any]:
    """A report with one run: the received chunks as ``data_in`` events, and each ``(region, snapshots)`` as dynamic code."""
    data: dict[str, Any] = {}
    events = []
    for chunk in RECEIVED_DEFAULT if received is None else received:
        key, entry = _content(chunk)
        data[key] = entry
        events.append(_event("net_traffic", 10, server="1.2.3.4", port=443, proto="tcp", type="data_in", data_ref=key))
    dynamic = []
    for region, snapshots in regions:
        contents = []
        for number, snapshot in enumerate(snapshots):
            key, entry = _content(snapshot)
            data[key] = entry
            contents.append({"pos": {"tick": 100 + number, "tid": 1, "pid": 2, "pc": region}, "data_ref": key})
        dynamic.append({"region": region, "size": 4096, "tag": "api.VirtualAlloc", "contents": contents, "limit_reached": False})
    data.update(entries or {})
    return {"data": data, "runs": [{"type": "module_entry", "events": events, "dynamic_code": dynamic, "dropped_files": []}]}


RECEIVED_DEFAULT = [bytes.fromhex("08000000"), RECEIVED]


def _zip(files: list[tuple[str, bytes]], *, manifest: Any = None, manifest_name: str = "speakeasy_manifest.json") -> bytes:  # noqa: ANN401 -- the manifest as the test wants it
    """A zip as speakeasy writes it: each file by its basename, then the manifest (its path, name, size and SHA-256 for each)."""
    entries = [
        {"path": f"C:\\Users\\victim\\{name}", "file_name": name, "size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
        for name, content in files
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files:
            archive.writestr(name, content)
        if manifest_name:
            archive.writestr(manifest_name, json.dumps(entries if manifest is None else manifest))
    return buffer.getvalue()


def _derive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    document: dict[str, Any] | None,
    *,
    zip_bytes: bytes | None = None,
    settings: dict[str, int] | None = None,
    **request: object,
) -> tuple[Any, Path, str, Any, Path]:
    plan: dict[str, Any] = {"report": document if document is not None else _document()}
    if zip_bytes is not None:
        plan["zip_hex"] = zip_bytes.hex()
    stub, argvfile = _fake(tmp_path, monkeypatch, plan)
    context, case_dir, _root = _accepting_context(tmp_path, stub)
    context.mcp_config.mcp.adhoc.files.max_concurrent = 20
    for name, value in (settings or {}).items():
        setattr(context.mcp_config.mcp.adhoc.speakeasy, name, value)
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = _dispatched(adhoc_derivation.START_ADHOC_DERIVATION_TOOL, context, _request(**request)).operation_id
    end = run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=60.0,
        max_rows=1000,
    )
    return context, case_dir, operation_id, end, argvfile


def _derived(case_dir: Path) -> dict[str, Any]:
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    return {a["artifact_id"]: a for a in manifest["hosts"][0]["artifacts"] if a["type"] == "derived_files"}


def _root(case_dir: Path) -> Path:
    """The directory the registered ``derived_files`` is, as ``case.yaml`` gives it (relative to the case's own directory)."""
    ((_, definition),) = _derived(case_dir).items()
    return case_dir / definition["path"]


def _stored_files(case_dir: Path) -> dict[str, bytes]:
    """Every file of the registered artifact by its path below it, which is what ``file_output`` names."""
    root = _root(case_dir)
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def _dump_rows(case_dir: Path) -> list[dict[str, Any]]:
    """The rows of the artifact's manifest: one for each item, written or not."""
    root = _root(case_dir)
    return json.loads(root.with_suffix(".json").read_text(encoding="utf-8"))["rows"]


# --- EMU-004: dynamic code, by snapshot ------------------------------------------------------------------------------------


NO_ANSWER = b"MZ" + bytes(range(1, 60)) + b"\x00" * 100
WITH_ANSWER = b"\x55\x8b\xec" + RECEIVED + b"\x41\x42" + b"\x00" * 20


def test_the_snapshots_of_dynamic_code_are_judged_one_by_one_and_only_what_is_not_speakeasys_answer_is_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EMU-004."""
    only = RECEIVED + b"\x00" * 4088
    four_byte_only = bytes.fromhex("08000000") + b"\x01" * 12  # the 4-byte chunk alone is not used: it matches by chance
    document = _document(
        ("0x50000", [only]),
        ("0x60000", [WITH_ANSWER]),
        ("0x70000", [NO_ANSWER, NO_ANSWER + b"\x07"]),
        ("0x80000", [four_byte_only]),
    )
    context, case_dir, operation_id, end, argvfile = _derive(tmp_path, monkeypatch, document)

    assert end.end is AdhocJobEnd.COMPLETED
    stored = _stored_files(case_dir)
    assert set(stored) == {"dynamic_code/0.60000.0.bin", "dynamic_code/0.70000.0.bin", "dynamic_code/0.70000.1.bin", "dynamic_code/0.80000.0.bin"}
    assert stored["dynamic_code/0.70000.0.bin"] == NO_ANSWER
    assert stored["dynamic_code/0.70000.1.bin"] == NO_ANSWER + b"\x07"
    rows = {(row["region"], row["snapshot"]): row for row in _dump_rows(case_dir)}
    assert rows[("0x0000000000050000", 0)]["emulated_response"] == "only"
    assert rows[("0x0000000000050000", 0)]["file_output"] is None
    assert rows[("0x0000000000060000", 0)]["emulated_response"] == "partly"
    assert rows[("0x0000000000070000", 1)]["emulated_response"] == "none"
    assert rows[("0x0000000000080000", 0)]["emulated_response"] == "none"
    assert rows[("0x0000000000070000", 0)]["sha256"] == hashlib.sha256(NO_ANSWER).hexdigest()
    assert (rows[("0x0000000000070000", 0)]["source"], rows[("0x0000000000070000", 0)]["run"], rows[("0x0000000000070000", 0)]["tick"]) == (
        "dynamic_code",
        0,
        100,
    )
    # The derivation keeps the contents of dynamic code (EMU-016): only the memory strings and final contents are left out.
    argv = _runs(argvfile)[0]["argv"]
    assert "--no-memory-dynamic-code-contents" not in argv
    assert {"--no-memory-strings", "--no-memory-final-contents"} <= set(argv)
    assert argv[argv.index("--dropped-files-path") + 1] == "dropped.zip"
    assert operation_status(context, CASE_ID, operation_id).derived_artifact_ids == list(_derived(case_dir))


def test_a_region_whose_snapshots_hit_the_limit_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    document = _document(("0x70000", [NO_ANSWER]))
    document["runs"][0]["dynamic_code"][0]["limit_reached"] = True

    _context, case_dir, _operation_id, end, _ = _derive(tmp_path, monkeypatch, document)

    assert end.end is AdhocJobEnd.COMPLETED
    assert [row["limit_reached"] for row in _dump_rows(case_dir)] == [True]


# --- EMU-005: how the job ends -----------------------------------------------------------------------------------------------


def _finish_record_derivation(case_dir: Path, operation_id: str) -> tuple[str, str | None, str | None]:
    import sqlite3  # noqa: PLC0415
    from contextlib import closing  # noqa: PLC0415

    from atoami.core.operation_log import operation_log_path  # noqa: PLC0415

    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        return conn.execute(
            "SELECT result_status, error_code, message FROM operation_entries WHERE operation_id = ? AND event_type = 'adhoc_derivation_finish'",
            (operation_id,),
        ).fetchone()


def test_no_item_or_only_the_emulators_own_answers_is_a_success_without_an_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-005."""
    for number, document in enumerate((_document(), _document(("0x50000", [RECEIVED + b"\x00" * 100])))):
        sub = tmp_path / f"case{number}"
        sub.mkdir()
        context, case_dir, operation_id, end, _ = _derive(sub, monkeypatch, document)

        assert end.end is AdhocJobEnd.COMPLETED
        assert _derived(case_dir) == {}
        assert _finish_record_derivation(case_dir, operation_id)[:2] == ("success", None)
        assert operation_status(context, CASE_ID, operation_id).derived_artifact_ids in (None, [])


def test_some_items_written_and_some_not_registers_and_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-005: a snapshot whose contents do not hash to their key is ``inconsistent``; the one beside it is written."""
    document = _document(("0x70000", [NO_ANSWER]), ("0x71000", [NO_ANSWER + b"\x01"]))
    broken = document["runs"][0]["dynamic_code"][1]["contents"][0]["data_ref"]
    document["data"][broken]["data"] = base64.b64encode(zlib.compress(b"different bytes")).decode()
    document["data"][broken]["size"] = len(b"different bytes")

    context, case_dir, operation_id, end, _ = _derive(tmp_path, monkeypatch, document)

    assert end.end is AdhocJobEnd.COMPLETED
    assert set(_stored_files(case_dir)) == {"dynamic_code/0.70000.0.bin"}
    status = operation_status(context, CASE_ID, operation_id)
    assert any(warning.startswith("W_ADHOC_DUMP_PARTIAL") for warning in status.warnings)
    failures = status.dump_failures
    assert failures.count == 1
    assert failures.targets[0] == {
        "source": "dynamic_code",
        "run": 0,
        "region": "0x71000",
        "snapshot": 0,
        "guest_path": None,
        "reason": "inconsistent",
    }


def test_nothing_written_but_failures_ends_with_the_nothing_written_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    document = _document(("0x70000", [NO_ANSWER]))
    key = document["runs"][0]["dynamic_code"][0]["contents"][0]["data_ref"]
    document["data"][key]["compression"] = "gzip"

    _context, case_dir, operation_id, end, _ = _derive(tmp_path, monkeypatch, document)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_NOTHING_WRITTEN")
    assert _derived(case_dir) == {}
    assert not (job_dir(case_dir, operation_id) / "files").exists()


def test_a_received_chunk_that_cannot_be_used_makes_every_snapshot_of_the_report_inconsistent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EMU-015: a snapshot of speakeasy's answer must not be registered as ``none`` for want of what would show it is."""
    document = _document(("0x70000", [NO_ANSWER]), ("0x71000", [NO_ANSWER + b"\x01"]))
    chunk_key = next(event["data_ref"] for event in document["runs"][0]["events"] if hashlib.sha256(RECEIVED).hexdigest() == event["data_ref"])
    del document["data"][chunk_key]

    _context, case_dir, operation_id, end, _ = _derive(tmp_path, monkeypatch, document)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_NOTHING_WRITTEN")
    assert _derived(case_dir) == {}
    assert read_job(case_dir, operation_id) is not None


@pytest.mark.parametrize("damage", ["longer", "shorter", "broken-zlib", "other-hash", "no-ref"])
def test_contents_that_do_not_agree_with_their_declaration_are_not_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str) -> None:
    """EMU-015: a stream that inflates past its declared size or short of it, a damaged stream, a hash that is not the key and a missing reference."""
    document = _document(("0x70000", [NO_ANSWER]), ("0x71000", [NO_ANSWER + b"\x09"]))
    ref = document["runs"][0]["dynamic_code"][0]["contents"][0]["data_ref"]
    entry = document["data"][ref]
    if damage == "longer":
        entry["size"] = len(NO_ANSWER) - 1
    elif damage == "shorter":
        entry["size"] = len(NO_ANSWER) + 1
    elif damage == "broken-zlib":
        entry["data"] = base64.b64encode(b"not a zlib stream").decode()
    elif damage == "other-hash":
        other = b"other content"
        entry["data"], entry["size"] = base64.b64encode(zlib.compress(other)).decode(), len(other)
    else:
        del document["data"][ref]

    _context, case_dir, _operation_id, end, _ = _derive(tmp_path, monkeypatch, document)

    assert end.end is AdhocJobEnd.COMPLETED
    assert set(_stored_files(case_dir)) == {"dynamic_code/0.71000.0.bin"}


# --- the files the sample wrote: EMU-014 -------------------------------------------------------------------------------------


@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_files_with_the_same_basename_are_matched_to_the_manifest_by_order_and_written_apart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-014: the manifest is the last member, even when a file is called ``speakeasy_manifest.json``."""
    files = [("a.bin", b"first one"), ("a.bin", b"second, with the same name"), ("speakeasy_manifest.json", b"[the sample's own file]")]
    _context, case_dir, _operation_id, end, _ = _derive(tmp_path, monkeypatch, _document(), zip_bytes=_zip(files))

    assert end.end is AdhocJobEnd.COMPLETED
    assert _stored_files(case_dir) == {
        "dropped/0.bin": b"first one",
        "dropped/1.bin": b"second, with the same name",
        "dropped/2.bin": b"[the sample's own file]",
    }
    rows = _dump_rows(case_dir)
    assert [(row["source"], row["guest_path"], row["emulated_response"]) for row in rows] == [
        ("dropped_file", "C:\\Users\\victim\\a.bin", "none"),
        ("dropped_file", "C:\\Users\\victim\\a.bin", "none"),
        ("dropped_file", "C:\\Users\\victim\\speakeasy_manifest.json", "none"),
    ]


@pytest.mark.parametrize("what", ["size", "sha256", "name"])
def test_an_entry_that_does_not_agree_with_its_member_is_not_written_and_is_unmatched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """EMU-014."""
    entries = [
        {"path": "C:\\x\\good.bin", "file_name": "good.bin", "size": 4, "sha256": hashlib.sha256(b"good").hexdigest()},
        {"path": "C:\\x\\bad.bin", "file_name": "bad.bin", "size": 3, "sha256": hashlib.sha256(b"bad").hexdigest()},
    ]
    entries[1][what] = {"size": 99, "sha256": "0" * 64, "name": "other"}[what] if what != "name" else None
    if what == "name":
        entries[1]["file_name"] = "other.bin"
    zip_bytes = _zip([("good.bin", b"good"), ("bad.bin", b"bad")], manifest=entries)

    context, case_dir, operation_id, end, _ = _derive(tmp_path, monkeypatch, _document(), zip_bytes=zip_bytes)

    assert end.end is AdhocJobEnd.COMPLETED
    assert _stored_files(case_dir) == {"dropped/0.bin": b"good"}
    failures = operation_status(context, CASE_ID, operation_id).dump_failures
    assert failures.targets == [
        {"source": "dropped_file", "run": None, "region": None, "snapshot": None, "guest_path": "C:\\x\\bad.bin", "reason": "unmatched"}
    ]


@pytest.mark.parametrize(
    "zip_bytes",
    [
        pytest.param(_zip([("a.bin", b"x")], manifest="not a list"), id="manifest-not-a-list"),
        pytest.param(_zip([("a.bin", b"x")], manifest_name="other.json"), id="last-member-is-not-the-manifest"),
        pytest.param(_zip([("a.bin", b"x")], manifest=[]), id="fewer-entries-than-files"),
    ],
)
def test_a_zip_without_a_readable_manifest_is_one_failure_with_each_file_before_it_and_nothing_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, zip_bytes: bytes
) -> None:
    """EMU-005: a file alone in a zip is not taken for a sample that wrote none."""
    _context, case_dir, operation_id, end, _ = _derive(tmp_path, monkeypatch, _document(), zip_bytes=zip_bytes)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_NOTHING_WRITTEN")
    assert _derived(case_dir) == {}
    assert _finish_record_derivation(case_dir, operation_id)[:2] == ("failed", "E_ADHOC_DUMP_NOTHING_WRITTEN")


def test_a_zip_holding_only_an_empty_manifest_is_a_sample_that_wrote_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _context, case_dir, operation_id, end, _ = _derive(tmp_path, monkeypatch, _document(), zip_bytes=_zip([]))

    assert end.end is AdhocJobEnd.COMPLETED
    assert _derived(case_dir) == {}
    assert _finish_record_derivation(case_dir, operation_id)[:2] == ("success", None)


def test_an_empty_zip_is_unmatched_and_no_zip_at_all_is_no_dropped_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-005, EMU-014."""
    empty = io.BytesIO()
    zipfile.ZipFile(empty, "w").close()
    _context, case_dir, operation_id, end, _ = _derive(tmp_path, monkeypatch, _document(), zip_bytes=empty.getvalue())

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_NOTHING_WRITTEN")
    assert _derived(case_dir) == {}
    sub = tmp_path / "none"
    sub.mkdir()
    _context, case_dir, operation_id, end, _ = _derive(sub, monkeypatch, _document())
    assert end.end is AdhocJobEnd.COMPLETED
    assert _finish_record_derivation(case_dir, operation_id)[:2] == ("success", None)


# --- EMU-018: the zip's directory is checked before zipfile sees the file ---------------------------------------------------


def _records(zip_bytes: bytes) -> tuple[int, int, int]:
    """The end record's count, the directory's size and its start."""
    _sig, _d, _dd, _on, total, size, start, _comment = struct.unpack("<4s4H2LH", zip_bytes[-22:])
    return total, size, start


def _assembled(zip_bytes: bytes, *, total: int | None = None, start_shift: int = 0, comment: bytes = b"", directory: bytes | None = None) -> bytes:
    count, size, start = _records(zip_bytes)
    body = zip_bytes[:start]
    chosen = zip_bytes[start : start + size] if directory is None else directory
    end = struct.pack(
        "<4s4H2LH",
        b"PK\x05\x06",
        0,
        0,
        count if total is None else total,
        count if total is None else total,
        len(chosen),
        start + start_shift,
        len(comment),
    )
    return body + chosen + end + comment


def _flag_record(zip_bytes: bytes, offset: int, value: bytes) -> bytes:
    _count, size, start = _records(zip_bytes)
    directory = bytearray(zip_bytes[start : start + size])
    directory[offset : offset + len(value)] = value
    return _assembled(zip_bytes, directory=bytes(directory))


GOOD = _zip([("a.bin", b"payload")])


@pytest.mark.parametrize(
    "zip_bytes",
    [
        pytest.param(_assembled(GOOD, total=5), id="count-differs-from-the-records"),
        pytest.param(_assembled(GOOD, comment=b"trailing comment"), id="comment-after-the-end-record"),
        pytest.param(_assembled(GOOD, start_shift=2), id="declared-start-does-not-meet-the-end-record"),
        pytest.param(
            _assembled(GOOD, directory=_records(GOOD) and GOOD[_records(GOOD)[2] : _records(GOOD)[2] + _records(GOOD)[1]] + b"\x00" * 4),
            id="slack-after-the-last-record",
        ),
        pytest.param(_flag_record(GOOD, 8, b"\x01\x00"), id="encrypted"),
        pytest.param(_flag_record(GOOD, 10, b"\x0c\x00"), id="bzip2"),
        pytest.param(_flag_record(GOOD, 34, b"\x01\x00"), id="another-disk"),
        pytest.param(GOOD[:-22] + b"PK\x06\x07" + GOOD[-18:], id="no-end-record"),
    ],
)
def test_a_zip_not_laid_out_as_speakeasy_writes_it_is_never_opened_and_is_one_unmatched_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, zip_bytes: bytes
) -> None:
    """EMU-018: ``zipfile`` is not handed the file."""
    opened: list[object] = []
    real = zipfile.ZipFile.__init__
    monkeypatch.setattr(zipfile.ZipFile, "__init__", lambda self, *a, **k: (opened.append(a), real(self, *a, **k))[1])

    _context, case_dir, operation_id, end, _ = _derive(tmp_path, monkeypatch, _document(), zip_bytes=zip_bytes)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_NOTHING_WRITTEN")
    assert _derived(case_dir) == {}
    assert not [call for call in opened if call and str(call[0]).endswith("dropped.zip")]
    assert (job_dir(case_dir, operation_id) / "dropped.zip").exists()


def test_a_zip_with_more_records_than_the_limit_ends_the_job_before_zipfile_and_the_zip_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EMU-015, EMU-018: the records are counted, not the end record's number."""
    many = _zip([(f"f{number}.bin", b"") for number in range(8)])
    # The end record claims two; the directory holds nine records.
    claimed = _assembled(many, total=2)

    _context, case_dir, operation_id, end, _ = _derive(tmp_path, monkeypatch, _document(), zip_bytes=claimed, settings={"max_output_files": 5})

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_TOO_LARGE")
    assert _derived(case_dir) == {}
    assert not (job_dir(case_dir, operation_id) / "dropped.zip").exists()


# --- EMU-006, EMU-015: one budget ---------------------------------------------------------------------------------------------


def test_the_contents_that_are_read_are_counted_whether_or_not_they_are_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-006: the answers are inflated to be judged and are not written, and still count."""
    big_answer = RECEIVED * 600
    document = _document(("0x50000", [big_answer + b"\x00" * 100]), received=[bytes.fromhex("08000000"), big_answer])
    total = len(big_answer) * 2 + 100

    _context, case_dir, operation_id, end, _ = _derive(tmp_path, monkeypatch, document, max_bytes=total - 1)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_TOO_LARGE")
    assert _derived(case_dir) == {}
    assert not (job_dir(case_dir, operation_id) / "files").exists()


def test_each_read_within_its_share_but_the_sum_over_the_budget_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-006: a snapshot and a file, each within the budget, whose sum is not."""
    content = bytes(range(256)) * 8
    document = _document(("0x70000", [b"MZ" + content]))
    budget = len(content) * 2 - 100
    _context, case_dir, _operation_id, end, _ = _derive(tmp_path, monkeypatch, document, zip_bytes=_zip([("x.bin", content)]), max_bytes=budget)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_TOO_LARGE")
    assert _derived(case_dir) == {}


def test_max_bytes_may_lower_the_budget_but_not_raise_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _case_dir, _root = _accepting_context(tmp_path)
    _spawn_with(monkeypatch, "idle")
    limit = context.mcp_config.mcp.adhoc.speakeasy.max_output_bytes
    for value in (0, -1, True, "5", limit + 1):
        failure = _failure(lambda value=value: adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(context, _request(max_bytes=value)))
        assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
        assert failure.error_object.details["field"] == "max_bytes"
    accepted = adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(context, _request(max_bytes=1000)).operation_id
    assert accepted


def test_an_oversized_report_registers_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-015: the derivation's code for a report over ``max_report_bytes``."""
    stub, _ = _fake(tmp_path, monkeypatch, {"report": _document(("0x70000", [NO_ANSWER])), "report_padding": 6000})
    context, case_dir, _root = _accepting_context(tmp_path, stub)
    context.mcp_config.mcp.adhoc.speakeasy.max_report_bytes = 4096
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = _dispatched(adhoc_derivation.START_ADHOC_DERIVATION_TOOL, context, _request()).operation_id
    end = run_adhoc_job(
        case_dir, operation_id, tools_config_path=context.tools_config_path, actor_username="t", actor_origin="api", timeout_seconds=60.0, max_rows=10
    )

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_TOO_LARGE")
    assert _derived(case_dir) == {}
    assert not (job_dir(case_dir, operation_id) / "report.json").exists()


# --- EMU-011, EMU-016: the registered definition and the shellcode input -------------------------------------------------


def test_the_registered_definition_names_the_tool_its_arguments_and_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _context, case_dir, _operation_id, end, argvfile = _derive(
        tmp_path,
        monkeypatch,
        _document(("0x70000", [NO_ANSWER])),
        path=SHELLCODE_FILE,
        args={"format": "shellcode", "arch": "x64", "offset": 4},
    )

    assert end.end is AdhocJobEnd.COMPLETED
    ((_, definition),) = _derived(case_dir).items()
    derived_from = definition["metadata"]["derived_from"]
    assert (derived_from["tool"], derived_from.get("path", SHELLCODE_FILE)) == (TOOL, SHELLCODE_FILE)
    assert derived_from["args"] == {"format": "shellcode", "arch": "x64", "offset": 4}
    argv = _runs(argvfile)[0]["argv"]
    assert argv[argv.index("--raw") : argv.index("--raw") + 5] == ["--raw", "--arch", "x64", "--raw-offset", "4"]


def test_the_derivation_needs_the_same_switch_path_and_arguments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _root = _accepting_context(tmp_path)
    _spawn_with(monkeypatch, "idle")
    for args in ({"format": "shellcode"}, {"arch": "x64"}, {"nope": 1}):
        failure = _failure(lambda args=args: adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(context, _request(args=args)))
        assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    offset = _failure(
        lambda: adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(
            context, _request(path=SHELLCODE_FILE, args={"format": "shellcode", "arch": "x64", "offset": len(FILES[SHELLCODE_FILE])})
        )
    )
    assert offset.error_object.details["file_size"] == len(FILES[SHELLCODE_FILE])
    assert case_dir.exists()


def test_the_dump_module_is_the_one_the_worker_uses() -> None:
    assert speakeasy_dump.MIN_RECEIVED_CHUNK == 8


# --- review: how an answer is recognised, what is verified, what is kept, and the stop request -------------------------------------


@pytest.mark.parametrize(
    ("content", "chunks", "expected"),
    [
        pytest.param(b"abcd0123456789efgh", [b"0123456789", b"abcdefgh"], "partly", id="removal-would-join-a-chunk-that-was-not-there"),
        pytest.param(b"AAAAAAAAA", [b"AAAAAAAA"], "only", id="overlapping-occurrences-cover-the-whole"),
        pytest.param(b"AAAAAAAAA\x00\x00", [b"AAAAAAAA"], "only", id="zeros-after-overlapping-occurrences"),
        pytest.param(b"\x00\x00" + RECEIVED + b"\x00" * 9, [RECEIVED], "only", id="one-answer-in-zeros"),
        pytest.param(b"x" + RECEIVED + b"\x00", [RECEIVED], "partly", id="a-byte-beside-the-answer"),
        pytest.param(RECEIVED + b"\x01" + RECEIVED, [RECEIVED], "partly", id="a-byte-between-two-answers"),
        pytest.param(b"no answer here", [RECEIVED], "none", id="none"),
        pytest.param(b"\x00" * 40, [RECEIVED], "none", id="zeros-alone-are-no-answer"),
    ],
)
def test_the_answer_is_what_the_received_chunks_cover_in_the_region_as_it_is(content: bytes, chunks: list[bytes], expected: str) -> None:
    """EMU-004: occurrences are found in the original contents and their ranges joined; nothing is removed first."""
    assert speakeasy_dump.emulated_response(content, chunks) == expected


def test_a_received_reference_that_cannot_be_used_is_never_skipped_for_a_small_declared_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-015: a chunk of 12 real bytes declared as 4 is inconsistent, not a short chunk that can be left out."""
    document = _document(("0x70000", [NO_ANSWER]), received=[RECEIVED + b"\x00" * 4])
    ref = next(event["data_ref"] for event in document["runs"][0]["events"])
    document["data"][ref]["size"] = 4

    _context, case_dir, _operation_id, end, _ = _derive(tmp_path, monkeypatch, document)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_NOTHING_WRITTEN")
    assert _derived(case_dir) == {}


def test_a_received_event_without_bytes_is_not_a_reference_to_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    document = _document(("0x70000", [NO_ANSWER]))
    document["runs"][0]["events"].append(_event("net_traffic", 20, server="1.2.3.4", port=443, proto="tcp", type="data_in", data_ref=None))

    _context, case_dir, _operation_id, end, _ = _derive(tmp_path, monkeypatch, document)

    assert end.end is AdhocJobEnd.COMPLETED
    assert set(_stored_files(case_dir)) == {"dynamic_code/0.70000.0.bin"}


def test_the_rows_of_items_left_out_on_purpose_stay_with_the_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-005: speakeasy's own answers are rows and no files, and no artifact is made; the rows are in the job directory."""
    _context, case_dir, operation_id, end, _ = _derive(tmp_path, monkeypatch, _document(("0x50000", [RECEIVED + b"\x00" * 100])))

    assert end.end is AdhocJobEnd.COMPLETED
    assert _derived(case_dir) == {}
    rows = [json.loads(line) for line in (job_dir(case_dir, operation_id) / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(row["source"], row["emulated_response"], row["file_output"]) for row in rows] == [("dynamic_code", "only", None)]


def test_a_zip_over_the_budget_or_with_a_directory_over_the_bound_is_removed_and_ends_the_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EMU-015: the zip's size against the budget, and its directory against ``max_report_bytes``; the file is not kept."""
    plain = _zip([("a.txt", b"plain text " * 500)])
    _context, case_dir, operation_id, end, _ = _derive(tmp_path, monkeypatch, _document(), zip_bytes=plain, max_bytes=len(plain) - 1)
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_TOO_LARGE")
    assert not (job_dir(case_dir, operation_id) / "dropped.zip").exists()

    sub = tmp_path / "directory"
    sub.mkdir()
    many = _zip([(f"file{number:03}.bin", b"x") for number in range(60)])  # a directory of about 3 KB, over a bound the small report is under
    _context, case_dir, operation_id, end, _ = _derive(sub, monkeypatch, _document(), zip_bytes=many, settings={"max_report_bytes": 2000})
    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_DUMP_TOO_LARGE")
    assert not (job_dir(case_dir, operation_id) / "dropped.zip").exists()
    assert _derived(case_dir) == {}


def test_a_manifest_path_whose_name_is_not_the_members_is_unmatched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-014: speakeasy names a member by its guest path's basename, so a path that says another name is not the member's origin."""
    entries = [
        {"path": "C:\\sample\\kept.txt", "file_name": "kept.txt", "size": 4, "sha256": hashlib.sha256(b"kept").hexdigest()},
        {"path": "C:\\sample\\other.txt", "file_name": "mine.txt", "size": 4, "sha256": hashlib.sha256(b"mine").hexdigest()},
    ]
    zip_bytes = _zip([("kept.txt", b"kept"), ("mine.txt", b"mine")], manifest=entries)

    context, case_dir, operation_id, end, _ = _derive(tmp_path, monkeypatch, _document(), zip_bytes=zip_bytes)

    assert end.end is AdhocJobEnd.COMPLETED
    assert _stored_files(case_dir) == {"dropped/0.bin": b"kept"}
    failures = operation_status(context, CASE_ID, operation_id).dump_failures
    assert [target["guest_path"] for target in failures.targets] == ["C:\\sample\\other.txt"]


def test_a_stop_request_during_the_collection_ends_the_job_even_when_nothing_would_be_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path that writes nothing does not skip the check a promotion makes."""
    from atoami.runners.memory import adhoc_worker  # noqa: PLC0415

    seen: list[str] = []

    def stop_at_the_end(what: str) -> None:
        seen.append(what)
        if what == "the contents were checked":
            msg = f"cancellation was requested before {what}"
            raise adhoc_worker.AdhocJobFailure(adhoc_worker.E_CANCELED_BY_USER, msg)

    monkeypatch.setattr(adhoc_worker, "_raise_if_canceled_before", stop_at_the_end)

    _context, case_dir, _operation_id, end, _ = _derive(tmp_path, monkeypatch, _document(("0x50000", [RECEIVED + b"\x00" * 100])))

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, adhoc_worker.E_CANCELED_BY_USER)
    assert "the snapshots were read" in seen
    assert "the received data was read" in seen
    assert _derived(case_dir) == {}


def test_a_dense_region_is_judged_without_a_record_of_each_occurrence() -> None:
    """The worker's memory stays in proportion to the region, not to the number of times an answer occurs in it."""
    import tracemalloc  # noqa: PLC0415

    content = b"\x90" * (1024 * 1024)
    tracemalloc.start()
    try:
        verdict = speakeasy_dump.emulated_response(content, [b"\x90" * 8])
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert verdict == "only"
    assert peak < 8 * len(content)


def test_a_long_search_for_the_answer_sees_a_stop_request() -> None:
    seen: list[str] = []

    def stop(what: str) -> None:
        seen.append(what)
        if len(seen) >= 3:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        speakeasy_dump.emulated_response(b"\x90" * (speakeasy_dump._CANCEL_CHECK_MATCHES * 4), [b"\x90" * 8], stop)  # noqa: SLF001

    assert len(seen) == 3


def test_a_zip_over_the_budget_is_removed_when_the_emulator_ended_badly_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The failure stays the run's own (its exit code); the over-large zip it wrote is not kept."""
    stub, _argvfile = _fake(tmp_path, monkeypatch, {"report": _document(), "zip_hex": _zip([("a.txt", b"plain text " * 100)]).hex(), "exit_code": 3})
    context, case_dir, _root = _accepting_context(tmp_path, stub)
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = _dispatched(adhoc_derivation.START_ADHOC_DERIVATION_TOOL, context, _request(max_bytes=64)).operation_id
    end = run_adhoc_job(
        case_dir, operation_id, tools_config_path=context.tools_config_path, actor_username="t", actor_origin="api", timeout_seconds=60.0, max_rows=10
    )

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    assert not (job_dir(case_dir, operation_id) / "dropped.zip").exists()


@pytest.mark.parametrize(
    "document",
    [_document(("0x50000", [RECEIVED + b"\x00" * 100])), _document(("0x70000", [NO_ANSWER]))],
    ids=["nothing-to-register", "a-file-to-register"],
)
def test_a_stop_request_after_the_rows_are_written_ends_the_job_whether_or_not_it_would_register(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any]
) -> None:
    from atoami.runners.memory import adhoc_worker  # noqa: PLC0415

    def stop(what: str) -> None:
        if what == "the rows were kept":
            msg = f"cancellation was requested before {what}"
            raise adhoc_worker.AdhocJobFailure(adhoc_worker.E_CANCELED_BY_USER, msg)

    monkeypatch.setattr(adhoc_worker, "_raise_if_canceled_before", stop)

    _context, case_dir, _operation_id, end, _ = _derive(tmp_path, monkeypatch, document)

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, adhoc_worker.E_CANCELED_BY_USER)
    assert _derived(case_dir) == {}


@pytest.mark.parametrize(
    ("plan", "code"),
    [
        pytest.param({"raw_report": "{not json"}, "E_TOOL_EXEC_FAILED", id="report-not-json"),
        pytest.param({}, "E_TOOL_EXEC_FAILED", id="no-report"),
        pytest.param({"report": {"runs": "no"}}, "E_TOOL_EXEC_FAILED", id="report-of-another-shape"),
        pytest.param({"report": {"runs": []}, "report_padding": 6000}, "E_ADHOC_DUMP_TOO_LARGE", id="report-over-the-bound"),
    ],
)
def test_a_zip_over_the_budget_is_removed_when_the_emulator_ended_well_but_the_report_failed_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any], code: str
) -> None:
    """The cleanup is of the job's end, whatever the emulator's exit and the report's check were."""
    stub, _argvfile = _fake(tmp_path, monkeypatch, {**plan, "zip_hex": _zip([("a.txt", b"plain text " * 100)]).hex()})
    context, case_dir, _root = _accepting_context(tmp_path, stub)
    context.mcp_config.mcp.adhoc.speakeasy.max_report_bytes = 4096
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = _dispatched(adhoc_derivation.START_ADHOC_DERIVATION_TOOL, context, _request(max_bytes=64)).operation_id
    end = run_adhoc_job(
        case_dir, operation_id, tools_config_path=context.tools_config_path, actor_username="t", actor_origin="api", timeout_seconds=60.0, max_rows=10
    )

    assert (end.end, end.error_code) == (AdhocJobEnd.FAILED, code)
    assert not (job_dir(case_dir, operation_id) / "dropped.zip").exists()
