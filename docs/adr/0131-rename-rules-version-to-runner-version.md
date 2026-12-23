# ADR-0131: Rename `rules_version` to `runner_version`

- Status: Accepted
- Date: 2026-11-02
- Scope: `docs/design/07-job-scheduler.md`「差分実行」「`rules_digest`の食い違い」, `docs/design/08-runner-contract.md`「判定規則の版」→「Runner自身の版」, `docs/design/09-result-store.md`「\_meta.jsonスキーマ」, `docs/design/10-normalized-schema.md`, `docs/design/14-quality-and-ops.md`, `artifact_processor/runners/base.py`, `artifact_processor/core/scheduler.py`, and every Runner/test referencing the attribute or the `_meta.json` field

## Context

ADR-0060 named the per-Runner, hand-raised integer that gates the differential run's skip decision `rules_version`: a Runner's own code/output version, raised by one in the same change that alters the rows or values it produces from the same input. ADR-0130 then added a second, unrelated mechanism next to it: `rules_digest`, a content fingerprint of *external* rule files (Hayabusa's `rules/`, RECmd's batch files) that a Runner's code does not control and that the Scheduler recomputes automatically, never by hand.

The two names now sit beside each other in the same differential-run decision and read as if they named the same kind of thing — "the version of the rules" versus "the digest of the rules" — when they answer entirely different questions: `rules_version` is the Runner's own code version; `rules_digest` is the content of a file the Runner reads at run time. `rules_version` never meant "the version of a rule set" to begin with (ADR-0060 defines it as the Runner's own decision-logic version), but the word "rules" invited that reading even before ADR-0130, and ADR-0130's own `rules_digest` next to it on the same `_meta.json.runners[]` entry makes the confusion sharper: a reader now has two `rules_*` fields with opposite consequences (one forces a rerun by itself when it is a code change, the other never reruns anything by itself) and no name to tell which is which without reading the prose.

The user decided, on 2026-11-02, to rename `rules_version` to `runner_version` everywhere it names this concept — the class attribute, the `_meta.json.runners[].runner_version` field, every message, chapter heading and test — with no backward compatibility: an old `_meta.json` entry holding only the retired `rules_version` key is not read as `runner_version` under any fallback. It is treated exactly as a missing `runner_version` already is (ADR-0060's existing rule: a completion with no recorded version does not match the current one), so it counts as a mismatch and the Runner reruns on the case's next `run`.

## Decision

- The Runner class attribute, the `_meta.json.runners[].runner_version` field, and every reference to either (differential-run comparison, `scheduler_reconcile` messages, chapter headings, test IDs and fixtures) are renamed from `rules_version` to `runner_version`.
- No code reads the retired `rules_version` key from an existing `_meta.json`, under any name or fallback. ADR-0060's own decision is otherwise unchanged: this ADR only renames the field ADR-0060 introduced, and ADR-0060's Status stays `Accepted` as the decision it recorded — a differential run reruns a Runner whose recorded version does not match the current one — still stands.
- Chapter 08's heading "判定規則の版" becomes "Runner自身の版" ("the Runner's own version"), and its text states plainly that `runner_version` is the Runner's own code/output version and is unrelated to the content of an external rule file, pointing to "外部ルールのダイジェスト" (`rules_digest`, ADR-0130) for that other concept.
- Every ADR already written (0060 through 0130) keeps the name `rules_version` in its own body, unedited: an ADR records the decision as it was made at the time, and `rules_version` was the correct, in-force name when those were written (`docs/index.md`「ADR」の運用規則, "ADRは書き換えない").

## Alternatives Considered

### Keep the name `rules_version`

Rejected by the user. The confusion ADR-0130 introduced does not go away on its own, and every future reader of chapter 07/08/09 or of `_meta.json` has to re-derive the distinction from prose each time instead of from the two names being visibly different.

### Read an old `_meta.json`'s `rules_version` key as `runner_version` (a compatibility fallback)

Rejected by the user. A fallback would add a second code path and a second concept (a retired key that still means something) to a mechanism this project otherwise keeps to one authoritative field per meaning. The cost of not having it is bounded and already has a name: ADR-0060 already treats a missing recorded version as a mismatch, so an old entry reruns once, the same outcome ADR-0060 itself accepted the first time this field was introduced (ADR-0060's own Consequences: "The first `run` of each existing case after this change reruns every runner once").

### Call it `output_version` instead of `runner_version`

Considered and set aside in favor of the user's chosen name. `output_version` describes what changes (the rows produced) rather than what owns the number (the Runner), and `runner_version` reads more directly as "this Runner's own version" when placed next to `rules_digest`, which is about the Runner's *input* (an external file), not its output.

## Consequences

- Every existing case's `_meta.json` holds only the retired `rules_version` key until its Runners next complete. The first `run` or `reanalyze` of such a case after this change reruns every Runner once (no recorded `runner_version` reads as a mismatch, same as a genuinely missing one always has), exactly as ADR-0060 already documented for the field's own introduction. No case data is lost; results already in `normalized.sqlite` are simply rebuilt.
- `rules_version` and `runner_version` never coexist as two live names for the same concept: the rename is immediate and total, not staged.
- `rules_digest` (ADR-0130) is unrenamed and unaffected; this ADR only removes the naming collision between the two, it does not touch what either one does.

## Revisit When

- Nothing currently anticipated; this is a naming correction with no behavioural change of its own beyond the one-time rerun already inherent to any `runner_version` mismatch.

## References

- ADR-0060: [Rerun a Runner Whose Rules Version Changed](0060-rerun-a-runner-whose-rules-version-changed.md) (the decision this ADR renames a field of, without changing; its own body and title keep the name `rules_version` as written)
- ADR-0130: [Warn on a Stale External Rules Digest Instead of Rerunning, and Scope Reanalysis by Capability](0130-warn-on-stale-rules-digest-and-scope-reanalyze-by-capability.md) (`rules_digest`, the concept this rename disambiguates `runner_version` from)
