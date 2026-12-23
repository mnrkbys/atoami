# ADR-0144: Read the Older Address Layouts of `Web Data`, Merging the Same-Shaped Tables into the Existing Capabilities

- Status: Accepted
- Date: 2026-11-05
- Scope: `docs/design/10-normalized-schema.md` 10.11, `docs/design/05`・`08`・`12`・`14`, `docs/mcp/02-query-contract.md`

## Context

ADR-0122 stored only the version 134 address layout of `Web Data` (`addresses` and `address_type_tokens`). Older files yield `W_BROWSER_TABLE_ABSENT`, and chapter 12 listed the older layouts as not stored. ADR-0122's Revisit When named a populated older file. The user has now chosen to read them anyway. Chrome 130 (schema version 134) shipped in late 2024, and images of hosts that last ran an older browser are common in cases. The user also chose to read the Google Payments server addresses and the trash table of the same era.

What the Chromium source shows (`components/autofill/core/browser/webdata/addresses/address_autofill_table.cc` and the older `autofill_table.cc`, checked by the schema version in each commit):

- **Version 112 and earlier:** `autofill_profiles` has one row per address, with flat columns (company, street, city, state, zip, sorting code, country, `origin`, `language_code`, `use_count`, `use_date`, `date_modified`, and over time `label`, `disallow_settings_visible_updates`, `validity_bitfield`, `is_client_validity_states_updated`). Side tables are keyed by `guid` without a primary key: `autofill_profile_names`, `_emails`, `_phones`, `autofill_profile_addresses` (structured street tokens with a `*_status` column for each, version 88 and later) and `autofill_profile_birthdates` (version 102 and later). A side table can hold several rows per address. `autofill_profiles_trash` holds the `guid` of profiles deleted on the device whose deletion had not been synced. It was dropped at version 99.
- **Versions 107 to 133:** `contact_info` (account addresses, from version 107) and `local_addresses` (device addresses, from version 113) have the same columns as the later `addresses` except `record_type`. Each has a `*_type_tokens` table with the same columns as `address_type_tokens`. A profile lives in exactly one of them; they are separate stores, not mirrors. At version 113, Chromium copied every `autofill_profiles` row into `local_addresses` and emptied the old tables, and it dropped them at version 114.
- **Version 134:** Chromium renamed `contact_info` to `addresses`, copied `local_addresses` into it, and set `record_type` to 1 for the account rows and 0 for the device rows.
- **Server addresses:** `server_addresses` (the Google Payments addresses: recipient, street lines, postal code, phone) with `server_address_metadata` (`use_count`, `use_date`, `has_converted`), joined by `id`. Both were dropped at version 121. Their `use_date` is microseconds since 1601 (`ToInternalValue`), unlike the seconds of every other address time.
- **Edge:** Every Edge `Web Data` we hold (versions 128 and 149, from the Lenovo and Windows 10 images) also has `edge_server_addresses` and `edge_server_addresses_type_tokens`, with the version 132 `contact_info` columns. No public description of them exists, and all of them have zero rows.
- The address times are Unix seconds in every version and table except `server_address_metadata.use_date`.

## Decision

- **A catalog item may read several tables of the same shape (`tables`).** The rows carry `source_table`, and their identity becomes `(source_file, source_table, row_id)`, because the `rowid` of two tables in one file collide. `chromium_addresses` reads `addresses`, `local_addresses`, `contact_info` and `edge_server_addresses`; `chromium_address_tokens` reads the four `*_type_tokens` tables (user decision). `record_type` is stored as written: null for the tables that lack the column. It is not derived from the table name, although Chromium's own migration does exactly that.
- **A catalog item may declare the versions that have its tables (`table_versions`).** A file outside that range that lacks the tables gives no rows without `W_BROWSER_TABLE_ABSENT`. Without this, every current profile would warn for each capability that reads a dropped table.
- **`chromium_autofill_profiles`: one row per address of the version 112 and earlier layout, with the side tables as JSON columns** (user decision). The row is the `autofill_profiles` row. `names`, `emails`, `phones`, `structured_address` and `birthdates` hold the side tables' rows for that `guid` as JSON arrays of objects, each keeping the side table's own column names. `in_trash` records whether the `guid` is in `autofill_profiles_trash`. A `guid` that appears only in the trash table or a side table still becomes a row, so no row of the file is dropped. The capability is a format of its own, because what a row is cannot be declared as one table with joins.
- **`chromium_server_addresses`: `server_addresses` joined with `server_address_metadata`**, through the existing catalog joins. `use_date` is declared `webkit_us`.
- `chromium_addresses`, `chromium_address_tokens`, `chromium_autofill_profiles` and `chromium_server_addresses` are each validated with synthetic files built from the source's schemas. Our only older samples (version 128) have empty address tables.

## Alternatives Considered

- **One capability per table** (`chromium_local_addresses`, `chromium_contact_info`, `chromium_edge_server_addresses` and their token tables). The catalog would not change, but an investigator would have to know the schema version to know where to ask. The tables are the same shape and Chromium itself merges them.
- **Fill `record_type` from the table** (0 for `local_addresses`, 1 for `contact_info`). This reproduces Chromium's version 134 migration, but it writes a value the file does not hold. `source_table` already tells the two apart.
- **One capability per version 112 table** (six capabilities). This keeps each table as written, but rebuilding one address takes six queries, and the side tables only make sense attached to their address.
- **Convert the version 112 rows into type tokens**, as Chromium's migration did. That is Chromium's interpretation of the flat columns (and it dropped `origin` and the birthdates). The rows would no longer be what the file holds.
- **Read `server_addresses` into `chromium_addresses`.** The layout differs (flat columns, an `id` instead of a `guid`, no type tokens), and the times are microseconds, not seconds.

## Consequences

- Two new capabilities. `chromium_addresses` and `chromium_address_tokens` gain `source_table` and rows from older files. `BrowserRunner`'s and `BrowserChildTableRunner`'s `runner_version` rise.
- The capabilities that read several tables have a different unique key from the other browser capabilities. The key is derived from the catalog (ADR-0141), not declared by hand.
- Edge's `autofill_profile_edge_extended` (birthdate and source of an address) is still not read (chapter 12).
- The meaning of `edge_server_addresses` rows is unverified; they are stored as written.

## Revisit When

- A populated `Web Data` of version 133 or earlier turns up, to check the synthetic files against real ones.
- A populated `edge_server_addresses` turns up, or Edge documents it.
- Chromium changes the address tables again.

## References

- ADR-0122 (the version 134 address layout), ADR-0141 (one declaration per capability), ADR-0104 (two capabilities joined by a key)
- Chromium `components/autofill/core/browser/webdata/addresses/address_autofill_table.cc` (`MigrateToVersion113MigrateLocalAddressProfilesToNewTable`, `MigrateToVersion134UnifyLocalAndAccountAddressStorage`), `components/autofill/core/browser/webdata/autofill_table.cc` at tags `80.0.3987.0` and `114.0.5735.0`; commits `f7e93bd745f3` (version 107), `f26b5693372a` (113), `6c2ec5839e77` (114), `435775b73a41` (121), `702cea762aad` (134), `6b409b052978` (99)
