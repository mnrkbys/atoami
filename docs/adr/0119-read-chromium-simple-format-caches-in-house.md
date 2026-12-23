# ADR-0119: Read Chromium's Simple-Format Caches In-House, as the HTTP Cache, the Code Cache and Cache Storage

- Status: Accepted
- Date: 2026-10-30
- Scope: `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md` 10.11, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`, `config/config.yaml`, `config/mcp.yaml`, `artifact_processor/runners/browser/`

## Context

ADR-0101 read Chromium's HTTP cache in the blockfile format. Chapter 12 left the other disk cache backend, the simple format, unread. On 2026-10-29 the user ranked the simple-format caches after the stored-but-unread SQLite and JSON files (done in ADR-0104) and the decryption of encrypted values.

The simple backend (`net/disk_cache/simple/`) keeps one file per entry instead of shared block files. On Windows, Chromium uses it for:

- the code cache (`Code Cache/js`, `Code Cache/wasm`, `Code Cache/webui_js`)
- Cache Storage, the Cache API of service workers and pages (`Service Worker/CacheStorage/<origin hash>/<cache>/`, and `WebStorage/<bucket id>/CacheStorage/<cache>/` for non-default buckets)
- the service worker script cache (`Service Worker/ScriptCache`)

On Linux and Android, it is also the HTTP cache (`Cache/Cache_Data`).

Every entry has the same file layout. What a consumer writes into the entry's streams differs:

| Directory | Cache type | Key | Stream 0 | Stream 1 | Stream 2 |
| --- | --- | --- | --- | --- | --- |
| HTTP cache (Linux, Android) | `DISK_CACHE` | as the blockfile HTTP cache | pickled `HttpResponseInfo` | body | metadata |
| `Service Worker/ScriptCache` | `APP_CACHE` | resource id, in decimal | pickled `HttpResponseInfo` | script | metadata |
| `Code Cache/*` | `GENERATED_*_CODE_CACHE` | `_key` + resource URL + ` \n` + origin lock [+ ` \n` + isolation key], or the SHA-256 of deduplicated data | response time, data size, then the data inline or a checksum key | data | — |
| Cache Storage | `APP_CACHE` | request URL | `CacheMetadata` protobuf | response body | side data |

The ctf2018 sample (Chrome, 2018) has two Cache Storage caches with 8 entries and a ScriptCache with 2 entries. All are entry version 5 and index version 8, which current Chromium still reads (`kSimpleEntryVersionOnDisk` 5; index versions 8 and 9).

## Decision

**Read the simple format in-house** with one reader shared by the three capabilities below. An entry is a `<16 hex>_0` file (with `_1` for stream 2 and `_s` for sparse data). The index (`index-dir/the-real-index`) supplies only the entry's last-use time. Index version 8 writes it for every cache type. Version 9 writes a prefetch hint in its place for `APP_CACHE` (Cache Storage and ScriptCache), so those entries have no last-use time. Entries the index does not list are read; the index is not a list of what exists, because Chromium rebuilds it from the files.

**Three capabilities** (the user's choice):

- `chromium_cache` also reads simple-format HTTP caches and `Service Worker/ScriptCache`. Both carry the same `HttpResponseInfo`, so the columns are the same. A ScriptCache row is a new `record_kind`, `service_worker_script`, and carries the resource id that joins it to `chromium_service_workers`. The blockfile-only columns stay null for simple entries.
- `chromium_code_cache` is new: one row per `Code Cache` entry, with the resource URL and origin lock from the key, the response time and data size from the header, and the data's location.
- `chromium_cache_storage` is new: one row per Cache Storage entry, with the cache's name, storage key and bucket from `index.txt`, and the request and response from `CacheMetadata`.

**Do not store the bodies** (the user's choice, as in ADR-0101). Each stream gets its file, offset, size and SHA-256.

**Leave out the shader caches** (`GPUCache`, `Dawn*`, `ShaderCache`), as ADR-0101 did. They hold compiled shaders and say nothing about what a user did.

## Alternatives Considered

### A capability per consumer, including ScriptCache

ScriptCache would get its own capability with the same columns as `chromium_cache`. The rows are HTTP responses that the service worker fetched, decoded by the same code. A separate capability would duplicate the schema, and the `record_kind` already tells them apart. The user chose three capabilities.

### Enumerate entries from the index

The index is a cache of the directory's contents that Chromium writes on a timer and rebuilds when it is stale or missing. Entries written after the last flush exist only as files. Reading the files finds them; the index adds only times.

### Store the bodies

ADR-0101 declined this for the size of the rows and the duplication of the evidence; `read_evidence_file` reaches the bytes through the stream's location. The same holds here.

## Consequences

- `chromium_cache` gains the simple-format HTTP cache on Linux and Android, and service worker scripts on every platform. Its `rules_version` goes up.
- A service worker script's URL comes from `chromium_service_workers` (the `resource` record with the same resource id). The cache entry itself has only the number.
- A code cache entry whose data is deduplicated points to another entry by its checksum. Both are rows; the pointing entry carries the checksum, so the data entry can be found by key.
- Cache Storage and ScriptCache rows from a version 9 index have no last-use time; their other times are the response time and, for Cache Storage, the entry time from `CacheMetadata`. The 2018 sample's version 8 indexes do carry it.

## Revisit When

- Chromium changes the simple entry or index version.
- Chromium moves the code cache to the persistent cache (`IsPersistentCacheForCodeCacheEnabled`), which does not use the simple backend.
- An investigation needs a shader cache.

## References

- ADR-0101: Read Chromium's Blockfile HTTP Cache In-House, from the Index, Without the Bodies
- ADR-0098: Read Extension Storage, Service Workers and Notifications from Chromium's LevelDB
- Chromium `c395e00902199ca565d42f97edfb8fd7dfc41dd6`: `net/disk_cache/simple/simple_entry_format.h`, `simple_backend_version.h`, `simple_index.cc`, `simple_index_file.cc`, `simple_synchronous_entry.cc`, `simple_util.cc`, `simple_version_upgrade.h`; `content/browser/code_cache/generated_code_cache.cc`; `content/browser/cache_storage/cache_storage.proto`, `cache_storage_cache.cc`, `cache_storage_manager.cc`; `components/services/storage/service_worker/service_worker_disk_cache.cc`
