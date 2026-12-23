# ADR-0227: Expand Compressed Memory Images into pstrings, with Physical Addresses as Offsets

- Status: Accepted
- Date: 2026-12-01
- Scope: `docs/design/08-runner-contract.md`「圧縮されたメモリイメージの展開」, `docs/design/03`・`10`・`12`・`14`, `docs/mcp/06-evidence-access.md`, `docs/mcp/08-capability-query-profile.md`

## Context

`binary_strings` scans a memory image file as it is (ADR-0085, ADR-0087), so the strings in compressed pages are missing and nothing says so. Chapter 12 named AVML's compressed output and QEMU's compressed pages.

Measured with dumps of a paused QEMU guest: a `dump-guest-memory -z` (kdump-zlib) file shows only the strings of the pages the compressor could not shrink, and neither Volatility 2.28.2 nor LeechCore 2.23.3 opens it. Compressing real raw images page by page, the share of strings that stay whole was 0.2–5% with zlib and 20–32% with LZO. A QEMU `migrate` stream, contrary to chapter 12, marks as compressed only pages of one repeated byte, so a direct scan sees its strings.

## Decision

The user chose the formats, the streaming method, the failure rules and the columns.

- **kdump (zlib, LZO), AVML and Windows hibernation files are expanded while they are fed to pstrings.** Nothing expanded is written to disk. `hiberfil.sys` is scanned beside the main image; the rule that chooses the main image does not change.
- **The TSV offsets of an expanded file are physical addresses**, one `--segments` line per contiguous physical range. `binary_strings` gets `offset_space` (`file` / `physical`) and `container`. A `search_strings` item whose offset is physical carries `offset_space: "physical"`, and a range on a TSV is not cut at the size of the file.
- **kdump and AVML are read by our own code; LZO and snappy come from `dissect.util`**, which `dissect.target` already brings and which is now a declared dependency. Hibernation files are read through LeechCore in the MemProcFS venv.
- **For a hibernation file, pages without data read as zeros, and this is accepted.** LeechCore (read from its source) opens the format only through `hibr://file=`, maps one range up to the highest address, and returns a page it has no data for as a successful page of zeros. Strings of such pages are absent and offsets stay physical, but a string at the border of such a page can differ from the original: it can be cut, and a UTF-16LE string whose last character has only its first byte before the border gains that character from the first substituted zero (confirmed with pstrings 2026.11.1). Such pages cannot be told from zero pages or counted. These zeros are what LeechCore returns as success; read and decompression errors fail, and its option to zero-fill failed reads (`zeropad_on_fail`) stays off.
- **No fall back to a direct scan.** A main image that cannot be expanded fails the task. A `hiberfil.sys` that cannot is skipped with `W_MEMORY_HIBERFIL_NOT_SCANNED`, because the main image and page files were extracted before this change and must not be lost to a companion that was ignored.
- **Owner lookups answer `unmapped` for expanded files**, since both tools would otherwise take a physical address for a file offset.

## Alternatives Considered

- **Write the expanded raw image into the case and scan that.** Offsets would stay file offsets and analyzers could use it, but it takes as much disk as the highest physical address, holes included.
- **Leave conversion to the operator.** Nothing at hand converts a kdump file.
- **Keep the direct-scan result when expansion fails.** With zlib almost nothing is found, and a partial result reads as "not there".
- **Fail the whole task for an unreadable `hiberfil.sys`.** A wiped or stale file beside a good image would lose strings that are extracted today.
- **libsnappy or another Python package.** `dissect.util` needs no operating-system library on Windows or Linux.

## Consequences

- `runner_version` becomes 4; existing cases extract their strings again.
- Context around a physical offset is read with an offset range of `search_strings`, not with `read_evidence_file`.
- The pure-Python snappy decoder bounds the speed of AVML; it has not been timed on a real image.
- One real `hiberfil.sys` was read before merging (Digital Corpora 2019 Owl, Windows 10 Pro, signature `WAKE`, 8.46 GB, 11.8 GB of address space): no read failed, the run took 1 minute 53 seconds, 15.2 million strings were stored, and 2,000 sampled strings matched what LeechCore reads at their addresses.
- **Not confirmed with real samples:** AVML output from `avml`, a `hiberfil.sys` with the `HIBR` signature, how pages without data come back, LZO kdump, and a kdump of a Windows guest.

## Revisit When

- A real sample contradicts an assumption above.
- Hibernation files are to be analyzed as the main image, or owners are needed for expanded files.
- AVML expansion proves too slow.

## References

- ADR-0085, ADR-0087 (`binary_strings`)
- ADR-0151 (pstrings fork: standard input, `--segments`)
- ADR-0213 (`memprocfs.string_owner`, `string_mappings`)
