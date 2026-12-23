# ADR-0104: Store Omnibox Shortcuts, Top Sites, Favicons and a Firefox Tab's Address Bar, Form and Session Storage State

- Status: Accepted
- Date: 2026-10-29
- Scope: `docs/design/10-normalized-schema.md` 10.11, `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`

## Context

ADR-0093 limited the browser capabilities to the tables and files an investigation uses most, and chapter 12「ブラウザのSQLite・JSONのうち格納しないもの」listed the rest, readable only through `read_evidence_file`. Some of them answer questions the stored capabilities cannot:

- Chromium's `Shortcuts` keeps what the user typed into the address bar and the URL they chose for it, with the last time they chose it.
- Chromium's `Favicons` and Firefox's `favicons.sqlite` keep the URLs of pages and the icons the browser fetched for them. Clearing the history can leave them, so they can name pages the history no longer shows. A mapping is not by itself a visit: Chromium also fetches icons on demand, with no visit behind them (`ON_DEMAND`, `last_updated` always 0), and an icon's URL is where the image is, often another host such as a CDN.
- Chromium's `Top Sites` keeps the pages shown on the new tab page.
- Firefox's sessionstore keeps, for each tab, `userTypedValue` (what was typed into the address bar, or the URI a new tab was opened to load) with `userTypedClear` (whether loading started after it was set), the form fields filled in on the page (`formdata`), and the page's session storage (`storage`). `firefox_sessions` stored the tab's URL, title and history but none of these.

The user chose these to be stored first (2026-10-29). Checking the tables against the 2018 public sample and the current sources showed three things the existing rules do not settle:

- A favicon is reached from a page through two tables: a page maps to an icon (`icon_mapping`, `moz_icons_to_pages`), and an icon has one or more bitmaps (`favicon_bitmaps`) or one stored image (`moz_icons`). The catalog joins tables to the main table one level deep.
- Firefox's `moz_icons_to_pages` is a `WITHOUT ROWID` table. The common column `row_id` is defined as the row's `rowid`. The SQLite reader already numbers the rows of such a table instead, from 1, which no document states.
- `Top Sites` changed its table: version 3 (Chrome before 78, 2019) has `thumbnails`, and versions 4 and 5 have `top_sites`. The catalog names one table per capability.

## Decision

- **Store each table as it is, one capability per table**, as ADR-0093 does:
  - `chromium_shortcuts`: a row of `omni_box_shortcuts`, timed by `last_access_time`.
  - `chromium_top_sites`: a row of `top_sites`, untimed.
  - `chromium_favicons`: a row of `icon_mapping` (a page and its icon) with the icon's URL and type from `favicons`, untimed.
  - `chromium_favicon_bitmaps`: a row of `favicon_bitmaps` with the icon's URL and type from `favicons`, timed by `last_updated` and `last_requested` (pattern B).
  - `firefox_favicons`: a row of `moz_icons_to_pages` with the page's URL from `moz_pages_w_icons` and the icon's URL from `moz_icons`, timed by `expire_ms`.
  - `firefox_favicon_icons`: a row of `moz_icons`, timed by `expire_ms`.
- **Keep the image bytes as hexadecimal**, as every BLOB is (10.11「列の変換規則」), so an icon can be compared with or shown as the page's icon.
- **Number the rows of a `WITHOUT ROWID` table from 0 in primary key order**, as `firefox_indexeddb` does, and state it as the rule of the common column `row_id`. The reader's numbering from 1 changes to match.
- **Read only `top_sites`.** A version 3 `Top Sites` has no such table and gives `W_BROWSER_TABLE_ABSENT`, as any database without its table does. Chapter 12 records it.
- **Add the tab's `userTypedValue`, `userTypedClear`, `formdata` and `storage` to `firefox_sessions`**, the objects as JSON as they are written. Form data kept on each history entry is not looked for: Firefox moved it to the tab in Firefox 29 (bug 947212) and dropped the old form in Firefox 39 (bug 1143720), and `firefox_sessions` reads only the LZ4 files Firefox writes from Firefox 56 (bug 934967).
- **Register `chromium_shortcuts` and `chromium_favicon_bitmaps` for `query_by_intent`.** A shortcut's time is when the user chose it from the address bar. A bitmap's `last_updated` is when the browser wrote an icon it fetched on a visit, and `last_requested` when it last used one fetched on demand; neither names the visited page, which is reached through `chromium_favicons`. The other four are not registered: two are untimed, and Firefox's `expire_ms` is when the icon expires, not an act.

## Alternatives Considered

- **One favicon row per page with its bitmaps' times.** It needs a second level of joins, repeats a bitmap on every page that uses its icon, and gives a page one row per bitmap size. Taking the newest time of an icon's bitmaps instead would put a time on the page that no row of the database holds. Rejected: the mapping and the bitmaps are stored as the tables are, and a reader joins them by `icon_id`.
- **Store the image's size instead of its bytes.** It keeps `normalized.sqlite` smaller, but drops evidence the file holds, against the rule that everything that can be output is output. The images are small (a few KB each).
- **Let the catalog name another table for `Top Sites` version 3.** A table per version would be a catalog feature used by one file, for Chrome before 2019. Its `thumbnails` table is not the same table under another name: it also holds the page's thumbnail and its own times. Revisit if a case needs it.
- **Number `WITHOUT ROWID` rows from 1, as the reader does.** Every other position the browser capabilities store (JSON rows, SNSS commands, LevelDB records, Firefox IndexedDB rows) starts at 0.
- **Look for form data on each history entry too.** No file `firefox_sessions` reads can have it.

## Consequences

- Six capabilities are added (`Capability` takes them from the catalog), and `firefox_sessions` has four more columns. The outputs of `BrowserRunner` and `BrowserChildTableRunner` change, so both raise `rules_version`, and existing cases read their browser capabilities again.
- An investigator can find what was typed into the address bar and the URL chosen for it (`chromium_shortcuts`), the address bar value or opening URI of a Firefox tab and whether it was loaded (`firefox_sessions.user_typed_value`, `user_typed_clear`), pages that may no longer be in the history (`chromium_favicons`, `firefox_favicons`, to be read with the caveats above), and what was entered into a page's forms when the session was saved.
- `formdata` can hold anything a user typed into a page except password fields, which Firefox does not save. It is stored like every other value.
- `normalized.sqlite` grows by the favicon images, about twice their size in the database.

## Revisit When

- Chromium or Firefox changes these tables' names, or moves `formdata` or `storage` off the tab.
- A case needs Chrome's version 3 `Top Sites` (`thumbnails`).

## References

- [ADR-0093](0093-parse-browser-sqlite-and-json-in-house.md)
- [ADR-0096](0096-read-leveldb-in-house-and-keep-every-record.md) (Chromium's session storage)
- [ADR-0103](0103-read-firefox-indexeddb-in-house.md) (row numbers of tables without rowid)
- Chromium `main`, 2026-10-29: `components/omnibox/browser/shortcuts_database.cc` (version 2), `components/history/core/browser/top_sites_database.cc` (version 5), `components/favicon/core/favicon_database.cc` (version 9)
- Firefox `main`, 2026-10-29: `toolkit/components/places/nsPlacesTables.h`, `browser/components/sessionstore/TabState.sys.mjs`
- Mozilla bugs 947212, 1143720, 934967
