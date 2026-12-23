# ADR-0188: Search Regular Expressions in Binaries as Bytes, with a Byte Range

- Status: Accepted
- Date: 2026-11-19
- Scope: `docs/mcp/06-evidence-access.md`「バイナリの正規表現」「結果」, `docs/mcp/07-tool-catalog.md`「`search_strings`」, `docs/mcp/03-error-model.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`

## Context

`search_strings` reads three kinds of file. Text is matched line by line, the memory image and unallocated space through the strings extracted from them (a TSV), and every other binary by the bytes of a literal in UTF-8, UTF-16LE and CP932. With `regex: true` it does not read a binary at all and answers with `W_EVIDENCE_SEARCH_BINARY_SKIPPED` (ADR-0153). A derived artifact (`derived_files`: a dumped region, a carved PE) is such a binary.

In 12 of 17 blind investigation runs the investigator called `search_strings` with `regex: true` on a dumped binary and got nothing but the warning; GUIDE-006 had shown it twice before. They searched again with a literal, or read hex and decoded it by hand. The byte range (`offset_from`, `offset_to`) already exists for a directly scanned binary, so with a regular expression there is nothing left to build for reading the strings of a range except that the expression is refused.

ADR-0153 refused it for one reason: a regular expression cannot be rewritten into its UTF-16LE or CP932 form, and running it as UTF-8 only would find a string in one encoding and silently miss it in the others. The user chose to skip and to say so. The alternative the candidate in `docs/design/12-open-issues.md` named, extracting strings from every derived file when it is registered, costs time and space for files that may be several gigabytes, and fixes the encodings at extraction.

Measured with ripgrep 15.2.0 on dumps of the reference images (the timings and hit counts by the implementer of the groundwork, 2026-11-19; the matching rules below re-checked on a synthetic file): a raw-byte regular expression over a 4 MB VAD dump took about 0.01 s, over a 384 MB region 0.06 s (a URL) to 1.31 s (an IPv4 address). A UTF-16LE string is not matched by an ordinary expression over raw bytes (3,092 raw URL hits against 3,932 after string extraction); an expression written with `\x00` between the characters matches (2,061 hits). `h\x00t\x00t\x00p\x00`, `(?-u:\x83\x41)` and `https?://[a-z.]+/[a-z]` all compile and match in the same Unicode-enabled dialect that text and TSV use. An expression of low entropy (an IPv4 address) gives many false positives, such as OIDs.

## Decision

1. **`regex: true` scans a binary.** The expression is matched against the file's bytes through the existing direct scan: the verification, pages, deadline, byte range and batching of small files. Nothing is extracted or stored.
2. **The unit of matching is the line.** ripgrep runs in line mode (`-a --encoding none`, output read per match as in Decision 8, no `-U`): a match never crosses `0x0A`, `^` and `$` are line anchors, and `(?s-u:.)` does not match `0x0A`. The parts of 8 MiB that are read end at a line boundary (after the last `0x0A` in the part; at 8 MiB when the part has none); a line longer than 8 MiB is cut every 8 MiB and each piece is a line. Because the parts are lines, the result does not depend on parts, pages, `limit`, the byte budget or the cursor, nothing overlaps and nothing is dropped; for a file whose lines are at most 8 MiB it equals `rg -a --encoding none` over the file. The start of a byte range starts a line. A match is at most 8 MiB. Zero-length matches are not hits.
3. **ripgrep's automatic BOM conversion is turned off** (`--encoding none`) for every direct scan, literal ones included: a part or a range that starts with `FF FE` would otherwise be transcoded and reported at positions and with contents that are not the file's.
4. **The dialect is the one every other file uses**, Unicode enabled, with the same refusals (`x` flag, unpaired parentheses, line breaks, NUL, length), so one `pattern` is accepted or refused alike for every file. Bytes are written `(?-u:\xNN)`; `\x00` is one byte. `ignore_case` is ripgrep's `-i`, which also folds `(?-u:\x41)`.
5. **The caller says how the text is encoded, by writing the bytes.** A run of ASCII literal characters matches UTF-8 and the ASCII part of CP932 and not UTF-16LE, for which `\x00` goes between the characters; an expression with `.` or a class can match the zero bytes. The tool description, the guide and the chapter say so.
6. **A hit's `encoding` is how the matched bytes read**: `utf16le` when the match is at least 4 bytes, of even length, with every odd byte zero; `utf8` otherwise. `text` is the match with the printable run around it, decoded that way (at most 2000 characters, `W_EVIDENCE_TRUNCATED`).
7. **`W_EVIDENCE_SEARCH_BINARY_SKIPPED` and `skipped_binary` are removed**, the code from the error vocabulary and the key from the `outputSchema`. The contract is not released yet, so nothing is kept reserved.
8. **ripgrep's output is read one match at a time** (`--only-matching --byte-offset`; `-0 --with-filename` for batches), not as `--json`: a JSON message carries every match of a line, which for an 8 MiB line of dense matches is hundreds of megabytes (a line of 65,536 `a` already gave a 3,254,720-byte message). Memory is bounded by one match, and ripgrep is stopped when the page has its `limit` hits and the one after them. Zero-length matches ripgrep prints are read and dropped.
9. **The cursor resumes at the start of a line (or piece) with the number of matches already returned from it**, and the line is matched again from its start; the position of the next match is never made the start of ripgrep's input, because `\b`, `^` and leftmost matching would then give a different result (`AxAB` with `\bAB|A`: `0..1` and `2..3` whole, `2..4` from the cut at 2). The first line (or piece) of a page is read whole even if it is larger than `max_scan_bytes`, so that a page always advances; lines read again for the cursor count in `scanned_bytes`.
10. **Resuming costs the matches already returned, and the cost is bounded by the deadline.** A page that cannot get past the matches it returned before in one dense line within the call's deadline ends as `E_EVIDENCE_SEARCH_TIMEOUT` with the artifact, the path, the line's offset and the number skipped; the caller narrows with `offset_from` or a more selective expression. The first page of a search stops ripgrep once it has `limit` hits and the one after them, counting only matches of at least one byte; the time still includes the scan up to the first such match and the zero-length outputs before it (`A|x*` gave 65,537 zero-length outputs before the first usable match), so it is not set by `limit` alone.
11. **The batch output is parsed as bytes**: the path up to the first NUL, the offset up to `:`, the match up to the line feed, with only that line feed removed (a POSIX path can hold a line feed, a match can hold CR and NUL).
12. **The strings of a range are read with an expression** (`[ -~]{6,}`, `(?:[ -~]\x00){6,}`) and the existing range. `pattern` stays required for anything but a TSV.

## User Decisions

Decided by the user on 2026-11-19, each the option recommended here after the design review.

- **C1. The `encoding` of a regex hit** is inferred from the matched bytes, `utf16le` or `utf8` (Decision 6). Always `bytes` would leave `text` of a UTF-16LE hit full of NUL characters and add a value no client knows; a caller-chosen argument is exact but asks the caller to know the encoding of a string they are looking for.
- **C2. UTF-16LE is searched by the caller writing the bytes**, `\x00` between the characters (Decision 5). A `wide: true` argument would rewrite the caller's expression, whose gaps (groups, classes, escapes, quantifiers) were the reason ADR-0153 refused to re-encode per charset.
- **C3. `W_EVIDENCE_SEARCH_BINARY_SKIPPED` and `skipped_binary` are removed outright** (Decision 7). The contract is unreleased, so no client can depend on them, and a name kept for compatibility would be a code nothing returns. The first version of this record kept them reserved; the user decided on 2026-11-19 to remove them.
- **C4. The dialect is the one every other file uses**, Unicode enabled (Decision 4): one rule for acceptance, and classes such as `[^\s]` stop at an invalid byte. A bytes mode would refuse `\p{L}` or a non-ASCII literal valid for text for a binary alone.
- **C5. The unit of matching is the line**, a line over 8 MiB cut every 8 MiB, a match never crossing `0x0A` or a cut (Decision 2). Measured with ripgrep 15.2.0, a fixed overlap between parts cannot give a maximum match length and does not keep chunked results equal to whole-file results (a greedy expression is found again in the next part, a fixed-length one is not found in a fragment, and `\b`, `^` and `\A` change at an arbitrary cut). A setting for the 8 MiB was not added, and refusing expressions that can match more than a limit is not computable without parsing Rust `regex` syntax, which ADR-0153 already found too costly.

## Alternatives Considered

- **Extract the strings of each derived file into a TSV when it is registered** (the candidate of `docs/design/12-open-issues.md`). Regular expressions and ranges would follow the memory image's rules, but extraction is paid for every derived file whether or not it is searched, the TSV is ASCII only, and an encoding added later needs every file read again; the reasons ADR-0153 gave against extracting all binaries.
- **Keep skipping regular expressions on binaries.** The state before: the investigator's usual first call fails and the failure has been the most frequent one in the blind runs.
- **Run the expression as UTF-8 only without saying so.** Rejected in ADR-0153: it hides misses. Here the miss is stated in the description and the chapter, and the caller can write the other encodings, which is the difference.
- **Decode the file as UTF-16LE with ripgrep's `-E utf-16le`.** ripgrep reports offsets in the transcoded text, so a hit could not be pointed at in the file.
- **Convert the expression automatically to UTF-16LE.** See C2.
- **A separate tool for the strings of a range.** `floss.strings` returns static strings of a whole file with offsets, and the range of `search_strings` with an expression already returns the printable runs of any part of a file; a second tool would overlap it.

## Consequences

- An investigator can search a dumped or carved binary with a regular expression and read the strings of a range with one tool. A regular expression written for text finds ASCII and UTF-8 in a binary and misses UTF-16LE until `\x00` is written between the characters; the description says so where the model reads it.
- `W_EVIDENCE_SEARCH_BINARY_SKIPPED` and the top-level `skipped_binary` are gone from the contract (C3).
- The direct literal scan also starts passing `--encoding none`, which fixes a hit position that was wrong when a part or a range began with a BOM's bytes.
- A regular expression over a large binary costs up to about 1.3 s for 384 MB for a low-entropy expression (measured by the groundwork), and is bounded by the same byte budget and deadline as the literal scan.
- Low-entropy expressions give many hits in binary data. The guide advises narrowing with a range or a longer expression.
- ADR-0153's decision on regular expressions and binaries is replaced; the rest of that record stands.

## Revisit When

- The blind runs show investigators still missing UTF-16LE strings with regular expressions written without `\x00` (then C2 (b) or an `encoding` argument).
- A real search needs a match longer than 8 MiB, or crossing a line.
- ripgrep gains a way to give a regular expression a maximum match length.

## References

- ADR-0042, ADR-0087, ADR-0088, ADR-0153 (the replaced decision), ADR-0154
- ADR-0166, ADR-0168 (dumped and carved `derived_files`), ADR-0185
- `docs/mcp/06-evidence-access.md`「`search_strings`」, `docs/design/12-open-issues.md`
