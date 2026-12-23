# ADR-0162: Rebuild a Pattern-B Store by Carrying the Other Sources' Rows Over

- Status: Accepted
- Date: 2026-11-13
- Scope: `docs/design/08-runner-contract.md` "スキーマ変更時のテーブル再作成", `docs/design/10-normalized-schema.md` pattern B, `docs/design/14-quality-and-ops.md` 14.2 and 14.47

## Context

Several runners of one capability can share a pattern-B store (parent table plus `records`): today `PECmdRunner` and `SccaPrefetchRunner` on `prefetch_execution`, and the configuration model allows them to be enabled together. Each run rewrites only its own `_source` rows (docs/design/08).

Before each merge `ChildTableRunner._drop_stale_tables` compares the stored DDL with the DDL the code emits and, when they differ, dropped the parent table and `records`, on the reasoning that every run re-parses its whole input and so restores what was lost. That holds only for the runner that is running. The scheduler fixes every skip decision before the first task starts, so another runner whose completion marker said `completed` is skipped, and its rows are gone from the store while its marker stays `completed` until a later run notices the count mismatch (finding F-0070 of the CA-003 audit). It was reproduced with the two runners above, the same columns, a changed UNIQUE index and only `PECmdRunner`'s `runner_version` raised. The scheduler's shape check does not catch it, because it compares columns, not the UNIQUE index.

The flat (pattern A) path already rebuilds `records` carrying rows over (`_rebuild_records_table`) for the same reason, namely that other runners' rows share the table.

Facts about the declared schema that bound the problem:

- Every declared UNIQUE index of a parent table contains `_source`, so rows of different sources never collide on a key; a collision is between rows of one source.
- `ChildTableSpec` generates no `NOT NULL`, `CHECK` or other constraint beyond the UNIQUE indexes and the foreign key.
- A completion marker records the row count of its own `_source`, and a skip is refused when the store holds another count (docs/design/07, ADR-0051). Rows that are lost are therefore found by the next run's decision.

## Decision

- **A pattern-B rebuild carries the other sources' rows over.** Inside the merge transaction: drop the indexes of the two tables, rename them to `*_rebuild_src`, create the current tables and indexes with `_ensure_tables()`, copy the parent rows (keeping `id`) and their `records`, then drop the old tables child side first.
- **Column mapping.** Columns present in both the old and the new table are copied. A column only in the old table is dropped. A column only in the new table is `NULL` in carried rows, not the declaration's `absent` value, since the value was not observed; the sources whose rows lack the column are re-run by the scheduler's existing shape check in the same run.
- **The running runner's own `_source` is not carried**, since the run rewrites it, and carrying it could only shadow another source's row.
- **A parent row that violates the new UNIQUE key is not carried, with its events**: rows are inserted in `id` order with `INSERT OR IGNORE`, so the first stays. It happens only when a key is narrowed, and only between rows of one source. Each source that lost rows gets one `W_STORE_ROWS_NOT_CARRIED` warning (source and count) on the task that rebuilt. The next differential run sees the count mismatch for that source and re-runs it.
- **Nothing is dropped before its replacement is populated, and markers are not touched.** The rebuild is part of the merge transaction, so a failure restores the original store and every marker still describes it.
- Pattern A's drop of a table lacking the common columns is unchanged: the scheduler's shape check rejects the skip of every runner of such a store, so the case the finding describes does not arise there.

## Alternatives Considered

- **(a) Convention: raise every runner's `runner_version` of the capability together when the shared DDL changes.** Needs a rule that nothing enforces, and a runner disabled on this platform or added later cannot be bumped in step; a forgotten bump loses rows silently again. Rejected by the user (2026-11-13).
- **(b) Scheduler-side invalidation: compare a store generation or DDL digest and re-run every source.** Guarantees correctness by re-running, but adds a new stored value and a scheduler path, and a source that is not scheduled this run (another platform, disabled) stays lost. Rejected by the user.
- **Drop first, then invalidate the markers of the lost sources.** The drop and the marker write are in two files with no common transaction. A failure between them leaves a `completed` marker over a store without its rows, which is the defect again. The finding warns against it.
- **Refuse the merge when a carried row would violate the new key.** Safe, but one runner would fail on every run until someone cleans the store by hand, to protect rows that the next differential run restores anyway. Not chosen; recorded for the case where such a drift turns out to happen in practice.
- **Re-point the events of a colliding row to the surviving one, as an upsert does.** Reproduces the merge of the normal write path, but needs event de-duplication in the rebuild for a case the declared keys (all containing `_source`) cannot produce between sources.

## Consequences

- A change of a pattern-B column or UNIQUE key no longer removes the rows of the sources that are skipped in the same run. Their markers stay true.
- Rows are lost only when a narrowed key merges two rows of one source; this is announced by a warning and healed by the next run.
- A rebuild copies every row of the other sources once; its cost is one pass over the store, and it happens only when the DDL changed.
- Carried rows have `NULL` in a newly added column until their source re-runs, which the same run does for columns the shape check names.

## Revisit When

- A `ChildTableSpec` can declare `NOT NULL` or `CHECK`, so carried rows may violate more than a UNIQUE key.
- A shared store is found to hold rows lost to a narrowed key in practice; the refusal above, or the scheduler-side check, then needs reconsidering.

## References

- `docs/reviews/CA-003.md` F-0070
- `docs/design/08-runner-contract.md` "スキーマ変更時のテーブル再作成"
- [ADR-0051](0051-reconcile-in-the-skip-decision-and-do-not-regenerate-meta-json.md)
- [ADR-0008](0008-declare-pattern-b-parent-columns-as-data.md)
