# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The columns of the AmcacheParser CSVs each Amcache capability stores (docs/design/10-normalized-schema.md 10.3, ADR-0135).

One declaration serves the write side (``AmcacheParserRunner``, ``AmcacheParserChildTableRunner``) and the read side
(``schema.py``), so a column is named once. The column lists are those of AmcacheParser's own CSV writers.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Final

TEXT: Final = "text"
#: A file extension: TEXT without its one leading dot, an empty result null (ADR-0239).
EXTENSION: Final = "extension"
INTEGER: Final = "integer"
#: ``True`` / ``False`` stored as 1 / 0.
BOOL: Final = "bool"
#: A datetime, converted by the common rule; a child row of a pattern-B capability, two columns of a pattern-A one.
TIME: Final = "time"
#: ``MM-DD-YYYY`` as the registry holds it, stored as the text ``YYYY-MM-DD``. It has no time and no zone, so it is neither
#: a child row nor a time axis.
DATE: Final = "date"


@dataclass(frozen=True, slots=True)
class AmcacheColumn:
    """One column: its CSV header in each layout, its column name and the type its value is converted by."""

    #: The header in the CSV of the current layout; "" for a column only the old layout has.
    csv: str
    name: str
    kind: str
    #: The header in the CSV of the old layout (``Root\\File``, ADR-0266); None for a column that layout does not have.
    old_csv: str | None = None
    #: AmcacheParser writes 0 for a value the hive does not hold, and 0 is no real value of this column.
    zero_is_absent: bool = False


@dataclass(frozen=True, slots=True)
class AmcacheCsv:
    """One kind of CSV a capability reads: the file names AmcacheParser has used for it, newest first."""

    names: tuple[str, ...]
    #: The ``is_associated`` value of its rows; None for a capability that has no such column.
    is_associated: int | None = None


@dataclass(frozen=True, slots=True)
class AmcacheTable:
    """A capability's CSVs and columns."""

    capability: str
    csvs: tuple[AmcacheCsv, ...]
    columns: tuple[AmcacheColumn, ...]
    pattern_b: bool
    #: A header only the old layout writes; a CSV that has it is read by ``old_csv`` (docs/design/10 10.3「旧形式のCSVの列」).
    old_layout_header: str | None = None

    @property
    def time_columns(self) -> tuple[AmcacheColumn, ...]:
        return tuple(column for column in self.columns if column.kind == TIME)


def _columns(*specs: tuple[str, str, str]) -> tuple[AmcacheColumn, ...]:
    return tuple(AmcacheColumn(csv, name, kind) for csv, name, kind in specs)


def _with_old_layout(columns: tuple[AmcacheColumn, ...], headers: dict[str, str]) -> tuple[AmcacheColumn, ...]:
    """``columns`` with the old layout's header on those it shares, named by column name."""
    unknown = headers.keys() - {column.name for column in columns}
    if unknown:
        msg = f"no such column: {sorted(unknown)}"
        raise ValueError(msg)
    return tuple(replace(column, old_csv=headers.get(column.name)) for column in columns)


def _old_only(*specs: tuple[str, str, str]) -> tuple[AmcacheColumn, ...]:
    return tuple(AmcacheColumn("", name, kind, old_csv=header) for header, name, kind in specs)


def _absent_when_zero(columns: tuple[AmcacheColumn, ...], *names: str) -> tuple[AmcacheColumn, ...]:
    return tuple(replace(column, zero_is_absent=True) if column.name in names else column for column in columns)


#: The old layout's header of each column it shares with the current one (ADR-0266).
_OLD_FILE_HEADERS: Final = {
    "application_name": "ProgramName",
    "program_id": "ProgramID",
    "sha1": "SHA1",
    "full_path": "FullPath",
    "file_extension": "FileExtension",
    "product_name": "ProductName",
    "size": "FileSize",
    "version": "FileVersionString",
    "language": "LanguageID",
    "description": "FileDescription",
    "publisher": "CompanyName",
    "key_name": "FileID",
    "file_key_last_write_timestamp": "FileIDLastWriteTimestamp",
    "link_date": "LinkDate",
}


FILE_ENTRIES = AmcacheTable(
    capability="amcache_file_entries",
    csvs=(AmcacheCsv(("UnassociatedFileEntries",), is_associated=0), AmcacheCsv(("AssociatedFileEntries",), is_associated=1)),
    columns=_absent_when_zero(
        _with_old_layout(
            _columns(
                ("ApplicationName", "application_name", TEXT),
                ("ProgramId", "program_id", TEXT),
                ("SHA1", "sha1", TEXT),
                ("IsOsComponent", "is_os_component", BOOL),
                ("FullPath", "full_path", TEXT),
                ("Name", "name", TEXT),
                ("FileExtension", "file_extension", EXTENSION),
                ("ProductName", "product_name", TEXT),
                ("Size", "size", INTEGER),
                ("Version", "version", TEXT),
                ("ProductVersion", "product_version", TEXT),
                ("LongPathHash", "long_path_hash", TEXT),
                ("BinaryType", "binary_type", TEXT),
                ("IsPeFile", "is_pe_file", BOOL),
                ("BinFileVersion", "bin_file_version", TEXT),
                ("BinProductVersion", "bin_product_version", TEXT),
                ("Usn", "usn", INTEGER),
                ("Language", "language", INTEGER),
                ("Description", "description", TEXT),
                ("OriginalFileName", "original_file_name", TEXT),
                ("Publisher", "publisher", TEXT),
                ("Sha256", "sha256", TEXT),
                ("KeyName", "key_name", TEXT),
                ("AppxPackageFullName", "appx_package_full_name", TEXT),
                ("AppxPackageRelativeId", "appx_package_relative_id", TEXT),
                ("FileKeyLastWriteTimestamp", "file_key_last_write_timestamp", TIME),
                ("LinkDate", "link_date", TIME),
            ),
            _OLD_FILE_HEADERS,
        )
        + _old_only(
            ("VolumeID", "volume_id", TEXT),
            ("MFTEntryNumber", "mft_entry_number", INTEGER),
            ("MFTSequenceNumber", "mft_sequence_number", INTEGER),
            ("FileVersionNumber", "file_version_number", TEXT),
            ("SwitchBackContext", "switch_back_context", TEXT),
            ("SizeOfImage", "size_of_image", INTEGER),
            ("PEHeaderHash", "pe_header_hash", TEXT),
            ("PEHeaderChecksum", "pe_header_checksum", INTEGER),
            ("LinkerVersion", "linker_version", INTEGER),
            ("BinaryType", "old_binary_type", INTEGER),
            ("BinFileVersion", "old_bin_file_version", TEXT),
            ("BinProductVersion", "old_bin_product_version", TEXT),
            ("IsLocal", "is_local", INTEGER),
            ("GuessProgramID", "guess_program_id", INTEGER),
            ("VolumeIDLastWriteTimestamp", "volume_id_last_write_timestamp", TIME),
            ("LastModified", "last_modified", TIME),
            ("Created", "created", TIME),
            ("LastModifiedStore", "last_modified_store", TIME),
        ),
        "linker_version",
        "old_binary_type",
        "old_bin_file_version",
        "old_bin_product_version",
    ),
    old_layout_header="FileIDLastWriteTimestamp",
    pattern_b=True,
)

DRIVER_BINARIES = AmcacheTable(
    capability="amcache_driver_binaries",
    # Older builds ship the "DriveBinaries" typo; when both exist the correct name is read.
    csvs=(AmcacheCsv(("DriverBinaries", "DriveBinaries")),),
    columns=_columns(
        ("KeyName", "key_name", TEXT),
        ("DriverName", "driver_name", TEXT),
        ("DriverInBox", "driver_in_box", BOOL),
        ("DriverIsKernelMode", "driver_is_kernel_mode", BOOL),
        ("DriverSigned", "driver_signed", BOOL),
        ("DriverCheckSum", "driver_check_sum", INTEGER),
        ("DriverCompany", "driver_company", TEXT),
        ("DriverId", "driver_id", TEXT),
        ("DriverPackageStrongName", "driver_package_strong_name", TEXT),
        ("DriverType", "driver_type", TEXT),
        ("DriverVersion", "driver_version", TEXT),
        ("ImageSize", "image_size", INTEGER),
        ("Inf", "inf", TEXT),
        ("Product", "product", TEXT),
        ("ProductVersion", "product_version", TEXT),
        ("Service", "service", TEXT),
        ("WdfVersion", "wdf_version", TEXT),
        ("KeyLastWriteTimestamp", "key_last_write_timestamp", TIME),
        ("DriverTimeStamp", "driver_time_stamp", TIME),
        ("DriverLastWriteTime", "driver_last_write_time", TIME),
    ),
    pattern_b=True,
)

DEVICE_CONTAINERS = AmcacheTable(
    capability="amcache_device_containers",
    csvs=(AmcacheCsv(("DeviceContainers",)),),
    columns=_columns(
        ("KeyName", "key_name", TEXT),
        ("KeyLastWriteTimestamp", "key_last_write_timestamp", TIME),
        ("Categories", "categories", TEXT),
        ("DiscoveryMethod", "discovery_method", TEXT),
        ("FriendlyName", "friendly_name", TEXT),
        ("Icon", "icon", TEXT),
        ("IsActive", "is_active", BOOL),
        ("IsConnected", "is_connected", BOOL),
        ("IsMachineContainer", "is_machine_container", BOOL),
        ("IsNetworked", "is_networked", BOOL),
        ("IsPaired", "is_paired", BOOL),
        ("Manufacturer", "manufacturer", TEXT),
        ("ModelId", "model_id", TEXT),
        ("ModelName", "model_name", TEXT),
        ("ModelNumber", "model_number", TEXT),
        ("PrimaryCategory", "primary_category", TEXT),
        ("State", "state", TEXT),
    ),
    pattern_b=False,
)

DEVICE_PNPS = AmcacheTable(
    capability="amcache_device_pnps",
    csvs=(AmcacheCsv(("DevicePnps",)),),
    columns=_columns(
        ("KeyName", "key_name", TEXT),
        ("KeyLastWriteTimestamp", "key_last_write_timestamp", TIME),
        ("BusReportedDescription", "bus_reported_description", TEXT),
        ("Class", "class", TEXT),
        ("ClassGuid", "class_guid", TEXT),
        ("Compid", "compid", TEXT),
        ("ContainerId", "container_id", TEXT),
        ("Description", "description", TEXT),
        ("DriverId", "driver_id", TEXT),
        ("DriverPackageStrongName", "driver_package_strong_name", TEXT),
        ("DriverName", "driver_name", TEXT),
        ("DriverVerDate", "driver_ver_date", DATE),
        ("DriverVerVersion", "driver_ver_version", TEXT),
        ("Enumerator", "enumerator", TEXT),
        ("HWID", "hwid", TEXT),
        ("Inf", "inf", TEXT),
        ("InstallState", "install_state", INTEGER),
        ("Manufacturer", "manufacturer", TEXT),
        ("MatchingId", "matching_id", TEXT),
        ("Model", "model", TEXT),
        ("ParentId", "parent_id", TEXT),
        ("ProblemCode", "problem_code", INTEGER),
        ("Provider", "provider", TEXT),
        ("Service", "service", TEXT),
        ("Stackid", "stackid", TEXT),
        ("DeviceState", "device_state", INTEGER),
        ("InstallDate", "install_date", DATE),
        ("FirstInstallDate", "first_install_date", DATE),
        ("ExtendedInfs", "extended_infs", TEXT),
        ("UpperClassFilters", "upper_class_filters", TEXT),
        ("LowerClassFilters", "lower_class_filters", TEXT),
        ("UpperFilters", "upper_filters", TEXT),
        ("LowerFilters", "lower_filters", TEXT),
        ("DeviceInterfaceClasses", "device_interface_classes", TEXT),
        ("LocationPaths", "location_paths", TEXT),
    ),
    pattern_b=False,
)

DRIVER_PACKAGES = AmcacheTable(
    capability="amcache_driver_packages",
    csvs=(AmcacheCsv(("DriverPackages",)),),
    columns=_columns(
        ("KeyName", "key_name", TEXT),
        ("Class", "class", TEXT),
        ("Directory", "directory", TEXT),
        ("DriverInBox", "driver_in_box", BOOL),
        ("Hwids", "hwids", TEXT),
        ("Inf", "inf", TEXT),
        ("Provider", "provider", TEXT),
        ("SubmissionId", "submission_id", TEXT),
        ("SYSFILE", "sysfile", TEXT),
        ("Version", "version", TEXT),
        ("ClassGuid", "class_guid", TEXT),
        ("DriverPackageStrongName", "driver_package_strong_name", TEXT),
        ("FlightIds", "flight_ids", TEXT),
        ("RecoveryIds", "recovery_ids", TEXT),
        # AmcacheParser writes 0 and 1 here, not True and False.
        ("IsActive", "is_active", INTEGER),
        ("KeyLastWriteTimestamp", "key_last_write_timestamp", TIME),
        ("Date", "date", TIME),
    ),
    pattern_b=True,
)

TABLES: Final = {table.capability: table for table in (FILE_ENTRIES, DRIVER_BINARIES, DEVICE_CONTAINERS, DEVICE_PNPS, DRIVER_PACKAGES)}
