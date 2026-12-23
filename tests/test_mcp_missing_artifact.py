# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``W_QUERY_ARTIFACT_NOT_FOUND`` / ``W_QUERY_ARTIFACT_NOT_REGISTERED`` against docs/mcp/02-query-contract.md「型のアーティファクトが無いソース」 (14.86, MAR-001 to MAR-007).

A Capability reads artifacts of the types config.yaml maps it to. When none is registered, no ``_meta.json`` and no store exists,
so the source is neither incomplete nor empty and a query used to answer zero without a word. The warning says that nothing was read,
and whether the host's disk image was extracted (no file of the type was found) or not.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.mcp_harness import host_entry, make_context, ok, write_case, write_prefetch_store

FOUND = "W_QUERY_ARTIFACT_NOT_FOUND"
NOT_REGISTERED = "W_QUERY_ARTIFACT_NOT_REGISTERED"
PREFETCH = "atoami.runners.prefetch.scca.SccaPrefetchRunner"


def _derived(host: dict[str, Any], artifact_id: str, from_image: str) -> None:
    next(artifact for artifact in host["artifacts"] if artifact["artifact_id"] == artifact_id)["metadata"] = {
        "derived_from": {"artifact_id": from_image, "partition_key": "p1"}
    }


def _manifest(case: Path, host: str, image: str, *, profile: str | None) -> None:
    """The ``extract_manifest.json`` a volume's extraction leaves: with a profile applied, or by ad-hoc paths only (``profile`` is ``None``)."""
    path = case / host / "extracted" / image / "extract_manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    volume = {"volume": {"partition_key": "p1"}, "profile_name": profile, "profile_sha256": "ab" * 32 if profile else None}
    path.write_text(json.dumps({"volumes": [volume]}), encoding="utf-8")


@pytest.fixture
def case_dir(tmp_path: Path) -> Path:
    """EXTRACTED: a disk image with an evtx_dir extracted from it. RAW: a disk image nothing was extracted from. BY_HAND: an evtx_dir registered directly."""
    extracted = host_entry("EXTRACTED", artifacts=(("disk-001", "disk_image"), ("evtx-001", "evtx_dir")))
    _derived(extracted, "evtx-001", "disk-001")
    case = write_case(
        tmp_path / "cases",
        "IR-1",
        hosts=[extracted, host_entry("RAW", artifacts=(("disk-001", "disk_image"),)), host_entry("BY_HAND", artifacts=(("evtx-001", "evtx_dir"),))],
    )
    _manifest(case, "EXTRACTED", "disk-001", profile="windows-default")
    return case


def _call(case: Path, tool: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the arguments are the tool's own
    return ok(make_context(case.parent), tool, arguments)


def _query(case: Path, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the arguments are the tool's own
    return _call(case, "query_records", **{"case_id": "IR-1", "capability": "prefetch_execution", **arguments})


def _codes(body: dict[str, Any]) -> set[str]:
    return {code for code in body["warnings"] if code in {FOUND, NOT_REGISTERED}}


def test_mar_001_an_extracted_host_without_the_type_says_no_file_was_found(case_dir: Path) -> None:
    body = _query(case_dir, host_id="EXTRACTED")

    assert body["items"] == []
    assert _codes(body) == {FOUND}


@pytest.mark.parametrize("host", ["RAW", "BY_HAND"])
def test_mar_002_a_host_that_was_not_extracted_says_the_type_is_not_registered(case_dir: Path, host: str) -> None:
    assert _codes(_query(case_dir, host_id=host)) == {NOT_REGISTERED}


def test_mar_003_several_hosts_return_each_of_their_codes(case_dir: Path) -> None:
    assert _codes(_query(case_dir)) == {FOUND, NOT_REGISTERED}


def test_mar_004_a_type_registered_on_any_host_in_scope_prevents_the_warning(case_dir: Path) -> None:
    host = host_entry("WITH", artifacts=(("pf-001", "prefetch_dir"),))
    write_case(case_dir.parent, "IR-1", hosts=[*_hosts(case_dir), host])

    assert _codes(_query(case_dir)) == set()
    assert _codes(_query(case_dir, host_id="RAW")) == {NOT_REGISTERED}  # the host asked for is the scope
    assert _codes(_query(case_dir, host_id="WITH")) == set()


def _hosts(case_dir: Path) -> list[dict[str, Any]]:
    import yaml  # noqa: PLC0415 -- only this helper reads the manifest back

    return list(yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))["hosts"])


def test_mar_005_a_registered_artifact_without_a_result_is_not_this_warning(case_dir: Path) -> None:
    host = host_entry("WITH", artifacts=(("pf-001", "prefetch_dir"),))
    write_case(case_dir.parent, "IR-1", hosts=[host])

    assert _codes(_query(case_dir)) == set()  # analysis has not started: neither warning, as before (ADR-0236)


def test_mar_006_memory_capabilities_are_not_registered_even_after_an_extraction(case_dir: Path) -> None:
    body = _query(case_dir, host_id="EXTRACTED", capability="vol_windows_processes")

    assert _codes(body) == {NOT_REGISTERED}


def test_mar_007_count_only_and_summarize_carry_the_warning(case_dir: Path) -> None:
    counted = _query(case_dir, host_id="EXTRACTED", count_only=True)
    summarized = _call(
        case_dir, "summarize_records", case_id="IR-1", capability="prefetch_execution", host_id="EXTRACTED", group_by=["executable_name"]
    )

    assert counted["count"] == 0
    assert _codes(counted) == {FOUND}
    assert _codes(summarized) == {FOUND}


def test_mar_008_query_by_intent_warns_only_when_every_capability_lacks_its_type(case_dir: Path) -> None:
    arguments = {"case_id": "IR-1", "intent": "program_execution", "host_id": "EXTRACTED"}

    assert _codes(_call(case_dir, "query_by_intent", **arguments)) == {
        FOUND,
        NOT_REGISTERED,
    }  # disk types were extracted and found nothing, memory is by hand

    host = host_entry("EXTRACTED", artifacts=(("disk-001", "disk_image"), ("evtx-001", "evtx_dir"), ("pf-001", "prefetch_dir")))
    _derived(host, "evtx-001", "disk-001")
    _derived(host, "pf-001", "disk-001")
    write_case(case_dir.parent, "IR-1", hosts=[host])
    write_prefetch_store(case_dir, "EXTRACTED", "pf-001", [], source=PREFETCH)

    assert _codes(_call(case_dir, "query_by_intent", **arguments)) == set()


def test_mar_009_an_extraction_by_paths_only_does_not_say_the_type_was_searched(case_dir: Path) -> None:
    only_paths = host_entry("PATHS", artifacts=(("disk-001", "disk_image"), ("files-001", "file_collection")))
    _derived(only_paths, "files-001", "disk-001")
    write_case(case_dir.parent, "IR-1", hosts=[*_hosts(case_dir), only_paths])
    _manifest(case_dir, "PATHS", "disk-001", profile=None)

    assert _codes(_query(case_dir, host_id="PATHS")) == {NOT_REGISTERED}


def test_mar_010_a_store_without_its_entry_prevents_the_warning(case_dir: Path) -> None:
    # The type was configured differently when the store was written, and its _meta.json has since gone: analysis ran.
    write_prefetch_store(case_dir, "EXTRACTED", "evtx-001", [{"source_file": "A.pf", "row_index": 0, "executable_name": "A.EXE"}], source=PREFETCH)
    (case_dir / "EXTRACTED" / "evtx-001" / "prefetch_execution" / "_meta.json").unlink()

    body = _query(case_dir, host_id="EXTRACTED", source="all")
    filtered = _query(case_dir, host_id="EXTRACTED", where={"executable_name": "NOTHING.EXE"})

    assert len(body["items"]) == 1
    assert _codes(body) == set()
    assert filtered["items"] == []
    assert _codes(filtered) == set()
