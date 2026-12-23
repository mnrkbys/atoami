# ADR-0056: Retire NTFS Log Tracker

- Status: Accepted
- Date: 2026-10-14
- Scope: `docs/design/10-normalized-schema.md` 10.6「logfile_transactions」, `docs/design/02-architecture.md`, `docs/design/05-configuration.md`, `docs/design/11-entrypoints.md`「`setup-tools`仕様」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/08-capability-query-profile.md`

## Context

ADR-0052 kept `NtfsLogTrackerRunner` beside `LogFileEventsRunner` until the in-house runner was shown to be at least as good on the same samples. Chapter 12 set the conditions: one LFS 2.0 sample and one LFS 1.1 sample. On each, every NTFS Log Tracker event row must have a matching row or an explained reason for having none (ADR-0053), the rows only the in-house runner writes must be explained, and the in-house runner's fill rates must be at least NTFS Log Tracker's.

The comparison finished on 2026-10-14:

| | LFS 2.0 (Windows 10, `$LogFile` 67 MB) | LFS 1.1 (Windows 7, `$LogFile` 64 MB) |
| --- | --- | --- |
| NTFS Log Tracker event rows | 15,445 | 17,855 |
| Same LSN and same `event` | 14,508 | 14,805 |
| Same transaction, other LSN | 63 | 561 |
| Unmatched, explained | writes with no image of known layout (ADR-0053); writes to a file created in the same transaction, which belong to the creation | mostly writes to a file created in the same transaction (2,163); the rest have no image |
| `path` filled (NTFS Log Tracker) | 98.3% (78.9%) | 99.0% (78.1%) |
| `timestamp` filled (NTFS Log Tracker) | 100% (50.8%) | 100% (76.9%) |
| `mft_entry` / `sequence` filled | 100% / 100% | 100% / 100% |

Every `anomaly` that NTFS Log Tracker alone reported had a known reason: a write with no image, a write inside the creating transaction, or one tunneling report whose removal was twelve days earlier. The LFS 1.1 sample also exposed the 44-byte Open Attribute Table entry, which was fixed. NTFS Log Tracker's `EventTime` takes the `$STANDARD_INFORMATION` value the log writes: on the Windows 7 sample, 4,074 events from 2019 carried times from 2009 or 2016.

The user decided on 2026-10-14 to retire NTFS Log Tracker.

## Decision

**Remove `NtfsLogTrackerRunner` and everything that exists only for it.** `LogFileEventsRunner` is the only runner of `logfile_transactions`.

The following are removed:

- the runner and its registration
- the `setup-tools` handler, its lock entry and its source settings
- `tools.ntfs_log_tracker` and the `ntfs_log_tracker` block in `config.yaml`
- the `logfile_transactions` columns used only by NTFS Log Tracker (`detail`, `redo_operation`, `name_is_guessed`, `target_vcn`, `mft_cluster_index`)
- the `ntfs_log_tracker` value of `path_source` and `timestamp_source`
- the chapter 12 items on its suspicious-behavior detection and its retirement

## Alternatives Considered

### A. Keep it until image-less writes are studied further

Rejected. Whether the collected `$MFT` can identify more image-less writes is an improvement to the in-house runner. NTFS Log Tracker's output for those rows rests on fixed offsets (ADR-0053), so keeping it would not make them better established.

### B. Keep it for its suspicious-behavior detection

Rejected. The signatures are stored obfuscated, the results are not imported by any capability, and they were off by default. Timestamp tampering and tunneling are covered by `anomaly`.

## Consequences

- `logfile_transactions` returns one row per operation on every platform. `_source` no longer separates two runners.
- No compatibility is kept for cases analyzed before the retirement, since the project has not been released. Such a case is reanalyzed with `reanalyze` if needed.
- The NTFS Log Tracker outputs kept with the samples remain the reference for acceptance check LFR-030.

## Revisit When

- A sample shows events NTFS Log Tracker finds and the in-house runner cannot explain.

## References

- [ADR-0052](0052-parse-logfile-in-house.md)
- [ADR-0053](0053-emit-only-events-the-log-establishes.md)
- [ADR-0054](0054-cap-the-usn-bracket-and-rank-creationtime-update-first.md)
- [ADR-0055](0055-report-creationtime-update-only-when-the-time-moves-forward.md)
