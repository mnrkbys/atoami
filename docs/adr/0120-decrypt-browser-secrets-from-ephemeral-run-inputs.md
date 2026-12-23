# ADR-0120: Decrypt Browser Secrets from Ephemeral Run Inputs

- Status: Accepted
- Date: 2026-10-30
- Scope: `docs/design/03-data-model.md`, `docs/design/07-job-scheduler.md`, `docs/design/08-runner-contract.md`, `docs/design/09-result-store.md`, `docs/design/10-normalized-schema.md` 10.11, `docs/design/11-entrypoints.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/design/15-disk-image-extraction.md`, `docs/mcp/03-error-model.md`, `docs/mcp/07-tool-catalog.md`, `artifact_processor/core/`, `artifact_processor/runners/browser/`

## Context

The browser capabilities keep Chromium's `encrypted_value` and `password_value`, and Firefox's `encryptedUsername` and `encryptedPassword`, exactly as stored. They also leave Chromium's encrypted session files at version 5 unread. This preserves evidence, but it withholds cookie values, saved passwords and the navigation commands that current Chromium is moving into `Sessions_Encrypted`.

Those values cannot be recovered from a `browser_dir` alone. Chromium `v10` needs the user's Windows DPAPI master key. App-bound `v20` needs the SYSTEM and user DPAPI stores; the current Chrome flag 3 also needs the Local Service CNG KSP key file. Firefox needs `key4.db` from the browser profile and, when configured, the primary password. A user's Windows or Firefox password is investigator-supplied secret material and does not belong in `case.yaml`, `_host_values.json`, operation logs, command output or warnings.

The user decided that passwords come from a file outside the case, supplied to each run; derived keys exist only in memory; decrypted values are written beside, and never replace, the encrypted values. The required scope is Chromium `v10`, every observed `v20` ElevationService content flag (1, 2 and the current Chrome flag 3), Firefox `key4.db` with `logins.json`, Chromium session files at version 5, and Chromium's local `credit_cards` table.

## Decision

### Keep key material separate from the browser artifact

Add the support-only artifact type `windows_dpapi_dir`. It is one logical key-material set per acquired Windows volume or snapshot and preserves these paths (the three CNG roots cover the locations used by Local Service and machine-scoped KSP keys across Windows and Chrome versions):

- `Windows/System32/config/SYSTEM` and `SECURITY`, with their transaction logs
- `Windows/System32/Microsoft/Protect/S-1-5-18/`
- `Users/<user>/AppData/Roaming/Microsoft/Protect/<SID>/`
- `Windows/ServiceProfiles/LocalService/AppData/Roaming/Microsoft/Crypto/Keys/`
- `ProgramData/Microsoft/Crypto/Keys/` and `ProgramData/Microsoft/Crypto/SystemKeys/`

The artifact creates no Runner task. Before browser tasks are skipped or submitted, the Scheduler verifies this artifact like every other input and derives the DPAPI material needed by the selected host in memory. A derived browser artifact first uses the `windows_dpapi_dir` with the same source disk image and partition; a manually registered browser artifact uses the only set on that host. More than one unmatched set is ambiguous and no key is guessed. An artifact-scoped browser run may read that matching support artifact, as an artifact-scoped run already reads the host's registry artifacts to build host values. The extracted `user_map` and the preserved user path associate a secrets-file username with a Protect directory and SID.

The Windows extraction target sets `preserve_paths: true`. This optional target property defaults to false, so existing profiles keep their flattened layouts. For this target, ordinary paths, optional paths and per-user paths retain the volume-relative tree and accept recursive `**`; this is required because Protect and CNG stores contain same-named files in nested directories and flattening would both lose identity and collide.

The derived master keys, browser AES keys, KSP key and passwords are not written to `_host_values.json`, `_meta.json`, `status.json`, normalized stores, operation logs or warnings. Worker IPC carries only the material required by a selected browser task and does not serialize it into a file. Every run derives it again.

### Supply passwords only for this run

`run` and `reanalyze` accept `--secrets <path>`; MCP `start_analysis` accepts `secrets_path` and forwards it as that CLI option. The strict versioned JSON file must resolve outside the case directory; a path inside the case, including through a link, is invalid. It selects values by `host_id`, then by the extracted Windows username or Firefox browser profile. Its contents are never copied into the case. A Windows user has exactly one of `password` or `password_sha1`; the latter is exactly 40 hexadecimal digits of SHA-1 over the UTF-16LE password. A Firefox profile has `primary_password`. Raw DPAPI master keys and browser AES keys are not accepted.

When `--secrets` is present, browser tasks that can decrypt values run even if their prior completion is otherwise current. This avoids persisting a password-derived digest that would support offline guessing. Other tasks keep the ordinary differential decision. Repeating a run with a secrets file therefore repeats the affected browser tasks. A forced run without the file can replace previously decrypted columns with null values.

An absent secrets option is not an error and does not attempt decryption, including Firefox's empty primary password; output and warnings stay as before this decision. An unreadable or invalid secrets file stops the run before any task starts. A wrong or missing per-user password is a partial-result condition: the ciphertext remains, the decrypted column is null, and other profiles and values continue.

### Derive Chromium keys offline

For `v10`, base64-decode `Local State`'s `os_crypt.encrypted_key`, require and remove `DPAPI`, decrypt the DPAPI blob with the user's master key, and use the resulting 32-byte AES key. A `v10` value is `v10` + a 12-byte nonce + ciphertext + a 16-byte AES-256-GCM tag.

For `v20`, base64-decode `os_crypt.app_bound_encrypted_key`, require and remove `APPB`, decrypt the outer blob with a SYSTEM master key and the inner blob with the user's master key, then read the ElevationService envelope as a little-endian length, validation bytes, a second little-endian length and content. The first content byte selects:

Open Chromium contains the two DPAPI layers and envelope but Chrome-branded `PreProcessData` / `PostProcessData` is proprietary. The flag layouts and constants therefore come from reverse engineering of `elevation_service.exe`, not from an open Chromium definition. They are fixed by synthetic authenticated vectors and checked against the acquired-image acceptance test; an authentication failure never falls back to another plaintext interpretation. The one bounded exception is the tag position of flags 1 and 2: the two public sources disagree (the Abston PoC puts the tag before the ciphertext, dissect.target after it), the layouts are the same length, so the implementation tries both and keeps the one that authenticates. Flag 3, where the sources agree, has no such alternative.

| Flag | Content after the flag | Final unwrap |
| --- | --- | --- |
| 1 | nonce (12), then ciphertext (32) and tag (16) in either order | AES-256-GCM with the flag-1 ElevationService constant |
| 2 | nonce (12), then ciphertext (32) and tag (16) in either order | ChaCha20-Poly1305 with the flag-2 ElevationService constant |
| 3 | encrypted key (32), nonce (12), ciphertext (32), tag (16) | decrypt the encrypted key with the KSP key using AES-CBC and a zero IV, XOR the ElevationService constant, then AES-256-GCM |

For flag 3, scan the Local Service CNG key files in stable name order. Their embedded DPAPI blob is decrypted with the SYSTEM master key and entropy `xT5rZW5qVVbrvpuA\0`; a `KDBM` `BCRYPT_KEY_DATA_BLOB` supplies the KSP key. GCM authentication identifies the matching key file. No code runs from the acquired Windows system, and the analysis host's DPAPI, registry and Chrome installation are never consulted.

Use the DPAPI master-key/blob parsers and the AES, ChaCha20-Poly1305, ASN.1 and NSS-compatible primitives already installed through `dissect.target[full]`; do not add an external executable or call a live browser plugin. The project owns input selection, flag-3 post-processing, warning policy and normalized output.

The recovered `v20` browser key decrypts `v20` + nonce (12) + ciphertext + tag (16) with AES-256-GCM. For a Cookies database whose schema version binds plaintext to the host, require the first 32 plaintext bytes to equal SHA-256 of that row's `host_key`, then remove them. A mismatch is a decryption failure, not a value.

### Decrypt Firefox and encrypted sessions

For each Firefox profile selected by the secrets file, use its own `key4.db`. The supplied primary password may be empty. Validate `password-check`, unwrap the NSS private key, and decrypt each `logins.json` username and password through its ASN.1 algorithm and authenticated padding. The normalized row keeps both base64 ciphertexts and adds the two decrypted text columns.

An SNSS version-5 file keeps the clear header `SNSS` and version 5. Each command is a little-endian 32-bit encrypted length followed by one OSCrypt value. Decrypt that value with the profile's `v10` or `v20` key; the first plaintext byte is the command ID and the remainder is the same payload the existing version-3 reader handles. A command that cannot authenticate is skipped by its length and does not prevent later commands from being read. The normalized command and navigation schemas do not gain a duplicate plaintext column because their existing rows are already the decoded plaintext form.

### Preserve ciphertext and make failures explicit

Successful plaintext is decoded as UTF-8 and written only to the new decrypted column beside its ciphertext. Authentication, host-binding, padding and text decoding must all succeed. Partial plaintext from a failed operation is never written. Warnings contain the host, browser/profile, source file and bounded reason category, never a password, key, plaintext, ciphertext or secrets-file contents.

## Alternatives Considered

### Store DPAPI master keys in `_host_values.json`

This would let the existing host-value digest drive differential execution, but it would persist password-derived secrets as plaintext JSON. The user rejected persistence. A run with secrets deliberately redoes the affected tasks instead.

### Put passwords in `case.yaml` or environment variables

`case.yaml` is durable case evidence and is routinely copied. Environment variables leak into process inspection and make a background run depend on its launcher's environment. A file outside the case has an explicit lifetime and can be protected and removed by the investigator.

### Call Windows DPAPI or a live ElevationService

That would tie the result to the analysis host and could execute acquired binaries or require the original machine. Offline parsing from acquired hives, Protect trees and KSP files is reproducible on Windows and Linux and follows the user's instruction not to use the host Windows installation.

### Extend `{dir}` to several path elements

`{dir}` deliberately captures one directory and is forbidden in per-user paths. Allowing several occurrences would add special matching rules and would still reconstruct only the listed depths rather than the acquired volume-relative tree. `preserve_paths` and recursive globbing state the needed behavior directly and leave every existing target unchanged.

### Replace encrypted columns with plaintext

This would discard the source value and make authentication or decoder regressions hard to audit. Keeping both makes provenance and re-analysis explicit.

## Consequences

- Passwords and keys have no durable case representation; restarting a run requires the secrets file again.
- A run with secrets repeats decrypting browser tasks because no persisted fingerprint can safely prove that the same secret input was used.
- `windows_dpapi_dir` becomes a verified supporting input and an extraction target, but not a queryable capability.
- Extraction profiles gain opt-in `preserve_paths`; the default and all existing profile outputs stay unchanged.
- Current Chrome flag 3 requires the KSP files in addition to SYSTEM, SECURITY and Protect.
- A Lenovo image whose passwords are unknown still produces every ciphertext row and warnings explaining which plaintext is unavailable.

## Revisit When

- Chromium adds another app-bound content flag or changes the KSP envelope.
- Firefox replaces `key4.db` or the NSS password wrapping.
- Domain DPAPI backup keys or credentials from CREDHIST become required.
- A secure external secret provider should replace the local secrets file.

## References

- Chromium `chrome/elevation_service/elevator.cc` and `elevator.h`
- Chromium `components/sessions/core/command_storage_backend.cc` and `session_command.cc`
- Chromium `components/os_crypt/async/common/encryptor.h`
- Chrome-branded ElevationService flag 1/2/3 reverse-engineering, checked 2026-10-30 against the acquired-image acceptance plan
- Alfred Abston, "Chrome ABE (v20) Offline Password Decryption" (2026-06-12) and its PoC `github.com/aabston/chrome-decrypt-offline`: the flag 1/2/3 constants and their use, cross-checked against two other public analyses; its flag 1/2 content layout is tag-first
- dissect.target `plugins/apps/browser/chromium.py` (`GoogleChromeCipher`): the same flag 1/2 keys, with the tag after the ciphertext
- Firefox `toolkit/components/passwordmgr` and NSS `key4.db`
- dissect.target 3.25.1 DPAPI and Firefox browser readers
- [ADR-0121](0121-read-microsofts-edge-app-bound-key-as-a-flag-less-key.md): Microsoft Edge's app-bound key, which is a 32-byte content with no flag, and the padding after a DPAPI blob

