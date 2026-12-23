# ADR-0268: Fill the Dimension Columns of Hayabusa Rows from `AllFieldInfo`

- Status: Accepted
- Date: 2026-12-17
- Scope: `HayabusaRunner`, `setup-tools` Hayabusa install, `event_timeline` default fields

## Context

The seven dimension columns of `event_timeline` (ADR-0267) were filled on `evtx_dump` rows only. A rule hit, found by `level` or `rule_title`, could not be narrowed by account or peer, and the default columns of a `query_records` call showed none of them.

With the `verbose` profile, the field names of a Hayabusa row depend on the matching rule: a rule with `details:` writes its own abbreviations (`TgtUser`, `SrcIP`), whose meaning differs by event, and the rest goes to `ExtraFieldInfo`. `%AllFieldInfo%` gives every field under its original name for every rule.

Hayabusa 4.5.2 reads output profiles only from `config/profiles.yaml` beside the executable. A copy in the working directory is read only when that file is missing, and no option names another file. The lock verifies the downloaded archive, not the installed files, and `update-rules` leaves `config/` alone.

## Decision

1. **`setup-tools` appends an `artifact-processor` profile** to the distributed `config/profiles.yaml`, in the staging tree of each `install` and `update`: the fields of `verbose` plus `AllFieldInfo`. The line ends follow the file.
2. **`HayabusaRunner` runs `-p artifact-processor`** and fills the seven columns from `AllFieldInfo` with the table and value rules `evtx_dump` uses. `AllFieldInfo` is not stored; `details` keeps what it held. A correlation or count rule's row carries `{"": ""}` and gets nulls.
3. **No fallback.** When the profile cannot be used (Hayabusa exits 0 and writes nothing) or a row has no `AllFieldInfo` object, the task fails and names `setup-tools install --tool hayabusa`.
4. **The seven columns become default fields** of `event_timeline`. A store analysed before ADR-0267 lacks some of them, and `query_by_intent`, when an intent's tags reach `event_timeline` (no shipped one does), takes no `fields`, so a default column a store lacks is left out of that store's rows instead of being `E_QUERY_STORE_OUTDATED`. Naming it in `fields`, `where` or `group_by` still is.
5. **The narrowing of `summarizable_fields` for the Hayabusa source is removed**; its reason was that the columns were always null. `mcp.primary_source` and `summarize.primary_source` do not change.
6. `HayabusaRunner.runner_version` 3 to 4.

On the two IR04 hosts, 900 Hayabusa rows of events in the table gave the same seven values as the `evtx_dump` rows of the same records, with no difference.

## Alternatives Considered

- **Map the rules' abbreviations.** No output change, but a rule update that renames or reorders them empties columns silently, and the meaning differs by event.
- **`-p all-field-info-verbose`.** One argument, but `Details` and `ExtraFieldInfo`, the rule author's summary, would be gone.
- **A private copy of the executable and `config/` for each run**, leaving the distribution untouched. It copies 18 MB a run and runs the pinned executable from another place.
- **Fall back to `verbose`** when the profile is missing. The columns would be null with only a warning to tell why.
- **Default fields per source.** Both sources now fill the columns, so one list serves.

## Consequences

An installation made before this must run `setup-tools install` or `update` for Hayabusa, which also refreshes the rules; until then `HayabusaRunner` fails, and the rows of an earlier run stay (ADR-0050 warns). A hand-placed Hayabusa needs the profile added by hand (chapter 8 prints it). Existing cases are read as before without reanalysis. A store made after ADR-0267 has the columns, so its Hayabusa rows show null until reanalyzed, without `E_QUERY_STORE_OUTDATED`; in an older store the rows have no key for a column the store lacks.

Counting by a dimension on the Hayabusa source counts rule hits: a record that matches several rules is counted as many times, and events no rule matches are absent. The packaged guide says so.

A value Hayabusa writes as a JSON number or boolean is stored as its text.

The raw JSONL grows (one Security log: 153 KB to 227 KB). A default page of `query_records` carries seven more keys on every row, most of them null. Measured on the Security and other logs of two real hosts (1,274 and 1,011 Hayabusa rows): the default 20 rows grow from 8.6-9.2k to 11.2-11.7k characters (about 128 per row), and a page that ends at the 40,000-character bound (ADR-0203) holds 65-70 rows instead of 85-92.

## Revisit When

Hayabusa accepts a profile file or directory as an option, or the raw output size matters.

## References

- ADR-0017, ADR-0137, ADR-0267
- docs/design/08-runner-contract.md, 10-normalized-schema.md 10.2
