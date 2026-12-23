# ADR-0001: Process Model for Task Execution

- Status: Accepted
- Date: 2026-08-22
- Scope: `docs/design/07-job-scheduler.md`「並列化の方針」

## Context

The scheduler runs `host × artifact × capability × runner` tasks in parallel, bounded by `max_workers`. A runner's normalization work (CSV/JSONL → `normalized.sqlite`) is CPU-bound and cannot be parallelized across threads that share the GIL, so it requires process isolation. The original design specified flattening every combination into a single task list and submitting it to a `ProcessPoolExecutor`.

In operation we observed Python processes at 0% CPU lingering until the run finished. Measurements on a 16-core machine (`concurrency.max_workers: auto` resolving to 8) with a 13-task case:

| Time (relative to run start 02:58:46) | State                                                              |
| ------------------------------------- | ------------------------------------------------------------------ |
| +0.3s                                 | 8 tasks submitted; all 8 worker processes are up                   |
| +8.4s                                 | 12 of 13 tasks complete; only the long MFTECmd tasks remain        |
| +8.4s to +169s                        | 5 processes stay resident without advancing CPU time by even 1 ms  |
| +169s                                 | The run ends; only here are all processes released                 |

The five resident processes held 37 / 38 / 44 / 45 / 86 MB RSS (~250 MB total), and their CPU time was completely unchanged across the 118-second observation window. Of the 2m49s run, 2m41s (95%) was spent in this state.

The cause is that CPython's `ProcessPoolExecutor` has no shrink mechanism. Workers are only reused; once idle, they are not released until `shutdown()` — the exit of the `with` block, that is, the completion of the case run. Chapter 14 specifies runtime resource ceilings (parent process RSS ≤ 2 GB, ≤ 6 GB per worker process, ≤ 28 GB total), and since an analysis can run for an hour, this residency permanently inflates the effective peak.

The same investigation also found that the PID displayed by `--background` pointed at a relay process and disagreed with the lock holder. That is a correction independent of the process model; chapter 7「表示するワーカーPIDの定義」is its source of truth.

## Decision

**Start one dedicated child process per task, and limit its lifetime to that task's execution.** The parent waits in threads, and the child process start method is fixed to `spawn` on every platform.

The implementation has each thread of a `ThreadPoolExecutor(max_workers)` use a throwaway `ProcessPoolExecutor(max_workers=1, mp_context=spawn)` for exactly one task. The serial-execution contract within a capability group (`_GroupedTaskQueue`) and the submit/wait loop are unchanged.

## Alternatives Considered

### A. Keep the pool

Rejected. The residency described above is precisely what this approach produces, and no configuration avoids it. The only workaround is `--max-workers 1` (the sequential path), which gives up all parallelism.

### B. `max_tasks_per_child=1`

Rejected. **Measured and confirmed ineffective.** With 2 tasks running, the process count stayed at 8. CPython's `_ExecutorManagerThread.run` calls `_adjust_process_count()` when it detects a worker exiting and immediately starts a replacement. It is also rejected with `ValueError` under the `fork` context (CPython gh-90622). It limits memory accumulation within a single worker, but does nothing about the process count, which is the problem here.

### C. Cap `max_workers` by task count or group count

Rejected. It lowers the process count at startup, but the problem is the tail at the end of the run, not the initial size. The measured case had 13 tasks and 12 groups, both above `max_workers=8`, so this would not remove a single process.

### D. Threads only (giving up process isolation)

Rejected. The normalization work is CPU-bound and would serialize under the GIL. `mft_entries` processes 788,693 records in a single task.

### E. Keep using `fork`

Rejected. The parent holds threads, so Linux's default `fork` risks deadlock on locks that are not released on the child side. CPython treats this as a known problem and rejects `max_tasks_per_child` under `fork` for the same reason. Fixing on `spawn` also aligns behavior across platforms, which makes results verified on Windows portable to Linux.

## Consequences

### Positive

- The number of live processes matches the number of running tasks. After the fix, measurement followed 4 → 3 → 2 → 1, and at every observed point every live process was still advancing its CPU time (zero residency).
- Memory is fully returned to the OS when a task ends. Peak memory becomes predictable as "the sum of the real memory of concurrent tasks," which makes chapter 14's resource ceilings easier to measure against.
- State is isolated between tasks. Module-level caches, unreleased handles, and heap fragmentation do not carry over to the next task.
- The blast radius of a crash is confined to one task. With a pool, a worker crash can propagate to the entire pool as `BrokenProcessPool`.

### Negative

- Every task pays for interpreter startup and package imports. Measured at 0.21 s per task: 2.7 s in total for the 13-task case, roughly +0.3 s of wall clock at 8-way parallelism. Against the 237 s of `file_timeline` alone, this is noise. No controlled wall-clock benchmark was run, however.
- On Linux the start method changes from `fork` to `spawn`, making child initialization heavier. Picklability of the values passed becomes an explicit requirement, though Windows already used `spawn`, so this is not a substantively new constraint.

### Neutral

- Everything stays within the standard library; no dependency is added. The diff is 2 implementation files and about 30 lines.

## Revisit When

Per-task execution time drops below a second while the count per case grows into the hundreds or thousands. Measurements already show `volume_info` at 13 ms and `LECmd` at 0.5 s, neither of which justifies the startup cost on its own. Today the total stays within noise, but once case layouts appear where a single host registers hundreds of small artifacts, consider a hybrid: dedicated processes for long tasks and a pool for short ones.

## References

- `docs/design/07-job-scheduler.md`「並列化の方針」「ワーカープロセスの制約」「表示するワーカーPIDの定義」
- CPython `concurrent/futures/process.py`: `_adjust_process_count` / `_safe_to_dynamically_spawn_children` / the `fork` incompatibility of `max_tasks_per_child`
- `tests/test_scheduler.py::test_scheduler_gives_each_task_its_own_process` (regression test requiring 4 distinct task process PIDs for 4 tasks with 2 workers)
