# ADR-0145: Store `TransportSecurity` Entries, Naming Their Hashed Hosts from the Same Profile

- Status: Accepted
- Date: 2026-11-05
- Scope: `docs/design/10-normalized-schema.md` 10.11, `docs/design/05`・`08`・`12`・`14`, `docs/mcp/02-query-contract.md`

## Context

ADR-0122 left `TransportSecurity` unread because it keeps only hashed host names. The user has now chosen to read it. Each entry records that a host sent a `Strict-Transport-Security` header, so it is evidence that the browser received an HTTPS response from that host, including hosts that only served a page's subresources and never appear in the history.

What the Chromium source shows (`net/http/transport_security_persister.cc`, `net/http/transport_security_state.cc`):

- **Location:** `<profile>/Network/TransportSecurity` on Windows since Chrome 98 (the network data migration), `<profile>/TransportSecurity` before that and on other platforms.
- **Format version 2** (Chrome 85 and later): `{"version": 2, "sts": [...], "expect_ct": [...]}`. An `sts` item has `host`, `sts_include_subdomains`, `sts_observed`, `expiry` and `mode`. An `expect_ct` item (Chrome 85 to 109) has `host`, `expect_ct_observed`, `expect_ct_expiry`, `expect_ct_enforce`, `expect_ct_report_uri` and a network isolation key (`nik`, renamed `nak` around Chrome 108). Chrome 110 stopped writing `expect_ct`.
- **Format version 1** (Chrome 84 and earlier): an object keyed by the hashed host. Each value has the STS fields, until Chrome 72 the public key pinning fields (`pkp_include_subdomains`, `pkp_observed`, `dynamic_spki_hashes_expiry`, `dynamic_spki_hashes`, `report-uri`), and from 2017 an `expect_ct` object. Chrome 85 to 91 still read it and rewrote it as version 2; Chrome 92 and later ignore it.
- **Times** are floating-point seconds since the Unix epoch.
- **`host`** is the standard base64 (with padding) of SHA-256 over the lowercased host in DNS wire format (length-prefixed labels and a terminating zero byte). The hash cannot be reversed; a candidate host name can only be hashed and compared.
- `sts_observed` is refreshed by every response that carries the header; the file is written at most every ten minutes and at shutdown. A `max-age=0` header deletes the entry. Expired entries stay in the file until they are next looked up.

What our samples show (the Lenovo and Windows 10 images, 13 files, 249 entries, all version 2 with `sts` only): hashing the hosts of the same profile's `History` URLs and `Cookies` host keys named 61 of the 249 entries. Adding every parent domain of those hosts named no more.

## Decision

- **`chromium_transport_security`: one row per entry as written.** A version 2 `sts` item and `expect_ct` item are each a row (`record_kind` `sts` or `expect_ct`). A version 1 key is one row (`record_kind` `legacy`) holding the STS, pinning and Expect-CT values it has. The hash is `host_hash`. The times make it pattern B. A file with another `version` gives no rows and `W_BROWSER_JSON_INVALID`.
- **`host` is filled when a host name of the same profile hashes to `host_hash`** (user decision). The candidates are the hosts of `History`'s `urls.url` and the `host_key` of `Network/Cookies` and `Cookies` (without the leading dot). A match is certain, since the hash is SHA-256. Otherwise `host` is null. The two databases are read through the same working copies as any other SQLite file; if they cannot be read, the rows stay with a null `host`.
- **Versions 1 and the Expect-CT items are read** (user decision), and validated with synthetic files only: no sample holds them.

## Alternatives Considered

- **Store the hash only.** The investigator would hash candidate names themselves. An AI agent working through the MCP tools cannot compute SHA-256 reliably, so in practice the rows would be unusable.
- **Also let the MCP compute the hash of a given host** (a new tool or a filter). It would name hosts that the profile does not mention, but it adds a public interface for one capability. It can be added later without changing the rows.
- **Name hosts from more sources** (the cache, the sync data, other profiles of the host). The cache would name subresource hosts, which are the ones `History` misses, but reading every cache index for each `TransportSecurity` file joins two large capabilities. Two small databases of the same profile keep the read cheap and its source obvious.
- **Split a version 1 entry into one row per mechanism** (STS, pinning, Expect-CT), to line up with the version 2 rows. The file holds them as one entry, and the split would make up row boundaries the file does not have.

## Consequences

- A new capability. `BrowserChildTableRunner`'s `runner_version` rises.
- About a quarter of the hosts in our samples are named. The rest keep only the hash; a host named later by other means can be hashed and looked up through `host_hash`.
- `sts_observed` is the last response with the header before the last write, not every visit.
- A row's `host` depends on two other files of the profile. A `History` or `Cookies` that cannot be read leaves `host` null for that profile without failing the task.

## Revisit When

- Investigations need hosts the profile does not name (consider the MCP hash or the cache as a source).
- Chromium changes the file format, or partitions HSTS.

## References

- ADR-0122 (which left `TransportSecurity` unread), ADR-0093 (in-house browser files)
- Chromium `net/http/transport_security_persister.cc`, `net/http/transport_security_state.cc`, `net/dns/dns_names_util.cc`, `chrome/browser/net/profile_network_context_service.cc`; commits `911e448db902` (version 2), `ab7618bf5182` (version 1 no longer read), `230996f183bc` (pinning no longer persisted), `fcd1ed2e85d6` (Expect-CT removed)
