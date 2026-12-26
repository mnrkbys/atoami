# ADR-0280: End a Task Process When Its Parent Process Dies

- Status: Accepted
- Date: 2026-12-26
- Scope: `docs/design/07-job-scheduler.md`「並列化の方針」, `docs/design/14-quality-and-ops.md` 14.101, `atoami/core/scheduler.py`

## Context

The Scheduler runs each task in a child process of its own (a `spawn` `ProcessPoolExecutor` of one worker). When the parent was killed, the child was not told. In a real `reanalyze` on Linux, the parent was sent `SIGKILL` while Volatility ran: the child and Volatility went on, the child then wrote `normalized.sqlite` and `raw/`, and it was still waiting on the pool's queue 90 seconds later. A test program using the same way of starting children showed the same on Windows with `TerminateProcess`.

The case run lock records the parent only. An operator who confirms that the parent is gone and runs `unlock` can start a `run` that writes the same files as the child that is left.

[ADR-0081](0081-tie-each-tool-s-lifetime-to-its-worker.md) ties external tools to the worker that starts them, which helps only when the worker ends.

## Decision

**The task process ties itself to the parent in the pool's initializer, so that the kernel ends it when the parent ends.**

- Windows: the parent creates, for each task, a uniquely named job object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`. The task process opens the existing job, assigns itself to it and closes its own handle. The parent holds the only handle, not inheritable, and closes it after the task process has ended.
- Linux: the task process sets `prctl(PR_SET_PDEATHSIG, SIGKILL)` and exits if its parent has already changed or has closed the pipe that reports its end (a dying process closes it a moment before its children are handed to another).
- A task process whose parent is already gone exits without taking a task.
- A tie that fails while the parent is alive is logged, and the task runs without it, as for a tool (ADR-0081).

No cleanup runs: what is left is what a kill of the whole process tree leaves, which the next run already handles. The mechanisms are the ones [ADR-0081](0081-tie-each-tool-s-lifetime-to-its-worker.md) uses for external tools, and the job definitions are shared with that code.

Measured with a test program that starts children in the same way: after the parent was killed, the child was gone within 0.02 s on Linux and about 0.6 s on Windows (the figures include the polling), while running Python code, inside an SQLite query and inside a C call that holds the GIL. On Windows, a tool started by a process in such a job ended with the parent both while still suspended and after it was assigned to a job of its own, and that nested job kept its memory limit and could be terminated.

## Alternatives Considered

### A thread in the task process that waits for the parent and calls `os._exit`

One standard-library mechanism for both platforms. Rejected: the thread cannot run while another holds the GIL, so a task process inside such a C call would write on after its parent.

### Put the parent into a job object

Rejected: everything the parent starts would fall under the same rule, including what is meant to outlive it.

### Assign the task process from the parent

Rejected: it needs the process handle, which the executor gives only through private attributes.

### Let `unlock` or the next run find and stop the children

Rejected: the lock records no child, process IDs are reused, and the children would keep writing until then.

## Consequences

- A task process is not ended at the instant its parent dies; it may write during the short time the kernel takes. What is promised is that a process left behind ends soon.
- On Linux the signal follows the thread that created the task process. Today that is the thread that submits the task and waits for it; if `ProcessPoolExecutor` changes this, a task ends while its parent is alive, which the tests of a normal run detect.
- Descendants that a tool starts on Linux, and a process whose tie failed, are not stopped.
- A background worker and an ad-hoc job worker are started detached on purpose and are not affected.

## Revisit When

A change lets `run.lock` be reclaimed without the operator. That needs a way for the next operation to confirm that no task process is left (such as an OS lock that each of them holds).

## References

- [ADR-0081](0081-tie-each-tool-s-lifetime-to-its-worker.md)
