# ADR-0114: Stop Tracking `config/tools.yaml`

- Status: Accepted
- Date: 2026-10-29
- Scope: `docs/design/05-configuration.md`「ツール実行パス」, `docs/design/02-architecture.md`, `docs/design/11-entrypoints.md`「`setup-tools`仕様」, `docs/design/14-quality-and-ops.md` STL-060, `.gitignore`, `config/tools.yaml`, `tests/test_config.py`

## Context

`config/tools.yaml` records where each external tool lives on this machine. `setup-tools install` and `update` write it. The repository tracked a copy with Windows paths as an example, and a test required that copy to name exactly the keys of the enabled runners.

Development happens mostly on WSL2 Ubuntu, where `setup-tools` writes Linux paths into the same file. That left a permanent local modification, which cost the team on 2026-10-29:

- Every `verify full` had to stash the local file and restore it, because the shipped-keys test fails on a Linux copy (it has `dotnet`, lacks `pecmd` and may lack `pstrings`). While a stash was in place, an analysis run read the Windows copy and failed to start a `.exe`.
- An implementer committed the local file with `git add config`. The reviewer caught it, and the branch history had to be rewritten.
- The tracked copy had gone stale (Hayabusa 3.9.0, evtx_dump 0.11.2, EZ Tools `net9/`) because nothing reads it, and needed a fix of its own the same day.

Chapter 5 already carries an authoritative example of the file, and a test checks that the example covers the keys of every enabled runner.

## Decision

**`config/tools.yaml` is no longer tracked.** It is listed in `.gitignore` and removed from the index. Each machine's copy is written by `setup-tools install` or `update`, which creates the file when it is missing. Chapter 5's example is the reference for anyone writing it by hand, and it keeps its key-coverage test. The test that checked the shipped copy goes.

## Alternatives Considered

### Track the Linux version instead

Proposed by the user, and considered. It would remove the diff on WSL2, but move it to every Windows check. It would also produce a diff after each `setup-tools update`, inviting commits of machine paths. The shipped-keys test would still fail, because a Linux setup records `dotnet` and no `pecmd`. The user chose to stop tracking the file.

### Keep the Windows example and teach everyone to stash

This is the arrangement that caused the problems above.

## Consequences

- A fresh clone has no `config/tools.yaml`. Until `setup-tools install` has run, which a fresh clone needs anyway to have any tools, `run` stops with the existing `E_CONFIG_FILE_NOT_FOUND`. Its message now points to `setup-tools install`. A file that exists but lacks a key still fails with the per-tool required errors.
- Machine paths cannot be committed by accident, and `verify full` needs no stash.
- Pulling the change into an existing clone removes the file from the working tree if it was unmodified, and refuses the pull if it was modified. Either way the local copy is backed up before the pull and put back afterwards, where it stays as an ignored file. Running `setup-tools install` again recreates it.

## Revisit When

- A tool path becomes the same on every machine, which would make a tracked default meaningful again.

## References

- ADR-0045: Pin setup-tools Artifacts by Version and SHA-256
