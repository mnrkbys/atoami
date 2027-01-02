# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What the ``outlook.attachment`` derivation is: its argument and its columns (docs/mcp/06-evidence-access.md「Outlookの添付の書き出し」, ADR-0309).

The job's body is :mod:`atoami.runners.files.outlook_attachment_job`; the tool catalog reads this module.
"""

from __future__ import annotations

import re
from typing import Final

from atoami.runners.memory.adhoc import AdhocParamError, ArgSpec

TOOL: Final = "outlook.attachment"
TOOLS_KEY: Final = "juntei"
DISPLAY_NAME: Final = "Juntei"

_ARGS: Final = "args"
_SHA256: Final = "sha256"
ARGS: Final[dict[str, ArgSpec]] = {_SHA256: ArgSpec("string", required=True, max_bytes=64)}

#: The columns of the one row of ``rows.jsonl``: the file that was written, and the first attachment of the store that holds it.
DERIVATION_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("length", "integer"),
    ("sha256", "text"),
    ("file_output", "text"),
    ("item_id", "text"),
    ("attachment_index", "integer"),
    ("filename", "text"),
    ("mime_type", "text"),
    #: How many attachments of the store have this content.
    ("occurrences", "integer"),
)

#: The directory of the job that holds what Juntei writes; removed when the job is over.
WORK_DIR: Final = "outlook-work"

_HEX: Final = re.compile(r"[0-9a-fA-F]{64}")


def validate_args(tool: object, args: object) -> None:
    """``args`` is the SHA-256 of one attachment and nothing else."""
    del tool
    if not isinstance(args, dict) or set(args) != {_SHA256}:
        msg = "args must be an object with sha256 and nothing else"
        raise AdhocParamError(_ARGS, msg)
    if not isinstance(args[_SHA256], str) or not _HEX.fullmatch(args[_SHA256]):
        msg = "sha256 must be the 64 hexadecimal digits of outlook_attachments' sha256"
        raise AdhocParamError(_SHA256, msg)
