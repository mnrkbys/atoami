# ADR-0160: Read Internet Explorer's WebCache and `index.dat` In-House, in `browser_dir`

- Status: Accepted
- Date: 2026-11-12
- Scope: `docs/design/10-normalized-schema.md` 10.11, `docs/design/03`・`05`・`08`・`09`・`12`・`14`・`15`, `docs/mcp/02-query-contract.md`

## Context

`docs/design/12-open-issues.md` left Internet Explorer and legacy Edge out of scope (user decision, 2026-10-27; ADR-0093). The user has now asked to read them, for hosts from the time they were in use. Internet Explorer 4 to 9 indexes its history, cache and cookies in `index.dat` files (MSIE Cache File, MSIECF). IE 10 and 11 use `WebCacheV01.dat`, an ESE database. Legacy Edge (EdgeHTML) and the Windows apps that use WinINet write to the same database.

We have no case data from the IE years. The samples we found:

- plaso's test data (Apache-2.0): four `index.dat` files, all of version 5.2, and three `WebCacheV01.dat` files. Those are an IE 11 file with download entries, a legacy Edge file with `PartitionsEx`, `CookieEntryEx` and `HstsEntryEx` tables and download entries, and a 2023 file with download entries.
- Our two Windows 10 images: four `WebCache` directories with their transaction logs. The `Windows 10 x64 Malware Analysis.E01` database is dirty; the three of `Lenovo ThinkPad.E01` are clean.

What these show:

- Every `Container_<id>` table has the same 25 columns in all seven databases. `Containers` names each one's use (`History`, `MSHist01<from><to>`, `Content`, `Cookies`, `iedownload`, `DOMStore`, `iecompat`, legacy Edge's `MicrosoftEdge_*`, apps' containers keyed by their SID). Some containers listed in `Containers` have no table.
- In the `MSHist01…` containers of the Lenovo image, `ModifiedTime` is the host's local time: it is four hours from `AccessedTime` and `SyncTime` in the same row before the host's time zone was changed from US Eastern to US Central (Kernel-General event 22 in `System.evtx`, 2024-08-10, bias 240 to 300) and five hours after. libmsiecf's format document says the same of the secondary time (at record offset 8) of daily and weekly history `index.dat` files.
- An `iedownload` row's `ResponseHeaders` is a fixed binary head followed by NUL-terminated UTF-16LE strings. No public document describes it. In all eight sample rows, the last three strings are the temporary file, the source URL and the saved path. The two before them differ by browser: in IE 11 rows they are the referrer and the MIME type (the MIME type is fourth from the end), in legacy Edge rows the publisher and the referrer (the referrer is fourth from the end). An earlier reading that took the last four as referrer, temporary file, source URL and saved path was wrong for IE rows.
- `CookieEntryEx` names and values are NUL-terminated byte strings. Each `HstsEntryEx` table starts with a `:version` row whose times are the largest int64.
- Our ESE log replay (ADR-0074) finds the WebCache logs by their signature, but stops on the dirty Windows 10 database. Its log holds one `EmptyTree` record, a type replay does not apply.
- The FAT date-times of `index.dat` records come with no stated time zone.

## Decision

- **IE is an engine (`ie`) of `browser_dir`, not a new artifact type** (user decision). Its files are found relative to each user directory (the first level of the artifact), since IE has no profiles. `profile` is null. `browser` is `internet_explorer` for `index.dat` rows and null for WebCache rows, because the database is shared by IE, legacy Edge and apps. The extraction profile adds the four directories `WebCache`, `History`, `Temporary Internet Files` and `Cookies` to `browser_dir`'s `per_user_trees`. Windows XP's `Documents and Settings` homes are not extracted (user decision); collected XP directories can be registered as `browser_dir`.
- **Capabilities follow the table shapes** (user decision): `ie_webcache_entries` holds every row of every `Container_<id>`, with the container's name, directory and partition. `ie_webcache_cookies` holds `CookieEntryEx_<n>`, `ie_webcache_hsts` holds `HstsEntryEx_<n>`, and `ie_index_dat` holds the `URL `, `REDR` and `LEAK` records of `index.dat`. Rows are not sorted into history, cache and downloads by container name. All four are pattern B.
- **A dirty WebCache is replayed with the existing in-house replay and its shared `_ese/` result** (ADR-0074, ADR-0080). When replay cannot apply the logs, the database is read as it is with `W_ESE_DATABASE_DIRTY`. `EmptyTree` is not added now (user decision). It is recorded in chapter 12.
- **Local times are not put on the UTC time axis.** The `ModifiedTime` of `MSHist01…` containers and the secondary time of daily and weekly history `index.dat` files go to text columns (`local_modified_time`, `local_secondary_time`), written as the calendar time without a zone. FAT date-times go to `*_fat` text columns the same way.
- **`iedownload` is decoded only as far as the samples agree.** The last five strings become six columns: `download_target_path`, `download_url` and `download_temp_path` for both browsers, then `download_mime_type` and `download_referrer` for IE or `download_referrer` and `download_publisher` for legacy Edge. Which layout applies is decided by the container's `Directory` (legacy Edge's contains `\Packages\microsoft.microsoftedge_8wekyb3d8bbwe\`, compared case-insensitively), never guessed from the values. `response_headers` keeps the whole value.
- **`index.dat` is read only in versions 4.7 and 5.2, each by its own layout, and only through its hash tables.** A file of another version string gives no rows and `W_BROWSER_INDEX_DAT_INVALID`. Records in unallocated blocks are not recovered. A broken chain stops with the rows read so far and `W_BROWSER_INDEX_DAT_INVALID`. A file named `index.dat` without the MSIECF signature is skipped silently, as not IE's.
- **No external tool or new dependency.** WebCache is read with `dissect.database.ese`, which SRUM and UAL already use. `index.dat` is parsed in-house from libmsiecf's format document.
- **The CI tests use synthetic files** (user decision): `index.dat` from a Python generator, `WebCacheV01.dat` made with `esent.dll` on Windows as for SRUM. The public and real samples are checked outside the repository (BRW-079).

## Alternatives Considered

- **A new artifact type `ie_dir`.** It would need its own type, extraction target and registration rules for files that sit beside the other browsers in the same home. Rejected by the user in favour of one browser type.
- **Capabilities by use (history, cache, cookies, downloads).** Every container shares one table shape, and new names appear (legacy Edge, apps). A split by name needs a rule for unknown names and loses nothing the `container_name` column does not already give. Rejected by the user.
- **dissect.target's `iexplore` plugin.** It reads only the `History` and `iedownload` containers, takes two strings of `ResponseHeaders` by position, and does not read `index.dat`. We would still need our own reading for the rest.
- **Converting the local times with the host's time zone.** The bias at the time of each entry is not in the file. The registry gives only the setting at acquisition, and the Lenovo image shows a change of zone before it, so converting by that setting puts the earlier rows an hour off. Host values (ADR-0075) have no time zone. Deferred to chapter 12, with the user's requirement that a converted value keep the fact that it was local.
- **Supporting `EmptyTree` in replay now.** It needs a Windows scenario checked against `esentutl /r` (14.18). Deferred by the user.
- **Committing plaso's WebCache files as test fixtures.** They are compatible in license but are another machine's history, and the project keeps such data out of the repository. Rejected by the user.

## Consequences

- Existing cases gain the four IE capabilities on the next `run` (the browser runners' versions go up). Existing extractions do not have the IE directories until the volume is extracted again with the new profile.
- `Temporary Internet Files` holds the cached files as well as `index.dat`, so the extraction of an IE 9 era host grows by its cache. This is the same as the Chromium and Firefox caches.
- A dirty WebCache whose log holds `EmptyTree` is read without its logs.
- The meaning of the fixed head of an `iedownload` `ResponseHeaders`, and of the FAT date-times' zone, stays open (chapter 12).

## Revisit When

- A WebCache replay stops on another type in real data, or a Windows scenario for `EmptyTree` can be made.
- An `index.dat` of version 4.7, or one whose deleted records matter, turns up.
- A host's FAT date-times can be compared with known UTC times.

## References

- ADR-0074, ADR-0080 (ESE log replay and its sharing), ADR-0093 (in-house browser files, IE out of scope then), ADR-0071 and ADR-0072 (`dissect.database.ese` for SRUM and UAL)
- libmsiecf, `documentation/MSIE Cache File (index.dat) format.asciidoc` (https://github.com/libyal/libmsiecf)
- plaso `test_data/` (`WebCacheV01.dat`, `PartitionsEx-WebCacheV01.dat`, `WebCacheV01_cookies.dat`, `MSHist012013031020130311-index.dat`, `msiecf/`), Apache-2.0
- dissect.target `plugins/apps/browser/iexplore.py`
