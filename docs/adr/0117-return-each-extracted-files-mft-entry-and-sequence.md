# ADR-0117: Return Each Extracted File's MFT Entry and Sequence from `list_evidence_files`

- Status: Accepted
- Date: 2026-10-30
- Scope: `docs/mcp/06-evidence-access.md`「抽出由来（`origin` / `extraction`）」「ファイルシステムのタイムスタンプ」, `docs/mcp/04-examples.md`, `docs/mcp/07-tool-catalog.md`, `docs/design/15-disk-image-extraction.md` 15.6, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.34, `artifact_processor/extract/`, `artifact_processor/mcp/evidence_files.py`

## Context

A capability that reads a file's contents cannot report that file's own filesystem times.

- Extraction copies files without their times, and a collection kit may not keep them either.
- LECmd, JLECmd and PECmd's `SourceCreated`, `SourceModified` and `SourceAccessed` are ignored for this reason (chapter 10).
- ADR-0116 leaves the times of Chromium File System files null, because Chromium keeps them only in the data files' metadata.

The user noted that the question applies to `lnk_access`, `jumplist_access` and other capabilities too. They asked for it to be designed separately.

The pieces already existed, but were not joined.

- `list_evidence_files` returns `filesystem_metadata`, which names the `mft_entries` artifact of the same volume.
- Its design (MCP chapter 06) left per-file matching to the caller, by file name. The reason given was that the extract manifest can be tens of MB and is not read on the query path.
- Chapter 12 recorded the missing mapping as a gap that moving `files[]` to SQLite would close.

The manifest records each file's `source_path` and `inode`. On NTFS, dissect reports the MFT entry number as the inode, but the manifest has no sequence number. An entry number alone may match a later file that reused the record.

Reading the code showed that `list_evidence_files` already parses the whole manifest on every call, to return `origin`. The query-path concern in chapter 06 was therefore already out of date.

## Decision

The user chose this approach and approved recording the sequence number.

**`list_evidence_files` returns `source` for each file of a derived artifact.** It holds `path` (the manifest's `source_path`), `inode` and `mft_sequence`. That table comes from the same image and volume, so both see the same MFT.

- **On NTFS,** `inode` and `mft_sequence` select the file's MFT record in `mft_entries` (`mft_entry`, `sequence`). `mft_entries` has a row for each `$FILE_NAME` and stream of a record, so the caller also filters by `file_name`: the last element of `source.path`, or `name:stream` for an ADS. Hard links with the same name in different directories can still leave several rows. The caller tells them apart, and the server does not pick one.
- **On other filesystems,** `inode` is that filesystem's inode, not an MFT entry. The route is `file_timeline` filtered by `inode`.
- **Rows whose `source_file` is artifact-relative** (the browser capabilities) can pass it as `path` directly. `prefetch_execution`, `lnk_access` and `jumplist_access` store the analysis host's absolute path instead. For those, the caller globs for the file name to get the artifact-relative path.

**Extraction records `mft_sequence`.** It is the MFT record's sequence number, read from dissect's NTFS record header. It is null on other filesystems and for files recorded by earlier extractions.

**No new storage.** The listing reads the manifest as it already does, and `files[]` stays in JSON. The SQLite move remains a chapter 12 issue about size, not a missing function.

**Directly registered collections are unchanged.** They have no manifest, and their files' inodes belong to the analysis host. `filesystem_metadata` still offers `same_host_unverified` candidates, and the caller matches them by path. The user chose to leave this as it is and record it in chapter 12. That record covers reading a collection kit's own log (KAPE's `*_CopyLog.csv` records original times), and an investigator-declared source drive.

## Alternatives Considered

### Have each runner add the original file's times as columns

Rejected. Every capability would change. Runners would also come to depend on `mft_entries` being analyzed first.

### Join `mft_entries` inside `query_records`

Rejected. It needs a general cross-capability join for one use.

### Move `files[]` to SQLite first

Not needed. The listing already reads the manifest, and current profiles produce 1 to 4 MB.

### Match by entry number and path only

Rejected by the user. A reused MFT record would match the wrong file.

## Consequences

- An investigator or agent can go from a row to its source file's `$STANDARD_INFORMATION` and `$FILE_NAME` times in two or three calls: `list_evidence_files` (globbing first when `source_file` is an absolute path), then `query_records` on `mft_entries`.
- `source_file` is not uniform across capabilities: some store artifact-relative paths and some store absolute paths on the analysis host. This ADR does not change that.
- The extract manifest gains an optional field. Older manifests still load, with null sequence numbers until re-extraction.
- `list_evidence_files` returns one more evidence-derived value per file (the original path). The response is already marked `untrusted_evidence`.

## Revisit When

- Collection kits' own logs become available as samples, or investigators need original times for directly registered collections.
- `list_evidence_files` becomes slow because the manifest has grown (chapter 12, the extract manifest size issue).

## References

- ADR-0002: Artifact Integrity Verification Timing
- ADR-0116: Read Chromium's File System Storage and Storage Buckets, and Leave the Files' Own Times to a Cross-Cutting Join
- dissect.ntfs `MftRecord.header.SequenceNumber`; dissect.target NTFS filesystem `lstat` (inode is the MFT segment number)
