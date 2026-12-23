# ADR-0236: Warn When Every Source a Query Reads Completed Without Rows

- Status: Accepted
- Date: 2026-12-05
- Scope: `docs/mcp/02-query-contract.md`「行を1件も出さなかったソース」, `docs/mcp/03-error-model.md`「警告コード」, `docs/mcp/07-tool-catalog.md`「取得系ツール」, `docs/design/14-quality-and-ops.md`「14.80」, `artifact_processor/mcp/read_scope.py`, `query_records.py`, `query_by_intent.py`, `summarize_records.py`

## Context

In a blind run on IR03 (2026-12-05), the investigator queried `mpfs_tasks` with several `task_path` and time conditions and with `count_only`, and got zero rows every time. It could not tell whether the host had no scheduled tasks, whether the tool could not read them, or whether its conditions were wrong, and it said so in its report.

The capability was in fact empty. MemProcFS completed and wrote `tasks.csv` with its header only, because the SOFTWARE hive in memory held 54 keys under `TaskCache\Tasks` and none under `TaskCache\Tree`. Volatility's `windows.registry.scheduled_tasks` read the same hive and could not name any task either. In the same case, seven `mpfs_amcache_*` capabilities, `mpfs_prefetch` and `mpfs_netdns` were also empty.

A query already warns when a source's last run did not complete (`W_QUERY_SOURCE_NOT_COMPLETED`, ADR-0050), so that zero rows from an interrupted run are not read as "no match". A run that completed with zero rows has no such mark. The only way to find out is `get_case_status`, and nothing in the query response suggests calling it.

The user decided on 2026-12-05 to add a general warning for this case and a note in the tool descriptions, without changing how runners write their output.

## Decision

1. **`query_records`, `query_by_intent` and `summarize_records` return `W_QUERY_SOURCE_EMPTY` when every source they read completed and produced no rows.** Two conditions must both hold. `query_by_intent` decides over all the capabilities it reads.
   - The entries considered are those of `W_QUERY_SOURCE_NOT_COMPLETED`: `runners[]` of `_meta.json` for the sources the query reads (after the default-source rule) in every registered host and artifact in scope. At least one entry exists, and every entry has `status: completed`, `record_count: 0` and `parent_record_count` of 0 or null.
   - The participating stores hold no row of the sources read (for pattern B, no parent row), checked without `where` or `from` / `to`. A store can keep rows while its `_meta.json` or the entry is missing (chapter 07「障害時の扱い」), and the query returns those rows; deciding from `_meta.json` alone would then tell the caller that conditions matching them return nothing.
2. **The condition does not depend on `where` or `from` / `to`.** It tells the caller that changing the conditions cannot help.
3. **The warning carries only the code.** It holds for every source read, so a list would repeat the scope; `get_case_status` gives each task's `record_count`, and for pattern B its `parent_record_count`.
4. **An artifact with no entry and no rows does not count.** An artifact whose analysis never started warns neither way, as before. One with no entry but with rows of the sources read prevents the warning through the second condition.
5. **The descriptions of the three tools say what the warning means, and that capabilities read from memory (`vol_`, `mpfs_`) do not return data that is no longer in memory, so the caller should check the disk artifacts.**

## Alternatives Considered

### Warn per source, with a list like `incomplete_sources[]`

Would also mark an empty source among non-empty ones. Rejected: when other sources return rows, the result is not zero, and the question the investigator could not answer does not arise. The list would add output to every such response, and `get_case_status` already gives the counts.

### Warn only when the response has zero rows

Closer to the symptom. Rejected: whether rows match depends on the conditions, so the warning would appear and disappear as the investigator changed them, and a zero produced by the conditions would be reported as an empty source unless the source counts were checked too. With the source counts checked, the row count adds nothing.

### Have the MemProcFS runner warn when a hive key it depends on is missing from memory

More specific. Rejected: it means guessing in the runner why a tool produced nothing, and runners report their tools' output as it is. The general warning plus the description covers every memory capability.

## Consequences

### Positive

- A zero from an empty source is told apart from a zero produced by the conditions, in the same response and with `count_only`.
- The investigator is pointed to the disk artifacts, which hold what memory lost.

### Negative

- Each reading already reads `_meta.json` for every registered artifact in scope; it now also looks at the counts of completed entries. When those counts are all zero, it also checks each participating store for one row of the sources read, without the query's conditions.
- An empty source among others that return rows is still marked nowhere but `get_case_status`.

## Revisit When

- Investigators need to know which of several sources was empty while others returned rows.
- Runners start writing a reason for an empty output, so that the warning could say why.

## References

- `docs/adr/0050-warn-on-sources-whose-last-run-did-not-complete.md`
- `docs/design/09-result-store.md`「\_meta.jsonスキーマ」
- `docs/mcp/02-query-contract.md`「最後の実行が完了していないソース」
