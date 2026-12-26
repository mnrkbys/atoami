# ADR-0280: End a Task Process When Its Parent Process Dies

- Status: Accepted
- Date: 2026-12-26
- Scope: `docs/design/07-job-scheduler.md`「並列化の方針」, `docs/design/14-quality-and-ops.md` 14.101, `atoami/core/scheduler.py`

## Context

The Scheduler runs each task in a child process of its own (a `spawn` `ProcessPoolExecutor` of one worker). When the parent was killed, the child was not told. In a real `reanalyze` on Linux, the parent was sent `SIGKILL` while Volatility ran: the child and Volatility went on, the child then wrote `normalized.sqlite` and `raw/`, and it was still waiting on the pool's queue 90 seconds later. A test program using the same way of starting children showed the same on Windows with `TerminateProcess`.

The case run lock records the parent only. An operator who confirms that the parent is gone and runs `unlock` can start a `run` that writes the same files as the child that is left.

[ADR-0081](0081-tie-each-tool-s-lifetime-to-its-worker.md) ties external tools to the worker that starts them, which helps only when the worker ends.

## Decision

**The pool's initializer starts a daemon thread in the task process that waits for the parent (`multiprocessing.parent_process().join()`) and then ends the process with `os._exit`.** A process whose parent is already gone when it initializes exits without taking a task.

No cleanup runs: what is left is what a kill of the whole process tree leaves, which the next run already handles. The tools of the process end with it (ADR-0081).

Measured with the test program: the child was gone 0.02 s after the kill on Linux and about 0.6 s on Windows (the figure includes the polling), both while running Python code and inside an SQLite query. A child inside one C call that holds the GIL ended when that call returned.

## Alternatives Considered

### `PR_SET_PDEATHSIG` in the task process (Linux)

The kernel kills the process whatever it is doing, including a call that holds the GIL. Rejected: Windows would still need another mechanism, and the signal follows the thread that created the process, which is chosen inside `ProcessPoolExecutor`; a change there could kill a task whose parent is alive.

### A Windows job object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`

Also independent of the GIL. Rejected: assigning the task process needs its handle, which the executor gives only through private attributes, and assigning the parent instead puts everything it starts under the same rule. Linux would still need another mechanism.

### Let `unlock` or the next run find and stop the children

Rejected: the lock records no child, process IDs are reused, and the children would keep writing until then.

## Consequences

- The same code serves Linux and Windows, using public APIs only.
- A task process inside a long C call that holds the GIL outlives its parent until the call returns.
- Descendants that a tool starts on Linux are still not stopped (ADR-0081).
- A background worker and an ad-hoc job worker are started detached on purpose and are not affected.

## Revisit When

A runner makes long calls that hold the GIL and write files.

## References

- [ADR-0081](0081-tie-each-tool-s-lifetime-to-its-worker.md)
