# ADR-0015: Detect an Unparsable Hive from Its Header, Not the Tool's Output

- Status: Accepted
- Date: 2026-08-27
- Scope: `docs/design/14-quality-and-ops.md`「warning code定義（レジストリ系Runner）」, `artifact_processor/runners/registry/hive_state.py`

## Context

RECmd and AmcacheParser replay `<hive>.LOG1` / `.LOG2` from the hive's own directory before parsing a dirty hive. When the logs are not there, both abort that hive:

```text
Registry hive is dirty and no transaction logs were found in the same directory!
LOGs should have same base name as the hive. Aborting!!
```

Both then exit 0 and write no output. Nothing in the pipeline could tell that apart from a hive that genuinely held nothing: `amcache_entries` completed with zero records, and `registry_entries` either lost the affected hives silently or failed as `E_TOOL_OUTPUT_MISSING`, naming the tool rather than the missing logs.

This is not a corner case. Of the seven hives extracted from the sample disk image, five were dirty with no logs beside them — `SYSTEM`, `SOFTWARE`, `SECURITY`, and two per-user hives — and `Amcache.hve` was dirty as well. Any image taken from a running host lands here.

Two signals can distinguish the case: the hive's own header, or the text the tool prints.

## Decision

Read the header. A hive begins with `regf` followed by a primary and a secondary sequence number; they disagree exactly when changes are pending in the transaction logs. The runner checks each hive it is about to submit, together with the presence of `<hive>.LOG1` / `.LOG2` beside it, and decides before the tool starts.

A hive in that state records `W_REGISTRY_DIRTY_HIVE_NO_LOGS`. When every hive in the input is in that state, the task fails with `E_INPUT_DIRTY_HIVE_NO_LOGS` (`INPUT`, not retryable) instead of completing empty — the same split `W_RECMD_BATCH_NO_RESULTS` and `W_MEMORY_PLUGIN_FAILED` already draw between a partial loss and a total one.

The check lives in `runners/registry/hive_state.py`, outside both runners, because they hit one condition and the answer must not depend on which tool is being read.

## Alternatives Considered

### A. Match "Aborting!!" in the tool's stdout

Rejected. The failure mode of this detector is the failure mode it was written to remove: when the message changes — a new tool version, a reworded line — matching stops silently and the pipeline goes back to reporting zero records with no explanation. Nothing in a test suite that stubs the tool would notice.

It is also weaker on the facts. RECmd prints the line once per affected hive without naming it, so a `registry_dir` warning could not say which hive was lost. The message only appears when a hive is *aborted*, so the healthy case — dirty, logs present, replayed — is indistinguishable from a clean hive, and the tool must be started before anything is known, including in the case where it can produce nothing at all.

### B. Check the header, but only warn, never fail

Rejected. An input whose every hive is unusable yields an empty capability, and 3.1.4節 already settled what that costs: zero records that cannot be distinguished from "the evidence was not there" is the outcome worth failing over. A warning attached to a `completed` task is read as an aside, not as "this task produced nothing".

### C. Let the tools proceed with `--nl` and report what came back

Rejected. `--nl` makes the tool parse the hive without its logs, which yields the last flushed state — plausible-looking records that silently omit everything written since. Preferring incomplete data over an explicit gap is the opposite of what the rest of the pipeline does with unresolved values (10.6節's `unresolved` markers).

### D. Replay the logs in the runner and hand the tool a clean hive

Rejected for the reason recorded in ADR-0013: the bytes the pipeline analyses would no longer be the bytes in evidence, and a transaction-log implementation is exactly what these tools already carry.

## Consequences

### Positive

- A hive that could not be read is named, per hive and by its path inside the artifact, so per-user hives stay distinguishable.
- The detection is independent of tool version and wording, and needs no tool run: an input that can produce nothing fails before the process starts.
- The same helper serves RECmd, AmcacheParser, and any later tool with the same replay behavior.

### Negative

- The project now knows something about the hive file format. It is twelve bytes and has not changed since NT 4, but it is duplicated knowledge nonetheless.
- Aborts for reasons other than missing logs — a truncated hive, a permission error — are still invisible; only this one cause is modeled.
- A hive whose logs exist but are themselves unusable still reaches the tool and still produces nothing, because only the presence of the logs is checked, not their contents.

## Revisit When

The tools gain a machine-readable report of what they skipped, or a second abort cause appears often enough to need modeling — either would make reading the tool's own account of the run worth more than inspecting the input.

## References

- `docs/design/14-quality-and-ops.md`「warning code定義（レジストリ系Runner）」
- `docs/design/15-disk-image-extraction.md`「レジストリのトランザクションログ」
- `docs/design/03-data-model.md` 3.1.4節, 3.1.5節
- `docs/adr/0013-registry-transaction-logs-in-extract.md`
