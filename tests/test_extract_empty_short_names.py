# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""ESN: an empty file whose name has the shape of a short name is not extracted (docs/design/14 14.43, 15.4, ADR-0155)."""

from __future__ import annotations

import fnmatch
import io
import json
from typing import TYPE_CHECKING, Any, ClassVar, Self

import pytest

from atoami.cli import main
from atoami.extract import extractor
from atoami.extract.image_source import FileRef, VolumeRef
from atoami.extract.manifest import MANIFEST_FILENAME
from atoami.extract.profile import ExtractTarget
from tests.synthetic_image import build_disk_image
from tests.test_extract_command import CASE_ID, HOST_ID, _extract_argv, _prepare_case

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

NTFS = VolumeRef(partition_key="p2", index=2, fs_type="ntfs")
SKIPPED = "W_EXTRACT_EMPTY_SHORT_NAME"
MISSING = "W_EXTRACT_TARGET_MISSING"

#: ``path -> (unnamed stream content, {named stream: content})``
Files = dict[str, tuple[bytes, dict[str, bytes]]]


class _NtfsImage:
    """An NTFS volume of ``files`` and the directories above them, offering what planning and extraction ask of an image."""

    #: The files a real reader opens to construct itself; a fake image has none, so a preview finds no record that fits it.
    members: ClassVar[list[Path]] = []

    def __init__(self, files: Files) -> None:
        self.files = files

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def volumes(self) -> list[VolumeRef]:
        return [NTFS]

    def _directories(self) -> set[str]:
        return {path.rsplit("/", 1)[0] for path in self.files if path.count("/") > 1} | {
            "/".join(path.split("/")[:depth]) for path in self.files for depth in range(2, path.count("/"))
        }

    def iter_files(self, _volume: VolumeRef, pattern: str) -> Iterator[FileRef]:
        for path, (content, _streams) in self.files.items():
            if fnmatch.fnmatchcase(path, pattern):
                yield FileRef(path=path, is_dir=False, size=len(content), inode="1")
        for directory in sorted(self._directories()):
            if fnmatch.fnmatchcase(directory, pattern):
                yield FileRef(path=directory, is_dir=True)

    def iter_tree(self, _volume: VolumeRef, directory: str) -> Iterator[FileRef]:
        for path, (content, _streams) in sorted(self.files.items()):
            if path.startswith(f"{directory}/"):
                yield FileRef(path=path, is_dir=False, size=len(content), inode="1")

    def iter_streams(self, _volume: VolumeRef, path: str, pattern: str, *, strict: bool = False) -> Iterator[str]:  # noqa: ARG002
        yield from (name for name in self.files[path][1] if fnmatch.fnmatchcase(name, pattern))

    def exists(self, _volume: VolumeRef, path: str, *, stream: str | None = None) -> bool:
        return path in self.files and (stream is None or stream in self.files[path][1])

    def open_file(self, _volume: VolumeRef, path: str, *, stream: str | None = None) -> io.BytesIO:
        content, streams = self.files[path]
        return io.BytesIO(content if stream is None else streams[stream])


def _plan(files: Files, **target: Any) -> tuple[list[str], list[str]]:  # noqa: ANN401 -- the target keys under test
    """The planned source paths and the warnings of one profile target."""
    warnings: list[str] = []
    with extractor._destination_probe_dir(None) as probe_dir:  # noqa: SLF001
        artifact = extractor._plan_target(  # noqa: SLF001
            _NtfsImage(files),  # type: ignore[arg-type]
            NTFS,
            ExtractTarget(artifact_type="file_collection", **target),
            warnings,
            extractor._DestinationReservations(probe_dir),  # noqa: SLF001
        )
    return [file.source_path for file in artifact.files], warnings


def _adhoc(files: Files, *patterns: str) -> tuple[list[str], list[str]]:
    plan = extractor.build_adhoc_plan(_NtfsImage(files), list(patterns), artifact_type="file_collection")  # type: ignore[arg-type]
    return (
        [file.source_path for _volume, artifact in plan.planned_artifacts() for file in artifact.files],
        [warning for volume in plan.volumes for warning in volume.warnings],
    )


def _empty(*names: str) -> Files:
    return {f"/d/{name}": (b"", {}) for name in names}


@pytest.mark.parametrize("name", ["EXPAND~1.PF", "MANIFE~1", "INDEX-~1", "A~1", "AB~12345", "TEMP_1~1.A9A", "4C5AB8~1"])
def test_esn_001_a_name_with_the_shape_of_a_short_name_is_skipped(name: str) -> None:
    planned, warnings = _plan(_empty(name), paths=["/d/*"])

    assert planned == []
    assert warnings == [f"{SKIPPED}: p2 /d/{name}"]


@pytest.mark.parametrize(
    "name",
    [
        "Expand~1.pf",
        "EXPAND~1.JSON",
        "ABCDEFG~1",
        "AB~123456",
        "EXPAND~.PF",
        "EXP~1A.PF",
        "~1.PF",
        "EXPAND~1.",
        "EXP AN~1",
        "EXPAND~1.P.F",
        "SYSTEM",
        "NTUSER.DAT",
    ],
)
def test_esn_001_any_other_name_is_extracted(name: str) -> None:
    planned, warnings = _plan(_empty(name), paths=["/d/*"])

    assert planned == [f"/d/{name}"]
    assert warnings == []


def test_esn_002_only_a_file_without_data_in_any_stream_is_empty() -> None:
    files: Files = {
        "/d/FULL~1.PF": (b"x", {}),
        "/d/ADS~1.PF": (b"", {"payload": b"data"}),
        "/d/EMPTY~1": (b"", {"payload": b""}),
    }

    planned, warnings = _plan(files, paths=["/d/*"])

    assert sorted(planned) == ["/d/ADS~1.PF", "/d/FULL~1.PF"]
    assert warnings == [f"{SKIPPED}: p2 /d/EMPTY~1"]


def test_esn_004_a_pattern_whose_matches_were_all_skipped_is_not_a_missing_target() -> None:
    files = _empty("EXPAND~1.PF")

    for key in ("paths", "optional_paths"):
        _planned, warnings = _plan(files, **{key: ["/d/EXPAND~1.PF"]})
        assert warnings == [f"{SKIPPED}: p2 /d/EXPAND~1.PF"]
    _planned, warnings = _plan(files, paths=["/d/*"])
    assert not any(warning.startswith(MISSING) for warning in warnings)


def test_esn_005_every_route_that_copies_the_unnamed_stream_skips_the_file() -> None:
    files: Files = {
        "/d/EXPAND~1.PF": (b"", {}),
        "/Users/jdoe/MANIFE~1": (b"", {}),
        "/Users/jdoe/AppData/Tree/LOGOLD~1.TMP": (b"", {}),
        "/Users/jdoe/AppData/Tree/keep.txt": (b"k", {}),
    }

    for target in (
        {"paths": ["/d/EXPAND~1.PF"]},
        {"optional_paths": ["/d/EXPAND~1.PF"]},
        {"per_user_paths": ["/Users/{username}/MANIFE~1"]},
    ):
        planned, warnings = _plan(files, **target)
        assert planned == []
        assert len(warnings) == 1
        assert warnings[0].startswith(f"{SKIPPED}: p2 /")

    planned, warnings = _plan(files, per_user_trees=["/Users/{username}/AppData/Tree"])
    assert planned == ["/Users/jdoe/AppData/Tree/keep.txt"]
    assert warnings == [f"{SKIPPED}: p2 /Users/jdoe/AppData/Tree/LOGOLD~1.TMP"]

    planned, warnings = _adhoc(files, "/d/EXPAND~1.PF")
    assert planned == []
    assert warnings == [f"{SKIPPED}: p2 /d/EXPAND~1.PF"]


def test_esn_005_a_named_stream_source_is_not_judged() -> None:
    files: Files = {"/d/EXPAND~1.PF": (b"", {"x.pf": b"", "y.pf": b""})}

    planned, warnings = _adhoc(files, "/d/EXPAND~1.PF:x.pf", "/d/EXPAND~1.PF:*.pf")

    assert planned == ["/d/EXPAND~1.PF:x.pf", "/d/EXPAND~1.PF:y.pf"]
    assert warnings == []


def test_esn_004_overlapping_patterns_report_the_skipped_file_once_and_no_missing_target() -> None:
    files = _empty("EXPAND~1.PF")
    expected = [f"{SKIPPED}: p2 /d/EXPAND~1.PF"]

    for target in (
        {"paths": ["/d/*", "/d/EXPAND~1.PF"]},
        {"paths": ["/d/EXPAND~1.PF"], "optional_paths": ["/d/*"]},
        {"paths": ["/d/EXPAND~1.PF"], "per_user_paths": ["/d/{username}"]},
    ):
        planned, warnings = _plan(files, **target)
        assert planned == []
        assert warnings[: len(expected)] == expected
        assert not any(warning.startswith(MISSING) for warning in warnings if "EXPAND" in warning)

    planned, warnings = _adhoc(files, "/d/*", "/d/EXPAND~1.PF")
    assert planned == []
    assert warnings == expected


def test_esn_004_a_user_path_and_a_path_that_reach_one_skipped_file_report_it_once() -> None:
    files: Files = {"/Users/jdoe/MANIFE~1": (b"", {})}

    planned, warnings = _plan(files, paths=["/Users/*/MANIFE~1"], per_user_paths=["/Users/{username}/MANIFE~1"])

    assert planned == []
    assert warnings == [f"{SKIPPED}: p2 /Users/jdoe/MANIFE~1"]


def test_esn_002_a_file_whose_streams_cannot_be_listed_or_read_is_extracted() -> None:
    class _Unlistable(_NtfsImage):
        def iter_streams(self, volume: VolumeRef, path: str, pattern: str, *, strict: bool = False) -> Iterator[str]:
            if strict:
                msg = f"E_EXTRACT_IO_FAILED: cannot list the streams of {path}"
                raise RuntimeError(msg)
            return super().iter_streams(volume, path, pattern)

    class _Unreadable(_NtfsImage):
        def open_file(self, volume: VolumeRef, path: str, *, stream: str | None = None) -> io.BytesIO:
            if stream is not None:
                msg = f"E_EXTRACT_IO_FAILED: cannot read {path}:{stream}"
                raise RuntimeError(msg)
            return super().open_file(volume, path, stream=stream)

    for image in (_Unlistable(_empty("EXPAND~1.PF")), _Unreadable({"/d/EXPAND~1.PF": (b"", {"payload": b""})})):
        plan = extractor.build_adhoc_plan(image, ["/d/*"], artifact_type="file_collection")  # type: ignore[arg-type]

        assert [file.source_path for _volume, artifact in plan.planned_artifacts() for file in artifact.files] == ["/d/EXPAND~1.PF"]
        assert not any(warning.startswith(SKIPPED) for volume in plan.volumes for warning in volume.warnings)


@pytest.mark.parametrize("names", [("EXPAND.EXE-B4BCC1B9.pf", "EXPAND~1.PF"), ("EXPAND~1.PF", "EXPAND.EXE-B4BCC1B9.pf")])
def test_esn_006_the_long_name_is_kept_whatever_the_order_of_the_names(names: tuple[str, str]) -> None:
    files: Files = {f"/d/{name}": (b"" if "~" in name else b"data", {}) for name in names}

    planned, warnings = _plan(files, paths=["/d/*"])

    assert planned == ["/d/EXPAND.EXE-B4BCC1B9.pf"]
    assert warnings == [f"{SKIPPED}: p2 /d/EXPAND~1.PF"]


def _case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: Files) -> Path:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    image = _NtfsImage(files)
    monkeypatch.setattr("atoami.cli.extract_command.open_image", lambda _path, **_options: image)
    return cases_dir


def test_esn_003_the_warning_reaches_the_dry_run_and_the_manifest_and_the_file_is_not_recorded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    files: Files = {"/d/EXPAND~1.PF": (b"", {}), "/d/keep.txt": (b"kept", {})}
    cases_dir = _case(tmp_path, monkeypatch, files)
    argv = _extract_argv(cases_dir, "--path", "/d/*")
    expected = f"{SKIPPED}: p2 /d/EXPAND~1.PF"

    assert main([*argv, "--dry-run"]) == 0
    assert expected in capsys.readouterr().out
    assert main(argv) == 0

    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"
    manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert expected in manifest["warnings"]
    recorded = [file["source_path"] for volume in manifest["volumes"] for derived in volume["derived_artifacts"] for file in derived["files"]]
    assert recorded == ["/d/keep.txt"]
