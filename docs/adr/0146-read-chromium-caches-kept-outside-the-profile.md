# ADR-0146: Read the Chromium Caches Kept Outside the Profile, as Local Profiles

- Status: Accepted
- Date: 2026-11-05
- Scope: `docs/design/10-normalized-schema.md` 10.11, `docs/design/15-disk-image-extraction.md` 15.4, `docs/design/03`・`12`・`14`

## Context

Chapter 12 listed Opera's cache (`AppData/Local/Opera Software/Opera Stable`) as not read: that directory has no `Preferences`, so it is never found as a profile, and the extraction profile does not copy it. Looking into it showed that the same gap exists for every Chromium browser on Linux.

What the Chromium source shows (`chrome/common/chrome_paths_linux.cc` `GetUserCacheDirectory`, `chrome/browser/net/profile_network_context_service.cc`, `chrome/browser/chrome_content_browser_client.cc` `GetGeneratedCodeCacheSettings`):

- Only the HTTP cache (`Cache/Cache_Data`) and `Code Cache` are placed by `GetUserCacheDirectory`. Everything else (`GPUCache`, `Service Worker` with `ScriptCache` and `CacheStorage`, IndexedDB) stays in the profile.
- On Linux, when the profile is under `$XDG_CONFIG_HOME` (normally `~/.config`), the cache directory is the same relative path under `$XDG_CACHE_HOME` (normally `~/.cache`): `~/.config/google-chrome/Default` has its cache at `~/.cache/google-chrome/Default/Cache/Cache_Data`. A profile elsewhere keeps its cache inside. Flatpak maps the two homes to `~/.var/app/<id>/config` and `~/.var/app/<id>/cache`.
- On Windows, Chromium keeps the cache in the profile unless the `DiskCacheDir` policy or `--disk-cache-dir` moves it.
- Opera (closed source; its forums are the only evidence) keeps the Windows HTTP cache and, by the same Chromium call, `Code Cache` under `AppData/Local/Opera Software/Opera Stable`, either at `Default/` (the current layout, whose profile is `AppData/Roaming/.../Opera Stable/Default`) or directly in `Opera Stable/` (the older layout, whose profile is the `Opera Stable` directory itself).

So our Linux extraction never copied `~/.cache/<browser>`, and `chromium_cache` and `chromium_code_cache` have read nothing from Linux Chromium browsers. No sample of either location is at hand; Opera is not installed on the user's host.

## Decision

- **Chromium has local profiles, as Firefox does** (user decision, covering Opera on Windows and every Chromium browser on Linux). A directory that holds `Cache` or `Code Cache` and lies under one of the browser's local locations is a local profile. Its browser root is that local location, and `profile` is its path from there, which is the same name as the profile it belongs to (`Default`); a local profile that is the location itself takes the directory's name (`Opera Stable`), as the Opera profile rule already does. Only `chromium_cache` and `chromium_code_cache` find files in it.
- **The local locations are listed by browser** in 10.11, beside the profile locations: Opera and Opera GX under `AppData/Local/Opera Software` on Windows; `~/.cache/<name>`, the flatpak `~/.var/app/<id>/cache/<name>` and the Chromium snap's `~/snap/chromium/common/.cache/chromium` on Linux.
- **The extraction profiles copy those trees**, as they copy Firefox's local profile.

## Alternatives Considered

- **Opera only.** Linux Chromium caches would stay unread, although the source confirms their place and the mechanism is the same.
- **Find caches anywhere by their files** (any directory with `Cache/Cache_Data`). Windows profiles already hold their caches, so a rule that ignores the location would have to dedupe them, and a stray copy of a cache would become a profile. Listing the locations keeps the rule as narrow as the Firefox one.
- **Attach a local cache to its profile by reading both under one profile.** The two directories have different roots; keeping them as two profiles with the same name, joined by `profile`, is what Firefox already does, and needs no new link.

## Consequences

- Linux Chromium browsers and Opera on Windows gain `chromium_cache` and `chromium_code_cache` rows. Existing Windows profiles are unchanged.
- A local cache whose profile was not collected still yields rows; `profile` names the profile it would belong to.
- Opera's layout comes from forum reports, and Opera GX's side profiles (`_side_profiles/<id>`) are not known to have local caches. A cache moved by `DiskCacheDir` or `--disk-cache-dir`, and the Chrome snap's cache, are not found. Chapter 12 keeps these.
- `browser_dir` copies of Linux homes grow by the cache trees.

## Revisit When

- A real Opera install, or a Linux image with Chromium caches, is available to check the layout.
- Chromium moves another store to the cache directory.

## References

- ADR-0102 (Firefox's local profile), ADR-0101 and ADR-0119 (Chromium caches), ADR-0122 (Opera's profile rule)
- Chromium `chrome/common/chrome_paths_linux.cc`, `chrome/common/chrome_paths_win.cc`, `chrome/browser/net/profile_network_context_service.cc`, `chrome/browser/chrome_content_browser_client.cc`, `content/browser/storage_partition_impl.cc`
- Opera forums: topics 68523, 75168, 36989, 74391
