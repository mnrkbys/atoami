# ADR-0066: Drive Volatility Plugins Through One Catalog-Driven Runner

- Status: Accepted
- Date: 2026-10-17
- Scope: `docs/design/10-normalized-schema.md` 10.1, `docs/design/08-runner-contract.md`「MEMORY_DIRの処理方針（Volatility Runner）」, `docs/design/05-configuration.md`, `docs/design/03-data-model.md` 3.2, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/memory/`

## Context

Memory analysis had three capabilities, each with a hand-written runner and schema: `process_list` (`pslist` and `psscan`, with `cmdline` and `dlllist` joined onto the rows), `network_connections` (`netscan` and `netstat`) and `injected_code` (`malfind`). The user wants to support as many Volatility 3 plugins as possible, and Linux memory images later. Volatility 3 2.28.2 has 79 Windows, 49 Linux and 23 macOS plugin classes. Writing a runner, a schema and a query profile by hand for each would take most of the effort and would make every capability follow slightly different rules.

The three runners also interpreted the output. `process_list` folded `cmdline` and `dlllist` into each process row (the module list as a JSON array), merged rows that differed only in `Offset(V)` (ADR-0048), and the network runner rewrote IP addresses (ADR-0007) and turned placeholders into null. The user's standing rule is that runners emit what the tool observed and nothing more.

Each Volatility plugin declares its columns with a name and a type (`TreeGrid`). The stock `json`/`jsonl` renderers drop the types, and they render missing values inconsistently (`HexBytes` becomes `"N/A"`, others `null`). The CLI loads renderers from the plugin directories given with `-p` (`volatility3/cli/__init__.py`), so a renderer shipped with this project can emit the column declaration as a header line and keep the types. A prototype on the reference Windows image (2026-10-16) produced the header for all twelve plugins tried, with the row counts the design recorded earlier (131 `pslist`, 7,054 `dlllist`, 109 `malfind`).

The column list cannot be read from the Volatility source alone: 37 of the 160 plugin classes, including Windows `pslist`, `psscan` and `pstree`, build it at run time. Volatility also distinguishes four kinds of missing value (`UnreadableValue`, `UnparsableValue`, `NotApplicableValue`, `NotAvailableValue`). On the reference image `svcscan` returned 1,091 unreadable and 2,368 not-applicable values.

## Decision

**One runner class, `VolatilityRunner`, serves every memory capability, and a catalog checked into the package defines them.**

- A capability is one kind of observed entity. By default one plugin is one capability. Plugins that enumerate the same entity by different methods and declare exactly the same columns share one capability, told apart by `source_plugin` (Windows `pslist`/`psscan`, `netscan`/`netstat`). `pstree` declares three more columns and is its own capability. `dlllist` is no longer folded into the process rows; it is its own capability, one row per module. `cmdline` is its own capability as well.
- The catalog has two files. A hand-written list names each capability, its plugins and the few declarations that cannot be derived. A generated file records each plugin's columns and types as Volatility declares them. A maintainer script produces it by running the plugins on reference images with the project's renderer, and it is regenerated whenever the pinned Volatility changes.
- At run time the runner compares each plugin's header line with the catalog. A mismatch fails that plugin. The schema and the MCP query profile come from the catalog, so `list_capabilities` and input validation stay static.
- Conversion is mechanical and the same for every plugin. Column names become snake_case; a name that collides with a common or reserved column (`action`, `id`, …) gets the prefix `vol_` (`Action` → `vol_action`). `int` and `bool` become INTEGER. `Hex` and `Bin` become TEXT, `0x` and 16 lowercase hexadecimal digits: SQLite integers are signed 64-bit, Windows kernel addresses are not, and a signed reading would turn them negative so that a lookup by the address an examiner copies from Volatility silently finds nothing. Zero-padding keeps text order equal to numeric order. A plain `int` outside signed 64 bits fails the plugin. `datetime` becomes a UTC ISO 8601 string with a `_unix_ms` companion. Byte-like values become lowercase hexadecimal. A missing value becomes null, and its kind goes into `details.absent`. Tree output gets a depth column and a reference to the parent row.
- The runner drops only the `File output` column, which reports the dump option. It does not interpret values: no joins between plugins, no merging of `Offset(V)` aliases, no IP rewriting, and `action` is always null.
- The UNIQUE key is the plugin and the row's position in its output. A re-run replaces all of a runner's rows, so position is enough, and no row is ever dropped as a duplicate.
- The first catalog covers Windows plugins that take no required argument, write no files, attribute each row to what it describes, and complete on the reference image. Plugins that output credentials (`hashdump`, `cachedump`, `lsadump`) are included: the user decided that a forensic investigation needs them, although their values then reach the store and MCP clients. `capstone` is added to the pinned Volatility environment, without which `malfind` falls back to hex for `Disasm` and the system-call plugins return nothing. The three `mftscan` plugins (480 to 935 s each on the reference image) are in the catalog but disabled in the shipped `config.yaml`, which keeps the reference image within the chapter 14 target. Linux is in the design from the start. Its catalog entries wait for a Linux image and its ISF.
- Capability names are `mem_<os>_<module path>` (the plugin's module path below the OS namespace, with `.` replaced by `_`, plus the class name in snake_case when the module holds more than one plugin). A shared capability gets a name in the catalog (`mem_windows_processes`, `mem_windows_connections`). The prefix keeps memory capabilities apart from disk capabilities with similar subjects (`mem_windows_amcache` and `amcache_entries`).

`process_list`, `network_connections` and `injected_code` are removed with their runners. This supersedes ADR-0048. ADR-0007 no longer applies to memory capabilities; its rule for `event_timeline.src_ip` is unchanged.

## Alternatives Considered

### A. A hand-written runner and schema per capability

Rejected. It is the existing model. It scales with the plugin count, roughly doubles once Linux is added, and leaves the quality of each capability to the care of its author.

### B. Build each table from the header line at run time

Rejected. The columns of a capability would not be known until a run had happened. The MCP server derives `list_capabilities`, `fields` and the accepted filters from a static profile (`docs/mcp/08-capability-query-profile.md`), and that would break.

### C. Read the columns from the Volatility source

Rejected. 37 plugin classes assemble their column list at run time.

### D. Keep the three interpreting capabilities alongside the generic ones

Rejected. It keeps two sets of rules for the same plugins and departs from emitting what the tool observed. The cross-plugin view `process_list` gave (a process with its command line and modules) belongs on the query side.

## Consequences

- Any plugin can be added by listing it in the catalog and regenerating the generated file. No new code or schema is written.
- A Volatility upgrade that changes a plugin's columns fails that plugin until the catalog is regenerated, so a silent schema drift cannot happen. Regenerating changes the output and raises `rules_version`, which re-runs the memory capabilities.
- `pslist` and `psscan` rows for the same process remain separate rows. `psscan` may return the same `_EPROCESS` twice under two virtual addresses (ADR-0048's case), and both rows stay.
- Queries that used `process_list.cmdline`, `path` or `loaded_modules` now read `mem_windows_cmdline` and `mem_windows_dlllist`. Correlating them with process rows needs the query side, which the open issue about attaching related capability columns (`docs/mcp/05-open-issues.md`) covers.
- Addresses are stored as fixed-width hexadecimal text. They can be matched exactly and by prefix, but `query_records` cannot compare them with `gt`/`lt`.
- A memory image now yields dozens of capability tasks. They run in parallel within `concurrency.max_workers`. On the 8 GB reference image the shipped configuration (75 capabilities) took 8 min 47 s; with the `mftscan` plugins it took 18 min 31 s.

## Revisit When

- A plugin needs a required argument or writes files, and an investigation needs it.
- Two plugins observe the same entity but declare different columns, and an investigation needs them in one capability.
- Query-side correlation of memory capabilities proves too costly for routine use.

## References

- [ADR-0007](0007-normalize-ip-values-in-runners.md)
- [ADR-0048](0048-merge-process-rows-that-differ-only-in-offset.md)
- [ADR-0060](0060-rerun-a-runner-whose-rules-version-changed.md)
- [Volatility 3 documentation](https://volatility3.readthedocs.io/)
