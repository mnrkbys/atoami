# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``search_strings`` over the text files of an artifact (docs/mcp/06-evidence-access.md「テキストのファイル」, SRS-001/002/007/011/013/014/018).

The files are real, in a real case; ripgrep is the installed one (or ``ATOAMI_RG``) and these tests are skipped, saying so, where there is none.
"""

from __future__ import annotations

import hashlib
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from atoami.mcp.server import TOOLS
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, access_entries, artifact_entry, evidence_case, installed_rg, with_rg, write_files
from tests.mcp_harness import error, make_context, ok, write_case

ARTIFACT = "file_collection-001"
pytestmark = pytest.mark.skipif(installed_rg() is None, reason="ripgrep is not installed (setup-tools install --tool rg, or set ATOAMI_RG)")

SCRIPT = "line 1\nline 2\n$c = New-Object Net.WebClient\nInvoke-WebRequest http://x\nline 5\nline 6\nline 7\n"


def _case(tmp_path: Path, files: dict[str, bytes | str]) -> tuple[Any, Path, Path]:
    context, case_dir, root = evidence_case(tmp_path, files)
    return with_rg(context, tmp_path), case_dir, root


def _call(pattern: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "pattern": pattern, **arguments}


def _search(server: Any, pattern: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- see _call
    return ok(server, "search_strings", _call(pattern, **arguments))


def _error(server: Any, pattern: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- see _call
    return error(server, "search_strings", _call(pattern, **arguments))


def _drain(server: Any, pattern: str, **arguments: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- see _call
    items: list[dict[str, Any]] = []
    cursor = None
    for _ in range(500):
        body = _search(server, pattern, **arguments, **({"cursor": cursor} if cursor else {}))
        items += body["items"]
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            return items
    pytest.fail("paging did not terminate")


# --- the lines and their context ------------------------------------------------------------------------


def test_a_match_comes_with_its_line_its_offset_its_context_and_the_hash_of_the_file(tmp_path: Path) -> None:
    context, _, _ = _case(tmp_path, {"Temp/update.ps1": SCRIPT})

    body = _search(context, "Invoke-WebRequest")

    assert body["content_trust"] == "untrusted_evidence"
    assert body["warnings"] == []
    assert (body["scanned_bytes"], body["page"]["next_cursor"]) == (len(SCRIPT), None)
    assert "skipped_binary" not in body
    [item] = body["items"]
    assert item == {
        "kind": "line",
        "artifact_id": ARTIFACT,
        "path": "Temp/update.ps1",
        "sha256": hashlib.sha256(SCRIPT.encode()).hexdigest(),
        "offset": SCRIPT.index("Invoke"),
        "line": 4,
        "text": "Invoke-WebRequest http://x",
        "context_before": ["line 2", "$c = New-Object Net.WebClient"],
        "context_after": ["line 5", "line 6"],
    }


def test_case_is_ignored_unless_asked_otherwise_and_context_is_adjustable(tmp_path: Path) -> None:
    context, _, _ = _case(tmp_path, {"a.txt": SCRIPT})

    assert len(_search(context, "invoke-webrequest")["items"]) == 1
    assert _search(context, "invoke-webrequest", ignore_case=False)["items"] == []
    item = _search(context, "Invoke-WebRequest", context=0)["items"][0]
    assert (item["context_before"], item["context_after"]) == ([], [])
    assert len(_search(context, "Invoke-WebRequest", context=10)["items"][0]["context_before"]) == 3


def test_overlapping_matches_each_keep_their_own_context(tmp_path: Path) -> None:
    context, _, _ = _case(tmp_path, {"a.txt": "a\nHIT 1\nHIT 2\nb\nc\n"})

    first, second = _search(context, "HIT", context=2)["items"]

    assert first["context_before"] == ["a"]
    assert first["context_after"] == ["HIT 2", "b"]
    assert second["context_before"] == ["a", "HIT 1"]
    assert second["context_after"] == ["b", "c"]


def test_a_literal_is_not_a_pattern_and_a_regex_is(tmp_path: Path) -> None:
    context, _, _ = _case(tmp_path, {"a.txt": "a.b\naxb\nHIT\n"})

    assert [item["text"] for item in _search(context, "a.b")["items"]] == ["a.b"]
    assert [item["text"] for item in _search(context, "a.b", regex=True)["items"]] == ["a.b", "axb"]
    assert [item["text"] for item in _search(context, "^HIT$", regex=True)["items"]] == ["HIT"]


def test_crlf_lines_match_at_their_end_and_a_lone_cr_is_not_a_line_end(tmp_path: Path) -> None:
    """SRS-002."""
    context, _, _ = _case(tmp_path, {"crlf.txt": b"one\r\nHIT\r\nthree\r\n", "cr.txt": b"one\rHIT\rthree\r"})

    crlf = _search(context, "^HIT$", regex=True, path="crlf.txt")["items"]
    assert [(item["line"], item["text"]) for item in crlf] == [(2, "HIT")]
    # The whole file is one line: ``\r`` is part of it. (ripgrep's CRLF mode lets ``^`` and ``$`` match beside a lone ``\r``, so an anchored
    # expression can still match inside that line; the item is the whole line.)
    [lone] = _search(context, "HIT", path="cr.txt")["items"]
    assert (lone["line"], lone["offset"]) == (1, 0)
    assert lone["text"].startswith("one\rHIT\rthree")
    # ripgrep's CRLF mode refuses a ``\r`` in an expression, which is refused before any file is read.
    assert _error(context, r"HIT\rthree", regex=True, path="cr.txt")["error_code"] == "E_QUERY_INVALID_PARAM"


def test_files_in_other_encodings_are_searched_with_the_offsets_of_the_file(tmp_path: Path) -> None:
    """SRS-001: the offset of a line is where it begins in the file, whatever the charset; a BOM is not part of the first line."""
    lines = ["first", "needle in the second", "third"]
    context, _, _ = _case(
        tmp_path,
        {
            "u16.log": b"\xff\xfe" + "\r\n".join(lines).encode("utf-16le"),
            "u16be.log": b"\xfe\xff" + "\n".join(lines).encode("utf-16be"),
            "u16nobom.log": "\n".join(lines).encode("utf-16le"),
            "sjis.txt": "\r\n".join(["日本語", "needle は日本語", "end"]).encode("cp932"),
            "bom.txt": b"\xef\xbb\xbf" + "\n".join(lines).encode(),
            "plain.txt": "\n".join(lines).encode(),
        },
    )

    items = _search(context, "needle")["items"]

    assert [item["path"] for item in items] == ["bom.txt", "plain.txt", "sjis.txt", "u16.log", "u16be.log", "u16nobom.log"]
    assert [item["line"] for item in items] == [2] * 6
    assert [item["text"] for item in items] == ["needle in the second", "needle in the second", "needle は日本語", *["needle in the second"] * 3]
    assert [item["offset"] for item in items] == [3 + 6, 6, 8, 2 + 2 * 7, 2 + 2 * 6, 2 * 6]


def test_a_glob_and_a_path_limit_the_files_searched(tmp_path: Path) -> None:
    context, _, _ = _case(tmp_path, {"a/x.ps1": "hit\n", "a/x.txt": "hit\n", "b/y.ps1": "hit\n"})

    assert [item["path"] for item in _search(context, "hit", glob="**/*.ps1")["items"]] == ["a/x.ps1", "b/y.ps1"]
    assert [item["path"] for item in _search(context, "hit", glob="a/*")["items"]] == ["a/x.ps1", "a/x.txt"]
    assert [item["path"] for item in _search(context, "hit", path="b/y.ps1")["items"]] == ["b/y.ps1"]
    assert _search(context, "hit", path="b/none.ps1")["items"] == []


def test_a_glob_that_breaks_the_path_convention_is_refused(tmp_path: Path) -> None:
    context, _, _ = _case(tmp_path, {"a.txt": "x"})

    assert _error(context, "xyz", glob="../*")["error_code"] == "E_EVIDENCE_PATH_INVALID"


def test_a_very_long_line_is_matched_whole_and_only_the_returned_copy_is_cut(tmp_path: Path) -> None:
    """SRS-002."""
    context, _, _ = _case(tmp_path, {"a.txt": "x" * 2100 + "NEEDLE\n" + "y" * 2100 + "\n"})

    body = _search(context, "NEEDLE")

    [item] = body["items"]
    assert len(item["text"]) == 2000
    assert len(item["context_after"][0]) == 2000
    assert body["warnings"] == ["W_EVIDENCE_TRUNCATED"]
    assert _search(context, "^x{2000}$", regex=True)["items"] == []


# --- paging and the byte budget -----------------------------------------------------------------------------


def test_paging_by_limit_gives_every_line_once_with_the_absolute_line_numbers_and_contexts(tmp_path: Path) -> None:
    text = "".join(f"row {n}{' HIT' if n % 3 == 0 else ''}\n" for n in range(40))
    context, _, _ = _case(tmp_path, {"a.txt": text})
    whole = _search(context, "HIT", limit=200)["items"]

    paged = _drain(context, "HIT", limit=2)

    assert paged == whole
    assert [item["line"] for item in whole] == [n + 1 for n in range(40) if n % 3 == 0]
    assert whole[3]["context_before"] == ["row 7", "row 8"]


def test_the_scan_stops_at_the_byte_limit_inside_a_file_and_the_cursor_goes_on_from_that_line(tmp_path: Path) -> None:
    """SRS-011."""
    context, _, _ = _case(tmp_path, {"a.txt": "hit\n" * 10, "b.txt": "hit\n" * 10})
    reference = _search(context, "hit", limit=200)["items"]
    context.mcp_config.mcp.evidence_access.search.max_scan_bytes = 45

    body = _search(context, "hit")

    assert body["scanned_bytes"] == 44
    assert [item["path"] for item in body["items"]].count("b.txt") == 1
    assert body["page"]["next_cursor"] is not None
    assert body["warnings"] == []
    assert _drain(context, "hit") == reference


def test_the_pages_of_a_small_budget_add_up_to_the_unbounded_result(tmp_path: Path) -> None:
    """SRS-011: a limit that is not reached still ends the page at the budget; the pages give no line twice and none are lost."""
    files = {f"f{n}.txt": "".join(f"{n}-{m} HIT {m}\n" for m in range(12)) for n in range(4)} | {"z.bin": b"\x00" * 50, "zz.txt": "HIT end\n"}
    context, _, _ = _case(tmp_path, files)
    reference = _search(context, "HIT", limit=200)["items"]
    assert len(reference) == 4 * 12 + 1

    for budget in (30, 64, 100, 500):
        context.mcp_config.mcp.evidence_access.search.max_scan_bytes = budget
        assert _drain(context, "HIT") == reference, budget


def test_a_line_longer_than_the_budget_is_read_whole_when_it_is_the_first_of_a_page(tmp_path: Path) -> None:
    """SRS-011: otherwise the cursor would never get past it."""
    context, _, _ = _case(tmp_path, {"a.txt": "x" * 8192 + " HIT\nHIT second\n", "b.txt": "HIT in b\n"})
    context.mcp_config.mcp.evidence_access.search.max_scan_bytes = 4096

    first = _search(context, "HIT")

    assert [item["line"] for item in first["items"]] == [1]
    assert first["scanned_bytes"] > 4096
    assert first["page"]["next_cursor"] is not None
    assert [(item["path"], item["line"]) for item in _drain(context, "HIT")] == [("a.txt", 1), ("a.txt", 2), ("b.txt", 1)]


def test_a_line_the_budget_cuts_in_two_is_not_matched_and_starts_the_next_page(tmp_path: Path) -> None:
    context, _, _ = _case(tmp_path, {"a.txt": "ok\nHIT\n"})
    context.mcp_config.mcp.evidence_access.search.max_scan_bytes = 6  # "ok\nHIT"

    first = _search(context, "HIT")

    assert first["items"] == []
    assert first["page"]["next_cursor"] is not None
    assert [item["line"] for item in _drain(context, "HIT")] == [2]


def test_a_regex_reads_a_binary_file_and_the_budget_counts_it(tmp_path: Path) -> None:
    """SRS-007, RXB-001: ADR-0188 -- the first line of a page is read whole beyond the budget, and nothing is skipped."""
    context, _, _ = _case(tmp_path, {"a.bin": b"\x00" * 30, "b.txt": "HIT\n", "c.bin": b"\x01\x00" * 10})
    context.mcp_config.mcp.evidence_access.search.max_scan_bytes = 25

    first = _search(context, "HIT", regex=True)

    assert first["items"] == []
    assert first["scanned_bytes"] == 30
    assert first["page"]["next_cursor"] is not None
    assert [item["path"] for item in _drain(context, "HIT", regex=True)] == ["b.txt"]
    assert first["warnings"] == []
    assert "skipped_binary" not in first


def test_a_search_that_skipped_no_binary_file_carries_neither_warning_nor_key(tmp_path: Path) -> None:
    context, _, _ = _case(tmp_path, {"a.txt": "HIT\n"})

    body = _search(context, "HIT", regex=True)

    assert body["warnings"] == []
    assert "skipped_binary" not in body


# --- ranges ------------------------------------------------------------------------------------------------


def test_a_range_of_a_text_file_gives_the_lines_that_begin_in_it(tmp_path: Path) -> None:
    """SRS-018."""
    text = "aaa HIT\nbbb HIT\nccc HIT\nddd HIT\n"  # the lines begin at 0, 8, 16, 24
    context, _, _ = _case(tmp_path, {"a.txt": text})

    def found(**range_: int) -> list[int]:
        return [item["offset"] for item in _drain(context, "HIT", path="a.txt", **range_)]

    assert found(offset_from=0, offset_to=100) == [0, 8, 16, 24]
    assert found(offset_from=8, offset_to=16) == [8, 16]
    assert found(offset_from=9, offset_to=16) == [16]  # a line that begins before the range is not in it, matches inside it or not
    assert found(offset_from=9, offset_to=23) == [16]
    assert found(offset_from=1, offset_to=7) == []
    assert found(offset_from=25, offset_to=1000) == []
    assert found(offset_from=24, offset_to=24) == [24]


def test_a_range_gives_the_same_line_numbers_and_context_as_the_whole_file(tmp_path: Path) -> None:
    text = "".join(f"line {n}\n" for n in range(30)) + "HIT\n" + "tail\n" * 3
    context, _, _ = _case(tmp_path, {"a.txt": text})
    whole = _search(context, "HIT", path="a.txt")["items"]

    ranged = _search(context, "HIT", path="a.txt", offset_from=text.index("HIT"), offset_to=text.index("HIT"))["items"]

    assert ranged == whole
    assert whole[0]["line"] == 31
    assert whole[0]["context_before"] == ["line 28", "line 29"]


# --- verification, the deadline and the log -------------------------------------------------------------------


def test_a_changed_artifact_is_not_searched(tmp_path: Path) -> None:
    """SRS-013."""
    context, _, root = _case(tmp_path, {"a.txt": "before"})
    (root / "a.txt").write_text("after", encoding="utf-8")

    assert _error(context, "after")["error_code"] == "E_INPUT_HASH_MISMATCH"


def test_without_an_artifact_every_readable_artifact_of_the_host_is_searched(tmp_path: Path) -> None:
    first = write_files(tmp_path / "evidence" / "one", {"a.txt": "hit one\n"})
    second = write_files(tmp_path / "evidence" / "two", {"b.txt": "hit two\n"})
    image = write_files(tmp_path / "evidence" / "img", {"disk.raw": "hit in the image\n"})
    gone = tmp_path / "evidence" / "gone"
    cases = tmp_path / "cases"
    artifacts = [
        artifact_entry("file_collection-002", "file_collection", second),
        artifact_entry("file_collection-001", "file_collection", first),
        artifact_entry("disk_image-001", "disk_image", image),
        {**artifact_entry("file_collection-003", "file_collection", first), "path": str(gone)},
    ]
    write_case(cases, CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": artifacts}])
    context = with_rg(make_context(cases), tmp_path)

    body = ok(context, "search_strings", {"case_id": CASE_ID, "host_id": HOST_ID, "pattern": "hit"})

    assert [(item["artifact_id"], item["path"]) for item in body["items"]] == [("file_collection-001", "a.txt"), ("file_collection-002", "b.txt")]


def test_an_unknown_host_or_artifact_is_not_found(tmp_path: Path) -> None:
    context, _, _ = _case(tmp_path, {"a.txt": "x"})

    assert error(context, "search_strings", {"case_id": CASE_ID, "host_id": "nope", "pattern": "xyz"})["error_code"] == "E_INPUT_NOT_FOUND"
    assert _error(context, "xyz", artifact_id="nope")["error_code"] == "E_INPUT_NOT_FOUND"


def test_the_result_conforms_to_its_output_schema(tmp_path: Path) -> None:
    context, _, _ = _case(tmp_path, {"a.txt": SCRIPT, "b.bin": b"\x00\x01" * 8})
    schema = next(spec.result_model for spec in TOOLS if spec.name == "search_strings").model_json_schema()

    Draft202012Validator(schema).validate(_search(context, "line", regex=True))


def test_evidence_access_switched_off_refuses_a_search(tmp_path: Path) -> None:
    context, case_dir, _ = _case(tmp_path, {"a.txt": "x"})
    context.mcp_config.mcp.evidence_access.enabled = False

    assert _error(context, "xyz")["error_code"] == "E_EVIDENCE_ACCESS_DISABLED"
    assert access_entries(case_dir)[-1]["failure_phase"] == "access_denied"


def test_a_search_is_recorded_without_its_pattern_and_how_much_was_found(tmp_path: Path) -> None:
    """ALOG-013."""
    context, case_dir, _ = _case(tmp_path, {"a.txt": SCRIPT})

    _search(context, "Invoke", glob="*.txt", context=1)

    entry = access_entries(case_dir)[-1]
    assert (entry["event_type"], entry["result_status"], entry["requested_scope"]) == ("evidence_search", "success", "artifact")
    assert (entry["requested_host_id"], entry["requested_artifact_id"], entry["artifact_id"], entry["result_count"]) == (
        HOST_ID,
        ARTIFACT,
        ARTIFACT,
        1,
    )
    assert entry["args"] == '{"context":1,"continued":false}'


def test_a_host_wide_search_is_recorded_as_host_scoped_with_no_artifact(tmp_path: Path) -> None:
    context, case_dir, _ = _case(tmp_path, {"a.txt": SCRIPT})

    ok(context, "search_strings", {"case_id": CASE_ID, "host_id": HOST_ID, "pattern": "Invoke"})

    entry = access_entries(case_dir)[-1]
    assert (entry["requested_scope"], entry["requested_artifact_id"], entry["artifact_id"], entry["host_id"]) == ("host", None, None, HOST_ID)
    assert entry["result_count"] == 1


def test_a_failed_host_wide_search_is_still_recorded_without_inventing_an_artifact(tmp_path: Path) -> None:
    """ALOG-014."""
    context, case_dir, root = _case(tmp_path, {"a.txt": "before"})
    (root / "a.txt").write_text("after", encoding="utf-8")

    error(context, "search_strings", {"case_id": CASE_ID, "host_id": HOST_ID, "pattern": "xyz"})

    entry = access_entries(case_dir)[-1]
    assert (entry["result_status"], entry["failure_phase"], entry["requested_scope"], entry["requested_artifact_id"]) == (
        "denied",
        "integrity_failed",
        "host",
        None,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for ripgrep is a script with a shebang line")
@pytest.mark.parametrize("named", [True, False], ids=["artifact_id", "whole-host"])
def test_a_text_search_over_its_deadline_is_stopped_and_reports_what_was_found(tmp_path: Path, named: bool) -> None:  # noqa: FBT001
    """SRS-014, ALOG-013, ALOG-014."""
    context, case_dir, _ = _case(tmp_path, {"a.txt": "HIT\nok\n"})
    pidfile = tmp_path / "pid"
    fake = tmp_path / "fake-rg"
    fake.write_text(
        f"#!{sys.executable}\nimport os, sys, time\nopen({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
        "sys.stdout.write('1:HIT\\n'); sys.stdout.flush()\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    context = with_rg(context, tmp_path, fake)
    context.mcp_config.mcp.evidence_access.search.timeout_seconds = 1
    started = time.monotonic()

    arguments = _call("HIT", context=0)
    if not named:
        del arguments["artifact_id"]
    body = error(context, "search_strings", arguments)

    assert time.monotonic() - started < 15
    assert body["error_code"] == "E_EVIDENCE_SEARCH_TIMEOUT"
    assert body["details"]["matches_found"] <= 1
    entry = access_entries(case_dir)[-1]
    assert (entry["event_type"], entry["result_status"], entry["failure_phase"]) == ("evidence_search", "error", "read_failed")
    assert (entry["requested_scope"], entry["requested_artifact_id"], entry["requested_host_id"]) == (
        ("artifact", ARTIFACT, HOST_ID) if named else ("host", None, HOST_ID)
    )
    with pytest.raises(OSError, match="No such process"):
        os.kill(int(pidfile.read_text(encoding="utf-8")), 0)


@pytest.mark.parametrize("charset", ["utf-16le", "utf-16be", "cp932", "utf-8"])
def test_the_pages_and_ranges_of_every_charset_give_the_lines_of_the_whole_file(tmp_path: Path, charset: str) -> None:
    """SRS-001, SRS-011, SRS-018: a slice of the file (a range, a cursor) is fed to ripgrep from a line start in any charset."""
    lines = [f"行 {n} HIT" if n % 2 else f"row {n}" for n in range(60)]
    body = "\r\n".join(lines).encode(charset)
    bom = {"utf-16le": b"\xff\xfe", "utf-16be": b"\xfe\xff"}.get(charset, b"")
    context, _, _ = _case(tmp_path, {"a.txt": bom + body})
    whole = _search(context, "HIT", limit=200)["items"]
    assert [item["line"] for item in whole] == list(range(2, 61, 2))

    context.mcp_config.mcp.evidence_access.search.max_scan_bytes = 150
    assert _drain(context, "HIT") == whole
    assert _drain(context, "HIT", limit=3) == whole
    low, high = whole[4]["offset"], whole[9]["offset"]
    ranged = _drain(context, "HIT", path="a.txt", offset_from=low, offset_to=high)
    assert ranged == whole[4:10]
    assert _drain(context, "HIT", path="a.txt", offset_from=low + 1, offset_to=high) == whole[5:10]


@pytest.mark.parametrize("charset", ["utf-16le", "utf-16be"])
@pytest.mark.parametrize("edge", range(7, 13))
def test_a_range_edge_inside_a_two_byte_line_end_selects_the_right_lines(tmp_path: Path, charset: str, edge: int) -> None:
    """SRS-018: ``aaa\\n`` after a BOM is bytes 2..9, its line end is bytes 8-9, and ``HIT`` begins at 10; an edge on either byte of a line end counts by bytes."""
    bom = b"\xff\xfe" if charset == "utf-16le" else b"\xfe\xff"
    context, _, _ = _case(tmp_path, {"a.txt": bom + "aaa\nHIT\nend\n".encode(charset)})

    def found(**range_: int) -> list[int]:
        return [item["offset"] for item in _drain(context, "HIT", path="a.txt", **range_)]

    # A line is in the range when it begins in it: HIT begins at byte 10.
    assert found(offset_from=edge, offset_to=1000) == ([10] if edge <= 10 else [])
    assert found(offset_from=0, offset_to=edge) == ([10] if edge >= 10 else [])
    assert found(offset_from=edge, offset_to=edge) == ([10] if edge == 10 else [])


@pytest.mark.skipif(sys.platform == "win32", reason="needs a symbolic link")
def test_a_path_that_leads_out_of_the_artifact_is_refused_while_a_listing_leaves_the_link_out(tmp_path: Path) -> None:
    root = write_files(tmp_path / "evidence" / ARTIFACT, {"a.txt": "HIT inside\n"})
    outside = tmp_path / "outside.txt"
    outside.write_text("HIT outside\n", encoding="utf-8")
    (root / "outside-link").symlink_to(outside)
    (root / "dir-link").symlink_to(tmp_path)
    cases = tmp_path / "cases"
    case_dir = write_case(
        cases,
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry(ARTIFACT, "file_collection", root)]}],
    )
    context = with_rg(make_context(cases), tmp_path)

    assert [item["path"] for item in _search(context, "HIT")["items"]] == ["a.txt"]
    for path in ("outside-link", "dir-link/outside.txt"):
        body = _error(context, "HIT", path=path)
        assert body["error_code"] == "E_EVIDENCE_PATH_INVALID", path
    entry = access_entries(case_dir)[-1]
    assert (entry["result_status"], entry["failure_phase"], entry["relative_path"]) == ("denied", "input_invalid", "dir-link/outside.txt")


def test_a_page_that_ended_on_the_limit_still_counts_the_bytes_it_read(tmp_path: Path) -> None:
    context, _, _ = _case(tmp_path, {"a.txt": "HIT\n" * 8})

    body = _search(context, "HIT", limit=1, context=0)

    assert len(body["items"]) == 1
    assert body["page"]["next_cursor"] is not None
    assert body["scanned_bytes"] == 8  # up to the end of the line of the match that told the page there was more
