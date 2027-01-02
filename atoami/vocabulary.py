# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The vocabularies the whole pipeline names things with (design ch.3.2.1).

Each of these enums is defined here exactly once. ``config.py``, ``extract.profile``
and ``runners.schema`` all need to name these values, and none of them needs the
case-manifest module that would otherwise own them, so keeping the definitions in
``core.case`` would force those modules to import YAML I/O, hashing and manifest
canonicalization to get at an enum.

This module imports nothing from the package, which is what makes it safe to import
from anywhere -- including ``runners.schema``, whose freedom from ``core`` is part of
the runner import contract (ch.8). ``atomic_io`` sits outside ``core`` for the same
reason.
"""

from __future__ import annotations

from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import IO


try:  # libyaml's C loader parses the catalogs several times faster than the pure-Python
    # parser, and every CLI start and every spawned task child re-parses them at import
    # (docs/design/03-data-model.md 3.2.1); the fallback keeps libyaml-less installs working.
    _SAFE_LOADER: type[yaml.CSafeLoader | yaml.SafeLoader] = yaml.CSafeLoader
except AttributeError:  # pragma: no cover -- only where libyaml is not installed
    _SAFE_LOADER = yaml.SafeLoader


def load_yaml(stream: str | IO[str]) -> Any:  # noqa: ANN401 -- a YAML document is dynamic; each caller narrows the shape it reads
    """Parse YAML text or an open text stream with a safe loader, preferring libyaml.

    The single YAML read entry of the package: every catalog or config YAML the package
    reads comes through here, so the loader preference is applied everywhere at once.
    """
    return yaml.load(stream, Loader=_SAFE_LOADER)  # noqa: S506 -- _SAFE_LOADER is CSafeLoader/SafeLoader, both safe


@cache
def catalog_document(path: Path) -> Any:  # noqa: ANN401 -- a catalog document is dynamic; each consumer narrows the part it reads
    """The parsed YAML of a package catalog, shared so each file is parsed once per process.

    The enum members below and the catalog loaders in ``runners`` read the same files, and every CLI
    start and spawned task child pays for them at import (docs/design/03-data-model.md 3.2.1); the
    parsed document is treated as read-only by every consumer.
    """
    with path.open(encoding="utf-8") as stream:
        return load_yaml(stream)


class ArtifactType(StrEnum):
    # Memory image plus the files its analysis needs (pagefile.sys, VMware .vmsn),
    # collected into one directory because a runner task receives exactly one
    # artifact_path (docs/design/03-data-model.md §3.1.2).
    MEMORY_DIR = "memory_dir"
    DISK_IMAGE = "disk_image"
    # A collector's output folder: a container like disk_image, which extract reads (docs/design/15 §15.13).
    COLLECTION_DIR = "collection_dir"
    # $MFT / $J / $LogFile / $SDS / $Boot collected together (docs/design/03 §3.1.1).
    # $J and $LogFile cannot be resolved to full paths without the $MFT of the same
    # volume, and a runner task receives exactly one artifact_path, so they have to
    # live in one artifact.
    NTFS_METADATA_DIR = "ntfs_metadata_dir"
    BODYFILE = "bodyfile"
    EVTX_DIR = "evtx_dir"
    REGISTRY_HIVE = "registry_hive"
    REGISTRY_DIR = "registry_dir"
    PREFETCH_DIR = "prefetch_dir"
    LNK_DIR = "lnk_dir"
    JUMPLIST_DIR = "jumplist_dir"
    # Amcache.hve plus its transaction logs (docs/design/03 §3.1.5). AmcacheParser
    # replays the logs from the hive's own directory, and a runner task receives
    # exactly one artifact_path, so the hive alone cannot carry them.
    AMCACHE_DIR = "amcache_dir"
    # OBJECTS.DATA / INDEX.BTR / MAPPING*.MAP collected together (docs/design/03 §3.1.4).
    # None of the three is analysable on its own -- the index resolves through the
    # current mapping into the object store -- so, like ntfs_metadata_dir (§3.1.1),
    # the artifact is the directory rather than any single file.
    WMI_REPOSITORY_DIR = "wmi_repository_dir"
    # $I / INFO2 management files of the Recycle Bin (docs/design/03 §3.1.6) and RecentFileCache.bcf
    # (§3.1.7). Both are read in-house, without an external tool (ADR-0068).
    RECYCLE_BIN_DIR = "recycle_bin_dir"
    # The settings and logs folders of OneDrive (docs/design/03 §3.1.16), read in-house (ADR-0295).
    ONEDRIVE_DIR = "onedrive_dir"
    # The BITS queue and its ESE logs (docs/design/10-normalized-schema.md 10.15), read in-house (ADR-0297).
    BITS_DIR = "bits_dir"
    # The Office files that run at startup (docs/design/10-normalized-schema.md 10.18), read with oletools (ADR-0302).
    OFFICE_MACRO_DIR = "office_macro_dir"
    # The notification databases of the users (docs/design/10-normalized-schema.md 10.20), read in-house (ADR-0304).
    WINDOWS_NOTIFICATION_DIR = "windows_notification_dir"
    # The Program Compatibility Assistant logs of Windows 11 (docs/design/10-normalized-schema.md 10.21), read with Juntei.
    PCA_DIR = "pca_dir"
    # Outlook PST, OST, MSG and OFT files (docs/design/10-normalized-schema.md 10.23), read with Juntei.
    OUTLOOK_DIR = "outlook_dir"
    RECENTFILECACHE_DIR = "recentfilecache_dir"
    SCHEDULED_TASKS_DIR = "scheduled_tasks_dir"
    DEFENDER_LOG_DIR = "defender_log_dir"
    POWERSHELL_HISTORY_DIR = "powershell_history_dir"
    WINDOWS_SEARCH_DIR = "windows_search_dir"
    ACTIVITY_TIMELINE_DIR = "activity_timeline_dir"
    CRYPTNET_URL_CACHE_DIR = "cryptnet_url_cache_dir"
    WEB_LOG_DIR = "web_log_dir"
    # The bitmap caches of the RDP client, kept at their volume-relative paths (docs/design/10 §10.17, ADR-0301).
    RDP_CACHE_DIR = "rdp_cache_dir"
    # The logs of remote access tools and ScreenConnect's user.config, at their volume-relative paths (design 10.22, ADR-0307).
    REMOTE_ACCESS_DIR = "remote_access_dir"
    # SRUDB.dat with its transaction logs (docs/design/03 §3.1.8), read in-house (ADR-0071).
    SRUM_DIR = "srum_dir"
    # The Sum directory of Windows Server (UAL): year databases, SystemIdentity.mdb and their logs (docs/design/03 §3.1.9).
    UAL_DIR = "ual_dir"
    FILE_COLLECTION = "file_collection"
    # Files Volatility wrote from a memory_dir for start_adhoc_derivation (docs/design/03 §3.1.10). Derived: only a dump job registers it.
    DERIVED_FILES = "derived_files"
    # A user's browser directories (Chromium-based User Data, Firefox), kept at their paths below the user's home
    # (docs/design/03 §3.1.11). Read in-house (ADR-0093).
    BROWSER_DIR = "browser_dir"
    # The DPAPI and CNG key files of one Windows volume, kept at their volume-relative paths (docs/design/03 §3.1.12, ADR-0120).
    # Support only: no capability lists it, and with --secrets the Scheduler reads it to decrypt the same host's browser_dir.
    WINDOWS_DPAPI_DIR = "windows_dpapi_dir"
    # The strings of the NTFS free clusters of one volume, as pstrings TSVs (docs/design/03 §3.1.13, ADR-0156).
    # Derived: only extract's generate target registers it. Reference-only, like derived_files.
    UNALLOCATED_STRINGS = "unallocated_strings"


class HostOS(StrEnum):
    WINDOWS = "windows"
    LINUX = "linux"


#: The memory capabilities come from the plugin catalog rather than from a list written here: dozens of
#: names kept in two places drift apart. The catalog is a data file of this package, so reading it keeps the
#: rule that this module imports no Python module of the package (docs/design/03-data-model.md 3.2.1).
MEMORY_CATALOG_PATH = Path(__file__).parent / "runners" / "memory" / "catalog" / "capabilities.yaml"


def memory_capability_name(entry: Mapping[str, Any]) -> str:
    """The capability name of one ``capabilities.yaml`` entry: its ``name``, or ``vol_<os>_<module path>``.

    The module path is the plugin's fully qualified name without the OS namespace and the class
    (``windows.malware.malfind.Malfind`` -> ``vol_windows_malware_malfind``). A module holding several plugins
    needs an explicit ``name`` (docs/design/10-normalized-schema.md 10.1), which the catalog check enforces.
    """
    if entry.get("name"):
        return str(entry["name"])
    os_name, *module, _class = str(entry["plugins"][0]).split(".")
    return "_".join(["vol", os_name, *module])


def memory_catalog_entries() -> list[dict[str, Any]]:
    """The entries of ``capabilities.yaml`` in catalog order."""
    return list(catalog_document(MEMORY_CATALOG_PATH)["capabilities"])


#: The SRUM capabilities come from the table catalog for the same reason (docs/design/03-data-model.md 3.2.1). The
#: two that no known table feeds follow them.
SRUM_CATALOG_PATH = Path(__file__).parent / "runners" / "srum" / "catalog.yaml"


def srum_capability_names() -> list[str]:
    """The capability of each table of ``catalog.yaml`` in catalog order, then ``srum_id_map`` and ``srum_other_records``."""
    tables = catalog_document(SRUM_CATALOG_PATH)["tables"]
    return [*(str(entry["capability"]) for entry in tables), "srum_id_map", "srum_other_records"]


#: The browser capabilities come from their catalog for the same reason (docs/design/03-data-model.md 3.2.1).
BROWSER_CATALOG_PATH = Path(__file__).parent / "runners" / "browser" / "catalog.yaml"


def browser_capability_names() -> list[str]:
    """The capability of each entry of the browser ``catalog.yaml`` in catalog order."""
    return [str(entry["capability"]) for entry in catalog_document(BROWSER_CATALOG_PATH)["capabilities"]]


#: The MemProcFS capabilities come from their catalog for the same reason: one per CSV, named ``mpfs_<csv>`` (docs/design/03-data-model.md 3.2.1, ADR-0208).
MEMPROCFS_CATALOG_PATH = Path(__file__).parent / "runners" / "memory" / "memprocfs_catalog.yaml"


def memprocfs_capability_names() -> list[str]:
    """The capability of each CSV of ``memprocfs_catalog.yaml`` in catalog order."""
    return [f"mpfs_{entry['csv']}" for entry in catalog_document(MEMPROCFS_CATALOG_PATH)["csvs"]]


_MEMORY_MEMBERS = [(memory_capability_name(entry).upper(), memory_capability_name(entry)) for entry in memory_catalog_entries()]

#: What a runner extracts, independent of the artifact it reads (design ch.3.2). The memory members (``vol_*``)
#: come first, in catalog order, then the SRUM members (``srum_*``), the browser members (``chromium_*``, ``firefox_*``) and the MemProcFS members (``mpfs_*``).
Capability = StrEnum(  # type: ignore[misc]  # members are computed from the catalogs, which the functional API accepts but mypy cannot read
    "Capability",
    [
        *_MEMORY_MEMBERS,
        *((name.upper(), name) for name in srum_capability_names()),
        *((name.upper(), name) for name in browser_capability_names()),
        *((name.upper(), name) for name in memprocfs_capability_names()),
        ("EVENT_TIMELINE", "event_timeline"),
        ("EVENT_LOG_COVERAGE", "event_log_coverage"),
        ("REGISTRY_ENTRIES", "registry_entries"),
        ("AMCACHE_FILE_ENTRIES", "amcache_file_entries"),
        ("AMCACHE_DRIVER_BINARIES", "amcache_driver_binaries"),
        ("AMCACHE_DEVICE_CONTAINERS", "amcache_device_containers"),
        ("AMCACHE_DEVICE_PNPS", "amcache_device_pnps"),
        ("AMCACHE_DRIVER_PACKAGES", "amcache_driver_packages"),
        ("WMI_SUBSCRIPTIONS", "wmi_subscriptions"),
        ("CCM_RECENTLY_USED_APPS", "ccm_recently_used_apps"),
        ("PREFETCH_EXECUTION", "prefetch_execution"),
        ("RECENTFILECACHE_ENTRIES", "recentfilecache_entries"),
        ("LNK_ACCESS", "lnk_access"),
        ("JUMPLIST_ACCESS", "jumplist_access"),
        ("SHELLBAG_ACCESS", "shellbag_access"),
        ("RECYCLE_BIN_ENTRIES", "recycle_bin_entries"),
        ("SCHEDULED_TASKS", "scheduled_tasks"),
        ("DEFENDER_LOG_ENTRIES", "defender_log_entries"),
        ("POWERSHELL_HISTORY", "powershell_history"),
        ("ONEDRIVE_ITEMS", "onedrive_items"),
        ("ONEDRIVE_DELETIONS", "onedrive_deletions"),
        ("ONEDRIVE_LOGS", "onedrive_logs"),
        ("BITS_JOBS", "bits_jobs"),
        ("OFFICE_VBA_MODULES", "office_vba_modules"),
        ("WINDOWS_NOTIFICATIONS", "windows_notifications"),
        ("WINDOWS_NOTIFICATIONS_REMOVED", "windows_notifications_removed"),
        ("PCA_ENTRIES", "pca_entries"),
        ("OUTLOOK_ITEMS", "outlook_items"),
        ("OUTLOOK_ATTACHMENTS", "outlook_attachments"),
        ("SEARCH_INDEX_ITEMS", "search_index_items"),
        ("ACTIVITY_TIMELINE", "activity_timeline"),
        ("CRYPTNET_URL_CACHE", "cryptnet_url_cache"),
        ("WEB_ACCESS_LOGS", "web_access_logs"),
        ("RDP_CACHE_TILES", "rdp_cache_tiles"),
        ("RDP_CACHE_TEXT", "rdp_cache_text"),
        ("REMOTE_ACCESS_LOGS", "remote_access_logs"),
        ("FILE_TIMELINE", "file_timeline"),
        ("MFT_ENTRIES", "mft_entries"),
        ("USN_JOURNAL", "usn_journal"),
        ("LOGFILE_TRANSACTIONS", "logfile_transactions"),
        ("LOGFILE_RECORDS", "logfile_records"),
        ("NTFS_SECURITY_DESCRIPTORS", "ntfs_security_descriptors"),
        ("NTFS_SECURITY_ACES", "ntfs_security_aces"),
        ("VOLUME_INFO", "volume_info"),
        ("UAL_CLIENT_ACCESS", "ual_client_access"),
        ("UAL_ROLE_ACCESS", "ual_role_access"),
        ("UAL_DNS", "ual_dns"),
        ("UAL_VIRTUAL_MACHINES", "ual_virtual_machines"),
        ("UAL_SYSTEM_IDENTITY", "ual_system_identity"),
        ("UAL_CHAINED_DATABASES", "ual_chained_databases"),
        ("BINARY_STRINGS", "binary_strings"),
    ],
    module=__name__,
)
