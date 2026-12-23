# ADR-0100: Read Chromium's Sync Data, Decoding Devices, Sessions and Sync Metadata

- Status: Accepted
- Date: 2026-10-28
- Scope: `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md` 10.11, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`, `config/mcp.yaml`, `artifact_processor/runners/browser/`

## Context

The user chose Chromium's sync data among the remaining LevelDB stores (ADR-0099), with the decoding limited to a few data types. `Sync Data/LevelDB` holds, for every synced data type, the local copy of each entity (`<type>-dt-<storage key>`), its sync metadata (`-md-`, an `EntityMetadata` protocol buffer) and the type's state (`-GlobalMetadata`); account-bound storage adds an `A-` prefix (`components/sync/model/blocking_data_type_store_impl.cc`, commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`). Each type has its own protocol buffer; `components/sync/protocol/` has 64 of them, and Edge writes types of its own.

Two types carry what an investigation looks for: `device_info` (every device syncing to the account: name, model, OS, last update) and `sessions` (the windows and tabs open on those devices, this device included, each tab with its navigations: URL, title, time, transition). The user's current Chrome 156 (two profiles) and Edge 156 hold 6,544 data and metadata puts; 110 device_info puts, 1,361 session headers and 1,597 tabs with 4,143 navigations, and 2,771 metadata records all read as their protos. Edge adds fields 1000, 1001 and 1014 not in Chromium's protos. Session storage keys are binary (a pickle).

## Decision

- **Two capabilities**, as for SNSS (ADR-0094): `chromium_sync_data` with every record, and `chromium_sync_navigations` with one row per navigation of every `sessions` tab record, so the synced devices' browsing is a timeline of its own. A navigation belongs to the device its `session_tag` names: this device's own session is written to the same store (`SessionSyncBridge`), so a row is not by itself evidence of another device.
- **Decode `device_info`, `sessions` and `EntityMetadata`** into columns and a `fields` JSON column for the rest; keep the values of every other type and of `-GlobalMetadata` as hexadecimal. Unknown fields go to `details.unknown_fields`, unreadable values to `details.unparsed_value` without a warning, as in ADR-0098.
- **The times an investigation uses are columns** (metadata creation and modification, device last update, sync-session start, tab last active: pattern B; navigation time: the navigation rows' time axis), all milliseconds since 1970 written by the device that created them. Other timestamps kept in `fields` (some in microseconds since 1601) stay as the integers written.
- **Navigation rows repeat with their tab records.** Every put of a tab record, overwritten or not, gives its navigations; `is_latest` comes from the tab record.
- **Only the navigations are registered for `query_by_intent`.**

## Alternatives Considered

- **Decode every sync type.** 64 protocol buffers, most of them holding data already stored elsewhere in the profile (preferences, extensions, bookmarks) or rarely present; the cost is out of proportion. They stay as hexadecimal and in chapter 12.
- **Navigations as a JSON column of the tab row.** One capability fewer, but the navigation times would be invisible to the time-based tools.
- **Only the latest tab records' navigations.** Fewer duplicate rows, but older records show tabs and navigations the device has since closed, the same history the other LevelDB capabilities keep.

## Consequences

- An investigation sees which devices sync with the profile's account and what each had open, with times from its own clock; which device a navigation belongs to is read from its `session_tag`.
- Navigation rows repeat across overwritten tab records; `is_latest` and the tab's `record_offset` tell them apart.
- Other sync types are reachable only as hexadecimal until a later decision decodes them.

## Revisit When

- An investigation needs another sync type decoded (history, typed URLs, passwords' metadata, send-tab-to-self and the like).
- Chromium changes the store's key layout or the `sessions` and `device_info` protos.

## References

- ADR-0094 (Parse Chromium Session Files (SNSS) In-House, One Row per Command)
- ADR-0098 (Read Extension Storage, Service Workers and Notifications from Chromium's LevelDB)
- ADR-0099 (Read Extension State, Site Characteristics and the GCM Store from Chromium's LevelDB)
- Chromium `components/sync/model/blocking_data_type_store_impl.cc`, `data_type_store_backend.cc`, `components/sync/protocol/device_info_specifics.proto`, `session_specifics.proto`, `tab_navigation.proto`, `entity_metadata.proto`, `data_type_state.proto`, `components/sync/base/data_type.cc` (commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`)
