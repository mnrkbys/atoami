# ADR-0198: Mark the Rows RECmd Recovered as `is_deleted` by Asking Twice, and Start a Search Row's Key Path with the Root's Name

- Status: Accepted
- Date: 2026-11-24
- Scope: `docs/mcp/06-evidence-access.md`「`query_registry_adhoc`」, `docs/mcp/07-tool-catalog.md`「`query_registry_adhoc`」, `docs/design/14-quality-and-ops.md`, `artifact_processor/mcp/adhoc_registry.py`, `artifact_processor/mcp/registry_key_times.py`

## Context

Two defects of `query_registry_adhoc` were found while ADR-0197 was being written (its Consequences left them to a separate change).

**A search row's `key_path` has no root name.** `mode=key` returns the path RECmd's JSON writes, which starts with the root key's own name (`ROOT\Microsoft\Windows\CurrentVersion\Run` in every hive of IR03), and so do `registry_entries` and, since ADR-0197, `written_keys`. A search line names the key by its path below the root (`Microsoft\Windows\CurrentVersion\Run`), and the server returns that as it is, although chapter 06 says the tool returns RECmd's `ROOT\` form. A search row cannot be compared with a `registry_entries` row as text. Passing it to `mode=key` works only because RECmd's `--kn` also takes a path without the root.

**RECmd's mark of a recovered record ends up inside the returned fields.** RECmd recovers deleted keys and values from the hive's unallocated space by default (`--recover`, default true). On IR03's SOFTWARE (2026-11-24, RECmd 2026.11.0), it marks every search line that comes from a recovered record by appending ` (Deleted: True)` to the end of the line:

```
Key: Microsoft\Windows\CurrentVersion\AppReadiness\S-1-5-21-…-1106\Queue\Microsoft.XboxGamingOverlay_8wekyb3d8bbwe (Deleted: True)
Key: Microsoft\.NETFramework\NGenQueue\WIN32\Default\105, Value: (default) (Deleted: True)
Key: Microsoft\.NETFramework\NGenQueue\WIN64\Default\53, Value: (default), Data: update /queue (Deleted: True)
```

The server splits the line as it stands, so the mark becomes the end of `key_path` (`search_key`), of `value_name` (`search_value`) or of `value_data` (`search_data`). The row names a key or value that does not exist, and says nothing of the deletion except through text the evidence could also hold. `--kn` marks nothing: its JSON for `NGenQueue\WIN64\Default` lists the deleted subkey `53` among the others, with no field that tells them apart. So no mode of the tool says which rows were recovered, while `registry_entries` has `is_deleted` (ADR-0138).

RECmd's `--recover false` leaves the recovered records out. A search of all 13 hives of IR03's `registry_dir` for `powershell` with `--sd` took 7.1 s with recovery and 6.8 s without.

## Decision

1. **Every row of `query_registry_adhoc` carries `is_deleted`.** It is `true` for a row that comes only from what RECmd recovered from unallocated space, and `false` otherwise. `written_keys` rows are always `false`, since they are allocated keys (ADR-0197). The name and meaning follow `registry_entries.is_deleted`.

2. **The server tells recovered rows apart by asking RECmd twice.** For `mode=key` and the search modes, each hive is asked the same question as now (recovery on) and once more with `--recover false`. The rows of the first run that the second run also returns are allocated, counted as a multiset (a search line by its printed text; a `mode=key` row by `key_path`, `value_name`, `value_type`, `value_data` and `last_written`). The rest are recovered. RECmd's own mark is not trusted on its own: evidence can hold text that ends with ` (Deleted: True)`, and `--kn` writes no mark at all.

3. **RECmd's mark is removed only where it can only be RECmd's.** RECmd appends ` (Deleted: True)` to a line from a deleted key, and nothing to a value it recovered under a key that still exists: in the review, a value recovered from slack under an allocated key, whose data itself ended with ` (Deleted: True)`, was printed with those words once, and `--kn` held them in `ValueData`. So the multiset difference (2) tells that a line was recovered, not that its end is the mark. For a recovered line, the server looks its key up in the hive it opened for the root's name (4):
   - A recovered `search_key` line is always a deleted key, since only keys match. Its trailing mark is removed once; a recovered `search_key` line without it is returned whole in `raw`.
   - A recovered `search_value` or `search_data` line is split at its separators as now. If its key is an allocated key, the line is a value recovered under a living key: it is kept exactly as printed (nothing is cut), and its time is that key's time, so that a range selects it, as ADR-0197's implementation does. If its key is not allocated, the line is from a deleted key and must end with the mark, which is removed once; it has no time. One that does not end with it is returned whole in `raw`.
   - A recovered `search_value` or `search_data` line whose printed key equals the root's own name is returned whole in `raw` (with a range, it has no time and is not returned). The root's values and those of a deleted direct subkey of the same name print the same line: in the review, a value recovered from the root `OldDummy` whose data ended with the mark twice, and one recovered from a deleted subkey `OldDummy` whose data ended with it once (RECmd adding one), both printed `Key: OldDummy, Value: OldValue, Data: old marker (Deleted: True) (Deleted: True)`, and in both hives yarp saw an allocated root `OldDummy` and no living subkey of that name. Nothing in the line tells which key it is, nor whether the last mark is RECmd's.
   - An allocated line is never cut, even when its text ends with those words. Every recovered row has `is_deleted: true`.
   This replaces ADR-0197's implementation of a ranged `search_key` with `--recover false` (deb65a69): a recovered key line now has no time and is not selected by a range, the same outcome, by the same rule as the other modes.

4. **A search row's `key_path` starts with the root key's own name, as `mode=key` writes it, read from the hive as the search saw it.** The server opens the hive with ADR-0197's rule (its logs replayed into a dirty hive, as RECmd replayed them for the search) and takes the root key's name from it. The primary file alone is not enough: a log can rewrite the base block's root cell offset and the root's `nk` cell, and in the review a dirty synthetic hive whose primary root offset was `0xffffffff` was readable by RECmd and by yarp only after its log was replayed. The search line's path is joined to the name (`ROOT\Microsoft\Windows\CurrentVersion\Run`).

5. **A line equal to the root's own name is the root, unless the root has a direct subkey of that name.** RECmd prints the root itself by its name, and a direct subkey of the same name by the same text. With the hive open, the server checks: without such a subkey the line is the root (`key_path` is the root's name); with one, the line could be either key and is returned whole in `raw` with `W_ADHOC_ROW_UNPARSED`. This is ADR-0197's rule for the time of such a line, now also deciding its path.

6. **Every search row carries `last_written`, with or without `from` / `to`.** Since the hive is now opened for every search that matched in it, the key's time is a lookup in a hive already open. ADR-0197 gave times only with a range so that a search would not pay for opening the hive; that reason is gone. `from` / `to` still select by it, and `time_tool` is present whenever yarp read the times.

7. **When yarp cannot open the hive or replay its logs, its search rows cannot be given a path or a time.** A path is not built from a root name the server could not read, and a recovered line's mark cannot be told from evidence. Without `from` / `to`, the hive's search rows are returned whole in `raw` (`W_ADHOC_ROW_UNPARSED`). With a range, they have no time and are not returned. Either way the hive is named in `key_times_unread_hives` with `W_REGISTRY_KEY_TIMES_UNREADABLE` (ADR-0197). A hive with no match is not opened.

## Alternatives Considered

- **Strip a trailing ` (Deleted: True)` from every line.** It needs one run, but evidence can hold those words at the end of a key name, value name or data, and the server would then call an allocated record deleted and cut its text. Chapter 06 already refuses to split a line whose separators are not certain, for the same reason.
- **Ask only with `--recover false`.** It would make the rows simple, but RECmd's search is the only way the tool reaches deleted keys and values outside RECmd's batch. Dropping them loses evidence.
- **Check each row against yarp's allocated keys and values.** It needs yarp to open the hive and replay its logs (6.2 s for SOFTWARE before any lookup, ADR-0197), more than a second RECmd run, and a deleted value whose allocated twin has the same name and data in the same key would still be ambiguous.
- **Leave `is_deleted` null for `mode=key`.** `mode=key` is what an investigator reads after a search, and it returns the deleted subkey `53` as if it were present.
- **Drop the root's name from `mode=key` instead.** It would break the comparison with `registry_entries` and `written_keys`, which write the root's name.
- **Read the root's name from the primary file's base block and root cell.** It costs nothing, but a dirty hive's primary file can disagree with what its logs make of it, the root's place included.
- **Learn the root's name from RECmd, by `--kn` on one matched key.** RECmd's JSON writes the full path, but it is a third RECmd run per hive, and it cannot tell the root line from a same-named subkey.

## Consequences

- Every `mode=key` and search request starts RECmd twice per hive, and a search also opens in yarp each hive it matched in. For IR03's 13 hives the second runs add about 7 s, and opening every hive with its logs about 8 s (6.2 s of it SOFTWARE), inside the request timeout of 120 s.
- ADR-0197's rule that a search without `from` / `to` returns `last_written: null` and does not open the hive is replaced by Decision 6.
- A search row's `key_path` changes for every caller, and `value_name` and `value_data` of recovered rows lose the mark. The project is not released, so no compatibility layer is kept.
- `is_deleted` joins the result's items, in `outputSchema` and the description.

## Revisit When

- RECmd marks recovered records in a way evidence cannot imitate, or marks them in `--kn`'s JSON.
- The second run makes a search exceed the timeout on real evidence.

## References

- ADR-0040: [Ask RECmd Once per Hive and Return Only What a Search Prints](0040-ask-recmd-per-hive-and-return-what-a-search-prints.md)
- ADR-0138: [Identify a Registry Row by Its Hive, Batch and Place, and Store the Value Type and Deletion as Columns](0138-identify-registry-rows-by-hive-batch-and-place.md)
- ADR-0197: [Filter `query_registry_adhoc` by a Key's Last-Write Time, and List the Keys Written in a Range with yarp](0197-filter-registry-queries-by-key-write-time-and-list-written-keys.md)
