# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What every tool handler receives: the loaded configuration and the cases directory.

The server loads both config files once, at startup, and fails there rather than at the
first query when a setting is wrong (docs/design/11-entrypoints.md 11.4節「起動仕様」).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from atoami.config import McpConfig, RuntimeConfig, load_mcp_config, load_runtime_config, validate_category_tags
from atoami.core.operation_log import current_actor_username


@dataclass(frozen=True, slots=True)
class McpContext:
    cases_dir: Path
    mcp_config: McpConfig
    runtime_config: RuntimeConfig
    #: Who the access log records as the caller (docs/design/03-data-model.md ``ActorInfo``). The origin is
    #: fixed by how the server was started; the client name is the caller's own claim, filled in per call.
    actor_username: str = field(default_factory=current_actor_username)
    actor_origin: str = "mcp_stdio"
    actor_client: str | None = None
    #: The ``config.yaml`` the server loaded, so that the worker of an analysis it starts runs under the same one
    #: (docs/design/11-entrypoints.md 11.4節). ``None`` is the CLI's own default.
    config_path: Path | None = None
    #: The ``tools.yaml`` the server resolves external tools from (``query_registry_adhoc`` starts RECmd itself).
    #: ``None`` is the CLI's own default.
    tools_config_path: Path | None = None


def load_context(
    *,
    config_path: Path | str | None = None,
    mcp_config_path: Path | str | None = None,
    cases_dir: Path | str | None = None,
    tools_config_path: Path | str | None = None,
) -> McpContext:
    """Load both config files and run the startup validations (docs/design/05-configuration.md).

    V1 and V5 run inside :func:`load_runtime_config`; V3, V6 and V7 run inside
    :func:`load_mcp_config`. V2 compares the two files, so it runs here. V4 imports every
    Runner and is ``validate-config``'s alone (docs/design/11-entrypoints.md 11.4節).
    Any failure raises ``ValueError`` carrying its ``E_CONFIG_*`` code and nothing is served.
    """
    runtime_config = load_runtime_config(config_path)
    mcp_config = load_mcp_config(mcp_config_path)
    validate_category_tags(runtime_config, mcp_config)
    return McpContext(
        cases_dir=Path(cases_dir) if cases_dir is not None else mcp_config.mcp.cases_dir,
        mcp_config=mcp_config,
        runtime_config=runtime_config,
        config_path=Path(config_path) if config_path is not None else None,
        tools_config_path=Path(tools_config_path) if tools_config_path is not None else None,
    )
