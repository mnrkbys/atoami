# ADR-0115: Answer Unreadable Evidence over MCP with `E_EVIDENCE_UNREADABLE`

- Status: Accepted
- Date: 2026-10-30
- Scope: `docs/mcp/03-error-model.md`, `docs/mcp/06-evidence-access.md`「対象範囲とパス閉包」「失敗した参照の記録」「エラーコード」, `docs/design/03-data-model.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.33, `artifact_processor/mcp/`

## Context

ADR-0109 made the CLI reject an artifact it cannot read with `E_INPUT_UNREADABLE`, and left MCP evidence reads open in chapter 12.

This was probed on 2026-10-30. An `lnk_dir` artifact was registered with three files, then one file (`b.txt`) and one subdirectory (`sub`) lost read permission. The MCP tools answered as follows:

| Call | Answer |
| --- | --- |
| `list_evidence_files` | `E_INTERNAL` |
| `read_evidence_file` on the readable `a.txt` | `E_INTERNAL` |
| `read_evidence_file` on `b.txt` | `E_INTERNAL` |
| `read_evidence_file` on `sub/c.txt` | `E_EVIDENCE_NOT_FOUND` |
| `search_evidence` | `E_INTERNAL` |

The causes:

- The listing reads the head of each file to classify it.
- Before a read, the integrity check compares the directory listing with the integrity table (ADR-0041). The walk skips the unreadable directory, so the listing no longer matches. The check then falls back to hashing the whole artifact and fails on the unreadable file. That is why reading the readable `a.txt` failed too.
- The existence check reports a path under an unreadable directory as missing.

A client could not tell what was wrong, and in one case it was told that evidence did not exist.

## Decision

**MCP answers unreadable evidence with a new code, `E_EVIDENCE_UNREADABLE`.** It covers a file that cannot be opened or read and a directory that cannot be listed, whether the cause is permission, a lock or an I/O error. `details` carries `artifact_id`, the artifact-relative `path` and the OS `reason`. The code is never folded into `E_INTERNAL` or `E_EVIDENCE_NOT_FOUND`.

- A path under a directory that cannot be listed is answered as unreadable, naming that directory.
- The code is returned when an operation actually needs something it cannot read, and the integrity check before a read is part of the operation. With a trusted integrity table and every directory listable, only the requested file is verified, as ADR-0041 says, and an unrelated unreadable file does not affect the request. Without a table, or when an unlistable directory makes the listing differ from the table, the check falls back to the whole artifact. If it then meets unreadable evidence, the request fails even for a readable file, because evidence that cannot be verified is not returned.
- It applies to `list_evidence_files`, `read_evidence_file`, `search_evidence`, `query_registry_adhoc` and the input check of ad-hoc Volatility jobs. The tool stops at the first unreadable item, and reports no partial result.
- The access log records the code with `result_status=error` and `failure_phase=read_failed`.

## Alternatives Considered

### Return what can be read and flag the rest

Rejected. The integrity check cannot pass when part of the artifact cannot be read, and the project does not return evidence it cannot verify (ADR-0002). A partial listing or search would also look complete to a client that does not check for the flag.

### Reuse the CLI's `E_INPUT_UNREADABLE`

Rejected. `E_INPUT_HASH_MISMATCH` is shared between the CLI and MCP because it means the same fact on both sides. The MCP evidence codes, however, form their own `E_EVIDENCE_*` family, which clients branch on. A reader of the MCP error model looks for evidence failures there.

### Keep `E_INTERNAL`

Rejected. The cause is a condition of the evidence that the operator can fix, not a server fault. It also tells the client nothing.

## Consequences

- A request that needs unreadable evidence, directly or through a whole-artifact integrity check, fails with a code that names it. Before, it failed with `E_INTERNAL` or reported the file as missing. A per-file check under a trusted table is unchanged, so an unrelated unreadable file does not block it. (The probe above made a subdirectory unlistable too, which is why even `a.txt` failed there.)
- Clients get one more evidence error code to handle.
- The CLI (`E_INPUT_UNREADABLE`) and MCP (`E_EVIDENCE_UNREADABLE`) now treat unreadable evidence the same way under their own code families.

## Revisit When

- Investigators need partial access to an artifact whose integrity cannot be fully checked.

## References

- ADR-0002: Artifact Integrity Verification Timing
- ADR-0041: Narrow Evidence-Read Verification to the File Read
- ADR-0109: Reject Evidence That Cannot Be Read with `E_INPUT_UNREADABLE`
