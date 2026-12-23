# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""yarp's key names without its recursion on a name holding ``\\`` (ADR-0241, 14.84 YKN-001 and YKN-003)."""

from __future__ import annotations

import ast
import io
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from yarp import Registry, RegistryFile

from atoami.core.yarp_key_names import InvalidKeyNameError
from tests.synthetic_hive import Key, build_hive

if TYPE_CHECKING:
    from collections.abc import Iterator

_PACKAGE = Path(__file__).resolve().parents[1] / "atoami"


def _hive() -> Registry.RegistryHive:
    root = Key("ROOT")
    root.add("Bad\\Name").add("Below")
    root.add("Software").add("Inner")
    return Registry.RegistryHive(io.BytesIO(build_hive(root)))


def test_ykn_001_a_name_with_a_backslash_raises_yarps_error_at_once() -> None:
    registry = _hive()
    with pytest.raises(InvalidKeyNameError) as raised:
        [key.name() for key in registry.root_key().subkeys()]
    assert isinstance(raised.value, Registry.WalkException)
    assert isinstance(raised.value, RegistryFile.RegistryException)
    assert "offset" in str(raised.value)


def _below(hive: bytes, registry: Registry.RegistryHive) -> Registry.RegistryKey:
    """The key ``Below`` under the rejected name, opened at its own cell: yarp cannot list the key whose name it rejects."""
    signature = next(at for at in range(4096, len(hive) - 1) if hive[at : at + 2] == b"nk" and hive[at + 76 : at + 81] == b"Below")
    offset = signature - 4 - 4096  # the cell begins with its size, before the signature, and offsets count from the first hbin
    return Registry.RegistryKey(registry.registry_file, registry.registry_file.get_cell(offset), 2, offset)


def test_ykn_001_a_key_below_it_raises_too_and_other_names_read_as_before() -> None:
    root = Key("ROOT")
    root.add("Bad\\Name").add("Below")
    hive = build_hive(root)
    registry = Registry.RegistryHive(io.BytesIO(hive))
    below = _below(hive, registry)
    assert below.name() == "Below"
    with pytest.raises(InvalidKeyNameError):
        below.path()  # its parent's name is read on the way up
    with pytest.raises(InvalidKeyNameError):
        _hive().find_key("Software")  # yarp checks every name of a list it walks
    root = registry.root_key()
    assert root.name() == "ROOT"
    clean = Key("ROOT")
    clean.add("Software").add("Inner")
    inner = Registry.RegistryHive(io.BytesIO(build_hive(clean))).find_key("Software\\Inner")
    assert (inner.name(), inner.path()) == ("Inner", "Software\\Inner")


def _runtime_yarp_imports(tree: ast.Module) -> bool:
    """Whether the module imports yarp outside ``if TYPE_CHECKING:``."""
    guarded = {
        id(node)
        for statement in tree.body
        if isinstance(statement, ast.If) and ast.unparse(statement.test) == "TYPE_CHECKING"
        for node in ast.walk(statement)
    }
    return any(
        isinstance(node, ast.ImportFrom | ast.Import)
        and id(node) not in guarded
        and any(
            name == "yarp" or name.startswith("yarp.")
            for name in ([node.module or ""] if isinstance(node, ast.ImportFrom) else [alias.name for alias in node.names])
        )
        for node in ast.walk(tree)
    )


def test_ykn_003_every_module_that_reads_hives_with_yarp_applies_the_fix() -> None:
    readers = []
    for path in sorted(_PACKAGE.rglob("*.py")):
        if path.name == "yarp_key_names.py":
            continue
        source = path.read_text(encoding="utf-8")
        if _runtime_yarp_imports(ast.parse(source)):
            readers.append(path.relative_to(_PACKAGE).as_posix())
            assert "atoami.core.yarp_key_names" in source or "atoami.core import yarp_key_names" in source, path
    assert "mcp/registry_key_times.py" in readers


def test_ykn_002_a_list_a_damaged_cell_stops_keeps_the_children_read_before_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review: only a rejected name makes the hive unreadable; another failure leaves the children read so far, and records the list."""
    from atoami.mcp.registry_key_times import build_key_table  # noqa: PLC0415

    root = Key("ROOT")
    root.add("A", last_written=1_700_000_000)
    root.add("B")
    registry = Registry.RegistryHive(io.BytesIO(build_hive(root)))
    real = Registry.RegistryKey.subkeys

    def damaged(self: Registry.RegistryKey) -> Iterator[Registry.RegistryKey]:
        for child in real(self):
            yield child
            msg = "a damaged cell"
            raise RegistryFile.RegistryException(msg)

    monkeypatch.setattr(Registry.RegistryKey, "subkeys", damaged)
    table = build_key_table(registry, ["A"], lambda: None)
    assert (table.times, table.unlisted) == ({"A": "2023-11-14T22:13:20.000000Z"}, [""])
