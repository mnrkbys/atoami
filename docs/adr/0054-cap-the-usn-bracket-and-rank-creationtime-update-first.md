# ADR-0054: Leave a `$LogFile` Event Untimed When Its USN Bracket Exceeds an Hour, and Rank `CreationTime Update Event` First

- Status: Accepted
- Date: 2026-10-14
- Scope: `docs/design/10-normalized-schema.md` 10.6「イベントの時刻」「anomaly」, `artifact_processor/runners/disk/logfile/events.py`

## Context

ADR-0052 dates a `$LogFile` event with the time of the nearest USN record before it (the lower bound) and puts the nearest one after it in `timestamp_max`. It also gives one `anomaly` value per row, chosen by the order of the table in chapter 10, which put `Time Reversal Event` above `CreationTime Update Event`.

The LFS 1.1 sample (Windows 7, 2026-10-14) showed two problems with this:

- **The bracket was up to about 127 days wide.** The median was 0.016 seconds and the 99th percentile 51 seconds, but five brackets spanned more than ten minutes where the USN records stop for a long time, for example while the machine was off. A timeline sorted by `timestamp` would put such an event up to 127 days before it happened.
- **20 rows met both anomaly conditions.** NTFS Log Tracker reported them as `CreationTime Update Event`, while the in-house runner reported `Time Reversal Event`. The sample had 2,449 `Time Reversal Event` rows, most of them from extracting or copying files, which set the modified time back to the source's time.

The user decided both on 2026-10-14.

## Decision

**When the USN bracket around an event is wider than one hour, leave the event untimed (`timestamp_source = none`) and keep the two bounds in `details.bracket_min` / `details.bracket_max`. When a row meets both conditions, report `CreationTime Update Event` rather than `Time Reversal Event`.**

## Alternatives Considered

### A. Keep the lower bound however wide the bracket is, and show `timestamp_max` in the default projection

Rejected. A reader would see the width, but sorting by time would still put the event months away from where it happened.

### B. Keep `Time Reversal Event` first

Rejected. Rewriting the creation time of an existing file is rare in normal use and is the stronger sign of tampering. A modified time that goes backwards is common, so a `CreationTime Update Event` hidden behind it would be lost among them.

## Consequences

- A few events per sample lose their time. They keep their LSN order and their bounds in `details`.
- The one-hour limit is a fixed value with no setting.
- The in-house runner and NTFS Log Tracker report the same `anomaly` for rows that meet both conditions.

## Revisit When

- A case needs events dated inside long gaps between USN records.
- Another heuristic is added to `anomaly` and the order of the table has to be chosen again.

## References

- [ADR-0052](0052-parse-logfile-in-house.md)
- [ADR-0053](0053-emit-only-events-the-log-establishes.md)
