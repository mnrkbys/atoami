# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The HTML document of an exported report: header, sections and the appendix of cited observations."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from typing import TYPE_CHECKING, Any

from atoami.report.location import location
from atoami.report.markup import markdown, text

if TYPE_CHECKING:
    from collections.abc import Callable

    from atoami.report.collect import Judgment, Observation, Report, Row

#: A longer value is cut, and the page says so.
MAX_VALUE_CHARS = 4000
#: Once the rows of the appendix would pass this, the later citations are written without their row.
MAX_ROW_BYTES = 20 * 1024 * 1024
#: A value in the short form of a place in the source.
MAX_PLACE_CHARS = 200

#: Hiragana and katakana: only Japanese is written with them, so their presence says the report is Japanese.
_KANA = re.compile("[\u3041-\u3096\u30a1-\u30fa\u31f0-\u31ff\uff66-\uff9f]")

# Greys, and one purple for the confidence cells of the report text: another colour would read as safe or dangerous.
_STYLE = """
* { box-sizing: border-box; }
body { font-family: system-ui, sans-serif; line-height: 1.7; margin: 0; color: #222; }
a { color: #222; }
.layout { display: grid; grid-template-columns: 16rem minmax(0, 1fr); max-width: 92rem; margin: auto; }
nav { position: sticky; top: 0; align-self: start; max-height: 100vh; overflow: auto; padding: 1.5rem 1rem; font-size: 0.9rem; }
nav ul { list-style: none; padding: 0; margin: 0; }
nav ul ul { padding-left: 1rem; }
main { padding: 1.5rem 2rem; min-width: 0; border-left: 1px solid #ccc; }
nav, main { overflow-wrap: anywhere; }
h2 { border-bottom: 2px solid #222; margin-top: 2.5rem; }
table { border-collapse: collapse; display: block; overflow-x: auto; margin: 0.5rem 0; }
th, td { border: 1px solid #bbb; padding: 0.25rem 0.6rem; text-align: left; vertical-align: top; overflow-wrap: normal; }
th { background: #f2f2f2; }
code, pre { font-family: ui-monospace, monospace; background: #f2f2f2; }
code { overflow-wrap: anywhere; }
pre { padding: 0.5rem; white-space: pre-wrap; overflow-wrap: anywhere; }
pre code { background: none; }
.notice { border: 2px solid #222; padding: 0.5rem 1rem; }
.index { background: #f7f7f7; border: 1px solid #ccc; padding: 0.5rem 1rem; }
.judgment { border: 1px solid #bbb; border-radius: 6px; padding: 0.5rem 1rem; margin: 1rem 0; }
.basis { display: inline-block; border: 1px solid #222; border-radius: 4px; padding: 0 0.4rem; font-size: 0.85rem; font-weight: 600; }
.basis-observed { background: #333; color: #fff; }
.basis-supported { background: #ddd; }
.basis-hypothesis { border-style: dashed; }
.observation, .reference { border-left: 3px solid #ccc; padding-left: 0.8rem; margin: 0.8rem 0; }
.level { display: inline-block; border: 1px solid #5b2d8e; border-radius: 4px; padding: 0 0.4rem; white-space: nowrap; }
.level-high { background: #5b2d8e; color: #fff; }
.level-medium { background: #e3d5f2; }
.level-low { border-style: dashed; }
.fact { font-weight: 600; margin: 0.1rem 0; }
.when, .place, .muted, .cut { color: #555; font-size: 0.9rem; margin: 0.1rem 0; }
summary { cursor: pointer; font-size: 0.9rem; }
:target { outline: 3px solid #777; outline-offset: 3px; }
@media (max-width: 60rem) { .layout { display: block; } nav { position: static; max-height: none; } main { border: 0; padding: 1rem; } }
@media print { nav { display: none; } .layout { display: block; } main { border: 0; padding: 0; } table { display: table; } }
"""

_BASIS = {
    "observed": "what the original records or bytes show directly",
    "supported": "an inference tied together by independent evidence",
    "hypothesis": "competing explanations remain",
}
_BASIS_NOTE = (
    "The mark says what a finding rests on. It is not a rating of danger or safety, and it is not the High, Medium or Low confidence "
    "written in the text of the report."
)
_LEVEL_NOTE = (
    "The purple shade of a Confidence cell shows the confidence the report states for that judgment (not the Basis of a finding). "
    "It is not a rating of danger or safety."
)
_PRINT_NOTE = "Folded parts are printed only when they are open."

NOTICE_WITH_ROWS = (
    "This file holds the report, the facts and tool arguments of its observations and the stored rows they cite. "
    "Rows can contain secrets, for example in command lines or settings. Check the contents before you pass the file on."
)
NOTICE_WITHOUT_ROWS = (
    "This file holds the report and the facts, tool arguments and locators (including the values a row was cited by) of its observations, "
    "without the stored rows. They can still contain sensitive values. Check the contents before you pass the file on."
)


def _value(value: Any) -> str:  # noqa: ANN401 -- any stored value
    """One value of evidence as a code span, cut at :data:`MAX_VALUE_CHARS`."""
    shown = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    note = ""
    if len(shown) > MAX_VALUE_CHARS:
        note = f' <span class="cut">(cut: {MAX_VALUE_CHARS:,} of {len(shown):,} characters)</span>'
        shown = shown[:MAX_VALUE_CHARS]
    return f"<code>{text(shown)}</code>{note}"


def _pairs(pairs: list[tuple[str, str]]) -> str:
    """A two-column table; the second item of each pair is HTML already."""
    return "<table>" + "".join(f"<tr><th>{text(name)}</th><td>{cell}</td></tr>" for name, cell in pairs) + "</table>"


def _row_html(row: Row) -> str:
    if row.values is None:
        return f"<p>Row not written: {text(row.reason or '')}.</p>"
    held = [(name, _value(value)) for name, value in row.values.items() if value is not None]
    left = len(row.values) - len(held)
    note = f'<p class="muted">Not shown: {left} column{"" if left == 1 else "s"} without a value.</p>' if left else ""
    return f"<p>Row:</p>{_pairs(held)}{note}"


class _Rows:
    """The rows of the appendix, held to their total size."""

    def __init__(self) -> None:
        self.used = 0
        self.full = False

    def add(self, row: Row) -> str:
        if not self.full:
            written = _row_html(row)
            size = len(written.encode("utf-8"))
            if self.used + size <= MAX_ROW_BYTES:
                self.used += size
                return written
            self.full = True
        return f'<p class="cut">Row not written: the rows of this file reached {MAX_ROW_BYTES // (1024 * 1024)} MiB.</p>'


def _place(body: dict[str, Any]) -> str:
    parts = []
    for label, value in location(body["tool"], body["locator"], body["arguments"]):
        shown = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        cut = "…" if len(shown) > MAX_PLACE_CHARS else ""
        parts.append(f"{text(label)} <code>{text(shown[:MAX_PLACE_CHARS])}</code>{cut}".strip())
    return " · ".join(parts) if parts else _value(body["locator"])


def _time(utc: str) -> str:
    """``utc`` without the zeros a fraction of a second ends in; the stored text is shown with the source."""
    return re.sub(r"\.(\d*?)0+Z$", lambda found: f".{found[1]}Z" if found[1] else "Z", utc)


class _Page:
    """The parts of one document: each observation is written in full once, where it is first placed, and linked from then on."""

    def __init__(self, report: Report, row_of: Callable[[Observation], Row | None] | None) -> None:
        self.report = report
        self.row_of = row_of
        self.rows = _Rows()
        self.numbers = {observation_id: number for number, observation_id in enumerate(report.observations, start=1)}
        self.anchors = {id(judgment): f"judgment-{number}" for number, judgment in enumerate(report.judgments, start=1)}
        self.written: set[str] = set()

    def name(self, judgment: Judgment) -> str:
        return f"{judgment.kind} {judgment.entity_id} version {judgment.version}"

    def title(self, judgment: Judgment) -> str:
        key = "statement" if judgment.kind == "finding" else "counterpart"
        return judgment.body.get(key) or judgment.entity_id

    def mark(self, judgment: Judgment) -> str:
        confidence = judgment.body.get("confidence")
        return f' <span class="basis basis-{confidence}">Basis: {confidence}</span>' if confidence in _BASIS else ""

    def line(self, observation_id: str) -> str:
        body = self.report.observations[observation_id].body
        link = f'<a href="#observation-{self.numbers[observation_id]}">{text(observation_id)}</a>'
        observation = self.report.observations[observation_id]
        withdrawn = " (withdrawn)" if observation.withdrawn else ""
        when = "no time" if body["utc"] is None else _time(body["utc"])
        return f"{link}{withdrawn}: {text(when)} — {_value(body['fact'])}"

    def observation(self, observation_id: str) -> str:
        if observation_id in self.written:
            return f'<div class="reference">{self.line(observation_id)}</div>'
        self.written.add(observation_id)
        observation = self.report.observations[observation_id]
        body = observation.body
        folded = [
            ("Observation", f"{_value(observation_id)} version {observation.version}"),
            ("Artifact", _value(body["artifact_id"])),
            ("Time (stored)", _value(body["utc"]) if body["utc"] is not None else "none"),
            ("Tool", _value(body["tool"])),
            ("Arguments", _value(body["arguments"])),
            ("Locator", _value(body["locator"])),
        ]
        row = None if self.row_of is None else self.row_of(observation)
        written = "" if row is None else self.rows.add(row)
        when = f"{text(_time(body['utc']))} (UTC)" if body["utc"] is not None else "No time"
        withdrawn = '<p class="muted">This observation was withdrawn.</p>' if observation.withdrawn else ""
        return (
            f'<div class="observation" id="observation-{self.numbers[observation_id]}">'
            f'<p class="when">{when} · {text(body["time_meaning"])}</p><p class="fact">{_value(body["fact"])}</p>'
            f'<p class="place">{_value(body["host_id"])} · {_place(body)}</p>{withdrawn}'
            f"<details><summary>Source of {text(observation_id)}</summary>{_pairs(folded)}{written}</details></div>"
        )

    def judgment(self, judgment: Judgment) -> str:
        body = judgment.body
        fields = [("Question", "question"), ("Target", "target"), ("Period", "period"), ("Another explanation", "alternative")]
        if judgment.kind == "candidate":
            fields = [("Why a candidate", "reason"), ("Next check", "next_check")]
        pairs = [(label, _value(body[key])) for label, key in fields if body.get(key)]
        if body.get("hosts"):
            pairs.append(("Hosts", ", ".join(_value(host) for host in body["hosts"])))
        cited = ", ".join(f'<a href="#section-{index + 1}">{text(self.report.sections[index].heading)}</a>' for index in judgment.sections)
        pairs.append(("Cited in", cited))
        note = judgment.role == "note"
        state = '<p class="muted">Not a current judgment: this version had been replaced or withdrawn.</p>' if note else ""
        rested = "Observations this version rested on (not the grounds for replacing or withdrawing it)" if note else "Observations"
        observations = "".join(self.observation(item) for item in judgment.observation_ids) or '<p class="muted">None.</p>'
        return (
            f'<article class="judgment" id="{self.anchors[id(judgment)]}"><h4>{_value(self.title(judgment))}{self.mark(judgment)}</h4>'
            f'<p class="muted">{text(self.name(judgment))}</p>{state}{_pairs(pairs)}<p>{rested}:</p>{observations}</article>'
        )

    def index(self, section_number: int) -> str:
        """What a section rests on, before its text."""
        section = self.report.sections[section_number]
        items = [
            f'<li><a href="#{self.anchors[id(judgment)]}">{text(self.name(judgment))}</a>: {_value(self.title(judgment))}'
            f"{self.mark(judgment)}{' (not current)' if judgment.role == 'note' else ''}</li>"
            for judgment in section.judgments
        ]
        items.extend(f"<li>{self.line(item)}</li>" for item in section.observation_ids)
        listed = f"<ul>{''.join(items)}</ul>" if items else "<p>None.</p>"
        return f'<aside class="index"><p>Findings and evidence of this section</p>{listed}</aside>'

    def sources(self) -> tuple[str, list[tuple[str, str]]]:
        """The closing part, and the ``(anchor, title)`` of each of its groups."""
        asserted = [judgment for judgment in self.report.judgments if judgment.role == "assert"]
        groups = [
            ("sources-findings", "Findings", [j for j in asserted if j.kind == "finding"]),
            ("sources-candidates", "Candidates", [j for j in asserted if j.kind == "candidate"]),
            ("sources-earlier", "Earlier and withdrawn versions", [j for j in self.report.judgments if j.role == "note"]),
        ]
        parts, headings = [], []
        for anchor, title, judgments in groups:
            if judgments:
                headings.append((anchor, title))
                parts.append(f'<h3 id="{anchor}">{title}</h3>' + "".join(self.judgment(judgment) for judgment in judgments))
        grouped = {item for judgment in self.report.judgments for item in judgment.observation_ids}
        direct = [item for section in self.report.sections for item in section.observation_ids if item not in grouped]
        if direct:
            headings.append(("sources-direct", "Observations cited directly"))
            ordered = sorted(
                dict.fromkeys(direct),
                key=lambda item: (self.report.observations[item].body["utc"] is None, self.report.observations[item].body["utc"] or "", item),
            )
            parts.append('<h3 id="sources-direct">Observations cited directly</h3>' + "".join(self.observation(item) for item in ordered))
        legend = "".join(f'<li><span class="basis basis-{name}">Basis: {name}</span> {meaning}</li>' for name, meaning in _BASIS.items())
        head = f'<h2 id="sources">Findings and evidence</h2><p>{_BASIS_NOTE}</p><ul>{legend}</ul>'
        return head + "".join(parts), headings


def render(report: Report, *, exported_at: str, version: str, row_of: Callable[[Observation], Row | None] | None) -> str:
    """The whole document. ``row_of`` reads a citation's row; ``None`` leaves the rows out."""
    notice = NOTICE_WITHOUT_ROWS if row_of is None else NOTICE_WITH_ROWS
    style_hash = base64.b64encode(hashlib.sha256(_STYLE.encode("utf-8")).digest()).decode("ascii")
    header = [
        ("Case", _value(report.case_id)),
        ("Investigation", _value(report.investigation_id)),
        ("Report", f"{report.report_no}{f' ({text(report.label)})' if report.label else ''}"),
        ("Saved (UTC)", text(report.saved_at)),
        ("Exported (UTC)", text(exported_at)),
        ("AtoAmi", text(version)),
    ]
    written = [report.title, *(part for section in report.sections for part in (section.heading, section.text))]
    language = ' lang="ja"' if any(_KANA.search(part) for part in written) else ""
    page = _Page(report, row_of)
    sections = [
        f'<section id="section-{number}">\n<h2>{text(section.heading)}</h2>\n{page.index(number - 1)}\n{markdown(section.text)}\n</section>\n'
        for number, section in enumerate(report.sections, start=1)
    ]
    legend = f'<p class="muted">{_LEVEL_NOTE}</p>\n' if any('<span class="level ' in section for section in sections) else ""
    sources, groups = page.sources()
    contents = "".join(f'<li><a href="#section-{number}">{text(section.heading)}</a></li>' for number, section in enumerate(report.sections, 1))
    inner = "".join(f'<li><a href="#{anchor}">{title}</a></li>' for anchor, title in groups)
    contents += f'<li><a href="#sources">Findings and evidence</a><ul>{inner}</ul></li>'
    return "".join(
        [
            f'<!DOCTYPE html>\n<html{language}>\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width">\n',
            f"<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'sha256-{style_hash}'\">\n",
            f'<title>{text(report.title)}</title>\n<style>{_STYLE}</style>\n</head>\n<body>\n<div class="layout">\n',
            f"<nav><ul>{contents}</ul></nav>\n<main>\n",
            f'<h1>{text(report.title)}</h1>\n<p class="notice">{text(notice)}</p>\n{_pairs(header)}\n<p class="muted">{_PRINT_NOTE}</p>\n{legend}',
            *sections,
            sources,
            "\n</main>\n</div>\n</body>\n</html>\n",
        ]
    )
