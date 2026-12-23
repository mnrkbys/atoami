# ADR-0051: Reconcile Inside the Differential Skip Decision and Do Not Regenerate a Missing `_meta.json`

- Status: Accepted
- Date: 2026-10-13
- Scope: `docs/design/07-job-scheduler.md`「障害時の扱い」「書き込みスコープ」「完了マーカーの検証」, `docs/design/14-quality-and-ops.md` (CST-009), `artifact_processor/core/scheduler.py` (`_apply_skip_decision`)

## Context

Chapter 07 described a "reconcile phase" run by the parent process at start-up, separate from the differential run, with three jobs: rebuild `status.json` from `_meta.json` after an interrupted run, regenerate a `_meta.json` that is missing next to an existing `normalized.sqlite` (or, if that is impossible, put the runner back on the run list), and record the counts of what it regenerated and re-queued in `operations_log.sqlite`. ADR-0024 refers to the same phase when it says the lock stays missing until the reconcile phase's `_meta.json` regeneration is done.

The code has no such phase. `_apply_skip_decision` decides each task during the batch that precedes the first dispatch, and does three things:

- a completion marker that passes verification skips the runner and rewrites its `status.json` entry from `_meta.json`, which is the first job;
- a marker that fails verification is logged as `scheduler_reconcile` (`rejected`) and the runner runs again;
- a `_meta.json` or runner entry that is missing is not logged at all, and nothing is regenerated.

The chapter and the code disagreed, and the second job in particular was never implemented. The user decided on 2026-10-13 that the chapter follows the code.

## Decision

**Reconciliation is part of the differential skip decision, applied per task under the case run lock before the first dispatch. A missing `_meta.json` is not regenerated: the runner runs again.**

- `status.json` is rebuilt from `_meta.json` for every runner the decision skips. While this batch runs the lock publishes no write scope, so MCP reads are refused with `E_QUERY_STORE_BUSY` and no half-rebuilt state is visible.
- A runner with rows in `normalized.sqlite` and no entry in `_meta.json` runs again, and one `scheduler_reconcile` entry (`result_status=rejected`, like the existing rejection) records the disagreement. A first run (no store, no entry) and a runner that joins a store only another runner of the capability has written are not disagreements and record nothing. `force=true` makes no skip decision and records nothing.
- No counts are aggregated; each decision is its own log entry.

## Alternatives Considered

### A. Implement the phase as the chapter described it (regenerate `_meta.json` from the store)

Rejected. From `normalized.sqlite` the per-runner row counts can be recovered, but not the execution window, the paths of the raw outputs, or whether the rows belong to a run that completed. A marker built from a guess can fix a partial result as a completed one, which is the defect `fix/cancel-partial-results` removed. Running the runner again always returns to a correct result, and costs only the time of one run for a case whose marker was lost.

## Consequences

### Positive

- The chapter describes what runs. There is one place, the skip decision, where `_meta.json`, the store and `status.json` are compared.
- No marker is ever written from inference.

### Negative

- A case that lost its `_meta.json` re-runs every affected runner, including the slow ones.
- ADR-0024 keeps its wording about a reconcile phase; it records the reasoning of its time and is not edited.

## Revisit When

- Losing a `_meta.json` while the store survives becomes common enough that re-running is too costly, and the missing facts (window, raw paths, completion) can be recorded elsewhere so that a marker can be rebuilt from evidence.

## References

- `docs/design/07-job-scheduler.md`「障害時の扱い」「差分実行」
- `docs/adr/0024-reject-queries-by-lock-write-scope.md`
