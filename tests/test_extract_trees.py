# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``per_user_trees`` and the browser targets of the extraction profiles (BRW-013; docs/design/15-disk-image-extraction.md 15.4「木の複製」)."""

from __future__ import annotations

import io
import tarfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from atoami.cli import main
from atoami.extract import extractor
from atoami.extract.image_source import FileRef, ImageSource, VolumeRef
from atoami.extract.manifest import MANIFEST_FILENAME
from atoami.extract.profile import ExtractTarget, load_profile
from tests.synthetic_image import WINDOWS_VOLUME_FILES, build_disk_image, build_tar_filesystem, build_volume_image

CASE_ID = "IR-2026-001"
HOST_ID = "host-001"
PROFILES_DIR = str(Path("config/extract_profiles"))
CHROME = "AppData/Local/Google/Chrome/User Data"
EDGE = "AppData/Local/Microsoft/Edge/User Data"
FIREFOX = "AppData/Roaming/Mozilla/Firefox"

BROWSER_FILES = {
    f"Users/jdoe/{CHROME}/Local State": b"state-jdoe",
    f"Users/jdoe/{CHROME}/Default/Preferences": b"{}",
    f"Users/jdoe/{CHROME}/Default/History": b"history-jdoe-default",
    f"Users/jdoe/{CHROME}/Default/Network/Cookies": b"cookies-jdoe",
    f"Users/jdoe/{CHROME}/Profile 1/Preferences": b"{}",
    f"Users/jdoe/{CHROME}/Profile 1/History": b"history-jdoe-p1",
    f"Users/jdoe/{CHROME}/Profile 1/Extensions/abcd/1.0/manifest.json": b"{}",
    f"Users/jdoe/{FIREFOX}/profiles.ini": b"[Profile0]",
    f"Users/jdoe/{FIREFOX}/Profiles/x.default/places.sqlite": b"places-jdoe",
    f"Users/asmith/{EDGE}/Default/Preferences": b"{}",
    f"Users/asmith/{EDGE}/Default/History": b"history-asmith-edge",
    # A user without a browser directory only has a hive, which no browser target names.
    "Users/bob/NTUSER.DAT": b"ntuser-bob",
}


def _prepare(tmp_path: Path, image_bytes: bytes, *, host_os: str = "windows") -> Path:
    cases_dir = tmp_path / "cases"
    image_path = tmp_path / "evidence" / "disk.raw"
    image_path.parent.mkdir(parents=True, exist_ok=True)
    image_path.write_bytes(image_bytes)
    base = ["--case-id", CASE_ID, "--cases-dir", str(cases_dir)]
    assert main(["create-case", *base]) == 0
    assert main(["add-host", *base, "--host-id", HOST_ID, "--os", host_os]) == 0
    assert main(["add-artifact", *base, "--host-id", HOST_ID, "--type", "disk_image", "--path", str(image_path)]) == 0
    return cases_dir


def _extract(cases_dir: Path, *extra: str) -> int:
    return main(
        [
            "extract",
            "--case-id",
            CASE_ID,
            "--cases-dir",
            str(cases_dir),
            "--host-id",
            HOST_ID,
            "--artifact-id",
            "disk_image-001",
            "--profiles-dir",
            PROFILES_DIR,
            *extra,
        ]
    )


def _browser_dir(cases_dir: Path) -> Path:
    return cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p2" / "browser_dir"


def _manifest(cases_dir: Path) -> dict[str, Any]:
    return yaml.safe_load((cases_dir / CASE_ID / "case.yaml").read_text(encoding="utf-8"))


def _warnings(cases_dir: Path) -> list[str]:
    import json  # noqa: PLC0415

    path = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME
    return [warning for volume in json.loads(path.read_text(encoding="utf-8"))["volumes"] for warning in volume["warnings"]]


# ----------------------------------------------------------------------
# The profile
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ("/Users/x/AppData/Local/Google/Chrome/User Data", "exactly once"),
        ("/Users/{username}/{username}/x", "exactly once"),
        ("/Users/{username}/AppData/*/User Data", "glob"),
        ("/Users/{username}/{dir}/User Data", "{dir}"),
        ("Users/{username}/AppData", "absolute"),
        ("/Users/{username}", "absolute"),
    ],
)
def test_a_tree_entry_that_does_not_name_a_directory_below_a_user_is_refused(entry: str, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ExtractTarget(artifact_type="browser_dir", per_user_trees=[entry])


def test_a_target_may_combine_trees_with_the_other_copy_keys() -> None:
    target = ExtractTarget(
        artifact_type="browser_dir", paths=["/x/y"], per_user_paths=["/Users/{username}/a"], per_user_trees=["/Users/{username}/b"]
    )

    assert target.per_user_trees == ["/Users/{username}/b"]


def test_the_shipped_profiles_list_the_browser_trees() -> None:
    windows = load_profile(Path(PROFILES_DIR) / "windows-default.yaml")
    linux = load_profile(Path(PROFILES_DIR) / "linux-default.yaml")

    win_trees = next(target for target in windows.targets if target.artifact_type == "browser_dir").per_user_trees
    assert [tree.removeprefix("/Users/{username}/") for tree in win_trees] == [
        "AppData/Local/Google/Chrome/User Data",
        "AppData/Local/Chromium/User Data",
        "AppData/Local/Microsoft/Edge/User Data",
        "AppData/Local/BraveSoftware/Brave-Browser/User Data",
        "AppData/Local/Vivaldi/User Data",
        "AppData/Roaming/Opera Software/Opera Stable",
        "AppData/Roaming/Opera Software/Opera GX Stable",
        "AppData/Local/Opera Software/Opera Stable",
        "AppData/Local/Opera Software/Opera GX Stable",
        "AppData/Roaming/Mozilla/Firefox",
        "AppData/Local/Mozilla/Firefox",
        "AppData/Local/Microsoft/Windows/WebCache",
        "AppData/Local/Microsoft/Windows/History",
        "AppData/Local/Microsoft/Windows/Temporary Internet Files",
        "AppData/Roaming/Microsoft/Windows/Cookies",
    ]
    assert (linux.os, [target.artifact_type for target in linux.targets], linux.detect.require_paths) == ("linux", ["browser_dir"], ["/etc/fstab"])
    assert "/home/{username}/.mozilla/firefox" in linux.targets[0].per_user_trees
    assert "/home/{username}/.config/opera" in linux.targets[0].per_user_trees
    assert "/home/{username}/.var/app/org.mozilla.firefox/.mozilla/firefox" in linux.targets[0].per_user_trees
    for cache in (".cache/mozilla/firefox", "snap/firefox/common/.cache/mozilla/firefox", ".var/app/org.mozilla.firefox/cache/mozilla/firefox"):
        assert f"/home/{{username}}/{cache}" in linux.targets[0].per_user_trees
    # The Chromium caches live outside the profile, so their trees are copied too (ADR-0146).
    for cache in (
        ".cache/google-chrome",
        ".cache/chromium",
        ".cache/microsoft-edge",
        ".cache/BraveSoftware/Brave-Browser",
        ".cache/vivaldi",
        ".cache/opera",
        "snap/chromium/common/.cache/chromium",
        ".var/app/com.google.Chrome/cache/google-chrome",
        ".var/app/org.chromium.Chromium/cache/chromium",
        ".var/app/com.microsoft.Edge/cache/microsoft-edge",
        ".var/app/com.brave.Browser/cache/BraveSoftware/Brave-Browser",
    ):
        assert f"/home/{{username}}/{cache}" in linux.targets[0].per_user_trees


# ----------------------------------------------------------------------
# Extraction
# ----------------------------------------------------------------------


@pytest.fixture
def cases_dir(tmp_path: Path) -> Path:
    cases = _prepare(tmp_path, build_disk_image(build_tar_filesystem({**WINDOWS_VOLUME_FILES, **BROWSER_FILES})))
    assert _extract(cases) == 0
    return cases


def test_a_tree_is_copied_below_the_user_with_its_path_from_the_home(cases_dir: Path) -> None:
    root = _browser_dir(cases_dir)

    assert (root / "jdoe" / CHROME / "Default" / "Network" / "Cookies").read_bytes() == b"cookies-jdoe"
    assert (root / "jdoe" / CHROME / "Profile 1" / "Extensions" / "abcd" / "1.0" / "manifest.json").read_bytes() == b"{}"
    assert (root / "jdoe" / FIREFOX / "Profiles" / "x.default" / "places.sqlite").read_bytes() == b"places-jdoe"
    assert (root / "asmith" / EDGE / "Default" / "History").read_bytes() == b"history-asmith-edge"
    # The same name in two profiles is two files: the tree is not flattened.
    assert (root / "jdoe" / CHROME / "Default" / "History").read_bytes() != (root / "jdoe" / CHROME / "Profile 1" / "History").read_bytes()
    assert sorted(path.name for path in root.iterdir()) == ["asmith", "jdoe"]


def test_the_user_map_names_the_users_that_had_a_tree_only(cases_dir: Path) -> None:
    artifacts = _manifest(cases_dir)["hosts"][0]["artifacts"]
    browser = next(artifact for artifact in artifacts if artifact["type"] == "browser_dir")

    assert browser["metadata"]["user_map"] == [{"username": "asmith", "folder": "asmith"}, {"username": "jdoe", "folder": "jdoe"}]


def test_a_user_or_an_entry_without_the_directory_is_not_warned_about(cases_dir: Path) -> None:
    warnings = _warnings(cases_dir)

    assert not any("User Data" in warning or "Firefox" in warning or "Brave" in warning for warning in warnings)


def test_the_runner_reads_what_was_extracted(cases_dir: Path) -> None:
    from atoami.runners.browser.profiles import find_profiles  # noqa: PLC0415 -- only this test needs the runner side

    profiles = find_profiles(_browser_dir(cases_dir))

    assert {(profile.engine, profile.browser, profile.name) for profile in profiles} == {
        ("chromium", "chrome", "Default"),
        ("chromium", "chrome", "Profile 1"),
        ("chromium", "edge", "Default"),
        ("firefox", "firefox", "Profiles/x.default"),
    }


def test_the_files_of_the_tree_are_recorded_with_their_source_and_hash(cases_dir: Path) -> None:
    import json  # noqa: PLC0415

    path = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / MANIFEST_FILENAME
    files = [
        file
        for volume in json.loads(path.read_text(encoding="utf-8"))["volumes"]
        for artifact in volume["derived_artifacts"]
        for file in artifact.get("files", [])
    ]
    cookies = next(file for file in files if file["source_path"].endswith("Network/Cookies"))

    assert cookies["source_path"].lstrip("/") == f"Users/jdoe/{CHROME}/Default/Network/Cookies"
    assert cookies["relative_path"] == f"jdoe/{CHROME}/Default/Network/Cookies"
    assert cookies["sha256"]


def test_a_volume_without_the_directories_extracts_no_browser_artifact(tmp_path: Path) -> None:
    cases = _prepare(tmp_path, build_disk_image())
    assert _extract(cases) == 0

    assert not _browser_dir(cases).exists()
    assert all(artifact["type"] != "browser_dir" for artifact in _manifest(cases)["hosts"][0]["artifacts"])


# ----------------------------------------------------------------------
# The image side
# ----------------------------------------------------------------------


def _tar_with_links() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in (("home/alice/.config/chromium/Default/History", b"h"), ("home/alice/.config/chromium/Local State", b"s")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        for name, target in (("home/alice/.config/chromium/SingletonLock", "host-1234"), ("home/alice/.config/chromium/Link", "/etc")):
            link = tarfile.TarInfo(name)
            link.type = tarfile.SYMTYPE
            link.linkname = target
            archive.addfile(link)
        etc = tarfile.TarInfo("etc/fstab")
        etc.size = 0
        archive.addfile(etc, io.BytesIO(b""))
    return buffer.getvalue()


def test_a_listing_of_a_tree_skips_links_and_follows_directories(tmp_path: Path) -> None:
    image_path = tmp_path / "volume.raw"
    image_path.write_bytes(build_volume_image(_tar_with_links()))

    with ImageSource(image_path) as image:
        volume = image.volumes()[0]
        paths = [entry.path for entry in image.iter_tree(volume, "/home/alice/.config/chromium")]

    assert sorted(path.lstrip("/") for path in paths) == ["home/alice/.config/chromium/Default/History", "home/alice/.config/chromium/Local State"]


def test_the_linux_profile_copies_a_users_chromium_tree(tmp_path: Path) -> None:
    cases = _prepare(tmp_path, build_volume_image(_tar_with_links()), host_os="linux")
    # A volume without a partition table is p0.
    assert _extract(cases) == 0

    root = cases / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p0" / "browser_dir"
    assert (root / "alice" / ".config" / "chromium" / "Default" / "History").read_bytes() == b"h"
    assert (root / "alice" / ".config" / "chromium" / "Local State").read_bytes() == b"s"
    assert not (root / "alice" / ".config" / "chromium" / "SingletonLock").exists()
    assert not (root / "alice" / ".config" / "chromium" / "Link").exists()


def _tar_of(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in {"etc/fstab": b"", **files}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_the_linux_profile_copies_the_tree_of_root_below_root(tmp_path: Path) -> None:
    files = {
        "home/alice/.config/chromium/Default/History": b"alice",
        "root/.config/chromium/Default/History": b"root",
        "root/.config/opera/Preferences": b"{}",
    }
    cases = _prepare(tmp_path, build_volume_image(_tar_of(files)), host_os="linux")

    assert _extract(cases) == 0

    root = cases / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p0" / "browser_dir"
    assert (root / "root" / ".config" / "chromium" / "Default" / "History").read_bytes() == b"root"
    assert (root / "root" / ".config" / "opera" / "Preferences").read_bytes() == b"{}"
    assert (root / "alice" / ".config" / "chromium" / "Default" / "History").read_bytes() == b"alice"
    browser = next(artifact for artifact in _manifest(cases)["hosts"][0]["artifacts"] if artifact["type"] == "browser_dir")
    assert browser["metadata"]["user_map"] == [{"username": "alice", "folder": "alice"}, {"username": "root", "folder": "root"}]


def test_the_linux_profile_copies_a_chromium_cache_kept_outside_the_profile(tmp_path: Path) -> None:
    from atoami.runners.browser.profiles import find_profiles  # noqa: PLC0415 -- the runner side of the extracted tree

    files = {
        "home/alice/.config/google-chrome/Default/Preferences": b"{}",
        "home/alice/.cache/google-chrome/Default/Cache/Cache_Data/index": b"i",
        "home/alice/.cache/google-chrome/Default/Code Cache/js/index": b"j",
    }
    cases = _prepare(tmp_path, build_volume_image(_tar_of(files)), host_os="linux")

    assert _extract(cases) == 0

    root = cases / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p0" / "browser_dir"
    assert (root / "alice" / ".cache" / "google-chrome" / "Default" / "Cache" / "Cache_Data" / "index").read_bytes() == b"i"
    assert {(profile.name, profile.local, profile.root.name) for profile in find_profiles(root)} == {
        ("Default", False, "google-chrome"),
        ("Default", True, "google-chrome"),
    }


def test_a_home_directory_without_root_expands_no_root(tmp_path: Path) -> None:
    cases = _prepare(tmp_path, build_volume_image(_tar_of({"home/alice/.config/chromium/Default/History": b"alice"})), host_os="linux")

    assert _extract(cases) == 0

    root = cases / CASE_ID / HOST_ID / "extracted" / "disk_image-001" / "p0" / "browser_dir"
    assert sorted(path.name for path in root.iterdir()) == ["alice"]


def test_a_user_named_root_below_home_and_the_root_home_are_refused_when_they_map_to_one_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {"home/root/.config/chromium/Default/History": b"one", "root/.config/chromium/Default/History": b"two"}
    cases = _prepare(tmp_path, build_volume_image(_tar_of(files)), host_os="linux")

    assert _extract(cases) != 0

    assert "E_EXTRACT_PROFILE_INVALID" in capsys.readouterr().err


def test_the_root_home_is_expanded_for_per_user_paths_and_keeps_its_own_folder_when_paths_are_preserved() -> None:
    volume = VolumeRef(partition_key="p0", index=0, fs_type="ext4")

    class _Image:
        def iter_files(self, volume: VolumeRef, pattern: str) -> Any:  # noqa: ANN401, ARG002
            if pattern == "/home/*":
                yield FileRef(path="/home/alice", is_dir=True)
            elif pattern == "/root":
                yield FileRef(path="/root", is_dir=True)

    expanded = extractor._expand_user_patterns(_Image(), volume, "/home/{username}/.bashrc")  # type: ignore[arg-type]  # noqa: SLF001

    assert expanded == [("alice", "/home/alice/.bashrc", "/home/alice"), ("root", "/root/.bashrc", "/root")]
    assert extractor._expand_user_patterns(_Image(), volume, "/Users/{username}/x") == []  # type: ignore[arg-type]  # noqa: SLF001


class _StubImage:
    """An image whose tree holds names that cannot be written under an output directory."""

    def iter_files(self, volume: VolumeRef, pattern: str) -> Any:  # noqa: ANN401, ARG002
        if pattern == "/Users/*":
            yield FileRef(path="/Users/jdoe", is_dir=True)
        else:
            yield FileRef(path=pattern, is_dir=True)

    def iter_tree(self, volume: VolumeRef, directory: str) -> Any:  # noqa: ANN401, ARG002
        for name in ("Default/History", "Default/../escape", "a//b", "Default/Cookies"):
            yield FileRef(path=f"{directory}/{name}", is_dir=False, size=1, inode="1")


def test_a_name_that_cannot_be_an_output_path_is_warned_and_left_out() -> None:
    volume = VolumeRef(partition_key="p2", index=2, fs_type="ntfs")
    seen: set[str] = set()

    planned, rejected = extractor._plan_tree(_StubImage(), volume, "/Users/{username}/AppData/Local/Google/Chrome/User Data", seen)  # type: ignore[arg-type]  # noqa: SLF001

    assert sorted(file.relative_path for file in planned) == [f"jdoe/{CHROME}/Default/Cookies", f"jdoe/{CHROME}/Default/History"]
    assert len(rejected) == 2
    assert all(warning.startswith("W_EXTRACT_UNSAFE_PATH: p2") for warning in rejected)
    assert all(file.stream is None for file in planned)
