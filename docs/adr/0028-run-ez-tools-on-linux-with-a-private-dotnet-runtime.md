# ADR-0028: Run EZ Tools on Linux with a Private .NET Runtime and Required ICU

- Status: Accepted
- Date: 2026-09-25
- Scope: `docs/design/05-configuration.md`「EZ ToolsのLinuxでの実行」「run時のtools必須条件」, `docs/design/08-runner-contract.md`「外部ツールの起動」, `docs/design/11-entrypoints.md`「EZ ToolsのLinuxでの導入」, `config/setup-tools.yaml`, `config/tools.yaml`

## Context

Five runners drive EZ Tools: RECmd, LECmd, JLECmd, MFTECmd and AmcacheParser. `setup-tools` installed them only on Windows, through the `Get-ZimmermanTools` PowerShell script, and failed with `E_SETUP_NOT_IMPLEMENTED` elsewhere.

The tools' `net9` distribution is framework-dependent. Each `https://download.ericzimmermanstools.com/net9/<Tool>.zip` holds `<Tool>.dll`, a Windows `<Tool>.exe` launcher and a `runtimeconfig.json` naming `Microsoft.NETCore.App` 9.0. On Linux all five start with `dotnet <Tool>.dll` on a .NET 9 runtime. PECmd is the exception. It decompresses Windows 10 and later Prefetch through `ntdll.dll`, so it does not run on Linux under any runtime.

Two questions follow. The first is where the runtime and its native dependency come from. .NET needs ICU (`libicu`) unless globalization is switched off. The second is how `config/tools.yaml`, which holds one path per tool key, describes a tool that is started as `dotnet <dll>`.

## Decision

**`setup-tools` installs a private .NET 9 runtime as part of the Linux `eztools` install.** It runs Microsoft's `dotnet-install.sh` with `--channel 9.0 --runtime dotnet` into `<tools_root>/eztools/dotnet/`, without `sudo`. The runtime lives inside the `eztools` self-managed root, so it is guarded, and rolled back, together with the tools it serves.

**ICU is required and left to the operator's package manager.** Before anything is downloaded, `setup-tools` checks that `libicuuc` is visible to the dynamic linker. If it is not, it stops with `E_SETUP_ICU_NOT_FOUND` and names the package to install (`libicu78` on Ubuntu 26.04). It never falls back to ICU-less mode.

**`tools.<key>` holds the `.dll`, and a new key `tools.dotnet` holds the runtime.** A tool path ending in `.dll` is launched as `[tools.dotnet, <dll>, args...]`. `runners/tool_exec.py` applies this rule for every runner. `tools.dotnet` is required only when a runnable runner's tool path is a `.dll`, and its absence fails `run` up front with `E_CONFIG_TOOL_DOTNET_REQUIRED`.

On Linux the five tools are downloaded directly from `<download_base_url><Tool>.zip` in Python. PowerShell is not used. PECmd is neither downloaded nor recorded. Windows keeps `Get-ZimmermanTools` unchanged.

## Alternatives Considered

### A. The distribution's .NET 10 with `DOTNET_ROLL_FORWARD=Major`

Rejected. Ubuntu packages a current .NET, and setting `DOTNET_ROLL_FORWARD=Major` would let the `net9` tools start on it without a private runtime. But the tools would then run on a major version their author did not build or test against. Behavior changes between major versions arrive silently, and forensic output that differs from what the same tool produces on Windows is exactly the failure this pipeline cannot detect afterwards. The distribution package also needs `sudo`, which `setup-tools` does not use, and its version follows the distribution, not the tools. The private runtime is pinned to the tools' own channel, `9.0`.

### B. The distribution's .NET 9 package

Rejected for the same installation reasons. It needs `sudo`, and whether a 9.0 runtime is packaged at all depends on the distribution and its release.

### C. ICU-less mode (`DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1`)

Rejected. It removes the only native dependency, and was needed to start the tools on a host without `libicu`. But invariant mode replaces culture data with invariant behavior for casing, comparison and formatting. Nothing then reports that the tool ran in a mode Windows never uses, so any difference in its output would pass as a genuine observation. A missing library is an installation problem with a one-line fix. Turning it into a silent behavioral switch trades a visible error for an invisible one.

### D. Generate a launcher script per tool and record its path

Rejected. A script such as `RECmd` containing `exec <dotnet> RECmd.dll "$@"` would keep one executable per `tools.<key>` and need no launch rule in `tool_exec`. But it is a generated file with its own lifecycle inside the tool root, and it bakes in the runtime's absolute path. A moved or removed runtime would surface only when a task runs, as a failure inside the script. `run` would lose the up-front `E_CONFIG_TOOL_DOTNET_REQUIRED` check, because the runtime would no longer appear in `tools.yaml` at all. The explicit `tools.dotnet` key keeps the dependency visible and checkable before a case is locked.

### E. Write `dotnet <dll>` as the value of `tools.<key>`

Rejected. `tools.*` values are paths, and every tool is launched from an argv list, never a shell string (`docs/design/08-runner-contract.md`). A command line in the value would need splitting and quoting rules of its own.

## Consequences

### Positive

- The five EZ Tools runners work on Linux with no change to their code. The launch rule lives in one place.
- `setup-tools` needs no root privileges. The runtime, the tools and their recorded paths share one commit boundary and roll back together.
- A missing ICU, or a missing `tools.dotnet`, is reported before any work starts, with the fix named.

### Negative

- `<tools_root>/eztools/` carries a full .NET runtime, and each install or update copies it aside while running (the self-managed root's guard).
- The operator must install `libicu` separately. The package name differs across distributions and releases, so the error can only name the Ubuntu 26.04 package and say how to find the others.
- The runtime is pinned to the `9.0` channel that the `net9` distribution targets. When EZ Tools moves to a newer framework, `download_base_url` and `dotnet_channel` in `config/setup-tools.yaml` must move together.
- The runtime this pins, .NET 9, reaches its end of support on 2026-11-10. After that date the tools run on a runtime that receives no security fixes. As long as EZ Tools distributes only a `net9` build, there is no other runtime to choose: `dotnet-install.sh --channel 9.0` still installs the last 9.0 patch after the end of support.

## Revisit When

EZ Tools starts distributing a `net10` or later build. `download_base_url` and `dotnet_channel` in `config/setup-tools.yaml` then move together, and the tools are checked again on the new runtime. Once .NET 9's end of support on 2026-11-10 has passed, that move should happen as soon as such a build exists. Or EZ Tools ships self-contained Linux builds, which would remove the runtime entirely.

## References

- `docs/design/05-configuration.md`「ツール実行パス」「EZ ToolsのLinuxでの実行」「run時のtools必須条件」
- `docs/design/08-runner-contract.md`「外部ツールの起動」
- `docs/design/11-entrypoints.md`「配置とバージョン」「EZ ToolsのLinuxでの導入」「冪等性と安全性」「出力」
- `docs/design/14-quality-and-ops.md` STL-015–STL-019
- .NET release metadata, https://builds.dotnet.microsoft.com/dotnet/release-metadata/releases-index.json (checked 2026-09-25: 9.0 is `sts` in `maintenance` with eol-date 2026-11-10 and latest runtime 9.0.20; 10.0 is `lts` with eol-date 2028-11-14)
- EZ Tools distribution list, https://tools.ericzimmermanstools.com (checked 2026-09-25: `net9/` builds and .NET Framework 4 builds only; no `net10` build)
