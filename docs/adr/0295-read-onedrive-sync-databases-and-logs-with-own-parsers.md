# Read OneDrive Sync Databases and Logs With Own Parsers

- Status: Accepted
- Date: 2026-12-29
- Scope: new artifact type and capabilities, Windows extraction profile

## Context

AtoAmi does not read OneDrive's sync records or activity logs. OneDriveExplorer (MIT, with a `helpers/` directory that carries a GPL-3.0 license file) reads both but does not start on Linux, where `ctypes.windll` is missing. ydkhatri/OneDrive's `odl.py` (MIT) runs on Linux, but drops records by function name, keeps only ASCII strings, writes CSV only and does not report truncated files in a form a runner can use.

## Decision

- Add the artifact type `onedrive_dir` and the capabilities `onedrive_items`, `onedrive_deletions` and `onedrive_logs`.
- Read the SQLite databases with our own code from a copy that keeps `-wal` and `-journal`.
- Write our own ODL reader, based on the format handling of `odl.py`, and credit it in `THIRD_PARTY_NOTICES.md` with its MIT notice. Copy no code from OneDriveExplorer.
- Keep every log record. Do not interpret status values or function parameters.
- Do not read the legacy `<UserCid>.dat` files yet; warn when they are the only record.
- Add `pycryptodome`, already locked as a transitive dependency, as a direct dependency.

## Alternatives Considered

- Run OneDriveExplorer: does not run on Linux, and its output adds its own reading of the values.
- Run `odl.py` as an external tool: record filtering and the loss of non-ASCII names cannot be turned off without changing it.
- Decode structured parameters with per-version definitions as OneDriveExplorer does: a large set of definitions to keep current.

## Consequences

- Schema changes across OneDrive versions are ours to follow.
- Values of `fileStatus` other than 8 and every `SafeDelete.db` table are unverified: the public samples hold none.
- Numbers and structures in log parameters are not shown.

## Revisit When

- A sample with cloud-only files, deletion records or a work account database is available.
- A case depends on `.dat` files or on a parameter the reader does not decode.

## References

- `docs/design/10-normalized-schema.md` 10.14
- <https://github.com/ydkhatri/OneDrive>, <https://github.com/Beercow/OneDriveExplorer>
