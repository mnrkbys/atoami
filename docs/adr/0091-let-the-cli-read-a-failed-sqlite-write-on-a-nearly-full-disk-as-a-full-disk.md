# ADR-0091: Let the CLI Read a Failed SQLite Write on a Nearly Full Disk as a Full Disk

- Status: Accepted
- Date: 2026-10-23
- Scope: `docs/design/14-quality-and-ops.md` 14.2「容量不足の判定」・14.25, `docs/design/11-entrypoints.md` 11.1「容量不足の表示」

## Context

ADR-0089 decided that a failure is a full disk when its exception chain holds `ENOSPC`/`EDQUOT` or `SQLITE_FULL` (decision 1), and that, where the error does not say so, free space below 16 MiB decides it, at two places: after a Runner returns, and when MCP fails to read a store (decision 3). The CLI uses decision 1 only (decision 6).

The first run on Windows (2026-10-23, `main` = `f112506`, a 200 MB NTFS VHDX filled to 0 bytes free) showed that SQLite on Windows does not report a full disk with one code:

- `add-host` wrote `case.yaml` (NTFS keeps a small file inside its MFT record, so it needs no free cluster) and then failed to append to the operations log with `SQLITE_IOERR` ("disk I/O error").
- `create-case` failed to append its `case_create` record with `SQLITE_FULL` ("database or disk is full").
- Creating a new database in a probe failed with `SQLITE_CANTOPEN` ("unable to open database file").

Plain file writes did report `ENOSPC` (Python maps `ERROR_DISK_FULL` to it). So on Windows a full disk reaches the CLI as a SQLite error whose code may or may not be `SQLITE_FULL`. When it is not, a command that cannot complete on a full disk (`create-case`, whose `case_create` record is a completion condition, 4.1節) prints `E_STATE_AUDIT_LOG_FAILED` instead of `E_DISK_FULL` and gives no hint to free space. ADR-0089 already met the same ambiguity in MCP (the failed `-shm` creation) and answered it with the free-space check.

## Decision

1. **The CLI applies the free-space check of ADR-0089 decision 3 as a third place.** When a case-scoped subcommand (one with `--cases-dir` and `--case-id`) fails, decision 1 does not hold, and the exception or its `__cause__`/`__context__` chain holds an `sqlite3.Error`, the CLI measures the free space of the filesystem holding the case directory (the nearest existing parent when the directory is not there yet, as for `create-case`). Below 16 MiB, the failure is printed as `ERROR: E_DISK_FULL: <original message>` with the guidance of 11.1, exit code 1, as for decision 1.
2. **Only `sqlite3.Error` triggers the check, not `OSError`.** A file write reports a full disk as `ENOSPC` on every platform the tool runs on, so decision 1 already covers it. An `OSError` such as `FileNotFoundError` on a nearly full disk is not caused by the disk, and reading it as a full disk would send the operator to free space instead of fixing the path.
3. Nothing else changes. Warnings of best-effort records (`W_OPERATION_LOG_WRITE_FAILED` after a successful `add-host`, for example) stay warnings; the scheduler and the Worker keep their own rules (decisions 3 to 5 of ADR-0089).

## Alternatives Considered

- **Keep the CLI on decision 1 only.** On Windows `create-case` on a full disk would keep failing as `E_STATE_AUDIT_LOG_FAILED` whenever SQLite reports `SQLITE_IOERR` or `SQLITE_CANTOPEN`: it still stops cleanly with exit code 1 and no traceback, but the code and the missing guidance point away from the cause. The user chose to extend the check.
- **Treat `SQLITE_IOERR` and `SQLITE_CANTOPEN` as a full disk outright.** Both also mean a broken disk, a permission problem or a locked file; without the free-space check they would be misread.
- **Check free space for every failure, `OSError` included.** See decision 2.

## Consequences

- A case-scoped command that fails on SQLite on a nearly full disk tells the operator to free space, on Windows as on Linux.
- A SQLite failure with another cause, happening while the disk also has less than 16 MiB free, is reported as `E_DISK_FULL`. The original message is kept, so the other cause stays visible, and freeing space is the first step either way.
- Subcommands that are not case-scoped (`setup-tools`, `mcp serve`, `validate-config`) are unchanged.

## Revisit When

- SQLite on Windows reports a full disk as `SQLITE_FULL` consistently, or the tool stops using SQLite for what the CLI writes.
- A non-case-scoped subcommand is found to fail on SQLite because of a full disk.

## References

- [ADR-0089](0089-report-a-full-disk-as-e-disk-full-and-stop-the-run.md)
