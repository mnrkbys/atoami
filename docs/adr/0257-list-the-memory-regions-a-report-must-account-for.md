# ADR-0257: List the Memory Regions a Report Must Account For, Joined at Call Time from What the Case Stores

- Status: Accepted
- Date: 2026-12-14
- Scope: `docs/mcp/07-tool-catalog.md`「`list_memory_candidates`」, `docs/design/14-quality-and-ops.md` MCM-001, `artifact_processor/mcp/memory_candidates.py`

## Context

The IR05 chat runs report two denominators for memory (PE candidates, and executable regions without a PE row) and a state for each candidate, but the state table is built by hand from `list_evidence_files`, `get_adhoc_result`, the `derived_files` manifests and the investigator's own memory of what was read. chat4 reported both denominators (9 PE rows in 8 regions; 12 regions without a PE row) and no per-candidate state table, and a candidate dropped while copying a list into the report cannot be noticed. Everything needed is already stored: `vol_windows_vadinfo` lists every region with its file and protection (for the four processes of IR05, 18 regions with no file and an executable protection: 9, 4, 3, 2, equal to the `coverage.unbacked_executable` counts of ADR-0212; the 12 regions without a PE row are those 18 minus the 6 that hold the 9 PE rows); the `pe_headers` jobs hold the PE rows; each dump has a `derived_files` manifest (`args.pid`, `args.address`, `region_start/end`, `zero_pages`, `absent_pages`); the ad-hoc jobs name their inputs; the access log records every `evidence_read` and `evidence_search` with the artifact and byte range. Only the join is missing. The user decided (2026-12-14) to add it as a read-only tool whose states are facts, with an optional check of a report's references.

## Decision

1. **A read-only MCP tool `list_memory_candidates`** takes `case_id`, `host_id`, `artifact_id` (the `memory_dir`), `pid[]` (1 to 16, required: the denominators are those of the processes asked about) and an optional `report_refs[]`. It reads what the case stores, joins it at the moment of the call, runs no analysis, keeps no result, and writes only its own access-log entry.
2. **A candidate is a region the report must account for**: a stored `vol_windows_vadinfo` region with no file and a protection that includes EXECUTE (ADR-0212's "unbacked executable"), or a region holding a file-less PE row of a `pe_headers.PEHeaders` or `memprocfs.pe_headers` job (a read-write private region is listed only when it holds such a row). A region is identified by `<artifact_id>:<pid>:<region start>`. Without a stored `vadinfo` the call fails with `E_ADHOC_MEMORY_NOT_ANALYZED`; it never answers with an empty list.
3. **Each candidate carries facts**: its PE rows (analyzer, job, header address), its dumps (`derived_files` id, file, size, `zero_pages`, `absent_pages`), the analyses run on those dumps (YARA-X, DIE, capa, FLOSS jobs whose input is the dump), the scans run on the process (`memprocfs.yara`), what the access log holds about reading the dumps (counts and the merged byte range read; `null` without a log), and a `state` of `not_dumped`, `dump_not_materialized` (the manifest is there, the file is not), `dumped`, `dumped_partial` (a dump with absent pages) or `dumped_unknown_coverage` (the record has no page count). Reads are scoped by host, artifact and the dump file's path; a search that names no path is counted apart as a search of the artifact. The four-way confirmation of the skill (confirmed, partly confirmed, unreadable, not started) is the investigator's judgment and is not returned.
4. **`summary` gives the two denominators**: distinct file-less PE rows (one per process and header address, however many analyzers found it) and the regions that hold them, the candidates without a PE row, counts by state, and the processes no `pe_headers` job with a readable result has covered. Only a job that finished with a whole, readable result (no `error_code`, valid JSON lines, a line count equal to `result_count`) counts, and it credits the processes its coverage maps; a failed or torn job, a truncated one and one with no coverage are listed as incomplete with the requested processes they touch, and credit none. Only a dump whose sidecar matches a `derived_files` registered in `case.yaml` for this memory image (the registered `derived_from` source and operation ID) counts, and reads count from that registration's `registered_at`, so a dump re-created under the same name does not inherit earlier reads. A job with no usable result is listed, a file-less PE row that joins no stored region is counted, and either gives a warning: zero PE rows is not read as a finished survey. File-less means a private or pagefile-backed (`Pf`) region, as the MemProcFS driver counts it. The denominators and the reference check use every candidate; only the returned list is capped.
5. **`report_refs` is checked in the same call.** A reference is a `candidate_id` or `<pid>:<address>` (an address inside a region names it). The result lists references that name no candidate (`unknown`), candidates named more than once (`duplicate`) and candidates no reference names (`missing`).

## Alternatives Considered

### A stored capability made by a runner
Rejected: the state changes after the analysis (a dump, a read), so a stored result is stale or reset by the next reanalysis.

### An ad-hoc job
Rejected: a read of stored files needs no job, no retained result and no job limit.

### Guide and skill procedure only (what chat4 did)
Rejected: denominators were written, the state table was not, and a dropped candidate cannot be detected.

### `state` as the four-way confirmation
Rejected: whether content was understood cannot be derived from the files; a tool that claimed it would make "dumped and read" look like "confirmed".

## Consequences

- A report can show the two denominators and a per-candidate state table from one call, and check its list before it is sent.
- The candidate basis is operational (ADR-0212): a missing file name is not proof of injected code. Reads rest on the access log; a dump that failed is not stored, so it reads as `not_dumped`; the join of a PE row to a region is by the header's address; `analyses` say that a tool ran on the dump, not that it covered all of it.

## Revisit When

A report still drops candidates after the check; a failed dump should be listed; the candidate basis needs a region kind this does not list.

## References

- [ADR-0212](0212-report-what-pe-headers-could-read-in-a-coverage-key.md), [ADR-0218](0218-read-process-regions-and-pe-headers-with-memprocfs.md), `~/bench/memory-candidates-design.md` (the design proposal of 2026-12-14)
