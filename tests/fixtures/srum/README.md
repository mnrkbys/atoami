# SRUM test fixtures

`SRUDB.dat.xz` and `SRUDB.dirty.dat.xz` are synthetic ESE databases for `tests/test_srum_runner.py`
(docs/design/14-quality-and-ops.md 14.16). Every value in them is made up by `generate.py`; nothing comes from a real
host, so they carry no personal data and no third-party license. They are covered by the repository's license
(AGPL-3.0-or-later).

- `SRUDB.dat.xz`: closed cleanly (header state 3).
- `SRUDB.dirty.dat.xz`: the same content, then a table was added and the process exited without closing the
  database (header state 2). The added table (`{DD6636C4-…}`) is only in the transaction logs, so a reader that does
  not apply them does not see it.
- `dirty_logs/*.xz`: the transaction logs that database was left with (`SRU.log`, `SRU00001.log`, `SRU00002.log`). The tests
  put them beside `SRUDB.dirty.dat` to have them applied (docs/design/14-quality-and-ops.md SRM-008, ADR-0074); the
  table has one committed row, and the row of the transaction that was open when the process exited is undone.

Regenerate them on Windows (the ESE engine is `esent.dll`), then compress each with `xz -9e`:

    uv run --no-project --python 3.13 generate.py <output directory>
    xz -9e -k <output directory>/clean/SRUDB.dat       # -> SRUDB.dat.xz
    xz -9e -k <output directory>/dirty/SRUDB.dat       # -> SRUDB.dirty.dat.xz
    xz -9e -k <output directory>/dirty/SRU*.log        # -> dirty_logs/SRU*.log.xz

The tests' expected values are written out from the values `generate.py` sets, so a change to the script changes
the tests together.
