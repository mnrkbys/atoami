# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Memory-image runner driving Volatility 3.

The package stays free of imports: ``runners.schema`` reads the plugin catalog in ``catalog/`` and
the runner imports ``runners.schema``, so importing the runner here would be a cycle.
"""
