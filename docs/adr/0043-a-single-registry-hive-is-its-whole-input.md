# ADR-0043: A Single Registry Hive Is Its Whole Input

- Status: Accepted
- Date: 2026-10-07
- Scope: `docs/design/08-runner-contract.md`「単一ファイル型と対のディレクトリ型を両方受理する場合」「トランザクションログの名前（RECmd・AmcacheParser）」, `docs/design/14-quality-and-ops.md`「warning code定義（レジストリ系Runner）」, `docs/mcp/06-evidence-access.md`「query_registry_adhoc」, `artifact_processor/runners/registry/hive_state.py`, `artifact_processor/mcp/adhoc_registry.py`

## Context

RECmd and AmcacheParser replay `<hive>.LOG1` / `.LOG2` found beside the hive they are given (ADR-0015, ADR-0032). For a `registry_dir` those logs are part of the artifact: they are files of the registered directory, covered by its `sha256` and its integrity table. For a `registry_hive`, the artifact is one file. A log that merely sits in the same directory was never registered, so it is covered by neither hash.

The runners and the ad-hoc MCP query handed the tool the hive's path unchanged, and the Amcache runner did so even for a bare `Amcache.hve` path, which it also accepts. The tool looked beside it and read whatever logs it found, and the dirty-hive check (`has_transaction_logs`) counted them. Finding F-0055 of CA-002 showed the effect for the MCP query: two requests over the same recorded hash gave different results when only an unregistered neighbouring log changed, and no integrity check failed. The analysis-time runner shares the same input assembly (`hive_state.tool_input`), so it read the same unregistered logs.

For a `registry_dir` the MCP query also did not check that each log, resolved through links, lies inside the artifact.

The user decided on 2026-10-07 between making the query consistent only (A) or also aligning the runner (B), and chose B.

## Decision

**An input whose real path is a single hive file (a `registry_hive`, or an `amcache_dir` registered by the bare hive) is its whole input: the one hive file.** The logs beside it are not its logs. The runners and the MCP query hand the tool a temporary directory that holds the hive alone, so a neighbouring log is invisible to it. A link to the hive is used; where the file system refuses links (Windows without the privilege), the hive is copied. The stored `hive_path` stays the hive's path in the artifact.

The dirty-hive check treats the hive alone as well: a dirty `registry_hive` has no logs, whatever sits next to it. It is reported as `W_REGISTRY_DIRTY_HIVE_NO_LOGS`, or fails as `E_INPUT_DIRTY_HIVE_NO_LOGS` when every hive of the input is in that state. The messages say to register a `registry_dir` holding the hive and its logs.

For a `registry_dir`, the hive and its logs are one input set that the MCP query verifies together, and a log whose real path lies outside the artifact is refused with `E_EVIDENCE_PATH_INVALID`, as a hive leading outside is.

The rule follows the real path of the artifact, not its declared type. An `amcache_dir` registered as the directory (ADR-0014) keeps using the logs beside `Amcache.hve`: they are files of the registered directory. An `amcache_dir` registered by the bare path of `Amcache.hve` (a path the runner has always accepted) is a single-file input like a `registry_hive`: the hive is handed over alone, and a dirty one without registered logs is refused with a message that points to registering the directory.

## Alternatives Considered

### A. Fix only the MCP query and leave the runner as it is

Rejected. The query would be correct, but the design says the query treats logs "as at analysis time", and the two would differ for the same artifact. Aligning them is a small change in the shared `hive_state` module, and it removes the same defect from the analysis path, where an unregistered log changes the stored records without any hash noticing. The cost is that the analysis-time behaviour changes (below); the user accepted it.

### B2. Keep reading a neighbouring log, but verify it

Rejected. A `registry_hive` is registered as one file. Verifying a neighbour would mean treating an unregistered file as evidence of the artifact, with no recorded hash to compare against. Registering a `registry_dir` is the existing way to include logs.

### C. Refuse a `registry_hive` that has logs beside it

Rejected. The hive is a valid input on its own, and a clean hive needs no log. Refusing would fail inputs that work today for no reason the evidence gives.

## Consequences

### Positive

- The files a tool reads are the files the artifact's hash covers, for both the runner and the MCP query.
- The dirty-hive check and the tool agree on which logs exist, as ADR-0032 requires.

### Negative

- A dirty single hive registered together with sibling logs used to be replayed. It now fails (`E_INPUT_DIRTY_HIVE_NO_LOGS`) or is skipped with a warning until it is registered as a `registry_dir`.
- A single hive is always passed through a temporary link or copy, also on Windows. A copy of a large hive costs time and disk, but only where links cannot be made.

## Revisit When

The `registry_hive` type is retired (the user is considering this). Or a tool starts reading logs by another route than the neighbouring file name.

## References

- [ADR-0015](0015-dirty-hive-detection.md)
- [ADR-0032](0032-link-transaction-logs-under-the-name-the-registry-tools-look-for.md)
- [ADR-0041](0041-narrow-evidence-read-verification-to-the-file-read.md)
- `docs/design/08-runner-contract.md`「単一ファイル型と対のディレクトリ型を両方受理する場合」
- `docs/mcp/06-evidence-access.md`「query_registry_adhoc」
