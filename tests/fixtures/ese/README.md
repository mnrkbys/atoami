# ESE log replay fixtures

For `tests/test_ese_replay.py` (docs/design/14-quality-and-ops.md 14.18, ADR-0074). Every value is made up by
`generate.py`; nothing comes from a real host, so the files carry no personal data and no third-party license. They are
covered by the repository's license (AGPL-3.0-or-later).

Each scenario directory holds a dirty database the Windows ESE engine (`esent.dll`) left, the transaction logs it wrote
(small log files), and the result of recovering a copy with `esentutl /r`:

- `Db.edb.xz` (and `Db2.edb.xz` for `twodb`): the database as the process left it when it exited without `JetTerm`.
- `Ese*.log.xz`: the logs, `Ese.log` being the last.
- `expected.json`: for each database, `rows` (every user table's rows as sorted JSON; a long binary value is its SHA-256)
  and `nodes` (a SHA-256 over every line of every tree, `NODE_DELETED` included) of what `esentutl /r` made of it.
- `update/expected_cut.json`: the same for `update` with the last written segment of `Ese.log` zeroed, which leaves the
  last transactions without their commit (`esentutl /r` undoes them).

| Scenario   | What it does                                                                                                          |
| ---------- | --------------------------------------------------------------------------------------------------------------------- |
| `insert`   | inserts that split pages                                                                                              |
| `update`   | replaces and counters (`Delta`, `Delta64`) in one transaction that is open at the end                                 |
| `delete`   | deletes in one transaction, then the cleanup merges pages                                                             |
| `values`   | large values (long values): inserted, then replaced                                                                   |
| `rollback` | inserts, replaces and deletes rolled back (`Undo` records)                                                            |
| `nested`   | nested transactions, one rolled back, and one transaction open at the end                                             |
| `open`     | a transaction open at the end whose operations another session's commit makes the log hold                            |
| `move`     | a table emptied in front of another one and the file shrunk, so pages move toward the front                           |
| `drop`     | a table made, filled and dropped, so its pages are made, used and freed                                               |
| `shrink`   | most rows deleted and the file shrunk, so pages are emptied, freed and given back                                     |
| `twodb`    | two databases in one instance, so one series of logs holds both                                                       |
| `vm`       | `Current.mdb` and `Svc.log` of the Windows Server 2025 evaluation VM of `tests/fixtures/ual/` (below)                 |

`record_types.json` lists every record type the engine defines with its class (`apply`, `skip`, `delimit`, `attach`,
`unsupported`) and the scenarios whose logs hold it. `tests/test_ese_replay.py` requires the classes to match
`runners/ese_replay/records.py` and every applied type to have a scenario.

`vm/` is not made by `generate.py`. It is the `Current.mdb` of the VM's `C:\Windows\System32\LogFiles\Sum\` taken from a
volume shadow copy while `UALSVC` was running (header state 2), with `Svc.log` (382 segments); `expected.json` is what
`esentutl /r Svc` made of the copy, put back in the same directory in the VM. Its log holds 5,500 inserts, 3,600 flag
deletes and deletes, 94 merges and the 11 `FlagInsertAndReplaceData` records the other scenarios do not produce. The tables
have no rows yet (no client had accessed the VM), so the check is the digest of the lines of every tree.

## Regenerate

On Windows, make the scenarios and the dirty/recovered pairs, then collect them:

    uv run --no-project --python 3.13 generate.py <root>/out
    # for each scenario: copy <root>/out/<scenario> to <root>/dirty/<scenario>, then in <root>/out/<scenario> run
    #   esentutl /r Ese        (it recovers at the absolute path the logs name, so recover in place)
    PYTHONPATH=. uv run python tests/fixtures/ese/collect.py <root>
    uv run python tests/fixtures/ese/record_types.py

## What the scenarios do not cover

The record types `FlagInsert`, `ConvertFDP`, `Split`, `Merge`, `EmptyTree`, `Scrub`,
`PageMove` and `RootPageMove` are not applied: no scenario produced them, so their replay was not checked against
`esentutl /r` (they stop a replay with a reason). Secondary indexes are not covered either: `JetCreateIndex` failed in the
generator. A page copy compressed with Xpress (rather than LZ4) is decoded by `compression.py` but no scenario holds one.
