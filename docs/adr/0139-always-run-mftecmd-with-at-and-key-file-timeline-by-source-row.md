# ADR-0139: Always Run MFTECmd with `--at`, and Identify a File Timeline Row by Its Source Row

- Status: Accepted
- Date: 2026-11-04
- Scope: `docs/design/10-normalized-schema.md` 10.6「file_timeline」「mft_entries」「$FILE_NAMEタイムスタンプの記録規約」, `docs/design/05-configuration.md`, `docs/design/14-quality-and-ops.md` 14.40, `docs/mcp/08-capability-query-profile.md`, `config/config.yaml`, `artifact_processor/config.py`, `artifact_processor/runners/schema.py`, `artifact_processor/runners/disk/mftecmd.py`, `artifact_processor/runners/disk/bodyfile_timeline.py`, `artifact_processor/mcp/`

## Context

This is the fifth stage of the redesign of the early runners' columns (ADR-0133 to ADR-0138).

- **`mft_entries.fn_*` overloaded null.** MFTECmd writes the `$FILE_NAME` (0x30) times only where they differ from `$STANDARD_INFORMATION` (0x10) unless given `--at`, which the configuration left off by default (`mftecmd.all_timestamps`). So a null `fn_created` meant "equal to `created`", and also "no 0x30 time at all" on rows without a `$FILE_NAME`. A reader had to `COALESCE` and could not tell the two apart. Every other column in the project uses null for "not observed". The user chose to always run with `--at`.
- **`file_timeline` was keyed on attributes.** The key was `(timestamp, timestamp_type, path, inode)`. `path` is nullable when the path cannot be resolved, and SQLite treats nulls in a unique index as distinct; the other columns are values, not identifiers. The recent capabilities, and stages 1 to 4, key a row on its position in the source.
- **Names and paths differed from the rest.** `file_timeline` called its time kind `timestamp_type`, where every other capability uses `time_kind`. The `$MFT` path was only in `mft_entries.details.SourceFile`, and `file_timeline` did not record its source file at all.

## Decision

1. `MFTECmdRunner` always passes `--at`. `mftecmd.all_timestamps` is removed from the configuration (an unknown key is rejected). `fn_*` holds the actual `$FILE_NAME` times; null means only that MFTECmd wrote no 0x30 time for the row.
2. `file_timeline.timestamp_type` is renamed `time_kind`, with the same eight values.
3. Both capabilities get `source_file`, the artifact-relative path of the `$MFT` or the bodyfile (ADR-0134); `SourceFile` leaves `mft_entries.details`.
4. `file_timeline` gets `row_index`, the 0-based position of the source row (MFTECmd's output row, or the bodyfile line, counting lines that were dropped), and is keyed on `(source_file, row_index, time_kind)`. The position is within that runner's own output: the `mft_entries` task runs MFTECmd with its own options (`recover_slack`, `dos_names`), so the two outputs need not have the same rows, and `inode` remains the way to join them.
5. `mft_entries` keeps its identifier key `(mft_entry, sequence, parent_mft_entry, file_name, other_attribute_id)`, which has no nullable or attribute column.

## Alternatives Considered

- **Fill an omitted `fn_*` with the 0x10 value instead of running `--at`.** Output stays the same size, but rows without a `$FILE_NAME` would get times they never had.
- **Key `mft_entries` on position too.** Its current key is made of identifiers only and was measured to be collision-free on a 788,693-entry `$MFT`; it is also how other capabilities join to it. There is no defect to fix.
- **Keep `timestamp_type`.** It is the only capability using that name for the same role.

## Consequences

- MFTECmd's JSON output grows by the 0x30 times it used to omit. `file_timeline`'s row count does not change, because a `$FILE_NAME` time equal to its `$STANDARD_INFORMATION` counterpart is still not an event.
- MFTECmdRunner and BodyfileTimelineRunner raise `runner_version`; existing cases rerun them, and `file_timeline` is rebuilt because its key changes.
- A configuration file that sets `all_timestamps` must drop the key.
- MCP callers use `time_kind` for `file_timeline`, as for every other capability.

## Revisit When

- MFTECmd changes what `--at` writes.

## References

- ADR-0134: Identify Prefetch, LNK and Jump List Rows by Their Place in the Artifact ([0134](0134-identify-prefetch-lnk-and-jumplist-rows-by-their-place.md))
- ADR-0133: Name Each Time of Prefetch, LNK and Jump List Rows with `time_kind` ([0133](0133-name-each-time-of-prefetch-lnk-and-jumplist-rows.md))
