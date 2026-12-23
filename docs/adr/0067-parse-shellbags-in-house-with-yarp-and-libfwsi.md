# ADR-0067: Parse ShellBags In-House with yarp and libfwsi

- Status: Accepted
- Date: 2026-10-17
- Scope: `docs/design/03-data-model.md`, `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`「ハイブを自前で読むRunner（ShellBagRunner）」, `docs/design/10-normalized-schema.md`「shellbag_access」, `docs/design/14-quality-and-ops.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/registry/`

## Context

The user asked to add ShellBags, which no capability covered: `DFIRBatch.reb` has no `BagMRU` key, so `registry_entries` holds none of them. The first plan was SBECmd 2026.5.0, but running it on the Windows 10 sample (`UsrClass.dat`, 301 ShellBags) showed three problems.

- **It names its CSV after a user name it reads from the hive's path**, with the regular expression `users\(.+?)\` (EricZimmerman/Issues #233). That is not the owner of the hive. When the case directory is under `C:\Users\<analyst>\`, every CSV carries the analyst's name, and two hives that produce the same name are told apart only by a `0_` prefix. Hives collected file by file have no reliable path at all, so the name cannot identify the user.
- **`--json` never writes anything.** Alone it fails for every hive with `Value cannot be null. (Parameter 'path1')`. Together with `--csv` it writes the CSV and silently skips the JSON. Both exit with 0. Reported upstream as EricZimmerman/Issues #249.
- **Its source is closed** (Issues #223), so neither problem can be fixed by a pull request, and `FirstInteracted`/`LastInteracted` are values SBECmd derives by a rule that cannot be read.

The user chose to parse ShellBags in-house. That needs two things the project did not have: replaying a dirty hive's transaction logs, and decoding shell items.

- **Transaction logs.** `dissect.regf` reads a hive but does not replay logs. regipy (MIT) does, and on the sample its result matched SBECmd (294 ShellBags without the logs, 301 with them). Reading `regipy/recovery.py` showed that it applies every `HvLE` entry whatever its sequence number, never checks the entry hashes, applies the logs in the order the caller gives, and raises when a page lies past the hive's original size. Logs are reused, so stale entries from an earlier generation can follow the valid ones and would be written over newer pages. Reported upstream as mkorman90/regipy#352. yarp (GPL-3.0), written by the author of the format specification, chooses the log order from the logs' own sequence numbers, stops at a bad hash or sequence number, and grows the hive. On the sample it applied `LOG2` then `LOG1`, as SBECmd did, and gave 301 ShellBags.
- **Shell items.** `dissect.shellitem` decodes only LNK files; the ShellBags parser in `dissect.target` is internal to a plugin. libfwsi (`pyfwsi`, LGPL-3.0) decoded all 301 items of the sample (274 file entries, 11 users property views, 5 root folders, 5 volumes, 4 compressed folders, 1 control panel category, 1 control panel item), including the `0xBEEF0004` extension block that holds the long name, the creation and access times and the MFT reference. Its documentation states that the FAT times in shell items are UTC. libfwps (`pyfwps`) decodes the property stores of users property views.

## Decision

- **`ShellBagRunner` reads ShellBags in-house** into a new capability `shellbag_access`, from the existing `registry_hive` and `registry_dir`. SBECmd is not used.
- **yarp reads the hive and replays its logs; libfwsi and libfwps decode the shell items.** The runner walks the `BagMRU` tree itself. regipy's ShellBags plugin is not used, and no code is taken from it, from `dissect.target` or from SBECmd.
- **yarp is a dependency pinned to a commit of its GitHub repository** (1.0.33), because it is not on PyPI. `uv.lock` fixes the commit.
- **Logs are replayed in memory.** The evidence is never written. The input rule of ADR-0043 holds: a hive registered as a single file is read without logs, even if logs sit beside it.
- **A dirty hive without logs is still read**, with `W_REGISTRY_DIRTY_HIVE_NO_LOGS`. RECmd and AmcacheParser refuse such a hive, which is why `E_INPUT_DIRTY_HIVE_NO_LOGS` exists. The in-house reader can read the primary file, and what it holds is evidence, even if the newest changes are missing.
- **One row per `BagMRU` value, in one flat table** (pattern A). The shell item's own times (`created`, `modified`, `accessed`) are columns, as in `mft_entries`. The time axis is the last write time of the key that holds the value. Pattern B would turn the item times into `CREATE`/`MODIFY`/`ACCESS` events and leave no action for the key times.
- **Values are written as the hive holds them.** The runner does not compute `FirstInteracted`/`LastInteracted`, does not map GUIDs to folder names, and does not decide which hive belongs to which user (that is `metadata.user_map`, as for `registry_entries`).

## Alternatives Considered

- **SBECmd, one hive at a time.** Placing each hive and its logs in a temporary directory, as `RECmdRunner` already can, avoids the file naming problem. It leaves a closed tool whose JSON does not work and whose derived columns cannot be checked, and the user preferred to own the parser.
- **regipy for log replay.** Simpler to install (PyPI, MIT), but the replay can write stale or partial pages into the hive without any sign in the result.
- **Replay the logs in-house from the format specification.** Possible, and consistent with `$LogFile` and `$J`, but the replay rules are subtle and yarp already implements them. Revisit if yarp stops working on a supported Python.
- **regipy's ShellBags plugin.** It needs libfwsi anyway, drops the MFT reference, and writes paths with doubled separators (`C:\\\\Tools`).
- **`dissect.target`'s ShellBags plugin.** It is plugin-internal code with no stable interface and no log replay.

## Consequences

- The project gains three dependencies: yarp (GPL-3.0, from GitHub), `libfwsi-python` and `libfwps-python` (LGPL-3.0, wheels for Windows and Linux on x86_64 and arm64). All are compatible with the project's AGPL-3.0.
- ShellBags run the same way on Windows and Linux. No .NET runtime is involved.
- yarp has had no release since 2022. The registry format is stable, so this is acceptable, but a breaking change in Python could leave it without a fix.
- Hive selection does not depend on file names: every hive in the input is searched for the four `BagMRU` roots.

## Revisit When

- yarp no longer installs or runs on a Python version the project supports.
- regipy fixes the replay issues in #352, if a dependency on PyPI becomes preferable.
- libfwsi reports item types the runner does not name.

## References

- [ADR-0015](0015-dirty-hive-detection.md), [ADR-0043](0043-a-single-registry-hive-is-its-whole-input.md)
- EricZimmerman/Issues [#223](https://github.com/EricZimmerman/Issues/issues/223), [#233](https://github.com/EricZimmerman/Issues/issues/233), [#249](https://github.com/EricZimmerman/Issues/issues/249)
- mkorman90/regipy [#352](https://github.com/mkorman90/regipy/issues/352)
- [msuhanov/yarp](https://github.com/msuhanov/yarp), [libyal/libfwsi](https://github.com/libyal/libfwsi) (`documentation/Windows Shell Item format.asciidoc`), [libyal/libfwps](https://github.com/libyal/libfwps)
