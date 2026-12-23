# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""PGF-008: a completion is recorded with the ``swap_files`` it was run under, and a different one runs again.

The comparison does not depend on the artifact type, so these drive the Hayabusa harness of the host-value tests and
set ``metadata.swap_files`` on its artifact after registration -- registration itself only accepts it on a
``memory_dir`` (PGF-007). They read ``_meta.json`` and the reconciliation log (docs/design/14-quality-and-ops.md 14.20).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from tests.test_host_values_run import (
    CAPABILITY_META,
    HAYABUSA_FUNC,
    _case,
    _meta_entry,
    _reconcile_messages,
    _rewrite_meta_entry,
    _run,
)
from tests.test_scheduler import HAYABUSA_ONE_RECORD, _fake_hayabusa_writing

# These tests fake a runner in the test process, which a task's own child process would not see (CA-003 F-0068).
pytestmark = pytest.mark.usefixtures("task_workers_run_in_this_process")

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.core.case import CaseManifest

MAPPING = {"D:\\pagefile.sys": "pagefile_d.sys"}


def _set_swap_files(manifest: CaseManifest, value: dict[str, str] | None) -> None:
    artifact = next(item for item in manifest.hosts[0].artifacts if item.artifact_id == "evtx-001")
    if value is None:
        artifact.metadata.pop("swap_files", None)
    else:
        artifact.metadata["swap_files"] = value


def _first_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_id: str, swap_files: dict[str, str] | None
) -> tuple[Path, CaseManifest, dict[str, int]]:
    case_dir, manifest, _, _ = _case(tmp_path, case_id)
    calls = {"count": 0}
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))
    _set_swap_files(manifest, swap_files)
    _run(case_id, case_dir, manifest)
    return case_dir, manifest, calls


def test_a_completion_records_the_swap_files_it_was_run_under(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    unset_dir, _, _ = _first_run(tmp_path, monkeypatch, "IR-SW-NULL", None)
    set_dir, _, _ = _first_run(tmp_path, monkeypatch, "IR-SW-SET", MAPPING)

    assert _meta_entry(unset_dir)["swap_files"] is None
    assert _meta_entry(set_dir)["swap_files"] == MAPPING


@pytest.mark.parametrize("swap_files", [None, MAPPING])
def test_a_completion_under_the_same_swap_files_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swap_files: dict[str, str] | None
) -> None:
    case_id = "IR-SW-SAME"
    case_dir, manifest, calls = _first_run(tmp_path, monkeypatch, case_id, swap_files)

    _run(case_id, case_dir, manifest)

    assert calls["count"] == 1
    assert _reconcile_messages(case_dir) == []


@pytest.mark.parametrize(
    ("recorded", "now"),
    [
        (None, MAPPING),
        (MAPPING, None),
        (MAPPING, {"D:\\pagefile.sys": "other.sys"}),
        (MAPPING, {"E:\\pagefile.sys": "pagefile_d.sys"}),
    ],
)
def test_a_completion_under_other_swap_files_runs_again_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recorded: dict[str, str] | None, now: dict[str, str] | None
) -> None:
    case_id = "IR-SW-DIFF"
    case_dir, manifest, calls = _first_run(tmp_path, monkeypatch, case_id, recorded)
    _set_swap_files(manifest, now)

    _run(case_id, case_dir, manifest)

    assert calls["count"] == 2
    (message,) = _reconcile_messages(case_dir)
    assert "swap_files" in message
    assert _meta_entry(case_dir)["swap_files"] == now


def test_a_completion_without_the_record_matches_an_artifact_that_sets_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SW-MISSING-NULL"
    case_dir, manifest, calls = _first_run(tmp_path, monkeypatch, case_id, None)
    _rewrite_meta_entry(case_dir, "swap_files")

    _run(case_id, case_dir, manifest)

    assert calls["count"] == 1
    assert _reconcile_messages(case_dir) == []


def test_a_completion_without_the_record_does_not_match_an_artifact_that_sets_a_mapping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = "IR-SW-MISSING-SET"
    case_dir, manifest, calls = _first_run(tmp_path, monkeypatch, case_id, MAPPING)
    _rewrite_meta_entry(case_dir, "swap_files")

    _run(case_id, case_dir, manifest)

    assert calls["count"] == 2
    assert len(_reconcile_messages(case_dir)) == 1
    meta: Any = json.loads(case_dir.joinpath(*CAPABILITY_META).read_text(encoding="utf-8"))
    assert meta["runners"][0]["swap_files"] == MAPPING
