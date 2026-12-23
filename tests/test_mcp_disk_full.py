# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""DSK-009: a read stopped by a full disk answers E_DISK_FULL, other read failures stay E_INTERNAL."""

from __future__ import annotations

import errno
import json
import os
import sqlite3
import sys
import tempfile
import types
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest

from atoami.core.failure import DISK_FULL_FREE_BYTES, sqlite_temp_directory, temp_directory
from atoami.mcp import read_scope
from atoami.mcp import record_sql as record_sql_module
from atoami.mcp import search_strings as search_module
from atoami.mcp import server as server_module
from atoami.mcp.errors import ToolFailure, disk_full_failure, unattributed_disk_full_failure
from atoami.mcp.server import _execute
from tests.mcp_harness import error, host_entry, make_context, write_case, write_store

EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
PSTRINGS = "atoami.runners.strings.pstrings.PstringsRunner"
ROOMY = 64 * 1024 * 1024
BASE = datetime(2024, 1, 15, 9, 0, 0, tzinfo=UTC)


def _event() -> dict[str, Any]:
    moment = BASE + timedelta(seconds=1)
    return {
        "channel": "Security",
        "event_id": 4624,
        "record_id": 1,
        "rule_title": "r",
        "computer": "dc01",
        "timestamp": moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "timestamp_unix_ms": int(moment.timestamp() * 1000),
    }


def _probe(monkeypatch: pytest.MonkeyPatch, free: object) -> None:
    """Answer every space probe with ``free`` (an int, or an OSError raised by the probe)."""
    if isinstance(free, OSError):
        monkeypatch.setattr("atoami.core.failure.shutil.disk_usage", lambda _path: (_ for _ in ()).throw(free))
        return
    monkeypatch.setattr("atoami.core.failure.shutil.disk_usage", lambda _path: types.SimpleNamespace(total=0, used=0, free=free))


def _store_open_failure(*_args: object, **_kwargs: object) -> None:
    message = "unable to open database file"
    raise type("StoreOpenFailure", (sqlite3.Error,), {"sqlite_errorcode": sqlite3.SQLITE_CANTOPEN})(message)


def _enospc_open(*_args: object, **_kwargs: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def _sqlite_full(*_args: object, **_kwargs: object) -> None:
    message = "database or disk is full"
    raise type("TempSpaceFailure", (sqlite3.Error,), {"sqlite_errorcode": sqlite3.SQLITE_FULL})(message)


def _evtx_case(cases: Path) -> Path:
    case_dir = write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))])
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_event()], source=EVTX_DUMP)
    return case_dir


def _query(cases: Path) -> dict[str, Any]:
    return error(make_context(cases), "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all"})


def test_a_store_unreadable_on_a_nearly_full_disk_is_a_resource_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases = tmp_path / "cases"
    _evtx_case(cases)
    _probe(monkeypatch, DISK_FULL_FREE_BYTES - 1)
    monkeypatch.setattr(read_scope, "open_store", _store_open_failure)

    body = _query(cases)

    assert body["error_code"] == "E_DISK_FULL"
    assert body["details"] == {
        "location": "case",
        "free_bytes": DISK_FULL_FREE_BYTES - 1,
        "required_free_bytes": DISK_FULL_FREE_BYTES,
    }


def test_the_same_failure_with_room_left_stays_internal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _evtx_case(tmp_path / "cases")
    _probe(monkeypatch, ROOMY)
    monkeypatch.setattr(read_scope, "open_store", _store_open_failure)

    assert _query(tmp_path / "cases")["error_code"] == "E_INTERNAL"


def test_a_space_errno_under_a_big_enough_number_is_still_a_full_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Either signal decides (03章「資源」): the exception chain alone can say the disk is full."""

    def _enospc_digest(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    _evtx_case(tmp_path / "cases")
    _probe(monkeypatch, ROOMY)
    monkeypatch.setattr(read_scope, "open_store", _enospc_digest)

    body = _query(tmp_path / "cases")

    assert body["error_code"] == "E_DISK_FULL"
    assert body["details"]["free_bytes"] == ROOMY


def test_an_unmeasurable_space_still_reports_the_full_disk_with_minus_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _evtx_case(tmp_path / "cases")
    _probe(monkeypatch, OSError(errno.EIO, "cannot stat the filesystem"))
    monkeypatch.setattr(read_scope, "open_store", _enospc_open)

    body = _query(tmp_path / "cases")

    assert body["error_code"] == "E_DISK_FULL"
    assert body["details"]["free_bytes"] == -1
    assert body["details"]["required_free_bytes"] == DISK_FULL_FREE_BYTES


def test_search_strings_reports_a_full_store_open_as_a_resource_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases = tmp_path / "cases"
    host = host_entry("WS01", artifacts=(("mem-001", "memory_dir"),))
    (tmp_path / "evidence").mkdir()
    host["artifacts"][0]["path"] = str(tmp_path / "evidence")  # a search covers an artifact whose files are there
    case_dir = write_case(cases, "IR-1", hosts=[host])
    write_store(
        case_dir,
        "WS01",
        "mem-001",
        "binary_strings",
        [{"file": "a.bin", "raw_file": "raw/pstrings/01-a.bin.tsv", "raw_size": 3, "string_count": 1}],
        source=PSTRINGS,
    )
    _probe(monkeypatch, ROOMY)
    monkeypatch.setattr(search_module, "open_store", _enospc_open)

    context = make_context(cases)
    tools = tmp_path / "tools.yaml"
    tools.write_text(f"tools:\n  rg: {sys.executable!r}\n", encoding="utf-8")
    body = error(replace(context, tools_config_path=tools), "search_strings", {"case_id": "IR-1", "host_id": "WS01", "pattern": "abc123"})

    assert body["error_code"] == "E_DISK_FULL"
    assert body["details"]["location"] == "case"


def test_a_read_that_fails_after_the_digest_is_answered_at_the_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fingerprint succeeded and the read itself hit the wall: the threshold decides, at the store's coordinates."""
    cases = tmp_path / "cases"
    _evtx_case(cases)
    _probe(monkeypatch, 1024)
    monkeypatch.setattr(record_sql_module, "open_store", _store_open_failure)

    body = _query(cases)

    assert body["error_code"] == "E_DISK_FULL"
    assert body["details"]["location"] == "case"
    assert body["details"]["free_bytes"] == 1024


def test_a_count_on_a_nearly_full_store_dir_is_answered_at_the_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases = tmp_path / "cases"
    _evtx_case(cases)
    _probe(monkeypatch, 1024)
    monkeypatch.setattr(record_sql_module, "open_store", _store_open_failure)

    body = error(make_context(cases), "query_records", {"case_id": "IR-1", "capability": "event_timeline", "source": "all", "count_only": True})

    assert body["error_code"] == "E_DISK_FULL"
    assert body["details"]["location"] == "case"


class _FullOnSelect:
    """A real read-only connection whose ``SELECT`` stops with SQLITE_FULL, as SQLite's spill does; the pragmas and the open pass."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def execute(self, sql: str, *args: object) -> object:
        if sql.lstrip().upper().startswith("SELECT"):
            _sqlite_full()
        return self._conn.execute(sql, *args)

    def close(self) -> None:
        self._conn.close()


def _spill_fails_at_the_statement(monkeypatch: pytest.MonkeyPatch) -> None:
    real_open = record_sql_module.open_store
    monkeypatch.setattr(record_sql_module, "open_store", lambda path: _FullOnSelect(real_open(path)))


def test_the_temp_space_of_an_aggregation_answers_e_disk_full_as_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SQLite says SQLITE_FULL when the GROUP BY spills into the temp directory (02章「複数ストアの併合」); the statement is the spill."""
    cases = tmp_path / "cases"
    _evtx_case(cases)
    _probe(monkeypatch, ROOMY)
    _spill_fails_at_the_statement(monkeypatch)

    body = error(make_context(cases), "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["level"]})

    assert body["error_code"] == "E_DISK_FULL"
    assert body["details"]["location"] == "temp"
    assert str(tmp_path) not in json.dumps(body)


def test_an_ordered_read_whose_statement_spills_is_temp_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases = tmp_path / "cases"
    _evtx_case(cases)
    _probe(monkeypatch, ROOMY)
    _spill_fails_at_the_statement(monkeypatch)

    assert _query(cases)["details"]["location"] == "temp"


def test_the_open_of_an_aggregated_store_is_case_not_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The store's own open and first read (the WAL ``-shm``) are beside the store, whatever the statement after them is."""
    cases = tmp_path / "cases"
    _evtx_case(cases)
    _probe(monkeypatch, ROOMY)
    monkeypatch.setattr(record_sql_module, "open_store", _sqlite_full)

    body = error(make_context(cases), "summarize_records", {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["level"]})

    assert body["error_code"] == "E_DISK_FULL"
    assert body["details"]["location"] == "case"


def test_a_failure_to_find_any_temp_directory_does_not_hide_the_enospc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``gettempdir()`` raises when no candidate works; the diagnosis must still answer the space failure it was asked about."""

    def none_usable() -> str:
        raise FileNotFoundError(errno.ENOENT, "No usable temporary directory found")

    monkeypatch.setattr(tempfile, "gettempdir", none_usable)
    monkeypatch.setenv("SQLITE_TMPDIR", str(tmp_path / "absent"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "absent"))
    monkeypatch.setattr("atoami.core.failure._SQLITE_UNIX_TEMP_DEFAULTS", ())
    _probe(monkeypatch, ROOMY)

    failure = unattributed_disk_full_failure(OSError(errno.ENOSPC, "No space left on device"), tmp_path / "cases")

    assert failure is not None
    assert failure.error_object.details["location"] == "case"
    assert temp_directory() is None


def test_a_temp_directory_nested_in_the_case_is_named_by_its_own_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The most specific directory wins, and the space reported is the file's own, as a nested directory can be a mount of its own."""
    cases = tmp_path / "cases"
    nested = cases / "tmp"
    nested.mkdir(parents=True)
    monkeypatch.setenv("TMPDIR", str(nested))
    monkeypatch.setattr(tempfile, "tempdir", None)
    free = {str(nested): 1024}
    monkeypatch.setattr(
        "atoami.core.failure.shutil.disk_usage",
        lambda path: types.SimpleNamespace(total=0, used=0, free=free.get(str(path), ROOMY)),
    )

    failure = unattributed_disk_full_failure(OSError(errno.ENOSPC, "No space left on device", str(nested / "spill")), cases)

    assert failure is not None
    assert failure.error_object.details == {"location": "temp", "free_bytes": 1024, "required_free_bytes": DISK_FULL_FREE_BYTES}


def test_corrupt_meta_json_is_not_reclassified_by_a_low_free_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Free space cannot cure a broken document: the threshold decides only open/read failures (ADR-0089 decision 3)."""
    cases = tmp_path / "cases"
    case_dir = _evtx_case(cases)
    (case_dir / "DC01" / "evtx-001" / "event_timeline" / "_meta.json").write_text("{not json", encoding="utf-8")
    _probe(monkeypatch, 1024)

    assert _query(cases)["error_code"] == "E_INTERNAL"


def test_a_disk_full_tied_to_no_store_falls_back_to_the_case_root(tmp_path: Path) -> None:
    """Defense in depth: a space failure the handler tied to no store is answered at the only location it can name."""

    def _enospc_handler(*_args: object) -> object:
        raise OSError(errno.ENOSPC, "No space left on device")

    cases = tmp_path / "cases"
    _evtx_case(cases)
    list_cases = next(spec for spec in server_module.TOOLS if spec.name == "list_cases")
    spec = replace(list_cases, handler=_enospc_handler)

    outcome = anyio.run(_execute, spec, make_context(cases), {})

    assert isinstance(outcome, ToolFailure)
    assert outcome.error_object.error_code == "E_DISK_FULL"
    assert outcome.error_object.details["location"] == "case"


def test_a_disk_full_failure_needs_either_signal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The threshold decides open/read failures only; a parse failure needs the chain itself to say space."""
    message = "the document could not be read"
    _probe(monkeypatch, 1024)

    assert disk_full_failure(sqlite3.OperationalError(message), tmp_path) is not None
    parse_failure = ValueError(message)
    assert disk_full_failure(parse_failure, tmp_path) is None

    parse_failure.__cause__ = OSError(errno.ENOSPC, "No space left on device")
    assert disk_full_failure(parse_failure, tmp_path) is not None


def test_a_space_errno_names_the_place_by_the_file_it_failed_to_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The failed file decides before free space does: a temp file is ``temp`` and a store file is ``case`` (ADR-0214)."""
    temp = tmp_path / "tmp"
    temp.mkdir()
    monkeypatch.setenv("TMPDIR", str(temp))
    monkeypatch.setattr(tempfile, "tempdir", None)  # gettempdir() caches its answer
    monkeypatch.delenv("SQLITE_TMPDIR", raising=False)
    _probe(monkeypatch, 1024)  # both places look full: only the file name tells them apart

    in_temp = OSError(errno.ENOSPC, "No space left on device", str(temp / "spill"))
    in_case = OSError(errno.ENOSPC, "No space left on device", str(tmp_path / "cases" / "IR-1" / "store"))

    for failed, location in ((in_temp, "temp"), (in_case, "case")):
        failure = unattributed_disk_full_failure(failed, tmp_path / "cases")
        assert failure is not None
        assert failure.error_object.details["location"] == location


def test_an_unnamed_space_errno_takes_the_place_below_the_threshold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    temp = tmp_path / "tmp"
    temp.mkdir()
    monkeypatch.setenv("TMPDIR", str(temp))
    monkeypatch.setattr(tempfile, "tempdir", None)  # gettempdir() caches its answer
    monkeypatch.delenv("SQLITE_TMPDIR", raising=False)
    usage = {str(temp): 1024}
    monkeypatch.setattr(
        "atoami.core.failure.shutil.disk_usage",
        lambda path: types.SimpleNamespace(total=0, used=0, free=usage.get(str(path), ROOMY)),
    )

    failure = unattributed_disk_full_failure(OSError(errno.ENOSPC, "No space left on device"), tmp_path / "cases")

    assert failure is not None
    assert failure.error_object.details["location"] == "temp"


@pytest.mark.skipif(os.name == "nt", reason="the Unix search order")
def test_an_explicit_sqlite_full_keeps_the_call_sites_place_and_ignores_an_unselected_full_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite used the volume ``SQLITE_TMPDIR`` names; a full ``TMPDIR`` nothing wrote to is not the cause (ADR-0214)."""
    selected = tmp_path / "sqlite-tmp"
    unselected = tmp_path / "python-tmp"
    selected.mkdir()
    unselected.mkdir()
    monkeypatch.setenv("SQLITE_TMPDIR", str(selected))
    monkeypatch.setenv("TMPDIR", str(unselected))
    monkeypatch.setattr(tempfile, "tempdir", None)  # gettempdir() caches its answer
    usage = {str(unselected): 1024}
    monkeypatch.setattr(
        "atoami.core.failure.shutil.disk_usage",
        lambda path: types.SimpleNamespace(total=0, used=0, free=usage.get(str(path), ROOMY)),
    )
    full = sqlite3.OperationalError("database or disk is full")
    full.sqlite_errorcode = sqlite3.SQLITE_FULL  # type: ignore[attr-defined]

    assert sqlite_temp_directory() == selected
    assert temp_directory() == unselected
    spill = disk_full_failure(full, tmp_path, spill=True)
    opened = disk_full_failure(full, tmp_path)
    unrelated = disk_full_failure(sqlite3.OperationalError("malformed"), tmp_path)

    assert spill is not None
    assert spill.error_object.details["location"] == "temp"
    assert opened is not None
    assert opened.error_object.details["location"] == "case"
    assert unrelated is None  # the full directory is not the SQLite store's, so it proves nothing


@pytest.mark.skipif(os.name == "nt", reason="the Unix search order")
def test_a_missing_sqlite_tmpdir_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    usable = tmp_path / "tmp"
    usable.mkdir()
    monkeypatch.setenv("SQLITE_TMPDIR", str(tmp_path / "absent"))
    monkeypatch.setenv("TMPDIR", str(usable))

    assert sqlite_temp_directory() == usable


def test_the_message_and_details_carry_no_server_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases = tmp_path / "cases"
    _evtx_case(cases)
    _probe(monkeypatch, ROOMY)
    monkeypatch.setattr(read_scope, "open_store", lambda *_a, **_k: (_ for _ in ()).throw(OSError(errno.ENOSPC, "no space", str(cases / "x"))))

    body = _query(cases)

    assert body["error_code"] == "E_DISK_FULL"
    assert set(body["details"]) == {"location", "free_bytes", "required_free_bytes"}
    assert str(tmp_path) not in json.dumps(body)
    assert "operator" in body["message"]


def test_a_full_disk_leaves_its_path_mount_point_and_free_space_in_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cases = tmp_path / "cases"
    _evtx_case(cases)
    _probe(monkeypatch, 1024)
    monkeypatch.setattr(read_scope, "open_store", _store_open_failure)

    with caplog.at_level("ERROR", logger="atoami.core.failure"):
        _query(cases)

    line = caplog.text
    assert "location=case" in line
    assert str(cases) in line
    assert "mount_point=" in line
    assert "free_bytes=1024" in line


def test_the_windows_search_order_is_tmp_before_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SQLite's Win32 VFS reads ``TMP`` first and Python's ``tempfile`` ``TEMP`` first: the two can name different volumes."""
    first = tmp_path / "tmp"
    second = tmp_path / "temp"
    first.mkdir()
    second.mkdir()
    monkeypatch.setenv("TMP", str(first))
    monkeypatch.setenv("TEMP", str(second))

    assert sqlite_temp_directory(windows=True) == first
    monkeypatch.setenv("TMP", str(tmp_path / "absent"))
    assert sqlite_temp_directory(windows=True) == second


def test_a_spill_with_no_temp_directory_to_measure_is_still_temp_with_unknown_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An explicit SQLITE_FULL of a spill is the temp directory's; the case's low space is no evidence about it (ADR-0214)."""
    monkeypatch.setattr("atoami.mcp.errors.sqlite_temp_directory", lambda: None)
    _probe(monkeypatch, 1024)  # the case looks full: it must not decide a spill

    full = sqlite3.OperationalError("database or disk is full")
    full.sqlite_errorcode = sqlite3.SQLITE_FULL  # type: ignore[attr-defined]
    spill = disk_full_failure(full, tmp_path, spill=True)
    other = disk_full_failure(sqlite3.OperationalError("malformed"), tmp_path, spill=True)

    assert spill is not None
    assert spill.error_object.details == {"location": "temp", "free_bytes": -1, "required_free_bytes": DISK_FULL_FREE_BYTES}
    assert other is None
