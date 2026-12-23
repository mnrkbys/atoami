# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Rows shaped the way the analysis tools really write them.

``samples/`` is not in the repository, so tests cannot read a tool's real output and
every fixture is copied in by hand. A fixture written from the runner's own source
proves only that the runner agrees with itself: three columns shipped empty for
exactly that reason -- ``lnk_files.mac_addr``, ``jumplist_files.mac_addr`` and
``amcache_entries.is_os_component``, each fed from a field name no tool emits, each
covered by a fixture that repeated the runner's misspelling.

Every row here is therefore keyed verbatim from output this project captured from its
reference host, and each names the sample it came from. Values are edited for
readability; **keys are not**. The ``*_FIELDS`` tuples are the complete key sets of
those captures, and every builder checks its row against one, so a fixture -- or a
test's override -- naming a field the tool does not emit fails at construction instead
of silently exercising a column nothing fills.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any

# ---------------------------------------------------------------------------
# PECmd 2026.5.0 -- samples/results/pecmd/20260617081225_PECmd_Output.json
# ---------------------------------------------------------------------------

PECMD_FIELDS = (
    "SourceFilename",
    "SourceCreated",
    "SourceModified",
    "SourceAccessed",
    "ExecutableName",
    "Hash",
    "Size",
    "Version",
    "RunCount",
    "LastRun",
    "PreviousRun0",
    "PreviousRun1",
    "PreviousRun2",
    "PreviousRun3",
    "PreviousRun4",
    "PreviousRun5",
    "PreviousRun6",
    "Volume0Name",
    "Volume0Serial",
    "Volume0Created",
    "Volume1Name",
    "Volume1Serial",
    "Volume1Created",
    "Directories",
    "FilesLoaded",
    "ParsingError",
    "Note",
)

# ---------------------------------------------------------------------------
# LECmd 2026.5.0 -- samples/results/lecmd/20260615065854_LECmd_Output.json
# ---------------------------------------------------------------------------

LECMD_FIELDS = (
    "SourceFile",
    "SourceCreated",
    "SourceModified",
    "SourceAccessed",
    "TargetCreated",
    "TargetModified",
    "TargetAccessed",
    "FileSize",
    "RelativePath",
    "WorkingDirectory",
    "FileAttributes",
    "HeaderFlags",
    "DriveType",
    "VolumeSerialNumber",
    "VolumeLabel",
    "LocalPath",
    "TargetIDAbsolutePath",
    "TargetMFTEntryNumber",
    "TargetMFTSequenceNumber",
    "MachineID",
    "MachineMACAddress",
    "MACVendor",
    "TrackerCreatedOn",
    "ExtraBlocksPresent",
    "Arguments",
)

# ---------------------------------------------------------------------------
# JLECmd 2026.5.0 -- samples/results/jlecmd/csv/*Destinations.csv
# ---------------------------------------------------------------------------

#: Hostname / MacAddress come from the DestList; MachineID / MachineMACAddress from the
#: embedded LNK's TrackerDataBlock. They are different fields, not two spellings.
JLECMD_AUTOMATIC_FIELDS = (
    "SourceFile",
    "SourceCreated",
    "SourceModified",
    "SourceAccessed",
    "AppId",
    "AppIdDescription",
    "HasSps",
    "DestListVersion",
    "LastUsedEntryNumber",
    "MRU",
    "EntryNumber",
    "CreationTime",
    "LastModified",
    "Hostname",
    "MacAddress",
    "Path",
    "InteractionCount",
    "PinStatus",
    "FileBirthDroid",
    "FileDroid",
    "VolumeBirthDroid",
    "VolumeDroid",
    "TargetCreated",
    "TargetModified",
    "TargetAccessed",
    "FileSize",
    "RelativePath",
    "WorkingDirectory",
    "FileAttributes",
    "HeaderFlags",
    "DriveType",
    "VolumeSerialNumber",
    "VolumeLabel",
    "LocalPath",
    "CommonPath",
    "TargetIDAbsolutePath",
    "TargetMFTEntryNumber",
    "TargetMFTSequenceNumber",
    "MachineID",
    "MachineMACAddress",
    "TrackerCreatedOn",
    "ExtraBlocksPresent",
    "Arguments",
    "Notes",
)

#: The Custom CSV drops every DestList column and adds EntryName.
JLECMD_CUSTOM_FIELDS = (
    "SourceFile",
    "SourceCreated",
    "SourceModified",
    "SourceAccessed",
    "AppId",
    "AppIdDescription",
    "EntryName",
    "TargetCreated",
    "TargetModified",
    "TargetAccessed",
    "FileSize",
    "RelativePath",
    "WorkingDirectory",
    "FileAttributes",
    "HeaderFlags",
    "DriveType",
    "VolumeSerialNumber",
    "VolumeLabel",
    "LocalPath",
    "CommonPath",
    "TargetIDAbsolutePath",
    "TargetMFTEntryNumber",
    "TargetMFTSequenceNumber",
    "MachineID",
    "MachineMACAddress",
    "TrackerCreatedOn",
    "ExtraBlocksPresent",
    "Arguments",
)

# ---------------------------------------------------------------------------
# AmcacheParser 2026.5.0 -- samples/results/amcache_entries/acp_output_*.csv
# ---------------------------------------------------------------------------

#: IsOsComponent, not IsOSComponent. The capture has the first 22 columns; the last five (Publisher to AppxPackageRelativeId) are
#: the ones AmcacheParser's own source writes after them (its ``Order(...)`` for the file entries), so a CSV may lack them.
AMCACHE_FILE_ENTRY_FIELDS = (
    "ApplicationName",
    "ProgramId",
    "FileKeyLastWriteTimestamp",
    "SHA1",
    "IsOsComponent",
    "FullPath",
    "Name",
    "FileExtension",
    "LinkDate",
    "ProductName",
    "Size",
    "Version",
    "ProductVersion",
    "LongPathHash",
    "BinaryType",
    "IsPeFile",
    "BinFileVersion",
    "BinProductVersion",
    "Usn",
    "Language",
    "Description",
    "OriginalFileName",
    "Publisher",
    "Sha256",
    "KeyName",
    "AppxPackageFullName",
    "AppxPackageRelativeId",
)

AMCACHE_DRIVER_FIELDS = (
    "KeyName",
    "KeyLastWriteTimestamp",
    "DriverTimeStamp",
    "DriverLastWriteTime",
    "DriverName",
    "DriverInBox",
    "DriverIsKernelMode",
    "DriverSigned",
    "DriverCheckSum",
    "DriverCompany",
    "DriverId",
    "DriverPackageStrongName",
    "DriverType",
    "DriverVersion",
    "ImageSize",
    "Inf",
    "Product",
    "ProductVersion",
    "Service",
    "WdfVersion",
)

#: The columns of AmcacheParser's source for DeviceContainers.csv; the capture holds no row of it.
AMCACHE_DEVICE_FIELDS = (
    "KeyName",
    "KeyLastWriteTimestamp",
    "Categories",
    "DiscoveryMethod",
    "FriendlyName",
    "Icon",
    "IsActive",
    "IsConnected",
    "IsMachineContainer",
    "IsNetworked",
    "IsPaired",
    "Manufacturer",
    "ModelId",
    "ModelName",
    "ModelNumber",
    "PrimaryCategory",
    "State",
)

#: The columns of AmcacheParser's source for DevicePnps.csv and DriverPackages.csv (its ``Order(...)``); a capture of the real
#: tool's output exists outside the repository only, so no value here is taken from it.
AMCACHE_DEVICE_PNP_FIELDS = (
    "KeyName",
    "KeyLastWriteTimestamp",
    "BusReportedDescription",
    "Class",
    "ClassGuid",
    "Compid",
    "ContainerId",
    "Description",
    "DriverId",
    "DriverPackageStrongName",
    "DriverName",
    "DriverVerDate",
    "DriverVerVersion",
    "Enumerator",
    "HWID",
    "Inf",
    "InstallState",
    "Manufacturer",
    "MatchingId",
    "Model",
    "ParentId",
    "ProblemCode",
    "Provider",
    "Service",
    "Stackid",
    "DeviceState",
    "InstallDate",
    "FirstInstallDate",
    "ExtendedInfs",
    "UpperClassFilters",
    "LowerClassFilters",
    "UpperFilters",
    "LowerFilters",
    "DeviceInterfaceClasses",
    "LocationPaths",
)

AMCACHE_DRIVER_PACKAGE_FIELDS = (
    "KeyName",
    "KeyLastWriteTimestamp",
    "Date",
    "Class",
    "Directory",
    "DriverInBox",
    "Hwids",
    "Inf",
    "Provider",
    "SubmissionId",
    "SYSFILE",
    "Version",
    "ClassGuid",
    "DriverPackageStrongName",
    "FlightIds",
    "RecoveryIds",
    "IsActive",
)

# ---------------------------------------------------------------------------
# Hayabusa 3.9.0 -- samples/results/evtx_dir/hayabusa/results.jsonl
# ---------------------------------------------------------------------------

HAYABUSA_FIELDS = (
    "Timestamp",
    "RuleTitle",
    "Level",
    "Computer",
    "Channel",
    "EventID",
    "RecordID",
    "Details",
    "ExtraFieldInfo",
    "AllFieldInfo",
    "MitreTactics",
    "MitreTags",
    "OtherTags",
    "RuleFile",
    "RuleID",
    "EvtxFile",
)


def _checked(fields: tuple[str, ...], row: dict[str, Any]) -> dict[str, Any]:
    """Return ``row``, refusing any key the recorded output does not contain."""
    unknown = sorted(set(row) - set(fields))
    if unknown:
        message = f"not a field this tool emits: {', '.join(unknown)}"
        raise AssertionError(message)
    return row


def pecmd_path_list_row(**overrides: object) -> dict[str, Any]:
    """A PECmd row carrying both path lists, in the tool's own comma-separated form."""
    return _checked(
        PECMD_FIELDS,
        {
            "SourceFilename": "C:\\Windows\\Prefetch\\CMD.EXE-ABCD1234.pf",
            "ExecutableName": "CMD.EXE",
            "Hash": "ABCD1234",
            "Size": "12345",
            "RunCount": "5",
            "LastRun": "2026-06-09 02:04:15.7483495",
            "Volume0Name": "\\VOLUME{01dcea16f3c49a73-cef3d9c2}",
            "Volume0Serial": "CEF3D9C2",
            "Volume0Created": "2026-05-22 18:15:21.4200435",
            "FilesLoaded": "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\WINDOWS\\SYSTEM32\\CMD.EXE, \\VOLUME{01dcea16f3c49a73-cef3d9c2}\\WINDOWS\\SYSTEM32\\KERNEL32.DLL",
            "Directories": "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\USERS\\ALICE\\DOWNLOADS, \\VOLUME{01dcea16f3c49a73-cef3d9c2}\\WINDOWS\\SYSTEM32",
            **overrides,
        },
    )


def pecmd_multi_volume_row(**overrides: object) -> dict[str, Any]:
    """The reference host's BITLOCKERWIZARDELEV.EXE entry.

    PECmd numbered the uncollected volume first and the collected one second, which is
    what reading Volume0 alone got wrong (ADR-0018).
    """
    return _checked(
        PECMD_FIELDS,
        {
            "SourceFilename": "C:\\Windows\\Prefetch\\BITLOCKERWIZARDELEV.EXE-3E7B0B7C.pf",
            "ExecutableName": "BITLOCKERWIZARDELEV.EXE",
            "Hash": "3E7B0B7C",
            "Size": "34158",
            "RunCount": "1",
            "LastRun": "2026-06-09 02:04:15.7483495",
            "FilesLoaded": "\\VOLUME{01dcea16f3c49a73-cef3d9c2}\\WINDOWS\\SYSTEM32\\BITLOCKERWIZARDELEV.EXE",
            "Volume0Name": "\\VOLUME{0000000000000000-b6f1c893}",
            "Volume0Serial": "B6F1C893",
            "Volume0Created": "",
            "Volume1Name": "\\VOLUME{01dcea16f3c49a73-cef3d9c2}",
            "Volume1Serial": "CEF3D9C2",
            "Volume1Created": "2026-05-22 18:15:21.4200435",
            **overrides,
        },
    )


def lecmd_row(**overrides: object) -> dict[str, Any]:
    """A LECmd JSON row."""
    return _checked(
        LECMD_FIELDS,
        {
            "SourceFile": r"C:\Users\alice\Desktop\Evernote.lnk",
            "LocalPath": r"C:\Users\alice\AppData\Local\Programs\Evernote\Evernote.exe",
            "TargetIDAbsolutePath": r"Shared Documents Folder (Users Files)\Evernote.exe",
            "RelativePath": r"..\AppData\Local\Programs\Evernote\Evernote.exe",
            "WorkingDirectory": r"C:\Users\alice\AppData\Local\Programs\Evernote",
            "FileSize": 205772880,
            "VolumeSerialNumber": "CEF3D9C2",
            "VolumeLabel": "OS",
            "MachineID": "alice-pc",
            "MachineMACAddress": "00:50:56:c0:00:08",
            "TargetCreated": "2026-06-09T05:28:43.2062493+00:00",
            "TargetModified": "2026-05-29T16:31:50.0000000+00:00",
            "TargetAccessed": "2026-06-09T05:28:44.1262373+00:00",
            "TargetMFTEntryNumber": "0x3DD44",
            "TargetMFTSequenceNumber": "0x5",
            **overrides,
        },
    )


def jlecmd_destlist_row(**overrides: object) -> dict[str, Any]:
    """One DestList entry, with both of the DestList timestamps populated."""
    return _checked(
        JLECMD_AUTOMATIC_FIELDS,
        {
            "SourceFile": "1bc392b8e104a00e.automaticDestinations-ms",
            "AppId": "1bc392b8e104a00e",
            "EntryNumber": "1",
            "MRU": "0",
            "InteractionCount": "3",
            "PinStatus": "False",
            "Path": "C:\\Users\\alice\\Documents\\report.docx",
            "TargetIDAbsolutePath": "C:\\Users\\alice\\Documents\\report.docx",
            "MachineID": "testhost-n0",
            "MachineMACAddress": "00:50:56:c0:00:08",
            # First open, then last open. The tool writes them in offset-less UTC.
            "CreationTime": "2026-06-11 20:35:36.3866108",
            "LastModified": "2026-06-12 06:53:47.8135840",
            "TargetCreated": "2026-06-08 06:12:02.9461365",
            **overrides,
        },
    )


def amcache_file_entry_row(**overrides: object) -> dict[str, Any]:
    """One AmcacheParser file-entry row.

    IsOsComponent is spelled the way the tool spells it and holds the text it writes,
    both of which the runner used to get wrong.
    """
    return _checked(
        AMCACHE_FILE_ENTRY_FIELDS,
        {
            "ApplicationName": "Unassociated",
            "ProgramId": "",
            "FileKeyLastWriteTimestamp": "2026-07-14 00:36:26.2774180",
            "SHA1": "abc123",
            "IsOsComponent": "True",
            "FullPath": "C:\\Windows\\System32\\kernel32.dll",
            "Size": "1024",
            "BinaryType": "64-bit",
            "LinkDate": "2026-07-07 18:02:53.0000000",
            **overrides,
        },
    )


def amcache_driver_row(**overrides: object) -> dict[str, Any]:
    """One AmcacheParser driver row, whose DriverInBox carries the same True / False."""
    return _checked(
        AMCACHE_DRIVER_FIELDS,
        {
            "KeyName": "Root\\InventoryDriverBinary\\a.sys",
            "KeyLastWriteTimestamp": "2026-07-14 00:36:26.2774180",
            "DriverInBox": "True",
            "ImageSize": "4096",
            "DriverName": "a.sys",
            "DriverTimeStamp": "2014-04-03 18:42:02.0000000",
            "DriverLastWriteTime": "2026-06-05 03:18:17.0000000",
            **overrides,
        },
    )


def amcache_device_row(**overrides: object) -> dict[str, Any]:
    """One AmcacheParser DeviceContainers row."""
    return _checked(
        AMCACHE_DEVICE_FIELDS,
        {
            "KeyName": "{00000000-0000-0000-ffff-ffffffffffff}",
            "KeyLastWriteTimestamp": "2026-07-14 00:36:26.2774180",
            "Categories": "Printer",
            "DiscoveryMethod": "Wired",
            "FriendlyName": "Office printer",
            "IsActive": "True",
            "IsConnected": "False",
            "Manufacturer": "Contoso",
            "ModelName": "LaserJet",
            "PrimaryCategory": "Printer",
            **overrides,
        },
    )


def amcache_pnp_row(**overrides: object) -> dict[str, Any]:
    """One AmcacheParser DevicePnps row: the three dates are ``MM-DD-YYYY``, as the registry holds them."""
    return _checked(
        AMCACHE_DEVICE_PNP_FIELDS,
        {
            "KeyName": "usb\\vid_0000&pid_0000\\0000000000",
            "KeyLastWriteTimestamp": "2026-07-14 00:36:26.2774180",
            "Class": "USB",
            "ContainerId": "{00000000-0000-0000-ffff-ffffffffffff}",
            "Description": "USB Mass Storage Device",
            "DriverPackageStrongName": "usbstor.inf_amd64_0000000000000000",
            "DriverVerDate": "06-21-2006",
            "InstallState": "0",
            "Manufacturer": "Compatible USB storage device",
            "ProblemCode": "0",
            "DeviceState": "0",
            "InstallDate": "03-04-2024",
            "FirstInstallDate": "03-04-2024",
            **overrides,
        },
    )


def amcache_driver_package_row(**overrides: object) -> dict[str, Any]:
    """One AmcacheParser DriverPackages row: ``IsActive`` is 0 or 1, ``DriverInBox`` is True or False."""
    return _checked(
        AMCACHE_DRIVER_PACKAGE_FIELDS,
        {
            "KeyName": "contoso.inf_amd64_0000000000000000",
            "KeyLastWriteTimestamp": "2026-07-14 00:36:26.2774180",
            "Date": "2024-03-04 00:00:00.0000000+00:00",
            "Class": "Net",
            "DriverInBox": "False",
            "Inf": "oem1.inf",
            "Provider": "Contoso",
            "Version": "1.2.3.4",
            "IsActive": "1",
            **overrides,
        },
    )


def amcache_csv_text(rows: list[dict[str, str]]) -> str:
    """Render rows as the CSV AmcacheParser writes: the header is every column the rows name, in the order first seen, and a cell a row lacks is empty."""
    if not rows:
        return "\n"
    header = list(dict.fromkeys(column for row in rows for column in row))
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=header, restval="", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def hayabusa_event(record_id: int, level: str, channel: str = "Security") -> str:
    """One JSONL line of a Hayabusa detection."""
    return json.dumps(
        _checked(
            HAYABUSA_FIELDS,
            {
                "Timestamp": "2026-03-31T23:13:04.893666Z",
                "RuleTitle": f"Rule {record_id}",
                "Level": level,
                "Computer": "h1",
                "Channel": channel,
                "EventID": 1,
                "RecordID": record_id,
            },
        ),
    )
