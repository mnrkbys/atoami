# ADR-0029: Select the gnu Builds of Hayabusa and evtx_dump on Linux

- Status: Accepted
- Date: 2026-09-25
- Scope: `docs/design/11-entrypoints.md`「実行環境に応じた取得物（`hayabusa`・`evtx_dump`）」, `docs/design/14-quality-and-ops.md` STL-020–STL-023, `artifact_processor/tool_setup/handlers/hayabusa.py`, `artifact_processor/tool_setup/handlers/evtx_dump.py`

## Context

`setup-tools` selected only the Windows release assets of Hayabusa and evtx_dump, so on Linux it installed Windows executables that could never run. Both projects publish Linux builds, and on Linux each publishes more than one for the same architecture:

| Tool | x86_64 | aarch64 |
| --- | --- | --- |
| Hayabusa 4.1.0 | `lin-x64-gnu`, `lin-x64-musl` | `lin-aarch64-gnu`, `lin-aarch64-musl` |
| evtx_dump 0.12.3 | `x86_64-unknown-linux-gnu`, `x86_64-unknown-linux-musl` | `aarch64-unknown-linux-gnu` only |

The gnu builds link dynamically against glibc and need a glibc at least as new as the one on the upstream build host. The Hayabusa 4.1.0 gnu binary references `GLIBC_2.39`, which means Ubuntu 24.04 or later. The evtx_dump 0.12.3 gnu binary references `GLIBC_2.34`, which means Ubuntu 22.04 or RHEL 9 or later. The musl builds are static and start on any Linux kernel of their architecture. Hayabusa first published an aarch64 musl build in 4.1.0. Earlier builds of it had been linked with the glibc cross-compiler and were killed at start, so the project withheld it ([#1332](https://github.com/Yamato-Security/hayabusa/issues/1332)).

The project's Linux host is Ubuntu 26.04 (glibc 2.43).

## Decision

**On Linux, `setup-tools` selects the gnu build of both tools, for the host's architecture.** `x86_64`/`amd64` and `aarch64`/`arm64` are supported. Anything else stops with `E_SETUP_NOT_IMPLEMENTED` before release metadata is fetched.

**The installed executable is started during setup.** Hayabusa's `update-rules` post-step already runs it. evtx_dump is run with `--version`. A host whose glibc is older than the build requires therefore fails in `setup-tools`, inside the staging tree, and keeps its previous installation. It does not fail later, when `run` has already locked a case. The check also covers the ELF header and the executable bit, which Python's `zipfile` does not restore.

## Alternatives Considered

### A. The musl builds

Rejected. They would remove the glibc floor entirely and so run on older distributions, which is their real strength. But they are not available for every supported combination. evtx_dump publishes no aarch64 musl build, so the rule would have to be "musl where it exists, gnu elsewhere", with two failure modes to reason about instead of one. They are also the less exercised path upstream. Hayabusa could not produce a working aarch64 musl build until 4.1.0. For forensic tooling, the build the authors primarily test is the safer default. The glibc floor is checked at setup and reported there, so the cost of choosing gnu is visible rather than latent.

### B. Choose by the host's C library

Rejected. Selecting musl on a musl-based distribution and gnu on a glibc one (`platform.libc_ver()`) would cover Alpine. But the supported hosts are glibc distributions. Upstream does not publish the glibc version a gnu build needs, so "gnu if the host's glibc is new enough" cannot be decided before downloading. It would be decided by the same startup check this decision already runs, only with a second download to fall back to. That is a fallback mechanism for a host class nobody has asked to support.

### C. Hayabusa's `all-platforms` zip

Rejected. It holds every platform's binary in one archive, so asset selection would not depend on the platform. The choice would only move inside the archive: gnu or musl, which architecture. The download would also be several times larger for every install.

## Consequences

### Positive

- One rule, gnu for the host's architecture, covers every supported combination of tool and architecture.
- A host that cannot run the selected build is rejected at setup, with the dynamic loader's own message, and its previous installation survives.

### Negative

- Linux hosts need a recent glibc: 2.39 for Hayabusa 4.1.0 and 2.34 for evtx_dump 0.12.3 (measured 2026-09-25). Ubuntu 22.04 cannot install this Hayabusa at all, and the floor moves with each upstream build host.
- musl-based distributions such as Alpine are not supported.

## Revisit When

Analysis has to run on a glibc distribution older than the gnu builds' floor, or on a musl-based one. Or upstream raises the floor past the project's target distribution, or evtx_dump starts publishing an aarch64 musl build, which would make a musl-first rule uniform.

## References

- `docs/design/11-entrypoints.md`「実行環境に応じた取得物（`hayabusa`・`evtx_dump`）」「冪等性と安全性」「出力」
- `docs/design/14-quality-and-ops.md` STL-020–STL-023
- Hayabusa releases, https://github.com/Yamato-Security/hayabusa/releases (v4.1.0 assets and CHANGELOG entry for #1332, checked 2026-09-25)
- evtx releases, https://github.com/omerbenamram/evtx/releases (v0.12.3 assets, checked 2026-09-25)
