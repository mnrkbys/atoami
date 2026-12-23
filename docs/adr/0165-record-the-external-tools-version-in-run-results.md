# ADR-0165: Record the External Tool's Version in Run Results, Once per Runner per Run

- Status: Accepted
- Date: 2026-11-14
- Scope: `docs/design/03-data-model.md` 3.4, `docs/design/08-runner-contract.md`「外部ツールの版」, `docs/design/09-result-store.md`「\_meta.jsonスキーマ」, `docs/design/14-quality-and-ops.md` 14.51

## Context

`TaskResult.tool_version` has been in the data model since the first version, and the `_meta.json` example shows `runners[].tool_version`. No runner sets either. A whole-project review (finding A-04 of the 2026-11-13 audit; the formal audit CA-003 read it as an improvement, because 3.4 allows `None`) found that a normal `run` leaves no record of which version of Hayabusa, RECmd or Volatility produced the stored rows. The ad-hoc query and the ad-hoc jobs do record it (`docs/mcp/06-evidence-access.md`).

The user decided to record it rather than remove the field.

Getting a version means starting the tool. `VolatilityRunner` has dozens of tasks for one memory image (one per plugin Capability), and starting Volatility takes on the order of a second.

## Decision

1. **A runner that starts an external tool declares how to get its version.** A runner without an external tool declares nothing.
2. **The scheduler gets the version once per runner class per run**, for the runner classes that have at least one task to execute, and passes the same value to all of that runner's tasks.
3. **The value is recorded in `TaskResult.tool_version` and in `_meta.json` `runners[].tool_version`.** It means the version that produced the stored rows. A task skipped by the differential run keeps the value in `_meta.json`.
4. **The version does not take part in the skip decision.**
5. **A version that cannot be read is `None`, and the task still runs.** The attempt is stopped after 30 seconds.

## Alternatives Considered

- **Remove the field and the sentence in 3.4.** The simplest. Rejected: the user chose to record it, so that stored rows can be tied to the tool version that produced them.
- **Get the version in each task.** No value has to be passed from the scheduler. Rejected: it adds a tool start to every task, dozens of them for the Volatility tasks of one memory image.
- **Read the version from the `setup-tools` lock file or from the installation path.** No tool start at all. Rejected: `config/tools.yaml` may point at a tool that `setup-tools` did not install, and the path is then no evidence of the version.
- **Rerun a completed runner when the tool's version changes.** Rejected: a version string does not say whether the same input now yields different rows. A change of the runner's output is expressed by `runner_version` (ADR-0131), and a stale external rule set is reported by a warning rather than a rerun (ADR-0130).
- **Fail the task, or warn, when the version cannot be read.** Rejected: not knowing the version does not make the rows wrong. A tool that cannot start will fail its task on its own.

## Consequences

- `status.json` and `_meta.json` say which tool version produced each runner's rows.
- Each run starts every external tool once more than before.
- Existing cases get the value when a runner next executes. Completed runners keep `null` until then.
- A tool upgraded between runs leaves completed runners with the older version on record, which is the version that produced their rows.

## Revisit When

- A tool release changes its output for the same input often enough that reruns by version are wanted.

## References

- [ADR-0130](0130-warn-on-stale-rules-digest-and-scope-reanalyze-by-capability.md)
- [ADR-0131](0131-rename-rules-version-to-runner-version.md)
- `docs/design/08-runner-contract.md`, `docs/design/09-result-store.md`
