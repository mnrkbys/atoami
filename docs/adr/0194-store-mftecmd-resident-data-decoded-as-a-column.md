# ADR-0194: Store MFTECmd's `ResidentDataDecoded` in a Column of `mft_entries`, as Written

- Status: Accepted
- Date: 2026-11-21
- Scope: `docs/design/10-normalized-schema.md`「mft_entries」「recycle_bin_entries」

## Context

MFTECmd 2026.11.0 adds `ResidentDataDecoded`, the last field of its `$MFT` output. For a FILE record whose resident `$DATA` is a Recycle Bin `$I` file (versions 1 and 2), it holds the decoded content as one string: `Version: 2 | Path: <original path> | Size: <size> | Deleted: <time in the --dt format>`. MFTECmd decodes `$I` files always, in records in use and in free records. With `--ir`, which `MFTECmdRunner` does not pass, the field also carries UTF-16 text of other resident data.

`recycle_bin_entries` already reads `$I` files in-house (ADR-0068), but only files that are still there. Once the Recycle Bin is emptied, the `$I` files are gone and leave no row. A small `$I` file is resident, so its bytes can stay in the free FILE record that held it until the record is reused. MFTECmd now reads those.

Run over the same inputs, MFTECmd 2026.11.0 wrote exactly what 2026.10.6 wrote apart from this field: IR03 (no `$I` in its `$MFT`), the Windows 10 sample (121 rows with a value) and the Windows 7 sample (1 row). Without a change, `MFTECmdRunner` drops the field, since it reads named fields only.

## Decision

`mft_entries` gets a nullable TEXT column, `resident_data_decoded`, from `ResidentDataDecoded`. The value is stored as MFTECmd wrote it, not split into parts. `MFTECmdRunner` still runs without `--ir`, so the column holds `$I` content only. `MFTECmdRunner`'s `runner_version` goes up, because its output changes. The column is not added to the default fields or to the summarizable fields.

## Alternatives Considered

- **Keep it in `details`.** This is the smallest change, but `where` cannot filter on `details`, and the question an investigator asks is "which records hold a `$I`", including deleted ones. `zone_id_contents`, also text MFTECmd reads from a resident stream, is a column for the same reason.
- **Split it into columns (original path, size, deletion time), or feed `recycle_bin_entries`.** The rows from free records would then be deletions that `recycle_bin_entries` could hold with a timestamp. But this parses MFTECmd's display text, whose shape is not a contract, and makes a second source of `recycle_bin_entries` rows with its own identity and duplicates (a `$I` file in use is in both). A runner stores what a tool writes and does not parse more out of it than the tool states. Reading free FILE records ourselves would be a new parser for one field.
- **Do not use it.** The rows from free records are evidence the project has nowhere else.

## Consequences

- Deleted `$I` content becomes queryable: `mft_entries` with `resident_data_decoded` not null and `is_deleted` 1.
- `runner_version` belongs to the runner class, and `MFTECmdRunner` serves both `mft_entries` and `file_timeline`. On the next run, the completed tasks of both capabilities run again, although only `mft_entries` gains a column; `file_timeline` comes out as before.
- If MFTECmd changes the shape of the string, the column follows it without a code change. A query that parses the text has to follow it too.

## Revisit When

- Investigators need the deletion time of a `$I` from a free record on a timeline, which needs the parts as columns.
- MFTECmd's `--ir` text, or another decoder, becomes something to store.

## References

- ADR-0068 (the Recycle Bin read in-house)
- ADR-0139 (`MFTECmdRunner` always runs with `--at`)
- EricZimmerman/MFTECmd `MFTECmd/ResidentDecoder.cs`, README「What's new in 2026.11」(Issues #260)
