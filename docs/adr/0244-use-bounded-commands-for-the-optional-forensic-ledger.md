# ADR-0244: Use Bounded Commands for the Optional Forensic Ledger

- Status: Superseded by ADR-0260
- Date: 2026-12-07
- Scope: Client skill's optional local case ledger

## Context

The skill provides conversational checkpoints and an optional SQLite ledger. Investigators using that ledger write SQL and page through all observations before reporting. The current blind evaluations run without a shell and have not exercised the ledger. A small-context local model can lose findings, indicators, or evidence references on a single-host investigation. A model that can carry the conversational checkpoints may need no ledger across dozens of hosts.

Mecha Hayabusa's Japanese skill uses validated state and a check at its report generator, with Hayabusa CSVs as its input. This skill investigates multiple MCP evidence types and can report through conversation. Enforcing a gate would require control of the report path. ADR-0175 deferred server-side state tools because they would add a public contract. This proposal draws on validated entry and pre-report checks, with no imported implementation. Mecha Hayabusa publishes its repository under the GNU Affero General Public License version 3. [Mecha Hayabusa `investigate_jp`](https://github.com/Yamato-Security/mecha-hayabusa/tree/main/skill/investigate_jp) · [Mecha Hayabusa license](https://github.com/Yamato-Security/mecha-hayabusa/blob/main/LICENSE)

## Decision

Keep conversational checkpoints as the default. Extend the optional SQLite ledger for clients with shell access, Python, and writable output. Bundle a small set of commands with fixed inputs, a summary of outstanding work, and paged access to cited evidence. Commit observations and references in one update. Use a stable coverage row with separately listed searches so the investigator can add results without loading or replacing accumulated history.

Check local references and coverage before assembling a report from the ledger. Preserve the reasons and next checks for partial reports. Investigators assess evidence and search coverage with either path, including the MCP-only path under ADR-0234. Version the new format so existing files can be kept and read with the instructions shipped with them. The design gives the location of the prior instructions and schema.

## Alternatives Considered

Conversational checkpoints alone avoid file upkeep and suit investigations that fit in the available context. Markdown or JSON notes can persist beyond any one conversation. A model editing them freely still has to preserve references and track past searches, and a long note can be expensive to read. A command layer that validates and selectively reads those formats would need to implement facilities available in SQLite. Keeping the old ledger reduces change for existing investigations but leaves manual SQL and full observation reads. A gate at the server or harness would require a wider contract and control of where reports are produced.

## Consequences

Small-context investigators can resume from counts and identifiers. They can read referenced observations without replaying all recorded evidence. The bundled script and schema require maintenance. Reference checks still leave the investigator responsible for what each source means and whether the searches covered the intended scope. Existing investigations can finish with their original files and procedures.

## Revisit When

Evaluate a small-context model on an interrupted single-host investigation and a multi-host conclusion. Compare context read on resumption, recoverable evidence references, disclosed gaps, and recording effort across conversation, notes, and the ledger. The current blind evaluations do not establish the benefit of the proposed workflow.

## References

- ケース台帳 (`docs/forensic-case-ledger.md`, removed by ADR-0260)
- [ADR-0175](0175-add-the-disk-topics-and-require-a-coverage-list.md)
- [ADR-0234](0234-bundle-the-forensic-method-in-the-client-skill.md)
