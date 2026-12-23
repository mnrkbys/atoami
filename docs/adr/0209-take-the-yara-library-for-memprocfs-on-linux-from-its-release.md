# ADR-0209: Take the YARA Library for MemProcFS on Linux from Its Release Tarball

- Status: Superseded by ADR-0231
- Date: 2026-11-26
- Scope: `docs/design/11-entrypoints.md`「MemProcFSの導入」, `docs/design/05-configuration.md`「`setup-tools.lock.yaml`」, `docs/design/08-runner-contract.md`「MEMORY_DIRの処理方針（MemProcFS Runner）」, `docs/mcp/06-evidence-access.md`「MemProcFSのYARA走査（`memprocfs.yara`）」, `docs/design/14-quality-and-ops.md` 14.75節

## Context

ADR-0208 installs `memprocfs` from PyPI into its own venv and adds the ad-hoc tool `memprocfs.yara`. FindEvil's `YR_*` detections and `yara.csv` also need YARA, when the operator accepts the Elastic License 2.0. While implementing `memprocfs.yara`, the following was found on 2026-11-25 and 2026-11-26:

- `vmm.so` does not link YARA. At run time it loads `vmmyara.so` (or `vmmyara2.so`) from its own directory.
- The Linux x86_64 wheel of `memprocfs` 5.19.4 does not contain either library. The Windows wheel contains `vmmyara.dll`.
- Without the library, `search_yara()` ends at once with `bytes_searched` 0, no results and no exception, whether the rules are valid or not. Forensic mode with `-forensic-yara-rules` writes no `yara.csv`. Neither the API nor the CSVs show that YARA was unavailable.
- The Linux x86_64 tarball of MemProcFS's GitHub release (`MemProcFS_files_and_binaries_v5.19.5-linux_x64-20261123.tar.gz`) contains `vmmyara.so`, `vmmyara2.so` and `license_vmmyara.txt` (YARA's BSD 3-Clause license). The release replaces its assets when a new version is published; the 5.19.4 tarball is no longer offered.
- With those two files placed next to `vmm.so` in the 5.19.4 venv, IR03 scanned: the virtual memory of PID 3316 gave one match for `tcp://203.78.103.109`, and physical memory gave three.
- The separate `ufrisk/vmmyara` release (4.3.1.3, 2023) has a different `vmmyara.so` from the one in the MemProcFS tarball (2024).

## Decision

1. **On Linux x86_64, `setup-tools` adds `vmmyara.so`, `vmmyara2.so` and `license_vmmyara.txt` from the MemProcFS release tarball to the venv's `memprocfs` package directory.** The tarball is pinned in `setup-tools.lock.yaml` (`memprocfs.linux-x86_64`) by version, URL and SHA-256, as ADR-0045 does for other release assets. Nothing else in the tarball is installed. Windows gets the library from the wheel.
2. **The tarball's MemProcFS version need not match the venv's.** The library wraps YARA and is a separate component; the 5.19.5 one works with 5.19.4.
3. **A configuration without the library is made visible, not left to fail silently.** The driver's `--version` also reports whether the library is present. Without it, `memprocfs.yara` is unavailable (`available: false`, `E_ADHOC_TOOL_UNAVAILABLE`), because a scan without it cannot be told from a scan with invalid rules. When the operator accepted the Elastic License 2.0, `mpfs_findevil` and `mpfs_yara` complete with `W_MEMPROCFS_YARA_UNAVAILABLE`.

## Alternatives Considered

- **Write the limitation down and leave `memprocfs.yara` as it is on Linux.** Rejected: a correct rule would fail as `E_ADHOC_RULES_INVALID`, and a miss would look like the absence of the string.
- **Mark `memprocfs.yara` unavailable on Linux.** Rejected by the user. The library is available from the same project's release.
- **Take `vmmyara.so` from the `ufrisk/vmmyara` release.** Its asset URL would be stable, but its build is older than the one MemProcFS ships, and it is not the build MemProcFS is released with.
- **Install all of MemProcFS from the release tarball instead of PyPI.** Rejected: ADR-0208's hash-pinned wheel install would be replaced by a hand-assembled layout for the sake of one library.

## Consequences

- `setup-tools install --tool memprocfs` on Linux x86_64 needs `setup-tools pin --tool memprocfs` to have pinned the tarball. When upstream replaces the asset, `install` fails with `E_SETUP_DOWNLOAD_FAILED` until it is pinned again.
- The pinned tarball and the pinned wheel can name different MemProcFS versions.
- On Linux, accepting the Elastic License 2.0 now also gives `YR_*` detections and `yara.csv`, as on Windows.

## Revisit When

- The Linux wheel of `memprocfs` includes the YARA library.
- A pinned update of the library stops working with the pinned wheel.

## References

- ADR-0045, ADR-0208
- MemProcFS releases: `https://github.com/ufrisk/MemProcFS/releases` (read 2026-11-26)
