# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The HTML document of an exported report: header, sections and the appendix of cited observations."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from typing import TYPE_CHECKING, Any

from atoami.report.markup import markdown, text

if TYPE_CHECKING:
    from collections.abc import Callable

    from atoami.report.collect import Observation, Report, Row

#: A longer value is cut, and the page says so.
MAX_VALUE_CHARS = 4000
#: Once the rows of the appendix would pass this, the later citations are written without their row.
MAX_ROW_BYTES = 20 * 1024 * 1024

#: Hiragana and katakana: only Japanese is written with them, so their presence says the report is Japanese.
_KANA = re.compile("[\u3041-\u3096\u30a1-\u30fa\u31f0-\u31ff\uff66-\uff9f]")

_STYLE = """
body { font-family: system-ui, sans-serif; line-height: 1.6; margin: 2rem auto; max-width: 70rem; padding: 0 1rem; }
table { border-collapse: collapse; margin: 0.5rem 0; }
th, td { border: 1px solid #999; padding: 0.2rem 0.5rem; text-align: left; vertical-align: top; }
code, pre { font-family: ui-monospace, monospace; background: #f2f2f2; }
code { overflow-wrap: anywhere; }
pre { padding: 0.5rem; white-space: pre-wrap; overflow-wrap: anywhere; }
pre code { background: none; }
.notice { border: 2px solid #b00; padding: 0.5rem 1rem; }
.cut { color: #b00; }
.observation { border-top: 1px solid #999; }
"""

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
    return "<p>Row:</p>" + _pairs([(name, _value(value)) for name, value in row.values.items()])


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


def _observation(number: int, observation: Observation, report: Report, row: str) -> str:
    body = observation.body
    cited = []
    for index, through in observation.cited_by:
        link = f'<a href="#section-{index + 1}">{text(report.sections[index].heading)}</a>'
        cited.append(f"<li>{link}{f' through {text(through)}' if through else ''}</li>")
    withdrawn = " (withdrawn)" if observation.withdrawn else ""
    pairs = [
        ("Host", _value(body["host_id"])),
        ("Artifact", _value(body["artifact_id"])),
        ("Time", _value(body["utc"]) if body["utc"] is not None else "none"),
        ("Time meaning", _value(body["time_meaning"])),
        ("Fact", _value(body["fact"])),
        ("Tool", _value(body["tool"])),
        ("Arguments", _value(body["arguments"])),
        ("Locator", _value(body["locator"])),
    ]
    return (
        f'<div class="observation" id="observation-{number}"><h3>{text(observation.observation_id)} '
        f"version {observation.version}{withdrawn}</h3><ul>{''.join(cited)}</ul>{_pairs(pairs)}{row}</div>"
    )


def render(report: Report, *, exported_at: str, version: str, row_of: Callable[[Observation], Row | None] | None) -> str:
    """The whole document. ``row_of`` reads a citation's row; ``None`` leaves the rows out."""
    notice = NOTICE_WITHOUT_ROWS if row_of is None else NOTICE_WITH_ROWS
    style_hash = base64.b64encode(hashlib.sha256(_STYLE.encode("utf-8")).digest()).decode("ascii")
    numbers = {observation.observation_id: number for number, observation in enumerate(report.observations, start=1)}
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
    parts = [
        f'<!DOCTYPE html>\n<html{language}>\n<head>\n<meta charset="utf-8">\n',
        f"<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'sha256-{style_hash}'\">\n",
        f"<title>{text(report.title)}</title>\n<style>{_STYLE}</style>\n</head>\n<body>\n",
        f'<p class="notice">{text(notice)}</p>\n<h1>{text(report.title)}</h1>\n{_pairs(header)}\n',
    ]
    for position, section in enumerate(report.sections, start=1):
        links = ", ".join(f'<a href="#observation-{numbers[item]}">{text(item)}</a>' for item in section.observation_ids)
        parts.append(
            f'<section id="section-{position}">\n<h2>{text(section.heading)}</h2>\n{markdown(section.text)}\n'
            f"<p>Sources: {links or 'none'}</p>\n</section>\n"
        )
    parts.append("<h2>Sources</h2>\n")
    rows = _Rows()
    for observation in report.observations:
        row = None if row_of is None else row_of(observation)
        parts.append(_observation(numbers[observation.observation_id], observation, report, "" if row is None else rows.add(row)) + "\n")
    parts.append("</body>\n</html>\n")
    return "".join(parts)
