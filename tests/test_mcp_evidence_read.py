# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``read_evidence_file`` (docs/mcp/06-evidence-access.md「read_evidence_file」「マルチバイト符号化での取得範囲」, 14.8 EVID)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from atoami.mcp.server import TOOLS
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, access_entries, artifact_entry, evidence_case, write_files
from tests.mcp_harness import error, make_context, ok, write_case

ARTIFACT = "file_collection-001"


def _read(context: Any, path: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return ok(context, "read_evidence_file", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "path": path, **arguments})


def _error(context: Any, path: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return error(context, "read_evidence_file", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "path": path, **arguments})


def test_a_text_file_is_returned_whole_with_the_hash_and_size_of_the_file(tmp_path: Path) -> None:
    data = b"line one\nline two\nline three\n"
    context, _, _ = evidence_case(tmp_path, {"a.txt": data})
    body = _read(context, "a.txt")
    assert (body["content"], body["encoding"], body["content_kind"], body["charset"]) == (data.decode(), "text", "text", "utf-8")
    assert (body["sha256"], body["size"]) == (hashlib.sha256(data).hexdigest(), len(data))
    assert (body["range"], body["truncated"], body["first_line"]) == ({"offset": 0, "length": len(data)}, False, 1)
    assert (body["content_trust"], body["artifact_id"], body["path"], body["warnings"]) == ("untrusted_evidence", ARTIFACT, "a.txt", [])


@pytest.mark.parametrize(
    ("data", "charset"),
    [
        (b"\xef\xbb\xbf" + "BOM 付き\n".encode(), "utf-8"),
        (b"\xff\xfe" + "hello\r\n".encode("utf-16le"), "utf-16le"),
        (b"\xfe\xff" + "hello\r\n".encode("utf-16be"), "utf-16be"),
        ("日本語のログ\r\n".encode("cp932"), "cp932"),
    ],
)
def test_every_recognised_encoding_is_decoded_without_its_byte_order_mark(tmp_path: Path, data: bytes, charset: str) -> None:
    context, _, _ = evidence_case(tmp_path, {"a.txt": data})
    body = _read(context, "a.txt")
    assert body["charset"] == charset
    assert not body["content"].startswith("﻿")
    assert body["content"].strip() == ("BOM 付き" if charset == "utf-8" else "hello" if "utf-16" in charset else "日本語のログ")


def test_the_first_line_of_a_range_that_starts_mid_file_is_counted_from_the_start(tmp_path: Path) -> None:
    data = b"one\ntwo\nthree\nfour\n"
    context, _, _ = evidence_case(tmp_path, {"a.txt": data})
    assert _read(context, "a.txt", offset=8)["first_line"] == 3
    assert _read(context, "a.txt", offset=10)["first_line"] == 3  # mid-line: the line the text starts in
    assert _read(context, "a.txt", offset=0)["first_line"] == 1


def test_utf16_lines_are_counted_as_characters_not_bytes(tmp_path: Path) -> None:
    data = b"\xff\xfe" + "a\nb\nc\n".encode("utf-16le")
    context, _, _ = evidence_case(tmp_path, {"a.txt": data})
    assert _read(context, "a.txt", offset=2 + 8)["first_line"] == 3
    assert _read(context, "a.txt", offset=2 + 4)["first_line"] == 2


def test_reading_in_chunks_reassembles_a_multibyte_file_exactly(tmp_path: Path) -> None:
    """A caller advances by the range it was given; no byte is skipped and no character is split."""
    text = "日本語のテキストログ。" * 8 + "tail"  # eight periods of 33 bytes: reads of 7 meet every position in one more than once
    data = text.encode()
    context, _, _ = evidence_case(tmp_path, {"a.txt": data})
    pieces, offset = [], 0
    adjusted_seen = False
    while offset < len(data):
        body = _read(context, "a.txt", offset=offset, length=7)
        adjusted_seen = adjusted_seen or "W_EVIDENCE_RANGE_ADJUSTED" in body["warnings"]
        assert body["range"]["offset"] <= offset
        pieces.append(body["content"])
        offset = body["range"]["offset"] + body["range"]["length"]
        assert body["range"]["length"] > 0
    assert "".join(pieces) == text
    assert adjusted_seen


def test_utf16_ranges_are_rounded_down_to_code_units_and_say_so(tmp_path: Path) -> None:
    data = b"\xff\xfe" + "abcdef".encode("utf-16le")
    context, _, _ = evidence_case(tmp_path, {"a.log": data})
    body = _read(context, "a.log", offset=3, length=4)
    assert body["range"] == {"offset": 2, "length": 4}
    assert body["content"] == "ab"
    assert body["warnings"] == ["W_EVIDENCE_RANGE_ADJUSTED"]


def test_a_range_that_would_split_a_surrogate_pair_stops_before_it(tmp_path: Path) -> None:
    data = b"\xff\xfe" + "a😀b".encode("utf-16le")
    context, _, _ = evidence_case(tmp_path, {"a.log": data})
    body = _read(context, "a.log", offset=0, length=len(data) - 2)  # ends after the high surrogate of the pair? no: before 'b'
    assert body["content"] == "a😀"
    cut = _read(context, "a.log", offset=0, length=6)  # BOM + 'a' + high surrogate
    assert cut["content"] == "a"
    assert cut["warnings"] == ["W_EVIDENCE_RANGE_ADJUSTED"]


def test_an_odd_length_utf16_file_reads_to_its_last_whole_unit_and_reports_the_stray_byte(tmp_path: Path) -> None:
    data = b"\xff\xfe" + "partial".encode("utf-16le") + b"\x41"
    context, _, _ = evidence_case(tmp_path, {"cut.log": data})
    body = _read(context, "cut.log")
    assert body["content"] == "partial"
    assert body["range"] == {"offset": 0, "length": len(data) - 1}
    assert set(body["warnings"]) == {"W_EVIDENCE_ODD_LENGTH_TAIL", "W_EVIDENCE_RANGE_ADJUSTED"}
    assert _read(context, "cut.log", encoding="hex", offset=len(data) - 1)["content"] == "41"


def test_bytes_that_are_not_valid_in_the_range_are_refused_not_replaced(tmp_path: Path) -> None:
    data = b"a" * 9000 + b"\xff\xfe\xfd" + b"b" * 10
    context, _, _ = evidence_case(tmp_path, {"late.txt": data})
    assert _read(context, "late.txt", length=100)["charset"] == "utf-8"
    body = _error(context, "late.txt", offset=8990, length=100)
    assert body["error_code"] == "E_EVIDENCE_DECODE_FAILED"
    assert body["details"] == {"byte_offset": 9000, "suggested_encoding": "hex"}


def test_a_binary_file_is_not_returned_as_text_and_the_way_out_is_named(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, {"x.bin": b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00"})
    body = _error(context, "x.bin")
    assert body["error_code"] == "E_EVIDENCE_BINARY_NOT_READABLE"
    assert body["details"] == {"parsed_by": [], "suggested_tool": None}


def test_a_binary_in_a_parsed_artifact_type_names_the_capability_and_a_call_that_can_be_made_as_is(tmp_path: Path) -> None:
    context, _, _ = evidence_case(
        tmp_path, {"Security.evtx": b"ElfFile\x00\x00\x00\x00\x00\x00"}, artifact_type="evtx_dir", artifact_id="evtx_dir-001"
    )
    body = error(context, "read_evidence_file", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "evtx_dir-001", "path": "Security.evtx"})
    details = body["details"]
    assert {entry["capability"] for entry in details["parsed_by"]} >= {"event_timeline"}
    suggestion = details["suggested_tool"]
    assert suggestion["tool"] == "query_records"
    assert suggestion["input"] == {
        "case_id": CASE_ID,
        "host_id": HOST_ID,
        "artifact_id": "evtx_dir-001",
        "capability": details["parsed_by"][0]["capability"],
    }


def test_a_binary_can_be_read_as_hex_up_to_the_hex_limit(tmp_path: Path) -> None:
    data = bytes(range(256))
    context, _, _ = evidence_case(tmp_path, {"x.bin": data})
    context.mcp_config.mcp.evidence_access.max_hex_bytes = 16
    body = _read(context, "x.bin", encoding="hex", offset=4)
    assert (body["encoding"], body["content"], body["first_line"]) == ("hex", data[4:20].hex(), None)
    assert (body["content_kind"], body["truncated"], body["warnings"]) == ("binary", True, ["W_EVIDENCE_TRUNCATED"])
    assert body["range"] == {"offset": 4, "length": 16}
    assert _error(context, "x.bin", encoding="hex", length=17)["error_code"] == "E_EVIDENCE_TOO_LARGE"
    assert _read(context, "x.bin", encoding="hex", length=16)["truncated"] is False


HEXDUMP_LINE = "{offset:016x}  {hexa}  |{chars}|"


def test_a_hexdump_has_the_documented_line_shape_with_file_offsets(tmp_path: Path) -> None:
    """KIND-028: 16 bytes a line, an extra space after the 8th byte, a short last line pads the hex area, offsets start at the requested offset."""
    data = bytes(range(0x20, 0x20 + 40)) + b"\x00\x7f\xff"
    context, _, _ = evidence_case(tmp_path, {"x.bin": data})

    body = _read(context, "x.bin", encoding="hexdump", offset=4, length=35)

    window = data[4:39]
    lines = body["content"].split("\n")
    assert len(lines) == 3
    assert lines[0] == "0000000000000004  24 25 26 27 28 29 2a 2b  2c 2d 2e 2f 30 31 32 33  |$%&'()*+,-./0123|"
    assert lines[2].startswith(f"{4 + 32:016x}  ")
    assert len(lines[1]) == len(lines[0])
    assert lines[2].index("|") == lines[0].index("|")
    assert lines[2].endswith("|" + "".join(chr(b) if 0x20 <= b <= 0x7E else "." for b in window[32:]) + "|")
    assert (body["encoding"], body["first_line"], body["content_kind"]) == ("hexdump", None, "binary")
    assert body["range"] == {"offset": 4, "length": 35}
    assert not body["truncated"]


def test_a_hexdump_shows_non_printable_bytes_as_dots_and_a_short_line_of_eight_or_fewer_bytes(tmp_path: Path) -> None:
    """KIND-028: 0x20 and 0x7E are shown, 0x1f and 0x7f are dots; fewer than nine bytes have no second group."""
    data = b"\x1f\x20A~\x7f\xff\x00z"
    context, _, _ = evidence_case(tmp_path, {"x.bin": data})

    content = _read(context, "x.bin", encoding="hexdump")["content"]

    assert content == "0000000000000000  1f 20 41 7e 7f ff 00 7a" + " " * 27 + "|. A~...z|"


def test_a_hexdump_of_an_empty_range_is_empty_and_a_hexdump_is_bounded_by_its_own_limit(tmp_path: Path) -> None:
    """KIND-028: the range at the end of the file is empty; ``length`` omitted stops at ``max_hexdump_bytes`` and is the only truncated case; a larger explicit ``length`` is refused."""
    data = bytes(range(256)) * 2
    context, _, _ = evidence_case(tmp_path, {"x.bin": data})
    context.mcp_config.mcp.evidence_access.max_hexdump_bytes = 48
    context.mcp_config.mcp.evidence_access.max_hex_bytes = 4096

    assert _read(context, "x.bin", encoding="hexdump", offset=len(data))["content"] == ""
    cut = _read(context, "x.bin", encoding="hexdump")
    assert (cut["range"], cut["truncated"], cut["warnings"]) == ({"offset": 0, "length": 48}, True, ["W_EVIDENCE_TRUNCATED"])
    assert len(cut["content"].split("\n")) == 3
    refused = _error(context, "x.bin", encoding="hexdump", length=49)
    assert (refused["error_code"], refused["details"]["limit"]) == ("E_EVIDENCE_TOO_LARGE", 48)
    exact = _read(context, "x.bin", encoding="hexdump", length=48)
    assert exact["truncated"] is False
    assert _read(context, "x.bin", encoding="hex", length=49)["truncated"] is False  # hex keeps its own limit


def test_the_default_hexdump_limit_is_16_kib() -> None:
    from atoami.config import McpEvidenceAccessConfig  # noqa: PLC0415

    assert McpEvidenceAccessConfig().max_hexdump_bytes == 16384


def test_the_odd_tail_byte_of_a_utf16_file_is_reachable_through_a_hexdump(tmp_path: Path) -> None:
    """KIND-028: the byte that no text range holds is in the hexdump."""
    data = b"\xff\xfe" + "ab".encode("utf-16le") + b"\x41"
    context, _, _ = evidence_case(tmp_path, {"cut.log": data})

    body = _read(context, "cut.log", encoding="hexdump", offset=len(data) - 1)

    assert body["content"].startswith(f"{len(data) - 1:016x}  41 ")
    assert body["content"].endswith("|A|")
    assert body["warnings"] == ["W_EVIDENCE_ODD_LENGTH_TAIL"]


def test_a_text_read_is_cut_at_the_read_limit_and_says_so_but_an_explicit_length_over_it_is_refused(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, {"a.txt": "abcdefghij" * 5})
    context.mcp_config.mcp.evidence_access.max_read_bytes = 20
    body = _read(context, "a.txt")
    assert (body["content"], body["truncated"], body["warnings"]) == ("abcdefghij" * 2, True, ["W_EVIDENCE_TRUNCATED"])
    refused = _error(context, "a.txt", length=21)
    assert (refused["error_code"], refused["details"]["limit"]) == ("E_EVIDENCE_TOO_LARGE", 20)
    assert _read(context, "a.txt", length=20)["truncated"] is False


def test_a_forced_encoding_overrides_the_verdict(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, {"x.bin": "日本語".encode("cp932") + b"\x80"})
    assert _error(context, "x.bin")["error_code"] == "E_EVIDENCE_BINARY_NOT_READABLE"
    body = _read(context, "x.bin", force_encoding="cp932", length=6)
    assert (body["charset"], body["content"]) == ("cp932", "日本語")
    assert _error(context, "x.bin", force_encoding="ebcdic")["error_code"] == "E_QUERY_INVALID_PARAM"


def test_a_path_that_another_artifact_of_the_host_holds_is_shown_and_not_read(tmp_path: Path) -> None:
    """ADR-0269: the answer to a path that is not in the asked artifact says where the same path is, and does not read it there."""
    asked = write_files(tmp_path / "evidence" / "derived_files-003", {"pid.2188.dmp": "a"})
    holder = write_files(tmp_path / "evidence" / "derived_files-021", {"pid.3316.dmp": "b"})
    case_dir = write_case(
        tmp_path / "cases",
        CASE_ID,
        hosts=[
            {
                "host_id": HOST_ID,
                "hostname": None,
                "os": "windows",
                "artifacts": [
                    artifact_entry("derived_files-003", "derived_files", asked),
                    artifact_entry("derived_files-021", "derived_files", holder),
                ],
            }
        ],
    )
    assert case_dir.exists()
    context = make_context(tmp_path / "cases")
    arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "derived_files-003", "path": "pid.3316.dmp"}
    failure = error(context, "read_evidence_file", arguments)
    assert failure["error_code"] == "E_EVIDENCE_NOT_FOUND"
    assert failure["details"] == {"artifact_id": "derived_files-003", "path": "pid.3316.dmp", "found_in": ["derived_files-021"]}
    assert error(context, "list_evidence_files", arguments)["details"]["found_in"] == ["derived_files-021"]
    assert ok(context, "read_evidence_file", {**arguments, "artifact_id": "derived_files-021"})["content"] == "b"


def test_requests_that_cannot_be_served_are_refused_by_what_is_wrong_with_them(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, {"d/a.txt": "x"})
    assert _error(context, "d")["error_code"] == "E_EVIDENCE_PATH_INVALID"
    assert _error(context, "../x")["error_code"] == "E_EVIDENCE_PATH_INVALID"
    missing = _error(context, "nope.txt")
    assert missing["error_code"] == "E_EVIDENCE_NOT_FOUND"
    assert missing["details"] == {"artifact_id": "file_collection-001", "path": "nope.txt"}
    assert _error(context, "d/a.txt", offset=5)["details"]["field"] == "offset"
    assert _error(context, "d/a.txt", offset=-1)["details"]["field"] == "offset"
    assert _error(context, "d/a.txt", length=-1)["details"]["field"] == "length"
    assert _read(context, "d/a.txt", offset=1)["content"] == ""


def test_a_changed_artifact_is_not_read(tmp_path: Path) -> None:
    context, _, root = evidence_case(tmp_path, {"a.txt": "before"})
    (root / "a.txt").write_text("after", encoding="utf-8")
    assert _error(context, "a.txt")["error_code"] == "E_INPUT_HASH_MISMATCH"


def test_the_result_conforms_to_its_output_schema(tmp_path: Path) -> None:
    context, _, _ = evidence_case(tmp_path, {"a.txt": "x"})
    schema = next(spec.result_model for spec in TOOLS if spec.name == "read_evidence_file").model_json_schema()
    Draft202012Validator(schema).validate(_read(context, "a.txt"))


def test_evidence_access_switched_off_refuses_a_read(tmp_path: Path) -> None:
    context, case_dir, _ = evidence_case(tmp_path, {"a.txt": "x"})
    context.mcp_config.mcp.evidence_access.enabled = False
    assert _error(context, "a.txt")["error_code"] == "E_EVIDENCE_ACCESS_DISABLED"
    assert access_entries(case_dir)[-1]["failure_phase"] == "access_denied"


def test_a_read_is_recorded_with_the_hash_the_range_and_the_arguments(tmp_path: Path) -> None:
    data = b"0123456789"
    context, case_dir, _ = evidence_case(tmp_path, {"a.txt": data})
    _read(context, "a.txt", offset=2, length=5)
    entry = access_entries(case_dir)[-1]
    assert (entry["event_type"], entry["result_status"], entry["failure_phase"], entry["requested_scope"]) == (
        "evidence_read",
        "success",
        None,
        "artifact",
    )
    assert (entry["artifact_id"], entry["relative_path"], entry["sha256"], entry["byte_range"]) == (
        ARTIFACT,
        "a.txt",
        hashlib.sha256(data).hexdigest(),
        "2+5",
    )
    assert entry["args"] == '{"offset":2,"length":5}'


@pytest.mark.parametrize(
    ("path", "arguments", "status", "phase", "code"),
    [
        ("../x", {}, "denied", "input_invalid", "E_EVIDENCE_PATH_INVALID"),
        ("nope.txt", {}, "error", "target_not_found", "E_EVIDENCE_NOT_FOUND"),
        ("b.bin", {}, "error", "read_failed", "E_EVIDENCE_BINARY_NOT_READABLE"),
        ("a.txt", {"length": 10**9}, "denied", "input_invalid", "E_EVIDENCE_TOO_LARGE"),
    ],
)
def test_a_refused_read_is_recorded_with_the_path_that_was_asked_for(
    tmp_path: Path, path: str, arguments: dict[str, Any], status: str, phase: str, code: str
) -> None:
    context, case_dir, _ = evidence_case(tmp_path, {"a.txt": "x", "b.bin": b"\x00\x01\x02\x03"})
    _error(context, path, **arguments)
    entry = access_entries(case_dir)[-1]
    assert (entry["event_type"], entry["result_status"], entry["failure_phase"], entry["error_code"]) == ("evidence_read", status, phase, code)
    assert (entry["relative_path"], entry["requested_artifact_id"], entry["sha256"]) == (path, ARTIFACT, None)


def test_an_integrity_failure_on_a_read_records_the_measured_hash(tmp_path: Path) -> None:
    context, case_dir, root = evidence_case(tmp_path, {"a.txt": "before"})
    (root / "a.txt").write_text("after", encoding="utf-8")
    body = _error(context, "a.txt")
    entry = access_entries(case_dir)[-1]
    assert (entry["failure_phase"], entry["sha256"]) == ("integrity_failed", body["details"]["actual_sha256"])


def test_a_file_that_is_the_whole_artifact_is_hashed_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The integrity check has just hashed the same bytes; the response reuses that value."""
    from atoami.mcp import evidence_target  # noqa: PLC0415
    from tests.mcp_evidence_harness import artifact_entry, write_files  # noqa: PLC0415
    from tests.mcp_harness import make_context, write_case  # noqa: PLC0415

    root = write_files(tmp_path / "evidence", {"disk.bin": b"abcdef"})
    cases = tmp_path / "cases"
    write_case(
        cases,
        CASE_ID,
        hosts=[
            {"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry("disk-001", "file_collection", root / "disk.bin")]}
        ],
    )
    context = make_context(cases)
    hashed: list[str] = []
    from atoami.core import case as core_case  # noqa: PLC0415

    real = core_case.sha256_of_file
    monkeypatch.setattr(core_case, "sha256_of_file", lambda path, check=None: (hashed.append("artifact"), real(path, check))[1])
    monkeypatch.setattr(evidence_target, "sha256_of_file", lambda _path: hashed.append("file") or "unexpected")
    body = ok(context, "read_evidence_file", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "disk-001", "path": "", "encoding": "hex"})
    assert body["sha256"] == hashlib.sha256(b"abcdef").hexdigest()
    assert hashed == ["artifact"]
