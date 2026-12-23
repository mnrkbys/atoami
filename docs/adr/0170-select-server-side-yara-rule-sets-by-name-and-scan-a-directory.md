# ADR-0170: Select Server-Side YARA Rule Sets by Name, and Scan a Directory of an Artifact

- Status: Accepted
- Date: 2026-11-16
- Scope: `docs/mcp/06-evidence-access.md`「YARA-X」の「規則の集まり」「ディレクトリの走査」, `docs/mcp/07-tool-catalog.md`, `docs/mcp/03-error-model.md`, `docs/design/02-architecture.md`, `docs/design/05-configuration.md`, `docs/design/11-entrypoints.md` 11.1「YARA Forgeの導入」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.56

## Context

`yara_x.scan` (ADR-0167) takes the rule source in the request, up to 256 KiB, refuses the string `include`, and scans one file. That serves a rule an investigator writes for the case at hand. ADR-0167 deferred two things investigators also do: running a maintained rule collection, which is far larger than a request and may rely on `include`, and running rules over a whole collection of files.

YARA Forge publishes three packages of public rules selected by quality (`core`, `extended`, `full`), each one `.yar` file, in a release tagged by date and rebuilt daily. They were tried with the pinned YARA-X 1.23.0 on the release of 2026-11-15:

- `core` has 5,089 rules and `full` 11,852. All three compile, with warnings only, in 1.1 to 3.0 seconds; compiling `full` uses about 0.5 GB of memory. None contains an `include` statement.
- Scanning three small files with `full` took 0.25 seconds. Scanning one 3.8 GB file with `core` took 59 seconds and mapped the whole file into memory.

`yr scan` can walk a directory itself (`--recursive`) and can read the targets from a list (`--scan-list`). Its ndjson output carries the path of each matched file and, with `--print-meta`, the rule's metadata.

`yara_x.scan` did not return metadata, because the caller had written the rule. With a server-side collection the caller does not hold the rules.

An artifact can contain symbolic links. The evidence tools resolve every path and refuse one that leaves the artifact (`docs/mcp/06-evidence-access.md`「対象範囲とパス閉包」).

## Decision

1. **`yara_x.scan` takes exactly one of `rules` and `rule_set`.** `rule_set` is a name. A request cannot pass a path.
2. **The names come from two places.** `forge-core`, `forge-extended` and `forge-full` are the YARA Forge packages that `setup-tools` installed. Any other name is a key of `mcp.adhoc.yara.rule_sets`, whose value is a rule file or a directory of rule files that the operator maintains. A name the server does not have is refused, with the available names in the error.
3. **`setup-tools` installs YARA Forge as `yara_forge`**, pinned by release tag and SHA-256 like the tools. It keeps only the three rule files, and when `yr` is installed it compiles them before publishing.
4. **Rules the operator placed may use `include`.** The refusal of the string stays for `rules`.
5. **Each job compiles the rule set and records the SHA-256 of the compiled rules.** The result names the rule set, that hash and, for YARA Forge, its release. `yr`'s diagnostics for a rule set that does not compile stay in the server's log and are not returned, because they quote the paths of the rule files.
6. **Rows gain `path` and `meta`.** `meta` joins every metadata entry of the rule as `key=value`, in the order and form `yr` printed them.
7. **`path` may be a directory, or omitted for the whole artifact, for `yara_x.scan` only.** One job scans every regular file below it, within one artifact.
8. **The worker lists the files and passes them with `--scan-list`.** It applies the path closure of the evidence tools, so a link that leaves the artifact is not scanned. `yr`'s own recursion is not used.
9. **Every file is verified before `yr` starts, by the rule `search_strings` uses.** A mismatch or an unreadable file fails the job. The timeout of a directory job counts from the start of verification.

## Alternatives Considered

- **Only YARA Forge, or only operator-configured rule sets.** Fewer moving parts. Rejected by the user: the first leaves an organization's own rules without a home on the server, and the second leaves pinning and updating the most common public collection to each operator.
- **Let the request name a path on the server.** No configuration. Rejected: a caller-supplied path that `yr` reads and quotes in its diagnostics is the file-reading channel ADR-0167 closed.
- **Lift the 256 KiB limit and the `include` refusal for `rules`.** Rejected: a 19 MB rule file would travel in every request and be stored in every job directory, and `include` in caller-supplied text reads files outside the evidence.
- **Return fixed metadata columns** (`description`, `author`, `reference`, `score`). Readable and sortable. Rejected by the user: the keys are a convention of YARA Forge, and an operator's rules that use other keys would lose them.
- **A separate tool that returns a rule's source or metadata by name.** No repeated text on rows. Rejected: a second call for every match, to learn what the first one found.
- **Record the hash of the rule files.** It needs no compilation to compute. Rejected: an `include` reads files the hash would not cover, so a result could change under the same recorded value. The compiled output of YARA-X 1.23.0 was the same for the same rules wherever they were placed.
- **Copy a rule set into the job directory and compile it there**, so that diagnostics name only relative paths. Rejected: `include` paths would have to be rewritten or the included files found and copied, and 19 MB would be stored with every job.
- **Compile a rule set once and cache it.** Saves up to three seconds per job. Rejected for now: the cache would need invalidation when the rules or `yr` change, for a cost that is small beside a scan.
- **Scan a whole host in one job.** Wider reach. Rejected by the user: a job's input is one artifact everywhere else, and exclusion against deletion and extraction, integrity verification and the shape of the result would have to be rebuilt around several.
- **Use `yr scan --recursive`.** No listing in the worker. Rejected: `yr` would follow a link out of the artifact, and the server could not say which files it read.
- **Skip files that fail verification or cannot be read, and report them as warnings.** A large directory would not fail on one file. Rejected: a result that silently lacks some files reads as "nothing matched there". The request can be narrowed to a directory that verifies.
- **Verify files as `yr` reaches them.** No second pass over the data. Rejected: `yr` reads the list itself and in parallel, so the worker cannot interleave; and `search_strings` already verifies before it scans.
- **A new tool, `yara_x.scan_dir`.** The columns of `yara_x.scan` would not change. Rejected: the rows are the same matches, and a file job's row is a directory job's row with one path.

## Consequences

- An investigator can run a public rule collection over a carved file, or over every file extracted from a disk image, and see what each matched rule is for.
- `yara_x.scan` rows have two more columns. A caller that reads rows by column name is unaffected.
- A rule set's `meta` is text written by third parties. It is returned under the same content-trust marking as evidence-derived values.
- A directory job reads every file twice, once to verify and once to scan, and fails as a whole when one file does not verify.
- Scanning a `memory_dir` this way maps multi-gigabyte images into memory; `windows.vadyarascan.VadYaraScan` remains the tool for process memory.
- `setup-tools` has eleven targets, and `tools.yaml` gains `yara_forge`, a directory rather than an executable.
- YARA Forge changes daily. The pinned release changes only when the lock is updated, and each result records which one it used.

## Revisit When

- Compiling the rule set becomes a noticeable share of many short jobs.
- Investigators need one scan across the artifacts of a host.
- A directory job routinely fails because of single unreadable files.
- Other file tools need to run over a directory.

## References

- [ADR-0041](0041-narrow-evidence-read-verification-to-the-file-read.md)
- [ADR-0045](0045-pin-setup-tools-artifacts-by-version-and-sha256.md)
- [ADR-0130](0130-warn-on-stale-rules-digest-and-scope-reanalyze-by-capability.md)
- [ADR-0167](0167-run-analysis-tools-on-one-file-of-an-artifact-starting-with-yara-x.md)
- [ADR-0169](0169-add-pe-information-detect-it-easy-capa-and-floss-as-file-tools.md)
- `docs/mcp/06-evidence-access.md`, `docs/design/11-entrypoints.md`, `docs/design/12-open-issues.md`
