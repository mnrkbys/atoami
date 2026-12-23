# ADR-0184: Show the Allocation State of an `index.dat` Record in a Column, Keeping Records the Bitmap Frees

- Status: Accepted
- Date: 2026-11-18
- Scope: `docs/design/10-normalized-schema.md` 10.11「index.datの読み方」「index.datのエントリ」と既定射影・集約軸の表, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` BRW-077, `artifact_processor/runners/browser/msiecf.py`, `artifact_processor/runners/browser/catalog.yaml`

## Context

ADR-0160 reads the `index.dat` records the hash tables lead to. An entry counts as unused only when its record offset equals its hash value; every other entry that points into the file at a record signature yields a row.

libmsiecf's format document gives two more signals:

- an allocation bitmap at offset 592 of the file header, one bit per 128-byte block counted from 0x4000, least significant bit first;
- five flag bits in the low bits of an entry's hash value, the lowest meaning "entry is unused". The value `0x00000001` is an "invalid URL record" whose record offset "might still be valid".

CA-004 (F-0073) compared the 13 parent rows of a public plaso `index.dat` (version 5.2) with the bitmap: 4 records were allocated with a live entry, 3 allocated with an entry whose hash value was 1, and 6 not allocated with a hash value of 1. All 13 were stored without a warning, so a freed record looked like a live cache or history record. The user directed that these records stay rows (they are evidence of what the file held), that their state be shown in a new column read from the bitmap and the hash entry, and that the design state what is stored and what is diagnosed when the two disagree.

## Decision

1. Add a TEXT column `allocation_state` to `ie_index_dat`. It combines two facts:
   - the bitmap's: every block the record declares is marked allocated, or at least one is not;
   - the entry's: some hash entry that points to the record has the unused flag (bit 0 of the hash value) clear, or every such entry has it set.

   | bitmap | entry | `allocation_state` |
   | --- | --- | --- |
   | allocated | in use | `allocated` |
   | not allocated | unused | `deallocated` |
   | allocated | unused | `allocated_entry_unused` |
   | not allocated | in use | `deallocated_entry_in_use` |

   It is null when the bitmap does not reach the record's last block (the bitmap holds 126,336 blocks, or the file is shorter than the bitmap's end).
2. Every record the hash tables lead to stays a row, whatever its state. Several entries pointing to one record are one row, in use if any of them is.
3. A disagreement between the bitmap and the entry is the state value itself. It is not a warning: the three real records with a freed entry and an allocated block show that IE leaves such records, so a warning per record would be noise. `W_BROWSER_INDEX_DAT_INVALID` stays for structure that cannot be followed.
4. `allocation_state` is a summarizable field, so the states of a file can be counted.
5. `BrowserChildTableRunner.runner_version` goes up (ADR-0131).

## Alternatives Considered

- **Drop the records the bitmap frees.** Rejected by the user's direction: a freed record is evidence, and the plaso sample's freed records are indistinguishable from live ones only because nothing marked them.
- **Two columns, the bitmap's and the entry's.** Keeps the facts apart, but every reader would have to combine them, and the combination is what the question "was it live?" needs. The four values name the combination and still expose both facts.
- **A boolean `deallocated`.** Hides the disagreement cases, which the document does not explain and a reader may want to look at.
- **A warning on disagreement.** Rejected under decision 3.
- **Take the first entry that points to a record.** Order-dependent: an unused entry before a live one would hide a live record.

## Consequences

- A query can keep to `allocated` records for current cache and history, or look at the freed ones on purpose.
- The default projection is not changed, so existing queries return the freed records as before and can now tell them apart.
- A record whose declared blocks are only partly allocated reads as not allocated.
- Records outside every hash table are still not read (12章).

## Revisit When

- A real `index.dat` shows a different meaning for the `allocated_entry_unused` or `deallocated_entry_in_use` states.
- Records outside the hash tables are read, which the bitmap would then also describe.

## References

- [ADR-0160](0160-read-internet-explorer-webcache-and-index-dat-in-house.md)
- [ADR-0131](0131-rename-rules-version-to-runner-version.md)
- 10章 10.11「index.datの読み方」「index.datのエントリ」, 14章 BRW-077
- [libmsiecf: MSIE Cache File (index.dat) format](https://github.com/libyal/libmsiecf/blob/main/documentation/MSIE%20Cache%20File%20%28index.dat%29%20format.asciidoc)
- CA-004 F-0073
