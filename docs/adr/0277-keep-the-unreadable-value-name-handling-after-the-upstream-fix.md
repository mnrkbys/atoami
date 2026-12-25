# ADR-0277: Keep the Unreadable Value Name Handling After the Upstream Fix

- Status: Accepted
- Date: 2026-12-25
- Scope: `docs/design/10-normalized-schema.md`「registry_entries」, `docs/design/14-quality-and-ops.md`「warning code定義（RECmd Runner）」, `docs/mcp/06-evidence-access.md`「query_registry_adhoc」

## Context

[ADR-0044](0044-store-an-unreadable-recmd-value-name-as-null.md) stores a value name as NULL, with `W_RECMD_VALUE_NAME_UNREADABLE`, because RECmd could not read a non-ASCII name and wrote `(Unable to determine name)`. The Registry library fixed this in 2026.10.0 (taking the commit of EricZimmerman/Registry#37). RECmd 2026.11.0 reads UTF-16 value names, and `--sv` finds them, checked on Linux with hives holding Japanese, Chinese and Cyrillic names.

## Decision

**Keep the NULL value and the warning of ADR-0044.** Only the description of when they occur changes: it is no longer every non-ASCII name, but whatever name the RECmd in use cannot read, which for an older build includes every non-ASCII one.

## Alternatives Considered

### Remove the handling

Rejected. An installation can still hold an older RECmd, and a name may be unreadable for another reason. Without the handling the placeholder would again be stored as a name.

## Consequences

- With a fixed RECmd, non-ASCII value names are stored, returned and searchable.
- Stores written by an older RECmd keep their NULL names until they are analysed again.

## Revisit When

RECmd writes a different placeholder for a name it cannot read.

## References

- [ADR-0044](0044-store-an-unreadable-recmd-value-name-as-null.md)
