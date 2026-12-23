# ADR-0003: Globbing Alternate Data Stream Names in Extract Profiles

- Status: Accepted
- Date: 2026-08-25
- Scope: `docs/design/15-disk-image-extraction.md`「代替データストリーム（ADS）の指定」

## Context

Extract profiles address an NTFS alternate data stream as `<path>:<stream>`. The original rule required the stream name to be a literal: `*`, `?`, and `[` were rejected with `E_EXTRACT_PROFILE_INVALID` while the path part in front of the colon accepted globs. That was sufficient for the two streams the notation was introduced for, `/$Extend/$UsnJrnl:$J` and `/$Secure:$SDS`, whose names are fixed by NTFS itself.

Prefetch created by an executable that lives in an alternate data stream cannot be addressed this way. When `C:\work\host.txt:payload.exe` runs, Windows builds the prefetch name from the executable's file-name component, producing `C:\Windows\Prefetch\HOST.TXT:PAYLOAD.EXE-A1B2C3D4.pf`. Because that name contains a colon, NTFS stores it as the named stream `PAYLOAD.EXE-A1B2C3D4.pf` on a base file `HOST.TXT`, leaving the unnamed stream empty. Neither half of the name is knowable before the volume is examined: the base file name is attacker-chosen and the eight-hex suffix is derived from the full path. The existing `/Windows/Prefetch/*.pf` target matches only the base file, which does not end in `.pf`, so this execution evidence was silently absent from every extracted `prefetch_dir`.

The output naming rule was coupled to the same restriction. A file extracted from an alternate data stream is written under the stream name alone, which is unique precisely because the profile author named one stream on one path.

## Decision

Accept globs in the stream part of a profile path, and split the ADS notation into two forms whose behavior differs in the two places the literal-only assumption was load-bearing.

A **literal** stream (`/$Secure:$SDS`) requests one named object. It keeps the existing output name — the stream name alone — and a missing stream still records `W_EXTRACT_TARGET_MISSING`.

A **globbed** stream (`/Windows/Prefetch/*:*.pf`) is a search. Its output name is `<base file name>__<stream name>`, and a profile target that matches nothing records no warning. Ad-hoc `--path` extraction still reports zero matches, because there the pattern was typed for this one run and "nothing matched" is the answer the operator asked for.

Stream matching is case-insensitive and lives in `ImageSource`, alongside the path matching it mirrors. Explicit `::$DATA` remains rejected, and a stream target on a non-NTFS volume is still skipped with a reason rather than failing the extraction.

`config/extract_profiles/windows-default.yaml` gains `/Windows/Prefetch/*:*.pf` on the existing `prefetch_dir` target. The extracted name ends in `.pf`, so PECmd consumes it from the same directory as ordinary prefetch with no runner change.

## Alternatives Considered

### A. Keep the literal-only rule and add a separate profile key for ADS discovery

Rejected. A key such as `ads_paths` would express the same selection as `<path glob>:<stream glob>` in a second syntax, and every consumer — profile validation, planning, ad-hoc `--path` extraction — would carry both. The colon notation already exists and reads correctly for this case.

### B. Name globbed output by the stream name alone, as literal streams are named

Rejected. It produces a name indistinguishable from ordinary prefetch, which is superficially attractive, but uniqueness stops being a property of the profile and becomes a property of the volume: two base files carrying the same stream name collide, and the design forbids resolving collisions by implicit overwrite or renaming. It also discards the carrier file name, which is itself the finding — an ADS artifact is interesting because of what it was hiding inside.

### C. Warn on a globbed stream that matches nothing, as for a literal one

Rejected. Execution from an alternate data stream is rare, so this warning would appear on essentially every healthy Windows image. `W_EXTRACT_NO_MATCHING_PROFILE` was already excluded from `status.json` aggregation for the same reason: a warning that fires in the normal case teaches operators to skip the warning list.

### D. Special-case prefetch in the extractor instead of extending profile syntax

Rejected. It contradicts「抽出対象は宣言的なYAML（抽出プロファイル）で定義し、コードに埋め込まない」, and the same shape recurs for any artifact whose NTFS name is chosen at runtime.

## Consequences

### Positive

- Prefetch recorded for ADS-hosted executables reaches `prefetch_dir`, and PECmd parses it unchanged.
- The carrier file name survives in both the extracted file name and `files[].source_path`, so the hiding place is recoverable from the manifest after `prune-extracted`.
- Ad-hoc `--path` extraction gains stream globbing from the same change, since it shares the pattern splitter.

### Negative

- Two output-naming rules now exist for one notation, and which applies depends on whether the stream part contains a glob character.
- Planning a stream glob reads one MFT record per base file matched by the path part, so a broad path glob costs more than a literal path.
- Absence is no longer reported for globbed streams: a profile whose stream pattern is simply wrong looks identical to a volume that genuinely has no such stream.

## Revisit When

A third naming rule is proposed for the same notation, or an artifact requires the unnamed and named streams of one file to be extracted together — either would mean the colon notation is carrying more meaning than one syntax should.

## References

- `docs/design/15-disk-image-extraction.md`「代替データストリーム（ADS）の指定」「ADSに記録されるPrefetch」
- `docs/design/15-disk-image-extraction.md`「パス指定規約」「プロファイル選択」
- `config/extract_profiles/windows-default.yaml`
