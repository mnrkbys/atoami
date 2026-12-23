# ADR-0034: Detect Unparsed Hives from the RECmd Debug Log, and Stop Deduplicating Hives

- Status: Accepted
- Date: 2026-09-26
- Scope: `docs/design/08-runner-contract.md`「RECmdが解析しなかったハイブ」, `docs/design/14-quality-and-ops.md`「warning code定義（RECmd Runner）」, `docs/design/10-normalized-schema.md`「registry_entries」, `docs/design/05-configuration.md`「リポジトリ所有のRECmdバッチ」, `runners/registry/recmd.py`

## Context

RECmd moves on to the next hive when it cannot parse one, and it still exits 0. The runner could not tell a skipped hive from a hive that simply held no matching keys. Both show up as missing rows. The one case already handled is a dirty hive whose transaction logs are absent: a header check before RECmd runs reports it as `W_REGISTRY_DIRTY_HIVE_NO_LOGS` (ADR-0015).

We read RECmd 2026.5.0's source and ran it on Linux against the sample hives and against files built to trigger each path. RECmd writes only to stdout. It has no log file, and stderr was empty in every run. By default it logs at Information level with no level marker on the line. `--debug` adds Debug messages and prefixes every line with `[<timestamp> <level>]`.

| Path | RECmd output | Default | `--debug` |
| --- | --- | --- | --- |
| Hive in use by another process (Windows, not elevated) | `Could not access <hive> because it is in use` (FTL) | yes | yes |
| Exception while processing a hive | `There was an error: <message>` (ERR) | yes | yes |
| File named like a hive but not a hive | `Data in byte array is not a Registry hive (bad signature)` (ERR) | yes | yes |
| Dirty hive with no logs | `Registry hive is dirty and no transaction logs were found ... Aborting!!` (WRN) | yes | yes |
| Duplicate hive under `--dedupe` | `Skipping <hive> as a file with SHA-1 <sha> has already been processed` (DBG) | no | yes |
| Dirty hive whose `.LOG1`/`.LOG2` are empty | nothing; RECmd swallows `No logs were supplied` and ends with 0 rows | no | no |
| Hive whose name matches none of RECmd's 14 name patterns | nothing; RECmd never enumerates it | no | no |

Under `--debug`, RECmd's registry library logs `Hive processing complete!` once for each hive it finishes parsing. It appeared for every sample hive and for none of the skipped ones, including the silent empty-log case.

Two warnings appear even on the clean sample: `Plugin ETW error. Errors: ...` and `Dropping SOFTWARE.LOG1 because the log's header.PrimarySequenceNumber is less than the hive's header.SecondarySequenceNumber`. Neither means a hive was skipped.

The runner passed `--dedupe` from its first version, with no recorded reason. With it, a hive whose SHA-1 matches one already processed is skipped, and only a Debug line records that. Which copy survives depends on the order RECmd enumerates files. RECmd enumerates its name patterns in parallel (`AsParallel`), so that order is not guaranteed across patterns. The same parallel enumeration is why the hive processing order changes between runs.

## Decision

**RECmd runs with `--debug`, and a hive counts as parsed only if its section of the log contains `Hive processing complete!` and no `There was an error: `.** Each batch's stdout is saved as `raw/recmd/<batch stem>.log`. The log is split into sections at `Processing hive <path>`. Only lines of the form `[<timestamp> <level>] <message>` are read, and the timestamp is ignored, because its format follows the culture.

**Every hive the runner itself finds (files with the `regf` signature) that no batch log mentions is also unparsed.** This catches hives whose names RECmd does not look for.

**Each unparsed hive becomes one `W_RECMD_HIVE_SKIPPED`, with a `reason` taken from the section's messages:** `in_use`, `not_a_hive`, `dirty_no_logs`, `missing`, `error`, `not_parsed` (no recognized message) or `not_found` (never enumerated). A directory RECmd could not list becomes `reason=inaccessible`. `dirty_no_logs` is recorded only for hives the pre-check did not already report, so the same fact is never recorded twice. Hives are matched by path and warnings are ordered by path, so nothing depends on RECmd's processing order.

**`--dedupe` is dropped.** Every copy of a hive is parsed and yields rows under its own `hive_path`.

**`W_RECMD_BATCH_NO_RESULTS` and `E_TOOL_OUTPUT_MISSING` point to the saved log instead of quoting stdout,** and `E_TOOL_OUTPUT_MISSING` lists the unparsed hives. A failed task keeps no warnings.

## Alternatives Considered

### A. Match known messages in the default output

Rejected. It needs no change to how RECmd is launched. But it cannot see the duplicate skip, the empty-log case or unenumerated hives, and those would stay silent. It would also only recognize paths someone has already listed, while the completion check reports any hive that does not finish, including through paths not yet known.

### B. Warn on every WRN, ERR and FTL line

Rejected. The clean sample produces two such lines (a plugin error and a dropped stale log), so every normal run would warn. And the empty-log case writes no such line at all.

### C. Compare the hives in the output rows with the hives in the input

Rejected. A hive that parses cleanly can match no key in a batch (for example, a hive type the batch does not cover), so a hive without rows is not necessarily a skipped hive.

### D. Keep `--dedupe` and warn with `reason=duplicate`

Rejected. The evidence itself would still be loaded once. But the `hive_path` it is attributed to would depend on RECmd's enumeration order, and the second location would have no rows at all. Reporting that location in a warning does not make it queryable. Without `--dedupe`, every location a hive was found at is in the store, and the result does not depend on processing order.

### E. Keep `--dedupe` without a warning

Rejected for the same reason, and because the skipped copy would be invisible.

### F. A separate warning code per reason

Rejected. Every reason has the same consequence, which is that the hive has no rows. The analyst's next step is also the same: look at that hive. One code with a `reason` field matches `W_AMCACHE_ROW_DROPPED`.

## Consequences

### Positive

- A hive RECmd did not parse is reported whatever the cause, including causes that print nothing and ones not yet known.
- The saved log lets anyone check a warning against what RECmd actually printed.
- Every copy of a hive keeps its own `hive_path`, and the rows no longer depend on RECmd's processing order.

### Negative

- The check depends on Debug-level text from RECmd and its registry library: `Processing hive`, `Hive processing complete!` and the level marker. If an update changes them, every hive is reported as unparsed. This is loud rather than silent, but every run would warn until the parser is updated.
- `--debug` makes stdout about 14 times larger. On the sample it grew from 53 KB to 767 KB (4,932 lines), and running time did not change measurably.
- Without `--dedupe`, identical hives are parsed and stored once per copy. On the sample, which has no duplicates, the rows are unchanged (10,990), and runs took 14.0 and 16.6 seconds without `--dedupe` against 18.2 and 24.1 seconds with it, because RECmd no longer hashes each hive. With the two largest hives (SOFTWARE and SYSTEM) present twice, the rows grew from 10,990 to 19,830, and the time stayed about the same (23.5 and 24.3 seconds without, 23.1 and 24.7 with).
- A directory the runner itself cannot read is still missed, both by RECmd and by the runner's own enumeration.

## Revisit When

- RECmd or its registry library changes the messages this relies on (`Processing hive`, `Hive processing complete!`, the `[<timestamp> <level>]` prefix, or the messages that decide `reason`). Check them whenever `setup-tools` installs a new RECmd version.
- RECmd gains a machine-readable per-hive status, such as an exit code or a summary file. That would replace reading its log.
- Duplicate hives turn out to be common enough in real inputs that the extra rows and time matter.
- The non-deterministic `plugin_detail_index` caused by RECmd's parallel enumeration is addressed. That work must not rely on processing order either.

## References

- ADR-0015 (Detect an Unparsable Hive from Its Header)
- `docs/design/08-runner-contract.md`「RECmdが解析しなかったハイブ」
- `docs/design/14-quality-and-ops.md`「warning code定義（RECmd Runner）」「warning code定義（レジストリ系Runner）」
- RECmd source, https://github.com/EricZimmerman/RECmd/blob/master/RECmd/Program.cs (read 2026-09-26; latest commit 2026-05-04): `FindFiles`, `DoWork`
