# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Volatility 3 from its requirements file, through uv (14章 STL-037..STL-043).

Nothing is installed or downloaded: ``uv`` is replaced, either at the module's entry points
(``FakeUv``) or one level lower, at the subprocess, where its command lines and the text it
prints can be checked.
"""

# ruff: noqa: S101

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from atoami.cli import main
from atoami.tool_setup import lock as lock_module
from atoami.tool_setup import uv as uv_module
from atoami.tool_setup.handlers.volatility3 import Volatility3SetupHandler
from atoami.tool_setup.lock import SetupLockSource
from atoami.tool_setup.pin import PINNABLE_TOOLS, pin_tools
from atoami.tool_setup.requirements import HEADER, RequirementsSource, load_requirements, parse_requirements
from atoami.tool_setup.settings import SetupToolsSettings
from tests.setup_lock_support import FakeUv, requirements_text, write_requirements_file
from tests.subprocess_support import patch_subprocess

_REPO = Path(__file__).resolve().parent.parent
_UV_MISMATCH = """Using Python 3.13.16 environment at: v
Resolved 4 packages in 3ms
error: Failed to download `pefile==2024.8.26`
  cause: Hash mismatch for `pefile==2024.8.26`

         Expected:
           sha256:0ff6c5d8b43e8c37bb6e6dd5085658d658a7a0bdcd20b6a07b1fcfc1c4e9d632

         Computed:
           sha256:76f8b485dcd3b1bb8166f1128d395fa3d87af26360c2358fb75b80019b957c6f
"""


def _handler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Volatility3SetupHandler, FakeUv, Path]:
    uv = FakeUv(monkeypatch)
    source = write_requirements_file(tmp_path / "volatility3-requirements.txt")
    return Volatility3SetupHandler(SetupToolsSettings(), source), uv, source.path


def _tree(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()} if root.exists() else {}


# ---------------------------------------------------------------------------
# The requirements file (design ch.5「volatility3-requirements.txt」)
# ---------------------------------------------------------------------------

_UV_STYLE = """# a comment
numpy==2.0.2 ; python_version < '3.13' \\
    --hash=sha256:{a} \\
    --hash=sha256:{b}
    # via volatility3
numpy==2.3.0 ; python_version >= '3.13' \\
    --hash=sha256:{c}
volatility3==2.28.2 \\
    --hash=sha256:{a}
"""


def _digests() -> dict[str, str]:
    return {key: hashlib.sha256(key.encode()).hexdigest() for key in "abc"}


def test_a_requirements_file_in_the_form_uv_writes_is_read_with_markers_and_comments() -> None:
    requirements = parse_requirements(_UV_STYLE.format(**_digests()), Path("r.txt"))

    assert [(item.name, item.version, item.marker, len(item.hashes)) for item in requirements] == [
        ("numpy", "2.0.2", "python_version < '3.13'", 2),
        ("numpy", "2.3.0", "python_version >= '3.13'", 1),
        ("volatility3", "2.28.2", "", 1),
    ]


@pytest.mark.parametrize(
    "text",
    [
        "volatility3\n",
        "volatility3>=2.0 \\\n    --hash=sha256:{a}\n",
        "volatility3==2.* \\\n    --hash=sha256:{a}\n",
        "volatility3==2.28.2\n",
        "volatility3==2.28.2 \\\n    --hash=sha256:{a}ZZ\n",
        "volatility3==2.28.2 \\\n    --hash=sha256:{upper}\n",
        "volatility3==2.28.2 \\\n    --hash=sha256:abcd\n",
        "volatility3==2.28.2 \\\n    --hash=md5:d41d8cd98f00b204e9800998ecf8427e\n",
        "-r other.txt\n",
        "--index-url https://example.invalid/simple\nvolatility3==2.28.2 \\\n    --hash=sha256:{a}\n",
        "--find-links https://example.invalid/wheels\n",
        "https://example.invalid/volatility3-2.28.2-py3-none-any.whl\n",
        "./local/volatility3\n",
        "volatility3 @ https://example.invalid/v.whl \\\n    --hash=sha256:{a}\n",
        "# only a comment\n",
        "",
    ],
    ids=[
        "unpinned",
        "lower-bound",
        "wildcard",
        "no-hash",
        "hash-garbage",
        "hash-uppercase",
        "hash-short",
        "hash-md5",
        "include",
        "index-url",
        "find-links",
        "url",
        "path",
        "direct-reference",
        "comment-only",
        "empty",
    ],
)
def test_a_requirements_file_that_is_not_fully_pinned_and_hashed_is_refused(text: str) -> None:
    """STL-040: something other than the reviewed wheels must not be able to reach the venv through this file."""
    digests = {**_digests(), "upper": _digests()["a"].upper()}

    with pytest.raises(ValueError, match=r"^E_SETUP_CONFIG_INVALID"):
        parse_requirements(text.format(**digests), Path("r.txt"))


def test_the_loaded_file_reports_its_digest_and_its_packages(tmp_path: Path) -> None:
    source = write_requirements_file(tmp_path / "volatility3-requirements.txt")

    loaded = load_requirements(source.path)

    assert loaded is not None
    assert loaded.sha256 == hashlib.sha256(source.path.read_bytes()).hexdigest()
    assert loaded.packages == ["pefile==2024.8.26", "volatility3==2.28.2"]
    assert load_requirements(tmp_path / "absent.txt") is None


def test_a_file_that_cannot_be_decoded_is_the_config_error(tmp_path: Path) -> None:
    path = tmp_path / "volatility3-requirements.txt"
    path.write_bytes(b"\xff\xfe\x00")

    with pytest.raises(ValueError, match=r"^E_SETUP_CONFIG_INVALID"):
        load_requirements(path)


# ---------------------------------------------------------------------------
# STL-042: where uv is found, and how it is run
# ---------------------------------------------------------------------------


def test_uv_is_found_through_uv_then_path_and_a_missing_one_is_the_contract_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configured = tmp_path / "uv-configured"
    configured.write_text("#!", encoding="utf-8")
    on_path = tmp_path / "uv-on-path"
    on_path.write_text("#!", encoding="utf-8")
    monkeypatch.setattr("shutil.which", lambda name: str(on_path) if name == "uv" else None)

    monkeypatch.setenv("UV", str(configured))
    assert uv_module.find_uv() == str(configured)

    # A UV that names nothing is ignored, not an error: PATH is searched next.
    monkeypatch.setenv("UV", str(tmp_path / "nonexistent"))
    assert uv_module.find_uv() == str(on_path)
    monkeypatch.delenv("UV")
    assert uv_module.find_uv() == str(on_path)

    monkeypatch.setattr("shutil.which", lambda _name: None)
    with pytest.raises(RuntimeError, match=r"^E_SETUP_UV_NOT_FOUND") as raised:
        uv_module.find_uv()
    assert "https://docs.astral.sh/uv/" in str(raised.value)


def test_uv_is_not_a_dependency_of_the_project() -> None:
    """STL-042: it would be a second copy of the binary next to the operator's (ADR-0045)."""
    project = tomllib.loads((_REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    assert not any(re.match(r"^uv\b", requirement) for requirement in project["dependencies"])


class _Run:
    """Replaces the subprocess under uv.py: records each command line and its stdin, and answers from a script."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.calls: list[tuple[list[str], str | None]] = []
        self.result = subprocess.CompletedProcess([], returncode, stdout, stderr)
        patch_subprocess(monkeypatch, uv_module, "run", self._run)

    def _run(self, command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        self.calls.append((command, kwargs.get("input")))  # type: ignore[arg-type]
        return self.result


def _option(command: list[str], name: str) -> str:
    return command[command.index(name) + 1]


def test_compile_resolves_wheels_only_for_every_platform_from_standard_input(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _Run(monkeypatch, stdout="volatility3==2.28.2 \\\n    --hash=sha256:" + "a" * 64 + "\n")

    text = uv_module.compile_requirements("uv", ["volatility3", "yara-python"])

    [(command, stdin)] = run.calls
    assert command[:3] == ["uv", "pip", "compile"]
    for flag in ("--no-config", "--universal", "--generate-hashes", "--no-header"):
        assert flag in command
    assert _option(command, "--only-binary") == ":all:"
    assert _option(command, "--python") == sys.executable
    assert _option(command, "--python-version") == uv_module.PYTHON_VERSIONS[0]
    assert command[-1] == "-"
    assert stdin == "volatility3\nyara-python\n"
    assert text.startswith("volatility3==2.28.2")


def test_a_package_uv_cannot_resolve_to_wheels_is_a_download_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    _Run(monkeypatch, returncode=1, stderr="error: Because foo has no usable wheels")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED: uv could not resolve volatility3 to wheels: error: Because foo"):
        uv_module.compile_requirements("uv", ["volatility3"])


def test_the_environment_check_is_a_dry_run_of_the_sync_install_performs(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _Run(monkeypatch)

    uv_module.check_environment("uv", Path("req.txt"), platform="aarch64-unknown-linux-gnu", python_version="3.13")

    [(command, _)] = run.calls
    assert command[:3] == ["uv", "pip", "sync"]
    for flag in ("--no-config", "--dry-run", "--reinstall", "--require-hashes"):
        assert flag in command
    assert _option(command, "--python-platform") == "aarch64-unknown-linux-gnu"
    assert _option(command, "--python-version") == "3.13"
    assert _option(command, "--only-binary") == ":all:"
    assert command[-1] == "req.txt"


def test_an_environment_without_wheels_names_itself_in_the_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _Run(monkeypatch, returncode=1, stderr="error: no wheels with a matching platform tag")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED: .* on x86_64-pc-windows-msvc with Python 3\.13: error: no wheels"):
        uv_module.check_environment("uv", Path("req.txt"), platform="x86_64-pc-windows-msvc", python_version="3.13")


def test_the_venv_is_created_and_synced_without_config_for_the_running_python(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _Run(monkeypatch)

    uv_module.create_venv("uv", Path("venv"))
    uv_module.sync_venv("uv", Path("venv/bin/python"), b"volatility3==2.28.2\n", source=Path("req.txt"))

    (create, _), (sync, stdin) = run.calls
    assert create[:2] == ["uv", "venv"]
    assert "--no-config" in create
    assert _option(create, "--python") == sys.executable
    assert sync[:3] == ["uv", "pip", "sync"]
    assert "--no-config" in sync
    assert Path(_option(sync, "--python")) == Path("venv/bin/python")
    assert "--require-hashes" in sync
    assert "--reinstall" in sync, "an installed package of the same version is not trusted"
    assert _option(sync, "--only-binary") == ":all:"
    assert "--dry-run" not in sync
    # The validated bytes go in on standard input, not by a path that could be replaced meanwhile.
    assert sync[-1] == "-"
    assert stdin == "volatility3==2.28.2\n"


def test_a_hash_mismatch_in_the_text_uv_prints_is_the_digest_error_with_the_pin_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-041: uv's own wording ("Hash mismatch for ...") is what identifies it."""
    _Run(monkeypatch, returncode=1, stderr=_UV_MISMATCH)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH") as raised:
        uv_module.sync_venv("uv", Path("venv/bin/python"), b"x==1 --hash=sha256:00\n", source=Path("req.txt"))

    assert "setup-tools pin --tool volatility3" in str(raised.value)
    assert "req.txt" in str(raised.value)
    assert "76f8b485dcd3b1bb" in str(raised.value), "uv's own report is kept"


@pytest.mark.parametrize("stderr", ["error: Failed to download: connection reset", "", "error: No space left on device"])
def test_any_other_sync_failure_is_an_install_failure(monkeypatch: pytest.MonkeyPatch, stderr: str) -> None:
    """STL-041: only what uv reports as a hash mismatch is the digest error; everything else is not guessed into one."""
    _Run(monkeypatch, returncode=1, stderr=stderr)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: volatility3 uv pip sync failed"):
        uv_module.sync_venv("uv", Path("venv/bin/python"), b"x==1\n", source=Path("req.txt"))


def test_the_python_versions_pin_checks_are_the_ones_the_project_supports() -> None:
    """STL-037: tied to pyproject.toml's requires-python, which this list mirrors."""
    from packaging.specifiers import SpecifierSet  # noqa: PLC0415

    requires = SpecifierSet(tomllib.loads((_REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["requires-python"])
    candidates = [f"3.{minor}" for minor in range(8, 20)]

    assert tuple(version for version in candidates if f"{version}.0" in requires) == uv_module.PYTHON_VERSIONS


# ---------------------------------------------------------------------------
# STL-037 / STL-038: pin
# ---------------------------------------------------------------------------


def _pin(
    tmp_path: Path, *, check: bool = False, tools: tuple[str, ...] = ("volatility3",), settings: SetupToolsSettings | None = None
) -> tuple[object, Path, Path]:
    lock_path = tmp_path / "setup-tools.lock.yaml"
    requirements_path = tmp_path / "volatility3-requirements.txt"
    report = pin_tools(
        list(tools),  # type: ignore[arg-type]
        settings or SetupToolsSettings(),
        SetupLockSource(lock_path),
        RequirementsSource(requirements_path),
        check=check,
        speakeasy_source=RequirementsSource(tmp_path / "speakeasy-requirements.txt", "speakeasy"),
    )
    return report, lock_path, requirements_path


def test_pin_writes_the_resolved_file_after_checking_every_platform_and_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-037: three combinations, each once, on the file as it will be written."""
    uv = FakeUv(monkeypatch)

    report, lock_path, requirements_path = _pin(tmp_path)

    assert uv.compiled_for == [["volatility3", "pycryptodome<4", "yara-python", "capstone"]]
    assert sorted(uv.checks) == sorted((platform, version) for platform in uv_module.PIN_PLATFORMS for version in uv_module.PYTHON_VERSIONS)
    assert len(uv.checks) == 3
    assert requirements_path.read_text(encoding="utf-8") == HEADER + uv.body
    assert report.written  # type: ignore[attr-defined]
    assert {(result.tool, result.status) for result in report.results} == {("volatility3", "added")}  # type: ignore[attr-defined]
    assert not lock_path.exists(), "pinning Volatility 3 alone neither writes nor creates the lock"
    assert load_requirements(requirements_path) is not None, "what pin wrote is what install accepts"


def test_the_inputs_are_the_configured_pip_package_and_extras_once_each(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    uv = FakeUv(monkeypatch)
    settings = SetupToolsSettings.model_validate(
        {"volatility3": {"pip_package": "volatility3==2.28.2", "extra_pip_packages": ["plugin-a", "plugin-a", "plugin-b"]}}
    )

    _pin(tmp_path, settings=settings)

    assert uv.compiled_for == [["volatility3==2.28.2", "plugin-a", "plugin-b"]]


@pytest.mark.parametrize("had_a_file", [True, False])
@pytest.mark.parametrize(
    "failing", [(p, v) for p in uv_module.PIN_PLATFORMS for v in uv_module.PYTHON_VERSIONS], ids=lambda pair: f"{pair[0].split('-')[0]}-{pair[1]}"
)
def test_one_environment_without_wheels_fails_the_pin_and_leaves_the_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: tuple[str, str], had_a_file: bool
) -> None:
    """STL-037: any of the six, not just the first or last."""
    uv = FakeUv(monkeypatch)
    requirements_path = tmp_path / "volatility3-requirements.txt"
    if had_a_file:
        _pin(tmp_path)
    before = requirements_path.read_bytes() if had_a_file else None
    uv.body = requirements_text({"volatility3": ("9.9.9", 1)}, header="")
    uv.fail_check = failing

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED: .*cannot be installed from wheels alone"):
        _pin(tmp_path)

    assert (requirements_path.read_bytes() if requirements_path.exists() else None) == before
    assert not [path for path in tmp_path.iterdir() if path.name.endswith(".tmp")]


def test_pin_check_reports_each_packages_move_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-038: added, updated, unchanged and removed, with version and hash count on each side."""
    uv = FakeUv(monkeypatch)
    _pin(tmp_path)
    requirements_path = tmp_path / "volatility3-requirements.txt"
    before = requirements_path.read_bytes()
    # Upstream moves on: volatility3 updates, pefile goes away, a new dependency appears.
    uv.body = requirements_text({"volatility3": ("2.29.0", 3), "yara-python": ("4.5.4", 1)}, header="")

    report, _, _ = _pin(tmp_path, check=True)

    by_name = {result.artifact: result for result in report.results}  # type: ignore[attr-defined]
    assert {name: result.status for name, result in by_name.items()} == {"volatility3": "updated", "yara-python": "added", "pefile": "removed"}
    assert by_name["volatility3"].previous == {"version": "2.28.2", "hashes": 2}
    assert by_name["volatility3"].current == {"version": "2.29.0", "hashes": 3}
    assert by_name["pefile"].current is None
    assert by_name["yara-python"].previous is None
    assert (report.changed, report.written) == (True, False)  # type: ignore[attr-defined]
    assert requirements_path.read_bytes() == before


def test_pinning_again_with_nothing_new_leaves_the_file_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    FakeUv(monkeypatch)
    _pin(tmp_path)
    requirements_path = tmp_path / "volatility3-requirements.txt"
    before = requirements_path.read_bytes()
    replacements: list[Path] = []
    monkeypatch.setattr(lock_module, "replace_with_retry", lambda _tmp, path: replacements.append(path))

    report, _, _ = _pin(tmp_path)

    assert (report.changed, report.written) == (False, False)  # type: ignore[attr-defined]
    assert {result.status for result in report.results} == {"unchanged"}  # type: ignore[attr-defined]
    assert replacements == []
    assert requirements_path.read_bytes() == before


def test_the_file_is_replaced_once_and_a_failure_leaves_it_and_no_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-038: the failure injected at the rename, the only point at which part of a file could be seen."""
    FakeUv(monkeypatch)
    replacements: list[Path] = []
    real = lock_module.replace_with_retry  # noqa: SLF001

    def _counting(tmp: Path, path: Path) -> None:
        replacements.append(path)
        real(tmp, path)

    monkeypatch.setattr(lock_module, "replace_with_retry", _counting)
    _pin(tmp_path)
    requirements_path = tmp_path / "volatility3-requirements.txt"
    assert replacements == [requirements_path]
    before = requirements_path.read_bytes()

    def _fail(_tmp: Path, _path: Path) -> None:
        msg = "simulated rename failure"
        raise OSError(msg)

    monkeypatch.setattr(lock_module, "replace_with_retry", _fail)
    uv = FakeUv(monkeypatch)
    uv.body = requirements_text({"volatility3": ("3.0.0", 1)}, header="")

    with pytest.raises(OSError, match="simulated rename failure"):
        _pin(tmp_path)

    assert requirements_path.read_bytes() == before
    assert not [path for path in tmp_path.iterdir() if path.name.endswith(".tmp")]


def test_output_uv_wrote_that_install_would_refuse_is_not_pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What pin writes has to be what install accepts: a line install would refuse stops the pin."""
    uv = FakeUv(monkeypatch)
    uv.body = "volatility3\n"

    with pytest.raises(ValueError, match=r"^E_SETUP_CONFIG_INVALID"):
        _pin(tmp_path)

    assert not (tmp_path / "volatility3-requirements.txt").exists()
    assert uv.checks == []


def test_pin_replaces_an_existing_file_that_is_not_valid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin is how a broken file is fixed, so the broken one is the previous state, not an obstacle."""
    FakeUv(monkeypatch)
    (tmp_path / "volatility3-requirements.txt").write_text("volatility3\n", encoding="utf-8")

    report, _, requirements_path = _pin(tmp_path)

    assert {result.status for result in report.results} == {"added"}  # type: ignore[attr-defined]
    assert load_requirements(requirements_path) is not None


def test_a_missing_uv_stops_pin_all_before_anything_is_fetched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-038: --all would resolve the lock tools first; with no uv it resolves nothing."""
    requests: list[str] = []

    def _no_uv() -> str:
        msg = "E_SETUP_UV_NOT_FOUND: uv is needed"
        raise RuntimeError(msg)

    monkeypatch.setattr(uv_module, "find_uv", _no_uv)
    monkeypatch.setattr("atoami.tool_setup.resolve.fetch_latest_github_release", lambda url, **_kwargs: requests.append(url))

    with pytest.raises(RuntimeError, match=r"^E_SETUP_UV_NOT_FOUND"):
        _pin(tmp_path, tools=PINNABLE_TOOLS)

    assert requests == []
    assert not (tmp_path / "setup-tools.lock.yaml").exists()
    assert not (tmp_path / "volatility3-requirements.txt").exists()


def test_pin_all_ends_with_the_requirements_tools_and_writes_the_lock_before_the_requirements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The files are replaced one after the other, the lock first; each is valid on its own."""
    from tests.test_setup_tools_pin import _Upstream  # noqa: PLC0415

    upstream = _Upstream(monkeypatch)
    upstream.serve_defaults()
    written: list[Path] = []
    real = lock_module.replace_with_retry  # noqa: SLF001
    monkeypatch.setattr(lock_module, "replace_with_retry", lambda tmp, path: (written.append(path), real(tmp, path)))

    report, lock_path, requirements_path = _pin(tmp_path, tools=PINNABLE_TOOLS)

    assert written == [lock_path, requirements_path, tmp_path / "speakeasy-requirements.txt"]
    assert [result.tool for result in report.results][-1] == "tesseract"  # type: ignore[attr-defined]
    assert PINNABLE_TOOLS[-5:] == ("volatility3", "speakeasy", "memprocfs", "sevenzip", "tesseract")


def test_the_cli_pin_names_the_requirements_file_and_reports_per_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeUv(monkeypatch)
    requirements_path = tmp_path / "volatility3-requirements.txt"

    rc = main(
        [
            "setup-tools",
            "pin",
            "--tool",
            "volatility3",
            "--check",
            "--setup-config",
            "config/setup-tools.yaml",
            "--setup-lock",
            str(tmp_path / "setup-tools.lock.yaml"),
            "--volatility3-requirements",
            str(requirements_path),
            "--speakeasy-requirements",
            str(tmp_path / "speakeasy-requirements.txt"),
        ],
    )

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["volatility3_requirements"] == str(requirements_path)
    assert (payload["mode"], payload["changed"], payload["written"]) == ("check", True, False)
    assert [(result["artifact"], result["status"], result["to"]) for result in payload["results"]] == [
        ("pefile", "added", {"version": "2024.8.26", "hashes": 2}),
        ("volatility3", "added", {"version": "2.28.2", "hashes": 2}),
    ]
    assert not requirements_path.exists()


# ---------------------------------------------------------------------------
# STL-039..STL-041: install and update
# ---------------------------------------------------------------------------


def test_a_missing_requirements_file_stops_before_the_venv_is_touched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-040: E_SETUP_NOT_PINNED with the pin command; no venv, no root, no tools.yaml."""
    uv = FakeUv(monkeypatch)
    handler = Volatility3SetupHandler(SetupToolsSettings(), RequirementsSource(tmp_path / "absent.txt"))

    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_PINNED") as raised:
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert "setup-tools pin --tool volatility3" in str(raised.value)
    assert uv.created == []
    assert uv.synced == []
    assert not (tmp_path / "tools").exists()
    assert not (tmp_path / "tools.yaml").exists()


@pytest.mark.parametrize("action", ["install", "update"])
@pytest.mark.parametrize("content", ["volatility3\n", "volatility3==2.28.2\n", "-r other.txt\n", ""])
def test_an_invalid_requirements_file_leaves_the_existing_venv_and_tools_yaml_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str, content: str
) -> None:
    """STL-040."""
    handler, uv, requirements_path = _handler(tmp_path, monkeypatch)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    handler.install(tools_root=tools_root, config_path=config_path)
    before, config_before = _tree(tools_root), config_path.read_bytes()
    synced = len(uv.synced)
    requirements_path.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match=r"^E_SETUP_CONFIG_INVALID"):
        getattr(Volatility3SetupHandler(SetupToolsSettings(), RequirementsSource(requirements_path)), action)(
            tools_root=tools_root, config_path=config_path
        )

    assert len(uv.synced) == synced
    assert _tree(tools_root) == before
    assert config_path.read_bytes() == config_before


def test_a_missing_uv_stops_the_install_before_anything_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-042: uv is checked first, so with neither uv nor a usable file the answer is about uv."""
    handler, uv, _ = _handler(tmp_path, monkeypatch)

    def _no_uv() -> str:
        msg = "E_SETUP_UV_NOT_FOUND: uv is needed"
        raise RuntimeError(msg)

    monkeypatch.setattr("atoami.tool_setup.handlers.volatility3.find_uv", _no_uv)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_UV_NOT_FOUND"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert uv.created == []
    assert not (tmp_path / "tools").exists()
    assert not (tmp_path / "tools.yaml").exists()


def _with_real_sync(monkeypatch: pytest.MonkeyPatch, stderr: str) -> None:
    """Keep the fake venv creation, but let sync_venv run for real over a uv that fails with ``stderr``."""
    monkeypatch.setattr("atoami.tool_setup.handlers.volatility3.sync_venv", uv_module.sync_venv)
    _Run(monkeypatch, returncode=1, stderr=stderr)


@pytest.mark.parametrize(
    ("stderr", "code"),
    [(_UV_MISMATCH, "E_SETUP_DIGEST_MISMATCH"), ("error: Failed to download: connection reset", "E_SETUP_INSTALL_FAILED")],
    ids=["hash-mismatch", "other-failure"],
)
def test_a_failed_sync_restores_the_previous_venv_and_leaves_tools_yaml_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stderr: str, code: str
) -> None:
    """STL-041: installed once; the next sync fails after changing the venv; it returns as it was."""
    handler, uv, _ = _handler(tmp_path, monkeypatch)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    handler.install(tools_root=tools_root, config_path=config_path)
    before, config_before = _tree(tools_root), config_path.read_bytes()
    _with_real_sync(monkeypatch, stderr)
    created = Volatility3SetupHandler._venv_python  # noqa: SLF001
    assert created(tools_root / "volatility3" / "venv").exists()
    # The sync half-ran: it removed a file before reporting the failure.
    real_run = uv_module.subprocess.run

    def _run_after_damage(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        (tools_root / "volatility3" / "venv" / "bin" / "vol").unlink()
        return real_run(command, **kwargs)  # type: ignore[no-any-return]

    patch_subprocess(monkeypatch, uv_module, "run", _run_after_damage)

    with pytest.raises(RuntimeError, match=rf"^{code}") as raised:
        handler.update(tools_root=tools_root, config_path=config_path)

    if code == "E_SETUP_DIGEST_MISMATCH":
        assert "setup-tools pin --tool volatility3" in str(raised.value)
    assert _tree(tools_root) == before
    assert config_path.read_bytes() == config_before


def test_a_first_install_whose_sync_fails_leaves_no_venv_and_no_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-041."""
    handler, _, _ = _handler(tmp_path, monkeypatch)
    _with_real_sync(monkeypatch, _UV_MISMATCH)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert not (tmp_path / "tools" / "volatility3" / "venv").exists()
    assert not (tmp_path / "tools.yaml").exists()


def _venv(venv: Path, *, layout: str, base: Path | None) -> Path:
    """A venv as ``uv`` leaves it on Windows (a launcher and ``home``) or elsewhere (a link), made from ``base``; ``None`` is a base that is gone."""
    home = base or venv.parent / "removed-python"
    python = venv / ("Scripts/python.exe" if layout == "windows" else "bin/python")
    python.parent.mkdir(parents=True)
    if layout == "windows":
        python.write_bytes(b"MZ")
    else:
        python.symlink_to(home / "python.exe")
    (venv / "pyvenv.cfg").write_text(f"home = {home}\nimplementation = CPython\n", encoding="utf-8")
    return venv


@pytest.mark.parametrize("layout", ["windows", "posix"])
def test_only_a_venv_whose_base_python_is_gone_is_removed(tmp_path: Path, layout: str) -> None:
    """STL-080: a venv that can start is kept; one whose base Python is gone is removed, and nothing beside it."""
    if layout == "posix" and sys.platform == "win32":
        pytest.skip("making a symbolic link needs a privilege on Windows")
    base = tmp_path / "python"
    base.mkdir()
    (base / "python.exe").write_bytes(b"MZ")
    kept = _venv(tmp_path / "kept", layout=layout, base=base)
    gone = _venv(tmp_path / "gone", layout=layout, base=None)
    other = tmp_path / "not-a-venv"
    other.mkdir()

    for venv in (kept, gone, other, tmp_path / "absent"):
        uv_module.remove_venv_without_python(venv)

    assert kept.exists()
    assert not gone.exists()
    assert other.exists()
    assert (base / "python.exe").exists()


def test_install_makes_a_venv_again_when_its_base_python_is_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-081."""
    handler, _, _ = _handler(tmp_path, monkeypatch)
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    handler.install(tools_root=tools_root, config_path=config_path)
    venv = tools_root / "volatility3" / "venv"
    shutil.rmtree(venv)
    _venv(venv, layout="windows", base=None)
    (venv / "left-over").write_bytes(b"")

    result = handler.install(tools_root=tools_root, config_path=config_path)

    assert result.status == "success"
    assert not (venv / "left-over").exists()


# ---------------------------------------------------------------------------
# STL-043: what list, --dry-run and the results say
# ---------------------------------------------------------------------------


def test_list_and_dry_run_report_the_requirements_file_as_pinned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeUv(monkeypatch)
    source = write_requirements_file(tmp_path / "volatility3-requirements.txt")
    digest = hashlib.sha256(source.path.read_bytes()).hexdigest()
    expected = {"requirements": source.path.as_posix(), "sha256": digest, "packages": ["pefile==2024.8.26", "volatility3==2.28.2"]}
    arguments = [
        "--setup-config",
        "config/setup-tools.yaml",
        "--setup-lock",
        str(tmp_path / "none.yaml"),
        "--volatility3-requirements",
        str(source.path),
    ]

    assert main(["setup-tools", "list", *arguments]) == 0
    assert json.loads(capsys.readouterr().out)["pinned"]["volatility3"] == expected

    assert main(["setup-tools", "install", "--tool", "volatility3", "--dry-run", *arguments]) == 0
    [step] = json.loads(capsys.readouterr().out)["steps"]
    assert step["pinned"] == expected
    assert step["source"] == "volatility3, pycryptodome<4, yara-python, capstone, pypykatz"
    assert "pefile==2024.8.26" in step["summary"]
    assert digest[:12] in step["summary"]


def test_the_install_result_names_the_file_its_digest_the_uv_and_the_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeUv(monkeypatch)
    source = write_requirements_file(tmp_path / "volatility3-requirements.txt")

    rc = main(
        [
            "setup-tools",
            "install",
            "--tool",
            "volatility3",
            "--setup-config",
            "config/setup-tools.yaml",
            "--volatility3-requirements",
            str(source.path),
            "--tools-root",
            str(tmp_path / "tools"),
            "--tools-config",
            str(tmp_path / "tools.yaml"),
        ],
    )

    assert rc == 0
    [result] = json.loads(capsys.readouterr().out)["results"]
    assert result["artifacts"] == []
    assert result["sources"] == {
        "requirements": source.path.as_posix(),
        "requirements_sha256": hashlib.sha256(source.path.read_bytes()).hexdigest(),
        "uv": "uv-fake",
    }
    assert "packages=pefile==2024.8.26,volatility3==2.28.2" in result["details"]
    assert "linux_symbols=deferred:" in result["details"]


@pytest.mark.parametrize("subcommand", ["install", "update"])
def test_install_and_update_take_no_part_in_resolving(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, subcommand: str) -> None:
    """Nothing is resolved at install time: the versions are the file's."""
    handler, uv, _ = _handler(tmp_path, monkeypatch)

    getattr(handler, subcommand)(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert uv.compiled_for == []
    assert uv.checks == []


# ---------------------------------------------------------------------------
# STL-045 / STL-046: what is installed and reported is what was validated and what went in
# ---------------------------------------------------------------------------


def test_the_bytes_validated_before_the_venv_work_are_the_bytes_that_are_installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-045: the file is replaced while the venv is being created; uv still gets, and the result still names, what was checked."""
    handler, uv, requirements_path = _handler(tmp_path, monkeypatch)
    original = requirements_path.read_bytes()
    replaced = requirements_text({"volatility3": ("2.29.0", 1)}).encode()
    uv.on_create = lambda _venv: requirements_path.write_bytes(replaced)

    result = handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert uv.synced_bytes == [original]
    assert result.sources is not None
    assert result.sources["requirements_sha256"] == hashlib.sha256(original).hexdigest()
    assert result.sources["requirements"] == requirements_path.as_posix(), "provenance keeps the configured path"
    assert "volatility3==2.28.2" in result.details
    assert "2.29.0" not in result.details


def test_the_result_names_the_packages_that_went_into_the_venv_not_every_marker_branch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-046: two numpy versions are pinned for two Python versions; only the one installed is claimed."""
    uv = FakeUv(monkeypatch)
    path = tmp_path / "volatility3-requirements.txt"
    path.write_text(_UV_STYLE.format(**_digests()), encoding="utf-8")
    handler = Volatility3SetupHandler(SetupToolsSettings(), RequirementsSource(path))
    uv.installed = ["numpy==2.3.0", "volatility3==2.28.2"]

    result = handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert result.details.startswith("packages=numpy==2.3.0,volatility3==2.28.2;")
    assert "2.0.2" not in result.details
    # What the file pins, for list and --dry-run, is every branch.
    pinned = handler.pinned_view()
    assert pinned is not None
    assert pinned.packages == ["numpy==2.0.2", "numpy==2.3.0", "volatility3==2.28.2"]
