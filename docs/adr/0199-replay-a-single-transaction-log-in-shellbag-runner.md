# ADR-0199: Replay a Single `.LOG1` or `.LOG2` in `ShellBagRunner` When yarp's Automatic Recovery Refuses It

- Status: Accepted
- Date: 2026-11-24
- Scope: `docs/design/10-normalized-schema.md`「shellbag_access」, `docs/design/14-quality-and-ops.md`, `artifact_processor/runners/registry/shellbags.py`

## Context

`ShellBagRunner` (ADR-0067) opens each hive with yarp and replays its transaction logs with `recover_auto(LOG, LOG1, LOG2)`, passing `None` for a log that is not there. Chapter 10 says yarp decides which logs to apply and in what order.

yarp's `recover_auto` refuses a dirty hive that has only one of `.LOG1` and `.LOG2`: it raises `AutoRecoveryException` (`No valid recovery scheme possible`) before it looks at the log. The runner catches it, reads the hive as it is and records `W_SHELLBAG_LOG_RECOVERY_FAILED`. The log was usable. In the review of ADR-0197, a dirty synthetic hive with only a valid `.LOG1` was replayed by RECmd 2026.11.0, which returned a key held only in the log, and by yarp's `recover_new` given the same log alone. So the runner loses the latest ShellBags of such a hive, and its warning reads as if the log were damaged. It happens when a collection keeps only one log or one was removed. A log present but empty is not this case, since `recover_auto` is then given both and picks the usable one. Every hive of IR03 has both logs.

ADR-0197 met the same refusal for `query_registry_adhoc` and replays a single log there with `recover_new` (or `recover_old` for a log not in the new format).

## Decision

1. **`ShellBagRunner` keeps calling `recover_auto(LOG, LOG1, LOG2)` as now, and adds a second step only for the case it refuses.** Every combination `recover_auto` handles today stays as it is: yarp's own dirty test (which also counts a hive with a bad header checksum as dirty), the dual-logging pair, and `.LOG` beside unreadable numbered logs, which `recover_auto` falls back to.

2. **When exactly one of `.LOG1` and `.LOG2` is present and the hive is dirty by yarp's test** (`baseblock.is_file_dirty`), that log is replayed alone: with `recover_new`, or with `recover_old` when it is not in the new format. If that fails and a `.LOG` is present, the hive is opened again from its original bytes and the `.LOG` is replayed alone with `recover_auto(LOG, None, None)`. A replay that fails halfway can leave the yarp instance changed (in the review, a numbered log whose page carried a broken hive-bin signature raised `HiveBinException` after writing, leaving `last_sequence_number=2` and `log_apply_count=1`, and a valid `.LOG` of the same sequence then failed on that instance with `This log file cannot be applied`, but recovered its key from a fresh one). The hive read as it is after every replay failed is also opened afresh, as the runner does now. A clean hive is read as it is, as now.

3. **The warnings keep their meaning.** A hive whose logs cannot be replayed by any of these is still read as it is with `W_SHELLBAG_LOG_RECOVERY_FAILED`. A dirty hive without logs is still `W_REGISTRY_DIRTY_HIVE_NO_LOGS`.

4. **`ShellBagRunner.runner_version` goes from 7 to 8**, so that existing cases are analysed again (ADR-0060). A hive with a single numbered log can gain rows.

## Alternatives Considered

- **Use the function ADR-0197 wrote for `query_registry_adhoc` in the runner too.** It answers a narrower question: it decides dirtiness by the two sequence numbers only (`hive_state.is_dirty`, the check RECmd's input is judged by), and it never passes `.LOG`, since RECmd is given none (ADR-0043). In the review, a dirty synthetic hive whose sequence numbers matched but whose checksum was bad, given two valid logs, was recovered by the runner's current `recover_auto` and not by that rule; and a valid `.LOG` beside two damaged numbered logs was replayed by `recover_auto` and would be lost by a rule that takes `.LOG` only when no numbered log exists. Making one function serve both would need both behaviours as options.
- **Pass the single numbered log to `recover_auto` as `.LOG`.** `recover_auto` would then try the single-logging scheme, but it would read a dual-logging file as if it were the other scheme's file, relying on a path yarp does not document for it.
- **Leave `runner_version` alone.** Existing cases would keep the rows that miss the log until someone reruns them by hand.

## Consequences

- A dirty hive with one usable numbered log gives the same ShellBags as RECmd would read from it, and every input `recover_auto` recovers today is recovered as before.
- Cases analysed before are rerun for `shellbag_access` once.
- `ShellBagRunner` and `query_registry_adhoc` keep separate rules for opening a hive, each matching the tool it is compared with (yarp's own recovery for the runner, RECmd's input for the MCP tool).

## Revisit When

- yarp's `recover_auto` accepts a single `.LOG1` or `.LOG2`.

## References

- ADR-0043: [A Single Registry Hive Is Its Whole Input](0043-a-single-registry-hive-is-its-whole-input.md)
- ADR-0060: [Rerun a Runner Whose Rules Version Changed](0060-rerun-a-runner-whose-rules-version-changed.md)
- ADR-0067: [Parse ShellBags In-House with yarp and libfwsi](0067-parse-shellbags-in-house-with-yarp-and-libfwsi.md)
- ADR-0197: [Filter `query_registry_adhoc` by a Key's Last-Write Time, and List the Keys Written in a Range with yarp](0197-filter-registry-queries-by-key-write-time-and-list-written-keys.md)
