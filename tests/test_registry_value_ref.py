# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The registry value reader of ``input_ref`` (docs/design/14-quality-and-ops.md 14.71: REF-004, REF-012).

Hives are built by ``tests.synthetic_hive`` and read back through yarp, as the reader does.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

import pytest

from atoami.mcp.registry_value_ref import RegistryValueRefError, read_registry_value
from tests.synthetic_hive import REG_BINARY, Key, build_hive, build_transaction_log

if TYPE_CHECKING:
    from pathlib import Path

REG_SZ = 1
REG_MULTI_SZ = 7
ROOT = "S-1-5-21-1-2-3-1001_Classes"


def _sz(text: str) -> bytes:
    return text.encode("utf-16-le") + b"\x00\x00"


def _write(tmp_path: Path, root: Key, *, name: str = "SOFTWARE", dirty: bool = False) -> Path:
    hive = tmp_path / name
    hive.write_bytes(build_hive(root, dirty=dirty))
    return hive


def _read(hive: Path, key_path: str, value_name: str, logs: dict[str, Path] | None = None) -> bytes:
    return read_registry_value(hive, logs or {}, key_path, value_name)


def _failure(hive: Path, key_path: str, value_name: str, logs: dict[str, Path] | None = None) -> RegistryValueRefError:
    with pytest.raises(RegistryValueRefError) as excinfo:
        _read(hive, key_path, value_name, logs)
    return excinfo.value


def test_the_stored_bytes_of_each_value_type_are_returned_not_a_decoded_string(tmp_path: Path) -> None:
    """REF-004: ``REG_SZ`` (UTF-16, terminator included), ``REG_BINARY`` and ``REG_MULTI_SZ`` come back as the cell holds them."""
    multi = _sz("one") + _sz("two") + b"\x00\x00"
    root = Key(ROOT)
    root.add("Software").add("Vendor").values.update(
        {"Text": (REG_SZ, _sz("hello")), "Blob": (REG_BINARY, bytes(range(40))), "Multi": (REG_MULTI_SZ, multi), "Tiny": (REG_BINARY, b"\x01\x02")}
    )
    hive = _write(tmp_path, root)

    assert _read(hive, f"{ROOT}\\Software\\Vendor", "Text") == _sz("hello")
    assert _read(hive, f"{ROOT}\\Software\\Vendor", "Blob") == bytes(range(40))
    assert _read(hive, f"{ROOT}\\Software\\Vendor", "Multi") == multi
    assert _read(hive, f"{ROOT}\\Software\\Vendor", "Tiny") == b"\x01\x02"


def test_rkr_006_a_key_path_with_or_without_the_root_name_reaches_the_same_key(tmp_path: Path) -> None:
    """RKR-006: RECmd's order -- the ends trimmed, the path from the root's name, then below the root -- compared as Windows does."""
    root = Key(ROOT, values={"RootValue": (REG_BINARY, b"at the root")})
    root.add("Software").add("Vendor").values["V"] = (REG_BINARY, b"data")
    hive = _write(tmp_path, root)

    for key_path in (
        f"{ROOT}\\Software\\Vendor",
        "Software\\Vendor",
        f"{ROOT.lower()}\\SOFTWARE\\vendor",
        "\\\\Software\\Vendor\\/",
        f"/{ROOT}\\Software\\Vendor\\\\",
    ):
        assert _read(hive, key_path, "v") == b"data", key_path
    assert _read(hive, ROOT, "rootvalue") == b"at the root"
    # ROOT is no name of a root called S-1-5-...: as a path it is a missing subkey.
    assert _failure(hive, "ROOT\\Software\\Vendor", "V").reason == "not_found"
    # A slash inside is part of a name, not a separator.
    assert _failure(hive, "Software/Vendor", "V").reason == "not_found"


@pytest.mark.parametrize(("key_path", "expected"), [("ROOT", b"root"), ("root", b"root"), ("\\ROOT", None), ("/ROOT/", None)])
def test_rkr_006_root_alone_is_the_root_only_as_given_and_only_without_a_root_subkey(tmp_path: Path, key_path: str, expected: bytes | None) -> None:
    """RKR-006: RECmd's ``ROOT`` alias, compared with the argument before trimming."""
    hive = _write(tmp_path, Key(ROOT, values={"V": (REG_BINARY, b"root")}))
    if expected is None:
        assert _failure(hive, key_path, "V").reason == "not_found"
    else:
        assert _read(hive, key_path, "V") == expected


@pytest.mark.parametrize("key_path", ["ROOT", "root", "\\ROOT", "/ROOT/"])
def test_rkr_006_a_real_root_subkey_wins_over_the_alias(tmp_path: Path, key_path: str) -> None:
    root = Key(ROOT, values={"V": (REG_BINARY, b"root")})
    root.add("ROOT").values["V"] = (REG_BINARY, b"subkey")
    hive = _write(tmp_path, root)

    assert _read(hive, key_path, "V") == b"subkey"


def test_rkr_006_a_subkey_named_as_the_root_is_reached_only_when_the_root_reading_finds_nothing(tmp_path: Path) -> None:
    """RKR-006: ``N\\X`` is ``X`` below the root when that exists, and ``X`` below the subkey ``N`` only otherwise."""
    root = Key("HiveAnchor")
    root.add("Both").values["V"] = (REG_BINARY, b"below the root")
    anchor = root.add("HiveAnchor")
    anchor.add("Both").values["V"] = (REG_BINARY, b"below the subkey")
    anchor.add("Nested").values["V"] = (REG_BINARY, b"nested")
    hive = _write(tmp_path, root)

    assert _read(hive, "HiveAnchor\\Both", "V") == b"below the root"
    assert _read(hive, "HiveAnchor\\Nested", "V") == b"nested"
    assert _read(hive, "HiveAnchor\\HiveAnchor\\Both", "V") == b"below the subkey"


def test_rkr_007_a_missing_key_names_the_hives_root(tmp_path: Path) -> None:
    root = Key(ROOT)
    root.add("Software").values["V"] = (REG_BINARY, b"x")
    hive = _write(tmp_path, root)

    for key_path in ("Software\\Missing", "ROOT\\Software"):
        failure = _failure(hive, key_path, "V")
        assert failure.reason == "not_found"
        assert f"its root key is named {ROOT!r}" in str(failure), key_path


def test_a_lookup_that_breaks_under_a_corrupt_cell_is_unreadable(tmp_path: Path) -> None:
    """A path that walks a broken subkey list is ``unreadable``, with or without the root's name."""
    root = Key(ROOT)
    root.add("Software").add("Vendor").values["V"] = (REG_BINARY, b"x")
    data = bytearray(build_hive(root))
    # The root's subkey list, pointed past the hive bin.
    struct.pack_into("<I", data, 4096 + 32 + 4 + 28, 0x00FFFF00)
    hive = tmp_path / "SOFTWARE"
    hive.write_bytes(bytes(data))

    assert _failure(hive, "Software\\Vendor", "V").reason == "unreadable"
    assert _failure(hive, f"{ROOT}\\Software\\Vendor", "V").reason == "unreadable"


def test_the_unnamed_default_value_and_a_value_named_default_are_two_values(tmp_path: Path) -> None:
    """REF-004: an empty ``value_name`` is the unnamed default value, and ``(default)`` is a value literally so named."""
    root = Key(ROOT)
    root.add("K").values.update({"": (REG_BINARY, b"unnamed"), "(default)": (REG_BINARY, b"literal")})
    hive = _write(tmp_path, root)

    assert _read(hive, f"{ROOT}\\K", "") == b"unnamed"
    assert _read(hive, f"{ROOT}\\K", "(default)") == b"literal"


def test_a_key_with_only_a_value_named_default_has_no_unnamed_default_value(tmp_path: Path) -> None:
    root = Key(ROOT)
    root.add("K").values["(default)"] = (REG_BINARY, b"literal")
    hive = _write(tmp_path, root)

    assert _failure(hive, f"{ROOT}\\K", "").reason == "not_found"


def test_names_that_python_would_upper_case_alike_stay_apart(tmp_path: Path) -> None:
    """REF-004: ``ß`` and ``SS`` are different keys and different values (Windows' table keeps ``ß``; Python's ``upper()`` turns it into ``SS``)."""
    root = Key(ROOT)
    root.add("Straße").values.update({"Maß": (REG_BINARY, b"sharp"), "MASS": (REG_BINARY, b"double")})
    root.add("STRASSE").values.update({"Maß": (REG_BINARY, b"other-key-sharp"), "MASS": (REG_BINARY, b"other-key-double")})
    hive = _write(tmp_path, root)

    assert _read(hive, f"{ROOT}\\Straße", "Maß") == b"sharp"
    assert _read(hive, f"{ROOT}\\Straße", "MASS") == b"double"
    assert _read(hive, f"{ROOT}\\STRASSE", "Maß") == b"other-key-sharp"
    assert _read(hive, f"{ROOT}\\strasse", "mass") == b"other-key-double"


def test_a_key_or_a_value_that_is_not_there_is_not_found(tmp_path: Path) -> None:
    root = Key(ROOT)
    root.add("K").add("Sub").values["V"] = (REG_BINARY, b"x")
    hive = _write(tmp_path, root)

    for key_path, value_name in (
        (f"{ROOT}\\Missing", "V"),
        (f"{ROOT}\\K\\Sub\\Deeper", "V"),
        (f"{ROOT}\\K\\Sub", "Nope"),
        (f"{ROOT}\\K\\\\Sub", "V"),
        ("", "V"),
    ):
        assert _failure(hive, key_path, value_name).reason == "not_found", (key_path, value_name)


def _free_value(hive: bytes, name: bytes) -> bytes:
    """Make the last value of the root key a free cell that the key no longer lists: what a deleted value leaves in a hive."""
    data = bytearray(hive)
    cell = data.index(name) - 24  # the size field, before ``vk`` and the 18 bytes of its header
    (size,) = struct.unpack_from("<i", data, cell)
    assert size < 0
    struct.pack_into("<i", data, cell, -size)
    values_count = 4096 + 32 + 4 + 36  # the first cell is the root's ``nk``; its value count follows 36 bytes of header
    (count,) = struct.unpack_from("<I", data, values_count)
    struct.pack_into("<I", data, values_count, count - 1)
    return bytes(data)


def test_a_value_that_exists_only_as_a_recovered_record_is_not_found(tmp_path: Path) -> None:
    """REF-004: only the allocated value is looked up, so a deleted one that the cell still holds is ``not_found``."""
    root = Key(ROOT, values={"kept": (REG_BINARY, b"live data"), "gone": (REG_BINARY, b"deleted data")})
    hive = tmp_path / "SOFTWARE"
    hive.write_bytes(_free_value(build_hive(root), b"gone"))

    assert _read(hive, ROOT, "kept") == b"live data"
    assert _failure(hive, ROOT, "gone").reason == "not_found"


def test_the_logs_of_a_dirty_hive_are_applied_and_a_dirty_hive_without_them_is_unreadable(tmp_path: Path) -> None:
    """REF-004: a dirty hive is read with its logs (the value the log carries), and without logs it is not read at all."""
    older = Key(ROOT, values={"V": (REG_BINARY, b"before....")})
    newer = Key(ROOT, values={"V": (REG_BINARY, b"after.....")})
    hive = _write(tmp_path, older, dirty=True)
    log = tmp_path / "SOFTWARE.LOG1"
    log.write_bytes(build_transaction_log(build_hive(newer)))

    assert _read(hive, ROOT, "V", {"SOFTWARE.LOG1": log}) == b"after....."
    failure = _failure(hive, ROOT, "V")
    assert failure.reason == "unreadable"
    assert "no transaction log" in str(failure)


def test_a_clean_hive_is_read_as_it_is_whatever_lies_beside_it(tmp_path: Path) -> None:
    root = Key(ROOT, values={"V": (REG_BINARY, b"clean data")})
    hive = _write(tmp_path, root)
    stray = tmp_path / "SOFTWARE.LOG1"
    stray.write_bytes(b"not a log at all")

    assert _read(hive, ROOT, "V", {"SOFTWARE.LOG1": stray}) == b"clean data"


@pytest.mark.parametrize("content", [b"", b"not a hive", b"regf" + b"\x00" * 100], ids=["empty", "text", "truncated"])
def test_a_hive_yarp_cannot_open_is_unreadable(tmp_path: Path, content: bytes) -> None:
    hive = tmp_path / "SOFTWARE"
    hive.write_bytes(content)

    assert _failure(hive, ROOT, "V").reason == "unreadable"


def test_a_cell_that_cannot_be_read_on_the_way_is_unreadable(tmp_path: Path) -> None:
    """REF-004: a hive that opens but breaks under the lookup is ``unreadable``, not ``not_found``."""
    root = Key(ROOT)
    root.add("K").values["V"] = (REG_BINARY, bytes(40))
    data = bytearray(build_hive(root))
    # Point the first subkey list at a cell offset past the end of the hive bin.
    nk_children_list = 4096 + 32 + 4 + 28
    struct.pack_into("<I", data, nk_children_list, 0x00FFFF00)
    hive = tmp_path / "SOFTWARE"
    hive.write_bytes(bytes(data))

    assert _failure(hive, f"{ROOT}\\K", "V").reason == "unreadable"


@pytest.mark.parametrize("declared", [200, 10_000], ids=["past-the-cell", "far-past-the-cell"])
def test_a_value_whose_cell_holds_less_than_it_declares_is_unreadable_not_a_short_read(tmp_path: Path, declared: int) -> None:
    """REF-004 (review): yarp slices a cell to the declared size without complaint, so the length is checked against what was read."""
    root = Key(ROOT)
    root.add("K").values["V"] = (REG_BINARY, bytes(40))
    data = bytearray(build_hive(root))
    cell = data.index(b"vk") - 4  # the size field of the only ``vk`` cell (the value is the one with data in a cell of its own)
    struct.pack_into("<I", data, cell + 4 + 4, declared)  # the declared length, after ``vk`` and the name length
    hive = tmp_path / "SOFTWARE"
    hive.write_bytes(bytes(data))

    failure = _failure(hive, f"{ROOT}\\K", "V")

    assert failure.reason == "unreadable"
