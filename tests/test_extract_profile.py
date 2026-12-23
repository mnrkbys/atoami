# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Extraction profile loading, validation and volume matching."""

from __future__ import annotations

import errno
import fnmatch
import io
import os
import re
from pathlib import Path

import pytest

from atoami.extract import extractor
from atoami.extract.extractor import (
    ExtractError,
    ExtractionPlan,
    PlannedArtifact,
    PlannedFile,
    PlannedVolume,
    artifact_output_dir,
    build_adhoc_plan,
    build_plan,
    check_path_lengths,
    materialize,
)
from atoami.extract.image_source import FileRef, VolumeRef, open_image
from atoami.extract.profile import (
    DEFAULT_PROFILES_DIR,
    ExtractProfile,
    ExtractProfileError,
    is_stream_glob,
    load_profile,
    load_profiles,
    select_profile,
    split_ads_pattern,
)
from tests.synthetic_image import build_disk_image, build_tar_filesystem

VALID_PROFILE = """
schema_version: "1.0"
name: test-windows
os: windows
detect:
  require_paths:
    - "/Windows/System32/config/SYSTEM"
targets:
  - artifact_type: evtx_dir
    paths:
      - "/Windows/System32/winevt/Logs/*.evtx"
"""


def _write_profile(tmp_path: Path, text: str, name: str = "p.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_shipped_windows_profile_is_valid():
    profiles = load_profiles(DEFAULT_PROFILES_DIR)
    names = [p.name for p in profiles]
    assert "windows-default" in names

    windows = next(p for p in profiles if p.name == "windows-default")
    lnk = next(target for target in windows.targets if target.artifact_type == "lnk_dir")
    jumplist = next(target for target in windows.targets if target.artifact_type == "jumplist_dir")
    prefetch = next(target for target in windows.targets if target.artifact_type == "prefetch_dir")
    # The second pattern reaches prefetch written for an ADS-hosted executable, which
    # NTFS stores as a named stream on a base file that does not end in .pf (15.4節).
    assert prefetch.paths == ["/Windows/Prefetch/*.pf", "/Windows/Prefetch/*:*.pf"]
    assert lnk.per_user_paths == ["/Users/{username}/AppData/Roaming/Microsoft/Windows/Recent/*.lnk"]
    assert jumplist.per_user_paths == [
        "/Users/{username}/AppData/Roaming/Microsoft/Windows/Recent/AutomaticDestinations/*.automaticDestinations-ms",
        "/Users/{username}/AppData/Roaming/Microsoft/Windows/Recent/CustomDestinations/*.customDestinations-ms",
    ]
    # The whole Repository directory, not named members: the MAPPING<n>.MAP count is
    # not fixed and the runner resolves the members itself (3.1.4節).
    wmi = next(target for target in windows.targets if target.artifact_type == "wmi_repository_dir")
    assert wmi.paths == ["/Windows/System32/wbem/Repository/*"]
    assert windows.os == "windows"
    assert windows.sha256 is not None
    assert {t.artifact_type for t in windows.targets} >= {"evtx_dir", "registry_dir", "prefetch_dir", "wmi_repository_dir"}


def test_shipped_windows_profile_pairs_every_hive_with_its_transaction_logs():
    """RECmd/AmcacheParser replay .LOG1/.LOG2 only from the hive's own directory (15.4節).

    A hive added to the profile without its logs looks like it works: if that hive is
    dirty the tool aborts it, exits 0 and writes nothing, so the capability reports
    zero records. The pairing is asserted rather than left to the reviewer of the YAML.
    """
    windows = next(p for p in load_profiles(DEFAULT_PROFILES_DIR) if p.name == "windows-default")
    targets = [target for target in windows.targets if target.artifact_type in {"registry_dir", "amcache_dir"}]
    patterns = [pattern for target in targets for pattern in (*target.paths, *target.optional_paths, *target.per_user_paths)]

    # AmcacheParser also reads the SQLite databases beside Amcache.hve, and their -wal and -journal (3.1.5節, ADR-0110).
    # They sit in optional_paths: a volume before Windows 11 26H1 has none, and their absence must not warn (design 15.4).
    databases = [pattern for pattern in patterns if pattern.endswith((".db", ".db-wal", ".db-journal"))]
    hives = [pattern for pattern in patterns if not pattern.endswith((".LOG1", ".LOG2")) and pattern not in databases]

    assert databases == [f"/Windows/AppCompat/Programs/*.{suffix}" for suffix in ("db", "db-wal", "db-journal")]
    assert len(hives) == 7  # SYSTEM / SOFTWARE / SAM / SECURITY / NTUSER.DAT / UsrClass.dat / Amcache.hve
    for hive in hives:
        assert f"{hive}.LOG1" in patterns
        assert f"{hive}.LOG2" in patterns
    # Per hive, not per directory: "config/*.LOG1" would drag in the logs of hives the
    # profile deliberately does not collect (COMPONENTS, DRIVERS, ...).
    assert not [pattern for pattern in patterns if "*" in pattern and pattern not in databases]


def test_profile_records_its_own_hash(tmp_path):
    path = _write_profile(tmp_path, VALID_PROFILE)
    first = load_profile(path)
    second = load_profile(path)
    assert first.sha256 == second.sha256
    assert first.source_path == path


def test_target_rejects_both_copy_and_generate(tmp_path):
    text = """
schema_version: "1.0"
name: bad
os: linux
targets:
  - artifact_type: bodyfile
    paths: ["/etc/fstab"]
    generate: filesystem_timeline
"""
    with pytest.raises(ExtractProfileError, match="E_EXTRACT_PROFILE_INVALID"):
        load_profile(_write_profile(tmp_path, text))


def test_target_rejects_neither_copy_nor_generate(tmp_path):
    text = """
schema_version: "1.0"
name: bad
os: linux
targets:
  - artifact_type: evtx_dir
"""
    with pytest.raises(ExtractProfileError, match="E_EXTRACT_PROFILE_INVALID"):
        load_profile(_write_profile(tmp_path, text))


def test_unsupported_schema_version_is_rejected(tmp_path):
    text = VALID_PROFILE.replace('"1.0"', '"2.0"')
    with pytest.raises(ExtractProfileError, match="E_EXTRACT_PROFILE_INVALID"):
        load_profile(_write_profile(tmp_path, text))


def test_malformed_schema_version_is_rejected(tmp_path):
    text = VALID_PROFILE.replace('"1.0"', '"v1"')
    with pytest.raises(ExtractProfileError, match="E_EXTRACT_PROFILE_INVALID"):
        load_profile(_write_profile(tmp_path, text))


def test_missing_profiles_directory_is_rejected(tmp_path):
    with pytest.raises(ExtractProfileError, match="profiles directory not found"):
        load_profiles(tmp_path / "absent")


def test_select_profile_matches_only_the_system_volume(tmp_path):
    image_path = tmp_path / "disk.raw"
    image_path.write_bytes(build_disk_image())
    profiles = load_profiles(DEFAULT_PROFILES_DIR)

    with open_image(image_path) as image:
        selected = {v.partition_key: select_profile(profiles, image, v, host_os="windows") for v in image.volumes()}

    assert selected["p0"] is None
    assert selected["p1"] is None
    assert selected["p3"] is None
    assert selected["p2"] is not None
    assert selected["p2"].name == "windows-default"


def test_select_profile_rejects_unknown_requested_name(tmp_path):
    image_path = tmp_path / "disk.raw"
    image_path.write_bytes(build_disk_image())
    profiles = load_profiles(DEFAULT_PROFILES_DIR)

    with open_image(image_path) as image, pytest.raises(ExtractProfileError, match="no profile named"):
        select_profile(profiles, image, image.volumes()[2], requested_name="does-not-exist")


def test_build_plan_skips_ads_targets_on_non_ntfs_volumes() -> None:
    """An ADS target needs NTFS; the volume is warned about and skipped, not failed.

    ``fs_type`` is checked for NTFS rather than against a list of known non-NTFS
    filesystems, so FAT/exFAT/unknown volumes are caught too, and the warning names
    the reason instead of leaving the files silently unmatched (15.11節).
    """
    volume = VolumeRef(partition_key="p0", index=0, fs_type="ext4")
    profile = ExtractProfile.model_validate(
        {
            "schema_version": "1.0",
            "name": "ads-on-linux",
            "os": "linux",
            "detect": {"require_paths": ["/etc/fstab"]},
            "targets": [{"artifact_type": "file_collection", "paths": ["/var/log/file:$DATA"]}],
        },
    )

    class Ext4Image:
        def volumes(self) -> list[VolumeRef]:
            return [volume]

        def exists(self, _volume: VolumeRef, _path: str, *, stream: str | None = None) -> bool:
            return stream is None

        def iter_files(self, _volume: VolumeRef, _pattern: str):
            yield FileRef(path="/var/log/file", is_dir=False, size=1)

    plan = build_plan(Ext4Image(), [profile], host_os="linux")

    warnings = [warning for planned in plan.volumes for warning in planned.warnings]
    assert any("W_EXTRACT_TARGET_MISSING" in warning and "requires NTFS" in warning for warning in warnings)
    assert plan.total_files() == 0


def test_build_plan_keeps_ads_targets_on_ntfs_volumes() -> None:
    """The same target is planned when the volume actually is NTFS."""
    volume = VolumeRef(partition_key="p2", index=2, fs_type="ntfs")
    profile = ExtractProfile.model_validate(
        {
            "schema_version": "1.0",
            "name": "ads-on-ntfs",
            "os": "windows",
            "detect": {"require_paths": ["/Windows"]},
            "targets": [{"artifact_type": "file_collection", "paths": ["/$Extend/$UsnJrnl:$J"]}],
        },
    )

    class NtfsImage:
        def volumes(self) -> list[VolumeRef]:
            return [volume]

        def exists(self, _volume: VolumeRef, _path: str, *, stream: str | None = None) -> bool:
            return True

        def iter_files(self, _volume: VolumeRef, _pattern: str):
            yield FileRef(path="/$Extend/$UsnJrnl", is_dir=False, size=1)

    plan = build_plan(NtfsImage(), [profile], host_os="windows")

    assert plan.total_files() == 1


class _AdsImage:
    """A volume whose files carry named data streams.

    ``streams`` maps a volume path to the named streams of that file.
    """

    def __init__(self, streams: dict[str, list[str]], *, fs_type: str = "ntfs") -> None:
        self.streams = streams
        self.volume = VolumeRef(partition_key="p2", index=2, fs_type=fs_type)

    def volumes(self) -> list[VolumeRef]:
        return [self.volume]

    def exists(self, _volume: VolumeRef, path: str, *, stream: str | None = None) -> bool:
        if stream is not None:
            return stream in self.streams.get(path, [])
        # Parent directories exist implicitly, so detect.require_paths can name one.
        return any(known == path or known.startswith(f"{path}/") for known in self.streams)

    def iter_files(self, _volume: VolumeRef, pattern: str):
        for path in self.streams:
            if fnmatch.fnmatchcase(path.lower(), pattern.lower()):
                # The size the plan records has to be the size the file actually reads:
                # materialize checks the two against each other (15.5節「読み出し長の検証」).
                yield FileRef(path=path, is_dir=False, size=len(_ads_content(path, None)))

    def iter_streams(self, _volume: VolumeRef, path: str, pattern: str):
        for name in self.streams.get(path, []):
            if fnmatch.fnmatchcase(name.lower(), pattern.lower()):
                yield name

    def open_file(self, _volume: VolumeRef, path: str, *, stream: str | None = None):
        return io.BytesIO(_ads_content(path, stream))


def _ads_content(path: str, stream: str | None) -> bytes:
    """Give every stream distinct bytes so a test can tell which one was read."""
    return f"{path}:{stream}".encode() if stream else path.encode()


def _ads_profile(*paths: str, artifact_type: str = "prefetch_dir", detect: str = "/Windows") -> ExtractProfile:
    return ExtractProfile.model_validate(
        {
            "schema_version": "1.0",
            "name": "ads-test",
            "os": "windows",
            "detect": {"require_paths": [detect]},
            "targets": [{"artifact_type": artifact_type, "paths": list(paths)}],
        },
    )


def test_stream_glob_is_accepted_and_classified() -> None:
    """A literal stream names one object; a globbed one searches (15.4節)."""
    assert split_ads_pattern("/Windows/Prefetch/*:*.pf") == ("/Windows/Prefetch/*", "*.pf")
    assert is_stream_glob("*.pf")
    assert not is_stream_glob("$J")
    assert not is_stream_glob(None)

    with pytest.raises(ExtractProfileError, match="empty alternate data stream name"):
        split_ads_pattern("/Windows/Prefetch/HOST.TXT:")
    with pytest.raises(ExtractProfileError, match="is redundant"):
        split_ads_pattern("/Windows/Prefetch/HOST.TXT::$DATA")


def test_ads_hosted_prefetch_is_planned_with_the_carrier_file_in_its_name() -> None:
    """Prefetch for an executable run from an ADS is stored as a named stream.

    Windows builds "HOST.TXT:PAYLOAD.EXE-A1B2C3D4.pf", which NTFS splits into a base
    file that does not end in .pf and a stream that does, so "/Windows/Prefetch/*.pf"
    cannot reach it (15.4節「ADSに記録されるPrefetch」).
    """
    image = _AdsImage(
        {
            "/Windows/Prefetch/NOTEPAD.EXE-1234ABCD.pf": [],
            "/Windows/Prefetch/HOST.TXT": ["PAYLOAD.EXE-A1B2C3D4.pf", "Zone.Identifier"],
            "/Windows/Prefetch/OTHER.TXT": ["PAYLOAD.EXE-A1B2C3D4.pf"],
        },
    )
    profile = _ads_profile("/Windows/Prefetch/*.pf", "/Windows/Prefetch/*:*.pf")

    plan = build_plan(image, [profile], host_os="windows")
    files = {file.relative_path: file for _, artifact in plan.planned_artifacts() for file in artifact.files}

    assert sorted(files) == [
        "HOST.TXT__PAYLOAD.EXE-A1B2C3D4.pf",
        "NOTEPAD.EXE-1234ABCD.pf",
        # The same stream name on a second carrier stays distinct, so the two do not
        # collide on one output path.
        "OTHER.TXT__PAYLOAD.EXE-A1B2C3D4.pf",
    ]
    ads_file = files["HOST.TXT__PAYLOAD.EXE-A1B2C3D4.pf"]
    assert ads_file.stream == "PAYLOAD.EXE-A1B2C3D4.pf"
    assert ads_file.source_path == "/Windows/Prefetch/HOST.TXT:PAYLOAD.EXE-A1B2C3D4.pf"
    # The Prefetch runner reads a directory of *.pf files, so the output name has to keep the suffix.
    assert ads_file.relative_path.endswith(".pf")


def test_literal_stream_keeps_being_named_after_the_stream_alone() -> None:
    """$UsnJrnl:$J must still land as "$J" to match the alias table's primary name."""
    image = _AdsImage({"/$Extend/$UsnJrnl": ["$J", "$Max"]})
    profile = _ads_profile("/$Extend/$UsnJrnl:$J", artifact_type="ntfs_metadata_dir", detect="/$Extend")

    plan = build_plan(image, [profile], host_os="windows")

    assert [file.relative_path for _, artifact in plan.planned_artifacts() for file in artifact.files] == ["$J"]


def test_stream_glob_matching_nothing_is_not_a_warning() -> None:
    """ADS-hosted execution is absent from almost every image, so silence is correct."""
    image = _AdsImage({"/Windows/Prefetch/NOTEPAD.EXE-1234ABCD.pf": ["Zone.Identifier"]})
    profile = _ads_profile("/Windows/Prefetch/*.pf", "/Windows/Prefetch/*:*.pf")

    plan = build_plan(image, [profile], host_os="windows")

    assert plan.total_files() == 1
    assert [warning for volume in plan.volumes for warning in volume.warnings] == []


def test_literal_stream_matching_nothing_still_warns() -> None:
    """A named stream that should exist is still reported when it does not (15.4節)."""
    image = _AdsImage({"/$Extend/$UsnJrnl": ["$Max"]})
    profile = _ads_profile("/$Extend/$UsnJrnl:$J", artifact_type="ntfs_metadata_dir", detect="/$Extend")

    plan = build_plan(image, [profile], host_os="windows")

    warnings = [warning for volume in plan.volumes for warning in volume.warnings]
    assert warnings == ["W_EXTRACT_TARGET_MISSING: p2 /$Extend/$UsnJrnl:$J"]


def test_stream_glob_is_skipped_with_a_reason_on_non_ntfs_volumes() -> None:
    image = _AdsImage({"/Windows/Prefetch/HOST.TXT": ["PAYLOAD.EXE-A1B2C3D4.pf"]}, fs_type="exfat")
    profile = _ads_profile("/Windows/Prefetch/*:*.pf")

    plan = build_plan(image, [profile], host_os="windows")

    warnings = [warning for volume in plan.volumes for warning in volume.warnings]
    assert any("requires NTFS, got exfat" in warning for warning in warnings)
    assert plan.total_files() == 0


def test_ads_hosted_prefetch_is_materialized_next_to_ordinary_prefetch(tmp_path: Path) -> None:
    """The Prefetch runner reads one directory of *.pf files, so both kinds must land side by side."""
    image = _AdsImage(
        {
            "/Windows/Prefetch/NOTEPAD.EXE-1234ABCD.pf": [],
            "/Windows/Prefetch/HOST.TXT": ["PAYLOAD.EXE-A1B2C3D4.pf"],
        },
    )
    profile = _ads_profile("/Windows/Prefetch/*.pf", "/Windows/Prefetch/*:*.pf")
    plan = build_plan(image, [profile], host_os="windows")

    extractor.materialize(image, plan, tmp_path)

    output_dir = tmp_path / "p2" / "prefetch_dir"
    assert sorted(path.name for path in output_dir.iterdir()) == [
        "HOST.TXT__PAYLOAD.EXE-A1B2C3D4.pf",
        "NOTEPAD.EXE-1234ABCD.pf",
    ]
    # The stream's bytes were copied, not the empty base file's.
    assert (output_dir / "HOST.TXT__PAYLOAD.EXE-A1B2C3D4.pf").read_bytes() == _ads_content(
        "/Windows/Prefetch/HOST.TXT",
        "PAYLOAD.EXE-A1B2C3D4.pf",
    )


def test_adhoc_stream_glob_keeps_reporting_zero_matches() -> None:
    """--path is typed for one run, so "nothing matched" is the answer asked for."""
    image = _AdsImage({"/Windows/Prefetch/HOST.TXT": ["PAYLOAD.EXE-A1B2C3D4.pf"]})

    plan = build_adhoc_plan(image, ["/Windows/Prefetch/*:*.dat"], artifact_type="file_collection")

    assert plan.warnings == ["W_EXTRACT_TARGET_MISSING: /Windows/Prefetch/*:*.dat"]
    assert [warning for volume in plan.volumes for warning in volume.warnings] == []


def test_adhoc_stream_glob_keeps_the_full_source_path_in_the_output_name() -> None:
    image = _AdsImage({"/Windows/Prefetch/HOST.TXT": ["PAYLOAD.EXE-A1B2C3D4.pf"]})

    plan = build_adhoc_plan(image, ["/Windows/Prefetch/*:*.pf"], artifact_type="file_collection")

    assert [file.relative_path for _, artifact in plan.planned_artifacts() for file in artifact.files] == [
        "Windows/Prefetch/HOST.TXT__PAYLOAD.EXE-A1B2C3D4.pf",
    ]


# ---------------------------------------------------------------------------
# MAX_PATH pre-flight check (15.5節)
# ---------------------------------------------------------------------------


def _single_file_plan(relative_path: str) -> ExtractionPlan:
    plan = ExtractionPlan()
    volume = PlannedVolume(volume=VolumeRef(partition_key="p2", index=2, fs_type="ntfs"), profile=None)
    artifact = PlannedArtifact(artifact_type="evtx_dir")
    artifact.files.append(PlannedFile(source_path=f"/{relative_path}", relative_path=relative_path, size=1, inode=None))
    volume.artifacts.append(artifact)
    plan.volumes.append(volume)
    return plan


def test_path_length_check_refuses_a_real_run_without_long_path_support(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extractor.platform, "system", lambda: "Windows")
    monkeypatch.setattr(extractor, "long_paths_enabled", lambda: False)
    plan = _single_file_plan("x" * 300)

    with pytest.raises(ExtractError, match="E_EXTRACT_PATH_TOO_LONG"):
        check_path_lengths(plan, Path("C:/cases"), enforce=True)


def test_dry_run_path_length_check_warns_instead_of_refusing(monkeypatch: pytest.MonkeyPatch) -> None:
    """11章: --dry-run は拒否せず、`path_length`と警告を返して終了する。"""
    monkeypatch.setattr(extractor.platform, "system", lambda: "Windows")
    monkeypatch.setattr(extractor, "long_paths_enabled", lambda: False)
    plan = _single_file_plan("x" * 300)

    longest, warnings = check_path_lengths(plan, Path("C:/cases"), enforce=False)

    assert longest > extractor.WINDOWS_MAX_PATH
    # Without this the preview reports exceeds_max_path=true and no warning at all,
    # so the operator is never told the real run will be refused.
    assert [warning for warning in warnings if warning.startswith("W_EXTRACT_LONG_PATH")]


def test_path_length_check_warns_but_continues_when_long_paths_are_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extractor.platform, "system", lambda: "Windows")
    monkeypatch.setattr(extractor, "long_paths_enabled", lambda: True)
    plan = _single_file_plan("x" * 300)

    longest, warnings = check_path_lengths(plan, Path("C:/cases"), enforce=True)

    assert longest > extractor.WINDOWS_MAX_PATH
    assert [warning for warning in warnings if warning.startswith("W_EXTRACT_LONG_PATH")]


# ---------------------------------------------------------------------------
# Output path safety
# ---------------------------------------------------------------------------


class _NamedFilesImage:
    """A volume containing exactly the paths it is given.

    Names inside an image are evidence, not input under our control, so the tests
    below hand it names a real filesystem index can carry but a host filesystem
    must not be asked to reproduce verbatim.
    """

    def __init__(self, paths: list[str], dirs: list[str] | None = None, *, single_level_glob: bool = False) -> None:
        self.paths = paths
        self.dirs = dirs or []
        #: Match `*` inside one path component, as the image's filesystem does; the default `fnmatch` lets it span them.
        self.single_level_glob = single_level_glob
        self.volume = VolumeRef(partition_key="p2", index=2, fs_type="ntfs")

    def volumes(self) -> list[VolumeRef]:
        return [self.volume]

    def exists(self, _volume: VolumeRef, path: str, *, stream: str | None = None) -> bool:
        if stream is not None:
            return False
        known_paths = [*self.paths, *self.dirs]
        return any(known == path or known.startswith(f"{path}/") for known in known_paths)

    def iter_files(self, _volume: VolumeRef, pattern: str):
        matcher = _glob_regex(pattern)
        for path in [*self.paths, *self.dirs]:
            matched = matcher.fullmatch(path) if self.single_level_glob else fnmatch.fnmatchcase(path.lower(), pattern.lower())
            if matched:
                yield FileRef(path=path, is_dir=path in self.dirs, size=len(path.encode()))

    def iter_streams(self, _volume: VolumeRef, _path: str, _pattern: str):
        return iter(())

    def open_file(self, _volume: VolumeRef, path: str, *, stream: str | None = None):
        _ = stream
        return io.BytesIO(path.encode())


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """A glob as the image's filesystem reads it: `*` and `?` stay inside one path component, `**/` spans any number of them."""
    out: list[str] = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif pattern[index] == "*":
            out.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            out.append("[^/]")
            index += 1
        elif pattern[index] == "[" and "]" in pattern[index:]:
            end = pattern.index("]", index + 2)
            out.append(f"[{re.escape(pattern[index + 1 : end])}]")
            index = end + 1
        else:
            out.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(out), re.IGNORECASE)


def test_a_user_folder_named_like_a_traversal_is_dropped_with_a_warning() -> None:
    """The per-user output name is built from a directory name found in the image."""
    profile = ExtractProfile.model_validate(
        {
            "schema_version": "1.0",
            "name": "per-user",
            "os": "windows",
            "detect": {"require_paths": ["/Users"]},
            "targets": [{"artifact_type": "file_collection", "per_user_paths": ["/Users/{username}/x.dat"]}],
        },
    )
    image = _NamedFilesImage(["/Users/../x.dat"], dirs=["/Users/.."])

    plan = build_plan(image, [profile], host_os="windows")

    warnings = [warning for planned in plan.volumes for warning in planned.warnings]
    assert any(warning.startswith("W_EXTRACT_UNSAFE_PATH") for warning in warnings)
    assert plan.total_files() == 0


def test_an_adhoc_match_that_escapes_the_output_directory_is_dropped() -> None:
    """Ad-hoc output keeps the whole source path, so a traversal in it would escape."""
    image = _NamedFilesImage(["/Windows/Temp/../../evil.dat", "/Windows/Temp/ok.dat"])

    plan = build_adhoc_plan(image, ["/Windows/Temp/*"], artifact_type="file_collection")

    warnings = [warning for planned in plan.volumes for warning in planned.warnings]
    assert any(warning.startswith("W_EXTRACT_UNSAFE_PATH") for warning in warnings)
    # The safe sibling is still collected: one rejected name does not lose the target.
    assert [file.relative_path for _, artifact in plan.planned_artifacts() for file in artifact.files] == ["Windows/Temp/ok.dat"]


def test_windows_only_names_are_refused_only_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """On other platforms these are ordinary file names and stay collectable."""
    image = _NamedFilesImage(["/data/aux.log"])

    monkeypatch.setattr(extractor.platform, "system", lambda: "Linux")
    assert build_adhoc_plan(image, ["/data/*"], artifact_type="file_collection").total_files() == 1

    monkeypatch.setattr(extractor.platform, "system", lambda: "Windows")
    plan = build_adhoc_plan(image, ["/data/*"], artifact_type="file_collection")

    assert plan.total_files() == 0
    warnings = [warning for planned in plan.volumes for warning in planned.warnings]
    assert any("reserved device name" in warning for warning in warnings)


def test_a_backslash_separates_components_only_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """On POSIX the whole name is one filename, so rejecting it would lose evidence."""
    name = "a\\..\\b"
    image = _NamedFilesImage([f"/data/{name}"])

    monkeypatch.setattr(extractor.platform, "system", lambda: "Linux")
    plan = build_adhoc_plan(image, ["/data/*"], artifact_type="file_collection")

    assert [file.relative_path for _, artifact in plan.planned_artifacts() for file in artifact.files] == [f"data/{name}"]

    monkeypatch.setattr(extractor.platform, "system", lambda: "Windows")
    plan = build_adhoc_plan(image, ["/data/*"], artifact_type="file_collection")

    assert plan.total_files() == 0
    warnings = [warning for planned in plan.volumes for warning in planned.warnings]
    assert any("traversal component" in warning for warning in warnings)


def test_materialize_refuses_a_destination_outside_the_artifact_directory(tmp_path: Path) -> None:
    """The write boundary re-checks what planning already dropped (15.11節)."""
    plan = _single_file_plan("../escaped.dat")

    with pytest.raises(ExtractError, match="E_EXTRACT_UNSAFE_PATH"):
        extractor.materialize(_NamedFilesImage([]), plan, tmp_path)

    assert not (tmp_path.parent / "escaped.dat").exists()


def _collision_profile(*targets: dict[str, object], detect: str = "/Windows") -> ExtractProfile:
    """Build a profile from raw target mappings, so a test can repeat an artifact_type."""
    return ExtractProfile.model_validate(
        {
            "schema_version": "1.0",
            "name": "collision-test",
            "os": "windows",
            "detect": {"require_paths": [detect]},
            "targets": list(targets),
        },
    )


def test_two_flattened_sources_claiming_one_output_name_are_rejected() -> None:
    """15.4節「パス指定規約」: 同じ出力相対パスへ写像するプロファイルは計画時に拒否する。

    フラット化した出力名は元パスのディレクトリを落とすため、イメージ上は別物の2件が
    1つの出力名になりうる。materializeは各出力先を`wb`で開くので、後勝ちで一方が
    消えたまま両方のplanエントリが残り、マニフェストは生き残ったバイト列とハッシュを
    2つの`source_path`に帰属させる。可視の失敗より悪い、正しくない来歴である。
    """
    image = _NamedFilesImage(["/Windows/A/same.dat", "/Windows/B/same.dat"])
    profile = _collision_profile({"artifact_type": "file_collection", "paths": ["/Windows/*/same.dat"]})

    with pytest.raises(ExtractError) as excinfo:
        build_plan(image, [profile], host_os="windows")

    message = str(excinfo.value)
    assert message.startswith("E_EXTRACT_PROFILE_INVALID")
    assert "/Windows/A/same.dat" in message
    assert "/Windows/B/same.dat" in message
    assert "same.dat" in message


def test_a_collision_between_two_targets_of_one_artifact_type_is_rejected() -> None:
    """衝突の単位は出力ディレクトリである。同一artifact_typeの別ターゲット同士も対象になる。"""
    image = _NamedFilesImage(["/Windows/A/same.dat", "/Windows/B/same.dat"])
    profile = _collision_profile(
        {"artifact_type": "file_collection", "paths": ["/Windows/A/*"]},
        {"artifact_type": "file_collection", "paths": ["/Windows/B/*"]},
    )

    with pytest.raises(ExtractError, match="E_EXTRACT_PROFILE_INVALID"):
        build_plan(image, [profile], host_os="windows")


def test_the_same_name_under_two_artifact_types_is_not_a_collision() -> None:
    """別のartifact_typeは別の出力ディレクトリへ書くため、名前が同じでも衝突しない。"""
    image = _NamedFilesImage(["/Windows/A/same.dat", "/Windows/B/same.dat"])
    profile = _collision_profile(
        {"artifact_type": "file_collection", "paths": ["/Windows/A/*"]},
        {"artifact_type": "prefetch_dir", "paths": ["/Windows/B/*"]},
    )

    plan = build_plan(image, [profile], host_os="windows")

    assert plan.total_files() == 2


def test_a_literal_stream_name_colliding_with_a_real_file_is_rejected() -> None:
    """フラット化された literal ADS は stream 名だけで書き出されるため、同名ファイルと衝突しうる。"""
    image = _AdsImage({"/$Extend/$UsnJrnl": ["$J"], "/$Extend/$J": []})
    profile = _collision_profile(
        {"artifact_type": "ntfs_metadata_dir", "paths": ["/$Extend/$UsnJrnl:$J", "/$Extend/$J"]},
        detect="/$Extend",
    )

    with pytest.raises(ExtractError) as excinfo:
        build_plan(image, [profile], host_os="windows")

    message = str(excinfo.value)
    assert message.startswith("E_EXTRACT_PROFILE_INVALID")
    assert "/$Extend/$UsnJrnl:$J" in message
    assert "/$Extend/$J" in message


def test_two_per_user_patterns_claiming_one_output_name_are_rejected() -> None:
    """per_user_pathsもユーザー名の下でフラット化するため、同じ衝突が起きる。"""
    image = _NamedFilesImage(
        ["/Users/jdoe/A/NTUSER.DAT", "/Users/jdoe/B/NTUSER.DAT"],
        dirs=["/Users/jdoe"],
    )
    profile = _collision_profile(
        {
            "artifact_type": "registry_dir",
            "per_user_paths": ["/Users/{username}/A/NTUSER.DAT", "/Users/{username}/B/NTUSER.DAT"],
        },
        detect="/Users",
    )

    with pytest.raises(ExtractError) as excinfo:
        build_plan(image, [profile], host_os="windows")

    assert "jdoe/NTUSER.DAT" in str(excinfo.value)


def _host_folds_together(scratch: Path, first: str, second: str) -> bool:
    """Ask the filesystem itself whether the two names are one file.

    Independent of the planner: two ordinary writes and a directory listing. This is
    the authority the collision rule has to agree with, so the assertion below is
    "the planner said what the host says", not "the planner said what we guessed
    the host says".
    """
    probe = scratch / "host-probe"
    probe.mkdir(parents=True)
    (probe / first).write_bytes(b"A")
    (probe / second).write_bytes(b"B")
    return len(list(probe.iterdir())) == 1


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("same.dat", "same.dat."),
        ("same.dat", "same.dat "),
        ("SAME.dat", "same.dat"),
        ("straße.txt", "strasse.txt"),
        ("same.dat", "other.dat"),
    ],
    ids=["trailing-period", "trailing-space", "case-only", "unicode-fold", "plainly-distinct"],
)
def test_output_name_collisions_follow_the_host_filesystem(tmp_path: Path, first: str, second: str) -> None:
    """15.4節「パス指定規約」: 同一出力先かどうかは出力先ファイルシステムが決める。

    文字列の近似では両方向に外す。Windowsは名前解決時に末尾のピリオドと空白を落とすため
    `same.dat`と`same.dat.`は1ファイルであり、見逃せば証拠が黙って上書きされる。一方で
    大文字小文字の同一視はボリュームのordinalな写像であってPythonの`casefold()`より狭く、
    `straße.txt`と`strasse.txt`はWindows上でも別ファイルとして共存する。過検出すれば、
    正しく保存できる証拠名を持つプロファイル全体が拒否される。
    """
    image = _NamedFilesImage([f"/Windows/A/{first}", f"/Windows/B/{second}"])
    profile = _collision_profile({"artifact_type": "file_collection", "paths": ["/Windows/*/*"]})
    output_root = tmp_path / "extracted"

    if _host_folds_together(tmp_path, first, second):
        with pytest.raises(ExtractError, match="E_EXTRACT_PROFILE_INVALID"):
            build_plan(image, [profile], host_os="windows", output_root=output_root)
    else:
        assert build_plan(image, [profile], host_os="windows", output_root=output_root).total_files() == 2


_PROBE_DIR_PREFIX = ".extract-plan-"


def _under_the_probe(path: Path) -> bool:
    return any(part.startswith(_PROBE_DIR_PREFIX) for part in path.parts)


def _break_probe_identity(monkeypatch: pytest.MonkeyPatch, *, mode: str) -> None:
    """Deny the planner any usable file identity for its probes.

    ``no-inode`` is the filesystem that does not number its files; ``error`` is the one
    that will not answer at all. Both are the conditions under which the reservation
    used to fall back to comparing the names, which is exactly where a case-only pair
    stopped being a collision.
    """
    real_stat = Path.stat

    class _NoInode:
        """A stat result whose file number is the "unknown" the design calls out."""

        st_ino = 0

        def __init__(self, real: os.stat_result) -> None:
            self._real = real

        def __getattr__(self, name: str) -> object:
            return getattr(self._real, name)

    def _stat(self: Path, *args: object, **kwargs: object):
        real = real_stat(self, *args, **kwargs)
        if not _under_the_probe(self):
            return real
        if mode == "error":
            raise OSError(errno.EIO, "no identity available")
        return _NoInode(real)

    monkeypatch.setattr(Path, "stat", _stat)


@pytest.mark.parametrize("mode", ["no-inode", "error"], ids=["st-ino-zero", "stat-fails"])
@pytest.mark.parametrize(
    ("first", "second"),
    [("SAME.dat", "same.dat"), ("same.dat", "same.dat."), ("same.dat", "same.dat ")],
    ids=["case-only", "trailing-period", "trailing-space"],
)
def test_a_collision_is_refused_even_when_the_host_reports_no_file_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    first: str,
    second: str,
) -> None:
    """15.4節「パス指定規約」: 同一性の根拠はexclusive createであり、ファイル番号ではない。

    ファイル実体を番号付けしないファイルシステムは設計が明示的に想定する対象である。
    そこで名前同士の比較へ退避すると、ホストが同一視すると分かっている2名を別物として
    受理し、materializeの`wb`が一方の証拠を黙って上書きする。判定は`stat`に依存しない。

    要件は「計画が成功しないこと」である。番号が得られない場合は衝突として拒否し、
    問い合わせ自体が失敗する場合は検証不能として拒否する。2件の計画を返してはならない。
    """
    if not _host_folds_together(tmp_path, first, second):
        pytest.skip("this host keeps the two names apart, so there is no collision to refuse")
    image = _NamedFilesImage([f"/Windows/A/{first}", f"/Windows/B/{second}"])
    profile = _collision_profile({"artifact_type": "file_collection", "paths": ["/Windows/*/*"]})
    _break_probe_identity(monkeypatch, mode=mode)

    with pytest.raises(ExtractError, match="E_EXTRACT_PROFILE_INVALID|E_EXTRACT_IO_FAILED"):
        build_plan(image, [profile], host_os="windows", output_root=tmp_path / "extracted")


class _WriteFails:
    """A probe handle that opens and closes but cannot record anything.

    Stands in for the probe file whose exclusive create succeeded and whose write then
    failed -- a full disk, a quota, an I/O error.
    """

    def __init__(self, handle) -> None:
        self._handle = handle

    def __enter__(self) -> object:  # noqa: PYI034 -- a stand-in handle, not a typed context manager
        return self

    def __exit__(self, *exc_info: object) -> bool:
        self._handle.close()
        return False

    def write(self, _data: bytes) -> int:
        raise OSError(errno.ENOSPC, "no space left on device")


def _break_probe_io(monkeypatch: pytest.MonkeyPatch, failing: str) -> None:  # noqa: C901 -- one flat branch per probe I/O step, each independent of the others
    """Fail one of the probe's own I/O steps, leaving everything else working."""
    if failing == "mkdtemp":

        def _refuse_mkdtemp(*_args: object, **_kwargs: object):
            raise PermissionError(errno.EACCES, "denied")

        monkeypatch.setattr(extractor.tempfile, "mkdtemp", _refuse_mkdtemp)
    elif failing == "holder-write":
        real_fdopen = os.fdopen

        def _failing_fdopen(descriptor: int, *args: object, **kwargs: object):
            return _WriteFails(real_fdopen(descriptor, *args, **kwargs))

        monkeypatch.setattr(extractor.os, "fdopen", _failing_fdopen)
    elif failing == "removal":
        # The probe directory stays held: an AV scanner or the indexer on Windows, a
        # permission change, an I/O error on the output volume. Refused at the
        # `shutil.rmtree` call the planner makes, not at the unlinks inside it: those
        # take a full path on Windows but only a name relative to a directory fd on
        # POSIX, so a refusal matched by path there never fires on Linux.
        monkeypatch.setattr(extractor, "_PROBE_REMOVE_BACKOFF_SECONDS", 0)
        real_rmtree = extractor.shutil.rmtree

        def _refuse_rmtree(path, *args: object, **kwargs: object):
            if _under_the_probe(Path(path)):
                raise PermissionError(errno.EACCES, "denied")
            return real_rmtree(path, *args, **kwargs)

        monkeypatch.setattr(extractor.shutil, "rmtree", _refuse_rmtree)
    elif failing == "open":
        real_open = os.open

        def _refuse_open(path, *args: object, **kwargs: object):
            if _under_the_probe(Path(path)):
                raise OSError(errno.EACCES, "denied")
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(extractor.os, "open", _refuse_open)
    else:
        real_mkdir = Path.mkdir

        def _refuse_mkdir(self: Path, *args: object, **kwargs: object):
            if _under_the_probe(self):
                raise OSError(errno.EACCES, "denied")
            return real_mkdir(self, *args, **kwargs)

        monkeypatch.setattr(Path, "mkdir", _refuse_mkdir)


@pytest.mark.parametrize(
    "failing",
    ["open", "mkdir", "mkdtemp", "holder-write", "removal"],
    ids=["exclusive-create-fails", "mkdir-fails", "probe-root-fails", "holder-write-fails", "probe-removal-fails"],
)
def test_a_plan_the_host_cannot_be_asked_about_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str) -> None:
    """探索できないなら計画を通さない。分からないことを「衝突しない」と読み替えない。

    対象の2名は衝突しない。それでも拒否するのは、ホストへ問えなかった以上どの名前についても
    衝突の不在を主張できないためである。ここで続行すれば判定は文字列比較へ戻る。

    探索のI/O失敗はどの段階で起きても同じ`E_EXTRACT_IO_FAILED`とする。生の`OSError`が漏れると
    操作ログに`error_code`が残らず、CLIも制御された終了にならない。14.2節のfailure classificationを参照。
    """
    image = _NamedFilesImage(["/Windows/A/one.dat", "/Windows/B/two.dat"])
    profile = _collision_profile({"artifact_type": "file_collection", "paths": ["/Windows/*/*"]})
    _break_probe_io(monkeypatch, failing)

    with pytest.raises(ExtractError, match="E_EXTRACT_IO_FAILED"):
        build_plan(image, [profile], host_os="windows", output_root=tmp_path / "extracted")


def test_a_probe_that_cannot_be_removed_does_not_replace_the_planning_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """後始末の失敗が、計画を終わらせた失敗を置き換えてはならない。

    操作ログとCLIは計画を終わらせた例外の先頭から`error_code`を読む。14.2節を参照。
    ここで削除失敗を送出すると、プロファイル不正で終わった操作がI/O失敗として記録される。
    元の失敗を保ったまま、残留を付帯情報として辿れるようにする。
    """
    if not _host_folds_together(tmp_path, "same.dat", "SAME.dat"):
        pytest.skip("this host keeps the two names apart, so there is no collision to refuse")
    image = _NamedFilesImage(["/Windows/A/same.dat", "/Windows/B/SAME.dat"])
    profile = _collision_profile({"artifact_type": "file_collection", "paths": ["/Windows/*/*"]})
    _break_probe_io(monkeypatch, "removal")

    with pytest.raises(ExtractError, match="E_EXTRACT_PROFILE_INVALID") as raised:
        build_plan(image, [profile], host_os="windows", output_root=tmp_path / "extracted")

    assert any("E_EXTRACT_IO_FAILED" in note for note in getattr(raised.value, "__notes__", []))


def test_a_probe_directory_held_for_a_moment_is_still_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """削除失敗は一時的でありうる。再試行で消えるなら計画は成功したままとする。

    Windowsではプローブファイルを開いたAVやindexerが一瞬だけ削除を拒む。1度の失敗で
    計画全体を落とすと、健全な環境で`extract`が散発的に失敗するようになる。
    """
    monkeypatch.setattr(extractor, "_PROBE_REMOVE_BACKOFF_SECONDS", 0)
    real_rmtree = extractor.shutil.rmtree
    refusals = {"count": 0}

    # Refused at the rmtree call for the same reason as `_break_probe_io`'s removal.
    def _refuse_once(path, *args: object, **kwargs: object):
        if _under_the_probe(Path(path)) and not refusals["count"]:
            refusals["count"] += 1
            raise PermissionError(errno.EACCES, "denied")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(extractor.shutil, "rmtree", _refuse_once)
    image = _NamedFilesImage(["/Windows/A/one.dat", "/Windows/B/two.dat"])
    profile = _collision_profile({"artifact_type": "file_collection", "paths": ["/Windows/*/*"]})
    output_root = tmp_path / "extracted"

    assert build_plan(image, [profile], host_os="windows", output_root=output_root).total_files() == 2

    assert refusals["count"] == 1
    assert not list(tmp_path.glob(f"{_PROBE_DIR_PREFIX}*"))


def test_materialize_collapses_the_collision_the_planner_refuses(tmp_path: Path) -> None:
    """拒否している事象そのものを示す。planを通せば証拠は1件へ縮退する。

    materializeは各出力先を`wb`で開くため、ホストが同一視する2名は後勝ちで1ファイルになる。
    2件のplanエントリは残るため、生き残った1つのバイト列を2つのsourceへ帰属させる偽の
    provenanceができる。予約判定はこれを計画時に止めるためにある。
    """
    if not _host_folds_together(tmp_path, "same.dat", "SAME.dat"):
        pytest.skip("this host keeps the two names apart, so nothing collapses")
    image = _NamedFilesImage(["/Windows/A/same.dat", "/Windows/B/SAME.dat"])
    root = tmp_path / "extracted"

    volume = PlannedVolume(volume=image.volume, profile=None)
    artifact = PlannedArtifact(artifact_type="file_collection")
    artifact.files = [
        PlannedFile(source_path="/Windows/A/same.dat", relative_path="same.dat", size=None, inode=None),
        PlannedFile(source_path="/Windows/B/SAME.dat", relative_path="SAME.dat", size=None, inode=None),
    ]
    volume.artifacts = [artifact]

    materialize(image, ExtractionPlan(volumes=[volume]), root)

    # One byte stream on disk, two entries still claiming it.
    assert len(list(artifact_output_dir(root, image.volume, "file_collection").iterdir())) == 1
    assert len(artifact.files) == 2

    # Which is why planning the same pair never gets here.
    profile = _collision_profile({"artifact_type": "file_collection", "paths": ["/Windows/*/*"]})
    with pytest.raises(ExtractError, match="E_EXTRACT_PROFILE_INVALID"):
        build_plan(image, [profile], host_os="windows", output_root=root)


def test_planning_writes_nothing_into_the_output_root(tmp_path: Path) -> None:
    """判定のための探索は成果物を残さない。`--dry-run`が出力先を作ってはならない。"""
    image = _NamedFilesImage(["/Windows/A/one.dat", "/Windows/B/two.dat"])
    profile = _collision_profile({"artifact_type": "file_collection", "paths": ["/Windows/*/*"]})
    output_root = tmp_path / "extracted"

    assert build_plan(image, [profile], host_os="windows", output_root=output_root).total_files() == 2

    assert not output_root.exists()
    assert list(tmp_path.iterdir()) == []


def test_one_source_matched_by_two_patterns_is_not_a_collision() -> None:
    """同一sourceの二重一致は既存の重複排除が処理する。衝突として拒否してはならない。"""
    image = _NamedFilesImage(["/Windows/A/same.dat"])
    profile = _collision_profile(
        {"artifact_type": "file_collection", "paths": ["/Windows/A/*", "/Windows/A/same.dat"]},
    )

    plan = build_plan(image, [profile], host_os="windows")

    assert [file.relative_path for _, artifact in plan.planned_artifacts() for file in artifact.files] == ["same.dat"]


def test_the_shipped_windows_profile_plans_a_synthetic_image_without_colliding(tmp_path: Path) -> None:
    """既定プロファイルは実イメージ相当の入力で衝突しない。過検出の回帰を防ぐ。"""
    image_path = tmp_path / "disk.raw"
    image_path.write_bytes(build_disk_image())
    profiles = load_profiles(Path("config/extract_profiles"))

    with open_image(image_path) as image:
        plan = build_plan(image, profiles, host_os="windows")

    assert plan.total_files() > 0


class _ShortReadImage:
    """A volume whose files return fewer bytes than their metadata advertises.

    ``payloads`` maps a path to what reading it actually yields; ``sizes`` is what the
    plan is told the file is. A damaged filesystem, a truncated container, or a reader
    that stops early produces exactly this shape without raising.
    """

    def __init__(self, payloads: dict[str, bytes], sizes: dict[str, int]) -> None:
        self.payloads = payloads
        self.sizes = sizes
        self.volume = VolumeRef(partition_key="p2", index=2, fs_type="ntfs")

    def volumes(self) -> list[VolumeRef]:
        return [self.volume]

    def exists(self, _volume: VolumeRef, path: str, *, stream: str | None = None) -> bool:
        if stream is not None:
            return False
        return any(known == path or known.startswith(f"{path}/") for known in self.payloads)

    def iter_files(self, _volume: VolumeRef, pattern: str):
        for path in self.payloads:
            if fnmatch.fnmatchcase(path.lower(), pattern.lower()):
                yield FileRef(path=path, is_dir=False, size=self.sizes[path])

    def iter_streams(self, _volume: VolumeRef, _path: str, _pattern: str):
        return iter(())

    def open_file(self, _volume: VolumeRef, path: str, *, stream: str | None = None):
        _ = stream
        return io.BytesIO(self.payloads[path])


def _short_read_profile() -> ExtractProfile:
    return ExtractProfile.model_validate(
        {
            "schema_version": "1.0",
            "name": "short-read",
            "os": "windows",
            "detect": {"require_paths": ["/Windows"]},
            "targets": [{"artifact_type": "file_collection", "paths": ["/Windows/*.dat"]}],
        },
    )


def test_a_source_returning_fewer_bytes_than_it_advertises_is_reported_and_dropped(tmp_path: Path) -> None:
    """15.5節「読み出し長の検証」: 例外を伴わない早期EOFも部分読み出しである。

    記録サイズを実測値で上書きすると「元は何バイトのはずだったか」が残らず、
    切り詰められた証拠が完全なコピーとして公開・ハッシュされる。
    """
    image = _ShortReadImage(
        payloads={"/Windows/short.dat": b"only eleven", "/Windows/whole.dat": b"complete"},
        sizes={"/Windows/short.dat": 100, "/Windows/whole.dat": 8},
    )
    plan = build_plan(image, [_short_read_profile()], host_os="windows")

    written = extractor.materialize(image, plan, tmp_path)

    warnings = [warning for volume in plan.volumes for warning in volume.warnings]
    assert warnings == ["W_EXTRACT_PARTIAL_READ: /Windows/short.dat: expected 100 bytes, read 11"]
    # The truncated copy is not left behind for hashing or publication ...
    assert not (tmp_path / "p2" / "file_collection" / "short.dat").exists()
    # ... and its sibling is unaffected: one unreadable file does not lose the target.
    kept = written["p2", "file_collection"]
    assert [file.relative_path for file in kept] == ["whole.dat"]
    assert [file.size for file in kept] == [8]
    assert (tmp_path / "p2" / "file_collection" / "whole.dat").read_bytes() == b"complete"


def test_an_exact_and_an_empty_read_are_both_accepted(tmp_path: Path) -> None:
    """境界: 完全一致と0バイトはいずれも正常な読み出しである。"""
    image = _ShortReadImage(
        payloads={"/Windows/exact.dat": b"1234", "/Windows/empty.dat": b""},
        sizes={"/Windows/exact.dat": 4, "/Windows/empty.dat": 0},
    )
    plan = build_plan(image, [_short_read_profile()], host_os="windows")

    written = extractor.materialize(image, plan, tmp_path)

    assert [warning for volume in plan.volumes for warning in volume.warnings] == []
    assert sorted(file.relative_path for file in written["p2", "file_collection"]) == ["empty.dat", "exact.dat"]
    assert (tmp_path / "p2" / "file_collection" / "empty.dat").read_bytes() == b""


class _RefusingDestination:
    """A staged file that refuses every write with ``error`` and records nothing."""

    def __init__(self, error: OSError) -> None:
        self.error = error

    def write(self, _chunk: bytes) -> int:
        raise self.error

    def close(self) -> None:
        return None


def _refusing_destination(monkeypatch: pytest.MonkeyPatch, error: OSError) -> None:
    real_open = Path.open

    def failing_open(self: Path, mode: str = "r", *args: object, **kwargs: object) -> object:
        if mode == "wb":
            return _RefusingDestination(error)
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", failing_open)


def test_a_destination_that_refuses_the_bytes_aborts_with_e_disk_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """15.5節「抽出先の書込失敗」: 抽出先の書込失敗は部分読み出しではなく抽出全体の中断である。

    警告による継続はイメージが読めない場合だけであり、空きが無いために書けない
    バイトを欠いた派生アーティファクトを成功として公開してはならない。
    """
    image = _ShortReadImage(payloads={"/Windows/full.dat": b"abcdefghij"}, sizes={"/Windows/full.dat": 10})
    plan = build_plan(image, [_short_read_profile()], host_os="windows")
    _refusing_destination(monkeypatch, OSError(errno.ENOSPC, "no space left on device"))

    with pytest.raises(extractor.ExtractError) as raised:
        extractor.materialize(image, plan, tmp_path)

    assert str(raised.value).startswith("E_DISK_FULL:")
    assert [warning for volume in plan.volumes for warning in volume.warnings] == []


def test_a_destination_error_that_is_not_a_full_disk_keeps_the_io_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """容量不足でない抽出先の書込失敗は `E_EXTRACT_IO_FAILED` であり、同じく中断である。"""
    image = _ShortReadImage(payloads={"/Windows/full.dat": b"abcdefghij"}, sizes={"/Windows/full.dat": 10})
    plan = build_plan(image, [_short_read_profile()], host_os="windows")
    _refusing_destination(monkeypatch, OSError(errno.EACCES, "permission denied"))

    with pytest.raises(extractor.ExtractError) as raised:
        extractor.materialize(image, plan, tmp_path)

    assert str(raised.value).startswith("E_EXTRACT_IO_FAILED:")


class _NoRoomRaw(io.RawIOBase):
    """生の書き込み先: バッファの実書き出し(close時のflush)で空き無さを返す。"""

    def __init__(self, error: OSError) -> None:
        self.error = error

    def writable(self) -> bool:
        return True

    def write(self, _chunk: bytes) -> int:
        raise self.error


def _flush_refusing_destination(monkeypatch: pytest.MonkeyPatch, error: OSError) -> None:
    """`wb` の開放を実際の `io.BufferedWriter` に置き換え、書き込みは受け付け、flushで拒否する。"""
    real_open = Path.open

    def buffering_open(self: Path, mode: str = "r", *args: object, **kwargs: object) -> object:
        if mode == "wb":
            return io.BufferedWriter(_NoRoomRaw(error))
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", buffering_open)


class _FailingReadBytesIO(io.BytesIO):
    """読める分を返し、次の読み出しでイメージの損傷を報告するストリーム。"""

    def __init__(self, data: bytes, error: OSError) -> None:
        super().__init__(data)
        self.error = error

    def read(self, size: int = -1) -> bytes:
        if self.tell() >= len(self.getvalue()):
            raise self.error
        return super().read(size)


class _DamagedReadImage(_ShortReadImage):
    """読み切った後の読み出しが失敗するファイルを持つボリューム。"""

    def __init__(self, payloads: dict[str, bytes], sizes: dict[str, int], error: OSError) -> None:
        super().__init__(payloads, sizes)
        self.error = error

    def open_file(self, _volume: VolumeRef, path: str, *, stream: str | None = None) -> io.BytesIO:
        _ = stream
        return _FailingReadBytesIO(self.payloads[path], self.error)


def test_a_source_read_failure_with_a_writable_destination_stays_a_partial_read(tmp_path: Path) -> None:
    """15.5節「読み出し失敗の継続」: 抽出側が書ける時のソース読み出し失敗は、引き続き警告と除外にとどまる。"""
    image = _DamagedReadImage(
        payloads={"/Windows/damaged.dat": b"abcdefghij"},
        sizes={"/Windows/damaged.dat": 10},
        error=OSError(errno.EIO, "source read failed"),
    )
    plan = build_plan(image, [_short_read_profile()], host_os="windows")

    extractor.materialize(image, plan, tmp_path)

    warnings = [warning for volume in plan.volumes for warning in volume.warnings]
    assert warnings == [warning for warning in warnings if warning.startswith("W_EXTRACT_PARTIAL_READ: /Windows/damaged.dat")]
    assert warnings != []
    assert not (tmp_path / "p2" / "file_collection" / "damaged.dat").exists()


def test_a_destination_that_fails_only_when_the_buffer_flushes_aborts_with_e_disk_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """15.5節「抽出先の書込失敗」: 全ての書き込み呼び出しが通っても、close時のflushが容量無さを返せば中断である。

    バッファされた末尾のバイトはcloseで初めてディスクに届くため、書込呼び出しだけの
    判定では空き無さを知らないまま公開が進む。
    """
    image = _ShortReadImage(payloads={"/Windows/full.dat": b"abcdefghij"}, sizes={"/Windows/full.dat": 10})
    plan = build_plan(image, [_short_read_profile()], host_os="windows")
    _flush_refusing_destination(monkeypatch, OSError(errno.ENOSPC, "no space left on device"))

    with pytest.raises(extractor.ExtractError) as raised:
        extractor.materialize(image, plan, tmp_path)

    assert str(raised.value).startswith("E_DISK_FULL:")
    assert [warning for volume in plan.volumes for warning in volume.warnings] == []


@pytest.mark.parametrize(
    ("source_error", "source_label"),
    [
        (OSError(errno.EIO, "source read failed"), "source read failed"),
        (RuntimeError("image could not parse the record"), "image could not parse the record"),
    ],
    ids=["oserror", "runtimeerror"],
)
def test_a_source_error_does_not_hide_a_full_destination_at_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source_error: OSError | RuntimeError, source_label: str
) -> None:
    """15.5節「抽出先の書込失敗」: 部分読み出しとして受け入れるソース失敗の巻き戻り中のclose失敗は、抽出側が勝つ。

    破損イメージと空き無さが重なっても、拒否されたバイトを欠いた派生アーティファクトが
    部分読み出しの警告だけで公開されてはならない。
    """
    image = _DamagedReadImage(
        payloads={"/Windows/damaged.dat": b"abcdefghij"},
        sizes={"/Windows/damaged.dat": 10},
        error=source_error,
    )
    plan = build_plan(image, [_short_read_profile()], host_os="windows")
    _flush_refusing_destination(monkeypatch, OSError(errno.ENOSPC, "no space left on device"))

    with pytest.raises(extractor.ExtractError) as raised:
        extractor.materialize(image, plan, tmp_path)

    message = str(raised.value)
    assert message.startswith("E_DISK_FULL:")
    assert source_label not in message
    assert [warning for volume in plan.volumes for warning in volume.warnings] == []


def test_an_extract_error_from_the_image_is_not_relabeled_as_a_partial_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ExtractErrorはRuntimeErrorの部分であるため、読取失敗の継続に呑まれてはならない。

    キャンセルと同じ型で届く中断意図が警告へ変換されると、中止すべき抽出が
    そのまま公開へ進む。
    """
    image = _ShortReadImage(payloads={"/Windows/one.dat": b"1", "/Windows/two.dat": b"2"}, sizes={"/Windows/one.dat": 1, "/Windows/two.dat": 1})
    real_open_file = image.open_file

    def refusing_open(_volume: VolumeRef, path: str, *, stream: str | None = None) -> io.BytesIO:
        if path.endswith("one.dat"):
            error = "E_EXTRACT_UNSAFE_PATH: injected refusal"
            raise extractor.ExtractError(error)
        return real_open_file(_volume, path, stream=stream)

    monkeypatch.setattr(image, "open_file", refusing_open)
    plan = build_plan(image, [_short_read_profile()], host_os="windows")

    with pytest.raises(extractor.ExtractError, match="E_EXTRACT_UNSAFE_PATH"):
        extractor.materialize(image, plan, tmp_path)

    assert [warning for volume in plan.volumes for warning in volume.warnings] == []


def test_a_source_that_cannot_be_read_still_continues_as_a_partial_read(tmp_path: Path) -> None:
    """ソース側の読取失敗は従来どおり、そのファイルだけを外して継続する。"""
    image = _ShortReadImage(payloads={"/Windows/two.dat": b"2"}, sizes={"/Windows/two.dat": 1})
    real_open_file = image.open_file

    def refusing_open(_volume: VolumeRef, path: str, *, stream: str | None = None) -> io.BytesIO:
        if path.endswith("one.dat"):
            error = "unreadable record"
            raise RuntimeError(error)
        return real_open_file(_volume, path, stream=stream)

    image.open_file = refusing_open  # type: ignore[method-assign]
    image.payloads["/Windows/one.dat"] = b"1"
    image.sizes["/Windows/one.dat"] = 1
    plan = build_plan(image, [_short_read_profile()], host_os="windows")

    written = extractor.materialize(image, plan, tmp_path)

    assert [warning for volume in plan.volumes for warning in volume.warnings] == [
        "W_EXTRACT_PARTIAL_READ: /Windows/one.dat: unreadable record",
    ]
    assert [file.relative_path for file in written["p2", "file_collection"]] == ["two.dat"]


def test_a_read_longer_than_the_advertised_size_is_also_reported(tmp_path: Path) -> None:
    """長すぎる読み出しも記録と食い違う。どちら向きのずれも黙って受け入れない。"""
    image = _ShortReadImage(payloads={"/Windows/long.dat": b"0123456789"}, sizes={"/Windows/long.dat": 4})
    plan = build_plan(image, [_short_read_profile()], host_os="windows")

    written = extractor.materialize(image, plan, tmp_path)

    warnings = [warning for volume in plan.volumes for warning in volume.warnings]
    assert warnings == ["W_EXTRACT_PARTIAL_READ: /Windows/long.dat: expected 4 bytes, read 10"]
    assert written == {}


def test_a_stream_planned_without_a_size_records_what_it_read(tmp_path: Path) -> None:
    """ADSはストリーム長が読み出すまで分からないため、照合の対象外とする (15.5節)。"""
    image = _AdsImage({"/$Extend/$UsnJrnl": ["$J"]})
    profile = _ads_profile("/$Extend/$UsnJrnl:$J", artifact_type="ntfs_metadata_dir", detect="/$Extend")
    plan = build_plan(image, [profile], host_os="windows")
    planned_stream = plan.volumes[0].artifacts[0].files[0]
    assert planned_stream.size is None

    written = extractor.materialize(image, plan, tmp_path)

    assert [warning for volume in plan.volumes for warning in volume.warnings] == []
    assert [file.size for file in written["p2", "ntfs_metadata_dir"]] == [len(_ads_content("/$Extend/$UsnJrnl", "$J"))]


# ---------------------------------------------------------------------------
# EXT-DIR-001: the {dir} placeholder (docs/design/14 14.15, 15.4「パス指定規約」)


def _dir_profile(*paths: str, detect: str = "/$Recycle.Bin") -> ExtractProfile:
    return _collision_profile({"artifact_type": "file_collection", "paths": list(paths)}, detect=detect)


def test_a_dir_placeholder_keeps_the_matched_directory_in_the_output_name() -> None:
    """Two users' `$I` files with one name stay apart because the SID directory is kept."""
    image = _NamedFilesImage(
        ["/$Recycle.Bin/S-1-5-21-1-1000/$IAAAAAA.txt", "/$Recycle.Bin/S-1-5-21-1-1001/$IAAAAAA.txt", "/$Recycle.Bin/S-1-5-21-1-1001/$RAAAAAA.txt"],
        dirs=["/$Recycle.Bin", "/$Recycle.Bin/S-1-5-21-1-1000", "/$Recycle.Bin/S-1-5-21-1-1001"],
    )

    plan = build_plan(image, [_dir_profile("/$Recycle.Bin/{dir}/$I*")], host_os="windows")

    artifact = plan.volumes[0].artifacts[0]
    assert [item.relative_path for item in artifact.files] == ["S-1-5-21-1-1000/$IAAAAAA.txt", "S-1-5-21-1-1001/$IAAAAAA.txt"]
    assert artifact.user_map() == []


def test_a_dir_placeholder_is_matched_like_a_single_level_glob() -> None:
    """A pattern whose literal part follows the placeholder still resolves."""
    image = _NamedFilesImage(["/Recycler/S-1-5-21-1-500/INFO2"], dirs=["/Recycler", "/Recycler/S-1-5-21-1-500"])

    plan = build_plan(image, [_dir_profile("/Recycler/{dir}/INFO2", detect="/Recycler")], host_os="windows")

    assert [item.relative_path for item in plan.volumes[0].artifacts[0].files] == ["S-1-5-21-1-500/INFO2"]


def test_a_dir_placeholder_after_a_globstar_takes_the_directory_the_volume_has() -> None:
    """`**` can match no level or several before `{dir}`; the name kept is the real directory's, not a pattern position."""
    sid = "S-1-5-21-1-1000"
    image = _NamedFilesImage(
        [
            f"/$Recycle.Bin/{sid}/$IAAAAAA.txt",
            f"/nested/$Recycle.Bin/{sid}/$IBBBBBB.txt",
            f"/a/b/c/$Recycle.Bin/{sid}/$ICCCCCC.txt",
        ],
        dirs=[
            "/$Recycle.Bin",
            f"/$Recycle.Bin/{sid}",
            "/nested",
            "/nested/$Recycle.Bin",
            f"/nested/$Recycle.Bin/{sid}",
            "/a",
            "/a/b",
            "/a/b/c",
            "/a/b/c/$Recycle.Bin",
            f"/a/b/c/$Recycle.Bin/{sid}",
        ],
        single_level_glob=True,
    )

    plan = build_plan(image, [_dir_profile("/**/$Recycle.Bin/{dir}/$I*", detect="/$Recycle.Bin")], host_os="windows")

    assert sorted(item.relative_path for item in plan.volumes[0].artifacts[0].files) == [
        f"{sid}/$IAAAAAA.txt",
        f"{sid}/$IBBBBBB.txt",
        f"{sid}/$ICCCCCC.txt",
    ]


def test_a_dir_placeholder_directly_after_a_globstar_keeps_each_matched_directory() -> None:
    """The reviewer's case: `/**/{dir}/$I*` over a nested tree, with two SIDs sharing a file name."""
    image = _NamedFilesImage(
        ["/nested/$Recycle.Bin/S-1-5-21-1-1000/$IAAAAAA.txt", "/nested/$Recycle.Bin/S-1-5-21-1-1001/$IAAAAAA.txt"],
        dirs=["/nested", "/nested/$Recycle.Bin", "/nested/$Recycle.Bin/S-1-5-21-1-1000", "/nested/$Recycle.Bin/S-1-5-21-1-1001"],
        single_level_glob=True,
    )

    plan = build_plan(image, [_dir_profile("/**/{dir}/$I*", detect="/nested")], host_os="windows")

    names = sorted(item.relative_path for item in plan.volumes[0].artifacts[0].files)
    assert names == ["S-1-5-21-1-1000/$IAAAAAA.txt", "S-1-5-21-1-1001/$IAAAAAA.txt"]


def test_a_pattern_with_two_dir_placeholders_is_rejected() -> None:
    with pytest.raises(ValueError, match="E_EXTRACT_PROFILE_INVALID"):
        _dir_profile("/a/{dir}/b/{dir}/c")


def test_a_dir_placeholder_in_per_user_paths_is_rejected() -> None:
    with pytest.raises(ValueError, match="E_EXTRACT_PROFILE_INVALID"):
        _collision_profile({"artifact_type": "file_collection", "per_user_paths": ["/Users/{username}/{dir}/x"]})


def test_a_dir_placeholder_that_is_not_a_whole_component_is_rejected() -> None:
    with pytest.raises(ValueError, match="E_EXTRACT_PROFILE_INVALID"):
        _dir_profile("/a/x{dir}/b")


def test_a_dir_placeholder_is_resolved_by_the_real_filesystem_glob(tmp_path: Path) -> None:
    """The same cases as above against dissect itself, not a stand-in: `**` before `{dir}` at zero and several levels."""
    sid_one, sid_two = "S-1-5-21-1-1000", "S-1-5-21-1-1001"
    files = {
        "Windows/placeholder.txt": b"x",
        f"$Recycle.Bin/{sid_one}/$IAAAAAA.txt": b"one",
        f"$Recycle.Bin/{sid_two}/$IAAAAAA.txt": b"two",
        f"nested/$Recycle.Bin/{sid_one}/$IBBBBBB.txt": b"three",
        f"$Recycle.Bin/{sid_one}/$RAAAAAA.txt": b"content",
    }
    image_path = tmp_path / "disk.raw"
    image_path.write_bytes(build_disk_image(build_tar_filesystem(files)))
    profile = _dir_profile("/**/$Recycle.Bin/{dir}/$I*", detect="/Windows")

    with open_image(image_path) as image:
        plan = build_plan(image, [profile], host_os="windows")

    planned = [item for volume in plan.volumes for artifact in volume.artifacts for item in artifact.files]
    assert sorted(item.relative_path for item in planned) == [f"{sid_one}/$IAAAAAA.txt", f"{sid_one}/$IBBBBBB.txt", f"{sid_two}/$IAAAAAA.txt"]


def test_target_rejects_a_type_only_the_dump_job_registers(tmp_path):
    text = """
schema_version: "1.0"
name: bad
os: windows
targets:
  - artifact_type: derived_files
    paths: ["/Windows/System32/config/SOFTWARE"]
"""
    with pytest.raises(ExtractProfileError, match="E_EXTRACT_PROFILE_INVALID: .*derived_files"):
        load_profile(_write_profile(tmp_path, text))


# ---------------------------------------------------------------------------
# OPT-001..005: targets whose absence is normal (docs/design/14 14.31, 15.4「版によって無い対象（optional_paths）」)


def _optional_profile(**target: object) -> ExtractProfile:
    return _collision_profile({"artifact_type": "file_collection", **target}, detect="/Windows")


def test_missing_optional_paths_record_no_warning_while_a_path_miss_still_does() -> None:
    """OPT-001/OPT-003: literal, glob and {dir} entries the volume lacks stay silent; the paths miss still warns."""
    image = _NamedFilesImage(
        ["/Windows/keep.dat", "/Recycler/S-1-5-21-1-500/INFO2"],
        dirs=["/Recycler", "/Recycler/S-1-5-21-1-500"],
        single_level_glob=True,
    )
    profile = _optional_profile(
        paths=["/Windows/keep.dat", "/Windows/gone.dat"],
        optional_paths=["/Windows/gone.db", "/Windows/*.missing", "/Recycled/INFO2", "/Recycler/{dir}/INFO2"],
    )

    plan = build_plan(image, [profile], host_os="windows")

    warnings = plan.volumes[0].warnings
    assert "W_EXTRACT_TARGET_MISSING: p2 /Windows/gone.dat" in warnings
    assert not [warning for warning in warnings if "gone.db" in warning or "*.missing" in warning or "INFO2" in warning]
    # keep.dat, plus the INFO2 the {dir} optional entry found: optional misses are silent, matches are collected.
    assert sorted(item.relative_path for _, artifact in plan.planned_artifacts() for item in artifact.files) == [
        "S-1-5-21-1-500/INFO2",
        "keep.dat",
    ]


def test_an_optional_path_extracts_like_a_path_and_shares_its_seen_set() -> None:
    """OPT-002: a match is planned with the same output name; a source two patterns reach is taken once."""
    image = _NamedFilesImage(["/Windows/Programs/Amcache.db", "/Windows/Programs/Amcache.db-wal"])
    profile = _optional_profile(
        paths=["/Windows/Programs/Amcache.db"],
        optional_paths=["/Windows/Programs/*.db", "/Windows/Programs/*.db-wal"],
    )

    plan = build_plan(image, [profile], host_os="windows")

    artifact = plan.volumes[0].artifacts[0]
    assert sorted(item.relative_path for item in artifact.files) == ["Amcache.db", "Amcache.db-wal"]
    assert artifact.user_map() == []
    assert plan.volumes[0].warnings == []


def test_a_target_claiming_one_output_from_both_lists_is_rejected() -> None:
    """OPT-002: paths and optional_paths collide the way two paths do -- one output directory, one name."""
    image = _NamedFilesImage(["/Windows/A/same.dat", "/Windows/B/same.dat"])
    profile = _optional_profile(paths=["/Windows/A/*"], optional_paths=["/Windows/B/*"])

    with pytest.raises(ExtractError, match="E_EXTRACT_PROFILE_INVALID"):
        build_plan(image, [profile], host_os="windows")


def test_an_optional_target_is_unplanned_and_a_pathless_target_still_warns_nothing() -> None:
    """A target holding only optional_paths is a whole target: with nothing on the volume it plans
    no artifact and stays silent, the way a client Windows answers for recentfilecache_dir."""
    image = _NamedFilesImage(["/Windows/other.dat"])
    profile = _optional_profile(optional_paths=["/Windows/AppCompat/Programs/RecentFileCache.bcf"])

    plan = build_plan(image, [profile], host_os="windows")

    assert plan.volumes[0].artifacts == []
    assert plan.volumes[0].warnings == []


def test_an_unreadable_optional_stream_warns_like_a_path_one_on_a_non_ntfs_volume() -> None:
    """OPT-004: "cannot read" is warned exactly as for paths; only "not found" stays silent."""

    class Ext4Image:
        def volumes(self) -> list[VolumeRef]:
            return [VolumeRef(partition_key="p0", index=0, fs_type="ext4")]

        def exists(self, _volume: VolumeRef, _path: str, *, stream: str | None = None) -> bool:
            return stream is None

        def iter_files(self, _volume: VolumeRef, _pattern: str):
            yield FileRef(path="/var/log/file", is_dir=False, size=1)

    profile = ExtractProfile.model_validate(
        {
            "schema_version": "1.0",
            "name": "ads-optional-on-linux",
            "os": "linux",
            "detect": {"require_paths": ["/etc/fstab"]},
            "targets": [{"artifact_type": "file_collection", "optional_paths": ["/var/log/file:$DATA"]}],
        },
    )

    plan = build_plan(Ext4Image(), [profile], host_os="linux")

    warnings = [warning for planned in plan.volumes for warning in planned.warnings]
    assert any("W_EXTRACT_TARGET_MISSING" in warning and "requires NTFS" in warning for warning in warnings)
    assert plan.total_files() == 0


def test_optional_paths_follow_the_same_target_rules(tmp_path) -> None:
    """OPT-005: optional_paths alone is a copy target; with generate it is rejected; the path checks apply."""

    def target_text(target_body: str) -> str:
        return f"""
schema_version: "1.0"
name: optional
os: windows
targets:
  - artifact_type: recentfilecache_dir
{target_body}
"""

    accepted = load_profile(_write_profile(tmp_path, target_text('    optional_paths: ["/a/b"]'), name="ok.yaml"))
    assert accepted.targets[0].optional_paths == ["/a/b"]

    with pytest.raises(ExtractProfileError, match="E_EXTRACT_PROFILE_INVALID"):
        load_profile(_write_profile(tmp_path, target_text('    optional_paths: ["/a/b"]\n    generate: filesystem_timeline'), name="gen.yaml"))

    with pytest.raises(ExtractProfileError, match="E_EXTRACT_PROFILE_INVALID"):
        load_profile(_write_profile(tmp_path, target_text("    optional_paths: [42]"), name="not-str.yaml"))

    with pytest.raises(ExtractProfileError, match="E_EXTRACT_PROFILE_INVALID"):
        load_profile(_write_profile(tmp_path, target_text('    optional_paths: ["/a/b::$DATA"]'), name="stream.yaml"))

    with pytest.raises(ExtractProfileError, match="E_EXTRACT_PROFILE_INVALID"):
        load_profile(_write_profile(tmp_path, target_text('    optional_paths: ["/a/x{dir}/b"]'), name="dir.yaml"))


class _VolumesImage:
    """Several volumes, each with its own files: ``{partition_key: (fs_type, [paths])}``."""

    def __init__(self, volumes: dict[str, tuple[str | None, list[str]]]) -> None:
        self.files = {key: paths for key, (_, paths) in volumes.items()}
        self._volumes = [VolumeRef(partition_key=key, index=index, fs_type=fs) for index, (key, (fs, _)) in enumerate(volumes.items())]

    def volumes(self) -> list[VolumeRef]:
        return self._volumes

    def exists(self, volume: VolumeRef, path: str, *, stream: str | None = None) -> bool:
        return stream is None and path in self.files[volume.partition_key]

    def iter_files(self, volume: VolumeRef, pattern: str):
        for path in self.files[volume.partition_key]:
            if fnmatch.fnmatchcase(path.lower(), pattern.lower()):
                yield FileRef(path=path, is_dir=False, size=1)

    def iter_streams(self, _volume: VolumeRef, _path: str, _pattern: str):
        return iter(())


def _guide7_image() -> _VolumesImage:
    return _VolumesImage(
        {
            "p1": ("ntfs", ["/Users/a/found.txt"]),
            "p2": ("vfat", ["/other.txt"]),
            "p3": ("ntfs", []),
            "p4": (None, []),  # no readable filesystem
        },
    )


def test_adhoc_without_a_partition_warns_once_and_without_a_volume_for_a_path_no_volume_has() -> None:
    """G7F-003: a path one volume has is silent elsewhere; the ADS pattern no volume matches is named once, with the non-NTFS skip."""
    plan = build_adhoc_plan(
        _guide7_image(),
        ["/Users/*/found.txt", "/Users/a/gone.exe", "/Users/a/found.txt:ads"],
        artifact_type="file_collection",
    )

    assert plan.warnings == [
        "W_EXTRACT_TARGET_MISSING: /Users/a/gone.exe",
        "W_EXTRACT_TARGET_MISSING: /Users/a/found.txt:ads (the stream was not searched on volumes that are not NTFS)",
    ]
    volume_warnings = [warning for volume in plan.volumes for warning in volume.warnings]
    assert volume_warnings == ["W_EXTRACT_UNSUPPORTED_FS: p4 has no readable filesystem"]
    assert plan.total_files() == 1


def test_adhoc_ads_matched_on_an_ntfs_volume_is_not_warned_for_the_fat_volume() -> None:
    class StreamImage(_VolumesImage):
        def exists(self, volume: VolumeRef, path: str, *, stream: str | None = None) -> bool:
            return path in self.files[volume.partition_key] and (stream in (None, "ads"))

    image = StreamImage({"p1": ("ntfs", ["/x.txt"]), "p2": ("vfat", ["/x.txt"])})

    plan = build_adhoc_plan(image, ["/x.txt:ads"], artifact_type="file_collection")

    assert plan.warnings == []
    assert [warning for volume in plan.volumes for warning in volume.warnings] == []


def test_adhoc_with_a_partition_keeps_the_per_volume_warnings_with_their_reason() -> None:
    """G7F-004."""
    plan = build_adhoc_plan(_guide7_image(), ["/Users/a/gone.exe", "/Users/a/found.txt:ads"], artifact_type="file_collection", partition_keys=["p2"])

    assert plan.warnings == []
    assert plan.volumes[0].warnings == [
        "W_EXTRACT_TARGET_MISSING: p2 /Users/a/gone.exe",
        "W_EXTRACT_TARGET_MISSING: p2 /Users/a/found.txt:ads requires NTFS, got vfat",
    ]


def test_adhoc_overlapping_patterns_do_not_make_a_present_path_missing() -> None:
    """The second pattern's only match was already taken by the first: it is reached, not missing."""
    plan = build_adhoc_plan(_guide7_image(), ["/Users/a/found.txt", "/Users/*/found.txt"], artifact_type="file_collection")

    assert plan.warnings == []
    assert plan.total_files() == 1
