# ADR-0151: Take pstrings from Our Fork

- Status: Accepted
- Date: 2026-11-09
- Scope: `config/setup-tools.yaml`, `config/setup-tools.lock.yaml`, `artifact_processor/tool_setup/settings.py`, `docs/design/05`・`08`・`12`

## Context

`PstringsRunner` extracts the strings of a memory image with pstrings, pinned at 0.1.46 from https://github.com/herosi/pstrings (ADR-0085, ADR-0087, ADR-0045). Pull requests sent upstream have not been merged, and the next steps need what 0.1.46 lacks:

- The strings of a disk image's unallocated space (chapter 12) are to be extracted without writing that space out as a file. 0.1.46 reads only regular files: a pipe fails with `Error: not a regular file`, and there is no way to give a range of a file or to keep physically separate runs apart.
- With `-e utf16le` and `-e utf16le-ascii` together, 0.1.46 prints lines holding only a line break and prints the same line twice. Extracting more encodings, as chapter 12 plans, needs both fixed.

The user forked pstrings to https://github.com/mnrkbys/pstrings and released v2026.11.0 (calendar versioning). It reads standard input including a pipe with bounded memory and no temporary copy of the input; `--offset`/`--length` extract the strings starting in a range of a file; `--segments` describes standard input as segments from unrelated places, with an owned part and an extension; `-o` with `{encoding}` writes one output per encoding; and it fixes the two faults above and several that made output depend on the chunk size.

We checked v2026.11.0 against the acceptance list written for the fork, on a 4 MiB synthetic file (ASCII, UTF-16LE at even and odd offsets, CP932 and UTF-8 Japanese, odd length) and about 100 MB of shared libraries:

- With the options `PstringsRunner` uses (`-e ascii,utf16le-ascii`), the output is byte for byte the same as 0.1.46's on both inputs (79,062 and 849,501 lines).
- Standard input gives the same output as the file. Splitting a file into 8 to 13 ranges at random and odd offsets gives the same output as extracting it at once, for five encoding settings including CP932 and UTF-16LE with Japanese filters. Segments, `--extend-limit`, rejected segment declarations, the two-encoding fix and per-encoding output behave as asked (52 of 52 checks).
- Feeding 2 GB through a pipe peaks at 634 MiB (229 MiB at 100 MB, 597 MiB at 500 MB) with 12 workers; SIGTERM on a stalled pipe ends the run in 0.55 s and leaves nothing in `--temp-dir`.
- The Windows build still ends lines with `\r\n` and otherwise gives the same output as the Linux build, from a file, from a pipe and split into ranges.

## Decision

- **Install pstrings from the fork.** `setup-tools` takes the latest release of https://github.com/mnrkbys/pstrings, and the lock pins v2026.11.0 by SHA-256 as before (ADR-0045). The archive and executable names keep the form `pstrings-v<version>-<target>`, so the rules of chapter 11 do not change.
- **`PstringsRunner`'s `runner_version` stays at 2.** A tool version is not a runner version (chapter 8「Runner自身の版」), and the runner's output does not change: same options, same lines. Existing cases are not rerun.
- The runner's invocation does not change in this step. Standard input, ranges and segments are for the unallocated space and additional encodings, designed separately.

## Alternatives Considered

- **Stay on 0.1.46 and wait for upstream.** The pull requests have not been merged, and the unallocated space would have to be written out as a file of hundreds of gigabytes, or not searched.
- **Write our own extractor.** pstrings' parallel scanning, encodings and character filters would have to be redone, and the strings of existing cases would change in ways we would have to compare again.
- **Patch 0.1.46 locally at install time.** It would hide the change from the pinned artifact and its SHA-256; a released fork is pinned and verified like any other tool.

## Consequences

- The project depends on the fork being maintained; the user maintains it.
- Upstream changes reach us only when merged into the fork.
- The aarch64 Linux build is pinned but not checked here, as before.

## Revisit When

- Upstream merges the features and fixes the fork carries, so that the upstream release can be pinned again.

## References

- https://github.com/mnrkbys/pstrings/releases/tag/v2026.11.0
- ADR-0045 (pinning setup-tools artifacts), ADR-0085 and ADR-0087 (pstrings and its TSV), ADR-0090 (CRLF line ends)
