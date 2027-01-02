# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Capability query profile, as a packaged runtime declaration.

docs/mcp/08-capability-query-profile.md is the design chapter that explains why each
value is what it is; this module is the same profile in the form the server actually
loads. The chapter alone could not serve that purpose: no wheel ships ``docs/``, so an
installed distribution had no query profile at all, and a design that says
``list_capabilities`` and query validation are derived from the profile needs the
profile to exist at run time.

Two kinds of slot live here, and the split is deliberate:

* **Derived** slots (``fields``, the type class of each field, the total-order key) come
  from :mod:`atoami.runners.schema` and the pattern-B ``ChildTableSpec``
  declarations. They are computed, never restated, so a renamed column cannot leave a
  stale copy behind.
* **Declared** slots (the time axis, the default projection, the aggregation axes, per
  source coverage, whether evidence-derived text can appear) are editorial decisions
  about how a Capability should be read. They are spelled out below and checked against
  the chapter by tests/test_mcp_query_profile.py, so the two cannot drift.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from atoami.runners.browser.catalog import load_catalog as load_browser_catalog
from atoami.runners.capabilities import CAPABILITY_SPECS
from atoami.runners.capability_spec import PROVENANCE_FIELDS
from atoami.runners.memory.catalog.model import load_catalog
from atoami.runners.memory.memprocfs_catalog import load_memprocfs_catalog
from atoami.runners.schema import (
    BOOLEAN_COLUMNS,
    CAPABILITY_COLUMNS,
    CAPABILITY_UNIQUE_COLUMNS,
    CHILD_TABLE_SPECS,
    COMMON_COLUMNS,
    HEX_COLUMNS,
    JSON_COLUMNS,
    PATTERN_B_CAPABILITIES,
    TIMESTAMP_TEXT_COLUMNS,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


#: Columns every pattern-B capability exposes from the child ``records`` table. A capability may declare more
#: (``ChildTableSpec.record_columns``); :func:`child_record_fields` is the whole list.
CHILD_RECORD_FIELDS = ("action", "timestamp", "timestamp_unix_ms")


def child_record_fields(capability: str) -> tuple[str, ...]:
    """The columns of ``capability``'s child ``records`` table that a query reads: the shared ones and its own."""
    return (*CHILD_RECORD_FIELDS, *CHILD_TABLE_SPECS[capability].record_columns)


# ``PROVENANCE_FIELDS`` (imported above) is returned regardless of ``fields`` so provenance is never lost, and therefore never listed in a
# default projection.

#: The text columns that hold a file extension without its dot (ADR-0239), by Capability. A condition that names one with a dot and
#: finds no row is answered with ``W_QUERY_EXTENSION_DOT`` (ADR-0243).
DOTLESS_FIELDS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "usn_journal": frozenset({"extension"}),
        "mft_entries": frozenset({"extension"}),
        "amcache_file_entries": frozenset({"file_extension"}),
    }
)

#: Type classes a field can take. They exist to decide which operators a filter may use,
#: not to describe storage: two TEXT columns land in ``timestamp`` and ``text``.
TYPE_TIMESTAMP = "timestamp"
TYPE_INTEGER = "integer"
TYPE_BOOLEAN = "boolean"
TYPE_ADDRESS = "address"
#: A ``real`` column of an ad-hoc job's result (``die.entropy``'s ``entropy``). No normalized record has one, so it is no entry of
#: :data:`FILTERABLE_OPERATORS`; ``get_adhoc_result`` gives it the operators of ``integer`` and accepts a fractional value.
TYPE_REAL = "real"
TYPE_TEXT = "text"
TYPE_JSON = "json"

#: Operators each type class accepts in ``where``.
#:
#: ``json`` accepts none. ``details`` holds whatever the source tool emitted, with key
#: spellings that differ per tool and no normalization behind them, so a predicate over
#: it answers "no rows" for a misspelled key exactly as it does for a key that is
#: genuinely absent -- a false absence, which is the one answer this pipeline must never
#: give. A field worth filtering on gets promoted to a canonical column instead.
_ORDERED = ("eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "is_null", "is_not_null")
FILTERABLE_OPERATORS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        TYPE_TIMESTAMP: _ORDERED,
        TYPE_INTEGER: _ORDERED,
        TYPE_BOOLEAN: ("eq", "ne", "is_null", "is_not_null"),
        # The stored form has a fixed width, so the ordered operators agree with the numeric order; ``prefix`` and ``contains`` do not mean anything on it.
        TYPE_ADDRESS: _ORDERED,
        TYPE_TEXT: ("eq", "ne", "in", "not_in", "prefix", "not_prefix", "contains", "not_contains", "is_null", "is_not_null"),
        TYPE_JSON: (),
    },
)

#: Surrogate row id appended to every order key. Pattern-B rows are ordered by the parent
#: row and then the child row, which is the order the join already produces.
#:
#: These identify a row **inside one store**. Every order key therefore opens with
#: :data:`PROVENANCE_FIELDS`, which identify the store itself; the pair is what makes the
#: key total across the set of stores a query merges.
ROW_ID_KEY = ("id",)
CHILD_ROW_ID_KEY = ("p.id", "r.id")

#: The runners that write each catalog's capabilities, for ``SOURCE_COVERAGE`` below: a capability is declared once
#: (:mod:`atoami.runners.capabilities`), while which runner reads which capability belongs to the runner.
VOLATILITY_RUNNER = "atoami.runners.memory.volatility.VolatilityRunner"
SRUM_RUNNER = "atoami.runners.srum.srum.SrumRunner"
SRUM_CHILD_RUNNER = "atoami.runners.srum.srum.SrumChildTableRunner"
MEMPROCFS_RUNNER = "atoami.runners.memory.memprocfs.MemProcFSRunner"
BROWSER_RUNNER = "atoami.runners.browser.browser.BrowserRunner"
BROWSER_CHILD_RUNNER = "atoami.runners.browser.browser.BrowserChildTableRunner"

_MEMORY_SOURCE_COVERAGE = {(capability.name, VOLATILITY_RUNNER): capability.coverage for capability in load_catalog().capabilities}
_MEMPROCFS_SOURCE_COVERAGE = {(capability.name, MEMPROCFS_RUNNER): capability.coverage for capability in load_memprocfs_catalog().capabilities}
_SRUM_SOURCE_COVERAGE = {
    (spec.name, SRUM_CHILD_RUNNER if spec.child is not None else SRUM_RUNNER): "full"
    for spec in CAPABILITY_SPECS.values()
    if spec.name.startswith("srum_")
}
_BROWSER_SOURCE_COVERAGE = {
    (capability.capability, BROWSER_CHILD_RUNNER if capability.multi_time else BROWSER_RUNNER): "full"
    for capability in load_browser_catalog().capabilities
}

#: Column the ``from``/``to`` range acts on, per Capability. An empty tuple means the
#: Capability has no single time axis the design can choose on the caller's behalf:
#: ``mft_entries`` carries four $SI and four $FN timestamps that are each independent
#: evidence, and picking one would drop the rest out of time-filtered queries.
#:
#: This and the next four tables are views of the capability declarations (``CapabilitySpec``): a capability's time axis, the
#: capability that holds the times it leaves out, its default projection, its aggregation axes and whether its values are evidence-derived
#: are declared with the capability, not here (docs/design/08-runner-contract.md「Capability追加時の読み取り側実装ポイント」, ADR-0141).
CAPABILITY_TIME_FIELDS: Mapping[str, tuple[str, ...]] = MappingProxyType({name: spec.time_field for name, spec in CAPABILITY_SPECS.items()})

#: The Capability that holds the times a Capability leaves out of its own time axis.
CAPABILITY_TIME_ALTERNATIVES: Mapping[str, str] = MappingProxyType(
    {name: spec.time_alternative for name, spec in CAPABILITY_SPECS.items() if spec.time_alternative is not None}
)

#: The projection a read gives when ``fields`` is omitted.
#: Unique-key columns that say where a row came from rather than which row it is. A ``row`` citation may leave them out, and
#: the server fills them from the row the ``_ref`` names; every other key column is the caller's to write (ADR-0262).
OMISSIBLE_KEY_COLUMNS = (
    "source_file",
    "source_plugin",
    "source_table",
    "table_name",
    "rule_id",
    "parent_mft_entry",
    "other_attribute_id",
)


def key_columns(capability: str) -> list[str]:
    """The public unique-key columns of a pattern-A capability; a pattern-B row has none."""
    if capability in PATTERN_B_CAPABILITIES:
        return []
    return [column for column in CAPABILITY_UNIQUE_COLUMNS.get(capability, ()) if not column.startswith("_")]


def identifying_columns(capability: str) -> list[str]:
    """The key columns that say which row it is: every row a query returns holds them, and a citation writes them (ADR-0263).

    Where every column of the key only says where a row came from, that is also which row it is (``event_log_coverage``: one row per file).
    """
    keys = key_columns(capability)
    return [column for column in keys if column not in OMISSIBLE_KEY_COLUMNS] or keys


CAPABILITY_DEFAULT_FIELDS: Mapping[str, tuple[str, ...]] = MappingProxyType({name: spec.default_fields for name, spec in CAPABILITY_SPECS.items()})

#: The columns ``summarize_records`` accepts as an aggregation axis.
CAPABILITY_SUMMARIZABLE_FIELDS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {name: spec.summarizable_fields for name, spec in CAPABILITY_SPECS.items()}
)

#: Capabilities whose canonical columns carry no attacker-controlled free text. Every
#: other Capability is evidence-derived. ``details`` is evidence-derived wherever it is
#: projected, so this says nothing about it.
NON_EVIDENCE_DERIVED_CAPABILITIES = frozenset(name for name, spec in CAPABILITY_SPECS.items() if not spec.evidence_derived)

#: Per-source coverage, declared for every ``(capability, runner)`` pair the pipeline can
#: dispatch (``config/config.yaml``).
#:
#: There is no default. An undeclared pair raises, because the only value a default could
#: take is ``full`` and that is the answer a caller acts on most confidently: it says the
#: records are the whole of what the input held, so an absent record means the event did
#: not happen. Onboarding a detection-filtered or config-scoped runner and forgetting the
#: entry would turn a partial view into that claim, with nothing at run time to show for
#: it. Refusing to answer is recoverable; a false ``full`` is not.
SOURCE_COVERAGE: Mapping[tuple[str, str], str] = MappingProxyType(
    {
        **_MEMORY_SOURCE_COVERAGE,
        **_MEMPROCFS_SOURCE_COVERAGE,
        **_SRUM_SOURCE_COVERAGE,
        **_BROWSER_SOURCE_COVERAGE,
        ("event_timeline", "atoami.runners.evtx.hayabusa.HayabusaRunner"): "detection_filtered",
        ("event_timeline", "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"): "full",
        ("event_log_coverage", "atoami.runners.evtx.log_coverage.EvtxLogCoverageRunner"): "full",
        ("registry_entries", "atoami.runners.registry.recmd.RECmdRunner"): "config_scoped",
        ("amcache_file_entries", "atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner"): "full",
        ("amcache_driver_binaries", "atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner"): "full",
        ("amcache_device_containers", "atoami.runners.registry.amcache_parser.AmcacheParserRunner"): "full",
        ("amcache_device_pnps", "atoami.runners.registry.amcache_parser.AmcacheParserRunner"): "full",
        ("amcache_driver_packages", "atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner"): "full",
        ("prefetch_execution", "atoami.runners.prefetch.scca.SccaPrefetchRunner"): "full",
        ("lnk_access", "atoami.runners.lnk.lecmd.LECmdRunner"): "full",
        ("jumplist_access", "atoami.runners.jumplist.jlecmd.JLECmdRunner"): "full",
        ("shellbag_access", "atoami.runners.registry.shellbags.ShellBagRunner"): "full",
        ("recycle_bin_entries", "atoami.runners.recycle_bin.recycle_bin.RecycleBinRunner"): "full",
        ("recentfilecache_entries", "atoami.runners.appcompat.recentfilecache.RecentFileCacheRunner"): "full",
        ("scheduled_tasks", "atoami.runners.juntei.juntei.ScheduledTasksRunner"): "full",
        ("defender_log_entries", "atoami.runners.juntei.juntei.DefenderLogsRunner"): "class_scoped",
        ("powershell_history", "atoami.runners.juntei.juntei.PowerShellHistoryRunner"): "full",
        ("rdp_cache_tiles", "atoami.runners.juntei.rdp_cache.RdpCacheTilesRunner"): "full",
        ("rdp_cache_text", "atoami.runners.juntei.rdp_ocr.RdpCacheTextRunner"): "full",
        ("remote_access_logs", "atoami.runners.juntei.remote_access.RemoteAccessLogsRunner"): "class_scoped",
        ("search_index_items", "atoami.runners.juntei.juntei.SearchIndexRunner"): "full",
        ("activity_timeline", "atoami.runners.juntei.juntei.ActivityTimelineRunner"): "full",
        ("cryptnet_url_cache", "atoami.runners.juntei.juntei.CryptnetUrlCacheRunner"): "full",
        ("web_access_logs", "atoami.runners.juntei.juntei.WebAccessLogsRunner"): "full",
        ("onedrive_items", "atoami.runners.onedrive.sync.OneDriveItemsRunner"): "full",
        ("onedrive_deletions", "atoami.runners.onedrive.sync.OneDriveDeletionsRunner"): "full",
        ("onedrive_logs", "atoami.runners.onedrive.logs.OneDriveLogsRunner"): "full",
        ("bits_jobs", "atoami.runners.bits.bits.BitsJobsRunner"): "full",
        ("office_vba_modules", "atoami.runners.office.vba.OfficeVbaRunner"): "class_scoped",
        ("windows_notifications", "atoami.runners.notifications.wpn.WindowsNotificationsRunner"): "class_scoped",
        ("windows_notifications_removed", "atoami.runners.notifications.wpn.WindowsRemovedNotificationsRunner"): "class_scoped",
        ("pca_entries", "atoami.runners.juntei.juntei.PcaRunner"): "class_scoped",
        ("outlook_items", "atoami.runners.juntei.outlook.OutlookItemsRunner"): "class_scoped",
        ("outlook_attachments", "atoami.runners.juntei.outlook.OutlookAttachmentsRunner"): "class_scoped",
        ("binary_strings", "atoami.runners.strings.pstrings.PstringsRunner"): "class_scoped",
        **dict.fromkeys(
            (
                (capability, "atoami.runners.ual.ual.UalChildTableRunner")
                for capability in ("ual_client_access", "ual_role_access", "ual_virtual_machines", "ual_system_identity")
            ),
            "full",
        ),
        **dict.fromkeys(
            ((capability, "atoami.runners.ual.ual.UalRunner") for capability in ("ual_dns", "ual_chained_databases")),
            "full",
        ),
        ("mft_entries", "atoami.runners.disk.mftecmd.MFTECmdRunner"): "full",
        ("file_timeline", "atoami.runners.disk.mftecmd.MFTECmdRunner"): "full",
        ("file_timeline", "atoami.runners.disk.bodyfile_timeline.BodyfileTimelineRunner"): "full",
        ("usn_journal", "atoami.runners.disk.usn_journal.UsnJournalRunner"): "full",
        ("usn_journal", "atoami.runners.disk.ntfs_logfile.runners.LogFileUsnRunner"): "class_scoped",
        ("logfile_transactions", "atoami.runners.disk.ntfs_logfile.runners.LogFileEventsRunner"): "detection_filtered",
        ("logfile_records", "atoami.runners.disk.ntfs_logfile.runners.LogFileRecordsRunner"): "full",
        ("ntfs_security_descriptors", "atoami.runners.disk.sds.SdsDescriptorRunner"): "full",
        ("ntfs_security_aces", "atoami.runners.disk.sds.SdsAceRunner"): "full",
        ("volume_info", "atoami.runners.disk.boot_sector.VolumeInfoRunner"): "full",
        # Only the classes that constitute an executing subscription are ingested; a
        # binding onto NTEventLogEventConsumer is out of scope rather than missing
        # (docs/design/10-normalized-schema.md). Configuration cannot widen that.
        ("wmi_subscriptions", "atoami.runners.wmi.dissect_cim.DissectCimRunner"): "class_scoped",
        ("ccm_recently_used_apps", "atoami.runners.wmi.ccm_rua.CcmRecentlyUsedAppsRunner"): "full",
    },
)

#: The normalized schema version ``list_capabilities`` reports and cursors bind
#: (docs/mcp/02-query-contract.md「`list_capabilities`の結果契約」).
NORMALIZED_SCHEMA_VERSION = "1.0"

#: Values ``coverage`` can take (docs/mcp/02-query-contract.md).
COVERAGE_VALUES = frozenset({"full", "detection_filtered", "config_scoped", "class_scoped"})


@dataclass(frozen=True, slots=True)
class CapabilityQueryProfile:
    """Everything the retrieval tools need to know about one Capability."""

    capability: str
    fields: tuple[str, ...]
    field_types: Mapping[str, str]
    time_field: tuple[str, ...]
    time_alternative: str | None
    order_key: tuple[str, ...]
    default_fields: tuple[str, ...]
    summarizable_fields: tuple[str, ...]
    filterable: Mapping[str, tuple[str, ...]]
    json_fields: frozenset[str]
    evidence_derived: bool


def capability_fields(capability: str) -> tuple[str, ...]:
    """Return the projectable column names, derived from the physical schema."""
    if capability in PATTERN_B_CAPABILITIES:
        spec = CHILD_TABLE_SPECS[capability]
        return (*PROVENANCE_FIELDS, *child_record_fields(capability), *spec.parent_columns)
    return (*COMMON_COLUMNS, *CAPABILITY_COLUMNS[capability])


def json_fields(capability: str) -> frozenset[str]:
    """Return the columns holding JSON, which no filter or aggregation axis accepts."""
    if capability in PATTERN_B_CAPABILITIES:
        spec = CHILD_TABLE_SPECS[capability]
        return frozenset(name for name, column in spec.parent_columns.items() if column.json)
    return frozenset(JSON_COLUMNS[capability])


def _storage_types(capability: str) -> dict[str, str]:
    """Return the SQL storage type of every projectable field."""
    if capability in PATTERN_B_CAPABILITIES:
        spec = CHILD_TABLE_SPECS[capability]
        types = dict.fromkeys(PROVENANCE_FIELDS, "TEXT")
        types["action"] = "TEXT"
        types["timestamp"] = "TEXT"
        types["timestamp_unix_ms"] = "INTEGER"
        types.update({name: column.sql_type for name, column in spec.record_columns.items()})
        types.update({name: column.sql_type for name, column in spec.parent_columns.items()})
        return types
    return {**COMMON_COLUMNS, **CAPABILITY_COLUMNS[capability]}


def field_types(capability: str) -> Mapping[str, str]:
    """Return the type class of every projectable field.

    Derived, never restated: a renamed or retyped column changes this without anyone
    editing a second list. The two facts storage cannot carry -- which TEXT holds an
    instant and which INTEGER holds a flag -- come from the declarations that sit beside
    the column list in :mod:`atoami.runners.schema`.
    """
    stored = _storage_types(capability)
    json_columns = json_fields(capability)
    timestamps = TIMESTAMP_TEXT_COLUMNS[capability]
    booleans = BOOLEAN_COLUMNS[capability]
    addresses = HEX_COLUMNS.get(capability, frozenset())

    resolved: dict[str, str] = {}
    for name, sql_type in stored.items():
        if name in json_columns:
            resolved[name] = TYPE_JSON
        elif name in timestamps or name.endswith("_unix_ms"):
            resolved[name] = TYPE_TIMESTAMP
        elif name in booleans:
            resolved[name] = TYPE_BOOLEAN
        elif sql_type == "INTEGER":
            resolved[name] = TYPE_INTEGER
        elif name in addresses:
            resolved[name] = TYPE_ADDRESS
        else:
            resolved[name] = TYPE_TEXT
    return MappingProxyType(resolved)


#: ``details`` alone among the JSON columns: a substring of its values, and whether it is there at all (ADR-0265).
_DETAILS_OPERATORS = ("contains", "not_contains", "is_null", "is_not_null")


def filterable(capability: str) -> Mapping[str, tuple[str, ...]]:
    """Return the operators ``where`` accepts for each field.

    Every field appears, including the JSON ones with an empty tuple (``details`` has its own few). A caller that sees
    the field listed with no operators learns that filtering on it is refused by design;
    a caller that finds the field missing cannot tell that from a typo.
    """
    return MappingProxyType(
        {
            name: _DETAILS_OPERATORS if name == "details" and type_class == TYPE_JSON else FILTERABLE_OPERATORS[type_class]
            for name, type_class in field_types(capability).items()
        },
    )


def order_key(capability: str) -> tuple[str, ...]:
    """Return the column sequence that puts the Capability's rows in a total order.

    Provenance first, then the UNIQUE key, always closed by the surrogate row id.

    The order has to be total across **every store the query merges**, not within one of
    them. Each artifact keeps its own SQLite file and its own ``id`` sequence, so two
    artifacts hold rows numbered 1, 2, 3 alike; a key ending at those ids repeats itself
    once a second store joins the result. A cursor carrying such a key resumes at
    whichever row happens to match first, which is how a paged read loses records it
    never reported and repeats ones it did.

    The id is appended unconditionally rather than only where a UNIQUE column is
    nullable: a key that is total for every Capability is the property pagination needs,
    and deciding it per Capability puts a correctness argument behind each one that a
    later nullable column silently invalidates.
    """
    if capability in PATTERN_B_CAPABILITIES:
        return (*PROVENANCE_FIELDS, *CHILD_ROW_ID_KEY)
    unique = CAPABILITY_UNIQUE_COLUMNS.get(capability, ())
    scoped = tuple(column for column in unique if column not in PROVENANCE_FIELDS)
    return (*PROVENANCE_FIELDS, *scoped, *ROW_ID_KEY)


def query_profile(capability: str) -> CapabilityQueryProfile:
    """Return the resolved profile for ``capability``.

    Raises ``KeyError`` for a Capability with no declaration rather than returning an
    empty profile: a Capability that reached this call without one would otherwise be
    served with no default projection and no aggregation axes, which looks to a caller
    like a Capability that simply holds nothing.
    """
    return CapabilityQueryProfile(
        capability=capability,
        fields=capability_fields(capability),
        field_types=field_types(capability),
        time_field=CAPABILITY_TIME_FIELDS[capability],
        time_alternative=CAPABILITY_TIME_ALTERNATIVES.get(capability),
        order_key=order_key(capability),
        default_fields=CAPABILITY_DEFAULT_FIELDS[capability],
        summarizable_fields=CAPABILITY_SUMMARIZABLE_FIELDS[capability],
        filterable=filterable(capability),
        json_fields=json_fields(capability),
        evidence_derived=capability not in NON_EVIDENCE_DERIVED_CAPABILITIES,
    )


def source_coverage(capability: str, source: str) -> str:
    """Return the coverage of one runner's records for ``capability``.

    Raises ``KeyError`` for an undeclared pair. See :data:`SOURCE_COVERAGE`: the only
    plausible default is ``full``, and that is a claim about evidence completeness no
    onboarding oversight should be able to make on a runner's behalf.
    """
    try:
        return SOURCE_COVERAGE[(capability, source)]
    except KeyError:
        msg = f"no coverage declared for capability={capability!r} source={source!r}; add it to SOURCE_COVERAGE rather than assuming full coverage"
        raise KeyError(msg) from None
