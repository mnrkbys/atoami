# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""End-to-end behaviour of the ``prune-extracted`` CLI subcommand.

Covers the「メタデータは永続、実体は削除可能」split of docs/design/15.9: the bytes go,
the ``extract_manifest.json`` and the ``case.yaml`` derived definitions stay, and the
state that leaves behind is what ``run`` and a later ``extract`` have to recognise.
"""

from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path

import pytest
import yaml

from atoami.cli import main
from atoami.extract.image_source import ImageSource
from atoami.extract.manifest import MANIFEST_FILENAME
from tests.installed_tools import stub_tools_config
from tests.synthetic_image import build_disk_image, build_volume_image

CASE_ID = "IR-2026-003"
HOST_ID = "windows-host-001"
PROFILES_DIR = str(Path("config/extract_profiles"))
DISK_IMAGE_ID = "disk_image-001"


def _add_disk_image(cases_dir: Path, image_path: Path) -> None:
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


def _prepare_case(tmp_path: Path) -> Path:
    cases_dir = tmp_path / "cases"
    image_path = tmp_path / "evidence" / "disk.raw"
    image_path.parent.mkdir(parents=True, exist_ok=True)
    image_path.write_bytes(build_disk_image())

    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--os", "windows"]) == 0
    _add_disk_image(cases_dir, image_path)
    return cases_dir


def _extract_argv(cases_dir: Path, *extra: str, artifact_id: str = DISK_IMAGE_ID) -> list[str]:
    return [
        "extract",
        "--case-id",
        CASE_ID,
        "--cases-dir",
        str(cases_dir),
        "--host-id",
        HOST_ID,
        "--artifact-id",
        artifact_id,
        "--profiles-dir",
        PROFILES_DIR,
        *extra,
    ]


def _prune_argv(cases_dir: Path, *extra: str) -> list[str]:
    return [
        "prune-extracted",
        "--case-id",
        CASE_ID,
        "--cases-dir",
        str(cases_dir),
        "--host-id",
        HOST_ID,
        *extra,
    ]


def _extracted_root(cases_dir: Path, artifact_id: str = DISK_IMAGE_ID) -> Path:
    return cases_dir / CASE_ID / HOST_ID / "extracted" / artifact_id


def _extract_manifest(cases_dir: Path, artifact_id: str = DISK_IMAGE_ID) -> dict:
    return json.loads((_extracted_root(cases_dir, artifact_id) / MANIFEST_FILENAME).read_text(encoding="utf-8"))


def _case_artifacts(cases_dir: Path) -> list[dict]:
    return yaml.safe_load((cases_dir / CASE_ID / "case.yaml").read_text(encoding="utf-8"))["hosts"][0]["artifacts"]


def _definitions(cases_dir: Path) -> list[dict]:
    """Artifact definitions without ``registered_at``, which every extract regenerates."""
    return [{key: value for key, value in artifact.items() if key != "registered_at"} for artifact in _case_artifacts(cases_dir)]


def _operation_rows(cases_dir: Path) -> list[tuple]:
    with sqlite3.connect(cases_dir / CASE_ID / "operations_log.sqlite") as conn:
        return conn.execute(
            "SELECT result_status, host_id, artifact_id, actor_origin, details "
            "FROM operation_entries WHERE event_type = 'artifact_extract_prune' ORDER BY id",
        ).fetchall()


def _extracted_and_pruned(tmp_path: Path) -> Path:
    cases_dir = _prepare_case(tmp_path)
    assert main(_extract_argv(cases_dir)) == 0
    assert main(_prune_argv(cases_dir, "--artifact-id", DISK_IMAGE_ID, "--confirm")) == 0
    return cases_dir


# ---------------------------------------------------------------------------
# Preview and confirmation
# ---------------------------------------------------------------------------


def test_dry_run_reports_impact_without_deleting_anything(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir = _prepare_case(tmp_path)
    assert main(_extract_argv(cases_dir)) == 0
    evtx = _extracted_root(cases_dir) / "p2" / "evtx_dir" / "Security.evtx"
    capsys.readouterr()

    assert main(_prune_argv(cases_dir, "--artifact-id", DISK_IMAGE_ID, "--dry-run")) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "dry-run"
    assert payload["action"] == "prune-extracted"
    assert payload["disk_image_ids"] == [DISK_IMAGE_ID]
    assert payload["impact"]["would_delete_bytes"] > 0
    assert payload["impact"]["would_prune_artifact_count"] == len(payload["impact"]["derived_artifact_ids"])
    assert payload["impact"]["derived_artifact_ids"]
    assert evtx.exists()
    assert _extract_manifest(cases_dir)["materialized"] is True


def test_prune_without_confirm_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir = _prepare_case(tmp_path)
    assert main(_extract_argv(cases_dir)) == 0
    capsys.readouterr()

    assert main(_prune_argv(cases_dir, "--artifact-id", DISK_IMAGE_ID)) == 1

    assert "E_INPUT_CONFIRM_REQUIRED" in capsys.readouterr().err
    assert (_extracted_root(cases_dir) / "p2" / "evtx_dir" / "Security.evtx").exists()


# ---------------------------------------------------------------------------
# What prune removes and what it keeps
# ---------------------------------------------------------------------------


def test_prune_removes_the_entities_and_keeps_the_manifest(tmp_path: Path) -> None:
    cases_dir = _prepare_case(tmp_path)
    assert main(_extract_argv(cases_dir)) == 0
    root = _extracted_root(cases_dir)
    before = _extract_manifest(cases_dir)

    assert main(_prune_argv(cases_dir, "--artifact-id", DISK_IMAGE_ID, "--confirm")) == 0

    assert sorted(item.name for item in root.iterdir()) == [MANIFEST_FILENAME]
    after = _extract_manifest(cases_dir)
    assert after["materialized"] is False
    # Everything that makes the extraction verifiable has to survive the removal.
    assert after["volumes"] == before["volumes"]
    assert after["source_sha256"] == before["source_sha256"]
    assert after["profiles"] == before["profiles"]


def test_prune_keeps_every_derived_definition_in_case_yaml(tmp_path: Path) -> None:
    cases_dir = _prepare_case(tmp_path)
    assert main(_extract_argv(cases_dir)) == 0
    before = _case_artifacts(cases_dir)

    assert main(_prune_argv(cases_dir, "--artifact-id", DISK_IMAGE_ID, "--confirm")) == 0

    assert _case_artifacts(cases_dir) == before


def test_prune_without_artifact_id_covers_every_disk_image_on_the_host(tmp_path: Path) -> None:
    cases_dir = _prepare_case(tmp_path)
    second_image = tmp_path / "evidence" / "volume.raw"
    second_image.write_bytes(build_volume_image())
    _add_disk_image(cases_dir, second_image)
    assert main(_extract_argv(cases_dir)) == 0
    assert main(_extract_argv(cases_dir, artifact_id="disk_image-002")) == 0

    assert main(_prune_argv(cases_dir, "--confirm")) == 0

    for artifact_id in (DISK_IMAGE_ID, "disk_image-002"):
        assert sorted(item.name for item in _extracted_root(cases_dir, artifact_id).iterdir()) == [MANIFEST_FILENAME]
        assert _extract_manifest(cases_dir, artifact_id)["materialized"] is False


def test_pruning_an_already_pruned_extraction_is_a_no_op(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir = _extracted_and_pruned(tmp_path)
    before = (_extracted_root(cases_dir) / MANIFEST_FILENAME).read_bytes()
    capsys.readouterr()

    assert main(_prune_argv(cases_dir, "--artifact-id", DISK_IMAGE_ID, "--confirm")) == 0

    assert "no materialized extraction to prune" in capsys.readouterr().out
    assert (_extracted_root(cases_dir) / MANIFEST_FILENAME).read_bytes() == before
    assert json.loads(_operation_rows(cases_dir)[-1][4])["no_op"] is True


def test_prune_records_an_artifact_extract_prune_entry(tmp_path: Path) -> None:
    """9章: prune もケース状態を変える操作として operations_log に残す。"""
    cases_dir = _prepare_case(tmp_path)
    assert main(_extract_argv(cases_dir)) == 0
    expected_ids = [derived["artifact_id"] for volume in _extract_manifest(cases_dir)["volumes"] for derived in volume["derived_artifacts"]]

    assert main(_prune_argv(cases_dir, "--artifact-id", DISK_IMAGE_ID, "--confirm")) == 0

    rows = _operation_rows(cases_dir)
    assert len(rows) == 1
    assert rows[0][:4] == ("success", HOST_ID, DISK_IMAGE_ID, "cli")
    details = json.loads(rows[0][4])
    assert details["deleted_bytes"] > 0
    assert details["derived_artifact_ids"] == expected_ids


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------


def test_prune_rejects_an_unknown_host(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir = _prepare_case(tmp_path)
    capsys.readouterr()

    assert main(["prune-extracted", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", "nope", "--confirm"]) == 1

    assert "E_INPUT_NOT_FOUND" in capsys.readouterr().err


def test_prune_rejects_an_unknown_artifact(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir = _prepare_case(tmp_path)
    capsys.readouterr()

    assert main(_prune_argv(cases_dir, "--artifact-id", "disk_image-999", "--confirm")) == 1

    assert "E_INPUT_NOT_FOUND" in capsys.readouterr().err


def test_prune_rejects_a_non_disk_image_artifact(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir = _prepare_case(tmp_path)
    assert main(_extract_argv(cases_dir)) == 0
    evtx = next(artifact for artifact in _case_artifacts(cases_dir) if artifact["type"] == "evtx_dir")
    capsys.readouterr()

    assert main(_prune_argv(cases_dir, "--artifact-id", evtx["artifact_id"], "--confirm")) == 1

    assert "E_INPUT_UNSUPPORTED_TYPE" in capsys.readouterr().err


def test_prune_requires_a_host_id() -> None:
    with pytest.raises(SystemExit):
        main(["prune-extracted", "--case-id", CASE_ID, "--confirm"])


# ---------------------------------------------------------------------------
# The state prune leaves behind (15.9節)
# ---------------------------------------------------------------------------


def test_run_after_prune_is_rejected_as_not_materialized(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases_dir = _extracted_and_pruned(tmp_path)
    capsys.readouterr()

    assert main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--tools-config", str(stub_tools_config(tmp_path))]) == 1

    assert "E_ARTIFACT_NOT_MATERIALIZED" in capsys.readouterr().err


def test_re_extraction_after_prune_restores_the_same_definitions(tmp_path: Path) -> None:
    cases_dir = _prepare_case(tmp_path)
    assert main(_extract_argv(cases_dir)) == 0
    before_definitions = _definitions(cases_dir)
    assert main(_prune_argv(cases_dir, "--artifact-id", DISK_IMAGE_ID, "--confirm")) == 0

    assert main(_extract_argv(cases_dir)) == 0

    # Same ids, same paths and the same recorded hashes: the extraction is reproducible.
    assert _definitions(cases_dir) == before_definitions
    assert (_extracted_root(cases_dir) / "p2" / "evtx_dir" / "Security.evtx").exists()
    assert _extract_manifest(cases_dir)["materialized"] is True


def test_re_extraction_after_prune_detects_changed_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """15.9節: 実体を削除しても、記録済みsha256との照合で再現性を検証できる。"""
    cases_dir = _extracted_and_pruned(tmp_path)
    real_open_file = ImageSource.open_file

    def changed_read(image: object, volume: object, path: str, *, stream: str | None = None):
        if path.endswith("Security.evtx"):
            return io.BytesIO(b"changed-security-events")
        return real_open_file(image, volume, path, stream=stream)

    monkeypatch.setattr(ImageSource, "open_file", changed_read)

    assert main(_extract_argv(cases_dir)) == 1
    assert _extract_manifest(cases_dir)["materialized"] is False


def test_partial_re_extraction_after_prune_stays_unmaterialized(tmp_path: Path) -> None:
    """Only the invoked scope comes back; the manifest must not claim otherwise."""
    cases_dir = _prepare_case(tmp_path)
    assert main(_extract_argv(cases_dir)) == 0
    assert main(_extract_argv(cases_dir, "--path", "/Windows/System32/config/SYSTEM", "--partition", "p2")) == 0
    adhoc_file = _extracted_root(cases_dir) / "p2" / "file_collection" / "Windows" / "System32" / "config" / "SYSTEM"
    assert adhoc_file.exists()
    assert main(_prune_argv(cases_dir, "--artifact-id", DISK_IMAGE_ID, "--confirm")) == 0

    # Profile-only re-extraction: the adhoc files are recorded but not regenerated.
    assert main(_extract_argv(cases_dir)) == 0

    assert (_extracted_root(cases_dir) / "p2" / "evtx_dir" / "Security.evtx").exists()
    assert not adhoc_file.exists()
    extract_manifest = _extract_manifest(cases_dir)
    assert extract_manifest["materialized"] is False
    adhoc_files = [
        item
        for volume in extract_manifest["volumes"]
        for derived in volume["derived_artifacts"]
        for item in derived["files"]
        if item["origin"] == "adhoc"
    ]
    # Their recorded hashes are what a later adhoc re-extraction is verified against.
    assert adhoc_files
    assert all(item["sha256"] for item in adhoc_files)
