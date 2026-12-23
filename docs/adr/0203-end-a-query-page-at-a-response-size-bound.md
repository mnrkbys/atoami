# ADR-0203: End a Page of `query_records`, `query_by_intent` and `get_adhoc_result` at a Bound on the Response's Size

- Status: Accepted
- Date: 2026-11-25
- Scope: `docs/mcp/02-query-contract.md`「コンテキスト予算」, `docs/mcp/03-error-model.md`, `docs/mcp/06-evidence-access.md`「結果の取得（`get_adhoc_result`）」, `docs/mcp/07-tool-catalog.md`, `docs/design/05-configuration.md`, `docs/design/14-quality-and-ops.md`

## Context

In the IR03 run `ir03-guide14` (2026-11-24, after ADR-0201), the investigator called `query_by_intent` with `intent: program_execution`, `limit: 100` (the maximum) and `max_value_chars: 200`. The response was 59,241 characters and Claude Code refused it as over its limit on a tool result (25,000 tokens by default), so the investigator read none of it.

Reproduced on the same case (61,696 characters, 73 `registry_entries` and 27 `prefetch_execution` rows), the rows average 617 characters. No single value is long: `max_value_chars` was 200, and ADR-0192 had already bounded every string. The size comes from the number of rows times their width. Of the `record` characters, `_ref` is 22%, `_source` 11%, `key_path` 11%, `timestamp` and `time_kind` 13%, `_artifact_id` and `_host_id` 9%. Removing `_ref` and `_source` entirely would still leave about 41,000 characters.

The tools bound a page by `limit` (20 by default, 100 at most) and each string by `max_value_chars` (ADR-0192). ADR-0192 states that this does not guarantee that a page fits a client, and leaves the rest to the caller (lower `limit`, narrow `fields`). The caller asked for the maximum `limit` and had no way to know beforehand that 100 rows of this intent would not fit; `query_by_intent` does not accept `fields`. How wide a row is depends on the capability, the columns and the values, so no `limit` is safe for every query.

## Decision

1. **`query_records`, `query_by_intent` and `get_adhoc_result` end a page before the response exceeds `mcp.query.max_response_chars` characters (default 40,000).** The size is that of the response the server returns: the JSON text of the whole successful result (the TextContent, which carries the same JSON as `structuredContent`), in Unicode code points. The candidates are the rows the page would hold without the bound (up to `limit`; in `get_adhoc_result`, the matches found within the 100,000 stored rows one call reads). The page holds the most candidates, in order from the first, for which the response stays within the bound, each count measured as the response it would be: leaving a candidate out adds a `next_cursor` and `W_QUERY_PAGE_SIZE_LIMITED`, so a shorter page can be the longer response.
2. **A page with candidates holds at least one,** so that paging makes progress. When no count of candidates gives a response within the bound, whether because of the rows or because of the rest of the envelope (`warnings`, `incomplete_sources[]`, `coverage`), one row is returned and the response exceeds the bound. A response with no candidates (an empty result, or a `get_adhoc_result` scan window without a match) is returned as it is.
3. **A page that left a candidate out carries `W_QUERY_PAGE_SIZE_LIMITED` and a `next_cursor` to the row after its last returned row,** in the same form as one that ended at `limit`. In `get_adhoc_result` that cursor resumes at the stored row after the last returned one, so the left-out matches are read again; a page that left none out keeps the scan-position cursor it has today. A page with fewer than `limit` rows may therefore still have a continuation; `next_cursor: null` remains the only sign that the result is complete. A page that returned all its candidates, including a single candidate over the bound, is the response it would be without the bound and carries no warning. `page.limit` still echoes the requested `limit`.
4. **The bound changes neither the result set nor its order,** so cursors do not bind it, as `limit` and `max_value_chars` are not bound. Fetching a page again with another `max_value_chars` (ADR-0192, Decision 5) returns the same rows from the same place in the same order, but the page may end earlier or later: a longer value takes more room, while a value that now fits drops its `_truncated` entry and possibly `W_QUERY_VALUE_TRUNCATED`. Rows of the first fetch that the refetch did not return are read with its `next_cursor`, which keeps the same generation when the page was fetched with a cursor. Narrowing `fields`, and lowering `max_value_chars` where long values dominate, makes rows narrower so that more fit.
5. **`limit` and `max_value_chars` keep their meanings and limits.** `count_only` responses and errors are not affected.

## Alternatives Considered

- **Shorten `_ref`** (replace the runner class name with a short identifier, or leave out the case, host and artifact that the row and request already carry). It would save about 75 characters a row, about 12% of this response, which still would not fit, and it reverses the user's choice in ADR-0201. The user chose to decide it after seeing the effect of this ADR.
- **Lower `max_limit` (for example to 50).** Simple, but a page of wide rows (`details`, `files_loaded`, many long `key_path`s) still exceeds a client at 50, and narrow rows are needlessly paged. The width of a row is what varies.
- **Count tokens instead of characters.** The client's limit is in tokens, but the tokenizer is the client's and differs between models and clients, and the client may render the result before counting; a server cannot count them. The contract is the character count of the TextContent, and the default is a calibrated value, not a token bound: this one response was over 25,000 tokens at 59,241 characters (at most about 2.4 characters per token), and 40,000 characters leaves room below that ratio. Whether the client reads the IR03 pages is checked in a run, and the default adjusted if not.
- **Refuse a response over the bound with an error that tells the caller to lower `limit`.** The caller would retry with a guess; ending the page gives the same rows without a failed call, as `search_strings` ends a page at its deadline (ADR-0154) and `get_adhoc_result` at 100,000 stored rows read.
- **Apply the bound to every paged tool.** `query_registry_adhoc` bounds its own rows by `max_value_chars` and `limit` (ADR-0191) and the discovery tools return small rows. The three tools here are the ones that share ADR-0192's cutting of rows and return evidence rows of arbitrary width; the others can follow if a run shows the need.

## Consequences

- A response is at most 40,000 characters whatever `limit` is, unless no count of candidates fits, so that one row is returned over it (with a raised `max_value_chars`, a very wide JSON column, or long envelope metadata), or the page has no candidates and its envelope alone is over it. That such a response fits a client of about 25,000 tokens is expected from the IR03 measurement, not guaranteed.
- An investigator that reads `limit` rows as "all there was" when fewer come back would stop early; the descriptions say that `next_cursor` decides, and the warning is on every such page.
- Each page costs serializing the rows to measure them. Pages are at most 100 rows.
- Reading a whole value by refetching a page may take more than one call when the page ends earlier at a higher `max_value_chars`.

## Revisit When

- A client with a smaller limit is a target, or runs show pages ending at the bound so often that the number of calls grows (then shorten rows: `_ref`, `_source`).
- `query_registry_adhoc` or another tool returns a response a client cannot read.

## References

- [ADR-0154](0154-batch-small-files-into-one-ripgrep-and-end-a-search-page-at-the-deadline.md): ending a `search_strings` page at its deadline.
- [ADR-0191](0191-bound-registry-values-by-length-and-read-long-values-in-parts.md), [ADR-0192](0192-bound-every-returned-string-by-length-in-query-and-adhoc-results.md): bounding each value by length.
- [ADR-0201](0201-refer-to-a-result-value-as-a-file-tools-input-and-derive-from-extracted-files.md): `_ref` on every row.
