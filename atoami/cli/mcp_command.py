# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``mcp-serve``: start the MCP server on stdio or Streamable HTTP (docs/design/11-entrypoints.md 11.4節).

This module only chooses the transport and wires the CLI's options into the server's context; the server itself is
:func:`atoami.mcp.server.build_server`. Everything a client may do over the wire is decided there, so the
two transports expose exactly the same tools.

Two rules of the transports are kept here and nowhere else:

* On stdio the process's stdout *is* the protocol, so nothing in this module (or in what it starts) may write to it:
  diagnostics go to stderr, and the server is the only thing that ever prints to stdout.
* On HTTP the Host and Origin allowlists are always passed to the SDK's DNS-rebinding protection. There is no
  switch that turns the check off, and a ``--host`` that is not loopback is refused by the same validation the
  configuration file goes through, so overriding a setting from the command line cannot get around it.
"""

from __future__ import annotations

import signal
import sys
import threading
from dataclasses import replace
from typing import TYPE_CHECKING

import anyio
import uvicorn
from mcp.server.stdio import stdio_server
from mcp.server.transport_security import TransportSecuritySettings

from atoami.config import McpConfig, McpHttpConfig, validate_http_bind
from atoami.core.operation_log import ACTOR_ORIGIN_MCP_HTTP, ACTOR_ORIGIN_MCP_STDIO
from atoami.core.server_log import configure_logging
from atoami.mcp.context import McpContext, load_context
from atoami.mcp.server import build_server

if TYPE_CHECKING:
    import argparse

#: Where a Streamable HTTP client finds the server; the SDK's own default.
HTTP_PATH = "/mcp"

_MAX_PORT = 65535


def _invalid(message: str) -> ValueError:
    return ValueError(f"E_INPUT_INVALID_ARGUMENT: {message}")


def _bracketed(host: str) -> str:
    """The host as it appears in a URL or a Host header: an IPv6 literal is bracketed."""
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def http_settings(mcp_config: McpConfig, *, host: str | None, port: int | None) -> McpHttpConfig:
    """The HTTP settings after the command line's ``--host`` / ``--port``, validated like the configuration file.

    What the server listens on is added to the Host and Origin allowlists whatever the configuration says: the
    server's own address and ``localhost`` on the port it actually bound. Without that, ``--port 9000`` would leave
    a correctly started server refusing every request of its own clients, whose allowlist names the configured port.
    This does not widen the allowlists in any way an attacker can use. A DNS-rebinding page carries the attacker's
    domain in ``Host`` and ``Origin``, and neither entry names it; entries the configuration lists are never removed.
    The result goes through the same V6 validation as a configuration file, so a ``--host`` that is not loopback is
    refused here exactly as it is there.
    """
    http = mcp_config.mcp.http
    host_value = http.host if host is None else host
    port_value = http.port if port is None else port
    if not 1 <= port_value <= _MAX_PORT:
        message = f"--port must be between 1 and {_MAX_PORT}"
        raise _invalid(message)
    names = [_bracketed(host_value), "localhost"]
    updated = http.model_copy(
        update={
            "host": host_value,
            "port": port_value,
            "allowed_hosts": list(dict.fromkeys([*http.allowed_hosts, *(f"{name}:{port_value}" for name in names)])),
            "allowed_origins": list(dict.fromkeys([*http.allowed_origins, *(f"http://{name}:{port_value}" for name in names)])),
        }
    )
    candidate = mcp_config.model_copy(update={"mcp": mcp_config.mcp.model_copy(update={"http": updated})})
    validate_http_bind(candidate)
    return updated


def _configure_logging() -> None:
    """Diagnostics go to stderr, as on stdio stdout belongs to the protocol, and to this process's log file (ADR-0214)."""
    configure_logging()


async def _serve_stdio(context: McpContext) -> None:
    server = build_server(context)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def _run_until_signalled(config: uvicorn.Config) -> int:
    """Run uvicorn until it ends or SIGINT / SIGTERM asks it to stop; the exit status of the command.

    uvicorn installs its own handlers when it runs on the main thread, stops cleanly, and then raises the same signal
    again, which ends the process by that signal (status 143 for SIGTERM). An operator stopping the server is not a
    failure, so the server runs on a thread -- where uvicorn leaves signals alone -- and this thread takes the signals and
    asks it to stop through its public ``should_exit`` flag. A second signal while it is stopping forces it, as it does
    in uvicorn. Only public uvicorn API is used, so a uvicorn release cannot take this away.
    """
    server = uvicorn.Server(config)
    failure: list[BaseException] = []

    def serve() -> None:
        # uvicorn reports a start-up failure (the port is taken) by exiting; on a thread that would be lost.
        try:
            server.run()
        except BaseException as exc:  # noqa: BLE001 -- handed to the main thread, which decides what it means
            failure.append(exc)

    def stop(_signal: int, _frame: object) -> None:
        if server.should_exit:
            server.force_exit = True
        server.should_exit = True

    handled = [signal.SIGINT, signal.SIGTERM]
    previous = {number: signal.signal(number, stop) for number in handled}
    thread = threading.Thread(target=serve, name="mcp-http", daemon=True)
    thread.start()
    try:
        # A timeout keeps this thread waking up, so a signal is handled promptly on every platform.
        while thread.is_alive():
            thread.join(timeout=0.5)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    if not failure:
        return 0
    exit_request = failure[0]
    if isinstance(exit_request, SystemExit):
        return exit_request.code if isinstance(exit_request.code, int) else 1
    raise exit_request


def _serve_http(context: McpContext, http: McpHttpConfig) -> int:
    server = build_server(context)
    app = server.streamable_http_app(
        streamable_http_path=HTTP_PATH,
        host=http.host,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=list(http.allowed_hosts),
            allowed_origins=list(http.allowed_origins),
        ),
    )
    # The access log would print to stdout, and a request line is not what an operator of a local server needs.
    config = uvicorn.Config(app, host=http.host, port=http.port, log_level="warning", access_log=False)
    print(f"mcp-serve: Streamable HTTP on http://{_bracketed(http.host)}:{http.port}{HTTP_PATH}", file=sys.stderr, flush=True)
    return _run_until_signalled(config)


def mcp_serve(args: argparse.Namespace) -> int:
    """Handle 'atoami mcp-serve'. Any configuration failure ends the command before the server starts."""
    context = load_context(
        config_path=args.config,
        mcp_config_path=args.mcp_config,
        cases_dir=args.cases_dir,
        tools_config_path=args.tools_config,
    )
    transport = args.transport or context.mcp_config.mcp.transport
    if transport == "stdio" and (args.host is not None or args.port is not None):
        message = "--host and --port apply only to --transport http"
        raise _invalid(message)
    _configure_logging()
    try:
        if transport == "stdio":
            anyio.run(_serve_stdio, replace(context, actor_origin=ACTOR_ORIGIN_MCP_STDIO))
        else:
            http = http_settings(context.mcp_config, host=args.host, port=args.port)
            return _serve_http(replace(context, actor_origin=ACTOR_ORIGIN_MCP_HTTP), http)
    except KeyboardInterrupt:
        return 0
    return 0
