# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""How a value of an indicator search is read and matched (docs/mcp/06「値の解釈」「一致の規則」)."""

from __future__ import annotations

import pytest

from atoami.indicators.matching import Matcher, original_span
from atoami.indicators.values import IndicatorError, interpret


def _matcher(value: str, kind: str | None = None) -> Matcher:
    entry = {"value": value} if kind is None else {"value": value, "type": kind}
    return Matcher(interpret([entry]))


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        ("hxxp://evil[.]example/a", "url"),
        ("192.0.2.1", "ip"),
        ("2001:db8::1", "ip"),
        ("0123456789abcdef0123456789abcdef", "hash"),
        ("C:\\Users\\a\\x", "path"),
        ("evil.exe", "filename"),
        ("evil[.]example", "domain"),
        ("something else", "string"),
    ],
)
def test_the_type_is_read_from_the_value(value: str, kind: str) -> None:
    (indicator,) = interpret([{"value": value}])

    assert indicator.type == kind


def test_defanged_and_equal_values_are_one() -> None:
    (indicator,) = interpret([{"value": "hxxp://Evil[.]example/"}, {"value": " http://evil.example/ "}])

    assert (indicator.inputs_total, len(indicator.inputs)) == (2, 2)


@pytest.mark.parametrize("value", ["ab", "a\tb c", "x" * 257])
def test_a_value_outside_the_limits_is_refused_with_its_place(value: str) -> None:
    with pytest.raises(IndicatorError) as caught:
        interpret([{"value": "fine value"}, {"value": value}])

    assert caught.value.index == 1


@pytest.mark.parametrize(
    ("value", "kind", "matching", "other"),
    [
        (
            "10.0.0.5",
            None,
            ["from 10.0.0.5:443", "src:10.0.0.5.", "::ffff:10.0.0.5", "::ffff:a00:5"],
            ["10.0.0.50", "110.0.0.5", "64:ff9b::10.0.0.5"],
        ),
        ("fe80::1", None, ["addr fe80::1%12", "[fe80::0001]:80", "FE80:0:0:0:0:0:0:1"], ["fe80::1:2", "afe80::1"]),
        ("example.com", None, ["www.example.com/", "example.com."], ["notexample.com", "example.com.evil.net", "example.company"]),
        ("http://a/b", None, ["GET http://a/b?x", "http://a/b/c"], ["http://a/bc", "http://a/b.php", "xhttp://a/b"]),
        ("http://example.com", None, ["http://example.com/", "'http://example.com' x@y"], ["http://example.com@evil.example/"]),
        ("evil.exe", None, ["run c:\\evil.exe.", '"evil.exe"'], ["notevil.exe", "evil.exe.config", "a-evil.exe"]),
        ("C:\\a\\b", None, ["\\??\\c:\\a\\b\\c", "c:/a/b", "\\a\\b"], ["C:\\a\\bc"]),
        ("mimi", "string", ["xxmimikatz"], ["mim i"]),
        ("Straße", "string", ["STRASSE"], ["strase"]),
    ],
)
def test_a_value_matches_at_its_boundaries_only(value: str, kind: str | None, matching: list[str], other: list[str]) -> None:
    matcher = _matcher(value, kind)

    assert [text for text in matching if not matcher.find(text.casefold())] == []
    assert [text for text in other if matcher.find(text.casefold())] == []


def test_a_span_of_the_casefolded_text_is_given_in_the_original() -> None:
    text = "ß Straße x"
    start, end = _matcher("STRASSE").find(text.casefold())[0]

    first, last = original_span(text, start, end)

    assert text[first:last] == "Straße"
