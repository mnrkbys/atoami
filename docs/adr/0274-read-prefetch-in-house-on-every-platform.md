# ADR-0274: Read Prefetch In-House on Every Platform and Drop PECmd

- Status: Accepted
- Date: 2026-12-23
- Scope: `docs/design/05-configuration.md`, `docs/design/10-normalized-schema.md` 10.4「prefetch_execution」, `docs/design/11-entrypoints.md`, `docs/design/14-quality-and-ops.md`, `atoami/runners/prefetch/`, `atoami/tool_setup/`, `config/`

## Context

`prefetch_execution` had two runners, PECmdRunner on Windows and SccaPrefetchRunner on Linux. ADR-0113 kept the in-house reader on Linux and left Windows on PECmd. Two runners mean two code paths, rows that differ between platforms, and a .NET tool to lock and install for one capability.

The two runners were compared on 2026-12-23 on the same inputs, with the PECmd build of the setup lock:

- Real files: 196 readable version-30 files and one zero-filled file from the IR04 test image. This comparison had no real sample of versions 17, 23, 26 or 31; they were compared on synthetic files only. The synthetic files are built from the project's own reading of the format, so they are weak independent evidence.
- On the synthetic files of every version and compression, the columns were equal. PECmd adds `details.ParsingError`.
- On the real files, two files differed besides that key, and both were losses on the PECmd side: its JSON holds at most two volumes (`CONSENT.EXE` references three), and its `Directories` string joins the last entry of one volume to the first of the next (`FTK IMAGER.EXE`).
- A corrupt file among good ones: both produced the good rows and a warning. A file with truncated volume information: the in-house reader kept the loaded files and reported the partial read; PECmd's row had no loaded files and no volumes.
- A directory with no `.pf` file: the in-house reader completes with no rows; PECmdRunner failed the task.
- 196 files took 2.1 s in-house and 1.1 s with PECmd.

The reader uses no operating system API.

It was then checked on a real Windows 11 machine (10.0.26200) at commit `a894526c` on 2026-12-24:

- The check below passed: the run completed with SccaPrefetchRunner as the source of its rows.
- The machine's own 427 Prefetch files were read by both builds, and neither had a file the other did not. The report holds counts and column names only: every compared column of the `pf_files` rows (all but `id`, `_source` and `source_file`) was equal except `details`, which differed on all 427, and `directories`, which differed on one. Child tables were not compared. The values behind those two differences were not inspected, and the format version of each file is not recorded (Windows 11 writes version 31).

## Decision

**SccaPrefetchRunner reads Prefetch on Windows and Linux, and PECmdRunner is removed.** The user approved this. `setup-tools` no longer locks or installs PECmd. There is no compatibility layer for the old runner name or the `tools.pecmd` key, in line with the alpha stage.

This replaces the Windows side of ADR-0113's runner selection; its decision for Linux now applies to both platforms. The hash check ADR-0113 added is unchanged.

The change is merged only after a real Windows machine has passed one check: a normal `run` on a registered `prefetch_dir`, with the shipped runner mapping and no PECmd or .NET configured for the task, completes and stores its rows with SccaPrefetchRunner as their source.

## Alternatives Considered

### Keep PECmd on Windows

Rejected. It stores less on the files compared, and nothing it alone provides is used.

### Keep PECmdRunner disabled in `config.yaml`

Rejected. A runner nobody runs still needs its tool, lock entry and tests.

## Consequences

- Rows of the two platforms agree, and `volumes` is no longer capped at two.
- Prefetch analysis on Windows needs no EZ Tools and no .NET.
- A case analyzed with PECmdRunner keeps those rows, but not every reference to them. From the upgrade on, a short row reference issued for them (`…/PECmdRunner/…`) is rejected, and so is `source=PECmdRunner`. A query without `source` still returns the rows, with references that carry the full class name.
- To replace them, run `run` or `reanalyze` over the artifact and query again. By default it removes the rows of a source that is no longer configured before the first task (ADR-0027, design 8); `--keep-orphan-sources` keeps them. SccaPrefetchRunner runs unless the case already holds its valid result. Its output is unchanged, so its `rules_version` stays.
- A `config.yaml` of the user's own that names PECmdRunner no longer loads. A `tools.pecmd` line left in `tools.yaml` is ignored.
- Versions 17, 23 and 26 have no real-file evidence here. Version 31 has: the reader was checked on 512 Windows 11 files (ADR-0038, design 10.4) though not against this PECmd build. The 427 files compared above are not counted as version-31 evidence, since their versions were not recorded.

## Revisit When

- A Prefetch format appears that the in-house reader cannot read and PECmd can.

## References

- ADR-0027: Select Runners by Execution Platform in `config.yaml`
- ADR-0038: Read the Prefetch Structures with ctypes
- ADR-0113: Confirm the Prefetch Executable's Full Path by the File's Hash, and Keep Reading Prefetch In-House on Linux
