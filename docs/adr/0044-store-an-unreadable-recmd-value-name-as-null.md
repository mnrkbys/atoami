# ADR-0044: Store an Unreadable RECmd Value Name as NULL

- Status: Accepted
- Date: 2026-10-07
- Scope: `docs/design/10-normalized-schema.md`「registry_entries」, `docs/design/14-quality-and-ops.md`「warning code定義（RECmd Runner）」, `docs/mcp/06-evidence-access.md`「query_registry_adhoc」, `docs/mcp/03-error-model.md`, `artifact_processor/runners/registry/recmd.py`, `artifact_processor/mcp/adhoc_registry.py`

## Context

On Windows, running RECmd directly against a hive that holds a value whose name is not ASCII (a name stored as UTF-16, here a Japanese one) showed that RECmd, through its Registry library, cannot read the name. It writes `(Unable to determine name)` as the `ValueName`, in the batch JSON (`--kn`, batches) and in the `--sd` search lines, and `--sv` finds nothing. The key name and the data are read correctly.

The application did not treat that string specially, so it reached `registry_entries.value_name` and the ad-hoc query's `value_name` as if it were a real name. A reader could not tell a value really named that from one whose name RECmd could not read, and a filter or sort on `value_name` treated the placeholder as a name.

The UNIQUE key of `registry_entries` includes `value_name`, so the first question was whether several unreadable names under one key would collapse into one row. They do not: `plugin_detail_index` is NULL outside `(plugin)` events, SQLite treats NULLs in a UNIQUE index as distinct, and three rows of one key whose `value_name` was the placeholder were all stored (measured with the Runner's own merge). Nothing is lost today, and nothing needs to change in the key.

The user decided on 2026-10-07 that the application must say the name could not be read and must not treat the string as a real name.

## Decision

**When RECmd's `ValueName` is `(Unable to determine name)`, the application stores and returns `value_name` as NULL and reports `W_RECMD_VALUE_NAME_UNREADABLE`.** The row is kept: the key, the data and the time are independent evidence.

- The Runner stores NULL in `registry_entries.value_name` and records one warning per task, with a count, in the shape of `W_RECMD_TIMESTAMP_UNPARSED`. Rows are listed by `value_name IS NULL`.
- The ad-hoc MCP query returns `value_name: null` for such rows (key mode and `search_data`) and one `W_RECMD_VALUE_NAME_UNREADABLE` per response. The same code is used by both, as `W_REGISTRY_DIRTY_HIVE_NO_LOGS` is.
- The empty string keeps its meaning: there was no `ValueName`. NULL means RECmd could not read it, and nothing else produces NULL in this column.
- The tool's own output under `raw/recmd/` is left as RECmd wrote it.
- `search_value` cannot be fixed here. RECmd matches by the same unreadable names, so it finds nothing, and the server cannot tell "no such value" from "unreadable". This is documented as a limit of `query_registry_adhoc`, in the chapter and in the tool description, so a client can switch to `search_data` or key mode.

## Alternatives Considered

### A. Keep the string and only add a warning

Rejected. The column would keep a made-up name that filters, sorts and equality checks treat as a name, which is the confusion the user asked to remove.

### B. Store the empty string

Rejected. The empty string already means no `ValueName`, so an unreadable name would be indistinguishable from a missing one.

### C. Keep the string and mark the row in `details`

Rejected. A marker in `details` leaves the placeholder in `value_name`, and for `(plugin)` rows `details` is the plugin's JSON as it was written, which a marker would change.

### D. Drop the row

Rejected. The key path, the data and the last-write time are evidence on their own; dropping the row would hide that a value exists.

## Consequences

### Positive

- `value_name` is either a name RECmd read, empty, or NULL for "unreadable", and a filter on a name never matches the placeholder.
- No schema change, no migration, and the UNIQUE behaviour is unchanged.
- The loss is visible: a warning in the task and in the MCP response, and `value_name IS NULL` finds the rows.

### Negative

- Stores written before this change keep the placeholder as a name until they are analysed again.
- The unreadable name itself is still lost; only the evidence that a value exists, with its data, is kept. `search_value` stays blind to non-ASCII names.
- The rule rests on RECmd's current wording of the placeholder.

## Revisit When

RECmd's Registry library reads UTF-16 value names, or writes a different placeholder.

## References

- [ADR-0035](0035-number-plugin-rows-within-their-hive.md)
- `docs/design/10-normalized-schema.md`「registry_entries」
- `docs/design/14-quality-and-ops.md`「warning code定義（RECmd Runner）」
- `docs/mcp/06-evidence-access.md`「query_registry_adhoc」
