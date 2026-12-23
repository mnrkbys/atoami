# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``W_QUERY_EXTENSION_DOT`` against docs/mcp/02-query-contract.md「点を付けた拡張子の条件」 (14.86, EXD-001 to EXD-006).

The extension columns hold ``exe`` (ADR-0239). A condition that names ``.exe`` finds nothing, which reads as "no such file";
the response says the value has a dot, and the condition is neither rewritten nor refused.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.mcp_harness import host_entry, make_context, ok, write_case, write_store

CODE = "W_QUERY_EXTENSION_DOT"
USN = "atoami.runners.disk.usn_journal.UsnJournalRunner"


def _row(number: int, extension: str | None) -> dict[str, Any]:
    return {
        "usn": number,
        "name": f"a{number}.{extension}" if extension else f"a{number}",
        "extension": extension,
        "timestamp": f"2024-01-15T09:00:{number:02d}.000000Z",
        "timestamp_unix_ms": 1705309200000 + number * 1000,
    }


@pytest.fixture
def case_dir(tmp_path: Path) -> Path:
    case = write_case(tmp_path / "cases", "IR-1", hosts=[host_entry("WS01", artifacts=(("ntfs-001", "ntfs_metadata_dir"),))])
    write_store(case, "WS01", "ntfs-001", "usn_journal", [_row(1, "exe"), _row(2, "vbs"), _row(3, None)], source=USN)
    return case


def _query(case: Path, where: dict[str, Any], **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the arguments are the tool's own
    return ok(make_context(case.parent), "query_records", {"case_id": "IR-1", "capability": "usn_journal", "where": where, **arguments})


@pytest.mark.parametrize("where", [{"extension": ".vbs"}, {"extension": {"eq": ".vbs"}}, {"extension": {"in": [".vbs", ".exe"]}}])
def test_exd_001_an_exact_condition_with_a_dot_that_finds_nothing_warns(case_dir: Path, where: dict[str, Any]) -> None:
    body = _query(case_dir, where)

    assert body["items"] == []
    assert CODE in body["warnings"]


def test_exd_002_a_condition_without_a_dot_does_not_warn(case_dir: Path) -> None:
    found = _query(case_dir, {"extension": "vbs"})
    missing = _query(case_dir, {"extension": "zip"})

    assert len(found["items"]) == 1
    assert CODE not in found["warnings"]
    assert missing["items"] == []
    assert CODE not in missing["warnings"]


def test_exd_003_a_result_with_rows_does_not_warn(case_dir: Path) -> None:
    body = _query(case_dir, {"extension": {"ne": ".vbs"}})

    assert body["items"]
    assert CODE not in body["warnings"]


def test_exd_003_a_member_without_a_dot_that_finds_a_row_needs_no_warning(case_dir: Path) -> None:
    body = _query(case_dir, {"extension": {"in": ["vbs", ".exe"]}})

    assert len(body["items"]) == 1
    assert CODE not in body["warnings"]


def test_exd_004_text_matches_are_not_judged(case_dir: Path) -> None:
    assert CODE not in _query(case_dir, {"extension": {"contains": ".vbs"}})["warnings"]
    assert CODE not in _query(case_dir, {"extension": {"prefix": "."}})["warnings"]


def test_exd_005_count_only_and_summarize_warn_too(case_dir: Path) -> None:
    counted = _query(case_dir, {"extension": ".vbs"}, count_only=True)
    summarized = ok(
        make_context(case_dir.parent),
        "summarize_records",
        {"case_id": "IR-1", "capability": "usn_journal", "group_by": ["extension"], "where": {"extension": ".vbs"}},
    )

    assert counted["count"] == 0
    assert CODE in counted["warnings"]
    assert summarized["items"] == []
    assert CODE in summarized["warnings"]


def test_exd_006_another_column_with_a_dotted_value_is_not_judged(case_dir: Path) -> None:
    assert CODE not in _query(case_dir, {"name": ".vbs"})["warnings"]
