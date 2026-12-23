# ADR-0229: Record the Applied Profile of Each Volume in the Extract Manifest

- Status: Accepted
- Date: 2026-12-01
- Scope: `docs/design/15-disk-image-extraction.md` 15.6, 15.9, 15.10; `docs/design/14`

## Context

The extract manifest records the applied profiles once for the image (`profiles[]`), and idempotency compares that list. A `--partition` run records the profile as it is then, while the volumes outside the scope keep what an earlier profile produced. After a target is added to a profile and one volume is extracted, the next unscoped `extract` finds the same list and does nothing, so the other volumes never get the target. `volumes[]` already holds `profile_name`, but no hash, and an ad-hoc run overwrote it with null.

## Decision

The user chose to record it per volume and to accept one re-extraction of existing cases.

- **`volumes[]` gets `profile_sha256`** beside `profile_name`. A profile extraction writes both; an ad-hoc run carries both over.
- **A run is a no-op only if every selected volume records the profile it would apply now.** This replaces the comparison of the image-wide list.
- **A record whose `profile_sha256` is unknown (null or absent) does not match**, not even "no profile", which a profile run records as an empty string. Carrying a record over keeps it unknown. No compatibility reading of `profiles[]`.
- **A volume that keeps an earlier result of a generated target under a changed profile records null**, because it then holds the results of two profiles; the successful retry records the profile. A failure under the recorded profile changes nothing.
- **The reproducibility check of profile output applies only to volumes whose recorded profile is the one applied now.**

## Alternatives Considered

- **Keep the old and new entries of `profiles[]` after a scoped run.** No change of shape, but the list would stop meaning "applied", the hash check would be skipped for every volume once, and runs that need nothing would extract again.
- **Read a missing hash from `profiles[]`.** A compatibility layer, and the list is exactly what cannot say which volume it describes.

## Consequences

- Every existing case's next profile extraction extracts again once, including the unallocated strings.
- That one run cannot check the earlier output against its recorded hashes.
- `profiles[]` stays as the profiles of the last profile run.

## Revisit When

- Something needs the history of profiles applied to a volume.

## References

- ADR-0004, ADR-0156, ADR-0226
