# ADR-0210: Stop When the Host Lacks the OS Library MemProcFS Loads, and Name the Required OS Packages

- Status: Accepted
- Date: 2026-11-26
- Scope: `docs/design/05-configuration.md`「ホストのOSパッケージ」, `docs/design/11-entrypoints.md`「MemProcFSの導入」「CyberChefの導入」「実行環境による制約」「部分失敗」, `docs/design/14-quality-and-ops.md` STL-016, STL-074, STL-075, MPF-025, MPF-026, CCF-015

## Context

On a Linux host, `setup-tools install --tool memprocfs` succeeded and every `mpfs_*` task then failed with `E_TOOL_EXEC_FAILED: ... No module named 'vmmpyc'`. The cause was a missing `libusb-1.0.so.0`:

- `leechcorepyc/leechcore.so` has `libusb-1.0.so.0` as a `NEEDED` entry. `memprocfs/vmm.so` has `leechcore.so` as `NEEDED` with a `$ORIGIN` runpath, so it finds the one `leechcorepyc` loaded.
- `memprocfs/__init__.py` imports `leechcorepyc` inside a bare `except`. When that import fails, `vmm.so` cannot resolve `leechcore.so`, `vmmpyc` fails to import, and the only message left is the misleading one above.
- `setup-tools` never imports the venv's packages (`check_venv` runs `uv pip check`), so nothing noticed. Nothing in the design or the code mentioned libusb.

The user decided that chapters 5 and 11 list libusb as a required OS package, that the same applies to the other OS-provided libraries and runtimes of the tools `setup-tools` manages, and (revised the same day, after a first draft that warned) that a missing required package stops `setup-tools` with an error like `E_SETUP_ICU_NOT_FOUND`, because the tool does not work as expected without it.

An inventory on 2026-11-26 read the installed Linux x86_64 binaries (`readelf -d`, `ldd`, import tests of the venvs) and the Windows x64 distributions of the locked versions (PE import tables):

- Linux, only glibc, `libgcc_s`, `libstdc++` and `libz` (always installed on Debian and Ubuntu): `hayabusa`, `evtx_dump`, `pstrings`, `capa`, `floss`. `rg` and `yara_x` are static. The `volatility3` and `speakeasy` venvs load nothing outside their wheels (`yara_python.libs` carries its own libcrypto).
- Linux, packages a minimal host can lack: `libusb-1.0` (`memprocfs`), ICU (`eztools`, existing), Qt5 Script (`die`, existing), `libatomic.so.1` (`node` of `cyberchef`, `NEEDED`).
- Linux, loaded by `memprocfs`'s YARA libraries: `vmmyara.so` needs `libcrypto.so.3`; `vmmyara2.so` needs `libcrypto.so.1.1`, which ADR-0209 already treats as the fallback.
- Windows: `evtx_dump.exe` and `pstrings.exe` import `vcruntime140.dll` and ship without it. `hayabusa.exe` imports the UCRT only; `rg`, `yr` and `node` import no CRT; `die`, `memprocfs` and `leechcorepyc` ship the VC++ runtime; `capa` and `floss` are self-contained bundles.

`setup-tools` already starts `hayabusa`, `evtx_dump`, `pstrings`, `rg`, `yara_x`, `capa`, `floss`, `node` and (on Windows) `diec` with `--version` before it publishes them. A missing library there already fails the install with the dynamic loader's message, and nothing is recorded. Only `memprocfs`, which is never started during setup, could fail silently.

## Decision

1. **`setup-tools install` and `update` of `memprocfs` on Linux x86_64 stop with `E_SETUP_LIBUSB_NOT_FOUND` when the dynamic linker cannot find `libusb-1.0`.** The check is part of the up-front check of decision 7, before the lock and requirements checks, so nothing is fetched, nothing is recorded and an existing installation is left as it was. The message names the package (`libusb-1.0-0` on Ubuntu) and says that `mpfs_*` tasks cannot run without it. It is an error, as `E_SETUP_ICU_NOT_FOUND` is: MemProcFS cannot start without the library.
2. **Detection is a load of the actual SONAME: `ctypes.CDLL("libusb-1.0.so.0")` in the setup process, where `OSError` means missing.** It is what the loader does for `leechcore.so`, so it agrees with the loader, runs no subprocess and is easy to test. `find_library` was reviewed and rejected (see Alternatives). ICU keeps its existing `find_library` check; this ADR does not change it.
3. **The driver script imports `leechcorepyc` before `memprocfs`.** The failure that `memprocfs` swallows is raised in our own code, so a run on a host that lacks the library fails with `E_TOOL_EXEC_FAILED` and a message that names `libusb-1.0.so.0`.
4. **Chapter 5 gets a table of the required OS packages, and chapter 11 points to it.** The table is the inventory above, restricted to what a host can lack.
5. **ICU stays an error (`E_SETUP_ICU_NOT_FOUND`, ADR-0028), and a missing required OS package is an error in general.** The existing warnings for Detect It Easy and the Windows .NET runtime become errors by ADR-0211.
6. **A tool that `setup-tools` starts to verify (`--version`, `RECmd --sync`) keeps failing the install when it cannot start, and the stop is rolled back.** This covers the VC++ redistributable for `evtx_dump.exe` and `pstrings.exe` on Windows. The one gap is that a Windows start failure (`0xC0000135`, `STATUS_DLL_NOT_FOUND`) prints nothing, so the message said only `unknown error`. When that exit has no output, `run_setup_step` says that a DLL the tool needs was not found and, if it is `vcruntime140.dll`, to install the Visual C++ Redistributable.
7. **Before anything is fetched, `install` and `update` check every targeted tool for what can be checked without fetching, and list everything that is missing in one error.** The user's decision after the first review: a run that targets all tools (or the named ones) must not stop one missing package at a time, nor install some tools and then stop. The checks are ICU (`eztools`, Linux), `libusb-1.0.so.0` and `libcrypto.so.3` (`memprocfs`, Linux x86_64), `libatomic.so.1` (`cyberchef`, Linux x86_64) and the presence and start of `diec` (`die`, Linux). With one problem the error carries that problem's own code; with several the code is `E_SETUP_OS_PACKAGES_MISSING` and the message lists each as `code: message`. Nothing is fetched, placed or recorded. A tool named twice in `--tool` is counted once, and the execution order is unchanged. The tools that were targeted but cannot be installed on the host (`E_SETUP_NOT_IMPLEMENTED`) are left out. `--dry-run`, `list` and `update-rules` do not run it. Each handler also runs its own check at the start of `install` and `update`, so a handler used alone stops the same way. The check comes before the lock check, which moves `E_SETUP_NOT_PINNED` behind it.
8. **`libatomic.so.1` is now checked up front for `node` on Linux x86_64** (decision 7), as the SONAME load of decision 2. The `node --version` start after placement stays as the backstop and keeps its rollback. Linux aarch64 is not checked: the dependency was read from the x86_64 binary only.
9. **`libcrypto.so.3`, which `vmmyara.so` loads, is checked too, as `E_SETUP_LIBCRYPTO_NOT_FOUND`** (the SONAME load of decision 2, in the up-front check of decision 7, Linux x86_64). The first draft left it unchecked on the ground that OpenSSL 3 is standard from Ubuntu 22.04 and that `W_MEMPROCFS_YARA_UNAVAILABLE` signals a lost YARA. The leader, for the user, pointed out that the second half is wrong: the driver's `--version` and the warning decide by whether the YARA library *files* exist (ADR-0209), so a `vmmyara.so` that is present but cannot load for lack of libcrypto still reads as "library present" and raises no warning. What then happens depends on the fallback: MemProcFS tries `vmmyara2.so`, which needs `libcrypto.so.1.1` and is normally not loadable on current hosts; if neither loads, YARA is unusable and a scan can return no rows or the ad-hoc driver can report that the rules were not loaded, with no setup-time or `--version` signal. `memprocfs.yara` is a feature the installed tool is expected to have, so the absence stops the install. `vmmyara2.so`'s `libcrypto.so.1.1` is the fallback and stays unchecked.
10. **The VC++ redistributable on Windows is not checked up front.** The Python that runs `setup-tools` carries its own `vcruntime140.dll`, so loading it would succeed on a host that lacks the redistributable and approve a host that cannot run `evtx_dump.exe`. The post-placement start check and its hint (decision 6) remain the detection.

## Alternatives Considered

- **`ctypes.util.find_library("usb-1.0")`, as the ICU check does.** The first draft. It is a discovery heuristic: on Linux CPython runs `ldconfig` and can fall back to a compiler or linker. Reproduced on 2026-11-26 in review: a versioned-only `.so` on `LD_LIBRARY_PATH` loads by SONAME while `find_library` returns `None`, and `find_library` returns `libusb-1.0.so.0` while the loader resolves a broken file first and `leechcorepyc` fails. It can reject a viable host or approve an unusable one.
- **Import `leechcorepyc` and `memprocfs` with the venv's Python at the end of the install.** It would test the real thing and catch every missing library, including `libcrypto.so.3`. Rejected as the check: it starts a child process during setup, reads a loader message to say which library is missing, and the design already accepts that `memprocfs` is never imported during setup (ADR-0208). Decision 3 gives the run-time half of it.
- **Warn (`W_SETUP_LIBUSB_NOT_FOUND`) and install anyway, as for Detect It Easy.** The first draft. Rejected by the user: MemProcFS does not work as expected without the library, so the install should not report success.
- **A generic table of `(tool, library, package)` that `setup-tools` checks for every tool.** Rejected: each handler knows its own few requirements, and a table of libraries the loader names on its own adds a second source of truth for what the binaries `NEEDED`. Decision 7 adds one method per handler, not a table.
- **Stop at the first missing package, as before the user's second decision.** Rejected by the user: the operator would install packages one run at a time.

## Consequences

- A host without `libusb-1.0-0` or `libssl3` is stopped at install time instead of failing at the first `run`; after the packages the error lists are installed, the up-front check passes (the later gates, such as the lock check, still apply).
- `E_SETUP_NOT_PINNED` can now be hidden behind an OS-package error for the same run; the operator sees it after installing the packages.
- The OS package list is written down in one place and must be re-read with `readelf` and the PE import tables when a tool's version moves (`setup-tools pin`).
- The hint covers the starts that go through `run_setup_step`, not CyberChef's `node`, which has its own start and no CRT dependency. `0xC0000135` does not say which DLL is missing, so the text states the missing DLL and names the Visual C++ Redistributable only as the remedy if it is `vcruntime140.dll`; it is also printed for tools whose archive ships the runtime (`diec.exe`), which is harmless.

## Revisit When

- A tool's release becomes self-contained (static or bundled), or a new tool needs an OS library that is not verified by starting it.
- `memprocfs` starts importing `leechcorepyc` without swallowing the error.

## References

- ADR-0028, ADR-0118, ADR-0169, ADR-0208, ADR-0209
- `docs/design/05-configuration.md`「ホストのOSパッケージ」
