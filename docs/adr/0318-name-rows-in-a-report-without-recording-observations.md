# ADR-0318: Name Rows in a Report Without Recording Observations

## Status

Accepted

## Context

`[obs:<id>]` (ADR-0315) links only sources that have a recorded observation, and the user wants links from all sources.
Recording one observation per table row takes about 620 characters of input (`fact`, `time_meaning`, `tool`,
`arguments`, `locator`).

The source column of the 37 timeline rows of the public Szechuan Sauce example, checked against an analyzed copy of
the case:

| Source of the timeline row | Rows |
| -------------------------- | ---- |
| one numbered record (or one process) | 8 |
| 2 to 7 numbered records, 46 records in total | 13 |
| a long range or a count over many records (95 failed logons, USN ranges, 58,410 events) | 5 |
| numbered records together with an artifact named without a number | 7 |
| artifact names only (Run keys, Prefetch, UserAssist) | 4 |

So links to single rows can cover the 21 rows of the first two lines completely and parts of the 7 mixed rows. The
ranges, counts and names stay text unless the writer names the records.

## Decision

A report section may carry `rows`: `{"mark", "ref", "where"}`, and its text names one as `[row:<mark>]`. `ref` is the
`_ref` a query returned; `where` is the same exact condition on the identifying columns that a `row` locator gives
(ADR-0263). Saving reads each row and refuses the report when the store was analyzed again, the row is missing, or
`where` does not match it. One refusal carries the row errors of the whole call: `details.failed_marks` lists every mark
to correct or remove, and `details.row_errors` gives the reason of the first 50. A reason names columns, never a value of the row,
which is evidence and may be long or a secret. `export-report` writes the named rows at the end of the file and links the markers to them,
by the position rules of ADR-0315. `view: check` reports unresolved row markers with the observation ones.

A named row is not evidence: it has no fact, findings cannot cite it, and it does not satisfy `evidence_missing`.
A conclusion still cites an observation.

## Alternatives Considered

- Observations with `fact` and the other fields optional: no new marker or table, but the record would hold dozens of
  observations that state nothing, which findings could cite and every list would show (ADR-0260 requires the fact).
- The `_ref` written in the text: about 80 characters in a table cell, unreadable in chat.
- `ref` without `where`: a mistyped row number usually names a neighbouring row that exists, and the save would accept
  it.
- Links only where observations exist (today): no new work for the writer; most rows stay without a link.
- Ranges in `rows` (a condition that selects many rows): a `group` observation already records a counted query.

## Consequences

One named row costs about 135 characters of input and a marker, against about 620 for an observation; the 54 records
above are about 7,000 characters against 33,000. The writer needs the `_ref` of each row, so a row seen only through
`summarize_records` must be queried again; how often that happens has not been measured. The save checks that the row
is the one `where` describes, not that it supports the sentence beside the marker. A row of a store analyzed again
after the save is not written, as for observations. A record written before this has no rows and stays readable; the
two tables are added at its next write, with no new schema version. Sources that are not rows of a normalized store (ad-hoc results,
files, memory regions) still need observations.
