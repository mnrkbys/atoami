# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Per-file integrity tables (ADR-0041, docs/design/03「ファイル単位の整合性表」, 14.8 EVID integrity rules)."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core import case as core_case
from atoami.core import integrity
from atoami.core.case import ArtifactEntry, _sha256_for_directory, verify_artifact_integrity
from atoami.core.integrity import (
    contains_link,
    integrity_table_path,
    load_integrity_table,
    scan_tree,
    tree_sha256,
)
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, evidence_case, give_table, requires_rg, with_rg, write_files
from tests.mcp_harness import error, make_context, ok
from tests.scandir_faults import fault_entries

if TYPE_CHECKING:
    from collections.abc import Callable

ARTIFACT = "file_collection-001"
FILES = {"a.txt": "alpha\n", "d/b.txt": "bravo needle\n", "d/c.bin": b"\x00\x01\x02"}


def _entry(case_dir: Path) -> ArtifactEntry:
    manifest = core_case.load_case_manifest(case_dir / "case.yaml", base_dir=case_dir.parent)
    return manifest.hosts[0].artifacts[0]


def _table_file(case_dir: Path) -> Path:
    return integrity_table_path(case_dir, HOST_ID, ARTIFACT)


def _read(context: Any, path: str) -> dict[str, Any]:  # noqa: ANN401 -- an McpContext
    return ok(context, "read_evidence_file", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "path": path})


def _read_error(context: Any, path: str) -> dict[str, Any]:  # noqa: ANN401 -- an McpContext
    return error(context, "read_evidence_file", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "path": path})


class _HashSpy:
    """Records which files were hashed, wherever the hashing is done from."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from atoami.mcp import evidence_target  # noqa: PLC0415 -- importing it first trips an existing import cycle

        self.paths: list[str] = []
        real = integrity.sha256_of_file

        def spy(path: Path, check: Callable[[], None] | None = None) -> str:
            self.paths.append(Path(path).name)
            return real(path, check)

        for module in (integrity, core_case, evidence_target):
            monkeypatch.setattr(module, "sha256_of_file", spy)


# --- the hash definition ------------------------------------------------------------------------------------------------


def test_the_hash_folded_from_the_entries_is_the_directory_hash(tmp_path: Path) -> None:
    root = write_files(tmp_path / "tree", {**FILES, "empty/.keep": ""})
    (root / "hollow").mkdir()
    assert tree_sha256(scan_tree(root)) == _sha256_for_directory(root)


# --- when a table is written -------------------------------------------------------------------------------------------


def test_verifying_a_directory_that_matches_writes_its_table(tmp_path: Path) -> None:
    _, case_dir, _ = evidence_case(tmp_path, FILES)
    artifact = _entry(case_dir)
    assert load_integrity_table(case_dir, HOST_ID, ARTIFACT) is None
    verify_artifact_integrity(artifact, case_dir, HOST_ID)
    table = load_integrity_table(case_dir, HOST_ID, ARTIFACT)
    assert table is not None
    assert table.artifact_sha256 == artifact.sha256
    assert table.adds_up()
    assert sorted(table.files) == ["a.txt", "d/b.txt", "d/c.bin"]
    on_disk = json.loads(_table_file(case_dir).read_text(encoding="utf-8"))
    assert on_disk["schema_version"] == "1.0"
    assert {"path": "d", "kind": "dir"} in on_disk["entries"]
    assert {"path": "a.txt", "kind": "file", "sha256": table.files["a.txt"], "size": 6} in on_disk["entries"]


def test_a_directory_that_no_longer_matches_gets_no_table_and_keeps_the_one_it_had(tmp_path: Path) -> None:
    _, case_dir, root = evidence_case(tmp_path, FILES)
    artifact = _entry(case_dir)
    verify_artifact_integrity(artifact, case_dir, HOST_ID)
    before = _table_file(case_dir).read_bytes()
    (root / "a.txt").write_text("tampered\n", encoding="utf-8")
    with pytest.raises(ValueError, match="E_INPUT_HASH_MISMATCH"):
        verify_artifact_integrity(artifact, case_dir, HOST_ID)
    assert _table_file(case_dir).read_bytes() == before


def test_a_tampered_directory_never_gets_a_table_describing_it(tmp_path: Path) -> None:
    _, case_dir, root = evidence_case(tmp_path, FILES)
    (root / "a.txt").write_text("tampered\n", encoding="utf-8")
    with pytest.raises(ValueError, match="E_INPUT_HASH_MISMATCH"):
        verify_artifact_integrity(_entry(case_dir), case_dir, HOST_ID)
    assert not _table_file(case_dir).exists()


def test_failing_to_write_the_table_does_not_change_the_verification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, case_dir, _ = evidence_case(tmp_path, FILES)

    def refuse(_path: Path, _data: object) -> None:
        message = "read-only"
        raise OSError(message)

    monkeypatch.setattr(integrity, "atomic_write_json", refuse)
    verify_artifact_integrity(_entry(case_dir), case_dir, HOST_ID)  # does not raise
    assert not _table_file(case_dir).exists()


def test_a_single_file_artifact_has_no_table(tmp_path: Path) -> None:
    _, case_dir, _ = evidence_case(tmp_path, {"only.log": "x"})
    root_file = tmp_path / "evidence" / ARTIFACT / "only.log"
    manifest = core_case.load_case_manifest(case_dir / "case.yaml", base_dir=case_dir.parent)
    artifact = manifest.hosts[0].artifacts[0].model_copy(update={"path": root_file, "sha256": core_case._sha256_for_path(root_file)})
    verify_artifact_integrity(artifact, case_dir, HOST_ID)
    assert not _table_file(case_dir).exists()


# --- reading with a table ----------------------------------------------------------------------------------------------


def test_a_read_hashes_only_the_file_it_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)
    spy = _HashSpy(monkeypatch)
    body = _read(context, "d/b.txt")
    assert body["content"] == "bravo needle\n"
    assert spy.paths == ["b.txt"]
    assert body["sha256"] == load_integrity_table(case_dir, HOST_ID, ARTIFACT).files["d/b.txt"]  # type: ignore[union-attr]


def test_a_read_does_not_write_or_change_a_table(tmp_path: Path) -> None:
    context, case_dir, root = evidence_case(tmp_path, FILES)
    assert not _table_file(case_dir).exists()
    _read(context, "a.txt")
    assert not _table_file(case_dir).exists()
    give_table(case_dir, root)
    before = _table_file(case_dir).read_bytes()
    _read(context, "a.txt")
    assert _table_file(case_dir).read_bytes() == before


def test_a_changed_file_is_refused_and_names_itself(tmp_path: Path) -> None:
    context, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)
    (root / "a.txt").write_text("tampered\n", encoding="utf-8")
    body = _read_error(context, "a.txt")
    assert body["error_code"] == "E_INPUT_HASH_MISMATCH"
    assert body["details"]["path"] == "a.txt"
    assert body["details"]["expected_sha256"] != body["details"]["actual_sha256"]


def test_a_file_that_is_not_read_may_have_changed(tmp_path: Path) -> None:
    """The narrowing ADR-0041 accepts: the check covers the bytes returned, not the rest of the artifact."""
    context, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)
    (root / "d" / "b.txt").write_text("tampered\n", encoding="utf-8")
    # The change is in a file that was not read, so the listing of names still matches the table.
    assert _read(context, "a.txt")["content"] == "alpha\n"


@pytest.mark.parametrize("change", ["add", "remove", "replace_with_directory"])
def test_a_file_added_or_removed_is_found_by_the_whole_artifact_check(tmp_path: Path, change: str) -> None:
    context, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)
    if change == "add":
        (root / "extra.txt").write_text("new\n", encoding="utf-8")
    elif change == "remove":
        (root / "d" / "b.txt").unlink()
    else:
        (root / "d" / "c.bin").unlink()
        (root / "d" / "c.bin").mkdir()
    body = _read_error(context, "a.txt")
    assert body["error_code"] == "E_INPUT_HASH_MISMATCH"
    assert "actual_sha256" in body["details"]
    assert "path" not in body["details"]


@pytest.mark.parametrize("damage", ["missing", "corrupt", "wrong_schema", "entries_edited", "other_artifact_hash"])
def test_a_table_that_cannot_be_trusted_falls_back_to_the_whole_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str) -> None:
    context, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)
    table_file = _table_file(case_dir)
    data = json.loads(table_file.read_text(encoding="utf-8"))
    if damage == "missing":
        table_file.unlink()
    elif damage == "corrupt":
        table_file.write_text("{ not json", encoding="utf-8")
    elif damage == "wrong_schema":
        data["schema_version"] = "9.0"
        table_file.write_text(json.dumps(data), encoding="utf-8")
    elif damage == "entries_edited":
        data["entries"][0]["sha256"] = "0" * 64
        table_file.write_text(json.dumps(data), encoding="utf-8")
    else:
        data["artifact_sha256"] = "f" * 64
        table_file.write_text(json.dumps(data), encoding="utf-8")
    spy = _HashSpy(monkeypatch)
    assert _read(context, "a.txt")["content"] == "alpha\n"
    # Every file was hashed: the artifact was checked as a whole, as before the table existed.
    assert {"a.txt", "b.txt", "c.bin"} <= set(spy.paths)


def test_a_table_rewritten_to_match_tampered_files_does_not_legitimise_them(tmp_path: Path) -> None:
    context, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)
    (root / "a.txt").write_text("tampered\n", encoding="utf-8")
    # The tamperer also regenerates the table to describe the new state: it no longer adds up to case.yaml's hash.
    entries = scan_tree(root)
    table_file = _table_file(case_dir)
    data = json.loads(table_file.read_text(encoding="utf-8"))
    data["entries"] = [{"path": e.path, "kind": e.kind, **({"sha256": e.sha256, "size": e.size} if e.kind == "file" else {})} for e in entries]
    data["artifact_sha256"] = tree_sha256(entries)
    table_file.write_text(json.dumps(data), encoding="utf-8")
    assert _read_error(context, "a.txt")["error_code"] == "E_INPUT_HASH_MISMATCH"
    assert _read_error(context, "d/b.txt")["error_code"] == "E_INPUT_HASH_MISMATCH"


# --- searching with a table --------------------------------------------------------------------------------------------


@requires_rg
def test_a_search_checks_each_scanned_file_before_it_is_scanned(tmp_path: Path) -> None:
    context, case_dir, root = evidence_case(tmp_path, FILES)
    context = with_rg(context, tmp_path)
    give_table(case_dir, root)
    arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "pattern": "needle"}
    body = ok(context, "search_strings", arguments)
    assert [(item["path"], item["line"]) for item in body["items"]] == [("d/b.txt", 1)]
    assert body["items"][0]["sha256"] == load_integrity_table(case_dir, HOST_ID, ARTIFACT).files["d/b.txt"]  # type: ignore[union-attr]
    (root / "d" / "b.txt").write_text("tampered needle\n", encoding="utf-8")
    failure = error(context, "search_strings", arguments)
    assert failure["error_code"] == "E_INPUT_HASH_MISMATCH"
    assert failure["details"]["path"] == "d/b.txt"


@requires_rg
def test_a_search_hashes_only_the_files_it_scans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, root = evidence_case(tmp_path, FILES)
    context = with_rg(context, tmp_path)
    give_table(case_dir, root)
    spy = _HashSpy(monkeypatch)
    ok(context, "search_strings", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "pattern": "alpha", "glob": "a.txt"})
    # The scan runs in another process, so the parent hashed nothing: it only compared the table with the case.
    assert spy.paths == []


# --- the table's life --------------------------------------------------------------------------------------------------


def test_a_table_is_kept_with_the_bytes_it_describes_in_one_place(tmp_path: Path) -> None:
    _, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)
    assert _table_file(case_dir) == case_dir / "integrity" / HOST_ID / f"{ARTIFACT}.json"
    assert _table_file(case_dir).is_file()


# --- the commands that register, replace and remove artifacts ---------------------------------------------------------


def _cli_case(tmp_path: Path, evidence: Path) -> tuple[Path, list[str]]:
    from atoami.cli import main  # noqa: PLC0415

    cases = tmp_path / "cases"
    base = ["--case-id", CASE_ID, "--cases-dir", str(cases)]
    assert main(["create-case", *base]) == 0
    assert main(["add-host", *base, "--host-id", HOST_ID, "--os", "windows"]) == 0
    assert main(["add-artifact", *base, "--host-id", HOST_ID, "--type", "file_collection", "--path", str(evidence)]) == 0
    return cases / CASE_ID, base


def test_add_replace_and_delete_artifact_keep_the_table_with_the_artifact(tmp_path: Path) -> None:
    from atoami.cli import main  # noqa: PLC0415

    first = write_files(tmp_path / "first", FILES)
    case_dir, base = _cli_case(tmp_path, first)
    table = load_integrity_table(case_dir, HOST_ID, ARTIFACT)
    assert table is not None
    assert sorted(table.files) == ["a.txt", "d/b.txt", "d/c.bin"]
    assert table.artifact_sha256 == _entry(case_dir).sha256

    second = write_files(tmp_path / "second", {"only.txt": "new\n"})
    assert main(["replace-artifact", *base, "--host-id", HOST_ID, "--artifact-id", ARTIFACT, "--path", str(second), "--confirm"]) == 0
    replaced = load_integrity_table(case_dir, HOST_ID, ARTIFACT)
    assert replaced is not None
    assert sorted(replaced.files) == ["only.txt"]
    assert replaced.artifact_sha256 == _entry(case_dir).sha256

    assert main(["delete-artifact", *base, "--host-id", HOST_ID, "--artifact-id", ARTIFACT, "--confirm"]) == 0
    assert not _table_file(case_dir).exists()


def test_deleting_a_host_removes_its_tables(tmp_path: Path) -> None:
    from atoami.cli import main  # noqa: PLC0415

    case_dir, base = _cli_case(tmp_path, write_files(tmp_path / "first", FILES))
    assert _table_file(case_dir).exists()
    assert main(["delete-host", *base, "--host-id", HOST_ID, "--confirm"]) == 0
    assert not (case_dir / "integrity" / HOST_ID).exists()


# --- a link in integrity/ must not send a table outside the case ----------------------------------------------------------


def _outside_dir(tmp_path: Path) -> Path:
    outside = tmp_path / "outside"
    outside.mkdir()
    return outside


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
@pytest.mark.parametrize("linked", ["integrity", "host"])
def test_registering_an_artifact_never_writes_a_table_through_a_link_out_of_the_case(tmp_path: Path, linked: str) -> None:
    from atoami.cli import main  # noqa: PLC0415

    case_dir, base = _cli_case(tmp_path, write_files(tmp_path / "first", FILES))
    shutil.rmtree(case_dir / "integrity")
    outside = _outside_dir(tmp_path)
    if linked == "integrity":
        (case_dir / "integrity").symlink_to(outside, target_is_directory=True)
    else:
        (case_dir / "integrity").mkdir()
        (case_dir / "integrity" / HOST_ID).symlink_to(outside, target_is_directory=True)
    second = write_files(tmp_path / "second", {"x.txt": "x"})
    assert main(["add-artifact", *base, "--host-id", HOST_ID, "--type", "file_collection", "--path", str(second)]) == 0
    assert list(outside.rglob("*")) == []  # the table is best effort: it is not written rather than written elsewhere


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_deleting_tables_never_removes_a_file_through_a_link_out_of_the_case(tmp_path: Path) -> None:
    case_dir = tmp_path / "case"
    outside = _outside_dir(tmp_path)
    kept = outside / f"{ARTIFACT}.json"
    kept.write_text("{}", encoding="utf-8")
    (case_dir / "integrity").mkdir(parents=True)
    (case_dir / "integrity" / HOST_ID).symlink_to(outside, target_is_directory=True)
    integrity.delete_integrity_table(case_dir, HOST_ID, ARTIFACT)
    integrity.delete_host_integrity_tables(case_dir, HOST_ID)
    assert kept.read_text(encoding="utf-8") == "{}"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_table_reached_through_a_link_out_of_the_case_is_no_table(tmp_path: Path) -> None:
    _, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)
    outside = _outside_dir(tmp_path)
    shutil.move(str(case_dir / "integrity" / HOST_ID), str(outside / HOST_ID))
    (case_dir / "integrity" / HOST_ID).symlink_to(outside / HOST_ID, target_is_directory=True)
    assert (outside / HOST_ID / f"{ARTIFACT}.json").is_file()
    assert load_integrity_table(case_dir, HOST_ID, ARTIFACT) is None


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_circular_link_under_integrity_means_no_table_and_no_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Python 3.12's ``Path.resolve`` raises ``RuntimeError`` on a link loop; a table that cannot be placed is skipped, not a failure."""
    from atoami.cli import main  # noqa: PLC0415

    case_dir, base = _cli_case(tmp_path, write_files(tmp_path / "first", FILES))
    shutil.rmtree(case_dir / "integrity")
    (case_dir / "integrity").mkdir()
    (case_dir / "integrity" / "a").symlink_to("b")
    (case_dir / "integrity" / "b").symlink_to("a")
    (case_dir / "integrity" / HOST_ID).symlink_to("a", target_is_directory=True)
    real_resolve = Path.resolve

    def resolve_like_python_312(self: Path, strict: bool = False) -> Path:  # noqa: FBT001, FBT002 -- mirrors Path.resolve
        if "integrity" in self.parts:
            raise RuntimeError("Symlink loop from " + repr(str(self)))  # noqa: EM101, TRY003
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve_like_python_312)
    second = write_files(tmp_path / "second", {"x.txt": "x"})
    assert main(["add-artifact", *base, "--host-id", HOST_ID, "--type", "file_collection", "--path", str(second)]) == 0
    assert load_integrity_table(case_dir, HOST_ID, ARTIFACT) is None
    integrity.delete_integrity_table(case_dir, HOST_ID, ARTIFACT)
    integrity.delete_host_integrity_tables(case_dir, HOST_ID)


def test_a_dry_run_changes_no_table(tmp_path: Path) -> None:
    from atoami.cli import main  # noqa: PLC0415

    case_dir, base = _cli_case(tmp_path, write_files(tmp_path / "first", FILES))
    before = _table_file(case_dir).read_bytes()
    other = write_files(tmp_path / "other", {"x.txt": "x"})
    assert main(["replace-artifact", *base, "--host-id", HOST_ID, "--artifact-id", ARTIFACT, "--path", str(other), "--dry-run"]) == 0
    assert main(["delete-artifact", *base, "--host-id", HOST_ID, "--artifact-id", ARTIFACT, "--dry-run"]) == 0
    assert _table_file(case_dir).read_bytes() == before


def test_a_case_from_before_tables_gets_them_for_the_artifacts_run_resolves(tmp_path: Path) -> None:
    """Through the real resolver: what ``run`` verifies is what the tasks name, and a derived artifact has tasks."""
    from pathlib import Path as _Path  # noqa: PLC0415

    from atoami.config import load_runtime_config  # noqa: PLC0415
    from atoami.core.resolver import resolve_case_tasks  # noqa: PLC0415
    from atoami.core.scheduler import _verify_task_artifacts  # noqa: PLC0415
    from atoami.runners.catalog import runner_accepted_artifact_types  # noqa: PLC0415
    from atoami.vocabulary import HostOS  # noqa: PLC0415
    from tests.mcp_evidence_harness import extracted_case  # noqa: PLC0415

    _, case_dir = extracted_case(tmp_path)
    shutil.rmtree(case_dir / "integrity")  # a case extracted before tables existed
    manifest = core_case.load_case_manifest(case_dir / "case.yaml", base_dir=case_dir.parent)
    resolution = resolve_case_tasks(
        manifest,
        load_runtime_config(_Path("config/config.yaml")),
        case_dir=case_dir,
        runner_artifact_types=runner_accepted_artifact_types(),
        platform=HostOS.WINDOWS,
    )
    named = {task.artifact_id for task in resolution.runnable_tasks}
    assert named
    _verify_task_artifacts(case_manifest=manifest, tasks=resolution.runnable_tasks, case_dir=case_dir)
    with_table = {path.stem for path in (case_dir / "integrity" / HOST_ID).glob("*.json")}
    assert with_table == named


def test_an_artifact_no_runner_reads_keeps_no_table_until_it_is_registered_again(tmp_path: Path) -> None:
    """A reference-only ``file_collection`` is not a task, so ``run`` never verifies it (docs/design/12): it stays whole-checked."""
    case_dir, _ = _cli_case(tmp_path, write_files(tmp_path / "first", FILES))
    _table_file(case_dir).unlink()
    context = make_context(case_dir.parent)
    body = _read(context, "a.txt")
    assert body["content"] == "alpha\n"
    assert not _table_file(case_dir).exists()


# --- extraction --------------------------------------------------------------------------------------------------------


def test_extraction_gives_every_derived_directory_a_table_and_records_each_files_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.mcp_evidence_harness import extracted_case  # noqa: PLC0415

    context, case_dir = extracted_case(tmp_path)
    manifest = core_case.load_case_manifest(case_dir / "case.yaml", base_dir=case_dir.parent)
    derived = [artifact for artifact in manifest.hosts[0].artifacts if artifact.type.value.endswith("_dir")]
    assert derived
    for artifact in derived:
        table = load_integrity_table(case_dir, HOST_ID, artifact.artifact_id)
        assert table is not None, artifact.artifact_id
        assert table.artifact_sha256 == artifact.sha256
        assert table.adds_up()
    assert not integrity_table_path(case_dir, HOST_ID, "disk_image-001").exists()

    extract_manifest = json.loads((case_dir / HOST_ID / "extracted" / "disk_image-001" / "extract_manifest.json").read_text(encoding="utf-8"))
    for volume in extract_manifest["volumes"]:
        for record in volume["derived_artifacts"]:
            table = load_integrity_table(case_dir, HOST_ID, record["artifact_id"])
            assert table is not None
            for recorded in record["files"]:
                assert recorded["sha256"] == table.files[recorded["relative_path"]]

    # Reading one extracted file checks that file alone.
    target = derived[0].artifact_id
    name = next(iter(load_integrity_table(case_dir, HOST_ID, target).files))  # type: ignore[union-attr]
    spy = _HashSpy(monkeypatch)
    ok(context, "read_evidence_file", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": target, "path": name, "encoding": "hex", "length": 16})
    assert spy.paths == [Path(name).name]


def test_pruning_extracted_files_keeps_the_table_and_a_read_then_says_the_files_are_gone(tmp_path: Path) -> None:
    from atoami.cli import main  # noqa: PLC0415
    from tests.mcp_evidence_harness import extracted_case  # noqa: PLC0415

    context, case_dir = extracted_case(tmp_path)
    before = integrity_table_path(case_dir, HOST_ID, "registry_dir-001").read_bytes()
    assert (
        main(
            [
                "prune-extracted",
                "--case-id",
                CASE_ID,
                "--cases-dir",
                str(case_dir.parent),
                "--host-id",
                HOST_ID,
                "--artifact-id",
                "disk_image-001",
                "--confirm",
            ]
        )
        == 0
    )
    assert integrity_table_path(case_dir, HOST_ID, "registry_dir-001").read_bytes() == before
    body = error(context, "read_evidence_file", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "registry_dir-001", "path": "SOFTWARE"})
    assert body["error_code"] == "E_EVIDENCE_NOT_MATERIALIZED"


# --- review rework: a table is hostile input, links keep their own row, and the cache never fails a registration ---------


@pytest.mark.parametrize("bad", ["\u2603", "ABCDEF" * 10 + "abcd", "g" * 64, "a" * 63, 7, None])
def test_a_table_with_a_malformed_hash_is_no_table(tmp_path: Path, bad: object) -> None:
    context, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)
    data = json.loads(_table_file(case_dir).read_text(encoding="utf-8"))
    next(entry for entry in data["entries"] if entry["kind"] == "file")["sha256"] = bad
    _table_file(case_dir).write_text(json.dumps(data), encoding="utf-8")
    assert load_integrity_table(case_dir, HOST_ID, ARTIFACT) is None
    assert _read(context, "d/b.txt")["content"] == "bravo needle\n"  # an unchanged artifact is still read, the whole is checked


def test_a_table_whose_artifact_hash_or_path_is_not_a_string_is_no_table(tmp_path: Path) -> None:
    _, case_dir, root = evidence_case(tmp_path, FILES)
    give_table(case_dir, root)
    original = json.loads(_table_file(case_dir).read_text(encoding="utf-8"))
    for key, value in (("artifact_sha256", 5), ("entries", [{"path": 3, "kind": "dir"}]), ("entries", [{"path": "\ud800", "kind": "dir"}])):
        broken = {**original, key: value}
        _table_file(case_dir).write_text(json.dumps(broken), encoding="utf-8")
        table = load_integrity_table(case_dir, HOST_ID, ARTIFACT)
        assert table is None or not table.adds_up()


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_an_artifact_containing_a_link_is_verified_whole_and_a_repointed_link_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A link's bytes can change with no entry of the table changing, so the table is not used where one exists (ADR-0041)."""
    context, case_dir, root = evidence_case(tmp_path, {"a.txt": "ALPHA", "b.txt": "BETA"})
    (root / "alias.txt").symlink_to("a.txt")
    manifest_path = case_dir / "case.yaml"  # the case records the artifact as it is with the link in it
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8").replace(_entry(case_dir).sha256, core_case._sha256_for_path(root)), encoding="utf-8"
    )
    give_table(case_dir, root)
    spy = _HashSpy(monkeypatch)
    assert _read(context, "b.txt")["content"] == "BETA"
    assert {"a.txt", "b.txt"} <= set(spy.paths)  # unrelated files were hashed too: the whole artifact was checked
    assert _read(context, "alias.txt")["content"] == "ALPHA"
    (root / "alias.txt").unlink()
    (root / "alias.txt").symlink_to("b.txt")
    assert _read_error(context, "alias.txt")["error_code"] == "E_INPUT_HASH_MISMATCH"
    assert _read_error(context, "a.txt")["error_code"] == "E_INPUT_HASH_MISMATCH"  # the artifact as a whole no longer matches


def test_a_failed_rescan_for_the_table_does_not_fail_add_or_replace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.cli import artifact_commands, main  # noqa: PLC0415

    def broken(_path: Path) -> list[object]:
        message = "disk went away"
        raise FileNotFoundError(message)

    monkeypatch.setattr(artifact_commands, "scan_tree", broken)
    case_dir, base = _cli_case(tmp_path, write_files(tmp_path / "first", FILES))  # add-artifact returned 0
    assert [artifact.artifact_id for artifact in _entry_list(case_dir)] == [ARTIFACT]
    assert not _table_file(case_dir).exists()
    second = write_files(tmp_path / "second", {"only.txt": "new\n"})
    assert main(["replace-artifact", *base, "--host-id", HOST_ID, "--artifact-id", ARTIFACT, "--path", str(second), "--confirm"]) == 0
    assert _entry(case_dir).sha256 == core_case._sha256_for_path(second)
    assert not _table_file(case_dir).exists()


def _entry_list(case_dir: Path) -> list[ArtifactEntry]:
    return core_case.load_case_manifest(case_dir / "case.yaml", base_dir=case_dir.parent).hosts[0].artifacts


# --- what counts as a link (ADR-0041) ----------------------------------------------------------------------------------


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_an_artifact_registered_through_a_link_to_its_directory_is_verified_whole(tmp_path: Path) -> None:
    from tests.mcp_harness import write_case  # noqa: PLC0415

    actual = write_files(tmp_path / "actual", {"a.txt": "ALPHA", "b.txt": "BETA"})
    (tmp_path / "linked-root").symlink_to(actual, target_is_directory=True)
    cases = tmp_path / "cases"
    from tests.mcp_evidence_harness import artifact_entry  # noqa: PLC0415

    entry = artifact_entry(ARTIFACT, "file_collection", tmp_path / "linked-root")
    case_dir = write_case(cases, CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [entry]}])
    context = make_context(cases)
    give_table(case_dir, tmp_path / "linked-root")
    assert _read(context, "a.txt")["content"] == "ALPHA"
    (actual / "b.txt").write_text("changed", encoding="utf-8")  # a file that is not read, behind the linked root
    assert _read_error(context, "a.txt")["error_code"] == "E_INPUT_HASH_MISMATCH"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_relative_cases_directory_with_a_link_inside_the_case_is_verified_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Through a real tool call: the case sits under a relative cases directory, the artifact path is absolute."""
    from atoami.mcp.context import McpContext  # noqa: PLC0415
    from tests.mcp_evidence_harness import artifact_entry  # noqa: PLC0415
    from tests.mcp_harness import write_case  # noqa: PLC0415

    cases = tmp_path / "cases"
    case_dir = write_case(cases, CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": []}])
    inside = write_files(case_dir / "inside", {"input/a.txt": "ALPHA", "input/b.txt": "BETA"})
    (case_dir / "bridge").symlink_to(inside, target_is_directory=True)
    root = case_dir / "bridge" / "input"
    entry = artifact_entry(ARTIFACT, "file_collection", root)
    write_case(cases, CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [entry]}])
    give_table(case_dir, root)
    monkeypatch.chdir(tmp_path)
    context = make_context(Path("cases"))
    assert isinstance(context, McpContext)
    assert _read(context, "a.txt")["content"] == "ALPHA"
    (inside / "input" / "b.txt").write_text("changed", encoding="utf-8")  # a file that is not read
    assert _read_error(context, "a.txt")["error_code"] == "E_INPUT_HASH_MISMATCH"


@pytest.mark.skipif(os.name == "nt", reason="Windows drops 'link/..' from a path before following the link, so this path does not exist there")
def test_an_artifact_path_with_dot_dot_after_a_link_is_verified_whole(tmp_path: Path) -> None:
    from tests.mcp_evidence_harness import artifact_entry  # noqa: PLC0415
    from tests.mcp_harness import write_case  # noqa: PLC0415

    cases = tmp_path / "cases"
    case_dir = write_case(cases, CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": []}])
    (case_dir / "deep" / "inner").mkdir(parents=True)
    write_files(case_dir / "deep", {"input/a.txt": "ALPHA", "input/b.txt": "BETA"})
    (case_dir / "bridge").symlink_to(case_dir / "deep" / "inner", target_is_directory=True)
    root = case_dir / "bridge" / ".." / "input"
    entry = artifact_entry(ARTIFACT, "file_collection", root)
    write_case(cases, CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [entry]}])
    give_table(case_dir, root)
    context = make_context(cases)
    assert _read(context, "a.txt")["content"] == "ALPHA"
    (case_dir / "deep" / "input" / "b.txt").write_text("changed", encoding="utf-8")  # a file that is not read
    assert _read_error(context, "a.txt")["error_code"] == "E_INPUT_HASH_MISMATCH"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_no_spelling_of_a_path_hides_a_link_and_a_clean_path_stays_eligible(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The answer errs only towards 'a link' (a whole verification), never towards missing one (ADR-0041)."""
    case_dir = tmp_path / "cases" / "IR-EV"
    write_files(case_dir / "inside", {"input/a.txt": "a", "plain/b.txt": "b"})
    (case_dir / "deep" / "inner").mkdir(parents=True)
    write_files(case_dir / "deep", {"input/a.txt": "a"})
    (case_dir / "bridge").symlink_to(case_dir / "inside", target_is_directory=True)
    (case_dir / "bridge2").symlink_to(case_dir / "deep" / "inner", target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    through_a_link = [
        case_dir / "bridge" / "input",
        Path("cases/IR-EV/bridge/input"),
        Path("cases/../cases/IR-EV/bridge/input"),
        Path("cases/IR-EV/./bridge//input"),
        case_dir / "bridge",  # the root itself
        case_dir / "bridge2" / ".." / "input",  # a '..' after a link leaves the target, not the case
        Path("cases/IR-EV/bridge2/../input"),
        case_dir / "bridge" / ".." / "input",  # '..' leads back out of the link to where it started: still through a link
        Path("cases/IR-EV/bridge/../inside/input"),
    ]
    for root in through_a_link:
        assert contains_link(root), root
    clean = [
        case_dir / "inside" / "input",
        Path("cases/IR-EV/inside/input"),
        Path("cases/../cases/IR-EV/inside/input"),  # '..' with no link: the table can be used
        case_dir / "inside" / "plain" / ".." / "input",
        case_dir / "deep" / "input",
    ]
    for root in clean:
        assert not contains_link(root), root
    (case_dir / "inside" / "input" / "ln").symlink_to("a.txt")  # a link below the root
    assert contains_link(case_dir / "inside" / "input")


def test_a_junction_counts_as_a_link_on_the_way_or_below(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = write_files(tmp_path / "tree", {"j/f.txt": "x"})
    assert not contains_link(root)
    fault_entries(monkeypatch, {root / "j": {"is_junction": lambda: True}})
    assert contains_link(root)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_dot_dot_that_leads_straight_back_out_of_a_link_is_still_through_the_link(tmp_path: Path) -> None:
    """realpath and abspath agree on ``case/bridge/../input`` when ``bridge`` points into ``case``; the link is still on the way."""
    from tests.mcp_evidence_harness import artifact_entry  # noqa: PLC0415
    from tests.mcp_harness import write_case  # noqa: PLC0415

    cases = tmp_path / "cases"
    case_dir = write_case(cases, CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": []}])
    (case_dir / "inside").mkdir()
    write_files(case_dir, {"input/a.txt": "ALPHA", "input/b.txt": "BETA"})
    (case_dir / "bridge").symlink_to(case_dir / "inside", target_is_directory=True)
    root = case_dir / "bridge" / ".." / "input"
    assert os.path.realpath(root) == os.path.abspath(root)  # noqa: PTH100 -- the case the previous rule could not see
    entry = artifact_entry(ARTIFACT, "file_collection", root)
    write_case(cases, CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [entry]}])
    give_table(case_dir, root)
    context = make_context(cases)
    assert _read(context, "a.txt")["content"] == "ALPHA"
    (case_dir / "input" / "b.txt").write_text("changed", encoding="utf-8")  # a file that is not read
    assert _read_error(context, "a.txt")["error_code"] == "E_INPUT_HASH_MISMATCH"
