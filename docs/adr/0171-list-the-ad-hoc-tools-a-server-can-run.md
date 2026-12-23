# ADR-0171: List the Ad-Hoc Tools a Server Can Run, with Their Choices, in a Tool of Its Own

- Status: Accepted
- Date: 2026-11-16
- Scope: `docs/mcp/07-tool-catalog.md`「`list_adhoc_tools`」「ツール一覧」, `docs/mcp/06-evidence-access.md`「アドホックジョブのツールカタログ」「規則の集まり」, `docs/mcp/05-open-issues.md`, `docs/design/02-architecture.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.56

## Context

ADR-0170 lets `yara_x.scan` select a server-side rule set by name. Three names come from YARA Forge when `setup-tools` installed it; the rest are whatever the operator configured. A client had two ways to learn them: the tool description, which names the three YARA Forge packages whether or not they are installed, and the error of a request with a wrong name, which lists the names in `details.available_rule_sets`.

Looking for other values a client cannot discover found two more.

- The `tool` enumeration of `start_adhoc_analysis` and `start_adhoc_derivation` lists every catalog entry. Whether a tool can run depends on the server: capa, FLOSS, Detect It Easy and YARA-X are optional, and each can be disabled. A client learns that a tool is unavailable only from `E_ADHOC_TOOL_UNAVAILABLE` after submitting a job.
- `start_extraction` takes a `profile` whose names come from the server's extraction profiles, with no listing either.

The tool list is meant to stay stable (`docs/mcp/07-tool-catalog.md`「`tools/list`の安定性」), and each tool description must equal the text quoted in that chapter, which a test checks.

## Decision

1. **Add `list_adhoc_tools`, a discovery tool.** For each catalog entry it returns the tool, its kind, what it takes as input, the artifact types it accepts, whether it needs a current memory analysis, whether this server can run it and why not, and the choices specific to the tool. Today the only such choice is `yara_x.scan`'s rule sets, each with its source, its YARA Forge release and whether its files are present.
2. **It reports what the server's configuration decides, nothing that depends on a case.** Warm-up, the artifact's type and the concurrency limit are still checked when a job is submitted.
3. **It does not start external tools**, so it returns no tool versions, and it returns no paths.
4. **Extraction profile names are left out.** Extraction is not an ad-hoc job; the gap is recorded in `docs/mcp/05-open-issues.md`.

## Alternatives Considered

- **Keep discovery by error.** No new tool. Rejected: a client has to submit a request it knows to be wrong, and a tool's unavailability still shows only after a job is submitted.
- **Return the rule sets from `list_adhoc_jobs`.** No new tool. Rejected by the user's choice of a separate tool: `list_adhoc_jobs` lists a case's jobs, and server configuration would be a different kind of information in the same result.
- **A tool that lists only rule sets.** Smallest. Rejected: it would be specific to YARA, leave the availability of tools undiscoverable, and the next tool with choices would need another one.
- **One tool for every server-dependent choice, including extraction profiles.** One call for everything. Rejected for now: it mixes the ad-hoc catalog with extraction, and widens this change beyond the ad-hoc tools.
- **Write the available names into the tool description at server start.** No call needed. Rejected: descriptions would vary by server, which breaks the rule that the code's description equals the chapter's text, and a client that caches `tools/list` would keep stale names.
- **Narrow the `tool` enumeration in the input schema to the tools available on the server.** Invalid calls become unrepresentable. Rejected: the schema would change with the configuration, against the stability of `tools/list`, and an unavailable tool would surface as a protocol error with no reason.
- **Run each external tool to report its version.** Rejected: listing would start up to five processes each time, and the version that matters is the one recorded with each result.

## Consequences

- A client can check, before submitting, which ad-hoc tools a server has and which rule set names it can pass.
- The number of MCP tools goes from 21 to 22, past the guideline of about 20 in view; the tool is small and discovery-only.
- A new catalog entry appears in `list_adhoc_tools` with no change to the tool. A tool that gains server-dependent choices adds them to its own entry.
- Extraction profile names remain undiscoverable over MCP.

## Revisit When

- Another tool gains choices that depend on the server.
- Extraction profiles need to be discoverable.
- Clients support dynamic tool lists well enough that narrowing the schema per server becomes reasonable.

## References

- [ADR-0164](0164-generalize-ad-hoc-jobs-into-a-tool-catalog-and-keep-their-results.md)
- [ADR-0169](0169-add-pe-information-detect-it-easy-capa-and-floss-as-file-tools.md)
- [ADR-0170](0170-select-server-side-yara-rule-sets-by-name-and-scan-a-directory.md)
- `docs/mcp/07-tool-catalog.md`, `docs/mcp/06-evidence-access.md`, `docs/mcp/05-open-issues.md`
