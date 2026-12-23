# ADR-0158: Store Chromium's Content Settings and Permission Actions from `Preferences`

- Status: Accepted
- Date: 2026-11-11
- Scope: `docs/design/10-normalized-schema.md` 10.11, `docs/design/05`・`08`・`12`・`14`, `docs/mcp/02-query-contract.md`

## Context

`docs/design/12-open-issues.md` left the whole of `Preferences` unread except the extensions (`chromium_extensions`). The user has chosen to read the part that records what a profile did with sites: `profile.content_settings`. It holds per-site settings and counters that no other file keeps (site engagement scores, media playback, notification and permission decisions, tracker and cookie-control metadata), several with their own times.

What the Chromium source shows (`components/content_settings/core/browser/content_settings_pref.cc`, `components/permissions/permission_actions_history.cc`, `components/site_engagement/content/site_engagement_score.cc`, `chrome/browser/media/media_engagement_score.cc`), and what our samples show (Magnet CTF 2018 Chrome 56 and 65; the Lenovo image's Chrome 126 to 127, Edge 126 to 127, Opera and Guest/System profiles; the Windows 10 image's Chrome 145 and Edge 149; the user's own host):

- **Exceptions.** `profile.content_settings.exceptions.<type>.<"primary,secondary">` holds one object per pattern pair, with `setting` (any JSON value: an integer for a plain permission, an object for the engagement and metadata types) and, depending on the type and version, `last_modified`, `expiration`, `last_used`, `last_visit` (each `base::TimeToValue`, a decimal string of microseconds since 1601), `lifetime` (`base::TimeDeltaToValue`, a decimal string of microseconds, a duration), `model` (the session model, an integer) and a few flags (`decided_by_related_website_sets`, `autorevocation_bypassed_by_user`). About 130 types exist; a profile holds values for about 20 (`trackers_data`, `media_engagement`, `site_engagement`, `cookie_controls_metadata`, `client_hints`, `app_banner`, `permission_autoblocking_data`, `fedcm_*`, `notifications`, `hid_chooser_data`, `durable_storage`, `automatic_downloads`...). Newer versions and Edge add types, so a list of types would go stale. Every sample entry has `last_modified` and `setting`; `expiration` and `lifetime` appear in some; `last_used`, `last_visit` and `model` appear in none.
- **Values that are not types.** Under `exceptions`, a non-object value (`has_migrated_local_network_access: true`) is a migration flag, not a type.
- **Times inside `setting`.** `site_engagement` keeps `lastEngagementTime` and `lastShortcutLaunchTime`, and `media_engagement` keeps `lastMediaPlaybackTime`, as JSON doubles holding `base::Time::ToInternalValue()`, microseconds since 1601. They are written as `1.3363300264170952e+16` or `13363300264170952.0`, so a double read as a float loses microseconds.
- **Permission actions.** `profile.content_settings.permission_actions.<type>` is an array; an item has `action` (a `PermissionAction`), `time` (`base::TimeToValue`) and, since M96, `prompt_disposition` (a `PermissionPromptDisposition`). The site is not recorded.
- **Secure Preferences.** None of the samples holds `content_settings` there.

## Decision

- **`chromium_content_settings`: one row per `exceptions.<type>.<key>` object.** Columns `content_type`, `primary_pattern`, `secondary_pattern`, `setting`, `lifetime`, `model`, and the times. Every type is read; none is named in the code.
  - The key is split at the first `,` (Chromium builds it as `primary + "," + secondary` and parses it by splitting at `,`). A key without a `,` is the primary pattern and the secondary is null.
  - `setting` is the JSON text of the value, so `1` and `{"rawScore":3.5}` are both text. A number keeps the literal the file wrote (`0.1234567890123456789`, `1.3363300264170952e+16`), not a float's rendering, so the text can be compared with the file.
  - `lifetime` is an INTEGER of microseconds (a duration, not a time). The file holds it as a decimal string; the runner reads the digits.
  - The times make it pattern B: `last_modified`, `expiration`, `last_used`, `last_visit` (`webkit_us`), plus the three inside `setting` for the two types that have them (`last_engagement_time`, `last_shortcut_launch_time`, `last_media_playback_time`). Those are read from the digits of the JSON number as an integer count of microseconds (the fraction below a microsecond is dropped), by the rule that conversion is done on integers. Other values inside `setting` stay in the JSON.
  - A key of the object that is not one of these goes to `details.undeclared_keys`.
- **`chromium_permission_actions`: one row per array item.** Columns `content_type`, `permission_action` (the item's `action`; `action` is a reserved column name), `prompt_disposition`, `time` (`webkit_us`, one time, pattern A). `prompt_disposition` is null before M96. Both enumerations stay numeric; the design document lists the names Chromium gives the numbers.
- **A value under `exceptions` that is not an object is not a row**, and neither is an entry under a type that is not an object. No warning: they are not data of the capability. A container (`exceptions`, `permission_actions`) that is not an object makes the file invalid for the capability (`W_BROWSER_JSON_INVALID`), as for the other JSON capabilities.
- **Keys of `content_settings` other than `exceptions` and `permission_actions`** (`pref_version`, `enable_quiet_permission_ui`...) are not stored.
- **Only `Preferences` is read.** No sample has `content_settings` in `Secure Preferences`. `chromium_extensions` reads both because extensions live in both.
- `last_used`, `last_visit` and `model` are covered by synthetic files only: no sample holds them.

## Alternatives Considered

- **Name the types and store the engagement types in their own capabilities.** It gives typed columns for `rawScore` or `visits`, but needs a list that goes stale with every release and Edge's `edge_*` additions, and splits one structure across capabilities. The setting is kept as JSON, and the investigator filters on `content_type`.
- **Read only the types the samples hold, or only the permission types.** The remaining types are the ones that cannot be listed in advance; skipping a type silently would hide evidence.
- **Turn the enumerations into names.** 10.11 keeps enumerations and bit fields numeric so that an unknown number from a newer version is not lost or misnamed. The names are in the design document.
- **Read the doubles as floats and convert.** A double near 1.3e16 has a spacing of 2 microseconds, and Python's `repr` of it is not what the file wrote; reading the digits keeps what the file says.
- **Warn on non-object values under `exceptions`.** They appear in healthy profiles, so a warning would be noise.

## Consequences

- Two new capabilities. `BrowserChildTableRunner` (`chromium_content_settings`) and `BrowserRunner` (`chromium_permission_actions`) raise their `runner_version`.
- `last_modified` is the last change of the entry, which for engagement and metadata types is updated by the browser itself, not only by a user decision; the per-type times inside `setting` are what show use.
- A profile with tens of thousands of tracker entries gives that many rows (`trackers_data` has 430 in the Lenovo samples); the query layer's `content_type` filter is the way to narrow them.
- The permission-action history drops items older than 90 days only from the array of the type a new action is recorded for (Chromium cleans no other array), so older items can remain and the reader does not exclude them by age. It has no site.

## Revisit When

- A sample holds `content_settings` in `Secure Preferences`, or `last_used`, `last_visit` or `model`.
- The investigation needs typed columns for one type's `setting` (consider a child capability for that type).
- Chromium changes how the pattern pair is written or the permission-action fields.

## References

- ADR-0145 (a JSON capability read in place), ADR-0082 (pattern B), ADR-0093 (in-house browser files)
- Chromium `components/content_settings/core/browser/content_settings_pref.cc`, `components/permissions/permission_actions_history.cc`, `components/permissions/permission_uma_util.h`, `components/permissions/permission_uma_constants.h`, `components/site_engagement/content/site_engagement_score.cc`, `chrome/browser/media/media_engagement_score.cc`, `tools/metrics/histograms/metadata/permissions/enums.xml`
