# ADR-0059: Replay the Operations That Resize an Attribute, Anchor the `$MFT` Copy at Its Own LSN, and Recognize a Directory's Index Root by the Key's Parent

- Status: Accepted
- Date: 2026-10-14
- Scope: `docs/design/10-normalized-schema.md` 10.6「eventの語彙」, `artifact_processor/runners/disk/ntfs_logfile/layout.py`, `artifact_processor/runners/disk/ntfs_logfile/records.py`

## Context

ADR-0057 rebuilt the layout of a FILE record at a write by replaying the `0x05` / `0x06` records between a copy of the record and the write. It left an open issue in Chapter 12: a resident `$DATA` or a directory's `$INDEX_ROOT` can change size through other operations, which moves every attribute after it. Such writes then failed the landing check and were not events.

An analysis on 2026-10-14 counted the operations on FILE records in both samples:

| Operation | Changes the attribute's length | Windows 10 | Windows 7 |
| --- | --- | --- | --- |
| `0x07` UpdateResidentValue | when redo and undo lengths differ | 1,478 of 35,610 | 1,151 of 45,410 |
| `0x09` UpdateMappingPairs | when redo and undo lengths differ | 1,549 of 38,872 | 1,142 of 8,245 |
| `0x0C` / `0x0D` Add/DeleteIndexEntryRoot | always | 1,020 | 1,962 |
| `0x0B` SetNewAttributeSizes | never | 0 of 92,576 | 0 of 125,877 |

Findings:

- When the lengths differ, a `0x07` leaves the value ending right after the bytes it writes, and a `0x09` leaves the attribute ending right after the mapping pairs it writes. A `0x0C` adds the index entry its redo holds, and a `0x0D` removes the one its undo holds. Each generation was replayed from its `0x02` image to the end of the log, applying these rules along with `0x05` / `0x06`. The resulting attributes (type, length, residency) matched the collected `$MFT` in 350 of 357 generations on Windows 10 and 2,259 of 2,280 on Windows 7. With `0x05` / `0x06` alone, 156 and 1,861 matched. The 21 Windows 7 generations that did not match had `0x02` images without an end marker, so they could not be compared.
- The 7 Windows 10 mismatches were records the `$MFT` holds in an earlier state than the end of the log: the LSN in their FILE header (+0x08) precedes later operations, and the replay passes through exactly the `$MFT` state at that LSN. The `$MFT` is copied from a live volume before the log, so a record can lag behind it. ADR-0057 undid every operation after the write when it started from the `$MFT` copy, which is wrong for such a record. Adding the resize rules without fixing this lost 65 existing `DATA_WRITE` rows on Windows 10.
- Of the 1,443 `0x07` records on Windows 10 that declare data the log does not hold (flags 0x2/0x4), all change the length. The layout needs only the lengths, which the header declares. Refusing these records would leave 690 fewer `DATA_WRITE` rows than ADR-0057 produced.
- With both changes, every write that has a copy of its generation lands. Windows 10 gained 1,373 `DATA_WRITE` rows and Windows 7 gained 646, and no existing row was lost. For every new `0x09` row (1,357 and 645), the bytes the write replaces (its undo, or its redo when the record was taken back from the `$MFT`) equal the bytes at that position in the rebuilt record. The writes that still cannot be placed (620 and 919) all lack a copy of their generation.
- For a `0x0C` / `0x0D`, the parent reference in the `$FILE_NAME` key of the entry equaled the (entry, sequence) of the FILE record written in every record of both samples (1,020 and 1,962). This held both for the records whose `$INDEX_ROOT` named `$I30` could be placed and for the 37 and 57 records whose directory had no copy. Recognizing those 57 on Windows 7 confirmed 33 more files as base records, which added 20 `SI_TIME_UPDATE` rows and 4 `FILE_ATTRIBUTE_CHANGE` rows.

The user decided on 2026-10-14 to adopt the resize replay together with the `$MFT` anchor, and to replace the layout check for index roots with the parent check. With the parent check in place, replaying `0x0C` / `0x0D` no longer changed any row, and the user decided to leave them out.

## Decision

**Replay `0x07` / `0x09` records whose redo and undo lengths differ as size changes of the attribute at `record_offset`, using only the declared lengths. Anchor the `$MFT` copy at the LSN in its FILE header. Treat an index-root record as a directory's `$I30` when its key's parent reference is the written record.**

- `$MFT` copy: when the write precedes the record's LSN, undo the operations from the write up to that LSN. Otherwise, apply the operations after that LSN up to the write.
- The landing check of ADR-0057 stays: `record_offset` must be where an attribute starts, walking the lengths from the first attribute, and that attribute must have the expected type.
- `0x05` / `0x06` still need their data in the log, because they insert or remove a whole attribute.
- `0x0C` / `0x0D` are not replayed. They resize a directory's `$INDEX_ROOT`, but a directory has no unnamed `$DATA`, so no event is judged by the attributes after it. With the parent check below, replaying them changed no row in either sample.

## Alternatives Considered

### A. Replay the resizes but keep undoing every later operation from the `$MFT` copy

Rejected. It loses 65 existing rows on Windows 10 wherever the `$MFT` record lags behind the log.

### B. Require the data of a resizing `0x07` in the log

Rejected. The layout depends only on the lengths. Requiring the data leaves fewer rows than ADR-0057 produced, because a resident `$DATA` that grows without data and is then made nonresident stops the replay.

### C. Also replay `0x0C` / `0x0D`

Rejected. It keeps a directory's rebuilt layout right past its `$INDEX_ROOT`, but nothing reads that part, and it changed no row in either sample.

### D. Keep the layout check for index roots and use the key's parent only without a copy

Rejected. The parent check agreed with the layout check in every record that both could judge, and it needs no copy. Keeping both adds a code path without changing any result.

## Consequences

- `DATA_WRITE` grows by about 1,400 rows on Windows 10 and 650 on Windows 7, mostly `0x09` appends to files that grew after creation.
- Index-root records no longer need a copy of the directory's FILE record.
- A record that is not a directory's but whose key reads as a `$FILE_NAME` naming the written record as its parent would be taken as `$I30`. Only `$I30` indexes are keyed by `$FILE_NAME`.
- What still fails is a write with no copy of its generation in the log or the `$MFT`.

## Revisit When

- A sample shows a resize the rules misplace: a generation whose replay to its `$MFT` LSN does not match the `$MFT` record.
- A version of Windows logs the whole record in a deallocation's undo.

## References

- [ADR-0053](0053-emit-only-events-the-log-establishes.md)
- [ADR-0057](0057-reconstruct-the-file-record-layout-from-the-log.md)
