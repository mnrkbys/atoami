# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The only places where text becomes HTML: escaping, and the small Markdown subset of a report section.

Every string of the record and of analysis results goes through :func:`text`. The Markdown converter writes the elements itself from
the parser's tokens, so an element or attribute that is not written here cannot appear (docs/design/11-entrypoints.md「``export-report``仕様」).
"""

from __future__ import annotations

import html
import re
from typing import TYPE_CHECKING

from markdown_it import MarkdownIt

if TYPE_CHECKING:
    from markdown_it.token import Token

#: Control characters but the newline, the characters that change the direction of the text around them, the line and paragraph
#: separators, and lone surrogates (which UTF-8 cannot hold).
_HIDDEN = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")

#: ``zero`` starts from nothing but paragraphs and text: raw HTML, images, links, autolinks and reference definitions stay off.
_PARSER = MarkdownIt("zero").enable(["heading", "lheading", "table", "list", "fence", "code", "hr", "emphasis", "backticks", "escape", "newline"])

#: A section's own heading is ``h2``, so the headings inside its text start two levels down.
_HEADING_SHIFT = 2
_PLAIN = frozenset({"paragraph", "bullet_list", "list_item", "table", "thead", "tbody", "tr", "th", "td", "em", "strong"})


def _visible(found: re.Match[str]) -> str:
    return found[0] if found[0] == "\t" else f"\\u{ord(found[0]):04X}"


def text(value: str) -> str:
    """``value`` as HTML text or as the value of a quoted attribute, with hidden characters written as ``\\uXXXX``."""
    return html.escape(_HIDDEN.sub(lambda found: f"\\u{ord(found[0]):04X}", value), quote=True)


def code_block(value: str) -> str:
    return f"<pre><code>{text(value)}</code></pre>"


def markdown(source: str) -> str:
    """The HTML of one section's text."""
    # Written visibly before parsing: the parser would turn a NUL into U+FFFD and a lone CR into a line break. A tab stays for it to read.
    return _render(_PARSER.parse(_HIDDEN.sub(_visible, source.replace("\r\n", "\n"))))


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
        case _:
            written = text(token.content)
    return written


def _tag(token: Token, kind: str, slash: str) -> str:
    """One opening or closing tag, built from the parser's element names and numbers only."""
    if kind == "heading":
        return f"<{slash}h{min(int(token.tag[1]) + _HEADING_SHIFT, 6)}>"
    if kind == "ordered_list":
        start = token.attrGet("start")
        return f'<ol start="{int(start)}">' if start is not None and not slash else f"<{slash}ol>"
    return f"<{slash}{token.tag}>" if kind in _PLAIN else ""
