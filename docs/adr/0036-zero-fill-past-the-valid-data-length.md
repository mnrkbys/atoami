# ADR-0036: Zero-Fill Past the Valid Data Length

- Status: Accepted
- Date: 2026-09-28
- Scope: `docs/design/15-disk-image-extraction.md`「NTFSの有効データ長（ValidDataLength）」, `extract/image_source.py`

## Context

An NTFS non-resident `$DATA` attribute records two lengths: the file size, and the valid data length (VDL), which is how far the file has actually been written. Files that reserve their size first and fill it later, such as event logs and registry hives, keep a VDL shorter than the size. The clusters between the VDL and the end of the file still hold whatever they held when they were last used. Windows reads that range as zeros, and so does TSK's `icat`.

dissect.ntfs 3.16 defines `ValidDataLength` in its structures but never reads it. Its stream runs to the file size, so the extract stage copied the leftover clusters into `extracted/` as part of the file. The upstream issue ([fox-it/dissect.ntfs#59](https://github.com/fox-it/dissect.ntfs/issues/59)) is still open and has no fix. The development version (3.17.dev2) and `main` behave the same way.

The problem showed up in a real case. `Microsoft-Windows-TerminalServices-LocalSessionManager%4Operational.evtx` has a size of 1,052,672 bytes and a VDL of 135,168, which covers the header and two chunks. Chunks 2 to 15 of the extracted copy matched chunks 2 to 15 of `System.evtx` byte for byte. Hayabusa read them as that log's records and reported `W_STORE_DUPLICATE_RECORDS` with a count of 68. On the same volume, 33 of 352 non-resident event logs, the `SYSTEM` hive and `SYSTEM.LOG1` all had a VDL shorter than their size.

## Decision

**`ImageSource.open_file()` returns the bytes from the VDL to the file size as zeros**, for every non-resident NTFS `$DATA` stream, unnamed or named. Bytes before the VDL are returned as they are on disk. The extracted file then matches what Windows would read.

- The VDL comes from the attribute with `LowestVcn=0`, which is where the file size is read from too. It is read from the MFT record the stream was opened from, so the MFT is not read a second time.
- A resident `$DATA` has no VDL and is returned unchanged.
- Compressed and sparse streams follow the same rule. The VDL is an offset into the decompressed data. Sparse holes already read as zeros.
- Other filesystems are not affected.
- The file size, and so the length check in chapter 15.5, is unchanged. The recorded `sha256` is taken from the zero-filled content, which is what is written to `extracted/`.

## Alternatives Considered

### A. Copy the stream as dissect returns it

Rejected. The leftover bytes are not part of the file. A parser that scans for record signatures, as evtx parsers do, reads them as live records. The records then belong to another file, sometimes carry that file's channel, and turn up as duplicates or as events the host never logged in this file. No runner can tell them apart, because nothing in the extracted file marks where the valid data ends.

### B. Zero-fill, and keep the original bytes past the VDL in a separate file

Rejected. The leftover clusters are unallocated-space data that happens to sit inside a file's allocation. Recovering deleted records from them is carving, and the extract stage does not carve anything else. A second file per stream would need its own naming, manifest entries, hashing and lifecycle, and nothing in the pipeline reads it. The disk image stays registered and hashed, so the bytes can still be carved from the image.

### C. Fix it in dissect.ntfs

Not taken now. There is no upstream fix to depend on, and the issue has no pull request. Working around it at the one module that depends on dissect keeps the change small and easy to remove.

## Consequences

- Extracted event logs and hives no longer carry records from other files. For the case above, the extracted `LocalSessionManager` log is 135,168 bytes of data followed by zeros.
- Wherever the VDL is shorter than the size, a file extracted before this change has a different `sha256` from the one extracted now. Re-extracting such a case with the same image and profiles stops with `E_EXTRACT_HASH_MISMATCH` (chapter 15.9). To extract the correct content, start a new case, or delete the affected derived artifacts first.
- Anything that wants the leftover bytes has to carve them from the disk image.

## Revisit When

- dissect.ntfs applies the VDL itself (fox-it/dissect.ntfs#59). Then remove the zero-fill here and rely on upstream.
- A capability needs the data past the VDL, for example to recover overwritten event log chunks.

## References

- [fox-it/dissect.ntfs#59](https://github.com/fox-it/dissect.ntfs/issues/59)
- `docs/design/15-disk-image-extraction.md`「NTFSの有効データ長（ValidDataLength）」
