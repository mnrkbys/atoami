# ADR-0085: Extract Binary Strings with pstrings into an Indexed Capability, and Map Them to Processes with Our Own Plugin

- Status: Superseded by ADR-0086
- Date: 2026-10-22
- Scope: `docs/design/10-normalized-schema.md` 10.10, `docs/design/08-runner-contract.md`「バイナリの文字列の抽出（PstringsRunner）」, `docs/design/03-data-model.md` 3.2, `docs/design/05-configuration.md`, `docs/design/09-result-store.md`, `docs/design/11-entrypoints.md`「`setup-tools`仕様」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`「`search_strings`の契約」, `docs/mcp/06-evidence-access.md`「対象とするプラグインと引数」, `docs/mcp/07-tool-catalog.md`, `docs/mcp/08-capability-query-profile.md`, `docs/mcp/02-query-contract.md`, `docs/mcp/05-open-issues.md`

## Context

`docs/mcp/05-open-issues.md` recorded that an investigator cannot find a string inside a memory image through MCP: `search_evidence` skips binary files, and the ad-hoc `windows.strings` job (ADR-0084) needs a physical offset that nothing in MCP returns. Windows keeps most of its strings in UTF-16LE, and a Japanese system also holds CP932.

The user's intended use, stated when the work began:

- The targets are not only small binaries but memory images (with `pagefile.sys` and `swapfile.sys`) and, later, the unallocated space of disk images, tens of gigabytes each.
- The extracted strings are searched many times over an investigation.
- The unallocated space will be a derived artifact of the disk image; Volatility's dumped files and `file_collection` will be scanned ad hoc.

Tools compared (web survey and measurement, 2026-10-22):

| Tool | Verdict |
| --- | --- |
| pstrings v0.1.46 (Rust, MIT) | Exact decimal offsets and an encoding label per line, several encodings in one pass, multithreaded, chunk boundaries rejoined, Linux and Windows release binaries with `SHA256SUMS`. One author; regular files only; no EUC-JP or UTF-16BE |
| GNU strings | Mature and exact, but one pass per encoding, no Japanese, slow |
| bstrings (EZ Tools) | Holds every hit in memory before writing |
| stringsext | Offsets are approximate; unmaintained since 2024 |
| bulk_extractor, FLOSS, ripgrep, Sysinternals strings | Different purpose (ripgrep reports offsets in the transcoded text) |

Measurements with pstrings v0.1.46:

| Image | Settings | Time | Lines | Output |
| --- | --- | --- | --- | --- |
| `Windows_RAM.mem` 8.73 GiB (12 cores) | `-e ascii,utf16le-ascii` (default) | 89 s | 67.85 M | 2.74 GB |
| same | plus `utf16le` (Japanese filters), `utf8`, `cp932` | 6 min 34 s | 335.74 M | 13.9 GB |
| Snapshot38 `.vmem` 8 GiB (16 cores, page cache warm) | default | 14.6 s | 86.18 M | 3.32 GB |

With the wide settings, almost all of the 190 M CP932 lines were noise from x86 code, and most of the 66 M UTF-8 lines duplicated ASCII. Combining `utf16le` with `utf16le-ascii` also hits a pstrings bug that emits newline-only records; the default settings do not. On the 16-core host, the wide settings brought down the whole WSL VM twice about one minute in, with 29 GB of memory free; the cause is not yet isolated.

Repeated search over the TSV with ripgrep took about 5 s per query for 2.74 GB and 17 s for 9.9 GB. SQLite FTS5 with the trigram tokenizer, which the bundled Python's SQLite (3.53.1) supports and which serves substring queries from the index, answered in 2–3 ms on a 5 M-line sample.

Two facts about offsets were checked on Snapshot38:

- **A file offset is not a physical address for most container formats.** The `.vmsn` region table maps physical 0–3 GiB to file 0–3 GiB and physical 4–9 GiB to file 3–8 GiB. For a UTF-16 command line of PID 848 at file offset `0x1e407d4da`, the file offset maps to no page of the process, while the converted physical address `0x22407d4da` maps to PID 848 at virtual `0x1c8f8872000`. LiME, ELF cores and crash dumps have the same kind of table; compressed formats (AVML's `.lime.compressed`) hide the strings from a direct scan altogether.
- **`windows.strings` in Volatility 2.28.2 cannot map strings to processes.** Its process reverse map unpacks `mapping()` in the wrong order, keying the table by virtual address, and registers only the first page of each run. All 16 offsets given with `--pid 848`, converted or not, came back `FREE MEMORY`, including ones below 3 GiB that need no conversion. The kernel map is correct but holds no user-space pages.

## Decision

1. **A Capability `binary_strings`, filled by `PstringsRunner`, holds one row per string.** The row is `file`, `file_offset`, `encoding`, `string`. It is a pattern-A Capability like any other, so differential runs, `rules_version`, orphan cleanup, deletion and the store generation counter apply without new machinery. The first input type is `memory_dir` (the main image and its page files); unallocated space and files come later on the same Runner.
2. **The Runner runs pstrings with `-e ascii,utf16le-ascii` only.** Wider encodings cost four times the volume and are mostly noise; they are left to a later ad-hoc extraction where the investigator names them.
3. **The store carries an FTS5 trigram index over `string`,** external-content on `records`, case-insensitive. Every transaction that changes the rows of this store rebuilds the index before it commits.
4. **The store does not hold physical addresses.** Converting an offset needs Volatility's layer stack, and the Runner would otherwise need a second tool or a dependency on the Volatility warm-up. The conversion happens where the layers already are: in our own Volatility plugin `process_strings.ProcessStrings`, which replaces `windows.strings.Strings` in the ad-hoc allowlist. It takes `{file, file_offset}` — the position alone decides the result, so the string itself is not passed — converts the offset with the layer's `mapping()` (the main image only), and reverse-maps the physical page to the kernel and to processes, returning one row per mapping found and one row with no owner when none is.
5. **MCP gets a synchronous tool `search_strings`** that searches the index by substring (at least three characters) and pages the hits. Candidates come from an FTS5 phrase `MATCH` and are confirmed with `instr(lower(string), lower(pattern))`; `LIKE` is not used, because `LIKE … ESCAPE` cannot use the trigram index and `LIKE` without it treats `%` and `_` as wildcards. `search_evidence` keeps its contract for text files. The two are to be merged later (`docs/mcp/05-open-issues.md`).
6. **pstrings is pinned by `setup-tools`** like `evtx_dump` (ADR-0045), at v0.1.46 until the bug fix is released. The Runner's thread count is a setting, and its temporary files go under the Capability directory rather than `/tmp`.

## Alternatives Considered

### A. Keep the TSV and search it with ripgrep

No index to build and no extra disk. Rejected: every search rereads gigabytes, seconds per query on one image and more across a case, which the stated use (searching many times) makes the dominant cost. ripgrep is also not a dependency yet (ADR-0042 is Proposed).

### B. A dedicated strings file beside the Capability stores

Proposed first, to keep 86 M rows away from the common read paths. Rejected: differential runs, orphan cleanup, deletion and replacement, status and the store generation counter would all need a second implementation for one file. The common paths are kept away by excluding the Capability from the compatibility JSON instead.

### C. Store the physical address in each row

Proposed first, and approved, then withdrawn. It needs Volatility in the strings Runner, so either a Runner with two tools or a Runner that waits on another Runner's warm-up; neither exists. The address is only needed to hand to Volatility, which can compute it itself.

### D. Convert by expanding non-raw images to raw with `layerwriter`

Makes file offsets equal physical addresses and handles compressed formats. Rejected for now: it needs disk the size of RAM per image. Remains the way to support compressed formats.

### E. Use `windows.strings` as it is, or wait for an upstream fix

Rejected: it returns `FREE MEMORY` for every string in 2.28.2. The defect will be reported upstream separately; our plugin stays until a fixed release is pinned and checked.

### F. Wide encodings by default

Rejected on volume and noise, as measured above, and because the bug and the WSL failure both appeared only with them.

## Consequences

- A memory image now costs several more gigabytes of case storage (the raw TSV, the rows and the index) and minutes of extraction per `run`; the figures for Snapshot38 are part of the acceptance test.
- `query_records` can read `binary_strings` like any store, but a substring predicate on `string` there scans every row. The tool descriptions steer substring search to `search_strings`.
- `binary_strings` never mixes with other Capabilities: `query_records` takes one Capability, the Capability carries no intent tags, and it has no time axis, so a future cross-Capability timeline (limited to Capabilities with a time axis) leaves it out. Tens of millions of string rows would otherwise crowd out the events.
- Strings in page files cannot be mapped to processes: their offsets lie outside the physical address space. They are read with `read_evidence_file`.
- Strings in compressed memory images are not found until option D is built.
- MCP has 20 tools, and two search tools whose names must make the difference clear until they are merged.

## Revisit When

- pstrings releases the fix for the `utf16le` bug: re-measure and move the pin.
- Volatility releases a `windows.strings` with a correct reverse map: consider dropping our plugin.
- A compressed memory image has to be searched: build option D.
- The WSL failure is isolated: if pstrings is the cause, reconsider the tool.
- The ad-hoc extraction (C) or the unallocated space (B) is designed.

## References

- ADR-0045 (pinning `setup-tools` artifacts), ADR-0066 (Volatility catalog), ADR-0077 (page-file numbering), ADR-0084 (ad-hoc Volatility jobs)
- pstrings: https://github.com/herosi/pstrings
- `docs/mcp/05-open-issues.md`「バイナリの中の文字列の検索と、符号化の指定」（resolved by this decision）
