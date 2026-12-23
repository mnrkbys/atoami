# ADR-0102: Read Firefox's cache2 In-House, Every Entry File, and Find It in the Local Profile

- Status: Accepted
- Date: 2026-10-28
- Scope: `docs/design/03-data-model.md`, `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md` 10.11, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/design/15-disk-image-extraction.md`, `docs/mcp/02-query-contract.md`, `config/extract_profiles/`, `config/mcp.yaml`, `artifact_processor/runners/browser/`

## Context

After Chromium's HTTP cache (ADR-0101), the user chose Firefox's `cache2` and IndexedDB; this record covers `cache2`. Firefox keeps it outside the profile the project already reads: in the local profile (`AppData/Local/Mozilla/Firefox/Profiles/<name>` on Windows, `.cache/mozilla/firefox/<name>` on Linux), a directory with no `prefs.js` or `places.sqlite`. The extraction profiles copy only the roaming tree, and profile detection only finds directories with those files.

Each cache entry is one file in `cache2/entries/`, named by the SHA-1 of its key: the data, then the metadata (chunk hashes, a header of version, fetch count, last fetched and modified times, frecency, expiration and flags, the key, and `name\0value\0` elements such as `response-head`, `request-method` and `security-info`), then a trailer giving where the metadata starts (`netwerk/cache2/CacheFileMetadata.*`, mozilla-firefox/firefox commit `89415c1695a2dce8bac4ede24d1e095ec49a725d`). Version 4 adds a second trailer word and optional encryption at rest, off by default, with the key in the profile's keystore. `doomed/` holds entries already discarded but not yet removed, and `trash<n>/` directories hold a cleared cache waiting to be deleted.

The 2018 Firefox 59 of the magnet ctf corpus holds 4,708 entries (version 3, one trailer word); the user's current Firefox 158 holds 1,035 in `entries/` and 870 in `doomed/` (version 4, none encrypted). A prototype read every one. Every file name in `entries/` matched the SHA-1 of its key; the files in `doomed/` have decimal names, given by `rand()` when Firefox dooms an entry (`CacheFileIOManager.cpp`). The entry files do not hold the latest access statistics: current Firefox updates the last-fetched time and fetch count only in memory on a cache hit (`CacheFileMetadata::OnFetched`) and keeps the current values in `cache2/index` and its journal `index.log`, from which it restores them when it opens an entry (`CacheFile.cpp`).

## Decision

- **Read `cache2` in-house as `firefox_cache`**, one row per file in `entries/`, `doomed/` and `trash<n>/`, with a `location` column. A file's name is kept as its source; it is the key's SHA-1 (`entry_hash`) only when it has that form.
- **Read the index's statistics separately**: `cache2/index` of the current version 0x0D, with `index.log` applied over it, gives `index_*` columns (last fetched as a time, fetch count, frecency, content type, flags) on the rows of `entries/` whose name matches a record. The entry file's own `last_fetched` and `fetch_count` stay as written, documented as possibly stale. `doomed/` and `trash<n>/` files are never given index statistics, since a current entry with the same key is a different generation.
- **Find the local profile**: a directory holding `cache2` is a Firefox profile too, under its own browser root, and its `profile` name equals the roaming profile's, so the two are joined on it. Add the local trees to the extraction profiles (Windows `AppData/Local/Mozilla/Firefox`; Linux `.cache/mozilla/firefox` and its snap and flatpak places).
- **Decode the key and the metadata**: the URL and the key's tags (anonymous, private, origin attributes such as the partition key, the `~` value), the header fields with the three times as pattern-B children, the response head with status and content columns, and every element as a JSON object.
- **Do not store the data** (the user's choice, as for Chromium): its size and SHA-256, with the file itself as its location.
- **Keep an encrypted entry as a row** with its data size and nothing else; it is not decrypted.
- **Register the cache for `query_by_intent` under `web_activity`**, as ADR-0101 does.

## Alternatives Considered

- **Only `entries/`.** The doomed and trash entries are files the browser has not removed yet, often the ones an investigation needs (a cache cleared just before seizure); reading them is not carving.
- **Only the entry files' statistics.** Simpler, but a cache hit after the last metadata write would be missing from the timeline.
- **Index statistics instead of the file's.** The file's values are what was written with the entry; keeping both, with their provenance, lets a reader see the difference.
- **Read older index versions.** Firefox itself discards an index of another version and rebuilds it from the entry files; the project does not reconstruct those layouts.
- **Treat the local profile as part of the roaming one by name.** It would need a lookup across two browser roots; giving it the same `profile` keeps detection per directory and lets readers join.
- **Decrypt encrypted entries.** That would need the profile's keystore and is a different problem; the feature is off by default.

## Consequences

- Investigations get Firefox's fetch history from the cache, including discarded and cleared entries, with hashes for matching the bodies, and the latest fetch time from the index where the index is current.
- Extracting a Windows image now copies `AppData/Local/Mozilla/Firefox` (the cache can be hundreds of megabytes).
- Firefox's IndexedDB remains in chapter 12 until its own design.

## Revisit When

- Firefox changes the entry format (a version above 4) or enables cache encryption by default.
- An investigation needs the cache index or the `security-info` decoded.

## References

- ADR-0093 (Parse Browser SQLite and JSON Files In-House, Not with Hindsight)
- ADR-0101 (Read Chromium's Blockfile HTTP Cache In-House, from the Index, Without the Bodies)
- Firefox `netwerk/cache2/CacheFileMetadata.h`, `CacheFileMetadata.cpp`, `CacheFileUtils.cpp`, `CacheFileChunk.h`, `modules/libpref/init/StaticPrefList.yaml` (mozilla-firefox/firefox commit `89415c1695a2dce8bac4ede24d1e095ec49a725d`)
