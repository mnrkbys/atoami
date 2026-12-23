# ADR-0005: Ad-hoc `--path` Accumulates Instead of Replacing

- Status: Accepted
- Date: 2026-08-25
- Scope: `docs/design/15-disk-image-extraction.md`「アドホック抽出（プロファイル非依存）」「抽出記録の撤回」「冪等性」

## Context

`extract` merges the previous manifest with the new one per `origin`: a run that writes `origin=adhoc` records discarded every `origin=adhoc` record already held for the volumes in scope. Splitting one request across runs therefore destroyed the earlier half. `extract --path /a/x` followed by `extract --path /b/y` left only `/b/y` — the file extracted first was removed from `extracted/`, its manifest entry was dropped, and its `case.yaml` definition went with it. No warning, no error, and a summary line reporting a successful extraction.

Two design documents already asserted the opposite. `docs/design/11-entrypoints.md`「`--force`なしのextractは既存データを破壊しないため`--confirm`を要求しない」 makes non-destructiveness the reason `--path` needs no confirmation, and `docs/mcp/07-tool-catalog.md` publishes `start_extraction` on the strength of「追加のみ。既存の抽出物を壊さない」. The implementation contradicted both, and because `start_extraction` accepts `paths[]`, an agent calling it with a narrower set destroyed evidence without ever crossing the `--confirm` boundary that governs destructive operations.

The replacing behavior was not arbitrary. Before ADR-0004 there was no other way to withdraw an ad-hoc record: narrowing `--path` was the only mechanism, so `--path` had to mean "this is the whole ad-hoc request". ADR-0004 introduced `--drop-adhoc` and made that role redundant, but kept `--path` replacing and made the two flags mutually exclusive — carrying forward an assumption whose reason had just been removed.

## Decision

`--path` adds to the recorded ad-hoc set. `adhoc_patterns[]` becomes the union of every ad-hoc request still standing, and splitting a request across runs produces exactly what listing the paths in one run produces.

Withdrawal is spelled `--drop-adhoc` in both of its forms, so the two flags stop being exclusive:

| Form | Meaning |
| --- | --- |
| `--path X` | add X; requires no `--confirm` |
| `--drop-adhoc` | withdraw every ad-hoc record |
| `--drop-adhoc --path X` | withdraw, then extract X — that is, replace the set |

Every destructive form now carries `--drop-adhoc`, which requires `--confirm`. The invariant the two design documents already stated therefore holds as written, and no new flag is introduced to say "replace".

Internally this separates two things the code had conflated in one `current_origin` parameter: the origin a run *stamps on the files it writes*, and the origin whose previous records it *replaces*. A profile run replaces `origin=profile` — a profile is the declarative statement of everything it extracts, which is what makes narrowing a profile a withdrawal. An ad-hoc run replaces nothing unless `--drop-adhoc` says so.

Idempotency follows the same split. An accumulating `--path` is a no-op once every requested pattern is already recorded, so containment replaces the equality test; `--drop-adhoc --path` restates the whole set and keeps the exact-match test.

## Alternatives Considered

### A. Keep replacing as the default and document it clearly

Rejected. It requires amending both documents above to say `--path` is destructive, requiring `--confirm` for the ordinary additive use, and withdrawing `start_extraction`'s `paths[]` from MCP. That is a large cost paid to preserve behavior whose only original justification — being the sole withdrawal mechanism — no longer exists.

### B. Keep replacing as the default, but warn when files would be withdrawn

Rejected. A warning does not restore the `--confirm` boundary: the destruction still happens in an operation documented as non-destructive, and MCP callers do not see CLI warnings at all. It also leaves the surprising default in place and asks operators to read output carefully to avoid losing evidence.

### C. Add `--set-path` for the replacing form

Rejected. It expresses the same operation as `--drop-adhoc --path` in a second syntax, adds a fourth path-ish flag to the selection group, and needs its own `--confirm` rule since it is destructive while `--path` is not. Composing the existing `--drop-adhoc` keeps one flag responsible for withdrawal and one confirmation rule attached to it.

### D. Make profile extraction accumulate too, for symmetry

Rejected. The symmetry is one of implementation, not of meaning. A profile is a version-controlled file that declares everything it extracts, so re-applying it must drop targets removed from it — that is how narrowing a profile works and it is the documented withdrawal path for the profile side. Ad-hoc paths are typed at a console during triage. Treating both as declarative would leave no way to narrow a profile.

## Consequences

### Positive

- Splitting an ad-hoc request across runs is safe, and produces the same result as listing the paths together.
- `extract` without `--confirm` never destroys published output, so 11章's confirmation rule and the MCP publication rationale are true of the implementation.
- `start_extraction` with `paths[]` can no longer destroy evidence, whatever set an agent passes.
- Replacement remains available and is now visible in the command line, with the confirmation that a destructive act warrants.
- `_merge_derived_records` de-duplicates by `relative_path`, so re-extracting a recorded path updates its entry instead of recording the file twice — a latent duplication the replacing merge had hidden.

### Negative

- `adhoc_patterns[]` grows monotonically until `--drop-adhoc` is used, so it accumulates patterns that matched nothing on later images as well as those that did.
- Withdrawing one path out of several still means restating the ones to keep (`--drop-adhoc --path ...`); there is no "remove just this pattern".
- `--drop-adhoc` now has two behaviors depending on whether `--path` accompanies it, which is one more thing its help text has to convey.

## Revisit When

`adhoc_patterns[]` grows large enough in real cases that operators need to prune individual patterns, which would argue for addressing patterns by name rather than by restating the set.

## References

- `docs/design/15-disk-image-extraction.md`「アドホック抽出（プロファイル非依存）」「抽出記録の撤回」「冪等性」
- `docs/design/11-entrypoints.md`「アドホック抽出（`--path`）」「アドホック記録の撤回（`--drop-adhoc`）」
- `docs/mcp/07-tool-catalog.md`「公開する書き込み操作の境界」
- [ADR-0004: Withdrawing Extract Manifest Entries](0004-withdrawing-extract-manifest-entries.md)
