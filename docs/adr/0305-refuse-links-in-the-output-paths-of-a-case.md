# Refuse Links in the Output Paths of a Case

- Status: Accepted
- Date: 2026-12-31
- Scope: scheduler, extraction, ad-hoc jobs, deletion

## Context

`run` and `reanalyze` build each output directory as `case_dir/<host>/<artifact>` and do not check it. In a throwaway case, a symbolic link at the host, artifact or capability directory made both commands write `normalized.sqlite` and `_meta.json` to the link target and exit 0 without a warning. A link at `raw` made the clean-up before a run delete a directory outside the case. A case folder received from someone else can hold such links.

## Decision

- Before the first write or delete of a run, one function checks every element below the case directory: the host, the artifact and everything under its output directory. Any symbolic link or junction fails the tasks of that artifact with `E_CASE_SCHEMA_INVALID`, and nothing under it is written or removed.
- Links that stay inside the case are refused too: they make one host's results overwrite another's.
- The case directory and what is above it may be links.
- Extraction, extracted-file pruning, dump registration, ad-hoc jobs, artifact or host deletion, and the opening of the lock, log and record files in the case root call the same function.

## Alternatives Considered

- Resolve the path and require it to stay inside the case: allows the overwrite of another host's results.
- Check at each write: many places, and one that is missed stays open.
- Open every file with `O_NOFOLLOW`: does not cover the external tools, which write by path.

## Consequences

- A case that uses a link for some of its folders, for example to keep them on another disk, no longer runs. Moving the whole case and linking to it still works.
- Every run walks the output directories of the artifacts in scope.
- Not covered: a swap between the check and the write, hard links and bind mounts.
- The 19 analyzed cases at hand, with Volatility, MemProcFS and ad-hoc outputs, hold no link below their case directories.

## Revisit When

- A supported tool creates links in its output.
- A need to place part of a case on another volume appears.

## References

- `docs/design/07-job-scheduler.md`「出力先の検査」
