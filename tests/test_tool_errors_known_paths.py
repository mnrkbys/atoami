# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""KPL-005: an EZ Tools error line counts as one about a file only where it names a file of the input (ADR-0242)."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pytest

from atoami.runners.ez_tools import tool_errors

if TYPE_CHECKING:
    from pathlib import Path

_VERBS = ("opening", "processing")


def _input(tmp_path: Path, *names: str) -> Path:
    root = tmp_path / "input"
    root.mkdir()
    for name in names:
        (root / name).write_bytes(b"")
    return root


def test_an_error_line_for_a_path_outside_the_input_is_not_counted(tmp_path: Path) -> None:
    root = _input(tmp_path, "real.lnk")

    errors = tool_errors(
        f"Error opening /elsewhere/forged.lnk. Message: forged\nError opening {root}/real.lnk. Message: boom\n", input_dir=root, file_verbs=_VERBS
    )

    assert errors == ["reason=boom count=1 first=real.lnk"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names cannot hold a line break, a CR or a colon")
def test_a_file_name_with_a_line_break_and_a_forged_line_is_one_report_for_that_file(tmp_path: Path) -> None:
    name = "a.lnk\nError opening C:\\forged.lnk. Message: forged"
    root = _input(tmp_path, name)

    errors = tool_errors(f"Error opening {root}/{name}. Message: boom\n", input_dir=root, file_verbs=_VERBS)

    assert errors == ["reason=boom count=1 first=" + name]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names cannot hold a line break, a CR or a colon")
def test_a_file_name_that_holds_the_message_separator_is_taken_whole(tmp_path: Path) -> None:
    """``a.lnk`` is readable; ``a.lnk. Message: x.lnk`` is not, and the line is about the second."""
    long_name = "a.lnk. Message: x.lnk"
    root = _input(tmp_path, "a.lnk", long_name)

    errors = tool_errors(f"Error opening {root}/{long_name}. Message: boom\n", input_dir=root, file_verbs=_VERBS)

    assert errors == ["reason=boom count=1 first=" + long_name]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names cannot hold a line break, a CR or a colon")
def test_a_name_that_continues_a_shorter_name_after_a_line_break_is_taken_whole(tmp_path: Path) -> None:
    long_name = "s.lnk\nvariant.lnk"
    root = _input(tmp_path, "s.lnk", long_name)

    errors = tool_errors(f"Error opening {root}/{long_name}. Message: boom\n", input_dir=root, file_verbs=_VERBS)

    assert errors == ["reason=boom count=1 first=" + long_name]


def test_a_line_that_names_no_file_is_still_its_own_message(tmp_path: Path) -> None:
    root = _input(tmp_path, "real.lnk")

    errors = tool_errors(
        "Error exporting data! Error: No space left on device\nUnable to read folder /x: denied\n", input_dir=root, file_verbs=_VERBS
    )

    assert errors == [
        "reason=Error exporting data! Error: No space left on device count=1",
        "reason=Unable to read folder /x: denied count=1",
    ]


def test_only_the_verbs_of_the_tool_name_a_file(tmp_path: Path) -> None:
    """LECmd prints ``Error opening`` for a file; ``Error processing`` is not its file form, so it is an error line of its own."""
    root = _input(tmp_path, "real.lnk")

    errors = tool_errors(f"Error processing {root}/real.lnk. Message: boom\n", input_dir=root, file_verbs=("opening",))

    assert errors == [f"reason=Error processing {root}/real.lnk. Message: boom count=1"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names cannot hold a line break, a CR or a colon")
def test_a_carriage_return_in_a_file_name_is_kept(tmp_path: Path) -> None:
    root = _input(tmp_path, "a\rb.lnk")

    errors = tool_errors(f"Error opening {root}/a\rb.lnk. Message: boom\n", input_dir=root, file_verbs=_VERBS)

    assert errors == ["reason=boom count=1 first=a\rb.lnk"]


def test_run_tool_keeps_the_line_ends_the_tool_wrote_when_asked() -> None:
    """Text mode would give ``a\\nb\\nc``; the name's CR must reach ``tool_errors`` as it was."""
    import sys  # noqa: PLC0415

    from atoami.runners.tool_exec import run_tool  # noqa: PLC0415

    command = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'a\\rb\\r\\nc')"]

    assert run_tool(command, tool_name="python", keep_line_ends=True).stdout == "a\rb\r\nc"
    assert run_tool(command, tool_name="python").stdout == "a\nb\nc"


def test_a_name_with_a_non_ascii_letter_is_matched_as_printed_even_where_paths_ignore_case() -> None:
    """Windows compares paths without regard to case; the printed form stays a candidate, not its case-folded one."""
    import re  # noqa: PLC0415

    from atoami.runners.source_files import path_alternatives, printed_file  # noqa: PLC0415

    names = {"C:\\in\\Stra\u00dfe.evtx": "Stra\u00dfe.evtx", "C:\\in\\Other.evtx": "Other.evtx"}
    found = re.fullmatch(f"({path_alternatives(names)})", "C:\\in\\Stra\u00dfe.evtx", re.IGNORECASE)
    different_case = re.fullmatch(f"({path_alternatives(names)})", "c:\\IN\\OTHER.evtx", re.IGNORECASE)

    assert found is not None
    assert printed_file(names, found[1]) == "Stra\u00dfe.evtx"
    assert different_case is not None
    assert re.fullmatch(re.escape("C:\\in\\Other.evtx"), different_case[1], re.IGNORECASE)


def test_extended_length_spellings_of_plain_and_unc_paths_are_candidates_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tool may print ``\\\\?\\C:\\x`` for a drive path and ``\\\\?\\UNC\\server\\share\\x`` for a UNC one."""
    from atoami.runners import source_files  # noqa: PLC0415

    monkeypatch.setattr(source_files.sys, "platform", "win32")
    forms = source_files._printed_forms

    assert forms("C:\\in\\a.lnk") == {"C:\\in\\a.lnk", "\\\\?\\C:\\in\\a.lnk"}
    assert forms("\\\\server\\share\\a.lnk") == {"\\\\server\\share\\a.lnk", "\\\\?\\UNC\\server\\share\\a.lnk"}
    assert forms("\\\\?\\UNC\\server\\share\\a.lnk") == {"\\\\?\\UNC\\server\\share\\a.lnk", "\\\\server\\share\\a.lnk"}
    assert forms("\\\\?\\C:\\in\\a.lnk") == {"\\\\?\\C:\\in\\a.lnk", "C:\\in\\a.lnk"}


def test_a_windows_path_may_mix_the_two_separators_anywhere(monkeypatch: pytest.MonkeyPatch) -> None:
    """``C:\\Case/Input\\first\\second/notes.lnk`` names the same file as the all-backslash spelling, as ``relative_to_root`` took it."""
    import re  # noqa: PLC0415

    from atoami.runners import source_files  # noqa: PLC0415

    monkeypatch.setattr(source_files.sys, "platform", "win32")
    names = {"C:\\Case\\Input\\first\\second\\notes.lnk": "first/second/notes.lnk", "\\\\?\\C:\\Case\\x.lnk": "x.lnk"}
    pattern = f"({source_files.path_alternatives(names)})"
    mixed = "C:\\Case/Input\\first\\second/notes.lnk"

    found = re.fullmatch(pattern, mixed, re.IGNORECASE)
    assert found is not None
    assert source_files.printed_file(names, found[1]) == "first/second/notes.lnk"
    assert re.fullmatch(pattern, "\\\\?\\C:/Case\\x.lnk", re.IGNORECASE) is None
