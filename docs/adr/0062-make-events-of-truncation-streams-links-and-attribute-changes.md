# ADR-0062: Make `$LogFile` Events of Truncation, Named Streams, Hard Links and Attribute Creation

- Status: Accepted
- Date: 2026-10-15
- Scope: `docs/design/10-normalized-schema.md`「logfile_transactions」, `docs/design/14-quality-and-ops.md` LFR-072〜LFR-076, `artifact_processor/runners/disk/ntfs_logfile/events.py`

## Context

`logfile_transactions` made events from the creation, deletion and renaming of files, writes to the unnamed `$DATA`, and writes to `$STANDARD_INFORMATION`. Other operations in the log were left in `logfile_records` only: a size reduction (`0x0B`), the creation and deletion of named `$DATA` streams, of extra `$FILE_NAME` attributes (hard links), of `$EA`, `$REPARSE_POINT` and `$OBJECT_ID`, and of the `$TXF_DATA` and `$DSC` logged utility streams.

`$J` records most of these as reasons (`DataTruncation`, `StreamChange`, `HardLinkChange`, `EaChange`, `ReparsePointChange`, `ObjectIdChange`, `TransactedChange`), but not what changed: the stream name, the reparse tag and target, the EA names, the sizes before and after. It also cannot help once the journal is deleted or has wrapped.

On the two samples (Windows 10 / Windows 7) the log held:
- 648 / 340 size reductions, 645 / 332 of them on an unnamed `$DATA` whose layout could be confirmed. 621 / 252 truncated to zero, and only 2 / 3 of those files were deleted later in the log.
- 1 / 0 named stream creations. Writes to named `$DATA` were only to `$J` and `$SDS`.
- 0 / 58 hard link creations and 0 / 58 removals. All 58 creations had a `HardLinkChange` USN record for the same file.
- 30 / 0 `$EA` creations and 12 / 0 deletions, 3 / 0 reparse points (2 `Symlink`, 1 `AfUnix`), 0 / 22 object IDs, 0 / 7 `$TXF_DATA`, 4 / 0 `$DSC`.
- All `$TXF_DATA` and `$DSC` creations, and 1 of the 3 reparse points, were in the transaction that created the file.

## Decision

- Add `DATA_TRUNCATE`, `STREAM_CREATE`, `STREAM_DELETE`, `STREAM_WRITE`, `HARD_LINK_CREATE`, `HARD_LINK_DELETE`, `EA_CREATE`, `EA_DELETE`, `REPARSE_POINT_SET`, `REPARSE_POINT_DELETE`, `OBJECT_ID_CREATE`, `TXF_DATA_CREATE` and `STORAGE_CLASS_SET`. Each maps to the `action` that the matching USN reason maps to.
- **The runner reports what the log holds and does not filter it further.** A client of the store, an AI model or anything else, decides what is noise. A rule leaves an operation out only when the operation is not what the event says it is.
- **Columns for the values worth filtering on:** `stream_name`, `reparse_tag`, `size` and `old_size`. The EA names, the `$EA_INFORMATION` values, the reparse target names, the object ID and a hard link's four `$FILE_NAME` times go to `details`.
- **Attribute events read the attribute from the log record.** `0x05` and `0x06` carry the whole attribute, so the type and name come from the data and no layout is rebuilt. A size reduction and a named-stream write still need the confirmed layout, as `DATA_WRITE` does.
- **Attribute events are not suppressed in the creating or the deleting transaction.** The `FILE_CREATE` row does not show them, and the samples put every `$TXF_DATA` and `$DSC` there. NTFS deletes a file by freeing its record with `0x03`, not by dropping its attributes, so the attributes a deleted file had (its named streams, for one) get no event: the log holds no operation for them.
- **An attribute dropped and made again in one transaction is two events.** The dropped one carries what was there before (the previous reparse target, the previous EA names).
- **`$EA_INFORMATION` is folded into the `EA_*` event it pairs with.** It only summarizes `$EA` (packed size, count of EAs flagged NEED_EA, unpacked size) and was always created and dropped with it on the samples.
- **Only NTFS's own streams are left out, by file and stream name:** `$Secure:$SDS`, `$BadClus:$Bad`, `$Bitmap:$SRAT` (the storage reserve allocation table), and `$Extend\$UsnJrnl` `$J` and `$Max`. On the samples these covered every named-stream write except four to a `$J` on a file whose name could not be confirmed and one to a user's stream; `$SRAT` alone had 232 on Windows 10. Any other stream is reported, including another stream added to `$UsnJrnl`, a stream on another file under `$Extend`, and a user's stream whose name starts with `$`.
- **A hard link is a `$FILE_NAME` made or dropped without the other half of a rename in the same transaction**, including inside a transaction that creates or deletes the file (none did on the samples). `HARD_LINK_DELETE` removes a name, so it counts as a removal for `File System Tunneling` (ADR-0053).
- **Reparse tags are named like the rest of the in-house vocabulary.** The [MS-FSCC] name without `IO_REPARSE_TAG_`, in PascalCase, or hex for an unknown tag.

## Alternatives Considered

- **Leaving these to `$J`.** `$J` says that something changed but not what, and it does not survive deletion of the journal.
- **Suppressing attribute creation in the creating transaction, as `0x07` and `0x09` are.** That rule exists because the `FILE_CREATE` row already stands for the initial writes. Here it would hide every `$TXF_DATA` — the trace of transactional NTFS, which modern Windows rarely uses and which techniques such as process doppelgänging rely on — and every symbolic link made together with its file.
- **Leaving out every stream whose name starts with `$`, or every stream of the NTFS metadata files.** Either would hide a stream an attacker adds to `$UsnJrnl` or to another file under `$Extend`, and the first would also hide a user's stream named with a leading `$`.
- **Making `STREAM_DELETE` for the streams of a deleted file from the record rebuilt at the deletion.** The log holds no operation that drops them; the event would be inferred, not read.
- **Keeping the stream name and reparse tag in `details`.** The MCP layer cannot filter on JSON columns, and finding every `Zone.Identifier` or every symbolic link is the point of these events.
- **Leaving out `HARD_LINK_DELETE`.** It is decided by the same rule as the creation. Without it, a name removed by unlinking would be invisible to the tunneling check, unlike the same removal through `DeleteFile` of a single-name file.

## Consequences

- `LogFileEventsRunner` raises `rules_version` (ADR-0060), and existing cases rerun it once.
- The event count grows mostly by truncations (several hundred per sample). The other events are rare, and each one is worth a look.
- An attribute that is in the FILE record when it is created (`0x02`) never passes through `0x05`, so it gets no event. The `FILE_CREATE` row stands for it.

## Revisit When

- A store user asks for some of these events to be filtered because of their volume.
- Encryption (`$EFS`) or other logged utility streams are wanted as events.

## References

- ADR-0052: [Parse `$LogFile` In-House, with Events and Raw Records as Two Capabilities](0052-parse-logfile-in-house.md)
- ADR-0053: [Emit Only `$LogFile` Events the Log Establishes, and Detect Tunneling by the Removed Name](0053-emit-only-events-the-log-establishes.md)
- ADR-0060: [Rerun a Runner Whose Rules Version Changed](0060-rerun-a-runner-whose-rules-version-changed.md)
- ADR-0061: [Parse `$SDS` In-House, Store Each ACE as a Row, and Record Which Descriptor a Change Moved a File To](0061-parse-sds-in-house-and-store-each-ace-as-a-row.md)
- [MS-FSCC] 2.1.2.1 Reparse Tags
