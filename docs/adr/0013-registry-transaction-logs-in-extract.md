# ADR-0013: Copy Registry Transaction Logs Alongside Their Hives

- Status: Accepted
- Date: 2026-08-27
- Scope: `docs/design/15-disk-image-extraction.md`「抽出プロファイル」, `config/extract_profiles/windows-default.yaml`

## Context

The Windows extraction profile named the registry hives it collects — `SYSTEM`, `SOFTWARE`, `SAM`, `SECURITY`, per-user `NTUSER.DAT` and `UsrClass.dat`, and `Amcache.hve` — and nothing else. A hive on disk is not necessarily a complete hive. Windows writes changes to a pair of transaction logs (`<hive>.LOG1` / `.LOG2`) and flushes them into the hive later, so a hive read from an image of a running host, or of a host that was not shut down cleanly, is *dirty*: its header carries mismatched primary and secondary sequence numbers, and the most recent changes exist only in the logs.

Both tools that consume these artifacts already know how to deal with that. RECmd and AmcacheParser detect a dirty hive, look for the matching transaction logs **in the same directory as the hive**, and replay them before parsing; `--nl` exists to turn that behavior off. Neither tool was given `--nl`, but neither could ever act on the logs either, because the extract stage never materialized them. The observable effect is silent: the run completes, the tool reports no error, and the newest registry state — precisely the part an incident responder is looking for — is missing from `registry_entries` and `amcache_entries`.

Whether a log is replayed is therefore decided by the contents of the input directory, not by a runner argument. That places the decision in the extract stage.

## Decision

Add `.LOG1` and `.LOG2` to the extraction profile for every hive the profile already collects, so that each log lands in the same derived artifact, in the same directory, under the same base name as its hive. Replay stays with the tools: the extract stage copies bytes and does not interpret them.

The logs are named per hive rather than globbed per directory (`/Windows/System32/config/*.LOG1`), so that hives the profile deliberately does not collect — `COMPONENTS`, `DRIVERS`, `BBI` and the rest — do not arrive by way of their logs.

A log that is absent records `W_EXTRACT_TARGET_MISSING` like any other missing path. On a live Windows volume these files always exist, so the warning marks an input assembled some other way (a triage collection re-imaged as a disk image) rather than firing on the healthy case.

## Alternatives Considered

### A. Replay the logs during extraction and materialize a clean hive

Rejected. The extract stage would then write bytes that exist nowhere in the source image, and the sha256 recorded for the derived artifact would no longer identify the original evidence — the property 3.3節 relies on to tie an extracted file back to the image it came from. It also duplicates, in this project, a transaction-log implementation that both downstream tools already ship and maintain.

### B. Materialize both the original hive and a replayed copy

Rejected for the same provenance reason, plus a new one: the artifact directory would hold two files claiming to be `SYSTEM`, and RECmd processing a directory would parse both, producing duplicate `registry_entries` rows that differ only in how recent they are.

### C. Leave the profile alone and pass `--nl` to the tools

Rejected. It makes the current outcome explicit rather than fixing it. `--nl` tells the tool to proceed without the logs, which is the state the pipeline is already in; the pending changes stay lost, and the operator is given no signal that anything was lost.

### D. Collect the logs as a separate artifact type

Rejected. The tools resolve logs by directory adjacency, so a separate artifact would have to be copied back next to the hive before any runner could use it. An artifact whose only purpose is to be relocated into another artifact is not an artifact.

## Consequences

### Positive

- Dirty hives are parsed at their true final state, with no runner change and no new tool flag.
- The extracted bytes still match the image byte for byte, so `extract_manifest.json` and the artifact sha256 keep meaning what they meant.
- The logs are themselves evidence — they retain recently written keys that the hive may never have received — and are now preserved rather than discarded.

### Negative

- `registry_dir` grows by eight files plus four per user account, and `amcache` by two; transaction logs are typically small but are copied even when the hive is clean, because whether a hive is dirty is not known at planning time.
- An input that holds hives without their logs now produces up to fourteen `W_EXTRACT_TARGET_MISSING` warnings where it previously produced none.
- The `amcache` artifact directory no longer holds exactly one file, so code that resolves the hive inside it must select `Amcache.hve` by name.

## Revisit When

A tool in the pipeline stops resolving transaction logs by directory adjacency, or the project acquires a reason to normalize a hive before parsing it — either would move the replay decision out of the extract stage.

## References

- `docs/design/15-disk-image-extraction.md`「レジストリのトランザクションログ」「抽出プロファイル」
- `docs/design/03-data-model.md` 3.3節（sha256の算出）
- `config/extract_profiles/windows-default.yaml`
