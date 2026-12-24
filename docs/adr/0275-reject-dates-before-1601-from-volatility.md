# ADR-0275: Store a Volatility Date Before 1601 as Absent, and Convert FILETIMEs the Same Way on Every Host

- Status: Accepted
- Date: 2026-12-24
- Scope: `docs/design/10-normalized-schema.md` 10.1, `docs/design/08-runner-contract.md`, `atoami/runners/memory/`

## Context

ADR-0082 keeps memory time values as Volatility returns them, including a thread's exit time of 1600. Two things showed that this is wrong:

- The same image gave different results by host. `windows.threads` had 4,280 records on Linux and 2,326 on Windows, `windows.thrdscan` 4,226 and 2,292. Volatility converts with `datetime.fromtimestamp`, which on Windows rejects every date before 1970.
- The value is not a time. In a 4 GiB Windows image, every thread that was not terminated (1,954 of 2,142 listed, 1,934 of 2,115 scanned) held a value with the high bit set in `ExitTime`, shaped like a kernel address. Read as a signed number it becomes a date in 1600. Every terminated thread held a time of the day of the capture.

In all six `_ETHREAD` layouts looked at in `ntkrnlmp` symbol files (five x64, one x86), `_ETHREAD.ExitTime` and `_ETHREAD.KeyedWaitChain` (a `_LIST_ENTRY`) share an offset, so before a thread ends the field reads as a kernel address. Volatility's `ETHREAD.get_exit_time` converts it without checking whether the thread has ended. A kernel address has its highest bit set on x64, and by the same reasoning on x86, where both halves of the list entry are at or above `0x80000000`; no x86 image was examined.

The catalog already described a running thread as having no exit time.

On the same image no other date column had a value before 1601. `windows.registry.userassist` had two dates between 1601 and 1970, in `UEME_CTLSESSION` values.

## Decision

1. **A date before 1601 is stored as absent, with the kind `unparsable`.** A FILETIME is an unsigned count from 1601, so no earlier date can be one. The rule applies to every `datetime` column of every plugin. The raw output keeps the value the plugin returned.
2. **Dates from 1601 on are kept**, however unlikely.
3. **The `typedjsonl` plugin replaces `conversion.wintime_to_datetime`** with the same conversion computed by adding a `timedelta` to the Unix epoch, so that a host does not decide which old dates survive.
4. `VolatilityRunner.runner_version` goes up.

This replaces the second bullet of ADR-0082's decision 2 ("Values are kept as Volatility returns them"). The rest of ADR-0082 stands.

## Alternatives Considered

- **Reject every date before 1970**, which is what Windows did. Rejected: a real old date, for example a forged one, would be lost.
- **Reject only before 1601 and leave the conversion alone.** Rejected: dates between 1601 and 1970 would still differ by host.
- **Decide from `CrossThreadFlags`.** Rejected: it would be a rule for two plugins, and needs a value they do not return.

## Consequences

- A running thread no longer contributes an `exit_time` record.
- Windows now reports dates between 1601 and 1970 that it used to drop.
- The replaced function must be checked when Volatility is updated.

## Revisit When

- Volatility converts FILETIMEs the same way on every host.
- A plugin reports a date from a format that can express times before 1601.

## References

- [ADR-0082](0082-make-every-time-of-a-multi-time-row-a-child-row.md)
