# ADR-0101: Read Chromium's Blockfile HTTP Cache In-House, from the Index, Without the Bodies

- Status: Accepted
- Date: 2026-10-28
- Scope: `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md` 10.11, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`, `config/mcp.yaml`, `artifact_processor/runners/browser/`

## Context

The user chose Chromium's cache next among the browser formats in chapter 12. On Windows the HTTP cache (`Cache/Cache_Data`, `Cache` in older Chromium) is in the blockfile format: an `index` with a hash table of entry addresses, block files `data_0` (rankings), `data_1` (256-byte blocks: entries and small streams), `data_2` and `data_3` (1 KiB and 4 KiB blocks), and external files `f_*` for large streams (`net/disk_cache/blockfile/`, commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`). Each entry's key is the request URL with Chromium's prefixes for credentials, uploads and cache partitioning; stream 0 is a pickled `HttpResponseInfo` (request and response times, headers, certificate chain, the server's address and connection details), stream 1 the body and stream 2 side data. `GPUCache` and the `Dawn*` caches use the same format for shaders; `Code Cache`, `Service Worker/CacheStorage` and Linux's HTTP cache use the simple format.

The 2018 Chrome of the magnet ctf corpus holds 4,220 entries (index version 2.1) and the user's current Chrome 156 (two profiles) and Edge 156 hold 7,249 (version 3.0); a prototype written from the sources reached every entry `num_entries` counts by following the index and the `next` chains, and read the response info of every HTTP entry that had a stream 0 (all but 3 of the current ones) up to the server address. Two things differ from the source's reader: the 2018 entries write the vary data as a bare 16-byte MD5, which the current reader no longer accepts inside response info, and 8 entries are `quicserverinfo:` records with a different stream 0.

## Decision

- **Read the blockfile format in-house**, the HTTP cache only, as one capability `chromium_cache`, one row per entry reachable from the index's hash table and its `next` chains. Allocated or free blocks no chain reaches are not searched (as ADR-0096 does not carve).
- **Decode the key and stream 0**: the URL and the partitioning key from the key; the times, status, headers (with content type, encoding and length as columns), server address and port, ALPN, connection kind, certificate status and the SHA-256 of each certificate from the response info. The vary data is read in its current form and, when what follows does not read, in the 2018 form.
- **Do not store the bodies** (the user's choice): every stream of an entry (0 to 3) gets its file, offset, size and SHA-256 in a `streams` column, so `read_evidence_file` reaches the bytes and a hash list can match them; the body's size and hash are also columns of their own for filtering.
- **All six stored times are pattern-B children**: entry creation, last use and the rankings node's second slot, and the request, response and original response times. The second slot keeps its source name, `no_longer_used_last_modified`: it once held the last modification, but current Chromium writes the last-use time into it as well (`EntryImpl::SetTimes`), so it is not evidence that a resource changed.
- **Register the cache for `query_by_intent` under `web_activity`**; the times are those of fetching resources, subresources included.

## Alternatives Considered

- **Store the bodies.** The result store would grow by the cache's size (hundreds of megabytes per profile) for bytes the evidence already holds.
- **Also the shader caches.** Their keys and values are GPU program hashes and binaries, of little use to an investigation; the user excluded them.
- **Scan the block files' allocation bitmaps for entries the index does not reach.** It finds entries in the middle of being deleted, but it is carving by another name and the rest of the project does not carve.
- **Follow Chromium's reader exactly for the vary data.** It rejects 2018 entries' response info outright; reading the old form keeps their times and headers.
- **Hindsight or ccl_chromium_reader.** ADR-0093 found unreported defects in ccl_chromium_reader (it reads an uninitialised address as the external file `f_000000`), and neither maps onto the project's columns.

## Consequences

- An investigation sees which URLs the browser fetched and when, from which server address, with the status and type of each response, and can hash-match the cached bodies.
- The simple-format caches and the shader caches remain in chapter 12.
- Entries removed from the index are invisible, even when their blocks remain.

## Revisit When

- Chromium changes the blockfile layout or the response-info pickle (a new version, new flags).
- An investigation needs the simple-format caches (code cache, Cache Storage) or Linux's HTTP cache.

## References

- ADR-0093 (Parse Browser SQLite and JSON Files In-House, Not with Hindsight)
- ADR-0096 (Read LevelDB In-House and Keep Every Record of Local and Session Storage)
- Chromium `net/disk_cache/blockfile/` (`disk_format.h`, `disk_format_base.h`, `addr.h`), `net/http/http_response_info.cc`, `net/http/http_cache.cc`, `net/http/http_vary_data.cc`, `net/cert/x509_certificate.cc`, `net/cert/signed_certificate_timestamp.cc`, `net/base/proxy_chain.cc`, `base/pickle.cc` (commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`)
