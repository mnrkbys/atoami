# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A whole-file verification stands for 24 hours while the file's stamp is unchanged (ADR-0249)."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from atoami.core import file_stamp, integrity
from atoami.core.case import ArtifactEntry, sha256_for_artifact, verify_artifact_integrity, verify_image_integrity
from atoami.core.file_stamp import FileStamp, Verified, stands_for_a_hash, storage_of, utc_text
from atoami.core.integrity import integrity_table_path, load_integrity_table, scan_tree, tree_sha256
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

# Reuse is only ever eligible on Linux (CPython reports the creation time as ctime on Windows), and these tests rewrite files and restore
# their modification time, which is only seen through a real ctime.
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="a reusable verification exists only on Linux")

LARGE = 4096  # what the tests treat as "large": REUSE_MIN_BYTES is lowered to this

EXT4_ROOT = [("/", "ext4", "/dev/sdd", "rw")]


@pytest.fixture(autouse=True)
def small_threshold_and_local_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    """Treat 4 KiB as large and every path as on a local file system, so the tests do not depend on the host's mounts."""
    monkeypatch.setattr(file_stamp, "REUSE_MIN_BYTES", LARGE)
    monkeypatch.setattr(file_stamp, "storage_of", lambda _path, _mounts=None: "ext4")


@pytest.fixture
def hashed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The names of the files whose bytes are read to hash them."""
    names: list[str] = []
    real = integrity.sha256_of_file

    def spy(path: Path, check: Callable[[], None] | None = None) -> str:
        names.append(path.name)
        return real(path, check)

    monkeypatch.setattr(integrity, "sha256_of_file", spy)
    return names


def _write(path: Path, size: int, seed: int = 1) -> None:
    path.write_bytes((hashlib.sha256(bytes([seed])).digest() * (size // 32 + 1))[:size])


def _entry(path: Path, artifact_type: ArtifactType, sha256: str, artifact_id: str = "artifact-001") -> ArtifactEntry:
    return ArtifactEntry(artifact_id=artifact_id, type=artifact_type, path=path, sha256=sha256, registered_at=datetime.now(UTC))


def _rewrite_keeping_mtime(path: Path, content: bytes) -> None:
    before = path.stat()
    path.write_bytes(content)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


def _table_at(case_dir: Path, artifact_id: str) -> dict:
    return json.loads(integrity_table_path(case_dir, "H", artifact_id).read_text(encoding="utf-8"))


def _age_the_table(case_dir: Path, artifact_id: str, by: timedelta) -> None:
    path = integrity_table_path(case_dir, "H", artifact_id)
    table = json.loads(path.read_text(encoding="utf-8"))
    for entry in table["entries"]:
        if "verified" in entry:
            entry["verified"]["at"] = utc_text(datetime.now(UTC) - by)
    path.write_text(json.dumps(table), encoding="utf-8")


# --- the storage ----------------------------------------------------------------------------------------------------------


MOUNTINFO = [
    r"81 66 8:48 / / rw,relatime - ext4 /dev/sdd rw,discard,errors=remount-ro",
    r"132 81 0:70 / /mnt/c rw,noatime - 9p C:\134 rw,aname=drvfs;path=C:\;uid=1000;gid=1000,cache=0x5",
    r"140 81 0:75 / /tmp rw,nosuid,nodev - tmpfs tmpfs rw,size=8101624k",
    r"150 81 0:90 / /srv/share rw,relatime - nfs4 server:/export rw,vers=4.2",
    r"151 81 0:91 / /mnt/ntfs rw,relatime - fuseblk /dev/sdb1 rw,user_id=0",
    r"152 81 0:92 / /var/lib/docker rw,relatime - overlay overlay rw,lowerdir=/a",
    r"153 81 0:93 / /mnt/my\040disk rw,relatime - xfs /dev/sdc rw",
    r"154 81 0:94 / /mnt/plan9 rw,relatime - 9p share rw,trans=virtio",
]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/home/user/disk.vmdk", "ext4"),
        ("/mnt/c/Users/x/disk.vmdk", "drvfs"),
        ("/tmp/x", "tmpfs"),
        ("/srv/share/disk.E01", None),
        ("/mnt/ntfs/disk.E01", None),
        ("/var/lib/docker/overlay/x", None),
        ("/mnt/my disk/x.raw", "xfs"),
        ("/mnt/plan9/x", None),
    ],
)
def test_only_storage_whose_fields_can_be_believed_is_eligible(monkeypatch: pytest.MonkeyPatch, path: str, expected: str | None) -> None:
    monkeypatch.undo()  # the autouse fixture replaced storage_of; this test needs the real one
    monkeypatch.setattr(os.path, "realpath", str)
    mounts = file_stamp._parse_mountinfo(MOUNTINFO)  # noqa: SLF001 -- the parser is the thing under test

    if os.name == "nt":
        pytest.skip("the Linux mount table")
    assert storage_of(file_stamp.Path(path), mounts) == expected


# --- when a recorded verification stands -------------------------------------------------------------------------------


def _verified(path: Path, *, at: datetime | None = None) -> Verified:
    stamp = file_stamp.stamp_of(path)
    assert stamp is not None
    return Verified(utc_text(at or datetime.now(UTC)), stamp)


def test_an_unchanged_large_file_stands(tmp_path: Path) -> None:
    file = tmp_path / "disk.raw"
    _write(file, LARGE)

    assert stands_for_a_hash(_verified(file), file, now=datetime.now(UTC))


def test_a_file_below_the_threshold_never_stands(tmp_path: Path) -> None:
    file = tmp_path / "small.raw"
    _write(file, LARGE - 1)
    info = file.stat()
    claimed = Verified(utc_text(datetime.now(UTC)), FileStamp(info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino, info.st_dev, "ext4"))

    assert file_stamp.stamp_of(file) is None
    assert not stands_for_a_hash(claimed, file, now=datetime.now(UTC))


def test_a_rewrite_with_the_modification_time_put_back_does_not_stand(tmp_path: Path) -> None:
    file = tmp_path / "disk.raw"
    _write(file, LARGE)
    verified = _verified(file)

    _rewrite_keeping_mtime(file, b"x" * LARGE)

    assert file.stat().st_mtime_ns == verified.stamp.mtime_ns
    assert not stands_for_a_hash(verified, file, now=datetime.now(UTC))


@pytest.mark.parametrize("field", ["size", "mtime_ns", "ctime_ns", "ino", "dev", "fs"])
def test_any_field_of_the_stamp_that_differs_does_not_stand(tmp_path: Path, field: str) -> None:
    file = tmp_path / "disk.raw"
    _write(file, LARGE)
    verified = _verified(file)
    current = getattr(verified.stamp, field)
    changed = replace(verified.stamp, **{field: "xfs" if field == "fs" else current + 1})

    assert not stands_for_a_hash(Verified(verified.at, changed), file, now=datetime.now(UTC))


def test_a_verification_older_than_24_hours_or_from_the_future_does_not_stand(tmp_path: Path) -> None:
    file = tmp_path / "disk.raw"
    _write(file, LARGE)
    now = datetime.now(UTC)

    assert stands_for_a_hash(_verified(file, at=now - timedelta(hours=23, minutes=59)), file, now=now)
    assert not stands_for_a_hash(_verified(file, at=now - timedelta(hours=24)), file, now=now)
    assert not stands_for_a_hash(_verified(file, at=now + timedelta(minutes=1)), file, now=now)


def test_a_time_that_is_not_utc_does_not_stand(tmp_path: Path) -> None:
    file = tmp_path / "disk.raw"
    _write(file, LARGE)
    stamp = _verified(file).stamp

    for text in ("yesterday", "2026-12-11T10:00:00", "2026-12-11T10:00:00+09:00"):
        assert not stands_for_a_hash(Verified(text, stamp), file, now=datetime.now(UTC))


def test_a_link_never_stands(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    file = real / "disk.raw"
    _write(file, LARGE)
    link_to_file = tmp_path / "link.raw"
    link_to_dir = tmp_path / "linkdir"
    try:
        link_to_file.symlink_to(file)
        link_to_dir.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not permitted here")
    verified = _verified(file)

    assert not stands_for_a_hash(verified, link_to_file, now=datetime.now(UTC))
    assert not stands_for_a_hash(verified, link_to_dir / "disk.raw", now=datetime.now(UTC))


def test_storage_that_cannot_be_identified_never_stands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "disk.raw"
    _write(file, LARGE)
    verified = _verified(file)

    monkeypatch.setattr(file_stamp, "storage_of", lambda _path, _mounts=None: None)

    assert not stands_for_a_hash(verified, file, now=datetime.now(UTC))


# --- the table ---------------------------------------------------------------------------------------------------------------


def test_the_recorded_verification_round_trips_and_a_malformed_one_is_dropped(tmp_path: Path) -> None:
    file = tmp_path / "disk.raw"
    _write(file, LARGE)
    sha = hashlib.sha256(file.read_bytes()).hexdigest()
    entry = integrity.TreeEntry("disk.raw", "file", sha, LARGE, _verified(file))
    case_dir = tmp_path / "case"

    assert integrity.record_integrity_table(case_dir, "H", "a-1", sha, [entry], fold="file")
    loaded = load_integrity_table(case_dir, "H", "a-1")
    assert loaded is not None
    assert loaded.entries[0].verified == entry.verified

    table = _table_at(case_dir, "a-1")
    table["entries"][0]["verified"]["ino"] = "not a number"
    integrity_table_path(case_dir, "H", "a-1").write_text(json.dumps(table), encoding="utf-8")
    broken = load_integrity_table(case_dir, "H", "a-1")
    assert broken is not None
    assert broken.entries[0].verified is None
    assert broken.adds_up()


# --- the verification --------------------------------------------------------------------------------------------------------


def _directory_artifact(tmp_path: Path) -> tuple[ArtifactEntry, Path, Path]:
    root = tmp_path / "mem"
    root.mkdir()
    _write(root / "big.mem", LARGE * 2, seed=1)
    _write(root / "small.txt", 100, seed=2)
    sha = tree_sha256(scan_tree(root))
    return _entry(root, ArtifactType.MEMORY_DIR, sha), root, tmp_path / "case"


def test_a_directory_rereads_only_what_cannot_be_reused(tmp_path: Path, hashed: list[str]) -> None:
    artifact, _root, case_dir = _directory_artifact(tmp_path)
    hashed.clear()

    verify_artifact_integrity(artifact, case_dir, "H")
    assert sorted(hashed) == ["big.mem", "small.txt"]
    hashed.clear()

    verify_artifact_integrity(artifact, case_dir, "H")
    assert hashed == ["small.txt"]


def test_a_rewritten_large_file_in_a_directory_is_a_mismatch_and_drops_what_was_recorded_as_verified(tmp_path: Path, hashed: list[str]) -> None:
    artifact, root, case_dir = _directory_artifact(tmp_path)
    verify_artifact_integrity(artifact, case_dir, "H")
    hashed.clear()

    _rewrite_keeping_mtime(root / "big.mem", b"y" * (LARGE * 2))

    with pytest.raises(ValueError, match="E_INPUT_HASH_MISMATCH"):
        verify_artifact_integrity(artifact, case_dir, "H")
    assert "big.mem" in hashed
    table = _table_at(case_dir, artifact.artifact_id)
    assert [entry["path"] for entry in table["entries"]] == ["big.mem", "small.txt"]
    assert all("verified" not in entry for entry in table["entries"])


def test_a_file_added_to_a_directory_is_still_a_mismatch_while_the_large_file_is_reused(tmp_path: Path, hashed: list[str]) -> None:
    artifact, root, case_dir = _directory_artifact(tmp_path)
    verify_artifact_integrity(artifact, case_dir, "H")
    hashed.clear()
    (root / "added.txt").write_text("new")

    with pytest.raises(ValueError, match="E_INPUT_HASH_MISMATCH"):
        verify_artifact_integrity(artifact, case_dir, "H")
    assert "big.mem" not in hashed


def test_after_24_hours_the_large_file_is_read_again(tmp_path: Path, hashed: list[str]) -> None:
    artifact, _root, case_dir = _directory_artifact(tmp_path)
    verify_artifact_integrity(artifact, case_dir, "H")
    hashed.clear()
    _age_the_table(case_dir, artifact.artifact_id, timedelta(hours=25))

    verify_artifact_integrity(artifact, case_dir, "H")

    assert sorted(hashed) == ["big.mem", "small.txt"]


def test_a_table_that_does_not_add_up_is_not_used(tmp_path: Path, hashed: list[str]) -> None:
    artifact, _root, case_dir = _directory_artifact(tmp_path)
    verify_artifact_integrity(artifact, case_dir, "H")
    hashed.clear()
    table = _table_at(case_dir, artifact.artifact_id)
    table["entries"][0]["sha256"] = "0" * 64  # an edited hash: the entries no longer fold to the recorded one
    integrity_table_path(case_dir, "H", artifact.artifact_id).write_text(json.dumps(table), encoding="utf-8")

    verify_artifact_integrity(artifact, case_dir, "H")

    assert sorted(hashed) == ["big.mem", "small.txt"]


def test_on_storage_that_cannot_be_trusted_nothing_is_recorded_or_reused(tmp_path: Path, hashed: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_stamp, "storage_of", lambda _path, _mounts=None: None)
    artifact, _root, case_dir = _directory_artifact(tmp_path)
    hashed.clear()

    verify_artifact_integrity(artifact, case_dir, "H")
    verify_artifact_integrity(artifact, case_dir, "H")

    assert hashed.count("big.mem") == 2
    assert all("verified" not in entry for entry in _table_at(case_dir, artifact.artifact_id)["entries"])


def test_a_single_file_artifact_is_reused_and_a_changed_one_is_not(tmp_path: Path, hashed: list[str]) -> None:
    file = tmp_path / "pagefile.sys"
    _write(file, LARGE * 2)
    artifact = _entry(file, ArtifactType.REGISTRY_HIVE, sha256_for_artifact(file, ArtifactType.REGISTRY_HIVE))
    case_dir = tmp_path / "case"
    hashed.clear()

    verify_artifact_integrity(artifact, case_dir, "H")
    verify_artifact_integrity(artifact, case_dir, "H")
    assert hashed == ["pagefile.sys"]

    _rewrite_keeping_mtime(file, b"z" * (LARGE * 2))
    with pytest.raises(ValueError, match="E_INPUT_HASH_MISMATCH"):
        verify_artifact_integrity(artifact, case_dir, "H")


def test_a_single_file_image_is_reused(tmp_path: Path, hashed: list[str]) -> None:
    image = tmp_path / "disk.raw"
    _write(image, LARGE * 2)
    artifact = _entry(image, ArtifactType.DISK_IMAGE, sha256_for_artifact(image, ArtifactType.DISK_IMAGE))
    case_dir = tmp_path / "case"
    hashed.clear()

    first = verify_image_integrity(artifact, case_dir, "H")
    second = verify_image_integrity(artifact, case_dir, "H")

    assert hashed == ["disk.raw"]
    assert first.files == second.files == frozenset({image})
    assert _table_at(case_dir, artifact.artifact_id)["fold"] == "file"


def test_an_image_of_several_files_reuses_only_the_large_ones(tmp_path: Path, hashed: list[str]) -> None:
    _write(tmp_path / "split.001", LARGE * 2, seed=1)
    _write(tmp_path / "split.002", 100, seed=2)
    image = tmp_path / "split.001"
    artifact = _entry(image, ArtifactType.DISK_IMAGE, sha256_for_artifact(image, ArtifactType.DISK_IMAGE))
    case_dir = tmp_path / "case"
    verify_image_integrity(artifact, case_dir, "H")
    hashed.clear()

    verify_image_integrity(artifact, case_dir, "H")
    assert hashed == ["split.002"]

    _rewrite_keeping_mtime(tmp_path / "split.001", b"q" * (LARGE * 2))
    with pytest.raises(ValueError, match=r"E_INPUT_HASH_MISMATCH: sha256 mismatch for .*split\.001"):
        verify_image_integrity(artifact, case_dir, "H")


# --- review of step B -----------------------------------------------------------------------------------------------


# Each topology is given as the rows ``mountinfo`` has: "<id> <parent> <dev> <root> <point> <opts> - <type> <source> <super>".
ROOT = r"1 0 8:1 / / rw - ext4 /dev/a rw"
TOPOLOGIES = [
    # a mount laid over another at the same point: the one over it is reached (its parent is the one it covers)
    ([ROOT, r"2 1 0:9 / /data rw - ext4 /dev/b rw", r"3 2 0:10 / /data rw - nfs4 srv:/x rw"], "/data/disk.raw", None),
    ([ROOT, r"2 1 0:9 / /data rw - nfs4 srv:/x rw", r"3 2 0:10 / /data rw - ext4 /dev/b rw"], "/data/disk.raw", "ext4"),
    # a mount made over a directory above an earlier one hides it: both have the root as parent
    ([ROOT, r"2 1 0:9 / /a/b rw - ext4 /dev/b rw", r"3 1 0:10 / /a rw - nfs4 srv:/x rw"], "/a/b/disk.raw", None),
    ([ROOT, r"2 1 0:9 / /a rw - nfs4 srv:/x rw", r"3 2 0:10 / /a/b rw - ext4 /dev/b rw"], "/a/b/disk.raw", "ext4"),
    # the namespace root may be its own parent (proc_pid_mountinfo(5))
    ([r"1 1 8:1 / / rw - ext4 /dev/a rw", r"2 1 0:9 / /a rw - nfs4 srv:/x rw", r"3 2 0:10 / /a/b rw - ext4 /dev/b rw"], "/a/b/disk.raw", "ext4"),
    ([r"1 1 8:1 / / rw - ext4 /dev/a rw", r"2 1 0:9 / /a rw - nfs4 srv:/x rw"], "/a/disk.raw", None),
    ([r"1 1 8:1 / / rw - ext4 /dev/a rw"], "/home/disk.raw", "ext4"),
    # a path outside every other mount is on the root's
    ([ROOT, r"2 1 0:9 / /a rw - nfs4 srv:/x rw"], "/home/disk.raw", "ext4"),
]


@pytest.mark.parametrize(("rows", "path", "expected"), TOPOLOGIES)
def test_the_visible_mount_is_found_from_the_topology_whatever_the_row_order(
    monkeypatch: pytest.MonkeyPatch, rows: list[str], path: str, expected: str | None
) -> None:
    monkeypatch.undo()
    monkeypatch.setattr(os.path, "realpath", str)

    for ordering in itertools.permutations(rows):
        assert storage_of(file_stamp.Path(path), file_stamp._parse_mountinfo(list(ordering))) == expected  # noqa: SLF001 -- the parser is the thing under test


def test_a_mount_table_that_has_no_single_root_or_two_candidates_for_one_point_is_not_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    monkeypatch.setattr(os.path, "realpath", str)
    parse = file_stamp._parse_mountinfo  # noqa: SLF001 -- the parser is the thing under test
    two_roots = [ROOT, r"5 0 8:2 / / rw - ext4 /dev/z rw"]
    two_at_a_point = [ROOT, r"2 1 0:9 / /data rw - ext4 /dev/b rw", r"3 1 0:10 / /data rw - ext4 /dev/c rw"]

    assert storage_of(file_stamp.Path("/data/x"), parse(two_roots)) is None
    assert storage_of(file_stamp.Path("/data/x"), parse(two_at_a_point)) is None
    assert storage_of(file_stamp.Path("/data/x"), []) is None


def test_a_collection_of_small_files_does_not_read_the_mount_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[int] = []
    monkeypatch.undo()
    monkeypatch.setattr(file_stamp, "REUSE_MIN_BYTES", LARGE)
    monkeypatch.setattr(file_stamp, "_mounts", lambda: reads.append(1) or [])
    for number in range(20):
        _write(tmp_path / f"small-{number}.txt", 100, seed=number)

    scan_tree(tmp_path, stamped=True)

    assert reads == []


def test_a_preview_of_a_changed_image_leaves_the_table_as_it_was(tmp_path: Path) -> None:
    image = tmp_path / "disk.raw"
    _write(image, LARGE * 2)
    artifact = _entry(image, ArtifactType.DISK_IMAGE, sha256_for_artifact(image, ArtifactType.DISK_IMAGE))
    case_dir = tmp_path / "case"
    verify_image_integrity(artifact, case_dir, "H")
    before = integrity_table_path(case_dir, "H", artifact.artifact_id).read_bytes()
    _rewrite_keeping_mtime(image, b"w" * (LARGE * 2))

    with pytest.raises(ValueError, match="E_INPUT_HASH_MISMATCH"):
        verify_image_integrity(artifact, case_dir, "H", record=False)

    assert integrity_table_path(case_dir, "H", artifact.artifact_id).read_bytes() == before


def test_a_single_file_table_that_names_another_file_is_not_used_for_the_image(tmp_path: Path, hashed: list[str]) -> None:
    image = tmp_path / "disk.raw"
    _write(image, LARGE * 2)
    artifact = _entry(image, ArtifactType.DISK_IMAGE, sha256_for_artifact(image, ArtifactType.DISK_IMAGE))
    case_dir = tmp_path / "case"
    verify_image_integrity(artifact, case_dir, "H")
    table = _table_at(case_dir, artifact.artifact_id)
    table["entries"][0]["path"] = "elsewhere.raw"  # still folds to the recorded hash, but it is not this image's entry
    integrity_table_path(case_dir, "H", artifact.artifact_id).write_text(json.dumps(table), encoding="utf-8")
    hashed.clear()

    verified = verify_image_integrity(artifact, case_dir, "H")

    assert verified.files == frozenset({image})
    assert hashed == ["disk.raw"]


def test_the_age_is_judged_when_each_file_is_used_not_when_the_verification_began(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "disk.raw"
    _write(file, LARGE)
    verified = _verified(file, at=datetime.now(UTC) - timedelta(hours=23, minutes=59, seconds=59))
    table = integrity.IntegrityTable("0" * 64, [integrity.TreeEntry("disk.raw", "file", "0" * 64, LARGE, verified)], fold="file")
    lookup = table.reuse()
    assert lookup("disk.raw", file) is not None

    class _Later(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:  # noqa: ARG003 -- the signature of ``datetime.now``
            return datetime.now(UTC) + timedelta(seconds=5)

    monkeypatch.setattr(integrity, "datetime", _Later)

    assert lookup("disk.raw", file) is None
