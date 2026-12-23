# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Normalized dimensions extracted from EVTX events.

``(channel, event_id)`` decides which raw field feeds each canonical column: an
Event ID is only unique within its channel, so matching on field names alone
picks up unrelated values (``ServiceName`` means a target service in Security
4769 but a Windows service in System 7045).

docs/design/10-normalized-schema.md is the source of truth for this table.
"""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address, ip_address
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from atoami.runners.common import unwrap_ipv4_mapped

if TYPE_CHECKING:
    from collections.abc import Mapping

#: Canonical columns produced by :func:`extract_dimensions`.
DIMENSION_COLUMNS = ("subject_user", "target_user", "src_ip", "src_host", "dst_ip", "dst_host", "target_resource")

#: EVTX writes these instead of omitting a field when it has no value.
_SENTINEL_VALUES = frozenset({"", "-"})

_TS_REMOTE_CONNECTION = "Microsoft-Windows-TerminalServices-RemoteConnectionManager/Operational"
_TS_LOCAL_SESSION = "Microsoft-Windows-TerminalServices-LocalSessionManager/Operational"
_MAX_PORT = 0xFFFF
_RDP_CORE = "Microsoft-Windows-RemoteDesktopServices-RdpCoreTS/Operational"
_RDP_CLIENT = "Microsoft-Windows-TerminalServices-RDPClient/Operational"
_WMI_ACTIVITY = "Microsoft-Windows-WMI-Activity/Operational"

#: Account lifecycle events: subject acts on a separate target account.
_ACCOUNT_LIFECYCLE_EVENT_IDS = (4720, 4722, 4725, 4726, 4738, 4767)

#: Group membership events: TargetUserName holds the *group*, MemberName the account.
_GROUP_MEMBERSHIP_EVENT_IDS = (4728, 4729, 4732, 4733, 4756, 4757)


@dataclass(frozen=True, slots=True)
class DimensionSource:
    """Raw field names feeding the canonical columns for one ``(channel, event_id)``.

    Attributes:
        section: ``details`` sub-object to read, ``EventData`` or ``UserData``.
        subject_user: Field holding the account that performed the operation.
        target_user: Field holding the account the operation acted upon.
        src_ip: Field holding the originating address.
        src_host: Field holding the name of the originating machine.
        dst_ip: Field holding the destination address.
        dst_host: Field holding the destination machine's name.
        target_resource: Field holding the accessed service or share.
        target_user_fallback: Consulted when ``target_user`` resolves to nothing;
            group membership events leave ``MemberName`` empty and fill ``MemberSid``.
    """

    section: str
    subject_user: str | None = None
    target_user: str | None = None
    src_ip: str | None = None
    src_host: str | None = None
    dst_ip: str | None = None
    dst_host: str | None = None
    target_resource: str | None = None
    target_user_fallback: str | None = None
    #: The section's ``Name`` must be this for the row to count.
    value_name: str | None = None


DIMENSION_MAP: Mapping[tuple[str, int], DimensionSource] = MappingProxyType(
    {
        # Authentication and logon
        ("Security", 4624): DimensionSource(
            "EventData", subject_user="SubjectUserName", target_user="TargetUserName", src_ip="IpAddress", src_host="WorkstationName"
        ),
        ("Security", 4625): DimensionSource(
            "EventData", subject_user="SubjectUserName", target_user="TargetUserName", src_ip="IpAddress", src_host="WorkstationName"
        ),
        ("Security", 4634): DimensionSource("EventData", target_user="TargetUserName"),
        # 4647 / 4672 record only SubjectUserName, and it names the account acted upon.
        ("Security", 4647): DimensionSource("EventData", target_user="SubjectUserName"),
        ("Security", 4648): DimensionSource(
            "EventData",
            subject_user="SubjectUserName",
            target_user="TargetUserName",
            # Split into src_ip or dst_ip by TargetServerName (_split_4648_address, ADR-0267).
            dst_ip="IpAddress",
            dst_host="TargetServerName",
        ),
        ("Security", 4672): DimensionSource("EventData", target_user="SubjectUserName"),
        ("Security", 4768): DimensionSource("EventData", target_user="TargetUserName", src_ip="IpAddress"),
        ("Security", 4769): DimensionSource("EventData", target_user="TargetUserName", src_ip="IpAddress", target_resource="ServiceName"),
        ("Security", 4771): DimensionSource("EventData", target_user="TargetUserName", src_ip="IpAddress"),
        ("Security", 4776): DimensionSource("EventData", target_user="TargetUserName", src_host="Workstation"),
        ("Security", 4797): DimensionSource("EventData", src_host="Workstation"),
        # Lateral movement (RDP and share access)
        ("Security", 4778): DimensionSource("EventData", target_user="AccountName", src_ip="ClientAddress", src_host="ClientName"),
        ("Security", 4779): DimensionSource("EventData", target_user="AccountName", src_ip="ClientAddress", src_host="ClientName"),
        ("Security", 5140): DimensionSource("EventData", subject_user="SubjectUserName", src_ip="IpAddress", target_resource="ShareName"),
        ("Security", 5145): DimensionSource("EventData", subject_user="SubjectUserName", src_ip="IpAddress", target_resource="ShareName"),
        (_TS_REMOTE_CONNECTION, 1149): DimensionSource("UserData", target_user="Param1", src_ip="Param3"),
        (_TS_LOCAL_SESSION, 21): DimensionSource("UserData", target_user="User", src_ip="Address"),
        (_TS_LOCAL_SESSION, 24): DimensionSource("UserData", target_user="User", src_ip="Address"),
        (_TS_LOCAL_SESSION, 25): DimensionSource("UserData", target_user="User", src_ip="Address"),
        (_RDP_CORE, 131): DimensionSource("EventData", src_ip="ClientIP"),
        (_RDP_CORE, 139): DimensionSource("EventData", src_ip="IPString"),
        # The RDP client names its server in a Name/Value pair; only the pair of the given name counts.
        (_RDP_CLIENT, 1024): DimensionSource("EventData", dst_host="Value", value_name="Server Name"),
        (_RDP_CLIENT, 1102): DimensionSource("EventData", dst_ip="Value", value_name="ServerAddress"),
        # Filtering platform connections, allowed and blocked. The event's Source and Destination are taken as written,
        # whatever Direction says (ADR-0267).
        ("Security", 5156): DimensionSource("EventData", src_ip="SourceAddress", dst_ip="DestAddress"),
        ("Security", 5157): DimensionSource("EventData", src_ip="SourceAddress", dst_ip="DestAddress"),
        # Services. target_user is the run-as account; 7045 records no subject.
        ("Security", 4697): DimensionSource("EventData", subject_user="SubjectUserName", target_user="ServiceAccount"),
        ("System", 7045): DimensionSource("EventData", target_user="AccountName"),
        # Account and group management
        **{
            ("Security", event_id): DimensionSource("EventData", subject_user="SubjectUserName", target_user="TargetUserName")
            for event_id in _ACCOUNT_LIFECYCLE_EVENT_IDS
        },
        **{
            ("Security", event_id): DimensionSource(
                "EventData",
                subject_user="SubjectUserName",
                target_user="MemberName",
                target_user_fallback="MemberSid",
            )
            for event_id in _GROUP_MEMBERSHIP_EVENT_IDS
        },
        # Log operations. Only the actor is recorded, so it feeds subject_user.
        ("Security", 1102): DimensionSource("UserData", subject_user="SubjectUserName"),
        ("System", 104): DimensionSource("UserData", subject_user="SubjectUserName"),
        # WMI activity. `User` is the account that ran the operation, and ClientMachine
        # is the host it came from -- remote WMI is a lateral-movement technique, so
        # that host is the "where from" axis (docs/design/10-normalized-schema.md 10.2).
        # 5857 and 5861 are deliberately absent: neither records an account or a
        # client, so a row here would extract nothing that the default does not.
        (_WMI_ACTIVITY, 5858): DimensionSource("UserData", subject_user="User", src_host="ClientMachine"),
        (_WMI_ACTIVITY, 5859): DimensionSource("UserData", subject_user="User"),
        (_WMI_ACTIVITY, 5860): DimensionSource("UserData", subject_user="User", src_host="ClientMachine"),
    },
)


def _clean(value: object) -> str | None:
    """Trim, then map EVTX's "no value" sentinels to ``None``."""
    if value is None:
        return None
    text = str(value).strip()
    return None if text in _SENTINEL_VALUES else text


def _normalize_user(value: object) -> str | None:
    """Reduce ``DOMAIN\\user`` to the user part; the domain stays in ``details``."""
    text = _clean(value)
    if text is None:
        return None
    _, separator, tail = text.rpartition("\\")
    return _clean(tail) if separator else text


def _normalize_ip(value: object) -> str | None:
    """Apply the shared address spelling rule after EVTX's "no value" handling.

    ``::1`` and ``127.0.0.1`` come through unchanged, since a local logon is itself
    a finding (docs/design/10-normalized-schema.md「IPアドレス値の正規化」).
    """
    return unwrap_ipv4_mapped(_clean(value))


def _lookup(section: Mapping[str, Any], field: str) -> object:
    """Read ``field`` from the section, descending one level into a wrapper.

    ``UserData`` nests its fields under an event-specific wrapper element
    (``LogFileCleared``, ``EventXML``, ...) which is preserved as-is in
    ``details``, so the lookup has to see through it without knowing its name.
    """
    if field in section:
        return section[field]
    for value in section.values():
        if isinstance(value, dict) and field in value:
            return value[field]
    return None


def _address_without_port(value: object) -> object:
    """``[address]:port`` and ``IPv4:port`` without the port (RdpCoreTS 131); anything that is not one of them as it is."""
    text = _clean(value)
    if text is None:
        return value
    if text.startswith("["):
        address, separator, port = text[1:].partition("]:")
        parse: type[IPv4Address | IPv6Address] | None = None
    else:
        address, separator, port = text.partition(":")
        parse = IPv4Address
    # The length is checked first: int() refuses a few thousand digits with a ValueError.
    if not separator or not port.isascii() or not port.isdigit() or len(port) > len(str(_MAX_PORT)) or int(port) > _MAX_PORT:
        return value
    try:
        (parse or ip_address)(address)
    except ValueError:
        return value
    return address


def _is_address(value: str) -> bool:
    try:
        ip_address(value)
    except ValueError:
        return False
    return True


def extract_dimensions(*, channel: str, event_id: int, details: Mapping[str, Any]) -> dict[str, str | None]:
    """Resolve the canonical dimension columns for one event.

    Returns every column as ``None`` when the ``(channel, event_id)`` pair is not
    in :data:`DIMENSION_MAP` or its section is absent.  The raw values stay in
    ``details`` either way, so an unmapped event loses no information.
    """
    empty: dict[str, str | None] = dict.fromkeys(DIMENSION_COLUMNS)
    source = DIMENSION_MAP.get((channel, event_id))
    if source is None:
        return empty

    section = details.get(source.section)
    if not isinstance(section, dict) or (source.value_name is not None and section.get("Name") != source.value_name):
        return empty

    target_user = _normalize_user(_lookup(section, source.target_user)) if source.target_user else None
    if target_user is None and source.target_user_fallback is not None:
        target_user = _clean(_lookup(section, source.target_user_fallback))

    values = {
        field: _lookup(section, name) if name else None
        for field, name in (("src_ip", source.src_ip), ("src_host", source.src_host), ("dst_ip", source.dst_ip), ("dst_host", source.dst_host))
    }
    if (channel, event_id) == (_RDP_CORE, 131):
        values["src_ip"] = _address_without_port(values["src_ip"])
    dimensions = {
        "subject_user": _normalize_user(_lookup(section, source.subject_user)) if source.subject_user else None,
        "target_user": target_user,
        "src_ip": _normalize_ip(values["src_ip"]),
        "src_host": _clean(values["src_host"]),
        "dst_ip": _normalize_ip(values["dst_ip"]),
        "dst_host": _clean(values["dst_host"]),
        "target_resource": _clean(_lookup(section, source.target_resource)) if source.target_resource else None,
    }
    if (channel, event_id) == ("Security", 4648):
        _split_4648_address(dimensions)
    elif (channel, event_id) == (_RDP_CLIENT, 1024):
        # The one value is an address or a name (ADR-0267).
        host = dimensions["dst_host"]
        if host is not None and _is_address(host):
            dimensions["dst_ip"], dimensions["dst_host"] = _normalize_ip(host), None
    return dimensions


def _split_4648_address(dimensions: dict[str, str | None]) -> None:
    """4648 ``IpAddress`` is the origin for ``localhost`` and the target's for another name; with no name it is neither (ADR-0267)."""
    host, address = dimensions["dst_host"], dimensions["dst_ip"]
    if host is None:
        dimensions["dst_ip"] = None
    elif host.lower() == "localhost":
        dimensions["src_ip"], dimensions["dst_ip"] = address, None
