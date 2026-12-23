# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Whether the hives handed to a registry tool can be parsed at all.

Windows writes registry changes to ``<hive>.LOG1`` / ``.LOG2`` and folds them into
the hive later, so a hive copied from a running host is usually *dirty*: the primary
and secondary sequence numbers in its header disagree. RECmd and AmcacheParser replay
the logs from the hive's own directory and, when the logs are not there, abort that
hive, writing nothing for it (docs/design/15 15.4節).

Left undetected that reaches the operator as a capability holding zero records, which
is also what a host with no such evidence looks like. This module decides the question
before the tool starts, from the header rather than from the tool's output
(docs/adr/0015-dirty-hive-detection.md), and hands the tool its input so that the logs
it counted are the logs the tool finds (docs/adr/0043, docs/adr/0107).

Which logs belong to the input is one rule (docs/adr/0043): a directory input carries the
logs beside each of its hives, and a single hive is its own whole input -- the tool is
given that hive alone, so a log that merely sits beside it is neither counted nor read.
"""

from __future__ import annotations

import shutil
import struct
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

#: "regf", then the primary and secondary sequence numbers (docs/adr/0015).
_HEADER = struct.Struct("<4sII")
HIVE_SIGNATURE = b"regf"

#: What the tools append to a hive's own file name to find its transaction logs. Logs
#: carry the hive signature themselves, so they are also excluded from the hives by name.
TRANSACTION_LOG_SUFFIXES = (".LOG1", ".LOG2")

W_DIRTY_HIVE_NO_LOGS = "W_REGISTRY_DIRTY_HIVE_NO_LOGS"
E_DIRTY_HIVE_NO_LOGS = "E_INPUT_DIRTY_HIVE_NO_LOGS"


def is_dirty(hive_path: Path) -> bool:
    """Return whether the hive holds changes that only its transaction logs have.

    A file that cannot be read as a hive is reported as not dirty: this check exists
    to explain an empty result, and refusing an input the tool might still handle
    would turn a diagnostic into a new failure mode.
    """
    try:
        with hive_path.open("rb") as handle:
            header = handle.read(_HEADER.size)
    except OSError:
        return False
    if len(header) < _HEADER.size:
        return False
    signature, primary, secondary = _HEADER.unpack(header)
    return signature == HIVE_SIGNATURE and primary != secondary


def transaction_logs(hive_path: Path, suffixes: tuple[str, ...] = TRANSACTION_LOG_SUFFIXES) -> dict[str, Path]:
    """Return the hive's transaction logs, keyed by the name the tools look for.

    Matching ignores case, as the tools do on Windows, because collection kits vary the
    spelling and Windows itself writes NTUSER.DAT's logs as ``ntuser.dat.LOG1``
    (docs/design/03 3.1.4節 uses the same rule for the CIM repository members). Of two
    spellings of one log, the one already named as the tools look for is taken.
    """
    try:
        siblings = sorted(entry for entry in hive_path.parent.iterdir() if entry.is_file())
    except OSError:
        return {}
    logs: dict[str, Path] = {}
    for suffix in suffixes:
        wanted = f"{hive_path.name}{suffix}"
        matches = [entry for entry in siblings if entry.name.lower() == wanted.lower()]
        if matches:
            logs[wanted] = next((entry for entry in matches if entry.name == wanted), matches[0])
    return logs


def uses_logs(registry_input: Path, with_logs: bool | None) -> bool:  # noqa: FBT001 -- a tri-state: None means "decide from the input"
    """Whether the logs beside the hives of this input are part of it: a directory's are, a single hive's are not.

    A caller that hands the tool one hive of a directory artifact (Amcache.hve found inside an ``amcache_dir``) says
    so with ``with_logs=True``: the logs belong to that directory. Handed a bare hive file, it passes ``False``.
    """
    return registry_input.is_dir() if with_logs is None else with_logs


def hive_logs(hive_path: Path, *, with_logs: bool) -> dict[str, Path]:
    """The hive's transaction logs when they are part of its input, else none."""
    return transaction_logs(hive_path) if with_logs else {}


def iter_hives(registry_input: Path, *, inside: Path | None = None) -> Iterator[Path]:
    """Yield the hives a tool will read from one artifact path.

    A directory is searched recursively because per-user hives live in their own
    subdirectory (docs/design/15 15.4節) and RECmd reads those too.

    With ``inside`` (a resolved directory), a candidate whose real path is outside it is skipped
    before it is opened: a link leaving the artifact is not read for its signature.
    """
    if registry_input.is_file():
        candidates = [registry_input]
    elif registry_input.is_dir():
        candidates = sorted(entry for entry in registry_input.rglob("*") if entry.is_file())
    else:
        return
    for candidate in candidates:
        if candidate.name.lower().endswith(tuple(suffix.lower() for suffix in TRANSACTION_LOG_SUFFIXES)):
            continue
        if inside is not None and not candidate.resolve().is_relative_to(inside):
            continue
        if _is_hive(candidate):
            yield candidate


def unusable_hives(registry_input: Path, *, with_logs: bool | None = None) -> tuple[list[Path], list[Path]]:
    """Return the hives in the input, and the subset no tool can parse."""
    with_logs = uses_logs(registry_input, with_logs)
    hives = list(iter_hives(registry_input))
    return hives, [hive for hive in hives if is_dirty(hive) and not hive_logs(hive, with_logs=with_logs)]


def require_parsable_hives(
    registry_input: Path, *, warnings: list[str], with_logs: bool | None = None, register_as: str = "registry_dir"
) -> list[Path]:
    """Record a warning per unparsable hive, and fail when the input holds only those.

    A partly unusable input still carries evidence, so it stays a warning and the run
    continues -- the same split the RECmd batches and the Volatility plugins already
    use (docs/design/14 14.2節). An input where every hive is unusable produces
    nothing at all, and reporting that as a completed task with zero records is the
    confusion this check exists to remove.

    Returns the hives it warned about, so a tool's own report of the same abort is not
    recorded a second time.
    """
    with_logs = uses_logs(registry_input, with_logs)
    hives, unusable = unusable_hives(registry_input, with_logs=with_logs)
    remedy = (
        "collect <hive>.LOG1 and .LOG2 alongside the hive and register it again"
        if with_logs
        else f"a single hive file is read without its transaction logs; register a directory artifact ({register_as}) holding the hive and its .LOG1/.LOG2"
    )
    warnings.extend(dirty_hive_warnings(unusable, registry_input, with_logs=with_logs, remedy=remedy))
    if hives and len(unusable) == len(hives):
        names = ", ".join(display_name(hive, registry_input) for hive in unusable)
        msg = f"{E_DIRTY_HIVE_NO_LOGS}: every hive in {registry_input} is dirty with no transaction logs ({names}); {remedy}"
        raise ValueError(msg)
    return unusable


def dirty_hive_warnings(hives: list[Path], registry_input: Path, *, with_logs: bool, remedy: str) -> list[str]:
    """One ``W_REGISTRY_DIRTY_HIVE_NO_LOGS`` per hive, naming it as it sits in the artifact."""
    return [
        f"{W_DIRTY_HIVE_NO_LOGS}: {display_name(hive, registry_input)} is dirty and has no .LOG1/.LOG2 beside it{'' if with_logs else f' ({remedy})'}"
        for hive in hives
    ]


def display_name(hive: Path, registry_input: Path) -> str:
    """Name the hive as it sits in the artifact, so per-user hives stay distinguishable.

    Every user directory holds an ``NTUSER.DAT``, and a warning naming only the file
    would not say whose. A single-hive input is its own relative path -- "." -- so it
    is named after the file instead.
    """
    if hive == registry_input:
        return hive.name
    try:
        return hive.relative_to(registry_input).as_posix()
    except ValueError:
        return hive.name


def _is_hive(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(len(HIVE_SIGNATURE)) == HIVE_SIGNATURE
    except OSError:
        return False


@contextmanager
def tool_input(registry_input: Path, *, with_logs: bool | None = None) -> Iterator[tuple[Path, dict[str, Path]]]:
    """Yield the path to hand RECmd or AmcacheParser, and the original of the hive it stands for.

    A directory is handed over as it is, on every platform: the 2026.10 tools find a hive's
    ``<hive>.LOG1`` / ``.LOG2`` whatever the case of their names, so the logs
    ``require_parsable_hives`` counted are the logs the tools find (docs/adr/0107).

    A single hive whose logs are not part of its input (``uses_logs``) is handed over alone,
    in a directory of its own, so the logs that happen to sit beside it are not read. A link
    to the hive is enough; where the file system refuses links, the hive is copied
    (docs/adr/0043). The mapping is keyed by that path as a tool reports it, so records and
    diagnostics can name the original; for any other input it is empty.
    """
    if registry_input.is_file() and not uses_logs(registry_input, with_logs):
        with tempfile.TemporaryDirectory(prefix="atoami-hive-") as temp_dir:
            alone = Path(temp_dir) / registry_input.name
            _expose(alone, registry_input)
            yield alone, {str(alone): registry_input}
        return
    yield registry_input, {}


@contextmanager
def named_input(hive: Path, logs: dict[str, Path], name: str = "hive") -> Iterator[Path]:
    """Yield the hive as ``name`` in a directory of its own, with ``logs`` (:func:`hive_logs`) as ``name.LOG1`` / ``.LOG2``.

    The logs are the caller's: those it checked are the ones the tool reads, not what the directory holds by then.

    The tool then prints no part of the evidence's own file names, which may hold line breaks and the tool's own words
    (docs/mcp/06-evidence-access.md, ADR-0237). Links, or copies where the file system refuses them, as :func:`tool_input`.
    """
    with tempfile.TemporaryDirectory(prefix="atoami-hive-") as temp_dir:
        named = Path(temp_dir) / name
        _expose(named, hive)
        for log_name, log in logs.items():
            _expose(Path(temp_dir) / f"{name}{log_name[len(hive.name) :]}", log)
        yield named


def _expose(link: Path, original: Path) -> None:
    """Make ``original`` appear at ``link``: a symbolic link, or a copy where the file system will not make one."""
    try:
        link.symlink_to(original.absolute())
    except OSError:
        shutil.copyfile(original, link)
