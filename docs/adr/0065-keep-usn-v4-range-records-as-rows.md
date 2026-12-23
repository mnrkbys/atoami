# ADR-0065: Keep Each USN V4 Range Record as a `usn_journal` Row

- Status: Accepted
- Date: 2026-10-16
- Scope: `docs/design/10-normalized-schema.md`「usn_journal」「$Jの読み取り」「V4のレコード」「$LogFileに残るUSNレコード」, `docs/design/14-quality-and-ops.md` 14.13, `artifact_processor/runners/disk/usn_record.py`, `artifact_processor/runners/disk/usn_journal.py`, `artifact_processor/runners/disk/ntfs_logfile/usn.py`

## Context

ADR-0064 read V2 and V3 records from `$J` and skipped V4 records, because they carry no time and no name. A V4 record (`USN_RECORD_V4`, Windows 8.1 / Server 2012 R2 and later) is written only when range tracking is on for the volume and the file is at least the configured size. It holds the file and parent references, the USN, the reasons, `SourceInfo`, and the ranges of the file that were written (`Extents[]`, each an offset and a length). Skipping V4 lost the only record of which part of a file changed.

Neither sample (`ntfs_metadata_dir`, Windows 10 and Windows 7) holds a V4 record. Microsoft's documentation describes the order the API (`FSCTL_READ_USN_JOURNAL`) returns: one or more V4 records, then one V3 record with `Close`. It does not say how the records are stored in `$J`. On 2026-10-16 the user built a test volume (a VHDX) with range tracking on (chunk 16 KiB, threshold 1 MiB) and ran a script that created, overwrote, extended and truncated a 64 MiB file and wrote a small file below the threshold. The `$J` read from the VHDX showed:

| Operation | V4 records | Ranges |
| --- | --- | --- |
| Create 64 MiB | 1 | `(0, 67108864)` |
| Overwrite 3 blocks of 4 KiB in one open | 1 | 3 ranges of 16 KiB |
| Overwrite 300 blocks | 2 | 210 ranges (`RemainingExtents` 90, 3,424 bytes), then 90 (`RemainingExtents` 0) |
| Write 100 bytes at 5,000 and 50,000 bytes at 40,000 | 1 | `(0, 16384)`, `(32768, 65536)` |
| Append 2 MiB | 1 | `(67108864, 2097152)` |
| Truncate | 0 | — |
| A file below the threshold | 0 | — |

- On disk, each run of V4 records is followed by a **V2** record, not a V3, with the same file reference and the same reasons, including `Close`. `fsutil usn readjournal` showed it as V3 because the API converts it.
- Ranges are widened to the chunk and adjacent ranges merge. They are not the bytes written.
- A V4 record never crosses a 4 KiB boundary, and its length is always 64 + 16 × `NumberOfExtents`. The 3,424-byte record exceeds the 592-byte limit the reader applies to V2 and V3. The current reader still found all 24 V2 records, because it stepped past the long record 8 bytes at a time.
- Every V4 record also appears in a `0x08` redo in `$LogFile`.

## Decision

**Each V4 record becomes one `usn_journal` row.** The ranges go into `details.extents` (`[{"offset", "length"}, …]` in record order) and `RemainingExtents` into `details.remaining_extents`. The columns for fields V4 does not have (`timestamp`, `name`, `extension`, `file_attributes`, `is_dir`, `security_id`) are null.

- `action` is null on a V4 row. The V2 record that follows has the same reasons and its row carries `action`, so the change is counted once.
- `path` and `path_source` are null. Without a name, the row has no path. The parent reference columns remain.
- The runner does not join a V4 row to the V2 row after it. The design states that the next USN gives the time and the name.
- A record is V4 when its version is 4.0, `ExtentSize` is 16, `NumberOfExtents` is at least 1, and its length is 64 + 16 × `NumberOfExtents` and at most 4 KiB. The V2 and V3 length limits do not apply to it.
- V4 records do not feed the `(entry, sequence)` → path map.
- `LogFileUsnRunner` extracts V4 records from `0x08` redos by the same rule and emits those whose USN is not in `$J`. The USNs of V4 records in `$J` count toward that check.
- The test volume's `$J`, `$LogFile`, `$MFT` and `$Boot` (about 46 KB compressed), the script that built it, and the operation log go into `tests/fixtures/usn_v4/`. CI tests check the order and ranges against real data, not only against synthetic records.

`rules_version`: `UsnJournalRunner` goes from 1 to 2 and `LogFileUsnRunner` from 3 to 4. The runners that build the path map (`MFTECmdRunner`, `LogFileEventsRunner`) do not change output and keep their versions.

## Alternatives Considered

### A. A separate capability with one row per range

Rejected. It makes offsets and lengths filterable columns, but adds a schema, a query profile and a capability registration. No one has asked to filter by range yet, and the rule of one row per USN record would not hold.

### B. Attach the ranges to the V2 row that follows

Rejected. The V2 row has the time and the name, but the V4 records would no longer be rows of their own. The pairing would rest on record order, which a `$J` that starts mid-run, or a V4 left only in `$LogFile`, breaks. The runners emit records as they are.

### C. Keep skipping V4

Rejected. The ranges are recorded nowhere else.

## Consequences

- `usn_journal` gains rows with no time on volumes where range tracking is on. A query filtered by time does not return them. A query by `mft_entry` and `sequence`, ordered by `usn`, shows each V4 row next to its V2 row.
- `details.extents` cannot be filtered by offset in `query_records`.
- On the two existing samples nothing changes, because they hold no V4 records. The version bump re-runs the two runners on existing cases.

## Revisit When

- Investigations need to filter by range, which would favour a separate capability (Alternative A).
- A volume shows V4 records followed by something other than one `Close` V2 record, or a V4 record longer than 4 KiB.

## References

- [ADR-0052](0052-parse-logfile-in-house.md)
- [ADR-0064](0064-parse-the-usn-journal-in-house.md)
- [USN_RECORD_V4 structure (Microsoft Learn)](https://learn.microsoft.com/en-us/windows/win32/api/winioctl/ns-winioctl-usn_record_v4)
