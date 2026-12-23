# ADR-0072: Parse UAL In-House, with Daily Access Counts as Child Rows on UTC Days

- Status: Accepted
- Date: 2026-10-18
- Scope: `docs/design/03-data-model.md` 3.1.9・3.2, `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md`「パターンB」・10.9, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/design/15-disk-image-extraction.md`, `docs/mcp/02-query-contract.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/ual/`, `artifact_processor/runners/ese.py`, `artifact_processor/runners/schema.py`

## Context

User Access Logging (UAL) runs on Windows Server and keeps, in `C:\Windows\System32\LogFiles\Sum\`, which client (address and user) used which server role (File Server, Active Directory Domain Services, …) on which days. The user asked to add it, parsed in-house like SRUM (ADR-0071).

The files are ESE databases with their logs:

- `Current.mdb` holds this year. At the turn of the year it is renamed to `{GUID}.mdb` and a new `Current.mdb` starts. Its tables are `CLIENTS`, `ROLE_ACCESS`, `DNS` and `VIRTUALMACHINES`.
- `SystemIdentity.mdb` holds `SYSTEM_IDENTITY` (the server's hardware and OS, one row per change), `ROLE_IDS` (role GUID to role name) and `CHAINED_DATABASES` (year to file name).
- A `CLIENTS` row is one (role, tenant, address, user) with `TotalAccesses`, `InsertDate`, `LastAccess` and 366 columns `Day1`..`Day366`, the count of accesses on each day of the year.

Three sets of samples were read with `dissect.database.ese`: plaso's test data (Windows Server 2019, 2022), two Windows Server 2019 hosts published with KStrike (2021), and a Windows Server 2025 evaluation VM the analyst's host ran under QEMU for this decision (2026-10-18).

- **The `DateTime` columns hold FILETIMEs in UTC**, not the OLE dates SRUM keeps in the same ESE type: `InsertDate` of the VM's accesses matched the time set on the VM.
- **Days and years are counted in UTC.** On the VM, set to Tokyo (UTC+9) with time synchronization off, one local user per access: an access at 08:30 JST on 10-20 (23:30 UTC on 10-19) went into `Day292` (10-19); one at 09:30 JST (00:30 UTC on 10-20) into `Day293`; one at 00:30 JST on 10-21 (15:30 UTC on 10-20) into `Day293`. At 08:30 JST on 2027-01-01 (23:30 UTC on 2026-12-31) the access went into `Day365` of the 2026 database; at 09:30 JST the 2026 database was renamed and the access went into `Day1` of a new `Current.mdb`.
- **Each `CLIENTS` row belongs to one UTC year.** In every sample, a row's `InsertDate` and `LastAccess` fall in the same UTC year, and every non-zero `Day` cell lies between them when placed in that year. An access in a new year makes a new row in the new database.
- **`CHAINED_DATABASES` lists the current year too**, under the name `Current.mdb` will be renamed to; it is not a list of archived files only.
- **A copy of `Current.mdb` taken while the service runs is dirty**: both KStrike hosts' `Current.mdb` are; their archived copies are clean.
- The schema is the same in all samples, Windows Server 2019 (build 17763) and 2025 (build 26100).
- **`SYSTEM_IDENTITY.OSCurrentTimeZone` is a signed offset in minutes stored as an unsigned 16-bit column**: the KStrike hosts hold `65116` (UTC-7) beside `OSLastBootUpTime` ending in `-420`.

The user chose, among three shapes for the daily counts (all in `details`; one row per client and day; a client parent row with one child row per day), the parent and child rows, and asked to establish whether a day is a UTC day before designing it.

## Decision

- **Six capabilities, served by two runners of one module**: `UalClientAccessRunner`, a `ChildTableRunner`, for `ual_client_access` (pattern B), and `UalRunner` for `ual_role_access`, `ual_dns`, `ual_virtual_machines`, `ual_system_identity` and `ual_chained_databases` (pattern A). Pattern-B writing belongs to `ChildTableRunner`, so the two patterns cannot share one class. The columns are written by hand in `schema.py`; no catalog, since the schema does not vary.
- **`ual_client_access` keeps one parent row per `CLIENTS` row and one child row per non-zero `Day` cell.** A child's `action` is `ACCESS`, its `timestamp` is 00:00 UTC of that day, and a child column `accesses` holds the count. The year is the UTC year of the row's `LastAccess` (of `InsertDate` when `LastAccess` is absent).
- **A pattern-B child table may declare columns of its own** in `ChildTableSpec`, besides `action` and `timestamp`. `accesses` is the first.
- **Role GUIDs are resolved into added columns from `ROLE_IDS`** of the `SystemIdentity.mdb` in the same artifact; the GUID stays.
- **Columns the code does not declare go into `details.undeclared_columns` with a warning**, as for SRUM. A table it does not know is only warned about: UAL's tables have not changed across the versions seen.
- **A dirty database is read as it is, with `W_ESE_DATABASE_DIRTY`**, as for SRUM, until the ESE log replay exists. The open, state check and row reading move to a module both runners use.
- **A new artifact type `ual_dir`** holds the `Sum` directory.

## Alternatives Considered

- **All daily counts in `details` of one row per client.** The fewest rows, but "who accessed the server on 8 August" could not be asked by time: the MCP tools do not filter on values inside JSON.
- **One flat row per client and day.** Searchable by day, but `TotalAccesses`, `InsertDate` and the rest repeat on every day.
- **Count days in the server's local time** (`SYSTEM_IDENTITY.OSCurrentTimeZone`). Contradicted by the VM; the project also does not guess a time zone (`E_PARSE_DATETIME_TZ_UNKNOWN`).
- **Take the year from `CHAINED_DATABASES`.** It needs `SystemIdentity.mdb` beside the file and a mapping from the file's name; the name of `Current.mdb` is not in it. `LastAccess` is in the row itself.
- **Store the day as a date only** (`2026-10-19`). Every time axis in the store is an instant with `*_unix_ms`; 00:00 UTC keeps it so, and the design states the precision.
- **A catalog as for SRUM.** SRUM's tables vary with the Windows version; UAL's have not.

## Consequences

- An access is placed on its UTC day only, never at a time of day. A query for a range that starts or ends inside a day includes or excludes the whole day by its 00:00 UTC.
- `ChildTableRunner`, its DDL, its insert and its select gain capability-declared child columns; the three existing pattern-B capabilities declare none and do not change.
- `Current.mdb` copied from a running server loses what is only in its logs until replay exists, and says so in a warning.

## Revisit When

- The ESE log replay is designed (chapter 12).
- A Windows Server version shows a `CLIENTS` row whose days span two years, or a table or column not declared.

## References

- [ADR-0071](0071-parse-srum-in-house-through-a-table-catalog.md)
- [ADR-0008](0008-declare-pattern-b-parent-columns-as-data.md)
- [ADR-0007](0007-normalize-ip-values-in-runners.md)
- [log2timeline/plaso test data](https://github.com/log2timeline/plaso/tree/main/test_data) (`SystemIdentity.mdb`, `{C519A76A-…}.mdb`)
- [KStrike](https://github.com/brimorlabs/KStrike) (sample UAL databases)
