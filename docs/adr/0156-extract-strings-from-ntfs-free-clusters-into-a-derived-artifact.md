# ADR-0156: Extract the Strings of NTFS Free Clusters into a Derived Artifact That `search_strings` Reads

- Status: Accepted
- Date: 2026-11-11
- Scope: `docs/design/15-disk-image-extraction.md` 15.4 (「未確保領域の文字列」), 15.6, 15.10, 15.11, `docs/design/03`・`04`・`11`・`12`・`14`, `docs/mcp/06-evidence-access.md`「`search_strings`」

## Context

`search_strings` (ADR-0153) searches the files of every registered artifact and, for memory images, the strings `binary_strings` extracted ahead of time (ADR-0087). Nothing reaches the unallocated space of a disk image: the extract stage only copies files (15.4), and chapter 12 left the unallocated area out of scope with a note that it should be a generate-type target of the extract profile, because whether to search it is known before `run` and the answer is normally yes (ADR-0092 separated it from MCP-driven dumps).

The unallocated space is too large to copy. In `Windows 10 x64 Malware Analysis.E01` the NTFS volume is 99.7 GiB, of which 53.8 GiB is free in 761 runs (median 14 clusters, largest 12.4 million), and only 12.5% of the free bytes are zero. The pstrings fork (ADR-0151) reads a stream from standard input and accepts `--segments`, a list of physically separate ranges, each with an owned part and an extension a string may run into, and never lets a string cross into the next range. With it the free ranges can be streamed out of `ImageSource` into one pstrings process without writing them anywhere.

A prototype on that image (reading `$Bitmap`, one segment per free run with a 64 KiB extension, `-e ascii,utf16le-ascii`, one TSV per encoding) took 472 seconds for the 53.9 GiB (117 MiB/s, decompressing the E01 in Python; a cold read measured 46 MiB/s), and wrote 4.37 GB of ASCII strings (107.9 million lines) and 0.30 GB of UTF-16LE strings (5.3 million lines), peak RSS 529 MiB. ripgrep finds a literal in both files in 1–3 seconds and a regular expression confined to the string field in about 10 seconds, within the 30-second page deadline of `search_strings`.

Opening the image from the MCP server was rejected when ad-hoc extraction was designed (15.4「アドホック抽出」): container access and FDE keys stay inside the extract stage.

## Decision

The user chose the recommended option in each case.

- **A generate-type target `generate: unallocated_strings` in the extract profile** streams the NTFS free clusters of the volume through pstrings and registers the result as a derived artifact of the new type `unallocated_strings`, one per volume. The default Windows profile has it, so every extraction of a Windows volume produces it.
- **The range is the clusters `$Bitmap` marks free**, one segment per run, owned = the run, extension = the next 64 KiB of the volume (whatever it holds), cut at the end of the volume. File slack, space outside the partitions, other filesystems and volumes no profile matches are not searched in this version (chapter 12).
- **The artifact holds the pstrings output as written, one TSV per encoding** (`strings-ascii.tsv`, `strings-utf16le-ascii.tsv`, with the same line format as `binary_strings`), and the segment list given to pstrings (`segments.tsv`). Offsets are byte positions on the volume. The encodings are the two `binary_strings` uses; splitting by encoding lets a later version add an encoding by extracting only that one.
- **The extract stage checks the TSVs as `PstringsRunner` checks its raw output** before publishing them through the usual staging. A failure (pstrings missing, failing, or writing an invalid TSV) skips this target with `W_EXTRACT_GENERATE_FAILED` and does not stop the other targets. An artifact an earlier extraction produced is kept as it was, and the volume's `failed_targets[]` in the manifest keeps the next `extract` from being a no-op, so it retries without `--force` once the tool is fixed.
- **`search_strings` reads these TSVs directly**, with the same matching as the memory-image TSVs (literal, confined regular expression, binary search for an offset range, `pattern` omitted to list a range). There is no Runner and no Capability; `unallocated_strings` is a reference-only type like `memory_dump`. The TSV is not hashed before each search, as for memory images; its size is checked against the extract manifest instead, and the artifact's registered hash binds cursors so that a regenerated TSV is not read from an old position.
- **The context of a match is the neighbouring strings from the TSV (an offset range).** No tool reads the raw bytes around a volume offset in this version.
- `extract` reads `tools.pstrings` from `--tools-config` (default `config/tools.yaml`), like `run`.

## Alternatives Considered

- **Register the TSVs in `binary_strings` through `PstringsRunner`.** It reuses the memory-image path, but the Runner publishes raw output into the Capability directory, so tens of gigabytes would be copied (or hard-linked, which needs the two directories on one filesystem) for a Runner that does no work, and the store generation and query observation machinery would cover files the extract stage already publishes atomically.
- **Write the free clusters out as a file and scan it in `run`.** The copy is as large as the free space (hundreds of gigabytes on real disks), and nothing else reads it.
- **Produce the strings only on request (a separate profile or option).** Every extraction would stay shorter, but the decision is known before `run` and normally yes, and an investigator who needs the strings later would have to extract again.
- **Include file slack and the space outside the partitions now.** Slack needs a range per file and multiplies the segments; space outside the partitions has disk offsets, not volume offsets, and needs output outside the per-volume layout. Both can be added as further ranges later.
- **Read the raw bytes around a match from the MCP server.** It would open the image outside the extract stage. A later version can design a byte-range job on the extract side.
- **Index the strings with SQLite FTS5.** Searches on the prototype output are within the deadline; the index would add a store as large as the TSVs and a long write (12章「文字列の索引」).

## Consequences

- `unallocated_strings` is a new artifact type, generated only by `extract`; `add-artifact` refuses it.
- `W_EXTRACT_GENERATE_FAILED` is a new warning code. `W_EVIDENCE_SEARCH_MEMORY_ASCII_ONLY` keeps its name and now also covers these TSVs.
- Extraction of a Windows volume takes longer by roughly the free space divided by the read speed (8 minutes for 54 GiB here; hours for a large, mostly free disk), and the case grows by about 9% of the free space.
- An existing case's next `extract` finds a changed profile and adds the new artifact.
- Regenerating the TSVs after `prune-extracted` must reproduce the recorded bytes. Another pstrings version or another OS can write different bytes (Windows ends lines with `\r\n`); then the check stops with `E_EXTRACT_HASH_MISMATCH`, and the artifact must be deleted and extracted again.
- The manifest gains `volumes[].failed_targets[]`.
- Item offsets of these TSVs are volume offsets; the partition comes from the artifact.

## Revisit When

- Searches on real cases regularly hit the page deadline (consider the FTS5 index).
- Investigations need slack, space outside the partitions, ext4/XFS, data volumes, the raw bytes around a match, or encodings beyond ASCII.
- FDE volumes are supported (the target must run inside the unlocked volume like the copy targets).

## References

- ADR-0085, ADR-0087, ADR-0088, ADR-0090 (`binary_strings` and its TSV)
- ADR-0151 (pstrings fork: standard input, `--segments`)
- ADR-0153 (`search_strings`)
- ADR-0092 (dumps, separated from the unallocated space)
