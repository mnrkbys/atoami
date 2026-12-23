# ADR-0259: Warn When a Link Keeps a Large File's Verification from Being Reused

- Status: Accepted
- Date: 2026-12-14
- Scope: `docs/design/03-data-model.md`「検証結果の再利用」, `docs/design/11-entrypoints.md`

## Context

ADR-0249 does not reuse a verification of a file that is a link or is reached through one (condition 6). The refusal is silent: the operation reports `verified_now`, as it does for any read, and the `verified` record is still written. On a case whose evidence was registered through a link to another drive, every extraction read a 24.4 GB image again and every ad-hoc memory job read 5.4 GB again, and nothing said why. The fix is on the user's side (register the input where no link leads to it) once the cause is known, and cheapest at registration, before there are results that a replacement would delete.

## Decision

Warn with `W_VERIFY_REUSE_BLOCKED_BY_LINK` when the link is the only thing in the way: the file the path resolves to is large enough and on eligible storage, and the path as written has a link or junction in it. One warning per artifact and operation, naming the first such file and its real path, and saying that reuse needs the same set of files registered where none of them is reached through a link. Registering the real path of the input is enough when the link is above it; it is not when a file inside a directory artifact, or a file of a disk image, is itself a link.

It is given by `add-artifact` and `replace-artifact`, by `extract` for its source image (finish record and preview), and by `verify-artifact` on the artifact's row. These are where a user registers evidence or asks how it was verified. They are CLI output and the case's finish records; no MCP response carries it (`get_operation_status` does not return the rows).

Nothing else changes: not the reuse rule, the result, the exit code, or what is recorded.

## Alternatives Considered

### A. Resolve links when registering

Rejected. The registered path would no longer be what the user gave, and a user who repoints a link to move evidence would be left with the old target. It also does nothing for cases already registered.

### B. Allow reuse through links above the artifact root

Rejected here. It widens the weakening ADR-0249 accepted and changes ADR-0041's rule that a table is not used through a link.

### C. Warn on MCP evidence reads and ad-hoc job results too

Rejected. The same sentence on every call of a long investigation is read by the model, not by the person who can re-register. Adding it to `start_verification`'s status response would widen the MCP contract for one notice the person has already had at registration.

### D. Stop writing the `verified` record for a linked path

Rejected. The record is harmless (it is never used through a link), and not writing it would add a condition to every place that records.

## Consequences

- A case registered through a link says so at registration, at extraction and at full verification. `run` and every MCP response stay silent.
- Windows and ineligible storage never warn: the link is not what prevents reuse there.
- A directory artifact with a link somewhere inside it, but no large file reached through one, is not warned about, although MCP reads do not use its table either (ADR-0041).

## Revisit When

Users register through links and miss the warning, or ADR-0249's condition 6 changes.

## References

- [ADR-0249: Reuse a Per-File Verification for 24 Hours While Its Attributes Are Unchanged](0249-reuse-a-per-file-verification-for-24-hours-while-its-attributes-are-unchanged.md)
- [ADR-0041: Narrow Evidence-Read Verification to the File Read](0041-narrow-evidence-read-verification-to-the-file-read.md)
