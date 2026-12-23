# ADR-0086: Store `binary_strings` as Parent Files and Child Strings

- Status: Superseded by ADR-0087
- Date: 2026-10-22
- Scope: `docs/design/10-normalized-schema.md` 10.10・「パターンB」, `docs/design/08-runner-contract.md`「バイナリの文字列の抽出（PstringsRunner）」, `docs/design/14-quality-and-ops.md` 14.24, `docs/mcp/02-query-contract.md`「`search_strings`の契約」

## Context

ADR-0085 made `binary_strings` a pattern-A Capability: one flat `records` row per string carrying `file`, `file_offset`, `encoding` and `string`, a UNIQUE index on the provenance columns plus `file`, `file_offset` and `encoding`, and an FTS5 trigram index. It estimated the store at about 1.9 times the pstrings TSV.

This ADR replaces ADR-0085's store layout (its decisions 1 and 3) and its estimate. The rest of ADR-0085 stands unchanged: pstrings and its pin, the fixed encodings, no physical address in the store, `process_strings.ProcessStrings`, `search_strings`, and the alternatives it rejected.

The layout was implemented and run on Snapshot38 (8 GiB, 86.18 M strings) as the acceptance test. The store and its WAL reached 36 GB and still growing when a guard stopped the run to keep the host's C: drive (which holds the WSL virtual disk) from filling; earlier the same growth had filled C: and put the WSL root file system into emergency read-only mode.

Measured on a 5 M-line sample of the same image, with the implemented schema:

| Part | Bytes per row |
| --- | --- |
| `records` | 161 |
| UNIQUE index | 165 |
| FTS5 (`data` and `docsize`) | 34 |
| Total | about 360 |

Each row repeats `_source` (a 57-character class name), `_host_id`, `_artifact_id` and `file`, and the UNIQUE index repeats them again. The 1.9 estimate had come from an FTS5-only measurement, which left out both. The FTS5 index was not the problem.

The single write transaction (`_source`-scoped delete and insert, chapter 8) keeps every new page in the WAL until commit, so the WAL grows to about the size of the store while it is written.

The size per input byte also depends on the input. A dense input of `ABCD` and NUL repeated gives one string per 5 bytes; the reviewer reproduced the layout below on 200,000 such rows: input 1,000,000 bytes, store 9.6 MB, WAL 9.7 MB.

## Decision

1. **`binary_strings` is a pattern-B Capability.** The parent `binary_string_files` has one row per scanned file, with the common provenance columns, `_partition` and `file`, unique on (`_host_id`, `_artifact_id`, `_source`, `file`). The child `records` has one row per string, with `file_offset`, `encoding` and `string` as `record_columns`; `action`, `timestamp` and `timestamp_unix_ms` are always null. On the same sample this is about 81 bytes a row: `records` 32.5, the offset index 14, FTS5 data 23.8, and the length table 10.6, which item 3 drops.
2. **`ChildTableSpec` gains two declarations, used only by `binary_strings`.** `distinct_records` says the child rows cannot repeat (pstrings emits each offset and encoding once per file), so the per-child digests that pattern B keeps to count duplicates are not kept; at this row count they would take gigabytes of memory. `record_indexes` adds `records_offset(binary_string_file_id, file_offset)` to the child table for offset-range reads. The Runner passes the children of a file as an iterator and never holds them in memory.
3. **The FTS5 index stays external-content trigram, with `columnsize=0`.** The per-row length table serves only `bm25` ranking, which `search_strings` does not do.
4. **`search_strings` orders by the pattern-B order key**: the provenance columns, the parent's `file`, the parent `id` and `records.id`, so pstrings' output order within a file.
5. **Disk use is stated as a measured estimate, not a bound.** For Snapshot38 the raw TSV is about 3.8 GB and the store about 7–8 GB, with a WAL of about the store's size while it is written. Short, dense strings raise the row count per input byte: for such input the store and the WAL can each reach about ten times the input. Chapter 14.1's temporary-disk limit (1.5 times the input) does not hold for this Capability's WAL, and the chapter says so. A dense-input case is part of the tests so that this is measured, not assumed.

## Alternatives Considered

### A. Keep pattern A and drop only the UNIQUE index

About 195 bytes a row, about 17 GB for Snapshot38 plus a WAL of the same size. Rejected: still more than twice the parent/child layout, for no gain.

### B. Commit the store in batches to bound the WAL

Would keep the WAL small. Rejected: the delete and insert of a Runner's rows is one transaction so that a reader never sees a half-replaced store and a failed run leaves the previous rows (chapter 8); batching would give up both for one Capability.

### C. Drop the SQLite store and search the pstrings TSV with ripgrep

ADR-0085's alternative A. Still open: the user will decide between this layout and the TSV once the full-size store has been measured. It costs only the raw TSV on disk, but every search rereads it (about 5 s per query for 2.74 GB).

## Consequences

- The store for Snapshot38 drops from about 31 GB to about 7–8 GB, before the WAL.
- Pattern B now covers a Capability without time, and `ChildTableRunner` has two options that no other Capability uses.
- An analysis host needs free disk of two to three times the memory image for typical images and more for dense ones; nothing in the Runner checks for it yet.
- `query_records` shows a scanned file with no strings as one row with null child columns, as for any pattern-B parent without children.

## Revisit When

- The full-size measurement on Snapshot38 is far from 81 bytes a row, or the user chooses alternative C.
- Another Capability needs `distinct_records` or `record_indexes`.
- A disk-space check before the store write is wanted.

## References

- ADR-0085 (superseded by this ADR for the store layout; its other decisions stand)
- ADR-0008 (pattern-B parent columns as data), ADR-0047 (streaming tool output)
- `~/bench/pstrings/size_breakdown.py` (measurement script, outside the repository)
