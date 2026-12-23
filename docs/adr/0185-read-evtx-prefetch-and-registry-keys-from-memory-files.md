# ADR-0185: Read the EVTX, Prefetch and Registry Keys That Remain in Memory with File Tools and a Volatility Tool, and Report What the Zero-Filled Pages Hid

- Status: Accepted
- Date: 2026-11-18
- Scope: `docs/mcp/06-evidence-access.md`「メモリからダンプしたファイルを読むツール」「結果の網羅性」「対象とするプラグインと引数」, `docs/mcp/07-tool-catalog.md`, `docs/mcp/03-error-model.md`, `docs/design/05-configuration.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`

## Context

An end-to-end check that gave a server only a memory image (ADR-0173) could not recover two things from the normalized records: the arguments of terminated processes (`mshta.exe`, `cmd.exe`) and the value of an HKCU `Run` key. The data was in memory. `filescan` lists over a hundred `\Windows\System32\winevt\Logs\*.evtx` file objects in the reference image and `dumpfiles` writes them into `derived_files`, but `derived_files` is not an input of the analysis pipeline, and no ad-hoc tool reads an EVTX. Volatility 3 has no plugin for the Vista-and-later EVTX format and none for Prefetch. `mem_windows_registry_printkey` takes no argument, so it lists only the roots of the hives.

The ad-hoc catalog (ADR-0164) already runs a tool on one file of an artifact (ADR-0167), with one table per tool and one item per row (ADR-0169). `evtx_dump` is installed and pinned, and the Prefetch parser is in-house (ADR-0030, ADR-0038, ADR-0113). `windows.registry.printkey.PrintKey` takes `--key`, `--recurse` and `--offset`.

What `dumpfiles` leaves for pages that are not in memory is zero. This was measured on three EVTX files and four Prefetch files (2026-11-18).

- No reader crashed and none produced a garbage value.
- `evtx_dump` with a zero first page exits with 1 and prints one line (invalid file header magic); a zero page or a zero 64 KiB chunk in the middle exits with 0 and **silently omits records** (9,729 records fell to 9,681 for one page and to 9,649 for one chunk); a zero chunk header prints `Failed to parse chunk number N` on standard error.
- The Prefetch parser raises `PrefetchReadError` for a zero MAM header or a zero compressed page, and returns the readable part with `incomplete` and `errors` for a zero tail.

`PrintKey` yields the same row for a key that a hive does not have and for a hive whose pages cannot be read: the key's path with every other column unreadable.

## Decision

1. **Three tools join the catalog.** `evtx_dump.records` and `prefetch.header`, `prefetch.runs`, `prefetch.volumes`, `prefetch.files_loaded`, `prefetch.directories` are analysis tools on one file; `windows.registry.printkey.PrintKey` is a Volatility analysis tool with `key`, `offset` and `recurse`. No MCP tool is added, and no hive is dumped to be read with RECmd (an absent page cannot be told from an absent key).
2. **`evtx_dump.records` returns one row per record**, with the columns the runner stores under the same names and meaning (`record_id`, `timestamp`, `channel`, `event_id`, `computer`), plus `provider`, `event_level`, the system process and thread, `user_id`, and `event_data` and `user_data` as JSON text. Values are as `evtx_dump` printed them: no `%%NNNN` expansion, no `level`.
3. **`prefetch.*` reuses the `SccaPrefetchRunner` parser and values**, one table per tool, and does not return what the runner derives from other files (`detected_full_path` and the candidates). It starts no external tool.
4. **Zero-filled input is reported by the result itself, in every result.** `evtx_dump.records` and all five `prefetch.*` tools return `coverage` and `W_ADHOC_INPUT_INCOMPLETE`. For EVTX, the scan covers the physical 64 KiB positions that `evtx_dump` reads, not the header's chunk count, which a dirty log leaves stale (all three samples were dirty, with 33 chunks in the header and 114 written). A position without the `ElfChnk` signature is read in full to tell an empty chunk from a damaged one. Records are counted from each signed chunk's **record-number** range (offsets 8 and 16), which is continuous; the **record-identifier** range (offsets 24 and 32) is not (a log with numbers 1..51 had identifiers 10, 20, ..., 510 and lost nothing) and is used only to assign each printed row to a chunk. A chunk with no records (identifiers both `UINT64_MAX` and no last-record offset, as 53 of 161 healthy logs on disk have, whose record numbers are `(1, UINT64_MAX)`) is recognised first by that shape, counts zero, is left out of the gaps and is never read as an invalid range. `missing` sums per-chunk shortfalls and the record-number gaps between chunks, never offsets one chunk's surplus against another's and is never negative. No count is given when ranges overlap or are invalid, a chunk receives more rows than its range holds, a row falls in no range, or a final position shorter than 64 KiB is cut inside its header. `evtx_dump` is read from standard output and not kept; rows beyond `max_rows` are counted but not stored, and memory grows with the number of positions, not rows. For Prefetch, `status`, `incomplete_fields`, `errors` and `zero_pages` are in each tool's `coverage`. Counts are lower bounds, and `complete` is a statement about structure, not about the input: zeroing 4 KiB inside the file-name area leaves `complete` and loses 28 of 137 names.
5. **An EVTX whose file header cannot be read is refused before `evtx_dump` starts**, with a reason that says the dump probably lacked its first page. An unreadable Prefetch file is not an error: every `prefetch.*` result has `coverage.status: unreadable` and no rows (`prefetch.header` one row of missing values), as `yara_x.pe_header` does for a file that is not a PE.
6. **`PrintKey` is returned as printed**, and the documentation says that a missing key and an unreadable hive look the same, so that a missing row is never evidence of absence.
7. **The settings are `mcp.adhoc.evtx` and `mcp.adhoc.prefetch`**, and the new tools count against `mcp.adhoc.files.max_concurrent`.
8. **`evtx_dump.records` and `prefetch.*` also read a directory or the whole artifact in one job**, as `yara_x.scan` does (ADR-0170), because `dumpfiles` writes dozens of `.evtx` and `.pf` at once. Every row carries `source_file`. Files are enumerated as `yara_x.scan` enumerates them (regular files; symbolic links and junctions are neither read nor entered) and selected **by name**: a final component ending in `.evtx` or `.pf`, optionally followed by the `.dat`, `.img` or `.vacb` that `dumpfiles` appends (`DataSectionObject`, `ImageSectionObject`, `SharedCacheMap`), case-insensitively; files not selected are counted. A file named directly is read whatever its name. All files are verified before any is read. Limits are whole-job: `max_rows` stops storing but not reading, so that `coverage` is decided for every file, and `timeout_seconds` counts from the start of verification. `coverage` holds a `summary` of exact counts and `files[]` with one entry per file, files with a problem first, at most 100. A failure specific to one file (an unreadable Prefetch file, an EVTX with no header, an `evtx_dump` that exits non-zero or prints unreadable output for one file) does not fail a directory job: the file stays in `coverage`, rows it printed before failing are kept, and later files are still read; job-wide failures (verification, timeout, cancellation, a tool that cannot start) still fail it. An EVTX job fails only when none of the selected files could be read: `E_ADHOC_INPUT_UNPARSEABLE` if every one had no header, `E_TOOL_EXEC_FAILED` if any failed in the tool. `max_rows` does not bound the run time because reading continues past it; `timeout_seconds` does, checked between files and during the tool. What was not stored is shown by `stored_through` and each file's `rows`. There is no cap on the number of files.

## User Decisions

Decided by the user on 2026-11-18, each with the option recommended here. None is open.

- **D8. Directory input** (decided 2026-11-18): both tools accept a directory or the whole artifact, following ADR-0170 and recorded as Decision 8; the sub-choices of Decision 8 (selection by name, per-file failures, no file cap) follow the precedent and the user is told of them.
- **D1. EVTX payloads** are `event_data` and `user_data` as JSON text columns, one row per record. The other option, one row per `EventData` field, filters exactly by name but turns a record into many rows, makes `basis` point at a field, and breaks the equality between the row count and the record count that `coverage` compares.
- **D2. Missing records** are reported down to record-number continuity. Standard-error lines alone, or the chunk scan alone, miss a zero page inside a chunk, which prints nothing.
- **D3. An unreadable EVTX header** ends the job with the new `E_ADHOC_INPUT_UNPARSEABLE`, the reason in the message. Reusing `E_TOOL_EXEC_FAILED` would say the tool failed when it was never started, and a retry does not help.
- **D4. Prefetch is five tools**, one table each (ADR-0169), so that a file with many loaded files does not bury its header row. Two tools with a `kind` column would need a union of columns.
- **D5. An unreadable Prefetch file** completes with `coverage.status: unreadable` and no rows, so the model reads the cause from the result as it does with `is_pe: false`. A failed job carries its cause only in a message, and all five tools would fail alike.
- **D7. `prefetch.header` returns `zero_pages`**, the count of all-zero 4096-byte pages of the decompressed file, as an observation and not a verdict. The structural `status` cannot see a zero page inside the file-name area, and this is the only signal the server has. A genuine file may have a zero page; four samples had none, and no larger corpus was available. The other option, to return nothing and document that `complete` does not exclude loss, leaves the investigator without the signal.
- **D6. `PrintKey`'s `recurse`** needs a `key` or `offset`. A walk of every hive's every key hits `max_rows` and returns a truncated result that is useless for investigation; one hive can be read with `offset` alone.

## Alternatives Considered

- **One file per job.** The first design: the model issues one job per `.evtx` or `.pf`. Rejected by the user: `dumpfiles` yields many files at once, and the number of requests would equal the number of files, each with its own `operation_id`, polling and result.
- **Select files by signature.** It would find misnamed files. Rejected: a file whose first page was not in memory has no signature, so it would vanish from the result instead of being reported as unreadable, and every file would be read to be classified.
- **Fail a directory job on the first unreadable file.** Simple, but one zero-filled `.evtx` among sixty would hide the rest. Rejected: the point of the tools is to read what remains.
- **A cap on the number of files per job.** Rejected for now: the files are read in sequence and `timeout_seconds` and `max_rows` already bound the job, as they do for `yara_x.scan`.

- **Dump the hives and read them with RECmd** (extend `query_registry_adhoc` to memory). Rejected earlier (`docs/design/12-open-issues.md`): the dumped hive lacks the pages that are not in memory and RECmd cannot report which, so a missing value would look like a deleted one. `PrintKey` reads the same memory through Volatility's own page-aware layer.
- **Add EVTX and Prefetch as runners over `derived_files`.** Rejected: `derived_files` is read-only reference material, not an analysis input (ADR-0092, ADR-0168), and the investigator picks what to read.
- **Return `evtx_dump`'s record as the nested JSON it printed.** Rejected by ADR-0169: a row must be an item the model can read in a page; the payload is the exception because it is what the investigator came for, so it is one JSON text column.
- **Expand `%%NNNN` codes and fill `level` as the runner does.** Rejected: a tool returns what it printed (ADR-0169), and the runner's tables are a separate product.
- **Repair or skip a zero page ourselves.** Rejected: the server does not reconstruct evidence; it says what is missing.
- **Take `EventData.ProcessId` as the process ID, as the runner does.** Rejected for the ad-hoc table: the runner's value is an interpretation of one event family; the columns name the system header's process and thread, and the payload keeps its own.

## Consequences

- An investigator can read an EVTX, a Prefetch file or a registry key that only the memory image holds, and can tell how much of it the image lost.
- The `tool` enumeration of `start_adhoc_analysis` grows from 21 to 28 values. No MCP tool is added.
- Every row of the new tables has a `source_file` column, and `coverage` has one entry per file, bounded at 100 entries with exact counts in `summary`.
- The `coverage` of EVTX is exact only where record numbers are consistent; a lost chunk at either end of the numbering, and a written chunk lost to zeros at the end of the file, are not counted. The `complete` status of Prefetch cannot exclude zeroed content; `zero_pages` is an observation.
- A new error code (`E_ADHOC_INPUT_UNPARSEABLE`) and a new warning (`W_ADHOC_INPUT_INCOMPLETE`) join `docs/mcp/03-error-model.md`.
- `evtx_dump.records` reads the file header, each signed position's chunk header and each unsigned position in full before starting the tool, and keeps counting after `max_rows` so that `coverage` stays decided.
- A key that is absent and a hive that is unreadable stay indistinguishable in `PrintKey`'s rows; the guide for the memory topic must say so (implementation step).

## Revisit When

- Volatility 3 gains an EVTX or Prefetch plugin that reads the page-aware layer directly.
- An investigation needs to join EVTX rows with `event_timeline` (the ad-hoc result is not searched across stores; `docs/design/12-open-issues.md`).
- `PrintKey` is changed upstream to distinguish a missing key from an unreadable hive.

## References

- ADR-0164, ADR-0167, ADR-0169, ADR-0173, ADR-0181
- ADR-0030, ADR-0038, ADR-0113 (Prefetch), ADR-0137 (EVTX rows)
- `docs/mcp/06-evidence-access.md`, `docs/design/12-open-issues.md`
