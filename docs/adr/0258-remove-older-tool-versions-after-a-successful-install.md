# ADR-0258: Remove Older Tool Versions After a Successful Install

- Status: Accepted
- Date: 2026-12-14
- Scope: `docs/design/11-entrypoints.md`「`setup-tools`仕様」「古い版の削除」, `docs/design/14-quality-and-ops.md` STL-076 to STL-079, `artifact_processor/tool_setup/`

## Context

Every lock bump leaves the previous version under `tools/<tool>/`, and nothing removes it. On 2026-12-14 a development host held four Hayabusa versions and three each of `evtx_dump`, `pstrings`, `yara_x` and CyberChef. The user asked for the older version directories to be removed when a new one is installed. `yara_forge` already prunes by its own rule (ADR-0225 decision 6).

## Decision

1. **Only the version just installed is kept.** This covers the tools that place a directory per version: `hayabusa`, `evtx_dump`, `pstrings`, `rg`, `yara_x`, `capa`, `floss`, `sevenzip`, `die` on Windows, and both `node/` and `cyberchef/` of `cyberchef`. `eztools`, `volatility3`, `speakeasy` and `memprocfs` update one root in place and are out of scope. `yara_forge` keeps its own rule of two.
2. **The removal follows the commit.** It runs after publication and the record, only if the whole tool run succeeded. A directory that cannot be removed is a warning, not a failure. A later tool failing under `--all` does not undo it.
3. **What is removed is decided by name and type, not by who made it**: every real directory directly under `<tools_root>/<tool>/` whose name is digits separated by dots. Links, junctions, files and other names stay.
4. **The record guards the removal.** Nothing is removed unless the record before the run pointed into a version directory of the same `<tools_root>/<tool>/` that existed, as a real directory, before publication. A first install, another `--tools-root` and a hand-written path elsewhere remove nothing. Unlike `yara_forge`, the earlier record may name the same version, so reinstalling the current version also clears the older ones.

## Alternatives Considered

- **Keep the previous version too, as `yara_forge` does.** It would let a run or job that is using the old version finish, give a way back without a download, and leave a second `tools.yaml` that shares `tools/` working until the next bump. Not chosen: the request is to remove old versions, the lock already names what to reinstall to go back, and a tool version can be hundreds of megabytes.
- **Remove only when the version changes, exactly as `yara_forge` does.** Rejected: the directories already accumulated would stay until each tool's next bump.
- **Remove whenever the install succeeds, without looking at the earlier record.** Rejected: a first run with another `tools.yaml` against a shared `tools/` would remove the versions the first one points to.
- **Lock `<tools_root>` or look for running jobs before removing.** Rejected: no `setup-tools` target is safe against overlapping use today, and jobs belong to cases that `setup-tools` does not know.

## Consequences

- Going back to an earlier version needs a download.
- Files a user added inside a version directory are removed with it, and so is a directory a user created directly under `<tools_root>/<tool>/` with a version-shaped name.
- A `run` or ad-hoc job that is executing an old version while `setup-tools` runs can fail when it reads a file later (Node.js modules, Hayabusa rules). On Windows the files in use stay and the rest of the directory may be removed.
- A `tools.yaml` other than the one used by the run can be left naming a removed version.

## Revisit When

- Removing an old version breaks a running analysis in practice.
- Operators need to switch between versions without downloading.

## References

- [ADR-0225](0225-follow-the-latest-yara-forge-release.md)
- `docs/design/11-entrypoints.md`「古い版の削除」
