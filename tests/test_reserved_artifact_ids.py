# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""RAI-001 to RAI-006: an ``artifact_id`` the host directory already uses for something else is refused (docs/design/04)."""

# ruff: noqa: S101

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
import yaml

from atoami.cli import main
from atoami.core.case import RESERVED_ARTIFACT_IDS, canonicalize_case_request, load_case_manifest
from atoami.extract.manifest import MANIFEST_FILENAME
from tests.synthetic_image import build_disk_image
from tests.test_extract_command import CASE_ID as EXTRACT_CASE
from tests.test_extract_command import HOST_ID as EXTRACT_HOST
from tests.test_extract_command import _extract_argv, _prepare_case

if TYPE_CHECKING:
    from pathlib import Path

CASE_ID = "IR-RAI"
HOST_ID = "host-1"
RESERVED = ["extracted", "dumped", "_host_values.json"]
EVIDENCE_ARGS = ("--type", "evtx_dir")


class _Case:
    """A case with one host and a directory of evidence to add."""

    def __init__(self, tmp_path: Path) -> None:
        self.cases_dir = tmp_path / "cases"
        self.case_dir = self.cases_dir / CASE_ID
        self.evidence = tmp_path / "evtx"
        self.evidence.mkdir()
        (self.evidence / "Security.evtx").write_bytes(b"x")
        assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(self.cases_dir)]) == 0
        assert main(["add-host", "--case-id", CASE_ID, "--cases-dir", str(self.cases_dir), "--host-id", HOST_ID, "--os", "windows"]) == 0

    def add(self, artifact_id: str | None) -> int:
        argv = ["add-artifact", "--case-id", CASE_ID, "--cases-dir", str(self.cases_dir), "--host-id", HOST_ID, *EVIDENCE_ARGS]
        argv += ["--path", str(self.evidence)]
        if artifact_id is not None:
            argv += ["--artifact-id", artifact_id]
        return main(argv)


def test_the_reserved_list_is_what_the_host_directory_holds() -> None:
    assert {"extracted", "dumped", "_host_values.json"} == RESERVED_ARTIFACT_IDS


@pytest.mark.parametrize("artifact_id", [*RESERVED, "Extracted", "DUMPED", "_Host_Values.JSON"])
def test_add_artifact_refuses_a_reserved_id_in_any_casing(tmp_path: Path, capsys: pytest.CaptureFixture[str], artifact_id: str) -> None:
    """RAI-001, RAI-002: nothing is written, and no directory is made for it."""
    case = _Case(tmp_path)
    manifest = (case.case_dir / "case.yaml").read_bytes()
    capsys.readouterr()

    assert case.add(artifact_id) == 1

    assert "E_CASE_SCHEMA_INVALID" in capsys.readouterr().err
    assert (case.case_dir / "case.yaml").read_bytes() == manifest
    assert not (case.case_dir / HOST_ID / artifact_id).exists()


@pytest.mark.parametrize("artifact_id", RESERVED)
def test_a_case_request_with_a_reserved_id_is_refused(tmp_path: Path, artifact_id: str) -> None:
    """RAI-003."""
    evidence = tmp_path / "evtx"
    evidence.mkdir()
    (evidence / "Security.evtx").write_bytes(b"x")
    request = {
        "schema_version": "1.0",
        "case_id": CASE_ID,
        "name": CASE_ID,
        "hosts": [
            {"host_id": HOST_ID, "os": "windows", "artifacts": [{"artifact_id": artifact_id, "type": "evtx_dir", "path": str(evidence)}]},
        ],
    }

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID.*reserved"):
        canonicalize_case_request(request, creation_operation_id="op-create")


def test_a_case_yaml_that_already_uses_a_reserved_id_does_not_load(tmp_path: Path) -> None:
    """RAI-004: a hand-edited manifest is input too."""
    case = _Case(tmp_path)
    assert case.add("evtx_dir-001") == 0
    manifest_path = case.case_dir / "case.yaml"
    manifest_path.write_text(manifest_path.read_text(encoding="utf-8").replace("evtx_dir-001", "extracted"), encoding="utf-8")

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID.*reserved"):
        load_case_manifest(manifest_path)


@pytest.mark.parametrize("artifact_id", ["extracted-001", "my-dumped", "_host_values"])
def test_a_name_that_only_contains_a_reserved_one_and_an_automatic_id_are_accepted(tmp_path: Path, artifact_id: str) -> None:
    """RAI-005."""
    case = _Case(tmp_path)

    assert case.add(artifact_id) == 0
    assert case.add(None) == 0


def test_selecting_a_reserved_id_with_run_is_refused_by_the_same_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """RAI-006: no such artifact can exist, and the answer is the same error as at registration."""
    case = _Case(tmp_path)
    capsys.readouterr()

    assert main(["run", "--case-id", CASE_ID, "--cases-dir", str(case.cases_dir), "--host-id", HOST_ID, "--artifact-id", "extracted"]) == 1

    assert "E_CASE_SCHEMA_INVALID" in capsys.readouterr().err


def test_a_derived_id_read_from_the_extract_manifest_is_checked_before_case_yaml_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """RAI-004: the recovery of lost definitions takes ids from the extract manifest, which is input too."""
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    assert main(_extract_argv(cases_dir)) == 0
    case_path = cases_dir / EXTRACT_CASE / "case.yaml"
    data = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    data["hosts"][0]["artifacts"] = [artifact for artifact in data["hosts"][0]["artifacts"] if artifact["artifact_id"] == "disk_image-001"]
    case_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    manifest_path = cases_dir / EXTRACT_CASE / EXTRACT_HOST / "extracted" / "disk_image-001" / MANIFEST_FILENAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    derived = next(item for volume in manifest["volumes"] for item in volume["derived_artifacts"])
    derived["artifact_id"] = "dumped"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    before = case_path.read_bytes()
    capsys.readouterr()

    assert main(_extract_argv(cases_dir)) == 1

    assert "E_CASE_SCHEMA_INVALID" in capsys.readouterr().err
    assert case_path.read_bytes() == before
    load_case_manifest(case_path)


@pytest.mark.parametrize("artifact_id", RESERVED)
def test_the_catalog_reader_of_the_mcp_server_refuses_a_reserved_id_like_the_manifest_loader(tmp_path: Path, artifact_id: str) -> None:
    """RAI-004: the independent reader of ``case.yaml`` takes the same rule, with its own error model."""
    from tests.mcp_harness import error, host_entry, make_context, write_case  # noqa: PLC0415

    cases = tmp_path / "cases"
    write_case(cases, "IR-1", hosts=[host_entry("DC01", artifacts=((artifact_id, "evtx_dir"),))])

    body = error(make_context(cases), "list_artifacts", {"case_id": "IR-1", "host_id": "DC01"})

    assert body["error_code"] == "E_INTERNAL"
    assert "not a valid identifier" in body["message"]


@pytest.mark.parametrize("tool", ["list_evidence_files", "read_evidence_file"])
@pytest.mark.parametrize("artifact_id", RESERVED)
def test_the_evidence_tools_refuse_a_reserved_registration(tmp_path: Path, artifact_id: str, tool: str) -> None:
    """RAI-004: the evidence reader opens the artifact from ``case.yaml`` itself, and applies the same rule."""
    from tests.mcp_harness import error, host_entry, make_context, write_case  # noqa: PLC0415

    cases = tmp_path / "cases"
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "Security.evtx").write_bytes(b"x")
    hosts = [host_entry("DC01", artifacts=((artifact_id, "file_collection"),))]
    hosts[0]["artifacts"][0]["path"] = str(evidence)
    write_case(cases, "IR-1", hosts=hosts)
    arguments = {"case_id": "IR-1", "host_id": "DC01", "artifact_id": artifact_id}
    if tool == "read_evidence_file":
        arguments["path"] = "Security.evtx"

    body = error(make_context(cases), tool, arguments)

    assert body["error_code"] == "E_INTERNAL"
    assert "registration is damaged" in body["message"]
