# ADR-0026: Bound `summarize_records` by a Group Cap and Per-Process Serialization

- Status: Accepted
- Date: 2026-09-16
- Scope: `docs/mcp/02-query-contract.md`「複数ストアの併合」, `docs/mcp/03-error-model.md`（`E_QUERY_TOO_MANY_GROUPS`）, `docs/design/05-configuration.md`「MCPサーバー設定」（`summarize.max_groups`、一時領域の運用上の制約）, `docs/mcp/01-api-overview.md`「複数プロセスによる同時実行」, `docs/design/14-quality-and-ops.md` PAGE-040, PAGE-042

## Context

ADR-0025 settled that `summarize_records` aggregates each store with its own `GROUP BY` and merges the groups in the server, and justified the full materialization of merged groups with one premise: `summarizable_fields` excludes high-cardinality columns, so the merged set is small. That premise does not hold. The allowlist keeps out timestamps, identifiers and offsets, but `src_ip`, `key_path` and `detected_full_path` are on it and can approach the record count on a real case, and several axes multiply. A request could therefore consume memory and time without bound, independent of `limit`.

Two further facts shape what a bound can be. SQLite's `GROUP BY` without a matching index sorts every matching row into a temp b-tree before it emits the first group, so the server learns the group count only after that work is done, and the temp storage the sort consumes is proportional to matching rows, not groups. And the server runs as several processes: one per client under stdio, one for all HTTP clients (`docs/mcp/01-api-overview.md`), with nothing serializing aggregations between them.

This record does not change ADR-0025's decision — per-store queries merged in Python remain the mechanism — and its immutable text is left as written; the statement there that the allowlist bounds the materialization is the premise this record replaces.

## Decision

1. **`mcp.summarize.max_groups` caps the merged group count** (default 10000). Exceeding it is `E_QUERY_TOO_MANY_GROUPS`, whose `details` carry `max_groups` and the ways to narrow the query. The result is refused, never truncated to the top groups, because dropped groups would read as an aggregate. `min_count` cannot substitute: it applies only after the merge.
2. **The cap bounds what the server holds, sorts and returns — not the per-store `GROUP BY`.** The per-store scan is the same cost class as any unindexed read the contract already allows without a time limit, and it is left without one.
3. **One server process runs one aggregation at a time**, across stores and across requests, and opens its read connections with `PRAGMA temp_store = FILE`. The temp storage in use per process therefore never exceeds the projection of one store's matching rows.
4. **Processes are not serialized against each other.** The temp directory is sized as an operational constraint: the largest `normalized.sqlite` in the case times the number of server processes run concurrently. Exhaustion fails the requests that needed temp space while the directory was full, as `E_INTERNAL`, and touches no store.

## Alternatives Considered

### A. Rely on the allowlist

ADR-0025's premise. Rejected once the allowlist was read against real cardinalities.

### B. Truncate to the top groups

Return the first `max_groups` by `order_by` and drop the rest. Rejected: the response is indistinguishable from a complete aggregate, and the dropped groups become "no such activity".

### C. Aggregate in the server, row by row, aborting at the cap

Project only the group key and time column, scan without `GROUP BY`, count in a dictionary, and stop as soon as the distinct keys exceed `max_groups`. This bounds memory and temp storage by the cap and needs no operational constraint. Not taken for the initial version: it moves per-row work into Python and slows aggregation several-fold for every request, to remove a cost that is bounded by the store size already on disk. Recorded as the revisit path (`docs/mcp/05-open-issues.md`「集約の早期打ち切り」).

### D. A time or VM-step budget per aggregation

Abort the statement through a progress handler. Rejected: it introduces a limit that no other read has, keyed on a unit (wall-clock or VDBE steps) that varies with the host, and it does not make the temp storage requirement smaller — only shorter-lived.

### E. Serialize aggregations across processes

A lock-file semaphore in the case directory so that at most one aggregation runs system-wide. Rejected: it puts a lock on the read path, which the contract keeps lock-free so that readers and the 60-minute `run` never wait on each other (`docs/mcp/02-query-contract.md`「読み取り区間の観測プロトコル」), and it adds the stale-lock recovery problem the design already refuses to automate for `run.lock`. What it would save is temp storage that scales with a number the operator controls — how many server processes to run — so a stated constraint is the cheaper contract.

## Consequences

### Positive

- A high-cardinality axis fails loudly with a next step instead of consuming memory silently.
- Per-process temp storage has a hard bound tied to data already on disk; the system-wide bound follows from a number the operator sets.
- No lock on the read path, no new limit kind on reads.

### Negative

- Per-store aggregation cost is unbounded in time, exactly as an unindexed `where` is.
- The temp directory must be provisioned for the largest store times the process count; running many stdio clients against a case with a very large store is an operational decision, not something the server refuses.
- While a shared temp directory is full, unrelated requests that need temp space fail too.

## Revisit When

Temp-directory exhaustion appears in practice, or measurement shows SQLite's aggregation time is not the dominant cost — either makes alternative C worth its per-row overhead. Or a cross-process reader coordination mechanism is introduced for another reason, at which point alternative E costs nothing extra.

## References

- `docs/mcp/02-query-contract.md`「複数ストアの併合」
- `docs/design/05-configuration.md`「MCPサーバー設定」
- `docs/mcp/05-open-issues.md`「集約の早期打ち切り」
- ADR-0025 (the merge mechanism this decision bounds; its allowlist premise is replaced here)
