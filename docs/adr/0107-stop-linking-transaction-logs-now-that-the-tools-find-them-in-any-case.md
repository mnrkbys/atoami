# ADR-0107: Stop Linking Transaction Logs Now That the Registry Tools Find Them in Any Case

- Status: Accepted
- Date: 2026-10-29
- Scope: `docs/design/08-runner-contract.md`「トランザクションログの名前（RECmd・AmcacheParser）」「RECmdが解析しなかったハイブ」, `docs/design/10-normalized-schema.md`「registry_entries」, `docs/design/14-quality-and-ops.md`「warning code定義（レジストリ系Runner）」, `docs/design/15-disk-image-extraction.md` 15.4, `artifact_processor/runners/registry/hive_state.py`

## Context

ADR-0032 made the RECmd and AmcacheParser runners link a hive's transaction logs, in a temporary directory, under the exact name the tools look for. On Linux the 2026.5 tools matched `<hive>.LOG1` and `.LOG2` case-sensitively. They missed `ntuser.dat.LOG1` next to `NTUSER.DAT`, which is how Windows names that log, and gave up on the hive as dirty without logs.

The 2026.10 change log for RECmd says the Registry library now finds the logs regardless of case. This was checked on Linux on 2026-10-29. A dirty `SYSTEM` with `system.log1` and `system.log2`, and a dirty `Amcache.hve` with `amcache.hve.log1` and `amcache.hve.log2`, were each run through both versions. The 2026.5 RECmd and AmcacheParser reported "dirty and no transaction logs" and produced nothing. The 2026.10 versions applied the logs (`Transaction logs applied: …`) and produced the full output. ADR-0105 moves the project to the 2026.10 tools, so the older behaviour can no longer occur.

## Decision

**Pass a directory input to RECmd and AmcacheParser as it is, on every platform.** The runners no longer build a temporary directory of links for `registry_dir` and `amcache_dir`. The pre-check (`W_REGISTRY_DIRTY_HIVE_NO_LOGS`) already finds logs case-insensitively, so the logs it counts are the logs the tools find.

The single-file case is unchanged. A `registry_hive`, or an `amcache_dir` registered as the bare `Amcache.hve`, is still placed alone in a temporary directory, so that the tools do not see the logs next to it (ADR-0043). `hive_path` and the warnings still map the temporary path back to the path in the artifact.

## Alternatives Considered

### Keep the links

Rejected. With the 2026.10 tools they change nothing the tools do. They would leave code, tests and a design section that explain a problem the project can no longer have. They would also keep putting temporary paths into the raw RECmd output, where an investigator reads them.

## Consequences

- The raw RECmd output (`raw/recmd/<batch>.json` and `.log`) of a directory input shows the paths in the artifact again, not temporary links.
- `hive_state.tool_input` keeps only the single-file path.
- If a later tool release regressed to case-sensitive matching, the pre-check and the tools would disagree again. `W_RECMD_HIVE_SKIPPED` with reason `dirty_no_logs` (recorded only for hives the pre-check did not list) is how that would surface.

## Revisit When

- A tool release finds logs case-sensitively again, which would show as the warning above.

## References

- ADR-0032: Link Transaction Logs Under the Name the Registry Tools Look For (superseded by this ADR)
- ADR-0043: A Single Registry Hive Is Its Whole Input
- ADR-0105: Follow EZ Tools to .NET 10, and Pin the Unsigned Native Libraries by SHA-256
- EZ Tools change log, 2026.10 (October 2026), RECmd and the Registry library, https://ericzimmerman.github.io/changelog/ (read 2026-10-28)
