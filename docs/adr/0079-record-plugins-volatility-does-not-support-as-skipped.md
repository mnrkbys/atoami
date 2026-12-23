# ADR-0079: Record Plugins Volatility Does Not Support as Skipped

- Status: Accepted
- Date: 2026-10-20
- Scope: `VolatilityRunner`, task status, differential runs, MCP query warnings

## Context

On a Windows 7 SP1 x86 image (14章 PGF-021), seven memory capabilities ended in Volatility exceptions that no retry can change:

- `windows.deskscan`, `windows.desktops`, `windows.windows` and `windows.windowstations` raise `NotImplementedError("This plugin only supports x64 versions of Windows")`.
- `windows.cmdscan` and `windows.consoles` raise `NotImplementedError("This version of Windows is not supported: 6.1 ...")`.
- `windows.registry.scheduled_tasks` fails requirement validation (`Unable to validate the plugin requirements: ['plugins.ScheduledTasks.kernel.layer_name', ...]`) because Volatility 2.28.2 declares its architectures as `"Intel33", "Intel64"`. The typo is fixed upstream on `develop` (volatility3 PR #2016, merged 2026-08-19) but not in 2.28.2.

The runner recorded each as a retryable `E_TOOL_EXEC_FAILED`. The case status became `failed`, and `status` advised a `reanalyze` that cannot help. Only the resolver produced `skipped` (before running), so there was no way for a runner to say "this input is outside what the tool handles".

In the plugins of the catalog, Volatility uses `NotImplementedError` only for versions or architectures it does not handle. The CLI does not catch it, so the run ends with a traceback whose last line names the exception type.

## Decision

1. A plugin is unsupported when it ends with either:
   - a traceback whose last exception is `NotImplementedError`, or
   - a requirement-validation failure whose unsatisfied requirements are all under `kernel`, on an image whose phase-A `windows.info.Info` succeeded.
   Missing symbols or a damaged image also fail `windows.info.Info`, so the second rule only catches a plugin whose architecture requirement does not match. Both rules look at the exception type and the requirement names, not at message wording.
2. When every plugin of a capability is unsupported, the task ends `skipped` with `error_code=E_TOOL_PLUGIN_UNSUPPORTED`, no rows, no `retryable`, and the measured run window. This adds the transition `RUNNING` → `SKIPPED`. `_meta.json.runners[].status` takes `skipped`, and `task_run_finish` records `rejected`.
3. When only some plugins are unsupported, the task completes with the others and records `W_MEMORY_PLUGIN_UNSUPPORTED`. Unsupported plugins do not count as failures. If all the remaining plugins fail, the task fails as before.
4. The differential run does not skip a `skipped` runner. It is judged again on every `run`, so a Volatility upgrade that adds support takes effect without a `reanalyze`.
5. MCP queries warn on a `skipped` source with `W_QUERY_SOURCE_NOT_COMPLETED`, like the other unfinished states, because its zero rows do not mean "nothing found". The tool descriptions tell the caller to rerun only failed or canceled sources: a `skipped` source gives the same result until Volatility is upgraded, and the next `run` picks up an upgrade by itself (point 4).

## Alternatives Considered

- **Declare supported architectures and versions in the catalog and drop plugins before running.** Rejected: it copies version checks that live inside Volatility's code, and the copy drifts with every upgrade.
- **Complete with zero rows and a warning.** Rejected: an empty result is read as "nothing found", the silent zero the memory runner already refuses (8章).
- **Keep `failed`, with `retryable=false` and a dedicated code.** Rejected: the case status stays `failed`, so real failures remain hard to see.
- **Add a new task status for "not applicable".** Rejected: `skipped` already means "outside what was run" in the case aggregation, and a new status would touch every reader of `status_counts`.
- **Match the exception messages.** Rejected: the messages differ between plugins and change between releases, while the exception type is the convention.
- **Carry the result of a `skipped` run over to later runs.** Rejected: it would need its own invalidation when Volatility changes. Re-running costs a few seconds per plugin.

## Consequences

- A case on Windows 7 x86 finishes `completed`, with the seven capabilities `skipped` and their reasons in `status`.
- A `skipped` capability costs one Volatility start-up on each `run`.
- `NotImplementedError` raised by a Volatility defect outside version handling would also be recorded as unsupported. It stays visible as `skipped` with the exception text.
- After an upgrade to a Volatility release that includes PR #2016, `windows.registry.scheduled_tasks` runs on 32-bit images without further change.

## Revisit When

- A catalog plugin raises `NotImplementedError` for something other than an unsupported version or architecture.
- Volatility gives a machine-readable signal for unsupported inputs.

## References

- [ADR-0066](0066-drive-volatility-plugins-through-one-catalog-driven-runner.md)
- [ADR-0050](0050-warn-on-sources-whose-last-run-did-not-complete.md)
- [ADR-0078](0078-read-the-windows-7-paging-file-table-from-mmpagingfile.md)
- 3.4節「TaskStatus / TaskResult」、7章「差分実行」、8章「対応していないプラグイン」、9章「\_meta.jsonスキーマ」
- `docs/mcp/02-query-contract.md`「最後の実行が完了していないソース」
- 14章 VOL-013・VOL-014・PGF-021
- volatility3 PR #2016: https://github.com/volatilityfoundation/volatility3/pull/2016
