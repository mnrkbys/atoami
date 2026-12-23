# ADR-0019: Keep Both Machine Identities a Jump List Records

- Status: Accepted
- Date: 2026-08-28
- Scope: `docs/design/10-normalized-schema.md`「jumplist_files table」, `artifact_processor/runners/jumplist/jlecmd.py`

## Context

`jumplist_files.machine_id` / `mac_addr` were mapped from JLECmd's `MachineID` / `MachineMACAddress` CSV columns. The Automatic CSV also carries `Hostname` and `MacAddress`, which the schema dropped. Read from the CSV alone the four look like two spellings of one thing, and the shorter pair reads better.

JLECmd's JSON output shows they are two different structures:

| CSV column | JSON path | Automatic | Custom |
| --- | --- | --- | --- |
| `Hostname` / `MacAddress` | `DestListEntries[].Hostname` / `.MacAddress` | 170 | — |
| `MachineID` / `MachineMACAddress` | `…Lnk.ExtraBlocks[].MachineId` / `.MacAddress` | 143 | 57 |

The first pair is written by the DestList: the machine whose shell wrote this jump list entry. The second is the LNK's TrackerDataBlock — the machine that created the shortcut, which travels with the LNK when it is copied. The JSON gives both leaves the name `MacAddress`; the CSV renames the TrackerDataBlock one to `MachineMACAddress` to keep them apart, which is why no `MachineMacAddress` appears anywhere in the JSON.

Measured over the reference host's 170 Automatic DestList entries:

| Observation | Count |
| --- | --- |
| Entries carrying a TrackerDataBlock | 143 |
| Entries without one (`Hostname` empty and `MacAddress` all-zero too) | 27 |
| `Hostname` equal to `MachineID`, where both are present | 142 / 142 |
| `MacAddress` equal to `MachineMACAddress`, where both are present | 142 / 143 |

One entry disagrees: DestList `00:00:5e:00:53:01` against TrackerDataBlock `00:00:5e:00:53:02` (the measured MAC addresses are replaced with documentation values to keep a personal identifier out of the repository). That single row is the reason the two are worth separating — it says the entry was recorded on a different NIC from the one that created the shortcut.

**CustomDestinations has no DestList at all.** Its 57 entries carry only the TrackerDataBlock, and the Custom CSV has no `Hostname` / `MacAddress` columns.

## Decision

**Both pairs are stored, under names that say which structure they came from.**

| Column | Source | Present in |
| --- | --- | --- |
| `machine_id` / `mac_addr` | LNK TrackerDataBlock | Automatic and Custom |
| `destlist_hostname` / `destlist_mac_addr` | DestList entry | Automatic only; NULL for Custom |

`machine_id` / `mac_addr` keep both their names and their source. They mean the same thing as `lnk_access.machine_id` / `mac_addr` — the TrackerDataBlock of an LNK — so the two capabilities stay joinable on them, and a reader who knows one knows the other.

The DestList pair takes a prefixed name rather than the bare one, because the bare name is already spoken for and because the prefix is the only thing that says which of the two structures a value came from.

`DestListVersion`, `LastUsedEntryNumber` and `HasSps` join `details` in the same change: they describe the jump list file rather than the entry, and were dropped entirely.

## Alternatives Considered

### A. Replace `machine_id` / `mac_addr` with the DestList pair

Rejected. The names `Hostname` / `MacAddress` are the clearer pair, and on this host the values agree in 142 of 143 comparable rows, so the substitution looks free. It is not: CustomDestinations has no DestList, so all 57 Custom entries would hold NULL in both columns where they currently hold a TrackerDataBlock value. It also breaks the correspondence with `lnk_access.machine_id`, whose only possible source is the TrackerDataBlock — the same column name in two capabilities would mean two different structures.

### B. Rename the tracker pair to `tracker_machine_id` / `tracker_mac_addr` and leave the DestList pair unstored

Rejected. It answers the naming complaint at no storage cost and makes the surviving column's source explicit. It keeps discarding the DestList pair, including the one row where the two disagree, and it would put `jumplist_files.tracker_machine_id` beside `lnk_files.machine_id` holding the identical kind of value under different names — moving the confusion rather than removing it.

### C. Store one pair and record the disagreement as a warning

Rejected. It keeps the table narrow and still surfaces the interesting case. A warning is a count in `status.json`, not a queryable value: the analyst would know some row disagreed without being able to select it. The disagreement is evidence about a specific entry, so it belongs in that entry's row.

### D. Collapse both into one pair, preferring the DestList and falling back to the tracker

Rejected. It fills every row and keeps two columns. The stored value would then mean "whichever structure happened to have one", so no query could ask about either structure specifically, and the 142 agreeing rows would be indistinguishable from the one that does not.

## Consequences

### Positive

- The 57 Custom entries keep their machine identity, which alternative A would have emptied.
- The one row where the two structures disagree is selectable (`destlist_mac_addr <> mac_addr`), which is the query that finds jump list entries recorded away from where their shortcut was made.
- `machine_id` / `mac_addr` mean exactly what they mean in `lnk_access`, so a join across the two capabilities needs no per-capability knowledge.
- `details` gains the three jump list file attributes that were being discarded.

### Negative

- Two more columns on a table that already has 24, and on this host they duplicate the tracker pair in 142 of 143 rows.
- The `destlist_` prefix makes the pair look subordinate to the unprefixed one, when in fact the DestList is the jump list's own record and the TrackerDataBlock is the embedded LNK's. The naming reflects which column existed first, not which structure is primary.
- Existing `normalized.sqlite` files gain the columns only on re-analysis, as with any schema change (8章「スキーマ変更時のテーブル再作成」).

## Revisit When

`lnk_access` acquires a second machine-identity source of its own, which would make the bare `machine_id` ambiguous there too and argue for prefixing both capabilities at once.

## References

- `docs/design/10-normalized-schema.md`「jumplist_files table」「フィールドマッピング」「lnk_files table」
- `docs/design/08-runner-contract.md`「スキーマ変更時のテーブル再作成」
- `artifact_processor/runners/jumplist/jlecmd.py`
- JLECmd 2026.5.0 JSON output（`samples/results/jlecmd/*.json`）
