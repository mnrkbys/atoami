# ADR-0058: Clean Up Orphan Sources at the Start of Every Run, Keep Them Only on Request with a Reason, and Do It from MCP Too

- Status: Accepted
- Date: 2026-10-14
- Scope: `docs/design/08-runner-contract.md`「Runner構成変更時のクリーンアップ規約」, `docs/design/07-job-scheduler.md`「差分実行」, `docs/design/11-entrypoints.md` 11.1, `docs/mcp/07-tool-catalog.md`「`start_analysis`」

## Context

Chapter 08 already required `run` and `reanalyze` to delete rows of sources that are no longer enabled runners of a capability (`cleanup_orphan_sources=true` by default), and to allow keeping them for audit with `cleanup_orphan_sources=false`. Neither was implemented, and nothing said where `cleanup_orphan_sources` would be set. Retiring NTFS Log Tracker (ADR-0056) exposed the gap: reanalyzing an old case left the retired runner's rows beside the new runner's.

MCP's `start_analysis` starts the same runs, and chapter 07 of the MCP documents states that the server offers no destructive operations.

The user decided on 2026-10-14 to keep the audit option as a CLI option, and to clean up from MCP as well.

## Decision

**Every `run` and `reanalyze`, from the CLI or from MCP's `start_analysis`, deletes orphan sources in its scope before the first task. `--keep-orphan-sources <reason>` (`keep_orphan_sources` in MCP) keeps them for that run and records the reason.**

- A source is an orphan when the capability store holds its rows or a `_meta.json.runners[]` entry for it, and the current `config.yaml` has no enabled runner of that name for the capability. Runners excluded by `run_on` still count as enabled (ADR-0027).
- The cleanup runs before the skip decision, while `write_hosts` still covers the whole case, so the publication order of the write scope is unchanged.
- A failed cleanup fails the run before any task. A run that continued would leave the old rows beside the new ones, and the cleanup would not run again until the next start.

## Alternatives Considered

### A. Always delete, with no way to keep

Rejected by the user. An investigator comparing a replaced runner's output with its successor's needs the old rows to survive a run.

### B. Set the option in `config.yaml`

Rejected. Keeping old rows is a decision about one run of one case, not a property of the installation, and a setting left on would silently stop all cleanup.

### C. Do not clean up from MCP

Rejected by the user. A case analyzed only through MCP would never lose a removed runner's rows. `start_analysis` is already marked `destructiveHint: true` because `mode=force` replaces results, and its description now states that it deletes orphan sources.

## Consequences

- `start_analysis` in either mode can delete data. Its description says so, and the exception to "no destructive operations" is limited to orphan sources.
- A kept orphan stays until a later run without the option.
- `_meta.json` loses the orphan runners' entries, so the skip decision no longer sees them.

## Revisit When

- Investigators need orphan rows kept across runs rather than for one run.

## References

- [ADR-0027](0027-select-runners-by-execution-platform-in-config.md)
- [ADR-0056](0056-retire-ntfs-log-tracker.md)
