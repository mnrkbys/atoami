# ADR-0204: Name the Source in `_ref` by the Runner's Class Name Alone

- Status: Accepted
- Date: 2026-11-25
- Scope: `docs/mcp/02-query-contract.md`「行の参照（`_ref`）」, `docs/mcp/04-examples.md`, `docs/design/14-quality-and-ops.md`

## Context

ADR-0201 gave every row of `query_records` and `query_by_intent` a `_ref` that names the row as delimited plain text, `r1:<case>/<host>/<artifact>/<capability>/<source>/<row id>/<child id>/<generation>`. The source is the runner's full class path, the same value as the row's `_source` (`artifact_processor.runners.registry.recmd.RECmdRunner`), so about half of the 120 characters of a `_ref` is that path. The user chose not to shorten `_source` itself.

ADR-0203 ends a page at 40,000 characters. In the IR03 run after it (`ir03-guide15`, 2026-11-25), 3 of 37 paged calls ended at the bound. In rows narrowed by `fields`, the four provenance items took 57-67% of the response, `_ref` alone 29-35% (`mem_windows_pstree` with 5 fields: 96 of 100 rows fit, and reading the other 5 took a second call). The investigator used no `_ref` in that run; `input_ref` was used once, in its registry form. ADR-0203 recorded shortening `_ref` as an alternative to decide on after measuring it.

The 31 declared sources (the runners of `SOURCE_COVERAGE`, chapter 08) have full names of 60 characters on average; the last component of each, the class name, averages 16 and no two are the same.

## Decision

1. **`_ref` names a declared source by the last component of its class path** (`RECmdRunner`), and its prefix becomes `r2:`: `r2:<case>/<host>/<artifact>/<capability>/<source>/<row id>/<child id or ->/<generation>`. A source the capability does not declare, which a store still holds when its rows were kept after the runner was retired (ADR-0058), is written in full, as `_source` is. A class name has no `.` and a full name has, so the component says which it is. The other components and their escaping are unchanged. A `_ref` of a declared source is about 45 characters shorter (about 80 in all).
2. **Resolving a `_ref` maps a class name back to the full source** among the sources declared for its capability; a class name none of them has is `E_ADHOC_REF_INVALID` with `reason: not_found`, as for a row that does not exist. A component with a `.` is read as the source itself (`not_found` if the store holds no such row). A declared source written in full is not what the server writes and is `undecodable`. Everything after resolution (the store, the access log, `job.json`, `metadata.derived_from`) keeps the full source, as before.
3. **No two declared sources share a class name.** The server checks it when it builds the map and refuses to start otherwise, and a test checks it, so a runner added with a clashing name is caught before release. Uniqueness across all sources, not only within a capability, keeps one name meaning one runner.
4. **An `r1:` `_ref` is undecodable.** The format is not released, so no older form is read; a caller queries again for a new `_ref`.
5. **`_source`, `_host_id` and `_artifact_id` stay on every row, unchanged,** and `_ref` stays opaque to callers.

## Alternatives Considered

- **Also shorten `_source` to the class name (B).** It would save about as much again on every row, but `_source` is the value of the `source` argument, `list_capabilities`' `sources[]`, `incomplete_sources[]`, summaries and the stores' own column, and it reverses the user's choice in ADR-0201. Kept for when this is not enough.
- **Drop `_source`, `_host_id` and `_artifact_id` from rows, since `_ref` holds them.** About 32% of a narrow row, but callers would have to parse `_ref`, which the contract makes opaque; rows of one page can differ in host, artifact and source; those values are passed to later calls (`mft_entries` per volume, `cyberchef.bake`'s `artifact_id`, evtx_dump after Hayabusa); and with this decision `_ref` no longer holds the full source. Alternatives that keep the information (a page-level provenance table with an index per row, or leaving out values the request pins) change the row's shape and were left for a later run to justify. The user chose this decision alone.
- **Leave the case, host and artifact out of `_ref`.** About 28 more characters, but `_ref` would no longer say where the row is, and resolving it would depend on more of the request.
- **Resolve every class name against the sources the store holds**, so that a retired source would also be written short. It needs a read of the store to decode, and a retired runner can share its class name with a declared one (a runner moved to another module), which would make the name ambiguous; writing an undeclared source in full avoids both, and such rows are rare.
- **A numbered alias per source.** Shorter still, but a table to maintain and a name a reader cannot recognize; the class name is short enough and already unique.

## Consequences

- A `_ref` costs about 45 fewer characters on every row: about 11% of a narrow row, 7% of a wide one. The `mem_windows_pstree` page of `ir03-guide15` would fit 100 rows.
- A runner's class name becomes part of the `_ref` format: renaming a runner class changes the `_ref`s it gets (as renaming its full path already changed them), and a new runner must not reuse a class name.
- `_ref`s returned before the change are refused as undecodable.

## Revisit When

- A later run still shows pages ending at the bound often enough to add calls, or provenance dominating the tokens the investigator reads (then B, or a page-level provenance table).

## References

- [ADR-0201](0201-refer-to-a-result-value-as-a-file-tools-input-and-derive-from-extracted-files.md): `_ref` on every row.
- [ADR-0203](0203-end-a-query-page-at-a-response-size-bound.md): ending a page at a bound on the response's size.
