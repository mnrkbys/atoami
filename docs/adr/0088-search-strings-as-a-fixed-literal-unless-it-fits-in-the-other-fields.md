# ADR-0088: Search Strings as a Fixed Literal Unless the Pattern Fits in the Other Fields

- Status: Accepted
- Date: 2026-10-23
- Scope: `docs/mcp/02-query-contract.md`「`search_strings`の契約」, `docs/design/14-quality-and-ops.md` 14.24

## Context

ADR-0087 decision 3 had `search_strings` run ripgrep with one line-anchored expression, `^[0-9]{20}\t<encoding>\t.*<escaped pattern>` with `-i`, so that a hit is always in the string field and never in the offset or the encoding. This ADR replaces that part of decision 3; the rest of ADR-0087 stands.

The acceptance run on Snapshot38 (BST-020; TSV 3.58 GiB, page cache warm) found the GUID in 7.9 s through the tool. ripgrep alone, on the same files:

| Invocation | Time | Hits for the GUID |
| --- | --- | --- |
| anchored expression with `-i` (ADR-0087) | 6.2–6.6 s | 10 |
| anchored expression, case-insensitive only on the literal (`(?i:…)`) | 6.2 s | 10 |
| anchored expression without `-i` | 0.17 s | 10 |
| fixed literal, `-F -i` | 0.21–0.44 s | 10 |

Case-insensitive matching inside a regular expression keeps ripgrep from narrowing lines by a literal first, so it runs the whole expression over every line. A fixed literal with `-i` keeps the fast path.

The two forms gave the same hits for every pattern tried (the GUID, `wudfhost`, `PowerShell`: 10, 150 and 12,817) except those that can occur inside the other two fields: `ascii` (4,537 against 94,838,358) and `0000123` (27 against 234,726).

## Decision

1. **A pattern is searched as a fixed literal (`-F -i`) unless it can occur inside the offset or the encoding field.** The pattern cannot contain a tab, so a match cannot cross a field boundary; if it cannot fit inside the offset (20 ASCII digits) or the encoding (`ASCII` or `UTF16LE`), every match is in the string field.
2. **A pattern that can occur inside those fields uses the anchored expression of ADR-0087.** It can when it consists of ASCII digits only, or when ripgrep itself finds it in the two encoding names with `-F -i`, so that case folding is decided by the same engine as the search. Such patterns are slow (about 6 s for Snapshot38) but rare.
3. **With the fixed literal, the `encoding` filter is applied by the server** to the lines ripgrep returns, from the line's encoding field.

## Alternatives Considered

### A. Keep the anchored expression for every pattern

Correct but about 30 times slower for every search, which is the cost the TSV approach was chosen to keep small (ADR-0087).

### B. Fixed literal for every pattern, filtering out matches outside the string field on the server

Fast, but the server would have to decide where ripgrep's case-insensitive match lay, which is ADR-0087's alternative D: the server's case folding would have to reproduce ripgrep's. Taking the slow path only where a wrong field can match keeps ripgrep the only judge of a match.

## Consequences

- Typical searches of a Snapshot38-sized TSV take well under a second from cache.
- A digits-only pattern, or one inside `ascii` / `utf16le`, takes the slow path; a 32 GB image would take about 20–30 s for it, near the 30 s default timeout.

## Revisit When

- ripgrep keeps its literal prefilter for case-insensitive expressions.
- Another field is added to the TSV.

## References

- ADR-0087 (its decision 3 is replaced by this ADR for how ripgrep is called; the rest stands)
