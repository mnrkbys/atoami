# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The only places where text becomes HTML: escaping, and the small Markdown subset of a report section.

Every string of the record and of analysis results goes through :func:`text`. The Markdown converter writes the elements itself from
the parser's tokens, so an element or attribute that is not written here cannot appear (docs/design/11-entrypoints.md「``export-report``仕様」).
"""

from __future__ import annotations

import html
import itertools
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from markdown_it import MarkdownIt

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from markdown_it.token import Token

#: Control characters but the newline, the characters that change the direction of the text around them, the line and paragraph
#: separators, and lone surrogates (which UTF-8 cannot hold).
_HIDDEN = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")

#: The first code point of the supplementary private use area.
_PRIVATE_USE = 0xF0000

#: The headings that make a table column one of confidence levels, and the class each level is shaded by. A cell is shaded only when it
#: holds one of these words and nothing else; the text of a report picks a class from this table and never becomes one.
_CONFIDENCE_HEADINGS = frozenset({"確度", "Confidence"})
_LEVELS = {
    word: f"level-{level}"
    for level, words in (("high", ("高", "High", "高（High）")), ("medium", ("中", "Medium", "中（Medium）")), ("low", ("低", "Low", "低（Low）")))  # noqa: RUF001 -- the report format's own words
    for word in words
}
#: A mark after a source in a section's text that names an observation (ADR-0315) or a row of the section's ``rows`` (ADR-0318);
#: the names are the ids the record accepts.
_MARKER = re.compile(r"\[(obs|row):([A-Za-z0-9_.:@+-]{1,128})\]")
_EMPHASIS = frozenset({"strong_open", "strong_close", "em_open", "em_close"})

#: ``zero`` starts from nothing but paragraphs and text: raw HTML, images, links, autolinks and reference definitions stay off.
_PARSER = MarkdownIt("zero").enable(["heading", "lheading", "table", "list", "fence", "code", "hr", "emphasis", "backticks", "escape", "newline"])

#: A section's own heading is ``h2``, so the headings inside its text start two levels down.
_HEADING_SHIFT = 2
_PLAIN = frozenset({"paragraph", "bullet_list", "list_item", "thead", "tbody", "tr", "th", "td", "em", "strong"})


def _written(character: str) -> str:
    return f"\\u{ord(character):04X}"


def text(value: str) -> str:
    """``value`` as HTML text or as the value of a quoted attribute, with hidden characters written as ``\\uXXXX``."""
    return html.escape(_HIDDEN.sub(lambda found: _written(found[0]), value), quote=True)


def code_block(value: str) -> str:
    return f"<pre><code>{text(value)}</code></pre>"


@dataclass(frozen=True, slots=True)
class Target:
    """Where one marker leads."""

    #: The ``id`` in the page, which the server built; nothing of the text goes into it.
    anchor: str
    withdrawn: bool = False


def _texts(tokens: list[Token]) -> Iterator[Token]:
    """The text tokens a marker can be a link in: not those of code, which have another type, nor those of a heading."""
    heading = False
    for token in tokens:
        if token.type in {"heading_open", "heading_close"}:
            heading = token.type == "heading_open"
        elif token.type == "inline" and not heading:
            yield from (child for child in token.children or [] if child.type == "text")


def markers(source: str, kind: str = "obs") -> list[str]:
    """The names of the ``kind`` markers of one section's text, in order and without repeats."""
    tokens, _ = _parse(source)
    return list(dict.fromkeys(name for token in _texts(tokens) for found, name in _MARKER.findall(token.content) if found == kind))


def _parse(source: str) -> tuple[list[Token], dict[str, str]]:
    """The tokens of one section's text, and what stands in them for each hidden character of it.

    The export and :func:`markers` both read the text through here, so they find the same headings, code and prose.
    """
    source = source.replace("\r\n", "\n")
    # The parser rewrites a NUL and a lone CR and trims some other controls, so each hidden character but the tab goes through it as a
    # private-use character the text does not hold, and is written visibly only afterwards. A visible form put in beforehand would be
    # read as Markdown: its backslash would pair with one already there.
    present = set(source)
    hidden = sorted(character for character in present if character != "\t" and _HIDDEN.match(character))
    free = (chr(code) for code in itertools.count(_PRIVATE_USE) if chr(code) not in present)
    stand_ins = dict(zip(hidden, free, strict=False))
    return _PARSER.parse(source.translate(str.maketrans(stand_ins))), stand_ins


def markdown(source: str, targets: Mapping[str, Target] | None = None) -> str:
    """The HTML of one section's text. A marker whose ``kind:name`` is in ``targets`` becomes a link; any other stays text."""
    tokens, stand_ins = _parse(source)
    _mark_levels(tokens)
    for token in _texts(tokens):
        token.meta = {"targets": targets or {}}
    written = _render(tokens)
    return written.translate(str.maketrans({stand_in: _written(character) for character, stand_in in stand_ins.items()}))


def _plain(cell: Token) -> str | None:
    """The text of a table cell that holds nothing but text, bold and italic aside."""
    children = cell.children or []
    if any(child.type != "text" and child.type not in _EMPHASIS for child in children):
        return None
    return "".join(child.content for child in children).strip()


def _mark_levels(tokens: list[Token]) -> None:
    """Note on the cells of a confidence column the class of the level each one states."""
    columns: set[int] = set()
    column = 0
    for position, token in enumerate(tokens):
        match token.type:
            case "table_open":
                columns = set()
            case "tr_open":
                column = 0
            case "th_open" if _plain(tokens[position + 1]) in _CONFIDENCE_HEADINGS:
                columns.add(column)
                column += 1
            case "td_open":
                level = _LEVELS.get(_plain(tokens[position + 1]) or "") if column in columns else None
                if level is not None:
                    token.meta = tokens[position + 2].meta = {"class": level}  # the cell's opening and closing token
                column += 1
            case "th_open":
                column += 1


def _render(tokens: list[Token]) -> str:
    return "".join(_token(token) for token in tokens)


def _token(token: Token) -> str:
    kind, _, edge = token.type.rpartition("_")
    if edge in {"open", "close"}:
        return "" if token.hidden else _tag(token, kind, "/" if edge == "close" else "")  # hidden: the paragraphs of a tight list
    match token.type:
        case "inline":
            written = _render(token.children or [])
        case "softbreak":
            written = "\n"
        case "hardbreak":
            written = "<br>"
        case "code_inline":
            written = f"<code>{text(token.content)}</code>"
        case "fence" | "code_block":
            written = code_block(token.content)
        case "hr":
            written = "<hr>"
        case "text" if token.meta:
            written = _linked(token.content, token.meta["targets"])
        case _:
            written = text(token.content)
    return written


def _linked(content: str, targets: Mapping[str, Target]) -> str:
    """``content`` as HTML text, each marker with a target inside a link."""
    written, end = [], 0
    for found in _MARKER.finditer(content):
        target = targets.get(f"{found[1]}:{found[2]}")
        if target is None:
            continue
        state = " (withdrawn)" if target.withdrawn else ""
        written.append(f'{text(content[end : found.start()])}<a href="#{target.anchor}">{text(found[0])}</a>{state}')
        end = found.end()
    return "".join(written) + text(content[end:])


def _tag(token: Token, kind: str, slash: str) -> str:
    """One opening or closing tag, built from the parser's element names and numbers only."""
    if kind == "heading":
        return f"<{slash}h{min(int(token.tag[1]) + _HEADING_SHIFT, 6)}>"
    if kind == "ordered_list":
        start = token.attrGet("start")
        return f'<ol start="{int(start)}">' if start is not None and not slash else f"<{slash}ol>"
    if kind == "td" and token.meta:  # the word alone is marked, not the whole cell
        return "</span></td>" if slash else f'<td><span class="level {token.meta["class"]}">'
    if kind == "table":  # a wide table scrolls by itself
        return "</table></div>" if slash else '<div class="scroll"><table>'
    return f"<{slash}{token.tag}>" if kind in _PLAIN else ""
