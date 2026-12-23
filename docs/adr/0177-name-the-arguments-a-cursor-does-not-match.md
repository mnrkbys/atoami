# ADR-0177: Name the Arguments a Cursor Does Not Match, and Stop Binding `fields` in `get_adhoc_result`

- Status: Accepted
- Date: 2026-11-17
- Scope: `docs/mcp/02-query-contract.md`「ページング契約」「カーソルが束縛するもの」, `docs/mcp/03-error-model.md`, `docs/mcp/06-evidence-access.md`「結果の取得」, `docs/design/14-quality-and-ops.md` PAGE-010・PAGE-043

## Context

In the GUIDE-006 runs of 2026-11-17, agents passed a cursor with arguments that differed from the call that issued it, in several runs: a changed `where` on `query_records`, a changed `where` and `fields` on `get_adhoc_result`, and `from`/`to` left out when reading on. Each refusal said only that the cursor "cannot be decoded or does not belong to this query; call again without a cursor". It did not say which argument differed, so the agent guessed, or dropped the cursor and read the first page again.

The two tools also disagree. A `query_records` cursor binds what decides the result set and lets `fields` and `limit` change between pages (`docs/mcp/02-query-contract.md`「カーソルが束縛するもの」). A `get_adhoc_result` cursor binds a hash of `where` and `fields` together, and its refusal is `E_QUERY_INVALID_PARAM` rather than `E_QUERY_CURSOR_INVALID`.

## Decision

1. Every tool that returns a cursor keeps the normalized query it binds keyed by argument name, with `from`/`to` and category conditions apart from `where`. `E_QUERY_CURSOR_INVALID` carries `details.reason` (`undecodable`, `other_tool`, `schema_version`, `arguments_differ`) and, for `arguments_differ`, `details.mismatched_arguments`: the sorted names of the arguments whose normalized value differs, or that only one of the two calls has. Names only, not values. The message says the cursor continues the call it was issued for, and to call again with the same arguments or without a cursor.
2. A `get_adhoc_result` cursor binds `operation_id` and `where` only. `fields` and `limit` may change between pages, as on `query_records`. A mismatch is `E_QUERY_CURSOR_INVALID` with the same `details`.

## Alternatives Considered

- **Fill in the arguments a call leaves out from the cursor.** It would remove the "forgot `from`/`to`" mistake. But a call that drops `where` to start a new query, while still passing the old cursor, would silently read on in the old query, and the agent would take those rows for the new query's. A refusal that names the argument costs one call and cannot be misread.
- **Return the bound values in `details`.** The caller already knows what it sent before; the names are enough to repeat it. Values would make the error as large as the query and repeat evidence-derived strings (`where` on a path) in an error.
- **Only reword the tool descriptions.** The `cursor` parameter says only "続き取得用カーソル"; adding "pass it with the same arguments" is cheap. It was not chosen on its own: a rule in a description is read before the mistake, while the refusal is what the agent reads right after it, and that is where the missing information was.

## Consequences

- Cursors issued before this change no longer decode the same way. Cursors are not kept across server versions, and there is no compatibility layer for them.
- The `get_adhoc_result` refusal moves from `E_QUERY_INVALID_PARAM` to `E_QUERY_CURSOR_INVALID`, which is the code a client already handles for every other tool.

## Revisit When

- Agents still reuse a cursor after the refusal names the argument.

## References

- ADR-0022
- ADR-0023
- ADR-0173
