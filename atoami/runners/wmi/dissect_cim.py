# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``wmi_subscriptions`` from the CIM repository (``C:\\Windows\\System32\\wbem\\Repository``).

A WMI permanent event subscription is three objects: an ``__EventFilter`` holding the
WQL that decides when to fire, a consumer holding what to execute, and a
``__FilterToConsumerBinding`` joining them.  All three are emitted, including the ones
no binding reaches: a half-deleted or half-created subscription leaves exactly that
residue, and emitting only bindings would hide it (docs/design/10-normalized-schema.md 10.7).

The runner drives no external process.  Parsing lives behind ``_cim_reader`` so this
module holds only normalization, and the raw JSONL it writes is the evidence-preservation
output the runner contract requires (docs/design/08-runner-contract.md「外部プロセスを持たない
Runnerのraw出力規約」).
"""

from __future__ import annotations

import re
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from atoami.runners.base import BaseRunner
from atoami.runners.common import _normalize_to_iso_z, _to_unix_ms, write_raw_jsonl
from atoami.runners.wmi._cim_reader import format_sid, scan_repository
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from atoami.runners.base import RunContext

__all__ = [
    "BINDING_CLASS",
    "CONSUMER_CLASSES",
    "FILTER_CLASS",
    "RAW_FILENAME",
    "RAW_TOOL_NAME",
    "SUBSCRIPTION_CLASSES",
    "W_BINDING_UNRESOLVED",
    "DissectCimRunner",
    "build_wmi_records",
    "parse_object_reference",
]

W_BINDING_UNRESOLVED = "W_WMI_BINDING_UNRESOLVED"

#: ``__FilterToConsumerBinding``: ties one filter to one consumer.
BINDING_CLASS = "__FilterToConsumerBinding"
#: ``__EventFilter``: the WQL query that decides when the consumer fires.
FILTER_CLASS = "__EventFilter"
#: Consumer classes that execute attacker-controlled content.  The other standard
#: consumers (``NTEventLogEventConsumer``, ``SMTPEventConsumer``, ``LogFileEventConsumer``)
#: write rather than execute and are out of scope for this capability.
CONSUMER_CLASSES = ("ActiveScriptEventConsumer", "CommandLineEventConsumer")

#: Every class enumerated in each namespace, in the order rows are produced.
SUBSCRIPTION_CLASSES = (BINDING_CLASS, FILTER_CLASS, *CONSUMER_CLASSES)

#: ``raw/<RAW_TOOL_NAME>/<RAW_FILENAME>`` -- named after the parser, matching the
#: ``raw/<tool>/`` convention every other runner follows.
RAW_TOOL_NAME = "dissect_cim"
RAW_FILENAME = "wmi_subscriptions.jsonl"

#: CIM class -> ``record_type``.  Consumers of different classes share one record type
#: because the class itself is already carried in ``class_name``.
_RECORD_TYPE_BY_CLASS = MappingProxyType(
    {
        BINDING_CLASS: "binding",
        FILTER_CLASS: "filter",
        **dict.fromkeys(CONSUMER_CLASSES, "consumer"),
    },
)

#: Properties each record type promotes to a normalized column, and so does not repeat
#: in ``details``.  A binding's ``Filter``/``Consumer`` are *not* listed: the column holds
#: the parsed name while the property holds the full object path, which names the
#: namespace the reference points into.
_PROMOTED_PROPERTIES = MappingProxyType(
    {
        "binding": frozenset({"CreatorSID"}),
        "filter": frozenset({"Name", "Query", "CreatorSID"}),
        "consumer": frozenset({"Name", "CommandLineTemplate", "ScriptText", "CreatorSID"}),
    },
)

#: The two sides of a binding: the ``record_type`` each points at, and the property
#: holding the object-path reference to it.
_BINDING_SIDES = (("filter", "Filter"), ("consumer", "Consumer"))

#: Reference targets this capability models.  Anything else a binding points at is out
#: of scope rather than missing.
_MODELED_REFERENCE_CLASSES = frozenset({FILTER_CLASS, *CONSUMER_CLASSES})

#: Unescapes ``\"`` and ``\\`` inside an object-path key value, in one left-to-right
#: pass, leaving any other backslash alone -- a path like ``C:\Windows`` written without
#: escaping must survive intact.
_OBJECT_PATH_ESCAPE_RE = re.compile(r'\\(["\\])')

#: Shortest quoted key value an object path can hold (``""``).
_QUOTED_MIN_LENGTH = 2

#: FILETIME 0.  ``ts1``/``ts2`` decode to 1601-01-01 when the field was never written,
#: which is "not observed" rather than a timestamp (docs/design/10-normalized-schema.md).
_FILETIME_UNSET = 0


def parse_object_reference(value: object) -> tuple[str, str] | None:
    """Split a WMI object-path reference into ``(class_name, key_value)``.

    A binding stores its two sides as object paths, in either the relative form
    ``__EventFilter.Name="X"`` or the absolute one
    ``\\\\.\\root\\subscription:__EventFilter.Name="X"``.  Returns None when the value is
    not a reference at all.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    left, separator, right = text.partition("=")
    if not separator:
        return None

    class_path = left.rsplit(".", 1)[0] if "." in left else left
    class_name = class_path.rsplit(":", 1)[-1].strip()
    if not class_name:
        return None

    key_value = right.strip()
    if len(key_value) >= _QUOTED_MIN_LENGTH and key_value[0] == key_value[-1] and key_value[0] in "\"'":
        key_value = key_value[1:-1]
    return class_name, _OBJECT_PATH_ESCAPE_RE.sub(r"\1", key_value)


def build_wmi_records(
    *,
    instances: Iterable[dict[str, Any]],
    context: RunContext,
    source_name: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Normalize CIM instances into ``wmi_subscriptions`` records.

    Takes the neutral dictionaries ``_cim_reader`` produces, so the whole normalization
    can be exercised without a CIM repository.  Returns the records together with the
    ``W_WMI_BINDING_UNRESOLVED`` warnings the binding pass found.
    """
    materialized = list(instances)
    by_name = _index_by_name(materialized)
    bound, warnings = _resolve_bindings(instances=materialized, by_name=by_name)

    records = [
        _build_record(instance=instance, index=index, bound=bound, context=context, source_name=source_name)
        for index, instance in enumerate(materialized)
        if instance.get("class_name") in _RECORD_TYPE_BY_CLASS
    ]
    return records, warnings


def _index_by_name(instances: list[dict[str, Any]]) -> dict[tuple[str, str, str], int]:
    """Map ``(namespace, class, Name)`` -- all lower-cased -- to the instance's position.

    Only filters and consumers are indexed; a binding has no ``Name`` and is never the
    target of a reference.
    """
    index: dict[tuple[str, str, str], int] = {}
    for position, instance in enumerate(instances):
        class_name = str(instance.get("class_name") or "")
        if class_name == BINDING_CLASS or class_name not in _RECORD_TYPE_BY_CLASS:
            continue
        name = instance.get("properties", {}).get("Name")
        if not isinstance(name, str):
            continue
        index.setdefault((str(instance.get("namespace") or "").lower(), class_name.lower(), name.lower()), position)
    return index


def _resolve_bindings(
    *,
    instances: list[dict[str, Any]],
    by_name: dict[tuple[str, str, str], int],
) -> tuple[set[int], list[str]]:
    """Return the instance positions a binding reached, plus unresolved-reference warnings.

    A binding marks its sides bound unless the *other* side is positively broken -- a
    reference to a class this capability models that names nothing in the repository.
    A reference to an unmodeled consumer class is not evidence of a broken chain, and
    treating it as one would report every stock Windows install's ``SCM Event Log
    Filter`` as an unbound leftover (10.7節「binding解決と`is_bound`」).
    """
    bound: set[int] = set()
    warnings: list[str] = []

    for instance in instances:
        if instance.get("class_name") != BINDING_CLASS:
            continue
        namespace = str(instance.get("namespace") or "")
        properties: dict[str, Any] = instance.get("properties") or {}

        positions: list[int | None] = []
        broken = False
        for side, property_name in _BINDING_SIDES:
            reference = properties.get(property_name)
            position, modeled = _resolve_side(namespace=namespace, reference=reference, by_name=by_name)
            positions.append(position)
            if position is None and modeled:
                broken = True
                warnings.append(
                    f"{W_BINDING_UNRESOLVED}: {namespace}: binding {instance.get('instance_key')} "
                    f"references a {side} that is not in the repository: {reference}",
                )

        if not broken:
            bound.update(position for position in positions if position is not None)

    return bound, warnings


def _resolve_side(
    *,
    namespace: str,
    reference: object,
    by_name: dict[tuple[str, str, str], int],
) -> tuple[int | None, bool]:
    """Resolve one binding side to ``(instance position, is a class we model)``.

    The second element separates "the subscription is missing a half" from "the binding
    points at a consumer class this capability does not extract".  Every stock Windows
    install has a binding onto ``NTEventLogEventConsumer``, so warning about the latter
    would fire on essentially every host and would drain ``W_WMI_BINDING_UNRESOLVED`` of
    meaning (docs/design/14-quality-and-ops.md 14.2).
    """
    parsed = parse_object_reference(reference)
    if parsed is None:
        return None, False
    class_name, key_value = parsed
    position = by_name.get((namespace.lower(), class_name.lower(), key_value.lower()))
    return position, class_name in _MODELED_REFERENCE_CLASSES


def _build_record(
    *,
    instance: dict[str, Any],
    index: int,
    bound: set[int],
    context: RunContext,
    source_name: str,
) -> dict[str, Any]:
    """Build one normalized record from one neutral instance dictionary."""
    class_name = str(instance["class_name"])
    record_type = _RECORD_TYPE_BY_CLASS[class_name]
    properties: dict[str, Any] = dict(instance.get("properties") or {})

    timestamp = _instance_timestamp(instance)
    filter_name, consumer_name = _names_for(record_type=record_type, properties=properties)

    return {
        "_host_id": context.host_id,
        "_artifact_id": context.artifact_id,
        "_source": source_name,
        # A subscription is standing state, not a point-in-time event: ts1/ts2 have no
        # documented meaning, so nothing here can be called a CREATE (10.7節).
        "action": None,
        "timestamp": timestamp,
        "timestamp_unix_ms": _to_unix_ms(timestamp) if timestamp else None,
        "record_type": record_type,
        "namespace": instance.get("namespace"),
        "class_name": class_name,
        "instance_key": instance.get("instance_key"),
        "key_status": instance.get("key_status"),
        "filter_name": filter_name,
        "filter_query": _text(properties.get("Query")) if record_type == "filter" else None,
        "consumer_name": consumer_name,
        "command_line_template": _text(properties.get("CommandLineTemplate")) if record_type == "consumer" else None,
        "script_text": _text(properties.get("ScriptText")) if record_type == "consumer" else None,
        "creator_sid": format_sid(properties.get("CreatorSID")),
        "is_bound": 1 if record_type == "binding" or index in bound else 0,
        "details": _build_details(instance=instance, record_type=record_type, properties=properties),
    }


def _names_for(*, record_type: str, properties: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return ``(filter_name, consumer_name)`` for one record.

    A binding takes both from its object-path references, which is what makes the three
    row types joinable on the same two columns.
    """
    if record_type == "binding":
        return (
            _reference_name(properties.get("Filter")),
            _reference_name(properties.get("Consumer")),
        )
    name = _text(properties.get("Name"))
    return (name, None) if record_type == "filter" else (None, name)


def _reference_name(reference: object) -> str | None:
    """Return the key value of an object-path reference, or None when unparseable."""
    parsed = parse_object_reference(reference)
    return parsed[1] if parsed is not None else None


def _instance_timestamp(instance: dict[str, Any]) -> str | None:
    """Return ``ts1`` as an ISO 8601 UTC string, or None when it was never written.

    ``ts1``/``ts2`` are widely read as creation and modification times, but neither is
    specified by Microsoft.  ``ts1`` is carried here provisionally and both raw values
    stay in ``details`` so the interpretation can be revisited without re-parsing
    (docs/design/10-normalized-schema.md 10.7).
    """
    if int(instance.get("ts1_raw") or _FILETIME_UNSET) == _FILETIME_UNSET:
        return None
    value = instance.get("ts1")
    return _normalize_to_iso_z(value) if isinstance(value, str) else None


def _build_details(*, instance: dict[str, Any], record_type: str, properties: dict[str, Any]) -> dict[str, Any]:
    """Collect everything normalization did not promote to a column."""
    promoted = _PROMOTED_PROPERTIES[record_type]
    details: dict[str, Any] = {name: value for name, value in properties.items() if name not in promoted}
    details["ts1_raw"] = instance.get("ts1_raw")
    details["ts2_raw"] = instance.get("ts2_raw")
    details["ts2"] = _normalize_to_iso_z(instance["ts2"]) if isinstance(instance.get("ts2"), str) else None
    details["instance_key_properties"] = instance.get("instance_key_properties") or {}
    return details


def _text(value: object) -> str | None:
    """Return a property as text, mapping absence to None rather than an empty string."""
    return value if isinstance(value, str) else None


class DissectCimRunner(BaseRunner):
    """Parses a CIM repository into the flat ``wmi_subscriptions`` table."""

    supported_artifact_types = (ArtifactType.WMI_REPOSITORY_DIR,)
    merge_operation = "wmi_subscriptions merge"
    runner_version = 2

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: the repository is parsed in-process (see module docstring).
        del tool_path
        scan = scan_repository(artifact_path, classes=SUBSCRIPTION_CLASSES)
        context.warnings.extend(scan.warnings)
        self._write_raw(context=context, instances=scan.instances)

        records, warnings = build_wmi_records(instances=scan.instances, context=context, source_name=self.source_name)
        context.warnings.extend(warnings)
        return self._merge_and_export(context=context, incoming=records)

    def _write_raw(self, *, context: RunContext, instances: Sequence[dict[str, Any]]) -> None:
        """Write every parsed instance to ``raw/dissect_cim/wmi_subscriptions.jsonl``.

        A library call leaves no tool output to preserve, so the raw evidence artefact is
        produced here.  It holds every property of every instance, including the ones
        normalization drops, so ``normalized.sqlite`` can be rebuilt from it without
        re-reading the repository (docs/design/08-runner-contract.md).
        """
        write_raw_jsonl(self.raw_dir(context, RAW_TOOL_NAME) / RAW_FILENAME, instances)
