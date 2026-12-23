# ADR-0024: Reject Queries by the Lock's Write Scope, Not by Lock Presence

- Status: Accepted
- Date: 2026-09-16
- Scope: `docs/design/07-job-scheduler.md`「ケース実行ロック」「書き込みスコープ」「差分実行」「ステータス管理」, `docs/design/09-result-store.md`「集約ビューの一貫性境界」, `docs/mcp/02-query-contract.md`「件数のみの取得」「カーソルの種類と受理」「書き込みスコープとの交差」「読み取り区間の観測プロトコル」「参加ストアの世代指紋」, `docs/mcp/03-error-model.md`, `docs/mcp/07-tool-catalog.md`「結果エンベロープ」, `docs/design/14-quality-and-ops.md`「ページングの決定性（必須）」

## Context

The MCP read tools do not take the case run lock: a 60-minute `run` and a query must never wait on each other. The F-0041 remediation (DR-019 through DR-021, ADR-0022, ADR-0023) therefore made the reader observe the lock and the per-store generation fingerprint around every read, and defined what to do while the lock was held: return at most one page, mark it `page.generation_stable: false` with `W_QUERY_STORE_MUTATING`, refuse anything larger with `E_QUERY_PAGING_UNAVAILABLE`, and issue no cursor of any kind — not even the start cursor a `count_only` response otherwise carries.

That rule takes lock presence as the signal, and lock presence is far coarser than the writes it stands for. Two consequences were unacceptable in practice:

- A case-wide `run` over hosts a, b and c holds the lock until the last host finishes. Host a's analysis completes in minutes; hosts b and c take the rest of the hour. During that hour a query scoped to host a is degraded to one uncursored page whose count is declared non-final, although nothing will ever write host a's stores again in this `run`. The investigator cannot start on a until c is done.
- `extract` holds the lock for tens of minutes and never writes a normalized store, yet every query on the case was degraded for its whole duration.

The degraded mode also carried its own cost: a 2×2 decision table (lock state × fingerprint match), a `generation_stable` flag on every `PagedEnvelope` including tools that never read a store, a warning code, an error code, and a `next_cursor: null` on `count_only` that meant "no cursor was issued" rather than "complete".

What the fingerprint cannot do is unchanged by any of this. The store generation counter advances once per merge, not per row, so a fingerprint match across an interval in which an operation was actively writing does not prove a single generation was read. Some observation of "is anything writing these stores right now" has to precede the fingerprint comparison; the question is only what that observation is keyed on.

## Decision

**The reader rejects a query when the participating stores intersect the write scope the lock publishes, and otherwise treats the lock as absent.**

1. `run.lock` carries `write_hosts`: the set of hosts whose normalized stores the holder may write. A missing or unreadable value means the whole case. `extract`, `prune-extracted`, `add-host` and `add-artifact` publish `[]`; `replace-artifact`, `delete-host` and `delete-artifact` publish the one host named in their arguments; `delete-case` and the collision lock `create-case` takes on an existing case leave it missing. **The invariant is that the holder never writes a store outside the published set: a host is added before its first write and removed after its last.**
2. `run` and `reanalyze` publish the set from the Scheduler's own resolution, not from CLI arguments. The differential skip decision is applied to every candidate task as one batch before the first dispatch; the hosts that appear in the tasks that will actually run become `write_hosts`, and the lock stays missing (whole case) until that point, which also covers the reconcile phase's `_meta.json` regeneration. When a host's last task has been applied by the parent — `_meta.json` and `status.json` written — the host is removed from the set. Granularity is the host.
3. `query_records`, `query_by_intent` and `summarize_records` observe the lock before and after reading. A query intersects when the lock is held and its `write_hosts` is missing, or the query names no `host_id`, or the query's `host_id` is in the set. An intersecting query is refused with `E_QUERY_STORE_BUSY`, whose `details` carry `operation_id`, `operation`, `write_hosts` and `retry_after_operation: true`, regardless of `limit`. A non-intersecting query proceeds to the fingerprint protocol exactly as if no lock were held and issues cursors normally.
4. `E_QUERY_STORE_BUSY` does not invalidate a cursor. The same cursor is presented again once the intersection is gone; if the stores did change in between, the fingerprint comparison then returns `E_QUERY_STORE_CHANGED`, whose meaning narrows to "the stores changed".
5. The lock state leaves the fingerprint, and the degraded mode is removed with everything that expressed it: `page.generation_stable`, `W_QUERY_STORE_MUTATING`, `E_QUERY_PAGING_UNAVAILABLE`, the 2×2 table, and the case where `count_only` returns `next_cursor: null`. A `count_only` response that is returned at all was counted in a single generation and always carries a start cursor.

Everything else the F-0041 remediation established stands: the two-sided fingerprint read (F₁ before, F₂ after), the store generation counter as the row-level signal, the participating-store set as part of the fingerprint, the binding of the normalized query and `schema_version`, the two cursor kinds and their accepted combinations (ADR-0023), and the principle that a mixed page is never returned. The start cursor decision of ADR-0022 is restated here without its "not while the lock is held" condition; ADR-0022 is superseded by this record.

## Alternatives Considered

### A. Reject every read while the lock is held

Simplest possible rule and no new lock content. Rejected: `extract` holds the lock for tens of minutes without touching a store, so the whole case would be unreadable for exactly the operation that writes nothing the reader cares about.

### B. An allowlist of operation kinds

Let reads through under `extract` and the manifest-only operations, reject under `run` / `reanalyze` / `replace-artifact` / `delete-*`. Rejected: it fixes the `extract` case and nothing else. A case-wide `run` still blocks host a until host c finishes, which is the requirement this decision exists for.

### C. Take the write scope from CLI arguments

Publish `--host-id` / `--artifact-id` as the scope. Rejected: `run` has no scope argument, and a differential `run` decides per host from `_meta.json` which hosts it will touch; an argument-derived declaration cannot guarantee the actual write range. The Scheduler's resolved task list can, and it is available before the first dispatch.

### D. A short-lived shared lock on the reader side

Have the reader hold a reader lock during the read so that F₁/F₂ become unnecessary. Rejected: `run.lock` is an `O_EXCL` existence lock with no reader concept; a crashed reader would leave a lock the policy refuses to reclaim automatically (7章「異常終了時」); a `start_analysis` arriving mid-read would be refused instead of waiting; and a reader lock cannot span the page boundary between two tool calls, so it would remove only the F₂ comparison.

### E. Infer host completion from `status.json`

Treat a host as done when its tasks in `status.json` are all terminal. Rejected: before its tasks are listed, `status.json` cannot distinguish "not yet started" from "nothing will run", and `_meta.json` writes lag the worker's exit. `write_hosts` is an explicit signal from the only process that knows, written after the parent has finished the host's files.

### F. Return one page during a run, marked as unstable

The previous design. Rejected for the reasons in Context: it keys on lock presence, and a marked-unstable page is not something an investigation can act on, while the marking machinery reaches every paged tool.

## Consequences

### Positive

- A completed host is readable, with cursors, while other hosts are still being analysed; the whole case is readable during `extract`.
- The reader has one linear protocol (lock, F₁, read, lock, F₂) instead of a decision table, and every `PagedEnvelope` drops a field that was constant for most tools.
- `E_QUERY_STORE_BUSY` is a wait, not a restart; `E_QUERY_STORE_CHANGED` has a single meaning.
- Missing `write_hosts` is the safe reading, so CLI and Scheduler support can land incrementally without ever admitting a read that the previous design would have degraded.

### Negative

- The Scheduler gains two responsibilities: hoisting the skip decision ahead of dispatch and rewriting the lock as hosts finish. Until both exist, `run` publishes nothing and the whole case is refused for its duration.
- A query without `host_id` is refused for as long as any host is still being written. The caller narrows by `details.write_hosts` or waits; `query_by_intent` in particular is scoped per host during a run.
- `count_only` during an intersecting write is refused rather than answered approximately.

## Revisit When

`status.json` gains a finer write granularity than the case (7章「ケース実行ロック」), which would make a store-level scope as cheap as a host-level one; or an operation appears that writes normalized stores without holding the case run lock, which would break the invariant every part of this decision relies on.

## References

- `docs/mcp/02-query-contract.md`「書き込みスコープとの交差」「読み取り区間の観測プロトコル」
- `docs/design/07-job-scheduler.md`「書き込みスコープ」
- `docs/design/14-quality-and-ops.md` PAGE-012, PAGE-014, PAGE-016, PAGE-020, PAGE-032〜PAGE-035
- ADR-0022 (superseded by this record), ADR-0023
- `docs/reviews/DR-021.md`, `docs/reviews/CR-053.md` (F-0041)
