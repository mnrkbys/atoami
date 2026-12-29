# Read BITS Queues With an Own Parser

- Status: Accepted
- Date: 2026-12-29
- Scope: BITS job queues

## Context

BITS jobs can run a program when they finish and are used to download payloads. On the IR04 workstation the `Jobs` and `Files` tables of `qmgr.db` each give one row with an empty `Blob`, so no job is read from them. A byte search finds 9 job ids in `qmgr.db` and 11 in `edb.log`, two of them only in the log. Whether those bytes lie in freed space was not checked.

## Decision

- Read `qmgr.db`, `qmgr0.dat` and `qmgr1.dat` with our own runner, reusing the ESE reader and log replay.
- Recover jobs by searching the raw bytes of the database, its logs and the queue files for the markers BITS writes.
- One capability, `bits_jobs`, one row per job and file, with `record_origin` telling live from recovered.
- Follow the format as described by Sootmark/bits; do not port its code.

## Alternatives Considered

- BitsParser, qmgr_bits_parser, ANSSI-FR/bits_parser as external tools: another tool to install and pin, their output adds their own judgments or omits offsets, and BitsParser fails on 16 KiB pages.
- Live rows only: nothing on the IR04 workstation.
- Walking ESE free space and log records: much more code than a byte search, for records the search already finds.

## Consequences

- A record split across pages or log sectors is found partly or not at all.
- Older versions of a job appear as separate rows.
- The program-on-completion fields are checked on built input only.

## Revisit When

- A sample shows records the byte search misses, or an external parser covers both formats without judgments.

## References

- `docs/design/10-normalized-schema.md` 10.15
