# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Authenticode verification of the EZ Tools executables.

The ``<Tool>.zip`` archives carry no version, so they are not pinned by SHA-256. Every
``.exe`` and ``.dll`` unpacked from them is checked instead: it has to be signed by
``ZimTech LLC`` under one of two pinned Sectigo roots, with the validity of the certificate
judged at the time the timestamp records. Code that carries no signature (an unsigned ``.dll``,
and every ``.so`` and ``.dylib``, which cannot carry one) is accepted only when its SHA-256 is
the one the lock pins in ``unsigned_files`` (docs/design/05-configuration.md「EZ Toolsの署名検証」,
docs/design/11-entrypoints.md「EZ Toolsの導入」, ADR-0046, ADR-0105). ``signify`` is imported where
it is used, so the rest of setup-tools does not load it.
"""

from __future__ import annotations

import functools
import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

from atoami.tool_setup._download import sha256_of_file

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from typing import BinaryIO

    from signify.x509 import Certificate, CertificateStore

#: The only signer accepted: the common name of the signing certificate's subject.
SIGNER_COMMON_NAME: Final = "ZimTech LLC"

#: The self-signed roots that are trusted, shipped as package data (design ch.5).
TRUST_DIRECTORY: Final = Path(__file__).parent / "trust"
TRUSTED_ROOT_FILES: Final = (
    "sectigo-public-code-signing-root-r46.pem",
    "sectigo-public-time-stamping-root-r46.pem",
)

#: The files that can carry an Authenticode signature; the data files beside them carry none.
SIGNED_SUFFIXES: Final = frozenset({".exe", ".dll"})

#: All the executable code that is checked. ``.so`` and ``.dylib`` cannot be signed, so they are only ever pinned.
CODE_SUFFIXES: Final = SIGNED_SUFFIXES | {".so", ".dylib"}

FailureKind = Literal["unsigned", "invalid-signature", "wrong-signer", "untrusted-chain", "timestamp"]
ChainSide = Literal["signature", "timestamp"]

#: How signify words the parse error of a PE that has no signature at all (a test of ``verify_file`` pins this).
_NO_CERTIFICATE_TABLE: Final = "does not contain a certificate table"

_KIND_TEXT: Final[dict[FailureKind, str]] = {
    "unsigned": "it carries no Authenticode signature",
    "invalid-signature": "its signature does not verify (the file may have been altered)",
    "wrong-signer": f"it is not signed by {SIGNER_COMMON_NAME}",
    "untrusted-chain": "the certificate chain of its signature is not accepted",
    "timestamp": "its timestamp countersignature is not accepted",
}


@dataclass(frozen=True)
class ChainTop:
    """The topmost certificate that can be built from the certificates bundled in a signature.

    Not necessarily a self-signed root: it can be a cross-certificate issued to the root, or
    an intermediate (or the leaf) when the bundled chain stops early. It tells a maintainer
    where the chain ends so that the missing root can be found; it is never trusted
    (design ch.14「EZ Toolsの信頼ルートの更新手順」).
    """

    side: ChainSide
    subject: str
    issuer: str
    sha256: str
    self_signed: bool

    def describe(self) -> str:
        kind = "self-signed" if self.self_signed else "not self-signed"
        return f"the {self.side} chain ends at {self.subject} (issuer {self.issuer}, {kind}, DER SHA-256 {self.sha256})"


class SignatureFailure(Exception):  # noqa: N818 -- a verdict about one file, reported as E_SETUP_SIGNATURE_INVALID by the caller
    """One file's signature was not accepted."""

    def __init__(self, kind: FailureKind, detail: str = "", chain_top: ChainTop | None = None) -> None:
        super().__init__(kind, detail)
        self.kind = kind
        self.detail = detail
        self.chain_top = chain_top


@dataclass(frozen=True)
class FileSignature:
    """What was verified for one file: who signed it and, when it has a timestamp, when."""

    signer: str
    #: The time the timestamp records, UTC; None for a signature without a timestamp.
    signed_at: datetime | None


@dataclass(frozen=True)
class SignatureSummary:
    """The verified files of one archive, as ``results[].artifacts[].signature`` reports them."""

    signer: str
    files: int
    #: How many of ``files`` carry a timestamp.
    timestamped: int
    #: The earliest and latest signing time among the timestamped files; None when there is none.
    signed_at: tuple[datetime, datetime] | None
    #: The SHA-256 of each unsigned code file (archive-relative path), which ``pin`` writes to the lock; not part of ``as_json``.
    unsigned_files: dict[str, str] = field(default_factory=dict)

    def as_json(self) -> dict[str, object]:
        signed_at = None if self.signed_at is None else {"earliest": _utc_text(self.signed_at[0]), "latest": _utc_text(self.signed_at[1])}
        return {"signer": self.signer, "files": self.files, "timestamped": self.timestamped, "signed_at": signed_at}


def _utc_text(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fingerprint(certificate: Certificate) -> str:
    digest = hashlib.sha256(certificate.to_der).hexdigest().upper()
    return ":".join(digest[index : index + 2] for index in range(0, len(digest), 2))


@functools.cache
def _trust_store(root_files: tuple[str, ...]) -> CertificateStore:
    """A store of exactly the named roots; signify's own default store (Microsoft's trust list) is not used."""
    from signify.x509 import Certificate, CertificateStore  # noqa: PLC0415 -- see the module docstring

    roots = [Certificate.from_pem((TRUST_DIRECTORY / name).read_bytes()) for name in root_files]
    return CertificateStore(roots, trusted=True)


def _signer_certificate(signed_data: object) -> Certificate:
    """The certificate a SignedData's signer info names, among the certificates bundled with it."""
    signer_info = signed_data.signer_info  # type: ignore[attr-defined]
    for certificate in signed_data.certificates:  # type: ignore[attr-defined]
        if certificate.serial_number == signer_info.serial_number and certificate.issuer == signer_info.issuer:
            return certificate
    msg = "the signer's certificate is not among the bundled certificates"
    raise LookupError(msg)


def _chain_top(signed_data: object, side: ChainSide) -> ChainTop | None:
    """Walk from the signer's certificate to its issuer through the bundled certificates, as far as they go."""
    try:
        current = _signer_certificate(signed_data)
    except LookupError:
        return None
    bundled = list(signed_data.certificates)  # type: ignore[attr-defined]
    visited = {current.to_der}
    while True:
        issuers = [c for c in bundled if c.subject == current.issuer and c.to_der not in visited]
        if not issuers:
            break
        current = issuers[0]
        visited.add(current.to_der)
    return ChainTop(
        side=side,
        subject=current.subject.dn,
        issuer=current.issuer.dn,
        sha256=_fingerprint(current),
        self_signed=current.subject == current.issuer,
    )


def _check_signer(signature: object) -> datetime | None:
    """Require the signing certificate to be ZimTech LLC's; return the timestamp's time, if the signature has one."""
    leaf = _signer_certificate(signature)
    if SIGNER_COMMON_NAME not in {str(value) for value in leaf.subject.get_components("CN")}:
        raise SignatureFailure("wrong-signer", f"the signing certificate is {leaf.subject.dn}")  # noqa: EM101 -- a failure kind, not a message
    countersigner = signature.signer_info.countersigner  # type: ignore[attr-defined]
    signed_at = getattr(countersigner, "signing_time", None) if countersigner is not None else None
    if signed_at is None:
        return None
    return signed_at if signed_at.tzinfo is not None else signed_at.replace(tzinfo=UTC)


def _failure(result: object, error: Exception | None, embedded: object) -> SignatureFailure:
    """Translate signify's verdict on one embedded signature into a failure kind, naming where its chain ends when a chain was the problem."""
    from signify.authenticode import AuthenticodeVerificationResult as Result  # noqa: PLC0415 -- see the module docstring

    detail = str(error) if error is not None else ""
    if result == Result.NOT_SIGNED:
        return SignatureFailure("unsigned", detail)
    if result in {Result.CERTIFICATE_ERROR, Result.COUNTERSIGNER_ERROR}:
        side: ChainSide = "timestamp" if result == Result.COUNTERSIGNER_ERROR else "signature"
        # The diagnosis is of the signature that failed, not of the first one in the file.
        signed_data = embedded.signer_info.countersigner if side == "timestamp" else embedded  # type: ignore[attr-defined]
        top = None if signed_data is None else _chain_top(signed_data, side)
        return SignatureFailure("timestamp" if side == "timestamp" else "untrusted-chain", detail, top)
    return SignatureFailure("invalid-signature", detail)


def _verify_stream(handle: BinaryIO, root_files: tuple[str, ...]) -> FileSignature:
    from signify.authenticode import AuthenticodeFile  # noqa: PLC0415 -- see the module docstring
    from signify.authenticode import AuthenticodeVerificationResult as Result  # noqa: PLC0415 -- same
    from signify.exceptions import ParseError  # noqa: PLC0415 -- see the module docstring

    try:
        authenticode = AuthenticodeFile.from_stream(handle)
        embedded_signatures = list(authenticode.iter_embedded_signatures(ignore_parse_errors=False))
    except ParseError as exc:
        if _NO_CERTIFICATE_TABLE in str(exc):
            raise SignatureFailure("unsigned", str(exc)) from exc  # noqa: EM101 -- a failure kind, not a message
        raise SignatureFailure("invalid-signature", f"it is not a signed executable: {exc}") from exc  # noqa: EM101 -- same
    if not embedded_signatures:
        raise SignatureFailure("unsigned")  # noqa: EM101 -- a failure kind, not a message
    store = _trust_store(root_files)
    expected_hashes = authenticode.get_fingerprints(*{embedded.digest_algorithm for embedded in embedded_signatures})
    signed_times: list[datetime | None] = []
    for embedded in embedded_signatures:
        result, error = Result.call(
            authenticode.verify_signature,
            embedded,
            expected_hashes=expected_hashes,
            trusted_certificate_store=store,
        )
        if result != Result.OK:
            raise _failure(result, error, embedded)
        signed_times.append(_check_signer(embedded))
    # A file is timestamped when a signature that verified carries a timestamp; the earliest of them is its signing time.
    timestamps = [moment for moment in signed_times if moment is not None]
    return FileSignature(signer=SIGNER_COMMON_NAME, signed_at=min(timestamps) if timestamps else None)


def verify_file(path: Path, *, root_files: tuple[str, ...] = TRUSTED_ROOT_FILES) -> FileSignature:
    """Verify one executable's Authenticode signature; every embedded signature has to pass. Raises ``SignatureFailure``.

    A signature that cannot be parsed fails the file rather than being skipped, and so does any other
    error the parsers raise for bytes they cannot read (they are not all ``ParseError``): the verdict is
    always a ``SignatureFailure``, never the parser's own exception. ``root_files`` is the set of roots
    trusted; production always uses the default, and a test narrows it.
    """
    try:
        with path.open("rb") as handle:
            return _verify_stream(handle, root_files)
    except (SignatureFailure, OSError):
        raise
    except Exception as exc:
        raise SignatureFailure("invalid-signature", f"it could not be verified: {type(exc).__name__}: {exc}") from exc  # noqa: EM101 -- a failure kind, not a message


def code_files(root: Path) -> list[Path]:
    """Every ``.exe``, ``.dll``, ``.so`` and ``.dylib`` under ``root`` (any depth, any letter case), in a stable order."""
    return sorted(path for path in root.rglob("*") if path.is_file() and path.suffix.lower() in CODE_SUFFIXES)


def invalid_message(archive: str, relative_path: str, failure: SignatureFailure, *, repin_helps: bool = False) -> str:
    """The ``E_SETUP_SIGNATURE_INVALID`` text: the archive, the file inside it, what failed and what was expected (design ch.11).

    ``repin_helps`` is for unsigned code the lock does not pin, which a new pin would record.
    """
    parts = [
        f"E_SETUP_SIGNATURE_INVALID: {archive}: {relative_path}: {_KIND_TEXT[failure.kind]}.",
        f"Expected a signature by {SIGNER_COMMON_NAME} that chains to a pinned Sectigo root.",
    ]
    if failure.chain_top is not None:
        parts.append(f"Where it stopped: {failure.chain_top.describe()}.")
    if failure.detail:
        parts.append(f"Detail: {failure.detail}")
    if repin_helps:
        parts.append(
            "The lock does not pin it in unsigned_files. If upstream added it on purpose, run `atoami setup-tools pin --tool eztools` "
            "and review the change to the lock before committing it.",
        )
    else:
        parts.append(
            "Re-pinning does not fix this (an EZ Tools archive has no digest in the lock). The signer or the root may have changed; "
            "the roots are updated by a release (docs/design/14-quality-and-ops.md「EZ Toolsの信頼ルートの更新手順」).",
        )
    return " ".join(parts)


def _unsigned_message(archive: str, relative_path: str, pinned: str, actual: str | None) -> str:
    """The ``E_SETUP_DIGEST_MISMATCH`` text for unsigned code that differs from its pin (``actual`` None: the archive has no such unsigned file)."""
    found = "is not an unsigned file of the archive" if actual is None else f"has SHA-256 {actual}"
    return (
        f"E_SETUP_DIGEST_MISMATCH: {archive}: {relative_path} {found}, but the lock pins {pinned}. "
        "If upstream replaced the file on purpose, run `atoami setup-tools pin --tool eztools` "
        "and review the change to the lock before committing it."
    )


def _check_pinned(archive: str, relative: str, digest: str, pins: Mapping[str, str]) -> None:
    """Accept unsigned code only when the lock pins that path with that SHA-256."""
    if relative not in pins:
        raise RuntimeError(invalid_message(archive, relative, SignatureFailure("unsigned"), repin_helps=True))
    if pins[relative] != digest:
        raise RuntimeError(_unsigned_message(archive, relative, pins[relative], digest))


def verify_tree(
    archive: str,
    root: Path,
    *,
    required: Iterable[str] = (),
    unsigned_files: Mapping[str, str] | None = None,
    verify: Callable[[Path], FileSignature] | None = None,
) -> SignatureSummary:
    """Verify every piece of code under ``root`` (an archive unpacked into an empty directory).

    ``required`` names files (matched by name, at any depth) that the archive has to contain
    and are therefore verified too: an archive without its own executable would otherwise
    pass with nothing to check. They always need a signature, pinned or not, and so does every ``.exe``.

    Code with no signature (an unsigned ``.dll``, any ``.so`` or ``.dylib``) is collected into
    ``SignatureSummary.unsigned_files`` with its SHA-256. With ``unsigned_files`` given (an install),
    it has to be pinned there with that digest and every pin has to be matched by a file; with
    ``None`` (a pin) it is only collected. A signature that is present but fails is never
    excused by a pin. Raises ``RuntimeError`` carrying ``E_SETUP_SIGNATURE_INVALID``, or
    ``E_SETUP_DIGEST_MISMATCH`` for unsigned code that differs from, or is missing against, its pin.
    """
    check = verify_file if verify is None else verify
    files = code_files(root)
    present = {path.name.lower() for path in files}
    needed = {name.lower() for name in required}
    for name in required:
        if name.lower() not in present:
            msg = f"E_SETUP_SIGNATURE_INVALID: {archive}: {name} is not in the archive, so there is no executable of its own to verify."
            raise RuntimeError(msg)
    verified: list[FileSignature] = []
    unsigned: dict[str, str] = {}
    for path in files:
        relative = path.relative_to(root).as_posix()
        if path.suffix.lower() in SIGNED_SUFFIXES:
            try:
                verified.append(check(path))
                continue
            except SignatureFailure as failure:
                # An .exe always needs its signature; only a .dll may be pinned unsigned, and never a tool's own.
                if failure.kind != "unsigned" or path.suffix.lower() == ".exe" or path.name.lower() in needed:
                    raise RuntimeError(invalid_message(archive, relative, failure)) from failure
        unsigned[relative] = sha256_of_file(path)
        if unsigned_files is not None:
            _check_pinned(archive, relative, unsigned[relative], unsigned_files)
    if unsigned_files is not None:
        for relative in sorted(unsigned_files.keys() - unsigned.keys()):
            raise RuntimeError(_unsigned_message(archive, relative, unsigned_files[relative], None))
    times = [item.signed_at for item in verified if item.signed_at is not None]
    return SignatureSummary(
        signer=SIGNER_COMMON_NAME,
        files=len(verified),
        timestamped=len(times),
        signed_at=(min(times), max(times)) if times else None,
        unsigned_files=unsigned,
    )
