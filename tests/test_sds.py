# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ``$SDS`` reader and the ``ntfs_security_descriptors`` / ``ntfs_security_aces`` runners (docs/design/14-quality-and-ops.md 14.12, SDS-001 to SDS-030).

The ``$SDS`` streams are synthetic (``tests/synthetic_sds.py``), whose builder computes the hash itself.
"""

from __future__ import annotations

import json
import sqlite3
import struct
import uuid
from typing import TYPE_CHECKING

import pytest

from atoami.runners.base import RunContext
from atoami.runners.disk.sds import SdsAceRunner, SdsDescriptorRunner, SdsReader, format_sid
from atoami.vocabulary import ArtifactType
from tests.synthetic_sds import (
    ADMINISTRATORS,
    ALLOWED,
    ALLOWED_CALLBACK,
    ALLOWED_OBJECT,
    AUDIT,
    BLOCK,
    DACL_PRESENT,
    DENIED,
    EVERYONE,
    MANDATORY_LABEL,
    SACL_PRESENT,
    SELF_RELATIVE,
    SYSTEM,
    SdsBuilder,
    ace,
    acl,
    descriptor,
    object_ace,
    sds_hash,
    sid,
)

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.runners.base import BaseRunner

READ_DATA, WRITE_DATA, EXECUTE = 0x1, 0x2, 0x20
FULL_CONTROL = 0x001F01FF
SIMPLE = descriptor(dacl=acl(ace(ALLOWED, 0, FULL_CONTROL, SYSTEM)))


def stream(tmp_path: Path, data: bytes) -> Path:
    path = tmp_path / "$SDS"
    path.write_bytes(data)
    return path


def read_sds(path: Path) -> tuple[list, int]:
    reader = SdsReader(path)
    entries = list(reader.entries())
    return entries, reader.unreadable


def run(
    runner_class: type[BaseRunner], tmp_path: Path, data: bytes | None, *, capability: str = "ntfs_security_descriptors"
) -> tuple[list[dict], RunContext]:
    artifact = tmp_path / "ntfs"
    artifact.mkdir(parents=True, exist_ok=True)
    if data is not None:
        (artifact / "$SDS").write_bytes(data)
    context = RunContext(
        host_id="host-1",
        artifact_id="ntfs_metadata_dir-001",
        artifact_type=ArtifactType.NTFS_METADATA_DIR,
        capability=capability,
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )
    database = runner_class().run(context=context, tool_path=tmp_path, artifact_path=artifact)
    conn = sqlite3.connect(database)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM records ORDER BY id")], context
    finally:
        conn.close()


def security_rows(tmp_path: Path, builder: SdsBuilder) -> list[dict]:
    return run(SdsDescriptorRunner, tmp_path, builder.build())[0]


def ace_rows(tmp_path: Path, builder: SdsBuilder) -> list[dict]:
    return run(SdsAceRunner, tmp_path, builder.build(), capability="ntfs_security_aces")[0]


def single_ace(tmp_path: Path, packed: bytes, *, acl_name: str = "DACL") -> dict:
    """The one ACE row of a descriptor whose only ACL holds ``packed``."""
    builder = SdsBuilder()
    builder.add(256, descriptor(sacl=acl(packed)) if acl_name == "SACL" else descriptor(dacl=acl(packed)))
    (row,) = ace_rows(tmp_path, builder)
    return row


class TestLayout:
    """SDS-001."""

    def test_primary_and_mirror_are_one_entry(self, tmp_path):
        builder = SdsBuilder()
        first = builder.add(256, SIMPLE)
        second = builder.add(257, SIMPLE)

        entries, unreadable = read_sds(stream(tmp_path, builder.build()))

        assert [(entry.security_id, entry.offset, entry.mirror) for entry in entries] == [(256, first, False), (257, second, False)]
        assert unreadable == 0
        assert second == 16 * ((20 + len(SIMPLE) + 15) // 16)

    def test_entry_that_fills_its_block_and_a_second_pair_of_blocks(self, tmp_path):
        builder = SdsBuilder()
        builder.add(256, SIMPLE)
        last = builder.add(257, SIMPLE, fill_block=True)
        later = builder.add(258, SIMPLE)

        entries, unreadable = read_sds(stream(tmp_path, builder.build()))

        assert later == 2 * BLOCK
        assert [entry.security_id for entry in entries] == [256, 257, 258]
        assert [entry.offset for entry in entries][1:] == [last, later]

    def test_bytes_that_do_not_point_at_themselves_are_not_entries(self, tmp_path):
        builder = SdsBuilder()
        builder.add(256, SIMPLE)
        data = bytearray(builder.build(with_mirror=False))
        entry = bytes(data[: 20 + len(SIMPLE)])
        # A copy of a valid entry at a place its header does not name.
        data[0x1000 : 0x1000 + len(entry)] = entry
        # A header that names itself but is too short to hold a descriptor header.
        data[0x2000:0x2014] = struct.pack("<IIQI", 0, 300, 0x2000, 30)
        # A header that names itself and runs past the end of the file.
        end = len(data) - 32
        data[end : end + 20] = struct.pack("<IIQI", 0, 301, end, 4096)

        entries, unreadable = read_sds(stream(tmp_path, bytes(data)))

        assert [entry.security_id for entry in entries] == [256]
        assert unreadable == 0

    def test_a_mirror_header_names_the_primary_position_not_its_own(self, tmp_path):
        builder = SdsBuilder()
        position = builder.add(256, SIMPLE)
        data = builder.build()
        (_hash, _id, named, _length) = struct.unpack_from("<IIQI", data, BLOCK + position)

        assert named == position


class TestBlocks:
    """SDS-001: entries do not cross a block, and the stream is read one pair of blocks at a time."""

    @staticmethod
    def entry_bytes(security_id: int, position: int, body: bytes) -> bytes:
        return struct.pack("<IIQI", sds_hash(body), security_id, position, 20 + len(body)) + body

    def test_an_entry_that_crosses_the_end_of_its_block_is_not_an_entry(self, tmp_path):
        data = bytearray(2 * BLOCK)
        position = BLOCK - 32
        entry = self.entry_bytes(300, position, SIMPLE)
        assert position + len(entry) > BLOCK
        data[position : position + len(entry)] = entry
        data[BLOCK + position : BLOCK + position + len(entry)] = entry

        entries, unreadable = read_sds(stream(tmp_path, bytes(data)))

        assert (entries, unreadable) == ([], 0)

    def test_a_mirror_copy_that_crosses_the_end_of_its_block_leaves_the_primary(self, tmp_path):
        data = bytearray(2 * BLOCK)
        entry = self.entry_bytes(300, 0, SIMPLE)
        data[: len(entry)] = entry
        # The mirror copy of a different entry sits too close to the end of the mirror block to fit.
        late = BLOCK - 32
        crossing = self.entry_bytes(301, late, SIMPLE)
        data[BLOCK + late : BLOCK + late + len(crossing)] = crossing

        entries, unreadable = read_sds(stream(tmp_path, bytes(data)))

        assert [(found.security_id, found.mirror) for found in entries] == [(300, False)]
        assert unreadable == 0

    def test_no_read_is_larger_than_a_pair_of_blocks(self, tmp_path, monkeypatch):
        builder = SdsBuilder()
        for index in range(3):
            builder.add(256 + index, SIMPLE, new_block=True)
        path = stream(tmp_path, builder.build())
        sizes = []
        real_open = type(path).open

        def recording_open(self, *args: object, **kwargs: object) -> object:
            handle = real_open(self, *args, **kwargs)
            read = handle.read
            handle.read = lambda size=-1: (sizes.append(size), read(size))[1]
            return handle

        monkeypatch.setattr(type(path), "open", recording_open)

        entries, _unreadable = read_sds(path)

        assert [entry.security_id for entry in entries] == [256, 257, 258]
        assert sizes
        assert all(0 < size <= 2 * BLOCK for size in sizes)


class TestReadability:
    """SDS-002 and SDS-003."""

    def test_bad_primary_hash_falls_back_to_the_mirror(self, tmp_path):
        builder = SdsBuilder()
        position = builder.add(256, SIMPLE, hash_value=0x12345678, mirror_hash=None)
        builder.add(257, SIMPLE)

        rows, context = run(SdsDescriptorRunner, tmp_path, builder.build())

        assert [row["security_id"] for row in rows] == [256, 257]
        assert json.loads(rows[0]["details"]) == {"hash": f"{sds_hash(SIMPLE):08x}", "offset": position, "mirror": True}
        assert "mirror" not in json.loads(rows[1]["details"])
        assert context.warnings == []

    def test_both_copies_unreadable_is_counted_and_the_rest_continues(self, tmp_path):
        builder = SdsBuilder()
        builder.add(256, SIMPLE, hash_value=1, mirror_hash=2)
        builder.add(257, SIMPLE)

        rows, context = run(SdsDescriptorRunner, tmp_path, builder.build())

        assert [row["security_id"] for row in rows] == [257]
        assert [warning for warning in context.warnings if warning.startswith("W_SDS_DESCRIPTORS_UNREADABLE")] == [
            "W_SDS_DESCRIPTORS_UNREADABLE: 1 descriptor(s) of $SDS could not be read in the primary or the mirror"
        ]

    @pytest.mark.parametrize(
        "broken",
        [
            pytest.param(descriptor(dacl=acl(ace(ALLOWED, 0, 1, SYSTEM)), revision=2), id="revision-2"),
            pytest.param(SIMPLE[:4] + struct.pack("<I", 0x1000) + SIMPLE[8:], id="owner-beyond-the-descriptor"),
            pytest.param(SIMPLE[:8] + struct.pack("<I", 0x1000) + SIMPLE[12:], id="group-beyond-the-descriptor"),
            pytest.param(SIMPLE[:16] + struct.pack("<I", 0x1000) + SIMPLE[20:], id="dacl-beyond-the-descriptor"),
            pytest.param(descriptor(owner=None, group=None, dacl=acl(ace(ALLOWED, 0, 1, SYSTEM))[:-6]), id="ace-runs-past-the-descriptor"),
            pytest.param(SIMPLE[:24] + struct.pack("<H", 200) + SIMPLE[26:], id="more-aces-than-the-descriptor-holds"),
            pytest.param(descriptor(dacl=acl(ace(ALLOWED, 0, 1, SYSTEM)[:2] + struct.pack("<H", 2) + bytes(12))), id="ace-smaller-than-its-header"),
            pytest.param(descriptor(owner=bytes([1, 200]) + bytes(6)), id="sid-longer-than-the-descriptor"),
            pytest.param(SIMPLE[:22] + struct.pack("<H", 12) + SIMPLE[24:], id="ace-past-the-declared-end-of-its-acl"),
            pytest.param(SIMPLE[:22] + struct.pack("<H", 4) + SIMPLE[24:], id="acl-smaller-than-its-header"),
            pytest.param(SIMPLE[:22] + struct.pack("<H", 0x1000) + SIMPLE[24:], id="acl-longer-than-the-descriptor"),
        ],
    )
    def test_a_descriptor_whose_positions_do_not_fit_is_not_read(self, tmp_path, broken):
        builder = SdsBuilder()
        builder.add(256, broken)

        rows, context = run(SdsDescriptorRunner, tmp_path, builder.build())

        assert rows == []
        assert len([warning for warning in context.warnings if warning.startswith("W_SDS_DESCRIPTORS_UNREADABLE")]) == 1

    def test_same_security_id_at_two_positions_gives_two_rows(self, tmp_path):
        builder = SdsBuilder()
        builder.add(256, SIMPLE)
        builder.add(256, descriptor(owner=ADMINISTRATORS, dacl=acl(ace(ALLOWED, 0, 1, EVERYONE))))

        rows, context = run(SdsDescriptorRunner, tmp_path, builder.build())

        assert len(rows) == 1
        assert any("W_STORE_DUPLICATE_RECORDS" in warning for warning in context.warnings)


class TestSecurityDescriptors:
    """SDS-010 and SDS-011."""

    def test_row_of_a_descriptor_with_both_acls(self, tmp_path):
        builder = SdsBuilder()
        position = builder.add(
            264,
            descriptor(
                dacl=acl(ace(ALLOWED, 0, FULL_CONTROL, SYSTEM), ace(DENIED, 0, WRITE_DATA, EVERYONE), ace(ALLOWED, 0, READ_DATA, ADMINISTRATORS)),
                sacl=acl(ace(MANDATORY_LABEL, 0, 1, sid(16, 12288))),
            ),
        )

        (row,) = security_rows(tmp_path, builder)

        assert row["security_id"] == 264
        assert row["owner_sid"] == "S-1-5-18"
        assert row["group_sid"] == "S-1-5-32-544"
        assert row["control_flags"] == "DaclPresent|SaclPresent|SelfRelative"
        assert (row["dacl_ace_count"], row["dacl_ace_types"]) == (3, "AccessAllowed|AccessDenied")
        assert (row["sacl_ace_count"], row["sacl_ace_types"]) == (1, "SystemMandatoryLabel")
        assert row["action"] is None
        assert json.loads(row["details"]) == {"hash": f"{sds_hash(descriptor_of(builder, position)):08x}", "offset": position}

    def test_without_owner_group_or_acls(self, tmp_path):
        builder = SdsBuilder()
        builder.add(256, descriptor(owner=None, group=None))

        (row,) = security_rows(tmp_path, builder)

        assert row["owner_sid"] is None
        assert row["group_sid"] is None
        assert row["control_flags"] == "SelfRelative"
        assert (row["dacl_ace_count"], row["dacl_ace_types"]) == (None, None)
        assert (row["sacl_ace_count"], row["sacl_ace_types"]) == (None, None)

    def test_absent_dacl_is_not_an_empty_dacl(self, tmp_path):
        builder = SdsBuilder()
        # DaclPresent without a DACL: everything is allowed. A present DACL with no ACE: everything is denied.
        builder.add(256, descriptor(control=SELF_RELATIVE | DACL_PRESENT))
        builder.add(257, descriptor(dacl=acl()))
        builder.add(258, descriptor(control=SELF_RELATIVE | SACL_PRESENT, sacl=None))

        rows = security_rows(tmp_path, builder)

        assert [(row["dacl_ace_count"], row["dacl_ace_types"], row["sacl_ace_count"]) for row in rows] == [
            (None, None, None),
            (0, None, None),
            (None, None, None),
        ]

    def test_ace_types_are_a_set_in_value_order(self, tmp_path):
        builder = SdsBuilder()
        builder.add(
            256, descriptor(dacl=acl(ace(DENIED, 0, 1, SYSTEM), ace(ALLOWED, 0, 1, SYSTEM), ace(0x16, 0, 1, SYSTEM), ace(DENIED, 0, 2, SYSTEM)))
        )

        (row,) = security_rows(tmp_path, builder)

        assert row["dacl_ace_count"] == 4
        assert row["dacl_ace_types"] == "AccessAllowed|AccessDenied|0x16"

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (sid(5, 18), "S-1-5-18"),
            (sid(5, 32, 544), "S-1-5-32-544"),
            (sid(5), "S-1-5"),
            (sid(1, 0), "S-1-1-0"),
            (sid(16, 12288), "S-1-16-12288"),
            (sid(2**32 - 1, 7), "S-1-4294967295-7"),
            (sid(2**32, 7), "S-1-0x000100000000-7"),
            (sid(5, 21, 1, 2, 3, 1001), "S-1-5-21-1-2-3-1001"),
        ],
    )
    def test_sid_notation(self, raw, expected):
        assert format_sid(raw) == expected

    def test_sid_notation_reaches_the_row(self, tmp_path):
        builder = SdsBuilder()
        builder.add(256, descriptor(owner=sid(2**32 + 5, 1), group=sid(5)))

        (row,) = security_rows(tmp_path, builder)

        assert (row["owner_sid"], row["group_sid"]) == ("S-1-0x000100000005-1", "S-1-5")


def descriptor_of(builder: SdsBuilder, position: int) -> bytes:
    """The descriptor bytes the builder wrote for the entry at ``position``."""
    data = builder.build()
    (_hash, _id, _position, length) = struct.unpack_from("<IIQI", data, position)
    return data[position + 20 : position + length]


class TestSecurityAces:
    """SDS-020."""

    def test_order_and_identity_of_the_aces(self, tmp_path):
        builder = SdsBuilder()
        builder.add(
            256,
            descriptor(
                dacl=acl(
                    ace(DENIED, 0x10, WRITE_DATA, EVERYONE), ace(ALLOWED, 0x03, FULL_CONTROL, SYSTEM), ace(ALLOWED, 0, READ_DATA, ADMINISTRATORS)
                ),
                sacl=acl(ace(AUDIT, 0xC0, 0x1, EVERYONE), ace(MANDATORY_LABEL, 0, 0x1, sid(16, 12288))),
            ),
        )
        builder.add(257, SIMPLE)

        rows = ace_rows(tmp_path, builder)

        assert [(row["security_id"], row["acl"], row["ace_index"], row["ace_type"], row["sid"]) for row in rows] == [
            (256, "DACL", 0, "AccessDenied", "S-1-1-0"),
            (256, "DACL", 1, "AccessAllowed", "S-1-5-18"),
            (256, "DACL", 2, "AccessAllowed", "S-1-5-32-544"),
            (256, "SACL", 0, "SystemAudit", "S-1-1-0"),
            (256, "SACL", 1, "SystemMandatoryLabel", "S-1-16-12288"),
            (257, "DACL", 0, "AccessAllowed", "S-1-5-18"),
        ]
        assert rows[0]["ace_flags"] == "Inherited"
        assert rows[1]["ace_flags"] == "ObjectInherit|ContainerInherit"
        assert rows[2]["ace_flags"] is None
        assert rows[3]["ace_flags"] == "SuccessfulAccess|FailedAccess"
        assert all(row["action"] is None and row["details"] == "{}" for row in rows)

    def test_object_ace_keeps_its_guids_in_details(self, tmp_path):
        both = (uuid.UUID("bf967aba-0de6-11d0-a285-00aa003049e2"), uuid.UUID("4c164200-20c0-11d0-a768-00aa006e0529"))
        row = single_ace(tmp_path, object_ace(ALLOWED_OBJECT, 0, 0x100, EVERYONE, object_type=both[0], inherited=both[1]))
        assert row["ace_type"] == "AccessAllowedObject"
        assert row["sid"] == "S-1-1-0"
        assert json.loads(row["details"]) == {"object_type": str(both[0]), "inherited_object_type": str(both[1])}

        only_inherited = single_ace(tmp_path / "b", object_ace(ALLOWED_OBJECT, 0, 0x100, EVERYONE, inherited=both[1]))
        assert json.loads(only_inherited["details"]) == {"inherited_object_type": str(both[1])}
        assert only_inherited["sid"] == "S-1-1-0"

        neither = single_ace(tmp_path / "c", object_ace(ALLOWED_OBJECT, 0, 0x100, EVERYONE))
        assert neither["details"] == "{}"

    def test_callback_ace_keeps_the_bytes_after_the_sid(self, tmp_path):
        condition = bytes.fromhex("61727469666163747800")
        row = single_ace(tmp_path, ace(ALLOWED_CALLBACK, 0, READ_DATA, EVERYONE, trailing=condition))

        assert row["ace_type"] == "AccessAllowedCallback"
        assert row["sid"] == "S-1-1-0"
        assert json.loads(row["details"]) == {"application_data": condition.hex()}

    def test_ace_of_an_unknown_type_is_named_in_hex(self, tmp_path):
        row = single_ace(tmp_path, ace(0x16, 0, READ_DATA, EVERYONE))

        assert row["ace_type"] == "0x16"
        assert row["access_mask"] is None
        assert row["sid"] is None
        assert json.loads(row["details"]) == {"application_data": (struct.pack("<I", READ_DATA) + EVERYONE).hex()}

    def test_sacl_aces_are_rows_too(self, tmp_path):
        row = single_ace(tmp_path, ace(AUDIT, 0x40, READ_DATA, EVERYONE), acl_name="SACL")

        assert (row["acl"], row["ace_type"], row["ace_flags"]) == ("SACL", "SystemAudit", "SuccessfulAccess")


class TestAccessMask:
    """SDS-021."""

    @pytest.mark.parametrize(
        ("mask", "expected"),
        [
            (
                FULL_CONTROL,
                (
                    "ReadData|WriteData|AppendData|ReadEa|WriteEa|Execute|DeleteChild|ReadAttributes|WriteAttributes"
                    "|Delete|ReadControl|WriteDac|WriteOwner|Synchronize"
                ),
            ),
            (0x001200A9, "ReadData|ReadEa|Execute|ReadAttributes|ReadControl|Synchronize"),
            (0x80000000, "GenericRead"),
            (0xE0000000, "GenericExecute|GenericWrite|GenericRead"),
            (0x10000000, "GenericAll"),
            (0x02000000, "MaximumAllowed"),
            (0x00000200, "0x00000200"),
            (0x00000201, "ReadData|0x00000200"),
            (0x00000000, None),
        ],
    )
    def test_bits_are_named_and_never_combined(self, tmp_path, mask, expected):
        row = single_ace(tmp_path, ace(ALLOWED, 0, mask, EVERYONE))

        assert row["access_mask"] == mask
        assert row["access_rights"] == expected

    @pytest.mark.parametrize(
        ("mask", "expected"),
        [(0x1, "NoWriteUp"), (0x3, "NoWriteUp|NoReadUp"), (0x7, "NoWriteUp|NoReadUp|NoExecuteUp"), (0x8, "0x00000008"), (0x0, None)],
    )
    def test_mandatory_label_has_its_own_names(self, tmp_path, mask, expected):
        row = single_ace(tmp_path, ace(MANDATORY_LABEL, 0, mask, sid(16, 12288)), acl_name="SACL")

        assert row["access_rights"] == expected

    def test_ace_flags_without_a_name_are_appended_in_hex(self, tmp_path):
        assert single_ace(tmp_path, ace(ALLOWED, 0x20, 1, EVERYONE))["ace_flags"] == "0x20"
        assert single_ace(tmp_path / "b", ace(ALLOWED, 0x31, 1, EVERYONE))["ace_flags"] == "ObjectInherit|Inherited|0x20"


class TestRunners:
    """SDS-030."""

    def test_rows_are_stored_with_their_source_and_a_rerun_replaces_them(self, tmp_path):
        builder = SdsBuilder()
        builder.add(256, SIMPLE)
        builder.add(257, descriptor(dacl=acl(ace(ALLOWED, 0, 1, EVERYONE), ace(DENIED, 0, 2, EVERYONE))))

        first, _ = run(SdsAceRunner, tmp_path, builder.build(), capability="ntfs_security_aces")
        second, _ = run(SdsAceRunner, tmp_path, builder.build(), capability="ntfs_security_aces")

        assert len(first) == len(second) == 3
        assert {row["_source"] for row in second} == {"atoami.runners.disk.sds.SdsAceRunner"}
        assert {row["_host_id"] for row in second} == {"host-1"}

    @pytest.mark.parametrize(
        ("runner_class", "capability"), [(SdsDescriptorRunner, "ntfs_security_descriptors"), (SdsAceRunner, "ntfs_security_aces")]
    )
    def test_missing_sds_completes_with_a_warning(self, tmp_path, runner_class, capability):
        rows, context = run(runner_class, tmp_path, None, capability=capability)

        assert rows == []
        assert any(warning.startswith("W_INPUT_OPTIONAL_FILE_MISSING") and "$SDS" in warning for warning in context.warnings)

    @pytest.mark.parametrize(
        ("runner_class", "capability"), [(SdsDescriptorRunner, "ntfs_security_descriptors"), (SdsAceRunner, "ntfs_security_aces")]
    )
    def test_missing_directory_is_an_input_error(self, tmp_path, runner_class, capability):
        context = RunContext(
            host_id="host-1",
            artifact_id="ntfs_metadata_dir-001",
            artifact_type=ArtifactType.NTFS_METADATA_DIR,
            capability=capability,
            output_dir=tmp_path / "out",
            export_normalized_json=False,
        )

        with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
            runner_class().run(context=context, tool_path=tmp_path, artifact_path=tmp_path / "absent")

    def test_the_runners_write_no_raw_output(self, tmp_path):
        builder = SdsBuilder()
        builder.add(256, SIMPLE)

        run(SdsDescriptorRunner, tmp_path, builder.build())

        assert not list((tmp_path / "out").rglob("raw"))

    def test_each_runner_reads_the_sds_itself(self):
        from atoami.runners.catalog import RUNNER_DISPATCH_TABLE  # noqa: PLC0415

        for runner_class in (SdsDescriptorRunner, SdsAceRunner):
            spec = RUNNER_DISPATCH_TABLE[f"{runner_class.__module__}.{runner_class.__qualname__}"]
            assert spec.raw_output_paths == ()
            assert runner_class.runner_version == 1
