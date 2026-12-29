# ADR-0291: Keep What the EZ Tools Report About Damaged and Unusual Files

- Status: Accepted
- Date: 2026-12-29
- Scope: `docs/design/10-normalized-schema.md`「lnk_access」「jumplist_access」「mft_entries」, `docs/design/08-runner-contract.md`「EZ Toolsの終了コード」, `docs/design/14-quality-and-ops.md`「warning code定義（JLECmd Runner）」「warning code定義（MFTECmd Runner）」, `docs/mcp/08-capability-query-profile.md`

## Context

LECmd, JLECmd, MFTECmd and RECmd report some problems of a file in fields or lines that the Runners did not read. Measured with LECmd 2026.11.1, JLECmd 2026.11.0, MFTECmd 2026.11.1 and RECmd, on good copies of samples and on damaged or hand-made ones:

- LECmd writes `Anomalies`, `EnvironmentVariables`, `IconLocation` and `ShowWindow`. A shortcut with neither LinkInfo nor shell items names its target only in `RelativePath` and `EnvironmentVariables`.
- A `$MFT` record with a damaged `$FILE_NAME` attribute had no row. MFTECmd said only, on standard output, how many records had damaged attributes; rows that survive carry `ParseErrors`.
- A jump list with a shortened DestList lost 5 of 9 entries without a message. `--withDir` returned them, with `Notes` = `Found in Directory, not DestList`; on 25 good files it added no row and changed none. It printed its heading on every good file.
- With `--withDir`, one unreadable entry outside the DestList failed the whole file: 9 rows became none.
- A failed `BinaryConvert` of RECmd leaves the value as it was stored (a `REG_SZ` text, a `REG_DWORD` number), with `ValueType` beside it.

## Decision

**The four LECmd fields are columns of `lnk_files`, as written.** Paths are searched and `show_window` is grouped, which `details` does not serve; `relative_path`, `environment_variables` and `anomalies` join the default projection.

**JLECmd runs twice.** The rows come from the run without `--withDir`, as before; the second run adds only its `Found in Directory, not DestList` rows. A failure of the second run is a warning. The count in `W_JLECMD_ENTRY_NOT_IN_DESTLIST` is of the rows added, not of a printed line, so no text in the evidence can change it.

**`ParseErrors` stays in `details`, and MFTECmd's two counts become `W_MFTECMD_RECORD_PROBLEM`.** A line is read only when it starts with the path MFTECmd was given (ADR-0242).

**RECmd's conversion failures are not a warning.** The value is visibly unconverted, so it is not read as a converted one, and the line names no hive or key.

**No judgment is made** of whether any of these is malicious, or of why an entry is not in the DestList.

## Alternatives Considered

- One JLECmd run with `--withDir`: loses a whole file over one unreadable entry.
- Leave jump lists as they were: entries disappear without any sign.
- `anomalies` and the paths in `details`: not in the default projection, and a path in the JSON text is escaped, which makes a search for it miss.

## Consequences

`lnk_access`, `jumplist_access`, `mft_entries` and `file_timeline` run again. JLECmd takes about twice as long. Records MFTECmd drops without saying so (a record with a `BAAD` signature) remain unreported.

## References

- [ADR-0106](0106-read-the-output-of-a-directory-walking-ez-tool-that-exits-with-code-1.md), [ADR-0242](0242-read-tool-lines-only-where-they-name-a-known-path.md)
