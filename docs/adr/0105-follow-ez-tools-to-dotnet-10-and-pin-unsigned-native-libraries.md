# ADR-0105: Follow EZ Tools to .NET 10, and Pin the Unsigned Native Libraries by SHA-256

- Status: Accepted
- Date: 2026-10-29
- Scope: `docs/design/05-configuration.md`「EZ ToolsのLinuxでの実行」「setup-tools.lock.yaml」「EZ Toolsの署名検証」, `docs/design/08-runner-contract.md`「.NETツールのカルチャ」, `docs/design/11-entrypoints.md`「EZ Toolsの導入」「`setup-tools pin`」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` STL-035, STL-047–STL-054, `config/setup-tools.yaml`, `config/setup-tools.lock.yaml`, `artifact_processor/tool_setup/`

## Context

The EZ Tools 2026.10 release moved every tool to .NET 10 (LTS, supported until 2028-11-14). The archives are now published at `https://download.ericzimmermanstools.com/net/<Tool>.zip`, and the `net9/` URLs that `config/setup-tools.lock.yaml` pinned return 404 (checked 2026-10-28). `setup-tools install` and `update` cannot run until the lock moves. .NET 9 itself reaches its end of support on 2026-11-10. Chapter 12 had recorded the move as waiting on the vendor, and ADR-0028 named a newer framework build as the point to move `download_base_url` and the runtime channel together.

The new archives were fetched and checked on 2026-10-29:

- Each `<Tool>.runtimeconfig.json` targets `net10.0`. The tools run on the .NET 10.0.14 runtime on Linux, PECmd included (it now decompresses Windows 10+ Prefetch itself).
- Of the 83 `.exe` and `.dll` files in the six archives, 82 pass the Authenticode check of ADR-0046. The exception is `AmcacheParser/e_sqlite3.dll`, which has no signature. AmcacheParser now reads the Windows 11 26H1 `Inventory*.db` databases and bundles SQLite's native library for three platforms: `e_sqlite3.dll`, `libe_sqlite3.so` (Linux x64) and `libe_sqlite3.dylib`. The three are byte-identical to the `runtimes/{win-x64,linux-x64,osx-arm64}/native/` files of the NuGet package `SQLitePCLRaw.lib.e_sqlite3` 3.53.3 (the same files as `SourceGear.sqlite3` 3.53.3), which Microsoft.Data.Sqlite 10.0.13, embedded in `AmcacheParser.dll`, loads.
- Under the rules of ADR-0046, `setup-tools` would reject `AmcacheParser.zip` because of the unsigned `.dll`. It would also place `libe_sqlite3.so` and `libe_sqlite3.dylib` without any check, because only `.exe` and `.dll` were treated as code.
- .NET 10's `releases.json` lists two tarballs for each Linux rid, `dotnet-apphost-pack-…` and `dotnet-runtime-…`. `pin` picked a tarball by rid alone, which was safe for 9.0 only because 9.0 had no apphost pack tarball. Chapter 12 had recorded this.
- `runners/regional_format.py` reproduces .NET's calendar lookup for the Windows regional-format check (ADR-0033) from four files under `src/libraries/System.Private.CoreLib/src/System/Globalization/`. Between tags `v9.0.20` and `v10.0.14`, three are identical. In `CultureInfo.cs` one line changed, the culture-name table insert (`nameTable[name] = result` became `nameTable.TryAdd(name, result)`), which the lookup does not depend on.

## Decision

**Move to the `net/` distribution and the .NET 10 runtime channel.** `download_base_url` becomes `https://download.ericzimmermanstools.com/net/` and `dotnet_releases_url` the 10.0 `releases.json`. The tools are installed under `<tools_root>/eztools/net/`, a directory named after the distribution's path segment as `net9/` was. Windows users install the .NET 10 runtime themselves, as before. `pin` picks the runtime tarball by its name, `dotnet-runtime-linux-<x64|arm64>.tar.gz`, and fails if there is not exactly one.

**Keep the regional-format check as it is, citing .NET 10.0.14.** The reproduced members did not change.

**Pin unsigned native code by SHA-256 in the lock.** Code is every file with the suffix `.exe`, `.dll`, `.so` or `.dylib`. `.exe` and `.dll` are verified by signature as before. An unsigned `.dll`, and every `.so` and `.dylib` (which cannot carry an Authenticode signature), is accepted only if its SHA-256 matches the `unsigned_files` map of that `<Tool>.zip` in `config/setup-tools.lock.yaml` (archive-relative path to SHA-256). `pin` computes and writes the map, and leaves it out for archives without unsigned code. A pin never stands in for:

- a signature that is present but fails (bad digest, another signer, an unaccepted chain or timestamp)
- `<Tool>.exe` or `<Tool>.dll` itself
- a mismatch between the map and the unsigned code the archive actually holds. An unlisted unsigned file is rejected as unsigned, and a listed file that the archive lacks is rejected as a pin mismatch

A pin mismatch is `E_SETUP_DIGEST_MISMATCH` with the path, both digests and the advice to run `pin --tool eztools`.

## Alternatives Considered

### Stay on `net9` until the vendor stops serving it

Not available. The `net9/` URLs already return 404, so the lock can neither install nor be re-pinned to them.

### Keep the directory name `net9/`, or name it `net10/`

Rejected. `net9/` would name a framework the files no longer target. `net10/` would no longer match the distribution, whose path carries no version. The rule that the directory takes the distribution's path segment gives `net/`, and that name survives the next framework move.

### Verify the native libraries against the NuGet package on every `pin`

Rejected for now. `pin` would fetch `SQLitePCLRaw.lib.e_sqlite3` at a version read from somewhere, verify the NuGet repository signature or the catalog's SHA-512, and compare file by file. That is a second source, a second trust root and a version to track, all to establish once per SQLite update what the comparison done for this ADR established. The SHA-256 pin is the mechanism ADR-0045 already uses for every other unsigned artifact. When the vendor ships a new SQLite, `install` stops with the mismatch until someone re-pins, which is the point at which to repeat the comparison.

### Do not install the unsigned files

Rejected. AmcacheParser loads SQLite to read the `Inventory*.db` databases. Without the library it would fail on exactly the hosts whose new data is the reason to update it.

### Accept an unsigned `.dll` by name without a digest

Rejected. A name says nothing about the bytes. It would let a replaced library run with the user's privileges.

## Consequences

- `setup-tools install` and `update` work again once the lock is re-pinned with `pin --tool eztools`. The old `<tools_root>/eztools/net9/` is left in place. `setup-tools` neither reads it nor removes it, and `tools.*` points to `net/`.
- Any SQLite update in an EZ Tools release stops `install` and `update` with `E_SETUP_DIGEST_MISMATCH` until the lock is re-pinned. `pin --check` shows the change in `unsigned_files`.
- `.so` and `.dylib` files are now checked. Before this, any such file in an archive would have been placed unverified.
- The Linux library is x64 only. On aarch64, AmcacheParser cannot load SQLite (chapter 12).
- ADR-0028's private runtime and ICU requirement are unchanged. Only its channel moved, as its "Revisit When" anticipated. ADR-0046's trust policy for signed files is unchanged.

## Revisit When

- EZ Tools moves to another framework, or another archive starts bundling unsigned code.
- The vendor signs the native libraries, which would let the pins go.
- A source of truth for the SQLite build appears that `pin` could check without adding a trust root.

## References

- ADR-0028: Run EZ Tools on Linux with a Private .NET Runtime and Required ICU
- ADR-0033: Pin the Culture EZ Tools Format Timestamps With
- ADR-0045: Pin setup-tools Artifacts by Version and SHA-256
- ADR-0046: Verify EZ Tools by Authenticode Signature Instead of a SHA-256 Pin
- EZ Tools change log, 2026.10 (October 2026), https://ericzimmerman.github.io/changelog/ (read 2026-10-28)
- .NET 10.0 release metadata, https://builds.dotnet.microsoft.com/dotnet/release-metadata/10.0/releases.json (10.0.14, checked 2026-10-29)
- NuGet `SQLitePCLRaw.lib.e_sqlite3` 3.53.3 and `SourceGear.sqlite3` 3.53.3, https://api.nuget.org/v3-flatcontainer/ (compared 2026-10-29)
- dotnet/runtime `v9.0.20` and `v10.0.14`, `src/libraries/System.Private.CoreLib/src/System/Globalization/` (compared 2026-10-29)
