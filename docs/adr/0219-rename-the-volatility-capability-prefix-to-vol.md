# ADR-0219: Rename the Volatility Capability Prefix from `mem_` to `vol_`

- Status: Accepted
- Date: 2026-11-28
- Scope: `docs/design/10-normalized-schema.md` 10.1「Capabilityの単位と名前」 and every capability name in `docs/design/`, `docs/mcp/` and the investigation guide; `artifact_processor/vocabulary.py`, `artifact_processor/runners/memory/catalog/`, `config/config.yaml`, `config/mcp.yaml`

## Context

ADR-0066 named the capabilities of the Volatility plugin catalog `mem_<os>_<module path>`. The prefix kept them apart from disk capabilities with similar subjects. Since then ADR-0208 added a second set of memory capabilities, read from the same images by MemProcFS and named `mpfs_*` after the tool. `mem_` now reads as "everything about memory", while it only covers what Volatility wrote.

This ADR replaces the prefix in ADR-0066's naming rule. The rest of ADR-0066 stands.

## Decision

The user decided the following (2026-11-28).

1. The prefix is `vol_`: `mem_windows_processes` becomes `vol_windows_processes`.
2. Memory capabilities that do not belong to one tool's catalog, such as `binary_strings`, keep their names.
3. The OS part stays (`vol_windows_…`, `vol_linux_…`), since Linux images are to be analyzed later.
4. There are no aliases and no migration layer. Existing cases are rebuilt.

Only names change. The rest of the naming rule, the columns, the schema patterns and the runner behave as before. Identifiers that are not capability names, such as the parent table `mem_rows` and its `mem_row_id`, keep their names.

## Alternatives Considered

### A. Keep `mem_`

Rejected. A reader cannot tell from the name which engine produced the rows, although comparing the two engines' rows is how the guide has them read.

### B. Drop the OS part, as `mpfs_*` has none

Rejected. Volatility's plugins are separate per OS and a Linux catalog would need the distinction.

### C. Accept the old names as aliases

Rejected. The project has no released users to carry over, and an alias would be a second name for every capability in configuration, queries and stores.

## Consequences

- A `config.yaml` or `mcp.yaml` that still lists `mem_*` names is rejected as naming unknown capabilities.
- Stores are named after capabilities, so the results of an existing case are not read under the new names. The case is analyzed again from a new case.
- `vol_` is also the prefix 10.1「列の変換規則」 gives a column that collides with a reserved one (`vol_action`). Capability names and column names are separate namespaces, so the two do not conflict.

## Revisit When

- A capability is produced by Volatility and another engine together, so that a tool name no longer describes it.

## References

- ADR-0066: [Drive Volatility Plugins Through One Catalog-Driven Runner](0066-drive-volatility-plugins-through-one-catalog-driven-runner.md)
- ADR-0208: [Analyze Memory with MemProcFS's Forensic Mode as One Capability per CSV, Run in Its Own venv](0208-analyze-memory-with-memprocfs-forensic-mode.md)
