# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Telling a plugin Volatility does not support apart from one that failed (docs/design/08-runner-contract.md「対応していないプラグイン」).

Both rules look at the exception type and the requirement names, never at the wording of a message.
"""

from __future__ import annotations

import re

_TRACEBACK = "Traceback (most recent call last):"
_EXCEPTION_LINE = re.compile(r"^(?P<type>[A-Za-z_][\w.]*)(?::.*)?$")
_REQUIREMENTS_FAILED = re.compile(r"Unable to validate the plugin requirements: \[(?P<names>[^\]]*)\]")
_QUOTED = re.compile(r"'([^']+)'")


def unsupported_reason(detail: str, *, kernel_known: bool) -> str | None:
    """The line that says why Volatility does not support the plugin, or ``None`` when the plugin failed.

    ``detail`` is the stderr of the plugin's run. ``kernel_known`` says the image's ``windows.info.Info`` succeeded, which
    separates a plugin whose architecture does not match from missing symbols or a damaged image.
    """
    return _last_exception_not_implemented(detail) or (_unmet_kernel_requirements(detail) if kernel_known else None)


def _last_exception_not_implemented(detail: str) -> str | None:
    """The last exception line of the last traceback, when it is a ``NotImplementedError``."""
    start = detail.rfind(_TRACEBACK)
    if start < 0:
        return None
    # The frames are indented; the first line that is not is the exception.
    for line in detail[start + len(_TRACEBACK) :].splitlines():
        if line.strip() and not line[0].isspace():
            match = _EXCEPTION_LINE.match(line)
            if match is not None and match["type"].rsplit(".", 1)[-1] == "NotImplementedError":
                return line
            return None
    return None


def _unmet_kernel_requirements(detail: str) -> str | None:
    """The requirement-validation line, when every unmet requirement is under ``kernel``."""
    match = _REQUIREMENTS_FAILED.search(detail)
    if match is None:
        return None
    names = _QUOTED.findall(match["names"])
    # ``plugins.<Plugin>.kernel.layer_name``: the plugin's own kernel requirement and what sits below it.
    if names and all("kernel" in name.split(".")[2:] for name in names):
        return match.group(0)
    return None
