# ADR-0186: Report a Host Out of Memory as `E_RESOURCE_EXHAUSTED`, Not as Unreadable Evidence

- Status: Accepted
- Date: 2026-11-19
- Scope: `docs/mcp/03-error-model.md`「資源」「証拠参照系」, `docs/design/14-quality-and-ops.md` 14.2, `docs/design/03-data-model.md`「保存済みアーティファクトの完全性再検証」, `artifact_processor/core/failure.py`, `artifact_processor/core/integrity.py`, `artifact_processor/mcp/evidence_target.py`

## Context

In the GUIDE-006 run IR01 (2026-11-18) two `windows.vadinfo.VadInfo` derivations ended `E_EVIDENCE_UNREADABLE` ("Cannot allocate memory") before Volatility started, while the worker verified the 4 GB memory image. The host was short of memory (other jobs were running). The same requests, sent again two minutes later, succeeded with matching hashes: the evidence was fine.

Two things made it happen. First, when the artifact has no trusted integrity table (here its directory was reached through a link, which ADR-0041 does not trust), `verify_files` hashed the whole artifact and then hashed each used file again, reading the 4 GB image twice. Second, `unreadable_as_failure` and `read_checked` turn every `OSError` except a full disk (ADR-0089) into `E_EVIDENCE_UNREADABLE` (ADR-0115, ADR-0109), a code that says the evidence cannot be read.

## Decision

1. **The whole-artifact walk gives the files' hashes too.** Without a trusted table, `verify_files` measures each file's hash while it hashes the artifact and does not read a file again. A file the walk did not name (reached through a link) is read as before.
2. **A host out of memory is `E_RESOURCE_EXHAUSTED`.** `ENOMEM` and Python's `MemoryError`, found anywhere in the exception chain, are reported as the new code `E_RESOURCE_EXHAUSTED`, listed beside `E_DISK_FULL` under 「資源」. `read_checked` passes them on as they are, as it does a full disk, and the evidence reads (`unreadable_as_failure`, the existence and lookup checks) answer them with the new code. `details` is `{"resource": "memory", "artifact_id", "reason"}`; the `message` says that the evidence is unchanged and that the same call can be sent again once other work on the host has finished. No server path appears in either.
3. **Worker finish records use the same code.** An ad-hoc job that ends this way records `E_RESOURCE_EXHAUSTED` with the same text; whoever reads the status knows the job can be submitted again. The MCP contract keeps no `retryable` field (03章); the message and `details.resource` say it.
4. **The analysis pipeline treats the category `RESOURCE` as retryable.** A task that ended for want of memory is re-submitted by a normal re-run (14.2), unlike `E_DISK_FULL`, which stays until someone frees space.
5. **Other errors are unchanged.** Only `ENOMEM` and `MemoryError` are in scope. `ENOBUFS` is a socket resource, and a regular file's `read` does not return `EAGAIN`; `EMFILE` and `ENFILE` cannot arise while one file is open at a time. A limit on how many jobs the host runs at once is not added.

## Alternatives Considered

- **A. Let `ENOMEM` pass through like a full disk and end `E_INTERNAL`.** The smallest change. Rejected: `E_INTERNAL` says the server has a defect, and that the call can be repeated would live only in a message.
- **B. A new `E_RESOURCE_EXHAUSTED` (chosen).** The code says what happened and that nothing about the evidence caused it, and sits with `E_DISK_FULL`.
- **C. Keep `E_EVIDENCE_UNREADABLE` and add `details.transient: true`.** Rejected: the code would still mean "the evidence cannot be read" for a failure that is not the evidence's, and a client would have to look inside `details` to tell the two apart.
- **A host-wide concurrency limit** so that the host does not run short. Rejected for now: it limits jobs the user may want to run together, and the read twice is the part this fixes.

## Consequences

- A 4 GB image is read once per job when there is no table, which halves the memory pressure and the time of the check.
- A transient memory shortage no longer reads as damaged evidence; the caller is told to send the call again.
- A client that handled only `E_EVIDENCE_UNREADABLE` for a read that failed for want of memory now sees `E_RESOURCE_EXHAUSTED`.

## Revisit When

- Another transient host failure (`EMFILE`, a stalled network share) is found to arrive as `E_EVIDENCE_UNREADABLE`.
- Jobs are found to run the host out of memory often enough that a limit on how much runs at once is wanted.

## References

- ADR-0041, ADR-0089, ADR-0109, ADR-0115
- `docs/mcp/03-error-model.md`「資源」, `docs/design/14-quality-and-ops.md` 14.2
