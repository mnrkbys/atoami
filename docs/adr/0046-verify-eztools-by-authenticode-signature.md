# ADR-0046: Verify EZ Tools by Authenticode Signature Instead of a SHA-256 Pin

- Status: Accepted
- Date: 2026-10-09
- Scope: `docs/design/05-configuration.md`「setup-tools.lock.yaml」「EZ Toolsの署名検証」, `docs/design/11-entrypoints.md`「`setup-tools`仕様」「EZ Toolsの導入」「`setup-tools pin`」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` STL-019, STL-026–STL-035, STL-047–STL-052 and「EZ Toolsの信頼ルートの更新手順」, `docs/design/02-architecture.md`, `config/setup-tools.lock.yaml`, `pyproject.toml`

## Context

ADR-0045 pinned every artifact `setup-tools` installs by SHA-256 in `config/setup-tools.lock.yaml`. EZ Tools is the one source for which that does not hold up. `https://download.ericzimmermanstools.com/net9/<Tool>.zip` carries no version, the vendor replaces the content in place, and no official location keeps the older builds. A pinned digest stops matching at the next vendor update and the old bytes cannot be fetched again, so every update stops `install` and `update` with `E_SETUP_DIGEST_MISMATCH` until someone re-pins. The re-pin then trusts whatever the endpoint serves at that moment, which is the trust-on-first-use level ADR-0045 accepted only as the price of the lock. ADR-0045's "Revisit When" names Authenticode verification as the thing that could replace the EZ Tools pin, and chapter 12 recorded the open question.

Facts established on 2026-10-09 (the six `net9` archives were fetched again; their SHA-256 matched the lock):

- Every `.exe` and `.dll` in the six archives (78 files: RECmd with its 66 plugin DLLs, LECmd, JLECmd, MFTECmd, AmcacheParser, PECmd) is Authenticode-signed. The signer is `CN=ZimTech LLC`, issued by `Sectigo Public Code Signing CA R36`, which chains to `Sectigo Public Code Signing Root R46`. Each signature carries an RFC 3161 timestamp from `Sectigo Public Time Stamping Signer R36` / `CA R36`, which chains to `Sectigo Public Time Stamping Root R46`. The only unsigned files are data (`.reb`, `.runtimeconfig.json`, `.md` and similar).
- The leaf is valid from 2026-01-02 to 2029-01-01 and the intermediate until 2036. A leaf is replaced every few years and an intermediate more rarely; both travel inside each signature. Neither can be a pin that survives a vendor update.
- The root that the signature bundles is a cross-certificate issued by `AAA Certificate Services` (expires 2028-12-31), not the self-signed root. The self-signed roots (Code Signing: SHA-256 `7E:76:26:0A:…:1A:38`; Time Stamping: `49:41:B0:01:…:46:A5`; both expire 2046-03-21) are in Microsoft's trusted root program and are published by Sectigo.
- Hayabusa and evtx_dump for Windows are unsigned; there is nothing to verify for them. Nothing was checked for NTFS Log Tracker.
- Python `signify` 0.9.2 (MIT, pure Python) verified all 78 files offline with a trust store holding only the two self-signed roots, rejected a tampered file, a file without a signature and a non-PE file, and detected tampering inside the timestamp token. Its default trust store (Microsoft's certificate trust list) fails every file on an ML-DSA OID, so a store of our own is needed regardless.
- `signify` verifies through `oscrypto`, whose latest release (1.3.0, 2022) cannot read an OpenSSL version with a two-digit part (`LibraryNotFoundError: Error detecting the version of libcrypto`). That is every OpenSSL 3.0.10 or later in the 3.0 series, for example Ubuntu 24.04 (3.0.13), reproduced with that libcrypto. The fix (wbond/oscrypto `d5f3437e`, 2023-08-17) is on the main branch but unreleased; the maintainer of `signify` has said so (ralphje/signify#57). On Windows `oscrypto` uses CNG and does not go through the faulty code.

## Decision

**EZ Tools archives (`<Tool>.zip`) are no longer pinned by SHA-256. After unpacking into a staging directory and before anything is published or run, every `.exe` and `.dll` in it must carry an Authenticode signature that verifies against two pinned roots and was made by `ZimTech LLC`.** One unsigned or invalid file stops the install with `E_SETUP_SIGNATURE_INVALID`. Files that are not executables (`.runtimeconfig.json`, `.reb`, maps) are not covered. The Linux .NET runtime tarball is a versioned artifact and stays pinned by SHA-256 as in ADR-0045; so does every other tool.

**What is trusted is fixed in code and in two committed certificates, and nothing else.**

- The trust store is exactly two self-signed roots, shipped as package data: Sectigo Public Code Signing Root R46 and Sectigo Public Time Stamping Root R46. Both are needed: the timestamp token chains to the second root, and with only the first every signature fails on its countersignature.
- A signature is accepted when the signature and the file digest verify, the chain of the signing certificate reaches one of the pinned roots, the leaf's common name is `ZimTech LLC` and its extended key usage permits code signing. The certificate's validity is judged at the time the timestamp token records, so an expired leaf does not stop a file signed while it was valid. No thumbprint of a leaf or intermediate is pinned (they change at every renewal and travel inside the signature), no issuer name is matched (the pinned roots already bound it), and revocation is not checked (it needs the network, and `setup-tools` has to work offline once the archives are fetched).
- The policy is code constants, not configuration. `install` and `update` keep reading only the lock; the signer and the roots change by a code change that is reviewed, not by an edit to a file an operator owns.

**The lock keeps the key and `url` of each EZ Tools archive and drops its `sha256`.** The lock still lists what is fetched, and `pin --tool eztools` still resolves and writes the Linux runtime's SHA-256. For the archives it fetches each one, verifies the signatures, and writes only the URL; it reports the signer, the number of files verified and the range of signing times, which is the only version information the archives have. A failed verification stops `pin` without writing. `pin --check` still writes nothing, and a failed verification is an error there too (it is how the development side notices a vendor change before a release).

**The verification library is `signify`, with `oscrypto` pinned to a git commit that contains the fix.** `oscrypto` is added as a direct dependency at a commit of its repository until a release that contains the fix is on PyPI. Which commit, and how the override is written, are decided when it is implemented.

**Roots are added by a development-side procedure, not by the user.** A new root is obtained from Sectigo, its fingerprint is compared with Microsoft's root program (the same list `mscerts` carries) and with a second independent source, and the certificate, fingerprint and source are recorded in chapter 5. Old roots stay for a transition period. A change of signer or of certificate authority is a change of trust policy and gets an ADR; a new root of the same authority is an ordinary reviewed change. When a signature does not reach a pinned root, the error names the topmost certificate that could be built from the certificates bundled in the signature (its subject, issuer and DER SHA-256, whether it is self-signed, and whether the signature or the timestamp chain failed), so that the report gives the root-update procedure something to start from. That topmost certificate need not be a self-signed root: it can be a cross-certificate issued to the root, or, when the bundled chain stops early, an intermediate or the leaf, in which case its issuer names the missing certificate. Telling these apart is left to the person following the procedure, who checks Sectigo's published information; the message is built offline and adds nothing to what is trusted. The procedure is in chapter 14.

## Alternatives Considered

### A. Keep the SHA-256 pin and re-pin on every vendor update

Rejected. This is ADR-0045's position. It stops every installation at each vendor update, and the re-pin is a trust-on-first-use step, so the pin adds little against a compromised endpoint at the time of the first fetch. A signature check holds for every build the vendor signs, including builds the operator has never seen, and refuses what the vendor did not sign.

### B. `osslsigncode`

Rejected. It verifies all 78 files, but a failed timestamp verification (a wrong timestamp root, or a tampered token) still ends with exit status 0, so trust in the signing time would rest on parsing its output. It offers no way to require the signer name or the key usage and would be matched against text. It is an external binary, which makes it a new tool for `setup-tools` to fetch, pin and place for Windows, Linux x86_64 and aarch64 (no Linux aarch64 build is published; the Windows build is a third-party MinGW archive), and the verification of EZ Tools would depend on installing another tool first. The Windows and Linux paths stop being the same.

### C. LIEF

Rejected. It checks signature integrity and certificate chains (`x509.is_trusted_by`), is Apache-2.0 and ships wheels for the platforms in use. But it does not verify the RFC 3161 timestamp: tampering inside the timestamp token went unnoticed and the signing time is not exposed, so "judged at the signing time" cannot be met without writing the RFC 3161 and CMS verification ourselves, which is cryptographic code of our own. Its chain check also takes a certificate against the roots only, so the chain through the intermediate has to be walked by our code, and in version 1.0.0 `x509.parse` returns nothing until a PE has been parsed once in the process.

### D. Our own verification

Rejected. Computing the Authenticode digest, verifying PKCS #7 and RFC 3161 and building the chain is cryptographic code that has to be right for every file; a defect fails open. `signify` already does it and was checked on the real files.

### E. Pin the leaf or intermediate certificate, or its thumbprint

Rejected. The leaf is replaced every few years and the intermediate more rarely, each at the vendor's discretion, and the next EZ Tools build can carry a new one. Pinning either would stop every install at each renewal, the same failure as Alternative A. Pinning the roots keeps the control (only what chains to Sectigo's code signing root and is signed by ZimTech LLC) and moves the failure to the rare event of a new root.

### F. Use Microsoft's trust store through `signify` (`mscerts`) or the operating system's

Rejected. Microsoft's store trusts hundreds of roots and every one of them would be accepted for code signing; the point of the control is that only Sectigo's code signing root is. The default store of `signify` also fails on this data (ML-DSA OID in the trust list). The operating system's store differs by platform and is not under the project's control.

### G. Match the issuer name instead of pinning roots

Rejected as redundant. With the roots pinned, a chain that reaches them already fixes the issuing authority; matching the intermediate's name would add a failure at every intermediate rotation under the same root without adding trust.

### H. Fork `oscrypto` and publish it, patch it at run time, or vendor it

Rejected. A fork on PyPI makes the project responsible for another distribution of a cryptographic dependency. The fault is at import time, before our code can intervene, so a run-time patch would replace a module or a regular expression ahead of the import, which is fragile and hard to read for a one-character fix. Vendoring puts the same code into this repository. The unreleased fix is already in the upstream repository.

### I. Keep `oscrypto` 1.3.0 from PyPI

Rejected. Verification fails closed on Ubuntu 24.04 and Debian 12, which are primary Linux targets, so `setup-tools` would not install EZ Tools there.

### J. Automate the root update, or trust any root the Microsoft program trusts

Rejected. A command that fetches the missing root and adds it, or a store that accepts every root of Microsoft's program, removes the reason for pinning: the first would add whatever root the next failing signature points at, and the second would accept any code signing root and any signer of it. Updating a root is rare and is a decision (is this the same authority and signer?), so it stays a reviewed manual change with the fingerprint compared against two independent sources. What is automated is only the diagnosis: the failure message carries the information the procedure starts from, not a decision.

### K. Unpack the verified archive again after the check

Rejected. The files that were verified have to be the files that are published: publishing is done from the verified staging directory, not from a second extraction of the archive.

## Consequences

### Positive

- A vendor update no longer stops `install` and `update`. A build signed by ZimTech LLC under Sectigo's roots installs without any change to the repository.
- A replaced or modified executable (one that is unsigned, signed by someone else, signed under another authority, or altered after signing) fails before it is published or run. The check is the same on Windows and Linux.
- A leaf renewal, or a new intermediate under the same roots, needs no action. An expired signing certificate does not stop a file signed while it was valid.

### Negative

- Not everything in an archive is covered. Files that carry no signature (`.runtimeconfig.json`, `.reb`, maps) can be replaced undetected; `.runtimeconfig.json` selects the runtime the tool starts on. Types that cannot carry an Authenticode signature, such as shared objects and scripts, are not looked at either; the archives contain none today.
- An old, validly signed build is accepted. There is no version in the URL, revocation is not checked, and the signing time is not compared with anything, so a rollback to an earlier genuine release cannot be detected. A mixture of genuine signed files from different builds also passes, each file on its own.
- The control moves from "the bytes a person reviewed" to "the signer". An operator who can sign as ZimTech LLC under Sectigo's code signing root, or a compromise of the vendor's signing key, defeats it. Revocation of that certificate is not noticed.
- The installed build is identified by the SHA-256 and the signing times in the output, not by a pinned value; two hosts that install at different times can hold different builds. The lock records what is fetched, not what is installed.
- A change of root, for example Sectigo moving signatures to its E46 (ECC) roots or the vendor changing authority, stops every install with `E_SETUP_SIGNATURE_INVALID` until a release adds the new root. The operator cannot fix it and waits for a release. The development side can see it coming with `pin --tool eztools` before it reaches users.
- `oscrypto` is a dependency from a git commit. A commit hash fixes the revision but there is no hash of an artifact, installing needs `git` and the network, and a package with a direct reference to a repository cannot be uploaded to PyPI. Installing the project by other means than the lock (a plain `pip install` of the dependencies) can still pick `oscrypto` 1.3.0 and fail on OpenSSL 3.0.10 or later. The commits between 1.3.0 and the one chosen come with it.
- `signify` brings `asn1crypto`, `certvalidator`, `oscrypto` (unmaintained on PyPI since 2022), `mscerts` and `typing_extensions`. `mscerts` is not used for trust here.
- Windows verification goes through `oscrypto`'s CNG backend, which was not exercised on a Windows host when this was decided.

## Revisit When

A release of `oscrypto` that contains the OpenSSL version fix is on PyPI (move the dependency back to it), or `signify` stops depending on `oscrypto`. EZ Tools starts publishing versioned URLs or digests of its own (a pin could be considered again, to detect rollback). The vendor changes signer or certificate authority, or Sectigo retires R46 (a change of trust policy, with its own ADR). A way to cover the data files in an archive appears, for example signed manifests. A Windows host shows a `signify` failure the Linux checks did not.

## References

- ADR-0045 (pins every `setup-tools` artifact by SHA-256; its "Revisit When" named this decision, and its statements for EZ Tools are superseded by this ADR; the rest of ADR-0045 stands)
- `docs/design/05-configuration.md`「setup-tools.lock.yaml」「EZ Toolsの署名検証」
- `docs/design/11-entrypoints.md`「EZ Toolsの導入」「`setup-tools pin`」
- `docs/design/14-quality-and-ops.md`「`setup-tools`契約のテスト方針」「EZ Toolsの信頼ルートの更新手順」
- Sectigo root certificates, http://crt.sectigo.com/SectigoPublicCodeSigningRootR46.crt and http://crt.sectigo.com/SectigoPublicTimeStampingRootR46.crt (checked 2026-10-09)
- signify, https://github.com/ralphje/signify (0.9.2); ralphje/signify#57
- oscrypto, https://github.com/wbond/oscrypto (fix `d5f3437e`, 2023-08-17; wbond/oscrypto#75, #78)
