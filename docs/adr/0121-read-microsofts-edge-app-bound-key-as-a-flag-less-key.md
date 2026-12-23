# ADR-0121: Read Microsoft Edge's App-Bound Key as a Flag-Less 32-Byte Key, and Ignore the Padding After a DPAPI Blob

- Status: Accepted
- Date: 2026-10-31
- Scope: `docs/design/10-normalized-schema.md` 10.11, `docs/design/12-open-issues.md`, `artifact_processor/core/windows_dpapi.py`, `artifact_processor/runners/browser/decrypt.py`

## Context

ADR-0120 reads the app-bound `v20` key of Chromium from `Local State`: base64-decode `os_crypt.app_bound_encrypted_key`, remove `APPB`, open the outer blob with a SYSTEM master key and the inner blob with the user's, then read the ElevationService envelope (a 32-bit validation length, the validation bytes, a 32-bit content length, the content). The first byte of the content is a flag, and flags 1, 2 and 3 select how the browser key is unwrapped. Google Chrome follows this.

BRW-054 ran the implementation on the Windows 10 x64 virtual machine image, which has Chrome and Edge for one user. Chrome opened as ADR-0120 describes up to flag 3, which needs a KSP key the image does not hold (chapter 12). Edge did not open at all: its outer blob failed to authenticate with the SYSTEM master key that the blob names.

Two facts about Edge's `Local State` explain this, both observed on that image and neither covered by ADR-0120:

- The outer DPAPI blob is followed by zero bytes. The decoded value is 1160 bytes after `APPB`, of which the blob is 578 bytes and 582 are zeros. Chrome's value has none. The signature is computed over the blob as the parser sees it, so the padding makes it mismatch. Removing the padding makes the blob authenticate.
- Once both DPAPI layers are open, Edge's envelope has a validation length of 32 and a content length of 32. The content is the 32-byte browser key itself, with no flag byte. Chrome's content for flag 3 is 93 bytes (the flag, then 32 + 12 + 32 + 16), and for flags 1 and 2 it is 61 bytes.

`dissect.target` (`plugins/apps/browser/chromium.py`) does the same two things: it strips zero bytes from the outer ciphertext, and it reads a content whose length is 32 as "Microsoft Edge just stores the 32 byte decryption key". It is the only source for the length rule that we found. Microsoft does not publish Edge's format, and Chromium's open source does not contain the Chrome-branded or Edge-branded part of the elevation service (ADR-0120).

The user approved extending ADR-0120 to Edge on 2026-10-31, and decided the rule for telling Edge's content from Chrome's.

## Decision

### Ignore what follows a DPAPI blob

`decrypt_blob` ends a DPAPI blob where its own signature ends and ignores any bytes after it, for every DPAPI blob it opens (the `v10` key, both app-bound layers, the KSP key file). The end is the position where the parser stops reading the blob's fields. It is not found by stripping zero bytes, because a signature is random and may itself end in a zero byte, and a plain strip would cut it and fail a good blob (one in 256). It is not found by searching for the signature's bytes either, because the same bytes may be repeated after the blob. A blob without trailing bytes is read exactly as before.

### Read a 32-byte content as Edge's key

When the content of the envelope is exactly 32 bytes, it is the browser key. Any other length is read by its flag, as in ADR-0120. A flagged content is at least 61 bytes, so the two cannot be confused, whatever the first byte of a 32-byte key is. If Edge later adds flags to its content, it is longer than 32 bytes and takes the flag path without a change here. The key is used for `v20` values exactly like the key of flags 1 to 3 (`v20`, a 12-byte nonce, the ciphertext, a 16-byte AES-256-GCM tag, and for a Cookies database of version 24 or newer the SHA-256 of `host_key` in front of the plaintext).

This is a heuristic from one source, `dissect.target`, without a specification of Edge. It is backed by real data: on the Windows 10 image, the 32-byte key opened all 25 `v20` cookies of Edge with the authentication tag, and the first 32 bytes of every plaintext were the SHA-256 of the cookie's `host_key`, and the rest was UTF-8. This also confirms the `host_key` check of ADR-0120 on real data.

No new capability, `record_kind` or column is added. Edge's plaintext goes into the existing `decrypted_value`, `decrypted_password` and `decrypted_card_number` columns, with the same warnings and reasons.

## Alternatives Considered

### Tell Edge from Chrome by the browser

`Local State` names the browser indirectly (`app_bound_fixed_data2` for Edge and `app_bound_fixed_data` for Chrome, a description string `Microsoft Edge` in the outer blob) and the browser root's path does too. Choosing the format by these would add a second basis for the same decision and tie it to names a browser may change, while the length already separates the formats exactly. A future Edge that used a flag would also be sent to the wrong path. Rejected.

### Strip all zero bytes from the ends of the blob

This is simpler and is what `dissect.target` does. It fails a good blob whose signature ends in a zero byte, which is rare but real, and the failure would look like a wrong password. Taking the end from where the parser stops has no such case. Rejected.

### A separate capability or `record_kind` for Edge

Edge's values are the same Cookies, logins and cards as Chrome's, in the same tables. Only the key differs, and the key never leaves memory. A separate capability would split what an investigator queries as one. Rejected.

## Consequences

- Edge's `v20` values need the SYSTEM and the user DPAPI material and no KSP key, as Chrome's flag 1 and 2 do. This does not change Chrome's flag 3, which still needs the KSP key (ADR-0120), nor Chrome's `v10`, which needs only the user's DPAPI material.
- A DPAPI blob that has bytes after its signature is read as the blob; those bytes are not part of anything the reader checks.
- The 32-byte rule rests on one source and a real-data result of 25 cookies of one Edge version. An Edge that stores something else in 32 bytes would give a key that does not authenticate, and the values would stay as ciphertext with `W_BROWSER_DECRYPTION_FAILED`, never as a wrong plaintext.
- Edge's logins and cards, and its session files, use the same key. They were not present on the Windows 10 image, so only its Cookies were confirmed on real data.

## Revisit When

- Edge changes the content of its envelope, or an Edge image does not authenticate with the 32-byte key.
- Microsoft documents the format, or a second independent source disagrees with the length rule.
- An image with Edge logins, cards or session files shows that the key does not open them.

## References

- [ADR-0120](0120-decrypt-browser-secrets-from-ephemeral-run-inputs.md): the app-bound layers, the envelope and the flags this extends
- `dissect.target` 3.25.1, `plugins/apps/browser/chromium.py`: strips zero bytes from the outer ciphertext and reads a 32-byte content as Edge's key
- BRW-054: the Windows 10 x64 Malware Analysis image, 25 Edge `v20` cookies of Cookies version 24
