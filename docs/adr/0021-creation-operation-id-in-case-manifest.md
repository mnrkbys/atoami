# ADR-0021: Record the Creating Operation ID in `case.yaml`

- Status: Accepted
- Date: 2026-09-11
- Scope: `docs/design/03-data-model.md`「3.3 CaseManifest」, `docs/design/04-case-artifact-management.md`「4.1 ケースの追加」, `docs/mcp/02-query-contract.md`「ケース発見のページング」, `artifact_processor/core/case.py`, `artifact_processor/cli/case_commands.py`

## Context

`list_cases` pages over the set of visible cases without taking a lock, and binds its cursor to a generation derived from that set. A `case_id` can be deleted and reused (4.1節・4.7節), and a case recreated under the same `case_id` and `name` is a different case that the generation must tell apart from the one a cursor was issued against. The generation therefore needs an immutable per-case identity that is fixed when the case is published and never repeats.

The first design took that identity from the case's own operation log: the `operation_id` of the first `case_create` entry in `operations_log.sqlite`, which is written in the staging directory before publication. No new persistent state was added. The `name` had to come from `case.yaml`, so each sample read two files.

Publication and withdrawal are both atomic renames of the whole case directory. Two reads of two files can therefore straddle a withdrawal and a republication under the same name, and a sample assembled from the old directory's `case.yaml` and the new directory's log is a tuple no case ever had. When the replacement has the same `case_id` and `name`, that tuple equals the new case's tuple and the generation comparison cannot see the crossing. Bracketing the manifest read with two log reads (I₁ / manifest / I₂, equal on success) closed that hole for successful samples. It did not close the failure path: after a failed sample, the design checked whether `case.yaml` still existed, retried once, and reported `E_INTERNAL` when the retry also failed. Existence at one final instant does not show which directory was under the name during either failed attempt, so two consecutive valid withdrawal/republication crossings were reported as a stably broken case — contradicting the same section's rule that `E_INTERNAL` is reserved for a case that is visibly broken while stable, and the error model's rule that concurrent deletion is never `E_INTERNAL`.

The failure path needs to attribute a failed read to a directory incarnation. When the log itself cannot be read, the log cannot supply that attribution, so the identity has to come from somewhere else.

## Decision

**`case.yaml` records `creation_operation_id`: the `operation_id` of the operation that created the case**, the same value the mandatory `case_create` entry carries. It is written into the staged manifest before publication (4.1節手順3), is never changed by any later operation, is excluded from the definition hash, and is not accepted in `case.request.yaml`. A manifest that lacks it is rejected with `E_CASE_SCHEMA_INVALID` rather than back-filled; a loader that invented a value on each read would make one case look like a new case every time it was read.

**`list_cases` samples each case from `case.yaml` alone.** `(case_id, name, creation_operation_id)` comes from one open and one read of one file. Because the manifest is replaced atomically (temporary file plus rename), the content of an opened file is always the complete definition one incarnation held at one instant, and the mixed-incarnation sample cannot be constructed.

**Failure classification needs no retry and no re-check.** A read has exactly two failure shapes, and withdrawal and breakage produce different ones:

- `case.yaml` is absent (including the directory being absent): the case is not visible at that instant. It is left out of this enumeration's generation; whether the withdrawal shows up is decided by the G₁ / G₂ comparison, exactly like every other set change.
- `case.yaml` opened but its content is unusable: the opened file is the complete definition of whatever incarnation was under the name when it was opened. Neither publication nor withdrawal can produce this state — either side of the rename shows a complete case or nothing — so this is a visibly broken case and is reported as `E_INTERNAL` with the `case_id`.

Neither classification depends on what is under the name afterwards, so a republication between two observations cannot change it.

## Alternatives Considered

### A. Prove directory stability with filesystem object identity

Keep the two-file sample and, on the failure path, compare the case directory's `(st_dev, st_ino)` before and after the retry; equal identity plus one-way withdrawal would show the same directory stayed under the name. Rejected. NTFS file reference numbers carry a sequence number and are not reused, but POSIX inode numbers are reused once the withdrawn tree is physically removed, so equality is a proof there only while the reader holds the directory open across the retry — which Windows cannot do through `os.open`, and where an open handle would block the very rename the reader must not obstruct. FAT-family identifiers are derived from directory-entry position and are reused immediately. The rule would have been correct per filesystem rather than by construction, and the case lifecycle already avoids host-dependent judgements wherever a rule can decide instead (4.1節「予約名の一致はファイルシステムの名前解決に合わせる」).

### B. Report concurrent set change whenever stability cannot be established

Keep the two-file sample and return `E_QUERY_CASE_SET_CHANGED` after any failed retry. Rejected. A case whose log is missing or empty is then reported as a set change forever: the caller restarts from the first page, gets the same answer, and is never told which case is broken. The design already rejects this outcome for CASE-011.

### C. Derive the identity from `created_at`

Rejected earlier and unchanged: `created_at` is a time, not an identifier. Its resolution depends on the clock, and a delete-and-recreate on a millisecond-resolution host can produce the same value. 4.7節 declines to name audit-archive generations by timestamp alone for the same reason.

### D. Keep the log as the identity source and read both files through one directory handle

`openat`-style reads relative to an opened directory descriptor would pin the incarnation on POSIX. Rejected. Windows has no `dir_fd` support in `os`, and a held directory handle there blocks the withdrawal rename. It would also leave the "log absent inside a visible directory" case dependent on whether a partially removed tree can be listed, which is again a filesystem property rather than a rule.

## Consequences

### Positive

- The sample is one file read; no bracketing protocol, no per-case retry, no existence re-check.
- `E_INTERNAL` and `E_QUERY_CASE_SET_CHANGED` are decided by the shape of one observation, not by a comparison of instants, so concurrent churn can never be reported as corruption.
- `list_cases` no longer opens `operations_log.sqlite`, removing the MCP server's read dependency on the operation log's storage format for case discovery.
- The identity is available to any reader of `case.yaml`, not only to readers that also parse the log.

### Negative

- `case.yaml` gains a field that exists to distinguish incarnations rather than to describe the investigation. It is excluded from the definition hash so that resubmitting the same definition remains idempotent.
- Manifests written before this change lack the field and are rejected on load. The project is in initial development and does not carry data forward, so existing development cases are recreated rather than migrated.
- The value duplicates the first `case_create` entry's `operation_id`. Both are written in the staging directory by the same operation, and neither is ever rewritten, so they cannot drift through product operations; a hand edit can still make them disagree, and the manifest's value is the one `list_cases` trusts.

## Revisit When

A second consumer needs a per-incarnation identity that `case.yaml` cannot carry (for example, a case published without a manifest), or case publication stops being an atomic directory rename — at which point the "complete definition of one incarnation" property this decision rests on would need re-establishing.

## References

- `docs/design/03-data-model.md`「case.yaml（canonical）正式フォーマット」「`creation_operation_id`の規約」
- `docs/design/04-case-artifact-management.md`「4.1 ケースの追加」「4.7 ケースの削除」
- `docs/design/11-entrypoints.md`「定義ハッシュの適用境界」
- `docs/design/14-quality-and-ops.md`「ケース発見のページング（必須）」
- `docs/mcp/02-query-contract.md`「ケース発見のページング」, `docs/mcp/03-error-model.md`
- `docs/reviews/DR-014.md`, `docs/reviews/DR-015.md`, `docs/reviews/DR-016.md` (F-0051)
