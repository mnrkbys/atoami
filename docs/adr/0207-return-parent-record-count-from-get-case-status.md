# ADR-0207: Return `parent_record_count` from `get_case_status` for Pattern-B Capabilities

- Status: Accepted
- Date: 2026-11-25
- Scope: `docs/mcp/07-tool-catalog.md`「`get_case_status`」, `docs/design/14-quality-and-ops.md` 14.57節

## Context

`get_case_status` returns, for each task, the `record_count` of `TaskResult`: the number of `records` rows the runner's `_source` holds (`docs/design/03-data-model.md` 3.4節). In a pattern-B capability (`docs/design/10-normalized-schema.md`「パターンB」), `records` is the child table, one row per time of a parent row, so `record_count` counts times. The number of parents (the things themselves) is kept in `_meta.json` as `runners[].parent_record_count` (`docs/design/09-result-store.md`) but was not returned. `query_records` reads the parents left-joined with their children, so, counted without row conditions over the runner's source in one store generation, it returns more rows than `record_count` whenever a parent has no time, and more than the parent count whenever a parent has two or more times. Conditions change this (a `from`/`to` range drops parents without a time), so the rows a read will return are counted with `count_only` under the same conditions.

The IR03 run with OpenCode (`ir03-qwen1`, 2026-11-25) read `mem_windows_registry_scheduled_tasks` as having 12 tasks and told its subagents to read all 12. The capability held 34 tasks, of which 6 carried the 12 times, and `query_records` returned 40 rows; a subagent reported the difference as an inconsistency. In IR03, all 66 pattern-B capabilities that hold rows show `record_count` different from their parent count (`registry_entries` 12,435 against 10,109, `ie_webcache_entries` 14,728 against 4,895, `prefetch_execution` 637 against 196).

## Decision

1. **A `completed` task of a pattern-B capability also carries `parent_record_count`**, taken from the runner's own entry in that capability's `_meta.json` `runners[]`. It is omitted for pattern-A capabilities, for tasks that are not `completed`, and when `_meta.json` is missing or unreadable, the runner has no entry, or the value is not a non-negative integer. `get_case_status` stays an error-free overview: none of these cases is an error.
2. **The value is read from `_meta.json` when `get_case_status` runs; `TaskResult` and `status.json` do not change.** `record_count` keeps its meaning.
3. **The description and chapter 07 state the three numbers**: `record_count` is the number of child (time) rows in a pattern-B capability, `parent_record_count` is the number of things, and the rows `query_records` returns can exceed either and are counted with `count_only` under the conditions of the read; chapter 07 also states that `status`/`record_count` and `parent_record_count` come from separately written files and need not belong to the same run.

## Alternatives Considered

- **Return the number of rows `query_records` would return.** This is the least ambiguous number for a caller planning its reads. Rejected: the left-joined row count is stored nowhere, so the merge would have to count it and `_meta.json` would gain a field that the scheduler's store checks would also have to verify; and `count_only` already answers it exactly for any filter.
- **Only explain in the description that `record_count` counts times.** The smallest change. Rejected: the caller would still have no way to learn how many things a capability holds short of reading every row.
- **Add `parent_record_count` to `TaskResult`.** It would sit beside `record_count` in `status.json`. Rejected: the runner's report, the differential skip that rebuilds a task from `_meta.json`, and the status reconstruction would all have to carry it, for a number `_meta.json` already holds per runner.

## Consequences

- A caller can tell the number of things from the number of times, and is told to count rows with `count_only`.
- `get_case_status` reads one `_meta.json` per completed pattern-B task. The files are small; IR03 has 66 such tasks.
- `parent_record_count` reflects `_meta.json`, and `status` reflects `status.json`; the two files are written at different points of a run (`docs/design/07-job-scheduler.md`), so a run that stops between them can leave them disagreeing. The value is a count for orientation, not a consistency guarantee.

## Revisit When

- `TaskResult` gains another per-runner count from `_meta.json`, at which point carrying them in `status.json` may be simpler than reading `_meta.json`.

## References

- `docs/mcp/07-tool-catalog.md`「`get_case_status`」
- `docs/mcp/02-query-contract.md`「パターンBの読み取り」
- `docs/design/09-result-store.md`「\_meta.jsonスキーマ」
- `docs/design/10-normalized-schema.md`「パターンB」
- ADR-0082, ADR-0173
