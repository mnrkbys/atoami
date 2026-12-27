# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Which values a text holds (docs/mcp/06-evidence-access.md「一致の規則」).

ripgrep only narrows the texts down (:attr:`Matcher.fixed` and :attr:`Matcher.expressions`); whether a text holds a value is
decided here, on the casefolded text as it was, with the boundary of the value's type.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from atoami.indicators.values import Indicator

#: Above this many spellings a text is looked up by the three characters each spelling starts with, not spelling by spelling.
_INDEX_FROM = 64
_PREFIX = 3

_ALNUM = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")
_DIGITS = frozenset("0123456789")
_HEX = "0123456789abcdef"
_ADDRESS_CHARS = frozenset(_HEX + ":.")
_WORD = _ALNUM | {"_", "-"}
_ADDRESS_RUN = re.compile(r"[0-9a-f:.]+")
_AUTHORITY_END = re.compile(r"""[/?#\s"']""")
#: ripgrep's expression for an IPv4-mapped address whose last two groups are written in hexadecimal.
_MAPPED_HEX = r"ffff:[0-9a-f]{1,4}:[0-9a-f]{1,4}"
_GROUPS = 8


def _no(_text: str, _start: int, _end: int) -> bool:
    return False


def _dot_then(text: str, at: int, kind: frozenset[str]) -> bool:
    return text[at : at + 1] == "." and text[at + 1 : at + 2] != "" and text[at + 1] in kind


def _in(text: str, at: int, kind: frozenset[str]) -> bool:
    return 0 <= at < len(text) and text[at] in kind


def _ipv4_bounded(text: str, start: int, end: int) -> bool:
    if _in(text, start - 1, _DIGITS) or (_in(text, start - 1, frozenset(".")) and _in(text, start - 2, _DIGITS)):
        return False
    if _in(text, end, _DIGITS) or _dot_then(text, end, _DIGITS):
        return False
    if not _in(text, start - 1, frozenset(":")):
        return True
    # The dotted tail of an IPv6 address is another address, unless that address is the IPv4-mapped one.
    head = start
    while _in(text, head - 1, _ADDRESS_CHARS):
        head -= 1
    try:
        whole = ipaddress.IPv6Address(text[head:end].lstrip("."))
    except ValueError:
        return True
    return whole.ipv4_mapped is not None


def _domain_bounded(text: str, start: int, end: int) -> bool:
    return not (_in(text, start - 1, _WORD) or _in(text, end, _WORD) or _dot_then(text, end, _ALNUM))


def _url_bounded(text: str, start: int, end: int) -> bool:
    if _in(text, start - 1, _ALNUM) or _in(text, end, _WORD | {"~", "%"}) or _dot_then(text, end, _ALNUM):
        return False
    authority = text[start:end].partition("://")[2]
    if any(mark in authority for mark in "/?#"):
        return True
    # A URL that stops at its host: an "@" later in the authority means that host is only user information.
    ending = _AUTHORITY_END.search(text, end)
    return "@" not in text[end : ending.start() if ending else len(text)]


def _hash_bounded(text: str, start: int, end: int) -> bool:
    return not (_in(text, start - 1, _ALNUM) or _in(text, end, _ALNUM))


def _filename_bounded(text: str, start: int, end: int) -> bool:
    return not (_in(text, start - 1, _WORD | {"."}) or _in(text, end, _WORD) or _dot_then(text, end, _ALNUM))


def _path_bounded(text: str, start: int, end: int) -> bool:
    drive = text[start + 1 : start + 2] == ":"
    return not ((drive and _in(text, start - 1, _ALNUM)) or _in(text, end, _WORD) or _dot_then(text, end, _ALNUM))


def _anywhere(_text: str, _start: int, _end: int) -> bool:
    return True


_BOUNDED: dict[str, Callable[[str, int, int], bool]] = {
    "ip": _ipv4_bounded,
    "domain": _domain_bounded,
    "url": _url_bounded,
    "hash": _hash_bounded,
    "filename": _filename_bounded,
    "path": _path_bounded,
    "string": _anywhere,
}


@dataclass(frozen=True, slots=True)
class _Spelling:
    """One way one value is written, casefolded."""

    literal: str
    index: int
    bounded: Callable[[str, int, int], bool]


def _unicode_label(label: str) -> str:
    if label.startswith("xn--"):
        try:
            return label[4:].encode("ascii").decode("punycode")
        except (UnicodeError, IndexError, ValueError):
            pass  # not punycode: it is searched as given
    return label


def _punycode_label(label: str) -> str:
    if label.isascii():
        return label
    try:
        return "xn--" + label.encode("punycode").decode("ascii")
    except UnicodeError:
        return label


def _idna_forms(domain: str) -> list[str]:
    """A domain with every label in Unicode, and with every label in punycode; the labels of a value may be of both.

    From the value as written and not casefolded, which would change the name (``ß`` folds to ``ss``). The ``idna`` codec of
    the standard library maps it the same way, so the labels are converted with ``punycode``.
    """
    labels = domain.lower().split(".")
    return [".".join(_unicode_label(label) for label in labels), ".".join(_punycode_label(label) for label in labels)]


def _spellings(indicator: Indicator) -> list[str]:
    value = indicator.value.casefold()
    found = [value]
    if indicator.type == "domain":
        found += [form.casefold() for form in _idna_forms(indicator.value)]
    elif indicator.type == "path":
        forms = [value.replace("/", "\\"), value.replace("\\", "/")]
        if len(value) > 2 and value[1] == ":" and value[2] in "\\/":  # noqa: PLR2004 -- "c:\"
            forms += [form[2:] for form in forms]
        found += forms
    return list(dict.fromkeys(found))


def _ipv6_expression(address: ipaddress.IPv6Address) -> str:
    """Every written form of one address: leading zeros, any run of zero groups as ``::``, and a dotted tail."""
    groups = [int.from_bytes(address.packed[at : at + 2]) for at in range(0, 16, 2)]
    written = [f"0{{0,{4 - len(f'{group:x}')}}}{group:x}" if len(f"{group:x}") < 4 else f"{group:x}" for group in groups]  # noqa: PLR2004
    tail = str(ipaddress.IPv4Address(address.packed[12:])).replace(".", r"\.")

    def forms(parts: list[str], values: list[int], suffix: str | None) -> Iterator[str]:
        yield ":".join([*parts, suffix] if suffix else parts)
        count = len(parts)
        for first in range(count):
            for last in range(first + 1, count + 1):
                if values[last - 1] != 0:
                    break
                left, right = ":".join(parts[:first]), parts[last:]
                yield left + "::" + ":".join([*right, suffix] if suffix else right)

    every = [*forms(written, groups, None), *forms(written[:6], groups[:6], tail)]
    return "|".join(every)


def _alternatives(prefixes: list[str]) -> str:
    """A regular expression for any of ``prefixes`` (all of one length, sorted), sharing their common beginnings."""
    if len(prefixes[0]) == 1:
        return re.escape(prefixes[0]) if len(prefixes) == 1 else "[" + "".join(re.escape(prefix) for prefix in prefixes) + "]"
    heads: dict[str, list[str]] = {}
    for prefix in prefixes:
        heads.setdefault(prefix[0], []).append(prefix[1:])
    branches = [re.escape(head) + _alternatives(rest) for head, rest in heads.items()]
    return branches[0] if len(branches) == 1 else "(?:" + "|".join(branches) + ")"


class Matcher:
    """The values of one search: what ripgrep is given, and whether a text holds each."""

    def __init__(self, indicators: list[Indicator]) -> None:
        self._spellings: list[_Spelling] = []
        self._ipv6: dict[ipaddress.IPv6Address, int] = {}
        self._ipv4: dict[ipaddress.IPv4Address, int] = {}
        expressions: list[str] = []
        for index, indicator in enumerate(indicators):
            if indicator.type == "ip":
                address = ipaddress.ip_address(indicator.value)
                if isinstance(address, ipaddress.IPv6Address):
                    self._ipv6[address] = index
                    expressions.append(_ipv6_expression(address))
                    continue
                self._ipv4[address] = index
            self._spellings += [_Spelling(literal, index, _BOUNDED[indicator.type]) for literal in _spellings(indicator)]
        if self._ipv4:
            expressions.append(_MAPPED_HEX)
        #: The literals for ``rg -F`` and the expressions for ``rg``; a text either finds is checked by :meth:`find`.
        self.fixed = list(dict.fromkeys(spelling.literal for spelling in self._spellings))
        self.expressions = expressions
        self._by_prefix: dict[str, list[_Spelling]] | None = None
        self._starts: re.Pattern[str] | None = None
        #: The spellings too short to be indexed (a path without its drive can be), looked for one by one.
        self._short: list[_Spelling] = []
        if len(self._spellings) > _INDEX_FROM:
            self._by_prefix = {}
            for spelling in self._spellings:
                if len(spelling.literal) < _PREFIX:
                    self._short.append(spelling)
                else:
                    self._by_prefix.setdefault(spelling.literal[:_PREFIX], []).append(spelling)
            #: Finds where a spelling may begin without a step of Python for each character of the text.
            self._starts = re.compile(f"(?={_alternatives(sorted(self._by_prefix))})")

    def spellings_of(self, index: int) -> list[str]:
        """The literals value ``index`` is searched as; an IPv6 value is its address alone."""
        found = [spelling.literal for spelling in self._spellings if spelling.index == index]
        return found or [str(address) for address, number in self._ipv6.items() if number == index]

    def literals_without(self, skip: frozenset[int]) -> list[str]:
        """:attr:`fixed` less what only the values of ``skip`` are searched as."""
        if not skip:
            return self.fixed
        return list(dict.fromkeys(spelling.literal for spelling in self._spellings if spelling.index not in skip))

    def find(self, text: str, skip: frozenset[int] = frozenset()) -> dict[int, tuple[int, int]]:
        """``value index -> (start, end)`` of its first accepted occurrence in ``text``, which the caller casefolded; none of ``skip``."""
        found: dict[int, tuple[int, int]] = {}
        if self._by_prefix is None or self._starts is None:
            self._find_each(self._spellings, text, skip, found)
        else:
            self._find_indexed(text, skip, found)
            self._find_each(self._short, text, skip, found)
        if (self._ipv6 or self._ipv4) and ":" in text:
            self._find_addresses(text, found)
            for index in skip & found.keys():
                del found[index]
        return found

    def _find_each(self, spellings: list[_Spelling], text: str, skip: frozenset[int], found: dict[int, tuple[int, int]]) -> None:
        """Look for each of ``spellings`` in turn, which is the faster way for few of them."""
        for spelling in spellings:
            if spelling.index in skip:
                continue
            start = text.find(spelling.literal)
            while start >= 0:
                end = start + len(spelling.literal)
                if spelling.bounded(text, start, end):
                    if spelling.index not in found or start < found[spelling.index][0]:
                        found[spelling.index] = (start, end)
                    break
                start = text.find(spelling.literal, start + 1)

    def _find_indexed(self, text: str, skip: frozenset[int], found: dict[int, tuple[int, int]]) -> None:
        """Try, where some spelling may begin, those that begin so."""
        assert self._by_prefix is not None  # noqa: S101
        assert self._starts is not None  # noqa: S101
        for at in self._starts.finditer(text):
            start = at.start()
            for spelling in self._by_prefix[text[start : start + _PREFIX]]:
                index = spelling.index
                if index in found or index in skip or not text.startswith(spelling.literal, start):
                    continue
                end = start + len(spelling.literal)
                if spelling.bounded(text, start, end):
                    found[index] = (start, end)

    def _find_addresses(self, text: str, found: dict[int, tuple[int, int]]) -> None:
        """The IPv6 values, however written, and the IPv4 values written as a hexadecimal IPv4-mapped address."""
        for run in _ADDRESS_RUN.finditer(text):
            token = run.group()
            # An address has "::" or six colons at least (the last two groups dotted); a time of day has neither.
            if "::" not in token and token.count(":") < 6:  # noqa: PLR2004
                continue
            start = run.start() + len(token) - len(token.lstrip("."))
            token = token.strip(".")
            try:
                address = ipaddress.IPv6Address(token)
            except ValueError:
                continue
            index = self._ipv6.get(address)
            if index is None and address.ipv4_mapped is not None:
                index = self._ipv4.get(address.ipv4_mapped)
            if index is not None and index not in found:
                found[index] = (start, start + len(token))


def original_span(text: str, start: int, end: int) -> tuple[int, int]:
    """The span of ``text`` that the span of ``text.casefold()`` came from; a character that folds to several is taken whole."""
    if len(text) == len(text.casefold()):
        return start, end  # every character folds to at least one, so equal lengths mean one to one
    folded = 0
    first = last = None
    for position, character in enumerate(text):
        after = folded + len(character.casefold())
        if first is None and after > start:
            first = position
        if after >= end:
            last = position + 1
            break
        folded = after
    return (0 if first is None else first), (len(text) if last is None else last)
