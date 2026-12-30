# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Runners for an ``office_macro_dir`` (docs/design/10-normalized-schema.md 10.17)."""

#: The exit code of :mod:`atoami.runners.office.child` for an output it could not store, which is not a fault of the input.
#: Here so that the parent does not import the child, and with it the Office parsers.
EXIT_OUTPUT = 3
