# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of the ``yara_x.pe_*`` tools (docs/mcp/06-evidence-access.md「PEの情報」, ADR-0169).

The eleven tools run the same ``yr dump --module pe --output-format json`` and each turns one list of its document into
rows: the tool's columns, the command, and the conversion of the document. Nothing here opens a job, a case or a
process: :mod:`atoami.runners.files.file_job` runs the command and stores the rows.

A value is returned as ``yr`` printed it (``MACHINE_AMD64`` stays a name, a count stays a number). Only its type is made
to fit the catalog's classes: a base64 value is read as UTF-8 text (a resource's name as UTF-16LE), a ``{major, minor}`` pair as ``<major>.<minor>``, and a
timestamp as a UTC date-time. A key ``yr`` did not print is a missing value.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from atoami.runners.files import table
from atoami.runners.memory.adhoc import validate_each_argument

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

#: The key ``tools.yaml`` and the access log know ``yr`` by; the PE tools share ``yara_x.scan``'s executable and its settings.
TOOLS_KEY = "yara_x"
DISPLAY_NAME = "YARA-X"

HEADER_TOOL = "yara_x.pe_header"
SECTIONS_TOOL = "yara_x.pe_sections"
IMPORTS_TOOL = "yara_x.pe_imports"
EXPORTS_TOOL = "yara_x.pe_exports"
RESOURCES_TOOL = "yara_x.pe_resources"
SIGNATURES_TOOL = "yara_x.pe_signatures"
VERSION_INFO_TOOL = "yara_x.pe_version_info"
RICH_SIGNATURE_TOOL = "yara_x.pe_rich_signature"
DATA_DIRECTORIES_TOOL = "yara_x.pe_data_directories"
CERTIFICATES_TOOL = "yara_x.pe_certificates"
COUNTERSIGNATURES_TOOL = "yara_x.pe_countersignatures"

#: The names of data directories 0-14: the PE format's ``IMAGE_DIRECTORY_ENTRY_*`` constants in our vocabulary's case (06章「PEの情報」).
#: Position 15 and later have no constant, so no name.
_DIRECTORY_NAMES = (
    "Export",
    "Import",
    "Resource",
    "Exception",
    "Security",
    "Basereloc",
    "Debug",
    "Architecture",
    "Globalptr",
    "Tls",
    "LoadConfig",
    "BoundImport",
    "Iat",
    "DelayImport",
    "ComDescriptor",
)

#: The three lists of a signature that hold certificates, in the order the rows of ``yara_x.pe_certificates`` follow.
_CERTIFICATES_SOURCE = "certificates"
_SIGNER_CHAIN_SOURCE = "signer_info.chain"
_COUNTERSIGNATURE_CHAIN_SOURCE = "countersignatures.chain"

#: The columns whose bytes are UTF-16LE (06章「PEの情報」).
_UTF16_FIELDS = frozenset({"type_string", "name_string"})


@dataclass(frozen=True, slots=True)
class _Field:
    """One column: its name and class, and where ``yr`` prints it (the name itself unless a path is given)."""

    name: str
    kind: str
    path: tuple[str, ...]


def _f(name: str, kind: str, *path: str) -> _Field:
    return _Field(name, kind, path or (name,))


def _fields(kind: str, *names: str) -> tuple[_Field, ...]:
    return tuple(_f(name, kind) for name in names)


_HEADER = (
    _f("is_pe", "boolean"),
    *_fields("text", "machine", "subsystem", "opthdr_magic"),
    *_fields("integer", "characteristics", "dll_characteristics"),
    _f("timestamp", "datetime"),
    *_fields(
        "integer",
        "image_base",
        "entry_point",
        "entry_point_raw",
        "checksum",
        "size_of_image",
        "size_of_headers",
        "size_of_code",
        "size_of_initialized_data",
        "size_of_uninitialized_data",
        "section_alignment",
        "file_alignment",
    ),
    *_fields("text", "linker_version", "os_version", "subsystem_version", "image_version"),
    *_fields(
        "integer",
        "number_of_sections",
        "number_of_imports",
        "number_of_imported_functions",
        "number_of_delayed_imports",
        "number_of_delayed_imported_functions",
        "number_of_exports",
        "number_of_resources",
        "number_of_signatures",
    ),
    _f("is_signed", "boolean"),
    *_fields("text", "dll_name", "pdb_path"),
    _f("export_timestamp", "datetime"),
    _f("overlay_offset", "integer", "overlay", "offset"),
    _f("overlay_size", "integer", "overlay", "size"),
)

_SECTIONS = (
    _f("index", "integer"),
    *_fields("text", "name", "full_name"),
    *_fields("integer", "characteristics", "raw_data_offset", "raw_data_size", "virtual_address", "virtual_size"),
)

_IMPORTS = (
    _f("delayed", "boolean"),
    _f("library", "text"),
    _f("name", "text"),
    *_fields("integer", "ordinal", "rva"),
)

_EXPORTS = (_f("name", "text"), *_fields("integer", "ordinal", "rva", "offset"), _f("forward_name", "text"))

_RESOURCES = (
    *_fields("text", "type", "type_string", "name_string"),
    *_fields("integer", "id", "language", "rva", "offset", "length"),
)

_SIGNATURES = (
    *_fields("text", "subject", "issuer", "thumbprint", "serial", "algorithm"),
    *_fields("datetime", "not_before", "not_after"),
    _f("verified", "boolean"),
    *_fields("text", "digest_alg", "digest", "file_digest"),
    _f("program_name", "text", "signer_info", "program_name"),
    _f("more_info", "text", "signer_info", "more_info"),
    *_fields("integer", "number_of_certificates", "number_of_countersignatures"),
)

_VERSION_INFO = _fields("text", "key", "value")

_RICH_SIGNATURE = _fields("integer", "offset", "length", "key", "index", "toolid", "version", "times")

_DATA_DIRECTORIES = (_f("index", "integer"), _f("name", "text"), *_fields("integer", "virtual_address", "size"))

_CERTIFICATES = (
    *_fields("integer", "signature_index"),
    _f("source", "text"),
    *_fields("integer", "countersignature_index", "index"),
    *_fields("text", "subject", "issuer", "thumbprint", "serial", "algorithm", "algorithm_oid"),
    _f("version", "integer"),
    *_fields("datetime", "not_before", "not_after"),
)

_COUNTERSIGNATURES = (
    *_fields("integer", "signature_index", "index"),
    _f("verified", "boolean"),
    _f("sign_time", "datetime"),
    *_fields("text", "digest", "digest_alg"),
)

_FIELDS: dict[str, tuple[_Field, ...]] = {
    HEADER_TOOL: _HEADER,
    SECTIONS_TOOL: _SECTIONS,
    IMPORTS_TOOL: _IMPORTS,
    EXPORTS_TOOL: _EXPORTS,
    RESOURCES_TOOL: _RESOURCES,
    SIGNATURES_TOOL: _SIGNATURES,
    VERSION_INFO_TOOL: _VERSION_INFO,
    RICH_SIGNATURE_TOOL: _RICH_SIGNATURE,
    DATA_DIRECTORIES_TOOL: _DATA_DIRECTORIES,
    CERTIFICATES_TOOL: _CERTIFICATES,
    COUNTERSIGNATURES_TOOL: _COUNTERSIGNATURES,
}

#: The tools of this module, and each one's columns as the catalog declares them (a ``datetime`` is declared once).
TOOLS: tuple[str, ...] = tuple(_FIELDS)
COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {tool: tuple((field.name, field.kind) for field in fields) for tool, fields in _FIELDS.items()}

#: ``yr`` reports its own failures on standard error, so a document that is not what it prints is a mismatch (06章「ツールの出力を行にする規則」).
_E_SCHEMA_MISMATCH = "E_SCHEMA_MISMATCH"


def validate_args(tool: object, args: object) -> None:
    """Refuse a request the table cannot run: the tool must be one of these, and it takes no argument."""
    validate_each_argument({name: {} for name in TOOLS}, tool, args)


def build_dump_command(*, yr_path: Path, target: Path) -> list[str]:
    """The argv of ``yr dump``, with absolute paths; its standard output is the document."""
    return [str(yr_path), "dump", "--module", "pe", "--output-format", "json", str(target)]


def _mismatch(tool: str, detail: str) -> ValueError:
    return ValueError(f"{_E_SCHEMA_MISMATCH}: {tool}: {detail}")


def _text(tool: str, field: _Field, value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if value.get("encoding") == "base64" and isinstance(value.get("value"), str):
            try:
                # A resource's type and name are UTF-16LE by the PE format; everything else yr prints is read as UTF-8.
                # What cannot be read in that encoding is written as \xNN.
                encoding = "utf-16-le" if field.name in _UTF16_FIELDS else "utf-8"
                return base64.b64decode(value["value"], validate=True).decode(encoding, errors="backslashreplace")
            except (binascii.Error, ValueError):
                pass
        elif isinstance(value.get("major"), int) and isinstance(value.get("minor"), int):
            return f"{value['major']}.{value['minor']}"
    msg = f"{field.name} is not text: {value!r}"
    raise _mismatch(tool, msg)


def _datetime(tool: str, field: _Field, value: object) -> str:
    if isinstance(value, dict) and value.get("encoding") == "timestamp" and isinstance(value.get("value"), int):
        try:
            return datetime.fromtimestamp(value["value"], UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
        except (OverflowError, OSError, ValueError):
            pass
    msg = f"{field.name} is not a timestamp: {value!r}"
    raise _mismatch(tool, msg)


def _cell(tool: str, field: _Field, record: dict[str, Any]) -> Any:  # noqa: ANN401 -- one cell of any class
    value: Any = record
    for key in field.path:
        value = value.get(key) if isinstance(value, dict) else None
    if value is None:
        return None
    if field.kind == "integer" and isinstance(value, int) and not isinstance(value, bool):
        return value
    if field.kind == "boolean" and isinstance(value, bool):
        return value
    if field.kind == "text":
        return _text(tool, field, value)
    if field.kind == "datetime":
        return _datetime(tool, field, value)
    msg = f"{field.name} is declared {field.kind} but holds {value!r}"
    raise _mismatch(tool, msg)


def _convert(tool: str, records: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """The rows of ``records``: each cell made of the class of its column, then converted as every result's rows are."""
    fields = _FIELDS[tool]
    return table.convert(tool, COLUMNS[tool], ({field.name: _cell(tool, field, record) for field in fields} for record in records))


def _list(tool: str, pe: dict[str, Any], key: str) -> list[dict[str, Any]]:
    items = pe.get(key)
    if items is None:
        return []
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        msg = f"{key} is not a list of objects"
        raise _mismatch(tool, msg)
    return items


def _imports(tool: str, pe: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for delayed, key in ((False, "import_details"), (True, "delayed_import_details")):
        for library in _list(tool, pe, key):
            functions = _list(tool, library, "functions")
            for function in functions or [{}]:
                yield {"delayed": delayed, "library": library.get("library_name"), **function}


def _rich_signature(tool: str, pe: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """One record per entry of the Rich header, repeating the header's ``offset``, ``length`` and ``key``; none without a header."""
    header = pe.get("rich_signature")
    if header is None:
        return
    if not isinstance(header, dict):
        msg = "rich_signature is not an object"
        raise _mismatch(tool, msg)
    for index, entry in enumerate(_list(tool, header, "tools")):
        yield {**entry, "offset": header.get("offset"), "length": header.get("length"), "key": header.get("key"), "index": index}


def _data_directories(tool: str, pe: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for index, directory in enumerate(_list(tool, pe, "data_directories")):
        yield {**directory, "index": index, "name": _DIRECTORY_NAMES[index] if index < len(_DIRECTORY_NAMES) else None}


def _certificates(tool: str, pe: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """One record per certificate per list it appears in, with the position of its signature and, for a countersignature's chain, of that."""
    for signature_index, signature in enumerate(_list(tool, pe, "signatures")):
        signer_info = signature.get("signer_info")
        if signer_info is not None and not isinstance(signer_info, dict):
            msg = "signer_info is not an object"
            raise _mismatch(tool, msg)
        lists = (
            (_CERTIFICATES_SOURCE, None, _list(tool, signature, "certificates")),
            (_SIGNER_CHAIN_SOURCE, None, _list(tool, signer_info or {}, "chain")),
            *(
                (_COUNTERSIGNATURE_CHAIN_SOURCE, countersignature_index, _list(tool, countersignature, "chain"))
                for countersignature_index, countersignature in enumerate(_list(tool, signature, "countersignatures"))
            ),
        )
        for source, countersignature_index, certificates in lists:
            for index, certificate in enumerate(certificates):
                yield {
                    **certificate,
                    "signature_index": signature_index,
                    "source": source,
                    "countersignature_index": countersignature_index,
                    "index": index,
                }


def _countersignatures(tool: str, pe: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for signature_index, signature in enumerate(_list(tool, pe, "signatures")):
        for index, countersignature in enumerate(_list(tool, signature, "countersignatures")):
            yield {**countersignature, "signature_index": signature_index, "index": index}


def _sections(tool: str, pe: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for index, section in enumerate(_list(tool, pe, "sections")):
        yield {"index": index, **section}


def _list_of(key: str) -> Callable[[str, dict[str, Any]], Iterator[dict[str, Any]]]:
    """The records of a tool whose rows are the items of one list of the document."""

    def records(tool: str, pe: dict[str, Any]) -> Iterator[dict[str, Any]]:
        yield from _list(tool, pe, key)

    return records


def _header(_tool: str, pe: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield pe


_RECORDS: dict[str, Callable[[str, dict[str, Any]], Iterator[dict[str, Any]]]] = {
    HEADER_TOOL: _header,
    SECTIONS_TOOL: _sections,
    IMPORTS_TOOL: _imports,
    EXPORTS_TOOL: _list_of("export_details"),
    RESOURCES_TOOL: _list_of("resources"),
    SIGNATURES_TOOL: _list_of("signatures"),
    VERSION_INFO_TOOL: _list_of("version_info_list"),
    RICH_SIGNATURE_TOOL: _rich_signature,
    DATA_DIRECTORIES_TOOL: _data_directories,
    CERTIFICATES_TOOL: _certificates,
    COUNTERSIGNATURES_TOOL: _countersignatures,
}


def rows(tool: str, document: object) -> Iterator[dict[str, Any]]:
    """The rows of ``tool`` from ``yr dump``'s document.

    A file that is not a PE (``is_pe`` false) gives ``yara_x.pe_header`` one row whose other columns are missing, and the other
    tools none. A document that is not what ``yr dump --module pe`` prints raises ``ValueError("E_SCHEMA_MISMATCH: ...")``,
    also from the iteration, as the first row is converted.
    """
    pe = document.get("pe") if isinstance(document, dict) else None
    if not isinstance(pe, dict) or not isinstance(pe.get("is_pe"), bool):
        msg = "the document has no pe object with is_pe"
        raise _mismatch(tool, msg)
    if not pe["is_pe"]:
        return _convert(tool, iter([{"is_pe": False}] if tool == HEADER_TOOL else []))
    return _convert(tool, _RECORDS[tool](tool, pe))
