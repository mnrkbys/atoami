# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A ``disk_image``'s registered hash covers every file its reader opens (ADR-0248)."""

from __future__ import annotations

import hashlib
import importlib
import re
import struct
import sys
import threading
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from atoami.cli import main
from atoami.core.case import (
    ArtifactEntry,
    measure_image,
    sha256_for_artifact,
    verify_artifact_integrity,
    verify_image_integrity,
)
from atoami.core.image_files import (
    ImageOpenError,
    UnverifiedImageFileError,
    absolute,
    entry_key,
    file_from_key,
    image_file_set,
    opened_files,
    recording_opens,
)
from atoami.core.integrity import integrity_table_path, load_integrity_table
from atoami.extract.image_source import open_image
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from pathlib import Path

MIB = 1 << 20


def _blob(seed: int, size: int = MIB) -> bytes:
    return hashlib.sha256(bytes([seed])).digest() * (size // 32)


def _split_raw(directory: Path) -> Path:
    for number in (1, 2):
        (directory / f"split.00{number}").write_bytes(_blob(number))
    return directory / "split.001"


def _flat_vmdk(directory: Path) -> Path:
    descriptor = (
        '# Disk DescriptorFile\nversion=1\nCID=11111111\nparentCID=ffffffff\ncreateType="twoGbMaxExtentFlat"\n\n'
        '# Extent description\nRW 2048 FLAT "flat-f001.vmdk" 0\nRW 2048 FLAT "flat-f002.vmdk" 0\n\n'
        '# The Disk Data Base\n#DDB\nddb.virtualHWVersion = "4"\nddb.geometry.cylinders = "1"\n'
        'ddb.geometry.heads = "16"\nddb.geometry.sectors = "63"\nddb.adapterType = "ide"\n'
    )
    (directory / "flat.vmdk").write_text(descriptor)
    for number in (1, 2):
        (directory / f"flat-f00{number}.vmdk").write_bytes(_blob(10 + number))
    return directory / "flat.vmdk"


def _qcow2_with_backing(directory: Path, backing: str) -> Path:
    name = backing.encode()
    header = struct.pack(">4sIQIIQIIQQIIQ", b"QFI\xfb", 2, 104, len(name), 9, MIB, 0, 1, 512, 1024, 1, 0, 0)
    content = bytearray(2048)
    content[: len(header)] = header
    content[104 : 104 + len(name)] = name
    child = directory / "child.qcow2"
    child.write_bytes(bytes(content))
    return child


def _symlink(link: Path, target: Path, *, directory: bool = False) -> None:
    """Make a link, or skip the test where links are not permitted (Windows without the privilege)."""
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not permitted here")


def _entry(path: Path, sha256: str) -> ArtifactEntry:
    return ArtifactEntry(artifact_id="disk_image-001", type=ArtifactType.DISK_IMAGE, path=path, sha256=sha256, registered_at=datetime.now(UTC))


def _flip(path: Path, offset: int = 500) -> None:
    content = bytearray(path.read_bytes())
    content[offset] ^= 0xFF
    path.write_bytes(bytes(content))


def _registered(image: Path) -> ArtifactEntry:
    return _entry(image, sha256_for_artifact(image, ArtifactType.DISK_IMAGE))


def test_a_single_file_image_keeps_its_own_sha256(tmp_path: Path) -> None:
    image = tmp_path / "disk.raw"
    image.write_bytes(_blob(1))

    assert sha256_for_artifact(image, ArtifactType.DISK_IMAGE) == hashlib.sha256(image.read_bytes()).hexdigest()
    assert image_file_set(image) == [image]


def test_the_file_set_of_a_split_raw_image_is_every_segment(tmp_path: Path) -> None:
    image = _split_raw(tmp_path)

    assert image_file_set(image) == [tmp_path / "split.001", tmp_path / "split.002"]


def test_the_file_set_of_a_vmdk_is_its_descriptor_and_extents(tmp_path: Path) -> None:
    image = _flat_vmdk(tmp_path)

    assert image_file_set(image) == [tmp_path / "flat-f001.vmdk", tmp_path / "flat-f002.vmdk", tmp_path / "flat.vmdk"]


def test_the_file_set_of_a_qcow2_includes_its_backing_file(tmp_path: Path) -> None:
    (tmp_path / "base.raw").write_bytes(_blob(3))
    image = _qcow2_with_backing(tmp_path, "base.raw")

    assert image_file_set(image) == [tmp_path / "base.raw", tmp_path / "child.qcow2"]


def test_a_file_outside_the_image_directory_is_named_by_its_absolute_path(tmp_path: Path) -> None:
    image_dir = tmp_path / "images"
    other_dir = tmp_path / "parents"
    image_dir.mkdir()
    other_dir.mkdir()
    image = image_dir / "child.raw"
    parent = other_dir / "parent.raw"
    image.write_bytes(_blob(1))
    parent.write_bytes(_blob(2))

    measured = measure_image(image, [image, parent])

    assert {entry.path for entry in measured.entries} == {"child.raw", parent.as_posix()}
    assert file_from_key(parent.as_posix(), image) == parent
    assert file_from_key("child.raw", image) == image
    assert entry_key(image, image) == "child.raw"
    assert entry_key(parent, image) == parent.as_posix()


@pytest.mark.parametrize("make", [_split_raw, _flat_vmdk], ids=["split-raw", "vmdk-extents"])
def test_a_changed_later_file_is_a_hash_mismatch_that_names_it(tmp_path: Path, make) -> None:  # noqa: ANN001 -- the two image builders
    image = make(tmp_path)
    artifact = _registered(image)
    case_dir = tmp_path / "case"
    verify_artifact_integrity(artifact, case_dir, "H")  # a first, passing verification writes the table
    later = sorted(image_file_set(image))[1]
    _flip(later)

    with pytest.raises(ValueError, match=rf"E_INPUT_HASH_MISMATCH: sha256 mismatch for {re.escape(str(later))}"):
        verify_artifact_integrity(artifact, case_dir, "H")


def test_a_changed_later_file_is_a_mismatch_without_a_table_too(tmp_path: Path) -> None:
    image = _split_raw(tmp_path)
    artifact = _registered(image)
    _flip(tmp_path / "split.002")

    with pytest.raises(ValueError, match="E_INPUT_HASH_MISMATCH"):
        verify_artifact_integrity(artifact, tmp_path / "case", "H")


def test_verification_writes_a_table_that_folds_to_the_recorded_hash(tmp_path: Path) -> None:
    image = _split_raw(tmp_path)
    artifact = _registered(image)
    case_dir = tmp_path / "case"

    verify_artifact_integrity(artifact, case_dir, "H")

    table = load_integrity_table(case_dir, "H", artifact.artifact_id)
    assert table is not None
    assert table.fold == "image"
    assert table.adds_up()
    assert sorted(table.files) == ["split.001", "split.002"]


def test_a_single_file_image_gets_no_table(tmp_path: Path) -> None:
    image = tmp_path / "disk.raw"
    image.write_bytes(_blob(1))
    artifact = _registered(image)
    case_dir = tmp_path / "case"

    verify_artifact_integrity(artifact, case_dir, "H")

    assert not integrity_table_path(case_dir, "H", artifact.artifact_id).exists()


def test_a_changed_single_file_image_is_a_mismatch(tmp_path: Path) -> None:
    image = tmp_path / "disk.raw"
    image.write_bytes(_blob(1))
    artifact = _registered(image)
    _flip(image)

    with pytest.raises(ValueError, match="E_INPUT_HASH_MISMATCH"):
        verify_artifact_integrity(artifact, tmp_path / "case", "H")


def test_a_missing_segment_is_not_found(tmp_path: Path) -> None:
    image = _split_raw(tmp_path)
    artifact = _registered(image)
    case_dir = tmp_path / "case"
    verify_artifact_integrity(artifact, case_dir, "H")
    (tmp_path / "split.002").unlink()

    with pytest.raises(FileNotFoundError, match=r"E_INPUT_NOT_FOUND.*split\.002"):
        verify_artifact_integrity(artifact, case_dir, "H")


def test_a_segment_added_after_verification_is_refused_when_the_reader_opens_it(tmp_path: Path) -> None:
    image = _split_raw(tmp_path)
    artifact = _registered(image)
    case_dir = tmp_path / "case"
    verified = verify_image_integrity(artifact, case_dir, "H")
    (tmp_path / "split.003").write_bytes(_blob(3))

    # The table still adds up, so the verification passes; the reader's own opened set is what catches the new file.
    verified_again = verify_image_integrity(artifact, case_dir, "H")
    assert verified_again.files == verified.files
    with pytest.raises(UnverifiedImageFileError, match=r"E_INPUT_HASH_MISMATCH: .*split\.003"):
        open_image(image, covered=verified_again.files)


def test_the_reader_may_open_exactly_the_verified_files(tmp_path: Path) -> None:
    image = _split_raw(tmp_path)
    verified = verify_image_integrity(_registered(image), tmp_path / "case", "H")

    with open_image(image, covered=verified.files):
        pass


def test_an_image_registered_by_its_first_path_alone_no_longer_verifies(tmp_path: Path) -> None:
    image = _split_raw(tmp_path)
    old_value = hashlib.sha256(image.read_bytes()).hexdigest()

    with pytest.raises(ValueError, match=r"E_INPUT_HASH_MISMATCH.*must be registered again"):
        verify_artifact_integrity(_entry(image, old_value), tmp_path / "case", "H")


def test_a_missing_image_is_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
        verify_artifact_integrity(_entry(tmp_path / "gone.raw", "0" * 64), tmp_path / "case", "H")


def test_an_image_the_reader_cannot_open_is_refused(tmp_path: Path) -> None:
    broken = tmp_path / "broken.vmdk"
    broken.write_bytes(b"KDMV" + b"\x00" * 600)

    with pytest.raises(ImageOpenError, match="E_IMAGE_OPEN_FAILED"):
        sha256_for_artifact(broken, ArtifactType.DISK_IMAGE)


def test_only_the_recording_thread_is_recorded(tmp_path: Path) -> None:
    mine = tmp_path / "mine.bin"
    other = tmp_path / "other.bin"
    mine.write_bytes(b"1")
    other.write_bytes(b"2")
    ready = threading.Event()
    done = threading.Event()

    def open_elsewhere() -> None:
        ready.wait()
        other.read_bytes()
        done.set()

    thread = threading.Thread(target=open_elsewhere)
    thread.start()
    with recording_opens() as recorded:
        mine.read_bytes()
        ready.set()
        done.wait()
    thread.join()

    assert [path for path in recorded if path.endswith(".bin")] == [str(mine)]


def test_a_file_opened_for_writing_is_not_an_image_file(tmp_path: Path) -> None:
    written = tmp_path / "written.bin"

    with recording_opens() as recorded:
        written.write_bytes(b"x")

    assert str(written) not in recorded


def test_files_read_by_an_import_are_not_image_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    image = tmp_path / "disk.raw"
    image.write_bytes(_blob(1))
    package = tmp_path / "modules"
    package.mkdir()
    (package / "freshly_imported.py").write_text("VALUE = 1\n")
    monkeypatch.syspath_prepend(str(package))
    importlib.invalidate_caches()

    with recording_opens() as recorded:
        image.read_bytes()
        importlib.import_module("freshly_imported")

    assert opened_files(recorded, image_path=image) == [image]


def test_a_file_stored_under_the_interpreters_prefix_is_still_an_image_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Where a file is stored is not evidence of who opened it: an image kept beside the interpreter keeps all of its members."""
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    monkeypatch.setattr(sys, "prefix", str(prefix))
    _split_raw(prefix)

    assert image_file_set(prefix / "split.001") == [prefix / "split.001", prefix / "split.002"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows folds a '..' before it resolves a link; the link-before-'..' meaning is POSIX")
def test_a_dotdot_after_a_link_names_the_file_the_system_opens(tmp_path: Path) -> None:
    (tmp_path / "real" / "deeper").mkdir(parents=True)
    _symlink(tmp_path / "link", tmp_path / "real" / "deeper", directory=True)
    (tmp_path / "real" / "target.bin").write_bytes(b"through the link")
    (tmp_path / "target.bin").write_bytes(b"lexically shortened")
    image = tmp_path / "disk.raw"
    image.write_bytes(_blob(1))
    opened_by_the_system = tmp_path / "link" / ".." / "target.bin"

    assert opened_by_the_system.read_bytes() == b"through the link"
    assert absolute(opened_by_the_system).read_bytes() == b"through the link"
    assert entry_key(opened_by_the_system, image) == opened_by_the_system.as_posix()
    assert file_from_key(entry_key(opened_by_the_system, image), image).read_bytes() == b"through the link"


def test_a_verified_segment_that_the_reader_no_longer_opens_is_refused(tmp_path: Path) -> None:
    image = _split_raw(tmp_path)
    verified = verify_image_integrity(_registered(image), tmp_path / "case", "H")
    (tmp_path / "split.002").unlink()

    with pytest.raises(UnverifiedImageFileError, match=r"verified but not opened: .*split\.002"):
        open_image(image, covered=verified.files)


def _case_with(tmp_path: Path, image: Path) -> tuple[Path, Path]:
    cases_dir = tmp_path / "cases"
    assert main(["create-case", "--case-id", "C1", "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", "C1", "--cases-dir", str(cases_dir), "--host-id", "H", "--os", "windows"]) == 0
    command = ["--case-id", "C1", "--cases-dir", str(cases_dir), "--host-id", "H"]
    assert main(["add-artifact", *command, "--type", "disk_image", "--path", str(image), "--artifact-id", "disk_image-001"]) == 0
    return cases_dir, cases_dir / "C1"


def test_add_artifact_keeps_the_members_so_a_missing_one_is_named_before_any_verification(tmp_path: Path) -> None:
    (tmp_path / "evidence").mkdir()
    image = _flat_vmdk(tmp_path / "evidence")
    _cases_dir, case_dir = _case_with(tmp_path, image)
    table = load_integrity_table(case_dir, "H", "disk_image-001")
    assert table is not None
    assert table.fold == "image"
    assert sorted(table.files) == ["flat-f001.vmdk", "flat-f002.vmdk", "flat.vmdk"]
    (tmp_path / "evidence" / "flat-f002.vmdk").unlink()
    from atoami.core.case import load_case_manifest  # noqa: PLC0415 -- only this test reads the manifest back

    artifact = load_case_manifest(case_dir / "case.yaml").hosts[0].artifacts[0]

    with pytest.raises(FileNotFoundError, match=r"E_INPUT_NOT_FOUND.*flat-f002\.vmdk"):
        verify_artifact_integrity(artifact, case_dir, "H")


def test_a_failed_verification_keeps_the_table_that_names_the_changed_file(tmp_path: Path) -> None:
    image = _split_raw(tmp_path)
    artifact = _registered(image)
    case_dir = tmp_path / "case"
    verify_artifact_integrity(artifact, case_dir, "H")
    _flip(tmp_path / "split.002")

    for _ in range(2):
        with pytest.raises(ValueError, match=r"sha256 mismatch for .*split\.002"):
            verify_artifact_integrity(artifact, case_dir, "H")
    assert load_integrity_table(case_dir, "H", artifact.artifact_id) is not None


def test_replace_artifact_refuses_a_new_image_whose_member_would_be_deleted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    old = tmp_path / "evidence" / "old"
    old.mkdir(parents=True)
    old_image = old / "disk.raw"
    old_image.write_bytes(_blob(1))
    cases_dir, case_dir = _case_with(tmp_path, old_image)
    kept = case_dir / "H" / "disk_image-001"
    kept.mkdir(parents=True, exist_ok=True)
    (kept / "base.raw").write_bytes(_blob(2))
    new = tmp_path / "evidence" / "new"
    new.mkdir()
    _symlink(new / "base.raw", kept / "base.raw")
    new_image = _qcow2_with_backing(new, "base.raw")

    for flags in (["--dry-run"], ["--confirm"]):
        command = ["replace-artifact", "--case-id", "C1", "--cases-dir", str(cases_dir), "--host-id", "H", "--artifact-id", "disk_image-001"]
        capsys.readouterr()
        assert main([*command, "--path", str(new_image), *flags]) == 1
        assert "overlaps" in capsys.readouterr().err
    assert (kept / "base.raw").is_file()


def test_a_preview_leaves_no_table_behind(tmp_path: Path) -> None:
    image = _split_raw(tmp_path)
    artifact = _registered(image)
    case_dir = tmp_path / "case"

    verify_image_integrity(artifact, case_dir, "H", record=False)

    assert not integrity_table_path(case_dir, "H", artifact.artifact_id).exists()


def test_one_file_opened_under_two_names_is_one_member(tmp_path: Path) -> None:
    """A registered symlink and the name the reader resolves it to are the same file: the digest is that of the files, not of the names."""
    _split_raw(tmp_path)
    link = tmp_path / "linked.001"
    _symlink(link, tmp_path / "split.001")

    members = image_file_set(link)
    measured = measure_image(link)

    assert len(members) == len({path.resolve() for path in members}) == 2
    assert link in members
    assert [entry.path for entry in measured.entries] == ["linked.001", "split.002"]
    verified = verify_image_integrity(_entry(link, measured.sha256), tmp_path / "case", "H")
    with open_image(link, covered=verified.files):
        pass


def test_extract_dry_run_through_the_cli_does_not_rewrite_the_table(tmp_path: Path) -> None:
    (tmp_path / "evidence").mkdir()
    image = _split_raw(tmp_path / "evidence")
    cases_dir, case_dir = _case_with(tmp_path, image)
    table = integrity_table_path(case_dir, "H", "disk_image-001")
    before = table.stat().st_mtime_ns

    main(["extract", "--case-id", "C1", "--cases-dir", str(cases_dir), "--host-id", "H", "--artifact-id", "disk_image-001", "--dry-run"])

    assert table.stat().st_mtime_ns == before


def test_two_hard_links_to_one_file_are_two_members(tmp_path: Path) -> None:
    """A reader that concatenates both names reads both: removing one name must not pass as the image it was."""
    (tmp_path / "split.001").write_bytes(_blob(1))
    try:
        (tmp_path / "split.002").hardlink_to(tmp_path / "split.001")
    except (OSError, NotImplementedError):
        pytest.skip("hard links are not permitted here")
    image = tmp_path / "split.001"
    artifact = _registered(image)
    case_dir = tmp_path / "case"

    assert [entry.path for entry in measure_image(image).entries] == ["split.001", "split.002"]
    verified = verify_image_integrity(artifact, case_dir, "H")
    with open_image(image, covered=verified.files) as opened:
        assert opened._container.size == 2 * MIB  # noqa: SLF001 -- the size the reader presents is what the test is about
        segments = list(opened._container._fhs)  # noqa: SLF001 -- Windows cannot remove a file while a handle to it is open
    assert all(segment.closed for segment in segments)
    (tmp_path / "split.002").unlink()

    with pytest.raises(FileNotFoundError, match=r"E_INPUT_NOT_FOUND.*split\.002"):
        verify_artifact_integrity(artifact, case_dir, "H")


def test_a_segment_that_is_a_symlink_to_another_segment_is_still_a_member(tmp_path: Path) -> None:
    (tmp_path / "split.001").write_bytes(_blob(1))
    _symlink(tmp_path / "split.002", tmp_path / "split.001")
    image = tmp_path / "split.001"
    artifact = _registered(image)
    case_dir = tmp_path / "case"

    assert [entry.path for entry in measure_image(image).entries] == ["split.001", "split.002"]
    verified = verify_image_integrity(artifact, case_dir, "H")
    with open_image(image, covered=verified.files) as opened:
        assert opened._container.size == 2 * MIB  # noqa: SLF001 -- the size the reader presents is what the test is about
    (tmp_path / "split.002").unlink()

    with pytest.raises(FileNotFoundError, match=r"E_INPUT_NOT_FOUND.*split\.002"):
        verify_artifact_integrity(artifact, case_dir, "H")


def test_a_registered_link_and_a_segment_link_to_one_file_is_refused_as_ambiguous(tmp_path: Path) -> None:
    (tmp_path / "split.001").write_bytes(_blob(1))
    _symlink(tmp_path / "split.002", tmp_path / "split.001")
    link = tmp_path / "linked.001"
    _symlink(link, tmp_path / "split.001")

    with pytest.raises(ImageOpenError, match="E_IMAGE_OPEN_FAILED.*register the image by its real path"):
        image_file_set(link)
