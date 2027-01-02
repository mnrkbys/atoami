# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The registry of every runner the pipeline can dispatch to.

One entry per runner, naming the class, the ``config/tools.yaml`` key it needs, and
the raw output it owns. ``config.yaml`` selects a runner by the same identifier, so
this module is what makes a configured ``class:`` value executable: config validation
rejects a name absent from here (5章「設定整合の検証」), and the scheduler resolves a
task through it (docs/design/07-job-scheduler.md「設定整合エラー」).

Entries name their class as a string and import it on first use. The registry is read
during config loading, and every runner module reached eagerly from here would be a
module ``atoami.config`` pulls in -- including the two that import
``atoami.config`` itself.
"""

from __future__ import annotations

import importlib
import os
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from atoami.runners.base import BaseRunner
    from atoami.vocabulary import ArtifactType

__all__ = ["RUNNER_DISPATCH_TABLE", "RunnerDispatchSpec", "runner_accepted_artifact_types", "runner_input_refusal"]


@cache
def _import_runner_class(runner_name: str) -> type[BaseRunner]:
    """Import the runner class one registry entry names.

    Cached because a task process resolves the same entry for every task it runs, and
    ``validate-config`` walks the whole registry.
    """
    module_name, _, class_name = runner_name.rpartition(".")
    return getattr(importlib.import_module(module_name), class_name)


@dataclass(frozen=True, slots=True)
class RunnerDispatchSpec:
    """Static dispatch metadata for one runner identifier.

    The missing-tool failure is derived, not restated: every tool key maps onto one
    ``E_CONFIG_TOOL_*_REQUIRED`` wording, and spelling it out by hand is what lets an
    entry name one runner while reporting another one's tool.
    """

    #: The ``class:`` value in config.yaml that selects this runner: the class's own
    #: import path, which is also the ``_source`` ``BaseRunner`` stamps onto every
    #: record it writes. ``test_dispatch_table_key_is_the_source_each_runner_stamps``
    #: holds the two spellings together.
    runner_name: str
    #: Key in ``config/tools.yaml``, or None for runners that drive no external tool
    #: (``BodyfileTimelineRunner`` parses an already-materialized bodyfile).
    required_tool_key: str | None
    #: Cleared before the runner executes, relative to the capability directory.
    raw_output_paths: tuple[str, ...] = ()

    @property
    def runner_class(self) -> type[BaseRunner]:
        """The runner class itself, imported on first access."""
        return _import_runner_class(self.runner_name)

    @property
    def missing_tool_error_code(self) -> str:
        """Code reported when the required tool path is unset; empty when none is required.

        Callers check ``required_tool_key`` first: a runner driving no external tool
        cannot be missing one.
        """
        return "" if self.required_tool_key is None else f"E_CONFIG_TOOL_{self.required_tool_key.upper()}_REQUIRED"

    @property
    def missing_tool_error(self) -> str:
        """Failure naming the ``config/tools.yaml`` setting to fill in (docs/design/07)."""
        if self.required_tool_key is None:
            return ""
        return f"{self.missing_tool_error_code}: config.tools.{self.required_tool_key} is required"


#: Every runner the scheduler can dispatch to, keyed by its config.yaml identifier.
#: Positional fields are: runner identifier, config/tools.yaml key (None when the
#: runner drives no external tool), raw output paths cleared before each run.
RUNNER_DISPATCH_TABLE: dict[str, RunnerDispatchSpec] = {
    spec.runner_name: spec
    for spec in (
        RunnerDispatchSpec("atoami.runners.memory.volatility.VolatilityRunner", "volatility3", ("raw/volatility",)),
        RunnerDispatchSpec("atoami.runners.memory.memprocfs.MemProcFSRunner", "memprocfs", ("raw/memprocfs",)),
        # The TSVs it publishes carry a name of their own each run, so it names them itself (``RunContext.raw_output_paths``) and
        # nothing of its output is cleared before it runs (docs/design/08-runner-contract.md「rawの公開」).
        RunnerDispatchSpec("atoami.runners.strings.pstrings.PstringsRunner", "pstrings"),
        RunnerDispatchSpec("atoami.runners.evtx.hayabusa.HayabusaRunner", "hayabusa", ("raw/hayabusa", "raw/hayabusa/hayabusa_timeline.jsonl")),
        RunnerDispatchSpec("atoami.runners.prefetch.scca.SccaPrefetchRunner", None, ("raw/scca",)),
        RunnerDispatchSpec("atoami.runners.evtx.evtx_dump.EvtxDumpRunner", "evtx_dump", ("raw/evtx_dump",)),
        RunnerDispatchSpec("atoami.runners.evtx.log_coverage.EvtxLogCoverageRunner", "evtx_dump", ("raw/evtx_dump",)),
        RunnerDispatchSpec("atoami.runners.lnk.lecmd.LECmdRunner", "lecmd", ("raw/lecmd",)),
        RunnerDispatchSpec("atoami.runners.jumplist.jlecmd.JLECmdRunner", "jlecmd", ("raw/jlecmd",)),
        RunnerDispatchSpec("atoami.runners.registry.recmd.RECmdRunner", "recmd", ("raw/recmd",)),
        RunnerDispatchSpec("atoami.runners.registry.amcache_parser.AmcacheParserRunner", "amcache_parser", ("raw/amcache_parser",)),
        RunnerDispatchSpec("atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner", "amcache_parser", ("raw/amcache_parser",)),
        RunnerDispatchSpec("atoami.runners.disk.mftecmd.MFTECmdRunner", "mftecmd", ("raw/mftecmd",)),
        RunnerDispatchSpec("atoami.runners.disk.usn_journal.UsnJournalRunner", None),
        RunnerDispatchSpec("atoami.runners.disk.ntfs_logfile.runners.LogFileRecordsRunner", None),
        RunnerDispatchSpec("atoami.runners.disk.ntfs_logfile.runners.LogFileEventsRunner", None),
        RunnerDispatchSpec("atoami.runners.disk.ntfs_logfile.runners.LogFileUsnRunner", None),
        RunnerDispatchSpec("atoami.runners.disk.sds.SdsDescriptorRunner", None),
        RunnerDispatchSpec("atoami.runners.disk.sds.SdsAceRunner", None),
        RunnerDispatchSpec("atoami.runners.disk.bodyfile_timeline.BodyfileTimelineRunner", None),
        RunnerDispatchSpec("atoami.runners.disk.boot_sector.VolumeInfoRunner", None),
        RunnerDispatchSpec("atoami.runners.wmi.dissect_cim.DissectCimRunner", None, ("raw/dissect_cim",)),
        RunnerDispatchSpec("atoami.runners.wmi.ccm_rua.CcmRecentlyUsedAppsRunner", None, ("raw/dissect_cim",)),
        RunnerDispatchSpec("atoami.runners.appcompat.recentfilecache.RecentFileCacheRunner", None),
        RunnerDispatchSpec("atoami.runners.recycle_bin.recycle_bin.RecycleBinRunner", None),
        RunnerDispatchSpec("atoami.runners.juntei.juntei.ScheduledTasksRunner", "juntei", ("raw/juntei",)),
        RunnerDispatchSpec("atoami.runners.juntei.juntei.DefenderLogsRunner", "juntei", ("raw/juntei",)),
        RunnerDispatchSpec("atoami.runners.juntei.juntei.PcaRunner", "juntei", ("raw/juntei",)),
        RunnerDispatchSpec("atoami.runners.juntei.outlook.OutlookItemsRunner", "juntei", ("raw/juntei",)),
        RunnerDispatchSpec("atoami.runners.juntei.outlook.OutlookAttachmentsRunner", "juntei", ("raw/juntei",)),
        RunnerDispatchSpec("atoami.runners.juntei.juntei.PowerShellHistoryRunner", "juntei", ("raw/juntei",)),
        RunnerDispatchSpec("atoami.runners.juntei.juntei.SearchIndexRunner", "juntei", ("raw/juntei",)),
        RunnerDispatchSpec("atoami.runners.juntei.juntei.ActivityTimelineRunner", "juntei", ("raw/juntei",)),
        RunnerDispatchSpec("atoami.runners.juntei.juntei.CryptnetUrlCacheRunner", "juntei", ("raw/juntei",)),
        RunnerDispatchSpec("atoami.runners.juntei.juntei.WebAccessLogsRunner", "juntei", ("raw/juntei",)),
        # Its sheets are published like the string tables of pstrings: it names them itself and nothing is cleared before it runs.
        RunnerDispatchSpec("atoami.runners.juntei.rdp_cache.RdpCacheTilesRunner", "juntei"),
        RunnerDispatchSpec("atoami.runners.juntei.rdp_ocr.RdpCacheTextRunner", "juntei"),
        RunnerDispatchSpec("atoami.runners.juntei.remote_access.RemoteAccessLogsRunner", "juntei", ("raw/juntei",)),
        RunnerDispatchSpec("atoami.runners.onedrive.sync.OneDriveItemsRunner", None),
        RunnerDispatchSpec("atoami.runners.onedrive.sync.OneDriveDeletionsRunner", None),
        RunnerDispatchSpec("atoami.runners.onedrive.logs.OneDriveLogsRunner", None),
        RunnerDispatchSpec("atoami.runners.bits.bits.BitsJobsRunner", None),
        RunnerDispatchSpec("atoami.runners.office.vba.OfficeVbaRunner", None),
        RunnerDispatchSpec("atoami.runners.notifications.wpn.WindowsNotificationsRunner", None),
        RunnerDispatchSpec("atoami.runners.notifications.wpn.WindowsRemovedNotificationsRunner", None),
        RunnerDispatchSpec("atoami.runners.registry.shellbags.ShellBagRunner", None),
        RunnerDispatchSpec("atoami.runners.srum.srum.SrumRunner", None),
        RunnerDispatchSpec("atoami.runners.srum.srum.SrumChildTableRunner", None),
        RunnerDispatchSpec("atoami.runners.browser.browser.BrowserRunner", None),
        RunnerDispatchSpec("atoami.runners.browser.browser.BrowserChildTableRunner", None),
        RunnerDispatchSpec("atoami.runners.ual.ual.UalRunner", None),
        RunnerDispatchSpec("atoami.runners.ual.ual.UalChildTableRunner", None),
    )
}


_VOLATILITY_RUNNER = "atoami.runners.memory.volatility.VolatilityRunner"

#: Why a ``vol_*`` task of a hibernation main image is not run (docs/design/06「休止状態の主イメージによるVolatilityのskip」).
HIBERNATION_SKIP_REASON = "E_TOOL_PLUGIN_UNSUPPORTED: Volatility 3 cannot read a hibernation file; the mpfs_* capabilities analyze this memory_dir"


def runner_input_refusal(runner_name: str, artifact_path: Path, swap_files: Mapping[str, str] | None) -> str | None:
    """Why a runner cannot read this input, where that is known before it is run; ``None`` when it is to be run.

    The resolver asks, so that a task that is not run neither requires its tool nor has the tool started for its version.
    It asks before the inputs are verified, so nothing outside the artifact is read to answer: an image whose links lead
    out of it is left to the runner and the verification.
    """
    if runner_name != _VOLATILITY_RUNNER:
        return None
    from atoami.runners.memory.inputs import has_hibernation_main_image  # noqa: PLC0415 -- config loading imports this module

    def inside(path: Path) -> Path:
        real = Path(os.path.realpath(path))
        if not real.is_relative_to(os.path.realpath(artifact_path)):
            msg = f"E_EVIDENCE_PATH_INVALID: {path.name} leads out of the artifact"
            raise ValueError(msg)
        return real

    try:
        hibernation = has_hibernation_main_image(artifact_path, swap_files=swap_files, resolve=inside)
    except ValueError:
        return None
    return HIBERNATION_SKIP_REASON if hibernation else None


@cache
def runner_accepted_artifact_types() -> dict[str, frozenset[ArtifactType]]:
    """What each registered runner accepts, keyed by its config.yaml identifier.

    The resolver picks runners by artifact type as well as by OS, and it takes this
    as data rather than reaching for the registry itself: chapter 6 keeps knowledge of
    the dispatch table on the scheduler's side of the boundary, and importing it from
    ``core.resolver`` would be a cycle besides.

    Reading it imports every runner class, so it is built on first use and cached.
    ``enabled`` is not consulted: a capability whose runners are all disabled must
    still reach the resolver's ``E_NO_ENABLED_RUNNER``, which cannot happen if the
    disabled ones are missing from the mapping entirely.
    """
    return {name: frozenset(spec.runner_class.supported_artifact_types) for name, spec in RUNNER_DISPATCH_TABLE.items()}
