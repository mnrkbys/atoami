# UAL test fixtures

For `tests/test_ual_runner.py` (docs/design/14-quality-and-ops.md 14.17). Nothing here comes from a real host, so
the files carry no personal data and no third-party license. They are covered by the repository's license
(AGPL-3.0-or-later).

## `vm/`: databases of a Windows Server 2025 evaluation VM

`Current.mdb.xz` (2027), `{7114ABB0-16F8-4998-B182-F67B47E968C2}.mdb.xz` (2026) and `SystemIdentity.mdb.xz` are the
`C:\Windows\System32\LogFiles\Sum\` files of a Windows Server 2025 evaluation VM (build 26100), taken after the
accesses below. All three are in the clean-shutdown state.

How they were made (2026-10-18), so the day and year rules of 10.9「日と年」can be checked again:

1. Install the Windows Server 2025 evaluation ISO unattended under QEMU/KVM, with the time zone set to Tokyo (UTC+9)
   and the Windows Time service disabled, so the clock only moves when it is set.
2. Install the File Server role and share a folder over SMB. Create one local user per access, so that each access is
   told apart in `CLIENTS.AuthenticatedUserName` (`ualvm\u0830`, `ualvm\u0930`, `ualvm\u2330`).
3. Set the VM clock and access the share from the host with `smbclient`, one user per access:

   | VM clock (JST)   | UTC              | user    |
   | ---------------- | ---------------- | ------- |
   | 2026-10-20 08:30 | 2026-10-19 23:30 | `u0830` |
   | 2026-10-20 09:30 | 2026-10-20 00:30 | `u0930` |
   | 2026-10-21 00:30 | 2026-10-20 15:30 | `u2330` |
   | 2027-01-01 08:30 | 2026-12-31 23:30 | `u0830` |
   | 2027-01-01 09:30 | 2027-01-01 00:30 | `u0930` |

4. Stop the `UALSVC` service and copy the `.mdb` files out. The service renames `Current.mdb` to `{GUID}.mdb` when
   the year changes, which is the 2027-01-01 09:30 JST access.

The VM's administrator password and the unattended-install answer file are not part of the repository.

## Synthetic databases

`Year.mdb.xz`, `Year.dirty.mdb.xz`, `Drift.mdb.xz`, `SystemIdentity.mdb.xz` and `SystemIdentity.alt.mdb.xz` are made by
`generate.py` with the Windows ESE engine (`esent.dll`); the comments there name the case each row is for.
`Year.dirty.mdb.xz` is the year database with one more table, left unclosed (header state 2); that table is only in
the transaction logs, which are not part of the fixture. Regenerate them on Windows, then compress each with `xz -9e`:

    uv run --no-project --python 3.13 generate.py <output directory>
    # year/Year.mdb -> Year.mdb.xz, dirty/Year.mdb -> Year.dirty.mdb.xz, drift/Drift.mdb -> Drift.mdb.xz,
    # identity/SystemIdentity.mdb -> SystemIdentity.mdb.xz, identity_alt/SystemIdentity.mdb -> SystemIdentity.alt.mdb.xz

`shared/` holds `Year.mdb.xz`, `SystemIdentity.mdb.xz` and `Svc.log.xz`: the two databases attached to one instance,
which added a DNS row, a `ROLE_ACCESS` row and a `ROLE_IDS` row (committed) and a DNS row (never committed), and exited
unclosed. The one series of logs holds the records of both databases (docs/design/14-quality-and-ops.md UAL-008,
ADR-0074). It needs the output of the first command:

    uv run --no-project --python 3.13 generate.py <output directory> shared
    # shared/{Year.mdb,SystemIdentity.mdb,Svc.log} -> shared/*.xz   (copy them before running esentutl /r)

The tests' expected values are written out from the values `generate.py` sets, so a change to the script changes
the tests together.
