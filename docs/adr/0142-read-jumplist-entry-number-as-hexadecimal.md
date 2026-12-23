# ADR-0142: Read the Jump List `EntryNumber` as Hexadecimal and Store `entry_number` as an Integer

- Status: Accepted
- Date: 2026-11-04
- Scope: `docs/design/10-normalized-schema.md` 10.5「jumplist_files table」「フィールドマッピング」, `docs/design/14-quality-and-ops.md` 14.36, `artifact_processor/runners/schema.py` (the `jumplist_access` declaration), `artifact_processor/runners/jumplist/jlecmd.py`

## Context

ADR-0134 kept `jumplist_files.entry_number` as text because no sample showed whether JLECmd writes `EntryNumber` in decimal or in hexadecimal, and converting on a guess could corrupt the value. Its "Revisit When" asked for such a sample.

On 2026-11-04 the user's Jump Lists were copied from their Windows host (77 AutomaticDestinations, 30 CustomDestinations files) and run through JLECmd 2026.10 with both CSV and JSON output. JSON gives each DestList entry's `EntryNumber` as an integer. Matching CSV rows to JSON entries by file and position:

- 1,307 of 1,481 CSV values equal the JSON integer written in hexadecimal (`7C`, `D3`, `AF`; upper case, no `0x`);
- the other 174 are single digits, the same in either base;
- none matches only as decimal.

On the same rows `MRU`, `InteractionCount` and `LastUsedEntryNumber` are decimal, as the runner already reads the first two.

## Decision

`entry_number` becomes an INTEGER: the CSV value is read as hexadecimal (`7C` is 124). A value that is not hexadecimal is null; Custom entries stay null.

## Alternatives Considered

- **Keep the text.** A number written in one base and read by callers in the other is the corruption ADR-0134 wanted to avoid, now in reverse: `10` reads as ten but means sixteen. Converting removes the ambiguity.
- **Read the number from JLECmd's JSON output instead of the CSV.** The runner reads the CSV because only the CSV carries `TargetIDAbsolutePath` (10.5); switching formats for one column is not worth it.

## Consequences

- JLECmdRunner raises `runner_version`; existing cases rerun it on the next `run`.
- `entry_number` sorts and compares as a number and matches the DestList entry number other tools show.
- `LastUsedEntryNumber` in `details` stays the decimal text JLECmd writes.

## References

- ADR-0134: Identify Prefetch, LNK and Jump List Rows by Their Place in the Artifact ([0134](0134-identify-prefetch-lnk-and-jumplist-rows-by-their-place.md))
