# ADR-0074: Replay ESE Transaction Logs In-House onto a Copy

- Status: Accepted
- Date: 2026-10-18
- Scope: `docs/design/08-runner-contract.md`「ESEのトランザクションログの適用（SRUM・UAL）」, `docs/design/03-data-model.md` 3.1.8・3.1.9, `docs/design/10-normalized-schema.md` 10.8・10.9, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.18, `docs/design/02-architecture.md`, `artifact_processor/runners/ese.py`, `artifact_processor/runners/ese_replay/`

## Context

SRUM (ADR-0071) and UAL (ADR-0072) are ESE databases with transaction logs beside them. A database copied while its service writes is dirty: its header does not say clean shutdown, and the latest changes are only in the logs. Both runners read such a database as it is and record `W_ESE_DATABASE_DIRTY`. A `Current.mdb` copied from a running server is usually dirty, so the recent accesses of the year are lost.

When SRUM was designed, the user chose to apply the logs in-house, falling back to Windows' `esentutl /r` on a copy only if in-house replay proved impossible. With that fallback, Linux would not apply the logs at all. The question was left open in chapter 12.

What is known about the format:

- No published specification exists. Microsoft's ESE source (`microsoft/Extensible-Storage-Engine`, MIT, read at commit 7030fe7) is the only detailed description. Redo lives in `_log/logredo.cxx`.
- The source defines 85 record types, not counting gaps, retired types and reserved types:
  - about 34 rewrite pages;
  - 15 delimit transactions;
  - 36 write nothing to pages (backup, restore and checkpoint marks, and the like).
- These record types were observed:
  - **SRUM logs of a Windows 10 host:** 19 types (generations 0x1419–0x141C).
  - **A dirty database made with `esent.dll`:** 32 types. The database was made by inserting, updating, deleting, rolling back, using counters and long values, dropping tables and indexes, shrinking and zeroing unused space, then ending the process without `JetTerm`.
- `esentutl /r` recovers a copy of that database, so its result can be the oracle.
- ESE's own recovery works in two steps:
  1. It first redoes every logged page change.
  2. It then undoes the transactions still open at the end of the log, using a version store it rebuilt during redo.
- A page change is redone only when the page's `dbtime` equals the record's `dbtime` before the change. When the page's `dbtime` is already at or past the record's `dbtime` after the change, the record is skipped.
- One log stream can carry several databases. UAL's `Current.mdb` and `SystemIdentity.mdb` share the `Svc` logs. Attach records bind a database signature to the number the log uses for it.
- The database header names the oldest and newest log generations required to make the database consistent (`lGenMinRequired`, `lGenMaxRequired`). Each log's header carries its generation and the log signature the database header also holds.

## Decision

- **Replay in-house, in Python, on Windows and Linux alike, onto a copy.**
  - The database is copied to a temporary directory under the capability's directory, and the logs are replayed onto the copy, which is then read.
  - The temporary directory is removed at the end of the run.
  - The evidence is never written.
- **Logs are chosen by header, not by name.** The replay uses:
  - the `*.log` files in the database's directory whose log signature matches the database's;
  - in generation order;
  - from `lGenMinRequired` to the last log of an unbroken run of generations.
  - A single-file input has no logs.
- **The result is what `esentutl /r` gives.** Redo applies the database's own records, selected by its signature through the attach records, with ESE's `dbtime` rule. Transactions open at the end of the log are undone.
- **Only verified record types are applied.** A page-rewriting type is applied only if a test database has shown it to match `esentutl /r`. Types that rewrite no page are skipped. Any other type stops the replay.
- **Any failure falls back to the present behaviour.** These cases fall back:
  - a missing required generation;
  - a `dbtime` that matches neither side;
  - an unhandled record type.

  The evidence is then read as it is, with `W_ESE_DATABASE_DIRTY`, and its reason says why. A partly replayed copy is never read.

  A gap after `lGenMaxRequired` stops the replay at the gap with `W_ESE_LOGS_UNUSED`. The database is consistent there.
- The SRUM and UAL runners' `rules_version` goes up, since a dirty database now yields more rows.

## Alternatives Considered

- **`esentutl /r` on a copy.**
  - Exact by definition.
  - It exists only on Windows, so a Linux run would keep losing the logged changes. The user chose it only as the fallback if in-house replay were impossible, and the source shows it is not.
- **Read as is, and only warn.** The present behaviour. The most recent records are what an investigation of a live system usually needs.
- **Redo only, keeping uncommitted changes.**
  - It would expose what a transaction was doing when the copy was taken.
  - But it yields a state ESE never presents, so `esentutl /r` could not serve as the oracle. A partial transaction's rows would also look like committed facts.
- **Apply every page-rewriting type the source defines.** These types have no test database:
  - page moves (shrinking inside the database);
  - the legacy split and merge;
  - 64-bit counters.

  Code that has never been compared with ESE would turn a known loss (the warning) into silently wrong rows.
- **Replay once per artifact and share the copy between capabilities.** A run serves one capability (chapter 7). Sharing needs a cache that outlives runs, with its own invalidation and cleanup. Repeating the replay costs a copy of the database per capability: about 110 MB for the Windows 11 host's SRUM, across 12 capabilities.
- **Keep the replayed copy under `raw/`.** Useful for ad-hoc queries, but it takes the database's size once per capability, and the rows are in `normalized.sqlite` already.

## Consequences

- A dirty SRUM or UAL database with its logs yields the rows Windows would show after recovery, on either platform.
- `W_ESE_DATABASE_DIRTY` now means the replay could not be done, and says why.
- The fixtures include dirty databases made with `esent.dll`, their logs, and the rows `esentutl /r` recovered. They are made on Windows; CI does not need Windows.
- The replay is not a complete implementation of ESE recovery. The record types it does not apply are an open issue in chapter 12.
- A run on a dirty database copies it first, once per capability. Removing the repetition is an open issue in chapter 12.

## Revisit When

- A sample stops on a record type that is not applied. That type then needs a test database.
- Copying once per capability becomes a measurable share of a run.
- An investigation needs the uncommitted changes.

## References

- [ADR-0071](0071-parse-srum-in-house-through-a-table-catalog.md)
- [ADR-0072](0072-parse-ual-in-house-with-daily-counts-as-child-rows.md)
- [microsoft/Extensible-Storage-Engine](https://github.com/microsoft/Extensible-Storage-Engine) (`dev/ese/src/ese/_log/logredo.cxx`, `dev/ese/src/inc/logapi.hxx`, `dev/ese/src/inc/daedef.hxx`)
