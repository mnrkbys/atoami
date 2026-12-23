# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""ACO: ad-hoc ``--path`` checks its output names for collisions (docs/design/14 14.41, 15.4)."""

from __future__ import annotations

import errno
import fnmatch
import io
import json
import sys
from typing import TYPE_CHECKING, Any, Self

import pytest

from atoami.cli import main
from atoami.extract import extractor
from atoami.extract.image_source import FileRef, VolumeRef
from atoami.extract.manifest import MANIFEST_FILENAME
from tests.synthetic_image import build_disk_image
from tests.test_extract_command import CASE_ID, HOST_ID, _extract_argv, _prepare_case

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

NTFS = VolumeRef(partition_key="p2", index=2, fs_type="ntfs")
COLLISION = "W_EXTRACT_OUTPUT_COLLISION"
#: ``host__payload`` is what the ADS ``host:payload`` is written as, so these two sources name one output file.
PLAIN = "/host__payload"
STREAM = "/host:payload"


class _NtfsImage:
    """An NTFS volume holding ``files``, each with named streams, offering what extraction asks of an image."""

    #: ``path -> (content, {stream name: content})``
    files: dict[str, tuple[bytes, dict[str, bytes]]]

    def __init__(self, files: dict[str, tuple[bytes, dict[str, bytes]]]) -> None:
        self.files = files

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def volumes(self) -> list[VolumeRef]:
        return [NTFS]

    def iter_files(self, _volume: VolumeRef, pattern: str) -> Iterator[FileRef]:
        for path, (content, _streams) in self.files.items():
            if fnmatch.fnmatchcase(path, pattern):
                yield FileRef(path=path, is_dir=False, size=len(content))

    def iter_streams(self, _volume: VolumeRef, path: str, pattern: str) -> Iterator[str]:
        yield from (name for name in self.files[path][1] if fnmatch.fnmatchcase(name, pattern))

    def exists(self, _volume: VolumeRef, path: str, *, stream: str | None = None) -> bool:
        return path in self.files and (stream is None or stream in self.files[path][1])

    def open_file(self, _volume: VolumeRef, path: str, *, stream: str | None = None) -> io.BytesIO:
        content, streams = self.files[path]
        return io.BytesIO(content if stream is None else streams[stream])

    def iter_tree(self, _volume: VolumeRef, _directory: str) -> Iterator[FileRef]:
        return iter(())


#: The two sources of ACO-001, and an unrelated file.
_COLLIDING = {
    "/host": (b"carrier", {"payload": b"stream bytes"}),
    PLAIN: (b"plain file", {}),
    "/other.txt": (b"other", {}),
}


def _case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, tuple[bytes, dict[str, bytes]]] | None = None) -> Path:
    cases_dir, _ = _prepare_case(tmp_path, build_disk_image())
    image = _NtfsImage(_COLLIDING if files is None else files)
    monkeypatch.setattr("atoami.cli.extract_command.open_image", lambda _path, **_options: image)
    return cases_dir


def _paths(*patterns: str) -> list[str]:
    return [argument for pattern in patterns for argument in ("--path", pattern)]


def _manifest(cases_dir: Path) -> dict[str, Any]:
    root = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"
    return json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))


def _records(cases_dir: Path) -> dict[str, dict[str, Any]]:
    """The recorded files by source path."""
    return {
        file["source_path"]: file
        for volume in _manifest(cases_dir)["volumes"]
        for derived in volume["derived_artifacts"]
        for file in derived["files"]
    }


def _warnings(cases_dir: Path) -> list[str]:
    return [warning for warning in _manifest(cases_dir)["warnings"] if warning.startswith(COLLISION)]


def _patterns(cases_dir: Path) -> list[str]:
    return [pattern for volume in _manifest(cases_dir)["volumes"] for pattern in volume["adhoc_patterns"]]


def _output(cases_dir: Path) -> Path:
    return cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2" / "file_collection"


def test_aco_001_one_request_skips_the_later_of_two_sources_that_share_an_output_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir = _case(tmp_path, monkeypatch)

    assert main(_extract_argv(cases_dir, *_paths(PLAIN, STREAM, "/other.txt"))) == 0

    # ``host:payload`` sorts before ``host__payload``, so the stream is the one kept.
    assert sorted(_records(cases_dir)) == ["/host:payload", "/other.txt"]
    assert (_output(cases_dir) / "host__payload").read_bytes() == b"stream bytes"
    [warning] = _warnings(cases_dir)
    assert "host__payload" in warning
    assert STREAM in warning
    assert PLAIN in warning
    assert sorted(_patterns(cases_dir)) == sorted([PLAIN, STREAM, "/other.txt"])


def test_aco_002_a_later_request_does_not_replace_a_file_an_earlier_one_extracted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir = _case(tmp_path, monkeypatch)
    assert main(_extract_argv(cases_dir, *_paths(PLAIN))) == 0
    before = _records(cases_dir)[PLAIN]

    assert main(_extract_argv(cases_dir, *_paths(STREAM))) == 0

    assert _records(cases_dir) == {PLAIN: before}
    assert (_output(cases_dir) / "host__payload").read_bytes() == b"plain file"
    [warning] = _warnings(cases_dir)
    assert STREAM in warning
    assert PLAIN in warning
    assert sorted(_patterns(cases_dir)) == sorted([PLAIN, STREAM])


def test_aco_003_withdrawing_a_pattern_does_not_change_which_of_two_colliding_files_remains(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir = _case(tmp_path, monkeypatch)
    assert main(_extract_argv(cases_dir, *_paths(PLAIN, "/other.txt"))) == 0
    assert main(_extract_argv(cases_dir, *_paths(STREAM))) == 0

    # An unrelated pattern goes: the recorded file stays, and the skipped one is still skipped.
    assert main(_extract_argv(cases_dir, "--drop-path", "/other.txt", "--confirm")) == 0

    assert sorted(_records(cases_dir)) == [PLAIN]
    assert (_output(cases_dir) / "host__payload").read_bytes() == b"plain file"
    assert len(_warnings(cases_dir)) == 1
    assert sorted(_patterns(cases_dir)) == sorted([PLAIN, STREAM])

    # The winner's pattern goes: nothing holds the name any more, so the other file is extracted.
    assert main(_extract_argv(cases_dir, "--drop-path", PLAIN, "--confirm")) == 0

    assert sorted(_records(cases_dir)) == [STREAM]
    assert (_output(cases_dir) / "host__payload").read_bytes() == b"stream bytes"
    assert _warnings(cases_dir) == []


def test_aco_011_a_split_request_keeps_the_file_extracted_first_and_records_the_same_patterns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    together_dir = _case(tmp_path / "together", monkeypatch)
    assert main(_extract_argv(together_dir, *_paths(PLAIN, STREAM))) == 0

    apart_dir = _case(tmp_path / "apart", monkeypatch)
    assert main(_extract_argv(apart_dir, *_paths(PLAIN))) == 0
    assert main(_extract_argv(apart_dir, *_paths(STREAM))) == 0

    assert sorted(_records(together_dir)) == [STREAM]
    assert sorted(_records(apart_dir)) == [PLAIN]
    assert sorted(_patterns(together_dir)) == sorted(_patterns(apart_dir)) == sorted([PLAIN, STREAM])


def test_aco_008_a_reservation_the_host_cannot_answer_refuses_the_request_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cases_dir = _case(tmp_path, monkeypatch)
    capsys.readouterr()

    def _refuse_mkdtemp(*_args: object, **_kwargs: object) -> str:
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(extractor.tempfile, "mkdtemp", _refuse_mkdtemp)

    assert main(_extract_argv(cases_dir, *_paths("/other.txt"))) == 1

    assert "E_EXTRACT_IO_FAILED" in capsys.readouterr().err
    assert not (cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="only a case-insensitive host resolves Foo and foo to one file")
def test_aco_007_windows_skips_the_later_of_two_sources_that_differ_only_in_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir = _case(tmp_path, monkeypatch, {"/Dir/Foo": (b"upper", {}), "/Dir/foo": (b"lower", {})})

    assert main(_extract_argv(cases_dir, *_paths("/Dir/*"))) == 0

    assert sorted(_records(cases_dir)) == ["/Dir/Foo"]
    [warning] = _warnings(cases_dir)
    assert "/Dir/Foo" in warning
    assert "/Dir/foo" in warning


# -- a profile and ad-hoc files in one output directory ------------------------------------------------------------

_PROFILE_SOURCE = "/Windows/System32/config/SYSTEM"
#: A hive of the profile's, flattened to ``SYSTEM``, and a file at the volume root that ad-hoc output writes as ``SYSTEM`` too.
_HIVES = {_PROFILE_SOURCE: (b"profile hive", {}), "/SYSTEM": (b"root file", {})}


def _profile_argv(cases_dir: Path, tmp_path: Path, *, source: str = _PROFILE_SOURCE, preserve: bool = False) -> list[str]:
    """Extract with a profile whose one registry_dir target takes ``source``, flattened or at its volume path."""
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir(exist_ok=True)
    (profiles_dir / "hive.yaml").write_text(
        f"""
schema_version: "1.0"
name: hive-only
os: windows
detect:
  require_paths:
    - "{_PROFILE_SOURCE}"
targets:
  - artifact_type: registry_dir
    preserve_paths: {str(preserve).lower()}
    paths:
      - "{source}"
""",
        encoding="utf-8",
    )
    return _extract_argv(cases_dir, "--profiles-dir", str(profiles_dir))


def _registry_output(cases_dir: Path) -> Path:
    return _output(cases_dir).parent / "registry_dir"


def test_aco_004_a_profile_file_that_collides_with_a_recorded_adhoc_file_refuses_the_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cases_dir = _case(tmp_path, monkeypatch, _HIVES)
    assert main(_extract_argv(cases_dir, *_paths("/SYSTEM"), "--as-artifact-type", "registry_dir")) == 0
    before = _manifest(cases_dir)
    capsys.readouterr()

    assert main(_profile_argv(cases_dir, tmp_path)) == 1

    error = capsys.readouterr().err
    assert "E_EXTRACT_PROFILE_INVALID" in error
    assert "/SYSTEM" in error
    assert _PROFILE_SOURCE in error
    assert "--drop-path" in error
    assert _manifest(cases_dir) == before
    assert (_registry_output(cases_dir) / "SYSTEM").read_bytes() == b"root file"


def test_aco_005_an_adhoc_file_that_collides_with_a_profile_file_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir = _case(tmp_path, monkeypatch, _HIVES)
    assert main(_profile_argv(cases_dir, tmp_path)) == 0
    before = _records(cases_dir)[_PROFILE_SOURCE]

    assert main(_extract_argv(cases_dir, *_paths("/SYSTEM"), "--as-artifact-type", "registry_dir")) == 0

    assert _records(cases_dir) == {_PROFILE_SOURCE: before}
    assert (_registry_output(cases_dir) / "SYSTEM").read_bytes() == b"profile hive"
    [warning] = _warnings(cases_dir)
    assert "/SYSTEM" in warning
    assert _PROFILE_SOURCE in warning


# -- a source both origins reach ------------------------------------------------------------------------------------

_SOFTWARE = "/Windows/System32/config/SOFTWARE"
_SHARED_FILES = {_PROFILE_SOURCE: (b"system hive", {}), _SOFTWARE: (b"software hive", {})}
#: Ad-hoc output keeps the volume path, which is also where a ``preserve_paths`` target writes.
_ADHOC_SHARED = [*_paths(_PROFILE_SOURCE), "--as-artifact-type", "registry_dir"]
_PRESERVED = "Windows/System32/config/SYSTEM"


def _shared_record(cases_dir: Path) -> dict[str, Any]:
    return _records(cases_dir)[_PROFILE_SOURCE]


@pytest.mark.parametrize("profile_first", [True, False], ids=["profile-then-path", "path-then-profile"])
def test_aco_006_a_source_both_origins_reach_is_one_profile_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile_first: bool) -> None:
    cases_dir = _case(tmp_path, monkeypatch, _SHARED_FILES)
    profile = _profile_argv(cases_dir, tmp_path, preserve=True)
    adhoc = _extract_argv(cases_dir, *_ADHOC_SHARED)

    for argv in (profile, adhoc) if profile_first else (adhoc, profile):
        assert main(argv) == 0

    assert _shared_record(cases_dir)["origin"] == "profile"
    assert _warnings(cases_dir) == []
    assert _patterns(cases_dir) == [_PROFILE_SOURCE]
    # The request counts as satisfied: asking again changes nothing.
    manifest = _manifest(cases_dir)
    assert main(adhoc) == 0
    assert _manifest(cases_dir) == manifest

    # Withdrawing the ad-hoc request clears the pattern and keeps the profile's file.
    assert main(_extract_argv(cases_dir, "--drop-adhoc", "--confirm")) == 0
    assert _patterns(cases_dir) == []
    assert _shared_record(cases_dir)["origin"] == "profile"
    assert (_registry_output(cases_dir) / _PRESERVED).read_bytes() == b"system hive"


def test_aco_006_a_pattern_whose_matches_were_all_skipped_is_still_withdrawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir = _case(tmp_path, monkeypatch, _HIVES)
    assert main(_profile_argv(cases_dir, tmp_path)) == 0
    assert main(_extract_argv(cases_dir, *_paths("/SYSTEM"), "--as-artifact-type", "registry_dir")) == 0
    assert _patterns(cases_dir) == ["/SYSTEM"]
    assert [file["origin"] for file in _records(cases_dir).values()] == ["profile"]

    assert main(_extract_argv(cases_dir, "--drop-adhoc", "--confirm")) == 0

    assert _patterns(cases_dir) == []
    assert (_registry_output(cases_dir) / "SYSTEM").read_bytes() == b"profile hive"


def test_aco_009_a_pruned_shared_file_is_extracted_again_and_checked_against_its_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases_dir = _case(tmp_path, monkeypatch, _SHARED_FILES)
    assert main(_profile_argv(cases_dir, tmp_path, preserve=True)) == 0
    assert main(_extract_argv(cases_dir, *_ADHOC_SHARED)) == 0
    recorded = _shared_record(cases_dir)
    assert recorded["origin"] == "profile"
    assert main(["prune-extracted", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--confirm"]) == 0
    assert not (_registry_output(cases_dir) / _PRESERVED).exists()

    assert main(_extract_argv(cases_dir, *_ADHOC_SHARED)) == 0

    assert (_registry_output(cases_dir) / _PRESERVED).read_bytes() == b"system hive"
    assert _shared_record(cases_dir) == recorded
    assert recorded["origin"] == "profile"
    assert _manifest(cases_dir)["materialized"] is True


def test_aco_009_a_pruned_shared_file_that_no_longer_matches_its_hash_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    files = dict(_SHARED_FILES)
    cases_dir = _case(tmp_path, monkeypatch, files)
    assert main(_profile_argv(cases_dir, tmp_path, preserve=True)) == 0
    assert main(_extract_argv(cases_dir, *_ADHOC_SHARED)) == 0
    assert main(["prune-extracted", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--confirm"]) == 0
    files[_PROFILE_SOURCE] = (b"changed hive", {})
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, *_ADHOC_SHARED)) == 1

    assert "E_EXTRACT_HASH_MISMATCH" in capsys.readouterr().err


def test_aco_010_a_profile_that_stops_producing_the_shared_file_takes_it_away_until_path_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases_dir = _case(tmp_path, monkeypatch, _SHARED_FILES)
    assert main(_profile_argv(cases_dir, tmp_path, preserve=True)) == 0
    assert main(_extract_argv(cases_dir, *_ADHOC_SHARED)) == 0

    assert main([*_profile_argv(cases_dir, tmp_path, source=_SOFTWARE, preserve=True), "--force", "--confirm"]) == 0

    assert _PROFILE_SOURCE not in _records(cases_dir)
    assert not (_registry_output(cases_dir) / _PRESERVED).exists()
    assert _patterns(cases_dir) == [_PROFILE_SOURCE]

    # The pattern is recorded, so the same request is a no-op ...
    manifest = _manifest(cases_dir)
    assert main(_extract_argv(cases_dir, *_ADHOC_SHARED)) == 0
    assert _manifest(cases_dir) == manifest
    assert _PROFILE_SOURCE not in _records(cases_dir)

    # ... and --force takes the file again, as an ad-hoc record.
    assert main(_extract_argv(cases_dir, *_ADHOC_SHARED, "--force", "--confirm")) == 0
    assert _shared_record(cases_dir)["origin"] == "adhoc"
    assert (_registry_output(cases_dir) / _PRESERVED).read_bytes() == b"system hive"


def test_aco_009_a_present_shared_file_that_was_modified_is_refused_and_the_record_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cases_dir = _case(tmp_path, monkeypatch, _SHARED_FILES)
    assert main(_profile_argv(cases_dir, tmp_path, preserve=True)) == 0
    manifest = _manifest(cases_dir)
    published = _registry_output(cases_dir) / _PRESERVED
    published.write_bytes(b"corrupted local copy")
    capsys.readouterr()

    assert main(_extract_argv(cases_dir, *_ADHOC_SHARED)) == 1

    assert "E_EXTRACT_HASH_MISMATCH" in capsys.readouterr().err
    assert _manifest(cases_dir) == manifest
    assert published.read_bytes() == b"corrupted local copy"
