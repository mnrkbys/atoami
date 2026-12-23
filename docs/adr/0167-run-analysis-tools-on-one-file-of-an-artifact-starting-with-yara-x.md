# ADR-0167: Run Analysis Tools on One File of an Artifact, Starting with YARA-X and Refusing `include`

- Status: Accepted
- Date: 2026-11-15
- Scope: `docs/mcp/06-evidence-access.md`「ファイルを対象にする解析」, `docs/mcp/07-tool-catalog.md`, `docs/mcp/03-error-model.md`, `docs/mcp/05-open-issues.md`, `docs/design/05-configuration.md`, `docs/design/07-job-scheduler.md`「アドホックジョブ」, `docs/design/09-result-store.md`「`adhoc/`」, `docs/design/11-entrypoints.md` 11.1, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.53

## Context

The tool catalog of ADR-0164 holds only Volatility plugins, whose input is a `memory_dir`. ADR-0166 lets an investigator take a module out of memory as a file. Nothing can analyze that file yet, nor a file extracted from a disk image or registered as a `file_collection`. The user listed the tools to run on such files: YARA, capa, Detect It Easy and FLOSS (`docs/design/12-open-issues.md`).

All of them read one file and print a result. Adding them needs three things the Volatility jobs do not have: a way to name a file as the input, an acceptance that does not depend on a memory analysis, and columns that are known before the tool runs (a Volatility plugin's columns come from its own header line).

YARA is the first tool because it serves both discovery and analysis, and because its successor, YARA-X, is one self-contained executable for Windows, Linux x86_64 and Linux aarch64, like the tools `setup-tools` already pins. Classic YARA is in maintenance mode and publishes only Windows binaries.

YARA-X 1.23.0 was tried on Linux. A rule file with `include "/etc/hostname"` made `yr` read that file and print its first line in the error message. No option disables `include`.

## Decision

1. **A file-targeted analysis job names one file by `artifact_id` and `path`**, with the addressing and path closure of `read_evidence_file`. `path` is required for file tools and refused for memory tools. A directory is refused.
2. **It is accepted without a memory warm-up**, on any artifact `read_evidence_file` can read. Before the tool starts, the worker verifies integrity by the rule `read_evidence_file` uses: the one file when the artifact has a trustworthy integrity table, the whole artifact otherwise (ADR-0041). It records the SHA-256 of the file itself either way.
3. **`extract` and `prune-extracted` are excluded against file jobs** the way deleting operations are: each refuses while a job on an extracted artifact of its hosts is active, and a job on any extracted artifact of the case is refused while one of them holds the case lock. The acceptance judges by the holder's operation alone: the lock's `write_hosts` is empty for both, because it names the hosts whose normalized stores are written, and its meaning is left as it is. A finished job's result stays while the artifact's definition stays, and goes when the definition goes.
4. **File jobs are counted against their own limit**, `mcp.adhoc.files.max_concurrent`, apart from the Volatility jobs.
5. **A file tool's columns are declared in the catalog.**
6. **`yara_x.scan` takes the rule source as an argument**, up to 256 KiB, compiles it with `yr compile` and scans with the compiled rules. A rule that does not compile ends the job as `E_ADHOC_RULES_INVALID`, with the compiler's message.
7. **A rule source that contains the string `include` anywhere is refused at acceptance.**
8. **A row is one matched pattern of one matched rule**: the rule, its tags, the pattern identifier, the offset and the matched data.
9. **`setup-tools` installs YARA-X as `yara_x`**, pinned by version and SHA-256 per platform, as `pstrings` and `rg` are.

## Alternatives Considered

- **Tell an `include` statement apart by parsing comments, strings and regular expressions.** It would accept rules that merely mention the word. Rejected: a regular expression that holds a quotation mark makes a simple scanner see a string where YARA sees none, and an `include` after it is hidden. Any difference between that scanner and YARA's own lexer is a way to read a file outside the evidence. Refusing the substring cannot be bypassed, because the keyword has to appear literally; a rule that searches for the text can use a hex string.
- **Take rules only from a directory the operator configures**, named by the request. The operator would vouch for the content, and large rule collections would not travel in a request. Deferred, not rejected: it needs a setting, a listing and a rule for `include` inside trusted rules. An investigator writing a rule for the case at hand needs the inline form first.
- **Use classic YARA, or the `yara-python` that Volatility's environment already has.** Rejected: classic YARA ships no Linux binary and is in maintenance mode, and running a scan inside Volatility's environment would tie a file tool to the memory tool's installation.
- **Accept a directory and scan every file in it.** The common way to run a rule set over a collection. Deferred: the integrity check, the path closure of every file and the provenance of each row grow with it, and one file per job keeps `basis` exact.
- **Let a file job read from an offset**, so that a PE embedded in the middle of a dumped region can be analyzed. Deferred to carving (ADR-0166): YARA scans the whole file and finds the embedded module anyway, and the tools that need a file starting with `MZ` are not in the catalog yet.
- **Share one concurrency limit with the Volatility jobs.** One number to explain. Rejected: a job that reads an 8 GB image and a job that reads one file use different resources, and later file tools need gigabytes of memory per file (`docs/design/12-open-issues.md`), which wants its own limit.
- **Compile the rules synchronously at acceptance**, to answer a syntax error at once. Rejected for now: acceptance would start an external tool inside the server's request, which no acceptance does today. The job fails within a second and names the error.
- **Return the PE module data (`yr dump`) as rows in the same change.** Deferred: the output is a nested document, and how a nested result becomes rows has to be decided once for this, capa, FLOSS and Detect It Easy.

## Consequences

- A file dumped from memory, extracted from a disk image or collected by another tool can be scanned with YARA rules from the investigation, and the matches can be cited as a `basis`.
- A rule cannot contain `include`, even in a comment or a string.
- `tools.yaml` gains a key, `yara_x`, that no runner requires. A case can be analyzed without it.
- The catalog, the worker and the acceptance now have two families of tools. Capa, FLOSS and Detect It Easy are further declarations of the file family.
- The `tool` enumeration of `start_adhoc_analysis` has ten values, and the tool gains an optional `path` input.

## Revisit When

- Investigators want to run a maintained rule collection that is too large for a request or relies on `include`.
- YARA-X gains an option that disables `include`.
- A file tool needs to read from an offset, or a directory.

## References

- [ADR-0041](0041-narrow-evidence-read-verification-to-the-file-read.md)
- [ADR-0045](0045-pin-setup-tools-artifacts-by-version-and-sha256.md)
- [ADR-0164](0164-generalize-ad-hoc-jobs-into-a-tool-catalog-and-keep-their-results.md)
- [ADR-0166](0166-find-pe-headers-in-process-memory-with-our-own-plugin.md)
- `docs/mcp/06-evidence-access.md`, `docs/design/12-open-issues.md`
