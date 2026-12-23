# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow calendar
versioning, `YYYY.M.N` (`N` counts releases within the month, from 0), with an
optional pre-release suffix `aN`, `bN` or `rcN` ([ADR-0271](docs/adr/0271-allow-a-pep-440-pre-release-suffix-in-the-product-version.md)).

Record each change under `Unreleased` as it is made. A release's section takes its
version and date when it is tagged, and its text becomes the notes of the GitHub release.

## [Unreleased]

### Changed

- Prefetch is read by the in-house reader on Windows too. Rows hold every volume a
  file references, and Prefetch analysis no longer needs PECmd or .NET. A case analyzed
  with PECmd keeps those rows until you run `run` or `reanalyze` again; until then
  `source=PECmdRunner` and the short row references issued for them are rejected.

### Removed

- PECmd and PECmdRunner. `setup-tools` no longer installs PECmd, and a `tools.pecmd`
  line in `tools.yaml` is ignored. If you keep your own `config.yaml`, remove the
  PECmdRunner entry and drop `run_on` from the SccaPrefetchRunner entry.

## [2026.12.0a1] - 2026-12-23

The first public alpha. Until the first stable release, interfaces, case stores and
capability names may change without a migration.

### Added

- Cases that hold hosts and their evidence: Windows disk images, memory captures
  with their page files, and collected files such as event logs, Registry hives and
  NTFS metadata. Files are extracted from a disk image with a profile.
- Analysis tasks that run external tools (EZ Tools, Hayabusa, Volatility 3, MemProcFS and
  others) and parsers written for this project, and store the results as normalized
  SQLite tables per capability. `setup-tools` installs the external tools pinned by
  version and SHA-256.
- An MCP server (stdio, and Streamable HTTP on loopback) for querying records across
  hosts, summarizing them, reading evidence files and running ad hoc analysis such as
  YARA scans. Records returned by a query carry a `_ref` that names their source.
- The `forensic-triage` skill for Codex and Claude Code, which investigates several hosts and
  writes a report with its sources and coverage gaps. Coverage is grouped by eight
  viewpoints, and the report explains which analyses were disabled by default and
  available on demand but not run.
- A sample investigation report for DFIR Madness Case 001 in English, with a
  Japanese translation.
