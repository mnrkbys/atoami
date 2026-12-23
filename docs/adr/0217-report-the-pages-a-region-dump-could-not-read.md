# ADR-0217: Report the Pages a Region Dump Could Not Read in `absent_pages`, Beside `zero_pages`

- Status: Accepted
- Date: 2026-11-27
- Scope: `docs/mcp/06-evidence-access.md`「ダンプ由来（`dump`）」「Volatilityによるファイルのダンプ」「ジョブの実行」, `docs/design/09-result-store.md`「`dumped/`」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` MDP-021/MDP-022, `artifact_processor/mcp/guide/memory.md`, `artifact_processor/runners/memory/volatility_plugins/`, `artifact_processor/runners/memory/dump_job.py`, `artifact_processor/mcp/evidence_files.py`

## Context

In two blind runs of 2026-11-27 an investigator dumped a region with `windows.vadinfo.VadInfo` (`start_adhoc_derivation`) and got a file of zeros: the thread start page of a PowerShell process, and the pages of an LSASS candidate. It could not tell whether the pages were absent from memory (Volatility pads them with zeros) or really held zeros. `items[].zero_pages` (ADR-0189) counts all-zero 4096-byte pages of the output file, so it counts both. ADR-0212 added a mapping-derived "what could be read" summary for `pe_headers` and recorded the `vadinfo` dumps as the same gap (docs/design/12).

The case is reproducible. The first run's dump is a one-page region (`0x10c6bb00000-0x10c6bb00fff`, `PAGE_EXECUTE_READWRITE`, private, `zero_pages` 1). A throwaway plugin that asks the process layer's mapping for that region on the same image and its page file reports `pages=1 present=0`: the mapping does not report the page, so the zero page is an absent page. The run took about one second on a warm symbol cache. For the whole process (258 regions, 537,979,795 pages of which 4,603 are present) 190 regions have no page present, and the region with the most runs of present pages has 101 (of 256 pages).

What Volatility 2.28.2 does, per dump tool (source read):

- `windows.vadinfo.VadInfo --dump`: writes the whole region from its start to its end as `pid.<pid>.vad.<start>-<end>.dmp`, with `proc_layer.read(offset, size, pad=True)` in 10 MiB chunks. A file's page *n* is the region's page *n*, and a page the layer cannot read is written as zeros.
- `windows.memmap.Memmap --dump`: loops over `proc_layer.mapping(...)` and writes only the mapped stretches, one after another. Pages that are not in the mapping are not in the file, so none of its pages is absent.
- `windows.pedump.PEDump`: writes a reconstructed PE (file layout), so a page of the file is not a page of memory and no page-by-page map exists.
- `windows.dumpfiles.DumpFiles`: writes the pages of a file object found in the cache, which is a different mechanism from the process layer's mapping.
- `carve.range` and `cyberchef.bake` outputs are not memory.

No dump tool is based on MemProcFS today.

## Decision

1. **Say how many pages of a dumped file the mapping did not report.** For a `derived_files` artifact, `list_evidence_files` returns, next to `zero_pages`:
   - `absent_pages`: the number of the file's 4096-byte pages (counted from the file's start, as `zero_pages` is) that the engine's mapping did not report readable when it was measured, in a run after the dump. "Absent" means that: the page was paged out and not in the page file, never touched, or not readable. It does not mean that the data never existed.
   - `absent_ranges`: the runs of absent pages in file order, merged, each `{"offset": <byte offset in the file, a multiple of 4096>, "pages": <count>}`, at most 64; `absent_ranges_omitted` is the number of runs beyond them (0 when none). A reader joins `offset` to the region's start address (the file name and the `dump` row give it) for an address.
   - `present_zero_pages`: the file's all-zero pages that the absent pages do not explain, `zero_pages` minus `absent_pages`: the mapping said the page was readable and the written value is zero. It is not proof that memory held that value: `vadinfo` and `memmap` read with `pad=True`, so a read of a page the mapping reported can fail below the mapping and still be written as zeros, and the mapping is measured in a separate run after the dump.
2. **`null` says not known, `0` says none.** The three are `null` for a file of a tool that has no page-by-page map (`windows.pedump.PEDump`, `windows.dumpfiles.DumpFiles`), for the outputs of `carve.range` and `cyberchef.bake`, for an artifact registered before this ADR, and for a manifest that cannot be read. For `windows.memmap.Memmap` the file holds only mapped pages, so `absent_pages` is `0`, `absent_ranges` is empty and `present_zero_pages` equals `zero_pages`. The shape is three nullable values (`absent_pages`, `absent_ranges`, `present_zero_pages`) and the integer `absent_ranges_omitted`, which is `0` when the coverage is known and no run is left out and is omitted when the coverage is unknown; a directory item is unknown, as are files of an artifact registered before this ADR. For `windows.memmap.Memmap` this describes its mapped-only layout; it does not prove that a read succeeded. They are omitted outside `derived_files`, as `zero_pages` is.
3. **The shape is engine-neutral.** Its meaning is "pages the dumping engine's mapping reports readable"; a MemProcFS-based dump would fill the same fields from its own mapping.
4. **A plugin of ours measures it after a `vadinfo` dump.** `vad_absent.VadAbsent` takes the job's `pid` and `address`, finds the one region, asks the process layer's mapping which of its pages are present (as `pe_headers` does) and writes a sidecar named by the worker (`--coverage-file`, in the job directory outside `files/`, so it is never promoted as evidence; like ADR-0212). The worker runs it once, after Volatility has exited and the stock dump has passed the file validation, the final `max_bytes` check and the empty-output decision (so `E_ADHOC_DUMP_TOO_LARGE` and `E_ADHOC_DUMP_NOTHING_WRITTEN` never start it), with the same page files, inside the same job timeout and cancellation checks, and before promotion. A timeout, a cancel or a non-zero exit of the helper keeps its own failure; only a helper that succeeded and left no sidecar, or one that is not JSON, of another shape, or whose geometry does not fit, fails the job with the schema mismatch, so a result is never published with a coverage that cannot be what was counted (ADR-0212). Stock `vadinfo` and `memmap` are not touched, so the files and rows are exactly Volatility's.
   The geometry check: the stock file name's inclusive bounds (`pid.<pid>.vad.<start>-<end>.dmp`) and the file's length agree (`end - start + 1`; a region is a whole number of pages, and a short last page would count as a page, as `zero_pages` counts it); `absent_pages` is between 0 and the file's page count; `absent_ranges` are in file order, each `offset` a multiple of 4096 and each range inside the file, ranges neither overlapping nor adjacent (merged), at most 64, and their pages add up to `absent_pages` when `absent_ranges_omitted` is 0 and to at most that otherwise.
5. **The manifest keeps it.** `dump_manifest.json` gets an `absent_pages` map next to `zero_pages`: relative path to `{pages, ranges, ranges_omitted}`, for the files that have a value. The schema stays `1.0`; a manifest without the map reads as `null`.
6. **The definition is written where investigators read it, and says what it does not mean.** The descriptions of `list_evidence_files` (which returns the fields) and `start_adhoc_derivation` (for `windows.vadinfo.VadInfo`) carry it, and so does a section of the guide's `adhoc` topic, which also says what to do when the key region is mostly absent (look for the same bytes elsewhere: page file strings, other processes, event logs and command lines, and report the missing pages as such). `memory.md` has one sentence naming the fields and has no room for more (8,000 of 8,000 characters); `adhoc.md` covers the derivation tools and has room. `absent_pages` is an observation of the mapping made in a separate run after the dump, not of the dump itself. A high count means the dump holds little of the region and a missing value in it is not evidence; a high `present_zero_pages` means zeros were written for pages the mapping reported readable, not that the memory held them.
7. **`pedump`, `dumpfiles` and `process_strings` stay recorded in `docs/design/12-open-issues.md`.**

## Alternatives Considered

- **A. Subclass `VadInfo` and measure while dumping (no second run).** One run, but it overrides `vad_dump` (a classmethod the stock `_generator` calls through the instance) and swaps the plugin behind a public tool name, so the files and rows depend on our copy of Volatility's logic. Rejected: a second run costs about a second on a warm cache and leaves the stock plugin as it is.
- **B. Derive the absent pages from the file's zeros.** The file does not say which zero pages were padded. Rejected: that is the ambiguity.
- **C. A per-page bitmap or the full list of absent pages.** A 4 GiB dump has a million pages. Rejected: runs, capped, say where and how much; the count is exact.
- **D. Extra columns on the `vadinfo` row.** The row is Volatility's, and `dumpfiles` and the other dumps would still have nowhere. Rejected.
- **E. Count the absent pages for `pedump` and `dumpfiles` too.** The files are not the layer's pages one for one. Rejected until a defined mapping exists (docs/design/12).
- **F. Publish the job without coverage when the second run fails.** It would bring back the question this ADR answers, with no way to see that it was lost. Rejected (ADR-0212).
- **G. Replace `zero_pages` with the two new counts.** ADR-0189's field is correct as an observation of the file and is already in use. Rejected.

## Consequences

- An investigator reads `absent_pages` and `absent_ranges` before reading a zero region as zeros: for the thread start page above the answer is "the page was absent from memory".
- A `vadinfo` dump job runs Volatility a second time; the job takes about a second longer on a warm cache, more on a cold one.
- `list_evidence_files` items of a `derived_files` artifact gain four fields; manifests without them return `null`.
- A mapping that reports a page readable does not guarantee that a read succeeds (as in ADR-0212); a page that reads as zeros under a readable mapping is counted in `present_zero_pages`, which therefore says the written value was zero and no more.

## Revisit When

- `pedump` or `dumpfiles` gets a defined page map, or another engine (MemProcFS) dumps regions.
- A region's absent runs exceed 64 often enough that the cap hides what a reader needs.

## References

- ADR-0189 (`zero_pages`), ADR-0212 (mapping-derived coverage and its file channel), ADR-0166 (`pe_headers`), ADR-0092 (dumps and the manifest), ADR-0168 (`derived_files`)
