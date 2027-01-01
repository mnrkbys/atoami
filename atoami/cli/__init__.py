# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""AtoAmi CLI - split into modular command files.

This package provides ``main()`` so that existing tests importing
``from atoami.cli import main`` continue to work without changes.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from atoami.cli._common import _extract_error_code, format_error_text, with_full_disk_code
from atoami.cli._parser import _build_parser
from atoami.cli.adhoc_job_commands import delete_adhoc_job
from atoami.cli.artifact_commands import add_artifact, delete_artifact, replace_artifact
from atoami.cli.background import abort_reservation
from atoami.cli.case_commands import (
    cancel_case,
    create_case,
    delete_case,
    purge_withdrawn,
    show_version,
    status_case,
    unlock_case,
)
from atoami.cli.export_report_command import export_report
from atoami.cli.extract_command import extract as extract_handler
from atoami.cli.host_commands import add_host, delete_host
from atoami.cli.prune_command import prune_extracted as prune_extracted_handler
from atoami.cli.reanalyze_command import reanalyze as reanalyze_handler
from atoami.cli.run_command import run_case
from atoami.cli.setup_command import setup_tools
from atoami.cli.validate_command import validate_config
from atoami.cli.verify_command import verify_artifact
from atoami.core.case import require_addressable_case_id, require_artifact_id, require_case_scoped_identifier
from atoami.core.failure import chain_holds_sqlite_error, free_space_below_threshold, is_disk_full
from atoami.core.operation_log import ACTOR_ORIGIN_CLI, current_actor_username

if TYPE_CHECKING:
    import argparse


def _mcp(args: argparse.Namespace) -> int:
    """Run ``mcp``, loading the MCP server only when this command is chosen.

    The MCP SDK, uvicorn and the server's tool modules are about 200 modules and most of this
    process's start-up time, and no other command uses them. ``atoami.mcp`` in turn
    imports the command implementations in this package, so importing the server from the package
    initialiser would also make ``import atoami.mcp.<anything>`` depend on the order
    the two packages are first imported in.
    """
    from atoami.cli.mcp_command import run_mcp  # noqa: PLC0415 -- see the docstring

    return run_mcp(args)


def main(argv: list[str] | None = None) -> int:
    """Entry point for the AtoAmi CLI.

    Dispatches to subcommand handlers based on the first positional argument.
    Maintains backward compatibility with the original flat cli.py implementation.
    """
    parser = _build_parser()
    invoked_argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(invoked_argv)
    # Kept so --background can re-issue this exact invocation as a worker
    # (atoami/cli/background.py).
    args.invoked_argv = invoked_argv
    handlers = {
        "create-case": create_case,
        "add-host": add_host,
        "add-artifact": add_artifact,
        "extract": extract_handler,
        "prune-extracted": prune_extracted_handler,
        "verify-artifact": verify_artifact,
        "export-report": export_report,
        "run": run_case,
        "status": status_case,
        "cancel": cancel_case,
        "unlock": unlock_case,
        "delete-case": delete_case,
        "purge-withdrawn": purge_withdrawn,
        "delete-host": delete_host,
        "delete-adhoc-job": delete_adhoc_job,
        "delete-artifact": delete_artifact,
        "replace-artifact": replace_artifact,
        "version": show_version,
        "reanalyze": reanalyze_handler,
        "setup-tools": setup_tools,
        "validate-config": validate_config,
        "mcp": _mcp,
    }
    handler = handlers.get(args.command)
    if handler is None:
        parser.error(f"Unknown command: {args.command}")
        return 2

    failure: BaseException | None = None
    try:
        _require_case_scoped_identifiers(args)
        _require_addressable_case_target(args)
        return handler(args)
    except (FileNotFoundError, RuntimeError, TypeError, ValueError) as exc:
        failure = exc
        # For case/host/artifact deletion and replacement, propagate FileNotFoundError.
        if isinstance(exc, FileNotFoundError) and args.command in {"delete-case", "delete-host", "delete-artifact", "replace-artifact", "reanalyze"}:
            raise
        text = with_full_disk_code(format_error_text(exc), exc)
        if not text.startswith("E_DISK_FULL:") and _sqlite_full_by_free_space(args, exc):
            # A SQLite refusal the exception does not name as space: on a nearly full disk it is one (ADR-0091).
            text = f"E_DISK_FULL: {text}"
        print(f"ERROR: {text}", file=sys.stderr)
        if text.startswith("E_DISK_FULL:"):
            # The operator also needs the action that unblocks a full disk, whatever code
            # the failure arrived under (docs/design/11-entrypoints.md「容量不足の表示」).
            _print_full_disk_guidance(args)
        return 1
    except (OSError, sqlite3.Error) as exc:
        failure = exc
        # Only decision-1 exceptions are converted here; anything else in this pair keeps
        # the raise-through behavior it had before (ADR-0089 decision 6) -- except the
        # SQLite one on a nearly full disk, which the free-space check reads as full (ADR-0091).
        if not is_disk_full(exc) and not _sqlite_full_by_free_space(args, exc):
            raise
        print(f"ERROR: E_DISK_FULL: {format_error_text(exc)}", file=sys.stderr)
        _print_full_disk_guidance(args)
        return 1
    except BaseException as exc:
        failure = exc
        raise
    finally:
        # Every exit path, not just the exceptions handled above: a command also fails by
        # returning non-zero (reanalyze rejects an unknown --host-id that way), and it
        # can raise something outside that tuple.
        _release_unadopted_reservation(args, failure)


def _sqlite_full_by_free_space(args: argparse.Namespace, exc: BaseException) -> bool:
    """Return whether a case-scoped command's SQLite refusal happened on a nearly full disk (ADR-0091).

    Only a ``sqlite3.Error`` in the chain triggers the measurement; the case directory need not
    exist yet (``create-case`` builds it), and the probe falls back to its nearest existing parent.
    """
    cases_dir = getattr(args, "cases_dir", None)
    case_id = getattr(args, "case_id", None)
    if cases_dir is None or case_id is None or not chain_holds_sqlite_error(exc):
        return False
    return free_space_below_threshold(Path(cases_dir) / str(case_id))[0]


def _print_full_disk_guidance(args: argparse.Namespace) -> None:
    """Print the one line that tells the operator what a full-disk failure asks for.

    Only a differential ``run`` skips the tasks that already completed and continues
    where the run stopped; ``reanalyze`` (always forced) and ``run --force`` re-run
    every target, so they get the plain retry line.
    """
    if args.command == "run" and not getattr(args, "force", False):
        print(
            "Free up disk space and run the same command again: it skips the tasks that already completed and continues where the run stopped.",
            file=sys.stderr,
        )
    else:
        print("Free up disk space and run the same command again.", file=sys.stderr)


#: Options whose value becomes a directory name inside the case store (4.9節).
_CASE_SCOPED_ID_DESTS = ("case_id", "host_id", "artifact_id")


def _require_case_scoped_identifiers(args: argparse.Namespace) -> None:
    """Refuse an identifier that names more than one directory, before any handler runs.

    Checked here rather than in each handler because every subcommand composes these
    onto ``--cases-dir`` the same way, and the ones that delete do so recursively. An
    argparse ``type=`` would reject them too, but with a usage error instead of the
    ``E_CASE_SCHEMA_INVALID`` the CLI contract defines for an invalid identifier.

    A ``None`` is not an omission to fault: an id the operator did not supply is either
    auto-assigned or not part of that subcommand at all.
    """
    for dest in _CASE_SCOPED_ID_DESTS:
        value = getattr(args, dest, None)
        if value is not None:
            (require_artifact_id if dest == "artifact_id" else require_case_scoped_identifier)(value, dest)


def _require_addressable_case_target(args: argparse.Namespace) -> None:
    """Refuse a ``--case-id`` naming something under the cases root that is not a case.

    Checked ahead of dispatch rather than only in the path helper, because several
    handlers compose ``cases_dir / case_id`` themselves -- background launch and extract
    among them -- and the reserved names have to be out of reach on every one of those
    paths, not just the ones that go through ``_case_dir`` (4.1節).
    """
    case_id = getattr(args, "case_id", None)
    if case_id is not None:
        require_addressable_case_id(case_id)


def _release_unadopted_reservation(args: argparse.Namespace, failure: BaseException | None) -> None:
    """Hand the case back when a command ends without ever taking the lock, saying why first.

    A background worker's caller reserved the lock and exited, so nobody else is left
    to release it (docs/design/07-job-scheduler.md「バックグラウンド実行」); a foreground
    command reserves its own before it reads the case, and can then be rejected before
    it reaches ``case_run_lock`` -- an unresolvable case, a scope naming a host the case
    does not have. Called on every exit path; only a lock still marked reserved for this
    same operation is touched, so a command that did take the lock, and one that never
    reserved anything, are both unaffected.

    The reason is recorded as ``operation_aborted`` before the release (3.6節), with the
    failure's own ``E_`` code, or ``E_DISK_FULL`` when the chain says the disk filled
    whatever code the failure carries. A command that ends without one -- it returned
    non-zero instead of raising -- is an unclassified failure.
    """
    operation_id = getattr(args, "_operation_id", None)
    if operation_id is None:
        return
    text = format_error_text(failure) if failure is not None else "the command ended without taking the case lock"
    if failure is not None:
        text = with_full_disk_code(text, failure)
    abort_reservation(
        case_dir=args.cases_dir / args.case_id,
        case_id=args.case_id,
        operation_id=operation_id,
        actor_username=current_actor_username(),
        actor_origin=getattr(args, "_actor_origin", None) or ACTOR_ORIGIN_CLI,
        error_code=_extract_error_code(text) or "E_INTERNAL",
        message=text,
    )


# Ensure all entry points are visible when importing the package.
__all__ = ["main"]
