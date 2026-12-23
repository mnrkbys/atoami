# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101

r"""Case-scoped identifiers and paths must stay inside the scope they name (4章「識別子の形式」).

Each of ``case_id``, ``host_id`` and ``artifact_id`` is composed onto a root to build
the directory that holds that scope's results, so a value the OS reads as more than one
path component reaches outside it -- and those directories are written to and, on
delete, removed recursively.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from atoami.cli import main
from atoami.core.case import (
    ArtifactEntry,
    canonicalize_case_request,
    load_case_manifest,
    require_case_scoped_identifier,
    resolve_artifact_path,
)
from atoami.vocabulary import ArtifactType

CASE_ID = "IR-PATH-001"

#: Values that name more than one directory, or none. The Windows-shaped ones are
#: rejected on every platform: an id is chosen by the operator, and a case directory
#: is moved between hosts (4章).
ESCAPING_IDENTIFIERS = [
    "..",
    ".",
    "../sibling",
    "..\\sibling",
    "nested/child",
    "nested\\child",
    "C:/Windows/Temp",
    "C:\\Windows\\Temp",
    "\\\\server\\share",
    "/etc",
    "name:stream",
    "CON",
    "nul.txt",
    "trailing.",
    "with\nnewline",
]

#: Ids Windows trims before it opens the directory, so each of them is an alias for the
#: same directory an untrimmed id names. They are refused rather than trimmed: see
#: ``require_case_scoped_identifier``.
WHITESPACE_ALIASING_IDENTIFIERS = ["IR-2026-001 ", " IR-2026-001", "IR-2026-001\t", "IR-2026-001. "]


@pytest.mark.parametrize("identifier", [*ESCAPING_IDENTIFIERS, *WHITESPACE_ALIASING_IDENTIFIERS])
def test_an_identifier_that_names_more_than_one_directory_is_refused(identifier: str) -> None:
    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        require_case_scoped_identifier(identifier, "case_id")


@pytest.mark.parametrize("identifier", ["IR-2026-001", "windows-host-001", "evtx_dir-001", "ホスト01", "a.b.c", "_audit"])
def test_an_ordinary_identifier_is_accepted(identifier: str) -> None:
    assert require_case_scoped_identifier(identifier, "case_id") == identifier


@pytest.mark.parametrize("identifier", WHITESPACE_ALIASING_IDENTIFIERS)
def test_a_surrounding_whitespace_identifier_is_refused_rather_than_trimmed(identifier: str) -> None:
    """The validator must not be the only thing holding the trimmed form.

    Most callers keep the value they passed in -- argparse hands its raw strings to the
    handlers, and manifest loading validates the dict in place -- so a validator that
    returned a trimmed id would leave the untrimmed one composing the path. Rejecting
    keeps one meaning for an accepted id: it is the directory name it will produce.
    """
    with pytest.raises(ValueError, match="surrounding whitespace|trailing dot"):
        require_case_scoped_identifier(identifier, "case_id")


@pytest.mark.parametrize("option", ["--case-id", "--host-id", "--artifact-id"])
def test_the_cli_refuses_an_escaping_identifier_before_the_handler_runs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    option: str,
) -> None:
    """Every subcommand composes these the same way, so the check sits ahead of dispatch."""
    cases_dir = tmp_path / "cases"
    arguments = {"--case-id": CASE_ID, "--host-id": "DC01", "--artifact-id": "evtx-001"}
    arguments[option] = ".."

    exit_code = main(["delete-artifact", "--cases-dir", str(cases_dir), *[token for pair in arguments.items() for token in pair], "--confirm"])

    assert exit_code == 1
    assert "E_CASE_SCHEMA_INVALID" in capsys.readouterr().err
    # Nothing was created on the way to the refusal.
    assert not cases_dir.exists()


@pytest.mark.parametrize("option", ["--case-id", "--host-id", "--artifact-id"])
def test_the_cli_refuses_a_surrounding_whitespace_identifier(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    option: str,
) -> None:
    """The handler receives the raw argparse value, so the raw value has to be safe."""
    cases_dir = tmp_path / "cases"
    arguments = {"--case-id": CASE_ID, "--host-id": "DC01", "--artifact-id": "evtx-001"}
    arguments[option] = arguments[option] + " "

    exit_code = main(["delete-artifact", "--cases-dir", str(cases_dir), *[token for pair in arguments.items() for token in pair], "--confirm"])

    assert exit_code == 1
    assert "E_CASE_SCHEMA_INVALID" in capsys.readouterr().err
    assert not cases_dir.exists()


def test_the_cli_does_not_let_a_trailing_space_open_an_existing_case(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Windows trims the trailing space, so `IR-PATH-001 ` would write into `IR-PATH-001`."""
    cases_dir = tmp_path / "cases"
    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    before = (cases_dir / CASE_ID / "case.yaml").read_text(encoding="utf-8")

    exit_code = main(["add-host", "--case-id", CASE_ID + " ", "--host-id", "DC01", "--os", "windows", "--cases-dir", str(cases_dir)])

    assert exit_code == 1
    assert "E_CASE_SCHEMA_INVALID" in capsys.readouterr().err
    assert (cases_dir / CASE_ID / "case.yaml").read_text(encoding="utf-8") == before


def test_delete_case_refuses_a_directory_that_is_not_a_case(tmp_path: Path) -> None:
    """4.7節: `--confirm`は削除の意思を確認するだけで、対象の所有権を保証しない。

    Existence was the only thing checked, so any directory the composed path happened
    to land on was removed recursively.
    """
    bystander = tmp_path / "unrelated-evidence"
    bystander.mkdir()
    (bystander / "keep.txt").write_text("not part of any case", encoding="utf-8")

    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
        main(["delete-case", "--case-id", "unrelated-evidence", "--cases-dir", str(tmp_path), "--confirm"])

    assert (bystander / "keep.txt").exists()


def test_delete_case_refuses_a_case_directory_holding_another_case(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The marker alone is not ownership: the manifest has to name the requested case."""
    cases_dir = tmp_path / "cases"
    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    impostor = cases_dir / "IR-PATH-OTHER"
    impostor.mkdir()
    (impostor / "case.yaml").write_text((cases_dir / CASE_ID / "case.yaml").read_text(encoding="utf-8"), encoding="utf-8")

    exit_code = main(["delete-case", "--case-id", "IR-PATH-OTHER", "--cases-dir", str(cases_dir), "--confirm"])

    assert exit_code == 1
    assert "E_CASE_SCHEMA_INVALID" in capsys.readouterr().err
    assert impostor.exists()


def test_delete_case_still_removes_a_case_whose_definition_is_damaged(tmp_path: Path) -> None:
    """A case whose case.yaml no longer parses is exactly the one that needs deleting."""
    cases_dir = tmp_path / "cases"
    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    (cases_dir / CASE_ID / "case.yaml").write_text("hosts: [", encoding="utf-8")

    assert main(["delete-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--confirm"]) == 0

    assert not (cases_dir / CASE_ID).exists()


def _canonicalize_request_with(evidence: Path, identifiers: dict[str, str]) -> dict[str, object]:
    return canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": identifiers["case_id"],
            "name": "Escaping Case",
            "hosts": [
                {
                    "host_id": identifiers["host_id"],
                    "os": "windows",
                    "artifacts": [
                        {"artifact_id": identifiers["artifact_id"], "type": "evtx_dir", "path": str(evidence)},
                    ],
                },
            ],
        },
        creation_operation_id="op-create",
    )


@pytest.mark.parametrize("field", ["case_id", "host_id", "artifact_id"])
@pytest.mark.parametrize("escaping", ["../escape", "IR-TRAILING "], ids=["separator", "surrounding-whitespace"])
def test_a_case_request_carrying_an_escaping_identifier_is_refused(tmp_path: Path, field: str, escaping: str) -> None:
    """A request is input too, whether it came from a pipeline or a hand-written file."""
    evidence = tmp_path / "evtx"
    evidence.mkdir()
    (evidence / "Security.evtx").write_text("security", encoding="utf-8")
    identifiers = {"case_id": CASE_ID, "host_id": "DC01", "artifact_id": "evtx-001"}
    identifiers[field] = escaping

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        _canonicalize_request_with(evidence, identifiers)


def _manifest_with(case_dir: Path, *, host_id: str, artifact_id: str, artifact_path: str, sha256: str, case_id: str | None = None) -> Path:
    """Write a manifest whose identifiers are quoted, so a test can hand-edit whitespace in.

    A plain YAML scalar drops surrounding whitespace before the loader ever sees it,
    which would make a whitespace regression pass for the wrong reason.
    """
    case_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = case_dir / "case.yaml"
    manifest_path.write_text(
        "\n".join(
            [
                "schema_version: '1.0'",
                f"case_id: '{case_dir.name if case_id is None else case_id}'",
                "name: Hand Edited Case",
                "creation_operation_id: op-create",
                "created_at: 2026-01-02T03:04:05Z",
                "updated_at: 2026-01-02T03:04:05Z",
                "hosts:",
                f"- host_id: '{host_id}'",
                "  os: windows",
                "  artifacts:",
                f"  - artifact_id: '{artifact_id}'",
                "    type: evtx_dir",
                f"    path: {artifact_path}",
                f"    sha256: {sha256}",
                "    registered_at: 2026-01-02T03:04:05Z",
                "    metadata:",
                "      path_base: case_root",
                "      derived_from: disk_image-001",
            ],
        ),
        encoding="utf-8",
    )
    return manifest_path


@pytest.mark.parametrize(
    ("host_id", "artifact_id"),
    [
        ("..", "evtx-001"),
        ("DC01", ".."),
        ("nested/child", "evtx-001"),
        ("DC01", "C:\\Windows"),
        ("DC01 ", "evtx-001"),
        ("DC01", "evtx-001 "),
        (" DC01", "evtx-001"),
    ],
    ids=[
        "host-parent",
        "artifact-parent",
        "host-separator",
        "artifact-absolute",
        "host-trailing-space",
        "artifact-trailing-space",
        "host-leading-space",
    ],
)
def test_a_hand_edited_manifest_identifier_is_refused_on_load(tmp_path: Path, host_id: str, artifact_id: str) -> None:
    """A manifest is input as much as a CLI argument, and it decides where results land."""
    manifest_path = _manifest_with(
        tmp_path / CASE_ID,
        host_id=host_id,
        artifact_id=artifact_id,
        artifact_path="DC01/extracted/disk_image-001/p1/evtx_dir",
        sha256="0" * 64,
    )

    with pytest.raises((ValueError, TypeError), match="E_CASE_SCHEMA_INVALID"):
        load_case_manifest(manifest_path)


@pytest.mark.parametrize("recorded_case_id", ["IR-PATH-001 ", " IR-PATH-001"])
def test_a_hand_edited_manifest_case_id_with_surrounding_whitespace_is_refused_on_load(tmp_path: Path, recorded_case_id: str) -> None:
    """Trimming here would hand back an id that no longer matches what the file records."""
    manifest_path = _manifest_with(
        tmp_path / CASE_ID,
        host_id="DC01",
        artifact_id="evtx-001",
        artifact_path="DC01/extracted/disk_image-001/p1/evtx_dir",
        sha256="0" * 64,
        case_id=recorded_case_id,
    )

    with pytest.raises((ValueError, TypeError), match="E_CASE_SCHEMA_INVALID"):
        load_case_manifest(manifest_path)


@pytest.mark.parametrize(
    "artifact_path",
    ["../outside/evtx_dir", "..\\outside\\evtx_dir", "DC01/../../outside"],
    ids=["posix-parent", "windows-parent", "traversal-in-the-middle"],
)
def test_a_case_root_relative_path_that_leaves_the_case_is_refused_on_load(tmp_path: Path, artifact_path: str) -> None:
    """`path_base: case_root` carries its own relative path, so the id check does not cover it."""
    manifest_path = _manifest_with(
        tmp_path / CASE_ID,
        host_id="DC01",
        artifact_id="evtx-001",
        artifact_path=artifact_path,
        sha256="0" * 64,
    )

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        load_case_manifest(manifest_path)


def test_resolving_a_case_root_artifact_that_escapes_is_refused(tmp_path: Path) -> None:
    """Every consumer resolves through this, so the containment check belongs here.

    A write reaching outside is not something to warn about and continue past: the
    provenance shown for it would still read ``case_root``.
    """
    escaping = ArtifactEntry(
        artifact_id="evtx-001",
        type=ArtifactType.EVTX_DIR,
        path=Path("..") / "outside" / "evtx_dir",
        sha256="0" * 64,
        registered_at="2026-01-02T03:04:05Z",
        metadata={"path_base": "case_root"},
    )

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        resolve_artifact_path(escaping, tmp_path / CASE_ID)


def test_resolving_an_ordinary_case_root_artifact_still_works(tmp_path: Path) -> None:
    case_dir = tmp_path / CASE_ID
    contained = ArtifactEntry(
        artifact_id="evtx-001",
        type=ArtifactType.EVTX_DIR,
        path=Path("DC01") / "extracted" / "disk_image-001" / "p1" / "evtx_dir",
        sha256="0" * 64,
        registered_at="2026-01-02T03:04:05Z",
        metadata={"path_base": "case_root"},
    )

    assert resolve_artifact_path(contained, case_dir) == case_dir / contained.path
