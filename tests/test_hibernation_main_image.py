# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""HBM-001..006: a hibernation file as the main image of a ``memory_dir`` (ADR-0228).

MemProcFS, Volatility and pstrings are stand-ins; the real file is read by hand (HBM-007, docs/design/14).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from atoami.cli import main
from atoami.config import MemProcFSOptions
from atoami.core.store import load_case_status
from atoami.mcp.errors import ToolFailure
from atoami.runners.base import RunContext
from atoami.runners.catalog import runner_input_refusal
from atoami.runners.memory.adhoc_worker import AdhocJobEnd
from atoami.runners.memory.inputs import has_hibernation_main_image, resolve_memory_inputs, scanned_files
from atoami.runners.memory.memprocfs import MemProcFSRunner, resolve_memprocfs_inputs
from atoami.runners.memory.memprocfs_catalog import load_memprocfs_catalog
from atoami.vocabulary import ArtifactType
from tests import test_adhoc_worker, test_mcp_adhoc_memory

VOLATILITY = "atoami.runners.memory.volatility.VolatilityRunner"
HIBR = b"HIBR" + bytes(60)
WAKE = b"WAKE" + bytes(60)


def _memory_dir(tmp_path: Path, files: dict[str, bytes], name: str = "memory") -> Path:
    directory = tmp_path / name
    directory.mkdir()
    for file, content in files.items():
        (directory / file).write_bytes(content)
    return directory


# --- HBM-001: which file is the main image ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("files", "image", "hibernation"),
    [
        pytest.param({"hiberfil.sys": HIBR}, "hiberfil.sys", True, id="alone"),
        pytest.param({"HIBERFIL.SYS": WAKE, "pagefile.sys": b"p", "swapfile.sys": b"s"}, "HIBERFIL.SYS", True, id="with-page-files"),
        pytest.param({"hiberfil.sys": HIBR, "mem.raw": b"raw"}, "mem.raw", False, id="beside-another-image"),
        pytest.param({"saved.dmp": HIBR}, "saved.dmp", True, id="renamed-HIBR"),
        pytest.param({"saved.dmp": WAKE}, "saved.dmp", True, id="renamed-WAKE"),
        pytest.param({"hiberfil.sys": bytes(64)}, "hiberfil.sys", True, id="no-signature"),
        pytest.param({"mem.raw": b"hibr"}, "mem.raw", False, id="lowercase-is-no-signature"),
    ],
)
def test_hbm_001_the_hibernation_file_is_the_image_only_when_there_is_no_other(
    tmp_path: Path, files: dict[str, bytes], image: str, hibernation: bool
) -> None:
    directory = _memory_dir(tmp_path, files)
    warnings: list[str] = []

    inputs = resolve_memory_inputs(directory, warnings=warnings)

    assert inputs.image_path.name == image
    assert has_hibernation_main_image(directory) is hibernation
    companion = image != "hiberfil.sys" and "hiberfil.sys" in files
    assert any(warning.startswith("W_INPUT_UNSUPPORTED_COMPANION") for warning in warnings) is companion
    assert [path.name for path in scanned_files(directory)].count(image) == 1


def test_hbm_001_a_hiberfil_that_swap_files_names_is_never_the_image(tmp_path: Path) -> None:
    directory = _memory_dir(tmp_path, {"hiberfil.sys": HIBR})

    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
        resolve_memory_inputs(directory, swap_files={"C:\\pagefile.sys": "hiberfil.sys"})
    assert has_hibernation_main_image(directory, swap_files={"C:\\pagefile.sys": "hiberfil.sys"}) is False


def test_hbm_001_two_hibernation_files_are_ambiguous(tmp_path: Path) -> None:
    directory = _memory_dir(tmp_path, {"hiberfil.sys": HIBR, "HIBERFIL.SYS": HIBR})
    if len(list(directory.iterdir())) < 2:  # noqa: PLR2004
        pytest.skip("the file system does not tell the two names apart")

    with pytest.raises(ValueError, match="E_INPUT_AMBIGUOUS_MEMORY_IMAGE"):
        resolve_memory_inputs(directory)


# --- HBM-002: what MemProcFS is given -----------------------------------------------------------------------------------


def test_hbm_002_a_hibernation_image_is_given_to_memprocfs_as_a_hibr_device(tmp_path: Path) -> None:
    directory = _memory_dir(tmp_path, {"hiberfil.sys": HIBR, "pagefile.sys": b"p"})

    inputs = resolve_memprocfs_inputs(directory, swap_files=None, warnings=[])

    expected = ["-device", f"hibr://file={directory / 'hiberfil.sys'}", "-pagefile0", str(directory / "pagefile.sys")]
    assert inputs.arguments(accept_elastic_license_2_0=False)[:4] == expected
    assert inputs.scan_arguments()[:4] == expected


def test_hbm_002_another_image_keeps_its_plain_path(tmp_path: Path) -> None:
    directory = _memory_dir(tmp_path, {"mem.raw": b"raw"}, name="a,b")

    inputs = resolve_memprocfs_inputs(directory, swap_files=None, warnings=[])

    assert inputs.scan_arguments()[:2] == ["-device", str(directory / "mem.raw")]


@pytest.mark.parametrize("name", ["a,b", "a;b", "a=b"])
def test_hbm_002_a_hibernation_path_the_device_string_would_cut_is_refused(tmp_path: Path, name: str) -> None:
    directory = _memory_dir(tmp_path, {"hiberfil.sys": HIBR}, name=name)

    with pytest.raises(ValueError, match="E_INPUT_INVALID"):
        resolve_memprocfs_inputs(directory, swap_files=None, warnings=[]).scan_arguments()


# --- HBM-004: the Volatility tasks ---------------------------------------------------------------------------------------


def _case(tmp_path: Path, directories: dict[str, Path]) -> tuple[Path, Path]:
    cases = tmp_path / "cases"
    assert main(["create-case", "--case-id", "HBM", "--cases-dir", str(cases)]) == 0
    assert main(["add-host", "--case-id", "HBM", "--cases-dir", str(cases), "--host-id", "H", "--os", "windows"]) == 0
    for artifact_id, directory in directories.items():
        argv = ["add-artifact", "--case-id", "HBM", "--cases-dir", str(cases), "--host-id", "H", "--type", "memory_dir"]
        assert main([*argv, "--artifact-id", artifact_id, "--path", str(directory)]) == 0
    config = tmp_path / "config.yaml"
    shipped = yaml.safe_load(Path("config/config.yaml").read_text(encoding="utf-8"))
    config.write_text(yaml.safe_dump({"capabilities": {"vol_windows_pstree": shipped["capabilities"]["vol_windows_pstree"]}}), encoding="utf-8")
    tools = tmp_path / "tools.yaml"
    tools.write_text("tools: {}\n", encoding="utf-8")
    return cases, config


def _run_argv(command: str, tmp_path: Path, cases: Path, config: Path) -> list[str]:
    return [command, "--case-id", "HBM", "--cases-dir", str(cases), "--config", str(config), "--tools-config", str(tmp_path / "tools.yaml")]


@pytest.mark.parametrize("command", ["run", "reanalyze"])
def test_hbm_004_a_hibernation_image_alone_needs_no_volatility(tmp_path: Path, command: str) -> None:
    cases, config = _case(tmp_path, {"memory_dir-001": _memory_dir(tmp_path, {"hiberfil.sys": HIBR})})

    assert main(_run_argv(command, tmp_path, cases, config)) == 0

    result = load_case_status(cases / "HBM", "HBM").results["H"]["memory_dir-001"]["vol_windows_pstree"][VOLATILITY]
    assert (result.status, result.error_code) == ("skipped", "E_TOOL_PLUGIN_UNSUPPORTED")
    assert "mpfs_" in (result.error or "")
    assert not (cases / "HBM" / "H" / "memory_dir-001" / "_volatility").exists(), "no warm-up was made"


def test_hbm_004_an_ordinary_image_in_the_same_run_still_needs_volatility(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases, config = _case(
        tmp_path,
        {
            "memory_dir-001": _memory_dir(tmp_path, {"hiberfil.sys": HIBR}),
            "memory_dir-002": _memory_dir(tmp_path, {"mem.raw": b"raw"}, name="other"),
        },
    )

    assert main(_run_argv("run", tmp_path, cases, config)) != 0

    assert "E_CONFIG_TOOL_VOLATILITY3_REQUIRED" in capsys.readouterr().err


def test_hbm_004_only_volatility_is_refused_the_input(tmp_path: Path) -> None:
    directory = _memory_dir(tmp_path, {"hiberfil.sys": HIBR})

    assert runner_input_refusal(VOLATILITY, directory, None) is not None
    assert runner_input_refusal("atoami.runners.memory.memprocfs.MemProcFSRunner", directory, None) is None
    assert runner_input_refusal(VOLATILITY, tmp_path / "absent", None) is None


# --- HBM-005: the ad-hoc jobs ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("warmup", [False, True])
def test_hbm_005_a_volatility_plugin_is_refused_at_acceptance_whatever_the_warm_up(tmp_path: Path, warmup: bool) -> None:
    context, _ = test_mcp_adhoc_memory._memory_case(tmp_path, warmup=warmup)  # noqa: SLF001
    image = tmp_path / "evidence" / test_mcp_adhoc_memory.ARTIFACT_ID / "memory.raw"
    image.write_bytes(HIBR)

    failure = test_mcp_adhoc_memory._failure(  # noqa: SLF001
        lambda: test_mcp_adhoc_memory._start(context, test_mcp_adhoc_memory._arguments())  # noqa: SLF001
    )

    assert isinstance(failure, ToolFailure)
    assert failure.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    assert "memprocfs.yara" in failure.error_object.message


def test_hbm_005_a_job_whose_image_became_a_hibernation_file_fails_in_the_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = test_adhoc_worker
    case_dir, root = worker._memory_case(tmp_path)  # noqa: SLF001
    vol = worker._fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "rows": []})  # noqa: SLF001
    worker._accept(case_dir, "op-1")  # noqa: SLF001
    (root / "mem.raw").write_bytes(HIBR)

    result = worker._run(case_dir, "op-1", tmp_path, vol)  # noqa: SLF001

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_ADHOC_TOOL_UNAVAILABLE")
    assert not (tmp_path / "pid").exists(), "Volatility was not started"


def test_hbm_005_string_mappings_is_still_answered_without_an_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _ = test_mcp_adhoc_memory._memory_case(tmp_path, warmup=False)  # noqa: SLF001
    (tmp_path / "evidence" / test_mcp_adhoc_memory.ARTIFACT_ID / "memory.raw").write_bytes(HIBR)
    arguments: dict[str, Any] = test_mcp_adhoc_memory._arguments(  # noqa: SLF001
        tool="string_mappings.StringMappings", args={"strings": [{"file": "memory.raw", "file_offset": 1}]}
    )

    with monkeypatch.context() as patched:
        test_mcp_adhoc_memory._spawn_with(patched, "idle")  # noqa: SLF001
        accepted = test_mcp_adhoc_memory._start(context, arguments)  # noqa: SLF001

    assert accepted.operation_id
    assert json.dumps(arguments)  # the request itself is unchanged


# --- HBM-003: the analysis says what it cannot show ----------------------------------------------------------------------


@pytest.mark.parametrize(("name", "content", "warned"), [("hiberfil.sys", HIBR, True), ("mem.raw", b"raw", False)])
def test_hbm_003_the_analysis_of_a_hibernation_image_records_that_it_is_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, content: bytes, warned: bool
) -> None:
    monkeypatch.setattr(MemProcFSRunner, "_shared_csvs", lambda *_args, **_kwargs: SimpleNamespace(directory=tmp_path, names=frozenset()))
    capability = next(item for item in load_memprocfs_catalog().capabilities if item.optional)
    tool = tmp_path / "python"
    tool.write_text("", encoding="utf-8")
    context = RunContext(
        host_id="H",
        artifact_id="memory_dir-001",
        artifact_type=ArtifactType.MEMORY_DIR,
        capability=f"mpfs_{capability.csv}",
        output_dir=tmp_path / "out",
    )

    MemProcFSRunner().run(context=context, tool_path=tool, artifact_path=_memory_dir(tmp_path, {name: content}))

    assert any(warning.startswith("W_MEMORY_HIBERNATION_PARTIAL") for warning in context.warnings) is warned


# --- the signature is read inside the artifact, the cache keeps to the device, the extract-first guard keeps to the scope --


def test_hbm_005_the_signature_is_not_read_outside_the_artifact(tmp_path: Path) -> None:
    outside = tmp_path / "outside.bin"
    outside.write_bytes(HIBR)
    directory = tmp_path / "memory"
    directory.mkdir()
    try:
        (directory / "mem.dmp").symlink_to(outside)
    except OSError:
        pytest.skip("this host cannot make a symbolic link")
    asked: list[Path] = []

    def refuse(path: Path) -> Path:
        asked.append(path)
        msg = "outside the artifact"
        raise PermissionError(msg)

    with pytest.raises(PermissionError):
        has_hibernation_main_image(directory, resolve=refuse)
    assert asked == [directory / "mem.dmp"]


def _shared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, directory: Path) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr("atoami.runners.memory.memprocfs.shared_csv_dir", lambda *_args, **kwargs: seen.append(kwargs["identity"]))
    context = RunContext(
        host_id="H", artifact_id="memory_dir-001", artifact_type=ArtifactType.MEMORY_DIR, capability="mpfs_process", output_dir=tmp_path / "out"
    )
    inputs = resolve_memprocfs_inputs(directory, swap_files=None, warnings=[])
    MemProcFSRunner()._shared_csvs(context=context, tool_path=tmp_path / "python", inputs=inputs, options=MemProcFSOptions())  # noqa: SLF001
    return seen


def test_hbm_002_the_shared_results_of_a_hibernation_image_are_those_of_its_hibr_device(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (hibernation,) = _shared(tmp_path, monkeypatch, _memory_dir(tmp_path, {"saved.dmp": HIBR}))
    (plain,) = _shared(tmp_path, monkeypatch, _memory_dir(tmp_path, {"mem.raw": b"raw"}, name="plain"))

    assert hibernation["device"] == "hibr"
    assert "device" not in plain


def test_hbm_002_a_refused_path_does_not_reach_the_shared_results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="E_INPUT_INVALID"):
        _shared(tmp_path, monkeypatch, _memory_dir(tmp_path, {"hiberfil.sys": HIBR}, name="a,b"))


@pytest.mark.parametrize(("scope", "refused"), [("memory_dir-001", False), ("disk_image-001", True), (None, False)])
def test_hbm_004_an_unextracted_disk_outside_the_scope_does_not_hide_the_skip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], scope: str | None, refused: bool
) -> None:
    cases, config = _case(tmp_path, {"memory_dir-001": _memory_dir(tmp_path, {"hiberfil.sys": HIBR})})
    disk = tmp_path / "disk.raw"
    disk.write_bytes(bytes(512))
    argv = ["add-artifact", "--case-id", "HBM", "--cases-dir", str(cases), "--host-id", "H", "--type", "disk_image"]
    assert main([*argv, "--artifact-id", "disk_image-001", "--path", str(disk)]) == 0
    scoped = [] if scope is None else ["--host-id", "H", "--artifact-id", scope]

    code = main([*_run_argv("run", tmp_path, cases, config), *scoped])

    assert (code != 0) is refused
    if refused:
        assert "E_ARTIFACT_REQUIRES_EXTRACT" in capsys.readouterr().err
    else:
        result = load_case_status(cases / "HBM", "HBM").results["H"]["memory_dir-001"]["vol_windows_pstree"][VOLATILITY]
        assert (result.status, result.error_code) == ("skipped", "E_TOOL_PLUGIN_UNSUPPORTED")


@pytest.mark.parametrize("target", ["inside", "outside"])
def test_hbm_004_the_resolver_reads_no_signature_outside_the_artifact(tmp_path: Path, target: str) -> None:
    directory = tmp_path / "memory"
    (directory / "kept").mkdir(parents=True)
    image = (directory / "kept" if target == "inside" else tmp_path) / "image.bin"
    image.write_bytes(HIBR)
    try:
        (directory / "saved.dmp").symlink_to(image)
    except OSError:
        pytest.skip("this host cannot make a symbolic link")

    refusal = runner_input_refusal(VOLATILITY, directory, None)

    assert (refusal is not None) is (target == "inside"), "an image outside is not read, so it is not known to be a hibernation file"
