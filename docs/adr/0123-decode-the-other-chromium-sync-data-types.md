# ADR-0123: Decode the Other Chromium Sync Data Types That Real Profiles Hold

- Status: Accepted
- Date: 2026-11-01
- Scope: `docs/design/10-normalized-schema.md` 10.11「Chromiumの同期データ」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`

## Context

ADR-0100 decoded only `device_info`, `sessions` and the per-record `EntityMetadata` of `Sync Data/LevelDB`. Every other type's value stayed hexadecimal in `value`. Chrome 156 (two profiles) and Edge 156 were copied from a volume shadow copy to see what else is there. Beyond `device_info` and `sessions`, their latest data records were:

- Chrome: `preferences` (106), `extension_settings` (81), `search_engines` (30), `extensions` (17), `web_apps` (16), `priority_preferences` (11), `apps`, `themes`, `account_setting`, `user_consent` and `user_events`.
- Edge: `preferences` (94), `edge_hub_app_usage` (28), `extensions`, `saved_tab_group`, `user_consent` and `web_apps`.
- Every type also has a `global_metadata` record (`DataTypeState`).

The values do not share one shape:

- Most types write `PersistedEntityData` (8: `name`, 21: `EntitySpecifics`), and the type's specifics sit under its `EntitySpecifics` field.
- `user_consent`, `user_events` and `account_setting` write their specifics directly.
- `saved_tab_group` writes `SavedTabGroupData`, whose field 2 holds the specifics.
- `web_apps` is not the sync specifics. It is Chromium's local record of each installed web app (`web_app.proto`'s `WebApp`), with the sync value nested at field 1. Its times are milliseconds since the Unix epoch (the `.proto` comments, `sync/base/time.h`).
- The search engine, saved tab group, user consent and user event times are WebKit microseconds (`ToInternalValue` / `*_windows_epoch_micros`), which the sample values confirm.

The user chose:

1. Decode the types that real profiles hold, plus `DataTypeState`, and list the types without a sample in chapter 12.
2. Keep Edge's own types hexadecimal, because no `.proto` for them is public.
3. Make the meaningful times time columns.

## Decision

- **Decode per type, from Chromium's `.proto`, into the existing `chromium_sync_data` rows.** Each decoded type gets a fixed unwrap (`PersistedEntityData`, direct specifics, `SavedTabGroupData` or `WebApp`), and its value column becomes null.
- **Few new columns, chosen for filtering:** `pref_name`, `pref_value`, `extension_id`, `setting_key`, `setting_value`, `title` and `url`. Each column means one thing across types (a setting's name, an extension's ID, a display title, a URL). Everything else goes to `fields` under the protobuf field names.
- **Time columns for the times that describe an action:** search engine creation and modification, web app first install, latest install, last launch, last badging and manifest update, saved tab group creation and update, consent time, and user event time. As pattern B children they reach the timeline. Bookkeeping times (`origin_association_last_validation_check_time`) stay integers in `fields`.
- **Names only for the listed messages.** Nested messages outside the table (web app icons, sources, `progress_marker`, ...) stay hexadecimal in `fields`. This bounds the schema we transcribe to what we can verify on real data.
- **Types without a sample and Edge's own types stay hexadecimal in `value`.** Chapter 12 lists them.
- `chromium_sync_data` stays out of `capability_tags`. Most of its times are still sync bookkeeping, so the new times are reached with `query_records` and `data_type`.

## Alternatives Considered

- **Decode every type that has a `.proto`.** The types without a sample (`reading_list`, `send_tab_to_self`, `history_delete_directives`, ...) could only be checked against our own synthetic bytes. The user chose to defer them.
- **One column set per type** (a column for every search engine or web app field). This would add dozens of mostly-null columns. The filterable identifiers and the times are what queries need, and `fields` keeps the rest.
- **A capability per type.** The records already share keys, metadata and the `is_latest` logic of one LevelDB. Splitting them would duplicate that for no new behavior.
- **Decode Edge's types by field number.** Without names, the numbers would look decoded while saying nothing reliable about meaning.
- **Keep the type times in `fields` as integers** (as some `device_info` fields are). They would then never reach the timeline, and the user wanted them there.

## Consequences

- `BrowserChildTableRunner`'s `rules_version` rises, because decoded values move from `value` to columns and `fields`. `chromium_sync_data` is a pattern B capability, so `BrowserRunner`'s output does not change.
- `web_apps` gives each installed PWA's install and last launch times, including apps that are not synced.
- New Chromium fields on these messages surface as `details.unknown_fields` until the schema in the code is extended.

## Revisit When

- A profile with `reading_list`, `send_tab_to_self`, `history_delete_directives` or `shared_tab_group_data` data turns up.
- Microsoft publishes the `.proto` for its own sync types.
- Chromium changes the storage wrapper of a decoded type.

## References

- ADR-0100 (sync data), ADR-0098 (protobuf reading)
- Chromium `components/sync/protocol/persisted_entity_data.proto`, `*_specifics.proto`, `data_type_state.proto`, `chrome/browser/web_applications/proto/web_app.proto`, `components/saved_tab_groups/proto/saved_tab_group_data.proto`, `components/sync/base/time.cc`
