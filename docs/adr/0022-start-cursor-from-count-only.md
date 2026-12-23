# ADR-0022: Issue a Start Cursor from `count_only`

- Status: Superseded by ADR-0024
- Date: 2026-09-14
- Scope: `docs/mcp/02-query-contract.md`「件数のみの取得」「ページング契約」, `docs/mcp/07-tool-catalog.md`「`query_records`」, `docs/design/14-quality-and-ops.md`「ページングの決定性（必須）」

## Context

`query_records` with `count_only: true` returns the total and its breakdown without any records, so that an agent can size a search before spending context on the body. The paging contract promised that a store change between that count and a later body request would surface as `E_QUERY_STORE_CHANGED`, and PAGE-013 required the same result.

That promise had no carrier. A `count_only` response fixed `items[]` to empty and `page.next_cursor` to `null`, exposing only the boolean `page.generation_stable`. The later body request carried no cursor, so the server validated it against nothing but its own read interval: if the count was taken at generation G₁, a re-analysis produced G₂, and the body was read while G₂ was stable, both calls succeeded. Nothing linked the two, and the count/body mismatch the contract describes as a forensic hazard — a body shorter than the count reads as missing evidence — could not be detected by design.

DR-019 named three ways out: return an opaque generation token from `count_only` that the body request presents; return the count together with the first page in one generation-bound response; or withdraw the cross-call guarantee and PAGE-013.

## Decision

**A `count_only` response taken in a stable read interval returns a start cursor in `page.next_cursor`.** The start cursor is an ordinary cursor: it binds the normalized query, `schema_version`, and the participating stores' generation fingerprint, and omits only the keyset position, so a request that presents it reads from the head of the result set. Passing it to a body request validates the bound generation exactly as a continuation page does — `E_QUERY_CURSOR_INVALID` if the query differs, `E_QUERY_STORE_CHANGED` if the stores changed — and this validation is what PAGE-013 now exercises.

The cursor is issued whenever the interval is stable, including a count of zero, so that the rule does not depend on the count. It is not issued while the case run lock is held: the interval is not stable, the count is already declared non-final by `W_QUERY_STORE_MUTATING` and `generation_stable: false`, and no cursor of any kind is issued during a run.

`count_only` joins `limit` and `fields` as a parameter the cursor does not bind. A start cursor can therefore be presented with `count_only: true` to recount under the same generation, or without it to read the body.

A body request without a cursor remains an independent read and makes no claim about any earlier count.

## Alternatives Considered

### A. A dedicated generation token field

Add a new response field carrying the fingerprint and a new input parameter that validates it. Rejected. The cursor already binds exactly the state a body request must agree on, and the server already validates it on every request that carries one. A second token with its own validation path would be a parallel mechanism for the same check, and `page.next_cursor` on a `count_only` response has no other meaning to defend: `items[]` is always empty there, so `null` never says "this result is complete", and the conflict that keeps `ListEnvelope` tools from carrying a `page` (`docs/mcp/07-tool-catalog.md`「結果エンベロープ」) does not arise.

### B. Return the count with the first page

Make `count_only` return the first page of records alongside the total, generation-bound in one response. Rejected. The purpose of `count_only` is to avoid the body: a count is requested precisely when the caller has not yet decided whether the records are worth their context cost. Returning records with every count spends that budget unconditionally, and the caller who then wants the rest still needs a cursor.

### C. Withdraw the guarantee and PAGE-013

Document that a count and a later body are independent observations. Rejected. The mismatch remains a forensic hazard whether or not the contract mentions it: an agent that sized its search at 1842 and reads 900 records has no way to tell a re-analysis from a query error, and the shorter body reads as absent evidence. Removing the claim would have made the contract honest without making the tool safe.

## Consequences

### Positive

- The count/body guarantee is implementable with the existing cursor issuance and validation; no new token format, parameter, or validation path.
- A recount under the same generation is available for free.
- The rule is uniform: stability decides whether a cursor is issued, not the count.

### Negative

- `page.next_cursor` on a `count_only` response is an entry point rather than a continuation. The chapter states this explicitly so that the general reading of `next_cursor: null` as "complete" is not applied to a response that never carries items.
- A caller that ignores the cursor and issues an unbound body request gets no correlation; the contract says so, and the examples show the bound form.

## Revisit When

A tool other than `query_records` gains a count-only mode with a different result set model, or cursor issuance stops being tied to the stable-interval rule — at which point a start cursor would no longer inherit the generation binding this decision relies on.

## References

- `docs/mcp/02-query-contract.md`「件数のみの取得」「カーソルが束縛するもの」「実行中の取得」
- `docs/mcp/07-tool-catalog.md`「共通入力パラメータ」「`query_records`」
- `docs/design/14-quality-and-ops.md` PAGE-013, PAGE-027, PAGE-028
- `docs/reviews/DR-019.md`, `docs/reviews/CR-052.md` (F-0041)
