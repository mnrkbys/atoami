# ADR-0239: Store File Extensions Without the Dot in `usn_journal`, `mft_entries` and `amcache_file_entries`

- Status: Accepted
- Date: 2026-12-06
- Scope: `docs/design/10-normalized-schema.md`「列の変換規則(Amcache)」「amcache_file_entries」「mft_entries」「usn_journal」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`「AMC」「NTF」「USN」, `artifact_processor/runners/disk/usn_journal.py`, `ntfs_logfile/runners.py`, `mftecmd.py`, `artifact_processor/runners/registry/amcache_catalog.py`, `amcache_parser.py`, `catalog_specs.py`

## Context

`usn_journal.extension` keeps the dot (`.zip`). It follows .NET's `Path.GetExtension`, the form MFTECmd writes in the `Extension` field that `mft_entries.extension` stores as written. ADR-0064 brought `usn_journal` in-house and kept that form. `amcache_file_entries.file_extension` likewise stores AmcacheParser's `FileExtension` (`.exe`) as written.

In the IR04 blind runs (2026-12-05), investigators filtered these columns with extensions written without the dot (`{"extension": {"in": ["zip", "exe", ...]}}`) and got zero rows with no warning. Across the runs, conditions on an extension column passed 604 values with the dot and 142 without, and three runs never used the dot. One investigator noticed, read a few rows and retried with the dot; the others went on with the empty result. `list_capabilities` returns column names, operators and grouping columns, not the form of the values, so the form can be learned only from the rows.

Other capabilities already store an extension without the dot: `ie_webcache_entries.file_extension` (`js`), from the WebCache database as written. So the server holds both forms today.

The user decided on 2026-12-06 to store the three columns without the dot, and to leave a general warning for conditions that match no stored value as an open issue.

## Decision

1. **`usn_journal.extension`, `mft_entries.extension` and `amcache_file_entries.file_extension` hold the extension without its dot** (`zip`, `exe`). The rule of which part of a name is the extension does not change: it is still that of `Path.GetExtension`, so `.bashrc` gives `bashrc`, and `a.` and a name without a dot give null. The case is kept as written.
2. **For `mft_entries` and `amcache_file_entries` this is an exception to storing the tool's value as written.** The runner removes one leading `.` from the tool's value; a value that then is empty is null. A value without a leading dot is stored as written. Chapter 10 names the exception in each column's row.
3. **`UsnJournalRunner`, `LogFileUsnRunner` (the `usn_journal` rows only `$LogFile` keeps, built by the same row builder), `MFTECmdRunner` and `AmcacheParserChildTableRunner` raise their `runner_version`,** so that a run reruns their tasks and rewrites the rows a case already holds (chapter 07「差分実行」). `AmcacheParserRunner` keeps its version: it serves only `amcache_device_containers` and `amcache_device_pnps`, which have no extension column, and raising it would rerun AmcacheParser for both in every existing case with no change to their rows.
4. **Neither `schema_version` is raised.**
   - The normalized schema version that `list_capabilities` returns (`docs/mcp/01-api-overview.md`「バージョニング」, `docs/mcp/02-query-contract.md`) does not change: no column is added, removed or retyped, and the version has not been raised for a change in the form of a column's values; ADR-0187 kept it even when `registry_entries` became pattern B.
   - The case definition's version (chapter 03「`schema_version`互換規則」) is unrelated: the case definition does not change.
   - Rows written before the change keep the dot until the task of that runner for that capability, host and artifact completes again. A case rerun for some hosts or capabilities only holds both forms meanwhile.

## Alternatives Considered

### Keep the dot and describe the form in the tool descriptions

No code change. Rejected: the guide already tells the investigator to check value forms on a few rows, and the runs did not. A description has to be read and remembered for each column; storing the form most investigators wrote removes the trap.

### Accept both forms in conditions

The server would add or remove the dot in conditions on these columns. Rejected: it adds a per-column rewrite to the shared condition code, applies to `contains` and `prefix` only by guessing, and `summarize_records` would still show one form while conditions accepted two.

### Warn when a condition on a low-cardinality column matches no stored value (proposal A)

General: it would also cover `update_reasons` written as `FILE_CREATE` instead of `FileCreate`, which happened once in the same runs. Not adopted now: it needs a second query per condition on every empty result, and the evidence for it beyond the extension is a single call. Chapter 12 records it, to be built, if at all, as a mechanism for every capability rather than for these columns.

## Consequences

### Positive

- A condition written as most investigators wrote it (`exe`) matches.
- The extension columns of the server share one form with `ie_webcache_entries.file_extension`.

### Negative

- Two runners now change a tool's value, which chapter 10 must name as an exception.
- The version is per runner class, so the next run of an existing case also reruns the tasks of `file_timeline` (`MFTECmdRunner`) and of the other pattern-B Amcache capabilities (`AmcacheParserChildTableRunner`), whose rows do not change.
- Cases analysed before the change hold the dotted form until the tasks are rerun, and both forms while only some are; a client reading such a case must still check the rows.
- A condition with the dot (`.exe`) now returns zero rows, again without a warning.

## Revisit When

- Investigators' conditions on other columns keep missing stored value forms, so that the warning of proposal A is worth its cost.

## References

- `docs/adr/0064-parse-the-usn-journal-in-house.md`
- `docs/adr/0135-split-amcache-into-one-capability-per-csv.md`
- `docs/adr/0060-rerun-a-runner-whose-rules-version-changed.md`
- `docs/adr/0187-return-pattern-b-time-columns-always-and-make-registry-entries-pattern-b.md`
- `docs/mcp/01-api-overview.md`「バージョニング」
- `docs/design/12-open-issues.md`「条件が格納値の形に当たらないときの警告」
