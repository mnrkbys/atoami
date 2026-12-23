# ADR-0254: Describe Each Browser Time Column in Its Catalog

- Status: Accepted
- Date: 2026-12-14
- Scope: `docs/mcp/08-capability-query-profile.md`「`time_kinds`」, `docs/design/10-normalized-schema.md` 10.11, `artifact_processor/runners/browser/catalog.{py,yaml}`, `artifact_processor/runners/time_kind_meanings.py`

## Context

ADR-0251 left the catalog families at `meaning` null, and ADR-0252 described the memory ones in their catalogs. The browser catalog (`chromium_*`, `firefox_*`, `ie_*`) has 45 pattern-B capabilities with 161 time columns. A reader who filters on `time_kind` cannot tell what a Chromium `expires_utc`, a Firefox `time_password_changed` or an IE `secondary_time` is, and several do not mean what their names say.

## Decision

1. **A browser catalog column with a `time` takes an optional `meaning`**, one line saying what the field is. The loader refuses a meaning on a column that is not a time and an empty or non-text one; `time_kind_meanings.time_kinds()` returns it, and a column without one keeps `meaning` null with the note.
2. **A text is written only from a primary source**: Chromium source and its `.proto` files (field comments, the code that writes the value), Firefox source (IDL comments, schema code), the libmsiecf format documentation, and, for Firefox's `signons.sqlite`, Firefox 31's `storage-mozStorage.js`. The research was done per family against the sources and the quotes spot-checked; the meaning says what the field is, never how to judge it, and states a name that misleads (`creation_time_millis` holds microseconds; `no_longer_used_last_modified` is written equal to `last_used`; `time_password_changed` also moves with the user name in current Firefox; `last_vacuum_time` is a value Firefox writes itself; Firefox's cache `last_modified` is not the HTTP header) and the expiries that are not events.
3. **Internet Explorer's WebCache columns stay undeclared** (`ie_webcache_entries`, `ie_webcache_cookies`, `ie_webcache_hsts`, 10 columns). The only public description (libyal's `esedb-kb`) lists names and types, and Microsoft publishes no schema; a text from the column names would be a guess. They return `meaning` null with the note. `ie_index_dat` is declared from libmsiecf, whose table gives the primary and secondary times per file type.
4. **The tables of docs/mcp/08 include these capabilities**, generated as before.

## Alternatives Considered

### A. Fill the WebCache columns from their names

Rejected. The names are analogues of WinINet fields at best; the tool must not state a source-less meaning as fact (the rule of ADR-0251).

### B. Declare units and versions in the meaning

Rejected. The catalog's `time` and `time_before` already say them and the meaning would repeat and drift; the meaning names a unit only where the name misleads.

## Consequences

### Positive

- 151 of the 161 browser time columns return a meaning; the misleading ones say so.

### Negative

- The WebCache ones stay null until a source exists (for example a Microsoft description, or a controlled experiment recorded as one).
- Chromium and Firefox change; the texts are of the versions read (Chromium main and the tags named in the research, Firefox main, Firefox 25 and 31 for the legacy stores).

## Revisit When

A source describes the WebCache columns, or a browser changes what a field holds.

## References

- `docs/adr/0251-declare-what-each-time-kind-is-and-return-it-from-list-capabilities.md`
- `docs/adr/0252-describe-each-memory-time-column-in-its-catalog.md`
- `docs/adr/0093-parse-browser-sqlite-and-json-in-house.md`
