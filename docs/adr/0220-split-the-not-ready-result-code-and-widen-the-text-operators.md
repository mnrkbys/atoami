# ADR-0220: Split the Not-Ready Result Code, Let the Text-Matching Operators Take Arrays, and Allow `max_array_items: 0`

- Status: Accepted
- Date: 2026-11-28
- Scope: `docs/mcp/02-query-contract.md`「値の長さ」, `docs/mcp/03-error-model.md`, `docs/mcp/06-evidence-access.md`「結果の取得」「CyberChef」, `docs/mcp/07-tool-catalog.md`, `docs/mcp/08-capability-query-profile.md`「演算子の語彙」「拒否規則」, `docs/design/14-quality-and-ops.md`

## Context

Two end-to-end checks on IR03 (`ir03-opushigh5` and `ir03-sol7`, 2026-11-28) showed five places where a caller was misled or had to work around the contract.

1. `get_adhoc_result` answered `E_ADHOC_RESULT_NOT_READY` both for a job still running and for one that had ended without a result. The second is not a matter of waiting, and a caller that decides by the code alone reads it as "still running". `sol7` did read the `message`, but the name pointed the other way.
2. `opushigh5` could not leave several noise directories of `usn_journal` out of one call. This is the case ADR-0176 named under "Revisit When".
3. `opushigh5` passed `max_array_items: 0` to `query_by_intent`, to read rows without the contents of their arrays, and was refused.
4. A caller passed a `regex` operator in `where`.
5. `sol7` twice passed `"text"` as `input_encoding` of `cyberchef.bake`.

## Decision

The user decided the following (2026-11-28).

1. `get_adhoc_result` keeps `E_ADHOC_RESULT_NOT_READY` for a job that is `accepted` or `running`, and returns the new `E_ADHOC_RESULT_UNAVAILABLE` for one that is `failed`, `canceled` or `indeterminate`. `details` is as before (`state`; `error_code`, which may be `null`, for the ended states only). The fixed next steps move to the new code. `get_adhoc_result` is the only place that returned the old code; an `input_ref` to a job that has not completed is `E_ADHOC_REF_INVALID` with `reason: not_completed`, and is unchanged.
2. `prefix`, `contains`, `not_prefix` and `not_contains` take one string or a non-empty array of strings, in the same shape as `in` and `not_in`. With an array, `prefix` and `contains` match a row that matches any of the values (OR); `not_prefix` and `not_contains` match a row that matches none of them. An empty array is refused for all four, with a message that names the next step. Null rows still do not match, and the comparison still ignores case. "Contains both A and B" on one column stays inexpressible, as before. This holds wherever the `where` contract of `query_records` is used, including `get_adhoc_result`. This replaces the "one string" parts of ADR-0176.
3. The lower bound of the `max_array_items` argument is 0, in `query_records`, `query_by_intent` and `get_adhoc_result`. With 0 every array that the argument already bounds (ADR-0205) is returned empty; arrays among the items the server adds are unchanged. `_truncated` holds the original number of items as for any cut array. The upper bound, the default and the configuration keys are unchanged.
4. No regular-expression operator is added to `where`. The refusal of a `regex` operator adds one fixed sentence that says to rewrite the condition with `contains`, `prefix`, `in` or `eq`.
5. `input_encoding` of `cyberchef.bake` gets no `text` value. The argument's description and the refusal say that a string is given as `utf8`.

## Alternatives Considered

- **Keep one code and rely on `details.state` and `message`.** Nothing is lost for a caller that reads them, but the code is what a caller branches on first.
- **Widen only the negations.** The only need seen was to exclude several substrings. But a caller that can pass an array to `not_contains` expects `contains` to take one too, and would be refused once to learn otherwise. ADR-0176 declined to widen all four operators at once because one substring had been enough; that no longer holds for the negations, and widening them alone would leave the contract uneven. The OR inside one operator is the meaning `in` already has.
- **Add a regular-expression operator.** Not taken again, for the reasons in ADR-0176: it cannot use an index, SQLite and the Python filter of ad-hoc results would differ in dialect, and a wrong pattern returns zero rows, which reads as absence.
- **Accept `text` as an alias of `utf8`.** Two spellings of one value would have to be recorded, documented and tested. The same reasoning as ADR-0219's "no aliases".
- **Leave `max_array_items` at 1 or more and tell callers to drop the array columns with `fields`.** `query_by_intent` mixes capabilities and takes no `fields`.

## Consequences

- A caller that matched on `E_ADHOC_RESULT_NOT_READY` to detect a failed job must match the new code. There is no compatibility layer.
- A cursor treats a text-matching condition with one string and with a one-item array as the same condition, and ignores the order of the items.

## Revisit When

- Callers need "contains all of these" on one column.
- Callers keep passing `regex` although the refusal names the operators to use.

## References

- ADR-0176
- ADR-0205
