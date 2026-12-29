# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""DSK-008/DSK-020: the CLI reports a full disk as one error line with exit 1, never a traceback -- including in the best-effort records that swallow it."""

from __future__ import annotations

import errno
import logging
import sqlite3
import types
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from atoami.cli import artifact_commands, background, main
from atoami.core.case import ArtifactEntry
from atoami.core.integrity import write_integrity_table
from atoami.core.operation_log import record_case_operation
from atoami.vocabulary import ArtifactType

# The guidance docs/design/11-entrypoints.md「容量不足の表示」requires; run/reanalyze add the resume promise.
_GUIDANCE = "Free up disk space and run the same command again."
_RESUME_GUIDANCE = "Free up disk space and run the same command again: it skips the tasks that already completed and continues where the run stopped."


def _raise_enospc(*_args: object, **_kwargs: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def _raise_sqlite_full(**_kwargs: object) -> None:
    message = "cannot write the database"
    raise type("SqliteFailure", (sqlite3.Error,), {"sqlite_errorcode": sqlite3.SQLITE_FULL})(message)


def _operation_rows(case_dir: Path, columns: str) -> list[tuple]:
    with closing(sqlite3.connect(case_dir / "operations_log.sqlite")) as conn:
        return conn.execute(f"SELECT {columns} FROM operation_entries ORDER BY id").fetchall()


def test_create_case_reports_a_full_disk_without_a_traceback_or_a_temp_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("atoami.core.case.flush_to_disk", _raise_enospc)
    cases_dir = tmp_path / "cases"

    rc = main(["create-case", "--case-id", "IR-DSK008-CREATE", "--cases-dir", str(cases_dir)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: [Errno 28] No space left on device" in err
    assert _GUIDANCE in err
    assert "Traceback" not in err
    assert not list(cases_dir.rglob("*.tmp"))


def test_create_case_reports_the_full_audit_log_as_a_full_disk(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """DSK-008: on NTFS a 0-free disk still takes the small case.yaml, so the case_create record meets SQLITE_FULL first (11.1節「容量不足の表示」)."""
    monkeypatch.setattr(
        "atoami.core.operation_log.sqlite3",
        types.SimpleNamespace(connect=_sqlite_full_connect, Error=sqlite3.Error, Row=sqlite3.Row),
    )
    cases_dir = tmp_path / "cases"

    rc = main(["create-case", "--case-id", "IR-DSK008-AUDIT", "--cases-dir", str(cases_dir)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: E_STATE_AUDIT_LOG_FAILED: could not record case_create for IR-DSK008-AUDIT" in err
    assert _GUIDANCE in err
    assert "Traceback" not in err
    assert not (cases_dir / "IR-DSK008-AUDIT").exists()
    assert list(cases_dir.iterdir()) == []


def test_create_case_keeps_the_audit_log_code_for_a_sqlite_failure_that_is_not_a_full_disk(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """DSK-008: only the capacity chain is renamed E_DISK_FULL; another sqlite3.Error keeps E_STATE_AUDIT_LOG_FAILED."""
    monkeypatch.setattr(
        "atoami.core.operation_log.sqlite3",
        types.SimpleNamespace(connect=_sqlite_ioerr_connect, Error=sqlite3.Error, Row=sqlite3.Row),
    )
    cases_dir = tmp_path / "cases"

    rc = main(["create-case", "--case-id", "IR-DSK008-AUDIT2", "--cases-dir", str(cases_dir)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_STATE_AUDIT_LOG_FAILED: could not record case_create for IR-DSK008-AUDIT2" in err
    assert "E_DISK_FULL" not in err
    assert "Traceback" not in err
    assert not (cases_dir / "IR-DSK008-AUDIT2").exists()
    assert list(cases_dir.iterdir()) == []


def test_create_case_reads_a_refused_audit_write_on_a_nearly_full_disk_as_a_full_disk(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """DSK-012: Windows SQLite reports a full disk as SQLITE_IOERR too; below the threshold the CLI names it E_DISK_FULL (ADR-0091)."""
    monkeypatch.setattr(
        "atoami.core.operation_log.sqlite3",
        types.SimpleNamespace(connect=_sqlite_ioerr_connect, Error=sqlite3.Error, Row=sqlite3.Row),
    )
    monkeypatch.setattr("atoami.cli.free_space_below_threshold", lambda _path: (True, 1024))
    cases_dir = tmp_path / "cases"

    rc = main(["create-case", "--case-id", "IR-DSK012-IOERR", "--cases-dir", str(cases_dir)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: E_STATE_AUDIT_LOG_FAILED: could not record case_create for IR-DSK012-IOERR" in err
    assert _GUIDANCE in err
    assert "Traceback" not in err
    assert not (cases_dir / "IR-DSK012-IOERR").exists()


def test_create_case_keeps_the_audit_code_above_the_free_space_threshold(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """DSK-012: the same SQLITE_IOERR with room left to write is not a full disk; the stage's own code stays (ADR-0091)."""
    monkeypatch.setattr(
        "atoami.core.operation_log.sqlite3",
        types.SimpleNamespace(connect=_sqlite_ioerr_connect, Error=sqlite3.Error, Row=sqlite3.Row),
    )
    monkeypatch.setattr("atoami.cli.free_space_below_threshold", lambda _path: (False, 64 * 1024 * 1024))
    cases_dir = tmp_path / "cases"

    rc = main(["create-case", "--case-id", "IR-DSK012-IOERR2", "--cases-dir", str(cases_dir)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_STATE_AUDIT_LOG_FAILED: could not record case_create for IR-DSK012-IOERR2" in err
    assert "E_DISK_FULL" not in err


def test_a_bare_sqlite_refusal_of_a_case_command_is_read_on_the_free_space(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """DSK-012: a sqlite3.Error that reaches the top handler is E_DISK_FULL below the threshold and keeps its raise above it (ADR-0091)."""
    message = "unable to open database file"
    cantopen = type("SqliteCantopen", (sqlite3.Error,), {"sqlite_errorcode": sqlite3.SQLITE_CANTOPEN})(message)

    def _raise_cantopen(**_kwargs: object) -> None:
        raise cantopen

    cases_dir = tmp_path / "cases"
    case_id = "IR-DSK012-CANTOPEN"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    capsys.readouterr()
    monkeypatch.setattr("atoami.cli.host_commands.record_case_operation", _raise_cantopen)

    monkeypatch.setattr("atoami.cli.free_space_below_threshold", lambda _path: (True, 1024))
    rc = main(["add-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", "host-a", "--os", "windows"])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: unable to open database file" in err
    assert _GUIDANCE in err
    assert "Traceback" not in err

    monkeypatch.setattr("atoami.cli.free_space_below_threshold", lambda _path: (False, 64 * 1024 * 1024))
    with pytest.raises(sqlite3.Error):
        main(["add-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", "host-b", "--os", "windows"])


def test_a_missing_file_is_not_read_as_a_full_disk(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """DSK-012: decision 2 -- a plain OSError keeps its own reading however little space is left."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-DSK012-NOFILE"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    capsys.readouterr()
    monkeypatch.setattr("atoami.cli.free_space_below_threshold", lambda _path: (True, 1024))

    rc = main(["run", "--case-id", case_id, "--cases-dir", str(cases_dir), "--config", str(tmp_path / "absent.yaml")])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR:" in err
    assert "E_DISK_FULL" not in err


def test_add_host_keeps_the_manifest_and_reports_a_full_disk(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-DSK008-HOST"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    case_path = cases_dir / case_id / "case.yaml"
    before = case_path.read_bytes()
    capsys.readouterr()

    monkeypatch.setattr("atoami.core.case.flush_to_disk", _raise_enospc)
    rc = main(["add-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", "host-1", "--os", "windows"])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: [Errno 28] No space left on device" in err
    assert _GUIDANCE in err
    assert "Traceback" not in err
    assert case_path.read_bytes() == before
    assert not list((cases_dir / case_id).rglob("*.tmp"))


def test_add_artifact_reports_a_failed_rename_as_a_full_disk(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-DSK008-ARTIFACT"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", case_id, "--cases-dir", str(cases_dir), "--host-id", "host-1", "--os", "windows"]) == 0
    memory_dir = tmp_path / "memory"
    memory_dir.mkdir()
    case_path = cases_dir / case_id / "case.yaml"
    before = case_path.read_bytes()
    capsys.readouterr()

    # The replace is where the space can run out after the write itself succeeded.
    monkeypatch.setattr("atoami.core.case.replace_with_retry", _raise_enospc)
    rc = main(
        [
            "add-artifact",
            "--case-id",
            case_id,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            "host-1",
            "--type",
            "memory_dir",
            "--path",
            str(memory_dir),
        ]
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: [Errno 28] No space left on device" in err
    assert _GUIDANCE in err
    assert "Traceback" not in err
    assert case_path.read_bytes() == before
    assert not list((cases_dir / case_id).rglob("*.tmp"))


def test_run_reports_a_bare_space_error_with_the_resume_guidance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-DSK008-RUN"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")
    capsys.readouterr()

    monkeypatch.setattr("atoami.cli.case_run.run_case_schedule", _raise_enospc)
    rc = main(["run", "--case-id", case_id, "--cases-dir", str(cases_dir), "--config", str(config_path)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: [Errno 28] No space left on device" in err
    assert _RESUME_GUIDANCE in err
    assert "Traceback" not in err
    # The run end is recorded under E_DISK_FULL even though the exception carried no code.
    assert ("failed", "E_DISK_FULL") in _operation_rows(cases_dir / case_id, "result_status, error_code")


def test_run_reports_a_sqlite_full_error_as_a_full_disk(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-DSK008-SQLITE"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")
    capsys.readouterr()

    monkeypatch.setattr("atoami.cli.case_run.run_case_schedule", _raise_sqlite_full)
    rc = main(["run", "--case-id", case_id, "--cases-dir", str(cases_dir), "--config", str(config_path)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: cannot write the database" in err
    assert _RESUME_GUIDANCE in err
    assert "Traceback" not in err


def test_run_guides_through_a_full_disk_the_scheduler_already_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scheduler stops a run with E_DISK_FULL as a RuntimeError; the guidance line is still owed."""

    def _fake_run_case_schedule(**_kwargs: object) -> None:
        message = "E_DISK_FULL: the filesystem holding the case filled up during the run"
        raise RuntimeError(message)

    cases_dir = tmp_path / "cases"
    case_id = "IR-DSK008-NAMED"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")
    capsys.readouterr()

    monkeypatch.setattr("atoami.cli.case_run.run_case_schedule", _fake_run_case_schedule)
    rc = main(["run", "--case-id", case_id, "--cases-dir", str(cases_dir), "--config", str(config_path)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: the filesystem holding the case filled up during the run" in err
    assert _RESUME_GUIDANCE in err
    assert "Traceback" not in err


def test_an_oserror_that_is_not_a_full_disk_still_escapes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0089 decision 6: other OSErrors keep the behavior they had before."""

    def _raise_eacces(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr("atoami.core.case.flush_to_disk", _raise_eacces)
    with pytest.raises(OSError, match="Permission denied"):
        main(["create-case", "--case-id", "IR-DSK008-EACCES", "--cases-dir", str(tmp_path / "cases")])
    assert "E_DISK_FULL" not in capsys.readouterr().err


def _raise_wrapped_host_values(*_args: object, **_kwargs: object) -> None:
    """A stage code that wraps the space failure: decision 2 still owes E_DISK_FULL."""
    message = "E_HOST_VALUES_WRITE_FAILED: cannot write host_values.json"
    exc = ValueError(message)
    exc.__cause__ = OSError(errno.ENOSPC, "No space left on device")
    raise exc


def test_run_reports_a_full_disk_wrapped_in_a_stage_code(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir = tmp_path / "cases"
    case_id = "IR-DSK008-WRAPPED"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")
    capsys.readouterr()

    monkeypatch.setattr("atoami.cli.case_run.run_case_schedule", _raise_wrapped_host_values)
    rc = main(["run", "--case-id", case_id, "--cases-dir", str(cases_dir), "--config", str(config_path)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: E_HOST_VALUES_WRITE_FAILED: cannot write host_values.json" in err
    assert _RESUME_GUIDANCE in err
    assert "Traceback" not in err
    # E_DISK_FULL wins the code; the stage's own text survives behind it.
    assert any(
        code == "E_DISK_FULL" and "E_HOST_VALUES_WRITE_FAILED: cannot write host_values.json" in message
        for status, code, message in _operation_rows(cases_dir / case_id, "result_status, error_code, message")
        if status == "failed"
    )


def test_a_full_disk_before_the_lock_aborts_the_reservation_under_e_disk_full(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reservation this command holds must end as E_DISK_FULL, not under the stage's code."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-DSK008-RESERVE"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")
    capsys.readouterr()

    # The reservation exists before the schedule starts: fail where the lock is not yet taken.
    monkeypatch.setattr("atoami.cli.run_command.resolve_tool_paths", _raise_wrapped_host_values)
    rc = main(["run", "--case-id", case_id, "--cases-dir", str(cases_dir), "--config", str(config_path)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: E_HOST_VALUES_WRITE_FAILED: cannot write host_values.json" in err
    assert _RESUME_GUIDANCE in err
    assert ("operation_aborted", "E_DISK_FULL") in _operation_rows(cases_dir / case_id, "event_type, error_code")


def test_forced_run_gets_the_plain_retry_line(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """run --force re-runs every target, so promising a resume would mislead the operator."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-DSK008-FORCE"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")
    capsys.readouterr()

    monkeypatch.setattr("atoami.cli.case_run.run_case_schedule", _raise_enospc)
    rc = main(["run", "--case-id", case_id, "--cases-dir", str(cases_dir), "--config", str(config_path), "--force"])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: [Errno 28] No space left on device" in err
    assert _GUIDANCE in err
    assert "skips the tasks that already completed" not in err


def test_reanalyze_gets_the_plain_retry_line(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """reanalyze is always forced: the same command re-runs everything, not a resume."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-DSK008-REANALYZE"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")
    capsys.readouterr()

    monkeypatch.setattr("atoami.cli.case_run.run_case_schedule", _raise_enospc)
    rc = main(["reanalyze", "--case-id", case_id, "--cases-dir", str(cases_dir), "--config", str(config_path)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: [Errno 28] No space left on device" in err
    assert _GUIDANCE in err
    assert "skips the tasks that already completed" not in err


def _raise_other_oserror(*_args: object, **_kwargs: object) -> None:
    raise OSError(errno.EACCES, "Permission denied")


def _sqlite_full_connect(*_args: object, **_kwargs: object) -> None:
    message = "disk I/O error"
    raise type("SqliteFull", (sqlite3.Error,), {"sqlite_errorcode": sqlite3.SQLITE_FULL})(message)


def _sqlite_ioerr_connect(*_args: object, **_kwargs: object) -> None:
    message = "disk I/O error"
    raise type("SqliteIoerr", (sqlite3.Error,), {"sqlite_errorcode": sqlite3.SQLITE_IOERR})(message)


def _one_record(caplog: pytest.LogCaptureFixture, text: str) -> logging.LogRecord:
    matches = [record for record in caplog.records if text in record.getMessage()]
    assert len(matches) == 1
    return matches[0]


def test_run_loses_the_record_and_its_trace_yet_reports_only_the_guidance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DSK-020: the operation log is full and so is the status.json that would trace it; the last line stays the answer."""
    cases_dir = tmp_path / "cases"
    case_id = "IR-DSK020-LOST"
    assert main(["create-case", "--case-id", case_id, "--cases-dir", str(cases_dir)]) == 0
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")
    capsys.readouterr()

    monkeypatch.setattr("atoami.cli.case_run.run_case_schedule", _raise_enospc)
    monkeypatch.setattr(
        "atoami.core.operation_log.sqlite3",
        types.SimpleNamespace(connect=_sqlite_full_connect, Error=sqlite3.Error, Row=sqlite3.Row),
    )
    monkeypatch.setattr("atoami.core.operation_log.append_case_warnings", _raise_enospc)
    monkeypatch.setattr("atoami.cli.background.append_case_warnings", _raise_enospc)

    with caplog.at_level(logging.WARNING):
        rc = main(["run", "--case-id", case_id, "--cases-dir", str(cases_dir), "--config", str(config_path)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: E_DISK_FULL: [Errno 28] No space left on device" in err
    assert _RESUME_GUIDANCE in err
    assert "Traceback" not in err
    fallbacks = [record for record in caplog.records if "could not add" in record.getMessage() or "could not record the abort" in record.getMessage()]
    assert fallbacks
    assert all(record.exc_info is None for record in fallbacks)


def test_the_case_warning_fallback_names_a_full_disk_on_one_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The trace of the lost operation record must not bury the E_DISK_FULL answer with a traceback (11.1節「容量不足の表示」)."""
    monkeypatch.setattr("atoami.core.operation_log.append_operation_entry", lambda **_kwargs: "W_OPERATION_LOG_WRITE_FAILED: disk I/O error")

    for raiser, traced in ((_raise_enospc, False), (_raise_other_oserror, True)):
        caplog.clear()
        monkeypatch.setattr("atoami.core.operation_log.append_case_warnings", raiser)
        record_case_operation(
            case_dir=tmp_path,
            case_id="IR-DSK020",
            event_type="host_add",
            result_status="failed",
            actor_username="u",
            actor_origin="cli",
            operation_id="op-1",
            message="m",
        )
        record = _one_record(caplog, "to the case warnings of IR-DSK020")
        assert (record.exc_info is not None) is traced
        if not traced:
            assert "[Errno 28] No space left on device" in record.getMessage()


def test_the_aggregated_warning_names_a_full_disk_on_one_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    for raiser, traced in ((_raise_enospc, False), (_raise_other_oserror, True)):
        caplog.clear()
        monkeypatch.setattr(background, "append_case_warnings", raiser)
        background._aggregate_warning(case_dir=tmp_path, case_id="IR-DSK020", warning="w")
        assert (_one_record(caplog, "could not add w to the case warnings of IR-DSK020").exc_info is not None) is traced


def test_the_abort_record_names_a_full_disk_on_one_line(tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(background, "read_lock_holder", lambda _case_dir: {"state": "reserved", "operation_id": "op-9"})
    monkeypatch.setattr(background, "release_reservation", lambda **_kwargs: True)

    for raiser, traced in ((_raise_enospc, False), (_raise_other_oserror, True)):
        caplog.clear()
        monkeypatch.setattr(background, "record_operation_aborted", raiser)
        assert (
            background.abort_reservation(
                case_dir=tmp_path, case_id="IR-DSK020", operation_id="op-9", actor_username="u", error_code="E_DISK_FULL", message="m"
            )
            is True
        )
        assert (_one_record(caplog, "could not record the abort of operation op-9").exc_info is not None) is traced


def test_the_integrity_table_write_names_a_full_disk_on_one_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    for raiser, traced in ((_raise_enospc, False), (_raise_other_oserror, True)):
        caplog.clear()
        monkeypatch.setattr("atoami.core.integrity.atomic_write_json", raiser)
        write_integrity_table(tmp_path, "host-1", "ART-1", "0" * 64, [])
        assert (_one_record(caplog, "could not write the integrity table of host-1/ART-1").exc_info is not None) is traced


def test_the_integrity_table_scan_names_a_full_disk_on_one_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_dir = tmp_path / "dir"
    source_dir.mkdir()
    artifact = ArtifactEntry(
        artifact_id="ART-1",
        type=ArtifactType.MEMORY_DIR,
        path=source_dir,
        sha256="0" * 64,
        registered_at=datetime(2026, 1, 1, tzinfo=UTC),
    )

    for raiser, traced in ((_raise_enospc, False), (_raise_other_oserror, True)):
        caplog.clear()
        monkeypatch.setattr(artifact_commands, "scan_artifact_tree", raiser)
        artifact_commands._record_integrity_table(tmp_path, "host-1", artifact, source_dir)
        assert (_one_record(caplog, "could not build the integrity table of host-1/ART-1").exc_info is not None) is traced
