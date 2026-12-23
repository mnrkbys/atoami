# ADR-0031: Place the Prefetch Run Count by the File's Layout, as libscca Does

- Status: Accepted
- Date: 2026-09-25
- Scope: `docs/design/10-normalized-schema.md`「DissectPrefetchRunner」「読めたところまで残す」, `artifact_processor/runners/prefetch/_scca_reader.py`

## Context

DissectPrefetchRunner reads `.pf` files itself and fills the same `prefetch_execution` columns as PECmdRunner (chapter 10). Its two references for the format, PECmd's reader (EricZimmerman/Prefetch) and libscca's format notes, agree on every field it reads except one: where format versions 30 and 31 keep the run count in the file information block.

- PECmd reads the count at offset 124, unless the four bytes at 120 are non-zero, in which case it reads 116. The comment in its source says later Windows 10 builds moved the counter 8 bytes back. The test looks at a value, not at the structure.
- libscca describes two layouts of the version 30 block and tells them apart by where the file metrics array starts, right after the block. At `0x130` the block is 220 bytes with the count at 124 (variant 1); at `0x128` it is 212 bytes with the count at 116 (variant 2). Version 31 has the variant 2 layout, so its count is always at 116. libscca does not open a version 30 file whose metrics array starts anywhere else.

The two rules disagree whenever the word at 120 does not follow the layout. In variant 2 and version 31 that word is an unknown field (libscca's notes have seen 1). If it is zero, PECmd reads 124, another unknown field (seen: 3). In variant 1 the bytes from 108 to 124 are "mostly empty values", possibly remnants. If the word at 120 is not zero, PECmd reads 116.

On the 512 Windows 11 Prefetch files checked, all version 31 with the metrics array at `0x128` and a non-zero word at 120, both rules give the same count for every file. The disagreement was reproduced only with synthetic files built to each case, read by pyscca (libscca) and by PECmd's rule. The user decided on 2026-09-25 which rule the runner follows.

## Decision

**The run count is placed by the file's structure, as libscca places it.** Versions 17, 23 and 26 read it at 60, 68 and 124. Version 30 reads it at 124 when the file metrics array starts at `0x130` and at 116 when it starts at `0x128`. Version 31 reads it at 116.

**A version 30 file whose metrics array starts at neither offset produces no row.** Its layout, and with it the run count's place, is unknown, and the run count is part of the row minimum (chapter 10「読めたところまで残す」). The file is counted as unreadable in `W_PREFETCH_PARSE_FAILED`, with the offset in the raw output.

Where this makes DissectPrefetchRunner's `run_count` differ from PECmdRunner's for the same file is recorded among the known differences in chapter 10「DissectPrefetchRunner」.

## Alternatives Considered

### A. Follow PECmd's rule

Rejected. DissectPrefetchRunner's `run_count` would then equal PECmdRunner's for every file, so moving a case between Windows and Linux would never change the column. But the agreement would hold even where the rule is wrong: on a file where the word at 120 misleads the test, both runners would store a value that is not the run count, and nothing would show it. The layout rule takes the count from where the structure puts it and gives a file whose structure is unknown no count at all, rather than a guess.

### B. Fall back to PECmd's rule when a version 30 layout is not recognised

Rejected. The row would survive, but its run count would come from the one rule this decision sets aside, and only for the files least like any known layout. A value from an unknown layout is not better founded than no value, and chapter 10 already treats a file without a readable run count as below the row minimum.

## Consequences

### Positive

- The column means the same thing for every version: the field at the position the file's own layout gives it.
- The runner agrees with an independent implementation of the format, libscca, which can be used to check its reading.
- A version 30 file of an unknown layout is reported as unreadable, with the offset, instead of yielding a count of unknown origin.

### Negative

- For the same file, DissectPrefetchRunner and PECmdRunner can store different run counts. The difference is documented, but a case analysed on both platforms can show two counts for one execution history.
- A version 30 file with a metrics array at an unexpected offset contributes no row, although its run times could be read. PECmd would show that file.
- The two layouts are what libscca's notes have observed. A Windows build that changes the block again is refused until the reader learns it.

## Revisit When

A Windows build writes version 30 or 31 files with a metrics array at another offset, or a new format version appears. Or a real file turns up where the two rules disagree and PECmd's count proves to be the right one.

## References

- libscca, "Windows Prefetch File (PF) format", sections "File information - version 30", "File information - version 30 - variant 1", "File information - version 30 - variant 2" and "File information - version 31"
- PECmd's reader, `Version30or31.cs` in EricZimmerman/Prefetch
- `docs/design/10-normalized-schema.md`「DissectPrefetchRunner」「読めたところまで残す」
- [ADR-0030](0030-decode-mam-prefetch-with-an-in-house-ms-xca-decoder.md)
