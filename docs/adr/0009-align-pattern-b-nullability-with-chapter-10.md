# ADR-0009: Align Pattern-B Column Nullability with Chapter 10

- Status: Accepted
- Date: 2026-08-26
- Scope: `docs/design/10-normalized-schema.md`「pf_files table」「lnk_files table」「jumplist_files table」

## Context

Chapter 10 annotates a column's 備考 with 「null許容」 to say that the absence of a value is itself an observation: `detected_full_path` is null 「観測不能、または前方一致で複数候補がヒットし一意に確定できない場合」, `lnk_files.local_path` is null 「SMB等ネットワークパスではnull」, `jumplist_files.app_id_description` is null 「未解決AppIdの場合」.

The pattern-B runners did not store it that way. Every text column went through the same `str(x or "")` idiom, so an absent value reached the database as the empty string. The annotation and the storage disagreed on twelve columns, and had done so since the columns were introduced.

The disagreement was invisible while the coercion was an idiom repeated at each use: reading `str(record.get("local_path") or "")` tells you what it does, not what it should do, and the chapter's answer was in another file. ADR-0008 replaced those idioms with a declared `ParentColumn` per column, which made the two statements directly comparable — a mechanical cross-check of the chapter's 「null許容」 annotations against the declarations then enumerated the drift:

| Table            | Column                                                                                                                           | Chapter         | Stored as    |
| ---------------- | -------------------------------------------------------------------------------------------------------------------------------- | --------------- | ------------ |
| `pf_files`       | `detected_full_path`                                                                                                             | nullable        | empty string |
| `lnk_files`      | `local_path`, `target_id_path`                                                                                                   | nullable        | empty string |
| `jumplist_files` | `app_id_description`, `destlist_path`, `local_path`, `target_id_path`, `machine_id`, `mac_addr`, `volume_serial`, `volume_label` | nullable        | empty string |
| `jumplist_files` | `entry_index`                                                                                                                    | always assigned | nullable     |

Eleven columns lose a distinction the chapter asks for; `entry_index` is the same drift in the other direction, declared nullable where the chapter says the Runner always assigns it 「同一`source_file`内でのCSV出現順（0始まり）」.

`detected_full_path` shows what the loss costs. The chapter defines three outcomes for the prefix match — one candidate, none, or several — and gives the last two the same storage, null, precisely so that `detected_full_path IS NULL` selects 「実行体パスを特定できなかった Prefetch」. Against the empty string that predicate matches nothing, and the question has to be asked as `= ''`, which reads as "the path is empty" rather than "there is no path". The columns that were already nullable — `target_mft_entry`, `mru`, `pin_status` — answer it correctly, so the capability is also inconsistent with itself.

One of the twelve cannot be changed without a second consequence. `lnk_files.local_path` is part of that table's unique key, and SQLite treats NULLs inside a unique index as distinct from one another, so a nullable `local_path` stops the key from constraining the rows that have none.

## Decision

**The chapter is the source of truth, and the declarations are corrected to match it.** The eleven nullable-per-chapter columns become `NULLABLE_TEXT`; `entry_index` becomes `INTEGER`. No column's SQL type changes, so this is a change in what is written, not in the shape of the table.

**`lnk_files.local_path` becomes nullable too, accepting the weaker key.** A LNK pointing at an SMB share genuinely has no `LocalPath`, and storing `""` to protect the key encodes a storage artifact as data — the same conflation the other ten columns suffer from. Chapter 8 already anticipates the consequence and rules on it: 「UNIQUEキーにNULLを含む行は重複として計上しない」, because a NULL key does not replace an existing row and therefore loses nothing, and 「Runner側の重複排除ロジック（パターンBの親行照合を含む）もこの規則に合わせる」. The behaviour that follows is the documented one rather than a new exception.

What is given up is narrow. `source_file` — the path of the `.lnk` file itself — is also in the key, and LECmd emits one row per LNK file, so two rows sharing a key means the tool emitted the same file twice. That anomaly was previously collapsed into one row and reported as `W_STORE_DUPLICATE_RECORDS`; for network-path LNKs it will now be kept as two rows and not reported. Nothing is lost from the evidence, and the case it stops flagging is a tool defect rather than a data condition.

**`entry_index` becomes non-nullable, which strengthens the other key.** It is the sole discriminator of the `custom` partial index, and the Runner assigns it from a counter on every row, so nullability was never exercised. Declaring it non-nullable makes the `custom` index's guarantee structural instead of incidental.

## Alternatives Considered

### A. Keep the empty string and amend the chapter

Rejected. It is the cheaper change — no re-analysis, no key weakened — and for a column like `volume_label` the difference between "absent" and "empty" is close to academic. It fails on `detected_full_path`, where the chapter's three-outcome table is a deliberate design statement that the empty string cannot express, and on internal consistency: `target_mft_entry` and `mru` are already nullable in the same tables, so amending the chapter would mean documenting that two columns of one row use opposite conventions for the same idea.

### B. Nullable except where the column is part of a unique key

Rejected, and this was the option that preserved the most. It keeps every deduplication guarantee and fixes ten of the eleven columns. It was not taken because the exception is invisible at the point of use: `lnk_access.local_path` and `jumplist_access.local_path` would then mean different things — empty string versus null for the same absent SMB path — with nothing in either row explaining why. A reader comparing the two capabilities would have to know which columns happen to be in which key. Chapter 8 also argues against the shape of that key rather than for it: 「一意キーは(...)識別子のみで構成し、属性値をキーに含めない」, and `local_path` is an attribute.

### C. Change the `lnk_files` unique key instead

Deferred, not rejected. The key is `local_path` plus five more attributes plus `source_file`, which is at odds with chapter 8's rule that keys carry identifiers only; a key of `(_host_id, _artifact_id, _source, source_file)` alone would be identifier-only and would make `local_path`'s nullability irrelevant. It is out of scope here because it changes which rows are considered the same LNK — a question about `lnk_access` identity that deserves its own measurement against real LNK directories, not a side effect of a nullability fix.

## Consequences

### Positive

- `detected_full_path IS NULL` selects the Prefetch entries whose executable path could not be resolved, which is what the chapter's outcome table specifies and what the predicate could not express before.
- Within a row, "not observed" and "observed as empty" stop sharing a spelling. `jumplist_files.entry_name` keeps the empty string for a Tasks-equivalent unnamed category, and that empty string now means something, because an absent label is null.
- Each capability becomes internally consistent: the columns that were already nullable and the ones corrected here now follow one convention.
- The `custom` partial index on `jumplist_files` is guaranteed by a non-nullable discriminator.
- The chapter and the declarations can be cross-checked mechanically, since both now state nullability in the same terms.

### Negative

- Existing `cases/*/normalized.sqlite` hold empty strings in these columns and must be re-analyzed. No schema migration accompanies it: `TEXT` and `INTEGER` are unchanged, so the pattern-B drift check does not fire and the tables are not recreated — the values are corrected only when the runner next rewrites its `_source` rows.
- Until a case is re-analyzed, a query has to tolerate both spellings, and a case analyzed across the change can hold both in one table.
- `lnk_access` rows without a `LocalPath` are no longer deduplicated by the unique key, so a tool that emitted the same LNK file twice produces two rows without `W_STORE_DUPLICATE_RECORDS`.
- Read-side code and MCP queries that tested `= ''` for absence need to test `IS NULL`, and the two are not interchangeable in SQL.

## Revisit When

The `lnk_files` unique key is revisited (alternative C). An identifier-only key would restore the deduplication this ADR gives up, and would remove the reason the `local_path` decision was difficult.

## References

- `docs/design/10-normalized-schema.md`「pf_files table」「lnk_files table」「jumplist_files table」
- `docs/design/08-runner-contract.md`「normalized.sqliteマージ規約」
- [ADR-0008: Declare Pattern-B Parent Columns as Data](0008-declare-pattern-b-parent-columns-as-data.md)
