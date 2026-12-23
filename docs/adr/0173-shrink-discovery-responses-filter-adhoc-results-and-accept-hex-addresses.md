# ADR-0173: Shrink the Discovery Responses, Filter Ad-Hoc Results, Accept Hexadecimal Addresses, and Check the Executable at Acceptance

- Status: Accepted（決定1の`list_capabilities`の要約はADR-0235が置き換えた / the `list_capabilities` summary of decision 1 is superseded by ADR-0235）
- Date: 2026-11-16
- Scope: `docs/mcp/07-tool-catalog.md`「`list_capabilities`」「`get_case_status`」「`get_adhoc_result`」「`list_adhoc_tools`」, `docs/mcp/02-query-contract.md`「`list_capabilities`の結果契約」「レコード述語（`where`）」, `docs/mcp/08-capability-query-profile.md`「`field_types`」「`filterable`」「演算子の語彙」, `docs/mcp/06-evidence-access.md`「受理の条件」「結果の取得（`get_adhoc_result`）」「対象とするプラグインと引数」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.57

## Context

Before writing the investigation guide (`docs/mcp/05-open-issues.md`「調査ガイドの内容と配信」), an agent that did not know the answer was given only this MCP server and a case holding one analyzed memory image of a compromised host, and asked to find out what happened. It ran as `claude -p` with no other tool. It ran twice; in the second run every external tool was reachable. It found the injected DLL, its C2 configuration, the initial access and the persistence, but about a third of its calls went to working around the server. Four of the obstacles were the server's.

- **Responses too large to read.** `list_capabilities` without `capability` returned 142,609 characters for the 76 capabilities of the case, 73% of them `filterable`, and `get_case_status` returned 65,592 characters for 79 tasks. Both exceeded the client's limit for one tool result in both runs, so the agent never read either. It learned the capability names from the error of a wrong name, never saw that `is_not_null` exists, and tried `not_in: []` instead. Most of `get_case_status` repeats the keys it is nested under (`task_id`, `runner`, `capability`, `artifact_id`, `host_id`) and carries output paths a client has no use for. A `get_adhoc_result` page of 100 rows of `pe_headers.PEHeaders` also exceeded the limit.
- **Ad-hoc results cannot be filtered.** Of the 254 rows `pe_headers.PEHeaders` returned for two processes, the agent wanted the few without `file`, the reading the guide's material names first. It could only page through all of them, and gave up partway.
- **Addresses go out as hexadecimal and come back in as integers.** Volatility's `Hex` columns are stored and returned as `0x` with 16 zero-padded lowercase digits (10.1節「列の変換規則」), but every integer argument of an ad-hoc job accepts only a JSON integer. The agent converted `0x1c69d8d1070` to decimal by hand, got it wrong, and `windows.vadinfo.VadInfo` wrote out an unrelated 3.2 GB region as a derived artifact that only the investigator can delete. The same mismatch shows in `where`: an equality on a `Hex` column matches only the padded form, so the agent listed both `0x1c69d8d0000` and `0x000001c69d8d0000` to be sure.
- **A job whose executable is missing is accepted and fails later.** Acceptance checks that `tools.<tool>` is set, not that the file exists. In the first run the server's working directory made the relative paths of `tools.yaml` unresolvable, and each `pe_headers.PEHeaders` job was accepted and failed about 40 seconds later with `E_TOOL_NOT_FOUND`. `list_adhoc_tools` reported both tools as available.

## Decision

1. **`list_capabilities` returns a summary unless `capability` names one.** Without `capability`, each item has `capability`, `schema_version`, `time_field`, `evidence_derived` and `sources[]` with `source`, `coverage` and `primary`. With `capability`, the item has every field as before. The summary is what choosing a capability needs; the fields, operators and summarizable columns are what querying one needs.
2. **`get_case_status` returns each task as its status, not its stored record, and can be narrowed.** Under the same nesting (host, artifact, capability, runner), a task carries `status`, `record_count`, `tool_version`, `error_code`, `error`, `retryable` and `warnings`, and omits a field whose value is null or an empty list. The keys it is nested under, the output paths, `path_base` and the start and end times are left out. Optional `host_id` and `artifact_id` narrow `results`; `status` and `status_counts` stay case-wide.
3. **`get_adhoc_result` accepts `where` and `fields`, and every row carries `_row`.** `where` has the grammar and operators of `query_records` (08章「`where`の契約」), with each column's type class derived from `columns[].type`. `fields` chooses the columns returned, and `columns` lists only those. `_row` is the row's number in the whole result, so a row found through a filter can be given as `basis` without counting. One call reads at most 100,000 stored rows; a page may hold fewer than `limit` rows and still have a `next_cursor`. The cursor binds `where` and `fields`.
4. **An integer argument of an ad-hoc job also accepts hexadecimal.** Every integer in `args` of every tool, alone or in an array, accepts a JSON integer or a string of `0x` and 1 to 16 hexadecimal digits in either case. The value is converted to an integer before any range check, and `job.json`, the access log and the result record the integer, so the two spellings make the same request.
5. **A `where` value for a `Hex` column also accepts an integer or any hexadecimal spelling.** 08章 gains the type class `address` for those columns, with `eq` `ne` `lt` `lte` `gt` `gte` `in` `not_in` `is_null` `is_not_null`. The value is converted to the stored form before comparison. Because the stored form has a fixed width, `lt` to `gte` compare numerically, so `start_vpn <= X <= end_vpn` finds the region holding an address. `prefix` and `contains` are no longer accepted on those columns.
6. **Acceptance checks that the external tool's executable exists, as the job would find it.** If it does not, the request is refused with `E_ADHOC_TOOL_UNAVAILABLE` and nothing is accepted. `list_adhoc_tools` reports such a tool as `available: false` with `unavailable_reason: tool_not_found`.

## Alternatives Considered

- **Leave the size to `limit` and `fields`.** No change. Rejected: `list_capabilities` and `get_case_status` take neither, and a client that cannot read the first response cannot learn to narrow the next one.
- **A `detail` flag on `list_capabilities`.** Explicit. Rejected: naming a capability already says the caller wants to query it, and a flag adds a choice with only one useful combination left unexplained.
- **Shorten `filterable` to one list of operators per type class.** Keeps every field in one call. Rejected as the main fix: the names of 76 capabilities' columns alone are still about 16,000 characters, and a case with a disk image has more capabilities.
- **Page `get_case_status`.** Rejected: its value is the whole picture at once, and the compact form of 79 tasks is about 13,000 characters.
- **Number the rows of a filtered page by its position.** No new field. Rejected: `basis` needs the row's place in the whole result, and with a filter a page's rows are not consecutive.
- **Accept decimal strings, or hexadecimal without `0x`.** Rejected: `"10"` would mean 10 to one reader and 16 to another. `0x` is how the server writes addresses.
- **Normalize hexadecimal values in `where` only for equality.** Smaller. Rejected: range comparison is the one thing a fixed-width address string gives for free, and an `address` class makes the derivation of `filterable` say so.
- **Resolve the relative paths of `tools.yaml` from the file's directory instead of the working directory.** Would have prevented the first run's failure. Not taken here: it changes how every command reads the file, and checking at acceptance reports the same misconfiguration whatever its cause.

## Consequences

- A client can read the capability list and the case status in one call each, and asks for one capability's fields when it is about to query it.
- `get_case_status` no longer returns output paths. Nothing in the MCP contract used them.
- A `where` that used `prefix` or `contains` on a `Hex` column is now refused with `E_QUERY_FILTER_UNSUPPORTED`.
- Acceptance checks one file per request. The worker still resolves and starts the tool as before, so a file removed after acceptance still fails the job.

## Revisit When

- A case's summary of `list_capabilities` or its `get_case_status` exceeds what a client can read in one result.
- A filtered `get_adhoc_result` over a result near `max_rows` is slow enough that a page ends before 100,000 rows are a sensible bound.

## References

- `docs/mcp/05-open-issues.md`「調査ガイドの内容と配信」
- ADR-0039 (validation in the server's shared layer), ADR-0164 (ad-hoc jobs and their results), ADR-0166 (`pe_headers.PEHeaders`), ADR-0171 (`list_adhoc_tools`)
