# ADR-0073: Make Every Event Time of a SRUM or UAL Row a Child Row

- Status: Accepted
- Date: 2026-10-18
- Scope: `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md`「パターンB」・10.8・10.9, `docs/design/05-configuration.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/base.py`, `artifact_processor/runners/schema.py`, `artifact_processor/runners/srum/`, `artifact_processor/runners/ual/`

## Context

ADR-0071 stores every SRUM table as a flat table, and ADR-0072 stores UAL's tables other than `CLIENTS` as flat tables, with `CLIENTS`' `InsertDate` and `LastAccess` as parent columns. Several of these rows carry more than one event time: App Timeline has `TimeStamp` and `EndTime`, vfuprov `StartTime` and `EndTime`, `ROLE_ACCESS` `FirstSeen` and `LastSeen`, and so on.

The MCP tools give each capability one time column (`time_field`). `from`/`to`, `order=time`, the cross-capability time order of `query_by_intent` and the first and last times of `summarize_records` use it alone. The other time columns can be filtered with `where`, but they do not take part in the timeline: asking `ual_role_access` for 1 to 3 October finds the roles last used in that range and misses those first used in it. The user pointed out that a timeline should treat every such time alike, and asked for a design covering SRUM as well as UAL.

The project already has the shape for this: a LNK file's creation, modification and access times are child rows of its parent row (pattern B), each with its own `action`, and each reachable by `from`/`to`. No sample has a row of these tables whose times are all empty: Windows 10 SRUM, the UAL samples, the VM's databases, and the analyst's Windows 11 SRUM, copied again for this check (network connectivity 4,044, App Timeline 72,042, vfuprov 3,454 and energy usage 3,117 rows).

## Decision

- **A capability whose row carries two or more event times is pattern B.** The row is the parent; each non-empty time is one child row, with a child column `time_kind` naming the time's column (`end_time`, `first_seen`, …). The times live only in the children. A capability with one time or none stays pattern A.
- **For SRUM the catalog decides**: a table that declares `filetime_columns` has `TimeStamp` and at least one more time, so its capability is pattern B (`srum_network_connectivity`, `srum_app_timeline`, `srum_vfu`, `srum_energy_usage`). `action` stays null, as for every SRUM row.
- **For UAL**: `ual_client_access` (`day`, `insert_date`, `last_access`), `ual_role_access`, `ual_virtual_machines` and `ual_system_identity` are pattern B; `ual_dns` and `ual_chained_databases` stay pattern A. `action` is `ACCESS` for the times of use, `CREATE` for a virtual machine's `CreationTime`, and null for the rest.
- **A pattern-B declaration is per capability, in one table from capability to declaration**, and a runner looks its capability's declaration up there. One runner class may then serve several pattern-B capabilities: `SrumChildTableRunner` the four SRUM ones, `UalChildTableRunner` the four UAL ones.
- **A row with no time at all is still stored, and counted in a warning** (`W_SRUM_ROW_UNTIMED`, `W_UAL_ROW_UNTIMED`), because the MCP tools read pattern B with an inner join and would not return it.
- Other capabilities with several times (Amcache, the memory process listings, …) are recorded as an open issue rather than changed here.

## Alternatives Considered

- **Several time columns per capability in the MCP profile, unpivoted when read.** It would cover every capability without changing storage, but every read contract (filters, the total order and its cursors, counts, summaries) would have to be redefined for rows that appear once per time. Pattern B already gives each time its own row.
- **Keep the parent's time columns as well.** The same value in two places, and a filter on the parent's copy would ignore `time_kind`; LNK keeps its times only in the children.
- **One more capability per table holding only the times**, as `file_timeline` does for `mft_entries`. Twice the capabilities for the same rows; `file_timeline` exists because it merges sources, which these do not.
- **Make every SRUM table pattern B.** Tables with `TimeStamp` alone would double their rows (230,068 rows for application resource usage on the Windows 11 host) for no timeline gain.

## Consequences

- Every event time of these rows is reachable by `from`/`to` and appears in the cross-capability time order.
- Counts and summaries of a pattern-B capability count child rows, that is events: a network connectivity record counts twice. Filtering on `time_kind` counts records.
- `ChildTableRunner`, the scheduler, the orphan cleanup and the MCP read path take a capability's pattern-B declaration from the table instead of from the runner class.
- The SRUM and UAL runners' `rules_version` goes up; no case has been analysed with them yet.

## Revisit When

- The open issue on the other multi-time capabilities is designed.
- A sample shows rows of these tables with no time, in numbers the warning makes visible.

## References

- [ADR-0071](0071-parse-srum-in-house-through-a-table-catalog.md)
- [ADR-0072](0072-parse-ual-in-house-with-daily-counts-as-child-rows.md)
- [ADR-0008](0008-declare-pattern-b-parent-columns-as-data.md)
