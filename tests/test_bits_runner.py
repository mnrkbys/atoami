# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""BITS_001..004 of docs/design/14-quality-and-ops.md, over records built to the layout of 10.15."""

from __future__ import annotations

import json
import struct
import uuid
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.bits import bits as runner_module
from atoami.runners.bits import format as bits
from atoami.runners.bits.bits import LIVE, RECOVERED, BitsJobsRunner, Version, _Collected, _pairs, _row
from atoami.runners.ese import Notes
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

CREATED = 132_449_334_960_000_000
JOB_ID = "11111111-2222-3333-4444-555555555555"
FILE_ID = "66666666-7777-8888-9999-aaaaaaaaaaaa"


def _text(value: str) -> bytes:
    units = (value + "\0").encode("utf-16-le")
    return struct.pack("<I", len(units) // 2) + units


def _file(url: str = "https://example.test/a.exe", total: int = 10) -> bytes:
    return (
        _text("C:\\Users\\a\\a.exe")
        + _text(url)
        + _text("C:\\Users\\a\\BIT1.tmp")
        + struct.pack("<QQ", 0, total)
        + b"\x00"
        + _text("C:\\")
        + _text("\\\\?\\Volume{x}\\")
        + bytes(4)
        + struct.pack("<I", 7)
        + bytes(21)
        + struct.pack("<Q", 0)
    )


def _job(files: list[bytes] | None = None, *, ids: list[str] | None = None, name: str = "job", state: int = 3) -> bytes:
    head = struct.pack("<III", 0, 2, state) + bytes(4) + uuid.UUID(JOB_ID).bytes_le
    strings = _text(name) + _text("about") + _text("C:\\x\\run.exe") + _text("-q") + _text("S-1-5-21-1-2-3-1001")
    if ids is None:
        items = files or []
        listed = struct.pack("<I", len(items)) + b"".join(item + bytes(36) for item in items)
    else:
        listed = struct.pack("<I", len(ids)) + b"".join(uuid.UUID(value).bytes_le for value in ids)
    metadata = struct.pack("<IIIIQQQ", 0, 1, 600, 1_209_600, CREATED, CREATED, 0) + bytes(22) + struct.pack("<Q", CREATED)
    return head + strings + struct.pack("<I", 1) + bits.FILES + listed + bits.FILES + metadata


def _queue(*jobs: bytes, free: bytes = b"") -> bytes:
    separator = bits.LEGACY_JOBS[0]
    listed = struct.pack("<I", len(jobs)) + b"".join(separator + job for job in jobs) + (separator if jobs else b"")
    body = bits.QUEUE_FILE + bits.JOB_LIST + listed + bits.JOB_LIST + bits.QUEUE_FILE
    return bytes(16) + body + bytes(16) + free


def _run(tmp_path: Path, contents: dict[str, bytes]) -> tuple[RunContext, list[dict[str, Any]]]:
    artifact = tmp_path / "Downloader"
    artifact.mkdir()
    for name, data in contents.items():
        (artifact / name).write_bytes(data)
    context = RunContext(
        host_id="host-1",
        artifact_id="bits_dir-001",
        artifact_type=ArtifactType.BITS_DIR,
        capability="bits_jobs",
        output_dir=tmp_path / "out",
    )
    db_path = BitsJobsRunner().run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "bits_jobs.json"
    BitsJobsRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability="bits_jobs")
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def test_listed_and_freed_jobs_of_a_queue_file(tmp_path: Path) -> None:
    freed = bits.LEGACY_JOBS[0] + _job([_file()], state=6)
    _, rows = _run(tmp_path, {"qmgr0.dat": _queue(_job([_file()]), free=bytes(32) + freed)})

    created = [row for row in rows if row["time_kind"] == "created"]
    assert [(row["record_origin"], row["state"]) for row in created] == [("live", "suspended"), ("recovered", "transferred")]
    assert created[0]["job_name"] == "job"
    assert created[0]["notify_program"] == "C:\\x\\run.exe"
    assert created[0]["notify_arguments"] == "-q"
    assert created[0]["url"] == "https://example.test/a.exe"
    assert created[0]["job_type"] == "download"
    assert created[0]["timestamp"].startswith("2020-")


def test_a_job_whose_start_is_overwritten_keeps_what_reads(tmp_path: Path) -> None:
    whole = _job([_file()])
    cut = whole[whole.index("about".encode("utf-16-le")) - 4 :]
    _, rows = _run(tmp_path, {"edb.log": bytes(64) + cut})

    row = rows[0]
    assert (row["job_id"], row["job_name"], row["description"], row["owner_sid"]) == (None, None, "about", "S-1-5-21-1-2-3-1001")
    assert row["url"] == "https://example.test/a.exe"
    assert row["record_origin"] == "recovered"


def test_an_unknown_size_is_null_and_marked(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, {"qmgr0.dat": _queue(_job([_file(total=(1 << 64) - 1)]))})

    assert rows[0]["bytes_total"] is None
    assert rows[0]["bytes_transferred"] == 0
    assert rows[0]["details"]["bytes_total_unknown"] is True


def test_a_job_with_an_error_and_no_transient_count_reads() -> None:
    plain = _job(ids=[FILE_ID])
    at = plain.rindex(bits.FILES) + 16
    failed = plain[:at] + struct.pack("<I", 1) + bytes(25) + plain[at + 8 :]

    job, _ = bits.read_job(failed, 0, ids=True)

    assert (job.values["error_count"], job.values["transient_error_count"], job.values["created"]) == (1, None, CREATED)


def _collected(*urls_by_source: tuple[str, str]) -> _Collected:
    collected = _Collected()
    record, _ = bits.read_job(_job(ids=[FILE_ID]), 0, ids=True)
    collected.job(record, RECOVERED, "edb.log")
    for source, url in urls_by_source:
        values, _ = bits.read_file(_file(url), 0)
        collected.file(FILE_ID, bits.FileRecord(offset=1, values=values), RECOVERED, source)
    return collected


@pytest.mark.parametrize(
    ("versions", "joined"),
    [
        # One version in the job's source: that one, even when another source has a different one.
        ((("qmgr.db", "old"), ("edb.log", "new")), "new"),
        # The same version seen in the database stands for the log's copy, which still counts for the log.
        ((("qmgr.db", "a"), ("edb.log", "a"), ("edb.log", "b")), None),
        ((("qmgr.db", "a"), ("qmgr.db", "b")), None),
    ],
)
def test_a_job_joins_a_file_only_when_one_version_fits(versions: tuple[tuple[str, str], ...], joined: str | None) -> None:
    rows = [_row(*pair) for pair in _pairs(_collected(*versions))]

    job_row = next(row for row in rows if row["job_id"])
    assert job_row["url"] == joined
    assert job_row["file_id"] == FILE_ID
    if joined is None:
        assert {row["url"] for row in rows if not row["job_id"]} == {url for _, url in versions}


def test_identical_records_merge_and_keep_their_sources() -> None:
    collected = _collected(("qmgr.db", "a"), ("edb.log", "a"))
    (version,) = list(collected.files)

    assert isinstance(version, Version)
    assert (version.source_file, version.copies, version.sources) == ("qmgr.db", 2, {"qmgr.db", "edb.log"})
    assert version.origin != LIVE


@pytest.mark.parametrize("length", [0, 20, 48, 120, 300, 600])
def test_a_cut_queue_file_does_not_fail_the_run(tmp_path: Path, length: int) -> None:
    contents = {"qmgr0.dat": _queue(_job([_file()]))[:length], "qmgr1.dat": _queue(_job([_file()]))}

    context, rows = _run(tmp_path, contents)

    assert rows
    assert all("W_BITS" in warning for warning in context.warnings)


def test_a_database_that_is_not_one_warns_and_the_log_is_still_read(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, {"qmgr.db": b"not a database" * 100, "edb.log": bits.DATABASE_JOBS[0] + _job(ids=[FILE_ID])})

    assert [row["job_id"] for row in rows if row["time_kind"] == "created"] == [JOB_ID]
    assert any("W_BITS_FILE_UNREADABLE" in warning for warning in context.warnings)


def test_an_empty_queue_with_the_marker_after_8_more_bytes_reads_as_no_rows(tmp_path: Path) -> None:
    queue = _queue()

    context, rows = _run(tmp_path, {"qmgr0.dat": queue[:16] + bytes(8) + queue[16:]})

    assert (rows, context.warnings) == ([], [])


def test_a_listed_job_takes_nothing_of_the_next(tmp_path: Path) -> None:
    whole = _job([_file()])
    cut = whole[: whole.index(bits.FILES)]

    context, rows = _run(tmp_path, {"qmgr0.dat": _queue(cut, _job([_file("https://example.test/b")], name="second"))})

    assert {(row["job_name"], row["url"]) for row in rows} == {("second", "https://example.test/b")}
    assert any("W_BITS_RECORD_UNREADABLE" in warning for warning in context.warnings)


def test_listed_jobs_stay_live_when_the_list_is_cut_after_them(tmp_path: Path) -> None:
    queue = _queue(_job([_file()]))
    end = queue.rindex(bits.JOB_LIST)

    context, rows = _run(tmp_path, {"qmgr0.dat": queue[:end]})

    assert {row["record_origin"] for row in rows} == {"live"}
    assert any("W_BITS_FILE_UNREADABLE" in warning for warning in context.warnings)


def test_a_plausible_time_read_at_the_wrong_offset_does_not_win() -> None:
    created = 132_449_331_081_446_848
    plain = _job(ids=[FILE_ID])
    at = plain.rindex(bits.FILES) + 16
    metadata = struct.pack("<IIIIQQQ", 1, 3, 600, 1_209_600, created, created, 0) + bytes(22) + struct.pack("<Q", created)
    job, _ = bits.read_job(plain[:at] + metadata[:4] + bytes(25) + metadata[4:], 0, ids=True)

    assert (job.values["transient_error_count"], job.values["retry_delay"], job.values["created"]) == (3, 600, created)


def test_copies_of_a_queue_job_keep_the_sources_of_its_files(tmp_path: Path) -> None:
    queue = _queue(_job([_file()]))

    _, rows = _run(tmp_path, {"qmgr0.dat": queue, "qmgr1.dat": queue})

    assert rows[0]["details"]["file_sources"] == ["qmgr0.dat", "qmgr1.dat"]
    assert rows[0]["details"]["file_copies"] == 2


def test_an_unrelated_log_is_not_read(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="E_PARSE_BITS_INVALID"):
        _run(tmp_path, {"qmgr.db": b"not a database" * 100, "notes.log": b"text"})


def test_a_table_that_breaks_off_warns_and_keeps_the_rows_read(monkeypatch: pytest.MonkeyPatch) -> None:
    def rows(_table: object, *, failed: list[bool]) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
        yield {"Blob": b"x"}, {}
        failed.append(True)

    monkeypatch.setattr(runner_module, "read_rows", rows)
    notes = Notes()

    found = list(BitsJobsRunner._blobs(SimpleNamespace(tables={"JOBS": None}), "JOBS", "qmgr.db", notes))  # type: ignore[arg-type]

    assert [blob for _, blob in found] == [b"x"]
    assert any("W_BITS_FILE_UNREADABLE" in warning for warning in notes.warnings(capability="bits_jobs", source="s"))


def test_an_empty_queue_file_warns_beside_a_readable_one(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, {"qmgr0.dat": b"", "qmgr1.dat": _queue(_job([_file()]))})

    assert rows
    assert any("W_BITS_FILE_UNREADABLE" in warning for warning in context.warnings)


def test_nothing_readable_fails(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="E_PARSE_BITS_INVALID"):
        _run(tmp_path, {"qmgr0.dat": b"not a queue" * 10})
