# ADR-0011: Trust the Embedded Offset of `CCM_RecentlyUsedApps.LastUsedTime`

- Status: Accepted
- Date: 2026-08-26
- Scope: `docs/design/10-normalized-schema.md`「時刻の扱い(ccm_recently_used_apps)」, `docs/design/14-quality-and-ops.md`「warning code定義（WMI系Runner）」

## Context

Chapter 10's common rules fix two things about datetimes: every stored value is UTC, and an input whose offset is missing must not be guessed at — a naive value from an unknown origin timezone fails the record with `E_PARSE_DATETIME_TZ_UNKNOWN` unless the producing tool's specification pins it to UTC or to local time.

`CCM_RecentlyUsedApps.LastUsedTime` is declared `datetime` in the class definition, but `dissect.cim` resolves `CIM_TYPES.DATETIME` through `DataRegion.get_string()`, so the runner receives the CIM datetime text verbatim: `yyyymmddHHMMSS.ffffff±UUU`, where `UUU` is the offset from UTC **in minutes** (`+540` for UTC+9). The value therefore carries its own offset, which is the case chapter 10 already covers — 「入力オフセットを優先してUTCへ正規化する」.

Two things complicate that:

- The CIM datetime grammar allows any unspecified field, the offset included, to be filled with `*`. Carving tools treat the tail as opaque for exactly this reason: `davidpany/WMI_Forensics` splits the last four characters off into a separate `TimeZoneOffset` column and never resolves them, and `mandiant/flare-wmi`'s sample prints the date part and the offset part independently. An offset that cannot be read as a number is a shape the format permits, not a corruption.
- Microsoft does not document whether the Configuration Manager agent writes the host's offset or always emits `+000`. Published DFIR write-ups disagree, and both readings appear in tooling.

No SCCM-managed reference image is available to this project — the analysis pipeline's other WMI decisions were measured against a reference Windows 10 image, but that host has no Configuration Manager client and therefore no instances of this class. Nothing below was verified against real agent output; the rule has to be correct under either spelling of the offset.

The narrower question is what to do with a value whose offset cannot be read, because the store has no per-record failure channel: a runner that raises fails the whole task, and one repository holds every record of the capability.

## Decision

**The offset embedded in the value is authoritative.** The runner parses `±UUU` as minutes and converts to UTC. It does not consult the host's timezone, and it does not assume the value is already UTC when the offset says otherwise.

**The raw string is always preserved** in `details.LastUsedTime`, including for records that normalized cleanly. The column holds the converted value, so the raw field is the only place the original offset spelling survives.

**A value that cannot be converted yields a null `timestamp`, not a failed task.** When the offset is not numeric, when the date or time part is not a real instant, or when the value is all zeroes, `timestamp` and `timestamp_unix_ms` are null, the record is still emitted with its remaining columns, and the runner records one aggregated `W_WMI_TIMESTAMP_UNPARSED` warning naming how many records were affected.

The deviation from chapter 10's default is deliberate. `E_PARSE_DATETIME_TZ_UNKNOWN` exists for a case where the timestamp *is* the record — `event_timeline` rows without a time are not timeline entries — and where the failure signals a fixable invocation problem: `NTFS Log Tracker` writing local time because the UTC flag was not passed, or Hayabusa emitting offset-less output. Re-running after fixing the configuration produces different bytes.

Here neither holds. The evidentiary content of a `CCM_RecentlyUsedApps` record — the path, the user, the launch count, the product metadata — is intact without the timestamp, and the value comes from evidence rather than from a tool invocation, so a re-run reads the same bytes and fails identically. Because the offset is embedded per value, one repository can hold decodable and undecodable rows side by side; raising would discard every well-formed record in the repository to report one malformed one.

## Alternatives Considered

### A. Fail the task with `E_PARSE_DATETIME_TZ_UNKNOWN`

Rejected. This is chapter 10's stated default, and following it literally would be defensible if the failure were scoped to the record, as the chapter's wording implies (「当該レコードを失敗扱いにする」). There is no such scope: `merge_normalized_records()` writes a runner's whole result set, so the only failure a runner can express is a task failure. The trade is one undecodable offset against every other record in the repository, and the `PARSE` category's default `retryable=true` would additionally label the failure as re-runnable when it is not — the same mismatch that `E_PARSE_CIM_INVALID_DATABASE` was carved out for (14.2節).

### B. Assume UTC when the offset is undecodable

Rejected. It keeps every record on the timeline, and `+000` is what most published samples show. But it fabricates a timezone: if the agent does write the host's offset, an undecodable value on a UTC+9 host lands nine hours away from the truth, silently and with no marker in the row. Chapter 10 forbids exactly this inference, and the reason is stronger here than usual — this capability's whole purpose is placing an execution in time.

### C. Store the value as written and add a `time_zone_offset` column

Rejected. It preserves the most information and needs no interpretation at write time. It breaks the invariant that every `timestamp` in `normalized.sqlite` is UTC, which is what lets `query_by_intent` merge capabilities into one ordered timeline. A single column whose meaning depends on a neighbouring column would make every cross-capability query responsible for the conversion, and any path that forgot would interleave two clocks without erroring.

### D. Resolve the timezone from the host's registry

Rejected. `TimeZoneInformation` is available through `registry_entries`, so an undecodable offset could in principle be resolved from the same host's `SYSTEM` hive. That makes one capability's write path depend on another capability's output, which the scheduler does not order — tasks are `host × artifact × capability × runner` with no ordering relation (7章) — and which 10.6's 「解析順序を要求しない」 already rejects for `volume_info`. Unlike `$Boot`, the hive is also in a different artifact, so the runner could not read it itself as `mft_entries` reads `$J`.

## Consequences

### Positive

- A record's time is correct under either spelling of the offset, without the project having to settle a question Microsoft has not documented.
- One malformed value costs one timestamp instead of the whole repository's records.
- `details.LastUsedTime` keeps the original text, so a later reinterpretation is a re-read of `normalized.sqlite` rather than a re-parse of the CIM repository — and the raw JSONL under `raw/dissect_cim/` holds it too.
- The aggregated warning makes the null timestamps visible in `status.json` without one warning per record; a host with hundreds of instances stays readable.

### Negative

- Records with a null `timestamp` are invisible to timeline queries and reachable only through `query_records`, which is a silent absence at exactly the point an analyst is looking for execution evidence.
- The warning reports a count, not which records; identifying them needs a `timestamp IS NULL` query against the capability.
- If the agent turns out to always write `+000` while running on a host with a non-UTC clock, this decision stores local time labelled as UTC and does so without any signal. That failure mode is not detectable from the value alone.
- None of this is validated against real agent output; the first exposure to a genuine SCCM repository may show shapes the parser has not seen.

## Revisit When

An SCCM-managed image becomes available and shows either that the offset is consistently `+000` on hosts whose clock is not UTC — which would mean the value is local time carrying a wrong offset, and the conversion above would need inverting — or that undecodable offsets do not occur in practice, which would make alternative A affordable again.

## References

- `docs/design/10-normalized-schema.md`「共通規約（DB設計・運用）」「時刻の扱い(ccm_recently_used_apps)」「解析順序を要求しない」
- `docs/design/14-quality-and-ops.md`「warning code定義（WMI系Runner）」「既定`retryable`の例外」
- `docs/design/07-job-scheduler.md`（タスク単位と順序関係）
- `artifact_processor/runners/wmi/ccm_rua.py`
- <https://github.com/davidpany/WMI_Forensics>
- <https://github.com/mandiant/flare-wmi/blob/master/python-cim/samples/show_CCM_RecentlyUsedApps.py>
