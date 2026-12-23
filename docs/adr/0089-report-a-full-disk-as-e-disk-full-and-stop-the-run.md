# ADR-0089: Report a Full Disk as `E_DISK_FULL`, and Stop the Run When It Fills or Its State Cannot Be Written

- Status: Accepted
- Date: 2026-10-23
- Scope: `docs/design/14-quality-and-ops.md` 14.2「容量不足の判定」・14.25, `docs/design/07-job-scheduler.md`「タスク失敗時のケース実行継続（run-to-completion）」「障害時の扱い」, `docs/design/05-configuration.md`（MCPの一時領域）, `docs/design/08-runner-contract.md`「外部ツールの出力と空き容量」, `docs/design/11-entrypoints.md` 11.1, `docs/mcp/03-error-model.md`「資源」

## Context

A run of `ntfs_metadata_dir` on a case placed on a 512 MB ext4 loopback (2026-10-23, `main` = `ed7b09d`) showed how the tool behaves when the disk fills:

1. Writing `status.json` raised `OSError` (ENOSPC) from `store._save` → `_atomic_write_json`. The scheduler does not catch it, so the run ended with a traceback: no `task_run_finish`, no `case_run_complete`, `_meta.json` left at `running`, the remaining tasks never started. In parallel mode the results of tasks still in flight are never applied. The CLI catches only `FileNotFoundError`, `RuntimeError`, `TypeError` and `ValueError`; a plain `OSError` or `sqlite3.Error` escapes.
2. With the disk full, MCP could not read even completed stores: a `mode=ro` reader of a WAL database must create the `-shm` file, and the failure came back as `E_INTERNAL`. Freeing space made the stores readable again.
3. `create-case` and `add-host` ended with a traceback (`case.yaml` intact).
4. MFTECmd exits 0 when it can no longer write, leaving its JSON Lines cut short. A cut inside a line is rejected by the JSON reader; a cut at a line boundary is accepted. Ten runners read JSON Lines, CSV or TSV and none can tell such a cut from the end of the output.
5. Nothing distinguishes a full disk from other failures. 14.2 lists `E_DISK_FULL` under `SYSTEM`, but no code produces it; the same holds for `E_STATUS_SYNC_FAILED` under `STORE`.

What already worked: the store write failure was `E_NORMALIZED_WRITE_FAILED`, the previous results were not damaged, a differential run re-ran only failed and `running` tasks, and no child process or `run.lock` was left behind.

## Decision

1. **One predicate decides that a failure is a full disk.** An exception is a full disk when it or any exception in its `__cause__`/`__context__` chain is an `OSError` with errno `ENOSPC` or `EDQUOT` (Windows' disk-full errors arrive as `ENOSPC`), or an `sqlite3.Error` whose `sqlite_errorcode` is `SQLITE_FULL`. The Worker's failure classification, the scheduler, the CLI and MCP all use it.
2. **`E_DISK_FULL` takes precedence over the code of the stage that failed.** A runner that raises `E_NORMALIZED_WRITE_FAILED: …` from a full-disk `sqlite3.Error` is recorded as `E_DISK_FULL`; the message keeps the original text, so the stage stays visible. `retryable` is the `SYSTEM` default, `false`: re-running unchanged fails the same way until someone frees space.
3. **Where the error does not say so, free space below 16 MiB on the filesystem concerned is a full disk.** This applies at two places:
   - After a runner returns, successfully or not, the Worker checks the filesystem holding the Capability directory. Below the threshold the task fails with `E_DISK_FULL`, because an external tool may have stopped writing and exited 0, or exited non-zero for want of space. Rows the runner committed stay, and the completion marker becomes `failed` like any failed task's, so readers get `W_QUERY_SOURCE_NOT_COMPLETED` and the next run re-runs the task.
   - When MCP fails to open or read a store with `sqlite3.Error` or `OSError`, it checks the filesystem holding the store. Below the threshold it returns `E_DISK_FULL`; otherwise `E_INTERNAL` as before.

   The threshold is a constant, not a setting.
4. **A full disk stops the run from submitting tasks.** Once a task ends with `E_DISK_FULL`, the scheduler submits nothing further, waits for the tasks in flight and applies their results, and ends the run as failed with `E_DISK_FULL`. Tasks never submitted keep their state; a `run` after freeing space resumes from them, since completed tasks are skipped.
5. **When the scheduler cannot write the run's state, it stops the same way instead of raising.** A failed write of `status.json` or `run.lock` (including the warnings appended as a fallback for a failed operations-log write) stops submission. Results of tasks in flight are then written to `_meta.json` only, and the run ends as failed with `E_STATUS_SYNC_FAILED`, or `E_DISK_FULL` when decision 1 holds. If this happens before the first task, no task runs. The next differential run rebuilds `status.json` from `_meta.json` (chapter 7「整合」). `case_run_complete` is recorded on a best-effort basis, as it already is. A failed publication of the write scope leaves `run.lock` with the set published before it; since nothing more is submitted, no store outside that set is written. A full disk while creating or adopting `run.lock` starts nothing and releases the reservation with `operation_aborted` carrying `E_DISK_FULL`.
6. **The CLI turns a full disk into an error line.** The top-level handler also catches `OSError` and `sqlite3.Error`; when decision 1 holds it prints `ERROR: E_DISK_FULL: …` with a line telling the user to free space and run the command again (`run` continues where it stopped), and exits 1. Other `OSError`s keep their current behavior. `save_case_manifest` removes its temporary file on failure, as `_atomic_write_json` does.
7. **The Worker classifies a failure to remove the previous raw output before the runner starts** as `E_RAW_WRITE_FAILED` (or `E_DISK_FULL`), instead of letting it end the run when the Worker runs in the scheduler's process.

## Alternatives Considered

- **Keep the stage code and mark the disk-full cause elsewhere** (in the message or the operations log's `details`). Rejected by the user: neither a person reading `status` nor an MCP client could tell a full disk from other store failures by code.
- **Keep submitting tasks after a full disk.** This is what happens for other failures. Rejected by the user: almost every following task fails the same way, and each run of an external tool can leave another truncated output.
- **Check the end of each tool's output by format.** A JSON array's closing bracket can be checked, but JSON Lines, CSV and TSV have no end marker; a cut at a line boundary looks like the end. It cannot cover the tools that matter.
- **Recognize only errno and `SQLITE_FULL`.** Rejected by the user: it leaves the truncated output of a tool that exits 0 undetected and the `-shm` failure in MCP as `E_INTERNAL`. SQLite does not report a failed `-shm` creation with one stable code, so the error alone cannot identify it.
- **Check free space before writing.** Rejected for 14.1 on 2026-10-23 (only document that dense input can exceed the temporary-disk limit); a check before the write does not bound what the write uses.

## Consequences

- A full disk ends a run with one code, a message naming where it failed, and instructions; no traceback.
- With less than 16 MiB free, a task whose tool produced complete output is still recorded as failed. Freeing space and re-running fixes it.
- A runner that frees space before it returns (pstrings' temporary files) can hide a full disk from the check in decision 3. A tool that fails for want of space usually exits non-zero, which still fails the task.
- `E_META_SYNC_FAILED` and the other stage codes now appear only when the cause is not a full disk.

## Revisit When

- A tool is found that exits 0 on a full disk and frees its own temporary space before exiting, so the free-space check misses it.
- The threshold causes failures on disks that are merely near full in normal use.

## References

- `docs/design/14-quality-and-ops.md` 14.2, 14.25
- `docs/design/07-job-scheduler.md`「障害時の扱い」「整合」
- ADR-0051 (rebuilding `status.json` from `_meta.json` in the skip decision)
- ADR-0050 (`W_QUERY_SOURCE_NOT_COMPLETED`)
