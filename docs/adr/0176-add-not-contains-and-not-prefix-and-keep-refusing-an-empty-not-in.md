# ADR-0176: Add `not_contains` and `not_prefix`, Each Taking One String, and Keep Refusing an Empty `not_in`

- Status: Accepted
- Date: 2026-11-17
- Scope: `docs/mcp/08-capability-query-profile.md`「`filterable`」「演算子の語彙」「拒否規則」, `docs/mcp/02-query-contract.md`「レコード述語（`where`）」, `docs/mcp/07-tool-catalog.md`「`query_records`」, `docs/design/14-quality-and-ops.md`「`where`（レコード述語）」

## Context

In the GUIDE-006 runs on a disk case, an agent reading `usn_journal` by a time window could not leave out the rows whose path is under `$Extend\$Deleted` and similar housekeeping paths. `where` has `prefix` and `contains` but no negation of either, so it read every row and skipped them by eye.

In four of the six runs made on 2026-11-17, an agent passed `{"not_in": []}` on a path or URL column. One of them said it meant "no condition". The empty array is refused with `E_QUERY_INVALID_PARAM` (`docs/mcp/08-capability-query-profile.md`「拒否規則」), and each time the agent spent one call and then dropped the condition.

## Decision

1. Add `not_prefix` and `not_contains` to the vocabulary, accepted by the `text` type class. Each takes one string. They are case-insensitive, like `prefix` and `contains`, and a null row does not match them, like `ne` and `not_in`: "observed as something else" and "not observed" stay apart. Because `get_adhoc_result` uses the same `where` contract (`docs/mcp/06-evidence-access.md`「結果の取得」), it gets them too.
2. Keep refusing an empty `in` and `not_in`. The message for an empty `not_in` says to drop the condition, or to use `is_not_null` to require a value; the one for an empty `in` says it matches no row. `details` carries `field` and `operator`.

## Alternatives Considered

- **Let the negations, and `prefix`/`contains`, take an array as well.** JSON allows an operator once per column, so a string-only `not_contains` removes one substring per call. Arrays would remove several, but they widen the contract for all four operators at once. The case seen so far needed one. Revisit if it does not.
- **A general `not` wrapper** (`{"path": {"not": {"contains": "x"}}}`). It composes, but it adds a nesting level to a contract that is otherwise flat, and makes double negation expressible, which `is_null: false` is already refused to avoid.
- **A regular-expression operator.** It cannot use an index, its dialect differs between SQLite and Python (the ad-hoc result path filters in Python), and a wrong pattern returns zero rows, which is the false absence the contract is built to prevent.
- **Accept an empty `not_in` as no condition.** Nothing would be lost, since it would return a superset. It was not chosen: an empty array is more likely a placeholder than an intent, and the agents recovered after one refusal. A message that names the next step is enough.

## Consequences

- The `text` type class accepts ten operators. The `where` description of `query_records` lists the new operators among the case-insensitive ones.
- A `not_contains` on a column that is often null (an unresolved `usn_journal` path) also drops the null rows. That follows the existing rule; an agent that wants them asks for `is_null` separately.

## Revisit When

- Agents repeatedly need to exclude several substrings from one column in one call.

## References

- ADR-0173
- ADR-0175
