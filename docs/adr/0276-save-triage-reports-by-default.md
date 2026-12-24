# ADR-0276: Save Triage Reports by Default

- Status: Accepted
- Date: 2026-12-24
- Scope: `forensic-triage` skill

## Context

A user could leave a conversation believing they could reopen a report when the only copy was in the chat. ADR-0260 makes the investigation record optional at the server. The skill can choose when to use it.

## Decision

Save each requested report in its case by default. Announce the destination and the option to decline before investigating. Confirm publication with the investigation ID and report number. Keep detailed recording of intermediate work and follow-up answers opt-in.

## Alternatives Considered

Requiring a separate save request leaves omissions easy to miss. Recording every exchange adds approval prompts and retains more potentially sensitive material than a report requires.

## Consequences

A new conversation can recover a saved report until the case is deleted. It cannot recover unrecorded follow-ups. Long reports may take several writes, and unpublished sections can remain after a failure.

## Revisit When

Reconsider the workflow if clients repeatedly fail to send complete reports or users need to recover unsaved follow-ups.

## References

- [ADR-0260](0260-keep-the-investigation-record-on-the-server-with-every-report-as-a-milestone.md)
- [Triage workflow](../forensic-triage.md)
