# ADR-0110: Collect Amcache's SQLite Databases Now, and Store Their Rows Once a Real Sample Exists

- Status: Accepted
- Date: 2026-10-29
- Scope: `docs/design/03-data-model.md` 3.1.5, `docs/design/08-runner-contract.md`「AmcacheParserのデータベースと古い形式」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`「warning code定義（AmcacheParser Runner）」 and 14.30, `docs/design/15-disk-image-extraction.md` 15.4, `config/extract_profiles/windows-default.yaml`

## Context

On Windows 11 26H1 and later, Amcache records programs, files, shortcuts, devices and drivers in SQLite databases next to `Amcache.hve` (`Inventory*.db`). These replace the hive's `Root\Inventory*` keys. AmcacheParser 2026.10 reads them, along with the other `*.db` in the folder and their `-wal` and `-journal`, and writes them to separate CSVs:

- `<csvf>_Databases_<kind>.csv`, the hive's kinds with every database column
- `<csvf>_Databases_<table>.csv`, the other databases' tables and their `Metadata`

It also now writes the old-format keys of hives upgraded from Windows 8 to `<csvf>_OldFormat_<kind>.csv`. This was checked in the AmcacheParser source on 2026-10-29.

The project could not use any of this yet:

- The extraction profile took only `Amcache.hve` and its two logs, so an image of a 26H1 host lost the databases at extraction.
- The runner reads only the hive CSVs, selected by exact name. If the databases reached it, their rows would be dropped with no trace.
- By default AmcacheParser copies the databases into a `Temp` folder next to itself, and stops with exit code 1 if that folder cannot be written.

No real database was available. The analysis host runs Windows 11 25H2 (build 26200), and AmcacheParser's public tests build synthetic databases in code.

## Decision

The user chose to collect first and store later:

- **Extract the databases now.** The `amcache_dir` profile also takes `/Windows/AppCompat/Programs/*.db`, `*.db-wal` and `*.db-journal`, which is exactly what AmcacheParser reads from that folder. On a host before 26H1 the three patterns match nothing and each records `W_EXTRACT_TARGET_MISSING`, as `RecentFileCache.bcf` and `INFO2` already do on hosts that lack them. The user chose to keep that rule rather than silence empty globs or mark optional patterns now (chapter 12).
- **Do not store database or old-format rows yet.** For each such CSV that has rows, the runner records `W_AMCACHE_CSV_NOT_STORED` with the row count. The CSV stays in the raw output.
- **Give AmcacheParser a temporary folder of its own.** `--temp` points to `_tmp/amcache_parser/` in the Capability directory. The runner creates it empty before the run and removes it afterwards.

Mapping the database rows into `amcache_entries` is left until a real sample exists (chapter 12).

## Alternatives Considered

### Design the storage from AmcacheParser's synthetic test databases

Rejected by the user for now. The column set, the values a real system writes, and how hive and database rows overlap on an actual 26H1 host are unknown. A mapping built on synthetic tables would likely need redoing, and would change stored rows when it was.

### Leave everything until a sample exists

Rejected. Images of 26H1 hosts processed in the meantime would lose the databases at extraction, and the runner would drop any databases a hand-registered `amcache_dir` carries without saying so.

## Consequences

- On a 26H1 or later host, `amcache_entries` may be almost empty. `W_AMCACHE_CSV_NOT_STORED` says why, and the raw CSVs hold the data.
- On Linux aarch64, AmcacheParser cannot load SQLite (ADR-0105). This only matters once databases are present.
- AmcacheParser fails on a database it cannot read, as it does on a hive (ADR-0106 keeps the single-file tools strict). Re-verification catches unreadable files before the tool runs (ADR-0109).

## Revisit When

- A real `C:\Windows\AppCompat\Programs\` from a Windows 11 26H1 or later host is available.

## References

- ADR-0014: Treat amcache as a Directory Artifact
- ADR-0043: A Single Registry Hive Is Its Whole Input
- ADR-0105: Follow EZ Tools to .NET 10, and Pin the Unsigned Native Libraries by SHA-256
- ADR-0106: Read the Output of a Directory-Walking EZ Tool That Exits with Code 1
- ADR-0109: Reject Evidence That Cannot Be Read with `E_INPUT_UNREADABLE`
- EZ Tools change log, 2026.10 (October 2026), AmcacheParser, https://ericzimmerman.github.io/changelog/ (read 2026-10-29)
- EricZimmerman/AmcacheParser `master` (pushed 2026-10-25): `AmcacheParser/Program.cs`, `Amcache/AmcacheDatabases.cs`, `AmcacheParser.Test/DatabaseTests.cs`
