# ADR-0149: Look for Chrome's KSP Key in All Three CNG Key Stores, and Name Its Absence

- Status: Accepted
- Date: 2026-11-05
- Scope: `docs/design/10-normalized-schema.md` 10.11, `docs/design/12`・`14`

## Context

ADR-0120 decrypts Chrome's App-Bound `v20` values. For flag 3 it said to "scan the Local Service CNG key files" for the KSP key, while the same ADR and chapters 3 and 15 copy all three CNG key stores into `windows_dpapi_dir` (`Windows/ServiceProfiles/LocalService/AppData/Roaming/Microsoft/Crypto/Keys`, `ProgramData/Microsoft/Crypto/Keys`, `ProgramData/Microsoft/Crypto/SystemKeys`), because the place differs across Windows and Chrome versions. The reader followed the narrower sentence.

The real-data check of ADR-0147 (BRW-072, the user's Windows 11 host, Chrome 156) found Chrome's key, `Google Chromekey1` created by Chrome's `elevation_service.exe`, in `ProgramData/Microsoft/Crypto/SystemKeys`. Local Service's store held only two unrelated keys. Every other layer opened (the SYSTEM and user master keys, both DPAPI layers of the App-Bound envelope, a supported flag 3), and with the `SystemKeys` key the flag 3 unwrap authenticated and the encrypted bookmarks decrypted. Our reader found no key and reported `no_local_state_key`, a misleading default: the `Local State` envelope had opened, only the KSP key was missing. Edge was unaffected because its envelope holds the key itself (ADR-0121).

## Decision

- **Scan all three stores**, in a fixed order: Local Service's `Crypto/Keys`, then `ProgramData/Microsoft/Crypto/Keys`, then `ProgramData/Microsoft/Crypto/SystemKeys`, each in file-name order. A file whose DPAPI blob opens with a SYSTEM master key and the KSP entropy into a `KDBM` key blob is a candidate, as ADR-0120 already says; GCM authentication of the flag 3 content picks the key. Key names are not used to choose.
- **A new `KEY_UNAVAILABLE` reason, `no_ksp_key`:** the App-Bound envelope opened into flag 3 content, but no candidate key authenticated it. `no_local_state_key` keeps its meaning (the envelope in `Local State` could not be opened).

## Alternatives Considered

- **Choose the key by its name** (`Google Chromekey1`). Names are the vendor's and differ between Chrome channels and Chromium builds; authentication already identifies the key without trusting a name.
- **Scan only `SystemKeys`.** That is where this Chrome put it, but older Chrome versions and other Windows versions used Local Service's store, which is why all three are copied.

## Consequences

- Chrome's flag 3 values decrypt on hosts whose key is in a `ProgramData` store. `BrowserRunner`'s and `BrowserChildTableRunner`'s outputs change for those hosts, so their `runner_version` rises.
- Each candidate costs one DPAPI decryption; the stores hold a handful of keys.
- A host whose image has no Chrome key in any store (the Windows 10 VM of chapter 12) now reports `no_ksp_key` instead of `no_local_state_key`.

## Revisit When

- Chrome moves its KSP key elsewhere or changes the key blob.

## References

- ADR-0120 (browser decryption; its flag 3 sentence is narrowed by this ADR), ADR-0121 (Edge's flag-less key), ADR-0147 (the check that found it)
- Chromium `chrome/elevation_service/` (the App-Bound flags), the `Google Chromekey1` CNG key file on the user's Windows 11 host (not kept)
