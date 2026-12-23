# ADR-0267: Pair Source and Destination Columns in `event_timeline`

- Status: Accepted
- Date: 2026-12-17
- Scope: `event_timeline` normalized dimensions

## Context

`event_timeline` had one address column for the origin (`src_ip`) and one mixed column for the destination (`target_server`: host names, service accounts and share names). In the IR04 logs, none of the DC's 96 rows of 4625 with a `WorkstationName` has a remote address (95 name the attacker's host), and 4776 records no address at all. `RdpCoreTS/Operational` 131 and 139 record the address of an incoming RDP connection (347 and 247 rows) and fed no column.

4648 `IpAddress` went to `src_ip`. Microsoft describes it as the address "from which logon attempt was performed", but with a target other than `localhost` it was the target's: two IR04 rows carry the DC's address with ports 445 and 49155, and a live check on 2026-12-17 (Windows 10.0.26200, `net use` with explicit credentials to an SMB server on another address, port 4450) wrote the server's address and port 4450. With `localhost` it was the origin (five IR04 rows, incoming RDP).

## Decision

1. **Four columns in pairs**: `src_ip`, `src_host`, `dst_ip`, `dst_host`. What is none of them, service accounts and share names, stays in one column, and `target_server` is renamed `target_resource` because it no longer holds servers. No alias is kept: the old name is `E_QUERY_FIELD_UNKNOWN`.
2. **4648 is split by `TargetServerName`.** `IpAddress` goes to `src_ip` when it is `localhost` and to `dst_ip` when it names another host. When the name is missing, empty or `-`, the meaning cannot be told and the address goes to neither; it stays in `details`. No such row was observed. `TargetServerName` moves to `dst_host`.
3. **WMI `ClientMachine` (5858, 5860) moves from `src_ip` to `src_host`.**
4. **RDP client 1024 and 1102** fill the destination columns: 1024 `Value` as `dst_ip` when it parses as an address and `dst_host` otherwise, 1102 as `dst_ip`.
5. **`src_host`** also takes `WorkstationName` of 4624 and 4625, `Workstation` of 4776 and 4797, `ClientName` of 4778 and 4779.
6. **`src_ip` also takes `ClientIP` of RdpCoreTS 131 and `IPString` of 139.** 131 writes `address:port`, sometimes with brackets. They are removed for this field only, when the address parses and the port is 0 to 65535; the raw value stays in `details`.
7. **Security 5156 and 5157** fill `src_ip` from `SourceAddress` and `dst_ip` from `DestAddress`, as the event writes them; `Direction` is not used. In the two TCP cases checked live on 2026-12-17, an inbound 5157 and an outbound 5156, Source was the side that opened the connection; nothing further is claimed, and Microsoft's description of 5157 does not agree with what the inbound case wrote.
8. Names are trimmed, with `-` and empty as null, and otherwise kept. The new columns are filterable and summarizable, not default fields. Rows of Hayabusa stay null, as for the other dimensions: they are detection hits, not the events to count.
9. `EvtxDumpRunner.runner_version` 5 to 6. The columns are added by rebuilding the table in declared order, keeping other sources' rows.

Hayabusa's `default_details.txt` (4.5.2) was the starting list of fields. It differs here in three places: 4648 `IpAddress` is not always a source; `TargetInfo` of 4648 is an SPN that repeats the target and is left in `details`; `UserWorkstations` is the list of workstations an account may use, not the origin of an operation.

## Alternatives Considered

- **Only `src_host`.** The destination stays one mixed column, and the address of a lateral logon is wrong or absent.
- **Keep `TargetServerName` in `target_server` as well.** The same value in two columns, and the column stays mixed.
- **Keep the name `target_server`.** No query or document changes, but the column would not say what it holds.
- **`target_service`.** A share is not a service.
- **Sysmon 3.** It records both ends, but was not checked against a sample.
- **Keep the port in an address column.** The same peer would form one group per connection.

## Consequences

Existing cases need reanalysis; until then, naming a new column is `E_QUERY_STORE_OUTDATED`. Queries that found remote WMI through `src_ip`, or the target of 4648 through `target_server`, change, and every query that names `target_server` fails with `E_QUERY_FIELD_UNKNOWN`. A store analysed before this answers `E_QUERY_STORE_OUTDATED` for `target_resource` until it is reanalyzed. An observation saved in an investigation record that names the old column stays readable (IVR-013); its `reopen` is `locator_shape_mismatch` when the locator's `where` or `field` names it.

One window is accepted. Rebuilding the table for one Runner carries the other Runner's rows over by column name. If `HayabusaRunner` rewrites an old store while `EvtxDumpRunner` has not been rerun at version 6 (disabled in the configuration, or the run stopped before or during it), the old rows lose the value of `target_server`, their new columns are null, and because the columns exist no query answers `E_QUERY_STORE_OUTDATED`. The raw values stay in `details`. `W_QUERY_SOURCE_NOT_COMPLETED` (ADR-0050) is returned when `EvtxDumpRunner` started and did not complete; it is not when it never started, as when it is disabled. A normal run reruns it because its version differs. Refusing in the query layer by the recorded version was not added for this. Counting by `src_ip` now includes RDP connections that never reached logon. The packaged guide's description of the dimension columns changes with the implementation. The reading of 4648 rests on one case and one live check.

## Revisit When

A sample of Sysmon 3 is at hand, or a 4648 with `localhost` turns up whose address is a destination.

## References

- ADR-0017, ADR-0162
- docs/design/10-normalized-schema.md 10.2
