# ADR-0050: Warn on Query Sources Whose Last Run Did Not Complete

- Status: Accepted
- Date: 2026-10-13
- Scope: `docs/mcp/02-query-contract.md`「最後の実行が完了していないソース」, `docs/mcp/03-error-model.md`「警告コード」, `docs/mcp/07-tool-catalog.md`「取得系ツール」, `docs/design/09-result-store.md`「\_meta.jsonスキーマ」, `artifact_processor/mcp/read_scope.py`, `query_records.py`, `query_by_intent.py`, `summarize_records.py`

## Context

`fix/cancel-partial-results` made a Runner that started and then ended canceled, failed or without recording an end leave `_meta.json.runners[].status` as `canceled`, `failed` or `running` instead of an earlier `completed` (chapter 07「部分出力の扱い」). The next differential run therefore runs it again.

The MCP read tools do not look at that status. `participating_stores` finds a store by the existence of `normalized.sqlite`, and the generation fingerprint only needs `_meta.json` to change. A query over a source whose last run did not complete therefore returns its rows without a note. Those rows are the last committed ones, or none. A Runner replaces its own `_source` rows in one transaction at the end of a run, so no partial set is ever stored; the committed rows are normally those of the previous completed run, but a run that fails after its transaction (the JSON export, or the `_meta.json` sync) leaves its own rows under a status that is not `completed`. None of them can be taken as a completed result, and the current `raw/` output need not match them. Chapter 07 says a store written before completion is not a canonical artifact; a reader that gets a count of zero from a canceled run reads it as "nothing was found".

The user decided on 2026-10-13 to return the rows and warn (alternative B below), to include `failed`, and to record the decision as an ADR.

## Decision

**`query_records`, `query_by_intent` and `summarize_records` return `W_QUERY_SOURCE_NOT_COMPLETED` in `warnings[]` and name the sources in a top-level `incomplete_sources[]`, and still return the rows.**

- The unit is the source (Runner, `_source`), not the store: one `event_timeline` store holds several Runners and only one of them may have been interrupted.
- Only the sources the query actually reads count, after the default-source rule has been applied (`source=all` reads every declared source). An interrupted source the query does not read does not warn.
- The condition is `status` in `canceled`, `failed` or `running` in `runners[]` of the `_meta.json` of the query's scope: every registered host and artifact the request names (or all of them) for the queried Capability. It is decided apart from the set of participating stores, because a Runner writes its store only at the end of a run: a first run that fails or is canceled before its store commit leaves no `normalized.sqlite`, so the Capability does not appear among the participating stores at all, and the warning is wanted exactly there (zero rows, nothing to compare). The scheduler therefore records an entry for every Runner that started and did not complete, creating `_meta.json` if the case has none (chapter 07「部分出力の扱い」). `running` is refused with `E_QUERY_STORE_BUSY` while a write scope covers the host, so it warns only when the marker was left at `running`: an operation that ended without recording its end, or a final status that could not be written (`E_META_SYNC_FAILED`).
- It is returned with `count_only`, on every page and with zero rows. Preventing zero rows from reading as "no match" is the main purpose.
- Each element is `{host_id, artifact_id, capability, source, status}`, ordered by those keys. The warning carries only the code, as `W_QUERY_FILES_LOADED_FILTERED` does next to `files_loaded_total`.
- The set of participating stores and the generation fingerprint are unchanged: the warning does not change where the rows come from. For a source that has a store, every write that changes a runner's `status` also updates `updated_at`, which the fingerprint already contains. The status of a source without a store is not in the fingerprint; a first run that starts and ends inside the read interval and adds no rows goes unnoticed by that read and shows in the next call.
- The tool descriptions tell the caller to check the cause with `get_case_status` and to run `start_analysis` again.

## Alternatives Considered

### A. Do not return the rows of such a source

Rejected. The rows left by a canceled re-run are most likely the correct rows of the previous completed run (or, after a failure past the commit, the new run's own), and an investigation that is cut off in the middle of a case loses them for as long as the re-run has not been repeated. Withholding them stops the investigation to protect against a reading the warning already prevents.

### C. Record it in `docs/mcp/05-open-issues.md` and defer

Rejected. The behaviour that is wrong is observable now: after a cancel, `query_records` returns a partial or stale result with no sign of it. Leaving it open leaves the investigator, who cannot see `_meta.json`, to find out by comparing counts.

## Consequences

### Positive

- A zero count from an interrupted source is no longer indistinguishable from "no match", and stale rows are labelled as such.
- A `failed` source is treated like a `canceled` one: a forced re-analysis that fails leaves the earlier rows in the store and removes the raw output, exactly as a cancel does, and a first run that fails before its store commit leaves no rows (one that fails after it leaves its own).

### Negative

- Three result models gain an optional key, and each reading adds one read of `_meta.json` per registered artifact in scope, store or not.
- The scheduler writes a `_meta.json` for a first run that did not complete, with null `normalized_output_path` and `record_count` and, when the run ended before its store commit, no store beside it. Readers of `_meta.json` look at completed entries only, so nothing else changes (chapter 09「\_meta.jsonスキーマ」).
- A query that reads several Capabilities repeats a source in `incomplete_sources[]` once per store it is interrupted in, which is more output than one flag.

## Revisit When

- A caller needs the rows of an interrupted source withheld (for example, an automated report that must never include stale rows). That would add an argument; the default stays as decided here.
- The Runners stop replacing a source in one transaction, so that interrupted runs can leave partial rows. The meaning in chapter 02 would have to change.

## References

- `docs/design/07-job-scheduler.md`「部分出力の扱い」
- `docs/design/09-result-store.md`「\_meta.jsonスキーマ」
- `docs/mcp/02-query-contract.md`「参加ストアの世代指紋」
- `docs/adr/0024-reject-queries-by-lock-write-scope.md`
