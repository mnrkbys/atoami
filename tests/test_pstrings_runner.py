# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""PstringsRunner and the binary_strings store (BST-001 to BST-007, BST-009, BST-019; docs/design/14-quality-and-ops.md 14.24).

pstrings is replaced by a script that writes the TSV the real tool writes (``tests/fake_tool.py``), so the argv, the check of the
TSV, its publication and the rows are exercised without the tool. BST-009 (a changed file is refused before any scan) is the
scheduler's own check of the artifact's hash and is covered with the other scheduler integrity tests.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from atoami.config import PstringsOptions, RunnerConfig
from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE
from atoami.runners.strings.pstrings import PstringsRunner
from atoami.vocabulary import ArtifactType, HostOS
from tests.fake_tool import patch_tool_launch

RUNNER_NAME = "atoami.runners.strings.pstrings.PstringsRunner"
CAPABILITY = "binary_strings"
# Any existing file: the runner only checks the executable is there, and the launch itself is faked.
TOOL = Path(__file__)


def _line(offset: int, encoding: str, string: str) -> str:
    return f"{offset:020d}\t{encoding}\t{string}\n"


def _context(tmp_path: Path, *, jobs: int = 4, timeout: float = 3600.0, swap_files: dict[str, str] | None = None) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="memory_dir-001",
        artifact_type=ArtifactType.MEMORY_DIR,
        capability=CAPABILITY,
        output_dir=tmp_path / "out",
        runner_config=RunnerConfig(**{"class": RUNNER_NAME, "os": [HostOS.WINDOWS], "pstrings": PstringsOptions(jobs=jobs, timeout_seconds=timeout)}),
        swap_files=swap_files,
    )


def _memory_dir(tmp_path: Path, *names: str) -> Path:
    directory = tmp_path / "mem"
    directory.mkdir(exist_ok=True)
    for name in names:
        (directory / name).write_bytes(b"x")
    return directory


class _FakePstrings:
    """Stands in for pstrings: writes ``outputs[<scanned file name>]`` to the ``-o`` path and records each argv."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, outputs: dict[str, str | bytes]) -> None:
        self.outputs = outputs
        self.argv: list[list[str]] = []
        self.temp_dir_existed: list[bool] = []
        patch_tool_launch(monkeypatch, self._launch)

    def _launch(self, command: list[str], _stdout: object) -> tuple[int, str, str]:
        self.argv.append(command)
        raw = Path(command[command.index("-o") + 1])
        self.temp_dir_existed.append(Path(command[command.index("--temp-dir") + 1]).is_dir())
        content = self.outputs[Path(command[-1]).name]
        raw.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return 0, "", ""


def _capability_dir(tmp_path: Path) -> Path:
    return tmp_path / "out" / CAPABILITY


def _run(tmp_path: Path, artifact: Path, *, context: RunContext | None = None) -> Path:
    return PstringsRunner().run(context=context or _context(tmp_path), tool_path=TOOL, artifact_path=artifact)


def _rows(db_path: Path) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute("SELECT file, raw_file, raw_size, string_count FROM records ORDER BY id").fetchall()


def _published(tmp_path: Path) -> list[str]:
    raw_dir = _capability_dir(tmp_path) / "raw" / "pstrings"
    return sorted(path.name for path in raw_dir.iterdir()) if raw_dir.is_dir() else []


def test_dispatch_names_the_tool_and_leaves_the_raw_output_to_the_runner() -> None:
    spec = RUNNER_DISPATCH_TABLE[RUNNER_NAME]

    # The TSVs carry a name of their own each run, so nothing of them is cleared by the scheduler before it runs.
    assert (spec.required_tool_key, spec.raw_output_paths) == ("pstrings", ())
    assert PstringsRunner.supported_artifact_types == (ArtifactType.MEMORY_DIR,)
    assert PstringsRunner.runner_version == 5


def test_the_image_then_the_page_files_are_scanned_once_each_with_the_fixed_argv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BST-001: .vmsn, .vmss and hiberfil.sys are not scanned; a page file under another name is, when metadata.swap_files names it."""
    artifact = _memory_dir(tmp_path, "snap.vmem", "snap.vmsn", "snap.vmss", "hiberfil.sys", "swapfile.sys", "pagefile.sys", "pagefile_d.sys")
    fake = _FakePstrings(monkeypatch, dict.fromkeys(("snap.vmem", "swapfile.sys", "pagefile.sys", "pagefile_d.sys"), ""))
    context = _context(tmp_path, jobs=3, swap_files={"D:\\pagefile.sys": "pagefile_d.sys"})

    _run(tmp_path, artifact, context=context)

    temp_dir = _capability_dir(tmp_path) / "_tmp"
    assert [Path(argv[-1]).name for argv in fake.argv] == ["snap.vmem", "pagefile.sys", "pagefile_d.sys", "swapfile.sys"]
    assert fake.argv[0] == [
        str(TOOL),
        "-e",
        "ascii,utf16le-ascii",
        "--line-ending",
        "lf",
        "-j",
        "3",
        "--temp-dir",
        str(temp_dir),
        "-o",
        str(temp_dir / "01-snap.vmem.tsv"),
        str(artifact / "snap.vmem"),
    ]


def test_a_row_per_scanned_file_names_its_tsv_its_size_and_its_string_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BST-002: a file with no string still has its row, and the TSV the row points at is where the context says."""
    artifact = _memory_dir(tmp_path, "mem.raw", "pagefile.sys", "swapfile.sys")
    image = _line(0x1E407D4DA, "UTF16LE", "193a1820-d9ac-4997-8c55-be817523f6aa") + _line(0x1E407D4DB, "ASCII", "a\tb\t c")
    pagefile = _line(4096, "ASCII", "page 日本語")
    _FakePstrings(monkeypatch, {"mem.raw": image, "pagefile.sys": pagefile, "swapfile.sys": ""})
    context = _context(tmp_path)

    db_path = _run(tmp_path, artifact, context=context)

    rows = _rows(db_path)
    capability_dir = _capability_dir(tmp_path)
    assert [(file, size, count) for file, _raw, size, count in rows] == [
        ("mem.raw", len(image.encode()), 2),
        ("pagefile.sys", len(pagefile.encode()), 1),
        ("swapfile.sys", 0, 0),
    ]
    for (file, raw_file, size, _count), number in zip(rows, ("01", "02", "03"), strict=True):
        assert re.fullmatch(rf"raw/pstrings/{number}-{re.escape(file)}\.\d{{8}}T\d{{6}}Z-\d+-[0-9a-f]{{8}}\.tsv", raw_file)
        assert (capability_dir / raw_file).stat().st_size == size
    assert context.raw_output_paths == [raw_file for _file, raw_file, _size, _count in rows]
    assert context.record_count == 3
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT DISTINCT _source, _host_id, _artifact_id, action FROM records").fetchall() == [
            (RUNNER_NAME, "host-1", "memory_dir-001", None),
        ]
    # The compatibility JSON is written like any other capability's: its rows are the files.
    exported = json.loads((capability_dir / "normalized.json").read_text(encoding="utf-8"))
    assert [row["file"] for row in exported] == ["mem.raw", "pagefile.sys", "swapfile.sys"]


_VALID = _line(10, "ASCII", "kept") + _line(20, "UTF16LE", "kept too")


@pytest.mark.parametrize(
    ("content", "line"),
    [
        (b"\n", 1),
        (b"00000000000000000001\tASCII\n", 1),
        (b"0000000000000000000x\tASCII\tabc\n", 1),
        (b"1\tASCII\tabc\n", 1),
        (b"000000000000000000001\tASCII\tabc\n", 1),
        (b"00000000000000000001\tUTF8\tabc\n", 1),
        (b"00000000000000000001\tascii\tabc\n", 1),
        (b"00000000000000000001\tASCII\tabc\n00000000000000000002\tASCII\t\xff\xfe\n", 2),
        (_line(20, "ASCII", "b").encode() + _line(10, "ASCII", "a").encode(), 2),
    ],
    ids=[
        "newline-only",
        "one-tab",
        "offset-not-digits",
        "offset-too-short",
        "offset-too-long",
        "unknown-encoding",
        "encoding-in-lower-case",
        "invalid-utf8",
        "offset-decreases",
    ],
)
def test_a_broken_tsv_fails_the_task_and_the_last_rows_and_tsv_stay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes, line: int
) -> None:
    """BST-003: nothing of the failed run is stored or left in ``raw/``; the earlier rows still point at the earlier TSV."""
    artifact = _memory_dir(tmp_path, "mem.raw")
    outputs: dict[str, str | bytes] = {"mem.raw": _VALID}
    _FakePstrings(monkeypatch, outputs)
    db_path = _run(tmp_path, artifact)
    before_rows, before_files = _rows(db_path), _published(tmp_path)
    tsv_before = (_capability_dir(tmp_path) / before_rows[0][1]).read_bytes()
    outputs["mem.raw"] = content

    with pytest.raises(ValueError, match=rf"^E_PARSE_FAILED: 01-mem\.raw\.tsv line {line}:"):
        _run(tmp_path, artifact)

    assert _rows(db_path) == before_rows
    assert _published(tmp_path) == before_files
    assert (_capability_dir(tmp_path) / before_rows[0][1]).read_bytes() == tsv_before


def test_the_same_offset_with_another_encoding_and_a_missing_last_newline_are_taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BST-003: the last case of the table is accepted."""
    artifact = _memory_dir(tmp_path, "mem.raw")
    _FakePstrings(monkeypatch, {"mem.raw": _line(10, "ASCII", "abcd") + _line(10, "UTF16LE", "abcd").rstrip("\n")})

    assert [row[3] for row in _rows(_run(tmp_path, artifact))] == [2]


def test_a_tsv_whose_lines_end_in_crlf_passes_the_check_and_is_published_byte_for_byte(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BST-022: the Windows build ends every line in ``\\r\\n``; the check takes the line ends off and the Runner publishes the TSV as written (ADR-0090)."""
    artifact = _memory_dir(tmp_path, "mem.raw")
    crlf = (_line(1, "ASCII", "abcd") + _line(2, "UTF16LE", "e\tf")).replace("\n", "\r\n")
    _FakePstrings(monkeypatch, {"mem.raw": crlf})

    db_path = _run(tmp_path, artifact)

    (file, raw_file, raw_size, string_count) = _rows(db_path)[0]
    published = _capability_dir(tmp_path) / raw_file
    assert (file, raw_size, string_count) == ("mem.raw", published.stat().st_size, 2)
    assert published.read_bytes() == crlf.encode("utf-8")


def test_a_tsv_that_is_reordered_but_as_large_as_before_is_still_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BST-006: a size check could not tell offsets [10, 20] from [20, 10]; the check of the order does."""
    artifact = _memory_dir(tmp_path, "mem.raw")
    outputs: dict[str, str | bytes] = {"mem.raw": _line(10, "ASCII", "abcd") + _line(20, "ASCII", "abcd")}
    _FakePstrings(monkeypatch, outputs)
    db_path = _run(tmp_path, artifact)
    before = (_rows(db_path), _published(tmp_path))
    outputs["mem.raw"] = _line(20, "ASCII", "abcd") + _line(10, "ASCII", "abcd")

    with pytest.raises(ValueError, match="^E_PARSE_FAILED"):
        _run(tmp_path, artifact)

    assert (_rows(db_path), _published(tmp_path)) == before


@pytest.mark.parametrize("outcome", ["success", "tool-failure", "parse-failure"])
def test_the_temporary_directory_is_under_the_capability_and_is_gone_afterwards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    """BST-004."""
    artifact = _memory_dir(tmp_path, "mem.raw")
    fake = _FakePstrings(monkeypatch, {"mem.raw": "broken" if outcome == "parse-failure" else _line(1, "ASCII", "abcd")})
    if outcome == "tool-failure":
        patch_tool_launch(monkeypatch, lambda *_args: (2, "", "pstrings failed"))
    stale = _capability_dir(tmp_path) / "_tmp" / "stale"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"left by a killed run")

    try:
        _run(tmp_path, artifact)
    except (RuntimeError, ValueError):
        assert outcome != "success"

    assert not (_capability_dir(tmp_path) / "_tmp").exists()
    if outcome != "tool-failure":
        assert fake.temp_dir_existed == [True], "the directory exists, and is empty, while pstrings runs"


def test_the_configured_timeout_is_passed_for_each_file_and_a_timeout_stores_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BST-005: tool_exec stops the tool and raises E_TOOL_TIMEOUT (tests/test_tool_exec.py); the runner passes the value and stores nothing."""
    artifact = _memory_dir(tmp_path, "mem.raw", "pagefile.sys")
    _FakePstrings(monkeypatch, {"mem.raw": _line(1, "ASCII", "abcd"), "pagefile.sys": ""})
    seen: list[float | None] = []

    def _timing_out(command: list[str], *, tool_name: str, timeout_seconds: float | None = None) -> None:
        del command
        seen.append(timeout_seconds)
        msg = f"E_TOOL_TIMEOUT: {tool_name} exceeded {timeout_seconds}s"
        raise RuntimeError(msg)

    monkeypatch.setattr("atoami.runners.strings.pstrings.run_tool", _timing_out)

    with pytest.raises(RuntimeError, match="^E_TOOL_TIMEOUT"):
        _run(tmp_path, artifact, context=_context(tmp_path, timeout=12.5))

    assert seen == [12.5]
    assert not (_capability_dir(tmp_path) / "normalized.sqlite").exists()
    assert _published(tmp_path) == []


def test_a_successful_rerun_publishes_new_tsvs_and_lets_the_earlier_ones_go(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BST-006: the rows point at a name no earlier run used, and the earlier TSV is gone once they do."""
    artifact = _memory_dir(tmp_path, "mem.raw")
    outputs: dict[str, str | bytes] = {"mem.raw": _VALID}
    _FakePstrings(monkeypatch, outputs)
    db_path = _run(tmp_path, artifact)
    first = _rows(db_path)[0][1]
    outputs["mem.raw"] = _line(5, "ASCII", "another")

    # The same process, within the same second: the name must still differ.
    _run(tmp_path, artifact)

    second = _rows(db_path)[0][1]
    assert second != first
    assert _published(tmp_path) == [Path(second).name]
    assert (_capability_dir(tmp_path) / second).read_text(encoding="utf-8") == _line(5, "ASCII", "another")


def test_a_run_that_fails_before_its_commit_takes_its_published_tsvs_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BST-006: the failure of the commit itself, after the TSVs were published for it."""
    artifact = _memory_dir(tmp_path, "mem.raw", "pagefile.sys")
    outputs: dict[str, str | bytes] = {"mem.raw": _VALID, "pagefile.sys": _VALID}
    _FakePstrings(monkeypatch, outputs)
    db_path = _run(tmp_path, artifact)
    before = (_rows(db_path), _published(tmp_path))

    def failing_commit(*_args: object, incoming: Any, **_kwargs: object) -> None:  # noqa: ANN401 -- BaseRunner's own keywords
        for _ in incoming:  # the rows are consumed, and the TSVs published after the last of them
            pass
        msg = "E_NORMALIZED_WRITE_FAILED: the commit failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(BaseRunner, "_merge_records", failing_commit)
    with pytest.raises(RuntimeError, match="E_NORMALIZED_WRITE_FAILED"):
        _run(tmp_path, artifact)
    monkeypatch.undo()

    assert (_rows(db_path), _published(tmp_path)) == before


def test_a_failure_after_the_commit_leaves_the_new_tsvs_that_the_committed_rows_point_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BST-007: the compatibility JSON fails after the commit; the new TSV stays, the earlier one is already gone."""
    artifact = _memory_dir(tmp_path, "mem.raw")
    outputs: dict[str, str | bytes] = {"mem.raw": _VALID}
    _FakePstrings(monkeypatch, outputs)
    db_path = _run(tmp_path, artifact)
    first = _rows(db_path)[0][1]
    outputs["mem.raw"] = _line(5, "ASCII", "another")

    def failing_export(*_args: object, **_kwargs: object) -> None:
        msg = "E_NORMALIZED_EXPORT_FAILED: the compatibility JSON could not be written"
        raise RuntimeError(msg)

    monkeypatch.setattr(BaseRunner, "export_db_to_json", failing_export)
    with pytest.raises(RuntimeError, match="E_NORMALIZED_EXPORT_FAILED"):
        _run(tmp_path, artifact)

    (row,) = _rows(db_path)
    assert row[1] != first
    assert _published(tmp_path) == [Path(row[1]).name]


def test_a_tsv_no_committed_row_points_at_is_removed_at_the_start_of_the_next_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BST-006: a run killed after its commit and before it removed the earlier TSV leaves one behind."""
    artifact = _memory_dir(tmp_path, "mem.raw")
    _FakePstrings(monkeypatch, {"mem.raw": _VALID})
    db_path = _run(tmp_path, artifact)
    stray = _capability_dir(tmp_path) / "raw" / "pstrings" / "01-mem.raw.20200101T000000Z-1.tsv"
    stray.write_bytes(b"left by a killed run")

    _run(tmp_path, artifact)

    assert _published(tmp_path) == [Path(_rows(db_path)[0][1]).name]


def test_nothing_is_removed_when_the_store_cannot_be_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A store the runner cannot read says nothing about which TSVs are in use, so no TSV is deleted for it."""
    artifact = _memory_dir(tmp_path, "mem.raw")
    _FakePstrings(monkeypatch, {"mem.raw": _VALID})
    db_path = _run(tmp_path, artifact)
    db_path.write_bytes(b"this is not a database")
    stray = _capability_dir(tmp_path) / "raw" / "pstrings" / "01-mem.raw.20200101T000000Z-1.tsv"
    stray.write_bytes(b"x")

    with pytest.raises(RuntimeError):
        _run(tmp_path, artifact)

    assert stray.exists()


def test_a_dense_input_completes_and_the_tsv_is_about_six_times_the_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BST-019: ``ABCD`` and a NUL repeated is one string per five bytes, the worst case 8章「ディスクの使用量」names."""
    artifact = _memory_dir(tmp_path, "mem.raw")
    strings = 20_000
    (artifact / "mem.raw").write_bytes(b"ABCD\x00" * strings)
    content = "".join(_line(index * 5, "ASCII", "ABCD") for index in range(strings))
    _FakePstrings(monkeypatch, {"mem.raw": content})

    ((_file, raw_file, raw_size, count),) = _rows(_run(tmp_path, artifact))

    assert count == strings
    assert (_capability_dir(tmp_path) / raw_file).stat().st_size == raw_size
    assert 6.0 <= raw_size / (strings * 5) <= 6.8
    assert not (_capability_dir(tmp_path) / "_tmp").exists()


def test_other_artifact_types_and_an_ambiguous_image_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _FakePstrings(monkeypatch, {})
    context = _context(tmp_path)
    context.artifact_type = ArtifactType.EVTX_DIR
    with pytest.raises(ValueError, match="^E_INPUT_UNSUPPORTED_TYPE"):
        _run(tmp_path, _memory_dir(tmp_path, "a.raw"), context=context)

    two_images = tmp_path / "two"
    two_images.mkdir()
    (two_images / "a.raw").write_bytes(b"x")
    (two_images / "b.raw").write_bytes(b"x")
    with pytest.raises(ValueError, match="^E_INPUT_AMBIGUOUS_MEMORY_IMAGE"):
        _run(tmp_path, two_images)

    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(FileNotFoundError, match="^E_INPUT_NOT_FOUND"):
        _run(tmp_path, empty)


def test_a_store_of_the_earlier_layout_with_its_fts_index_is_replaced_not_converted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A row per string and an FTS5 index of them (ADR-0085/0086's layout) would stay in the file, with its space, if converted."""
    artifact = _memory_dir(tmp_path, "mem.raw")
    db_path = _capability_dir(tmp_path) / "normalized.sqlite"
    db_path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "CREATE TABLE records (id INTEGER PRIMARY KEY, _host_id TEXT, _artifact_id TEXT, _source TEXT, action TEXT, "
            "file TEXT, file_offset INTEGER, encoding TEXT, string TEXT)"
        )
        conn.executemany(
            "INSERT INTO records (file, file_offset, encoding, string) VALUES ('mem.raw', ?, 'ASCII', ?)",
            [(index, f"old {index}") for index in range(500)],
        )
        conn.execute(
            "CREATE VIRTUAL TABLE records_fts USING fts5(string, content='records', content_rowid='id', tokenize='trigram case_sensitive 0')"
        )
        conn.execute("INSERT INTO records_fts(records_fts) VALUES('rebuild')")
        conn.commit()
    stray = _capability_dir(tmp_path) / "raw" / "pstrings" / "01-mem.raw.tsv"
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"the earlier layout's TSV, named by no row")
    _FakePstrings(monkeypatch, {"mem.raw": _VALID})

    _run(tmp_path, artifact)

    with closing(sqlite3.connect(db_path)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        columns = [row[1] for row in conn.execute("PRAGMA table_info(records)")]
    assert not any(name.startswith("records_fts") for name in tables)
    assert "raw_file" in columns
    assert "string" not in columns
    assert [row[0] for row in _rows(db_path)] == ["mem.raw"]
    assert _published(tmp_path) == [Path(_rows(db_path)[0][1]).name]


def test_a_store_of_the_earlier_layout_that_cannot_be_removed_fails_the_task_and_leaves_its_journals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A main file that is still there may depend on the frames of its WAL: nothing else is deleted when it cannot go."""
    artifact = _memory_dir(tmp_path, "mem.raw")
    db_path = _capability_dir(tmp_path) / "normalized.sqlite"
    db_path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, _source TEXT, file TEXT, file_offset INTEGER, encoding TEXT, string TEXT)")
        conn.commit()
    wal, shm = db_path.with_name("normalized.sqlite-wal"), db_path.with_name("normalized.sqlite-shm")
    wal.write_bytes(b"frames")
    shm.write_bytes(b"index")
    _FakePstrings(monkeypatch, {"mem.raw": _VALID})
    attempts: list[str] = []
    real_unlink = Path.unlink

    def unlink(self: Path, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401 -- Path.unlink's own signature
        attempts.append(self.name)
        if self == db_path:
            msg = "access denied"
            raise PermissionError(msg)
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    with pytest.raises(RuntimeError, match="^E_NORMALIZED_WRITE_FAILED: the store of the earlier layout could not be removed"):
        _run(tmp_path, artifact)
    monkeypatch.undo()

    assert wal.exists()
    assert shm.exists()
    assert db_path.exists()
    assert "normalized.sqlite-wal" not in attempts
    assert "normalized.sqlite-shm" not in attempts


@pytest.mark.parametrize("name", ["Memory-03:00.raw", "a\\b.raw", "with\nnewline.raw", "日本語 イメージ.raw", 'q"s*t?<u>|v.raw'])
def test_a_file_name_a_cleanup_would_refuse_is_published_under_a_name_it_accepts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """The published name is cleaned of what a cleanup's path rules refuse, so a cleanup can always delete the TSV; the row keeps the real name."""
    from atoami.core.orphan_cleanup import _deletion_target  # noqa: PLC0415 -- the rule the name must satisfy

    artifact = _memory_dir(tmp_path)
    try:
        (artifact / name).write_bytes(b"x")
    except OSError:
        pytest.skip("this file system cannot hold that file name")
    if name not in {path.name for path in artifact.iterdir()}:
        # NTFS reads the colon as an alternate data stream of "Memory-03", so the write succeeds
        # without the name ever appearing in the directory.
        pytest.skip("this file system cannot hold that file name")
    _FakePstrings(monkeypatch, {name: _VALID})

    ((file, raw_file, _size, _count),) = _rows(_run(tmp_path, artifact))

    assert file == name
    target, reason = _deletion_target(_capability_dir(tmp_path), raw_file)
    assert target is not None, reason
    assert target.is_file()
