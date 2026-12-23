# ADR-0137: Identify an Event Log Row by Its EVTX File and Rule ID, and Leave `level` Null Without a Rule

- Status: Accepted
- Date: 2026-11-04
- Scope: `docs/design/10-normalized-schema.md` 10.2「event_timeline」, `docs/design/14-quality-and-ops.md` 14.38, `docs/mcp/02-query-contract.md`, `docs/mcp/04-examples.md`, `artifact_processor/runners/schema.py`, `artifact_processor/runners/evtx/`, `artifact_processor/mcp/`

## Context

This is the third stage of the redesign of the early runners' columns (ADR-0133 to ADR-0136). `event_timeline` holds the rows of `HayabusaRunner` (one per detection rule match) and `EvtxDumpRunner` (one per event record).

- **No column names the EVTX file.** Hayabusa writes `EvtxFile` and `RuleID` in the `verbose` profile the runner uses, and evtx_dump is run file by file, but neither file nor rule ID was stored.
- **The unique key could lose rows.** It was `(channel, record_id, rule_title)`. One `evtx_dir` can hold two files of the same channel: `Security.evtx` and an archived `Archive-Security-*.evtx`. Clearing a log restarts record numbers at 1, so an archive from before the clearing and the current log can share record IDs. The key treats them as the same record and counts one as a duplicate. Clearing a log is a common attacker step, so this is the case where losing a row matters most. Two rules can also share a title, and `rule_title` would merge their matches.
- **`level` used a sentinel.** evtx_dump rows, which never go through rule evaluation, stored `unknown`, the same value a Hayabusa row gets when its level is not in the mapping table. Elsewhere the design uses null for "not observed", as `rule_title` already does for the same rows.
- **`process_id` was TEXT** although an EVTX process ID is an integer.

The user chose to add the file and the rule ID and fix the key in the same stage as `level` and `process_id`.

## Decision

1. Add `source_file`, the EVTX file's path relative to the artifact (ADR-0134): `EvtxFile` for Hayabusa, the file read for evtx_dump. A path outside the artifact keeps the tool value and is counted in `W_SOURCE_FILE_OUTSIDE_ARTIFACT`.
2. Add `rule_id` (Hayabusa's `RuleID`; null for evtx_dump).
3. The unique key becomes `(source_file, record_id, rule_id)`. `channel` and `rule_title` stay as attributes.
4. `level` is null on evtx_dump rows. `unknown` remains only for a Hayabusa level that the mapping table does not cover.
5. `process_id` becomes an INTEGER. Decimal values and `0x`-prefixed hexadecimal strings (the `ProcessId` of Security 4624 is written as `0x1f4`) become the same integer; anything else is null.

## Alternatives Considered

- **Keep `channel` in the key and add `source_file` beside it.** The file already determines the channel, so `channel` adds nothing to the identity.
- **Keep `rule_title` in the key.** It is what the reader sees, but it is not unique. `rule_id` is.
- **Keep `unknown` on evtx_dump rows.** It keeps `level` NOT NULL, but `GROUP BY level` then merges "no rule was evaluated" with "a rule reported a level we do not know", which ADR-0017's separation of the two axes was meant to avoid.

## Consequences

- HayabusaRunner and EvtxDumpRunner raise `runner_version`; existing cases rerun them on the next `run`, and the table is rebuilt because its key changes.
- Rows of the same channel from different files no longer collapse, including after a log clearing.
- MCP callers can pass `source_file` to `read_evidence_file`, and `summarize_records` shows evtx_dump rows as a null `level` group.

## Revisit When

- Hayabusa stops writing `EvtxFile` or `RuleID` in its `verbose` profile.

## References

- ADR-0017: Store the EVTX Channel and Level in a Tool-Independent Vocabulary ([0017](0017-evtx-channel-and-level-vocabulary.md))
- ADR-0134: Identify Prefetch, LNK and Jump List Rows by Their Place in the Artifact ([0134](0134-identify-prefetch-lnk-and-jumplist-rows-by-their-place.md))
