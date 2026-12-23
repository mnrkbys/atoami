# ADR-0164: Generalize Ad-Hoc Jobs into a Tool Catalog, and Keep Their Results Until Deleted

- Status: Accepted
- Date: 2026-11-14
- Scope: `docs/mcp/06-evidence-access.md`「アドホッククエリ」「アドホックジョブのツールカタログ」「保持と削除」「対象ツールの拡張方針」, `docs/mcp/07-tool-catalog.md`, `docs/mcp/03-error-model.md`, `docs/design/02-architecture.md`, `docs/design/03-data-model.md`, `docs/design/05-configuration.md`, `docs/design/07-job-scheduler.md`「アドホックジョブ」, `docs/design/09-result-store.md`「`adhoc/`」, `docs/design/11-entrypoints.md` 11.1, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.23・14.50

## Context

A Capability is something decided before `run`: an artifact type maps to the results wanted from it. Real investigations also go the other way. A result makes something suspicious, and the investigator wants to look deeper at exactly that thing: a process's memory, a PE dumped from it, a string found in free clusters. Two ad-hoc jobs already serve this, both tied to Volatility and `memory_dir`: `start_memory_plugin` (ADR-0084) returns rows, and `start_memory_dump` (ADR-0092) registers dumped files as a `memory_dump`. The user asked how to make such follow-up analysis a natural flow, and listed tools to run on dumped binaries (YARA, capa, Detect It Easy, FLOSS).

Four things stood in the way.

- A job's tool is fixed by the MCP tool. Each new analysis would need a new MCP tool, while `docs/mcp/07-tool-catalog.md` asks to keep the tool set small.
- A job's rows are deleted 24 hours after it ends (ADR-0084, decision 3). A result an investigator based a conclusion on, or dumped a file because of, is gone the next day.
- Nothing lists past jobs. A result can be read only by whoever still holds its `operation_id`.
- Nothing records why a job was requested. `derived_from` of a dump holds the arguments (`pid: 848`), not the row that made that process suspicious.

Two earlier decisions constrain the answer. ADR-0092 (decision 1) keeps the tool that reads apart from the tool that adds evidence, so that a client can approve them differently. `docs/mcp/06-evidence-access.md` refused a single generalized tool-running tool, so as not to create a surface that runs arbitrary commands.

## Decision

1. **A job runs a tool from a tool catalog, selected by an enumerated `tool` value.**
   - A catalog entry declares the tool name, the kind of job, the artifact types it accepts, the allowlist of arguments with their validation, the conditions to run (configured external tool, settings, prerequisites such as a current warm-up), and the limits.
   - The catalog is declared in code, next to the validation it needs, as the Volatility allowlist already was (ADR-0084, decision 5). Adding a tool adds a declaration and no MCP tool.
   - `tool` is an enumeration. No caller-supplied string selects an executable or names an option, so the catalog does not become a way to run arbitrary commands.
   - The current catalog holds the Volatility plugins of ADR-0084 and ADR-0092, under their plugin names.
2. **Two MCP tools start jobs, split by what the job leaves behind.**
   - `start_adhoc_analysis` saves rows and changes neither the case definition nor the evidence. It replaces `start_memory_plugin`.
   - `start_adhoc_derivation` registers a derived artifact. It replaces `start_memory_dump`.
   - `get_adhoc_result` replaces `get_memory_plugin_result`. The request field `plugin` becomes `tool`, and the operations are logged as `adhoc_analysis` and `adhoc_derivation`.
   - The old names are removed, with no aliases.
3. **A finished job's directory stays until it is deleted.**
   - This replaces decision 3 of ADR-0084. There is no retention setting, and `run` no longer touches job directories.
   - `delete-adhoc-job` (CLI, `--confirm`, not exposed over MCP) deletes a job directory by `operation_id`. It takes the job acceptance lock and not `run.lock`.
   - Deleting or replacing the input artifact still deletes its jobs.
   - A job that never started holds no result. Its directory is removed at the next acceptance.
   - The amount is bounded per job (`max_rows`, `max_bytes`). There is no bound on the total of a case.
   - A completed analysis job records the SHA-256 and size of its `result.jsonl`.
4. **`list_adhoc_jobs` lists the jobs of a case.**
   - It reads the job directories, newest first, and can be narrowed by host, artifact, operation, tool and state.
   - It returns no arguments, and so carries no `content_trust`.
5. **A request may name the rows it was based on, as `basis`.**
   - `basis` is up to 16 pairs of `{operation_id, row}`, each a row of a completed analysis job of the same case.
   - The server checks that the row exists and records the pairs in `job.json`, in the acceptance record and, for a derivation, in `derived_from.basis`. It does not turn them into arguments or read their content.
   - `delete-adhoc-job` refuses a job that a registered artifact's `basis` names.
6. **`query_registry_adhoc` stays a synchronous tool.**

## Alternatives Considered

- **Give derived artifact types their own Capabilities and analyze them with `run`.** Differential runs, the normalized store and the query tools would all apply. Rejected as the main answer: a Capability is still declared per type before the run, it cannot take arguments (a YARA rule, an offset), and it runs under `run.lock`, so not during a 60-minute analysis. It remains the way to make an analysis routine once it has become one.
- **Rebuild the pipeline as a graph of content-addressed objects and operations**, with a Capability as a preset recipe and differential runs as memoization. This removes the duplication between the pipeline and the jobs. Rejected for now: it replaces the 200 Capability declarations, `case.yaml`, the locks and the MCP contract, and it dissolves the distinction between evidence and what a tool said about it, which result trust and deletion rules rely on. No requirement so far needs it. The catalog, `derived_from` and `basis` introduced here would carry over.
- **One MCP tool for every job.** Rejected: it would undo decision 1 of ADR-0092.
- **Let the investigator's agent run arbitrary commands in a sandbox over read-only evidence.** The most flexible. Rejected by the user: it conflicts with the argument allowlist of ADR-0084, weakens reproducibility, and such analysis belongs to other MCP servers.
- **Classify each derived file and feed it back into analysis automatically**, as Assemblyline and Strelka do. Rejected: a file is dumped because the investigation made it suspicious (ADR-0092), and the amount would be unbounded.
- **Keep the 24-hour expiry and exempt results that something refers to.** Rejected: it adds a pinned state and reference tracking, and whether a result survives would depend on a later operation. A result that an investigator cited in a report is a basis too, without any reference the system can see.
- **Bound the total size of a case's jobs.** Rejected by the user: no value fits investigations in general.
- **Register rows as derived artifacts, with an `artifact_id`.** Rejected: rows are what a tool said about evidence, not bytes a tool reads. An entry in `case.yaml` costs about 500 bytes that every operation parses (ADR-0092), and a plugin's output has no meaningful artifact type. `operation_id` plus a row number addresses a row, and a completed result never changes.
- **Accept a normalized record as `basis`.** Deferred: a reanalysis replaces the rows, so nothing addresses a record stably.
- **Move `query_registry_adhoc` into the catalog.** Rejected: a query that takes seconds would become three calls (start, status, result).
- **Refuse to delete a job only while it is active, and let a registered `basis` dangle.** Rejected: the record of why a file was derived would point at nothing. Deleting the derived artifact first is a deliberate step.
- **Delete the artifacts whose `basis` names the job, together with the job.** Rejected: a command that deletes a result would delete evidence.

## Consequences

- An investigator can find and reread a job's rows days later, and see which row led to a derived artifact.
- The case directory grows until someone deletes jobs. `list_adhoc_jobs` shows each analysis job's size.
- The number of MCP tools goes from 20 to 21. Later tools for dumped files (YARA-X, capa, FLOSS, Detect It Easy) and further ways to take modules out of memory are catalog entries, not MCP tools (`docs/design/12-open-issues.md`).
- Clients that call `start_memory_plugin`, `get_memory_plugin_result` or `start_memory_dump` must switch to the new names and to `tool`.
- Existing cases: a job accepted under the old operation names is not recognized by the new tools. A `memory_dump` registered earlier keeps `derived_from.plugin` and its dump manifest keeps `plugin`; these are not read as `tool`. `job.json` files with `retention_hours` are kept as they are, and the field is ignored.
- A `basis` checked at acceptance can still be deleted before a long derivation job registers its artifact. The registered `basis` then names a deleted job, and `get_adhoc_result` answers `E_ADHOC_RESULT_DELETED`.

## Revisit When

- Investigators need to search job results together with normalized records.
- A tool is declared both as a Capability's Runner and as a catalog entry, and the two drift apart.
- Chains of derived artifacts become deep enough to want differential reruns of jobs.
- The major MCP clients support the Tasks extension (ADR-0084, decision 7).

## References

- [ADR-0039](0039-validate-tool-input-in-the-server-layer.md)
- [ADR-0084](0084-run-ad-hoc-volatility-plugins-as-jobs-outside-the-case-lock.md)
- [ADR-0092](0092-dump-memory-files-into-derived-artifacts-under-a-manifest-lock.md)
- [ADR-0141](0141-declare-each-capability-once.md)
- `docs/mcp/06-evidence-access.md`, `docs/mcp/07-tool-catalog.md`, `docs/design/07-job-scheduler.md`, `docs/design/12-open-issues.md`
