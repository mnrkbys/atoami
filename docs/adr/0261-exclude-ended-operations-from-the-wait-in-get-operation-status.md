# ADR-0261: Exclude Operations That Have Already Ended from the Wait in `get_operation_status`

- Status: Accepted
- Date: 2026-12-15
- Scope: `docs/mcp/07-tool-catalog.md`「`get_operation_status`」「終わるまでの待ち」, `docs/mcp/01-api-overview.md`「実行モデル」, `docs/mcp/04-examples.md`, `docs/design/14-quality-and-ops.md` (OPS-030, OPS-037), the `adhoc` topic of the investigation guide

## Context

ADR-0196 made `get_operation_status` wait until any of the listed operations has ended, and return at once if one of them had already ended when the call started. It rejected waiting only for operations that end after the call, because the server does not know which results the caller has read: a caller that forgets to drop an ended id would wait the full time while an ended operation sits in front of it. The tool description tells the caller to drop ended operations from the next call.

`ir05-chat9` (2026-12-15, GPT-6.2 Sol at high effort, skill arm D, IR05) shows the opposite failure. In turn 1 the investigator made 183 `get_operation_status` calls; 173 of them passed two derivation jobs with `wait_seconds: 12`. In 163 of those, one of the two had already ended and the other was still running. Each call returned at once, because an ended operation was in the list, and the investigator asked again with the same pair. About 447 s of the 660 s turn went to this loop. The cost is wall-clock time and calls; the tokens are small, because the loop runs inside one code cell. The description already said "drop what you have read", so the rule on the caller's side did not hold. In the other runs of the same evaluation the largest count in one turn was 35.

The two failures have one cause: the wait condition is "any operation in the list has ended", and an operation that ended before the call satisfies it forever.

## Decision

1. When the call starts, `get_operation_status` derives every state once (the derivation that is also the first answer). The operations that have not ended in that derivation (`accepted` or `running`) are the **watched** operations. Operations that had already ended (`completed`, `failed`, `canceled` or `indeterminate`) are not part of the wait condition.
2. The call returns when any watched operation has ended, or when `wait_seconds` has passed. If no operation is watched (all had ended) or `wait_seconds` is 0, it returns at once.
3. The result still has one element for every requested operation, in input order, from the last derivation. An operation that had ended before the call is returned with its current state, as before.
4. Everything else of ADR-0196 stands: the limits on `operation_ids` and `wait_seconds`, the derivation about once a second, no lock held while waiting, the deadline rules, `E_OPERATION_NOT_FOUND` without waiting, and the stop on cancellation.
5. The tool description says that operations ended at the start are not waited for, and that the caller may leave them in; it no longer relies on the caller to drop them.

No compatibility layer; the project is not yet released.

## Alternatives Considered

- **Keep ADR-0196 and strengthen the description.** Rejected: the description already told the caller to drop ended operations, and a model that polled 173 times did not. Another sentence in the description costs tokens in every session and does not change what the call does.
- **Fail the call, or warn, when an ended operation is in the list.** Rejected: the caller may want the state of an ended operation beside a running one, and one call is cheaper than two. A warning only adds text to read.
- **Remember on the server which operations a session has read, and wait for the ones it has not.** Rejected, as in ADR-0196: the state of an operation does not belong to a session (OPS-012), and the server cannot tell a read from a call that was lost on the way.
- **Wait for all operations to end.** Rejected in ADR-0196 and still: the first result is read only when the slowest job ends.

## Consequences

- The `ir05-chat9` loop of immediate answers stops: with one ended and one unfinished operation in the list, the call waits for the unfinished one (up to `wait_seconds`) instead of returning at once. A caller that asks again after the timeout with the same pair gets the same wait, not an immediate answer.
- A caller that wants to read an ended result now and also passes a running id waits for the running one (up to `wait_seconds`). It reads the ended result at once by passing only the ended id, or by passing `wait_seconds: 0`. The ADR-0196 case "a caller forgets to drop an ended id" no longer costs time, because ended ids are not waited for.
- An operation that ended between the first derivation and a later one, while it was watched, is the one that ends the wait. An operation that ends in the very moment between the call's receipt and its first derivation counts as ended at the start.
- OPS-030 changes (an ended and a running operation no longer return at once) and OPS-037 is added (all ended returns at once; the mixed list waits for the running one and still returns the ended one's state).

## Revisit When

- The MCP Tasks extension is supported by the main clients and the Python SDK (ADR-0196).
- Runs show that a caller needs to wait for "any operation, including ended ones", which no run has asked for.

## References

- [ADR-0196](0196-wait-for-any-of-several-operations-in-get-operation-status.md) (wait in `get_operation_status` until any of several operations ends); this decision replaces its treatment of operations that have already ended (decision 2, the "already ended" return, and the rejected alternative "Wait for an operation that ends after the call")
- The `ir05-chat9` chat evaluation of 2026-12-15 (kept outside the repository), turn 1
- `docs/mcp/07-tool-catalog.md`「終わるまでの待ち」
