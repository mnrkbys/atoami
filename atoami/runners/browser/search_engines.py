# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The search terms of a visited URL, by the rules of ``search_engines.yaml`` (ADR-0126).

A rule names a search engine or a site's own search: the exact host names, the paths and the query parameters of its result pages. Which URL counts
as a search is only what the file says. A host is matched exactly, never by a trailing wildcard, so ``www.google.com.example.test`` is no search.

Docs: docs/design/10-normalized-schema.md 10.11「URLから取り出した検索語」.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path
from urllib.parse import unquote_to_bytes, urlsplit

from atoami.vocabulary import load_yaml

RULES_PATH = Path(__file__).parent / "search_engines.yaml"
SCHEMES = frozenset({"http", "https"})


@dataclass(frozen=True, slots=True)
class Rule:
    name: str
    hosts: frozenset[str]
    paths: frozenset[str]
    parameters: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Search:
    """A URL that matched a rule: the rule's name, the parameter the term came from, and the term.

    ``term`` is ``None`` when the value is not UTF-8, and ``raw`` is then the value as it stands in the URL.
    """

    engine: str
    parameter: str
    term: str | None
    raw: str


@cache
def load_rules() -> dict[str, tuple[Rule, ...]]:
    """The rules by host, in file order within a host."""
    with RULES_PATH.open(encoding="utf-8") as stream:
        entries = load_yaml(stream)["rules"]
    by_host: dict[str, list[Rule]] = {}
    for entry in entries:
        rule = Rule(str(entry["name"]), frozenset(entry["hosts"]), frozenset(entry["paths"]), tuple(entry["parameters"]))
        for host in rule.hosts:
            by_host.setdefault(host, []).append(rule)
    return {host: tuple(rules) for host, rules in by_host.items()}


def _decode(raw: str) -> str | None:
    """``application/x-www-form-urlencoded``: ``+`` is a space, ``%XX`` a byte, the bytes UTF-8; ``None`` when they are not."""
    try:
        return unquote_to_bytes(raw.replace("+", " ")).decode("utf-8")
    except UnicodeDecodeError:
        return None


def _value(query: str, parameters: tuple[str, ...]) -> tuple[str, str] | None:
    """The name and raw value of the first of ``parameters`` that the query has; the first occurrence of a name counts.

    Names are decoded like values (WHATWG URL 5.1), so ``%71`` is ``q``; a name that is not UTF-8 stays as written and matches no rule.
    """
    found: dict[str, str] = {}
    for part in query.split("&"):
        name, _, value = part.partition("=")
        found.setdefault(_decode(name) or name, value)
    return next(((name, found[name]) for name in parameters if name in found), None)


def find(url: str | None) -> Search | None:
    """The search ``url`` is, or ``None`` when no rule matches, the parameter is missing or its value is empty."""
    if not url:
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme.lower() not in SCHEMES or host is None:
        return None
    for rule in load_rules().get(host.lower(), ()):
        if parts.path not in rule.paths:
            continue
        chosen = _value(parts.query, rule.parameters)
        if chosen is None:
            continue
        name, raw = chosen
        if raw == "":
            return None
        return Search(rule.name, name, _decode(raw), raw)
    return None
