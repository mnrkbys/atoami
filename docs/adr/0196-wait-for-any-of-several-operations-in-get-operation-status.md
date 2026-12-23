# ADR-0196: Wait in `get_operation_status` Until Any of Several Operations Ends

- Status: Accepted
- Date: 2026-11-23
- Scope: `docs/mcp/07-tool-catalog.md`「`get_operation_status`」「終わるまでの待ち」「状態を返すツールの文字列フィールド」, `docs/mcp/01-api-overview.md`「実行モデル」, `docs/mcp/03-error-model.md`, `docs/mcp/04-examples.md`, `docs/mcp/05-open-issues.md`「MCPのTasks拡張への対応」, `docs/design/14-quality-and-ops.md`「非同期実行と操作ハンドル」, the `adhoc` topic of the investigation guide

## Context

`get_operation_status` took one `operation_id` and answered at once. A caller waiting for a job had to call it again and again, and each call is a model turn.

In `ir03-sol1` (2026-11-21, GPT-6.2 Sol at high effort, IR03), the investigator made 456 calls, 125 of them `get_operation_status`, for 60 operations (35 analysis jobs, 23 derivation jobs, 2 extractions). 65 of those calls answered `running`; the other 60 saw each operation end. Many runs of consecutive calls asked two jobs in turn, five times each. Claude runs called it far less (`ir03-opushigh1`: 9 times), because the investigator did other work between calls; the cost depends on the model, not on the tool alone.

The MCP Tasks extension would take the polling out of the model's turns, but the clients and the Python SDK do not support it yet (MCP chapter 05).

The server already runs each handler in a worker thread, so a call that waits does not block other calls.

## Decision

1. `get_operation_status` takes `operation_ids` (1 to 16 distinct ids) in place of `operation_id`, and `wait_seconds` (0 to 30, default 20).
2. It returns when any of the operations has ended (`completed`, `failed`, `canceled` or `indeterminate`), or when `wait_seconds` has passed. If one has already ended when called, or `wait_seconds` is 0, it returns at once. While waiting it derives every state again about once a second and holds no lock between derivations. `wait_seconds` bounds the time spent waiting to derive again, not the time to answer: after it has passed no new derivation starts, and one already under way completes and is returned.
3. The result is `case_id`, `operations[]` (one element per id, in input order, each with the fields one operation had before, including its own `warnings`), `warnings[]` (empty today) and `content_trust`.
4. If any id has no acceptance record, the call fails with `E_OPERATION_NOT_FOUND` and `details.operation_ids` naming those ids, without waiting.
5. The wait stops when the client cancels the call or the server shuts down.

No compatibility layer: `operation_id` is gone, as the project is not yet released.

## Alternatives Considered

- **Only add `wait_seconds` to the one-operation form.** Rejected: simpler, and it removes most `running` answers, but a caller with two jobs must choose which one to wait on, and does not see the other end while it waits. The `ir03-sol1` runs were mostly of this shape.
- **Also wait in `get_adhoc_result`.** Not taken now: it saves the last status call for analysis jobs only (not derivations or extractions), and waiting on one job's result delays a job that has already ended. It can be added later for callers that run one job at a time.
- **Return only when all operations have ended.** Rejected: the caller cannot read the first result until the slowest job ends.
- **Wait for an operation that ends after the call.** Rejected: the server does not know what the caller has read. A caller that forgets to drop an ended id would then wait the full time before an operation that has already ended. Dropping read ids is the caller's job, and the description says so.
- **Default `wait_seconds` to 0.** Rejected: in `ir03-guide10` to `guide12`, arguments the descriptions named were often not used; a default of 0 would not help such callers. Returning at once stays available with `wait_seconds: 0`.
- **Wait for the MCP Tasks extension.** Not chosen as the only answer: it is not available in the clients yet. This decision does not prevent returning tasks later.

## Consequences

- In the `ir03-sol1` pattern, the calls answering `running` mostly disappear, and pairs of jobs waited on together need one call where they needed several. Each call waits up to `wait_seconds` (30 at most), plus one derivation already under way. A derivation can wait for the job accept lock (held briefly) or for SQLite's 5-second busy timeout, so an answer can be that much later; the 30-second cap leaves room under client tool timeouts (Codex's default is 60 seconds).
- A long job (Volatility jobs take minutes to tens of minutes) is still waited on by calling again; each call is one turn per 20 seconds at most.
- Every caller of `get_operation_status`, the tests and the fixed server sentences that name it ("get_operation_status on the same operation_id") must follow the new input; the sentences stay readable as they are.
- The waiting call is not recorded in the access log, as before.

## Revisit When

- The MCP Tasks extension is supported by the main clients and the Python SDK.
- Investigators still poll often for single long jobs, or a run shows that the default wait delays work it should not.

## References

- ADR-0084 (ad-hoc jobs outside the case lock), ADR-0164 (generalized ad-hoc jobs)
- `docs/mcp/05-open-issues.md`「MCPのTasks拡張への対応」
