# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Persistent control messages for long-running case operations.

Cancellation must reach the same check points whether the operation runs in the
foreground or in a background worker (docs/design/07-job-scheduler.md
「検出経路」).  The running operation's identity is therefore bound once at the
start of the command and read back through this module from every check point,
including the Runner subprocesses a pool spawns.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from atoami.atomic_io import utc_now_z

#: One request file per operation. The two halves bracket the operation ID, which is
#: what makes the request self-addressing (see :func:`cancel_request_path`).
CANCEL_REQUEST_PREFIX = "cancel."
CANCEL_REQUEST_SUFFIX = ".request.json"
OPERATIONS_DIRNAME = ".operations"

#: The operation ID becomes a path component, so it is held to what a file name can
#: carry without meaning something else. Generated IDs are uuid4 hex; the pattern also
#: admits the readable IDs a caller may supply.
_SAFE_OPERATION_ID = re.compile(r"\A[A-Za-z0-9._-]{1,128}\Z")

#: The binding travels through the environment because Runner tasks execute in
#: pool subprocesses, which inherit it but not this module's state.
_ENV_CASE_DIR = "ATOAMI_CASE_DIR"
_ENV_OPERATION_ID = "ATOAMI_OPERATION_ID"

#: Floor on how often the hot check points re-read the request file. Kept far
#: below the tool termination grace so it never dominates cancellation latency.
_POLL_INTERVAL_SECONDS = 0.2


class _CancelPollCache:
    """Rate limiter for the hot check points.

    A cancellation is permanent for the operation that observed it, so a positive
    result is never re-read; only the negative answer expires.
    """

    def __init__(self) -> None:
        self.checked_at: float | None = None
        self.canceled: bool = False

    def reset(self) -> None:
        self.checked_at = None
        self.canceled = False

    def is_fresh(self, now: float) -> bool:
        return self.checked_at is not None and now - self.checked_at < _POLL_INTERVAL_SECONDS


_poll_cache = _CancelPollCache()


def cancel_request_path(case_dir: Path, operation_id: str) -> Path:
    """Return the cancellation request path addressed to one operation.

    One file per operation rather than one shared file that names its target, because
    the addressing is then the path itself. Creating, reading and withdrawing a request
    each become a single filesystem operation scoped to one operation, with no read of
    a shared file followed by a decision about whose it is -- and no window between the
    two in which the file can be replaced by another operation's request.

    It also removes the coupling that made a stopped operation's leftovers everyone
    else's problem: such a request cannot fail the next operation's ``O_EXCL`` create,
    because that create is on a different path, and cannot be mistaken for the next
    operation's own request, because the reader asks for its own path
    (docs/design/07-job-scheduler.md「検出経路」).
    """
    if not is_safe_operation_id(operation_id):
        msg = f"operation_id is not usable as a file name: {operation_id!r}"
        raise ValueError(msg)
    return case_dir / f"{CANCEL_REQUEST_PREFIX}{operation_id}{CANCEL_REQUEST_SUFFIX}"


def is_safe_operation_id(operation_id: str) -> bool:
    """Return whether ``operation_id`` can address a request file.

    Published so a caller holding an operation ID it did not generate -- ``cancel``,
    which reads one out of the run lock -- can ask before it commits to a path. The
    answer decides between a reported state conflict and the bare ``ValueError``
    :func:`cancel_request_path` raises, and both sides ask the same pattern so the
    boundary check cannot drift from what the path builder accepts.
    """
    return bool(_SAFE_OPERATION_ID.match(operation_id))


def operation_log_dir(case_dir: Path, operation_id: str) -> Path:
    """Return the private stdout/stderr directory for one background operation."""
    return case_dir / OPERATIONS_DIRNAME / operation_id


def bind_current_operation(*, case_dir: Path, operation_id: str) -> None:
    """Publish the running operation so every check point resolves the same identity.

    Called by foreground runs and background workers alike: making the binding
    conditional on ``--background`` would leave a foreground run accepting a
    cancellation that its external tools never observe.
    """
    os.environ[_ENV_CASE_DIR] = str(case_dir)
    os.environ[_ENV_OPERATION_ID] = operation_id
    _poll_cache.reset()


def current_operation_id() -> str | None:
    """The ID of the operation this process is bound to, or None when nothing is bound (a unit-tested Runner, an ad-hoc tool invocation)."""
    return os.environ.get(_ENV_OPERATION_ID) or None


def current_operation_canceled() -> bool:
    """Return whether the bound operation was canceled, re-reading at most every poll interval.

    False when nothing is bound, which is how a unit-tested Runner or an ad-hoc
    tool invocation stays free of the cancellation machinery.
    """
    case_dir = os.environ.get(_ENV_CASE_DIR)
    operation_id = os.environ.get(_ENV_OPERATION_ID)
    if not case_dir or not operation_id:
        # Checked before the cache: an unbound process reports nothing canceled even
        # if it observed a cancellation while it was bound to an earlier operation.
        return False
    if _poll_cache.canceled:
        return True
    now = time.monotonic()
    if _poll_cache.is_fresh(now):
        return False
    _poll_cache.checked_at = now
    _poll_cache.canceled = is_cancel_requested(case_dir=Path(case_dir), operation_id=operation_id)
    return _poll_cache.canceled


E_CANCELED_BY_USER = "E_CANCELED_BY_USER"


class OperationCanceledError(RuntimeError):
    """The bound operation was canceled; the message starts with ``E_CANCELED_BY_USER`` (see :func:`raise_if_canceled`).

    A class of its own so that a caller holding a half-written result can remove it and raise this again.
    """


def raise_if_canceled(doing: str) -> None:
    """Stop the calling work with ``E_CANCELED_BY_USER`` when the bound operation was canceled.

    The check point of the in-house runners, which wait for no external tool (docs/design/08「内製Runnerのキャンセル検出」,
    ADR-0163). The worker turns the ``E_CANCELED_`` prefix into a ``canceled`` task. Call it at the head of a unit of
    work and never inside a handler that turns a failure of one item into a warning and goes on, which would swallow it.
    """
    if current_operation_canceled():
        msg = f"{E_CANCELED_BY_USER}: cancellation requested while {doing}"
        raise OperationCanceledError(msg)


def request_cancel(*, case_dir: Path, operation_id: str, actor_username: str) -> bool:
    """Atomically request cancellation; False means this operation was already asked.

    False can only mean that now. The create is exclusive on this operation's own path,
    so no other operation's request -- running, finished or abandoned -- can take it.
    """
    path = cancel_request_path(case_dir, operation_id)
    payload = {
        "operation_id": operation_id,
        "actor_username": actor_username,
        "requested_at": utc_now_z(),
    }
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8") + b"\n")
    return True


def is_cancel_requested(*, case_dir: Path, operation_id: str) -> bool:
    """Return whether this operation has been asked to stop.

    The presence of the operation's own request file is the whole answer; the payload
    records who asked and when, for the operation log, and is not consulted here. A
    request whose writer died between the create and the write is therefore still a
    request -- the operator asked, and stopping is the safe reading of a file that
    exists at all.
    """
    return cancel_request_path(case_dir, operation_id).exists()


def clear_cancel_request(case_dir: Path, operation_id: str) -> None:
    """Withdraw one operation's request; a no-op when it has none.

    Withdrawing is part of ending an operation: a request that outlives the operation
    it names is addressed to nobody. The scope is the path, so this cannot reach a
    request meant for another operation -- including a successor that started while
    this one was being cleaned up.
    """
    cancel_request_path(case_dir, operation_id).unlink(missing_ok=True)
    _poll_cache.reset()
