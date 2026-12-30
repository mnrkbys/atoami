# ADR-0300: Read Host Settings, Service Account Hives and Text Records

- Status: Accepted
- Date: 2026-12-30
- Scope: `docs/design/05-configuration.md`「リポジトリ所有のRECmdバッチ」, `docs/design/15-disk-image-extraction.md`

## Context

A comparison of the default extraction and batches with a public artifact list and the two IR04 hosts found no row for the settings that decide what a host defends against and records, no hive of the service accounts, and no WER report, device installation log, `drivers/etc` or `Default.rdp`.

## Decision

- **A third repository batch, `host-config.reb`**, lists those settings under the existing categories. Values are output as they are.
- **`registry_dir` takes `config/DEFAULT` and the `NTUSER.DAT` / `UsrClass.dat` of `systemprofile`, `LocalService` and `NetworkService`**, at their paths on the volume through a new target key, `optional_preserved_paths`.
- **`file_collection` takes the text records.** No runner parses them.

## Alternatives Considered

### Add the settings to persistence.reb

Rejected. They are not persistence, and the `batch` column tells the two apart.

### Put the service hives in folders named like users

Rejected. `config/DEFAULT` and the folder of the `Default` profile differ only in case, and a made-up folder name could be a real user's.

### Read ChannelAccess and the BFE persistent filters

Not done. On the two IR04 hosts ChannelAccess adds 770 and 1,135 rows of Windows defaults, and the filters are binary values RECmd does not print.

## Consequences

- One more RECmd pass per host, and rows added to `registry_entries`.
- A missing key or value is no row.
- RECmd's batch output prints a binary value as `(Binary data)`, so the audit policy row shows only the key and its last write time.

## References

- [ADR-0293](0293-read-more-persistence-locations-with-a-recmd-batch.md)
