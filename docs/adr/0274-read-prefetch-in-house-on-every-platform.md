# ADR-0274: Read Prefetch In-House on Every Platform and Drop PECmd

- Status: Accepted
- Date: 2026-12-23
- Scope: `docs/design/05-configuration.md`, `docs/design/10-normalized-schema.md` 10.4「prefetch_execution」, `docs/design/11-entrypoints.md`, `docs/design/14-quality-and-ops.md`, `atoami/runners/prefetch/`, `atoami/tool_setup/`, `config/`

## Context

`prefetch_execution` had two runners, PECmdRunner on Windows and SccaPrefetchRunner on Linux. ADR-0113 kept the in-house reader on Linux and left Windows on PECmd. Two runners mean two code paths, rows that differ between platforms, and a .NET tool to lock and install for one capability.

The two runners were compared on 2026-12-23 on the same inputs, with the PECmd build of the setup lock:

- Real files: 196 readable version-30 files and one zero-filled file from the IR04 test image. Versions 17, 23, 26 and 31 had no real sample; they were compared on synthetic files only. The synthetic files are built from the project's own reading of the format, so they are weak independent evidence.
- On the synthetic files of every version and compression, the columns were equal. PECmd adds `details.ParsingError`.
- On the real files, two files differed besides that key, and both were losses on the PECmd side: its JSON holds at most two volumes (`CONSENT.EXE` references three), and its `Directories` string joins the last entry of one volume to the first of the next (`FTK IMAGER.EXE`).
- A corrupt file among good ones: both produced the good rows and a warning. A file with truncated volume information: the in-house reader kept the loaded files and reported the partial read; PECmd's row had no loaded files and no volumes.
- A directory with no `.pf` file: the in-house reader completes with no rows; PECmdRunner failed the task.
- 196 files took 2.1 s in-house and 1.1 s with PECmd.

The reader uses no operating system API. It has not been run on Windows yet.

## Decision

**SccaPrefetchRunner reads Prefetch on Windows and Linux, and PECmdRunner is removed.** The user approved this. `setup-tools` no longer locks or installs PECmd. There is no compatibility layer for the old runner name or the `tools.pecmd` key, in line with the alpha stage.

This replaces the Windows side of ADR-0113's runner selection; its decision for Linux now applies to both platforms. The hash check ADR-0113 added is unchanged.

The change is merged only after the reader has been run on a real Windows machine.

## Alternatives Considered

### Keep PECmd on Windows

Rejected. It stores less on the files compared, and nothing it alone provides is used.

### Keep PECmdRunner disabled in `config.yaml`

Rejected. A runner nobody runs still needs its tool, lock entry and tests.

## Consequences

- Rows of the two platforms agree, and `volumes` is no longer capped at two.
- Prefetch analysis on Windows needs no EZ Tools and no .NET.
- A case analyzed with PECmdRunner keeps those rows until it is analyzed again: the next `run` or `reanalyze` removes them as orphan sources and runs SccaPrefetchRunner (ADR-0027, design 8). Its output is unchanged, so its `rules_version` stays.
- A `config.yaml` of the user's own that names PECmdRunner no longer loads. A `tools.pecmd` line left in `tools.yaml` is ignored.
- Versions 17, 23, 26 and 31 rest on the reader alone; real samples would strengthen it.

## Revisit When

- A Prefetch format appears that the in-house reader cannot read and PECmd can.

## References

- ADR-0027: Select Runners by Execution Platform in `config.yaml`
- ADR-0038: Read the Prefetch Structures with ctypes
- ADR-0113: Confirm the Prefetch Executable's Full Path by the File's Hash, and Keep Reading Prefetch In-House on Linux
