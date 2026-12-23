# ADR-0047: Stream Tool Output and the Compatibility JSON Instead of Bounding Memory by Estimate

- Status: Accepted
- Date: 2026-10-09
- Scope: `docs/design/08-runner-contract.md`「ツール出力の逐次処理とメモリ（全Runner）」「MEMORY_DIRの処理方針（Volatility Runner）」, `docs/design/07-job-scheduler.md`, `docs/design/09-result-store.md`, `docs/design/10-normalized-schema.md`, `docs/design/05-configuration.md`「出力互換エクスポート」, `docs/design/14-quality-and-ops.md` MEM-001–MEM-007, `artifact_processor/runners/**`, `artifact_processor/atomic_io.py`

## Context

Several Runners read a tool's whole output into a string, parse it into a list of dicts, build a second list of normalized records, and only then merge. The compatibility export reads every row of `normalized.sqlite` into a list of dicts and serializes the list in one call. AR-001 M-02 and CR-001 M-02 recorded this as one finding (F-0005): Hayabusa, evtx_dump, PECmd, LECmd, JLECmd, AmcacheParser and Volatility read whole outputs, and the shared JSON and CSV helpers return lists. CR-001 singled out evtx_dump, which accumulates the events of every EVTX file before normalizing any. AR-002 and CR-002 kept the finding deferred because no change touched the memory model.

What was already right: the merge side takes any iterable once, inserts in batches and does not read the result back (`merge_normalized_records`, `ChildTableRunner._merge_records`), and the NTFS Runners (MFTECmd JSONL, NTFS Log Tracker, bodyfile) already stream into it. The fix is on the read side and in the export.

Measured on 2026-10-09 with synthetic EVTX-style JSONL (150,000 events, 180 MiB), on the real code paths:

- Reading the whole file into a list of dicts and then into a list of records peaks at 1,403 MiB (about 7.8 times the file); the Hayabusa path at 1,517 MiB. Reading one line at a time and discarding it peaks at 19 MiB, and merging a generator into SQLite at 30 MiB. The database side was never the problem.
- The compatibility export of that data (201 MiB of JSON) peaks at 707 MiB.
- A real evtx_dump output for one large Security log can reach hundreds of MiB to GiB, so the peak is several GiB per task, multiplied by the number of tasks that run at once (`max_workers`, up to 8, and Volatility's `plugin_workers`).

## Decision

**Every Runner reads the tool's output record by record and passes a generator to `_merge_and_export()`.** Peak memory is one merge batch plus what a small set of documented exceptions need. JSON Lines are read line by line; a single JSON array (some EZ Tools versions) is read element by element with the standard library's incremental decoder; CSV is read from the open file. Values that are only known at the end (dropped-row counts, non-JSON line numbers) are counted on the way and turned into warnings at the end of the generator, which runs before the store's duplicate warning, so the order of warnings does not change.

**The compatibility JSON is written incrementally and is byte-identical to the old output.** `normalized.sqlite` is read through a cursor, each record is written to a temporary file, and the file replaces `normalized.json` in one rename; a failure leaves neither a temporary file nor a changed export. There is no size limit and no refusal.

**The number of workers is not decided by a memory estimate.** `max_workers` keeps its meaning. With the per-task peak independent of the input size, the product of the worker count and a constant batch is the bound.

**Exceptions that need more than one record at a time keep only what they look up.** Volatility's `process_list` keeps a pid-keyed dictionary of the values it joins from `cmdline` and `dlllist`, and the set of `pslist` identities; the enumeration rows are streamed. MFTECmd keeps its directory map (the directory rows only). `dissect_cim` resolves bindings over the instances of the classes it collects. RECmd reads each plugin detail file line by line through a handle it keeps open, instead of caching every line of every file.

**Runners whose input is bounded stay as they are:** `boot_sector` (one record), `scca` (one `.pf` at a time, a small number per directory) and `ccm_rua` (instances of a few classes from one repository). Whether a new Runner belongs here is decided by whether its output grows with the size of the evidence.

## Alternatives Considered

### A. Limit or refuse the compatibility JSON for large cases

Rejected. This is AR-001's second suggestion. The export is off by default, so whoever turns it on wants the whole file; a new refusal is a new failure mode and a rule about what is "large". Writing it incrementally removes the memory cost without changing what the user gets, and the output can be proven identical.

### B. Estimate each task's memory and lower the number of workers accordingly

Rejected. This is AR-001's third suggestion. An estimate depends on the output format, the tool version and the content (the same input expands very differently as EVTX XML, JSON or CSV), so it would be a formula in the design that is wrong in new ways each time a tool changes. It also only treats the symptom: with the root cause fixed the per-task peak no longer scales with the input, and nothing is left to estimate.

### C. Keep the lists and reduce the copies

Rejected. Removing one of the two lists (for example, normalizing while parsing) still keeps the dict objects of the whole output alive, so the peak still grows with the input. It would not meet the single-pass contract the NTFS Runners already follow.

### D. A third-party streaming JSON parser

Rejected. The tools write JSON Lines or one JSON array. Lines need no parser, and an array of objects is read with `json.JSONDecoder.raw_decode` over a buffer; both are in the standard library. A new dependency would add to the supply-chain surface (ADR-0046) for something a few dozen lines do.

### E. Fix only the worst Runner (evtx_dump)

Rejected. The root cause is shared (the helpers return lists and the Runners build lists), the cost of the rest is small once the helpers stream, and a partial fix would leave a rule that holds for some Runners only.

## Consequences

### Positive

- The peak memory of a task no longer depends on the size of the tool's output. The resource limit "6 GB per worker" (chapter 14) can hold for large evidence.
- The compatibility JSON can be produced for any case size without exhausting memory.
- One rule for all Runners, with a short list of exceptions and the reason for each.

### Negative

- Functions that returned lists (`read_*_records`, `build_*_records`, `iter_json_objects`, `read_csv_as_dicts`) return iterators; code and tests that indexed or measured them have to materialize them deliberately.
- Warnings that depend on a full pass are produced when the generator ends, so a run that fails in the middle reports none (a failed task keeps no warnings anyway).
- A RECmd plugin detail file that becomes unreadable part-way now yields its first lines and falls back for the rest, where a file that could not be decoded used to fall back for every row.
- The compatibility JSON still grows with the number of rows (several GB for `file_timeline`); only the memory no longer does.

## Revisit When

A Runner needs random access over a large output, not just a lookup of a small part. Peak memory per task still exceeds the worker limit with the batch size and the exceptions' lookups alone. A tool that writes one huge JSON document that cannot be decoded element by element. A reason to bound concurrency by a measured resource appears (for example I/O rather than memory).

## References

- `docs/reviews/AR-001.md` M-02, `docs/reviews/CR-001.md` M-02, `docs/reviews/README.md` F-0005
- `docs/design/08-runner-contract.md`「ツール出力の逐次処理とメモリ（全Runner）」
- ADR-0035 (plugin row numbering within a hive; the position of a row in its hive's share is unchanged)
- ADR-0046 (why a streaming JSON dependency is not added)
