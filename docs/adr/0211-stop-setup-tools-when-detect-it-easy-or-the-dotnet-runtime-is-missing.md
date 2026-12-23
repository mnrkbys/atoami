# ADR-0211: Stop `setup-tools` When Detect It Easy or the .NET Runtime Is Missing

- Status: Accepted
- Date: 2026-11-26
- Scope: `docs/design/05-configuration.md`「ホストのOSパッケージ」「EZ ToolsのLinuxでの実行」, `docs/design/11-entrypoints.md`「EZ Toolsの導入」「Detect It Easyの導入」「`setup-tools update-rules`」「部分失敗」, `docs/design/14-quality-and-ops.md` STL-061, STL-068, FTL-014, `artifact_processor/tool_setup/handlers/die.py`, `artifact_processor/tool_setup/handlers/eztools.py`, `artifact_processor/tool_setup/update_rules.py`

## Context

Three conditions made `setup-tools` warn and succeed although the tool concerned would not work:

- ADR-0118: the .NET runtime is missing or too old for EZ Tools (`RECmd --sync` exits with the host's `0x80008083`/`0x80008096`, or 131/150 on Linux). `setup-tools` kept the placed files, recorded the `tools.*` keys, skipped the batch sync and reported `recmd_sync=false`. ADR-0118 rejected stopping because it would force a second download once .NET is installed.
- ADR-0169, decision 10: on Linux, `diec` is not on `PATH` (`W_SETUP_DIE_NOT_FOUND`) or does not run, for lack of Qt5 (`W_SETUP_DIE_NOT_RUNNABLE`). `setup-tools` succeeded and left `tools.die` unchanged.

ADR-0210 made a missing `libusb-1.0` stop `setup-tools` with `E_SETUP_LIBUSB_NOT_FOUND`, as `E_SETUP_ICU_NOT_FOUND` (ADR-0028) already does, because the tool does not work as expected without the package. The user then decided that the same rule holds for these three: a missing required package or runtime stops `setup-tools` with an `E_SETUP_*` error. This ADR supersedes the warning decisions of ADR-0118 and of decision 10 of ADR-0169. The rest of both ADRs stands (the exit-code reading of ADR-0118, the lookup of `diec` on `PATH` and the Windows install of ADR-0169).

## Decision

1. **`W_SETUP_DOTNET_NOT_FOUND` becomes `E_SETUP_DOTNET_NOT_FOUND`, on Windows and Linux.** The detection is unchanged: the .NET host's exit from `RECmd --sync` (`0x80008083`/`0x80008096` compared as 32 bits on Windows; 131/150 on Linux). The message keeps its content (the required framework and version, the download page on Windows, the installed runtime and the `pin` instruction on Linux, the host's output). It now ends with the command to run again, `setup-tools install --tool eztools` or `update`, instead of promising a later sync.
2. **The error is handled as `E_SETUP_RECMD_SYNC_FAILED` is.** The tool's commit boundary applies (design ch. 11「冪等性と安全性」): the placed root and `config/tools.yaml` return to what they were before the run, and a first installation leaves nothing. The cost ADR-0118 named, downloading again once .NET is installed, is accepted. `setup-tools update-rules` raises the same error and leaves `BatchExamples/` as it was. Because a successful run always synced, `recmd_sync` leaves `details` of `install`, `update` and `update-rules`.
3. **`W_SETUP_DIE_NOT_FOUND` and `W_SETUP_DIE_NOT_RUNNABLE` become `E_SETUP_DIE_NOT_FOUND` and `E_SETUP_DIE_NOT_RUNNABLE`.** On Linux nothing is fetched or placed, so there is nothing to roll back; `tools.die` is not written, and a value written by hand stays. The messages keep their content (where to get Detect It Easy; the head of the `diec --version` output and the package `libqt5script5`). Windows is unchanged: its install already fails with `E_SETUP_INSTALL_FAILED` when `diec.exe` does not start.
4. **A missing Detect It Easy is one of the OS requirements checked before anything is fetched (ADR-0210, decision 7).** `install --all` on a Linux host lists a missing `diec` together with the other missing packages and installs nothing. Failures that only appear after placement (the .NET exit codes, `--version`) keep the rule that already exists: the tools run in the fixed order, the first such failure stops the run, the tools before it stay installed and recorded, and the tools after it are not run. An operator who does not want Detect It Easy names the tools with `--tool`.
5. **The error codes are not new to the code tables.** `setup-tools` errors are free-form `E_SETUP_*` prefixes of the message (as `E_SETUP_ICU_NOT_FOUND`); no table lists them.

## Alternatives Considered

- **Keep the warnings for Detect It Easy and .NET and stop only for libusb.** The state after ADR-0210. Rejected by the user: the rule is simpler when a missing required package always stops `setup-tools`.
- **Stop for .NET but keep the placed files, recording nothing.** Rejected: it would leave files that no `tools.*` key names and that the next run replaces anyway; the commit boundary already gives one answer for every `E_SETUP_*` stop.
- **Check for .NET before fetching, as ICU is checked.** Rejected again for the reasons of ADR-0118: a probe misses the places the apphost searches, and the sync is the most faithful test.
- **Make Detect It Easy optional in `--all`.** Rejected: a special case in the order and the stop rule for one tool.

## Consequences

- `install --all` and `update --all` on Linux need Detect It Easy installed as an OS package, or the operator names tools; a missing one is listed with every other missing package and nothing is installed.
- A Windows host without .NET 10 no longer gets EZ Tools placed; it gets an error, and installs the runtime before running `install` again.
- The JSON on standard output no longer carries `recmd_sync` for `eztools`.
- ADR-0118 and ADR-0169 keep their bodies; the warning parts are read as superseded by this ADR.

## Revisit When

- Detect It Easy ships a self-contained Linux build.
- A tool's absence should again be survivable by one command (an `--allow-missing`-style option).

## References

- ADR-0028, ADR-0118, ADR-0132, ADR-0169, ADR-0210
