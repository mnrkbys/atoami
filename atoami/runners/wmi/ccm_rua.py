# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``ccm_recently_used_apps`` from the CIM repository (``C:\\Windows\\System32\\wbem\\Repository``).

``CCM_RecentlyUsedApps`` is what the Configuration Manager (SCCM / MECM) client's software
metering agent writes when a program runs: the binary's path, the account that launched it,
a cumulative launch count, and the version metadata of the file.  It survives the deletion
of the executable, which is what makes it execution evidence rather than an inventory
(docs/design/10-normalized-schema.md 10.7).

The class lives in the same repository as the permanent event subscriptions, so this runner
shares ``_cim_reader`` with ``dissect_cim`` and differs only in which classes it asks the
walk for.  A host without the Configuration Manager client has no instances at all, and
zero records is the normal outcome there rather than a failure.

The runner drives no external process, so the raw JSONL it writes is the evidence
preservation output the runner contract requires (docs/design/08-runner-contract.md
「外部プロセスを持たないRunnerのraw出力規約」).
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, NamedTuple

from atoami.runners.base import BaseRunner
from atoami.runners.common import _normalize_to_iso_z, _to_unix_ms, safe_int, write_raw_jsonl
from atoami.runners.wmi._cim_reader import scan_repository
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from atoami.runners.base import RunContext

__all__ = [
    "RAW_FILENAME",
    "RAW_TOOL_NAME",
    "RUA_CLASS",
    "RUA_CLASSES",
    "W_TIMESTAMP_UNPARSED",
    "CcmRecentlyUsedAppsRunner",
    "build_rua_records",
    "join_folder_and_file",
    "read_cim_datetime",
]

#: ``LastUsedTime`` was present but could not be resolved to a UTC instant.  Aggregated
#: into one warning per run: one host can hold hundreds of instances
#: (docs/design/14-quality-and-ops.md 14.2, 「warning code定義」のWMI系Runner).
W_TIMESTAMP_UNPARSED = "W_WMI_TIMESTAMP_UNPARSED"

#: The one class this capability extracts.  Known to live in
#: ``root\\ccm\\SoftwareMeteringAgent``, but the namespace is not assumed: every namespace
#: is walked and the one an instance came from is stored (10.7節).
RUA_CLASS = "CCM_RecentlyUsedApps"
RUA_CLASSES = (RUA_CLASS,)

#: ``raw/<RAW_TOOL_NAME>/<RAW_FILENAME>`` -- named after the parser, matching the
#: ``raw/<tool>/`` convention every other runner follows.  The capability directory keeps
#: this apart from the subscriptions runner's file of the same parser name.
RAW_TOOL_NAME = "dissect_cim"
RAW_FILENAME = "ccm_recently_used_apps.jsonl"

#: Every record documents an execution, so ``action`` is constant (10.4節の`prefetch_execution`と同じ扱い).
ACTION_EXECUTE = "EXECUTE"

#: Properties promoted to a normalized column, and so not repeated in ``details``.
#: ``LastUsedTime`` is deliberately absent: the column holds the UTC-converted value while
#: the property holds the original offset spelling, which is the only record of it.
_PROMOTED_PROPERTIES = frozenset(
    {
        "FolderPath",
        "ExplorerFileName",
        "OriginalFileName",
        "LastUserName",
        "LaunchCount",
        "FileSize",
        "FileVersion",
        "ProductName",
        "ProductVersion",
        "CompanyName",
        "FileDescription",
    },
)

#: CIM datetime: ``yyyymmddHHMMSS.ffffff±UUU``, where ``UUU`` is the offset from UTC in
#: *minutes* (``+540`` for UTC+9).  The grammar also allows ``*`` in any field it does not
#: know, which is why a non-matching value is a documented outcome rather than corruption
#: (ADR-0011).
_CIM_DATETIME_RE = re.compile(r"^(?P<digits>\d{14})\.(?P<fraction>\d{6})(?P<sign>[+-])(?P<offset>\d{3})$")

#: An all-zero date and time means the field was never written.  Like FILETIME 0 in
#: ``wmi_subscriptions``, that is an absence rather than an instant, and not a warning.
_NEVER_WRITTEN = "0" * 14

_MINUTES_PER_HOUR = 60


class CimDatetime(NamedTuple):
    """One CIM datetime value, resolved.

    ``undecodable`` separates "the agent never wrote this" from "the value is there and
    cannot be read": only the latter is worth a warning (ADR-0011).
    """

    #: ISO 8601 UTC text, or None when the value yielded no instant.
    timestamp: str | None
    #: The value was present, was not the never-written form, and still could not be read.
    undecodable: bool


def read_cim_datetime(value: object) -> CimDatetime:
    """Resolve a CIM datetime string to ISO 8601 UTC.

    The offset carried in the value decides the conversion; the host's timezone is never
    consulted and UTC is never assumed for a value that does not say so (ADR-0011).
    """
    if not isinstance(value, str) or not value.strip():
        return CimDatetime(None, undecodable=False)

    match = _CIM_DATETIME_RE.match(value.strip())
    if match is None:
        return CimDatetime(None, undecodable=True)

    digits = match["digits"]
    if digits == _NEVER_WRITTEN:
        return CimDatetime(None, undecodable=False)

    offset_minutes = int(match["offset"]) * (-1 if match["sign"] == "-" else 1)
    iso_text = (
        f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}T{digits[8:10]}:{digits[10:12]}:{digits[12:14]}"
        f".{match['fraction']}{_format_offset(offset_minutes)}"
    )

    # None here means the digits parse as a shape but not as a date -- month 13, day 32.
    timestamp = _normalize_to_iso_z(iso_text)
    return CimDatetime(timestamp, undecodable=timestamp is None)


def _format_offset(minutes: int) -> str:
    """Render an offset given in minutes as ``±HH:MM``."""
    sign = "-" if minutes < 0 else "+"
    magnitude = abs(minutes)
    return f"{sign}{magnitude // _MINUTES_PER_HOUR:02d}:{magnitude % _MINUTES_PER_HOUR:02d}"


def join_folder_and_file(folder_path: object, file_name: object) -> str | None:
    """Join ``FolderPath`` and ``ExplorerFileName`` into the full path of the executable.

    Returns None unless both halves are present: a path built from one of them would be a
    value the evidence does not contain.  Exactly one trailing separator is removed, so a
    volume root (``C:\\``) keeps its own (10.7節「`path`の導出」).
    """
    folder = _text(folder_path)
    name = _text(file_name)
    if not folder or not name:
        return None
    return folder.removesuffix("\\") + "\\" + name


def build_rua_records(
    *,
    instances: Iterable[dict[str, Any]],
    context: RunContext,
    source_name: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Normalize CIM instances into ``ccm_recently_used_apps`` records.

    Takes the neutral dictionaries ``_cim_reader`` produces, so the whole normalization can
    be exercised without a CIM repository.  Returns the records together with the
    ``W_WMI_TIMESTAMP_UNPARSED`` warning, aggregated over the run.
    """
    records: list[dict[str, Any]] = []
    undecodable = 0

    for instance in instances:
        if instance.get("class_name") != RUA_CLASS:
            continue
        record, last_used = _build_record(instance=instance, context=context, source_name=source_name)
        undecodable += int(last_used.undecodable)
        records.append(record)

    warnings = []
    if undecodable:
        warnings.append(
            f"{W_TIMESTAMP_UNPARSED}: {undecodable} of {len(records)} records carry a LastUsedTime "
            f"that could not be resolved to UTC; the raw value is kept in details.LastUsedTime",
        )
    return records, warnings


def _build_record(
    *,
    instance: dict[str, Any],
    context: RunContext,
    source_name: str,
) -> tuple[dict[str, Any], CimDatetime]:
    """Build one normalized record, returning it with how its ``LastUsedTime`` resolved."""
    properties: dict[str, Any] = dict(instance.get("properties") or {})
    last_used = read_cim_datetime(properties.get("LastUsedTime"))

    record = {
        "_host_id": context.host_id,
        "_artifact_id": context.artifact_id,
        "_source": source_name,
        "action": ACTION_EXECUTE,
        "timestamp": last_used.timestamp,
        "timestamp_unix_ms": _to_unix_ms(last_used.timestamp) if last_used.timestamp else None,
        "namespace": instance.get("namespace"),
        "instance_key": instance.get("instance_key"),
        "key_status": instance.get("key_status"),
        "path": join_folder_and_file(properties.get("FolderPath"), properties.get("ExplorerFileName")),
        "folder_path": _text(properties.get("FolderPath")),
        "file_name": _text(properties.get("ExplorerFileName")),
        "original_file_name": _text(properties.get("OriginalFileName")),
        "last_user_name": _text(properties.get("LastUserName")),
        "launch_count": safe_int(properties.get("LaunchCount")),
        "size": safe_int(properties.get("FileSize")),
        "file_version": _text(properties.get("FileVersion")),
        "product_name": _text(properties.get("ProductName")),
        "product_version": _text(properties.get("ProductVersion")),
        "company_name": _text(properties.get("CompanyName")),
        "file_description": _text(properties.get("FileDescription")),
        "details": _build_details(instance=instance, properties=properties),
    }
    return record, last_used


def _build_details(*, instance: dict[str, Any], properties: dict[str, Any]) -> dict[str, Any]:
    """Collect everything normalization did not promote to a column."""
    details: dict[str, Any] = {name: value for name, value in properties.items() if name not in _PROMOTED_PROPERTIES}
    details["ts1_raw"] = instance.get("ts1_raw")
    details["ts2_raw"] = instance.get("ts2_raw")
    details["ts1"] = _normalize_to_iso_z(instance["ts1"]) if isinstance(instance.get("ts1"), str) else None
    details["ts2"] = _normalize_to_iso_z(instance["ts2"]) if isinstance(instance.get("ts2"), str) else None
    details["instance_key_properties"] = instance.get("instance_key_properties") or {}
    return details


def _text(value: object) -> str | None:
    """Return a property as text, mapping absence to None rather than an empty string."""
    return value if isinstance(value, str) else None


class CcmRecentlyUsedAppsRunner(BaseRunner):
    """Parses ``CCM_RecentlyUsedApps`` into the flat ``ccm_recently_used_apps`` table."""

    supported_artifact_types = (ArtifactType.WMI_REPOSITORY_DIR,)
    merge_operation = "ccm_recently_used_apps merge"
    runner_version = 2

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: the repository is parsed in-process (see module docstring).
        del tool_path
        scan = scan_repository(artifact_path, classes=RUA_CLASSES)
        context.warnings.extend(scan.warnings)
        self._write_raw(context=context, instances=scan.instances)

        records, warnings = build_rua_records(instances=scan.instances, context=context, source_name=self.source_name)
        context.warnings.extend(warnings)
        return self._merge_and_export(context=context, incoming=records)

    def _write_raw(self, *, context: RunContext, instances: Sequence[dict[str, Any]]) -> None:
        """Write every parsed instance to ``raw/dissect_cim/ccm_recently_used_apps.jsonl``.

        It holds every property of every instance, including the ones normalization drops
        and the original spelling of ``LastUsedTime``, so ``normalized.sqlite`` can be
        rebuilt from it without re-reading the repository (docs/design/08-runner-contract.md).
        """
        write_raw_jsonl(self.raw_dir(context, RAW_TOOL_NAME) / RAW_FILENAME, instances)
