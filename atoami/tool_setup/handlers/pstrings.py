# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""pstrings setup handler."""

from __future__ import annotations

from atoami.tool_setup.handlers.archive_tool import ArchiveToolSetupHandler


class PstringsSetupHandler(ArchiveToolSetupHandler):
    """Install pstrings from the lock."""

    name = "pstrings"
    executable = "pstrings"

    def _release_url(self) -> str:
        return self._settings.pstrings.release_url
