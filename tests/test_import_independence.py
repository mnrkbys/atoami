# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Import order must not matter: every module of the packages that depend on each other imports first and alone.

``atoami.mcp`` uses the command implementations in ``atoami.cli``, and ``mcp-serve`` is a CLI
command. When the CLI package initialiser imported the MCP server, importing any ``atoami.mcp`` module
before the CLI failed with a circular import, and ``pytest tests/test_mcp_adhoc_registry.py`` could not even collect.
Each module is imported in a fresh interpreter, because a module already imported by an earlier test hides the problem.
"""

from __future__ import annotations

import importlib
import pkgutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import atoami.cli
import atoami.core
import atoami.mcp

if TYPE_CHECKING:
    import pytest

PACKAGES = (atoami.cli, atoami.core, atoami.mcp)


def _module_names() -> list[str]:
    names: list[str] = []
    for package in PACKAGES:
        names.append(package.__name__)
        names.extend(info.name for info in pkgutil.walk_packages(package.__path__, prefix=f"{package.__name__}."))
    return sorted(names)


def _import_alone(name: str) -> tuple[str, str]:
    result = subprocess.run([sys.executable, "-c", f"import {name}"], capture_output=True, text=True, check=False)  # noqa: S603
    return name, result.stderr.strip().splitlines()[-1] if result.returncode else ""


def test_every_module_of_cli_core_and_mcp_imports_first_and_alone() -> None:
    with ThreadPoolExecutor(max_workers=4) as pool:
        failures = {name: error for name, error in pool.map(_import_alone, _module_names()) if error}
    assert failures == {}


def test_the_command_line_does_not_load_the_mcp_server_until_mcp_serve_runs() -> None:
    """``mcp-serve`` is the one command that needs the MCP SDK and uvicorn; every other command must not pay for them."""
    code = (
        "import sys, atoami.cli;"
        "loaded = [m for m in ('atoami.mcp.server', 'atoami.cli.mcp_command', 'mcp', 'uvicorn') if m in sys.modules];"
        "print(loaded)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)  # noqa: S603
    assert result.stdout.strip() == "[]"


def test_mcp_serve_still_resolves_its_handler_when_chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami import cli  # noqa: PLC0415

    seen: list[object] = []
    command = importlib.import_module("atoami.cli.mcp_command")
    monkeypatch.setattr(command, "mcp_serve", lambda args: seen.append(args) or 0)
    assert cli.main(["mcp-serve", "--transport", "stdio"]) == 0
    assert len(seen) == 1
