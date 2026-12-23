# ADR-0234: Bundle the Forensic Method in the Client Skill

- Status: Accepted
- Date: 2026-12-04
- Scope: forensic triage skill distribution

## Context

Investigators can have access to MCP alone. They can receive instructions at startup while lacking shell access and a way to open supporting files. The repository also needs a readable, reviewable forensic method. Blind-case observations used to refine the method disclose answers.

## Decision

Generate the installable skill from the reviewed methodology and a short client workflow at maintenance time. Include the investigative text in the entry point and omit evaluation notes. Distribute the generated files together. Use conversational checkpoints by default and a local SQLite ledger when available.

## Alternatives Considered

Linking to repository documents requires access to the checkout. Maintaining separate client copies invites drift. Serving a skill through MCP would require a public server change and corresponding client support. Making a local ledger mandatory would exclude an MCP-only investigator.

## Consequences

The entry point is longer. Investigators can use its OS-specific sections selectively. Maintainers regenerate after edits and check for drift. Tool-specific retrieval advice continues to come from the running server.

## Revisit When

Compare context use and coverage in an approved blind evaluation, or revisit distribution if supported clients gain a common skill delivery mechanism.

## References

[Investigation skill design](../forensic-triage.md)
