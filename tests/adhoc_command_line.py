# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Requests of an exact command-line length, for the tests of the limit on an ad-hoc run's whole argv (AHM-002)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from atoami.runners.memory.adhoc import MAX_SYMBOL_BYTES

if TYPE_CHECKING:
    from collections.abc import Callable

PESYMBOLS = "windows.pe_symbols.PESymbols"

#: The most one symbol can cost on the Windows command line: every character a quote, escaped, and a space that makes the
#: element quoted as a whole.
QUOTE_HEAVY_SYMBOL = '"' * (MAX_SYMBOL_BYTES - 1) + " "

#: What one more plain character in a filler adds, and how many fillers the arguments carry beyond the heavy symbols.
_FILLER_MAX = MAX_SYMBOL_BYTES - 1


def pe_symbols_args(heavy: int, fillers: tuple[int, int, int] = (0, 0, 0)) -> dict[str, Any]:
    """``heavy`` quote-heavy symbols, two plain symbols and the module, each of 1 plus its filler characters."""
    first, second, module = fillers
    return {
        "source": "kernel",
        "module": "n" * (1 + module),
        "symbols": [QUOTE_HEAVY_SYMBOL] * heavy + ["s" * (1 + first), "s" * (1 + second)],
    }


def args_of_length(measure: Callable[[dict[str, Any]], int], units: int) -> dict[str, Any]:
    """PESymbols arguments whose command line, as ``measure`` counts it, is exactly ``units``.

    ``measure`` returns the length of the full command for given arguments, with no limit applied. The heavy symbols
    set the coarse length and the three fillers (two symbols and the module) make up the rest to the unit.
    """
    heavy = 0
    while measure(pe_symbols_args(heavy + 1)) <= units:
        heavy += 1
    remainder = units - measure(pe_symbols_args(heavy))
    fillers = []
    for _ in range(3):
        step = min(remainder, _FILLER_MAX)
        fillers.append(step)
        remainder -= step
    assert remainder == 0, "the three fillers cannot make up the difference"
    args = pe_symbols_args(heavy, (fillers[0], fillers[1], fillers[2]))
    assert measure(args) == units
    return args
