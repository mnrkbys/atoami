# ADR-0057: Reconstruct the FILE Record Layout from the Log, and Place `$STANDARD_INFORMATION` by the Freed Record's Header

- Status: Accepted
- Date: 2026-10-14
- Scope: `docs/design/10-normalized-schema.md` 10.6「eventの語彙」, `artifact_processor/runners/disk/ntfs_logfile/records.py`, `artifact_processor/runners/disk/ntfs_logfile/events.py`

## Context

ADR-0053 made an `0x07` or `0x09` an event only when an image of the FILE record with a known layout identified its attribute. An image counted only if no operation that changes the layout came between it and the write. The user asked whether the collected `$MFT` could establish more of these writes. An analysis on 2026-10-14 split the writes NTFS Log Tracker reported but the in-house runner did not (Windows 10: 876, Windows 7: 2,485) as follows:

| | Windows 10 | Windows 7 |
| --- | --- | --- |
| An image exists, but a `0x05` / `0x06` lies between it and the write, mostly the short name added right after creation | 647 | 2,254 |
| No image of the same generation exists in the log or the collected `$MFT` | 189 (188 `$STANDARD_INFORMATION`) | 231 (230 `$STANDARD_INFORMATION`) |
| NTFS Log Tracker's error: writes to `$EA_INFORMATION` / `$EA` reported as resident data | 39 | 0 |

Findings:

- Applying the `0x05` / `0x06` records to the image in LSN order reconstructs the layout at the write. Starting from the `$MFT` image, the later operations are undone in reverse order. In every one of the 647 and 2,254 writes, the reconstructed `record_offset` landed on the header of an unnamed `$DATA` attribute of the expected residency.
- Chapter 10 assumed that the undo of a deallocation (`0x03`) holds the whole old record. In both samples, every such undo held only the first 24 bytes of the FILE header (2,446 and 1,509 records). Those bytes still carry the generation's sequence number and the offset of its first attribute.
- That header cannot tell a base record from an extension record, whose first attribute is not `$STANDARD_INFORMATION`. Index entries point only to base records, though. For every `$STANDARD_INFORMATION` write placed by the header (Windows 10: 442 writes in 90 files, Windows 7: 620 writes in 86 files), the log held an index entry that names the same entry and sequence as a child. Of 1,906 creation images on Windows 10, 8 were extension records, and no `0x07` targeted any of them.

The user decided on 2026-10-14 to adopt both.

## Decision

**Establish the layout at a write by applying the log's `0x05` / `0x06` records to an image of the same generation. Treat a write at the first attribute's offset in the freed record's header as `$STANDARD_INFORMATION` when an index entry in the log shows that the entry and sequence belong to a base record.**

- The layout is accepted only if `record_offset` lands on the header of an attribute of the expected type. Otherwise the write is not an event, as in ADR-0053.
- ADR-0053's rule stands for writes whose layout still cannot be established.

## Alternatives Considered

### A. Reconstruct the layout only

Rejected. It leaves the `$STANDARD_INFORMATION` writes of files whose only trace is the freed header, which on Windows 7 hid 20 `CreationTime Update Event` rows and 20 `Time Reversal Event` rows.

### B. Use the freed header without confirming a base record

Rejected. An extension record would turn a write to its first attribute into a time update. The index-entry check costs nothing in these samples and removes that case.

## Consequences

- Nearly all of NTFS Log Tracker's event rows have a counterpart, apart from its own errors. `DATA_WRITE` grows by about 3,100 rows on Windows 10 and 5,100 on Windows 7, mostly `0x09` appends.
- A `0x09` that changes an attribute's length moves later attributes without a `0x05` / `0x06`. The landing check rejects a write that this misplaces, rather than misreading it.
- A file whose name was never touched within the log has no index entry there, so its `$STANDARD_INFORMATION` writes still need an image.

## Revisit When

- A sample shows writes whose reconstructed layout fails the landing check in numbers.
- A version of Windows logs the whole record in a deallocation's undo.

## References

- [ADR-0053](0053-emit-only-events-the-log-establishes.md)
- [ADR-0056](0056-retire-ntfs-log-tracker.md)
