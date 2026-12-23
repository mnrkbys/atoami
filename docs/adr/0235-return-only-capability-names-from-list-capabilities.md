# ADR-0235: Return Only Capability Names, Grouped by Prefix, from `list_capabilities` Without `capability`

- Status: Accepted
- Date: 2026-12-05
- Scope: `docs/mcp/07-tool-catalog.md`「`list_capabilities`」, `docs/mcp/02-query-contract.md`「`list_capabilities`の結果契約」, `docs/mcp/01-api-overview.md`「バージョニング」, `docs/design/14-quality-and-ops.md`「14.57」, `artifact_processor/mcp/discovery.py`, `artifact_processor/mcp/guide/overview.md`

## Context

ADR-0173 made `list_capabilities` without `capability` return a summary: each Capability with `capability`, `schema_version`, `time_field`, `evidence_derived` and `sources[]` (`source`, `coverage`, `primary`). It was sized for 76 Capabilities. Since then the MemProcFS Capabilities (ADR-0208, ADR-0215) and more Volatility and browser Capabilities have been added.

In a blind run on IR03 (2026-12-05), the summary for the case held 226 Capabilities and was 52,105 characters. Claude Code keeps a tool result of more than about 50,000 characters out of the conversation and saves it to a file. The investigator's tools could not read that file. It guessed Capability names, got `E_QUERY_CAPABILITY_NOT_FOUND` twice, and found the right names in the error's `available_capabilities`. Before this run, the largest result Claude Code had taken inline in the IR03 runs was 49,932 characters.

The summary's size was made up as follows: `sources` 27,304 characters (52%, mostly the fully qualified runner class name, repeated 228 times), names 8,156, `evidence_derived` 5,204, `schema_version` 4,972 (always `"1.0"`), `time_field` 4,862.

The user decided on 2026-12-05 that the summary returns the names only, with everything else returned only when `capability` names one, and that no filtering argument is added.

## Decision

1. **Without `capability`, `list_capabilities` returns only Capability names, grouped by prefix.** Each item is `{"prefix", "capabilities": [...]}`. `prefix` is the name up to and including its first `_` (`vol_`, `mpfs_`, `chromium_`, `event_`). The items are ordered by where each prefix first appears in the declaration order of the Capability enum, and the names within an item keep that order; a prefix whose Capabilities are declared apart (`chromium_`, `firefox_`) is still one item. Which Capabilities are listed is unchanged and the same with or without `capability`: without `case_id`, those with an enabled runner in the configuration; with `case_id`, those with a completed source in the case that has a coverage declaration. A prefix with none is left out, and a named Capability that does not qualify gives `items: []`. For IR03 the response is 6,287 characters in 22 items.
2. **`sources[]`, `time_field`, `evidence_derived` and `schema_version` are returned only when `capability` names a Capability,** together with the fields ADR-0173 already kept for that case. The item for a named Capability is unchanged.
3. **No new argument.** There is no prefix filter or detail flag.

This replaces the summary of ADR-0173 decision 1. The rest of ADR-0173 stands.

## Alternatives Considered

### Keep the summary, shortening `source` to the class name and leaving out default values

28,096 characters for IR03. Rejected: it leaves the response at about half of the client's limit. Doubling the Capabilities again would break it, and the deciding fields (`coverage`, `primary`) are needed only once a Capability has been chosen.

### A flat list of `{"capability"}` items

Keeps the item shape of the detailed response, at about 9,000 characters for IR03. Rejected: the names already carry their family in the prefix, and grouping them shows the families at a glance at a smaller size. `prefix` is derived from the name, so the server holds no grouping of its own.

### Group by the artifact type or the tool

More meaningful groups. Rejected: it needs a grouping declared for each Capability, a new place to keep in step when Capabilities are added. The prefix already names the tool or the artifact for every Capability.

### Add a prefix filter or a detail flag

Rejected by the user. Naming one Capability is the detail request, as ADR-0173 argued, and the names-only list fits without a filter.

## Consequences

### Positive

- The first call that lists Capabilities fits in any client's result with room to spare, and grows by about 30 characters per Capability.
- The names an investigator would otherwise guess are all in one small response.

### Negative

- Choosing between sources (`coverage`, `primary`) or checking for a time axis now takes one call per Capability.
- A client that read `items[].capability` or `items[].sources` from the summary must change. The detailed response is unchanged.

## Revisit When

- The names alone approach the client limit (about 1,500 Capabilities).
- Investigators often need `coverage` or `time_field` for many Capabilities before choosing.

## References

- `docs/adr/0173-shrink-discovery-responses-filter-adhoc-results-and-accept-hex-addresses.md`
- `docs/mcp/08-capability-query-profile.md`
