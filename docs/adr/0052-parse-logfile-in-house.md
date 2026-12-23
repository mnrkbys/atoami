# ADR-0052: Parse `$LogFile` In-House, with Events and Raw Records as Two Capabilities

- Status: Accepted
- Date: 2026-10-13
- Scope: `docs/design/10-normalized-schema.md` 10.6「logfile_transactions」「logfile_records」「usn_journal」「相関キー」, `docs/design/03-data-model.md` 3.1.1, `docs/design/05-configuration.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/disk/logfile/`

## Context

`logfile_transactions` was produced only by NTFS Log Tracker CMD v1.9 (`NtfsLogTrackerRunner`). That has four problems:

- The tool is a native Windows executable, so on Linux the capability is skipped with `E_NO_RUNNER_FOR_PLATFORM` (ADR-0027). Running it under Wine would mean carrying a whole compatibility layer for one tool.
- Its output has no MFT sequence number. Chapter 10 had to state that joins with `logfile_transactions` use the entry number alone, so a row can be matched to a different file that later reused the entry.
- Its event names mix events with qualifiers (`File Creation(File System Tunneling)`), split one operation into two rows (`Move(Before)` / `Move(After)`), and join several values in one cell (`Updating Modified Time & Changing FileAttribute`). Its rules for deciding them are not published.
- 41% of its rows have no time, so those events cannot be placed on a timeline returned through MCP.

A study on 2026-10-13 (one LFS 2.0 sample: `$LogFile` 67 MB, `$MFT` 754 MB, `$J` 41 MB) found:

- A 130-line prototype read all 406,049 log records of the LFS layer in about 6 seconds. NTFS Log Tracker reports 24,776 of them.
- The sequence number can be recovered for 99.7% of NTFS Log Tracker's event rows from the log itself and the collected `$MFT`.
- 19,053 log records carry a whole USN record written to `$J`. Their times were non-decreasing in LSN order, and 15,444 of the 15,445 event rows lie between two of them. The interval between the two is under 1 second for 87% of the rows and at most 13 seconds.
- 395 of those USN records are absent from the collected `$J`.

The user decided on 2026-10-13 to parse `$LogFile` in-house, keep `$J` parsing in MFTECmd, and keep NTFS Log Tracker until the in-house parser is shown on the same samples to be at least as good.

## Decision

**Parse `$LogFile` in-process and publish it as two pattern-A capabilities: `logfile_transactions` (one row per interpreted event) and `logfile_records` (one row per log record). Keep `NtfsLogTrackerRunner` beside the new runner until the comparison passes.**

- `logfile_records` is the parsed log: every log record with its header, its operations, the file it concerns and that file's sequence number. It is not registered in `capability_tags` and is read only by naming it in `query_records`, as `mft_entries` is.
- `logfile_transactions` holds events assembled from the order of operations inside a transaction. Both capabilities are built from `$LogFile` independently. Events are not derived from the stored `logfile_records` rows, so no capability depends on another having run (chapter 07). They are linked by `transaction_id` together with an LSN range, because transaction IDs are slots that the log reuses.
- `event` has a project vocabulary with one value per row (`FILE_CREATE` / `FILE_DELETE` / `RENAME` / `MOVE` / `DATA_WRITE` / `SI_TIME_UPDATE` / `FILE_ATTRIBUTE_CHANGE`). One log record that implies two events yields two rows, so the unique key is `(lsn, event)`. Heuristic detections go into a separate `anomaly` column and use NTFS Log Tracker's names (`Time Reversal Event` / `CreationTime Update Event` / `File System Tunneling`).
- `timestamp` is always filled when the log provides a bound on both sides. The value is either the time of a USN record written in the same transaction for the same file (`timestamp_source = usn_record`), or the time of the nearest USN record before the event, with the nearest one after it in `timestamp_max` (`timestamp_source = lsn_bracket`). Where USN times go backwards between the two bounds, no estimate is made.
- During the comparison period `NtfsLogTrackerRunner` writes the same columns. Its `Event` values are mapped onto `event` and `anomaly`, its rows that are not events (empty `Event`, `# Check Point`) are dropped, and the raw value is kept in `details`. Both runners run on Windows; only the in-house one runs on Linux.
- USN records found in `$LogFile` and absent from the artifact's `$J` are written to `usn_journal` under their own `_source` (`LogFileUsnRunner`). USN records found in both are not duplicated.

## Alternatives Considered

### A. Keep NTFS Log Tracker, and run it under Wine on Linux

Rejected. Wine would be a large dependency for one tool, and running the tool anywhere would not fix the missing sequence number, the event vocabulary or the missing times.

### B. Use dfir_ntfs (`ntfs_parser --log`)

Rejected. Chapter 12 evaluated it: it reads all records but leaves events to the reader. It is GPL-3.0, and chapter 12 keeps it out of imports.

### C. Port LogFileParser

Rejected. It is AutoIt, reads only the low 4 bytes of `TargetVCN`, and its name for opcode 0x25 is a guess. It is used as a reference, with attribution, where its logic is right.

### D. One capability holding both events and raw records

Rejected. Raw records outnumber events about 26 to 1. Returned together, they use up `limit` and push the events to later pages, which is why `mft_entries` is already kept out of `capability_tags`. Pattern B (parent and child tables) does not fit either: it models one parent with N timed children, and here one event is made of N untimed records.

### E. Keep NTFS Log Tracker's event names in `event`

Rejected for structural events, adopted for heuristic detections. Its names make a row-for-row comparison easy, but compound values break `summarize_records`, and the same name produced by two runners with different, unpublished rules would be counted as one thing across `_source`.

### F. Put the upper bound, or the midpoint, in `timestamp`

Rejected. The upper bound is what NTFS Log Tracker v1.8 copies, but it can place an event after a later, exact event. The midpoint minimizes the expected error but is a time at which nothing was recorded. The lower bound never puts an event before something that caused it.

### G. Date an event by the `$STANDARD_INFORMATION` value it writes

Rejected as a `timestamp_source`. The value is what a timestomping tool controls, and a tunneled creation carries the old file's creation time. These values stay in the `attr_*` columns, where they are evidence rather than the event's time.

### H. Store every USN record found in `$LogFile` in `usn_journal`

Rejected. On the sample, 18,658 of the 19,053 rows would appear twice under different sources.

## Consequences

### Positive

- `logfile_transactions` runs on Linux.
- `logfile_transactions` and `logfile_records` carry `(mft_entry, sequence)`, so joins with `mft_entries` and `usn_journal` no longer mix up files that reused an entry.
- Almost every event has a time, and `timestamp_source` shows when that time is an estimate.
- USN records that only survive in `$LogFile` become visible.

### Negative

- The meaning of opcode 0x23 to 0x25 and the order of operations for each event rest on third-party write-ups and on observation, not on Microsoft documentation. Event assembly will need correction as samples are added, and every correction means re-running the runner.
- Each of the two capabilities reads `$LogFile` itself. The in-house runners also read `$MFT` and `$J` themselves to resolve paths and sequence numbers.
- During the comparison period, `query_by_intent` returns the same operation from both `_source` values on Windows.

## Revisit When

- The comparison against NTFS Log Tracker passes on an LFS 2.0 and an LFS 1.1 sample. `NtfsLogTrackerRunner`, its setup-tools handler and its settings are then removed, and this ADR's coexistence rule no longer applies.
- A sample shows an operation order for some event that the assembly rules do not recognize.
- Carving USN records from unallocated space is designed. It is out of scope here.

## References

- `docs/design/10-normalized-schema.md` 10.6
- `docs/design/12-open-issues.md`「dfir_ntfsの位置づけ」
- `docs/adr/0027-select-runners-by-execution-platform-in-config.md`
- J. Oh, "NTFS Log Tracker", FITalk 2013 (operation orders for create, delete, rename and move)
- jschicht/LogFileParser (MIT), Sootmark/ntfslog (MIT/Apache-2.0)
