# 9. ResultStore（ディレクトリ構造）

`case.yaml`はユーザー必須入力ではなく、Case Managerが生成するcanonical manifestとして扱う。CLI/API/Watcher経由で投入されたケース定義は正規化後にこの`case.yaml`へ統一保存し、監査性と再現性を確保する。

保存構造はArtifact単位を一次保存（source of truth）とする。LLMエージェント向けの利便性はMCPサーバーの集約クエリで担保し、物理保存構造はエビデンス追跡性を優先する。

`normalized.sqlite`を正規成果物とし、`normalized.json`は必要時のみ生成する互換エクスポートとする（生成起点は常に`normalized.sqlite`。カーソルで読み、一時ファイルへ1件ずつ書いてrenameする。8章「ツール出力の逐次処理とメモリ（全Runner）」）。`normalized.sqlite`は`journal_mode=WAL`で運用するため（8章）、実行中は同ディレクトリに`normalized.sqlite-wal`・`normalized.sqlite-shm`が一時的に併存し得る。これらはSQLiteが内部管理するサイドカーファイルであり`_meta.json`等では個別に追跡しない。ファイル単位での移動・削除（4.4節の差し替え、4.7節のケース削除等）の前には`PRAGMA wal_checkpoint(TRUNCATE)`でWAL内容をメインファイルへ統合し、サイドカーファイルが実質空になった状態にしてから操作する。

## ディレクトリツリー

```text
/cases/
├── _audit_archive/                       # 削除済みケースの監査ログ（4.7節）
│   └── IR-2023-009/
│       └── 20260819T031500Z/
│           ├── operations_log.sqlite
│           └── access_log.sqlite
└── IR-2024-001/
    ├── case.yaml
    ├── status.json
    ├── run.lock                          # ケース実行ロック。保持中のみ存在する（7章）
    ├── manifest.lock                     # ケース定義の書き込みロック（OSロック。7章）
    ├── operations_log.sqlite
    ├── access_log.sqlite                 # MCPの参照操作ログ（3.7節）
    ├── adhoc/                            # Volatilityのアドホックジョブ（下記）
    │   ├── accept.lock
    │   └── <operation_id>/
    │       ├── job.json
    │       ├── job.lock
    │       ├── result.jsonl                # start_adhoc_analysisのジョブ
    │       ├── files/                      # start_adhoc_derivationのジョブ。昇格するまでの出力
    │       ├── rows.jsonl                  # 同。Volatilityの行
    │       └── dump_manifest.json          # 同。昇格の直前に作る
    ├── integrity/                        # ディレクトリ型アーティファクトのファイル単位の整合性表（3.3節）
    │   └── DC01/
    │       └── registry_dir-001.json
    ├── DC01/
    │   ├── _host_values.json             # ホスト共通の値。run・reanalyzeの開始時に作り直す（下記）
    │   ├── dumped/                       # 派生のジョブが書き出した派生証拠（derived_files。下記）
    │   │   ├── memory_dir-001/           # 入力のアーティファクトごとに分ける
    │   │   │   ├── derived_files-001.json  # ダンプのマニフェスト
    │   │   │   └── derived_files-001/      # ジョブが書き出したファイル
    │   │   └── derived_files-001/        # derived_files-001のファイルから切り出したもの
    │   │       ├── derived_files-002.json
    │   │       └── derived_files-002/
    │   ├── extracted/                    # disk_image由来の派生証拠ストア（15章）
    │   │   └── disk_image-001/
    │   │       ├── extract_manifest.json
    │   │       ├── p2/
    │   │       │   ├── evtx_dir/
    │   │       │   ├── registry_dir/
    │   │       │   └── ntfs_metadata_dir/   # $MFT・$J・$LogFile・$SDS・$Boot（3.1.1節）
    │   │       └── p2-vss3/
    │   │           └── registry_dir/
    │   ├── memory_dir-001/
    │   │   ├── _volatility/              # メモリ解析の共有前処理（下記）
    │   │   ├── _memprocfs/               # MemProcFSのフォレンジックモードの共有（下記）
    │   │   │   ├── warmup.json
    │   │   │   ├── windows.info.Info.jsonl
    │   │   │   └── paging_files.PagingFiles.jsonl
    │   │   ├── vol_windows_processes/
    │   │   │   ├── _meta.json
    │   │   │   ├── raw/
    │   │   │   │   └── volatility/
    │   │   │   │       ├── windows.pslist.PsList.jsonl
    │   │   │   │       └── windows.psscan.PsScan.jsonl
    │   │   │   └── normalized.sqlite
    │   │   ├── vol_windows_svcscan/
    │   │   │   └── ...                   # 以下、同じ3点構成
    │   │   └── binary_strings/           # 文字列（10.10節）。normalized.sqliteは走査したファイルの行、文字列はrawのTSV（圧縮ストアの行は持ち主の表も）
    │   │       ├── _meta.json
    │   │       ├── _tmp/                 # pstringsの一時ファイル。実行中だけ存在する（8章）
    │   │       ├── raw/
    │   │       │   └── pstrings/
    │   │       │       ├── 01-Windows 10 x64 Malware Analysis-Snapshot38.vmem.<実行の印>.tsv
    │   │       │       └── 02-pagefile.sys.<実行の印>.tsv
    │   │       └── normalized.sqlite
    │   ├── srum_dir-001/
    │   │   ├── _ese/                     # ESEのログの適用の共有（下記）
    │   │   │   └── <データベースのキー>/
    │   │   │       ├── replay.json
    │   │   │       ├── replay.lock
    │   │   │       └── SRUDB.dat
    │   │   └── srum_app_resource_usage/
    │   │       └── ...
    │   ├── evtx-001/
    │   │   └── event_timeline/
    │   │       ├── _meta.json
    │   │       ├── raw/
    │   │       │   └── hayabusa_timeline.jsonl
    │   │       └── normalized.sqlite
    │   └── reg-001/
    │       └── registry_entries/
    │           └── ...
    └── FS01/
        └── ...
```

## extracted/（派生証拠ストア）

`disk_image`を登録したホストには、解析結果ディレクトリ（`<artifact_id>/<capability>/`）とは別に`extracted/`が生成される。これは解析**結果**ではなく解析**入力**であり、ライフサイクルが異なるため`<artifact_id>/`と同階層の独立ディレクトリとする。構造・マニフェストスキーマ・ライフサイクルは15.5〜15.9節を正本とする。

## `_volatility/`（メモリ解析の共有前処理）

`memory_dir`を登録したホストには、Capabilityディレクトリと並んで`_volatility/`が生成される。`extracted/`と同じく解析**結果**ではなく解析**入力側**の生成物であり、Capabilityに属さないためこの位置に置く。

| ファイル                   | 内容                                                                     |
| -------------------------- | ------------------------------------------------------------------------ |
| `warmup.json`              | ウォームアップ完了マーカー。主イメージのパス・サイズ・更新時刻、フェーズAのプラグインの一覧、ページファイルの表の読み方の版を記録する |
| `warmup.lock`              | ウォームアップの排他に使うOSのファイルロックの対象。内容は持たず、ロックを外した後も残る |
| `<warmupプラグイン>.jsonl` | ウォームアップで得たイメージ情報（Windowsは`windows.info.Info.jsonl`）   |
| `paging_files.PagingFiles.jsonl` | Windowsのみ。ウォームアップで読んだカーネルのページファイルの表（8章「ページファイルの表」）。表を読めなかった場合は無い |

同一`memory_dir`に対する複数Capabilityのタスクは並列実行されるため（7章）、ウォームアップの重複実行をここで排他する（8章「MEMORY_DIRの処理方針」）。

- `_meta.json`・`status.json`の管理対象外とする。Capability単位の成果物ではないため、`TaskResult.raw_output_paths`にも載せない
- アーティファクト差し替え（4.4節）・削除（4.6節）時は当該`<artifact_id>/`配下として`_volatility/`も実削除する。残置すると差し替え後の主イメージに対して古い判定を再利用しかねない

## `_memprocfs/`（MemProcFSのフォレンジックモードの共有）

`memory_dir`をMemProcFS系Capability（10.12節）で解析すると、アーティファクトのディレクトリに`_memprocfs/`ができる。`_volatility/`と同じくCapabilityに属さない、解析の共有の生成物である（8章「MEMORY_DIRの処理方針（MemProcFS Runner）」）。

| ファイル | 内容 |
| -------- | ---- |
| `forensic.json` | 共有の記録。入力の同一性（主イメージとMemProcFSに渡したページファイルのパス・サイズ・更新時刻、`memprocfs`の版、ELv2の内蔵規則の有無、`vmm.so`の隣の実行時のライブラリのうちあるものすべての名前とSHA-256（Linuxは`libMSCompression.so`・`libpdbcrust.so`・`libpdbcrust2.so`・`vmmyara.so`・`vmmyara2.so`、Windowsは`vmmyara.dll`）、`FORENSIC_VERSION`）と、写したCSVの名前と大きさを持つ。`csv/`を書き終えてから最後に書き、作り直しの最初に消す |
| `forensic.lock` | フォレンジックモードの排他に使うOSのファイルロックの対象。内容は持たず、ロックを外した後も残る |
| `csv/<名前>.csv` | フォレンジックモードが`/forensic/csv/`に書いたCSVの写し。手を加えない。作り直しの途中は`csv.new/`に書き、揃ってから名前を変える |
| `attempt.json` | 作り直しの試みの記録（入力の同一性・`run`の操作の`operation_id`、失敗したら失敗の分類）。駆動スクリプトを起動する前に書き、成功したら消す。同じ操作の他のタスクに失敗を共有する |

- `_meta.json`・`status.json`の管理対象外とする。各タスクは自分のCSVを自分のCapabilityディレクトリの`raw/memprocfs/`へ写し、`TaskResult.raw_output_paths`はその写しを指す
- アーティファクトの差し替え（4.4節）・削除（4.6節）では`<artifact_id>/`配下として`_memprocfs/`も削除する

## `adhoc/`（Volatilityのアドホックジョブ）

MCPの`start_adhoc_analysis`・`start_adhoc_derivation`が受理したジョブごとに`adhoc/<operation_id>/`を作る（`docs/mcp/06-evidence-access.md`「Volatilityのアドホック実行」、7章「アドホックジョブ」）。解析結果ではなく、`status.json`・`_meta.json`・`normalized.sqlite`のどれにも現れない。終了したジョブのディレクトリは、削除するまで残る（7章「アドホックジョブ」の「結果の保持」）。

| ファイル       | 書く者     | 内容                                                                                                                                         |
| -------------- | ---------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `job.json`     | 受理する側・ワーカー・失効させる者 | 受理時に`operation_id`・`host_id`・`artifact_id`・`operation`（`adhoc_analysis` / `adhoc_derivation`）・`tool`・`path`（ファイルを対象にするツールだけ。アーティファクト内の相対パス）・`args`・`basis`（`docs/mcp/06-evidence-access.md`「根拠の記録」。無ければ空の配列）・`accepted_at`と、`yara_x.scan`の`rule_set`の依頼では`rule_set`（受理時に`name`・規則のファイルかディレクトリの`path`・YARA Forgeでは`version`、完了時に`sha256`を加える。`path`はサーバのパスであり、MCPの応答にも終了記録にも載せない）。ワーカーは開始時に`started_at`、終了時に`finished_at`・`tool_version`・`input_sha256`・`columns`・`result_count`・`truncated`・`result_bytes`・`result_sha256`（ダンプのジョブはこれらに代えて`dump_artifact_id`・`file_count`・`total_bytes`）を加える。失敗・キャンセルで終えたジョブは`error_code`を加える。`list_adhoc_jobs`はこのファイルから一覧を作る（`docs/mcp/07-tool-catalog.md`）。受理時の`artifact_id`は入力のアーティファクトを指し、終了後も書き換えない（ジョブの対象の判定はこの値による。7章「アドホックジョブ」）。ダンプのジョブは受理時に`max_bytes`も記録する。`cyberchef.bake`は受理時に`max_output_bytes`・`max_memory_mb`・`max_output_files`を、終了時に`input_offset`・`input_length`（読んだファイルの範囲。依頼に含めた値ならその大きさ）を加え、派生は`dump_failures`（ファイルの並びで書き出せなかった名前。無ければ欠けた値）も加える。レシピの誤りで終えたジョブは`tool_error`（CyberChefの誤りの文面）を加える。`sevenzip.list`・`sevenzip.extract`は、`args`の`password`を持つ唯一の記録であり、失敗すれば`tool_error`（7-Zipの`ERROR:`の行）を加える。一覧は完了時に`archive`を、展開は`dump_failures`を加える。開始せずに終わったジョブには`abandoned_at`が入る。書き換えはいつも全体を原子的に置き換え、`started_at`・`abandoned_at`はジョブ受付ロックの内側で書く（7章「アドホックジョブ」） |
| `job.lock`     | ワーカー   | OSロックの対象。中身は空                                                                                                                     |
| `rules.yar`・`rules.yarc` | ワーカー | `yara_x.scan`のジョブが`args`の`rules`を書いたものと、それをコンパイルしたもの。ジョブディレクトリとともに残る |
| `result.jsonl` | ワーカー   | 変換済みの行を1行1レコードで保存する。完了したジョブでだけ読む。完了後は書き換えず、`job.json`の`result_sha256`がその内容を表す             |
| `files/`       | Volatility・ワーカー | 派生のジョブの出力（Volatilityの`-o`、`carve.range`の切り出し）。昇格で`dumped/`へ移す。上限超過・失敗では削除する                                                               |
| `rows.jsonl`・`dump_manifest.json` | ワーカー | 派生のジョブのツールの行と、それから作るマニフェスト（下記「`dumped/`」）。マニフェストは昇格で`dumped/`へ移す                 |

IOCの一括検索（`operation`が`indicator_search`）の`job.json`は、`tool`が`indicator_search`、`host_id`・`artifact_id`が`null`で、受理時に`skips_extraction`（`extract`の実行中に受理したか）を持ち、`args`に値（正規化した値と元の入力）を、終了時に`sources`（ソースごとの観測。走査しなかったものは理由）と`coverage`を持つ。行は`result.jsonl`に置く。

`accept.lock`はケースのジョブ受付の排他に使う空のファイルで、削除しない。

## `dumped/`（派生のジョブが書き出した派生証拠）

派生のジョブ（`start_adhoc_derivation`）が書き出した`derived_files`（3.1.10節）を置く。`extracted/`と同じく解析**入力**であり、入力のアーティファクト（`derived_from.artifact_id`）ごとに分ける。入力の型はジョブのツールが定める（4.8節）。`derived_files`を入力にしたものも、入れ子にせず`dumped/`の直下の`<入力のartifact_id>/`に置く。

| パス                                           | 内容                                                                                       |
| ---------------------------------------------- | ------------------------------------------------------------------------------------------ |
| `dumped/<入力のartifact_id>/<artifact_id>/`     | アーティファクトの実体。ジョブが書き出したファイルだけを直下に持つ                         |
| `dumped/<入力のartifact_id>/<artifact_id>.json` | ダンプのマニフェスト。アーティファクトの外に置き、アーティファクトの`sha256`の対象にしない |

マニフェストは`{schema_version, operation_id, source_artifact_id, source_path, input_sha256, tool_version, tool, args, columns, rows[], zero_pages}`である。`absent_pages`（`windows.vadinfo.VadInfo`と`windows.memmap.Memmap`のファイルだけが持つ、相対パスから`{pages, ranges, ranges_omitted}`への対応。無ければ`list_evidence_files`は`null`とする。ADR-0217）を`zero_pages`の隣に持つことがある。`zero_pages`は、アーティファクトのルートからのファイルの相対パス（`/`区切り。`list_evidence_files`の`items[].path`と同じ値）から、すべてのバイトが0の4096バイトのページの数への対応で、すべてのファイルを持ち、昇格がファイルのハッシュを取るときに同じ読み込みで数える（`docs/mcp/06-evidence-access.md`「ダンプ由来（`dump`）」）。`schema_version`は現行`1.0`。`artifact_id`は本体に持たず、ファイル名が示す（本体は採番より前、ケース定義の書き込みロックの外で書くため）。`source_path`はファイルを入力にしたジョブだけが持つ、入力のアーティファクト内の相対パスで、`input_sha256`はそのファイルのsha256である（`memory_dir`を入力にしたジョブでは主イメージのsha256）。`rows[]`はツールが出した行すべて（書き出しに失敗した行を含む）を出力の順に持ち、列は`columns`の名前と型で`get_adhoc_result`と同じ規則で変換する。ただしVolatilityの`File output`列は除かず`file_output`（text）として残す。10.1節が除くのは解析では常に`Disabled`だからであり、ダンプではどのファイルを書いたかを示す唯一の値だからである。`carve.range`の行は`docs/mcp/06-evidence-access.md`「ファイルの範囲の切り出し」が定める。`list_evidence_files`はここからファイルごとの元を返す（`docs/mcp/06-evidence-access.md`「ダンプ由来（`dump`）」）。マニフェストを読めない・形が不正な場合、`list_evidence_files`は`dump`を`null`として列挙を続け、`W_EVIDENCE_DUMP_MANIFEST_UNREADABLE`を付ける。

- 書くのは派生のジョブの昇格だけで、書いた後は変えない（`docs/mcp/06-evidence-access.md`「昇格」）
- `case.yaml`に登録されていない`dumped/<入力のartifact_id>/`配下のエントリは、中断した昇格の残りであり、同じ入力の次の昇格がケース定義の書き込みロックの内側で自分の`.orphan-<operation_id>/`へ移し、ロックの外で削除する。昇格が削除するのは自分の`.orphan-<operation_id>/`だけで、他のジョブの`.orphan-<X>/`は`X`のジョブロックが保持されていないときに限りロックの内側で引き取る。`.orphan-`で始まるエントリはアーティファクトでもマニフェストでもない
- `_meta.json`・`status.json`の管理対象外とする
- 削除は4.8節「派生のジョブが書き出した派生アーティファクト」による。入力の削除・差し替えでは`dumped/<入力のartifact_id>/`ごと削除し、そこにあった`derived_files`を入力にしたものの`dumped/<そのartifact_id>/`も、連鎖の先まで同じく削除する

## `_ese/`（ESEのログの適用の共有）

`srum_dir`・`ual_dir`・`browser_dir`（IEの`WebCacheV*.dat`）のうち、dirtyなESEのデータベースを含むアーティファクトには、Capabilityディレクトリと並んで`_ese/`が生成される。トランザクションログを適用したコピーと、その判定の記録を、同じデータベースを読むCapabilityの間と実行の間で共有する（8章「ESEのトランザクションログの適用（SRUM・UAL・IEのWebCache）」、ADR-0080）。`_volatility/`と同じく解析**入力側**の生成物である。

データベースごとに、アーティファクト内の相対パスのSHA-256の先頭16文字（16進）を名前とするディレクトリを置く。パスの区切りや文字種によらず1段の安全な名前にするためである。

| ファイル                 | 内容                                                                                                                                                                       |
| ------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `replay.json`            | 判定の記録。データベースの相対パス・サイズ・更新時刻、同じディレクトリのすべての`*.log`の名前・サイズ・更新時刻、適用の実装の版、結果（適用したコピーのファイル名、または適用しなかった理由）、使わなかったログ。最後に書く |
| `replay.lock`            | タスクの間の排他に使うOSのファイルロックの対象。内容は持たず、ロックを外した後も残る                                                                                       |
| `<データベースのファイル名>` | 最後まで適用できたときだけ置く、適用済みのコピー                                                                                                                       |

- `_meta.json`・`status.json`の管理対象外とする。Capability単位の成果物ではないため、`TaskResult.raw_output_paths`にも載せない
- 記録が入力と一致しないとき（データベースかログが変わった、実装の版が上がった）は、ロックを取った側が古いコピーと記録を消してから適用し直す。適用の途中で終わった場合は記録が無いため、次のタスクが適用し直す
- アーティファクト差し替え（4.4節）・削除（4.6節）時は当該`<artifact_id>/`配下として`_ese/`も実削除する
- アーティファクトがデータベース1ファイルを指す場合は適用しないため（8章）、`_ese/`は作られない

## `_host_values.json`（ホスト共通の値）

`registry_dir`・`registry_hive`を登録したホストには、`<host_id>/_host_values.json`が生成される。SOFTWAREハイブから集めた、他のアーティファクトの解析に使う値である。`run`・`reanalyze`の開始時にSchedulerが毎回作り直し（7章「ホスト共通の値の構築」）、Runnerは宣言したグループだけを`RunContext`で受け取る（8章「ホスト共通の値」）。グループごとのキー・値・出所は10章「ホスト共通の値による名前」を正本とする。

ブラウザ復号の秘密・鍵は`_host_values.json`の対象外である（ADR-0120）。`--secrets`のJSONの内容・ダイジェスト、復号したDPAPIマスターキー・CNG KSP鍵・ブラウザ鍵、Firefoxのプライマリパスワードは、`_host_values.json`・`_meta.json`・`status.json`・操作ログ・アクセスログのいずれにも書かない。MCPのアクセスログは`start_analysis`の引数として`secrets_path`のパスだけを記録する。永続化するのは、このパス、正規化行の元の暗号文と、復号に成功した値を設計した`decrypted_*`列へ書いた結果、および平文を含まないwarningだけである。

- 利用者が書く`case.yaml`には置かない。生成物であり、値ごとの出所を持つためである
- 解析**結果**ではなくRunnerの入力側の生成物であり、Capabilityに属さないためホストのディレクトリに置く。`_meta.json`・`status.json`の管理対象外とし、`TaskResult.raw_output_paths`にも載せない
- MCPは読まない。値を引くツールは設けない（名前はRunnerが行のカラムに書く。10章「ホスト共通の値による名前」）
- アーティファクトの差し替え・削除では消さない。次の`run`・`reanalyze`が作り直すまで読む者がいないためである。ホストの削除ではホストのディレクトリとともに消える

| キー         | 内容                                                                                                                                                  |
| ------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| `case_id`・`host_id` | 対象のケースとホスト                                                                                                                          |
| `built_at`   | 作った時刻（UTC）                                                                                                                                     |
| `sources[]`  | 読んだSOFTWAREハイブごとに`{artifact_id, source_file, status, reason}`。読まなかったアーティファクトも`source_file`をnullとして載せる。`status`は下表 |
| `groups`     | グループ名から`{digest, entries, conflicts}`への対応。SOFTWAREハイブが無くても4つのグループをすべて持つ（空）                                          |

| `status`              | 意味                                                                                     |
| --------------------- | ---------------------------------------------------------------------------------------- |
| `read`                | 読んだ                                                                                   |
| `log_recovery_failed` | トランザクションログを適用できず、本体をそのまま読んだ。`reason`に理由                    |
| `unreadable`          | ハイブとして開けない、または途中で壊れており、値を使わなかった。`reason`に理由            |
| `not_materialized`    | 実体の無い派生アーティファクト（`prune-extracted`の後）で、読まなかった                   |

- `entries`はキーから`{value, sources[]}`への対応である。`value`はグループごとの値のオブジェクト、`sources[]`はその値を持っていた出所（`{artifact_id, source_file, key_path, value_name, last_written}`）の並びである。`source_file`はアーティファクト内の相対パス（入力がファイルならそのファイル名）、`key_path`はハイブ内のパス、`value_name`は名前を取った値の名前（既定値は空文字）、`last_written`はそのキーの最終書き込み時刻（UTC）である
- `conflicts`は、出所の間で値が食い違ったキーから`[{value, sources[]}]`（値ごとに1要素）への対応である。食い違ったキーは`entries`に入れない（10章「ホスト共通の値による名前」）
- `digest`は、`{"entries": {キー: value, …}, "conflicts": [キー, …]}`（`entries`は各キーと`value`だけで`sources[]`を除く。`conflicts`は食い違ったキーだけを昇順に並べる）を、キーの順に並べ区切りの空白を置かないUTF-8のJSONにした文字列のSHA-256（小文字の16進）とする。出所が増えても値が同じなら変わらない。値が変わる、キーが増えるか減る、キーが食い違いになるか食い違いでなくなる、のいずれでも変わる。食い違ったキーを含めるのは、値の無かったキーが食い違いになったとき（またはその逆）に`W_HOST_VALUE_CONFLICT`の要否が変わるためである。差分実行はこれで再実行を決める（7章「差分実行」）

```json
{
  "case_id": "IR-2024-001",
  "host_id": "DC01",
  "built_at": "2026-10-19T03:00:02Z",
  "sources": [
    {"artifact_id": "reg-001", "source_file": "SOFTWARE", "status": "read", "reason": null}
  ],
  "groups": {
    "wlan_profiles": {
      "digest": "9f2c…",
      "entries": {
        "268435457": {
          "value": {"ssid": "Skynet", "interface_guid": "{…}", "profile_guid": "{…}"},
          "sources": [
            {
              "artifact_id": "reg-001",
              "source_file": "SOFTWARE",
              "key_path": "Microsoft\\WlanSvc\\Interfaces\\{…}\\Profiles\\{…}\\MetaData",
              "value_name": "Channel Hints",
              "last_written": "2026-08-01T02:14:09Z"
            }
          ]
        }
      },
      "conflicts": {}
    },
    "srum_extensions": {"digest": "…", "entries": {}, "conflicts": {}},
    "known_folders": {"digest": "…", "entries": {}, "conflicts": {}},
    "shell_folders": {"digest": "…", "entries": {}, "conflicts": {}}
  }
}
```

## 旧解析結果の扱い

アーティファクトの差し替え（4.4節）・アーティファクトの削除（4.6節）・ホストの削除（4.5節）・ケースの削除（4.7節）は、いずれも旧解析結果を**実削除**する。ケースディレクトリ内に隔離退避領域は設けない。

解析結果は登録済み入力とRunnerから再生成可能である。差し替えの場合、旧結果は差し替え前の別入力に対応する結果であり、切り替え後の`case.yaml`定義とは対応しない。したがって退避しても復元先が存在せず、`_meta.json`の完了判定を誤らせる残存物になるだけである。操作の事実と対象は`operations_log.sqlite`に記録し、証跡はそちらで担保する（3.6節）。

`normalized.sqlite`は`journal_mode=WAL`で運用されるため、削除は`normalized.sqlite-wal`/`normalized.sqlite-shm`を含むディレクトリ単位で行う。Windowsでは接続解放直後にファイルロックが残ることがあるため、削除失敗時は短間隔でリトライする。

この方針の唯一の例外が監査ログである。`operations_log.sqlite`・`access_log.sqlite`は再生成不能な操作履歴であり、ケース削除時のみ`_audit_archive/`へ退避してケース外に残す（4.7節「ログ保全規約」）。退避はファイルコピーではなくSQLiteのbackup APIによる一貫したスナップショットとし、WALにのみ存在するcommit済みentryを落とさない（4.7節）。

- 配置は`/cases/<case_id>/<host_id>/extracted/<disk_artifact_id>/<partition_key>/<artifact_type>/`とする
- `extracted`は`artifact_id`として使用できない予約語とする（`dumped`・`_host_values.json`も同じ。4章「識別子の形式」）
- `disk_image`アーティファクト自体には`<capability>/`ディレクトリ（`raw/`・`normalized.sqlite`）を生成しない。Runnerが`disk_image`を受理しないため（8章）
- 実体は`prune-extracted`で削除できる。削除後も`extract_manifest.json`と`case.yaml`の派生アーティファクト定義は残る

## `status.json`の読み出し規約

`status.json`の**不在**と**破損**は別の状態として扱う。不在は「まだ`run`していないケース」であり、空の`CaseStatus`を返してよい。破損は「記録済みの解析結果が読めなくなった」状態であり、空の`CaseStatus`へ縮退させてはならない。両者を同一視すると、完了済みタスクの記録が黙って空の結果ツリーで上書きされ、`_meta.json`および`operations_log.sqlite`との突き合わせでしか失われた事実に気づけなくなる。

読み出しは期待する`case_id`を必須の入力とし、パース結果の`state.case_id`と一致することを確認する。不一致は**破損と同じ扱い**とする。別ケースからコピー・復元された`status.json`は構文上妥当にパースできるため、識別子を照合しない読み出しはこれを当該ケースの現在状態として公開し、次の書き込み経路がその上を更新する。正しい形をした解析結果が別の調査対象に紐づくことになり、フォレンジックの相関を誤らせる。破損と同一の扱いにするのは、`run`開始時の唯一の復旧経路（下記）が双方に等しく適用されるようにするためである。

- 読み出しは、ファイルが存在するがパースできない場合、または期待する`case_id`と一致しない場合に`E_STORE_STATUS_CORRUPT`を送出する（14.2節）
- 暗黙の初期化を行う経路は、`run`開始時の復旧経路のみとする。ここでのみ破損ファイルを`status.json.corrupt-<UTC>`へ退避し、`W_STORE_STATUS_CORRUPT`をケースwarningへ記録する
- 退避であって削除ではない。破損した`status.json`は中断された`run`が何を書いたかを示す唯一の記録であり、`_meta.json`・`operations_log.sqlite`との突き合わせに使う。`case_id`不一致で退避したものは、どのケースの記録が紛れ込んだかを示す唯一の手がかりになる
- 復旧はケース実行ロック（7章）の内側で、`status.json`を読む最初の書き込み経路より前に一度だけ行う
- 復旧は、設定整合エラー（7章「設定整合エラー（fail-fast）」）とアーティファクト完全性検証（ADR-0002）を通過し、実行が確定した後に行う。実行を拒否する経路より前に退避すると、`run`が失敗して終わったケースから唯一の状態記録が消え、置き換えの`status.json`も`W_STORE_STATUS_CORRUPT`も残らない

## MCP向け読み取りモデル

MCPサーバーは上記のArtifact単位保存を直接参照しつつ、問い合わせ時にはCapability単位の集約ビュー（`file_timeline`のケース単位集約、`host_id`・`artifact_id`フィルタ付き取得等）を返せるようにする。集約レスポンスでも各レコードの`_host_id`・`_artifact_id`・`_source`を保持し、provenanceを失わないことを必須とする。

### 集約ビューの一貫性境界

集約ビューは**独立に開いた複数の`normalized.sqlite`を束ねたもの**であり、単一DBのビューではない。この構造から次の制約が導かれる。

- WALの読み取りスナップショットは1接続の1トランザクション内でしか成立しない。**複数ストアにまたがる一貫スナップショットは存在しない**
- MCPのページングはツール呼び出しをまたぐため、**呼び出しをまたぐスナップショットも存在しない**
- `run`・`extract`・`replace-artifact`は取得と並行して進行しうる（7章）。ページ間でストアが増減し、内容が書き換わる

したがってMCPは、ページングの整合性を「読み続けられること」でも「変化を検出できること」でもなく、**跨ぐ区間に書き込みが起こりえないこと**で担保する。

`normalized.sqlite`への書き込みは、必ずケース実行ロック（`run.lock`）の保持下で、かつロックが公開する書き込みスコープ`write_hosts`の内側で起こる（7章「ケース実行ロック」「書き込みスコープ」）。したがって**`write_hosts`に含まれないホストのストアへの書き込みは、ロックの有無によらず1件も起こらない**。MCPはこの不変条件に依拠し、参加ストアが`write_hosts`と交差する取得を拒否し、交差しない取得には通常どおりカーソルを発行する。契約の正本は`docs/mcp/02-query-contract.md`「書き込みが起こりうる間はカーソルを発行しない」「書き込みスコープとの交差」とする。

**MCPの参照系はケース実行ロックを取得しない。** 60分規模の`run`と読み取りが相互に待つ状態を作らないためであり、この選択の帰結として、ロックの観測は1点の観測にすぎない。1回の取得が複数ストアを順に開く間に、ロックが取得され解放されることがありうる。したがって「跨ぐ区間」は**ページ間だけでなく1回の読み取りの内側にも存在する**。MCPは読み取りの前後で指紋を取り、変化していないことを確認する（`docs/mcp/02-query-contract.md`「読み取り区間の観測プロトコル」）。**1ページ目であっても、混ざったページは返さない。**

世代指紋は、**1回の読み取りが単一世代を見たこと**と、発行したカーソルが**ページ間に始まって終わった操作**を跨いでいないことの確認に用いる。材料は本章と7章が既に持つものだけで構成し、MCPのために新しい状態を追加しない。

| 材料                                                          | 何を検出するか                           |
| ------------------------------------------------------------- | ---------------------------------------- |
| `normalized.sqlite`のストア世代カウンタ（8章）                | 当該ストアへのコミット済み書き込み       |
| `_meta.json`の`updated_at`                                    | 当該Capabilityディレクトリの最終更新     |
| `_meta.json`の`runners[].record_count`・`parent_record_count` | Runner単位の差分実行による書き換え       |
| 参加ストア集合そのもの                                        | 読み取り中またはページ間に増減したストア |

**`_meta.json`だけでは行の変化を捉えられない。** 本章「障害時の扱い」（7章）は`normalized.sqlite`の更新成功後に`_meta.json`の更新が失敗する経路を認めており、その場合は行が差し替わったまま完了マーカーが据え置かれる。ストア世代カウンタは`normalized.sqlite`の内側にあり、行を可視にするコミットと同一のコミットで進むため（8章「ストア世代カウンタ」）、この経路でも変化が現れる。

**指紋は実行中の書き込みを1件ずつ追跡しない。** カウンタはマージ単位で進むため、1つの操作の内部で進行する`_source`単位のdelete&insertは複数回進むが、その途中の各時点で読んだ行が互いに整合しているかは別問題である。**この限界があるため、指紋の一致を根拠にできるのは、読み取りの両端で参加ストアが`write_hosts`と交差していなかった場合に限られる。** 交差する読み取りは指紋の比較に進まず拒否する。交差の観測と指紋の比較は役割が異なり、片方だけでは成立しない。

ツール呼び出しをまたぐ長寿命の読み取りトランザクションは採用しない。60分規模の`run`の最中に保持されると`PRAGMA wal_checkpoint`が進まず、`normalized.sqlite-wal`が肥大し続ける。読み取り側の都合で書き込み側の運用前提を壊さない。

証拠ファイルそのものの参照も担う（`docs/mcp/06-evidence-access.md`）。対象は`case.yaml`登録済みアーティファクトの実体（`extracted/`配下を含む）に限定し、`raw/`および`normalized.sqlite`は対象外とする。`raw/`はRunnerの中間生成物であり、その内容は`normalized.sqlite`から取得できるためである。

MCPサーバーは`case.yaml`・`status.json`・`normalized.sqlite`・`raw/`・`extracted/`のいずれにも直接書き込まない。`integrity/`へも表を作らず、書くのは、大きなファイルの全体ハッシュを読み直して記録値と一致したときの、既存の信頼できる表の1要素の`verified`の更新だけである（`docs/design/03-data-model.md`「検証結果の再利用」、ADR-0253）。それ以外の書き込み経路は次の2つに限る。

- `access_log.sqlite`: 参照操作の証跡としてMCPサーバーが直接追記する（3.7節）
- `operations_log.sqlite`: 投入系ツール（`start_analysis` / `start_extraction` / `cancel_analysis`）による状態変更が記録される。記録するのは既存のCase Manager経路であり、MCPサーバーが独自のライタとして加わるわけではない

削除・差し替え・実体削除に相当するツールは公開しないため、これらによる書き込みは発生しない（`docs/mcp/07-tool-catalog.md`）。

## \_meta.jsonスキーマ

`_meta.json`はArtifact配下の単一Capabilityに対する局所メタデータであり、差分実行判定とデバッグ補助に使用する。ケース全体の進捗・集約状態は`status.json`を正とし、`_meta.json`はその代替としない。同一Capabilityに複数Runnerが割り当てられる場合に対応するため`runners`は配列とし、差分実行判定は`runners[]`の各要素に対して個別に行う。

- 保存先は常に`/cases/<case_id>/<host_id>/<artifact_id>/<capability>/_meta.json`とする
- 少なくとも`case_id`・`host_id`・`artifact_id`・`capability`を保持し、デバッグ時に親ディレクトリへ戻らず文脈を把握できるようにする
- `path_base`は必須とし、`"capability_dir"`固定値で保持する
- `normalized_output_path`は同じディレクトリ内の`normalized.sqlite`を指す相対パスとし、既定値は`normalized.sqlite`とする
- 完了したRunnerがまだ無い`_meta.json`（実行を始めたRunnerが完了しなかった初回の実行が残す骨格、7章「部分出力の扱い」）では、`normalized_output_path`と`record_count`を`null`とし、`normalized.sqlite`は存在しないことがある。`runners[]`の該当entryは`completed`ではなく、`record_count`・`parent_record_count`も`null`である。完了したRunnerが現れた時点で、通常の形に書き直される
- `runners[].runner`はRunner完全修飾名を保持する
- `runners[].status`は`completed`・`running`・`failed`・`canceled`・`skipped`のいずれかとする。`skipped`は、実行したRunnerが入力を扱えないと分かった結末である（8章「対応していないプラグイン」）。`completed`以外は、そのRunnerの最後の実行が完了していないことを表し、差分実行は再実行の対象にする（7章「差分実行」「部分出力の扱い」）。MCPの問い合わせは、読むソースがこの状態にあることを警告する（`docs/mcp/02-query-contract.md`「最後の実行が完了していないソース」）。`status`を書き換える書き込みは必ず`updated_at`も更新する。読み手の世代指紋が`updated_at`を含むため、`status`の変化もそこに現れる
- `runners[].tool_version`は、そのentryを`completed`として書いた実行が使った外部ツールの版（8章「外部ツールの版」）とする。外部ツールを持たないRunner、または版を取得できなかった実行では`null`とする。記録のための値であり、差分実行の判定には使わない
- `runners[].runner_version`は、そのentryを`completed`として書いたときのRunner自身の版（8章「Runner自身の版」）とする。差分実行はこれが現在の版と一致する`completed`だけをスキップする（7章「差分実行」）。`completed`でないentryの値は参照しない
- `runners[].rules_digest`は、workerがそのRunnerを呼び出す直前に観測した`current_rules_digest()`の戻り値とする（8章「外部ルールのダイジェスト」）。差分実行のスキップ判定が比較に使う値とは別の呼び出しであり、タスクの実行後に読み直した値でもない。外部ルールを宣言しないRunner、または観測時点でその値を決められなかったRunnerでは`null`とする。差分実行はこれが`null`でなく、かつそのときの現在値とも`null`でなく異なる`completed`を**スキップしたうえで**警告する（7章「差分実行」「`rules_digest`の食い違い」）。`runner_version`・`host_value_digests`と異なり、この食い違いはスキップを妨げない
- `runners[].host_value_digests`は、そのentryを`completed`として書いたときにRunnerへ渡したホスト共通の値の、グループ名からダイジェストへの対応（本章「`_host_values.json`」）とする。グループを宣言しないRunner（8章「ホスト共通の値」）では`{}`とする。差分実行はこれが現在のダイジェストと一致する`completed`だけをスキップする（7章「差分実行」）
- `runners[].swap_files`は、そのentryを`completed`として書いたときにRunnerへ渡した`metadata.swap_files`（3.1.2節）とする。未設定なら`null`とする。差分実行はこれが`case.yaml`の現在の値と一致する`completed`だけをスキップする（7章「差分実行」）
- `runners[].raw_output_paths[]`は当該Capabilityディレクトリ基準の相対パスとし、既定では`raw/<runner>/...`配下を指す
- `record_count`は当該Capability配下の`normalized.sqlite`に保存された総レコード数を表し、複数Runnerがある場合は完了済みRunnerのマージ後件数を保持する。Runner単位の件数は`status.json`の`TaskResult.record_count`が保持する（3.4節）。両者は粒度が異なるため、複数Runnerが割り当てられたCapabilityでは一致しない
- `runners[].record_count`は当該Runner自身の`_source`が保持する行数とする。上記の総件数はCapabilityのいずれのRunnerが書いても動くため、特定のRunnerの行が残っているかを言えない。完了マーカーの検証（7章「完了マーカーの検証」）はこの件数を各Runnerの判定に用いる。書き込み時に`normalized.sqlite`を数えた値であり、Runnerが報告した`TaskResult.record_count`の転記ではない。マーカーはストアと突き合わせるものであり、突き合わせの両辺が同じ場所から読まれている必要があるためである
- `runners[].parent_record_count`は、パターンB（10章「パターンB」）における当該Runner自身の`_source`が保持する親テーブルの行数とする。パターンAでは`null`とする。`records`はパターンBではタイムスタンプイベントしか保持せず、イベントを持たないレコードも親行としては保存されるため、上記`runners[].record_count`は当該レコードについて何も言えない。完了マーカーの検証（7章「完了マーカーの検証」）は両方の件数を独立に用いる
- `updated_at`は当該Capabilityディレクトリの最終更新時刻をUTCで保持する

```json
{
  "case_id": "IR-2024-001",
  "host_id": "DC01",
  "artifact_id": "reg-001",
  "capability": "registry_entries",
  "path_base": "capability_dir",
  "updated_at": "2024-01-15T09:05:12Z",
  "runners": [
    {
      "runner": "atoami.runners.registry.recmd.RECmdRunner",
      "tool_version": "1.5.0.0",
      "runner_version": 1,
      "rules_digest": "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2",
      "host_value_digests": {},
      "swap_files": null,
      "status": "completed",
      "started_at": "2024-01-15T09:00:00Z",
      "completed_at": "2024-01-15T09:05:12Z",
      "raw_output_paths": ["raw/recmd"],
      "record_count": 1243,
      "parent_record_count": null
    }
  ],
  "normalized_output_path": "normalized.sqlite",
  "record_count": 1243
}
```

## ケース単位ログ

すべての操作はケース単位の単一ログDB`/cases/<case_id>/operations_log.sqlite`（SQLite）へ保存する。「誰が何をしたか」の証跡と、内部処理・失敗調査の両方を担う。タスク実行は2段階ログ（`task_run_start` / `task_run_finish`）で記録し、親プロセスが単一ライターとなる。

`access_log.sqlite`（3.7節）と同じく`journal_mode=WAL`と`busy_timeout`を前提とし、書き込みごとに接続を明示的にクローズする。ライターは親プロセス単独だが（7章）、リーダーは別プロセスになりうるためである（MCPサーバによるログ参照、`GET /case/{case_id}/status`との突き合わせ）。rollback journalではリーダーが開いた読み取りトランザクションがコミット時の排他ロック取得を妨げ、追記がbest-effort規約により`W_OPERATION_LOG_WRITE_FAILED`へ落ちて監査証跡を欠損させる。接続のクローズは、4.7節のログ退避が`PRAGMA wal_checkpoint(TRUNCATE)`後の主ファイルのコピーだけで完結することの前提でもある。

DBはケース作成時（`create-case` / `POST /case`）にケースディレクトリと同時に生成し、最初のエントリを`case_create`とする（4.1節）。ケースディレクトリが存在してログDBが存在しない状態は正常系として扱わない。

### `operation_entries`テーブル

必須カラム:

| カラム名         | 型                  | 説明                                      |
| ---------------- | ------------------- | ----------------------------------------- |
| `id`             | INTEGER PRIMARY KEY | 行識別用サロゲートキー（自動採番）        |
| `timestamp`      | TEXT                | UTC時刻（ISO 8601）                       |
| `case_id`        | TEXT                | ケース識別子                              |
| `event_type`     | TEXT                | イベント種別                              |
| `result_status`  | TEXT                | 実行結果（`success`/`failed`/`rejected`） |
| `actor_username` | TEXT                | 操作主体のユーザー名                      |
| `actor_origin`   | TEXT                | 操作経路（3.6節`ActorOrigin`）            |
| `operation_id`   | TEXT                | API/CLI操作単位の相関ID                   |

任意カラム（推奨）: `actor_client`, `request_id`, `host_id`, `artifact_id`, `capability`, `runner`, `task_id`, `error_code`, `retryable`, `message`, `details`

`actor_username`・`actor_origin`・`actor_client`は3.6節`ActorInfo`の同名フィールドをフラットな列として保持したものである。`actor_origin`はCLI操作とMCP経由のエージェント操作を区別するために用いる。`actor_client`はMCPクライアント名等の自己申告値であり、検証しないため識別の根拠にはしない。

インデックス:

| インデックス名                       | カラム                 | 用途                       |
| ------------------------------------ | ---------------------- | -------------------------- |
| `idx_operation_entries_case_id_ts`   | `case_id`, `timestamp` | ケース単位での時刻順クエリ |
| `idx_operation_entries_operation_id` | `operation_id`         | 操作単位の相関検索         |

**一意制約は置かない。** 1つの`operation_id`が同じ`event_type`・`result_status`を複数回記録することは正常である。失敗を繰り返す削除は試行ごとに`case_delete: failed`を記録し、その各行が独立した事実にあたる。したがって重複を防ぐべき場面は書き込む側だけが知っており、その場合は条件付きの追記（4.7節）で表現する。

### enum規約（初版）

`event_type`の値集合は本節を正本とする（3.6節`OperationEventType`は本節を参照する）。

- `event_type`:
  - `operation_accepted`, `operation_aborted`, `case_create`, `case_run_start`, `case_run_complete`, `case_cancel`
  - `task_run_start`, `task_run_finish`
  - `host_add`, `host_delete`, `artifact_add`, `artifact_replace`, `artifact_delete`
  - `artifact_extract_start`, `artifact_extract`, `artifact_extract_prune`, `case_verify_start`, `case_verify`
  - `case_delete`, `run_lock_released`, `performance_slo_breach`
  - `scheduler_reconcile`, `runner_cleanup_orphan_sources`
  - `adhoc_analysis_start`, `adhoc_analysis_finish`
  - `adhoc_derivation_start`, `adhoc_derivation_finish`
  - `indicator_search_start`, `indicator_search_finish`
  - `adhoc_job_delete`
- `result_status`: `success`, `failed`, `rejected`
- `actor_origin`: `cli`, `api`, `mcp_stdio`, `mcp_http`（3.6節`ActorOrigin`）

条件付き必須ルール:

- `actor_username`・`actor_origin`はすべてのイベントで必須とする
- `event_type`が`task_run_start`または`task_run_finish`の場合は`task_id`・`host_id`・`artifact_id`・`capability`・`runner`を必須とする
- Runnerタスクの結末は`task_run_finish`1種で表し、`result_status`（完了は`success`、失敗は`failed`、実行対象外は`rejected`。実行して対象外と分かった`skipped`も`rejected`）と`error_code`で区別する。結末ごとに`event_type`を分けない（`case_run_complete`と同じ構成）。`_meta.json`により再実行を省略した場合も完了とみなし`success`とする
- `event_type`が`host_*`の場合は`host_id`、`artifact_*`の場合は`host_id`・`artifact_id`を必須とする
- **`operation_accepted`は、非同期実行を伴う操作（`run` / `reanalyze` / `extract` / `adhoc_analysis` / `adhoc_derivation` / `indicator_search`）が`operation_id`を呼び出し元へ返す前に必ず記録する。** `host_id`・`artifact_id`は受理時のスコープに従い、ケース全体なら双方null。この1件だけがbest-effort規約の例外であり、書き込めない場合は操作を受理しない（3.6節）。厳格に扱うのは`operation_id`をハンドルとして呼び出し元へ返す経路（`--background`・MCPの投入系）であり、`E_OPERATION_NOT_ACCEPTED`で失敗させてワーカーを起動しない。フォアグラウンド実行も同じ記録を残すが、ハンドルを返さないため他のイベントと同じくbest-effortとする（書けなければwarningを`case_warnings`へ集約して続行する）。操作の名前（`run` / `reanalyze` / `extract` / `adhoc_analysis` / `adhoc_derivation` / `indicator_search`）は`details.operation`へ記録する**この記録が`accepted_at`の永続的な出所である。** 受理時刻を`run.lock`だけに持たせると、ロックは完了時に消えるため、完了した操作の受理時刻を後から答えられない
- **キャンセルによって終了した実行の`case_run_complete`は`result_status=failed`とし、`error_code`に`E_CANCELED_BY_USER`を記録する。** 終端の種別を`event_type`で分けないため（上記）、キャンセルと通常の失敗を区別できる場所は`error_code`しかない。この区別が無いと、MCPの`get_operation_status`（`docs/mcp/07-tool-catalog.md`）は「中断できたのか失敗したのか」を答えられず、呼び出し側は自分が出した中断要求が効いたことを確認できない
- `artifact_extract`も同様に、キャンセルで終了した場合は`result_status=failed`と`E_CANCELED_BY_USER`を記録する
- `artifact_extract`の`details.stages`は、段階名から所要秒（ミリ秒まで）への対応で、走った順に並ぶ。成功・失敗のどちらの終了記録にも付け、失敗では失敗した段階までを持つ。段階の名前と意味は`docs/design/15-disk-image-extraction.md`「抽出元の検証」に従う
- `artifact_extract`の`details.reused_hashes`（`files`・`bytes`・`oldest_verified_at`）は、持ち越したファイルのハッシュを読まずに記録された検証から取ったときだけ付く（ADR-0255）
- **終了記録（`case_run_complete`・`artifact_extract`）は、ケース実行ロックの解放より前に書く。** 成功・失敗・キャンセルのいずれの経路でも同じとする。`operation_aborted`を予約の解除より前に書く規則と同じ理由による。ロックが解放された時点で終了記録が存在しなければ、読み手は「実行が終わったのに記録が無い」状態と「記録が少し遅れている」状態を区別できず、`get_operation_status`は前者を`indeterminate`として確定させるしかない。追記の失敗はbest-effortのままとし、失敗してもロックは必ず解放する。失敗の警告を`case_warnings`へ集約する処理が失敗した場合も同じで、操作の結果（成功・失敗とその`E_`コード）を置き換えない。ロックを取得した操作の終了記録を、解放の後に書き直すことはしない
- **`artifact_extract_start`は、`extract`が実行の開始を表す記録であり、`case_run_start`に当たる。** ケース実行ロックを取得した後、抽出本体の前に1件記録する。`result_status=success`、`host_id`・`artifact_id`は必須、記録はbest-effortとし、書けなくても抽出は続行する（失敗は他のイベントと同じく`case_warnings`へ集約する。集約自体に失敗しても抽出は続行する）。ロック取得より前には書かない。ロックを取得していない実行が「開始した」と記録されると、`get_operation_status`は予約を引き継げなかった操作を開始済みと読む（`docs/mcp/07-tool-catalog.md`「状態の導出」）
- **`operation_aborted`は、受理した操作が開始記録を残さずに終わったことを表す終端イベントとする。** `result_status=failed`とし、`error_code`に終わり方の分類を記録する。記録する者はケース実行ロックの**予約を解除する側**であり、解除の前に追記する（7章「バックグラウンド実行」）。ワーカーの生成失敗・ワーカーのロック取得前の失敗・引き継ぎも解除もせず終了したプロセスの予約回収の3経路がこれにあたる。記録を解除より先に置くのは、逆順で中断した場合に予約も終端記録も無い状態が残り、受理された操作の結末が永久に不明になるためである。この1件はbest-effort規約の例外ではなく、`retryable`は`false`とする。フォアグラウンド実行が引き継ぎ前に失敗した場合も同じ規則で記録し、`error_code`は送出された失敗の`E_`コードとする（コードを持たない失敗は`E_INTERNAL`）。追記に失敗した場合はMCPの`get_operation_status`が`indeterminate`を返す（`docs/mcp/07-tool-catalog.md`「状態の導出」）

- **`adhoc_analysis_start` / `adhoc_analysis_finish`は、Volatilityのアドホックジョブの開始と終了を表す。** `host_id`・`artifact_id`を必須とし、記録する者はワーカーである。開始はジョブロックを取った後、終了はジョブロックを外す前に書く（ケース実行ロックに対する`case_run_start`・`case_run_complete`と同じ順序）。終了の`result_status`は完了が`success`、それ以外が`failed`で、キャンセルは`E_CANCELED_BY_USER`（外部ツールの実行中なら`E_CANCELED_DURING_TOOL_RUN`）、タイムアウトは`E_ADHOC_TIMEOUT`を`error_code`とする。`details`に`tool`・`tool_version`・`input_sha256`・`result_count`・`truncated`を記録する。いずれもbest-effortとし、ジョブの受理前の失敗は`operation_aborted`で記録する（受理した側がワーカーの生成失敗・ロック取得前の終了を観測した場合）
- **`adhoc_derivation_start` / `adhoc_derivation_finish`は、ダンプのジョブの開始と終了を表す。** `adhoc_analysis_start` / `adhoc_analysis_finish`と同じ規則による。上限超過は`E_ADHOC_DUMP_TOO_LARGE`、出力の形の不正は`E_ADHOC_DUMP_OUTPUT_INVALID`、1つも書き出せなかった場合は`E_ADHOC_DUMP_NOTHING_WRITTEN`を`error_code`とする。一部を書き出せずに登録した場合は`result_status=success`のまま`details.dump_failures`を記録し、`get_operation_status`がそこから`W_ADHOC_DUMP_PARTIAL`を導出する。`details`に`tool`・`tool_version`・`input_sha256`・`dump_artifact_id`（登録しなければnull）・`file_count`・`total_bytes`・`dump_failures`（書き出せなかった対象。`docs/mcp/06-evidence-access.md`「書き出せなかった対象」。無ければnull）と、13.1節の採番の記録（採番値・衝突回数・最終決定値）を記録する。`host_id`・`artifact_id`は抽出元の`memory_dir`とする
- **`indicator_search_start` / `indicator_search_finish`は、IOCの一括検索の開始と終了を表す。** `adhoc_analysis_start` / `adhoc_analysis_finish`と同じ規則によるが、`host_id`・`artifact_id`はnullである。`details`に`tool_version`・値の件数・`result_count`・`truncated`を記録し、値は記録しない
- ジョブのキャンセル要求は`case_cancel`で記録する。`host_id`・`artifact_id`はジョブのもので、受理記録（`operation_accepted`）の値とする。取り消し要求を作る前の状態の確認で読む。`job.json`はジョブの終了と削除で、要求の直後にも消えうるためである

### スキーマ追随規約

`CREATE TABLE IF NOT EXISTS`は既存テーブルに対して何もしないため、カラム追加前に作成されたログDBは旧定義のまま残り、以降の`INSERT`が存在しないカラムを指定して失敗する。best-effort規約により失敗はwarning化されるため、**当該ケースの監査証跡が以後まったく記録されない状態が静かに続く**。これを防ぐため、追記前に実カラムと上表の宣言を照合し、差分を解消する。

- 不足カラムは`ALTER TABLE ... ADD COLUMN`で追加する。インデックスも同様に不足分を作成する
- 追加カラムは**常にNULL許容とし、既定値を与えない**。SQLiteは既定値なしの`NOT NULL`カラムを追加できないという制約に加え、監査ログでは既定値の補完自体が禁止される。カラム導入前に記録された行に`actor_origin: cli`を書き込むことは、実際には不明な操作経路を「CLI経由と判明している」と記録することになる。NULLは「当該カラム導入前の記録」を意味する正しい値である
- `actor_origin`の`NOT NULL`制約は、追随されたDBではテーブルではなく`_validate_event()`が担保する（SQL実行前に空値・未知値を拒否する）
- **テーブルの再作成・行の書き換え・カラムの削除は行わない。** 8章「スキーマ変更時のテーブル再作成」が`normalized.sqlite`で採る破棄・再構築は、各実行が`raw/`から全行を再生成できることを根拠とする。操作ログは何からも再生成できないため同じ手段を採れない
- 宣言に存在しないカラムがテーブル側にある場合（改名前の旧カラム等）はそのまま残す。追随機構が扱えるのはカラム追加のみであり、改名・型変更・削除は本規約の対象外とする

決定の経緯と却下した代替案はADR-0010を参照。

### ログ保全規約

- append-only運用を原則とし、既存行の更新・削除を禁止する。スキーマ追随（前節）も追加のみとし、この原則の例外を設けない
- 監査ログ（`audit.log.jsonl`）およびハッシュチェーン（`prev_hash`/`entry_hash`）は採用しない
- ケース削除時は監査アーカイブ領域`/cases/_audit_archive/<case_id>/<timestamp>-<operation_id>/`へ退避し、ケースディレクトリ削除後も参照可能とする。世代名に削除の`operation_id`を含めるのは、同一`case_id`を同じ秒に削除し直したときに前世代を上書きしないためである（4.7節）。`_audit_archive`は`case_id`として使用できない予約語とする（4.1節）
- 本規約はケース単位の`operations_log.sqlite`に適用し、MCPサーバーログは別系統で管理する
- MCPの参照操作は`access_log.sqlite`（3.7節）へ分離して記録する。append-only運用とケース削除時のアーカイブ退避は同一の扱いとし、ハッシュチェーンは同様に採用しない

### `access_log.sqlite`

3.7節の`AccessLogEntry`を`access_entries`テーブルへフラットに保存する。`actor`は`actor_username` / `actor_origin` / `actor_client`の3列とし（`operation_entries`と同じ）、`args`はJSON文字列、`id`は行識別用のサロゲートキーとする。インデックスは`(case_id, timestamp)`と`(event_type, timestamp)`。`journal_mode=WAL`・`busy_timeout`・書き込みごとの接続クローズ・追加的スキーマ整合（ADR-0010）は`operations_log.sqlite`と同一である。一意制約は置かない。

### best-effort規約

`operations_log.sqlite`への追記は状態変更操作の成功条件に含めない（7章）。`task_run_start` / `task_run_finish`は、対応する`TaskResult`と同一`operation_id`で追跡できるようにする。
