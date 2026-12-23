# ADR-0206: Return a Tool Error as TextContent Only, Without `structuredContent`

- Status: Accepted
- Date: 2026-11-25
- Scope: `docs/mcp/01-api-overview.md`「バージョニング」, `docs/mcp/03-error-model.md`「ツールエラーの形」, `docs/mcp/07-tool-catalog.md`「結果の表現」, `docs/design/14-quality-and-ops.md` 14.8節

## Context

Every tool declares an `outputSchema` generated from its success model, and returns its success result as `structuredContent` with the same JSON in a TextContent. A tool error (`isError: true`) was returned the same way: the error object (`error_code`, `message`, `details`) went into `structuredContent` and into a TextContent. That `structuredContent` does not match the tool's `outputSchema`, which describes only the success shape.

The IR03 run with OpenCode 1.19 and a local model (`ir03-qwen1`, 2026-11-25) hit this. OpenCode's MCP client is the TypeScript SDK, whose `callTool` validates `structuredContent` against the output schema whenever `structuredContent` is present, regardless of `isError`, and throws `-32602 Structured content does not match the tool's output schema` when it does not match. 76 of the run's 84 errors arrived that way. The investigator never saw an `error_code`, a `suggested_fields` list or a next-step message; it concluded that `cyberchef.bake` rejects recipes of more than one operation and gave up decoding a registry value. The same SDK accepts an error result that has no `structuredContent` (it rejects a missing `structuredContent` only when `isError` is false).

The Python SDK (2.2) skips validation for an error result in its client, and its own high-level server returns a tool error as TextContent only. The clients used in earlier runs (Claude Code, Codex) did not surface the problem.

## Decision

1. **A tool error carries no `structuredContent`.** The error object is serialized into a single TextContent, with `isError: true`. Its shape (`error_code`, `message`, `details`) does not change.
2. **Whenever `structuredContent` is returned, it conforms to the tool's `outputSchema`.** Only success results return it, and the contract test checks both that a success result conforms and that an error result has none (MCPT-008), and that an error result is one TextContent holding the error object (MCPT-010).

## Alternatives Considered

- **Make each `outputSchema` the union of the success shape and the error shape, and keep the error object in `structuredContent`.** This keeps a typed error for clients that read `structuredContent`. Rejected: every tool's schema would become a union, so the schema a model or client reads no longer says plainly what a success returns; `details` admits extra keys, so validation of the union is loose; and it contradicts the rule that `outputSchema` describes only the success result, on which the success-shape contract test rests.
- **Leave the result as it is and document that clients validating error results are unsupported.** Rejected: the TypeScript SDK is the reference client library, and a client that validates per its schema is not at fault. The error is what lets a model correct its next call (`docs/mcp/03-error-model.md`), so losing it defeats the error model.

## Consequences

- OpenCode and other TypeScript-SDK clients receive the error object and its next step.
- This is a breaking change of the result representation, which `docs/mcp/01-api-overview.md`「バージョニング」 now lists among breaking changes alongside tool names, required inputs and `outputSchema`. The server is unreleased, so no compatibility layer is kept.
- A client that read the error object from `structuredContent` must read the TextContent instead. Whether Claude Code and Codex still show the error as before is checked in the next IR03 runs.
- Tests that read an error from `structuredContent` read the TextContent's JSON instead.

## Revisit When

- The MCP specification defines a typed error result or an error schema for tools.

## References

- `docs/mcp/01-api-overview.md`「バージョニング」
- `docs/mcp/03-error-model.md`「ツールエラーの形」
- `docs/mcp/07-tool-catalog.md`「結果の表現」
- `docs/design/14-quality-and-ops.md` 14.8節 MCPT-008〜010
