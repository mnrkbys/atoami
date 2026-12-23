# ADR-0018: Keep Every Volume a Prefetch File References

- Status: Accepted
- Date: 2026-08-27
- Scope: `docs/design/10-normalized-schema.md`「pf_files table」, `artifact_processor/runners/prefetch/pecmd.py`

## Context

`pf_files.volume_serial` was declared as a single TEXT column sourced from a PECmd field named `VolumeSerial`. No such field exists. PECmd emits one numbered group per volume the Prefetch file references — `Volume0Name` / `Volume0Serial` / `Volume0Created`, `Volume1Name` / … — and the runner read `Volume0Serial` alone, discarding everything else.

Measured over 549 Prefetch files from the reference host:

| Observation | Count |
| --- | --- |
| Files referencing two or more volumes | 5 |
| Files PECmd flagged with `Note: File contains > 2 volumes! Please inspect output from main program for full details!` | 1 |
| Distinct volume serials referenced | 4 (`CEF3D9C2` 549, `2A59F263` 3, `B6F1C893` 1, `8612E502` 1) |

Volume 0 is not the collected volume, and not even reliably the volume the executable ran from. `BITLOCKERWIZARDELEV.EXE` carries `Volume0Serial = B6F1C893` with an all-zero device name and `Volume1Serial = CEF3D9C2`, the volume this host's `$Boot` reports. Storing volume 0 therefore stored the wrong serial for exactly the entries where the question matters.

That question is one chapter 10 already poses. 「他アーティファクトとの突合」 uses `volume_info.volume_serial_32` to decide 「その記録が本当に収集済みのボリュームの話か」, and warns that a Prefetch record pointing at an uncollected volume must not be mistaken for a wiped executable. The same section notes that `files_loaded` paths are prefixed with a volume device name (`\VOLUME{01dcea16f3c49a73-cef3d9c2}\WINDOWS\...`) that has to be stripped before joining to `mft_entries.path` — and the device name is `Volume{N}Name`, which the schema had no column for at all.

`Volume{N}Created` is the volume's creation time. On a removable device it is the strongest single indicator that two hosts saw the same physical medium.

## Decision

**`pf_files.volume_serial` is replaced by `pf_files.volumes`, a JSON array holding one object per volume PECmd reported**, in the tool's own order:

```json
[{"serial": "B6F1C893", "name": "\\VOLUME{0000000000000000-b6f1c893}", "created": null},
 {"serial": "CEF3D9C2", "name": "\\VOLUME{01dcea16f3c49a73-cef3d9c2}", "created": "2026-05-22T18:15:21.420043Z"}]
```

`created` is normalized to UTC like every other datetime in the store, and is null where PECmd wrote nothing. A Prefetch file that names no volume stores `[]`.

**PECmd's `Note` is carried into `details`.** The tool emits at most two volume groups in its JSON and says so in `Note` when the Prefetch file holds more, so `volumes` can be a truncated view of the artifact. Storing the note is what makes that truncation visible to a reader instead of silently presenting two volumes as all of them.

The parent table's UNIQUE key does not include the volume, so this is a column replacement rather than a key change: `ChildTableRunner` compares the live DDL against the one `ChildTableSpec` generates and rebuilds `pf_files` when they differ, so an existing `normalized.sqlite` picks the new shape up on the next run.

## Alternatives Considered

### A. Keep `volume_serial` as the primary volume and add `volumes` beside it

Rejected. It leaves every existing query working and adds the full list for those who want it. But it requires a definition of "primary", and the measurements above show there is none to be had: volume 0 is whichever group PECmd wrote first, and on the one multi-volume entry examined it is the volume that was *not* collected. A column named `volume_serial` that holds an arbitrary member of a set invites exactly the misreading chapter 10 warns about — treating a record about another volume as a record about this one.

### B. Expand to fixed columns (`volume_serial_0`, `volume_serial_1`, …)

Rejected. It keeps every value in a column SQL can index and group by, which the JSON array does not. The count is unbounded in the artifact and capped at two in the tool's JSON, so any fixed number is either wasteful or wrong, and the `Note` case proves the cap is reached in practice. The three fields per volume would triple the column count as well.

### C. Promote the volume list to its own table

Rejected. One Prefetch file references a handful of volumes, and a `pf_volumes` table would make pattern B into a three-level structure that `ChildTableSpec` does not model — the spec declares one parent and one child, and the DDL, the unique keys and the JSON decode map are all generated from that single declaration (ADR-0008). The volumes are attributes of the Prefetch file, not events on a timeline, so they do not earn the structure the way `records` does.

### D. Keep only the serials, as a JSON array of strings

Rejected. It covers the multi-volume correlation question with the least storage. It drops `Volume{N}Name`, which is the string that has to be stripped from `files_loaded` paths before they can be joined to `mft_entries.path`, and `Volume{N}Created`, which is the field that identifies a removable device across hosts. Both are already in the tool's output; discarding them means re-running PECmd to answer a question the store could have answered.

## Consequences

### Positive

- A Prefetch record can be tested against `volume_info.volume_serial_32` for *any* volume it references, so 「収集済みのボリュームの話か」 is answerable for the multi-volume entries rather than only the single-volume ones.
- The `\VOLUME{...}` prefix on `files_loaded` entries can be resolved from the same row that carries them.
- Where PECmd truncated the list, `details.Note` says so.

### Negative

- `volumes` is JSON text, so a query filtering on a serial needs `json_each` / `json_extract` rather than a column comparison, and no index serves it. `pf_files` holds one row per Prefetch file — 549 on the reference host — so a full scan is cheap here, but it is a scan.
- Existing `normalized.sqlite` files hold `volume_serial`. The rebuild is automatic but destructive per `_source`: the capability's rows are recreated from a fresh PECmd run, so a case that is not re-analyzed keeps the old column and the old single value.
- Three fields per volume is more text per row than one serial was, on a capability whose row count scales with the number of executables a host has ever run.

## Revisit When

PECmd starts emitting more than two volume groups in its JSON output, which would make `details.Note` unnecessary — or a query pattern appears that filters on volume serial often enough to want it indexed, which would argue for alternative C after all.

## References

- `docs/design/10-normalized-schema.md`「pf_files table」「他アーティファクトとの突合」「共通規約（DB設計・運用）」
- `docs/design/08-runner-contract.md`「スキーマ変更時のテーブル再作成」
- `docs/adr/0008-declare-pattern-b-parent-columns-as-data.md`
- `artifact_processor/runners/prefetch/pecmd.py`, `artifact_processor/runners/schema.py`
