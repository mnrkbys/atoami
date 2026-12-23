# ADR-0197: Filter `query_registry_adhoc` by a Key's Last-Write Time, and List the Keys Written in a Range with yarp

- Status: Accepted
- Date: 2026-11-24
- Scope: `docs/mcp/06-evidence-access.md`「`query_registry_adhoc`」, `docs/mcp/07-tool-catalog.md`「`query_registry_adhoc`」, `docs/mcp/03-error-model.md`, `docs/design/14-quality-and-ops.md`「`query_registry_adhoc`のキーの最終書き込み時刻のテスト方針」, `artifact_processor/mcp/adhoc_registry.py`

## Context

In `ir03-guide12` (2026-11-20), the investigator searched the whole `registry_dir` with `search_data` for `powershell` and `(hidden|IEX|...)`. Many unrelated default values matched, the HKLM Run key did not fit in `limit`, and the investigator found it only by reading the key with `mode=key`. The report asked for a way to narrow a search of the whole `registry_dir` by the time a value was written.

A registry value has no time of its own. The only time a hive keeps is the key's last-write time (a FILETIME in the key node). Setting or deleting a value, and creating or deleting a subkey, update it. So "when a value was written" can be told only through its key's last-write time, and that time is the latest of all such changes to the key.

What the server has today:

- `query_registry_adhoc` with `mode=key` returns `last_written` per row. RECmd's `--kn` writes it to the JSON, and reads one key per process.
- The search modes (`search_key`, `search_value`, `search_data`) return `last_written: null`. RECmd 2026.11.0 prints only `Key: …`, `Value: …` and `Data: …` for `--sk`, `--sv` and `--sd`. `--details` does not change those lines, and `--csv` and `--json` write nothing for a search (checked on IR03's SOFTWARE).
- `registry_entries` (chapter 10) accepts `from` / `to`, but only for the keys that RECmd's batch file names. Since ADR-0187 it selects a row by any of its times: the key's `LastWriteTimestamp` (`time_kind` `key_last_write_timestamp`) and the times RECmd's plugins decode from the value data (UserAssist's `last_executed`, `execution_time`, `opened_on` and others, 43 fields of 25 plugins). The keys outside the batch, which are why `query_registry_adhoc` exists, cannot be found by time anywhere.

Measurements on IR03's `registry_dir` (DFIR Madness Case 001, the desktop; transaction logs applied; 2026-11-24):

| How | SOFTWARE (237,122 keys) | Memory |
| --- | --- | --- |
| RECmd, a batch file with `KeyPath: '*'` and `Recursive: true`, CSV | 39.3 s, 118 MB of CSV, 403,073 rows | 760 MB |
| RECmd, a batch file naming 2 keys | 2.4 s | 560 MB |
| yarp (already a dependency, ADR-0067), every key's last-write time | 8.4 s (6.2 s opening the hive and applying the logs, 2.2 s walking) | 262 MB |
| yarp, deleted keys as well (`walk_everywhere()` and `RegistryRecover.Scanner`) | about 18 s | 262 MB |

SYSTEM (34,314 keys) took 1.3 s with yarp, and each NTUSER.DAT well under 1 s. The keys written between 03:40 and 03:50 UTC on 2020-09-19 in SOFTWARE were the same 8 keys whichever way they were read, the HKLM Run key and `q9Z1bssi` among them.

yarp and RECmd were compared on SOFTWARE, SYSTEM and five NTUSER.DAT files:

- **Every allocated key had the same last-write time**, once yarp's time was taken from the FILETIME integer and cut to microseconds. yarp's own `last_written_timestamp()` converts with `timedelta(microseconds = Timestamp / 10)`, which rounds through a float. In SOFTWARE, 121,232 of 237,121 keys differed by 1 µs from the time chapter 10 prescribes, which cuts the seventh digit. The FILETIME divided by 10 as an integer differed in none.
- **RECmd's batch output leaves out keys that its plugins handle.** UserAssist's `Count` keys, RunMRU, `Terminal Server Client` and BTHPORT's `Devices` and `Services` (2 to 9 keys per hive) came back as plugin rows, not as the keys themselves. Read one at a time with `--kn`, all 9 that were checked had the same time as yarp.
- **Deleted keys differed.** In SOFTWARE both found the same 87 deleted keys with the same times. yarp also found 3 more, 2 of them keys whose parent it could not reach, so that only the name and the time are known. In SYSTEM and in one NTUSER.DAT, RECmd returned a deleted key whose name ran into the bytes of other records (`k c r u z e r g l i d e 3 . 0 u s b d e v i c e vk ¨ÿÿÿnk …`), and yarp, which checks a recovered record before keeping it, returned none or only a name without a path.

## Decision

1. **`query_registry_adhoc` takes `from` and `to`, and they select by the key's last-write time.** They are ISO 8601 UTC strings, read by the same rules as the `from` / `to` of `query_records` (both ends included; a malformed value is `E_QUERY_DATETIME_INVALID`). Each may be given alone. A value's row is selected by its key's time. Times held inside value data, which RECmd's plugins decode for `registry_entries` (ADR-0187), are not read: a UserAssist `Count` key's time is when any of its entries changed, not when each program last ran. The description points to `registry_entries` with `from` / `to` and `time_kind` for those. A row whose time is not known is not selected when either is given, as `from` / `to` do not select a row without a time in `query_records`. The description says that a value has no time of its own and that a key's time is the latest change to the key, not the time a given value was written.

2. **With `mode=key`, the rows are selected by the `last_written` RECmd already writes.** With `recursive=true`, this finds the subkeys of a known key that were written in the range. Nothing else is read. Every row RECmd returns is selected by its time, a key RECmd recovered included, so the rule that a range leaves deleted keys out (7) is for the search modes and `written_keys`, which take their times from yarp.

3. **With a search mode, the server reads the key times with yarp and selects the rows by them.** RECmd still does the matching, so the matching rules (case-insensitive, .NET regular expressions, `\b`) and the rows stay the same. The server opens the same hive with the same transaction logs in yarp, looks up the key of each row, writes its time into `last_written`, and drops the rows outside the range. A search line names a key by its path below the root, without the root's name, except the root itself, which RECmd prints as the root's name. So a line that equals the root's name is the root, unless the root also has a direct subkey of that name: such a line could be either key, has no time, and is not selected. Any other line is looked up as a path from the root. A row whose key yarp does not find as an allocated key (a deleted key RECmd recovered, or a `raw` row) has no time and is not selected. Without `from` and `to`, a search reads nothing more and returns `last_written: null` as before, so that a search does not pay for the times when it does not use them.

4. **A new mode, `written_keys`, lists the keys written in the range, without RECmd.** It takes no `query` (`E_ADHOC_PARAM_INVALID` if given) and needs `from`, `to` or both. It walks every allocated key of each hive in scope (`path` narrows them as in the other modes) and returns one row per key whose last-write time is in the range: `hive_path`, `key_path`, `last_written`, with `value_name`, `value_type` and `value_data` null and `value_data_length` null. The rows are in order of `last_written`, then `hive_path`, then `key_path`. `limit` and `truncated` work as in the other modes. To read the values of a key it finds, the caller uses `mode=key`.

5. **The time is the key node's FILETIME, divided by 10 as an integer.** yarp's `datetime` is not used, because it rounds. The value is written in the form chapter 10 uses and compares as a string with `last_written` from `mode=key` and with `registry_entries`.

6. **`written_keys` writes `key_path` as RECmd's `mode=key` does: the root key's own name, then the path below it.** In the hives seen so far the root is named `ROOT` (all those of IR03), but a hive may name it otherwise, and RECmd then writes and expects that name (`--kn SyntheticRoot\ROOT\Child` finds a key that `--kn ROOT\ROOT\Child` does not). The rows can then be compared with those of `mode=key` and `registry_entries`, and a row's `key_path` passed to `mode=key` as it is. A search row keeps the path the search printed (see Consequences).

7. **Deleted keys are not returned from yarp.** `written_keys` and the times of a search come only from allocated keys. yarp's recovery is not used, because it does not give the same answer as RECmd's, and in either tool a recovered key may lack a path or carry a broken name. Deleted keys stay where they are found today: RECmd's own search modes and `--kn`, and `registry_entries.is_deleted` for the keys in the batch.

8. **yarp reads the same input RECmd reads, and replays a single log too.** A `registry_dir` hive is opened with the `.LOG1` / `.LOG2` that RECmd is given (ADR-0043). Logs are replayed only into a dirty hive: a clean hive is read as it is whatever logs lie beside it, as RECmd does (yarp's `recover_new` refuses an unneeded replay with `There is no need to apply the log file`, which must not be read as a failure). Into a dirty hive, with both, yarp's `recover_auto` replays them. With only one (the other absent or empty), it is replayed alone with `recover_new`, or with `recover_old` when it is not in the new format: `recover_auto` refuses a single `.LOG1` or `.LOG2` (`No valid recovery scheme possible`), while RECmd replays it, and a key that only the log holds would otherwise be missing. A dirty hive without logs is already skipped with `W_REGISTRY_DIRTY_HIVE_NO_LOGS` before either tool runs. When yarp cannot open a hive or cannot apply its logs, its times are not given at all, rather than read from a hive that differs from RECmd's. The response then carries a new warning, `W_REGISTRY_KEY_TIMES_UNREADABLE`, once in `warnings` (which holds codes only), and a field `key_times_unread_hives`, the `hive_path` of each such hive, present only with that warning. With a range, that hive's rows are not selected. The request timeout (`mcp.adhoc.registry.timeout_seconds`) covers yarp's reading as well.

9. **The response and the access log name the readers.** `tool` names the tool that produced the rows: RECmd for `mode=key` and the search modes, and `{"name": "yarp", "version": <the installed yarp's version>}` for `written_keys`, which does not start RECmd or ask its version. A search with a range also carries `time_tool`, the same yarp object, present only when yarp read the times. The access log records `tool` and `tool_version` from the response, and with `time_tool` both are joined with `+` (`RECmd+yarp`, `2026.11.0+1.0.33`), so that the log names every reader without a new column. It records `from` and `to` with the other arguments (chapter 06「再現性」).

10. **The tool is accepted on the same condition as now.** `query_registry_adhoc` stays in `tools/list` always, is refused with `E_ADHOC_TOOL_UNAVAILABLE` when RECmd is not configured, `written_keys` included, and `list_capabilities` shows whether it can run (`adhoc.available`), as today. The mode does not need RECmd, but a tool whose modes depend on different configurations would have to say which modes it offers, and RECmd is present wherever the registry is analysed.

## Alternatives Considered

- **Read the times for a search with a second RECmd run, from a batch file naming the matched keys.** It keeps one tool and took 2.4 s on SOFTWARE. Rejected because the batch output replaces the keys its plugins handle with plugin rows, so a UserAssist `Count` key or RunMRU, which an investigator is likely to search, would have no time. A key name holding `*`, which the batch file reads as a wildcard, also could not be named exactly.
- **Read each matched key with `--kn`.** That is one RECmd process per key, about 2 s each, and a search can match hundreds of keys.
- **List the keys of a range with RECmd, from a batch file covering the whole hive.** 39 s, 118 MB of CSV and 760 MB of memory for SOFTWARE alone, which does not fit a synchronous tool, and it leaves out the plugin keys in the same way.
- **Store every key in `registry_entries`.** It would put the whole hive into the normalized store at analysis time. What `registry_entries` holds is set by RECmd's batch file on purpose (chapter 10); a lookup by time does not justify changing it.
- **Do the matching with yarp too.** It would end the use of two readers in one response, but the matching rules would change (RECmd's case-insensitive .NET regular expressions), and the rows would no longer be the ones `registry_entries` and the earlier calls return.
- **Return deleted keys from yarp's recovery.** It found the same deleted keys as RECmd in SOFTWARE, but not in SYSTEM or one NTUSER.DAT. Each tool also returned deleted keys the other did not, some without a path or with a broken name. Returning them would mean a second, different answer to "which keys were deleted" beside RECmd's.
- **Also select by the times inside value data, as `registry_entries` does.** It would need the plugins' rules for which bytes or strings are times (ADR-0187 declares them per plugin and tests them against RECmd) in a second place, for keys RECmd's batch does not name and no plugin is written for. Those times stay in `registry_entries`.
- **Always fill `last_written` in search rows.** It would make the rows more useful without a range, but every search would also open the hive with yarp, which took 6 s for SOFTWARE before any walking.
- **Name the arguments `written_from` and `written_to`.** They say what the time is, but investigators already use `from` and `to` for a time range in `query_records` and `query_by_intent`. The description says what time they select by.
- **Leave the feature out and tell the investigator to use `mode=key` or `registry_entries`.** The keys outside RECmd's batch would still not be found by time, which is the case the report was about.

## Consequences

- An investigator can ask which keys were written around an event (`written_keys`) and narrow a search that matches too much (`from` / `to` with a search mode), across a whole `registry_dir`.
- One response may hold rows matched by RECmd and times read by yarp. They agreed on every allocated key of seven hives. A test pins the conversion: for the same key, `last_written` from a search with a range equals the one from `mode=key`.
- A search with a range, and `written_keys`, take about 8 s more for SOFTWARE and use about 260 MB more memory, most of it opening the hive and applying the logs.
- `written_keys` and the times of a search do not see deleted keys. The description says so, and points to the search modes without a range and to `mode=key`.
- `W_REGISTRY_KEY_TIMES_UNREADABLE` is added to the warning codes, and `key_times_unread_hives` and `time_tool` to the result.
- `ShellBagRunner` also replays logs with `recover_auto` (ADR-0067), so a hive with a single log is read there without it. That is left to a separate change.
- Two existing differences between the modes stay outside this decision and are left to a separate change. A search row's `key_path` has no root name (`ROOT\`), while `mode=key` and `registry_entries` start with it, although chapter 06 says the tool returns RECmd's `ROOT\` form. And `search_key` keeps RECmd's ` (Deleted: True)` at the end of a recovered key's line in `key_path`, so the row names a key that does not exist and says nothing of the deletion.

## Revisit When

- RECmd prints the key's time for a search, or writes a search to CSV or JSON.
- yarp and RECmd disagree on an allocated key's time or path.
- Investigators need deleted keys by time; that needs one answer to which recovered keys to trust first.

## References

- ADR-0040: [Ask RECmd Once per Hive and Return Only What a Search Prints](0040-ask-recmd-per-hive-and-return-what-a-search-prints.md)
- ADR-0043: [A Single Registry Hive Is Its Whole Input](0043-a-single-registry-hive-is-its-whole-input.md)
- ADR-0067: [Parse ShellBags In-House with yarp and libfwsi](0067-parse-shellbags-in-house-with-yarp-and-libfwsi.md)
- ADR-0138: [Identify a Registry Row by Its Hive, Batch and Place, and Store the Value Type and Deletion as Columns](0138-identify-registry-rows-by-hive-batch-and-place.md)
- ADR-0187: [Always Return the Time Columns of a Pattern-B Row, and Make `registry_entries` Pattern B with the Times RECmd's Plugins Write](0187-return-pattern-b-time-columns-always-and-make-registry-entries-pattern-b.md)
- ADR-0191: [Bound Each Registry Value by Length, Read a Long Value in Parts, and Return 100 Rows by Default](0191-bound-registry-values-by-length-and-read-long-values-in-parts.md)
