# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What every launcher of a background operation shares: the operation ID and how the worker is detached."""

from __future__ import annotations

import subprocess
import sys
import uuid
from typing import Any

#: Detach the worker from the console it was launched in, so that acting on that
#: terminal no longer stops the operation (docs/design/07-job-scheduler.md
#: 「ワーカーの生存境界」).  Windows routes console control events by console
#: attachment rather than by parent-child relationship, and attachment outlives the
#: launcher, so a worker that inherits the console is still stopped by Ctrl+C,
#: Ctrl+Break and by closing the window long after the launcher has exited.
#: CREATE_NO_WINDOW gives the worker a console of its own and shows no window for it;
#: docs/adr/0016-detach-background-worker-from-console.md records why the more obvious
#: DETACHED_PROCESS is not used.
DETACHED_SPAWN_KWARGS: dict[str, Any] = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}  # type: ignore[attr-defined,unused-ignore]


def new_operation_id() -> str:
    return uuid.uuid4().hex
