# ADR-0116: Read Chromium's File System Storage and Storage Buckets, and Leave the Files' Own Times to a Cross-Cutting Join

- Status: Accepted
- Date: 2026-10-30
- Scope: `docs/design/10-normalized-schema.md` 10.11「ChromiumのFile System」「Chromiumのストレージのバケット」, `docs/design/12-open-issues.md`, `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/14-quality-and-ops.md` 14.27, `docs/mcp/02-query-contract.md`, `artifact_processor/runners/browser/`

## Context

Chapter 12 listed Chromium's File System LevelDB among the browser formats not yet read. It also left open how to learn the top-level site of a partitioned IndexedDB (`WebStorage/<bucket>/IndexedDB/`), whose answer is the `buckets` table of `WebStorage/QuotaManager`.

A LEAPPs post of 2026-10-29 ("Clearing History Does Not Clear Chromium's File System Storage") reported on Android Chrome 124:

- Files a site writes through `webkitRequestFileSystem` and the Origin Private File System land in the same store.
- Clearing browsing history leaves the site record, folder and file names and contents in place. Clearing site data removes the folder and leaves a deleted `ORIGIN:` record in the LevelDB log.
- An embedded site writes to `WebStorage/<bucket>/FileSystem/` instead, and only the bucket's storage key names the top-level site.
- Only folders keep a usable time in `Paths`. File entries store 0.

The desktop layout was checked on 2026-10-30, using copies from a VSS snapshot of the user's Windows 11 host: Chrome with two profiles, and Edge. The copies were taken with `verify_windows_filesystem/filesystem.ps1`, and only counts and shapes were printed.

- `Origins` held puts and deletes of `ORIGIN:` keys, and `LAST_PATH`.
- `Paths` held the four key kinds in Chromium's `sandbox_directory_database.cc`, with a root entry 0 and data paths such as `00\00000000`. Folder times were set, and the one file entry had time 0.
- One Edge bucket held a File System under `WebStorage/<n>/FileSystem/t/`.
- `QuotaManager` (schema version 11) had the columns of `quota_database.cc`. Most rows had no `WebStorage/<n>` folder.

The user asked whether the time of a folder is the time it was extracted. It is not: the time is the one Chromium stored in `Paths`. A file's time, however, would only be available from the data file's filesystem metadata, and extraction does not keep it. The user pointed out that the same question arises for `lnk_access`, `jumplist_access` and other capabilities that read file contents.

## Decision

**Read the store as three capabilities, all in-house:**

- `chromium_file_system_origins`: every `Origins` record. The rows include deletes, and record whether the site's folder is present.
- `chromium_file_system_entries`: every `Paths` record of `File System/*/*/Paths` and `WebStorage/*/FileSystem/*/Paths`.
  - The row resolves the site from `Origins`, or from `QuotaManager` for a bucket.
  - It rebuilds the path from the latest entries.
  - It names the data file relative to the artifact, with its presence and size.
  - The folder time is the entry's own `modification_time`. A file's time is null.
- `chromium_storage_buckets`: the `buckets` table of `QuotaManager`. It splits the storage key into origin and top-level site and records whether the bucket folder is present. Its three times make it pattern B.

These follow the existing LevelDB rules: each record is a row and `is_latest` is set (ADR-0096). They also follow the SQLite rules for working copies (ADR-0093). The partitioned-IndexedDB issue is closed, because `chromium_indexeddb.bucket_id` now joins to `chromium_storage_buckets`.

**Do not read the data file's filesystem times.** In an extracted tree they are the time of extraction, not the evidence's. Instead, chapter 12 records a cross-cutting issue: joining an evidence file to its MFT record through the extract manifest (`files[].relative_path` → `source_path`, `inode`) and `mft_entries`. That issue covers this capability, `lnk_access`, `jumplist_access`, `prefetch_execution` and the other browser capabilities.

## Alternatives Considered

### Fold the File System rows and buckets into `chromium_indexeddb` or one capability

Rejected. The stores have different keys and row meanings: site records, a file tree, and a quota table. Buckets also serve IndexedDB and Cache Storage, not only File System.

### Show only the latest tree, as ALEAPP does

Rejected. Deleted `ORIGIN:` and `CHILD_OF:` records are the evidence that survives clearing site data. The project keeps every LevelDB record (ADR-0096).

### Take a file's time from the extracted data file

Rejected. The extraction does not preserve times, so the value would be wrong rather than missing.

### Build the MFT join now

Not chosen. It touches every capability that reads file contents. It also has open questions: where the join lives, artifacts added without a manifest, and the manifest lacking the MFT sequence number. Chapter 12 records it.

## Consequences

- Investigators can see the sites that opened File System storage, including deleted ones. They can see the folder and file names, when each folder last changed, and which data file to read with `read_evidence_file`.
- Partitioned IndexedDB and File System rows can be tied to their top-level site through `bucket_id`.
- File rows have no time until the cross-cutting join exists.
- Adding capabilities changes `BrowserRunner` and `BrowserChildTableRunner` output, so their `rules_version` goes up (ADR-0060).

## Revisit When

- Chromium changes the `Paths` value format, or moves File System storage elsewhere.
- The cross-cutting MFT join is designed.

## References

- ADR-0093: Parse Browser SQLite and JSON Files In-House, Not with Hindsight
- ADR-0096: Read LevelDB In-House and Keep Every Record of Local and Session Storage
- ADR-0097: Decode Chromium IndexedDB Records In-House, with Values as JSON
- ADR-0060: Rerun a Runner Whose Rules Version Changed
- LEAPPs blog, "Clearing History Does Not Clear Chromium's File System Storage" (2026-10-29)
- Ryan Benson, "Deciphering Browser Hieroglyphics: FileSystem (Part 3)" (2019)
- Chromium `storage/browser/file_system/sandbox_origin_database.cc`, `sandbox_directory_database.cc`, `sandbox_file_system_backend_delegate.cc`, `obfuscated_file_util.cc`, `storage/browser/quota/quota_database.cc` at commit `c8e8eff86298c26d9fdff82cc766f91c484959e1`
