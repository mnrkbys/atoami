# ADR-0048: Merge Enumeration Rows That Differ Only in Offset(V)

- Status: Superseded by ADR-0066
- Date: 2026-10-13
- Scope: `docs/design/10-normalized-schema.md`「process_list」, `docs/design/08-runner-contract.md`「ツール出力の逐次処理とメモリ（全Runner）」, `artifact_processor/runners/memory/process_list.py`

## Context

On the belka7 reference image, `process_list` reported one `W_STORE_DUPLICATE_RECORDS`. `windows.psscan.PsScan` returned 161 rows where PID 6224 (`taskhostw.exe`) appeared twice. Every field but `Offset(V)` was identical (`CreateTime`, `PPID`, `Threads`, `ExitTime`, ...). `Offset(V)` was 253476775645952 (0xe689292bd300, the same value `pslist` reports) and 174822349271808 (0x9f000006f300). The table's `UNIQUE(_host_id, _artifact_id, _source, source_plugin, pid, start_time)` has no address in it, so `INSERT OR REPLACE` dropped one row (310 rows tried, 309 kept).

`psscan --physical` gave `Offset(P)` 0x13ca6f300 for both. The kernel page tables map a 2 MB large page at 0xffff9f0000000000 to physical 0x13ca00000, inside the virtual range reserved for the PFN database but outside the real PFN entries, so one non-paged pool page is visible under two virtual addresses. `psscan` scans the virtual address space and finds the same structure twice. This is not a tool defect. Keeping both rows would count one physical object twice, and keeping one by accident (as the key did) loses the fact that it was seen under an alias.

## Decision

The schema and the UNIQUE key do not change. `VolatilityProcessListRunner` merges the rows of one enumeration plugin whose fields other than `Offset(V)` are all identical, for `pslist` and `psscan` alike.

- The representative keeps the scalar `details.Offset(V)`: the one that equals an `Offset(V)` of a `pslist` row if the group has one, else the first in Volatility's output order.
- The other virtual addresses go into a new `details.other_offsets` (integers, output order). Rows that were not merged do not carry the key.
- If any other field differs (for example a different `ExitTime`), the rows are not merged; the store's UNIQUE key still collapses them and `W_STORE_DUPLICATE_RECORDS` is reported, because such a disagreement should stay visible.
- The enrichment join rule is unchanged.

## Alternatives Considered

### A. Make `Offset(V)` a column and part of the UNIQUE key

Rejected. Both observations of the alias would stay as two rows, so one physical object is counted twice, and telling them apart as aliases needs a `--physical` run that is not otherwise made.

### B. Key rows by physical address

Rejected. `psscan` prints either virtual or physical offsets in one run, and the physical address is determined by the virtual one, so the key distinguishes nothing more. Running the plugin twice to get both costs a second scan of the image.

### C. Do nothing

Rejected. One row is lost silently by the key, the warning points at no defect, and the fact that the process was observed under two addresses is not recorded.

## Consequences

### Positive

- The same physical process is one row; `record_count` matches what the pslist/psscan comparison expects.
- Every observed virtual address is kept, so the alias remains evidence.
- `W_STORE_DUPLICATE_RECORDS` keeps meaning a real disagreement.

### Negative

- The Runner reads the enumeration rows once more and keeps a 16-byte digest and one offset per row (`psscan` is a few hundred rows on the reference image), a small addition to the lookups chapter 8 already lists for `process_list`.
- `other_offsets` is a new `details` key that consumers of `process_list` can see.

## Revisit When

Volatility reports the physical offset together with the virtual one in a single run. A row that is a true alias differs in some field other than `Offset(V)` often enough that the strict rule leaves duplicates.

## References

- `docs/design/10-normalized-schema.md`「process_list」
- ADR-0047 (streaming; the digest pass follows its exceptions rule)
