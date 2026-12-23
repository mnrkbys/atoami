# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""YARA-X (``yr``) setup handler."""

from __future__ import annotations

from atoami.tool_setup.handlers.archive_tool import ArchiveToolSetupHandler


class YaraXSetupHandler(ArchiveToolSetupHandler):
    """Install YARA-X's ``yr`` from the lock; the MCP ``yara_x.scan`` needs it, ``run`` does not (docs/mcp/06-evidence-access.md「YARA-X」)."""

    name = "yara_x"
    executable = "yr"
    #: Upstream's archives hold ``yr`` (``yr.exe``) at their root, not under a directory named for the archive.
    executable_in_archive_dir = False

    def _release_url(self) -> str:
        return self._settings.yara_x.release_url
