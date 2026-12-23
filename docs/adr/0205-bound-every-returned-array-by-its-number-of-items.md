# ADR-0205: Bound Every Returned Array by Its Number of Items in `query_records`, `query_by_intent` and `get_adhoc_result`

- Status: Accepted
- Date: 2026-11-25
- Scope: `docs/mcp/02-query-contract.md`「値の長さ」「`prefetch_execution`の`files_loaded`射影」, `docs/mcp/03-error-model.md`, `docs/mcp/06-evidence-access.md`「結果の取得（`get_adhoc_result`）」, `docs/mcp/07-tool-catalog.md`, `docs/design/05-configuration.md`, `docs/design/14-quality-and-ops.md`

## Context

ADR-0192 bounds each string a row returns by `max_value_chars`, and ADR-0203 ends a page before the response exceeds 40,000 characters, returning one row when no count of rows fits. Neither bounds how many items an array holds.

In the IR03 run `ir03-sol3` (2026-11-25), the investigator read `prefetch_execution` with `fields: ["timestamp", "executable_name", "files_loaded"]` and `max_value_chars: 300`. One row, `MICROSOFTEDGECP.EXE`, was 89,112 characters: `files_loaded` held 669 paths, the default `files_loaded_filter: user_writable` removed 212 under `\Windows\` and `\Program Files\`, and the remaining 457, almost all under `\Users\` (the browser's caches), averaged 190 characters. No path was cut. The page held that row alone, as ADR-0203 decided, and Codex read it; Claude Code would have refused it as over its limit.

The filter worked as designed: it keeps what a non-privileged user can write, because that is where an attacker drops files, so narrowing it would hide what it is there to show. What the response lacked is a bound on the number of items, which no argument provides.

## Decision

1. **Every array a row returns that has no array among its ancestors is returned from item `array_offset` for at most `max_array_items` items,** in the three tools: array columns (`files_loaded`, `directories`) and arrays in JSON columns (`details`, including arrays inside objects), each independently. An array that is an item of another array is returned whole (its strings still cut), so that moving the outer array's `array_offset` never drops an inner array's items and every item stays readable. Objects are not bounded by their number of keys. A JSON value the tool returns as a string (an unparsable JSON column, `evtx_dump.records`' `event_data`) is a string and is cut as one (ADR-0192). The items the server adds are not bounded.
2. **`max_array_items` defaults to `mcp.query.default_array_items` (100) and goes up to `mcp.query.max_array_items` (10,000).** An omitted default does not exceed the configured maximum. `array_offset` defaults to 0; an offset at or past the end returns an empty array. Out-of-range values are `E_QUERY_INVALID_PARAM`, as for `max_value_chars`.
3. **A bounded array is listed in the row's `_truncated` like a cut string,** under its JSON Pointer, with its full number of items; for a string the number is still its length in characters. `W_QUERY_VALUE_TRUNCATED` covers both. Pointers address the projected row before any bounding or cutting: after `files_loaded_filter`, at the `record` in `query_by_intent`. The pointer of an item keeps the item's index in that whole array (`/files_loaded/150` for the first item returned with `array_offset: 150`), not in the slice returned, so a string cut inside an item is named the same way however the array was read. These indexes are not those of the stored column when a filter ran: `input_ref`'s `record` `pointer` addresses the stored column, so an element of `files_loaded` is passed by its index read with `files_loaded_filter: all`.
4. **Arrays are bounded first, then the strings of the items returned are cut.** A filter applied before returning (`files_loaded_filter`) runs before both, so the full number of a filtered `files_loaded` is the number left by the filter; `files_loaded_total` still counts the entries before it.
5. **Filters, ordering, counts and summaries work on the stored values,** and the two arguments are not bound by cursors, as for `max_value_chars` (ADR-0192). The whole array is read by fetching the same page again with another `array_offset`, by the rules for reading a whole value.

## Alternatives Considered

- **Narrow `files_loaded` by path in the request** (`contains`, a prefix). It helps a caller that knows what to look for, not one that is surveying what a process loaded, and it applies to one column only.
- **Narrow the `user_writable` filter** (also exclude browser caches under `AppData`). It would hide files an attacker places under `AppData`, the reason the filter keeps that tree.
- **Bound only `files_loaded`.** The same can happen to any array in `details` or a job's result; one rule for all arrays matches ADR-0192's rule for all strings.
- **A separate `_truncated_items` map.** It would add a second key to read for the same question ("is this value whole, and how long is it?"); the pointer already says whether the value is an array or a string.
- **Bound arrays at every depth with the same offset.** An outer array of one item that holds a long array could not be read: any positive offset drops the outer item, and offset 0 caps the inner one at the maximum. Bounding a nested array separately would need an offset per array (a pointer naming which array to move), more than the cases seen need. A long array inside an array therefore cannot be split by `array_offset`, and a row holding one can exceed the response bound, since ADR-0203 returns a single row when none fits (an inner array of the integers 0 to 10,000 alone is 58,897 characters of JSON).
- **Index items from the returned slice.** Pointers would change with `array_offset`, so the same cut string would be named differently in two reads.

## Consequences

- With the default, the `MICROSOFTEDGECP.EXE` row returns 100 of its 457 paths (about 19,000 characters), and its `_truncated` has `/files_loaded: 457`.
- An investigator who needs all of a long array reads it in parts with `array_offset`, as a long string is read with `value_offset`.
- An array with more than 100 items in `details` is now cut by default where it was returned whole.
- An array inside an array is not bounded; a row with a long one can still exceed the response bound and cannot be read in parts.

## Revisit When

- A run shows the default of 100 cutting arrays an investigator then always reads in full, or still letting rows exceed the page bound.

## References

- [ADR-0192](0192-bound-every-returned-string-by-length-in-query-and-adhoc-results.md): bounding each string.
- [ADR-0203](0203-end-a-query-page-at-a-response-size-bound.md): ending a page at a bound on the response's size.
