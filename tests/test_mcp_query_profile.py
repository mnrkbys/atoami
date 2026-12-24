# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Capability query profile: packaged declaration, design chapter, and schema.

atoami/mcp/query_profile.py is what an installed distribution actually
loads. docs/mcp/08-capability-query-profile.md explains why each value is what it is.
runners/schema.py owns the physical columns. All three have to agree, and none of the
disagreements has a runtime symptom: a default_fields entry naming a renamed column,
or a Capability the module declares and the chapter does not, surfaces only once a
server is built on top of it.

So this checks all three edges (docs/design/14-quality-and-ops.md 14.8 CQP-001 through
CQP-010): the module against the vocabulary enum, the module against the physical
schema, and the chapter against the module.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest

from atoami.mcp import summarize_records as summarize_module
from atoami.mcp.query_profile import (
    CAPABILITY_DEFAULT_FIELDS,
    CAPABILITY_SUMMARIZABLE_FIELDS,
    CAPABILITY_TIME_ALTERNATIVES,
    CAPABILITY_TIME_FIELDS,
    COVERAGE_VALUES,
    FILTERABLE_OPERATORS,
    NON_EVIDENCE_DERIVED_CAPABILITIES,
    PROVENANCE_FIELDS,
    SOURCE_COVERAGE,
    TYPE_JSON,
    TYPE_TIMESTAMP,
    capability_fields,
    field_types,
    filterable,
    json_fields,
    order_key,
    query_profile,
    source_coverage,
)
from atoami.runners.catalog_specs import SUMMARIZE_RESULT_KEYS
from atoami.runners.memory.catalog.model import load_catalog as load_memory_catalog
from atoami.runners.schema import PATTERN_B_CAPABILITIES, TIME_INDEX_COLUMNS
from atoami.vocabulary import Capability

PROFILE_CHAPTER = Path("docs/mcp/08-capability-query-profile.md")

_CODE_SPAN = re.compile(r"`([^`]+)`")


#: The declaration tables live under this heading; the derivation rules above it reuse
#: the same slot names as subheadings, so lookups start from here rather than the file.
DECLARATION_SECTION = "## Capabilityプロファイル"


def _table_after(heading: str) -> list[list[str]]:
    """Return the rows of the first Markdown table following ``heading``.

    Raises rather than returning nothing when the table cannot be found, so that
    restructuring the chapter fails loudly instead of quietly disabling the check.
    """
    chapter = PROFILE_CHAPTER.read_text(encoding="utf-8")
    try:
        start = chapter.index(heading, chapter.index(DECLARATION_SECTION))
    except ValueError as exc:  # pragma: no cover -- only reachable if the chapter is restructured
        msg = f"no {heading!r} section found under {DECLARATION_SECTION!r} in {PROFILE_CHAPTER}"
        raise AssertionError(msg) from exc

    rows: list[list[str]] = []
    for line in chapter[start:].split("\n"):
        stripped = line.strip()
        if not stripped.startswith("|"):
            if rows:
                break
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if all(set(cell) <= set("-:") and "-" in cell for cell in cells):
            continue
        rows.append(cells)

    assert len(rows) > 1, f"the table under {heading!r} parsed to no data rows; the format changed"
    return rows[1:]


def _declared(heading: str, value_column: int) -> dict[str, list[str]]:
    """Return {capability: [code spans of the value column]} for a per-Capability table.

    Rows whose first cell is not a single code span are catch-all rows ("every other
    capability"), which carry no key of their own and are skipped here.
    """
    declared: dict[str, list[str]] = {}
    for row in _table_after(heading):
        key = _CODE_SPAN.findall(row[0])
        # The memory row (`vol_*`) points at the derivation rule rather than naming one capability.
        if len(key) != 1 or "*" in key[0]:
            continue
        declared[key[0]] = _CODE_SPAN.findall(row[value_column])
    return declared


def _configured_capability_runner_pairs() -> set[tuple[str, str]]:
    """Return every (capability, runner class) pair ``config/config.yaml`` assigns.

    Read as text rather than through the config loader: the loader validates tool paths
    and OS applicability, and this only needs the capability-to-runner mapping, which is
    what decides for whom a coverage decision must exist.
    """
    text = Path("config/config.yaml").read_text(encoding="utf-8")
    pairs: set[tuple[str, str]] = set()
    capability: str | None = None
    for line in text.splitlines():
        heading = re.match(r"^ {2}([a-z_]+):\s*$", line)
        if heading:
            capability = heading.group(1)
        runner = re.match(r"^\s*- class: (\S+)\s*$", line)
        if runner and capability is not None:
            pairs.add((capability, runner.group(1)))
    return pairs


def _fields_of(capability: str) -> set[str]:
    """Return the field set the packaged derivation produces for ``capability``."""
    return set(capability_fields(capability))


def _json_fields_of(capability: str) -> set[str]:
    """Return the columns the packaged profile classifies as the `json` type class."""
    return set(json_fields(capability))


CAPABILITIES = sorted(member.value for member in Capability)
#: The memory capabilities (`vol_*`) are not listed in the chapter's tables: the plugin catalog and the column types
#: decide every slot by the rule in "Memory系Capabilityのプロファイル", which test_volatility_catalog.py checks. The SRUM
#: capabilities (`srum_*`) share one row, which test_srum_runner.py checks against the table catalog. The browser
#: capabilities (`chromium_*`, `firefox_*`, `ie_*`) follow their catalog the same way, which test_browser_catalog.py checks.
_DERIVED_PREFIXES = ("vol_", "srum_", "chromium_", "firefox_", "ie_", "mpfs_")
DECLARED_CAPABILITIES = [capability for capability in CAPABILITIES if not capability.startswith(_DERIVED_PREFIXES)]


def _declared_only(mapping: object) -> dict:
    """The entries of a packaged slot that the chapter's tables list (everything but the memory and SRUM capabilities)."""
    return {key: value for key, value in dict(mapping).items() if not (key[0] if isinstance(key, tuple) else key).startswith(_DERIVED_PREFIXES)}  # type: ignore[call-overload]


TIME_FIELDS = _declared("### `time_field`", 1)
TIME_ALTERNATIVES = _declared("### `time_field`", 2)
DEFAULT_FIELDS = _declared("### `default_fields`", 1)
SUMMARIZABLE_FIELDS = _declared("### `summarizable_fields`", 1)
EVIDENCE_DERIVED = _declared("### `evidence_derived`", 1)


class TestPackagedDeclarationIsTheRuntimeSource:
    """CQP-010: the profile an installed distribution loads exists and matches the chapter.

    ``docs/`` is not part of any wheel, so a profile that lives only in the chapter is
    absent from every install. These tests are what make the chapter design evidence for
    a packaged declaration rather than the declaration itself.
    """

    @pytest.mark.parametrize(
        ("slot", "declared", "packaged"),
        [
            ("time_field", TIME_FIELDS, CAPABILITY_TIME_FIELDS),
            ("default_fields", DEFAULT_FIELDS, CAPABILITY_DEFAULT_FIELDS),
            ("summarizable_fields", SUMMARIZABLE_FIELDS, CAPABILITY_SUMMARIZABLE_FIELDS),
        ],
    )
    def test_chapter_matches_the_packaged_module(self, slot, declared, packaged) -> None:
        chapter = {capability: tuple(values) for capability, values in declared.items()}
        assert chapter == _declared_only(packaged), f"{slot} differs between the chapter and mcp/query_profile.py"

    def test_time_alternatives_match(self) -> None:
        chapter = {capability: values[0] for capability, values in TIME_ALTERNATIVES.items() if values}
        assert chapter == dict(CAPABILITY_TIME_ALTERNATIVES)
        assert query_profile("mft_entries").time_alternative == "file_timeline"
        assert query_profile("file_timeline").time_alternative is None

    def test_evidence_derived_exceptions_match(self) -> None:
        assert set(EVIDENCE_DERIVED) == set(_declared_only(dict.fromkeys(NON_EVIDENCE_DERIVED_CAPABILITIES)))

    def test_source_rows_match(self) -> None:
        """Per-source coverage is declared once, in the module, and the chapter narrows no source's axes."""
        chapter_coverage: dict[tuple[str, str], str] = {}
        chapter_narrowing: dict[tuple[str, str], tuple[str, ...]] = {}
        for row in _table_after("### `sources[]`"):
            key = _CODE_SPAN.findall(row[0])
            source = _CODE_SPAN.findall(row[1])
            if len(key) == 1 and len(source) == 1 and key[0] == "ual_*":
                # "UAL系（上記以外のual_*）": the capabilities the rows above do not name, served by this runner.
                for pair in SOURCE_COVERAGE:
                    if pair[0].startswith("ual_") and pair[1].endswith(source[0].rsplit(".", 1)[-1]):
                        chapter_coverage.setdefault(pair, _CODE_SPAN.findall(row[2])[0])
                continue
            if len(key) > 1 and len(source) == 1:
                # One row naming several capabilities that one runner serves.
                for name in key:
                    pair = next(pair for pair in SOURCE_COVERAGE if pair[0] == name and pair[1].endswith(source[0].rsplit(".", 1)[-1]))
                    chapter_coverage[pair] = _CODE_SPAN.findall(row[2])[0]
                continue
            if len(key) != 1 or len(source) != 1 or "*" in key[0]:
                continue
            # The chapter abbreviates the runner path; compare on the class name.
            entry = next(
                (pair for pair in SOURCE_COVERAGE if pair[0] == key[0] and pair[1].endswith(source[0].rsplit(".", 1)[-1])),
                None,
            )
            assert entry is not None, f"the chapter names a source the module does not declare: {key[0]} / {source[0]}"
            chapter_coverage[entry] = _CODE_SPAN.findall(row[2])[0]
            narrowed = tuple(_CODE_SPAN.findall(row[3]))
            if narrowed:
                chapter_narrowing[entry] = narrowed

        assert chapter_coverage == _declared_only(SOURCE_COVERAGE)
        assert chapter_narrowing == {}

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_resolved_profile_is_complete(self, capability: str) -> None:
        """A Capability with no declaration must raise, not resolve to an empty profile."""
        profile = query_profile(capability)
        assert profile.capability == capability
        assert profile.fields
        assert profile.default_fields
        assert profile.evidence_derived is (capability not in NON_EVIDENCE_DERIVED_CAPABILITIES)

    def test_unknown_capability_raises(self) -> None:
        with pytest.raises(KeyError):
            query_profile("not_a_capability")

    def test_the_evtx_dump_source_is_full(self) -> None:
        evtx_dump = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
        assert source_coverage("event_timeline", evtx_dump) == "full"


class TestMemorySummarizableFields:
    """CQP-018: a memory capability can be summarized by its integer columns, but not by an address, a ``*_unix_ms`` or a result key (ADR-0180)."""

    def test_integer_columns_are_axes_and_the_excluded_ones_are_not(self) -> None:
        fields = CAPABILITY_SUMMARIZABLE_FIELDS
        assert {"source_plugin", "pid", "commit_charge"} <= set(fields["vol_windows_malware_malfind"])
        assert {"pid", "local_port", "foreign_port", "state"} <= set(fields["vol_windows_connections"])
        assert not {"start_vpn", "end_vpn"} & set(fields["vol_windows_malware_malfind"])  # addresses
        assert "offset" not in fields["vol_windows_connections"]
        assert not [name for names in fields.values() for name in names if name.endswith("_unix_ms")]
        userassist = next(capability for capability in load_memory_catalog().capabilities if capability.name == "vol_windows_registry_userassist")
        assert "count" in {column.name for column in userassist.columns}
        assert "count" not in fields["vol_windows_registry_userassist"]

    def test_no_memory_axis_is_named_like_a_result_key(self) -> None:
        for capability in load_memory_catalog().capabilities:
            assert not set(CAPABILITY_SUMMARIZABLE_FIELDS[capability.name]) & SUMMARIZE_RESULT_KEYS

    def test_the_result_keys_are_the_keys_a_group_carries(self) -> None:
        assert {field.name for field in dataclasses.fields(summarize_module._Merged)} == SUMMARIZE_RESULT_KEYS  # noqa: SLF001


class TestCoverageFailsClosed:
    """CQP-011: an undeclared source refuses to answer instead of claiming full coverage.

    ``full`` is the value a caller acts on most confidently -- it licenses "absent means
    it did not happen" -- so it is the one value onboarding must never supply by
    omission. A detection-filtered runner added without an entry would otherwise present
    a partial view as the whole of the evidence, with nothing at run time to show for it.
    """

    def test_undeclared_source_raises(self) -> None:
        with pytest.raises(KeyError, match="no coverage declared"):
            source_coverage("usn_journal", "atoami.runners.ntfs.NotARegisteredRunner")

    def test_undeclared_capability_raises(self) -> None:
        with pytest.raises(KeyError, match="no coverage declared"):
            source_coverage("not_a_capability", "atoami.runners.evtx.hayabusa.HayabusaRunner")

    def test_every_configured_pair_is_declared(self) -> None:
        """Every (capability, runner) config.yaml can dispatch has a coverage decision."""
        configured = _configured_capability_runner_pairs()
        assert configured, "no capability/runner pairs were parsed out of config/config.yaml"
        missing = configured - set(SOURCE_COVERAGE)
        assert not missing, f"config.yaml assigns runners with no declared coverage: {sorted(missing)}"

    def test_no_declaration_names_an_unconfigured_pair(self) -> None:
        """A renamed or retired runner must not leave a stale coverage row behind."""
        stale = set(SOURCE_COVERAGE) - _configured_capability_runner_pairs()
        assert not stale, f"SOURCE_COVERAGE declares pairs config.yaml does not assign: {sorted(stale)}"

    def test_declared_values_are_in_the_vocabulary(self) -> None:
        assert set(SOURCE_COVERAGE.values()) <= COVERAGE_VALUES


class TestSlotCoverage:
    """CQP-001 / CQP-009: the chapter declares exactly the capabilities that exist."""

    @pytest.mark.parametrize(
        ("slot", "declared"),
        [
            ("time_field", TIME_FIELDS),
            ("default_fields", DEFAULT_FIELDS),
            ("summarizable_fields", SUMMARIZABLE_FIELDS),
        ],
    )
    def test_enumerated_slot_covers_every_capability(self, slot: str, declared: dict[str, list[str]]) -> None:
        assert sorted(declared) == DECLARED_CAPABILITIES, f"{slot} does not declare exactly the Capability values"

    def test_catch_all_slot_names_real_capabilities(self) -> None:
        """A renamed Capability must not leave a stale exception row behind."""
        assert EVIDENCE_DERIVED, "the evidence_derived table lists no explicit capability row"
        assert set(EVIDENCE_DERIVED) <= set(CAPABILITIES)
        for capability, value in EVIDENCE_DERIVED.items():
            assert value == ["false"], f"{capability} is listed as an exception but is not declared false"

    def test_source_rows_name_real_capabilities(self) -> None:
        rows = _table_after("### `sources[]`")
        explicit = [row for row in rows if len(_CODE_SPAN.findall(row[0])) == 1 and "*" not in row[0]]
        assert explicit, "the sources table lists no explicit capability row"
        for row in explicit:
            assert _CODE_SPAN.findall(row[0])[0] in CAPABILITIES


class TestDeclaredFieldsExist:
    """CQP-002 / CQP-003 / CQP-007 / CQP-008: every declared column is a real column."""

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_default_fields_are_a_subset_of_fields(self, capability: str) -> None:
        assert set(CAPABILITY_DEFAULT_FIELDS[capability]) <= _fields_of(capability)

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_summarizable_fields_are_a_subset_of_fields(self, capability: str) -> None:
        assert set(CAPABILITY_SUMMARIZABLE_FIELDS[capability]) <= _fields_of(capability)

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_time_field_is_a_real_column(self, capability: str) -> None:
        """The em dash rows declare no time axis, so they have no column to check."""
        for column in CAPABILITY_TIME_FIELDS[capability]:
            assert column in _fields_of(capability)

    def test_source_narrowing_is_a_subset_of_the_capability_axes(self) -> None:
        """CQP-004: a per-source list may narrow the capability's axes, never widen them."""
        for row in _table_after("### `sources[]`"):
            key = _CODE_SPAN.findall(row[0])
            if len(key) != 1 or "*" in key[0]:
                continue
            capability = key[0]
            narrowed = set(_CODE_SPAN.findall(row[3]))
            assert narrowed <= set(SUMMARIZABLE_FIELDS[capability]), capability


class TestProjectionExclusions:
    """CQP-005 / CQP-006: the exclusions the context budget depends on."""

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_default_fields_exclude_json_columns(self, capability: str) -> None:
        """`details` and the array columns are what the default projection exists to omit."""
        assert not set(CAPABILITY_DEFAULT_FIELDS[capability]) & _json_fields_of(capability)

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_default_fields_exclude_the_always_returned_provenance(self, capability: str) -> None:
        assert not set(CAPABILITY_DEFAULT_FIELDS[capability]) & set(PROVENANCE_FIELDS)

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_summarizable_fields_exclude_json_columns(self, capability: str) -> None:
        """Grouping on a JSON column splits one entity across spelling variants."""
        assert not set(CAPABILITY_SUMMARIZABLE_FIELDS[capability]) & _json_fields_of(capability)


class TestDerivedSlotsAreComplete:
    """CQP-012 through CQP-015: every slot the chapter promises exists at run time.

    A slot the chapter documents and the module omits is not a documentation gap: the
    server is specified to validate filters and paginate from these values, so an absent
    one has to be replaced by something improvised at the call site, which is where the
    chapter stops describing what runs.
    """

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_field_types_classify_exactly_the_projectable_fields(self, capability: str) -> None:
        assert set(field_types(capability)) == _fields_of(capability)

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_filterable_covers_exactly_the_projectable_fields(self, capability: str) -> None:
        """A field listed with no operators says "refused"; a missing field says nothing."""
        assert set(filterable(capability)) == _fields_of(capability)

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_json_fields_accept_no_operator(self, capability: str) -> None:
        for name in _json_fields_of(capability):
            assert field_types(capability)[name] == TYPE_JSON
            # ``details`` alone takes a match on its values (ADR-0265).
            assert filterable(capability)[name] == (("contains", "not_contains", "is_null", "is_not_null") if name == "details" else ())

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_unix_ms_columns_are_timestamps(self, capability: str) -> None:
        """The epoch companion of a timestamp is a timestamp, never a plain integer."""
        for name, type_class in field_types(capability).items():
            if name.endswith("_unix_ms"):
                assert type_class == TYPE_TIMESTAMP, name

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_the_declared_time_axis_is_a_timestamp(self, capability: str) -> None:
        """`from`/`to` act on this column, so its class has to accept range operators."""
        for name in CAPABILITY_TIME_FIELDS[capability]:
            assert field_types(capability)[name] == TYPE_TIMESTAMP, name
            assert "gte" in filterable(capability)[name]

    @pytest.mark.parametrize("capability", sorted(set(CAPABILITIES) - PATTERN_B_CAPABILITIES))
    def test_the_store_indexes_exactly_the_declared_time_axis(self, capability: str) -> None:
        """docs/design/10「共通規約」: the time index follows the read side's time_field.

        The sortable member is the ``*_unix_ms`` column where one exists; a capability
        without a time axis has no index, so ``order=time`` and the index are refused
        and absent for the same capabilities.
        """
        declared = CAPABILITY_TIME_FIELDS[capability]
        expected = next((name for name in declared if name.endswith("_unix_ms")), declared[0] if declared else None)
        assert TIME_INDEX_COLUMNS.get(capability) == expected

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_every_type_class_has_a_declared_operator_set(self, capability: str) -> None:
        assert set(field_types(capability).values()) <= set(FILTERABLE_OPERATORS)

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_order_key_ends_with_the_surrogate_row_id(self, capability: str) -> None:
        """Pagination needs a total order for every Capability, not most of them."""
        key = order_key(capability)
        assert key, capability
        assert key[-1] == ("r.id" if capability in PATTERN_B_CAPABILITIES else "id"), key

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_order_key_columns_are_projectable_or_the_row_id(self, capability: str) -> None:
        surrogate = {"id", "p.id", "r.id"}
        for column in order_key(capability):
            assert column in surrogate or column in _fields_of(capability), column

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_resolved_profile_exposes_every_documented_slot(self, capability: str) -> None:
        profile = query_profile(capability)
        assert profile.field_types == field_types(capability)
        assert profile.filterable == filterable(capability)
        assert profile.order_key == order_key(capability)


def _key_of(row: dict[str, object], key: tuple[str, ...]) -> tuple[object, ...]:
    """Project one row onto an order key, resolving the aliased surrogate ids."""
    return tuple(row[column] for column in key)


def _paged(rows: list[dict[str, object]], key: tuple[str, ...], page_size: int) -> list[tuple[object, ...]]:
    """Walk ``rows`` in key order the way a keyset cursor does, and return what it saw.

    Each page takes the first ``page_size`` rows ordered after the previous page's last
    key. That is the traversal a cursor performs, so anything the key fails to separate
    shows up here as a repeat or a gap.
    """
    ordered = sorted(rows, key=lambda row: _key_of(row, key))
    seen: list[tuple[object, ...]] = []
    after: tuple[object, ...] | None = None
    while True:
        remaining = [row for row in ordered if after is None or _key_of(row, key) > after]
        if not remaining:
            return seen
        page = remaining[:page_size]
        seen.extend(_key_of(row, key) for row in page)
        after = _key_of(page[-1], key)


class TestOrderKeyIsTotalAcrossStores:
    """CQP-016: the key separates rows from different stores, not just within one.

    Every artifact owns its own SQLite file and its own ``id`` sequence, so two artifacts
    both hold rows 1, 2, 3. A key ending at those ids repeats itself the moment a query
    merges a second store, and a cursor carrying it resumes at whichever row matches
    first -- losing records it never returned and repeating ones it did.
    """

    @pytest.mark.parametrize("capability", CAPABILITIES)
    def test_order_key_opens_with_provenance(self, capability: str) -> None:
        assert order_key(capability)[: len(PROVENANCE_FIELDS)] == PROVENANCE_FIELDS

    @pytest.mark.parametrize("capability", sorted(PATTERN_B_CAPABILITIES))
    def test_colliding_local_ids_in_two_stores_stay_distinct(self, capability: str) -> None:
        key = order_key(capability)
        rows = [
            {
                "_host_id": host,
                "_artifact_id": artifact,
                "_source": "atoami.runners.prefetch.scca.SccaPrefetchRunner",
                "p.id": parent,
                "r.id": child,
            }
            # Same local ids in both stores: this is the normal case, not a contrived one.
            for host, artifact in (("DC01", "prefetch-001"), ("DC01", "prefetch-002"))
            for parent in (1, 2)
            for child in (1, 2)
        ]
        keys = [_key_of(row, key) for row in rows]
        assert len(set(keys)) == len(rows), "two stores produced the same order key"

    @pytest.mark.parametrize("capability", sorted(PATTERN_B_CAPABILITIES))
    def test_paged_merge_equals_one_shot_retrieval(self, capability: str) -> None:
        """Paging across merged stores returns every row exactly once."""
        key = order_key(capability)
        rows = [
            {
                "_host_id": host,
                "_artifact_id": artifact,
                "_source": source,
                "p.id": parent,
                "r.id": child,
            }
            for host, artifact in (("DC01", "prefetch-001"), ("DC01", "prefetch-002"), ("FS01", "prefetch-001"))
            for source in ("atoami.runners.prefetch.scca.SccaPrefetchRunner",)
            for parent in (1, 2, 3)
            for child in (1, 2)
        ]
        one_shot = [_key_of(row, key) for row in sorted(rows, key=lambda row: _key_of(row, key))]
        for page_size in (1, 2, 5, len(rows)):
            assert _paged(rows, key, page_size) == one_shot, f"page_size={page_size}"

    def test_pattern_a_key_carries_provenance_without_repeating_it(self) -> None:
        """The UNIQUE key already starts with provenance; the prefix must not duplicate it."""
        key = order_key("vol_windows_connections")
        assert key.count("_host_id") == 1
        assert key == ("_host_id", "_artifact_id", "_source", "source_plugin", "row_index", "id")
