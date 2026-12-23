# ADR-0112: Let an Extraction Target List Paths Whose Absence Is Normal

- Status: Accepted
- Date: 2026-10-29
- Scope: `docs/design/15-disk-image-extraction.md` 15.4 (「版によって無い対象（optional_paths）」, the default Windows profile, the warning table), `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` AMD-002 and 14.31, `config/extract_profiles/windows-default.yaml`, `artifact_processor/extract/`

## Context

An extraction profile lists each target's paths under `paths`. When a path matches nothing, the extractor records `W_EXTRACT_TARGET_MISSING`. The only exceptions were a globbed alternate data stream (ADR-0003) and a missing `per_user_trees` directory.

Several paths in the default Windows profile exist only on some Windows versions or roles:

- `Recycler/{dir}/INFO2` and `Recycled/INFO2`, on XP and earlier
- `RecentFileCache.bcf`, up to Windows 7 (ADR-0068 accepted the warning on newer systems)
- `LogFiles/Sum/*` (UAL), on Windows Server only
- Amcache's `*.db`, `*.db-wal` and `*.db-journal`, on Windows 11 26H1 and later (ADR-0110 kept the warning by user decision, and recorded the question in chapter 12)

Extracting the Lenovo ThinkPad reference image (Windows 10/11) recorded eight `W_EXTRACT_TARGET_MISSING` warnings per volume. Seven of them were these version-dependent paths. The eighth, `$Extend/$UsnJrnl:$J`, is a real gap. The noise hides it.

## Decision

**A copy-type target may list `optional_paths` beside `paths`.** They are written and matched exactly like `paths`: globs, `{dir}`, ADS, collision checks and output paths. The only difference is that a path that matches nothing records no warning. A path that cannot be read, or cannot be taken from that volume (an ADS on a non-NTFS volume), still records its warning.

The default Windows profile moves the version- or role-dependent paths above into `optional_paths`. Paths that are normally present stay in `paths`: event logs, Prefetch, the registry hives and logs, `$UsnJrnl:$J`. Their absence is evidence of deletion or disabled logging.

The extractor does not check the Windows version. The profile author decides, per path, whether absence is normal.

What was searched for remains traceable. The extract manifest records each volume's `profile_name` and the profile's `sha256`.

## Alternatives Considered

### Check the Windows version and warn only where the path should exist

Rejected by the user. It needs a table of versions and roles against paths, kept current with every Windows release. This is the maintenance the profile author's per-path judgement avoids.

### Stop warning for every glob that matches nothing

Rejected by the user. An empty `*.evtx` or `Prefetch/*.pf` would go silent, and those absences are worth an investigator's attention.

### Keep the warnings and group them only in the output

Not chosen. Grouping would not tell an expected absence from a real gap, so the gap would still need reading out of the group.

## Consequences

- Images of current Windows systems no longer warn about XP, Windows 7, Server and 26H1 artifacts. A missing `$J` or event log stands out.
- An absent optional path leaves no record of its own. Where it matters, the profile and the derived artifacts show that it was looked for and nothing was extracted.
- Adding a version-dependent target to a profile includes deciding which list it belongs in.

## Revisit When

- A path's absence turns out to matter on the versions where it should exist. That path then needs `paths`, or a version-aware rule.

## References

- ADR-0003: Globbing Alternate Data Stream Names in Extract Profiles
- ADR-0068: Parse the Recycle Bin and RecentFileCache In-House
- ADR-0110: Collect Amcache's SQLite Databases Now, and Store Their Rows Once a Real Sample Exists
