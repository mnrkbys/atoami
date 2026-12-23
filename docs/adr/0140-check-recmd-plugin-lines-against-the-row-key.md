# ADR-0140: Check That a RECmd Plugin Line Names the Row's Key Before Storing It

- Status: Accepted
- Date: 2026-11-04
- Scope: `docs/design/10-normalized-schema.md` 10.3「registry_entries」, `docs/design/14-quality-and-ops.md` 14.2・14.39, `artifact_processor/runners/registry/recmd.py`

## Context

`registry_entries` stores, for each `(plugin)` row of a RECmd batch output, the next line of that row's plugin file (for example `DFIRBatch_UnInstall.json`). The pairing assumes that RECmd writes the output rows and the plugin file lines in the same order. RECmd enumerates hives in parallel (ADR-0035), and several hives can feed one plugin file, so a difference between the two orders would store one row's plugin values on another row. Nothing checked this. ADR-0138 removed `plugin_detail_index`, which the user's question brought back to this assumption.

The user's Lenovo ThinkPad image was checked on 2026-11-04 (ten hives, 4,702 plugin lines). Each plugin line's `BatchKeyPath` was equal to the row's `KeyPath` (3,116) or named a subkey of it (1,312); 274 lines (`TaskCache`, `MountedDevices`) carry no `BatchKeyPath`. Three runs over the directory were also compared with ten runs of one hive each: all 63 `(plugin, hive)` sequences were identical. In those runs RECmd processed the hives in the same order each time and wrote each hive's rows contiguously, so a run where the order changes was not observed.

## Decision

When the plugin line assigned to a row has a non-empty `BatchKeyPath`, the runner checks, ignoring case, that it equals the row's `KeyPath` or names a subkey of it. A line that does neither is not used: the row keeps its `ValueData` fields as details, and the case is counted in `W_RECMD_PLUGIN_LINE_MISMATCH`, one warning per plugin file. The line still counts as consumed, so the pairing of the rows after it is unchanged.

## Alternatives Considered

- **Record the check result only.** The sample shows no mismatch, but if one happens, storing the wrong plugin values silently is worse than storing the row's own `ValueData`.
- **Search the plugin file for the line that matches.** Many lines share a `BatchKeyPath` (one key, many values), so a search would still guess. It would also need the whole file in memory instead of one forward reader.
- **Run RECmd once per hive.** Pairing would then be certain, at the cost of one RECmd start per hive and batch; ADR-0035 rejected this for its cost.

## Consequences

- A difference between the two orders shows up as a warning instead of wrong details, wherever the hives have different key paths (`SOFTWARE` and `NTUSER.DAT` both feeding `UnInstall`).
- Hives with the same key paths (several users' `NTUSER.DAT`) can still be swapped without detection, because a plugin line does not name its hive.
- Lines of plugins that write no `BatchKeyPath` are stored unchecked.

## Revisit When

- The warning appears on real data, or RECmd adds the hive to its plugin lines.

## References

- ADR-0035: Number Plugin Rows Within Their Hive ([0035](0035-number-plugin-rows-within-their-hive.md))
- ADR-0138: Identify a Registry Row by Its Hive, Batch and Place ([0138](0138-identify-registry-rows-by-hive-batch-and-place.md))
