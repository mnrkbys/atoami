# ADR-0103: Read Firefox's IndexedDB In-House, Decoding Keys and Structured Clones into the Same JSON

- Status: Accepted
- Date: 2026-10-28
- Scope: `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md` 10.11, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`, `artifact_processor/runners/browser/`

## Context

After Firefox's cache (ADR-0102), the user chose Firefox's IndexedDB, with its values decoded into JSON. Firefox keeps each database as a SQLite file under the roaming profile's `storage/<default|permanent|temporary>/<origin>/idb/`, with large values and blobs in a sibling `.files` directory (`dom/indexedDB/`, mozilla-firefox/firefox commit `89415c1695a2dce8bac4ede24d1e095ec49a725d`). The tables are `database`, `object_store`, `object_store_index`, `object_data` and the two index tables; `object_data` is `WITHOUT ROWID`. Keys use Firefox's own order-preserving encoding (`Key.cpp`). A value is a SpiderMonkey structured clone (`js/src/vm/StructuredClone.cpp`, with DOM objects from `dom/base/StructuredCloneTags.h`), Snappy-compressed in the row, or, when large, stored in a `.files` file with framed Snappy and referenced from `file_ids`.

The user's current Firefox 158 holds 74 databases with 3,485 data rows, 113 of them in external files; the 2018 Firefox 59 of the magnet ctf corpus holds 17 databases with 91 rows, 3 external. Both are at schema version 416.

## Decision

- **Read Firefox's IndexedDB in-house as `firefox_indexeddb`**: every row of the six tables, as `record_kind`s, from a working copy of the SQLite file (as every other Firefox SQLite file is read), with database, object store and index names resolved onto each row. `row_id` is the row's position in the file, since the tables have no rowid.
- **Decode keys and values into the JSON form of ADR-0097**, with the same `$type` names, so a reader treats Chromium's and Firefox's values alike. References number objects in SpiderMonkey's order. A value that cannot be decoded is kept as stored with `W_BROWSER_INDEXEDDB_VALUE_UNPARSED`, as for Chromium.
- **Read external values from `.files`**; describe the other referenced files (blobs, files, WebAssembly) by kind, path and presence, without storing them, as ADR-0097 does for Chromium's blobs.
- **Do not register the capability for `query_by_intent`**: its only times are database maintenance (vacuum and analyze).

## Alternatives Considered

- **Leave the values as hexadecimal.** The user chose to decode them, as for Chromium.
- **One capability for both browsers' IndexedDB.** The record kinds, ids and storage differ (LevelDB records with sequence numbers against SQLite rows), so one schema would be mostly nullable columns; sharing the JSON form gives the comparison readers need.
- **Only `object_data`.** The index tables repeat the data's keys, but, as for Chromium, the user chose every record.
- **Recover deleted SQLite rows.** The project reads SQLite files as SQLite returns them and does not carve free pages (10.11 「SQLiteのファイルの読み方」).

## Consequences

- An investigation reads what sites kept in Firefox's IndexedDB in the same form as Chromium's.
- Values in private-browsing (encrypted) files stay unreadable.
- Overwritten and deleted values are not visible, unlike Chromium's LevelDB, because SQLite overwrites them.

## Revisit When

- Firefox changes its IndexedDB schema (version 416) or the structured clone format.
- `W_BROWSER_INDEXEDDB_VALUE_UNPARSED` appears on real data.

## References

- ADR-0093 (Parse Browser SQLite and JSON Files In-House, Not with Hindsight)
- ADR-0097 (Decode Chromium IndexedDB Records In-House, with Values as JSON)
- ADR-0102 (Read Firefox's cache2 In-House, Every Entry File, and Find It in the Local Profile)
- Firefox `dom/indexedDB/` (`ActorsParent.cpp`, `ActorsParentCommon.cpp`, `Key.cpp`, `DBSchema.cpp`), `js/src/vm/StructuredClone.cpp`, `dom/base/StructuredCloneTags.h`, `dom/base/StructuredCloneHolder.cpp` (mozilla-firefox/firefox commit `89415c1695a2dce8bac4ede24d1e095ec49a725d`)
