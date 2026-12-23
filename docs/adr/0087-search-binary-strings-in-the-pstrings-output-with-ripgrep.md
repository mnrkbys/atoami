# ADR-0087: Search Binary Strings in the pstrings Output with ripgrep

- Status: Accepted
- Date: 2026-10-23
- Scope: `docs/design/10-normalized-schema.md` 10.10, `docs/design/08-runner-contract.md`「バイナリの文字列の抽出（PstringsRunner）」, `docs/design/05-configuration.md`, `docs/design/11-entrypoints.md`「`setup-tools`仕様」, `docs/design/12-open-issues.md`「文字列の索引（SQLite＋FTS5）」, `docs/design/14-quality-and-ops.md` 14.24, `docs/mcp/02-query-contract.md`「`search_strings`の契約」, `docs/mcp/03-error-model.md`, `docs/mcp/07-tool-catalog.md`, `docs/mcp/08-capability-query-profile.md`

## Context

ADR-0086 replaced ADR-0085's flat store with a parent row per scanned file and a child row per string, indexed with FTS5. This ADR replaces ADR-0086 entirely. The decisions of ADR-0085 other than its store layout and estimate still stand (pstrings and its pin, the fixed encodings, no physical address in the store, `process_strings.ProcessStrings`, a `search_strings` tool).

Before coding the ADR-0086 layout, the user asked for its full size. It was built for Snapshot38's main image and page files (100,376,561 strings, TSV 3.58 GiB) with the designed schema and one write transaction:

| Measure | Value |
| --- | --- |
| Store | 7.99 GiB (85.5 bytes a row: rows 37.4, FTS5 29.4, offset index 18.8) |
| WAL at its peak | 8.04 GiB |
| Write time | 7 min 26 s (rows 2 min 7 s, FTS5 rebuild 5 min 3 s, commit 15 s) |
| Search, first 20 hits | 4–59 ms |
| Offset range ±4 KiB | under 1 ms |

The row count per gigabyte of image was 7.8 M (`Windows_RAM.mem`) to 10.8 M (Snapshot38), so a 32 GB image, which the user expects to be common, would need a store of 20–30 GB, a WAL of the same size while it is written, and 20–26 minutes more per analysis.

ripgrep 15.2.0 over the same TSV on this host (16 cores):

| Query | Cache cold (guest) | Cache warm |
| --- | --- | --- |
| a GUID (10 hits) | 1.14 s | 0.21 s |
| `WUDFHost` (150 hits) | 1.01 s | 0.40 s |
| `powershell` (12,817 hits) | 0.93 s | 0.41 s |
| `http://` (46,097 hits) | 0.97 s | 0.40 s |

That is 3–4 GiB/s cold and about 9 GiB/s warm; for a 32 GB image, about 1–4 s a search. "Cold" evicted the TSV from the WSL guest's page cache only; the Windows host may still have cached the virtual disk. An earlier host measured about 5 s for 2.74 GB; the user attributes the difference to this host being newer. The same search in SQLite without the FTS5 index (a full scan with `instr`) took 7.6–9.7 s, slower than ripgrep, so a store without the index has no search benefit.

The pstrings TSV lists offsets in ascending order: across the three files and 100 M lines, none was out of order. With the offset written as 20 fixed-width digits at the start of each line, a byte offset in the TSV can be found by binary search over the file.

## Decision

1. **The strings stay in the pstrings TSV.** `PstringsRunner` keeps the TSV as raw output and writes one pattern-A `binary_strings` row per scanned file (`file`, `raw_file`, `raw_size`, `string_count`). Extraction remains part of the analysis (`run`), not an ad-hoc job, so the search never has to extract again.
2. **The Runner checks the TSV before it writes the rows**: the line format, UTF-8, the known encodings, and ascending offsets. A violation fails the task with `E_PARSE_FAILED`, because the search relies on that order.
3. **`search_strings` reads the TSV.** With `pattern`, it runs ripgrep (`tools.rg`, `--no-config -i -a -b`) with a regular expression that fixes the line's shape, `^[0-9]{20}\t<encoding>\t.*<escaped pattern>`, so a hit is always in the string field and never in the offset or the encoding. It stops ripgrep after `limit` + 1 hits and pages with a cursor holding the next file and byte position. Without `pattern`, a `file` and both offset bounds return every string in the range, found by binary search, without ripgrep. A range also narrows a pattern search to its bytes. A search over `mcp.query.strings.timeout_seconds` (default 30) fails with `E_QUERY_STRINGS_TIMEOUT`. Without ripgrep a pattern search fails with `E_QUERY_TOOL_UNAVAILABLE` and does not fall back to another engine.
4. **ripgrep is pinned by `setup-tools`** like `pstrings` (versioned placement, SHA-256 in the lock), using the static musl builds on Linux because no x86_64 glibc build is published. Only the MCP server needs it; `run` does not.
5. **The SQLite and FTS5 store is kept as a future option**, to switch to or to offer as a setting (12章「文字列の索引（SQLite＋FTS5）」).

## Alternatives Considered

### A. The ADR-0086 store (SQLite rows with an FTS5 index)

Searches in milliseconds whatever the disk is. Not taken now: the store and its WAL scale with the image and cost tens of gigabytes and tens of minutes for the images the user expects, while ripgrep answers in seconds. Kept as the future option above. Building the store in a separate file and renaming it into place would remove the WAL from the first analysis; that is part of the option.

### B. A store without the FTS5 index

Keeps offset-range reads and the existing query machinery. Rejected: a substring search becomes a full scan slower than ripgrep, so the store would cost disk and analysis time for no search gain; offset ranges are served by binary search over the TSV instead.

### C. Extract only on request, as an ad-hoc job

Would cost nothing until a search is needed. Rejected: every investigation that searches would wait for pstrings first, and results would expire like other ad-hoc results; extraction at analysis time costs only the pstrings run and the TSV.

### D. Verify every hit in Python instead of fixing the line shape in the expression

Would let ripgrep run a plain literal search. Rejected: the case folding of the server would have to reproduce ripgrep's, and a disagreement would drop or add hits silently. Anchoring the expression keeps ripgrep the single judge of a match.

## Consequences

- A memory image costs the TSV only, about 3.8 GB for Snapshot38 and six times the input for dense strings, and no extra analysis time beyond pstrings.
- A search takes about a second per 3–4 GB of TSV from disk and less from cache; it depends on the analysis host's disk and memory. Narrowing by artifact, file or offset range shortens it.
- The MCP server reads files under a Capability's `raw/`, which no other tool does; the TSV is checked against the row's `raw_size` before it is read.
- `query_records` on `binary_strings` lists the scanned files, not the strings.
- A `pattern` cannot contain a tab, a newline or a NUL.
- The ADR-0086 schema work in `ChildTableSpec` (`distinct_records`, `record_indexes`) is not needed and is not built.

## Revisit When

- Search latency becomes a problem in real investigations (then option A, fully or as a setting).
- pstrings stops emitting offsets in order, or another extractor is added.
- `search_evidence` adopts ripgrep (ADR-0042) or the two search tools are merged (`docs/mcp/05-open-issues.md`「検索ツールの統合」).

## References

- ADR-0085 (its decisions other than the store stand), ADR-0086 (superseded by this ADR)
- ADR-0042 (ripgrep for `search_evidence`, still Proposed), ADR-0045 (pinning `setup-tools` artifacts)
- Measurement scripts outside the repository: `~/bench/pstrings/fullsize.py`, `~/bench/rg/bench.py`
