# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The VBA module runner over an ``office_macro_dir`` (docs/design/10-normalized-schema.md 10.18, ADR-0302).

Each file is read by a child process (:mod:`atoami.runners.office.child`) with its own memory and time limits. Rows of a file
are stored only when its child ended well, one line at a time.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from atoami.config import OfficeVbaOptions
from atoami.core.operation_control import raise_if_canceled
from atoami.runners.base import BaseRunner
from atoami.runners.common import source_warning
from atoami.runners.office import EXIT_OUTPUT
from atoami.runners.tool_exec import require_input_dir, run_tool_piped
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterator

    from atoami.runners.base import RunContext

#: There are eligible files and not one of them could be read; a re-run reads the same bytes.
E_TOOL = "E_TOOL_EXEC_FAILED"

W_ENCRYPTED = "W_OFFICE_ENCRYPTED"
W_UNREADABLE = "W_OFFICE_UNREADABLE"
W_PARTIAL = "W_OFFICE_PARTIALLY_READ"
W_NOT_OFFICE = "W_OFFICE_NOT_OFFICE_FILE"

#: The most files one task names in warnings; the rest are only counted.
MAX_NAMED_FILES = 50
#: The most files the error of a task that read none names.
MAX_FILES_IN_ERROR = 5

_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP = b"PK\x03\x04"
_OFFICE_SUFFIXES = (".doc", ".dot", ".xl", ".pp", ".pot", ".otm")
_PE_ADDINS = (".wll", ".xll")
_MIB = 1024 * 1024


class _Warnings:
    def __init__(self) -> None:
        self.named: list[tuple[str, str, str]] = []
        self.omitted = 0
        #: Why eligible files were not read, apart from what was found while listing: the error of a failed task gives these.
        self.failures: list[str] = []

    def fail(self, code: str, reason: str, source_file: str) -> None:
        """Warn about an eligible file that was not read."""
        if len(self.failures) < MAX_FILES_IN_ERROR:
            self.failures.append(f"{code} {reason}: {source_file}")
        self.add(code, reason, source_file)

    def add(self, code: str, reason: str, source_file: str) -> None:
        if len(self.named) < MAX_NAMED_FILES:
            self.named.append((code, reason, source_file))
        else:
            self.omitted += 1

    def summary(self, files: int) -> str:
        """For the error of a task that read none of ``files`` files; its warnings are not recorded."""
        named = "; ".join(self.failures)
        rest = files - len(self.failures)
        return f"{named}; and {rest} more" if rest else named

    def flush(self, context: RunContext, source: str) -> None:
        for code, reason, source_file in self.named:
            context.warnings.append(source_warning(code, capability=context.capability, source=source, reason=reason, count=1, first=source_file))
        if self.omitted:
            reason = "files with a problem that are not named"
            context.warnings.append(source_warning(W_UNREADABLE, capability=context.capability, source=source, reason=reason, count=self.omitted))


def _eligible(path: Path, source_file: str, warnings: _Warnings) -> bool:
    """By the first bytes, not the name: olevba reads anything else as VBA source."""
    try:
        with path.open("rb") as handle:
            head = handle.read(len(_OLE))
    except OSError:
        warnings.add(W_UNREADABLE, "the file could not be read", source_file)
        return False
    if head == _OLE or head.startswith(_ZIP):
        return True
    suffix = path.suffix.lower()
    if suffix.startswith(_OFFICE_SUFFIXES) and suffix not in _PE_ADDINS:
        warnings.add(W_NOT_OFFICE, "the file does not start as an Office file does", source_file)
    return False


class OfficeVbaRunner(BaseRunner):
    """Reads the VBA modules of the Office files of an ``office_macro_dir``."""

    supported_artifact_types = (ArtifactType.OFFICE_MACRO_DIR,)
    merge_operation = "office vba modules merge"

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        del tool_path  # olevba is a library
        require_input_dir(artifact_path, "office_macro_dir")
        root = artifact_path.resolve()
        warnings = _Warnings()
        files: list[tuple[Path, str]] = []
        for path in sorted(artifact_path.rglob("*")):
            raise_if_canceled("listing the Office files")
            # A link that leads out of the artifact is never read.
            if path.is_file() and path.resolve().is_relative_to(root):
                source_file = path.relative_to(artifact_path).as_posix()
                if _eligible(path, source_file, warnings):
                    files.append((path, source_file))
        read: list[str] = []

        def rows() -> Iterator[dict[str, object]]:
            for path, source_file in files:
                raise_if_canceled(f"reading {path.name}")
                yield from self._file_rows(context, path, source_file, warnings, read)
            warnings.flush(context, self.source_name)
            if files and not read:
                msg = f"{E_TOOL}: none of the {len(files)} Office files could be read: {warnings.summary(len(files))}"
                raise RuntimeError(msg)

        return self._merge_and_export(context=context, incoming=rows())

    def _file_rows(self, context: RunContext, path: Path, source_file: str, warnings: _Warnings, read: list[str]) -> Iterator[dict[str, object]]:
        configured = context.runner_config.office_vba if context.runner_config is not None else None
        options = configured or OfficeVbaOptions()
        with tempfile.TemporaryDirectory(prefix="atoami-office-") as directory:
            modules = Path(directory) / "modules.jsonl"
            report_path = Path(directory) / "report.json"
            command = [sys.executable, "-I", "-m", "atoami.runners.office.child", str(path.resolve()), source_file, str(modules), str(report_path)]
            try:
                run = run_tool_piped(
                    command,
                    tool_name="olevba",
                    stdin_data=b"",
                    consume=lambda _chunk: True,
                    timeout_seconds=options.timeout_seconds,
                    cwd=Path(directory),
                    memory_limit_bytes=options.max_memory_mb * _MIB,
                )
            except RuntimeError as exc:
                if not str(exc).startswith("E_TOOL_TIMEOUT:"):
                    raise
                warnings.fail(W_UNREADABLE, "the time limit was reached", source_file)
                return
            if run.returncode == EXIT_OUTPUT:
                # With the errno of the child, a full disk is reported as E_DISK_FULL.
                raise OSError(int(run.stderr.split()[-1]), "the output of the Office reader could not be stored")
            try:
                report = json.loads(report_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                warnings.fail(W_UNREADABLE, f"the reader ended with exit code {run.returncode}, as it does at the memory limit", source_file)
                return
            if report["encrypted"]:
                warnings.fail(W_ENCRYPTED, "the document is encrypted", source_file)
                return
            if run.returncode != 0:
                warnings.fail(W_UNREADABLE, report.get("error", f"exit code {run.returncode}"), source_file)
                return
            read.append(source_file)
            if report["problems"]:
                warnings.add(W_PARTIAL, report["problems"][0], source_file)
            common = {
                "_source": self.source_name,
                "_artifact_id": context.artifact_id,
                "_host_id": context.host_id,
                "action": None,
                "source_file": source_file,
            }
            with modules.open(encoding="utf-8") as lines:
                for index, line in enumerate(lines):
                    row = json.loads(line)
                    yield {**common, **row, "code_chars": len(row["code"]), "row_index": index}
