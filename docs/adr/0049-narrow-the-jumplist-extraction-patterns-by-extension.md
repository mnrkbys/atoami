# ADR-0049: Narrow the Jump List Extraction Patterns by Extension

- Status: Accepted
- Date: 2026-10-13
- Scope: `config/extract_profiles/windows-default.yaml` (`jumplist_dir`), `docs/design/15-disk-image-extraction.md`「抽出プロファイル」「パス指定規約」

## Context

The shipped `windows-default` profile took every file of the two Jump List folders with `*`:

```yaml
- artifact_type: jumplist_dir
  per_user_paths:
    - "/Users/{username}/AppData/Roaming/Microsoft/Windows/Recent/AutomaticDestinations/*"
    - "/Users/{username}/AppData/Roaming/Microsoft/Windows/Recent/CustomDestinations/*"
```

Both patterns write into one folder per user (`jumplist_dir/<user>/`), so two files with the same name in the two source folders map to the same output path. Chapter 15 rejects that at planning time with `E_EXTRACT_PROFILE_INVALID`: an implicit overwrite, a sequence number or a hashed rename would change the name-to-source correspondence without the user asking for it.

On the `dfc-windows` case (a Lenovo ThinkPad E01), `extract --dry-run` stopped on exactly this:

```
E_EXTRACT_PROFILE_INVALID: p0 jumplist_dir: /Users/Chief/AppData/Roaming/Microsoft/Windows/Recent/AutomaticDestinations/$I30 and /Users/Chief/AppData/Roaming/Microsoft/Windows/Recent/CustomDestinations/$I30 both extract to Chief/$I30
```

Each folder holds a real file named `$I30` (an independent MFT record of 4096 bytes, not the directory's index attribute), and `CustomDestinations` also holds `F18460~1.CUS` (0 bytes, another record). They are not Jump Lists. The rejection is correct; the profile asked for more than it needs. JLECmd parses only `*.automaticDestinations-ms` and `*.customDestinations-ms`.

## Decision

Narrow the two `jumplist_dir` patterns to those extensions:

- `/Users/{username}/AppData/Roaming/Microsoft/Windows/Recent/AutomaticDestinations/*.automaticDestinations-ms`
- `/Users/{username}/AppData/Roaming/Microsoft/Windows/Recent/CustomDestinations/*.customDestinations-ms`

This follows `lnk_dir`, which already extracts `*.lnk` only. No Jump List that JLECmd could read is lost, and genuine Jump Lists from the two folders have different extensions, so they cannot collide. NTFS matches names case-insensitively (chapter 15「パス指定規約」), so an upper-case extension is still extracted. The rule that rejects colliding output names is unchanged.

## Alternatives Considered

### A. Keep the two source folders apart in the output (`jumplist_dir/<user>/AutomaticDestinations/…`)

Rejected. It removes this collision but keeps extracting every file of the folders, so JLECmd's input would still contain things that are not Jump Lists (`$I30`, `.CUS` stubs). It also changes the output layout, and with it the compatibility with existing cases' `jumplist_dir` and `user_map`.

### B. On a collision, drop one file or add a sequence number

Rejected. Chapter 15 rejects both explicitly: dropping loses a file silently, and renaming changes the output-name-to-source correspondence without the user's instruction.

## Consequences

### Positive

- `extract` completes on images whose Jump List folders hold other same-named files.
- JLECmd receives only the files it parses, as with `lnk_dir`.

### Negative

- A file in those folders with another extension (damaged names, tool leftovers) is no longer copied. It can be added with an ad-hoc `--path` (chapter 15), which records it as such.
- Cases extracted earlier with the old profile keep their files; re-extracting them yields only the narrowed set.

## Revisit When

JLECmd starts parsing another extension. Windows stores Jump Lists under other names or folders that matter to the investigation.

## References

- `docs/design/15-disk-image-extraction.md`「抽出プロファイル」「パス指定規約」
- `config/extract_profiles/windows-default.yaml`
