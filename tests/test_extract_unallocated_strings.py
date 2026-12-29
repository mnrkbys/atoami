# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""UNS: the strings of the NTFS free clusters, extracted into a derived artifact (docs/design/14 14.44, 15.4, ADR-0156)."""

from __future__ import annotations

import argparse
import errno
import fnmatch
import io
import json
import stat
import subprocess
import sys
import textwrap
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, Self

import pytest

from atoami.cli import background, main
from atoami.config import DEFAULT_TOOLS_CONFIG_PATH, load_tool_path
from atoami.extract import unallocated
from atoami.extract.image_source import FileRef, ImageSource, VolumeRef
from atoami.extract.manifest import MANIFEST_FILENAME
from atoami.extract.profile import ExtractProfileError, load_profile, select_unmatched_target
from atoami.extract.unallocated import Segment, free_byte_ranges, segments_of, segments_table
from atoami.runners import tool_exec
from tests.subprocess_support import patch_subprocess
from tests.synthetic_image import build_disk_image
from tests.test_extract_command import CASE_ID, HOST_ID, _extract_argv, _prepare_case

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

FAILED = "W_EXTRACT_GENERATE_FAILED"
MISSING = "W_EXTRACT_TARGET_MISSING"
TYPE = "unallocated_strings"
CLUSTER = 512
PROFILE = textwrap.dedent(
    """\
    schema_version: "1.0"
    name: uns-test
    os: windows
    detect:
      require_paths:
        - "/d/a.txt"
    targets:
      - artifact_type: file_collection
        paths:
          - "/d/*"
      - artifact_type: unallocated_strings
        generate: unallocated_strings
    """,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake pstrings is a shebang script")


class _Disk:
    collected = False

    """An NTFS volume of ``content`` whose free runs are ``free`` (byte ranges), offering what planning and extraction ask of an image."""

    #: The files a real reader opens to construct itself; a fake image has none, so a preview finds no record that fits it.
    members: ClassVar[list[Path]] = []

    def __init__(self, content: bytes, free: list[tuple[int, int]], *, fs_type: str = "ntfs", bitmap_error: bool = False) -> None:
        self.content = content
        self.free = free
        self.fs_type = fs_type
        self.bitmap_error = bitmap_error
        self.files = {"/d/a.txt": b"a file"}

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def volumes(self) -> list[VolumeRef]:
        return [VolumeRef(partition_key="p2", index=2, start_sector=0, end_sector=len(self.content) // 512 - 1, fs_type=self.fs_type)]

    def iter_files(self, _volume: VolumeRef, pattern: str) -> Iterator[FileRef]:
        for path, data in self.files.items():
            if fnmatch.fnmatchcase(path, pattern):
                yield FileRef(path=path, is_dir=False, size=len(data), inode="1")

    def iter_tree(self, _volume: VolumeRef, _directory: str) -> Iterator[FileRef]:
        return iter(())

    def iter_streams(self, *_args: object, **_kwargs: object) -> Iterator[str]:
        return iter(())

    def exists(self, _volume: VolumeRef, path: str, *, stream: str | None = None) -> bool:
        return stream is None and path in self.files

    def open_file(self, _volume: VolumeRef, path: str, *, stream: str | None = None) -> Any:  # noqa: ANN401, ARG002
        import io  # noqa: PLC0415

        return io.BytesIO(self.files[path])

    def free_cluster_ranges(self, _volume: VolumeRef) -> list[tuple[int, int]]:
        if self.bitmap_error:
            msg = "E_EXTRACT_IO_FAILED: cannot read $Bitmap on p2: unreadable"
            raise RuntimeError(msg)
        return list(self.free)

    def read_volume(self, _volume: VolumeRef, offset: int, length: int) -> bytes:
        return self.content[offset : offset + length]


#: A 16-cluster volume of zeros with two free runs (clusters 2-3 and 8-9), holding the strings UNS-002 looks for.
RUN_ONE = (2 * CLUSTER, 2 * CLUSTER)
RUN_TWO = (8 * CLUSTER, 2 * CLUSTER)


def _volume() -> bytes:
    data = bytearray(16 * CLUSTER)

    def put(offset: int, raw: bytes) -> None:
        data[offset : offset + len(raw)] = raw

    put(1100, b"FREE_ASCII_STRING")  # inside run one
    put(2040, b"SPILLS_INTO_USED_CLUSTER")  # starts in run one, ends in the used cluster after it
    put(5120, b"STARTS_RIGHT_AFTER_RUN")  # the byte after run two: not the run's string
    put(3000, b"USED_CLUSTER_ONLY_TEXT")  # only in used clusters
    put(4200, "WIDE_STRING_IN_RUN".encode("utf-16le"))  # inside run two
    return bytes(data)


FAKE_PSTRINGS = textwrap.dedent(
    """\
    #!{python}
    import pathlib, sys, time

    mode = pathlib.Path(__file__).with_name("mode").read_text().strip()
    args = sys.argv
    assert args[args.index("--line-ending") + 1] == "lf", args  # ADR-0157: the caller asks for LF
    out = args[args.index("-o") + 1]
    data = sys.stdin.buffer.read()
    if mode == "fail":
        sys.stderr.write("pstrings: boom")
        sys.exit(3)
    if mode == "hang":
        time.sleep(120)
    eol = "\\r\\n" if mode == "crlf" else "\\n"
    for encoding, label in (("ascii", "ASCII"), ("utf16le-ascii", "UTF16LE")):
        line = "garbage" if mode == "invalid" else "%020d\\t%s\\tFAKE_%d" % (0, label, len(data))
        pathlib.Path(out.replace("{{encoding}}", encoding)).write_bytes((line + eol).encode())
    """,
)


def _fake_tool(tmp_path: Path, mode: str = "ok") -> Path:
    tool = tmp_path / "bin" / "pstrings"
    tool.parent.mkdir(exist_ok=True)
    tool.write_text(FAKE_PSTRINGS.format(python=sys.executable), encoding="utf-8")
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    set_mode(tool, mode)
    return tool


def set_mode(tool: Path, mode: str) -> None:
    tool.with_name("mode").write_text(mode, encoding="utf-8")


def _tools_config(tmp_path: Path, tool: Path, name: str = "tools.yaml") -> Path:
    config = tmp_path / name
    config.write_text(f"tools:\n  pstrings: {tool}\n", encoding="utf-8")
    return config


class _Case:
    """A case holding one disk image, extracted with a profile directory and a tools config of its own."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disk: _Disk, *, mode: str = "ok", profile: str = PROFILE) -> None:
        self.tmp_path = tmp_path
        self.cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
        self.disk = disk
        monkeypatch.setattr("atoami.cli.extract_command.open_image", lambda _path, **_options: self.disk)
        self.profiles = tmp_path / "profiles"
        self.profiles.mkdir()
        self.profile_path = self.profiles / "uns-test.yaml"
        self.profile_path.write_text(profile, encoding="utf-8")
        self.tool = _fake_tool(tmp_path, mode)
        self.config = _tools_config(tmp_path, self.tool)

    def extract(self, *extra: str, config: Path | None = None) -> int:
        argv = _extract_argv(self.cases_dir, *extra)
        argv[argv.index("--profiles-dir") + 1] = str(self.profiles)
        return main([*argv, "--tools-config", str(config or self.config)])

    @property
    def root(self) -> Path:
        return self.cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"

    def manifest(self) -> dict[str, Any]:
        return json.loads((self.root / MANIFEST_FILENAME).read_text(encoding="utf-8"))

    def volume(self) -> dict[str, Any]:
        [volume] = self.manifest()["volumes"]
        return volume

    def derived(self) -> list[dict[str, Any]]:
        return [item for item in self.volume()["derived_artifacts"] if item["type"] == TYPE]

    def case_types(self) -> list[str]:
        import yaml  # noqa: PLC0415

        document = yaml.safe_load((self.cases_dir / CASE_ID / "case.yaml").read_text(encoding="utf-8"))
        return [artifact["type"] for host in document["hosts"] for artifact in host["artifacts"]]


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Case:
    return _Case(tmp_path, monkeypatch, _Disk(_volume(), [RUN_ONE, RUN_TWO]))


def _generation_warnings(case: _Case) -> list[str]:
    return [warning for warning in case.manifest()["warnings"] if warning.startswith(FAILED)]


def _leftovers(case: _Case) -> list[str]:
    return sorted(path.name for path in case.root.parent.iterdir() if path.name != "disk_image-001")


# --- UNS-001 ---------------------------------------------------------------------------------------------------------------------


def _bitmap(bits: str) -> bytes:
    """The bytes of a bitmap written as clusters in order ('1' in use, '0' free), least significant bit first."""
    padded = bits + "1" * (-len(bits) % 8)
    return bytes(sum(int(padded[start + bit]) << bit for bit in range(8)) for start in range(0, len(padded), 8))


@pytest.mark.parametrize(
    ("bits", "runs"),
    [
        ("1" * 16, []),
        ("0" * 16, [(0, 16)]),
        ("00111111" + "11111100", [(0, 2), (14, 2)]),
        ("11000011" + "11110000" + "11111111", [(2, 4), (12, 4)]),
        ("1" * 5 + "0" * 3 + "0" * 3 + "1" * 5, [(5, 6)]),
    ],
)
def test_uns_001_free_runs_follow_the_bitmap(bits: str, runs: list[tuple[int, int]]) -> None:
    cluster_size = 4096

    ranges = free_byte_ranges(_bitmap(bits), cluster_size, len(bits) * cluster_size)

    assert ranges == [(first * cluster_size, count * cluster_size) for first, count in runs]


def test_uns_001_bits_past_the_end_of_the_volume_are_not_a_run() -> None:
    # 20 clusters hold a volume of 12 clusters plus a part of a cluster; the bitmap is free to its end.
    assert free_byte_ranges(b"\x00\x00\x00", 512, 12 * 512 + 100) == [(0, 12 * 512)]
    assert free_byte_ranges(b"\xff\x0f", 512, 12 * 512) == []


def test_uns_001_a_bitmap_shorter_than_the_volume_is_refused() -> None:
    with pytest.raises(RuntimeError, match="E_EXTRACT_IO_FAILED"):
        free_byte_ranges(b"\xff", 512, 9 * 512)


def _ntfs_image(bitmap: bytes, *, total_sectors: int) -> ImageSource:
    """An ImageSource over a fake NTFS filesystem whose boot sector and ``$Bitmap`` are the given ones (512-byte clusters)."""

    class _Stream:
        def open(self) -> io.BytesIO:
            return io.BytesIO(bitmap)

    ntfs = SimpleNamespace(
        cluster_size=512,
        sector_size=512,
        boot_sector=SimpleNamespace(NumberSectors=total_sectors),
        mft=SimpleNamespace(get=lambda _name: _Stream()),
    )
    image = ImageSource.__new__(ImageSource)
    image._filesystems = {"p2": SimpleNamespace(ntfs=ntfs)}  # noqa: SLF001
    return image


def test_uns_001_the_bitmap_is_checked_against_the_filesystem_the_boot_sector_describes() -> None:
    volume = VolumeRef(partition_key="p2", index=2, start_sector=0, end_sector=19, fs_type="ntfs")  # a 20-cluster partition
    # The filesystem has 12 clusters: a bitmap of 16 bits covers it, and the clusters past it are not free space.
    image = _ntfs_image(b"\x00\xff", total_sectors=12)
    assert image.free_cluster_ranges(volume) == [(0, 8 * 512)]
    # A filesystem of 12 clusters with a bitmap of one byte is truncated, not a smaller filesystem.
    with pytest.raises(RuntimeError, match="E_EXTRACT_IO_FAILED"):
        _ntfs_image(b"\x00", total_sectors=12).free_cluster_ranges(volume)


def test_uns_001_a_segment_owns_its_run_and_reads_64_kib_on_cut_at_the_end_of_the_volume() -> None:
    size = 1_000_000

    segments = segments_of([(0, 4096), (100_000, 8192), (size - 4096 - 10_000, 4096)], size)

    assert segments == [Segment(0, 4096, 65_536), Segment(100_000, 8192, 65_536), Segment(size - 14_096, 4096, 10_000)]
    assert segments_table(segments[:1]) == "0\t4096\t65536\n"


# --- UNS-002 ---------------------------------------------------------------------------------------------------------------------


def _real_pstrings() -> Path:
    try:
        path = load_tool_path(DEFAULT_TOOLS_CONFIG_PATH, "pstrings", missing_error="no pstrings")
    except (OSError, ValueError, TypeError):
        pytest.skip("tools.pstrings is not configured")
    if not path.is_file():
        pytest.skip("pstrings is not installed")
    return path


def _lines(path: Path) -> set[tuple[int, str]]:
    result = set()
    for raw in path.read_bytes().splitlines():
        offset, _encoding, text = raw.decode().split("\t", 2)
        result.add((int(offset), text))
    return result


def test_uns_002_the_strings_that_start_in_a_free_run_are_written_at_their_volume_offsets(tmp_path: Path) -> None:
    pstrings = _real_pstrings()
    disk = _Disk(_volume(), [RUN_ONE, RUN_TWO])
    segments = segments_of(disk.free, len(disk.content))
    output = tmp_path / "out"

    unallocated.generate(
        disk,  # type: ignore[arg-type]
        disk.volumes()[0],
        segments,
        pstrings=pstrings,
        output_dir=output,
        temp_dir=tmp_path / "scratch",
    )

    ascii_lines = _lines(output / "strings-ascii.tsv")
    assert (1100, "FREE_ASCII_STRING") in ascii_lines
    # A string that starts in the run is read to its end, in the used cluster after it.
    assert (2040, "SPILLS_INTO_USED_CLUSTER") in ascii_lines
    assert not {text for _offset, text in ascii_lines} & {"STARTS_RIGHT_AFTER_RUN", "USED_CLUSTER_ONLY_TEXT"}
    assert (4200, "WIDE_STRING_IN_RUN") in _lines(output / "strings-utf16le-ascii.tsv")
    assert (output / "segments.tsv").read_text(encoding="ascii") == segments_table(segments)
    assert not (tmp_path / "scratch").exists()


# --- UNS-003 ---------------------------------------------------------------------------------------------------------------------


def test_uns_003_the_artifact_is_registered_once_per_volume_with_its_three_files(case: _Case) -> None:
    assert case.extract() == 0

    [derived] = case.derived()
    files = {item["relative_path"]: item for item in derived["files"]}
    assert sorted(files) == ["segments.tsv", "strings-ascii.tsv", "strings-utf16le-ascii.tsv"]
    directory = case.root / "p2" / TYPE
    for name, item in files.items():
        assert item["source_path"] == "/"
        assert item["inode"] is None
        assert item["mft_sequence"] is None
        assert item["size"] == (directory / name).stat().st_size
        assert len(item["sha256"]) == 64
    assert TYPE in case.case_types()
    assert case.volume()["failed_targets"] == []
    assert not [warning for warning in case.manifest()["warnings"] if TYPE in warning]


def test_uns_003_add_artifact_refuses_the_type(case: _Case, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        ["add-artifact", "--case-id", CASE_ID, "--cases-dir", str(case.cases_dir), "--host-id", HOST_ID, "--type", TYPE, "--path", str(case.tmp_path)]
    )

    assert code == 1
    assert "E_CASE_SCHEMA_INVALID" in capsys.readouterr().err


# --- UNS-004 ---------------------------------------------------------------------------------------------------------------------


def test_uns_004_a_volume_without_free_clusters_makes_nothing_and_says_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _Case(tmp_path, monkeypatch, _Disk(_volume(), []))

    assert case.extract() == 0

    assert case.derived() == []
    assert TYPE not in case.case_types()
    assert not [warning for warning in case.manifest()["warnings"] if TYPE in warning]
    assert case.volume()["failed_targets"] == []


def test_uns_004_a_volume_that_is_not_ntfs_is_a_missing_target_and_the_others_are_extracted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _Case(tmp_path, monkeypatch, _Disk(_volume(), [RUN_ONE], fs_type="ext4"))

    assert case.extract() == 0

    assert case.derived() == []
    [warning] = [warning for warning in case.manifest()["warnings"] if warning.startswith(MISSING) and TYPE in warning]
    assert "requires NTFS" in warning
    assert [item["type"] for item in case.volume()["derived_artifacts"]] == ["file_collection"]


# --- UNS-005 ---------------------------------------------------------------------------------------------------------------------


def _fail_by_tool_missing(case: _Case) -> None:
    case.config = _tools_config(case.tmp_path, case.tmp_path / "no" / "pstrings", "missing.yaml")


def _fail_by_exit_code(case: _Case) -> None:
    set_mode(case.tool, "fail")


def _fail_by_invalid_tsv(case: _Case) -> None:
    set_mode(case.tool, "invalid")


def _fail_by_bitmap(case: _Case) -> None:
    case.disk.bitmap_error = True


@pytest.mark.parametrize(
    ("break_it", "reason"),
    [
        (_fail_by_tool_missing, "pstrings"),
        (_fail_by_exit_code, "exited with code 3"),
        (_fail_by_invalid_tsv, "strings-ascii.tsv"),
        (_fail_by_bitmap, "$Bitmap"),
    ],
)
def test_uns_005_a_failure_skips_the_target_and_nothing_else(case: _Case, break_it: Any, reason: str) -> None:  # noqa: ANN401 -- one of the four breakers above
    break_it(case)

    assert case.extract() == 0

    [warning] = _generation_warnings(case)
    assert f"p2 {TYPE}" in warning
    assert reason in warning
    assert case.derived() == []
    assert TYPE not in case.case_types()
    assert case.volume()["failed_targets"] == [TYPE]
    assert [item["type"] for item in case.volume()["derived_artifacts"]] == ["file_collection"]
    assert _leftovers(case) == []
    assert not list(case.root.rglob("_unallocated_tmp*"))


def test_uns_005_a_full_disk_during_generation_aborts_the_extraction(
    case: _Case, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """15.5節「抽出先の書込失敗」: 生成中の容量不足は警告で飛ばさずE_DISK_FULLで抽出全体を中断する。"""

    def enospc(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "no space left on device")

    monkeypatch.setattr(unallocated, "generate", enospc)

    assert case.extract() == 1

    assert "ERROR: E_DISK_FULL" in capsys.readouterr().err
    assert not case.root.exists()
    assert _leftovers(case) == []
    assert TYPE not in case.case_types()


# --- UNS-012 / UNS-013 -----------------------------------------------------------------------------------------------------------


def test_uns_012_a_target_that_failed_is_tried_again_without_force(case: _Case) -> None:
    set_mode(case.tool, "fail")
    assert case.extract() == 0
    assert case.volume()["failed_targets"] == [TYPE]
    stamp = case.manifest()["extracted_at"]

    set_mode(case.tool, "ok")
    assert case.extract() == 0

    assert case.manifest()["extracted_at"] != stamp
    assert len(case.derived()) == 1
    assert case.volume()["failed_targets"] == []
    assert TYPE in case.case_types()

    stamp = case.manifest()["extracted_at"]
    assert case.extract() == 0
    assert case.manifest()["extracted_at"] == stamp


def _changed_profile(case: _Case) -> None:
    case.profile_path.write_text(PROFILE + "# a change that makes the profile another one\n", encoding="utf-8")


def test_uns_013_a_failed_regeneration_keeps_the_earlier_result(case: _Case) -> None:
    assert case.extract() == 0
    [before] = case.derived()
    files = {path.name: path.read_bytes() for path in (case.root / "p2" / TYPE).iterdir()}

    _changed_profile(case)
    set_mode(case.tool, "fail")
    assert case.extract() == 0

    assert case.derived() == [before]
    assert {path.name: path.read_bytes() for path in (case.root / "p2" / TYPE).iterdir()} == files
    assert TYPE in case.case_types()
    assert len(_generation_warnings(case)) == 1
    assert case.volume()["failed_targets"] == [TYPE]


def test_uns_013_a_kept_copy_that_is_no_longer_what_was_recorded_is_refused(case: _Case) -> None:
    assert case.extract() == 0
    [before] = case.derived()
    recorded = case.manifest()
    tsv = case.root / "p2" / TYPE / "strings-ascii.tsv"
    tsv.write_bytes(tsv.read_bytes().replace(b"FAKE_", b"BAD__"))

    _changed_profile(case)
    set_mode(case.tool, "fail")
    assert case.extract() == 1

    # Nothing was published: the manifest and the bytes are what they were, so the baseline still shows the change.
    assert case.manifest() == recorded
    assert case.derived() == [before]
    assert b"BAD__" in tsv.read_bytes()


def test_uns_013_after_a_prune_only_the_record_is_kept(case: _Case) -> None:
    assert case.extract() == 0
    [before] = case.derived()
    assert main(["prune-extracted", "--case-id", CASE_ID, "--cases-dir", str(case.cases_dir), "--host-id", HOST_ID, "--confirm"]) == 0

    _changed_profile(case)
    set_mode(case.tool, "fail")
    assert case.extract() == 0

    assert case.derived() == [before]
    assert not (case.root / "p2" / TYPE).exists()
    assert case.volume()["failed_targets"] == [TYPE]


def test_uns_013_a_profile_without_the_target_removes_the_record_and_the_bytes(case: _Case) -> None:
    assert case.extract() == 0
    assert case.derived()

    case.profile_path.write_text(PROFILE.replace("  - artifact_type: unallocated_strings\n    generate: unallocated_strings\n", ""), encoding="utf-8")
    assert case.extract() == 0

    assert case.derived() == []
    assert not (case.root / "p2" / TYPE).exists()
    assert TYPE not in case.case_types()


# --- UNS-006 ---------------------------------------------------------------------------------------------------------------------


def test_uns_006_a_cancel_stops_pstrings_and_publishes_nothing(
    case: _Case, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    set_mode(case.tool, "hang")
    started: list[subprocess.Popen[bytes]] = []
    real_popen = subprocess.Popen

    def recording_popen(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:  # noqa: ANN401
        process = real_popen(*args, **kwargs)
        started.append(process)
        return process

    patch_subprocess(monkeypatch, tool_exec, "Popen", recording_popen)
    # The cancel arrives once pstrings runs, which is when the feeding of its input starts.
    monkeypatch.setattr("atoami.runners.tool_exec.current_operation_canceled", lambda: bool(started))
    monkeypatch.setattr("atoami.extract.extractor.current_operation_canceled", lambda: bool(started))

    assert case.extract() == 1

    assert "E_CANCELED_BY_USER" in capsys.readouterr().err
    assert started
    assert all(process.poll() is not None for process in started)
    assert not case.root.exists()
    assert _leftovers(case) == []


# --- UNS-007 ---------------------------------------------------------------------------------------------------------------------


def test_uns_007_a_regeneration_is_checked_against_the_recorded_hashes(case: _Case, capsys: pytest.CaptureFixture[str]) -> None:
    assert case.extract() == 0
    [before] = case.derived()
    assert main(["prune-extracted", "--case-id", CASE_ID, "--cases-dir", str(case.cases_dir), "--host-id", HOST_ID, "--confirm"]) == 0

    assert case.extract("--force", "--confirm") == 0
    assert case.derived() == [before]
    assert main(["prune-extracted", "--case-id", CASE_ID, "--cases-dir", str(case.cases_dir), "--host-id", HOST_ID, "--confirm"]) == 0

    set_mode(case.tool, "crlf")
    capsys.readouterr()
    assert case.extract("--force", "--confirm") == 1
    assert "E_EXTRACT_HASH_MISMATCH" in capsys.readouterr().err


# --- UNS-008 ---------------------------------------------------------------------------------------------------------------------


def test_uns_008_the_tools_config_names_the_pstrings_that_is_used(case: _Case) -> None:
    other = _fake_tool(case.tmp_path / "elsewhere" if (case.tmp_path / "elsewhere").mkdir() is None else case.tmp_path, "ok")
    default_config = _tools_config(case.tmp_path, case.tmp_path / "gone" / "pstrings", "default.yaml")
    assert case.extract(config=default_config) == 0
    assert case.volume()["failed_targets"] == [TYPE]

    assert case.extract(config=_tools_config(case.tmp_path, other, "other.yaml")) == 0

    assert case.volume()["failed_targets"] == []
    assert len(case.derived()) == 1


def test_uns_008_the_worker_replays_the_tools_config() -> None:
    args = argparse.Namespace(
        invoked_argv=["extract", "--case-id", "c1", "--tools-config", "alt/tools.yaml", "--background"],
        secrets=None,
    )

    command = background._worker_command(args=args, operation_id="op1")  # noqa: SLF001 -- the worker's command line is the unit

    assert command[command.index("--tools-config") : command.index("--tools-config") + 2] == ["--tools-config", "alt/tools.yaml"]
    assert "--background" not in command


# ---------------------------------------------------------------------------
# UNS-015..018: NTFS volumes no profile matched (unmatched_volumes, ADR-0226)
# ---------------------------------------------------------------------------


class _Disks(_Disk):
    """``p1`` is an NTFS volume the test profile matches, ``p2`` an NTFS data volume it does not, ``p3`` an ext4 volume it does not."""

    def __init__(self, *, matched: bool = True) -> None:
        super().__init__(_volume(), [RUN_ONE, RUN_TWO])
        self.matched = matched
        #: Whether the data volume holds a file the copy target takes, without matching ``detect``.
        self.data_files = False

    def volumes(self) -> list[VolumeRef]:
        end = len(self.content) // 512 - 1
        found = [("p1", 1, "ntfs")] if self.matched else []
        found += [("p2", 2, "ntfs"), ("p3", 3, "ext4")]
        return [VolumeRef(partition_key=key, index=index, start_sector=0, end_sector=end, fs_type=fs_type) for key, index, fs_type in found]

    def iter_files(self, volume: VolumeRef, pattern: str) -> Iterator[FileRef]:
        if volume.partition_key == "p1":
            yield from super().iter_files(volume, pattern)
        elif self.data_files and fnmatch.fnmatchcase("/d/b.txt", pattern):
            yield FileRef(path="/d/b.txt", is_dir=False, size=6, inode="2")

    def exists(self, volume: VolumeRef, path: str, *, stream: str | None = None) -> bool:
        if path == "/d/shared":  # on both NTFS volumes
            return volume.partition_key in ("p1", "p2")
        return volume.partition_key == "p1" and super().exists(volume, path, stream=stream)

    def open_file(self, _volume: VolumeRef, _path: str, *, stream: str | None = None) -> Any:  # noqa: ANN401, ARG002
        return io.BytesIO(b"a file")


OPTED_IN = PROFILE + "    unmatched_volumes: true\n"


def _disks_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, profile: str = OPTED_IN, matched: bool = True) -> _Case:
    return _Case(tmp_path, monkeypatch, _Disks(matched=matched), profile=profile)


def _recorded_types(case: _Case) -> dict[str, list[str]]:
    return {
        volume["volume"]["partition_key"]: sorted(derived["type"] for derived in volume["derived_artifacts"]) for volume in case.manifest()["volumes"]
    }


def _extract(case: _Case, capsys: pytest.CaptureFixture[str], *extra: str) -> dict[str, Any]:
    capsys.readouterr()
    assert case.extract(*extra) == 0
    out = capsys.readouterr().out
    return json.loads(out) if out.startswith("{") else {"text": out}


def _is_noop(case: _Case, *extra: str) -> bool:
    before = case.manifest()["extracted_at"]
    assert case.extract(*extra) == 0
    return case.manifest()["extracted_at"] == before


@pytest.mark.parametrize("opted_in", [False, True])
def test_uns_015_only_an_unmatched_ntfs_volume_gets_the_target_and_only_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opted_in: bool
) -> None:
    case = _disks_case(tmp_path, monkeypatch, profile=OPTED_IN if opted_in else PROFILE)
    assert case.extract() == 0

    assert _recorded_types(case) == {"p1": ["file_collection", TYPE], "p2": [TYPE] if opted_in else [], "p3": []}
    volumes = {volume["volume"]["partition_key"]: volume for volume in case.manifest()["volumes"]}
    assert volumes["p2"]["profile_name"] == ("uns-test" if opted_in else None)
    assert volumes["p3"]["profile_name"] is None
    for key in ("p2", "p3"):
        assert volumes[key]["warnings"] == [f"W_EXTRACT_NO_MATCHING_PROFILE: {key}"]


def test_uns_015_a_data_disk_alone_is_covered_and_its_volume_is_not_counted_as_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    case = _disks_case(tmp_path, monkeypatch, matched=False)

    preview = _extract(case, capsys, "--dry-run")
    assert [(volume["partition_key"], volume["profile"], volume["skipped"]) for volume in preview["volumes"]] == [
        ("p2", "uns-test", False),
        ("p3", None, True),
    ]
    report = _extract(case, capsys)

    assert "1 volume(s) skipped" in report["text"] or report.get("skipped_volume_count") == 1
    assert _recorded_types(case) == {"p2": [TYPE], "p3": []}
    assert [profile["name"] for profile in case.manifest()["profiles"]] == ["uns-test"]


def test_uns_016_the_key_is_refused_on_any_other_target(tmp_path: Path) -> None:
    path = tmp_path / "p.yaml"
    path.write_text(PROFILE.replace('      - "/d/*"\n', '      - "/d/*"\n    unmatched_volumes: true\n'), encoding="utf-8")
    with pytest.raises(ExtractProfileError, match="E_EXTRACT_PROFILE_INVALID.*unmatched_volumes"):
        load_profile(path)


def test_uns_016_the_first_profile_of_the_hosts_os_that_asks_is_the_one_applied(tmp_path: Path) -> None:
    def written(name: str, text: str) -> Path:
        path = tmp_path / f"{name}.yaml"
        path.write_text(text.replace("name: uns-test", f"name: {name}"), encoding="utf-8")
        return path

    profiles = [
        load_profile(written("a-linux", OPTED_IN.replace("os: windows", "os: linux"))),
        load_profile(written("b-silent", PROFILE)),
        load_profile(written("c-first", OPTED_IN)),
        load_profile(written("d-second", OPTED_IN)),
    ]
    data_volume = VolumeRef(partition_key="p2", index=2, fs_type="ntfs")

    chosen = select_unmatched_target(profiles, data_volume, host_os="windows")

    assert chosen is not None
    assert (chosen[0].name, chosen[1].artifact_type.value) == ("c-first", TYPE)
    assert select_unmatched_target(profiles[1:2], data_volume, host_os="windows") is None
    assert select_unmatched_target(profiles, VolumeRef(partition_key="p3", index=3, fs_type="ext4"), host_os="windows") is None


def test_uns_017_reruns_treat_an_unmatched_volume_as_a_matched_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _disks_case(tmp_path, monkeypatch)
    set_mode(case.tool, "fail")
    assert case.extract() == 0
    assert {volume["volume"]["partition_key"]: volume["failed_targets"] for volume in case.manifest()["volumes"]}["p2"] == [TYPE]

    set_mode(case.tool, "ok")
    assert case.extract() == 0  # retried without --force
    assert _recorded_types(case)["p2"] == [TYPE]
    assert _is_noop(case)
    assert not _is_noop(case, "--force", "--confirm")
    assert case.extract("--partition", "p2") == 0
    assert _recorded_types(case)["p1"] == ["file_collection", TYPE]
    assert main(["prune-extracted", "--cases-dir", str(case.cases_dir), "--case-id", CASE_ID, "--host-id", HOST_ID, "--confirm"]) == 0
    assert not _is_noop(case)
    assert case.manifest()["materialized"] is True


def test_uns_017_turning_the_key_off_removes_only_the_unmatched_volumes_strings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _disks_case(tmp_path, monkeypatch)
    assert case.extract() == 0
    (published,) = [d["relative_path"] for v in case.manifest()["volumes"] if v["volume"]["partition_key"] == "p2" for d in v["derived_artifacts"]]

    case.profile_path.write_text(PROFILE, encoding="utf-8")
    assert case.extract() == 0

    assert _recorded_types(case) == {"p1": ["file_collection", TYPE], "p2": [], "p3": []}
    assert not (case.cases_dir / CASE_ID / published).exists()


def test_uns_017_a_change_between_the_forced_profile_and_the_unmatched_target_is_not_a_noop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _disks_case(tmp_path, monkeypatch, matched=False)
    case.disk.data_files = True
    forced, automatic = ("--profile", "uns-test"), ()
    assert case.extract() == 0
    assert _recorded_types(case)["p2"] == [TYPE]

    assert not _is_noop(case, *forced)
    assert _recorded_types(case)["p2"] == ["file_collection", TYPE]
    assert _is_noop(case, *forced)

    assert not _is_noop(case, *automatic)
    assert _recorded_types(case)["p2"] == [TYPE]
    assert _is_noop(case, *automatic)


def test_uns_018_the_dry_run_gives_the_size_of_the_free_clusters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    case = _disks_case(tmp_path, monkeypatch)

    items = _extract(case, capsys, "--dry-run")["impact"]["artifacts"]

    assert {(item["partition_key"], item["type"], item.get("unallocated_bytes")) for item in items} == {
        ("p1", "file_collection", None),
        ("p1", TYPE, 4 * CLUSTER),
        ("p2", TYPE, 4 * CLUSTER),
    }


@pytest.mark.parametrize(("before", "after"), [(PROFILE, OPTED_IN), (OPTED_IN, PROFILE)], ids=["opt-in", "opt-out"])
@pytest.mark.parametrize("tool_mode", ["ok", "fail"])
def test_uns_017_a_scoped_run_in_between_does_not_hide_the_change_from_the_other_volumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: str, after: str, tool_mode: str
) -> None:
    case = _disks_case(tmp_path, monkeypatch, profile=before)
    assert case.extract() == 0
    case.profile_path.write_text(after, encoding="utf-8")
    assert case.extract("--partition", "p1") == 0
    set_mode(case.tool, tool_mode)

    assert not _is_noop(case)

    (data_volume,) = [volume for volume in case.manifest()["volumes"] if volume["volume"]["partition_key"] == "p2"]
    if after == PROFILE:
        assert _recorded_types(case)["p2"] == []
    elif tool_mode == "ok":
        assert _recorded_types(case)["p2"] == [TYPE]
    else:
        assert data_volume["failed_targets"] == [TYPE]
    set_mode(case.tool, "ok")
    if any(volume["failed_targets"] for volume in case.manifest()["volumes"]):
        assert case.extract() == 0  # what could not be made is made now
    assert _is_noop(case)


@pytest.mark.parametrize("keeps_target", [True, False], ids=["target-kept", "target-removed"])
def test_uns_017_a_volume_that_comes_to_match_is_not_hidden_by_a_scoped_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keeps_target: bool
) -> None:
    case = _disks_case(tmp_path, monkeypatch)
    case.disk.data_files = True
    assert case.extract() == 0
    assert _recorded_types(case)["p2"] == [TYPE]

    changed = (OPTED_IN if keeps_target else PROFILE.split("  - artifact_type: unallocated_strings")[0]).replace("/d/a.txt", "/d/shared")
    case.profile_path.write_text(changed, encoding="utf-8")
    assert case.extract("--partition", "p1") == 0

    assert not _is_noop(case)
    assert _recorded_types(case)["p2"] == (["file_collection", TYPE] if keeps_target else ["file_collection"])
    assert _is_noop(case)


# ---------------------------------------------------------------------------
# A profile change recorded by a --partition run must still reach the other volumes
# ---------------------------------------------------------------------------

_BOTH = textwrap.dedent(
    """\
    schema_version: "1.0"
    name: uns-test
    os: windows
    detect:
      require_paths:
        - "/d/shared"
    targets:
      - artifact_type: file_collection
        paths:
          - "/d/*"
    """,
)
_ADDED_TARGET = '  - artifact_type: evtx_dir\n    paths:\n      - "/d/*"\n'


def test_a_copy_target_added_before_a_scoped_run_reaches_the_other_volume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _disks_case(tmp_path, monkeypatch, profile=_BOTH)
    case.disk.data_files = True  # p2 holds a file the copy targets take
    assert case.extract() == 0
    assert _recorded_types(case) == {"p1": ["file_collection"], "p2": ["file_collection"], "p3": []}

    case.profile_path.write_text(_BOTH + _ADDED_TARGET, encoding="utf-8")
    assert case.extract("--partition", "p1") == 0

    assert not _is_noop(case)
    assert _recorded_types(case)["p2"] == ["evtx_dir", "file_collection"]


def _digests(case: _Case) -> dict[str, str | None]:
    return {volume["volume"]["partition_key"]: volume["profile_sha256"] for volume in case.manifest()["volumes"]}


def _forget_digests(case: _Case) -> None:
    """The manifest as it was written before ``profile_sha256`` existed."""
    path = case.root / MANIFEST_FILENAME
    manifest = case.manifest()
    for volume in manifest["volumes"]:
        del volume["profile_sha256"]
    path.write_text(json.dumps(manifest), encoding="utf-8")


def test_dsk_022_an_ad_hoc_run_carries_the_profile_record_over(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _disks_case(tmp_path, monkeypatch, profile=_BOTH)
    case.disk.data_files = True
    assert case.extract() == 0
    before = _digests(case)
    assert before["p1"] == before["p2"]
    assert before["p1"]
    assert before["p3"] == "", "a profile run that applied none says so"

    assert case.extract("--path", "/d/*") == 0

    assert _digests(case) == before
    assert _is_noop(case)


def test_dsk_022_a_record_without_the_digest_stays_unknown_until_its_volume_is_extracted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _disks_case(tmp_path, monkeypatch, profile=_BOTH)
    case.disk.data_files = True
    assert case.extract() == 0
    _forget_digests(case)

    assert case.extract("--path", "/d/*") == 0
    assert set(_digests(case).values()) == {None}
    assert case.extract("--partition", "p1") == 0
    assert _digests(case)["p2"] is None
    assert _digests(case)["p3"] is None, "not knowing is not the same as no profile"

    assert not _is_noop(case)
    assert None not in _digests(case).values()
    assert _is_noop(case)


@pytest.mark.parametrize(("changed", "code"), [("p2", 0), ("p1", 1)], ids=["another-profile", "same-profile"])
def test_dsk_023_only_output_of_the_profile_applied_now_is_held_to_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], changed: str, code: int
) -> None:
    case = _disks_case(tmp_path, monkeypatch, profile=_BOTH)
    case.disk.data_files = True
    assert case.extract() == 0
    case.profile_path.write_text(_BOTH + "# changed\n", encoding="utf-8")
    assert case.extract("--partition", "p1") == 0  # p1 records the changed profile, p2 the earlier one
    # The bytes one volume gives are no longer the recorded ones.
    monkeypatch.setattr(
        case.disk, "open_file", lambda volume, _path, **_kwargs: io.BytesIO(b"B file" if volume.partition_key == changed else b"a file")
    )
    capsys.readouterr()

    assert case.extract("--force", "--confirm") == code

    assert ("E_EXTRACT_HASH_MISMATCH" in capsys.readouterr().err) is bool(code)


@pytest.mark.parametrize("change_profile", [False, True], ids=["same-profile", "changed-profile"])
def test_dsk_023_a_retry_after_a_failure_is_held_to_the_kept_result_only_under_the_same_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], change_profile: bool
) -> None:
    case = _disks_case(tmp_path, monkeypatch, matched=False)
    assert case.extract() == 0
    recorded = _digests(case)["p2"]
    assert recorded

    if change_profile:
        case.profile_path.write_text(OPTED_IN + "# changed\n", encoding="utf-8")
    set_mode(case.tool, "fail")
    assert case.extract("--force", "--confirm") == 0
    # Under the same profile what was kept is still that profile's; under another the volume holds both.
    assert _digests(case)["p2"] == (None if change_profile else recorded)

    set_mode(case.tool, "crlf")  # the retry writes other bytes than the kept result
    capsys.readouterr()
    code = case.extract()

    if change_profile:
        assert code == 0
        assert _digests(case)["p2"]
        assert _digests(case)["p2"] != recorded
        assert _is_noop(case)
    else:
        assert code != 0
        assert "E_EXTRACT_HASH_MISMATCH" in capsys.readouterr().err
        assert _digests(case)["p2"] == recorded
