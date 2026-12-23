# ADR-0222: Answer a Condition on an Integer Beyond 64 Bits by the Comparison Itself

- Status: Accepted
- Date: 2026-11-29
- Scope: `docs/mcp/02-query-contract.md`, `docs/mcp/08-capability-query-profile.md`「演算子の語彙」, `docs/design/14-quality-and-ops.md`

## Context

JSON does not bound an integer to 64 bits, and SQLite's INTEGER is signed 64-bit. In `query_records` and `summarize_records`, an integer outside that range given to `eq`, `ne`, `lt`, `lte`, `gt` or `gte` failed to bind and was answered with `E_INTERNAL`. `in` and `not_in` already treat such a member as equal to no stored value. `get_adhoc_result` compares in Python, and its rows can hold such integers: `evtx_dump.records` keeps the unsigned 64-bit values of a log.

## Decision

An integer given to an `integer` or `*_unix_ms` column that the request decoder accepts is not refused for being outside the storage range, and the condition answers what the comparison answers. The decoder's own limit on the length of a number is a separate matter and is unchanged. No stored integer is outside signed 64-bit, so against a store such an operand matches no row with `eq`, every non-null row with `ne`, and every non-null row or no row with the ordered operators, according to the direction. A null matches no comparison, `ne` included, as before. `get_adhoc_result` is unchanged: it compares the values as they are, which can be outside signed 64-bit. Both follow one rule, so the same condition gives the same answer for the same value.

## Alternatives Considered

- **Refuse with `E_QUERY_INVALID_PARAM` and name the range.** `get_adhoc_result` would then have to refuse values its own rows can hold, or answer the same input differently from the other tools. Refusing would also part `eq` from `in` unless `in` and `not_in` were changed again.

## Consequences

- A caller that mistypes a number into this range gets an answer, not a refusal, as with any other number that no row holds.
- The range is a property of the stores, not of the request, so no limit appears in the input schema.

## References

- [ADR-0039](0039-validate-tool-input-in-the-server-layer.md)
- [ADR-0176](0176-add-not-contains-and-not-prefix-and-keep-refusing-an-empty-not-in.md)
