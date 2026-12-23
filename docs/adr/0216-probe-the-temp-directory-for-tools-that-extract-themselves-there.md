# ADR-0216: Probe the Temp Directory for the Ad-Hoc Tools That Extract Themselves There

- Status: Accepted
- Date: 2026-11-27
- Scope: `docs/mcp/03-error-model.md`「資源」, `docs/design/14-quality-and-ops.md` 14.2「容量不足の判定」, DSK-016, `artifact_processor/runners/memory/adhoc_worker.py`

## Context

In the qwen2 blind run (2026-11-26), all four `capa.scan` and `floss.strings` jobs of case IR03 ended `E_TOOL_EXEC_FAILED` at 09:33, 09:41, 10:17 and 10:18 UTC, each within 0.1 s, in the version probe: `capa version exited with code 255: [PYI-…:ERROR] Failed to extract _jpype….so: decompression resulted in return code -1!` (FLOSS: `ast_serialize/ast_serialize.abi3.so`). The same tools had succeeded twenty times earlier that day. The host's `/tmp`, a 7.8 GB tmpfs, was full in that window (the same one that made `query_registry_adhoc` fail), and four empty `_MEI*` directories dated at those four minutes were left in it.

capa and FLOSS are PyInstaller one-file executables (the only two of the tools `setup-tools` installs). On every start the bootloader unpacks them (about 70 MB) into `$TMPDIR`; when that cannot be written it prints the lines above and exits 255. Running either with `TMPDIR` set to a directory where writes fail (`trap '' XFSZ; ulimit -f 100`) prints exactly those lines.

ADR-0214 decision 4 makes an opaque child exit `E_DISK_FULL` only when the directory the tool writes to is below 16 MiB, and for an ad-hoc job's tool that is the case. Those two tools write their output in the case but their failure is in the temp directory, so a full `/tmp` still read as a tool failure.

## Decision

1. **The temp directory is probed, as well as the case, for `capa.scan` and `floss.strings`.** When either exits non-zero, for any reason and in either launch (the version probe or the analysis), and the temp directory has less than 16 MiB free, the job ends `E_DISK_FULL` with `details.location` `temp` (and the message of ADR-0214, with no path). The tool's text ("Failed to extract") and its exit code are not read, as before; they are the incident's evidence, not the criterion. The list is the tools known to extract into the temp directory; another tool is added to it only when it is found to do so. The assumption that the tool ID implies a one-file executable holds for the distribution `setup-tools` pins; a `capa` or `floss` the operator configured to another build is judged the same way, and where that build does not extract into the temp directory the probe is a false positive of the kind decision 4 of ADR-0214 already accepts.
2. **The directory probed is the bootloader's own choice, not Python's.** The bootloader picks `TMPDIR`, then `TEMP`, then `TMP`, then the OS defaults on Linux (verified on both pinned binaries: `_MEI*` under `TMPDIR` when usable, under `TEMP` when `TMPDIR` was unset; a root where the `_MEI` directory cannot be created, whatever the reason (a path with no room for the suffix, no permission, no space: both binaries then ran from the next root), is skipped, and with none left the directory is unknown and nothing is blamed on the temp directory), and the Win32 temp path (`TMP`, `TEMP`, `USERPROFILE`) on Windows. It can differ from the server's `tempfile.gettempdir()`, so the server applies that selection (an unset, missing or unusable choice skipped), and a full directory nothing selected is not evidence. Any root the bootloader may try attributes a failed file of the tool's by its name, whatever the exit and whether a fresh directory can still be made there.
3. **When both the temp directory and the case are below 16 MiB and the child gives no file name, `temp` wins** for these tools: they unpack before they run and write no output until then, so their early failure is the temp directory's. A named `ENOSPC`/`EDQUOT` in the exception chain still decides first, by its file. The probe runs after the child has exited, when the bootloader has removed its own files; a transient exhaustion can have recovered above 16 MiB by then, so not every unpack failure is detected, and one that is not stays `E_TOOL_EXEC_FAILED`.
4. **Other tools keep ADR-0214's rule** (the case only), so a full unused temp directory is still not the cause of an unrelated failure.
5. **The tools' own temp directory is not moved.** `TMPDIR` stays what the server was started with.

## Alternatives Considered

- **A. Point the tools' `TMPDIR` at the job directory (the case filesystem).** Rejected for now. A case on a `noexec` mount (a share, `/mnt/c`) would break tools that work today, because the bootloader loads the unpacked libraries from there; every run (the version probe and the scan each unpack) would write about 70 MB into the case, and a killed run leaves its `_MEI*` there; and it is slower where the case storage is slow. It moves the failure to another disk instead of removing it. The configurable temp directory of docs/design/12 is the better cure for a small `/tmp`.
- **B. Probe the temp directory for every ad-hoc tool.** Rejected (ADR-0214): a full directory nothing wrote to is not the cause.
- **C. Read "No space left"/"Failed to extract" in the tool's output.** Rejected (ADR-0214 alternative D): the text is the tool's and the bootloader's, and does not say why.

## Consequences

- The incident above would have read `E_DISK_FULL`, `location: temp`: the operator is told to free `/tmp`, and the investigator that the same request succeeds afterwards.
- A capa or FLOSS failure for another reason while the temp directory is under 16 MiB free is reported `E_DISK_FULL` (the trade ADR-0089 decision 3 and ADR-0214 already make).

## Revisit When

- The temp directory is made configurable (docs/design/12), or a tool that extracts elsewhere is added.
- Another tool of `setup-tools` is found to unpack itself into the temp directory.

## References

- ADR-0214: Widen `E_DISK_FULL` to Any Place the Server Writes, and Name the Kind of Place in `details.location`
- ADR-0089: Report a Full Disk as `E_DISK_FULL`, and Stop the Run When It Fills or Its State Cannot Be Written
