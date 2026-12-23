# ADR-0187: Always Return the Time Columns of a Pattern-B Row, and Make `registry_entries` Pattern B with the Times RECmd's Plugins Write

- Status: Accepted
- Date: 2026-11-19
- Scope: `docs/design/10-normalized-schema.md`「パターンB」・10.3「registry_entries」, `docs/design/08-runner-contract.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`「パターンBの読み取り」, `docs/mcp/07-tool-catalog.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/registry/recmd.py`, `artifact_processor/runners/capabilities.py`, `artifact_processor/mcp/query_records.py`

## Context

Two blind GUIDE-006 runs (guide7, ir01-cyberchef1) wanted UserAssist's last-run time as a time column; the investigator converted a FILETIME from `raw_data` by hand. Looking at the data showed two different things.

1. **In memory the time is already a column, and it was not seen.** `mem_windows_registry_userassist` is pattern B (ADR-0082): each Volatility `datetime` is a child row, and `time_kind` is `last_updated` (the last run) or `last_write_time` (the key's last write). On IR01, `mshta.exe` has `last_updated = 2024-04-17T10:54:20Z`, which is what the investigator estimated by hand. Their `fields` list was `[name, count, raw_data]`: a time of a pattern-B row is returned only when `timestamp` is in `fields`, so the rows looked untimed.
2. **On disk the plugin's times are text inside `details`.** RECmd's `UserAssist` plugin writes `LastExecuted` as a UTC string (`null` when the FILETIME is 0); the row's `timestamp` is the key's `LastWriteTimestamp`. A survey of the packaged `DFIRBatch.reb` over the registry hives of the reference host found the same shape in 43 fields of 25 plugins (10.3). None takes part in `from`/`to`, `order=time`, or `query_by_intent`, because `registry_entries` is pattern A with one time per row.

The user chose the answers (2026-11-19): the memory case is solved for every pattern-B capability by returning the time columns always (M2), and `registry_entries` becomes pattern B (D3).

## Decision

1. **A pattern-B capability always returns `timestamp` and `time_kind`.** `query_records` adds them to the projection when `fields` leaves them out (after the requested columns, `timestamp` then `time_kind`), and lists them in `applied_fields`. The row count does not change, since the child row is what a result row is already. Starting from the requested `fields` or the capability's declared `default_fields`, `query_records` adds whichever of the two is missing; most defaults already hold both, and the declared `default_fields` of `firefox_indexeddb` and `firefox_local_storage` do not, so they get the two added when `fields` is omitted too. The declared values (`list_capabilities`) are unchanged. `query_by_intent` takes no `fields` and `summarize_records` takes no projection, so neither changes. The guide says that a pattern-B row is one time of its parent and `time_kind` says which.
2. **`registry_entries` becomes pattern B.** The parent row stays the row RECmd wrote (the key or value, with `hive_path`, `batch`, `row_index`, `hive_type`, `category`, `sub_category`, `key_path`, `value_name`, `value_type`, `is_deleted`, `comment`, `details`), identified as before by `(hive_path, batch, row_index)` (ADR-0138). Every time the row carries is one child row:
   - the key's `LastWriteTimestamp`, `time_kind` `key_last_write_timestamp` (as the Amcache capabilities name it);
   - each time of a `(plugin)` row that the code declares for that plugin (table in 10.3), named by RECmd's field name in snake case (`last_executed`, `execution_time`, `modified_time`, `opened_on`, …).
   `timestamp` and `timestamp_unix_ms` leave the parent; the time axis is the child's. A row with no time is still stored (its `LastWriteTimestamp` is missing or unreadable) and is returned once with null time columns, as for every pattern-B capability. Its raw `LastWriteTimestamp` stays in `details`, as now.
3. **Which fields are times is declared per plugin, in code, and tested against RECmd.** The plugin is named by its detail file (`<jsonf>_<Plugin>.json`): the word after the batch output's stem, and only when it is a declared plugin, so a batch whose own name holds a plugin's name is not mistaken for it. A declared field is parsed to UTC only when it is a datetime with an explicit `Z` or a numeric offset, read by the function every runner reads a time with, and not the zero FILETIME (`1601-01-01T00:00:00`, RECmd's "never set") (RECmd's culture-independent forms `2024-06-20T06:32:01.8255201Z` and `2024-06-20 06:32:01.8255201+00:00`; the fraction is cut to microseconds); a datetime without an offset, a date alone, a `null` and a value that does not parse are no child (a zone is never guessed), and the plugin's own string stays in `details` untouched (ADR-0150). A time RECmd reports in the machine's local time (`KnownNetworks`' `FirstConnectLOCAL`, `LastConnectedLOCAL`), a date without a time (`InstallDate` of `Products` and `UnInstall`) and a culture-formatted string (`ETW`'s `LastWriteTimestamp`) are not declared, so they are never placed on a UTC axis. The table also keeps two short lists, the fields that look like times and are left off the axis on purpose (named, so that a value which happens to look like a UTC datetime is still not promoted) and the fields known not to be times. A test over synthetic plugin output in the repository fails on a time-shaped field that is in none of the three, so a regression needs no sample; a check over real hives, run where samples exist, does the same with RECmd's own output.
4. **The store is rebuilt by the normal route, and an old store is not supported.** `RECmdRunner` becomes a `ChildTableRunner` (as `AmcacheParserChildTableRunner` is), its `runner_version` goes up so existing cases run it again, and the table layout check rebuilds a store whose DDL differs (ADR-0162). The project is not released, so the user accepted breaking compatibility: after upgrading, the case is re-analysed (`run`), and nothing in the code or the contracts covers an old-layout `registry_entries` store in between (no participation rules, no orphan-row conversion, no special cursor reason). A cursor of `registry_entries` issued before the upgrade fails like any cursor whose position does not fit; `schema_version` is not raised, since that would end the cursors of every capability, which the change does not touch.
5. **The query profile follows.** `time_field` stays `timestamp`; `time_kind` joins `default_fields` and `summarizable_fields` of `registry_entries`; `category` and the intents keep working on the parent. A row that carries several times is returned once per time, so an intent or a `from`/`to` range selects a row by any of them.

## Alternatives Considered

- **Raise the normalized `schema_version` to `1.1`.** Would turn a registry-only change into one error for every cursor of every capability. Rejected by the user.
- **Support the old-layout store in between** (read it as outdated, keep orphan rows, convert them, handle the old compatibility JSON, version the cursors). Designed in the review and dropped by the user: the project is not released, and AGENTS.md says not to build a compatibility or migration layer unless asked.
- **Guide and description only (M1).** Right for the memory case, which was only unseen. Rejected by the user in favour of M2, which removes the trap for every pattern-B capability instead of describing it.
- **A `last_updated` column on the parent (M3).** Would repeat the child row and go against ADR-0082, which keeps times only in children.
- **Leave the disk side in `details` and document it (D1).** The smallest change, and no run had yet needed the disk side. Rejected by the user: the same FILETIME problem would recur on disk.
- **A capability of its own for UserAssist (D2), as the Amcache CSVs were split (ADR-0135).** Covers one plugin; the survey shows 25 plugins with times, and a capability per plugin multiplies runners and columns.
- **Parse every ISO-looking value of every plugin without a declaration.** Rejected: some are local times, some are dates, some are not events (`DriverVersion`), and a wrong guess puts a local time on a UTC axis.

## Consequences

- **Size.** On the reference host (DFIRBatch over SAM, SECURITY, SOFTWARE, SYSTEM and five user hives), 11,371 rows had 11,371 key writes and 2,824 declared plugin times, so child rows grow by about a quarter (14,195 children for 11,371 parents). `Services` (1,139), `TaskCache` (571) and `AppCompat` (452) account for most of the new rows.
- **Behaviour.** `from`/`to` on `registry_entries` now selects a row when any of its times is in the range, not only the key's write; `order=time` places each time of a row; a plugin row appears once per time. Counts and aggregates without a time range follow the existing pattern-B rule: they count children, and a parent without a child counts once. A caller that counted rows of `registry_entries` per value now counts per time. Which Capability counts change is only this one; M2 itself changes no count, since it adds columns to the projection of the same rows.
- **Disk.** The existing `registry_entries` stores are rebuilt on the next `run`; the plugin line pairing (ADR-0035, ADR-0140) and the `details` contents do not change.
- **A new plugin time needs a declaration.** Until it has one, its string is in `details` and the test above points to it.

## Review

The design review ended `NON_CONVERGENCE` after five iterations, each on a detail of the migration of an old store (reading before the re-run, kept orphan rows, the compatibility JSON, cursors); none disputed the direction. The user adopted the design at `d15b4f81` and then removed the migration machinery altogether (see decision 4): an old store is re-analysed, not supported.

## Revisit When

- A plugin time is found whose zone RECmd does not state (the survey found two fields it documents as local).
- The extra child rows slow `registry_entries` queries on a large case.

## References

- ADR-0073, ADR-0082 (pattern B), ADR-0133 (`time_kind`), ADR-0135 (Amcache CSV capabilities), ADR-0138 (registry row identity), ADR-0150 (plugin values as written), ADR-0162 (rebuilding a store), ADR-0131 (`runner_version`)
- `docs/design/10-normalized-schema.md`「パターンB」・10.3
- `docs/mcp/02-query-contract.md`「パターンBの読み取り」
