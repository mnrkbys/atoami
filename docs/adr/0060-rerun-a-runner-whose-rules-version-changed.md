# ADR-0060: Rerun a Runner Whose Rules Version Changed

- Status: Accepted
- Date: 2026-10-15
- Scope: `docs/design/07-job-scheduler.md`「差分実行」, `docs/design/08-runner-contract.md`「判定規則の版」, `docs/design/09-result-store.md`「\_meta.jsonスキーマ」, `artifact_processor/core/scheduler.py`, `artifact_processor/runners/base.py`

## Context

A differential `run` skipped a runner whenever `_meta.json` recorded it as `completed` and its outputs passed the completion-marker checks. Nothing in the decision said which rules the result was made with. `tool_version` was specified but not used, and runners with no external tool (`LogFileEventsRunner`, `SccaPrefetchRunner` and others) have no version that changes when their rules change. After ADR-0059 added `logfile_transactions` rows, existing cases kept the old rows until someone ran `reanalyze`.

Chapter 12 listed this as an open issue, together with a second problem: `reanalyze` works only per artifact, so refreshing `logfile_transactions` on an `ntfs_metadata_dir` also reran MFTECmd (about five minutes on the sample).

## Decision

- Every runner declares `rules_version`, an integer starting at 1, as a class attribute. A change that alters the rows or values a runner produces from the same input raises it by one in the same change. Changes that leave the rows as they were (performance, refactoring, warning wording) do not.
- When a runner completes, the scheduler writes the version into `_meta.json.runners[].rules_version`.
- The differential run skips a `completed` runner only when the recorded version equals the runner's current version. A completion with no recorded version is treated as a mismatch.
- A mismatch puts the runner back on the run list and is logged as `scheduler_reconcile` (`result_status=rejected`) with both versions in the message. It is not a fault, so it adds no case warning.
- `tool_version` stays out of the decision.

## Alternatives Considered

- **A capability (or runner) scope for `run`, `reanalyze` and `start_analysis`.** It would avoid rerunning MFTECmd, but the user would still have to notice that a result is stale and ask for it. The version check makes the existing per-runner differential run do the same work without being asked, so the scope adds an entry point without adding a capability.
- **Both the version check and the scope.** More concepts and entry points for the same outcome.
- **Treating a missing version as version 1.** Only the runners whose version was raised later would rerun on existing cases, which avoids a one-time rerun of everything. It was rejected because a completion made before versions were recorded cannot show which rules made it. With a mismatch, the next `run` of an existing case reruns every runner once (MFTECmd included), and from then on results carry their version.
- **Rerunning when the external tool's version changes.** Upgrading a tool is the user's choice, and comparing versions would mean querying every tool before the skip decision. Rebuilding results after a tool upgrade stays an explicit `reanalyze`.
- **Using the product version or a code hash.** Any release, or any change anywhere, would rerun every runner. A per-runner version reruns only what changed.

## Consequences

- Raising `rules_version` is a manual step in a change that alters a runner's output. A forgotten bump leaves old results in place, as before this decision. Review has to check it.
- The first `run` of each existing case after this change reruns every runner once.
- A runner whose version was raised reruns on the next differential `run` of any case. The rerun is visible in `operations_log.sqlite` but not as a case warning.

## Revisit When

- Results need to be refreshed for a reason other than a runner's rules, for example a tool upgrade.
- Forgotten bumps turn out to be common enough to need an automatic check.

## References

- ADR-0050: [Warn on Query Sources Whose Last Run Did Not Complete](0050-warn-on-sources-whose-last-run-did-not-complete.md)
- ADR-0059: [Replay the Operations That Resize an Attribute, Anchor the `$MFT` Copy at Its Own LSN, and Recognize a Directory's Index Root by the Key's Parent](0059-replay-attribute-resizes-and-anchor-the-mft-copy-at-its-lsn.md)
