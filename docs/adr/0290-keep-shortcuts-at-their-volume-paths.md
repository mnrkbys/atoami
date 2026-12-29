# ADR-0290: Keep Shortcuts at Their Volume Paths

- Status: Accepted
- Date: 2026-12-29
- Scope: `docs/design/15-disk-image-extraction.md`「プロファイル」「版によって無い対象（optional_paths）」

## Context

The default profile took only `Recent/*.lnk`, flattened to `<username>/<name>`. Shortcuts in the Startup, Desktop and Downloads folders matter to an investigation (persistence, delivered files). Taking several folders into one flat folder makes equal names likely, and a collision rejects the whole extraction plan (ADR-0049).

## Decision

**`lnk_dir` sets `preserve_paths: true`** and takes `Recent`, Startup (per user and `ProgramData`), Desktop and Downloads; `Users/Public` is covered as a user directory. Desktop and Downloads are searched in subfolders, Startup is not.

**A profile target takes `optional_per_user_paths`**, expanded as `per_user_paths` but silent when no user has a match. Startup and Downloads shortcuts are normally absent.

## Alternatives Considered

### A separate artifact type or target folder per location

Rejected. It adds types or output rules where the existing `preserve_paths` already says where a file was.

### Put the new patterns in `optional_paths` with `*` for the user

Rejected. It would extract them without `metadata.user_map`.

## Consequences

- `source_file` of `lnk_access` changes for `Recent` too.
- A custom profile is not affected.

## Revisit When

Redirected folders (for example under OneDrive) are needed.
