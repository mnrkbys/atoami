# ADR-0212: Report What `pe_headers` Could Read in a Result-Level `coverage` Key, Counting Only Unbacked Executable Regions

- Status: Accepted
- Date: 2026-11-26
- Scope: `docs/mcp/06-evidence-access.md`「対象とするプラグインと引数」「結果の網羅性」, `docs/mcp/07-tool-catalog.md`「`start_adhoc_analysis`」「`get_adhoc_result`」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` PEH-012〜PEH-016, `artifact_processor/runners/memory/volatility_plugins/pe_headers.py`, `artifact_processor/runners/memory/adhoc.py`, `artifact_processor/runners/memory/adhoc_worker.py`, `artifact_processor/mcp/adhoc_memory.py`, `artifact_processor/mcp/guide/memory.md`

## Context

An IR03 blind run (Opus, high effort, 2026-11-26) ran `pe_headers.PEHeaders` on four processes and got 10 rows. The investigator could not tell whether the few rows meant "no PE there" or "the pages holding a header were not in memory": the result says nothing about how much was read. ADR-0166 already states that a header whose first page is not in memory is not found, but the reader of a result cannot see how often that happened.

The plugin already decides, for every region (VAD), which stretches are in memory (`_readable_stretches`, from the layer's own mapping), so counting is cheap. The mapping says which pages are in memory; it does not say that a read of them will succeed, so a count taken from it is a count of mapped pages, not of scanned ones. What to count, where to put it and what to claim were open. Evidence from IR03 (`DESKTOP-SDN1RPT.mem` with its page file, 86 processes, 14,673 regions, read with a throwaway plugin on 2026-11-26):

- **The page ratio of whole regions is meaningless.** 80 regions are `PAGE_NOACCESS` reservations of 2 TiB each (536,870,912 pages: the CFG bitmap and similar). Together they are 42,949,672,960 of the 43,089,973,968 pages of all regions (99.67%). The pages in memory are 2,412,152, which is 0.0056% of all.
- **`CommitCharge` cannot be the denominator.** 1,262 private regions carry values near 2^31 (`0x7fffffff`), and the private regions' charges add up to 2.7 trillion pages.
- **"First page not in memory" is common in every kind of region**, because the image is 2 GiB and most pages are not resident: 75.04% of all regions (11,011 of 14,673) and 90.19% of file-backed executable regions (5,059 of 5,609). As a figure over all regions it separates nothing.
- **The regions that matter for injected code are few**: no file name reported and an executable protection, 319 regions in 86 processes (23 of them private). Of these, 290 had no first page in memory and 147 had no page in memory at all. For `powershell.exe` (pid 3316): 18 regions, 15 and 11.

## Decision

1. **A completed result of `pe_headers.PEHeaders` has a top-level `coverage`**, like the `coverage` of `evtx_dump.records` and `prefetch.*` (ADR-0185) but without a `summary` and without `W_ADHOC_INPUT_INCOMPLETE`: a page that is not in memory is normal for this tool. It has `processes[]`, one entry per found process in the order the `pid`s first appear (a repeated `pid` is one entry, scanned once), and `pids_not_found`. An entry has `pid`, `process_name`, `mapped` and, when mapped, `regions`, `regions_absent` (no page of the region in memory), `pages_present` (the pages the layer's mapping reports in memory) and `unbacked_executable`, with `regions`, `first_page_absent` and `absent` for the regions where Volatility reports no file name and the protection includes execute. `mapped` says that the address space was built and the mapping pass finished; it does not say that the process was scanned, since a process after the row cap of a `max_rows` cut is `mapped: true` with no scan work. A process whose address space cannot be built is `mapped: false` with no counts. The shape and the meaning of the counts do not depend on the engine: they are pages that an engine's mapping reports in memory, so an implementation on MemProcFS (`process.maps.pte`, `maps.vad_ex`) can return the same summary.
2. **Counts, not ratios, and only for the regions where a missing header matters.** `pages_present` is absolute; the unbacked executable regions carry their own counts, which are small and meaningful. No whole-region ratio and no `CommitCharge` is reported (Context). "Unbacked" is operational and equal to `vadinfo`'s classification, with an empty file name counted as no file name (IR03 has four such executable regions in `explorer.exe`): `MMVAD.get_file_name()` returns "not applicable" both when there is no path and when the file's metadata cannot be read, so the counts prove neither the absence of a file nor the presence of injected code. The numbers are taken from the mapping before the scan, so they describe pages in memory, not pages scanned: a mapped chunk can still fail to read and be skipped, and a job cut at `max_rows` does not scan its later regions, though they are counted.
3. **It is a result-level key, so it covers processes with zero rows.** `get_adhoc_result` returns it unchanged on every page and for every `where`, `fields`, `limit`, `cursor` and `array_offset`, as it does for the other `coverage` keys.
4. **The plugin writes the coverage to a file the worker names, before it emits the first row; every completed job has it.** The worker passes `--coverage-file=<job dir>/pe_coverage.json` (an internal argument, not part of the public table, as `strings_file` is for `process_strings`), reads the file when the plugin ends, including a job cut at `max_rows` and a job with no rows, and stores it in `job.json` like the other coverage. A timeout or a cancellation during process enumeration or counting leaves no file and stays `E_ADHOC_TIMEOUT` or a cancellation, which is authoritative; `get_adhoc_result` serves completed jobs only. A job that otherwise completed with no file, or with a file that is not valid, fails with `E_SCHEMA_MISMATCH`. Jobs completed before this change have no `coverage`, and their results are read as before.
5. **Wording says what coverage does not mean.** The tool description and the guide state: low coverage (the first page of the unbacked executable regions mostly not in memory, few pages present) means a missing row is not evidence, and `malfind`, `mpfs_findevil`, `suspicious_threads` and region dumps are the next step. High coverage only makes "the pages were not in memory" a lighter reason for a missing row; it does not remove it, since a page the mapping reports can still fail to read. It does not show that no injected code exists: headers can be wiped and shellcode is not a PE (neither gives a row), module stomping that keeps a legitimate header gives an ordinary row, only the given pids are scanned, and an `e_lfanew` of 4096 or more is out of scope.
6. **Scope is `pe_headers`.** `process_strings` and the `vadinfo` dumps have the same ambiguity and are recorded in `docs/design/12-open-issues.md`, not implemented.

## Alternatives Considered

- **A page ratio over every region.** Rejected on the evidence above: the reservations decide the number.
- **A ratio of present pages to `CommitCharge`.** Rejected: the charge is unreliable (2.7 trillion pages).
- **A coverage column on each row.** Rejected: a process with no row would have nowhere to show it, which is the case the investigator could not read.
- **Count the first page of every region.** Rejected: 75% of all regions read "unreadable", so the figure would be present in every process and would not tell a process that deserves a second look from one that does not.
- **Compute the coverage in the worker from a `windows.vadinfo.VadInfo` run.** Rejected: a second Volatility run per job, and `vadinfo` does not say which pages are in memory.
- **Emit the coverage as extra rows or a trailing record of the `typedjsonl` stream.** Rejected: a row of another shape in a table of PE headers, and a job cut at `max_rows` never reaches a trailing record.
- **Write the file at the end of the scan, or count the pages the scan actually read.** Rejected: a job cut at `max_rows` would have none or a partial one, and the figures would depend on where the cut fell. Counting up front costs one more pass over the mappings, whose result the scan reuses; the price is that the figures are the mapping's, not the scan's.
- **Move the plugin to MemProcFS's Python API, which reads page tables and VAD details** (`maps.pte`, `maps.vad_ex`, `read_scatter`, `FLAG_ZEROPAD_ON_FAIL`). Not now: see `docs/design/12-open-issues.md`. The columns of `pe_headers` are defined to equal the values of `vadinfo` (Volatility), which the guide joins on; the gain shown so far is small (IR03 had one compressed page; `process_strings` takes 1.35 s after ADR-0202); MemProcFS adds host dependencies and a second engine to keep.
- **Add the same coverage to `process_strings` and the `vadinfo` dumps now.** Not now: the user asked for `pe_headers` only. The ambiguity is recorded.

## Consequences

- An investigator reads, per process, whether the missing rows can be explained by pages that were not in memory, and is told what to do when they can. The reading is a hint: the figures come from the mapping, not from the scan.
- Every `pe_headers` job maps each region once, keeps the list for the scan, and counts from it; memory is bounded by 16 processes.
- `pe_headers` jobs gain a field in `job.json` and in the `get_adhoc_result` response. Jobs finished before the change have none, and their results have no `coverage`.
- A new internal argument, `--coverage-file`, joins the plugin's requirements; PEH-010 checks it against the installed Volatility as an optional string, apart from the public table, which must not list it.

## Revisit When

- An investigator still misreads a result with high coverage as proof of absence, or acts on a low figure when pages were present.
- A blind run is confused by the same gap in `process_strings` or a `vadinfo` dump, which would justify the same key there.
- The unbacked executable regions stop being the place a missing header matters (for example when anonymous mappings become read-write-only until executed).

## References

- ADR-0166 (the plugin), ADR-0185 (`coverage` of `evtx_dump.records` and `prefetch.*`), ADR-0189 (`zero_pages`), ADR-0202 (`process_strings`)
- `docs/mcp/06-evidence-access.md`「対象とするプラグインと引数」
