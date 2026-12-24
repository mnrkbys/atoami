# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Checks of the CA-002 fixes that need a real Windows machine (opt-in; every test is skipped elsewhere).

Why: the fixes of F-0053, F-0055, F-0056 and F-0059 were checked on Linux with stand-ins and platform switches. What they
rest on is only seen on Windows: NTFS alternate data streams, junctions, a real RECmd and AmcacheParser, a Japanese
(cp932) console, and the file system refusing symbolic links without the privilege. Each test goes through the
application's public paths (the CLI's ``main``, the MCP tool handlers, the Runners), not through the internal functions alone.

What each test shows (the Finding it comes from):

- F-0059 ``test_a_named_stream_is_refused_with_and_without_the_integrity_table``: ``file.txt:secret`` and a glob holding
  ``:`` are refused as ``E_EVIDENCE_PATH_INVALID``, while ``file.txt`` is read, whether or not the integrity table is there.
- F-0053 ``test_a_junction_in_place_of_integrity_never_lets_a_table_out_of_the_case``: with ``integrity/`` a junction to a
  directory outside the case, ``add-artifact`` writes nothing there, ``delete-host`` deletes nothing there, and a read treats
  the table behind the junction as absent (whole-artifact verification).
- F-0056 ``test_a_japanese_registry_key_and_data_come_back_unchanged``: a hive saved with ``reg save`` holding a Japanese key
  and data is searched through ``query_registry_adhoc`` (search and key modes); they come back as they were, with no replacement
  character, and the value name RECmd cannot read comes back as ``null`` with ``W_RECMD_VALUE_NAME_UNREADABLE`` (ADR-0044). ``test_a_japanese_value_name_comes_back_unchanged`` is expected to fail (xfail): RECmd itself cannot read a non-ASCII value
  name, so it only shows, as XPASS, that RECmd was fixed.
- F-0055 (RECmd): a dirty hive registered alone (``registry_hive``) does not use the logs beside it, in the MCP query and in
  the Runner, and the message points at ``registry_dir``; registered as a directory (``registry_dir``) it is replayed.
- F-0055 (single hive route): ``test_a_single_hive_is_handed_over_alone_by_link_or_copy`` shows which route a lone hive takes
  (symbolic link, or copy where links are refused) and that the directory RECmd gets holds nothing else. It is run twice: as
  the machine is, and with link creation made to fail, so the copy route is checked in an elevated shell too.
- F-0055 (AmcacheParser): a bare ``Amcache.hve`` path does not hand over the log beside it; the directory does.

Environment variables (set the ones a test needs; a test without them is skipped, with the reason in ``-rs``):

- ``ATOAMI_RECMD_TOOLS``: a ``tools.yaml`` whose ``tools.recmd`` (and ``tools.amcache_parser``) are real tools, normally the
  repository's ``config\\tools.yaml``. Relative paths in it are taken from the directory pytest runs in (the repository root).
- ``ATOAMI_DIRTY_HIVE``: a dirty hive with its ``.LOG1`` / ``.LOG2`` in the same directory (for example ``NTUSER.DAT``).
- ``ATOAMI_AMCACHE_HIVE``: an ``Amcache.hve`` with its logs in the same directory.

The samples are copied to a temporary directory before use; the originals are not touched. The one thing written outside it
is the temporary registry key ``HKCU\\Software\\ApTest-<id>`` of the F-0056 test, deleted afterwards.

Run from the repository root in PowerShell (``-rA`` lists every test's captured output, where the routes taken are printed)::

    $env:ATOAMI_RECMD_TOOLS = "$PWD\\config\\tools.yaml"
    $env:ATOAMI_DIRTY_HIVE = "C:\\path\\to\\samples\\artifacts\\registry_dir\\users\\NTUSER.DAT"
    $env:ATOAMI_AMCACHE_HIVE = "C:\\path\\to\\samples\\artifacts\\amcache_entries\\Amcache.hve"
    uv run pytest -q tests/test_windows_real.py -rA

Run it once in an elevated PowerShell (symbolic links can be made) and once in a normal one (they cannot).
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import uuid
from contextlib import closing, contextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.mcp_evidence_harness import CASE_ID, HOST_ID
from tests.mcp_harness import error, make_context, ok

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="needs a real Windows machine (NTFS, junctions, reg.exe, RECmd and AmcacheParser)")

TOOLS_ENV = "ATOAMI_RECMD_TOOLS"
DIRTY_HIVE_ENV = "ATOAMI_DIRTY_HIVE"
AMCACHE_HIVE_ENV = "ATOAMI_AMCACHE_HIVE"
FILE_ARTIFACT = "file_collection-001"


# --- helpers ----------------------------------------------------------------------------------------------------------


def _env_path(name: str, what: str) -> Path:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"set {name} to {what}")
    path = Path(value)
    if not path.exists():
        pytest.skip(f"{name} points at {path}, which does not exist")
    return path


def _cli(*argv: str) -> int:
    from atoami.cli import main  # noqa: PLC0415 -- the CLI is imported first, as the other tests do

    return main(list(argv))


def _make_case(tmp_path: Path, evidence: Path, artifact_type: str) -> tuple[Path, list[str], str]:
    """A case with one Windows host and ``evidence`` registered through the CLI; returns ``(case_dir, base_args, artifact_id)``."""
    from atoami.core import case as core_case  # noqa: PLC0415

    cases = tmp_path / "cases"
    base = ["--case-id", CASE_ID, "--cases-dir", str(cases)]
    assert _cli("create-case", *base) == 0
    assert _cli("add-host", *base, "--host-id", HOST_ID, "--os", "windows") == 0
    assert _cli("add-artifact", *base, "--host-id", HOST_ID, "--type", artifact_type, "--path", str(evidence)) == 0
    case_dir = cases / CASE_ID
    manifest = core_case.load_case_manifest(case_dir / "case.yaml", base_dir=cases)
    return case_dir, base, manifest.hosts[0].artifacts[-1].artifact_id


def _tools_context(cases_dir: Path, tools_yaml: Path) -> Any:  # noqa: ANN401 -- an McpContext
    return replace(make_context(cases_dir), tools_config_path=tools_yaml)


def _tool_path(tools_yaml: Path, key: str) -> tuple[Path, Path | None]:
    """A real tool from ``tools_yaml`` and, when it is a ``.dll``, the ``dotnet`` that launches it."""
    from atoami.config import load_tool_path  # noqa: PLC0415
    from atoami.runners.tool_exec import DOTNET_TOOL_KEY, is_dotnet_assembly  # noqa: PLC0415

    tool = load_tool_path(tools_yaml, key, missing_error=f"tools.{key} is missing from {tools_yaml}")
    dotnet = load_tool_path(tools_yaml, DOTNET_TOOL_KEY, missing_error="tools.dotnet is missing") if is_dotnet_assembly(tool) else None
    return tool, dotnet


def _run_context(artifact_type: str, capability: str, output_dir: Path, dotnet: Path | None) -> Any:  # noqa: ANN401 -- a RunContext
    from atoami.runners.base import RunContext  # noqa: PLC0415
    from atoami.vocabulary import ArtifactType  # noqa: PLC0415

    return RunContext(
        host_id=HOST_ID,
        artifact_id="art-001",
        artifact_type=ArtifactType(artifact_type),
        capability=capability,
        output_dir=output_dir,
        dotnet_path=dotnet,
    )


def _copy_with_logs(hive: Path, into: Path) -> Path:
    """Copy ``hive`` and the transaction logs beside it (whatever their spelling) into ``into``; returns the copy of the hive."""
    into.mkdir(parents=True, exist_ok=True)
    for entry in hive.parent.iterdir():
        if entry.is_file() and entry.name.lower().startswith(hive.name.lower()):
            shutil.copy2(entry, into / entry.name)
    return into / hive.name


def _require_dirty_with_logs(hive: Path) -> None:
    from atoami.runners.registry.hive_state import is_dirty, transaction_logs  # noqa: PLC0415

    if not is_dirty(hive):
        pytest.skip(f"{hive.name} is not dirty (its sequence numbers agree), so a log would not be needed: use a dirty sample")
    if not transaction_logs(hive):
        pytest.skip(f"{hive.name} has no .LOG1 / .LOG2 beside it in the sample")


def _snapshot(directory: Path) -> dict[str, bytes]:
    return {str(path.relative_to(directory)): path.read_bytes() for path in sorted(directory.rglob("*")) if path.is_file()}


def _make_junction(link: Path, target: Path) -> None:
    import _winapi  # noqa: PLC0415 -- only on Windows

    try:
        _winapi.CreateJunction(str(target), str(link))
    except OSError as exc:
        pytest.skip(f"cannot create a junction here: {exc}")


class _InputWatcher:
    """Watches what the public paths hand to RECmd and AmcacheParser: the directory the tool gets, and how a lone hive got there.

    ``modules`` are the modules that call ``tool_input`` (the MCP query, a Runner). Each call is recorded as the names in the
    directory handed to the tool (``listings``) while the real ``tool_input`` still runs; ``routes`` says, for each lone hive,
    whether it was put there as a symbolic link or as a copy (the route of the F-0055 fix).
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *modules: object) -> None:
        from atoami.runners.registry import hive_state  # noqa: PLC0415

        self.listings: list[list[str]] = []
        self.routes: list[str] = []
        real_tool_input = hive_state.tool_input
        real_expose = hive_state._expose  # noqa: SLF001 -- observing which route the public paths take

        @contextmanager
        def watched(registry_input: Path, **kwargs: Any) -> Iterator[tuple[Path, dict[str, Path]]]:  # noqa: ANN401 -- tool_input's own keywords
            with real_tool_input(registry_input, **kwargs) as (handed, linked):
                directory = handed.parent if handed.is_file() else handed
                self.listings.append(sorted(entry.name for entry in directory.iterdir()))
                yield handed, linked

        def expose(link: Path, original: Path) -> None:
            real_expose(link, original)
            self.routes.append("symlink" if link.is_symlink() else "copy")

        real_named_input = hive_state.named_input

        @contextmanager
        def watched_named(hive: Path, logs: dict[str, Path], name: str = "hive") -> Iterator[Path]:
            with real_named_input(hive, logs, name) as named:
                # under the hive's own name, so a listing reads the same whichever path reached the tool
                self.listings.append(sorted(entry.name.replace(name, hive.name, 1) for entry in named.parent.iterdir()))
                yield named

        for module in modules:
            if hasattr(module, "tool_input"):
                monkeypatch.setattr(module, "tool_input", watched)
            else:
                monkeypatch.setattr(module, "named_input", watched_named)
        monkeypatch.setattr(hive_state, "_expose", expose)

    def report(self, label: str) -> str:
        route = ",".join(self.routes) or "none"
        print(f"[route] {label}: handed to the tool {self.listings}; a lone hive went by {route}")  # noqa: T201 -- the point is the output (see -rA)
        return route


def _tool_input_modules() -> tuple[object, ...]:
    """The modules that hand a hive to a tool: the MCP query and the two Runners."""
    from atoami.mcp import adhoc_registry  # noqa: PLC0415
    from atoami.runners.registry import amcache_parser, recmd  # noqa: PLC0415

    return adhoc_registry, recmd, amcache_parser


def _refuse_links(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make symbolic links fail as they do without the privilege, so the copy route is taken in an elevated shell too."""

    def refuse(self: Path, target: object, target_is_directory: bool = False) -> None:  # noqa: FBT001, FBT002, ARG001 -- mirrors Path.symlink_to
        raise OSError("symbolic links are not permitted here")  # noqa: EM101, TRY003

    monkeypatch.setattr(Path, "symlink_to", refuse)


def _registry_hive_outcomes(context: Any, artifact_id: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    from tests.mcp_harness import call_tool  # noqa: PLC0415

    result = call_tool(context, "query_registry_adhoc", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact_id, **arguments})
    if result.is_error:
        return {"is_error": True, **json.loads(result.content[0].text)}
    assert result.structured_content is not None
    return {"is_error": False, **result.structured_content}


# --- F-0059: NTFS named streams ---------------------------------------------------------------------------------------


def test_a_named_stream_is_refused_with_and_without_the_integrity_table(tmp_path: Path) -> None:
    root = tmp_path / "evidence" / "streams"
    root.mkdir(parents=True)
    (root / "file.txt").write_bytes(b"visible\n")  # bytes: text mode would write \r\n on Windows
    stream = f"{root / 'file.txt'}:secret"
    try:
        Path(stream).write_bytes(b"hidden")
        assert Path(stream).read_bytes() == b"hidden"  # the precondition: the stream really exists
    except OSError as exc:
        pytest.skip(f"this file system cannot hold an NTFS stream: {exc}")
    case_dir, _, artifact_id = _make_case(tmp_path, root, "file_collection")
    table = case_dir / "integrity" / HOST_ID / f"{artifact_id}.json"
    context = make_context(case_dir.parent)

    def check(label: str) -> None:
        base = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact_id}
        assert ok(context, "read_evidence_file", {**base, "path": "file.txt"})["content"] == "visible\n", label
        assert error(context, "read_evidence_file", {**base, "path": "file.txt:secret"})["error_code"] == "E_EVIDENCE_PATH_INVALID", label
        assert error(context, "list_evidence_files", {**base, "glob": "*:secret"})["error_code"] == "E_EVIDENCE_PATH_INVALID", label

    assert table.is_file(), "add-artifact should have written the integrity table"
    check("with the table")
    table.unlink()  # no table: the read falls back to verifying the whole artifact
    check("without the table")


# --- F-0053: a junction in place of integrity/ ------------------------------------------------------------------------


def test_a_junction_in_place_of_integrity_never_lets_a_table_out_of_the_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.core import case as core_case  # noqa: PLC0415
    from atoami.core import integrity  # noqa: PLC0415
    from atoami.mcp import evidence_target  # noqa: PLC0415

    evidence = tmp_path / "evidence" / "first"
    evidence.mkdir(parents=True)
    (evidence / "a.txt").write_bytes(b"alpha\n")
    (evidence / "b.txt").write_bytes(b"bravo\n")
    case_dir, base, artifact_id = _make_case(tmp_path, evidence, "file_collection")
    table = case_dir / "integrity" / HOST_ID / f"{artifact_id}.json"
    assert table.is_file()

    # Move the case's tables out of the case and put a junction where they were; the table behind it is a good one.
    outside = tmp_path / "outside"
    shutil.move(str(case_dir / "integrity"), str(outside))
    (outside / HOST_ID / "canary.json").write_bytes(b"{}")
    _make_junction(case_dir / "integrity", outside)
    assert (case_dir / "integrity" / HOST_ID / f"{artifact_id}.json").is_file()  # reachable through the junction
    before = _snapshot(outside)

    # A read does not trust the table behind the junction: it verifies the whole artifact, so the other file is hashed too.
    hashed: list[str] = []
    real_hash = integrity.sha256_of_file

    def spy(path: Path, check: Callable[[], None] | None = None) -> str:
        hashed.append(Path(path).name)
        return real_hash(path, check)

    for module in (integrity, core_case, evidence_target):
        monkeypatch.setattr(module, "sha256_of_file", spy)
    context = make_context(case_dir.parent)
    arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact_id, "path": "a.txt"}
    assert ok(context, "read_evidence_file", arguments)["content"] == "alpha\n"
    assert {"a.txt", "b.txt"} <= set(hashed), f"only {hashed} were hashed: the table behind the junction was used"
    monkeypatch.undo()

    # Registering and deleting never touch what the junction leads to.
    second = tmp_path / "evidence" / "second"
    second.mkdir(parents=True)
    (second / "x.txt").write_bytes(b"x\n")
    assert _cli("add-artifact", *base, "--host-id", HOST_ID, "--type", "file_collection", "--path", str(second)) == 0
    assert _snapshot(outside) == before, "add-artifact wrote through the junction"
    assert _cli("delete-host", *base, "--host-id", HOST_ID, "--confirm") == 0
    assert _snapshot(outside) == before, "delete-host removed a file through the junction"


# --- F-0056: a Japanese registry key through a real RECmd -------------------------------------------------------------


@pytest.fixture
def saved_japanese_hive(tmp_path: Path) -> Iterator[Path]:
    """A clean hive made with ``reg save`` from a temporary key under HKCU holding a Japanese key, value name and data."""
    _env_path(TOOLS_ENV, "a tools.yaml with a real recmd (the repository's config\\tools.yaml)")  # before any change to the registry
    key = f"HKCU\\Software\\ApTest-{uuid.uuid4().hex[:8]}"

    def reg(*argv: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["reg", *argv], capture_output=True, check=False)  # noqa: S603, S607 -- reg.exe, argv list

    def reason(done: subprocess.CompletedProcess[bytes]) -> str:
        return (done.stdout + done.stderr).decode("mbcs", errors="replace").strip()

    created = reg("add", f"{key}\\日本語キー", "/v", "値の名前", "/t", "REG_SZ", "/d", "データ", "/f")
    if created.returncode != 0:
        pytest.skip(f"reg add failed: {reason(created)}")
    try:
        hive = tmp_path / "saved" / "ApTest.hiv"
        hive.parent.mkdir()
        saved = reg("save", key, str(hive), "/y")
        if saved.returncode != 0:
            pytest.skip(f"reg save needs a privilege this shell lacks: {reason(saved)}")
        yield hive
    finally:
        reg("delete", key, "/f")


@pytest.fixture
def japanese_query(
    tmp_path: Path, saved_japanese_hive: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Callable[[str, str], dict[str, Any]], _InputWatcher, Path]:
    """The saved Japanese hive registered as a ``registry_hive``, and a function asking the MCP query about it.

    The function returns the response of ``query_registry_adhoc`` for ``(mode, query)`` and fails, showing the rows, if any
    string in them holds a replacement character or RECmd's placeholder for a name it could not read (that string must
    never be returned as a value name: ADR-0044). A log nobody registered sits beside the hive, so what RECmd is handed can be checked.
    """
    tools_yaml = _env_path(TOOLS_ENV, "a tools.yaml with a real recmd (the repository's config\\tools.yaml)")
    (saved_japanese_hive.parent / f"{saved_japanese_hive.name}.LOG1").write_bytes(b"regf")
    watcher = _InputWatcher(monkeypatch, *_tool_input_modules())
    case_dir, _, artifact_id = _make_case(tmp_path, saved_japanese_hive, "registry_hive")
    context = _tools_context(case_dir.parent, tools_yaml)
    base = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact_id}

    def rows(mode: str, query: str) -> dict[str, Any]:
        body = ok(context, "query_registry_adhoc", {**base, "mode": mode, "query": query})
        text = " ".join(str(value) for item in body["items"] for value in item.values() if value is not None)
        assert "\ufffd" not in text, f"a replacement character came back for {mode} {query!r}: {body['items']}"
        assert "(Unable to determine name)" not in text, f"RECmd's placeholder came back as a value name for {mode} {query!r}: {body['items']}"
        return body

    return rows, watcher, saved_japanese_hive


def test_a_japanese_registry_key_and_data_come_back_unchanged(
    japanese_query: tuple[Callable[[str, str], dict[str, Any]], _InputWatcher, Path],
) -> None:
    """F-0056: the OEM (cp932) output of a real RECmd is decoded, so a Japanese key name and data are returned as they were."""
    rows, watcher, hive = japanese_query
    found = rows("search_key", "日本語")["items"]
    assert any("日本語キー" in str(item["key_path"]) for item in found), f"the Japanese key name was changed: {found}"
    by_data = rows("search_data", "データ")
    assert any("日本語キー" in str(item["key_path"]) and item["value_data"] == "データ" for item in by_data["items"]), (
        f"the Japanese data was changed: {by_data['items']}"
    )
    looked_up = rows("key", "日本語キー")
    assert any(item["value_data"] == "データ" for item in looked_up["items"]), (
        f"the key lookup did not return the Japanese data: {looked_up['items']}"
    )
    assert all("日本語キー" in str(item["key_path"]) for item in looked_up["items"]), f"the key lookup returned another key: {looked_up['items']}"
    # RECmd cannot read the Japanese value name (ADR-0044): the rows carry a null name and the response says so.
    for label, body in (("search_data", by_data), ("key", looked_up)):
        named = [item for item in body["items"] if item["value_data"] == "データ"]
        assert all(item["value_name"] is None for item in named), f"{label}: the unreadable value name was not null: {named}"
        assert "W_RECMD_VALUE_NAME_UNREADABLE" in body["warnings"], f"{label}: no warning for the unreadable value name: {body}"
    route = watcher.report("F-0056 registry_hive through the MCP query")
    assert watcher.listings, "the query never reached RECmd"
    assert all(listing == [hive.name] for listing in watcher.listings), f"RECmd was handed more than the hive: {watcher.listings}"
    assert route != "none"
    assert set(route.split(",")) <= {"symlink", "copy"}


@pytest.mark.xfail(
    strict=False,
    reason='RECmd (its Registry library) cannot read a non-ASCII value name: it reports "(Unable to determine name)"; XPASS means RECmd was fixed',
)
def test_a_japanese_value_name_comes_back_unchanged(
    japanese_query: tuple[Callable[[str, str], dict[str, Any]], _InputWatcher, Path],
) -> None:
    """Not an application property: RECmd loses a UTF-16 value name itself (seen with RECmd run directly), whatever the decoding."""
    rows, _, _ = japanese_query
    by_name = rows("search_value", "値の名前")["items"]
    assert any(item["value_name"] == "値の名前" for item in by_name), f"the Japanese value name was not found: {by_name}"
    looked_up = rows("key", "日本語キー")["items"]
    assert any(item["value_name"] == "値の名前" for item in looked_up), f"the key lookup lost the Japanese value name: {looked_up}"


# --- F-0055: a lone hive and its logs, through a real RECmd -----------------------------------------------------------


def test_a_dirty_hive_registered_alone_does_not_use_the_log_beside_it(tmp_path: Path) -> None:
    from atoami.runners.registry.recmd import RECmdRunner  # noqa: PLC0415

    tools_yaml = _env_path(TOOLS_ENV, "a tools.yaml with a real recmd")
    hive = _copy_with_logs(_env_path(DIRTY_HIVE_ENV, "a dirty hive with its .LOG1 / .LOG2 beside it"), tmp_path / "evidence" / "reg")
    _require_dirty_with_logs(hive)
    case_dir, _, artifact_id = _make_case(tmp_path, hive, "registry_hive")  # the hive alone, with its logs sitting beside it

    body = _registry_hive_outcomes(_tools_context(case_dir.parent, tools_yaml), artifact_id, mode="search_key", query="Software")
    assert not body["is_error"], body
    assert body["items"] == [], body
    assert "W_REGISTRY_DIRTY_HIVE_NO_LOGS" in body["warnings"], body

    recmd, dotnet = _tool_path(tools_yaml, "recmd")
    context = _run_context("registry_hive", "registry_entries", tmp_path / "out-hive", dotnet)
    with pytest.raises(ValueError, match="E_INPUT_DIRTY_HIVE_NO_LOGS") as caught:
        RECmdRunner().run(context=context, tool_path=recmd, artifact_path=hive)
    assert "register a directory artifact (registry_dir) holding the hive and its .LOG1/.LOG2" in str(caught.value)


def test_a_dirty_hive_registered_as_a_directory_is_replayed_from_its_logs(tmp_path: Path) -> None:
    from atoami.runners.registry.recmd import RECmdRunner  # noqa: PLC0415

    tools_yaml = _env_path(TOOLS_ENV, "a tools.yaml with a real recmd")
    hive = _copy_with_logs(_env_path(DIRTY_HIVE_ENV, "a dirty hive with its .LOG1 / .LOG2 beside it"), tmp_path / "evidence" / "reg")
    _require_dirty_with_logs(hive)
    case_dir, _, artifact_id = _make_case(tmp_path, hive.parent, "registry_dir")  # the directory: the logs belong to the artifact

    # "." as a regular expression matches every key, whatever kind of hive the sample is.
    body = _registry_hive_outcomes(_tools_context(case_dir.parent, tools_yaml), artifact_id, mode="search_key", query=".", regex=True)
    assert not body["is_error"], body
    assert body["items"], "RECmd found no key in the replayed hive"
    assert "W_REGISTRY_DIRTY_HIVE_NO_LOGS" not in body["warnings"], body

    recmd, dotnet = _tool_path(tools_yaml, "recmd")
    context = _run_context("registry_dir", "registry_entries", tmp_path / "out-dir", dotnet)
    try:
        RECmdRunner().run(context=context, tool_path=recmd, artifact_path=hive.parent)
    except FileNotFoundError as exc:
        # No batch wrote output. If RECmd parsed every hive, the configured batches simply match nothing in this kind of hive
        # (a sample property); if it skipped one, the logs did not reach it, which is the failure under test.
        if "hives not parsed: none" not in str(exc):
            raise
        pytest.skip(f"RECmd parsed the replayed hive but the default batches match no key in it: {exc}")
    assert not [warning for warning in context.warnings if "W_REGISTRY_DIRTY_HIVE_NO_LOGS" in warning], context.warnings
    assert not [warning for warning in context.warnings if "W_RECMD_HIVE_SKIPPED" in warning], context.warnings


@pytest.mark.parametrize("links", ["as the machine is", "links refused"])
def test_a_single_hive_is_handed_over_alone_by_link_or_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, links: str) -> None:
    """Through the MCP query and the RECmd Runner: the directory RECmd gets holds only the hive, and which route put it there is printed.

    The hive is the dirty sample with its header made clean, so the public paths go on to start RECmd (a dirty one is refused
    before that); RECmd may then fail on the stale data, which does not matter here, only what it was handed does. Logs
    that really sit beside the hive are a precondition: without them the isolation would show nothing.
    """
    from atoami.runners.registry.hive_state import transaction_logs  # noqa: PLC0415
    from atoami.runners.registry.recmd import RECmdRunner  # noqa: PLC0415

    tools_yaml = _env_path(TOOLS_ENV, "a tools.yaml with a real recmd")
    hive = _copy_with_logs(_env_path(DIRTY_HIVE_ENV, "a hive with its logs beside it"), tmp_path / "evidence" / "reg")
    if not transaction_logs(hive):
        pytest.skip(f"{hive.name} has no .LOG1 / .LOG2 beside it in the sample: nothing could leak")
    data = bytearray(hive.read_bytes())
    data[8:12] = data[4:8]  # secondary sequence number := primary, so the header reads clean
    hive.write_bytes(bytes(data))
    if links == "links refused":
        _refuse_links(monkeypatch)
    watcher = _InputWatcher(monkeypatch, *_tool_input_modules())
    case_dir, _, artifact_id = _make_case(tmp_path, hive, "registry_hive")

    body = _registry_hive_outcomes(_tools_context(case_dir.parent, tools_yaml), artifact_id, mode="search_key", query=".", regex=True)
    assert "W_REGISTRY_DIRTY_HIVE_NO_LOGS" not in body.get("warnings", []), body
    recmd, dotnet = _tool_path(tools_yaml, "recmd")
    with suppress(FileNotFoundError, RuntimeError):  # RECmd's own outcome on the stale data is not what is checked
        RECmdRunner().run(context=_run_context("registry_hive", "registry_entries", tmp_path / "out", dotnet), tool_path=recmd, artifact_path=hive)

    route = watcher.report(f"single hive, {links}")
    assert len(watcher.listings) == 2, f"expected the MCP query and the Runner to reach RECmd, saw {watcher.listings}"  # noqa: PLR2004
    assert all(listing == [hive.name] for listing in watcher.listings), f"RECmd was handed more than the hive: {watcher.listings}"
    assert set(route.split(",")) <= {"symlink", "copy"}
    if links == "links refused":
        assert set(route.split(",")) == {"copy"}


# --- F-0055: a bare Amcache.hve through a real AmcacheParser ----------------------------------------------------------


def _amcache_rows(db: Path) -> int:
    """The number of file entries in the normalized store the Runner returned; a missing store or table fails here, not silently."""
    assert db.is_file(), f"the Runner returned {db}, which does not exist"
    with closing(sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)) as connection:
        return int(connection.execute("SELECT COUNT(*) FROM amcache_file_entries").fetchone()[0])


def test_a_bare_amcache_hive_does_not_hand_over_the_log_beside_it_but_the_directory_does(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.runners.registry.amcache_parser import AmcacheParserChildTableRunner  # noqa: PLC0415
    from atoami.runners.registry.hive_state import is_dirty, transaction_logs  # noqa: PLC0415

    tools_yaml = _env_path(TOOLS_ENV, "a tools.yaml with a real amcache_parser")
    hive = _copy_with_logs(_env_path(AMCACHE_HIVE_ENV, "an Amcache.hve with its logs beside it"), tmp_path / "evidence" / "amcache")
    if not transaction_logs(hive):
        pytest.skip(f"{hive.name} has no .LOG1 / .LOG2 beside it in the sample: nothing could leak")
    amcache_parser, dotnet = _tool_path(tools_yaml, "amcache_parser")
    dirty = is_dirty(hive)
    print(f"[amcache] sample dirty={dirty}")  # noqa: T201 -- the verdict below depends on it (see -rA)
    watcher = _InputWatcher(monkeypatch, *_tool_input_modules())

    bare = _run_context("amcache_dir", "amcache_file_entries", tmp_path / "out-bare", dotnet)
    if dirty:
        with pytest.raises(ValueError, match="E_INPUT_DIRTY_HIVE_NO_LOGS") as caught:
            AmcacheParserChildTableRunner().run(context=bare, tool_path=amcache_parser, artifact_path=hive)
        assert "register a directory artifact (amcache_dir) holding the hive and its .LOG1/.LOG2" in str(caught.value)
        assert watcher.listings == [], "a dirty bare hive reached AmcacheParser"
    else:
        # A clean hive needs no log, so the refusal cannot be shown with this sample. What can be shown is that the log beside
        # it is not handed over: the tool gets a directory holding the hive alone.
        print("[amcache] the sample is not dirty: the bare-file refusal was not exercised, only that the log is not handed over")  # noqa: T201
        AmcacheParserChildTableRunner().run(context=bare, tool_path=amcache_parser, artifact_path=hive)
        assert not [warning for warning in bare.warnings if "W_REGISTRY_DIRTY_HIVE_NO_LOGS" in warning], bare.warnings
        assert watcher.listings == [[hive.name]], f"AmcacheParser was handed more than the hive: {watcher.listings}"
        watcher.report("bare Amcache.hve")

    watcher.listings.clear()
    whole = _run_context("amcache_dir", "amcache_file_entries", tmp_path / "out-dir", dotnet)
    db = AmcacheParserChildTableRunner().run(context=whole, tool_path=amcache_parser, artifact_path=hive.parent)
    assert not [warning for warning in whole.warnings if "W_REGISTRY_DIRTY_HIVE_NO_LOGS" in warning], whole.warnings
    handed = [name for listing in watcher.listings for name in listing]
    assert any(name.lower().startswith(hive.name.lower()) and name.lower().endswith((".log1", ".log2")) for name in handed), (
        f"the directory run did not hand the logs over: {watcher.listings}"
    )
    rows = _amcache_rows(db)
    print(f"[amcache] directory run: {rows} records")  # noqa: T201
    assert rows > 0, "the directory run (logs handed over) produced no records"
