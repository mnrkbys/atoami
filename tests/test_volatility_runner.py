# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""VolatilityRunner against a stand-in for Volatility (docs/design/14-quality-and-ops.md 14.14 VOL-007 to VOL-011).

The stand-in writes what the ``typedjsonl`` renderer would: the column declaration the plugin catalog records, then
the rows a test supplies. The rows are Volatility's own values keyed by its column names, which is what the plugins
declare and what the catalog's header check compares.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import IO, TYPE_CHECKING, Any

import pytest

from atoami.config import RunnerConfig
from atoami.runners.base import RunContext
from atoami.runners.memory import volatility
from atoami.runners.memory.catalog.model import load_catalog
from atoami.runners.memory.inputs import MemoryInputs, resolve_memory_inputs
from atoami.runners.memory.volatility import PLUGIN_DIR, VolatilityRunner, build_volatility_command
from atoami.vocabulary import ArtifactType
from tests.fake_tool import patch_tool_launch

if TYPE_CHECKING:
    from pathlib import Path

WARMUP_PLUGIN = "windows.info.Info"
PAGING_PLUGIN = "paging_files.PagingFiles"
PSLIST_PLUGIN = "windows.pslist.PsList"
PSSCAN_PLUGIN = "windows.psscan.PsScan"
NETSCAN_PLUGIN = "windows.netscan.NetScan"
NETSTAT_PLUGIN = "windows.netstat.NetStat"

PROCESSES = "vol_windows_processes"
CONNECTIONS = "vol_windows_connections"

#: What the kernel's table holds on the reference images: the two files, then the unnamed virtual store.
STANDARD_TABLE = [(0, "\\??\\C:\\pagefile.sys", 4096), (1, "\\??\\C:\\swapfile.sys", 2048), (2, "", 512)]

UNREADABLE = {"absent": "UnreadableValue"}
NOT_APPLICABLE = {"absent": "NotApplicableValue"}

#: A pslist row in Volatility's own terms (its column names), as the plugin reports it.
PSLIST_ROW: dict[str, Any] = {
    "PID": 616,
    "PPID": 4,
    "ImageFileName": "svchost.exe",
    "Offset(V)": 169917373022272,
    "Threads": 13,
    "Handles": UNREADABLE,
    "SessionId": 0,
    "Wow64": False,
    "CreateTime": "2026-08-19T01:39:20+00:00",
    "ExitTime": NOT_APPLICABLE,
    "File output": "Disabled",
}


def _memory_dir(tmp_path: Path, *, image_name: str = "memory.raw", companions: tuple[str, ...] = ()) -> Path:
    memory_dir = tmp_path / "memory_dir-001"
    memory_dir.mkdir(parents=True, exist_ok=True)
    (memory_dir / image_name).write_bytes(b"image-bytes")
    for name in companions:
        (memory_dir / name).write_bytes(b"companion-bytes")
    return memory_dir


def _context(tmp_path: Path, capability: str, *, plugin_workers: int = 1) -> RunContext:
    return RunContext(
        host_id="HOST-1",
        artifact_id="memory_dir-001",
        artifact_type=ArtifactType.MEMORY_DIR,
        capability=capability,
        output_dir=tmp_path / "cases" / "IR-1" / "HOST-1" / "memory_dir-001",
        export_normalized_json=False,
        host_os="windows",
        runner_config=RunnerConfig.model_validate(
            {"class": "x", "os": ["windows"], "volatility": {"plugin_workers": plugin_workers}},
        ),
    )


def typed_lines(plugin: str, rows: list[dict[str, Any]], *, depths: list[int] | None = None) -> bytes:
    """What ``typedjsonl`` writes for ``plugin``: the catalog's column declaration, then one line per row."""
    columns = load_catalog().declared_columns[plugin]
    lines = [json.dumps({"columns": [{"name": column.name, "type": column.type} for column in columns]})]
    for index, row in enumerate(rows):
        values = [row.get(column.name) for column in columns]
        lines.append(json.dumps({"depth": depths[index] if depths else 1, "values": values}))
    return ("\n".join(lines) + "\n").encode("utf-8")


def paging_table_lines(table: list[tuple[int, str, int]]) -> bytes:
    """What ``paging_files.PagingFiles`` prints through ``typedjsonl``."""
    columns = [{"name": "Number", "type": "builtins.int"}, {"name": "Name", "type": "builtins.str"}, {"name": "Size", "type": "builtins.int"}]
    lines = [json.dumps({"columns": columns}), *(json.dumps({"depth": 1, "values": list(row)}) for row in table)]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _install_fake_volatility(
    monkeypatch: pytest.MonkeyPatch,
    *,
    outputs: dict[str, bytes] | None = None,
    rows_by_plugin: dict[str, list[dict[str, Any]]] | None = None,
    failing_plugins: tuple[str, ...] = (),
    calls: list[list[str]] | None = None,
    paging_table: list[tuple[int, str, int]] | None = None,
    stderr_by_plugin: dict[str, bytes] | None = None,
) -> None:
    """Replace Volatility with a stub that writes the canned output of each plugin.

    ``rows_by_plugin`` is written as the renderer would; ``outputs`` is written verbatim, for a test that needs
    a header the catalog does not know or no header at all. A plugin in neither prints just its declaration.
    ``paging_table`` is what the paging-file plugin prints; ``failing_plugins`` can name that plugin to make the table unreadable,
    and a plugin in ``stderr_by_plugin`` fails with that standard error instead of the default one.
    """

    def _fake_volatility(command: list[str], stdout: IO[bytes]) -> tuple[int, None, bytes]:
        plugin = command[-1]
        if calls is not None:
            calls.append(command)
        if plugin in (stderr_by_plugin or {}):
            return 1, None, (stderr_by_plugin or {})[plugin]
        if plugin in failing_plugins:
            return 1, None, b"plugin exploded"
        if outputs is not None and plugin in outputs:
            stdout.write(outputs[plugin])
        elif plugin == PAGING_PLUGIN:
            stdout.write(paging_table_lines(STANDARD_TABLE if paging_table is None else paging_table))
        else:
            stdout.write(typed_lines(plugin, (rows_by_plugin or {}).get(plugin, [])))
        return 0, None, b""

    patch_tool_launch(monkeypatch, _fake_volatility)


def _read_records(context: RunContext) -> list[dict[str, Any]]:
    """One dict per plugin row. A pattern-B capability's times are child rows, folded back in as columns (and ``*_unix_ms``)."""
    db_path = context.output_dir / context.capability / "normalized.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "mem_rows" not in tables:
            return [dict(row) for row in conn.execute("SELECT * FROM records ORDER BY id")]
        rows = {row["id"]: {**dict(row), "action": None} for row in conn.execute("SELECT * FROM mem_rows ORDER BY id")}
        capability = load_catalog().capability(context.capability)
        for column in capability.datetime_columns:
            for row in rows.values():
                row[column.name] = row[f"{column.name}_unix_ms"] = None
        for child in conn.execute("SELECT * FROM records ORDER BY id"):
            assert child["action"] is None
            row = rows[child["mem_row_id"]]
            row[child["time_kind"]], row[f"{child['time_kind']}_unix_ms"] = child["timestamp"], child["timestamp_unix_ms"]
    return list(rows.values())


def _tool(tmp_path: Path) -> Path:
    vol_path = tmp_path / "vol.exe"
    vol_path.write_text("", encoding="utf-8")
    return vol_path


def _run(tmp_path: Path, context: RunContext) -> None:
    VolatilityRunner().run(context=context, tool_path=_tool(tmp_path), artifact_path=_memory_dir(tmp_path))


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# memory_dir input resolution
# ---------------------------------------------------------------------------


def test_resolve_memory_inputs_selects_the_image_and_leaves_the_page_files_to_the_table(tmp_path: Path) -> None:
    memory_dir = _memory_dir(tmp_path, companions=("pagefile.sys", "swapfile.sys"))
    warnings: list[str] = []

    inputs = resolve_memory_inputs(memory_dir, warnings=warnings)

    assert inputs.image_path.name == "memory.raw"
    # The page file numbers are only known once the warm-up has read the kernel's table.
    assert inputs.swap_paths == ()
    assert warnings == []


def test_resolve_memory_inputs_prefers_raw_over_other_suffixes(tmp_path: Path) -> None:
    memory_dir = _memory_dir(tmp_path, image_name="memory.raw")
    (memory_dir / "memory.dmp").write_bytes(b"other")

    inputs = resolve_memory_inputs(memory_dir)

    assert inputs.image_path.name == "memory.raw"


def test_resolve_memory_inputs_rejects_two_images_of_the_same_rank(tmp_path: Path) -> None:
    memory_dir = _memory_dir(tmp_path, image_name="first.raw")
    (memory_dir / "second.raw").write_bytes(b"image-bytes")

    with pytest.raises(ValueError, match="E_INPUT_AMBIGUOUS_MEMORY_IMAGE"):
        resolve_memory_inputs(memory_dir)


def test_resolve_memory_inputs_warns_for_vmem_without_metadata(tmp_path: Path) -> None:
    memory_dir = _memory_dir(tmp_path, image_name="snapshot.vmem")
    warnings: list[str] = []

    resolve_memory_inputs(memory_dir, warnings=warnings)

    assert any(warning.startswith("W_MEMORY_VMWARE_METADATA_MISSING") for warning in warnings)


def test_resolve_memory_inputs_accepts_vmem_with_metadata(tmp_path: Path) -> None:
    memory_dir = _memory_dir(tmp_path, image_name="snapshot.vmem", companions=("snapshot.vmsn",))
    warnings: list[str] = []

    inputs = resolve_memory_inputs(memory_dir, warnings=warnings)

    assert inputs.image_path.name == "snapshot.vmem"
    assert warnings == []


def test_resolve_memory_inputs_warns_for_hibernation_file(tmp_path: Path) -> None:
    memory_dir = _memory_dir(tmp_path, companions=("hiberfil.sys",))
    warnings: list[str] = []

    resolve_memory_inputs(memory_dir, warnings=warnings)

    assert any(warning.startswith("W_INPUT_UNSUPPORTED_COMPANION") for warning in warnings)


# ---------------------------------------------------------------------------
# command construction (VOL-011)
# ---------------------------------------------------------------------------


def test_the_command_passes_the_renderer_directory_and_no_plugin_argument(tmp_path: Path) -> None:
    inputs = resolve_memory_inputs(_memory_dir(tmp_path))

    command = build_volatility_command(vol_path=_tool(tmp_path), inputs=inputs, plugin=PSLIST_PLUGIN)

    assert command[command.index("-p") + 1] == str(PLUGIN_DIR)
    assert command[command.index("-r") + 1] == "typedjsonl"
    assert command[-2:] == [str(inputs.image_path), PSLIST_PLUGIN]
    assert command[-3] == "-f"
    # Nothing follows the plugin name, so no option (a dump, a pid filter) can reach the plugin.
    assert command.index(PSLIST_PLUGIN) == len(command) - 1


def test_the_swap_files_come_before_the_image_option_never_directly_before_the_plugin(tmp_path: Path) -> None:
    memory_dir = _memory_dir(tmp_path, companions=("pagefile.sys", "swapfile.sys"))
    inputs = MemoryInputs(image_path=memory_dir / "memory.raw", swap_paths=(memory_dir / "pagefile.sys", memory_dir / "swapfile.sys"))

    command = build_volatility_command(vol_path=_tool(tmp_path), inputs=inputs, plugin=PSLIST_PLUGIN)

    swap_index = command.index("--single-swap-locations")
    file_index = command.index("-f")
    # argparse would swallow the plugin name as another swap location otherwise.
    assert swap_index < file_index < command.index(PSLIST_PLUGIN)
    assert command[swap_index + 1 : file_index] == [str(memory_dir / "pagefile.sys"), str(memory_dir / "swapfile.sys")]


def test_a_number_without_a_file_is_passed_as_an_empty_position_directly_before_the_image_option(tmp_path: Path) -> None:
    memory_dir = _memory_dir(tmp_path, companions=("swapfile.sys",))
    inputs = MemoryInputs(image_path=memory_dir / "memory.raw", swap_paths=(None, memory_dir / "swapfile.sys"))

    command = build_volatility_command(vol_path=_tool(tmp_path), inputs=inputs, plugin=PSLIST_PLUGIN)

    swap_index = command.index("--single-swap-locations")
    # PGF-005: the empty string keeps swapfile.sys at number 1, and -f still follows the last position.
    assert command[swap_index + 1 : swap_index + 3] == ["", str(memory_dir / "swapfile.sys")]
    assert command[swap_index + 3] == "-f"


def test_no_swap_option_is_passed_when_no_page_file_was_collected(tmp_path: Path) -> None:
    for swap_paths in ((), (None, None)):
        inputs = MemoryInputs(image_path=tmp_path / "memory.raw", swap_paths=swap_paths)

        command = build_volatility_command(vol_path=_tool(tmp_path), inputs=inputs, plugin=PSLIST_PLUGIN)

        assert "--single-swap-locations" not in command


def test_the_plugin_directory_holds_the_renderer_and_the_plugins_and_nothing_that_imports_the_package() -> None:
    assert sorted(path.name for path in PLUGIN_DIR.glob("*.py")) == [
        "paging_files.py",
        "pe_headers.py",
        "string_mappings.py",
        "typedjsonl.py",
        "vad_absent.py",
    ]
    for path in PLUGIN_DIR.glob("*.py"):
        assert not re.search(r"^\s*(from|import)\s+atoami", path.read_text(encoding="utf-8"), re.MULTILINE)


# ---------------------------------------------------------------------------
# running a capability
# ---------------------------------------------------------------------------


def test_a_capability_stores_the_rows_of_its_plugins_in_catalog_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(
        monkeypatch,
        rows_by_plugin={
            PSLIST_PLUGIN: [PSLIST_ROW, {**PSLIST_ROW, "PID": 700, "Offset(V)": 170000000000000}],
            PSSCAN_PLUGIN: [{**PSLIST_ROW, "PID": 800, "Offset(V)": 170000000000001}],
        },
    )

    _run(tmp_path, context)

    records = _read_records(context)
    assert [(r["source_plugin"], r["row_index"], r["pid"]) for r in records] == [
        (PSLIST_PLUGIN, 0, 616),
        (PSLIST_PLUGIN, 1, 700),
        (PSSCAN_PLUGIN, 0, 800),
    ]
    first = records[0]
    assert first["_source"] == "atoami.runners.memory.volatility.VolatilityRunner"
    assert (first["tree_depth"], first["parent_row_index"], first["action"]) == (0, None, None)
    assert first["offset_v"] == "0x00009a89f8a90040"
    assert first["create_time"] == "2026-08-19T01:39:20.000000Z"
    assert first["create_time_unix_ms"] == 1787103560000
    assert first["wow64"] == 0
    assert first["handles"] is None
    assert json.loads(first["details"]) == {"absent": {"handles": "Unreadable", "exit_time": "NotApplicable"}}
    assert "file_output" not in first


def test_a_row_with_no_absent_value_stores_empty_details_as_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    complete = {**PSLIST_ROW, "Handles": 5, "ExitTime": "2026-08-19T02:00:00+00:00"}
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [complete]})

    _run(tmp_path, context)

    [record] = _read_records(context)
    assert record["details"] == "{}"
    assert (record["handles"], record["exit_time"], record["exit_time_unix_ms"]) == (5, "2026-08-19T02:00:00.000000Z", 1787104800000)


@pytest.mark.parametrize(
    ("returned", "stored"),
    [("1601-01-01T00:30:00+01:00", None), ("1600-12-31T23:30:00-01:00", "1601-01-01T00:30:00.000000Z")],
)
def test_the_1601_boundary_is_the_utc_instant_not_the_written_year(
    returned: str, stored: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [{**PSLIST_ROW, "ExitTime": returned}]})

    _run(tmp_path, context)

    [record] = _read_records(context)
    assert record["exit_time"] == stored


def test_a_tree_plugin_keeps_its_depth_and_parents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pstree = next(c for c in load_catalog().capabilities if "windows.pstree.PsTree" in c.plugins)
    context = _context(tmp_path, pstree.name)
    rows = [{"PID": 4}, {"PID": 100}, {"PID": 200}, {"PID": 300}, {"PID": 5}]
    depths = [1, 2, 3, 2, 1]
    plugin = "windows.pstree.PsTree"
    _install_fake_volatility(monkeypatch, outputs={plugin: typed_lines(plugin, rows, depths=depths)})

    _run(tmp_path, context)

    records = _read_records(context)
    assert [(r["pid"], r["tree_depth"], r["parent_row_index"]) for r in records] == [
        (4, 0, None),
        (100, 1, 0),
        (200, 2, 1),
        (300, 1, 0),
        (5, 0, None),
    ]


def test_a_column_named_like_an_sql_keyword_is_stored_and_read_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """shimcachemem declares ``Order``, ssdt ``Index``: the store has to quote what a plugin names its columns."""
    plugin = "windows.shimcachemem.ShimcacheMem"
    capability = next(c for c in load_catalog().capabilities if plugin in c.plugins)
    assert "order" in [column.name for column in capability.columns]
    context = _context(tmp_path, capability.name)
    context.export_normalized_json = True
    _install_fake_volatility(monkeypatch, rows_by_plugin={plugin: [{"Order": 3, "File Path": "C:\\Windows\\a.exe"}]})

    _run(tmp_path, context)

    [record] = _read_records(context)
    assert (record["order"], record["file_path"]) == (3, "C:\\Windows\\a.exe")
    exported = json.loads((context.output_dir / context.capability / "normalized.json").read_text(encoding="utf-8"))
    assert exported[0]["order"] == 3


# ---------------------------------------------------------------------------
# VOL-007: no row is dropped as a duplicate
# ---------------------------------------------------------------------------


def test_rows_that_differ_only_in_the_virtual_address_are_both_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(
        monkeypatch,
        rows_by_plugin={PSSCAN_PLUGIN: [PSLIST_ROW, {**PSLIST_ROW, "Offset(V)": PSLIST_ROW["Offset(V)"] + 4096}]},
    )

    _run(tmp_path, context)

    assert [r["offset_v"] for r in _read_records(context)] == ["0x00009a89f8a90040", "0x00009a89f8a91040"]
    assert not any(w.startswith("W_STORE_DUPLICATE_RECORDS") for w in context.warnings)


def test_rows_identical_in_every_column_are_both_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [PSLIST_ROW, PSLIST_ROW]})

    _run(tmp_path, context)

    assert [r["row_index"] for r in _read_records(context)] == [0, 1]
    assert not any(w.startswith("W_STORE_DUPLICATE_RECORDS") for w in context.warnings)


def test_a_rerun_replaces_the_rows_it_wrote_before(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [PSLIST_ROW, PSLIST_ROW]})
    _run(tmp_path, context)
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [PSLIST_ROW]})

    _run(tmp_path, context)

    assert len(_read_records(context)) == 1


# ---------------------------------------------------------------------------
# VOL-008: the header check
# ---------------------------------------------------------------------------


def _header(columns: list[tuple[str, str]]) -> bytes:
    return (json.dumps({"columns": [{"name": name, "type": type_name} for name, type_name in columns]}) + "\n").encode("utf-8")


def _pslist_columns() -> list[tuple[str, str]]:
    return [(column.name, column.type) for column in load_catalog().declared_columns[PSLIST_PLUGIN]]


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda cols: [("Pid", cols[0][1]), *cols[1:]], id="renamed"),
        pytest.param(lambda cols: [(cols[0][0], "builtins.str"), *cols[1:]], id="retyped"),
        pytest.param(lambda cols: [*cols, ("Extra", "builtins.int")], id="added"),
        pytest.param(lambda cols: cols[:-1], id="removed"),
        pytest.param(lambda cols: [cols[1], cols[0], *cols[2:]], id="reordered"),
    ],
)
def test_a_plugin_whose_columns_changed_fails_alone_and_stores_no_row(mutate: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN401
    context = _context(tmp_path, PROCESSES)
    changed = _header(mutate(_pslist_columns())) + (json.dumps({"depth": 1, "values": [1] * 11}) + "\n").encode("utf-8")
    _install_fake_volatility(monkeypatch, outputs={PSLIST_PLUGIN: changed}, rows_by_plugin={PSSCAN_PLUGIN: [PSLIST_ROW]})

    _run(tmp_path, context)

    assert [r["source_plugin"] for r in _read_records(context)] == [PSSCAN_PLUGIN]
    [warning] = [w for w in context.warnings if w.startswith("W_MEMORY_PLUGIN_FAILED")]
    assert PSLIST_PLUGIN in warning
    assert "E_TOOL_OUTPUT_SCHEMA_MISMATCH" in warning


def test_an_output_without_a_header_is_a_failure_of_that_plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, outputs={PSLIST_PLUGIN: b""}, rows_by_plugin={PSSCAN_PLUGIN: [PSLIST_ROW]})

    _run(tmp_path, context)

    assert [r["source_plugin"] for r in _read_records(context)] == [PSSCAN_PLUGIN]
    assert any("E_TOOL_OUTPUT_SCHEMA_MISMATCH" in w for w in context.warnings)


def test_a_plugin_that_prints_only_its_header_succeeds_with_no_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSSCAN_PLUGIN: [PSLIST_ROW]})

    _run(tmp_path, context)

    assert [r["source_plugin"] for r in _read_records(context)] == [PSSCAN_PLUGIN]
    assert not any(w.startswith("W_MEMORY_PLUGIN_FAILED") for w in context.warnings)


def test_a_line_that_is_not_json_fails_that_plugin_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    broken = typed_lines(PSLIST_PLUGIN, [PSLIST_ROW]) + b"not json at all\n"
    _install_fake_volatility(monkeypatch, outputs={PSLIST_PLUGIN: broken}, rows_by_plugin={PSSCAN_PLUGIN: [PSLIST_ROW]})

    _run(tmp_path, context)

    assert [r["source_plugin"] for r in _read_records(context)] == [PSSCAN_PLUGIN]
    assert any(w.startswith("W_MEMORY_PLUGIN_FAILED") and PSLIST_PLUGIN in w for w in context.warnings)


# ---------------------------------------------------------------------------
# VOL-009: failures
# ---------------------------------------------------------------------------


def test_one_failing_plugin_is_a_warning_and_the_other_plugins_rows_are_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [PSLIST_ROW]}, failing_plugins=(PSSCAN_PLUGIN,))

    _run(tmp_path, context)

    assert [r["source_plugin"] for r in _read_records(context)] == [PSLIST_PLUGIN]
    [warning] = [w for w in context.warnings if w.startswith("W_MEMORY_PLUGIN_FAILED")]
    assert PSSCAN_PLUGIN in warning
    assert "E_TOOL_EXEC_FAILED" in warning


def test_the_task_fails_when_every_plugin_of_the_capability_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, failing_plugins=(PSLIST_PLUGIN, PSSCAN_PLUGIN))

    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED"):
        _run(tmp_path, context)


def test_every_plugin_failing_on_its_columns_keeps_the_schema_mismatch_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, outputs={PSLIST_PLUGIN: _header([("Other", "builtins.int")]), PSSCAN_PLUGIN: b""})

    with pytest.raises(RuntimeError, match="E_TOOL_OUTPUT_SCHEMA_MISMATCH"):
        _run(tmp_path, context)


def test_a_plugin_that_ran_and_found_nothing_is_not_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch)

    _run(tmp_path, context)

    assert _read_records(context) == []


def _cancel_plugin(monkeypatch: pytest.MonkeyPatch, *, canceled_plugin: str) -> None:
    """Make Volatility report a cancellation for one plugin, as tool_exec does when the operation is canceled."""
    real = volatility.run_volatility_plugin

    def _run_plugin(**kwargs: Any) -> Path:  # noqa: ANN401 -- forwards run_volatility_plugin's own keywords
        if kwargs["plugin"] == canceled_plugin:
            msg = f"E_CANCELED_DURING_TOOL_RUN: cancellation requested while vol was running ({canceled_plugin})"
            raise RuntimeError(msg)
        return real(**kwargs)

    monkeypatch.setattr(volatility, "run_volatility_plugin", _run_plugin)


def test_a_canceled_plugin_cancels_the_task_instead_of_completing_around_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [PSLIST_ROW]})
    _cancel_plugin(monkeypatch, canceled_plugin=PSSCAN_PLUGIN)

    # The other plugin finished, but a cancellation is not a partial failure to complete around.
    with pytest.raises(RuntimeError, match="E_CANCELED_DURING_TOOL_RUN"):
        _run(tmp_path, context)

    assert not any(warning.startswith("W_MEMORY_PLUGIN_FAILED") for warning in context.warnings)


def test_a_cancellation_during_the_warm_up_is_not_reported_as_missing_symbols(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [PSLIST_ROW]})
    _cancel_plugin(monkeypatch, canceled_plugin=WARMUP_PLUGIN)

    with pytest.raises(RuntimeError, match="E_CANCELED_DURING_TOOL_RUN") as raised:
        _run(tmp_path, context)

    assert "E_TOOL_MEMORY_SYMBOLS_NOT_FOUND" not in str(raised.value)


def test_a_failed_warm_up_fails_the_task_without_running_the_plugins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    calls: list[list[str]] = []
    _install_fake_volatility(monkeypatch, failing_plugins=(WARMUP_PLUGIN,), calls=calls)

    with pytest.raises(RuntimeError, match="E_TOOL_MEMORY_SYMBOLS_NOT_FOUND"):
        _run(tmp_path, context)

    assert [command[-1] for command in calls] == [WARMUP_PLUGIN]


def test_a_cancellation_during_the_linux_banner_diagnostic_is_not_reported_as_missing_symbols(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = volatility.run_volatility_plugin

    def _run_plugin(**kwargs: Any) -> Path:  # noqa: ANN401 -- forwards run_volatility_plugin's own keywords
        if kwargs["plugin"] == volatility.WARMUP_PLUGINS["linux"]:
            msg = "E_TOOL_EXEC_FAILED: no symbols"
            raise RuntimeError(msg)
        if kwargs["plugin"] == volatility.LINUX_BANNER_PLUGIN:
            msg = "E_CANCELED_DURING_TOOL_RUN: cancellation requested while vol was running"
            raise RuntimeError(msg)
        return real(**kwargs)

    monkeypatch.setattr(volatility, "run_volatility_plugin", _run_plugin)
    artifact_path = _memory_dir(tmp_path)

    # The warm-up failed on its own, so the banner is looked up; the cancellation that arrives then still wins.
    with pytest.raises(RuntimeError, match="E_CANCELED_DURING_TOOL_RUN"):
        volatility.ensure_warm_symbols(
            vol_path=_tool(tmp_path),
            inputs=resolve_memory_inputs(artifact_path, warnings=[]),
            work_dir=tmp_path / "work",
            host_os="linux",
            timeout_seconds=5,
        )


def test_the_linux_banner_is_read_from_the_typed_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    banner = "Linux version 6.8.0-45-generic (buildd@lcy02) #45-Ubuntu"

    def fake(command: list[str], stdout: IO[bytes]) -> tuple[int, None, bytes]:
        if command[-1] == volatility.WARMUP_PLUGINS["linux"]:
            return 1, None, b"no symbols"
        header = {
            "columns": [{"name": "Offset", "type": "volatility3.framework.renderers.format_hints.Hex"}, {"name": "Banner", "type": "builtins.str"}]
        }
        stdout.write((json.dumps(header) + "\n" + json.dumps({"depth": 1, "values": [4096, banner]}) + "\n").encode("utf-8"))
        return 0, None, b""

    patch_tool_launch(monkeypatch, fake)
    artifact_path = _memory_dir(tmp_path)

    with pytest.raises(RuntimeError, match="E_TOOL_MEMORY_SYMBOLS_NOT_FOUND") as raised:
        volatility.ensure_warm_symbols(
            vol_path=_tool(tmp_path),
            inputs=resolve_memory_inputs(artifact_path, warnings=[]),
            work_dir=tmp_path / "work",
            host_os="linux",
            timeout_seconds=5,
        )

    assert banner in str(raised.value)


def test_warm_up_runs_once_per_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    artifact_path = _memory_dir(tmp_path)
    calls: list[list[str]] = []
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [PSLIST_ROW]}, calls=calls)

    for capability in (PROCESSES, CONNECTIONS):
        context = _context(tmp_path, capability)
        VolatilityRunner().run(context=context, tool_path=_tool(tmp_path), artifact_path=artifact_path)

    # The symbol download must happen once, not once per capability task.
    assert [command[-1] for command in calls].count(WARMUP_PLUGIN) == 1


# ---------------------------------------------------------------------------
# the kernel's paging-file table (PGF-004, PGF-006)
# ---------------------------------------------------------------------------


def _swap_option(command: list[str]) -> list[str] | None:
    """The values after ``--single-swap-locations`` in ``command``, None when the option is absent."""
    if "--single-swap-locations" not in command:
        return None
    start = command.index("--single-swap-locations") + 1
    return command[start : command.index("-f")]


def test_the_warm_up_reads_the_table_without_swap_layers_and_the_plugins_use_its_numbers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    calls: list[list[str]] = []
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [PSLIST_ROW]}, calls=calls)
    memory_dir = _memory_dir(tmp_path, companions=("swapfile.sys",))

    VolatilityRunner().run(context=context, tool_path=_tool(tmp_path), artifact_path=memory_dir)

    plugins = [command[-1] for command in calls]
    assert plugins[:2] == [WARMUP_PLUGIN, PAGING_PLUGIN]
    # Neither warm-up plugin has a swap layer: the table is what decides the numbers.
    assert [_swap_option(command) for command in calls if command[-1] in (WARMUP_PLUGIN, PAGING_PLUGIN)] == [None, None]
    saved = context.output_dir / "_volatility" / "paging_files.PagingFiles.jsonl"
    assert saved.read_bytes() == paging_table_lines(STANDARD_TABLE)
    assert [_swap_option(command) for command in calls if command[-1] == PSLIST_PLUGIN] == [["", str(memory_dir / "swapfile.sys")]]
    assert context.warnings == []


def test_the_table_is_read_once_per_artifact_and_shared_by_the_capabilities(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    artifact_path = _memory_dir(tmp_path, companions=("pagefile.sys",))
    calls: list[list[str]] = []
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [PSLIST_ROW]}, calls=calls)

    for capability in (PROCESSES, CONNECTIONS):
        VolatilityRunner().run(context=_context(tmp_path, capability), tool_path=_tool(tmp_path), artifact_path=artifact_path)

    assert [command[-1] for command in calls].count(PAGING_PLUGIN) == 1
    assert {tuple(_swap_option(command) or ()) for command in calls if command[-1] == PSLIST_PLUGIN} == {(str(artifact_path / "pagefile.sys"),)}


def test_an_unreadable_table_does_not_fail_the_warm_up_and_the_default_order_is_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    calls: list[list[str]] = []
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [PSLIST_ROW]}, failing_plugins=(PAGING_PLUGIN,), calls=calls)
    memory_dir = _memory_dir(tmp_path, companions=("pagefile.sys", "swapfile.sys"))

    VolatilityRunner().run(context=context, tool_path=_tool(tmp_path), artifact_path=memory_dir)

    assert [warning.split(":")[0] for warning in context.warnings] == ["W_MEMORY_SWAP_TABLE_UNREADABLE"]
    assert not (context.output_dir / "_volatility" / "paging_files.PagingFiles.jsonl").exists()
    assert [_swap_option(command) for command in calls if command[-1] == PSLIST_PLUGIN] == [
        [str(memory_dir / "pagefile.sys"), str(memory_dir / "swapfile.sys")],
    ]


def test_an_output_that_is_not_the_table_is_an_unreadable_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    _install_fake_volatility(monkeypatch, outputs={PAGING_PLUGIN: b'{"columns": [{"name": "Other", "type": "builtins.str"}]}\n'})

    VolatilityRunner().run(context=context, tool_path=_tool(tmp_path), artifact_path=_memory_dir(tmp_path, companions=("pagefile.sys",)))

    assert [warning.split(":")[0] for warning in context.warnings] == ["W_MEMORY_SWAP_TABLE_UNREADABLE"]


def test_swap_files_decides_which_file_is_which_element_in_a_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path, PROCESSES)
    context.swap_files = {"D:\\pagefile.sys": "pagefile_d.sys"}
    calls: list[list[str]] = []
    table = [(0, "\\??\\C:\\pagefile.sys", 10), (1, "\\??\\D:\\pagefile.sys", 10)]
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [PSLIST_ROW]}, paging_table=table, calls=calls)
    memory_dir = _memory_dir(tmp_path, companions=("pagefile_d.sys",))

    VolatilityRunner().run(context=context, tool_path=_tool(tmp_path), artifact_path=memory_dir)

    assert [_swap_option(command) for command in calls if command[-1] == PSLIST_PLUGIN] == [["", str(memory_dir / "pagefile_d.sys")]]
    assert context.warnings == []


def test_a_linux_image_reads_no_table_and_gets_no_swap_layers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    _install_fake_volatility(monkeypatch, outputs={volatility.WARMUP_PLUGINS["linux"]: b""}, calls=calls)
    artifact_path = _memory_dir(tmp_path, companions=("pagefile.sys",))

    volatility.ensure_warm_symbols(
        vol_path=_tool(tmp_path),
        inputs=resolve_memory_inputs(artifact_path, warnings=[]),
        work_dir=tmp_path / "work",
        host_os="linux",
        timeout_seconds=5,
    )

    assert [command[-1] for command in calls] == [volatility.WARMUP_PLUGINS["linux"]]


def test_a_warm_up_recorded_before_the_table_was_read_is_done_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    artifact_path = _memory_dir(tmp_path)
    work_dir = tmp_path / "work"
    calls: list[list[str]] = []
    _install_fake_volatility(monkeypatch, calls=calls)
    inputs = resolve_memory_inputs(artifact_path, warnings=[])
    identity = volatility._image_identity(inputs.image_path, plugins=[WARMUP_PLUGIN])  # noqa: SLF001 -- the marker a previous version wrote
    work_dir.mkdir()
    (work_dir / "warmup.json").write_text(json.dumps(identity), encoding="utf-8")

    volatility.ensure_warm_symbols(vol_path=_tool(tmp_path), inputs=inputs, work_dir=work_dir, host_os="windows", timeout_seconds=5)

    assert [command[-1] for command in calls] == [WARMUP_PLUGIN, PAGING_PLUGIN]


def test_a_warm_up_whose_table_was_read_in_an_older_way_is_done_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows 7: the old plugin failed on the table, yet the warm-up was recorded as done."""
    artifact_path = _memory_dir(tmp_path)
    work_dir = tmp_path / "work"
    calls: list[list[str]] = []
    _install_fake_volatility(monkeypatch, calls=calls)
    inputs = resolve_memory_inputs(artifact_path, warnings=[])
    identity = volatility._image_identity(inputs.image_path, plugins=[WARMUP_PLUGIN, PAGING_PLUGIN])  # noqa: SLF001 -- the marker a previous version wrote
    identity["paging_table"] = volatility.PAGING_TABLE_VERSION - 1
    work_dir.mkdir()
    (work_dir / "warmup.json").write_text(json.dumps(identity), encoding="utf-8")

    volatility.ensure_warm_symbols(vol_path=_tool(tmp_path), inputs=inputs, work_dir=work_dir, host_os="windows", timeout_seconds=5)

    assert [command[-1] for command in calls] == [WARMUP_PLUGIN, PAGING_PLUGIN]
    assert volatility.read_paging_table(work_dir / volatility.PAGING_TABLE_FILE) is not None


# ---------------------------------------------------------------------------
# reading the records back / configuration
# ---------------------------------------------------------------------------


def test_records_are_readable_back_through_the_json_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The read path resolves the capability from the stored columns alone.

    A gap in the schema lookups surfaces here rather than at write time, which is why
    this exercises the export instead of only the sqlite file
    (docs/design/08-runner-contract.md).
    """
    context = _context(tmp_path, PROCESSES)
    context.export_normalized_json = True
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: [PSLIST_ROW]})

    _run(tmp_path, context)

    exported = json.loads((context.output_dir / context.capability / "normalized.json").read_text(encoding="utf-8"))
    assert len(exported) == 1
    assert exported[0]["source_plugin"] == PSLIST_PLUGIN
    # details is a JSON column: it must come back decoded, not as a string.
    assert isinstance(exported[0]["details"], dict)
    assert exported[0]["details"]["absent"]["handles"] == "Unreadable"


@pytest.mark.parametrize(
    "plugin",
    ["windows.malware.malfind.Malfind", "windows.malware.hollowprocesses.HollowProcesses", "windows.cmdscan.CmdScan", "windows.consoles.Consoles"],
)
def test_the_json_export_works_for_capabilities_whose_columns_another_capability_contains(
    plugin: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Several capabilities have identical or nested columns, so the export has to use the capability it was run for."""
    capability = next(c for c in load_catalog().capabilities if plugin in c.plugins)
    context = _context(tmp_path, capability.name)
    context.export_normalized_json = True
    _install_fake_volatility(monkeypatch)

    _run(tmp_path, context)

    assert json.loads((context.output_dir / capability.name / "normalized.json").read_text(encoding="utf-8")) == []


def test_the_plugin_workers_setting_comes_from_the_runner_entry(tmp_path: Path) -> None:
    assert VolatilityRunner.resolve_settings(_context(tmp_path, PROCESSES, plugin_workers=3)).plugin_workers == 3
    bare = _context(tmp_path, PROCESSES)
    bare.runner_config = None
    assert VolatilityRunner.resolve_settings(bare).plugin_workers == 2


def test_the_runner_rejects_an_artifact_type_other_than_memory_dir(tmp_path: Path) -> None:
    context = _context(tmp_path, PROCESSES)
    context.artifact_type = ArtifactType.EVTX_DIR

    with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
        _run(tmp_path, context)


def test_the_runner_stamps_the_class_it_is_dispatched_by_and_is_at_runner_version_six() -> None:
    assert VolatilityRunner().source_name == "atoami.runners.memory.volatility.VolatilityRunner"
    # Raised from 1 when the page file numbers began to come from the kernel's table, and again when pattern B was added,
    # and again when a time of a year below 1000 began to be written with four digits, and again for ADR-0275.
    assert VolatilityRunner.runner_version == 6


# ---------------------------------------------------------------------------
# pattern B: a row that holds two or more times keeps each as a child row (MTR-004, ADR-0082)
# ---------------------------------------------------------------------------


def test_each_time_of_a_process_row_is_a_child_row_and_a_missing_one_is_only_in_the_details(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MTR-004: a value is a child (an old date included); an absent one or a date before 1601 is not, and a row with none is a parent only."""
    context = _context(tmp_path, PROCESSES)
    rows = [
        {**PSLIST_ROW, "PID": 1, "ExitTime": "2026-08-19T02:00:00+00:00"},  # both times
        {**PSLIST_ROW, "PID": 2},  # ExitTime is NotApplicable
        {**PSLIST_ROW, "PID": 3, "ExitTime": "1600-09-29T21:30:23+00:00"},  # no FILETIME can hold this (ADR-0275)
        {**PSLIST_ROW, "PID": 5, "ExitTime": "1601-01-01T00:00:01+00:00"},  # old, but a FILETIME can hold it
        {**PSLIST_ROW, "PID": 4, "CreateTime": NOT_APPLICABLE},  # no time at all
    ]
    _install_fake_volatility(monkeypatch, rows_by_plugin={PSLIST_PLUGIN: rows})

    _run(tmp_path, context)

    with sqlite3.connect(context.output_dir / PROCESSES / "normalized.sqlite") as conn:
        parents = [row[0] for row in conn.execute("SELECT pid FROM mem_rows ORDER BY row_index")]
        columns = {row[1] for row in conn.execute("PRAGMA table_info(mem_rows)")}
        kinds = {
            pid: sorted(
                kind
                for (kind,) in conn.execute("SELECT r.time_kind FROM records AS r JOIN mem_rows AS p ON p.id = r.mem_row_id WHERE p.pid = ?", (pid,))
            )
            for pid in parents
        }
        old_exit = conn.execute(
            "SELECT r.timestamp, r.timestamp_unix_ms FROM records AS r JOIN mem_rows AS p ON p.id = r.mem_row_id WHERE p.pid = 5 AND r.time_kind = 'exit_time'"
        ).fetchone()
        details = dict(conn.execute("SELECT pid, details FROM mem_rows"))
        actions = conn.execute("SELECT DISTINCT action FROM records").fetchall()
    assert parents == [1, 2, 3, 5, 4]
    assert kinds == {1: ["create_time", "exit_time"], 2: ["create_time"], 3: ["create_time"], 4: [], 5: ["create_time", "exit_time"]}
    assert old_exit == ("1601-01-01T00:00:01.000000Z", -11644473599000)
    assert json.loads(details[3])["absent"]["exit_time"] == "Unparsable"
    # The value the plugin returned stays in the raw output.
    assert any("1600-09-29T21:30:23+00:00" in path.read_text("utf-8") for path in context.output_dir.rglob("*.jsonl"))
    assert json.loads(details[2])["absent"]["exit_time"] == "NotApplicable"
    assert json.loads(details[4])["absent"] == {"handles": "Unreadable", "create_time": "NotApplicable", "exit_time": "NotApplicable"}
    assert actions == [(None,)]
    assert {"create_time", "exit_time", "create_time_unix_ms", "exit_time_unix_ms"}.isdisjoint(columns)
