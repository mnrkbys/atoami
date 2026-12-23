# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The shared proto database capability of the browser runners: one row per LevelDB record of ``shared_proto_db`` and its ``metadata`` (ADR-0125).

Several Chromium features (clients) keep their own protobuf in this one LevelDB. A data key is the client's ``ProtoDbType`` number, ``_`` and the
client's own key; the ``metadata`` directory keeps each client's ``SharedDBMetadataProto`` under ``<number>_`` and the whole database's under
``__global`` (``components/leveldb_proto/``, commit ``c395e00902199ca565d42f97edfb8fd7dfc41dd6``). DownloadDB, DownloadService and
FeatureEngagement are decoded from their ``.proto`` files; the other clients keep their value as hexadecimal.

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumの共有protoデータベース」.
"""

from __future__ import annotations

import dataclasses
import json
import re
import struct
from typing import TYPE_CHECKING, Any

from atoami.runners.browser import protobuf as pb
from atoami.runners.browser.dom_storage import Scan, directory_files
from atoami.runners.browser.proto_schema import Schema, decode_message
from atoami.runners.browser.rows import Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from atoami.runners.browser.leveldb import Record

#: ``ProtoDbTypeToString`` of ``shared_proto_database_client_list.cc`` by the numbers of ``ProtoDbType``.
CLIENTS = {
    0: "TestDatabase0",
    1: "TestDatabase1",
    2: "TestDatabase2",
    3: "FeatureEngagementTrackerEventStore",
    4: "FeatureEngagementTrackerAvailabilityStore",
    5: "UsageStatsWebsiteEvent",
    6: "UsageStatsSuspension",
    7: "UsageStatsTokenMapping",
    8: "DomDistillerStore",
    9: "DownloadService",
    10: "CachedImageFetcherDatabase",
    11: "FeedContentDatabase",
    12: "FeedJournalDatabase",
    13: "NTPSnippets",
    14: "NTPSnippetImages",
    15: "NotificationSchedulerIcons",
    16: "NotificationSchedulerImpressions",
    17: "NotificationSchedulerNotifications",
    18: "BudgetManager",
    19: "StrikeService",
    20: "PreviewsHintCacheStore",
    21: "DownloadDB",
    22: "VideoDecodeStatsDB",
    23: "PrintJobDatabase",
    24: "GCMKeyStore",
    25: "Metadata",
    26: "FeedStreamDatabase",
    27: "PersistedStateDatabase",
    28: "UpboardingQueryTileStore",
    29: "NearbySharePublicCertificateDatabase",
    30: "VideoTutorialsDatabase",
    31: "FeedKeyValueDatabase",
    32: "CartDatabase",
    33: "CommerceSubscriptionDatabase",
    34: "MerchantTrustSignalEventDatabase",
    35: "ShareHistoryDatabase",
    36: "ShareRankingDatabase",
    37: "SegmentInfoDatabase",
    38: "SignalDatabase",
    39: "SignalStorageConfigDatabase",
    40: "VideoTutorialsV2Database",
    41: "CouponDatabase",
    42: "PageEntityMetadataDatabase",
    43: "WebrtcVideoStatsDB",
    44: "PersistentOriginTrials",
    45: "NearbyPresenceLocalPublicCredentialDatabase",
    46: "NearbyPresencePrivateCredentialDatabase",
    47: "NearbyPresenceRemotePublicCredentialDatabase",
    48: "DiscountsDatabase",
    49: "CommerceParcelTrackingDatabase",
    50: "ClientCertificatesDatabase",
    51: "AutofillAiModelCache",
    52: "DiscountInfosDatabase",
    53: "NotificationTelemetryStore",
    54: "RecordReplay",
}
FEATURE_ENGAGEMENT_EVENT, FEATURE_ENGAGEMENT_AVAILABILITY, DOWNLOAD_SERVICE, DOWNLOAD_DB = 3, 4, 9, 21
_DATA_KEY = re.compile(rb"([0-9]+)_(.*)", re.DOTALL)
_METADATA_KEY = re.compile(rb"([0-9]+)_")
#: A client number is a 32-bit enum value; a longer number is not a client of any key Chromium writes.
_MAX_CLIENT = (1 << 31) - 1
_GLOBAL_KEY = b"__global"
_METADATA_DIRECTORY = "metadata"
#: DownloadDB writes "no time" as -1.
_NO_TIME = -1

# ----------------------------------------------------------------------
# Schemas (the .proto files named in ADR-0125)
# ----------------------------------------------------------------------

_HEADER: Schema = {1: ("key", "string"), 2: ("value", "string")}
_SHARED_DB_METADATA: Schema = {1: ("corruptions", "number"), 3: ("migration_status", "number"), 4: ("failure_count", "number")}
_RECEIVED_SLICE: Schema = {1: ("offset", "number"), 2: ("received_bytes", "number"), 3: ("finished", "bool")}
_UKM_INFO: Schema = {1: ("download_source", "number"), 2: ("ukm_download_id", "number")}
_IN_PROGRESS_INFO: Schema = {
    1: ("url_chain", "strings"),
    2: ("referrer_url", "string"),
    3: ("site_url", "string"),
    4: ("tab_url", "string"),
    5: ("tab_referrer_url", "string"),
    6: ("fetch_error_body", "bool"),
    7: ("request_headers", ("repeat", _HEADER)),
    8: ("etag", "string"),
    9: ("last_modified", "string"),
    10: ("total_bytes", "number"),
    11: ("mime_type", "string"),
    12: ("original_mime_type", "string"),
    13: ("current_path", "hex"),
    14: ("target_path", "hex"),
    15: ("received_bytes", "number"),
    16: ("start_time", "number"),
    17: ("end_time", "number"),
    18: ("received_slices", ("repeat", _RECEIVED_SLICE)),
    19: ("hash", "hex"),
    20: ("transient", "bool"),
    21: ("state", "number"),
    22: ("danger_type", "number"),
    23: ("interrupt_reason", "number"),
    24: ("paused", "bool"),
    25: ("metered", "bool"),
    26: ("bytes_wasted", "number"),
    27: ("auto_resume_count", "number"),
    28: ("download_schedule", "hexmessage"),
    30: ("credentials_mode", "number"),
    31: ("range_request_from", "number"),
    32: ("range_request_to", "number"),
    33: ("serialized_embedder_download_data", "string"),
    35: ("fetched_via_service_worker", "bool"),
    36: ("fetch_request_mode", "number"),
}
_DOWNLOAD_INFO: Schema = {
    1: ("guid", "string"),
    2: ("id", "number"),
    3: ("ukm_info", _UKM_INFO),
    4: ("in_progress_info", _IN_PROGRESS_INFO),
}
_DOWNLOAD_DB_ENTRY: Schema = {1: ("download_info", _DOWNLOAD_INFO)}
_REQUEST_PARAMS: Schema = {
    1: ("url", "string"),
    2: ("method", "string"),
    3: ("headers", ("repeat", _HEADER)),
    4: ("fetch_error_body", "bool"),
    5: ("require_safety_checks", "bool"),
    6: ("credentials_mode", "number"),
    7: ("fetch_request_mode", "number"),
}
_SERVICE_ENTRY: Schema = {
    1: ("name_space", "number"),
    2: ("guid", "string"),
    3: ("scheduling_params", "hexmessage"),
    4: ("request_params", _REQUEST_PARAMS),
    5: ("state", "number"),
    6: ("target_file_path", "string"),
    7: ("create_time", "number"),
    8: ("completion_time", "number"),
    9: ("attempt_count", "number"),
    10: ("traffic_annotation", "number"),
    11: ("bytes_downloaded", "number"),
    12: ("last_cleanup_check_time", "number"),
    14: ("resumption_count", "number"),
    15: ("has_upload_data", "bool"),
    16: ("url_chain", "strings"),
    17: ("response_headers", "string"),
    18: ("did_received_response", "bool"),
    19: ("require_response_headers", "bool"),
    20: ("custom_data", ("repeat", _HEADER)),
}
_EVENT: Schema = {
    1: ("name", "string"),
    2: ("events", ("repeat", {1: ("day", "number"), 2: ("count", "number"), 3: ("snooze_count", "number")})),
    3: ("last_snooze_time_us", "number"),
    4: ("snooze_dismissed", "bool"),
}
_AVAILABILITY: Schema = {1: ("feature_name", "string"), 2: ("day", "number")}

# ----------------------------------------------------------------------
# Paths (base::FilePath::WriteToPickle)
# ----------------------------------------------------------------------

_PICKLE_HEADER = 4
_INT = struct.Struct("<i")


def _padded(size: int) -> int:
    return (size + 3) & ~3


def _candidates(payload: bytes) -> list[str]:
    """The paths a pickled ``FilePath`` can be read as: each layout whose length matches the payload, that is text and holds no NUL.

    Windows writes the length in characters and UTF-16LE, the others the length in bytes and the bytes. The pickle pads to 4 bytes, so a short
    path can fit both layouts; a candidate that is not valid text or that contains NUL (a ``FilePath`` never does) is dropped.
    """
    if len(payload) < _INT.size:
        return []
    (length,) = _INT.unpack_from(payload)
    found: list[str] = []
    for unit, encoding in ((2, "utf-16-le"), (1, "utf-8")):
        size = length * unit
        if length < 0 or len(payload) != _INT.size + _padded(size):
            continue
        try:
            text = payload[_INT.size : _INT.size + size].decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\0" not in text and text not in found:
            found.append(text)
    return found


def _path(fields: Fields, column: str, held: object) -> None:
    """A pickled path (as lowercase hexadecimal) into ``column``; one that is not read as exactly one path is null with its bytes in the details."""
    if not isinstance(held, str):
        return
    raw = bytes.fromhex(held)
    sized = len(raw) >= _PICKLE_HEADER and struct.unpack_from("<I", raw)[0] == len(raw) - _PICKLE_HEADER
    found = _candidates(raw[_PICKLE_HEADER:]) if sized else []
    if len(found) == 1:
        fields.values[column] = found[0]
    else:
        fields.note("undecodable_columns", column, held)


# ----------------------------------------------------------------------
# Rows
# ----------------------------------------------------------------------


def _finish(fields: Fields, decoded: dict[str, object], unknowns: pb.Unknowns) -> None:
    if decoded:
        fields.values["fields"] = json.dumps(decoded, ensure_ascii=False, separators=(",", ":"))
    if unknowns.found:
        fields.details["unknown_fields"] = unknowns.as_details()


def _urls(fields: Fields, chain: object, fallback: object = None) -> None:
    """``url_chain`` as a JSON array and ``url``, the chain's last URL or, without a chain, ``fallback``."""
    if isinstance(chain, list) and chain:
        fields.values["url_chain"] = json.dumps(chain, ensure_ascii=False, separators=(",", ":"))
        fields.values["url"] = chain[-1]
    elif isinstance(fallback, str):
        fields.values["url"] = fallback


def _time(read: Read, fields: Fields, column: str, stamp: object, *, no_time: int | None = None) -> None:
    if isinstance(stamp, int) and stamp != no_time:
        fill_time(fields, next(c for c in read.capability.columns if c.name == column), stamp)


def _download_db(read: Read, fields: Fields, decoded: dict[str, Any]) -> None:
    info = decoded.pop("download_info", None)
    if not isinstance(info, dict):
        return
    for key, column in (("guid", "download_guid"), ("id", "download_id")):
        if key in info:
            fields.values[column] = info.pop(key)
    progress = info.get("in_progress_info")
    if isinstance(progress, dict):
        _urls(fields, progress.pop("url_chain", None))
        for name in (
            "referrer_url",
            "tab_url",
            "tab_referrer_url",
            "mime_type",
            "original_mime_type",
            "total_bytes",
            "received_bytes",
            "state",
            "danger_type",
            "interrupt_reason",
        ):
            if name in progress:
                fields.values[name] = progress.pop(name)
        for name in ("current_path", "target_path"):
            _path(fields, name, progress.pop(name, None))
        _time(read, fields, "download_start_time", progress.pop("start_time", None), no_time=_NO_TIME)
        _time(read, fields, "download_end_time", progress.pop("end_time", None), no_time=_NO_TIME)
        if not progress:
            del info["in_progress_info"]
    decoded.update(info)


def _download_service(read: Read, fields: Fields, decoded: dict[str, Any]) -> None:
    if "guid" in decoded:
        fields.values["download_guid"] = decoded.pop("guid")
    params = decoded.get("request_params")
    _urls(fields, decoded.pop("url_chain", None), params.get("url") if isinstance(params, dict) else None)
    if "target_file_path" in decoded:
        fields.values["target_path"] = decoded.pop("target_file_path")
    _time(read, fields, "entry_create_time", decoded.pop("create_time", None))
    _time(read, fields, "entry_completion_time", decoded.pop("completion_time", None))


def _feature_name(_read: Read, fields: Fields, decoded: dict[str, Any]) -> None:
    name = decoded.pop("name", None) if "name" in decoded else decoded.pop("feature_name", None)
    if name is not None:
        fields.values["feature_name"] = name


_DECODED = {
    DOWNLOAD_DB: (_DOWNLOAD_DB_ENTRY, _download_db),
    DOWNLOAD_SERVICE: (_SERVICE_ENTRY, _download_service),
    FEATURE_ENGAGEMENT_EVENT: (_EVENT, _feature_name),
    FEATURE_ENGAGEMENT_AVAILABILITY: (_AVAILABILITY, _feature_name),
}


def _decode(read: Read, fields: Fields, value: bytes, schema: Schema, fill: Any) -> None:  # noqa: ANN401 -- a column filler
    """Decode ``value`` as ``schema`` into the columns ``fill`` names and ``fields``; an unreadable value is kept as hexadecimal."""
    unknowns = pb.Unknowns()
    staged = Fields()
    try:
        decoded = decode_message(value, schema, unknowns, "")
        if fill is not None:
            fill(read, staged, decoded)
        _finish(staged, decoded, unknowns)
    except pb.Unreadable:
        fields.details["unparsed_value"] = value.hex()
        return
    fields.values.update(staged.values)
    fields.times.update(staged.times)
    fields.details.update(staged.details)


def _classify(fields: Fields, key: bytes, *, metadata: bool) -> str:
    """The kind of record a key is, with the client; ``other`` for no known shape."""
    if metadata:
        if key == _GLOBAL_KEY:
            return "global_metadata"
        found = _METADATA_KEY.fullmatch(key)
        if found is not None and _is_client(found[1]):
            _client(fields, int(found[1]))
            return "metadata"
    else:
        found = _DATA_KEY.fullmatch(key)
        if found is not None and _is_client(found[1]):
            _client(fields, int(found[1]))
            try:
                fields.values["entry_key"] = found[2].decode("utf-8")
            except UnicodeDecodeError:
                fields.values["raw_key"] = key.hex()
            return "data"
    fields.values["raw_key"] = key.hex()
    return "other"


def _is_client(digits: bytes) -> bool:
    """Whether the digits are a client number: a number too long to be one is not converted at all."""
    return len(digits) <= len(str(_MAX_CLIENT)) and int(digits) <= _MAX_CLIENT


def _client(fields: Fields, number: int) -> None:
    fields.values["client_id"] = number
    fields.values["client"] = CLIENTS.get(number)


def _record_fields(read: Read, record: Record, *, metadata: bool) -> Fields:
    fields = Fields()
    kind = _classify(fields, record.key, metadata=metadata)
    fields.values["record_kind"] = kind
    value = record.value
    if value is None or kind == "other":
        return fields
    if kind in ("metadata", "global_metadata"):
        _decode(read, fields, value, _SHARED_DB_METADATA, None)
    elif fields.values.get("client_id") in _DECODED:
        schema, fill = _DECODED[fields.values["client_id"]]  # type: ignore[index]
        _decode(read, fields, value, schema, fill)
    else:
        fields.values["value"] = value.hex()
    return fields


def shared_proto_db_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the records of the LevelDB directory ``read.source`` (``shared_proto_db`` or its ``metadata``)."""
    metadata = read.source.path.name == _METADATA_DIRECTORY
    scan = Scan(read, directory_files(read))
    scan.newest()
    reads: dict[Path, Read] = {}
    for path, record in scan.records():
        file_read = reads.get(path)
        if file_read is None:
            file_read = reads[path] = Read(read.capability, dataclasses.replace(read.source, path=path, relative=scan.relative[path]), read.notes)
        fields = _record_fields(file_read, record, metadata=metadata)
        fields.values.update(
            record_offset=record.offset,
            sequence=record.sequence,
            operation=record.operation,
            is_latest=int(scan.latest.get(record.key) == record.sequence),
        )
        yield shape(file_read, record.row_id, None, fields)
