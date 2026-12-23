# ADR-0004: Withdrawing Extract Manifest Entries

- Status: Accepted
- Date: 2026-08-25
- Scope: `docs/design/15-disk-image-extraction.md`「抽出記録の撤回」「削除時の扱い」

## Context

`extract_manifest.json` is a permanent record: it survives `prune-extracted` so that "what was extracted from where, and what was its hash" outlives the bytes and keeps a re-extraction verifiable. No operation removes an entry from it, and none should be able to edit one in place.

Operators still need to withdraw entries. Two cases arise in practice: a file pulled out ad hoc during triage that turns out not to be worth carrying as an artifact, and an extraction whose scope was drawn too wide and should be narrowed to a smaller profile.

The profile case was already covered, though not by a named mechanism. `extract` merges the previous manifest with the new one per `origin`: re-running a given origin discards that origin's previous file records for the volumes in scope, so a target dropped from a profile loses its manifest entry, its extracted bytes, and its `case.yaml` definition together. Nothing in the design said so, and the behavior read as an implementation detail of the merge rather than as the supported way to withdraw a record.

The ad-hoc case had no equivalent. `--path` both selects ad-hoc mode and carries the patterns, so the empty set is unrepresentable: narrowing to fewer paths works, narrowing to none does not. The only way through was a pattern deliberately written to match nothing, which leaves that pattern recorded in `adhoc_patterns[]` and raises `W_EXTRACT_TARGET_MISSING` — a record of an extraction that was never wanted, produced by an operation whose purpose was to remove records.

A second inconsistency sat next to this one. 15.9節 ruled that deleting or replacing a derived artifact keeps both the extracted bytes and the manifest entry, on the grounds that the extraction is a fact about the source `disk_image`. The result was three stores disagreeing: `case.yaml` lost the definition, the manifest kept an entry naming an `artifact_id` that no longer existed, and `extracted/` kept bytes nothing referenced. Whether the definition later returned depended on the idempotency check — a plain re-run treated the extraction as up to date and left it deleted, while `--force`, or any edit that changed a profile's sha256, silently re-registered it. Neither outcome was written down, and the operator could not tell which one they were about to get.

## Decision

Provide no way to edit a manifest entry. Withdraw records only by letting `extract` recompute the post-withdrawal state, and keep the `case.yaml` definition, the manifest entry, and the `extracted/` bytes synchronized in every operation that touches them.

**`extract --drop-adhoc`** gives ad-hoc extraction the empty scope that `--path` cannot express. It is mutually exclusive with `--profile` and `--path`, drops `origin=adhoc` file records and their bytes within the `--partition` scope, empties `adhoc_patterns[]`, and leaves `origin=profile` records untouched. A derived artifact left with no files loses its manifest entry and its `case.yaml` definition. It deletes bytes, so it requires `--confirm`, and it is a no-op when the scope holds no ad-hoc records — including after `prune-extracted`, since withdrawing a record does not depend on the bytes still being present.

**Deleting or replacing a derived artifact** also removes its manifest entry and its extracted bytes, revising the 15.9節 rule. The extraction event itself remains recorded in `operations_log.sqlite`, which is where an audit trail belongs; the manifest's job is to describe the current contents of `extracted/`, and an entry for something no longer registered describes nothing.

**The re-extraction hash comparison** covers only entries present in both the recorded and the newly built manifest. Withdrawing an entry and then re-extracting it must not read as a mismatch — the recorded side has no hash to disagree with. Every entry that exists on both sides is still compared exactly as before.

## Alternatives Considered

### A. An entry-level edit or removal command operating directly on the manifest

Rejected. It makes the manifest independently writable, so its contents stop being a function of the extractions that were run. Every consumer that trusts the manifest — the idempotency check, the re-extraction hash comparison, publication recovery — would have to treat it as possibly hand-shaped. Recomputing the whole state through `extract` keeps one writer.

### B. Extend `prune-extracted` with `--origin adhoc`

Rejected. `prune-extracted` is defined as "delete the bytes, keep the record," and it is the operation the FDE guidance points at for shortening the lifetime of plaintext copies. A flag that also deletes records would give one command two dispositions toward the manifest, and the safe reading of the command name would depend on which flags were passed.

### C. A separate `forget-extracted` subcommand

Rejected. It would express removal in a second place, duplicating the scope resolution, the staging-and-publish sequence, and the `case.yaml` reconciliation that `extract` already performs — and it would have to keep them consistent with `extract` forever. `--drop-adhoc` reuses that machinery by describing the desired end state instead of the removal.

### D. Refuse `delete-artifact` on derived artifacts

Rejected. It is the most internally consistent option — the extraction owns those definitions, so nothing else should delete them — but it forces a profile edit to drop a single artifact, and for an ad-hoc artifact it would mean re-running `--path` with the remaining set. Making the common correction expensive is a poor trade for the consistency gained, which the synchronized deletion also achieves.

### E. Keep the entry and record that its definition was withdrawn

Rejected. It preserves the manifest as a complete history, and it would stop the silent resurrection, but it adds a third state to every derived artifact — recorded and registered, recorded and withdrawn, absent — that the idempotency check, the recovery validator, and the definition reconciliation would each have to handle. The history it preserves is already in `operations_log.sqlite`.

## Consequences

### Positive

- Ad-hoc records can be withdrawn completely, without inventing a pattern that matches nothing or leaving one recorded.
- The three stores agree after every operation, so an operator reading `case.yaml` sees exactly what `extracted/` holds and what the manifest describes.
- A deleted derived artifact no longer reappears on a later `--force` or profile edit, because the entry that would have restored it is gone.
- Withdrawn bytes are reclaimed at the same time as the record, rather than remaining as unreferenced files inside `extracted/`.

### Negative

- The manifest is no longer an append-only history of everything ever extracted from an image. Reconstructing that history now requires `operations_log.sqlite`.
- `--drop-adhoc` is all-or-nothing within its `--partition` scope; withdrawing some ad-hoc records still means re-running `--path` with the set to keep.
- The re-extraction hash comparison is weaker: an entry absent from one side is no longer checked at all, so a manifest emptied by repeated withdrawals verifies nothing.
- `extract` now has a mode that extracts nothing, which reads oddly against the command name.

## Revisit When

A third origin joins `profile` and `adhoc`, which would make `--drop-adhoc` one flag of a family and argue for naming the origin instead; or an operational requirement appears for reconstructing withdrawn extractions from the case directory alone, without `operations_log.sqlite`.

## References

- `docs/design/15-disk-image-extraction.md`「抽出記録の撤回」「削除時の扱い」「アドホック抽出（プロファイル非依存）」「冪等性」
- `docs/design/11-entrypoints.md`「アドホック記録の撤回（`--drop-adhoc`）」「`disk_image`削除・差し替え時の`impact`」
- `docs/design/04-case-artifact-management.md`「削除・差し替え時の依存関係」
- [ADR-0002: Artifact Integrity Verification Timing](0002-artifact-integrity-verification-timing.md)
