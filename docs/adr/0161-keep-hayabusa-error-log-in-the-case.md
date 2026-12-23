# ADR-0161: Keep Hayabusa's Error Log in the Case and Report Each Unreadable EVTX File

- Status: Accepted
- Date: 2026-11-13
- Scope: `docs/design/08-runner-contract.md` "Hayabusaの起動（HayabusaRunner）", `docs/design/14-quality-and-ops.md` 14.2 and 14.45

## Context

Hayabusa 4 writes the EVTX files it could not open to `logs/errorlog-<time>.log` under its working directory, not to stdout or stderr, and exits 0 without those files. `HayabusaRunner` started it without a working directory, so the log went to the working directory of the parent process (the MCP server, the CLI). Two things followed (finding F-0065 of the CA-003 audit):

- The only diagnostic, which names the evidence path, sat outside the case: not in the raw retention of chapter 8, not in the pre-run cleanup, not in the completion check, and at a place that depends on how the process was launched.
- An EVTX file that could not be opened ended as a task that was `completed` with 0 rows and no warning, which cannot be told from an input with nothing to report.

Reproduced with Hayabusa 4.3.1 on Linux: an invalid `Security.evtx` gave `record_count=0`, `warnings=[]` and the line `Failed to open evtx file: <path>` in `<cwd>/logs/`. From a foreign working directory the rules (`rules/`, `rules/config`) still resolve next to the executable (4,688 rules loaded) and the exit code stays 0. With an empty directory Hayabusa writes no log.

## Decision

- **Only Hayabusa changes its working directory**, to its raw output directory `raw/hayabusa/`, so the error log lands in the case under `raw/hayabusa/logs/`. `run_tool` takes an optional `cwd`; every other tool keeps the parent's working directory. The executable, `-d` and `-o` are passed as absolute paths, since a relative executable would otherwise be read against the new working directory.
- **The log is read after the run, and every `Failed to open evtx file: <path>` line becomes one `W_EVTX_FILE_UNREADABLE` warning** naming the file (relative to the artifact root when it is under it), one per file. The task stays `completed`. The line format is a module constant, as `_NO_DFIR_TIMELINE` is.
- **`-Q` is not used.** It stops the log being written, which would also stop us learning which files were skipped.
- **The raw output is declared as the directory `raw/hayabusa` and as the timeline `raw/hayabusa/hayabusa_timeline.jsonl`.** The directory makes the cleanup before each run remove `logs/` with the timeline, so a rerun never reports a stale log. The timeline keeps the completion check as it was: a completed task whose JSONL is gone is rerun, not skipped, even when the directory (and a log) survive. `logs/` is not declared: it does not exist when no file failed, so the completion check would reject every clean run.
- The warning code is new and public; it is added to 14.2 with its format and test viewpoints (14.45).

## Alternatives Considered

- **`-Q` (no error log).** Removes the stray file but drops the only notice of unreadable files. Rejected.
- **Change the working directory of every external tool.** The finding names this as a choice. Other tools write no side output there, and their cwd-relative handling (for example RECmd's plugin-detail resolution, which looks at the cwd first) would have to be re-verified for no gain. Rejected; limited to Hayabusa (user decision, 2026-11-13).
- **Name the log's location with an option.** Hayabusa 4.3.1 has no option for the error log's directory; the working directory is the only control.
- **Declare only the directory `raw/hayabusa`.** The first version of this decision did. The completion check then only sees that the directory exists, so a lost timeline is no longer rerun (finding F-0071); the timeline stays declared.
- **Declare `raw/hayabusa/logs` instead of the directory.** `logs/` is absent when no file failed, so the completion check would reject every clean run.
- **One aggregated warning for all unreadable files.** Per-file warnings name each file directly and match how other runners report per-file failures (user decision, 2026-11-13).

## Consequences

- A broken EVTX is now visible in `TaskResult.warnings`, and its log is kept with the case's raw output.
- `raw_output_paths[]` of the Hayabusa task gains `raw/hayabusa` next to the JSONL file. Cases recorded before this change list only the file; their check is unchanged, and the next run records both.
- A Hayabusa log line that does not have the `Failed to open evtx file:` form is kept in the raw log but not reported.

## Revisit When

- Hayabusa reports unreadable files on stderr or through its exit code, or offers an option for the log's location.
- Another tool is found to write side files into the working directory.

## References

- `docs/reviews/CA-003.md` F-0065
- `docs/design/08-runner-contract.md` "Hayabusaの起動（HayabusaRunner）"
- [ADR-0037](0037-require-hayabusa-4-and-its-dfir-timeline-command.md)
