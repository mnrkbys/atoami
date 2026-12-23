# ADR-0025: Merge Per-Store Queries in Python Rather Than Through a Second Query Engine

- Status: Accepted
- Date: 2026-09-16
- Scope: `docs/mcp/02-query-contract.md`「複数ストアの併合」, `docs/design/10-normalized-schema.md`「共通規約」（時刻索引）, `docs/mcp/05-open-issues.md`「読み取り集約層でのDuckDB併用」

## Context

Normalized records live in one `normalized.sqlite` per `host × artifact × capability` (`docs/design/09-result-store.md`). A single `query_records` call may span every store of a case, ordered by time, and page through them with a keyset cursor; `summarize_records` groups across the same set. Chapter 02 carried a note that the server would merge per-store streams with `heapq.merge`, marked undecided.

The obvious single-SQL alternative, SQLite `ATTACH`, is capped by `SQLITE_MAX_ATTACHED`: 10 databases by default, 125 at most, and only lowerable at run time. Python's bundled SQLite ships the default, and a case routinely registers more than ten artifacts, so `ATTACH` cannot be the mechanism.

That left three shapes: keep SQLite and merge per-store results in the server; keep SQLite as the store and put DuckDB in front of it as a read engine (its `sqlite` extension can attach any number of SQLite files); or move the store itself to DuckDB, whose native `ATTACH` has no such cap.

## Decision

**Each participating store is queried separately with the same predicates, ordering and keyset position, and the server merges the results in Python.** Body pages are a k-way merge on the total order key truncated to `limit`; `count_only` sums per-store counts; `summarize_records` merges per-store `GROUP BY` rows by key (sum, min, max) and then orders and pages the merged groups. Every store with a time axis gets an index on its time column and `id` so that the per-store query for `order=time` is a range scan from the cursor position rather than a sort of the store.

No dependency is added. The only part of a request that materializes more than `limit + N` rows is `summarize_records`, and that is bounded by `summarizable_fields` excluding high-cardinality columns — a constraint chapter 08 already imposed for the aggregation's meaning, and which this decision now also relies on.

## Alternatives Considered

### A. SQLite `ATTACH`

One SQL over all stores. Rejected: the 10-database limit is a compile-time property of the interpreter's SQLite; batching ten at a time puts the merge back in Python with a more complicated shape.

### B. DuckDB as a read-only engine over the SQLite files

`ATTACH ... (TYPE sqlite, READ_ONLY)` or `sqlite_scan()` per store, one `UNION ALL` query. Rejected for the initial version. The `sqlite` extension is a separate binary fetched at `INSTALL` time, so an isolated analysis host needs a version-matched extension placed by hand; the fingerprint still needs `PRAGMA user_version` from `sqlite3`, so two engines open every store per request; and DuckDB's default string comparison is case-sensitive, so the contract's case-insensitive matching has to be re-expressed. What it buys — the merge as one SQL statement — is a few dozen lines of Python. Remains the increment to take if cross-store aggregation is measured to be too slow.

### C. DuckDB as the store

Native DuckDB files attach without a cap and aggregate faster. Rejected. A DuckDB file is open to one read-write process or to read-only processes, never both: a Runner worker cannot open a store an MCP server process is reading, and the reader fails at connect time while a writer holds the file. This design has separate processes for both sides and refuses to let either wait on the other (`docs/mcp/02-query-contract.md`「読み取り区間の観測プロトコル」); making it work would mean rewriting the merge protocol of chapter 08 around immutable per-generation files. It would also not be a full migration — `operations_log.sqlite` and `access_log.sqlite` are appended by several processes at once, which DuckDB does not support — and it trades SQLite's long-horizon, tool-agnostic file format for one whose compatibility is guaranteed within a major version. DuckDB's multi-process support was in beta at the time of this decision; it is a reason to revisit, not to decide on.

### D. DataFrame libraries (Polars, pandas)

Read every store, concatenate, sort. Rejected: materializes whole stores for a paged read, and adds a heavy dependency for aggregation work a dictionary merge does.

## Consequences

### Positive

- No new dependency, no offline provisioning step, one engine per request.
- The read side's cost per page is `limit + N` rows and N range scans; store count is unbounded.
- The store format, the merge protocol and the fingerprint protocol are untouched.

### Negative

- `summarize_records` materializes all groups per request; a `group_by` axis added to `summarizable_fields` without regard to cardinality would surface here as memory and latency.
- Ordering, null placement and case-insensitive comparison are implemented twice — in each store's SQL and in the Python merge — and must agree; the paging determinism tests in chapter 14 are what hold them together.

## Revisit When

Cross-store aggregation or time-ordered paging is measured to be a bottleneck on real cases (alternative B is the incremental path), or DuckDB's multi-process concurrency leaves beta with semantics that let a separate reader process open a file a writer holds (alternative C's blocking objection).

## References

- `docs/mcp/02-query-contract.md`「複数ストアの併合」「ソート契約」
- `docs/design/10-normalized-schema.md`「共通規約」
- `docs/mcp/05-open-issues.md`「読み取り集約層でのDuckDB併用」
- ADR-0024 (the write-scope rejection the merge runs under)
