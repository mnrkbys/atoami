# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Core case-management primitives for AtoAmi.

Import from the submodules directly (``core.case`` / ``core.scheduler`` / ...).
Re-exporting here would make every ``core.*`` import execute ``core.scheduler``,
which imports the runners, which import ``core.case`` — a cycle that only shows up
depending on which module the process happens to import first.
"""
