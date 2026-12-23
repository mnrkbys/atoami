# ADR-0061: Parse `$SDS` In-House, Store Each ACE as a Row, and Record Which Descriptor a Change Moved a File To

- Status: Accepted
- Date: 2026-10-15
- Scope: `docs/design/10-normalized-schema.md`「ntfs_security_descriptors」「ntfs_security_aces」「usn_journal」「logfile_transactions」, `docs/design/03-data-model.md`, `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/disk/`

## Context

`file_security` came from MFTECmd's `$SDS` CSV, which reduces each ACL to an ACE count and the set of ACE types. It does not output the SID, access mask or flags of each ACE, so the store could say who owned a file but not who was allowed to write to it. Chapter 12 kept this as an open issue. The capability's name also did not say that it holds NTFS security descriptors.

A change of permissions was also hard to follow. A USN record whose reasons include `SecurityChange` said that a file's descriptor changed, but `usn_journal` had no column for the new security ID, and MFTECmd's `$J` output does not carry it. `$LogFile` writes the old and new IDs into `$STANDARD_INFORMATION` (+0x34) with `0x07`, but `logfile_transactions` made events only from the times and file attributes there.

On the two samples (`ntfs_metadata_dir`, Windows 10 and Windows 7), `$SDS` held 6,942 and 544 descriptors with 54,942 and 2,972 ACEs. Every entry's hash matched and every mirror copy equalled its primary. The logs held 349 and 776 writes that changed the security ID; each covered the whole field, and both the old and the new ID were in the collected `$SDS` in every case.

## Decision

- **`$SDS` is read in-house.** `SdsDescriptorRunner` writes `ntfs_security_descriptors`, which replaces `file_security`, and `SdsAceRunner` writes a new capability, `ntfs_security_aces`. Both read `$SDS` themselves through one shared reader, as the three `$LogFile` runners do. `MFTECmdSecureRunner` and `file_security` are removed without a migration.
- **The names follow the in-house vocabulary, not MFTECmd's.** Control flags are `DaclPresent`, `SelfRelative` and so on, written like the ACE types (`AccessAllowed`), ACE flags (`ObjectInherit`) and rights (`WriteData`).
- **One ACE per row.** `ntfs_security_aces` is a flat table keyed by `(security_id, acl, ace_index)` without a time axis. The type, flags, mask and SID are ordinary columns, so `query_records` can filter on them and `summarize_records` can group by them. `ntfs_security_descriptors` keeps one row per descriptor with the owner, group, control flags and per-ACL summaries.
- **`usn_journal.security_id`.** Both runners fill it from the USN record. `MFTECmdUsnRunner` reads it from the collected `$J` at the same USN, because MFTECmd does not output it.
- **`SECURITY_CHANGE` in `logfile_transactions`.** A `0x07` to `$STANDARD_INFORMATION` that changes the security ID becomes an event with `security_id` (new) and `old_security_id` (from the undo). The rest of the `0x07` rules — how the attribute is placed, the suppression inside a creating transaction, and leaving a value that is only partly covered as null — are the same as for `SI_TIME_UPDATE`.

## Alternatives Considered

- **A JSON column of ACEs on `ntfs_security_descriptors`.** One lookup returns the whole descriptor, but the MCP layer rejects every operator on JSON columns (`docs/mcp/08-capability-query-profile.md`「`filterable`」). The question the ACEs exist to answer — which SID was given which right — could then not be asked.
- **An SDDL string column.** A familiar form for reading, but it cannot be filtered on either, and conditional and resource-attribute ACEs would need an SDDL encoder.
- **One capability with descriptors as the parent table and ACEs as the child table (pattern B).** A query would return the owner with every ACE, without storing it twice. But the MCP layer joins the two tables with an inner join, so a descriptor with no DACL (everyone allowed) or an empty DACL (everyone denied) would not appear in any result. A question about descriptors would come back once per ACE, and a summary by owner would count ACEs. Pattern B also models one parent with N timed children (chapter 10), and the child-table support would have to be extended for children without a time.
- **Copying the owner, group and control flags onto each ACE row.** It would answer "ACEs in descriptors owned by X" with one query instead of two, at the cost of the same values repeated per ACE. The user chose to keep the two tables without copies.
- **Keeping MFTECmd for `ntfs_security_descriptors` and parsing only the ACEs in-house.** It is a smaller change, but two parsers would read the same file and could disagree on which descriptors exist, and the summary columns are a few lines once the ACEs are parsed.
- **Recording the change only in `usn_journal`.** The USN record carries the new ID but not the old one. The log carries both, so the permissions before a change can be looked up as well.

## Consequences

- The descriptors no longer need MFTECmd. Their `details` change from MFTECmd's `Hash`, `Offset` and `FileOffset` to the reader's own keys.
- An existing case keeps its `file_security` store as it is. The orphan-source cleanup (ADR-0058) covers only capabilities still in `config.yaml`, and the MCP layer lists only the capabilities that exist, so the old store is neither deleted nor queried. The next `run` writes `ntfs_security_descriptors` and `ntfs_security_aces`.
- `LogFileEventsRunner`, `MFTECmdUsnRunner` and `LogFileUsnRunner` raise `rules_version` (ADR-0060), so existing cases rerun them once. The new runners start at 1.
- A file's ACL at collection time is `mft_entries.security_id` joined to `ntfs_security_aces`. The ACL after or before a change is the event's `security_id` or `old_security_id` joined the same way, which works as long as `$SDS` still holds that descriptor (it did for every change in both samples).
- SIDs are stored as strings. Turning them into account names needs other sources (SAM, ProfileList, a domain) and is not part of these capabilities.

## Revisit When

- A volume shows `$SDS` entries whose hash does not match, or mirrors that differ from their primaries. Today the mirror is used only when the primary cannot be read.
- Investigations need the conditional expressions of callback ACEs decoded instead of kept as bytes.

## References

- ADR-0052: [Parse `$LogFile` In-House, with Events and Raw Records as Two Capabilities](0052-parse-logfile-in-house.md)
- ADR-0058: [Clean Up Orphan Sources at the Start of Every Run, Keep Them Only on Request with a Reason, and Do It from MCP Too](0058-clean-up-orphan-sources-at-the-start-of-every-run.md)
- ADR-0060: [Rerun a Runner Whose Rules Version Changed](0060-rerun-a-runner-whose-rules-version-changed.md)
- [MS-DTYP] 2.4.4 ACE, 2.4.5 ACL, 2.4.6 SECURITY_DESCRIPTOR
