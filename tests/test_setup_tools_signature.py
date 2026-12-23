# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Authenticode verification of the EZ Tools executables (14章 STL-047, STL-051, STL-052; ADR-0046).

The first group checks what the module decides (which files are verified, how a verdict is
reported) with a replaced per-file check. The second pins the two trusted roots. The third
verifies real signed files and runs only where an EZ Tools tree is installed.
"""

# ruff: noqa: S101

from __future__ import annotations

import hashlib
import os
import struct
import subprocess
import sys
import textwrap
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest

from atoami.tool_setup import signature
from atoami.tool_setup.signature import ChainTop, FileSignature, SignatureFailure, SignatureSummary, verify_tree
from tests.setup_lock_support import EZ_TOOL_NAMES, EZ_ZIP_MEMBERS

if TYPE_CHECKING:
    from collections.abc import Callable

_REPOSITORY = Path(__file__).resolve().parent.parent
_INSTALLED = _REPOSITORY / "tools" / "eztools" / "net"

#: What chapter 5 lists for the two roots: the SHA-256 of the DER bytes of each certificate.
_ROOT_SHA256 = {
    "sectigo-public-code-signing-root-r46.pem": "7E:76:26:0A:E6:9A:55:D3:F0:60:B0:FD:18:B2:A8:C0:14:43:C8:7B:60:79:10:30:C9:FA:0B:05:85:10:1A:38",
    "sectigo-public-time-stamping-root-r46.pem": "49:41:B0:01:B8:A9:7E:96:1B:78:17:C9:D9:E9:60:EC:4B:05:6B:FC:91:5A:8C:1A:AB:F6:EF:6B:3A:C0:46:A5",
}


def _at(day: int) -> datetime:
    return datetime(2026, 5, day, 12, tzinfo=UTC)


def _tree(root: Path, names: list[str]) -> Path:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    return root


# ---------------------------------------------------------------------------
# STL-047: which files are verified, and how a verdict is reported
# ---------------------------------------------------------------------------


def test_every_exe_and_dll_at_any_depth_and_in_any_letter_case_is_verified_and_nothing_else(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        ["A.exe", "A.dll", "B.EXE", "Plugins/P.Dll", "deep/er/Q.dll", "A.runtimeconfig.json", "maps/x.reb", "notes.md", "a.dll.txt"],
    )
    seen: list[str] = []

    def verify(path: Path) -> FileSignature:
        seen.append(path.relative_to(root).as_posix())
        return FileSignature(signer="ZimTech LLC", signed_at=_at(1))

    summary = verify_tree("A.zip", root, verify=verify)

    assert sorted(seen) == ["A.dll", "A.exe", "B.EXE", "Plugins/P.Dll", "deep/er/Q.dll"]
    assert summary.files == 5


def test_a_directory_named_like_an_executable_is_not_a_file_to_verify(tmp_path: Path) -> None:
    root = _tree(tmp_path, ["real.exe"])
    (root / "folder.dll").mkdir()

    summary = verify_tree("A.zip", root, verify=lambda _path: FileSignature(signer="ZimTech LLC", signed_at=None))

    assert summary.files == 1


def test_an_archive_without_its_own_executables_is_refused_instead_of_passing_with_nothing_to_check(tmp_path: Path) -> None:
    root = _tree(tmp_path, ["other.exe", "other.dll", "LECmd.runtimeconfig.json"])

    with pytest.raises(RuntimeError, match=r"^E_SETUP_SIGNATURE_INVALID: LECmd.zip: LECmd.exe is not in the archive"):
        verify_tree("LECmd.zip", root, required=["LECmd.exe", "LECmd.dll"], verify=lambda _path: FileSignature(signer="ZimTech LLC", signed_at=None))


def _signed_unless_named(*unsigned: str) -> Callable[[Path], FileSignature]:
    """A check that refuses the named files as unsigned and accepts the rest."""

    def verify(path: Path) -> FileSignature:
        if path.name in unsigned:
            raise SignatureFailure("unsigned")  # noqa: EM101 -- a failure kind, not a message
        return FileSignature(signer="ZimTech LLC", signed_at=_at(1))

    return verify


def _sqlite_tree(root: Path) -> tuple[Path, dict[str, str]]:
    """An archive holding its own executables and three unsigned native libraries, with the SHA-256 of each."""
    tree = _tree(root, ["AmcacheParser.exe", "AmcacheParser.dll", "AmcacheParser.runtimeconfig.json"])
    pins = {}
    for name in ("e_sqlite3.dll", "libe_sqlite3.so", "libe_sqlite3.dylib"):
        (tree / name).write_bytes(name.encode())
        pins[name] = hashlib.sha256(name.encode()).hexdigest()
    return tree, pins


def test_unsigned_code_that_matches_its_pin_is_accepted_and_is_not_counted_as_signed(tmp_path: Path) -> None:
    """STL-053: an unsigned .dll and the .so and .dylib files (never asked about their signature) pass on the lock's SHA-256."""
    root, pins = _sqlite_tree(tmp_path)
    asked: list[str] = []

    def verify(path: Path) -> FileSignature:
        asked.append(path.name)
        return _signed_unless_named("e_sqlite3.dll")(path)

    summary = verify_tree("AmcacheParser.zip", root, required=["AmcacheParser.exe", "AmcacheParser.dll"], unsigned_files=pins, verify=verify)

    assert sorted(asked) == ["AmcacheParser.dll", "AmcacheParser.exe", "e_sqlite3.dll"]
    assert summary.files == 2
    assert summary.unsigned_files == pins


def test_without_pins_unsigned_code_is_only_collected_for_pin_to_record(tmp_path: Path) -> None:
    root, pins = _sqlite_tree(tmp_path)

    summary = verify_tree("AmcacheParser.zip", root, verify=_signed_unless_named("e_sqlite3.dll"))

    assert summary.unsigned_files == pins


@pytest.mark.parametrize("name", ["e_sqlite3.dll", "libe_sqlite3.so", "libe_sqlite3.dylib"])
def test_unsigned_code_the_lock_does_not_pin_is_refused_as_unsigned(tmp_path: Path, name: str) -> None:
    root, pins = _sqlite_tree(tmp_path)
    del pins[name]

    with pytest.raises(RuntimeError, match=rf"^E_SETUP_SIGNATURE_INVALID: AmcacheParser.zip: {name}: it carries no Authenticode signature") as raised:
        verify_tree("AmcacheParser.zip", root, unsigned_files=pins, verify=_signed_unless_named("e_sqlite3.dll"))

    assert "setup-tools pin --tool eztools" in str(raised.value)


def test_unsigned_code_that_differs_from_its_pin_is_a_digest_mismatch_naming_both_values_and_the_pin_command(tmp_path: Path) -> None:
    root, pins = _sqlite_tree(tmp_path)
    (root / "libe_sqlite3.so").write_bytes(b"replaced")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH: AmcacheParser.zip: libe_sqlite3.so") as raised:
        verify_tree("AmcacheParser.zip", root, unsigned_files=pins, verify=_signed_unless_named("e_sqlite3.dll"))

    message = str(raised.value)
    assert hashlib.sha256(b"replaced").hexdigest() in message
    assert pins["libe_sqlite3.so"] in message
    assert "setup-tools pin --tool eztools" in message


def test_a_pin_the_archive_has_no_unsigned_file_for_is_a_digest_mismatch(tmp_path: Path) -> None:
    root, pins = _sqlite_tree(tmp_path)
    (root / "libe_sqlite3.dylib").unlink()

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH: AmcacheParser.zip: libe_sqlite3.dylib is not an unsigned file of the archive"):
        verify_tree("AmcacheParser.zip", root, unsigned_files=pins, verify=_signed_unless_named("e_sqlite3.dll"))


@pytest.mark.parametrize("kind", ["invalid-signature", "wrong-signer", "untrusted-chain", "timestamp"])
def test_a_pin_does_not_excuse_a_signature_that_is_present_but_refused(tmp_path: Path, kind: signature.FailureKind) -> None:
    root, pins = _sqlite_tree(tmp_path)

    def verify(path: Path) -> FileSignature:
        if path.name == "e_sqlite3.dll":
            raise SignatureFailure(kind)
        return FileSignature(signer="ZimTech LLC", signed_at=None)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_SIGNATURE_INVALID: AmcacheParser.zip: e_sqlite3.dll"):
        verify_tree("AmcacheParser.zip", root, unsigned_files=pins, verify=verify)


@pytest.mark.parametrize("pins", [False, True], ids=["pin", "install"])
def test_an_unsigned_exe_that_is_not_the_tools_own_is_never_accepted_or_pinned(tmp_path: Path, pins: bool) -> None:  # noqa: FBT001
    """Only a .dll can be pinned unsigned (ch.5): an extra .exe needs a signature in both modes."""
    root, digests = _sqlite_tree(tmp_path)
    (root / "bundled-helper.exe").write_bytes(b"helper")
    digests["bundled-helper.exe"] = hashlib.sha256(b"helper").hexdigest()

    with pytest.raises(
        RuntimeError, match=r"^E_SETUP_SIGNATURE_INVALID: AmcacheParser.zip: bundled-helper.exe: it carries no Authenticode signature"
    ):
        verify_tree(
            "AmcacheParser.zip",
            root,
            unsigned_files=digests if pins else None,
            verify=_signed_unless_named("e_sqlite3.dll", "bundled-helper.exe"),
        )


@pytest.mark.parametrize("own", ["AmcacheParser.exe", "AmcacheParser.dll"])
def test_a_tools_own_executable_needs_a_signature_even_when_it_is_pinned(tmp_path: Path, own: str) -> None:
    root, pins = _sqlite_tree(tmp_path)
    pins[own] = hashlib.sha256(b"x").hexdigest()

    with pytest.raises(RuntimeError, match=rf"^E_SETUP_SIGNATURE_INVALID: AmcacheParser.zip: {own}"):
        verify_tree(
            "AmcacheParser.zip", root, required=["AmcacheParser.exe", "AmcacheParser.dll"], unsigned_files=pins, verify=_signed_unless_named(own)
        )


def test_the_first_refused_file_stops_the_check_and_is_named_with_the_archive_and_the_expected_signer(tmp_path: Path) -> None:
    root = _tree(tmp_path, ["A.exe", "A.dll", "Plugins/Bad.dll"])
    asked: list[str] = []

    def verify(path: Path) -> FileSignature:
        asked.append(path.name)
        if path.name == "Bad.dll":
            raise SignatureFailure("wrong-signer", "the signing certificate is CN=Someone Else")  # noqa: EM101 -- a failure kind, not a message
        return FileSignature(signer="ZimTech LLC", signed_at=_at(1))

    with pytest.raises(RuntimeError, match=r"^E_SETUP_SIGNATURE_INVALID: RECmd.zip: Plugins/Bad.dll: ") as raised:
        verify_tree("RECmd.zip", root, verify=verify)

    message = str(raised.value)
    assert "not signed by ZimTech LLC" in message
    assert "CN=Someone Else" in message
    assert "pinned Sectigo root" in message
    assert "Re-pinning does not fix this" in message
    assert asked[-1] == "Bad.dll"


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("unsigned", "no Authenticode signature"),
        ("invalid-signature", "does not verify"),
        ("wrong-signer", "not signed by ZimTech LLC"),
        ("untrusted-chain", "certificate chain of its signature is not accepted"),
        ("timestamp", "timestamp countersignature is not accepted"),
    ],
)
def test_each_kind_of_failure_is_told_apart_in_the_message(kind: signature.FailureKind, expected: str) -> None:
    assert expected in signature.invalid_message("A.zip", "A.exe", SignatureFailure(kind))


@pytest.mark.parametrize("self_signed", [True, False])
def test_a_chain_that_misses_the_roots_names_where_it_ended_and_what_kind_of_certificate_that_is(self_signed: bool) -> None:  # noqa: FBT001
    """The topmost bundled certificate: which chain, its subject and issuer, its DER SHA-256, and whether it is self-signed."""
    top = ChainTop(
        side="timestamp",
        subject="CN=Sectigo Public Time Stamping Root R46, O=Sectigo Limited, C=GB",
        issuer="CN=Sectigo Public Time Stamping Root R46, O=Sectigo Limited, C=GB" if self_signed else "CN=USERTrust RSA Certification Authority",
        sha256="B5:3A:C1:5C",
        self_signed=self_signed,
    )

    message = signature.invalid_message("A.zip", "A.exe", SignatureFailure("timestamp", "chain verification failed", top))

    assert "the timestamp chain ends at CN=Sectigo Public Time Stamping Root R46" in message
    assert "DER SHA-256 B5:3A:C1:5C" in message
    assert "self-signed" in message
    assert ("not self-signed" in message) is not self_signed
    assert "issuer " in message
    assert "Detail: chain verification failed" in message


def test_the_summary_covers_timestamped_untimestamped_and_mixed_signatures(tmp_path: Path) -> None:
    """11章「出力」: ``signed_at`` is the range over the timestamped files only; none gives null and the verification time is never reported."""
    root = _tree(tmp_path, ["a.exe", "b.dll", "c.dll"])
    times = {"a.exe": _at(3), "b.dll": _at(1), "c.dll": None}

    mixed = verify_tree("A.zip", root, verify=lambda path: FileSignature(signer="ZimTech LLC", signed_at=times[path.name]))
    none = verify_tree("A.zip", root, verify=lambda _path: FileSignature(signer="ZimTech LLC", signed_at=None))
    every = verify_tree("A.zip", root, verify=lambda _path: FileSignature(signer="ZimTech LLC", signed_at=_at(2)))

    assert mixed.as_json() == {
        "signer": "ZimTech LLC",
        "files": 3,
        "timestamped": 2,
        "signed_at": {"earliest": "2026-05-01T12:00:00Z", "latest": "2026-05-03T12:00:00Z"},
    }
    assert none.as_json() == {"signer": "ZimTech LLC", "files": 3, "timestamped": 0, "signed_at": None}
    assert every.timestamped == every.files == 3
    assert SignatureSummary(signer="ZimTech LLC", files=0, timestamped=0, signed_at=None).as_json()["signed_at"] is None


# ---------------------------------------------------------------------------
# STL-051: the pinned roots
# ---------------------------------------------------------------------------


def test_the_trust_directory_holds_exactly_the_two_pinned_roots() -> None:
    assert tuple(_ROOT_SHA256) == signature.TRUSTED_ROOT_FILES
    assert sorted(path.name for path in signature.TRUST_DIRECTORY.iterdir()) == sorted(_ROOT_SHA256)


def test_each_root_is_the_certificate_chapter_5_lists_and_is_still_valid() -> None:
    """The fingerprint is the SHA-256 of the DER bytes (the PEM is decoded first), as Microsoft's root program lists it."""
    from signify.x509 import Certificate  # noqa: PLC0415

    fingerprints = {
        name: signature._fingerprint(Certificate.from_pem((signature.TRUST_DIRECTORY / name).read_bytes())) for name in signature.TRUSTED_ROOT_FILES
    }  # noqa: SLF001
    assert fingerprints == _ROOT_SHA256
    for name in _ROOT_SHA256:
        certificate = Certificate.from_pem((signature.TRUST_DIRECTORY / name).read_bytes())
        assert certificate.subject == certificate.issuer, f"{name} is not self-signed"
        assert certificate.valid_from < datetime.now(UTC) < certificate.valid_to
        assert certificate.valid_to.year == 2046


def test_the_store_trusts_those_two_roots_and_signifys_default_store_is_not_used() -> None:
    store = signature._trust_store(signature.TRUSTED_ROOT_FILES)  # noqa: SLF001
    assert len(list(store)) == 2


# ---------------------------------------------------------------------------
# STL-052: real signatures (only where an EZ Tools tree is installed)
# ---------------------------------------------------------------------------

_real = pytest.mark.skipif(not (_INSTALLED / "LECmd.exe").is_file(), reason="no EZ Tools tree under tools/eztools/net")


def _managed_executables(net_dir: Path) -> list[Path]:
    """The executables under ``net_dir`` that setup-tools installs, drawn from the layout of the archives it fetches.

    ``net_dir/`` can also hold tools setup-tools does not manage (those an older downloader placed there, some
    with unsigned DLLs), which an install neither verifies nor touches (design ch.11), so they are no part of this.
    A member inside a folder of an archive (RECmd's) stands for everything under that folder.
    """
    files: set[Path] = set()
    for tool in EZ_TOOL_NAMES:
        for member in EZ_ZIP_MEMBERS[tool]:
            parts = PurePosixPath(member).parts
            if len(parts) > 1:
                files.update(
                    path for path in net_dir.joinpath(parts[0]).rglob("*") if path.is_file() and path.suffix.lower() in signature.SIGNED_SUFFIXES
                )
            elif (net_dir / member).is_file() and (net_dir / member).suffix.lower() in signature.SIGNED_SUFFIXES:
                files.add(net_dir / member)
    return sorted(files)


@_real
def test_every_installed_executable_verifies_against_the_two_pinned_roots() -> None:
    files = _managed_executables(_INSTALLED)
    assert files, "the tree holds executables"
    assert _INSTALLED / "RECmd" / "RECmd.exe" in files or _INSTALLED / "LECmd.exe" in files

    for path in files:
        result = signature.verify_file(path)
        assert result.signer == "ZimTech LLC"
        assert result.signed_at is not None
        assert result.signed_at.tzinfo is not None


@_real
def test_a_changed_byte_a_removed_signature_and_a_file_that_is_not_a_pe_are_refused(tmp_path: Path) -> None:
    original = _INSTALLED / "LECmd.exe"
    data = bytearray(original.read_bytes())

    changed = tmp_path / "changed.exe"
    altered = bytearray(data)
    altered[0x400] ^= 0x01
    changed.write_bytes(altered)

    stripped = tmp_path / "stripped.exe"
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    magic = struct.unpack_from("<H", data, pe + 24)[0]
    directory = pe + 24 + (0x70 if magic == 0x20B else 0x60) + 4 * 8  # noqa: PLR2004 -- the security directory entry of the PE header
    struct.pack_into("<II", data, directory, 0, 0)
    stripped.write_bytes(data)

    not_a_pe = tmp_path / "not_a_pe.exe"
    not_a_pe.write_bytes(b"this is not an executable")

    for path, kind in ((changed, "invalid-signature"), (stripped, "unsigned"), (not_a_pe, "invalid-signature")):
        with pytest.raises(SignatureFailure) as raised:
            signature.verify_file(path)
        assert raised.value.kind == kind, path.name


@_real
def test_the_code_signing_root_alone_is_not_enough_because_the_timestamp_chain_reaches_the_other_root() -> None:
    """The timestamp chain ends at a cross-certificate under the Time Stamping root; the report says where it stopped."""
    with pytest.raises(SignatureFailure) as raised:
        signature.verify_file(_INSTALLED / "LECmd.exe", root_files=signature.TRUSTED_ROOT_FILES[:1])

    failure = raised.value
    assert failure.kind == "timestamp"
    assert failure.chain_top is not None
    assert failure.chain_top.side == "timestamp"
    assert "Sectigo Public Time Stamping Root R46" in failure.chain_top.subject
    assert failure.chain_top.self_signed is False
    assert len(failure.chain_top.sha256.split(":")) == 32  # noqa: PLR2004 -- a SHA-256 in colon-separated bytes


@_real
def test_the_time_stamping_root_alone_is_refused_on_the_signature_chain_and_names_the_code_signing_root() -> None:
    with pytest.raises(SignatureFailure) as raised:
        signature.verify_file(_INSTALLED / "LECmd.exe", root_files=signature.TRUSTED_ROOT_FILES[1:])

    failure = raised.value
    assert failure.kind == "untrusted-chain"
    assert failure.chain_top is not None
    assert failure.chain_top.side == "signature"
    # The chain stops at the Code Signing root's cross-certificate when the signature embeds it, and at the
    # intermediate CA it issued when it does not (LECmd 2026.10.4); either way the report names that root.
    top = failure.chain_top
    assert "Sectigo Public Code Signing Root R46" in top.subject or "Sectigo Public Code Signing Root R46" in top.issuer


@_real
@pytest.mark.skipif(
    not (os.environ.get("ATOAMI_TEST_LIBCRYPTO") and os.environ.get("ATOAMI_TEST_LIBSSL")),
    reason="set ATOAMI_TEST_LIBCRYPTO and ATOAMI_TEST_LIBSSL to the libraries of an OpenSSL 3.0.10 or later (for example Ubuntu 24.04's 3.0.13)",
)
def test_verification_runs_on_an_openssl_whose_version_has_a_two_digit_part() -> None:
    """ADR-0046: PyPI's oscrypto 1.3.0 cannot read such a version; the pinned commit can. Run in a process of its own, as the backend is chosen once."""
    script = textwrap.dedent(
        """
        import os, sys
        from pathlib import Path
        import oscrypto
        oscrypto.use_openssl(os.environ["ATOAMI_TEST_LIBCRYPTO"], os.environ["ATOAMI_TEST_LIBSSL"])
        from atoami.tool_setup import signature
        files = [Path(argument) for argument in sys.argv[1:]]
        for path in files:
            signature.verify_file(path)
        print(len(files))
        """,
    )

    result = subprocess.run(  # noqa: S603 -- argv list, shell=False
        [sys.executable, "-I", "-c", script, *map(str, _managed_executables(_INSTALLED))],
        check=False,
        capture_output=True,
        text=True,
        cwd=_REPOSITORY,
        env={**os.environ, "PYTHONPATH": str(_REPOSITORY)},
    )

    assert result.returncode == 0, result.stderr
    assert int(result.stdout.strip()) >= 1


# ---------------------------------------------------------------------------
# STL-047 / STL-052: a file with several embedded signatures (built from a real one)
# ---------------------------------------------------------------------------


def _certificate_table(data: bytes) -> tuple[int, int, int]:
    """(offset of the security directory entry in the PE header, offset of the certificate table, its size)."""
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    magic = struct.unpack_from("<H", data, pe + 24)[0]
    directory = pe + 24 + (0x70 if magic == 0x20B else 0x60) + 4 * 8  # noqa: PLR2004 -- the security directory entry of the PE header
    offset, size = struct.unpack_from("<II", data, directory)
    assert offset + size == len(data), "the certificate table is the last thing in the file"
    return directory, offset, size


def _first_signature(data: bytes) -> bytes:
    _, offset, _ = _certificate_table(data)
    length = struct.unpack_from("<I", data, offset)[0]
    return data[offset + 8 : offset + length]


def _with_signatures(data: bytes, extra: list[tuple[int, bytes]], *, before: bool = False) -> bytes:
    """``data`` with more WIN_CERTIFICATE entries, each ``(revision, PKCS#7)``, after its own (or in front of it)."""
    directory, offset, size = _certificate_table(data)
    entries = []
    for revision, payload in extra:
        entry = struct.pack("<IHH", 8 + len(payload), revision, 2) + payload
        entries.append(entry + b"\0" * (-len(entry) % 8))
    table = data[offset:]
    new_table = (b"".join(entries) + table) if before else (table + b"".join(entries))
    changed = bytearray(data[:offset] + new_table)
    struct.pack_into("<II", changed, directory, offset, len(new_table))
    assert len(new_table) > size
    return bytes(changed)


def _recoded(payload: bytes, *, leaf_only: bool = False, drop_timestamp: bool = False) -> bytes:
    """The same signature with only the leaf certificate bundled, or without its (unauthenticated) timestamp."""
    from asn1crypto import cms  # noqa: PLC0415

    info = cms.ContentInfo.load(payload)
    signed = info["content"]
    if leaf_only:
        leaves = [choice for choice in signed["certificates"] if choice.chosen.subject.native["common_name"] == "ZimTech LLC"]
        signed["certificates"] = cms.CertificateSet(leaves)
    if drop_timestamp:
        for signer in signed["signer_infos"]:
            signer["unsigned_attrs"] = None
    return info.dump(force=True)


def _installed_executable(tmp_path: Path, build: Callable[[bytes], bytes]) -> Path:
    path = tmp_path / "LECmd.exe"
    path.write_bytes(build((_INSTALLED / "LECmd.exe").read_bytes()))
    return path


@_real
def test_a_later_signature_that_cannot_be_parsed_fails_the_file_instead_of_being_skipped(tmp_path: Path) -> None:
    """The first signature is genuine; the second has a revision signify does not know. Neither is skipped."""
    path = _installed_executable(tmp_path, lambda data: _with_signatures(data, [(0x201, _first_signature(data))]))

    with pytest.raises(SignatureFailure) as raised:
        signature.verify_file(path)

    assert raised.value.kind == "invalid-signature"


@_real
def test_the_failure_of_a_later_signature_is_diagnosed_from_that_signature_not_the_first(tmp_path: Path) -> None:
    """The second signature bundles only its leaf, so its chain ends at the leaf (issuer: the R36 intermediate), not at the first one's root."""
    path = _installed_executable(tmp_path, lambda data: _with_signatures(data, [(0x200, _recoded(_first_signature(data), leaf_only=True))]))

    with pytest.raises(SignatureFailure) as raised:
        signature.verify_file(path)

    failure = raised.value
    assert failure.kind == "untrusted-chain"
    assert failure.chain_top is not None
    assert failure.chain_top.side == "signature"
    assert "ZimTech LLC" in failure.chain_top.subject
    assert "Sectigo Public Code Signing CA R36" in failure.chain_top.issuer
    assert failure.chain_top.self_signed is False


@_real
@pytest.mark.parametrize("untimestamped_first", [False, True])
def test_a_file_keeps_its_signing_time_when_only_one_of_its_valid_signatures_is_timestamped(tmp_path: Path, untimestamped_first: bool) -> None:  # noqa: FBT001
    """Both signatures verify; the timestamp of the one that has it is the file's signing time, whichever comes first."""
    expected = signature.verify_file(_INSTALLED / "LECmd.exe").signed_at
    assert expected is not None
    path = _installed_executable(
        tmp_path,
        lambda data: _with_signatures(data, [(0x200, _recoded(_first_signature(data), drop_timestamp=True))], before=untimestamped_first),
    )

    result = signature.verify_file(path)
    summary = verify_tree("LECmd.zip", path.parent)

    assert result.signed_at == expected
    assert (summary.files, summary.timestamped) == (1, 1)
    assert summary.signed_at == (expected, expected)


@_real
@pytest.mark.parametrize("before", [False, True])
def test_a_signature_whose_cms_cannot_be_decoded_is_a_failed_signature_not_a_parser_exception(tmp_path: Path, before: bool) -> None:  # noqa: FBT001
    """A valid WIN_CERTIFICATE header around bytes that are not CMS: asn1crypto raises ValueError, which must not escape the contract."""
    path = _installed_executable(tmp_path, lambda data: _with_signatures(data, [(0x200, b"\0" * 8)], before=before))

    with pytest.raises(SignatureFailure) as raised:
        signature.verify_file(path)
    assert raised.value.kind == "invalid-signature"

    with pytest.raises(RuntimeError, match=r"^E_SETUP_SIGNATURE_INVALID: LECmd.zip: LECmd.exe: ") as tree_error:
        verify_tree("LECmd.zip", path.parent)
    assert "ZimTech LLC" in str(tree_error.value)
    assert not isinstance(tree_error.value, ValueError)


def test_a_file_the_parsers_cannot_make_sense_of_is_refused_by_the_check_not_by_a_crash(tmp_path: Path) -> None:
    """Whatever type a parser raises for hostile bytes, the verdict is a failed signature (no signify needed to see the contract)."""
    for name, content in (("empty.exe", b""), ("mz.dll", b"MZ" + b"\0" * 62), ("short.exe", b"MZ")):
        path = tmp_path / name
        path.write_bytes(content)
        with pytest.raises(SignatureFailure):
            signature.verify_file(path)


def test_the_managed_executables_leave_out_what_another_downloader_placed_in_net_dir(tmp_path: Path) -> None:
    """A tool setup-tools does not manage, with a DLL that is unsigned, is no part of the real-signature check (design ch.14 STL-052)."""
    net_dir = _tree(
        tmp_path,
        [
            "RECmd/RECmd.exe",
            "RECmd/RECmd.dll",
            "RECmd/Plugins/RegistryPlugin.A.dll",
            "LECmd.exe",
            "LECmd.dll",
            "LECmd.runtimeconfig.json",
            "TimelineExplorer/Plugins/TLEFileEZTools.dll",
            "Other/Plugins/x.dll",
            "EvtxECmd.exe",
            "EvtxECmd.dll",
        ],
    )

    managed = [path.relative_to(net_dir).as_posix() for path in _managed_executables(net_dir)]

    assert managed == ["LECmd.dll", "LECmd.exe", "RECmd/Plugins/RegistryPlugin.A.dll", "RECmd/RECmd.dll", "RECmd/RECmd.exe"]
