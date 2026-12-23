# ADR-0245: Reject a Start Cursor with `count_only`

- Status: Accepted
- Date: 2026-12-08
- Scope: `docs/mcp/02-query-contract.md`「件数のみの取得」「カーソルが束縛するもの」「カーソルの種類と受理」, `docs/mcp/03-error-model.md`, `docs/mcp/07-tool-catalog.md`「`query_records`」, `docs/design/14-quality-and-ops.md`「ページングの決定性（必須）」

## Context

ADR-0022 made a `count_only` response return a start cursor, and ADR-0023 kept a start cursor with `count_only: true` as an accepted combination: it recounts under the bound generation and returns a start cursor with the same binding. ADR-0023 rejected only the continuation cursor.

A blind evaluation (`ir05-sol-skill1`) showed what the accepted combination does to a caller that treats `next_cursor` as "the next call's cursor". It called `query_records(event_timeline)` with `count_only: true` and the start cursor 9,461 times. Every response carried `count: 22` and the same start cursor, so following the cursor never ended. Nothing in the response was an error, and the loop was invisible to the server.

## Decision

**`count_only: true` is rejected with any `cursor`, start or continuation.** The error is the one ADR-0023 defined, `E_QUERY_INVALID_PARAM` with `details.field: "count_only"`; `details.cursor_kind` is `"start"` or `"continuation"`. The message says to drop `count_only` to read with the cursor, or to drop the cursor to count. The check keeps its place from ADR-0023: after cursor decoding and query matching, before the read interval is observed. `query_records` is the only tool that accepts `count_only`.

A `count_only` response still returns a start cursor. Its only use is now to read the body in the generation that was counted. To count again, call without a cursor.

This replaces the "start cursor with `count_only: true`" row of the table in「カーソルの種類と受理」 and the recount clause of ADR-0022. The continuation rule of ADR-0023 is unchanged and restated by this record.

## Alternatives Considered

### A. Keep the recount and detect repetition

Return a warning or a different cursor when the same start cursor is presented with `count_only` again. Rejected. The server is stateless across calls, and a changing cursor would break the "same binding" property the recount exists for.

### B. Return `next_cursor: null` for a recount

Rejected. `null` would mean "no cursor" on a recount and "start cursor" on a first count, and a caller reading the count would still not learn how to read the body.

## Consequences

### Positive

- A `count_only` response is a terminal step: the cursor it returns is only valid for the body, so a caller cannot loop on it.
- Every `cursor` kind × `count_only` combination with `count_only: true` has the one answer, a rejection that names the parameter to drop.

### Negative

- A recount no longer proves that the generation is the one first counted. A caller that wants the count and the body from one generation reads the body with the start cursor and compares it with the count it already has.
- A caller that recounts without a cursor reads an independent generation; the contract already says that count and body without a cursor do not correspond.

## Revisit When

A use case needs a recount bound to a generation and cannot get it by reading the body with the start cursor — at which point it should be a distinct parameter, not a combination of two existing ones.

## References

- `docs/adr/0022-start-cursor-from-count-only.md`
- `docs/adr/0023-reject-continuation-cursor-with-count-only.md`
- `docs/mcp/02-query-contract.md`「カーソルの種類と受理」
- `docs/design/14-quality-and-ops.md` PAGE-029, PAGE-030
