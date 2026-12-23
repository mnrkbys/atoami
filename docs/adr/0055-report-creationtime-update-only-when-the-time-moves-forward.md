# ADR-0055: Report `CreationTime Update Event` Only When the Creation Time Moves Forward

- Status: Accepted
- Date: 2026-10-14
- Scope: `docs/design/10-normalized-schema.md` 10.6「anomaly」, `artifact_processor/runners/disk/logfile/events.py`

## Context

ADR-0054 put `CreationTime Update Event` above `Time Reversal Event`, on the premise that rewriting the creation time of an existing file is rare in normal use. The condition was any rewrite of the creation time.

Re-running both samples with that order disproved the premise:

- **Windows 7:** 806 rows became `CreationTime Update Event`, against 40 from NTFS Log Tracker. All 806 followed the file's own creation closely (median 0 seconds, at most 46.9 seconds). 783 of the 784 whole-field writes replaced the moment of copying with an older time, mostly installers restoring the source's times (Visual C++ runtimes, printer drivers, debugging tools).
- **Windows 10:** 443 rows, against 216 from NTFS Log Tracker.
- Because those rows now ranked first, `Time Reversal Event` almost disappeared (Windows 10: 234 to 7).
- NTFS Log Tracker's choice was consistent in both samples. It reports `CreationTime Update Event` when the creation time becomes newer and `Time Reversal Event` when it becomes older (Windows 7: 20 and 783, Windows 10: 216 and 227).

The user decided on 2026-10-14 to follow the direction rule.

## Decision

**`CreationTime Update Event` requires the new creation time to be newer than the value the undo holds. A rewrite to an older creation time is a `Time Reversal Event`.** The order of the table set by ADR-0054 is unchanged.

## Alternatives Considered

### A. Exclude a restore right after the file's own creation

Rejected. A write within 60 seconds of the creation that replaces the moment of creation looks the same whether an installer restores a source's times or an attacker drops a file and backdates it at once.

### B. Count only files that existed before the log begins

Rejected. It reads "existing file" literally but leaves almost nothing (Windows 7: 0, Windows 10: 2), and a file created and tampered with inside the log window would lose the label.

### C. Restore the order from before ADR-0054

Rejected. With the narrower condition the two labels rarely meet, and a forward-moving creation time remains the less common, more specific sign.

## Consequences

- Backdating a creation time, whether by an installer or by tampering, is reported as `Time Reversal Event`, as it was before ADR-0054.
- The in-house runner and NTFS Log Tracker agree on which of the two labels a creation-time rewrite gets.
- The premise stated in ADR-0054's Alternatives Considered (B) does not hold. Its decisions stand.

## Revisit When

- A case needs installer restores told apart from backdating within `Time Reversal Event`.

## References

- [ADR-0054](0054-cap-the-usn-bracket-and-rank-creationtime-update-first.md)
- [ADR-0053](0053-emit-only-events-the-log-establishes.md)
