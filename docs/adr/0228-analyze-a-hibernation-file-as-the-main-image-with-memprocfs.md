# ADR-0228: Analyze a Hibernation File as the Main Image with MemProcFS

- Status: Accepted
- Date: 2026-12-01
- Scope: `docs/design/03-data-model.md` 3.1.2, `docs/design/08-runner-contract.md`, `docs/design/12`・`14`, `docs/mcp/03-error-model.md`, `docs/mcp/06-evidence-access.md`

## Context

ADR-0227 reads `hiberfil.sys` for strings only; a `memory_dir` that holds nothing else is `E_INPUT_NOT_FOUND`, and on a machine seized hibernated the file may be all the memory there is. This ADR replaces that part of ADR-0227.

Read from a real file (Digital Corpora 2019 Owl, Windows 10 Pro, signature `WAKE`, 8.46 GB): MemProcFS's forensic mode completes in under three minutes and writes all its CSVs, with processes, modules, handles, services and files; the CSVs for network connections, event logs, Prefetch, Amcache and tasks are empty, with or without the page files; the PE header and YARA tools work; Volatility 3 cannot read it. The PFN database reads as empty: 4,000 random frames and the frames of loaded modules all come back as `Zero` with no process, while virtual-to-physical translation is right. The pinned LeechCore also recognizes the file from its plain path, which ADR-0227 and the chapter had wrong (they relied on a newer source).

## Decision

The user chose each of the following.

- **`hiberfil.sys` is the main image only when there is no other candidate** and `metadata.swap_files` does not name it. A main image that is that file, or that starts with `HIBR` or `WAKE`, is a hibernation main image.
- **MemProcFS is given `hibr://file=<path>`**, so that a file it would not recognize fails instead of being read as a raw dump. A path with `,`, `;` or `=` is `E_INPUT_INVALID`.
- **Volatility capabilities are `skipped`** by the resolver, before tool resolution and version probes, so that Volatility is neither required nor started for them, and Volatility ad-hoc tools are refused with `E_ADHOC_TOOL_UNAVAILABLE`, instead of asking for an analysis that cannot warm up. `string_mappings` keeps answering without an owner.
- **`memprocfs.string_owner` does not look the owner up**, because the PFN database of the real file would answer "no owner" for pages that have one.
- **MemProcFS analysis tasks record `W_MEMORY_HIBERNATION_PARTIAL`**; the ad-hoc tools say the same in their descriptions.
- **Page files are passed as for other images.**

One decision was made in design, not asked of the user: **`runner_version` does not change**, as an exception to the rule that a change to MemProcFS's arguments raises it. Only hibernation main images get other arguments, and raising it would rerun every MemProcFS analysis of every case. A renamed hibernation file that completed before keeps its result, without the warning, until it is reanalyzed.

## Alternatives Considered

- **Prefer `hiberfil.sys` or make it a second image when a dump is also there.** One `memory_dir` has one main image; register it separately.
- **Pass the plain path.** It works for the file read here, but a failed recognition would be silent.
- **Let Volatility run and fail.** The failure looks like missing symbols.
- **Answer owners from the PFN database anyway.** The answers would be wrong and look right.
- **No warning, only documentation.** Several capabilities come back empty, which reads as "not there".

## Consequences

- A case whose `memory_dir` holds only a hibernation file can be analyzed.
- Pages the file has no data for read as zeros (ADR-0227); MemProcFS tools cannot tell, and `absent_pages` of a region dump does not count them.
- A file with the `HIBR` signature and other Windows versions have not been tried.

## Revisit When

- A real file shows the empty capabilities or the PFN database filled.
- Volatility reads hibernation files.

## References

- ADR-0208 (MemProcFS capabilities), ADR-0213 (`memprocfs.string_owner`), ADR-0227
