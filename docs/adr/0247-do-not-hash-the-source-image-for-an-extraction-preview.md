# ADR-0247: Do Not Hash the Source Image for an Extraction Preview

- Status: Accepted
- Date: 2026-12-11
- Scope: `docs/design/15-disk-image-extraction.md`「冪等性・再実行・性能」, `docs/design/03-data-model.md`「保存済みアーティファクトの完全性再検証」, `docs/design/11-entrypoints.md`「`extract`の`--dry-run`出力要素」, `docs/mcp/07-tool-catalog.md`「`start_extraction`」

## Context

ADR-0002 lists `extract` among the operations that recompute the SHA-256 of the source `disk_image` before consuming it, and names previews of deletions as metadata-only. It does not say which side an extraction `--dry-run` is on, and the implementation verified. On a 24.4 GB image the whole-image hash takes about 95 s of a 96 s extraction and about 75 s of a dry run, and the MCP `start_extraction` dry run is synchronous, so the caller waits for it. In measured chat sessions, dry runs accounted for roughly 600 s of about 4,000 s.

A preview does not write any extracted file, register any artifact or record anything. What it returns is the plan: volumes, matched paths, counts. The real extraction that follows still verifies the image before it reads a byte for output.

## Decision

An extraction dry run, both the CLI `extract --dry-run` and the MCP `start_extraction` with `dry_run`, does not recompute the source image's SHA-256. It still requires the image to exist: the CLI and the core report `E_INPUT_NOT_FOUND` (or `E_ARTIFACT_NOT_MATERIALIZED` for a derived source). For a missing image, MCP returns `E_INTERNAL` in `error_code` and includes the underlying CLI/core code in the message text. This decision does not change that mapping, and clients must not branch on the code embedded in the message.

The preview carries `integrity_status: "not_verified"` at its top level, so a reader of the preview cannot take it as a statement that the image matches its recorded hash. The real extraction keeps ADR-0002's verification unchanged and still answers a changed image with `E_INPUT_HASH_MISMATCH`. The field is an enumeration so that a later state (for example a verified-now or a reused verification) is an addition, not a breaking change; this ADR defines only `not_verified`.

ADR-0002 is not rewritten. This ADR refines it for the one preview that had been hashing.

## Alternatives Considered

### A. Keep hashing in the preview

Rejected. It makes the cheapest, most repeated call cost more than most extractions' remaining work, with no protection: the preview publishes nothing derived from the bytes.

### B. Reuse an earlier verification for the preview and the extraction

Not chosen here. Trusting a stored verification is the territory of ADR-0002 alternative C and its Revisit clause, and needs its own decision.

### C. Add a separate "verified preview" mode

Rejected. It adds a mode for a case the real extraction already covers.

## Consequences

### Positive

- A dry run no longer waits for the whole-image hash.

### Negative

- A preview of an image changed after registration succeeds. Its plan describes the image as it is now; only the extraction detects the change. The `integrity_status: "not_verified"` field is the only signal in the preview.
- The preview's `volumes[]` and matched paths come from an unverified image, like any other evidence-derived value (`content_trust`).

## Revisit When

A caller treats a preview as evidence of integrity, or a verified-hash reuse (ADR-0002 alternative C) is accepted and makes the distinction moot.

## References

- `docs/adr/0002-artifact-integrity-verification-timing.md`
