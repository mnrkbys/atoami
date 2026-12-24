# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``mcp-serve`` (docs/design/11-entrypoints.md 11.4節, docs/design/14-quality-and-ops.md 14.8 HTTPS-001 to 007, MCPT-001, MCPT-004).

The command's rules are tested in-process with the serving functions replaced, and the transports are then run for real as a
child process and spoken to by the SDK's own client: what a client sees is what is being promised.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio
import httpx2
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from atoami.cli import main, mcp_command
from atoami.cli._parser import _build_parser
from atoami.cli.mcp_command import http_settings
from atoami.config import load_mcp_config
from atoami.mcp.server import TOOLS
from atoami.mcp.tools import TOOL_ORDER
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, access_entries, evidence_case
from tests.mcp_harness import CONFIG_PATH, MCP_CONFIG_PATH, REPO_ROOT

if TYPE_CHECKING:
    from collections.abc import Iterator

CATALOG = (REPO_ROOT / "docs" / "mcp" / "07-tool-catalog.md").read_text(encoding="utf-8")
ENTRYPOINTS = (REPO_ROOT / "docs" / "design" / "11-entrypoints.md").read_text(encoding="utf-8")


def _argv(*extra: str, cases: Path | None = None) -> list[str]:
    argv = [
        "mcp-serve",
        "--config",
        str(CONFIG_PATH),
        "--mcp-config",
        str(MCP_CONFIG_PATH),
        "--tools-config",
        str(REPO_ROOT / "config" / "tools.yaml"),
        *extra,
    ]
    return [*argv, "--cases-dir", str(cases)] if cases is not None else argv


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """Replace the two servers with recorders: what would have been started, and with what."""
    started: list[tuple[str, Any]] = []
    monkeypatch.setattr(mcp_command.anyio, "run", lambda _function, context: started.append(("stdio", context)))
    monkeypatch.setattr(mcp_command, "_serve_http", lambda context, http: started.append(("http", (context, http))) or 0)
    return started


# --- the tool list is the catalog ---------------------------------------------------------------------------------------


def _catalog_tools() -> list[str]:
    section = CATALOG.split("## ツール一覧")[1].split("計28ツール")[0]
    return re.findall(r"^\| `([a-z_]+)` ", section, re.MULTILINE)


def test_the_tools_the_server_lists_are_exactly_the_catalogs_twenty_eight() -> None:
    """MCPT-001, now that every tool exists."""
    assert len(_catalog_tools()) == 28
    assert [spec.name for spec in TOOLS] == _catalog_tools() == list(TOOL_ORDER)


def test_no_tool_stands_for_a_cli_operation_that_needs_confirmation() -> None:
    """MCPT-004: what 11.4節's table marks 非公開 has no tool, and what it marks 公開 has one."""
    table = ENTRYPOINTS.split("### 公開する操作の範囲")[1].split("`--confirm`は不可逆")[0]
    names = {spec.name for spec in TOOLS}
    hidden_words: set[str] = set()
    for row in re.findall(r"^\|(.+)\|(.+)\|(.+)\|$", table, re.MULTILINE):
        cli, tool, exposure = (cell.strip() for cell in row)
        if cli == "CLIサブコマンド":
            continue  # the header
        if exposure == "公開":
            # The tool is the first name in the cell; what follows it in parentheses is an argument value.
            first = re.match(r"`([a-z_]+)`", tool)
            assert first is not None, row
            assert first.group(1) in names, row
        elif exposure == "非公開":
            hidden_words |= {word.replace("-", "_") for word in re.findall(r"`([a-z][a-z\-*]+)", cli) if not word.startswith("-")}
    assert {"prune_extracted", "replace_artifact", "create_case", "add_host", "add_artifact"} <= hidden_words
    for word in hidden_words:
        stem = word.rstrip("_*").removesuffix("_")
        assert not any(name == stem or name.startswith(f"{stem}_") for name in names), word
    assert not [name for name in names if name.startswith(("delete_", "prune_", "replace_", "create_", "add_"))]


def test_the_parser_knows_the_command_and_its_options() -> None:
    namespace = _build_parser().parse_args(["mcp-serve"])
    assert (namespace.transport, namespace.host, namespace.port, namespace.cases_dir) == (None, None, None, None)
    assert namespace.config.as_posix() == "config/config.yaml"
    assert namespace.mcp_config.as_posix() == "config/mcp.yaml"
    assert namespace.tools_config.as_posix() == "config/tools.yaml"


# --- starting: what is refused, and what the server is given ---------------------------------------------------------------


def test_stdio_is_the_default_and_the_context_carries_the_configs_and_the_origin(served: list[tuple[str, Any]], tmp_path: Path) -> None:
    assert main(_argv(cases=tmp_path)) == 0
    [(transport, context)] = served
    assert transport == "stdio"
    assert (context.actor_origin, context.cases_dir) == ("mcp_stdio", tmp_path)
    assert (context.config_path, context.tools_config_path) == (CONFIG_PATH, REPO_ROOT / "config" / "tools.yaml")


def test_the_transport_option_overrides_the_configured_one_and_http_is_attributed_to_http(served: list[tuple[str, Any]], tmp_path: Path) -> None:
    assert main(_argv("--transport", "http", "--port", "9123", cases=tmp_path)) == 0
    [(transport, (context, http))] = served
    assert (transport, context.actor_origin, http.port) == ("http", "mcp_http", 9123)


def test_a_host_or_port_without_http_is_refused(served: list[tuple[str, Any]], capsys: pytest.CaptureFixture[str]) -> None:
    for extra in (["--host", "127.0.0.1"], ["--port", "9000"], ["--transport", "stdio", "--port", "9000"]):
        assert main(_argv(*extra)) == 1
        assert "E_INPUT_INVALID_ARGUMENT" in capsys.readouterr().err
    assert served == []


def test_a_bad_configuration_ends_the_command_before_any_server_starts(
    served: list[tuple[str, Any]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "mcp.yaml"
    bad.write_text("mcp:\n  transport: carrier-pigeon\n", encoding="utf-8")
    assert main(["mcp-serve", "--config", str(CONFIG_PATH), "--mcp-config", str(bad)]) == 1
    assert "E_CONFIG_MCP_INVALID" in capsys.readouterr().err
    assert main(["mcp-serve", "--config", str(tmp_path / "missing.yaml"), "--mcp-config", str(MCP_CONFIG_PATH)]) == 1
    assert served == []


def test_a_category_vocabulary_that_disagrees_is_refused_at_start_up(
    served: list[tuple[str, Any]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """V2: the one check that reads both files runs here, as the chapter says."""
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG_PATH.read_text(encoding="utf-8").replace("category: ", "category: nonsense_", 1), encoding="utf-8")
    assert main(["mcp-serve", "--config", str(config), "--mcp-config", str(MCP_CONFIG_PATH)]) == 1
    assert "E_CONFIG" in capsys.readouterr().err
    assert served == []


# --- HTTPS-001, 002: the bind is loopback however it is set ---------------------------------------------------------------


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "example.com", ""])  # noqa: S104 -- the refused wildcards among them
def test_a_host_that_is_not_loopback_is_refused_and_nothing_starts(
    served: list[tuple[str, Any]], host: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """HTTPS-001."""
    assert main(_argv("--transport", "http", "--host", host)) == 1
    assert "E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN" in capsys.readouterr().err
    assert served == []


def test_the_command_line_cannot_get_around_what_the_configuration_checks(
    served: list[tuple[str, Any]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """HTTPS-002: the configuration says loopback, the option says otherwise; and the reverse is refused at load."""
    assert main(_argv("--transport", "http", "--host", "0.0.0.0")) == 1  # noqa: S104 -- the refusal is what is tested
    assert "E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN" in capsys.readouterr().err
    remote = tmp_path / "mcp.yaml"
    remote.write_text(MCP_CONFIG_PATH.read_text(encoding="utf-8").replace("host: 127.0.0.1", "host: 0.0.0.0", 1), encoding="utf-8")  # noqa: S104 -- refused
    assert main(["mcp-serve", "--config", str(CONFIG_PATH), "--mcp-config", str(remote), "--transport", "http", "--host", "127.0.0.1"]) == 1
    assert "E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN" in capsys.readouterr().err
    assert served == []


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_a_loopback_host_is_accepted(served: list[tuple[str, Any]], host: str) -> None:
    assert main(_argv("--transport", "http", "--host", host)) == 0
    assert served[0][0] == "http"


def test_a_port_outside_the_range_is_refused(served: list[tuple[str, Any]], capsys: pytest.CaptureFixture[str]) -> None:
    for port in ("0", "65536", "-1"):
        assert main(_argv("--transport", "http", "--port", port)) == 1
        assert "E_INPUT_INVALID_ARGUMENT" in capsys.readouterr().err
    assert served == []


def test_the_servers_own_address_is_always_allowed_and_the_operators_entries_are_kept() -> None:
    config = load_mcp_config(MCP_CONFIG_PATH)
    http = http_settings(config, host=None, port=9000)
    assert http.port == 9000
    assert {"127.0.0.1:8765", "localhost:8765", "127.0.0.1:9000", "localhost:9000"} <= set(http.allowed_hosts)
    assert {"http://127.0.0.1:8765", "http://localhost:8765", "http://127.0.0.1:9000", "http://localhost:9000"} <= set(http.allowed_origins)
    assert len(http.allowed_hosts) == len(set(http.allowed_hosts))
    unchanged = http_settings(config, host=None, port=None)
    assert (unchanged.allowed_hosts, unchanged.allowed_origins) == (config.mcp.http.allowed_hosts, config.mcp.http.allowed_origins)
    ipv6 = http_settings(config, host="::1", port=9000)
    assert "[::1]:9000" in ipv6.allowed_hosts
    assert "http://[::1]:9000" in ipv6.allowed_origins


def test_an_override_does_not_change_the_loaded_configuration() -> None:
    config = load_mcp_config(MCP_CONFIG_PATH)
    before = config.mcp.http.model_dump()
    http_settings(config, host=None, port=9000)
    assert config.mcp.http.model_dump() == before


# --- HTTPS-007: the protection cannot be switched off ---------------------------------------------------------------------


def test_the_http_server_is_always_given_both_allowlists_with_the_protection_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, Any] = {}

    class RecordingServer:
        def __init__(self, config: Any) -> None:  # noqa: ANN401 -- uvicorn's Config
            captured["config"] = config

        def run(self) -> None:
            return None

    real = mcp_command.build_server

    def spying_build_server(context: Any) -> Any:  # noqa: ANN401 -- an McpContext
        server = real(context)
        original = server.streamable_http_app

        def streamable_http_app(**kwargs: Any) -> Any:  # noqa: ANN401 -- the SDK's keyword arguments
            captured["security"] = kwargs["transport_security"]
            return original(**kwargs)

        server.streamable_http_app = streamable_http_app
        return server

    monkeypatch.setattr(mcp_command.uvicorn, "Server", RecordingServer)
    monkeypatch.setattr(mcp_command, "build_server", spying_build_server)
    assert main(_argv("--transport", "http", "--port", "9124", cases=tmp_path)) == 0
    security = captured["security"]
    assert security.enable_dns_rebinding_protection is True
    assert "127.0.0.1:9124" in security.allowed_hosts
    assert "http://127.0.0.1:9124" in security.allowed_origins
    assert (captured["config"].host, captured["config"].port) == ("127.0.0.1", 9124)


# --- running it for real ----------------------------------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _spawn(*extra: str, cases: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(  # noqa: S603 -- argv list, the interpreter running the tests
        [sys.executable, "-m", "atoami.cli", *_argv(*extra, cases=cases)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=REPO_ROOT,
    )


def test_stdio_serves_the_twenty_one_tools_and_writes_nothing_else_to_stdout(tmp_path: Path) -> None:
    """The process's stdout is the protocol: every line of it is JSON-RPC, from start to exit."""
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "smoke", "version": "0"}},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    process = _spawn(cases=tmp_path)
    watchdog = threading.Timer(60, process.kill)
    watchdog.start()
    try:
        assert process.stdin is not None
        assert process.stdout is not None
        process.stdin.write("".join(json.dumps(request) + "\n" for request in requests).encode())
        process.stdin.flush()
        # A client keeps its end open until it has what it asked for; then it closes it, and the server is to end.
        lines: list[bytes] = []
        while True:
            line = process.stdout.readline()
            if not line:
                break
            lines.append(line)
            if json.loads(line).get("id") == 2:
                break
        process.stdin.close()
        lines.extend(process.stdout.read().splitlines(keepends=True))
        assert process.wait(timeout=30) == 0, process.stderr.read().decode()  # type: ignore[union-attr]
    finally:
        watchdog.cancel()
        if process.poll() is None:
            process.kill()
    messages = [json.loads(line) for line in lines if line.strip()]
    assert messages
    assert all(message.get("jsonrpc") == "2.0" for message in messages)
    listed = next(message for message in messages if message.get("id") == 2)
    assert [tool["name"] for tool in listed["result"]["tools"]] == list(TOOL_ORDER)
    assert next(message for message in messages if message.get("id") == 1)["result"]["serverInfo"]["name"] == "atoami"


def test_the_sdk_client_talks_to_a_stdio_server_and_the_call_is_recorded_as_stdio(tmp_path: Path) -> None:
    context, case_dir, _ = evidence_case(tmp_path, {"a.txt": "x"})
    params = StdioServerParameters(command=sys.executable, args=["-m", "atoami.cli", *_argv(cases=tmp_path / "cases")], cwd=str(REPO_ROOT))

    async def scenario() -> list[str]:
        async with Client(params) as client:
            names = [tool.name for tool in (await client.list_tools()).tools]
            result = await client.call_tool("list_evidence_files", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "file_collection-001"})
            assert not result.is_error
            return names

    assert anyio.run(scenario) == list(TOOL_ORDER)
    assert access_entries(case_dir)[-1]["actor_origin"] == "mcp_stdio"
    assert context is not None


@pytest.fixture
def http_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[subprocess.Popen[bytes], int, Path]]:
    # A proxy configured in the environment would answer for the loopback address; the clients here talk to it directly.
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "127.0.0.1,localhost,::1")
    port = _free_port()
    cases = tmp_path / "cases"
    cases.mkdir()
    process = _spawn("--transport", "http", "--port", str(port), cases=cases)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            pytest.fail(f"mcp-serve exited early: {process.stderr.read().decode()}")  # type: ignore[union-attr]
        with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), timeout=0.5):
            break
        time.sleep(0.2)
    else:
        process.kill()
        pytest.fail("mcp-serve did not start listening")
    yield process, port, cases
    if process.poll() is None:
        process.send_signal(signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=20)
    if process.poll() is None:
        process.kill()


def _post(port: int, headers: dict[str, str]) -> httpx2.Response:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    return httpx2.post(f"http://127.0.0.1:{port}/mcp", json=body, headers={"Accept": "application/json, text/event-stream", **headers}, timeout=10)


def test_http_serves_the_twenty_one_tools_to_the_sdk_client(http_server: tuple[subprocess.Popen[bytes], int, Path]) -> None:
    _, port, _ = http_server

    async def scenario() -> list[str]:
        async with Client(f"http://127.0.0.1:{port}/mcp") as client:
            return [tool.name for tool in (await client.list_tools()).tools]

    assert anyio.run(scenario) == list(TOOL_ORDER)


def test_a_request_with_a_host_that_is_not_allowed_is_refused(http_server: tuple[subprocess.Popen[bytes], int, Path]) -> None:
    """HTTPS-005, and HTTPS-006: without an Origin it is the Host check alone that decides."""
    _, port, _ = http_server
    assert _post(port, {"Host": "evil.example"}).status_code in {400, 403, 421}
    assert _post(port, {"Host": f"evil.example:{port}"}).status_code in {400, 403, 421}
    assert _post(port, {}).status_code not in {403, 421}


def test_a_request_from_an_origin_that_is_not_allowed_is_refused(http_server: tuple[subprocess.Popen[bytes], int, Path]) -> None:
    """HTTPS-004."""
    _, port, _ = http_server
    assert _post(port, {"Origin": "http://evil.example"}).status_code in {400, 403}
    assert _post(port, {"Origin": f"http://evil.example:{port}"}).status_code in {400, 403}
    assert _post(port, {"Origin": f"http://127.0.0.1:{port}"}).status_code not in {403, 421}


@pytest.mark.skipif(not Path("/proc/net/tcp").exists(), reason="reads the kernel's socket table")
def test_the_http_server_listens_on_loopback_only(http_server: tuple[subprocess.Popen[bytes], int, Path]) -> None:
    """HTTPS-003: every listening socket on the port is a loopback one."""
    _, port, _ = http_server
    listening = []
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        path = Path(table)
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines()[1:]:
            fields = line.split()
            address, state = fields[1], fields[3]
            host_hex, port_hex = address.rsplit(":", 1)
            if state == "0A" and int(port_hex, 16) == port:
                listening.append(host_hex)
    assert listening
    assert all(host in {"0100007F", "00000000000000000000000001000000"} for host in listening), listening


def test_a_call_over_http_is_recorded_as_http_and_the_server_stops_on_a_signal(
    http_server: tuple[subprocess.Popen[bytes], int, Path], tmp_path: Path
) -> None:
    process, port, cases = http_server
    evidence = tmp_path / "evidence"
    from tests.mcp_evidence_harness import artifact_entry, write_files  # noqa: PLC0415
    from tests.mcp_harness import write_case  # noqa: PLC0415

    root = write_files(evidence, {"a.txt": "x"})
    case_dir = write_case(
        cases,
        CASE_ID,
        hosts=[
            {"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry("file_collection-001", "file_collection", root)]}
        ],
    )

    async def scenario() -> None:
        async with Client(f"http://127.0.0.1:{port}/mcp") as client:
            result = await client.call_tool("list_evidence_files", {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": "file_collection-001"})
            assert not result.is_error

    anyio.run(scenario)
    assert access_entries(case_dir)[-1]["actor_origin"] == "mcp_http"
    process.send_signal(signal.SIGTERM)
    stopped = process.wait(timeout=20)
    assert os.name == "nt" or stopped == 0  # Windows ends the process there instead of signalling it


def test_a_port_override_alone_still_serves_the_correctly_started_servers_own_clients(http_server: tuple[subprocess.Popen[bytes], int, Path]) -> None:
    """The fixture started on a port the configuration does not name: it is reachable by its own address."""
    _, port, _ = http_server
    assert port != 8765
    assert _post(port, {"Host": f"127.0.0.1:{port}"}).status_code not in {403, 421}
    assert _post(port, {"Host": f"localhost:{port}"}).status_code not in {403, 421}
    assert load_mcp_config(MCP_CONFIG_PATH).mcp.http.port == 8765


# --- stopping ------------------------------------------------------------------------------------------------------------


class _MinimalServer:
    """What the command may rely on of uvicorn's server: ``run``, ``should_exit`` and ``force_exit``, nothing more."""

    instances: list[_MinimalServer] = []  # noqa: RUF012 -- a test double's registry

    def __init__(self, _config: object) -> None:
        self.should_exit = False
        self.force_exit = False
        self.ran = threading.Event()
        _MinimalServer.instances.append(self)

    def run(self) -> None:
        self.ran.set()
        while not self.should_exit:
            time.sleep(0.01)


def test_a_signal_stops_the_server_through_its_public_flag_and_the_command_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only ``run`` / ``should_exit`` / ``force_exit`` are used, so a uvicorn release that reshapes its internals cannot break the stop."""
    _MinimalServer.instances.clear()
    monkeypatch.setattr(mcp_command.uvicorn, "Server", _MinimalServer)
    threading.Timer(0.3, lambda: signal.raise_signal(signal.SIGTERM)).start()
    assert mcp_command._run_until_signalled(object()) == 0  # type: ignore[arg-type]
    assert _MinimalServer.instances[0].should_exit is True
    assert _MinimalServer.instances[0].force_exit is False


def test_a_second_signal_while_stopping_forces_the_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    class Stubborn(_MinimalServer):
        def run(self) -> None:
            self.ran.set()
            while not self.force_exit:
                time.sleep(0.01)

    _MinimalServer.instances.clear()
    monkeypatch.setattr(mcp_command.uvicorn, "Server", Stubborn)
    threading.Timer(0.3, lambda: signal.raise_signal(signal.SIGTERM)).start()
    threading.Timer(0.8, lambda: signal.raise_signal(signal.SIGTERM)).start()
    assert mcp_command._run_until_signalled(object()) == 0  # type: ignore[arg-type]
    assert Stubborn.instances[0].force_exit is True


def test_the_signal_handlers_are_the_ones_the_process_had_before(monkeypatch: pytest.MonkeyPatch) -> None:
    before = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
    monkeypatch.setattr(mcp_command.uvicorn, "Server", _MinimalServer)
    threading.Timer(0.2, lambda: signal.raise_signal(signal.SIGTERM)).start()
    mcp_command._run_until_signalled(object())  # type: ignore[arg-type]
    assert {number: signal.getsignal(number) for number in before} == before


def test_a_server_that_cannot_start_ends_the_command_with_its_status_not_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """uvicorn exits (status 1) when it cannot bind; on its thread that must not turn into a successful return."""

    class CannotBind(_MinimalServer):
        def run(self) -> None:
            raise SystemExit(1)

    monkeypatch.setattr(mcp_command.uvicorn, "Server", CannotBind)
    assert mcp_command._run_until_signalled(object()) == 1  # type: ignore[arg-type]


def test_an_error_on_the_servers_thread_reaches_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken(_MinimalServer):
        def run(self) -> None:
            message = "boom"
            raise RuntimeError(message)

    monkeypatch.setattr(mcp_command.uvicorn, "Server", Broken)
    with pytest.raises(RuntimeError, match="boom"):
        mcp_command._run_until_signalled(object())  # type: ignore[arg-type]


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot send SIGINT to one process")
def test_sigint_also_stops_a_real_server_cleanly(http_server: tuple[subprocess.Popen[bytes], int, Path]) -> None:
    process, _, _ = http_server
    process.send_signal(signal.SIGINT)
    assert process.wait(timeout=20) == 0


def test_a_real_server_whose_port_is_taken_fails_and_says_so(tmp_path: Path) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        process = _spawn("--transport", "http", "--port", str(port), cases=tmp_path)
        _, stderr = process.communicate(timeout=60)
    assert process.returncode != 0
    assert str(port) in stderr.decode(errors="replace") or "address" in stderr.decode(errors="replace").lower()


def test_the_query_registry_adhoc_description_is_the_catalogs() -> None:
    """G7F-002: the description the server sends is the blockquote of 07-tool-catalog.md, and says what search_key matches."""
    section = CATALOG.split("### `query_registry_adhoc`")[1].strip().split("\n\n")[0]
    catalog_text = "\n".join(line.removeprefix("> ") for line in section.strip().splitlines())
    spec = next(spec for spec in TOOLS if spec.name == "query_registry_adhoc")

    assert spec.description == catalog_text
    assert "`search_key` はキーの名前" in spec.description
