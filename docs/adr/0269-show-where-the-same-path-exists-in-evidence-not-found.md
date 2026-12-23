# ADR-0269: Show Where the Same Path Exists in `E_EVIDENCE_NOT_FOUND`

- Status: Accepted
- Date: 2026-12-18
- Scope: `docs/mcp/06-evidence-access.md`「エラーコード」, `docs/mcp/03-error-model.md`, `artifact_processor/mcp/evidence_target.py`

## Context

`E_EVIDENCE_NOT_FOUND` for a path that is not in the asked artifact carried only `artifact_id`. In IR04 (`ir04-sol-auth1`, 2026-12-18) a model asked `derived_files-003` of WS-01 for `pid.3316.vad.0x7ffd5e960000-0x7ffd5e971fff.dmp`. That artifact held the dump of the same region of PID 2188; PID 3316's dump was in `derived_files-021` of the same host. The two dumps share the address range, so the model paired one PID's artifact id with the other PID's file name. The answer said only "no such file or directory in the artifact; call list_evidence_files", so the model listed again to find the pair. The same mix-up happened in an earlier run (`ir04-sol-main2`).

The mix-up is a property of how derived artifacts are named: each dump is its own `derived_files-NNN`, numbered per host, and the file name carries the PID and the address range. Both are exact, so a caller that knows the file name can be told where that exact name is.

## Decision

1. **`details` of a missing path carries `path`** (the relative path asked for, `/`-separated) beside `artifact_id`.
2. **`details.found_in` lists the other artifacts of the same host that hold the same relative path**, in registration order, and is left out when there is none. It is the artifact ids only.
3. **Exact match only.** A path is held by an artifact when `root/<path>` exists after links are followed and ends inside that root (a file or a directory), and when every component is the name of an entry of the directory before it, compared as written. The second condition keeps the rule the same on a file system that ignores case, where the stat of `D/X` succeeds for `d/x`. No spelling is changed and no similar name is searched: a guess would read as a finding.
4. **Same host only.** An artifact id is numbered per host, so an id from another host could be taken for one on this host. The host the caller named is the scope of the question.
5. **Show, never substitute.** The answer stays `E_EVIDENCE_NOT_FOUND`; the artifact in `found_in` is read only when the caller asks for it. Reading it on the caller's behalf would answer a different question from the one asked, and in an audit log the access would not say which artifact the caller meant.
6. **Only on the error path, and never at the cost of the error.** Nothing is looked up when the call succeeds. The manifest is read again as raw YAML, so it is checked the way `registration_unchanged` checks it: if it cannot be read, or the case was made again under the name since the target was opened (`creation_operation_id`), nothing is shown; a container of the wrong type or a row without a valid `artifact_id` is skipped; an artifact that cannot be examined holds nothing. The error stays the original one in every case.
7. **Only for a path that was asked for and is not there** (`resolve_inside`). The `E_EVIDENCE_NOT_FOUND` of a registered artifact whose files are not at their recorded location, and of a registry directory with no hive, name no path to look for and keep their `details`.

## Alternatives Considered

### A. Read the file from the other artifact and answer with it

Rejected (decision 5). The caller asked for one artifact's file; the integrity check, the access log and the hash the answer reports are all those of the artifact named.

### B. Suggest close names (a path that differs in case, in separators or by a PID)

Rejected (decision 3). A near name is a different file. In this very case the near name was the other PID's dump of the same range: suggesting it would have been the mistake.

### C. Search every host of the case

Rejected (decision 4). `derived_files-003` exists on every host that has dumps; ids from other hosts would be ambiguous in the answer and would send a caller to the wrong place.

### D. Describe each derived artifact (PID, region) in the answer of the job that made it

Not done. It would help a caller choose the artifact before reading, but it changes the result of the dump jobs and needs a place for the description on every derived artifact. This decision fixes the error after the fact with data already in the manifest.

## Consequences

- A caller that mixed up artifacts of one host is told which one holds the path and corrects the call without listing.
- An error costs one `stat` per other artifact of the host. Hosts with hundreds of derived artifacts pay that on a miss only.
- `details` of this error grows by two keys; no key is removed.

## Revisit When

A case needs the answer across hosts (an artifact id that is unique in the case), or a caller needs the match to be tolerant of case or separators.

## References

- `docs/mcp/06-evidence-access.md`「アドレッシング規約」「対象範囲とパス閉包」
- `docs/mcp/03-error-model.md`
- `docs/adr/0115-answer-unreadable-evidence-over-mcp.md`
- `docs/adr/0168-carve-a-byte-range-into-a-derived-artifact-and-rename-memory-dump.md`
