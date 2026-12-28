# ADR-0284: Report What Each Event Log File Covers

- Status: Accepted
- Date: 2026-12-27
- Scope: `docs/design/10-normalized-schema.md`「event_log_coverage」, `docs/design/08-runner-contract.md`「event_log_coverage（EvtxLogCoverageRunner）」

## Context

No rows in a period can be read as "nothing happened" when the log simply does not cover it. `event_timeline` cannot show this: an empty log and a log that was not read both leave no row, and its first and last times do not say whether records are missing between them.

Record numbers had no gap in 151 logs (about 470,000 records) of one everyday Windows PC, nor on IR04. Time reversals are common and small: on IR04 75 of 129 were 1 second or less, none between 1 and 2 seconds and 54 over 2 seconds; on the PC 314 of 333 were 1 second or less (150 logs, Security excluded).

## Decision

**A Capability `event_log_coverage` holds one row per `.evtx` file: what was read of it, and mechanical comparisons of record numbers and times.** It makes no judgment such as overwritten, cleared, tampered, or continuous. Its name says what a log covers; it is not the `coverage` of a source (what it returns) or of an ad-hoc result (how much of the input the tool read).

**Missing and duplicate record numbers are the main clue to lost records.**

**Intervals between records are reported as statistics:** the median, 95th and 99th percentile (nearest rank) and the single longest interval with its ends, in time order over the whole file. No list, count over a threshold, or flag.

**A Runner of its own runs `evtx_dump` on each file again** and reuses the chunk scan of `evtx_dump.records`.

**Existing tools are not adopted.** Hayabusa 4.6.0 `log-metrics` gives the count, the first and last time, computers, channels, providers and size of each file that has records; it gives no record numbers, gaps or reversals and omits empty files. EvtxECmd 2026.12.0 prints a warning for a time that goes backwards and the dirty flag to the console, and no record number range or gap in a form to read.

## Alternatives Considered

### Judge in the query or in the Runner

Rejected. A first record number above 1 has several causes, and a stated conclusion would be read as evidence. The facts let the investigator's skill say what it can.

### List the longest intervals, or flag those over a threshold

Rejected. In a test that removed 30 minutes of records, the hole was among the 20 longest intervals of System, Application and Defender logs in 0 to 2% of the trials; in a Security log of about two days and eight hours, a hole of 30 minutes or more was nearly always the longest. Statistics and the longest interval are enough.

Artifact-Engine's truncation check looks only at the Security, System, Application, Sysmon and Defender logs for a blank of two days or more. A fixed threshold is a judgment, and its license is non-commercial; no code is taken from it.

### Intervals per channel or per computer

Rejected. A renamed computer would split one log and lengthen its intervals. The row says how many channels and computers it mixes.

### Derive the rows from `event_timeline`

Rejected. Empty and unreadable files leave no row there, and one Capability would depend on another having run.

### Report quiet periods of a channel while other logs continue

Left out. On IR04, channels with 50 or more rows had 47 and 36 quiet periods of an hour or more on two hosts, and the four high-volume logs had none, so the value does not tell a loss from an idle component.

### Collect the channel settings (maximum size, retention)

Left out. `registry_entries` already says whether each channel is enabled; maximum size and retention may help investigate why old records are gone, but do not show whether they are.

### Exclude sleep and shutdown from intervals, or look for renumbered records

Not built now. For renumbering, the number in the record header cannot simply be compared with `EventRecordID`: the two differed by 3,133 in a healthy System log.

## Consequences

- Each analysis reads the event logs one more time. A prototype without the temporary SQLite and the interval statistics took 1.7 seconds for 101 MB and 126,259 records on IR04; the implementation is to be measured again.
- A missing record number is not by itself a gap in time, and the descriptions say so.
- No gap in the numbers does not show that nothing was removed: stopping only the logging writes no record and takes no number, and records may be renumbered. The investigation guide says so.
- A long interval also comes from a powered-off, sleeping or unused machine; the guide has it checked against the power records.
- Record numbers are compared per channel of a file, not per computer name: a renamed computer leaves several names in one log and the numbers continue. Files where two computers share a number are not compared.
- A first record number above 1 does not tell a cleared log from a wrapped one: `EventRecordID` continued after both kinds of clearing and after wrapping on a `windows-2025` runner. The descriptions and the investigation guide say so.

## Revisit When

A tool gives the same facts in a readable form, or other logs (USN journal, text logs) need the same report.

## References

- [ADR-0185](0185-read-evtx-prefetch-and-registry-keys-from-memory-files.md)
- [ADR-0256](0256-accept-evtx-dump-exit-3-as-a-partial-read.md)
