# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>

"""How the values of a request are read (docs/mcp/06-evidence-access.md「値の解釈」)."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

MAX_INDICATORS = 1000
MAX_RAW_LENGTH = 1024
MIN_LENGTH = 3
MAX_LENGTH = 256
#: The raw spellings of one value a result keeps.
MAX_INPUTS_KEPT = 5

TYPES = ("ip", "domain", "url", "hash", "filename", "path", "string")
#: A value of these types is taken as written: brackets are part of a path or of a free string.
_AS_WRITTEN = frozenset({"string", "path", "filename"})

_DEFANGED = (
    (re.compile("hxxp", re.IGNORECASE), "http"),
    (re.compile(r"\[://\]"), "://"),
    (re.compile(r"\[\.\]|\(\.\)|\{\.\}|\[dot\]", re.IGNORECASE), "."),
    (re.compile(r"\[:\]"), ":"),
    (re.compile(r"\[@\]"), "@"),
)

#: A value ending in one of these is a file name, not a domain. ``com`` is left out: as a domain it is far more common.
_EXTENSIONS = frozenset(
    [
        "7z",
        "apk",
        "asp",
        "aspx",
        "bat",
        "bin",
        "cab",
        "cfg",
        "cmd",
        "conf",
        "csv",
        "dat",
        "dll",
        "dmp",
        "doc",
        "docm",
        "docx",
        "dylib",
        "elf",
        "evtx",
        "exe",
        "gz",
        "hta",
        "htm",
        "html",
        "img",
        "ini",
        "iso",
        "jar",
        "js",
        "jse",
        "json",
        "jsp",
        "key",
        "lnk",
        "log",
        "msi",
        "ost",
        "pdf",
        "pem",
        "pfx",
        "php",
        "pif",
        "ppt",
        "pptx",
        "ps1",
        "pst",
        "py",
        "rar",
        "rtf",
        "scr",
        "sh",
        "so",
        "sys",
        "tar",
        "tmp",
        "txt",
        "vbe",
        "vbs",
        "vhd",
        "wsf",
        "xls",
        "xlsm",
        "xlsx",
        "xml",
        "yaml",
        "yml",
        "zip",
    ]
)
_HASH = re.compile(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{64}")
_LABEL = r"(?:[^\s.\\/:@?#\"'<>|*()\[\]{},;=&%]+)"
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*")
_URL_HOST = re.compile(r"""[^\s\\/:@?#"'<>|\[\]{}]+""")
_HOSTNAME = re.compile(rf"{_LABEL}(?:\.{_LABEL})+")


class IndicatorError(ValueError):
    """A value the request cannot be accepted with; ``index`` is its place in ``indicators``. The value is never repeated."""

    def __init__(self, index: int, reason: str) -> None:
        super().__init__(reason)
        self.index = index


@dataclass(slots=True)
class Indicator:
    """One value to search for, and the raw inputs that were read as it."""

    value: str
    type: str
    inputs: list[str] = field(default_factory=list)
    inputs_total: int = 0

    @property
    def matching(self) -> str:
        return "substring" if self.type == "string" else "boundary"

    def to_json(self) -> dict[str, Any]:
        return {"value": self.value, "type": self.type, "inputs": self.inputs, "inputs_total": self.inputs_total}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Indicator:
        return cls(value=data["value"], type=data["type"], inputs=list(data["inputs"]), inputs_total=data["inputs_total"])


def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        address = ipaddress.ip_address(text.partition("%")[0])
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _is_domain(text: str) -> bool:
    if _HOSTNAME.fullmatch(text) is None:
        return False
    last = text.rsplit(".", 1)[1]
    return last.isalpha() or last.lower().startswith("xn--")


def _is_url(text: str) -> bool:
    scheme, separator, _ = text.partition("://")
    if not separator or _SCHEME.fullmatch(scheme) is None:
        return False
    try:
        parts = urlsplit(text)  # refuses brackets that hold no IPv6 address
        host, _ = parts.hostname, parts.port
    except ValueError:
        return False
    if host is None:
        # A local file has no host, but then it names a path.
        return scheme.lower() == "file" and not parts.netloc and bool(parts.path.strip("/"))
    return "[" in parts.netloc or _URL_HOST.fullmatch(host) is not None


def _type_of(text: str) -> str:
    if "://" in text:
        return "url"
    if _address(text) is not None:
        return "ip"
    if _HASH.fullmatch(text):
        return "hash"
    if "\\" in text or "/" in text:
        return "path"
    if "." in text and text.rsplit(".", 1)[1].lower() in _EXTENSIONS:
        return "filename"
    return "domain" if _is_domain(text.rstrip(".")) else "string"


def _normalized(text: str, kind: str, index: int) -> str:
    if kind == "ip":
        address = _address(text)
        if address is None:
            raise IndicatorError(index, "the value is not an IP address")
        return str(address)
    if kind == "hash" and not _HASH.fullmatch(text):
        raise IndicatorError(index, "the value is not a hash of 32, 40 or 64 hexadecimal digits")
    if kind == "url" and not _is_url(text):
        raise IndicatorError(index, "the value is not a URL with a scheme and a host")
    if kind == "domain":
        text = text.rstrip(".")
        if _HOSTNAME.fullmatch(text) is None:
            raise IndicatorError(index, "the value is not a domain name")
    if kind == "filename" and ("\\" in text or "/" in text):
        raise IndicatorError(index, "a file name has no directory part")
    return text


def _refanged(text: str, kind: str | None) -> str:
    """``text`` with defanging undone; a free string or a path keeps its brackets."""
    if kind in _AS_WRITTEN:
        return text
    refanged = text
    for pattern, plain in _DEFANGED:
        refanged = pattern.sub(plain, refanged)
    # A type the server decides is decided on the refanged text.
    return refanged if kind is not None or _type_of(refanged) not in _AS_WRITTEN else text


def interpret(entries: list[Any]) -> list[Indicator]:
    """The indicators of a request's ``indicators``, in the order their values first appear; equal values (casefolded) are one."""
    found: dict[tuple[str, str], Indicator] = {}
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict) or not isinstance(entry.get("value"), str) or set(entry) - {"value", "type"}:
            raise IndicatorError(index, "each indicator is an object with a string value and an optional type")
        raw, kind = entry["value"], entry.get("type")
        if kind is not None and kind not in TYPES:
            raise IndicatorError(index, "the type is not one of " + ", ".join(TYPES))
        if len(raw) > MAX_RAW_LENGTH:
            raise IndicatorError(index, f"the value is longer than {MAX_RAW_LENGTH} characters")
        text = _refanged(raw.strip(), kind)
        kind = kind or _type_of(text)
        value = _normalized(text, kind, index)
        if not MIN_LENGTH <= len(value) <= MAX_LENGTH or any(character in value for character in "\t\r\n\0"):
            raise IndicatorError(index, f"the value must be {MIN_LENGTH} to {MAX_LENGTH} characters without tabs, line breaks or NUL")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise IndicatorError(index, "the value is not valid Unicode text") from None
        indicator = found.setdefault((kind, value.casefold()), Indicator(value, kind))
        indicator.inputs_total += 1
        if raw not in indicator.inputs and len(indicator.inputs) < MAX_INPUTS_KEPT:
            indicator.inputs.append(raw)
    return list(found.values())
