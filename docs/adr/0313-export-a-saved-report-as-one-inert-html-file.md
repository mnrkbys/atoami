# ADR-0313: Export a Saved Report as One Inert HTML File

## Status

Accepted

## Context

A report names its sources by place (artifact, record number, line), so checking one needs the case and a client. Reports
also quote evidence, and a Markdown viewer that renders HTML would interpret raw HTML inside a quoted value. The server
already keeps each published report with the observations its sections cite (ADR-0260, ADR-0276).

## Decision

A command line `export-report` writes a saved report as one self-contained HTML file with an appendix of the cited
observations, including the stored row for `row` and `adhoc_row` citations. The server converts a small Markdown subset
itself, escapes every string, and forbids scripts and external loads by a content security policy. Nothing in the report
format, the record or the MCP tools changes.

The page is arranged for reading, not as a dump: the cited observations are grouped under the findings that rest on them,
in time order, with a short place in the source taken from the locator and the declared unique key; the tool call and the
row are folded in `<details>`. A finding's `confidence` is shown as `Basis: …` in grey shades and borders, never in
colours that read as safe or dangerous, and is not mixed up with the High/Medium/Low written in the report text. That
level is shaded in one purple, only in a table cell under a `確度`/`Confidence` heading that holds the word and nothing else
(the user wants it visible at a glance); no other text is searched.

Markdown is parsed with `markdown-it-py` (MIT, with `mdurl`, MIT) with raw HTML, images, links and autolinks off.

The skill's report format gains one rule: a value taken from evidence is written as a code span or a code block, so that a
Markdown viewer shows it as text. This protects the Markdown file only as far as the writer follows it; the HTML export
does not depend on it.

## Alternatives Considered

- A flat appendix of observations in the order the sections cite them: tried first, and read as a list of facts and places
  with no line of argument.
- A display rule per Capability for the place in the source: more readable names (`EventRecordID`), at the cost of a table
  that every new Capability has to extend. The declared unique key is used instead.
- A command that looks up one cited record by its reference: needs the case at reading time, so a reader who was only
  handed the report cannot check it. It can be added later without changing the export.
- The client writes HTML itself: escaping would depend on the model and differ between clients.
- An MCP tool returning the HTML: the whole document would pass through the conversation.
- An own Markdown converter: no new dependency, but tables and nesting are easy to get wrong.

## Consequences

Only saved reports can be exported. A file with records can hold secrets that appear in command lines or settings; it says
so, and `--without-records` leaves them out. A citation of a whole call or a search hit shows where to look, not the
original content. The file is created with mode `0600` on POSIX; on Windows it inherits the permissions of the output folder,
so others who can read that folder can read it.
