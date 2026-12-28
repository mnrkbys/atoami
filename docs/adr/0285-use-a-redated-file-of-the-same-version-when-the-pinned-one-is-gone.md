# ADR-0285: Use a Re-dated File of the Same Version When the Pinned One Is Gone

- Status: Accepted
- Date: 2026-12-28
- Scope: `docs/design/11-entrypoints.md`「MemProcFSの導入」, `docs/design/14-quality-and-ops.md` 14.103

## Context

The setup lock pins each download by URL and SHA-256, so that only content the project has tried is installed (ADR-0045). MemProcFS names its release files after the version and a date, and upstream replaces them under the same tag. The 5.19.7 files were replaced by 5.19.8, and on 2026-12-27 the 5.19.8 files of 20261226 were replaced by files of 20261227 that differ in `leechcore` only (the 38 CSVs of a test image were the same). Each replacement makes a fresh installation fail until a release of AtoAmi moves the pin. The user decided that setup should go on by itself in this case.

## Decision

**When the pinned URL answers 404, `memprocfs` install and update use the one file of the same release tag whose name differs from the pinned one only by a later date**, verified against the digest GitHub's API gives for it. Anything else, including a failure to ask, stops as before. The lock is not rewritten. A warning, the JSON result and a file in the venv say that another file than the pinned one is installed.

This gives up part of what the pin is for. The digest comes from the same place as the file: it shows the download is what the release holds now, not that anyone has tried it, and someone able to upload to the release could put a file there. The narrow conditions and the warning are what remains.

## Alternatives Considered

### Keep refusing and move the pin in a new release

Rejected by the user: every replacement leaves new installations broken until then.

### Take the latest release or any newer version

Rejected. A different version can change the results, and ADR-0283 and the CSV declarations are made for a version.

### Mirror the pinned files

Rejected here. It keeps the pin whole but needs hosting and the redistribution of another project's binaries; to be discussed separately as a lasting measure.

### Apply it to every pinned download

Rejected. The other files are named by version only, so a replacement keeps the URL and is a digest mismatch, which stays refused.

## Consequences

- A new installation can hold a `leechcore` or other component no one on the project has run.
- `install` of MemProcFS may call GitHub's API, subject to its rate limit.

## Revisit When

Upstream stops replacing files, the project can mirror the pinned ones, or another tool names its files the same way.

## References

- [ADR-0045](0045-pin-setup-tools-artifacts-by-version-and-sha256.md)
- [ADR-0231](0231-install-memprocfs-from-its-release-archives.md)
