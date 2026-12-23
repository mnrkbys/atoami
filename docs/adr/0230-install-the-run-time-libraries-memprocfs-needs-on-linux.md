# ADR-0230: Install the Run-Time Libraries MemProcFS Needs on Linux

- Status: Superseded by ADR-0231
- Date: 2026-12-01
- Scope: `docs/design/05-configuration.md`, `08`, `09`, `11`「MemProcFSの導入」, `12`, `14`, `docs/mcp/06-evidence-access.md`

## Context

ADR-0209 takes only the YARA library from MemProcFS's Linux release tarball and states that nothing else in it is installed. This ADR replaces that sentence.

The PyPI wheel for Linux has none of the libraries `vmm.so` loads from its own directory, and a missing one is not an error. Measured with 5.19.4 on CLIENT-02 (Windows 10 19041):

- Without `libMSCompression.so`, compressed memory is not expanded: 1,903 of 195,740 pages sent to the compression store could be read; with it, 178,866. Forensic mode then also finds more: Prefetch rows went from 0 to 41, event log rows from 9,579 to 9,886, registry timeline rows from 65,928 to 68,840, and FindEvil rows fell from 902 to 603.
- Without `libpdbcrust.so`, MemProcFS says "Partial offline fallback symbols in use"; with it, more values differ (thousands of rows of the file and timeline CSVs).

So every Linux analysis so far read less than MemProcFS can. Earlier observations that compressed pages are rarely expanded were made in that state.

## Decision

The user decided that `setup-tools` installs the missing libraries.

- **From the same pinned tarball**, `libMSCompression.so`, `libpdbcrust.so`, `libpdbcrust2.so` and their licenses are placed beside `vmm.so` with the YARA files, and an empty `Symbols/` is made there for the downloaded PDBs, which otherwise go to `/tmp`.
- **`libssl.so.3` joins the up-front check** with `libcrypto.so.3`, under the same error code, because `libpdbcrust.so` loads both.
- **The shared forensic results are keyed by all these libraries**, and `MemProcFSRunner`'s `runner_version` becomes 2, because the same input now gives other CSVs.

## Alternatives Considered

- **Take only `libMSCompression.so`.** Symbols change results too, and the design already says they come from Microsoft's symbol server.
- **Warn at run time when a library is missing.** `setup-tools` now installs them; an installation made before has to be made again, which the version cannot detect. Not added.

## Consequences

- With `libpdbcrust.so`, an analysis on Linux downloads PDBs from Microsoft's symbol server, as chapter 8 describes and as the Windows wheel does.
- Existing installations must run `setup-tools update --tool memprocfs`; analyses completed between the code change and that update need `reanalyze`.
- `libMSCompression.so` is GPLv3; it is loaded only by the MemProcFS child process.
- On the real hibernation file of ADR-0228 the PFN database still reads as empty, so owners are still not looked up there.
- Windows 11 22000 (one sample) still expands nothing: it fails before the decompression, in the store's tree lookup.

## Revisit When

- The Linux wheel ships these libraries.

## References

- ADR-0208, ADR-0209, ADR-0210, ADR-0228
