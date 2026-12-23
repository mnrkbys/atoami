# ADR-0159: Store the Older Layouts of `Top Sites` and Firefox's Permissions, Downloads and Logins as Capabilities of Their Own

- Status: Accepted
- Date: 2026-11-12
- Scope: `docs/design/10-normalized-schema.md` 10.11, `docs/design/05`・`12`・`14`, `docs/mcp/02-query-contract.md`

## Context

`docs/design/12-open-issues.md` listed four tables of older browser versions that nothing read: the version 3 and earlier `Top Sites` table `thumbnails` (Chrome 72 and earlier; `chromium_top_sites` reads only `top_sites`, ADR-0104), the `disabledHosts` array of `logins.json` (Firefox 50 and earlier), the `moz_hosts` table of `permissions.sqlite` (before version 7), and Firefox 25 and earlier's `downloads.sqlite`. The user chose to read them. While looking at these, a fifth file came up that was not on the list: `signons.sqlite`, where Firefox 3.5 to 31 kept saved logins, the sites never to save passwords for, and deleted logins. The user chose to read it too.

We have no case data of these versions. We looked for public samples instead and found:

- `Top Sites` version 3 with 7 rows, 3 of them with a JPEG thumbnail, in our Magnet CTF 2018 extraction.
- `permissions.sqlite` with rows in `moz_hosts`: version 3 (41 rows, a Firefox 33 profile published as a forensics challenge) and version 1 (2 rows each, Firefox 3.6 profiles in several repositories). The profiles of version 9 we have hold an empty `moz_hosts`.
- `logins.json` with two `disabledHosts` and `signons.sqlite` version 5 with one `moz_disabledHosts` row and no logins, from a portable Firefox 47 profile committed to a public repository.
- `downloads.sqlite` version 8 with one row, from plaso's test data.

The Chromium and Firefox sources give the layouts of every version (`components/history/core/browser/top_sites_database.cc` at 70 and 77; `extensions/cookie/nsPermissionManager.cpp` at 41 and 47 and `extensions/permissions/PermissionManager.cpp` today; `toolkit/components/downloads/nsDownloadManager.cpp` at 25; `toolkit/components/passwordmgr/storage-mozStorage.js` at 31; `LoginStore.jsm` at 50). Among them:

- `Top Sites` moved to version 4 in Chrome 73, not Chrome 78 as chapter 12 said. The upgrade copies `url`, `url_rank`, `title` and `redirects` to `top_sites`, drops `thumbnails` and the pinned rows (`url_rank` -1), so the thumbnails and their two times exist only in older files. Both times are WebKit microseconds.
- `moz_hosts` keeps the rows only in version 4 and earlier (Firefox 41 and earlier) and, as a copy made at the upgrade, in versions 7 and 8 (marked by `moz_hosts_is_backup`). Version 9 deletes the rows, and Firefox creates an empty `moz_hosts` in every new file. Versions 5 and 6 existed only in development builds of Firefox 42.
- Each version of `downloads.sqlite` and `signons.sqlite` added columns. Their times are PRTime microseconds (`downloads.sqlite`) and JavaScript milliseconds (`signons.sqlite`).
- The values in `signons.sqlite` are encrypted with the key of `key3.db`, which our decryption does not cover (chapter 12).

## Decision

- **Seven capabilities, each one catalog item or one JSON key; none is merged into an existing capability** (user decision). `chromium_top_sites_thumbnails` (`thumbnails`), `firefox_host_permissions` (`moz_hosts`), `firefox_legacy_downloads` (`moz_downloads`), `firefox_disabled_hosts` (`logins.json` `disabledHosts`), `firefox_signons` (`moz_logins`), `firefox_signons_disabled_hosts` (`moz_disabledHosts`) and `firefox_signons_deleted_logins` (`moz_deleted_logins`).
- **Columns keep the tables' own names and values**, as written. Columns that an older version lacks are null, through the catalog's existing rule. `firefox_signons` uses the column names of `firefox_logins` and stores the ciphertext without the `decrypted_*` columns.
- **Times follow pattern B where a row has more than one**: `last_updated` and `last_forced` (`webkit_us`), `expire_time` and `modification_time` (`unix_ms`), `start_time` and `end_time` (`unix_us`), and the three `firefox_signons` times (`unix_ms`). `time_deleted` is the one time of `firefox_signons_deleted_logins` (pattern A). The two lists of sites have no time.
- **`table_versions` keeps the absence of a table quiet where a version explains it**: `top_sites` `{since: 4}` (so version 3 files no longer warn `W_BROWSER_TABLE_ABSENT` for `chromium_top_sites`), `thumbnails` `{before: 4}`, `moz_deleted_logins` `{since: 5}`, and, for the existing capabilities that older profiles now reach, `moz_perms` `{since: 7}` and `moz_origin_interactions` `{since: 13}` (user decision), which the public samples showed warning on every Firefox 3.6 to 47 profile. `moz_hosts`, `moz_downloads`, `moz_logins` and `moz_disabledHosts` exist in every version of their file, so their absence warns.
- **The verification is synthetic files built from the sources for CI (BRW-075), and the public samples outside the repository (BRW-076).** The samples are not committed.

## Alternatives Considered

- **Merging into the existing capabilities, as ADR-0144 did for the older address tables.** `thumbnails` has two times and `top_sites` none, so `chromium_top_sites` would change from pattern A to pattern B for every current file. `moz_hosts` keys by host and `moz_perms` by origin. `moz_downloads` and the `moz_annos` downloads share no columns. Rejected by the user. ADR-0144 merged tables of the same shape; these are not.
- **Reading `signons.sqlite` into `firefox_logins`.** The columns match `logins.json`, but `firefox_logins` is a JSON capability whose decryption checks a given NSS key against every value of the profile's `logins.json` (ADR-0128). Mixing a SQLite file into it would change that check, and the values could not be decrypted anyway without `key3.db`. A separate catalog item needs no new code path.
- **One capability for both lists of sites (`disabledHosts` and `moz_disabledHosts`).** A catalog item has one format, and the two are JSON and SQLite. The rows mean the same; the analyst can query both.
- **Decrypting `firefox_signons` with a given `nss_key`.** The value format is the same, but a profile old enough to have `signons.sqlite` has `key3.db`, not `key4.db`, so the primary password route does not apply, and we have no sample with logins to check against. Left to chapter 12.

## Consequences

- The `BrowserRunner` and `BrowserChildTableRunner` versions go up, so existing cases add the new capabilities on the next `run`.
- A version 3 `Top Sites` no longer gives `W_BROWSER_TABLE_ABSENT`; its rows appear in `chromium_top_sites_thumbnails`.
- The `moz_hosts` rows of a version 7 or 8 file duplicate what was migrated into `moz_perms` at the upgrade; chapter 10 says so.
- `moz_logins` and `moz_deleted_logins` rows are checked only with synthetic files, and the `last_updated` of a `thumbnails` row without a thumbnail has a value whose meaning the source does not state.

## Revisit When

- A sample with rows in `moz_logins` or `moz_deleted_logins`, or a version 4, 7 or 8 `moz_hosts` with rows, turns up.
- An investigation needs the logins of `signons.sqlite` decrypted (`key3.db`).

## References

- ADR-0104 (`chromium_top_sites`), ADR-0122 (`firefox_permissions`), ADR-0144 (merging tables of the same shape, `table_versions`), ADR-0128 (the NSS key check), ADR-0082 (pattern B)
- Chromium `components/history/core/browser/top_sites_database.cc` (70.0.3538.110, 72.0.3626.121, 73.0.3683.103, 77.0.3865.120)
- Firefox `extensions/cookie/nsPermissionManager.cpp` (FIREFOX_41_0_RELEASE, FIREFOX_47_0_RELEASE), `extensions/permissions/PermissionManager.cpp` (mozilla-central), `toolkit/components/downloads/nsDownloadManager.cpp` (FIREFOX_25_0_RELEASE), `toolkit/components/passwordmgr/storage-mozStorage.js` (FIREFOX_31_0_RELEASE), `toolkit/components/passwordmgr/LoginStore.jsm` (FIREFOX_50_0_RELEASE)
- Samples: plaso `test_data/firefox/downloads.sqlite` (Apache-2.0); public GitHub repositories with committed Firefox profiles (Evarisk/digirisk-windows, PIVOT-Project/DigitalForensicsChallenge, archbang/ArchBang and others)
