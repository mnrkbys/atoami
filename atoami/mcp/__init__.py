# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""MCP server and the read-side declarations it is built on.

The server, all seventeen tools and the read-side declarations live here; the ``mcp-serve`` entry
point is still to come (docs/design/02-architecture.md「未実装モジュール」).
The Capability query profile and the result envelopes are packaged runtime declarations
rather than chapter tables because no wheel ships ``docs/``.
"""

from __future__ import annotations
