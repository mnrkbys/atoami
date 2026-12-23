# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""RecentFileCacheRunner: recentfilecache_entries read straight from ``RecentFileCache.bcf`` (RFC-001, RFC-002).

No real sample is in the repository, so every ``.bcf`` is written here from the layout in
docs/design/10-normalized-schema.md「recentfilecache_entries」, without calling the reader.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from atoami.config import load_runtime_config
from atoami.core.case import canonicalize_case_request
from atoami.core.failure import classify_runner_failure
from atoami.core.resolver import resolve_case_tasks
from atoami.runners.appcompat.recentfilecache import RecentFileCacheRunner
from atoami.runners.base import RunContext
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE, runner_accepted_artifact_types
from atoami.vocabulary import ArtifactType

RUNNER_NAME = "atoami.runners.appcompat.recentfilecache.RecentFileCacheRunner"
SIGNATURE = bytes([0xFE, 0xFF, 0xEE, 0xFF, 0x11, 0x22, 0x00, 0x00, 0x03, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00])


def _entry(path: str) -> bytes:
    return struct.pack("<I", len(path)) + path.encode("utf-16-le") + b"\x00\x00"


def _bcf(*paths: str, unknown: int = 0x1234ABCD) -> bytes:
    return SIGNATURE + struct.pack("<I", unknown) + b"".join(_entry(path) for path in paths)


def _context(tmp_path: Path) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="recentfilecache_dir-001",
        artifact_type=ArtifactType.RECENTFILECACHE_DIR,
        capability="recentfilecache_entries",
        output_dir=tmp_path / "out",
    )


def _run(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, object]]]:
    context = _context(tmp_path)
    db_path = RecentFileCacheRunner().run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "readback.json"
    RecentFileCacheRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=context.capability)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _directory(tmp_path: Path, files: dict[str, bytes]) -> Path:
    directory = tmp_path / "RecentFileCache"
    directory.mkdir()
    for name, data in files.items():
        (directory / name).parent.mkdir(parents=True, exist_ok=True)
        (directory / name).write_bytes(data)
    return directory


def test_paths_are_read_in_file_order_as_the_file_has_them(tmp_path: Path) -> None:
    """RFC-001: one row per path, `entry_index` from 0, lower case kept, no time and no action."""
    paths = ["c:\\windows\\system32\\cmd.exe", "c:\\users\\ユーザー\\evil.exe", "c:\\windows\\system32\\kernel32.dll"]

    context, rows = _run(tmp_path, _directory(tmp_path, {"RecentFileCache.bcf": _bcf(*paths)}))

    assert context.warnings == []
    assert [row["path"] for row in rows] == paths
    assert [row["entry_index"] for row in rows] == [0, 1, 2]
    assert {row["source_file"] for row in rows} == {"RecentFileCache.bcf"}
    assert {row["action"] for row in rows} == {None}
    assert {row["_source"] for row in rows} == {RUNNER_NAME}
    assert rows[0]["details"] == {"header_unknown": "0x1234abcd"}
    assert "timestamp" not in rows[0]


def test_a_header_only_file_completes_with_no_row(tmp_path: Path) -> None:
    """RFC-001: a well-formed file with no path is an empty cache, not a failure."""
    context, rows = _run(tmp_path, _directory(tmp_path, {"RecentFileCache.bcf": _bcf()}))

    assert rows == []
    assert context.warnings == []


def test_a_file_with_another_signature_is_not_read(tmp_path: Path) -> None:
    """RFC-001: the other readable file still gives its rows, and the bad one is one warning."""
    bad = bytes(16) + bytes(4) + _entry("c:\\x.exe")

    context, rows = _run(tmp_path, _directory(tmp_path, {"a/RecentFileCache.bcf": bad, "b/RecentFileCache.bcf": _bcf("c:\\ok.exe")}))

    assert [row["path"] for row in rows] == ["c:\\ok.exe"]
    assert [row["source_file"] for row in rows] == ["b/RecentFileCache.bcf"]
    assert len(context.warnings) == 1
    warning = context.warnings[0]
    assert warning.startswith("W_RECENTFILECACHE_UNREADABLE: capability=recentfilecache_entries source=" + RUNNER_NAME)
    assert "count=1 first=a/RecentFileCache.bcf" in warning
    assert "c:\\x.exe" not in warning


def test_an_entry_cut_off_by_the_end_keeps_the_rows_before_it(tmp_path: Path) -> None:
    """RFC-001: the length says more characters than the file has left."""
    data = _bcf("c:\\first.exe", "c:\\second.exe")[:-6]

    context, rows = _run(tmp_path, _directory(tmp_path, {"RecentFileCache.bcf": data}))

    assert [row["path"] for row in rows] == ["c:\\first.exe"]
    assert len(context.warnings) == 1
    assert "W_RECENTFILECACHE_UNREADABLE" in context.warnings[0]
    assert "bytes left" in context.warnings[0]


def test_warnings_are_one_per_reason_with_the_count(tmp_path: Path) -> None:
    files = {f"{index}/RecentFileCache.bcf": bytes(20) for index in range(3)}
    files["ok/RecentFileCache.bcf"] = _bcf("c:\\ok.exe")

    context, rows = _run(tmp_path, _directory(tmp_path, files))

    assert len(rows) == 1
    assert len(context.warnings) == 1
    assert "count=3 first=0/RecentFileCache.bcf" in context.warnings[0]


def test_a_single_file_is_read_whatever_its_name(tmp_path: Path) -> None:
    """RFC-002: a file input is the artifact itself; `source_file` is its file name."""
    artifact = tmp_path / "evidence.dat"
    artifact.write_bytes(_bcf("c:\\one.exe"))

    context, rows = _run(tmp_path, artifact)

    assert context.warnings == []
    assert [(row["path"], row["source_file"]) for row in rows] == [("c:\\one.exe", "evidence.dat")]


def test_a_directory_is_searched_recursively_for_bcf_in_any_case(tmp_path: Path) -> None:
    """RFC-002: only `*.bcf` files are read, whatever the case of the extension."""
    files = {"x/y/RECENTFILECACHE.BCF": _bcf("c:\\deep.exe"), "notes.txt": _bcf("c:\\ignored.exe")}

    _, rows = _run(tmp_path, _directory(tmp_path, files))

    assert [(row["path"], row["source_file"]) for row in rows] == [("c:\\deep.exe", "x/y/RECENTFILECACHE.BCF")]


def test_a_directory_without_a_bcf_file_is_input_not_found(tmp_path: Path) -> None:
    """RFC-002: a recentfilecache_dir that holds nothing to read is a collection mistake."""
    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
        _run(tmp_path, _directory(tmp_path, {"notes.txt": b"x"}))


def test_when_no_file_is_readable_the_task_fails_without_retry(tmp_path: Path) -> None:
    """RFC-002: 14.2「既定retryableの例外」: the bytes are the evidence and a re-run reads the same."""
    with pytest.raises(RuntimeError, match="E_PARSE_RECENTFILECACHE_INVALID") as raised:
        _run(tmp_path, _directory(tmp_path, {"a.bcf": b"garbage", "b.bcf": bytes(40)}))

    assert classify_runner_failure(str(raised.value)) == ("E_PARSE_RECENTFILECACHE_INVALID", False)


def test_the_runner_is_dispatched_without_a_tool_or_raw_output() -> None:
    spec = RUNNER_DISPATCH_TABLE[RUNNER_NAME]

    assert spec.required_tool_key is None
    assert spec.raw_output_paths == ()
    assert RecentFileCacheRunner.supported_artifact_types == (ArtifactType.RECENTFILECACHE_DIR,)


def test_another_artifact_type_is_rejected(tmp_path: Path) -> None:
    context = _context(tmp_path)
    context.artifact_type = ArtifactType.PREFETCH_DIR

    with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
        RecentFileCacheRunner().run(context=context, tool_path=None, artifact_path=tmp_path)


@pytest.mark.parametrize("platform", ["windows", "linux"])
def test_config_runs_it_on_both_platforms_for_a_windows_host(tmp_path: Path, platform: str) -> None:
    """5章: one in-process runner, no `run_on` restriction, since no tool or .NET runtime is involved."""
    artifact = _directory(tmp_path, {"RecentFileCache.bcf": _bcf()})
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-RFC",
            "name": "IR-RFC",
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [{"artifact_id": "recentfilecache_dir-001", "type": "recentfilecache_dir", "path": str(artifact)}],
                },
            ],
        },
        creation_operation_id="op-create",
    )

    resolved = resolve_case_tasks(
        manifest,
        load_runtime_config(Path("config/config.yaml")),
        case_dir=tmp_path,
        runner_artifact_types=runner_accepted_artifact_types(),
        platform=platform,
    )

    assert [task.runner_name for task in resolved.runnable_tasks if task.capability == "recentfilecache_entries"] == [RUNNER_NAME]
    assert resolved.skipped_tasks == []
