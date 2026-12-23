# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from atoami.cli._parser import _build_parser
from atoami.config import (
    DEFAULT_RECMD_BATCH,
    current_platform,
    load_mcp_config,
    load_runtime_config,
    load_tool_path,
    parse_max_workers,
    recmd_map_categories,
    save_tool_path,
    save_tool_paths,
    validate_category_tags,
    validate_runner_classes,
)
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE
from atoami.vocabulary import Capability, HostOS

_CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"


def load_capability_mapping_config(config_path):
    """Capability mapping is one section of the runtime config."""
    return load_runtime_config(config_path)


def load_export_normalized_json(config_path):
    return load_runtime_config(config_path).export_normalized_json


def load_max_workers(config_path):
    return load_runtime_config(config_path).max_workers


def _load_runtime_config() -> dict[str, object]:
    loaded = yaml.safe_load((_CONFIG_DIR / "config.yaml").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _write_recmd_config(
    config_path: Path,
    *,
    maps: list[str],
    include_categories: list[str],
) -> None:
    """Write a minimal config.yaml whose registry_entries runner carries a recmd block."""
    config_path.write_text(
        yaml.safe_dump(
            {
                "capabilities": {
                    "registry_entries": {
                        "artifact_types": ["registry_hive"],
                        "runners": [
                            {
                                "class": "atoami.runners.registry.recmd.RECmdRunner",
                                "os": ["windows"],
                                "enabled": True,
                                "recmd": {
                                    "batches": ["DFIRBatch.reb"],
                                    "include_categories": include_categories,
                                    "maps": [{"name": category.title(), "category": category} for category in maps],
                                },
                            },
                        ],
                    },
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )


def test_load_capability_mapping_config_raises_when_file_missing(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="E_CONFIG_FILE_NOT_FOUND"):
        load_capability_mapping_config(tmp_path / "missing-config.yaml")


def test_load_export_normalized_json_raises_when_file_missing(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="E_CONFIG_FILE_NOT_FOUND"):
        load_export_normalized_json(tmp_path / "missing-config.yaml")


def test_load_max_workers_raises_when_file_missing(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="E_CONFIG_FILE_NOT_FOUND"):
        load_max_workers(tmp_path / "missing-config.yaml")


def test_load_tool_path_raises_when_file_missing(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="E_CONFIG_FILE_NOT_FOUND"):
        load_tool_path(tmp_path / "missing-tools.yaml", "hayabusa", "E_TOOL_PATH_MISSING")


def test_save_tool_path_does_not_wrap_long_path_with_spaces(tmp_path: Path) -> None:
    config_path = tmp_path / "tools.yaml"
    tool_path = Path("C:/Program Files") / ("AtoAmi Tools " * 5 + "hayabusa.exe")

    save_tool_path(config_path, "hayabusa", tool_path)

    raw_yaml = config_path.read_text(encoding="utf-8")
    assert f"  hayabusa: {tool_path.as_posix()}\n" in raw_yaml
    assert load_tool_path(config_path, "hayabusa", "E_TOOL_PATH_MISSING") == tool_path


def test_load_capability_mapping_config_parses_valid_mapping(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                "capabilities:",
                "  event_timeline:",
                "    artifact_types: [evtx_dir]",
                "    runners:",
                "      - class: atoami.runners.evtx.hayabusa.HayabusaRunner",
                "        os: [windows]",
                "        enabled: true",
                "",
            ],
        ),
        encoding="utf-8",
    )

    config = load_capability_mapping_config(config_path)
    capability = config.capabilities["event_timeline"]
    assert capability.artifact_types == ["evtx_dir"]
    assert len(capability.runners) == 1
    runner = capability.runners[0]
    assert runner.class_name == "atoami.runners.evtx.hayabusa.HayabusaRunner"
    assert runner.runner_name == "atoami.runners.evtx.hayabusa.HayabusaRunner"
    assert runner.os == ["windows"]
    assert runner.enabled is True


def test_load_capability_mapping_config_rejects_invalid_artifact_type(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                "capabilities:",
                "  event_timeline:",
                "    artifact_types: [evtx_file]",
                "    runners:",
                "      - class: atoami.runners.evtx.hayabusa.HayabusaRunner",
                "        os: [windows]",
                "        enabled: true",
                "",
            ],
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID"):
        load_capability_mapping_config(config_path)


def test_load_capability_mapping_config_rejects_empty_runner_class(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
capabilities:
  event_timeline:
    artifact_types: [evtx_dir]
    runners:
      - class: ""
        os: [windows]
        enabled: true
""".strip()
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID"):
        load_capability_mapping_config(config_path)


def test_load_capability_mapping_config_rejects_invalid_capability_key(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                "capabilities:",
                "  unknown_capability:",
                "    artifact_types: [evtx_dir]",
                "    runners:",
                "      - class: atoami.runners.evtx.hayabusa.HayabusaRunner",
                "        os: [windows]",
                "        enabled: true",
                "",
            ],
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID"):
        load_capability_mapping_config(config_path)


def test_parse_max_workers_accepts_auto() -> None:
    value = parse_max_workers("auto", error_prefix="E_INPUT_INVALID")
    assert value >= 1


def test_parse_max_workers_accepts_positive_integer_text() -> None:
    assert parse_max_workers("3", error_prefix="E_INPUT_INVALID") >= 1


def test_parse_max_workers_clamps_explicit_integer_to_cpu_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("atoami.config.os.cpu_count", lambda: 4)

    assert parse_max_workers("64", error_prefix="E_INPUT_INVALID") == 4


def test_parse_max_workers_rejects_zero() -> None:
    with pytest.raises(ValueError, match="E_INPUT_INVALID"):
        parse_max_workers("0", error_prefix="E_INPUT_INVALID")


def test_load_max_workers_defaults_to_auto_when_unspecified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("atoami.config.os.cpu_count", lambda: 9)
    config_path = tmp_path / "config.yaml"
    config_path.write_text("outputs:\n  export_normalized_json: false\n", encoding="utf-8")

    assert load_max_workers(config_path) == 8


def test_load_max_workers_falls_back_to_one_when_cpu_count_is_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("atoami.config.os.cpu_count", lambda: None)
    config_path = tmp_path / "config.yaml"
    config_path.write_text("outputs:\n  export_normalized_json: false\n", encoding="utf-8")

    assert load_max_workers(config_path) == 1


def test_load_max_workers_reads_explicit_integer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("atoami.config.os.cpu_count", lambda: 6)
    config_path = tmp_path / "config.yaml"
    config_path.write_text("concurrency:\n  max_workers: 4\n", encoding="utf-8")

    assert load_max_workers(config_path) == 4


def test_load_max_workers_clamps_explicit_integer_to_cpu_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("atoami.config.os.cpu_count", lambda: 4)
    config_path = tmp_path / "config.yaml"
    config_path.write_text("concurrency:\n  max_workers: 64\n", encoding="utf-8")

    assert load_max_workers(config_path) == 4


def test_load_max_workers_rejects_invalid_value(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text("concurrency:\n  max_workers: invalid\n", encoding="utf-8")

    with pytest.raises(ValueError, match="E_CONFIG_CONCURRENCY_INVALID"):
        load_max_workers(config_path)


def test_runtime_config_recmd_maps_cover_every_batch_category() -> None:
    loaded = _load_runtime_config()

    capabilities = loaded["capabilities"]
    assert isinstance(capabilities, dict)
    registry_entries = capabilities["registry_entries"]
    assert isinstance(registry_entries, dict)
    runners = registry_entries["runners"]
    assert isinstance(runners, list)
    recmd_config = runners[0]["recmd"]
    assert isinstance(recmd_config, dict)
    maps = recmd_config["maps"]
    assert isinstance(maps, list)

    map_names = {item["name"] for item in maps if isinstance(item, dict) and isinstance(item.get("name"), str)}

    expected = {
        "System Info",
        "Devices",
        "Network Shares",
        "User Accounts",
        "Program Execution",
        "User Activity",
        "Autoruns",
        "Third Party Applications",
        "Cloud Storage",
        "Services",
        "Event Logs",
        "Microsoft Office",
        "Microsoft Exchange",
        "Web Browsers",
        "Installed Software",
        "Volume Shadow Copies",
        "Threat Hunting",
    }
    # DFIRBatch.reb lives under the gitignored tools/ tree, so its categories are
    # restated above; the repository's own batches are read from disk, which is what
    # keeps a newly added Category from reaching the store as the "unknown" sentinel.
    expected |= _repository_batch_categories()
    assert map_names == expected


def _repository_batch_categories() -> set[str]:
    """Return every ``Category`` declared by a batch in config/recmd_batches/."""
    categories: set[str] = set()
    for batch in sorted((_CONFIG_DIR / "recmd_batches").glob("*.reb")):
        for line in batch.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.strip().partition(":")
            if separator and key == "Category":
                categories.add(value.strip())
    return categories


def test_repository_batches_declare_at_least_one_category() -> None:
    """Guards the coverage assertion above against silently reading nothing."""
    assert _repository_batch_categories()


def test_shipped_config_files_satisfy_category_vocabulary_invariants() -> None:
    """RCM-008: the shipped config.yaml and mcp.yaml agree on the RECmd category vocabulary.

    V1 and V3 are enforced by the loaders; V2 spans both files and is checked explicitly.
    """
    runtime_config = load_runtime_config(_CONFIG_DIR / "config.yaml")
    mcp_config = load_mcp_config(_CONFIG_DIR / "mcp.yaml")

    validate_category_tags(runtime_config, mcp_config)

    assert recmd_map_categories(runtime_config) == set(mcp_config.registry_category_tags)


def test_v1_rejects_include_category_no_map_emits(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    _write_recmd_config(config_path, maps=["execution"], include_categories=["execution", "typo_category"])

    with pytest.raises(ValueError, match="E_CONFIG_RECMD_CATEGORIES_MISMATCH") as excinfo:
        load_runtime_config(config_path)

    assert "typo_category" in str(excinfo.value)


def test_v1_allows_include_categories_narrower_than_maps(tmp_path: Path) -> None:
    """Narrowing include_categories is the supported way to suppress a noisy category."""
    config_path = tmp_path / "config.yaml"
    _write_recmd_config(config_path, maps=["execution", "network"], include_categories=["execution"])

    runtime_config = load_runtime_config(config_path)

    assert recmd_map_categories(runtime_config) == {"execution", "network"}


def test_v2_reports_both_missing_and_surplus_tag_keys(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    _write_recmd_config(config_path, maps=["execution", "network"], include_categories=["execution", "network"])
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text(
        "registry_category_tags:\n  execution: [execution]\n  stale_category: [system_info]\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_CONFIG_CATEGORY_TAGS_MISMATCH") as excinfo:
        validate_category_tags(load_runtime_config(config_path), load_mcp_config(mcp_path))

    message = str(excinfo.value)
    assert "'network'" in message
    assert "'stale_category'" in message


def test_v2_excludes_unknown_sentinel_from_comparison(tmp_path: Path) -> None:
    """``unknown`` is deliberately absent from registry_category_tags, so it must not count."""
    config_path = tmp_path / "config.yaml"
    _write_recmd_config(config_path, maps=["execution", "unknown"], include_categories=["execution"])
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text("registry_category_tags:\n  execution: [execution]\n", encoding="utf-8")

    validate_category_tags(load_runtime_config(config_path), load_mcp_config(mcp_path))


def _write_runner_config(config_path: Path, *, class_name: str, enabled: bool = True) -> None:
    """Write a minimal config.yaml whose only runner is the given class name."""
    config_path.write_text(
        yaml.safe_dump(
            {
                "capabilities": {
                    "event_timeline": {
                        "artifact_types": ["evtx_dir"],
                        "runners": [{"class": class_name, "os": ["windows"], "enabled": enabled}],
                    },
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )


def test_v5_rejects_a_runner_class_no_registry_entry_names(tmp_path: Path) -> None:
    """A typo in ``class:`` used to survive config loading and fail the run instead.

    The resolver turns any configured name into tasks, and only the scheduler --
    after the case is locked and its artifacts hashed -- refuses to dispatch one it
    cannot find (GPT-5.6 M-03).
    """
    config_path = tmp_path / "config.yaml"
    _write_runner_config(config_path, class_name="atoami.runners.evtx.hayabusa.HayabusaCompatRunner")

    with pytest.raises(ValueError, match="E_CONFIG_RUNNER_NOT_IMPLEMENTED") as excinfo:
        load_runtime_config(config_path)

    assert "HayabusaCompatRunner" in str(excinfo.value)


def test_v5_rejects_an_unregistered_class_even_when_disabled(tmp_path: Path) -> None:
    """``enabled: false`` says "do not run this", not "this does not exist"."""
    config_path = tmp_path / "config.yaml"
    _write_runner_config(config_path, class_name="atoami.runners.evtx.hayabusa.HayabusaCompatRunner", enabled=False)

    with pytest.raises(ValueError, match="E_CONFIG_RUNNER_NOT_IMPLEMENTED"):
        load_runtime_config(config_path)


def test_v5_accepts_a_registered_runner_class(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    _write_runner_config(config_path, class_name="atoami.runners.evtx.hayabusa.HayabusaRunner")

    runtime_config = load_runtime_config(config_path)

    assert [runner.class_name for runner in runtime_config.capabilities[Capability.EVENT_TIMELINE].runners] == [
        "atoami.runners.evtx.hayabusa.HayabusaRunner",
    ]


def test_shipped_config_declares_only_registered_runner_classes() -> None:
    """V5 over the config the project ships: every ``class:`` resolves to a runner."""
    validate_runner_classes(load_runtime_config(_CONFIG_DIR / "config.yaml"))


def _enabled_runner_tool_keys() -> set[str]:
    """Tool keys the shipped config.yaml makes mandatory (5章「run時のtools必須条件」)."""
    runtime_config = load_runtime_config(_CONFIG_DIR / "config.yaml")
    return {
        tool_key
        for capability in runtime_config.capabilities.values()
        for runner in capability.runners
        if runner.enabled and (tool_key := RUNNER_DISPATCH_TABLE[runner.class_name].required_tool_key) is not None
    }


def _chapter_yaml_block(chapter: Path, heading: str) -> dict[str, object]:
    """Return the first ```yaml block under ``heading`` parsed as a mapping.

    Raises rather than returning nothing when the block cannot be found, so that
    restructuring the chapter fails loudly instead of quietly disabling the check.
    """
    text = chapter.read_text(encoding="utf-8")
    try:
        fence_start = text.index("```yaml", text.index(heading)) + len("```yaml")
        fence_end = text.index("```", fence_start)
    except ValueError as exc:  # pragma: no cover -- only reachable if the chapter is restructured
        msg = f"no yaml block found under {heading!r} in {chapter}"
        raise AssertionError(msg) from exc

    loaded = yaml.safe_load(text[fence_start:fence_end])
    assert isinstance(loaded, dict), f"the yaml block under {heading!r} is not a mapping"
    return loaded


def test_configuration_chapter_tools_example_is_a_valid_current_configuration() -> None:
    """5章「ツール実行パス」: the authoritative example must load and cover the same keys.

    The example is what an operator types before anything runs, so a wrong key name
    there surfaces as a missing-tool failure at analysis time rather than as a
    documentation defect. Concurrency belongs to config.yaml, hence the sole top-level
    key: an example that mixes the two files teaches a config that is silently ignored.
    """
    example = _chapter_yaml_block(Path("docs/design/05-configuration.md"), "## ツール実行パス")

    assert set(example) == {"tools"}
    assert set(example["tools"]) == _enabled_runner_tool_keys()
    blank = [tool_key for tool_key, tool_path in example["tools"].items() if not (isinstance(tool_path, str) and tool_path.strip())]
    assert blank == [], f"the example leaves these keys without a path: {blank}"


def test_a_missing_tools_config_is_created_by_saving_and_repaired_by_setup_tools(tmp_path: Path) -> None:
    """STL-060: ``config/tools.yaml`` is per-machine and untracked (ADR-0114).

    Saving creates the file when it is missing, a missing one stops run with
    ``E_CONFIG_FILE_NOT_FOUND`` pointing at ``setup-tools install``, and the repository
    tracks no copy to be in the way.
    """
    tools = tmp_path / "config" / "tools.yaml"
    save_tool_paths(tools, {"hayabusa": "tools/hayabusa/hayabusa.exe"})
    assert yaml.safe_load(tools.read_text(encoding="utf-8")) == {"tools": {"hayabusa": "tools/hayabusa/hayabusa.exe"}}

    with pytest.raises(FileNotFoundError) as excinfo:
        load_tool_path(tools.parent / "absent.yaml", "hayabusa", "E_TOOL_PATH_MISSING")
    message = str(excinfo.value)
    assert message.startswith("E_CONFIG_FILE_NOT_FOUND: config file not found:")
    for flag in ("setup-tools install", "--all", "--tool", "--tools-config"):
        assert flag in message, message

    # What the guidance names is the real repair: the parser accepts those flags for the missing file itself.
    missing = tools.parent / "absent.yaml"
    namespace = _build_parser().parse_args(["setup-tools", "install", "--all", "--tools-config", str(missing)])
    assert (namespace.command, namespace.setup_command, namespace.all) == ("setup-tools", "install", True)
    assert namespace.tools_config == missing

    # The guidance must stay true for paths no shell could embed in a quoted command: the message reports
    # them verbatim, so a space, an apostrophe and native separators survive the copy by hand.
    awkward = tmp_path / "team's config" / r"reviewer\tools.yaml"
    with pytest.raises(FileNotFoundError) as awkward_exc:
        load_tool_path(awkward, "hayabusa", "E_TOOL_PATH_MISSING")
    assert str(awkward) in str(awkward_exc.value)

    listed = subprocess.run(
        ["git", "ls-files", "--", "config/tools.yaml"],  # noqa: S607 -- git resolved from PATH; the repository's own command
        cwd=_CONFIG_DIR.parent,
        capture_output=True,
        text=True,
        check=True,
    )
    assert listed.stdout == ""


def test_v3_rejects_capability_tag_for_unknown_capability(tmp_path: Path) -> None:
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text("capability_tags:\n  not_a_capability: [execution]\n", encoding="utf-8")

    with pytest.raises(ValueError, match="E_CONFIG_MCP_INVALID"):
        load_mcp_config(mcp_path)


def test_v7_rejects_an_intent_whose_tag_nothing_carries(tmp_path: Path) -> None:
    """An intent no capability or category resolves to would always answer zero records."""
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text(
        "intents:\n  lateral:\n    description: x\n    required_tags: [lateral_movement]\n"
        "capability_tags:\n  prefetch_execution: [execution]\n"
        "registry_category_tags:\n  execution: [execution]\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_CONFIG_MCP_INVALID") as raised:
        load_mcp_config(mcp_path)

    assert "intents.lateral.required_tags" in str(raised.value)
    assert "lateral_movement" in str(raised.value)


def test_v7_rejects_an_intent_whose_tags_are_scattered_across_entities(tmp_path: Path) -> None:
    """Every tag exists somewhere, but no single entity carries all of them: still zero records."""
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text(
        "intents:\n  scattered:\n    description: x\n    required_tags: [execution, user_activity]\n"
        "capability_tags:\n  vol_windows_processes: [execution]\n  lnk_access: [user_activity]\n"
        "registry_category_tags:\n  execution: [execution]\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_CONFIG_MCP_INVALID") as raised:
        load_mcp_config(mcp_path)

    assert "intents.scattered.required_tags" in str(raised.value)


def test_v7_accepts_an_intent_one_entity_carries_in_full(tmp_path: Path) -> None:
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text(
        "intents:\n  endpoint:\n    description: x\n    required_tags: [execution, endpoint_evidence]\n"
        "capability_tags:\n  vol_windows_processes: [execution, endpoint_evidence]\n  lnk_access: [user_activity]\n"
        "registry_category_tags:\n  execution: [execution]\n",
        encoding="utf-8",
    )

    assert load_mcp_config(mcp_path).intents["endpoint"].required_tags == ["execution", "endpoint_evidence"]


def test_v7_rejects_an_intent_with_no_required_tags(tmp_path: Path) -> None:
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text(
        "intents:\n  anything:\n    description: x\n    required_tags: []\nregistry_category_tags:\n  execution: [execution]\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_CONFIG_MCP_INVALID") as raised:
        load_mcp_config(mcp_path)

    assert "intents.anything.required_tags" in str(raised.value)


def test_v7_accepts_an_intent_resolved_through_a_registry_category_only(tmp_path: Path) -> None:
    """A tag carried by a registry category alone is a valid resolution target."""
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text(
        "intents:\n  persistence:\n    description: x\n    required_tags: [Persistence]\nregistry_category_tags:\n  persistence: [persistence]\n",
        encoding="utf-8",
    )

    mcp_config = load_mcp_config(mcp_path)

    assert mcp_config.intents["persistence"].required_tags == ["Persistence"]


def test_load_mcp_config_applies_defaults_when_mcp_section_omitted(tmp_path: Path) -> None:
    """The mcp section is optional; the tags in the same file are what make it required."""
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text("registry_category_tags:\n  execution: [execution]\n", encoding="utf-8")

    mcp_config = load_mcp_config(mcp_path)

    assert mcp_config.mcp.transport == "stdio"
    assert mcp_config.mcp.query.default_limit == 20
    assert mcp_config.mcp.query.max_limit == 100
    assert mcp_config.mcp.access_log.level == "evidence"


def test_load_mcp_config_raises_when_file_missing(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="E_CONFIG_FILE_NOT_FOUND"):
        load_mcp_config(tmp_path / "missing-mcp.yaml")


def _write_mcp_http_config(mcp_path: Path, body: str) -> None:
    mcp_path.write_text(f"mcp:\n  http:\n{body}registry_category_tags:\n  execution: [execution]\n", encoding="utf-8")


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.10", "example.internal"])  # noqa: S104 -- the point is that these are refused
def test_v6_refuses_a_non_loopback_http_bind(tmp_path: Path, host: str) -> None:
    """The HTTP surface reaches evidence and the start/cancel tools with no authentication.

    A single host override would otherwise publish forensic evidence to anyone who can
    route to the port, and the mistake is invisible until someone finds the port.
    """
    mcp_path = tmp_path / "mcp.yaml"
    _write_mcp_http_config(mcp_path, f'    host: "{host}"\n')

    with pytest.raises(ValueError, match="E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN"):
        load_mcp_config(mcp_path)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost", "LOCALHOST"])
def test_v6_accepts_every_loopback_form(tmp_path: Path, host: str) -> None:
    mcp_path = tmp_path / "mcp.yaml"
    _write_mcp_http_config(mcp_path, f'    host: "{host}"\n')

    assert load_mcp_config(mcp_path).mcp.host_is_loopback


def test_v6_refuses_an_empty_origin_allowlist(tmp_path: Path) -> None:
    """Empty means "not configured yet", not "allow every origin"."""
    mcp_path = tmp_path / "mcp.yaml"
    _write_mcp_http_config(mcp_path, "    host: 127.0.0.1\n    allowed_origins: []\n")

    with pytest.raises(ValueError, match="E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN"):
        load_mcp_config(mcp_path)


def test_v6_refuses_an_empty_host_allowlist(tmp_path: Path) -> None:
    mcp_path = tmp_path / "mcp.yaml"
    _write_mcp_http_config(mcp_path, "    host: 127.0.0.1\n    allowed_hosts: []\n")

    with pytest.raises(ValueError, match="E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN"):
        load_mcp_config(mcp_path)


@pytest.mark.parametrize(
    "origin",
    [
        '"*"',  # allow every origin
        '"null"',  # the opaque origin a sandboxed document sends
        '"http://*"',  # wildcard host
        '"http://*.example.com"',  # wildcard subdomain
        '"https://evil.example.com"',  # a real but non-loopback host
        '"http://127.0.0.1:8765/"',  # trailing path: not a bare origin
        '"http://user@127.0.0.1:8765"',  # userinfo
        '"127.0.0.1:8765"',  # no scheme
        '"file://127.0.0.1"',  # scheme with no loopback meaning
        '""',  # blank entry
    ],
)
def test_v6_refuses_a_permissive_or_malformed_origin(tmp_path: Path, origin: str) -> None:
    """A non-empty allowlist is not automatically a safe one.

    Each of these passes an "is the list non-empty" check while either accepting every
    caller or matching nothing at all, and both outcomes leave the operator believing
    the DNS-rebinding protection is in force.
    """
    mcp_path = tmp_path / "mcp.yaml"
    _write_mcp_http_config(mcp_path, f"    host: 127.0.0.1\n    allowed_origins: [{origin}]\n")

    with pytest.raises(ValueError, match="E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN"):
        load_mcp_config(mcp_path)


@pytest.mark.parametrize("host_entry", ['"*"', '"evil.example.com"', '"evil.example.com:8765"', '"http://127.0.0.1"', '""'])
def test_v6_refuses_a_permissive_or_malformed_allowed_host(tmp_path: Path, host_entry: str) -> None:
    mcp_path = tmp_path / "mcp.yaml"
    _write_mcp_http_config(mcp_path, f"    host: 127.0.0.1\n    allowed_hosts: [{host_entry}]\n")

    with pytest.raises(ValueError, match="E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN"):
        load_mcp_config(mcp_path)


@pytest.mark.parametrize(
    "origin",
    ['"http://127.0.0.1:8765"', '"http://localhost:8765"', '"https://localhost"', '"http://[::1]:8765"', '"http://LOCALHOST:8765"'],
)
def test_v6_accepts_a_loopback_origin(tmp_path: Path, origin: str) -> None:
    mcp_path = tmp_path / "mcp.yaml"
    _write_mcp_http_config(mcp_path, f"    host: 127.0.0.1\n    allowed_origins: [{origin}]\n")

    assert load_mcp_config(mcp_path).mcp.http.allowed_origins


@pytest.mark.parametrize("host_entry", ['"127.0.0.1:8765"', '"localhost"', '"[::1]:8765"', '"LOCALHOST:8765"'])
def test_v6_accepts_a_loopback_allowed_host(tmp_path: Path, host_entry: str) -> None:
    mcp_path = tmp_path / "mcp.yaml"
    _write_mcp_http_config(mcp_path, f"    host: 127.0.0.1\n    allowed_hosts: [{host_entry}]\n")

    assert load_mcp_config(mcp_path).mcp.http.allowed_hosts


def test_shipped_mcp_config_binds_to_loopback_with_validated_allowlists() -> None:
    mcp_config = load_mcp_config(_CONFIG_DIR / "mcp.yaml")

    assert mcp_config.mcp.host_is_loopback
    assert mcp_config.mcp.http.allowed_origins
    assert mcp_config.mcp.http.allowed_hosts


def test_shipped_mcp_config_keeps_primary_source_split() -> None:
    """Fetching and aggregating want opposite sources for event_timeline (design ch.5)."""
    mcp_config = load_mcp_config(_CONFIG_DIR / "mcp.yaml")

    assert mcp_config.mcp.primary_source["event_timeline"].endswith("HayabusaRunner")
    assert mcp_config.mcp.summarize.primary_source["event_timeline"].endswith("EvtxDumpRunner")


def test_shipped_mcp_config_defines_the_program_execution_intent() -> None:
    """docs/mcp/02-query-contract.md「intent定義」: the one intent the MVP ships, resolved over execution."""
    mcp_config = load_mcp_config(_CONFIG_DIR / "mcp.yaml")

    assert mcp_config.intents["program_execution"].required_tags == ["execution"]
    assert mcp_config.intents["program_execution"].description


def test_runtime_config_no_longer_carries_mcp_read_side_settings() -> None:
    """Tags belong to mcp.yaml; config.yaml must not keep a stale second copy."""
    loaded = _load_runtime_config()

    assert "capability_tags" not in loaded
    assert "registry_category_tags" not in loaded
    assert "mcp" not in loaded


@pytest.mark.parametrize(
    ("content", "case"),
    [
        pytest.param("capabilities: [", "YAML構文エラー", id="broken-yaml"),
        pytest.param("- a\n- b\n", "マッピングでない", id="not-a-mapping"),
    ],
)
def test_loading_an_unreadable_runtime_config_reports_the_error_code(tmp_path: Path, content: str, case: str) -> None:
    """5章「設定ファイルの読み込みエラー」: パーサーの例外をそのまま外へ出さない。"""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(content, encoding="utf-8")

    with pytest.raises((ValueError, TypeError), match="E_CONFIG_FILE_INVALID") as excinfo:
        load_runtime_config(config_path)

    assert case  # 失敗時にどの入力か分かるようにする
    assert str(excinfo.value).startswith("E_CONFIG_FILE_INVALID")


def test_loading_a_runtime_config_that_is_not_utf8_reports_the_error_code(tmp_path: Path) -> None:
    """5章: 文字コード不正も UnicodeDecodeError ではなく E_CONFIG_FILE_INVALID とする。"""
    config_path = tmp_path / "config.yaml"
    config_path.write_bytes(b"outputs: \xff\xfe\n")

    with pytest.raises(ValueError, match="E_CONFIG_FILE_INVALID"):
        load_runtime_config(config_path)


def test_an_empty_config_file_falls_back_to_defaults(tmp_path: Path) -> None:
    """5章: 空ファイルは「設定なし」であり、マッピング以外の内容とは区別する。"""
    config_path = tmp_path / "config.yaml"
    config_path.write_text("", encoding="utf-8")

    assert load_runtime_config(config_path) is not None


def _registry_config(recmd_block: str) -> str:
    """Return a minimal config.yaml whose RECmd runner carries ``recmd_block``."""
    return (
        """
capabilities:
  registry_entries:
    artifact_types: [registry_dir]
    runners:
      - class: atoami.runners.registry.recmd.RECmdRunner
        os: [windows]
        enabled: true
        recmd:
"""
        + recmd_block
    ).strip() + "\n"


def test_runner_option_block_with_a_malformed_map_entry_is_rejected_at_load(tmp_path: Path) -> None:
    """A maps entry missing ``category`` fails the load instead of being dropped silently.

    The block used to be dug out of an untyped mapping while the runner executed, so a
    malformed entry simply vanished from the category lookup and every row it should
    have named landed on the ``unknown`` sentinel instead (design ch.5).
    """
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        _registry_config("          maps:\n            - name: Program Execution\n"),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID"):
        load_runtime_config(config_path)


def test_runner_option_block_rejects_a_non_positive_plugin_worker_count(tmp_path: Path) -> None:
    """``volatility.plugin_workers`` below 1 is a configuration error, not a clamp."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
capabilities:
  vol_windows_processes:
    artifact_types: [memory_dir]
    runners:
      - class: atoami.runners.memory.volatility.VolatilityRunner
        os: [windows]
        enabled: true
        volatility:
          plugin_workers: 0
""".strip()
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID"):
        load_runtime_config(config_path)


def test_blank_recmd_batches_fall_back_to_the_default(tmp_path: Path) -> None:
    """A list holding only blanks keeps meaning "use DFIRBatch.reb"."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(_registry_config('          batches: ["   "]\n'), encoding="utf-8")

    runtime_config = load_runtime_config(config_path)
    runner = runtime_config.capabilities[Capability.REGISTRY_ENTRIES].runners[0]

    assert runner.recmd is not None
    assert runner.recmd.batches == [DEFAULT_RECMD_BATCH]


def test_recmd_batches_keep_their_configured_order(tmp_path: Path) -> None:
    """Order is preserved: each batch is a separate RECmd pass over the same hives."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        _registry_config("          batches: [wmi-persistence.reb, DFIRBatch.reb]\n"),
        encoding="utf-8",
    )

    runtime_config = load_runtime_config(config_path)
    runner = runtime_config.capabilities[Capability.REGISTRY_ENTRIES].runners[0]

    assert runner.recmd is not None
    assert runner.recmd.batches == ["wmi-persistence.reb", "DFIRBatch.reb"]


def test_duplicate_recmd_batches_are_rejected(tmp_path: Path) -> None:
    """Each batch's output file is named after it, so a repeat would overwrite rows."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        _registry_config("          batches: [DFIRBatch.reb, dfirbatch.reb]\n"),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID"):
        load_runtime_config(config_path)


# ---------------------------------------------------------------------------
# Unknown-field rejection (5章「未知キーの扱い」)
# ---------------------------------------------------------------------------


def _runner_config(option_block: str = "") -> str:
    """Return a minimal config.yaml whose MFTECmd runner carries ``option_block``."""
    return (
        """
capabilities:
  mft_entries:
    artifact_types: [ntfs_metadata_dir]
    runners:
      - class: atoami.runners.disk.mftecmd.MFTECmdRunner
        os: [windows]
        enabled: true
"""
        + option_block
    ).strip() + "\n"


@pytest.mark.parametrize(
    ("case", "body", "expected_path"),
    [
        (
            "top level",
            "outputs:\n  export_normalized_json: true\nexport_normalised_json: true\n",
            "export_normalised_json",
        ),
        (
            "known section",
            "outputs:\n  export_normalised_json: true\n",
            "outputs.export_normalised_json",
        ),
        (
            "concurrency section",
            "concurrency:\n  max_worker: 4\n",
            "concurrency.max_worker",
        ),
        (
            "capability entry",
            _runner_config() + "    artifact_type: [ntfs_metadata_dir]\n",
            "capabilities.mft_entries.artifact_type",
        ),
        (
            "runner entry",
            _runner_config("        os_list: [windows]\n"),
            "capabilities.mft_entries.runners.0.os_list",
        ),
        (
            "nested option block",
            _runner_config("        mftecmd:\n          recover_slak: true\n"),
            "capabilities.mft_entries.runners.0.mftecmd.recover_slak",
        ),
        (
            "unimplemented extract section",
            "extract:\n  snapshots: true\n",
            "extract",
        ),
    ],
)
def test_an_unknown_runtime_config_field_is_rejected_with_its_full_path(
    tmp_path: Path,
    case: str,
    body: str,
    expected_path: str,
) -> None:
    """5章: a typo must fail the load, and the message must say where it is.

    Every one of these used to be retained and never read, so the runner ran on its
    defaults and collected less than the operator asked for. The path matters as much
    as the refusal: the CLI prints this message and nothing else, and an unknown key is
    the one config error whose location cannot be inferred from the file.
    """
    config_path = tmp_path / "config.yaml"
    config_path.write_text(body, encoding="utf-8")

    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID") as raised:
        load_runtime_config(config_path)

    assert expected_path in str(raised.value), case


@pytest.mark.parametrize(
    ("run_on", "expected"),
    [
        # An empty list would select the runner nowhere; omitting the key says "anywhere".
        ("[]", "run_on must contain at least one value"),
        # Only the platforms sys.platform maps onto are values (design ch.5).
        ("[macos]", "capabilities.mft_entries.runners.0.run_on"),
    ],
)
def test_a_malformed_run_on_is_rejected_at_load(tmp_path: Path, run_on: str, expected: str) -> None:
    """5章「実行環境による選択」: validate-config and run refuse run_on they cannot match."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(_runner_config(f"        run_on: {run_on}\n"), encoding="utf-8")

    with pytest.raises(ValueError, match="E_CONFIG_CAPABILITIES_INVALID") as raised:
        load_runtime_config(config_path)

    assert expected in str(raised.value)


def test_run_on_is_optional_and_typed_with_the_host_os_vocabulary(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(_runner_config(), encoding="utf-8")
    assert load_runtime_config(config_path).capabilities["mft_entries"].runners[0].run_on is None

    config_path.write_text(_runner_config("        run_on: [linux, windows]\n"), encoding="utf-8")
    assert load_runtime_config(config_path).capabilities["mft_entries"].runners[0].run_on == [HostOS.LINUX, HostOS.WINDOWS]


@pytest.mark.parametrize(
    ("sys_platform", "expected"),
    [("win32", HostOS.WINDOWS), ("linux", HostOS.LINUX), ("darwin", None), ("cygwin", None)],
)
def test_current_platform_maps_sys_platform_onto_run_on_values(
    monkeypatch: pytest.MonkeyPatch,
    sys_platform: str,
    expected: HostOS | None,
) -> None:
    """5章: win32 is windows, linux is linux, and every other platform matches no run_on value."""
    monkeypatch.setattr(sys, "platform", sys_platform)

    assert current_platform() == expected


@pytest.mark.parametrize(
    ("case", "body", "expected_path"),
    [
        ("top level", "capability_tag:\n  vol_windows_processes: [execution]\n", "capability_tag"),
        ("mcp section", "mcp:\n  transports: stdio\n", "mcp.transports"),
        ("nested section", "mcp:\n  query:\n    default_limits: 20\n", "mcp.query.default_limits"),
        (
            "twice nested section",
            "mcp:\n  evidence_access:\n    search:\n      max_scan_byte: 1024\n",
            "mcp.evidence_access.search.max_scan_byte",
        ),
    ],
)
def test_an_unknown_mcp_config_field_is_rejected_with_its_full_path(
    tmp_path: Path,
    case: str,
    body: str,
    expected_path: str,
) -> None:
    """5章: the read side is held to the same policy as the write side."""
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text(body, encoding="utf-8")

    with pytest.raises(ValueError, match="E_CONFIG_MCP_INVALID") as raised:
        load_mcp_config(mcp_path)

    assert expected_path in str(raised.value), case


def test_the_shipped_config_files_carry_no_unknown_field() -> None:
    """The policy is only safe if the configuration the project ships satisfies it."""
    load_runtime_config(_CONFIG_DIR / "config.yaml")
    load_mcp_config(_CONFIG_DIR / "mcp.yaml")


def test_a_runner_may_still_name_its_class_by_the_field_name(tmp_path: Path) -> None:
    """``class`` is an alias for ``class_name``; forbidding extras must not reject either."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        _runner_config().replace(
            "      - class: atoami.runners.disk.mftecmd.MFTECmdRunner",
            "      - class_name: atoami.runners.disk.mftecmd.MFTECmdRunner",
        ),
        encoding="utf-8",
    )

    runtime_config = load_runtime_config(config_path)

    assert runtime_config.capabilities[Capability.MFT_ENTRIES].runners[0].class_name == "atoami.runners.disk.mftecmd.MFTECmdRunner"


def test_shipped_mcp_config_caps_summarize_groups() -> None:
    """docs/design/05「MCPサーバー設定」: the per-request bound summarize_records materializes under."""
    mcp_config = load_mcp_config(_CONFIG_DIR / "mcp.yaml")

    assert mcp_config.mcp.summarize.max_groups == 10000


def test_summarize_max_groups_must_be_positive(tmp_path: Path) -> None:
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text("mcp:\n  summarize:\n    max_groups: 0\nregistry_category_tags:\n  execution: [execution]\n", encoding="utf-8")

    with pytest.raises(ValueError, match="E_CONFIG_MCP_INVALID") as raised:
        load_mcp_config(mcp_path)

    assert "mcp.summarize.max_groups" in str(raised.value)


@pytest.mark.parametrize(("field", "value"), [("timeout_seconds", 0), ("timeout_seconds", -1), ("max_rows", 0), ("max_rows", -1)])
def test_adhoc_memory_limits_must_be_positive(tmp_path: Path, field: str, value: int) -> None:
    """A zero or negative worker limit would kill or truncate every run at once, so the file must not say it."""
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text(f"mcp:\n  adhoc:\n    memory:\n      {field}: {value}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="E_CONFIG_MCP_INVALID") as raised:
        load_mcp_config(mcp_path)

    assert f"mcp.adhoc.memory.{field}" in str(raised.value)


def test_shipped_mcp_config_has_the_cyberchef_defaults_of_the_design() -> None:
    """docs/design/05「MCPサーバー設定」: ``mcp.adhoc.cyberchef`` (ADR-0183)."""
    cyberchef = load_mcp_config(_CONFIG_DIR / "mcp.yaml").mcp.adhoc.cyberchef

    assert (cyberchef.enabled, cyberchef.timeout_seconds, cyberchef.max_rows) == (True, 120, 100_000)
    assert (cyberchef.max_input_bytes, cyberchef.max_file_bytes, cyberchef.max_output_bytes, cyberchef.max_recipe_bytes) == (
        65536,
        268435456,
        268435456,
        16384,
    )
    assert cyberchef.max_memory_mb == 4096


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("timeout_seconds", 0),
        ("max_rows", 0),
        ("max_input_bytes", 0),
        ("max_file_bytes", 0),
        ("max_output_bytes", 0),
        ("max_recipe_bytes", 0),
        # Node.js cannot start below about 570 MiB (V8 cannot reserve its code range), so 1024 is the floor.
        ("max_memory_mb", 1023),
        ("max_memory_mb", 512),
        ("max_memory_mb", 0),
    ],
)
def test_adhoc_cyberchef_limits_are_bounded_below(tmp_path: Path, field: str, value: int) -> None:
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text(f"mcp:\n  adhoc:\n    cyberchef:\n      {field}: {value}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="E_CONFIG_MCP_INVALID") as raised:
        load_mcp_config(mcp_path)

    assert f"mcp.adhoc.cyberchef.{field}" in str(raised.value)


def test_adhoc_cyberchef_memory_limit_accepts_the_floor(tmp_path: Path) -> None:
    mcp_path = tmp_path / "mcp.yaml"
    mcp_path.write_text("mcp:\n  adhoc:\n    cyberchef:\n      max_memory_mb: 1024\n", encoding="utf-8")

    assert load_mcp_config(mcp_path).mcp.adhoc.cyberchef.max_memory_mb == 1024
