# ADR-0180: Let Memory Capabilities Be Summarized by Their Integer Columns

- Status: Accepted
- Date: 2026-11-18
- Scope: `docs/mcp/08-capability-query-profile.md`「Memory系Capabilityのプロファイル」, `docs/design/14-quality-and-ops.md` CQP-018

## Context

The memory capabilities derive their profile from the catalog's column types. Their `summarizable_fields` were `source_plugin`, the `text` and `boolean` columns, and `time_kind` for pattern B. Integer columns were left out: PIDs, offsets and handle values differ on nearly every row, and which integer column is a useful axis cannot be told from its type.

In seven of the thirteen GUIDE-006 runs of 2026-11-16 to 18, an agent asked `summarize_records` to group `mem_windows_malware_malfind` by `pid` or `mem_windows_connections` by `foreign_port`, and was refused with `E_QUERY_FILTER_UNSUPPORTED`. Both are natural questions: how many injected regions per process, which remote ports a host talked to.

Since that rule was written, `summarize_records` gained a cap on the number of groups (`E_QUERY_TOO_MANY_GROUPS`, ADR-0026). Grouping by a column that is not an axis no longer risks a large response; it is refused with a next step instead. Addresses, offsets and handle values have had their own type class, `address`, since ADR-0173, so they can be left out by type.

## Decision

The `summarizable_fields` of a memory capability are `source_plugin`, its `text`, `boolean` and `integer` columns except the `*_unix_ms` ones and those named like a key of the `summarize_records` result (`count`, `first_seen`, `last_seen`, `by_source`), and `time_kind` for pattern B. `address` columns stay out. The result puts a group's axis values and its aggregates in one object, so an axis named `count` (UserAssist's run count) would be overwritten by the group's size.

## Alternatives Considered

- **Declare the integer axes per capability in the catalog** (`pid`, `foreign_port`, ...). Narrower, but the catalog drives about a hundred memory capabilities, and every plugin added would need a judgement the group cap already makes unnecessary.
- **Keep the rule.** The refusal lists the allowed columns, and the agents recovered with one more call. But the question they asked was a reasonable one, and the answer had to be assembled by reading rows.

## Consequences

- `summarize_records` on a memory capability accepts `pid`, `ppid`, port numbers, session ids, counts and similar columns. Grouping by a near-unique one ends in `E_QUERY_TOO_MANY_GROUPS`.
- The disk capabilities' hand-written lists are unchanged.

## References

- ADR-0026
- ADR-0173
