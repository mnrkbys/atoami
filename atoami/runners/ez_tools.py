# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What the runners of the directory-walking EZ Tools (LECmd, JLECmd, PECmd, RECmd) share.

From 2026.10 these tools exit with code 1 when they could not open a file or folder, and still
write the output for the rest. The runners read the output after exit code 0 and after 1, record
``W_EZTOOLS_INCOMPLETE`` for the 1, and turn the tool's error lines into their own warnings
(docs/design/08-runner-contract.md「EZ Toolsの終了コード」, the exit-code warning definitions in
docs/design/14-quality-and-ops.md, ADR-0106).
"""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING, Final

from atoami.runners.source_files import PATH_FLAGS, path_alternatives, printed_file, printed_files

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

    from atoami.runners.base import RunContext

#: The exit codes whose output is read. Any other exit is ``E_TOOL_EXEC_FAILED``.
PARTIAL_EXIT_CODES: Final = (0, 1)

#: Recorded once per tool run that exited with code 1 and left output behind.
W_EZTOOLS_INCOMPLETE: Final = "W_EZTOOLS_INCOMPLETE"

#: The copy of standard output the tools write beside their output: ``<date>_<Tool>_<version>_ConsoleLog.txt``.
_CONSOLE_LOG_PATTERN: Final = "*_ConsoleLog.txt"

#: What follows the file in the line that names one: ``Error <verb> <file>. Message: <message>``.
_MESSAGE_SEPARATOR: Final = r"\. Message: "

#: Stands in for the file's own path, which the tools repeat inside most messages
#: ("File (<file>) has an invalid signature!"), so that one kind of failure is one warning.
FILE_PLACEHOLDER: Final = "<file>"


def console_logs(raw_dir: Path) -> dict[Path, int]:
    """The ConsoleLogs in ``raw_dir`` with their modification times: take it before a tool run, hand it to ``console_log_written`` after."""
    return {path: path.stat().st_mtime_ns for path in raw_dir.glob(_CONSOLE_LOG_PATTERN) if path.is_file()}


def console_log_written(raw_dir: Path, before: dict[Path, int]) -> Path | None:
    """The ConsoleLog that run wrote: a file that was not there before, or that changed (two runs in one second share a name).

    A run that wrote none gives None, rather than another run's log from the same directory.
    """
    written = {path: mtime for path, mtime in console_logs(raw_dir).items() if before.get(path) != mtime}
    return max(written, key=lambda path: written[path], default=None)


def record_incomplete(context: RunContext, *, source: str, returncode: int, console_log: Path | None, batch: str | None = None) -> None:
    """Record ``W_EZTOOLS_INCOMPLETE`` for a run that exited with code 1 and wrote output; nothing for exit code 0.

    ``batch`` names the RECmd batch, which is run once per batch. ``console_log`` is the ConsoleLog that
    run wrote (``console_log_written``); it is shown relative to the capability directory, and left out
    when there is none.
    """
    if returncode == 0:
        return
    parts = [f"{W_EZTOOLS_INCOMPLETE}: capability={context.capability} source={source} exit_code={returncode}"]
    if batch is not None:
        parts.append(f"batch={batch}")
    if console_log is not None:
        parts.append(f"console_log={console_log.relative_to(context.output_dir / context.capability).as_posix()}")
    context.warnings.append(" ".join(parts))


def tool_errors(
    output: str,
    *,
    input_dir: Path,
    file_verbs: Collection[str],
    ignored_messages: Collection[str] = (),
) -> list[str]:
    """The error lines a tool printed, one entry per distinct message, as ``reason=… count=… first=…``.

    A line ``Error <verb> <file>. Message: <message>`` with a verb of ``file_verbs`` names one file; it counts only
    where ``<file>`` is a file of ``input_dir`` (the longest, if several fit) and the message runs to the end of
    that line, found in the whole output rather than line by line: a file name can hold a line break, and a line
    of this form that names no file of the input is not a report (ADR-0242). Each message counts its lines and
    names the first file it concerns, relative to the artifact. Every other ``Error …`` and ``Unable to …`` line
    counts as its own message. The stack trace and the closing list of failed files repeat what the error line
    already said, and are not read. ``ignored_messages`` are file messages that are no failure (JLECmd's empty
    custom destinations).
    """
    names = printed_files(input_dir)
    verbs = "|".join(re.escape(verb) for verb in file_verbs)
    line = re.compile(
        rf"^(?:Error (?:{verbs}) (?P<file>{path_alternatives(names)}){_MESSAGE_SEPARATOR}(?P<message>[^\r\n]*)"
        rf"|(?!Error (?:{verbs}) [^\r\n]*{_MESSAGE_SEPARATOR})(?P<other>(?:Error|Unable to) [^\r\n]*))",
        PATH_FLAGS,
    )
    counts: Counter[str] = Counter()
    first_file: dict[str, str] = {}
    for match in line.finditer(output):
        if match["other"] is not None:
            counts[match["other"]] += 1
            continue
        message = match["message"].replace(match["file"], FILE_PLACEHOLDER)
        if message in ignored_messages:
            continue
        counts[message] += 1
        first_file.setdefault(message, printed_file(names, match["file"]))
    return [
        f"reason={message} count={count}" + (f" first={first_file[message]}" if message in first_file else "")
        for message, count in sorted(counts.items())
    ]
