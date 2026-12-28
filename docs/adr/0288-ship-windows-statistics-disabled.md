# ADR-0288: Ship `vol_windows_statistics` Disabled

- Status: Accepted
- Date: 2026-12-28
- Scope: `config/config.yaml`, `docs/design/05-configuration.md`「Memory系Capabilityの設定」

## Context

`windows.statistics` of Volatility 3 2.28.2 counts the kernel's valid, swapped and invalid pages. On each step it asks the layer for a mapping of 2^65 bytes, builds the whole list and uses the first entry. Any unmapped page further on raises, so the current page is counted as invalid: on two public samples the counts of valid pages were 0. On one of them the plugin took 460 to 569 seconds (with or without the page file, the same output), and 17 of the 21 minutes of the README's measured example. Upstream has the cause (issue #2065) and an unmerged fix (PR #2073). Nothing in AtoAmi (guides, skill, MCP tools, other capabilities) reads the result.

## Decision

The shipped configuration sets `enabled: false` for `vol_windows_statistics`, as for the three mftscan capabilities. It stays in the catalog; an operator who wants it enables it.

## Alternatives Considered

### A. A shorter time limit

Rejected. The time is still spent, a failed task is left, and a result that does arrive is wrong.

### B. Replace the plugin with our own

Rejected. No use for the numbers is known.

## Consequences

A `run` or `reanalyze` of an existing case that uses a configuration with it off removes the stored result of this capability for the artifacts in scope, as for any runner that is no longer enabled (`--keep-orphan-sources <reason>` keeps it).

## Revisit When

A Volatility release contains the fix for issue #2065 and the counts are needed.

## References

- https://github.com/volatilityfoundation/volatility3/issues/2065
