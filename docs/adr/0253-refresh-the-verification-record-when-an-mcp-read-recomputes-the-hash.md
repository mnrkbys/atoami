# ADR-0253: Refresh the Verification Record When an MCP Read Recomputes a Whole-File Hash

- Status: Accepted
- Date: 2026-12-14
- Scope: `docs/design/03-data-model.md`「ファイル単位の整合性表」「検証結果の再利用」, `docs/design/09-result-store.md` 9.1, `docs/mcp/06-evidence-access.md`, `artifact_processor/core/integrity.py`, `artifact_processor/mcp/evidence_target.py`, `artifact_processor/mcp/search_strings.py`

## Context

ADR-0249 lets a large file's whole hash be taken from a per-file `verified` record (ADR-0041's table) for 24 hours. It limited the writers of the record to `run`, `reanalyze`, `extract` and `verify-artifact`: MCP reads and ad-hoc jobs reused a record but "do not write the table (ADR-0041)", so after 24 hours each of them hashed again, every time, until one of those four ran. In a long chat session the investigator's own reads are what recompute the hash (a 5 GiB memory image takes about 11 s, a 24 GB image about 95 s), and nothing in that session refreshes the record the next job needs. ADR-0041 kept the MCP server from writing `integrity/` altogether, and `docs/design/09-result-store.md` 9.1 said so.

The user decided (2026-12-14) to reverse that part of ADR-0249: when a read recomputes a large file's whole hash and it matches the registered value, the read refreshes the file's record, as extraction and `verify-artifact` already do.

## Decision

1. **A read that recomputed a large file's whole hash, found it equal to the table's entry for the file, and saw the file's stamp (size, mtime, ctime, inode, device, storage) unchanged around the read, refreshes that entry's `verified` to now.** It applies to `verify_files` (ad-hoc Volatility, MemProcFS and file jobs, `read_evidence_file`, `query_registry_adhoc`) and to the `search_strings` verifier, for a directory artifact's table and for a stand-alone file's `fold: file` table. The reuse rules of ADR-0249 are unchanged: a reuse does not refresh, and the refresh is the same 24 hours from now.
2. **Never on a mismatch, a partial read or a failed read.** The refresh runs only after the comparison succeeded, so a mismatch (`E_INPUT_HASH_MISMATCH`), a read stopped by the caller's deadline, an unreadable file, and a file whose stamp moved during the read leave the table as it was. A mismatch does not drop the other records from here (`run`, `reanalyze`, `extract` and `verify-artifact` do, as before).
3. **Only an existing trusted table is refreshed.** The table is loaded again after the read, and must still fold to the recorded hash and contain the file's entry with the measured hash. The refresh changes that one entry's `verified` and nothing else; no table is made from an MCP read, and a deleted artifact or a replaced one is not given a table back (a missing or non-matching table is left alone). A directory artifact without a trusted table is read whole as before and writes nothing.
4. **Every mutation of a case's integrity tables is serialized by one lock file of the case, `<case_dir>/integrity/.tables.lock`, held only for a load, a change and a replace.** It is taken by `write_integrity_table` (registration, `run`, `extract`), `drop_verifications`, `delete_integrity_table` and the host-wide deletion, with a wait, and by the refresh **only tried**: a lock held by another makes the refresh skipped (a refresh is optional, and a wait would outlast the caller's deadline or stop request; it costs one read next time). The lock is never held while evidence is read or hashed, and the case lock is not taken. **The lock file is made once and never unlinked** while the case exists (it goes with the case directory): a file unlinked while another process has it open, or is about to open it, stops being the one lock, since an open followed by a non-blocking acquire is not atomic with respect to an unlink and a re-creation, and Windows cannot delete a locked file. `delete-case` takes the same lock around its withdrawing rename (not on Windows, where a directory with an open file cannot be renamed and no refresh runs, since a verification is not reusable there), so a refresh that has passed its checks and is writing finishes before the directory leaves the case's name, and a later refresh finds the lock file is no longer the path's. There is no lock beside a table. Case IDs are reusable (`delete-case`, then `create-case` under the same ID, without this lock), so after the refresh takes the lock it checks that the path still names the file it locked (the descriptor's device and inode equal the path's): a refresh preempted between opening and locking, across a deletion and re-creation of the case, then holds a file nothing else asks for and does not write. The lock file is confined to the case like the tables (one outside it, or a link, is not used and nothing is written), and the refresh never creates a missing directory (a removed host or case is not recreated).
5. **Under the lock the refresh re-reads before it writes.** The table is loaded again and must still be a trusted one of the recorded hash with the file's entry equal to the measured hash, and `case.yaml` is read again: it must still be the same case lifetime (`creation_operation_id`, which a case made again under the same ID does not share) and register the artifact under the hash the read verified against. A malformed registration (`hosts` or `artifacts` of the wrong shape) counts as not registered too. Failing to read `case.yaml` at that point counts as not registered: the refresh is skipped and the successful evidence verification is kept. Otherwise nothing is written, so an artifact deleted, re-registered or invalidated during a long read is not given a table back. A write that fails only leaves the record as it was.

This reverses the part of ADR-0249 that says MCP reads and ad-hoc jobs do not write the table, and the sentence of ADR-0041 that MCP reads do not write it, for this one record. Both keep their text; their `Status` points here.

## Alternatives Considered

### A. Keep MCP reads read-only and ask the investigator to call `verify-artifact`

The state of ADR-0249. Rejected by the user: the skill's call at the start of an investigation covers 24 hours only, and a long session pays for hashing again in its second day.

### B. Write the table under the case lock

Rejected. Ad-hoc jobs run outside the case lock by design (ADR-0084) so that a job does not block `run`; taking it for one file's record would make a read wait for a run. A lock of the integrity tables, held for a load and a replace (decision 4), gives the serialization without that wait.

### G. A lock file per table, removed with its table

Rejected after review (two reworks): the file is unlinked while it may be open or about to be opened, so two processes can each hold "the" lock on different inodes (an open and a non-blocking acquire are not atomic against an unlink and a re-creation), and Windows cannot delete a locked file. One stable file per case has neither problem.

### E. A lock-free refresh (reload, then replace)

Rejected after review: the reload and the replace are two steps, and a deletion, a new registration's table or an invalidation that lands between them is overwritten. A second existence check narrows the window and does not close it.

### F. Let the refresh wait for the lock

Rejected after review: a wait is outside the caller's deadline and stop request (`search_strings`, ad-hoc jobs). The refresh tries the lock and gives up.

### C. Make a table where there is none

Rejected. A table is made when the whole artifact was walked and matched (ADR-0041's one rule); a read of one file is not that.

### D. Refresh on a reuse as well, to extend the 24 hours

Rejected (ADR-0249 decision 3): reuse does not extend a verification.

## Consequences

### Positive

- A session pays for a large file's hash at most once in 24 hours without calling anything, whichever tool reads it first.

### Negative

- The MCP server and ad-hoc workers are writers of `integrity/`, a rule that was "no writer but the case manager's commands". The write is confined to one `verified` value of an existing, trusted table.
- A case has one lock file in `integrity/`, and the writers of its tables wait briefly for each other (a load and a replace, milliseconds).
- A refresh that meets a held lock is lost; the next read recomputes.

## Revisit When

A race between a refresh and another writer is seen to lose more than a read, or the table gains another field the MCP side must not write.

## References

- `docs/adr/0002-artifact-integrity-verification-timing.md`
- `docs/adr/0041-narrow-evidence-read-verification-to-the-file-read.md`
- `docs/adr/0084-run-ad-hoc-volatility-plugins-as-jobs-outside-the-case-lock.md`
- `docs/adr/0249-reuse-a-per-file-verification-for-24-hours-while-its-attributes-are-unchanged.md`
