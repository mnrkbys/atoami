# ADR-0249: Reuse a Per-File Verification for 24 Hours While Its Attributes Are Unchanged

- Status: Accepted (the statement that MCP reads and ad-hoc jobs do not write the table is superseded by ADR-0253)
- Date: 2026-12-11
- Scope: `docs/design/03-data-model.md`「検証結果の再利用」, `artifact_processor/core/file_stamp.py`, `artifact_processor/core/integrity.py`, `artifact_processor/core/case.py`

## Context

ADR-0002 recomputes the sha256 of an artifact immediately before an operation consumes it. For a large file that is most of the operation: on the 24.4 GB VMDK of IR05 one extraction took 96.2 s, of which 95.2 s was the whole-image SHA-256; the 5 GiB memory image takes 11 s to hash, and every ad-hoc memory job, `run` and image read hashes it again. In a 66-minute chat session on that case the hashing came to about a third of the wall time.

ADR-0002 rejected trusting "size and modification time as a cache" (alternative C): preserving timestamps while changing content is easy, and directory timestamps do not reliably capture descendant changes. It also named what would change the answer: "a verified hash cache keyed by an immutable storage generation, not by timestamps alone". ADR-0041 already keeps a per-file table beside the case, trusted only when its entries fold back to the recorded hash.

The user decided (2026-12-11) to accept a bounded weakening: the threat model excludes deliberate tampering that also preserves `ctime`, a full verification bounds it, and the reuse lasts at most 24 hours.

## Decision

**A whole-file hash of one file may be replaced by the value recorded in the ADR-0041 table when all of the following hold; no byte is read.**

1. The table is trusted: its entries fold back to the hash `case.yaml` records. For a directory the verification walk still lists every entry, so an added, removed or replaced file is a mismatch as before.
2. The entry has a `verified` record (`at`, and the size, mtime, ctime, inode and device the file had) and the file's attributes are **all** equal to it. `ctime` is what carries the weight: it moves when the content changes even if the modification time is put back, and an ordinary user cannot set it.
3. The verification is less than 24 hours old and not in the future, judged at each reuse decision (not once when the verification begins). Reuse does not extend it.
4. The file is at least 1 GiB. Below that, hashing is cheap and the weakening buys nothing.
5. The file is on storage whose `ctime` and inode can be believed: local Linux file systems (ext2/3/4, xfs, btrfs, f2fs, zfs, tmpfs, ntfs3) and WSL's drvfs. Network shares, FUSE and anything unidentified are excluded. The visible mount decides, not `st_dev`: the mount tree is walked from the root one path component at a time using the mount ID and parent ID of `mountinfo`, as the kernel finds the mount (a mount laid over another at the same point has it as its parent, a mount laid over a directory above hides what is below); the order of the rows is not used, since it is not the order the mounts were made in. A table with no single root, or two candidates with the same parent and point, is not reused from. **Windows is not eligible**: CPython 3.12 and 3.13 report the creation time as `st_ctime_ns`, which does not move when content is rewritten and the modification time restored; reading the NTFS/ReFS change time through the Windows file API is not done.
6. Neither the file nor any directory on the way is a link or a junction.

The rule is per file and never uses a directory's attributes, so it applies the same way to a large file inside a directory artifact (a memory image), to each file of a disk image (ADR-0248) and to a single-file artifact.

A `verified` record is written only for a large file whose whole hash was read, matched the recorded one, and had the same attributes before and after the read. `device` is compared like every other attribute on all eligible storage; there is no drvfs special case. A changed `device` costs one re-read (it fails safe).

A verification that fails with `E_INPUT_HASH_MISMATCH` removes every `verified` record of that artifact's table and keeps the entries, which still name the changed file in the next verification. A preview writes nothing, a failure included. An image's table is used only if it names the registered image's own key. MCP reads and ad-hoc jobs (the verification of the files they read: `verify_files`, and the `search_strings` verifier) apply the same rule, so a 5 GiB memory image is not hashed again for every Volatility or MemProcFS job, but they do not write the table (ADR-0041): after 24 hours they hash again until a `run`, `reanalyze`, `extract` or `verify-artifact` writes new records. Calling `verify-artifact` at the start of a long investigation therefore saves the hashing of the 24 hours after it.

**Provenance and forced verification.** Every surface that reports a verification says how it was made: `integrity_status` is `verified_now` (every file was read in this operation) or `reused` (a large file was taken from a verification of at most 24 hours ago), and `integrity_verified_at` is the time of the oldest whole-file hash the answer rests on. An extraction's finish record carries both (and `get_operation_status` returns them), and so does the preview of one. `artifact-processor verify-artifact` reads every file of every artifact in scope without reuse, refreshes the records, and reports `verified_now` with the time per artifact (a failing artifact does not stop the others); it is what the skill calls before the final report, and it takes the case lock. An asynchronous MCP form of it is a separate decision.

This partly replaces ADR-0002's alternative C: attributes are trusted, with `ctime`, inode and device added, a table that must fold to the recorded hash, a 24-hour limit, a size threshold, eligible storage only, and a full verification to bound it. ADR-0002 keeps `Accepted` and its text, as ADR-0041 did.

## Alternatives Considered

### A. Size and modification time (ADR-0002 C)

Still rejected: a rewrite that restores the modification time is not seen.

### B. Partial hashes (head, tail, sampled blocks)

Rejected. A block table cannot be folded back into the recorded SHA-256, so it could not be checked against `case.yaml` the way ADR-0041's table is, and a change confined to an unsampled block is not seen.

### C. Replace the recorded hash by a Merkle root

Rejected here. It would make block tables verifiable but changes the recorded value of every case.

### D. Decide by the directory's attributes, or by artifact type

Rejected. A directory's times do not follow its descendants; a per-file rule is simpler than a list of types and covers a memory image inside a directory.

### E. Keep the record outside the case

Rejected. Whoever can write the case directory can already rewrite `case.yaml`'s `sha256`; the record adds no new trust assumption.

## Consequences

### Positive

- On the 5 GiB memory image a second verification took 0.00 s instead of 10.85 s. On a 24.4 GB image the 95 s of hashing is paid once in 24 hours.
- One rule for images, memory images and single files; nothing to list by type.

### Negative

- For up to 24 hours a change that leaves size, mtime, ctime, inode and device alone is not seen: bit rot without a write, and tampering that also sets the clock back, writes the block device, or restores a snapshot. A full verification (`verify-artifact`, before the final report) is the bound.
- A threshold constant (1 GiB) and a list of storage kinds are new things to maintain.
- Whether drvfs's `device` survives a WSL restart is not known; if not, one re-read after each restart.

## Revisit When

The storage offers an immutable object identity; a miss is reported; drvfs's `device` changes across restarts; the threshold or the 24 hours prove wrong.

CPython changes `os.stat().st_ctime` on Windows to the last metadata change time. It has been deprecated there since 3.12 and still returns the creation time in 3.12, 3.13 and 3.14.0: `Python/fileutils.c` reads `ChangeTime` into the C structure, but `Modules/posixmodule.c` (`win32_xstat`, and the `DirEntry` copy in `scandir`) then copies `st_birthtime` over `st_ctime` ("ctime is only deprecated from 3.12, so we copy birthtime across"), and `Doc/library/os.rst` says the field will change "in the future". Windows may then be added to the eligible storage, only behind a check that the running Python has the new semantics (a version gate or an explicit check of the value), never by default.

## References

- CPython `Doc/library/os.rst`, `Doc/whatsnew/3.12.rst` (gh-99726), `Python/fileutils.c` and `Modules/posixmodule.c` at v3.12.8, v3.13.1 and v3.14.0 (summarised in the investigation `windows-st-ctime.md`)
- [ADR-0002: Artifact Integrity Verification Timing](0002-artifact-integrity-verification-timing.md)
- [ADR-0041: Narrow Evidence-Read Verification to the File Read](0041-narrow-evidence-read-verification-to-the-file-read.md)
- [ADR-0248: Cover Every File an Image Reader Opens in the Registered Hash](0248-cover-every-file-an-image-reader-opens-in-the-registered-hash.md)
- `docs/design/03-data-model.md`「検証結果の再利用」
