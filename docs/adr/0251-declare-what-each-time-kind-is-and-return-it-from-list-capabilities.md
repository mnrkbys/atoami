# ADR-0251: Declare What Each `time_kind` Is, and Return It from `list_capabilities`

- Status: Accepted
- Date: 2026-12-12
- Scope: `docs/mcp/08-capability-query-profile.md`「`time_kinds`」, `docs/mcp/02-query-contract.md`「`list_capabilities`の結果契約」, `docs/mcp/07-tool-catalog.md`「`list_capabilities`」, `docs/design/10-normalized-schema.md`「プラグインが書く時刻」

## Context

A pattern-B capability returns one row per time of a record, and `time_kind` says which time (ADR-0073, ADR-0082, ADR-0187). The value is the source's column or field name in snake case, so it says little about what the time is. In `registry_entries` the ShimCache's `modified_time` is the modification time of the cached file and not an execution time; the many `timestamp` kinds are a plugin's own time; `last_executed` of UserAssist is the last run only. A reader who selects rows by `time_kind` with `from` and `to` can take any of them for an event time. In ir05-chat3 an investigator could not tell from the tools which kinds exist for a `sub_category`, or what they mean.

What exists was readable only from `plugin_times.py` and the design tables. `list_capabilities` returned `time_field` and the columns and no `time_kind` at all. `time_kind` is a `summarizable_field`, so the kinds a case actually holds can be read with `summarize_records`, but never what they are.

## Decision

1. **Every capability that writes a `time_kind` declares the kinds it can write, each with a one-line meaning.** The meaning says what the field is and not how to judge it. `registry_entries` declares them per RECmd plugin in `runners/registry/plugin_time_meanings.py`, with the same keys as `PLUGIN_TIME_FIELDS` (`plugin_times.py` is not reshaped), plus the key's own `LastWriteTimestamp`. The other hand-written capabilities (Prefetch, LNK, Jump Lists, ShellBags, Amcache, UAL, SRUM) declare them in `runners/time_kind_meanings.py`.
2. **`list_capabilities` with `capability` returns `time_kinds[]`**: `time_kind`, `meaning`, `scope` and `note`. `scope` is the RECmd plugin for `registry_entries` and null elsewhere. A capability with no `time_kind` returns an empty list.
3. **A kind without a declared meaning is listed, with `meaning` null and a `note`** saying that the meaning is not declared and the name must not be read as the kind of event. This holds for the registry plugin times whose source was not checked (the plugins' own `Timestamp`, except `DeviceClasses`, whose value was compared with the device subkey's last write in a hive; and `SCSI`'s `InitialTimestamp`), and for the capabilities built from catalogs (Volatility, MemProcFS and the browsers, 63 of the 79 pattern-B capabilities). The catalogs' kinds are read from their time columns, so the list is complete by construction; their meanings are declared later by giving the catalog a description per time column.
4. **The registry entry is keyed by the plugin, not by `sub_category`.** `registry_items` stores no plugin, `sub_category` is RECmd's `Description` of the batch line, and the repository holds no pairing of the two. The meaning begins with the artifact's usual name. What a case holds is read from the data with `summarize_records` over `sub_category` and `time_kind`; the declaration is what a plugin can write, the summary what the case has.
5. **The tables of docs/mcp/08 are generated from the declarations**, and a test (CQP-019) holds the chapter to them and holds each declared set to the runner's own list of kinds.

## Alternatives Considered

### A. Put the meanings in the guide only

Rejected. The guide is the second place to fix an investigator's reading; the tool is the first. A meaning that is a plain fact about a field belongs in what the tool returns, where a client without the guide still gets it.

### B. Add the meaning to every row

Rejected. A row would carry text that repeats per row and grows every response; the declaration is one list per capability.

### C. Key the registry meanings by `sub_category`

Not possible now. The pairing of plugin and `Description` is not in the repository (`DFIRBatch.reb` does not name plugins), and a mapping guessed from one case would be wrong for another batch. If the plugin is later stored with the row, the entry can name `sub_category` too.

### D. Declare the catalog families in the same change

Deferred. About 210 kinds, whose meanings are Volatility and browser column semantics, need a source of truth per column (a catalog key) and a reviewer who knows them; an unchecked text is worse than a stated gap.

## Consequences

### Positive

- A client sees what a `time_kind` is before it filters by one, and sees that a kind has no declared meaning rather than assuming it is an event time.
- The declarations are tested against the runners' own lists, so a new kind cannot be added without a meaning (or an explicit undeclared entry).

### Negative

- 63 pattern-B capabilities, and 10 registry plugin times, still return `meaning` null until their catalogs are described or their sources are checked.
- The registry `scope` is the plugin; a reader maps it to a `sub_category` by the artifact name in the meaning and by the data.

## Revisit When

`registry_items` stores the plugin (or the batch line's `Description` is paired with it in the repository), or a catalog gains a description per time column.

## References

- `docs/adr/0073-make-every-event-time-of-a-srum-or-ual-row-a-child-row.md`
- `docs/adr/0082-make-every-time-of-a-multi-time-row-a-child-row.md`
- `docs/adr/0187-return-pattern-b-time-columns-always-and-make-registry-entries-pattern-b.md`
- `docs/adr/0235-return-only-capability-names-from-list-capabilities.md`
