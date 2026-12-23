# ADR-0017: Store the EVTX Channel and Level in a Tool-Independent Vocabulary

- Status: Accepted
- Date: 2026-08-27
- Scope: `docs/design/10-normalized-schema.md`「event_timeline」「解析結果フィールド名とカラムの対応」, `artifact_processor/runners/evtx/`

## Context

`event_timeline` is the one capability chapter 8 assigns to two runners: `HayabusaRunner` and `EvtxDumpRunner` write into the same `records` table, over the same EVTX files. Chapter 10 makes `channel` part of the capability's UNIQUE key — 「1行の同一性は『どのEVTXレコードを、どの観点で観測したか』で決まる」 — so the two runners have to name a channel the same way for the key to mean anything.

They do not. Hayabusa abbreviates channel names by default, using the 46-entry table its rules ship in `rules/config/channel_abbreviations.txt`. Measured on this project's reference EVTX set (641 detections across three files):

| Runner | `channel` values |
| --- | --- |
| Hayabusa (current invocation) | `Sec` (308), `RDP-Cli` (241), `Sys` (92) |
| evtx_dump | `Security`, `System`, `Microsoft-Windows-TerminalServices-RDPClient/Operational` |

The same abbreviation pass shortens the rule severity. Hayabusa's rules declare the five Sigma levels (`informational` 119, `low` 349, `medium` 1,905, `high` 2,344, `critical` 232 across the shipped rule set), and the default output spells them `info` / `low` / `med` / `high` / `crit`. `TIMELINE_LEVELS` accepts `critical` / `high` / `medium` / `low` / `info`, so `med` and `crit` fall through to `unknown` — the value chapter 10 reserves for 「検知ルール評価を経ないレコード」, i.e. evtx_dump. A medium-severity detection has been indistinguishable from a raw log line with no rule evaluation at all.

Running Hayabusa 3.9.0 over `Microsoft-Windows-TerminalServices-RDPClient%4Operational.evtx` with and without `-b/--disable-abbreviations`, 241 detections each:

```text
without -b:  Channel = RDP-Cli                                              Level = info
with    -b:  Channel = Microsoft-Windows-TerminalServices-RDPClient/Operational   Level = informational
```

The `-b` spelling of `Channel` is byte-identical to what evtx_dump reports for the same file (1,946 records, all one channel name). Note that it does **not** fix `level` on its own: it trades one spelling Hayabusa's vocabulary does not share with the schema (`info`) for another (`informational`).

This is the problem chapter 10 already settled for IP addresses: 「`GROUP BY`は格納値でグループを作るため、等値フィルタと違い読み出し側の値展開では畳めない…表記を揃えられるのは書き込み時だけである」. Two spellings of one channel split `summarize_records`' groups and stop the two runners' views of one EVTX record from joining.

## Decision

**Hayabusa runs with `-b/--disable-abbreviations`.** `channel` then holds the channel name as Windows writes it, which is what evtx_dump already stores and what the EVTX record itself contains.

**`level` keeps the vocabulary chapter 10 defines** — `critical` / `high` / `medium` / `low` / `info` / `unknown` — and the runner maps onto it from an explicit table covering **both** Hayabusa spellings:

| Stored | Hayabusa, abbreviated | Hayabusa, `-b` |
| --- | --- | --- |
| `critical` | `crit` | `critical` |
| `high` | `high` | `high` |
| `medium` | `med` | `medium` |
| `low` | `low` | `low` |
| `info` | `info` | `informational` |

Covering both spellings makes `-b` load-bearing for `channel` only. If the flag is ever dropped from the command, `channel` regresses visibly and the tests catch it, while `level` keeps producing correct values instead of silently collapsing into `unknown` again.

`unknown` keeps its single meaning: no detection rule was evaluated for this record.

## Alternatives Considered

### A. Keep the abbreviations and expand them in the runner

Rejected. It needs no change to the tool invocation, and the mapping is a plain lookup. But the table is `rules/config/channel_abbreviations.txt`, which ships with the *rules* rather than the binary, is refreshed by `hayabusa update-rules`, and is documented as user-editable. Copying it into the runner creates a second copy that drifts on any rule update the operator performs, and an entry we lack degrades into a channel name we would store un-expanded — a third spelling, worse than the two we have. Reading the file at run time is no better: the runner would depend on the tool's rule directory layout, which chapter 5 keeps behind the tool-path configuration.

### B. Store the raw value in `channel` and add a canonical column beside it

Rejected. It keeps every tool's own output verbatim, which is the treatment `update_reasons` and `details.raw_event_level` get elsewhere in chapter 10. Those cases are different in kind: the raw value there carries information the canonical column drops (unknown USN reason bits, the ETW severity axis). Here the two spellings carry exactly the same information, so a second column would only move the question of which one the UNIQUE key and `summarize_records` use — and every reader would have to know the answer. Chapter 10's own rule for this shape is 「読み出し側での表記の吸収は行わない」.

### C. Adopt Sigma's `informational` as the stored value instead of `info`

Rejected, narrowly. It would align the column with the upstream vocabulary and remove one row from the mapping table. But `info` is what chapter 10 has published, what `docs/mcp/` examples select on, and `level` is already this project's own vocabulary rather than Sigma's — it carries `unknown`, which Sigma has no notion of. Renaming a published enum value to save one table row is not worth the churn across the MCP contract.

### D. Leave `level` alone and fix only `channel`

Rejected. `-b` alone moves the breakage rather than repairing it: `med`/`crit` stop appearing, and `informational` starts falling into `unknown` in their place. The column is only correct once the mapping is explicit.

## Consequences

### Positive

- One EVTX record observed by both runners now shares a `channel`, so the `(channel, record_id, rule_title)` key separates observations as chapter 10 intends, and `summarize_records`' `GROUP BY channel` stops splitting one channel into two groups.
- `unknown` regains its single meaning, so `level = 'unknown'` is once again a reliable filter for "not evaluated by any rule".
- Medium- and critical-severity detections are visible to level filters for the first time.
- The mapping is a closed table over Sigma's five levels, so it does not need to track anything that changes with a rules update.

### Negative

- Channel names get long. `Microsoft-Windows-TerminalServices-RDPClient/Operational` is 56 characters against `RDP-Cli`'s 7, and every detection row carries one. On the reference set this is roughly 25 KB across 641 rows — immaterial next to `details`, but it is a real increase on a capability that scales with log volume.
- `normalized.sqlite` files written before this change hold the abbreviated spellings. There is no migration: chapter 8's delete&insert per `_source` means a re-run replaces the runner's rows wholesale, so an affected case is corrected by re-analysis, not by a schema step. Mixed data cannot arise within one `_source`, but a case that is not re-run keeps the old spellings.
- A future Hayabusa release that adds a sixth level (`emergency` appears in `config/level_color.txt` though no shipped rule declares it) would fall to `unknown` without a signal. The tests pin the five that exist; a new one is caught by neither.

## Revisit When

Hayabusa's rule set starts declaring a level outside Sigma's five, or a third runner is assigned to `event_timeline` whose channel naming matches neither of these two.

## References

- `docs/design/10-normalized-schema.md`「event_timeline」「解析結果フィールド名とカラムの対応」「IPアドレス値の正規化」
- `docs/design/08-runner-contract.md`「normalized.sqliteマージ規約」
- `docs/mcp/07-tool-catalog.md`「`summarize_records`」
- `artifact_processor/runners/evtx/hayabusa.py`, `artifact_processor/runners/evtx/common.py`
- Hayabusa 3.9.0 `json-timeline --help`（`-b, --disable-abbreviations`）, `rules/config/channel_abbreviations.txt`
