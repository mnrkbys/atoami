# ADR-0106: Read the Output of a Directory-Walking EZ Tool That Exits with Code 1

- Status: Accepted
- Date: 2026-10-29
- Scope: `docs/design/08-runner-contract.md`「EZ Toolsの終了コード」「RECmdが解析しなかったハイブ」, `docs/design/10-normalized-schema.md`「lnk_access」「jumplist_access」「prefetch_execution」, `docs/design/14-quality-and-ops.md`「warning code定義」(RECmd, JLECmd, LECmd, PECmd, EZ Toolsの終了コード) and 14.28, `artifact_processor/runners/`

## Context

Before 2026.10, EZ Tools always exited with code 0. A file the tool could not open was reported on standard output and left out of the output. The runners for LECmd and JLECmd read those lines into `W_LECMD_ERROR` and `W_JLECMD_ERROR`. The RECmd runner found skipped hives in its debug log (ADR-0034). `tool_exec` failed the task on any other exit code.

From 2026.10, every tool exits with code 1 when it fails. The change log counts as failures invalid arguments, a missing input path, output that cannot be written, a dirty hive without its transaction logs (RECmd without `--nl`, AmcacheParser), and files or folders the tool cannot read. A damaged, empty or wrongly typed file is still only reported, with exit code 0.

The behaviour was checked on 2026-10-29 with the 2026.10 tools on Linux, using the files extracted from the Lenovo ThinkPad E01:

| Input | 2026.10 exit code | Output |
| --- | --- | --- |
| LECmd, one `.lnk` without read permission | 1 | the other 64 of 65 files |
| LECmd, a subdirectory without read permission | 1 | everything outside it (`Unable to read folder …`) |
| LECmd, a random 4 KiB `.lnk` | 0 | the 65 good files |
| JLECmd and PECmd, an unreadable file and an unreadable subdirectory | 1 | the readable files |
| PECmd, 44 zero-byte and 1 wrongly signed `.pf` among 537 | 0 | 492 files |
| RECmd, a dirty `SYSTEM` without logs next to `SOFTWARE` with logs | 1 | `SOFTWARE`'s rows |
| RECmd, an unreadable `SAM` next to `SOFTWARE` | 1 | `SOFTWARE`'s rows |
| AmcacheParser, a dirty `Amcache.hve` without logs | 1 | nothing |

The 2026.5 LECmd and RECmd, run on the same inputs, exited with 0 in every case and produced the same output. They left the unreadable file or folder out, with only a line on standard output to show it. (The 2026.5 JLECmd and AmcacheParser were not tried on these inputs, and the 2026.5 PECmd does not run on Linux.)

With the runners unchanged, a single file locked by antivirus on Windows would discard every row of an otherwise complete LECmd, JLECmd or PECmd run. That is stricter than the old tools ever were.

## Decision

**For the tools that walk a directory (LECmd, JLECmd, PECmd and RECmd), exit code 1 is a partial result, not a failure.** The runner reads the output for both 0 and 1.

- If the output the runner reads is present, the task completes. The runner records one `W_EZTOOLS_INCOMPLETE` per tool run, naming the ConsoleLog the tool wrote. Which files were unreadable is shown by the runner's own warnings: `W_LECMD_ERROR`, `W_JLECMD_ERROR`, the new `W_PECMD_ERROR` (the same rules as LECmd), and `W_RECMD_HIVE_SKIPPED`.
- If the output is absent, the task fails with `E_TOOL_OUTPUT_MISSING`, whatever exit code 0 without output would mean. JLECmd writes nothing at exit code 0 for an input that holds no jump list, which is not a failure; at exit code 1 nothing written means nothing could be read. RECmd, run once per batch, judges absence per batch: an empty batch is `W_RECMD_BATCH_NO_RESULTS` as at exit code 0, and the task fails only when every batch is empty.
- Any other exit code is `E_TOOL_EXEC_FAILED`, as before.

**The single-file tools (MFTECmd and AmcacheParser) fail on any non-zero exit code.** Exit code 1 there means the one input could not be read or the output could not be written. There is no partial result to keep.

The RECmd runner also accepts the 2026.10 wording of two messages: `There was an error processing <hive>: …` (reason `error`) and `Unable to read folder <dir>: …` (reason `inaccessible`).

## Alternatives Considered

### Fail on every non-zero exit code

Rejected by the user. It is the simplest rule. But it turns one unreadable file into the loss of every row from the directory, and on Windows a file held by another process is ordinary.

### Accept exit code 1 only when every reported line can be attributed to a file

Rejected. The tools' messages are not a stable interface. The 2026.10 log levels are not reliable either: PECmd writes an unreadable file at `ERR`, JLECmd at `FTL`, and PECmd also uses `FTL` to highlight keywords in a file it parsed. A rule that fails the task when a line goes unrecognised would fail it on the next rewording. `W_EZTOOLS_INCOMPLETE` records the tool's own verdict even when no line is recognised.

### Tell exit code 1 for unreadable input from exit code 1 for unwritable output

Not possible from the exit code, and not worth parsing the messages for. An output that could not be written is usually absent, which fails the task. A full disk is caught by the worker's free-space check (ADR-0089). The remaining case is output truncated part-way with exit code 1, and the format cannot show where it was cut. It completes with `W_EZTOOLS_INCOMPLETE`, which is no worse than the old tools' exit code 0 in the same situation.

### Turn off the ConsoleLog (`--co false`)

Rejected. The ConsoleLog is the only saved copy of standard output for LECmd, JLECmd and PECmd, and `W_EZTOOLS_INCOMPLETE` points to it. For RECmd it duplicates the saved debug log. Keeping the tool's default means no tool-specific switch.

## Consequences

- A directory with an unreadable file now produces rows plus `W_EZTOOLS_INCOMPLETE`. With the 2026.5 tools it produced the same rows, and only a matching line on standard output, if the runner read one, showed the gap.
- `W_EZTOOLS_INCOMPLETE` is the only warning that separates "the tool could not open something" (exit code 1) from "the tool opened something damaged" (exit code 0).
- A run with an unreadable file in a directory is complete but not whole. Investigators read the warnings to know which files are missing.
- `Unable to read folder` may name the directory given to `-d` rather than the unreadable subdirectory beneath it (observed with LECmd, JLECmd, PECmd and RECmd). The warning keeps the path as written.

## Revisit When

- The vendor documents distinct exit codes for unreadable input and unwritable output.
- A single-file tool gains a partial result, for example AmcacheParser reading `Amcache.hve` but not an `Inventory*.db` beside it.

## References

- ADR-0034: Detect Unparsed Hives from the RECmd Debug Log, and Stop Deduplicating Hives
- ADR-0089: Report a Full Disk as `E_DISK_FULL`, and Stop the Run When It Fills or Its State Cannot Be Written
- ADR-0105: Follow EZ Tools to .NET 10, and Pin the Unsigned Native Libraries by SHA-256
- EZ Tools change log, 2026.10 (October 2026), https://ericzimmerman.github.io/changelog/ (read 2026-10-28)
