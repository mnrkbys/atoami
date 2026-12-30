# ADR-0299: Take Shortcuts From Documents and OneDrive

- Status: Accepted
- Date: 2026-12-30
- Scope: `docs/design/15-disk-image-extraction.md`「LNKの取り出し先」

## Context

ADR-0290 took the shortcuts of `Recent`, Startup, Desktop and Downloads and left redirected folders for later. Users keep shortcuts in Documents too, and on a host whose Desktop and Documents were moved to OneDrive neither is under the old paths.

## Decision

**`lnk_dir` adds `Users/{username}/Documents/**/*.lnk` and `Users/{username}/OneDrive*/**/*.lnk`** as `optional_per_user_paths`. Nothing below `OneDrive*` is named, because the folder names follow the display language.

A shortcut that OneDrive keeps only in the cloud is extracted like any file; the extraction does not single it out. What such a file reads as has not been observed. With synthetic input, LECmd reports a file of zeros as a parse error (`W_LECMD_ERROR`, one warning per reason with a count) and skips a 0-byte file without a message.

## Alternatives Considered

### Name the Desktop and Documents folders below OneDrive

Rejected. The names differ by language, and the rest of OneDrive holds shortcuts of the same interest.

### Skip cloud-only files at extraction

Not done. No real image with such a shortcut has been seen.

## Consequences

- Checked with synthetic images only. The development samples have no shortcuts in these folders.
- A run with no readable shortcut fails, as before (`Recent` normally holds readable ones).

## References

- [ADR-0290](0290-keep-shortcuts-at-their-volume-paths.md)

## Revisit When

Cloud-only shortcuts produce many warnings on real images.
