# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""File jobs against the operations that remove or replace what they read (docs/design/14-quality-and-ops.md 14.53: AFT-013, 013a, 013b).

Deleting an artifact, deleting the source of a derived artifact, ``extract`` and ``prune-extracted`` either refuse while a job
is active on what they would change, or take the finished jobs' directories with a definition they remove
(docs/design/07-job-scheduler.md「削除する操作との排他」「入力を消す・置き換える操作」). Jobs arrive through
``core.adhoc_jobs`` where only their state matters, and through acceptance and a real worker (with a stub ``yr``) where the
result must still be read afterwards.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.cli import main
from atoami.core.adhoc_jobs import accept_lock, create_job, job_dir, read_job, result_jsonl_path, update_job
from atoami.core.integrity import integrity_table_path
from atoami.mcp import adhoc_cyberchef, adhoc_derivation, adhoc_memory, adhoc_result
from atoami.mcp.evidence_target import open_target
from atoami.runners.memory.adhoc_worker import run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, extracted_case, give_table, write_files
from tests.mcp_harness import write_lock
from tests.test_adhoc_worker import ARTIFACT_ID as MEMORY_DIR_ID
from tests.test_adhoc_worker import HOST_ID as MEMORY_HOST_ID
from tests.test_derived_files_removal import _argv, _two_dumps
from tests.test_file_jobs import _failure, _fake_yr, _scan_line, _spawn_with, _with_tools

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

TOOL = "yara_x.scan"
RULES = 'rule hello { strings: $a = "MZ" condition: $a }'
EXTRACTED = "evtx_dir-001"


def _file_job(
    case_dir: Path, operation_id: str, artifact_id: str, *, host_id: str, finished: bool, path: str = "a.bin", operation: str = "adhoc_analysis"
) -> None:
    """A job that reads one file of ``artifact_id``: published a moment ago (active), or finished with a result."""
    with accept_lock(case_dir):
        create_job(
            case_dir,
            operation_id=operation_id,
            host_id=host_id,
            artifact_id=artifact_id,
            operation=operation,
            tool=TOOL,
            args={"rules": RULES},
            path=path,
        )
        if finished:
            now = datetime.now(UTC)
            update_job(case_dir, operation_id, started_at=now, finished_at=now, result_count=0, truncated=False)


def _tree(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


# --- AFT-013: the source of a dump, and the dump -----------------------------------------------------------------------


def test_deleting_a_dump_or_its_memory_image_takes_the_finished_jobs_of_the_dump_with_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-013: a finished file job on a ``derived_files`` goes with the dump, and with the ``memory_dir`` the dump came from."""
    case_dir = _two_dumps(tmp_path, monkeypatch)
    for operation_id, dump in (("op-f1", "derived_files-001"), ("op-f2", "derived_files-002")):
        _file_job(case_dir, operation_id, dump, host_id=MEMORY_HOST_ID, finished=True)

    assert main(_argv("delete-artifact", tmp_path, "--confirm", artifact_id="derived_files-001")) == 0

    assert not job_dir(case_dir, "op-f1").exists()
    assert job_dir(case_dir, "op-f2").exists()

    assert main(_argv("delete-artifact", tmp_path, "--confirm", artifact_id=MEMORY_DIR_ID)) == 0

    assert not job_dir(case_dir, "op-f2").exists()


@pytest.mark.parametrize("path", ["a.bin", ""], ids=["file", "whole-artifact"])
@pytest.mark.parametrize("delete", ["derived_files-001", MEMORY_DIR_ID])
def test_an_active_file_job_on_a_dump_refuses_the_deletion_of_the_dump_and_of_its_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], delete: str, path: str
) -> None:
    """AFT-013 / YRS-014: one active job refuses all of it, a directory scan (``path`` empty) included; nothing is deleted, and the job is left."""
    case_dir = _two_dumps(tmp_path, monkeypatch)
    _file_job(case_dir, "op-active", "derived_files-001", host_id=MEMORY_HOST_ID, finished=False, path=path)
    _file_job(case_dir, "op-done", "derived_files-001", host_id=MEMORY_HOST_ID, finished=True)
    before = (case_dir / "case.yaml").read_bytes()
    dumps_before = _tree(case_dir / MEMORY_HOST_ID / "dumped")
    capsys.readouterr()

    assert main(_argv("delete-artifact", tmp_path, "--confirm", artifact_id=delete)) == 1

    err = capsys.readouterr().err
    assert "E_STATE_CONFLICT_RUNNING" in err
    assert "op-active" in err
    assert (case_dir / "case.yaml").read_bytes() == before
    assert _tree(case_dir / MEMORY_HOST_ID / "dumped") == dumps_before
    assert job_dir(case_dir, "op-active").exists()
    assert job_dir(case_dir, "op-done").exists()


# --- AFT-013a: extract and prune-extracted, from both sides ------------------------------------------------------------------


def _extract(cases: Path, *extra: str) -> int:
    return main(
        [
            "extract",
            "--case-id",
            CASE_ID,
            "--cases-dir",
            str(cases),
            "--host-id",
            HOST_ID,
            "--artifact-id",
            "disk_image-001",
            "--profiles-dir",
            "config/extract_profiles",
            *extra,
        ]
    )


def _prune(cases: Path, *extra: str) -> int:
    return main(["prune-extracted", "--case-id", CASE_ID, "--cases-dir", str(cases), "--host-id", HOST_ID, *extra])


def _add_artifacts(case_dir: Path, tmp_path: Path) -> None:
    """Beside the extraction: an artifact registered by hand on the same host, and an extraction-shaped one on another host."""
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    collection = write_files(tmp_path / "evidence" / "hand", {"a.bin": b"MZ hand"})
    manifest["hosts"][0]["artifacts"].append(artifact_entry("file_collection-099", "file_collection", collection))
    other = write_files(tmp_path / "evidence" / "other-host", {"a.bin": b"MZ other"})
    other_entry = artifact_entry(EXTRACTED, "evtx_dir", other, metadata={"derived_from": {"artifact_id": "disk_image-009", "partition_key": "p1"}})
    manifest["hosts"].append({"host_id": "DC02", "hostname": None, "os": "windows", "artifacts": [other_entry]})
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


@pytest.mark.parametrize("path", ["Security.evtx", ""], ids=["file", "whole-artifact"])
@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(("extract",), id="reapply-the-profiles"),
        pytest.param(("extract", "--dry-run"), id="reapply-dry-run"),
        pytest.param(("extract", "--force", "--confirm"), id="force"),
        pytest.param(("extract", "--drop-adhoc", "--confirm"), id="drop-adhoc"),
        pytest.param(("extract", "--drop-adhoc", "--dry-run"), id="drop-adhoc-dry-run"),
        pytest.param(("extract", "--drop-path", "/Windows/x.evtx", "--confirm"), id="drop-path"),
        pytest.param(("prune", "--confirm"), id="prune"),
        pytest.param(("prune", "--dry-run"), id="prune-dry-run"),
    ],
)
def test_extract_and_prune_refuse_while_a_job_reads_an_extracted_file_and_change_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], argv: tuple[str, ...], path: str
) -> None:
    """AFT-013a / YRS-014: the refusal comes before the run reads or touches anything, the dry run included, for a directory scan too."""
    _, case_dir = extracted_case(tmp_path)
    cases = case_dir.parent
    _file_job(case_dir, "op-active", EXTRACTED, host_id=HOST_ID, finished=False, path=path)
    manifest, extracted = (case_dir / "case.yaml").read_bytes(), _tree(case_dir / HOST_ID / "extracted")
    job_before = read_job(case_dir, "op-active")
    capsys.readouterr()

    rc = _prune(cases, *argv[1:]) if argv[0] == "prune" else _extract(cases, *argv[1:])

    assert rc == 1
    err = capsys.readouterr().err
    assert "E_STATE_CONFLICT_RUNNING" in err
    assert "op-active" in err
    assert (case_dir / "case.yaml").read_bytes() == manifest
    assert _tree(case_dir / HOST_ID / "extracted") == extracted
    assert read_job(case_dir, "op-active") == job_before


def test_a_job_elsewhere_does_not_stop_an_extraction(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """AFT-013a: a job on another host's extraction, or on an artifact no extraction wrote, is not in the run's way."""
    _, case_dir = extracted_case(tmp_path)
    _add_artifacts(case_dir, tmp_path)
    _file_job(case_dir, "op-other-host", EXTRACTED, host_id="DC02", finished=False)
    _file_job(case_dir, "op-by-hand", "file_collection-099", host_id=HOST_ID, finished=False)
    capsys.readouterr()

    assert _extract(case_dir.parent, "--dry-run") == 0
    assert _prune(case_dir.parent, "--dry-run") == 0

    assert job_dir(case_dir, "op-other-host").exists()
    assert job_dir(case_dir, "op-by-hand").exists()


@pytest.mark.parametrize("operation", ["extract", "prune-extracted"])
def test_acceptance_refuses_an_extracted_artifact_while_extract_or_prune_holds_the_lock_whichever_host_it_runs_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """AFT-013a: the holder's ``operation`` decides, not its ``write_hosts`` (``[]``); an artifact no extraction wrote is accepted."""
    context, case_dir = extracted_case(tmp_path)
    _add_artifacts(case_dir, tmp_path)
    context = _with_tools(context, tmp_path, {"yara_x": "/tools/yr"})
    _spawn_with(monkeypatch, "idle")
    lock = write_lock(case_dir, operation=operation, write_hosts=[])

    def request(host_id: str, artifact_id: str, path: str) -> dict[str, Any]:
        return {"case_id": CASE_ID, "host_id": host_id, "artifact_id": artifact_id, "path": path, "tool": TOOL, "args": {"rules": RULES}}

    same_host = _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, request(HOST_ID, EXTRACTED, "Security.evtx")))
    other_host = _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, request("DC02", EXTRACTED, "a.bin")))
    by_hand = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, request(HOST_ID, "file_collection-099", "a.bin")).operation_id

    assert [failure.error_object.error_code for failure in (same_host, other_host)] == ["E_STATE_CONFLICT_RUNNING", "E_STATE_CONFLICT_RUNNING"]
    assert read_job(case_dir, by_hand)["artifact_id"] == "file_collection-099"
    assert [read_job(case_dir, name)["artifact_id"] for name in sorted(p.name for p in (case_dir / "adhoc").iterdir() if p.is_dir())] == [
        "file_collection-099"
    ]

    lock.unlink()
    accepted = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, request(HOST_ID, EXTRACTED, "Security.evtx")).operation_id
    assert read_job(case_dir, accepted)["artifact_id"] == EXTRACTED


# --- REF-010: a derivation reads an extracted file, and the chain goes with its root ----------------------------------------------

CHAIN_FIRST = "derived_files-901"
CHAIN_SECOND = "derived_files-902"


def _add_chain(case_dir: Path, tmp_path: Path) -> None:
    """Two ``derived_files`` hung from the extraction (the second from the first), and one from a memory image, which no extraction owns."""
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    artifacts = manifest["hosts"][0]["artifacts"]
    for name, source in ((CHAIN_FIRST, EXTRACTED), (CHAIN_SECOND, CHAIN_FIRST), ("derived_files-903", "memory_dir-001")):
        root = write_files(tmp_path / "evidence" / name, {"a.bin": b"MZ " + name.encode()})
        derived_from = {"artifact_id": source, "operation_id": "op-0", "tool": "carve.range", "args": {}}
        artifacts.append(artifact_entry(name, "derived_files", root, metadata={"derived_from": derived_from}))
        give_table(case_dir, root, name)
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


@pytest.mark.parametrize("source", [EXTRACTED, CHAIN_FIRST, CHAIN_SECOND], ids=["extracted", "chain-first", "chain-second"])
@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(("extract",), id="reapply-the-profiles"),
        pytest.param(("extract", "--dry-run"), id="reapply-dry-run"),
        pytest.param(("extract", "--drop-path", "/Windows/x.evtx", "--confirm"), id="drop-path"),
        pytest.param(("prune", "--confirm"), id="prune"),
    ],
)
def test_extract_and_prune_refuse_while_a_derivation_reads_an_extraction_or_a_derived_files_made_from_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], argv: tuple[str, ...], source: str
) -> None:
    """REF-010: the job is a derivation (``adhoc_derivation``) on the extraction or on any link of the chain made from it; the run changes nothing."""
    _, case_dir = extracted_case(tmp_path)
    _add_chain(case_dir, tmp_path)
    _file_job(case_dir, "op-active", source, host_id=HOST_ID, finished=False, operation="adhoc_derivation")
    manifest, extracted = (case_dir / "case.yaml").read_bytes(), _tree(case_dir / HOST_ID / "extracted")
    capsys.readouterr()

    rc = _prune(case_dir.parent, *argv[1:]) if argv[0] == "prune" else _extract(case_dir.parent, *argv[1:])

    assert rc == 1
    err = capsys.readouterr().err
    assert "E_STATE_CONFLICT_RUNNING" in err
    assert "op-active" in err
    assert (case_dir / "case.yaml").read_bytes() == manifest
    assert _tree(case_dir / HOST_ID / "extracted") == extracted


def test_a_job_on_a_derived_files_made_from_a_memory_image_does_not_stop_an_extraction(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """REF-010: the chain's root decides; a dump's ``derived_files`` has no extraction at its root."""
    _, case_dir = extracted_case(tmp_path)
    _add_chain(case_dir, tmp_path)
    _file_job(case_dir, "op-dump", "derived_files-903", host_id=HOST_ID, finished=False, operation="adhoc_derivation")
    capsys.readouterr()

    assert _extract(case_dir.parent, "--dry-run") == 0
    assert _prune(case_dir.parent, "--dry-run") == 0


def _carve(context: McpContext, artifact_id: str, path: str) -> Any:  # noqa: ANN401 -- the tool's result model
    arguments = {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        "artifact_id": artifact_id,
        "path": path,
        "tool": "carve.range",
        "args": {"offset": 0, "length": 1},
    }
    return adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(context, arguments)


@pytest.mark.parametrize("operation", ["extract", "prune-extracted"])
def test_acceptance_refuses_a_derivation_on_an_extraction_or_its_chain_while_extract_or_prune_holds_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """REF-010: ``carve.range`` on the extraction and on each link of the chain is refused; a dump's ``derived_files`` is accepted."""
    context, case_dir = extracted_case(tmp_path)
    _add_chain(case_dir, tmp_path)
    _spawn_with(monkeypatch, "idle")
    lock = write_lock(case_dir, operation=operation, write_hosts=[])

    for artifact_id, path in ((EXTRACTED, "Security.evtx"), (CHAIN_FIRST, "a.bin"), (CHAIN_SECOND, "a.bin")):
        failure = _failure(lambda artifact_id=artifact_id, path=path: _carve(context, artifact_id, path))
        assert failure.error_object.error_code == "E_STATE_CONFLICT_RUNNING"
    assert _carve(context, "derived_files-903", "a.bin").operation_id

    lock.unlink()
    assert _carve(context, EXTRACTED, "Security.evtx").operation_id
    assert _carve(context, CHAIN_SECOND, "a.bin").operation_id


@pytest.mark.parametrize("target", ["_analysis_target", "_derivation_target"])
def test_a_cyberchef_value_whose_source_is_an_extraction_is_refused_while_extract_holds_the_lock(tmp_path: Path, target: str) -> None:
    """REF-010: a value reads no file, but the extraction counts the job against its source (an analysis too) and the ``derived_files`` hangs from it."""
    context, case_dir = extracted_case(tmp_path)
    _add_chain(case_dir, tmp_path)
    lock = write_lock(case_dir, operation="extract", write_hosts=[])
    resolve = getattr(adhoc_cyberchef, target)

    for source in (EXTRACTED, CHAIN_SECOND):
        arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": source, "tool": "cyberchef.bake", "args": {"recipe": [], "input": "x"}}
        failure = _failure(lambda arguments=arguments: resolve(context, arguments))
        assert failure.error_object.error_code == "E_STATE_CONFLICT_RUNNING"

    lock.unlink()
    assert resolve(context, {**arguments, "artifact_id": CHAIN_SECOND}).artifact_id == CHAIN_SECOND


def test_a_damaged_row_of_another_artifact_does_not_stop_a_target_from_opening(tmp_path: Path) -> None:
    """REF-010 (review): the chain is read from every row of the host, so a row that is no mapping of a text id must not fail an ordinary one."""
    context, case_dir = extracted_case(tmp_path)
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    manifest["hosts"][0]["artifacts"] += [
        ["not", "a", "mapping"],
        {"artifact_id": ["a", "list"], "type": "file_collection"},
        {"artifact_id": {"k": 1}},
    ]
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")

    target = open_target(context, case_id=CASE_ID, host_id=HOST_ID, artifact_id=EXTRACTED)

    assert target.extraction_rooted


def _adhoc_extraction(case_dir: Path) -> str:
    """Extract by an ad-hoc pattern, which makes a ``file_collection`` of its own; returns its ``artifact_id``."""
    assert _extract(case_dir.parent, "--path", "/Windows/System32/winevt/Logs/*.evtx") == 0
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    return str(next(a["artifact_id"] for a in manifest["hosts"][0]["artifacts"] if a["type"] == "file_collection"))


def _add_dumped_chain(case_dir: Path, source: str, names: tuple[str, str] = (CHAIN_FIRST, CHAIN_SECOND)) -> list[str]:
    """Two ``derived_files`` as a carve job registers them: the first made from ``source``, the second from the first, each with a result and a finished job."""
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    for name, origin in zip(names, (source, names[0]), strict=True):
        root = write_files(case_dir / HOST_ID / "dumped" / origin / name, {"a.bin": b"MZ " + name.encode()})
        (root.parent / f"{name}.json").write_text("{}", encoding="utf-8")
        derived_from = {"artifact_id": origin, "operation_id": f"op-{name}", "tool": "carve.range", "args": {}}
        entry = artifact_entry(name, "derived_files", root, metadata={"path_base": "case_root", "derived_from": derived_from})
        entry["path"] = root.relative_to(case_dir).as_posix()
        manifest["hosts"][0]["artifacts"].append(entry)
        give_table(case_dir, root, name)
        write_files(case_dir / HOST_ID / name, {"result.txt": b"r"})
        _file_job(case_dir, f"op-{name}", name, host_id=HOST_ID, finished=True, operation="adhoc_derivation")
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return list(names)


def _chain_state(case_dir: Path, source: str) -> dict[str, bool]:
    ids = {a["artifact_id"] for a in yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))["hosts"][0]["artifacts"]}
    return {
        "definitions": ids >= {CHAIN_FIRST, CHAIN_SECOND},
        "no-definitions": not ids & {CHAIN_FIRST, CHAIN_SECOND},
        "dumped": (case_dir / HOST_ID / "dumped" / source).exists() or (case_dir / HOST_ID / "dumped" / CHAIN_FIRST).exists(),
        "results": (case_dir / HOST_ID / CHAIN_FIRST).exists() or (case_dir / HOST_ID / CHAIN_SECOND).exists(),
        "tables": integrity_table_path(case_dir, HOST_ID, CHAIN_FIRST).exists() or integrity_table_path(case_dir, HOST_ID, CHAIN_SECOND).exists(),
        "jobs": job_dir(case_dir, f"op-{CHAIN_FIRST}").exists() or job_dir(case_dir, f"op-{CHAIN_SECOND}").exists(),
    }


def test_a_definition_the_extraction_removes_takes_the_whole_derived_chain_below_it(tmp_path: Path) -> None:
    """REF-010: ``--drop-adhoc`` removes the pattern's ``file_collection``, and the ``derived_files`` made from it, and from those, go with their files, results and jobs."""
    _, case_dir = extracted_case(tmp_path)
    source = _adhoc_extraction(case_dir)
    _add_dumped_chain(case_dir, source)
    _file_job(case_dir, "op-kept", EXTRACTED, host_id=HOST_ID, finished=True, operation="adhoc_derivation")

    assert _extract(case_dir.parent, "--drop-adhoc", "--confirm") == 0

    assert _chain_state(case_dir, source) == {
        "definitions": False,
        "no-definitions": True,
        "dumped": False,
        "results": False,
        "tables": False,
        "jobs": False,
    }
    assert job_dir(case_dir, "op-kept").exists()


@pytest.mark.parametrize(
    "argv",
    [pytest.param(("prune", "--confirm"), id="prune-extracted"), pytest.param(("extract", "--force", "--confirm"), id="force-keeps-the-definition")],
)
def test_a_derived_chain_stays_when_the_definition_above_it_stays(tmp_path: Path, argv: tuple[str, ...]) -> None:
    """REF-010: ``prune-extracted`` and ``--force`` keep the definition, so the copies made from it and their jobs stay (``derived_from`` records the input's sha256)."""
    _, case_dir = extracted_case(tmp_path)
    source = _adhoc_extraction(case_dir)
    _add_dumped_chain(case_dir, source)

    rc = _prune(case_dir.parent, *argv[1:]) if argv[0] == "prune" else _extract(case_dir.parent, *argv[1:])

    assert rc == 0
    assert _chain_state(case_dir, source) == {
        "definitions": True,
        "no-definitions": False,
        "dumped": True,
        "results": True,
        "tables": True,
        "jobs": True,
    }


_CHAIN_FILES_GONE = {"definitions": True, "no-definitions": False, "dumped": False, "results": False, "tables": False, "jobs": False}
_CHAIN_GONE = {"definitions": False, "no-definitions": True, "dumped": False, "results": False, "tables": False, "jobs": False}


def test_a_derived_files_that_only_names_the_disk_as_its_source_is_not_an_extraction_and_survives_an_extraction(tmp_path: Path) -> None:
    """REF-010 (review): a CyberChef value's ``derived_files`` names the disk image, without ``partition_key``; ``extract`` neither owns it nor drops its chain."""
    _, case_dir = extracted_case(tmp_path)
    source = _adhoc_extraction(case_dir)
    _add_dumped_chain(case_dir, source)
    independent = ("derived_files-911", "derived_files-912")
    _add_dumped_chain(case_dir, "disk_image-001", independent)

    assert _extract(case_dir.parent, "--drop-adhoc", "--confirm") == 0

    assert _chain_state(case_dir, source) == _CHAIN_GONE
    ids = {a["artifact_id"] for a in yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))["hosts"][0]["artifacts"]}
    assert set(independent) <= ids
    assert (case_dir / HOST_ID / "dumped" / "disk_image-001" / independent[0] / "a.bin").is_file()
    assert (case_dir / HOST_ID / "dumped" / independent[0] / independent[1] / "a.bin").is_file()
    assert all(job_dir(case_dir, f"op-{name}").exists() for name in independent)


def test_a_publication_that_fails_after_the_files_went_leaves_definitions_that_delete_artifact_removes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REF-010 (ADR-0201, the user's decision): the order is ``delete-artifact``'s, files before the commit; a failed commit loses the copies, not the definitions."""
    _, case_dir = extracted_case(tmp_path)
    source = _adhoc_extraction(case_dir)
    _add_dumped_chain(case_dir, source)

    def fail_case_save(*_args: object, **_kwargs: object) -> None:
        msg = "injected case save failure"
        raise RuntimeError(msg)

    with monkeypatch.context() as failing:
        failing.setattr("atoami.core.case.save_case_manifest", fail_case_save)
        assert _extract(case_dir.parent, "--drop-adhoc", "--confirm") == 1

    assert _chain_state(case_dir, source) == _CHAIN_FILES_GONE
    for artifact_id in (CHAIN_SECOND, CHAIN_FIRST):
        assert (
            main(
                [
                    "delete-artifact",
                    "--case-id",
                    CASE_ID,
                    "--cases-dir",
                    str(case_dir.parent),
                    "--host-id",
                    HOST_ID,
                    "--artifact-id",
                    artifact_id,
                    "--confirm",
                ]
            )
            == 0
        )
    assert _chain_state(case_dir, source)["no-definitions"]


class _CrashError(Exception):
    """Stands for the process dying between the publication's directory swap and its ``case.yaml`` commit."""


def test_the_recovery_of_an_interrupted_publication_drops_the_definitions_of_the_derived_chain_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REF-010: the files went before the swap; the next ``extract`` rebuilds the definitions and drops those whose root is gone."""
    _, case_dir = extracted_case(tmp_path)
    source = _adhoc_extraction(case_dir)
    _add_dumped_chain(case_dir, source)
    with monkeypatch.context() as crashed:

        def die(*_args: object, **_kwargs: object) -> None:
            raise _CrashError

        crashed.setattr("atoami.cli.extract_command.commit_case_manifest", die)
        crashed.setattr("atoami.cli.extract_command._restore_publication_backup", lambda *_args, **_kwargs: None)
        with pytest.raises(_CrashError):
            _extract(case_dir.parent, "--drop-adhoc", "--confirm")
    assert _chain_state(case_dir, source) == _CHAIN_FILES_GONE

    assert _extract(case_dir.parent) == 0

    assert _chain_state(case_dir, source) == _CHAIN_GONE


# --- AFT-013b: what a finished job's result becomes ---------------------------------------------------------------------------


def _finished_job(context: McpContext, case_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, artifact_id: str, path: str) -> str:
    """Accept a job on ``artifact_id`` and run its worker (a stub ``yr`` that matches once) to completion; returns its ``operation_id``."""
    yr, _argvfile = _fake_yr(
        tmp_path,
        monkeypatch,
        {"output": [_scan_line([{"identifier": "hello", "tags": [], "strings": [{"identifier": "$a", "offset": 0, "match": "MZ"}]}])]},
    )
    context = _with_tools(context, tmp_path, {"yara_x": str(yr)})
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        operation_id = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(
            context,
            {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact_id, "path": path, "tool": TOOL, "args": {"rules": RULES}},
        ).operation_id
    end = run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=30.0,
        max_rows=100,
    )
    assert end.error_code is None
    return operation_id


def _result(context: McpContext, operation_id: str) -> dict[str, Any]:
    return adhoc_result.GET_MEMORY_PLUGIN_RESULT_TOOL.handler(context, {"case_id": CASE_ID, "operation_id": operation_id}).model_dump()


@pytest.mark.parametrize(
    "argv",
    [pytest.param(("prune", "--confirm"), id="prune-extracted"), pytest.param(("extract", "--force", "--confirm"), id="force-keeps-the-definition")],
)
def test_a_finished_job_survives_a_run_that_keeps_the_definition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...]) -> None:
    """AFT-013b: ``prune-extracted`` and ``extract --force`` leave the job directory, and the result reads the same rows and ``input.sha256``."""
    context, case_dir = extracted_case(tmp_path)
    operation_id = _finished_job(context, case_dir, tmp_path, monkeypatch, EXTRACTED, "Security.evtx")
    before = _result(context, operation_id)

    rc = _prune(case_dir.parent, *argv[1:]) if argv[0] == "prune" else _extract(case_dir.parent, *argv[1:])

    assert rc == 0
    assert job_dir(case_dir, operation_id).exists()
    after = _result(context, operation_id)
    assert after["items"] == before["items"]
    assert after["input"] == before["input"]
    assert after["items"] == [
        {"_row": 0, "path": "Security.evtx", "rule": "hello", "tags": None, "meta": None, "pattern": "$a", "offset": 0, "match": "MZ"}
    ]


def test_a_finished_job_goes_with_a_definition_the_extraction_removes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-013b: withdrawing every ad-hoc pattern removes the artifact they made, and that artifact's job directories; the others keep theirs."""
    pattern = "/Windows/System32/winevt/Logs/*.evtx"
    context, case_dir = extracted_case(tmp_path)
    assert _extract(case_dir.parent, "--path", pattern) == 0
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    entry = next(a for a in manifest["hosts"][0]["artifacts"] if a["type"] == "file_collection")
    root = case_dir / entry["path"]
    adhoc_file = next(p.relative_to(root).as_posix() for p in sorted(root.rglob("*")) if p.is_file())
    gone = _finished_job(context, case_dir, tmp_path, monkeypatch, entry["artifact_id"], adhoc_file)
    kept = _finished_job(context, case_dir, tmp_path, monkeypatch, EXTRACTED, "Security.evtx")

    assert _extract(case_dir.parent, "--drop-adhoc", "--confirm") == 0

    assert not job_dir(case_dir, gone).exists()
    assert job_dir(case_dir, kept).exists()
    assert not result_jsonl_path(case_dir, gone).exists()
    failure = _failure(lambda: _result(context, gone))
    assert failure.error_object.error_code == "E_ADHOC_RESULT_DELETED"
    assert _result(context, kept)["items"]


def test_an_extraction_that_cannot_remove_a_jobs_directory_does_not_remove_the_definition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AFT-013b (review): the sweep comes before the removal is published and refuses the run when a directory will not go."""
    pattern = "/Windows/System32/winevt/Logs/*.evtx"
    context, case_dir = extracted_case(tmp_path)
    assert _extract(case_dir.parent, "--path", pattern) == 0
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    entry = next(a for a in manifest["hosts"][0]["artifacts"] if a["type"] == "file_collection")
    root = case_dir / entry["path"]
    adhoc_file = next(p.relative_to(root).as_posix() for p in sorted(root.rglob("*")) if p.is_file())
    operation_id = _finished_job(context, case_dir, tmp_path, monkeypatch, entry["artifact_id"], adhoc_file)
    monkeypatch.setattr("atoami.core.adhoc_jobs.delete_job_dir", lambda *_args, **_kwargs: False)
    before = (case_dir / "case.yaml").read_bytes()
    extracted = _tree(case_dir / HOST_ID / "extracted")
    capsys.readouterr()

    assert _extract(case_dir.parent, "--drop-adhoc", "--confirm") == 1

    assert "E_STATE_CONFLICT_RUNNING" in capsys.readouterr().err
    assert (case_dir / "case.yaml").read_bytes() == before
    assert _tree(case_dir / HOST_ID / "extracted") == extracted
    assert job_dir(case_dir, operation_id).exists()
    assert _result(context, operation_id)["items"]


def test_an_extraction_refused_by_its_own_staging_checks_keeps_the_jobs_of_the_artifacts_it_keeps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AFT-013b (review): a run that fails a check of its staged output keeps its definitions, so it must not have consumed their results."""
    pattern = "/Windows/System32/winevt/Logs/*.evtx"
    context, case_dir = extracted_case(tmp_path)
    assert _extract(case_dir.parent, "--path", pattern) == 0
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    entry = next(a for a in manifest["hosts"][0]["artifacts"] if a["type"] == "file_collection")
    root = case_dir / entry["path"]
    adhoc_file = next(p.relative_to(root).as_posix() for p in sorted(root.rglob("*")) if p.is_file())
    operation_id = _finished_job(context, case_dir, tmp_path, monkeypatch, entry["artifact_id"], adhoc_file)

    def refuse(*_args: object, **_kwargs: object) -> None:
        msg = "E_EXTRACT_HASH_MISMATCH: a staged file differs from the recorded one"
        raise RuntimeError(msg)

    monkeypatch.setattr("atoami.extract.reconcile.verify_reextraction_hashes", refuse)
    before = (case_dir / "case.yaml").read_bytes()
    capsys.readouterr()

    assert _extract(case_dir.parent, "--drop-adhoc", "--confirm") == 1

    assert "E_EXTRACT_HASH_MISMATCH" in capsys.readouterr().err
    assert (case_dir / "case.yaml").read_bytes() == before
    assert job_dir(case_dir, operation_id).exists()
    assert _result(context, operation_id)["items"]
