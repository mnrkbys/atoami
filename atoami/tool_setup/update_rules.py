# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``setup-tools update-rules``: refresh only the rule data of already-installed tools (ADR-0132, ADR-0225).

Unlike ``install``/``update``, this never downloads, verifies or replaces an executable, and never
reads the setup lock. YARA Forge has no command of its own: its latest release is placed beside the recorded one
(``handlers.yara_forge``). For the other two it finds the already-installed executable through ``config/tools.yaml`` and runs
the same upstream commands ``install``/``update`` already run once when they first place that
executable (``HayabusaSetupHandler._run_update_rules``, ``EZToolsSetupHandler._sync_recmd``). Failure
safety follows the self-managed-root pattern (``_publish.recoverable_in_place``), narrowed to the one
directory each tool's rule data lives in: ``rules/`` for Hayabusa, ``BatchExamples/`` for RECmd. Neither
tool's other files, nor ``config/recmd_batches/`` (a repository-tracked, separately-maintained set this
command never touches), are read or written.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from atoami.config import load_tool_path
from atoami.runners.evtx.hayabusa import read_rules_commit
from atoami.runners.tool_exec import DOTNET_TOOL_KEY, is_dotnet_assembly
from atoami.tool_setup._publish import recoverable_in_place
from atoami.tool_setup.base import ToolName, emit_setup_log, emit_setup_warning
from atoami.tool_setup.handlers.eztools import EZToolsSetupHandler, _require_icu
from atoami.tool_setup.handlers.hayabusa import HayabusaSetupHandler
from atoami.tool_setup.handlers.yara_forge import is_release, place_latest_release, recorded_directory

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.tool_setup.settings import SetupToolsSettings

#: The only ``ToolName`` values that have rule data `setup-tools update-rules` can refresh
#: (docs/design/11-entrypoints.md「`setup-tools update-rules`」, ADR-0132, ADR-0225). Fixed execution order for `--all`.
RULES_UPDATABLE_TOOLS: tuple[ToolName, ...] = ("hayabusa", "eztools", "yara_forge")

_STEP_SUMMARIES = {
    "hayabusa": "Run the installed Hayabusa executable's own `update-rules` to refresh `rules/`.",
    "eztools": "Run the installed RECmd's `--sync` to refresh `BatchExamples/`.",
    "yara_forge": "Place the latest YARA Forge release beside the installed one and keep those two.",
}


def _require_installed(tools_config_path: Path, tool_key: str, *, tool: ToolName) -> Path:
    """The recorded path for ``tool_key``, failing with ``E_SETUP_TOOL_NOT_INSTALLED`` if absent or gone.

    ``load_tool_path`` only checks the key is recorded as a non-empty string; a path recorded but no
    longer present on disk is exactly as unusable here as no record at all, so both read as the same
    failure (docs/design/11-entrypoints.md「`setup-tools update-rules`」). ``load_tool_path`` itself
    raises ``TypeError`` when ``tools:`` is missing or empty and ``ValueError`` when it exists but lacks
    this one key, both carrying exactly the ``missing_error`` string passed in; both are normalized to
    one ``ValueError`` here. A config file that cannot be parsed at all, or whose root is not a mapping,
    raises its own ``E_CONFIG_FILE_INVALID`` through the same two exception types with a different
    message -- that is a different failure (the file itself is broken, not merely silent about this
    tool) and must reach the caller unchanged, not be reported as "not installed" (reviewer finding).
    """
    missing = f"E_SETUP_TOOL_NOT_INSTALLED: config.tools.{tool_key} is not recorded; run `setup-tools install --tool {tool}` first"
    try:
        path = load_tool_path(tools_config_path, tool_key, missing_error=missing)
    except (TypeError, ValueError) as exc:
        if str(exc) != missing:
            raise  # a config-parsing failure (E_CONFIG_FILE_INVALID, a missing file, ...), not "not installed"
        raise ValueError(missing) from exc
    if not path.is_file():
        msg = f"E_SETUP_TOOL_NOT_INSTALLED: config.tools.{tool_key} names {path}, which does not exist; run `setup-tools install --tool {tool}` first"
        raise ValueError(msg)
    return path


def _require_forge_directory(tools_config_path: Path) -> Path:
    """The recorded release directory, which has to be one ``setup-tools`` made: ``.../yara_forge/<tag>``.

    The new release goes beside it and older ones are removed there, so a directory placed any other way is not taken.
    """
    advice = "run `setup-tools install --tool yara_forge` first"
    directory = recorded_directory(tools_config_path)
    if directory is None:
        msg = f"E_SETUP_TOOL_NOT_INSTALLED: config.tools.yara_forge is not recorded; {advice}"
        raise ValueError(msg)
    if not directory.is_dir():
        msg = f"E_SETUP_TOOL_NOT_INSTALLED: config.tools.yara_forge names {directory}, which is not a directory; {advice}"
        raise ValueError(msg)
    if directory.parent.name != "yara_forge" or not is_release(directory):
        msg = f"E_SETUP_TOOL_NOT_INSTALLED: config.tools.yara_forge names {directory}, which is not a yara_forge/<tag> directory; {advice}"
        raise ValueError(msg)
    return directory


def _require_recmd_paths(tools_config_path: Path) -> tuple[Path, Path | None]:
    """The recorded RECmd path, and the recorded `dotnet` path when RECmd is a `.dll` (``None`` otherwise).

    Validates only that both are recorded and present on disk; never checks ICU (that is an execution
    precondition, not a planning one -- see :func:`_require_icu_and_sync_command`, reviewer finding).
    """
    recmd_path = _require_installed(tools_config_path, "recmd", tool="eztools")
    if not is_dotnet_assembly(recmd_path):
        return recmd_path, None
    return recmd_path, _require_installed(tools_config_path, DOTNET_TOOL_KEY, tool="eztools")


def _require_icu_and_sync_command(recmd_path: Path, dotnet_path: Path | None) -> tuple[list[str], bool]:
    """The `--sync` command line, through `dotnet_path` on Linux (same split `install`/`update` make).

    Checks ICU only here, on the execution path: a dry-run never reaches this, so a host lacking
    `libicuuc` can still preview `update-rules` the same way `install`/`update`'s own planner does not
    require it before planning (reviewer finding).
    """
    if dotnet_path is None:
        return [str(recmd_path), "--sync"], False
    _require_icu()
    return [str(dotnet_path), str(recmd_path), "--sync"], True


def _check_installed(tool: ToolName, tools_config_path: Path) -> None:
    """Raise `E_SETUP_TOOL_NOT_INSTALLED` for `tool` if `update-rules` could not find it, without running anything."""
    if tool == "hayabusa":
        _require_installed(tools_config_path, "hayabusa", tool="hayabusa")
    elif tool == "yara_forge":
        _require_forge_directory(tools_config_path)
    else:
        _require_recmd_paths(tools_config_path)


def plan_update_rules(tools: list[ToolName], *, tools_config_path: Path) -> list[dict[str, object]]:
    """``--dry-run`` steps: validated the same way `execute_update_rules` validates, but nothing is run.

    A missing `tools.*` record fails here exactly as it does for an actual run
    (docs/design/11-entrypoints.md「`setup-tools update-rules`」: "記録が欠けていれば、適用時と同じ
    `E_SETUP_TOOL_NOT_INSTALLED`で止まる"). Everything else about `update-rules`'s own effect
    (`rules_commit_after`) is a result of actually running it, so `summary` cannot report it.
    """
    steps: list[dict[str, object]] = []
    for tool in tools:
        _check_installed(tool, tools_config_path)
        steps.append({"tool": tool, "action": "update-rules", "summary": _STEP_SUMMARIES[tool]})
    return steps


def _update_hayabusa_rules(tools_config_path: Path) -> dict[str, object]:
    executable = _require_installed(tools_config_path, "hayabusa", tool="hayabusa")
    rules_dir = executable.parent / "rules"
    emit_setup_log("hayabusa", "update-rules: starting")
    before = read_rules_commit(rules_dir)
    if before is None:
        emit_setup_warning("hayabusa", "could not read the commit in rules/ before update-rules; rules_commit_before is not recorded")
    with recoverable_in_place(rules_dir) as publication:
        HayabusaSetupHandler._run_update_rules(executable)  # noqa: SLF001 -- the same upstream-command caller install/update already use
        publication.commit = lambda: None
    after = read_rules_commit(rules_dir)
    if after is None:
        emit_setup_warning("hayabusa", "could not read the commit update-rules installed; rules_commit_after is not recorded")
    emit_setup_log("hayabusa", "update-rules: complete")
    parts = []
    if before is not None:
        parts.append(f"rules_commit_before={before}")
    if after is not None:
        parts.append(f"rules_commit_after={after}")
    return {
        "tool": "hayabusa",
        "action": "update-rules",
        "status": "success",
        "installed_path": executable.as_posix(),
        "details": ";".join(parts),
    }


def _update_eztools_batches(tools_config_path: Path) -> dict[str, object]:
    recmd_path, dotnet_path = _require_recmd_paths(tools_config_path)
    sync_command, linux = _require_icu_and_sync_command(recmd_path, dotnet_path)
    batch_examples = recmd_path.parent / "BatchExamples"
    emit_setup_log("eztools", "update-rules: starting")
    with recoverable_in_place(batch_examples) as publication:
        EZToolsSetupHandler._sync_recmd(  # noqa: SLF001 -- the same upstream-command caller install/update already use
            sync_command,
            runtimeconfig=recmd_path.with_name("RECmd.runtimeconfig.json"),
            linux=linux,
            dotnet_version=None,  # update-rules never fetches a runtime, so it has no version to name in the advice text
        )
        publication.commit = lambda: None
    emit_setup_log("eztools", "update-rules: complete")
    return {
        "tool": "eztools",
        "action": "update-rules",
        "status": "success",
        "installed_path": recmd_path.as_posix(),
        "details": "",
    }


def _update_yara_forge_rules(tools_config_path: Path, settings: SetupToolsSettings) -> dict[str, object]:
    directory = _require_forge_directory(tools_config_path)
    emit_setup_log("yara_forge", "update-rules: starting")
    placed = place_latest_release(
        release_url=settings.yara_forge.release_url,
        root=directory.parent,
        config_path=tools_config_path,
        action="update-rules",
    )
    emit_setup_log("yara_forge", "update-rules: complete")
    return {
        "tool": "yara_forge",
        "action": "update-rules",
        "status": "success",
        "installed_path": placed.directory.as_posix(),
        "details": placed.details,
    }


def execute_update_rules(tools: list[ToolName], *, tools_config_path: Path, settings: SetupToolsSettings) -> list[dict[str, object]]:
    """Run `update-rules` for each tool in turn, stopping at the first failure (docs/design/11-entrypoints.md「部分失敗」)."""
    results: list[dict[str, object]] = []
    for tool in tools:
        if tool == "hayabusa":
            results.append(_update_hayabusa_rules(tools_config_path))
        elif tool == "eztools":
            results.append(_update_eztools_batches(tools_config_path))
        else:
            results.append(_update_yara_forge_rules(tools_config_path, settings))
    return results


def validate_tool_names(selected: list[str] | None, *, update_all: bool) -> list[ToolName]:
    """Resolve `--tool`/`--all` for `update-rules`: exactly the rule-bearing tools, never any other.

    A name outside ``RULES_UPDATABLE_TOOLS`` -- including a perfectly valid ``ToolName`` this command
    simply does not apply to, such as ``volatility3`` -- is ``E_INPUT_INVALID``, the same code the
    general `--tool`/`--all` rule already uses for a name a subcommand does not support
    (docs/design/11-entrypoints.md「`setup-tools`仕様」).
    """
    if update_all and selected:
        msg = "E_INPUT_INVALID: --tool and --all are mutually exclusive"
        raise ValueError(msg)
    if update_all:
        return list(RULES_UPDATABLE_TOOLS)
    if not selected:
        msg = "E_INPUT_INVALID: either --tool or --all is required"
        raise ValueError(msg)
    unknown = sorted(set(selected) - set(RULES_UPDATABLE_TOOLS))
    if unknown:
        msg = f"E_INPUT_INVALID: unknown tool(s): {', '.join(unknown)}; supported: {', '.join(RULES_UPDATABLE_TOOLS)}"
        raise ValueError(msg)
    return selected  # type: ignore[return-value]
