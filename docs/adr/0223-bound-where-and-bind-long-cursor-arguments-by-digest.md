# ADR-0223: Bound the Size of `where`, and Bind a Long Argument in a Cursor by Its SHA-256

- Status: Accepted
- Date: 2026-11-29
- Scope: `docs/mcp/02-query-contract.md`, `docs/mcp/03-error-model.md`, `docs/design/05-configuration.md`, `docs/design/14-quality-and-ops.md`

## Context

`in` and `not_in` take any number of values, and the server sets no bound on the size of `where`. A cursor carries every bound argument as its normalized value, so a `where` with 40,000 values makes a `next_cursor` of several hundred kilobytes, which the caller has to send back. In 2,533 cursors decoded from 41 recorded investigation logs, the cursor was 546 characters at the median and 8,646 at the most; the largest `where` was 505 bytes, `source` 1,539 and `intent` 1,341.

## Decision

The user decided to bound both (2026-11-29).

1. One limit on `where`: its size as compact UTF-8 JSON, `mcp.query.max_where_bytes`, 1 MiB by default. A larger one is `E_QUERY_INVALID_PARAM`. It is measured on the argument as received, rewritten in one fixed way, so it does not depend on how the caller spaced or escaped its JSON. It applies to every tool that takes `where`.
2. A bound argument whose normalized value is over 256 bytes as canonical JSON is carried as the SHA-256 of those bytes. The cursor's own member decides how an argument is compared: a value with the current value, a digest with the digest of the current value. Before either, a float equal to an integer is taken as that integer and the members of a `where` list are sorted again, so that two spellings of a number stay one condition. What a cursor carries inline, and what decides whether it is inline, are not changed by this, so a short cursor issued before still continues. Digests are kept in a member of their own, `digests`, apart from the values in `query`, so no value can be mistaken for a digest. Arguments are still compared one by one, so `mismatched_arguments` (ADR-0177) names them as before.
3. Cursors issued before this are not read in a special way. A cursor is opaque and one with only short arguments is unchanged. One that holds a long value in `query` is not a shape the server issues, and is `undecodable`.

## Alternatives Considered

- **A limit on the number of values as well.** The user chose one limit: the size already bounds the number, and two limits give two refusals to learn.
- **Digest every argument.** Most arguments are a few bytes, and each would grow to 43 characters.
- **Mark a digest inside `query`, with a prefix or a wrapping object.** Whatever the mark, a caller's own value could have the same shape, and telling them apart would need an escape rule.
- **Keep the values on the server and put a key in the cursor.** The server would hold state whose lifetime nothing bounds; a cursor has none.

## Consequences

- A long bound argument takes a fixed 43 characters of digest, whatever its length, so 40,000 values no longer grow the cursor. The cursor as a whole still grows with the number of participating stores and with the keyset position: a few hundred characters is what a small case gives, not a bound. The request that continues it still sends the same `where`.
- The limit bounds what the server processes. It does not bound what the transport reads before the server sees the call.
- A caller holding a cursor with a long argument across the upgrade starts that query again.

## References

- [ADR-0177](0177-name-the-arguments-a-cursor-does-not-match.md)
