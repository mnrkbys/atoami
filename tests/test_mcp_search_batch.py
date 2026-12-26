# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``search_strings`` giving several files to one ripgrep (docs/mcp/06-evidence-access.md「複数のファイルをまとめて読む」, ADR-0154, SRS-019, SRS-020).

The contract is that batching changes nothing a caller sees: every test that has an answer to compare reads the same files once
with batching and once with each file alone (``_BATCH_FILES`` of 1) and asks for the same pages.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from atoami.mcp import search_strings as search_module
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, artifact_entry, evidence_case, give_table, installed_rg, with_rg, write_files
from tests.mcp_harness import error, make_context, ok, write_case
from tests.subprocess_support import patch_subprocess

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

ARTIFACT = "file_collection-001"
pytestmark = pytest.mark.skipif(installed_rg() is None, reason="ripgrep is not installed (setup-tools install --tool rg, or set ATOAMI_RG)")
FENCE = b"\x01\x00\x02\x00"


def _arguments(pattern: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "pattern": pattern, **arguments}


def _pages(server: Any, pattern: str, **arguments: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- see _arguments
    """Every page of a search, whole, from the first to the one without a cursor."""
    pages: list[dict[str, Any]] = []
    cursor = None
    for _ in range(500):
        body = ok(server, "search_strings", _arguments(pattern, **arguments, **({"cursor": cursor} if cursor else {})))
        pages.append(body)
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            return pages
    pytest.fail("paging did not terminate")


@contextmanager
def _alone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    with monkeypatch.context() as inner:
        inner.setattr(search_module, "_BATCH_FILES", 1)
        yield


def _same_as_alone(
    monkeypatch: pytest.MonkeyPatch,
    server: Any,  # noqa: ANN401 -- the server context
    pattern: str,
    starts: _Starts | None = None,
    **arguments: Any,  # noqa: ANN401 -- see _arguments
) -> list[dict[str, Any]]:
    """The pages of a search, after checking they are those of the search with each file alone; ``starts`` then counts the batched search's ripgreps."""
    batched = _pages(server, pattern, **arguments)
    if starts is not None:
        starts.stop()
    with _alone(monkeypatch):
        assert batched == _pages(server, pattern, **arguments), arguments
    return batched


class _Starts:
    """The ripgreps a search started: patches ``subprocess.Popen`` to count the runs that search (not the ones that only check the pattern)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.count = 0
        self._counting = True
        real = subprocess.Popen

        def popen(argv: list[str], *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- Popen's own signature
            if self._counting and "-e" in argv and "-q" not in argv:
                self.count += 1
            return real(argv, *args, **kwargs)

        patch_subprocess(monkeypatch, search_module, "Popen", popen)

    def stop(self) -> None:
        self._counting = False


def _mixed() -> dict[str, bytes | str]:
    """Small binaries and texts of two charsets that match or do not, a binary larger than a part, and a text with CRLF ends."""
    files: dict[str, bytes | str] = {}
    for number in range(4):
        files[f"a{number}.bin"] = FENCE + b"x" * number + (b"needle" if number % 2 == 0 else b"nothing") + FENCE
    files["b0.txt"] = "first line\nneedle in the middle\nlast line\n"
    files["b1.txt"] = "needle at the start\nsecond\n"
    files["b2.txt"] = "nothing here\nnor here\n"
    files["b3.txt"] = "line\r\nneedle with CRLF\r\nline\r\n"
    files["b4.txt"] = "no end of line needle"
    files["c0.txt"] = "日本語の行 needle\n二行目\n".encode("cp932")
    files["c1.txt"] = "日本語だけの行\n別の行\n".encode("cp932")
    files["d.bin"] = (b"\x00" * 50 + b"needle" + b"\x01" * 50) * 8
    files["e0.txt"] = "needle\n"
    files["e1.txt"] = "needle\nneedle\nneedle\n"
    return files


@pytest.mark.parametrize("context", [0, 1, 2])
@pytest.mark.parametrize("limit", [1, 2, 5, 200])
def test_batched_files_give_the_pages_of_files_read_one_at_a_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int, context: int) -> None:
    """SRS-020: items, order, cursors, ``scanned_bytes`` and warnings of every page."""
    monkeypatch.setattr(search_module, "_DIRECT_CHUNK", 300)
    server, _, _ = evidence_case(tmp_path, _mixed())
    server = with_rg(server, tmp_path)

    pages = _same_as_alone(monkeypatch, server, "needle", limit=limit, context=context)

    assert sum(len(page["items"]) for page in pages) >= 12


@pytest.mark.parametrize("budget", [20, 61, 150, 400, 5000])
def test_the_byte_budget_ends_pages_where_it_does_for_files_read_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, budget: int) -> None:
    """SRS-020: a batch is held to what is left of the budget, so a page ends at the same place."""
    monkeypatch.setattr(search_module, "_DIRECT_CHUNK", 300)
    server, _, _ = evidence_case(tmp_path, _mixed())
    server = with_rg(server, tmp_path)
    server.mcp_config.mcp.evidence_access.search.max_scan_bytes = budget

    _same_as_alone(monkeypatch, server, "needle", limit=200)


def test_ripgrep_is_started_fewer_times_than_there_are_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-020."""
    files = {f"f{number:02d}.txt": ("needle\n" if number % 3 == 0 else "other\n") for number in range(30)}
    server, _, _ = evidence_case(tmp_path, files)
    server = with_rg(server, tmp_path)
    starts = _Starts(monkeypatch)

    body = ok(server, "search_strings", _arguments("needle", limit=200))

    assert len(body["items"]) == 10
    assert starts.count == 1


def test_the_number_of_files_in_a_batch_is_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-020."""
    monkeypatch.setattr(search_module, "_BATCH_FILES", 4)
    server, _, _ = evidence_case(tmp_path, {f"f{number:02d}.txt": "needle\n" for number in range(10)})
    server = with_rg(server, tmp_path)
    starts = _Starts(monkeypatch)

    pages = _same_as_alone(monkeypatch, server, "needle", starts, limit=200)

    assert sum(len(page["items"]) for page in pages) == 10
    assert starts.count == 3


def test_the_length_of_the_paths_in_a_batch_is_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-020: the Windows command line is short."""
    server, _, root = evidence_case(tmp_path, {f"f{number:02d}.txt": "needle\n" for number in range(10)})
    server = with_rg(server, tmp_path)
    monkeypatch.setattr(search_module, "_BATCH_PATH_CHARS", 3 * (len(str(root)) + 12))
    starts = _Starts(monkeypatch)

    pages = _same_as_alone(monkeypatch, server, "needle", starts, limit=200)

    assert sum(len(page["items"]) for page in pages) == 10
    assert starts.count > 1


def test_a_batch_is_the_files_read_the_same_way(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-020: a text and a binary, or two charsets, are not given to one ripgrep."""
    server, _, _ = evidence_case(
        tmp_path,
        {
            "a.txt": "needle\n",
            "b.txt": "needle\n",
            "c.bin": FENCE + b"needle" + FENCE,
            "d.bin": FENCE + b"needle" + FENCE,
            "e.txt": "日本語 needle\n".encode("cp932"),
            "f.txt": "日本語 needle\n".encode("cp932"),
        },
    )
    server = with_rg(server, tmp_path)
    starts = _Starts(monkeypatch)

    pages = _same_as_alone(monkeypatch, server, "needle", starts, limit=200)

    assert sum(len(page["items"]) for page in pages) == 6
    assert starts.count == 3  # a text batch, a binary batch and a batch of the cp932 files


def test_a_file_with_a_hash_that_does_not_match_ends_the_batch_before_it(tmp_path: Path) -> None:
    """SRS-020: it fails when its turn comes, and not before the matches ahead of it."""
    server, case_dir, root = evidence_case(tmp_path, {f"f{number}.txt": "needle\n" for number in range(5)})
    server = with_rg(server, tmp_path)
    give_table(case_dir, root)
    (root / "f3.txt").write_text("changed needle\n", encoding="utf-8")

    first = ok(server, "search_strings", _arguments("needle", limit=2))
    failed = error(server, "search_strings", _arguments("needle", limit=200))

    assert [item["path"] for item in first["items"]] == ["f0.txt", "f1.txt"]
    assert failed["error_code"] == "E_INPUT_HASH_MISMATCH"
    assert failed["details"]["path"] == "f3.txt"


def _vanish_after_batch(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """``path`` goes away after the batch was formed and verified, before ripgrep is started."""
    real = search_module._batch_of  # noqa: SLF001

    def batch(*args: Any) -> Any:  # noqa: ANN401 -- the module's own signature
        members = real(*args)
        if members:
            path.unlink()
        return members

    monkeypatch.setattr(search_module, "_batch_of", batch)


@pytest.mark.parametrize(("gone", "limit"), [("f0", 200), ("f2", 200), ("f0", 1), ("f1", 1), ("f2", 2)])
def test_a_file_that_goes_away_before_ripgrep_reads_it_gives_the_error_of_a_file_read_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gone: str, limit: int
) -> None:
    """SRS-020: ripgrep goes on past it, so the error is found when a later file is reached or at ripgrep's exit, never lost to a full page."""
    server, _, root = evidence_case(tmp_path, {f"f{number}.txt": "needle\n" for number in range(4)})
    server = with_rg(server, tmp_path)
    _vanish_after_batch(monkeypatch, root / f"{gone}.txt")

    body = error(server, "search_strings", _arguments("needle", limit=limit))

    assert body["error_code"] == "E_EVIDENCE_UNREADABLE"
    assert body["details"]["path"].endswith(f"{gone}.txt")


def _two_artifacts(tmp_path: Path, count: int) -> Any:  # noqa: ANN401 -- the server context
    cases = tmp_path / "cases"
    artifacts = [
        artifact_entry(
            f"file_collection-00{number}",
            "file_collection",
            write_files(tmp_path / "evidence" / str(number), {f"f{n}.txt": "needle\n" for n in range(count)}),
        )
        for number in (1, 2)
    ]
    write_case(cases, CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": artifacts}])
    return with_rg(make_context(cases), tmp_path)


def test_a_batch_does_not_look_into_the_next_artifact_before_the_page_gets_there(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-020: a page filled in the first artifact neither lists nor verifies the second."""
    server = _two_artifacts(tmp_path, 3)
    listed: list[str] = []
    verified: list[str] = []
    real_files, real_verifier = search_module.artifact_files, search_module.FileVerifier  # noqa: SLF001

    def files(target: Any, arguments: Any, budget: Any) -> Any:  # noqa: ANN401 -- the module's own signature
        listed.append(target.artifact_id)
        return real_files(target, arguments, budget)

    class Verifier(real_verifier):  # type: ignore[valid-type, misc]
        def __init__(self, target: Any, budget: Any) -> None:  # noqa: ANN401
            verified.append(target.artifact_id)
            super().__init__(target, budget)

    monkeypatch.setattr(search_module, "artifact_files", files)
    monkeypatch.setattr(search_module, "FileVerifier", Verifier)

    page = ok(server, "search_strings", {"case_id": CASE_ID, "host_id": HOST_ID, "pattern": "needle", "limit": 2})

    assert [item["artifact_id"] for item in page["items"]] == ["file_collection-001"] * 2
    assert listed == ["file_collection-001"]
    assert set(verified) == {"file_collection-001"}


def test_a_batch_does_not_cross_from_one_artifact_to_the_next(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-020."""
    server = _two_artifacts(tmp_path, 3)
    starts = _Starts(monkeypatch)
    arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "pattern": "needle", "limit": 200}

    body = ok(server, "search_strings", arguments)

    assert len(body["items"]) == 6
    assert starts.count == 2


# --- the deadline ---------------------------------------------------------------------------------------------


def _fail_after_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    """The batch's ripgrep ends the way one killed at the deadline does, after the matches it had found."""
    real = search_module._batch_hits  # noqa: SLF001

    def hits(page: Any, *args: Any) -> Any:  # noqa: ANN401 -- the module's own signature
        yield from real(page, *args)
        page.search.budget.fail()

    monkeypatch.setattr(search_module, "_batch_hits", hits)


def test_at_the_deadline_a_batch_ends_the_page_at_the_last_file_ripgrep_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-019: files with no match give no sign; the page ends at the start of the last file that matched, and the next page reads it."""
    texts = {"f0.txt": "needle\n", "f1.txt": "none\n", "f2.txt": "needle\n", "f3.txt": "none\n"}
    server, _, _ = evidence_case(tmp_path, texts)
    server = with_rg(server, tmp_path)
    reference = _pages(server, "needle", limit=200)[0]["items"]
    _fail_after_batch(monkeypatch)

    page = ok(server, "search_strings", _arguments("needle"))

    assert [item["path"] for item in page["items"]] == ["f0.txt"]
    assert page["scanned_bytes"] == len(texts["f0.txt"]) + len(texts["f1.txt"])
    assert page["page"]["next_cursor"] is not None
    monkeypatch.undo()
    rest = [item for body in _pages(server, "needle", cursor=page["page"]["next_cursor"]) for item in body["items"]]
    assert page["items"] + rest == reference


def test_a_batch_with_no_match_that_the_deadline_stops_is_read_again_from_its_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-019: nothing in it showed that any file was read; the page before it is given."""
    monkeypatch.setattr(search_module, "_DIRECT_CHUNK", 60)
    files = {"a.bin": FENCE + b"needle" + FENCE + b"x" * 100, "b.txt": "none\n", "c.txt": "none\n", "d.txt": "needle\n"}
    server, _, _ = evidence_case(tmp_path, files)
    server = with_rg(server, tmp_path)
    reference = _pages(server, "needle", limit=200)[0]["items"]
    real = search_module._batch_hits  # noqa: SLF001

    def hits(page: Any, members: list[Any], *args: Any) -> Any:  # noqa: ANN401 -- the module's own signature
        if members[0].entry.relative == "b.txt":  # b and c, which hold no match: ripgrep says nothing of either
            page.search.budget.fail()
        yield from real(page, members, *args)

    monkeypatch.setattr(search_module, "_batch_hits", hits)

    page = ok(server, "search_strings", _arguments("needle"))

    assert [item["path"] for item in page["items"]] == ["a.bin"]
    assert page["page"]["next_cursor"] is not None
    monkeypatch.undo()
    rest = [item for body in _pages(server, "needle", cursor=page["page"]["next_cursor"]) for item in body["items"]]
    assert page["items"] + rest == reference


def test_a_file_that_went_away_is_no_point_for_the_deadline_to_end_the_page_after(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-019, SRS-020: ripgrep reported the file after it, so it looks read; it was not."""
    server, _, root = evidence_case(tmp_path, {f"f{number}.txt": "needle\n" for number in range(4)})
    server = with_rg(server, tmp_path)
    _vanish_after_batch(monkeypatch, root / "f0.txt")
    _fail_after_batch(monkeypatch)

    body = error(server, "search_strings", _arguments("needle"))

    assert body["error_code"] == "E_EVIDENCE_UNREADABLE"


def test_a_batch_that_nothing_in_the_page_preceded_is_a_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-014."""
    server, _, _ = evidence_case(tmp_path, {"a.txt": "none\n", "b.txt": "none\n"})
    server = with_rg(server, tmp_path)
    _fail_after_batch(monkeypatch)

    assert error(server, "search_strings", _arguments("needle"))["error_code"] == "E_EVIDENCE_SEARCH_TIMEOUT"


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for ripgrep is a script with a shebang line")
def test_the_ripgrep_of_a_batch_is_killed_at_the_deadline_and_the_page_ends_where_it_had_got_to(tmp_path: Path) -> None:
    """SRS-014, SRS-019: it reported the second file and went silent; the first was read, the second is where the next page starts."""
    server, _, _ = evidence_case(tmp_path, {"a.txt": "none\n", "b.txt": "needle\n", "c.txt": "needle\n"})
    pidfile = tmp_path / "pid"
    fake = tmp_path / "fake-rg"
    fake.write_text(
        f"#!{sys.executable}\nimport json, os, sys, time\n"
        f"open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
        "paths = sys.argv[sys.argv.index('--') + 1:]\n"
        "sys.stdout.write(json.dumps({'type': 'begin', 'data': {'path': {'text': paths[1]}}}) + '\\n'); sys.stdout.flush()\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    server = with_rg(server, tmp_path, fake)
    server.mcp_config.mcp.evidence_access.search.timeout_seconds = 1

    page = ok(server, "search_strings", _arguments("needle"))

    assert page["items"] == []
    assert page["scanned_bytes"] == len("none\n")
    assert page["page"]["next_cursor"] is not None
    with pytest.raises(OSError, match="No such process"):
        os.kill(int(pidfile.read_text(encoding="utf-8")), 0)


# --- a regular expression over binary files read together (ADR-0188, RXB-014) -------------------------------------------------


def _binaries(*, special_names: bool = False) -> dict[str, bytes | str]:
    """Small binaries, one with a line over 1 MiB, names with a line feed and a colon, matches that hold CR and NUL, and a text file."""
    files: dict[str, bytes | str] = {}
    for number in range(6):
        files[f"a{number}.bin"] = b"\x01" + b"AB" + b"\x00\x01" + (b"xAB\r\x00z\n" if number % 2 else b"nothing\n") + b"\x01AB\x01"
    if special_names:  # not valid file names on Windows
        files["z\npart.bin"] = b"\x01A\r\x01\nAB\x01\n"
        files["colon:name.bin"] = b"\x01AB\x00\x01"
    files["long.bin"] = b"\x02" + b"q" * (1 << 20) + b"AB" + b"q" * 100 + b"\nAB\x01"
    files = {name: b"\x80\xff" + data if isinstance(data, bytes) else data for name, data in files.items()}  # invalid in UTF-8 and CP932: binary
    files["notes.txt"] = "AB at the start\nsecond AB\n"
    return files


_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="a file name with a line feed or a colon is not valid on Windows")


@pytest.mark.parametrize("special", [False, pytest.param(True, marks=_POSIX_ONLY)])
@pytest.mark.parametrize("pattern", ["AB", r"A(?s:.)", r"AB.?", r"^AB|AB$", r"\bAB"])
@pytest.mark.parametrize("limit", [1, 3, 200])
def test_a_regular_expression_over_batched_binaries_gives_the_pages_of_files_read_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pattern: str, limit: int, *, special: bool
) -> None:
    """RXB-014: items, order, cursors and ``scanned_bytes`` are those of each file read alone, whatever the length of a line."""
    server, _, _ = evidence_case(tmp_path, _binaries(special_names=special))
    server = with_rg(server, tmp_path)

    pages = _same_as_alone(monkeypatch, server, pattern, regex=True, ignore_case=False, limit=limit)

    assert sum(len(page["items"]) for page in pages) >= 3


@_POSIX_ONLY
def test_a_batch_of_binaries_names_the_file_with_a_line_feed_in_its_name_and_keeps_cr_and_nul_in_a_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RXB-014: the output is read as bytes: the path to the first NUL, the offset to ``:``, the match to the line feed."""
    server, _, _ = evidence_case(tmp_path, _binaries(special_names=True))
    server = with_rg(server, tmp_path)
    starts = _Starts(monkeypatch)

    body = ok(server, "search_strings", _arguments(r"A(?s:.)", regex=True, ignore_case=False, limit=200))

    assert starts.count < len(_binaries(special_names=True))
    paths = {item["path"] for item in body["items"]}
    assert {"z\npart.bin", "colon:name.bin", "a1.bin"} <= paths
    assert any(item["path"] == "z\npart.bin" and "A\r" in item["text"] for item in body["items"])


def test_frames_already_read_are_not_given_once_the_deadline_has_passed() -> None:
    """RXB-014: two matches arrive in one read; after the first, the deadline passes, and the second is not given."""
    read, write = os.pipe()
    os.write(write, b"p\x00" + b"1:AB\n" + b"p\x00" + b"2:AB\n")
    os.close(write)
    process = object.__new__(search_module._Ripgrep)  # noqa: SLF001 -- only the pipe and the budget are used
    process._stdout = os.fdopen(read, "rb")  # noqa: SLF001
    process._budget = SimpleNamespace(expired=False)  # noqa: SLF001
    frames = process.frames()

    assert next(frames) == (b"p", 1, b"AB")
    process._budget.expired = True  # noqa: SLF001 -- what the timer does
    assert list(frames) == []
    process._stdout.close()  # noqa: SLF001


def test_a_match_read_back_after_the_deadline_is_not_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RXB-014: the deadline comes while the second match of the first file is read back; the page is a timeout, not a success of one hit."""
    files = {"a0.bin": b"\x80\xff\x01AB\x01AB\x01", "a1.bin": b"\x80\xff\x01AB\x01"}
    server, _, _ = evidence_case(tmp_path, files)
    server = with_rg(server, tmp_path)
    started: list[Any] = []
    real_init, real_hit = search_module._Ripgrep.__init__, search_module._RegexUnit.hit  # noqa: SLF001
    calls = 0

    def init(self: Any, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401 -- the module's own signature
        real_init(self, *args, **kwargs)
        started.append(self)

    def hit(self: Any, position: int, matched_end: int) -> Any:  # noqa: ANN401 -- the module's own type
        nonlocal calls
        calls += 1
        found = real_hit(self, position, matched_end)
        if calls == 2:
            started[-1]._expire()  # noqa: SLF001 -- what the timer does
        return found

    monkeypatch.setattr(search_module._Ripgrep, "__init__", init)  # noqa: SLF001
    monkeypatch.setattr(search_module._RegexUnit, "hit", hit)  # noqa: SLF001

    body = error(server, "search_strings", _arguments("AB", regex=True, ignore_case=False, limit=1))

    assert body["error_code"] == "E_EVIDENCE_SEARCH_TIMEOUT"


@pytest.mark.parametrize("failing", ["the line of the lookahead match", "a match's context"])
def test_a_read_of_a_batched_binary_that_fails_after_the_check_is_unreadable_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """RXB-014, RXB-016: the error of a file read alone (``E_EVIDENCE_UNREADABLE`` with the artifact, the path and the reason), not an ``OSError``."""
    import errno  # noqa: PLC0415
    from pathlib import Path as _Path  # noqa: PLC0415

    files = {"a0.bin": b"\x80\xff\x01AB\x01AB\x01", "a1.bin": b"\x80\xff\x01AB\x01"}
    server, _, _ = evidence_case(tmp_path, files)
    server = with_rg(server, tmp_path)
    if failing == "a match's context":

        def read(self: Any, _at: int, _length: int) -> bytes:  # noqa: ANN401 -- the module's own type
            raise OSError(errno.EIO, "injected", str(self.entry.path))

        monkeypatch.setattr(search_module._BinaryFile, "read", read)  # noqa: SLF001
    else:
        real_bytes = _Path.read_bytes

        def read_bytes(self: _Path) -> bytes:
            import sys as _sys  # noqa: PLC0415

            if _sys._getframe(1).f_code.co_name == "_reached":  # noqa: SLF001 -- only the re-read of the lookahead line fails
                raise OSError(errno.EIO, "injected", str(self))
            return real_bytes(self)

        monkeypatch.setattr(_Path, "read_bytes", read_bytes)

    body = error(server, "search_strings", _arguments("AB", regex=True, ignore_case=False, limit=1))

    assert body["error_code"] == "E_EVIDENCE_UNREADABLE"
    assert body["details"]["artifact_id"] == ARTIFACT
    assert body["details"]["path"].endswith("a0.bin")
