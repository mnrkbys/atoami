# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Clearing the rows of sources that are no longer configured (14.11 OSC-001 to OSC-009; docs/design/08-runner-contract.md).

The stores are built directly (``tests/mcp_harness.py``) so that each case states which sources a store holds and
which the configuration still enables; the scheduler-level tests only check the order of the steps of a run.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path, PureWindowsPath
from typing import Any

import pytest
import yaml

from atoami.config import CapabilityMappingConfig, current_platform
from atoami.core import orphan_cleanup
from atoami.core.case import CaseManifest
from atoami.core.operation_log import operation_log_path
from atoami.core.orphan_cleanup import CleanupRequest, cleanup_orphan_sources
from atoami.core.store import load_case_status, update_runner_status
from atoami.vocabulary import HostOS
from tests.mcp_harness import host_entry, write_case, write_prefetch_store, write_store

EVENTS = "atoami.runners.disk.ntfs_logfile.runners.LogFileEventsRunner"
RETIRED = "atoami.runners.disk.ntfs_log_tracker.NtfsLogTrackerRunner"
#: A Runner this version no longer has (ADR-0274); a case analyzed by an older version still holds its rows.
RETIRED_PECMD = "atoami.runners.prefetch.pecmd.PECmdRunner"
SCCA = "atoami.runners.prefetch.scca.SccaPrefetchRunner"
CAPABILITY = "logfile_transactions"


def mapping(capability: str = CAPABILITY, artifact_type: str = "ntfs_metadata_dir", *runners: dict[str, Any]) -> CapabilityMappingConfig:
    return CapabilityMappingConfig.model_validate({"capabilities": {capability: {"artifact_types": [artifact_type], "runners": list(runners)}}})


def runner(class_name: str, *, enabled: bool = True, run_on: list[str] | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {"class": class_name, "os": ["windows"], "enabled": enabled}
    if run_on is not None:
        entry["run_on"] = run_on
    return entry


def other_environment() -> str:
    """A ``run_on`` value that is not the platform running the tests."""
    return "linux" if current_platform() == HostOS.WINDOWS else "windows"


def build_case(tmp_path: Path, artifacts: tuple[tuple[str, str], ...] = (("ntfs-001", "ntfs_metadata_dir"),)) -> Path:
    return write_case(tmp_path / "cases", "IR-1", hosts=[host_entry("H1", artifacts=artifacts)])


def request(case_dir: Path, config: CapabilityMappingConfig, *, keep: str | None = None) -> CleanupRequest:
    return CleanupRequest(
        case_id="IR-1",
        case_dir=case_dir,
        capability_mapping=config,
        actor_username="alice",
        actor_origin="cli",
        operation_id="op-1",
        keep_reason=keep,
    )


def run_cleanup(
    case_dir: Path, config: CapabilityMappingConfig, *, keep: str | None = None, host_id: str | None = None, artifact_id: str | None = None
) -> None:
    manifest = CaseManifest.model_validate(yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8")))
    cleanup_orphan_sources(request(case_dir, config, keep=keep), case_manifest=manifest, host_id=host_id, artifact_id=artifact_id)


def two_sources_store(case_dir: Path, *, retired_columns: bool = False) -> Path:
    """A logfile_transactions store holding rows of the current runner and of a retired one."""
    row = {"timestamp": "2026-08-17T00:00:00.000000Z", "timestamp_unix_ms": 1786924800000, "event": "FILE_CREATE", "action": "CREATE"}
    store = write_store(
        case_dir,
        "H1",
        "ntfs-001",
        CAPABILITY,
        [
            {**row, "lsn": 1, "_source": EVENTS},
            {**row, "lsn": 2, "_source": EVENTS},
            {**row, "lsn": 3, "_source": RETIRED},
            {**row, "lsn": 4, "_source": RETIRED},
        ],
    )
    if retired_columns:
        with closing(sqlite3.connect(store)) as conn:
            for column, kind in (("detail", "TEXT"), ("redo_operation", "TEXT"), ("name_is_guessed", "INTEGER")):
                conn.execute(f"ALTER TABLE records ADD COLUMN {column} {kind}")
            conn.commit()
    return store


def capability_dir(case_dir: Path) -> Path:
    return case_dir / "H1" / "ntfs-001" / CAPABILITY


def sources_of(store: Path) -> dict[str, int]:
    with closing(sqlite3.connect(store)) as conn:
        return dict(conn.execute("SELECT _source, COUNT(*) FROM records GROUP BY _source"))


def events_of(case_dir: Path, event_type: str = "runner_cleanup_orphan_sources") -> list[dict[str, Any]]:
    if not operation_log_path(case_dir).exists():
        return []
    with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
        rows = conn.execute(
            "SELECT result_status, host_id, artifact_id, capability, error_code, details FROM operation_entries WHERE event_type = ? ORDER BY id",
            (event_type,),
        ).fetchall()
    return [
        {
            "result_status": r[0],
            "host_id": r[1],
            "artifact_id": r[2],
            "capability": r[3],
            "error_code": r[4],
            "details": json.loads(r[5]) if r[5] else None,
        }
        for r in rows
    ]


def write_meta(case_dir: Path, runners: dict[str, dict[str, Any]], record_count: int) -> None:
    meta = {
        "case_id": "IR-1",
        "host_id": "H1",
        "artifact_id": "ntfs-001",
        "capability": CAPABILITY,
        "path_base": "capability_dir",
        "updated_at": "2026-01-01T00:00:00Z",
        "runners": [
            {
                "runner": name,
                "status": "completed",
                "started_at": None,
                "completed_at": None,
                "raw_output_paths": [],
                "record_count": 2,
                "parent_record_count": None,
                **fields,
            }
            for name, fields in runners.items()
        ],
        "normalized_output_path": "normalized.sqlite",
        "record_count": record_count,
    }
    (capability_dir(case_dir) / "_meta.json").write_text(json.dumps(meta), encoding="utf-8")


class TestOrphans:
    """OSC-001: which sources are cleared."""

    def test_a_retired_runners_rows_and_legacy_columns_are_cleared_on_reanalysis(self, tmp_path):
        case_dir = build_case(tmp_path)
        store = two_sources_store(case_dir, retired_columns=True)
        write_meta(case_dir, {EVENTS: {}, RETIRED: {}}, record_count=4)

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        assert sources_of(store) == {EVENTS: 2}
        meta = json.loads((capability_dir(case_dir) / "_meta.json").read_text(encoding="utf-8"))
        assert [entry["runner"] for entry in meta["runners"]] == [EVENTS]
        assert meta["record_count"] == 2

    def test_a_runner_the_environment_excludes_is_not_an_orphan(self, tmp_path):
        """run_on takes a runner out of this run, not out of the configuration (ADR-0027): its rows stay."""
        case_dir = build_case(tmp_path)
        store = two_sources_store(case_dir)

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS), runner(RETIRED, run_on=[other_environment()])))

        assert sources_of(store) == {EVENTS: 2, RETIRED: 2}
        assert events_of(case_dir) == []

    def test_a_disabled_runner_is_an_orphan(self, tmp_path):
        case_dir = build_case(tmp_path)
        store = two_sources_store(case_dir)

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS), runner(RETIRED, enabled=False)))

        assert sources_of(store) == {EVENTS: 2}

    def test_with_no_enabled_runner_every_row_goes(self, tmp_path):
        case_dir = build_case(tmp_path)
        store = two_sources_store(case_dir)

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS, enabled=False)))

        assert sources_of(store) == {}

    def test_a_capability_that_left_config_is_not_touched(self, tmp_path):
        case_dir = build_case(tmp_path)
        store = two_sources_store(case_dir)

        run_cleanup(case_dir, mapping("usn_journal", "ntfs_metadata_dir", runner("atoami.runners.disk.mftecmd.MFTECmdUsnRunner")))

        assert sources_of(store) == {EVENTS: 2, RETIRED: 2}

    def test_the_scope_limits_the_stores(self, tmp_path):
        case_dir = build_case(tmp_path, (("ntfs-001", "ntfs_metadata_dir"), ("ntfs-002", "ntfs_metadata_dir")))
        first = two_sources_store(case_dir)
        row = {
            "timestamp": "2026-08-17T00:00:00.000000Z",
            "timestamp_unix_ms": 1786924800000,
            "event": "FILE_CREATE",
            "action": "CREATE",
            "lsn": 9,
            "_source": RETIRED,
        }
        second = write_store(case_dir, "H1", "ntfs-002", CAPABILITY, [row])

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)), host_id="H1", artifact_id="ntfs-001")

        assert sources_of(first) == {EVENTS: 2}
        assert sources_of(second) == {RETIRED: 1}

    def test_an_orphan_named_only_by_the_meta_is_cleared_too(self, tmp_path):
        case_dir = build_case(tmp_path)
        store = two_sources_store(case_dir)
        with closing(sqlite3.connect(store)) as conn:
            conn.execute("DELETE FROM records WHERE _source = ?", (RETIRED,))
            conn.commit()
        write_meta(case_dir, {EVENTS: {}, RETIRED: {"record_count": 0}}, record_count=2)

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        meta = json.loads((capability_dir(case_dir) / "_meta.json").read_text(encoding="utf-8"))
        assert [entry["runner"] for entry in meta["runners"]] == [EVENTS]


class TestKeep:
    """OSC-002: ``--keep-orphan-sources <reason>``."""

    def test_a_reason_keeps_the_rows_and_is_recorded_with_the_counts(self, tmp_path):
        case_dir = build_case(tmp_path)
        store = two_sources_store(case_dir)

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)), keep="audit of the retired runner")

        assert sources_of(store) == {EVENTS: 2, RETIRED: 2}
        (event,) = events_of(case_dir)
        assert (event["result_status"], event["host_id"], event["artifact_id"], event["capability"]) == ("success", "H1", "ntfs-001", CAPABILITY)
        assert event["details"] == {"kept_reason": "audit of the retired runner", "sources": {RETIRED: {"records": 2}}}


class TestRecord:
    """OSC-003: what is recorded, rewritten and removed besides the rows."""

    def test_the_event_status_json_and_the_generation_follow_the_deletion(self, tmp_path):
        case_dir = build_case(tmp_path)
        store = two_sources_store(case_dir)
        write_meta(case_dir, {EVENTS: {}, RETIRED: {}}, record_count=4)
        for name in (EVENTS, RETIRED):
            update_runner_status(
                case_dir=case_dir, case_id="IR-1", target=("H1", "ntfs-001", CAPABILITY, name), update={"status": "completed", "record_count": 2}
            )
        with closing(sqlite3.connect(store)) as conn:
            before = conn.execute("PRAGMA user_version").fetchone()[0]

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        (event,) = events_of(case_dir)
        assert event["details"] == {"sources": {RETIRED: {"records": 2}}}
        results = load_case_status(case_dir, "IR-1").results["H1"]["ntfs-001"][CAPABILITY]
        assert list(results) == [EVENTS]
        with closing(sqlite3.connect(store)) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == before + 1

    def test_the_only_runner_of_a_capability_leaves_no_empty_branch_in_status_json(self, tmp_path):
        case_dir = build_case(tmp_path)
        two_sources_store(case_dir)
        update_runner_status(case_dir=case_dir, case_id="IR-1", target=("H1", "ntfs-001", CAPABILITY, RETIRED), update={"status": "completed"})

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        assert load_case_status(case_dir, "IR-1").results == {}

    def test_an_existing_normalized_json_is_written_again_from_the_cleaned_store(self, tmp_path):
        case_dir = build_case(tmp_path)
        two_sources_store(case_dir)
        json_path = capability_dir(case_dir) / "normalized.json"
        json_path.write_text("[]", encoding="utf-8")

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        rows = json.loads(json_path.read_text(encoding="utf-8"))
        assert sorted(row["lsn"] for row in rows) == [1, 2]

    def test_no_normalized_json_is_created_when_there_was_none(self, tmp_path):
        case_dir = build_case(tmp_path)
        two_sources_store(case_dir)

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        assert not (capability_dir(case_dir) / "normalized.json").exists()


class TestPatternB:
    """OSC-004: the parent table goes with the events."""

    def test_the_parent_rows_and_their_events_of_an_orphan_are_deleted(self, tmp_path):
        case_dir = write_case(tmp_path / "cases", "IR-1", hosts=[host_entry("H1", artifacts=(("pf-001", "prefetch_dir"),))])
        file = {"events": [("EXECUTE", "2026-01-01T00:00:00.000000Z", 1767225600000, "last_run")], "path": "A.EXE-1.pf"}
        write_prefetch_store(case_dir, "H1", "pf-001", [{**file, "executable_name": "A.EXE"}], source=RETIRED_PECMD)
        store = case_dir / "H1" / "pf-001" / "prefetch_execution" / "normalized.sqlite"

        config = mapping("prefetch_execution", "prefetch_dir", runner(SCCA))
        run_cleanup(case_dir, config)

        with closing(sqlite3.connect(store)) as conn:
            parents = conn.execute("SELECT COUNT(*) FROM pf_files").fetchone()[0]
            events = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
        assert (parents, events) == (0, 0)
        (event,) = events_of(case_dir)
        assert event["details"]["sources"][RETIRED_PECMD] == {"records": 1, "parent_records": 1}


class TestRaw:
    """OSC-005: the raw files an orphan's entry names are deleted only when they are regular files under raw/."""

    def build(self, tmp_path: Path, raw_paths: list[str]) -> Path:
        case_dir = build_case(tmp_path)
        two_sources_store(case_dir)
        write_meta(case_dir, {EVENTS: {}, RETIRED: {"raw_output_paths": raw_paths}}, record_count=4)
        raw = capability_dir(case_dir) / "raw"
        raw.mkdir()
        (raw / "output.json").write_text("{}", encoding="utf-8")
        (raw / "subdir").mkdir()
        (case_dir / "outside.txt").write_text("keep me", encoding="utf-8")
        (raw / "link.json").symlink_to(case_dir / "outside.txt")
        return case_dir

    def test_only_a_regular_file_under_raw_is_deleted_and_the_rest_is_recorded(self, tmp_path):
        paths = ["raw/output.json", "raw/subdir", "raw/link.json", "raw/missing.json", "../../../outside.txt", "normalized.sqlite", "_meta.json", ""]
        case_dir = self.build(tmp_path, paths)

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        cap = capability_dir(case_dir)
        assert not (cap / "raw" / "output.json").exists()
        assert (cap / "raw" / "subdir").is_dir()
        assert (cap / "raw" / "link.json").is_symlink()
        assert (case_dir / "outside.txt").read_text(encoding="utf-8") == "keep me"
        assert (cap / "normalized.sqlite").is_file()
        (event,) = events_of(case_dir)
        report = event["details"]["sources"][RETIRED]
        assert report["raw_deleted"] == ["raw/output.json"]
        assert {item["path"]: item["reason"] for item in report["raw_not_deleted"]} == {
            "raw/subdir": "not a regular file",
            "raw/link.json": "a symbolic link or junction",
            "raw/missing.json": "does not exist",
            "../../../outside.txt": "outside raw/",
            "normalized.sqlite": "outside raw/",
            "_meta.json": "outside raw/",
            "": "not a path",
        }


class TestRawRoot:
    """OSC-005: a ``raw/`` that is itself a link, or reached through one, is not a place to delete from."""

    def build(self, tmp_path: Path, raw_paths: list[str]) -> tuple[Path, Path]:
        case_dir = build_case(tmp_path)
        two_sources_store(case_dir)
        write_meta(case_dir, {EVENTS: {}, RETIRED: {"raw_output_paths": raw_paths}}, record_count=4)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "evidence.txt").write_text("keep me", encoding="utf-8")
        return case_dir, outside

    def test_a_raw_directory_that_is_a_link_to_somewhere_else_is_left_alone(self, tmp_path):
        case_dir, outside = self.build(tmp_path, ["raw/evidence.txt"])
        (capability_dir(case_dir) / "raw").symlink_to(outside, target_is_directory=True)

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        assert (outside / "evidence.txt").read_text(encoding="utf-8") == "keep me"
        (event,) = events_of(case_dir)
        assert event["details"]["sources"][RETIRED]["raw_not_deleted"] == [
            {"path": "raw/evidence.txt", "reason": "reached through a symbolic link or junction"}
        ]

    @pytest.mark.parametrize(
        ("junction", "reason"),
        [("", "the capability directory is a symbolic link or junction"), ("raw", "reached through a symbolic link or junction")],
    )
    def test_nothing_is_deleted_through_a_junction(self, tmp_path, monkeypatch, junction, reason):
        case_dir, _ = self.build(tmp_path, ["raw/evidence.txt"])
        raw = capability_dir(case_dir) / "raw"
        raw.mkdir()
        (raw / "evidence.txt").write_text("keep me", encoding="utf-8")
        # A junction cannot be made here: the directory only reports itself as one.
        linked = capability_dir(case_dir) / junction
        monkeypatch.setattr(Path, "is_junction", lambda path: path == linked)

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        assert (raw / "evidence.txt").read_text(encoding="utf-8") == "keep me"
        (event,) = events_of(case_dir)
        assert event["details"]["sources"][RETIRED]["raw_not_deleted"] == [{"path": "raw/evidence.txt", "reason": reason}]

    def test_a_path_that_climbs_back_out_of_a_link_deletes_nothing_it_did_not_check(self, tmp_path):
        """``raw/jump/../victim.txt`` is checked as written: the link is traversed first, so it names the outside file."""
        case_dir, outside = self.build(tmp_path, ["raw/jump/../victim.txt"])
        nested = outside / "nested"
        nested.mkdir()
        (outside / "victim.txt").write_text("keep me", encoding="utf-8")
        raw = capability_dir(case_dir) / "raw"
        raw.mkdir()
        (raw / "victim.txt").write_text("the legitimate raw file", encoding="utf-8")
        (raw / "jump").symlink_to(nested, target_is_directory=True)

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        assert (outside / "victim.txt").read_text(encoding="utf-8") == "keep me"
        assert (raw / "victim.txt").is_file()
        (event,) = events_of(case_dir)
        assert event["details"]["sources"][RETIRED]["raw_not_deleted"] == [
            {"path": "raw/jump/../victim.txt", "reason": "not a plain path inside raw/"}
        ]

    def test_a_directory_inside_raw_that_is_a_link_is_not_followed(self, tmp_path):
        case_dir, outside = self.build(tmp_path, ["raw/linked/evidence.txt"])
        (capability_dir(case_dir) / "raw").mkdir()
        (capability_dir(case_dir) / "raw" / "linked").symlink_to(outside, target_is_directory=True)

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        assert (outside / "evidence.txt").is_file()


class TestPlainNames:
    """OSC-005: only a form that is allowed gets through, whatever the platform does with the rest."""

    FORMS = ("raw/Z:external-evidence.txt", "raw/C:\\x", "raw/a:b", "raw/./x", "raw//x", "raw/x\\..\\y", "raw/x/", "raw/..", "raw/")

    @pytest.mark.parametrize("item", FORMS)
    def test_a_name_that_is_not_plain_is_refused_and_recorded(self, tmp_path, item):
        case_dir = build_case(tmp_path)
        two_sources_store(case_dir)
        write_meta(case_dir, {EVENTS: {}, RETIRED: {"raw_output_paths": [item]}}, record_count=4)
        raw = capability_dir(case_dir) / "raw"
        raw.mkdir()
        decoys = [raw / "Z:external-evidence.txt", raw / "a:b", raw / "x\\..\\y", raw / "x"]
        if os.name == "nt":  # Windows cannot hold the other names; refusing the recorded form is what is left to see
            decoys = [raw / "x"]
        for decoy in decoys:
            decoy.write_text("keep me", encoding="utf-8")

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        assert all(decoy.is_file() for decoy in decoys)
        (event,) = events_of(case_dir)
        assert "raw_deleted" not in event["details"]["sources"][RETIRED]
        assert event["details"]["sources"][RETIRED]["raw_not_deleted"] == [{"path": item, "reason": "not a plain path inside raw/"}]

    @pytest.mark.parametrize("name", ["Z:external-evidence.txt", "C:\\x", "a:b", ".", "..", "", "x\\..\\y"])
    def test_windows_would_read_these_as_something_else_so_they_are_not_names(self, name):
        assert orphan_cleanup._plain_parts(f"raw/{name}") is None

    def test_windows_drops_the_prefix_of_a_drive_relative_part_which_is_why_the_form_is_refused(self):
        """The join the cleanup must never rely on: under Windows' rules ``raw`` + ``Z:external-evidence.txt`` leaves ``raw``."""
        raw = PureWindowsPath("C:/cases/IR-1/raw")

        assert not raw.joinpath("Z:external-evidence.txt").is_relative_to(raw)

    def test_a_plain_name_is_kept_as_it_is(self):
        assert orphan_cleanup._plain_parts("raw/sub/file.json") == ("raw", "sub", "file.json")


class TestRetry:
    """OSC-006: the order of the steps (design 08「順序」) leaves nothing stale behind a failure and nothing to find again."""

    def prepare(self, tmp_path: Path, meta: str) -> tuple[Path, Path]:
        case_dir = build_case(tmp_path)
        store = two_sources_store(case_dir)
        if meta == "orphan":
            write_meta(case_dir, {EVENTS: {}, RETIRED: {}}, record_count=4)
        elif meta == "current only":
            write_meta(case_dir, {EVENTS: {}}, record_count=4)
        (capability_dir(case_dir) / "normalized.json").write_text(json.dumps([{"lsn": 1}, {"lsn": 3}]), encoding="utf-8")
        for name in (EVENTS, RETIRED):
            update_runner_status(case_dir=case_dir, case_id="IR-1", target=("H1", "ntfs-001", CAPABILITY, name), update={"status": "completed"})
        return case_dir, store

    @staticmethod
    def refuse(*_args: object, **_kwargs: object) -> None:
        msg = "disk I/O error"
        raise OSError(msg)

    @staticmethod
    def no_stale_export(case_dir: Path) -> None:
        """The export is a compatibility file, so none is fine; one that still holds a retired row is not."""
        path = capability_dir(case_dir) / "normalized.json"
        assert not path.exists() or all(row["lsn"] in (1, 2) for row in json.loads(path.read_text(encoding="utf-8")))

    @pytest.mark.parametrize("meta", ["orphan", "current only", "absent"])
    def test_a_failed_export_leaves_no_stale_file_and_the_retry_is_clean(self, tmp_path, monkeypatch, meta):
        case_dir, store = self.prepare(tmp_path, meta)
        config = mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS))
        monkeypatch.setattr(orphan_cleanup.BaseRunner, "export_store_to_json", staticmethod(self.refuse))

        with pytest.raises(RuntimeError, match="E_NORMALIZED_WRITE_FAILED"):
            run_cleanup(case_dir, config)
        self.no_stale_export(case_dir)
        assert list(load_case_status(case_dir, "IR-1").results["H1"]["ntfs-001"][CAPABILITY]) == [EVENTS]
        monkeypatch.undo()
        run_cleanup(case_dir, config)

        assert sources_of(store) == {EVENTS: 2}
        self.no_stale_export(case_dir)
        assert list(load_case_status(case_dir, "IR-1").results["H1"]["ntfs-001"][CAPABILITY]) == [EVENTS]

    @pytest.mark.parametrize("meta", ["orphan", "current only", "absent"])
    def test_a_failed_status_update_leaves_the_rows_so_the_retry_finds_the_orphan(self, tmp_path, monkeypatch, meta):
        case_dir, store = self.prepare(tmp_path, meta)
        config = mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS))
        monkeypatch.setattr(orphan_cleanup, "remove_runner_status", self.refuse)

        with pytest.raises(RuntimeError, match="E_NORMALIZED_WRITE_FAILED"):
            run_cleanup(case_dir, config)
        assert sources_of(store) == {EVENTS: 2, RETIRED: 2}
        self.no_stale_export(case_dir)
        monkeypatch.undo()
        run_cleanup(case_dir, config)

        assert sources_of(store) == {EVENTS: 2}
        self.no_stale_export(case_dir)
        assert list(load_case_status(case_dir, "IR-1").results["H1"]["ntfs-001"][CAPABILITY]) == [EVENTS]

    def test_the_meta_element_is_removed_last(self, tmp_path, monkeypatch):
        case_dir, _store = self.prepare(tmp_path, "orphan")
        monkeypatch.setattr(orphan_cleanup, "_rewrite_meta", self.refuse)

        with pytest.raises(RuntimeError, match="E_NORMALIZED_WRITE_FAILED"):
            run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        meta = json.loads((capability_dir(case_dir) / "_meta.json").read_text(encoding="utf-8"))
        assert RETIRED in [entry["runner"] for entry in meta["runners"]]


class TestFailure:
    """OSC-006: a store that cannot be cleared fails the run before any task."""

    def test_a_failed_deletion_raises_and_is_recorded_for_that_store_only(self, tmp_path, monkeypatch):
        case_dir = build_case(tmp_path, (("ntfs-001", "ntfs_metadata_dir"), ("ntfs-002", "ntfs_metadata_dir")))
        first = two_sources_store(case_dir)
        row = {
            "timestamp": "2026-08-17T00:00:00.000000Z",
            "timestamp_unix_ms": 1786924800000,
            "event": "FILE_CREATE",
            "action": "CREATE",
            "lsn": 9,
            "_source": RETIRED,
        }
        second = write_store(case_dir, "H1", "ntfs-002", CAPABILITY, [row])
        original = orphan_cleanup._delete_rows

        def fail_for_the_first(store: Path, spec: Any, reports: Any) -> None:  # noqa: ANN401
            if store == first:
                msg = "disk I/O error"
                raise sqlite3.OperationalError(msg)
            original(store, spec, reports)

        monkeypatch.setattr(orphan_cleanup, "_delete_rows", fail_for_the_first)

        with pytest.raises(RuntimeError, match="E_NORMALIZED_WRITE_FAILED"):
            run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        assert sources_of(first) == {EVENTS: 2, RETIRED: 2}
        assert sources_of(second) == {}
        statuses = {(e["artifact_id"], e["result_status"], e["error_code"]) for e in events_of(case_dir)}
        assert statuses == {("ntfs-001", "failed", "E_NORMALIZED_WRITE_FAILED"), ("ntfs-002", "success", None)}

    def test_an_unreadable_store_with_nothing_named_by_the_meta_is_left_to_the_schedulers_own_check(self, tmp_path):
        case_dir = build_case(tmp_path)
        capability_dir(case_dir).mkdir(parents=True)
        (capability_dir(case_dir) / "normalized.sqlite").write_bytes(b"not a database")

        run_cleanup(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

        assert events_of(case_dir) == []


class TestInARun:
    """OSC-007: where the cleanup sits in a run."""

    def run_schedule(self, case_dir: Path, config: CapabilityMappingConfig, **kwargs: Any) -> bool:  # noqa: ANN401
        from atoami.core.scheduler import run_case_schedule  # noqa: PLC0415

        manifest = CaseManifest.model_validate(yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8")))
        return run_case_schedule(
            case_id="IR-1",
            case_dir=case_dir,
            case_manifest=manifest,
            capability_mapping=config,
            export_normalized_json=False,
            resolved_runnable_tasks=[],
            resolved_skipped_tasks=[],
            **kwargs,
        )

    def test_a_forced_run_clears_the_rows_before_it_starts_anything(self, tmp_path):
        case_dir = build_case(tmp_path)
        store = two_sources_store(case_dir)

        self.run_schedule(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)), force=True, operation_id="op-9")

        assert sources_of(store) == {EVENTS: 2}
        with closing(sqlite3.connect(operation_log_path(case_dir))) as conn:
            order = [row[0] for row in conn.execute("SELECT event_type FROM operation_entries ORDER BY id")]
        assert order.index("case_run_start") < order.index("runner_cleanup_orphan_sources")

    def test_a_reason_given_to_the_run_keeps_the_rows(self, tmp_path):
        case_dir = build_case(tmp_path)
        store = two_sources_store(case_dir)

        self.run_schedule(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)), keep_orphan_sources="evidence hold")

        assert sources_of(store) == {EVENTS: 2, RETIRED: 2}
        assert events_of(case_dir)[0]["details"]["kept_reason"] == "evidence hold"

    def test_the_scope_of_the_run_is_the_scope_of_the_cleanup(self, tmp_path):
        case_dir = build_case(tmp_path, (("ntfs-001", "ntfs_metadata_dir"), ("ntfs-002", "ntfs_metadata_dir")))
        two_sources_store(case_dir)
        row = {
            "timestamp": "2026-08-17T00:00:00.000000Z",
            "timestamp_unix_ms": 1786924800000,
            "event": "FILE_CREATE",
            "action": "CREATE",
            "lsn": 9,
            "_source": RETIRED,
        }
        other = write_store(case_dir, "H1", "ntfs-002", CAPABILITY, [row])

        self.run_schedule(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)), scope_host_id="H1", scope_artifact_id="ntfs-001")

        assert sources_of(other) == {RETIRED: 1}

    def test_a_cleanup_that_fails_stops_the_run_before_any_task(self, tmp_path, monkeypatch):
        from atoami.core import scheduler  # noqa: PLC0415

        case_dir = build_case(tmp_path)
        two_sources_store(case_dir)

        def refuse(*_args: object, **_kwargs: object) -> None:
            msg = "E_NORMALIZED_WRITE_FAILED: the rows could not be cleared"
            raise RuntimeError(msg)

        def never(*_args: object, **_kwargs: object) -> None:
            pytest.fail("a task was dispatched although the cleanup failed")

        monkeypatch.setattr(scheduler, "cleanup_orphan_sources", refuse)
        monkeypatch.setattr(scheduler, "_run_sequential_runnable_tasks", never)
        monkeypatch.setattr(scheduler, "_tasks_to_run", never)

        with pytest.raises(RuntimeError, match="E_NORMALIZED_WRITE_FAILED"):
            self.run_schedule(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)))

    def test_a_cancellation_accepted_before_the_run_began_deletes_nothing(self, tmp_path):
        from atoami.core.operation_control import request_cancel  # noqa: PLC0415

        case_dir = build_case(tmp_path)
        store = two_sources_store(case_dir)
        (case_dir / ".operations").mkdir(exist_ok=True)
        request_cancel(case_dir=case_dir, operation_id="op-9", actor_username="alice")

        canceled = self.run_schedule(case_dir, mapping(CAPABILITY, "ntfs_metadata_dir", runner(EVENTS)), operation_id="op-9")

        assert canceled is True
        assert sources_of(store) == {EVENTS: 2, RETIRED: 2}
        assert events_of(case_dir) == []


class TestOptions:
    """OSC-009: ``--keep-orphan-sources`` on ``run`` and ``reanalyze``."""

    @pytest.mark.parametrize("command", ["run", "reanalyze"])
    def test_the_option_takes_a_reason_and_defaults_to_none(self, command):
        from atoami.cli._parser import _build_parser  # noqa: PLC0415

        parser = _build_parser()
        assert parser.parse_args([command, "--case-id", "IR-1", "--keep-orphan-sources", "audit"]).keep_orphan_sources == "audit"
        assert parser.parse_args([command, "--case-id", "IR-1"]).keep_orphan_sources is None

    @pytest.mark.parametrize("command", ["run", "reanalyze"])
    @pytest.mark.parametrize("reason", ["", "  "])
    def test_an_empty_reason_is_refused_before_anything_starts(self, tmp_path, capsys, command, reason):
        from atoami.cli import main  # noqa: PLC0415

        rc = main([command, "--case-id", "IR-1", "--cases-dir", str(tmp_path / "cases"), "--keep-orphan-sources", reason])

        assert rc == 1
        assert "E_INPUT_INVALID: --keep-orphan-sources requires a reason" in capsys.readouterr().err


def test_the_published_sheets_of_a_retired_rdp_cache_runner_are_swept_by_name(tmp_path):
    case_dir = build_case(tmp_path, artifacts=(("rdp-001", "rdp_cache_dir"),))
    capability = case_dir / "H1" / "rdp-001" / "rdp_cache_tiles"
    juntei = capability / "raw" / "juntei"
    generation = juntei / "sheets-20261230T000000Z-1-0123abcd"
    generation.mkdir(parents=True)
    (generation / "000-00000.rtl.png").write_bytes(b"x")
    (generation / "000-00000.ltr.png").write_bytes(b"x")
    (juntei / "other.txt").write_bytes(b"x")
    report = orphan_cleanup._SourceReport()

    orphan_cleanup.remove_published_sheets(capability, keep=set(), report=report)

    assert not generation.exists()
    assert (juntei / "other.txt").is_file()
    assert len(report.raw_deleted) == 2
