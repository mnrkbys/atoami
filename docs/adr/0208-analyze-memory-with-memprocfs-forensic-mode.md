# ADR-0208: Analyze Memory with MemProcFS's Forensic Mode as One Capability per CSV, Run in Its Own venv

- Status: Accepted（同梱のエントリの有効・無効の決定はADR-0215が置き換えた / the shipped-enabled decision is superseded by ADR-0215）
- Date: 2026-11-25
- Scope: `docs/design/08-runner-contract.md`「MEMORY_DIRの処理方針（MemProcFS Runner）」, `docs/design/10-normalized-schema.md` 10.12節, `docs/design/09-result-store.md`「`_memprocfs/`」, `docs/design/05-configuration.md`, `docs/design/11-entrypoints.md`「MemProcFSの導入」, `docs/design/03-data-model.md`, `docs/design/02-architecture.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.75節, `docs/mcp/06-evidence-access.md`「MemProcFSのYARA走査（`memprocfs.yara`）」, `docs/mcp/07-tool-catalog.md`, `docs/mcp/08-capability-query-profile.md`

## Context

Memory images are analyzed with Volatility 3 alone. In the IR03 case (DFIR Madness Case 001 desktop, Windows 10 19041), Volatility's `windows.netscan.NetScan` left the owner of 25 of 115 connections unreadable, including the two connections to the C2 at `203.78.103.109:443`. MemProcFS 5.19.4, run by hand on the same image and page file, returned their owners: PID 3316 (`powershell.exe`) and PID 8324 (`coreupdater.exe`). No investigator run had established those owners (chapter 12). MemProcFS also decompresses Windows 10+ compressed memory and detects virtual machines inside an image. Chapter 12 left open the license, the way to integrate it, how to store its results, and symbols.

Facts checked on 2026-11-25:

- MemProcFS is published on PyPI as `memprocfs` (5.19.4, AGPL-3.0), with wheels for Windows x64 and Linux x86_64 only. On Linux it bundles `libMSCompression.so` (GPLv3). This package is itself AGPL-3.0-or-later, so either can be combined with it.
- Its Python API opens an image without mounting (`memprocfs.Vmm([...])`). Forensic mode (`-forensic 1..4`) reads the image once and writes 28 CSV files under `/forensic/csv/`, one per category, with that category's own columns and all times in UTC. It also writes three Elasticsearch-oriented JSON files whose generic columns (`obj`, `addr`, `num`, `desc`) change meaning with the record type, and an SQLite database with an undocumented schema.
- FindEvil's `YR_*` detections use built-in YARA rules under the Elastic License 2.0. They run only when `-license-accept-elastic-license-2-0` is passed. The other FindEvil detections (`PE_INJECT`, `PROC_PARENT`, `PRIVATE_RWX`, …) do not need it.
- The API also scans memory with YARA: `process.search_yara()` scans a process's virtual memory and `vmm.search_yara()` scans physical memory, each with an address range and a result limit. Results give the rule, tags, meta and the addresses matched for each string.
- Volatility runs no YARA during analysis. Its plugin catalog takes only plugins without required arguments (10.1節「対象とするプラグイン」), and `windows.vadyarascan.VadYaraScan` needs rules, so it became an ad-hoc tool (ADR-0084). That followed from the catalog rule, not from a decision to keep YARA out of analysis; server-side rule sets (ADR-0170) came later.

## Decision

1. **MemProcFS runs out of process, from its own venv.** `setup-tools` installs `memprocfs`, pinned by version and hash in `config/memprocfs-requirements.txt`, into `<tools_root>/memprocfs/venv/`, the same way as `volatility3` and `speakeasy`. `tools.memprocfs` records that venv's Python. The runner and the ad-hoc worker start an in-house driver script with it.
2. **Each forensic-mode CSV is its own capability, `mpfs_<CSV name>`, with the CSV's columns.** All 28 are included. A hand-written catalog (`memprocfs_catalog.yaml`) declares each column's type, because a CSV carries none. Column names follow the 10.1 snake_case rule, with prefix `mpfs_`. Addresses are normalized to Volatility's `0x` plus 16 lowercase hex digits. Two or more time columns make a capability pattern B. MemProcFS rows are not matched against Volatility rows.
3. **Forensic mode runs once per `memory_dir` and is shared by all the capabilities' tasks**, under `<artifact_id>/_memprocfs/`, with an OS file lock and a record of the input's identity that is removed before the old CSVs are touched and written last, as ADR-0080 does for ESE log replay. A failure is recorded for the `run` operation, so the other tasks of the same run fail with it instead of each running forensic mode again; the next run retries. Each task copies its own CSV into its capability's `raw/` and reports that copy as its raw output. The shipped `config.yaml` lists every capability with `enabled: false`, so a host without `memprocfs` still runs everything else.
4. **Arguments are fixed:** `-device`, `-pagefile0`/`-pagefile1` for the page files that `swap_files` names `pagefile.sys`/`swapfile.sys`, `-forensic 1`, `-disable-python`, `-waitinitialize` and `-vm` (detection only). No YARA rules are passed during analysis, as with Volatility.
5. **The Elastic License 2.0 rules are off by default.** `config.yaml`'s `memprocfs.accept_elastic_license_2_0: true` passes the acceptance flag. Accepting is the operator's act.
6. **An ad-hoc analysis tool, `memprocfs.yara`, scans memory with YARA.** It takes `rules` (refusing `include`) or a server-side `rule_set` (ADR-0170's names; a rule set whose files use `include` is refused, so that the one file passed to MemProcFS, whose SHA-256 is recorded, is exactly what was scanned), and optionally `pid` and an address range. Without `pid` it scans physical memory as captured, so compressed pages are not decompressed and a miss there is not evidence of absence. It returns one row per rule, string and address, and a row without them for a condition-only match if MemProcFS reports one. It does not require the capabilities to have been analyzed.
7. **MemProcFS capabilities carry no intent tags**, so `query_by_intent` results are not doubled by rows that overlap Volatility's.

## Alternatives Considered

- **Import `memprocfs` into this package's process.** Least code. Rejected: a native crash in MemProcFS on a damaged image would take down the worker or the MCP server, a call stuck in native code cannot be cancelled or timed out, and its Python version and dependencies would become this package's. A note in chapter 12 records a crash when its Python plugin layer loaded under Python 3.14.
- **Mount the image with the release binary (FUSE on Linux, Dokany on Windows) and read the CSVs from the mount.** Rejected: mounting needs drivers and privileges, and WSL may not support it. The Python API gives the same files without a mount.
- **Add MemProcFS rows to the existing Volatility capabilities as a second source.** Rejected: each Volatility capability's columns are its plugin's, and MemProcFS's differ. Merging them would need a column mapping, which is interpretation.
- **Ad-hoc tools only, no capabilities.** Lighter. Rejected: forensic mode's output could not be filtered or ordered by time with `query_records`.
- **Only the CSVs that complement Volatility (process, net, findevil), or only the memory-specific ones.** Rejected by the user, who chose all 28. `timeline_all` repeats the other timelines' rows, and `files`, `eventlog` and `timeline_ntfs` overlap the disk side; they are stored as written.
- **Also read the JSON output.** It has types the CSVs lack (registry keys and values, VAD, heap, certificates). Rejected for now: its generic columns change meaning by type, so storing it would need a per-type mapping. Recorded in chapter 12.
- **Always accept the Elastic License 2.0, or never use those rules.** The first would make every operator accept a license without noticing. The second would leave no way to use the rules. A default-off setting lets the operator choose.
- **Pass a default YARA rule set (`forge-core`) to forensic mode during analysis.** It would fill `yara.csv` on every run. Deferred by the user: whether to scan with YARA during analysis is to be decided together for Volatility and MemProcFS (chapter 12).

## Consequences

- A `memory_dir` is analyzed by both Volatility and MemProcFS. A value one reads and the other does not (such as a connection's owner) is visible side by side in the two sets of capabilities, which helps when one tool fails on an image.
- Forensic mode keeps its SQLite database in memory (`-forensic 1`), so a large image needs memory proportional to its findings; MPF-020 measures it on IR03.
- Symbols come from Microsoft's symbol server, as with Volatility. Offline, fewer values are readable.
- Linux aarch64 is not supported, because `memprocfs` has no wheel for it.
- `yara.csv` and, when no virtual machine is detected, `virtualmachines.csv` stay empty.
- Changing `accept_elastic_license_2_0` changes the shared record's identity, so the next forced run re-runs forensic mode. The differential run alone does not re-run the tasks.

## Revisit When

- Scanning memory with YARA during analysis is decided (chapter 12).
- Analysis of a detected virtual machine's own memory is needed.
- `memprocfs` publishes a Linux aarch64 wheel, or changes its CSV columns in a pinned update.

## References

- ADR-0066, ADR-0080, ADR-0081, ADR-0084, ADR-0141, ADR-0170, ADR-0172, ADR-0173, ADR-0200
- MemProcFS wiki: `FS_Forensic`, `FS_Forensic_CSV`, `FS_Forensic_JSON`, `FS_FindEvil`, `FS_Forensic_Yara`, `_CommandLine`, `API_Python_Search` (read 2026-11-25)
