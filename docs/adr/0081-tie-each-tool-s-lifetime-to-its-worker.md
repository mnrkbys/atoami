# ADR-0081: Tie Each External Tool's Lifetime to the Worker That Started It

- Status: Accepted
- Date: 2026-10-21
- Scope: `docs/design/07-job-scheduler.md`「外部ツールの停止」, `docs/design/08-runner-contract.md`「MEMORY_DIRの処理方針（Volatility Runner）」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.21, `artifact_processor/runners/tool_exec.py`

## Context

Each task runs in its own worker process (7章). The worker starts external tools through `run_tool` and `run_tool_to_file`, inside a process-tree boundary: a job object on Windows, a new session on POSIX. The worker stops that tree on cancellation and on timeout. Nothing stops it when the worker itself is killed, so the tool keeps running.

The Volatility warm-up is serialized by an OS file lock (ADR-0080's mechanism, adopted for the warm-up afterwards). The OS releases the lock when the worker ends. The reviewer reproduced the consequence: with the holder's worker killed, its Volatility process kept running, and the next task started a second warm-up that could write the same symbol cache concurrently. The issue was recorded in 12章「外部ツールの寿命がワーカーに結び付いていないこと」. The user asked for it to be fixed.

## Decision

1. A tool stops when the worker that started it ends.
2. Windows: the job object gets `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` before the suspended tool is assigned to it. Only the worker holds the job handle; it is not inheritable. When the worker ends, the handle closes and every process in the job is killed, descendants included.
   - When the tool exits normally and leaves descendants in the job, they are killed when the worker closes the handle. This follows from the flag and is accepted: 7章「キャンセル完了条件」 already treats a surviving descendant as unfinished.
   - If setting the limit fails, the job is still used as the stop boundary; only the lifetime tie is lost.
3. Linux: in the child, before `exec`, the tool sets `prctl(PR_SET_PDEATHSIG, SIGKILL)`. If the parent has already changed by then, the child exits without `exec`.
   - The signal follows the thread that created the child, so the thread that starts a tool waits for it to end. The existing wait already does this.
   - Only the direct child gets the signal. Descendants of the tool are not covered, and after a normal exit nothing is done to them, as before.
4. Other POSIX platforms are not tied. The execution platforms are Windows and Linux (ADR-0027).

## Alternatives Considered

- **Record the running tool's pid next to the warm-up lock, and have the next task check that it is gone.** Rejected:
  - It protects only the warm-up, not every tool.
  - It is the pid liveness check 7章「異常終了時」 avoids, because of pid reuse and per-platform branches.
- **Also kill the process group on Linux after a normal exit, to match Windows.** Rejected:
  - The group id is the tool's pid. Once the tool is reaped, the id is free, and Volatility starts plugins in parallel. If the id is reused by another tool's new session, `killpg` would stop an unrelated tool.
  - A descendant can leave the group with `setsid`, so it still would not match the job object's guarantee.
  - None of the current tools (Volatility, EZ Tools on .NET, Hayabusa, evtx_dump) leave descendants behind.
- **Leave it as an open issue until an orphan or a broken cache is observed** (the earlier revisit condition). Rejected by the user.

## Consequences

- Killing a worker no longer leaves its tool running, so the warm-up lock protects the Volatility process as well as the worker.
- On Windows, a tool's descendants never outlive the tool's run.
- On Linux, the launch goes through a `preexec_fn`. The worker starts tools from several threads (Volatility's plugin pool). The function only calls a `prctl` resolved before the fork, and `getppid`.
- On Linux, a tool's own descendants can still outlive a killed worker.

## Revisit When

- A tool that starts descendants is added on Linux.
- A tool needs a helper process that outlives its run.

## References

- [ADR-0027](0027-select-runners-by-execution-platform-in-config.md)
- [ADR-0080](0080-share-one-ese-log-replay-per-database.md)
