# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``export-report``: write a saved report of the investigation record as one HTML file (ADR-0313)."""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from atoami.cli._common import _case_dir, print_json
from atoami.core.file_stamp import utc_text
from atoami.report.collect import Observation, Row, cited_row, load_report, named_row
from atoami.report.page import notice, render, unresolved_markers
from atoami.version import get_version

if TYPE_CHECKING:
    import argparse


def _refused(message: str) -> ValueError:
    return ValueError(f"E_INPUT_INVALID_ARGUMENT: {message}")


def _require_output(output: Path, case_dir: Path) -> None:
    """The output is a new file, outside every case directory."""
    target = output.resolve()
    if target.is_relative_to(case_dir.resolve()) or any((parent / "case.yaml").exists() for parent in target.parents):
        msg = f"--output must not be under a case directory: {output}"
        raise _refused(msg)
    if output.exists() or output.is_symlink():
        msg = f"--output already exists, and is not overwritten: {output}"
        raise _refused(msg)
    if not target.parent.is_dir():
        msg = f"the directory of --output does not exist: {target.parent}"
        raise _refused(msg)


def _write_new(output: Path, content: str) -> None:
    """Create ``output`` for its owner alone; a file that could not be written whole is removed."""
    descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
    except BaseException:
        output.unlink(missing_ok=True)
        raise


def export_report(args: argparse.Namespace) -> int:
    """Handle 'atoami export-report'."""
    case_dir = _case_dir(args.cases_dir, args.case_id)
    output = Path(args.output)
    _require_output(output, case_dir)
    report = load_report(args.cases_dir, args.case_id, args.investigation_id, args.report)

    def row_of(observation: Observation) -> Row | None:
        return cited_row(args.cases_dir, args.case_id, observation.body)

    def named(ref: str) -> Row:
        return named_row(args.cases_dir, args.case_id, ref)

    exported_at = utc_text(datetime.now(UTC))
    content = render(
        report,
        exported_at=exported_at,
        version=get_version(),
        row_of=None if args.without_records else row_of,
        named_row=None if args.without_records else named,
    )
    _write_new(output, content)
    print(notice(report, rows=not args.without_records), file=sys.stderr)
    for heading, marker in unresolved_markers(report):
        print(f"Left as text: [{marker}] in section {heading!r} names no observation or row that section cites.", file=sys.stderr)
    print_json({"case_id": args.case_id, "investigation_id": args.investigation_id, "report_no": report.report_no, "output": str(output)})
    return 0
