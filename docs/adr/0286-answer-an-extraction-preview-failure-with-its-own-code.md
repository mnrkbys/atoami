# ADR-0286: Answer a Failed Extraction Preview with Its Own Error Code

- Status: Accepted
- Date: 2026-12-28
- Scope: `docs/mcp/03-error-model.md`「投入系」, `docs/mcp/07-tool-catalog.md`「`start_extraction`」, `docs/design/14-quality-and-ops.md` 14.104

## Context

`start_extraction` with `dry_run` plans the extraction synchronously. When the plan failed, the MCP server answered `E_INTERNAL`: with the CLI's code only inside the message text (a missing image, an unknown profile), or with no code at all (an image that cannot be opened, a damaged `extract_manifest.json`). The caller could not tell what to do next. ADR-0247 recorded this mapping and left it unchanged; this ADR replaces that part.

## Decision

The dry run answers with the code the CLI gives for the same failure. `E_IMAGE_OPEN_FAILED`, `E_IMAGE_UNSUPPORTED_CONTAINER`, `E_EXTRACT_PROFILE_INVALID` and `E_EXTRACT_IO_FAILED` join the MCP tool error codes; `E_INPUT_NOT_FOUND` was already one. They are existing codes of `docs/design/14-quality-and-ops.md`, and a failed real extraction already reports them through `get_operation_status`.

The message is a fixed sentence for each code, because the CLI's messages name paths on the server. The cause goes to the server log. The response shape does not change.

`E_EXTRACT_PATH_TOO_LONG` is not added: a dry run reports a path that is too long as a warning and never fails with it.

## Alternatives Considered

### A. Return the CLI's message as it is

Rejected. It names server paths, which other MCP errors do not expose.

### B. Keep `E_INTERNAL` and improve only the message

Rejected. Clients are told not to branch on text, so the next step would stay unreadable.

## Consequences

The set of tool error codes grows by four. This is an additive change.

## References

- ADR-0247
