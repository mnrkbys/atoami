# ADR-0262: Fill a Cited Row's Context Key Columns from Its `_ref`

- Status: Accepted
- Date: 2026-12-17
- Scope: `docs/mcp/07-tool-catalog.md`「`record_investigation`」「観測の`locator`」, `docs/design/14-quality-and-ops.md` (IVR-012)

## Context

ADR-0260 stores a cited row as a `locator` with a `where` and the row's `_ref`, and the write required the `where` of a normalized (pattern A) row to pin the whole unique key with `eq` or `is_null`. In the scored chats of 2026-12-16 (ir05-chat15 to 17 and ir04-sol-rec1 to 3) `record_investigation` was refused with `E_RECORD_INVALID` 26 times, and each refusal made the investigator send the whole update again (about 13,500 characters of arguments on average). Nineteen refusals were about the `where` of a row, and in none of them did the `_ref` name another row than the one being cited. The columns the write asked for are often absent from what the investigator had read: `source_file`, `record_id` and `rule_id` of `event_timeline`, `parent_mft_entry` and `other_attribute_id` of `mft_entries`, and `row_index` of the memory capabilities are not default fields, so the investigator guessed values (`is_null`, or the row number inside `_ref`) and was refused again. Adding an example to the tool description did not reduce the refusals. Two more refusals were a `hit` locator without `artifact_id`, a value the observation already carries.

## Decision

The user decided on 2026-12-17 that the server fills only the key columns that do not identify the row, and that the columns that do stay the caller's to write.

1. The `where` of a pattern-A row may leave out `source_file`, `source_plugin`, `source_table`, `table_name`, `rule_id`, `parent_mft_entry` and `other_attribute_id`. The write fills each one left out from the row the `_ref` names (`eq`, or `is_null` when the stored value is null). Every other key column (`record_id`, `row_index`, `row_id`, `usn` and the like) is still required. Columns the caller gives are compared with the row as before.
2. `artifact_id` of a `hit` locator is optional and is filled from the observation; a given value must still equal it.
3. The stored `locator` is the filled one, and `reopen` uses it.
4. Two `row` citations are the same place when their locators are equal apart from `where`: the `_ref` names the row, so the spelling of `where` and the columns it holds do not make another observation.
5. The tool description asks the caller to copy values it saw on the row, not to write an omissible column it did not see, and to query the row again with an identifying column in `fields` when the row did not show it rather than take a number from the `_ref`.

## Alternatives Considered

- **Fill every key column, the identifying ones too.** It would end 14 of the 26 refusals for certain and up to 18 with the new wording. Rejected by the user: a caller that writes no identifying column and copies the `_ref` of another row would have that row's key filled in and the citation saved, where today the mismatch is refused.
- **Also make `query_records` and `query_by_intent` always return the identifying key columns,** as pattern-B time columns are always returned. With the filling it would end up to 18 of the 26, because the investigator would no longer have to guess a row number it had not seen. Not chosen now.
- **Take no `where` and build it from the `_ref`.** Rejected: a pattern-B row has no unique columns a `where` could be built from, and no value the caller read would be compared with the row any more.
- **Report every failing operation of a call at once.** Not taken: it shortens a chain of retries but removes none of their causes, and the shape check and the row check run at different stages.
- **Publish the fields of each operation and the values of `change.kind` in the input schema or description, or name the accepted values in the error.** Not taken here: it concerns the other refusals (about four of the 26) and adds to the text every client loads.
- **Compare `where` in a normalized spelling to find duplicates.** Rejected: two citations of one row that hold different extra columns would still differ.

## Consequences

- Of the 26 refusals, 10 no longer occur (a required write of an omissible column), two more are expected to stop with the new wording (a guessed `source_file` or `source_plugin`), and two are the `hit` locators. Refusals for a `row_index` the investigator did not see remain. This is an estimate from the logs; no run has measured it.
- **A wrong `_ref` is caught less often across files and plugins.** A row number repeats between files (`row_id`, `record_id`) and between plugins (`row_index`). A caller that leaves out `source_file` or `source_plugin` and copies the `_ref` of the row with the same number in another one has that one filled in; before, writing the column was required. A wrong `_ref` within one file or plugin is refused as before, and so is a written `source_file` that disagrees.
- A filled column is the server's value, not the caller's transcription.
- Records written before this change already hold the whole key and read as before.

## Revisit When

- A citation is found to point at another row than the one its fact describes.
- Refusals for an unseen identifying column stay frequent in a later scored run.

## References

- [ADR-0260](0260-keep-the-investigation-record-on-the-server-with-every-report-as-a-milestone.md)
