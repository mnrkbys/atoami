# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""ShellBagRunner: shellbag_access read from the ``BagMRU`` trees of registry hives (SHB-001 to SHB-006).

The hives of ``tests/fixtures/shellbags/`` come from regipy's test data (MIT; see the README there). Trees the
fixtures do not hold are written by ``tests/synthetic_hive.py``, and the shell items in them are either the bytes
of a fixture item (so libfwsi reads what Windows wrote) or built here from the layout the item decoder is
documented to read.
"""

from __future__ import annotations

import hashlib
import json
import lzma
import sqlite3
import struct
import uuid
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from dissect.target.helpers.shell_folder_ids import DESCRIPTIONS

from atoami.config import load_runtime_config
from atoami.core.case import canonicalize_case_request
from atoami.core.failure import classify_runner_failure
from atoami.core.resolver import resolve_case_tasks
from atoami.runners.base import RunContext
from atoami.runners.catalog import RUNNER_DISPATCH_TABLE, runner_accepted_artifact_types
from atoami.runners.registry import shellbags
from atoami.runners.registry.clsid_names import is_folder_name
from atoami.runners.registry.shell_folder_names import generate
from atoami.runners.registry.shellbags import (
    GROUP_KNOWN_FOLDERS,
    GROUP_SHELL_FOLDERS,
    MANUAL_PATH,
    NAMES_PATH,
    SOURCE_DISSECT,
    SOURCE_REFERENCE,
    SOURCE_SOFTWARE,
    SOURCE_USER_CLASSES,
    ShellBagRunner,
    _merged_names,
    decode_item,
    manual_entries,
    reference_table,
    table_name,
)
from atoami.vocabulary import ArtifactType
from tests.synthetic_hive import REG_BINARY, REG_DWORD, Key, build_hive, build_transaction_log

RUNNER_NAME = "atoami.runners.registry.shellbags.ShellBagRunner"
FIXTURES = Path(__file__).parent / "fixtures" / "shellbags"
USRCLASS_BAGMRU = "Local Settings\\Software\\Microsoft\\Windows\\Shell\\BagMRU"
NTUSER_BAGMRU = "Software\\Microsoft\\Windows\\Shell\\BagMRU"

#: Items as Windows wrote them, taken from the fixture hives (and the Zip item from a reference host, with its
#: user name replaced by one of the same length).
ROOT_FOLDER = bytes.fromhex("14001f80cb859f6720028040b29b5540cc05aab60000")
VOLUME_D = bytes.fromhex(
    "55001f002f0010b7a6f519002f443a5c00000000000000000000000000000000000000000000000000000000000000000000000000"
    "741a595e96dfd3488d671733bcee28ba772cfbf52f0e164aa3813e560c68bc830000",
)
VOLUME_GUID = bytes.fromhex(
    "3a002e803accbfb42cdb4c42b0297fe99a87c641260001002600efbe11000000f07734a3acc5d301c29808c8acc5d3017a4afac7acc5d30114000000"
)
CONTROL_PANEL_CATEGORY = bytes.fromhex("0c0001008421de39050000000000")
CONTROL_PANEL_ITEM = bytes.fromhex("1e0071800000000000000000000037595a02bea68646a84436fe4bec8b6d0000")
NETWORK_LOCATION = bytes.fromhex("2d00c301855c5c77736c245c5562756e747500506c616e2039204e6574776f726b2050726f76696465720048000000")
ZIP_FOLDER = bytes.fromhex(
    "8c001f5ef97f0000000000000000000000000000000000000000000000000000100000004e002f0041000000000000000000"
    "0d010000000040dcb5130000000000000000000000000000000000000000ffff0000140000000000000073006f006d006500"
    "6f006e00650040006500780061006d0070006c0065002e00740065007300740000000000000000000000",
)
THIS_PC = "20d04fe0-3aea-1069-a2d8-08002b30309d"

#: The registry types the synthetic hives carry for the GUID naming (``tests/synthetic_hive.py`` holds only two).
REG_SZ = 1


def reg_sz(text: str) -> tuple[int, bytes]:
    return REG_SZ, text.encode("utf-16-le") + b"\x00\x00"


def root_folder(guid: str) -> bytes:
    return struct.pack("<HBB", 20, 0x1F, 0x50) + uuid.UUID(guid).bytes_le + b"\x00\x00"


def _fat(moment: datetime | None) -> tuple[int, int]:
    if moment is None:
        return 0, 0
    return ((moment.year - 1980) << 9) | (moment.month << 5) | moment.day, (moment.hour << 11) | (moment.minute << 5) | (moment.second // 2)


def file_entry(
    short_name: str,
    long_name: str | None = None,
    *,
    size: int = 0,
    attributes: int = 0x10,
    modified: datetime | None = None,
    created: datetime | None = None,
    accessed: datetime | None = None,
    reference: int = 0,
) -> bytes:
    """A ``file_entry`` item; with a long name it carries a version 9 ``0xBEEF0004`` block laid out as Windows 10 writes it."""
    primary = short_name.encode("ascii") + b"\x00"
    primary += b"\x00" * (len(primary) % 2)
    date, clock = _fat(modified)
    head = struct.pack("<HBBIHHH", 0, 0x31, 0, size, date, clock, attributes) + primary
    if long_name is None:
        return struct.pack("<H", len(head)) + head[2:] + b"\x00\x00"
    extension_offset = len(head)
    body = (
        struct.pack("<HI", 9, 0xBEEF0004)
        + struct.pack("<HHHH", *_fat(created), *_fat(accessed))
        + struct.pack("<HHQ14sI", 0x2E, 0, reference, bytes(14), 0x00061A80)
        + long_name.encode("utf-16-le")
        + b"\x00\x00"
        + struct.pack("<H", extension_offset)
    )
    block = struct.pack("<H", len(body) + 2) + body
    item = head + block
    # The two zero bytes after the item are the end of the item list; the size field does not count them.
    return struct.pack("<H", len(item)) + item[2:] + b"\x00\x00"


def _unpack_fixtures(tmp_path: Path, names: tuple[str, ...]) -> Path:
    directory = tmp_path / "hives"
    directory.mkdir()
    for name in names:
        (directory / name).write_bytes(lzma.decompress((FIXTURES / f"{name}.xz").read_bytes()))
    return directory


def _context(tmp_path: Path, artifact_type: ArtifactType = ArtifactType.REGISTRY_DIR, *, host_values: dict[str, Any] | None = None) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="registry-001",
        artifact_type=artifact_type,
        capability="shellbag_access",
        output_dir=tmp_path / "out",
        host_values=host_values or {},
    )


_TIME_KINDS = ("timestamp", "subkey_last_write", "created", "modified", "accessed")


def _run(tmp_path: Path, artifact: Path, host_values: dict[str, Any] | None = None) -> tuple[RunContext, list[dict[str, object]]]:
    """Run the Runner and read back one dict per BagMRU value (a parent), its child times folded in as columns.

    A time the row does not have is None, as it was when the times were columns, so a row reads the same here as before the
    times became child rows (ADR-0082). ``action`` is None on every child.
    """
    context = _context(tmp_path, ArtifactType.REGISTRY_DIR if artifact.is_dir() else ArtifactType.REGISTRY_HIVE, host_values=host_values)
    db_path = ShellBagRunner().run(context=context, tool_path=None, artifact_path=artifact)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        parents = {row["id"]: dict(row) for row in conn.execute("SELECT * FROM shellbag_items ORDER BY id")}
        children = [dict(row) for row in conn.execute("SELECT * FROM records ORDER BY id")]
    rows: dict[int, dict[str, object]] = {}
    for parent_id, parent in parents.items():
        row = {key: value for key, value in parent.items() if key != "id"}
        row["details"] = json.loads(parent["details"])
        row["action"] = None
        for kind in _TIME_KINDS:
            row[kind] = None
            row[f"{kind}_unix_ms"] = None
        rows[parent_id] = row
    for child in children:
        assert child["action"] is None
        row = rows[child["shellbag_item_id"]]
        assert row[child["time_kind"]] is None, "a time is one child row"
        row[child["time_kind"]] = child["timestamp"]
        row[f"{child['time_kind']}_unix_ms"] = child["timestamp_unix_ms"]
    return context, list(rows.values())


def _digests(directory: Path) -> dict[str, str]:
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(directory.iterdir())}


def _bagmru(root_path: str = NTUSER_BAGMRU) -> tuple[Key, Key]:
    """A hive with an empty BagMRU key at ``root_path``; returns the hive root and that key."""
    root = Key("ROOT")
    key = root
    for part in root_path.split("\\"):
        key = key.add(part)
    return root, key


def _mru(*numbers: int) -> tuple[int, bytes]:
    return REG_BINARY, struct.pack(f"<{len(numbers) + 1}I", *numbers, 0xFFFFFFFF)


def _write_hive(tmp_path: Path, root: Key, name: str = "NTUSER.DAT", *, dirty: bool = False) -> Path:
    directory = tmp_path / "hive-dir"
    directory.mkdir(exist_ok=True)
    (directory / name).write_bytes(build_hive(root, dirty=dirty))
    return directory


def _by_value(rows: list[dict[str, object]]) -> dict[tuple[str, str], dict[str, object]]:
    return {(str(row["key_path"]).removeprefix(NTUSER_BAGMRU).lstrip("\\"), str(row["value_name"])): row for row in rows}


# --------------------------------------------------------------------------------------------------------------------
# SHB-001, SHB-002: the fixtures


def test_a_directory_applies_the_logs_and_a_single_file_does_not(tmp_path: Path) -> None:
    """SHB-001: 38 rows with the logs, 29 without; the evidence is not written."""
    directory = _unpack_fixtures(tmp_path, ("UsrClass.dat", "UsrClass.dat.LOG1", "UsrClass.dat.LOG2"))
    before = _digests(directory)

    with_logs_context, with_logs = _run(tmp_path / "a", directory)
    file_context, from_file = _run(tmp_path / "b", directory / "UsrClass.dat")

    assert len(with_logs) == 38
    assert with_logs_context.warnings == []
    assert len(from_file) == 29
    assert len(file_context.warnings) == 1
    assert file_context.warnings[0].startswith("W_REGISTRY_DIRTY_HIVE_NO_LOGS: UsrClass.dat is dirty")
    assert {row["_source"] for row in with_logs} == {RUNNER_NAME}
    assert {row["source_file"] for row in with_logs} == {"UsrClass.dat"}
    assert {row["key_path"] for row in with_logs} >= {USRCLASS_BAGMRU}
    assert _digests(directory) == before


def test_a_directory_without_logs_reads_the_dirty_hive_and_warns(tmp_path: Path) -> None:
    """SHB-001: the primary file is still evidence; no `E_INPUT_DIRTY_HIVE_NO_LOGS`."""
    directory = _unpack_fixtures(tmp_path, ("UsrClass.dat",))

    context, rows = _run(tmp_path, directory)

    assert len(rows) == 29
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_REGISTRY_DIRTY_HIVE_NO_LOGS"]


def test_logs_are_found_whatever_their_case(tmp_path: Path) -> None:
    directory = _unpack_fixtures(tmp_path, ("UsrClass.dat", "UsrClass.dat.LOG1", "UsrClass.dat.LOG2"))
    (directory / "UsrClass.dat.LOG1").rename(directory / "usrclass.dat.log1")
    (directory / "UsrClass.dat.LOG2").rename(directory / "USRCLASS.DAT.LOG2")

    context, rows = _run(tmp_path, directory)

    assert len(rows) == 38
    assert context.warnings == []


def test_ntuser_bagmru_gives_102_rows_whatever_the_file_is_called(tmp_path: Path) -> None:
    """SHB-002."""
    directory = _unpack_fixtures(tmp_path, ("NTUSER_BAGMRU.DAT",))
    renamed = directory / "something-else.bin"
    (directory / "NTUSER_BAGMRU.DAT").rename(renamed)

    _, rows = _run(tmp_path / "a", directory)
    _, from_file = _run(tmp_path / "b", renamed)

    assert len(rows) == 102
    # key_path is the path as the hive spells it (this one has SOFTWARE in capitals).
    assert {row["key_path"].split("\\BagMRU")[0].lower() for row in rows} == {NTUSER_BAGMRU.removesuffix("\\BagMRU").lower()}
    assert [row["path"] for row in rows] == [row["path"] for row in from_file]
    assert {row["source_file"] for row in rows} == {"something-else.bin"}


def test_a_property_view_keeps_its_property_store(tmp_path: Path) -> None:
    directory = _unpack_fixtures(tmp_path, ("UsrClass.dat", "UsrClass.dat.LOG1", "UsrClass.dat.LOG2"))

    _, rows = _run(tmp_path, directory)

    views = [row for row in rows if row["item_type"] == "users_property_view" and "property_store" in row["details"]]
    assert views
    store = views[0]["details"]["property_store"]
    assert any(key.startswith("d5cdd505-2e9c-101b-9397-08002b2cf9ae/") for key in store)
    assert views[0]["name"] == "{04731b67-d933-450a-90e6-4acd2e9408fe}"
    assert "0xbeef0013" in views[0]["details"]["extension_blocks"]


_ITEM_NAME_DISPLAY_KEY = "b725f130-47ef-101a-a5f1-02608c9eebac/10"


def test_a_property_view_without_a_guid_takes_its_display_name(tmp_path: Path) -> None:
    """SHB-011: the view with no folder GUID is named by its ``System.ItemNameDisplay``; a view with a GUID keeps the GUID.

    UsrClass.dat holds three views: two delegate GUIDs and one view with neither and
    ``System.ItemNameDisplay`` = "System Settings" in its store. The display name is no GUID, so the
    row carries no ``guid_name``; the parent GUIDs in its paths keep theirs.
    """
    directory = _unpack_fixtures(tmp_path, ("UsrClass.dat", "UsrClass.dat.LOG1", "UsrClass.dat.LOG2"))

    _, rows = _run(tmp_path, directory)
    views = [row for row in rows if row["item_type"] == "users_property_view"]

    named = [row for row in views if row["name"] == "System Settings"]
    assert len(named) == 1
    row = named[0]
    assert row["path"].endswith(r"\{025a5937-a6be-4686-a844-36fe4bec8b6d}\System Settings")
    assert row["named_path"].endswith(r"\System Settings")
    assert row["guid_name"] is None
    assert row["details"]["property_store"][_ITEM_NAME_DISPLAY_KEY] == "System Settings"

    assert [r["name"] for r in views if r is not row] == ["{04731b67-d933-450a-90e6-4acd2e9408fe}"] * 2


_UNREADABLE = "unreadable"


class _PropertyRecord:
    """A stand-in for one pyfwps record: readable as text, or not, with ``data`` behind it."""

    entry_name = "10"
    entry_type = None

    def __init__(self, value_type: int, *, text: str | None = None, data: bytes | None = None, fails: bool = False) -> None:
        self.value_type = value_type
        self._text, self.data, self._fails = text, data, fails

    @property
    def data_as_string(self) -> str | None:
        if self._fails:
            raise ValueError(_UNREADABLE)
        return self._text

    @property
    def data_as_integer(self) -> int | None:
        return None


class _PropertyStoreStub:
    """A stand-in for ``pyfwps.store()``: one set holding the given records."""

    number_of_sets = 1

    def __init__(self, records: list[_PropertyRecord]) -> None:
        self._records = records

    def copy_from_byte_stream(self, data: bytes) -> None:
        pass

    def get_set(self, index: int) -> object:
        records = self._records

        class Set:
            identifier = "b725f130-47ef-101a-a5f1-02608c9eebac"

            def __init__(self) -> None:
                self.number_of_records = len(records)

            def get_record(self, record_index: int) -> _PropertyRecord:
                return records[record_index]

        return Set()


def test_a_property_view_names_itself_by_guid_then_decoded_text_then_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """SHB-011 (unit): a folder GUID wins, and only a record that read as text names the item.

    The hex a binary or unreadable record falls back to stays a value in the store details and never names
    the item (P2 of the review: the hex of ``b"\\x01\\x02"`` is ``"0102"``, a str, but not text). The records
    run through the real ``_property_store`` and ``_property_value`` with only pyfwps stood in for.
    """
    from types import SimpleNamespace  # noqa: PLC0415

    from atoami.runners.registry.shellbags import _Item, _users_property_view

    def read(*records: _PropertyRecord, **fields: object) -> tuple[str | None, object]:
        monkeypatch.setattr(shellbags.pyfwps, "store", lambda: _PropertyStoreStub(list(records)))
        item = SimpleNamespace(**{"known_folder_identifier": None, "delegate_folder_identifier": None, "property_store_data": b"store"} | fields)
        result = _Item("users_property_view", "?")
        return _users_property_view(item, result), result.details.get("property_store")

    assert read(_PropertyRecord(0x1E, text="Manage Accounts"))[0] == "Manage Accounts"
    assert read(_PropertyRecord(0x1E, text="x"), known_folder_identifier="aaaa-bbbb")[0] == "{aaaa-bbbb}"
    assert read(_PropertyRecord(0x1E, text="x"), delegate_folder_identifier="cccc-dddd")[0] == "{cccc-dddd}"
    assert read(_PropertyRecord(0x41, data=b"\x01\x02")) == (None, {_ITEM_NAME_DISPLAY_KEY: "0102"})
    assert read(_PropertyRecord(0x1E, fails=True, data=b"\x01\x02"))[0] is None
    assert read()[0] is None
    assert read(property_store_data=None)[0] is None

    # a later record under the same key takes over the value and the text alike.
    assert read(_PropertyRecord(0x1E, text="Old display name"), _PropertyRecord(0x41, data=b"\x01\x02"))[0] is None
    assert read(_PropertyRecord(0x1E, text="Old display name"), _PropertyRecord(0x1E, text=""))[0] is None
    assert read(_PropertyRecord(0x41, data=b"\x01\x02"), _PropertyRecord(0x1E, text="Manage Accounts"))[0] == "Manage Accounts"


# --------------------------------------------------------------------------------------------------------------------
# SHB-003: the tree


def test_the_tree_columns_follow_the_mru_list_and_the_subkeys(tmp_path: Path) -> None:
    """SHB-003: `MRUListEx`, a value it does not list, non-numeric names, `NodeSlot`, a value with no subkey."""
    root, bag = _bagmru()
    bag.last_written = 1_700_000_100
    for number in (0, 1, 2, 9, 10):
        bag.values[str(number)] = (REG_BINARY, root_folder(THIS_PC))
    bag.values["MRUListEx"] = _mru(2, 0, 10)
    bag.values["NodeSlot"] = (REG_DWORD, struct.pack("<I", 99))
    bag.values["NodeSlots"] = (REG_BINARY, b"\x02\x02")
    bag.values["٣"] = (REG_BINARY, root_folder(THIS_PC))
    first = bag.add("0", last_written=1_700_000_200)
    first.values["NodeSlot"] = (REG_DWORD, struct.pack("<I", 5))
    first.values["0"] = (REG_BINARY, VOLUME_D)
    first.values["MRUListEx"] = _mru(0)
    bag.add("2", last_written=1_700_000_300)
    context, rows = _run(tmp_path, _write_hive(tmp_path, root))

    assert context.warnings == []
    by_value = _by_value(rows)
    assert set(by_value) == {("", "0"), ("", "1"), ("", "2"), ("", "9"), ("", "10"), ("0", "0")}
    top = {name: by_value[("", name)] for name in ("0", "1", "2", "9", "10")}
    assert {name: row["mru_position"] for name, row in top.items()} == {"0": 1, "1": None, "2": 0, "9": None, "10": 2}
    assert {name: row["node_slot"] for name, row in top.items()} == {"0": 5, "1": None, "2": None, "9": None, "10": None}
    assert top["0"]["subkey_last_write"] == "2023-11-14T22:16:40.000000Z"
    assert top["2"]["subkey_last_write"] == "2023-11-14T22:18:20.000000Z"
    assert top["1"]["subkey_last_write"] is None
    assert top["1"]["subkey_last_write_unix_ms"] is None
    assert {row["timestamp"] for row in top.values()} == {"2023-11-14T22:15:00.000000Z"}
    assert {row["timestamp_unix_ms"] for row in top.values()} == {1_700_000_100_000}
    child = by_value[("0", "0")]
    assert (child["mru_position"], child["node_slot"], child["subkey_last_write"]) == (0, None, None)
    assert child["timestamp"] == "2023-11-14T22:16:40.000000Z"
    assert {row["action"] for row in rows} == {None}


def test_a_value_the_mru_list_does_not_name_has_no_position_and_a_missing_list_gives_none(tmp_path: Path) -> None:
    root, bag = _bagmru()
    bag.values["0"] = (REG_BINARY, root_folder(THIS_PC))

    _, rows = _run(tmp_path, _write_hive(tmp_path, root))

    assert [row["mru_position"] for row in rows] == [None]


def test_the_four_bagmru_roots_are_all_read(tmp_path: Path) -> None:
    root = Key("ROOT")
    for index, path in enumerate(
        (
            "Local Settings\\Software\\Microsoft\\Windows\\Shell\\BagMRU",
            "Wow6432Node\\Local Settings\\Software\\Microsoft\\Windows\\Shell\\BagMRU",
            "Software\\Microsoft\\Windows\\Shell\\BagMRU",
            "Software\\Microsoft\\Windows\\ShellNoRoam\\BagMRU",
        ),
    ):
        key = root
        for part in path.split("\\"):
            key = next((child for child in key.subkeys if child.name == part), None) or key.add(part)
        key.values["0"] = (REG_BINARY, file_entry(f"DIR{index}", f"Folder{index}"))

    _, rows = _run(tmp_path, _write_hive(tmp_path, root))

    assert sorted(str(row["key_path"]) for row in rows) == sorted(
        [
            "Local Settings\\Software\\Microsoft\\Windows\\Shell\\BagMRU",
            "Wow6432Node\\Local Settings\\Software\\Microsoft\\Windows\\Shell\\BagMRU",
            "Software\\Microsoft\\Windows\\Shell\\BagMRU",
            "Software\\Microsoft\\Windows\\ShellNoRoam\\BagMRU",
        ],
    )
    assert sorted(str(row["name"]) for row in rows) == ["Folder0", "Folder1", "Folder2", "Folder3"]


# --------------------------------------------------------------------------------------------------------------------
# SHB-004: kinds and names


@pytest.mark.parametrize(
    ("data", "item_type", "name"),
    [
        (root_folder(THIS_PC), "root_folder", "{20d04fe0-3aea-1069-a2d8-08002b30309d}"),
        (VOLUME_D, "volume", "D:\\"),
        (VOLUME_GUID, "volume", "{b4bfcc3a-db2c-424c-b029-7fe99a87c641}"),
        (file_entry("PROGRA~1", "Program Files"), "file_entry", "Program Files"),
        (file_entry("PROGRA~1"), "file_entry", "PROGRA~1"),
        (NETWORK_LOCATION, "network_location", "\\\\wsl$\\Ubuntu"),
        (ZIP_FOLDER, "compressed_folder", "someone@example.test"),
        (CONTROL_PANEL_CATEGORY, "control_panel_category", "5"),
        (CONTROL_PANEL_ITEM, "control_panel_item", "{025a5937-a6be-4686-a844-36fe4bec8b6d}"),
        (bytes([8, 0, 0x99, 0, 1, 2, 3, 4]), "unknown", "?"),
        (b"\x01", "unparsed", "?"),
    ],
)
def test_each_item_type_is_named_as_the_design_says(data: bytes, item_type: str, name: str) -> None:
    item = decode_item(data)

    assert (item.item_type, item.name) == (item_type, name)


def test_a_file_entry_keeps_both_names_and_a_guid_is_not_replaced_by_a_folder_name() -> None:
    long_item = decode_item(file_entry("PROGRA~1", "Program Files"))
    short_item = decode_item(file_entry("PROGRA~1"))
    guid_item = decode_item(root_folder(THIS_PC))

    assert (long_item.short_name, long_item.long_name) == ("PROGRA~1", "Program Files")
    assert (short_item.short_name, short_item.long_name) == ("PROGRA~1", None)
    assert guid_item.name == "{20d04fe0-3aea-1069-a2d8-08002b30309d}"
    assert guid_item.details == {"shell_folder_identifier": THIS_PC}


def test_unknown_and_unparsed_items_keep_their_bytes() -> None:
    assert decode_item(bytes([8, 0, 0x99, 0, 1, 2, 3, 4])).details == {"data": "0800990001020304"}
    assert decode_item(b"\x01").details == {"data": "01"}


def test_paths_join_the_names_from_the_root_and_a_drive_takes_no_extra_separator(tmp_path: Path) -> None:
    """SHB-004: `{GUID}\\D:\\Tools\\die`; an unparsed value is a `?` row whose children are still read."""
    root, bag = _bagmru()
    bag.values["0"] = (REG_BINARY, root_folder(THIS_PC))
    this_pc = bag.add("0")
    this_pc.values["0"] = (REG_BINARY, VOLUME_D)
    drive = this_pc.add("0")
    drive.values["0"] = (REG_BINARY, file_entry("TOOLS", "Tools"))
    drive.values["1"] = (REG_BINARY, b"\x01")
    tools = drive.add("0")
    tools.values["0"] = (REG_BINARY, file_entry("DIE", "die"))
    broken = drive.add("1")
    broken.values["0"] = (REG_BINARY, file_entry("CHILD", "child"))

    context, rows = _run(tmp_path, _write_hive(tmp_path, root))

    paths = {str(row["key_path"]).removeprefix(NTUSER_BAGMRU).lstrip("\\") + "/" + str(row["value_name"]): row["path"] for row in rows}
    assert paths == {
        "/0": "{20d04fe0-3aea-1069-a2d8-08002b30309d}",
        "0/0": "{20d04fe0-3aea-1069-a2d8-08002b30309d}\\D:\\",
        "0\\0/0": "{20d04fe0-3aea-1069-a2d8-08002b30309d}\\D:\\Tools",
        "0\\0/1": "{20d04fe0-3aea-1069-a2d8-08002b30309d}\\D:\\?",
        "0\\0\\0/0": "{20d04fe0-3aea-1069-a2d8-08002b30309d}\\D:\\Tools\\die",
        "0\\0\\1/0": "{20d04fe0-3aea-1069-a2d8-08002b30309d}\\D:\\?\\child",
    }
    unparsed = next(row for row in rows if row["item_type"] == "unparsed")
    assert (unparsed["name"], unparsed["details"]) == ("?", {"data": "01"})
    assert len(context.warnings) == 1
    assert context.warnings[0].startswith("W_SHELLBAG_ITEM_UNPARSED: capability=shellbag_access source=" + RUNNER_NAME)
    assert "count=1 first=NTUSER.DAT" in context.warnings[0]
    assert "value_name=1" in context.warnings[0]


def test_unparsed_values_are_one_warning_per_hive(tmp_path: Path) -> None:
    directory = tmp_path / "hive-dir"
    directory.mkdir()
    for name in ("one.dat", "two.dat"):
        root, bag = _bagmru()
        bag.values["0"] = (REG_BINARY, b"\x01")
        bag.values["1"] = (REG_BINARY, b"\x01")
        (directory / name).write_bytes(build_hive(root))

    context, rows = _run(tmp_path, directory)

    assert len(rows) == 4
    assert len(context.warnings) == 2
    assert {"count=2 first=one.dat" in warning or "count=2 first=two.dat" in warning for warning in context.warnings} == {True}


# --------------------------------------------------------------------------------------------------------------------
# SHB-005: times and references


def test_times_references_and_attributes_of_a_file_entry(tmp_path: Path) -> None:
    """SHB-005: FAT times are UTC with `*_unix_ms`, a zero time is null, the file reference splits 48/16, `action` is null."""
    created = datetime(2024, 5, 6, 7, 8, 10, tzinfo=UTC)
    modified = datetime(2024, 5, 7, 8, 9, 12, tzinfo=UTC)
    accessed = datetime(2024, 5, 8, 9, 10, 14, tzinfo=UTC)
    reference = (7 << 48) | 123_456
    root, bag = _bagmru()
    bag.values["0"] = (
        REG_BINARY,
        file_entry("DOCS", "Documents", size=4096, attributes=0x11, modified=modified, created=created, accessed=accessed, reference=reference),
    )
    bag.values["1"] = (REG_BINARY, file_entry("NOTIMES", "no times", attributes=0))
    bag.values["2"] = (REG_BINARY, file_entry("SHORT"))

    _, rows = _run(tmp_path, _write_hive(tmp_path, root))

    full, empty, short = (next(row for row in rows if row["value_name"] == name) for name in ("0", "1", "2"))
    assert (full["created"], full["modified"], full["accessed"]) == (
        "2024-05-06T07:08:10.000000Z",
        "2024-05-07T08:09:12.000000Z",
        "2024-05-08T09:10:14.000000Z",
    )
    assert (full["created_unix_ms"], full["modified_unix_ms"], full["accessed_unix_ms"]) == (
        int(created.timestamp() * 1000),
        int(modified.timestamp() * 1000),
        int(accessed.timestamp() * 1000),
    )
    assert (full["mft_entry"], full["mft_sequence"]) == (123_456, 7)
    assert (full["file_size"], full["file_attributes"]) == (4096, "ReadOnly|Directory")
    assert full["action"] is None
    assert [empty[column] for column in ("created", "modified", "accessed", "created_unix_ms", "mft_entry", "mft_sequence", "file_attributes")] == [
        None
    ] * 7
    assert (short["short_name"], short["long_name"], short["created"], short["mft_entry"]) == ("SHORT", None, None, None)
    assert short["modified"] is None


def test_a_reference_of_zero_is_null_in_both_columns() -> None:
    item = decode_item(file_entry("ZERO", "zero", reference=0))

    assert (item.mft_entry, item.mft_sequence) == (None, None)


def test_class_type_is_the_third_byte_of_the_value(tmp_path: Path) -> None:
    root, bag = _bagmru()
    bag.values["0"] = (REG_BINARY, root_folder(THIS_PC))
    bag.values["1"] = (REG_BINARY, file_entry("X", "x"))
    bag.values["2"] = (REG_BINARY, b"\x01\x00")

    _, rows = _run(tmp_path, _write_hive(tmp_path, root))

    assert {row["value_name"]: row["class_type"] for row in rows} == {"0": 0x1F, "1": 0x31, "2": None}


# --------------------------------------------------------------------------------------------------------------------
# SHB-006: inputs


def test_a_hive_that_cannot_be_opened_is_skipped_with_a_warning(tmp_path: Path) -> None:
    """SHB-006."""
    root, bag = _bagmru()
    bag.values["0"] = (REG_BINARY, root_folder(THIS_PC))
    directory = _write_hive(tmp_path, root, "good.dat")
    (directory / "bad.dat").write_bytes(b"regf" + bytes(100))
    (directory / "sub").mkdir()
    (directory / "sub" / "worse.dat").write_bytes(b"regf" + b"\xff" * 5000)

    context, rows = _run(tmp_path, directory)

    assert [row["source_file"] for row in rows] == ["good.dat"]
    assert len(context.warnings) == 1
    assert context.warnings[0].startswith("W_SHELLBAG_HIVE_UNREADABLE: capability=shellbag_access source=" + RUNNER_NAME)
    assert "count=2 first=bad.dat" in context.warnings[0]


def test_when_no_hive_can_be_opened_the_task_fails_without_retry(tmp_path: Path) -> None:
    directory = tmp_path / "hives"
    directory.mkdir()
    (directory / "bad.dat").write_bytes(b"regf" + bytes(100))

    with pytest.raises(RuntimeError, match="E_PARSE_SHELLBAG_HIVE_INVALID") as raised:
        _run(tmp_path, directory)

    assert classify_runner_failure(str(raised.value)) == ("E_PARSE_SHELLBAG_HIVE_INVALID", False)


def test_a_directory_without_a_hive_is_input_not_found(tmp_path: Path) -> None:
    directory = tmp_path / "empty"
    directory.mkdir()
    (directory / "notes.txt").write_text("not a hive", encoding="utf-8")

    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
        _run(tmp_path, directory)


def test_a_file_that_is_not_a_hive_is_input_not_found(tmp_path: Path) -> None:
    artifact = tmp_path / "x.bin"
    artifact.write_bytes(b"MZ not a hive")

    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
        _run(tmp_path, artifact)


def test_a_hive_without_bagmru_gives_no_row_and_completes(tmp_path: Path) -> None:
    """SHB-006: a `registry_dir` holding SYSTEM and the like."""
    root = Key("ROOT")
    root.add("ControlSet001").add("Services")

    context, rows = _run(tmp_path, _write_hive(tmp_path, root, "SYSTEM"))

    assert rows == []
    assert context.warnings == []


def test_a_hive_that_breaks_while_it_is_walked_keeps_the_rows_before_the_break(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hive that opens but fails halfway is reported as unreadable; what was read stays."""
    from yarp import RegistryFile  # noqa: PLC0415

    from atoami.runners.registry import shellbags  # noqa: PLC0415

    root, bag = _bagmru()
    bag.values["0"] = (REG_BINARY, root_folder(THIS_PC))
    bag.values["1"] = (REG_BINARY, root_folder(THIS_PC))
    directory = _write_hive(tmp_path, root)
    real_decode = shellbags.decode_item
    seen: list[bytes] = []
    broken = RegistryFile.RegistryException("the second value cannot be read")

    def break_on_second(data: bytes) -> object:
        seen.append(data)
        if len(seen) > 1:
            raise broken
        return real_decode(data)

    monkeypatch.setattr(shellbags, "decode_item", break_on_second)

    context, rows = _run(tmp_path, directory)

    assert [row["value_name"] for row in rows] == ["0"]
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_SHELLBAG_HIVE_UNREADABLE"]


def test_logs_that_cannot_be_applied_leave_the_hive_as_it_is_with_a_warning(tmp_path: Path) -> None:
    """SHB-006: the logs name the hive but hold nothing yarp can apply."""
    directory = _unpack_fixtures(tmp_path, ("UsrClass.dat",))
    (directory / "UsrClass.dat.LOG1").write_bytes(b"regf" + bytes(200))
    (directory / "UsrClass.dat.LOG2").write_bytes(b"regf" + bytes(200))

    context, rows = _run(tmp_path, directory)

    assert len(rows) == 29
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_SHELLBAG_LOG_RECOVERY_FAILED"]
    assert "count=1 first=UsrClass.dat" in context.warnings[0]


def test_a_clean_hive_with_logs_beside_it_gives_no_warning(tmp_path: Path) -> None:
    root, bag = _bagmru()
    bag.values["0"] = (REG_BINARY, root_folder(THIS_PC))
    directory = _write_hive(tmp_path, root)
    (directory / "NTUSER.DAT.LOG1").write_bytes(b"regf" + bytes(100))

    context, rows = _run(tmp_path, directory)

    assert len(rows) == 1
    assert context.warnings == []


def _corrupt_default_value(hive: bytes, text: str) -> bytes:
    """Point the default value carrying ``text`` at nothing, as a hive that lost the value's data cell has."""
    needle = text.encode("utf-16-le") + b"\x00\x00"
    data = bytearray(hive)
    corrupted = 0
    for position in range(4096, len(data) - 12):
        if data[position : position + 2] != b"vk" or data[position + 2 : position + 4] != b"\x00\x00":
            continue
        pointer = int.from_bytes(data[position + 8 : position + 12], "little")
        if pointer & 0x80000000 or data[4096 + pointer + 4 : 4096 + pointer + 4 + len(needle)] != needle:
            continue
        data[position + 8 : position + 12] = (0x7FFFFFF0).to_bytes(4, "little")
        corrupted += 1
    assert corrupted == 1
    return bytes(data)


def test_a_clsids_that_cannot_be_read_costs_no_rows_and_warns(tmp_path: Path) -> None:
    """SHB-006 (10.5「GUIDの名前」): the hive's own CLSID is optional evidence; a broken value there names nothing and keeps every row."""
    root, bag = _usrclass_hive_with_clsid()
    root.find("CLSID").add("{" + THIS_PC + "}").values[""] = reg_sz("My Named Folder")
    bag.values["0"] = (REG_BINARY, root_folder(THIS_PC))
    bag.values["1"] = (REG_BINARY, file_entry("TOOLS", "Tools"))
    directory = tmp_path / "hivedir"
    directory.mkdir()
    (directory / "UsrClass.dat").write_bytes(_corrupt_default_value(build_hive(root), "My Named Folder"))

    context, rows = _run(tmp_path, directory)

    assert [(row["guid_name"], row["guid_name_source"]) for row in rows] == [("This PC", SOURCE_REFERENCE), (None, None)]
    assert [warning.split(":")[0] for warning in context.warnings] == ["W_SHELLBAG_CLSID_UNREADABLE"]
    assert "count=1 first=UsrClass.dat" in context.warnings[0]


# --------------------------------------------------------------------------------------------------------------------
# Registration


def test_the_runner_is_dispatched_without_a_tool_or_raw_output() -> None:
    spec = RUNNER_DISPATCH_TABLE[RUNNER_NAME]

    assert spec.required_tool_key is None
    assert spec.raw_output_paths == ()
    assert ShellBagRunner.supported_artifact_types == (ArtifactType.REGISTRY_HIVE, ArtifactType.REGISTRY_DIR)


def test_another_artifact_type_is_rejected(tmp_path: Path) -> None:
    context = _context(tmp_path, ArtifactType.PREFETCH_DIR)

    with pytest.raises(ValueError, match="E_INPUT_UNSUPPORTED_TYPE"):
        ShellBagRunner().run(context=context, tool_path=None, artifact_path=tmp_path)


@pytest.mark.parametrize("artifact_type", ["registry_hive", "registry_dir"])
@pytest.mark.parametrize("platform", ["windows", "linux"])
def test_config_runs_it_beside_registry_entries_on_both_platforms(tmp_path: Path, artifact_type: str, platform: str) -> None:
    artifact = tmp_path / "hive"
    artifact.mkdir()
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": "IR-SHB",
            "name": "IR-SHB",
            "hosts": [
                {
                    "host_id": "host-1",
                    "os": "windows",
                    "artifacts": [{"artifact_id": f"{artifact_type}-001", "type": artifact_type, "path": str(artifact)}],
                }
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

    assert [task.runner_name for task in resolved.runnable_tasks if task.capability == "shellbag_access"] == [RUNNER_NAME]


def test_a_table_guid_is_named_whatever_its_case_and_the_reference_first_and_other_names_are_null() -> None:
    """SHB-007: the reference table names before dissect.target's, the lookup ignores case (a table key may hold capitals); nothing else is named."""
    mixed_case = next(guid for guid in DESCRIPTIONS if guid != guid.lower())

    assert table_name("{" + mixed_case.lower() + "}") == (reference_table()["names"][mixed_case.lower()], SOURCE_REFERENCE)
    assert table_name("{" + mixed_case.upper() + "}") == table_name("{" + mixed_case.lower() + "}")
    assert table_name("{" + THIS_PC.upper() + "}") == ("This PC", SOURCE_REFERENCE)
    assert table_name("{" + THIS_PC + "}") == ("This PC", SOURCE_REFERENCE)
    assert DESCRIPTIONS[THIS_PC] == "My Computer"
    assert table_name("{00020D75-0000-0000-C000-000000000046}") == ("Inbox", SOURCE_DISSECT)
    assert table_name("{00000000-0000-0000-0000-000000000000}") == (None, None)
    assert table_name("Tools") == (None, None)
    assert table_name("{}") == (None, None)
    assert table_name("C:\\") == (None, None)


@pytest.mark.parametrize(
    ("guid", "name"),
    [
        ("088e3905-0323-4b02-9826-5d99428e115f", "Local Downloads"),
        ("d3162b92-9365-467a-956b-92703aca08af", "Local Documents"),
        ("24ad3ad4-a569-4530-98e1-ab02f9417aa8", "Local Pictures"),
        ("3dfdf296-dbec-4fb4-81d1-6a3438bcf4de", "Local Music"),
        ("f86fa3ab-70d2-4fc7-9c99-fcbf05467f3a", "Local Videos"),
        ("0db7e03f-fc29-4dc6-9020-ff41b59e513a", "3D Objects"),
    ],
)
def test_the_local_folders_of_this_pc_are_named_from_the_reference_table(guid: str, name: str) -> None:
    """SHB-007: the six CLSIDs dissect.target lacks are held by the bundled table, in either case."""
    assert guid not in DESCRIPTIONS
    assert table_name("{" + guid + "}") == (name, SOURCE_REFERENCE)
    assert table_name("{" + guid.upper() + "}") == (name, SOURCE_REFERENCE)


def test_named_path_replaces_each_known_guid_and_leaves_path_alone(tmp_path: Path) -> None:
    """SHB-007: a known GUID, an unknown one, a drive and a folder in one tree."""
    unknown = "00000000-0000-0000-0000-000000000001"
    root, bag = _bagmru()
    bag.values["0"] = (REG_BINARY, root_folder(THIS_PC))
    this_pc = bag.add("0")
    this_pc.values["0"] = (REG_BINARY, VOLUME_D)
    this_pc.values["1"] = (REG_BINARY, root_folder(unknown))
    drive = this_pc.add("0")
    drive.values["0"] = (REG_BINARY, file_entry("TOOLS", "Tools"))

    _, rows = _run(tmp_path, _write_hive(tmp_path, root))

    by_value = _by_value(rows)
    known = "{" + THIS_PC + "}"
    assert (by_value["", "0"]["name"], by_value["", "0"]["guid_name"], by_value["", "0"]["guid_name_source"]) == (known, "This PC", SOURCE_REFERENCE)
    assert by_value["", "0"]["named_path"] == "This PC"
    assert (by_value["0", "0"]["guid_name"], by_value["0", "0"]["guid_name_source"]) == (None, None)
    assert (by_value["0", "0"]["path"], by_value["0", "0"]["named_path"]) == (known + "\\D:\\", "This PC" + "\\D:\\")
    assert (by_value["0", "1"]["guid_name"], by_value["0", "1"]["guid_name_source"]) == (None, None)
    assert (by_value["0", "1"]["path"], by_value["0", "1"]["named_path"]) == (
        known + "\\{" + unknown + "}",
        "This PC" + "\\{" + unknown + "}",
    )
    assert by_value["0\\0", "0"]["named_path"] == "This PC" + "\\D:\\Tools"
    assert by_value["0\\0", "0"]["path"] == known + "\\D:\\Tools"


def test_a_control_panel_category_number_is_not_named(tmp_path: Path) -> None:
    root, bag = _bagmru()
    bag.values["0"] = (REG_BINARY, CONTROL_PANEL_CATEGORY)

    _, rows = _run(tmp_path, _write_hive(tmp_path, root))

    assert (rows[0]["guid_name"], rows[0]["named_path"]) == (None, rows[0]["path"])


# --------------------------------------------------------------------------------------------------------------------
# SHB-007 to SHB-010 (design 14.15): the four GUID lookups, in order


def host_values(
    shell_folders: dict[str, str] | None = None, known_folders: dict[str, str] | None = None, *, conflicted: tuple[str, ...] = ()
) -> dict[str, Any]:
    """The scheduler's host-value shape for the two groups a ShellBag row asks; keys are the brace-wrapped lower case GUIDs."""
    groups: dict[str, Any] = {}
    for group, names in ((GROUP_SHELL_FOLDERS, shell_folders), (GROUP_KNOWN_FOLDERS, known_folders)):
        entries = {("{" + guid.lower() + "}"): {"name": name} for guid, name in (names or {}).items()}
        conflicts = {key: [{"value": entries[key]}, {"value": {"name": "another"}}] for key in entries if key[1:-1] in conflicted}
        groups[group] = {"entries": {key: value for key, value in entries.items() if key not in conflicts}, "conflicts": conflicts}
    return groups


def test_the_software_group_beats_the_reference_and_the_reference_beats_dissect(tmp_path: Path) -> None:
    """SHB-007: with no CLSID in the row's hive, a host name comes first, then the reference table, then dissect.target; the rest is null."""
    held = "088e3905-0323-4b02-9826-5d99428e115f"
    root, bag = _bagmru()
    for index, guid in enumerate((held, THIS_PC, "00020d75-0000-0000-c000-000000000046", "00000000-0000-0000-0000-000000000000")):
        bag.values[str(index)] = (REG_BINARY, root_folder(guid))

    _, rows = _run(tmp_path, _write_hive(tmp_path, root), host_values({held: "Downloads"}))

    assert [(row["guid_name"], row["guid_name_source"]) for row in rows] == [
        ("Downloads", SOURCE_SOFTWARE),
        ("This PC", SOURCE_REFERENCE),
        ("Inbox", SOURCE_DISSECT),
        (None, None),
    ]


def _usrclass_hive_with_clsid() -> tuple[Key, Key]:
    """A hive whose own root holds a ``CLSID`` key (as UsrClass.dat does) beside a BagMRU tree."""
    root, bag = _bagmru(USRCLASS_BAGMRU)
    root.add("CLSID")
    return root, bag


def test_the_hives_own_clsid_names_before_the_host_values(tmp_path: Path) -> None:
    """SHB-007, SHB-008: the row hive's CLSID names first (its default, or the known folder a TargetKnownFolder points to)."""
    named, rejected, via_target, target_missing = (f"{digit * 8}-{digit * 4}-{digit * 4}-{digit * 4}-{digit * 12}" for digit in "1234")
    known_folder = "aaaaaaaa-0000-0000-0000-000000000001"
    root, bag = _usrclass_hive_with_clsid()
    clsid = root.find("CLSID")
    clsid.add("{" + named.upper() + "}").values[""] = reg_sz("My Named Folder")
    clsid.add("{" + rejected + "}").values[""] = reg_sz("@%SystemRoot%\\shell32.dll,-21798")
    follower = clsid.add("{" + via_target + "}")
    follower.values[""] = reg_sz("@%SystemRoot%\\shell32.dll,-21760")
    follower.add("Instance").add("InitPropertyBag").values["TargetKnownFolder"] = reg_sz("{" + known_folder.upper() + "}")
    lost = clsid.add("{" + target_missing + "}")
    lost.add("Instance").add("InitPropertyBag").values["TargetKnownFolder"] = reg_sz("{bbbbbbbb-0000-0000-0000-000000000002}")
    for index, guid in enumerate((named, rejected, via_target, target_missing)):
        bag.values[str(index)] = (REG_BINARY, root_folder(guid))

    _, rows = _run(
        tmp_path,
        _write_hive(tmp_path, root, name="UsrClass.dat"),
        host_values({named: "Host Name", rejected: "Host Rejected", target_missing: "Host Lost"}, {known_folder: "Beta Folder"}),
    )

    assert [(row["guid_name"], row["guid_name_source"]) for row in rows] == [
        ("My Named Folder", SOURCE_USER_CLASSES),
        ("Host Rejected", SOURCE_SOFTWARE),
        ("Beta Folder", SOURCE_USER_CLASSES),
        ("Host Lost", SOURCE_SOFTWARE),
    ]


def test_a_guid_the_host_disagreed_on_is_named_by_nothing_there_and_warns_once_per_group(tmp_path: Path) -> None:
    """SHB-009: a conflicted GUID is absent wherever a runner looks, so it falls through -- and warns once per group it was asked in."""
    held, unasked = "088e3905-0323-4b02-9826-5d99428e115f", "00000000-0000-0000-0000-000000000000"
    root, bag = _bagmru()
    bag.values["0"] = (REG_BINARY, root_folder(held))
    bag.values["1"] = (REG_BINARY, root_folder(unasked))

    context, rows = _run(tmp_path, _write_hive(tmp_path, root), host_values({unasked: "Host Name"}, {held: "Host Name"}, conflicted=(held, unasked)))

    assert [(row["guid_name"], row["guid_name_source"]) for row in rows] == [("Local Downloads", SOURCE_REFERENCE), (None, None)]
    assert rows[1]["named_path"] == rows[1]["path"]
    assert context.warnings == [
        f"W_HOST_VALUE_CONFLICT: capability=shellbag_access source={RUNNER_NAME} group={group} count=1 first={{" + key + "}"
        for group, key in ((GROUP_KNOWN_FOLDERS, held), (GROUP_SHELL_FOLDERS, unasked))
    ]


def test_the_runner_declares_the_host_value_groups_the_lookups_read() -> None:
    assert (
        ShellBagRunner.runner_version == 8
    )  # a single numbered log is replayed (SBL-006); before it, the display-name fallback joined the naming (SHB-011)
    assert ShellBagRunner.host_value_groups == (GROUP_SHELL_FOLDERS, GROUP_KNOWN_FOLDERS)


def test_names_json_is_the_reference_table_it_claims_to_be() -> None:
    """SHB-010: the bundled file carries one lower-case GUID key per name, names that pass the naming rule, and its build."""

    def as_pairs(pairs: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
        return pairs

    document = dict(json.loads(NAMES_PATH.read_text(encoding="utf-8"), object_pairs_hook=as_pairs))
    assert document["source"] == [("product", "Windows 11 25H2"), ("build", "26200.8875")]
    entries = document["names"]
    keys = [key for key, _ in entries]
    assert len(keys) == len(set(keys))
    assert all(str(uuid.UUID(key)) == key for key in keys)
    assert all(is_folder_name(name) for _, name in entries)
    assert reference_table()["names"] == dict(entries)


def test_the_generator_names_what_the_hive_logs_carry(tmp_path: Path) -> None:
    """generate.main applies a dirty hive's logs before naming, so a log-carried name reaches names.json (ADR-0076)."""
    guid = "aaaaaaaa-0000-0000-0000-000000000005"
    hive = tmp_path / "SOFTWARE"
    for base, name in ((True, "Before Name"), (False, "After Name")):
        software = Key("ROOT")
        software.add("Microsoft").add("Windows").add("CurrentVersion").add("Explorer").add("FolderDescriptions").add("{" + guid + "}")
        software.add("Classes").add("CLSID").add("{" + guid + "}").values[""] = reg_sz(name)
        if base:
            hive.write_bytes(build_hive(software, dirty=True))
        else:
            (tmp_path / "SOFTWARE.LOG1").write_bytes(build_transaction_log(build_hive(software), sequence=2))
            (tmp_path / "SOFTWARE.LOG2").write_bytes(build_transaction_log(build_hive(software), sequence=3))
    output = tmp_path / "names.json"

    assert generate.main([str(hive), str(output), "--product", "Windows Test", "--build", "1.2.3.4"]) == 0

    document = json.loads(output.read_text(encoding="utf-8"))
    assert document["source"] == {"product": "Windows Test", "build": "1.2.3.4"}
    assert document["names"][guid] == "After Name"


def test_every_time_of_an_item_is_a_child_row_named_by_time_kind_and_a_zero_time_is_none(tmp_path: Path) -> None:
    """MTR-002: the key, the subkey and the folder's three times are one child each, with a null action; the parent holds none."""
    created = datetime(2024, 5, 6, 7, 8, 10, tzinfo=UTC)
    modified = datetime(2024, 5, 7, 8, 9, 12, tzinfo=UTC)
    root, bag = _bagmru()
    bag.values["0"] = (REG_BINARY, file_entry("DOCS", "Documents", modified=modified, created=created))  # no access time: 0
    bag.add("0", last_written=1_700_000_300)
    bag.values["1"] = (REG_BINARY, file_entry("NOTIMES", "no times"))  # no subkey, no folder times: only the key's last write

    context = _context(tmp_path)
    db_path = ShellBagRunner().run(context=context, tool_path=None, artifact_path=_write_hive(tmp_path, root))

    with closing(sqlite3.connect(db_path)) as conn:
        kinds = dict(
            conn.execute(
                "SELECT p.value_name, group_concat(r.time_kind) FROM shellbag_items AS p JOIN records AS r ON r.shellbag_item_id = p.id "
                "WHERE p.key_path = ? GROUP BY p.id ORDER BY r.time_kind",
                (NTUSER_BAGMRU,),
            )
        )
        assert conn.execute("SELECT DISTINCT action FROM records").fetchall() == [(None,)]
        parent_columns = {column[1] for column in conn.execute("PRAGMA table_info(shellbag_items)")}
    assert {value: sorted(text.split(",")) for value, text in kinds.items()} == {
        "0": ["created", "modified", "subkey_last_write", "timestamp"],
        "1": ["timestamp"],
    }
    assert parent_columns.isdisjoint({"timestamp", "subkey_last_write", "created", "modified", "accessed"})
    assert context.warnings == []


WINDOWS_11_HOME = "f874310e-b6b7-47dc-bc84-b9e6b38f5903"


def test_manual_json_holds_named_and_evidenced_entries_the_registry_table_lacks() -> None:
    """SHB-010: each hand-written entry has a lower-case GUID, a name and its evidence, and names.json does not hold the GUID."""
    entries = manual_entries()
    names = reference_table()["names"]

    assert set(entries) == {WINDOWS_11_HOME}
    for guid, entry in entries.items():
        assert str(uuid.UUID(guid)) == guid
        assert set(entry) == {"name", "evidence"}
        assert entry["name"].strip()
        assert entry["evidence"].strip()
        assert guid not in names
        assert guid.lower() not in DESCRIPTIONS
    assert is_folder_name(entries[WINDOWS_11_HOME]["name"])


def test_a_guid_in_both_files_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """SHB-010: the entry is removed from manual.json when names.json gains the name."""
    guid = next(iter(reference_table()["names"]))
    monkeypatch.setattr(shellbags, "manual_entries", lambda: {guid: {"name": "Other", "evidence": "x"}})

    with pytest.raises(ValueError, match=guid):
        _merged_names()


def test_the_generator_neither_reads_nor_writes_manual_json(tmp_path: Path) -> None:
    """SHB-010: rebuilding names.json keeps the hand-written entries (ADR-0083)."""
    before = MANUAL_PATH.read_bytes()
    software = Key("ROOT")
    software.add("Microsoft").add("Windows").add("CurrentVersion").add("Explorer").add("FolderDescriptions").add("{" + WINDOWS_11_HOME + "}")
    software.add("Classes").add("CLSID").add("{" + WINDOWS_11_HOME + "}").values[""] = reg_sz("Registry Name")
    hive = tmp_path / "SOFTWARE"
    hive.write_bytes(build_hive(software))
    output = tmp_path / "names.json"

    assert generate.main([str(hive), str(output), "--product", "Windows Test", "--build", "1"]) == 0

    assert MANUAL_PATH.read_bytes() == before
    assert json.loads(output.read_text(encoding="utf-8"))["names"][WINDOWS_11_HOME] == "Registry Name"


def test_the_windows_11_home_root_is_named_home_and_heads_the_named_path(tmp_path: Path) -> None:
    """SHB-010: guid_name Home from the reference table, and named_path begins with it."""
    root, bag = _bagmru()
    bag.values["0"] = (REG_BINARY, root_folder(WINDOWS_11_HOME))
    home = bag.add("0")
    home.values["0"] = (REG_BINARY, file_entry("DOCS", "Docs"))

    _, rows = _run(tmp_path, _write_hive(tmp_path, root))

    by_value = _by_value(rows)
    assert (by_value["", "0"]["guid_name"], by_value["", "0"]["guid_name_source"]) == ("Home", SOURCE_REFERENCE)
    assert by_value["", "0"]["named_path"] == "Home"
    assert by_value["0", "0"]["named_path"] == "Home\\Docs"
    assert by_value["0", "0"]["path"] == "{" + WINDOWS_11_HOME + "}\\Docs"
    assert table_name("{" + WINDOWS_11_HOME.upper() + "}") == ("Home", SOURCE_REFERENCE)


# --------------------------------------------------------------------------------------------------------------------
# SBL-001 to SBL-006: a single .LOG1 or .LOG2 (ADR-0199)


def _old_and_new() -> tuple[Key, Key]:
    """Two BagMRU trees: ``0`` in both, ``1`` only in the second (what a log carries)."""
    old, old_bag = _bagmru()
    old_bag.values["0"] = (REG_BINARY, root_folder(THIS_PC))
    new, new_bag = _bagmru()
    new_bag.values["0"] = (REG_BINARY, root_folder(THIS_PC))
    new_bag.values["1"] = (REG_BINARY, root_folder("59031a47-3f72-44a7-89c5-5595fe6b30ee"))
    return old, new


def _names(rows: list[dict[str, object]]) -> list[object]:
    return sorted(row["value_name"] for row in rows)


def _failed(context: RunContext) -> bool:
    return any(warning.startswith("W_SHELLBAG_LOG_RECOVERY_FAILED") for warning in context.warnings)


@pytest.mark.parametrize("suffix", [".LOG1", ".LOG2"])
def test_sbl_001_a_dirty_hive_replays_its_only_numbered_log(tmp_path: Path, suffix: str) -> None:
    old, new = _old_and_new()
    directory = _write_hive(tmp_path, old, dirty=True)
    (directory / f"NTUSER.DAT{suffix}").write_bytes(build_transaction_log(build_hive(new), sequence=2))

    context, rows = _run(tmp_path, directory)

    assert _names(rows) == ["0", "1"]
    assert context.warnings == []


def test_sbl_002_a_clean_hive_ignores_a_single_log_beside_it(tmp_path: Path) -> None:
    old, new = _old_and_new()
    directory = _write_hive(tmp_path, old)
    (directory / "NTUSER.DAT.LOG1").write_bytes(build_transaction_log(build_hive(new), sequence=2))

    context, rows = _run(tmp_path, directory)

    assert _names(rows) == ["0"]
    assert context.warnings == []


def test_sbl_003_a_dirty_hive_with_only_a_broken_log_is_read_as_it_is_with_a_warning(tmp_path: Path) -> None:
    old, _ = _old_and_new()
    directory = _write_hive(tmp_path, old, dirty=True)
    (directory / "NTUSER.DAT.LOG1").write_bytes(b"regf" + b"\xff" * 600)

    context, rows = _run(tmp_path, directory)

    assert _names(rows) == ["0"]
    assert _failed(context)


def test_sbl_004_a_valid_log_beside_two_broken_numbered_logs_and_a_bad_checksum_are_still_recovered(tmp_path: Path) -> None:
    old, new = _old_and_new()
    directory = _write_hive(tmp_path, old, dirty=True)
    (directory / "NTUSER.DAT.LOG").write_bytes(build_transaction_log(build_hive(new), sequence=2))
    (directory / "NTUSER.DAT.LOG1").write_bytes(b"regf" + b"\xff" * 600)
    (directory / "NTUSER.DAT.LOG2").write_bytes(b"regf" + b"\xff" * 600)

    context, rows = _run(tmp_path, directory)

    assert _names(rows) == ["0", "1"]
    assert context.warnings == []

    # The two sequence numbers agree and only the header checksum is wrong: yarp still calls the hive dirty.
    bad = bytearray(build_hive(old))
    bad[508:512] = b"\xde\xad\xbe\xef"
    both = tmp_path / "both"
    both.mkdir()
    (both / "NTUSER.DAT").write_bytes(bytes(bad))
    (both / "NTUSER.DAT.LOG1").write_bytes(build_transaction_log(build_hive(new), sequence=2))
    (both / "NTUSER.DAT.LOG2").write_bytes(build_transaction_log(build_hive(new), sequence=3))
    context, rows = _run(tmp_path / "run-both", both)
    assert _names(rows) == ["0", "1"]


def test_sbl_005_a_failed_numbered_log_gives_way_to_a_log_replayed_on_a_hive_opened_afresh(tmp_path: Path) -> None:
    old, new = _old_and_new()
    updated = build_hive(new)
    broken_page = bytearray(updated)
    broken_page[4096:4100] = b"xxxx"  # the first hive bin's signature: a page that fails when it is applied
    for name, numbered in (("junk", b"regf" + b"\xff" * 600), ("midway", build_transaction_log(bytes(broken_page), sequence=2))):
        (tmp_path / name).mkdir()
        directory = _write_hive(tmp_path / name, old, dirty=True)
        (directory / "NTUSER.DAT.LOG").write_bytes(build_transaction_log(updated, sequence=2))
        (directory / "NTUSER.DAT.LOG1").write_bytes(numbered)

        context, rows = _run(tmp_path / f"run-{name}", directory)

        assert _names(rows) == ["0", "1"], name
        assert context.warnings == [], name


def test_sbl_005_a_numbered_log_that_cannot_be_read_or_applies_no_entry_gives_way_to_the_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old, new = _old_and_new()
    updated = build_hive(new)
    unhashed = bytearray(build_transaction_log(updated, sequence=2))
    unhashed[512 + 24] ^= 0xFF  # the first entry's hash: yarp applies nothing and returns normally
    cases = {"unreadable": build_transaction_log(updated, sequence=2), "unhashed": bytes(unhashed)}
    real_read = Path.read_bytes

    def read(self: Path) -> bytes:
        if self.name == "NTUSER.DAT.LOG1" and "unreadable" in str(self):
            raise PermissionError(self.name)
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", read)
    for name, numbered in cases.items():
        (tmp_path / name).mkdir()
        directory = _write_hive(tmp_path / name, old, dirty=True)
        (directory / "NTUSER.DAT.LOG1").write_bytes(numbered)
        alone, _ = _run(tmp_path / f"alone-{name}", directory)
        assert _failed(alone), name
        (directory / "NTUSER.DAT.LOG").write_bytes(build_transaction_log(updated, sequence=2))

        context, rows = _run(tmp_path / f"run-{name}", directory)

        assert _names(rows) == ["0", "1"], name
        assert context.warnings == [], name


def test_sbl_005_a_log_that_applies_no_entry_is_no_recovery_either(tmp_path: Path) -> None:
    old, new = _old_and_new()
    unhashed = bytearray(build_transaction_log(build_hive(new), sequence=2))
    unhashed[512 + 24] ^= 0xFF
    directory = _write_hive(tmp_path, old, dirty=True)
    (directory / "NTUSER.DAT.LOG").write_bytes(bytes(unhashed))
    (directory / "NTUSER.DAT.LOG1").write_bytes(b"regf" + b"\xff" * 600)

    context, rows = _run(tmp_path / "run", directory)

    assert _names(rows) == ["0"]
    assert _failed(context)


def test_sbl_006_the_runner_version_is_8() -> None:
    assert ShellBagRunner.runner_version == 8


def test_ykn_004_a_key_name_yarp_rejects_under_a_bagmru_is_an_unreadable_hive_not_a_crash(tmp_path: Path) -> None:
    """ADR-0241: yarp rejects a key name holding ``\\``; the walk stops there as for any other key it cannot read."""
    root, _ = _bagmru()
    shell = root
    for part in NTUSER_BAGMRU.split("\\")[:-1]:
        shell = next(key for key in shell.subkeys if key.name == part)
    shell.add("Bad\\Name")  # a sibling of BagMRU: finding BagMRU lists it
    context, rows = _run(tmp_path, _write_hive(tmp_path, root))
    assert rows == []
    assert any(warning.startswith("W_SHELLBAG_HIVE_UNREADABLE") for warning in context.warnings), context.warnings
