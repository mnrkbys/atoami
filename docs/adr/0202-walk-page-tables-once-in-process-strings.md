# ADR-0202: Walk Each Page-Table Page Once in `ProcessStrings` Instead of Calling `mapping()` over Every Layer

- Status: Accepted
- Date: 2026-11-24
- Scope: `docs/mcp/06-evidence-access.md`「対象とするプラグインと引数」(`process_strings.ProcessStrings`), `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.24

## Context

`process_strings.ProcessStrings` (ADR-0085) answers which process owns the string at a position of a memory image: it turns the file offset into a physical page and looks the page up in the kernel layer and in each process layer. To find where a physical page is mapped it calls Volatility's `layer.mapping(0, maximum_address + 1)` on every layer and checks each returned run against the requested pages.

Investigators gave up on it: jobs ran for minutes to half an hour and several reports were written before they ended (chapter 12, 2026-11-19). Measured on 2026-11-24 (12 cores, WSL2):

- IR03 (a 2 GiB Windows 10 image, 95 processes): 5 min 49 s for 4 strings without `pid`; 5 min 37 s for 1 string; 5 min 40 s without the page file; 12 s with one `pid`, 18 s with five. IR01 (a 4.2 GB crash dump): 29 min 54 s.
- cProfile: 819.5 of 820.5 s are in the owner lookup. `mapping()` walks the four levels of the page tables again for every page in Python: about 42.3 million `_translate` calls, 34 million of them raising for a page that is not present. The kernel half of the address space is shared by every process and walked again for each of them. Symbols, `pslist` and output take about one second together.
- The time does not depend on the number of strings or on the page file. It grows with the number of processes and of their mapped pages.
- The answer needs only 10,861 distinct page-table pages (about 42 MB) to be read.

A prototype (`~/bench/ps-probe`, outside the repository) read each page-table page once, from the directory table base downwards, and looked only for the requested page frames. It returned the same rows in the same order as the current plugin on IR03 (733 rows) and IR01 (4 rows), in 1.5 s and 15.7 s. It did not check that a 4 KiB frame is backed by the image, which `mapping()` does; the two agreed on those images, but the design review found synthetic layers where they differ, so Decision 2 states that check.

## Decision

1. **Find the owners by reading the page tables directly, each table page once per level.** For the kernel and each process (only the requested `pid`s when given), start at the layer's directory table base (`page_map_offset`) and read the PML4, PDPT, PD and PT pages from the physical layer. A table page is read, unpacked and searched once per level and physical address, and the result is shared under that key, so the kernel half common to all processes is read once (a table reached at two levels, such as a self-referencing PML4 entry, is read once per level). Only at the last level (the page table, whose entries map 4 KiB pages) are the 512 frame numbers compared with the requested frames as a set, and a page table with none of them yields nothing; the upper levels hold pointers to tables or large pages and are always followed. A table page that cannot be read from the physical layer (`InvalidAddressException`) is dropped with everything below it, as Volatility's `_get_valid_table` does. The plugin's inputs, columns and row order do not change.

2. **The result is the same as `mapping()`'s.** The walk applies Volatility's own rules for 64-bit Windows layers (`WindowsIntel32e`), so that every row the current plugin returns is returned and no other:
   - an entry is valid when it is present, or in transition and not a prototype, at every level;
   - the frame number is masked with the layer's maximum physical address width (45 bits for `WindowsIntel32e`), read from the layer rather than written as a constant where Volatility exposes it;
   - a table whose 512 entries are all the same is treated as invalid;
   - every mapped chunk counts only when the physical layer reports the whole chunk valid (`is_valid(base, size)`), as `mapping()` checks each run: a 4 KiB page, a 2 MiB page and a 1 GiB page alike, so a page frame only partly or not at all backed by the image is not an owner;
   - a large page (PS bit at the PDPT or PD level) takes the entry with only the PAT bit cleared, without aligning it to the page size, and is a linear run from the chunk's first virtual address to that base: the virtual address of a physical page `p` inside it is the chunk's virtual address plus `p - base`. This follows the run `mapping()` yields, not `_translate` of each address (which combines an unaligned base and the offset with a bitwise OR);
   - an entry that points into the page file is not counted (the current plugin does not count runs that `mapping()` sends to the swap layer);
   - virtual addresses stay in the 48-bit space `mapping()` reports, not sign-extended.
   The apparent large-page mappings this keeps (chapter 12「`process_strings.ProcessStrings`の大ページの見かけの対応」) are reproduced as they are; whether to return them is a separate decision.

3. **A layer other than `WindowsIntel32e` keeps the current method.** 32-bit Windows layers (`WindowsIntel`, `WindowsIntelPAE`) have two or three levels and other entry formats, no sample of them was measured, and they are small; the plugin falls back to `mapping()` for them rather than carry a second walker.

4. **The equivalence is tested against Volatility itself.** Synthetic page tables (4 KiB, 2 MiB and 1 GiB pages, a 4 KiB page whose frame is partly or wholly outside the physical layer, transition and prototype entries, a table of identical entries, a large page whose chunk is partly outside the physical layer, a large page whose base is not aligned, an entry pointing to the page file, a table page that cannot be read, a table shared by two processes, a self-referencing PML4 entry) are loaded into a `WindowsIntel32e` layer, and the walk's owners must equal those found through `mapping()` on the same layer. The test runs where the Volatility environment is installed and is skipped elsewhere, so an upgrade of Volatility that changes `_translate` shows up as a failure rather than as different rows.

## Alternatives Considered

- **Scan only the user half of each process layer (below 2^47).** It removes the repeated walk of the shared kernel half, but every page of the user half is still translated one at a time in Python, so the gain is a few times at best, and the process rows for kernel addresses would disappear, which changes the result.
- **Keep the plugin and steer investigators to `pid`.** One `pid` still takes 12 s because the kernel layer is walked in full, and the investigator often does not know the `pid`, which is the case `search_strings` → `ProcessStrings` exists for.
- **Save rows as they are found, so a long job can be read before it ends.** It would not shorten the job, and the rows of a process only come once its whole layer has been walked.
- **Build a full reverse map of every physical page once per image and reuse it.** It makes later lookups instant, but the map must be built in full (the cost of today's plugin, once) and stored per image and Volatility version; the direct walk is already fast enough per request.
- **Fix `mapping()` upstream.** Its per-page Python walk is general to every layer and use; a change there is larger and slower to land, and the plugin would still walk the shared kernel half once per process.

## Consequences

- `ProcessStrings` without `pid` returns in seconds on the images measured (IR03 1.5 s, IR01 16 s), so the `search_strings` → `ProcessStrings` route can be used without knowing the process.
- The plugin carries about a hundred lines that restate part of Volatility's 64-bit translation rules. The test against `mapping()` is what keeps them in step.
- 32-bit images are as slow as before.

## Revisit When

- A Volatility upgrade fails the equivalence test.
- A 32-bit image is slow enough to matter.
- The apparent large-page mappings are decided on (chapter 12).

## References

- ADR-0085: [Extract Binary Strings with pstrings into an Indexed Capability, and Map Them to Processes with Our Own Plugin](0085-extract-binary-strings-with-pstrings-into-an-indexed-capability.md)
