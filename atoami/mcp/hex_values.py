# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""One reading of a hexadecimal number for every tool argument and ``where`` value that takes one (ADR-0173).

``query_records`` normalizes an ``address`` value to the stored form with it, and the ad-hoc tools read an integer
argument through it, so the two accept exactly the same spellings
(docs/mcp/08-capability-query-profile.md「演算子の語彙」, docs/mcp/06-evidence-access.md「対象とするプラグインと引数」).
"""

from __future__ import annotations

import re

ADDRESS_LIMIT = 1 << 64

#: ``0x`` or ``0X``, then 1 to 16 hexadecimal digits in either case. No sign, no separators, no decimal string.
_HEX_PATTERN = re.compile(r"0[xX][0-9a-fA-F]{1,16}")


def parse_hex_integer(value: str) -> int | None:
    """Read ``0x`` and 1 to 16 hexadecimal digits as an integer; ``None`` for any other string."""
    return int(value, 16) if _HEX_PATTERN.fullmatch(value) else None


def parse_address(value: object) -> int | None:
    """Read an address operand: an integer in ``[0, 2**64)`` or a hexadecimal string; ``None`` for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value < ADDRESS_LIMIT else None
    return parse_hex_integer(value) if isinstance(value, str) else None


def format_address(number: int) -> str:
    """The stored form of an address: ``0x`` and 16 lowercase digits (docs/design/10-normalized-schema.md 10.1)."""
    return f"0x{number:016x}"
