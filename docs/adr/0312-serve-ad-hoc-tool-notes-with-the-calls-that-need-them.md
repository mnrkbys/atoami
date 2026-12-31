# ADR-0312: Serve Ad-hoc Tool Notes With the Calls That Need Them

## Status

Accepted

## Context

`start_adhoc_analysis` and `start_adhoc_derivation` described every tool's arguments and reading notes in their schema.
Claude Code cuts a tool description after 4,096 characters, and Codex removes every description from an input schema
larger than 5,000 bytes of compact JSON. One of the two clients therefore lost the notes wherever they were put.

## Decision

The catalog declaration of each tool holds `usage` (the arguments) and `result_notes` (how to read the result). They
are returned by `list_adhoc_tools` when `tool` is given, `usage` by a refusal of the arguments, `result_notes` by every
page of `get_adhoc_result` and, for a derivation, by `get_operation_status`. Tool descriptions keep only what choosing
a tool needs, and every input schema stays within 5,000 bytes.

The notes are on every page because a reader can start from a later cursor and a result can have no rows. A derivation
has no result pages and can register nothing, so its notes are on the operation status.

## Consequences

A caller makes one `list_adhoc_tools` call before a tool it has not used. Result pages of a few tools grow by a few
kilobytes. Responses only gain fields.
