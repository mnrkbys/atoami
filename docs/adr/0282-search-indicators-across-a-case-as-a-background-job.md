# ADR-0282: Search Indicators Across a Case as a Background Job

- Status: Accepted
- Date: 2026-12-26
- Scope: `docs/mcp/06-evidence-access.md`「IOCの一括検索（`start_indicator_search`）」, `docs/mcp/07-tool-catalog.md`, `docs/design/07-job-scheduler.md`「アドホックジョブ」, `docs/design/09-result-store.md`「`adhoc/`」

## Context

Checking a list of indicators of compromise against a case takes one query per value and per Capability with `query_records` and `search_strings`. An agent does not finish that, and a zero from it does not say whether the value was looked for, could have been recorded at all, or was looked for everywhere. A script shipped with the investigation skill would give different results with different agents.

On a two-host case (446 normalized stores, about 4 million rows), decoding every text value and passing it to ripgrep as fixed strings took about 3 seconds for 1,000 values with 6 processes, and about 21 seconds when the list held words that match most rows. A Python regular expression of the same values did not finish within 100 seconds. About 1.9 GB of extracted strings took about 5 seconds.

## Decision

**A new MCP tool, `start_indicator_search`, starts a background job over the whole case.** It is an ad-hoc job: acceptance, locks, states, cancel, retention, and reading the result with `get_adhoc_result` are the existing ones. The job has no target artifact.

**Each value ends in one of four states:** found, not found, not searchable (nothing searched could have held it), or partial (a source that should have been searched was not). Only hashes have a rule by column for "not searchable", because the other kinds can appear in any text.

**A search is accepted while an analysis or an extraction runs.** It skips what is being written, names it in the result, and answers partial for every value it did not find.

**Matching is by boundary, on decoded values, with ripgrep as the first filter.** The text columns that `query_records` returns are searched, the extracted strings, and the text files of `file_collection` artifacts. Values are compared casefolded, as `query_records` compares them; folding the 44 million text cells of that case cost about 1.5 CPU seconds.

**Text files that no Runner reads are searched as they are.** Web server and proxy logs have no Runner, so reading the file is the only way to search them; the cost that rules out scanning raw evidence in general does not apply. gzip, bzip2 and xz files are decompressed while reading, with the Python standard library so that Windows behaves the same, because rotated logs mostly come that way. Archives and binaries are not read; the result names them without answering partial for them.

**The result is rows: every value first, then the sources searched and not searched, then the matches.** A cap on matches therefore never drops the status of a value, and the envelope stays small on a case with many sources.

## Alternatives Considered

### A script in the investigation skill

Rejected: it depends on the agent running it, and leaves no record in the case.

### A synchronous query tool

Rejected: the time grows with the case, and the record of what was searched would not be kept.

### An index built at analysis time

Rejected: it adds a store to keep consistent, for a search that already takes seconds.

### A multi-pattern matching library

Rejected for now: ripgrep is already required by `search_strings` and is fast enough.

### Scanning every raw evidence file

Rejected: binaries and images are what the Runners and `binary_strings` already cover, and scanning them again costs time in proportion to the evidence size.

### `ripgrep -z` for compressed logs

Rejected: it runs external decompressors that Windows does not have.

### Choosing the columns by the kind of value

Rejected: an address or a name turns up in command lines, event details and messages, and searching every text column costs seconds.

## Consequences

- The result holds excerpts of evidence, so deleting or replacing an artifact deletes the search results that read it, as for other ad-hoc jobs.
- A result does not follow later changes; reading it reports which stores changed since.

## Revisit When

Cases grow until a search no longer finishes within the job's time limit, or ranges of addresses or external threat feeds are asked for.

## References

- [ADR-0153](0153-replace-the-two-search-tools-with-one-search-strings.md)
- [ADR-0164](0164-generalize-ad-hoc-jobs-into-a-tool-catalog-and-keep-their-results.md)
- [ADR-0265](0265-match-substrings-of-details-values.md)
