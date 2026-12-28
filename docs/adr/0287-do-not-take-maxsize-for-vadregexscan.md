# ADR-0287: Do Not Take `maxsize` for `VadRegExScan`

- Status: Accepted
- Date: 2026-12-28
- Scope: `docs/mcp/06-evidence-access.md`「Volatilityのアドホック実行」, `docs/design/14-quality-and-ops.md` TDN-008

## Context

The ad-hoc allow-list let a caller give `windows.vadregexscan.VadRegExScan` a `maxsize` of 1 to 4096. Volatility 3 2.28.2 declares the option but reads the module constant (128) instead, so whatever is asked, it rereads 128 bytes at the match offset and returns the part the pattern matches there, or all 128 bytes when it does not match (a longer match, a lookbehind) (checked on a public sample with `maxsize` 4096; upstream PR #2057 is open). A caller who gave it would believe a longer match had been returned whole.

## Decision

`maxsize` is not an argument of the plugin. It is rejected like any other unknown argument. The argument's description says what the hexadecimal value holds within those 128 bytes, and how to read further.

## Alternatives Considered

### A. Read the longer range ourselves

Rejected. The runners return the tool's output as it is.

### B. Keep the argument and say it has no effect

Rejected. An argument with no effect invites the mistake; `VadYaraScan`'s `max_size` was removed for the same reason.

## Consequences

A request that gives `maxsize` now fails. Nothing it asked for was applied before.

## Revisit When

Volatility reads `maxsize` (PR #2057).

## References

- `docs/design/12-open-issues.md`「Volatilityの固定を更新するときに確かめること」
