# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ``outlook.attachment`` derivation (docs/mcp/06-evidence-access.md「Outlookの添付の書き出し」, ADR-0309) over a made-up message.

The arguments need no Juntei. The jobs use the pinned one and skip without it.
"""

from __future__ import annotations

import hashlib
import json
import stat
import sys
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.core.adhoc_jobs import job_dir
from atoami.mcp import adhoc_derivation
from atoami.runners.files import outlook_attachment, outlook_attachment_job
from atoami.runners.memory.adhoc import AdhocJobFailure, AdhocParamError
from atoami.runners.memory.adhoc_worker import run_adhoc_job
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, give_table, make_context, write_case, write_files
from tests.msg_files import msg_file
from tests.test_juntei_real_tool import _TOOL
from tests.test_mcp_adhoc_memory import _dispatched, _spawn_with
from tests.test_sevenzip_list import _records_text, _status

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

needs_juntei = pytest.mark.skipif(not _TOOL.is_file(), reason="juntei is not installed")

ARTIFACT = "file_collection-001"
PAYLOAD = b"made-up attachment\n" * 500
OTHER = b"another one"
MESSAGE = msg_file(subject="a subject of the test", attachments=(("invoice.exe", PAYLOAD), ("other.txt", OTHER), ("copy.bin", PAYLOAD)))


def _case(tmp_path: Path, data: bytes = MESSAGE) -> tuple[McpContext, Path]:
    root = write_files(tmp_path / "evidence", {"mail/m.msg": data})
    case_dir = write_case(
        tmp_path / "cases",
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry(ARTIFACT, "file_collection", root)]}],
    )
    give_table(case_dir, root, ARTIFACT)
    tools_yaml = tmp_path / "tools.yaml"
    tools_yaml.write_text(yaml.safe_dump({"tools": {"juntei": str(_TOOL)}}), encoding="utf-8")
    return replace(make_context(tmp_path / "cases"), tools_config_path=tools_yaml), case_dir


def _run(context: McpContext, case_dir: Path, monkeypatch: pytest.MonkeyPatch, sha256: str, **extra: Any) -> str:  # noqa: ANN401
    request = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "path": "mail/m.msg", "tool": "outlook.attachment"}
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        spec = adhoc_derivation.START_ADHOC_DERIVATION_TOOL
        operation_id = _dispatched(spec, context, request | {"args": {"sha256": sha256}} | extra).operation_id
    run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=120.0,
        max_rows=1,
    )
    return operation_id


def _derived(case_dir: Path) -> list[Path]:
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    return [case_dir / a["path"] for a in manifest["hosts"][0]["artifacts"] if a["type"] == "derived_files"]


@pytest.mark.parametrize("args", [None, {}, {"sha256": "ab"}, {"sha256": "g" * 64}, {"sha256": "a" * 64, "path": "x"}])
def test_args_are_one_sha256(args: object) -> None:
    with pytest.raises(AdhocParamError):
        outlook_attachment.validate_args("outlook.attachment", args)


@needs_juntei
def test_only_the_named_attachment_is_registered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)
    sha256 = hashlib.sha256(PAYLOAD).hexdigest()

    operation_id = _run(context, case_dir, monkeypatch, sha256.upper())

    assert _status(context, operation_id).state == "completed"
    (root,) = _derived(case_dir)
    files = {path.name: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    assert files == {f"{sha256}.exe": PAYLOAD}
    (row,) = json.loads(root.with_suffix(".json").read_text(encoding="utf-8"))["rows"]
    assert (row["filename"], row["attachment_index"], row["item_id"], row["occurrences"], row["length"]) == ("invoice.exe", 0, "0", 2, len(PAYLOAD))
    # The other attachments Juntei wrote are gone, and no record holds what the mail says.
    assert not (job_dir(case_dir, operation_id) / outlook_attachment.WORK_DIR).exists()
    assert not [path for path in case_dir.rglob("*") if path.is_file() and path.read_bytes() == OTHER]
    assert "a subject of the test" not in _records_text(case_dir)


@needs_juntei
def test_a_hash_the_file_does_not_hold_registers_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)

    operation_id = _run(context, case_dir, monkeypatch, "0" * 64)

    status = _status(context, operation_id)
    assert (status.state, status.error_code) == ("failed", "E_ADHOC_DUMP_NOTHING_WRITTEN")
    assert _derived(case_dir) == []
    assert not (job_dir(case_dir, operation_id) / outlook_attachment.WORK_DIR).exists()


@needs_juntei
def test_attachments_over_max_bytes_register_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)

    operation_id = _run(context, case_dir, monkeypatch, hashlib.sha256(OTHER).hexdigest(), max_bytes=100)

    status = _status(context, operation_id)
    assert (status.state, status.error_code) == ("failed", "E_ADHOC_DUMP_TOO_LARGE")
    assert _derived(case_dir) == []
    assert not (job_dir(case_dir, operation_id) / outlook_attachment.WORK_DIR).exists()


@needs_juntei
def test_a_file_that_is_not_outlook_is_unparseable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path, b"not a message at all")

    operation_id = _run(context, case_dir, monkeypatch, "0" * 64)

    assert _status(context, operation_id).error_code == "E_ADHOC_INPUT_UNPARSEABLE"
    assert _derived(case_dir) == []


@pytest.mark.parametrize("report", [b"", b'{"Table":"Attachments","SHA256":"%s"}\nnot json\n'])
def test_an_incomplete_report_publishes_nothing(tmp_path: Path, report: bytes) -> None:
    sha256 = hashlib.sha256(OTHER).hexdigest()
    extracted, files = tmp_path / "attachments", tmp_path / "files"
    extracted.mkdir()
    files.mkdir()
    (extracted / f"{sha256}.txt").write_bytes(OTHER)
    (tmp_path / "outlook.jsonl").write_bytes(report.replace(b"%s", sha256.encode()))

    with pytest.raises(AdhocJobFailure) as caught:
        outlook_attachment_job._publish(extracted, tmp_path / "outlook.jsonl", files, sha256)  # noqa: SLF001

    assert caught.value.error_code == "E_ADHOC_INPUT_UNPARSEABLE"
    assert list(files.iterdir()) == []


@needs_juntei
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_the_work_directory_is_the_owners_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)
    modes: list[int] = []
    publish = outlook_attachment_job._publish  # noqa: SLF001

    def look(extracted: Path, *rest: Any) -> dict[str, Any]:  # noqa: ANN401
        modes.extend(stat.S_IMODE(path.stat().st_mode) for path in (extracted.parent, extracted))
        return publish(extracted, *rest)

    monkeypatch.setattr(outlook_attachment_job, "_publish", look)

    _run(context, case_dir, monkeypatch, hashlib.sha256(OTHER).hexdigest())

    assert modes == [0o700, 0o700]
