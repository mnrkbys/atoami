# ADR-0016: Detach the Background Worker from the Launching Console

- Status: Accepted
- Date: 2026-08-27
- Scope: `docs/design/07-job-scheduler.md`「バックグラウンド実行」, `artifact_processor/cli/background.py`

## Context

`run --background` reserves the case, spawns a worker that re-enters the same handler, prints the operation id and the log location, and exits. The whole point of the mode is that an analysis — which this chapter notes can run for sixty minutes — outlives the CLI invocation that started it.

The launcher spawned that worker with no `creationflags`, so on Windows the worker inherited the launching terminal's console. Console control events are delivered by console attachment, not by parent-child relationship, and attachment is unaffected by the parent exiting. Measured on Windows 11 against this project's virtualenv, a worker spawned that way shares its launcher's console — `GetConsoleProcessList` reports both — and is killed by `CTRL_BREAK_EVENT` sent to that console and by closing the console window, minutes after the launcher itself has gone. An operator who starts a background run and then closes the terminal loses the run, and the reservation recorded in `run.lock` stays behind.

The failure is invisible until it happens: the launch message is printed, the operation id is real, and the log directory exists.

## Decision

Give the worker its own console with no window: `creationflags=CREATE_NO_WINDOW` on Windows, `start_new_session=True` on POSIX, and no stdin on either.

`CREATE_NO_WINDOW` was measured to keep the worker out of the launcher's console process list, to survive both `CTRL_BREAK_EVENT` and the close of the launching console window, and to leave the worker with a console that the external tools it starts can attach to, with no window of its own.

The boundary this establishes stops at the console. A caller that puts the CLI inside a kill-on-close job object still takes the worker down with it; see alternative C.

## Alternatives Considered

### A. `DETACHED_PROCESS`

Rejected. It detaches the worker as intended, but was measured to produce a *visible* console window.

The cause is the relay that 「表示するワーカーPIDの定義」 already records: `.venv/Scripts/python.exe` does not run the analysis, it starts the real interpreter as a child and waits. `DETACHED_PROCESS` leaves the relay with no console at all, and Windows then allocates a fresh console — with a visible window — for the console-subsystem child the relay creates. Measured: `GetConsoleWindow()` non-zero, `IsWindowVisible` true, and that console holding the real interpreter alone.

A stray window per background run is not merely cosmetic. Closing it delivers `CTRL_CLOSE_EVENT` to the worker, so this option hands the operator a new way to cause exactly the failure it was chosen to prevent.

### B. `CREATE_NEW_PROCESS_GROUP`

Rejected, having been measured not to work. It places the worker in a new process group, which suppresses Ctrl+C for it, but it does not change console attachment: the worker still appeared in the launcher's console process list, and both `CTRL_BREAK_EVENT` and closing the console window still killed it. Detachment, not group membership, is what the guarantee rests on.

### C. Add `CREATE_BREAKAWAY_FROM_JOB` to cover the job-object path

Rejected as out of scope. Where the caller places the launcher in a job object carrying `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` — CI runners and some terminal integrations do — closing the job reaches the worker independently of any console, and `DETACHED_PROCESS` and `CREATE_NO_WINDOW` were both measured to die with it. Only `CREATE_BREAKAWAY_FROM_JOB` escapes, and only when the job itself was created with `JOB_OBJECT_LIMIT_BREAKAWAY_OK`; against a job without that flag the spawn was measured to succeed and stay inside the job, so the flag buys nothing in precisely the case one would want it.

The intent differs as well. A runner that wraps the pipeline in a kill-on-close job is deliberately reclaiming every descendant when it finishes, and a worker that broke away would keep writing into a case directory after the environment owning it had gone.

### D. Keep the inherited console and handle the control events in the worker

Rejected. `CTRL_CLOSE_EVENT` grants only a few seconds before the system terminates the process, so a handler would either abandon the analysis anyway or race that deadline while holding `run.lock`. It would also leave Ctrl+C in the launching terminal able to interrupt an unrelated background run, which `cancel` already handles with a defined completion condition.

## Consequences

### Positive

- Closing the launching terminal, or pressing Ctrl+C or Ctrl+Break in it, no longer stops a background run.
- Nothing new appears on screen: the worker's console has no window, and the tools it starts inherit that console rather than opening windows of their own.
- Cancellation is untouched. `taskkill /F /T`, which 「外部ツールの停止」 relies on, was measured to reach a grandchild running under a windowless console.
- The guarantee holds across the console hosts Windows ships, not only the classic one. It was measured against `conhost.exe`, against a real Windows Terminal window closed by its own close button, and against a bare pseudoconsole shut with `ClosePseudoConsole` — the path the VS Code integrated terminal and OpenSSH take, in which no window is involved at all. Every host was run against a control spawned the old way, and the control died in all of them. A launcher that holds no console itself, as a service or a scheduled task would, still produces no window.

### Negative

- `cancel` becomes the only way to stop a background run. That is the intent, but an operator reaching for Ctrl+C in the launching terminal now has to use `cancel`, or `unlock` once the worker is gone.
- A worker that hangs is no longer collected when its terminal closes, so a stale `run.lock` can outlive the session that created it. 「異常終了時」 already assigns that case to `unlock` and declines to reclaim locks automatically.
- The job-object path is unchanged: a caller that wraps the CLI in a kill-on-close job still takes the worker down with it. None of the console hosts measured placed the launcher in a job object at all, so this remains a property of the calling environment — a CI runner, say — rather than of the terminal.

## Revisit When

The launcher stops going through the virtualenv relay `python.exe`. With the real interpreter started directly, `DETACHED_PROCESS` would no longer allocate a visible console, and it expresses the intent more precisely than borrowing a window-suppression flag. Also revisit if the project acquires a caller that must survive a kill-on-close job object.

## References

- `docs/design/07-job-scheduler.md`「バックグラウンド実行」「表示するワーカーPIDの定義」「異常終了時」「外部ツールの停止」
- `docs/design/11-entrypoints.md` 11.1節（`cancel`・`unlock`）
- `artifact_processor/cli/background.py`
- ADR-0001 (`docs/adr/0001-task-process-model.md`)
