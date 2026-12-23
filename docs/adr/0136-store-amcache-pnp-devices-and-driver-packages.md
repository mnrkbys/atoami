# ADR-0136: Store Amcache's PnP Devices and Driver Packages, Keeping Their Install Dates as Dates

- Status: Accepted
- Date: 2026-11-04
- Scope: `docs/design/10-normalized-schema.md` 10.3「Amcache」・「パターンB」, `docs/design/03-data-model.md`, `docs/design/05-configuration.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.37, `docs/mcp/08-capability-query-profile.md`, `config/config.yaml`, `config/mcp.yaml`, `artifact_processor/vocabulary.py`, `artifact_processor/runners/registry/`, `artifact_processor/mcp/`

## Context

ADR-0135 split Amcache into one capability per AmcacheParser CSV but left out `DevicePnps.csv` (the `Root\InventoryDevicePnp` keys) and `DriverPackages.csv` (`Root\InventoryDriverPackage`). The user asked to add them once that stage was merged.

- `DevicePnps.csv` lists every Plug and Play device the system inventoried: USB storage, phones, input devices. It names the device (`Description`, `BusReportedDescription`, `Manufacturer`, `Model`, `HWID`), how it was attached (`Enumerator`, `ParentId`, `LocationPaths`), its driver (`DriverName`, `DriverPackageStrongName`, `Inf`) and when it was installed (`InstallDate`, `FirstInstallDate`). `ContainerId` joins it to the device containers. It is a second record of external devices, in a different hive from the SYSTEM hive's USB keys.
- `DriverPackages.csv` lists driver packages in the driver store: `Inf`, `Provider`, `Class`, `Version`, the driver date and whether the package is in-box. It records how a third-party driver arrived, which matters when a vulnerable driver is brought in.

AmcacheParser passes `InstallDate`, `FirstInstallDate` and `DriverVerDate` through as the registry strings. On the user's Windows 11 host (148 PnP rows, collected from a VSS snapshot) they are `MM-DD-YYYY`: the second number exceeds 12 in 138 rows and the first never does. They carry no time and no time zone. `DriverPackages.csv`'s `Date` and both CSVs' `KeyLastWriteTimestamp` are full timestamps with an offset.

## Decision

1. Two capabilities, following ADR-0135 (CSV columns as columns by type, position keys, nothing dropped):
   - `amcache_device_pnps`: pattern A, with `key_last_write_timestamp` as the time axis; served by `AmcacheParserRunner`.
   - `amcache_driver_packages`: pattern B, with the times `key_last_write_timestamp` and `date`; served by `AmcacheParserChildTableRunner`.
2. A new column type, *date*: `MM-DD-YYYY` becomes the text `YYYY-MM-DD`. A value that does not parse is null, with the original in `details.unconvertible_columns`. Dates are neither child times nor a time axis.
3. `driver_packages.is_active` is an INTEGER, because AmcacheParser writes `0`/`1` and not `True`/`False`.
4. MCP tags: PnP devices get `system_info`, like the device containers; driver packages get `software_inventory`.

## Alternatives Considered

- **Make the install dates times at UTC midnight.** UAL's `day` does this, but UAL documents its days as UTC. Nothing tells which time zone a PnP install date was written in, and 10章「共通規約」 forbids completing a missing offset by guess.
- **Keep the dates as the registry strings.** `MM-DD-YYYY` does not sort or compare as text. Reordering the three fields loses nothing.
- **Infer the field order per value.** The order is the same in every row of the sample, and a value such as `03-04-2024` cannot be decided on its own. The order is fixed as `MM-DD-YYYY`, and anything else is left unconverted.

## Consequences

- Each `run` of an `amcache_dir` starts AmcacheParser five times.
- Device and driver-package rows become searchable and join to the device containers (`container_id`) and, for packages that are not in-box, to the driver binaries (`driver_package_strong_name`). In-box packages do not appear in `DriverPackages.csv` on the sample.

## Revisit When

- A sample shows an install date in another order or form.

## References

- ADR-0135: Split Amcache into One Capability per AmcacheParser CSV ([0135](0135-split-amcache-into-one-capability-per-csv.md))
- ADR-0072: Parse UAL In-House, with Daily Access Counts as Child Rows on UTC Days ([0072](0072-parse-ual-in-house-with-daily-counts-as-child-rows.md))
