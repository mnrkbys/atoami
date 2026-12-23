# ADR-0195: Take SRUM out of the `program_execution` Intent

- Status: Accepted
- Date: 2026-11-22
- Scope: `config/mcp.yaml`, `docs/mcp/02-query-contract.md`「タグ解決メタデータ」「intent定義」, `docs/design/05-configuration.md`「タグメタデータ例（intent解決用）」, `docs/mcp/08-capability-query-profile.md`「`time_field`」, `docs/mcp/05-open-issues.md`

## Context

The shipped `config/mcp.yaml` tagged `srum_app_resource_usage`, `srum_app_timeline` and `srum_network_usage` with `execution`, so `query_by_intent` with `program_execution` returned their rows beside Prefetch, Amcache and the registry's execution categories.

A SRUM row's time is the time a provider wrote an aggregate record (about hourly), or for `srum_app_timeline` also the end of the aggregated interval. It is not the time a program ran. Many applications' rows share one such time, so in time order they fill a page:

- `ir03-guide9` (2026-11-20): up to 132 `srum_app_resource_usage` rows and 257 `srum_app_timeline` rows at one time in the IR03 store; the first 100 rows of `program_execution` covered about 40 seconds (51 + 44 SRUM rows, 5 Prefetch rows).
- `ir03-opushigh1` (2026-11-22, Claude Opus 5.5 at high effort): 31 of 100 rows were `srum_app_timeline`; the investigator wrote that the intent did not help and read `prefetch_execution` and `amcache_file_entries` directly.

On 2026-11-20 the user deferred this to the systematic organization of the investigation flow (MCP chapter 05). On 2026-11-22 the user proposed removing the tag because SRUM's time axis differs from the other Capabilities', and the reviewer agreed after considering the alternatives below.

## Decision

1. Remove `execution` from the three SRUM Capabilities in the shipped `config/mcp.yaml`. `program_execution` no longer includes SRUM.
2. Keep their other tags: `user_activity` on `srum_app_resource_usage` and `srum_app_timeline`, `network` on `srum_network_usage`. No shipped intent uses either tag. An operator-defined intent that does not require `execution` keeps its scope. One that requires `execution` together with one of these tags no longer resolves to SRUM; if nothing else carries that combination, configuration validation refuses it with `E_CONFIG_MCP_INVALID` (an intent must resolve to at least one Capability or category).
3. The `program_execution` description says SRUM is not included because its times are the times of aggregate records or the ends of aggregated intervals, and that on a host where Prefetch is disabled or missing, `query_records` over `srum_app_resource_usage` and `srum_app_timeline` still shows execution. An empty intent result is not evidence that SRUM shows nothing.
4. Chapter 08 states what a SRUM time is (record time; `end_time` is the end of the interval) and that `from` / `to` apply to the selected time, not to interval overlap.

No compatibility layer: for an intent whose resolved Capabilities change (such as `program_execution`), a continuation cursor issued before the change is refused with `E_QUERY_CURSOR_INVALID`, as the cursor already binds the resolved Capability list; the caller starts again from the first page.

## Alternatives Considered

- **Keep the tag and move aggregate rows to the end of the time order.** Rejected: it changes what `order=time` / `time_desc` mean for one intent and moves page boundaries, for a problem a tag already expresses.
- **Declare per-intent exclusions.** Rejected: it adds a second condition to tag resolution, while the shipped requirement is only the default scope of `program_execution`.
- **Mark SRUM times as intervals in the query profile and search by overlap.** Deferred: useful only when a caller needs interval semantics; the prose in chapter 08 is enough now.
- **Also remove `user_activity`.** Rejected for now: no shipped intent uses it, and `user_sid` on the SRUM application rows ties use to an account. Its criteria belong with a future intent for explicit user actions, together with notifications and UAL.

## Consequences

- `program_execution` returns the remaining evidence used to investigate execution (Prefetch, Amcache, registry categories, memory) without SRUM rows crowding it out. What each row's time means still depends on its Capability (Amcache's times are a key's last write and the link date, not a run), so the change does not make the remaining times execution times.
- A caller who wants SRUM's execution evidence reads it by Capability; the `windows_artifacts` guide already lists the SRUM Capabilities and how to read their times.
- The broader question of what counts as execution evidence stays in MCP chapter 05.

## Revisit When

- An intent for interval-shaped evidence, or a query by interval overlap, is needed.
- A user-action intent is defined and the scope of `user_activity` has to be decided.

## References

- ADR-0071 (SRUM table catalog), ADR-0073 (every event time of a SRUM row is a child row)
- `docs/mcp/02-query-contract.md`「タグ解決メタデータ」（the precedent of leaving `mft_entries` out）
