# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Configuration helpers for AtoAmi CLI/runtime behavior.

Every model here declares ``extra="forbid"``: an unknown key is a configuration
mistake and must fail at the schema layer rather than be carried along unread
(design ch.5「未知キーの扱い」).  Consumers read declared fields only, so an
accepted-but-ignored key means the analysis silently runs a narrower collection than
the operator asked for -- missing evidence that then looks like an evidentiary fact.
No forward-compatible escape hatch is declared; if one becomes necessary it has to be
an explicit versioned key, not a blanket allowance.
"""

from __future__ import annotations

import math
import os
import re
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from atoami.atomic_io import replace_with_retry
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE
from atoami.runners.files import yara_rule_sets
from atoami.runners.memory.catalog.model import load_catalog
from atoami.vocabulary import ArtifactType, Capability, HostOS, load_yaml

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

DEFAULT_EXPORT_NORMALIZED_JSON = True
DEFAULT_RUNTIME_CONFIG_PATH = Path("config/config.yaml")
DEFAULT_MCP_CONFIG_PATH = Path("config/mcp.yaml")
DEFAULT_TOOLS_CONFIG_PATH = Path("config/tools.yaml")
MAX_WORKERS_AUTO = "auto"
DEFAULT_MAX_WORKERS = MAX_WORKERS_AUTO
MAX_WORKERS_UPPER_BOUND = 8

#: Sentinel stored in ``registry_entries.category`` when a RECmd category matches no
#: ``recmd.maps[].name``. Deliberately absent from ``registry_category_tags``, so it is
#: excluded from every category-vocabulary comparison (design ch.5).
UNKNOWN_CATEGORY = "unknown"

#: Batch file RECmd runs when the ``recmd`` block names none (design ch.5).
DEFAULT_RECMD_BATCH = "DFIRBatch.reb"

#: Repository-owned RECmd batches. Looked up before RECmd's own ``BatchExamples/``,
#: which lives under the gitignored ``tools/`` tree that setup-tools overwrites and
#: therefore cannot hold a batch this project maintains (design ch.5).
DEFAULT_RECMD_BATCH_DIR = Path("config/recmd_batches")


class VolatilityOptions(BaseModel):
    """``volatility`` block of a runner entry (design ch.5)."""

    model_config = ConfigDict(extra="forbid")

    #: Volatility processes one runner starts at once; multiplies with concurrency.max_workers.
    plugin_workers: int = Field(default=2, ge=1)
    #: Wall-clock limit per plugin; exceeding it fails that plugin only.
    timeout_seconds: float = Field(default=3600.0, gt=0)


class PstringsOptions(BaseModel):
    """``pstrings`` block of a runner entry (design ch.5)."""

    model_config = ConfigDict(extra="forbid")

    #: pstrings' scan threads (``-j``); multiplies with concurrency.max_workers.
    jobs: int = Field(default=4, ge=1)
    #: Wall-clock limit per scanned file; exceeding it fails the task.
    timeout_seconds: float = Field(default=3600.0, gt=0)


class MemProcFSOptions(BaseModel):
    """``memprocfs`` block of a runner entry (design ch.5)."""

    model_config = ConfigDict(extra="forbid")

    #: Wall-clock limit of one forensic-mode run; exceeding it stops MemProcFS and fails the task.
    timeout_seconds: float = Field(default=3600.0, gt=0)
    #: Passes ``-license-accept-elastic-license-2-0``, which lets FindEvil use the built-in YARA rules under the Elastic License 2.0.
    #: Setting it is the operator accepting that license (ADR-0208).
    accept_elastic_license_2_0: bool = False


class RecmdMapEntry(BaseModel):
    """One ``recmd.maps`` entry: a RECmd ``Category`` and the category it normalizes to."""

    model_config = ConfigDict(extra="forbid")

    name: str
    category: str


class RecmdOptions(BaseModel):
    """``recmd`` block of a runner entry (design ch.5)."""

    model_config = ConfigDict(extra="forbid")

    #: Batch files to run, in order. RECmd's ``--bn`` takes one batch per invocation,
    #: so each entry costs a separate run over the same hives (design ch.5).
    batches: list[str] = [DEFAULT_RECMD_BATCH]
    include_categories: list[str] | None = None
    maps: list[RecmdMapEntry] | None = None

    @field_validator("batches")
    @classmethod
    def _batches_must_be_a_unique_non_empty_list(cls, value: list[str]) -> list[str]:
        """Drop blanks, reject repeats, and fall back to the default when empty.

        Names must be unique because each batch's output file is named after it; two
        entries resolving to the same name would have the second overwrite the first
        and silently halve the results.
        """
        names = [entry.strip() for entry in value if entry.strip()]
        if not names:
            return [DEFAULT_RECMD_BATCH]
        duplicates = sorted({name for name in names if sum(other.lower() == name.lower() for other in names) > 1})
        if duplicates:
            msg = f"E_CONFIG_CAPABILITIES_INVALID: recmd.batches has duplicate entries: {', '.join(duplicates)}"
            raise ValueError(msg)
        return names

    @property
    def category_map(self) -> dict[str, str] | None:
        """RECmd ``Category`` -> normalized category, or None when no maps are configured.

        None is what tells the runner to pass the raw category through instead of
        replacing every unmapped one with the ``unknown`` sentinel.
        """
        return {entry.name: entry.category for entry in self.maps} if self.maps else None

    @property
    def included_categories(self) -> set[str] | None:
        """Categories to keep, or None when no filter is configured (keep everything)."""
        return set(self.include_categories) if self.include_categories else None


class MftecmdOptions(BaseModel):
    """``mftecmd`` block: the optional MFTECmd switches (design ch.5)."""

    model_config = ConfigDict(extra="forbid")

    recover_slack: bool = False
    dos_names: bool = False


class OfficeVbaOptions(BaseModel):
    """``office_vba`` block: the bounds on the child process that reads one Office file (design ch.10.18)."""

    model_config = ConfigDict(extra="forbid")

    max_memory_mb: int = Field(default=1024, ge=256)
    timeout_seconds: int = Field(default=60, ge=1)


class RunnerConfig(BaseModel):
    """Runner mapping entry defined in config.yaml capabilities."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    class_name: str = Field(alias="class")
    os: list[HostOS]
    #: Platforms AtoAmi itself may run this runner on; None means any. A
    #: separate axis from ``os``, which is the analyzed host's (design ch.5「実行環境による選択」).
    run_on: list[HostOS] | None = None
    enabled: bool = True

    #: Runner-specific option blocks. Declared here rather than left to an untyped
    #: mapping so load_runtime_config() rejects a malformed block up front; digging them
    #: out at execution time silently fell back to defaults instead (design ch.5).
    volatility: VolatilityOptions | None = None
    pstrings: PstringsOptions | None = None
    memprocfs: MemProcFSOptions | None = None
    recmd: RecmdOptions | None = None
    mftecmd: MftecmdOptions | None = None
    office_vba: OfficeVbaOptions | None = None

    @field_validator("class_name")
    @classmethod
    def _class_name_must_not_be_empty(cls, value: str) -> str:
        if not value.strip():
            msg = "E_CONFIG_CAPABILITIES_INVALID: runner class must be a non-empty string"
            raise ValueError(msg)
        return value.strip()

    @field_validator("os")
    @classmethod
    def _os_must_not_be_empty(cls, value: list[HostOS]) -> list[HostOS]:
        if not value:
            msg = "E_CONFIG_CAPABILITIES_INVALID: runner os must contain at least one value"
            raise ValueError(msg)
        return value

    @field_validator("run_on")
    @classmethod
    def _run_on_must_not_be_empty(cls, value: list[HostOS] | None) -> list[HostOS] | None:
        # An empty list would select the runner nowhere; omitting the key is how to say "anywhere".
        if value is not None and not value:
            msg = "E_CONFIG_CAPABILITIES_INVALID: runner run_on must contain at least one value when given"
            raise ValueError(msg)
        return value

    @property
    def runner_name(self) -> str:
        """Return the configured runner identifier."""
        return self.class_name

    def runs_on(self, platform: HostOS | None) -> bool:
        """Whether ``run_on`` admits the platform AtoAmi is running on."""
        return self.run_on is None or platform in self.run_on


#: The runner every MemProcFS capability uses (docs/design/08-runner-contract.md, the MemProcFS Runner section).
MEMPROCFS_RUNNER = "atoami.runners.memory.memprocfs.MemProcFSRunner"

#: ``sys.platform`` values that name a ``run_on`` platform (design ch.5「実行環境による選択」).
_EXECUTION_PLATFORMS = {"win32": HostOS.WINDOWS, "linux": HostOS.LINUX}


def current_platform() -> HostOS | None:
    """The ``run_on`` value this process runs on, or None on a platform no value names."""
    return _EXECUTION_PLATFORMS.get(sys.platform)


class CapabilityConfig(BaseModel):
    """Capability mapping entry defined in config.yaml capabilities."""

    model_config = ConfigDict(extra="forbid")

    artifact_types: list[ArtifactType]
    runners: list[RunnerConfig]

    @field_validator("artifact_types")
    @classmethod
    def _artifact_types_must_not_be_empty(cls, value: list[ArtifactType]) -> list[ArtifactType]:
        if not value:
            msg = "E_CONFIG_CAPABILITIES_INVALID: capability artifact_types must not be empty"
            raise ValueError(msg)
        return value

    @field_validator("runners")
    @classmethod
    def _runners_must_not_be_empty(cls, value: list[RunnerConfig]) -> list[RunnerConfig]:
        if not value:
            msg = "E_CONFIG_CAPABILITIES_INVALID: capability runners must not be empty"
            raise ValueError(msg)
        return value


class CapabilityMappingConfig(BaseModel):
    """Capability-to-runner mapping section of the runtime config."""

    model_config = ConfigDict(extra="forbid")

    capabilities: dict[Capability, CapabilityConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _memory_runner_os_must_match_the_catalog(self) -> Self:
        """A memory capability's runner entry names the one OS the plugin catalog declares for it (design ch.5).

        The plugins a capability runs are the catalog's, and they belong to one OS namespace, so an entry for
        another OS could only fail when it ran.
        """
        catalog = load_catalog()
        for capability, config in self.capabilities.items():
            if capability.value not in catalog.names:
                continue
            expected = catalog.capability(capability.value).os
            for runner in config.runners:
                if {host_os.value for host_os in runner.os} != {expected}:
                    msg = (
                        f"E_CONFIG_CAPABILITIES_INVALID: {capability.value} runs {expected} plugins, "
                        f"but its runner entry has os={[host_os.value for host_os in runner.os]}"
                    )
                    raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _memprocfs_options_must_be_the_same_in_every_entry(self) -> Self:
        """Forensic mode runs once per artifact for all the MemProcFS capabilities, so their entries cannot disagree (design ch.5)."""
        values = {
            (options.timeout_seconds, options.accept_elastic_license_2_0)
            for config in self.capabilities.values()
            for runner in config.runners
            if runner.class_name == MEMPROCFS_RUNNER
            for options in [runner.memprocfs or MemProcFSOptions()]
        }
        if len(values) > 1:
            msg = (
                "E_CONFIG_CAPABILITIES_INVALID: the memprocfs block must have the same values in every MemProcFSRunner entry, "
                "because forensic mode runs once per artifact for all of them"
            )
            raise ValueError(msg)
        return self


class OutputsConfig(BaseModel):
    """``outputs`` section of config.yaml."""

    model_config = ConfigDict(extra="forbid")

    export_normalized_json: bool = DEFAULT_EXPORT_NORMALIZED_JSON


class ConcurrencyConfig(BaseModel):
    """``concurrency`` section of config.yaml.

    ``max_workers`` is kept as written and resolved by :func:`parse_max_workers`,
    so ``auto`` and the CPU-count clamp stay in one place.
    """

    model_config = ConfigDict(extra="forbid")

    max_workers: Any = DEFAULT_MAX_WORKERS


class RuntimeConfig(CapabilityMappingConfig):
    """The whole of config.yaml, parsed once.

    Subclasses :class:`CapabilityMappingConfig` so the scheduler and resolver keep
    taking the narrower mapping type while the CLI loads the file a single time.
    """

    outputs: OutputsConfig = Field(default_factory=OutputsConfig)
    concurrency: ConcurrencyConfig = Field(default_factory=ConcurrencyConfig)

    @property
    def export_normalized_json(self) -> bool:
        """Whether the normalized.json compatibility export is enabled."""
        return self.outputs.export_normalized_json

    @property
    def max_workers(self) -> int:
        """Resolved worker count (``auto`` expanded, clamped to the CPU count)."""
        return parse_max_workers(self.concurrency.max_workers, error_prefix="E_CONFIG_CONCURRENCY_INVALID")


#: Bind addresses that keep the HTTP transport reachable only from this host.
#: ``0.0.0.0`` and ``::`` are deliberately absent: they are wildcards, not loopback.
LOOPBACK_BIND_ADDRESSES = frozenset({"127.0.0.1", "::1", "localhost"})

#: Schemes an Origin may use. Anything else (``file``, ``data``, an extension scheme)
#: is refused rather than compared, because those origins have no loopback meaning.
ORIGIN_SCHEMES = frozenset({"http", "https"})

#: ``scheme://host[:port]`` with no path, query, fragment or userinfo. An Origin that
#: carries any of those is malformed, and a malformed entry silently matching nothing
#: -- or everything -- is the failure this rejects.
_ORIGIN_PATTERN = re.compile(
    r"^(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]*)://(?P<host>\[[0-9A-Fa-f:]+\]|[A-Za-z0-9.\-]+)(?::(?P<port>\d{1,5}))?$",
)

#: ``host[:port]`` for a Host header value, same host vocabulary as an Origin.
_HOST_PATTERN = re.compile(r"^(?P<host>\[[0-9A-Fa-f:]+\]|[A-Za-z0-9.\-]+)(?::(?P<port>\d{1,5}))?$")


def _is_loopback_host(host: str) -> bool:
    """Return whether ``host`` names this machine, accepting the bracketed IPv6 form."""
    return host.strip().removeprefix("[").removesuffix("]").casefold() in LOOPBACK_BIND_ADDRESSES


class McpHttpConfig(BaseModel):
    """``mcp.http`` section; applies only when ``transport`` is ``http``.

    ``host`` is restricted to loopback because the HTTP surface carries evidence
    reads, external ad-hoc parsing and the state-changing start/cancel tools while
    authentication is still a placeholder (docs/mcp/01-api-overview.md). A remote
    bind without an authenticated caller identity publishes forensic evidence, so
    the refusal belongs at config load rather than at the first request.

    Binding to loopback only says "reachable from this machine". It does not say
    "reachable only by the investigator": a browser on the same host can be aimed at
    the port by DNS rebinding. ``allowed_origins`` and ``allowed_hosts`` are what
    close that, so both are validated here rather than trusted as free-form strings.
    """

    model_config = ConfigDict(extra="forbid")

    host: str = "127.0.0.1"
    port: int = 8765
    allowed_origins: list[str] = Field(default_factory=lambda: ["http://127.0.0.1:8765", "http://localhost:8765"])
    allowed_hosts: list[str] = Field(default_factory=lambda: ["127.0.0.1:8765", "localhost:8765"])


class McpQueryConfig(BaseModel):
    """``mcp.query`` section.

    The limits are deliberately smaller than the CLI/API contract (ch.11) because tool
    results land directly in the model's context.
    """

    model_config = ConfigDict(extra="forbid")

    default_limit: int = 20
    max_limit: int = 100
    #: ``None`` means ``min(1024, max_value_chars)``, so a configuration that only lowers ``max_value_chars`` keeps loading (ADR-0192).
    default_value_chars: int | None = Field(default=None, ge=1)
    max_value_chars: int = Field(default=65536, ge=1)
    #: ``None`` means ``min(100, max_array_items)`` (ADR-0205), as ``default_value_chars`` does.
    default_array_items: int | None = Field(default=None, ge=1, strict=True)
    max_array_items: int = Field(default=10000, ge=1, strict=True)
    #: The most characters a ``query_records``, ``query_by_intent`` or ``get_adhoc_result`` response holds before its page ends (ADR-0203).
    max_response_chars: int = Field(default=40000, ge=1, strict=True)
    #: The largest ``where`` a query takes, in bytes of its compact UTF-8 JSON (ADR-0223).
    max_where_bytes: int = Field(default=1048576, ge=1, strict=True)

    @model_validator(mode="after")
    def _default_within_maximum(self) -> McpQueryConfig:
        if self.default_value_chars is not None and self.default_value_chars > self.max_value_chars:
            message = "mcp.query.default_value_chars must not exceed mcp.query.max_value_chars"
            raise ValueError(message)
        if self.default_array_items is not None and self.default_array_items > self.max_array_items:
            message = "mcp.query.default_array_items must not exceed mcp.query.max_array_items"
            raise ValueError(message)
        return self

    @property
    def effective_default_value_chars(self) -> int:
        return self.default_value_chars if self.default_value_chars is not None else min(1024, self.max_value_chars)

    @property
    def effective_default_array_items(self) -> int:
        return self.default_array_items if self.default_array_items is not None else min(100, self.max_array_items)


class McpSummarizeConfig(BaseModel):
    """``mcp.summarize`` section: ``summarize_records``'s default source and its group cap."""

    model_config = ConfigDict(extra="forbid")

    primary_source: dict[Capability, str] = Field(default_factory=dict)
    #: Merged groups one request may hold before E_QUERY_TOO_MANY_GROUPS. Ordering by
    #: count keeps every merged group in memory, so this bounds what the server holds and
    #: returns; each store's GROUP BY has already run by the time it is checked.
    max_groups: int = Field(default=10000, ge=1)


class McpEvidenceSearchConfig(BaseModel):
    """``mcp.evidence_access.search`` limits."""

    model_config = ConfigDict(extra="forbid")

    max_scan_bytes: int = 1073741824
    max_matches: int = 200
    #: The longest ``pattern`` (a literal or a regular expression) ``search_strings`` accepts. A literal also needs at least three characters.
    max_pattern_length: int = Field(default=256, ge=3)
    #: The deadline of one ``search_strings`` call (``E_EVIDENCE_SEARCH_TIMEOUT``).
    timeout_seconds: float = Field(default=30.0, gt=0)


class McpEvidenceAccessConfig(BaseModel):
    """``mcp.evidence_access`` section (docs/mcp/06-evidence-access.md)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    max_read_bytes: int = 1048576
    max_hex_bytes: int = 65536
    max_hexdump_bytes: int = 16384
    search: McpEvidenceSearchConfig = Field(default_factory=McpEvidenceSearchConfig)


class McpAdhocRegistryConfig(BaseModel):
    """``mcp.adhoc.registry`` section; needs the analysis run's RECmd conditions (``tools.recmd``, and ``tools.dotnet`` for a ``.dll``); the OS does not decide."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    timeout_seconds: int = 120
    #: ``None`` means ``min(100, max_rows)``, so a configuration that only lowers ``max_rows`` keeps loading (ADR-0191).
    default_rows: int | None = Field(default=None, ge=1)
    max_rows: int = Field(default=1000, ge=1)
    #: ``None`` means ``min(256, max_value_chars)``.
    default_value_chars: int | None = Field(default=None, ge=1)
    max_value_chars: int = Field(default=65536, ge=1)

    @model_validator(mode="after")
    def _defaults_within_maxima(self) -> McpAdhocRegistryConfig:
        for default, ceiling in (("default_rows", "max_rows"), ("default_value_chars", "max_value_chars")):
            value = getattr(self, default)
            if value is not None and value > getattr(self, ceiling):
                message = f"mcp.adhoc.registry.{default} must not exceed mcp.adhoc.registry.{ceiling}"
                raise ValueError(message)
        return self

    @property
    def effective_default_rows(self) -> int:
        return self.default_rows if self.default_rows is not None else min(100, self.max_rows)

    @property
    def effective_default_value_chars(self) -> int:
        return self.default_value_chars if self.default_value_chars is not None else min(256, self.max_value_chars)


class McpAdhocMemoryConfig(BaseModel):
    """``mcp.adhoc.memory`` section; the ad-hoc Volatility job's limits (docs/design/05-configuration.md)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    timeout_seconds: int = Field(default=3600, gt=0)
    max_rows: int = Field(default=1_000_000, gt=0)
    max_concurrent: int = Field(default=2, ge=1)
    dump_max_bytes: int = Field(default=4 * 1024**3, ge=1)


class McpAdhocFilesConfig(BaseModel):
    """``mcp.adhoc.files`` section; what every job that reads one file of an artifact shares (docs/design/05-configuration.md)."""

    model_config = ConfigDict(extra="forbid")

    #: Running and waiting-to-start jobs per case, counted apart from the Volatility jobs.
    max_concurrent: int = Field(default=4, ge=1)


class McpAdhocRefsConfig(BaseModel):
    """``mcp.adhoc.refs`` section; the bound on a value an ``input_ref`` points at (docs/design/05-configuration.md)."""

    model_config = ConfigDict(extra="forbid")

    #: The most bytes of one referenced value; a larger one ends the job as ``E_ADHOC_REF_INVALID`` (``too_large``).
    max_bytes: int = Field(default=64 * 1024 * 1024, ge=1)


class McpAdhocYaraConfig(BaseModel):
    """``mcp.adhoc.yara`` section; the ``yara_x.scan`` job's switch and limits (docs/design/05-configuration.md)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    timeout_seconds: int = Field(default=600, ge=1)
    max_rows: int = Field(default=100_000, ge=1)
    #: The operator's rule sets: a name -> the path of a rule file or a directory of them. :func:`load_mcp_config` makes a relative path absolute.
    rule_sets: dict[str, str] = Field(default_factory=dict)

    @field_validator("rule_sets")
    @classmethod
    def _rule_sets_are_names_of_paths(cls, value: dict[str, str]) -> dict[str, str]:
        for name, path in value.items():
            problem = yara_rule_sets.configuration_problem(name, path)
            if problem is not None:
                raise ValueError(problem)
        return value


class McpAdhocDieConfig(BaseModel):
    """``mcp.adhoc.die`` section; the ``die.scan`` and ``die.entropy`` jobs' switch and limits (docs/design/05-configuration.md)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    timeout_seconds: int = Field(default=120, ge=1)
    max_rows: int = Field(default=10_000, ge=1)


class McpAdhocCapaConfig(BaseModel):
    """``mcp.adhoc.capa`` section; the ``capa.scan`` job's switch and limits (docs/design/05-configuration.md). One job takes minutes and over 1 GB."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    timeout_seconds: int = Field(default=1800, ge=1)
    max_rows: int = Field(default=100_000, ge=1)


class McpAdhocFlossConfig(BaseModel):
    """``mcp.adhoc.floss`` section; the ``floss.strings`` job's switch and limits (docs/design/05-configuration.md). One job takes minutes and over 1 GB."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    timeout_seconds: int = Field(default=1800, ge=1)
    max_rows: int = Field(default=1_000_000, ge=1)


class McpAdhocCyberchefConfig(BaseModel):
    """``mcp.adhoc.cyberchef`` section; the ``cyberchef.bake`` job's switch and limits (docs/design/05-configuration.md, ADR-0183)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    timeout_seconds: int = Field(default=120, ge=1)
    max_rows: int = Field(default=100_000, ge=1)
    #: A value passed in the request, a range of an evidence file, the output of one job, and the recipe as JSON.
    max_input_bytes: int = Field(default=65536, ge=1)
    max_file_bytes: int = Field(default=268435456, ge=1)
    max_output_bytes: int = Field(default=268435456, ge=1)
    max_recipe_bytes: int = Field(default=16384, ge=1)
    #: The Node.js process's memory (Linux ``RLIMIT_DATA``, Windows a job object); the V8 heap gets half. Below about 570 MiB
    #: Node.js cannot start (V8 cannot reserve its code range), so the floor is 1024 (ADR-0183; re-measured on Node.js v26.15.0: 560 MiB fails, 576 starts).
    max_memory_mb: int = Field(default=4096, ge=1024)
    #: The items of an output that is a list of files (``Unzip``, ``Untar``), counting directories and items whose names cannot be written.
    max_output_files: int = Field(default=10_000, ge=1)


#: The least ``max_memory_mb`` speakeasy starts under on Linux (measured with speakeasy 2.2.0: 2048 fails, 2304 and up run; 2.1.0 needed 2560; the floor keeps its margin).
LINUX_SPEAKEASY_MEMORY_FLOOR_MB = 3072


class McpAdhocSpeakeasyConfig(BaseModel):
    """``mcp.adhoc.speakeasy`` section; the ``speakeasy.emulate`` jobs' switch and limits (docs/design/05-configuration.md, ADR-0200)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    #: The process's time (it is stopped past it) and the emulation's own (``--limits-total-time``, so that speakeasy writes its report first).
    timeout_seconds: int = Field(default=300, ge=1)
    emulation_seconds: int = Field(default=120, ge=1)
    max_rows: int = Field(default=100_000, ge=1)
    #: The process's memory (Linux ``RLIMIT_DATA``, Windows a job object): the sample decides how much the emulator allocates. Unicorn reserves a large
    #: private region that ``RLIMIT_DATA`` counts though it is never touched, so on Linux 2048 MiB cannot start it and the floor is 3072 there; Windows
    #: limits committed memory and measured nothing, so it keeps the general floor of 512 (ADR-0200).
    max_memory_mb: int = Field(default=4096, ge=512)
    #: What a derivation inflates and reads in all (one budget), the largest report and zip directory and manifest read, and the zip's items.
    max_output_bytes: int = Field(default=268435456, ge=1)
    max_report_bytes: int = Field(default=268435456, ge=1)
    max_output_files: int = Field(default=10_000, ge=1)

    @model_validator(mode="after")
    def _linux_limit_leaves_room_for_unicorns_reservation(self) -> McpAdhocSpeakeasyConfig:
        if sys.platform.startswith("linux") and self.max_memory_mb < LINUX_SPEAKEASY_MEMORY_FLOOR_MB:
            msg = (
                f"mcp.adhoc.speakeasy.max_memory_mb must be at least {LINUX_SPEAKEASY_MEMORY_FLOOR_MB} on Linux: Unicorn reserves a large region "
                "that RLIMIT_DATA counts, and speakeasy cannot start under less (its real use is about 150 MB)"
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _emulation_ends_before_the_process_is_stopped(self) -> McpAdhocSpeakeasyConfig:
        if self.emulation_seconds >= self.timeout_seconds:
            msg = "mcp.adhoc.speakeasy.emulation_seconds must be less than timeout_seconds, so that speakeasy writes its report before the process is stopped"
            raise ValueError(msg)
        return self


class McpAdhocCarveConfig(BaseModel):
    """``mcp.adhoc.carve`` section; the ``carve.range`` job's switch and its byte bound (docs/design/05-configuration.md). It runs no external tool."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    max_bytes: int = Field(default=4 * 1024**3, ge=1)


class McpAdhocEvtxConfig(BaseModel):
    """``mcp.adhoc.evtx`` section; the ``evtx_dump.records`` job's switch and limits (docs/design/05-configuration.md)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    timeout_seconds: int = Field(default=600, ge=1)
    max_rows: int = Field(default=100_000, ge=1)


class McpAdhocSevenzipConfig(BaseModel):
    """``mcp.adhoc.sevenzip`` section; the ``sevenzip.*`` jobs' switch and limits (docs/design/05-configuration.md, ADR-0224)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    timeout_seconds: int = Field(default=1800, ge=1)
    max_rows: int = Field(default=100_000, ge=1)
    #: The items one extraction may take, and the bytes it may write (a derivation's ``max_bytes`` default and bound).
    max_output_files: int = Field(default=10_000, ge=1)
    max_output_bytes: int = Field(default=4294967296, ge=1)
    #: The 7-Zip process's memory, set as ``mcp.adhoc.cyberchef.max_memory_mb`` is: the archive decides the dictionary's size.
    max_memory_mb: int = Field(default=4096, ge=64)


class McpAdhocOutlookConfig(BaseModel):
    """``mcp.adhoc.outlook`` section; the ``outlook.attachment`` job's switch and limits (docs/design/05-configuration.md, ADR-0309)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    timeout_seconds: int = Field(default=1800, ge=1)
    max_rows: int = Field(default=1, ge=1)
    #: All the attachments of one file, which are written before the requested one is picked.
    max_output_bytes: int = Field(default=4294967296, ge=1)


class McpAdhocPrefetchConfig(BaseModel):
    """``mcp.adhoc.prefetch`` section; the ``prefetch.*`` jobs' switch and limits (docs/design/05-configuration.md). It runs no external tool."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    timeout_seconds: int = Field(default=600, ge=1)
    max_rows: int = Field(default=100_000, ge=1)


class McpAdhocConfig(BaseModel):
    """``mcp.adhoc`` section."""

    model_config = ConfigDict(extra="forbid")

    registry: McpAdhocRegistryConfig = Field(default_factory=McpAdhocRegistryConfig)
    memory: McpAdhocMemoryConfig = Field(default_factory=McpAdhocMemoryConfig)
    files: McpAdhocFilesConfig = Field(default_factory=McpAdhocFilesConfig)
    refs: McpAdhocRefsConfig = Field(default_factory=McpAdhocRefsConfig)
    yara: McpAdhocYaraConfig = Field(default_factory=McpAdhocYaraConfig)
    die: McpAdhocDieConfig = Field(default_factory=McpAdhocDieConfig)
    capa: McpAdhocCapaConfig = Field(default_factory=McpAdhocCapaConfig)
    floss: McpAdhocFlossConfig = Field(default_factory=McpAdhocFlossConfig)
    cyberchef: McpAdhocCyberchefConfig = Field(default_factory=McpAdhocCyberchefConfig)
    speakeasy: McpAdhocSpeakeasyConfig = Field(default_factory=McpAdhocSpeakeasyConfig)
    sevenzip: McpAdhocSevenzipConfig = Field(default_factory=McpAdhocSevenzipConfig)
    outlook: McpAdhocOutlookConfig = Field(default_factory=McpAdhocOutlookConfig)
    carve: McpAdhocCarveConfig = Field(default_factory=McpAdhocCarveConfig)
    evtx: McpAdhocEvtxConfig = Field(default_factory=McpAdhocEvtxConfig)
    prefetch: McpAdhocPrefetchConfig = Field(default_factory=McpAdhocPrefetchConfig)


class McpAccessLogConfig(BaseModel):
    """``mcp.access_log`` section (design ch.3.7)."""

    model_config = ConfigDict(extra="forbid")

    level: Literal["off", "evidence", "all"] = "evidence"
    max_bytes: int = 268435456


class McpServerConfig(BaseModel):
    """``mcp`` section of config/mcp.yaml."""

    model_config = ConfigDict(extra="forbid")

    transport: Literal["stdio", "http"] = "stdio"
    http: McpHttpConfig = Field(default_factory=McpHttpConfig)
    cases_dir: Path = Path("cases")
    query: McpQueryConfig = Field(default_factory=McpQueryConfig)
    primary_source: dict[Capability, str] = Field(default_factory=dict)
    summarize: McpSummarizeConfig = Field(default_factory=McpSummarizeConfig)
    evidence_access: McpEvidenceAccessConfig = Field(default_factory=McpEvidenceAccessConfig)
    adhoc: McpAdhocConfig = Field(default_factory=McpAdhocConfig)
    access_log: McpAccessLogConfig = Field(default_factory=McpAccessLogConfig)

    @property
    def host_is_loopback(self) -> bool:
        """Whether the HTTP bind address keeps the server reachable from this host only."""
        return self.http.host.strip().casefold() in LOOPBACK_BIND_ADDRESSES


class McpIntentConfig(BaseModel):
    """One ``intents`` entry: what ``list_intents`` returns and ``query_by_intent`` resolves.

    An entity is in scope when its tag set contains every tag in ``required_tags``
    (docs/mcp/02-query-contract.md「解決アルゴリズム」).
    """

    model_config = ConfigDict(extra="forbid")

    description: str
    required_tags: list[str] = Field(min_length=1)


class McpConfig(BaseModel):
    """The whole of config/mcp.yaml: server behaviour, intents and the tags they resolve over.

    Read only by ``mcp`` and ``validate-config``; the analysis pipeline never loads
    this file, so changes here require no re-analysis (design ch.5).

    Typing ``capability_tags`` by :class:`Capability` is what enforces V3: a tag keyed
    on a capability that does not exist is rejected rather than silently ignored.
    """

    model_config = ConfigDict(extra="forbid")

    mcp: McpServerConfig = Field(default_factory=McpServerConfig)
    intents: dict[str, McpIntentConfig] = Field(default_factory=dict)
    capability_tags: dict[Capability, list[str]] = Field(default_factory=dict)
    registry_category_tags: dict[str, list[str]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _intents_resolve_to_something(self) -> McpConfig:
        """V7: some capability or registry category carries every required tag.

        The check is the resolution rule itself (docs/mcp/02-query-contract.md
        「解決アルゴリズム」): an entity is in scope only when its tag set contains all of
        ``required_tags``. Checking each tag against the union of all tags is not enough --
        ``[execution, user_activity]`` passes that when one tag sits on ``vol_windows_processes``
        and the other on ``lnk_access``, and resolves to nothing. Such an intent always
        returns zero records, which reads as "no evidence of that activity" -- the same
        silent false absence a misspelled filter would produce (design ch.5).
        """
        entity_tags = [{tag.casefold() for tag in tags} for tags in self.capability_tags.values()]
        entity_tags += [{tag.casefold() for tag in tags} for tags in self.registry_category_tags.values()]
        for name, intent in self.intents.items():
            required = {tag.casefold() for tag in intent.required_tags}
            if not any(required <= tags for tags in entity_tags):
                msg = f"intents.{name}.required_tags {sorted(intent.required_tags)} are not all carried by any one capability or registry category"
                raise ValueError(msg)
        return self


def _resolve_config_path(config_path: Path | str | None, *, default_path: Path) -> Path:
    if config_path is None:
        return default_path

    return config_path if isinstance(config_path, Path) else Path(config_path)


def _load_yaml_dict(
    path: Path,
    *,
    missing_error: str,
    allow_missing: bool = False,
    missing_hint: str | None = None,
) -> dict[str, Any]:
    if not path.exists() or not path.is_file():
        if allow_missing:
            return {}
        msg = f"{missing_error}: config file not found: {path}"
        if missing_hint:
            msg = f"{msg}. {missing_hint}"
        raise FileNotFoundError(msg)

    try:
        loaded = load_yaml(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        msg = f"E_CONFIG_FILE_INVALID: cannot parse config file {path}: {exc}"
        raise ValueError(msg) from exc

    # An empty file legitimately means "no settings"; anything else that is not a
    # mapping is a mistake that must not be silently reduced to defaults (5章).
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        msg = f"E_CONFIG_FILE_INVALID: config file must contain a mapping: {path}"
        raise TypeError(msg)
    return loaded


def _extract_tools_mapping(loaded: dict[str, Any]) -> dict[str, Any] | None:
    raw_tools = loaded.get("tools")
    if isinstance(raw_tools, dict):
        return raw_tools

    # Support dedicated tools config that may contain direct key/value entries.
    if loaded and all(isinstance(key, str) and isinstance(value, str) for key, value in loaded.items()):
        return loaded

    return None


def _resolve_auto_max_workers() -> int:
    cpu_count = _cpu_worker_limit()
    worker_base = cpu_count - 1
    return min(max(1, worker_base), MAX_WORKERS_UPPER_BOUND)


def _cpu_worker_limit() -> int:
    cpu_count = os.cpu_count()
    return 1 if cpu_count is None else max(1, cpu_count)


def _clamp_explicit_max_workers(requested: int) -> int:
    return min(requested, _cpu_worker_limit())


def parse_max_workers(value: int | str | None, *, error_prefix: str) -> int:
    """Parse max_workers from int or string value.

    Accepts:
    - auto
    - integer >= 1
    """
    err = f"{error_prefix}: max_workers must be 'auto' or integer >= 1"
    if isinstance(value, bool):
        raise TypeError(err)

    if isinstance(value, int):
        if value >= 1:
            return _clamp_explicit_max_workers(value)
        raise ValueError(err)

    if isinstance(value, str):
        text = value.strip().lower()
        if text == MAX_WORKERS_AUTO:
            return _resolve_auto_max_workers()
        if text.isdigit():
            parsed = int(text)
            if parsed >= 1:
                return _clamp_explicit_max_workers(parsed)

    raise ValueError(err)


#: How a missing ``config/tools.yaml`` is repaired: it is written per machine, not shipped (ADR-0114).
#: The guidance names the flags and the target file instead of quoting one runnable command: a raw path
#: cannot be embedded into a command every shell reads correctly (spaces, Windows separators), and
#: ``install`` needs a selection, so the tools choice is spelled out too.
_TOOLS_INSTALL_HINT = "Recover it with atoami setup-tools install, selecting tools with --all or --tool NAME and passing --tools-config for this file"


def load_tool_path(
    config_path: Path | str | None,
    tool_key: str,
    missing_error: str,
) -> Path:
    """Load tool path from config/tools.yaml."""
    path = _resolve_config_path(config_path, default_path=DEFAULT_TOOLS_CONFIG_PATH)
    loaded = _load_yaml_dict(path, missing_error="E_CONFIG_FILE_NOT_FOUND", missing_hint=_TOOLS_INSTALL_HINT)
    tools = _extract_tools_mapping(loaded)
    if not isinstance(tools, dict):
        msg = missing_error
        raise TypeError(msg)

    value = tools.get(tool_key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(missing_error)
    return Path(value)


def _iter_recmd_blocks(capability_mapping: CapabilityMappingConfig) -> Iterator[RecmdOptions]:
    """Yield every ``recmd`` block configured on a runner entry."""
    for capability_config in capability_mapping.capabilities.values():
        for runner in capability_config.runners:
            if runner.recmd is not None:
                yield runner.recmd


def recmd_map_categories(capability_mapping: CapabilityMappingConfig) -> set[str]:
    """Return every ``category`` reachable through ``recmd.maps[].category``.

    This is the reference vocabulary that both ``recmd.include_categories`` (V1) and
    ``registry_category_tags`` (V2) are checked against.
    """
    categories = {entry.category for recmd_config in _iter_recmd_blocks(capability_mapping) for entry in recmd_config.maps or ()}
    return categories - {UNKNOWN_CATEGORY}


def validate_recmd_categories(capability_mapping: CapabilityMappingConfig) -> None:
    """V1: every ``recmd.include_categories`` value must be produced by some map.

    Containment rather than equality: narrowing ``include_categories`` below ``maps`` is a
    supported way to suppress noisy categories (design ch.5). Only the reverse — naming a
    category no map emits — is dead config, and it silently yields zero records.
    """
    map_categories = recmd_map_categories(capability_mapping)
    for recmd_config in _iter_recmd_blocks(capability_mapping):
        include_categories = recmd_config.included_categories
        if include_categories is None:
            continue
        orphaned = include_categories - map_categories - {UNKNOWN_CATEGORY}
        if orphaned:
            msg = (
                f"E_CONFIG_RECMD_CATEGORIES_MISMATCH: recmd.include_categories names categories absent from recmd.maps[].category: {sorted(orphaned)}"
            )
            raise ValueError(msg)


def validate_runner_classes(capability_mapping: CapabilityMappingConfig) -> None:
    """V5: every ``runners[].class`` must name a runner in the runner registry.

    The registry (``atoami.runners.catalog``) is what makes a configured
    class name executable: it carries the class, the tool key it needs and the raw
    output it owns. A name absent from it resolves into tasks the scheduler then
    refuses to start, so a typo in ``class:`` surfaced only after the case had been
    locked and its artifacts hashed. Rejecting it here moves that to the moment the
    config is read (design ch.5).

    Disabled runners are checked too: ``enabled: false`` says "do not run this", not
    "this does not exist", and a name that names nothing is a typo either way.
    """
    declared = {runner.class_name for capability in capability_mapping.capabilities.values() for runner in capability.runners}
    unknown = sorted(declared - set(RUNNER_DISPATCH_TABLE))
    if unknown:
        msg = f"E_CONFIG_RUNNER_NOT_IMPLEMENTED: capabilities.<capability>.runners[].class is not registered in the runner registry: {unknown}"
        raise ValueError(msg)


def validate_category_tags(capability_mapping: CapabilityMappingConfig, mcp_config: McpConfig) -> None:
    """V2: ``registry_category_tags`` keys must equal ``recmd.maps[].category``.

    Spans config.yaml and mcp.yaml, so it runs only where both are loaded (``mcp``
    startup and ``validate-config``). A missing key makes that category unreachable through
    ``query_by_intent``; a surplus key indexes a category no map emits.
    """
    map_categories = recmd_map_categories(capability_mapping)
    tag_categories = set(mcp_config.registry_category_tags) - {UNKNOWN_CATEGORY}
    missing = map_categories - tag_categories
    surplus = tag_categories - map_categories
    if missing or surplus:
        msg = (
            "E_CONFIG_CATEGORY_TAGS_MISMATCH: registry_category_tags does not match "
            f"recmd.maps[].category (missing: {sorted(missing)}, surplus: {sorted(surplus)})"
        )
        raise ValueError(msg)


def validate_http_bind(mcp_config: McpConfig) -> None:
    """V6: reject a non-loopback HTTP bind while remote security is unimplemented.

    The Streamable HTTP surface exposes evidence reads, external ad-hoc parsing,
    forced reanalysis, extraction and cancellation. HTTP authentication is still a
    placeholder, so a single ``--host 0.0.0.0`` makes all of that reachable without
    an authenticated caller. Failing closed here means the mistake cannot be made by
    configuration alone; the remote model has to be built first
    (docs/mcp/01-api-overview.md「リモート対応の前提条件」).

    An empty ``allowed_origins`` is rejected rather than read as "allow every
    origin": a browser-hosted client on the same machine can otherwise be steered at
    a loopback server by DNS rebinding, and an empty allowlist is the one value an
    operator might write meaning "not configured yet".
    """
    if not mcp_config.mcp.host_is_loopback:
        msg = (
            f"E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN: mcp.http.host must be one of "
            f"{sorted(LOOPBACK_BIND_ADDRESSES)} while remote authentication is unimplemented "
            f"(got {mcp_config.mcp.http.host!r})"
        )
        raise ValueError(msg)

    if not mcp_config.mcp.http.allowed_origins:
        msg = "E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN: mcp.http.allowed_origins must not be empty"
        raise ValueError(msg)

    for origin in mcp_config.mcp.http.allowed_origins:
        _reject_unsafe_origin(origin)

    if not mcp_config.mcp.http.allowed_hosts:
        msg = "E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN: mcp.http.allowed_hosts must not be empty"
        raise ValueError(msg)

    for value in mcp_config.mcp.http.allowed_hosts:
        _reject_unsafe_host(value)


def _reject_unsafe_origin(origin: str) -> None:
    """Reject an Origin entry that would disable the protection it is meant to provide.

    A non-empty ``allowed_origins`` was already required, but "non-empty" and "safe"
    are different properties: ``*`` and ``null`` are both non-empty and both mean
    "accept anyone". So is an origin naming a host this server is not reachable at,
    which matches nothing and leaves the operator believing a rule is in force.
    """
    match = _ORIGIN_PATTERN.match(origin.strip())
    if match is None:
        msg = (
            f"E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN: mcp.http.allowed_origins entry is not a bare "
            f"scheme://host[:port] origin (got {origin!r}); wildcard and 'null' origins are not accepted"
        )
        raise ValueError(msg)

    scheme = match.group("scheme").casefold()
    if scheme not in ORIGIN_SCHEMES:
        msg = f"E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN: mcp.http.allowed_origins entry uses scheme {scheme!r}; expected one of {sorted(ORIGIN_SCHEMES)}"
        raise ValueError(msg)

    if not _is_loopback_host(match.group("host")):
        msg = (
            f"E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN: mcp.http.allowed_origins entry names the non-loopback "
            f"host {match.group('host')!r}; the server is only reachable on {sorted(LOOPBACK_BIND_ADDRESSES)}"
        )
        raise ValueError(msg)


def _reject_unsafe_host(value: str) -> None:
    """Reject a Host header value that is malformed or names a non-loopback host."""
    match = _HOST_PATTERN.match(value.strip())
    if match is None:
        msg = f"E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN: mcp.http.allowed_hosts entry is not a bare host[:port] (got {value!r})"
        raise ValueError(msg)

    if not _is_loopback_host(match.group("host")):
        msg = (
            f"E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN: mcp.http.allowed_hosts entry names the non-loopback "
            f"host {match.group('host')!r}; the server is only reachable on {sorted(LOOPBACK_BIND_ADDRESSES)}"
        )
        raise ValueError(msg)


def _describe_rejected_fields(exc: ValidationError) -> str:
    """Render the full path of every field pydantic rejected (design ch.5).

    The CLI prints ``str()`` of the ValueError raised from here and nothing else, so a
    path left behind in ``__cause__`` reaches no one. Location is what the operator
    cannot infer for an unknown key: ``mftecmd.recover_slak`` is indistinguishable from
    a correct file until the message names where it sits.
    """
    return "; ".join(f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}" for error in exc.errors())


def load_runtime_config(config_path: Path | str | None) -> RuntimeConfig:
    """Load and validate the whole runtime config (capabilities, outputs, concurrency)."""
    path = _resolve_config_path(config_path, default_path=DEFAULT_RUNTIME_CONFIG_PATH)
    loaded = _load_yaml_dict(path, missing_error="E_CONFIG_FILE_NOT_FOUND")
    try:
        runtime_config = RuntimeConfig.model_validate(loaded)
    except ValidationError as exc:
        msg = f"E_CONFIG_CAPABILITIES_INVALID: invalid capabilities config: {_describe_rejected_fields(exc)}"
        raise ValueError(msg) from exc

    validate_recmd_categories(runtime_config)
    validate_runner_classes(runtime_config)
    return runtime_config


def load_mcp_config(config_path: Path | str | None) -> McpConfig:
    """Load and validate config/mcp.yaml (MCP server settings and intent-resolution tags).

    Does not run V2: that comparison needs config.yaml as well, so callers that hold both
    invoke :func:`validate_category_tags` explicitly. V6 runs here because it reads only
    this file, so every caller -- ``mcp`` and ``validate-config`` alike -- fails
    closed on a remote bind without wiring the check separately.
    """
    path = _resolve_config_path(config_path, default_path=DEFAULT_MCP_CONFIG_PATH)
    loaded = _load_yaml_dict(path, missing_error="E_CONFIG_FILE_NOT_FOUND")
    try:
        mcp_config = McpConfig.model_validate(loaded)
    except ValidationError as exc:
        msg = f"E_CONFIG_MCP_INVALID: invalid mcp config: {_describe_rejected_fields(exc)}"
        raise ValueError(msg) from exc

    validate_http_bind(mcp_config)
    # A relative path is read from the directory of mcp.yaml, so the server finds the rules wherever it is started from.
    yara = mcp_config.mcp.adhoc.yara
    yara.rule_sets = {name: str((path.parent / value).absolute()) for name, value in yara.rule_sets.items()}
    return mcp_config


def save_tool_paths(
    config_path: Path | str,
    tool_paths: Mapping[str, Path | str],
) -> None:
    """Upsert every ``tools.<key>`` in one replacement of config/tools.yaml.

    **This function is the atomic boundary for a tool execution's records**
    (11.1節「冪等性と安全性」). The whole mapping is composed in memory and made visible
    by a single rename, so no caller can observe part of a group: either every key in
    ``tool_paths`` is recorded or none is, and a failure anywhere here leaves the file
    exactly as it was. Writing the keys one file at a time let an earlier key survive a
    later failure, recording an installation that was then rolled back.
    """
    path = config_path if isinstance(config_path, Path) else Path(config_path)
    loaded = _load_yaml_dict(path, missing_error="E_CONFIG_FILE_NOT_FOUND", allow_missing=True)
    current_tools = _extract_tools_mapping(loaded)
    tools = dict(current_tools) if isinstance(current_tools, dict) else {}

    for tool_key, tool_path in tool_paths.items():
        normalized_path = tool_path if isinstance(tool_path, Path) else Path(tool_path)
        tools[tool_key] = normalized_path.as_posix()

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp_path.write_text(
            yaml.safe_dump({"tools": tools}, sort_keys=False, allow_unicode=False, width=math.inf),
            encoding="utf-8",
            newline="\n",
        )
        replace_with_retry(tmp_path, path)
    except BaseException as exc:
        # The rename is what publishes the group; until it succeeds the live file still
        # holds the previous records. Removing the draft keeps a failed write from
        # leaving a file beside the config that looks like one -- but deleting it can
        # fail too, and that must not replace the failure the caller is being told
        # about. The draft is then kept and named instead (11.1節「冪等性と安全性」).
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError as cleanup_error:
            exc.add_note(
                f"E_CONFIG_FILE_INVALID: could not remove the unpublished draft {tmp_path}: {cleanup_error}. "
                f"{path} still holds the previous records; the draft has to be removed by hand.",
            )
        raise


def save_tool_path(
    config_path: Path | str,
    tool_key: str,
    tool_path: Path | str,
) -> None:
    """Upsert tools.<tool_key> in config/tools.yaml."""
    save_tool_paths(config_path, {tool_key: tool_path})
