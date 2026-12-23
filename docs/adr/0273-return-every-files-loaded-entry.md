# ADR-0273: Return Every `files_loaded` Entry

- Status: Accepted
- Date: 2026-12-23
- Scope: `docs/mcp/02-query-contract.md`「`prefetch_execution`の`files_loaded`射影」, `docs/mcp/03-error-model.md`, `docs/design/05-configuration.md`, `atoami/mcp/query_records.py`

## Context

`query_records` returned, by default, only the `files_loaded` entries a non-privileged user could write (`files_loaded_filter: user_writable`), judged by path prefixes in `mcp.query.files_loaded`. The judgement is an estimate from the default Windows ACLs, and it hides exactly what an attacker with higher rights leaves behind: a DLL placed in `System32` or next to a signed executable for side-loading. The response said how many entries were left out, but a reader who trusts the default does not look for them.

The filter existed to keep rows small. Since then every returned array is bounded by its number of items (ADR-0205) and every response by its size (ADR-0203), so the filter is no longer needed for that.

## Decision

1. **`files_loaded` is returned as stored**, in stored order, bounded like any other array. The `files_loaded_filter` argument, the `mcp.query.files_loaded` configuration, `W_QUERY_FILES_LOADED_FILTERED` and the prefix judgement are removed. There is no compatibility layer: the project is alpha.
2. **`files_loaded_total` is removed.** Its only use was to count the entries before the filter. The number of entries is now either the length of the returned array or, when the array is cut, the number that `_truncated` records at `/files_loaded`, as for every other array.
3. **No other filter is added.** Which paths matter is the investigator's judgement.

## Consequences

- A default read of a Prefetch row holds more entries and needs more pages. On one test image (196 rows) the stored entries are 18,921 where the old default returned 3,368, reading every row at `limit: 100` takes 108 pages instead of 55, and 1,340 of the entries the old default showed within the first 100 now sit at position 100 or later. `_truncated` says so for each cut row, and `array_offset` reads the rest.
- `_truncated` pointers into `files_loaded` now match the positions in the stored column.
- A configuration that still has `mcp.query.files_loaded` fails to load.

## Alternatives considered

- **Keep the filter, default to `all`.** It keeps an estimate that the reader can select by mistake, with its configuration and warning, for a gain the array bound already gives.
- **Reorder so that user-writable entries come first.** The positions would no longer match the stored column, which `input_ref` uses.
