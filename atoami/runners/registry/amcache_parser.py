# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""AmcacheParser runners for the three Amcache capabilities, one per kind of CSV (docs/design/10-normalized-schema.md 10.3, ADR-0135).

``amcache_file_entries`` and ``amcache_driver_binaries`` hold a row with two or more times and are pattern B
(:class:`AmcacheParserChildTableRunner`); ``amcache_device_containers`` holds one and is pattern A
(:class:`AmcacheParserRunner`). Each task starts AmcacheParser once and reads only its capability's CSVs.
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
from collections import Counter
from datetime import date
from pathlib import Path  # noqa: TC003
from typing import TYPE_CHECKING, Any

from atoami.runners.base import BaseRunner, ChildTableRunner, RunContext
from atoami.runners.common import _normalize_to_iso_z, _to_unix_ms, iter_csv_rows, newest_file
from atoami.runners.regional_format import EZ_TOOLS_DATETIME_ARGS
from atoami.runners.registry import amcache_catalog
from atoami.runners.registry.hive_state import require_parsable_hives, tool_input
from atoami.runners.tool_exec import require_tool, run_tool
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping

    from atoami.runners.registry.amcache_catalog import AmcacheCsv, AmcacheTable

CSVF_PREFIX = "acp_output.csv"

#: The directory of the Capability that holds AmcacheParser's temporary copies while it runs (docs/design/08「AmcacheParserのデータベースと古い形式」).
TEMP_DIR_NAME = "_tmp"
_TOOL_NAME = "amcache_parser"

#: Recorded for each CSV of the databases (``_Databases_``) or the old-format keys (``_OldFormat_``) that has rows, which the
#: runner does not store: no real database has confirmed how its columns map (docs/design/14 the AmcacheParser runner warning
#: codes, ADR-0110). Only the ``amcache_file_entries`` task records it, so one CSV is not counted three times (ADR-0135).
W_CSV_NOT_STORED = "W_AMCACHE_CSV_NOT_STORED"
_NOT_STORED_KINDS = ("Databases", "OldFormat")
_NOT_STORED_CAPABILITY = amcache_catalog.FILE_ENTRIES.capability

#: Recorded for each CSV column the catalog does not declare; its values stay in ``details.undeclared_columns`` (docs/design/14 14.2).
W_UNDECLARED_COLUMN = "W_AMCACHE_UNDECLARED_COLUMN"

#: A decimal integer as AmcacheParser writes it; SQLite stores 64 bits.
_INTEGER = re.compile(r"[+-]?[0-9]+", re.ASCII)
_INT64_MIN, _INT64_MAX = -(1 << 63), (1 << 63) - 1
_BOOLEANS = {"true": 1, "false": 0}
#: ``MM-DD-YYYY``, the order AmcacheParser passes the registry's install and driver dates in (ADR-0136); no other order is guessed.
_DATE = re.compile(r"([0-9]{2})-([0-9]{2})-([0-9]{4})", re.ASCII)

#: The hive inside an ``amcache`` artifact directory (docs/design/03 §3.1.5).
AMCACHE_HIVE_NAME = "Amcache.hve"


def resolve_amcache_hive(artifact_path: Path) -> Path:
    """Return the hive to parse from an ``amcache`` artifact (docs/design/03 §3.1.5).

    The artifact is a directory holding ``Amcache.hve`` and the transaction logs
    AmcacheParser replays from that same directory, so the hive is resolved by name:
    the directory is not the input, and it holds more than one file. A path that is
    already a file is the hive itself, which is how a triage collection that gathered
    the bare hive is registered.

    Only the immediate directory is searched, and matching ignores case, because
    collection kits vary the spelling (docs/design/03 §3.1.4 uses the same rule).
    """
    if not artifact_path.is_dir():
        # A file is the hive; a path that is not there at all is reported as the
        # missing artifact it is, by the caller that opens it.
        return artifact_path
    entries = {entry.name.lower(): entry for entry in artifact_path.iterdir() if entry.is_file()}
    hive = entries.get(AMCACHE_HIVE_NAME.lower())
    if hive is None:
        msg = f"E_INPUT_NOT_FOUND: {AMCACHE_HIVE_NAME} not found in {artifact_path}"
        raise FileNotFoundError(msg)
    return hive


class _Notes:
    """What a task saw in the CSVs that is reported once it is done: the undeclared columns and how many rows held a value in each."""

    def __init__(self) -> None:
        self.undeclared: Counter[str] = Counter()

    def warnings(self, *, capability: str, source: str) -> list[str]:
        return [
            f"{W_UNDECLARED_COLUMN}: capability={capability} source={source} column={column} count={count}"
            for column, count in sorted(self.undeclared.items())
        ]


def _cell(source: Mapping[str, str | None], column: str) -> str:
    """The stripped text of one CSV cell; "" for a column the row does not reach.

    ``csv.DictReader`` fills the columns of a row shorter than its header with None.
    """
    value = source.get(column)
    return value.strip() if isinstance(value, str) else ""


def _original(source: Mapping[str, str | None], column: str) -> str:
    """One CSV cell exactly as it is written, "" for a column the row does not reach."""
    value = source.get(column)
    return value if isinstance(value, str) else ""


def _date(text: str) -> str | None:
    """``MM-DD-YYYY`` as ``YYYY-MM-DD``; None for any other form and for a day the calendar does not have."""
    match = _DATE.fullmatch(text)
    if match is None:
        return None
    month, day, year = (int(part) for part in match.groups())
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _convert(kind: str, text: str) -> object | None:
    """``text`` as the value of a column of ``kind``, or None when it does not convert (docs/design/10 10.3「列の変換規則」)."""
    if kind == amcache_catalog.TEXT:
        return text
    if kind == amcache_catalog.EXTENSION:
        return text.removeprefix(".")
    if kind == amcache_catalog.INTEGER:
        number = int(text) if _INTEGER.fullmatch(text) else None
        return number if number is not None and _INT64_MIN <= number <= _INT64_MAX else None
    if kind == amcache_catalog.BOOL:
        return _BOOLEANS.get(text.lower())
    if kind == amcache_catalog.DATE:
        return _date(text)
    return _normalize_to_iso_z(text)


def _row_values(table: AmcacheTable, source: Mapping[str, str | None], notes: _Notes) -> tuple[dict[str, object | None], dict[str, Any]]:
    """The columns of one CSV row by their names, and the ``details`` of the row.

    An empty cell is null (or no time). A value that does not convert is null and stays in ``details.unconvertible_columns``;
    a column the catalog does not declare stays in ``details.undeclared_columns`` (docs/design/10 10.3). Both keep the cell
    as the CSV holds it, spaces included: the stripped text is only what a declared column is converted from and what counts as empty.
    """
    values: dict[str, object | None] = {}
    unconvertible: dict[str, str] = {}
    # The two layouts name some columns alike and mean different things by them, so the header of the file decides (ADR-0266).
    old = table.old_layout_header is not None and table.old_layout_header in source
    declared: set[str] = set()
    for column in table.columns:
        header = column.old_csv if old else column.csv
        if not header:
            values[column.name] = None
            continue
        declared.add(header)
        text = _cell(source, header)
        if column.zero_is_absent and text == "0":
            text = ""
        converted = _convert(column.kind, text) if text else None
        if text and converted is None:
            unconvertible[header] = _original(source, header)
        values[column.name] = None if converted == "" else converted  # an extension that was only its dot
    undeclared = {name: _original(source, name) for name in source if name is not None and name not in declared}
    details: dict[str, Any] = {}
    if unconvertible:
        details["unconvertible_columns"] = unconvertible
    if undeclared:
        details["undeclared_columns"] = undeclared
    for name, text in undeclared.items():
        if text.strip():
            notes.undeclared[name] += 1
        else:
            notes.undeclared.setdefault(name, 0)
    return values, details


def _csv_path(raw_dir: Path, csv: AmcacheCsv) -> Path | None:
    """The newest file AmcacheParser wrote for ``csv``, under the first of its names that exists."""
    prefix = CSVF_PREFIX.rsplit(".", 1)[0]
    for name in csv.names:
        match = newest_file(raw_dir.glob(f"{prefix}_{name}.csv"))
        if match is not None:
            return match
    return None


def _rows(
    table: AmcacheTable, raw_dir: Path, source_file: str, notes: _Notes
) -> Iterator[tuple[AmcacheCsv, dict[str, Any], dict[str, object | None], dict[str, Any]]]:
    """Each CSV row of the capability as ``(csv, identity, values, details)``, one row at a time; the position counts from 0 per CSV."""
    for csv in table.csvs:
        path = _csv_path(raw_dir, csv)
        if path is None:
            continue
        for index, source in enumerate(iter_csv_rows(path)):
            values, details = _row_values(table, source, notes)
            yield csv, {"source_file": source_file, "row_index": index}, values, details


def _pattern_b_records(table: AmcacheTable, raw_dir: Path, source_file: str, notes: _Notes) -> Iterator[dict[str, Any]]:
    """The records of a pattern-B capability: the CSV's columns without its times, and a ``(action, timestamp, time_kind)`` event for each time."""
    times = {column.name for column in table.time_columns}
    for csv, identity, values, details in _rows(table, raw_dir, source_file, notes):
        row: dict[str, Any] = {**identity, **{name: value for name, value in values.items() if name not in times}, "details": details}
        if csv.is_associated is not None:
            row["is_associated"] = csv.is_associated
        row["events"] = [(None, values[column.name], column.name) for column in table.time_columns if values[column.name] is not None]
        yield row


def _pattern_a_records(table: AmcacheTable, raw_dir: Path, source_file: str, notes: _Notes) -> Iterator[dict[str, Any]]:
    """The records of a pattern-A capability: the CSV's columns, each time as text and ``_unix_ms``, and a null ``action``."""
    for _, identity, values, details in _rows(table, raw_dir, source_file, notes):
        row: dict[str, Any] = {"action": None, **identity}
        for column in table.columns:
            value = values[column.name]
            row[column.name] = value
            if column.kind == amcache_catalog.TIME:
                row[f"{column.name}_unix_ms"] = None if value is None else _to_unix_ms(str(value))
        row["details"] = json.dumps(details, ensure_ascii=False, separators=(",", ":"))
        yield row


def _stamped(runner: BaseRunner, context: RunContext, records: Iterable[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    return ({"_source": runner.source_name, "_artifact_id": context.artifact_id, "_host_id": context.host_id, **record} for record in records)


def _warn_csvs_not_stored(runner: BaseRunner, context: RunContext, raw_dir: Path) -> None:
    """One ``W_AMCACHE_CSV_NOT_STORED`` for each database or old-format CSV that has rows, named without ``acp_output_`` and ``.csv``.

    The hive's CSVs are picked by their exact names, so these never reach the rows; they stay in the raw output.
    A CSV is counted by its records, which a line break inside a quoted cell does not multiply, and one with only
    its header is not worth a warning.
    """
    prefix = f"{CSVF_PREFIX.rsplit('.', 1)[0]}_"
    for kind in _NOT_STORED_KINDS:
        for path in sorted(raw_dir.glob(f"{prefix}{kind}_*.csv")):
            rows = sum(1 for _ in iter_csv_rows(path))
            if rows:
                name = path.name.removeprefix(prefix).removesuffix(".csv")
                context.warnings.append(f"{W_CSV_NOT_STORED}: capability={context.capability} source={runner.source_name} name={name} count={rows}")


def _run_amcache_parser(runner: BaseRunner, context: RunContext, *, amcache_parser_path: Path, amcache_hive_path: Path) -> Path:
    """Run AmcacheParser on ``amcache_hive_path``, which writes its CSVs to the capability's raw directory; return that directory."""
    require_tool(amcache_parser_path, "amcache_parser")
    if not amcache_hive_path.exists():
        msg = f"E_INPUT_NOT_FOUND: amcache_hive not found: {amcache_hive_path}"
        raise FileNotFoundError(msg)

    raw_dir = runner.raw_dir(context, "amcache_parser")

    # AmcacheParser reads the databases beside the hive from temporary copies and by default puts them in a
    # folder next to itself, stopping with exit code 1 where that cannot be written. They go in a folder of
    # ours instead, empty before the run and gone after it, however the run ends (docs/design/08).
    temp_dir = context.output_dir / context.capability / TEMP_DIR_NAME / _TOOL_NAME
    shutil.rmtree(temp_dir, ignore_errors=True)
    temp_dir.mkdir(parents=True)
    try:
        run_tool(
            [
                str(amcache_parser_path),
                "-f",
                str(amcache_hive_path),
                "--csv",
                str(raw_dir),
                "--csvf",
                CSVF_PREFIX,
                "--temp",
                str(temp_dir),
                # Seven-digit fractions, ':' whatever the culture (docs/design/08「.NETツールのカルチャ」).
                *EZ_TOOLS_DATETIME_ARGS,
                "-i",  # Always include AssociatedFileEntries output
            ],
            tool_name=_TOOL_NAME,
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        with contextlib.suppress(OSError):
            temp_dir.parent.rmdir()  # ``_tmp/`` itself, once nothing else is in it
    if context.capability == _NOT_STORED_CAPABILITY:
        _warn_csvs_not_stored(runner, context, raw_dir)
    return raw_dir


def _run_amcache(
    runner: BaseRunner,
    context: RunContext,
    *,
    tool_path: Path,
    artifact_path: Path,
    records: Callable[[AmcacheTable, Path, str, _Notes], Iterator[dict[str, Any]]],
) -> Path:
    """Resolve the hive, check that it parses, run AmcacheParser once and merge the capability's records."""
    table = amcache_catalog.TABLES.get(context.capability)
    if table is None:
        msg = f"E_INPUT_UNSUPPORTED_TYPE: {context.capability} is not an Amcache capability"
        raise ValueError(msg)
    hive_path = resolve_amcache_hive(artifact_path)
    # The logs are part of the input only when the artifact is the directory that holds them. A bare hive
    # file is the whole artifact, so a log beside it is neither counted nor handed over (ADR-0043).
    with_logs = artifact_path.is_dir()
    # A dirty hive without its logs is aborted by AmcacheParser and writes nothing, so
    # without this the task completes holding nothing (docs/design/14 14.2節).
    require_parsable_hives(hive_path, warnings=context.warnings, with_logs=with_logs, register_as="amcache_dir")
    # A bare hive file goes alone into a directory of its own (ADR-0043). Its CSVs do not
    # name the hive, so the hive's place in the artifact is worked out here: the file name for a bare hive, else its
    # path below the artifact (docs/design/10「共通規約」, ADR-0134).
    source_file = hive_path.relative_to(artifact_path).as_posix() if with_logs else hive_path.name
    with tool_input(hive_path, with_logs=with_logs) as (tool_hive_path, _):
        raw_dir = _run_amcache_parser(runner, context, amcache_parser_path=tool_path, amcache_hive_path=tool_hive_path)
    notes = _Notes()
    db_path = runner._merge_and_export(context=context, incoming=_stamped(runner, context, records(table, raw_dir, source_file, notes)))  # noqa: SLF001
    context.warnings.extend(notes.warnings(capability=context.capability, source=runner.source_name))
    return db_path


class AmcacheParserRunner(BaseRunner):
    """Reads the pattern-A Amcache capability, ``amcache_device_containers``, from AmcacheParser's CSV (docs/design/10 10.3)."""

    tool_version_args = ("--version",)
    supported_artifact_types = (ArtifactType.AMCACHE_DIR,)
    merge_operation = "amcache_parser merge"

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        return _run_amcache(self, context, tool_path=tool_path, artifact_path=artifact_path, records=_pattern_a_records)


class AmcacheParserChildTableRunner(ChildTableRunner):
    """Reads the pattern-B Amcache capabilities from AmcacheParser's CSVs: a parent row per CSV row, a child row per time (ADR-0082, ADR-0135)."""

    #: 2: ``amcache_file_entries.file_extension`` without its dot (ADR-0239). 3: the old layout's columns of ``amcache_file_entries``
    #: (ADR-0266). The other pattern-B capabilities are rerun for nothing.
    runner_version = 3
    tool_version_args = ("--version",)
    supported_artifact_types = (ArtifactType.AMCACHE_DIR,)
    merge_operation = "amcache_parser merge"

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        return _run_amcache(self, context, tool_path=tool_path, artifact_path=artifact_path, records=_pattern_b_records)


__all__ = ["AmcacheParserChildTableRunner", "AmcacheParserRunner", "resolve_amcache_hive"]
