# ADR-0109: Reject Evidence That Cannot Be Read with `E_INPUT_UNREADABLE`

- Status: Accepted
- Date: 2026-10-29
- Scope: `docs/design/03-data-model.md`「保存済みアーティファクトの完全性再検証」, `docs/design/04-case-artifact-management.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.29, `artifact_processor/core/`

## Context

An artifact's sha256 is computed when it is registered (`add-artifact`, `replace-artifact`) and again before an operation consumes it (`run`, `reanalyze`, `extract`; ADR-0002). Both walk the artifact and read every file.

Two failures were found on 2026-10-29:

- **A file without read permission.** `add-artifact` and `run` both ended with a Python traceback, `PermissionError: [Errno 13] Permission denied: …`, and exit code 1, with no error code. The CLI handles `FileNotFoundError`, `RuntimeError`, `TypeError` and `ValueError`. Of `OSError`, it handles only a full disk (ADR-0089, decision 6, which left other `OSError`s as they were). A file held open by another process on Windows, or an I/O error, takes the same path.
- **A subdirectory without read permission.** `add-artifact` succeeded with exit code 0. The directory walk (`Path.rglob`) skips a directory it cannot list, so the recorded sha256 left out everything inside it. Once the directory became readable, the next `run` would have stopped with `E_INPUT_HASH_MISMATCH`, which reads as tampering.

The 2026.10 EZ Tools now exit with code 1 on unreadable input (ADR-0106). That was found while testing them, but these failures are in the project's own hashing, which runs before any tool.

## Decision

**A file that cannot be read, or a directory that cannot be listed, during the sha256 computation is rejected with the new code `E_INPUT_UNREADABLE`.** The message names the path and the reason the OS gave. This holds for registration, replacement and re-verification alike.

- The walk does not skip a directory it cannot list.
- `run`, `reanalyze` and `extract` stop before any task or extraction starts, as they do on `E_INPUT_HASH_MISMATCH`. Registration and replacement leave `case.yaml` unchanged.
- A full disk stays `E_DISK_FULL`.

MCP evidence reads are outside this decision (chapter 12).

## Alternatives Considered

### Report it as `E_INPUT_HASH_MISMATCH`

Rejected by the user. A file that cannot be read cannot be checked, so a mismatch is defensible in a narrow sense. But it would tell an investigator that the evidence changed when only a permission or a lock is in the way. The remedy differs: fix the access and rerun, rather than look for tampering.

### Use `E_PERMISSION_DENIED` from the `SYSTEM` category

Not chosen. Chapter 14 lists it as an example code, but nothing uses it. The failure is about the input, and it also covers locks and I/O errors, not only permissions. `INPUT` is where `E_INPUT_NOT_FOUND` and `E_INPUT_HASH_MISMATCH` already live.

## Consequences

- An artifact registered with an unreadable subdirectory is no longer accepted with a hash that leaves its contents out.
- Artifacts registered before this change with such a hash still carry it. Re-verification now stops at the unreadable directory with `E_INPUT_UNREADABLE`. Once the directory is readable, it stops with `E_INPUT_HASH_MISMATCH`, and `replace-artifact` re-registers the artifact.

## Revisit When

- MCP evidence reads get their own handling of unreadable files (chapter 12).

## References

- ADR-0002: Artifact Integrity Verification Timing
- ADR-0041: Narrow Evidence-Read Verification to the File Read
- ADR-0089: Report a Full Disk as `E_DISK_FULL`, and Stop the Run When It Fills or Its State Cannot Be Written
- ADR-0106: Read the Output of a Directory-Walking EZ Tool That Exits with Code 1
