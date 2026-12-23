# ADR-0098: Read Extension Storage, Service Workers and Notifications from Chromium's LevelDB

- Status: Accepted
- Date: 2026-10-28
- Scope: `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md` 10.11, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`, `config/mcp.yaml`, `artifact_processor/runners/browser/`

## Context

After IndexedDB (ADR-0097), a Chromium profile still holds about a dozen LevelDB directories. The user chose, of those, the ones with the most investigative value for the least decoding: the extensions' `chrome.storage` areas, the Service Worker database and the notification database.

- **Extension storage** (`components/value_store/leveldb_value_store.cc`, `extensions/browser/api/storage/value_store_util.cc`, commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`): one LevelDB directory per extension and area, keys are setting names, values JSON text. A malicious extension's configuration and collected data sit here.
- **Service Workers** (`components/services/storage/service_worker/service_worker_database.cc` and `.proto`): prefixed text keys with a storage key and decimal ids; registrations and resources are protocol buffers. A registration names the scope and script a site left running in the background, with the last update check and the script's response time.
- **Notifications** (`content/browser/notifications/notification_database.cc`, `notification_database_data.proto`, `notification_database_resources.proto`, `notification_database_conversions.cc`): a protocol buffer per notification with its title, body, clicks, close reason and times, and one with its images. `creation_time_millis` is, despite its name, microseconds since 1601. The notification's `data` is a Blink serialized value, the same format ADR-0097 decodes.

The user's current Chrome 156 (two profiles) and Edge 156 hold 15,505 extension-storage records (every key UTF-8, every value JSON) and 11,351 Service Worker records (1,727 registrations, all readable as the proto, 9 with a partitioned storage key); their notification databases are empty. The 2018 Chrome of the magnet ctf corpus has a Service Worker database and empty extension areas.

## Decision

- **Three capabilities on the LevelDB reader of ADR-0096**, each with every record and `is_latest`: `chromium_extension_storage`, `chromium_service_workers` and `chromium_notifications`.
- **Extension values stay as written.** The JSON text is stored without parsing it again; the area and the extension id come from the directory.
- **Protocol buffers are read in-house** from the `.proto` files: the fields an investigation uses become columns, the rest of a registration goes into a `fields` JSON column, and fields of unknown numbers are kept in `details`. Unreadable values are kept as hexadecimal without a warning, as Local Storage's metadata is (ADR-0096).
- **Every stored time is a time column** (Service Worker: last update check, script response; notification: creation, the site's timestamp, show trigger), so both capabilities are pattern B. Durations (time until first click and the like) stay integers; no time is computed from them.
- **The notification's `data` is decoded** with ADR-0097's decoder into the same JSON form; its images are stored as hexadecimal (the user's choice).
- **Service Workers and notifications are registered for `query_by_intent`**, extension storage is not (it has no time).

## Alternatives Considered

- **One generic capability for every LevelDB directory, with raw keys and values.** It would cover the other stores too, but the rows would have no meaning until each store is decoded, as ADR-0096 found.
- **A protocol buffer library with the `.proto` files compiled in.** It would need generated code and a dependency for two messages, and it rejects a message with a missing required field instead of keeping what it can read.
- **Notification images as their sizes only.** Smaller rows, but the icons are a few kilobytes and reading them back out of a compressed table is awkward. The user chose hexadecimal.
- **Parse the extension values into JSON columns.** They are already JSON text; parsing them again adds nothing and a value that is not valid JSON would need a second rule.

## Consequences

- An investigation sees what each extension stored, which sites registered background workers and when they were last checked, and which notifications a site showed and whether the user clicked them.
- The notification design is checked only on synthetic data until a profile with notifications is available.
- The remaining LevelDB stores (extension state and rules, sync data, GCM and others) stay in chapter 12.

## Revisit When

- Chromium changes the Service Worker database version (now 2) or the notification protos.
- An investigation needs a field kept only in `fields` or `details` as a column.

## References

- ADR-0096 (Read LevelDB In-House and Keep Every Record of Local and Session Storage)
- ADR-0097 (Decode Chromium IndexedDB Records In-House, with Values as JSON)
- Chromium `components/value_store/`, `extensions/browser/api/storage/`, `components/services/storage/service_worker/`, `content/browser/notifications/` (commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`)
