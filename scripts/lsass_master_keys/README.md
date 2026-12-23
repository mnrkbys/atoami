# lsass_master_keys

Takes the DPAPI master keys of a Windows memory image out of LSASS, by hand, once per case (ADR-0129).
It is **not** part of `run`, `reanalyze`, the CLI or MCP, nothing here is imported by `atoami`,
and nothing is written to a case.

**Status: experimental.** The plugin calls `pypykatz.pypykatz.pypykatz.go_volatility3`, which is neither a documented nor a
versioned pypykatz interface. After every `setup-tools pin --tool volatility3` update (which can change pypykatz or Volatility 3),
re-run the procedure on a memory image whose answer is already known before relying on it.

The output is a secret: it opens everything that user's DPAPI protects. Keep it outside the case, handle it like a password,
and delete it after the run.

## Files

- `lsass_master_keys.py`: Volatility 3 plugin `lsass_master_keys.LsassMasterKeys`. It runs pypykatz with `packages=["dpapi"]`
  only, so no NT hash or plaintext password is ever extracted.
- `to_secrets.py`: standard-library converter. Keeps only rows whose `credtype` is `dpapi` and prints GUID-to-key pairs in the
  shape of `dpapi_master_keys` (ADR-0128).

## Procedure

pypykatz is installed in Volatility 3's own venv (`setup-tools install` or `update`). Work in a directory outside any case.

```sh
umask 077
tools/volatility3/venv/bin/vol -q -p scripts/lsass_master_keys -f <memory_dir>/<image> -r json \
    lsass_master_keys.LsassMasterKeys > master_keys.vol.json
python3 -I scripts/lsass_master_keys/to_secrets.py master_keys.vol.json > master_keys.json
```

`master_keys.json` is an object, GUID (lowercase, no braces) to key (128 hexadecimal digits, or the 40-digit SHA-1 when only that
was found). An empty object means LSASS held no master key.

## Whose key is it (manual)

The output names no account: with `packages=["dpapi"]` pypykatz never fills its per-logon-session grouping, so the rows have no
domain, user name or LUID. Blank ownership is never SYSTEM.

A master key file is named by its GUID. For each GUID, search the paired `windows_dpapi_dir` for a file of that name:

- a user: `Users/<name>/AppData/Roaming/Microsoft/Protect/<SID>/<GUID>`
- SYSTEM: `Windows/System32/Microsoft/Protect/S-1-5-18/<GUID>` (and its `User` subfolder)

Place the key only when the GUID is found in **exactly one** place:

- under a user: `windows_users.<name>.dpapi_master_keys.<GUID>`
- under SYSTEM: `windows_system.dpapi_master_keys.<GUID>`

A GUID found nowhere, or in more than one place, is placed nowhere.

## Cautions

- The memory image and the disk image of a case being the same host (`host_id`) does not mean they were acquired at the same
  moment. A key may belong to a session that ended or began between the two acquisitions, and nothing can detect that.
- Whether a host with Credential Guard yields a given user's key is unverified (`docs/design/12-open-issues.md`).
