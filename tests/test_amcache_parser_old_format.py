# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The old layout of AmcacheParser's file-entry CSVs, against docs/design/10 10.3「旧形式のCSVの列」 (14.94, AMO-001 to AMO-006)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING

from atoami.runners.registry.amcache_parser import AmcacheParserChildTableRunner
from atoami.runners.time_kind_meanings import TIME_KIND_MEANINGS
from tests.test_amcache_runner import FILE_ENTRIES, _details, _file_csv, _parents, _run
from tests.tool_output import amcache_csv_text, amcache_file_entry_row

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

#: The headers of an unassociated CSV of AmcacheParser's old writer, in its order; the associated one orders them differently.
OLD_HEADERS = [
    "ProgramName",
    "ProgramID",
    "VolumeID",
    "VolumeIDLastWriteTimestamp",
    "FileID",
    "FileIDLastWriteTimestamp",
    "SHA1",
    "FullPath",
    "FileExtension",
    "MFTEntryNumber",
    "MFTSequenceNumber",
    "FileSize",
    "FileVersionString",
    "FileVersionNumber",
    "FileDescription",
    "SizeOfImage",
    "PEHeaderHash",
    "PEHeaderChecksum",
    "BinProductVersion",
    "BinFileVersion",
    "LinkerVersion",
    "BinaryType",
    "IsLocal",
    "GuessProgramID",
    "Created",
    "LastModified",
    "LastModifiedStore",
    "LinkDate",
    "LanguageID",
    "ProductName",
    "CompanyName",
    "SwitchBackContext",
]
TIMES = ("FileIDLastWriteTimestamp", "VolumeIDLastWriteTimestamp", "LastModified", "Created", "LastModifiedStore", "LinkDate")


def _old(**cells: str) -> dict[str, str]:
    return {**dict.fromkeys(OLD_HEADERS, ""), **cells}


def _full_row() -> dict[str, str]:
    times = {name: f"2020-01-0{index} 00:00:00.0000000+00:00" for index, name in enumerate(TIMES, start=1)}
    return _old(
        ProgramName="VMware Tools",
        ProgramID="0000e2ce",
        VolumeID="a7f6108c",
        FileID="100001514e",
        SHA1="ab" * 20,
        FullPath="C:\\a.exe",
        FileExtension=".exe",
        MFTEntryNumber="86350",
        MFTSequenceNumber="1",
        FileSize="10",
        FileVersionString="1.2",
        FileVersionNumber="1.2.0",
        FileDescription="desc",
        SizeOfImage="20",
        PEHeaderHash="hash",
        PEHeaderChecksum="30",
        BinProductVersion="0",
        BinFileVersion=str(2**64 - 1),
        LinkerVersion="0",
        BinaryType="0",
        IsLocal="0",
        GuessProgramID="0",
        LanguageID="1033",
        ProductName="product",
        CompanyName="Vendor Inc.",
        SwitchBackContext="7",
        **times,
    )


def test_amo_001_002_the_old_layout_fills_the_declared_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    associated = dict(reversed(list(_full_row().items())))
    only_key_time = _old(FileIDLastWriteTimestamp="2020-02-01 00:00:00.0000000+00:00", FileID="200004f06")
    csvs = {"UnassociatedFileEntries": amcache_csv_text([_full_row(), only_key_time]), "AssociatedFileEntries": amcache_csv_text([associated])}
    context, db_path, _ = _run(tmp_path, monkeypatch, FILE_ENTRIES, csvs)

    first, second, third = _parents(db_path, FILE_ENTRIES)
    assert (first["is_associated"], second["is_associated"], third["is_associated"]) == (0, 0, 1)
    for row in (first, third):
        assert (row["application_name"], row["program_id"], row["key_name"]) == ("VMware Tools", "0000e2ce", "100001514e")
        assert (row["size"], row["publisher"], row["version"], row["description"], row["language"]) == (10, "Vendor Inc.", "1.2", "desc", 1033)
        assert (row["full_path"], row["file_extension"], row["product_name"], row["volume_id"]) == ("C:\\a.exe", "exe", "product", "a7f6108c")
        assert (row["mft_entry_number"], row["mft_sequence_number"], row["pe_header_checksum"]) == (86350, 1, 30)
        assert (row["name"], row["binary_type"], row["bin_file_version"], row["bin_product_version"]) == (None, None, None, None)
        assert _details(row) == {}
    assert not [warning for warning in context.warnings if "W_AMCACHE_UNDECLARED_COLUMN" in warning]
    every_time = sorted(
        ["file_key_last_write_timestamp", "link_date", "volume_id_last_write_timestamp", "last_modified", "created", "last_modified_store"]
    )
    # By parent id: each CSV counts its ``row_index`` from 0.
    with closing(sqlite3.connect(db_path)) as conn:
        query = "SELECT time_kind FROM records WHERE amcache_file_entry_id = ? ORDER BY time_kind"
        kinds = [[kind for (kind,) in conn.execute(query, (row["id"],))] for row in (first, second, third)]
    assert kinds == [every_time, ["file_key_last_write_timestamp"], every_time]
    assert set(every_time) <= set(TIME_KIND_MEANINGS[FILE_ENTRIES])


def test_amo_003_004_zero_is_null_only_where_no_real_value_is_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    valued = _old(FileIDLastWriteTimestamp="2020-02-01 00:00:00.0000000+00:00", BinaryType="6", BinProductVersion="5", LinkerVersion="14")
    all_zero = {**valued, "BinaryType": "0", "BinFileVersion": "0", "BinProductVersion": "0", "LinkerVersion": "0"}
    csvs = {"UnassociatedFileEntries": amcache_csv_text([_full_row(), valued, all_zero])}
    _, db_path, _ = _run(tmp_path, monkeypatch, FILE_ENTRIES, csvs)

    zero, value, zeros = _parents(db_path, FILE_ENTRIES)
    assert [zeros[name] for name in ("old_binary_type", "old_bin_file_version", "old_bin_product_version", "linker_version")] == [None] * 4
    assert (zero["old_binary_type"], zero["linker_version"], zero["old_bin_product_version"]) == (None, None, None)
    assert (zero["is_local"], zero["guess_program_id"]) == (0, 0)
    assert zero["old_bin_file_version"] == str(2**64 - 1)
    assert (value["old_binary_type"], value["linker_version"], value["old_bin_product_version"]) == (6, 14, "5")


def test_amo_005_the_current_layout_keeps_its_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = amcache_file_entry_row(BinaryType="pe64_amd64", BinFileVersion="0", BinProductVersion="1.0")
    _, db_path, _ = _run(tmp_path, monkeypatch, FILE_ENTRIES, {"UnassociatedFileEntries": _file_csv(row)})

    (parent,) = _parents(db_path, FILE_ENTRIES)
    assert (parent["binary_type"], parent["bin_file_version"], parent["bin_product_version"]) == ("pe64_amd64", "0", "1.0")
    assert (parent["old_binary_type"], parent["volume_id"], parent["mft_entry_number"], parent["is_local"]) == (None, None, None, None)


def test_amo_006_a_store_without_the_new_columns_is_rebuilt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A run that completed with the version before these columns is rerun by the scheduler because the two differ (ADR-0060).
    assert AmcacheParserChildTableRunner.runner_version > 2
    csvs = {"UnassociatedFileEntries": amcache_csv_text([_full_row()])}
    _, db_path, _ = _run(tmp_path, monkeypatch, FILE_ENTRIES, csvs)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("ALTER TABLE amcache_file_entries DROP COLUMN volume_id")
        conn.commit()
    _run(tmp_path, monkeypatch, FILE_ENTRIES, csvs)

    assert _parents(db_path, FILE_ENTRIES)[0]["volume_id"] == "a7f6108c"
