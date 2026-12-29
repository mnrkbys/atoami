# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Juntei setup handler: a separate program under RPL-1.5, run as it is published (ADR-0294)."""

from __future__ import annotations

from atoami.tool_setup.handlers.archive_tool import ArchiveToolSetupHandler


class JunteiSetupHandler(ArchiveToolSetupHandler):
    """Install Juntei from the lock."""

    name = "juntei"
    executable = "juntei"
    executable_in_archive_dir = False

    def _release_url(self) -> str:
        return self._settings.juntei.release_url

    def _archived_name(self, archive_root: str, executable_name: str) -> str:
        # The zip holds one file named for the release and platform, as the archive is.
        return f"{archive_root}.exe" if executable_name.endswith(".exe") else archive_root
