# ADR-0118: Warn When the Host Has No .NET Runtime That Can Run EZ Tools

- Status: Accepted（警告の決定はADR-0211が置き換えた / the warning decision is superseded by ADR-0211）
- Date: 2026-10-30
- Scope: `docs/design/05-configuration.md`「EZ ToolsのLinuxでの実行」, `docs/design/11-entrypoints.md`「EZ Toolsの導入」「出力」, `docs/design/14-quality-and-ops.md` STL-061, `artifact_processor/tool_setup/handlers/eztools.py`

## Context

EZ Tools 2026.10 target .NET 10 (ADR-0105). On Linux, `setup-tools` installs a private runtime pinned by SHA-256 (ADR-0028). On Windows, the operator installs the runtime, and the design said that `setup-tools` neither installs it nor checks for it.

The operator did not get a clear message when the runtime was missing. The Windows steps run `RECmd.exe --sync` after the tools are placed. On a host without .NET 10, the .NET host inside `RECmd.exe` (the apphost) exits non-zero. `setup-tools` reported that exit as `E_SETUP_RECMD_SYNC_FAILED` and rolled back the files it had just verified. The operator had to read the host's output to learn that the cause was the runtime. A Windows host used before this change had only .NET 6, 8 and 9.

The apphost reports these cases with fixed exit codes (`src/native/corehost/error_codes.h`, `dotnet/runtime` `v10.0.14`):

- `0x80008083` (`CoreHostLibMissingFailure`): no .NET installation was found.
- `0x80008096` (`FrameworkMissingFailure`): .NET is installed but no compatible version of the framework is.

The second case was reproduced on 2026-10-30. A copy of `LECmd.exe` 2026.10 whose `runtimeconfig.json` asked for version 99.0.0 printed "You must install or update .NET to run this application", listed the installed frameworks and a download link, and exited with `0x80008096`. Run through WSL interop, the same exit is seen as 150, its low byte.

The user asked for `setup-tools` to check that the .NET runtime the host needs is installed, and to warn with the download location when it is not, on Linux as well as on Windows.

On Linux the runtime comes from the lock, and `setup-tools` checks its digest and its version. The runtime can still be the wrong one for the tools. When EZ Tools move to a new major version of .NET and the lock still pins the old runtime, `dotnet RECmd.dll` fails in the same way. That happened when the tools moved from .NET 9 to .NET 10 (ADR-0105). Linux exit codes are 8 bits, so the host's codes arrive as their low byte: 131 for `0x80008083` and 150 for `0x80008096`. Both were reproduced on 2026-10-30 with the private runtime, one by removing `host/fxr` and one by asking for version 99.0.0.

## Decision

**On Windows, read the exit of `RECmd.exe --sync` as the runtime check.** If the exit code is `0x80008083` or `0x80008096` (compared as a 32-bit value), `setup-tools` does not fail. It writes `W_SETUP_DOTNET_NOT_FOUND` to standard error, skips the sync, records the six `tools.*` keys, and reports `recmd_sync=false` in `details`. The warning names:

- the framework and version from `RECmd/RECmd.runtimeconfig.json`
- the download page, `https://dotnet.microsoft.com/download/dotnet/<major>.0`
- that running `setup-tools update --tool eztools` again after installing .NET syncs the batch files
- the host's own output

Any other non-zero exit still stops with `E_SETUP_RECMD_SYNC_FAILED`.

**On Linux, read the exit of `[dotnet, RECmd.dll, --sync]` the same way**, comparing the low byte: 131 or 150 gives the same warning, recording and `recmd_sync=false`. There is no download page to give, because the runtime comes from the lock. The warning names the required framework and the installed runtime version instead. It says to move `eztools.dotnet_releases_url` in `config/setup-tools.yaml` to that major version, run `setup-tools pin --tool eztools`, and then run `update`. It also includes the host's output.

On Windows the comparison stays on the full 32-bit value, so an exit of 150 there is still `E_SETUP_RECMD_SYNC_FAILED`.

## Alternatives Considered

### Fail with an error when the runtime is missing

`setup-tools` would stop and roll back. The placed files are verified and correct, and only the runtime is missing, which `setup-tools` does not manage on Windows. Rolling back would force a second download after .NET is installed. A warning keeps the work, and running `update` again then completes the batch sync. The user chose the warning.

### Probe the runtime separately, by listing installed frameworks or launching another tool

`dotnet --list-runtimes` needs `dotnet.exe` on `PATH`, which a runtime-only install does not guarantee. Reading `%ProgramFiles%\dotnet\shared` misses the other places the apphost searches (`DOTNET_ROOT`, the registered install location). Launching one more tool with `--version` answers the same question as the launch that already happens. The sync is a launch of an installed apphost, so its exit is the most faithful test, and it adds no extra process.

### Also turn the runner's failure into a dedicated error

During `run`, a missing runtime already surfaces as `E_TOOL_EXEC_FAILED` carrying the host's message, which names the missing framework and a download link. The user chose to check at setup only.

## Consequences

- A Windows host without .NET 10 gets the tools placed and recorded, a warning that says what to install and where, and no batch files until `update` runs again.
- A Linux lock whose runtime is older than the tools need gets the same outcome, with a warning that says to pin a newer runtime.
- On Linux, RECmd's own exit codes 131 and 150 would be read as a missing runtime. RECmd exits with 0 or 1 (ADR-0106), so this is accepted.
- `details` for `eztools` reports `recmd_sync=false` in that case, so the JSON on standard output shows that the sync did not happen.
- A `run` before .NET is installed fails the EZ Tools tasks with `E_TOOL_EXEC_FAILED`, as before.

## Revisit When

- The apphost changes the exit codes for a missing runtime.
- EZ Tools ship self-contained builds that carry their own runtime on Windows.

## References

- ADR-0028: Run EZ Tools on Linux with a Private .NET Runtime and Required ICU
- ADR-0105: Follow EZ Tools to .NET 10, and Pin the Unsigned Native Libraries by SHA-256
- `dotnet/runtime` `src/native/corehost/error_codes.h`, tag `v10.0.14`
- .NET 10.0 downloads, https://dotnet.microsoft.com/download/dotnet/10.0
