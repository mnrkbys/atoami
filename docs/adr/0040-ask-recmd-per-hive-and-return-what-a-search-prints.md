# ADR-0040: Ask RECmd Once per Hive and Return Only What a Search Prints

- Status: Accepted
- Date: 2026-10-05
- Scope: `docs/mcp/06-evidence-access.md`「`query_registry_adhoc`」, `docs/mcp/07-tool-catalog.md`, `docs/design/05-configuration.md`, `artifact_processor/mcp/adhoc_registry.py`

## Context

`query_registry_adhoc` starts RECmd read-only against a registered hive and returns the answer without storing it. The chapter drafted the tool before RECmd's search modes were run against a real hive, and assumed two things that turned out to be false.

RECmd 2.0.0.0 on Windows and 2026.5.0 on Linux (through `dotnet`) were run against a real `NTUSER.DAT` copy:

- `--sk`, `--sv` and `--sd` ignore `--json`. They print text lines to standard output and nothing else: `Key: <key>` for a key search, `Key: <key>, Value: <value>` for a value search, and `Key: <key>, Value: <value>, Data: <data>` for a data search. The value type and the last-write time are not printed.
- `--kn` does write JSON (`<KeyName>.json`): `KeyPath`, `KeyName`, `LastWriteTimestamp`, recursive `SubKeys`, and `Values` with `ValueName`, `ValueType`, `ValueData`, `DataRaw` and `Slack`. A key that does not exist prints `Key ... not found`, exits 0 and writes no file.
- `--literal` means "do not interpret the `--sd` / `--ss` search value as an ASCII or Unicode byte string". It is not the opposite of `--regex`: without `--regex` the search is already a substring match. The chapter's rule "pass `--literal` when `regex=false`" was wrong.
- `-d` finds hives by file name, so a hive that was renamed when it was registered is not found.

The tool is also offered on Linux. `docs/design/05-configuration.md` said the ad-hoc query is valid only on a Windows host with `tools.recmd`, which predates ADR-0028 (EZ Tools on Linux through a private .NET runtime).

## Decision

**Start RECmd once per hive with `-f`, and return from a search exactly what the printed line says.**

A key lookup returns every value with its type, data and last-write time. A search returns the key, and for the value and data searches the value name and, for the data search, the data; `value_type` and `last_written` are `null`, and the tool description says to look the key up with `mode=key` for the rest. A line is split only where the split is unambiguous: a key search line is never split, and a value or data search line is split only when each separator appears exactly once. Any other line is returned whole in `raw` with `W_ADHOC_ROW_UNPARSED`, because the key and value names are evidence text and can contain the separators. `regex=true` passes `--regex`; `false` passes no flag. Availability is decided by the analysis run's own RECmd conditions (`tools.recmd`, and `tools.dotnet` for a `.dll`), not by the OS.

RECmd is launched through the pipeline's existing rules (`.dll` through `tools.dotnet`, the culture pinned, transaction logs linked under the names RECmd looks for), not through a second copy of them.

## Alternatives Considered

### A. Complete a search hit with a second `--kn` run

Run the search, then run `--kn` for each hit to fill in the type and the time. Rejected. Every hit adds a .NET start, so a search with many hits spends its time budget on launches and times out where a plain search would not.

### B. Dump the whole hive as JSON and search it in the server

Rejected. A large hive is hundreds of megabytes of JSON, and matching a model-supplied regular expression in the server would need the ReDoS protection the server does not have for registry data. Searching in RECmd keeps the pattern inside a process the timeout already kills.

### C. Split every line at the first separator

Rejected. A value name that contains `, Value: ` would then be reported as a different value name and data. The line is the only thing RECmd gives, and when it is ambiguous the honest result is the line itself.

### D. Normalise `key_path` and `value_type` to a "nicer" form

Rejected. `registry_entries` stores RECmd's own `KeyPath` and `ValueType`, and a different spelling here would make an ad-hoc result impossible to match against `query_records`.

## Consequences

### Positive

- The tool works wherever the analysis run's RECmd works, including Linux.
- A result never claims more than RECmd printed; an ambiguous line is visible as such.
- No second launch path for RECmd exists to drift from the pipeline's.

### Negative

- A search result has no type or time, so the caller makes a second call (`mode=key`) to see them.
- One RECmd launch per hive makes a query over a directory of many hives proportionally slower; the single request deadline bounds it.

## Revisit When

RECmd's search modes can emit JSON (`--json` honoured), at which point a search could return the full row and `W_ADHOC_ROW_UNPARSED` would no longer be needed. Revisit also if a profile of real use shows the per-hive launch cost dominating.

## References

- `docs/mcp/06-evidence-access.md`「`query_registry_adhoc`」
- ADR-0013, ADR-0028, ADR-0032, ADR-0033
