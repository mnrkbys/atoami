# ADR-0272: Name the Memory Region Coverage Tool and Its Result Without an Operating System

- Status: Accepted
- Date: 2026-12-22
- Scope: `docs/mcp/07-tool-catalog.md`「`list_memory_region_coverage`」, `docs/design/14-quality-and-ops.md` MRC-001, `docs/forensic-investigation-flow.md`, `skills/forensic-triage/`, `artifact_processor/mcp/memory_region_coverage.py`

## Context

ADR-0257 added `list_memory_candidates` for the memory regions a report must account for. Its decisions stay in force; this ADR changes names only. Before the first public release the name and several result fields turned out to say more about Windows than the tool does:

- "Candidate" does not say what is listed. The tool lists the regions a report has to cover, and what it returns is the state of that coverage.
- The result names a Windows analyzer: `pe_rows`, `pe_candidates`, `regions_without_pe_row`, and the basis values `vadinfo_unbacked_executable` and `pe_row`.
- The question came up whether Linux memory could have the same tool. Checked on 2026-12-22 with Volatility 3 2.28.2 and a Kali Linux 2023.2 VMware image (kernel 6.3.0-kali1, symbols from the public Abyss-W4tcher index): `linux.proc.Maps` lists the memory areas (with `--dump` to write them), `linux.elfs.Elfs` finds the areas that start with an ELF header, `linux.malware.malfind.Malfind` flags suspicious executable areas, and `linux.vmayarascan.VmaYaraScan` scans them. MemProcFS cannot open the image (it cannot identify the operating system), so the `memprocfs.*` tools stay Windows-only. The project stores no Linux memory capability yet, and Linux symbols are not fetched, so the tool is not available for Linux today. A Linux region (a VMA) fits the same idea as a Windows VAD, and the Linux equivalent of a file-less PE header is a file-less ELF header.

## Decision

1. **The tool is `list_memory_region_coverage`**, in `memory_region_coverage.py` (tests: `test_mcp_memory_region_coverage.py`, case ID `MRC-001`). Its inputs, `report_refs` (a `region_id` or `<pid>:<address>`), the region ID form `<artifact_id>:<pid>:<region start>`, the `state` values, the `E_ADHOC_MEMORY_NOT_ANALYZED` error and the audit behavior are unchanged.
2. **The result uses names that no operating system owns:**

   | Before | After |
   | --- | --- |
   | `candidates[]` | `regions[]` |
   | `candidate_id` (in a region, in `references.duplicate[]`, in the observation locator of kind `memory_region`) | `region_id` |
   | `summary.candidates`, `summary.candidates_returned` | `summary.regions`, `summary.regions_returned` |
   | `pe_rows[]` | `header_rows[]`, each row with `format` (`pe` now; `elf` when an ELF scan exists) |
   | `summary.pe_candidates` | `summary.image_candidates` |
   | `summary.regions_without_pe_row` | `summary.regions_without_image_header` |
   | `summary.pids_without_pe_headers_job`, `summary.pe_headers_jobs_incomplete` | `summary.pids_without_header_job`, `summary.header_jobs_incomplete` |
   | basis `vadinfo_unbacked_executable`, `pe_row` | `unbacked_executable`, `image_header` |
   | `W_MEMORY_CANDIDATES_TRUNCATED`, `W_MEMORY_CANDIDATES_PE_SURVEY_INCOMPLETE` | `W_MEMORY_REGION_COVERAGE_TRUNCATED`, `W_MEMORY_REGION_COVERAGE_HEADER_SURVEY_INCOMPLETE` |

3. **The job-related names are neutral too, although they point at a real job (`pe_headers`).** What they count is "the jobs that scan processes for image headers"; which tool ran is in each entry (`tool`, `analyzer`). A name that holds `pe_headers` would change with the first Linux job. The documentation names `pe_headers` and `memprocfs.pe_headers` as the jobs read for a Windows image.
4. **What is Windows-specific is stated, not hidden.** The region source stays `vol_windows_vadinfo`, the jobs read stay `pe_headers.PEHeaders` and `memprocfs.pe_headers`, and the catalog says so. Making the tool work for a Linux memory image is a separate decision (a Linux region source, an ELF header scan, symbols for Linux kernels).
5. **ADR-0257 is not rewritten and stays Accepted**: its decisions are valid and only the names change, so this ADR refers to it instead of superseding it.

## Alternatives Considered

### A. Keep `list_memory_candidates` and the PE names, and add Linux names later

Rejected. The names are a public interface from the first release, and a rename after it breaks clients, skills and recorded observations (`candidate_id` is stored in the investigation record's locator).

### B. Rename only the tool

Rejected. `pe_rows` and `pe_candidates` would stay in a tool whose name no longer says Windows, and would change on the first Linux support.

### C. A separate tool for Linux memory

Rejected. The question a report asks, which regions did we account for, is the same, and a second tool doubles what a client and the skill must know. A single tool that takes the region and header sources from the host's operating system keeps one result shape.

### D. Separate arrays per format (`pe_rows[]`, `elf_rows[]`)

Rejected. A region would carry one array per format, most of them empty, and a client would have to know every format name. One `header_rows[]` with a `format` column keeps the shape fixed.

## Consequences

- Clients and recorded observations written against `list_memory_candidates` or `candidate_id` break; the project is not released, so no alias is kept.
- The skill, the investigation flow, the tool catalog and the tests use the new names.
- Linux memory coverage stays unimplemented. The facts above are the starting point.

## Revisit When

A Linux memory capability is added, or a third header format appears.

## References

- [ADR-0257](0257-list-the-memory-regions-a-report-must-account-for.md), [ADR-0212](0212-report-what-pe-headers-could-read-in-a-coverage-key.md), [ADR-0260](0260-keep-the-investigation-record-on-the-server-with-every-report-as-a-milestone.md)
