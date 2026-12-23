# ADR-0263: Always Return the Columns That Identify a Row

- Status: Accepted
- Date: 2026-12-17
- Scope: `docs/mcp/02-query-contract.md`「行を識別する列」, `docs/mcp/07-tool-catalog.md`, `docs/design/14-quality-and-ops.md`, `artifact_processor/mcp/query_records.py`, `artifact_processor/mcp/query_by_intent.py`

## Context

ADR-0262 keeps the columns that identify a row (`record_id`, `row_index`, `row_id` and the like) the caller's to write in a citation. Most of them are not in the default projection: of the 158 pattern-A capabilities with a public unique key, 150 have at least one identifying column outside `default_fields` (`row_index` in 104, `row_id` in 35), and a query that names its own `fields` drops them too. In the study of 26 `E_RECORD_INVALID` refusals, six were a `row_index` the investigator had not seen and the guesses that followed.

ADR-0262 listed returning these columns always among its alternatives and did not take it. The user chose it on 2026-12-17.

## Decision

1. `query_records` and `query_by_intent`, the two tools whose rows a `row` locator cites, always return the identifying columns of a pattern-A capability: its public unique key without the seven columns ADR-0262 lets a citation leave out. This follows what ADR-0187 does for `timestamp` and `time_kind` of a pattern-B row.
2. The set is derived from the unique key each `CapabilitySpec` declares. There is no second list per capability.
3. `query_records` appends the missing ones after the requested or default columns, in key order, and names them in `applied_fields`. `query_by_intent` appends them to the default projection of each row.
4. The result set, its total count, its order and the reading of a cursor do not change. The added values count toward the response size bound (ADR-0203) like any other, so a page that ends at the bound may hold fewer rows and end earlier. A long string value is cut like any other (ADR-0192).
5. The tool description and the skill stop telling the caller to query a row again for a missing column. They tell it to read a value that `_truncated` names in full before citing it, in parts over `value_offset` when one read cannot hold it, since a fragment does not match the stored value.

## Alternatives Considered

- **Add the identifying columns to every `default_fields`.** Rejected: a query that names `fields` would still drop them, which is how most of the refused citations were read.
- **Return the whole unique key, `source_file` included.** Rejected: the server fills those from the `_ref` (ADR-0262), and a path on every row costs far more than a row number.
- **Let the citation take the number from the `_ref`.** Rejected in ADR-0262: no value the caller read would then be compared with the row.

## Consequences

- With ADR-0262, up to 18 of the 26 refusals no longer occur (10 to 12 with ADR-0262 alone), and the two `hit` locators besides. This is an estimate from the logs; no run has measured it.
- A row of a pattern-A capability is one or two integers, or in a few capabilities some short strings, longer than the columns asked for. A response that reaches its size bound holds slightly fewer rows.
- A caller that asked for one column gets that column and the identifying ones.
- Ad-hoc results, registry ad-hoc queries, summaries and candidate lists are not cited by these columns and are unchanged.

## Revisit When

- A capability gets an identifying column whose values are long.
- Refusals for an unseen identifying column stay frequent in a later scored run.

## References

- ADR-0187 (time columns of a pattern-B row), ADR-0203 (response size bound), ADR-0262 (filled key columns)
- `docs/mcp/02-query-contract.md`「行を識別する列」
