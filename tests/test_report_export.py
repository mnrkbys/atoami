# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF001 -- the confidence levels as the report format writes them, with full-width parentheses
"""``export-report``: a saved report as one inert HTML file (14.110, 14.112; ADR-0313, ADR-0315). All data is synthetic."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sqlite3
import stat
from dataclasses import replace
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any

import pytest

from atoami.cli import main
from atoami.core.adhoc_jobs import result_jsonl_path
from atoami.core.operation_log import append_operation_accepted, record_case_operation
from atoami.mcp import investigation_ops, row_value
from atoami.mcp.errors import ToolFailure
from atoami.mcp.investigation_ops import parse_draft_sections
from atoami.mcp.row_ref import decode_row_ref, encode_row_ref
from atoami.report import collect, page
from atoami.report.location import location
from atoami.report.markup import Target, markdown, markers
from tests.mcp_harness import host_entry, make_context, ok, write_case, write_store
from tests.test_mcp_investigation_record import Investigation, finding, obs

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from atoami.mcp.context import McpContext

CASE, HOST, ARTIFACT = "IR-1", "DC01", "evtx-001"
EVTX = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
TIME = {"timestamp": "2024-01-15T09:00:00.000000Z", "timestamp_unix_ms": 1705309200000}
HOSTILE = "<script>alert(1)</script><img src=x onerror=alert(2)> [x](javascript:alert(3)) \"'><iframe>"
ALLOWED = {"html", "head", "meta", "title", "style", "body", "p", "h1", "h2", "h3", "h4", "h5", "h6", "table", "thead", "tbody", "tr", "th", "td"}
ALLOWED |= {
    "code",
    "pre",
    "section",
    "div",
    "ul",
    "ol",
    "li",
    "a",
    "span",
    "em",
    "strong",
    "br",
    "hr",
    "nav",
    "main",
    "aside",
    "article",
    "details",
    "summary",
    "b",
}
ATTRIBUTES = {"charset", "http-equiv", "content", "class", "id", "href", "start", "lang", "name"}


class _Page(HTMLParser):
    def __init__(self, document: str) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict[str, str]]] = []
        self.data: list[str] = []
        self.feed(document)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, {name: value or "" for name, value in attrs}))

    def handle_data(self, data: str) -> None:
        self.data.append(data)


def _event(record_id: int, **columns: Any) -> dict[str, Any]:  # noqa: ANN401 -- a row sets whichever columns the test cares about
    return {"channel": "Security", "event_id": 4624, "record_id": record_id, "rule_title": "r", "computer": "dc01", **TIME, **columns}


def _case(tmp_path: Path, rows: list[dict[str, Any]]) -> tuple[McpContext, Path]:
    case_dir = write_case(tmp_path / "cases", CASE, hosts=[host_entry(HOST, artifacts=((ARTIFACT, "evtx_dir"),))])
    write_store(case_dir, HOST, ARTIFACT, "event_timeline", rows, source=EVTX)
    return make_context(tmp_path / "cases"), case_dir


def _row_observation(context: McpContext, observation_id: str, record_id: int) -> dict[str, Any]:
    query = {"case_id": CASE, "host_id": HOST, "artifact_id": ARTIFACT, "capability": "event_timeline", "source": "all"}
    found = ok(context, "query_records", {**query, "where": {"record_id": {"eq": record_id}}})["items"][0]
    locator = {
        "kind": "row",
        "capability": "event_timeline",
        "source": "EvtxDumpRunner",
        "ref": found["_ref"],
        "where": {"record_id": {"eq": record_id}},
    }
    arguments = {**query, "where": {"computer": {"eq": "dc01"}}}
    return _cite(observation_id, "query_records", arguments, locator)


def _cite(observation_id: str, tool: str, arguments: dict[str, Any], locator: dict[str, Any]) -> dict[str, Any]:
    return {**obs(observation_id), "tool": tool, "arguments": arguments, "locator": locator}


def _completed_job(case_dir: Path, lines: str) -> None:
    """The ad-hoc job ``op-1`` of the case, accepted and ended with ``lines`` as its stored rows."""
    job = case_dir / "adhoc" / "op-1"
    job.mkdir(parents=True)
    (job / "job.json").write_text(json.dumps({"operation_id": "op-1", "result_count": lines.count("\n")}), encoding="utf-8")
    result_jsonl_path(case_dir, "op-1").write_text(lines, encoding="utf-8")
    append_operation_accepted(case_dir=case_dir, case_id=CASE, operation="adhoc_analysis", operation_id="op-1", actor_username="u")
    record_case_operation(
        case_dir=case_dir,
        case_id=CASE,
        event_type="adhoc_analysis_finish",
        result_status="success",
        actor_username="u",
        actor_origin="mcp_stdio",
        operation_id="op-1",
    )


def _publish(investigation: Investigation, *sections: dict[str, Any]) -> None:
    numbered = [{"position": position, **item} for position, item in enumerate(sections, start=1)]
    investigation.write("draft", [{"op": "publish_report", "sections": numbered}])


def _section(section_id: str, text: str = "text", **cites: Any) -> dict[str, Any]:  # noqa: ANN401 -- the citation lists
    return {"section_id": section_id, "heading": f"Heading {section_id}", "text": text, **cites}


def _export(context: McpContext, tmp_path: Path, *extra: str, name: str = "out.html", investigation: str = "inv-1") -> tuple[int, Path]:
    output = tmp_path / name
    argv = ["export-report", "--case-id", CASE, "--cases-dir", str(context.cases_dir), "--investigation-id", investigation]
    return main([*argv, "--output", str(output), *extra]), output


def _exported(context: McpContext, tmp_path: Path, *extra: str, name: str = "out.html") -> str:
    code, output = _export(context, tmp_path, *extra, name=name)
    assert code == 0
    return output.read_text(encoding="utf-8")


def test_evidence_text_is_never_markup(tmp_path: Path) -> None:
    """RPH-001, RPH-003: the report, a fact and a stored row all carry markup; only the writer's own elements come out."""
    context, _ = _case(tmp_path, [_event(1, rule_title=HOSTILE)])
    investigation = Investigation(context)
    investigation.start({**_row_observation(context, "o1", 1), "fact": HOSTILE})
    body = f"# {HOSTILE}\n\n{HOSTILE}\n\n![i](http://example.com/i.png) <http://example.com/> http://example.com/\n\n[r]: http://example.com/\n\n| a |\n|---|\n| {HOSTILE} |\n\n```<b>\n{HOSTILE}\n```"
    _publish(investigation, {**_section("s1", body), "heading": HOSTILE, "observation_ids": ["o1"]})
    document = _exported(context, tmp_path)
    parsed = _Page(document)

    assert {tag for tag, _ in parsed.tags} <= ALLOWED
    assert {name for _, attributes in parsed.tags for name in attributes} <= ATTRIBUTES
    assert all(attributes["href"].startswith("#") for tag, attributes in parsed.tags if tag == "a")
    shown = "".join(parsed.data)
    assert HOSTILE in shown
    assert "![i](http://example.com/i.png) <http://example.com/> http://example.com/" in shown
    assert "[r]: http://example.com/" in shown

    (policy,) = [attributes["content"] for tag, attributes in parsed.tags if attributes.get("http-equiv") == "Content-Security-Policy"]
    style = document.split("<style>")[1].split("</style>")[0]
    digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
    assert policy == f"default-src 'none'; style-src 'sha256-{digest}'"


def test_hidden_characters_are_written_visibly(tmp_path: Path) -> None:
    """RPH-002."""
    context, _ = _case(tmp_path, [_event(1, rule_title="a\u202egpj.exe\x00\x1b\r\u2066\tb\nsecond")])
    investigation = Investigation(context)
    investigation.start(_row_observation(context, "o1", 1))
    _publish(investigation, _section("s1", "x\u202ey nul\x00z cr\rz\r\nnext", observation_ids=["o1"]))
    document = _exported(context, tmp_path)

    assert "a\\u202Egpj.exe\\u0000\\u001B\\u000D\\u2066\\u0009b\nsecond" in document
    assert "x\\u202Ey nul\\u0000z cr\\u000Dz\nnext" in document
    assert not re.search("[\x00-\x09\x0b-\x1f\u202e\u2066]", document)


def test_row_citations_carry_the_row_and_others_the_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RPH-004: ``row`` and ``adhoc_row`` carry every column of the row; ``hit`` and ``call`` the call and the place. Nothing runs."""
    context, case_dir = _case(tmp_path, [_event(1, rule_title="first row title"), _event(2)])
    _completed_job(case_dir, '{"pid": 4, "name": "zero"}\n{"pid": 5, "name": "one-row"}\n')
    investigation = Investigation(context)
    adhoc = _cite("o2", "get_adhoc_result", {"case_id": CASE, "operation_id": "op-1"}, {"kind": "adhoc_row", "row": 1})
    hit = _cite(
        "o3",
        "search_strings",
        {"case_id": CASE, "host_id": HOST, "artifact_id": ARTIFACT, "pattern": "needle"},
        {"kind": "hit", "path": "a.bin", "offset": 16, "encoding": "text"},
    )
    investigation.start(_row_observation(context, "o1", 1), adhoc, hit, obs("o4"))
    _publish(investigation, _section("s1", observation_ids=["o1", "o2", "o3", "o4"]))

    def forbidden(*_args: object, **_kwargs: object) -> None:
        msg = "no external program may start"
        raise AssertionError(msg)

    monkeypatch.setattr("subprocess.Popen", forbidden)
    document = _exported(context, tmp_path)
    blocks = document.split('<div class="observation"')[1:]

    assert len(blocks) == 4
    assert "first row title" in blocks[0]
    assert "<th>computer</th>" in blocks[0]
    assert "one-row" in blocks[1]
    assert "zero" not in blocks[1]
    assert "needle" in blocks[2]
    assert "<p>Row" not in blocks[2] + blocks[3]
    assert re.findall(r'<a href="#observation-(\d)">', document) == ["1", "2", "3", "4"]
    assert re.search(r"Not shown: \d+ columns without a value\.", blocks[0])
    assert "<th>src_ip</th>" not in blocks[0]


def test_a_row_that_cannot_be_read_says_why(tmp_path: Path) -> None:
    """RPH-005: a reanalysis and a deleted job result; the export still succeeds."""
    context, case_dir = _case(tmp_path, [_event(1, rule_title="old title")])
    _completed_job(case_dir, '{"pid": 4}\n')
    investigation = Investigation(context)
    adhoc = _cite("o2", "get_adhoc_result", {"case_id": CASE, "operation_id": "op-1"}, {"kind": "adhoc_row", "row": 0})
    investigation.start(_row_observation(context, "o1", 1), adhoc)
    _publish(investigation, _section("s1", observation_ids=["o1", "o2"]))
    write_store(case_dir, HOST, ARTIFACT, "event_timeline", [_event(1, rule_title="new title")], source=EVTX, version=2)
    result_jsonl_path(case_dir, "op-1").unlink()
    document = _exported(context, tmp_path)

    assert "analyzed again since the row was cited" in document
    assert "the result of the ad-hoc job has been deleted" in document
    assert "new title" not in document


def test_long_values_and_too_many_rows_are_cut_and_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RPH-006."""
    context, _ = _case(tmp_path, [_event(1, rule_title="x" * 4001), _event(2, rule_title="second-row-title")])
    investigation = Investigation(context)
    investigation.start(_row_observation(context, "o1", 1), _row_observation(context, "o2", 2))
    _publish(investigation, _section("s1", observation_ids=["o1", "o2"]))
    document = _exported(context, tmp_path)
    assert "x" * 4000 in document
    assert "x" * 4001 not in document
    assert "cut: 4,000 of 4,001 characters" in document
    assert "second-row-title" in document

    first = document.split('<div class="observation"')[1]
    monkeypatch.setattr(page, "MAX_ROW_BYTES", len(first[first.index("<p>Row:</p>") :].removesuffix("</div>\n").encode()) + 10)
    limited = _exported(context, tmp_path, name="limited.html")
    assert "x" * 4000 in limited
    assert "second-row-title" not in limited
    assert "Row not written: the rows of this file reached" in limited


def test_without_records_and_the_warning(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """RPH-007."""
    context, _ = _case(tmp_path, [_event(1, rule_title="row-only-value")])
    investigation = Investigation(context)
    investigation.start(_row_observation(context, "o1", 1))
    _publish(investigation, _section("s1", observation_ids=["o1"]))

    capsys.readouterr()
    full = _exported(context, tmp_path)
    assert "row-only-value" in full
    assert page.NOTICE_WITH_ROWS in full
    assert page.NOTICE_WITH_ROWS in capsys.readouterr().err

    bare = _exported(context, tmp_path, "--without-records", name="bare.html")
    assert "row-only-value" not in bare
    assert "<p>Row" not in bare
    assert "fact of o1" in bare
    assert page.NOTICE_WITHOUT_ROWS in bare
    assert page.NOTICE_WITHOUT_ROWS in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_the_file_is_for_its_owner_alone(tmp_path: Path) -> None:
    context, _ = _case(tmp_path, [_event(1)])
    investigation = Investigation(context)
    investigation.start(obs("o1"))
    _publish(investigation, _section("s1", observation_ids=["o1"]))
    _, output = _export(context, tmp_path)
    assert stat.S_IMODE(output.stat().st_mode) & 0o077 == 0


def test_refusals_write_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """RPH-008: an existing output, an output under a case, a missing investigation and a missing report."""
    context, case_dir = _case(tmp_path, [_event(1)])
    investigation = Investigation(context)
    investigation.start(obs("o1"))
    _publish(investigation, _section("s1", observation_ids=["o1"]))
    (tmp_path / "out.html").write_text("kept", encoding="utf-8")

    assert _export(context, tmp_path)[0] == 1
    assert (tmp_path / "out.html").read_text(encoding="utf-8") == "kept"
    under = _export(context, tmp_path, name=f"cases/{CASE}/out.html")
    assert under[0] == 1
    assert not under[1].exists()
    for extra, options in (((), {"investigation": "none"}), (("--report", "9"), {})):
        code, output = _export(context, tmp_path, *extra, name="missing.html", **options)
        assert code == 1
        assert not output.exists()
    errors = capsys.readouterr().err
    assert errors.count("E_INPUT_INVALID_ARGUMENT") == 2
    assert errors.count("E_INPUT_NOT_FOUND") == 2
    assert not list(case_dir.glob("*.html"))


def test_sources_come_from_the_named_versions_and_appear_once(tmp_path: Path) -> None:
    """RPH-009: a section that cites only findings, a ``note`` on a replaced version, one observation under two sections."""
    context, _ = _case(tmp_path, [_event(1)])
    investigation = Investigation(context)
    investigation.start(obs("o1"), obs("o2"), finding("F1", observation_ids=["o1"]))
    investigation.write(
        "correction",
        [{**finding("F1", observation_ids=["o2"]), "op": "revise_finding", "change": {"kind": "correct", "reason": "r", "evidence_ids": ["o2"]}}],
    )
    _publish(
        investigation,
        _section("old", finding_refs=[{"id": "F1", "version": 1, "role": "note"}]),
        _section("new", finding_refs=[{"id": "F1", "version": 2, "role": "assert"}]),
        _section("direct", observation_ids=["o1"]),
    )
    document = _exported(context, tmp_path)
    old, new, direct = document.split("<section ")[1:4]

    assert "finding F1 (not current, version 1)</a>" in old
    assert "finding F1 (revised, version 2)</a>" in new
    assert "not current" not in new
    assert ">o1</a>" in direct
    assert document.count('<div class="observation"') == 2
    appendix = document.split('<h2 id="sources">')[1]
    assert appendix.index("sources-findings") < appendix.index("sources-earlier")
    assert "sources-direct" not in appendix  # o1 is already under the earlier version
    assert page._DIRECT_NOTE not in document
    assert "Observations this version rested on (not the grounds for replacing or withdrawing it)" in appendix.split('id="sources-earlier"')[1]


def test_only_the_row_the_reference_names_is_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RPH-010: ``where`` matches several rows, a reference to no row, and a store that changes while it is read."""
    context, case_dir = _case(tmp_path, [_event(1, rule_title="title-one"), _event(1, rule_title="title-two")])
    query = {"case_id": CASE, "host_id": HOST, "artifact_id": ARTIFACT, "capability": "event_timeline", "source": "all"}
    second = ok(context, "query_records", query)["items"][1]
    locator = {"kind": "row", "capability": "event_timeline", "source": "EvtxDumpRunner", "ref": second["_ref"], "where": {"record_id": {"eq": 1}}}
    investigation = Investigation(context)
    investigation.start(_cite("o1", "query_records", query, locator))
    _publish(investigation, _section("s1", observation_ids=["o1"]))
    document = _exported(context, tmp_path)
    assert second["rule_title"] in document
    assert ({"title-one", "title-two"} - {second["rule_title"]}).pop() not in document

    body = {"locator": {**locator, "ref": re.sub(r"/\d+/-/", "/99/-/", second["_ref"])}}
    assert collect.cited_row(context.cases_dir, CASE, body).reason == "the store holds no such row"

    original = row_value.read_store

    def changing(*args: Any, **kwargs: Any) -> list[Any]:  # noqa: ANN401 -- passes read_store's own arguments through
        rows = original(*args, **kwargs)  # the row is in hand when the store changes: only the check after the read can refuse it
        write_store(case_dir, HOST, ARTIFACT, "event_timeline", [_event(1, rule_title="later")], source=EVTX, version=2)
        return rows

    monkeypatch.setattr(row_value, "read_store", changing)
    changed = _exported(context, tmp_path, name="changed.html")
    assert "analyzed again since the row was cited" in changed
    assert "later" not in changed
    assert second["rule_title"] not in changed


def test_the_markdown_subset() -> None:
    written = markdown("# T\n\n- a\n  - **b** *c*\n\n3. d\n\n| h |\n|---|\n| `x\\|y` |\n\n---\n\n    code\n\nC:\\Users\\a &lt; [l](u)")
    assert written == (
        "<h3>T</h3><ul><li>a<ul><li><strong>b</strong> <em>c</em></li></ul></li></ul>"
        '<ol start="3"><li>d</li></ol><div class="scroll"><table><thead><tr><th>h</th></tr></thead><tbody><tr><td><code>x|y</code></td></tr></tbody></table></div>'
        "<hr><pre><code>code\n</code></pre><p>C:\\Users\\a &amp;lt; [l](u)</p>"
    )


@pytest.mark.parametrize(
    ("text", "tag"),
    [
        ("調査の結果です", '<html lang="ja">'),
        ("レポート", '<html lang="ja">'),
        ("\uff9a\uff8e\uff9f\uff70\uff84", '<html lang="ja">'),
        ("调查结果 report", "<html>"),
    ],
)
def test_only_a_report_with_kana_is_marked_japanese(tmp_path: Path, text: str, tag: str) -> None:
    """RPH-011."""
    context, _ = _case(tmp_path, [_event(1)])
    investigation = Investigation(context)
    investigation.start(obs("o1"))
    _publish(investigation, _section("s1", text, observation_ids=["o1"]))
    assert f"<!DOCTYPE html>\n{tag}\n" in _exported(context, tmp_path)


def test_hidden_characters_neither_vanish_nor_pair_with_a_backslash() -> None:
    """RPH-002: after a backslash, at the end of a line and in code, beside a private-use character of the text itself."""
    assert markdown("name\\\x00.txt") == "<p>name\\\\u0000.txt</p>"
    assert markdown("name\x00.txt") == "<p>name\\u0000.txt</p>"
    assert markdown("end\x0b\n\n`a\rb` \U000f0000\x1f") == "<p>end\\u000B</p><p><code>a\\u000Db</code> \U000f0000\\u001F</p>"


def test_observations_are_in_time_order_with_their_place(tmp_path: Path) -> None:
    """RPH-012, RPH-013: time and meaning, fact, host and place; the earliest first and the one without a time last."""
    context, _ = _case(tmp_path, [_event(7)])
    investigation = Investigation(context)
    hit = _cite(
        "c",
        "search_strings",
        {"case_id": CASE, "host_id": HOST, "artifact_id": ARTIFACT, "pattern": "needle"},
        {"kind": "hit", "path": "a.bin", "offset": 16, "encoding": "text"},
    )
    call = _cite("d", "list_evidence_files", {"case_id": CASE, "host_id": HOST, "artifact_id": ARTIFACT}, {"kind": "evidence_entry", "path": "dir/x"})
    investigation.start(
        {**obs("a"), "utc": None},
        {**_row_observation(context, "b", 7), "utc": "2026-01-03T00:00:00.000000000Z"},
        {**hit, "utc": "2026-01-02T00:00:00.000000000Z"},
        {**call, "utc": "2026-01-04T00:00:00.000000000Z"},
        finding("F1", observation_ids=["a", "b", "c", "d"]),
    )
    _publish(investigation, _section("s1", finding_refs=[{"id": "F1", "version": 1, "role": "assert"}]))
    appendix = _exported(context, tmp_path).split('<h2 id="sources">')[1]
    blocks = appendix.split('<div class="observation"')[1:]

    assert [re.search("Source of (\\w)", block)[1] for block in blocks] == ["c", "b", "d", "a"]
    first = blocks[0]
    assert first.index("2026-01-02T00:00:00Z") < first.index("event time") < first.index("fact of c") < first.index(HOST) < first.index("a.bin")
    assert "<code>a.bin</code> · offset <code>16</code>" in first
    assert "record_id <code>7</code>" in blocks[1].split("<details>")[0]
    assert "<code>dir/x</code>" in blocks[2].split("<details>")[0]
    assert location("query_registry_adhoc", {"kind": "call"}, {}) == []  # no path to name: the page writes the locator
    assert "<code>file/a</code>" in blocks[3].split("<details>")[0]


def test_a_pattern_b_row_is_placed_by_what_it_was_cited_by() -> None:
    """RPH-013: no declared unique key, so the equalities of ``where``."""
    locator = {"kind": "row", "capability": "amcache_file_entries", "where": {"full_path": {"eq": "C:/a.exe"}, "name": {"contains": "a"}}}
    assert location("query_records", locator, {}) == [("full_path", "C:/a.exe")]


def test_the_marks_are_grey_words_and_every_link_lands(tmp_path: Path) -> None:
    """RPH-014."""
    context, _ = _case(tmp_path, [_event(1)])
    investigation = Investigation(context)
    findings = [finding(f"F{n}", confidence=c, observation_ids=["o1"]) for n, c in enumerate(("observed", "supported", "hypothesis"), 1)]
    investigation.start(obs("o1"), *findings)
    refs = [{"id": f"F{n}", "version": 1, "role": "assert"} for n in (1, 2, 3)]
    _publish(investigation, _section("s1", "| 内容 |\n|---|\n| 高 |", finding_refs=refs))
    document = _exported(context, tmp_path)

    for confidence in ("observed", "supported", "hypothesis"):
        assert f"Basis: {confidence}</span>" in document
    assert "<td>高</td>" in document
    style = document.split("<style>")[1].split("</style>")[0]
    marks = [rule for rule in style.split("}") if rule.lstrip().startswith(".basis")]
    assert len(marks) == 4
    for colour in re.findall(r"#([0-9a-fA-F]{3,6})\b", "".join(marks)):
        digits = colour if len(colour) == 6 else "".join(c * 2 for c in colour)
        assert digits[0:2] == digits[2:4] == digits[4:6]
    parsed = _Page(document)
    anchors = {attributes["id"] for _, attributes in parsed.tags if "id" in attributes}
    assert {attributes["href"][1:] for tag, attributes in parsed.tags if tag == "a"} <= anchors


def test_only_a_level_in_a_confidence_column_is_shaded() -> None:
    """RPH-016."""
    table = (
        "| 確度 | Confidence | 内容 |\n|---|---|---|\n| 高 | **Medium** | 高 |\n| 低（Low） | 侵入前の利用のみ高 | Low |\n| `高` | <b>高</b> | x |"
    )
    written = markdown(table)
    assert re.findall(r'<td><span class="level (level-\w+)">(.*?)</span></td>', written) == [
        ("level-high", "高"),
        ("level-medium", "<strong>Medium</strong>"),
        ("level-low", "低（Low）"),
    ]
    assert written.count('class="level ') == 3
    assert 'class="level' not in markdown("| 信頼度 |\n|---|\n| 高 |\n\n高")


def test_the_shade_is_explained_only_where_there_is_one(tmp_path: Path) -> None:
    context, _ = _case(tmp_path, [_event(1)])
    investigation = Investigation(context)
    investigation.start(obs("o1"))
    _publish(investigation, _section("s1", "高", observation_ids=["o1"]))
    assert page._LEVEL_NOTE not in _exported(context, tmp_path)
    _publish(investigation, _section("s1", "| Confidence |\n|---|\n| High |", observation_ids=["o1"]))
    assert page._LEVEL_NOTE in _exported(context, tmp_path, name="shaded.html")


def test_a_withdrawn_observation_says_so_where_it_is_only_named(tmp_path: Path) -> None:
    context, _ = _case(tmp_path, [_event(1)])
    investigation = Investigation(context)
    stored = "2026-01-01T00:00:00.120000000Z"
    findings = [finding("F1", observation_ids=["o1"]), finding("F2", observation_ids=["o1"])]
    investigation.start({**obs("o1"), "utc": stored}, *findings)
    investigation.write("correction", [{"op": "withdraw_observation", "id": "o1", "reason": "r", "change": {"reason": "r"}}])
    _publish(investigation, _section("s1", finding_refs=[{"id": f"F{n}", "version": 1, "role": "assert"} for n in (1, 2)], observation_ids=["o1"]))
    document = _exported(context, tmp_path)

    assert document.count(">o1</a> (withdrawn, version 2): 2026-01-01T00:00:00.12Z") == 2  # the section's list and the second finding
    assert stored in document.split("<summary>Source of o1</summary>")[1]
    assert "This observation was withdrawn (version 2)." in document.split("<details><summary>Source of o1")[0]


def test_a_first_version_is_not_numbered_and_the_text_links_back(tmp_path: Path) -> None:
    context, _ = _case(tmp_path, [_event(1)])
    investigation = Investigation(context)
    investigation.start(obs("o1"), obs("o2"), finding("F1", observation_ids=["o1"], target="host-a", period="03:00"))
    _publish(investigation, _section("s1", finding_refs=[{"id": "F1", "version": 1, "role": "assert"}], observation_ids=["o2"]))
    document = _exported(context, tmp_path)
    shown = re.sub(r"<details>.*?</details>", "", document.split("</style>")[1], flags=re.DOTALL)

    assert "version" not in shown.split('<div class="facts">')[1].split("</div>", 1)[1]
    assert "<tr><th>Version</th><td>1</td></tr>" in document
    assert '<p class="muted">finding F1</p>' in shown
    assert re.findall(r"<th>([^<]+)</th>", shown.split('<p class="muted">finding F1</p>')[1].split("</table>")[0])[:3] == [
        "Target",
        "Period",
        "Cited in",
    ]
    assert 'o2 · Cited in <a href="#section-1">' in shown
    assert page._DIRECT_NOTE in shown.split('id="sources-direct"')[1]
    assert '<p class="fact">fact of o1</p>' in shown


def test_a_report_that_cites_nothing_has_no_sources_part(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    context, _ = _case(tmp_path, [_event(1)])
    investigation = Investigation(context)
    investigation.start(obs("o1"))
    _publish(investigation, _section("s1", "text alone"))
    capsys.readouterr()
    document = _exported(context, tmp_path)
    body = document.split("</style>")[1]

    for absent in ('class="index"', "#sources", "Findings and evidence", "Basis:", "observations", "<details>"):
        assert absent not in body.replace("no recorded finding or observation and names no row", "")
    assert "cites no recorded finding or observation and names no row" in body
    assert "the report text alone" in body
    assert "the report text alone" in capsys.readouterr().err


def test_an_observation_written_under_a_finding_links_to_the_section_that_cites_it_directly(tmp_path: Path) -> None:
    context, _ = _case(tmp_path, [_event(1)])
    investigation = Investigation(context)
    investigation.start(obs("o1"), finding("F1", observation_ids=["o1"]))
    _publish(investigation, _section("s1", finding_refs=[{"id": "F1", "version": 1, "role": "assert"}]), _section("s2", observation_ids=["o1"]))
    document = _exported(context, tmp_path)

    assert document.count('<div class="observation"') == 1
    assert 'o1 · Cited in <a href="#section-2">' in document.split('<div class="observation"')[1]


def test_a_marker_links_where_the_text_is_prose() -> None:
    """RPL-001, RPL-002, RPL-005: paragraphs, cells, lists and emphasis link; code, headings and other forms stay text."""
    targets = {"obs:o2": Target("observation-1"), "obs:a_b.c:d@e+f-1": Target("observation-2", withdrawn=True)}
    linked = '<a href="#observation-1">[obs:o2]</a>'
    written = markdown('Security 7495 [obs:o2] [obs:a_b.c:d@e+f-1]\n\n| a |\n|---|\n| **[obs:o2]** |\n\n- *<"[obs:o2]"\x07*', targets)

    assert written.count(linked) == 3
    assert '<a href="#observation-2">[obs:a_b.c:d@e+f-1]</a> (withdrawn)' in written
    assert f"&lt;&quot;{linked}&quot;\\u0007" in written

    plain = "`[obs:o2]`\n\n# [obs:o2]\n\nsetext [obs:o2]\n===\n\n```\n[obs:o2]\n```\n\n    [obs:o2]\n\n[obs:o2, o3] [OBS:o2] [obs:O2] [o2]"
    assert markdown(plain, targets) == markdown(plain)
    assert markers(plain) == ["O2"]
    assert markdown('[obs:"><x>] [obs:' + "a" * 129 + "]", targets) == markdown('[obs:"><x>] [obs:' + "a" * 129 + "]")


def test_only_what_a_section_cites_is_linked_and_the_rest_is_named(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """RPL-003, RPL-004, RPL-006: the export and the check judge the same markers the same way."""
    context, _ = _case(tmp_path, [_event(1)])
    investigation = Investigation(context)
    investigation.start(*(obs(f"o{n}") for n in range(1, 6)), finding("F1", observation_ids=["o1"]), finding("F2", observation_ids=["o4"]))
    investigation.write(
        "correction",
        [
            {**finding("F1", observation_ids=["o2"]), "op": "revise_finding", "change": {"kind": "correct", "reason": "r", "evidence_ids": ["o2"]}},
            {"op": "withdraw_observation", "id": "o3", "reason": "r", "change": {"reason": "r"}},
        ],
    )
    body = "[obs:o1] [obs:o2] [obs:o3] [obs:o4] [obs:o5] [obs:o9] `[obs:o8]`"
    refs = [{"id": "F1", "version": 1, "role": "note"}, {"id": "F1", "version": 2, "role": "assert"}]
    first = _section("s1", body, finding_refs=refs, observation_ids=["o3"])
    second = _section("s2", "[obs:o5]", observation_ids=["o5"], finding_refs=[{"id": "F2", "version": 1, "role": "assert"}])
    _publish(investigation, first, second)
    capsys.readouterr()
    document = _exported(context, tmp_path)
    one, two = (part.split("</section>")[0] for part in document.split("<section ")[1:3])

    text = one.split("</aside>")[1]
    assert re.findall(r'<a href="#observation-\d+">\[obs:(o\d)\]</a>( \(withdrawn\))?', text) == [("o1", ""), ("o2", ""), ("o3", " (withdrawn)")]
    assert all(f'id="observation-{number}"' in document for number in re.findall(r'href="#observation-(\d+)"', document))
    assert ">[obs:o5]</a>" in two
    left = [line for line in capsys.readouterr().err.splitlines() if line.startswith("Left as text")]
    assert [re.search(r"\[obs:(\w+)\] in section '([^']+)'", line).groups() for line in left] == [  # type: ignore[union-attr]
        ("o4", "Heading s1"),
        ("o5", "Heading s1"),
        ("o9", "Heading s1"),
    ]

    expected = [
        {"section_id": "s1", "observation_id": "o4", "reason": "not_cited"},
        {"section_id": "s1", "observation_id": "o5", "reason": "not_cited"},
        {"section_id": "s1", "observation_id": "o9", "reason": "not_recorded"},
    ]
    draft = [{key: value for key, value in section.items() if key != "heading"} for section in (first, second)]
    for arguments in ({"report_no": 1}, {"sections": draft}):
        check = investigation.read("check", **arguments)["items"][0]
        assert check["diagnostics"]["unresolved_marker"] == {"total": 3, "examples": expected}
        assert "unresolved_marker" not in check["not_checked"]


@pytest.mark.parametrize(
    ("source", "found"),
    [("x\r# [obs:o1]", ["o1"]), ("# title\r[obs:o1]", []), ("x\x00# [obs:o1]", ["o1"]), ("\x0c    [obs:o1]", ["o1"])],
)
def test_the_markers_found_are_those_the_page_links(source: str, found: list[str]) -> None:
    """RPL-005, RPL-006: a control character moves no marker between prose and a heading for one reader only."""
    assert markers(source) == found
    assert ("<a href=" in markdown(source, {"obs:o1": Target("observation-1")})) is bool(found)


def _named(context: McpContext, mark: str, record_id: int) -> dict[str, Any]:
    locator = _row_observation(context, mark, record_id)["locator"]
    return {"mark": mark, "ref": locator["ref"], "where": locator["where"]}


def test_a_named_row_is_written_and_linked_without_an_observation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """RPR-001, RPR-004, RPR-005, RPR-006."""
    context, _ = _case(tmp_path, [_event(1, rule_title="first row"), _event(2, rule_title="second row")])
    investigation = Investigation(context)
    investigation.start(obs("o1"), finding("F1", confidence="observed"))
    rows = [_named(context, "a", 1), _named(context, "b", 2)]
    again = {**rows[0], "mark": "o1"}
    body = "Security 1 [row:a]\n\n| s |\n|---|\n| 2 [row:b] |\n\n`[row:a]` [row:zz] [obs:o1]"
    _publish(
        investigation,
        _section("s1", body, rows=rows, finding_refs=[{"id": "F1", "version": 1, "role": "assert"}]),
        _section("s2", "[row:o1] [obs:zz] [row:a]", rows=[again]),
    )
    capsys.readouterr()
    document = _exported(context, tmp_path)

    links = re.findall(r'<a href="#(row-\d+)">\[row:(\w+)\]</a>', document)
    assert links == [("row-1", "a"), ("row-2", "b"), ("row-1", "o1")]
    assert document.count('id="row-1"') == document.count('id="row-2"') == 1
    assert "first row" in document
    assert "second row" in document
    err = capsys.readouterr().err
    for left in ("[row:zz]", "[obs:o1] in section 'Heading s1'", "[obs:zz]", "[row:a] in section 'Heading s2'"):
        assert left in err
    check = investigation.read("check", report_no=1)["items"][0]["diagnostics"]
    assert [entry for entry in check["unresolved_marker"]["examples"] if "mark" in entry] == [
        {"section_id": "s1", "mark": "zz", "reason": "not_named"},
        {"section_id": "s2", "mark": "a", "reason": "not_named"},
    ]
    assert check["evidence_missing"]["total"] == 1

    bare = _exported(context, tmp_path, "--without-records", name="bare.html")
    assert '<a href="#row-1">[row:a]</a>' in bare
    assert 'id="row-1"' in bare
    assert "first row" not in bare
    assert "named by" in bare
    assert "Store generation" in bare


def test_a_row_that_is_not_what_was_said_refuses_the_save(tmp_path: Path) -> None:
    """RPR-002: a neighbouring ref, a missing row, an earlier generation, another case and a repeated mark."""
    context, case_dir = _case(tmp_path, [_event(1), _event(2)])
    investigation = Investigation(context)
    investigation.start(obs("o1"))
    one, two = _named(context, "a", 1), _named(context, "b", 2)
    missing = re.sub(r"/\d+/-/", "/999/-/", one["ref"])
    for bad in (
        {**one, "ref": two["ref"]},
        {**one, "ref": missing},
        {**one, "ref": one["ref"].replace("/IR-1/", "/IR-2/").replace("r2:IR-1/", "r2:IR-2/")},
    ):
        failure = investigation.fail("draft", [{"op": "publish_report", "sections": [{"position": 1, **_section("s1", rows=[bad])}]}])
        assert failure.error_object.error_code == "E_RECORD_INVALID"
        assert "row mark 'a'" in failure.error_object.message
    investigation.fail("draft", [{"op": "publish_report", "sections": [{"position": 1, **_section("s1", rows=[one, one])}]}])

    investigation.write("draft", [{"op": "stage_section", "staging_id": "st", "position": 1, **_section("s1", "[row:a]", rows=[one])}])
    write_store(case_dir, HOST, ARTIFACT, "event_timeline", [_event(1), _event(2), _event(3)], source=EVTX)
    stale = investigation.fail("draft", [{"op": "publish_report", "staging_id": "st", "expected_sections": ["s1"]}])
    assert "earlier generation" in stale.error_object.message
    assert investigation.read("status")["items"][0]["staging"]


def test_named_rows_are_read_back_staged_and_survive_an_older_record(tmp_path: Path) -> None:
    """RPR-003, RPR-007."""
    context, case_dir = _case(tmp_path, [_event(n) for n in range(1, 4)])
    investigation = Investigation(context)
    investigation.start(obs("o1"))
    record = next(case_dir.glob("investigation*.sqlite"))
    with sqlite3.connect(record) as conn:  # as a record written before the rows were added
        conn.executescript("DROP TABLE report_rows; DROP TABLE staging_rows;")
    assert investigation.read("status")["items"]
    rows = [_named(context, mark, n) for n, mark in enumerate("abc", start=1)]
    investigation.write("draft", [{"op": "stage_section", "staging_id": "st", "position": 1, **_section("s1", "[row:a]", rows=rows)}])
    investigation.write("draft", [{"op": "publish_report", "staging_id": "st", "expected_sections": ["s1"]}])

    whole = investigation.read("report")["items"][0]
    assert whole["rows"] == rows
    cut = investigation.read("report", max_chars=len(json.dumps(rows[:1])) + 20)["items"][0]
    assert cut["rows"] == rows[:1]
    assert "rows" in cut["truncated"]
    part = investigation.read("report", section_id="s1", field="rows", max_chars=20000)["items"][0]
    assert json.loads(part["text"]) == rows

    write_store(case_dir, HOST, ARTIFACT, "event_timeline", [_event(1)], source=EVTX)
    assert "Row not written: the store is being written, or was analyzed again" in _exported(context, tmp_path)


def test_each_mark_keeps_its_own_condition_and_a_child_is_told_apart(tmp_path: Path) -> None:
    """RPR-006: one row named by two conditions, and the child of a pattern-B parent."""
    context, _ = _case(tmp_path, [_event(1, rule_title="t")])
    investigation = Investigation(context)
    investigation.start(obs("o1"))
    one = _named(context, "a", 1)
    more = {**one, "mark": "b", "where": {**one["where"], "rule_title": {"eq": "t"}}}
    _publish(investigation, _section("s1", "[row:a]", rows=[one]), _section("s2", "[row:b]", rows=[more]))
    document = _exported(context, tmp_path, "--without-records")
    block = document.split('id="row-1"')[1].split("</details>")[0]

    assert block.count("named by") == 2
    assert "rule_title" in block.split("b in ")[1]
    assert "rule_title" not in block.split("a in ")[1].split("b in ")[0]
    ref = decode_row_ref(one["ref"])
    assert f"<code>{ref.generation}</code>" in block
    child = replace(ref, capability="srum_network_usage", child_id=7)
    written = page.render(
        collect.Report("IR-1", "inv-1", "t", 1, None, "now", [collect.Section("h", "x", [], [], [{**one, "ref": encode_row_ref(child)}])], [], {}),
        exported_at="now",
        version="v",
        row_of=None,
    )
    assert "<th>Child id</th><td><code>7</code>" in written


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda row: {**row, "ref": row["ref"].replace("event_timeline", "no_such").replace("EvtxDumpRunner", "a.b.C")}, "unknown capability"),
        (lambda row: {**row, "where": {**row["where"], "target_resource": {"is_null": True}}}, "does not hold"),
    ],
)
def test_a_ref_or_condition_that_cannot_be_checked_refuses_the_save(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[dict[str, Any]], dict[str, Any]],
    said: str,
) -> None:
    context, _ = _case(tmp_path, [_event(1)])
    investigation = Investigation(context)
    investigation.start(obs("o1"))
    bad = change(_named(context, "a", 1))
    # A store written before a column existed: the read gives no key for it.
    monkeypatch.setattr(investigation_ops, "read_row", lambda *args: {k: v for k, v in row_value.read_row(*args).items() if k != "target_resource"})
    failure = investigation.fail("draft", [{"op": "publish_report", "sections": [{"position": 1, **_section("s1", rows=[bad])}]}])

    assert failure.error_object.error_code == "E_RECORD_INVALID"
    assert "row mark 'a'" in failure.error_object.message
    assert said in failure.error_object.message


def test_every_row_error_of_a_call_is_returned_at_once(tmp_path: Path) -> None:
    """RPR-008: direct sections, staged sections and stage_section return all marks, without the values of the rows."""
    context, case_dir = _case(tmp_path, [_event(n, rule_title=f"title {n}") for n in range(1, 4)])
    investigation = Investigation(context)
    investigation.start(obs("o1"))
    one, two, three = (_named(context, mark, n) for n, mark in enumerate("abc", start=1))
    wrong = {**one, "ref": two["ref"]}
    first = _section("s1", rows=[wrong, three, {"mark": "x", "ref": 1, "where": {}}, {"mark": "c", **{k: three[k] for k in ("ref", "where")}}])
    second = _section("s2", rows=[{**two, "where": {"rule_title": "guess"}}, "nonsense"])
    direct = [{"position": 1, **first}, {"position": 2, **second}]
    staged = [{"op": "stage_section", "staging_id": "st", "position": n, **section} for n, section in enumerate((first, second), start=1)]
    publish = {"op": "publish_report", "staging_id": "st", "expected_sections": ["s1", "s2"]}
    for ops in ([{"op": "publish_report", "sections": direct}], staged, [*staged, publish]):
        error = investigation.fail("draft", ops).error_object
        assert error.error_code == "E_RECORD_INVALID"
        assert error.details["failed_marks"] == {"s1": ["x", "c", "a"], "s2": ["b"]}
        assert error.details["row_errors_total"] == len(error.details["row_errors"]) == 5
        assert {item["code"] for item in error.details["row_errors"]} == {"shape", "repeated_mark", "where_mismatch"}
        assert "nothing was written" in error.message
        assert "title 2" not in json.dumps([error.message, error.details])
    assert not investigation.read("status")["items"][0]["staging"]

    investigation.write("draft", [{"op": "stage_section", "staging_id": "st", "position": 1, **_section("s1", rows=[one, two])}])
    write_store(case_dir, HOST, ARTIFACT, "event_timeline", [_event(1)], source=EVTX)
    stale = investigation.fail("draft", [{**publish, "expected_sections": ["s1"]}]).error_object
    assert stale.details["failed_marks"] == {"s1": ["a", "b"]}
    assert [item["code"] for item in stale.details["row_errors"]] == ["ref_stale", "ref_stale"]

    many = [{**one, "mark": f"m{n}"} for n in range(60)]
    cut = investigation.fail("draft", [{"op": "publish_report", "sections": [{"position": 1, **_section("s1", rows=many)}]}]).error_object
    assert (len(cut.details["row_errors"]), cut.details["row_errors_omitted"]) == (50, 10)
    assert len(cut.details["failed_marks"]["s1"]) == 60


def test_row_errors_keep_their_positions_operations_and_limits(tmp_path: Path) -> None:
    """RPR-008: positions are those of ``rows`` as sent, each input is reported, and a draft is told what needs no store."""
    context, _ = _case(tmp_path, [_event(1), _event(2)])
    investigation = Investigation(context)
    investigation.start(obs("o1"))
    one, two = _named(context, "a", 1), _named(context, "b", 2)
    wrong = {**one, "ref": two["ref"]}
    rows = ["nonsense", wrong, {**two, "mark": "a"}]
    ops = [{"op": "stage_section", "staging_id": name, "position": 1, **_section("s1", rows=rows)} for name in ("st", "other")]
    details = investigation.fail("draft", ops).error_object.details
    found = [(item["op"], item["row"], item["code"]) for item in details["row_errors"]]
    assert found == [(n, row, code) for n in (0, 1) for row, code in ((0, "shape"), (1, "repeated_mark"), (1, "where_mismatch"))]

    loose = {**one, "where": {"rule_title": "guess"}}
    with pytest.raises(ToolFailure) as draft:
        parse_draft_sections([{"section_id": "s1", "rows": ["nonsense", loose, {**two, "ref": "no-ref"}]}])
    assert [(item["row"], item["code"]) for item in draft.value.error_object.details["row_errors"]] == [(0, "shape"), (1, "shape"), (2, "shape")]

    long = investigation.fail(
        "draft", [{"op": "publish_report", "sections": [{"position": 1, **_section("s1", rows=[{**one, "where": {"x" * 900: 1}}])}]}]
    )
    assert len(long.error_object.details["row_errors"][0]["reason"]) == 500


def test_a_publish_reads_again_the_rows_the_same_call_staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RPR-008: an analysis between the two operations of one call refuses the report."""
    context, case_dir = _case(tmp_path, [_event(1)])
    investigation = Investigation(context)
    investigation.start(obs("o1"))
    one = _named(context, "a", 1)
    staged = investigation_ops._Writer._op_stage_section

    def then_analyzed(writer: Any, op: Any) -> None:  # noqa: ANN401
        staged(writer, op)
        write_store(case_dir, HOST, ARTIFACT, "event_timeline", [_event(1), _event(2)], source=EVTX)

    monkeypatch.setattr(investigation_ops._Writer, "_op_stage_section", then_analyzed)
    ops = [
        {"op": "stage_section", "staging_id": "st", "position": 1, **_section("s1", rows=["nonsense", one])},
        {"op": "publish_report", "staging_id": "st", "expected_sections": ["s1"]},
    ]
    details = investigation.fail("draft", ops).error_object.details
    assert [(item["op"], item["row"], item["code"]) for item in details["row_errors"]] == [(0, 0, "shape"), (1, 1, "ref_stale")]
