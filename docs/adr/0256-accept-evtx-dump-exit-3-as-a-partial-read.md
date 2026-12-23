# ADR-0256: Accept `evtx_dump` Exit Code 3 as a Partial Read

- Status: Accepted
- Date: 2026-12-14
- Scope: `docs/design/08-runner-contract.md`「evtx_dumpの終了コード」, `docs/design/14-quality-and-ops.md` 14.2, `docs/mcp/06-evidence-access.md`「Windowsイベントログ」, `artifact_processor/runners/evtx/evtx_dump.py`, `artifact_processor/runners/files/file_job.py`, `artifact_processor/runners/tool_exec.py`, `config/setup-tools.lock.yaml`

## Context

The EVTX runner and the ad-hoc `evtx_dump.records` job accepted exit code 0 and nothing else. `evtx_dump` 0.15.1 exits 0 after printing "Failed to dump the next record" for a damaged chunk or record. From 0.16 it exits **3** when records or chunks of a file could not be read, after writing what it did read (1 is a failure, 2 a bad argument). Pinning 0.17.0 without a change would make every damaged log a failure of the whole task (`E_TOOL_EXEC_FAILED`), and the readable records of that log would be lost with it.

Measured on the 86 EVTX files of IR05 with 0.15.1 and 0.17.0: every file exits 0 with identical JSONL (no row changes for intact logs). On damaged copies of `Security.evtx` (a chunk magic overwritten, record bytes overwritten, a file truncated mid-chunk) 0.15.1 printed 4877, 4925 and 615 records and exited 0; 0.17.0 printed 4877, 4925 and **653** records and exited 3, with the same stderr text. A truncated log therefore yields more records than before.

## Decision

1. **Exit 3 is accepted as a partial read; the output is kept.** `run_evtx_dump_on_file` accepts 0 and 3; 1, 2 and every other code remain `E_TOOL_EXEC_FAILED`. `run_tool_streaming` takes `accepted_exit_codes` as `run_tool` does.
2. **The loss is surfaced per file.** The EVTX runner records `W_EVTX_RECORDS_UNREADABLE: capability=… source=… exit_code=3 file=<path in the artifact>` once per such file, keeps what the tool said in `raw/evtx_dump/<file>.jsonl.stderr.txt`, and completes the task (the rows of the file are stored with the others). The ad-hoc job does not fail the file: its rows are stored, the count against the file's chunks says how many records were not read (`records.missing`, never derived from the exit code), the file is counted as a problem file whatever that count says (`coverage.summary.with_problems`, `W_ADHOC_INPUT_INCOMPLETE`, ranked first) and carries `tool_exit_code: 3`, and `tool_messages[]` begins with `evtx_dump exited with code 3: some records or chunks could not be read` followed by the tool's own lines.
3. **`EvtxDumpRunner.runner_version` is 5.** The rows of an intact log do not change, but a damaged one yields more records than 0.15 gave, so a case run with 0.15 is rerun (ADR-0060).
4. **evtx_dump is pinned to 0.17.0** (Windows x64, Linux x86_64 and aarch64; SHA-256 recorded in `config/setup-tools.lock.yaml`).

## Alternatives Considered

### A. Treat 3 as a failure and let the investigator rerun with `--recover-records`

Rejected. The tool has already written what it read; failing the task discards it, and `--recover-records` (not used; `docs/design/12-open-issues.md`) is a different decision.

### B. Accept every non-zero code

Rejected. 1 and 2 mean a failure or a bad argument, and a tool that wrote nothing must not complete a task.

### C. Raise the warning in the ad-hoc job too

Not needed: the job already has the per-file coverage and `W_ADHOC_INPUT_INCOMPLETE`; the exit code is added to that, not to a second code.

## Consequences

### Positive

- A damaged EVTX no longer fails a whole directory, and 0.17's better recovery is used; the warning names each affected file.

### Negative

- A new warning code and a stderr file per partially read log.
- The exit code 3 of a future version that means something else would be taken for a partial read; the tests pin the behaviour.

## Revisit When

`evtx_dump` changes its exit codes again, or `--recover-records` is adopted (design 12).

## References

- `docs/adr/0060-rerun-a-runner-whose-rules-version-changed.md`
- `docs/adr/0161-keep-hayabusa-error-log-in-the-case.md`
- `docs/adr/0185-read-evtx-prefetch-and-registry-keys-from-memory-files.md`
- `docs/adr/0106-read-the-output-of-a-directory-walking-ez-tool-that-exits-with-code-1.md`
