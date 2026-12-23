# ADR-0226: Let a Profile Apply the Unallocated Strings Target to Unmatched NTFS Volumes

- Status: Accepted
- Date: 2026-12-01
- Scope: `docs/design/15-disk-image-extraction.md` 15.4 (「未確保領域の文字列」「プロファイル選択」) and 15.10, `docs/design/11-entrypoints.md`「`extract`の`--dry-run`出力要素」, `docs/design/12`・`14`

## Context

ADR-0156 made `generate: unallocated_strings` a target of the extraction profile and left volumes that no profile matches out of scope, so the free clusters of a data-only NTFS volume are never searched. This ADR replaces that part of ADR-0156.

A profile applies to a volume only when every `detect.require_paths` entry exists. A data volume has nothing to detect, so no profile can name it. Such volumes already appear in the manifest's `volumes[]`, with no profile and `W_EXTRACT_NO_MATCHING_PROFILE`. The cost of the target grows with the free space (about 117 MiB/s on the measured E01, about 2.5 hours per free TiB, with TSVs of up to a tenth of it), and data disks are often large and mostly free. `--profile windows-default --partition pN` can already force the target onto one volume, but it is a request made per run, not a standing choice: a later re-extraction without it withdraws the result.

## Decision

The user chose the declaration in the profile, off by default.

- **The `generate: unallocated_strings` target takes `unmatched_volumes` (default `false`).** Writing `true` on any other target is `E_EXTRACT_PROFILE_INVALID`. The bundled Windows profile writes `unmatched_volumes: false`, so that the switch can be found where it is turned.
- **It applies to NTFS volumes that no profile matched.** Among the profiles for the host's `os`, the first by file name that has such a target is used, and only that target of it.
- **The volume is recorded as having that profile applied** (`volumes[].profile_name`, `profiles[]`), so idempotency, `failed_targets[]`, `--force` and `prune-extracted` work as for a matched volume. `W_EXTRACT_NO_MATCHING_PROFILE` stays, because the copy targets were not applied. Unmatched volumes of other filesystems get nothing and no new warning.
- **`--dry-run` reports the size of the free clusters** as `unallocated_bytes` on each `unallocated_strings` item of `impact`, for matched volumes too. It leaves out the bytes read past each run to finish a string.
- **A change in how a profile is applied to a volume is not a no-op.** The unmatched fallback and `--profile` record the same profile name and hash, and a `--partition` run records a changed profile while keeping the other volumes' records, so the next extraction also compares each selected volume's recorded types with what it would get. No manifest field is added.

## Alternatives Considered

- **On by default in the bundled Windows profile.** Every Windows-host extraction of a disk with a large data volume would take hours longer without anyone asking for it.
- **A command-line option of `extract`.** A later run without it would withdraw the earlier result unless the request were recorded per volume, as the ad-hoc patterns are; that is a second record for what the profile already expresses.
- **Always apply to every NTFS volume, with no declaration.** It cannot be turned off, and it puts an extraction target in code rather than in the profile.
- **Leave it to `--profile`.** It applies every target of the profile to every readable volume, and its result does not survive a re-extraction without the option.

## Consequences

- A data volume is searched only after the operator edits the profile; after the edit the next `extract` sees a changed profile and adds the artifacts.
- Writing the key changes the bundled profile's hash, so the next `extract` of an existing Windows case is not a no-op. The user accepted this.
- With it on, small NTFS volumes such as a recovery partition also get an `unallocated_strings` artifact.
- Turning it off withdraws those artifacts at the next extraction. So does a plain extraction after `--profile` put `unallocated_strings` on a volume no profile matches, which until now could stay behind a no-op.
- A host registered as Linux is not covered by the bundled profiles.

## Revisit When

- Investigations regularly need data volumes without anyone having enabled the key.
- Linux hosts with NTFS data volumes need it.

## References

- ADR-0156 (the unallocated strings target)
