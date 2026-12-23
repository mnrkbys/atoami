# ADR-0183: Run CyberChef Recipes as an Ad-Hoc Tool, on a File Range or a Value from the Request

- Status: Accepted
- Date: 2026-11-18
- Scope: `docs/mcp/06-evidence-access.md`「アドホックジョブのツールカタログ」「CyberChef（`cyberchef.bake`）」, `docs/mcp/03-error-model.md`, `docs/design/05-configuration.md`, `docs/design/11-entrypoints.md`「CyberChefの導入」, `docs/design/14-quality-and-ops.md` 14.58, `docs/design/12-open-issues.md`

## Context

In eleven of the thirteen GUIDE-006 runs of 2026-11-16 to 18, the agent needed a transformation the server does not offer: Base64 and gzip in a PowerShell script block (event 4104), a registry value holding UTF-16LE text as Base64, a one-byte XOR over a configuration block in a DLL dumped from memory, a shellcode stager whose address it decoded by hand. It decoded them by reading hex and working the bytes out itself, and lowered its confidence where it could not.

`docs/design/12-open-issues.md` had recorded the direction the user agreed to on 2026-11-16: run CyberChef (GCHQ, Apache-2.0) in the server as an ad-hoc tool; take the input from a file of an artifact and a byte range, never data from outside the evidence; keep text results as rows and binary results as `derived_files`; allow operations by an allowlist; pin Node.js through `setup-tools`. Three points were left open: which operations work in CyberChef's Node API, how to decide between rows and a file, and how to install Node.js.

The GUIDE-006 runs showed a gap in the input rule. Most of the values the agent wanted to decode were row values (an event's `details`, a registry value, a `search_strings` string), whose byte position in the EVTX file or hive the agent has no way to know.

## Decision

1. One tool name, `cyberchef.bake`, declared for both kinds of job. `start_adhoc_analysis` returns the output as text rows (`line`, `text`); output that is not text fails with `E_ADHOC_OUTPUT_NOT_TEXT`, naming the derivation job or a `To Hex`/`To Hexdump` step. `start_adhoc_derivation` writes the output bytes as a `derived_files` artifact for YARA, PE information, capa and FLOSS. The caller chooses.
2. An output that is a list of files (`Unzip`, `Untar`, `Extract Files`) is accepted only from the recipe's last operation, because the Node API turns each file into one byte when it hands a list to the next operation. A derivation writes each file under the path its name gives, inside the artifact's `files/`; an analysis fails with `E_ADHOC_OUTPUT_NOT_TEXT`. The runner script writes the files under numbered names and reports the names; the worker, not the script, turns a name into a path. A name that is absolute, holds `.`, `..`, an empty element or a control character, or cannot be a file name on the server's OS is not written, nor is a later name that lands on a path already written (compared without case, as on Windows); each is reported in `dump_failures` with `W_ADHOC_DUMP_PARTIAL`. A name is never rewritten, since a rewritten name could match another file of the list. The number of files is limited by `max_output_files` (10,000). CyberChef hands over only names and contents: times, attributes and links are lost, and `Untar` shortens paths longer than 100 bytes.
3. Input is either a range of an evidence file (`artifact_id`, `path`, `offset`, `length`, verified and hashed like the other file tools), or a value in the request (`args.input`, `input_encoding` of `utf8`/`hex`/`base64`, up to 64 KiB). A request value still names the `artifact_id` it came from, which places a derived file on that host; the server does not check that the value is there. The value is kept only in the job's `job.json` and is gone when the job is deleted; the permanent records (operation log, access log, the derived artifact's definition) and the paged results keep its encoding, size and hash. The result says `source: request`.
4. The recipe is CyberChef's own JSON (`[{op, args}]`, as "Save recipe" writes it), 1 to 32 operations and at most 16 KiB. Its arguments can hold keys, so the permanent records keep only the operation names and the recipe's hash and size; the full recipe stays in `job.json` and the results. Every operation of the pinned version's Node API is allowed except the two that reach the network (`HTTP request`, `DNS over HTTPS`). The Node API already lacks the flow-control operations and a few browser-only ones.
5. The worker runs a small bundled script under Node.js with the permission model on (read only the script, CyberChef and the job's request and input files; write only the job's output and result files; no child processes), a process memory limit set by the OS (Linux `RLIMIT_DATA`, Windows a job object's process memory limit; the V8 heap gets half of it), and a timeout. A single operation such as a decompression allocates its buffers before any output size can be checked, so only a process limit bounds the peak. `RLIMIT_AS` is not used: V8 reserves a large read-only virtual range at start-up, and an address-space limit stops Node.js from starting. If the limit cannot be set, Node.js is not started and the job fails; running without it could exhaust the host's memory and take down other work on it. The script also stops a recipe as soon as an output passes the output-size limit, for analysis as well as derivation. An analysis row holds at most 2,000 characters, a longer line continuing in further rows, so a page of results stays readable. CyberChef's own error text reaches the caller as `tool_error` in `get_operation_status`, read from `job.json`, because it can quote input or argument values (the user accepted that, 2026-11-18); the permanent finish record keeps only the operation name and the error type. Node.js diagnostics stay in the job directory.
6. `setup-tools install --tool cyberchef` installs Node.js from the lock (official archives, SHA-256 pinned; 26 LTS now) and CyberChef with `npm ci --omit=dev --ignore-scripts` from a `package-lock.json` kept in the repository, so every package is checked against its integrity hash. Upgrading CyberChef is a repository change that also reviews the operation list.

## Alternatives Considered

- **No process memory limit, relying on the input limits and the job concurrency.** A decompression bomb inside the input limit could still exhaust the host. The user chose an OS limit (2026-11-18), on the condition that Node.js runs under it; that is checked first in the implementation.

- **Only a file range as input** (the recorded direction). It keeps every input inside the evidence, but leaves the most common need unmet: the agent cannot locate a row value in the file it came from.
- **Point at a row and column instead of passing the value.** The strongest provenance, but normalized rows have no stable identifier the MCP exposes (only ad-hoc result rows do, for `basis`), and the values sit inside `details` JSON. It would need both before CyberChef could use it.
- **Decide rows or file from the output type.** One tool, but it would let a reading call add evidence to the case, against the split between reading and adding tools.
- **Allow operations by category, or one by one.** Narrower, but a category list drops operations the investigation needs in other categories, and a hand-picked list stops the agent at an operation nobody foresaw. With the network operations removed, what remains transforms bytes in memory.
- **Refuse a list of more than one file, or write the files flat.** Simpler, but an archive is a common container of evidence (the user, 2026-11-18), and flat names lose the directory structure that tells where each file sat.
- **Unpack archives with a dedicated tool such as 7-Zip.** Keeps times, attributes and long paths and reads more formats, but it is another installed tool with a design of its own; it is recorded as an open issue, and CyberChef covers the archives that turn up inside decoded values.
- **Run CyberChef from `read_evidence_file`.** Rejected in ADR-0181: the only need there was a hexdump, which that ADR added.

## Consequences

- Node.js becomes an optional dependency, installed and pinned like the other ad-hoc tools; without it `cyberchef.bake` is `E_ADHOC_TOOL_UNAVAILABLE` and nothing else changes.
- A request value is evidence the agent copied, not evidence the server read. Its provenance is weaker than a file range's, and the result says so.
- `npm ci` needs the npm registry at install time.

## Revisit When

- A pinned CyberChef version adds an operation that reaches the network, or a dependency needs an install script.
- Normalized rows gain stable identifiers, which would let the input point at a row value instead of carrying it.

## References

- ADR-0092
- ADR-0164
- ADR-0168
- ADR-0181
- [CyberChef Node API](https://github.com/gchq/CyberChef/wiki/Node-API)
