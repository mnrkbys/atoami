# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Pattern-B child tables that declare columns of their own (UAL-009; docs/design/10-normalized-schema.md「パターンB」)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import MappingProxyType

import pytest

from atoami.mcp.query_profile import query_profile
from atoami.runners.base import RunContext
from atoami.runners.schema import (
    CHILD_TABLE_SPECS,
    INTEGER,
    JSON_OBJECT,
    NULLABLE_JSON_OBJECT,
    NULLABLE_REAL,
    TEXT,
    ChildTableSpec,
    EventSource,
    UniqueIndex,
)
from atoami.runners.srum.srum import SrumChildTableRunner
from atoami.runners.ual.ual import UalChildTableRunner
from atoami.vocabulary import ArtifactType

SPEC = ChildTableSpec(
    parent_table="example_parents",
    link_column="example_parent_id",
    parent_columns=MappingProxyType({"name": TEXT, "details": JSON_OBJECT}),
    events=EventSource(key="days", action="ACCESS"),
    unique_indexes=(UniqueIndex(name="ux_example", columns=("_source", "name")),),
    record_columns=MappingProxyType({"accesses": INTEGER}),
)


def test_the_prefetch_lnk_and_jumplist_specs_declare_time_kind_as_their_record_column() -> None:
    for spec in (CHILD_TABLE_SPECS[name] for name in ("prefetch_execution", "lnk_access", "jumplist_access")):
        assert tuple(spec.record_columns) == ("time_kind",)
        assert spec.child_columns == ("action", "timestamp", "timestamp_unix_ms", "time_kind")
        assert spec.create_records_table_sql() == (
            f"CREATE TABLE IF NOT EXISTS records (id INTEGER PRIMARY KEY, {spec.link_column} INTEGER, action TEXT, timestamp TEXT, "
            f'timestamp_unix_ms INTEGER, "time_kind" TEXT, FOREIGN KEY ({spec.link_column}) REFERENCES {spec.parent_table}(id))'
        )
        assert spec.insert_event_sql() == (
            f"INSERT INTO records ({spec.link_column}, action, timestamp, timestamp_unix_ms, time_kind) VALUES (?, ?, ?, ?, ?)"
        )


def test_a_record_column_is_in_the_ddl_the_insert_the_select_and_the_output() -> None:
    assert SPEC.child_columns == ("action", "timestamp", "timestamp_unix_ms", "accesses")
    assert '"accesses" INTEGER, FOREIGN KEY (example_parent_id)' in SPEC.create_records_table_sql()
    assert SPEC.insert_event_sql() == (
        "INSERT INTO records (example_parent_id, action, timestamp, timestamp_unix_ms, accesses) VALUES (?, ?, ?, ?, ?)"
    )
    assert "r.accesses" in SPEC.select_sql(["name"])
    assert SPEC.output_columns(["name"]) == ("_host_id", "_artifact_id", "_source", "action", "timestamp", "timestamp_unix_ms", "accesses", "name")
    connection = sqlite3.connect(":memory:")
    connection.execute(SPEC.create_parent_table_sql())
    connection.execute(SPEC.create_records_table_sql())
    columns = [row[1] for row in connection.execute("PRAGMA table_info(records)")]
    assert columns == ["id", "example_parent_id", "action", "timestamp", "timestamp_unix_ms", "accesses"]


def test_an_event_carries_its_record_column_values_after_the_timestamp() -> None:
    record = {"days": [("2026-10-19T00:00:00.000000Z", 3), ("2026-10-20T00:00:00.000000Z", 1)]}

    assert SPEC.events.rows(record) == [
        ("ACCESS", "2026-10-19T00:00:00.000000Z", (3,)),
        ("ACCESS", "2026-10-20T00:00:00.000000Z", (1,)),
    ]
    assert SPEC.stored_event_values((3,)) == (3,)
    assert SPEC.stored_event_values((None,)) == (0,)


def test_the_events_of_the_existing_forms_have_no_extra_values() -> None:
    fixed = EventSource(key="stamps", action="EXECUTE")
    varying = EventSource(key="stamps")

    assert fixed.rows({"stamps": ["2026-01-01T00:00:00.000000Z"]}) == [("EXECUTE", "2026-01-01T00:00:00.000000Z", ())]
    assert varying.rows({"stamps": [("CREATE", "2026-01-01T00:00:00.000000Z")]}) == [("CREATE", "2026-01-01T00:00:00.000000Z", ())]
    assert fixed.rows({}) == []


def test_an_event_may_have_no_action_and_a_real_column_stays_null() -> None:
    varying = EventSource(key="stamps")

    assert varying.rows({"stamps": [(None, "2026-01-01T00:00:00.000000Z", "end_time")]}) == [(None, "2026-01-01T00:00:00.000000Z", ("end_time",))]
    assert NULLABLE_REAL.store(None) is None
    assert NULLABLE_REAL.store(2) == 2.0


def test_the_srum_runners_state_the_newer_runner_version_than_the_ual_runners() -> None:
    from atoami.runners.srum.srum import SrumChildTableRunner, SrumRunner  # noqa: PLC0415 -- only this test needs them
    from atoami.runners.ual.ual import UalChildTableRunner, UalRunner  # noqa: PLC0415

    assert {runner.runner_version for runner in (SrumRunner, SrumChildTableRunner)} == {6}
    assert {runner.runner_version for runner in (UalRunner, UalChildTableRunner)} == {5}


def test_a_pattern_b_srum_or_ual_store_keeps_the_partition_the_scheduler_supplies(tmp_path: Path) -> None:
    from tests.test_srum_runner import _unpack  # noqa: PLC0415 -- the SRUM fixture helper
    from tests.test_ual_runner import _synthetic  # noqa: PLC0415 -- the UAL fixture helper

    partition = {"partition_index": 2, "offset": 1048576}
    for capability, artifact, runner, artifact_type in (
        ("srum_vfu", _unpack(tmp_path), SrumChildTableRunner(), ArtifactType.SRUM_DIR),
        ("ual_role_access", _synthetic(tmp_path), UalChildTableRunner(), ArtifactType.UAL_DIR),
    ):
        context = RunContext(
            host_id="h",
            artifact_id="a",
            artifact_type=artifact_type,
            capability=capability,
            output_dir=tmp_path / "out" / capability,
            partition=partition,
        )
        db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
        json_path = tmp_path / f"{capability}.json"
        type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)

        exported = json.loads(json_path.read_text(encoding="utf-8"))
        assert {json.dumps(row["_partition"], sort_keys=True) for row in exported} == {json.dumps(partition, sort_keys=True)}
        assert "_partition" in query_profile(capability).fields
        assert "_partition" in query_profile(capability).json_fields


def test_without_a_partition_the_pattern_b_column_is_null(tmp_path: Path) -> None:
    from tests.test_srum_runner import _unpack  # noqa: PLC0415

    context = RunContext(host_id="h", artifact_id="a", artifact_type=ArtifactType.SRUM_DIR, capability="srum_vfu", output_dir=tmp_path / "out")
    db_path = SrumChildTableRunner().run(context=context, tool_path=None, artifact_path=_unpack(tmp_path))

    with closing(sqlite3.connect(db_path)) as connection:
        assert {row[0] for row in connection.execute("SELECT _partition FROM srum_rows")} == {None}


def test_every_pattern_b_parent_starts_with_the_partition_column() -> None:
    for capability, spec in CHILD_TABLE_SPECS.items():
        assert next(iter(spec.parent_columns)) == "_partition", capability
        assert spec.parent_columns["_partition"] is NULLABLE_JSON_OBJECT


_PARTITION_RECORDS = {
    "prefetch_execution": {"executable_name": "A.EXE", "pf_hash": "H", "source_file": "A.pf"},
    "lnk_access": {"local_path": "C:\\a", "source_file": "a.lnk"},
    "jumplist_access": {"entry_type": "automatic", "app_id": "x", "entry_number": "1", "source_file": "j"},
}


@pytest.mark.parametrize("capability", sorted(_PARTITION_RECORDS))
def test_the_parent_of_prefetch_lnk_and_jumplist_takes_the_partition_or_null(tmp_path: Path, capability: str) -> None:
    from atoami.runners.jumplist.jlecmd import JLECmdRunner  # noqa: PLC0415 -- only this test needs them
    from atoami.runners.lnk.lecmd import LECmdRunner  # noqa: PLC0415
    from atoami.runners.prefetch.pecmd import PECmdRunner  # noqa: PLC0415

    runner = {"prefetch_execution": PECmdRunner, "lnk_access": LECmdRunner, "jumplist_access": JLECmdRunner}[capability]()
    spec = CHILD_TABLE_SPECS[capability]
    partition = {"partition_index": 1}
    stored = {}
    for label, given in (("with", partition), ("without", None)):
        context = RunContext(
            host_id="h", artifact_id="a", artifact_type=ArtifactType.PREFETCH_DIR, capability=capability, output_dir=tmp_path / label, partition=given
        )
        db_path = tmp_path / label / "normalized.sqlite"
        db_path.parent.mkdir()
        record = {"_source": runner.source_name, "_host_id": "h", "_artifact_id": "a", **_PARTITION_RECORDS[capability]}
        runner._merge_records(normalized_db_path=db_path, incoming=[record], context=context)  # noqa: SLF001
        with closing(sqlite3.connect(db_path)) as connection:
            stored[label] = connection.execute(f"SELECT _partition FROM {spec.parent_table}").fetchone()[0]  # noqa: S608

    assert json.loads(stored["with"]) == partition
    assert stored["without"] is None


def test_the_four_prefetch_lnk_and_jumplist_runners_state_the_runner_version_of_the_partition() -> None:
    from atoami.runners.jumplist.jlecmd import JLECmdRunner  # noqa: PLC0415
    from atoami.runners.lnk.lecmd import LECmdRunner  # noqa: PLC0415
    from atoami.runners.prefetch.pecmd import PECmdRunner  # noqa: PLC0415
    from atoami.runners.prefetch.scca import SccaPrefetchRunner  # noqa: PLC0415

    assert PECmdRunner.runner_version == 6  # a year below 1000 in a volume's creation time is padded (docs/design/10「共通規約」)
    assert SccaPrefetchRunner.runner_version == 5  # its FILETIMEs start at 1601, so nothing of its output changed
    assert LECmdRunner.runner_version == 4  # source_file became relative to the artifact (ADR-0134)
    assert JLECmdRunner.runner_version == 5  # entry_number is the hexadecimal EntryNumber as an integer (ADR-0142)
