# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""End a page at a bound on the size of the response (docs/mcp/02-query-contract.md「応答の大きさ」, ADR-0203).

The size is that of the text the server returns for a successful result, so the server and the paging tools measure with
the same function (:func:`response_text`); a second formula could drift from what the client receives.
``query_records``, ``query_by_intent``, ``get_adhoc_result`` and ``query_registry_adhoc`` (ADR-0238) each describe how their response looks for the first ``n`` of
their candidates and hand that description to :func:`fit_page`.
"""

from __future__ import annotations

import json
from itertools import accumulate
from typing import TYPE_CHECKING, Any

from atoami.mcp.access_log import W_ACCESS_LOG_WRITE_FAILED

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import BaseModel

W_QUERY_PAGE_SIZE_LIMITED = "W_QUERY_PAGE_SIZE_LIMITED"

#: What the server adds to ``warnings`` after the response is built when the access log cannot be written (server._record):
#: the quoted code and the ``", "`` before it. Every tool that fits its rows is audited, so the room is kept for it (ADR-0238).
_ACCESS_LOG_WARNING_ROOM = len(", " + json.dumps(W_ACCESS_LOG_WRITE_FAILED))

#: The keys of a paged response that depend on how many candidates it returns; every other key is the same for every count.
#: ``truncated`` is ``query_registry_adhoc``'s: ``true`` once rows are left out, so its length differs by count.
_VARYING_KEYS = frozenset({"items", "warnings", "page", "truncated"})


def text_of(structured: dict[str, Any]) -> str:
    """The TextContent of a result: the JSON of ``structuredContent``, which the server sends beside it."""
    return json.dumps(structured, ensure_ascii=False)


def response_text(body: BaseModel) -> str:
    """The text the server returns for ``body``."""
    return text_of(body.model_dump(mode="json"))


def fit_page[T: BaseModel](candidates: int, build: Callable[[int], T], max_chars: int) -> T:
    """The response for the most leading candidates whose response is at most ``max_chars`` characters, the access-log warning included.

    The rows are fitted to ``max_chars`` less the room of ``W_ACCESS_LOG_WRITE_FAILED``, which the server may add afterwards.

    ``build(n)`` is the response that returns the first ``n`` candidates (its ``items``), in the form it has when it returns
    them: with ``n`` below ``candidates`` it carries the continuation and ``W_QUERY_PAGE_SIZE_LIMITED``, so a smaller ``n`` can
    be the longer response and every count that may fit is measured exactly, from the most down. When no count fits, one
    candidate is returned so that paging makes progress; no candidates is returned as it is.

    A response holds its items and its count-independent keys (``coverage``, ``incomplete_sources`` and the like) verbatim, so
    their lengths, as the response serializes them, are a lower bound of the response that returns ``n`` items. A count whose bound is over ``max_chars`` cannot fit and is skipped without
    building it, so rows far wider than the bound are serialized once, not once per count.
    """
    if candidates == 0:
        return build(0)
    max_chars -= _ACCESS_LOG_WARNING_ROOM
    everything = build(candidates)
    dumped = everything.model_dump(mode="json")
    if len(text_of(dumped)) <= max_chars:
        return everything
    # Besides the items, the response holds verbatim every key that does not depend on the count (everything in _VARYING_KEYS).
    fixed = len(text_of({key: value for key, value in dumped.items() if key not in _VARYING_KEYS}))
    lower_bounds = [fixed + size for size in accumulate(len(text_of(item)) for item in dumped["items"])]
    for count in range(candidates - 1, 1, -1):
        if lower_bounds[count - 1] > max_chars:
            continue
        body = build(count)
        if len(response_text(body)) <= max_chars:
            return body
    return build(1)
