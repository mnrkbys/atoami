# ADR-0201: Refer to a Value of a Tool's Result as a File Tool's Input, and Let Derivations Read Extracted Files

- Status: Accepted
- Date: 2026-11-24
- Scope: `docs/mcp/06-evidence-access.md`「入力の参照（`input_ref`）」「ファイルの範囲の切り出し」「ファイルを対象にする解析」, `docs/mcp/07-tool-catalog.md`「`start_adhoc_analysis`」「`start_adhoc_derivation`」「`query_records`」「`query_by_intent`」, `docs/mcp/02-query-contract.md`「行の参照（`_ref`）」, `docs/mcp/03-error-model.md`, `docs/mcp/05-open-issues.md`, `docs/design/07-job-scheduler.md`「入力を消す・置き換える操作」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`

## Context

A file tool reads a file of an artifact (`artifact_id`, `path`), and `cyberchef.bake` also takes a value written into the request (`args.input`). A value a tool returned cannot be given to another tool otherwise: the investigator reads it out and copies it into `args.input`, which spends context on long values (a PowerShell script block of event 4104, a registry value of several thousand characters) and works only for `cyberchef.bake`. In `ir03-guide11` and `ir03-guide13` (2026-11-20, 2026-11-24) the investigator asked to pass a registry value straight to CyberChef. Chapter 05 recorded the user's rule (2026-11-20): no input of its own for each place a value lives; first a common form that points at "which tool's which row's which value".

A second limit sits beside it (chapter 12, candidate B2): derivations (`carve.range`, `cyberchef.bake`) take only `derived_files` and directly registered `file_collection` as input, not artifacts made by extraction, because `extract` and `prune-extracted` can remove or replace those and the effect on downstream `derived_files` was never decided. Analysis jobs already read extracted files, under a rule (chapter 07「入力を消す・置き換える操作」): the operations are excluded while a job runs, a job's results are deleted when the upstream definition goes, and kept when it stays, since `input.sha256` still says what was read.

The user decided (2026-11-24):

- The values to point at first: a row of an ad-hoc analysis result, a row of `query_records` / `query_by_intent`, and a registry value read again.
- A registry value is passed as its original bytes, not RECmd's display string.
- Every tool that reads a file accepts the reference.
- A row of the normalized store is pointed at by an opaque `_ref` returned on each row.
- The reference is a top-level `input_ref` of `start_adhoc_analysis` and `start_adhoc_derivation`, in place of `path`.
- B2: downstream `derived_files` follow the analysis jobs' rule.

## Decision

1. **`input_ref` is a top-level argument of `start_adhoc_analysis` and `start_adhoc_derivation`, for every tool that reads one file.** It replaces `path` (giving both is `E_ADHOC_PARAM_INVALID`), and `artifact_id` is not given, since the reference determines it. The server turns the value into bytes, writes them to `ref-input.bin` in the job directory, and runs the tool on that file as if it were the file of the artifact the value came from. A tool that also scans directories (`yara_x.scan`, `evtx_dump.records`, `prefetch.*`) reads the one file. `cyberchef.bake`'s `args.input` stays (a short value copied by hand) and cannot be combined with `input_ref`, nor can `args.offset` / `args.length`. Volatility's tools, which read `memory_dir`, do not take it.

2. **A reference has exactly one of three forms.**
   - `{"adhoc": {"operation_id": …, "row": …, "field": …, "pointer": …}}`: a column of a row (`_row`) of a completed analysis job's result. The result does not change after completion, as `basis` relies on (chapter 06「根拠の記録」).
   - `{"record": {"ref": …, "field": …, "pointer": …}}`: a column of a row of the normalized store, by the row's `_ref` (Decision 3).
   - `{"registry": {"artifact_id": …, "path": …, "key_path": …, "value_name": …}}`: a registry value's original bytes, read again from the hive (`path` is the hive in a `registry_dir`, absent for `registry_hive`; Decision 4).
   `field` names the column. `pointer` (a JSON Pointer, optional) selects a string inside a column that holds JSON (`details`). The value must be a string, which is passed as its UTF-8 bytes; a number, a boolean, null, or a JSON object or array without a pointer to a string is refused. A conversion is CyberChef's job, not the reference's.

3. **Each row of `query_records` and `query_by_intent` carries `_ref`**, an opaque string that names the row: host, artifact, capability, source, the row's `id` (and the child's in pattern B), and the store's generation fingerprint (chapter 02「参加ストアの世代指紋」). It is not signed, like a cursor: a changed `_ref` names another row the caller could have asked for, or none. Resolving it checks the fingerprint, so a `_ref` taken before a reanalysis is refused, rather than pointing at whatever row now has that `id`. `_ref` is returned whatever `fields` holds, as `_source` is.

4. **A registry value is read with yarp, by its exact name.** The hive is opened by ADR-0197's rule (logs into a dirty hive), the allocated key and value are looked up, and the value's stored bytes are passed. RECmd is not used, although its `--kn` `DataRaw` holds the same bytes: compared under `Microsoft\Windows\CurrentVersion` of IR03's SOFTWARE (2026-11-24, RECmd 2026.11.0, logs applied, recovery off), all 88,559 allocated values agreed (`RegSz` 46,686, `RegDword` 23,876, `RegBinary` 15,637, `RegExpandSz` 2,901, `RegMultiSz` 1,272, `RegQword` 185, `RegNone` 2). But RECmd shows both the unnamed default value and a value literally named `(default)` as `(default)`, and its JSON does not tell them apart, so a reference resolved through RECmd could pass the other value's bytes. An empty `value_name` names the unnamed default value and any other string names the value of exactly that name, so `(default)` is a value literally so named; RECmd's `(default)` from `query_registry_adhoc` cannot be passed as it is, and the description says to pass an empty string for the default value. Key components and value names are compared as Windows does (upper-cased by yarp's `RegistryUnicode.Upper`, not Python's `upper()`, so `ß` and `SS` stay distinct), as ADR-0198's time lookup does.

5. **One error code, with a reason.** A reference that cannot be resolved is `E_ADHOC_REF_INVALID`, with `details.reason`: `undecodable` (a malformed `_ref`), `stale` (the store changed since the `_ref` was returned), `not_found` (no such job, row, column, pointer, key or value), `not_completed` (the job is not `completed`), `not_text` (the value is not a string), `unreadable` (yarp cannot open the hive or apply its logs) or `too_large` (more than `mcp.adhoc.refs.max_bytes`, default 64 MiB). A reference is bound to the request's `case_id` and `host_id`: `_ref` carries its case (the generation fingerprint does not identify one), and a `_ref`, a job or a registry artifact of another case or host is `not_found`, and `field` must be a published column (the capability's `fields`, the job's `columns`). The form and the `_ref` are checked at acceptance; the value is read in the job, which fails with the same code if it cannot be. A normalized row is read inside the same observed read as `query_records` (lock state and fingerprint checked before and after), and a change in between ends the job as `stale` without writing the bytes, since a `run` or `reanalyze` could give the same `id` to another row after the check.

6. **The reference is recorded, not the value, and each record holds only what was known at its stage.** The acceptance record and the access log hold the reference (with `_ref` decoded into its parts). `job.json`, the finish record, a registered `derived_files`' `metadata.derived_from` and the result add the value's SHA-256 and length once it has been read, as for `cyberchef.bake`. The value's source artifact sets the host, the records, the deletion chain and the lock checks, not which artifact types a file input may be: the tool reads `ref-input.bin`, so a string of a Volatility result, whose source is `memory_dir`, can be passed to `cyberchef.bake` or `carve.range`. `get_adhoc_result` returns `input` as `{"source": "ref", "ref": …, "artifact_id": …, "sha256": …, "length": …}`. The value comes from evidence and is untrusted, as the file it would otherwise be.

7. **Removing what a reference points at follows the existing rules.** `delete-adhoc-job`, under the job acceptance lock, first refuses a job that an active job (from waiting to start until its promotion ends) refers to, and only then reads `case.yaml` and refuses one that a registered `derived_files` refers to by `input_ref`. The order matters: a promotion writes `case.yaml` before releasing its job lock, so a job not active at the first check has already registered by the second. The accepting side checks under the same lock that the job it refers to is not being deleted, so the referenced result stays from acceptance to promotion. Deleting or replacing the artifact a value came from deletes the jobs and `derived_files` made from it, as for a file of that artifact. A reanalysis changes the store, not the bytes already copied into a job; the job keeps its result and its recorded SHA-256.

8. **B2: derivations may read extracted files, under the analysis jobs' rule.** `carve.range` and `cyberchef.bake` accept artifacts made by extraction (`docs/design/15-disk-image-extraction.md` 15.7) as input. `extract` and `prune-extracted` are excluded while such a derivation runs, as they are for analysis jobs, and the exclusion covers the derivation chain: a job reading a `derived_files` made (directly or further down) from an extracted artifact counts as reading that artifact, on both the changing and the accepting side, since the chain goes with its root. When `extract` removes the upstream definition (a profile no longer selects it, every ad-hoc pattern is withdrawn), the downstream `derived_files` and their job directories are deleted, as `delete-artifact` does. When the definition stays (`prune-extracted`, some files gone, `--force`), they are kept: they are copies, and `derived_from` records the input's SHA-256.

## Alternatives Considered

- **An input of its own per place (`args.registry_value`, `args.event_field`, …).** Rejected by the user (2026-11-20): the inputs would multiply with every source.
- **Pass RECmd's display string of a registry value.** It is what the investigator saw, but REG_BINARY becomes dash-separated hex and strings are not their UTF-16LE bytes, so a `From Base64` or an XOR would run on the wrong bytes.
- **Point at a normalized row by its visible key columns.** `(host, artifact, source, id, generation)` is readable but long, and the generation would have to appear on every row anyway. An opaque `_ref` carries the same and is copied as one string.
- **Return `_ref` only when `fields` asks for it.** The response would not grow, but an investigator who does not know of it would not use it.
- **Sign `_ref`.** A cursor is not signed for the reason that holds here: the server has no authentication to protect, and a changed `_ref` yields another valid request or a refusal.
- **Let only `cyberchef.bake` accept references.** A derivation of `cyberchef.bake` can already turn a value into a file for the other tools, but every hop is one more job; the user chose every file tool.
- **Keep downstream `derived_files` whatever happens upstream (B2).** It would leave `derived_from` naming an artifact that no longer exists, unlike the analysis jobs, whose results go with their artifact.
- **Delete downstream on every change upstream (B2).** `prune-extracted` only frees disk, and would take investigation results with it.

## Consequences

- An investigator can run any file tool on a 4104 script block, a registry value or a value of an earlier tool's row without copying it, and the record says where the bytes came from.
- Every row of `query_records` and `query_by_intent` grows by its `_ref` (about 120 characters of plain text, half of it the runner class name in `_source`; 2-3 kB over a default page).
- A registry reference costs opening the hive in yarp in the job (6.2 s for IR03's SOFTWARE with its logs, ADR-0197).
- Extracted files can be carved and decoded into `derived_files` like any other input.

## Revisit When

- `DataRaw` and the stored bytes disagree for some value type.
- Investigators need a value that is not a string (an integer as bytes, a binary column).
- A tool needs a reference to several values at once.

## References

- ADR-0164: [Generalize Ad-Hoc Jobs into a Tool Catalog, and Keep Their Results Until Deleted](0164-generalize-ad-hoc-jobs-into-a-tool-catalog-and-keep-their-results.md)
- ADR-0168: [Carve a Byte Range out of a File into a Derived Artifact, and Rename `memory_dump` to `derived_files`](0168-carve-a-byte-range-into-a-derived-artifact-and-rename-memory-dump.md)
- ADR-0183: [Run CyberChef Recipes as an Ad-Hoc Tool, on a File Range or a Value from the Request](0183-run-cyberchef-recipes-as-an-ad-hoc-tool.md)
- ADR-0191: [Bound Each Registry Value by Length, Read a Long Value in Parts, and Return 100 Rows by Default](0191-bound-registry-values-by-length-and-read-long-values-in-parts.md)
- ADR-0192: [Bound Every Returned String by Length in `query_records`, `query_by_intent` and `get_adhoc_result`, and Mark Cut Values by JSON Pointer](0192-bound-every-returned-string-by-length-in-query-and-adhoc-results.md)
