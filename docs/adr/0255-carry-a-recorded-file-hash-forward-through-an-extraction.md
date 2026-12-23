# ADR-0255: Carry a Recorded File Hash Forward Through an Extraction, and Hash Each Staged File Once

- Status: Accepted
- Date: 2026-12-14
- Scope: `docs/design/09-result-store.md`, `docs/design/15-disk-image-extraction.md`「抽出元の検証」「性能」, `artifact_processor/extract/tree_hashes.py`, `artifact_processor/core/file_stamp.py`, `artifact_processor/cli/extract_command.py`, `artifact_processor/extract/reconcile.py`

## Context

ADR-0249 made the verification of the source image reusable, and a reused verification still left one-file extractions of IR05 taking 35 to 81 seconds. Profiling a copy of the case (8.4 GB already extracted, 1-file add, image verification reused) put the time in publishing, not in the image: copying the previously published trees into staging (77.8 s, removed by hard-linking them, see `docs/design/15`「性能」) and hashing the staged trees (`_write_manifest` 36.8 s, `record_file_state` 26.3 s, plus the merge's refresh). Each staged byte was read up to three times, by three consumers of the same walk: the tree hash in the manifest, the refreshed tree hash after the merge, and the file hashes of the file state and the integrity table. In IR05 two files of at least 1 GiB (the page file and one strings file) hold 79.8% of the extracted bytes, two files of 256 MiB to 1 GiB another 12.2%, and the 5,109 files under 1 MiB 1.7%.

The user decided (2026-12-14) that a file carried forward by an extraction may keep its recorded hash on the guard of ADR-0249 (the same stamp fields, the same 24 hours, the same storage), and that our own operations moving a file's `ctime` are absorbed as set out below.

## Decision

1. **Every staged tree is walked and hashed once per run.** `TreeHashes` answers the manifest's tree hash, the refresh after the merge, the file state and the integrity table's entries from one walk. This holds with or without reuse.
2. **A carried-forward file may take its hash from the previous integrity table.** The table must be one `load_trusted_table` finds to fold to the recorded hash (ADR-0041). The entry must carry a `verified` record that stands for the published file as it is, judged by `stands_for_a_hash`: at least `REUSE_MIN_BYTES`, no link on the way, eligible storage (`storage_of`: Linux local file systems and drvfs; Windows not), the stamp (size, mtime, ctime, inode, device) exactly the recorded one, and a verification less than 24 hours old. Nothing is read from the file. The age is not extended: the record keeps the time of the last whole-file hash.
3. **The floor stays ADR-0249's 1 GiB.** On IR05 it covers 79.8% of the bytes in two files and needs no new constant. The many small files stay hashed; reading them is cheap (1.7% of the bytes). Lowering the floor to 256 MiB would add 12.2% for two more files; that can be decided on the remaining hash time after this change.
4. **Our own operations move `ctime`, and that is absorbed on stated terms.** Linking a file into staging changes its link count, and removing the name it had in the rotated-out tree does so again; either moves `ctime`. An exact stamp could therefore never match after one carry. The check before carrying is the strict one of ADR-0249, on the published file. After the link, and again after the publication and the removal of the old tree, the new stamp is taken (`carried_stamp`) only when the size, modification time, inode, device and storage are the recorded ones; `ctime` is the one field not compared. The time of the whole-file hash is kept. A file whose stamp does not hold is read in the next run and carries no record.
5. **A file extracted in this run is always read.** Its name was replaced by a new file, so no recorded stamp matches it (and the copy of the carried-forward set refuses a recorded name that is not a direct single-link file of the published tree). A file that was copied instead of linked (another device, a file system without links, a symlink) has a new inode and is read too.
6. **Case-wide `verify-artifact` / `start_verification` never reuse and refresh the records**, as ADR-0249 says. They remain what bounds this weakening.
7. **The end record says what was taken.** `artifact_extract` `details.reused_hashes` holds `files`, `bytes` and `oldest_verified_at` when any file was taken from a record, and is absent otherwise.

## Alternatives Considered

### A. Hash every staged file once and reuse nothing

Taken as the first part (Decision 1). It removed a third to a half of the hashing on its own, but a run still read every carried byte once.

### B. Compare `ctime` too, strictly, after the carry

Rejected: the carry itself moves it, so the record would never stand and nothing would be saved.

### C. Publish by moving only the new files into the published tree

Deferred. Existing files would not be touched at all (no copy, link, hash or `ctime` change), but the publication is all-or-nothing by swapping whole trees today, and moving files in needs its own recovery story (`docs/design/15`「キャンセル時の公開境界」).

### D. Lower the floor for derived trees

Not now (Decision 3).

## Consequences

### Positive

- On the IR05 copy, a 1-file add with a reused image verification took 145 s at the start of this work (cold) and 44.6 s after the shared hashing and linking (the first run, which records the stamps), then 16.9 s cold and 15.6 s warm once the page file and the strings file are taken from their records. What is left is the hash of the files under the floor (the `write_manifest` stage, 10 to 12 s).

### Negative

- For up to 24 hours, a change to a carried-forward file of at least 1 GiB that leaves its size, modification time and inode alone is not seen by an extraction: the weakening of ADR-0249 applied to a second place. A change made while the extraction runs (minutes, under the case lock) that restores the modification time and keeps the size is taken with our own `ctime` change, which ADR-0249's guard would have caught by `ctime`; the window is the run's, not 24 hours.
- A copy-based carry (another device, a symlink) gives no reuse; the first run after files are extracted records the stamps and reuse starts with the second.

## Revisit When

The remaining hashing of files under the floor matters; the publication is changed to move files in (Alternative C), which makes the absorption unnecessary; or a case shows a carried file whose record was taken while it had changed.

## References

- [ADR-0041](0041-narrow-evidence-read-verification-to-the-file-read.md), [ADR-0249](0249-reuse-a-per-file-verification-for-24-hours-while-its-attributes-are-unchanged.md)
