# ADR-0169: Add PE Information, Detect It Easy, capa and FLOSS as File Tools, One Table per Tool and One Item per Row

- Status: Accepted（決定10の警告はADR-0211が置き換えた / the warning in decision 10 is superseded by ADR-0211）
- Date: 2026-11-15
- Scope: `docs/mcp/06-evidence-access.md`「ツールの出力を行にする規則」「PEの情報」「Detect It Easy」「capa」「FLOSS」, `docs/mcp/07-tool-catalog.md`, `docs/mcp/03-error-model.md`, `docs/design/02-architecture.md`, `docs/design/05-configuration.md`, `docs/design/11-entrypoints.md` 11.1「Detect It Easyの導入」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.55

## Context

ADR-0167 made it possible to run an analysis tool on one file of an artifact, with YARA-X as the first tool. ADR-0168 lets an investigator carve a module out of a memory region into a file that starts with `MZ`. The user had listed the tools to run on such files: the PE's own structure, Detect It Easy (compiler and packer identification), capa (capabilities) and FLOSS (obfuscated strings) (`docs/design/12-open-issues.md`).

ADR-0167 deferred them for one reason: each prints one nested JSON document per file, and how a nested result becomes rows had to be decided once for all of them. The catalog of ADR-0164 declares a tool's columns before it runs, and `basis` addresses a row by its number.

The four outputs were examined on the same files (YARA-X 1.23.0, Detect It Easy 4.0.0, capa 10.0.0, FLOSS 3.2.0).

- `yr dump --module pe` returns the header fields and seven lists of different shapes: sections, imports, delayed imports, exports, resources, signatures and version information. A system DLL had 1,697 exports; a small executable had 315 imported functions.
- `diec -j` returns detections grouped by the part of the file they were made in. `diec -j -e` returns the entropy of the file and of each part.
- `capa -j` returns, for each matched rule, its metadata and a list of matches. Each match is an address and a tree of the features that held, tens of nodes deep. One file gave 36 rules and a 548 KB document.
- `floss -j` returns four lists of strings (static, stack, tight, decoded) and language-specific ones, with different fields per kind. One file gave 3,666 static strings and one stack string.

capa took 28 seconds and 0.96 GB for a 360 KB executable, FLOSS 46 seconds and 1.1 GB. Earlier measurements on 800 KB executables reached 105 and 155 seconds, and 1.3 and 2.6 GB.

Installing them differs. capa and FLOSS publish one self-contained executable per platform in a zip, like YARA-X; FLOSS has no Linux aarch64 build. Detect It Easy needs Qt5, because its detection rules run in Qt's script engine. For Windows it publishes a zip with `diec.exe`, the Qt DLLs and the signature database. For Linux it publishes deb, rpm and AppImage packages only. The deb's payload is zstd-compressed, which the Python 3.13 standard library cannot read. The AppImage bundles Qt but contains only the GUI program, not `diec`.

## Decision

1. **One `tool` returns one table.** Its columns are declared in the catalog and do not vary by row. An output that holds several tables becomes several tools: `yara_x.pe_header`, `pe_sections`, `pe_imports`, `pe_exports`, `pe_resources`, `pe_signatures` and `pe_version_info`; `die.scan` and `die.entropy`; `capa.scan`; `floss.strings`.
2. **A row is the smallest item the tool enumerates**: an imported function, a detection, one match of a capa rule, one string. The parent's values are repeated on each row.
3. **Values are returned as the tool printed them.** Only the type is mapped to the catalog's classes. Small arrays (ATT&CK entries) are joined into one text. Deeper nesting (certificate chains, capa's match trees) is not returned; the whole document stays in the job directory as `output.json`.
4. **A tool that exits with a non-zero code ends the job as `E_TOOL_EXEC_FAILED`**, with the head of its standard error as the message. The server does not interpret exit codes or wording.
5. **The PE tools run `yr dump`** and share `tools.yara_x` and the settings of `mcp.adhoc.yara`. A file that is not a PE gives one `pe_header` row with `is_pe` false and no rows for the others.
6. **`capa.scan` takes `format` and `os`, `floss.strings` takes `kinds`, `min_length` and `format`.** `format` includes the shellcode formats. Paths to rules and signatures, backends and function filters are not exposed.
7. **`floss.strings` returns every kind by default.** `kinds` narrows it.
8. **capa's internally generated subscope rules are not rows.** Library rules are, marked by `is_library`.
9. **`setup-tools` installs capa and FLOSS pinned by version and SHA-256**, as it does YARA-X.
10. **Detect It Easy is installed by `setup-tools` on Windows only.** On Linux the operator installs it as an OS package; `setup-tools` looks for `diec` on `PATH`, checks that `diec --version` runs, and records its path. If it is missing or does not run, `setup-tools` warns and continues.
11. **All file tools share `mcp.adhoc.files.max_concurrent`.**

## Alternatives Considered

- **One tool per program, with a `kind` column and the union of all columns.** One job would return the whole PE. Rejected by the user: most columns would be empty on most rows, and a file with thousands of imports would bury its few sections and signatures behind them in the paging order.
- **One tool whose argument selects the table.** One enumeration value instead of seven. Rejected: the catalog would need tools whose columns depend on an argument, a concept nothing else uses.
- **One row per capa rule, with the match addresses joined into a text.** Fewer rows. Rejected: a `basis` could not cite the place where a capability was found, and a rule with many matches would need a cut-off.
- **Return capa's match tree as a JSON text column.** Rejected: one match can reach tens of kilobytes, and a row would stop being something an agent can read in a page. The tree is kept in `output.json` for a person.
- **Return only FLOSS's recovered strings by default, or never the static ones.** A smaller result, and static strings can already be searched with `search_strings`. Rejected by the user: a tool returns what it produces, and the caller narrows it.
- **Classify a tool's failure from its exit code** (capa documents codes for unsupported formats). Rejected: the codes belong to the tool and change with it; the message already says what happened.
- **Parse the PE in-house or add pefile or LIEF.** Rejected: `yr dump` is already installed and pinned, and its PE module covers the tables wanted.
- **Extract Detect It Easy's deb in `setup-tools`.** It would pin the version on Linux too. Rejected: it needs `dpkg-deb`, which only Debian-family systems have, or a new dependency to read zstd, and the binary is built against one Ubuntu release's libraries.
- **Use the AppImage.** It would not depend on the distribution. Rejected: it does not contain `diec`.
- **Leave Detect It Easy out.** Rejected by the user: packer and compiler identification is the cheapest first look at a carved file, at about 10 ms per file.
- **A separate concurrency limit for capa and FLOSS**, as ADR-0167 anticipated. Deferred: the shared limit of two already bounds the memory to a few gigabytes, and a second limit is a second number to explain. The configuration chapter says to size the limit to the host.

## Consequences

- An investigator can go from a carved or dumped file to its compiler and packer, its imports, its capabilities with ATT&CK entries and its recovered strings, and cite any row as a `basis`.
- The `tool` enumeration of `start_adhoc_analysis` grows from 10 to 21 values. No MCP tool is added.
- Seeing all of a PE takes up to seven jobs. Each runs `yr dump` again; one run takes well under a second.
- `tools.yaml` gains `capa`, `floss` and `die`, which no runner requires.
- On Linux the version of Detect It Easy is whatever the operator installed. It is recorded with each result but not pinned, and a result can change when the OS package is updated.
- Two capa or FLOSS jobs at once can use about 5 GB of memory.
- What the tools return but the rows do not hold (the Rich header, certificate chains, .NET metadata, match trees) is listed in `docs/design/12-open-issues.md`.

## Revisit When

- Investigators need capa's match tree or the certificate chain as rows.
- .NET assemblies carved from memory need their own module information.
- Detect It Easy publishes a self-contained Linux command-line build.
- Hosts run out of memory with the shared concurrency limit.
- A maintained rule or signature set has to be supplied to capa or FLOSS.

## References

- [ADR-0045](0045-pin-setup-tools-artifacts-by-version-and-sha256.md)
- [ADR-0118](0118-warn-when-the-host-has-no-dotnet-runtime-for-ez-tools.md)
- [ADR-0164](0164-generalize-ad-hoc-jobs-into-a-tool-catalog-and-keep-their-results.md)
- [ADR-0167](0167-run-analysis-tools-on-one-file-of-an-artifact-starting-with-yara-x.md)
- [ADR-0168](0168-carve-a-byte-range-into-a-derived-artifact-and-rename-memory-dump.md)
- `docs/mcp/06-evidence-access.md`, `docs/design/11-entrypoints.md`, `docs/design/12-open-issues.md`
