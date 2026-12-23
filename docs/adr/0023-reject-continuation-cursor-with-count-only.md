# ADR-0023: Reject a Continuation Cursor with `count_only`

- Status: Superseded by ADR-0245
- Date: 2026-09-14
- Scope: `docs/mcp/02-query-contract.md`「ページング契約」「カーソルの種類と受理」, `docs/mcp/03-error-model.md`, `docs/mcp/07-tool-catalog.md`「`query_records`」, `docs/design/14-quality-and-ops.md`「ページングの決定性（必須）」

## Context

ADR-0022 made a `count_only` response return a start cursor: an ordinary cursor that binds the query, `schema_version`, and store generation fingerprint but carries no keyset position. `count_only` was at the same time declared a parameter the cursor does not bind, so that the start cursor can be presented either to read the body or to recount under the same generation.

Not binding `count_only` left one input combination undefined. `query_records` accepts `cursor` and `count_only` independently, so a caller can present the continuation cursor a body page returned together with `count_only: true`. The contract said nothing about that request. Three readings were textually plausible: reject it; ignore the position and count the complete result set; or count only the records after the position. They produce different totals and different cursor behavior, so a server and a client could each implement a plausible contract and disagree about what `count` means — the same count/body ambiguity F-0041 exists to prevent (DR-020).

## Decision

**`count_only: true` accepts only a start cursor. A continuation cursor presented with `count_only: true` is rejected with `E_QUERY_INVALID_PARAM`**, with `details.field: "count_only"` and `details.cursor_kind: "continuation"` so that the caller can choose which parameter to drop: `count_only` to keep reading, or `cursor` to count afresh.

The rejection is a request-level check, ordered after cursor decoding and query matching (`E_QUERY_CURSOR_INVALID`) and before the read interval is observed (`E_QUERY_STORE_CHANGED`). It is decided from the request alone and does not depend on the store's state, so the same request gets the same answer whether or not the store has changed since the cursor was issued.

The accepted transitions are enumerated exhaustively in「カーソルの種類と受理」: no cursor, start cursor, or continuation cursor, each with `count_only` true or false. A start cursor with `count_only: true` recounts under the bound generation and must reproduce the original `count` and `breakdown`; the response carries a start cursor with the same binding.

## Alternatives Considered

### A. Ignore the position and count the complete result set

Treat any cursor presented with `count_only: true` as a generation binding only. Rejected. The caller passed a position and the server would silently discard it. A caller that meant to ask "how many remain" would receive the total and read it as the remainder, and nothing in the response would reveal that the position was dropped.

### B. Count the records after the position

Return the number of records from the keyset position to the end. Rejected. `count` would then mean the total on one call and the remainder on the next, distinguished only by an opaque cursor the caller cannot inspect. A count read out of context — which is how a model reads a tool result — no longer says what it counted. The number is also derivable by the caller from the total and the pages already read, so the feature adds a second meaning without adding information.

### C. Bind `count_only` in the cursor

Make a start cursor valid only for `count_only: true` and a continuation cursor valid only for body reads, rejecting a mismatch with `E_QUERY_CURSOR_INVALID`. Rejected. The start cursor exists precisely so that a body read can present it (ADR-0022); binding `count_only` would make the count/body correlation unreachable again. Rejecting with `E_QUERY_CURSOR_INVALID` is also the wrong signal for the continuation case: the cursor is valid for its purpose, and asking the caller to restart from the first page discards a cursor it can still use.

## Consequences

### Positive

- The cursor state machine is total: every `cursor` kind × `count_only` combination has exactly one defined outcome, and each row has an acceptance case (PAGE-027 through PAGE-031).
- `count` has one meaning — the size of the complete result set under the bound generation.
- The error names the conflicting parameter and the cursor kind, so the caller can self-correct without a new count or a new cursor.

### Negative

- A remaining-count query is not available. A caller that wants it computes it from the total and the pages read.
- The server must classify a cursor's kind before observing the store, which fixes the validation order for every cursor-bearing request.

## Revisit When

A tool other than `query_records` gains `count_only`, or a use case shows that a remaining count is needed and cannot be derived by the caller — at which point it should be a distinct parameter or result field with its own name, not a second meaning of `count`.

## References

- `docs/adr/0022-start-cursor-from-count-only.md`
- `docs/mcp/02-query-contract.md`「件数のみの取得」「カーソルの種類と受理」
- `docs/mcp/03-error-model.md`「クエリ系」
- `docs/design/14-quality-and-ops.md` PAGE-029, PAGE-030, PAGE-031
- `docs/reviews/DR-020.md` (F-0041)
