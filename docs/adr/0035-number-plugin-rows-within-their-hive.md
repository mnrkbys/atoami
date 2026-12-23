# ADR-0035: Number Plugin Rows Within Their Hive

- Status: Accepted
- Date: 2026-09-26
- Scope: `docs/design/10-normalized-schema.md`「registry_entries」, `runners/registry/recmd.py`

## Context

`registry_entries` takes one row for each `(plugin)` row RECmd writes. The row's details come from RECmd's per-plugin output file (for example `out_UnInstall.json`), paired line by line in the order RECmd wrote them. Many plugin rows share every other column of the unique key: the same parent key, value name, map entry and timestamp. `plugin_detail_index` tells them apart. It held the zero-based line number of the paired line in the plugin file.

RECmd enumerates hives in parallel (`AsParallel` over its name patterns), so the order it processes hives in changes from run to run. A plugin file is shared by every hive that feeds that plugin, and each hive's lines are appended as it is processed. So where one hive's lines start in the file, and with it every line number after that point, depends on the processing order. The order of the lines within one hive does not change. For two same-locale runs with different hive orders, all 39 `(plugin, hive)` line sequences were identical.

The column is part of the unique key, and the unique-key columns form part of the MCP query tools' total order (`docs/mcp/02-query-contract.md`「全順序キー」). With line numbers, re-analysing the same input gave the same row a different key and a different position in that order. On the sample only one plugin was fed by two hives (`UnInstall`, from `SOFTWARE` and `users/NTUSER.DAT`), and 104 rows changed between runs. Once RECmd stops deduplicating hives (ADR-0034), identical copies feed the same files too. With two hives present twice, 22 of 38 plugins were fed by more than one hive.

## Decision

**`plugin_detail_index` is the zero-based position of the line among the lines this row's hive wrote to that plugin file.** The pairing itself is unchanged: rows are still matched to lines in file order, one cursor per file. Only the number stored changes. Every plugin row takes a position, even one whose line cannot be read, so the number stays the n-th line of that hive's share.

`hive_path` is already in the unique key, so a position that is unique within a hive keeps the key unique. The schema, the unique key and the MCP total order are unchanged.

Run through the new numbering, nine RECmd runs over the sample in five different hive orders gave identical keys for all 4,770 plugin rows, with no two rows sharing a key. Two runs with duplicated hives (8,507 plugin rows) did the same.

## Alternatives Considered

### A. Sort rows by hive path before numbering them in file order

Rejected. The numbers would repeat for identical input, but each hive's numbers would depend on how many rows the hives sorted before it contributed. If one hive is added, removed or skipped (ADR-0034), every row of every hive after it is renumbered. Numbering within the hive does not depend on any other hive.

### B. Remove the column from the unique key

Rejected. Without it, 4,179 of the sample's 4,770 plugin rows share a key with another row and would overwrite each other. Content-based substitutes fail in the same way: the plugin line's `BatchKeyPath` and `BatchValueName` still collide on 3,159 rows, and a hash of the whole line on 127. It would also change the schema and the MCP total order.

### C. Run RECmd once per hive, in path order

Rejected. Each run would write its own plugin files, so the line numbers would be real and repeatable. But the number of RECmd processes would grow from one per batch to one per batch per hive (from 2 to 12 on the sample), with the start-up and plugin loading each time, and the per-batch logs of ADR-0034 would be split further.

### D. Keep the raw line number in `details` as well

Rejected. It would let a row point straight at its line in the raw plugin file. But it would put back a value that changes between runs, and nothing reads it: the pairing is recomputed from the raw output whenever the task runs again.

## Consequences

### Positive

- Re-analysing the same input gives every plugin row the same key, and the same place in the MCP total order.
- A hive that is added, removed or skipped leaves the numbers of every other hive untouched.
- No schema change, and no migration: a re-run deletes the runner's rows and writes them again (the full-parse rule in `docs/design/08-runner-contract.md`).

### Negative

- The value no longer locates the line in the raw plugin file. Finding it means repeating the pairing, because a plugin line does not name its hive.
- Stores written before this change hold line numbers until the task is run again.

## Revisit When

- RECmd processes hives in a fixed order, or writes one plugin file per hive. Line numbers would then be repeatable as they are.
- RECmd starts writing the hive path into each plugin line. The pairing could then follow the hive directly.

## References

- ADR-0034 (Detect Unparsed Hives from the RECmd Debug Log, and Stop Deduplicating Hives)
- `docs/design/10-normalized-schema.md`「registry_entries」
- `docs/mcp/02-query-contract.md`「全順序キー」
- RECmd source, https://github.com/EricZimmerman/RECmd/blob/master/RECmd/Program.cs (read 2026-09-26): `FindFiles`
