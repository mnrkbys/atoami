# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""capa setup handler."""

from __future__ import annotations

from atoami.tool_setup.handlers.archive_tool import ArchiveToolSetupHandler


class CapaSetupHandler(ArchiveToolSetupHandler):
    """Install ``capa`` from the lock; the MCP ``capa.scan`` needs it, ``run`` does not (docs/mcp/06-evidence-access.md「capa」)."""

    name = "capa"
    executable = "capa"
    #: Upstream's zips hold ``capa`` (``capa.exe``) at their root, not under a directory named for the archive.
    executable_in_archive_dir = False

    def _release_url(self) -> str:
        return self._settings.capa.release_url
