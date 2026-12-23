# ADR-0008: Declare Pattern-B Parent Columns as Data

- Status: Accepted
- Date: 2026-08-26
- Scope: `docs/design/10-normalized-schema.md`「パターンB: マルチテーブル（Multi-table）」, `docs/design/08-runner-contract.md`「Capability追加時の読み取り側実装ポイント」

## Context

Chapter 10 gave the two normalized layouts opposite rules about where the physical schema is declared.

Pattern A declares its columns as data: `CAPABILITY_COLUMNS` in `runners/schema.py` maps each capability to `{column: sql_type}`, `CAPABILITY_UNIQUE_COLUMNS` maps it to its key, and `BaseRunner` generates the `CREATE TABLE`, the unique index, and the JSON serialization from those two tables. A pattern-A runner names a column once.

Pattern B declared its columns as DDL. The rule was stated in step 5 of「パターンB」: **物理スキーマの宣言は`_ensure_tables()`のDDL1箇所に限る**. It was chosen so that `_declared_schema_sql()` could apply the runner's own DDL to a scratch database and read it back through `sqlite_master`, making the drift check compare like with like without a second column list to keep in step. `ChildTableSpec` said as much:「親カラムの一覧は宣言しない。読み出し時に親テーブルの実カラムから導出し(...)」.

The rule held for the read path, and only for the read path. `parent_data_columns()` really does derive the export column order from `PRAGMA table_info`, so no second list exists there. But the write path never obeyed it. Each of the three pattern-B runners named every column again in `_upsert_record()`, as the keys of a `values` dict that also carried the column's coercion, and named its unique key a third time as a module constant beside the `UNIQUE(...)` or `CREATE UNIQUE INDEX` in the DDL:

| Declaration                          | `pf_files` | `lnk_files` | `jumplist_files`  |
| ------------------------------------ | ---------- | ----------- | ----------------- |
| `CREATE TABLE` in `_ensure_tables()` | 12 columns | 17 columns  | 25 columns        |
| `values` dict in `_upsert_record()`  | 12 columns | 17 columns  | 25 columns        |
| unique key as a module constant      | 1 tuple    | 1 tuple     | 2 tuples          |
| unique key inside the DDL            | 1 inline   | 1 inline    | 2 partial indexes |

So "one declaration" was never true: adding a column to a pattern-B parent meant three coordinated edits, and the two halves of the unique key sat in different statements with nothing to make them agree.

The asymmetry matters because of what the drift check can and cannot see. It catches a `CREATE TABLE` that no longer matches the code, because it compares the DDL against itself. It cannot catch a `values` dict that forgot the column the DDL just gained: the insert simply stops writing it, and no test that reads back what it wrote will notice, because the read path derives its columns from the live table rather than from a declaration. Nor can it catch a module constant that disagrees with the index it mirrors — `_upsert_parent_row()` would look a row up by one key while SQLite enforced another, and rows the index separates would be updated in place instead of inserted.

The question is therefore whether the drift check's convenience is worth the write path paying for it three times over.

## Decision

**A pattern-B runner declares its parent table once, as data, on `ChildTableSpec`.** `parent_columns` maps each column to a `ParentColumn` carrying its SQL type and its storage policy; `unique_indexes` declares each unique index, including the partial ones. `ChildTableRunner` generates the `CREATE TABLE`, the indexes, the `values` dict and its coercion, and the JSON decode map from that one declaration. `_ensure_tables()` and `_upsert_record()` become base-class implementations that no runner overrides.

The drift check is kept exactly as it was, and keeps working for the same reason: `_declared_schema_sql()` still applies `_ensure_tables()` to a scratch database and reads `sqlite_master` back. What changed is only who wrote the DDL that gets applied. Comparing generated DDL against stored DDL is the same comparison as before, so no second column list appears anywhere — the property step 5 was protecting survives, and the write path now gets it too.

**Storage policy is declared per column, not inferred from the SQL type.** The coercions the three runners performed do not follow from `TEXT` and `INTEGER`: `pf_files.size` is an integer that becomes `0` when absent while `jumplist_files.mru` is one that stays `NULL`, and `jumplist_files.entry_number` is text that stays `NULL` while `jumplist_files.app_id` becomes `""`. The distinction is load-bearing, because `_key_has_null()` treats a `NULL` inside a unique key as making the row distinct — SQLite's own rule — so a key column that stores `""` and one that stores `NULL` deduplicate differently. Five named constants (`TEXT`, `NULLABLE_TEXT`, `INTEGER`, `NULLABLE_INTEGER`, and `JSON_OBJECT` / `JSON_ARRAY`) cover every column across the three tables.

**The unique key is declared once and used for both purposes.** A `UniqueIndex` carries the index name, its columns, and for a partial index the column and value of its `WHERE`. The lookup key `_upsert_parent_row()` matches on is derived from it — the index columns plus the condition column, which is the rule chapter 10 already stated in prose (「条件カラム自体も含めて一致させる」) and each runner previously satisfied by hand. `jumplist_files` selects its index by the record's `entry_type`, which is what its two partial indexes already discriminate on, so the selection is derived rather than written.

**Where the events live is declared too, rather than standardized.** Writing the child rows was the last thing `_upsert_record()` was needed for, and the three runners each reached for a different record key: `timestamps` and `_timestamps` hold `(action, timestamp)` pairs, while `execution_timestamps` holds bare timestamps that are all `EXECUTE`. `EventSource(key=..., action=...)` on the spec describes both shapes, so the base class can read the events without the runners agreeing on a key.

Renaming all three to one key would have been tidier to read, and was tried first. It was reverted because the record shape is a contract the tests pin directly — several construct records by hand and pass them to `_merge_records()` — and rewriting those tests to match a rename is precisely what `python-implementation.instructions.md` forbids. Declaring the key costs one line per runner and leaves every existing record shape untouched, which also keeps this change purely structural.

## Alternatives Considered

### A. Keep the DDL as the declaration and generate the coercion from it

Rejected. Reading `PRAGMA table_info` back off a scratch database would give the column names and SQL types, which is enough to build the `values` dict's keys but not its values: the per-column null policy is not recoverable from `TEXT`, and guessing it wrong changes deduplication. It would also leave the unique key duplicated, since the key is the half of the problem the DDL and the module constant were disagreeing about. The result would be a derivation harder to read than the thing it replaces, and still not single-source.

### B. Declare the columns as data but keep `_upsert_record()` per runner

Rejected, and this was the smaller change on the table. It removes the DDL/constant duplication and would have been roughly a third of the work. It leaves the `values` dict naming all 54 columns across the three runners a second time, which is the copy the drift check cannot see and therefore the one most worth removing.

### C. Give pattern B the pattern-A lookup tables (`CAPABILITY_COLUMNS` etc.)

Rejected. It would make the two patterns look uniform in `schema.py`, but chapter 8 is explicit that pattern B stays out of those three lookups and that `BaseRunner` gains no branch for it. Those tables are keyed by capability and describe a flat `records` table; a parent table is a different shape with a different owner, and the runner-owned `ChildTableSpec` is what keeps the physical knowledge on the runner side. Declaring the columns on the spec preserves that boundary — the data moves onto the existing per-runner object rather than into a global keyed by capability.

## Consequences

### Positive

- A column is declared once. Adding one to `jumplist_files` is a single line, where it was three coordinated edits across two files.
- The unique key cannot disagree with the index enforcing it, because both are generated from the same declaration. This class of bug was previously undetectable by any test that only reads back what it wrote.
- `_ensure_tables()` and `_upsert_record()` disappear from all three runners; `lecmd`, `jlecmd` and `pecmd` now contain only tool invocation and record building.
- The two patterns state their schemas the same way, so「パターンAかBか」stops changing how a column is declared and only changes where it is declared.
- The null policy of every column is visible in one table instead of being spelled as an idiom (`str(x or "")` versus `_optional_str(x)`) at each use.

### Negative

- The `CREATE TABLE` text is generated, so it can no longer be read out of the runner or grepped for. Reading it means reading the column table or dumping `_declared_schema_sql()`.
- The generated DDL differs textually from the hand-written DDL it replaces — notably `lnk_files` and `pf_files` move their inline `UNIQUE(...)` to a named index, for uniformity with the partial ones. The drift check therefore fires once per existing case and recreates the parent table on the next run. Nothing is lost: every run re-parses the whole tool output and rewrites its `_source` rows (chapter 8). The resulting tables were verified to carry identical column names, order and types, and identical effective unique keys including each partial index's `WHERE`.
- A JSON column with no value stores its empty document (`{}`) where the previous coercion stored the empty string. Both decode to the same `{}` on read, so `normalized.json` and every MCP query are unaffected; only the raw cell differs. Measured across the three builders on representative tool output, this was the sole stored-value difference, and no difference survived the read-path decode.
- A storage policy no existing column needs has to be added to the constant set before it can be used, rather than being written inline at the one call site that wants it.
- The spec now carries data the read path does not consult — `parent_data_columns()` still derives the export order from the live table — so the declaration and the table could in principle drift. The drift check closes this: a spec change alters the generated DDL, which no longer matches what is stored, which recreates the table.

## Revisit When

A pattern-B capability needs a column whose stored form depends on another column's value, or on anything other than the incoming value itself. The constant set describes one value at a time, and a conditional policy would have to be expressed as a callable — at which point a per-runner `_upsert_record()` may again be the clearer place to put it.

## References

- `docs/design/10-normalized-schema.md`「パターンB: マルチテーブル（Multi-table）」「pf_files table」「lnk_files table」「jumplist_files table」
- `docs/design/08-runner-contract.md`「Capability追加時の読み取り側実装ポイント」「Runner構成変更時のクリーンアップ規約」
- `artifact_processor/runners/schema.py`
- `artifact_processor/runners/base.py`
