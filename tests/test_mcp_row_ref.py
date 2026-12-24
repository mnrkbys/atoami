# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``_ref`` on the rows of ``query_records`` and ``query_by_intent`` (14.71 REF-001; docs/mcp/02-query-contract.md, the section on `_ref`)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from atoami.mcp import read_scope
from atoami.mcp.errors import ToolFailure
from atoami.mcp.query_profile import SOURCE_COVERAGE
from atoami.mcp.row_ref import RowRef, class_names_of, decode_row_ref, encode_row_ref
from atoami.runners.schema import CHILD_TABLE_SPECS
from tests.mcp_harness import host_entry, make_context, ok, write_case, write_pattern_b_store, write_prefetch_store, write_store

EVTX_DUMP = "atoami.runners.evtx.evtx_dump.EvtxDumpRunner"
AMCACHE = "atoami.runners.amcache.amcacheparser.AmcacheParserRunner"
SCCA = "atoami.runners.prefetch.scca.SccaPrefetchRunner"
CASE = "IR-1"
TIME = {"timestamp": "2024-01-15T09:00:00.000000Z", "timestamp_unix_ms": 1705309200000}


def _event(record_id: int, **columns: Any) -> dict[str, Any]:  # noqa: ANN401 -- a row sets whichever columns the test cares about
    return {"channel": "Security", "event_id": 4624, "record_id": record_id, "rule_title": "r", "computer": "dc01", **TIME, **columns}


@pytest.fixture
def cases(tmp_path: Path) -> Path:
    case_dir = write_case(
        tmp_path / "cases",
        CASE,
        hosts=[
            host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"), ("amc-001", "amcache_dir"), ("pf-001", "prefetch_dir"))),
            host_entry("WS01", artifacts=(("evtx-001", "evtx_dir"),)),
        ],
    )
    long_title = "x" * 5000
    write_store(case_dir, "DC01", "evtx-001", "event_timeline", [_event(1, rule_title=long_title), _event(2)], source=EVTX_DUMP)
    write_store(case_dir, "WS01", "evtx-001", "event_timeline", [_event(1)], source=EVTX_DUMP)
    write_pattern_b_store(
        case_dir,
        "DC01",
        "amc-001",
        "amcache_file_entries",
        [
            {
                "source_file": "Amcache.hve",
                "row_index": 0,
                "full_path": "C:/a0.exe",
                "events": [(None, TIME["timestamp"], TIME["timestamp_unix_ms"], "t")],
            },
            {
                "source_file": "Amcache.hve",
                "row_index": 1,
                "full_path": "C:/a1.exe",
                "events": [(None, TIME["timestamp"], TIME["timestamp_unix_ms"], "t"), (None, TIME["timestamp"], TIME["timestamp_unix_ms"] + 1, "u")],
            },
            {"source_file": "Amcache.hve", "row_index": 2, "full_path": "C:/a2.exe"},
        ],
        source=AMCACHE,
    )
    write_prefetch_store(
        case_dir,
        "DC01",
        "pf-001",
        [
            {
                "executable_name": "APP.EXE",
                "pf_hash": "h",
                "source_file": "APP.pf",
                "run_count": 1,
                "events": [("exec", TIME["timestamp"], TIME["timestamp_unix_ms"], "last_run")],
            }
        ],
        source=SCCA,
    )
    return tmp_path / "cases"


def _store_value(cases: Path, ref: RowRef, sql: str, *args: Any) -> Any:  # noqa: ANN401 -- one scalar of a store
    path = cases / ref.case_id / ref.host_id / ref.artifact_id / ref.capability / "normalized.sqlite"
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(sql, args).fetchone()[0]


def test_every_row_carries_a_ref_that_names_it_and_is_not_cut(cases: Path) -> None:
    context = make_context(cases)
    body = ok(
        context,
        "query_records",
        {"case_id": CASE, "capability": "event_timeline", "source": "all", "fields": ["record_id", "rule_title"], "max_value_chars": 16},
    )
    assert len(body["items"]) == 3
    for item in body["items"]:
        ref = decode_row_ref(item["_ref"])
        assert (ref.case_id, ref.host_id, ref.artifact_id, ref.capability, ref.source) == (
            CASE,
            item["_host_id"],
            item["_artifact_id"],
            "event_timeline",
            EVTX_DUMP,
        )
        assert ref.child_id is None
        # The row the reference names is the row it was returned with.
        assert _store_value(cases, ref, "SELECT record_id FROM records WHERE id = ?", ref.row_id) == item["record_id"]
        assert list(item).index("_ref") == list(item).index("_source") + 1
    assert body["warnings"].count("W_QUERY_VALUE_TRUNCATED") == 1
    assert all("/_ref" not in item.get("_truncated", {}) for item in body["items"])


def test_ref_is_returned_whatever_fields_holds_and_carries_the_stores_generation(cases: Path) -> None:
    context = make_context(cases)
    body = ok(context, "query_records", {"case_id": CASE, "capability": "event_timeline", "host_id": "DC01", "source": "all", "fields": ["_source"]})
    generation = read_scope.fingerprint(context, CASE, "event_timeline", "DC01", None)["DC01/evtx-001"]
    assert {decode_row_ref(item["_ref"]).generation for item in body["items"]} == {generation}


def test_a_ref_through_query_by_intent_names_the_row_of_its_own_capability(cases: Path) -> None:
    context = make_context(cases)
    items: list[dict[str, Any]] = []
    cursor = None
    while True:
        body = ok(context, "query_by_intent", {"case_id": CASE, "intent": "program_execution", **({"cursor": cursor} if cursor else {})})
        items += body["items"]
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            break
    assert {item["capability"] for item in items} >= {"prefetch_execution", "amcache_file_entries"}
    for item in items:
        ref = decode_row_ref(item["record"]["_ref"])
        assert ref.capability == item["capability"]
        generation = read_scope.fingerprint(context, CASE, item["capability"], None, None)[f"{ref.host_id}/{ref.artifact_id}"]
        assert ref.generation == generation


def test_a_pattern_b_ref_names_the_parent_and_the_child(cases: Path) -> None:
    context = make_context(cases)
    body = ok(context, "query_records", {"case_id": CASE, "capability": "amcache_file_entries", "source": "all", "fields": ["full_path"]})
    spec = CHILD_TABLE_SPECS["amcache_file_entries"]
    by_path: dict[str, list[RowRef]] = {}
    for item in body["items"]:
        by_path.setdefault(item["full_path"], []).append(decode_row_ref(item["_ref"]))
    assert {path: len(refs) for path, refs in by_path.items()} == {"C:/a0.exe": 1, "C:/a1.exe": 2, "C:/a2.exe": 1}
    for path, refs in by_path.items():
        for ref in refs:
            assert _store_value(cases, ref, f"SELECT full_path FROM {spec.parent_table} WHERE id = ?", ref.row_id) == path
        if path == "C:/a2.exe":
            assert [ref.child_id for ref in refs] == [None]  # a parent with no child is one row, with no child to name
        else:
            for ref in refs:
                assert _store_value(cases, ref, f"SELECT {spec.link_column} FROM records WHERE id = ?", ref.child_id) == ref.row_id
    assert len({ref.child_id for ref in by_path["C:/a1.exe"]}) == 2


def _ref(**changes: Any) -> RowRef:  # noqa: ANN401 -- a field of the reference
    return RowRef(
        **{
            "case_id": CASE,
            "host_id": "DC01",
            "artifact_id": "evtx-001",
            "capability": "event_timeline",
            "source": EVTX_DUMP,
            "row_id": 7,
            "child_id": None,
            "generation": "0123456789ab",
            **changes,
        }
    )


def test_a_ref_is_short_plain_text() -> None:
    text = encode_row_ref(_ref())
    assert text == f"r2:{CASE}/DC01/evtx-001/event_timeline/EvtxDumpRunner/7/-/0123456789ab"
    assert len(text) < 80


def test_every_ref_round_trips_exactly_whatever_its_text_holds() -> None:
    import random  # noqa: PLC0415

    # The delimiter, the escape and the digits of an escape in every combination, and text outside ASCII.
    alphabet = ["%", "/", "2", "F", "f", "5", "-", "r", "1", ":", ".", " ", "é", "日", "\u2603"]
    generator = random.Random(20261124)  # noqa: S311 -- a reproducible sample, not a secret
    for _ in range(3000):
        pieces = ["".join(generator.choices(alphabet, k=generator.randrange(0, 9))) for _ in range(5)]
        pieces[4] = "x." + pieces[4]  # a source the capability does not declare is written in full, which has a "."
        ref = _ref(
            case_id=pieces[0], host_id=pieces[1], artifact_id=pieces[2], capability=pieces[3], source=pieces[4],
            row_id=generator.randrange(0, 10**12), child_id=generator.choice([None, 0, generator.randrange(0, 10**12)]),
            generation="".join(generator.choices(alphabet, k=generator.randrange(0, 5))),
        )  # fmt: skip
        text = encode_row_ref(ref)
        assert text.count("/") == 7  # only the delimiters: every slash of a component is escaped
        assert decode_row_ref(text) == ref


def test_a_declared_source_is_written_as_its_class_name_and_comes_back_in_full() -> None:
    for capability, source in SOURCE_COVERAGE:
        ref = _ref(capability=capability, source=source)
        text = encode_row_ref(ref)
        assert text.split("/")[4] == source.rsplit(".", 1)[-1]
        assert decode_row_ref(text) == ref


def test_a_declared_source_written_in_full_or_an_undeclared_class_name_is_refused() -> None:
    prefix = f"r2:{CASE}/DC01/evtx-001"
    refused = {
        f"{prefix}/event_timeline/{EVTX_DUMP}/1/-/g": "undecodable",  # declared, but not the form the server writes
        f"{prefix}/event_timeline/RECmdRunner/1/-/g": "not_found",  # declared for registry capabilities, not for this one
        f"{prefix}/event_timeline/evtxdumprunner/1/-/g": "not_found",  # the case of a class name matters
        f"{prefix}/event_timeline/Missing/1/-/g": "not_found",
        f"{prefix}/event_timeline/EvtxDumpRunner%2f/1/-/g": "undecodable",  # a malformed escape is not read as an unknown class
        f"r2:{CASE}/DC01/evtx%2D001/event_timeline/Missing/1/-/g": "undecodable",
        f"{prefix}/event_timeline/atoami.runners.gone.GoneRunner/1/-/g": None,  # a full name is the source itself
    }
    for text, reason in refused.items():
        if reason is None:
            assert decode_row_ref(text).source == "atoami.runners.gone.GoneRunner"
            continue
        with pytest.raises(ToolFailure) as caught:
            decode_row_ref(text)
        assert caught.value.error_object.error_code == "E_ADHOC_REF_INVALID"
        assert caught.value.error_object.details["reason"] == reason


def test_a_source_the_capability_does_not_declare_is_written_in_full_even_when_a_declared_one_has_its_class_name() -> None:
    other = EVTX_DUMP.replace("runners.evtx.evtx_dump", "runners.retired.evtx_dump")
    ref = _ref(source=other)
    text = encode_row_ref(ref)
    assert text.split("/")[4] == other
    assert decode_row_ref(text) == ref


def test_no_two_declared_sources_share_a_class_name() -> None:
    sources = {source for _, source in SOURCE_COVERAGE}
    assert len({source.rsplit(".", 1)[-1] for source in sources}) == len(sources)
    with pytest.raises(ValueError, match="share the class name 'EvtxDumpRunner'"):
        class_names_of([("a", EVTX_DUMP), ("b", other_module_runner())])


def other_module_runner() -> str:
    return "atoami.runners.other.evtx_dump.EvtxDumpRunner"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "r1:",
        "plain",
        f"r1:{CASE}/DC01/evtx-001/event_timeline/{EVTX_DUMP}/1/-/g",
        f"r1:{CASE}/DC01/evtx-001/event_timeline/RECmdRunner/1/-/g",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/{EVTX_DUMP}/1/-/g",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/s.x/1/-",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/s.x/1/-/g/extra",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/s.x/x/-/g",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/s.x/01/-/g",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/s.x/-1/-/g",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/s.x/1/x/g",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/s.x/1//g",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/s.x/ 1/-/g",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/s.x/{2**63}/-/g",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/s.x/1/{2**63}/g",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/s.x/{'1' * 5000}/-/g",
        f"r2:{CASE}/DC01/evtx%2D001/event_timeline/s.x/1/-/g",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/s.%2f1/1/-/g",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/s.%/1/-/g",
        f"r2:{CASE}/DC01/evtx-001/event_timeline/%2.x/1/-/g",
    ],
)
def test_a_text_the_encoder_never_writes_is_undecodable(text: str) -> None:
    with pytest.raises(ToolFailure) as caught:
        decode_row_ref(text)
    assert caught.value.error_object.error_code == "E_ADHOC_REF_INVALID"
    assert caught.value.error_object.details["reason"] == "undecodable"


def test_an_edited_ref_names_another_row_or_is_refused() -> None:
    text = encode_row_ref(_ref())
    for edited in (text.replace("/7/", "/8/"), text.replace("DC01", "WS01"), text[:-1] + "c"):
        assert decode_row_ref(edited) != _ref()


def test_the_largest_row_id_a_store_can_hold_round_trips() -> None:
    ref = _ref(row_id=2**63 - 1, child_id=2**63 - 1)
    assert decode_row_ref(encode_row_ref(ref)) == ref


def test_a_ref_issued_for_an_identifier_with_a_non_printable_character_decodes(cases: Path) -> None:
    # U+00A0 inside a host identifier passes the identifier rules, so its rows get refs that must come back.
    host = "DC\u00a001"
    case_dir = write_case(cases.parent / "cases2", CASE, hosts=[host_entry(host, artifacts=(("evtx-001", "evtx_dir"),))])
    write_store(case_dir, host, "evtx-001", "event_timeline", [_event(1)], source=EVTX_DUMP)
    body = ok(make_context(cases.parent / "cases2"), "query_records", {"case_id": CASE, "capability": "event_timeline", "source": "all"})
    (item,) = body["items"]
    assert item["_host_id"] == host
    assert decode_row_ref(item["_ref"]).host_id == host


def test_the_refs_in_the_documented_examples_decode() -> None:
    """SRF-005."""
    import re  # noqa: PLC0415

    found = 0
    for name in ("02-query-contract.md", "04-examples.md"):
        text = (Path(__file__).parent.parent / "docs" / "mcp" / name).read_text(encoding="utf-8")
        for ref in re.findall(r'"_ref": "([^"]+)"', text):
            assert encode_row_ref(decode_row_ref(ref)) == ref
            found += 1
    assert found >= 4
