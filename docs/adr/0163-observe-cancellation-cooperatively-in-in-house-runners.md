# ADR-0163: Observe Cancellation Cooperatively in In-House Runners, Without a Task Timeout

- Status: Accepted
- Date: 2026-11-13
- Scope: `docs/design/07-job-scheduler.md` "検出経路", `docs/design/08-runner-contract.md` "内製Runnerのキャンセル検出", `docs/design/14-quality-and-ops.md` 14.48

## Context

A cancellation request is observed by `current_operation_canceled()`, which only three places call: `tool_exec` (while an external tool runs), the extractor and the ad-hoc memory worker. Of the 31 runners in the dispatch table, 20 drive no external tool (the in-house parsers: SCCA Prefetch, `$LogFile`, `$J`, `$SDS`, SRUM, UAL, browsers, ShellBags and others). Their work never passes a check point: the base runner, the flat merge and the child merge have none, and the in-house parsers have none of their own.

Reproduced (finding F-0067 of the CA-003 audit) with `SccaPrefetchRunner`: a real cancellation request was created before the first file was parsed; both files were parsed, two rows were committed, the runner's marker became `completed`, and only then did the run end as canceled. The `cancel` command waits up to 300 seconds, and a parser that does not return cannot be stopped by the normal cancel path at all. The scheduler checks before it submits the next task, but a running task is waited for.

The worker already turns any failure message that starts with `E_CANCELED_` into a `canceled` task result.

## Decision

- **Cooperative check points only.** In-house runners observe the request at common points and at the boundaries of their own long steps, and stop by raising. A running step is not interrupted.
- **Common check points** in `BaseRunner.run` (before `_run`), in both merge paths (every row, and just before the commit), where the rows are pulled. A runner that builds its rows lazily is stopped there between two rows without any change of its own. The merge runs in one transaction, so a stop rolls back and the previous rows stay.
- **Boundary check points** through one helper, `raise_if_canceled`, called at the head of a unit of work (a file, a hive, a page, a transaction log) in the in-house runners that read inputs one by one or do a long pass before the first row. The list is in the design (docs/design/08).
- **The error code is the existing `E_CANCELED_BY_USER`.** The worker maps the `E_CANCELED_` prefix to `canceled` already, and extraction and the ad-hoc memory worker use the same code for work that is not an external tool. `E_CANCELED_DURING_TOOL_RUN` names a tool run and stays for it. No code is added to 14.2.
- **No task timeout and no forced termination** (user decision, 2026-11-13). Nothing is added to the public settings.

## Alternatives Considered

- **A task timeout or a forced stop of the worker process.** Would stop a parser that never returns, but it needs a new public setting, a lifetime and a failure meaning for a task killed mid-write (the transaction and the raw output), and would apply to long but legitimate parses of large evidence. Rejected by the user; the limit is stated in the design instead.
- **A new code such as `E_CANCELED_DURING_RUN`.** Distinguishes the stage, but the worker, the operation log and `get_operation_status` already treat `E_CANCELED_*` alike and nothing reads the stage. Not needed.
- **Checks in the common merge loop only.** Covers the row loop, but not a pre-row pass that takes minutes (the `$MFT` directory map, the ESE log replay, a whole-log pass) nor an eager list of parsed files. Rejected as the sole mechanism, kept as the base.
- **A decorator or wrapper around each runner's parsing functions.** Adds a layer that does not say where the check is, and a failure handled per item would swallow it. Explicit calls at named boundaries are clearer.

## Consequences

- A cancellation stops an in-house runner within one step of its own work, and the task ends `canceled`, not `completed`.
- A step between two check points that does not return still cannot be stopped.
- Check points must not sit inside a handler that turns a failure of one item into a warning and carries on, or the cancellation would be swallowed. Each boundary is tested for this (CIR-007).
- Reading the request costs one cached check per row; the cache interval bounds the file accesses.

## Revisit When

- A parser step is found that runs long without a boundary in the list.
- A deployment needs a bound on the time of a task that does not return.

## References

- `docs/reviews/CA-003.md` F-0067
- `docs/design/07-job-scheduler.md` "検出経路"
- `docs/design/08-runner-contract.md` "内製Runnerのキャンセル検出"
- [ADR-0001](0001-task-process-model.md)
