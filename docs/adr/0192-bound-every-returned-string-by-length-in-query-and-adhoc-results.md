# ADR-0192: Bound Every Returned String by Length in `query_records`, `query_by_intent` and `get_adhoc_result`, and Mark Cut Values by JSON Pointer

- Status: Accepted
- Date: 2026-11-20
- Scope: `docs/mcp/02-query-contract.md`「コンテキスト予算」「カーソルが束縛するもの」, `docs/mcp/06-evidence-access.md`「結果の取得（`get_adhoc_result`）」, `docs/mcp/07-tool-catalog.md`, `docs/mcp/03-error-model.md`, `docs/mcp/04-examples.md`, `docs/mcp/05-open-issues.md`, `docs/design/05-configuration.md`, `docs/design/14-quality-and-ops.md`

## Context

ADR-0191 bounded each value of `query_registry_adhoc` by length, after a search returned about 77,000 characters that the client cut. The IR03 run after it (`ir03-guide9`, 2026-11-20) got 18,090 characters for the same search. ADR-0191 left the other row-returning tools to a separate design (`docs/mcp/05-open-issues.md`).

`query_records`, `query_by_intent` and `get_adhoc_result` bound rows by `limit` (20 by default, 100 at most) and nothing else. One value can be tens of thousands of characters: a PowerShell script block (event 4104) in `details`, a hex byte string in a Volatility row, a value in a browser's storage. Twenty such rows reach hundreds of thousands of characters. The investigation guide works around it (list 4104 rows without `details`, then read one row), but nothing in the server prevents it.

Unlike a registry row, a row here holds strings at several places: plain columns, and strings nested inside JSON columns (`details`, `files_loaded`).

## Decision

1. **Every string a row returns is returned from `value_offset` for at most `max_value_chars` characters,** in the three tools. That covers column values and strings nested in JSON columns (object values and array items, at any depth). Object keys, numbers, booleans and `null` are not cut, and neither are the items the server adds (`_host_id`, `_artifact_id`, `_source`, `_row`, `capability`). A JSON column that could not be parsed is returned as a string and cut as one. Characters are Unicode code points.
2. **`max_value_chars` defaults to `mcp.query.default_value_chars` (1024) and goes up to `mcp.query.max_value_chars` (65,536).** An omitted default does not exceed the configured maximum. `value_offset` defaults to 0. Out-of-range values are `E_QUERY_INVALID_PARAM`, as for `limit` in these tools.
3. **A row with a cut value carries `_truncated`:** an object from the JSON Pointer (RFC 6901, rooted at the row; at the `record` in `query_by_intent`) of each value that was not returned whole, to its full length. A row with no cut value has no `_truncated`. Any `_truncated` adds `W_QUERY_VALUE_TRUNCATED` to the response once.
4. **Filters, ordering, counts and summaries work on the stored values;** only the returned values are cut. The two arguments do not change the result set, so cursors do not bind them.
5. **A whole value is read by fetching the same page again** with the same arguments (the `cursor` that returned the page, if any, and the same `limit`), changing only `max_value_chars`, `value_offset` and `fields`. They change neither the result set nor its order, so the same row comes back at the same place (the same `_row` in `get_adhoc_result`, where rows can be identical in every column). A store that changed in between gives `E_QUERY_STORE_CHANGED` when the page came with a cursor (including the start cursor from `count_only`); a page fetched without a cursor has no such check. In `query_records` the caller starts from a `count_only` start cursor; `query_by_intent` has no `count_only`, so a value from its cursorless first page is read again from the start with `query_records`. Matching unique keys is no substitute, since a store update can change a row's values under the same key; parts not known to come from one generation are not joined. `get_adhoc_result` results do not change after completion. Narrowing to one row with `where` also works where a column identifies the row. Whether one call suffices depends on the lengths in `_truncated` and the configured maximum; a longer value is read in parts with `value_offset`.
6. **`cyberchef.bake` analysis splits a long output line into parts of 1,024 characters instead of 2,000,** so that its rows come back uncut at the default. The 2,000 was chosen so that a page of parts would fit a client; with the default settings each new part now fits the value bound, so a default read needs no refetch (the bound does not guarantee a page fits a client; see Consequences). Parts longer than the default would be cut on every read. A long output is still read by paging through the rows and joining the parts of one `line`. Results stored before the change keep their 2,000-character parts and are read with a higher `max_value_chars`.
7. **A cut value is a fragment.** The type and format promises (ISO 8601 times, `0x` addresses that can be passed to the next request) hold for whole values only; a value listed in `_truncated` is read whole before it is compared or passed on.

## Alternatives Considered

- **The same default as the registry tool (256 characters).** These tools return 20 rows by default rather than 100, and `details` holds many short strings around the one long one; at 256 the readable part of an event's message is often cut. The user chose 1024.
- **Two fields per value, as in ADR-0191 (`value_data_length` and `value_data_truncated`).** A registry row has one value; these rows have strings at arbitrary places inside JSON, so a per-row map from location to length is the only shape that names them all. JSON Pointer is the standard way to name a place in a JSON value, and keys from the evidence can contain `/` and `~`, which it escapes.
- **Always include `_truncated`, empty when nothing was cut.** It would add a key to every row in the common case. The warning tells the caller to look.
- **Replace a cut string with an object such as `{"_truncated": ...}`.** It changes a column's type depending on its length, which breaks clients that read the column as a string.
- **Bound `summarize_records` too.** Its group keys are evidence strings and can be long, but cutting a key would make different groups look the same, and the group count is already bounded. The user chose to leave it out.
- **A budget for the whole response.** As in ADR-0191, one long value would still need cutting, and the number of rows would depend on the data.

## Consequences

- Listing script-block events with `details` returns a much smaller response, and the rows show which values to read in full. The bound does not guarantee a response that fits a client: the number of items and keys in a JSON column, the pointers in `_truncated` and the cursor are not bounded by it. A response that is still too large is narrowed with `limit` and `fields`.
- Reading a value longer than 1024 characters takes at least one more call, and a value longer than the configured maximum takes several.
- Clients that read a string as the whole value must check `_truncated`.
- `max_rows` of a `cyberchef.bake` analysis counts parts, so with parts of 1,024 characters the same `max_rows` holds less of a long output than with 2,000 (a line of 3,500 characters with `max_rows` 3 is stored as its first 3,072 characters and the job ends with `truncated: true`). Joining the parts of a line gives the line only when all its parts were stored.
- The guide's workaround for 4104 (list without `details`, then read one row) still works and is no longer the only protection.

## Revisit When

- Investigators repeatedly read whole values, which would suggest a larger default.
- Long group keys in `summarize_records` cause unreadable responses.

## References

- ADR-0191 (the same bound for `query_registry_adhoc`)
- ADR-0173 (`where` and `fields` in `get_adhoc_result`)
- ADR-0177 (cursor mismatch details)
