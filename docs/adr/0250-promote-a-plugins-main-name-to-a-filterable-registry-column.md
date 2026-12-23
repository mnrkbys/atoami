# ADR-0250: Promote a Plugin's Main Name to a Filterable `registry_entries` Column

- Status: Accepted
- Date: 2026-12-12
- Scope: `docs/design/10-normalized-schema.md` 10.3「主な名前」, `docs/mcp/02-query-contract.md`, `docs/mcp/03-error-model.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/registry/plugin_names.py`, `artifact_processor/runners/registry/recmd.py`, `artifact_processor/runners/capabilities.py`, `artifact_processor/mcp/record_sql.py`

## Context

A `registry_entries` row of a `(plugin)` value keeps the plugin's output in `details`, a JSON column that no `where` operator accepts (MCP 02; the reason is in `query_profile.py`: the keys are spelled per tool, and a condition on a misspelt key and on a key that is truly absent would both give "0 rows", a false absence). The policy since then is that a `details` item worth filtering is promoted to a regular column (ESE keys became TEXT, NTFS ACEs became rows, the plugins' times became child rows; ADR-0187).

What an investigator looks for is one item of the plugin's output, not the row's `value_name`. On the IR05 store (5,260 `registry_entries` rows) the `value_name` of 1,941 rows (37%) is a constant (`AppCompatCache` for 618 ShimCache rows, `DynamicInfo` for 95 task rows, `Multiple` for 328 firewall rules, `NULL` for 900 services), the MRU rows' is a list position, and UserAssist's is written ROT13 by the hive (`P:\Hfref\Obo\...\zvzvxngm.rkr`) while the plugin decodes it into `details.ProgramName`. A search for `mimikatz` in `value_name` returned 0 rows and the execution at 03:12:07 dropped out of a final report of a chat session. "0 rows" there is the trap, because `value_name` looks like a name.

ADR-0150 stores plugin values as written and ADR-0138 identifies a row by `(hive_path, batch, row_index)`, not by `value_name`.

## Decision

**Add a TEXT column `main_name` to `registry_items` and fill it from a declared item of each plugin's output.**

- The declaration is `PLUGIN_MAIN_NAME_FIELDS` in `runners/registry/plugin_names.py`: plugin name (the word RECmd puts in the detail file's name, `<jsonf stem>_<Plugin>.json`, which is not the batch's `Description`) to the name of one field of its output. It covers the plugins whose output names a program, file, folder, archive, service, task, firewall rule, or what a user typed or searched for (23 plugin entries, listed in design 10 10.3), decided from the IR05 output: each declared field is a string in every row of that plugin's file (`UnInstall` leaves 24 of 48 null). Hardware, account and network plugins are not declared. Run offline over IR05's saved RECmd output, the declaration gives `main_name` to 2,499 of the 5,258 rows (UserAssist 134 of 134, with the ROT13 row of `mimikatz.exe` decoded; AppCompatCache 618; Services 900; Firewall Rules 328; Scheduled Tasks 95; RecentDocs 93; Add/Remove Programs 24 of 48).
- The value is copied as the plugin wrote it, without conversion (ADR-0150). `value_name` and `details` are unchanged and row identity is unchanged (ADR-0138). A row of an undeclared plugin, a row that fell back to `ValueData`, and a row whose declared item is missing, empty or not text have `main_name` `NULL`.
- `main_name` is an ordinary nullable TEXT column of the capability's declaration, so the schema, the query profile, `filterable` (`eq`, `in`, `contains`, `prefix`, ...), `fields` and `summarize_records` come from the declaration (ADR-0141). It is not in the default fields.
- `RECmdRunner.runner_version` goes from 4 to 5, so a run again rebuilds the store with the column (ADR-0060).
- **A store without the column is an error, not 0 rows.** A statement that names a column the store does not have fails with `E_QUERY_STORE_OUTDATED` (`details`: `host_id`, `artifact_id`, `capability`, `column`, `remedy: start_analysis`, `remedy_arguments: {mode: force, capabilities: [<capability>]}`). The mapping is made where the store is read (SQLite's "no such column"), so it covers `where`, `fields`, `group_by` and every other tool that reads the store, and a query that does not name the column still reads an old store as before. One store without the column fails the call; the stores that could be read are not returned alone.
- A hit on `main_name` is not proof that the program ran: UserAssist's control entries (`UEME_CTLSESSION`) are rows too. The guide tells the reader to take `RunCounter`, the child `last_executed` time and the user's hive with it.

## Alternatives Considered

### A. Make `details` filterable (A-text, A-key)

Rejected (user decision). A-text matches the stored JSON text: backslashes are doubled (`temp\mimikatz` finds 0 rows, `temp\\mimikatz` finds 1) and a key name can match (618 AppCompatCache rows contain `ProgramName`). A-key (`details.ProgramName`) works on stores already analyzed but needs a new key grammar and a plugin-by-key declaration that is the declaration table of this ADR anyway, and reverses the decision to refuse JSON columns.

### B. Put the decoded name into `value_name`

Rejected (user decision). It breaks ADR-0150 (`value_name` would be as written for some rows and decoded for others), loses the name as written, makes `registry_entries` disagree with the raw hive read by `query_registry_adhoc`, and does not generalize: a ShimCache row's `value_name` really is `AppCompatCache`.

### C-narrow. Only UserAssist

Rejected. It leaves the same gap in the other 1,941 rows with a constant `value_name` and makes the column's meaning "UserAssist's decoded name".

### Warn instead of fail on an old store

Rejected. A warning beside "0 rows" is read as "nothing matches" by a caller that has already decided to trust the empty list.

## Consequences

### Positive

- A program, service, task or rule is found with one `where` on a plain column that `list_capabilities` shows, whatever the row's `value_name` is.
- No change to what is stored in `details` or to how rows are identified.
- An old store can never answer a `main_name` query with a false "nothing".

### Negative

- A store analyzed before this version does not have the column; reading `main_name` from it needs a reanalysis (`start_analysis mode=force`). The workaround of reading `details.ProgramName` through `fields`, or the ROT13 name in `value_name`, stays valid for such stores.
- One field per plugin is a choice: a service is found by `Name`, not by `ImagePath`; a task by `Path`, not by `Arguments`. Those stay in `details`.
- The declaration has to follow RECmd's plugin and field names; a renamed field gives `NULL`, which the declaration's test against the sample output would show.

## Revisit When

A second filterable item per plugin is wanted (`ImagePath`, `Arguments`), RECmd renames plugin output fields, or reading `details` by key becomes acceptable for other capabilities as well.

## References

- [ADR-0138](0138-identify-registry-rows-by-hive-batch-and-place.md), [ADR-0141](0141-declare-each-capability-once.md), [ADR-0150](0150-store-recmd-plugin-values-as-written.md), [ADR-0187](0187-return-pattern-b-time-columns-always-and-make-registry-entries-pattern-b.md), [ADR-0060](0060-rerun-a-runner-whose-rules-version-changed.md)
- `docs/design/10-normalized-schema.md` 10.3「主な名前」
