# ADR-0122: Store the Omnibox Predictor, DIPS, Search Engines, Addresses, Firefox Permissions and Local Storage, and Find Opera and Linux Root Browsers

- Status: Accepted
- Date: 2026-11-01
- Scope: `docs/design/10-normalized-schema.md` 10.11, `docs/design/15-disk-image-extraction.md` 15.4, `docs/design/03`・`05`・`08`・`12`・`14`, `docs/mcp/02-query-contract.md`

## Context

Chapter 12「ブラウザのSQLite・JSONのうち格納しないもの」 listed the browser files the runners did not store. Some still can be read with `read_evidence_file`. Others are not found at all: an Opera profile's browser root is wrong, so its `Local State` and the keys in it are never read, and the Linux extraction profile never copies `/root`. The user chose to add all of them except the low-value items (`TransportSecurity`, which keeps only hashed host names; the rest of `Preferences`; the version 3 `Top Sites`; and the pre-Firefox 26 `downloads.sqlite`). Real files from Chrome 156, Edge 156 and Firefox 159 were collected from a volume shadow copy for the schema study. Opera is not installed on that host.

What the study and the sources showed:

- `Network Action Predictor` has no `meta` table. Each row pairs a typed prefix (`g`, `gi`, `git`) with a URL the omnibox suggested for it. The URL was suggested, not necessarily opened. The hit and miss counters record whether the page that was then opened was that URL (`autocomplete_action_predictor.cc`; the 2018 sample shows the prefixes).
- `DIPS` (Bounce Tracking Mitigations) changed its `bounces` columns across versions 1 to 11: `stateless` bounce times were renamed to `bounce` times in version 2, `user_interaction` to `user_activation` in version 9, and the site storage and stateful bounce times were dropped in version 10 (`btm_database_migrator.cc`). All of its times are WebKit microseconds.
- `Web Data` version 77 changed the `keywords` times from Unix seconds to WebKit microseconds (`MigrateToVersion77IncreaseTimePrecision` in `keyword_table.cc`).
- `Web Data` keeps addresses in three table layouts: `autofill_profiles` with side tables up to version 112, `local_addresses` and `contact_info` with token tables from version 113 to 133, and `addresses` with `address_type_tokens` from version 134. Our samples are version 158 and version 77 (with zero address rows). The address times are seconds.
- Firefox moved `logins.json`'s `disabledHosts` into the permission manager as `login-saving` in Bug 1058438, which landed in mozilla-central on 2016-08-09 (Firefox 51). Bug 1287137 removed the migration in Firefox 67. The current `logins.json` has no `disabledHosts`.
- Firefox's current Local Storage (LSNG) keeps one SQLite database per origin at `storage/default/<origin>/ls/data.sqlite`. Values may be Snappy-compressed. They are stored as UTF-8 when the string is valid UTF-16, and as raw UTF-16 code units otherwise (`LSValue.cpp`). On its first run, LSNG copies `webappsstore.sqlite` into `storage/ls-archive.sqlite`, and it deletes each origin's rows there once it migrates that origin. The host's `webappsstore.sqlite` had zero rows, while it had 98 LSNG databases.
- `permissions.sqlite` version 13 added `moz_origin_interactions`, which holds the last user activation per origin. Rows of origins without permissions are pruned daily. The version 13 migration seeded every origin in `moz_perms` with the migration time (`PermissionManager.cpp`).
- An Opera profile (`Opera Stable`, `Opera GX Stable`, `~/.config/opera`) holds both `Preferences` and `Local State`. Our rule took the nearest ancestor that holds `Local State` as the browser root, so Opera's root fell to `Opera Software`. There it has no `Local State`, so `chromium_profiles` reads nothing and decryption has no key.
- Chromium writes `Bookmarks.bak` as a copy of `Bookmarks` before the first save after a browser start (`bookmark_storage.cc`). Chrome and Edge now also write an encrypted `EncryptedBookmarks2`.

## Decision

- **One catalog item per table, as before.** Add `chromium_network_action_predictor`, `chromium_dips_bounces`, `chromium_dips_popups`, `chromium_keywords`, `chromium_addresses` with `chromium_address_tokens` (two capabilities joined by `guid`, as with favicons), `firefox_permissions`, `firefox_origin_interactions` and `firefox_webappsstore` (which reads both `webappsstore.sqlite` and `storage/ls-archive.sqlite`). Each catalog item declares the union of the columns of every version, as the catalog already does. Capabilities with two or more times use pattern B.
- **A column may declare the time format of older files.** `time_before: {version: N, time: <format>}` names the format for files whose `db_version` is below N. `chromium_keywords` declares Unix seconds below version 77. The format is still taken only from the catalog, never guessed from the value.
- **Addresses: only the version 134 layout.** Older files yield `W_BROWSER_TABLE_ABSENT`, and chapter 12 keeps the older layouts (user decision).
- **`firefox_local_storage` is a new format, `firefox_ls`.** It copies the database like every other SQLite file, reads `database` (origin, and the vacuum and analyze times in PRTime) and each `data` row, and decodes the value: Snappy when `compression_type` is 1, then UTF-8 for `conversion_type` 1 or UTF-16LE for 0. A value that cannot be expanded, or that has an unknown type, keeps its row with a null value, the stored bytes in `details.unparsed_value` and `W_BROWSER_LOCAL_STORAGE_VALUE_UNPARSED`. A value that expands but is not valid text follows the existing TEXT rule (`details.undecodable_columns`).
- **`firefox_session_files`: one row per sessionstore file** with `session.startTime`, `session.lastUpdate` and `recentCrashes`, kept off the tab rows.
- **`Bookmarks.bak` is a second file of `chromium_bookmarks`**, told apart by `source_file`. `EncryptedBookmarks2` stays unread (chapter 12).
- **`disabledHosts` is not read** (user decision). Firefox 51 and later keep it as the `login-saving` permission, which `firefox_permissions` stores. Chapter 12 records the version boundary.
- **Opera: the browser root may be the profile itself.** For Chromium, the root is the nearest of the profile directory and its ancestors that holds `Local State`. `profile` is then the directory's own name. The browser table gains `opera` (`AppData/Roaming/Opera Software/Opera Stable`, `.config/opera`) and `opera_gx` (`.../Opera GX Stable`), and the extraction profiles copy those trees.
- **Linux `/root`:** wherever `{username}` expands `/home/*`, `/root` is also expanded, as the home of user `root`. If `/home/root` also exists and both map to the same output path, the existing collision rule rejects the plan.
- **Capability tags:** time-bearing rows that record user or browsing activity are registered (DIPS, keywords, addresses, session files, permissions, origin interactions). Rows without a time axis are not registered, nor is LSNG, whose only times are database maintenance.

## Alternatives Considered

- **Read every address layout back to version 112.** This would add four or more capabilities for layouts we have no populated sample of. The user chose to keep the current layout only.
- **Let a catalog item name fallback tables** (one capability across `autofill_profiles`, `local_addresses` and `addresses`). The layouts differ in shape (flat columns against type tokens), so one capability would need per-version row building, which is what the catalog avoids.
- **Put the session start and last update on each tab row.** A file with N tabs would put 2N identical instants on the timeline, and a file without tabs would lose them.
- **Mark `keywords` files of version 76 and earlier unsupported.** That would drop the search engines of old profiles, when one declared boundary converts them correctly.
- **Read LSNG through the generic `sqlite` format.** The values are compressed and encoding-tagged bytes. Storing them as hexadecimal would leave every Local Storage value unreadable.
- **Find Opera by a special case in the browser table.** Changing the root rule ("the profile itself may be the root") is what makes `Local State` reachable for both `chromium_profiles` and decryption. A table entry alone would still put the root one level too high.
- **A separate `{home}` placeholder for Linux homes.** This would change the syntax of every existing Linux profile entry for one extra directory. Treating `/root` as part of the `/home/*` expansion keeps the profiles as they are.
- **Read `disabledHosts` from old `logins.json`.** Only Firefox 50 and earlier wrote it. Later profiles keep the same information as a permission.

## Consequences

- Eleven new capabilities. `BrowserRunner`'s and `BrowserChildTableRunner`'s `rules_version` rises, because `chromium_bookmarks` gains rows and profile names change for Opera.
- Opera's cache (`AppData/Local/Opera Software/Opera Stable`) is still not read: it has no `Preferences` and the extraction profile does not copy it (chapter 12).
- Opera is verified with synthetic data only (BRW-007). The real-data check (BRW-056) covers Chrome, Edge and Firefox.
- `firefox_origin_interactions` stores `origin` as written. Whether Firefox strips the container suffix depends on `permissions.isolateBy.*`, so per-container rows can sit beside the stripped origin.
- `firefox_origin_interactions` holds the version 13 migration time for many origins at once. The design says so, and that value must not be read as user activity.
- The `/root` expansion also applies to `per_user_paths`, which the Linux profile does not use today.

## Revisit When

- A populated `Web Data` from version 133 or earlier turns up in a case.
- Chromium stops writing the plaintext `Bookmarks` and keeps only `EncryptedBookmarks2`.
- DIPS changes its schema past version 11, or LSNG adds a conversion or compression type.
- An Opera install is available to check the profile layout against real files.

## References

- ADR-0093 (in-house browser SQLite and JSON), ADR-0096 (Chromium Local Storage), ADR-0103 (Firefox IndexedDB), ADR-0104 (shortcuts, top sites, favicons), ADR-0120 (browser decryption)
- Chromium `chrome/browser/predictors/autocomplete_action_predictor.cc`, `content/browser/btm/btm_database_migrator.cc`, `components/autofill/core/browser/webdata/addresses/address_autofill_table.cc`, `components/bookmarks/browser/bookmark_storage.cc`
- Firefox `dom/localstorage/ActorsParent.cpp`, `dom/localstorage/LSValue.cpp`, `extensions/permissions/PermissionManager.cpp`, `extensions/permissions/docs/unused-expiry.md`; Bug 1058438, Bug 1287137
