# ADR-0078: Read the Windows 7 Paging-File Table from `MmPagingFile`

- Status: Accepted
- Date: 2026-10-20
- Scope: `VolatilityRunner`, the `paging_files.PagingFiles` plugin

## Context

ADR-0077 numbers page files from the kernel's paging-file table, read from `MiSystemPartition.Vp.PagingFile[16]`. That symbol exists from Windows 10 1507 onwards. On earlier versions the plugin fails, so the runner falls back to the default order and records `W_MEMORY_SWAP_TABLE_UNREADABLE` on every memory capability, even when no page file was collected. ADR-0077 left Windows 7, 8 and 8.1 until a verification image was available (its Revisit When).

On 2026-10-20 the user supplied a VMware snapshot of Windows 7 SP1 x86 (7601, PAE) with its `pagefile.sys`. With Volatility 2.28.2 and the image's own PDB:

- `MiSystemPartition` is missing. `MmPagingFile` and `MmNumberOfPagingFiles` are present.
- `MmPagingFile` is an array of 16 pointers to `_MMPAGING_FILE`, the same structure ADR-0077 reads, with `PageFileName`, `PageFileNumber` and `Size`. It reads without swap layers.
- The table held one entry: 0=`\??\C:\pagefile.sys`, 262144 pages, which equals the size of the collected file (1 GiB). `MmNumberOfPagingFiles` was 1.
- Passing that file as swap layer 0 adds rows to `windows.envars` (908 to 1367) and `windows.dlllist` (1945 to 1948).

## Decision

1. `paging_files.PagingFiles` reads `MiSystemPartition.Vp.PagingFile` when that symbol exists, and otherwise reads the 16 pointers at `MmPagingFile`. It chooses by symbol, not by Windows version. It fails when neither symbol exists or an element cannot be read, as before.
2. The output columns, the matching rules and the warnings of ADR-0077 do not change.
3. `VolatilityRunner.rules_version` goes to 3, because Windows 7 to 8.1 images now get table-based numbers instead of the default order.

## Alternatives Considered

- **Choose the array by the Windows version from `windows.info`.** Rejected: the symbol already says which layout the kernel has, and a version check would add a second source that can disagree with it (service packs, Server editions).
- **Use `MmNumberOfPagingFiles` to bound the loop.** Rejected: the newer layout is read as 16 elements skipping NULL, and reading the older one the same way keeps one rule. The count is not needed to find the entries.
- **Keep Windows 7 on the default order.** Rejected: the default order is already correct for a single `pagefile.sys`, but the warning on every capability is noise, and with several page files the table is the only source of the numbers.

## Consequences

- Windows 7 images get their numbers from the table, and the `W_MEMORY_SWAP_TABLE_UNREADABLE` warning stops for them.
- Windows 8 and 8.1 take the same path when their PDB has `MmPagingFile`, but no image of them has been checked (12章). Windows 7 x64 is also unchecked.
- Every memory capability of existing cases re-runs once because of the `rules_version` change.

## Revisit When

- A Windows 8 or 8.1 image becomes available.
- A Windows 7 to 8.1 image turns out to have neither symbol.

## References

- [ADR-0077](0077-number-page-files-from-the-kernel-table.md)
- 3章「ページファイルのスワップ層順序」
- 8章「ページファイルの表」
- 12章「Windows 8・8.1のページファイルの表（Memory系）」
- 14.20 ページファイルの表のテスト方針（PGF-010・PGF-021）
