# WebCache test fixtures

`WebCacheV01.dat.xz` and `WebCacheV01.dirty.dat.xz` are synthetic ESE databases for the BRW-078 tests
(docs/design/14-quality-and-ops.md 14.27, ADR-0160). Every value in them is made up by `generate.py`; nothing comes from a real
host, so they carry no personal data and no third-party license. They are covered by the repository's license
(AGPL-3.0-or-later). The script's module-level data (`CONTAINERS`, `ROWS`, `COOKIES`, `HSTS`, the `RESPONSE_*` values) is what the
tests compare against, so a change to the script changes the tests together.

- `WebCacheV01.dat.xz`: closed cleanly (header state 3). It holds `Containers` with eight containers, the `Container_<id>` tables of six
  of them (the other two have no table, which is normal), `CookieEntryEx_1` and `_2`, and `HstsEntryEx_1` with its `:version` row.
  - `Container_1` (`History`): a row with `ExpiryTime` 0 and a `PostCheckTime` of the largest int64.
  - `Container_2` (`MSHist01…`): a `ModifiedTime` that is the host's local time, five hours behind its `AccessedTime`.
  - `Container_3` (`Content`): a column the catalog does not declare (`UnknownColumn`).
  - `Container_4` (`iedownload`): `ResponseHeaders` in IE's layout (referrer, MIME type, temporary file, source URL, saved path), with four elements, with an odd length, and none.
  - `Container_9` (`iedownload` too, but its `Directory` is legacy Edge's package): the layout of legacy Edge (publisher, referrer, temporary file, source URL, saved path), and a row with an empty publisher.
  - `Container_7` (an app's container, with a `PartitionId`): no `FileExtension` column.
- `WebCacheV01.dirty.dat.xz`: the same content, then a container (`Container_8`, named `DirtyOnly` in `Containers`) was added and the
  process exited without closing the database (header state 2). The container is only in the transaction logs, so a reader that does
  not apply them does not see it.
- `dirty_logs/*.xz`: the transaction logs that database was left with (`V01.log`, `V01nnnnn.log`). The tests put them beside
  `WebCacheV01.dirty.dat` to have them applied (ADR-0074, ADR-0080), or leave them out to read the database as it is. The container
  has one committed row, and the row of the transaction that was open when the process exited is undone. Only `V01.log` is kept: the
  checkpoint, `.jfm`, `.jrs` and `V01tmp.log` files are not used by the replay. The dirty `.dat` already holds the `DirtyOnly` row of
  `Containers` (its page was written out), so tell the two readings apart by the `Container_8` table, not by the row count.

Regenerate them on Windows (the ESE engine is `esent.dll`), then compress each with `xz -9e`:

    uv run --no-project --python 3.13 generate.py <output directory>
    xz -9e -k <output directory>/clean/WebCacheV01.dat       # -> WebCacheV01.dat.xz
    xz -9e -k <output directory>/dirty/WebCacheV01.dat       # -> WebCacheV01.dirty.dat.xz
    xz -9e -k <output directory>/dirty/V01*.log              # -> dirty_logs/V01*.log.xz

The `iedownload` head is eight bytes ending in a NUL code unit, as a real head holds NULs, so it is an element of its own. The row with four
strings has a head without a NUL, which joins the first string: four elements, the case the design names (fewer than five gives no `download_*` value).

`expected.json` is what `esentutl /r` made of the dirty database: its user tables' rows and a digest of every line of every tree (the form of
`tests/fixtures/ese/`, written with `tests/ese_oracle.py`). On 2026-11-12 a copy of the dirty `WebCacheV01.dat` with `V01*.log` was recovered
on Windows with `esentutl /r V01 /d` (header state 3); the new root page of `Container_8` has the flags `0xa803` there, which the replay
reproduces (14.18). To rewrite it, recover a copy the same way and run `ese_oracle.rows` / `ese_oracle.digest` on the result.
