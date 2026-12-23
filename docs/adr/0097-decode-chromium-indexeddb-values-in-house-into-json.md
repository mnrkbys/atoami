# ADR-0097: Decode Chromium IndexedDB Records In-House, with Values as JSON

- Status: Accepted
- Date: 2026-10-28
- Scope: `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md` 10.11, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`, `artifact_processor/runners/browser/`

## Context

After Local Storage and Session Storage (ADR-0096), the user chose IndexedDB as the next browser format. Chromium keeps each origin's IndexedDB in a LevelDB directory, so the reader of ADR-0096 gives the records; what is new is the meaning of the keys and the values.

The keys (`content/browser/indexed_db/docs/leveldb_coding_scheme.md` and `indexed_db_leveldb_coding.cc`, commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`) carry a database id, an object store id and an index id, then either metadata (database, object store and index names and settings) or a user key (the primary key of a data record, an index key). The values of data records are a Blink `SerializedScriptValue`: a Blink envelope around V8's `ValueSerializer` format (V8 commit `0bae090e3fe117f1e4a5bc4a2ca2bc2a3ceaac4f`), with Blink's own host objects (Blob, File, ImageData, CryptoKey and others) inside. Blink may compress a value with Snappy, or move a large one into a file of the origin's `.indexeddb.blob` directory and leave a pointer in the record. Values written before 2017 have their bytes swapped in pairs.

Chromium also has an IndexedDB backend on SQLite, disabled by default.

The data: the 2018 Chrome of the magnet ctf corpus (4 stores, schema version 3, a version 9 value) and the user's current Chrome 156 (two profiles) and Edge 156 (48 stores, schema version 5, values of Blink version 21 and V8 version 16). The current profiles also keep stores of partitioned (third-party) contexts under `WebStorage/<bucket id>/IndexedDB/`. Across all 52 stores, a prototype written from the sources decoded every data value except those whose blob file was gone: of 444,375 data puts, 602 were moved to a file, and the files of the 476 that a later put had overwritten were already removed by Chromium; 288 of the values read were compressed. 1,509,675 of the 2.5 million records are index entries.

## Decision

- **Decode the keys and the values in-house**, from the Chromium, Blink and V8 sources, on the LevelDB reader of ADR-0096. One capability, `chromium_indexeddb`, reads `IndexedDB/*.indexeddb.leveldb` and `WebStorage/*/IndexedDB/indexeddb.leveldb`.
- **Every record is a row**, as in ADR-0096: data, metadata, index entries, the "exists" entries and the external-object entries, each with a `record_kind`, with `is_latest` among the records read. Database, object store and index names are resolved onto each row from the metadata records of the same directory.
- **Values become JSON.** Plain JSON values stay as they are; everything JSON has no form for (`undefined`, holes, dates, `NaN`, big integers, `Map`, `Set`, binary data, references to an object seen earlier, Blink's host objects) is an object with a `$type` member, and so is an ordinary object whose own keys include `$type` or `$ref`, so it cannot be mistaken for one of those. Numbers that name an algorithm, a flag or a kind (a regular expression's flags, a CryptoKey's algorithm) stay numbers, as other numeric codes do in chapter 10. A value that cannot be decoded is kept as hexadecimal with `W_BROWSER_INDEXEDDB_VALUE_UNPARSED`.
- **External objects are described, not stored**: the blob number, type, size, file name and modification time, the file's path in the artifact and whether it is there. A value Blink moved into a blob file is read from that file and decoded like any other value.

## Alternatives Considered

- **Keep the values as hexadecimal.** The decoding would be left to the investigator, and the rows would not be readable. The user chose to decode them.
- **Vendor dfindexeddb's decoder.** It reads the same format, but its release pins dependencies with no Python 3.13 wheels (ADR-0096), the project would carry and maintain code written to a different model, and its output would still need mapping onto the project's JSON form.
- **Only data and metadata records.** Index and "exists" entries roughly repeat the data, and drop the row count to a third. But a deleted value's index entries can outlive it, and the user chose every record, as for Local and Session Storage.
- **Store the blob files' contents.** Images and media would swell the result store, and `read_evidence_file` already reaches the files by the path on the row.

## Consequences

- Investigators see what a site kept in IndexedDB, including overwritten and deleted values, without a browser.
- Row counts are high (2.5 million for the user's two Chrome profiles and one Edge profile, 60 % of them index entries); `record_kind` and `is_latest` filter them.
- A partitioned store's rows have the bucket id but not the top-level site, which only `WebStorage/QuotaManager` records (chapter 12).
- The JSON form is the project's own. A value type that later Chromium versions add is reported as unparsed until the decoder learns it.

## Revisit When

- Chromium enables its SQLite IndexedDB backend by default, or real data holds it.
- Blink's wire format moves past version 21 or V8's past 16, or `W_BROWSER_INDEXEDDB_VALUE_UNPARSED` appears on real data.
- An investigation needs the top-level site of partitioned stores.

## References

- ADR-0093 (Parse Browser SQLite and JSON Files In-House, Not with Hindsight)
- ADR-0096 (Read LevelDB In-House and Keep Every Record of Local and Session Storage)
- Chromium `content/browser/indexed_db/` (`docs/leveldb_coding_scheme.md`, `indexed_db_leveldb_coding.cc`, `instance/leveldb/backing_store.cc`, `file_path_util.cc`), `third_party/blink/renderer/modules/indexeddb/idb_value_wrapping.cc`, `third_party/blink/renderer/bindings/core/v8/serialization/`, `third_party/blink/renderer/bindings/modules/v8/serialization/` (commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`)
- V8 `src/objects/value-serializer.cc` (commit `0bae090e3fe117f1e4a5bc4a2ca2bc2a3ceaac4f`)
