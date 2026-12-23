# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""FLOSS setup handler."""

from __future__ import annotations

from atoami.tool_setup.handlers.archive_tool import ArchiveToolSetupHandler


class FlossSetupHandler(ArchiveToolSetupHandler):
    """Install ``floss`` from the lock; the MCP ``floss.strings`` needs it, ``run`` does not (docs/mcp/06-evidence-access.md「FLOSS」)."""

    name = "floss"
    executable = "floss"
    #: Upstream's zips hold ``floss`` (``floss.exe``) at their root, not under a directory named for the archive.
    executable_in_archive_dir = False
    #: Upstream publishes no build for these Linux architectures; the host is refused as an unsupported one (``E_SETUP_NOT_IMPLEMENTED``).
    unsupported_linux_architectures = frozenset({"aarch64"})

    def _release_url(self) -> str:
        return self._settings.floss.release_url
