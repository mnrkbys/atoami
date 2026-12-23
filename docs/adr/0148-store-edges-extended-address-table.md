# ADR-0148: Store Edge's `autofill_profile_edge_extended` as Its Own Capability, Without Warning Where It Is Absent

- Status: Accepted
- Date: 2026-11-05
- Scope: `docs/design/10-normalized-schema.md` 10.11, `docs/design/12`・`14`, `docs/mcp/02-query-contract.md`

## Context

ADR-0144 left Edge's `autofill_profile_edge_extended` unread. A real Edge `Web Data` dump (schema version 138, public on GitHub) shows `autofill_profile_edge_extended(guid VARCHAR PRIMARY KEY, date_of_birth_day VARCHAR, date_of_birth_month VARCHAR, date_of_birth_year VARCHAR, source INTEGER NOT NULL DEFAULT 0, source_id VARCHAR, digital_id_category INTEGER NOT NULL DEFAULT 0)`; its three rows join one to one with `addresses.guid`, and the birth date parts are strings that may be partly empty. Edge is closed source; the meaning of `source`, `source_id` and `digital_id_category` is not published. Chrome files never have the table.

## Decision

- **A new capability, `chromium_address_edge_extended`: one row per row of the table** (user decision), with its columns as written and no time axis. It joins `chromium_addresses` by `guid`. Numeric columns stay numbers; nothing is named.
- **A catalog item may mark its table optional (`table_optional: true`).** A file without the table gives no rows and no `W_BROWSER_TABLE_ABSENT`. Without it, every Chrome `Web Data` would warn. `table_versions` does not fit: the table's absence depends on the browser, not on the schema version.

## Alternatives Considered

- **Join the columns onto `chromium_addresses`.** `chromium_addresses` reads several tables (ADR-0144), and the catalog does not join those; the join would also add Edge-only columns to every Chrome row.
- **Warn only for Edge profiles.** The catalog would have to know browsers, and the Edge version that added the table is unknown, so older Edge files would still warn.

## Consequences

- One new capability, not registered for any intent (it has no time axis), like `chromium_address_tokens`.
- The column meanings beyond the birth date stay unverified (chapter 12).

## Revisit When

- Edge documents the table, or a populated sample shows other values of `source` or `digital_id_category`.

## References

- ADR-0144 (older address layouts), ADR-0122 (addresses)
- github.com/tobias50xd/forensic_0871, `aA22/results/brwsr/edge/formhistory.edge.dump` (lines 210 to 213)
