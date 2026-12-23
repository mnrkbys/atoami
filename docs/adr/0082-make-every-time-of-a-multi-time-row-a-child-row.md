# ADR-0082: Make Every Time of Amcache, ShellBag and Multi-Time Memory Rows a Child Row, and Read Pattern B with an Outer Join

- Status: Accepted
- Date: 2026-10-21
- Scope: `docs/design/10-normalized-schema.md`「パターンB」・10.1・10.3「amcache_entries」・10.5「shellbag_access」・10.8・10.9, `docs/design/08-runner-contract.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.2・14.22, `docs/mcp/02-query-contract.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/schema.py`, `artifact_processor/runners/memory/`, `artifact_processor/runners/registry/`, `artifact_processor/mcp/`

## Context

ADR-0073 made every time of a SRUM or UAL row a child row (pattern B), so `from`/`to` and the time order reach all of them. It left the other capabilities whose rows carry several times as an open issue (12章「1つの行が持つ複数の時刻をタイムラインに出すこと」):

- `amcache_entries`: the key's last write, the PE link time and a driver's last write time;
- `shellbag_access`: the key's last write, the subkey's last write, and the created, modified and accessed times the item recorded for its folder;
- ten memory capabilities, each with two or more `datetime` columns (process and thread create and exit times, scheduled task run times, and others).

Only the first time of each takes part in the timeline; the others can be filtered with `where` and nothing else. The user asked for this to be fixed.

The MCP tools read pattern B with an inner join, so a parent with no child row is not returned at all. ADR-0073 accepted that and counted such rows in a warning, because no SRUM or UAL sample had one. That does not hold for memory. On the reference image (Snapshot38):

- `windows.shimcachemem.ShimcacheMem` returns no time in 264 of its 1,024 rows;
- `windows.registry.scheduled_tasks.ScheduledTasks` returns no time in 7 of 176.

Today these rows are visible as pattern A rows with a null time.

## Decision

1. **`amcache_entries` and `shellbag_access` become pattern B.**
   - Every non-empty time is a child row, with `time_kind` naming its column and a null `action`. The parents (`amcache_items`, `shellbag_items`) keep no time column.
   - Amcache's parent is unique on `(result_type, path)`, since `timestamp` is no longer a parent column. The Lenovo ThinkPad sample has no repeated path in any of its three Amcache keys. A repeat would be counted by `W_STORE_DUPLICATE_RECORDS`.
   - A ShellBag item's folder times are attributes recorded with the item, as a LNK file's target times are. LNK already keeps those as children, so ShellBags follows it.
2. **A memory capability with two or more `datetime` columns is pattern B, decided from the column types alone.**
   - The catalog declares nothing for this, and its `time_field` key is removed. With one `datetime` column, that column is the time axis; with none, there is no axis.
   - Values are kept as Volatility returns them. A thread's exit time of 1600 becomes a child row like any other.
   - `VolatilityRunner` writes parent and child tables for these capabilities and flat `records` for the rest.
3. **The MCP tools read pattern B with a parent-to-child outer join.**
   - A parent with no child is returned once, with the child columns (`timestamp`, `action`, `time_kind`, …) null.
   - It follows the existing null-time rules: it is excluded by `from`/`to`, placed last in `time` order and first in `time_desc`, and counted once.
   - In the total order key, its `records.id` is null, and its parent `id` alone places it.
   - This applies to every pattern B capability, the existing ones included.
4. **`W_SRUM_ROW_UNTIMED` and `W_UAL_ROW_UNTIMED` are removed.** They existed only because those rows were invisible. Rows do not change, so the SRUM and UAL runners keep their `rules_version` (8章「判定規則の版」 excludes warning changes).
5. **`mft_entries` and `logfile_transactions` stay pattern A.**
   - `mft_entries` has `file_timeline` for its times.
   - `logfile_transactions`' `attr_*` columns are attribute values the log recorded, not times of events, and `timestamp_max` is the bracket of an estimate.
6. **`rules_version` goes up** for `AmcacheParserRunner`, `ShellBagRunner` and `VolatilityRunner`.

## Alternatives Considered

- **Keep the inner join and warn about untimed rows, as ADR-0073 did.** Rejected: a quarter of the ShimCache rows on the reference image would disappear from every query.
- **Leave storage as it is and let `from`/`to` match any declared time column.** Rejected:
  - the time order and `query_by_intent`'s cross-capability order would still use one time per row, so the other times would be found but not placed on the timeline;
  - every read contract would need a second notion of a row's time.
- **Declare the pattern-B memory capabilities and their time columns in `capabilities.yaml`.** Rejected:
  - the column types already say which columns are times;
  - a declaration could be forgotten for a new plugin, and its times would silently stay off the timeline;
  - the memory runner converts by type alone (ADR-0066).
- **Apply pattern B only where the extra times are events (processes, threads, task runs), and leave attribute-like times (ShellBag folder times, PE link times, ShimCache file times) as columns.** Rejected: a timeline is where those times are compared with events, and LNK's target times are already on it.

## Consequences

- Every time of these rows is reachable by `from`/`to` and appears in the cross-capability time order.
- Counts of these capabilities count times, not records. A finished process counts twice in `mem_windows_processes`. Filtering on one `time_kind` counts records; adding `time_kind` `is_null` includes untimed ones.
- A parent with no child, in any pattern B capability, now appears in query results where it did not before.
- Rebuilding `columns.json` after a Volatility update can change a memory capability's pattern, if a plugin gains or loses a `datetime` column. The table of the ten in 10.1 is a record of the current catalog, not a declaration.
- Existing cases re-run the three runners on the next `run`.

## Revisit When

- A capability's times need different `action` values, as LNK's do.
- A plugin's `datetime` column turns out to be something other than a time of the row.

## References

- [ADR-0073](0073-make-every-event-time-of-a-srum-or-ual-row-a-child-row.md)
- [ADR-0066](0066-drive-volatility-plugins-through-one-catalog-driven-runner.md)
- [ADR-0067](0067-parse-shellbags-in-house-with-yarp-and-libfwsi.md)
- [ADR-0008](0008-declare-pattern-b-parent-columns-as-data.md)
