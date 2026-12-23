# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``search_strings`` at its deadline (docs/mcp/06-evidence-access.md「ページングと打ち切り」, ADR-0154, SRS-014, SRS-019).

The deadline is brought on by the test, not by waiting for it: a wrapper moves the budget's deadline into the past at a chosen point, or
fails the read the way ripgrep's end does after the deadline killed it. Only the test of the process itself waits on a real timer.
"""

from __future__ import annotations

import os
import stat
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from atoami.mcp import search_strings as search_module
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, evidence_case, installed_rg, with_rg
from tests.mcp_harness import error, ok

if TYPE_CHECKING:
    from collections.abc import Callable

ARTIFACT = "file_collection-001"
pytestmark = pytest.mark.skipif(installed_rg() is None, reason="ripgrep is not installed (setup-tools install --tool rg, or set ATOAMI_RG)")

HIT = "HIT line\nfiller\n"


@pytest.fixture(autouse=True)
def _one_file_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests are of the points a page can end at when each file has its own ripgrep; the batch has its own (test_mcp_search_batch.py)."""
    monkeypatch.setattr(search_module, "_BATCH_FILES", 1)


def _arguments(pattern: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT, "pattern": pattern, **arguments}


def _search(server: Any, pattern: str, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- see _arguments
    return ok(server, "search_strings", _arguments(pattern, **arguments))


def _rest(server: Any, pattern: str, cursor: str, **arguments: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- see _arguments
    """The items of every page from ``cursor`` on."""
    items: list[dict[str, Any]] = []
    for _ in range(100):
        body = _search(server, pattern, cursor=cursor, **arguments)
        items += body["items"]
        if body["page"]["next_cursor"] is None:
            return items
        cursor = body["page"]["next_cursor"]
    pytest.fail("paging did not terminate")


def _expire_after_entries(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    """The deadline passes once ``count`` files were read, before the next one is looked at."""
    real = search_module._read_entry  # noqa: SLF001
    done = 0

    def read(page: Any, entry: Any, resume: int, skip: int = 0) -> bool:  # noqa: ANN401 -- the module's own types
        nonlocal done
        over = real(page, entry, resume, skip)
        done += 1
        if done == count:
            page.search.budget.deadline = 0.0
        return over

    monkeypatch.setattr(search_module, "_read_entry", read)


def _expire_in(monkeypatch: pytest.MonkeyPatch, name: str, call: int) -> None:
    """The ``call``-th read of the kind ``name`` finds its matches and then ends the way a ripgrep killed at the deadline does."""
    real: Callable[..., Any] = getattr(search_module, name)
    seen = 0

    def read(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- the module's own signature
        nonlocal seen
        seen += 1
        yield from real(*args, **kwargs)
        if seen == call:
            args[-1].budget.fail()

    monkeypatch.setattr(search_module, name, read)


def _files(count: int) -> dict[str, str]:
    return {f"f{n}.txt": HIT for n in range(count)}


def test_a_page_ends_at_the_start_of_the_file_the_deadline_came_before(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-019: the files read before the deadline are given, the page is short of ``limit``, and the cursor goes on at the next file."""
    context, _, _ = evidence_case(tmp_path, _files(4))
    context = with_rg(context, tmp_path)
    reference = _search(context, "HIT", limit=200)["items"]
    assert len(reference) == 4
    _expire_after_entries(monkeypatch, 2)

    page = _search(context, "HIT")

    assert [item["path"] for item in page["items"]] == ["f0.txt", "f1.txt"]
    assert page["page"]["next_cursor"] is not None
    assert page["scanned_bytes"] == 2 * len(HIT)
    monkeypatch.undo()
    assert page["items"] + _rest(context, "HIT", page["page"]["next_cursor"]) == reference


def test_the_matches_of_a_text_file_the_deadline_stopped_in_are_left_to_the_next_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-019: a text file read alone completes only at its end; what was found in it before is dropped and found again."""
    context, _, _ = evidence_case(tmp_path, _files(3))
    context = with_rg(context, tmp_path)
    reference = _search(context, "HIT", limit=200)["items"]
    _expire_in(monkeypatch, "_text_hits", 2)

    page = _search(context, "HIT")

    assert [item["path"] for item in page["items"]] == ["f0.txt"]
    assert page["scanned_bytes"] == len(HIT)
    monkeypatch.undo()
    assert page["items"] + _rest(context, "HIT", page["page"]["next_cursor"]) == reference


def test_a_page_ends_at_the_last_part_of_a_binary_file_that_was_read_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-019: the parts of the direct scan are points to stop at; the matches of the stopped part come with the next page."""
    monkeypatch.setattr(search_module, "_DIRECT_CHUNK", 50)
    blob = (b"\x00" * 30 + b"needle" + b"\x01" * 20) * 12
    context, _, _ = evidence_case(tmp_path, {"a.bin": blob})
    context = with_rg(context, tmp_path)
    reference = _search(context, "needle", limit=200)["items"]
    assert len(reference) == 12
    _expire_in(monkeypatch, "_binary_hits", 3)

    page = _search(context, "needle")

    assert page["items"] == reference[:2]
    assert page["scanned_bytes"] == 100
    assert page["page"]["next_cursor"] is not None
    monkeypatch.undo()
    assert page["items"] + _rest(context, "needle", page["page"]["next_cursor"]) == reference


@pytest.mark.parametrize("kind", ["text", "binary"])
def test_a_page_that_read_nothing_to_its_end_before_the_deadline_is_a_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """SRS-014: no point to end at, so no match is returned."""
    files = {"a.txt": HIT} if kind == "text" else {"a.bin": b"\x00needle\x01"}
    context, _, _ = evidence_case(tmp_path, files)
    context = with_rg(context, tmp_path)
    _expire_in(monkeypatch, "_text_hits" if kind == "text" else "_binary_hits", 1)

    body = error(context, "search_strings", _arguments("HIT" if kind == "text" else "needle"))

    assert body["error_code"] == "E_EVIDENCE_SEARCH_TIMEOUT"
    assert {"timeout_seconds", "scanned_bytes", "matches_found"} <= set(body["details"])


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for ripgrep is a script with a shebang line")
def test_ripgrep_is_stopped_at_the_deadline_and_the_page_ends_before_its_file(tmp_path: Path) -> None:
    """SRS-014, SRS-019: a ripgrep that does not return is killed; the file before it was read, so the page is given, not failed."""
    context, _, _ = evidence_case(tmp_path, {"a.txt": HIT, "b.txt": HIT})
    pidfile = tmp_path / "pid"
    fake = tmp_path / "fake-rg"
    fake.write_text(
        f"#!{sys.executable}\nimport os, sys, time\n"
        f"if sys.argv[-1].endswith('b.txt'):\n    open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n    sys.stdout.write('1:HIT line\\n'); sys.stdout.flush()\n    time.sleep(60)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    context = with_rg(context, tmp_path, fake)
    context.mcp_config.mcp.evidence_access.search.timeout_seconds = 1

    page = _search(context, "HIT", context=0)

    assert page["items"] == []
    assert page["scanned_bytes"] == len(HIT)
    assert page["page"]["next_cursor"] is not None
    with pytest.raises(OSError, match="No such process"):
        os.kill(int(pidfile.read_text(encoding="utf-8")), 0)


def test_an_enumeration_that_outlasts_the_deadline_and_finds_nothing_is_a_timeout_not_an_empty_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SRS-014: the listing answers to the deadline too; nothing was read to its end, so ``items: []`` would pass for "not found"."""
    context, _, _ = evidence_case(tmp_path, _files(2))
    context = with_rg(context, tmp_path)
    real_files = search_module._artifact_files  # noqa: SLF001
    listed = False

    def listing(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- the module's own signature
        nonlocal listed
        found = real_files(*args, **kwargs)
        listed = True
        return found

    class Clock:
        """The module's ``time``, a minute later once the listing is done."""

        def __getattr__(self, name: str) -> Any:  # noqa: ANN401 -- anything else of ``time``
            return getattr(time, name)

        @staticmethod
        def monotonic() -> float:
            return time.monotonic() + (60 if listed else 0)

    monkeypatch.setattr(search_module, "_artifact_files", listing)
    monkeypatch.setattr(search_module, "time", Clock())

    body = error(context, "search_strings", _arguments("HIT", glob="*.missing"))

    assert body["error_code"] == "E_EVIDENCE_SEARCH_TIMEOUT"


# --- the verification and the listing -------------------------------------------------------------------------


class _Clock:
    """The module's ``time``, a minute later once ``over`` is set: the deadline comes when the test says."""

    def __init__(self) -> None:
        self.over = False

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 -- anything else of ``time``
        return getattr(time, name)

    def monotonic(self) -> float:
        return time.monotonic() + (60 if self.over else 0)


def _two_artifacts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, _Clock]:
    """Two artifacts with no integrity table (so each is verified as a whole), a file each that matches, and the clock."""
    from tests.mcp_evidence_harness import artifact_entry, make_context, write_case, write_files  # noqa: PLC0415

    artifacts = [
        artifact_entry(f"file_collection-00{n}", "file_collection", write_files(tmp_path / "evidence" / str(n), {"a.txt": HIT, "b.txt": HIT}))
        for n in (1, 2)
    ]
    write_case(tmp_path / "cases", CASE_ID, hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": artifacts}])
    clock = _Clock()
    monkeypatch.setattr(search_module, "time", clock)
    return with_rg(make_context(tmp_path / "cases"), tmp_path), clock


def _all(server: Any, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- tool arguments are JSON
    return ok(server, "search_strings", {"case_id": CASE_ID, "host_id": HOST_ID, "pattern": "HIT", **arguments})


def test_a_whole_artifact_verification_stops_at_the_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-014: without a table the whole artifact is hashed; the deadline stops that at the next file, not after the last one."""
    from atoami.core import integrity  # noqa: PLC0415

    context, _, _ = evidence_case(tmp_path, {f"f{n}.txt": HIT for n in range(6)})
    context = with_rg(context, tmp_path)
    clock = _Clock()
    monkeypatch.setattr(search_module, "time", clock)
    real = integrity.sha256_of_file
    calls: list[str] = []

    def hashing(path: Path, check: Callable[[], None] | None = None) -> str:
        calls.append(path.name)
        clock.over = len(calls) >= 2
        return real(path, check)

    monkeypatch.setattr(integrity, "sha256_of_file", hashing)

    body = error(context, "search_strings", _arguments("HIT"))

    assert body["error_code"] == "E_EVIDENCE_SEARCH_TIMEOUT"
    assert calls == ["f0.txt", "f1.txt"]


def test_the_deadline_in_the_verification_of_the_next_artifact_ends_the_page_before_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-014/019: the first artifact was read; the next page starts at the first file of the one whose verification ran out."""
    server, clock = _two_artifacts(tmp_path, monkeypatch)
    real = search_module.verify_integrity

    def verifying(target: Any, check: Any = None) -> str:  # noqa: ANN401 -- the module's own signature
        clock.over = clock.over or target.artifact_id == "file_collection-002"
        return real(target, check)

    monkeypatch.setattr(search_module, "verify_integrity", verifying)

    first = _all(server)
    assert [(item["artifact_id"], item["path"]) for item in first["items"]] == [("file_collection-001", "a.txt"), ("file_collection-001", "b.txt")]
    assert first["page"]["next_cursor"] is not None

    clock.over = False
    monkeypatch.setattr(search_module, "verify_integrity", real)
    rest = _all(server, cursor=first["page"]["next_cursor"])
    assert [(item["artifact_id"], item["path"]) for item in rest["items"]] == [("file_collection-002", "a.txt"), ("file_collection-002", "b.txt")]
    assert rest["page"]["next_cursor"] is None


def test_the_deadline_in_the_listing_of_the_next_artifact_ends_the_page_before_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-014/019: the cursor names the artifact that was being listed, and the next page lists it again."""
    server, clock = _two_artifacts(tmp_path, monkeypatch)
    real = search_module._artifact_files  # noqa: SLF001

    def listing(target: Any, arguments: Any, budget: Any) -> Any:  # noqa: ANN401 -- the module's own signature
        clock.over = clock.over or target.artifact_id == "file_collection-002"
        return real(target, arguments, budget)

    monkeypatch.setattr(search_module, "_artifact_files", listing)
    first = _all(server)
    assert {item["artifact_id"] for item in first["items"]} == {"file_collection-001"}
    assert len(first["items"]) == 2
    assert first["page"]["next_cursor"] is not None

    clock.over = False
    monkeypatch.setattr(search_module, "_artifact_files", real)
    rest = _all(server, cursor=first["page"]["next_cursor"])
    assert [(item["artifact_id"], item["path"]) for item in rest["items"]] == [("file_collection-002", "a.txt"), ("file_collection-002", "b.txt")]
    assert rest["page"]["next_cursor"] is None


def test_the_deadline_in_the_listing_with_nothing_read_is_a_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-014: no unit was read to its end, so there is no point to end the page at."""
    server, clock = _two_artifacts(tmp_path, monkeypatch)
    real = search_module._artifact_files  # noqa: SLF001

    def listing(target: Any, arguments: Any, budget: Any) -> Any:  # noqa: ANN401 -- the module's own signature
        clock.over = True
        return real(target, arguments, budget)

    monkeypatch.setattr(search_module, "_artifact_files", listing)

    assert error(server, "search_strings", {"case_id": CASE_ID, "host_id": HOST_ID, "pattern": "HIT"})["error_code"] == "E_EVIDENCE_SEARCH_TIMEOUT"


def test_the_hash_of_one_large_file_checks_the_deadline_between_chunks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-014: the delay after the deadline is one chunk; the default (no check) hashes as before."""
    from atoami.core import integrity  # noqa: PLC0415

    file = tmp_path / "big.bin"
    file.write_bytes(b"x" * 10)
    monkeypatch.setattr(integrity, "_CHUNK", 2)
    reads = 0

    def check() -> None:
        nonlocal reads
        reads += 1
        if reads == 3:
            msg = "deadline"
            raise TimeoutError(msg)

    with pytest.raises(TimeoutError):
        integrity.sha256_of_file(file, check)

    assert reads == 3
    assert integrity.sha256_of_file(file) == integrity.sha256_of_file(file, lambda: None)


@pytest.mark.parametrize("glob", ["**/*.never", "d*/*.never", "**", "**/x/**"])
def test_the_listing_by_glob_checks_the_deadline_in_directories_with_no_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, glob: str) -> None:
    """SRS-014: ``Path.glob`` gives nothing until a file matches, so the walk is what is checked, one directory at a time."""
    context, _, _ = evidence_case(tmp_path, {f"d{number}/x.txt": HIT for number in range(12)})
    context = with_rg(context, tmp_path)
    clock = _Clock()
    monkeypatch.setattr(search_module, "time", clock)
    visited = 0
    real_scandir = os.scandir

    def scanning(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- os.scandir's own signature
        nonlocal visited
        visited += 1
        clock.over = visited >= 3
        return real_scandir(*args, **kwargs)

    monkeypatch.setattr(search_module.os, "scandir", scanning)

    body = error(context, "search_strings", _arguments("HIT", glob=glob))

    assert body["error_code"] == "E_EVIDENCE_SEARCH_TIMEOUT"
    assert visited == 3


def _glob_files(root: Path, glob: str) -> set[str]:
    budget = search_module._Budget(deadline=time.monotonic() + 3600, timeout_seconds=1)  # noqa: SLF001
    segments = search_module._segments(glob)  # noqa: SLF001
    return {
        found.relative_to(root).as_posix()
        for found in search_module._globbed(root, segments, budget)
        if found.is_file()  # noqa: SLF001
    }


@pytest.mark.parametrize(
    "glob",
    [
        "*.txt",
        "**/*.txt",
        "d*/*.txt",
        "d1/**/*.log",
        "**/n?.txt",
        "d[12]/*",
        "**/sub/**/*.txt",
        "*",
        "d1/b.txt",
        "d2/sub/deep/*.txt",
        "*.txt/",
        "**/",
        "d1/",
    ],
)
def test_the_files_a_glob_names_are_those_pathlib_names(tmp_path: Path, glob: str) -> None:
    """The matching done here, to check the deadline while walking, agrees with ``Path.glob`` on files."""
    from tests.mcp_evidence_harness import write_files  # noqa: PLC0415

    names = ["a.txt", "d1/b.txt", "d1/n1.txt", "d1/x/c.log", "d2/sub/deep/e.txt", "d2/n2.txt", "d3/.hidden.txt", ".top.txt"]
    root = write_files(tmp_path / "root", dict.fromkeys(names, "x"))
    assert _glob_files(root, glob) == {file.relative_to(root).as_posix() for file in root.glob(glob) if file.is_file()}


def test_a_trailing_double_star_names_every_file_below_on_any_python(tmp_path: Path) -> None:
    """``Path.glob`` differs here (3.12 lists directories only, 3.13 files too); the listing names the files, as 3.13 does."""
    from tests.mcp_evidence_harness import write_files  # noqa: PLC0415

    root = write_files(tmp_path / "root", dict.fromkeys(["a.txt", "d1/b.txt", "d1/x/c.log", "d2/.hidden"], "x"))
    assert _glob_files(root, "**") == {"a.txt", "d1/b.txt", "d1/x/c.log", "d2/.hidden"}
    assert _glob_files(root, "d1/**") == {"d1/b.txt", "d1/x/c.log"}


def test_a_glob_does_not_enter_a_directory_it_does_not_lead_to(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-014: ``*.txt`` names the top level only, so an unreadable directory elsewhere is no concern of it."""
    from tests.mcp_evidence_harness import write_files  # noqa: PLC0415

    root = write_files(tmp_path / "root", {"good.txt": "x", "other/private/p.txt": "x"})
    real_scandir = os.scandir
    listed: list[str] = []

    def scanning(path: Any) -> Any:  # noqa: ANN401 -- os.scandir's own signature
        listed.append(Path(path).name)
        if Path(path).name == "private":
            raise PermissionError
        return real_scandir(path)

    monkeypatch.setattr(search_module.os, "scandir", scanning)

    assert _glob_files(root, "*.txt") == {"good.txt"}
    assert "other" not in listed
    assert _glob_files(root, "other/private/*.txt") == set()  # a directory that cannot be listed is passed over, as Path.glob does


def test_a_glob_that_names_a_link_to_a_directory_follows_it(tmp_path: Path) -> None:
    """06章: a link inside the artifact is followed where the glob names it, and the file is then reported under its real name."""
    from tests.mcp_evidence_harness import write_files  # noqa: PLC0415

    root = write_files(tmp_path / "root", {"real/hit.txt": "x"})
    try:
        (root / "alias").symlink_to(root / "real", target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links cannot be made here")
    assert _glob_files(root, "alias/*.txt") == {"alias/hit.txt"}  # the caller maps it to its real name (real/hit.txt)
    assert _glob_files(root, "**/*.txt") == {"real/hit.txt"}  # ``**`` does not enter the link


# --- SRS-021: scanned_string_bytes at the deadline -------------------------------------------------------


def test_a_page_ended_by_the_deadline_counts_the_strings_up_to_its_last_completed_tsv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SRS-021: the TSV the deadline came in is left to the next page, with its bytes; the pages still add up to the one-page value."""
    from tests.test_mcp_search_strings import _case, _context, _store  # noqa: PLC0415 -- the memory store helpers live there

    cases = tmp_path / "cases"
    case_dir = _case(cases)
    lines = [(offset, "ASCII", f"needle{offset}") for offset in range(0, 100, 10)]
    _store(case_dir, "WS01", "mem-001", {"a.raw": lines, "b.raw": lines, "c.raw": lines})
    context = _context(cases, tmp_path)
    query = {"case_id": "IR-1", "host_id": "WS01", "artifact_id": "mem-001", "pattern": "needle"}
    whole = ok(context, "search_strings", {**query, "limit": 200})
    one_file = whole["scanned_string_bytes"] // 3
    assert whole["scanned_string_bytes"] == 3 * one_file > 0
    _expire_after_entries(monkeypatch, 2)

    page = ok(context, "search_strings", query)

    assert page["scanned_string_bytes"] == 2 * one_file  # a.raw and b.raw were read to their end; c.raw was not started
    assert page["scanned_bytes"] == 0
    assert page["page"]["next_cursor"] is not None
    monkeypatch.undo()
    rest = ok(context, "search_strings", {**query, "cursor": page["page"]["next_cursor"]})
    assert page["scanned_string_bytes"] + rest["scanned_string_bytes"] == whole["scanned_string_bytes"]
