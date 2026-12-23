# ADR-0266: Store the Columns of Old-Format Amcache File Entries

- Status: Accepted
- Date: 2026-12-17
- Scope: `docs/design/10-normalized-schema.md` 10.3「旧形式のCSVの列」, `docs/design/08-runner-contract.md`「AmcacheParserのデータベースと古い形式」, `docs/design/14-quality-and-ops.md`「14.94」, `artifact_processor/runners/registry/amcache_catalog.py`, `amcache_parser.py`, `runners/time_kind_meanings.py`

## Context

A hive of Windows 8, 8.1 or Server 2012 R2 keeps file entries under `Root\File`, with hexadecimal numbers as value names. AmcacheParser writes them to CSVs with the same names as for `Root\InventoryApplicationFile`, but with columns it names itself. The catalog declared only the new columns (ADR-0135), so on the IR04 domain controller all 136 rows had no program name, no time row, and most values in `details.undeclared_columns`; `from` / `to` dropped the host's Amcache entirely.

The hive on that host holds only values `15`, `16`, `17`, `100` and `101`, so an empty name or size there is the evidence, not a defect. Reading AmcacheParser's source found two behaviors that are not: values it does not find are written as `0` for `BinaryType`, `BinFileVersion`, `BinProductVersion`, `LinkerVersion`, `IsLocal` and `GuessProgramID` (the runner was storing `"0"` in `binary_type` and the two version columns), and the MFT sequence number is taken by trimming trailing zeros from the first four characters of the key name, which is wrong for a multiple of 16.

The user chose on 2026-12-17 to map the columns that mean the same and keep the rest apart.

## Decision

1. **A column with the same meaning as a new-format one goes into that column**: `ProgramName`, `ProgramID`, `FileID` (the key name), `FileSize`, `CompanyName`, `FileVersionString`, `FileDescription`, `LanguageID` and `FileIDLastWriteTimestamp`, beside those already named alike.
2. **`BinaryType`, `BinFileVersion` and `BinProductVersion` get columns of their own** (`old_...`): a numeric code and packed integers, not the words and dotted versions of the new format.
3. **The rest get their own columns, and every time is a child row** (ADR-0082).
4. **`0` becomes null in `BinaryType`, `BinFileVersion`, `BinProductVersion` and `LinkerVersion` only.** No real value of those is zero. `IsLocal` and `GuessProgramID` are stored as written, because `0` is a value they can have; the chapter says it may also mean absent.
5. **The MFT numbers are stored as AmcacheParser writes them**, with the sequence defect noted in the chapter. The runner does not derive its own values from the key name.
6. **A CSV is read as the old layout when its header has `FileIDLastWriteTimestamp`**, which the new layout never writes (it has `FileKeyLastWriteTimestamp`). Column order plays no part. `BinaryType`, `BinFileVersion` and `BinProductVersion` are named alike in both, so the layout decides where they go.
7. `runner_version` of `AmcacheParserChildTableRunner` goes up. `_OldFormat_` CSVs of hives that have both layouts stay unstored.

## Alternatives Considered

### Store every old column under its own name

Faithful and free of interpretation, but the program name, the key time and the size would sit in different columns by operating system, and a query would need both.

### Map everything, including the binary type and versions

`binary_type` and the version columns would mix two vocabularies, and the false zeros would read as values.

### Derive the sequence number from the key name in the runner

It would be right for multiples of 16, but the runner would then produce a value the tool did not, from a reading of the key name that rests on the same source.

## Consequences

- Old-format rows appear on the time axis, up to six rows per entry, `link_date` included.
- Cases with such hives have to be rerun.

## Revisit When

- AmcacheParser changes how it writes absent values or the sequence number.
- A real Windows 8 sample shows values `0`–`12` behaving differently from the table.

## References

- [ADR-0135](0135-split-amcache-into-one-capability-per-csv.md)
- [ADR-0082](0082-make-every-time-of-a-multi-time-row-a-child-row.md)
