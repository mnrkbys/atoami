# ADR-0153: Replace the Two Search Tools with One `search_strings`, Matching with ripgrep and Scanning Other Binaries for the Pattern's Encoded Bytes

- Status: Accepted
- Date: 2026-11-09
- Scope: `docs/mcp/06-evidence-access.md`「`search_strings`」, `docs/mcp/02-query-contract.md`, `docs/mcp/03-error-model.md`, `docs/mcp/05-open-issues.md`, `docs/mcp/07-tool-catalog.md`, `docs/design/02`・`03`・`05`・`08`・`10`・`12`・`14`

## Context

The MCP server had two search tools. `search_evidence` scanned the text files of an artifact line by line with Python's `re` in a worker process, skipped binary files, and returned a `ListEnvelope` cut by a byte budget, a match limit and a timeout, with no way to continue. `search_strings` searched the strings the analysis had extracted from a memory image (`binary_strings`, a TSV per scanned file) with ripgrep, as a literal, and paged with a cursor. Which one to call depended on where a string happened to be stored, the user found the choice confusing (2026-10-22), and `docs/mcp/05-open-issues.md` recorded that the two would be merged. A binary that was not a memory image (a registry hive, an EVTX, an SQLite database, a PE, an ELF, a memory dump) could not be searched for a string at all: `search_evidence` skipped it and `search_strings` had nothing for it.

ADR-0042 had measured ripgrep against the Python worker (18 to 160 times faster), listed every difference in dialect, encoding, line ends and limits, and proposed switching `search_evidence` to ripgrep's default engine (its Option A). It stayed `Proposed` because the dialect change needed the user's judgement.

The user decided (2026-11-06 to 09):

- one tool replaces both; neither old contract is kept;
- matching is ripgrep's, so ADR-0042's Option A is adopted (the Rust `regex` dialect, no fallback to Python);
- a file that has a pre-extracted TSV (the main image and page files of a `memory_dir`) is searched through the TSV, with a deadline but no byte budget;
- any other binary is not extracted to anything: the pattern is turned into its bytes in each encoding (UTF-8, UTF-16LE, CP932) and the file is scanned for those bytes, and only the text around a hit is decoded and returned;
- the targets are what `search_evidence` searched (registered, profile, ad-hoc and dump artifacts and memory images; not `disk_image` and nothing without a body);
- results tell a line from a string by `kind`, and the cursor is (artifact, file, byte position);
- the TSV keeps one file per scanned file for both encodings; it is split when an encoding is added;
- the tool is named `search_strings`, and the pattern is a literal by default with `regex: true` for a regular expression, which applies to text lines and TSV strings only;
- a non-ASCII pattern finds nothing in a memory image's TSV (which holds ASCII strings only), and the response says so with a warning;
- `search_strings` has no `encoding` filter; each item carries its encoding;
- every call is recorded as an evidence access (`evidence_search`) at the default log level, including one that reads only TSVs.

Unallocated space and more encodings for memory images are a later stage (`docs/design/12-open-issues.md`).

## Decision

**One tool, `search_strings`, searches the files of a host's artifacts for a pattern. How each file is read depends on the file:**

| File | Read as | Item `kind` | Byte budget |
| --- | --- | --- | --- |
| a file with a committed `binary_strings` row (a memory image, a page file) | its TSV, as `search_strings` did (ADR-0087, ADR-0088) | `string` | not applied; the deadline bounds it |
| a file the server classifies as text (`evidence_text.classify`) | lines, in the encoding the server decided (ADR-0042) | `line` | applied |
| any other file, literal pattern | its bytes, for the pattern's bytes in UTF-8, UTF-16LE and CP932 | `string` | applied |
| any other file, `regex: true` | not searched; listed in `skipped_binary` with `W_EVIDENCE_SEARCH_BINARY_SKIPPED` | — | — |

- **Matching.** ripgrep (`tools.rg`) does all matching. A literal is searched as a fixed string; `regex: true` takes the Rust `regex` dialect. Case is ignored by default. There is no Python engine and no fallback: an installation without ripgrep answers a pattern search with `E_QUERY_TOOL_UNAVAILABLE` (the range listing of a TSV, which reads no pattern, still works).
- **The direct scan.** The server encodes the literal in each encoding (an encoding that cannot represent it is left out; identical byte sequences are searched once and labelled `utf8`), expands each character to its upper- and lower-case forms when case is ignored, and gives ripgrep one byte-level alternation (`(?-u)`) in multiline mode with byte offsets. One ripgrep run covers all encodings. A synthetic 64 MiB file with hits in all three encodings took 0.02 s (ripgrep 15.2.0, 2026-11-09). What is returned for a hit is the run of printable characters around it in the hit's encoding, bounded on each side.
- **A regular expression over a TSV** is wrapped so it can match only in the string field (`^[0-9]{20}\t[^\t]+\t.*?(?:<regex>)`, the shape ADR-0088 already uses). `$` then means the end of the string, but `^` and `\A` still mean the start of the TSV line and never match at the start of a string. ripgrep cannot match against one field, so this is stated in the contract rather than worked around. The wrapper is only sound when the caller's expression cannot close the group around it, and ripgrep cannot tell: it wraps each `-e` value in a group of its own, so `foo)|(?:ASCII` compiles. The server therefore checks that the parentheses outside escapes and character classes pair up, and refuses the `x` flag outright, because its `#` comments can hide a parenthesis from any check short of a full Rust `regex` parser. A hand-written scanner that tracked the `x` flag was tried during implementation and left gaps after two fixes. Both rules apply to every regular expression, not only to TSV searches, so one pattern is accepted or refused the same way for every file.
- **Paging.** The result is a `PagedEnvelope`. The cursor holds the artifact, the file and the byte position to resume from (in the TSV for a TSV file, in the file otherwise), and binds the request, the set of target artifacts and the generation of the participating `binary_strings` stores. Reaching the byte budget ends the page with a continuation cursor instead of `truncated: true`; a hit belongs to the page in which its first byte lies. The deadline is an error (`E_EVIDENCE_SEARCH_TIMEOUT`), as it was for both tools, because what was found before it is not known to be complete.
- **Errors and warnings** are merged: `E_QUERY_STRINGS_TIMEOUT` and `W_EVIDENCE_SEARCH_TRUNCATED` go away; `E_EVIDENCE_SEARCH_TIMEOUT`, `E_QUERY_TOOL_UNAVAILABLE`, `W_EVIDENCE_SEARCH_BINARY_SKIPPED` and the store errors of the TSV path stay; `W_EVIDENCE_SEARCH_MEMORY_ASCII_ONLY` is new.
- **Name.** `search_strings` follows the catalogue's plural nouns (`list_hosts`, `query_records`). `search_string` was considered and rejected because "search string" reads as the query text itself. The name now carries a different contract from the one ADR-0085, ADR-0087 and ADR-0088 describe; those records are left as written.

ADR-0042 is superseded by this ADR: its Option A is what this ADR adopts for text files, and its limit design is replaced by the paging above.

## Alternatives Considered

### Keep two tools and describe the difference better

No change to the contracts. It does not remove the choice the user found confusing, and it leaves every binary outside memory images unsearchable.

### Extract strings from every binary into a TSV during the run

The memory-image approach for all files. The output would be as large as the strings of every hive, EVTX and dump, written for every case whether searched or not, and an encoding added later would need every file read again. Scanning for the pattern's bytes costs nothing until a search is made and covers all three encodings at once. The user chose the direct scan.

### Search regular expressions in binaries as UTF-8 bytes

ripgrep can run a regular expression over raw bytes, but only as UTF-8 (and ASCII); there is no general way to turn a regular expression into its UTF-16LE or CP932 form. A regular expression would then find a string in one encoding and silently miss it in the others. The user chose to skip binaries for `regex: true` and say so.

### Scan a memory image directly when the pattern is not ASCII

The TSV holds ASCII strings only, so a Japanese pattern cannot be found through it. Scanning an 8 to 32 GB image under a 1 GiB budget would take dozens of pages per search. The user chose to warn and to add encodings to the extraction later.

### Split the TSV by encoding now

It would let an encoding be added without rewriting the existing files, but no encoding is added in this stage, and splitting changes the TSV and reruns every case. It can be done together with the first added encoding.

### Return partial results at the deadline

With a cursor, a page could end at the deadline and continue from where ripgrep had reached. ripgrep reports progress only at the end of a file or at a match, so a long stretch without a hit could leave no position to resume from. The byte budget already ends pages at a known position, so the deadline stays an error.

## Consequences

### Positive

- One tool for every string question; the description no longer has to explain when to use which.
- Binaries other than memory images (hives, EVTX, SQLite, PE, ELF, dumps) become searchable for UTF-8, UTF-16LE and CP932 strings without storing anything.
- Text search gets ripgrep's speed (ADR-0042), and a search that runs past the byte budget can be continued instead of being cut off.
- The worker process and its ReDoS handling go away; the Rust `regex` engine runs in linear time.

### Negative

- Every caller of the two old tools sees a breaking change: a new input schema and result shape, and the `regex` dialect change listed in ADR-0042 (no lookaround or backreferences, some patterns change meaning silently, a lone `\r` is no longer a line end, the CP932 bytes `0xA0`, `0xFD` to `0xFF` beyond the classifier's sample decode differently).
- A regular expression cannot use `^` or `\A` for the start of a memory string.
- A regular expression cannot use the `x` flag, and one whose parentheses do not pair up is refused even where ripgrep would accept it.
- The direct scan reports hits in byte sequences without knowing the encoding of the surrounding data: a CP932 sequence can match starting at a trail byte, and an ASCII pattern matches inside data in any of the three encodings. Hits are leads to read with `read_evidence_file`, not proof of a string.
- `encoding` can no longer narrow a memory-image search.
- Searching through the TSV is now recorded at the default log level, so `access_log.sqlite` grows with every such search.

## Revisit When

- An encoding is added to the memory-image extraction (split the TSV then), or unallocated space is searched (`docs/design/12-open-issues.md`).
- The deadline is regularly reached by TSV searches with a regular expression (consider the FTS5 index, `docs/design/12-open-issues.md`「文字列の索引（SQLite＋FTS5）」).
- A client needs lookaround or backreferences (ADR-0042, Options C and E).

## References

- ADR-0042 (superseded by this ADR), ADR-0085, ADR-0087, ADR-0088, ADR-0090, ADR-0041
- `docs/mcp/06-evidence-access.md`「`search_strings`」
