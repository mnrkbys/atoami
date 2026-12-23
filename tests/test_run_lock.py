# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Case execution lock behaviour (docs/design/07-job-scheduler.md「ケース実行ロック」)."""

from __future__ import annotations

import errno
import json
import sqlite3
from pathlib import Path
from typing import Self

import pytest

from atoami.cli import background, case_commands, main
from atoami.core import run_lock as run_lock_module
from atoami.core.operation_control import (
    cancel_request_path,
    is_cancel_requested,
    request_cancel,
)
from atoami.core.run_lock import (
    adopt_reserved_run_lock,
    case_run_lock,
    describe_lock_holder,
    read_lock_holder,
    release_reservation,
    release_run_lock,
    reserve_run_lock,
    run_lock_path,
)
from tests.subprocess_support import patch_subprocess

CASE_ID = "IR-LOCK-001"


def _hold(case_dir: Path, *, operation: str = "run"):
    return case_run_lock(
        case_dir=case_dir,
        case_id=CASE_ID,
        operation=operation,
        operation_id="op-1",
        actor_username="tester",
    )


def _create_case(cases_dir: Path) -> Path:
    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    return cases_dir / CASE_ID


def _operation_events(case_dir: Path) -> list[tuple[str, str]]:
    with sqlite3.connect(case_dir / "operations_log.sqlite") as conn:
        return conn.execute("SELECT event_type, result_status FROM operation_entries ORDER BY id").fetchall()


def test_lock_records_its_holder_and_is_released_on_exit(tmp_path):
    """7章: 保持中のみ存在し、保持者を記録する。"""
    case_dir = tmp_path / CASE_ID
    case_dir.mkdir(parents=True)

    with _hold(case_dir, operation="extract"):
        holder = read_lock_holder(case_dir)
        assert holder is not None
        assert holder["case_id"] == CASE_ID
        assert holder["operation"] == "extract"
        assert holder["actor_username"] == "tester"
        assert holder["pid"] > 0
        assert holder["acquired_at"].endswith("Z")

    assert not run_lock_path(case_dir).exists()
    assert read_lock_holder(case_dir) is None


def test_lock_is_released_when_the_block_raises(tmp_path):
    """異常終了でないエラーはロックを残さない。残るのはプロセスごと落ちた場合だけ。"""
    case_dir = tmp_path / CASE_ID
    case_dir.mkdir(parents=True)

    def _boom() -> None:
        msg = "boom"
        raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="boom"), _hold(case_dir):
        _boom()

    assert not run_lock_path(case_dir).exists()


def test_second_acquisition_is_rejected_with_the_holder_in_the_message(tmp_path):
    """7章: 取得できない場合はE_STATE_CONFLICT_RUNNINGで拒否し、待機・リトライはしない。"""
    case_dir = tmp_path / CASE_ID
    case_dir.mkdir(parents=True)

    def _acquire_again() -> None:
        with _hold(case_dir, operation="delete-case"):
            pass  # pragma: no cover -- the acquisition above must raise

    with _hold(case_dir, operation="run"), pytest.raises(RuntimeError) as excinfo:
        _acquire_again()

    message = str(excinfo.value)
    assert "E_STATE_CONFLICT_RUNNING" in message
    assert "operation=run" in message
    assert "unlock --case-id" in message


def test_a_damaged_lock_file_still_counts_as_held(tmp_path):
    """ロックはファイルの存在そのもの。中身が壊れていても解放扱いにはしない。"""
    case_dir = tmp_path / CASE_ID
    case_dir.mkdir(parents=True)
    run_lock_path(case_dir).write_text("not json", encoding="utf-8")

    assert read_lock_holder(case_dir) == {}
    assert describe_lock_holder({}) == "holder unknown"
    with pytest.raises(RuntimeError, match="E_STATE_CONFLICT_RUNNING"), _hold(case_dir):
        pass  # pragma: no cover -- the acquisition must raise


def test_acquiring_on_a_missing_case_directory_reports_not_found(tmp_path):
    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"), _hold(tmp_path / "absent"):
        pass  # pragma: no cover -- the acquisition must raise


def test_release_returns_the_holder_and_is_a_no_op_when_unlocked(tmp_path):
    case_dir = tmp_path / CASE_ID
    case_dir.mkdir(parents=True)

    assert release_run_lock(case_dir) is None

    with _hold(case_dir, operation="run"):
        released = release_run_lock(case_dir)

    assert released is not None
    assert released["operation"] == "run"


def test_delete_case_is_rejected_while_the_case_is_locked(tmp_path, capsys):
    """7章: 破壊的操作はロック保持中のケースに対して拒否される。4章の破壊的操作共通安全策。"""
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    run_lock_path(case_dir).write_text(json.dumps({"operation": "extract", "pid": 4242}), encoding="utf-8")

    assert main(["delete-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--confirm"]) == 1

    assert "E_STATE_CONFLICT_RUNNING" in capsys.readouterr().err
    assert case_dir.exists()


def test_add_artifact_is_rejected_while_the_case_is_locked(tmp_path, capsys):
    """7章: `case.yaml`の全体書き戻しを直列化するため、add系もロックを取得する。"""
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    assert main(["add-host", "--case-id", CASE_ID, "--host-id", "DC01", "--os", "windows", "--cases-dir", str(cases_dir)]) == 0

    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    run_lock_path(case_dir).write_text(json.dumps({"operation": "run", "pid": 4242}), encoding="utf-8")

    exit_code = main(
        [
            "add-artifact",
            "--case-id",
            CASE_ID,
            "--host-id",
            "DC01",
            "--type",
            "evtx_dir",
            "--path",
            str(evtx_dir),
            "--cases-dir",
            str(cases_dir),
        ],
    )

    assert exit_code == 1
    assert "E_STATE_CONFLICT_RUNNING" in capsys.readouterr().err
    # 拒否された操作は case.yaml を変更しない
    manifest = (case_dir / "case.yaml").read_text(encoding="utf-8")
    assert "evtx_dir" not in manifest


def test_unlock_requires_confirm_then_releases_and_records_the_release(tmp_path, capsys):
    """7章・11.1節: 解除は明示操作に限り、`run_lock_released`として記録する。"""
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    run_lock_path(case_dir).write_text(json.dumps({"operation": "run", "pid": 4242}), encoding="utf-8")

    assert main(["unlock", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 1
    assert "E_INPUT_CONFIRM_REQUIRED" in capsys.readouterr().err
    assert run_lock_path(case_dir).exists()

    assert main(["unlock", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    assert not run_lock_path(case_dir).exists()
    assert _operation_events(case_dir)[-1] == ("run_lock_released", "success")


def test_unlock_on_an_unlocked_case_succeeds_without_recording_anything(tmp_path, capsys):
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)

    assert main(["unlock", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    assert "holds no run lock" in capsys.readouterr().out
    assert _operation_events(case_dir) == [("case_create", "success")]


def test_a_worker_that_fails_before_taking_the_lock_hands_the_reservation_back(tmp_path, capsys):
    """7章「バックグラウンド実行」: 予約したまま終了したワーカーがケースを塞いではならない。"""
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    reserve_run_lock(
        case_dir=case_dir,
        case_id=CASE_ID,
        operation="run",
        operation_id="op-worker",
        actor_username="tester",
    )

    # An empty case is rejected while the task list is still being built, well before
    # the worker reaches the lock it was handed.
    exit_code = main(
        [
            "run",
            "--case-id",
            CASE_ID,
            "--cases-dir",
            str(cases_dir),
            "--_background-worker",
            "--_operation-id",
            "op-worker",
        ],
    )

    assert exit_code == 1
    assert "E_NO_SUPPORTED_ARTIFACT" in capsys.readouterr().err
    assert read_lock_holder(case_dir) is None


def _reserve(case_dir: Path, operation_id: str) -> None:
    reserve_run_lock(
        case_dir=case_dir,
        case_id=CASE_ID,
        operation="run",
        operation_id=operation_id,
        actor_username="tester",
    )


def test_a_reservation_dropped_after_a_cancel_leaves_the_next_operation_cancellable(tmp_path):
    """7章「検出経路」: キャンセル要求は名指しした操作より長生きしてはならない。

    予約状態もキャンセル可能な状態である以上、引継ぎ前に終了した操作の要求は、予約の解除
    とともに取り下げなければならない。要求は操作の終了とともに消えるという不変条件であり、
    次の操作が正常にキャンセルできることはその帰結である。
    """
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    _reserve(case_dir, "op-old")
    assert request_cancel(case_dir=case_dir, operation_id="op-old", actor_username="tester") is True

    # The worker is rejected before it ever adopts the reservation.
    assert release_reservation(case_dir=case_dir, operation_id="op-old") is True
    assert not cancel_request_path(case_dir, "op-old").exists()

    _reserve(case_dir, "op-new")
    assert request_cancel(case_dir=case_dir, operation_id="op-new", actor_username="tester") is True
    assert is_cancel_requested(case_dir=case_dir, operation_id="op-new") is True


def test_dropping_a_reservation_leaves_another_operations_request_alone(tmp_path):
    """要求の取り下げは名指しされた操作だけの権利である。他操作宛の要求は消さない。"""
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    _reserve(case_dir, "op-old")
    assert request_cancel(case_dir=case_dir, operation_id="op-other", actor_username="tester") is True

    assert release_reservation(case_dir=case_dir, operation_id="op-old") is True

    assert is_cancel_requested(case_dir=case_dir, operation_id="op-other") is True


def _cancel_racing_with(case_dir: Path, monkeypatch, *, before: bool, then=None):
    """Run the reservation drop inside ``cancel``, at one side of its request write.

    ``cancel_case()`` reads the holder, then writes the request. The interleaving that
    matters happens between those two, and it cannot be reached by ordering the calls
    from outside: the barrier goes where the window is, by driving the drop from inside
    the patched ``request_cancel``. ``before`` puts the whole drop -- withdrawal and
    unlink -- ahead of the write; otherwise the drop follows it.
    """
    real_request_cancel = case_commands.request_cancel

    def _barrier(**kwargs: object):
        if before:
            assert release_reservation(case_dir=case_dir, operation_id="op-old") is True
            return real_request_cancel(**kwargs)
        requested = real_request_cancel(**kwargs)
        assert release_reservation(case_dir=case_dir, operation_id="op-old") is True
        if then is not None:
            then()
        return requested

    monkeypatch.setattr(case_commands, "request_cancel", _barrier)


@pytest.mark.parametrize("before", [True, False], ids=["drop-before-the-write", "drop-after-the-write"])
def test_a_cancel_racing_the_reservation_drop_leaves_no_request_behind(tmp_path, monkeypatch, before):
    """7章「検出経路」: 予約解除と並行する`cancel`も、要求を操作より長生きさせない。

    `cancel`はholderを読んでから要求を書くまでlockを再検証しないため、その間に対象操作が
    予約を解除して終了しうる。解除側の取り下げが書き込みより前に走れば見逃し、後に走れば
    間に合う。どちらの順序でも要求が残らないことが要件である。
    """
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    _reserve(case_dir, "op-old")
    _cancel_racing_with(case_dir, monkeypatch, before=before)

    assert main(["cancel", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0

    assert not cancel_request_path(case_dir, "op-old").exists()
    # The point of the invariant: whatever starts next can still be stopped.
    _reserve(case_dir, "op-new")
    assert request_cancel(case_dir=case_dir, operation_id="op-new", actor_username="tester") is True
    assert is_cancel_requested(case_dir=case_dir, operation_id="op-new") is True


def test_a_cancel_racing_the_drop_does_not_withdraw_its_successors_request(tmp_path, monkeypatch, capsys):
    """後継操作宛の要求は、先行操作のcleanupが到達してよい範囲の外にある。

    要求の取り下げが「保持者と一致しない要求を消す」ではなく「自分宛の要求を消す」で
    なければならない理由である。競合の後始末が、直後に始まった操作への有効な停止指示を
    巻き添えにしてはならない。
    """
    monkeypatch.setattr("atoami.cli.case_commands.CANCEL_WAIT_SECONDS", 0.2)
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    _reserve(case_dir, "op-old")

    def _successor_takes_over() -> None:
        _reserve(case_dir, "op-new")
        assert request_cancel(case_dir=case_dir, operation_id="op-new", actor_username="tester") is True

    _cancel_racing_with(case_dir, monkeypatch, before=False, then=_successor_takes_over)

    # op-new holds the case and never releases it, so this cancel gives up waiting.
    assert main(["cancel", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 1
    assert "E_STATE_CANCEL_TIMEOUT" in capsys.readouterr().err

    assert not cancel_request_path(case_dir, "op-old").exists()
    assert is_cancel_requested(case_dir=case_dir, operation_id="op-new") is True


def test_a_worker_canceled_while_reserved_withdraws_the_request_when_it_fails_early(tmp_path, capsys):
    """予約中にcancelされたワーカーが引継ぎ前に失敗しても、要求を残さない。"""
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    _reserve(case_dir, "op-worker")
    assert request_cancel(case_dir=case_dir, operation_id="op-worker", actor_username="tester") is True

    exit_code = main(
        [
            "run",
            "--case-id",
            CASE_ID,
            "--cases-dir",
            str(cases_dir),
            "--_background-worker",
            "--_operation-id",
            "op-worker",
        ],
    )

    assert exit_code == 1
    assert "E_NO_SUPPORTED_ARTIFACT" in capsys.readouterr().err
    assert read_lock_holder(case_dir) is None
    assert not cancel_request_path(case_dir, "op-worker").exists()


def test_cancel_on_an_idle_case_is_rejected(tmp_path, capsys):
    """7章「キャンセル」: ロック不在は`E_STATE_NOT_RUNNING`。"""
    cases_dir = tmp_path / "cases"
    _create_case(cases_dir)

    assert main(["cancel", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 1

    assert "E_STATE_NOT_RUNNING" in capsys.readouterr().err


def test_cancel_reports_a_lock_whose_operation_id_cannot_address_a_request(tmp_path, capsys):
    """7章「検出経路」: 要求はoperation ID宛のファイルであり、宛先にできないIDは状態競合として報告する。

    要求ファイル名にできない文字を含むlockは、破損・手動作成・旧外部呼出元から現に生じうる。
    ここで弾かないと、パス生成の裸の`ValueError`が未分類の失敗として利用者へ出るため、
    キャンセル不能であることを規定の`E_STATE_*`で説明できなくなる。
    """
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    holder = {"case_id": CASE_ID, "operation": "run", "operation_id": "op:1", "pid": 4242}
    run_lock_path(case_dir).write_text(json.dumps(holder), encoding="utf-8")

    assert main(["cancel", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 1

    stderr = capsys.readouterr().err
    assert "E_STATE_CONFLICT_RUNNING" in stderr
    assert "cannot be canceled" in stderr
    # The refused command must not have touched the lock it found.
    assert read_lock_holder(case_dir) == holder


def test_cancel_gives_up_on_a_lock_its_worker_never_releases(tmp_path, capsys, monkeypatch):
    """7章「キャンセル完了条件」: 残留ロックを待ち続けず、`unlock`へ誘導して打ち切る。"""
    monkeypatch.setattr("atoami.cli.case_commands.CANCEL_WAIT_SECONDS", 0.2)
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    # A worker that died without releasing: the lock is not reclaimed automatically.
    run_lock_path(case_dir).write_text(
        json.dumps({"case_id": CASE_ID, "operation": "run", "operation_id": "op-dead", "pid": 4242}),
        encoding="utf-8",
    )

    assert main(["cancel", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 1

    stderr = capsys.readouterr().err
    assert "E_STATE_CANCEL_TIMEOUT" in stderr
    assert "unlock --case-id" in stderr
    # The request stays in effect so a worker that is merely slow still stops: the
    # holder it was addressed to is still there, so nothing withdraws it.
    assert cancel_request_path(case_dir, "op-dead").exists()
    assert _operation_events(case_dir)[-1] == ("case_cancel", "success")


_EVTX_RUN_CONFIG = (
    "capabilities:\n"
    "  event_timeline:\n"
    "    artifact_types: [evtx_dir]\n"
    "    runners:\n"
    "      - class: atoami.runners.evtx.hayabusa.HayabusaRunner\n"
    "        os: [windows]\n"
    "        enabled: true\n"
)


def _create_case_with_artifact(tmp_path: Path, cases_dir: Path) -> tuple[Path, list[str]]:
    """Create a case holding one evtx_dir artifact, and the run options that resolve it."""
    case_dir = _create_case(cases_dir)
    assert main(["add-host", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", "host-1", "--os", "windows"]) == 0

    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("dummy", encoding="utf-8")
    add_artifact = ["add-artifact", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]
    add_artifact += ["--host-id", "host-1", "--type", "evtx_dir", "--path", str(evtx_dir), "--artifact-id", "evtx-001"]
    assert main(add_artifact) == 0

    config_path = tmp_path / "config.yaml"
    config_path.write_text(_EVTX_RUN_CONFIG, encoding="utf-8")
    tools_config = tmp_path / "tools.yaml"
    tools_config.write_text("tools: {}\n", encoding="utf-8")
    return case_dir, ["--config", str(config_path), "--tools-config", str(tools_config)]


def test_a_foreground_run_holds_the_case_before_it_reads_the_manifest(tmp_path, monkeypatch):
    """7章「取得の順序」: ロックは対象リソースの読み込みより先に取得する。"""
    from atoami.cli import run_command

    cases_dir = tmp_path / "cases"
    case_dir, options = _create_case_with_artifact(tmp_path, cases_dir)

    holder_at_read: dict[str, object] = {}
    real_loader = run_command._load_manifest_or_raise

    def _record_holder(base_dir: Path, case_id: str):
        holder_at_read.update(read_lock_holder(case_dir) or {})
        return real_loader(base_dir, case_id)

    monkeypatch.setattr(run_command, "_load_manifest_or_raise", _record_holder)

    main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), *options])

    assert holder_at_read.get("operation") == "run"
    assert holder_at_read.get("case_id") == CASE_ID


def test_a_case_mutation_started_while_a_run_resolves_is_refused(tmp_path, monkeypatch, capsys):
    """7章: 読み込みとスケジューリングの間に他プロセスのケース更新が入る余地を残さない。

    ここが空いていると、`run`は削除済みアーティファクトを古いパス・古いハッシュのまま
    スケジュールできてしまう。ロック取得前にマニフェストを読んでいたときの実際の窓である。
    """
    from atoami.cli import run_command

    cases_dir = tmp_path / "cases"
    case_dir, options = _create_case_with_artifact(tmp_path, cases_dir)

    mutation: dict[str, object] = {}
    real_loader = run_command._load_manifest_or_raise

    def _mutate_then_load(base_dir: Path, case_id: str):
        # The concurrent operation the lock exists to exclude, run at the exact moment
        # the foreground command reads the case definition it will schedule from.
        delete = ["delete-artifact", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]
        delete += ["--host-id", "host-1", "--artifact-id", "evtx-001", "--confirm"]
        mutation["rc"] = main(delete)
        mutation["stderr"] = capsys.readouterr().err
        return real_loader(base_dir, case_id)

    monkeypatch.setattr(run_command, "_load_manifest_or_raise", _mutate_then_load)

    main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), *options])

    assert mutation["rc"] == 1
    assert "E_STATE_CONFLICT_RUNNING" in str(mutation["stderr"])
    # The artifact the run resolved is still the one the case defines.
    assert "evtx-001" in (case_dir / "case.yaml").read_text(encoding="utf-8")


def test_a_foreground_run_rejected_before_scheduling_hands_the_case_back(tmp_path, capsys):
    """予約したまま終了した前景コマンドがケースを塞いではならない。"""
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)

    # An empty case is rejected while the task list is still being built, before the
    # scheduler block that would have adopted the reservation.
    assert main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 1

    assert "E_NO_SUPPORTED_ARTIFACT" in capsys.readouterr().err
    assert read_lock_holder(case_dir) is None


def test_a_foreground_reanalyze_returning_non_zero_hands_the_case_back(tmp_path, capsys):
    """スコープ検証は例外ではなく戻り値1で失敗する経路であり、解放はそちらも通る。"""
    cases_dir = tmp_path / "cases"
    case_dir, options = _create_case_with_artifact(tmp_path, cases_dir)

    reanalyze = ["reanalyze", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", "absent", *options]
    assert main(reanalyze) == 1

    assert "E_INPUT_NOT_FOUND" in capsys.readouterr().err
    assert read_lock_holder(case_dir) is None


def test_a_foreground_run_on_a_locked_case_names_the_holder_and_the_way_out(tmp_path, capsys):
    """予約の失敗も取得の失敗と同じ拒否である以上、同じ内容を報告する。"""
    cases_dir = tmp_path / "cases"
    case_dir, options = _create_case_with_artifact(tmp_path, cases_dir)
    run_lock_path(case_dir).write_text(json.dumps({"operation": "extract", "pid": 4242}), encoding="utf-8")

    assert main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), *options]) == 1

    stderr = capsys.readouterr().err
    assert "E_STATE_CONFLICT_RUNNING" in stderr
    assert "operation=extract" in stderr
    assert "unlock --case-id" in stderr
    # The refused command must not have touched the lock it found.
    assert read_lock_holder(case_dir) == {"operation": "extract", "pid": 4242}


# ---------------------------------------------------------------------------
# Reservation setup that fails partway (F-0028)
# ---------------------------------------------------------------------------


def _background_run(cases_dir: Path, *extra: str) -> int:
    return main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--background", *extra])


def test_a_lock_whose_payload_cannot_be_written_leaves_the_case_unlocked(tmp_path, monkeypatch):
    """The file's existence is the lock, so a half-taken one must not survive.

    A write that fails after the exclusive create left the case locked by an operation
    that never began, with a record too short to name its holder to ``unlock``.
    """
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)

    def _no_space(*_args: object, **_kwargs: object) -> str:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(run_lock_module.json, "dumps", _no_space)
    with pytest.raises(RuntimeError, match="E_DISK_FULL.*No space left on device"), _hold(case_dir):
        pass  # pragma: no cover -- acquisition raises before the block runs
    monkeypatch.undo()

    assert not run_lock_path(case_dir).exists()
    # The proof that matters: the case is still usable without a manual unlock.
    with _hold(case_dir):
        assert read_lock_holder(case_dir) is not None


def test_a_background_launch_that_cannot_create_its_log_directory_hands_the_case_back(tmp_path):
    """7章「バックグラウンド実行」: ワーカーが起動しなかった予約は予約した側が解除する。"""
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    # A file where the operations directory belongs: mkdir cannot pass through it.
    (case_dir / ".operations").write_text("not a directory", encoding="utf-8")

    with pytest.raises(OSError):
        _background_run(cases_dir)

    assert read_lock_holder(case_dir) is None


def test_a_background_launch_whose_log_file_cannot_be_opened_hands_the_case_back(tmp_path):
    """The reservation is released for every failure before the spawn, not just the spawn."""
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    operation_id = "op-log-open"
    # A directory where stdout.log belongs: opening it for writing cannot succeed.
    (case_dir / ".operations" / operation_id / "stdout.log").mkdir(parents=True)

    with pytest.raises(OSError):
        _background_run(cases_dir, "--_operation-id", operation_id)

    assert read_lock_holder(case_dir) is None


def test_a_background_launch_whose_worker_cannot_be_spawned_hands_the_case_back(tmp_path, monkeypatch):
    """The spawn failure was already released; this holds that behaviour in place."""
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)

    spawn_failure = OSError("cannot start the worker")

    def _no_exec(*_args: object, **_kwargs: object) -> None:
        raise spawn_failure

    patch_subprocess(monkeypatch, background, "Popen", _no_exec)

    with pytest.raises(OSError, match="cannot start the worker"):
        _background_run(cases_dir)

    assert read_lock_holder(case_dir) is None


class _RaisesOnClose:
    """A file handle whose close fails, the way a full or disconnected volume does.

    The launcher's ``with`` closes the log files *after* the spawn has returned, so
    this is how a failure reaches the cleanup path with a worker already alive.
    """

    def __init__(self, handle) -> None:
        self._handle = handle

    def __getattr__(self, name: str) -> object:
        return getattr(self._handle, name)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._handle.close()
        msg = "the log file could not be flushed"
        raise OSError(msg)


_REAL_PATH_OPEN = Path.open


def _open_with_a_failing_stderr_close(self: Path, *args: object, **kwargs: object) -> object:
    """``Path.open`` that hands back a stderr log whose close fails after the spawn."""
    handle = _REAL_PATH_OPEN(self, *args, **kwargs)
    return _RaisesOnClose(handle) if self.name == "stderr.log" else handle


class _FakeWorker:
    """A spawned process the launcher can observe, without anything being started.

    ``exit_code`` None means still running; anything else means the process is gone,
    which is the observation that tells a dead worker from a slow one.
    """

    def __init__(self, exit_code: int | None) -> None:
        self._exit_code = exit_code

    def poll(self) -> int | None:
        return self._exit_code


def _patch_handoff_timings(monkeypatch) -> None:
    """Shrink the launcher's waits; what is under test is the decision, not the delay."""
    monkeypatch.setattr(background, "_ADOPTION_WAIT_SECONDS", 0.5)
    monkeypatch.setattr(background, "_EXIT_SETTLE_SECONDS", 0.1)


def test_a_worker_that_exits_before_adopting_has_its_reservation_reclaimed(tmp_path, monkeypatch):
    """7章「バックグラウンド実行」: 稼働していないプロセスの予約でケースが塞がってはならない。

    A process that ends before it reaches the application never runs the cleanup that
    would release its own reservation, and the launcher had already decided the
    reservation was not its concern. The case then stayed locked until a manual
    `unlock`. Observing the spawned process is what tells this apart from a slow start.
    """
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    operation_id = "op-died-early"
    _patch_handoff_timings(monkeypatch)
    monkeypatch.setattr(background, "_new_operation_id", lambda: operation_id)

    def _spawn_that_dies_immediately(*_args: object, **_kwargs: object) -> _FakeWorker:
        # A cancellation accepted while the operation was still reserved has to go with
        # it: a request that outlives the operation it names is addressed to nobody.
        request_cancel(case_dir=case_dir, operation_id=operation_id, actor_username="tester")
        return _FakeWorker(exit_code=1)

    patch_subprocess(monkeypatch, background, "Popen", _spawn_that_dies_immediately)

    assert _background_run(cases_dir) == 0

    assert read_lock_holder(case_dir) is None, "a worker that never started left the case locked"
    assert not is_cancel_requested(case_dir=case_dir, operation_id=operation_id)


def test_a_worker_that_has_not_adopted_yet_keeps_its_reservation(tmp_path, monkeypatch):
    """A slow start is not a dead worker, and the launcher must not confuse the two.

    Reclaiming on the deadline alone would take the lock out from under a worker that
    is still coming up, and the next command into the case would be a second writer.
    """
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    operation_id = "op-slow-start"
    _patch_handoff_timings(monkeypatch)
    monkeypatch.setattr(background, "_new_operation_id", lambda: operation_id)
    patch_subprocess(monkeypatch, background, "Popen", lambda *_args, **_kwargs: _FakeWorker(exit_code=None))

    assert _background_run(cases_dir) == 0

    holder = read_lock_holder(case_dir)
    assert holder is not None
    assert holder["state"] == "reserved"
    assert holder["operation_id"] == operation_id


def test_a_worker_that_adopted_keeps_its_lock_even_once_the_process_is_gone(tmp_path, monkeypatch):
    """The reclaim looks at the reservation, so an adopted lock is never its target."""
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    operation_id = "op-adopted-then-exited"
    _patch_handoff_timings(monkeypatch)
    monkeypatch.setattr(background, "_new_operation_id", lambda: operation_id)

    def _spawn_that_adopts_then_exits(*_args: object, **_kwargs: object) -> _FakeWorker:
        assert adopt_reserved_run_lock(case_dir=case_dir, operation_id=operation_id)
        return _FakeWorker(exit_code=0)

    patch_subprocess(monkeypatch, background, "Popen", _spawn_that_adopts_then_exits)

    assert _background_run(cases_dir) == 0

    holder = read_lock_holder(case_dir)
    assert holder is not None
    assert holder["state"] == "running"


def test_a_launcher_failure_after_the_spawn_leaves_the_adopted_lock_alone(tmp_path, monkeypatch):
    """7章「バックグラウンド実行」: 予約の所有権は生成の成功をもってワーカーへ移る。

    The barrier is the spawn itself: the worker adopts while the launcher is still
    inside the ``with``, and the launcher then fails on the way out of it. Deciding to
    release from a holder read before that point deleted the running worker's lock,
    and left the case looking free to a second scheduler.
    """
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    operation_id = "op-adopted"
    real_read = run_lock_module.read_lock_holder
    interleaved = []

    def _adopt_between_the_read_and_the_unlink(read_case_dir: Path):
        """Let the worker take over in the window a release opens between its two steps.

        Reading the holder and unlinking the file cannot be one filesystem operation,
        so this is the interleaving that made the release delete a running worker's
        lock. Under the ownership handover it never runs: the launcher does not consult
        the reservation after the spawn at all.
        """
        holder = real_read(read_case_dir)
        if holder is not None and holder.get("state") == "reserved" and not interleaved:
            interleaved.append(adopt_reserved_run_lock(case_dir=case_dir, operation_id=operation_id))
        return holder

    # The id the launcher will mint. Passing --_operation-id instead would make this
    # process look like the worker to the release on the way out of main().
    _patch_handoff_timings(monkeypatch)
    monkeypatch.setattr(background, "_new_operation_id", lambda: operation_id)
    patch_subprocess(monkeypatch, background, "Popen", lambda *_args, **_kwargs: _FakeWorker(exit_code=None))
    monkeypatch.setattr(run_lock_module, "read_lock_holder", _adopt_between_the_read_and_the_unlink)
    monkeypatch.setattr(Path, "open", _open_with_a_failing_stderr_close)

    with pytest.raises(OSError, match="could not be flushed"):
        _background_run(cases_dir)

    monkeypatch.undo()
    holder = read_lock_holder(case_dir)
    assert holder is not None, "the launcher deleted a lock it no longer owned"
    assert holder["operation_id"] == operation_id
    assert interleaved == [], "the launcher inspected the reservation after handing it over"


def test_a_launcher_failure_after_the_spawn_leaves_a_live_worker_its_reservation(tmp_path, monkeypatch):
    """The worker owns the reservation from the spawn on, whether or not it adopted yet.

    Releasing here would be a guess about a process that is still running: it may be a
    moment away from adopting. A worker that instead fails before it adopts releases
    the reservation itself.
    """
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    operation_id = "op-not-yet-adopted"
    _patch_handoff_timings(monkeypatch)
    monkeypatch.setattr(background, "_new_operation_id", lambda: operation_id)
    patch_subprocess(monkeypatch, background, "Popen", lambda *_args, **_kwargs: _FakeWorker(exit_code=None))
    monkeypatch.setattr(Path, "open", _open_with_a_failing_stderr_close)

    with pytest.raises(OSError, match="could not be flushed"):
        _background_run(cases_dir)

    monkeypatch.undo()
    holder = read_lock_holder(case_dir)
    assert holder is not None
    assert holder["state"] == "reserved"
    assert holder["operation_id"] == operation_id
    # And the worker's own release still works on it, cancel request included.
    request_cancel(case_dir=case_dir, operation_id=operation_id, actor_username="tester")
    assert release_reservation(case_dir=case_dir, operation_id=operation_id) is True
    assert read_lock_holder(case_dir) is None
    assert not is_cancel_requested(case_dir=case_dir, operation_id=operation_id)


def test_a_launcher_failure_after_a_worker_died_still_reclaims_the_reservation(tmp_path, monkeypatch):
    """The launcher's own failure does not excuse it from seeing the handoff through.

    Leaving the reservation to a worker is right only while there is a worker to leave
    it to. When the spawned process is already gone, nobody remains to release it, and
    the case stays locked until a manual `unlock` -- the very failure F-0028 is about.
    """
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    operation_id = "op-died-and-launcher-failed"
    _patch_handoff_timings(monkeypatch)
    monkeypatch.setattr(background, "_new_operation_id", lambda: operation_id)

    def _spawn_that_dies_immediately(*_args: object, **_kwargs: object) -> _FakeWorker:
        request_cancel(case_dir=case_dir, operation_id=operation_id, actor_username="tester")
        return _FakeWorker(exit_code=1)

    patch_subprocess(monkeypatch, background, "Popen", _spawn_that_dies_immediately)
    monkeypatch.setattr(Path, "open", _open_with_a_failing_stderr_close)

    with pytest.raises(OSError, match="could not be flushed"):
        _background_run(cases_dir)

    monkeypatch.undo()
    assert read_lock_holder(case_dir) is None
    assert not is_cancel_requested(case_dir=case_dir, operation_id=operation_id)


def test_releasing_a_reservation_never_touches_another_operations_lock(tmp_path):
    """The owner's own check: state and operation_id, not merely "a lock is there".

    This is what keeps a stale release from a finished operation off the lock a later
    one has taken, and it stays in force alongside the ownership handover rather than
    in place of it.
    """
    cases_dir = tmp_path / "cases"
    case_dir = _create_case(cases_dir)
    reserve_run_lock(case_dir=case_dir, case_id=CASE_ID, operation="run", operation_id="op-current", actor_username="tester")
    request_cancel(case_dir=case_dir, operation_id="op-current", actor_username="tester")

    assert release_reservation(case_dir=case_dir, operation_id="op-finished-earlier") is False

    assert read_lock_holder(case_dir)["operation_id"] == "op-current"
    assert is_cancel_requested(case_dir=case_dir, operation_id="op-current")


# ---------------------------------------------------------------------------
# A full disk while taking the lock (14.25 DSK-011, ADR-0089 decision 5)
# ---------------------------------------------------------------------------


def _enospc(*_args: object, **_kwargs: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def _aborted_with(case_dir: Path) -> list[str]:
    with sqlite3.connect(case_dir / "operations_log.sqlite") as conn:
        rows = conn.execute("SELECT error_code FROM operation_entries WHERE event_type = 'operation_aborted'").fetchall()
    return [row[0] for row in rows]


def test_a_reservation_adoption_that_hits_a_full_disk_releases_the_reservation_as_e_disk_full(tmp_path, monkeypatch, capsys):
    """The run does not begin: the reservation is released with the cause named, not left to block the case."""
    cases_dir = tmp_path / "cases"
    case_dir, options = _create_case_with_artifact(tmp_path, cases_dir)
    # The tool must resolve, or the run is refused before it reaches the lock this test fails.
    hayabusa = tmp_path / "hayabusa"
    hayabusa.write_text("", encoding="utf-8")
    (tmp_path / "tools.yaml").write_text(f"tools:\n  hayabusa: {hayabusa}\n", encoding="utf-8")
    monkeypatch.setattr(run_lock_module, "atomic_write_json", _enospc)

    assert main(["run", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), *options]) == 1

    assert "E_DISK_FULL" in capsys.readouterr().err
    assert read_lock_holder(case_dir) is None
    assert _aborted_with(case_dir) == ["E_DISK_FULL"]


def test_a_lock_that_cannot_be_created_on_a_full_disk_fails_as_e_disk_full(tmp_path, monkeypatch):
    case_dir = _create_case(tmp_path / "cases")
    monkeypatch.setattr(run_lock_module.os, "open", _enospc)

    with pytest.raises(RuntimeError, match="E_DISK_FULL"), _hold(case_dir):
        pass  # pragma: no cover -- acquisition raises before the block runs

    monkeypatch.undo()
    assert not run_lock_path(case_dir).exists()


def test_a_lock_write_failing_for_another_reason_keeps_its_own_error(tmp_path, monkeypatch):
    case_dir = _create_case(tmp_path / "cases")

    def _denied(*_args: object, **_kwargs: object) -> str:
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(run_lock_module.json, "dumps", _denied)
    with pytest.raises(OSError, match="Permission denied") as caught, _hold(case_dir):
        pass  # pragma: no cover -- acquisition raises before the block runs
    assert not isinstance(caught.value, RuntimeError)
