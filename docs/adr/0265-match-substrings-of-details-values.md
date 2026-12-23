# ADR-0265: Match Substrings of the Values in `details`

- Status: Accepted
- Date: 2026-12-17
- Scope: `docs/mcp/02-query-contract.md`「`details`の値への部分一致」, `docs/mcp/08-capability-query-profile.md`「`filterable`」, `docs/mcp/07-tool-catalog.md`「`query_records`」, `docs/design/14-quality-and-ops.md`「14.93」, `artifact_processor/mcp/record_sql.py`, `query_profile.py`, `query_records.py`

## Context

`where` refuses every operator on a JSON column (docs/mcp/08): a condition naming a key would return zero rows for a misspelled key without saying so, and the key sets of `details` differ by source tool. The policy was to promote a field to a column when it has to be filtered.

In the logs of the blind and chat runs, the request that recurred was not a condition on one field. Eleven runs put `contains` with a list of indicators (file names, addresses, domain names, tool names) on `details` of `event_timeline` or `registry_entries`, without knowing which field of which event holds them, and were refused. Promotion cannot serve that: there is no one field to promote.

The user decided on 2026-12-17 to accept a substring match on the values of `details`.

## Decision

1. **`query_records` accepts `contains` and `not_contains` on `details`**, with the operand and case folding of text columns, and `is_null` / `is_not_null` so that the rows ADR-0264 reports can be read.
2. **Only values are compared, after decoding the JSON.** In decodable JSON, keys never match. Values at any depth are compared one by one; numbers and booleans by their JSON spelling, `null` values never. A column that does not decode is compared as the one unparsed string, so text shaped like a key can match there. Only a SQL NULL is null for `is_null` and for ADR-0264's count: a JSON `null`, `{}` and `[]` are documents without values.
3. **No key can be named.** The reason for refusing JSON conditions (a misspelled key returning nothing) does not apply to a match over all values.
4. **No bound of its own.** The match parses `details` of the rows the other conditions leave. All 86,616 rows of the IR04 domain controller's `event_timeline` took 0.29 s.
5. `_partition` and array columns stay refused, and `summarize_records` is unchanged: its `where` takes exact equality only and `group_by` takes no JSON column.

## Alternatives Considered

### Match the stored JSON text

`LIKE` on the column, with no parsing. Rejected: a key name matches (`IpAddress` would match every logon), a backslash is stored doubled so a Windows path does not match as written, and escaped characters do not match.

### A raw-text prefilter before parsing

Ten times faster on the measured stores, but correct only for needles that JSON never escapes. Rejected while the plain match costs well under a second on the stores at hand.

### Promote terminal names to a column (`src_host`)

The name of the calling machine is `WorkstationName` in 4624 and 4625, `Workstation` in 4776, `ClientName` in 4778 and 4779, and differs again in other channels; Hayabusa's `default_details.txt` keeps a hand-written table mapping them to one abbreviation. A column would serve equality and grouping, which this decision does not, and needs that table, a schema change and a rerun. It remains a candidate and does not conflict with this one.

### Conditions on a JSON path

`details.EventData.LogonType`, also in `group_by`. It serves the grouping requests, but the caller has to know the shape each source tool writes, `list_capabilities` cannot enumerate the paths, and a misspelled path returns nothing. Rejected for now (docs/design/12).

## Consequences

- An indicator can be searched across events in one query, still scoped by `channel`, `event_id` and time.
- The values are evidence-derived, as the rows already are.
- A very large store pays a full parse when nothing else narrows the query.

## Revisit When

- A query on `details` alone takes long enough to matter on a real store: add the prefilter for needles that need no escaping, or a bound.
- Grouping or exact matching on particular fields is asked for again: promote those fields.

## References

- [ADR-0264](0264-report-the-rows-dropped-for-being-null-when-a-result-is-empty.md)
- [ADR-0250](0250-promote-a-plugins-main-name-to-a-filterable-registry-column.md)
- docs/design/12-open-issues.md「`details`の中の値による絞り込みと集計」
