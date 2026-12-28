# ADR-0279: Run MemProcFS with UTC as Local Time

- Status: Superseded by ADR-0283
- Date: 2026-12-25
- Scope: `docs/design/08-runner-contract.md`「起動」

## Context

The same memory image analyzed on Windows and on a Linux host set to JST gave different times: in `process.csv`, `timeline_process.csv` and `timeline_all.csv`, 56 create and exit times of 28 terminated processes were 9 hours early on Linux, and FindEvil reported a `TIME_CHANGE` that Windows did not. MemProcFS's POSIX `SystemTimeToFileTime` (`vmm/oscompatibility.c`) converts a UTC time with `mktime` where it needs `timegm`.

## Decision

**On POSIX, `driver.py` sets `TZ=UTC0` before it loads MemProcFS.** Every launch of MemProcFS, analysis and ad hoc, goes through this script. On Windows nothing changes, as MemProcFS converts with the Win32 API there.

## Alternatives Considered

### Set `TZ` in the environment at each launch

Rejected. It puts a property of MemProcFS into the shared launcher, which would have to recognize the driver among the commands it starts.

### Correct the times while converting the CSVs

Rejected. The converter cannot tell which values went through the faulty function, and the difference depends on the host and the date.

### Patch MemProcFS

Rejected. The project installs the released archives (ADR-0231). The fault is reported upstream ([ufrisk/MemProcFS#443](https://github.com/ufrisk/MemProcFS/issues/443)).

## Consequences

- Times no longer depend on the analysis host's time zone.
- `runner_version` and `forensic_version` are raised, so a case analyzed before is analyzed again by the next `run`, on Windows too.

## Revisit When

The pinned MemProcFS converts with `timegm`.

## References

- [ADR-0208](0208-analyze-memory-with-memprocfs-forensic-mode.md)
- [ADR-0231](0231-install-memprocfs-from-its-release-archives.md)
- [ufrisk/MemProcFS#443](https://github.com/ufrisk/MemProcFS/issues/443)
