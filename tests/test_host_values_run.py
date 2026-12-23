# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""HV-005〜HV-007: the scheduler builds ``_host_values.json``, hands the declared groups to runners, and reruns on a changed digest.

These drive a real ``run_case_schedule`` over a host that holds both a task-bearing artifact and a
``registry_dir`` artifact, and read the rebuilt file, the runner's ``RunContext.host_values``, the
``_meta.json`` digests and the reconciliation log (docs/design/14-quality-and-ops.md HV-005..HV-007).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from atoami.core import scheduler
from atoami.core.case import CaseManifest, canonicalize_case_request
from atoami.core.host_values import HOST_VALUES_FILE_NAME
from atoami.core.operation_control import request_cancel
from atoami.core.store import load_case_status
from atoami.runners.evtx.hayabusa import HayabusaRunner
from tests.test_host_values import (
    GUID_IFACE,
    GUID_PROFILE,
    GUID_PROFILE2,
    Key,
    add_profile,
    channel_hints,
    full_software_hive,
    software_root,
    write_software,
)
from tests.test_scheduler import (
    HAYABUSA_ONE_RECORD,
    HAYABUSA_TOOL_PATHS,
    _default_scheduler_mapping,
    _fake_hayabusa_writing,
    run_case_schedule,
)

if TYPE_CHECKING:
    from atoami.runners.base import RunContext

HAYABUSA_FUNC = "atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir"
CAPABILITY_META = ("host-1", "evtx-001", "event_timeline", "_meta.json")
HAYABUSA_RUNNER = "atoami.runners.evtx.hayabusa.HayabusaRunner"
#: A ProfileIndex no hive in ``full_software_hive`` claims, so its key can be born conflicting.
CONFLICTED_INDEX = "77"


def _case(tmp_path: Path, case_id: str) -> tuple[Path, CaseManifest, Path, Path]:
    """One host with the task-bearing evtx directory and a SOFTWARE hive beside it."""
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    evtx_dir = tmp_path / f"{case_id}-evtx"
    evtx_dir.mkdir()
    reg_dir = tmp_path / f"{case_id}-reg"
    reg_dir.mkdir()
    write_software(reg_dir / "SOFTWARE", full_software_hive())
    return case_dir, _manifest(case_id, evtx_dir, reg_dir), evtx_dir, reg_dir


def _manifest(case_id: str, evtx_dir: Path, reg_dir: Path) -> CaseManifest:
    """The same case again, with the artifact hashes recomputed from the files as they now stand."""
    return canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {"artifact_id": "evtx-001", "type": "evtx_dir", "path": str(evtx_dir)},
                        {"artifact_id": "reg-001", "type": "registry_dir", "path": str(reg_dir)},
                    ],
                }
            ],
        },
        creation_operation_id="op-create",
    )


def _run(case_id: str, case_dir: Path, manifest: CaseManifest, **kwargs: object) -> None:
    run_case_schedule(
        case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False, **kwargs
    )


def _values(case_dir: Path, host_id: str = "host-1") -> dict:
    return json.loads((case_dir / host_id / HOST_VALUES_FILE_NAME).read_text(encoding="utf-8"))


def _meta_entry(case_dir: Path) -> dict:
    meta = json.loads(case_dir.joinpath(*CAPABILITY_META).read_text(encoding="utf-8"))
    return next(entry for entry in meta["runners"] if entry["runner"].endswith("HayabusaRunner"))


def _rewrite_meta_entry(case_dir: Path, *removals: str) -> None:
    meta_path = case_dir.joinpath(*CAPABILITY_META)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    (entry,) = meta["runners"]
    for name in removals:
        del entry[name]
    meta_path.write_text(json.dumps(meta), encoding="utf-8")


def _reconcile_messages(case_dir: Path) -> list[str]:
    with sqlite3.connect(case_dir / "operations_log.sqlite") as conn:
        return [
            str(row[0])
            for row in conn.execute("SELECT message FROM operation_entries WHERE event_type = 'scheduler_reconcile' AND result_status = 'rejected'")
        ]


def _spy_host_values(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, object]]:
    """Capture what ``RunContext.host_values`` carried for each task, while the real runner still runs."""
    seen: dict[str, dict[str, object]] = {}
    real_run = HayabusaRunner.run

    def spy(self: HayabusaRunner, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        seen[context.artifact_id] = dict(context.host_values)
        return real_run(self, context=context, tool_path=tool_path, artifact_path=artifact_path)

    monkeypatch.setattr(HayabusaRunner, "run", spy)
    return seen


def _profiled_hive(index: int, ssid: bytes) -> Key:
    """A SOFTWARE holding exactly one wlan profile: ``index`` advertising ``ssid``."""
    root = software_root()
    add_profile(root, GUID_IFACE, GUID_PROFILE, index=index, hints=channel_hints(ssid)[1])
    return root


def _conflicting_hive() -> Key:
    """A second SOFTWARE that claims a different SSID for a ProfileIndex the first hive already holds."""
    root = software_root()
    add_profile(root, GUID_IFACE, GUID_PROFILE, index=268435457, hints=channel_hints(b"Other")[1])
    return root


def _wlan_rival_hive(ssid: bytes) -> Key:
    """A SOFTWARE that alone claims ``CONFLICTED_INDEX`` for the SSID it carries."""
    root = software_root()
    add_profile(root, GUID_IFACE, GUID_PROFILE2, index=77, hints=channel_hints(ssid)[1])
    return root


def _warn_on_wlan_conflicts(monkeypatch: pytest.MonkeyPatch) -> None:
    """The step-3 consumer shape: a declaring runner warns about the keys it had to give up."""
    real_run = HayabusaRunner.run

    def run_with_warning(self: HayabusaRunner, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        conflicts = context.host_values.get("wlan_profiles", {}).get("conflicts", set())
        if conflicts:
            context.warnings.append(f"W_HOST_VALUE_CONFLICT: wlan_profiles keys hold more than one value: {', '.join(sorted(conflicts))}")
        return real_run(self, context=context, tool_path=tool_path, artifact_path=artifact_path)

    monkeypatch.setattr(HayabusaRunner, "run", run_with_warning)


def _hayabusa_result(case_dir: Path, case_id: str):
    return load_case_status(case_dir, case_id).results["host-1"]["evtx-001"]["event_timeline"][HAYABUSA_RUNNER]


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_run_rebuilds_the_host_values_file_before_the_first_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-005: the file is written fresh at every run -- before the skip decision, so even a fully skipped run rebuilds it."""
    case_id = "IR-HV-BUILD"
    case_dir, manifest, _, _ = _case(tmp_path, case_id)
    calls = {"count": 0}
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))

    _run(case_id, case_dir, manifest)

    assert calls["count"] == 1
    content = _values(case_dir)
    assert content["case_id"] == case_id
    assert content["host_id"] == "host-1"
    assert [(s["artifact_id"], s["status"]) for s in content["sources"]] == [("reg-001", "read")]
    assert content["groups"]["srum_extensions"]["entries"]

    # The second run skips the runner from the completion marker, yet still rewrites the file.
    (case_dir / "host-1" / HOST_VALUES_FILE_NAME).unlink()
    _run(case_id, case_dir, manifest)

    assert calls["count"] == 1
    assert (case_dir / "host-1" / HOST_VALUES_FILE_NAME).is_file()


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_scoped_run_reads_and_verifies_the_whole_host_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-005: ``--artifact-id`` still reads every registry artifact of the host, and its sha256 is verified."""
    case_id = "IR-HV-SCOPE"
    case_dir, manifest, _, reg_dir = _case(tmp_path, case_id)
    calls = {"count": 0}
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))

    _run(case_id, case_dir, manifest, scope_artifact_id="evtx-001")

    assert [(s["artifact_id"], s["status"]) for s in _values(case_dir)["sources"]] == [("reg-001", "read")]

    (reg_dir / "SOFTWARE").write_bytes((reg_dir / "SOFTWARE").read_bytes() + b"tampered")
    with pytest.raises(ValueError, match="E_INPUT_HASH_MISMATCH"):
        _run(case_id, case_dir, manifest, scope_artifact_id="evtx-001")

    assert calls["count"] == 1


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_run_scoped_to_one_host_leaves_the_other_hosts_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-005: only the hosts the scope holds get a file rebuilt."""
    case_id = "IR-HV-HOSTSCOPE"
    case_dir, manifest, _, _ = _case(tmp_path, case_id)
    other_reg = tmp_path / f"{case_id}-reg2"
    other_reg.mkdir()
    write_software(other_reg / "SOFTWARE", software_root())
    hosts = manifest.hosts[0].model_dump(mode="json") | {"host_id": "host-2"}
    hosts["artifacts"] = [{"artifact_id": "reg-001", "type": "registry_dir", "path": str(other_reg)}]
    second = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [
                        {"artifact_id": "evtx-001", "type": "evtx_dir", "path": str(tmp_path / f"{case_id}-evtx")},
                        {"artifact_id": "reg-001", "type": "registry_dir", "path": str(tmp_path / f"{case_id}-reg")},
                    ],
                },
                hosts,
            ],
        },
        creation_operation_id="op-create",
    )
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, {"count": 0}))

    _run(case_id, case_dir, second, scope_host_id="host-1")

    assert (case_dir / "host-1" / HOST_VALUES_FILE_NAME).is_file()
    assert not (case_dir / "host-2" / HOST_VALUES_FILE_NAME).exists()


def test_a_host_values_file_that_cannot_be_written_fails_the_run_before_any_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-005: with the file unwritable the run fails as E_HOST_VALUES_WRITE_FAILED, and no task is dispatched."""
    case_id = "IR-HV-WRITEFAIL"
    case_dir, manifest, _, _ = _case(tmp_path, case_id)
    calls = {"count": 0}
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))

    def refusing(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(scheduler, "write_host_values", refusing)
    with pytest.raises(ValueError, match="E_HOST_VALUES_WRITE_FAILED"):
        _run(case_id, case_dir, manifest)

    assert calls["count"] == 0
    assert not (case_dir / "host-1" / HOST_VALUES_FILE_NAME).exists()


def test_a_bad_registry_dependency_is_refused_before_the_case_is_touched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-005: host value dependencies pass integrity before status recovery -- cleanup, events and dispatch all wait."""
    case_id = "IR-HV-PREFLIGHT"
    case_dir, manifest, _, reg_dir = _case(tmp_path, case_id)
    status_path = case_dir / "status.json"
    corrupt = b"{ not the case status"
    status_path.write_bytes(corrupt)
    calls = {"count": 0}
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))
    (reg_dir / "SOFTWARE").write_bytes(b"no longer the registered hive")

    with pytest.raises(ValueError, match="E_INPUT_HASH_MISMATCH"):
        _run(case_id, case_dir, manifest, scope_artifact_id="evtx-001")

    assert status_path.read_bytes() == corrupt
    assert not list(case_dir.glob("status.json.corrupt-*"))
    assert calls["count"] == 0
    assert not (case_dir / "host-1" / HOST_VALUES_FILE_NAME).exists()
    log = case_dir / "operations_log.sqlite"
    if log.exists():
        with sqlite3.connect(log) as conn:
            events = {str(row[0]) for row in conn.execute("SELECT DISTINCT event_type FROM operation_entries").fetchall()}
        assert "case_run_start" not in events
        assert "runner_cleanup_orphan_sources" not in events


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_only_the_declared_groups_reach_the_runner_and_its_meta_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-006: the runner receives exactly the entries and conflicts of its declared groups; `_meta.json` records their digests."""
    case_id = "IR-HV-DECLARE"
    case_dir, manifest, _, _ = _case(tmp_path, case_id)
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, {"count": 0}))
    monkeypatch.setattr(HayabusaRunner, "host_value_groups", ("srum_extensions", "wlan_profiles"))
    seen = _spy_host_values(monkeypatch)

    _run(case_id, case_dir, manifest)

    handed = seen["evtx-001"]
    assert set(handed) == {"srum_extensions", "wlan_profiles"}
    assert all(set(group) == {"entries", "conflicts"} for group in handed.values())
    wlan = handed["wlan_profiles"]
    assert wlan["conflicts"] == set()
    assert wlan["entries"]["268435457"]["ssid"] == "Skynet"
    assert wlan["entries"]["268435457"]["profile_guid"] == GUID_PROFILE.lower()
    srum = handed["srum_extensions"]
    assert srum["conflicts"] == set()
    assert all("sources" not in entry for entry in srum["entries"].values())
    content = _values(case_dir)
    assert wlan["entries"] == {key: entry["value"] for key, entry in content["groups"]["wlan_profiles"]["entries"].items()}
    assert _meta_entry(case_dir)["host_value_digests"] == {
        "srum_extensions": content["groups"]["srum_extensions"]["digest"],
        "wlan_profiles": content["groups"]["wlan_profiles"]["digest"],
    }


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_runner_without_declarations_gets_nothing_and_records_the_empty_map(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-006: a runner that declares no group receives an empty mapping and records `{}`."""
    case_id = "IR-HV-NONE"
    case_dir, manifest, _, _ = _case(tmp_path, case_id)
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, {"count": 0}))
    seen = _spy_host_values(monkeypatch)

    _run(case_id, case_dir, manifest)

    assert seen["evtx-001"] == {}
    assert _meta_entry(case_dir)["host_value_digests"] == {}


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_conflicting_second_hive_reruns_only_the_group_that_started_disagreeing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-007: a conflict appearing and vanishing moves the digest, reruns the declaring runner once per change, and stays out of `case_warnings`."""
    case_id = "IR-HV-CONFLICT"
    case_dir, manifest, evtx_dir, reg_dir = _case(tmp_path, case_id)
    calls = {"count": 0}
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))
    monkeypatch.setattr(HayabusaRunner, "host_value_groups", ("srum_extensions", "wlan_profiles"))

    _run(case_id, case_dir, manifest)
    assert calls["count"] == 1
    first = _values(case_dir)["groups"]["wlan_profiles"]
    assert "268435457" in first["entries"]
    assert first["conflicts"] == {}

    second_hive = reg_dir / "SOFTWARE-2"
    write_software(second_hive, _conflicting_hive())
    current = _manifest(case_id, evtx_dir, reg_dir)
    _run(case_id, case_dir, current)

    assert calls["count"] == 2
    second = _values(case_dir)["groups"]["wlan_profiles"]
    assert second["conflicts"].keys() == {"268435457"}
    assert second["entries"] == {key: entry for key, entry in first["entries"].items() if key != "268435457"}
    (message,) = _reconcile_messages(case_dir)
    assert "wlan_profiles" in message
    assert "srum_extensions" not in message
    assert not [warning for warning in load_case_status(case_dir, case_id).case_warnings if "host value" in warning]
    _run(case_id, case_dir, current)
    assert calls["count"] == 2

    second_hive.unlink()
    _run(case_id, case_dir, _manifest(case_id, evtx_dir, reg_dir))

    assert calls["count"] == 3
    third = _values(case_dir)["groups"]["wlan_profiles"]
    assert third["conflicts"] == {}
    assert third["entries"] == first["entries"]
    assert len(_reconcile_messages(case_dir)) == 2


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_key_born_conflicting_and_no_more_moves_the_digest_with_entries_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-007: absent -> conflict -> absent reruns on both transitions with entries never changing, so only the conflict keys can be what the digest hashes."""
    case_id = "IR-HV-ABSENT"
    case_dir, manifest, evtx_dir, reg_dir = _case(tmp_path, case_id)
    calls = {"count": 0}
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))
    monkeypatch.setattr(HayabusaRunner, "host_value_groups", ("wlan_profiles",))
    _warn_on_wlan_conflicts(monkeypatch)

    _run(case_id, case_dir, manifest)
    assert calls["count"] == 1
    first = _values(case_dir)["groups"]["wlan_profiles"]
    assert CONFLICTED_INDEX not in first["entries"]
    assert first["conflicts"] == {}

    write_software(reg_dir / "SOFTWARE-2", _wlan_rival_hive(b"First"))
    write_software(reg_dir / "SOFTWARE-3", _wlan_rival_hive(b"Second"))
    _run(case_id, case_dir, _manifest(case_id, evtx_dir, reg_dir))

    assert calls["count"] == 2, "the entries are identical here, so only the appearing conflict can move the digest"
    second = _values(case_dir)["groups"]["wlan_profiles"]
    assert second["conflicts"].keys() == {CONFLICTED_INDEX}
    assert second["entries"] == first["entries"]
    (message,) = _reconcile_messages(case_dir)
    assert "wlan_profiles" in message
    assert any(warning.startswith("W_HOST_VALUE_CONFLICT") for warning in _hayabusa_result(case_dir, case_id).warnings)

    (reg_dir / "SOFTWARE-2").unlink()
    (reg_dir / "SOFTWARE-3").unlink()
    _run(case_id, case_dir, _manifest(case_id, evtx_dir, reg_dir))

    assert calls["count"] == 3
    third = _values(case_dir)["groups"]["wlan_profiles"]
    assert third["conflicts"] == {}
    assert third["entries"] == first["entries"]
    messages = _reconcile_messages(case_dir)
    assert len(messages) == 2
    assert all("wlan_profiles" in entry for entry in messages)
    assert _hayabusa_result(case_dir, case_id).warnings == []


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_key_neither_hive_held_becomes_a_conflict_with_entries_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-007: a key entering and leaving conflict moves the digest -- and the declaring runner -- while `entries` never changes.

    An index that starts absent, joins as two disagreeing occurrences and leaves again must
    rerun the declaring runner on both transitions even though every surviving entry keeps
    its exact value: the conflicting keys belong to the digest because they decide whether
    a runner records W_HOST_VALUE_CONFLICT (docs/design/08-runner-contract.md 「ホスト共通の値」, ADR-0075).
    """
    case_id = "IR-HV-ABSENT"
    case_dir, manifest, evtx_dir, reg_dir = _case(tmp_path, case_id)
    calls = {"count": 0}
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))
    monkeypatch.setattr(HayabusaRunner, "host_value_groups", ("wlan_profiles",))

    _run(case_id, case_dir, manifest)
    assert calls["count"] == 1
    first = _values(case_dir)["groups"]["wlan_profiles"]
    assert "268435999" not in first["entries"]
    assert first["conflicts"] == {}

    write_software(reg_dir / "SOFTWARE-B", _profiled_hive(268435999, b"One"))
    write_software(reg_dir / "SOFTWARE-C", _profiled_hive(268435999, b"Two"))
    current = _manifest(case_id, evtx_dir, reg_dir)
    _run(case_id, case_dir, current)

    assert calls["count"] == 2
    second = _values(case_dir)["groups"]["wlan_profiles"]
    assert second["conflicts"].keys() == {"268435999"}
    assert second["entries"] == first["entries"]

    _run(case_id, case_dir, current)
    assert calls["count"] == 2

    (reg_dir / "SOFTWARE-B").unlink()
    (reg_dir / "SOFTWARE-C").unlink()
    _run(case_id, case_dir, _manifest(case_id, evtx_dir, reg_dir))

    assert calls["count"] == 3
    fourth = _values(case_dir)["groups"]["wlan_profiles"]
    assert fourth["conflicts"] == {}
    assert fourth["entries"] == first["entries"]
    assert len(_reconcile_messages(case_dir)) == 2


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_completion_without_a_digest_record_runs_the_declaring_runner_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-007: a completion made before the digests existed is not trusted for a declaring runner; the skip it refused is logged."""
    case_id = "IR-HV-MISSING"
    case_dir, manifest, _, _ = _case(tmp_path, case_id)
    calls = {"count": 0}
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))
    monkeypatch.setattr(HayabusaRunner, "host_value_groups", ("wlan_profiles",))

    _run(case_id, case_dir, manifest)
    _rewrite_meta_entry(case_dir, "host_value_digests")

    _run(case_id, case_dir, manifest)

    assert calls["count"] == 2
    (message,) = _reconcile_messages(case_dir)
    assert "wlan_profiles" in message


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_an_undeclared_runner_skips_even_with_no_digest_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-007: a runner that declares nothing is never compared, so a missing record still skips it."""
    case_id = "IR-HV-UNDECLARED"
    case_dir, manifest, _, _ = _case(tmp_path, case_id)
    calls = {"count": 0}
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))

    _run(case_id, case_dir, manifest)
    _rewrite_meta_entry(case_dir, "host_value_digests")

    _run(case_id, case_dir, manifest)

    assert calls["count"] == 1
    assert _reconcile_messages(case_dir) == []


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_run_canceled_before_it_starts_makes_no_differential_decision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A request accepted before the run began ends it canceled, without deciding anything about the tasks it will not run.

    Comparing the recorded host-value digests against values that were never built would write a
    ``scheduler_reconcile`` rejection for a mismatch that never happened and explain a re-run that
    will not (docs/design/07「キャンセル」, CA-003 F-0069).
    """
    case_id = "IR-HV-PRECANCEL"
    case_dir, manifest, _, _ = _case(tmp_path, case_id)
    calls = {"count": 0}
    monkeypatch.setattr(HAYABUSA_FUNC, _fake_hayabusa_writing(HAYABUSA_ONE_RECORD, calls))
    monkeypatch.setattr(HayabusaRunner, "host_value_groups", ("wlan_profiles",))

    _run(case_id, case_dir, manifest)
    meta_before = case_dir.joinpath(*CAPABILITY_META).read_bytes()
    values_before = (case_dir / "host-1" / HOST_VALUES_FILE_NAME).read_bytes()
    assert _reconcile_messages(case_dir) == []
    assert _meta_entry(case_dir)["host_value_digests"]["wlan_profiles"] == _values(case_dir)["groups"]["wlan_profiles"]["digest"]

    request_cancel(case_dir=case_dir, operation_id="op-precancel", actor_username="tester")
    canceled = scheduler.run_case_schedule(
        case_id=case_id,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths=HAYABUSA_TOOL_PATHS,
        capability_mapping=_default_scheduler_mapping(),
        export_normalized_json=False,
        operation_id="op-precancel",
    )

    assert canceled is True
    assert calls["count"] == 1
    assert _reconcile_messages(case_dir) == []
    assert case_dir.joinpath(*CAPABILITY_META).read_bytes() == meta_before
    assert (case_dir / "host-1" / HOST_VALUES_FILE_NAME).read_bytes() == values_before
    assert _hayabusa_result(case_dir, case_id).status == "completed"
