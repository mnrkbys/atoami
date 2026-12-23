# ADR-0232: Extract the Strings of Windows Compressed-Memory Pages with Their Owners

- Status: Accepted
- Date: 2026-12-01
- Scope: `docs/design/08-runner-contract.md`「圧縮メモリのストア」, `09`, `10` 10.10, `12`, `14`, `docs/mcp/06-evidence-access.md`

## Context

Since Windows 10, unused pages are compressed into the MemCompression store, so a scan of the image misses their strings. MemProcFS expands them; Volatility 3 (2.28.2) does not read the store.

Measured with MemProcFS 5.19.5, reading each process's pages that point into the store, merging equal contents, and checking a sample of strings against the image's bytes:

| Image | Distinct pages | Strings estimated absent from the image |
| --- | --- | --- |
| CLIENT-02 (19041) | 167,620 | about 486,000 of 1,117,344 |
| BelkaCTF 7 (19041) | 45,841 | about 570,000 of 963,014 |
| Snapshot38 (19041, page file) | 5,020 | about 2,600 of 14,555 |
| Win11Dump (22000) | 0 | none could be expanded |

On CLIENT-02, 97.5% of the pages belonged to one place, and some to up to 1,398. Of the 4,184 pages with several owners, 219 were one shared page and most of the rest were separate private pages with equal content. Reading took under a minute.

## Decision

The user decided the following.

- **`binary_strings` adds one row for the main image** with the strings of the store's pages (`offset_space: compressed_store`), enabled by default. Equal pages are scanned once; each page's every (pid, process name, virtual address) is kept in a table beside the TSV. Images where this is not possible get a warning and no such row.
- **`search_strings` returns up to eight owners** of such a string and always the total, without telling shared pages from equal copies.
- **A new read tool, `list_compressed_store_owners`,** returns them all, paged; an item whose owners were cut names that call. `pid` and `virtual_address` go straight into `memprocfs.vad_dump`.
- A hibernation main image is covered too.

From these followed: addresses are given as `0x` hexadecimal strings, as other results give them; a store offset is only meaningful for the analysis that numbered the pages, so items carry a `store_id` that the follow-up calls must repeat; `search_strings` takes an optional `offset_space` so that a range can be aimed at the store; unread pages and unlisted processes are reported in a warning, which most images will get; a process whose VAD map MemProcFS cannot build is named in a warning; the runner version rises.

## Alternatives Considered

- **A TSV per process with virtual addresses as offsets.** Hundreds of files, and shared contents repeated.
- **Expand the store's memory without its metadata.** Needs a decompressor of our own and gives no owners.
- **All owners inline in `search_strings`.** One item could carry over a thousand.
- **Extend `memprocfs.string_owner`.** A job and MemProcFS for a table lookup, and it would no longer answer one owner per string.

## Consequences

- The offsets are positions in the store's page sequence, not addresses; they must not be given to `memprocfs.string_owner` or `process_strings.ProcessStrings`.
- Store pages no process's page tables lead to (kernel pages) are not covered.
- Existing cases rerun `binary_strings`.

## Revisit When

- MemProcFS expands Windows 11 stores that it does not now, or offers the store's pages directly.

## References

- ADR-0085, ADR-0087, ADR-0173, ADR-0213, ADR-0227, ADR-0231
