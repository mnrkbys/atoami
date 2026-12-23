# ADR-0147: Read the Encrypted and Account Bookmark Files as More Files of `chromium_bookmarks`

- Status: Accepted
- Date: 2026-11-05
- Scope: `docs/design/10-normalized-schema.md` 10.11, `docs/design/08`・`12`・`14`

## Context

ADR-0122 left `EncryptedBookmarks2` unread because Chrome also wrote the plaintext `Bookmarks`, and named "Chromium stops writing the plaintext `Bookmarks`" as its Revisit When. Looking into it again (`components/bookmarks/browser/bookmark_storage.cc`, `components/bookmarks/common/bookmark_constants.cc`, `bookmark_features.cc`, `model_loader.cc`):

- Chromium writes up to four bookmark files: `Bookmarks` and `AccountBookmarks` (the bookmarks of the signed-in account, kept apart since account storage arrived) in plaintext, and `EncryptedBookmarks2` and `EncryptedAccountBookmarks2`. The encrypted files appeared with the `kEncryptBookmarks` feature in Chrome 147 as `EncryptedBookmarks`; after a rollback in Chrome 152 they were renamed with the `2` "to prevent reuse of stale data", and the old names are deleted at load. The feature is enabled by default from Chrome 155.
- An encrypted file is the same pretty-printed JSON as its plaintext twin, passed as one string to `os_crypt_async`'s `Encryptor::EncryptString`: the provider's prefix (`v10` or `v20` on Windows) and the ciphertext, with no other header. The values are encrypted with the same keys as cookies.
- In the default stage both files are written from the same JSON, the encrypted one in a separate task. In the last stage only the encrypted file is written, and the plaintext `Bookmarks` and `Bookmarks.bak` are deleted after a successful encrypted load. On the first save after a start, `Bookmarks.bak` and `EncryptedBookmarks2.bak` are copied.
- We never read `AccountBookmarks`, so the bookmarks of a signed-in account were missing.

## Decision

- **`chromium_bookmarks` reads every bookmark file** (user decision): `Bookmarks`, `Bookmarks.bak`, `AccountBookmarks`, `EncryptedBookmarks2`, `EncryptedBookmarks2.bak`, `EncryptedAccountBookmarks2`, the older `EncryptedBookmarks`, `EncryptedBookmarks.bak` and `EncryptedAccountBookmarks`, and Edge's `Bookmarks.msbak` (plaintext JSON of the same shape, found in a real Edge 156 profile during the check; when Edge writes it is unknown). `source_file` tells the rows apart, as it already does for `Bookmarks.bak`.
- **An encrypted file is decrypted whole with the profile's `v10`/`v20` key** (the cookie rules of 10.11 and ADR-0120), and the plaintext is read by the same rules as `Bookmarks`. A file that cannot be decrypted gives no rows: without `--secrets`, `W_BROWSER_BOOKMARKS_ENCRYPTED`, as the version 5 session files do; with it, the existing `W_BROWSER_DECRYPTION_KEY_UNAVAILABLE`, `_FAILED` or `_UNSUPPORTED`. The decrypted JSON is not written anywhere else.

## Alternatives Considered

- **A separate capability for the encrypted files.** It would keep the plaintext and decrypted rows apart, but they are the same nodes in the same shape, and `source_file` already separates files of one capability. An investigator looking for a bookmark would have to ask two places, and in the encrypted-only stage the bookmarks would leave `chromium_bookmarks` entirely.
- **Read only the encrypted file when both exist**, since they hold the same JSON at write time. The two are written by separate tasks, can differ after a crash, and the plaintext twin needs no key. Reading both shows any difference.
- **Keep the encrypted files unread until Chromium stops writing the plaintext** (ADR-0122's condition). The last stage already deletes the plaintext, and Chrome 155 writes the encrypted files by default.

## Consequences

- With a key, a profile in the default stage yields each node twice (from `Bookmarks` and `EncryptedBookmarks2`), told apart by `source_file`.
- `chromium_bookmarks` joins the capabilities that take decryption material, so `run --secrets` and `reanalyze --secrets` rerun it even when it completed (chapter 7「差分実行」).
- Linux `v11` (Freedesktop) values stay out of scope, as for cookies (chapter 12).

## Revisit When

- Chromium changes the encrypted file's format or adds a header.
- Edge is found not to write these files, or to write them differently.

## References

- ADR-0122 (which left `EncryptedBookmarks2` unread), ADR-0120 (browser decryption), ADR-0094 (version 5 session files)
- Chromium `components/bookmarks/browser/bookmark_storage.cc`, `components/bookmarks/common/bookmark_constants.cc`, `components/bookmarks/common/bookmark_features.cc`, `components/bookmarks/browser/model_loader.cc`, `components/os_crypt/async/common/encryptor.cc`; commits `858a396d4a0` (Chrome 147), `bdd0c978fed` (the rename, Chrome 152), `d952672bfed` (enabled by default)
