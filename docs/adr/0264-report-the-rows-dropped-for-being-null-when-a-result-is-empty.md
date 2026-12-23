# ADR-0264: Report the Rows Dropped for Being Null When a Result Is Empty

- Status: Accepted
- Date: 2026-12-17
- Scope: `docs/mcp/02-query-contract.md`「レコード述語（`where`）」「nullの行が外れた0件」, `docs/mcp/03-error-model.md`「警告コード」, `docs/mcp/07-tool-catalog.md`「取得系ツール」, `docs/design/14-quality-and-ops.md`「14.92」, `artifact_processor/mcp/record_sql.py`, `query_records.py`, `summarize_records.py`, `envelopes.py`

## Context

In a blind run on IR04 (2026-12-16) every query for failed logons (event 4625) on the domain controller also filtered on `src_ip`. The 95 failures from the attacking host are NTLM network logons whose event carries `IpAddress: "-"`, so `src_ip` is correctly null and no comparison matches them. Two queries returned zero rows without a warning, and the report said that nothing identified the source or the account of the attempts. A null never matches a comparison (docs/mcp/08, three-valued logic as written), which is right, but the response does not show that the condition dropped rows for having no value.

Replaying the `where` queries of five IR04 runs, 22 of 99 empty results had a filtered column that was null on rows satisfying every other condition. Besides `src_ip`, one case was `amcache_file_entries.name`, null on all 136 rows of a Windows Server 2012 R2 host, where the program name is only in `full_path`.

The user decided on 2026-12-17 to report such rows on an empty result, and to state the general rule once in the tool description rather than note it column by column.

## Decision

1. **`query_records` (including `count_only`) and `summarize_records` return `W_QUERY_NULL_EXCLUDED` and a top-level `null_excluded[]` of `{field, rows}` when no row matches and, for some column of `where`, rows satisfy every other condition and are null in that column.** `rows` is their number. The key is present only with the warning, as `incomplete_sources` is.
2. **Each column is judged alone**, with all its operators removed together. Columns with `is_null` / `is_not_null` are not judged, and neither are `from` / `to` or `category`. A continuation cursor's empty page carries nothing; the body read with the start cursor of `count_only` does.
3. **Only an empty result carries it** (no row on a first page; for `summarize_records`, no matching row, not merely every group removed by `min_count`).
4. **The `where` description of `query_records` states the general rule**: a column is null where the source has no value, a null row matches no comparison including the negated ones, and replacing the column's condition with `is_null` shows those rows. `summarize_records` takes scalar equality only, so its description sends the caller to `query_records` with the same scope and `source`.

This is a note about the conditions of an empty result, like `W_QUERY_EXTENSION_DOT` (ADR-0243), not a claim about why it is empty. ADR-0236 stays: its warning states a fact about the sources that no condition changes.

## Alternatives Considered

### Warn with the column names only

One existence probe per column instead of a count. Rejected: a column null on 2 of 70 rows and one null on 9 of 10 would read alike.

### Warn only when the null share passes a threshold, or the column is null everywhere

Less noise. Rejected: no threshold has a ground. In the case above the column was null on 107 of 322 candidate rows (33%), so "null on every candidate row" would have missed it.

### Report on every result, not only an empty one

Would also reach queries that return other rows while dropping the ones sought; eleven such pages happened in the same run. Rejected: it adds a count per filtered column to every query and would appear on most filtered results, where it would be skipped over. The general rule in the description is what covers this.

### Promote the event's source host name to a column

`WorkstationName` would have shown the attacking host. It helps one kind of question, needs a schema change and a rerun, and does not help other columns. It is being studied separately.

### Name the columns that are often null in the descriptions

Rejected by the user: every column can be null, and a list of notes invites reading the unlisted ones as never null.

## Consequences

### Positive

- An empty result that dropped valueless rows says so, with their number, in the same response.

### Negative

- An empty result costs one count per judged column in each participating store (5 to 20 ms per probe on an 87,000-row event log). Non-empty results cost nothing.
- About one empty result in five carried it in the replay, some with only a few rows.
- A row that two comparisons both drop for being null is counted for neither column.
- A result that returns some rows while dropping null ones is not marked.

## Revisit When

- Investigators still take a partial result as complete where null rows were dropped.
- `get_adhoc_result` is read the same way.

## References

- `docs/adr/0236-warn-when-every-source-read-completed-without-rows.md`
- `docs/adr/0243-explain-an-empty-result.md`
- `docs/mcp/08-capability-query-profile.md`「演算子の語彙」
