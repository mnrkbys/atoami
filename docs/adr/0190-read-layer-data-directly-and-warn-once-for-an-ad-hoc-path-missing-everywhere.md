# ADR-0190: Read `LayerData` from the Layer Directly, and Warn Once for an Ad-Hoc Path That No Volume Has

- Status: Accepted
- Date: 2026-11-20
- Scope: `docs/design/10-normalized-schema.md`（Volatilityの型の変換）, `docs/design/15-disk-image-extraction.md`「アドホック抽出」, `docs/mcp/06-evidence-access.md`, `docs/mcp/07-tool-catalog.md`「`query_registry_adhoc`」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `artifact_processor/mcp/guide/`

## Context

The IR03 blind runs `ir03-guide5` to `ir03-guide7` (2026-11-19) showed four frictions that the tools and the guide can remove.

- **`VadYaraScan` failed as a whole.** With `yara_string: "tcp://203.78.103.109"`, `wide: true` and no `pid`, the job ended in `E_TOOL_EXEC_FAILED`, and it failed again when rerun. The traceback is in our renderer (`runners/memory/volatility_plugins/typedjsonl.py`). That renderer turns a `LayerData` value into hex through Volatility's `LayerDataRenderer.render_bytes`. In Volatility 2.28.2 that method calls `next()` on the layer's mapping of the range without a guard, and when no page of the range has a mapping it raises `StopIteration`, which ends the plugin. The same renderer serves the analysis pipeline's `Hexdump` columns (`malfind`, `mftscan.ADS`, `mftscan.ResidentData`). The renderer uses no context bytes (`context_byte_len` is 0), so `render_bytes` returns exactly `layer.read(offset, length, pad=True)`.
- **`search_key` found nothing for a path.** `query_registry_adhoc` with `mode: search_key` and `query: CurrentVersion\Run` returned no rows, while `Run` and `q9Z1bssi` did (checked on IR03). RECmd's `--sk` matches a key's name, one component of its path. Neither the tool description nor the guide said so.
- **Ad-hoc extraction without a partition buried the useful warning.** `start_extraction` with two paths and no `partition` searched all four volumes. It recorded one `W_EXTRACT_TARGET_MISSING` for every volume where a path did not match: five warnings in all. Only one meant something: the deleted `\Users\Administrator\Downloads\coreupdater.exe` was not on the system volume.
- **Unreadable command lines.** `mem_windows_cmdline` had `args` null with `absent.args: Unreadable` for 61 of 95 processes, among them the `powershell.exe` the investigator wanted. Volatility 2.28.2 returns `Unreadable` for several reasons: a page that is swapped, paged or at an invalid address, a process layer that cannot be built, or an empty string. MemProcFS 5.19.4, which reads Windows 10 compressed memory, could not read the same 13 sampled processes either, with or without kernel symbols, and it agreed with Volatility on the two that both read. This does not establish the cause, but adding a reader of compressed memory did not recover these arguments. The guide did not say how to read the null.

## Decision

1. **The renderer reads a `LayerData` range from the layer itself:** `layer.read(offset, length, pad=True)`, written as lowercase hex. It does not call `render_bytes`. For a range that is mapped, the bytes are the same as before. For a range with no mapping, the result is zeros instead of a failed plugin.
2. **`search_key` is documented as matching a key name.** The tool description (`docs/mcp/07-tool-catalog.md`) and `evidence_access` say that it matches one component of the path and that a path with `\` gives no rows. A known path is read with `mode=key`.
3. **Without `--partition`, an ad-hoc `--path` is reported missing only when no volume matched it.** It is then recorded once, without a volume: `W_EXTRACT_TARGET_MISSING: <pattern>`. This includes an ADS pattern skipped on a volume that is not NTFS. Such a skip counts as no match on that volume and is not warned per volume, and if no volume matched, the single warning says that some volumes were skipped as not NTFS. With `--partition`, a missing path and an ADS on a non-NTFS volume are still recorded with their volume, as before. `W_EXTRACT_UNSUPPORTED_FS` is unchanged.
4. **The guide says how to read an unreadable command line.** `memory` says to check `details.absent.args` (with `details` in `fields`). It says that `Unreadable` means Volatility could not read the arguments, with absent pages as one possible cause, not the cause. It names what can supply the arguments (event 4688, script block 4104). It says that Prefetch confirms the execution but not the arguments, and that the report must not claim there were no arguments. The same topic points to `zero_pages` (ADR-0189) for dumped files.

## Alternatives Considered

- **Catch `StopIteration` around `render_bytes` and fall back to the direct read.** This keeps Volatility's path for the mapped case. But it adds a branch whose result is the same bytes either way. Rejected: the direct read is one call and is what `render_bytes` returns with no context bytes.
- **Fix `render_bytes` upstream and wait.** The bug is upstream's, and a report may follow. Rejected as the only fix: our renderer would keep failing whole jobs until a release.
- **Bump the Volatility runner's `runner_version`.** The pipeline's `Hexdump` columns go through the same renderer. Rejected: for every row that rendered before, the stored value is byte-for-byte the same. A row that did not render failed its task, and a failed task is rerun without a version change.
- **Make `search_key` split a path and search each component.** It would answer the question the investigator asked. But it would change what the RECmd mode means and need its own rules for partial matches. Rejected: the description is enough, and `mode=key` reads a known path.
- **Keep one warning per volume and add a summary line.** This keeps every fact. But the noise stays, and the summary would be a second warning about the same thing. Rejected: whether a volume lacks a path that another volume has is not a finding.
- **Add MemProcFS to read compressed memory.** It reads Windows 10 compressed memory, but on IR03 it read no more command lines than Volatility. Not for this change. Its broader value (VMware and WSL guests in an image, images Volatility cannot open) is recorded as an open issue in `docs/design/12-open-issues.md`.

## Consequences

- `VadYaraScan` and other plugins that return `LayerData` finish when a match's pages are not mapped. Such a match's bytes are zeros.
- An investigator who searches a registry path learns from the description to use `mode=key`.
- An ad-hoc extraction without a partition warns only about paths that no volume has. A user who wants to know which volumes lack a path names the partition.

## Revisit When

- Volatility fixes `render_bytes` and a context-byte option is wanted.
- An investigator needs to know which volumes lack a path in one call.

## References

- ADR-0164 (ad-hoc jobs), ADR-0185 (memory files), ADR-0189 (`zero_pages`)
- MemProcFS 5.19.4, `vmm/mm/mm_win.c` (compressed store offsets by Windows build)
