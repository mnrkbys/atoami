# ADR-0252: Describe Each Memory Time Column in Its Catalog

- Status: Accepted
- Date: 2026-12-14
- Scope: `docs/mcp/08-capability-query-profile.md`「`time_kinds`」, `docs/design/10-normalized-schema.md` 10.1, `artifact_processor/runners/memory/catalog/`, `artifact_processor/runners/memory/memprocfs_catalog.*`, `artifact_processor/runners/time_kind_meanings.py`

## Context

ADR-0251 made `list_capabilities` return a meaning for each `time_kind` and left the catalog families (Volatility, MemProcFS, browsers) at `meaning` null, to be filled "by giving the catalog a description per time column" (Decision 3, Alternative D). In ir05-chat4 an investigator retrieved 14 pattern-B capabilities and 10 had no meaning, among them the times of processes, threads, the shim cache and scheduled tasks that IR05 turns on. The memory families are 18 pattern-B capabilities (10 Volatility, 8 MemProcFS) with 50 time columns.

## Decision

1. **A catalog describes a time column where the column is declared.** `capabilities.yaml` takes an optional `time_meanings` per entry (the column name as Volatility declares it -> one line); `memprocfs_catalog.yaml` takes an optional `meaning` on a `datetime` column. Both loaders set `Column.meaning`, refuse a meaning on anything but a `datetime` column, refuse an empty one, and refuse a `time_meanings` key that is not a declared `datetime` column. `time_kind_meanings.time_kinds()` returns it; a column without one still returns `meaning` null with the note.
2. **A text is written only from what was read.** Each memory meaning was checked against the plugin's source (Volatility 3 2.28.2) or MemProcFS's source (`m_*.c`, 5.19.x), and where both tools hold the same fact, against both outputs of one image. A column that cannot be established stays undeclared. The meaning says what the field is, not how to judge it.
3. **A meaning states a tool's mislabel.** Volatility 3 2.28.2 `ScheduledTasks` passes `last_run_time` and `creation_time` to `DynamicInfo` in the wrong order, so its `Creation Time` holds the task's last run and its `Last Run Time` the task's creation. On CLIENT-02 the same tasks' MemProcFS `TimeLastRun` / `TimeCreate` equal Volatility's `creation_time` / `last_run_time`. The values stay as the tool printed them; the meaning says what each holds.
4. **The tables of docs/mcp/08 include the catalog capabilities that declare a meaning**, generated as the others are, and a test fails when `columns.json` is regenerated for another Volatility version, so the texts are read again.

## Alternatives Considered

### A. Swap the two scheduled-task times when storing

Rejected. It would make the store differ from the tool's output, hide the bug from anyone comparing, and need undoing when Volatility is fixed. The meaning is the place to say it.

### B. Key the Volatility meanings by the converted `time_kind` name

Rejected. The catalog's own spelling (`Last Write Time`) is what the reader of `columns.json` and the plugin sees; the loader converts it once.

### C. A separate meanings file for the catalogs

Rejected. The catalog already declares each column; a second file would need its own consistency check against it.

## Consequences

### Positive

- All 18 memory pattern-B capabilities return a meaning for every `time_kind`; the mislabelled scheduled-task times are named.

### Negative

- The Volatility texts depend on 2.28.2. A new `columns.json` fails the version test until the texts are read again.
- The browser families (chromium, firefox, ie) still return `meaning` null.

## Revisit When

The browser catalogs are described (the next step), or Volatility fixes the `DynamicInfo` order (the two texts then change, and the stored values of earlier runs stay swapped until rerun).

## References

- `docs/adr/0251-declare-what-each-time-kind-is-and-return-it-from-list-capabilities.md`
- `docs/adr/0208-analyze-memory-with-memprocfs-forensic-mode.md`
