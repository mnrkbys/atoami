# ADR-0037: Require Hayabusa 4 and Its `dfir-timeline` Command

- Status: Accepted
- Date: 2026-09-28
- Scope: `docs/design/08-runner-contract.md`「Hayabusaの起動（HayabusaRunner）」, `docs/design/10-normalized-schema.md`「event_timeline」, `docs/design/11-entrypoints.md` 11.1, `runners/evtx/hayabusa.py`

## Context

`HayabusaRunner` ran `hayabusa json-timeline -d <evtx_dir> -o <file> -O -L -p verbose -w -b`. `setup-tools` always installs the latest Hayabusa release (chapter 11). Hayabusa 4.0.0 (2026-08-03) merged `csv-timeline` and `json-timeline` into a single `dfir-timeline` command. It removed `-L, --JSONL-output` in favour of `-t, --output-type jsonl`, and moved the `-t` short flag from `--threads` to `--output-type` (hayabusa#1906). A fresh `setup-tools install` now places 4.1.0, and every Hayabusa task on it fails with `unrecognized subcommand 'json-timeline'`. The user's Windows host still had 3.9.0, so the failure had not shown up there.

Both versions were run over the same case's `evtx_dir`: 3.9.0 with the existing arguments, and 4.1.0 with `dfir-timeline -t jsonl` and the remaining arguments unchanged. `-d`, `-o`, `-O`, `-p verbose`, `-w`, `-b` and `-r` exist in both. The two versions produced the same result in these respects:

- Both wrote 2,815 detections with the same twelve fields in the same order.
- `Timestamp`, `Level`, `Channel`, `RecordID`, `RuleTitle` and `RuleID` were identical.
- `update-rules` fetched the same rule files into both, and both loaded the same rule counts.

The only differences were inside string values, in 834 rows. 3.9.0 wrote CR, LF and TAB as visible text (a backslash followed by `r`, `n` or `t`). 4.x writes them as JSON escapes, so they decode to real control characters (hayabusa#1849). 4.x also trims leading and trailing newlines from `Details` values. Passed through the unchanged `HayabusaRunner` conversion, the normalized rows differed only in `details`, and the unique key collided no more often than before.

## Decision

**`HayabusaRunner` runs `hayabusa dfir-timeline -d <evtx_dir> -o <file> -t jsonl -O -p verbose -w -b` and requires Hayabusa 4.0 or later.** The conversion from the tool's JSONL to `event_timeline` rows is unchanged.

- Hayabusa 3.x rejects the command with `unrecognized subcommand 'dfir-timeline'` on stderr. That stays `E_TOOL_EXEC_FAILED`. When the text is present, the message adds that Hayabusa 4.0 or later is required and that `artifact-processor setup-tools update --tool hayabusa` installs it. No new error code is added.
- `details` stores the values as 4.x writes them. Chapter 10 records the change, and the fact that re-analysing a case analysed with 3.x changes `details` for the same records.
- `setup-tools` keeps installing the latest release.

## Alternatives Considered

### B. Pin `setup-tools` to Hayabusa 3.x

Rejected. It needs a version pin in `setup-tools.yaml` and an exception to chapter 11's rule that `setup-tools` fetches the latest release. The last 3.x release is 3.10.0 (2026-07-04), and 3.x receives no further fixes. `update-rules` fetches the shared `hayabusa-rules` repository for every Hayabusa version. Today 3.9.0 still loads it cleanly. Once rules begin to use features only 4.x understands, a pinned 3.x would silently stop evaluating them. The visible `\r\n` text in `details` would also stay.

### C. Detect the Hayabusa version and run the matching command

Rejected. It needs version detection (the first line of `hayabusa help`, or the install path), two command lines and two sets of tests. The same evidence would then produce different `details` depending on which version a host happens to have. It is the kind of compatibility layer the project avoids when nothing requires it, and since 3.x is no longer maintained, the 3.x branch would only lose value over time.

## Consequences

- `setup-tools install` and `update` once again install a Hayabusa that the runner can use.
- A host that recorded Hayabusa 3.x in `tools.hayabusa` fails its Hayabusa tasks until `setup-tools update --tool hayabusa` is run. The error names the fix.
- Re-analysing a case analysed with 3.x replaces its Hayabusa rows. `details` then holds real line breaks instead of the visible escape text, and leading and trailing newlines are gone from `Details` values. The unique-key columns do not change.
- ADR-0017 is unaffected. `-b` keeps the same meaning in 4.x. Its measurements were taken with 3.9.0 and remain the record of that decision.

## Revisit When

- A later Hayabusa release changes `dfir-timeline`'s options, its JSONL fields, or the format of the values the runner reads.

## References

- [Hayabusa CHANGELOG, 4.0.0](https://github.com/Yamato-Security/hayabusa/blob/main/CHANGELOG.md) (hayabusa#1906, #1909, #1849)
- [ADR-0017: Store the EVTX Channel and Level in a Tool-Independent Vocabulary](0017-evtx-channel-and-level-vocabulary.md)
- `docs/design/08-runner-contract.md`「Hayabusaの起動（HayabusaRunner）」
