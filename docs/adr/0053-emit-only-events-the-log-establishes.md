# ADR-0053: Emit Only `$LogFile` Events the Log Establishes, and Detect Tunneling by the Removed Name

- Status: Accepted
- Date: 2026-10-14
- Scope: `docs/design/10-normalized-schema.md` 10.6「eventの語彙」「anomaly」, `docs/design/12-open-issues.md`「NTFS Log Trackerの廃止」, `artifact_processor/runners/disk/logfile/events.py`

## Context

ADR-0052 introduced `LogFileEventsRunner` and kept NTFS Log Tracker until the in-house runner is shown to be at least as good. Chapter 12 made the first retirement criterion "every NTFS Log Tracker event row has a matching in-house row".

The first comparison on the LFS 2.0 sample (2026-10-14, `$LogFile` 67 MB) left three questions:

- **835 of NTFS Log Tracker's 15,445 event rows have no in-house counterpart** because the write they come from cannot be tied to an attribute. They are `0x07` / `0x09` records whose FILE record has no image in the log or the collected `$MFT` with a layout known to match at that LSN (682 `DATA_WRITE`, 153 `SI_TIME_UPDATE`). Chapter 10 says such a record is not an event. A first implementation that treated a write at the first attribute's position as `$STANDARD_INFORMATION` without an image was removed in code review as contrary to the design.
- **The in-house runner writes 51,856 rows that NTFS Log Tracker does not**: 36,892 `DATA_WRITE` against 3,353, and 24,183 `SI_TIME_UPDATE` against 6,753. Most are updates of the access time alone and `0x09` updates of the data runs.
- **`File System Tunneling` was flagged 389 times against NTFS Log Tracker's 95.** The rule then was "the creation time written is older than the event's `timestamp`". Most of the extra rows differ by less than a second, which is the order in which the creation time and the USN record are written, not tunneling.

Published material on how other tools decide these cases:

- NTFS Log Tracker's author described fixed offsets in 2013 slides. An operation at record offset 0x38 and attribute offset 0x20 modifies the MFT-modified time (slide 29). When the redo operation is Update Resident Value with a record offset above 0xF8 and an attribute offset above 0x18, the `$DATA` attribute is taken to start at 0xF8 in the MFT record (slide 35). Tunneling is reported when a created file's creation time differs from the MFT-modified time of its parent directory, and the slides add that "this method is not 100% guaranteed because OS creates and deletes dozens of file within 1 second" (slide 30). A creation whose creation time breaks the run of the surrounding creation events is also reported as tunneling (slide 57). The rules of the current version (v1.9) are not published.
- ntfslog (Rust) recognises `$STANDARD_INFORMATION` updates by position (the first attribute of a file record and the timestamps' offsets) and by plausible values (1980 to 2200), since an Update Resident Value carries no attribute type.
- Windows takes the creation time and the short and long names of a new file from a file that was recently deleted or renamed in the same directory under the same name. Entries are kept for 15 seconds unless the registry value `MaximumTunnelEntryAgeInSeconds` says otherwise. The value is absent by default. ReactOS, which reimplements this in `FsRtl`, uses the same 15-second default and compares names case-insensitively.

## Decision

**An `0x07` or `0x09` becomes an event only when an image with a known layout identifies its attribute. All events so identified are kept, including access-time-only updates. `File System Tunneling` requires the same name to have been removed from the same parent directory shortly before the creation.**

- A write with no such image is not an event. The log record stays in `logfile_records` with its offsets, so nothing is lost. The NTFS Log Tracker retirement criterion counts such rows as explained mismatches rather than as missing events.
- `SI_TIME_UPDATE` covers every change to the four `$STANDARD_INFORMATION` times, and `DATA_WRITE` covers every `0x09` on the unnamed `$DATA`. They are real operations, and readers narrow them with `event` and the `attr_*` values.
- `File System Tunneling` is set on a `FILE_CREATE` when an earlier event removed the same name (case-insensitive) from the same parent directory — a `FILE_DELETE` of that name, or a `RENAME` / `MOVE` away from it — with no creation of that name in between, when that removal can lie within 15 seconds before the creation (the creation's `timestamp` minus the removal's `timestamp_max` is at most 15 seconds, and only LSN order is used when either time is null), and when the creation time written is older than the creation's `timestamp`.

## Alternatives Considered

### A. Identify the attribute of an image-less write by fixed offsets, as NTFS Log Tracker's author describes

Rejected. The offsets hold only for one layout. A variable-length `$FILE_NAME` moves every later attribute, and an extension record has no `$STANDARD_INFORMATION` at all, so the same offsets can name a different attribute. Such a row would look exactly like an established one.

### B. Identify `$STANDARD_INFORMATION` by position and plausible time values, as ntfslog does

Rejected for the same reason. A plausible time is not proof of the attribute, and the position of the first attribute is not known without an image.

### C. Emit image-less writes with a column marking them as guessed

Rejected. It adds a column and a state that every reader must remember to filter on, to reproduce rows whose attribute cannot be shown. The records remain readable in `logfile_records`.

### D. Drop access-time-only updates, or also `0x09` updates that do not extend the file

Rejected. The rows are real operations, the row count (about 66,000 on the sample) is not a cost, and dropping them would add rules about what counts as noise. A reader can filter them out but cannot recover dropped rows.

### E. Require the creation time to be at least one second older than the event time

Rejected. The threshold has no basis in the mechanism, and a creation time tunnelled from a file created a moment earlier would be missed.

### F. Compare the creation time with the parent directory's MFT-modified time, as NTFS Log Tracker's author describes

Rejected. Its author describes it as not guaranteed, because many files are created and deleted within a second. The removal of the same name from the same directory is what tunneling actually requires.

### G. Leave the tunneling rule unchanged and let readers judge

Rejected. `anomaly` is a flag readers act on, and two thirds of the rows it marked could not be tunneling.

## Consequences

- The in-house runner will not match NTFS Log Tracker row for row. The retirement criterion in chapter 12 now accepts explained mismatches.
- `logfile_transactions` is several times larger than NTFS Log Tracker's output for the same log.
- A tunnelled creation is missed if the removal fell outside the log, or if `MaximumTunnelEntryAgeInSeconds` was raised above 15 and the removal is more than 15 seconds earlier.

## Revisit When

- A sample shows a large share of image-less writes whose attribute can be established in some other way that is valid for every layout.
- A case relies on tunneling under a non-default `MaximumTunnelEntryAgeInSeconds`.

## References

- [ADR-0052](0052-parse-logfile-in-house.md)
- `docs/design/10-normalized-schema.md` 10.6「eventの語彙」「anomaly」
- NTFS Log Tracker (FITALK slides, 2013-05-25), slides 29, 30, 35 and 57: https://www.slideshare.net/slideshow/130525-fitalk-ntfs-log-tracker-english/65592560
- ntfslog: https://github.com/Sootmark/ntfslog
- Windows File System Tunneling in Digital Forensics: https://mcsi-library.readthedocs.io/articles/2022/05/windows-file-system-tunneling-in-digital-forensics/windows-file-system-tunneling-in-digital-forensics.html
- Raymond Chen, "The apocryphal history of file system tunnelling" (2005-07-15): https://devblogs.microsoft.com/oldnewthing/20050715-14/?p=34923
- ReactOS `ntoskrnl/fsrtl/tunnel.c`: https://github.com/reactos/reactos/blob/master/ntoskrnl/fsrtl/tunnel.c
