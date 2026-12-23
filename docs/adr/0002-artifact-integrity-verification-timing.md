# ADR-0002: Artifact Integrity Verification Timing

- Status: Accepted
- Date: 2026-08-24
- Scope: `docs/design/03-data-model.md`「保存済みアーティファクトの完全性再検証」

## Context

Canonical `case.yaml` records a SHA-256 value for every artifact. The initial implementation recomputed every recorded hash whenever the manifest was loaded. This made integrity verification implicit and comprehensive, but it also made metadata-only operations proportional to the total evidence size.

The sample E01 used for the extract stage is 34.7 GB. Rehashing it on every `status`, host definition update, dry-run, and other manifest read adds tens of seconds on a warm local disk and can cost substantially more on cold storage or a network share. These operations do not consume evidence bytes and cannot produce analysis output from altered evidence.

At the same time, checking only at registration is insufficient. Evidence can be modified after registration, and a runner or extractor must not silently process bytes that differ from the hash recorded in the case definition.

## Decision

Compute and record SHA-256 when evidence is registered or replaced. Recompute and compare it immediately before an operation consumes evidence content:

- `run` and `reanalyze` verify each artifact they will process;
- `extract` verifies its source `disk_image`;
- MCP or API evidence-content reads verify the artifact containing the requested bytes.

Loading canonical `case.yaml` validates its schema and path representation but does not hash every artifact. Metadata-only operations such as `status`, host updates, and deletion previews do not perform content verification.

A mismatch is always `E_INPUT_HASH_MISMATCH`; the operation must not consume or publish results from the changed evidence. Existence checks required to identify an operation target remain allowed but are not treated as integrity verification.

## Alternatives Considered

### A. Verify every artifact on every manifest load

Rejected. It gives strong implicit checking but makes unrelated metadata operations perform unbounded evidence I/O. The cost became material as soon as disk images were supported.

### B. Verify only through an explicit command

Rejected. Operators and automation can forget to run it, allowing analysis to consume evidence that no longer matches the case definition.

### C. Trust size and modification time as a cache

Rejected. They are useful performance hints but are not evidence-integrity proofs. Preserving timestamps while changing content is straightforward, and directory timestamps do not reliably capture descendant changes.

## Consequences

### Positive

- Metadata-only commands remain responsive regardless of evidence size.
- Every operation that derives or returns information from evidence still verifies the recorded hash first.
- The verification boundary is explicit and testable per entry point.

### Negative

- Content-consuming commands still pay the full hashing cost before processing.
- Entry points must opt into verification correctly; a newly added evidence-consuming path requires a corresponding verification test.
- Merely loading `case.yaml` no longer detects changed evidence.

## Revisit When

Measured pre-processing verification prevents the chapter 14 performance target from being met, or the storage backend provides a trustworthy immutable-object identity that can replace repeated byte hashing. In that case, consider a verified hash cache keyed by an immutable storage generation, not by timestamps alone.

## References

- `docs/design/03-data-model.md`「投入時の再検証」「保存済みアーティファクトの完全性再検証」
- `docs/design/04-case-artifact-management.md`「登録時の検証とno-op判定」
- `docs/design/15-disk-image-extraction.md`「冪等性・再実行・性能」
