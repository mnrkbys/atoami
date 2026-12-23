# ADR-0010: Additive Schema Reconciliation for operations_log.sqlite

- Status: Accepted
- Date: 2026-08-26
- Scope: `docs/design/09-result-store.md`「ケース単位ログ」「`operation_entries`テーブル」「ログ保全規約」

## Context

`operations_log.sqlite` is created by `_ensure_schema()` through `CREATE TABLE IF NOT EXISTS` on every append. Against a table created before a column was added, that statement does nothing, so the table keeps its old shape and every subsequent `INSERT` names a column the table does not have. The append fails, the best-effort rule converts it into `W_OPERATION_LOG_WRITE_FAILED` (9章「best-effort規約」), and the operation continues.

Re-analyzing `IR-SAMPLE-20260518` produced exactly that, five times in one run:

```text
W_OPERATION_LOG_WRITE_FAILED: table operation_entries has no column named actor_origin
```

Its log holds 282 entries under a schema that predates three columns and names two others differently:

| Canonical                    | `IR-SAMPLE-20260518`        |
| ---------------------------- | --------------------------- |
| `id INTEGER PRIMARY KEY`     | `entry_id TEXT PRIMARY KEY` |
| `actor_origin TEXT NOT NULL` | absent                      |
| `actor_client TEXT`          | absent                      |
| `details TEXT`               | `details_json TEXT`         |

The consequence is not a degraded log but an absent one: every event for that case now fails to record, and the case has been silently accumulating no audit trail since `actor_origin` was introduced. 9章 requires the opposite — 「ケースディレクトリが存在してログDBが存在しない状態は正常系として扱わない」 — and 4.1節 makes `operations_log.sqlite` a completion condition of `create-case` precisely because 「ケース作成者と作成時刻はケース内の他のどの記録からも復元できない」.

`normalized.sqlite` already solves schema drift, and chapter 8 documents both variants: pattern A rebuilds `records` in canonical order carrying existing rows over, pattern B drops the parent table and `records` and recreates them. Neither can be borrowed here. Both are licensed by a property the audit log does not have — 「各実行はツール出力全体を再パースして自身の`_source`行を書き直すため(...)再作成で失われた行は当該Runnerの再実行で復元される」. An operations log is derived from nothing; a row destroyed is evidence destroyed. 9章「ログ保全規約」 states the constraint directly: 「append-only運用を原則とし、既存行の更新・削除を禁止する」.

The question is therefore what a drift-following mechanism may do when it is forbidden the two moves the existing ones rely on.

## Decision

**Reconciliation is additive only.** Before appending, the live column set of `operation_entries` is compared against the canonical declaration, and each missing column is added with `ALTER TABLE ... ADD COLUMN`. Missing indexes are created the same way. Nothing is dropped, nothing is rewritten, no existing row is touched, and columns present in the table but absent from the declaration are left exactly where they are.

This is enough because the drift the mechanism must survive going forward is additive by construction: `operation_entries` gains columns as new audit fields are defined, and 9章 forbids removing rows, not columns. The measured case confirms the shape — of the four differences above, the two that block writes (`actor_origin`, `actor_client`) are pure additions, and adding them plus `details` was verified to restore appends against a copy of the real 282-row log.

**Added columns are nullable and take no default.** SQLite cannot add a `NOT NULL` column without one, so the canonical `actor_origin TEXT NOT NULL` is added as plain `TEXT`; the constraint continues to be enforced where it is actually checked, in `_validate_event()`, which rejects an unknown or empty `actor_origin` before any SQL runs. Choosing a default would be worse than losing the constraint: writing `'cli'` into `actor_origin` for 282 entries recorded before the column existed would state, in an audit log, that those operations are known to have come from the CLI. They are not known to have come from anywhere. NULL is the truthful value and reads as "predates this column".

**The column list becomes data, and the DDL is generated from it.** The reconciler needs the canonical columns as a set to diff against, and a second list beside the `CREATE TABLE` string would be one more thing to keep in step — the failure ADR-0008 removed from the pattern-B runners. One declaration produces both the `CREATE TABLE` and the diff.

**Non-additive drift is left alone rather than repaired.** `entry_id` and `details_json` keep their rows, and new rows populate `id` and `details` instead. This leaves that one legacy log split across two column pairs, which is untidy but honest, and it is the only outcome that neither destroys the old rows nor invents values for them. Building a general renaming migration was rejected below.

## Alternatives Considered

### A. Reuse the pattern-A rebuild, mapping the renamed columns

Rejected. It is the only option that fully repairs `IR-SAMPLE-20260518`: recreate `operation_entries` in canonical shape and `INSERT ... SELECT entry_id, ..., details_json` into it, and all 282 rows land in the right columns with nothing lost. It was not taken because it makes a table rewrite a routine capability of the audit log. 9章 forbids updating and deleting existing rows, and while a faithful rebuild arguably preserves every value, the mechanism that performs it cannot tell a faithful mapping from a lossy one — the rename table is written by hand, and a wrong entry silently relocates or drops a column of audit history with no way to detect it afterwards. `normalized.sqlite` can afford that risk because `raw/` is the real evidence and the store is a derived cache; the operations log is the evidence.

### B. Archive the drifted log and start a fresh one

Rejected as the general mechanism, and left open as a one-off operator action. Moving the old file into `_audit_archive/` and creating a clean DB keeps every old row readable and every new row correctly shaped, with no migration code at all. As an automatic behaviour it is unacceptable: a schema change would silently split a case's audit trail across two files, and 4.7節 gives `_audit_archive/` a specific meaning — the logs of a *deleted* case — which a live case's log appearing there would erode. Nothing prevents an operator from doing this deliberately for a specific log.

### C. Detect drift and refuse to append

Rejected. Failing loudly is usually right, but the best-effort rule (9章) already decided that a log problem must not fail the operation it is recording, and refusing would keep the current outcome — no audit trail — while merely wording it better. The mechanism exists to restore the trail, not to describe its absence more clearly.

### D. Version the schema and migrate by version number

Rejected as premature. A `PRAGMA user_version` and an ordered migration list is the conventional answer and would handle renames as well as additions. It presumes a migration history worth replaying; the project is in early development, where 「後方互換性やデータ移行を考慮する必要はありません」 is the standing rule, and the only drift that has ever occurred is column addition. Diffing the live columns against the declaration needs no version bookkeeping and cannot get out of step with the schema it describes, because it reads that schema directly.

## Consequences

### Positive

- A case whose log predates a column starts recording again on the next operation, instead of dropping every event and reporting it once per event.
- `IR-SAMPLE-20260518` regains an audit trail without any of its 282 existing entries being touched.
- The mechanism cannot lose audit history: its only verbs are `ADD COLUMN` and `CREATE INDEX`.
- A column added to the log in future needs no migration step — declaring it is the whole change, as it already is for a pattern-B parent table (ADR-0008).
- The canonical columns exist as data, so a schema conformance check can be written against them.

### Negative

- Every append pays one `PRAGMA table_info` to diff the columns, on top of the `CREATE TABLE IF NOT EXISTS` and two `CREATE INDEX IF NOT EXISTS` it already issued. The log is appended once per operation, not once per record, so this is not on a hot path.
- A column added this way sits at the end of the table rather than in canonical position, so physical column order stops matching a freshly created log. Reads are by name, and 9章 states no ordering contract, but the two are no longer textually comparable the way `normalized.sqlite` schemas are.
- `NOT NULL` on `actor_origin` is not enforced by the table in a reconciled log, only by `_validate_event()`. A writer bypassing that function could insert a NULL where a fresh log would reject it.
- Renamed columns are not repaired, so `IR-SAMPLE-20260518` keeps `entry_id`/`details_json` populated for rows up to today and `id`/`details` from now on. A reader of that one log must know both. New rows also leave `entry_id` NULL, which SQLite permits for a non-INTEGER primary key.
- The log's shape is now a function of when the case was created, which makes a schema difference between two cases normal rather than a signal.

## Revisit When

Drift stops being additive — a column has to be renamed, retyped, or removed. The reconciler is deliberately unable to express any of those, so the decision has to be reopened rather than extended, and alternative D becomes the likely answer.

## References

- `docs/design/09-result-store.md`「ケース単位ログ」「`operation_entries`テーブル」「ログ保全規約」「best-effort規約」
- `docs/design/08-runner-contract.md`「スキーマ変更時のテーブル再作成」
- `docs/design/04-case-artifact-management.md` 4.1節・4.7節
- [ADR-0008: Declare Pattern-B Parent Columns as Data](0008-declare-pattern-b-parent-columns-as-data.md)
