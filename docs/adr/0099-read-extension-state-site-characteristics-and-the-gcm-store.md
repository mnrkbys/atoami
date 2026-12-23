# ADR-0099: Read Extension State, Site Characteristics and the GCM Store from Chromium's LevelDB

- Status: Accepted
- Date: 2026-10-28
- Scope: `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md` 10.11, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`, `config/mcp.yaml`, `artifact_processor/runners/browser/`

## Context

After extension storage, Service Workers and notifications (ADR-0098), the user chose the rest of a Chromium profile's LevelDB stores except `shared_proto_db` and the old File System origins: extension state, rules and scripts, the site characteristics database, the GCM store and sync data. Sync data holds 64 kinds of protocol buffer and is designed separately; this record covers the other three. The sources are at Chromium commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`.

- **Extension state, rules and scripts** (`extensions/browser/state_store.cc`) are `extensions::StateStore`s: one LevelDB per profile in the value-store format of the extension storage areas, keyed `<extension id>.<name>`. The user's current Chrome and Edge 156 hold 34,047 records, almost all `alarms` and `context_menus` (JSON).
- **Site characteristics** (`components/performance_manager/persistence/site_data/`) records, per host, the time the site was last loaded and when it last changed its favicon or title or played audio in the background, with how long each was observed. The key is the MD5 of the host name, so the host itself is not stored; the times are seconds since 1970.
- **The GCM store** (`google_apis/gcm/engine/gcm_store_impl.cc`, `components/gcm_driver/registration_info.cc`, `components/gcm_driver/crypto/gcm_key_store.cc`) keeps the push registrations and instance-ID tokens of apps and sites, the ids and expiry of received messages (not their content), check-in data and, in `Encryption`, the push encryption keys. Its values are text with `=`, `#` and `|` separators, a few protocol buffers and microseconds since 1601. The current profiles hold 8,981 records, 8,383 of them received-message entries.

## Decision

- **Extension state, rules and scripts join `chromium_extension_storage`** as the areas `state`, `rules` and `scripts`, with the extension id and setting name split from the key at the first `.`. They are the same format and answer the same question (what an extension keeps), so a separate capability would only split one query in two.
- **`chromium_site_characteristics`** keeps every record, with the host's MD5 as written and all five times as pattern-B children. The host is not guessed; a reader joins on an MD5 computed from host names in other rows.
- **`chromium_gcm_store`** keeps every record of `GCM Store` and `GCM Store/Encryption`, splits the registration, token and message values into columns where they have the documented separators, and keeps every value as written as well. The device token and the encryption keys are stored as hexadecimal, neither decrypted nor masked, as other binary columns are. No receipt time is computed from a message's expiry.
- **Only site characteristics is registered for `query_by_intent`**: its last-loaded time is a trace of a visit. The GCM times are the browser's own housekeeping, and extension state has no time.

## Alternatives Considered

- **A separate capability for extension state.** Its rows have the same columns and meaning as the storage areas; one capability with an `area` column is simpler to query.
- **Resolve site-characteristics hosts by hashing the host names in the profile's history.** That would add a guessed column and a dependency between capabilities; the MD5 already lets a reader make the join.
- **Leave the GCM values unsplit.** Shorter, but the app ids, tokens and validation times are what an investigation looks for, and the separators are fixed by the source.
- **Mask the push encryption keys.** The project stores evidence as written (passwords and cookies are stored encrypted, not hidden); access is governed by the result store, not by the parser.

## Consequences

- Extension investigations see an extension's alarms, menus, declarative rules and user scripts beside its stored settings.
- Site visits get a further timestamp source, joinable only through an MD5 of the host.
- Push registrations name the sites and apps that can wake the browser; the GCM store does not show what was pushed.
- Sync data remains in chapter 12 until its own design.

## Revisit When

- The value-store, site-data or GCM formats change at a later Chromium revision.
- An investigation needs the host names of site characteristics resolved by the tool.

## References

- ADR-0096 (Read LevelDB In-House and Keep Every Record of Local and Session Storage)
- ADR-0098 (Read Extension Storage, Service Workers and Notifications from Chromium's LevelDB)
- Chromium `extensions/browser/state_store.cc`, `components/performance_manager/persistence/site_data/`, `google_apis/gcm/engine/gcm_store_impl.cc`, `components/gcm_driver/` (commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`)
