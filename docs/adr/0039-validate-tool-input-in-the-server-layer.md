# ADR-0039: Validate Tool Input in the Server's Shared Layer

- Status: Accepted
- Date: 2026-10-05
- Scope: `docs/mcp/03-error-model.md`, `docs/mcp/07-tool-catalog.md`, `docs/design/14-quality-and-ops.md`, `artifact_processor/mcp/tools.py`, `artifact_processor/mcp/server.py`

## Context

`docs/mcp/03-error-model.md` splits input errors by where the constraint is written. What the input schema can express (type, enum, `required`) fails as a protocol error before the handler runs. What it cannot express (an unknown parameter name, a value range that comes from configuration) is checked by the tool and fails as a tool error that names the valid parameters. The input schemas never declare `additionalProperties: false`, so that the second kind stays the tool's to report. The chapter stated that the SDK performs the first check.

The installed SDK (`mcp` 2.2.0) does not. Neither its low-level `Server` nor `MCPServer` compares `tools/call` arguments with the published input schema. The low-level server passes them to the handler as sent. `MCPServer` validates them against a model built from the function signature and reports a violation as a tool result with `isError: true` and free text. So the boundary rule, and the checks VAL-001 to VAL-003 that follow from it, could not hold on the SDK's own behaviour.

## Decision

**The server's shared layer validates every call's arguments against the tool's published input schema before the handler runs, and answers a violation with the JSON-RPC `INVALID_PARAMS` error.** It is one function in `artifact_processor/mcp/tools.py`, called from the dispatcher in `server.py`, and it uses `jsonschema` against the same schema that `tools/list` returns. Unknown parameter names and configured value ranges stay with the tool, as before.

The server is built on the SDK's low-level `Server`, with a static, ordered tool list, so the dispatcher is already ours. The externally visible behaviour is the one `docs/mcp/03-error-model.md` defines. Only the statement of who produces the protocol error changes.

## Alternatives Considered

### A. Accept the SDK's high-level behaviour and change the contract

Use `MCPServer`, let it report a type violation as an `isError` text result, and rewrite the boundary rule and VAL-001 to VAL-003 to match. Rejected. The rule rests on a division of labour: a missing parameter is prevented by the declaration, and a misspelled one is corrected by the response. With text results for schema violations, the model can no longer tell a call that never matched the schema from a business error that carries a code and `details`, and the schema-derived errors lose the structure the rest of the error model gives them.

### B. Declare `additionalProperties: false` and let schema validation reject unknown names

Rejected. This is the opposite choice of the one the error model already makes. It would turn the misspelled-name case into a bare protocol error that cannot carry the list of valid parameters.

### C. Wait for the SDK to validate

Rejected. The server would ship with the boundary unenforced, which is the silent contract drift the validation tests exist to prevent.

## Consequences

### Positive

- The boundary rule and VAL-001 to VAL-007 hold as written. A protocol error means the same thing on every transport, because the check does not depend on the SDK.
- The validated schema is the published one, so what a client reads in `tools/list` is what is enforced.

### Negative

- The project owns this check. `jsonschema` is declared as a direct dependency, and so is `anyio`, which the dispatcher uses to run handlers off the event loop.
- If the SDK later validates arguments itself, the same call is checked twice.

## Revisit When

The SDK validates `tools/call` arguments against the input schema and reports a violation as `INVALID_PARAMS`. The shared-layer check is then redundant and should be removed, keeping the tests that pin the behaviour.

## References

- `docs/mcp/03-error-model.md`「どちらになるかを決める境界」
- `docs/design/14-quality-and-ops.md` 14.8「入力検証の境界」
- `mcp` 2.2.0: `mcp/server/lowlevel/server.py`, `mcp/server/mcpserver/server.py`
