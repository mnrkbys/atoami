# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A capability is declared once, validated when built, and the schema and query-profile tables are views of the declarations (ADR-0141)."""

# ruff: noqa: S101

from __future__ import annotations

import pytest

from atoami.mcp import query_profile
from atoami.runners import capabilities, schema
from atoami.runners.capabilities import CAPABILITY_SPECS
from atoami.runners.capability_spec import COMMON_COLUMNS, CapabilitySpec, FlatSchema
from atoami.runners.child_table import JSON_OBJECT, NULLABLE_TEXT, TEXT, TIME_EVENTS, TIME_KIND, ChildTableSpec, UniqueIndex

_KEY = ("_host_id", "_artifact_id", "_source", "source_file", "row_index")


def _flat(**overrides: object) -> CapabilitySpec:
    """A valid pattern-A declaration, with ``overrides`` applied."""
    fields: dict[str, object] = {
        "name": "example",
        "flat": FlatSchema(
            columns={
                "_partition": "TEXT",
                "source_file": "TEXT",
                "row_index": "INTEGER",
                "when": "TEXT",
                "when_unix_ms": "INTEGER",
                "ok": "INTEGER",
                "details": "TEXT",
            },
            unique_key=_KEY,
            json_columns=frozenset({"_partition", "details"}),
        ),
        "timestamp_text_columns": frozenset({"when"}),
        "boolean_columns": frozenset({"ok"}),
        "time_field": ("when", "when_unix_ms"),
        "default_fields": ("when", "ok"),
        "summarizable_fields": ("ok",),
    }
    return CapabilitySpec(**{**fields, **overrides})  # type: ignore[arg-type]


def _child() -> ChildTableSpec:
    return ChildTableSpec(
        parent_table="example_rows",
        link_column="example_row_id",
        parent_columns={"_partition": JSON_OBJECT, "source_file": TEXT, "name": NULLABLE_TEXT, "details": JSON_OBJECT},
        events=TIME_EVENTS,
        unique_indexes=(UniqueIndex(name="ux_example_rows", columns=("_host_id", "_artifact_id", "_source", "source_file", "name")),),
        record_columns=TIME_KIND,
    )


def test_a_valid_declaration_builds_and_names_its_fields() -> None:
    spec = _flat()

    assert spec.fields == (*COMMON_COLUMNS, "_partition", "source_file", "row_index", "when", "when_unix_ms", "ok", "details")
    assert spec.time_index == "when_unix_ms"


def test_a_pattern_b_declaration_takes_its_fields_from_the_parent_and_the_child_records() -> None:
    spec = CapabilitySpec(
        name="example",
        child=_child(),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "time_kind", "name"),
        summarizable_fields=("time_kind",),
    )

    assert {"_host_id", "action", "timestamp", "timestamp_unix_ms", "time_kind", "source_file", "name", "details"} <= set(spec.fields)
    assert spec.time_index is None


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ({"flat": None}, "exactly one of a flat schema and a child table spec"),
        ({"child": _child()}, "exactly one of a flat schema and a child table spec"),
        ({"flat": FlatSchema(columns={"a": "TEXT"}, unique_key=(), json_columns=frozenset())}, "needs a unique key"),
        ({"flat": FlatSchema(columns={"a": "TEXT"}, unique_key=("_source", "missing"), json_columns=frozenset())}, r"unique key names \['missing'\]"),
        ({"flat": FlatSchema(columns={"a": "TEXT"}, unique_key=("_source",), json_columns=frozenset({"gone"}))}, r"JSON column names \['gone'\]"),
        ({"timestamp_text_columns": frozenset({"nope"})}, r"timestamp text column names \['nope'\]"),
        ({"boolean_columns": frozenset({"nope"})}, r"boolean column names \['nope'\]"),
        ({"hex_columns": frozenset({"nope"})}, r"hex column names \['nope'\]"),
        ({"time_field": ("when", "nope")}, r"time field names \['nope'\]"),
        ({"default_fields": ("when", "nope")}, r"default field names \['nope'\]"),
        ({"summarizable_fields": ("nope",)}, r"summarizable field names \['nope'\]"),
    ],
)
def test_an_inconsistent_declaration_fails_when_it_is_built(defect: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _flat(**defect)


def test_a_pattern_b_declaration_checks_its_fields_against_the_parent_and_the_child_records() -> None:
    with pytest.raises(ValueError, match=r"summarizable field names \['nope'\]"):
        CapabilitySpec(name="example", child=_child(), default_fields=("name",), summarizable_fields=("nope",))
    with pytest.raises(ValueError, match=r"default field names \['when'\]"):
        CapabilitySpec(name="example", child=_child(), default_fields=("when",), summarizable_fields=())


def _child_with_index(columns: tuple[str, ...]) -> ChildTableSpec:
    spec = _child()
    return ChildTableSpec(
        parent_table=spec.parent_table,
        link_column=spec.link_column,
        parent_columns=spec.parent_columns,
        events=spec.events,
        unique_indexes=(UniqueIndex(name="ux_bad", columns=columns),),
        record_columns=spec.record_columns,
    )


@pytest.mark.parametrize("column", ["missing", "timestamp", "time_kind"])
def test_a_pattern_b_parent_key_must_name_columns_of_the_parent_table(column: str) -> None:
    """``timestamp`` and ``time_kind`` are columns of ``records``, which the parent table does not have."""
    child = _child_with_index(("_host_id", "_artifact_id", "_source", column))

    with pytest.raises(ValueError, match=rf"unique index 'ux_bad' column names \['{column}'\]"):
        CapabilitySpec(name="example", child=child, default_fields=("name",), summarizable_fields=())


def test_a_pattern_b_parent_key_may_use_the_parents_provenance_columns() -> None:
    child = _child_with_index(("_host_id", "_artifact_id", "_source", "source_file", "name"))

    assert CapabilitySpec(name="example", child=child, default_fields=("name",), summarizable_fields=()).child is child


def test_a_pattern_b_declaration_without_a_parent_key_is_refused() -> None:
    spec = _child()
    bare = ChildTableSpec(
        parent_table=spec.parent_table,
        link_column=spec.link_column,
        parent_columns=spec.parent_columns,
        events=spec.events,
        unique_indexes=(),
        record_columns=spec.record_columns,
    )

    with pytest.raises(ValueError, match="needs a unique index on its parent table"):
        CapabilitySpec(name="example", child=bare, default_fields=("name",), summarizable_fields=())


def test_a_capability_declared_twice_fails_at_import(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(capabilities, "_HAND_DECLARED", (*capabilities._HAND_DECLARED, _flat(name="event_timeline")))  # noqa: SLF001

    with pytest.raises(ValueError, match="declared twice"):
        capabilities._declared()  # noqa: SLF001


def test_the_schema_tables_are_views_of_the_declarations() -> None:
    flat = {name: spec.flat for name, spec in CAPABILITY_SPECS.items() if spec.flat is not None}
    child = {name: spec.child for name, spec in CAPABILITY_SPECS.items() if spec.child is not None}

    assert dict(schema.CAPABILITY_COLUMNS) == {name: dict(f.columns) for name, f in flat.items()}
    assert dict(schema.CAPABILITY_UNIQUE_COLUMNS) == {name: f.unique_key for name, f in flat.items()}
    assert dict(schema.JSON_COLUMNS) == {name: f.json_columns for name, f in flat.items()}
    assert dict(schema.CHILD_TABLE_SPECS) == child
    assert frozenset(child) == schema.PATTERN_B_CAPABILITIES
    assert dict(schema.TIMESTAMP_TEXT_COLUMNS) == {name: spec.timestamp_text_columns for name, spec in CAPABILITY_SPECS.items()}
    assert dict(schema.BOOLEAN_COLUMNS) == {name: spec.boolean_columns for name, spec in CAPABILITY_SPECS.items()}
    assert dict(schema.HEX_COLUMNS) == {name: spec.hex_columns for name, spec in CAPABILITY_SPECS.items() if spec.hex_columns is not None}
    assert dict(schema.TIME_INDEX_COLUMNS) == {
        name: spec.time_field[-1] for name, spec in CAPABILITY_SPECS.items() if spec.flat is not None and spec.time_field
    }


def test_the_query_profile_tables_are_views_of_the_declarations() -> None:
    assert dict(query_profile.CAPABILITY_TIME_FIELDS) == {name: spec.time_field for name, spec in CAPABILITY_SPECS.items()}
    assert dict(query_profile.CAPABILITY_TIME_ALTERNATIVES) == {
        name: spec.time_alternative for name, spec in CAPABILITY_SPECS.items() if spec.time_alternative
    }
    assert dict(query_profile.CAPABILITY_DEFAULT_FIELDS) == {name: spec.default_fields for name, spec in CAPABILITY_SPECS.items()}
    assert dict(query_profile.CAPABILITY_SUMMARIZABLE_FIELDS) == {name: spec.summarizable_fields for name, spec in CAPABILITY_SPECS.items()}
    assert frozenset(name for name, spec in CAPABILITY_SPECS.items() if not spec.evidence_derived) == query_profile.NON_EVIDENCE_DERIVED_CAPABILITIES


def test_the_set_holds_the_hand_declared_capabilities_and_the_catalogs_alike() -> None:
    hand = {spec.name for spec in capabilities._HAND_DECLARED}  # noqa: SLF001

    assert len(hand) == 19
    assert hand <= set(CAPABILITY_SPECS)
    assert {"vol_windows_dlllist", "srum_network_usage", "chromium_downloads", "ual_dns", "amcache_file_entries"} <= set(CAPABILITY_SPECS)
    assert CAPABILITY_SPECS["file_timeline"].time_index == "timestamp_unix_ms"
    assert CAPABILITY_SPECS["mft_entries"].time_alternative == "file_timeline"
    assert CAPABILITY_SPECS["mft_entries"].time_index is None
