# ADR-0238: Bound the Size of a `query_registry_adhoc` Response

- Status: Accepted
- Date: 2026-12-05
- Scope: `docs/mcp/06-evidence-access.md`「アドホッククエリ」, `docs/mcp/02-query-contract.md`「応答の大きさ」, `docs/design/05-configuration.md`, `docs/mcp/03-error-model.md`「警告コード」, `docs/mcp/07-tool-catalog.md`「`query_registry_adhoc`」, `docs/design/14-quality-and-ops.md`「14.82」, `artifact_processor/mcp/adhoc_registry.py`, `artifact_processor/mcp/response_size.py`

## Context

ADR-0203 ends a page of `query_records`, `query_by_intent` and `get_adhoc_result` before the response exceeds `mcp.query.max_response_chars` (default 40,000 characters), because a client cannot read a larger result in one piece. `query_registry_adhoc` was left out. It returns up to `limit` rows (default 100, at most 1,000), and bounds each value (ADR-0191) but not the whole response.

In the IR04 blind runs, one call asked WS-01's `registry_dir` for `mode=written_keys` from 03:36 to 03:53 with `limit: 300`. The response was 98,076 characters, and the client saved it to a file instead of reading it. All 300 rows were written in the first minute of the range: 264 from `SYSTEM` (device enumeration under `ControlSet001\Enum` and `Control\DeviceContainers`), 22 from `NTUSER.DAT` and 14 from `SOFTWARE`. A row took about 326 characters. In `written_keys` about a third of that is the value columns, which are always null there. Without them, the same 300 rows still took 65,676 characters, because the key paths are long.

## Decision

1. **`query_registry_adhoc` ends its rows before the response exceeds `mcp.query.max_response_chars`.** It is measured and fitted as in ADR-0203 (Decisions 1 and 2): the text of the whole result in code points, the most leading rows of the `limit` rows that fit, and one row when none fits. The setting is shared with the query tools, since it stands for what one client can read.

2. **Rows left out by the bound make `truncated: true` and add `W_QUERY_PAGE_SIZE_LIMITED`.** `truncated` keeps its meaning (rows exist beyond those returned), now for either cause. The warning says that the size, not `limit`, ended the result. The warnings that describe the rows (`W_ADHOC_VALUE_TRUNCATED`, `W_ADHOC_ROW_UNPARSED`, `W_RECMD_VALUE_NAME_UNREADABLE`) are decided by the rows returned.

3. **There is no cursor.** `written_keys` is read in parts by splitting the range (`from` / `to`) or the hives (`path`). Passing the last row's `last_written` as `from` reads again from that instant, with its rows repeated. When one hive has more keys written at a single instant than one response holds (by `limit` or the size), the rest of that instant cannot be read with `written_keys`: asking again from that instant returns the same leading rows, and moving past it drops the rest. In the review, five keys of one hive at one instant, cut at two, showed both. The other modes are narrowed by `path` or `query`, or by a smaller `max_value_chars` when the values are long. The description says all of this.

4. **`written_keys` rows keep their shape.** The value columns stay, as null.

5. **The rows are fitted to the bound less the room of `W_ACCESS_LOG_WRITE_FAILED`, for all four tools.** The server adds that warning after the response is built, when the access log cannot be written, and every tool that fits its rows is audited. In review, a `written_keys` result that just fit grew 27 characters past the bound with it. The room is 29 characters (the quoted code and the `, ` before it), taken from `mcp.query.max_response_chars` before the rows are fitted. This also closes the same gap in `query_records`, `query_by_intent` and `get_adhoc_result` (ADR-0203), which fit their pages the same way.

## Alternatives Considered

- **Leave the value columns out of `written_keys` rows.** On the IR04 call this saved a third and still did not fit. The rows of every mode would no longer share one shape, so a client would have to read them by mode.
- **Add a cursor.** Each page would start RECmd again (twice per hive, ADR-0198) or keep its output between calls, which the tool does not do (nothing is kept). `written_keys`, the mode with the most rows, continues by time without one.
- **Lower `limit`'s default or ceiling.** Rows differ in length by an order of magnitude (a key path against a script in a value), so no row count bounds the size.
- **A separate setting for the registry tool.** The bound stands for what a client can read, which does not depend on the tool.
- **Let the access-log warning exceed the bound, as an exception.** It is rare, and 29 characters do not stop a client from reading. But the bound would no longer be one, and a client that relies on it could not.
- **Fit the rows again after the access-log entry is written.** The entry describes the response (what was returned), so it would have to be written after the fit, and a second fit would describe a different response.

## Consequences

- A `query_registry_adhoc` response is readable in one piece, except a single row over the bound.
- A result can be `truncated` with fewer than `limit` rows. The warning tells this from the `limit` cut.
- Every response that fits its rows, the four tools', is at most the bound, warnings included (except a single row over it). A page holds up to 29 characters fewer than before.
- Keys of one hive written at one instant beyond what a response holds cannot all be listed. This was already so with `limit`. A cursor (Alternatives) would remove it.

## Revisit When

- Clients read much larger results, and `mcp.query.max_response_chars` is raised.
- `query_registry_adhoc` keeps its results between calls, which would make a cursor cheap.
- An investigation needs the keys of one instant that do not fit in a response.

## References

- [ADR-0203](0203-end-a-query-page-at-a-response-size-bound.md)
- [ADR-0191](0191-bound-registry-values-by-length-and-read-long-values-in-parts.md)
- [ADR-0197](0197-filter-registry-queries-by-key-write-time-and-list-written-keys.md)
