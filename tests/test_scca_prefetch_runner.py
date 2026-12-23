# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""SccaPrefetchRunner: the prefetch_execution columns read straight from ``.pf`` files.

There is no real Prefetch sample in the repository, so every input is synthesized by
``tests/synthetic_prefetch.py`` from the layouts PECmd's reader uses. Expected values are
the ones PECmd would emit for the same bytes (docs/design/10-normalized-schema.md
「SccaPrefetchRunner」).
"""

from __future__ import annotations

import io
import json
import struct
import tracemalloc
from pathlib import Path

import pytest

from atoami.config import load_runtime_config
from atoami.core.case import canonicalize_case_request
from atoami.core.failure import classify_runner_failure
from atoami.core.resolver import resolve_case_tasks
from atoami.runners.base import RunContext
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE, runner_accepted_artifact_types
from atoami.runners.prefetch._scca_reader import PrefetchReadError, parse_prefetch
from atoami.runners.prefetch.scca import SccaPrefetchRunner
from atoami.vocabulary import ArtifactType, HostOS
from tests.synthetic_prefetch import Prefetch, Volume, build, compress_mam

RUNNER_NAME = "atoami.runners.prefetch.scca.SccaPrefetchRunner"
PECMD_NAME = "atoami.runners.prefetch.pecmd.PECmdRunner"

SYSTEM_VOLUME = "\\VOLUME{01dcea16f3c49a73-cef3d9c2}"
USB_VOLUME = "\\VOLUME{0000000000000000-0a59f263}"
#: 2026-06-09T02:04:15.7483495Z and 2026-06-01T00:00:00Z as FILETIMEs; the seventh digit is dropped.
LAST_RUN = 134_254_442_557_483_495
EARLIER_RUN = 134_247_456_000_000_000
#: 2026-05-22T18:15:21.4200435Z
VOLUME_CREATED = 134_239_473_214_200_435


def _sample(version: int = 30, **overrides: object) -> Prefetch:
    fields: dict[str, object] = {
        "version": version,
        "executable": "CMD.EXE",
        "path_hash": 0x0ABCD123,
        "run_times": [LAST_RUN, EARLIER_RUN],
        "run_count": 5,
        "filenames": [f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\KERNEL32.DLL", f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\CMD.EXE"],
        "volumes": [
            Volume(SYSTEM_VOLUME, 0xCEF3D9C2, VOLUME_CREATED, [f"{SYSTEM_VOLUME}\\WINDOWS", f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32"]),
            Volume(USB_VOLUME, 0x0A59F263, 0, [f"{USB_VOLUME}\\TOOLS"]),
        ],
    }
    fields.update(overrides)
    return Prefetch(**fields)


def _context(tmp_path: Path, artifact_type: ArtifactType = ArtifactType.PREFETCH_DIR) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="pf-001",
        artifact_type=artifact_type,
        capability="prefetch_execution",
        output_dir=tmp_path / "out",
    )


def _run(tmp_path: Path, files: dict[str, bytes]) -> tuple[RunContext, list[dict[str, object]]]:
    """Run the runner over a prefetch_dir holding ``files``; return its context and rows."""
    prefetch_dir = tmp_path / "Prefetch"
    for name, data in files.items():
        path = prefetch_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    prefetch_dir.mkdir(exist_ok=True)
    context = _context(tmp_path)
    db_path = SccaPrefetchRunner().run(context=context, tool_path=None, artifact_path=prefetch_dir)
    json_path = tmp_path / "readback.json"
    SccaPrefetchRunner.export_db_to_json(db_path=db_path, json_path=json_path)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _raw_lines(tmp_path: Path) -> list[dict[str, object]]:
    raw = tmp_path / "out" / "prefetch_execution" / "raw" / "scca" / "prefetch.jsonl"
    return [json.loads(line) for line in raw.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize(
    ("version", "compressed", "expected_times", "expected_version"),
    [
        (17, False, ["2026-06-09T02:04:15.748349Z"], "Windows XP or Windows Server 2003"),
        (23, False, ["2026-06-09T02:04:15.748349Z"], "Windows Vista or Windows 7"),
        (26, False, ["2026-06-09T02:04:15.748349Z", "2026-06-01T00:00:00.000000Z"], "Windows 8.0, Windows 8.1, or Windows Server 2012(R2)"),
        (30, False, ["2026-06-09T02:04:15.748349Z", "2026-06-01T00:00:00.000000Z"], "Windows 10 or Windows 11"),
        (30, True, ["2026-06-09T02:04:15.748349Z", "2026-06-01T00:00:00.000000Z"], "Windows 10 or Windows 11"),
        (31, True, ["2026-06-09T02:04:15.748349Z", "2026-06-01T00:00:00.000000Z"], "Windows 11"),
    ],
)
def test_every_format_version_fills_the_pecmd_columns(
    tmp_path: Path,
    version: int,
    *,
    compressed: bool,
    expected_times: list[str],
    expected_version: str,
) -> None:
    """10.4「SccaPrefetchRunner」: the same columns, in PECmd's own notation where it has one.

    Versions 17 and 23 hold one run time; 26 and later hold eight slots, of which the
    zero ones are "never written".
    """
    data = build(_sample(version))
    if compressed:
        data = compress_mam(data)

    context, rows = _run(tmp_path, {"CMD.EXE-0ABCD123.pf": data})

    assert context.warnings == []
    assert sorted(row["timestamp"] for row in rows) == sorted(expected_times)
    assert {row["action"] for row in rows} == {"EXECUTE"}
    row = rows[0]
    assert row["_source"] == RUNNER_NAME
    assert row["executable_name"] == "CMD.EXE"
    # PECmd prints the hash with ToString("X"): upper case, no zero padding.
    assert row["pf_hash"] == "ABCD123"
    assert row["size"] == len(build(_sample(version)))
    assert row["run_count"] == 5
    assert row["source_file"] == "CMD.EXE-0ABCD123.pf"
    assert row["files_loaded"] == [f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\KERNEL32.DLL", f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\CMD.EXE"]
    assert row["detected_full_path"] == f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\CMD.EXE"
    # The synthetic 0x0ABCD123 is not the hash of any path the candidate could have been made
    # from, so the chosen path is stored without being confirmed (ADR-0113).
    assert row["details"] == {"Version": expected_version, "full_path_validated": False}


def test_every_volume_and_its_directories_are_kept_in_file_order(tmp_path: Path) -> None:
    """10.4: all volumes, not PECmd's first two; each volume's directories stay separate.

    PECmd joins each volume's list with ", " but concatenates the volumes with nothing,
    fusing the last directory of one with the first of the next. FILETIME 0 is null on
    every volume, where PECmd blanks it on Volume0 only.
    """
    third = Volume("\\VOLUME{0000000000000000-8612e502}", 0x8612E502, VOLUME_CREATED, [])
    _, rows = _run(tmp_path, {"A.pf": build(_sample(volumes=[*_sample().volumes, third]))})

    row = rows[0]
    assert row["volumes"] == [
        {"serial": "CEF3D9C2", "name": SYSTEM_VOLUME, "created": "2026-05-22T18:15:21.420043Z"},
        # Serials follow the hash notation too: 0x0A59F263 is "A59F263".
        {"serial": "A59F263", "name": USB_VOLUME, "created": None},
        {"serial": "8612E502", "name": "\\VOLUME{0000000000000000-8612e502}", "created": "2026-05-22T18:15:21.420043Z"},
    ]
    assert row["directories"] == [f"{SYSTEM_VOLUME}\\WINDOWS", f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32", f"{USB_VOLUME}\\TOOLS"]
    assert "Note" not in row["details"]


def test_a_version_17_file_fills_every_column_as_pecmd_and_libscca_read_it(tmp_path: Path) -> None:
    """Version 17 (Windows XP / 2003), laid out as PECmd reads it and libscca describes it.

    The file information block is 68 bytes with its one run time, a FILETIME, at 36 and
    the run count at 60; volume entries are 40 bytes; each directory string counts its
    characters without the terminator. dissect.target cannot be the independent check for
    this version (see the test below), so every column is pinned to the value both
    references read from these bytes.
    """
    volume1, volume2 = "\\DEVICE\\HARDDISKVOLUME1", "\\DEVICE\\HARDDISKVOLUME2"
    sample = Prefetch(
        version=17,
        executable="NOTEPAD.EXE",
        path_hash=0x0336351A,
        run_times=[LAST_RUN],
        run_count=3,
        filenames=[f"{volume1}\\WINDOWS\\SYSTEM32\\NTDLL.DLL", f"{volume1}\\WINDOWS\\SYSTEM32\\NOTEPAD.EXE", f"{volume2}\\DOCS\\README.TXT"],
        volumes=[
            Volume(volume1, 0x5C1B2A3D, VOLUME_CREATED, [f"{volume1}\\WINDOWS", f"{volume1}\\WINDOWS\\SYSTEM32"]),
            Volume(volume2, 0x0000BEEF, 0, [f"{volume2}\\DOCS"]),
        ],
    )
    data = build(sample)

    context, rows = _run(tmp_path, {"NOTEPAD.EXE-0336351A.pf": data})

    assert context.warnings == []
    assert rows == [
        {
            "_host_id": "host-1",
            "_artifact_id": "pf-001",
            "_source": RUNNER_NAME,
            "action": "EXECUTE",
            "timestamp": "2026-06-09T02:04:15.748349Z",
            "timestamp_unix_ms": 1780970655748,
            "time_kind": "last_run",
            "_partition": None,
            "executable_name": "NOTEPAD.EXE",
            "detected_full_path": f"{volume1}\\WINDOWS\\SYSTEM32\\NOTEPAD.EXE",
            "pf_hash": "336351A",
            "size": len(data),
            "run_count": 3,
            "volumes": [
                {"serial": "5C1B2A3D", "name": volume1, "created": "2026-05-22T18:15:21.420043Z"},
                {"serial": "BEEF", "name": volume2, "created": None},
            ],
            "source_file": "NOTEPAD.EXE-0336351A.pf",
            "files_loaded": [
                f"{volume1}\\WINDOWS\\SYSTEM32\\NTDLL.DLL",
                f"{volume1}\\WINDOWS\\SYSTEM32\\NOTEPAD.EXE",
                f"{volume2}\\DOCS\\README.TXT",
            ],
            "directories": [f"{volume1}\\WINDOWS", f"{volume1}\\WINDOWS\\SYSTEM32", f"{volume2}\\DOCS"],
            "details": {"Version": "Windows XP or Windows Server 2003", "full_path_validated": False},
        },
    ]


@pytest.mark.parametrize(
    ("version", "variant", "word_at_120", "expected"),
    [
        (26, 1, 0, 42),
        (30, 1, 0, 42),
        # A remnant after the count, where PECmd would take the word as its sign of the moved counter and read 116.
        (30, 1, 7, 42),
        (30, 2, 1, 42),
        # PECmd would read 124 here, the word before it being zero.
        (30, 2, 0, 42),
        (31, 1, 1, 42),
        (31, 1, 0, 42),
    ],
    ids=["v26", "v30-variant1", "v30-variant1-remnant-at-120", "v30-variant2", "v30-variant2-zero-at-120", "v31", "v31-zero-at-120"],
)
def test_the_run_count_is_read_where_the_layout_keeps_it(tmp_path: Path, version: int, variant: int, word_at_120: int, expected: int) -> None:
    """10.4「SccaPrefetchRunner」: libscca's layouts, not PECmd's test of the word at 120.

    Version 30 variant 1 (file metrics at 0x130) keeps the count at 124, variant 2 (0x128)
    and version 31 at 116. The other of the two slots holds a decoy, so a read from the
    wrong one shows.
    """
    data = bytearray(build(_sample(version, variant=variant, run_count=expected)))
    wrong_slot = 116 if data[84:88] == (0x130).to_bytes(4, "little") or version == 26 else 124
    struct.pack_into("<I", data, 84 + wrong_slot, 99)
    struct.pack_into("<I", data, 84 + 120, word_at_120)

    context, rows = _run(tmp_path, {"A.pf": bytes(data)})

    assert context.warnings == []
    assert rows[0]["run_count"] == expected


def test_a_version_30_file_of_neither_layout_is_left_out(tmp_path: Path) -> None:
    """10.4「読めたところまで残す」: without the layout the run count has no known place."""
    data = bytearray(build(_sample(30)))
    struct.pack_into("<I", data, 84, 0x140)

    context, rows = _run(tmp_path, {"GOOD.pf": build(_sample(30)), "ODD.pf": bytes(data)})

    assert {Path(str(row["source_file"])).name for row in rows} == {"GOOD.pf"}
    assert context.warnings[0].startswith("W_PREFETCH_PARSE_FAILED: 1 of 2 Prefetch files produced no record")
    raw = {Path(str(line["source_file"])).name: line for line in _raw_lines(tmp_path)}
    assert "unknown version 30 layout: file metrics array at 0x140" in str(raw["ODD.pf"]["error"])


def test_pf_files_are_found_recursively_and_whatever_the_case_of_the_extension(tmp_path: Path) -> None:
    """10.4: the same files PECmd's -d reads, so both runners see one population."""
    files = {
        "A.pf": build(_sample(executable="A.EXE")),
        "sub/B.PF": build(_sample(executable="B.EXE")),
        "notes.txt": b"not a prefetch file",
    }

    _, rows = _run(tmp_path, files)

    assert sorted({row["executable_name"] for row in rows}) == ["A.EXE", "B.EXE"]


def _rows_by_file(rows: list[dict[str, object]]) -> dict[str, list[dict[str, object]]]:
    """The rows of each .pf, keyed by file name, without the column that names the file."""
    by_file: dict[str, list[dict[str, object]]] = {}
    for row in rows:
        by_file.setdefault(Path(str(row.pop("source_file"))).name, []).append(row)
    return by_file


def test_a_compressed_file_reads_the_same_as_its_uncompressed_bytes_wherever_its_stream_ends(tmp_path: Path) -> None:
    """Decoding runs to the size the MAM header states, as MS-XCA and PECmd do, not to the end of the input.

    The decoder holds 32 bits ahead of the code it decodes, so the last codes of a stream
    lie in words read before the input runs out; with the short code of the zero byte
    there can be several. Sixteen lengths of one path end the stream at different bits
    of its last word.
    """
    files: dict[str, bytes] = {}
    for length in range(16):
        filenames = [*_sample().filenames, f"{SYSTEM_VOLUME}\\{'X' * length}.DLL"]
        data = build(_sample(31, filenames=filenames))
        files[f"PLAIN-{length}.pf"] = data
        files[f"MAM-{length}.pf"] = compress_mam(data)

    context, rows = _run(tmp_path, files)

    assert context.warnings == []
    by_file = _rows_by_file(rows)
    for length in range(16):
        assert by_file[f"MAM-{length}.pf"] == by_file[f"PLAIN-{length}.pf"]


def test_a_compressed_file_of_several_blocks_reads_the_same_as_its_uncompressed_bytes(tmp_path: Path) -> None:
    """Each 64 KiB of output has its own code table, and one run long enough to take the
    32-bit match length crosses the blocks (MS-XCA 2.2.4).
    """
    modules = [f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\MODULE{index:05}.DLL" for index in range(3000)]
    data = build(_sample(31, filenames=[*_sample().filenames, *modules, f"{SYSTEM_VOLUME}\\{'A' * 40000}.DAT"]))
    assert len(data) > 3 * 65536

    context, rows = _run(tmp_path, {"PLAIN.pf": data, "MAM.pf": compress_mam(data)})

    assert context.warnings == []
    by_file = _rows_by_file(rows)
    assert by_file["MAM.pf"] == by_file["PLAIN.pf"]
    assert len(by_file["MAM.pf"][0]["files_loaded"]) == 3003


@pytest.mark.parametrize(("length", "entries"), [(0, 32736), (1, 49120)], ids=["room-left-over", "too-little-room"])
def test_a_compressed_file_whose_code_lengths_do_not_fill_the_table_is_left_out(tmp_path: Path, length: int, entries: int) -> None:
    """MS-XCA 2.2.4: code lengths that do not fill the 15-bit decoding table exactly are invalid data.

    The last code length, that of symbol 511, is taken away or shortened to one bit. The
    stream never uses symbol 511, so it would decode without the check.
    """
    data = bytearray(compress_mam(build(_sample(31))))
    # The code lengths follow the 8-byte MAM header, two to a byte; the high half of the last is symbol 511's.
    data[8 + 255] = data[8 + 255] & 0x0F | length << 4

    context, rows = _run(tmp_path, {"GOOD.pf": compress_mam(build(_sample(31))), "BAD.pf": bytes(data)})

    assert {Path(str(row["source_file"])).name for row in rows} == {"GOOD.pf"}
    assert context.warnings[0].startswith("W_PREFETCH_PARSE_FAILED: 1 of 2 Prefetch files produced no record")
    raw = {Path(str(line["source_file"])).name: line for line in _raw_lines(tmp_path)}
    assert f"Huffman code lengths make {entries} table entries, not 32768" in str(raw["BAD.pf"]["error"])


def test_code_lengths_far_beyond_the_table_are_rejected_before_it_is_built() -> None:
    """Every symbol at one bit would make 8,388,608 decoding-table entries. The count is
    checked first, so crafted evidence cannot make a worker build them.
    """
    data = bytearray(compress_mam(build(_sample(31))))
    data[8 : 8 + 256] = bytes([0x11]) * 256

    tracemalloc.start()
    try:
        with pytest.raises(PrefetchReadError, match="make 8388608 table entries, not 32768"):
            parse_prefetch(bytes(data))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert peak < 1 << 20


def test_a_compressed_file_may_state_at_most_64_mib_decompressed(tmp_path: Path) -> None:
    """10.4「SccaPrefetchRunner」: a stated size over the limit is refused before decoding starts.

    Both oversized files hold the same small stream. The one stating the limit itself is
    decoded until its input runs out, so it fails the other way, having allocated no more
    than that stream yields.
    """
    good = compress_mam(build(_sample(31)))
    at_limit, over_limit = bytearray(good), bytearray(good)
    struct.pack_into("<I", at_limit, 4, 64 * 1024 * 1024)
    struct.pack_into("<I", over_limit, 4, 64 * 1024 * 1024 + 1)

    context, rows = _run(tmp_path, {"GOOD.pf": good, "AT-LIMIT.pf": bytes(at_limit), "OVER-LIMIT.pf": bytes(over_limit)})

    assert {Path(str(row["source_file"])).name for row in rows} == {"GOOD.pf"}
    assert context.warnings[0].startswith("W_PREFETCH_PARSE_FAILED: 2 of 3 Prefetch files produced no record")
    raw = {Path(str(line["source_file"])).name: str(line.get("error")) for line in _raw_lines(tmp_path)}
    assert "compressed data ends early" in raw["AT-LIMIT.pf"]
    assert "states 67108865 bytes decompressed, over the limit of 67108864" in raw["OVER-LIMIT.pf"]


def _volumes_offset(data: bytes) -> int:
    """Where the volume information starts (version 30 layout)."""
    return int.from_bytes(data[84 + 24 : 84 + 28], "little")


def _cut_filename_strings(data: bytes) -> bytes:
    """Cut the file inside the second filename string (version 30 layout).

    The volume information follows the filename area, as in real files, so it goes too.
    """
    offset = int.from_bytes(data[84 + 16 : 84 + 20], "little")
    first = len(f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\KERNEL32.DLL".encode("utf-16-le")) + 2
    return data[: offset + first + 10]


@pytest.mark.parametrize(
    ("damage", "incomplete", "files_loaded", "directories"),
    [
        # The volume information starts after the filename area, so cutting 30 bytes off
        # the end loses the last volume's directory strings only.
        (lambda data: data[:-30], ["directories"], 2, 2),
        # Cutting into the first volume entry loses both volumes and every directory.
        (lambda data: data[: _volumes_offset(data) + 20], ["directories", "volumes"], 2, 0),
        (_cut_filename_strings, ["directories", "files_loaded", "volumes"], 1, 0),
    ],
    ids=["directory-strings", "volume-entries", "filename-strings"],
)
def test_a_damaged_file_keeps_what_could_be_read_and_names_the_rest(
    tmp_path: Path,
    damage: object,
    incomplete: list[str],
    files_loaded: int,
    directories: int,
) -> None:
    """10.4「読めたところまで残す」: a partial row, flagged in details and in the task's warnings.

    Past the header and the file information block, each area is read on its own, so a
    break in one leaves the others whole.
    """
    context, rows = _run(tmp_path, {"A.pf": damage(build(_sample()))})

    row = rows[0]
    assert row["details"]["incomplete_fields"] == incomplete
    assert len(row["files_loaded"]) == files_loaded
    assert len(row["directories"]) == directories
    assert len(rows) == 2  # both run times survive: they sit in the file information block
    assert len(context.warnings) == 1
    assert context.warnings[0].startswith("W_PREFETCH_PARSE_FAILED: 0 of 1 Prefetch files produced no record and 1 were read only in part")


def _declare_filename_area_size(data: bytes, size: int) -> bytes:
    """Rewrite the declared byte size of the filename string area (version 30 layout), leaving the bytes as they are."""
    patched = bytearray(data)
    patched[84 + 20 : 84 + 24] = size.to_bytes(4, "little")
    return bytes(patched)


@pytest.mark.parametrize("size", [3, 5, 2 * len(f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\KERNEL32.DLL") + 2 + 6])
def test_a_filename_area_that_ends_inside_a_string_does_not_give_that_string_as_a_name(tmp_path: Path, size: int) -> None:
    """10.4: an area that ends mid-string (a declared size off a unit or a terminator) leaves the cut string out and says so (F-0058).

    The file itself is whole, so the cut comes from the declared size: the area lies inside the file but ends
    without a terminator after its last string.
    """
    _, rows = _run(tmp_path, {"A.pf": _declare_filename_area_size(build(_sample()), size)})
    row = rows[0]
    assert "files_loaded" in row["details"]["incomplete_fields"]
    whole = [f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\KERNEL32.DLL", f"{SYSTEM_VOLUME}\\WINDOWS\\SYSTEM32\\CMD.EXE"]
    assert set(row["files_loaded"]) <= {whole[0]}  # only a string the area holds whole; never the cut one


def test_the_diagnostic_tells_a_damaged_area_from_a_file_that_ends_early() -> None:
    """The error names what is wrong: an area inside the file that ends mid-string is not "past the end of the file" (F-0061)."""
    whole = build(_sample())
    in_file = parse_prefetch(_declare_filename_area_size(whole, 3))
    assert in_file.errors == ["filename strings area ends inside a string"]
    assert "files_loaded" in in_file.incomplete
    assert parse_prefetch(_cut_filename_strings(whole)).errors[0] == "filename strings run past the end of the file"


def test_a_filename_area_that_ends_on_a_terminator_is_complete(tmp_path: Path) -> None:
    _, rows = _run(tmp_path, {"A.pf": build(_sample())})
    assert "files_loaded" not in rows[0]["details"].get("incomplete_fields", [])


def test_a_file_without_a_readable_header_and_run_times_is_left_out_with_a_warning(tmp_path: Path) -> None:
    """14.2「warning code定義」: the other files are still stored; the task completes."""
    files = {
        "GOOD.pf": build(_sample()),
        "TRUNCATED.pf": build(_sample())[:200],  # inside the file information block
        "NOT-PREFETCH.pf": b"MZ" + bytes(200),
        "EMPTY.pf": b"",
        # A cut compressed stream decodes to a prefix: a failed decompression, not a partial row.
        "CUT-MAM.pf": compress_mam(build(_sample()))[:-40],
    }

    context, rows = _run(tmp_path, files)

    assert {row["source_file"].rsplit("/", 1)[-1] for row in rows} == {"GOOD.pf"}
    assert len(context.warnings) == 1
    assert context.warnings[0].startswith("W_PREFETCH_PARSE_FAILED: 4 of 5 Prefetch files produced no record and 0 were read only in part")
    raw = {line["source_file"].rsplit("/", 1)[-1]: line for line in _raw_lines(tmp_path)}
    assert {name: line["status"] for name, line in raw.items()} == {
        "CUT-MAM.pf": "unreadable",
        "EMPTY.pf": "unreadable",
        "GOOD.pf": "complete",
        "NOT-PREFETCH.pf": "unreadable",
        "TRUNCATED.pf": "unreadable",
    }
    assert "file information unreadable" in str(raw["TRUNCATED.pf"]["error"])
    assert "compressed data ends early" in str(raw["CUT-MAM.pf"]["error"])


def test_a_run_time_no_datetime_can_hold_leaves_the_file_out(tmp_path: Path) -> None:
    """The run times are part of the minimum a row needs; a garbage FILETIME does not pass it."""
    context, rows = _run(tmp_path, {"GOOD.pf": build(_sample()), "BAD.pf": build(_sample(run_times=[0xFFFF_FFFF_FFFF_FFFF]))})

    assert len({row["source_file"] for row in rows}) == 1
    assert "1 of 2 Prefetch files produced no record" in context.warnings[0]


def test_no_readable_file_fails_the_task_without_a_retry(tmp_path: Path) -> None:
    """14.2: completing with no row would read as "nothing was executed"; the bytes will not change."""
    prefetch_dir = tmp_path / "Prefetch"
    prefetch_dir.mkdir()
    (prefetch_dir / "A.pf").write_bytes(b"garbage")
    (prefetch_dir / "B.pf").write_bytes(b"MAM\x04" + bytes(4))

    with pytest.raises(RuntimeError, match="E_PARSE_PREFETCH_INVALID") as raised:
        SccaPrefetchRunner().run(context=_context(tmp_path), tool_path=None, artifact_path=prefetch_dir)

    assert classify_runner_failure(str(raised.value)) == ("E_PARSE_PREFETCH_INVALID", False)
    # The raw output is still written: it is the record of why nothing could be read.
    assert [line["status"] for line in _raw_lines(tmp_path)] == ["unreadable", "unreadable"]


def test_an_empty_prefetch_dir_completes_with_no_row_and_no_warning(tmp_path: Path) -> None:
    """14.2: nothing to read is not something that could not be read."""
    context, rows = _run(tmp_path, {})

    assert rows == []
    assert context.warnings == []
    assert _raw_lines(tmp_path) == []  # the file exists, so the runner visibly ran


def test_the_raw_output_keeps_the_values_before_normalization(tmp_path: Path) -> None:
    """08章「外部プロセスを持たないRunnerのraw出力規約」: normalized.sqlite can be rebuilt from it."""
    _run(tmp_path, {"A.pf": compress_mam(build(_sample()))})

    (line,) = _raw_lines(tmp_path)
    assert line["status"] == "complete"
    assert line["compressed"] is True
    assert line["path_hash"] == 0x0ABCD123
    assert line["last_run_times"][:3] == [LAST_RUN, EARLIER_RUN, 0]
    assert [(volume["serial_number"], volume["creation_time"]) for volume in line["volumes"]] == [(0xCEF3D9C2, VOLUME_CREATED), (0x0A59F263, 0)]


def test_the_runner_rejects_other_artifact_types(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
        SccaPrefetchRunner().run(context=_context(tmp_path, ArtifactType.DISK_IMAGE), tool_path=None, artifact_path=tmp_path)


def test_the_runner_needs_no_tool_and_owns_its_raw_directory() -> None:
    spec = RUNNER_DISPATCH_TABLE[RUNNER_NAME]

    assert spec.required_tool_key is None
    assert spec.raw_output_paths == ("raw/scca",)
    assert spec.runner_class is SccaPrefetchRunner


@pytest.mark.parametrize(("platform", "expected"), [(HostOS.WINDOWS, PECMD_NAME), (HostOS.LINUX, RUNNER_NAME)])
def test_the_bundled_config_reads_prefetch_with_pecmd_on_windows_and_directly_on_linux(tmp_path: Path, platform: HostOS, expected: str) -> None:
    """5章「実行環境による選択」: one config.yaml, one prefetch runner per platform."""
    prefetch_dir = tmp_path / "Prefetch"
    prefetch_dir.mkdir()
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-PF-RUNON",
            "name": "IR-PF-RUNON",
            "hosts": [
                {"host_id": "host-1", "os": "windows", "artifacts": [{"artifact_id": "pf-001", "type": "prefetch_dir", "path": str(prefetch_dir)}]}
            ],
        },
        creation_operation_id="op-create",
    )

    resolved = resolve_case_tasks(
        manifest,
        load_runtime_config(Path("config/config.yaml")),
        case_dir=tmp_path,
        runner_artifact_types=runner_accepted_artifact_types(),
        platform=platform,
    )

    assert [task.runner_name for task in resolved.runnable_tasks if task.capability == "prefetch_execution"] == [expected]
    assert resolved.skipped_tasks == []


@pytest.mark.parametrize(("version", "compressed"), [(17, False), (23, False), (30, False), (30, True), (31, True)])
def test_the_synthetic_samples_read_the_same_through_an_independent_parser(version: int, *, compressed: bool) -> None:
    """The samples and the runner's reader come from one reading of the format.

    dissect.target's own Prefetch reader is a separate implementation. Where it reads the
    same fields (it has no layout for version 26, reads no volumes, and places the run
    count of versions 17 and 31 elsewhere), it must agree, or the samples would only
    prove that the runner agrees with itself.
    """
    from dissect.target.plugins.os.windows.prefetch import Prefetch as IndependentReader  # noqa: PLC0415

    sample = _sample(version)
    data = build(sample)
    if compressed:
        data = compress_mam(data)

    independent = IndependentReader(io.BytesIO(data))

    assert independent.header.version == version
    assert bytes(independent.header.signature) == b"SCCA"
    assert independent.header.hash == sample.path_hash
    assert independent.header.size == len(build(sample))
    if version == 17:
        # dissect.target declares the version 17 run time as 4 bytes, which puts its run
        # count 16 bytes early. PECmd and libscca's format notes agree on an 8-byte
        # FILETIME at 36 and the run count at 60, which is what the samples write.
        return
    assert independent.fn.last_run_time == LAST_RUN
    if version == 31:
        # dissect.target reads the count of every version from 30 on at 124. Version 31
        # keeps it at 116, as libscca's notes and the Windows 11 files checked against
        # them do; 124 holds an unknown word, seen as 3.
        return
    assert independent.fn.run_count == sample.run_count


def test_pf_the_header_hash_marks_the_chosen_path_validated(tmp_path: Path) -> None:
    """PFH-002 and PFH-005 (14.32): the header hash confirms the path it was made over.

    The two hashes are those of real files: CMD.EXE-087B4001.pf as written by XP Pro and
    Server 2003 (EricZimmerman/Prefetch Prefetch.Test/TestFiles/XPPro and Win2k3) and
    CMD.EXE-89305D47.pf as written by Vista, so the version in the header alone must pick
    the algorithm (PFH-006). A third file matches no candidate at all, and it stores
    neither a path nor a validation flag.
    """
    volume1 = "\\DEVICE\\HARDDISKVOLUME1"
    cmd_path = f"{volume1}\\WINDOWS\\SYSTEM32\\CMD.EXE"
    files = {
        "XP.pf": build(
            Prefetch(
                version=17,
                executable="CMD.EXE",
                path_hash=0x087B4001,
                run_times=[LAST_RUN],
                run_count=1,
                filenames=[cmd_path],
                volumes=[Volume(volume1, 0x5C1B2A3D, VOLUME_CREATED, [])],
            )
        ),
        "VISTA.pf": build(
            Prefetch(
                version=30,
                executable="cmd.exe",
                path_hash=0x89305D47,
                run_times=[LAST_RUN],
                run_count=1,
                filenames=[cmd_path],
                volumes=[Volume(volume1, 0x5C1B2A3D, VOLUME_CREATED, [])],
            )
        ),
        "LOST.pf": build(
            Prefetch(
                version=30,
                executable="MISSING.EXE",
                path_hash=0x11112222,
                run_times=[LAST_RUN],
                run_count=1,
                filenames=[f"{volume1}\\WINDOWS\\SYSTEM32\\NTDLL.DLL"],
                volumes=[Volume(volume1, 0x5C1B2A3D, VOLUME_CREATED, [])],
            )
        ),
    }

    context, rows = _run(tmp_path, files)

    assert context.warnings == []
    by_file = {str(row["source_file"]).rsplit("/", 1)[-1]: row for row in rows}
    assert by_file["XP.pf"]["detected_full_path"] == cmd_path
    assert by_file["XP.pf"]["details"] == {"Version": "Windows XP or Windows Server 2003", "full_path_validated": True}
    assert by_file["VISTA.pf"]["detected_full_path"] == cmd_path
    assert by_file["VISTA.pf"]["details"] == {"Version": "Windows 10 or Windows 11", "full_path_validated": True}
    assert by_file["LOST.pf"]["detected_full_path"] is None
    assert by_file["LOST.pf"]["details"] == {"Version": "Windows 10 or Windows 11"}
