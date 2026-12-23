# ADR-0063: Attribute Writes to an Extension Record to the Base File, and Name Its Allocation Separately

- Status: Accepted
- Date: 2026-10-15
- Scope: `docs/design/10-normalized-schema.md`「logfile_transactions」（「MFTエントリとの相関」「eventの語彙」）, `docs/design/14-quality-and-ops.md` LFR-077, `artifact_processor/runners/disk/ntfs_logfile/events.py`

## Context

A file whose attributes do not fit in one FILE record keeps some of them in extension records. An extension record points at its base record at +0x20 and has no `$FILE_NAME`. `logfile_transactions` attached each event to the record the log wrote to, so an event from a write to an extension record had the extension's entry number, no file name and no path.

On the Windows 10 sample this was 30,527 events, nearly all `DATA_WRITE` to one fragmented model file; on Windows 7 it was 268, mostly `setupapi.dev.log`. It also broke the check that leaves out NTFS's own streams (ADR-0062): the `$J` of `$UsnJrnl` lives in an extension record, so its name could not be confirmed and four writes to it were reported as a user's stream. And eight `0x02` records that allocated an extension record for an existing file were reported as `FILE_CREATE`.

## Decision

- **An event from a write to an extension record belongs to the base file.** When the same-generation image of the written record has a base reference at +0x20, the event's `mft_entry` and `sequence` are that reference (`mft_entry_source = base_record`, `sequence_source = file_reference`), and the written record goes to `details` as `extension_entry` and `extension_sequence`. Names, paths, `is_dir` and the NTFS-stream check follow the base file. Without an image the event stays on the written record.
- **Allocating or releasing an extension record is its own event.** `EXTENSION_RECORD_CREATE` (`0x02` writing a record with a base reference) and `EXTENSION_RECORD_DELETE` (`0x03` releasing a record whose image is an extension), both `CHANGE` on the base file. `FILE_CREATE` and `FILE_DELETE` are left to base records.
- The creating-transaction suppression of `0x07`, `0x09` and `0x0B` is decided on the base file, so writes into an extension record newly given to an existing file are reported.

## Alternatives Considered

- **Keeping events on the written record and joining to the base file in the client.** The data is as the log wrote it, but the base reference is in a FILE record image that only the runner holds; a client cannot make the join from the store. It also leaves the NTFS-stream check unable to recognise `$UsnJrnl`.
- **Dropping the `0x02` and `0x03` of extension records from `logfile_transactions`.** They are not file creations or deletions, but they are what the log holds, and the runner does not filter beyond what an event claims (ADR-0062).

## Consequences

- `LogFileEventsRunner` raises `rules_version` (ADR-0060).
- About thirty thousand rows on the Windows 10 sample gain a name and a path, and the four `$UsnJrnl:$J` writes are left out as intended.
- The base reference is trusted as the record states it. A record that claims a base it does not belong to would move its events to that file; the extension entry kept in `details` shows where the write went.

## References

- ADR-0057: [Reconstruct the FILE Record Layout from the Log, and Place `$STANDARD_INFORMATION` by the Freed Record's Header](0057-reconstruct-the-file-record-layout-from-the-log.md)
- ADR-0060: [Rerun a Runner Whose Rules Version Changed](0060-rerun-a-runner-whose-rules-version-changed.md)
- ADR-0062: [Make `$LogFile` Events of Truncation, Named Streams, Hard Links and Attribute Creation](0062-make-events-of-truncation-streams-links-and-attribute-changes.md)
