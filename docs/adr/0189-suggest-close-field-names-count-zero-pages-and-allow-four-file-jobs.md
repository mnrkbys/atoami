# ADR-0189: Suggest Close Field Names, Count the Zero Pages of Each Derived File, and Allow Four File Jobs at Once

- Status: Accepted
- Date: 2026-11-19
- Scope: `docs/mcp/03-error-model.md`, `docs/mcp/02-query-contract.md`, `docs/mcp/04-examples.md`, `docs/mcp/06-evidence-access.md`「ダンプ由来（`dump`）」, `docs/mcp/08-capability-query-profile.md`「`where`の契約」, `docs/design/05-configuration.md`, `docs/design/09-result-store.md`「`dumped/`」, `docs/design/14-quality-and-ops.md`, `artifact_processor/mcp/guide/`

## Context

Two blind runs on IR03 (`ir03-guide5`, `ir03-guide6`, 2026-11-19) showed three frictions on the tool side. Two more came from reading the rows and are guide matters.

- **A guessed column name.** Both runs passed `path` to `amcache_file_entries` and got `E_QUERY_FIELD_UNKNOWN`. `ir03-guide5` also passed `executable` to `prefetch_execution`. The error already returns `available_fields`, and each investigator corrected the name on the next call. Still, the list has 20 to 40 names, and the investigator has to find the right one in it by eye.
- **The file-job limit.** `ir03-guide6` started four file jobs in a row (`yara_x.scan` and `yara_x.pe_exports` on two dumped PEs) and the third got `E_ADHOC_JOB_LIMIT`, because `mcp.adhoc.files.max_concurrent` is 2. The guide states the limit. The jobs were light, and the investigator waited and resubmitted.
- **A dump that is all zero.** `ir03-guide6` wrote three RWX private regions of `powershell.exe` with `windows.vadinfo.VadInfo`, found every byte zero, and could not tell what that meant. The swap file was given to Volatility: the derivation command is built by the same function as the analysis command. Volatility writes a page that is not in memory as zeros, so a reader cannot tell a page that was never resident from a page that held zeros. The server says nothing about it. ADR-0185 gave `prefetch.header` a `zero_pages` count for the same reason, but derived files have no such count.

The other two points were not defects. The IE download URL was in `ie_webcache_entries.download_url` of the `iedownload` row, while the investigator searched the `url` column, which holds `iedownload:{GUID}`. And `mem_windows_dlllist` filtered by `name` returned no rows because the two processes had not loaded those DLLs; the comparison is case-insensitive, which the investigator doubted. The guide now says both.

## Decision

1. **`E_QUERY_FIELD_UNKNOWN` carries `details.suggested_fields`.** It holds up to five names from `available_fields`. First come the names that contain the given name as a substring (case-insensitive, in `available_fields` order). After them come the remaining close matches by `difflib.get_close_matches` with `cutoff=0.6`, without duplicates. The list is empty when nothing is close. `available_fields` stays as it is. This applies wherever the error is raised (`query_records` `fields` and `where`, `summarize_records` `group_by` and `where`, `get_adhoc_result`).
2. **The default of `mcp.adhoc.files.max_concurrent` becomes 4.** `mcp.adhoc.memory.max_concurrent` stays 2. The heavy file tools (capa, FLOSS) use about 1 to 1.3 GB each, so four use about 5 GB.
3. **Every derived file has a zero-page count.** At promotion, while each file is hashed, the same read counts the 4096-byte pages whose bytes are all zero. A final page shorter than 4096 bytes counts too, and an empty file has 0. The counts go into the dump manifest as `zero_pages`, a map from each file's path relative to the artifact root to its count, since two files of a CyberChef file list can share a name in different directories. `list_evidence_files` returns the count as `items[].zero_pages` for every file of a `derived_files` artifact, outside `dump`, so that a file whose origin row cannot be returned (`dump` is `null`, as for CyberChef output) still has it. It is `null` when the manifest has no count (written before this change, or unreadable). The count is given for every tool, `carve.range` included. It is an observation, not a verdict, as in ADR-0185.
4. **Two guide sentences.** `windows_artifacts` gains where the IE download URL is, and `overview` gains that string comparisons ignore case. This is an exception to the stop on sentence-by-sentence guide changes recorded in `docs/mcp/05-open-issues.md`「調査のフローの体系的な整理と、ガイド・Skillの構成」, made on the user's instruction.

## Alternatives Considered

- **Accept a column name close enough and run the query with it.** This removes a call. But the server would then decide which column the investigator meant, and the result would be read as an answer about the column the investigator wrote. Rejected: a suggestion leaves the choice to the caller.
- **Queue file jobs beyond the limit instead of refusing them.** This removes the error entirely. But it adds a state (`queued`) to the job model and to `get_operation_status`, plus an ordering rule. Rejected for now: a higher limit removes the observed case, and the host had room.
- **Raise the Volatility limit too.** The limit test of 2026-11-17 ran with a limit of 6 and saw at most 2 to 3 jobs at once and 6.5 GB of memory. A higher limit did not make runs faster, and Volatility jobs are the heavy ones. Rejected.
- **Count the zero pages only for memory-sourced dumps.** In a carved range a zero page is the input's content, not a missing page. Rejected: one rule for every derived file is simpler, and the count is an observation either way.
- **Report the pages Volatility could not read, instead of counting zeros.** That would say directly what is missing. But the rows these plugins print do not say which pages could not be read. Rejected: the zero count is what the server can see.
- **Compute the count when `list_evidence_files` is called.** A dump can be up to 4 GiB, and a listing would read it every time. Rejected: promotion already reads every byte once to hash it.

## Consequences

- The investigator sees the likely column name in the error. The full list is still there.
- Up to four file jobs run per case at once, using up to about 5 GB more memory when they are all capa or FLOSS.
- The dump manifest grows by one map, and `list_evidence_files` items of a `derived_files` artifact gain one field. A manifest without it reads as before, and its files return `null`.
- A high `zero_pages` warns that a dump may be mostly absent pages. It cannot say which.

## Revisit When

- An investigator acts on a wrong suggestion, taking a suggested name for the right column.
- Four concurrent file jobs exhaust memory on a supported host, or investigators still hit the limit.
- Volatility reports unreadable pages for dumps, which would make the count unnecessary.

## References

- ADR-0164 (ad-hoc jobs and their limits), ADR-0168 (`derived_files` and its manifest), ADR-0185 (`zero_pages` for Prefetch)
- `docs/mcp/05-open-issues.md`「調査のフローの体系的な整理と、ガイド・Skillの構成」
