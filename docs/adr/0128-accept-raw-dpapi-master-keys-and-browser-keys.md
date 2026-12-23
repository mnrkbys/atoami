# ADR-0128: Accept Raw DPAPI Master Keys and Browser Keys in the Secrets File

- Status: Accepted
- Date: 2026-11-01
- Scope: `docs/design/07-job-scheduler.md`「ブラウザ復号素材の構築」, `docs/design/10-normalized-schema.md` 10.11「Firefoxのログイン」, `docs/design/11-entrypoints.md`「ブラウザ復号の秘密ファイル」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` (BRW-053)

## Context

ADR-0120 let the secrets file hold a Windows user's password (or its hash, ADR-0127) and a Firefox profile's primary password, and derived every key from them and from the key material in the acquired image. It ended its description of the file with one sentence: raw DPAPI master keys and browser AES keys are not accepted. It gave no reason, and no alternative in its list covers the decision. The password-only design followed from what the investigator was assumed to hold, a password, and from keeping the file small and easy to validate.

That assumption does not hold in many cases. A memory image is often acquired together with the disk image, and external tools can take keys out of it. For example, LSASS keeps the DPAPI master keys of the users who are logged on, and a browser process holds its own decrypted keys. Such a key opens the values with no password, and it also opens them for an account whose password is unknown or whose master key file is missing from the image.

The user decided to accept:

- the DPAPI master keys of users and of SYSTEM;
- the browser keys themselves: Chromium's `v10` key, Chromium's app-bound (`v20`) key, and Firefox's key.

The rule of ADR-0120 that nothing secret or derived is kept in the case stays.

## Decision

- **The secrets file gains fields**, all in the file outside the case and all optional:
  - `windows_users.<name>.dpapi_master_keys`: a map from the master key's GUID to the key.
  - `windows_system.dpapi_master_keys`: the same for the SYSTEM store, once per host.
  - `chromium_browsers.<root>`: `v10_key` and `v20_key`, 32 bytes each (64 hexadecimal digits). `<root>` is the path of the browser root below `browser_dir`, as a Firefox profile is named.
  - `firefox_profiles.<path>`: `nss_key` as an alternative to `primary_password`, 24 or 32 bytes.
- **A master key is given as the 64-byte key (128 hexadecimal digits) or as its SHA-1 (40 digits).** A DPAPI blob is opened with the SHA-1 of the master key (dissect hashes a longer key itself), and the SHA-1 is what some tools list beside the key. A GUID is accepted with or without braces and in any case, and is kept in lowercase without braces. The same GUID twice is invalid.
- **A user may give a password secret and master keys together.** At most one of `password`, `password_sha1` and `password_nt_hash`, and at least one thing in all: such a secret or non-empty `dpapi_master_keys`. A user known only by master keys is valid. A Firefox profile has exactly one of `primary_password` and `nss_key`.
- **A given key is trusted only as far as it can be checked, and never over a verified one.**
  - A master key derived from a password and a master key file is checked by the file's HMAC. When both give the same GUID, the derived one is used.
  - A given master key is checked when a DPAPI blob is opened with it (the blob's signature). A given Chromium browser key is checked by the AES-GCM tag of each value. A wrong key therefore shows as the existing `authentication` failure or as no key from `Local State`, never as a value.
  - **Firefox's `nss_key` cannot be checked that way.** NSS values (3DES or AES in CBC mode) have no MAC, and a wrong key still gives valid padding for about 1 value in 256 (`pk11sdr.c` says so itself). The `key4.db` check that covers `primary_password` is not available, because it is made with the password-derived key. The key is therefore used only if every non-empty value of the profile's `logins.json` in the ASN.1 CBC layout passes the padding and UTF-8 checks (a value in the unauthenticated AES-GCM layout is never opened, so it neither counts nor changes the check); if one fails, no value of the profile is decrypted and the reason is `authentication`. **A row decrypted with a given `nss_key` is marked.** `firefox_logins` gains `decrypted_with_unverified_key`: 1 for a row opened with a given `nss_key`, 0 for one opened with the key `key4.db`'s `password-check` verified, null for a row with no decrypted value. The user decided that a given Firefox key is accepted on that condition, so that the investigator can tell the two apart. The check is a heuristic, not an authentication: a wrong key passes about 1 value in 256, and the chance falls with more values only if their ciphertexts are distinct and judged independently (copies of one ciphertext are one judgement). A profile with few or repeated values is checked weakly, and the design gives no bound.
- **The browser key a root has is used; the other is derived as before.** `v10_key` replaces the derivation of the `v10` key, `v20_key` that of the `v20` key. A root with a given `v20_key` needs neither SYSTEM keys nor the Local Service key files.
- **`windows_dpapi_dir` is needed only for what is derived from it.** Given master keys and browser keys work with no such artifact. Chrome's flag 3 still needs the CNG key files unless `v20_key` is given. The reasons of the existing warnings are unchanged: no new warning code or reason is added.
- **Lifetime and storage are unchanged**: the file is read per run, keys stay in memory, and none is written to the case, a status, a log, an exception or a warning.

## Alternatives Considered

- **A second option, `--keys`, with its own file.** The two files would share the validation rules, the "outside the case" rule and the per-host layout. It would make a run take two paths and let a key and its owner's password drift apart. One file keeps a user's password, master keys and browser keys together.
- **Master keys only, no browser keys.** A browser process or a browser's Local State is not always where a master key is. A `v20` key in particular otherwise needs the SYSTEM keys, the user keys and, for flag 3, the key files. The user asked for the browser keys.
- **Accept the Local State blob's plaintext only** (the 32-byte AES key) **and nothing for the app-bound key.** The app-bound path is the one that most needs outside help, as flag 3 depends on key files that some images do not hold.
- **Check a given master key against the master key file** when the file is present. The file holds the key encrypted under a password-derived key, so a candidate master key cannot be compared with it without that password. The blob signature is the check that exists.
- **Let a given key win over a derived one.** A wrong given key would then hide a master key the image and the password can verify.
- **Accept only the 64-byte form.** A tool that lists only the SHA-1 would then be unusable, because the SHA-1 cannot be turned back into the key. Accepting both costs one length check.
- **Trust `nss_key` per value on the padding alone.** About 1 in 256 values of a wrong key would be returned as text, and nothing in the output would tell it from a real one.
- **Drop `nss_key`.** The user asked for the Firefox key, and decided to accept it with the all-values check and the mark on the rows.
- **Mark only in `details`.** A column can be filtered and aggregated by the MCP tools, `details` cannot.
- **Accept a Local Service CNG (KSP) key.** No tool the user named produces it, and `v20_key` covers its use.

## Consequences

- A master key opens everything that user's DPAPI protects, not only the browser's values. The secrets file now holds a more powerful secret than a password used for this, and the investigator handles it like a password: outside the case, removed after the run.
- Cases with a memory image can decrypt values whose password is unknown, and whose master key files are not in the image.
- A key of the wrong user or the wrong machine is not told from a corrupted one: both are `authentication` or no key.
- The rows of `firefox_logins` carry a column that tells values opened by a verified key from values opened by a given one.
- A wrong `nss_key` may be accepted for a profile with few distinct values, or with many repeats of the same ciphertext, and its values are then wrong text. The investigator who gives an `nss_key` takes that residual risk; a `primary_password` does not carry it.
- ADR-0120's wording that raw keys are not accepted no longer holds. Its Status stays, as the rest of it stands; this ADR changes that one point.

## Revisit When

- A way of taking keys from a memory image is chosen for this project (a separate study).
- A key kind other than these is needed (the Local Service CNG key, the DPAPI backup key of a domain).

## References

- [ADR-0120](0120-decrypt-browser-secrets-from-ephemeral-run-inputs.md): the secrets file and the derivations. This ADR reverses its sentence that raw DPAPI master keys and browser AES keys are not accepted.
- [ADR-0127](0127-accept-an-nt-hash-and-derive-domain-account-master-keys.md): the user's secret kinds.
- dissect.target `plugins/os/windows/dpapi/crypto.py` (`crypt_session_key_type1`: a master key longer than 20 bytes is hashed with SHA-1 first)
