# ADR-0068: Parse the Recycle Bin and RecentFileCache In-House

- Status: Accepted
- Date: 2026-10-17
- Scope: `docs/design/03-data-model.md`, `docs/design/05-configuration.md`, `docs/design/10-normalized-schema.md`「recycle_bin_entries」「recentfilecache_entries」「recordsテーブル共通フィールド」, `docs/design/14-quality-and-ops.md`, `docs/design/15-disk-image-extraction.md`, `docs/mcp/02-query-contract.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/`, `artifact_processor/extract/`

## Context

The user asked to add the EZ Tools the project did not use yet, starting with RBCmd (Recycle Bin) and RecentFileCacheParser. Running them on real data showed that neither tool adds anything a short in-house parser would not, and that both get in the way.

**Recycle Bin.** Since Vista, each deleted item has a `$I` file in `\$Recycle.Bin\<SID>\` holding the original path, the size and the deletion time, and a `$R` file (or directory) holding the content. Before Vista there was one `INFO2` file per Recycle Bin directory: `\Recycler\<SID>\INFO2` on Windows NT, 2000 and XP with NTFS, `\Recycled\INFO2` on Windows 95, 98 and ME with FAT32. The formats are public: `$I` version 1 (Vista to 8.1) has a fixed 520-byte path, version 2 (Windows 10 and later) a length-prefixed one. The three `$I` files on the Windows 10 sample matched this layout byte for byte. `INFO2` is described in Keith Jones's paper: a 20-byte header with the record size at 0x0C (800 on XP), and records holding an ANSI path, an index, a drive number, a FILETIME and the size on disk. The content file is renamed to `D<drive letter><index><original extension>` (`JONES.TXT` becomes `DC1.TXT`). RBCmd writes only CSV, and the SID, which tells whose Recycle Bin a file was in, is only in the directory name. The extract stage flattens profile targets to their base name, so the SID was lost before any tool could see it, and two users' `$I` files with the same name would make the whole profile invalid. The user also expects Recycle Bin files to be collected file by file, outside `extract`, and later to retrieve `$R` content ad hoc.

**RecentFileCache.** `RecentFileCache.bcf` exists only where the Application Experience libraries are version 6.1 (Windows 7 and Server 2008 R2 without KB2952664); later libraries use `Amcache.hve` (ANSSI, "Analysis of the AmCache", 2019). It holds the lowercase paths of executables that AeLookupSvc checked for shims, and their dependencies, since the last nightly ProgramDataUpdater run. It is not every execution (not from USB or network shares, and it depends on the location and on how long the file has existed), the order is not always chronological, and there are no timestamps. The format is a 16-byte fixed header (`FEFFEEFF 11220000 03000000 01000000`), 4 bytes of unknown meaning (not a plain CRC32 of the file), then `[length in characters][UTF-16LE path][2-byte terminator]` to the end of the file. RecentFileCacheParser adds only the file system times of the copy it was given, which are times of the collection, not of the host. It exits with 0 even when the signature is wrong.

## Decision

- **`RecycleBinRunner` and `RecentFileCacheRunner` parse the files in-house.** RBCmd and RecentFileCacheParser are not used. No code is taken from them or from other parsers; the layouts come from the public descriptions above and the samples.
- **Two new ArtifactTypes, `recycle_bin_dir` and `recentfilecache_dir`**, with the capabilities `recycle_bin_entries` and `recentfilecache_entries`. Both accept a single file as well as a directory, as `amcache_dir` does.
- **The runner finds the files by name and walks the input recursively**: `$I*` and `INFO2` for the Recycle Bin, `*.bcf` for RecentFileCache (a single-file input is read whatever its name). A file collected alone, a flat directory of `$I` files and the `<SID>/$I…` layout all work.
- **The SID is the name of the file's parent directory when it has the form of a SID** (`S-1-` followed by numbers), and null otherwise. It is not looked up anywhere else.
- **The extract profile gains a `{dir}` placeholder for `paths`.** It matches one directory level and keeps its name as a directory in the output: `/$Recycle.Bin/{dir}/$I*` is extracted as `<SID>/$I…`. Only `$I` and `INFO2` are extracted; `$R` content is left for ad hoc extraction.
- **A Recycle Bin row has `action = DELETE`** at the deletion time. Chapter 10 reserved `DELETE` for the NTFS journals; it now also covers the Recycle Bin, which records the deletion itself. The row also carries the name of the matching content file (`$R…`, or `D<drive><index><extension>` for `INFO2`), so an ad hoc extraction can be built from it.
- **A RecentFileCache row is one path, with its position in the file.** The capability has no time axis and `action` is null. The unknown header field is kept in `details` as it is.

## Alternatives Considered

- **RBCmd with a post-processing step for the SID.** The SID would have to come from the CSV's `SourceName`, which is the path RBCmd was given, so the extract stage would still have to keep the directory. The tool would then contribute only the parsing of two fixed layouts.
- **Keep the SID in a per-user key (`per_user_paths`).** `{username}` expands `/Users/*` and fills `metadata.user_map`; a SID directory is not a user directory, and mixing the two would make `user_map` wrong.
- **RecentFileCacheParser.** Its only extra output is the collection time of the copy, which would have to be dropped.
- **Give RecentFileCache rows the file's modification time.** That time belongs to the file, not to any entry, and copying it into every row would claim an execution time the artifact does not record. It is available from `mft_entries` when `$MFT` is collected.

## Consequences

- Neither capability needs an external tool or the .NET runtime.
- `extract` writes `W_EXTRACT_TARGET_MISSING` for the targets a Windows version does not have (`RECYCLER`, `RECYCLED` and `RecentFileCache.bcf` on Windows 10 and 11). Choosing targets by Windows version is a separate issue.
- `INFO2` is tested only on synthetic files built from the published layout, because no XP sample is available.

## Revisit When

- An `INFO2` sample shows a record size other than 800 or a layout the parser does not read. The paper describes only the XP layout; Windows 95, 98 and ME files have not been examined.
- A `$I` version other than 1 and 2 appears.
- The extract stage learns the Windows version of a volume, so targets that only exist on some versions can be skipped quietly.

## References

- Keith J. Jones, "Forensic Analysis of Microsoft Windows Recycle Bin Records" (2003)
- ANSSI, "Analysis of the AmCache" (2019), sections 2.1–2.2 and appendix C
- [ADR-0014](0014-amcache-as-a-directory-type.md), [ADR-0049](0049-narrow-the-jumplist-extraction-patterns-by-extension.md)
