# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The one runner behind every memory capability (``vol_*``), driving Volatility 3.

A capability is a set of plugins and their columns, and both come from the plugin catalog
(docs/design/10-normalized-schema.md 10.1), so this runner holds no per-capability code. One task runs all the
plugins of its capability, because the scheduler serializes every runner assigned to the same capability:
splitting the plugins across runners would remove all parallelism (docs/design/08-runner-contract.md).

Volatility is always started directly (``-f <image> <plugin>``). Reusing a saved
configuration (``--save-config`` / ``-c``) is deliberately avoided: with swap layers
in the configuration the pool-scanning plugins abort with ``Scan Failure:
'swap_layers0'`` and return zero rows without failing, which is the one outcome a
forensic pipeline must never produce.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from atoami.config import VolatilityOptions
from atoami.runners import file_lock
from atoami.runners.base import BaseRunner, ChildTableRunner, RunnerSkipped
from atoami.runners.common import iter_json_objects_from_file
from atoami.runners.memory.catalog.model import load_catalog
from atoami.runners.memory.convert import convert_rows
from atoami.runners.memory.inputs import MemoryInputs, PagingFile, place_swap_files, resolve_memory_inputs
from atoami.runners.memory.unsupported import unsupported_reason
from atoami.runners.schema import CHILD_TABLE_SPECS
from atoami.runners.tool_exec import require_tool, run_tool_to_file
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterable, Iterator, Mapping

    from atoami.runners.base import RunContext
    from atoami.runners.memory.catalog.model import MemoryCapability

#: Artifact-scoped directory holding the shared warm-up state (docs/design/09-result-store.md).
WORK_DIR_NAME = "_volatility"

#: The marker recording the image and plugin set the warm-up ran against, beside it in ``WORK_DIR_NAME``.
WARMUP_FILE = "warmup.json"

#: The directory holding the ``typedjsonl`` renderer and the paging-file plugin, passed to Volatility with ``-p``.
PLUGIN_DIR = Path(__file__).parent / "volatility_plugins"

#: Cheapest plugin per OS that still requires the kernel module, so running it
#: resolves symbols and proves the image is analysable.
WARMUP_PLUGINS = MappingProxyType({"windows": "windows.info.Info", "linux": "linux.boottime.Boottime"})

#: Diagnostic used only after a Linux warm-up failure: Linux ISFs are not downloaded
#: automatically, and the banner tells the examiner which one to supply. It scans the
#: whole physical layer, so it never runs on the success path.
LINUX_BANNER_PLUGIN = "banners.Banners"

#: Reads the kernel's paging-file table of a Windows image (docs/design/08-runner-contract.md「ページファイルの表」).
PAGING_FILES_PLUGIN = "paging_files.PagingFiles"

#: Bumped whenever the plugin reads the table in another way; the warm-up marker records it, so a warm-up that
#: failed to read the table the old way (Windows 7 before version 2) is done again instead of reused.
PAGING_TABLE_VERSION = 2

W_PLUGIN_FAILED = "W_MEMORY_PLUGIN_FAILED"
W_PLUGIN_UNSUPPORTED = "W_MEMORY_PLUGIN_UNSUPPORTED"
E_PLUGIN_UNSUPPORTED = "E_TOOL_PLUGIN_UNSUPPORTED"
# Both E_CANCELED_DURING_TOOL_RUN and E_CANCELED_BY_USER; a cancellation ends the task
# (docs/design/07 "部分出力の扱い"), so it is never folded into a plugin failure or a symbol error.
_CANCELED_PREFIX = "E_CANCELED_"

#: The saved table, next to the other warm-up output.
PAGING_TABLE_FILE = f"{PAGING_FILES_PLUGIN}.jsonl"

_TOOL_NAME = "volatility3"


@dataclass(frozen=True, slots=True)
class VolatilitySettings:
    """The ``volatility`` block of the ``config.yaml`` runner entry."""

    #: Defaults live on config.VolatilityOptions; every construction supplies both.
    plugin_workers: int
    timeout_seconds: float


@dataclass(slots=True)
class PluginOutputs:
    """Where each plugin's raw output is, plus the plugins that did not produce any.

    The rows stay in the raw files and are read one at a time when asked for, so a plugin with hundreds of
    thousands of rows is never held whole (docs/design/08-runner-contract.md「ツール出力の逐次処理とメモリ」).
    """

    paths: dict[str, Path] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)
    #: Plugins Volatility does not support for the image, with the line that says why (not failures).
    unsupported: dict[str, str] = field(default_factory=dict)

    def lines_for(self, plugin: str) -> Iterator[dict[str, Any]]:
        """The plugin's output lines (the column declaration first), read one at a time."""
        path = self.paths.get(plugin)
        return iter(()) if path is None else iter_json_objects_from_file(path)


class VolatilityRunner(ChildTableRunner):
    """Runner producing every memory capability from the plugin catalog.

    A capability whose rows hold two or more times is pattern B and is written as parent and child tables; the others are flat
    ``records``. Which one is decided by whether ``CHILD_TABLE_SPECS`` declares the capability, and that declaration follows from
    the catalog's column types (docs/design/10-normalized-schema.md 10.1, ADR-0082).
    """

    tool_version_args = ("-h",)
    supported_artifact_types = (ArtifactType.MEMORY_DIR,)

    #: Raised with any change to the conversion rules or the catalog (docs/design/08-runner-contract.md).
    #: Version 2: the page-file numbers come from the kernel's table.
    #: Version 4: a capability whose rows hold two or more times keeps them as child rows (ADR-0082).
    #: Version 5: a time of a year below 1000 is written with four digits.
    runner_version = 5

    def _merge_records(self, *, normalized_db_path: Path, incoming: Iterable[dict[str, Any]], context: RunContext) -> None:
        """Merge into the parent/child tables of a pattern-B capability, into flat ``records`` for the rest."""
        writer = ChildTableRunner if context.capability in CHILD_TABLE_SPECS else BaseRunner
        writer._merge_records(self, normalized_db_path=normalized_db_path, incoming=incoming, context=context)  # noqa: SLF001

    @classmethod
    def _iter_records_for_export(cls, cursor: sqlite3.Cursor, capability: str | None) -> Iterator[dict[str, object]]:
        reader = ChildTableRunner if capability in CHILD_TABLE_SPECS else BaseRunner
        return reader._iter_records_for_export.__func__(cls, cursor, capability)  # type: ignore[attr-defined]  # noqa: SLF001

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        require_tool(tool_path, _TOOL_NAME)
        capability = load_catalog().capability(context.capability)
        settings = self.resolve_settings(context)
        inputs = resolve_memory_inputs(artifact_path, swap_files=context.swap_files, warnings=context.warnings)

        work_dir = context.output_dir / WORK_DIR_NAME
        ensure_warm_symbols(
            vol_path=tool_path,
            inputs=inputs,
            work_dir=work_dir,
            host_os=capability.os,
            timeout_seconds=settings.timeout_seconds,
        )
        if capability.os == "windows":
            inputs = place_swap_files(
                inputs,
                table=read_paging_table(work_dir / PAGING_TABLE_FILE),
                swap_files=context.swap_files,
                warnings=context.warnings,
            )

        outputs = self._run_plugins(context=context, vol_path=tool_path, inputs=inputs, settings=settings, capability=capability)
        return self._merge_and_export(context=context, incoming=self._build_records(context=context, capability=capability, outputs=outputs))

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------

    @staticmethod
    def resolve_settings(context: RunContext) -> VolatilitySettings:
        """Read the ``volatility`` block of the runner entry; the plugins come from the catalog, not from here."""
        runner_config = context.runner_config
        options = (runner_config.volatility if runner_config is not None else None) or VolatilityOptions()
        return VolatilitySettings(plugin_workers=options.plugin_workers, timeout_seconds=options.timeout_seconds)

    # ------------------------------------------------------------------
    # Plugin execution
    # ------------------------------------------------------------------

    def _run_plugins(
        self,
        *,
        context: RunContext,
        vol_path: Path,
        inputs: MemoryInputs,
        settings: VolatilitySettings,
        capability: MemoryCapability,
    ) -> PluginOutputs:
        raw_dir = self.raw_dir(context, "volatility")
        declared = load_catalog().declared_columns
        outputs = PluginOutputs()

        with ThreadPoolExecutor(max_workers=settings.plugin_workers) as pool:
            futures = {
                pool.submit(
                    self._run_and_check,
                    context=context,
                    capability=capability,
                    plugin=plugin,
                    run=partial(
                        run_volatility_plugin,
                        vol_path=vol_path,
                        inputs=inputs,
                        plugin=plugin,
                        output_path=raw_dir / f"{plugin}.jsonl",
                        timeout_seconds=settings.timeout_seconds,
                    ),
                    declared=declared,
                ): plugin
                for plugin in capability.plugins
            }
            for future, plugin in futures.items():
                try:
                    outputs.paths[plugin] = future.result()
                except Exception as exc:
                    # One plugin's failure must not lose the others, but a cancellation is not a failure.
                    if str(exc).startswith(_CANCELED_PREFIX):
                        raise
                    detail = str(exc)
                    # Phase A has read the image by now, so a Windows image is one windows.info.Info succeeded on.
                    reason = unsupported_reason(detail, kernel_known=capability.os == "windows")
                    if reason is None:
                        outputs.failures[plugin] = detail
                    else:
                        outputs.unsupported[plugin] = reason

        self._record_plugin_failures(context=context, capability=capability, outputs=outputs)
        return outputs

    def _run_and_check(
        self,
        *,
        context: RunContext,
        capability: MemoryCapability,
        plugin: str,
        run: Callable[[], Path],
        declared: Mapping[str, Any],
    ) -> Path:
        """Run one plugin, then convert its whole output once and keep nothing.

        A plugin that cannot convert therefore stores no row: its header is compared with the catalog before
        the first row is stored (8章「見出し行の照合」), and a value that does not fit its declared type is found
        now rather than part-way through the merge.
        """
        output_path = run()
        lines = iter_json_objects_from_file(output_path)
        for _ in self._convert(context=context, capability=capability, plugin=plugin, lines=lines, declared=declared):
            pass
        return output_path

    def _convert(
        self,
        *,
        context: RunContext,
        capability: MemoryCapability,
        plugin: str,
        lines: Iterable[dict[str, Any]],
        declared: Mapping[str, Any],
    ) -> Iterator[dict[str, Any]]:
        return convert_rows(
            plugin=plugin,
            lines=lines,
            capability=capability,
            declared=declared[plugin],
            provenance={"_source": self.source_name, "_artifact_id": context.artifact_id, "_host_id": context.host_id},
        )

    @staticmethod
    def _record_plugin_failures(
        *,
        context: RunContext,
        capability: MemoryCapability,
        outputs: PluginOutputs,
    ) -> None:
        """Warn about partial failures; skip when every plugin is unsupported, fail when the rest all failed."""
        if outputs.unsupported and len(outputs.unsupported) == len(capability.plugins):
            reasons = "; ".join(f"{plugin}: {reason}" for plugin, reason in outputs.unsupported.items())
            msg = f"{E_PLUGIN_UNSUPPORTED}: Volatility does not support the plugins of capability={context.capability} for this image: {reasons}"
            raise RunnerSkipped(msg)

        if outputs.failures and len(outputs.failures) + len(outputs.unsupported) == len(capability.plugins):
            # No plugin can produce a row, so completing with zero records would be
            # indistinguishable from "the image held nothing".  The first failure keeps
            # its own error code (E_TOOL_TIMEOUT and E_TOOL_EXEC_FAILED differ to the
            # person reading status.json).
            first = outputs.failures[next(plugin for plugin in capability.plugins if plugin in outputs.failures)]
            msg = f"{first} (every plugin failed for capability={context.capability})"
            raise RuntimeError(msg)

        context.warnings.extend(f"{W_PLUGIN_UNSUPPORTED}: {plugin}: {reason}" for plugin, reason in sorted(outputs.unsupported.items()))
        for plugin, detail in sorted(outputs.failures.items()):
            context.warnings.append(f"{W_PLUGIN_FAILED}: {plugin}: {detail}")

    # ------------------------------------------------------------------
    # Normalization
    # ------------------------------------------------------------------

    def _build_records(self, *, context: RunContext, capability: MemoryCapability, outputs: PluginOutputs) -> Iterator[dict[str, Any]]:
        """Records of every plugin that produced output, plugin after plugin in catalog order, one row at a time."""
        declared = load_catalog().declared_columns
        for plugin in capability.plugins:
            if plugin in outputs.paths:
                yield from self._convert(context=context, capability=capability, plugin=plugin, lines=outputs.lines_for(plugin), declared=declared)


def run_volatility_plugin(*, vol_path: Path, inputs: MemoryInputs, plugin: str, output_path: Path, timeout_seconds: float) -> Path:
    """Run one plugin and return the path of its raw output, which stays in the file until the records are built."""
    run_tool_to_file(
        build_volatility_command(vol_path=vol_path, inputs=inputs, plugin=plugin),
        tool_name=f"{_TOOL_NAME} {plugin}",
        stdout_path=output_path,
        timeout_seconds=timeout_seconds,
    )
    return output_path


def build_volatility_command(*, vol_path: Path, inputs: MemoryInputs, plugin: str, output_dir: Path | None = None, verbosity: int = 0) -> list[str]:
    """Build the argv for one plugin run; ``output_dir`` is where a plugin that writes files puts them (``-o``).

    ``verbosity`` is how many times ``-v`` is given (none by default). A dump plugin that cannot write a target says why only at the debug
    level (``-vv``), and ``windows.dumpfiles`` for an address it cannot read only at its own detail level (06章「書き出せなかった対象」).

    ``--single-swap-locations`` takes a variable number of values, so another option
    has to follow it -- ``-f`` here. Putting the plugin name directly after it makes
    argparse swallow the plugin as a swap file and the run aborts. Its positions are the
    page-file numbers (docs/design/08-runner-contract.md「起動オプション」).
    """
    command = [str(vol_path), "-q", "-p", str(PLUGIN_DIR), "-r", "typedjsonl"]
    if verbosity:
        command.append("-" + "v" * verbosity)
    if output_dir is not None:
        command.extend(["-o", str(output_dir)])
    if any(path is not None for path in inputs.swap_paths):
        command.append("--single-swap-locations")
        # An empty string keeps the number of a page file that was not collected without giving it a layer.
        command.extend("" if path is None else str(path) for path in inputs.swap_paths)
    command.extend(["-f", str(inputs.image_path), plugin])
    return command


@dataclass(frozen=True, slots=True)
class _WarmupJob:
    """Everything the warm-up needs, kept together so it can be passed around."""

    vol_path: Path
    inputs: MemoryInputs
    work_dir: Path
    host_os: str
    timeout_seconds: float


def ensure_warm_symbols(
    *,
    vol_path: Path,
    inputs: MemoryInputs,
    work_dir: Path,
    host_os: str,
    timeout_seconds: float,
) -> None:
    """Run the warm-up plugin once per artifact, serialized across capability tasks.

    Volatility downloads symbols on first use and caches them with non-atomic writes,
    so the capability tasks of one artifact -- which the scheduler runs in parallel --
    must not race each other through a cold cache
    (docs/design/08-runner-contract.md "MEMORY_DIRの処理方針").
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    job = _WarmupJob(
        vol_path=vol_path,
        inputs=inputs,
        work_dir=work_dir,
        host_os=host_os,
        timeout_seconds=timeout_seconds,
    )
    marker_path = work_dir / WARMUP_FILE
    identity = _image_identity(inputs.image_path, plugins=_warm_up_plugins(host_os))

    if _warmup_is_current(marker_path, identity):
        return
    # An OS lock: a task that is killed while it holds it lets go with its process, so no later task waits on it. The
    # holder's wait is bounded by the timeout of each warm-up plugin.
    with file_lock.exclusive(work_dir / "warmup.lock"):
        if _warmup_is_current(marker_path, identity):
            return
        _warm_up(job)
        marker_path.write_text(json.dumps(identity, ensure_ascii=False), encoding="utf-8")


def _warm_up_plugins(host_os: str) -> list[str]:
    """The plugins the warm-up runs, in order; the marker records them so an older warm-up that ran fewer is redone."""
    plugin = WARMUP_PLUGINS.get(host_os)
    if plugin is None:
        msg = f"E_INPUT_UNSUPPORTED_TYPE: memory analysis is not supported for host os={host_os}"
        raise ValueError(msg)
    return [plugin, PAGING_FILES_PLUGIN] if host_os == "windows" else [plugin]


def _warm_up(job: _WarmupJob) -> None:
    plugin = _warm_up_plugins(job.host_os)[0]

    try:
        run_volatility_plugin(
            vol_path=job.vol_path,
            inputs=job.inputs,
            plugin=plugin,
            output_path=job.work_dir / f"{plugin}.jsonl",
            timeout_seconds=job.timeout_seconds,
        )
    except RuntimeError as exc:
        if str(exc).startswith(_CANCELED_PREFIX):
            raise
        raise _symbols_error(job, detail=str(exc)) from exc

    if job.host_os == "windows":
        _read_paging_table(job)


def _read_paging_table(job: _WarmupJob) -> None:
    """Save the kernel's paging-file table, or leave no file when it cannot be read.

    Failing here is not a failed warm-up: the table is absent on Windows 8.1 and earlier, and the
    runner then falls back to the default page file order.
    """
    output_path = job.work_dir / PAGING_TABLE_FILE
    output_path.unlink(missing_ok=True)
    try:
        run_volatility_plugin(
            vol_path=job.vol_path,
            inputs=job.inputs,
            plugin=PAGING_FILES_PLUGIN,
            output_path=output_path,
            timeout_seconds=job.timeout_seconds,
        )
    except RuntimeError as exc:
        if str(exc).startswith(_CANCELED_PREFIX):
            raise
        output_path.unlink(missing_ok=True)


def read_paging_table(path: Path) -> list[PagingFile] | None:
    """The saved paging-file table, or None when it is absent or not what the plugin prints."""
    try:
        lines = iter_json_objects_from_file(path)
        names = [column.get("name") for column in (next(lines, None) or {}).get("columns", [])]
        if names != ["Number", "Name", "Size"]:
            return None
        table = []
        for line in lines:
            number, name, size = line["values"]
            if not (isinstance(number, int) and isinstance(name, str) and isinstance(size, int)):
                return None
            table.append(PagingFile(number=number, name=name, size=size))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return table


def _symbols_error(job: _WarmupJob, *, detail: str) -> RuntimeError:
    """Turn a warm-up failure into an actionable error.

    Linux ISFs are not downloaded automatically, so the message has to name the
    kernel banner the examiner must find symbols for; without it there is nothing
    to act on.
    """
    if job.host_os != "linux":
        return RuntimeError(f"E_TOOL_MEMORY_SYMBOLS_NOT_FOUND: {detail}")

    banner = _detect_linux_banner(job)
    suffix = f"; detected kernel banner: {banner}" if banner else "; no kernel banner could be detected"
    return RuntimeError(f"E_TOOL_MEMORY_SYMBOLS_NOT_FOUND: {detail}{suffix}")


def _detect_linux_banner(job: _WarmupJob) -> str | None:
    try:
        output_path = run_volatility_plugin(
            vol_path=job.vol_path,
            inputs=job.inputs,
            plugin=LINUX_BANNER_PLUGIN,
            output_path=job.work_dir / f"{LINUX_BANNER_PLUGIN}.jsonl",
            timeout_seconds=job.timeout_seconds,
        )
        lines = iter_json_objects_from_file(output_path)
        names = [column.get("name") for column in (next(lines, None) or {}).get("columns", [])]
        if "Banner" not in names:
            return None
        position = names.index("Banner")
        for line in lines:
            banner = (line.get("values") or [])[position]
            if isinstance(banner, str) and banner:
                return banner
    except (RuntimeError, OSError) as exc:
        if str(exc).startswith(_CANCELED_PREFIX):
            raise
        return None
    return None


def _image_identity(image_path: Path, *, plugins: list[str]) -> dict[str, Any]:
    """Identify the analysed image and the warm-up that read it, so a replaced artifact re-runs the warm-up."""
    stat_result = image_path.stat()
    return {
        "image": str(image_path),
        "size": stat_result.st_size,
        "mtime_ns": stat_result.st_mtime_ns,
        "plugins": plugins,
        "paging_table": PAGING_TABLE_VERSION,
    }


def _warmup_is_current(marker_path: Path, identity: Mapping[str, Any]) -> bool:
    try:
        stored = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return stored == dict(identity)


def resolve_job_inputs(*, root: Path, swap_files: Mapping[str, str] | None, output_dir: Path, warnings: list[str]) -> MemoryInputs:
    """The image and the page files in their page-file order, as an ad-hoc job hands them to Volatility.

    The order comes from the kernel's paging-file table the analysis saved under ``output_dir``, never from the copy the
    analysis reads from (docs/design/09-result-store.md「_volatility/」). Acceptance and the worker both call this, so that
    what acceptance judged -- the length of the command line, above all -- is the command the worker builds.
    """
    inputs = resolve_memory_inputs(root, swap_files=swap_files, warnings=warnings)
    table = read_paging_table(output_dir / WORK_DIR_NAME / PAGING_TABLE_FILE)
    return place_swap_files(inputs, table=table, swap_files=swap_files, warnings=warnings)


def warmup_is_current(*, output_dir: Path, inputs: MemoryInputs, host_os: str) -> bool:
    """Whether the artifact's warm-up marker still names this image and this OS's warm-up plugin set.

    ``start_adhoc_analysis``'s acceptance (docs/mcp/06-evidence-access.md「受理の条件」) judges by the very rule
    ``ensure_warm_symbols`` keeps, so a job is accepted exactly when an analysis run would consider the warm-up
    current and skip it. ``output_dir`` is the artifact's runner output directory, where ``WORK_DIR_NAME`` sits.
    """
    identity = _image_identity(inputs.image_path, plugins=_warm_up_plugins(host_os))
    return _warmup_is_current(output_dir / WORK_DIR_NAME / WARMUP_FILE, identity)
