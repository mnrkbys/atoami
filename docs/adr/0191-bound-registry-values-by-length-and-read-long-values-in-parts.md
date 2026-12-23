# ADR-0191: Bound Each Registry Value by Length, Read a Long Value in Parts, and Return 100 Rows by Default

- Status: Accepted
- Date: 2026-11-20
- Scope: `docs/mcp/06-evidence-access.md`「`query_registry_adhoc`」, `docs/mcp/07-tool-catalog.md`「`query_registry_adhoc`」, `docs/mcp/03-error-model.md`, `docs/mcp/04-examples.md`, `docs/design/05-configuration.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/05-open-issues.md`

## Context

In the IR03 blind run `ir03-guide8` (2026-11-20), the investigator called `query_registry_adhoc` with `mode: search_data`, a common word (`powershell`) and `limit: 50`. The response was about 77,000 characters, and the client cut it, so the investigator could not read it. Some of the matched values were long PowerShell scripts (one of them a Base64 script under the `q9Z1bssi` key).

`limit` bounds the number of rows only. Nothing bounds the length of one value or the size of the response, and `limit` defaulted to its maximum, `mcp.adhoc.registry.max_rows` (1000). The same can happen with `mode: key`: a REG_BINARY value is returned as hex, two characters per byte, and values such as `AppCompatCache` run to hundreds of kilobytes. Fileless malware keeps whole scripts or executables in registry values, so the investigator sometimes needs a value longer than any single response should be.

The other evidence tools already bound what one call returns: `read_evidence_file` reads a byte range up to a per-encoding limit, and `query_records` returns 20 rows by default and 100 at most.

## Decision

1. **Every row's `value_data` is returned from `value_offset` for at most `max_value_chars` characters, in every `mode`.** Characters are Unicode code points. `max_value_chars` defaults to `mcp.adhoc.registry.default_value_chars` (256) and may go up to `mcp.adhoc.registry.max_value_chars` (65,536). `value_offset` defaults to 0; an offset at or past the end returns an empty string. A value out of range is refused like `limit`: `max_value_chars` outside 1 to the maximum is `E_ADHOC_RESULT_TOO_LARGE`, and a negative `value_offset` is `E_ADHOC_PARAM_INVALID`.
2. **Every row says how long the whole value is and whether it got all of it.** `value_data_length` is the length of the value RECmd returned, and `value_data_truncated` is `true` when the returned part is not the whole value (also when the start was skipped). When `value_data` is `null`, they are `null` and `false`. A row returned as `raw` (`W_ADHOC_ROW_UNPARSED`) has the same rule applied to `raw`, and the two fields describe `raw`. Any cut row adds `W_ADHOC_VALUE_TRUNCATED` to the response once.
3. **`key_path` and `value_name` are not cut.** The registry format bounds them (255 and 16,383 characters), and a cut name could no longer be matched against `query_records`.
4. **A long value is read in parts with `mode: key`.** The caller points at its `key_path`, in a `registry_dir` narrows `path` to the row's `hive_path` (the same key path can be in several hives; a `registry_hive` takes no `path`), raises `max_value_chars`, and, if the value is longer than the maximum, advances `value_offset`. `value_data_length` says how many calls it takes. `value_offset` applies to every row alike and does not pick a row: if the wanted value is not among the rows returned, the caller raises `limit`, and a value past `max_rows` in one key is out of reach of `mode: key` (a search reaches it only when its conditions narrow the matches until that row is within `max_rows`). A `raw` row has no `key_path`, so its rest is read by repeating the same search with a larger `value_offset`. The tool description says so.
5. **`limit` defaults to `mcp.adhoc.registry.default_rows` (100).** The maximum stays at `max_rows` (1000). When a default is not configured, it does not exceed the configured maximum, so an existing configuration that only lowered `max_rows` keeps loading.
6. Both new arguments are logged in `access_log.sqlite` when given. The response's items gain two fields, which is an additive change to the output schema.

## Alternatives Considered

- **A budget for the whole response, stopping rows once it is spent.** One huge value would still have to be cut, so this adds a second rule on top of Decision 1. The number of rows returned would then depend on the data, which the caller cannot predict or page through.
- **Return only the text around the match in a search.** The matching happens inside RECmd (literal or regular expression, against both ASCII and UTF-16 forms of the data), so the server cannot reliably find where the match is in the returned value.
- **Only tell the investigator, in the guide, to search with specific words.** It does not help `mode: key` with a large value, and it leaves the server able to return a response no client can read.
- **Raise the maximum of `max_value_chars` instead of adding `value_offset`.** A response of a megabyte is cut by the client anyway; only reading in parts reaches the whole of a value of any length.
- **Leave `mode: key` unbounded,** since the caller names the key there. A single key can still hold a value of hundreds of kilobytes (`AppCompatCache`), and `recursive: true` returns a whole subtree. The user chose to bound every mode.
- **Bound `query_records` and `get_adhoc_result` in the same decision.** Event log rows have the same problem (a 4104 script block in `details`), but the rule touches every capability's response and has to say how to cut strings inside a JSON `details` object. The user chose to design it separately, after this one (`docs/mcp/05-open-issues.md`).

## Consequences

- A search with a common word returns a much smaller response, and the cut rows show which values to read in full. The bounds do not guarantee that every response fits a client: key paths and value names are not cut and can be long (a value name may have 16,383 characters), so 100 rows of long names alone can exceed the 77,000 characters seen here. When a response is still too large, the caller lowers `limit` or `max_value_chars`.
- Reading a value longer than 256 characters takes one more call, and a value longer than 65,536 characters takes several.
- Clients that read `value_data` as the whole value must check `value_data_truncated`.
- Calls that relied on getting up to 1000 rows without `limit` now get 100 and `truncated: true`.

## Revisit When

- Investigators repeatedly read whole values in parts, which would suggest a larger default.
- The separate design for `query_records` and `get_adhoc_result` settles on a rule that this tool should share.

## References

- ADR-0040 (one RECmd per hive, and a search returns what it prints)
- ADR-0189, ADR-0190 (earlier fixes from the same blind runs)
