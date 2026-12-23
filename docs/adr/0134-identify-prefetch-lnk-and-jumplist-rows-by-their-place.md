# ADR-0134: Identify Prefetch, LNK and Jump List Rows by Their Place in the Artifact, and Store `source_file` Relative to It

- Status: Accepted
- Date: 2026-11-04
- Scope: `docs/design/10-normalized-schema.md`「共通規約」「パターンB」・10.4「prefetch_execution」・10.5「lnk_access」「jumplist_access」, `docs/design/08-runner-contract.md`, `docs/design/14-quality-and-ops.md` 14.2・14.34・14.36, `docs/mcp/06-evidence-access.md`, `artifact_processor/runners/schema.py`, `artifact_processor/runners/prefetch/`, `artifact_processor/runners/lnk/`, `artifact_processor/runners/jumplist/`

## Context

This is the first stage of the redesign of the early runners' columns that the user approved after comparing them with the conventions of the recent runners (browser, SRUM, UAL, memory). ADR-0133 already added `time_kind` to the same three capabilities.

The parent tables of `prefetch_execution`, `lnk_access` and `jumplist_access` differ from the recent capabilities in three ways:

- **Unique keys built from attributes.** `lnk_files` is keyed on `local_path, arguments, relative_path, working_directory, volume_serial, machine_id, source_file`. `local_path` may be null, and SQLite treats nulls in a unique index as distinct, so the key cannot detect a duplicate on those rows (ADR-0009 already recorded this). `pf_files` is keyed on `executable_name, pf_hash, source_file`. `jumplist_files` needs two partial unique indexes, one on `entry_number` for Automatic entries and one on `entry_index` for Custom ones. They are the only partial indexes in the project, and `UniqueIndex` carries `where_column` and `where_value` only for them. The recent capabilities key a row on where it was read: `(source_file, row_id)` or `(source_file, row_index)`. That is safe because every runner replaces all of its rows on each run.
- **`source_file` is a path on the analysing host.** PECmdRunner, LECmdRunner and JLECmdRunner store the path the tool printed: an absolute path, in Windows form when the analysis ran on Windows. SccaPrefetchRunner stores the absolute path it enumerated on the analysis host. The same evidence therefore yields different values depending on the runner and on where it ran. MCP's `read_evidence_file` rejects such a path, so a caller has to search for the file name with `glob` (MCP 06). The recent runners, and the in-house runners of the same period (`recentfilecache_entries`, `shellbag_access`, `recycle_bin_entries`, SRUM, UAL), store the path relative to the artifact.
- **Columns that differ between the two LNK capabilities.** `lnk_files` has `relative_path` and `working_directory` as columns, while `jumplist_files` keeps the same LNK fields in `details`; `DriveType` sits in `details` in both. `jumplist_files.pin_status` stores JLECmd's `True`/`False` text, while every other boolean column in the project is an INTEGER 0/1.

## Decision

1. Every column naming the evidence file a row was read from (`source_file` and the like) holds the path relative to the artifact, with `/` separators. This becomes a common rule in 10章「共通規約」. A runner that reads a tool's absolute path removes the artifact root (after dropping Windows's `\\?\` prefix). A path that cannot be placed under the root is stored as the tool printed it and counted in `W_SOURCE_FILE_OUTSIDE_ARTIFACT`.
2. The parent tables are keyed on where the row came from:
   - `pf_files`: `(source_file)`, one row per `.pf`;
   - `lnk_files`: `(source_file)`, one row per LNK file;
   - `jumplist_files`: `(source_file, entry_index)`, the CSV position within the file, for Automatic and Custom alike.
   The partial indexes go, and so do `UniqueIndex.where_column` and `where_value`, which nothing else uses.
3. `jumplist_files` gains `relative_path`, `working_directory` (empty string when absent, as in `lnk_files`) and `drive_type`. `lnk_files` gains `drive_type`. These fields leave `details`.
4. `jumplist_files.pin_status` becomes an INTEGER: `True`→1, `False`→0, anything else null.

`entry_number` stays TEXT. Whether JLECmd writes it in decimal or in hexadecimal could not be confirmed without a sample, and converting it on a guess could corrupt the value.

## Alternatives Considered

- **Keep `source_file` as the tool's path and add a separate relative-path column.** The tool's path describes the analysing host, not the evidence, and keeping both would give the reader two columns for one fact. The tool's output is still kept under `raw/`.
- **Key `jumplist_files` on `entry_number` for Automatic entries.** It is a real identifier, but Custom entries have none, which is what forced the two partial indexes. One key that works for both kinds is simpler, and the position is stable because the runner rewrites its rows on every run.
- **Fail the task when a tool's path is outside the artifact.** That would discard rows over a presentation problem. Storing the tool's value keeps the row, and the warning shows the case.

## Consequences

- PECmdRunner, SccaPrefetchRunner, LECmdRunner and JLECmdRunner raise `runner_version` again, so existing cases rerun them on the next `run`. `ChildTableRunner` rebuilds the tables because their DDL changes (8章「スキーマ変更時のテーブル再作成」).
- MCP callers can pass `source_file` of these capabilities straight to `read_evidence_file`, except on rows counted in `W_SOURCE_FILE_OUTSIDE_ARTIFACT`, whose tool path is still absolute and has to be found with `glob` as before.
- The same `.pf` analysed by PECmdRunner and SccaPrefetchRunner now has the same `source_file`.
- Later stages apply the same rules to amcache, `event_timeline`, `registry_entries` and the NTFS capabilities.

## Revisit When

- A sample shows how JLECmd writes `EntryNumber`; `entry_number` can then become an INTEGER.

## References

- ADR-0009: Align Pattern-B Column Nullability with Chapter 10 ([0009](0009-align-pattern-b-nullability-with-chapter-10.md))
- ADR-0019: Keep Both Machine Identities a Jump List Records ([0019](0019-jumplist-two-machine-identities.md))
- ADR-0133: Name Each Time of Prefetch, LNK and Jump List Rows with `time_kind` ([0133](0133-name-each-time-of-prefetch-lnk-and-jumplist-rows.md))
