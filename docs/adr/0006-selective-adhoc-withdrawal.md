# ADR-0006: Selective Ad-hoc Withdrawal by Pattern

- Status: Accepted
- Date: 2026-08-25
- Scope: `docs/design/15-disk-image-extraction.md`「抽出記録の撤回」「抽出マニフェスト（extract_manifest.json）」

## Context

ADR-0005 made `--path` accumulate and left `--drop-adhoc` as the only way to withdraw ad-hoc records. Withdrawing one pattern out of several therefore meant restating the ones to keep: `--drop-adhoc --path <everything else>`. That inverts the operator's intent, requires knowing the full remaining set, and grows more error-prone the more patterns are recorded — exactly the case where selective withdrawal is wanted.

Two further facts shaped the design.

Pattern-to-file attribution cannot be recovered from the manifest. Matching is delegated to `ImageSource`, which resolves each pattern with its own filesystem's rules — NTFS folds case, ext4 and XFS do not — and the code explicitly forbids callers from folding case themselves. `files[]` records `source_path` but not which pattern produced it, and recording one would still be wrong when overlapping globs both claim a file.

`adhoc_patterns[]` also sat at the top level of the manifest while withdrawal was scoped by `--partition`. `--drop-adhoc --partition p2` therefore emptied the request set for the whole image while leaving p3's ad-hoc files in place: a recorded request that no longer described the files it had produced, which is the same record-versus-reality divergence ADR-0004 set out to remove.

## Decision

Add `--drop-path <glob>`, repeatable, mutually exclusive with `--drop-adhoc` and — like it — refused with `--profile`, allowed with `--path`, and requiring `--confirm`.

**The unit of withdrawal is a recorded pattern, not a file.** A `--drop-path` value must equal an entry in that volume's `adhoc_patterns[]`; anything else is refused with `E_INPUT_NOT_FOUND` so a typo cannot read as a withdrawal that worked. File-level withdrawal is not offered: removing one of the three files a `/config/*` pattern produced would leave that pattern recorded with its output incomplete, and the containment-based idempotency check would then treat the extraction as done and silently restore the file on the next run.

**Withdrawal is implemented by re-extracting what survives.** The run drops every `origin=adhoc` file in scope and plans the patterns that remain, which puts pattern matching back in `ImageSource` where the filesystem semantics live. Overlap resolves itself: a file claimed by both a withdrawn and a surviving pattern is re-extracted by the survivor and therefore stays.

**The recorded set is readable from the CLI.** Requiring an exact match is only workable if the operator can see what is recorded, so `extract --list-adhoc` prints the patterns without opening the image or taking the case lock, and `extract --dry-run` reports them per volume. Without this the flag would oblige operators to read `extract_manifest.json` and know its internal shape.

**`adhoc_patterns[]` moves onto `VolumeRecord`.** The request set is recorded per volume, at the same granularity as the files it describes and as the `--partition` scope that withdraws them. Idempotency follows: a `--path` run is a no-op when every requested pattern is already recorded on every selected volume.

## Alternatives Considered

### A. Record the producing pattern on each extracted file

Rejected. It answers attribution without opening the image, but a file matched by two patterns can only carry one of them, so withdrawing that pattern would delete a file another pattern still covers. Storing a list of patterns per file fixes that at the cost of manifest state that has to be kept consistent through every merge, for a question re-planning already answers exactly.

### B. Match `files[].source_path` against the surviving patterns in Python

Rejected. It duplicates filesystem-specific matching outside `ImageSource` — the case-folding rules the layer exists to own — so the withdrawal could disagree with the extraction that produced the records. `docs/design/15.4`「パス指定規約」 is the authority for those semantics and it is implemented once.

### C. Plan for coverage only, and delete the withdrawn files in place

Rejected for now. It avoids re-copying the surviving files by using the plan solely to decide which existing bytes to keep, but it needs a file-level withdrawal mode threaded through both the manifest merge and the staging step, alongside the origin-level one. Ad-hoc sets are individual files found during triage (15.4節), so the copy is small; the optimization is available if real cases prove otherwise.

### D. Refuse `--partition` together with the withdrawal flags

Rejected. It removes the divergence by removing the capability, and partition-scoped withdrawal is meaningful on a multi-volume image. Recording the request at the granularity it is scoped at costs one field and keeps both.

## Consequences

### Positive

- One recorded pattern can be withdrawn without restating the others, and `--drop-path --path` withdraws and adds in a single run.
- Overlapping globs behave correctly without attribution state: what a surviving pattern still matches survives.
- `--partition`-scoped withdrawal no longer leaves the request set describing volumes it did not touch.
- A mistyped pattern fails loudly instead of reporting a successful withdrawal of nothing, and the values that would not be mistyped are one command away.
- `--list-adhoc` is the first read-only view of extraction state, and it costs nothing on a large or encrypted image because it reads only the manifest.

### Negative

- The surviving patterns' files are re-copied, so withdrawing one pattern costs I/O proportional to the ad-hoc set rather than to what was withdrawn.
- Withdrawal is coarser than the operator may expect when a pattern is a glob: dropping `/config/*` drops all three of its files or none.
- `adhoc_patterns[]` moved, so a manifest written before this change no longer validates — acceptable while the project has no compatibility obligation, and no migration is provided.
- `extract` now carries two withdrawal flags whose difference has to be read from the help text.

## Revisit When

Real cases show ad-hoc globs large enough that re-extracting the survivors is the dominant cost of a withdrawal, which would justify Alternative C.

## References

- `docs/design/15-disk-image-extraction.md`「抽出記録の撤回」「`--drop-path`の撤回単位」「抽出マニフェスト（extract_manifest.json）」「冪等性」
- `docs/design/11-entrypoints.md`「アドホック記録の撤回（`--drop-adhoc` / `--drop-path`）」「記録済みパターンの一覧（`--list-adhoc`）」
- [ADR-0004: Withdrawing Extract Manifest Entries](0004-withdrawing-extract-manifest-entries.md)
- [ADR-0005: Ad-hoc `--path` Accumulates Instead of Replacing](0005-adhoc-path-accumulates.md)
