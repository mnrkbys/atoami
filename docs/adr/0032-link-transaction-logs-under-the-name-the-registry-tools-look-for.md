# ADR-0032: Link Transaction Logs Under the Name the Registry Tools Look For

- Status: Superseded by ADR-0107
- Date: 2026-09-26
- Scope: `docs/design/08-runner-contract.md`「トランザクションログの名前（RECmd・AmcacheParser）」, `docs/design/14-quality-and-ops.md`「warning code定義（レジストリ系Runner）」, `docs/design/10-normalized-schema.md`「registry_entries」, `artifact_processor/runners/registry/hive_state.py`

## Context

A registry hive copied from a running host is usually dirty: its newest changes are in `<hive>.LOG1` and `.LOG2`, not in the hive. RECmd and AmcacheParser replay those logs from the hive's own directory. When they do not find them, they skip the hive and still exit 0, writing nothing for it. The runners check for this before the tool starts (ADR-0015). A dirty hive without logs is reported as `W_REGISTRY_DIRTY_HIVE_NO_LOGS`, and an input of nothing else fails as `E_INPUT_DIRTY_HIVE_NO_LOGS`. That check matches log names ignoring case, as the tools do on Windows.

With EZ Tools running on Linux (ADR-0028), the two stopped agreeing. Both tools look for exactly `<hive file name>.LOG1` / `.LOG2`, and on Linux the file system compares that name case and all, the `LOG` part included. Windows names NTUSER.DAT's logs `ntuser.dat.LOG1` and `ntuser.dat.LOG2`. On the Windows 11 sample collection, RECmd on Linux reported "Registry hive is dirty and no transaction logs were found in the same directory! ... Aborting!!" for NTUSER.DAT and exited 0. The runner's check had counted the logs, so it raised no warning. The task completed without NTUSER.DAT's 1973 rows, which RECmd on Windows produces from the same files. AmcacheParser, built on the same hive library, aborts in the same way when `Amcache.hve`'s logs are spelled differently.

The user decided on 2026-09-26 how to fix this.

## Decision

**Outside Windows, when any transaction log in the input is spelled differently from the name the tools look for, the runner hands the tool a temporary directory of symbolic links in place of the input.** Each hive is linked under its own name, with subdirectories kept, and each log is linked beside it as `<hive file name>.LOG1` / `.LOG2`. The logs are found by the same case-insensitive lookup as the dirty-hive check, so the logs the check counts are exactly the logs the tool finds. The links are removed when the tool has run.

The stored `hive_path` is the hive's path in the artifact, not the link. RECmd's rows are mapped back from the link paths it reports. AmcacheParser's output does not name the hive, so nothing needs mapping. The raw output keeps what the tool wrote, link paths included.

On Windows nothing is linked: the file system already matches the names ignoring case, and creating symbolic links needs a privilege there. Nothing is linked either when every log already carries the tools' spelling; the input is handed over unchanged.

## Alternatives Considered

### A. Copy the logs, or the hive and its logs, under the right name

Rejected. The tools read the logs from the hive's own directory, and the artifact must not be written to. So a copy would have to go into a new directory together with the hive. The sample SOFTWARE hive is 134 MB with 58 MB of logs, and a copy duplicates evidence whose integrity the case records by hash. A link gives the tool the same bytes under the name it needs, and duplicates nothing.

### B. Only make the check match the tool, and warn

Rejected. If the check looked for logs case and all on Linux, the NTUSER.DAT above would be reported as `W_REGISTRY_DIRTY_HIVE_NO_LOGS`. The loss would then be visible, but it would still be a loss. The logs were collected, and a warning telling the operator to collect them would be wrong.

### C. Have the hive library match log names ignoring case

Not chosen. The fix belongs in EricZimmerman/Registry as well. The user decided not to report it for now, and the runner has to read the evidence that exists today. If the library changes, the links become unnecessary but remain harmless.

### D. Link on every run outside Windows

Rejected. It would take one code path instead of two. But it would put temporary link paths into the raw output of every Linux run, including the common case where every log is already named correctly and nothing needs fixing.

### E. Hard links

Rejected. The evidence usually sits on another file system than the temporary directory. On WSL it is under `/mnt/c`, and a hard link cannot cross file systems.

## Consequences

### Positive

- On Linux, dirty hives whose logs Windows spelled in lower case are read as they are on Windows. On the sample collection, NTUSER.DAT yields its 1973 rows again.
- The dirty-hive check and the tool agree on which logs exist, whatever the platform.
- The evidence is neither copied nor renamed.

### Negative

- On a linked run, the raw RECmd output names the temporary links rather than the artifact. A reader of `raw/recmd/` has to know that `hive_path` in the store is authoritative.
- A temporary directory where symbolic links cannot be created fails the task, rather than falling back to the input and losing the hive quietly.
- The rule depends on the tools' current naming: `<hive file name>` plus `.LOG1` / `.LOG2` in upper case, observed with RECmd and AmcacheParser 2026.5.0.

## Revisit When

The hive library matches log names ignoring case on every platform. The links could then be dropped. Or a tool starts looking for other log names, such as `.LOG` alone or a third log file.

## References

- [ADR-0015](0015-dirty-hive-detection.md)
- [ADR-0028](0028-run-ez-tools-on-linux-with-a-private-dotnet-runtime.md)
- `docs/design/08-runner-contract.md`「トランザクションログの名前（RECmd・AmcacheParser）」
- `docs/design/14-quality-and-ops.md`「warning code定義（レジストリ系Runner）」
- `docs/design/15-disk-image-extraction.md`「レジストリのトランザクションログ」
