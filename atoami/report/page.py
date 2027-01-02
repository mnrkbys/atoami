# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The HTML document of an exported report: header, sections and the appendix of cited observations."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from typing import TYPE_CHECKING, Any

from atoami.mcp.row_ref import decode_row_ref
from atoami.report.location import location
from atoami.report.markup import Target, markdown, markers, text

if TYPE_CHECKING:
    from collections.abc import Callable

    from atoami.report.collect import Judgment, Observation, Report, Row, Section

#: A longer value is cut, and the page says so.
MAX_VALUE_CHARS = 4000
#: Once the rows of the appendix would pass this, the later citations are written without their row.
MAX_ROW_BYTES = 20 * 1024 * 1024
#: A value in the short form of a place in the source.
MAX_PLACE_CHARS = 200

#: Hiragana and katakana: only Japanese is written with them, so their presence says the report is Japanese.
_KANA = re.compile("[\u3041-\u3096\u30a1-\u30fa\u31f0-\u31ff\uff66-\uff9f]")

# The marks stay apart from the page's colours: a finding's Basis is grey and a confidence level purple, and neither is red, green or
# blue, which would read as safe or dangerous. The Japanese fonts apply to a page marked Japanese only.
_STYLE = """
* { box-sizing: border-box; }
body { margin: 0; color: #1c2430; background: #f6f7f9; font: 16px/1.75 system-ui, sans-serif; }
:lang(ja) body { font-family: system-ui, "Yu Gothic UI", "Hiragino Sans", sans-serif; }
a { color: #1f5fa8; }
.layout { display: grid; grid-template-columns: 16rem minmax(0, 1fr); max-width: 92rem; margin: auto; }
nav { position: sticky; top: 0; align-self: start; max-height: 100vh; overflow: auto; padding: 2rem 1.25rem; font-size: 0.9rem; }
nav ul { list-style: none; padding: 0; margin: 0; }
nav ul ul { padding-left: 1rem; }
nav li { margin: 0.35rem 0; }
nav a { text-decoration: none; }
main { background: #fff; padding: 2.5rem 3rem; min-width: 0; border-left: 1px solid #d9dee5; border-right: 1px solid #d9dee5; }
nav, main { overflow-wrap: anywhere; }
h1 { font-size: 1.8rem; line-height: 1.35; margin: 0.2rem 0 1rem; }
h2 { font-size: 1.4rem; margin: 3rem 0 1rem; padding-bottom: 0.4rem; border-bottom: 2px solid #1c2430; }
h3, h4, h5 { font-size: 1.08rem; line-height: 1.5; margin: 2rem 0 0.6rem; }
h6 { font-size: 1rem; margin: 1.4rem 0 0.4rem; }
.scroll { overflow-x: auto; margin: 1rem 0; }
table { border-collapse: collapse; width: 100%; font-size: 0.9rem; line-height: 1.55; }
th, td { border-bottom: 1px solid #d9dee5; padding: 0.5rem 0.7rem; text-align: left; vertical-align: top; overflow-wrap: normal; }
thead th { background: #f6f7f9; border-bottom: 2px solid #b9c1cc; }
tbody th { font-weight: 500; color: #5b6675; }
code, pre { font-family: ui-monospace, Consolas, monospace; background: #eef1f5; }
code { font-size: 0.92em; padding: 0.05em 0.3em; border-radius: 3px; overflow-wrap: anywhere; }
pre { padding: 0.8rem; border-radius: 6px; white-space: pre-wrap; overflow-wrap: anywhere; }
pre code { background: none; padding: 0; }
hr { border: 0; border-top: 1px solid #d9dee5; }
.facts { display: flex; flex-wrap: wrap; gap: 0.4rem 2rem; color: #5b6675; font-size: 0.9rem; }
.facts b { color: #1c2430; font-weight: 600; }
.notice { background: #fff6e5; border: 1px solid #e8c277; border-radius: 6px; padding: 0.6rem 1rem; font-size: 0.9rem; margin: 1.25rem 0; }
.index { background: #f6f7f9; border: 1px solid #d9dee5; border-radius: 6px; padding: 0.8rem 1.1rem; font-size: 0.92rem; margin: 0 0 1.5rem; }
.index p { margin: 0; font-weight: 600; }
.index ul { margin: 0.3rem 0 0; padding-left: 1.2rem; }
.judgment { border: 1px solid #d9dee5; border-radius: 8px; padding: 1.1rem 1.4rem; margin: 1.25rem 0; }
.judgment h4 { margin: 0; }
.basis { display: inline-block; border: 1.5px solid #333; border-radius: 4px; padding: 0 0.5rem; font-size: 0.8rem; font-weight: 600;
  white-space: nowrap; }
.basis-observed { background: #333; color: #fff; }
.basis-supported { background: #ddd; color: #222; }
.basis-hypothesis { background: #fff; color: #333; border-style: dashed; }
.level { display: inline-block; border: 1px solid #5b2d8e; border-radius: 4px; padding: 0 0.4rem; white-space: nowrap; }
.level-high { background: #5b2d8e; color: #fff; }
.level-medium { background: #e3d5f2; }
.level-low { border-style: dashed; }
.observation, .reference { border-left: 2px solid #d9dee5; padding-left: 1.1rem; margin: 1.1rem 0; }
.fact { font-weight: 600; margin: 0.1rem 0; }
.when, .place, .muted, .cut { color: #5b6675; font-size: 0.88rem; margin: 0.2rem 0; }
.when { font-variant-numeric: tabular-nums; }
details { margin: 0.3rem 0; }
summary { cursor: pointer; color: #1f5fa8; font-size: 0.9rem; }
details table { width: auto; }
:target { outline: 3px solid #f0b429; outline-offset: 4px; }
@media (max-width: 60rem) { .layout { display: block; } nav { position: static; max-height: none; padding: 1rem; } main { border: 0;
  padding: 1.25rem; } }
@media print { nav { display: none; } .layout { display: block; } body { background: #fff; font-size: 10.5pt; }
  main { border: 0; padding: 0; } .scroll { overflow: visible; } }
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
NOTICE_TEXT_ONLY = "This file holds the report text alone. It can contain sensitive values. Check the contents before you pass the file on."
_NOTHING_CITED = "This report cites no recorded finding or observation and names no row: its only sources are those its text names."


def cites(report: Report) -> bool:
    """Whether any section of ``report`` cites a finding, a candidate, an observation or a row."""
    return any(cites_any(section) for section in report.sections)


def notice(report: Report, *, rows: bool) -> str:
    """What the file holds, said at its top and on standard error."""
    if not cites(report):
        return NOTICE_TEXT_ONLY
    return NOTICE_WITH_ROWS if rows else NOTICE_WITHOUT_ROWS


def cites_any(section: Section) -> bool:
    return bool(section.judgments or section.observation_ids or section.rows)


def _cited(section: Section) -> set[str]:
    """The observations ``section`` cites, itself or through a finding or candidate version it names."""
    return set(section.observation_ids).union(*(judgment.observation_ids for judgment in section.judgments))


def unresolved_markers(report: Report) -> list[tuple[str, str]]:
    """The ``(section heading, observation id)`` of the markers the page leaves as text."""
    return [
        (section.heading, f"{kind}:{found}")
        for section in report.sections
        for kind, known in (("obs", _cited(section)), ("row", {item["mark"] for item in section.rows}))
        for found in markers(section.text, kind)
        if found not in known
    ]


def _cut(value: Any) -> tuple[str, str]:  # noqa: ANN401 -- any stored value
    """``value`` as escaped text of at most :data:`MAX_VALUE_CHARS`, and the note saying it was cut."""
    shown = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    note = ""
    if len(shown) > MAX_VALUE_CHARS:
        note = f' <span class="cut">(cut: {MAX_VALUE_CHARS:,} of {len(shown):,} characters)</span>'
        shown = shown[:MAX_VALUE_CHARS]
    return text(shown), note


def _value(value: Any) -> str:  # noqa: ANN401 -- any stored value
    """One value of evidence as a code span."""
    shown, note = _cut(value)
    return f"<code>{shown}</code>{note}"


def _prose(value: Any) -> str:  # noqa: ANN401 -- any stored value
    """What the investigator wrote, in the page's own type."""
    return "".join(_cut(value))


def _revised(version: int) -> str:
    """Said only of a record that was corrected; the folded part always has the version."""
    return f" (revised, version {version})" if version > 1 else ""


def _pairs(pairs: list[tuple[str, str]]) -> str:
    """A two-column table; the second item of each pair is HTML already."""
    rows = "".join(f"<tr><th>{text(name)}</th><td>{cell}</td></tr>" for name, cell in pairs)
    return f'<div class="scroll"><table>{rows}</table></div>'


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


_DIRECT_NOTE = "Facts that a section of the report cites directly and that no finding or candidate cited here rests on."


_ROWS_NOTE = "Rows the text points at. They are not findings or observations: nothing is stated about them beyond the text."


class _Page:
    """The parts of one document: each observation is written in full once, where it is first placed, and linked from then on."""

    def __init__(self, report: Report, row_of: Callable[[Observation], Row | None] | None, named_row: Callable[[str], Row] | None) -> None:
        self.report = report
        self.row_of = row_of
        self.named_row = named_row
        #: Each named row once, whatever sections and marks name it, in the order the report first does.
        self.row_numbers = {ref: number for number, ref in enumerate(dict.fromkeys(i["ref"] for s in report.sections for i in s.rows), start=1)}
        self.rows = _Rows()
        self.numbers = {observation_id: number for number, observation_id in enumerate(report.observations, start=1)}
        self.anchors = {id(judgment): f"judgment-{number}" for number, judgment in enumerate(report.judgments, start=1)}
        self.written: set[str] = set()

    def name(self, judgment: Judgment) -> str:
        state = f" (not current, version {judgment.version})" if judgment.role == "note" else _revised(judgment.version)
        return f"{judgment.kind} {judgment.entity_id}{state}"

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
        state = f" (withdrawn, version {observation.version})" if observation.withdrawn else _revised(observation.version)
        when = "no time" if body["utc"] is None else _time(body["utc"])
        return f"{link}{state}: {text(when)} — {_prose(body['fact'])}"

    def links(self, sections: list[int]) -> str:
        return ", ".join(f'<a href="#section-{index + 1}">{text(self.report.sections[index].heading)}</a>' for index in sections)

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
        withdrawn = f'<p class="muted">This observation was withdrawn (version {observation.version}).</p>' if observation.withdrawn else ""
        sections = [index for index, section in enumerate(self.report.sections) if observation_id in section.observation_ids]
        back = "" if not sections else f'<p class="muted">{text(observation_id)} · Cited in {self.links(sections)}</p>'
        revised = (
            ""
            if observation.withdrawn or observation.version == 1
            else f'<p class="muted">{_revised(observation.version).strip(" ()").capitalize()}.</p>'
        )
        return (
            f'<div class="observation" id="observation-{self.numbers[observation_id]}">{back}'
            f'<p class="when">{when} · {text(body["time_meaning"])}</p><p class="fact">{_prose(body["fact"])}</p>'
            f'<p class="place">{_value(body["host_id"])} · {_place(body)}</p>{withdrawn}{revised}'
            f"<details><summary>Source of {text(observation_id)}</summary>{_pairs(folded)}{written}</details></div>"
        )

    def judgment(self, judgment: Judgment) -> str:
        body = judgment.body
        # The links back to the text come near the top of the table, so a long row below does not bury them.
        before, after = [("Target", "target"), ("Period", "period")], [("Another explanation", "alternative"), ("Question", "question")]
        if judgment.kind == "candidate":
            before, after = [], [("Why a candidate", "reason"), ("Next check", "next_check")]
        pairs = [(label, _prose(body[key])) for label, key in before if body.get(key)]
        pairs.append(("Cited in", self.links(judgment.sections)))
        if body.get("hosts"):
            pairs.append(("Hosts", ", ".join(_prose(host) for host in body["hosts"])))
        pairs.extend((label, _prose(body[key])) for label, key in after if body.get(key))
        record = f"<details><summary>Record of {text(judgment.entity_id)}</summary>{_pairs([('Version', str(judgment.version))])}</details>"
        note = judgment.role == "note"
        state = '<p class="muted">Not a current judgment: this version had been replaced or withdrawn.</p>' if note else ""
        rested = "Observations this version rested on (not the grounds for replacing or withdrawing it)" if note else "Observations"
        observations = "".join(self.observation(item) for item in judgment.observation_ids) or '<p class="muted">None.</p>'
        return (
            f'<article class="judgment" id="{self.anchors[id(judgment)]}"><h4>{_prose(self.title(judgment))}{self.mark(judgment)}</h4>'
            f'<p class="muted">{text(self.name(judgment))}</p>{state}{_pairs(pairs)}{record}<p>{rested}:</p>{observations}</article>'
        )

    def text(self, section: Section) -> str:
        """A section's own text, its markers linked to the observations it cites."""
        targets = {f"obs:{item}": Target(f"observation-{self.numbers[item]}", self.report.observations[item].withdrawn) for item in _cited(section)}
        targets.update({f"row:{item['mark']}": Target(f"row-{self.row_numbers[item['ref']]}") for item in section.rows})
        return markdown(section.text, targets)

    def index(self, section_number: int) -> str:
        """What a section rests on, before its text."""
        section = self.report.sections[section_number]
        if not section.judgments and not section.observation_ids and not section.rows:
            return ""
        items = [
            f'<li><a href="#{self.anchors[id(judgment)]}">{text(self.name(judgment))}</a>: {_prose(self.title(judgment))}{self.mark(judgment)}</li>'
            for judgment in section.judgments
        ]
        items.extend(f"<li>{self.line(item)}</li>" for item in section.observation_ids)
        if section.rows:
            links = ", ".join(f'<a href="#row-{self.row_numbers[item["ref"]]}">{text(item["mark"])}</a>' for item in section.rows)
            items.append(f"<li>Rows named by the text: {links}</li>")
        return f'<aside class="index"><p>Findings and evidence of this section</p><ul>{"".join(items)}</ul></aside>'

    def named_rows(self) -> str:
        """The rows the text names: what each is, the values it was named by, and the stored row."""
        written: dict[str, str] = {}
        for section in self.report.sections:
            for item in section.rows:
                ref = item["ref"]
                if ref in written:
                    continue
                target = decode_row_ref(ref)
                place = " · ".join(
                    f"{label} {_value(value)}"
                    for label, value in (("host", target.host_id), ("artifact", target.artifact_id), ("capability", target.capability))
                )
                child = [] if target.child_id is None else [("Child id", _value(target.child_id))]
                folded = _pairs(
                    [("Source", _value(target.source)), ("Row id", _value(target.row_id)), *child, ("Store generation", _value(target.generation))]
                )
                row = "" if self.named_row is None else self.rows.add(self.named_row(ref))
                using = [(s, i) for s, other in enumerate(self.report.sections) for i in other.rows if i["ref"] == ref]
                # Each mark keeps its own ``where``: two sections may name one row by different values.
                named_by = "".join(f'<p class="place">{text(i["mark"])} in {self.links([s])}: named by {_value(i["where"])}</p>' for s, i in using)
                marks = ", ".join(dict.fromkeys(i["mark"] for _, i in using))
                written[ref] = (
                    f'<div class="observation" id="row-{self.row_numbers[ref]}"><p class="place">{place}</p>{named_by}'
                    f"<details><summary>Row {text(marks)}</summary>{folded}{row}</details></div>"
                )
        return "".join(written.values())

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
            heading = f'<h3 id="sources-direct">Observations cited directly</h3><p class="muted">{_DIRECT_NOTE}</p>'
            parts.append(heading + "".join(self.observation(item) for item in ordered))
        if self.row_numbers:
            headings.append(("sources-rows", "Rows named by the text"))
            parts.append(f'<h3 id="sources-rows">Rows named by the text</h3><p class="muted">{_ROWS_NOTE}</p>{self.named_rows()}')
        legend = "".join(f'<li><span class="basis basis-{name}">Basis: {name}</span> {meaning}</li>' for name, meaning in _BASIS.items())
        head = f'<h2 id="sources">Findings and evidence</h2><p>{_BASIS_NOTE}</p><ul>{legend}</ul>'
        return head + "".join(parts), headings


def render(
    report: Report,
    *,
    exported_at: str,
    version: str,
    row_of: Callable[[Observation], Row | None] | None,
    named_row: Callable[[str], Row] | None = None,
) -> str:
    """The whole document. ``row_of`` reads a citation's row and ``named_row`` a row the text names; ``None`` leaves the rows out."""
    style_hash = base64.b64encode(hashlib.sha256(_STYLE.encode("utf-8")).digest()).decode("ascii")
    header = [
        ("Case", report.case_id),
        ("Investigation", report.investigation_id),
        ("Report", f"{report.report_no}{f' ({report.label})' if report.label else ''}"),
        ("Saved (UTC)", report.saved_at),
        ("Exported (UTC)", exported_at),
        ("AtoAmi", version),
    ]
    facts = "".join(f"<span>{name} <b>{text(value)}</b></span>" for name, value in header)
    written = [report.title, *(part for section in report.sections for part in (section.heading, section.text))]
    language = ' lang="ja"' if any(_KANA.search(part) for part in written) else ""
    page = _Page(report, row_of, named_row)
    sections = [
        f'<section id="section-{number}">\n<h2>{text(section.heading)}</h2>\n{page.index(number - 1)}\n{page.text(section)}\n</section>\n'
        for number, section in enumerate(report.sections, start=1)
    ]
    legend = f'<p class="muted">{_LEVEL_NOTE}</p>\n' if any('<span class="level ' in section for section in sections) else ""
    cited = cites(report)
    sources, groups = page.sources() if cited else ("", [])
    contents = "".join(f'<li><a href="#section-{number}">{text(section.heading)}</a></li>' for number, section in enumerate(report.sections, 1))
    inner = "".join(f'<li><a href="#{anchor}">{title}</a></li>' for anchor, title in groups)
    if cited:
        contents += f'<li><a href="#sources">Findings and evidence</a><ul>{inner}</ul></li>'
    return "".join(
        [
            f'<!DOCTYPE html>\n<html{language}>\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width">\n',
            f"<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'sha256-{style_hash}'\">\n",
            f'<title>{text(report.title)}</title>\n<style>{_STYLE}</style>\n</head>\n<body>\n<div class="layout">\n',
            f"<nav><ul>{contents}</ul></nav>\n<main>\n",
            f'<h1>{text(report.title)}</h1>\n<p class="notice">{text(notice(report, rows=row_of is not None))}</p>\n<div class="facts">{facts}</div>\n<p class="muted">{_PRINT_NOTE if cited else _NOTHING_CITED}</p>\n{legend}',
            *sections,
            sources,
            "\n</main>\n</div>\n</body>\n</html>\n",
        ]
    )
