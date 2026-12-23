# ADR-0096: Read LevelDB In-House and Keep Every Record of Local and Session Storage

- Status: Accepted
- Date: 2026-10-27
- Scope: `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md` 10.11, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`, `config/config.yaml`, `artifact_processor/runners/browser/`

## Context

After the SQLite and JSON files (ADR-0093) and the session files (ADR-0094), the user chose LevelDB as the next browser binary format, starting with Local Storage and Session Storage. Chromium also keeps IndexedDB, the Service Worker database, extension state and sync data in LevelDB, so the reader is the base for those later.

A LevelDB directory holds a write-ahead log (`*.log`: 32 KiB blocks of checksummed fragments that join into write batches of puts and deletes, each with a sequence number) and sorted tables (`*.ldb`: Snappy-compressed blocks of prefix-compressed internal keys that end in the sequence number and the type). Compaction merges tables but leaves older versions of a key, and deletion markers, in the files until a later compaction drops them.

The samples show how much of a store is history rather than current state: in the 2018 Chrome profile of the magnet ctf corpus, 1,512 Local Storage records hold 301 keys, of which 195 have a put as their newest record; in the user's current Chrome 156 profile, 10,840 records include 9,360 deletions and 1,183 keys whose newest record is a put; in Edge 156's Session Storage, 2 of 2,509 records are such puts. The overwritten values and the deletions show what sites stored and when it was removed.

Chromium's key layout (`local_storage_leveldb.h`, `session_storage_leveldb.h`, Blink's `cached_storage_area.cc` and `storage_key.cc`, commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`) was confirmed against both samples, including partitioned storage keys (`origin/^0top-level-site`) in Chrome and Edge 156. Chromium has code to move DOM storage to SQLite, disabled by default.

## Decision

- **Read LevelDB in-house**: the log and the tables, without `MANIFEST`, with Snappy from `dissect.util.compression`. Verify the log's CRCs as LevelDB's recovery does, and not the table blocks', as LevelDB's reads do by default. Never open the directory with a LevelDB library.
- **One row per record, as written**: every put and delete in every log and table of the directory, with its sequence number, and `is_latest` set on the record with the highest sequence number for its key among the records read. The runner does not drop overwritten values or deletions. `is_latest` is not necessarily what LevelDB returns now: a put kept in an obsolete table can outlive the deletion that compaction dropped, and a skipped damaged record can leave an older one marked.
- **Two capabilities**: `chromium_local_storage` and `chromium_session_storage`. Each decodes Chromium's key layout into a record kind, the storage key, the origin and the top-level site, and the script's key and value; Local Storage's metadata gives the last-modified and last-accessed times of each storage key (pattern B). Keys of no known shape are kept as hexadecimal.
- **Damaged data is skipped, not carved**: a log fragment whose CRC fails discards the rest of its 32 KiB block and any partial batch, and reading resumes at the next block, as LevelDB's log reader does (its length may be the corrupt part); a table block that cannot be read is skipped. Both are reported with `W_BROWSER_LEVELDB_INVALID`; a log that ends in a partial batch ends there without a warning, as LevelDB treats it. Unallocated space and unused parts of the files are not searched.

## Alternatives Considered

- **dfindexeddb.** Its LevelDB reader is pure Python, but the PyPI release pins `python-snappy==0.6.1` and `zstd==1.5.5.1`, which have no Python 3.13 wheels. The reader the project needs is a few hundred lines from LevelDB's format documents.
- **ccl_chromium_reader.** It reads the same stores and also keeps deleted records, but it is not on PyPI, and ADR-0093 found unreported defects in it. Its record model would still have to be mapped onto the project's columns.
- **plyvel or another binding to the LevelDB library.** It needs the native library, returns only live values, and opening a directory writes to it (the log is flushed into a table, `LOCK` and `LOG` are written).
- **Only the live values.** Fewer rows, but the history that makes the stores useful in an investigation is lost. The user chose every record with a mark for the newest one. Reading `MANIFEST` to mark exactly what LevelDB returns now was not needed for that mark.
- **A generic capability with the raw keys and values of every LevelDB store in the profile.** Complete, but the rows have no meaning until a store's layout is decoded; the user chose to start with Local and Session Storage.

## Consequences

- Investigators see the values a site stored, overwrote and deleted, and can tie Session Storage to a tab through the namespace id that SNSS's `SessionStorageAssociated` records.
- Row counts are high for active profiles (tens of thousands per store), most of them deletions; `is_latest` and `operation` filter them.
- The reader is shared by the later LevelDB-based formats (IndexedDB and the others in chapter 12).
- A profile whose DOM storage has moved to SQLite has only its old LevelDB rows until the SQLite tables are read (chapter 12).

## Revisit When

- Chromium enables SQLite DOM storage by default, or real data holds it.
- LevelDB in Chromium starts writing zstd-compressed blocks (type 2).
- The IndexedDB work needs records the reader does not expose (for example, the MANIFEST's live-file set).

## References

- ADR-0093 (Parse Browser SQLite and JSON Files In-House, Not with Hindsight)
- ADR-0094 (Parse Chromium Session Files (SNSS) In-House, One Row per Command)
- LevelDB `doc/log_format.md`, `doc/table_format.md`, `db/write_batch.cc`, `db/dbformat.h`, `table/format.cc`, `table/block.cc`
- Chromium `components/services/storage/dom_storage/leveldb/`, `third_party/blink/renderer/modules/storage/cached_storage_area.cc`, `third_party/blink/common/storage_key/storage_key.cc` (commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`)
