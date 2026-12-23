# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What a browser task is given to decrypt its values in one run (docs/design/07-job-scheduler.md「ブラウザ復号素材の構築」, ADR-0120).

With ``--secrets`` the Scheduler picks, for each browser artifact, the ``windows_dpapi_dir`` of the same host that belongs to it, and
hands the task that directory with only the secrets of the users and Firefox profiles the artifact holds. This is all in memory: nothing
here is written to the case, a status, a log or an exception message, and a value is never printed (``repr`` is hidden). The keys
themselves are derived from these inputs by the crypto code that reads them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, NamedTuple

from atoami.core.case import resolve_artifact_path, verify_artifact_integrity
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from atoami.core.case import ArtifactEntry, CaseManifest, HostEntry
    from atoami.core.secrets_file import HostSecrets, SecretsFile

#: The browser capabilities that decrypt a value, read a version 5 session file or open an encrypted bookmark file. A run with ``--secrets`` runs them again even when
#: their last result is current, because no digest of a secret is kept to tell that the same secrets were used (design 07).
DECRYPTING_CAPABILITIES = frozenset(
    {
        "chromium_cookies",
        "chromium_logins",
        "chromium_credit_cards",
        "chromium_bookmarks",
        "firefox_logins",
        "chromium_session_commands",
        "chromium_session_navigations",
        "chromium_session_frames",
        "chromium_session_form_controls",
    }
)

REASON_NO_DPAPI_ARTIFACT = "no_dpapi_artifact"
REASON_AMBIGUOUS_DPAPI_ARTIFACT = "ambiguous_dpapi_artifact"


class UserSecret(NamedTuple):
    """A Windows user's secret: at most one password kind, and master keys by GUID (lowercase, no braces) as bytes. Its ``repr`` shows no value."""

    password: str | None = None
    password_sha1: str | None = None
    password_nt_hash: str | None = None
    dpapi_master_keys: dict[str, bytes] | None = None

    def __repr__(self) -> str:
        return "UserSecret(...)"


class ChromiumKeys(NamedTuple):
    """The keys given for one Chromium browser root: the ``v10`` key and the app-bound ``v20`` key (32 bytes each)."""

    v10_key: bytes | None = None
    v20_key: bytes | None = None

    def __repr__(self) -> str:
        return "ChromiumKeys(...)"


class FirefoxSecret(NamedTuple):
    """What opens one Firefox profile: its primary password or the NSS key itself (exactly one is set)."""

    primary_password: str | None = None
    nss_key: bytes | None = None

    def __repr__(self) -> str:
        return "FirefoxSecret(...)"


@dataclass(frozen=True, slots=True, repr=False)
class BrowserDecryption:
    """The inputs of one browser task: the key-material directory it uses and the secrets of what its artifact holds."""

    #: The verified ``windows_dpapi_dir`` of this browser artifact, or ``None`` when there is none to use (see ``unavailable``).
    dpapi_dir: Path | None
    #: Windows user name to the user's secret, for the users whose folder the browser artifact has.
    windows_users: dict[str, UserSecret] = field(default_factory=dict)
    #: Each folder of the browser artifact that holds a user of ``windows_users``, to that user name (``metadata.user_map`` decides whose).
    user_folders: dict[str, str] = field(default_factory=dict)
    #: Where each user of ``windows_users`` has Protect directories in ``dpapi_dir``: every folder registered for them alone, else ``Users/<username>``; empty when none is theirs for certain.
    dpapi_folders: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Firefox profile path below the browser artifact to its primary password or NSS key, for the profiles it holds.
    firefox_profiles: dict[str, FirefoxSecret] = field(default_factory=dict)
    #: Browser root path below the browser artifact to the keys given for it, for the Chromium roots it holds (ADR-0128).
    chromium_browsers: dict[str, ChromiumKeys] = field(default_factory=dict)
    #: The host's SYSTEM master keys by GUID (lowercase, no braces), as given (ADR-0128).
    system_master_keys: dict[str, bytes] = field(default_factory=dict)
    #: Why ``dpapi_dir`` is ``None``: ``no_dpapi_artifact`` or ``ambiguous_dpapi_artifact``.
    unavailable: str | None = None

    def __repr__(self) -> str:
        return "BrowserDecryption(...)"


def is_decrypting(capability: str) -> bool:
    """Whether the capability decrypts values, and so runs again with every ``--secrets`` run."""
    return capability in DECRYPTING_CAPABILITIES


def select_dpapi_artifact(host: HostEntry, browser: ArtifactEntry) -> tuple[ArtifactEntry | None, str | None]:
    """The ``windows_dpapi_dir`` that belongs to ``browser``, or why none does.

    A browser extracted from a disk image uses the set extracted from the same image and partition. One registered by hand uses the only
    set of the host. Several that cannot be told apart are not guessed between, and another host's are never looked at.
    """
    candidates = [artifact for artifact in host.artifacts if artifact.type is ArtifactType.WINDOWS_DPAPI_DIR]
    origin = browser.metadata.get("derived_from")
    if isinstance(origin, dict):
        same_volume = [artifact for artifact in candidates if artifact.metadata.get("derived_from") == origin]
        if same_volume:
            candidates = same_volume
        elif candidates:
            return None, REASON_NO_DPAPI_ARTIFACT
    if not candidates:
        return None, REASON_NO_DPAPI_ARTIFACT
    if len(candidates) > 1:
        return None, REASON_AMBIGUOUS_DPAPI_ARTIFACT
    return candidates[0], None


def _safe_relative(relative: str) -> bool:
    """Whether a key of the secrets file can name a place below an artifact: relative, with no ``..``, no drive and no backslash."""
    parts = PurePosixPath(relative).parts
    return bool(parts) and not PurePosixPath(relative).is_absolute() and ".." not in parts and "\\" not in relative and ":" not in parts[0]


def _holds(root: Path, relative: str) -> bool:
    """Whether the directory ``relative`` exists below ``root`` once links are followed, and is still inside it."""
    if not _safe_relative(relative):
        return False
    target = (root / relative).resolve()
    return target.is_dir() and target.is_relative_to(root.resolve())


def _explicit_folders(metadata: dict[str, object]) -> dict[str, set[str]]:
    """``metadata.user_map`` as the usernames each folder was registered for."""
    folders: dict[str, set[str]] = {}
    entries = metadata.get("user_map")
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and isinstance(entry.get("username"), str) and isinstance(entry.get("folder"), str):
            folders.setdefault(entry["folder"], set()).add(entry["username"])
    return folders


def _claimed_folders(explicit: dict[str, set[str]], username: str, fallback: str) -> list[str]:
    """The folders ``user_map`` gives to ``username`` alone, else the conventional ``fallback`` when nobody has registered it.

    A folder registered for two users belongs to neither. A user with registered folders owns all of them (design 04 allows several),
    and the fallback is never used for such a user nor for a folder registered for someone else; the result is then empty.
    """
    mapped = sorted(folder for folder, names in explicit.items() if names == {username})
    if mapped:
        return mapped
    return [] if fallback in explicit else [fallback]


def _user_folders(root: Path, browser: ArtifactEntry, usernames: Iterable[str]) -> dict[str, str]:
    """The folders of the browser artifact that belong to a user of the secrets file, as folder to username.

    ``metadata.user_map`` says which folder is whose (design 04); a user with no entry owns the folder of the same name. A folder
    the artifact does not hold is not used: the secrets of another user are never tried.
    """
    explicit = _explicit_folders(browser.metadata)
    return {folder: name for name in usernames for folder in _claimed_folders(explicit, name, name) if _holds(root, folder)}


def _dpapi_folders(support: ArtifactEntry, usernames: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """Where each user has Protect directories in the key-material directory: every folder registered for the user alone, else ``Users/<username>``.

    The same ownership rules as the browser side apply. A user with no folder that is theirs for certain is given an empty tuple, so that
    the association is unavailable on the record and nothing is guessed.
    """
    explicit = _explicit_folders(support.metadata)
    return {name: tuple(folder for folder in _claimed_folders(explicit, name, f"Users/{name}") if _safe_relative(folder)) for name in usernames}


class _Inputs(NamedTuple):
    """What the secrets file gives one browser artifact."""

    users: dict[str, UserSecret]
    folders: dict[str, str]
    firefox: dict[str, FirefoxSecret]
    chromium: dict[str, ChromiumKeys]
    system: dict[str, bytes]


def _keys(keys: dict[str, str] | None) -> dict[str, bytes] | None:
    return None if not keys else {guid: bytes.fromhex(key) for guid, key in keys.items()}


def _secrets_for(root: Path, browser: ArtifactEntry, host_secrets: HostSecrets | None) -> _Inputs:
    """The secrets of the Windows users, Chromium roots and Firefox profiles that a browser artifact holds, and where its folders of those users are."""
    if host_secrets is None:
        return _Inputs({}, {}, {}, {}, {})
    folders = _user_folders(root, browser, host_secrets.windows_users)
    users = {
        name: UserSecret(secret.password, secret.password_sha1, secret.password_nt_hash, _keys(secret.dpapi_master_keys))
        for name, secret in host_secrets.windows_users.items()
        if name in folders.values()
    }
    firefox = {
        path: FirefoxSecret(secret.primary_password, None if secret.nss_key is None else bytes.fromhex(secret.nss_key))
        for path, secret in host_secrets.firefox_profiles.items()
        if _holds(root, path)
    }
    chromium = {
        path: ChromiumKeys(*(None if key is None else bytes.fromhex(key) for key in (secret.v10_key, secret.v20_key)))
        for path, secret in host_secrets.chromium_browsers.items()
        if _holds(root, path)
    }
    system = _keys(host_secrets.windows_system.dpapi_master_keys) if host_secrets.windows_system is not None else None
    return _Inputs(users, folders, firefox, chromium, system or {})


def build_decryptions(
    case_manifest: CaseManifest,
    secrets: SecretsFile | None,
    *,
    case_dir: Path,
    browsers: Iterable[tuple[str, str]],
) -> dict[tuple[str, str], BrowserDecryption]:
    """What each ``(host_id, artifact_id)`` browser artifact of the run is given; empty without ``--secrets``.

    The ``windows_dpapi_dir`` a browser uses is verified here, before the differential decision, like every other input of the run;
    a rejected one fails the run with the usual integrity error.
    """
    if secrets is None:
        return {}
    hosts = {host.host_id: host for host in case_manifest.hosts}
    verified: set[tuple[str, str]] = set()
    result: dict[tuple[str, str], BrowserDecryption] = {}
    for host_id, artifact_id in sorted(set(browsers)):
        host = hosts[host_id]
        browser = next(artifact for artifact in host.artifacts if artifact.artifact_id == artifact_id)
        support, reason = select_dpapi_artifact(host, browser)
        given = _secrets_for(resolve_artifact_path(browser, case_dir), browser, secrets.hosts.get(host_id))
        if support is None:
            result[host_id, artifact_id] = BrowserDecryption(
                None,
                given.users,
                given.folders,
                {},
                firefox_profiles=given.firefox,
                chromium_browsers=given.chromium,
                system_master_keys=given.system,
                unavailable=reason,
            )
            continue
        if (host_id, support.artifact_id) not in verified:
            verify_artifact_integrity(support, case_dir, host_id)
            verified.add((host_id, support.artifact_id))
        result[host_id, artifact_id] = BrowserDecryption(
            resolve_artifact_path(support, case_dir),
            given.users,
            given.folders,
            _dpapi_folders(support, given.users),
            firefox_profiles=given.firefox,
            chromium_browsers=given.chromium,
            system_master_keys=given.system,
        )
    return result
