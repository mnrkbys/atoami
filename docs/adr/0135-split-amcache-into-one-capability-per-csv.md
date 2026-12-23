# ADR-0135: Split Amcache into One Capability per AmcacheParser CSV, Each Keeping the CSV's Own Columns

- Status: Accepted
- Date: 2026-11-04
- Scope: `docs/design/10-normalized-schema.md` 10.3「Amcache」・「パターンB」, `docs/design/03-data-model.md`, `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.2・14.22・14.37, `docs/mcp/05-open-issues.md`, `docs/mcp/07-tool-catalog.md`, `docs/mcp/08-capability-query-profile.md`, `config/config.yaml`, `config/mcp.yaml`, `artifact_processor/vocabulary.py`, `artifact_processor/runners/schema.py`, `artifact_processor/runners/registry/amcache_parser.py`, `artifact_processor/mcp/`

## Context

This is the second stage of the redesign of the early runners' columns that the user approved (ADR-0133, ADR-0134).

`amcache_entries` stored four AmcacheParser CSVs in one table with a common set of columns:

- `path` held the file's full path for file entries, but the registry key name for drivers and device containers.
- `product_name` held `ProductName` for files, `Product` for drivers, and `FriendlyName (ModelName)` concatenated by the runner for device containers.
- `result_type` named the CSV the row came from.
- Each CSV's other columns went to `details` under their tool names (`SHA1`, `ProgramId`, `DriverSigned`, `IsConnected`, …), and the rest of each CSV's columns were not stored at all (`Sha256`, `Usn`, `LongPathHash`, `IsPeFile`, `DriverId`, `Inf`, `DiscoveryMethod`, …).
- The parent `amcache_items` was keyed on `(result_type, path)`, and rows without a key time or a path were dropped and counted in `W_AMCACHE_ROW_DROPPED` (56 of 835 `UnassociatedFileEntries` rows on the Lenovo ThinkPad sample).

The recent capabilities follow different conventions: one capability per source table (SRUM, UAL, browser); every source column as a column, converted by type rather than by meaning; unknown columns kept in `details.undeclared_columns` with a warning; rows keyed on their position in the source and never dropped for lacking a time.

The user chose to split Amcache by source table.

## Decision

1. Three capabilities replace `amcache_entries`, one per kind of CSV:
   - `amcache_file_entries`: `UnassociatedFileEntries.csv` and `AssociatedFileEntries.csv`, which share their columns. `is_associated` (0/1) says which CSV a row came from. Pattern B; the times are `file_key_last_write_timestamp` and `link_date`.
   - `amcache_driver_binaries`: `DriverBinaries.csv` (or the old misspelt `DriveBinaries.csv`; when both exist, `DriverBinaries.csv` is read). Pattern B; the times are `key_last_write_timestamp`, `driver_time_stamp` and `driver_last_write_time`.
   - `amcache_device_containers`: `DeviceContainers.csv`. Pattern A with `key_last_write_timestamp` as the time axis.
2. Every CSV column becomes a column named by the snake_case rule of 10.1. The value is converted by the declared type (TEXT, INTEGER, bool, time). A value that does not convert is null, with the original string in `details.unconvertible_columns`. A column the design does not list goes to `details.undeclared_columns` and is counted in `W_AMCACHE_UNDECLARED_COLUMN`. `application_name` keeps AmcacheParser's `Unassociated` as written. `driver_check_sum` is an INTEGER because AmcacheParser parses it as a decimal integer; `driver_type` stays text because AmcacheParser passes the registry string through.
3. Rows are keyed on `(source_file, row_index)`, plus `is_associated` for file entries. `source_file` is the hive's artifact-relative path (ADR-0134). No row is dropped: a row without times is stored as a parent alone (pattern B) or with a null time (pattern A). `W_AMCACHE_ROW_DROPPED` goes.
4. As for SRUM and UAL, the two pattern-B capabilities are served by `AmcacheParserChildTableRunner` and the pattern-A one by `AmcacheParserRunner`, sharing the code that starts AmcacheParser and reads its CSVs. Each runs AmcacheParser once per capability task, reading only that capability's CSV. `W_AMCACHE_CSV_NOT_STORED` is recorded only by the `amcache_file_entries` task, so the same CSV is not counted three times.
5. MCP tags: the file entries and driver binaries keep `execution` and `software_inventory`, which `amcache_entries` had. Device containers record hardware rather than an execution and get `system_info`.

## Alternatives Considered

- **Keep one capability and add separate columns for drivers and devices.** Most columns would be null on most rows, and the time kinds of the three CSVs would still share one `time_kind` vocabulary. The user chose the split.
- **Two capabilities for the two file-entry CSVs.** Their columns are identical and the association to a program is not about whether the file ran. One capability with `is_associated` keeps a single place to search for a file.
- **One runner class for both layouts.** `BaseRunner` writes and exports flat stores and `ChildTableRunner` parent/child ones (8章); a class serving both would have to route between them, which no runner does today.
- **Run AmcacheParser once and fill all three capabilities from that run.** A runner writes the store of the capability its task names; sharing one run across three tasks would need a cross-task cache, as ADR-0080 built for ESE replays. AmcacheParser takes seconds on a hive, so three runs cost little and add no machinery.
- **Keep dropping rows without a path or a time.** The rows were dropped because the old key needed both. A position key needs neither, and the rows still show that the key existed in the hive.

## Consequences

- `amcache_entries` disappears from the vocabulary, the configuration and MCP. Existing cases get the three new capabilities on the next `run`; the old store is no longer read. The project is unreleased, so no migration is provided.
- Values that were never stored (`Sha256`, `Usn`, `LongPathHash`, driver INF and package names, device discovery and pairing flags) become searchable columns.
- Each `run` of an `amcache_dir` starts AmcacheParser three times.

## Revisit When

- AmcacheParser changes the columns of these CSVs (the warning shows it).
- Windows 11 26H1 databases are to be stored (12章「Amcacheのデータベースの記録の格納」).

## References

- ADR-0082: Make Every Time of Amcache, ShellBag and Multi-Time Memory Rows a Child Row ([0082](0082-make-every-time-of-a-multi-time-row-a-child-row.md))
- ADR-0110: Collect Amcache's SQLite Databases Now, and Store Their Rows Once a Real Sample Exists ([0110](0110-collect-amcache-databases-now-and-store-them-later.md))
- ADR-0134: Identify Prefetch, LNK and Jump List Rows by Their Place in the Artifact ([0134](0134-identify-prefetch-lnk-and-jumplist-rows-by-their-place.md))
