# ADR-0193: Accept 0 and 1 as Well as true and false in Filters on Boolean Columns

- Status: Accepted
- Date: 2026-11-20
- Scope: `docs/mcp/08-capability-query-profile.md`「演算子の語彙」, `docs/mcp/06-evidence-access.md`「結果の取得（`get_adhoc_result`）」, `docs/design/14-quality-and-ops.md`

## Context

A column of the `boolean` type class is an INTEGER column that holds only 0 and 1 (chapter 10). `query_records` and `get_adhoc_result` return its values as `0` and `1`, but a `where` condition on it took only JSON `true` and `false`; `0` was refused with `E_QUERY_INVALID_PARAM` ("eq needs true or false").

In two IR03 blind runs (`ir03-guide9` and `ir03-guide11`, 2026-11-20) the investigator wrote `is_dir: 0` on `usn_journal` and `mft_entries`, copying the form the rows show, and had to call again. The message pointed to the fix, so each cost one call.

## Decision

An `eq` or `ne` condition (including the scalar shorthand) on a `boolean` column takes `true` / `false` or `0` / `1`, with the same meaning. Any other integer, a non-integer number and a string are still refused, and `in` / `not_in` stay unsupported for the type. The check is shared, so this holds for `query_records`, for the equality conditions of `summarize_records` on its boolean axes, and for `get_adhoc_result`. The value is normalized before it is compared and before a cursor binds it, so `is_dir: true` and `is_dir: 1` are the same query.

## Alternatives Considered

- **Return the column as `true` / `false` in rows.** The rows would then match the condition, but every result and example that shows a boolean column would change, and the stored INTEGER would no longer be what a caller sees. Accepting the form the rows already show is the smaller change.
- **Keep refusing `0` / `1` and rely on the message.** It costs a call each time, and the investigator kept making the same mistake because the rows teach the integer form.

## Consequences

- A condition copied from a row's value works.
- Two spellings of the same condition exist; a cursor binds the normalized one. The access log records column and operator names only, as before (`docs/design/03-data-model.md`).

## References

- ADR-0173 (`where` on `get_adhoc_result`)
