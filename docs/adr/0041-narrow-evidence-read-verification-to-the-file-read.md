# ADR-0041: Narrow Evidence-Read Verification to the File Read

- Status: Accepted (the statement that MCP reads do not write the table is superseded by ADR-0253 for one `verified` record)
- Date: 2026-10-06
- Scope: `docs/design/03-data-model.md`「ファイル単位の整合性表」, `docs/mcp/06-evidence-access.md`, `artifact_processor/core/integrity.py`, `artifact_processor/mcp/evidence_target.py`

## Context

ADR-0002 requires an operation that returns evidence content to verify "the artifact containing the requested bytes". For a directory artifact the recorded `sha256` folds every file's hash together, so the only way to honour that sentence was to hash the whole artifact on every `read_evidence_file`, `search_evidence` and `query_registry_adhoc` call. A registry directory extracted from a disk image, or a large collection registered as `file_collection`, made reading one file cost as much as reading all of them. `list_evidence_files` was already exempted as a metadata operation; the cost of operations that return bytes remained.

This ADR narrows one thing ADR-0002 decided: **the granularity of the verification that MCP and API evidence reads perform, for artifacts that have an integrity table.** Everything else in ADR-0002 stands: the registration-time hash, the verification of `run`, `reanalyze` and `extract` before they consume evidence (these consume the whole artifact, so they still verify it whole), the choice not to verify on manifest load, and the `E_INPUT_HASH_MISMATCH` contract. ADR-0002 keeps its `Accepted` status and its text.

## Decision

Keep a per-file integrity table beside the case, `<case_dir>/integrity/<host_id>/<artifact_id>.json`, for each directory artifact: `{schema_version, artifact_sha256, entries[]}`, each entry `{path, kind, sha256, size}`. `case.yaml` keeps the whole-artifact `sha256` as the authority; the table is derived and never replaces it.

**One rule creates a table.** When the whole-artifact hash has been computed and equals the value `case.yaml` recorded, the table is written (or refreshed) from the per-file values of that same walk. A walk that does not match writes nothing. The rule applies at `add-artifact` and `replace-artifact` (the recorded value is the one just computed), at `extract` when it registers a derived artifact, and at the pre-run verification of `run` and `reanalyze`. A case registered before this ADR therefore gets tables for the artifacts that `run` or `reanalyze` process, at the next one of those; there is no command to build them. A reference-only `file_collection` has no runner, is never verified by `run`, and so keeps no table in an old case: its reads stay whole-artifact (slower, still correct), and this is recorded as an open issue in `docs/design/12-open-issues.md`. MCP read paths never write a table. Failing to write one never changes a verification result.

**A read trusts a table only after checking it without reading any bytes.** The artifact hash is recomputed from the table's entries and must equal the `case.yaml` value (so the table is the one that was recorded), and the artifact's entries, names and kinds, must equal the table's (so no file was added, removed or replaced by a directory). The read then hashes only the files it uses and compares each with the table (an artifact is not eligible when any directory on the way to its root, its root, or any entry under it is a symbolic link or a Windows junction (decided by asking every prefix of the path as written, without resolving or collapsing it, so it does not depend on how the path is spelled, including a `..` that leads back out of a link; a link above the case directory therefore also sends every artifact to whole verification, which is slower but never weaker): the bytes a link reaches can change with no table entry changing, and reconciling the names a caller uses with the names the table holds proved to be a source of defects, so such an artifact is verified whole): the file for `read_evidence_file`, each scanned text file for `search_evidence` (in a pass before the file is scanned), and the hive with its `.LOG1`/`.LOG2` for `query_registry_adhoc`. A table is treated as input anyone can edit: a value that does not have the expected shape (a hash that is not 64 lowercase hex digits, a path that is not a string) is no table. A missing, unreadable, unrecognised or inconsistent table, and any difference in the entry list, falls back to hashing the whole artifact exactly as ADR-0002 specified. A table can make a check cheaper; it cannot make it weaker, and it is never a reason for a check to fail. A file-level mismatch is `E_INPUT_HASH_MISMATCH` with the file's `path` in `details`.

`delete-artifact`, `replace-artifact`, `delete-host` and `delete-case` remove or refresh the affected tables; `prune-extracted` keeps them, as it keeps the manifest.

## Alternatives Considered

### A. Record the per-file hashes in `case.yaml` metadata

Rejected. `case.yaml` is the canonical definition and is read by every command; a large directory would put thousands of entries in it, into the definition hash's neighbourhood, and into every rewrite. It would also make the file-level values part of the authority they are only meant to speed up.

### B. Record them only in `extract_manifest.json`

Rejected. It covers derived artifacts but not a directory registered by `add-artifact`, and the manifest is a single JSON document that is read whole (an open issue of its own).

### C. A command that builds the tables (`index-artifact-hashes`)

Rejected by the user. A second way to create the table means a second rule for when its contents can be believed. Creating it only from a walk that matched the recorded hash keeps one rule, and existing cases converge on their own.

### D. Trust the table without recomputing the artifact hash from it

Rejected. A table edited to describe tampered files would then legitimise them. Folding the table back into the recorded hash is what ties it to what the case recorded; a regenerated table no longer folds to that value.

### E. Keep verifying the whole artifact

Rejected. It is correct and was the behaviour before this ADR, but its cost grows with the artifact while the bytes returned stay small.

## Consequences

### Positive

- Reading one file of a large directory artifact costs one file's hash, not the artifact's.
- The recorded whole-artifact hash stays the single authority; the table is verifiable against it without reading bytes.
- No new command, no migration step, no change to what `case.yaml` records.

### Negative

- **A file that is not read is not checked.** A change to such a file goes unnoticed by a read that does not use it; it is still caught by `run`, `reanalyze`, and by any read that falls back to the whole artifact. A registry directory file that stops being recognisable as a hive is simply not selected by `query_registry_adhoc` rather than reported as changed.
- Reference-only `file_collection` artifacts registered before the tables existed are not converged by `run` and keep whole-artifact verification until registered again by a means the operator chooses.
- An artifact that is, or is reached through, a link is verified whole on every read: slower, still correct, and rare for evidence directories.
- A failed second walk at registration only costs the table; the registration stands.
- Registration and extraction walk a directory a second time to build the table where the first walk computed the hash (`add-artifact`, `replace-artifact`).
- `integrity/` shares the case directory with host directories; a host named `integrity` would share it too. The tables are rebuilt by the next `run` or `reanalyze` if they are lost, so the collision costs speed, never correctness.

## Revisit When

A tool needs to return evidence without reading the file at all (a content-addressed store), or whole-artifact verification before `run` becomes the dominant cost; the same table could then support verifying only the files a task reads.

## References

- [ADR-0002: Artifact Integrity Verification Timing](0002-artifact-integrity-verification-timing.md)
- `docs/design/03-data-model.md`「ファイル単位の整合性表」
- `docs/mcp/06-evidence-access.md`「ファイル一覧」「search_evidence」「query_registry_adhoc」
