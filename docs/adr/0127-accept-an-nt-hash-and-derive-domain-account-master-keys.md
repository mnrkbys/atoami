# ADR-0127: Accept an NT Hash and Derive Domain Account Master Keys

- Status: Accepted
- Date: 2026-11-01
- Scope: `docs/design/07-job-scheduler.md`「ブラウザ復号素材の構築」, `docs/design/11-entrypoints.md`「ブラウザ復号の秘密ファイル」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` (BRW-053)

## Context

ADR-0120 took a Windows user's secret as the plaintext `password` or its UTF-16LE SHA-1 (`password_sha1`).

A user's DPAPI master key is sealed with a key made from a password hash and the user's SID:

- a local account uses SHA-1;
- an older domain account uses the NT hash (MD4);
- a domain account on Windows 10 and later uses the NT hash put twice through PBKDF2-HMAC-SHA256 with the SID (10000 rounds, then 1, first 16 bytes).

dissect's `MasterKey` implements each of these: `decrypt_with_password` tries SHA-1 and MD4, `decrypt_with_hash` takes a ready hash, and `decrypt_with_hash_10` applies the PBKDF2 step.

Our code tried SHA-1 and MD4 for a plaintext password, and SHA-1 alone for `password_sha1`. Two gaps follow:

- A Windows 10 domain account did not open even with the right password.
- An investigator who holds only the NT hash, which credential dumps such as secretsdump commonly yield, had no way to give it.

The user asked to add both. ADR-0120's rule not to accept raw master keys or browser keys stays: an NT hash is a password-equivalent secret of the same kind as `password_sha1`.

## Decision

- **A third secret, `password_nt_hash`** (32 hexadecimal digits). A Windows user gives exactly one of `password`, `password_sha1` and `password_nt_hash`, and the file is validated as before.
- **Try every derivation the secret allows, in a fixed order, until a master key's HMAC verifies:**
  - `password`: SHA-1, then NT hash, then NT-hash PBKDF2.
  - `password_sha1`: SHA-1 only.
  - `password_nt_hash`: NT hash, then NT-hash PBKDF2.
  - Neither the secrets file nor the evidence says whether an account is local or domain, so the account type is not guessed.
- **Verification:** BRW-053 gains synthetic master keys of each kind. No domain-joined sample exists, so chapter 12 records that domain keys are checked on synthetic vectors only.

## Alternatives Considered

- **An `account_type` field in the secrets file.** The investigator may not know it, and a wrong value would silently fail. Trying each derivation costs a few HMACs per key.
- **Accept raw master keys instead.** That is the broader change ADR-0120 rejected. The user asked for the NT hash and the domain derivation only.
- **Detect the account type from the evidence** (the master key file's flags, or the SID's domain part). The master key file does not say which derivation sealed it. A domain SID does not tell which Windows version wrote the key.

## Consequences

- Domain users on Windows 10 and later can be opened from a plaintext password or an NT hash.
- A wrong secret costs up to three derivations per master key before `no_user_secret` is reported, as before.

## Revisit When

- A domain-joined image with a known password or NT hash becomes available for a real-data check.
- Microsoft changes the user key derivation again.

## References

- ADR-0120 (browser decryption secrets)
- dissect.target `plugins/os/windows/dpapi/master_key.py` (`decrypt_with_password`, `decrypt_with_hash`, `decrypt_with_hash_10`)
