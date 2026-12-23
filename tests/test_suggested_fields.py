# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``E_QUERY_FIELD_UNKNOWN`` names the fields close to a guessed one (docs/mcp/03-error-model.md, ADR-0189, 14章「エラーの自己修正可能性」)."""

# ruff: noqa: S101

from __future__ import annotations

import pytest

from atoami.mcp.errors import suggested_fields
from atoami.mcp.query_profile import query_profile


def _available(capability: str) -> list[str]:
    return list(query_profile(capability).fields)


@pytest.mark.parametrize(
    ("capability", "name", "first"),
    [
        ("amcache_file_entries", "path", "full_path"),
        ("prefetch_execution", "executable", "executable_name"),
        ("event_timeline", "event_name", "event_id"),  # the example of docs/mcp/04-examples.md
    ],
)
def test_the_field_a_guess_stands_for_comes_first(capability: str, name: str, first: str) -> None:
    assert suggested_fields(name, _available(capability))[0] == first


def test_the_example_of_the_error_model_is_what_the_function_returns() -> None:
    assert suggested_fields("event_name", _available("event_timeline")) == ["event_id"]


def test_a_name_with_nothing_close_gets_an_empty_list() -> None:
    assert suggested_fields("zzzz", _available("event_timeline")) == []


def test_names_containing_the_guess_come_first_in_field_order_then_close_spellings_without_repeats() -> None:
    available = ["alpha", "Path_b", "path_a", "pat", "xpath"]
    assert suggested_fields("path", available) == ["Path_b", "path_a", "xpath", "pat"]


def test_at_most_five_are_suggested() -> None:
    available = [f"path_{index}" for index in range(8)]
    assert suggested_fields("path", available) == available[:5]
