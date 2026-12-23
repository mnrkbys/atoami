# ADR-0125: Read Chromium's Shared Proto Database, Decoding Downloads and Feature Engagement

- Status: Accepted
- Date: 2026-11-01
- Scope: `docs/design/10-normalized-schema.md` 10.11「Chromiumの共有protoデータベース」, `docs/design/05`・`08`・`12`・`14`, `docs/mcp/02-query-contract.md`

## Context

`shared_proto_db` is one LevelDB in which several Chromium features (clients) keep their own protobuf. Each key begins with the client's `ProtoDbType` number and `_`. A `metadata` subdirectory keeps each client's migration state in `SharedDBMetadataProto` (`components/leveldb_proto/`).

The Chrome 156 (two profiles) and Edge 156 copies held these clients:

- DownloadDB (21): Chromium's in-progress download records. Edge had 250 puts with real download URLs and target paths, and the Chrome profiles kept old puts of records that had since been deleted.
- DownloadService (9): Chromium's own background downloads, such as optimization models.
- FeatureEngagement events (3) and availability (4): per-feature counts of in-product help events by day. One feature name tells that a dangerous download happened.
- Segmentation signals and model information (37, 38, 39), video decode and WebRTC statistics (22, 43), and the optimization guide hint cache (20).

The sources fix the encodings:

- DownloadDB writes its times as milliseconds since 1601-01-01 UTC (`FromTimeToMilliseconds`), with -1 for none. This format is not in the catalog yet.
- DownloadDB writes its paths as a pickled `base::FilePath`: UTF-16 with a character count on Windows, bytes with a byte count elsewhere.
- DownloadService writes `base::Time` internal values (WebKit microseconds).
- FeatureEngagement counts days since 1970-01-01 UTC.

The user chose to keep every record, and to decode DownloadDB, DownloadService and FeatureEngagement.

## Decision

- **One capability, `chromium_shared_proto_db`, one row per LevelDB record**, with the common LevelDB columns, `client_id`, `client` (Chromium's own name for the number), `entry_key`, and `value` (hexadecimal) for clients that are not decoded.
- **Decoded clients fill shared columns:**
  - DownloadDB and DownloadService share `download_guid`, `url_chain`/`url` and `target_path`, which mean the same thing in both.
  - DownloadDB alone fills the byte counts, `state`, `danger_type`, `interrupt_reason`, MIME types, referrer and tab URLs.
  - FeatureEngagement fills `feature_name`.
  - The rest goes to `fields` under the protobuf field names. DownloadService's `state` stays in `fields`, because its meaning differs from DownloadDB's.
- **Times:**
  - `download_start_time` and `download_end_time` use a new time format, `webkit_ms`. Their -1 means none and becomes null without an `unconvertible_times` entry.
  - `entry_create_time` and `entry_completion_time` are `webkit_us`.
  - FeatureEngagement's days stay integers in `fields`.
  - The capability is pattern B.
- **Paths:** a pickled path is read in each layout whose length matches the pickle's payload size. A candidate that is not valid text, or that contains NUL (`FilePath` never does), is dropped. A single survivor is the path, and so are two survivors that read as the same string (an empty path). Otherwise the value is null and kept as hexadecimal. Size alone is not enough, because the 4-byte alignment lets short paths fit both layouts (Linux `/a`).
- **Tags:** `user_activity`, `web_activity` and `file_access`, as for `chromium_downloads`.

## Alternatives Considered

- **A capability per client.** The records share one LevelDB, its `is_latest` logic and its metadata. A capability per client would split that apart, and the undecoded clients would still need a home.
- **Decode only DownloadDB.** The user also wanted the background downloads and the feature engagement records.
- **Turn FeatureEngagement days into times.** A day count is a date, not an instant. Placing it at 00:00 UTC would put a made-up time on the timeline.
- **Decide the path encoding from the case host's OS.** A `browser_dir` can be collected from any machine, and the value itself mostly tells the layout.
- **Decide by payload size alone.** The 4-byte padding makes short paths ambiguous, and choosing UTF-16 turned `/a` into U+612F and NUL.
- **Store the deleted-download times as `unconvertible_times`.** -1 is the writer's way of saying there is no time, not a value that failed to convert.

## Consequences

- Downloads that `History` no longer lists may reappear from old LevelDB records (`is_latest` = 0).
- The catalog gains the `webkit_ms` time format.
- Other clients stay hexadecimal until a case needs them.

## Revisit When

- A case needs another client (segmentation signals, the hint cache, ...).
- Chromium changes the DownloadDB time or path encoding.

## References

- ADR-0096 (LevelDB), ADR-0100 and ADR-0123 (protobuf decoding in sync data)
- Chromium `components/leveldb_proto/public/shared_proto_database_client_list.h`・`.cc`, `components/leveldb_proto/internal/proto/shared_db_metadata.proto`, `components/download/database/proto/download_entry.proto`, `components/download/database/download_db_conversions.cc`, `components/download/internal/background_service/proto/entry.proto`・`request.proto`, `components/download/internal/background_service/proto_conversions.cc`, `components/feature_engagement/internal/proto/feature_event.proto`・`availability.proto`, `components/feature_engagement/internal/system_time_provider.cc`
