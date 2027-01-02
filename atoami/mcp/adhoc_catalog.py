# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The tool catalog of the ad-hoc jobs (docs/mcp/06-evidence-access.md「アドホックジョブのツールカタログ」, ADR-0164).

One declaration is one job kind plus one tool name; the same name may be declared for both kinds
(``windows.memmap.Memmap``), each with its own arguments. The argument allowlists stay where their validation lives
(:mod:`atoami.runners.memory.adhoc`); this module is the single place that says which tool each job kind
may run, so ``start_adhoc_analysis`` and ``start_adhoc_derivation`` read only their own kind's declarations.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from atoami.mcp import adhoc_notes
from atoami.runners.files import capa, carve, cyberchef, die, evtx, floss, outlook_attachment, pe_info, prefetch, sevenzip, speakeasy, yara_x
from atoami.runners.memory import memprocfs_owner, memprocfs_regions, memprocfs_yara
from atoami.runners.memory.adhoc import DUMP_PLUGINS, PLUGINS
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Mapping

    from atoami.runners.memory.adhoc import ArgSpec


#: The job kinds, named by the ``operation`` the operation log and ``get_operation_status`` know a job by.
ANALYSIS = "adhoc_analysis"
DERIVATION = "adhoc_derivation"

#: The types a derivation does not read a file of (06章「対象」): a disk image holds none, and a memory image is read by the Volatility tools.
DERIVATION_REFUSED_TYPES = ("disk_image", "memory_dir")
#: The artifact types a derivation reads one file of: every other type, extracted artifacts included (ADR-0201).
DERIVATION_INPUT_TYPES = tuple(item.value for item in ArtifactType if item.value not in DERIVATION_REFUSED_TYPES)


class InputUnit(StrEnum):
    """What a job reads: the artifact as a whole (a ``memory_dir``) or one file inside it (docs/mcp/06-evidence-access.md「ファイルを対象にする解析」)."""

    ARTIFACT = "artifact"
    FILE = "file"


@dataclass(frozen=True, slots=True)
class AdhocTool:
    """One catalog declaration: a tool a job kind may run, what it reads, its argument allowlist and, for an analysis, its columns.

    ``artifact_type`` is the one type the tool accepts; ``None`` is any artifact that holds files but a ``disk_image``
    (a file tool). ``columns`` is empty for a tool whose output names its own (Volatility). ``external_tool`` is the key the
    external tool has in ``tools.yaml`` and in the access log, and ``display_name`` is what a result names it as.
    """

    kind: str
    name: str
    artifact_type: ArtifactType | None
    args: Mapping[str, ArgSpec]
    input_unit: InputUnit = InputUnit.ARTIFACT
    columns: tuple[tuple[str, str], ...] = ()
    external_tool: str = "volatility3"
    display_name: str = "Volatility 3"
    #: The ``mcp.adhoc`` section holding the tool's switch and limits.
    config_section: str | None = None
    #: The artifact types a tool accepts when it is not the one ``artifact_type`` or any that holds files (``None``).
    accepted_artifact_types: tuple[str, ...] | None = None
    #: A file tool that also takes a directory of the artifact, or all of it (``path`` a directory, or left out).
    reads_directories: bool = False
    #: ``False`` for a tool the worker runs itself, with no ``tools.yaml`` path to resolve (``prefetch.*``, ``carve.range``).
    runs_program: bool = True
    #: Whether the job needs the ``memory_dir``'s Volatility warm-up to be current (``requires_analysis`` of ``list_adhoc_tools``): the Volatility
    #: tools do, ``memprocfs.*`` read the image themselves and do not.
    requires_warmup: bool = True

    @property
    def usage(self) -> str:
        """What the tool takes: its ``args`` and how its input is given (07章, ADR-0312)."""
        text = (adhoc_notes.ANALYSIS_USAGE if self.kind == ANALYSIS else adhoc_notes.DERIVATION_USAGE)[self.name]
        return f"{text}（`*` の付く引数は必須）" if "*（" in text else text  # noqa: RUF001

    @property
    def result_notes(self) -> str | None:
        """How to read what the tool returned or wrote; ``None`` for a tool with nothing to add."""
        return (adhoc_notes.ANALYSIS_NOTES if self.kind == ANALYSIS else adhoc_notes.DERIVATION_NOTES).get(self.name)


CATALOG: tuple[AdhocTool, ...] = (
    *(AdhocTool(ANALYSIS, name, ArtifactType.MEMORY_DIR, specs, config_section="memory") for name, specs in PLUGINS.items()),
    AdhocTool(
        ANALYSIS,
        memprocfs_yara.TOOL,
        ArtifactType.MEMORY_DIR,
        memprocfs_yara.ARGS,
        columns=memprocfs_yara.COLUMNS,
        external_tool=memprocfs_yara.TOOLS_KEY,
        display_name=memprocfs_yara.DISPLAY_NAME,
        config_section="memory",
        requires_warmup=False,
    ),
    AdhocTool(
        ANALYSIS,
        memprocfs_owner.TOOL,
        ArtifactType.MEMORY_DIR,
        memprocfs_owner.ARGS,
        columns=memprocfs_owner.COLUMNS,
        external_tool=memprocfs_owner.TOOLS_KEY,
        display_name=memprocfs_owner.DISPLAY_NAME,
        config_section="memory",
        requires_warmup=False,
    ),
    AdhocTool(
        ANALYSIS,
        memprocfs_regions.PE_HEADERS_TOOL,
        ArtifactType.MEMORY_DIR,
        memprocfs_regions.PE_HEADERS_ARGS,
        columns=memprocfs_regions.PE_HEADERS_COLUMNS,
        external_tool=memprocfs_regions.TOOLS_KEY,
        display_name=memprocfs_regions.DISPLAY_NAME,
        config_section="memory",
        requires_warmup=False,
    ),
    AdhocTool(
        ANALYSIS,
        yara_x.SCAN_TOOL,
        None,
        yara_x.ARGS,
        input_unit=InputUnit.FILE,
        columns=yara_x.COLUMNS,
        external_tool=yara_x.TOOLS_KEY,
        display_name=yara_x.DISPLAY_NAME,
        config_section="yara",
        reads_directories=True,
    ),
    *(
        AdhocTool(
            ANALYSIS,
            tool,
            None,
            {},
            input_unit=InputUnit.FILE,
            columns=pe_info.COLUMNS[tool],
            external_tool=pe_info.TOOLS_KEY,
            display_name=pe_info.DISPLAY_NAME,
            config_section="yara",
        )
        for tool in pe_info.TOOLS
    ),
    *(
        AdhocTool(
            ANALYSIS,
            tool,
            None,
            {},
            input_unit=InputUnit.FILE,
            columns=die.COLUMNS[tool],
            external_tool=die.TOOLS_KEY,
            display_name=die.DISPLAY_NAME,
            config_section="die",
        )
        for tool in die.TOOLS
    ),
    AdhocTool(
        ANALYSIS,
        capa.TOOL,
        None,
        capa.ARGS,
        input_unit=InputUnit.FILE,
        columns=capa.COLUMNS,
        external_tool=capa.TOOLS_KEY,
        display_name=capa.DISPLAY_NAME,
        config_section="capa",
    ),
    AdhocTool(
        ANALYSIS,
        floss.TOOL,
        None,
        floss.ARGS,
        input_unit=InputUnit.FILE,
        columns=floss.COLUMNS,
        external_tool=floss.TOOLS_KEY,
        display_name=floss.DISPLAY_NAME,
        config_section="floss",
    ),
    AdhocTool(
        ANALYSIS,
        evtx.TOOL,
        None,
        {},
        input_unit=InputUnit.FILE,
        columns=evtx.COLUMNS,
        external_tool=evtx.TOOLS_KEY,
        display_name=evtx.DISPLAY_NAME,
        config_section="evtx",
        reads_directories=True,
    ),
    *(
        AdhocTool(
            ANALYSIS,
            tool,
            None,
            {},
            input_unit=InputUnit.FILE,
            columns=prefetch.COLUMNS[tool],
            external_tool=prefetch.TOOLS_KEY,
            display_name=prefetch.DISPLAY_NAME,
            config_section="prefetch",
            reads_directories=True,
            runs_program=False,
        )
        for tool in prefetch.TOOLS
    ),
    AdhocTool(
        ANALYSIS,
        cyberchef.TOOL,
        None,
        cyberchef.ARGS,
        input_unit=InputUnit.FILE,
        columns=cyberchef.ANALYSIS_COLUMNS,
        external_tool=cyberchef.TOOLS_KEY,
        display_name=cyberchef.DISPLAY_NAME,
        config_section="cyberchef",
    ),
    AdhocTool(
        ANALYSIS,
        sevenzip.LIST_TOOL,
        None,
        sevenzip.LIST_ARGS,
        input_unit=InputUnit.FILE,
        columns=sevenzip.COLUMNS,
        external_tool=sevenzip.TOOLS_KEY,
        display_name=sevenzip.DISPLAY_NAME,
        config_section="sevenzip",
    ),
    AdhocTool(
        ANALYSIS,
        speakeasy.TOOL,
        None,
        speakeasy.ARGS,
        input_unit=InputUnit.FILE,
        columns=speakeasy.COLUMNS,
        external_tool=speakeasy.TOOLS_KEY,
        display_name=speakeasy.DISPLAY_NAME,
        config_section="speakeasy",
    ),
    *(AdhocTool(DERIVATION, name, ArtifactType.MEMORY_DIR, specs, config_section="memory") for name, specs in DUMP_PLUGINS.items()),
    AdhocTool(
        DERIVATION,
        memprocfs_regions.VAD_DUMP_TOOL,
        ArtifactType.MEMORY_DIR,
        memprocfs_regions.VAD_DUMP_ARGS,
        columns=memprocfs_regions.VAD_DUMP_COLUMNS,
        external_tool=memprocfs_regions.TOOLS_KEY,
        display_name=memprocfs_regions.DISPLAY_NAME,
        config_section="memory",
        requires_warmup=False,
    ),
    AdhocTool(
        DERIVATION,
        carve.TOOL,
        None,
        carve.ARGS,
        input_unit=InputUnit.FILE,
        columns=carve.COLUMNS,
        external_tool=carve.TOOLS_KEY,
        display_name=carve.DISPLAY_NAME,
        config_section="carve",
        accepted_artifact_types=DERIVATION_INPUT_TYPES,
    ),
    AdhocTool(
        DERIVATION,
        cyberchef.TOOL,
        None,
        cyberchef.ARGS,
        input_unit=InputUnit.FILE,
        columns=cyberchef.DERIVATION_COLUMNS,
        external_tool=cyberchef.TOOLS_KEY,
        display_name=cyberchef.DISPLAY_NAME,
        config_section="cyberchef",
        accepted_artifact_types=DERIVATION_INPUT_TYPES,
    ),
    AdhocTool(
        DERIVATION,
        sevenzip.EXTRACT_TOOL,
        None,
        sevenzip.EXTRACT_ARGS,
        input_unit=InputUnit.FILE,
        columns=sevenzip.DERIVATION_COLUMNS,
        external_tool=sevenzip.TOOLS_KEY,
        display_name=sevenzip.DISPLAY_NAME,
        config_section="sevenzip",
        accepted_artifact_types=DERIVATION_INPUT_TYPES,
    ),
    AdhocTool(
        DERIVATION,
        outlook_attachment.TOOL,
        None,
        outlook_attachment.ARGS,
        input_unit=InputUnit.FILE,
        columns=outlook_attachment.DERIVATION_COLUMNS,
        external_tool=outlook_attachment.TOOLS_KEY,
        display_name=outlook_attachment.DISPLAY_NAME,
        config_section="outlook",
        accepted_artifact_types=DERIVATION_INPUT_TYPES,
    ),
    AdhocTool(
        DERIVATION,
        speakeasy.TOOL,
        None,
        speakeasy.ARGS,
        input_unit=InputUnit.FILE,
        columns=speakeasy.DERIVATION_COLUMNS,
        external_tool=speakeasy.TOOLS_KEY,
        display_name=speakeasy.DISPLAY_NAME,
        config_section="speakeasy",
        accepted_artifact_types=DERIVATION_INPUT_TYPES,
    ),
)


def declaration(kind: str, name: object) -> AdhocTool | None:
    """The declaration of ``name`` for ``kind``, or ``None`` when the kind declares no such tool."""
    return next((tool for tool in CATALOG if tool.kind == kind and tool.name == name), None)


def is_file_job(job: Mapping[str, Any]) -> bool:
    """Whether a stored ``job.json`` is a job that reads one file of an artifact, which its tool's declaration decides.

    The concurrency limit a job counts against follows from this: file jobs and Volatility jobs are counted apart.
    """
    tool = declaration(str(job.get("operation")), job.get("tool"))
    return tool is not None and tool.input_unit is InputUnit.FILE


def all_tool_names() -> list[str]:
    """Every tool name the catalog declares, once, in declaration order (a name declared for both kinds, as ``windows.memmap.Memmap`` is, appears once)."""
    return list(dict.fromkeys(declaration.name for declaration in CATALOG))


def tool_names(kind: str) -> list[str]:
    """The tool names declared for ``kind``, in declaration order: the ``tool`` enumeration of its MCP tool."""
    return [declaration.name for declaration in CATALOG if declaration.kind == kind]
