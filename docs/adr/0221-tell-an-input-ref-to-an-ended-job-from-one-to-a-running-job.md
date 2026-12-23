# ADR-0221: Tell an `input_ref` to an Ended Job from One to a Running Job

- Status: Accepted
- Date: 2026-11-28
- Scope: `docs/mcp/03-error-model.md`, `docs/mcp/06-evidence-access.md`「入力の参照（`input_ref`）」, `docs/design/14-quality-and-ops.md`

## Context

An `input_ref` of the `adhoc` form to a job that is not `completed` is `E_ADHOC_REF_INVALID` with `details.reason: not_completed`, and the message says to wait for `completed` (ADR-0201). A job that is `failed`, `canceled` or `indeterminate` never becomes `completed`, so a caller can read the refusal as "still running" and wait. ADR-0220 split the same two cases for `get_adhoc_result` and left `input_ref` as it was.

## Decision

The user decided to separate them (2026-11-28).

1. `not_completed` is kept for a job that is `accepted` or `running`.
2. A job that is `failed`, `canceled` or `indeterminate` is the same `E_ADHOC_REF_INVALID` with the new reason `no_result`. The message says that the job ended without a result, to check it with `get_operation_status` (the state, and `error_code` where there is one: it is `null` for a canceled job), and to run the job again if its result is still needed. Both reasons apply only after the job has been confirmed as an analysis job of this case and host from its `job.json`; a job that cannot be read that way, such as one whose job directory is deleted, stays `not_found`, whatever `get_operation_status` says of it. So does a job with a `job.json` but no acceptance record, left by an acceptance that failed (`E_OPERATION_NOT_ACCEPTED`): `get_operation_status` does not know it, and it never completes.
3. With `no_result`, `details.state` holds the state, as `get_operation_status` reports it. The other reasons are unchanged. No error code is copied into `details`.

## Alternatives Considered

- **A separate error code, as in ADR-0220.** `E_ADHOC_REF_INVALID` is one code with a reason (ADR-0201, Decision 5), and `details.reason` is what a caller already branches on.
- **Only reword the `not_completed` message.** A caller that decides by the reason would still wait.

## Consequences

- A caller that treats `not_completed` as the only refusal for an unfinished job must also handle `no_result`. There is no compatibility layer.

## References

- [ADR-0201](0201-refer-to-a-result-value-as-a-file-tools-input-and-derive-from-extracted-files.md)
- [ADR-0220](0220-split-the-not-ready-result-code-and-widen-the-text-operators.md)
