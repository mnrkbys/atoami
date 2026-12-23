# ADR-0218: Read Process Regions and PE Headers with MemProcFS as `memprocfs.vad_dump` and `memprocfs.pe_headers`, and Keep the Volatility Tools

- Status: Accepted
- Date: 2026-11-27
- Scope: `docs/mcp/06-evidence-access.md`「MemProcFSによる領域のダンプとPEヘッダー」, `docs/mcp/07-tool-catalog.md` (`start_adhoc_analysis`, `start_adhoc_derivation`), `docs/design/02-architecture.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` MRG-001 to MRG-008, `artifact_processor/runners/memory/memprocfs_driver.py` (`vad-dump`, `pe-headers`), `artifact_processor/runners/memory/memprocfs_regions.py` (new), `artifact_processor/runners/memory/volatility_plugins/pe_parse.py` (new, split out of `pe_headers.py`), `artifact_processor/runners/memory/adhoc_worker.py`, `artifact_processor/mcp/adhoc_catalog.py`, `artifact_processor/mcp/adhoc_memprocfs.py`, `artifact_processor/mcp/guide/adhoc.md`, `artifact_processor/mcp/guide/memory.md`

## Context

The user's direction (2026-11-26, recorded in `docs/design/12-open-issues.md`) is to move memory analysis toward MemProcFS while keeping Volatility as the fallback (hosts without the `memprocfs` venv). ADR-0213 did this for the string owner. Two of our Volatility tools read process memory through the layer's `mapping()`: `windows.vadinfo.VadInfo` (region dump, measured afterwards by `vad_absent.VadAbsent`, ADR-0217) and our `pe_headers.PEHeaders` (ADR-0166, coverage ADR-0212). ADR-0217 recorded that "a MemProcFS-based dump would fill the same fields from its own mapping".

Measured on IR03 and Snapshot38 with MemProcFS 5.19.4 (`~/bench/mpfs-mem/probe*.py`, 2026-11-27):

- `Process.memory.read_scatter(addresses, flags)` returns one entry per page with `data` (always 4096 bytes, zero-filled when the page could not be read, with or without `FLAG_ZEROPAD_ON_FAIL`) and `f`, a per-page success flag. `f` equalled a plain per-page read in all 256 pages of a test region. A call in which no page can be read raises `RuntimeError("Failed.")` (seen with a one-page region), so the driver reads each page on its own then.
- `Process.maps.vad_ex(cvadex-pages-base, cvadex-pages)` lists the pages of a VAD with a type: `A` active, `T` transition, `P` prototype, `Z` demand-zero, `C` (a software PTE with a page-file number). It lists 255 pages for a 256-page VAD in one case; the last page is simply not listed.
- Region `0x10c69bf0000`-`0x10c69ceffff` of IR03 pid 3316 (256 pages): the Volatility mapping reports 101 pages, MemProcFS reads 103 (52 `A`, 49 `Z`, 2 `C`). The two `C` pages read without the page file and fail with `FLAG_NOPAGING`, so they come from the in-memory compression store. Of up to 200 `C` pages per process sampled, almost all were unreadable (0 in most IR03 processes, 16 of 200 in pid 2248; 0 of about 560 in Snapshot38, whose swap file was not given). The one-page region `0x10c6bb00000` is absent in both engines.
- PE headers in IR03 pids 2188, 3316 and 8128: 79, 55 and 76 with the preliminary probe's simple scan (81, 57 and 77 in the committed driver's rows, which the worker stores) against 4, 4 and 2 with `pe_headers.PEHeaders`. Loaded modules sit on prototype (`P`) pages, which MemProcFS reads (39 of 40 sampled) and the Volatility layer's `mapping()` does not report.
- The MemProcFS Python VAD entry has no file name, and `protection` is a six-letter string (`p-rwx-`, `---wxc`), not `PAGE_*` names. `p.maps.vad()` raises for an exited process (pid 8324).

That `C` means "compressed" is an inference (the PTE carries a page-file number, the readable ones need no page file and fail under `FLAG_NOPAGING`); it is not confirmed in the MemProcFS source.

## Decision

1. **Two tools, named `memprocfs.vad_dump` and `memprocfs.pe_headers`.** `memprocfs.vad_dump` is a derivation (`start_adhoc_derivation`) with the arguments of `windows.vadinfo.VadInfo` (`pid`, `address`, both required) and `max_bytes`. `memprocfs.pe_headers` is an analysis (`start_adhoc_analysis`) with the argument of `pe_headers.PEHeaders` (`pid`, 1 to 16 values). Both run in the `memprocfs` venv through the driver (`vad-dump`, `pe-headers`) without forensic mode, as `memprocfs.string_owner` does, so neither needs the Volatility warm-up (`requires_analysis` false).
2. **The Volatility tools keep their names and behaviour.** `windows.vadinfo.VadInfo` is Volatility's own plugin name and `pe_headers.PEHeaders` is ours; they are the fallback. There is no rename in the manner of ADR-0213's `string_mappings.StringMappings`, because no name is freed: the new tools carry the `memprocfs.` prefix.
3. **`memprocfs.vad_dump` measures the absent pages in the pass that writes the file.** It reads the region in 256-page `read_scatter` calls and writes every page's `data` in order, so the file has the layout of `vadinfo`'s (file name `pid.<pid>.vad.0x<start>-0x<end>.dmp`, page *n* is the region's page *n*). `f` false is an absent page; a page read with `f` true and zero is a `present_zero_page` (a demand-zero page is one). The driver prints one object with the row and the page record in the shape of one entry of the ADR-0217 sidecar (`absent_pages`, runs capped at 64, `ranges_omitted`), and the worker checks its geometry with the function it uses for the sidecar (`absent_pages_of`). There is no second run and no sidecar plugin. The manifest keeps the same `absent_pages` map and stays `1.0`. A region over `max_bytes` is refused by the driver before it writes (`E_ADHOC_DUMP_TOO_LARGE`); an unknown process or an address in no region writes nothing (`E_ADHOC_DUMP_NOTHING_WRITTEN`, `dump_failures` names the `address`).
4. **`memprocfs.pe_headers` has MemProcFS's shapes, joined to `vadinfo` by `(pid, region_start)`.** Its columns are those of `pe_headers.PEHeaders` except that `protection` is the MemProcFS letter string, `vad_type` (`private`, `File`, `Image`, `Pf`) is new, and `file` and `private_memory` are dropped (MemProcFS's Python gives neither). `region_start` and `region_end` are the same VAD bounds, so the guide's join to `mem_windows_vadinfo` on `(pid, region_start)` stays for the file name and the `PAGE_*` protection. No `mpfs_vad` capability is added. The user chose this over mapping the letters to `PAGE_*` (lossy).
5. **One source of truth for the PE decisions.** What a header is and how a module is laid out (`parse_header`, `layout_of`, `find_headers` and their constants) moves to `volatility_plugins/pe_parse.py`, a pure module that imports the standard library only. The Volatility plugin and the driver both load it by its path (`importlib.util.spec_from_file_location`), so the plugin still imports nothing of `artifact_processor` and the driver (run with `-I`, importing nothing of the package) needs no copy. `pe_headers.py` re-exports the names its tests use.
6. **`coverage` keeps the ADR-0212 shape with MemProcFS's counts.** `pages_present` counts the pages `read_scatter` read (from the pages `vad_ex` lists), `regions_absent` the regions with none. `unbacked_executable` counts regions whose `vad_type` is `private` or `Pf` and whose `protection` has `x` at the fifth letter. A process whose VADs cannot be walked is `mapped: false`; an unknown pid is in `pids_not_found`. The driver writes the document to `--coverage-file` before the first row, and the worker validates it with the function it uses for the Volatility plugin (`read_coverage_file`).
7. **The memmap-like dump is deferred.** `windows.memmap.Memmap` stays; a `memprocfs.memmap_dump` is recorded in `docs/design/12-open-issues.md` for when it is asked for.

## Alternatives Considered

- **A. Rename the Volatility tools as ADR-0213 did.** No generic name is freed, and `windows.vadinfo.VadInfo` is not ours to rename. Rejected.
- **B. Copy the PE decisions into the driver with a test that keeps them equal.** Two copies drift, and the loader by path costs six lines. Rejected.
- **C. Map MemProcFS's protection letters to `PAGE_*` names and return `file` as null.** The mapping is lossy (the letters do not carry the guard and no-cache bits) and a null `file` reads as "no file". Rejected by the user.
- **D. Measure the absent pages in a second run, as for `vadinfo`.** The read already knows `f`. Rejected.
- **E. Replace `pe_headers.PEHeaders` and `windows.vadinfo.VadInfo`.** Volatility is kept for hosts without the venv (both are Windows-only), the file name and `PAGE_*` protection, and `pedump`/`dumpfiles`/`memmap`. Rejected.
- **F. Read every page of the VAD range, not the pages `vad_ex` lists.** A VAD may be a reserved range of terabytes; `vad_dump` bounds it by `max_bytes` and `pe_headers` reads only the listed pages. Rejected for `pe_headers`.

## Consequences

- An investigator gets far more `pe_headers` rows for loaded modules with MemProcFS than with Volatility; the row count is a difference in the pages read, not in the tool's quality. The guide says so.
- A region dump records its absent pages from the read that wrote it, and `list_evidence_files` returns its VAD columns in `items[].dump`.
- Decompression of compressed pages is available but rare in the samples measured (a few pages in IR03, none in Snapshot38); it did not change a result here.
- `list_adhoc_tools` lists two more tools; the tool enum of `start_adhoc_analysis` grows from 32 to 33 and that of `start_adhoc_derivation` by one.

## Revisit When

- A sample is found where MemProcFS recovers a compressed page that decides a conclusion, or the source of MemProcFS confirms what `C` means.
- A `memprocfs.memmap_dump` or a MemProcFS replacement for `pedump` is asked for.
- MemProcFS's Python VAD entry gains the file name.

## References

- ADR-0213 (MemProcFS string owner and the precedent), ADR-0217 (`absent_pages`), ADR-0212 (`coverage`), ADR-0166 (`pe_headers`), ADR-0092 (dumps and the manifest), ADR-0208 (MemProcFS venv and driver)
