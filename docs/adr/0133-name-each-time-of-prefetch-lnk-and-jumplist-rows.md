# ADR-0133: Name Each Time of Prefetch, LNK and Jump List Rows with `time_kind`, and Keep Equal Times Apart

- Status: Accepted
- Date: 2026-11-04
- Scope: `docs/design/10-normalized-schema.md`「パターンB」・10.4「prefetch_execution」・10.5「lnk_access」「jumplist_access」, `docs/design/14-quality-and-ops.md` 14.17・14.22, `docs/mcp/02-query-contract.md`, `docs/mcp/04-examples.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/schema.py`, `artifact_processor/runners/prefetch/`, `artifact_processor/runners/lnk/`, `artifact_processor/runners/jumplist/`, `artifact_processor/mcp/`

## Context

`prefetch_execution`, `lnk_access` and `jumplist_access` were the first pattern-B capabilities. Their child `records` carry only `action`, `timestamp` and `timestamp_unix_ms`. The capabilities added later under ADR-0073 and ADR-0082 (SRUM, UAL, `amcache_entries`, `shellbag_access`, the multi-time memory capabilities, the browser ones) also carry `time_kind`, the name of the column each time came from.

Without `time_kind` the three early capabilities lose which field a time came from:

- `jumplist_access` maps `TargetCreated`, the DestList `CreationTime` and `TrackerCreatedOn` all to `CREATE`, and both `TargetAccessed` and the DestList `LastModified` to `ACCESS`. The target file's creation time and the time the application first opened the target mean different things in an investigation, and the design text already says they differ, but no column tells them apart.
- `lnk_access` maps both `TargetCreated` and `TrackerCreatedOn` to `CREATE`.
- `prefetch_execution` does not tell `LastRun` from `PreviousRun0`–`PreviousRun6`.

To avoid duplicate warnings, the runners also dropped a time that repeated another time of the same row: PECmdRunner and SccaPrefetchRunner dropped repeated run times, and JLECmdRunner dropped repeated `(action, timestamp)` pairs. Once the repeat was dropped, nothing showed that two fields had held the same value.

JLECmdRunner also dropped every entry that had no time at all. The rule in 10章「パターンB」 is to store such a row as a parent alone, and MCP returns it as a row with a null time (ADR-0082). `lnk_access`, `prefetch_execution` and the later capabilities follow that rule.

The user chose to fix this first, out of a broader review of the early runners' columns, because it is the change that restores lost information with the smallest scope.

## Decision

1. The child `records` of the three capabilities carry `time_kind` (declared as `record_columns`, as for the later capabilities). `action` keeps its current mapping.
2. The `time_kind` values are fine-grained:
   - `prefetch_execution`: `last_run` and `previous_run_0`–`previous_run_6`. The number is the recorded position, and empty positions are skipped without renumbering the ones after them. SccaPrefetchRunner names the first time in the file `last_run` and the following ones `previous_run_0` onward, so both runners write the same values.
   - `lnk_access`: `target_created`, `target_modified`, `target_accessed`, `tracker_created_on` (the LECmd field names in snake_case).
   - `jumplist_access`: the same four, plus `destlist_creation_time` and `destlist_last_modified`. The DestList times take the `destlist_` prefix that the parent columns from the same structure already use (`destlist_path`, `destlist_hostname`), because the bare names `creation_time` and `last_modified` read as if they were times of the target or of the LNK.
3. The runners no longer drop equal times. A child event's identity is `(parent row, action, timestamp, time_kind)`, which is what `ChildTableRunner` already uses to detect duplicates; two fields holding the same value are two events.
4. JLECmdRunner stores an entry with no time as a parent row without children.

## Alternatives Considered

- **One coarse `time_kind` per source (`run` for every prefetch time).** Smaller vocabulary, but it throws away the order Windows records, which tells the most recent run from earlier ones without comparing values. The user chose the fine-grained names.
- **Keep dropping equal times.** The duplicate warning was the reason for dropping them, and `time_kind` removes that reason: the events are no longer equal. Keeping the drop would leave a row's children depending on whether two of its fields happened to agree.
- **Keep dropping Jump List entries with no time.** That keeps the row counts as they were, but such an entry still records a target, its application and its MRU position, and every other pattern-B capability stores it. The user chose to store it.
- **Add a child-table unique index on `(parent, time_kind)`.** No other pattern-B capability has one; `ChildTableRunner` already counts duplicate events by the same key, so an index would add nothing.

## Consequences

- PECmdRunner, SccaPrefetchRunner, LECmdRunner and JLECmdRunner raise `runner_version`, so existing cases rerun these runners on the next `run` (8章「Runner自身の版」).
- The child row counts grow where two fields of a row held the same value, and `jumplist_access` gains a parent row for each entry with no time.
- MCP returns `time_kind` for the three capabilities in the default projection and accepts it as a `summarize_records` axis, as for the other pattern-B capabilities.
- The broader review of the early runners' columns (row identity by source position, `details` contents, overloaded columns) is not decided here.

## Revisit When

- A Prefetch format records more than eight run times.
- JLECmd or LECmd changes the names or meaning of the time fields.

## References

- ADR-0073: Make Every Event Time of a SRUM or UAL Row a Child Row ([0073](0073-make-every-event-time-of-a-srum-or-ual-row-a-child-row.md))
- ADR-0082: Make Every Time of Amcache, ShellBag and Multi-Time Memory Rows a Child Row ([0082](0082-make-every-time-of-a-multi-time-row-a-child-row.md))
- ADR-0019: Keep Both Machine Identities a Jump List Records ([0019](0019-jumplist-two-machine-identities.md))
