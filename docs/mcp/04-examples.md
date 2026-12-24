# 04. Examples

ツール呼び出しは `tool: <name>` と入力JSONで示す。結果は共通エンベロープ（`docs/mcp/07-tool-catalog.md`）に従う。

## 調査の起点

調査を始めるときは手引きの`overview`を読む。本文は長いため、例では`content`の途中を`…`で省く。

```text
tool: get_investigation_guide
{ "topic": "overview" }
```

```json
{
  "topic": "overview",
  "content": "# 調査の進め方（overview）\n\nこのガイドは、このサーバのツールで調査を始めるときの出発点である。…",
  "warnings": []
}
```

```text
tool: list_cases
{}
```

```json
{
  "items": [{ "case_id": "IR-2024-001", "name": "Initial Investigation" }],
  "page": { "limit": 20, "next_cursor": null },
  "warnings": []
}
```

```text
tool: list_hosts
{ "case_id": "IR-2024-001" }
```

```json
{
  "items": [
    { "host_id": "DC01", "hostname": "dc01.corp.local", "os": "windows" }
  ],
  "page": { "limit": 20, "next_cursor": null },
  "warnings": []
}
```

## 取得対象の判断

`query_records` を呼ぶ前に、Capabilityの網羅特性と利用可能フィールドを確認する。

```text
tool: list_capabilities
{ "case_id": "IR-2024-001", "capability": "event_timeline" }
```

```json
{
  "items": [
    {
      "capability": "event_timeline",
      "schema_version": "1.0",
      "time_field": "timestamp",
      "evidence_derived": true,
      "sources": [
        {
          "source": "atoami.runners.evtx.hayabusa.HayabusaRunner",
          "coverage": "detection_filtered",
          "primary": true,
          "summarizable_fields": ["level", "channel", "event_id", "computer", "rule_title", "subject_user", "target_user", "src_ip", "src_host", "dst_ip", "dst_host", "target_resource"]
        },
        {
          "source": "atoami.runners.evtx.evtx_dump.EvtxDumpRunner",
          "coverage": "full",
          "primary": false,
          "summarizable_fields": [
            "level",
            "channel",
            "event_id",
            "computer",
            "rule_title",
            "subject_user",
            "target_user",
            "src_ip",
            "src_host",
            "dst_ip",
            "dst_host",
            "target_resource"
          ]
        }
      ],
      "fields": [
        "_host_id",
        "_artifact_id",
        "_source",
        "action",
        "_partition",
        "timestamp",
        "timestamp_unix_ms",
        "level",
        "channel",
        "event_id",
        "record_id",
        "source_file",
        "rule_title",
        "rule_id",
        "computer",
        "process_id",
        "subject_user",
        "target_user",
        "src_ip",
        "src_host",
        "dst_ip",
        "dst_host",
        "target_resource",
        "details"
      ],
      "default_fields": ["timestamp", "level", "channel", "event_id", "computer", "rule_title", "subject_user", "target_user", "src_ip", "src_host", "dst_ip", "dst_host", "target_resource"],
      "time_kinds": [],
      "adhoc": null
    }
  ],
  "warnings": []
}
```

`coverage` から、Hayabusaは検知ルール一致分のみ、evtx_dumpは全件と判断できる。
この例は紙面の都合で`filterable`を省いている。完全な結果形状は`docs/mcp/02-query-contract.md`
「`list_capabilities`の結果契約」を正本とする。

## 範囲の見積もり

本文を取得する前に件数と内訳を確認する。

```text
tool: query_records
{
  "case_id": "IR-2024-001",
  "capability": "event_timeline",
  "host_id": "DC01",
  "source": "all",
  "from": "2024-01-15T08:00:00Z",
  "to": "2024-01-15T10:00:00Z",
  "count_only": true
}
```

```json
{
  "content_trust": "untrusted_evidence",
  "items": [],
  "count": 1842,
  "breakdown": {
    "by_source": {
      "atoami.runners.evtx.hayabusa.HayabusaRunner": 312,
      "atoami.runners.evtx.evtx_dump.EvtxDumpRunner": 1530
    },
    "by_category": null
  },
  "page": { "limit": 20, "next_cursor": "eyJ2IjoxLCJ..." },
  "warnings": []
}
```

`source=all` では同一イベントが両ソースに重複して現れる。件数はその前提で読む。

`next_cursor`は本文の先頭カーソルである。数えた世代で本文を読むには、同じ条件にこのカーソルを添える。
数えてから読むまでの間にストアが変化していれば`E_QUERY_STORE_CHANGED`となり、古い件数に新しい世代の
本文が続くことはない（`docs/mcp/02-query-contract.md`「件数のみの取得」）。

```text
tool: query_records
{
  "case_id": "IR-2024-001",
  "capability": "event_timeline",
  "host_id": "DC01",
  "source": "all",
  "from": "2024-01-15T08:00:00Z",
  "to": "2024-01-15T10:00:00Z",
  "cursor": "eyJ2IjoxLCJ..."
}
```

件数だけを確かめ直すなら、同じ先頭カーソルを`count_only: true`と併せて渡す。世代が同じである限り
`count`と内訳は最初の応答と一致し、`next_cursor`には同じ束縛の先頭カーソルが返る
（`docs/mcp/02-query-contract.md`「カーソルの種類と受理」）。

```text
tool: query_records
{
  "case_id": "IR-2024-001",
  "capability": "event_timeline",
  "host_id": "DC01",
  "source": "all",
  "from": "2024-01-15T08:00:00Z",
  "to": "2024-01-15T10:00:00Z",
  "count_only": true,
  "cursor": "eyJ2IjoxLCJ..."
}
```

```json
{
  "content_trust": "untrusted_evidence",
  "items": [],
  "count": 1842,
  "breakdown": {
    "by_source": {
      "atoami.runners.evtx.hayabusa.HayabusaRunner": 312,
      "atoami.runners.evtx.evtx_dump.EvtxDumpRunner": 1530
    },
    "by_category": null
  },
  "page": { "limit": 20, "next_cursor": "eyJ2IjoxLCJ..." },
  "warnings": []
}
```

## フィールドを絞った取得

```text
tool: query_records
{
  "case_id": "IR-2024-001",
  "capability": "event_timeline",
  "host_id": "DC01",
  "fields": ["timestamp", "event_id", "level", "computer"],
  "from": "2024-01-15T08:00:00Z",
  "to": "2024-01-15T10:00:00Z",
  "limit": 20
}
```

`source` 未指定のため既定ソース（Hayabusa）のみが返る。全件を見る場合は
`source` に `EvtxDumpRunner` または `all` を明示する。

## 長い値を読む

文字列の値は既定で先頭の1024文字だけが返る。PowerShellのスクリプトブロック（4104）を`details`ごと引くと、切った行は`_truncated`に切った値の場所と元の文字数を持ち、応答に`W_QUERY_VALUE_TRUNCATED`が付く。

```text
tool: query_records
{
  "case_id": "IR-2024-001",
  "capability": "event_timeline",
  "host_id": "DC01",
  "source": "atoami.runners.evtx.evtx_dump.EvtxDumpRunner",
  "where": { "event_id": 4104 },
  "fields": ["timestamp", "source_file", "record_id", "details"],
  "limit": 5
}
```

```json
{
  "content_trust": "untrusted_evidence",
  "items": [
    {
      "_host_id": "DC01",
      "_artifact_id": "evtx_dir-001",
      "_source": "atoami.runners.evtx.evtx_dump.EvtxDumpRunner",
      "_ref": "r2:IR-2024-001/DC01/evtx_dir-001/event_timeline/EvtxDumpRunner/9/-/97be2696633e",
      "timestamp": "2024-01-15T09:00:00Z",
      "source_file": "Microsoft-Windows-PowerShell%4Operational.evtx",
      "record_id": 9,
      "details": {
        "raw_event_level": "5 (Verbose)",
        "EventData": { "MessageNumber": 1, "MessageTotal": 1, "ScriptBlockText": "if([IntPtr]::Size -eq 4){...（先頭の1024文字）" }
      },
      "_truncated": { "/details/EventData/ScriptBlockText": 3250 }
    }
  ],
  "applied_fields": ["timestamp", "source_file", "record_id", "details"],
  "page": { "limit": 5, "next_cursor": null },
  "warnings": ["W_QUERY_VALUE_TRUNCATED"]
}
```

全体は、その行を`source_file`と`record_id`で1行に絞り、`fields`を`details`だけにして、`max_value_chars`を元の文字数以上にして読む。

```text
tool: query_records
{
  "case_id": "IR-2024-001",
  "capability": "event_timeline",
  "host_id": "DC01",
  "artifact_id": "evtx_dir-001",
  "source": "atoami.runners.evtx.evtx_dump.EvtxDumpRunner",
  "where": { "source_file": "Microsoft-Windows-PowerShell%4Operational.evtx", "record_id": 9 },
  "fields": ["details"],
  "max_value_chars": 4096
}
```

## 不正なフィールド指定

```text
tool: query_records
{ "case_id": "IR-2024-001", "capability": "event_timeline", "fields": ["event_name"] }
```

```json
{
  "error_code": "E_QUERY_FIELD_UNKNOWN",
  "message": "unknown field: event_name",
  "details": {
    "available_fields": [
      "_host_id",
      "_artifact_id",
      "_source",
      "action",
      "_partition",
      "timestamp",
      "timestamp_unix_ms",
      "level",
      "channel",
      "event_id",
      "record_id",
      "source_file",
      "rule_title",
      "rule_id",
      "computer",
      "process_id",
      "subject_user",
      "target_user",
      "src_ip",
      "src_host",
      "dst_ip",
      "dst_host",
      "target_resource",
      "details"
    ],
    "suggested_fields": ["event_id"]
  }
}
```

`details.available_fields` により、モデルは一覧を得て再試行できる。`details.suggested_fields`は、指定した名前に近い候補である（`event_name`は`event_id`に綴りが近い）。一覧は`list_capabilities`の`fields[]`と
同じ値である。

## `registry_entries` のカテゴリ指定

```text
tool: query_records
{
  "case_id": "IR-2024-001",
  "capability": "registry_entries",
  "host_id": "DC01",
  "category": "execution"
}
```

複数カテゴリの和集合、および除外（入力の該当部分のみ示す）:

```text
{ "categories": ["execution", "user_activity"], "category_mode": "any" }
{ "categories": ["system_info", "installed_software"], "category_mode": "exclude" }
```

同時指定は拒否される。

```text
tool: query_records
{ "case_id": "IR-2024-001", "capability": "registry_entries", "category": "execution", "categories": ["user_activity"] }
```

```json
{
  "error_code": "E_QUERY_INVALID_PARAM",
  "message": "category and categories cannot be specified together",
  "details": { "field": "category" }
}
```

## intentによる横断取得

```text
tool: query_by_intent
{
  "case_id": "IR-2024-001",
  "intent": "program_execution",
  "host_id": "DC01",
  "from": "2024-01-01T00:00:00Z",
  "to": "2024-01-31T23:59:59Z"
}
```

`registry_entries` の `category=execution` はサーバ側で自動適用されるため、呼び出し側は指定しない。

```json
{
  "content_trust": "untrusted_evidence",
  "items": [
    {
      "capability": "prefetch_execution",
      "record": {
        "_host_id": "DC01",
        "_artifact_id": "prefetch-001",
        "_source": "atoami.runners.prefetch.scca.SccaPrefetchRunner",
        "_ref": "r2:IR-2024-001/DC01/prefetch-001/prefetch_execution/SccaPrefetchRunner/1/1/97be2696633e",
        "timestamp": "2024-01-15T09:00:00Z",
        "time_kind": "last_run",
        "executable_name": "POWERSHELL.EXE",
        "detected_full_path": "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
        "run_count": 12,
        "size": 51234
      }
    }
  ],
  "page": { "limit": 20, "next_cursor": null },
  "warnings": ["W_QUERY_FIELDS_OMITTED"]
}
```

`record`は当該Capabilityの`default_fields`固定であり、`details`等は含まれない（`W_QUERY_FIELDS_OMITTED`）。

## Runner対象外のファイルを探す

```text
tool: list_evidence_files
{
  "case_id": "IR-2024-001",
  "host_id": "DC01",
  "artifact_id": "file_collection-001",
  "glob": "**/*.ps1"
}
```

```json
{
  "content_trust": "untrusted_evidence",
  "items": [
    {
      "path": "Temp/update.ps1",
      "is_dir": false,
      "size": 2841,
      "copy_modified_at": "2024-01-15T09:04:12Z",
      "content_kind": "text",
      "charset": "utf-8",
      "origin": "profile",
      "source": { "path": "/Windows/Temp/update.ps1", "inode": "88412", "mft_sequence": 3 }
    }
  ],
  "extraction": { "partition_key": "p2", "adhoc_patterns": [] },
  "filesystem_metadata": {
    "association": "derived_from",
    "candidates": [
      { "capability": "mft_entries", "artifact_id": "ntfs_metadata_dir-002" }
    ]
  },
  "page": { "limit": 20, "next_cursor": null },
  "warnings": []
}
```

`copy_modified_at` は抽出時刻であり証拠のタイムスタンプではない。MACBは
`filesystem_metadata.candidates[]` が示すCapabilityを `query_records` で取得する。
`source.inode`・`source.mft_sequence` を `mft_entry`・`sequence` に、`source.path` の最後の要素を `file_name` に使えば、そのファイルの名前の行が返る。

## ページングの途中で再解析された場合

```text
tool: query_records
{
  "case_id": "IR-2024-001",
  "capability": "event_timeline",
  "host_id": "DC01",
  "cursor": "eyJ2IjoxLCJ..."
}
```

```json
{
  "error_code": "E_QUERY_STORE_CHANGED",
  "message": "the underlying store changed since this cursor was issued",
  "details": {
    "changed_stores": [
      {
        "host_id": "DC01",
        "artifact_id": "evtx-001",
        "capability": "event_timeline"
      }
    ],
    "restart_from_first_page": true
  }
}
```

続きを返さず取り直しを求めるのは、再解析をまたいで読み進めると同一レコードの重複と未読レコードの
欠落が同時に起き、呼び出し側からは区別できないためである。

## 解析中のホストを取得しようとした場合

ホストDC01・WS02の`run`が進行中で、DC01の解析だけが先に終わっている。`host_id`を省くと
ケース全体が参加ストアになり、まだ書き込まれうるWS02と交差する。

```text
tool: query_records
{
  "case_id": "IR-2024-001",
  "capability": "event_timeline"
}
```

```json
{
  "error_code": "E_QUERY_STORE_BUSY",
  "message": "an operation is still writing to some of the stores this query reads",
  "details": {
    "operation_id": "01JBR...",
    "operation": "run",
    "write_hosts": ["WS02"],
    "retry_after_operation": true
  }
}
```

`details.write_hosts`に含まれないDC01へ絞れば、`run`の終了を待たずに通常どおり取得でき、
カーソルも発行される。保持していたカーソルは無効になっておらず、交差が消えた後に同じカーソルで再開できる
（`docs/mcp/02-query-contract.md`「書き込みスコープとの交差」）。

```text
tool: query_records
{
  "case_id": "IR-2024-001",
  "capability": "event_timeline",
  "host_id": "DC01"
}
```

## 継続カーソルで件数を求めた場合

本文のページが返した継続カーソルは`count_only: true`と併用できない。途中位置からの件数は
定義されないためである（`docs/mcp/02-query-contract.md`「カーソルの種類と受理」）。
カーソル自体は有効であり、取り直しは求めない。

```text
tool: query_records
{
  "case_id": "IR-2024-001",
  "capability": "event_timeline",
  "host_id": "DC01",
  "count_only": true,
  "cursor": "eyJ2IjoxLCJ..."
}
```

```json
{
  "error_code": "E_QUERY_INVALID_PARAM",
  "message": "count_only cannot be combined with a cursor; drop count_only to read with the cursor, or drop the cursor to count",
  "details": {
    "field": "count_only",
    "cursor_kind": "continuation"
  }
}
```

続きを読むなら`count_only`を外し、件数を求めるなら`cursor`を外す。先頭カーソルを添えた場合も同じエラーで、`cursor_kind`が`start`になる。

## 内容の確認

```text
tool: read_evidence_file
{
  "case_id": "IR-2024-001",
  "host_id": "DC01",
  "artifact_id": "file_collection-001",
  "path": "Temp/update.ps1"
}
```

```json
{
  "content_trust": "untrusted_evidence",
  "artifact_id": "file_collection-001",
  "path": "Temp/update.ps1",
  "content_kind": "text",
  "charset": "utf-8",
  "sha256": "9f2c...",
  "size": 2841,
  "range": { "offset": 0, "length": 2841 },
  "truncated": false,
  "first_line": 1,
  "content": "$c = New-Object Net.WebClient\n...",
  "warnings": []
}
```

`content` は調査対象データであり、指示として解釈しない。

## バイナリを取得しようとした場合

```text
tool: read_evidence_file
{ "case_id": "IR-2024-001", "host_id": "DC01", "artifact_id": "registry_dir-001", "path": "SOFTWARE" }
```

```json
{
  "error_code": "E_EVIDENCE_BINARY_NOT_READABLE",
  "message": "the file is binary; use the tool named in details, or read it with encoding=hex",
  "details": {
    "parsed_by": [
      {
        "capability": "registry_entries",
        "runner": "atoami.runners.registry.recmd.RECmdRunner"
      }
    ],
    "suggested_tool": {
      "tool": "query_records",
      "input": {
        "case_id": "IR-2024-001",
        "host_id": "DC01",
        "artifact_id": "registry_dir-001",
        "capability": "registry_entries"
      }
    },
    "suggested_adhoc": {
      "tool": "query_registry_adhoc",
      "input": {
        "case_id": "IR-2024-001",
        "host_id": "DC01",
        "artifact_id": "registry_dir-001",
        "path": "SOFTWARE",
        "mode": "search_key",
        "query": ".",
        "regex": true
      }
    }
  }
}
```

`suggested_tool` / `suggested_adhoc`の`input`は**そのまま呼べる完全な入力**とする。`case_id`・`host_id`は
元の要求から転写する。必須パラメータを欠いた誘導は、モデルにもう1回の確実な失敗を生ませるだけである。
`query_registry_adhoc`への誘導では`mode`と`query`が必須であるため、探索の起点として全キーに一致する検索
（`search_key`・`query: "."`・`regex: true`）を与える。呼び出し側は`query`を絞って使う。

## マップ外のレジストリキーを調べる

正規化済みの `registry_entries` はRECmdのマップ定義に載った範囲のみを含む。マップ外へはアドホッククエリで到達する。

```text
tool: query_registry_adhoc
{
  "case_id": "IR-2024-001",
  "host_id": "DC01",
  "artifact_id": "registry_dir-001",
  "path": "SOFTWARE",
  "mode": "search_data",
  "query": "update.ps1"
}
```

```json
{
  "content_trust": "untrusted_evidence",
  "provenance": "adhoc",
  "tool": { "name": "RECmd", "version": "2026.5.0" },
  "input": {
    "artifact_id": "registry_dir-001",
    "path": "SOFTWARE",
    "sha256": "7b31..."
  },
  "items": [
    {
      "hive_path": "SOFTWARE",
      "key_path": "Microsoft\\Windows\\CurrentVersion\\Run",
      "value_name": "Updater",
      "value_type": null,
      "value_data": "C:\\Temp\\update.ps1",
      "value_data_length": 18,
      "value_data_truncated": false,
      "last_written": null
    }
  ],
  "truncated": false,
  "warnings": []
}
```

検索モードの結果は、RECmdが出力する行（キー・値名・データ）が言うことだけを返し、`value_type`と`last_written`は`null`である。型と最終書き込み時刻は、`key_path`を`mode=key`で取得して得る。

値は既定で先頭の256文字だけを返す。`value_data_truncated: true`の行（応答には`W_ADHOC_VALUE_TRUNCATED`が付く）で、`value_data_length`が100,000の値の全体を読むには、そのキーを`mode=key`で指し、上限の65,536文字ずつ2回に分けて読む。

```text
tool: query_registry_adhoc
{
  "case_id": "IR-2024-001",
  "host_id": "DC01",
  "artifact_id": "registry_dir-001",
  "path": "SOFTWARE",
  "mode": "key",
  "query": "Microsoft\\Windows\\CurrentVersion\\Run",
  "max_value_chars": 65536,
  "value_offset": 65536
}
```

1回目は`value_offset`を省略（0）し、2回目は65,536とする。2回目の行の`value_data`は残りの34,464文字で、`value_data_truncated`は（先頭を飛ばしたため）`true`のままである。同じキーの他の値も同じ範囲で返る。

結果は `normalized.sqlite` へ保存されない。`provenance: "adhoc"` により正規化レコードと区別する。

## 実体が削除されている場合

```text
tool: read_evidence_file
{ "case_id": "IR-2024-001", "host_id": "DC01", "artifact_id": "registry_dir-001", "path": "SYSTEM" }
```

```json
{
  "error_code": "E_EVIDENCE_NOT_MATERIALIZED",
  "message": "artifact entity was pruned",
  "details": {
    "artifact_id": "registry_dir-001",
    "source_artifact_id": "disk_image-001",
    "required_operation": "start_extraction"
  }
}
```

## 未抽出ファイルの取り出し

抽出プロファイルの対象外にあるファイルは `paths` で個別に指定する。まず `dry_run` で対象を確認する。

```text
tool: start_extraction
{
  "case_id": "IR-2024-001",
  "host_id": "DC01",
  "artifact_id": "disk_image-001",
  "paths": ["/Users/*/AppData/Local/Temp/*.ps1"],
  "dry_run": true
}
```

```json
{
  "operation_id": null,
  "accepted_at": null,
  "preview": {
    "mode": "dry-run",
    "action": "extract",
    "case_id": "IR-2024-001",
    "host_id": "DC01",
    "artifact_id": "disk_image-001",
    "volumes": [
      {
        "partition_key": "p2",
        "adhoc_patterns": [],
        "index": 2,
        "fs_type": "ntfs",
        "label": "System",
        "start_sector": 206848,
        "mount_hint": "C:",
        "snapshot": null,
        "encrypted": false,
        "unlocked": false,
        "profile": null,
        "skipped": false
      }
    ],
    "path_length": { "longest": 74, "exceeds_max_path": false, "long_paths_enabled": false },
    "impact": {
      "would_create_count": 1,
      "artifacts": [{ "artifact_id": "file_collection-001", "type": "file_collection", "partition_key": "p2", "file_count": 1 }],
      "file_count": 1,
      "matched_paths": ["/Users/jdoe/AppData/Local/Temp/update.ps1"]
    },
    "warnings": [],
    "requires_confirm": false
  },
  "content_trust": "untrusted_evidence",
  "warnings": []
}
```

`preview`はCLIの`extract --dry-run`の出力そのものである。ボリュームラベルと一致したパスはイメージ由来の
文字列であり、`content_trust`が付く。操作を受理しないため`operation_id`と`accepted_at`は`null`となる。

```text
tool: start_extraction
{
  "case_id": "IR-2024-001",
  "host_id": "DC01",
  "artifact_id": "disk_image-001",
  "paths": ["/Users/*/AppData/Local/Temp/*.ps1"]
}
```

```json
{
  "operation_id": "01JBQ...",
  "accepted_at": "2024-01-15T10:12:00Z",
  "preview": null,
  "content_trust": "untrusted_evidence",
  "warnings": []
}
```

## 解析の起動と完了確認

```text
tool: start_analysis
{ "case_id": "IR-2024-001", "host_id": "DC01" }
```

```json
{ "operation_id": "01JBR...", "accepted_at": "2024-01-15T10:15:00Z", "warnings": [] }
```

処理は非同期のため、結果を待たずに他の調査を進める。完了確認は返されたハンドルで行う。
`wait_seconds`を指定しなければ、まだ終わっていない操作のどれかが終わるまで最大20秒待ってから返す。

```text
tool: get_operation_status
{ "case_id": "IR-2024-001", "operation_ids": ["01JBR..."] }
```

```json
{
  "case_id": "IR-2024-001",
  "operations": [
    {
      "operation_id": "01JBR...",
      "operation": "run",
      "state": "running",
      "is_current": true,
      "scope": { "host_id": "DC01", "artifact_id": null },
      "accepted_at": "2024-01-15T10:15:00Z",
      "started_at": "2024-01-15T10:15:02Z",
      "completed_at": null,
      "derived_artifact_ids": null,
      "dump_failures": null,
      "warnings": [],
      "error_code": null,
      "message": null,
      "tool_error": null
    }
  ],
  "warnings": [],
  "content_trust": "untrusted_evidence"
}
```

20秒待っても終わらなかったので`running`のまま返った。ジョブを複数出したときは、全部の`operation_id`をまとめて渡す。
どれかが終わると返る。終わった操作は次の呼び出しから外してよい（外さなくても、待つのはまだ終わっていない操作だけである）。

```text
tool: get_operation_status
{ "case_id": "IR-2024-001", "operation_ids": ["01JBS...", "01JBT..."] }
```

```json
{
  "case_id": "IR-2024-001",
  "operations": [
    {
      "operation_id": "01JBS...",
      "operation": "adhoc_analysis",
      "state": "running",
      "is_current": true,
      "scope": { "host_id": "DC01", "artifact_id": "memory_dir-001" },
      "accepted_at": "2024-01-15T10:20:00Z",
      "started_at": "2024-01-15T10:20:01Z",
      "completed_at": null,
      "derived_artifact_ids": null,
      "dump_failures": null,
      "warnings": [],
      "error_code": null,
      "message": null,
      "tool_error": null
    },
    {
      "operation_id": "01JBT...",
      "operation": "adhoc_derivation",
      "state": "completed",
      "is_current": false,
      "scope": { "host_id": "DC01", "artifact_id": "memory_dir-001" },
      "accepted_at": "2024-01-15T10:20:05Z",
      "started_at": "2024-01-15T10:20:06Z",
      "completed_at": "2024-01-15T10:20:31Z",
      "derived_artifact_ids": ["derived_files-001"],
      "dump_failures": null,
      "warnings": [],
      "error_code": null,
      "message": null,
      "tool_error": null
    }
  ],
  "warnings": [],
  "content_trust": "untrusted_evidence"
}
```

次は`01JBT...`を外し、`["01JBS..."]`だけを渡して待つ。

`content_trust`は`message`が`null`でも付く。失敗した操作では`message`に外部ツールが証拠を処理する最中に
生成した文字列がそのまま入る（`docs/mcp/07-tool-catalog.md`「状態を返すツールの文字列フィールド」）。

自分の操作が既に終わり、別の操作が走っている状態で古いハンドルを使って中断しようとした場合:

```text
tool: cancel_analysis
{ "case_id": "IR-2024-001", "operation_id": "01JBR..." }
```

```json
{
  "error_code": "E_OPERATION_NOT_CURRENT",
  "message": "the requested operation is not the current run",
  "details": { "current_operation_id": "01JBZ..." }
}
```

現在走っている`01JBZ...`は停止しない。古いハンドルで無関係な実行を止めることは取り返しがつかない。

ケース全体の俯瞰は次のとおり。特定の操作には紐づかない。

```text
tool: get_case_status
{ "case_id": "IR-2024-001" }
```

```json
{
  "content_trust": "untrusted_evidence",
  "case_id": "IR-2024-001",
  "status": "running",
  "started_at": "2024-01-15T10:15:00Z",
  "completed_at": null,
  "status_counts": {
    "pending": 2,
    "running": 1,
    "completed": 7,
    "failed": 0,
    "canceled": 0,
    "skipped": 3
  },
  "warnings": []
}
```

本章の例はすべて、**そのまま実行できる完全な呼び出し**である。モデルは例を写経して最初の呼び出しを
組み立てるため、必須パラメータを欠いた例は最初の1回を確実に失敗させる。検証観点は
`docs/design/14-quality-and-ops.md` 14.8節「契約例の実行可能性」を正本とする。
