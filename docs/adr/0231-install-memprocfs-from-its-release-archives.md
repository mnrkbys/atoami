# ADR-0231: Install MemProcFS from Its Release Archives and Read Hibernation Files Through LeechCore's C Interface

- Status: Accepted
- Date: 2026-12-01
- Scope: `docs/design/05-configuration.md`, `08`, `11`「MemProcFSの導入」「`setup-tools pin`」, `12`, `14`

## Context

MemProcFS came from PyPI (ADR-0208). The Linux wheel lacks libraries `vmm.so` loads at run time, and a missing one is not an error: results just hold less. This happened twice, with the YARA library (ADR-0209) and with compression and symbols (ADR-0230). Each time a few files were added from the release tarball, which also left two MemProcFS versions mixed (a 5.19.4 wheel with 5.19.5 libraries). ADR-0209 rejected installing everything from the tarball as a hand-made layout for one library; with eight files to add, that reason no longer holds. This ADR supersedes ADR-0209 and ADR-0230 and changes where ADR-0208 installs from and how ADR-0227 reads a hibernation file.

Measured on Linux with Python 3.13: the tarball's `memprocfs.py` equals the wheel's; its bindings import in a venv with no packages; forensic mode on CLIENT-02 writes the same rows in all 38 CSVs as the previous setup. Its `vmm.so` asks for glibc 2.17 (the wheel's asks for 2.29).

## Decision

The user decided the following.

- **Both Windows x64 and Linux x86_64 install from the release archives** (zip, tar.gz). `pin` writes both to the lock with one version; `config/memprocfs-requirements.txt` and `--memprocfs-requirements` are removed.
- **The venv stays**, created fresh with no packages. Only the files chapter 11 lists are placed in its `memprocfs` package, with an `__init__.py` and a minimal `dist-info` so that the driver reads the version as before. Before the new venv replaces a working one, a child process loads the LeechCore library and imports the binding; a failure restores the previous installation.
- **`leechcorepyc` is dropped on both platforms.** A hibernation file is read by calling the archive's LeechCore library through `ctypes` (`LcCreate`, `LcGetOption`, `LcRead`, `LcClose` of `leechcore.h`). On the Owl `hiberfil.sys`, all 11,256 one-MiB blocks hashed the same as read through `leechcorepyc`.
- **`runner_version` is not raised**, since the results did not change; the MemProcFS version is recorded as the tool version, and the shared forensic results are keyed by it.
- **The OS requirements are unchanged** (libusb for LeechCore, OpenSSL 3).

## Alternatives Considered

- **Keep adding files to the wheel.** Another missing file would again be silent, and the versions stay mixed.
- **Read hibernation files through `memprocfs.Vmm`.** It gave the same bytes, but it fails to initialize on a file it cannot analyze as Windows, from which LeechCore can still read.
- **Keep `leechcorepyc` from PyPI.** Its LeechCore would be another version than the one MemProcFS loads.
- **Keep the wheel on Windows.** Its contents are probably complete, but two ways of installing and pinning would remain.

## Consequences

- Installing depends on GitHub's release assets on both platforms; upstream replaces them, and a replaced asset needs a new `pin`.
- The `LC_CONFIG` layout is now ours to keep in step; a version `LcCreate` does not accept fails loudly. `szDevice` holds 260 bytes, so a longer path fails by name.
- `list` shows `memprocfs` like the other locked tools, and results no longer carry `memprocfs_requirements`.
- A `--setup-config` file of one's own must drop `memprocfs.pip_package` (unknown keys are refused), and `--memprocfs-requirements` is gone.
- A hibernation file whose device string is 260 bytes or longer is refused before it reaches MemProcFS or LeechCore.
- Existing installations run `setup-tools update --tool memprocfs`; downloaded PDBs are fetched again.
- **Windows is not verified**: the zip's contents were inspected (the binding uses `python3.dll`, `leechcore.dll` exports the four functions with the same `LC_CONFIG_VERSION`), but nothing was run.

## Revisit When

- PyPI ships wheels with every library for both platforms.

## References

- ADR-0208, ADR-0209, ADR-0210, ADR-0227, ADR-0228, ADR-0230
