# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Retry behaviour of the atomic JSON write used for status/meta persistence."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from atoami import atomic_io as common
from atoami.atomic_io import atomic_write_json, replace_with_retry


def test_write_succeeds_without_retry(tmp_path):
    path = tmp_path / "status.json"
    atomic_write_json(path, {"case_id": "IR-1"})

    assert json.loads(path.read_text(encoding="utf-8")) == {"case_id": "IR-1"}
    assert list(tmp_path.glob("*.tmp")) == []


def test_transient_permission_error_is_retried(tmp_path, monkeypatch):
    """A short-lived lock on the target must not fail the write."""
    calls = {"count": 0}
    real_replace = Path.replace

    def flaky_replace(self: Path, target: Path) -> Path:
        calls["count"] += 1
        if calls["count"] < 3:
            raise PermissionError(5, "Access is denied")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)
    monkeypatch.setattr(common, "_REPLACE_BACKOFF_SECONDS", 0)

    path = tmp_path / "status.json"
    atomic_write_json(path, {"case_id": "IR-1"})

    assert calls["count"] == 3
    assert json.loads(path.read_text(encoding="utf-8")) == {"case_id": "IR-1"}


def test_persistent_permission_error_is_raised(tmp_path, monkeypatch):
    """A genuine permission problem must surface rather than be swallowed."""

    def always_denied(self: Path, target: Path) -> Path:  # noqa: ARG001 -- signature must match Path.replace
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(Path, "replace", always_denied)
    monkeypatch.setattr(common, "_REPLACE_BACKOFF_SECONDS", 0)

    with pytest.raises(PermissionError):
        atomic_write_json(tmp_path / "status.json", {"case_id": "IR-1"})

    # The temporary file must not be left behind for callers listing the case dir.
    assert list(tmp_path.glob("*.tmp")) == []


def test_non_permission_errors_are_not_retried(tmp_path, monkeypatch):
    calls = {"count": 0}

    def missing(self: Path, target: Path) -> Path:  # noqa: ARG001 -- signature must match Path.replace
        calls["count"] += 1
        raise FileNotFoundError(2, "No such file")

    monkeypatch.setattr(Path, "replace", missing)

    with pytest.raises(FileNotFoundError):
        replace_with_retry(tmp_path / "a.tmp", tmp_path / "b")

    assert calls["count"] == 1


def _spy_on_durability(monkeypatch) -> list[tuple[str, object]]:
    """Record the durability calls a write makes, in the order it makes them."""
    events: list[tuple[str, object]] = []
    real_fsync = os.fsync
    real_replace = Path.replace

    def spy_fsync(descriptor: int) -> None:
        # The size proves flush() ran first: an unflushed buffer would sync an empty file.
        events.append(("fsync", os.fstat(descriptor).st_size))
        real_fsync(descriptor)

    def spy_replace(self: Path, target: Path) -> Path:
        events.append(("replace", target.name))
        return real_replace(self, target)

    monkeypatch.setattr(common.os, "fsync", spy_fsync)
    monkeypatch.setattr(Path, "replace", spy_replace)
    return events


def test_the_temporary_file_is_synced_before_it_replaces_the_target(tmp_path, monkeypatch):
    """7章: 「書き出す → flush + fsync → atomic renameで置換」の順序で行う。

    flushだけではOSのキャッシュに渡っただけで、renameが成功を報告した後に電源断が
    起きれば、置換先は空・切り詰め・消失・更新前のいずれかになりうる。
    """
    events = _spy_on_durability(monkeypatch)
    path = tmp_path / "status.json"

    atomic_write_json(path, {"case_id": "IR-1"})

    kinds = [kind for kind, _ in events]
    assert kinds[0] == "fsync"
    assert "replace" in kinds
    assert kinds.index("fsync") < kinds.index("replace")
    # The payload was already in the file when it was synced, not still buffered.
    assert events[0][1] == len(path.read_bytes())
    assert json.loads(path.read_text(encoding="utf-8")) == {"case_id": "IR-1"}


def test_the_case_manifest_is_written_with_the_same_durability(tmp_path, monkeypatch):
    """`case.yaml`は再構築できない来歴を持つ以上、共有ヘルパーと同じ手順で書く。"""
    from atoami.core.case import canonicalize_case_request, save_case_manifest

    manifest = canonicalize_case_request({"schema_version": "1.0", "case_id": "IR-1", "name": "IR-1", "hosts": []}, creation_operation_id="op-create")
    events = _spy_on_durability(monkeypatch)
    path = tmp_path / "case.yaml"

    save_case_manifest(manifest, path)

    kinds = [kind for kind, _ in events]
    assert kinds[0] == "fsync"
    assert kinds.index("fsync") < kinds.index("replace")
    assert events[0][1] == len(path.read_bytes())


def test_a_directory_that_cannot_be_synced_does_not_fail_the_write(tmp_path, monkeypatch):
    """ディレクトリのfsyncはベストエフォート。Windowsではディレクトリを開けない。"""

    def refuse(*_args: object, **_kwargs: object) -> int:
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(common.os, "open", refuse)
    path = tmp_path / "status.json"

    atomic_write_json(path, {"case_id": "IR-1"})

    assert json.loads(path.read_text(encoding="utf-8")) == {"case_id": "IR-1"}
