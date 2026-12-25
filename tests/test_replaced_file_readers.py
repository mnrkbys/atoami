# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Readers of files that are rewritten by replacing them, while Windows refuses or does not find one for a moment.

A reader that gives up at once answers that the case, the job or the record is not there. The refusals are a stand-in that fails a given
number of times, the platform is named as Windows, and the waits are recorded instead of slept.
"""

# ruff: noqa: S101, SLF001

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from atoami import atomic_io
from atoami.core import adhoc_jobs, meta, store
from atoami.core.case import read_recorded_case_id
from atoami.mcp import catalog, memory_region_coverage, read_scope, search_strings

if TYPE_CHECKING:
    from collections.abc import Callable

_CASE_YAML = """\
case_id: IR-1
hosts:
  - host_id: h1
    artifacts:
      - artifact_id: derived_files-001
        type: derived_files
        registered_at: "2026-01-01T00:00:00Z"
        metadata: {derived_from: {artifact_id: memory_dir-001, operation_id: op-1}}
"""


def _case_yaml(tmp_path: Path) -> Path:
    path = tmp_path / "IR-1" / "case.yaml"
    path.parent.mkdir()
    path.write_text(_CASE_YAML, encoding="utf-8")
    return path


def _json(path: Path, content: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


def _catalog(tmp_path: Path) -> tuple[str, Callable[[], object], object]:
    _case_yaml(tmp_path)
    return "case.yaml", lambda: (catalog._read_mapping(tmp_path, "IR-1") or {}).get("case_id"), "IR-1"


def _coverage(tmp_path: Path) -> tuple[str, Callable[[], object], object]:
    case_dir = _case_yaml(tmp_path).parent
    return "case.yaml", lambda: list(memory_region_coverage._registered_dumps(case_dir, "h1", "memory_dir-001")), ["derived_files-001"]


def _identity(tmp_path: Path) -> tuple[str, Callable[[], object], object]:
    path = _case_yaml(tmp_path)
    return "case.yaml", lambda: read_recorded_case_id(path), "IR-1"


def _status(tmp_path: Path) -> tuple[str, Callable[[], object], object]:
    path = _json(tmp_path / "status.json", store.default_case_status("IR-1").model_dump(mode="json"))
    return "status.json", lambda: store._read_case_status(path, "IR-1").case_id, "IR-1"


def _job(tmp_path: Path) -> tuple[str, Callable[[], object], object]:
    _json(adhoc_jobs.job_json_path(tmp_path, "op-1"), {"operation_id": "op-1"})
    return "job.json", lambda: adhoc_jobs.read_job(tmp_path, "op-1"), {"operation_id": "op-1"}


def _meta(tmp_path: Path) -> tuple[str, Callable[[], object], object]:
    path = _json(tmp_path / "_meta.json", {"runners": []})
    return "_meta.json", lambda: meta.load_meta_json(path), {"runners": []}


def _profile(tmp_path: Path) -> tuple[str, Callable[[], object], object]:
    path = _json(tmp_path / "extract_manifest.json", {"volumes": [{"profile_name": "windows", "profile_sha256": "0" * 64}]})
    return "extract_manifest.json", lambda: read_scope._profile_applied(path), True


def _extract_record(tmp_path: Path) -> tuple[str, Callable[[], object], object]:
    derived = {"artifact_id": "unallocated_strings-001", "sha256": "0" * 64, "files": []}
    _json(tmp_path / "h1" / "extracted" / "disk_image-001" / "extract_manifest.json", {"volumes": [{"derived_artifacts": [derived]}]})
    target = SimpleNamespace(derived_from={"artifact_id": "disk_image-001"}, case_dir=tmp_path, host_id="h1", artifact_id="unallocated_strings-001")
    return "extract_manifest.json", lambda: search_strings._extract_record(target) is not None, True  # type: ignore[arg-type]


_READERS = [_catalog, _coverage, _identity, _status, _job, _meta, _profile, _extract_record]


@pytest.mark.parametrize("reader", _READERS)
def test_a_reader_gets_the_file_after_a_few_refusals_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: Callable[[Path], tuple[str, Callable[[], object], object]]
) -> None:
    name, read, expected = reader(tmp_path)
    slept: list[float] = []
    monkeypatch.setattr(atomic_io.time, "sleep", slept.append)
    monkeypatch.setattr(atomic_io.sys, "platform", "win32")
    real = Path.read_text
    left = [3]

    def stand_in(self: Path, *args: object, **kwargs: object) -> str:
        if self.name == name and left[0]:
            left[0] -= 1
            raise PermissionError
        return real(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", stand_in)

    assert read() == expected
    assert len(slept) == 3


@pytest.mark.parametrize(("platform", "slept"), [("win32", [0.02]), ("linux", [])])
def test_a_case_directory_without_case_yaml_costs_a_listing_one_short_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, slept: list[float]
) -> None:
    (tmp_path / "IR-1").mkdir()
    waits: list[float] = []
    monkeypatch.setattr(atomic_io.time, "sleep", waits.append)
    monkeypatch.setattr(atomic_io.sys, "platform", platform)

    assert catalog._read_mapping(tmp_path, "IR-1") is None
    assert waits == slept


def test_an_absent_job_is_answered_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(atomic_io.time, "sleep", waits.append)
    monkeypatch.setattr(atomic_io.sys, "platform", "win32")

    assert adhoc_jobs.read_job(tmp_path, "op-none") is None
    assert waits == []


@pytest.mark.parametrize(("directory", "slept"), [(True, [0.02]), (False, [])])
def test_a_metadata_file_is_looked_for_again_only_where_its_capability_has_a_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, directory: bool, slept: list[float]
) -> None:
    """Discovery asks after every capability of every artifact, so one that was never analyzed must not cost a wait."""
    capability_dir = tmp_path / "event_timeline"
    if directory:
        capability_dir.mkdir()
    waits: list[float] = []
    monkeypatch.setattr(atomic_io.time, "sleep", waits.append)
    monkeypatch.setattr(atomic_io.sys, "platform", "win32")

    assert meta.load_meta_json(capability_dir / "_meta.json") == {}
    assert waits == slept


@pytest.mark.parametrize("name", ["_meta.json", "status.json"])
def test_a_file_that_one_look_does_not_find_is_read_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Neither reader asks ``exists()`` first: that one look could fall on the replacement and answer "nothing recorded"."""
    if name == "_meta.json":
        _json(tmp_path / name, {"runners": []})

        def read() -> object:
            return meta.load_meta_json(tmp_path / name)

        expected: object = {"runners": []}
    else:
        status = store.default_case_status("IR-1").model_dump(mode="json")
        status["warnings"] = ["recorded"]
        _json(tmp_path / name, status)

        def read() -> object:
            return store.load_case_status(tmp_path, "IR-1").warnings

        expected = ["recorded"]
    monkeypatch.setattr(atomic_io.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(atomic_io.sys, "platform", "win32")
    real_read, real_exists = Path.read_text, Path.exists
    missed: list[str] = []

    def not_found_once(self: Path) -> bool:
        if self.name == name and not missed:
            missed.append("looked")
            return True
        return False

    def read_text(self: Path, *args: object, **kwargs: object) -> str:
        if not_found_once(self):
            raise FileNotFoundError
        return real_read(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(Path, "exists", lambda self, **kwargs: False if not_found_once(self) else real_exists(self, **kwargs))

    assert read() == expected
