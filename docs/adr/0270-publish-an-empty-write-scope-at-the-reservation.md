# ADR-0270: Publish an Empty Write Scope at the Reservation for Operations That Write No Normalized Store

- Status: Accepted
- Date: 2026-12-18
- Scope: `docs/design/07-job-scheduler.md`「書き込みスコープ」, `docs/mcp/02-query-contract.md`「書き込みスコープとの交差」, `artifact_processor/core/run_lock.py`

## Context

ADR-0024 made the MCP read tools refuse a query only when the participating stores intersect the write scope the lock publishes, and had `extract`, `prune-extracted`, `add-host` and `add-artifact` publish `[]` ("writes no normalized store") so that a case stays readable during an extraction that lasts tens of minutes. A missing scope reads as the whole case.

Those operations publish `[]` when the worker takes the lock (`case_run_lock(write_hosts=[])`). The lock is taken earlier, though: the launcher reserves it (`reserve_run_lock`), starts the worker, and the worker adopts the reservation. A reservation carried no scope, so for the time between the reservation and the adoption (the worker starts a Python process) the case read as written whole. The launcher waits for the adoption before the MCP `start_extraction` answers, but only up to a bound (`_ADOPTION_WAIT_SECONDS`, 5 s), and it returns the operation handle either way: a slow start leaves the reservation with a live worker. So the window is short, usually closed before the answer, and not guaranteed to be. A client that sends queries in the same batch as `start_extraction` meets it, and IR04 runs did: `ir04-sol-main1` and `ir04-sol-main2` got `E_QUERY_STORE_BUSY` with `write_hosts: null` and `operation: extract` on pages of an `usn_journal` read, took the error for the end of the pages, and reported "8,675 rows against a count of 16,808" and "76 rows against 18,901".

The refusal protected nothing: nothing in a reservation of these operations writes a normalized store, before or after the worker starts.

## Decision

1. **`reserve_run_lock` publishes `write_hosts: []` for the operations of `NO_NORMALIZED_WRITE_OPERATIONS`** (`extract`, `prune-extracted`, `add-host`, `add-artifact`, `verify-artifact`), and nothing for any other operation. The reservation is made by the launcher of a background worker (the MCP and `--background`) and by a foreground command alike, so one place covers all of them.
2. **The set is the operations whose name settles the scope.** Each of them already publishes `[]` whatever its arguments are, in its own `case_run_lock` call. The ones that publish a host from their arguments (`delete-host`, `delete-artifact`, `replace-artifact`) publish it at the adoption as before: the reservation does not read the arguments, and a missing scope until then is the safe direction. `run` and `reanalyze` reserve the whole case until the Scheduler narrows it (chapter 7「書き込みスコープ」). `delete-case` and the collision lock of `create-case` stay missing.
3. **`verify-artifact` is in the set.** It publishes `[]` already (it reads artifacts and writes verification records), and the MCP `start_verification` starts it the same way, so it had the same window. The chapter's table did not list it; it does now.
4. **The set and the calls stay one fact.** `tests/test_run_lock_write_scope.py` compares the set with the operations whose `case_run_lock` call publishes `[]`, so an operation added to one side and not the other fails there.
5. **The invariant is unchanged.** "Do not write a store outside the published set; put it there before writing and take it off after the last write" holds: these operations write no normalized store at any moment, so `[]` is true from the reservation on. An adoption that fails and releases the reservation leaves nothing behind that said otherwise.
6. **`E_QUERY_STORE_BUSY` keeps its message about continuing a cursor** for the operations that do write (`run`, `reanalyze`, the host-scoped ones, `delete-case`), whose windows remain.

## Alternatives Considered

### A. Leave the reservation as it was and warn in the tool description

Rejected as the only measure. The refusal of a read that would have been safe is the defect, and a warning to each client not to send queries in the same batch as the start does not remove it. A description is still worth having for the operations whose windows remain.

### B. Make the launcher wait longer for the adoption, or until it happens

Rejected. The launcher already waits for it, up to a bound that keeps the MCP answer prompt when a worker is slow to start; an unbounded wait would hold the server's call for a slow host, and no wait orders the client's own concurrent calls. The reservation says what is true from its first moment, which makes the wait unnecessary for the read.

### C. Publish the host-scoped scopes at the reservation too

Rejected for now. `delete-host` and the like could publish `[host]` from their arguments, but the reservation does not parse arguments, and the operations are rarely started in the same batch as a query. The set can grow when a case needs it; the test keeps it honest.

### D. Publish the reservation's scope in a field of its own (`reserved_write_hosts`) and let readers treat it separately

Rejected. A second field gives readers two things to compare for one question, and the lock's own `write_hosts` already means "what the holder may write".

## Consequences

- A query that arrives while an extraction, a verification, `add-host`, `add-artifact` or `prune-extracted` is starting is served, as one that arrives a few seconds later already was.
- A query during the reservation of `run`, `reanalyze` or a host-scoped operation is refused as before.
- A reservation file of these operations now has the `write_hosts` key. A reader that ignores the key reads the whole case, as before.

## Revisit When

An operation that writes a normalized store is added to the set by mistake (the test should fail first), or a host-scoped operation is routinely started beside reads of other hosts.

## References

- `docs/adr/0024-reject-queries-by-lock-write-scope.md`
- `docs/design/07-job-scheduler.md`「書き込みスコープ」「取得の順序」
- `docs/mcp/02-query-contract.md`「書き込みスコープとの交差」
