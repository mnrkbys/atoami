# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Volatility 3 renderer ``typedjsonl``: the column declaration, then one JSON line per node.

This file runs inside the Volatility environment, which is loaded with ``-p <this directory>``,
so it uses Volatility and the standard library only and never imports ``atoami``
(docs/design/08-runner-contract.md「型付きJSON Lines」).

Line 1 is ``{"columns": [{"name": ..., "type": ...}, ...]}``, written before any row so that a
plugin with no rows still declares its columns. Every following line is
``{"depth": <1 for the top level>, "values": [...]}`` in depth-first order. A value is a JSON
scalar, or ``{"absent": "<UnreadableValue|UnparsableValue|NotApplicableValue|NotAvailableValue>"}``
for a value Volatility could not provide. Dates keep their time zone, bytes are lowercase hex.

Loading this file also replaces Volatility's FILETIME conversion, whose result depends on the host: on Windows
``datetime.fromtimestamp`` rejects every date before 1970, on Linux it returns them (ADR-0275).
"""

from __future__ import annotations

import datetime as dt
import inspect
import json
import sys

from volatility3.cli import text_renderer
from volatility3.framework import interfaces, renderers
from volatility3.framework.renderers import conversion, format_hints

_UNIX_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
#: Seconds from 1601-01-01, where FILETIME starts, to the Unix epoch.
_FILETIME_TO_UNIX_SECONDS = 11644473600


def _wintime_to_datetime(wintime: int) -> object:
    """``conversion.wintime_to_datetime`` with the arithmetic done here, so that every host gives the same result."""
    seconds = wintime // 10_000_000
    if seconds == 0:
        return renderers.NotApplicableValue()
    try:
        return _UNIX_EPOCH + dt.timedelta(seconds=seconds - _FILETIME_TO_UNIX_SECONDS)
    except OverflowError:
        return renderers.UnparsableValue()


# A Volatility whose function takes other arguments must not be patched blindly: the renderer then fails to load.
# A renamed or removed function fails the same way, on the lookup.
if list(inspect.signature(conversion.wintime_to_datetime).parameters) != ["wintime"]:
    msg = "volatility3's conversion.wintime_to_datetime has changed; review the replacement in typedjsonl.py"
    raise ImportError(msg)
# Plugins look the function up on the module when they run, after the plugin directory has been loaded.
conversion.wintime_to_datetime = _wintime_to_datetime


def _type_name(column_type: object) -> str:
    if isinstance(column_type, str):
        return column_type
    return f"{column_type.__module__}.{column_type.__qualname__}"  # type: ignore[attr-defined]


def _value(value: object) -> object:
    if isinstance(value, interfaces.renderers.BaseAbsentValue):
        return {"absent": type(value).__name__}
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    text = _text_form(value)
    if text is None:
        # A value of an unknown type must fail the plugin rather than be stored as a guess.
        msg = f"typedjsonl cannot render a value of type {type(value).__name__}"
        raise TypeError(msg)
    return text


def _text_form(value: object) -> str | None:
    """The string a datetime, bytes or display-only value is written as, or None for a type this renderer does not know."""
    if isinstance(value, dt.datetime):
        return value.isoformat()
    # MultiTypeData is a bytes subclass that Volatility shows as text, so it has to be tried before bytes.
    if isinstance(value, format_hints.MultiTypeData):
        return text_renderer.multitypedata_as_text(value)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    if isinstance(value, renderers.Disassembly):
        return text_renderer.display_disassembly(value)
    if isinstance(value, renderers.LayerData):
        # Not LayerDataRenderer.render_bytes: in Volatility 2.28.2 it raises StopIteration when no page of the range is
        # mapped, which ends the plugin. With no context bytes it returns exactly this read (ADR-0190).
        return value.context.layers[value.layer_name].read(value.offset, value.length, pad=True).hex()
    return None


class TypedJsonlRenderer(text_renderer.CLIRenderer):
    name = "typedjsonl"
    structured_output = True

    def get_render_options(self) -> list:
        return []

    def render(self, grid: interfaces.renderers.TreeGrid) -> None:
        out = sys.stdout
        columns = [{"name": column.name, "type": _type_name(column.type)} for column in grid.columns]
        out.write(json.dumps({"columns": columns}) + "\n")

        def visitor(node: interfaces.renderers.TreeNode, accumulator: None) -> None:
            out.write(json.dumps({"depth": node.path_depth, "values": [_value(v) for v in node.values]}) + "\n")
            return accumulator

        grid.populate(visitor, None)
