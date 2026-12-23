# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""ripgrep (``rg``) setup handler."""

from __future__ import annotations

from atoami.tool_setup.handlers.archive_tool import ArchiveToolSetupHandler


class RgSetupHandler(ArchiveToolSetupHandler):
    """Install ripgrep from the lock; the MCP ``search_strings`` needs it, ``run`` does not (docs/design/11-entrypoints.md「setup-tools仕様」)."""

    name = "rg"
    executable = "rg"

    def _release_url(self) -> str:
        return self._settings.rg.release_url
