# ADR-0168: Carve a Byte Range out of a File into a Derived Artifact, and Rename `memory_dump` to `derived_files`

- Status: Accepted
- Date: 2026-11-15
- Scope: `docs/mcp/06-evidence-access.md`「ファイルの範囲の切り出し」「昇格」「ダンプ由来（`dump`）」「対象とするプラグインと引数」, `docs/mcp/07-tool-catalog.md`, `docs/design/02-architecture.md`, `docs/design/03-data-model.md` 3.1.10, `docs/design/04-case-artifact-management.md` 4.8, `docs/design/05-configuration.md`, `docs/design/07-job-scheduler.md`「アドホックジョブ」, `docs/design/09-result-store.md`「`dumped/`」, `docs/design/11-entrypoints.md` 11.1, `docs/design/12-open-issues.md`, `docs/design/13-artifact-id-numbering.md`, `docs/design/14-quality-and-ops.md` 14.54

## Context

ADR-0166 lets an investigator find PE headers in process memory and dump the region that holds one. About half of the suspicious headers found in the images checked for it lie in the middle of a region, after a loader stub. The region dump contains such a module, but a tool that expects a file starting with `MZ` cannot read it. ADR-0166 and ADR-0167 both deferred the remedy, carving, because its input is a file of an existing derived artifact, and the only derived type that a job can register, `memory_dump` (ADR-0092), is defined as files dumped from a `memory_dir` and stored under `dumped/<memory_dir_id>/`.

The user had decided earlier that derivation should have one general type without a Runner, that a derived artifact may be the input of another derivation, and that deleting an artifact deletes everything derived from it. The user also asked whether the design would extend to carving from files extracted from a disk image and from a `file_collection`.

Two facts shaped the answer.

- A `memory_dump` never changes after it is registered. A file extracted from a disk image can be replaced or removed by `extract` (a reapplied profile, `--force`, `--drop-path`, `--drop-adhoc`) and by `prune-extracted`. ADR-0167 needed an exclusion rule for each of these only to read such a file; an artifact derived from one would also need a rule for what happens to it afterwards.
- A `file_collection` arises in two ways: registered directly with `add-artifact`, or created by `extract --path`. Only the first kind changes solely through `replace-artifact`.

The length to carve is not in a `pe_headers` row for a module left in the layout of the file. `SizeOfImage` is its size once mapped, which is larger.

## Decision

1. **`memory_dump` is renamed to `derived_files`, the one type that an ad-hoc derivation job registers.** What it was derived from and how is in `derived_from`, not in the type. There is no alias: a case whose `case.yaml` holds a `memory_dump` is rejected as having an unknown type.
2. **A `derived_files` is stored under `dumped/<input artifact id>/`**, where the input is the artifact `derived_from.artifact_id` names, whatever its type. The directory name, the dump manifest, `dump_artifact_id`, `dump_failures`, the `dump` object of `list_evidence_files` and the `E_ADHOC_DUMP_*` codes keep their names.
3. **Derivations chain, and deletion follows the chain.** A `derived_files` may be the input of another. Deleting or replacing an artifact deletes every `derived_files` reachable from it through `derived_from.artifact_id`, with their manifests, integrity tables and jobs, and is refused while a job on any of them is active.
4. **`carve.range` is a derivation tool that copies `length` bytes at `offset` of one file**, named by `artifact_id` and `path` as in ADR-0167. Both arguments are required, and a range that passes the end of the file is refused at acceptance. It does not interpret the content. It runs no external tool, has no timeout, and is counted with the file-targeted analysis jobs.
5. **Its input is a `derived_files` or a directly registered `file_collection`.** An artifact created by `extract`, including a `file_collection` from `extract --path`, is refused.
6. **`pe_headers` gains `file_layout_size`**: the largest `PointerToRawData + SizeOfRawData` of the sections that have content. An investigator takes `offset` from `header_offset`, and `length` from `file_layout_size` or `size_of_image` according to `layout`.
7. **`derived_from` records `path` for a file-targeted derivation**, and `list_evidence_files` returns it with the SHA-256 of the input file. `list_artifacts` does not return it, because a file name can come from evidence.

## Alternatives Considered

- **Keep `memory_dump` and accept only its files as input.** The smallest change, and existing cases would keep working, since every chain would still start at a `memory_dir`. Rejected by the user: carving from a `file_collection` is wanted now, and from extracted files later, and a rename is cheapest while one test case holds the old type.
- **Add a second general type beside `memory_dump`.** No existing case breaks. Rejected: two types would both mean "files a job wrote, with no Runner", and a rule would have to say which one a job registers.
- **Rename the directory, the manifest and the `dump` fields as well** (`derived/`, `derivation_artifact_id`). The names would match the type. Rejected: it changes five published names of the MCP contract and a reserved artifact id for no new behaviour. Carving is a dump of a byte range, and the names still describe it.
- **Store a derived artifact under its root artifact**, so that deleting the root removes one directory. Rejected: the artifact a job read is known without walking the chain, and it is the rule `dumped/<memory_dir_id>/` already followed. A deletion has to follow the chain through `case.yaml` either way, to remove the definitions.
- **Accept files extracted from a disk image now.** The type and the layout already allow it. Deferred: each of the five operations that can replace or remove the input needs a decision on whether to delete, keep or refuse for the artifacts carved from it (`docs/design/12-open-issues.md`).
- **Let the carve tool read the PE header and decide the length itself.** One argument less. Rejected: the tool would interpret content and hold a second copy of the layout test, and it could not carve anything that is not a PE.
- **Make `length` optional, to the end of the file.** Rejected for now: a carved PE would carry the rest of the region, and the size of the file is in `list_evidence_files` for a caller who wants that.
- **Truncate a range that passes the end of the file.** Rejected: the registered artifact would not be the range the request and its `basis` name.
- **Give a file job an offset instead of carving** (ADR-0167, deferred there). No new artifact. Rejected: every file tool would need the option, and `read_evidence_file` and later tools that expect a whole file would still not read the module.

## Consequences

- An investigator can go from a `pe_headers` row to a file that starts with `MZ` in two derivations (`vadinfo`, then `carve.range`), and run the file tools on it.
- A case with a registered `memory_dump` cannot be opened. Its dumps have to be deleted with the previous version first, or the case recreated.
- Clients that filter `list_artifacts` by `type: memory_dump` must use `derived_files`.
- `delete-artifact` and `replace-artifact` can now remove artifacts several steps away from their target. The dry run lists all of them.
- A carved file doubles the bytes it covers on the case disk. The amount is bounded per job by `mcp.adhoc.carve.max_bytes`, not per case.
- `file_layout_size` ends at the last section. A certificate or other data appended after it is not included unless the caller asks for a larger length.
- The `tool` enumeration of `start_adhoc_derivation` has five values, and the tool gains an optional `path` input.

## Revisit When

- An investigation needs to carve from a file extracted from a disk image.
- Formats other than PE are carved often enough to want a tool that reports their length.
- A further tool derives files from files, and the names kept in Decision 2 no longer describe what it does.

## References

- [ADR-0041](0041-narrow-evidence-read-verification-to-the-file-read.md)
- [ADR-0092](0092-dump-memory-files-into-derived-artifacts-under-a-manifest-lock.md)
- [ADR-0164](0164-generalize-ad-hoc-jobs-into-a-tool-catalog-and-keep-their-results.md)
- [ADR-0166](0166-find-pe-headers-in-process-memory-with-our-own-plugin.md)
- [ADR-0167](0167-run-analysis-tools-on-one-file-of-an-artifact-starting-with-yara-x.md)
- `docs/mcp/06-evidence-access.md`, `docs/design/04-case-artifact-management.md`, `docs/design/12-open-issues.md`
