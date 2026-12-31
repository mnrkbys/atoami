# ADR-0315: Link Observation Markers of a Report to Their Sources

## Status

Proposed

## Context

An exported report (ADR-0313) holds the cited observations in its appendix, but the source column of a table in the text,
such as "Security 7495", is plain text and leads nowhere. The text is not tied to an observation.

## Decision

A writer puts `[obs:<observation id>]` after a source in the text. `export-report` turns it into a link to that
observation in the appendix only when the section cites it, directly or through a finding or candidate version it names.
Markers in code and headings, and ids the section does not cite, stay text. Nothing is guessed from other text. Only rows
that already have a recorded observation get a marker. `view: check` reports markers that would stay text.

## Alternatives Considered

- Matching "Security 7495" against observation locators: a wrong link is worse than none, and the forms are free.
- `[o2]` without a prefix: an observation id is free enough (`1`, `INFO`) to collide with bracketed text.
- Markdown links: links are off in the converter, and other viewers would show a dead target.
- Recording an observation for every row of a timeline: it would lengthen every investigation.
- Failing the export or the publish on an unresolved marker: the report is still readable as text.

## Consequences

The marker is visible in the chat and in the Markdown report. The server cannot tell that a cited observation is the
wrong one for a row; the writer checks that. Reports without markers are exported as before.
