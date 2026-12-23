# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""RecycleBinRunner: recycle_bin_entries read straight from ``$I`` and ``INFO2`` files (RCB-001 to RCB-003).

The three ``$I`` v2 files of the reference host matched the layout byte for byte, but they hold a person's
paths, so every input here is written from the layout in docs/design/10-normalized-schema.md
「recycle_bin_entries」 without calling the reader. No ``INFO2`` sample exists; those files are synthetic too.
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
from atoami.runners.base import RunContext
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE, runner_accepted_artifact_types
from atoami.runners.recycle_bin.recycle_bin import RecycleBinRunner
from atoami.vocabulary import ArtifactType

RUNNER_NAME = "atoami.runners.recycle_bin.recycle_bin.RecycleBinRunner"
SID = "S-1-5-21-1111111111-2222222222-3333333333-1000"
OTHER_SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"

#: 2026-03-24T02:50:02.229...Z as a FILETIME, and the same instant in epoch milliseconds.
DELETED = 134_187_942_022_290_000
DELETED_ISO = "2026-03-24T02:50:02.229000Z"
DELETED_MS = 1_774_320_602_229


def _utf16(text: str, size: int | None = None) -> bytes:
    data = text.encode("utf-16-le") + b"\x00\x00"
    return data if size is None else data.ljust(size, b"\x00")


def _i_v1(path: str, *, size: int = 1234, deleted: int = DELETED) -> bytes:
    return struct.pack("<QQQ", 1, size, deleted) + _utf16(path, 520)


def _i_v2(path: str, *, size: int = 1234, deleted: int = DELETED) -> bytes:
    body = _utf16(path)
    return struct.pack("<QQQI", 2, size, deleted, len(body) // 2) + body


def _info2_record(path: str, *, index: int, drive: int = 2, deleted: int = DELETED, size: int = 4096, ansi: bytes | None = None) -> bytes:
    ansi_path = (path.encode("cp932") + b"\x00") if ansi is None else ansi
    record = ansi_path.ljust(260, b"\x00") + struct.pack("<IIQI", index, drive, deleted, size) + _utf16(path, 520)
    assert len(record) == 800
    return record


def _info2(*records: bytes, record_size: int = 800) -> bytes:
    header = struct.pack("<IIIII", 5, 0, 0, record_size, 0)
    return header + b"".join(records)


def _context(tmp_path: Path) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="recycle_bin_dir-001",
        artifact_type=ArtifactType.RECYCLE_BIN_DIR,
        capability="recycle_bin_entries",
        output_dir=tmp_path / "out",
    )


def _run(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, object]]]:
    context = _context(tmp_path)
    db_path = RecycleBinRunner().run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "readback.json"
    RecycleBinRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=context.capability)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _directory(tmp_path: Path, files: dict[str, bytes]) -> Path:
    directory = tmp_path / "bin"
    directory.mkdir()
    for name, data in files.items():
        (directory / name).parent.mkdir(parents=True, exist_ok=True)
        (directory / name).write_bytes(data)
    return directory


def _by_file(rows: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    return {str(row["source_file"]): row for row in rows}


def test_i_versions_one_and_two_are_read_at_their_layouts(tmp_path: Path) -> None:
    """RCB-001: both versions give the original path, size and deletion time; the content name is `$R…`."""
    files = {f"{SID}/$IAAAAAA.txt": _i_v1("C:\\Users\\jdoe\\old.txt"), f"{SID}/$IBBBBBB.日本語": _i_v2("C:\\Users\\jdoe\\メモ.日本語", size=77)}

    context, rows = _run(tmp_path, _directory(tmp_path, files))

    assert context.warnings == []
    by_file = _by_file(rows)
    v1 = by_file[f"{SID}/$IAAAAAA.txt"]
    assert (v1["original_path"], v1["size"], v1["format"]) == ("C:\\Users\\jdoe\\old.txt", 1234, "$I v1")
    assert (v1["timestamp"], v1["timestamp_unix_ms"], v1["action"]) == (DELETED_ISO, DELETED_MS, "DELETE")
    assert (v1["sid"], v1["content_name"], v1["record_offset"]) == (SID, "$RAAAAAA.txt", 0)
    assert (v1["record_index"], v1["drive_number"], v1["details"]) == (None, None, None)
    v2 = by_file[f"{SID}/$IBBBBBB.日本語"]
    assert (v2["original_path"], v2["size"], v2["format"], v2["content_name"]) == ("C:\\Users\\jdoe\\メモ.日本語", 77, "$I v2", "$RBBBBBB.日本語")
    assert {row["_source"] for row in rows} == {RUNNER_NAME}


def test_a_zero_filetime_is_a_null_time_and_the_row_stays(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, _directory(tmp_path, {f"{SID}/$IAAAAAA": _i_v2("C:\\x", deleted=0)}))

    assert len(rows) == 1
    assert (rows[0]["timestamp"], rows[0]["timestamp_unix_ms"]) == (None, None)


def test_a_path_ends_at_its_first_nul_character(tmp_path: Path) -> None:
    data = struct.pack("<QQQ", 1, 1, DELETED) + _utf16("C:\\keep", 520)[:30] + _utf16("junk after the nul")
    data = data.ljust(544, b"\x00")

    _, rows = _run(tmp_path, _directory(tmp_path, {f"{SID}/$IAAAAAA": data}))

    assert rows[0]["original_path"] == "C:\\keep"


def test_unreadable_i_files_are_one_warning_per_reason_and_the_others_are_read(tmp_path: Path) -> None:
    """RCB-001: version 3 and a short file are not read; the folder `$I` is an ordinary one."""
    files = {
        f"{SID}/$IGOOD01": _i_v2("C:\\good"),
        f"{SID}/$IVERS03": struct.pack("<QQQ", 3, 1, DELETED) + bytes(20),
        f"{SID}/$IVERS04": struct.pack("<QQQ", 4, 1, DELETED) + bytes(20),
        f"{SID}/$ISHORT1": b"\x02\x00\x00",
        f"{SID}/$IFOLDER": _i_v2("C:\\Users\\jdoe\\a folder"),
    }

    context, rows = _run(tmp_path, _directory(tmp_path, files))

    assert sorted(str(row["source_file"]) for row in rows) == [f"{SID}/$IFOLDER", f"{SID}/$IGOOD01"]
    assert len(context.warnings) == 2
    assert all(w.startswith("W_RECYCLE_BIN_UNREADABLE: capability=recycle_bin_entries source=" + RUNNER_NAME) for w in context.warnings)
    version_warning = next(w for w in context.warnings if "version other than 1 and 2" in w)
    assert "count=2 first=" + f"{SID}/$IVERS03" in version_warning
    assert "C:\\good" not in "".join(context.warnings)


def test_info2_records_are_read_at_their_layout(tmp_path: Path) -> None:
    """RCB-002: several 800-byte records; content name `D<drive><index><extension>`."""
    first = _info2_record("C:\\Documents and Settings\\jdoe\\JONES.TXT", index=1)
    second = _info2_record("D:\\tools\\noext", index=2, drive=3, size=512)

    context, rows = _run(tmp_path, _directory(tmp_path, {f"{SID}/INFO2": _info2(first, second)}))

    assert context.warnings == []
    assert [(row["record_index"], row["drive_number"], row["record_offset"]) for row in rows] == [(1, 2, 20), (2, 3, 820)]
    assert [(row["original_path"], row["size"], row["format"]) for row in rows] == [
        ("C:\\Documents and Settings\\jdoe\\JONES.TXT", 4096, "INFO2"),
        ("D:\\tools\\noext", 512, "INFO2"),
    ]
    assert [row["content_name"] for row in rows] == ["DC1.TXT", "DD2"]
    assert {row["sid"] for row in rows} == {SID}
    assert (rows[0]["timestamp"], rows[0]["action"]) == (DELETED_ISO, "DELETE")
    assert rows[0]["details"] == {"ansi_path": "C:\\Documents and Settings\\jdoe\\JONES.TXT".encode("cp932").hex()}


def test_an_info2_record_with_a_cleared_ansi_path_is_still_a_row(tmp_path: Path) -> None:
    record = _info2_record("C:\\gone.txt", index=7, ansi=b"\x00" + b"junk")

    _, rows = _run(tmp_path, _directory(tmp_path, {"Recycler/INFO2": _info2(record)}))

    assert len(rows) == 1
    assert rows[0]["original_path"] == "C:\\gone.txt"
    assert rows[0]["details"] == {"ansi_path": "", "ansi_path_cleared": True}


def test_an_info2_with_a_cut_off_last_record_keeps_the_records_before_it(tmp_path: Path) -> None:
    whole = _info2_record("C:\\one.txt", index=1)
    data = _info2(whole, _info2_record("C:\\two.txt", index=2))[:-100]

    context, rows = _run(tmp_path, _directory(tmp_path, {f"{SID}/INFO2": data}))

    assert [row["original_path"] for row in rows] == ["C:\\one.txt"]
    assert len(context.warnings) == 1
    assert "cut off by the end of the file (700 bytes left)" in context.warnings[0]


def test_an_info2_with_another_record_length_is_not_read(tmp_path: Path) -> None:
    """RCB-002: the Windows 95/98/ME layout (280 bytes) has not been examined."""
    files = {f"{SID}/INFO2": _info2(bytes(280), record_size=280), f"{OTHER_SID}/$IGOOD01": _i_v2("C:\\ok")}

    context, rows = _run(tmp_path, _directory(tmp_path, files))

    assert [row["source_file"] for row in rows] == [f"{OTHER_SID}/$IGOOD01"]
    assert len(context.warnings) == 1
    assert "record length 280" in context.warnings[0]


def test_info2_with_no_record_is_an_empty_bin(tmp_path: Path) -> None:
    context, rows = _run(tmp_path, _directory(tmp_path, {f"{SID}/INFO2": _info2()}))

    assert rows == []
    assert context.warnings == []


def test_the_sid_is_the_parent_directory_only_when_it_looks_like_one(tmp_path: Path) -> None:
    """RCB-003: the layouts the profile, a hand collection and a single user's folder can produce."""
    files = {
        f"{SID}/$IAAAAAA": _i_v2("C:\\a"),
        f"{OTHER_SID}/$IAAAAAA": _i_v2("C:\\b"),
        "loose/$IAAAAAA": _i_v2("C:\\c"),
        "$IFLAT01": _i_v2("C:\\d"),
        f"{SID}/$RAAAAAA": b"content, not read",
        f"{SID}/desktop.ini": b"[.ShellClassInfo]",
    }

    context, rows = _run(tmp_path, _directory(tmp_path, files))

    assert context.warnings == []
    assert {str(row["source_file"]): row["sid"] for row in rows} == {
        f"{SID}/$IAAAAAA": SID,
        f"{OTHER_SID}/$IAAAAAA": OTHER_SID,
        "loose/$IAAAAAA": None,
        "$IFLAT01": None,
    }
    assert {row["action"] for row in rows} == {"DELETE"}


def test_matching_the_names_ignores_case(tmp_path: Path) -> None:
    files = {f"{SID}/$iaaaaaa": _i_v2("C:\\a"), f"{OTHER_SID}/info2": _info2(_info2_record("C:\\b", index=1))}

    _, rows = _run(tmp_path, _directory(tmp_path, files))

    assert sorted(str(row["format"]) for row in rows) == ["$I v2", "INFO2"]


def test_a_single_management_file_is_the_input(tmp_path: Path) -> None:
    """RCB-003: the parent directory of a single file still names the SID; `source_file` is the file name."""
    sid_dir = tmp_path / SID
    sid_dir.mkdir()
    artifact = sid_dir / "$IAAAAAA.doc"
    artifact.write_bytes(_i_v2("C:\\one.doc"))

    _, rows = _run(tmp_path, artifact)

    assert [(row["source_file"], row["sid"], row["content_name"]) for row in rows] == [("$IAAAAAA.doc", SID, "$RAAAAAA.doc")]


def test_a_directory_without_management_files_is_an_empty_bin(tmp_path: Path) -> None:
    """RCB-003: an empty Recycle Bin is normal, not `E_INPUT_NOT_FOUND`."""
    context, rows = _run(tmp_path, _directory(tmp_path, {f"{SID}/desktop.ini": b"x", f"{SID}/$RAAAAAA": b"x"}))

    assert rows == []
    assert context.warnings == []


def test_when_no_management_file_is_readable_the_task_fails_without_retry(tmp_path: Path) -> None:
    """RCB-003."""
    files = {f"{SID}/$IAAAAAA": b"junk", f"{SID}/INFO2": b"tiny"}

    with pytest.raises(RuntimeError, match="E_PARSE_RECYCLE_BIN_INVALID") as raised:
        _run(tmp_path, _directory(tmp_path, files))

    assert classify_runner_failure(str(raised.value)) == ("E_PARSE_RECYCLE_BIN_INVALID", False)


def test_a_missing_input_is_input_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
        _run(tmp_path, tmp_path / "absent")


def test_the_runner_is_dispatched_without_a_tool_or_raw_output() -> None:
    spec = RUNNER_DISPATCH_TABLE[RUNNER_NAME]

    assert spec.required_tool_key is None
    assert spec.raw_output_paths == ()
    assert RecycleBinRunner.supported_artifact_types == (ArtifactType.RECYCLE_BIN_DIR,)


def test_another_artifact_type_is_rejected(tmp_path: Path) -> None:
    context = _context(tmp_path)
    context.artifact_type = ArtifactType.PREFETCH_DIR

    with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
        RecycleBinRunner().run(context=context, tool_path=None, artifact_path=tmp_path)


@pytest.mark.parametrize("platform", ["windows", "linux"])
def test_config_runs_it_on_both_platforms_for_a_windows_host(tmp_path: Path, platform: str) -> None:
    artifact = _directory(tmp_path, {})
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-RCB",
            "name": "IR-RCB",
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [{"artifact_id": "recycle_bin_dir-001", "type": "recycle_bin_dir", "path": str(artifact)}],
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

    assert [task.runner_name for task in resolved.runnable_tasks if task.capability == "recycle_bin_entries"] == [RUNNER_NAME]
    assert resolved.skipped_tasks == []
