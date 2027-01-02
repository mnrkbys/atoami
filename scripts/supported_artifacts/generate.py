#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Fill the generated tables of ``docs/supported-artifacts.md`` from the configuration and the code.

The capability names, their artifact types, runners, host OS and on/off state come from ``config/config.yaml``; the
extraction targets from ``config/extract_profiles/``; the ad-hoc tools from the catalog the MCP server lists
(``atoami.mcp.adhoc_catalog``). What a capability reads and which tool a runner drives are written below,
and the generator fails on a capability or runner it has no entry for.
"""

import argparse
import re
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from atoami.mcp.adhoc_catalog import CATALOG, DERIVATION, DERIVATION_REFUSED_TYPES

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "supported-artifacts.md"
CONFIG = ROOT / "config" / "config.yaml"
PROFILES = ROOT / "config" / "extract_profiles"

#: The tool each runner drives. "In-house" is a parser of this repository.
RUNNER_TOOLS = {
    "ScheduledTasksRunner": "Juntei",
    "DefenderLogsRunner": "Juntei",
    "PowerShellHistoryRunner": "Juntei",
    "SearchIndexRunner": "Juntei",
    "ActivityTimelineRunner": "Juntei",
    "CryptnetUrlCacheRunner": "Juntei",
    "WebAccessLogsRunner": "Juntei",
    "RdpCacheTilesRunner": "Juntei",
    "RdpCacheTextRunner": "Juntei and Tesseract",
    "RemoteAccessLogsRunner": "Juntei",
    "AmcacheParserChildTableRunner": "AmcacheParser (EZ Tools)",
    "AmcacheParserRunner": "AmcacheParser (EZ Tools)",
    "BodyfileTimelineRunner": "In-house",
    "BrowserChildTableRunner": "In-house",
    "BrowserRunner": "In-house",
    "CcmRecentlyUsedAppsRunner": "In-house",
    "DissectCimRunner": "In-house",
    "EvtxDumpRunner": "evtx_dump",
    "EvtxLogCoverageRunner": "evtx_dump",
    "HayabusaRunner": "Hayabusa",
    "JLECmdRunner": "JLECmd (EZ Tools)",
    "LECmdRunner": "LECmd (EZ Tools)",
    "LogFileEventsRunner": "In-house",
    "LogFileRecordsRunner": "In-house",
    "LogFileUsnRunner": "In-house",
    "MFTECmdRunner": "MFTECmd (EZ Tools)",
    "MemProcFSRunner": "MemProcFS",
    "PstringsRunner": "pstrings",
    "RECmdRunner": "RECmd (EZ Tools)",
    "RecentFileCacheRunner": "In-house",
    "RecycleBinRunner": "In-house",
    "BitsJobsRunner": "In-house",
    "OfficeVbaRunner": "oletools",
    "WindowsNotificationsRunner": "In-house",
    "WindowsRemovedNotificationsRunner": "In-house",
    "PcaRunner": "Juntei",
    "OutlookItemsRunner": "Juntei",
    "OutlookAttachmentsRunner": "Juntei",
    "OneDriveItemsRunner": "In-house",
    "OneDriveDeletionsRunner": "In-house",
    "OneDriveLogsRunner": "In-house",
    "SccaPrefetchRunner": "In-house",
    "SdsAceRunner": "In-house",
    "SdsDescriptorRunner": "In-house",
    "ShellBagRunner": "In-house",
    "SrumChildTableRunner": "In-house",
    "SrumRunner": "In-house",
    "UalChildTableRunner": "In-house",
    "UalRunner": "In-house",
    "UsnJournalRunner": "In-house",
    "VolatilityRunner": "Volatility 3",
    "VolumeInfoRunner": "In-house",
}

#: The runners as the Runner table shows them: the class name -> (row, what the row reads). Runners of one row are one parser or tool
#: split by table layout, or by the analysis machine.
RUNNER_ROWS = {
    "HayabusaRunner": ("Hayabusa", "Event logs, matched against detection rules: one row per match"),
    "EvtxDumpRunner": ("evtx_dump", "Event logs: every event record"),
    "EvtxLogCoverageRunner": ("Event log coverage (in-house, with evtx_dump)", "Event logs: what each file holds"),
    "RECmdRunner": ("RECmd", "Registry hives, through RECmd batches and plugins"),
    "ScheduledTasksRunner": ("Juntei", "Scheduled task definitions, Microsoft Defender logs and PSReadLine history"),
    "DefenderLogsRunner": ("Juntei", "Scheduled task definitions, Microsoft Defender logs and PSReadLine history"),
    "PowerShellHistoryRunner": ("Juntei", "Scheduled task definitions, Microsoft Defender logs and PSReadLine history"),
    "SearchIndexRunner": ("Windows Search index", "Windows Search: `Windows.edb`, `Windows.db` and `Windows-gather.db`"),
    "ActivityTimelineRunner": ("Windows Timeline", "Windows Timeline: `ActivitiesCache.db`"),
    "CryptnetUrlCacheRunner": ("CryptnetUrlCache", "CryptoAPI URL cache: `CryptnetUrlCache` `MetaData` and `Content`"),
    "WebAccessLogsRunner": ("IIS logs", "IIS (W3C) and HTTPERR logs, also gzip-compressed rotations"),
    "RdpCacheTilesRunner": ("RDP bitmap cache", "`Cache????.bin` and `bcache*.bmc` of the RDP client: screen tiles as rows and PNG sheets"),
    "RdpCacheTextRunner": ("RDP bitmap cache text", "The same caches: lines Tesseract reads on the sheets, as inferred leads"),
    "RemoteAccessLogsRunner": (
        "Remote access tools",
        "Logs of AnyDesk, TeamViewer, Splashtop, RustDesk and Atera, and ScreenConnect's `user.config`",
    ),
    "ShellBagRunner": ("ShellBags", "ShellBags of NTUSER.DAT and UsrClass.dat, decoded into shell items"),
    "SccaPrefetchRunner": ("Prefetch", "Prefetch files, including the compressed files of Windows 10 and 11"),
    "RecentFileCacheRunner": ("RecentFileCache", "RecentFileCache.bcf of Windows 7"),
    "LECmdRunner": ("LECmd", "Shortcut (.lnk) files"),
    "JLECmdRunner": ("JLECmd", "Jump Lists"),
    "RecycleBinRunner": ("Recycle Bin", "Recycle Bin `$I` files and INFO2"),
    "BitsJobsRunner": ("BITS jobs", "BITS: `qmgr.db`, its logs and `qmgr*.dat`"),
    "OfficeVbaRunner": ("Office macros", "VBA of the Office files that run at startup, or other Office documents given as `office_macro_dir`"),
    "WindowsNotificationsRunner": ("Windows notifications", "Notification database of each user: `wpndatabase.db`"),
    "WindowsRemovedNotificationsRunner": ("Removed Windows notifications", "The same database, when it has a `-wal` file"),
    "OutlookItemsRunner": ("Outlook mail", "Outlook: PST and OST files of the usual folders, or files given as `outlook_dir`"),
    "OutlookAttachmentsRunner": ("Outlook attachments", "Outlook: the same files"),
    "PcaRunner": ("PCA logs", "Program Compatibility Assistant: `appcompat\\pca` of Windows 11 22H2 and later"),
    "OneDriveItemsRunner": ("OneDrive sync database", "OneDrive: `SyncEngineDatabase.db`"),
    "OneDriveDeletionsRunner": ("OneDrive deletions", "OneDrive: `SafeDelete.db`"),
    "OneDriveLogsRunner": ("OneDrive logs", "OneDrive: activity logs"),
    "AmcacheParserRunner": (
        "AmcacheParser",
        "Amcache.hve, through the AmcacheParser CSVs; the `_Databases_*` and `_OldFormat_*` CSVs stay in the raw output and are not normalized",
    ),
    "AmcacheParserChildTableRunner": (
        "AmcacheParser",
        "Amcache.hve, through the AmcacheParser CSVs; the `_Databases_*` and `_OldFormat_*` CSVs stay in the raw output and are not normalized",
    ),
    "SrumRunner": ("SRUM", "SRUDB.dat, with its transaction logs replayed"),
    "SrumChildTableRunner": ("SRUM", "SRUDB.dat, with its transaction logs replayed"),
    "UalRunner": ("UAL", "User Access Logging databases of Windows Server, with their logs replayed"),
    "UalChildTableRunner": ("UAL", "User Access Logging databases of Windows Server, with their logs replayed"),
    "MFTECmdRunner": ("MFTECmd", "$MFT file records"),
    "BodyfileTimelineRunner": ("Bodyfile", "A Sleuth Kit style bodyfile"),
    "UsnJournalRunner": ("USN journal", "$UsnJrnl:$J, with paths restored from $MFT and the journal itself, and the USN records only $LogFile holds"),
    "LogFileUsnRunner": ("USN journal", "$UsnJrnl:$J, with paths restored from $MFT and the journal itself, and the USN records only $LogFile holds"),
    "LogFileRecordsRunner": ("$LogFile", "$LogFile log records and the events rebuilt from them"),
    "LogFileEventsRunner": ("$LogFile", "$LogFile log records and the events rebuilt from them"),
    "SdsDescriptorRunner": ("Security descriptors", "$Secure:$SDS descriptors and their access control entries"),
    "SdsAceRunner": ("Security descriptors", "$Secure:$SDS descriptors and their access control entries"),
    "VolumeInfoRunner": ("Volume info", "$Boot volume geometry"),
    "DissectCimRunner": ("WMI repository", "The WMI CIM repository: event subscriptions and CCM_RecentlyUsedApps"),
    "CcmRecentlyUsedAppsRunner": ("WMI repository", "The WMI CIM repository: event subscriptions and CCM_RecentlyUsedApps"),
    "BrowserRunner": ("Browsers", "Chromium-family browsers, Firefox and Internet Explorer: SQLite, JSON, LevelDB, session and cache files"),
    "BrowserChildTableRunner": (
        "Browsers",
        "Chromium-family browsers, Firefox and Internet Explorer: SQLite, JSON, LevelDB, session and cache files",
    ),
    "VolatilityRunner": ("Volatility 3", "Memory images, one capability per plugin"),
    "MemProcFSRunner": ("MemProcFS", "Memory images, one capability per forensic-mode CSV"),
    "PstringsRunner": ("pstrings", "Strings of memory images, page files and hibernation files"),
}

#: What each capability that has its own row reads.
READS = {
    "event_timeline": "Windows event log records: one row per detection-rule match (Hayabusa) and one per event record (evtx_dump)",
    "event_log_coverage": "Each event log file: what was read of it, record number gaps, time reversals, record header times and the intervals between records",
    "registry_entries": "Registry keys and values of the system and user hives, through RECmd batches and plugins (for example AppCompatCache and UserAssist)",
    "shellbag_access": "ShellBags (BagMRU) of NTUSER.DAT and UsrClass.dat, with the shell items decoded",
    "prefetch_execution": "Prefetch files: executable, run count, run times, volumes, loaded files",
    "recentfilecache_entries": "RecentFileCache.bcf, the program list of Windows 7",
    "amcache_file_entries": "Amcache.hve: file inventory entries, with or without an installed program (key last-write time and link date)",
    "amcache_driver_binaries": "Amcache.hve: driver binaries",
    "amcache_driver_packages": "Amcache.hve: driver packages",
    "amcache_device_containers": "Amcache.hve: device containers",
    "amcache_device_pnps": "Amcache.hve: Plug and Play devices",
    "srum_app_resource_usage": "SRUM: CPU, memory and I/O use per application",
    "srum_network_usage": "SRUM: bytes sent and received per application and interface",
    "srum_network_connectivity": "SRUM: connected time per network interface",
    "srum_app_timeline": "SRUM: application focus and use time",
    "srum_push_notifications": "SRUM: push notifications per application",
    "srum_vfu": "SRUM: the vfuprov provider",
    "srum_energy_usage": "SRUM: energy use",
    "srum_energy_usage_long_term": "SRUM: energy use, long-term table",
    "srum_tagged_energy": "SRUM: tagged energy use",
    "srum_energy_estimation": "SRUM: energy estimation",
    "srum_id_map": "SRUM: the table that maps application and user numbers to names and SIDs",
    "srum_other_records": "SRUM: tables of providers that have no capability of their own",
    "ccm_recently_used_apps": "CCM_RecentlyUsedApps instances of the WMI repository (SCCM client)",
    "wmi_subscriptions": "WMI permanent event subscriptions: filters, consumers and bindings",
    "scheduled_tasks": "Scheduled task definition files (XML and `.job`)",
    "rdp_cache_tiles": "RDP bitmap caches: one row per cached screen tile, with PNG sheets of the tiles; a tile has no time",
    "rdp_cache_text": "RDP bitmap caches: lines read from the tile sheets by OCR, when Tesseract is installed; inferred, not evidence",
    "remote_access_logs": "Remote access tools' own logs: connections, addresses, file transfers and commands",
    "defender_log_entries": "Microsoft Defender MPLog and MPDetection: the kinds of entry Juntei knows, not every line",
    "powershell_history": "PSReadLine history files; a command carries no execution time",
    "search_index_items": "Windows Search index: items with their paths, times and properties",
    "activity_timeline": "Windows Timeline activities, live and recovered",
    "cryptnet_url_cache": "CryptoAPI URL cache: what Windows fetched, with the hashes of the kept content",
    "web_access_logs": "IIS and HTTPERR requests",
    "lnk_access": "Shortcut (.lnk) files: target, times, volume and machine identifiers",
    "jumplist_access": "Jump Lists: automatic and custom destinations, DestList entries",
    "recycle_bin_entries": "Recycle Bin $I files and INFO2: original path, size, deletion time",
    "bits_jobs": "BITS jobs and their files, live and recovered",
    "office_vba_modules": "VBA modules of the Office files that run at startup: names and source (no verdicts)",
    "windows_notifications": "Windows notifications still stored: application, times, text and XML",
    "windows_notifications_removed": "Windows notifications in the main database file that its `-wal` removes (no removal time or cause)",
    "outlook_items": "Outlook items: folder, sender, recipients, subject, times and the first 256 characters of a plain-text body",
    "outlook_attachments": "Outlook attachments: names, sizes and SHA-256 (no content)",
    "pca_entries": "PCA logs: last launches, abnormal exits and other compatibility events",
    "onedrive_items": "OneDrive sync database: files and folders it lists",
    "onedrive_deletions": "OneDrive SafeDelete.db: deletion records",
    "onedrive_logs": "OneDrive activity logs (ODL), with names revealed where the key or map is present",
    "ual_client_access": "User Access Logging: clients with daily access counts",
    "ual_role_access": "User Access Logging: role access rows",
    "ual_dns": "User Access Logging: DNS rows",
    "ual_virtual_machines": "User Access Logging: virtual machines",
    "ual_system_identity": "User Access Logging: the server's identity",
    "ual_chained_databases": "User Access Logging: the databases chained to the current one",
    "mft_entries": "$MFT file records: names, `$STANDARD_INFORMATION` and `$FILE_NAME` times and paths; a Recycle Bin `$I` file kept in a resident `$DATA` is decoded into one column",
    "file_timeline": "The file system timeline, from $MFT or from a bodyfile",
    "usn_journal": "$UsnJrnl:$J change journal records (USN V2, V3 and V4)",
    "logfile_records": "$LogFile log records, with the redo and undo operation",
    "logfile_transactions": "$LogFile events rebuilt from the log (creates, deletes, renames, timestamp changes)",
    "ntfs_security_descriptors": "$Secure:$SDS security descriptors",
    "ntfs_security_aces": "$Secure:$SDS access control entries, one row each",
    "volume_info": "$Boot volume geometry",
    "binary_strings": "Strings of the main image, the page files and `hiberfil.sys` of a memory_dir (ASCII, and UTF-16LE text within the ASCII range). Each row records one scan and its strings file; the strings stay in the pstrings output",
}

#: What the Tool and Host OS cells cannot say on their own.
NOTES = {
    "event_timeline": "Both tools write to the same table",
    "file_timeline": "MFTECmd reads Windows hosts' `ntfs_metadata_dir`; the in-house reader takes Linux hosts' `bodyfile`",
    "usn_journal": "Two in-house readers: one for `$J` alone, one for the records only `$LogFile` holds",
    "amcache_file_entries": "On Windows 11 26H1 and later the `Inventory*.db` files are collected but not stored, so the five Amcache capabilities can be nearly empty",
    "binary_strings": "Search the strings with `search_strings`, not `query_records`",
}

#: Capabilities that share a row-less list: a prefix, the heading of its list and what it reads.
FAMILIES = {
    "chromium_": (
        "Chromium browsers",
        "Chrome, Edge, Brave, Vivaldi, Opera: history, downloads, cookies, logins, autofill, bookmarks, extensions, sessions, storage, caches and sync data",
    ),
    "firefox_": ("Firefox", "places, downloads, cookies, form history, logins, extensions, permissions, sessions, storage and cache"),
    "vol_": ("Volatility 3", "one capability per Windows plugin (process, module, handle, network, registry, malware and kernel structures)"),
    "mpfs_": ("MemProcFS", "the CSV files of its forensic mode (processes, modules, handles, network, services, timelines, FindEvil)"),
}

#: The groups of the capability tables, in order: id, heading, the capabilities (exact names or prefixes ending in ``_``).
GROUPS = (
    ("event-logs", "Event logs", ("event_timeline", "event_log_coverage")),
    ("registry", "Registry", ("registry_entries", "shellbag_access")),
    (
        "ntfs",
        "NTFS metadata",
        ("mft_entries", "file_timeline", "usn_journal", "logfile_records", "logfile_transactions", "ntfs_security_", "volume_info"),
    ),
    (
        "execution",
        "Execution traces",
        (
            "prefetch_execution",
            "bits_jobs",
            "amcache_",
            "recentfilecache_entries",
            "srum_",
            "ccm_recently_used_apps",
            "office_vba_modules",
            "windows_notifications",
            "windows_notifications_removed",
            "pca_entries",
            "outlook_items",
            "outlook_attachments",
            "scheduled_tasks",
            "powershell_history",
            "search_index_items",
            "activity_timeline",
            "cryptnet_url_cache",
            "web_access_logs",
        ),
    ),
    (
        "activity",
        "User activity, WMI and server logs",
        (
            "lnk_access",
            "jumplist_access",
            "recycle_bin_entries",
            "onedrive_",
            "wmi_subscriptions",
            "ual_",
            "defender_log_entries",
            "rdp_cache_tiles",
            "rdp_cache_text",
            "remote_access_logs",
        ),
    ),
    ("browser", "Browsers", ("chromium_", "firefox_", "ie_")),
    ("memory", "Memory", ("vol_", "mpfs_", "binary_strings")),
)

IE_READS = {
    "ie_webcache_entries": "Internet Explorer 10 and 11 and legacy Edge: WebCacheV01.dat history, cache and download entries",
    "ie_webcache_cookies": "Internet Explorer WebCache: cookies",
    "ie_webcache_hsts": "Internet Explorer WebCache: HSTS hosts",
    "ie_index_dat": "Internet Explorer 9 and earlier: index.dat records",
}
READS.update(IE_READS)


#: Transaction logs and SQLite side files: collected with the file they belong to, so the tables name only the file.
_COMPANION = re.compile(r"\.(LOG[12]|db-wal|db-journal)$")


def load_capabilities() -> dict[str, dict]:
    return yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["capabilities"]


def _runner_name(entry: dict) -> str:
    return entry["class"].rsplit(".", 1)[-1]


def _tool_cell(runners: list[dict]) -> str:
    parts = []
    for runner in runners:
        name = _runner_name(runner)
        if name not in RUNNER_TOOLS:
            msg = f"No tool is written for the runner {name}"
            raise KeyError(msg)
        label = RUNNER_TOOLS[name]
        if runner.get("run_on") and set(runner["run_on"]) != {"windows", "linux"}:
            label += f" (when the analysis machine runs {runner['run_on'][0].title()})"
        parts.append(label)
    return "; ".join(dict.fromkeys(parts))


def _os_cell(runners: list[dict]) -> str:
    return ", ".join(sorted({os.title() for runner in runners for os in runner["os"]}))


def _types_cell(spec: dict) -> str:
    return ", ".join(f"`{item}`" for item in spec["artifact_types"])


def _off(spec: dict) -> bool:
    return not all(runner["enabled"] for runner in spec["runners"])


def _group_of(name: str) -> str | None:
    for group_id, _heading, members in GROUPS:
        if any(name == member or (member.endswith("_") and name.startswith(member)) for member in members):
            return group_id
    return None


def _family_of(name: str) -> str | None:
    return next((prefix for prefix in FAMILIES if name.startswith(prefix)), None)


def _group_block(group_id: str, capabilities: dict[str, dict]) -> str:
    rows = []
    families: dict[str, list[str]] = defaultdict(list)
    for name, spec in capabilities.items():
        if _group_of(name) != group_id:
            continue
        family = _family_of(name)
        if family:
            families[family].append(name)
            continue
        if name not in READS:
            msg = f"No description is written for the capability {name}"
            raise KeyError(msg)
        note = "; ".join(item for item in (NOTES.get(name, ""), "Off by default" if _off(spec) else "") if item)
        rows.append(f"| `{name}` | {READS[name]} | {_types_cell(spec)} | {_tool_cell(spec['runners'])} | {_os_cell(spec['runners'])} | {note} |")
    parts = []
    if rows:
        parts.append("| Capability | Reads | Artifact type | Tool | Host OS | Note |\n| --- | --- | --- | --- | --- | --- |\n" + "\n".join(rows))
    for prefix, names in families.items():
        heading, reads = FAMILIES[prefix]
        specs = [capabilities[name] for name in names]
        runners = [runner for spec in specs for runner in spec["runners"]]
        off = [name for name, spec in zip(names, specs, strict=True) if _off(spec)]
        lines = [
            f"**{heading}** ({len(names)} capabilities, `{prefix}*`): {reads}.",
            f"Artifact type {_types_cell(specs[0])}; tool: {_tool_cell(runners)}; host OS: {_os_cell(runners)}.",
        ]
        if off:
            lines.append("Off by default: " + ", ".join(f"`{name}`" for name in off) + ".")
        lines.append("")
        lines.append(", ".join(f"`{name}`" for name in names))
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def _profile_block(profile: str) -> str:
    data = yaml.safe_load((PROFILES / f"{profile}.yaml").read_text(encoding="utf-8"))
    rows = []
    for target in data["targets"]:
        paths: list[str] = []
        for key in ("paths", "per_user_paths", "per_user_trees", "optional_paths", "optional_preserved_paths", "optional_per_user_paths"):
            suffix = " (optional)" if key.startswith("optional_") else ""
            paths += [f"`{path}`{suffix}" for path in target.get(key, []) if not _COMPANION.search(path)]
        generated = "generate" in target and not paths
        cell = "Generated from the volume's free clusters" if generated else "<br>".join(paths)
        rows.append(f"| `{target['artifact_type']}` | {cell} |")
    return "| Artifact type | Collected from |\n| --- | --- |\n" + "\n".join(rows)


def _adhoc_block() -> str:
    groups: dict[tuple[str, str, str], list[str]] = {}
    for tool in CATALOG:
        display = "Built in" if tool.display_name == "atoami" else tool.display_name
        kind = "derivation" if tool.kind == DERIVATION else "analysis"
        if tool.artifact_type:
            reads = f"`{tool.artifact_type.value}`"
        else:
            refused = DERIVATION_REFUSED_TYPES if tool.kind == DERIVATION else ("disk_image",)
            reads = (
                ("one file or directory" if tool.reads_directories else "one file")
                + " of any artifact except "
                + " and ".join(f"`{item}`" for item in refused)
            )
        if tool.name == "cyberchef.bake":
            reads += ", or a value given in the request"
        groups.setdefault((display, kind, reads), []).append(f"`{tool.name}`")
    rows = [f"| {display} | {kind} | {reads} | {', '.join(names)} |" for (display, kind, reads), names in groups.items()]
    return "| Tool | Job kind | Reads | Names |\n| --- | --- | --- | --- |\n" + "\n".join(rows)


#: A runner row lists its capabilities by name up to this many; a longer list is counted by prefix.
MAX_LISTED_CAPABILITIES = 6


#: The order of the Runner table: the order of RUNNER_ROWS.
ROW_ORDER = {row: index for index, row in enumerate(dict.fromkeys(row for row, _reads in RUNNER_ROWS.values()))}


def _capability_cell(names: list[str]) -> str:
    """The capability names of one runner row; a long list is counted by the part of each name before the first underscore."""
    if len(names) <= MAX_LISTED_CAPABILITIES:
        return ", ".join(f"`{name}`" for name in names)
    counts = Counter(name.split("_", 1)[0] for name in names)
    return ", ".join(f"`{prefix}_*` ({count})" for prefix, count in counts.items())


def _runners_block(capabilities: dict[str, dict]) -> str:
    rows: dict[str, dict] = {}
    for name, spec in capabilities.items():
        for runner in spec["runners"]:
            class_name = _runner_name(runner)
            if class_name not in RUNNER_ROWS:
                msg = f"No row is written for the runner {class_name}"
                raise KeyError(msg)
            row, reads = RUNNER_ROWS[class_name]
            entry = rows.setdefault(row, {"reads": reads, "tools": [], "capabilities": []})
            entry["tools"].append(RUNNER_TOOLS[class_name])
            if name not in entry["capabilities"]:
                entry["capabilities"].append(name)
    lines = [
        f"| {row} | {entry['reads']} | {'; '.join(dict.fromkeys(entry['tools']))} | {_capability_cell(entry['capabilities'])} |"
        for row, entry in sorted(rows.items(), key=lambda item: ROW_ORDER[item[0]])
    ]
    return "| Runner | Reads | Tool | Capabilities |\n| --- | --- | --- | --- |\n" + "\n".join(lines)


def blocks() -> dict[str, str]:
    capabilities = load_capabilities()
    uncovered = [name for name in capabilities if _group_of(name) is None]
    if uncovered:
        msg = f"No group is written for the capabilities {uncovered}"
        raise KeyError(msg)
    result = {group_id: _group_block(group_id, capabilities) for group_id, _heading, _members in GROUPS}
    result["runners"] = _runners_block(capabilities)
    result["extract-windows"] = _profile_block("windows-default")
    result["extract-linux"] = _profile_block("linux-default")
    result["adhoc-tools"] = _adhoc_block()
    return result


def render(text: str) -> str:
    """Replace the content between each pair of ``generated`` markers."""
    for key, content in blocks().items():
        begin, end = f"<!-- BEGIN generated:{key} -->", f"<!-- END generated:{key} -->"
        pattern = re.compile(re.escape(begin) + r".*?" + re.escape(end), re.DOTALL)
        if not pattern.search(text):
            msg = f"docs/supported-artifacts.md has no generated:{key} block"
            raise ValueError(msg)
        text = pattern.sub(lambda _match, begin=begin, end=end, content=content: f"{begin}\n\n{content}\n\n{end}", text)
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail when docs/supported-artifacts.md is not current")
    args = parser.parse_args()
    current = DOC.read_text(encoding="utf-8")
    expected = render(current)
    if args.check:
        if current != expected:
            print("Regenerate docs/supported-artifacts.md with: uv run python scripts/supported_artifacts/generate.py")
            return 1
        return 0
    DOC.write_text(expected, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
