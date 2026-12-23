# ADR-0113: Confirm the Prefetch Executable's Full Path by the File's Hash, and Keep Reading Prefetch In-House on Linux

- Status: Accepted
- Date: 2026-10-29
- Scope: `docs/design/10-normalized-schema.md` 10.4「prefetch_execution」「パスのハッシュによる確認」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.32, `artifact_processor/runners/prefetch/`

## Context

`prefetch_execution` derives `detected_full_path` from the files a prefetch file lists as loaded. The candidates are the `.exe`, `.scr` and `.com` entries whose name equals the executable's name, or starts with it when the 30-character name was cut. One candidate becomes the path. With two or more, the path stays NULL and `details.path_match_candidates` lists them. PECmdRunner (Windows) and SccaPrefetchRunner (Linux, which reads the file in-house) share this rule.

PECmd 2026.10 added a stronger check. Windows names a prefetch file, and stores in its header, a hash of the executable's NT device path. PECmd recomputes that hash for each candidate and reports the candidate whose hash matches, with `PathValidated`. Windows 10 and later store the path as `\VOLUME{…}\…`, while Windows hashed `\DEVICE\HARDDISKVOLUME<n>\…`, and `n` is not recorded. PECmd therefore tries `n` from 1 to 255. The algorithm is in PECmd's `ExecutablePathResolver` and the Prefetch library's `PrefetchHash` (MIT licensed, read on 2026-10-29). libscca documents the same hashes.

The two were compared on 2026-10-29 on the Lenovo ThinkPad reference image (492 readable version-30 files):

- Every column both produce agrees on every file: executable name, hash, run count, size, the eight run times to 100 ns, the loaded files and the volumes. The fixes PECmd 2026.10 made (file references off by one from version 23, version-30 metrics, 48-bit MFT numbers) are in data the project does not store.
- `detected_full_path` equals PECmd's `FullPath` on 462 files. On 263 of them, PECmd's `PathValidated` is true.
- On 18 files, two or more candidates remained, so the path was NULL. PECmd's hash picked exactly one candidate, and in every case that candidate was among ours.
- On 11 files, neither could decide. On 1, neither had a candidate.

Chapter 12 had left open whether Linux should switch to PECmd, which runs on Linux from 2026.10, once the two had been compared.

## Decision

**Confirm the full path by recomputing the prefetch hash.** The user approved this. After the name rule finds candidates, each one is hashed: as written, and with `\VOLUME{…}` replaced by `\DEVICE\HARDDISKVOLUME1` to `255`. The algorithm is the one for the file's format version (17, or 23 and later). The result is compared with `pf_hash`.

- One candidate: it stays the path, and the new `details.full_path_validated` records whether the hash matched.
- Two or more candidates, exactly one matching: that one becomes the path, `full_path_validated` is `true`, and the candidate list is kept.
- Otherwise: as before.

PECmdRunner computes this itself rather than using PECmd's `FullPath` and `PathValidated`, so the two runners keep filling the same columns by the same rule.

**Do not apply Unicode case mapping; upper-case ASCII letters only.** Windows hashes the upper-cased device path, and it records the loaded files already upper-cased by its own table. On the reference image, none of 47,136 recorded paths had a lower-case letter outside the volume GUID. So the recorded path is hashed as written, with ASCII `a`–`z` upper-cased as a safeguard. PECmd upper-cases with .NET's `ToUpperInvariant`, and Python's `str.upper` would be the obvious substitute. Both follow a Unicode version that changes with the runtime: the review found U+0264, which Unicode 16.0 maps and 15.1 does not. Two reworks that tried to match .NET did not converge. Using a case table at all would make the result depend on the host's Python. The approach here matches Windows for what Windows records and gives the same result everywhere. A non-ASCII lower-case letter left in a record, which was not observed, would only make the hash not match.

**Linux keeps SccaPrefetchRunner.** The user approved this. The comparison found no difference in the data the project stores. With the hash check above, the in-house reader produces the one thing PECmd 2026.10 added. Switching would add a .NET dependency to Linux prefetch analysis and gain nothing.

## Alternatives Considered

### Use PECmd's `FullPath` and `PathValidated` on Windows only

Rejected. The same image would get different `detected_full_path` values on Windows and Linux. PECmd also falls back to `.tmp` and `.bin` candidates, which the project's rule excludes.

### Switch Linux to PECmd

Rejected by the user, for the reasons above.

### Store the validation as a column

Not chosen. It is a property of how `detected_full_path` was chosen, alongside `path_match_candidates`, which already lives in `details`.

## Consequences

- On the reference image, 18 more rows get a `detected_full_path`. 263 rows that already had one are marked as confirmed.
- A single candidate that does not match still becomes the path, marked `false`. This is expected for hosting processes such as `svchost.exe`, whose hash includes part of the command line.
- Output changes, so the `rules_version` of both prefetch runners goes up and existing cases re-run their prefetch tasks (ADR-0060).

## Revisit When

- Windows changes the prefetch hash or the device path it hashes.
- A volume number above 255 occurs.

## References

- ADR-0027: Select Runners by Execution Platform in `config.yaml`
- ADR-0038: Read the Prefetch Structures with ctypes
- ADR-0060: Rerun a Runner Whose Rules Version Changed
- ADR-0105: Follow EZ Tools to .NET 10, and Pin the Unsigned Native Libraries by SHA-256
- EricZimmerman/PECmd `PECmd/ExecutablePathResolver.cs`; EricZimmerman/Prefetch `Prefetch/PrefetchHash.cs` (read 2026-10-29)
- libyal/libscca, "Windows Prefetch File (PF) format", section on the prefetch hash
