# ADR-0284: Report Each Event Log File as Observed Facts

- Status: Accepted
- Date: 2026-12-27
- Scope: `docs/design/10-normalized-schema.md`「event_log_files」, `docs/design/08-runner-contract.md`「event_log_files（EvtxLogFilesRunner）」

## Context

No rows in a period can be read as "nothing happened" when the log simply does not cover it. `event_timeline` cannot show this: an empty log and a log that was not read both leave no row, and its first and last times do not say whether records are missing between them.

## Decision

**A Capability `event_log_files` holds one row per `.evtx` file: what was read of it, and mechanical comparisons of record numbers and times.** It makes no judgment such as overwritten, cleared, or continuous.

**A Runner of its own runs `evtx_dump` on each file again** and reuses the chunk scan of `evtx_dump.records`.

**Existing tools are not adopted.** Hayabusa 4.6.0 `log-metrics` gives the count, the first and last time, computers, channels, providers and size of each file that has records; it gives no record numbers, gaps or reversals and omits empty files. EvtxECmd 2026.12.0 prints a warning for a time that goes backwards and the dirty flag to the console, and no record number range or gap in a form to read.

## Alternatives Considered

### Judge in the query or in the Runner

Rejected. A first record number above 1 has several causes, and a stated conclusion would be read as evidence. The facts let the investigator's skill say what it can.

### Derive the rows from `event_timeline`

Rejected. Empty and unreadable files leave no row there, and one Capability would depend on another having run.

### Report quiet periods of a channel while other logs continue

Left out. On IR04, channels with 50 or more rows had 47 and 36 quiet periods of an hour or more on two hosts, and the four high-volume logs had none, so the value does not tell a loss from an idle component.

### Collect the channel settings (maximum size, retention)

Left out. They may help investigate why old records are gone, but do not show whether they are.

## Consequences

- Each analysis reads the event logs one more time: 1.7 seconds for 101 MB and 126,259 records on IR04.
- A missing record number is not by itself a gap in time, and the descriptions say so.
- Record numbers are compared per channel of a file, not per computer name: a renamed computer leaves several names in one log and the numbers continue. Files where two computers share a number are not compared.
- A first record number above 1 does not tell a cleared log from a wrapped one: `EventRecordID` continued after both kinds of clearing and after wrapping on a `windows-2025` runner. The descriptions and the investigation guide say so.

## Revisit When

A tool gives the same facts in a readable form, or other logs (USN journal, text logs) need the same report.

## References

- [ADR-0185](0185-read-evtx-prefetch-and-registry-keys-from-memory-files.md)
- [ADR-0256](0256-accept-evtx-dump-exit-3-as-a-partial-read.md)
