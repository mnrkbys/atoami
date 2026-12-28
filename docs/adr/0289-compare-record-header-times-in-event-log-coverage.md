# ADR-0289: Compare Record Header Times in Event Log Coverage

- Status: Accepted
- Date: 2026-12-28
- Scope: `docs/design/10-normalized-schema.md`「event_log_coverage」, `docs/design/08-runner-contract.md`「event_log_coverage（EvtxLogCoverageRunner）」

## Context

Each EVTX record has a write time in its header besides `TimeCreated` in its body. An edit of one of the two leaves them apart. Hayabusa 4.6.0 added `dfir-timeline --timestamp-check`, which marks rows whose two times differ by a second or more; it was left out of the upgrade ([ADR-0281](0281-require-hayabusa-4-6-and-keep-its-sacl-rules-enabled.md)).

Measured:

- IR04 (two hosts, 126,259 records) has no gap of a second or more, although its clocks were corrected.
- On one everyday Windows PC, no record of System (41,768) or Application (31,380), exported with `wevtutil epl`, differed by 1 ms or more. Every header record number differed from `EventRecordID` there.
- 25% of 47,699 records of public attack samples differ, often by seconds to minutes; the cause is not known.
- Copies of one record with only the body time or only the header time moved by a day are found; with both moved they are not.

## Decision

**`event_log_coverage` compares the header time and `TimeCreated` of every record of a file** and holds the number compared, the number at least one second apart, the largest gap and up to 100 examples.

**Records are paired by the header record number**, printed by `evtx_dump -o json --no-indent` before each record and read with the time from the chunks. A number that could name two records is not compared. The Runner's version goes to 2, so that completed tasks run again.

**Records are also counted against the chunks by the header record number.** The ranges a chunk header states are of those numbers. Counted by `EventRecordID`, as before, 585 of 586 sample files whose two numbers differ (exported or edited logs) could not be counted and became `partial` although nothing was missing; by the header number all 586 can. Record number gaps, duplicates and time reversals still compare `EventRecordID`, which an export keeps.

**It makes no judgment.** A gap does not show tampering, and no gap does not show that times are right.

## Alternatives Considered

### `--timestamp-check` of Hayabusa

Rejected. It marks only the records a rule matches: 2,239 of 126,259 on IR04. It would also hold the same fact in a second place.

### Check chunk CRC32 values

Not built now. It would find an edit that leaves the checksum as it was, but not one that recomputes it, and how often healthy, damaged or unclosed logs fail it has not been measured.

### Nothing

Rejected. The comparison costs one more read of the chunk headers and records, and finds an edit of either time alone.

## Consequences

- An edit of both times, and records written while the clock was wrong, are not found.
- Some logs show gaps in many records without tampering; the investigation guide has the share and the direction of the gaps checked first.
- Record recovery is not used, so carved records are not compared.

## Revisit When

The cause of the gaps in healthy exports or forwarded logs becomes known, or a sample of forwarded events is available.

## References

- [ADR-0284](0284-report-what-each-event-log-file-covers.md)
- [ADR-0281](0281-require-hayabusa-4-6-and-keep-its-sacl-rules-enabled.md)
