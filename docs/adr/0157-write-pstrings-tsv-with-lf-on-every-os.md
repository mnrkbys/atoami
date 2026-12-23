# ADR-0157: Write Every pstrings TSV with LF Line Ends, on Every OS

- Status: Accepted
- Date: 2026-11-11
- Scope: `docs/design/08-runner-contract.md`「バイナリの文字列の抽出（PstringsRunner）」, `docs/design/10-normalized-schema.md` 10.10, `docs/design/15-disk-image-extraction.md` 15.4 (「未確保領域の文字列」), 15.9, `docs/design/05`・`14`

## Context

pstrings ended each output line as the OS does (`\n` on Linux, `\r\n` on Windows) and had no option to choose. ADR-0090 made the readers of `binary_strings` accept both and publish the raw TSV as written.

ADR-0156 then made the strings of NTFS free clusters an extracted file (`unallocated_strings`), whose bytes are hashed into the extract manifest and must be reproduced when the files are extracted again after `prune-extracted`. With OS-dependent line ends, a TSV extracted on Linux and re-extracted on Windows (or the reverse) did not match, and chapter 15 could only advise re-extracting on the same OS.

The pstrings fork (ADR-0151) is the user's own. At our request (`--line-ending`, and a stated guarantee that the output does not depend on `-j`, `-c`, the temporary directory, the locale or the environment), the user released v2026.11.1: `--line-ending <lf|crlf|native>`, default `native` (the previous behaviour), with tests pinning that the output is byte-identical whatever the split of the work.

## Decision

- **Take pstrings v2026.11.1, and pass `--line-ending lf` everywhere pstrings writes a TSV**: `PstringsRunner` and the `unallocated_strings` generation. The TSV is then the same bytes on Linux and Windows.
- **Raise `PstringsRunner`'s `runner_version` from 2 to 3** (the user's choice), so every existing case writes its memory-image TSVs again on the next `run`. On Linux the bytes do not change; on Windows the TSVs become LF.
- The readers keep accepting `\r\n` (ADR-0090): a TSV written before this change stays readable until the case is run again.
- Chapter 15 drops the advice to re-extract `unallocated_strings` on the same OS; the same pstrings output is still needed (another version may decode differently).

## Alternatives Considered

- **Keep `runner_version` at 2.** Linux TSVs are already LF, readers accept both, and raw TSVs are not hash-checked, so nothing breaks; Windows cases would turn LF on their next ordinary rerun. The user preferred every case to be uniform at once.
- **Pass `--line-ending lf` only to the `unallocated_strings` generation.** Only that output is hashed, but the two TSV producers would then differ for no reason.
- **Drop the `\r\n` handling in the readers.** TSVs written before the rerun would become unreadable until the case is run again.

## Consequences

- Every case reruns `binary_strings` once on its next `run` (minutes per memory image).
- An `unallocated_strings` artifact extracted on Windows before this change has CRLF TSVs; re-extracting it after `prune-extracted` with v2026.11.1 gives LF and stops with `E_EXTRACT_HASH_MISMATCH`. Delete the artifact and extract again (none existed outside development).
- `setup-tools` pins pstrings v2026.11.1.

## References

- ADR-0090 (accept CRLF in the pstrings TSV)
- ADR-0151 (the pstrings fork)
- ADR-0156 (`unallocated_strings`)
- https://github.com/mnrkbys/pstrings/releases/tag/v2026.11.1
