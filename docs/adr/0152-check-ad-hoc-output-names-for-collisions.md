# ADR-0152: Check Ad-Hoc Output Names for Collisions, Skip the Later File, and Keep a File Both Origins Reach as a Profile File

- Status: Accepted
- Date: 2026-11-09
- Scope: `docs/design/15-disk-image-extraction.md` 15.4 (「アドホック抽出」「パス指定規約」), 15.6, 15.11, `docs/design/12`・`14`

## Context

Ad-hoc extraction (`extract --path`) writes each file under its volume-relative path. The profile planner checks that no two sources map to one output name by creating every name exclusively in a probe directory on the destination filesystem (15.4「パス指定規約」), and refuses a colliding profile. The ad-hoc planner did not: it de-duplicated sources, not output names, and called no probe (`build_adhoc_plan`; the probe is only called from `_plan_target`). Materialization opens destinations for overwrite, so a collision replaced the earlier file while both manifest entries survived. A reviewer found this while checking a chapter 15 wording fix; chapter 12 recorded it.

Names collide although directories are kept:

- A regular file `host__payload` and the ADS `host:payload`, whose output name is `<path>__<stream>`.
- `Foo` and `foo` from a case-sensitive volume (ext4, XFS) written on a case-insensitive host, and names Windows strips of trailing periods and spaces.
- A profile output flattened to `SYSTEM` and an ad-hoc `/SYSTEM`, when `--as-artifact-type` puts both into one output directory.

Two more paths lose files without any probe. A plain `--path` plans only the new patterns, so a new file can collide with one an earlier run extracted. And `merge_derived_records` replaces a previous record by its output name string, whatever its source or origin; with a `preserve_paths` target (which writes volume-relative paths, like ad-hoc), the same source reached by both origins flipped the record from `profile` to `adhoc`, and a later `--drop-adhoc` deleted a file the profile output needs.

## Decision

The user chose the recommended option in each case.

- **Ad-hoc plans use the same probe.** The reservation covers the output directory, and starts with the files recorded there that this run keeps (other-origin files and ad-hoc files not withdrawn), followed by this run's files in ascending source path. Recorded files always win, so adding a pattern never replaces evidence already extracted, and a withdrawal does not change which of two colliding files remains.
- **A colliding ad-hoc file is skipped with `W_EXTRACT_OUTPUT_COLLISION`,** naming the output path and both sources, and the rest of the request is extracted. A profile is refused as a whole, but ad-hoc requests are made one at a time during an investigation, and one collision should not stop them. The skipped file can be taken under another `--as-artifact-type`.
- **A profile plan reserves the recorded ad-hoc files of its output directories first, and is refused (`E_EXTRACT_PROFILE_INVALID`) when one of its files collides with an ad-hoc file from another source,** with the ad-hoc source and how to withdraw it in the message (option A).
- **A source both origins reach is one `origin=profile` record.** An ad-hoc run leaves such a profile record as it is and counts the file as extracted (restoring it against its recorded hash when it was pruned); a profile run turns such an ad-hoc record into a profile record.
- Because recorded files win, two colliding files give a different survivor depending on whether they were requested together (the smaller source path) or apart (the one extracted first). What stays the same is the recorded pattern set, and chapter 15 now says only that.
- The ADS separator `__` stays: changing it would rename existing output, and the collision is now reported.

## Alternatives Considered

- **Refuse the whole ad-hoc request on a collision, like a profile.** One unlucky name would block every other file the investigator asked for.
- **Rename or number the later file.** It changes the mapping from output name to source without being asked, which chapter 15 already rejects for profiles.
- **Compare names as strings instead of probing.** Case mapping and Windows name resolution cannot be reproduced from strings (15.4「パス指定規約」); a probe answers for the filesystem that will hold the files.
- **Let a profile file collide with an ad-hoc file by skipping the profile file (B), or by withdrawing the ad-hoc file (C).** B leaves a profile output silently incomplete; C deletes a file the investigator asked for. Refusing keeps both and tells the investigator what to withdraw.
- **Keep the existing record's origin when both origins reach a source.** An ad-hoc record would then be deleted by `--drop-adhoc` although the profile output needs it.

## Consequences

- `W_EXTRACT_OUTPUT_COLLISION` is a new warning code.
- A profile run can now be refused because of an ad-hoc file the investigator placed in the same type; the message says how to withdraw it.
- If a profile change makes `--force` stop producing a file that an ad-hoc pattern also matches, the file goes with the profile record. The pattern is still recorded, so repeating it is a no-op; `--path <pattern> --force` restores the file as an ad-hoc record.
- `merge_derived_records` must no longer replace a record by output name alone.

## Revisit When

- Collisions are reported often enough in real cases that skipping them hides needed files.

## References

- ADR-0003 (ADS glob names), ADR-0005 (ad-hoc `--path` accumulates), ADR-0006 (selective withdrawal)
