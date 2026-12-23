# ADR-0178: Return the Derived Artifacts an Operation Produced as `derived_artifact_ids`, for Extraction Too

- Status: Accepted
- Date: 2026-11-18
- Scope: `docs/mcp/07-tool-catalog.md`「`get_operation_status`」「`list_adhoc_jobs`」「`start_extraction`」「`start_adhoc_derivation`」「証拠由来の値を返すツール」, `docs/mcp/06-evidence-access.md`「Volatilityによるファイルのダンプ」「ファイルの範囲の切り出し」, `docs/design/14-quality-and-ops.md` OPS-028・MDP-004・MDP-005・CRV-005・AJC-008

## Context

`get_operation_status` returns one result model for every kind of operation. ADR-0092 added `dump_artifact_id` to it when the memory dump job came in: the `artifact_id` of the `derived_files` the job registered, `null` for every other operation. Extraction also registers derived artifacts, and its finish record already lists them (`details.derived_artifact_ids`), but the tool never returned them.

In GUIDE-006 an agent extracted one file with `start_extraction`'s `paths`, read `completed` with `dump_artifact_id: null`, and had to find where the file went with `list_artifacts` (it had been added to the existing `file_collection-001`). The field whose name looked like the answer was `null` because it belonged to a different operation.

## Decision

Replace `dump_artifact_id` in `get_operation_status` and `list_adhoc_jobs` with `derived_artifact_ids`: an array of the `artifact_id`s the operation registered or added files to, on `completed`.

- `extract`: the finish record's `details.derived_artifact_ids` (one per derived artifact the run created or added files to; a `paths` extraction into an existing `file_collection` lists that one).
- `adhoc_derivation`: the one `derived_files` it registered, or an empty array when it completed without writing a file.
- `null` for `run`, `reanalyze` and `adhoc_analysis`, and for any state other than `completed`.

`start_extraction`'s description says to read it. The names in the job directory and the operations log (`dump_artifact_id` in `job.json` and in the finish record's `details`) stay; they are not seen through MCP.

## Alternatives Considered

- **Add an extraction-only `derived_artifact_ids` and keep `dump_artifact_id`.** The smallest change, but it would leave two operation-specific fields for the same fact side by side, each `null` for the other operation, which is the confusion the agent ran into.
- **Nest each operation's own result under a `result` object.** It would stop operation-specific fields from piling up on the shared model, but it splits the output schema by operation for a single fact that every producing operation shares.

## Consequences

- The field changes name and type (a string to an array). There is no compatibility alias.
- One name answers "where are the files now" after either kind of operation, and `list_adhoc_jobs` agrees with `get_operation_status`.

## Revisit When

- Another operation-specific field is needed on `get_operation_status`; that is the point to reconsider a per-operation result.

## References

- ADR-0092
- ADR-0168
