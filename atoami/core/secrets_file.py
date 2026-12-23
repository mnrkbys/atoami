# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The secrets file ``run --secrets`` and ``reanalyze --secrets`` take for browser decryption (ADR-0120).

A strict JSON document of version 1 outside the case, naming per host the passwords and DPAPI master keys of the Windows users, the SYSTEM
master keys, the keys of the Chromium browsers and the primary passwords or keys of the Firefox profiles (ADR-0120, ADR-0128). It is read once per run and never copied into the case. No message made here contains a value of the file: a
failure names the path and, for an invalid file, the JSON Pointer of the field, so that the investigator can find it without the
secret reaching a log, a warning or a status (docs/design/11-entrypoints.md「ブラウザ復号の秘密ファイル」).
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

E_UNREADABLE = "E_SECRETS_FILE_UNREADABLE"
E_INVALID = "E_SECRETS_FILE_INVALID"

#: A pydantic pattern is searched for, not matched whole: it is anchored here, and the length is checked beside it.
_SHA1_HEX = r"^[0-9a-fA-F]{40}$"
_NT_HASH_HEX = r"^[0-9a-fA-F]{32}$"
_BROWSER_KEY_HEX = r"^[0-9a-fA-F]{64}$"
_NSS_KEY_HEX = r"^(?:[0-9a-fA-F]{48}|[0-9a-fA-F]{64})$"
#: A DPAPI master key: the 64-byte key or its SHA-1 (ADR-0128). The GUID may have braces and any case.
_MASTER_KEY_HEX = r"^(?:[0-9a-fA-F]{128}|[0-9a-fA-F]{40})$"
_GUID = r"^(?:\{([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\}|([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}))$"


def _master_keys(keys: dict[str, str] | None) -> dict[str, str] | None:
    """The master keys by their GUID in lowercase without braces; a GUID twice (once normalised), a bad GUID or a bad key is invalid."""
    if keys is None:
        return None
    normalised: dict[str, str] = {}
    for guid, key in keys.items():
        found = re.fullmatch(_GUID, guid)
        name = None if found is None else (found[1] or found[2]).lower()
        if name is None or re.fullmatch(_MASTER_KEY_HEX, key) is None or name in normalised:
            raise ValueError
        normalised[name] = key
    return normalised


class WindowsUserSecret(BaseModel):
    """One Windows user's secret: at most one of a password, the SHA-1 of its UTF-16LE form and its NT hash (MD4), and DPAPI master keys.

    At least one thing is given in all; a user known only by master keys is valid.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    password: str | None = None
    password_sha1: Annotated[str, StringConstraints(pattern=_SHA1_HEX, min_length=40, max_length=40)] | None = None
    password_nt_hash: Annotated[str, StringConstraints(pattern=_NT_HASH_HEX, min_length=32, max_length=32)] | None = None
    dpapi_master_keys: dict[str, str] | None = None

    @field_validator("dpapi_master_keys")
    @classmethod
    def _keys(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        return _master_keys(value)

    @model_validator(mode="after")
    def _a_secret(self) -> Self:
        passwords = sum(secret is not None for secret in (self.password, self.password_sha1, self.password_nt_hash))
        if passwords > 1 or (passwords == 0 and not self.dpapi_master_keys):
            msg = "at most one of password, password_sha1 and password_nt_hash, and one secret in all"
            raise ValueError(msg)
        return self

    def __repr__(self) -> str:
        return "WindowsUserSecret(...)"


class WindowsSystemSecret(BaseModel):
    """The host's SYSTEM DPAPI master keys (ADR-0128)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    dpapi_master_keys: dict[str, str]

    @field_validator("dpapi_master_keys")
    @classmethod
    def _keys(cls, value: dict[str, str]) -> dict[str, str]:
        return _master_keys(value) or {}

    def __repr__(self) -> str:
        return "WindowsSystemSecret(...)"


class ChromiumBrowserSecret(BaseModel):
    """The browser keys of one Chromium browser root: the ``v10`` key and the app-bound ``v20`` key, 32 bytes each; at least one (ADR-0128)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    v10_key: Annotated[str, StringConstraints(pattern=_BROWSER_KEY_HEX, min_length=64, max_length=64)] | None = None
    v20_key: Annotated[str, StringConstraints(pattern=_BROWSER_KEY_HEX, min_length=64, max_length=64)] | None = None

    @model_validator(mode="after")
    def _a_key(self) -> Self:
        if self.v10_key is None and self.v20_key is None:
            msg = "at least one of v10_key and v20_key"
            raise ValueError(msg)
        return self

    def __repr__(self) -> str:
        return "ChromiumBrowserSecret(...)"


class FirefoxProfileSecret(BaseModel):
    """A Firefox profile's primary password (the empty string is a valid one) or the NSS key itself: exactly one (ADR-0128)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    primary_password: str | None = None
    nss_key: Annotated[str, StringConstraints(pattern=_NSS_KEY_HEX, min_length=48, max_length=64)] | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.primary_password is None) == (self.nss_key is None):
            msg = "exactly one of primary_password and nss_key"
            raise ValueError(msg)
        return self

    def __repr__(self) -> str:
        return "FirefoxProfileSecret(...)"


class HostSecrets(BaseModel):
    """The secrets of one host, by the Windows user name and by the Firefox profile's path below the browser directory."""

    model_config = ConfigDict(extra="forbid", strict=True)

    windows_users: dict[str, WindowsUserSecret] = Field(default_factory=dict)
    windows_system: WindowsSystemSecret | None = None
    chromium_browsers: dict[str, ChromiumBrowserSecret] = Field(default_factory=dict)
    firefox_profiles: dict[str, FirefoxProfileSecret] = Field(default_factory=dict)


class SecretsFile(BaseModel):
    """The whole file: version 1 and the hosts by ``host_id``."""

    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal[1]
    hosts: dict[str, HostSecrets]

    @field_validator("version", mode="before")
    @classmethod
    def _not_a_boolean(cls, value: object) -> object:
        # JSON true is 1 to Python; it is not a version.
        if isinstance(value, bool):
            raise ValueError  # noqa: TRY004 -- a validator reports by ValueError
        return value


class SecretsFileError(ValueError):
    """A secrets file that cannot be used; the message starts with the error code and holds no value of the file."""


class _RepeatedKeyError(Exception):
    """A JSON object names a key twice, which ``json`` would settle by keeping the later one without a word."""


def _no_repeated_key(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise _RepeatedKeyError
    return dict(pairs)


def _pointer(location: tuple[int | str, ...]) -> str:
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in location)


def load_secrets(path: Path, *, host_ids: Collection[str] | None = None, case_dir: Path | None = None) -> SecretsFile:
    """Read and validate the file at ``path``; the hosts must be among ``host_ids`` and the file outside ``case_dir`` when they are given.

    The file is outside the case so that a copy of the case never carries it: a path that resolves inside ``case_dir`` (a link
    included) is refused before the file is opened.

    ``E_SECRETS_FILE_UNREADABLE`` when it cannot be opened or read, ``E_SECRETS_FILE_INVALID`` when it is not UTF-8 JSON of version 1
    with the fields of the design. The error says where, never what.
    """
    if case_dir is not None and path.resolve().is_relative_to(case_dir.resolve()):
        msg = f"{E_INVALID}: the secrets file {path} is inside the case; it must be kept outside it"
        raise SecretsFileError(msg)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        msg = f"{E_UNREADABLE}: cannot read the secrets file {path} ({type(exc).__name__})"
        raise SecretsFileError(msg) from None
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_repeated_key)
    except (UnicodeDecodeError, ValueError):
        msg = f"{E_INVALID}: the secrets file {path} is not UTF-8 JSON"
        raise SecretsFileError(msg) from None
    except _RepeatedKeyError:
        msg = f"{E_INVALID}: the secrets file {path} has an object with the same key twice"
        raise SecretsFileError(msg) from None
    try:
        secrets = SecretsFile.model_validate(document)
    except ValidationError as exc:
        # Only where the first problem is: the messages and inputs of pydantic can hold the values.
        where = _pointer(exc.errors(include_input=False, include_url=False)[0]["loc"]) or "/"
        msg = f"{E_INVALID}: the secrets file {path} is not version 1 of the schema at {where}"
        raise SecretsFileError(msg) from None
    if host_ids is not None:
        for host_id in secrets.hosts:
            if host_id not in host_ids:
                msg = f"{E_INVALID}: the secrets file {path} names a host that is not in the case at {_pointer(('hosts', host_id))}"
                raise SecretsFileError(msg)
    return secrets
