# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""ShellBags runner that reads the hives in-process: yarp for the hive and its logs, libfwsi for the shell items.

The rows and the rules behind them are in docs/design/10-normalized-schema.md「shellbag_access」; why SBECmd is not
used is ADR-0067. The runner writes no raw output: the hives are the input itself, so the same information stays
reachable without it (docs/design/08-runner-contract.md「外部プロセスを持たないRunnerのraw出力規約」).
"""

from __future__ import annotations

import io
import json
import struct
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyfwps
import pyfwsi
from dissect.target.helpers.shell_folder_ids import DESCRIPTIONS
from yarp import Registry, RegistryFile

from atoami.core import yarp_key_names  # noqa: F401 -- yarp's key names without its recursion (ADR-0241)
from atoami.core.operation_control import raise_if_canceled
from atoami.runners.base import ChildTableRunner, RunContext
from atoami.runners.common import source_warning
from atoami.runners.disk.usn_journal import attribute_text
from atoami.runners.registry import clsid_names
from atoami.runners.registry.hive_state import (
    dirty_hive_warnings,
    display_name,
    is_dirty,
    iter_hives,
    transaction_logs,
    uses_logs,
)
from atoami.runners.tool_exec import require_input_path
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from yarp.Registry import RegistryKey

#: The four keys that hold ShellBags, by hive-relative path (design 10.5「読み取る範囲」).
BAGMRU_ROOTS = (
    "Local Settings\\Software\\Microsoft\\Windows\\Shell\\BagMRU",
    "Wow6432Node\\Local Settings\\Software\\Microsoft\\Windows\\Shell\\BagMRU",
    "Software\\Microsoft\\Windows\\Shell\\BagMRU",
    "Software\\Microsoft\\Windows\\ShellNoRoam\\BagMRU",
)

#: What follows a hive's own name in the names of its transaction logs: the old single log and the two of the new format.
LOG_SUFFIXES = (".LOG", ".LOG1", ".LOG2")
#: Where a transaction log's base block keeps its file type (6 is the new format).
_LOG_FILE_TYPE_OFFSET = 28

W_LOG_RECOVERY_FAILED = "W_SHELLBAG_LOG_RECOVERY_FAILED"
W_HIVE_UNREADABLE = "W_SHELLBAG_HIVE_UNREADABLE"
W_ITEM_UNPARSED = "W_SHELLBAG_ITEM_UNPARSED"
#: Naming is optional evidence: a CLSID the runner cannot read names nothing and costs no row, but it says so (10.5節「GUIDの名前」).
W_CLSID_UNREADABLE = "W_SHELLBAG_CLSID_UNREADABLE"
#: A GUID the host's copies disagreed on is named by nothing there; the warning names each group once (14.2「W_HOST_VALUE_CONFLICT」).
W_HOST_VALUE_CONFLICT = "W_HOST_VALUE_CONFLICT"
#: Where a GUID's name was drawn from, as the ``guid_name_source`` column names it (design 10.5「GUIDの名前」).
SOURCE_USER_CLASSES = "user_classes"
SOURCE_SOFTWARE = "software"
SOURCE_REFERENCE = "reference"
SOURCE_DISSECT = "dissect"
#: The host-value groups the GUID lookups read (docs/design/08-runner-contract.md「ホスト共通の値」).
GROUP_SHELL_FOLDERS = "shell_folders"
GROUP_KNOWN_FOLDERS = "known_folders"
#: Not one hive could be opened. Completing with no row would read as "no folder was ever opened", and a re-run reads
#: the same bytes (14.2「既定retryableの例外」).
E_HIVE_INVALID = "E_PARSE_SHELLBAG_HIVE_INVALID"

_MRU_END = 0xFFFFFFFF
_CLASS_TYPE_OFFSET = 2
_CLASS_TYPE_SIZE = 3
_UNKNOWN_NAME = "?"
_BRACED_MIN = 3
_ISO_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

#: Property store value types stored as text and as integers; anything else is kept as the bytes it has.
_VT_TEXT = frozenset({0x08, 0x1E, 0x1F})
_VT_INTEGER = frozenset({0x02, 0x03, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15})

_ITEM_TYPES: tuple[tuple[type, str], ...] = (
    (pyfwsi.root_folder, "root_folder"),
    (pyfwsi.volume, "volume"),
    (pyfwsi.file_entry, "file_entry"),
    (pyfwsi.network_location, "network_location"),
    (pyfwsi.compressed_folder, "compressed_folder"),
    (pyfwsi.users_property_view, "users_property_view"),
    (pyfwsi.control_panel_category, "control_panel_category"),
    (pyfwsi.control_panel_item, "control_panel_item"),
)


@dataclass(slots=True)
class _Item:
    """One decoded shell item: the columns it fills and the details it adds."""

    item_type: str
    name: str
    short_name: str | None = None
    long_name: str | None = None
    times: dict[str, datetime | None] = field(default_factory=dict)
    file_size: int | None = None
    file_attributes: str | None = None
    mft_entry: int | None = None
    mft_sequence: int | None = None
    details: dict[str, object] = field(default_factory=dict)


def _braced(identifier: object) -> str | None:
    return f"{{{identifier}}}" if identifier else None


def _fat_time(value: int, read: Any) -> datetime | None:  # noqa: ANN401 -- a libfwsi accessor
    """The FAT time behind ``read``, UTC; None for 0 ("not recorded") and for a value no date can hold."""
    if not value:
        return None
    try:
        return read().replace(tzinfo=UTC)
    except (OSError, ValueError, OverflowError):
        return None


def _property_store(data: bytes) -> tuple[dict[str, object] | None, dict[str, str]]:
    """The values of a property store as ``{"<format GUID>/<name or number>": value}`` (None when it cannot be read), and
    the text the last record read under each key -- a value that only reached the first dict as diagnostic hex is not
    text, and a record without text clears the key's text as it takes over the value."""
    store = pyfwps.store()
    texts: dict[str, str] = {}
    try:
        store.copy_from_byte_stream(data)
        values: dict[str, object] = {}
        for set_index in range(store.number_of_sets):
            property_set = store.get_set(set_index)
            for record_index in range(property_set.number_of_records):
                record = property_set.get_record(record_index)
                name = record.entry_name if record.entry_name is not None else record.entry_type
                key = f"{property_set.identifier}/{name}"
                value, text = _property_value(record)
                values[key] = value
                if text:
                    texts[key] = text
                else:
                    texts.pop(key, None)
    except (OSError, ValueError):
        return None, {}
    return values, texts


def _property_value(record: Any) -> tuple[object, str | None]:  # noqa: ANN401 -- a libfwps record
    """The record's value for the details, and the text it read as -- None for an integer, and for binary or unreadable
    data whose hex the details keep only as a diagnostic."""
    try:
        if record.value_type in _VT_TEXT:
            text = record.data_as_string
            return text, text
        if record.value_type in _VT_INTEGER:
            return record.data_as_integer, None
    except (OSError, ValueError):
        pass
    return None if record.data is None else bytes(record.data).hex(), None


def _file_entry(item: Any, result: _Item) -> str | None:  # noqa: ANN401 -- a libfwsi item
    result.short_name = item.name
    result.file_size = item.file_size
    result.file_attributes = attribute_text(item.file_attribute_flags)
    result.times["modified"] = _fat_time(item.get_modification_time_as_integer(), lambda: item.modification_time)
    extension = next((block for block in item.extension_blocks if isinstance(block, pyfwsi.file_entry_extension)), None)
    if extension is None:
        return item.name
    result.long_name = extension.long_name
    result.times["created"] = _fat_time(extension.get_creation_time_as_integer(), lambda: extension.creation_time)
    result.times["accessed"] = _fat_time(extension.get_access_time_as_integer(), lambda: extension.access_time)
    reference = extension.file_reference
    if reference:
        result.mft_entry = reference & 0xFFFFFFFFFFFF
        result.mft_sequence = reference >> 48
    if extension.localized_name:
        result.details["localized_name"] = extension.localized_name
    return extension.long_name or item.name


def _network_location(item: Any, result: _Item) -> str | None:  # noqa: ANN401 -- a libfwsi item
    result.details["network_description"] = item.description
    result.details["network_comments"] = item.comments
    return item.location


#: ``System.ItemNameDisplay`` in a property store, as the keys of :func:`_property_store` spell it.
_ITEM_NAME_DISPLAY = "b725f130-47ef-101a-a5f1-02608c9eebac/10"


def _users_property_view(item: Any, result: _Item) -> str | None:  # noqa: ANN401 -- a libfwsi item
    result.details["known_folder_identifier"] = item.known_folder_identifier
    display_name: str | None = None
    if item.property_store_data:
        store, texts = _property_store(item.property_store_data)
        result.details["property_store"] = store
        display_name = texts.get(_ITEM_NAME_DISPLAY)
    if name := _braced(item.known_folder_identifier) or _braced(item.delegate_folder_identifier):
        return name
    return display_name


def _volume(item: Any, _result: _Item) -> str | None:  # noqa: ANN401 -- a libfwsi item
    return item.name or _braced(item.shell_folder_identifier) or _braced(item.identifier)


#: The name of an item by its type (design 10.5「項目の種類と名前」), or None when the item has none to give. A type
#: absent here is named by its delegate folder, which is also what ``unknown`` items have.
_NAMES: dict[str, Callable[[Any, _Item], str | None]] = {
    "root_folder": lambda item, _result: _braced(item.shell_folder_identifier),
    "volume": _volume,
    "file_entry": _file_entry,
    "network_location": _network_location,
    "compressed_folder": lambda item, _result: item.name,
    "users_property_view": _users_property_view,
    "control_panel_category": lambda item, _result: str(item.identifier),
    "control_panel_item": lambda item, _result: _braced(item.identifier),
}


def decode_item(data: bytes) -> _Item:
    """Decode one ``BagMRU`` value. A value libfwsi cannot decode is ``unparsed``, kept as its bytes."""
    item = pyfwsi.item()
    try:
        item.copy_from_byte_stream(data)
    except (OSError, ValueError):
        return _Item("unparsed", _UNKNOWN_NAME, details={"data": data.hex()})

    item_type = next((name for cls, name in _ITEM_TYPES if isinstance(item, cls)), "unknown")
    result = _Item(item_type, _UNKNOWN_NAME)
    name = _NAMES.get(item_type, lambda item, _result: _braced(item.delegate_folder_identifier))(item, result)
    result.name = name or _UNKNOWN_NAME
    if item_type == "unknown":
        result.details["data"] = data.hex()

    result.details["shell_folder_identifier"] = getattr(item, "shell_folder_identifier", None)
    result.details["delegate_folder_identifier"] = item.delegate_folder_identifier
    if item_type in {"volume", "control_panel_category", "control_panel_item"}:
        result.details["identifier"] = item.identifier
    if item.number_of_extension_blocks:
        result.details["extension_blocks"] = [f"0x{block.signature:08x}" for block in item.extension_blocks]
    result.details = {key: value for key, value in result.details.items() if value not in (None, "", {})}
    return result


def _key_time(key: Any) -> datetime | None:  # noqa: ANN401 -- a yarp key
    try:
        return key.last_written_timestamp().replace(tzinfo=UTC)
    except (OSError, ValueError, OverflowError, RegistryFile.RegistryException):
        return None


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.strftime(_ISO_FORMAT)


def _events(key_time: datetime | None, subkey_time: datetime | None, item_times: dict[str, datetime | None]) -> list[tuple[None, str, str]]:
    """The row's non-empty times as ``(action, timestamp, time_kind)``: the keys' last writes, then the folder's own times."""
    named = {"timestamp": key_time, "subkey_last_write": subkey_time, **{kind: item_times.get(kind) for kind in ("created", "modified", "accessed")}}
    return [(None, text, kind) for kind, moment in named.items() if (text := _iso(moment)) is not None]


def _mru_positions(key: Any) -> dict[int, int]:  # noqa: ANN401 -- a yarp key
    """Value number -> position in the key's ``MRUListEx`` (0 is the newest); empty when there is none."""
    value = key.value("MRUListEx")
    data = b"" if value is None else (value.data_raw() or b"")
    positions: dict[int, int] = {}
    for position in range(len(data) // 4):
        (number,) = struct.unpack_from("<I", data, position * 4)
        if number == _MRU_END:
            break
        positions.setdefault(number, position)
    return positions


def _node_slot(key: Any) -> int | None:  # noqa: ANN401 -- a yarp key
    value = key.value("NodeSlot")
    data = b"" if value is None else (value.data_raw() or b"")
    return struct.unpack_from("<I", data)[0] if len(data) >= 4 else None  # noqa: PLR2004 -- a DWORD


#: This PC's local folders are named by the reference table too (ADR-0076); the table keys carry no braces.
NAMES_PATH = Path(__file__).parent / "shell_folder_names" / "names.json"
#: Names the registry does not hold, written by hand with their evidence (ADR-0083); looked up as part of the reference table.
MANUAL_PATH = NAMES_PATH.with_name("manual.json")


def reference_table() -> dict[str, Any]:
    """The bundled GUID names and the build they were read from (docs/design/10-normalized-schema.md「GUIDの名前」)."""
    with NAMES_PATH.open(encoding="utf-8") as stream:
        table: dict[str, Any] = json.load(stream)
    return table


def manual_entries() -> dict[str, dict[str, str]]:
    """The hand-written entries by lower-cased, braceless GUID: each has a ``name`` and its ``evidence``."""
    with MANUAL_PATH.open(encoding="utf-8") as stream:
        entries: dict[str, dict[str, str]] = json.load(stream)["entries"]
    return entries


def _merged_names() -> dict[str, str]:
    """``names.json`` and ``manual.json`` as one table; a GUID in both is refused."""
    names: dict[str, str] = dict(reference_table()["names"])
    manual = {guid: entry["name"] for guid, entry in manual_entries().items()}
    if both := sorted(names.keys() & manual.keys()):
        msg = f"shell_folder_names: {both[0]} is in both names.json and manual.json; remove it from manual.json"
        raise ValueError(msg)
    return {**names, **manual}


#: The reference table's names by lower-cased, braceless GUID (SHB-010 checks the files behind it).
_REFERENCE_NAMES: dict[str, str] = _merged_names()

#: dissect.target's table, the last lookup; its keys are not all lower case (ADR-0069).
_DISSECT_NAMES = {guid.lower(): name for guid, name in DESCRIPTIONS.items()}


def table_name(identifier: str) -> tuple[str | None, str | None]:
    """The name the reference table (first) or dissect.target's table gives the ``{…}`` GUID, and which gave it; (None, None) for anything else."""
    if len(identifier) < _BRACED_MIN or not (identifier.startswith("{") and identifier.endswith("}")):
        return None, None
    guid = identifier[1:-1].lower()
    name = _REFERENCE_NAMES.get(guid)
    if name is not None:
        return name, SOURCE_REFERENCE
    name = _DISSECT_NAMES.get(guid)
    return (name, SOURCE_DISSECT) if name is not None else (None, None)


class _GuidNames:
    """Names a ``{…}`` item by the first lookup that holds it (docs/design/10-normalized-schema.md 10.5節「GUIDの名前」, ADR-0076).

    One per hive, because the first lookup reads the ``CLSID`` key of the hive's own root; the second reads the
    host-shared values the scheduler carried over, and a GUID the host's copies disagreed on names nothing there
    and is recorded for ``W_HOST_VALUE_CONFLICT`` (SHB-009).
    """

    def __init__(self, context: RunContext, clsid_root: RegistryKey | None, result: _HiveRows) -> None:
        self._host_values = context.host_values
        self._clsid_root = clsid_root
        self._result = result

    def _host_name(self, key: str, group: str) -> str | None:
        """The host's name for the ``{…}`` key; None when the host holds none, recording the key when its copies disagreed."""
        values = self._host_values.get(group, {})
        if key in values.get("conflicts", ()):
            keys = self._result.conflicted.setdefault(group, [])
            if key not in keys:
                keys.append(key)
            return None
        entry = values.get("entries", {}).get(key)
        return None if entry is None else entry.get("name")

    def _in_hive(self, identifier: str) -> str | None:
        """Rules 1 and 2 of「CLSIDの名前」within the row's hive; the known folder a ``TargetKnownFolder`` points to is named by ``known_folders`` (10.5節).

        The hive's own ``CLSID`` is optional evidence: a key or value broken so that it cannot be read names
        nothing, sends the lookup on to the host values, and is recorded once for the hive.
        """
        try:
            clsid = None if self._clsid_root is None else self._clsid_root.subkey(identifier)
            if clsid is None:
                return None
            default = clsid_names.string_value(clsid.value(""))
            if default is not None and clsid_names.is_folder_name(default):
                return default
            bag = clsid_names.subkey(clsid_names.subkey(clsid, "Instance"), "InitPropertyBag")
            target = None if bag is None else clsid_names.string_value(bag.value("TargetKnownFolder"))
            folder = None if target is None else clsid_names.guid_name(target.strip())
            return None if folder is None else self._host_name(folder, GROUP_KNOWN_FOLDERS)
        except (RegistryFile.RegistryException, struct.error, ValueError):
            self._result.clsid_unreadable = True
            return None

    def name_of(self, identifier: str) -> tuple[str | None, str | None]:
        """``(guid_name, guid_name_source)``: both None for a name that is no GUID and for a GUID no lookup names (SHB-007)."""
        if len(identifier) < _BRACED_MIN or not (identifier.startswith("{") and identifier.endswith("}")):
            return None, None
        if self._clsid_root is not None:
            named = self._in_hive(identifier)
            if named is not None:
                return named, SOURCE_USER_CLASSES
        key = identifier.lower()
        for group in (GROUP_SHELL_FOLDERS, GROUP_KNOWN_FOLDERS):
            named = self._host_name(key, group)
            if named is not None:
                return named, SOURCE_SOFTWARE
        return table_name(identifier)


def _join(parent: str, name: str) -> str:
    """Append ``name`` to a BagMRU path; a name that already ends in a backslash (``C:\\``) takes no separator."""
    if not parent:
        return name
    return f"{parent}{name}" if parent.endswith("\\") else f"{parent}\\{name}"


@dataclass(slots=True)
class _HiveRows:
    """What one hive gave: its rows, and what went wrong on the way."""

    rows: list[dict[str, object]] = field(default_factory=list)
    unparsed: list[tuple[str, str]] = field(default_factory=list)
    #: Per host-value group: the GUIDs whose host copies disagreed and that a row in this hive asked for.
    conflicted: dict[str, list[str]] = field(default_factory=dict)
    #: The hive's CLSID could not be read, so the first GUID lookup named nothing.
    clsid_unreadable: bool = False
    log_recovery_failed: bool = False
    stopped_early: bool = False


def _walk(root: Any, result: _HiveRows, source_file: str, naming: _GuidNames) -> None:  # noqa: ANN401 -- a yarp key
    """Add a row for every numbered value of the ``BagMRU`` tree under ``root``, parents before children."""
    stack: list[tuple[Any, str, str]] = [(root, "", "")]
    while stack:
        key, parent_path, parent_named_path = stack.pop()
        key_path = key.path()
        key_time = _key_time(key)
        positions = _mru_positions(key)
        numbered = sorted((value for value in key.values() if value.name().isascii() and value.name().isdigit()), key=lambda v: int(v.name()))
        children: list[tuple[Any, str, str]] = []
        for value in numbered:
            data = value.data_raw() or b""
            item = decode_item(data)
            path = _join(parent_path, item.name)
            item_guid_name, item_guid_name_source = naming.name_of(item.name)
            named_path = _join(parent_named_path, item_guid_name or item.name)
            subkey = key.subkey(value.name())
            subkey_time = None if subkey is None else _key_time(subkey)
            if item.item_type == "unparsed":
                result.unparsed.append((key_path, value.name()))
            result.rows.append(
                {
                    "events": _events(key_time, subkey_time, item.times),
                    "source_file": source_file,
                    "key_path": key_path,
                    "value_name": value.name(),
                    "mru_position": positions.get(int(value.name())),
                    "node_slot": None if subkey is None else _node_slot(subkey),
                    "path": path,
                    "name": item.name,
                    "item_type": item.item_type,
                    "guid_name": item_guid_name,
                    "guid_name_source": item_guid_name_source,
                    "named_path": named_path,
                    "class_type": data[_CLASS_TYPE_OFFSET] if len(data) >= _CLASS_TYPE_SIZE else None,
                    "short_name": item.short_name,
                    "long_name": item.long_name,
                    "file_size": item.file_size,
                    "file_attributes": item.file_attributes,
                    "mft_entry": item.mft_entry,
                    "mft_sequence": item.mft_sequence,
                    "details": json.dumps(item.details, ensure_ascii=False, separators=(",", ":")) if item.details else None,
                },
            )
            if subkey is not None:
                children.append((subkey, path, named_path))
        stack.extend(reversed(children))


def _hive_logs(hive: Path) -> dict[str, Path]:
    return transaction_logs(hive, LOG_SUFFIXES)


def _recovered(data: bytes, registry: Registry.RegistryHive, hive: Path, logs: dict[str, Path]) -> Registry.RegistryHive:
    """The hive with its logs applied in memory: yarp's own ``recover_auto``, and a single numbered log where it refuses (ADR-0199).

    ``recover_auto`` raises ``AutoRecoveryException`` (``No valid recovery scheme possible``) for a dirty hive that has only
    one of ``.LOG1`` and ``.LOG2``. That log is then replayed alone, and when it cannot be, the hive is opened again from its
    original bytes (a replay that fails halfway leaves the instance changed) and ``.LOG`` is replayed alone. Raises what yarp
    raises when nothing could be applied; the caller reads the hive as it is.
    """
    by_suffix = {suffix: logs.get(f"{hive.name}{suffix}") for suffix in LOG_SUFFIXES}
    numbered = [path for suffix in (".LOG1", ".LOG2") if (path := by_suffix[suffix]) is not None]
    if len(numbered) != 1 or not registry.registry_file.baseblock.is_file_dirty:
        registry.recover_auto(*(io.BytesIO(path.read_bytes()) if path is not None else None for path in by_suffix.values()))
        return registry
    try:
        content = numbered[0].read_bytes()
        file_type = struct.unpack_from("<I", content, _LOG_FILE_TYPE_OFFSET)[0] if len(content) >= _LOG_FILE_TYPE_OFFSET + 4 else None
        if file_type == RegistryFile.FILE_TYPE_LOG_NEW:
            registry.recover_new(io.BytesIO(content))
            _require_an_entry_applied(registry)
        else:
            registry.recover_old(io.BytesIO(content))
    except (OSError, RegistryFile.RegistryException):
        single = by_suffix[".LOG"]
        if single is None:
            raise
        registry = Registry.RegistryHive(io.BytesIO(data))
        if registry.recover_auto(io.BytesIO(single.read_bytes()), None, None).is_new_log:
            _require_an_entry_applied(registry)
    return registry


def _require_an_entry_applied(registry: Registry.RegistryHive) -> None:
    """yarp returns normally from a new-format log whose first entry has a wrong hash, having applied nothing: that is a failure."""
    if registry.registry_file.last_sequence_number is None:
        msg = "the log held no entry that could be applied"
        raise RegistryFile.RecoveryException(msg)


def _read_hive(hive: Path, logs: dict[str, Path], source_file: str, result: _HiveRows, context: RunContext) -> bool:
    """Open the hive (with its logs applied in memory when it has them) and walk it; False if it cannot be opened."""
    try:
        data = hive.read_bytes()
        registry = Registry.RegistryHive(io.BytesIO(data))
    except (OSError, RegistryFile.RegistryException):
        return False

    if logs:
        try:
            registry = _recovered(data, registry, hive, logs)
        except (OSError, RegistryFile.RegistryException):
            # The hive may have been changed halfway; read it again from the bytes as they are.
            result.log_recovery_failed = True
            registry = Registry.RegistryHive(io.BytesIO(data))

    try:
        # The first GUID lookup reads the CLSID key at the hive's own root, which is where UsrClass.dat keeps it; a hive
        # without one (NTUSER.DAT) starts at the host values (design 10.5「GUIDの名前」). A CLSID that cannot be read at
        # all is the same no-evidence case, recorded once, and the rows the hive holds are still read.
        try:
            clsid_root = registry.find_key("CLSID")
        except (RegistryFile.RegistryException, struct.error, ValueError):
            clsid_root = None
            result.clsid_unreadable = True
        naming = _GuidNames(context, clsid_root, result)
        for root_path in BAGMRU_ROOTS:
            root = registry.find_key(root_path)
            if root is not None:
                _walk(root, result, source_file, naming)
    except (RegistryFile.RegistryException, struct.error, ValueError):
        result.stopped_early = True
    return True


@dataclass(slots=True)
class _Scan:
    """The rows of every hive of one artifact, and what went wrong with the hives that gave them."""

    rows: list[dict[str, object]] = field(default_factory=list)
    opened: int = 0
    unreadable: list[str] = field(default_factory=list)
    recovery_failed: list[str] = field(default_factory=list)
    dirty_without_logs: list[Path] = field(default_factory=list)
    #: Per hive: its name, the key and name of its first unparsed value, and how many there were.
    unparsed: list[tuple[str, tuple[str, str], int]] = field(default_factory=list)
    #: Per host-value group: the GUIDs whose host copies disagreed and that a row actually asked for.
    conflicted: dict[str, list[str]] = field(default_factory=dict)
    #: Per hive that named nothing from its own CLSID: the hives whose CLSID could not be read.
    clsid_unreadable: list[str] = field(default_factory=list)


class ShellBagRunner(ChildTableRunner):
    """Reads the ``BagMRU`` trees of ``registry_hive`` and ``registry_dir`` into shellbag_access records."""

    supported_artifact_types = (ArtifactType.REGISTRY_HIVE, ArtifactType.REGISTRY_DIR)
    merge_operation = "shellbag merge"
    runner_version = 8
    host_value_groups = (GROUP_SHELL_FOLDERS, GROUP_KNOWN_FOLDERS)

    @staticmethod
    def _iter_hives(artifact_path: Path) -> Iterator[Path]:
        # An old-format log carries the hive signature too, and is not a hive.
        return (hive for hive in iter_hives(artifact_path) if not hive.name.lower().endswith(".log"))

    @staticmethod
    def _scan(hives: list[Path], artifact_path: Path, *, context: RunContext, with_logs: bool) -> _Scan:
        scan = _Scan()
        for hive in hives:
            raise_if_canceled(f"reading {hive.name}")
            source_file = display_name(hive, artifact_path)
            logs = _hive_logs(hive) if with_logs else {}
            if is_dirty(hive) and not logs:
                scan.dirty_without_logs.append(hive)
            result = _HiveRows()
            if not _read_hive(hive, logs, source_file, result, context):
                scan.unreadable.append(source_file)
                continue
            scan.opened += 1
            if result.log_recovery_failed:
                scan.recovery_failed.append(source_file)
            if result.stopped_early:
                scan.unreadable.append(source_file)
            if result.unparsed:
                scan.unparsed.append((source_file, result.unparsed[0], len(result.unparsed)))
            for group, keys in result.conflicted.items():
                seen = scan.conflicted.setdefault(group, [])
                seen.extend(key for key in keys if key not in seen)
            if result.clsid_unreadable:
                scan.clsid_unreadable.append(source_file)
            scan.rows.extend(result.rows)
        return scan

    def _warnings(self, scan: _Scan, *, context: RunContext, artifact_path: Path, with_logs: bool) -> list[str]:
        remedy = (
            ""
            if with_logs
            else "a single hive file is read without its transaction logs; register a directory artifact (registry_dir) holding the hive and its .LOG1/.LOG2"
        )
        warnings = dirty_hive_warnings(scan.dirty_without_logs, artifact_path, with_logs=with_logs, remedy=remedy)
        for code, reason, names in (
            (W_LOG_RECOVERY_FAILED, "the transaction logs could not be applied; the hive was read as it is", scan.recovery_failed),
            (W_HIVE_UNREADABLE, "the file has the hive signature but could not be read", scan.unreadable),
        ):
            if names:
                warnings.append(
                    source_warning(code, capability=context.capability, source=self.source_name, reason=reason, count=len(names), first=names[0]),
                )
        warnings.extend(
            source_warning(
                W_ITEM_UNPARSED,
                capability=context.capability,
                source=self.source_name,
                reason=f"key_path={key_path} value_name={value_name}",
                count=count,
                first=source_file,
            )
            for source_file, (key_path, value_name), count in scan.unparsed
        )
        if scan.clsid_unreadable:
            warnings.append(
                source_warning(
                    W_CLSID_UNREADABLE,
                    capability=context.capability,
                    source=self.source_name,
                    reason="the hive's CLSID key could not be read; the first GUID lookup named nothing",
                    count=len(scan.clsid_unreadable),
                    first=scan.clsid_unreadable[0],
                ),
            )
        warnings.extend(
            f"{W_HOST_VALUE_CONFLICT}: capability={context.capability} source={self.source_name} group={group} count={len(keys)} first={keys[0]}"
            for group, keys in sorted(scan.conflicted.items())
        )
        return warnings

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: the hives are read in-process (see module docstring).
        del tool_path
        require_input_path(artifact_path, "registry hive")
        hives = list(self._iter_hives(artifact_path))
        if not hives:
            msg = f"E_INPUT_NOT_FOUND: no registry hive in {artifact_path}"
            raise FileNotFoundError(msg)

        with_logs = uses_logs(artifact_path, None)
        scan = self._scan(hives, artifact_path, context=context, with_logs=with_logs)
        if not scan.opened:
            msg = f"{E_HIVE_INVALID}: none of the {len(hives)} registry hives in {artifact_path} could be opened; first: {scan.unreadable[0]}"
            raise RuntimeError(msg)
        context.warnings.extend(self._warnings(scan, context=context, artifact_path=artifact_path, with_logs=with_logs))
        records = ({"_source": self.source_name, "_artifact_id": context.artifact_id, "_host_id": context.host_id, **row} for row in scan.rows)
        return self._merge_and_export(context=context, incoming=records)


__all__ = ["BAGMRU_ROOTS", "ShellBagRunner", "decode_item"]
