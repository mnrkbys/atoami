# Read PCA Logs With Juntei

- Status: Accepted
- Date: 2026-12-31
- Scope: runners, extraction

## Context

Windows 11 22H2 and later write `PcaAppLaunchDic.txt` and `PcaGeneralDb<n>.txt` under `%SystemRoot%\appcompat\pca`. They record launches and compatibility events that other execution artifacts may not keep. Juntei 1.5.1, already a required tool, parses them.

## Decision

- Add the artifact type `pca_dir`, the capability `pca_entries` and a runner that stores Juntei's records as they are, without verdicts.
- The default extraction profile collects the files as optional paths: their absence is normal and is not warned about.
- Tag the capability `execution`, so that `program_execution` includes it. The row's `event_type` says what the time means.

## Alternatives Considered

- An own parser: the format is small, but Juntei already handles its encodings and damaged lines.
- Leave it out of `program_execution`: the last-launch records are what that intent is asked for.

## Consequences

- `DriverBlocked` rows appear in `program_execution` although nothing ran; the design and the guide say so.
- A missing row does not mean a program did not run.

## Revisit When

- A later Windows version changes the files or Juntei's fields.

## References

- `docs/design/10-normalized-schema.md`「10.21」
