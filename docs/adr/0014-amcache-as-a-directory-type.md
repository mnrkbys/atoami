# ADR-0014: Treat amcache as a Directory Artifact

- Status: Accepted
- Date: 2026-08-27
- Scope: `docs/design/03-data-model.md` 3.1節, `artifact_processor/runners/registry/amcache_parser.py`

## Context

`amcache` was defined as a single file, `Amcache.hve`. The extract stage, however, materializes every derived artifact into `extracted/<disk_artifact_id>/<partition_key>/<artifact_type>/` and registers that directory, so every `amcache` artifact produced from a disk image was a directory registered under a file-structured type.

Nothing rejected it, and nothing reported it. `AmcacheParser -f <directory>` prints `not found. Exiting` and **exits 0**, so the runner saw a successful tool run, found no CSV output, merged zero records, and marked the capability `completed`. The measured behavior was a capability that silently produced nothing for every disk-image-derived host. `replace-artifact` was the only place the contradiction surfaced, and only as a refusal: it validates that the new path matches the structure the type requires, so the operator could not correct such an artifact at all.

ADR-0013 then put `Amcache.hve.LOG1` / `.LOG2` next to the hive, because AmcacheParser replays transaction logs from the hive's own directory and aborts a dirty hive outright when they are missing. That settles the question the original type definition left open: the analysis input is a hive **and** the files that must sit beside it, and a runner task receives exactly one `artifact_path`.

## Decision

`amcache` is a directory type, described in 3.1.5節 with the same rationale as `ntfs_metadata_dir` (3.1.1節) and `wmi_repository_dir` (3.1.4節): a runner task receives one path, so files that must accompany the primary input belong inside it.

`AmcacheParserRunner` resolves `Amcache.hve` inside that directory by name, matching case-insensitively as `wmi_repository_dir` does, and fails with `E_INPUT_NOT_FOUND` when the directory holds no hive. The directory is never handed to the tool.

An `artifact_path` that is already a file is used as the hive. Triage collections commonly yield the bare hive, `add-artifact` does not validate structure, and the runner is the place that knows what it needs — the same reasoning RECmd's input already follows when it picks `-f` or `-d` from what the path is.

The structural check in `replace-artifact` drops `amcache` from its file-structured set, so the type, the extract output, and the validation agree.

## Alternatives Considered

### A. Keep the file type and resolve the directory inside the runner only

Rejected. It fixes the silent-zero symptom and leaves the cause: the chapter would still call the type a single hive, `replace-artifact` would still refuse every extracted `amcache` artifact, and the next reader would have to discover from the runner that the type means something else in practice.

### B. Register the hive's own path in `case.yaml` from the extract stage

Rejected. The extractor would have to know which artifact types are single-file and which of the files it copied is the "real" one, which is exactly the knowledge 15.4節 keeps in the profile YAML instead of in code. It also puts the transaction logs outside the artifact, so the artifact's sha256 no longer covers files that change what the analysis produces.

### C. Split the logs into a second artifact and leave `amcache` a file

Rejected for the reason recorded in ADR-0013: the tools resolve logs by directory adjacency, so a separate artifact would have to be copied back next to the hive before it could be used.

## Consequences

### Positive

- Disk-image-derived `amcache` artifacts produce records instead of silently producing none — measured at 2668 records for a hive that previously yielded zero.
- The transaction logs of ADR-0013 have a home inside the artifact, and the artifact sha256 covers them.
- `replace-artifact` works on these artifacts, so a mis-registration is correctable without deleting and re-adding.

### Negative

- `amcache` and `registry_hive` now differ in structure although both hold registry hives, so an operator registering a lone `Amcache.hve` has to know which type takes a directory. The runner's acceptance of a file path softens this but does not remove it.
- Only `Amcache.hve` is read from the directory. Anything else an operator puts there is carried in the artifact's sha256 while contributing nothing to the analysis.
- `add-artifact` still validates no structure at all, so the mismatch this ADR removes can be reintroduced by hand at registration time.

## Revisit When

`add-artifact` gains structural validation, or a second single-hive type needs its transaction logs — either would be the point to decide whether `registry_hive` should follow `amcache` into being a directory.

## References

- `docs/design/03-data-model.md` 3.1.5節「`amcache`（Amcacheハイブ一式）」, 3.1.1節, 3.1.4節
- `docs/design/15-disk-image-extraction.md`「レジストリのトランザクションログ」
- `docs/adr/0013-registry-transaction-logs-in-extract.md`
- `docs/design/04-case-artifact-management.md` 4.4節
