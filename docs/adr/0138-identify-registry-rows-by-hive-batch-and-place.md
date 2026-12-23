# ADR-0138: Identify a Registry Row by Its Hive, Batch and Place, and Store the Value Type and Deletion as Columns

- Status: Accepted
- Date: 2026-11-04
- Scope: `docs/design/10-normalized-schema.md` 10.3「registry_entries」, `docs/design/08-runner-contract.md`, `docs/design/14-quality-and-ops.md` 14.39, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/schema.py`, `artifact_processor/runners/registry/recmd.py`, `artifact_processor/mcp/`

## Context

This is the fourth stage of the redesign of the early runners' columns (ADR-0133 to ADR-0137).

- **The unique key mixed attributes and nullable columns.** It was `(hive_path, key_path, value_name, sub_category, timestamp, plugin_detail_index)`. `timestamp` is an attribute of the row; `value_name` is null when RECmd cannot read the name (ADR-0044); `plugin_detail_index` is null on every row that is not a plugin row and existed only to tell plugin rows apart (ADR-0035). SQLite treats nulls in a unique index as distinct, so the key could not detect a duplicate on many rows, and on the others it depended on values that are not identifiers.
- **Values RECmd writes were lost or hidden.** `ValueType` (`RegSz`, `RegDword`, `(plugin)`, …) was read to decide whether a row is a plugin row and then dropped. `Deleted`, which marks a key or value recovered from unallocated hive space, sat in `details`. The batch a row came from sat in `details.map_source`.
- **`hive_path` was the path on the analysing host**, unlike the artifact-relative paths of ADR-0134.

ADR-0035 established that RECmd's order of rows within one hive is stable across runs, even though hives are enumerated in parallel and their rows interleave in a shared output file.

## Decision

1. The unique key becomes `(hive_path, batch, row_index)`. `batch` is the batch file whose output the row was read from (formerly `details.map_source`; null when unknown). `row_index` is the row's 0-based position among the rows that hive wrote to that batch's output.
2. `plugin_detail_index` goes. Plugin rows are still matched to their plugin file's lines in order, as before.
3. `value_type` (RECmd's `ValueType`, as written) and `is_deleted` (RECmd's `Deleted`, 0/1) become columns; `Deleted` and `map_source` leave `details`.
4. `hive_path` holds the artifact-relative path (ADR-0134), still naming the original file when a single hive is run through a temporary directory.

## Alternatives Considered

- **Keep the content key and only drop `timestamp`.** The remaining columns still include a nullable `value_name`, and two map entries of one batch can produce rows equal in every column but `sub_category`, so the key would need its special cases back.
- **Key on the row's line number in the output file.** Lines of different hives interleave differently on each run (ADR-0035); the position within the hive does not.
- **Rename `hive_path` to `source_file`.** It would match the browser and Amcache capabilities, but `hive_path` already names what the file is, and MCP callers and the RECmd vocabulary use it.

## Consequences

- RECmdRunner raises `runner_version`; existing cases rerun it on the next `run`, and the table is rebuilt because its key changes.
- Two rows equal in every attribute (for example the same value matched by two map entries that share a description) are kept apart by position.
- MCP callers can filter and group by `value_type`, `is_deleted` and `batch`, and pass `hive_path` to `read_evidence_file`.

## Revisit When

- RECmd's order within a hive turns out not to be stable for some input (the order ADR-0035 relies on).

## References

- ADR-0035: Number Plugin Rows Within Their Hive ([0035](0035-number-plugin-rows-within-their-hive.md))
- ADR-0044: Store an Unreadable RECmd Value Name as NULL ([0044](0044-store-an-unreadable-recmd-value-name-as-null.md))
- ADR-0134: Identify Prefetch, LNK and Jump List Rows by Their Place in the Artifact ([0134](0134-identify-prefetch-lnk-and-jumplist-rows-by-their-place.md))
