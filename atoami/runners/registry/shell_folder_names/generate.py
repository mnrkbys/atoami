# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Rebuild ``names.json`` from a Windows SOFTWARE hive (maintenance; docs/design/10-normalized-schema.md「GUIDの名前」, ADR-0076).

The table names, by the rule of「CLSIDの名前」, every GUID of ``dissect.target``'s table, of ``FolderDescriptions``,
and of the ``Desktop``/``MyComputer`` ``NameSpace`` keys whose ``InprocServer32`` sits under the system root (those
are OS components; extensions an application installed do not belong here). Run it on a copy of a SOFTWARE hive and
its logs, beside it:

    uv run python atoami/runners/registry/shell_folder_names/generate.py SOFTWARE \\
        atoami/runners/registry/shell_folder_names/names.json --product "Windows 11 25H2" --build 26200.8875

``manual.json``, the hand-written entries beside ``names.json`` (ADR-0083), is neither read nor written here.
"""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from typing import TYPE_CHECKING

from dissect.target.helpers.shell_folder_ids import DESCRIPTIONS
from yarp import Registry

from atoami.core import yarp_key_names  # noqa: F401 -- yarp's key names without its recursion (ADR-0241)
from atoami.runners.registry import clsid_names

if TYPE_CHECKING:
    from yarp.Registry import RegistryKey

#: Where the CLSIDs live in SOFTWARE, and the two NameSpace keys of the naming rule's fourth step.
SOFTWARE_CLSID_PATH = "Classes\\CLSID"
NAMESPACE_PATHS = ("Desktop", "MyComputer")

#: A server path is the system's when it says so in one of the spellings registries hold.
_SYSTEM_ROOT_PREFIXES = ("%systemroot%", "%windir%", "c:\\windows")


def _find(root: RegistryKey, path: str) -> RegistryKey | None:
    key: RegistryKey | None = root
    for part in path.split("\\"):
        key = clsid_names.subkey(key, part)
    return key


def _os_component(clsid_key: RegistryKey | None) -> bool:
    """Whether a NameSpace entry's server is an OS component (its ``InprocServer32`` sits under the system root)."""
    server = clsid_names.subkey(clsid_key, "InprocServer32")
    text = None if server is None else clsid_names.string_value(server.value(""))
    return text is not None and text.lower().startswith(_SYSTEM_ROOT_PREFIXES)


def _name(guid: str, clsids: RegistryKey | None, explorer: RegistryKey | None, software_root: RegistryKey) -> str | None:
    """The name of one braceless candidate GUID: the rule of「CLSIDの名前」on its CLSID key, or its FolderDescriptions/NameSpace entry alone."""
    braced = "{" + guid + "}"
    clsid_key = clsid_names.subkey(clsids, braced)
    if clsid_key is not None:
        named = clsid_names.clsid_name(clsid_key, software_root)
        return None if named is None else named.name
    known = clsid_names.folder_description_name(explorer, braced)
    if known is not None:
        return known.name
    for namespace in NAMESPACE_PATHS:
        entry = clsid_names.subkey(clsid_names.subkey(clsid_names.subkey(explorer, namespace), "NameSpace"), braced)
        default = None if entry is None else clsid_names.string_value(entry.value(""))
        if default is not None and clsid_names.is_folder_name(default):
            return default
    return None


def build_table(software_root: RegistryKey) -> dict[str, str]:
    """The GUID-to-name table of one SOFTWARE hive, by the rule and the candidates「GUIDの名前」sets (ADR-0076)."""
    explorer = clsid_names.explorer_key(software_root)
    clsids = _find(software_root, SOFTWARE_CLSID_PATH)
    candidates = {guid.lower() for guid in DESCRIPTIONS}
    descriptions = clsid_names.subkey(explorer, "FolderDescriptions")
    if descriptions is not None:
        candidates.update(key[1:-1] for description in descriptions.subkeys() if (key := clsid_names.guid_name(description.name())) is not None)
    for namespace in NAMESPACE_PATHS:
        names = clsid_names.subkey(clsid_names.subkey(explorer, namespace), "NameSpace")
        if names is None:
            continue
        for entry in names.subkeys():
            guid = clsid_names.guid_name(entry.name())
            if guid is not None and _os_component(clsid_names.subkey(clsids, entry.name())):
                candidates.add(guid[1:-1])
    table: dict[str, str] = {}
    for guid in sorted(candidates):
        name = _name(guid, clsids, explorer, software_root)
        if name is not None:
            table[guid] = name
    return table


def main(argv: list[str] | None = None) -> int:
    """Write the table of the given SOFTWARE hive as ``names.json``; the build it came from is part of the file (SHB-010)."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hive", type=Path, help="a copy of a Windows SOFTWARE hive (its .LOG/.LOG1/.LOG2, if any, beside it)")
    parser.add_argument("output", type=Path, help="the names.json to write")
    parser.add_argument("--product", required=True, help='the product the hive came from, e.g. "Windows 11 25H2"')
    parser.add_argument("--build", required=True, help="the OS build of the hive, e.g. 26200.8875")
    args = parser.parse_args(argv)

    registry = Registry.RegistryHive(io.BytesIO(args.hive.read_bytes()))
    # yarp's recover_auto takes the logs in the order Windows applies them: the base .LOG first (as shellbags.py does).
    logs = [args.hive.with_name(args.hive.name + suffix) for suffix in (".LOG", ".LOG1", ".LOG2")]
    if any(log.exists() for log in logs):
        registry.recover_auto(*(io.BytesIO(log.read_bytes()) if log.exists() else None for log in logs))
    table = build_table(registry.root_key())
    document = {"source": {"product": args.product, "build": args.build}, "names": table}
    args.output.write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(table)} names written to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
