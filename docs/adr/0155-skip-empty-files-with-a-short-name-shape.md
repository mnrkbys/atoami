# ADR-0155: Do Not Extract an Empty File Whose Name Has the Shape of a Short Name

- Status: Accepted
- Date: 2026-11-11
- Scope: `docs/design/15-disk-image-extraction.md` 15.4 (「短い名前の形の空のファイル」), 15.11, `docs/design/04`・`12`・`14`

## Context

On a volume that generates 8.3 short names (by default the Windows system volume), Windows gives every file written there a short name: `EXPAND.EXE-B4BCC1B9.pf` also answers to `EXPAND~1.PF`. Some images hold a separate file, with its own MFT record, whose long name is exactly such a short name. The extract planner decides whether two output names are one file by creating each one exclusively on the destination filesystem (15.4「パス指定規約」). When the long-named file is created first, the separate `EXPAND~1.PF` resolves to it, the probe reports a collision, and the whole profile plan is refused with `E_EXTRACT_PROFILE_INVALID`. Chapter 12 recorded this, and the only way around it was to extract on Linux or on a volume without short names (04 §4.1).

In `Lenovo ThinkPad.E01` (Windows 10 22H2), the default profile plans 193 such files: 37 in `Windows/Prefetch` and 156 in the users' Chrome and Edge trees (`MANIFE~1`, `TODELE~1`, `LOGOLD~1.TMP`, `PKIMET~1`, …). Every one of them is 0 bytes and has no alternate data stream. Nothing about them is in their content: their existence, name, timestamps and MFT entry are in `$MFT`, which the profile extracts and `mft_entries` stores. E01 copies the disk as it was, so they were real files on the source volume, possibly traces of some tool; the reason to leave them out is that they hold nothing, not that the image is damaged.

The user framed the problem as a short name being created twice, not as a Prefetch problem, and expects such images to be rare.

## Decision

The user chose this rule.

- **A file whose name has the shape of a short name and that is empty is never extracted, whether or not it collides.** It is skipped at planning time with `W_EXTRACT_EMPTY_SHORT_NAME` (partition and source path), which the manifest's `warnings[]` and `--dry-run` carry like other planning warnings.
- **Shape:** the name is a base of at most eight characters ending in `~` and one or more digits, with at least one character before the `~`, optionally followed by `.` and an extension of one to three characters. Every character is an uppercase ASCII letter, a digit, or one of `` ! # $ % & ' ( ) - @ ^ _ ` { } ~ ``. This is what Windows generates: it uppercases, drops characters not allowed in a short name, and always ends a generated base in `~<n>`. A name that already fits 8.3 without a `~<n>` tail (`SYSTEM`, `NTUSER.DAT`) is its own short name, so Windows gives the long-named file no other name for it to collide with.
- **Empty:** the unnamed stream is 0 bytes and no named stream holds data. A file with data in an ADS is not empty, and is extracted.
- **Scope:** every copy-type route that copies a file's unnamed stream (`paths`, `optional_paths`, `per_user_paths`, `per_user_trees`, ad-hoc `--path`). A source that is a named stream (`<path>:<stream>`) is not judged by this rule.
- A pattern whose matches were all skipped this way is not reported as `W_EXTRACT_TARGET_MISSING`; the skip warning already says what was found.
- Every other collision between profile files is still refused with `E_EXTRACT_PROFILE_INVALID`, and 04 §4.1 still recommends a volume without short names.

## Alternatives Considered

- **Skip only empty Prefetch files.** It handles the 37 files in `Windows/Prefetch` and leaves the 156 in the browser trees, which stop the extraction in the same way.
- **Skip the empty file only when it collides.** Whether it collides depends on the destination (no short names on ext4 or on a volume with generation turned off) and on the order the names are created (if the empty file is created first, the long-named file takes `~2` and nothing collides). The same image would give different extracted sets on different hosts and runs.
- **Keep the rule and require a volume without short names.** Turning generation off (`fsutil 8dot3name`) needs administrator rights and affects the host; the recommendation stays in 04 §4.1, but extraction should not fail on the default system volume because of files that hold nothing.
- **Write the colliding file under another name.** It changes the mapping from output name to source without being asked, which 15.4 rejects for every collision.

## Consequences

- `W_EXTRACT_EMPTY_SHORT_NAME` is a new warning code. An image like the Lenovo one records one per file (193 there).
- `Lenovo ThinkPad.E01` extracts on a Windows system volume. PECmd no longer reports these files as 0-byte Prefetch files.
- The extracted set is the same on every destination, so a Linux extraction now leaves these files out too.
- A case extracted before this rule keeps the records of such files. Re-extracting it with the same image and profile finds a different set of files than the one recorded, and the 15.9 check stops with `E_EXTRACT_HASH_MISMATCH`; ad-hoc `--path --force` also keeps the earlier ad-hoc records. To apply the rule, extract into a new case or delete the derived artifact first, as when the valid data length rule was introduced (15.2「NTFSの有効データ長（ValidDataLength）」). No migration is provided.
- A non-empty file with a short-name shape that collides still refuses a profile plan, and is still skipped with `W_EXTRACT_OUTPUT_COLLISION` in an ad-hoc plan. None was seen in the sample.

## Revisit When

- An image holds non-empty files whose names collide with generated short names, so that Windows extraction still stops.
- Skipped files turn out to matter to an investigation beyond what `$MFT` records.

## References

- ADR-0152 (collision checks for ad-hoc output)
- `docs/design/12-open-issues.md`「Windowsで抽出するときの8.3形式の短い名前との衝突」 (the issue this closes; removed from chapter 12 with this decision)
