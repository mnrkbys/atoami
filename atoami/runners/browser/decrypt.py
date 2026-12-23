# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Decrypting the encrypted columns of the Chromium capabilities (docs/design/10-normalized-schema.md 10.11, ADR-0120).

A run with ``--secrets`` hands a browser task a :class:`~atoami.core.browser_decryption.BrowserDecryption`. This derives, for each
browser root the task reads, the key its ``v10`` and ``v20`` values are sealed with, once, and opens the values of the three columns that hold
one. The plaintext goes only into the ``decrypted_*`` column beside its ciphertext. A value that does not open gives null and a bounded
reason, never a partial plaintext; no password, key, ciphertext or plaintext appears in a reason.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from atoami.core import firefox_nss, windows_dpapi
from atoami.runners.browser.profiles import LOCAL_STATE

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.core.browser_decryption import BrowserDecryption
    from atoami.runners.browser.profiles import Profile
    from atoami.runners.browser.rows import Source
    from atoami.runners.ese import Notes

W_DECRYPTION_KEY_UNAVAILABLE = "W_BROWSER_DECRYPTION_KEY_UNAVAILABLE"
W_DECRYPTION_FAILED = "W_BROWSER_DECRYPTION_FAILED"
W_DECRYPTION_UNSUPPORTED = "W_BROWSER_DECRYPTION_UNSUPPORTED"

#: The capabilities that decrypt, each as (ciphertext column, decrypted column). The decrypted column is declared in the catalog and is null
#: wherever nothing was decrypted.
#: The session capabilities: a version 5 file is read with the profile's key instead of being reported as encrypted.
SESSION_CAPABILITIES = frozenset(
    {"chromium_session_commands", "chromium_session_navigations", "chromium_session_frames", "chromium_session_form_controls"}
)
#: The capability whose encrypted files (``EncryptedBookmarks2`` and the like) are opened whole with the profile's key (ADR-0147).
BOOKMARK_CAPABILITIES = frozenset({"chromium_bookmarks"})
DECRYPTED_COLUMNS: dict[str, tuple[str, str]] = {
    "chromium_cookies": ("encrypted_value", "decrypted_value"),
    "chromium_logins": ("password_value", "decrypted_password"),
    "chromium_credit_cards": ("card_number_encrypted", "decrypted_card_number"),
}
#: The Firefox capability that decrypts, as (ciphertext key, decrypted column) pairs of ``logins.json``.
FIREFOX_LOGIN_COLUMNS: tuple[tuple[str, str], ...] = (
    ("encryptedUsername", "decrypted_username"),
    ("encryptedPassword", "decrypted_password"),
)

#: A Cookies database of this version or newer binds each value to its host: the plaintext starts with SHA-256 of ``host_key`` (ADR-0120).
HOST_BOUND_COOKIE_VERSION = 24
_HOST_HASH_SIZE = 32
_PREFIX_SIZE = 3
_V10, _V20 = b"v10", b"v20"

REASON_NO_USER_SECRET = "no_user_secret"  # noqa: S105 -- a reason category, not a secret
REASON_NO_MASTER_KEY = "no_master_key"
REASON_NO_PROFILE_SECRET = "no_profile_secret"  # noqa: S105 -- a reason category, not a secret
REASON_NO_LOCAL_STATE_KEY = "no_local_state_key"
REASON_NO_KSP_KEY = "no_ksp_key"
REASON_UNSUPPORTED_PREFIX = "unsupported_prefix"
REASON_UNSUPPORTED_FLAG = "unsupported_flag"
REASON_UNSUPPORTED_FORMAT = "unsupported_format"
REASON_AUTHENTICATION = "authentication"
REASON_HOST_HASH = "host_hash"
REASON_NOT_UTF8 = "not_utf8"


def _text(plain: bytes, host_key: str | None, *, host_bound: bool) -> Outcome:
    """The UTF-8 text of an authenticated plaintext, after the host hash of a host-bound cookie is checked and removed."""
    if host_bound:
        if host_key is None or plain[:_HOST_HASH_SIZE] != hashlib.sha256(host_key.encode("utf-8")).digest():
            return Outcome(code=W_DECRYPTION_FAILED, reason=REASON_HOST_HASH)
        plain = plain[_HOST_HASH_SIZE:]
    try:
        return Outcome(text=plain.decode("utf-8"))
    except UnicodeDecodeError:
        return Outcome(code=W_DECRYPTION_FAILED, reason=REASON_NOT_UTF8)


def profile_owner(source: Source) -> str | None:
    """The Windows user whose folder of the artifact holds the profile: the first element of the browser root's path below the artifact.

    The secrets file need not name the user, so the owner comes from where the files are, not from the secrets. ``None`` when the
    artifact itself is the browser root and no user folder lies above it.
    """
    try:
        parts = source.profile.root.relative_to(source.artifact).parts
    except ValueError:
        return None
    return parts[0] if parts else None


def note_failure(notes: Notes, outcome: Outcome, source: Source) -> None:
    """Record why a value stayed null: one warning per code, user, browser, profile and reason, with a count and the first file (design 14).

    The user is the profile's owner (:func:`profile_owner`), so the same-named profiles of two users are two warnings. The reason is a
    bounded category and never carries a password, key, ciphertext or plaintext.
    """
    if outcome.code is None:
        return
    owner = profile_owner(source)
    user = "" if owner is None else f"user={owner} "
    notes.add(outcome.code, f"{user}browser={source.profile.browser} profile={source.profile.name} reason={outcome.reason}", source.relative)


@dataclass(frozen=True, slots=True)
class Outcome:
    """What opening one value gave: the plaintext, or the warning code and the bounded reason it stayed null for."""

    text: str | None = None
    code: str | None = None
    reason: str | None = None
    #: The authenticated plaintext of :meth:`ChromiumDecryptor.decrypt_raw`, before it is read as text.
    data: bytes | None = None
    #: The text was opened with a key the supplied secrets could not authenticate (a given Firefox ``nss_key``, ADR-0128).
    unverified_key: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class _FirefoxKey:
    """What a Firefox profile's values are opened with, or why there is no key: the warning code and its reason."""

    key: bytes | None = None
    #: The key was given in the secrets file and only its fit to the profile's values was checked (ADR-0128).
    unverified: bool = False
    code: str | None = None
    reason: str | None = None


@dataclass(slots=True)
class _RootKeys:
    """The keys of one browser root: its ``v10`` key and its ``v20`` key, each ``None`` with the reason it could not be derived."""

    v10: bytes | None = None
    v20: bytes | None = None
    #: The app-bound key opened to an ElevationService flag this does not read: more key material would not help.
    v20_unsupported_flag: bool = False
    #: Why ``v20`` is ``None`` when the envelope opened into flag 3 content and no KSP key authenticated it (ADR-0149). Kept apart from
    #: ``unavailable``, which the ``v10`` key shares.
    v20_unavailable: str | None = None
    unavailable: str | None = None


@dataclass(slots=True)
class ChromiumDecryptor:
    """Opens the values of the browser roots of one browser artifact; every derived key stays in this object."""

    decryption: BrowserDecryption = field(repr=False)
    artifact: Path
    _roots: dict[Path, _RootKeys] = field(default_factory=dict, repr=False)
    _system: windows_dpapi.MasterKeys | None = field(default=None, repr=False)
    _ksp: list[bytes] | None = field(default=None, repr=False)

    def decrypt(self, ciphertext: bytes, profile: Profile, *, host_key: str | None = None, host_bound: bool = False) -> Outcome:
        """The plaintext of ``ciphertext`` (a ``v10`` or ``v20`` value) from ``profile``'s browser root.

        ``host_bound`` is a Cookies value of a database that binds plaintext to ``host_key``: the first 32 bytes must be its SHA-256 and are
        removed. An empty ciphertext gives nothing and no reason: there was nothing to open.
        """
        if not ciphertext:
            return Outcome()
        opened = self.decrypt_raw(ciphertext, profile)
        if opened.data is None:
            return opened
        return _text(opened.data, host_key if host_bound else None, host_bound=host_bound)

    def decrypt_raw(self, ciphertext: bytes, profile: Profile) -> Outcome:
        """The authenticated plaintext bytes of a ``v10`` or ``v20`` value in ``Outcome.data``, or why there are none."""
        prefix = ciphertext[:_PREFIX_SIZE]
        if prefix not in {_V10, _V20}:
            return Outcome(code=W_DECRYPTION_UNSUPPORTED, reason=REASON_UNSUPPORTED_PREFIX)
        keys = self._keys(profile)
        key = keys.v10 if prefix == _V10 else keys.v20
        if key is None and prefix == _V20 and keys.v20_unsupported_flag:
            return Outcome(code=W_DECRYPTION_UNSUPPORTED, reason=REASON_UNSUPPORTED_FLAG)
        if key is None:
            reason = (keys.v20_unavailable if prefix == _V20 else None) or keys.unavailable or REASON_NO_LOCAL_STATE_KEY
            return Outcome(code=W_DECRYPTION_KEY_UNAVAILABLE, reason=reason)
        plain = windows_dpapi.decrypt_v10_value(b"v10" + ciphertext[_PREFIX_SIZE:], key)
        if plain is None:
            return Outcome(code=W_DECRYPTION_FAILED, reason=REASON_AUTHENTICATION)
        return Outcome(data=plain)

    def _keys(self, profile: Profile) -> _RootKeys:
        keys = self._roots.get(profile.root)
        if keys is None:
            keys = self._roots[profile.root] = self._derive(profile)
        return keys

    def _derive(self, profile: Profile) -> _RootKeys:
        """The keys of ``profile``'s browser root: the ones the secrets give, and the rest derived (ADR-0128)."""
        given = self.decryption.chromium_browsers.get(self._root_path(profile))
        v10, v20 = (None, None) if given is None else (given.v10_key, given.v20_key)
        if v10 is not None and v20 is not None:
            return _RootKeys(v10=v10, v20=v20)
        derived = self._derive_from_master_keys(profile)
        return _RootKeys(
            v10=v10 if v10 is not None else derived.v10,
            v20=v20 if v20 is not None else derived.v20,
            v20_unsupported_flag=v20 is None and derived.v20_unsupported_flag,
            v20_unavailable=derived.v20_unavailable if v20 is None else None,
            unavailable=derived.unavailable,
        )

    def _derive_from_master_keys(self, profile: Profile) -> _RootKeys:
        """The keys of ``profile``'s browser root from its ``Local State`` and the user's and SYSTEM's master keys, given or derived."""
        decryption = self.decryption
        username = self._username(profile)
        secret = decryption.windows_users.get(username) if username is not None else None
        given = secret.dpapi_master_keys if secret is not None else None
        if decryption.dpapi_dir is None and not given:
            return _RootKeys(unavailable=decryption.unavailable)
        if secret is None:
            return _RootKeys(unavailable=REASON_NO_USER_SECRET)
        user_keys: windows_dpapi.MasterKeys = windows_dpapi.with_given_master_keys({}, given or {})
        if decryption.dpapi_dir is not None:
            derived: dict[str, windows_dpapi.MasterKeyFile] = {}
            for folder in decryption.dpapi_folders.get(username, ()):  # type: ignore[arg-type]
                derived.update(
                    windows_dpapi.user_master_keys(
                        decryption.dpapi_dir,
                        folder,
                        password=secret.password,
                        password_sha1=secret.password_sha1,
                        password_nt_hash=secret.password_nt_hash,
                    )
                )
            user_keys = windows_dpapi.with_given_master_keys(derived, given or {})
        if not user_keys:
            return _RootKeys(unavailable=REASON_NO_MASTER_KEY)
        local_state = profile.root / LOCAL_STATE
        if not (local_state.is_file() and windows_dpapi.is_inside(local_state, self.artifact)):
            # A Local State that is a link out of the artifact is not evidence: its keys are never read.
            return _RootKeys(unavailable=REASON_NO_LOCAL_STATE_KEY)
        v10 = windows_dpapi.chromium_v10_key(local_state, user_keys)
        system = self._system_keys()
        content = windows_dpapi.chromium_v20_content(local_state, system, user_keys) if system else None
        if content is not None and not windows_dpapi.is_supported_v20_flag(content):
            return _RootKeys(v10=v10, v20_unsupported_flag=True)
        v20 = (
            windows_dpapi.chromium_v20_key(local_state, system, user_keys, windows_dpapi.CHROME_ELEVATION_CONSTANTS, self._ksp_keys(system))
            if content is not None
            else None
        )
        # The envelope opened into flag 3 content, but no KSP key of the three stores authenticated it (ADR-0149).
        no_ksp = content is not None and v20 is None and windows_dpapi.is_ksp_flag(content)
        return _RootKeys(v10=v10, v20=v20, v20_unavailable=REASON_NO_KSP_KEY if no_ksp else None)

    def _root_path(self, profile: Profile) -> str:
        """The browser root's path below the artifact, as the secrets file names it; empty when the root is not below it."""
        try:
            return profile.root.relative_to(self.artifact).as_posix()
        except ValueError:
            return ""

    def _username(self, profile: Profile) -> str | None:
        """The Windows user whose folder of the artifact holds ``profile``'s root, or ``None`` when the secrets name none of them."""
        try:
            relative = profile.root.relative_to(self.artifact).as_posix()
        except ValueError:
            return None
        for folder, username in self.decryption.user_folders.items():
            if relative == folder or relative.startswith(f"{folder}/"):
                return username if username in self.decryption.windows_users else None
        return None

    def _system_keys(self) -> windows_dpapi.MasterKeys:
        """The SYSTEM master keys: the ones given and, with a ``windows_dpapi_dir``, the ones derived from it (the derived one wins)."""
        if self._system is None:
            derived: dict[str, windows_dpapi.MasterKeyFile] = {}
            if self.decryption.dpapi_dir is not None:
                credentials = windows_dpapi.system_credentials(self.decryption.dpapi_dir)
                derived = windows_dpapi.system_master_keys(self.decryption.dpapi_dir, credentials) if credentials is not None else {}
            self._system = windows_dpapi.with_given_master_keys(derived, self.decryption.system_master_keys)
        return self._system

    def _ksp_keys(self, system: windows_dpapi.MasterKeys) -> list[bytes]:
        if self._ksp is None:
            self._ksp = windows_dpapi.ksp_keys(self.decryption.dpapi_dir, system) if self.decryption.dpapi_dir is not None else []
        return self._ksp


@dataclass(slots=True)
class FirefoxDecryptor:
    """Opens the ``logins.json`` values of the Firefox profiles of one browser artifact, with the profile's ``key4.db`` or the NSS key given for it."""

    decryption: BrowserDecryption = field(repr=False)
    artifact: Path
    _keys: dict[Path, _FirefoxKey] = field(default_factory=dict, repr=False)

    def decrypt(self, ciphertext: str, profile: Profile) -> Outcome:
        """The text of one base64 ``encryptedUsername`` / ``encryptedPassword``; nothing for an empty one."""
        if not ciphertext:
            return Outcome()
        if not firefox_nss.is_supported_value_format(ciphertext):
            return Outcome(code=W_DECRYPTION_UNSUPPORTED, reason=REASON_UNSUPPORTED_FORMAT)
        held = self._key(profile)
        if held.key is None:
            return Outcome(code=held.code, reason=held.reason)
        plain = firefox_nss.decrypt_firefox_value(ciphertext, held.key)
        if plain is None:
            return Outcome(code=W_DECRYPTION_FAILED, reason=REASON_AUTHENTICATION)
        opened = _text(plain, None, host_bound=False)
        return replace(opened, unverified_key=held.unverified) if opened.text is not None else opened

    def _key(self, profile: Profile) -> _FirefoxKey:
        """The profile's NSS key, or why there is none; derived once per profile."""
        if profile.directory not in self._keys:
            self._keys[profile.directory] = self._derive(profile)
        return self._keys[profile.directory]

    def _derive(self, profile: Profile) -> _FirefoxKey:
        try:
            relative = profile.directory.relative_to(self.artifact).as_posix()
        except ValueError:
            return _FirefoxKey(code=W_DECRYPTION_KEY_UNAVAILABLE, reason=REASON_NO_PROFILE_SECRET)
        secret = self.decryption.firefox_profiles.get(relative)
        if secret is None:
            return _FirefoxKey(code=W_DECRYPTION_KEY_UNAVAILABLE, reason=REASON_NO_PROFILE_SECRET)
        if secret.nss_key is not None:
            return self._given_key(profile, secret.nss_key)
        key4 = profile.directory / "key4.db"
        if not (key4.is_file() and windows_dpapi.is_inside(key4, self.artifact)):
            # A key4.db that is a link out of the artifact is not evidence: its key is never read.
            return _FirefoxKey(code=W_DECRYPTION_KEY_UNAVAILABLE, reason=REASON_NO_MASTER_KEY)
        key = firefox_nss.firefox_master_key(key4, secret.primary_password or "")
        if key is None:
            return _FirefoxKey(code=W_DECRYPTION_KEY_UNAVAILABLE, reason=REASON_NO_MASTER_KEY)
        return _FirefoxKey(key=key)

    def _given_key(self, profile: Profile, key: bytes) -> _FirefoxKey:
        """A given NSS key, used only if it opens every value of the profile's ``logins.json`` that can be checked (ADR-0128).

        NSS values have no MAC, so the padding and the text are all there is to check; one value that fails makes the key not the profile's.
        """
        for ciphertext in self._values(profile):
            plain = firefox_nss.decrypt_firefox_value(ciphertext, key)
            if plain is None or _text(plain, None, host_bound=False).text is None:
                return _FirefoxKey(code=W_DECRYPTION_FAILED, reason=REASON_AUTHENTICATION)
        return _FirefoxKey(key=key, unverified=True)

    def _values(self, profile: Profile) -> list[str]:
        """The non-empty values of the profile's ``logins.json`` in a layout that is opened; none when the file cannot be read."""
        path = profile.directory / "logins.json"
        if not (path.is_file() and windows_dpapi.is_inside(path, self.artifact)):
            return []
        try:
            document = json.loads(path.read_bytes())
        except (OSError, ValueError):
            return []
        logins = document.get("logins") if isinstance(document, dict) else None
        values = (
            [login.get(name) for login in logins if isinstance(login, dict) for name, _ in FIREFOX_LOGIN_COLUMNS] if isinstance(logins, list) else []
        )
        return [value for value in values if isinstance(value, str) and value and firefox_nss.is_supported_value_format(value)]
