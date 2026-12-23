# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from atoami.core.case import (
    ArtifactEntry,
    CaseManifest,
    HostEntry,
    _assign_sequence_id,
    _sha256_for_directory,
    _sha256_for_path,
    canonicalize_case_request,
    load_case_manifest,
    save_case_manifest,
    verify_artifact_integrity,
)
from atoami.vocabulary import ArtifactType, HostOS


def _sha256_for_file(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _case_manifest_path(tmp_path: Path, case_id: str) -> Path:
    """Where a case manifest actually lives: ``{cases_dir}/{case_id}/case.yaml`` (4.1節).

    The directory name is the case's identity on disk and loading checks the manifest
    agrees with it, so dropping case.yaml straight into tmp_path is not a layout any
    command produces.
    """
    case_dir = tmp_path / case_id
    case_dir.mkdir(parents=True, exist_ok=True)
    return case_dir / "case.yaml"


def test_canonicalize_case_request_assigns_ids_hashes_and_sorts(tmp_path: Path) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("security", encoding="utf-8")
    memory_dir = tmp_path / "memory"
    memory_dir.mkdir()
    (memory_dir / "memory.raw").write_bytes(b"memory-bytes")

    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-2026-010",
            "name": "Test Case",
            "hosts": [
                {
                    "host_id": "HOST-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "type": ArtifactType.MEMORY_DIR.value,
                            "path": "memory",
                        },
                        {
                            "artifact_id": "evtx-001",
                            "type": ArtifactType.EVTX_DIR.value,
                            "path": "evtx",
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
        base_dir=tmp_path,
        received_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
    )

    assert manifest.case_id == "IR-2026-010"
    assert manifest.name == "Test Case"
    assert manifest.created_at == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert manifest.updated_at == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert [artifact.artifact_id for artifact in manifest.hosts[0].artifacts] == ["evtx-001", "memory_dir-001"]
    assert manifest.hosts[0].artifacts[0].type == ArtifactType.EVTX_DIR
    assert manifest.hosts[0].artifacts[1].sha256 == _sha256_for_directory(memory_dir)


def test_load_case_manifest_verifies_hashes_and_roundtrips(tmp_path: Path) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("security", encoding="utf-8")

    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-2026-011",
            "name": "Roundtrip Case",
            "hosts": [
                {
                    "host_id": "HOST-1",
                    "os": "windows",
                    "artifacts": [
                        {
                            "artifact_id": "evtx-001",
                            "type": ArtifactType.EVTX_DIR.value,
                            "path": "evtx",
                        },
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
        base_dir=tmp_path,
    )

    case_path = _case_manifest_path(tmp_path, "IR-2026-011")
    save_case_manifest(manifest, case_path)
    loaded = load_case_manifest(case_path, base_dir=tmp_path)

    assert loaded.case_id == manifest.case_id
    assert loaded.updated_at == manifest.updated_at
    assert loaded.creation_operation_id == "op-create"
    assert loaded.hosts[0].artifacts[0].sha256 == manifest.hosts[0].artifacts[0].sha256
    assert loaded == manifest


def _minimal_request(case_id: str) -> dict[str, object]:
    return {"schema_version": "1.0", "case_id": case_id, "name": "Same Definition", "hosts": []}


def test_canonicalize_case_request_takes_the_creating_operation_from_the_caller_not_the_request() -> None:
    """3.3節: `creation_operation_id`は`created_at`と同じく入力値としては受け付けない。"""
    request = {**_minimal_request("IR-2026-020"), "creation_operation_id": "spoofed-by-request"}

    manifest = canonicalize_case_request(request, creation_operation_id="op-create")

    assert manifest.creation_operation_id == "op-create"


def test_load_case_manifest_does_not_fill_in_an_absent_creation_operation_id(tmp_path: Path) -> None:
    """3.3節: 読むたびに値を補えば、同じケースが読むたびに別のケースに見える。補わずに拒否する。"""
    case_path = _case_manifest_path(tmp_path, "IR-2026-NO-ORIGIN")
    case_path.write_text(
        "\n".join(["schema_version: '1.0'", "case_id: IR-2026-NO-ORIGIN", "name: No Origin", "hosts: []"]),
        encoding="utf-8",
    )

    with pytest.raises(TypeError, match="E_CASE_SCHEMA_INVALID: creation_operation_id"):
        load_case_manifest(case_path)


def test_save_case_manifest_uses_portable_unwrapped_paths_and_utc_datetimes(tmp_path: Path) -> None:
    relative_path = "host 01/extracted/disk image 001/p2/" + "directory with spaces " * 5 + "evidence"
    artifact_dir = _case_manifest_path(tmp_path, "IR-2026-PORTABLE").parent / Path(relative_path)
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "evidence.bin").write_bytes(b"evidence")
    offset_time = datetime.fromisoformat("2026-01-02T12:04:05+09:00")
    manifest = CaseManifest(
        case_id="IR-2026-PORTABLE",
        name="Portable Case",
        creation_operation_id="op-create",
        created_at=offset_time,
        updated_at=offset_time,
        hosts=[
            HostEntry(
                host_id="host-01",
                os=HostOS.WINDOWS,
                artifacts=[
                    ArtifactEntry(
                        artifact_id="evtx_dir-001",
                        type=ArtifactType.EVTX_DIR,
                        path=Path(relative_path.replace("/", "\\")),
                        sha256=_sha256_for_directory(artifact_dir),
                        registered_at=offset_time,
                        metadata={"path_base": "case_root", "observed_at": offset_time},
                    ),
                ],
            ),
        ],
    )
    case_path = _case_manifest_path(tmp_path, "IR-2026-PORTABLE")

    save_case_manifest(manifest, case_path)

    raw_yaml = case_path.read_text(encoding="utf-8")
    expected_path = relative_path
    assert f"path: {expected_path}\n" in raw_yaml
    assert "\\" not in next(line for line in raw_yaml.splitlines() if line.lstrip().startswith("path:"))
    assert raw_yaml.count("2026-01-02T03:04:05Z") == 4
    loaded = load_case_manifest(case_path)
    assert loaded.hosts[0].artifacts[0].path.as_posix() == expected_path


def test_load_case_manifest_accepts_windows_case_root_path_on_posix(tmp_path: Path) -> None:
    artifact_dir = _case_manifest_path(tmp_path, "IR-2026-WINDOWS-PATH").parent / "host-01" / "extracted" / "disk-image-001" / "p2" / "evtx_dir"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "Security.evtx").write_text("security", encoding="utf-8")
    case_path = _case_manifest_path(tmp_path, "IR-2026-WINDOWS-PATH")
    case_path.write_text(
        "\n".join(
            [
                "schema_version: '1.0'",
                "case_id: IR-2026-WINDOWS-PATH",
                "name: Windows Path Case",
                "creation_operation_id: op-create",
                "created_at: 2026-01-02T03:04:05Z",
                "updated_at: 2026-01-02T03:04:05Z",
                "hosts:",
                "- host_id: host-01",
                "  os: windows",
                "  artifacts:",
                "  - artifact_id: evtx_dir-001",
                "    type: evtx_dir",
                r"    path: host-01\extracted\disk-image-001\p2\evtx_dir",
                f"    sha256: {_sha256_for_directory(artifact_dir)}",
                "    registered_at: 2026-01-02T03:04:05Z",
                "    metadata:",
                "      path_base: case_root",
            ],
        ),
        encoding="utf-8",
    )

    loaded = load_case_manifest(case_path)
    save_case_manifest(loaded, case_path)

    assert loaded.hosts[0].artifacts[0].path.as_posix() == "host-01/extracted/disk-image-001/p2/evtx_dir"
    assert "path: host-01/extracted/disk-image-001/p2/evtx_dir" in case_path.read_text(encoding="utf-8")


def test_load_case_manifest_backfills_updated_at_from_created_at(tmp_path: Path) -> None:
    case_path = _case_manifest_path(tmp_path, "IR-2026-013")
    case_path.write_text(
        "\n".join(
            [
                "schema_version: '1.0'",
                "case_id: IR-2026-013",
                "name: Backfill UpdatedAt Case",
                "creation_operation_id: op-create",
                "created_at: 2026-01-02T03:04:05Z",
                "hosts: []",
            ],
        ),
        encoding="utf-8",
    )

    loaded = load_case_manifest(case_path, base_dir=tmp_path)
    assert loaded.created_at == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert loaded.updated_at == loaded.created_at


def test_load_case_manifest_rejects_hash_mismatch(tmp_path: Path) -> None:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("security", encoding="utf-8")

    case_path = _case_manifest_path(tmp_path, "IR-2026-012")
    case_path.write_text(
        "\n".join(
            [
                "schema_version: '1.0'",
                "case_id: IR-2026-012",
                "name: Hash Mismatch Case",
                "creation_operation_id: op-create",
                "hosts:",
                "- host_id: HOST-1",
                "  os: windows",
                "  artifacts:",
                "  - artifact_id: evtx-001",
                "    type: evtx_dir",
                "    path: evtx",
                "    sha256: deadbeef",
                "    registered_at: 2026-01-02T03:04:05Z",
            ],
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_INPUT_HASH_MISMATCH"):
        load_case_manifest(case_path, base_dir=tmp_path, verify_hashes=True)

    # ADR-0002: loading no longer hashes; the recorded value is kept as-is and the
    # comparison happens in verify_artifact_integrity, before evidence is consumed.
    loaded = load_case_manifest(case_path, base_dir=tmp_path)
    assert loaded.hosts[0].artifacts[0].sha256 == "deadbeef"

    with pytest.raises(ValueError, match="E_INPUT_HASH_MISMATCH"):
        verify_artifact_integrity(loaded.hosts[0].artifacts[0], tmp_path, "host-1")


def test_load_case_manifest_requires_a_recorded_sha256_when_not_verifying(tmp_path: Path) -> None:
    """ADR-0002: without rehashing, a missing sha256 has no value to fall back on."""
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("security", encoding="utf-8")

    case_path = _case_manifest_path(tmp_path, "IR-2026-013")
    case_path.write_text(
        "\n".join(
            [
                "schema_version: '1.0'",
                "case_id: IR-2026-013",
                "name: Missing Hash Case",
                "creation_operation_id: op-create",
                "hosts:",
                "- host_id: HOST-1",
                "  os: windows",
                "  artifacts:",
                "  - artifact_id: evtx-001",
                "    type: evtx_dir",
                "    path: evtx",
                "    registered_at: 2026-01-02T03:04:05Z",
            ],
        ),
        encoding="utf-8",
    )

    with pytest.raises(TypeError, match="E_CASE_SCHEMA_INVALID"):
        load_case_manifest(case_path, base_dir=tmp_path)


def test_verify_artifact_integrity_accepts_an_unchanged_artifact(tmp_path: Path) -> None:
    """ADR-0002: the recorded hash still gates every evidence-consuming operation."""
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("security", encoding="utf-8")

    case_path = _case_manifest_path(tmp_path, "IR-2026-014")
    case_path.write_text(
        "\n".join(
            [
                "schema_version: '1.0'",
                "case_id: IR-2026-014",
                "name: Verified Case",
                "creation_operation_id: op-create",
                "hosts:",
                "- host_id: HOST-1",
                "  os: windows",
                "  artifacts:",
                "  - artifact_id: evtx-001",
                "    type: evtx_dir",
                "    path: evtx",
                f"    sha256: {_sha256_for_path(evtx_dir)}",
                "    registered_at: 2026-01-02T03:04:05Z",
            ],
        ),
        encoding="utf-8",
    )

    loaded = load_case_manifest(case_path, base_dir=tmp_path)
    verify_artifact_integrity(loaded.hosts[0].artifacts[0], tmp_path, "host-1")

    (evtx_dir / "Security.evtx").write_text("tampered", encoding="utf-8")
    with pytest.raises(ValueError, match="E_INPUT_HASH_MISMATCH"):
        verify_artifact_integrity(loaded.hosts[0].artifacts[0], tmp_path, "host-1")


def test_assign_sequence_id_skips_gaps_and_reports_no_collision() -> None:
    """13.1: 欠番があっても max+1 から採番し、監査情報を返す。"""
    assignment = _assign_sequence_id({"memory_dir-001", "memory_dir-003"}, "memory_dir")

    assert assignment.assigned_id == "memory_dir-004"
    assert assignment.candidate_id == "memory_dir-004"
    assert assignment.collision_count == 0


def test_assign_sequence_id_ignores_ids_that_do_not_match_the_pattern() -> None:
    """AID-007: 最大値判定は `<prefix>-<数字>` に一致するIDのみを対象にする。"""
    assignment = _assign_sequence_id({"memory_dir-002", "memory_dir-temp"}, "memory_dir")

    assert assignment.assigned_id == "memory_dir-003"


def test_assign_sequence_id_expands_digits_beyond_999() -> None:
    """13.1: `1000`以上は桁拡張して継続する。"""
    assert _assign_sequence_id({"memory_dir-999"}, "memory_dir").assigned_id == "memory_dir-1000"


def test_load_case_manifest_rejects_unsupported_schema_version(tmp_path: Path) -> None:
    """3.3: 読込経路でも非対応majorを拒否する。"""
    case_path = _case_manifest_path(tmp_path, "IR-2026-UNSUPPORTED")
    case_path.write_text(
        "\n".join(
            [
                "schema_version: '2.0'",
                "case_id: IR-2026-001",
                "name: IR-2026-001",
                "creation_operation_id: op-create",
                "created_at: 2026-01-02T03:04:05Z",
                "updated_at: 2026-01-02T03:04:05Z",
                "description: null",
                "hosts: []",
            ],
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_INPUT_SCHEMA_VERSION_INVALID"):
        load_case_manifest(case_path, base_dir=tmp_path)


@pytest.mark.parametrize(
    ("case_yaml", "reason"),
    [
        pytest.param("hosts: [", "YAML構文エラー", id="broken-yaml"),
        pytest.param("- not-a-mapping", "トップレベルがマッピングでない", id="not-a-mapping"),
        pytest.param("case_id: IR-1\nhosts: nope\n", "hostsがリストでない", id="hosts-not-a-list"),
        pytest.param("case_id: 12345\nname: x\nhosts: []\n", "スキーマ検証失敗", id="schema-violation"),
    ],
)
def test_loading_a_broken_case_manifest_reports_the_error_code(tmp_path: Path, case_yaml: str, reason: str) -> None:
    """4.9節: パーサーや検証ライブラリの例外をそのまま外へ出さない。"""
    manifest_path = tmp_path / "IR-1" / "case.yaml"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text(case_yaml, encoding="utf-8")

    with pytest.raises((ValueError, TypeError), match="E_CASE_SCHEMA_INVALID") as excinfo:
        load_case_manifest(manifest_path)

    assert reason  # 失敗時にどのケースか分かるようにする
    # pydantic の ValidationError がそのまま漏れると、コード無しのメッセージになる
    assert str(excinfo.value).startswith("E_CASE_SCHEMA_INVALID")


def test_loading_a_case_manifest_that_is_not_utf8_reports_the_error_code(tmp_path: Path) -> None:
    """4.9節: 文字コード不正も UnicodeDecodeError ではなく E_CASE_SCHEMA_INVALID とする。"""
    manifest_path = tmp_path / "IR-1" / "case.yaml"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_bytes(b"case_id: \xff\xfe\n")

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        load_case_manifest(manifest_path)


def _case_yaml_with_artifact_type(tmp_path: Path, artifact_fields: list[str]) -> Path:
    """Write a case.yaml whose single artifact is valid apart from the given fields."""
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    (evtx_dir / "Security.evtx").write_text("security", encoding="utf-8")

    manifest_path = tmp_path / "IR-TYPE" / "case.yaml"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text(
        "\n".join(
            [
                "schema_version: '1.0'",
                "case_id: IR-TYPE",
                "name: Artifact Type Case",
                "creation_operation_id: op-create",
                "hosts:",
                "- host_id: HOST-1",
                "  os: windows",
                "  artifacts:",
                "  - path: evtx",
                f"    sha256: {_sha256_for_directory(evtx_dir)}",
                "    registered_at: 2026-01-02T03:04:05Z",
                *artifact_fields,
            ],
        ),
        encoding="utf-8",
    )
    return manifest_path


@pytest.mark.parametrize(
    ("artifact_fields", "reason"),
    [
        pytest.param([], "typeキーが無い", id="type-absent"),
        pytest.param(["    type: ''"], "typeが空文字列", id="type-empty"),
        pytest.param(["    type: 42"], "typeが文字列でない", id="type-not-a-string"),
        pytest.param(["    type: evtx_directory"], "語彙に無いtype", id="type-unknown"),
        # artifact_id があると自動採番へ入らない。ArtifactType() の呼び出し位置が
        # 採番分岐の内側だったため、この2経路で挙動が分かれていた。
        pytest.param(["    artifact_id: evtx_dir-001"], "typeが無く採番も走らない", id="type-absent-with-id"),
        pytest.param(
            ["    artifact_id: evtx_dir-001", "    type: evtx_directory"],
            "語彙に無いtypeで採番も走らない",
            id="type-unknown-with-id",
        ),
    ],
)
def test_loading_a_manifest_with_a_bad_artifact_type_reports_the_error_code(
    tmp_path: Path,
    artifact_fields: list[str],
    reason: str,
) -> None:
    """4.9節: 未知のartifact_typeはE_CASE_SCHEMA_INVALID。コード無しの例外を外へ出さない。"""
    manifest_path = _case_yaml_with_artifact_type(tmp_path, artifact_fields)

    with pytest.raises((ValueError, TypeError)) as excinfo:
        load_case_manifest(manifest_path, base_dir=tmp_path)

    assert reason  # 失敗時にどのケースか分かるようにする
    # ArtifactType() の素の ValueError が漏れると "'x' is not a valid ArtifactType" になる
    assert str(excinfo.value).startswith("E_CASE_SCHEMA_INVALID")


def test_loading_a_manifest_with_an_unknown_artifact_type_names_the_offending_value(tmp_path: Path) -> None:
    """どの値が語彙外なのかを示さないと、ハンド編集したcase.yamlの修正箇所が分からない。

    コードと値の両方を要求する。素の ValueError も値は含むため、値だけを見ていると
    修正前のメッセージ "'evtx_directory' is not a valid ArtifactType" でも通ってしまう。
    """
    manifest_path = _case_yaml_with_artifact_type(tmp_path, ["    type: evtx_directory"])

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID.*evtx_directory"):
        load_case_manifest(manifest_path, base_dir=tmp_path)


def test_the_bad_artifact_type_fixture_loads_when_the_type_is_valid(tmp_path: Path) -> None:
    """Control for the two tests above: only the type field distinguishes their inputs.

    Without this, a fixture broken in some other way (an unresolvable path, say) would
    make those tests pass no matter what load_case_manifest did with the type.
    """
    manifest_path = _case_yaml_with_artifact_type(tmp_path, ["    type: evtx_dir"])

    manifest = load_case_manifest(manifest_path, base_dir=tmp_path)

    artifact = manifest.hosts[0].artifacts[0]
    assert artifact.type is ArtifactType.EVTX_DIR
    assert artifact.artifact_id == "evtx_dir-001"


# ---------------------------------------------------------------------------
# Persisted state that identifies another case (F-0026)
# ---------------------------------------------------------------------------


def _foreign_case_manifest(tmp_path: Path, *, owning_case_id: str, declared_case_id: str) -> Path:
    """A syntactically valid manifest sitting in a directory that names another case.

    ``case_id`` is quoted so a test can put surrounding whitespace in it: a plain YAML
    scalar drops it before the loader ever sees the value.
    """
    case_path = _case_manifest_path(tmp_path, owning_case_id)
    case_path.write_text(
        "\n".join(
            [
                "schema_version: '1.0'",
                f"case_id: '{declared_case_id}'",
                "name: Copied From Another Case",
                "creation_operation_id: op-create",
                "created_at: 2026-01-02T03:04:05Z",
                "updated_at: 2026-01-02T03:04:05Z",
                "hosts: []",
            ],
        ),
        encoding="utf-8",
    )
    return case_path


def test_load_case_manifest_rejects_a_manifest_that_names_another_case(tmp_path: Path) -> None:
    """A copied case.yaml parses perfectly and describes a different investigation.

    Loading it presents that case's hosts, artifacts and evidence hashes as this
    case's definition, while the results and audit log beside it keep the directory's
    identity (docs/design/03-data-model.md「case_idの読み出し規約」).
    """
    case_path = _foreign_case_manifest(tmp_path, owning_case_id="IR-2026-OWNER", declared_case_id="IR-2026-OTHER")

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID") as excinfo:
        load_case_manifest(case_path)

    assert "IR-2026-OTHER" in str(excinfo.value)
    assert "IR-2026-OWNER" in str(excinfo.value)


@pytest.mark.parametrize("declared_case_id", ["IR-2026-OWNER ", " IR-2026-OWNER", "IR-2026-OWNER\t"])
def test_load_case_manifest_rejects_a_case_id_that_differs_only_by_whitespace(tmp_path: Path, declared_case_id: str) -> None:
    """Comparing a trimmed reading of the value would let the mismatch through.

    The manifest keeps what it records, so the load would succeed and hand back a
    ``case_id`` that names no directory -- exactly the invariant this check exists to
    establish (docs/design/03-data-model.md「case_idの読み出し規約」).
    """
    case_path = _foreign_case_manifest(tmp_path, owning_case_id="IR-2026-OWNER", declared_case_id=declared_case_id)

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        load_case_manifest(case_path)


def test_a_loaded_manifest_identifies_the_directory_that_holds_it(tmp_path: Path) -> None:
    """The invariant every caller relies on, asserted on the value the loader returns."""
    case_path = _foreign_case_manifest(tmp_path, owning_case_id="IR-2026-OWNER", declared_case_id="IR-2026-OWNER")

    loaded = load_case_manifest(case_path)

    assert loaded.case_id == case_path.parent.name


def test_load_case_manifest_still_fills_in_an_absent_case_id_from_the_directory(tmp_path: Path) -> None:
    """The absent case is not the mismatch: the backfilled value agrees by definition."""
    case_path = _case_manifest_path(tmp_path, "IR-2026-BACKFILL")
    case_path.write_text(
        "\n".join(["schema_version: '1.0'", "creation_operation_id: op-create", "created_at: 2026-01-02T03:04:05Z", "hosts: []"]),
        encoding="utf-8",
    )

    loaded = load_case_manifest(case_path)

    assert loaded.case_id == case_path.parent.name == "IR-2026-BACKFILL"


# ---------------------------------------------------------------------------
# metadata.swap_files at registration (PGF-007)
# ---------------------------------------------------------------------------


def _request_with_swap_files(tmp_path: Path, swap_files: Any, *, artifact_type: ArtifactType = ArtifactType.MEMORY_DIR) -> dict[str, Any]:  # noqa: ANN401 -- an arbitrary raw metadata value
    memory_dir = tmp_path / "memory"
    memory_dir.mkdir(exist_ok=True)
    (memory_dir / "memory.raw").write_bytes(b"memory-bytes")
    (memory_dir / "pagefile.sys").write_bytes(b"c")
    (memory_dir / "pagefile_d.sys").write_bytes(b"d")
    (memory_dir / "sub").mkdir(exist_ok=True)
    return {
        "schema_version": "1.0",
        "case_id": "IR-2026-020",
        "name": "Swap Files",
        "hosts": [
            {
                "host_id": "HOST-1",
                "os": "windows",
                "artifacts": [{"type": artifact_type.value, "path": "memory", "metadata": {"swap_files": swap_files}}],
            }
        ],
    }


def test_a_swap_files_map_is_stored_as_given(tmp_path: Path) -> None:
    mapping = {"C:\\pagefile.sys": "pagefile.sys", "D:\\pagefile.sys": "pagefile_d.sys"}

    manifest = canonicalize_case_request(_request_with_swap_files(tmp_path, mapping), creation_operation_id="op", base_dir=tmp_path)

    assert manifest.hosts[0].artifacts[0].metadata["swap_files"] == mapping


@pytest.mark.parametrize(
    "swap_files",
    [
        ["pagefile.sys", "swapfile.sys"],
        "pagefile.sys",
        {"pagefile.sys": "pagefile.sys"},
        {"\\??\\C:\\pagefile.sys": "pagefile.sys"},
        {"C:\\pagefile.sys": "pagefile.sys", "c:\\PAGEFILE.SYS": "pagefile_d.sys"},
        {"C:\\pagefile.sys": "missing.sys"},
        {"C:\\pagefile.sys": "sub/pagefile.sys"},
        {"C:\\pagefile.sys": "sub\\pagefile.sys"},
        {"C:\\pagefile.sys": "pagefile.sys", "D:\\pagefile.sys": "pagefile.sys"},
        {"C:\\pagefile.sys": ""},
        {"C:\\pagefile.sys": 3},
    ],
)
def test_a_malformed_swap_files_is_rejected_at_registration(tmp_path: Path, swap_files: Any) -> None:  # noqa: ANN401 -- an arbitrary raw metadata value
    with pytest.raises((ValueError, TypeError), match="E_CASE_SCHEMA_INVALID"):
        canonicalize_case_request(_request_with_swap_files(tmp_path, swap_files), creation_operation_id="op", base_dir=tmp_path)


def test_swap_files_is_rejected_on_a_type_other_than_memory_dir(tmp_path: Path) -> None:
    request = _request_with_swap_files(tmp_path, {"C:\\pagefile.sys": "pagefile.sys"}, artifact_type=ArtifactType.EVTX_DIR)

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        canonicalize_case_request(request, creation_operation_id="op", base_dir=tmp_path)


def _load_with_swap_files(tmp_path: Path, swap_files: Any, *, artifact_type: ArtifactType = ArtifactType.MEMORY_DIR) -> Any:  # noqa: ANN401 -- an arbitrary raw metadata value
    """Register a valid memory_dir, then edit ``metadata.swap_files`` in ``case.yaml`` by hand and load it."""
    request = _request_with_swap_files(tmp_path, {"C:\\pagefile.sys": "pagefile.sys"})
    manifest = canonicalize_case_request(request, creation_operation_id="op", base_dir=tmp_path)
    case_yaml = tmp_path / "IR-2026-020" / "case.yaml"
    case_yaml.parent.mkdir()
    save_case_manifest(manifest, case_yaml)
    edited = yaml.safe_load(case_yaml.read_text(encoding="utf-8"))
    edited["hosts"][0]["artifacts"][0]["metadata"]["swap_files"] = swap_files
    edited["hosts"][0]["artifacts"][0]["type"] = artifact_type.value
    case_yaml.write_text(yaml.safe_dump(edited), encoding="utf-8")
    return load_case_manifest(case_yaml, base_dir=tmp_path)


def test_a_hand_edited_swap_files_is_loaded_and_a_file_that_is_not_there_yet_is_accepted(tmp_path: Path) -> None:
    mapping = {"D:\\pagefile.sys": "collected_later.sys"}

    loaded = _load_with_swap_files(tmp_path, mapping)

    assert loaded.hosts[0].artifacts[0].metadata["swap_files"] == mapping


@pytest.mark.parametrize(
    "swap_files",
    [
        ["pagefile.sys", "swapfile.sys"],
        {"pagefile.sys": "pagefile.sys"},
        {"C:\\pagefile.sys": "a.sys", "c:\\PAGEFILE.SYS": "b.sys"},
        {"C:\\pagefile.sys": "sub/pagefile.sys"},
        {"C:\\pagefile.sys": "a.sys", "D:\\pagefile.sys": "A.sys"},
        {"C:\\pagefile.sys": 3},
    ],
)
def test_a_hand_edited_swap_files_of_the_wrong_shape_is_rejected_on_load(tmp_path: Path, swap_files: Any) -> None:  # noqa: ANN401 -- an arbitrary raw metadata value
    with pytest.raises((ValueError, TypeError), match="E_CASE_SCHEMA_INVALID"):
        _load_with_swap_files(tmp_path, swap_files)
