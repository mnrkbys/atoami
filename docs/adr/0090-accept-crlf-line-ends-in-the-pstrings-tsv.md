# ADR-0090: Accept CRLF Line Ends in the pstrings TSV

- Status: Accepted
- Date: 2026-10-23
- Scope: `docs/design/10-normalized-schema.md` 10.10, `docs/design/08-runner-contract.md`「rawの検証」, `docs/mcp/02-query-contract.md`「`search_strings`の契約」, `docs/mcp/07-tool-catalog.md`（`search_strings`）, `docs/design/14-quality-and-ops.md` 14.24

## Context

ADR-0087 keeps the strings of `binary_strings` in the TSV pstrings writes, and ADR-0088 decides how `search_strings` reads it. Both assumed lines end in `\n`, as the Linux build writes them, and 8章「rawの検証」 said so.

The first run on Windows (2026-10-23, `main` = `d6e89e4`, pstrings v0.1.46 `x86_64-pc-windows-msvc`, `Windows_RAM.mem` 8.73 GiB) showed that the Windows build ends every line with `\r\n`. pstrings has no option to choose the line end. The TSV was 2,804,558,973 bytes for 67,853,464 lines; the Linux build's TSV of the same image was about 2.74 GB, one byte per line less.

Nothing refused it. The Runner's check reads a line up to `\n`, and a `\r` at the end of the string field is valid UTF-8, so the TSV was published. `search_strings` then returned every string with a trailing `\r`, from both a pattern search and a range read. With the `\r` removed, the bytes at the returned offsets matched the strings in the image (the first 200,000 lines, all of them), so the extraction itself is right. The CI tests did not see this because the stand-in for pstrings writes `\n`.

A string can never end in `\r`: the two encodings the Runner asks for (`ascii`, `utf16le-ascii`) admit printable ASCII and the tab only (pstrings `-f ascii`, the default). A `\r` just before the `\n` is therefore part of the line end, never of the string.

## Decision

1. **A TSV line ends in `\n` or `\r\n`.** Every reader of the TSV removes the `\n` and then one `\r` before it, if there is one: the Runner's check (`check_tsv`), the binary search of a range (`seek_offset`), the range read (`read_lines`) and the lines ripgrep prints. The two forms may be mixed line by line; nothing depends on which one a file uses.
2. **The TSV is published as pstrings wrote it.** The Runner does not rewrite it to `\n`. `raw_size` is the size of the file as written and `string_count` its number of lines, as before.
3. **A `pattern` holding `\r` is refused** with `E_QUERY_INVALID_PARAM`, like one holding `\n`, a tab or NUL. No string holds a `\r`, so such a pattern could only ever match a line end, and only in a TSV written on Windows.
4. `rules_version` of `PstringsRunner` stays at 2, its current value. The rows and the TSV the Runner writes do not change; what changes is how they are read. A Windows case analyzed before this change is read correctly without a re-run.

## Alternatives Considered

- **Rewrite the TSV to `\n` in the Runner before publishing it.** This keeps the contract of a single line end, but writes the whole TSV a second time: about 2.8 GB and tens of seconds for an 8.7 GiB image, with twice the space in `_tmp/` while it runs (8章「ディスクの使用量」 already lets a dense input exceed the limit). The readers would still need to cope with TSVs already published on Windows, or those cases would have to be re-analyzed.
- **Ask pstrings to write `\n` on every platform and pin the new version.** This removes the difference at its source, but until then every Windows search returns broken strings, and the Runner would still have to refuse or convert a TSV of an older version. It can still be proposed upstream; the readers accepting both forms does not get in the way of that.
- **Refuse a TSV with `\r\n` in the Runner's check.** Then `binary_strings` could not run on Windows at all.

## Consequences

- `search_strings` returns the same strings on Windows and Linux. The Windows TSV is one byte per line larger, which counts against the disk use of 8章 but changes nothing else.
- ripgrep sees the `\r`. A fixed-string search cannot match it, since a pattern holding `\r` is refused. The shape-fixing expression of ADR-0088 (`^[0-9]{20}\t<encoding>\t.*<pattern>`) is not anchored at the line end, so the `\r` does not affect what it matches.
- A cursor's byte position is still the start of a line: the byte before it is `\n` whichever line end the file uses.

## Revisit When

- pstrings gains a way to choose the line end, or writes `\n` on Windows: the readers can keep accepting both, but the note in 8章 about the Windows build can go.
- An encoding is added whose filter admits control characters (for example `-f printable`): then a string could end in `\r`, and the line end has to be told apart some other way.

## References

- [ADR-0087](0087-search-binary-strings-in-the-pstrings-output-with-ripgrep.md)
- [ADR-0088](0088-search-strings-as-a-fixed-literal-unless-it-fits-in-the-other-fields.md)
