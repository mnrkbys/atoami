# ADR-0084: Run Ad-Hoc Volatility Plugins as Jobs Outside the Case Lock

- Status: Accepted
- Date: 2026-10-21
- Scope: `docs/mcp/06-evidence-access.md`「Volatilityのアドホック実行」, `docs/mcp/07-tool-catalog.md`, `docs/mcp/03-error-model.md`, `docs/mcp/05-open-issues.md`, `docs/design/03-data-model.md` 3.6・3.7, `docs/design/05-configuration.md`, `docs/design/07-job-scheduler.md`「アドホックジョブ」, `docs/design/09-result-store.md`, `docs/design/11-entrypoints.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`

## Context

The plugin catalog (ADR-0066) turns every Volatility plugin that takes no argument and writes no file into a Capability. Some plugins are left out:

- Plugins that need an argument: `pe_symbols`, `strings`, `vadregexscan`, `vadyarascan`.
- Plugins that write files: `dumpfiles`, `pedump`, and `memmap` with `--dump`.
- `windows.memmap.Memmap` without `pid`: on the reference image it printed 14.99 million rows (1.2 GB) in 1,055 seconds, and no row says which process it belongs to.
- The three `windows.mftscan` plugins. They are in the catalog but disabled in the bundled config, because each one takes 480–935 seconds on the reference image.

The user decided that these should run as MCP ad-hoc queries rather than as Capabilities (`docs/mcp/05-open-issues.md`, first layer of 「`memory_dir`に対するアドホッククエリ」). This ADR covers the plugins that write no file. The user put file-writing plugins in a later task: their output would be a persistent derived artifact, which is an extract-like state change rather than a reference.

The only ad-hoc query today is `query_registry_adhoc`. It is synchronous, with a 120-second timeout. A Volatility plugin over an 8–32 GB image takes minutes, and `memmap` output for one process can run to tens of thousands of rows.

MCP has an official answer to long tool calls: the Tasks extension (`io.modelcontextprotocol/tasks`). It was an experimental core feature in 2025-11-25 and became an official extension in 2026-07-28. As of October 2026, neither Codex (openai/codex#48617, open) nor Claude Code supports it as a client. ChatGPT, Cursor and OpenCode do not either. The official Python SDK does not implement it; the installed `mcp` 2.2.0 has only the 2025-11-25 experimental types.

## Decision

1. **An ad-hoc Volatility run is an asynchronous job.**
   - `start_memory_plugin` checks the request, records `operation_accepted`, starts a detached worker, and returns an `operation_id`.
   - The caller follows the job with `get_operation_status` and stops it with `cancel_analysis`, the same handle and tools as `start_analysis`.
   - `get_memory_plugin_result` pages through the rows once the job has completed.
2. **The job does not take the case execution lock (`run.lock`).**
   - It runs alongside analysis, extraction and other jobs.
   - Each job holds an OS lock on its own `adhoc/<operation_id>/job.lock` for as long as its worker lives. A held lock means `running`. The OS releases it when the worker dies, so a job never leaves a stale lock behind.
   - Up to `mcp.adhoc.memory.max_concurrent` jobs run per case.
   - Acceptance, a worker's start, and the checks of deleting operations are serialized by a short OS lock, `adhoc/accept.lock`. Acceptance validates the target there and checks that no deleting operation holds `run.lock`. A deleting operation checks for jobs there while it holds `run.lock`.
   - A worker must start within 60 seconds of acceptance or not at all. A pending job past that deadline is final, so a deleting operation can expire it without racing a late worker.
   - `delete-artifact`, `replace-artifact`, `delete-host` and `delete-case` refuse while a job on their target is active, and remove its results otherwise.
3. **Results are kept on disk for a limited time.**
   - This is the one exception to 「アドホッククエリは永続化しない」. The rows go to `<case>/adhoc/<operation_id>/`, never to `normalized.sqlite` and never to `case.yaml`.
   - Results older than `mcp.adhoc.memory.retention_hours` (24 hours by default) are removed when the next job is accepted and when `run`/`reanalyze` starts.
4. **The job runs only against a `memory_dir` whose analysis warm-up is current.**
   - This gives the job the same symbols and page-file order (ADR-0077) as the analysis.
   - It also keeps a job from racing the analysis's Volatility tasks through a cold symbol cache.
   - The job never runs the warm-up itself.
5. **Plugins and arguments come from a hand-written allowlist.**
   - The MCP server does not introspect `get_requirements()` at run time: Volatility lives in a separate venv. A test checks the allowlist against `get_requirements()` instead.
   - URI arguments (`yara_file`, `strings_file`, …) are never exposed, because they would read any path or URL. `strings` takes a list of offsets and strings, which the worker writes to a temporary strings file.
   - A YARA rule may not use `include`.
   - Every value is passed as one `--name=value` element, so a value that starts with `-` cannot become an option.
6. **Rows use the catalog's type rules without the catalog.**
   - The columns come from the `typedjsonl` header line, and each value is converted by the same type rules (10.1節).
   - No `columns.json` entry is needed, because an ad-hoc plugin's columns do not feed a schema.
7. **MCP Tasks is left for later.** When the major clients and the Python SDK support the extension, the same job can also be returned as a task handle (05章).

## Alternatives Considered

- **A synchronous call with a long timeout**, as `query_registry_adhoc` does. This is the smallest implementation. The user rejected it: the client is blocked for minutes, and the result would still be cut at `max_rows` instead of paged.
- **Native MCP Tasks only.** This is the protocol's own answer. It is not usable with Codex or Claude Code today, and the Python SDK lacks it.
- **Run the job under `run.lock`**, as a new case operation with `write_hosts: []`. The worker, `get_operation_status`, `cancel_analysis` and the operation log would be reused almost unchanged. The user rejected it: a job could not run during a 60-minute analysis, and a 15-minute `mftscan` would block `run`, `extract` and `add-artifact`.
- **Introspect `get_requirements()` when the server starts.** This keeps no table by hand, as 05章 suggested. It would mean starting the Volatility interpreter from the server, and the tool's input schema would change with the installed Volatility. A static allowlist checked by a test keeps `tools/list` stable.
- **Keep results until they are deleted explicitly.** The user chose expiry, so that the case directory does not grow without anyone deciding to keep it.
- **Run the warm-up from the job when it is missing.** That would make the job write the analysis's `_volatility/` state from outside the scheduler. Requiring a completed analysis is simpler.

## Consequences

- MCP gains two tools, `start_memory_plugin` and `get_memory_plugin_result`, for 19 in all.
- `get_operation_status` and `cancel_analysis` gain an operation, `memory_plugin`, whose running state comes from the job lock rather than from `run.lock`.
- The operation log gains `memory_plugin_start` and `memory_plugin_finish`. The access log gains `adhoc_result`, written when rows are returned.
- Deleting or replacing a memory artifact can now be refused because of a running job.
- `dumpfiles`, `pedump` and `memmap --dump` remain out of scope.

## Revisit When

- Codex, Claude Code and the Python SDK support the Tasks extension.
- File-writing plugins are designed. Their output may be promoted from a job directory to a derived artifact.
- Users need a plugin or argument that is not on the allowlist.

## References

- ADR-0016, ADR-0041, ADR-0066, ADR-0077, ADR-0079, ADR-0081
- MCP 2025-11-25 Tasks: https://modelcontextprotocol.io/specification/2025-11-25/basic/utilities/tasks
- openai/codex#48617: https://github.com/openai/codex/issues/48617
