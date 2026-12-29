# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""End-to-end behaviour of the ``extract`` CLI subcommand."""

import errno
import io
import json
import os
import shutil
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from atoami.cli import background, extract_command, main
from atoami.core import case as case_module
from atoami.core.adhoc_jobs import accept_lock, create_job, job_dir, job_lock_path, read_job, update_job
from atoami.core.case import load_case_manifest
from atoami.extract import extractor, publication
from atoami.extract.image_source import ImageSource
from atoami.extract.manifest import MANIFEST_FILENAME
from atoami.runners import file_lock
from tests.subprocess_support import patch_subprocess
from tests.synthetic_image import WINDOWS_VOLUME_FILES, build_disk_image, build_tar_filesystem, build_volume_image

CASE_ID = "IR-2026-001"
HOST_ID = "windows-host-001"
PROFILES_DIR = str(Path("config/extract_profiles"))


def _prepare_case(tmp_path: Path, image_bytes: bytes) -> tuple[Path, Path]:
    cases_dir = tmp_path / "cases"
    image_path = tmp_path / "evidence" / "disk.raw"
    image_path.parent.mkdir(parents=True, exist_ok=True)
    image_path.write_bytes(image_bytes)

    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--os", "windows"]) == 0
    assert (
        main(
            [
                "add-artifact",
                "--case-id",
                CASE_ID,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                HOST_ID,
                "--type",
                "disk_image",
                "--path",
                str(image_path),
            ],
        )
        == 0
    )
    return cases_dir, image_path


def _extract_argv(cases_dir: Path, *extra: str) -> list[str]:
    return [
        "extract",
        "--case-id",
        CASE_ID,
        "--cases-dir",
        str(cases_dir),
        "--host-id",
        HOST_ID,
        "--artifact-id",
        "disk_image-001",
        "--profiles-dir",
        PROFILES_DIR,
        *extra,
    ]


def _load_manifest(cases_dir: Path) -> dict:
    return yaml.safe_load((cases_dir / CASE_ID / "case.yaml").read_text(encoding="utf-8"))


def test_extract_creates_derived_artifacts_from_the_system_partition(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    assert main(_extract_argv(cases_dir)) == 0

    artifacts = _load_manifest(cases_dir)["hosts"][0]["artifacts"]
    by_type = {a["type"]: a for a in artifacts}
    assert by_type["disk_image"]["artifact_id"] == "disk_image-001"
    assert {"evtx_dir", "registry_dir", "prefetch_dir", "amcache_dir"} <= set(by_type)


def test_extract_goes_ahead_while_an_adhoc_volatility_job_runs(tmp_path: Path) -> None:
    """AHM-010: the job takes no run lock, so extraction over the case is neither refused nor does it disturb the job."""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    case_dir = cases_dir / CASE_ID
    with accept_lock(case_dir):
        create_job(
            case_dir,
            operation_id="op-live",
            host_id=HOST_ID,
            artifact_id="memory_dir-001",
            operation="adhoc_analysis",
            tool="windows.pslist.PsList",
            args={},
        )
        update_job(case_dir, "op-live", started_at=datetime.now(UTC))

    with file_lock.exclusive(job_lock_path(case_dir, "op-live")):
        assert main(_extract_argv(cases_dir)) == 0

    assert job_dir(case_dir, "op-live").exists()
    assert "abandoned_at" not in read_job(case_dir, "op-live")


def test_derived_artifacts_carry_provenance_metadata(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    artifacts = _load_manifest(cases_dir)["hosts"][0]["artifacts"]
    evtx = next(a for a in artifacts if a["type"] == "evtx_dir")

    assert evtx["metadata"]["path_base"] == "case_root"
    assert evtx["metadata"]["derived_from"] == {"artifact_id": "disk_image-001", "partition_key": "p2"}
    assert evtx["metadata"]["partition"]["index"] == 2
    assert evtx["metadata"]["partition"]["fs_type"] == "tar"
    assert evtx["metadata"]["partition"]["snapshot"] is None
    assert evtx["sha256"]


def test_an_extraction_records_how_its_source_image_was_verified(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    case_dir = cases_dir / CASE_ID
    before = datetime.now(UTC)
    assert main(_extract_argv(cases_dir)) == 0

    with sqlite3.connect(case_dir / "operations_log.sqlite") as connection:
        ((raw_details,),) = connection.execute("SELECT details FROM operation_entries WHERE event_type = 'artifact_extract'").fetchall()
    details = json.loads(raw_details)
    assert details["integrity_status"] == "verified_now"
    assert datetime.fromisoformat(details["integrity_verified_at"]) >= before


def _extract_details(cases_dir: Path, result_status: str) -> dict[str, object]:
    with sqlite3.connect(cases_dir / CASE_ID / "operations_log.sqlite") as connection:
        rows = connection.execute(
            "SELECT details FROM operation_entries WHERE event_type = 'artifact_extract' AND result_status = ?", (result_status,)
        ).fetchall()
    return json.loads(rows[-1][0])


def test_an_extraction_records_the_seconds_each_stage_took(tmp_path):
    """9章: the end record's ``stages`` names where a run's time went, in the order the stages ran."""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    stages = _extract_details(cases_dir, "success")["stages"]
    assert list(stages) == [
        "verify",
        "open",
        "plan",
        "prepare_staging",
        "materialize",
        "keep_failed_generated",
        "write_manifest",
        "record_file_state",
        "publish",
        "integrity_tables",
    ]
    assert all(isinstance(seconds, float) and seconds >= 0 for seconds in stages.values())


def test_a_run_that_changes_nothing_records_only_the_stages_it_reached(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    assert main(_extract_argv(cases_dir)) == 0

    assert list(_extract_details(cases_dir, "success")["stages"]) == ["verify", "open", "plan"]


def test_a_failed_extraction_records_the_stages_up_to_the_one_that_failed(tmp_path, monkeypatch):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    def refuse(*_args: object, **_kwargs: object) -> None:
        error = "E_EXTRACT_IO_FAILED: injected materialize failure"
        raise extractor.ExtractError(error)

    monkeypatch.setattr(publication, "materialize", refuse)
    assert main(_extract_argv(cases_dir)) == 1

    assert list(_extract_details(cases_dir, "failed")["stages"]) == ["verify", "open", "plan", "prepare_staging", "materialize"]


def _symlink(link: Path, target: Path, *, directory: bool = False) -> None:
    """Make a link, or skip the test where links are not permitted (Windows without the privilege)."""
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not permitted here")


def _skip_unless_links_work(tmp_path: Path) -> None:
    """The link tests need a filesystem that links; the fallback has its own test."""
    probe = tmp_path / "link-probe"
    probe.write_bytes(b"x")
    try:
        os.link(probe, tmp_path / "link-probe-2")
    except OSError:
        pytest.skip("this filesystem does not support hard links")


def _published_file(cases_dir: Path, relative: str) -> Path:
    return cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2" / "file_collection" / relative


def test_an_added_path_links_the_files_it_carries_forward_instead_of_copying_them(tmp_path):
    """15章「性能」: a run that adds one file does not copy the bytes already extracted."""
    _skip_unless_links_work(tmp_path)
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", "/Windows/System32/config/SYSTEM", "--partition", "p2")) == 0
    system = _published_file(cases_dir, "Windows/System32/config/SYSTEM")
    before = system.stat().st_ino

    assert main(_extract_argv(cases_dir, "--path", "/Windows/System32/config/SAM", "--partition", "p2")) == 0

    assert system.stat().st_ino == before
    assert system.read_bytes() == b"SYSTEM-hive"
    assert _published_file(cases_dir, "Windows/System32/config/SAM").read_bytes() == b"SAM-hive"


def test_a_carried_forward_file_is_copied_where_the_filesystem_refuses_the_link(tmp_path, monkeypatch):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", "/Windows/System32/config/SYSTEM", "--partition", "p2")) == 0
    system = _published_file(cases_dir, "Windows/System32/config/SYSTEM")
    before = system.stat().st_ino

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr(publication.os, "link", refuse)
    assert main(_extract_argv(cases_dir, "--path", "/Windows/System32/config/SAM", "--partition", "p2")) == 0

    assert system.stat().st_ino != before
    assert system.read_bytes() == b"SYSTEM-hive"


def test_a_file_extracted_again_never_writes_through_the_link_to_the_published_one(tmp_path, monkeypatch):
    """The staged name of a carried-forward file is a link to the published file; writing the file again must replace the name."""
    _skip_unless_links_work(tmp_path)
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", "/Windows/System32/config/SYSTEM", "--partition", "p2")) == 0
    system = _published_file(cases_dir, "Windows/System32/config/SYSTEM")
    published_inode = system.stat().st_ino
    seen: dict[str, object] = {}
    real = extract_command.reconcile.record_file_state
    real_copy = extractor._copy_file

    def note_the_name_before_it_is_written(image, volume_ref, planned_file, destination):
        if destination.name == "SYSTEM":
            seen["inode_at_write"] = destination.stat().st_ino  # the carried-forward link is still in place here
        return real_copy(image, volume_ref, planned_file, destination)

    monkeypatch.setattr(extractor, "_copy_file", note_the_name_before_it_is_written)

    def look_before_publish(manifest, *, materialized_root, published_root, case_dir, hashes):
        staged = materialized_root / "p2" / "file_collection" / "Windows" / "System32" / "config" / "SYSTEM"
        seen["staged_inode"] = staged.stat().st_ino
        seen["published"] = (system.stat().st_ino, system.read_bytes())
        return real(manifest, materialized_root=materialized_root, published_root=published_root, case_dir=case_dir, hashes=hashes)

    monkeypatch.setattr(extract_command.reconcile, "record_file_state", look_before_publish)
    assert (
        main(_extract_argv(cases_dir, "--path", "/Windows/System32/config/SYSTEM", "--path", "/Windows/System32/config/SAM", "--partition", "p2"))
        == 0
    )

    assert seen["inode_at_write"] == published_inode
    assert seen["published"] == (published_inode, b"SYSTEM-hive")
    assert seen["staged_inode"] != published_inode


def test_a_symlink_is_carried_forward_as_the_bytes_it_points_to(tmp_path):
    """A link to a symlink would dangle in staging; the copy before this change staged the bytes, so it still does."""
    target = tmp_path / "published" / "real"
    target.parent.mkdir()
    target.write_bytes(b"bytes")
    source = tmp_path / "published" / "alias"
    _symlink(source, Path(target.name))
    staged = tmp_path / "staging" / "alias"
    staged.parent.mkdir()

    publication._carry_forward(source, staged, root=tmp_path / "published")

    assert not staged.is_symlink()
    assert staged.read_bytes() == b"bytes"
    assert staged.stat().st_ino != target.stat().st_ino


def test_a_file_that_already_has_another_name_is_copied_not_linked(tmp_path):
    """A name already linked to a file kept elsewhere would make the next publication an alias of it."""
    _skip_unless_links_work(tmp_path)
    root = tmp_path / "published"
    root.mkdir()
    (root / "file").write_bytes(b"bytes")
    kept = tmp_path / "kept"
    os.link(root / "file", kept)
    staged = tmp_path / "staging" / "file"
    staged.parent.mkdir()

    publication._carry_forward(root / "file", staged, root=root)

    assert staged.read_bytes() == b"bytes"
    assert staged.stat().st_ino != kept.stat().st_ino


def test_a_file_reached_through_a_linked_directory_is_copied_not_linked(tmp_path):
    """A hard link would make the published file an alias of one outside the published tree."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_bytes(b"bytes")
    root = tmp_path / "published"
    root.mkdir()
    _symlink(root / "dir", outside, directory=True)
    staged = tmp_path / "staging" / "file"
    staged.parent.mkdir()

    publication._carry_forward(root / "dir" / "file", staged, root=root)

    assert staged.read_bytes() == b"bytes"
    assert staged.stat().st_ino != (outside / "file").stat().st_ino


def test_a_failure_to_open_the_image_is_recorded_as_the_open_stage(tmp_path, monkeypatch):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    def refuse(*_args: object, **_kwargs: object) -> None:
        error = "E_EXTRACT_IO_FAILED: injected open failure"
        raise extractor.ExtractError(error)

    monkeypatch.setattr(extract_command, "open_image", refuse)
    assert main(_extract_argv(cases_dir)) == 1

    assert list(_extract_details(cases_dir, "failed")["stages"]) == ["verify", "open"]


def test_a_dry_run_without_a_standing_record_says_not_verified(tmp_path, capsys):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--dry-run")) == 0

    preview = json.loads(capsys.readouterr().out)
    assert preview["integrity_status"] == "not_verified"
    assert preview["integrity_verified_at"] is None


def test_extracted_files_land_under_the_partition_directory(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2"
    assert sorted(p.name for p in (root / "evtx_dir").iterdir()) == ["Security.evtx", "System.evtx"]
    assert (root / "evtx_dir" / "Security.evtx").read_bytes() == b"security-events"
    assert (root / "registry_dir" / "SYSTEM").read_bytes() == b"SYSTEM-hive"


def test_per_user_paths_are_grouped_and_produce_user_map(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2"
    assert (root / "registry_dir" / "jdoe" / "NTUSER.DAT").read_bytes() == b"ntuser-jdoe"
    assert (root / "registry_dir" / "asmith" / "NTUSER.DAT").read_bytes() == b"ntuser-asmith"

    artifacts = _load_manifest(cases_dir)["hosts"][0]["artifacts"]
    registry = next(a for a in artifacts if a["type"] == "registry_dir")
    assert registry["metadata"]["user_map"] == [
        {"username": "asmith", "folder": "asmith"},
        {"username": "jdoe", "folder": "jdoe"},
    ]


def test_transaction_logs_land_in_the_same_directory_as_their_hive(tmp_path):
    """RECmd/AmcacheParser replay a dirty hive only from logs beside it (15.4節)."""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2"
    assert (root / "registry_dir" / "SYSTEM.LOG1").read_bytes() == b"SYSTEM-log1"
    assert (root / "registry_dir" / "SYSTEM.LOG2").read_bytes() == b"SYSTEM-log2"
    # A per-user hive keeps its logs in the user's own directory, next to the hive.
    assert (root / "registry_dir" / "jdoe" / "NTUSER.DAT.LOG1").read_bytes() == b"ntuser-jdoe-log1"
    assert (root / "amcache_dir" / "Amcache.hve.LOG1").read_bytes() == b"amcache-log1"


def test_a_hive_extracted_without_its_transaction_logs_is_reported(tmp_path):
    """Silence would leave the operator unable to tell a replayed hive from a stale one."""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"
    extract_manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    volume = next(v for v in extract_manifest["volumes"] if v["volume"]["partition_key"] == "p2")

    assert "W_EXTRACT_TARGET_MISSING: p2 /Windows/System32/config/SOFTWARE.LOG1" in volume["warnings"]
    assert "W_EXTRACT_TARGET_MISSING: p2 /Windows/System32/config/SYSTEM.LOG1" not in volume["warnings"]


def test_same_named_files_in_both_jumplist_folders_that_are_not_jump_lists_are_left_alone(tmp_path: Path) -> None:
    """dfc-windows: both folders hold a real file named ``$I30``; they must not collide, and are not Jump Lists (ADR-0049)."""
    recent = "Users/jdoe/AppData/Roaming/Microsoft/Windows/Recent"
    files = {
        **WINDOWS_VOLUME_FILES,
        f"{recent}/AutomaticDestinations/$I30": b"index-a",
        f"{recent}/CustomDestinations/$I30": b"index-c",
        f"{recent}/CustomDestinations/F18460~1.CUS": b"",
    }
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image(build_tar_filesystem(files)))
    assert main(_extract_argv(cases_dir)) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2"
    assert sorted(path.name for path in (root / "jumplist_dir" / "jdoe").iterdir()) == ["1b4dd67f29cb1962.automaticDestinations-ms"]


def test_amcache_databases_and_their_sidecars_land_beside_the_hive(tmp_path: Path) -> None:
    """AMD-001: Windows 11 26H1's Inventory*.db, any other *.db, and their -wal and -journal go where AmcacheParser reads them (3.1.5節)."""
    programs = "Windows/AppCompat/Programs"
    databases = {
        f"{programs}/Inventory.db": b"inventory",
        f"{programs}/Inventory.db-wal": b"inventory-wal",
        f"{programs}/Inventory.db-journal": b"inventory-journal",
        f"{programs}/Mare.db": b"mare",
        f"{programs}/Mare.db-wal": b"mare-wal",
    }
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image(build_tar_filesystem({**WINDOWS_VOLUME_FILES, **databases})))
    assert main(_extract_argv(cases_dir)) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2" / "amcache_dir"
    assert sorted(path.name for path in root.iterdir()) == [
        "Amcache.hve",
        "Amcache.hve.LOG1",
        "Amcache.hve.LOG2",
        "Inventory.db",
        "Inventory.db-journal",
        "Inventory.db-wal",
        "Mare.db",
        "Mare.db-wal",
    ]
    assert (root / "Inventory.db").read_bytes() == b"inventory"
    volume = next(
        v for v in json.loads((root.parent.parent / MANIFEST_FILENAME).read_text(encoding="utf-8"))["volumes"] if v["volume"]["partition_key"] == "p2"
    )
    assert not [warning for warning in volume["warnings"] if "Programs/*.db" in warning]


def test_a_host_without_amcache_databases_extracts_the_hive_and_logs_and_succeeds(tmp_path: Path) -> None:
    """AMD-002: before 26H1 there is no database. The three patterns are `optional_paths`, so
    their absence is the normal case and records no W_EXTRACT_TARGET_MISSING; extraction succeeds."""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"
    assert sorted(path.name for path in (root / "p2" / "amcache_dir").iterdir()) == ["Amcache.hve", "Amcache.hve.LOG1", "Amcache.hve.LOG2"]
    volume = next(v for v in json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))["volumes"] if v["volume"]["partition_key"] == "p2")
    assert [warning for warning in volume["warnings"] if "Programs/*.db" in warning] == []
    assert "amcache_dir-001" in _derived_artifact_ids(cases_dir)


def test_the_default_profile_stays_silent_about_targets_a_version_lacks(tmp_path: Path) -> None:
    """OPT-006: INFO2, RecentFileCache.bcf, LogFiles/Sum and the Amcache databases are optional,
    so a client Windows without them warns only about the paths that should exist."""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"
    volume = next(v for v in json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))["volumes"] if v["volume"]["partition_key"] == "p2")
    optional = ["INFO2", "RecentFileCache.bcf", "LogFiles/Sum", "Programs/*.db"]
    assert [warning for warning in volume["warnings"] if any(name in warning for name in optional)] == []
    # The synthetic volume is a tar filesystem, so the journal is warned about as unreadable rather than missing.
    assert any("$Extend/$UsnJrnl:$J" in warning for warning in volume["warnings"])
    assert "W_EXTRACT_TARGET_MISSING: p2 /Windows/System32/config/SOFTWARE.LOG1" in volume["warnings"]


def test_lnk_and_jumplist_files_are_separate_user_mapped_artifacts(tmp_path: Path) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2"
    assert (root / "lnk_dir" / "Users/jdoe/AppData/Roaming/Microsoft/Windows/Recent/report.lnk").read_bytes() == b"lnk-report"
    assert not list((root / "lnk_dir").rglob("*Destinations-ms"))
    assert (root / "jumplist_dir" / "jdoe" / "1b4dd67f29cb1962.automaticDestinations-ms").read_bytes() == b"auto-jumplist"
    assert (root / "jumplist_dir" / "asmith" / "5f7b5f1e01b83767.customDestinations-ms").read_bytes() == b"custom-jumplist"

    artifacts = _load_manifest(cases_dir)["hosts"][0]["artifacts"]
    jumplist = next(artifact for artifact in artifacts if artifact["type"] == "jumplist_dir")
    assert jumplist["metadata"]["user_map"] == [
        {"username": "asmith", "folder": "asmith"},
        {"username": "jdoe", "folder": "jdoe"},
    ]


def test_manifest_records_every_volume_including_skipped_ones(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    manifest_path = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["source_artifact_id"] == "disk_image-001"
    assert manifest["materialized"] is True
    assert [v["volume"]["partition_key"] for v in manifest["volumes"]] == ["p0", "p1", "p2", "p3"]

    skipped = [v for v in manifest["volumes"] if v["volume"]["partition_key"] != "p2"]
    assert all(v["derived_artifacts"] == [] for v in skipped)
    assert all(any("W_EXTRACT_UNSUPPORTED_FS" in w for w in v["warnings"]) for v in skipped)

    data_volume = next(v for v in manifest["volumes"] if v["volume"]["partition_key"] == "p2")
    assert data_volume["profile_name"] == "windows-default"
    evtx = next(a for a in data_volume["derived_artifacts"] if a["type"] == "evtx_dir")
    assert len(evtx["files"]) == 2
    assert all(f["sha256"] for f in evtx["files"])
    assert {f["source_path"] for f in evtx["files"]} == {
        "/Windows/System32/winevt/Logs/Security.evtx",
        "/Windows/System32/winevt/Logs/System.evtx",
    }


def test_volume_image_without_partition_table_extracts_from_p0(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_volume_image())

    assert main(_extract_argv(cases_dir)) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p0"
    assert (root / "evtx_dir" / "Security.evtx").read_bytes() == b"security-events"

    artifacts = _load_manifest(cases_dir)["hosts"][0]["artifacts"]
    evtx = next(a for a in artifacts if a["type"] == "evtx_dir")
    assert evtx["metadata"]["derived_from"]["partition_key"] == "p0"
    assert evtx["metadata"]["partition"]["index"] == 0
    assert evtx["metadata"]["partition"]["start_sector"] == 0


def test_partition_option_restricts_extraction(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    assert main(_extract_argv(cases_dir, "--partition", "p0")) == 0

    artifacts = _load_manifest(cases_dir)["hosts"][0]["artifacts"]
    assert [a["type"] for a in artifacts] == ["disk_image"]


def test_dry_run_writes_nothing_and_reports_the_plan(tmp_path, capsys):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    capsys.readouterr()  # drop case setup output

    assert main(_extract_argv(cases_dir, "--dry-run")) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "dry-run"
    assert payload["action"] == "extract"
    assert [v["partition_key"] for v in payload["volumes"]] == ["p0", "p1", "p2", "p3"]
    assert payload["impact"]["would_create_count"] >= 4
    assert payload["path_length"]["longest"] > 0
    assert payload["requires_confirm"] is False
    assert "matched_paths" not in payload["impact"]
    assert {"mount_hint", "snapshot", "encrypted", "unlocked"} <= payload["volumes"][0].keys()

    assert not (cases_dir / CASE_ID / HOST_ID / "extracted").exists()
    assert [a["type"] for a in _load_manifest(cases_dir)["hosts"][0]["artifacts"]] == ["disk_image"]


def test_dry_run_reports_long_path_without_rejecting_it(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    capsys.readouterr()

    def projected_long_path(_plan: object, _root: Path, *, enforce: bool = True) -> tuple[int, list[str]]:
        assert enforce is False
        return 261, []

    monkeypatch.setattr(extract_command, "check_path_lengths", projected_long_path)

    assert main(_extract_argv(cases_dir, "--dry-run")) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["path_length"]["exceeds_max_path"] is True


def test_dry_run_previews_distinct_artifact_ids(tmp_path, capsys):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    capsys.readouterr()  # drop case setup output
    assert main(_extract_argv(cases_dir, "--dry-run")) == 0

    payload = json.loads(capsys.readouterr().out)
    planned_ids = [a["artifact_id"] for a in payload["impact"]["artifacts"]]
    assert len(planned_ids) == len(set(planned_ids))


def test_adhoc_extract_preserves_source_path_and_defaults_to_file_collection(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    assert main(_extract_argv(cases_dir, "--path", "/Windows/System32/config/SYSTEM", "--partition", "p2")) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2" / "file_collection"
    extracted = root / "Windows" / "System32" / "config" / "SYSTEM"
    assert extracted.read_bytes() == b"SYSTEM-hive"

    artifact = next(a for a in _load_manifest(cases_dir)["hosts"][0]["artifacts"] if a["type"] == "file_collection")
    assert Path(artifact["path"]).parts[-2:] == ("p2", "file_collection")

    manifest_path = root.parents[1] / MANIFEST_FILENAME
    extract_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert extract_manifest["profiles"] == []
    assert extract_manifest["volumes"][0]["adhoc_patterns"] == ["/Windows/System32/config/SYSTEM"]
    derived = extract_manifest["volumes"][0]["derived_artifacts"][0]
    assert derived["files"][0]["origin"] == "adhoc"
    assert derived["files"][0]["relative_path"] == "Windows/System32/config/SYSTEM"


def test_adhoc_extract_can_create_a_runnable_artifact_type(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    assert (
        main(
            _extract_argv(
                cases_dir,
                "--path",
                "/Windows/System32/winevt/Logs/*.evtx",
                "--as-artifact-type",
                "evtx_dir",
                "--partition",
                "p2",
            ),
        )
        == 0
    )

    artifacts = _load_manifest(cases_dir)["hosts"][0]["artifacts"]
    assert any(artifact["type"] == "evtx_dir" for artifact in artifacts)


def test_adhoc_dry_run_reports_matches_without_writing(tmp_path, capsys):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--path", "/Windows/System32/config/*", "--partition", "p2", "--dry-run")) == 0

    payload = json.loads(capsys.readouterr().out)
    # SYSTEM, SOFTWARE, SAM and the two transaction logs SYSTEM carries.
    assert payload["impact"]["file_count"] == 5
    assert payload["impact"]["artifacts"][0]["type"] == "file_collection"
    assert len(payload["impact"]["matched_paths"]) == 5
    assert not (cases_dir / CASE_ID / HOST_ID / "extracted").exists()


def test_adhoc_dry_run_without_a_partition_warns_once_for_the_path_no_volume_has(tmp_path, capsys):
    """G7F-003: the preview carries the one volume-less warning, and the path a volume has is not warned about."""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--path", "/Windows/System32/config/SYSTEM", "--path", "/Windows/gone.exe", "--dry-run")) == 0

    payload = json.loads(capsys.readouterr().out)
    assert [w for w in payload["warnings"] if "W_EXTRACT_TARGET_MISSING" in w] == ["W_EXTRACT_TARGET_MISSING: /Windows/gone.exe"]


def test_manifest_records_only_profiles_applied_to_a_volume(tmp_path: Path) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    shutil.copy(Path(PROFILES_DIR) / "windows-default.yaml", profiles_dir / "windows-default.yaml")
    (profiles_dir / "linux-unused.yaml").write_text(
        "\n".join(
            [
                'schema_version: "1.0"',
                "name: linux-unused",
                "os: linux",
                "detect:",
                "  require_paths: [/etc/fstab]",
                "targets:",
                "  - artifact_type: bodyfile",
                "    generate: filesystem_timeline",
            ],
        ),
        encoding="utf-8",
    )
    argv = _extract_argv(cases_dir)
    argv[argv.index(PROFILES_DIR)] = str(profiles_dir)

    assert main(argv) == 0

    manifest_path = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME
    assert [profile["name"] for profile in json.loads(manifest_path.read_text(encoding="utf-8"))["profiles"]] == ["windows-default"]


def test_adding_an_unapplied_profile_does_not_break_noop(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    shutil.copy(Path(PROFILES_DIR) / "windows-default.yaml", profiles_dir / "windows-default.yaml")
    argv = _extract_argv(cases_dir)
    argv[argv.index(PROFILES_DIR)] = str(profiles_dir)
    assert main(argv) == 0
    capsys.readouterr()
    (profiles_dir / "linux-unused.yaml").write_text(
        "\n".join(
            [
                'schema_version: "1.0"',
                "name: linux-unused",
                "os: linux",
                "detect:",
                "  require_paths: [/etc/fstab]",
                "targets:",
                "  - artifact_type: bodyfile",
                "    generate: filesystem_timeline",
            ],
        ),
        encoding="utf-8",
    )

    assert main(argv) == 0
    assert "already up to date" in capsys.readouterr().out


def test_adhoc_extract_requires_volume_rooted_paths(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    assert main(_extract_argv(cases_dir, "--path", "Windows/System32/config/SYSTEM")) == 1


def test_as_artifact_type_requires_path(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    assert main(_extract_argv(cases_dir, "--as-artifact-type", "evtx_dir")) == 1


def test_profile_and_adhoc_outputs_survive_each_others_reruns(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2"

    assert main(_extract_argv(cases_dir)) == 0
    assert main(_extract_argv(cases_dir, "--path", "/Windows/System32/config/SYSTEM", "--partition", "p2")) == 0
    assert (root / "evtx_dir" / "Security.evtx").exists()
    assert (root / "file_collection" / "Windows" / "System32" / "config" / "SYSTEM").exists()

    assert main(_extract_argv(cases_dir, "--force", "--confirm")) == 0
    assert (root / "evtx_dir" / "Security.evtx").exists()
    assert (root / "file_collection" / "Windows" / "System32" / "config" / "SYSTEM").exists()

    extract_manifest = json.loads((root.parent / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    origins = {item["origin"] for volume in extract_manifest["volumes"] for derived in volume["derived_artifacts"] for item in derived["files"]}
    assert origins == {"profile", "adhoc"}


def test_matching_re_extraction_is_a_noop(tmp_path, capsys):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    manifest_path = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME
    before = manifest_path.read_bytes()
    capsys.readouterr()

    assert main(_extract_argv(cases_dir)) == 0

    assert "already up to date" in capsys.readouterr().out
    assert manifest_path.read_bytes() == before


def test_re_extraction_reuses_artifact_ids(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    first = {a["type"]: a["artifact_id"] for a in _load_manifest(cases_dir)["hosts"][0]["artifacts"]}

    assert main(_extract_argv(cases_dir)) == 0
    second = {a["type"]: a["artifact_id"] for a in _load_manifest(cases_dir)["hosts"][0]["artifacts"]}

    assert first == second


def _published_extract_state(cases_dir: Path) -> tuple[Path, bytes, bytes]:
    case_dir = cases_dir / CASE_ID
    root = case_dir / HOST_ID / "extracted" / "disk_image-001"
    return root, (root / MANIFEST_FILENAME).read_bytes(), (case_dir / "case.yaml").read_bytes()


def _assert_failed_publication_was_rolled_back(
    cases_dir: Path,
    root: Path,
    old_extract_manifest: bytes,
    old_case_manifest: bytes,
) -> None:
    assert (root / MANIFEST_FILENAME).read_bytes() == old_extract_manifest
    assert (cases_dir / CASE_ID / "case.yaml").read_bytes() == old_case_manifest
    assert not list(root.parent.glob(f".{root.name}.*.staging"))
    assert not list(root.parent.glob(f".{root.name}.*.backup"))


def test_manifest_save_failure_preserves_previous_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    root, old_extract_manifest, old_case_manifest = _published_extract_state(cases_dir)

    def fail_manifest_save(*_args: object, **_kwargs: object) -> None:
        error = "injected manifest save failure"
        raise RuntimeError(error)

    monkeypatch.setattr(extract_command.ExtractManifest, "save", fail_manifest_save)

    assert main(_extract_argv(cases_dir, "--force", "--confirm")) == 1
    _assert_failed_publication_was_rolled_back(cases_dir, root, old_extract_manifest, old_case_manifest)


def test_staging_rename_failure_restores_previous_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    root, old_extract_manifest, old_case_manifest = _published_extract_state(cases_dir)
    real_replace = publication.replace_with_retry

    def fail_staging_publish(source: Path, destination: Path) -> None:
        if source.name.endswith(".staging"):
            error = "injected staging rename failure"
            raise RuntimeError(error)
        real_replace(source, destination)

    monkeypatch.setattr(publication, "replace_with_retry", fail_staging_publish)

    assert main(_extract_argv(cases_dir, "--force", "--confirm")) == 1
    _assert_failed_publication_was_rolled_back(cases_dir, root, old_extract_manifest, old_case_manifest)


def test_case_save_failure_restores_previous_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    root, old_extract_manifest, old_case_manifest = _published_extract_state(cases_dir)

    def fail_case_save(*_args: object, **_kwargs: object) -> None:
        error = "injected case save failure"
        raise RuntimeError(error)

    monkeypatch.setattr(case_module, "save_case_manifest", fail_case_save)

    assert main(_extract_argv(cases_dir, "--force", "--confirm")) == 1
    _assert_failed_publication_was_rolled_back(cases_dir, root, old_extract_manifest, old_case_manifest)


def test_next_extract_restores_backup_only_and_removes_staging(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    root, old_extract_manifest, _ = _published_extract_state(cases_dir)
    backup_root = root.with_name(f".{root.name}.interrupted.backup")
    staging_root = root.with_name(f".{root.name}.interrupted.staging")
    root.replace(backup_root)
    staging_root.mkdir()
    (staging_root / "partial.bin").write_bytes(b"partial")
    capsys.readouterr()

    assert main(_extract_argv(cases_dir)) == 0

    assert "already up to date" in capsys.readouterr().out
    assert (root / MANIFEST_FILENAME).read_bytes() == old_extract_manifest
    assert not backup_root.exists()
    assert not staging_root.exists()


def test_next_extract_finalizes_valid_published_root_and_removes_backup(tmp_path: Path) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    root, _, _ = _published_extract_state(cases_dir)
    backup_root = root.with_name(f".{root.name}.interrupted.backup")
    shutil.copytree(root, backup_root)

    assert main(_extract_argv(cases_dir)) == 0

    assert root.exists()
    assert not backup_root.exists()


def test_next_extract_restores_backup_when_published_root_is_corrupt(tmp_path: Path) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    root, old_extract_manifest, _ = _published_extract_state(cases_dir)
    backup_root = root.with_name(f".{root.name}.interrupted.backup")
    root.replace(backup_root)
    shutil.copytree(backup_root, root)
    (root / "p2" / "evtx_dir" / "Security.evtx").write_bytes(b"corrupt")

    assert main(_extract_argv(cases_dir)) == 1

    assert (root / MANIFEST_FILENAME).read_bytes() == old_extract_manifest
    assert (root / "p2" / "evtx_dir" / "Security.evtx").read_bytes() == b"security-events"
    assert not backup_root.exists()


def test_noop_repairs_missing_derived_definitions_from_extract_manifest(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    expected_ids = _derived_artifact_ids(cases_dir)
    case_path = cases_dir / CASE_ID / "case.yaml"
    case_data = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    case_data["hosts"][0]["artifacts"] = [artifact for artifact in case_data["hosts"][0]["artifacts"] if artifact["artifact_id"] == "disk_image-001"]
    case_path.write_text(yaml.safe_dump(case_data, sort_keys=False), encoding="utf-8")
    capsys.readouterr()

    assert main(_extract_argv(cases_dir)) == 0

    assert "already up to date" in capsys.readouterr().out
    assert _derived_artifact_ids(cases_dir) == expected_ids


def test_force_without_confirm_is_rejected(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    assert main(_extract_argv(cases_dir, "--force")) == 1


def test_extract_rejects_non_disk_image_artifact(tmp_path):
    cases_dir, image_path = _prepare_case(tmp_path, build_disk_image())
    other = tmp_path / "evidence" / "mem.raw"
    other.write_bytes(b"memory")
    assert (
        main(
            [
                "add-artifact",
                "--case-id",
                CASE_ID,
                "--cases-dir",
                str(cases_dir),
                "--host-id",
                HOST_ID,
                "--type",
                "memory_dir",
                "--path",
                str(other),
            ],
        )
        == 0
    )
    _ = image_path

    argv = _extract_argv(cases_dir)
    argv[argv.index("disk_image-001")] = "memory_dir-001"
    assert main(argv) == 1


def test_extract_rejects_unknown_host(tmp_path):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    argv = _extract_argv(cases_dir)
    argv[argv.index(HOST_ID)] = "no-such-host"
    assert main(argv) == 1


@pytest.mark.parametrize("missing", ["--case-id", "--host-id", "--artifact-id"])
def test_required_options_are_enforced(missing):
    argv = ["extract", "--case-id", CASE_ID, "--host-id", HOST_ID, "--artifact-id", "disk_image-001"]
    index = argv.index(missing)
    del argv[index : index + 2]
    with pytest.raises(SystemExit):
        main(argv)


def test_extract_records_an_artifact_extract_entry(tmp_path):
    """9章: extractもケース状態を変える操作として operations_log に残す。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    assert main(_extract_argv(cases_dir)) == 0

    with sqlite3.connect(cases_dir / CASE_ID / "operations_log.sqlite") as conn:
        row = conn.execute(
            "SELECT result_status, host_id, artifact_id, actor_origin, details FROM operation_entries WHERE event_type = 'artifact_extract'",
        ).fetchone()
    assert row[:4] == ("success", HOST_ID, "disk_image-001", "cli")
    details = json.loads(row[4])
    assert details["created_count"] >= 1
    assert any(warning.startswith("W_EXTRACT_UNSUPPORTED_FS") for warning in details["warnings"])


def test_extract_does_not_register_artifact_when_every_file_read_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    def fail_read(*_args: object, **_kwargs: object) -> io.BytesIO:
        error = "injected read failure"
        raise OSError(error)

    monkeypatch.setattr(ImageSource, "open_file", fail_read)

    assert main(_extract_argv(cases_dir)) == 0
    assert [artifact["type"] for artifact in _load_manifest(cases_dir)["hosts"][0]["artifacts"]] == ["disk_image"]
    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"
    extract_manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert all(not volume["derived_artifacts"] for volume in extract_manifest["volumes"])
    assert any(warning.startswith("W_EXTRACT_PARTIAL_READ") for warning in extract_manifest["warnings"])


def test_background_dry_run_is_rejected_before_launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    def unexpected_launch(*_args: object, **_kwargs: object) -> None:
        pytest.fail("background worker must not be launched")

    patch_subprocess(monkeypatch, background, "Popen", unexpected_launch)
    assert main(_extract_argv(cases_dir, "--background", "--dry-run")) == 1


def test_force_reextract_hash_mismatch_preserves_previous_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    root, old_extract_manifest, old_case_manifest = _published_extract_state(cases_dir)
    real_open_file = ImageSource.open_file

    def changed_read(image: object, volume: object, path: str, *, stream: str | None = None):
        if path.endswith("Security.evtx"):
            return io.BytesIO(b"changed-security-events")
        return real_open_file(image, volume, path, stream=stream)

    monkeypatch.setattr(ImageSource, "open_file", changed_read)

    assert main(_extract_argv(cases_dir, "--force", "--confirm")) == 1
    _assert_failed_publication_was_rolled_back(cases_dir, root, old_extract_manifest, old_case_manifest)


def test_extract_aborts_with_e_disk_full_when_the_destination_is_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """15.5節「抽出先の書込失敗」/DSK-013: 満杯の抽出先は警告ではなくE_DISK_FULLで中断し、前回公開物を守る。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    root, old_extract_manifest, old_case_manifest = _published_extract_state(cases_dir)

    enospc = OSError(errno.ENOSPC, "no space left on device")

    class _FullDiskFile:
        def write(self, _chunk: bytes) -> int:
            raise enospc

        def close(self) -> None:
            return None

    real_open = Path.open

    def failing_open(self: Path, mode: str = "r", *args: object, **kwargs: object) -> object:
        if mode == "wb" and "extracted" in self.parts:
            return _FullDiskFile()
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", failing_open)

    assert main(_extract_argv(cases_dir, "--force", "--confirm")) == 1

    assert "ERROR: E_DISK_FULL" in capsys.readouterr().err
    _assert_failed_publication_was_rolled_back(cases_dir, root, old_extract_manifest, old_case_manifest)
    assert "W_EXTRACT_PARTIAL_READ" not in (root / MANIFEST_FILENAME).read_bytes().decode("utf-8")


def _delete_disk_image_argv(cases_dir: Path, *extra: str) -> list[str]:
    return [
        "delete-artifact",
        "--case-id",
        CASE_ID,
        "--cases-dir",
        str(cases_dir),
        "--host-id",
        HOST_ID,
        "--artifact-id",
        "disk_image-001",
        *extra,
    ]


def _derived_artifact_ids(cases_dir: Path) -> list[str]:
    artifacts = _load_manifest(cases_dir)["hosts"][0]["artifacts"]
    return [a["artifact_id"] for a in artifacts if a["artifact_id"] != "disk_image-001"]


def test_deleting_the_source_disk_image_deletes_the_extracted_store(tmp_path):
    """15.9節: extracted/ は抽出元に従属するため、マニフェストごと実削除する。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    assert _derived_artifact_ids(cases_dir)

    extracted_dir = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"
    assert (extracted_dir / MANIFEST_FILENAME).exists()

    assert main(_delete_disk_image_argv(cases_dir, "--confirm")) == 0

    assert not extracted_dir.exists()
    assert not (cases_dir / CASE_ID / ".archived").exists()


def test_deleting_the_source_disk_image_drops_its_derived_definitions(tmp_path):
    """4.8節: 再生成不能になる派生アーティファクトの定義も削除し、case.yamlを読める状態に保つ。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    derived_ids = _derived_artifact_ids(cases_dir)
    assert derived_ids

    assert main(_delete_disk_image_argv(cases_dir, "--confirm")) == 0

    assert _load_manifest(cases_dir)["hosts"][0]["artifacts"] == []
    # 実体のないパスを指す定義が残っていると load 自体が E_INPUT_NOT_FOUND で落ちる
    assert load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir).hosts[0].artifacts == []

    with sqlite3.connect(cases_dir / CASE_ID / "operations_log.sqlite") as conn:
        details = conn.execute("SELECT details FROM operation_entries WHERE event_type = 'artifact_delete'").fetchone()[0]
    assert json.loads(details)["irreproducible_artifact_ids"] == derived_ids


def test_dry_run_delete_of_a_disk_image_lists_irreproducible_artifacts(tmp_path, capsys):
    """4.8節: dry-runのimpactで、再生成不能になる派生アーティファクトを提示する。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    derived_ids = _derived_artifact_ids(cases_dir)
    capsys.readouterr()

    assert main(_delete_disk_image_argv(cases_dir, "--dry-run")) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["impact"]["would_delete_count"] == 1
    assert payload["impact"]["irreproducible_artifact_ids"] == derived_ids
    # dry-run は実データを変更しない
    assert (cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME).exists()


def test_deleting_the_host_deletes_the_extracted_store_with_it(tmp_path):
    """4.5節-1: extracted/ はホストディレクトリ配下にあり、ホスト削除で一緒に消える。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    assert (cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME).exists()

    rc = main(["delete-host", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--confirm"])
    assert rc == 0

    assert not (cases_dir / CASE_ID / HOST_ID).exists()
    assert not (cases_dir / CASE_ID / ".archived").exists()

    with sqlite3.connect(cases_dir / CASE_ID / "operations_log.sqlite") as conn:
        row = conn.execute("SELECT result_status FROM operation_entries WHERE event_type = 'host_delete'").fetchone()
    assert row[0] == "success"


def _replace_disk_image_argv(cases_dir: Path, new_image: Path, *extra: str) -> list[str]:
    return [
        "replace-artifact",
        "--case-id",
        CASE_ID,
        "--cases-dir",
        str(cases_dir),
        "--host-id",
        HOST_ID,
        "--artifact-id",
        "disk_image-001",
        "--path",
        str(new_image),
        *extra,
    ]


def test_replacing_the_source_disk_image_deletes_the_extracted_store(tmp_path):
    """15.9節: extracted/ は旧イメージ由来の解析入力であり、新イメージには対応しない。"""
    cases_dir, image_path = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    derived_ids = _derived_artifact_ids(cases_dir)
    assert derived_ids

    new_image = tmp_path / "evidence" / "disk-corrected.raw"
    new_image.write_bytes(build_disk_image())

    assert main(_replace_disk_image_argv(cases_dir, new_image, "--confirm")) == 0

    assert not (cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001").exists()
    # 実体のないパスを指す派生定義が残っていると case.yaml の load 自体が落ちる
    remaining = load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir).hosts[0].artifacts
    assert [a.artifact_id for a in remaining] == ["disk_image-001"]
    assert remaining[0].path == new_image

    with sqlite3.connect(cases_dir / CASE_ID / "operations_log.sqlite") as conn:
        details = conn.execute("SELECT details FROM operation_entries WHERE event_type = 'artifact_replace'").fetchone()[0]
    assert json.loads(details)["irreproducible_artifact_ids"] == derived_ids


def test_dry_run_replace_of_a_disk_image_lists_irreproducible_artifacts(tmp_path, capsys):
    """4.8節: 差し替えでも再現不能化する派生アーティファクトを事前に提示する。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    derived_ids = _derived_artifact_ids(cases_dir)

    new_image = tmp_path / "evidence" / "disk-corrected.raw"
    new_image.write_bytes(build_disk_image())
    capsys.readouterr()

    assert main(_replace_disk_image_argv(cases_dir, new_image, "--dry-run")) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["impact"]["irreproducible_artifact_ids"] == derived_ids
    # dry-run は実データを変更しない
    assert (cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME).exists()
    assert _derived_artifact_ids(cases_dir) == derived_ids


# ---------------------------------------------------------------------------
# Regressions found by review of the extract subcommand
# ---------------------------------------------------------------------------


def test_partition_scoped_extract_preserves_other_partitions(tmp_path: Path) -> None:
    """15.10節: --partition は対象ボリュームの選択であって、他ボリュームの破棄ではない。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"
    before_ids = _derived_artifact_ids(cases_dir)
    assert (root / "p2" / "evtx_dir" / "Security.evtx").exists()

    # p0 is the EFI partition and produces nothing; the p2 output must survive it.
    assert main(_extract_argv(cases_dir, "--partition", "p0")) == 0

    assert (root / "p2" / "evtx_dir" / "Security.evtx").exists()
    assert _derived_artifact_ids(cases_dir) == before_ids
    extract_manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    p2 = next(volume for volume in extract_manifest["volumes"] if volume["volume"]["partition_key"] == "p2")
    assert {derived["artifact_id"] for derived in p2["derived_artifacts"]} == set(before_ids)
    assert all(derived["files"] for derived in p2["derived_artifacts"])

    # The surviving definitions must still load, i.e. their recorded hashes still match.
    load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir, verify_hashes=True)


def test_backup_rename_failure_preserves_previous_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """15節「旧結果を削除してから新結果を置く順序は禁止する」: backup退避前にrootを消さない。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    root, old_extract_manifest, old_case_manifest = _published_extract_state(cases_dir)
    real_replace = publication.replace_with_retry

    def fail_backup_rename(source: Path, destination: Path) -> None:
        # The exact failure replace_with_retry exists to survive: a handle held on
        # the published tree while it is renamed aside.
        if destination.name.endswith(".backup"):
            error = "injected backup rename failure"
            raise PermissionError(error)
        real_replace(source, destination)

    monkeypatch.setattr(publication, "replace_with_retry", fail_backup_rename)

    assert main(_extract_argv(cases_dir, "--force", "--confirm")) == 1
    _assert_failed_publication_was_rolled_back(cases_dir, root, old_extract_manifest, old_case_manifest)
    assert (root / "p2" / "evtx_dir" / "Security.evtx").exists()


def test_publish_io_failure_is_recorded_in_the_operation_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """公開がOSErrorで失敗しても、破壊的操作を試みた記録は監査証跡に残す。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    real_replace = publication.replace_with_retry

    def fail_backup_rename(source: Path, destination: Path) -> None:
        if destination.name.endswith(".backup"):
            error = "injected backup rename failure"
            raise PermissionError(error)
        real_replace(source, destination)

    monkeypatch.setattr(publication, "replace_with_retry", fail_backup_rename)
    assert main(_extract_argv(cases_dir, "--force", "--confirm")) == 1

    with sqlite3.connect(cases_dir / CASE_ID / "operations_log.sqlite") as conn:
        rows = conn.execute(
            "SELECT result_status, error_code FROM operation_entries WHERE event_type = 'artifact_extract'",
        ).fetchall()
    assert ("failed", "E_EXTRACT_IO_FAILED") in rows


def test_a_probe_io_failure_ends_the_command_with_a_recorded_error_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """計画時の探索I/O失敗も、規定のエラーコードを持つ制御された終了にする。

    出力名の同一性判定は出力先へ実際に書いて確かめる。15.4節を参照。その書き込みが失敗したとき
    生の`OSError`が漏れると、`_extract_error_code()`は`E_`で始まらないtextから何も取り出せず
    操作ログの`error_code`が空になり、CLIのtop levelも`OSError`を扱わないため未処理例外になる。
    監査ログから失敗の種別を機械判定できる状態を保つ。
    """
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    real_mkdtemp = tempfile.mkdtemp

    def _refuse_probe_root(*args: object, **kwargs: object):
        if str(kwargs.get("prefix", "")).startswith(".extract-plan-"):
            raise PermissionError(errno.EACCES, "denied")
        return real_mkdtemp(*args, **kwargs)

    monkeypatch.setattr(extractor.tempfile, "mkdtemp", _refuse_probe_root)

    assert main(_extract_argv(cases_dir)) == 1

    with sqlite3.connect(cases_dir / CASE_ID / "operations_log.sqlite") as conn:
        rows = conn.execute(
            "SELECT result_status, error_code FROM operation_entries WHERE event_type = 'artifact_extract'",
        ).fetchall()
    assert ("failed", "E_EXTRACT_IO_FAILED") in rows


def _refuse_to_remove_the_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold the probe directory permanently, at the calls ``shutil.rmtree`` makes.

    A file inside it and the directory itself are both refused, so the removal fails
    whether or not the plan got as far as reserving an output name.
    """
    real_unlink = os.unlink
    real_rmdir = os.rmdir

    def _under_the_probe(path: object) -> bool:
        return any(part.startswith(".extract-plan-") for part in Path(str(path)).parts)

    def _refuse_unlink(path, *args: object, **kwargs: object):
        if _under_the_probe(path):
            raise PermissionError(errno.EACCES, "denied")
        return real_unlink(path, *args, **kwargs)

    def _refuse_rmdir(path, *args: object, **kwargs: object):
        if _under_the_probe(path):
            raise PermissionError(errno.EACCES, "denied")
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(extractor, "_PROBE_REMOVE_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(os, "unlink", _refuse_unlink)
    monkeypatch.setattr(os, "rmdir", _refuse_rmdir)


def test_a_probe_left_behind_by_a_failed_plan_is_reported_without_replacing_the_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """15.4節「パス指定規約」: 後始末の失敗は元の失敗を置き換えず、しかし黙って消えてもならない。

    計画本体が失敗し、同時に探索ディレクトリの削除も恒久的に失敗する経路である。元の失敗の
    `error_code`は維持しなければならない。操作ログの分類はそこから決まる。14.2節を参照。一方で、
    残留した探索ディレクトリは証拠由来のsource pathを保持したまま出力先に残る。利用者と
    監査証跡の双方から追えなければ、除去も調査もできない。
    """
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    def _refuse_to_plan(*args: object, **kwargs: object):
        _ = (args, kwargs)
        msg = "E_EXTRACT_PROFILE_INVALID: injected planning failure"
        raise extractor.ExtractError(msg)

    monkeypatch.setattr(extractor, "select_profile", _refuse_to_plan)
    _refuse_to_remove_the_probe(monkeypatch)

    assert main(_extract_argv(cases_dir)) == 1

    stderr = capsys.readouterr().err
    # The failure the operator is told about is still the planning one, first.
    assert "ERROR: E_EXTRACT_PROFILE_INVALID: injected planning failure" in stderr
    assert "E_EXTRACT_IO_FAILED" in stderr
    assert ".extract-plan-" in stderr

    with sqlite3.connect(cases_dir / CASE_ID / "operations_log.sqlite") as conn:
        status, error_code, message = conn.execute(
            "SELECT result_status, error_code, message FROM operation_entries WHERE event_type = 'artifact_extract'",
        ).fetchone()
    # The operation keeps the classification of the failure that ended it.
    assert (status, error_code) == ("failed", "E_EXTRACT_PROFILE_INVALID")
    # And the audit trail can still lead an operator to what was left on the volume.
    assert "E_EXTRACT_IO_FAILED" in message
    assert ".extract-plan-" in message


def test_adhoc_type_matching_a_profile_type_shares_one_derived_artifact(tmp_path: Path) -> None:
    """15.4節: 出力先が同じなら派生アーティファクトは1件。artifact_idは重複させない。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    adhoc_argv = _extract_argv(
        cases_dir,
        "--path",
        "/Windows/System32/winevt/Logs/System.evtx",
        "--as-artifact-type",
        "evtx_dir",
        "--partition",
        "p2",
    )
    assert main(adhoc_argv) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"
    extract_manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    records = [derived for volume in extract_manifest["volumes"] for derived in volume["derived_artifacts"]]
    evtx_records = [derived for derived in records if derived["type"] == "evtx_dir"]
    assert len(evtx_records) == 1
    assert {item["origin"] for item in evtx_records[0]["files"]} == {"profile", "adhoc"}

    ids = [derived["artifact_id"] for derived in records]
    assert len(ids) == len(set(ids))

    # The state must not brick the next extract, which rebuilds the derived definitions.
    assert main(_extract_argv(cases_dir, "--force", "--confirm")) == 0


def test_removing_a_profile_target_drops_its_derived_definition(tmp_path: Path) -> None:
    """プロファイルから外れたターゲットの case.yaml 定義は、実体と一緒に消える。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    profiles_dir = tmp_path / "profiles"
    shutil.copytree(PROFILES_DIR, profiles_dir)
    profile_path = profiles_dir / "windows-default.yaml"

    argv = _extract_argv(cases_dir)
    argv[argv.index("--profiles-dir") + 1] = str(profiles_dir)
    assert main(argv) == 0
    assert "amcache_dir-001" in _derived_artifact_ids(cases_dir)

    profile = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    profile["targets"] = [target for target in profile["targets"] if target["artifact_type"] != "amcache_dir"]
    profile_path.write_text(yaml.safe_dump(profile, sort_keys=False), encoding="utf-8")

    assert main(argv) == 0

    assert "amcache_dir-001" not in _derived_artifact_ids(cases_dir)
    # A stale entry is exactly what a verifying load would reject.
    load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir, verify_hashes=True)


def test_plain_rerun_keeps_a_manually_corrected_user_map(tmp_path: Path) -> None:
    """11章: user_map の手動補正が失われるのは --force のときだけ。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    corrected = [{"username": "REAL NAME", "folder": "jdoe"}]
    case_path = cases_dir / CASE_ID / "case.yaml"
    case_data = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    lnk = next(a for a in case_data["hosts"][0]["artifacts"] if a["artifact_id"] == "lnk_dir-001")
    lnk["metadata"]["user_map"] = corrected
    case_path.write_text(yaml.safe_dump(case_data, sort_keys=False), encoding="utf-8")

    assert main(_extract_argv(cases_dir)) == 0

    reloaded = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    lnk = next(a for a in reloaded["hosts"][0]["artifacts"] if a["artifact_id"] == "lnk_dir-001")
    assert lnk["metadata"]["user_map"] == corrected


def test_dry_run_previews_reused_artifact_ids_on_reextraction(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """11章: impact の artifact_id は実抽出と同じ規則で決める。再抽出では既存idを再利用する。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    assigned_ids = set(_derived_artifact_ids(cases_dir))
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--dry-run")) == 0

    payload = json.loads(capsys.readouterr().out)
    previewed_ids = {a["artifact_id"] for a in payload["impact"]["artifacts"]}
    assert previewed_ids
    assert previewed_ids <= assigned_ids


def test_path_length_is_measured_against_the_staging_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """15.5節: 実際に書き込むのはstagingなので、公開後のパスで測ると短く見積もる。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    measured: list[Path] = []
    real_check = extract_command.check_path_lengths

    def record_root(plan: object, root: Path, *, enforce: bool = True) -> tuple[int, list[str]]:
        measured.append(root)
        return real_check(plan, root, enforce=enforce)

    monkeypatch.setattr(extract_command, "check_path_lengths", record_root)
    assert main(_extract_argv(cases_dir)) == 0

    assert measured
    assert all(root.name.endswith(".staging") for root in measured)


def test_corrupt_extract_manifest_is_refused_with_a_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    manifest_path = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME
    manifest_path.write_text("{ not json", encoding="utf-8")
    capsys.readouterr()

    assert main(_extract_argv(cases_dir)) == 1
    assert "E_EXTRACT_IO_FAILED" in capsys.readouterr().err


def test_force_rebuilds_over_a_corrupt_extract_manifest(tmp_path: Path) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"
    (root / MANIFEST_FILENAME).write_text("{ not json", encoding="utf-8")

    assert main(_extract_argv(cases_dir, "--force", "--confirm")) == 0

    extract_manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert extract_manifest["source_artifact_id"] == "disk_image-001"
    assert (root / "p2" / "evtx_dir" / "Security.evtx").exists()


@pytest.mark.parametrize("artifact_type", ["disk_image", "memory_dir", "bodyfile", "derived_files"])
def test_as_artifact_type_rejects_types_extract_cannot_produce(tmp_path: Path, artifact_type: str) -> None:
    """11章: --as-artifact-type は extract が複写で生成できる型に限る。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    before = (cases_dir / CASE_ID / "case.yaml").read_bytes()

    argv = _extract_argv(cases_dir, "--path", "/Windows/System32/config/SYSTEM", "--as-artifact-type", artifact_type)
    assert main(argv) == 1

    assert (cases_dir / CASE_ID / "case.yaml").read_bytes() == before
    assert not (cases_dir / CASE_ID / HOST_ID / "extracted").exists()


def test_staging_does_not_copy_forward_what_the_run_regenerates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """再抽出のたびに旧出力を全バイト複製しない。上書き予定のファイルはコピー対象外とする。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0

    copied: list[str] = []
    real_copy = shutil.copy2

    def record_copy(source: object, destination: object, *args: object, **kwargs: object) -> object:
        copied.append(str(source))
        return real_copy(source, destination, *args, **kwargs)

    monkeypatch.setattr(publication.shutil, "copy2", record_copy)
    assert main(_extract_argv(cases_dir, "--force", "--confirm")) == 0

    # Every profile-origin file is regenerated from the image, so none of them should
    # have been duplicated into staging first.
    assert not any("evtx_dir" in path for path in copied)


def test_empty_artifact_directories_are_not_published(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """全ファイルの読み出しに失敗したアーティファクトの空ディレクトリは公開しない。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    def fail_read(*_args: object, **_kwargs: object) -> io.BytesIO:
        error = "injected read failure"
        raise OSError(error)

    monkeypatch.setattr(ImageSource, "open_file", fail_read)
    assert main(_extract_argv(cases_dir)) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"
    assert not (root / "p2" / "evtx_dir").exists()


def test_extract_refuses_a_source_image_changed_after_registration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """ADR-0002: 抽出元は open_image の直前に検証する。"""
    cases_dir, image_path = _prepare_case(tmp_path, build_disk_image())
    image_path.write_bytes(build_volume_image())
    capsys.readouterr()

    assert main(_extract_argv(cases_dir)) == 1
    assert "E_INPUT_HASH_MISMATCH" in capsys.readouterr().err


def test_dry_run_does_not_hash_the_source_image_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0247: a preview reads no content for output, so it neither hashes the image nor claims it did."""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    capsys.readouterr()

    def refuse(path: Path) -> str:
        pytest.fail(f"the image was hashed: {path}")

    monkeypatch.setattr(case_module, "_sha256_for_path", refuse)

    assert main(_extract_argv(cases_dir, "--dry-run")) == 0

    assert json.loads(capsys.readouterr().out)["integrity_status"] == "not_verified"


def test_dry_run_of_a_changed_image_previews_and_the_real_extraction_still_refuses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """ADR-0247: the preview is not a verdict on integrity; the extraction keeps ADR-0002's check."""
    cases_dir, image_path = _prepare_case(tmp_path, build_disk_image())
    image_path.write_bytes(build_volume_image())
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--dry-run")) == 0
    assert json.loads(capsys.readouterr().out)["integrity_status"] == "not_verified"
    assert main(_extract_argv(cases_dir)) == 1
    assert "E_INPUT_HASH_MISMATCH" in capsys.readouterr().err


def test_dry_run_of_a_missing_image_is_still_not_found(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, image_path = _prepare_case(tmp_path, build_disk_image())
    image_path.unlink()
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--dry-run")) == 1
    assert "E_INPUT_NOT_FOUND" in capsys.readouterr().err


def _adhoc_argv(cases_dir: Path, *extra: str) -> list[str]:
    return _extract_argv(cases_dir, "--path", "/Windows/System32/config/SYSTEM", "--partition", "p2", *extra)


def _read_extract_manifest(cases_dir: Path) -> dict:
    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"
    return json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))


def _adhoc_patterns(cases_dir: Path, partition_key: str = "p2") -> list[str]:
    """15.6節: adhoc_patterns[] はボリューム単位に記録される。"""
    volume = next(v for v in _read_extract_manifest(cases_dir)["volumes"] if v["volume"]["partition_key"] == partition_key)
    return volume["adhoc_patterns"]


def _origins_in(extract_manifest: dict) -> set[str]:
    return {item["origin"] for volume in extract_manifest["volumes"] for derived in volume["derived_artifacts"] for item in derived["files"]}


def test_drop_adhoc_withdraws_adhoc_records_definitions_and_files(tmp_path: Path) -> None:
    """15.9節: --drop-adhoc は origin=adhoc の記録・実体・case.yaml 定義をまとめて撤回する。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    assert main(_adhoc_argv(cases_dir)) == 0
    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2"
    assert (root / "file_collection" / "Windows" / "System32" / "config" / "SYSTEM").exists()

    assert main(_extract_argv(cases_dir, "--drop-adhoc", "--confirm")) == 0

    assert not (root / "file_collection").exists()
    assert "file_collection-001" not in _derived_artifact_ids(cases_dir)

    extract_manifest = _read_extract_manifest(cases_dir)
    assert _adhoc_patterns(cases_dir) == []
    assert _origins_in(extract_manifest) == {"profile"}
    # プロファイル由来は撤回対象ではない
    assert [record["name"] for record in extract_manifest["profiles"]] == ["windows-default"]
    assert (root / "evtx_dir" / "Security.evtx").exists()
    load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir, verify_hashes=True)


def test_drop_adhoc_keeps_a_derived_artifact_shared_with_a_profile(tmp_path: Path) -> None:
    """15.9節: プロファイル由来のファイルも持つ派生アーティファクトは、縮むだけで消えない。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    assert (
        main(
            _extract_argv(
                cases_dir,
                "--path",
                "/Windows/System32/winevt/Logs/System.evtx",
                "--as-artifact-type",
                "evtx_dir",
                "--partition",
                "p2",
            ),
        )
        == 0
    )

    assert main(_extract_argv(cases_dir, "--drop-adhoc", "--confirm")) == 0

    assert "evtx_dir-001" in _derived_artifact_ids(cases_dir)
    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2"
    assert (root / "evtx_dir" / "Security.evtx").exists()
    assert _origins_in(_read_extract_manifest(cases_dir)) == {"profile"}
    load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir, verify_hashes=True)


def test_drop_adhoc_requires_confirm(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_adhoc_argv(cases_dir)) == 0
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--drop-adhoc")) == 1

    assert "E_INPUT_CONFIRM_REQUIRED" in capsys.readouterr().err
    assert _origins_in(_read_extract_manifest(cases_dir)) == {"adhoc"}


def test_drop_adhoc_is_a_noop_without_adhoc_records(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """15.10節: 撤回対象が無ければ no-op とし、マニフェストを書き換えない。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    manifest_path = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME
    before = manifest_path.read_bytes()
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--drop-adhoc", "--confirm")) == 0

    assert "already up to date" in capsys.readouterr().out
    assert manifest_path.read_bytes() == before


def test_drop_adhoc_withdraws_records_left_unmaterialized_by_prune(tmp_path: Path) -> None:
    """15.10節: 撤回は実体の有無に依存しないため、prune-extracted 後でも成立する。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    assert main(_adhoc_argv(cases_dir)) == 0
    prune_argv = ["prune-extracted", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--confirm"]
    assert main(prune_argv) == 0
    assert _read_extract_manifest(cases_dir)["materialized"] is False

    assert main(_extract_argv(cases_dir, "--drop-adhoc", "--confirm")) == 0

    extract_manifest = _read_extract_manifest(cases_dir)
    assert _origins_in(extract_manifest) == {"profile"}
    assert extract_manifest["materialized"] is False
    assert "file_collection-001" not in _derived_artifact_ids(cases_dir)


def test_drop_adhoc_dry_run_previews_the_withdrawal_without_writing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_adhoc_argv(cases_dir)) == 0
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--drop-adhoc", "--dry-run")) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["impact"]["would_drop_file_count"] == 1
    assert payload["impact"]["would_drop_artifact_ids"] == ["file_collection-001"]
    assert payload["requires_confirm"] is True
    assert _origins_in(_read_extract_manifest(cases_dir)) == {"adhoc"}


def test_drop_adhoc_is_refused_only_with_profile(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """11章: --drop-adhoc は --path と併用できるが --profile とはできない。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    capsys.readouterr()
    assert main(_extract_argv(cases_dir, "--drop-adhoc", "--profile", "windows-default", "--confirm")) == 1
    assert "E_INPUT_INVALID_ARGUMENT" in capsys.readouterr().err

    # --as-artifact-type は --path を要求するので、--drop-adhoc 単独との併用も拒否される
    assert main(_extract_argv(cases_dir, "--drop-adhoc", "--as-artifact-type", "evtx_dir", "--confirm")) == 1
    assert "E_INPUT_INVALID_ARGUMENT" in capsys.readouterr().err

    with pytest.raises(SystemExit):
        main(_extract_argv(cases_dir, "--profile", "windows-default", "--path", "/Windows/System32/config/SYSTEM"))


def test_split_path_runs_accumulate_like_one_run(tmp_path: Path) -> None:
    """15.4節: --path は追加。1回で並べても複数回に分けても同じ結果になる。"""
    p1 = "/Windows/System32/config/SYSTEM"
    p2 = "/Windows/AppCompat/Programs/Amcache.hve"
    collection = Path(CASE_ID) / HOST_ID / "extracted" / "disk_image-001" / "p2" / "file_collection"

    together, _ = _prepare_case(tmp_path / "together", build_disk_image())
    assert main(_extract_argv(together, "--path", p1, "--path", p2, "--partition", "p2")) == 0

    split, _ = _prepare_case(tmp_path / "split", build_disk_image())
    assert main(_extract_argv(split, "--path", p1, "--partition", "p2")) == 0
    assert main(_extract_argv(split, "--path", p2, "--partition", "p2")) == 0

    def state(cases_dir: Path) -> tuple[list[str], list[str], list[str]]:
        extract_manifest = _read_extract_manifest(cases_dir)
        files = [
            item["source_path"] for volume in extract_manifest["volumes"] for derived in volume["derived_artifacts"] for item in derived["files"]
        ]
        on_disk = sorted(str(p.relative_to(cases_dir / collection)).replace("\\", "/") for p in (cases_dir / collection).rglob("*") if p.is_file())
        return sorted(_adhoc_patterns(cases_dir)), sorted(files), on_disk

    assert state(split) == state(together)
    assert state(split)[0] == [p2, p1]
    load_case_manifest(split / CASE_ID / "case.yaml", base_dir=split, verify_hashes=True)


def test_accumulating_path_does_not_duplicate_a_re_extracted_file(tmp_path: Path) -> None:
    """追加実行で同じパスを再指定しても、files[] は1件のまま。"""
    p1 = "/Windows/System32/config/SYSTEM"
    p2 = "/Windows/AppCompat/Programs/Amcache.hve"
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", p1, "--partition", "p2")) == 0

    assert main(_extract_argv(cases_dir, "--path", p1, "--path", p2, "--partition", "p2")) == 0

    files = [
        item["source_path"]
        for volume in _read_extract_manifest(cases_dir)["volumes"]
        for derived in volume["derived_artifacts"]
        for item in derived["files"]
    ]
    assert sorted(files) == [p2, p1]


def test_repeating_a_recorded_path_is_a_noop(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """15.10節: 追加実行の冪等性は包含判定。記録済みのパスだけなら no-op。"""
    p1 = "/Windows/System32/config/SYSTEM"
    p2 = "/Windows/AppCompat/Programs/Amcache.hve"
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", p1, "--path", p2, "--partition", "p2")) == 0
    manifest_path = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME
    before = manifest_path.read_bytes()
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--path", p1, "--partition", "p2")) == 0

    assert "already up to date" in capsys.readouterr().out
    assert manifest_path.read_bytes() == before


def test_drop_adhoc_with_path_replaces_the_recorded_set(tmp_path: Path) -> None:
    """15.9節: 置換は --drop-adhoc --path で明示する。--confirm を伴うので不意に消えない。"""
    p1 = "/Windows/System32/config/SYSTEM"
    p2 = "/Windows/AppCompat/Programs/Amcache.hve"
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", p1, "--path", p2, "--partition", "p2")) == 0

    assert main(_extract_argv(cases_dir, "--drop-adhoc", "--path", p2, "--partition", "p2", "--confirm")) == 0

    extract_manifest = _read_extract_manifest(cases_dir)
    assert _adhoc_patterns(cases_dir) == [p2]
    files = [item["source_path"] for volume in extract_manifest["volumes"] for derived in volume["derived_artifacts"] for item in derived["files"]]
    assert files == [p2]
    collection = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2" / "file_collection"
    assert not (collection / "Windows" / "System32" / "config" / "SYSTEM").exists()
    assert (collection / "Windows" / "AppCompat" / "Programs" / "Amcache.hve").exists()
    load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir, verify_hashes=True)


def test_drop_adhoc_with_path_requires_confirm(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p1 = "/Windows/System32/config/SYSTEM"
    p2 = "/Windows/AppCompat/Programs/Amcache.hve"
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", p1, "--partition", "p2")) == 0
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--drop-adhoc", "--path", p2, "--partition", "p2")) == 1

    assert "E_INPUT_CONFIRM_REQUIRED" in capsys.readouterr().err
    assert _adhoc_patterns(cases_dir) == [p1]


P_SYSTEM = "/Windows/System32/config/SYSTEM"
P_AMCACHE = "/Windows/AppCompat/Programs/Amcache.hve"
P_CONFIG_GLOB = "/Windows/System32/config/*"


def _collection_dir(cases_dir: Path) -> Path:
    return cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2" / "file_collection"


def _adhoc_source_paths(cases_dir: Path) -> list[str]:
    extract_manifest = _read_extract_manifest(cases_dir)
    return sorted(
        item["source_path"]
        for volume in extract_manifest["volumes"]
        for derived in volume["derived_artifacts"]
        for item in derived["files"]
        if item["origin"] == "adhoc"
    )


def test_drop_path_withdraws_one_pattern_and_keeps_the_rest(tmp_path: Path) -> None:
    """15.9節: --drop-path は名指ししたパターンだけを撤回し、残りは記録も実体も保つ。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", P_SYSTEM, "--path", P_AMCACHE, "--partition", "p2")) == 0

    assert main(_extract_argv(cases_dir, "--drop-path", P_SYSTEM, "--partition", "p2", "--confirm")) == 0

    assert _adhoc_patterns(cases_dir) == [P_AMCACHE]
    assert _adhoc_source_paths(cases_dir) == [P_AMCACHE]
    collection = _collection_dir(cases_dir)
    assert not (collection / "Windows" / "System32" / "config" / "SYSTEM").exists()
    assert (collection / "Windows" / "AppCompat" / "Programs" / "Amcache.hve").exists()
    load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir, verify_hashes=True)


def test_drop_path_keeps_files_a_surviving_glob_still_matches(tmp_path: Path) -> None:
    """重なり合う glob のうち片方を撤回しても、残る glob が拾うファイルは消えない。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", P_SYSTEM, "--path", P_CONFIG_GLOB, "--partition", "p2")) == 0
    assert _adhoc_source_paths(cases_dir) == sorted(
        [
            P_SYSTEM,
            f"{P_SYSTEM}.LOG1",
            f"{P_SYSTEM}.LOG2",
            "/Windows/System32/config/SAM",
            "/Windows/System32/config/SOFTWARE",
        ],
    )

    assert main(_extract_argv(cases_dir, "--drop-path", P_SYSTEM, "--partition", "p2", "--confirm")) == 0

    # SYSTEM は撤回した明示パターンにも、残った glob にも一致するので残る
    assert _adhoc_patterns(cases_dir) == [P_CONFIG_GLOB]
    assert (_collection_dir(cases_dir) / "Windows" / "System32" / "config" / "SYSTEM").exists()
    assert P_SYSTEM in _adhoc_source_paths(cases_dir)
    load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir, verify_hashes=True)


def test_drop_path_removing_the_last_pattern_drops_the_definition(tmp_path: Path) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", P_SYSTEM, "--partition", "p2")) == 0

    assert main(_extract_argv(cases_dir, "--drop-path", P_SYSTEM, "--partition", "p2", "--confirm")) == 0

    assert _adhoc_patterns(cases_dir) == []
    assert "file_collection-001" not in _derived_artifact_ids(cases_dir)
    assert not _collection_dir(cases_dir).exists()


def test_drop_path_rejects_a_pattern_that_was_never_recorded(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """記録に無いパターンの撤回は成功に見えてしまうため拒否する。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", P_SYSTEM, "--partition", "p2")) == 0
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--drop-path", "/Windows/typo.txt", "--partition", "p2", "--confirm")) == 1

    assert "E_INPUT_NOT_FOUND" in capsys.readouterr().err
    assert _adhoc_patterns(cases_dir) == [P_SYSTEM]


def test_drop_path_requires_confirm_and_is_exclusive_with_drop_adhoc(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", P_SYSTEM, "--partition", "p2")) == 0
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--drop-path", P_SYSTEM, "--partition", "p2")) == 1
    assert "E_INPUT_CONFIRM_REQUIRED" in capsys.readouterr().err
    assert _adhoc_patterns(cases_dir) == [P_SYSTEM]

    with pytest.raises(SystemExit):
        main(_extract_argv(cases_dir, "--drop-path", P_SYSTEM, "--drop-adhoc", "--confirm"))


def test_drop_path_can_add_a_path_in_the_same_run(tmp_path: Path) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", P_SYSTEM, "--partition", "p2")) == 0

    assert main(_extract_argv(cases_dir, "--drop-path", P_SYSTEM, "--path", P_AMCACHE, "--partition", "p2", "--confirm")) == 0

    assert _adhoc_patterns(cases_dir) == [P_AMCACHE]
    assert _adhoc_source_paths(cases_dir) == [P_AMCACHE]


def test_drop_path_dry_run_previews_the_net_withdrawal(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """撤回してから残りを再抽出するため、impact は差し引きの結果を示す。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", P_SYSTEM, "--path", P_AMCACHE, "--partition", "p2")) == 0
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--drop-path", P_SYSTEM, "--partition", "p2", "--dry-run")) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["impact"]["would_drop_file_count"] == 1
    assert payload["impact"]["would_drop_artifact_ids"] == []
    assert payload["requires_confirm"] is True
    assert _adhoc_patterns(cases_dir) == sorted([P_AMCACHE, P_SYSTEM])


def test_list_adhoc_prints_the_values_drop_path_accepts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """11章: --list-adhoc は記録済みパターンを1行1件で返し、--drop-path にそのまま渡せる。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", P_SYSTEM, "--path", P_AMCACHE, "--partition", "p2")) == 0
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--list-adhoc")) == 0

    listed = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
    assert listed == [["p2", P_AMCACHE], ["p2", P_SYSTEM]]

    # 出力値がそのまま撤回に使える
    assert main(_extract_argv(cases_dir, "--drop-path", listed[0][1], "--partition", "p2", "--confirm")) == 0
    assert _adhoc_patterns(cases_dir) == [P_SYSTEM]


def test_list_adhoc_filters_by_partition_and_reports_an_empty_record(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", P_SYSTEM, "--partition", "p2")) == 0
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--list-adhoc", "--partition", "p0")) == 0
    assert "no ad-hoc patterns recorded" in capsys.readouterr().out

    assert main(_extract_argv(cases_dir, "--list-adhoc", "--partition", "p2")) == 0
    assert capsys.readouterr().out.splitlines() == [f"p2\t{P_SYSTEM}"]


def test_list_adhoc_works_before_any_extraction(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--list-adhoc")) == 0

    assert "no extraction recorded" in capsys.readouterr().out


def test_list_adhoc_does_not_open_the_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """読み取り専用の経路。イメージを開かないので大容量・FDE でも安価に引ける。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", P_SYSTEM, "--partition", "p2")) == 0

    def unexpected_open(*_args: object, **_kwargs: object) -> None:
        message = "open_image must not be called for --list-adhoc"
        raise AssertionError(message)

    monkeypatch.setattr(extract_command, "open_image", unexpected_open)
    assert main(_extract_argv(cases_dir, "--list-adhoc")) == 0


def test_list_adhoc_is_refused_with_acting_flags(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--list-adhoc", "--path", P_SYSTEM)) == 1
    assert "E_INPUT_INVALID_ARGUMENT" in capsys.readouterr().err

    assert main(_extract_argv(cases_dir, "--list-adhoc", "--drop-adhoc", "--confirm")) == 1
    assert "E_INPUT_INVALID_ARGUMENT" in capsys.readouterr().err


def test_dry_run_reports_the_recorded_adhoc_patterns(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """11章: dry-run の volumes[] は、これから抽出する集合ではなく現在の記録を示す。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", P_SYSTEM, "--path", P_AMCACHE, "--partition", "p2")) == 0
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, "--drop-path", P_SYSTEM, "--partition", "p2", "--dry-run")) == 0

    payload = json.loads(capsys.readouterr().out)
    volume = next(v for v in payload["volumes"] if v["partition_key"] == "p2")
    assert volume["adhoc_patterns"] == sorted([P_AMCACHE, P_SYSTEM])


def test_withdrawal_is_scoped_to_the_selected_partition(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """15.9節: 撤回は --partition スコープに従う。記録がボリューム単位なので p2 の記録は残る。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--path", P_SYSTEM, "--partition", "p2")) == 0
    assert _adhoc_patterns(cases_dir, "p2") == [P_SYSTEM]
    capsys.readouterr()

    # p0 のみを対象にした撤回。p0 に撤回対象は無いので no-op であり、p2 には触れない
    assert main(_extract_argv(cases_dir, "--drop-adhoc", "--partition", "p0", "--confirm")) == 0

    assert "already up to date" in capsys.readouterr().out
    assert _adhoc_patterns(cases_dir, "p2") == [P_SYSTEM]
    assert (_collection_dir(cases_dir) / "Windows" / "System32" / "config" / "SYSTEM").exists()


def _delete_artifact_argv(cases_dir: Path, artifact_id: str, *extra: str) -> list[str]:
    return [
        "delete-artifact",
        "--case-id",
        CASE_ID,
        "--cases-dir",
        str(cases_dir),
        "--host-id",
        HOST_ID,
        "--artifact-id",
        artifact_id,
        *extra,
    ]


def test_deleting_a_derived_artifact_drops_its_manifest_entry_and_files(tmp_path: Path) -> None:
    """15.9節: case.yaml 定義・マニフェストエントリ・実体の3者を同期させる。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    evtx_dir = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2" / "evtx_dir"
    assert evtx_dir.exists()

    assert main(_delete_artifact_argv(cases_dir, "evtx_dir-001", "--confirm")) == 0

    assert not evtx_dir.exists()
    assert "evtx_dir-001" not in _derived_artifact_ids(cases_dir)
    recorded_ids = [derived["artifact_id"] for volume in _read_extract_manifest(cases_dir)["volumes"] for derived in volume["derived_artifacts"]]
    assert "evtx_dir-001" not in recorded_ids
    # 他の派生は残る
    assert "registry_dir-001" in recorded_ids
    load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir, verify_hashes=True)


def test_deleting_a_derived_artifact_previews_the_withdrawn_entry(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    capsys.readouterr()

    assert main(_delete_artifact_argv(cases_dir, "evtx_dir-001", "--dry-run")) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["impact"]["would_drop_extract_entry_count"] == 1
    assert "evtx_dir-001" in _derived_artifact_ids(cases_dir)


def test_deleting_a_plain_artifact_reports_no_extract_entry(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """派生でないアーティファクトの impact には抽出記録のキーを出さない。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    capsys.readouterr()

    assert main(_delete_artifact_argv(cases_dir, "disk_image-001", "--dry-run")) == 0

    assert "would_drop_extract_entry_count" not in json.loads(capsys.readouterr().out)["impact"]


def test_re_extraction_restores_a_deleted_derived_artifact(tmp_path: Path) -> None:
    """15.9節: 撤回済みエントリは照合対象外。再抽出が E_EXTRACT_HASH_MISMATCH にならない。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    assert main(_delete_artifact_argv(cases_dir, "evtx_dir-001", "--confirm")) == 0

    assert main(_extract_argv(cases_dir, "--force", "--confirm")) == 0

    assert "evtx_dir-001" in _derived_artifact_ids(cases_dir)
    assert (cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2" / "evtx_dir" / "Security.evtx").exists()
    load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir, verify_hashes=True)


def test_replacing_a_derived_artifact_detaches_it_from_the_extraction(tmp_path: Path) -> None:
    """15.9節: 差し替え後は抽出元由来ではないため、記録・実体と派生メタデータを落とす。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    replacement = tmp_path / "external_evtx"
    replacement.mkdir()
    (replacement / "Collected.evtx").write_bytes(b"collected-events")

    replace_argv = [
        "replace-artifact",
        "--case-id",
        CASE_ID,
        "--cases-dir",
        str(cases_dir),
        "--host-id",
        HOST_ID,
        "--artifact-id",
        "evtx_dir-001",
        "--path",
        str(replacement),
        "--confirm",
    ]
    assert main(replace_argv) == 0

    assert not (cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2" / "evtx_dir").exists()
    recorded_ids = [derived["artifact_id"] for volume in _read_extract_manifest(cases_dir)["volumes"] for derived in volume["derived_artifacts"]]
    assert "evtx_dir-001" not in recorded_ids

    artifact = next(a for a in _load_manifest(cases_dir)["hosts"][0]["artifacts"] if a["artifact_id"] == "evtx_dir-001")
    assert set(artifact["metadata"]) & {"path_base", "derived_from", "partition"} == set()
    load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir, verify_hashes=True)


def test_re_extraction_after_replacing_a_derived_artifact_keeps_the_replacement(tmp_path: Path) -> None:
    """派生の印を落とすので、次の extract は当該定義を「生成しなかった派生」と誤認しない。"""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    replacement = tmp_path / "external_registry"
    replacement.mkdir()
    (replacement / "SYSTEM").write_bytes(b"collected-hive")
    replace_argv = [
        "replace-artifact",
        "--case-id",
        CASE_ID,
        "--cases-dir",
        str(cases_dir),
        "--host-id",
        HOST_ID,
        "--artifact-id",
        "registry_dir-001",
        "--path",
        str(replacement),
        "--confirm",
    ]
    assert main(replace_argv) == 0

    assert main(_extract_argv(cases_dir, "--force", "--confirm")) == 0

    artifacts = {a["artifact_id"]: a for a in _load_manifest(cases_dir)["hosts"][0]["artifacts"]}
    assert "registry_dir-001" in artifacts
    assert Path(artifacts["registry_dir-001"]["path"]) == replacement
    load_case_manifest(cases_dir / CASE_ID / "case.yaml", base_dir=cases_dir, verify_hashes=True)


def _extract_entries(cases_dir: Path, *event_types: str) -> list[tuple[str, str, str, str, str]]:
    marks = ", ".join("?" for _ in event_types)
    with sqlite3.connect(cases_dir / CASE_ID / "operations_log.sqlite") as conn:
        return conn.execute(
            f"SELECT event_type, result_status, host_id, artifact_id, operation_id FROM operation_entries WHERE event_type IN ({marks}) ORDER BY id",  # noqa: S608 -- placeholders only
            event_types,
        ).fetchall()


def test_extract_records_its_start_under_the_lock_before_the_end(tmp_path):
    """9章: ``artifact_extract_start`` is the extract's start record, written before the end record under one operation id."""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())

    assert main(_extract_argv(cases_dir)) == 0

    start, end = _extract_entries(cases_dir, "artifact_extract_start", "artifact_extract")
    assert start[:4] == ("artifact_extract_start", "success", HOST_ID, "disk_image-001")
    assert end[0] == "artifact_extract"
    assert start[4] == end[4]


def test_the_start_record_gives_the_operation_status_its_started_at(tmp_path):
    from tests.mcp_harness import make_context, ok  # noqa: PLC0415

    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    operation_id = _extract_entries(cases_dir, "artifact_extract")[0][4]

    body = ok(make_context(cases_dir), "get_operation_status", {"case_id": CASE_ID, "operation_ids": [operation_id], "wait_seconds": 0})[
        "operations"
    ][0]
    assert (body["state"], body["operation"]) == ("completed", "extract")
    assert body["started_at"] is not None
    assert body["accepted_at"] <= body["started_at"] <= body["completed_at"]


def test_an_extract_whose_start_record_cannot_be_written_carries_on(tmp_path, monkeypatch):
    from atoami.core import operation_log  # noqa: PLC0415
    from atoami.core.store import load_case_status  # noqa: PLC0415

    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    real = operation_log.append_operation_entry

    def failing_for_start(**kwargs: object) -> str | None:
        if kwargs["event_type"] == "artifact_extract_start":
            return "W_OPERATION_LOG_WRITE_FAILED: simulated"
        return real(**kwargs)

    monkeypatch.setattr(operation_log, "append_operation_entry", failing_for_start)
    monkeypatch.setattr(extract_command, "append_operation_entry", failing_for_start)
    assert main(_extract_argv(cases_dir)) == 0
    assert _extract_entries(cases_dir, "artifact_extract_start") == []
    assert [row[0] for row in _extract_entries(cases_dir, "artifact_extract")] == ["artifact_extract"]
    assert any(w.startswith("W_OPERATION_LOG_WRITE_FAILED") for w in load_case_status(cases_dir / CASE_ID, CASE_ID).warnings)


def test_a_dry_run_records_no_start(tmp_path, capsys):
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir, "--dry-run")) == 0
    capsys.readouterr()
    assert _extract_entries(cases_dir, "artifact_extract_start", "artifact_extract") == []


def test_an_extract_carries_on_when_the_start_record_and_its_warning_both_fail(tmp_path, monkeypatch):
    """The start record is best-effort all the way down: an unusable status.json must not turn it into a failed extraction."""
    from atoami.core import operation_log  # noqa: PLC0415

    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    (cases_dir / CASE_ID / "status.json").write_text("{not json", encoding="utf-8")
    real = operation_log.append_operation_entry

    def failing_for_start(**kwargs: object) -> str | None:
        if kwargs["event_type"] == "artifact_extract_start":
            return "W_OPERATION_LOG_WRITE_FAILED: simulated"
        return real(**kwargs)

    monkeypatch.setattr(operation_log, "append_operation_entry", failing_for_start)
    monkeypatch.setattr(extract_command, "append_operation_entry", failing_for_start)
    assert main(_extract_argv(cases_dir)) == 0
    assert "evtx_dir" in {artifact["type"] for artifact in _load_manifest(cases_dir)["hosts"][0]["artifacts"]}
    assert _extract_entries(cases_dir, "artifact_extract_start") == []
