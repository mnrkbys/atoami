# ADR-0240: Read RECmd's Own Lines by Their Place in Its Output

- Status: Accepted
- Date: 2026-12-06
- Scope: `docs/mcp/06-evidence-access.md`「アドホッククエリ」, `docs/mcp/03-error-model.md`「警告コード」, `docs/mcp/07-tool-catalog.md`「AdhocEnvelope」, `docs/design/14-quality-and-ops.md`「14.83」, `artifact_processor/mcp/adhoc_registry.py`

## Context

`query_registry_adhoc` reads what RECmd prints (ADR-0040). Three things are read from it:

- the hit lines of a search: every line that starts with `Key: ` once its indentation is removed;
- that a hive has no key: a run of lines equal to `Key <query> not found`, anywhere in the output;
- that RECmd could not read a hive: any line matching `<n> hive(s) could not be processed`.

ADR-0237 removed two sources of false matches: the hive's file name (RECmd now gets a name the server chose) and the echo of the command line (removed before reading). It assumed the rest of the output was RECmd's own words.

A reading of RECmd 2026.11.0 and the Registry library 2026.10.1 it uses (2026-12-06) showed that it is not:

- RECmd's console template is `{Message:lj}{NewLine}{Exception}`. Lines carry no time or level (only `--debug` and `--trace` add them), and strings are written as they are, line breaks included.
- The Registry library logs to the same logger. While a hive is parsed, before any search or lookup, it writes warnings that contain key paths and names from the hive. Examples are a value list too short for its count (`RegistryHive.cs:286`) and a key referenced twice (`:390`), and there are others. A value whose data cannot be read is reported with its name (`VkCellRecord.cs:788`).
- A search prints value names and data as they are (`Program.cs:1365-1453`).

So a hive can print, inside a key name, a line break followed by any of the three texts. With hives built for the purpose (a key name holding line breaks, and a value whose length sends RECmd to a big-data block that is not there), RECmd 2026.11.0 showed all three effects. Each run exited with code 0:

1. A search with no match printed the forged `Key: ` line, and the server returned it as a hit. A forged line inside a real hit's data would do the same.
2. A readable hive whose parse warning held `1 hive(s) could not be processed` was reported as unread (`W_REGISTRY_HIVE_UNREADABLE`).
3. A hive that failed while RECmd built the key's JSON wrote no JSON. Its last line was RECmd's own `1 hive(s) could not be processed`, but an earlier warning held `Key <query> not found`. The server checks for that line first, so it answered that the key is absent. An unreadable hive was reported as evidence that the key does not exist.

The text cannot be told apart from RECmd's own lines by its form. Its place in the output often can:

- RECmd parses the hive, which is when the library's warnings appear, before it prints any of the three lines.
- When it prints `Key <query> not found`, `Nothing found` or `<n> hive(s) could not be processed`, nothing follows but blank lines.
- The path in its search count line (`Found <n> search hits in <path>`) is the temporary path the server chose, which the hive cannot predict.
- A search with hits prints the hits last, so the end of its output is the hive's data, not RECmd's (`Program.cs`, the hit loop). A healthy hive whose last hit holds a line break followed by `1 hive(s) could not be processed` ends exactly as a hive RECmd gave up on partway through its hits. Likewise, after writing the JSON of a key lookup, RECmd prints the key's values.

The user decided on 2026-12-06 to read the lines by their place. When the number of hit lines differs from the count RECmd gives, the lines are returned unsplit with a warning, rather than failing the request.

## Decision

All the output is read after the echo of the command line is removed.

1. **`mode=key`:**
   - If RECmd wrote a JSON file, the hive has the key and the rows are the JSON's. The output after it is not read, because RECmd prints the key's values there.
   - Without a JSON file, the hive lacks the key if the last non-empty lines are `Key <query> not found` (as many lines as the query makes). It is unread if the last non-empty line is `<n> hive(s) could not be processed`.
2. **A search finds RECmd's count line for the hive the server passed:** `\tFound <n> search hit in <path>` (`hits` when `<n>` is not 1), where `<path>` is the path given to RECmd with `-f`. The parse warnings come before it, and they cannot hold the path, because the server chooses it after the hive was written.
   - Without the count line, the end decides, because only parse warnings come before it. The hive has no match if the last non-empty line is `Nothing found` (indented with a tab). It is unread if the last non-empty line is `<n> hive(s) could not be processed`.
   - With the count line, the hit lines are the lines after it that start with `Key: ` once their indentation is removed. The hive's answer is those lines, split as before (ADR-0040, ADR-0198).
3. **With the count line, a hive whose hits cannot be read with certainty is reported, and its lines are returned unsplit.** There are two cases:
   - The number of hit lines differs from `<n>`. A name or data printed among the hits, or a value's error message, holds a line break followed by `Key: `.
   - The last non-empty line has the form `<n> hive(s) could not be processed`. It is either RECmd giving up partway through the hits, or the hive's data.

   The hive's hit lines become `raw` rows with `is_deleted: null`. The comparison of the two runs (ADR-0198) cannot decide it: an ambiguous run may have stopped before a line, and a line in it may be the continuation of a value rather than a hit, so neither its presence nor its absence in the other run says whether a record is allocated. The response carries `W_RECMD_HITS_AMBIGUOUS`, and the hive's `hive_path` is listed in a new `ambiguous_hives`. The hive is not listed in `unread_hives`, because the output does not say that it was unread; nor are its rows treated as complete. Both runs of the search are checked; either run makes the hive ambiguous. The warning and the list belong to the hive and stay when `from` / `to` or the size bound leave none of its rows. `W_ADHOC_ROW_UNPARSED` stays the warning of the rows returned: it is present only when the response holds a `raw` row.
4. **Any other output is a failure, as before** (`E_INTERNAL`, with the cause in the server log). For `mode=key`, that is no JSON file and neither ending. For a search, it is no count line and neither ending.
5. **The echo removal and the fixed input names of ADR-0237 stay.** The echo is printed before the hive is read and holds the query, which may hold any of these texts. The fixed names keep the path in the count line known.

## Alternatives Considered

### Run RECmd with `--debug` and read the level prefix

Rejected. The prefix is on the first line of an event only, so the lines after a line break in a name have none, and a name can itself hold a forged prefix. `--debug` also prints far more.

### Search with yarp instead of RECmd

This would remove the dependence on printed text for searches. Rejected for now: RECmd's search, including its recovery of deleted records, is the contract of ADR-0040 and ADR-0198, and yarp's recovery differs. `mode=key` would still read RECmd's endings.

### Read a failure-shaped last line after hits as unread

Rejected. The hits are printed last, so that line may be the hive's data; a healthy hive would be reported unread and its rows dropped. The server cannot tell, and says so.

### Fail the request when the counts differ

Rejected by the user: one hive's crafted data would stop the whole query, including the other hives' rows.

## Consequences

### Positive

- None of the three effects can be produced by a hive's contents. Every verdict the server reads from RECmd is at a place RECmd alone writes to, or anchored on a path the hive cannot know. Where neither holds (the end of a search with hits), the server says that it cannot tell.
- A forged hit line among real hits is no longer read as a hit with a key, value and data of its own.

### Negative

- A search with hits whose last line has the form of RECmd's failure line is ambiguous even when the hive was read in full. Its rows lose their split and their times, and a ranged search returns none of them. The same holds for a count mismatch.
- The response gains `ambiguous_hives`.
- The reading depends on RECmd's line texts and on nothing following its last line. A RECmd version that changes either fails with `E_INTERNAL` rather than answering wrongly.

## Revisit When

- RECmd writes its search results as JSON or CSV, or gains a mode that writes its diagnostics apart from its results.
- RECmd changes the texts or the order of its count, not-found and failure lines.

## References

- `docs/adr/0040-ask-recmd-per-hive-and-return-what-a-search-prints.md`
- `docs/adr/0198-mark-recovered-registry-rows-and-name-the-root-in-search-rows.md`
- `docs/adr/0237-accept-registry-key-paths-without-the-root-name.md`
- `docs/mcp/06-evidence-access.md`「アドホッククエリ」
