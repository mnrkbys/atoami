# ADR-0064: Parse `$J` In-House and Name Every USN Reason and File Attribute Bit

- Status: Accepted
- Date: 2026-10-15
- Scope: `docs/design/10-normalized-schema.md`「usn_journal」「UsnJrnl Rewindによるパス復元」「$LogFileに残るUSNレコード」, `docs/design/02-architecture.md`, `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/disk/`

## Context

`usn_journal` came from MFTECmd's `$J` JSON (`MFTECmdUsnRunner`). MFTECmd joins the names of the reason and attribute bits it knows with `|`, but writes the whole value as a bare number when any bit has no name in its table. On the Windows 10 sample (`ntfs_metadata_dir`), 1,115 records carry `USN_REASON_DESIRED_STORAGE_CLASS_CHANGE` (0x1000000), which MFTECmd has no name for. Those records also hold `FileCreate`, `DataExtend` and others, but `update_reasons` was a number for all of them, so `contains` could not find them and `action` was null. Chapter 12 had also counted the 672 records with `USN_REASON_TRANSACTED_CHANGE` (0x400000) on the Windows 7 sample, but MFTECmd 2026.5.0 names that bit. Chapter 12 kept this as an open issue, and the user chose to solve it by reading `$J` in-house.

Most of the work already existed. `usn_record.py` reads V2 and V3 records from a collected `$J` (the rewind and `security_id` use it). `build_directory_map` builds the `(entry, sequence)` → path map from `$MFT` and `$J` without MFTECmd (`LogFileEventsRunner` and `LogFileUsnRunner` use it). `LogFileUsnRunner` already fills every `usn_journal` column from a decoded record. The only part MFTECmd still did was resolving `ParentPath` against the live `$MFT`.

On both samples, the in-house map resolves the parent of every `$J` record (371,277 and 198,623). On Windows 10 the split between the live tree and the rewind (331,649 / 39,628) is the same as for MFTECmd plus the rewind. MFTECmd looks the parent up by entry number in the collected `$MFT`, so it gives a wrong path when the parent's entry has been reused. The in-house map keys on `(entry, sequence)` and does not make that mistake.

## Decision

- **`UsnJournalRunner` reads `$J` in-house** and replaces `MFTECmdUsnRunner`, which is removed without a migration. It reads the records with `usn_record.py` and resolves paths with the same map as `LogFileUsnRunner`. `unresolved_path` is always null, because no tool writes a placeholder.
- **Every reason and attribute bit has a name.** The names are the Windows constant names (`USN_REASON_*`, `FILE_ATTRIBUTE_*`) without the prefix, in PascalCase, joined with `|` in bit order. Bits with no constant are appended as one 8-digit hex value (`0x00000008`). This is the rule `ntfs_security_descriptors` uses. A value of 0 is null. The names MFTECmd used are already in this form, so existing values keep their spelling. Only the values that used to be numbers change.
- **`LogFileUsnRunner` uses the same vocabulary and the same row builder**, so the two sources of `usn_journal` cannot spell a value differently.
- **`action` keeps its precedence table.** The newly named reasons are not added to it. `TransactedChange` qualifies another change and is not an operation of its own. In both samples, `DesiredStorageClassChange` always came with `FileCreate`, which already decides `action`.
- **`details` holds what the record has beyond the columns:** `offset` (the record's byte offset in the collected `$J`) and, when it is not 0, `source_info` (`USN_SOURCE_*` names in the same form). MFTECmd's `SourceFile` is dropped, because the artifact already identifies the file.
- **`MFTECmdRunner` reads `$J` for the rewind directly**, instead of running MFTECmd on it a second time. Its output does not change on the samples. Where MFTECmd rendered a directory's `FileAttributes` as a bare number (a bit outside its vocabulary), the JSON-based learner discarded that directory and the in-process bit test learns it, so a child orphaned under such a directory now resolves.

## Alternatives Considered

- **Keep MFTECmd and post-process its values.** Splitting MFTECmd's number back into bits would fix `update_reasons`, but the runner would still run a tool whose only remaining job is a path lookup the project already does better. It would also keep MFTECmd's wrong paths for parents whose entry has been reused.
- **Run the in-house runner beside `MFTECmdUsnRunner`.** Both would write every USN, so each operation would appear twice, once per `_source`. That is the duplication `LogFileUsnRunner` was designed to avoid (ADR-0052).
- **Write unnamed bits as a number for the whole value**, as MFTECmd did. That is the cause of the problem.
- **Name `0x40000` `Ea`.** `winnt.h` defines both `FILE_ATTRIBUTE_EA` and `FILE_ATTRIBUTE_RECALL_ON_OPEN` with this value. The documented attribute list names it `RecallOnOpen`, and that name is used.
- **Add `IntegrityChange` and `DesiredStorageClassChange` to `CHANGE`.** No record in the samples would change `action`, so the table stays as it is until a case shows otherwise.

## Consequences

- `usn_journal` no longer needs MFTECmd, and MFTECmd no longer reads `$J` at all. Its `-m` side output, the `raw/mftecmd_usn/` directory and the warning about the bare-number spelling go away.
- Existing cases rerun `usn_journal` on the next `run`. The orphan-source cleanup (ADR-0058) deletes the `MFTECmdUsnRunner` rows, because that runner is no longer enabled. `LogFileUsnRunner` raises `rules_version` (ADR-0060). The new runner starts at 1. `MFTECmdRunner` raises `rules_version` too, because the directory its rewind map learns from `$J` can include one MFTECmd had rendered as a bare number, which resolves orphan children that stayed unresolved before.
- A query that compared `update_reasons` with a number, to find the values MFTECmd could not name, no longer matches. Those records are now found by name.
- `usn_journal.path` can differ from what MFTECmd gave when a parent's entry has been reused. The in-house value is the one that matches the record's `(parent_mft_entry, parent_sequence)`.

## Revisit When

- Windows defines a new reason or attribute bit. Add its name to the table. Until then it is still found, as part of the trailing hex value.
- An investigation needs `action` to rank a reason that the precedence table does not list.

## References

- ADR-0052: [Parse `$LogFile` In-House, with Events and Raw Records as Two Capabilities](0052-parse-logfile-in-house.md)
- ADR-0058: [Clean Up Orphan Sources at the Start of Every Run, Keep Them Only on Request with a Reason, and Do It from MCP Too](0058-clean-up-orphan-sources-at-the-start-of-every-run.md)
- ADR-0060: [Rerun a Runner Whose Rules Version Changed](0060-rerun-a-runner-whose-rules-version-changed.md)
- ADR-0061: [Parse `$SDS` In-House, Store Each ACE as a Row, and Record Which Descriptor a Change Moved a File To](0061-parse-sds-in-house-and-store-each-ace-as-a-row.md)
- Microsoft: `USN_RECORD_V2`, `USN_RECORD_V3`, File Attribute Constants
