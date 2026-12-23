# ADR-0077: Number Page Files from the Kernel's Paging-File Table

- Status: Accepted
- Date: 2026-10-20
- Scope: `memory_dir`, `VolatilityRunner`, `metadata.swap_files`, differential runs

## Context

Volatility 3 picks the swap layer for a paged-out PTE by the entry's 4-bit `PageFileNumber`, and the number is simply the position of the file in `--single-swap-locations`. A wrong order raises no error: Volatility reads another file's contents and returns wrong results quietly (3章「ページファイルのスワップ層順序」).

Until now the runner passed a fixed default order (`pagefile.sys` as 0, `swapfile.sys` as 1), or the order the examiner listed by file name in `metadata.swap_files`. When only `swapfile.sys` was collected it used no swap layer at all (`W_MEMORY_SWAP_INDEX_UNKNOWN`), because there was no way to place it at 1.

Investigation on 2026-10-19 and 2026-10-20 established:

- The registry values `PagingFiles` and `ExistingPageFiles` describe configuration and the files in use, not numbers, and never list `swapfile.sys`. They cannot be the source.
- The numbers live in the memory image itself. On Windows 10 1507 through Windows 11 25H2, `MiSystemPartition.Vp.PagingFile[16]` (`_MI_VISIBLE_PARTITION`) points to one `_MMPAGING_FILE` per page file, holding `PageFileName` (`\??\C:\pagefile.sys`), the 4-bit `PageFileNumber`, and `Size` in pages. The table sits in resident memory and can be read without swap layers.
- Two Windows 10 images (the Volatility reference image Snapshot38 and the Cookbook `Windows_RAM.mem`, 19041) both gave 0=`\??\C:\pagefile.sys`, 1=`\??\C:\swapfile.sys` (`WsSwapPagefile=1`), and 2=an unnamed virtual store (`VirtualStorePagefile=1`, no file). In Snapshot38, `Size` × 4096 equals the size of each collected file.
- Volatility 2.28.2 leaves no layer at an empty string in `--single-swap-locations` but still advances the number, so `"" swapfile.sys` makes `swapfile.sys` layer 1.
- After the warm-up, one more Volatility invocation costs one to two seconds.

## Decision

1. The runner reads the kernel table with its own Volatility plugin `paging_files.PagingFiles`, run once per artifact in the warm-up phase without swap layers. The output is kept in `_volatility/`. The plugin fails rather than return a partial table.
2. Each named table entry is matched to a file in `memory_dir`: first by `metadata.swap_files`, otherwise by the file-name part of the path, case-insensitively. When two entries share a file name (page files on several drives), neither is matched by name. Matched files are passed at their numbers; numbers without a file get an empty position.
3. `metadata.swap_files` changes from an ordered list of file names to a map from table path (`D:\pagefile.sys`) to file name (`pagefile_d.sys`). The table decides the number; the map only says which file is which entry. It is supplied through the existing `add-artifact --metadata` and validated at registration.
4. A page file matched to no entry, or a map path missing from the table, is not passed and is reported as `W_MEMORY_SWAP_FILE_UNMATCHED`, with the whole table and the unmatched files in `details`.
5. When the table cannot be read (Windows 8.1 and earlier, missing symbols, damaged image), the runner falls back to the default order with `W_MEMORY_SWAP_TABLE_UNREADABLE` and ignores the map.
6. The `metadata.swap_files` passed to a completed run is recorded as `_meta.json.runners[].swap_files`, and the differential run re-runs a completion whose value differs from `case.yaml`.
7. The table is not exposed as a capability.
8. `VolatilityRunner.rules_version` goes to 2.

## Alternatives Considered

- **Read the order from the registry.** Rejected: the values do not record numbers and omit `swapfile.sys`.
- **Put the table in `_host_values.json`.** Rejected: the table belongs to one memory image at its capture time, and one host can have several images with different tables. Building it before the run would also bring Volatility into the pre-processing stage, run it when no memory capability is enabled, and duplicate the warm-up's serialization. The host-values file holds values several runners share across artifacts, with conflicts between sources, and neither applies here.
- **Read the table through volshell, or in our own Python.** Rejected: volshell enters an interactive shell after its script, and reading the structures ourselves would rebuild symbol resolution that Volatility already does.
- **No map; leave page files on several drives unsupported.** Considered when it seemed the examiner could not know the table paths in advance. Rejected because whoever renamed a file at collection knows which drive it came from, and the warning prints the table for the case where nobody recorded it.
- **A dedicated `add-artifact` option for the map.** Rejected by the user in favour of `--metadata`: several page files with the same name are rare, `--metadata` works through every entry point (`add-artifact-batch`, the API), and `user_map` already uses it. A dedicated option would only spare JSON escaping on the CLI.
- **Match renamed files by size.** Rejected: two page files can have the same size, and it would need a rule for which files in `memory_dir` count as page-file candidates.
- **Expose the table as a capability.** Deferred until an investigation asks for it.

## Consequences

- The standard configuration needs no setting, and the numbers come from the evidence rather than an assumption.
- A `swapfile.sys` collected without `pagefile.sys` is now used when the table is readable.
- Every memory capability of existing cases re-runs once because of the `rules_version` change.
- `metadata.swap_files` in its old list form is no longer accepted. No compatibility layer is kept.
- Windows 7, 8 and 8.1 stay on the default order until their table (`MmPagingFile[16]`, unverified) is confirmed (12章).

## Revisit When

- A verification image of Windows 7, 8 or 8.1 becomes available.
- A Volatility upgrade changes how empty positions in `--single-swap-locations` are handled.
- An investigation needs the table itself as queryable data.

## References

- 3章「ページファイルのスワップ層順序」「metadata予約キー」
- 8章「ページファイルの表」「起動オプション」
- 7章「差分実行」、9章「`_volatility/`（メモリ解析の共有前処理）」「\_meta.jsonスキーマ」
- 12章「Windows 7・8・8.1のページファイルの表（Memory系）」
- 14.20 ページファイルの表のテスト方針
- [ADR-0066](0066-drive-volatility-plugins-through-one-catalog-driven-runner.md)
