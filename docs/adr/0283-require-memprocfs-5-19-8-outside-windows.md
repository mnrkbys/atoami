# ADR-0283: Require MemProcFS 5.19.8 Outside Windows Instead of Running It in UTC

- Status: Accepted
- Date: 2026-12-27
- Scope: `docs/design/08-runner-contract.md`「起動」

## Context

[ADR-0279](0279-run-memprocfs-with-utc-as-local-time.md) sets `TZ=UTC0` before MemProcFS is loaded, because its Linux build converted some times as local ones ([ufrisk/MemProcFS#443](https://github.com/ufrisk/MemProcFS/issues/443)). MemProcFS 5.19.8 fixes it. On the CLIENT-02 image, its 38 forensic CSVs under `UTC0`, `Asia/Tokyo` and `America/New_York` are the same rows as those of 5.19.7 under `UTC0`.

Upstream replaces the files of one release tag, so the pinned 5.19.7 archives can no longer be downloaded, and the pin moves to 5.19.8. A user who updates this package keeps the installed MemProcFS until `setup-tools` is run.

## Decision

**The driver no longer changes `TZ`, and outside Windows it refuses to analyze or scan with a MemProcFS before 5.19.8**, naming the command that installs the pinned one. It still answers `--version`. Windows is not checked: its build converts with the Win32 API.

`runner_version` and `forensic_version` are not raised, as the rows do not change.

## Alternatives Considered

### Keep setting `TZ=UTC0`

Rejected. It would keep a workaround for a release that is no longer installed, and `UTC0` would hide a return of the fault from a comparison of outputs.

### Remove the workaround without a check

Rejected. An updated package over an older MemProcFS would shift times without any sign.

### Warn and go on

Rejected. The shifted times are stored and read as facts; a warning on the run does not follow them.

## Consequences

- After updating, a Linux user with an older MemProcFS gets a failed run until it is installed again.

## Revisit When

MemProcFS changes how it converts times.

## References

- [ADR-0279](0279-run-memprocfs-with-utc-as-local-time.md)
- [ufrisk/MemProcFS#443](https://github.com/ufrisk/MemProcFS/issues/443)
