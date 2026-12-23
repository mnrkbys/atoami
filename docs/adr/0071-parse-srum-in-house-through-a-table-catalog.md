# ADR-0071: Parse SRUM In-House Through a Table Catalog

- Status: Accepted
- Date: 2026-10-17
- Scope: `docs/design/03-data-model.md` 3.1.8・3.2, `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md` 10.8, `docs/design/14-quality-and-ops.md`, `docs/design/15-disk-image-extraction.md`, `docs/mcp/02-query-contract.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/srum/`

## Context

The System Resource Usage Monitor (SRUM) keeps about a month of per-application, per-user usage records in `C:\Windows\System32\sru\SRUDB.dat`, an ESE database with its transaction logs (`SRU*.log`) beside it. The user asked to add it, parsed in-house on Windows and Linux, from what public sources and the data show rather than from SrumECmd or a copy of another implementation.

Two samples were read with `dissect.database.ese`, already a dependency: a Windows 10 host (2026-08) and the analyst's Windows 11 host (build 26200, copied from a volume shadow copy on 2026-10-17).

- **Each provider writes one table named by its GUID**, and `SOFTWARE\Microsoft\Windows NT\CurrentVersion\SRUM\Extensions\{GUID}` names the provider (Application Resource Usage Provider, Windows Network Data Usage Monitor, App Timeline Provider, …). The Windows 11 host has two tables the Windows 10 host lacks (Tagged Energy Provider, Energy Estimation Provider), and four tables gained columns (`WakeCount`, `ConnectionType`, `BatteryCount`, `BatteryChargeLimited`). The schema differs between Windows versions.
- **Every provider table starts with `AutoIncId`, `TimeStamp`, `AppId` and `UserId`.** `TimeStamp` is an ESE DateTime column holding an OLE automation date in UTC: on the Windows 11 host (JST, UTC+9), the last records' `TimeStamp` of 10:48 matched the file's modification time of 19:48 JST. Some LongLong columns are FILETIMEs (`EndTime` of App Timeline, `StartTime`/`EndTime` of vfuprov, `ConnectStartTime`, `EventTimestamp`); the type does not tell them apart from counters.
- **`AppId` and `UserId` are indexes into `SruDbIdMapTable`.** Its `IdType` says what `IdBlob` holds: 0 an application (a path, or `!!name!date` for some system processes), 1 a service name, 2 a package name, all UTF-16LE; 3 a binary SID. On the Windows 11 host every `AppId` and `UserId` of the network table resolved.
- **The database is usually closed between writes.** Both samples were in a clean shutdown state. A database copied while SRUM is writing is dirty; replaying its logs is designed separately (the user chose an in-house replay).

The user decided that each table is its own capability, driven by a declaration catalog, and that `AppId`, `UserId` and similar references are resolved into separate columns. Cross-referencing the SOFTWARE hive (provider names, Wi-Fi profile names) is left for later.

## Decision

- **One runner, `SrumRunner`, serves every SRUM capability, and a catalog in the package declares them**, as `VolatilityRunner` does for memory (ADR-0066). The catalog lists each known table: its GUID, the provider's name, the capability name, its columns with their ESE types, which LongLong columns are FILETIMEs, and the default projection. It is written by hand from the two samples; the columns are those the samples show.
- **The capability enum members for SRUM are generated from the catalog**, as for memory.
- **Columns convert mechanically by their ESE type**: integers to INTEGER, DateTime and the declared FILETIMEs to UTC ISO 8601 with `*_unix_ms`, binary to lowercase hexadecimal text, GUIDs to lowercase text. Names become snake_case by the rule of 10.1, so `TimeStamp` becomes `timestamp`, the time axis.
- **References are resolved into added columns, and the raw index stays**: `app_id` with `app_name` and `app_id_type`, `user_id` with `user_sid`.
- **The schema of a real database may differ from the catalog.** A declared column the table lacks is null. A column the catalog does not declare goes into `details.undeclared_columns` with a warning, so nothing is dropped. A table the catalog does not know becomes rows of `srum_other_records`, with all its columns in `details`. `SruDbIdMapTable` is also its own capability, `srum_id_map`.
- **A dirty database is read as it is, with a warning**, until the log replay is designed and built. The evidence is never written.
- **A new artifact type `srum_dir`** holds the `sru` directory. A single `SRUDB.dat` is accepted as well.

## Alternatives Considered

- **SrumECmd.** Excluded by the user, who chose an in-house parser that runs the same way on Windows and Linux.
- **One table for all providers.** Every provider has different columns; one table would be almost all null or put everything in JSON, which `where` cannot filter.
- **Build each table from the database at run time.** The MCP profile and `list_capabilities` must be static (ADR-0066, Alternative B).
- **Fail on a schema that differs from the catalog**, as `VolatilityRunner` does. Volatility's columns change only with the pinned version; SRUM's change with the Windows version of the evidence, which the project does not control. Failing would lose a whole table for one new column.
- **Copy the column meanings of other tools.** Not needed: the columns keep the names the database gives them.

## Consequences

- Adding a provider table is a catalog entry; no code or hand-written schema.
- A Windows version with new columns still yields rows, with the new values in `details` and a warning that says the catalog is behind.
- Interface types, Wi-Fi profile names and provider DLLs are not resolved; `interface_luid` and `l2_profile_id` stay numbers (chapter 12).
- A dirty `SRUDB.dat` loses what is only in its logs until replay exists, and says so in a warning.

## Revisit When

- The ESE log replay is designed: the dirty-database warning then applies only when replay fails.
- A sample shows a provider table or column type the conversion rules do not cover.
- Cross-artifact lookups with the SOFTWARE hive are designed.

## References

- [ADR-0066](0066-drive-volatility-plugins-through-one-catalog-driven-runner.md)
- [microsoft/Extensible-Storage-Engine](https://github.com/microsoft/Extensible-Storage-Engine) (database header states)
