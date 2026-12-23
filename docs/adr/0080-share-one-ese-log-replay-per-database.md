# ADR-0080: Share One ESE Log Replay per Database Across Capabilities and Runs

- Status: Accepted
- Date: 2026-10-20
- Scope: `docs/design/08-runner-contract.md`「ESEのトランザクションログの適用（SRUM・UAL）」, `docs/design/09-result-store.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.18, `artifact_processor/runners/ese.py`

## Context

ADR-0074 applies the transaction logs of a dirty ESE database to a copy. A run handles one capability (7章), so each capability made its own copy under its directory and removed it at the end of the run. SRUM has 12 capabilities on one `SRUDB.dat` (about 110 MB on a Windows 11 sample), and UAL has 6. Every one of them copied the database and replayed the same logs to the same result. The user asked for this to be improved (12章「ESEのログの適用をCapabilityごとに繰り返すこと」).

The case's `run.lock` (7章) admits one run at a time, so the only concurrency is between the tasks of one Scheduler, which run in separate processes. The Volatility warm-up (`_volatility/`, ADR-0066) already shares per-artifact work between such tasks, with a marker and an `O_EXCL` lock file. An `O_EXCL` lock file stays behind when its holder is killed.

## Decision

1. The result of replaying one database is kept under `<host>/<artifact_id>/_ese/<key>/`. The key is the first 16 hex digits of the SHA-256 of the database's path within the artifact.
2. The directory holds the replayed copy (only when the replay finished) and `replay.json`. `replay.json` records:
   - the outcome: the copy's name, or the reason the database is read as it is;
   - the unused logs;
   - the identity of the input: the database's relative path, size and mtime, the same for every `*.log` in its directory, and a replay version.
   A database the replay declines is shared too, as its reason.
3. A task that finds a `replay.json` matching its input uses it. Otherwise it takes the lock, checks again, removes the old copy and record, replays, and writes `replay.json` last. The replay version goes up when a change to the replay changes the rows or the decision for the same input.
4. Tasks are serialized per database by an OS file lock on `replay.lock`: `flock` on Linux and macOS, `msvcrt.locking` on Windows. The OS releases it when the process ends.
5. The copy is kept after the run and reused by later runs. Replacing or deleting the artifact removes it with `<artifact_id>/`.
6. Rows and warnings do not change, so the runners' `rules_version` stays.

## Alternatives Considered

- **Replay once at the start of each run in the Scheduler, as host values are built (ADR-0075).** Rejected:
  - the Scheduler would have to know about ESE;
  - the replay would run even when the differential run skips every SRUM and UAL task.
- **Remove the copy at the end of each run.** Rejected: only the Scheduler knows when a run ends, so it would need a clean-up step. Keeping the copy costs disk equal to the database, and lets a later `reanalyze` reuse it.
- **An `O_EXCL` lock file, as `_volatility/warmup.lock`.** Rejected: a killed task leaves the file behind, and every later task waits for it until it times out. Telling a live holder from a dead one needs PID checks, which 7章 avoids for `run.lock`.
- **Publish by atomic rename without a lock.** Rejected: the 12 SRUM tasks start together, so all of them would replay on the first run, which is the case this is for.
- **Let one run handle several capabilities.** Rejected: it changes the task unit of 7章 for every runner, to fix a cost of two.

## Consequences

- A dirty `SRUDB.dat` is copied and replayed once per change of its input instead of 12 times per run.
- Each dirty database keeps a copy of its own size under `_ese/` until the artifact is replaced or deleted.
- A replay that is killed partway leaves no `replay.json`, so the next task replays again.
- `_volatility/warmup.lock` still has the stale-lock problem. It is left for separate work.

## Revisit When

- The disk used by kept copies becomes a problem.
- Another runner needs per-artifact shared work, and a common lock helper would serve both.

## References

- [ADR-0074](0074-replay-ese-transaction-logs-in-house-onto-a-copy.md)
- [ADR-0066](0066-drive-volatility-plugins-through-one-catalog-driven-runner.md)
- [ADR-0075](0075-build-host-values-from-the-software-hive-before-each-run.md)
- 7章「ケース実行ロック」, 8章「ESEのトランザクションログの適用（SRUM・UAL）」, 9章「`_ese/`（ESEのログの適用の共有）」
- 14.18 ESE-007〜ESE-010
