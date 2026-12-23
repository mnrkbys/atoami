# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Reading the plugin catalog and turning declared plugin columns into capability columns.

The catalog is two files (docs/design/10-normalized-schema.md 10.1): ``capabilities.yaml`` names each
capability and its plugins, and ``columns.json`` records the columns Volatility declares for each plugin.
Everything a capability's table needs -- column names, SQL types, the time axis, the UNIQUE key -- follows
from those columns by the rules in this module, so nothing here is written per capability.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, cast

from atoami.vocabulary import catalog_document, memory_capability_name

if TYPE_CHECKING:
    from collections.abc import Iterable

CATALOG_DIR = Path(__file__).parent
CAPABILITIES_PATH = CATALOG_DIR / "capabilities.yaml"
COLUMNS_PATH = CATALOG_DIR / "columns.json"

#: The dump option's report column. The plugins run without a dump, so it is always ``Disabled``: not an
#: observation of the evidence, and the only column left out.
EXCLUDED_COLUMN = "File output"

#: Columns every memory table carries before the plugin's own columns.
PROVENANCE_COLUMNS = ("source_plugin", "row_index", "tree_depth", "parent_row_index")

#: Names a plugin column may not take after conversion: the shared record columns and the provenance columns.
RESERVED_COLUMN_NAMES = frozenset({"id", "_host_id", "_artifact_id", "_source", "_partition", "action", "details", *PROVENANCE_COLUMNS})

UNIX_MS_SUFFIX = "_unix_ms"

#: How many ``datetime`` columns make a row's times child rows (docs/design/10-normalized-schema.md 10.1, ADR-0082).
MULTI_TIME_COLUMNS = 2

#: Names a pattern-B capability's parent cannot take for a column: the child ``records`` table holds these.
CHILD_RECORD_COLUMN_NAMES = frozenset({"timestamp", f"timestamp{UNIX_MS_SUFFIX}", "time_kind"})

#: Prefix given to a column whose converted name is one of :data:`RESERVED_COLUMN_NAMES` (``Action`` -> ``vol_action``).
RESERVED_NAME_PREFIX = "vol_"

_FORMAT_HINTS = "volatility3.framework.renderers.format_hints"
_RENDERERS = "volatility3.framework.renderers"


@dataclass(frozen=True, slots=True)
class TypeRule:
    """How one Volatility column type becomes a column (10.1 "型")."""

    kind: str
    sql_type: str


#: The column types the catalog accepts. A plugin declaring any other type cannot be listed; a new type is
#: accepted by adding its rule here and to the design table.
TYPE_RULES = {
    "builtins.int": TypeRule("integer", "INTEGER"),
    f"{_FORMAT_HINTS}.Hex": TypeRule("address", "TEXT"),
    f"{_FORMAT_HINTS}.Bin": TypeRule("address", "TEXT"),
    "builtins.bool": TypeRule("boolean", "INTEGER"),
    "builtins.float": TypeRule("real", "REAL"),
    "builtins.str": TypeRule("text", "TEXT"),
    "datetime.datetime": TypeRule("datetime", "TEXT"),
    "builtins.bytes": TypeRule("hex", "TEXT"),
    f"{_FORMAT_HINTS}.HexBytes": TypeRule("hex", "TEXT"),
    f"{_RENDERERS}.LayerData": TypeRule("hex", "TEXT"),
    f"{_RENDERERS}.Disassembly": TypeRule("display", "TEXT"),
    f"{_FORMAT_HINTS}.MultiTypeData": TypeRule("display", "TEXT"),
}

#: The kinds of absent value Volatility distinguishes, by the type name the renderer writes.
ABSENT_KINDS = {
    "UnreadableValue": "Unreadable",
    "UnparsableValue": "Unparsable",
    "NotApplicableValue": "NotApplicable",
    "NotAvailableValue": "NotAvailable",
    # A plugin that marks a value absent without saying why (windows.modscan does) uses the base class itself.
    "BaseAbsentValue": "BaseAbsent",
}


class CatalogError(ValueError):
    """The catalog files are inconsistent with each other or with the rules of 10.1."""


def snake_case(name: str) -> str:
    """A Volatility column name as a column name: ``Offset(V)`` -> ``offset_v``, ``ImageFileName`` -> ``image_file_name``."""
    spaced = re.sub(r"[^0-9A-Za-z]+", "_", name)
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", spaced)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", spaced)
    return spaced.lower().strip("_")


@dataclass(frozen=True, slots=True)
class DeclaredColumn:
    """One column as Volatility declares it, in ``columns.json``."""

    name: str
    type: str


@dataclass(frozen=True, slots=True)
class Column:
    """One column of a capability's table, converted from a declared column."""

    source: str
    name: str
    type: str
    kind: str
    sql_type: str
    #: What a ``datetime`` column is, from ``time_meanings`` of its catalog entry; None where not declared (ADR-0251).
    meaning: str | None = None

    @property
    def unix_ms_name(self) -> str | None:
        """The companion column holding a ``datetime`` as epoch milliseconds."""
        return f"{self.name}{UNIX_MS_SUFFIX}" if self.kind == "datetime" else None


@dataclass(frozen=True, slots=True)
class MemoryCapability:
    """One memory capability: a name, the plugins feeding it, and the columns they share."""

    name: str
    os: str
    plugins: tuple[str, ...]
    coverage: str
    columns: tuple[Column, ...]

    @property
    def datetime_columns(self) -> tuple[Column, ...]:
        """The ``datetime`` columns, in order; what the capability's times are decided from (10.1)."""
        return tuple(column for column in self.columns if column.kind == "datetime")

    @property
    def multi_time(self) -> bool:
        """Whether a row holds two or more times, which makes the capability pattern B: one child row per time (ADR-0082)."""
        return len(self.datetime_columns) >= MULTI_TIME_COLUMNS

    @property
    def time_field(self) -> str | None:
        """The time axis column of a flat capability: its only ``datetime`` column; None when it has none or is pattern B."""
        datetimes = self.datetime_columns
        return datetimes[0].name if len(datetimes) == 1 else None


@dataclass(frozen=True, slots=True)
class PluginCatalog:
    """The parsed catalog."""

    volatility_version: str
    capabilities: tuple[MemoryCapability, ...]
    #: Plugin fully qualified name -> columns as declared, for the header check at run time.
    declared_columns: dict[str, tuple[DeclaredColumn, ...]]

    def capability(self, name: str) -> MemoryCapability:
        for capability in self.capabilities:
            if capability.name == name:
                return capability
        msg = f"{name} is not a capability of the plugin catalog"
        raise KeyError(msg)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(capability.name for capability in self.capabilities)


def convert_columns(declared: tuple[DeclaredColumn, ...], *, keep_excluded: bool = False) -> tuple[Column, ...]:
    """Apply the conversion rules of 10.1 to a plugin's declared columns.

    ``keep_excluded`` keeps the column the rules drop (``File output``): a dump job's rows are the only record of which file
    each row wrote (docs/design/09-result-store.md「`dumped/`」), so its conversion asks for it.
    """
    columns: list[Column] = []
    for column in declared:
        if column.name == EXCLUDED_COLUMN and not keep_excluded:
            continue
        rule = TYPE_RULES.get(column.type)
        if rule is None:
            msg = f"column {column.name!r} has type {column.type}, which 10.1 has no rule for"
            raise CatalogError(msg)
        name = snake_case(column.name)
        if name in RESERVED_COLUMN_NAMES:
            name = f"{RESERVED_NAME_PREFIX}{name}"
        columns.append(Column(source=column.name, name=name, type=column.type, kind=rule.kind, sql_type=rule.sql_type))
    return tuple(columns)


def read_declared_columns(path: Path = COLUMNS_PATH) -> tuple[str, dict[str, tuple[DeclaredColumn, ...]]]:
    """The Volatility version ``columns.json`` was generated with, and each plugin's declared columns."""
    with path.open(encoding="utf-8") as stream:
        document = json.load(stream)
    declared = {
        plugin: tuple(DeclaredColumn(name=column["name"], type=column["type"]) for column in columns)
        for plugin, columns in document["plugins"].items()
    }
    return str(document["volatility_version"]), declared


def build_catalog(
    entries: list[dict[str, object]],
    volatility_version: str,
    declared: dict[str, tuple[DeclaredColumn, ...]],
) -> PluginCatalog:
    """Check ``capabilities.yaml`` entries against ``columns.json`` and build the capabilities (10.1).

    Raises :class:`CatalogError` listing every problem found, so that one run of the check shows all of them.
    """
    problems: list[str] = []
    capabilities: list[MemoryCapability] = []
    seen_names: set[str] = set()
    seen_plugins: dict[str, str] = {}
    modules = _module_of_plugins(entries)

    for entry in entries:
        name = memory_capability_name(entry)
        if name in seen_names:
            problems.append(f"{name}: the capability name is used twice")
        seen_names.add(name)
        for plugin in _plugins_of(entry):
            if str(plugin) in seen_plugins:
                problems.append(f"{plugin}: listed in both {seen_plugins[str(plugin)]} and {name}")
            seen_plugins[str(plugin)] = name
        if "time_field" in entry:
            problems.append(f"{name}: time_field is not a catalog key; the times of a row follow from its columns' types (10.1)")
        capability = _check_entry(entry, name, declared, modules, problems)
        if capability is not None:
            capabilities.append(capability)

    problems.extend(
        f"{plugin}: columns.json holds columns for a plugin that capabilities.yaml does not list" for plugin in declared if plugin not in seen_plugins
    )
    if problems:
        msg = "the plugin catalog is inconsistent:\n  " + "\n  ".join(problems)
        raise CatalogError(msg)
    return PluginCatalog(volatility_version=volatility_version, capabilities=tuple(capabilities), declared_columns=declared)


def _check_entry(
    entry: dict[str, object],
    name: str,
    declared: dict[str, tuple[DeclaredColumn, ...]],
    modules: dict[str, str],
    problems: list[str],
) -> MemoryCapability | None:
    """Check one entry, appending what is wrong to ``problems``; the capability when its columns could be built."""
    plugins = tuple(str(plugin) for plugin in _plugins_of(entry))
    os_name = str(entry.get("os", ""))
    if os_name not in {"windows", "linux"}:
        problems.append(f"{name}: os must be windows or linux, not {entry.get('os')!r}")
    if not name.startswith(f"vol_{os_name}_"):
        problems.append(f"{name}: the name must start with vol_{os_name}_")
    if not plugins:
        problems.append(f"{name}: plugins is empty")
        return None
    if not entry.get("name") and (len(plugins) > 1 or _siblings(modules, plugins[0])):
        problems.append(f"{name}: a capability with several plugins, or whose plugin shares its module with another one, needs an explicit name")
    if not all(plugin.startswith(f"{os_name}.") for plugin in plugins):
        problems.append(f"{name}: every plugin must be a fully qualified {os_name}.* name")
    if not entry.get("coverage"):
        problems.append(f"{name}: coverage is required")

    missing = [plugin for plugin in plugins if plugin not in declared]
    if missing:
        problems.append(f"{name}: columns.json has no columns for {', '.join(missing)}")
        return None
    if len({tuple((column.name, column.type) for column in declared[plugin]) for plugin in plugins}) > 1:
        problems.append(f"{name}: the plugins do not declare the same columns (name, type, order)")
        return None
    try:
        columns = convert_columns(declared[plugins[0]])
    except CatalogError as exc:
        problems.append(f"{name}: {exc}")
        return None

    problems.extend(_column_problems(name, columns))
    columns = _with_time_meanings(name, columns, entry.get("time_meanings"), problems)
    return MemoryCapability(
        name=name,
        os=os_name,
        plugins=plugins,
        coverage=str(entry.get("coverage", "")),
        columns=columns,
    )


def _with_time_meanings(label: str, columns: tuple[Column, ...], meanings: object, problems: list[str]) -> tuple[Column, ...]:
    """``columns`` with the entry's ``time_meanings`` (declared column name -> text) set on their ``datetime`` columns (ADR-0251)."""
    if meanings is None:
        return columns
    if not isinstance(meanings, dict):
        problems.append(f"{label}: time_meanings must map a datetime column's name to its meaning")
        return columns
    datetimes = {column.source for column in columns if column.kind == "datetime"}
    problems.extend(f"{label}: time_meanings names {source!r}, which is not a datetime column" for source in meanings if source not in datetimes)
    problems.extend(
        f"{label}: the meaning of {source!r} must be a non-empty text"
        for source, text in meanings.items()
        if not isinstance(text, str) or not text.strip()
    )
    return tuple(
        replace(column, meaning=meanings[column.source]) if column.source in meanings and isinstance(meanings[column.source], str) else column
        for column in columns
    )


def _plugins_of(entry: dict[str, object]) -> Iterable[object]:
    """The ``plugins`` list of a catalog entry; an entry without one lists none."""
    return cast("Iterable[object]", entry.get("plugins") or ())


def _module_of_plugins(entries: list[dict[str, object]]) -> dict[str, str]:
    """Plugin -> its module path (the fully qualified name without the class)."""
    return {str(plugin): str(plugin).rpartition(".")[0] for entry in entries for plugin in _plugins_of(entry)}


def _siblings(modules: dict[str, str], plugin: str) -> bool:
    return sum(1 for module in modules.values() if module == modules[plugin]) > 1


def _column_problems(label: str, columns: tuple[Column, ...]) -> list[str]:
    problems: list[str] = []
    names: set[str] = set()
    pattern_b = sum(1 for column in columns if column.kind == "datetime") >= MULTI_TIME_COLUMNS
    for column in columns:
        produced = [column.name, *([column.unix_ms_name] if column.unix_ms_name else [])]
        for produced_name in produced:
            if pattern_b and produced_name in CHILD_RECORD_COLUMN_NAMES:
                problems.append(
                    f"{label}: column {column.source!r} converts to {produced_name}, which the child table of a pattern-B capability holds"
                )
            if not produced_name:
                problems.append(f"{label}: column {column.source!r} converts to an empty name")
            elif produced_name in RESERVED_COLUMN_NAMES:
                problems.append(f"{label}: column {column.source!r} converts to {produced_name}, which is a common column")
            elif produced_name in names:
                problems.append(f"{label}: column {column.source!r} converts to {produced_name}, which another column already has")
            names.add(produced_name)
    return problems


@cache
def load_catalog() -> PluginCatalog:
    """The plugin catalog of this installation, checked on first use."""
    entries = list(catalog_document(CAPABILITIES_PATH)["capabilities"])
    version, declared = read_declared_columns()
    return build_catalog(entries, version, declared)
