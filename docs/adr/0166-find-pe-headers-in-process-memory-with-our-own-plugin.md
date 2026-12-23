# ADR-0166: Find PE Headers in Process Memory with Our Own Plugin, and Dump a Region As It Is

- Status: Accepted
- Date: 2026-11-14
- Scope: `docs/mcp/06-evidence-access.md`「対象とするプラグインと引数」「Volatilityによるファイルのダンプ」, `docs/mcp/07-tool-catalog.md`, `docs/design/02-architecture.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.52

## Context

ADR-0164 made the ad-hoc jobs a catalog of tools. A check against a real memory image (a workshop image with a DLL injected into `OneDrive.exe`) showed where an investigation still stalls. Three steps were supplied by a person who already knew the answer: which of the 92 rows that a YARA scan returned was the injected module, what its base address was, and which dump plugin would produce a readable file.

Measurements on seven memory images (`docs/design/12-open-issues.md`) showed that a module that does not come from a file lies in memory in one of three ways, and each needs a different extraction.

- Expanded to its in-memory layout, as a reflectively loaded DLL is. `windows.pedump.PEDump` reads it.
- Left in the layout of the file, as a .NET assembly loaded from a byte array is. `pedump` rearranges its sections and breaks it. Dumping the memory region unchanged gives a readable file.
- Embedded in the middle of a region, after a loader stub, in the layout of the file.

All three were present in one process. `windows.malware.malfind` reported none of them: the regions that held them were readable and writable, not executable.

Finding them took two Volatility runs (`vadyarascan` for the DOS stub string, `vadinfo` for the regions) and a script that joined the hits to the regions and kept those in regions without a file. The catalog had no way to dump one region; `windows.memmap.Memmap --dump` writes the whole process.

## Decision

1. **Add `pe_headers.PEHeaders`, a Volatility plugin of this project, as an analysis tool.**
   - It scans every region of the given processes (1 to 16) and returns one row per PE header: the region, its protection, whether it is private, its file if any, where the header is, the machine, DLL and .NET flags, the image size and time stamp, and `layout`.
   - A header is `MZ`, an `e_lfanew` below 4096 that points at `PE\0\0`, and an optional header magic of `0x10b` or `0x20b`. Headers anywhere in a region count, not only at its start.
   - It does not leave out regions that have a file. Which header is suspicious is the investigator's judgment, made from the row.
2. **`layout` is decided from one fact.** With `raw0` the smallest `PointerToRawData` and `va0` the smallest `VirtualAddress` of the sections whose `SizeOfRawData` and `PointerToRawData` are both above zero: no such section, an unreadable or implausible section table, or `raw0` above `va0` is `unknown`; equal values are `same`; a non-zero byte between `raw0` and `va0` after the header is `file`; all zero is `image`. It is a hint for choosing the extraction, not a verdict that the PE is sound.
3. **Add `windows.vadinfo.VadInfo` as a derivation tool, with `pid` and `address` both required.** The worker adds `--dump` and `--maxsize=0`. It writes the one region that holds `address`, from its start to its end. `--maxsize=0` removes Volatility's own 1 GiB limit, so that the job's `max_bytes` is the only bound and exceeding it ends as `E_ADHOC_DUMP_TOO_LARGE` like every other dump.

## Alternatives Considered

- **Combine `vadyarascan` and `vadinfo` inside the worker.** No plugin to write. Rejected: it scans the address space twice, searches for a string rather than the header, and the layout would still have to be decided by separate code that reads the memory again.
- **Leave the join to the investigator's agent**, with `vadyarascan` and the `mem_windows_vadinfo` records. Rejected: the agent would compare 64-bit addresses against region bounds for every hit and compute the base by hand. That is the step a person had to supply in the check.
- **Report only headers in regions without a file.** Fewer rows. Rejected: a module mapped from a file can be patched or hollowed, and the plugin would be deciding what is suspicious. The row carries `file` and `private_memory`, and the user's standing rule is that a tool returns what is there.
- **Decide `layout` by parsing the import table or by comparing section hashes.** Rejected: it depends on pages that are often not in memory (`docs/design/12-open-issues.md`), and the simple test agreed with the actual layout of the five modules examined in two images.
- **Have the plugin choose the extraction and dump the module itself.** One call instead of two. Rejected: a tool that reads would then add evidence (ADR-0092, decision 1).
- **Dump a region with `windows.memmap.Memmap --dump`.** Already in the catalog. Rejected: it writes every page of the process and no region boundary.
- **Carve from the middle of a region in the same change.** Deferred: the input would be a file of an existing derived artifact, which needs a derived artifact type that is not tied to `memory_dir` (`docs/design/12-open-issues.md`). A region dump already contains an embedded PE, at the offset the row gives.

## Consequences

- An investigator can go from a process to its in-memory modules and to a readable file with three calls, taking the address and the plugin from a row, and can cite that row as the `basis`.
- The project maintains a second Volatility plugin. It reads process memory through Volatility's layers and depends on their interfaces.
- A header whose first page is not in memory is not found.
- A PE embedded in the middle of a region is extracted as part of the whole region. Tools that expect a file starting with `MZ` cannot read it until carving exists.
- The `tool` enumeration of `start_adhoc_analysis` has nine values and that of `start_adhoc_derivation` four.

## Revisit When

- A module is found whose `layout` the test gets wrong.
- Carving from a derived artifact is added.

## References

- [ADR-0084](0084-run-ad-hoc-volatility-plugins-as-jobs-outside-the-case-lock.md)
- [ADR-0092](0092-dump-memory-files-into-derived-artifacts-under-a-manifest-lock.md)
- [ADR-0164](0164-generalize-ad-hoc-jobs-into-a-tool-catalog-and-keep-their-results.md)
- `docs/mcp/06-evidence-access.md`, `docs/design/12-open-issues.md`
