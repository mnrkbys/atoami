# ADR-0242: Read a Tool's Line Only Where It Names a Path the Server Gave It, and Keep a 7-Zip Comment out of the Archive Header

- Status: Accepted
- Date: 2026-12-06
- Scope: `docs/design/08-runner-contract.md`「RECmdが解析しなかったハイブ」「Hayabusaの起動」, `docs/design/14-quality-and-ops.md`「warning code定義（JLECmd Runner）」「warning code定義（LECmd Runner）」「14.85」, `docs/mcp/06-evidence-access.md`「7-Zip」, `artifact_processor/runners/registry/recmd.py`, `artifact_processor/runners/evtx/hayabusa.py`, `artifact_processor/runners/ez_tools.py`, `artifact_processor/runners/files/sevenzip.py`

## Context

An audit after ADR-0240 looked for other places where the server reads a tool's console output or log by line or pattern, and where text from the evidence can enter that output unescaped. Four were found. In each, a line break inside a name from the evidence lets the evidence print a line of the tool's own form:

- `RECmdRunner` splits RECmd's `--debug` log into one section per `Processing hive <path>` line and decides from each section whether the hive was parsed (ADR-0034). The Registry library logs warnings that hold key names as they are (shown for ADR-0240), and RECmd prints the hive's path, a file name from the evidence. A forged `Processing hive` line moves the rest of a hive's lines into another section: the hive is then reported unparsed (`W_RECMD_HIVE_SKIPPED`), and the reason of the other hive changes.
- `HayabusaRunner` records `W_EVTX_FILE_UNREADABLE` for each `Failed to open evtx file: <path>` line of Hayabusa's error log (ADR-0161). Hayabusa 4.5.0 writes the path as it is: a file named with a line break and that text produced a line for a file that does not exist, and the real line was cut at the line break, naming a file that does not exist either.
- The LECmd, JLECmd and PECmd runners count `Error opening|processing <file>. Message: <message>` lines into `W_LECMD_ERROR` and the like (ADR-0106). The file is a path from the evidence. On Linux, extraction keeps control characters in names (the user decided on 2026-12-06 to keep them), so a name can hold a line break.
- `sevenzip.list` reads `l -slt`. 7-Zip replaces a line break in an item's value with `_`, but prints the archive's comment over several lines between `{` and `}`. A comment line `--` resets the archive header the server read, and the archive's `Type` is lost: the format then decides wrongly whether item times are UTC, and which CRC checks apply (7-Zip 26.06, measured).

None of these makes a row, and none but 7-Zip changes one. They make false warnings, or misname a warning's file. The user decided on 2026-12-06 to fix all four as proposed.

## Decision

1. **A tool's line that names a file is read only where it names a path the server gave the tool, followed by the end of the line.** The server knows these paths: they are the files and directories under the input it passed. The path is matched against the whole text, not line by line, because a path may itself hold a line break; and the text after it is read from the end of the path. A line of the tool's form that names no such path is not read as one.
   - Where several known paths fit at the same place (`a.evtx`, and `a.evtx` followed by a line break and more of the name), the longest is taken. The text of the path and of what is read after it (the message) is not read again as another line.
   - `RECmdRunner`: a `Processing hive <path>` line starts a hive's section only when `<path>` is a file under the input (or the temporary path a single hive is passed by, 08「トランザクションログの名前（RECmd・AmcacheParser）」). The section's lines are those after the path. `Could not access all files in <dir>` and `Unable to read folder <dir>: <reason>` are read only when `<dir>` is the input directory itself or a directory under it.
   - A hive with more than one section in a run is parsed only if each of its sections says so. A key name that spells the full path of another hive of the input still starts a section; this keeps such a section from hiding a hive whose own section says it was not parsed.
   - `HayabusaRunner`: a `Failed to open evtx file: <path>` line counts only when `<path>` is a file under the EVTX directory passed with `-d`.
   - The LECmd, JLECmd and PECmd runners: an `Error opening|processing <file>. Message: <message>` line counts only when `<file>` is a file under the input directory. The message runs from after `. Message: ` to the end of that line. The lines of a matched path are not read again as other error lines.
2. **7-Zip's archive comment is not read as header lines.** After `Comment = ` with an empty value, no line resets or fills the header until the items begin, `--` included. This keeps the rule of 06「7-Zip」 that the items start at the last `----------` line.

## Alternatives Considered

### Machine-readable output

None of the four tools writes these verdicts in a machine-readable form: RECmd's batch CSV has no per-hive state, Hayabusa's error log is text only, and the EZ Tools' CSV and JSON have no row for a file they could not read. 7-Zip has no other listing format.

### Change the names in extraction

Rejected by the user: the evidence's names stay as they are.

### Run RECmd once per hive under a name the server chose

This would anchor the sections as ADR-0237 anchors the ad-hoc query, but multiplies RECmd's start-up and batch runs by the number of hives.

## Consequences

- A name from the evidence can no longer make a line about a path outside the input. A real file whose name holds a line break is still matched, by its whole path.
- What remains is mostly false warnings. One case can hide a warning, and it needs a name that spells the full path of a hive of the input:
  - A hive RECmd skipped without any section of its own (the log has no `Processing hive` line for it, which 08 reports as `not_found`) is reported parsed if a key name of another hive forges a complete section for its path. The server cannot tell a forged section from a real one when no real one exists, and no independent confirmation of a successful parse is available. This is accepted as a residual: it needs the evidence to guess the case's directory layout and the name of a hive that RECmd then skips.
  - A name that spells the full path of another file of the input (the case's own directory, which the evidence cannot see but could guess) still makes a line about that file: a hive reported unparsed, an EVTX file reported unreadable, an EZ Tools error counted for that file. A hive's lines moved into a forged section leave its own section without `Hive processing complete!`, so it is reported unparsed rather than hidden.
  - A hive's own key names can still print `There was an error: ` inside its own section, which reports that hive unparsed.
  - An EZ Tools line that names no file (`Error ...`, `Unable to ...`) can still be forged by a file name.
- A real error line for a path the server did not pass (a file the tool found some other way) is no longer counted. There is none today: every tool is given one directory, or one file under a name the server chose.

## Revisit When

- One of the tools writes these outcomes in a machine-readable form.

## References

- ADR-0034, ADR-0106, ADR-0107, ADR-0161, ADR-0224, ADR-0240
- `docs/design/14-quality-and-ops.md`「14.85 ツールの行を既知のパスで読むことのテスト方針」
