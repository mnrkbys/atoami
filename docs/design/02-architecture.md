# 2. アーキテクチャ

## 2.1 全体構成

```text
エントリーポイント（CLI / API / Watcher）
    ↓
Case Manager        ← 入力（CLIオプション / APIリクエスト / case.request.yaml）を受理し、
                      検証（OS厳格検証、パス実在/種別検証、重複チェック）のうえcanonical case.yamlを生成・保存。
                      ケース・ホスト・アーティファクトの追加・削除・差し替えを担う
    ↓
Extract Stage       ← disk_imageのみを対象とする独立ステージ（15章）。コンテナを開いてextracted/へ
                      アーティファクトファイルをmaterializeし、派生アーティファクトとしてcase.yamlへ登録する
    ↓
Capability Resolver ← ArtifactType × OS → Capability → Runner[] をconfig.yamlで解決（6章）
    ↓
Job Scheduler       ← タスクごとに専用の子プロセスを起動して並列実行。差分実行・強制再解析をサポート（7章）
    ↓
Tool Runners        ← 各ツールを実行し、raw出力保存 + normalized.sqlite生成（8章）。
                      disk_imageは受理せず、extractが展開済みの派生アーティファクトのみを扱う
    ↓
Results Store       ← Artifact単位のディレクトリツリーに永続化（source of truth。9章）
    ↓
MCP Server          ← MCPプロトコル（JSON-RPC 2.0）でツールを公開。Capability集約ビュー・証拠ファイル参照
                       に加え、解析/抽出の起動（不可逆・破壊的でない操作のみ）を提供（docs/mcp/）
```

Case ManagerのOS推定は補助提案に限定し、canonical case.yamlへの確定値は必ず明示入力を使用する。

`Extract Stage`は`extract`コマンドで明示的に実行する独立ステージであり、`run`の内部処理ではない。`disk_image`を含まないケースではこのステージを経由しない。

## 2.2 プロジェクト構成

```text
atoami/
├── VERSION                          # プロダクトversionの正本（CalVer。11.1節）
├── pyproject.toml
├── config/
│   ├── config.yaml                  # Capability→Runnerマッピング・extract設定（5章）
│   ├── mcp.yaml                     # MCPサーバ設定・intent解決タグ（5章）
│   ├── yara-rules/                  # 運用者のYARAの規則の置き場所（管理しない。同梱は sample.yar だけ。5章「YARAの規則の置き場所」）
│   ├── tools.yaml                   # 外部ツール実行パス（tools.*）。setup-toolsが環境ごとに作る（リポジトリでは管理しない）
│   ├── setup-tools.yaml             # setup-toolsの配布元設定
│   ├── setup-tools.lock.yaml        # setup-toolsが導入する版・URL・SHA-256の固定（`setup-tools pin`が生成。EZ Toolsの`<Tool>.zip`はURLのみで、署名で検証する）
│   └── extract_profiles/*.yaml      # ディスクイメージ抽出プロファイル（15.4節）
├── atoami/
│   ├── vocabulary.py                # ArtifactType/HostOS/Capability enum（3.1節・3.2節・3.2.1節）
│   ├── config.py                    # 設定読み込み・検証（語彙はvocabulary.pyを参照する）
│   ├── version.py                   # VERSIONファイルの読み出し
│   ├── atomic_io.py                 # atomic writeヘルパー（coreの外に置き、runners/extractからの循環依存を避ける）
│   ├── cli/                         # CLI（argparse）
│   │   ├── __main__.py              # エントリポイント
│   │   ├── _parser.py               # パーサ定義（全サブコマンド）
│   │   ├── _common.py               # サブコマンド共通処理
│   │   ├── background.py            # --background のワーカ起動と予約引き継ぎ（7章）
│   │   ├── case_commands.py         # create-case / status / delete-case 等
│   │   ├── case_run.py              # run / reanalyze 共通のケース実行
│   │   ├── status_view.py           # status の表示整形（11章「status表示仕様」）
│   │   ├── host_commands.py         # add-host / delete-host
│   │   ├── adhoc_job_commands.py    # delete-adhoc-job（アドホックジョブのジョブディレクトリの削除。7章「アドホックジョブ」）
│   │   ├── artifact_commands.py     # add-artifact / delete-artifact / replace-artifact
│   │   ├── run_command.py           # run / cancel
│   │   ├── reanalyze_command.py     # reanalyze
│   │   ├── extract_command.py       # extractの引数解釈・操作の予約・失敗の記録・表示
│   │   ├── extract_report.py        # extractのdry-run応答・監査記録・標準出力・--list-adhoc
│   │   ├── prune_command.py         # prune-extracted
│   │   ├── setup_command.py         # setup-tools
│   │   ├── mcp_command.py           # mcp（トランスポートの選択とHTTPバインドの検証。サーバ本体は`mcp/`）。MCP SDKとuvicornを他のコマンドが負担しないよう、`cli/__init__.py`は`mcp`の選択時にだけこのモジュールを読み込む
│   │   └── validate_command.py      # validate-config
│   ├── core/
│   │   ├── case.py                  # Pydanticモデル: CaseManifest / HostEntry / ArtifactEntry（3章）
│   │   ├── resolver.py              # Capability Resolver（6章）
│   │   ├── scheduler.py             # タスク実行オーケストレーション（7章）
│   │   ├── meta.py                  # `normalized.sqlite`のファイル名と`_meta.json`の読み取り（9章「_meta.jsonスキーマ」）。MCPの読み取りがSchedulerをimportしないよう、`scheduler.py`の下位（葉）モジュールとする
│   │   ├── run_lock.py              # ケース単位の排他ロック・バックグラウンド実行の予約（7章）
│   │   ├── operation_control.py     # 実行中操作へのキャンセル伝達（7章「検出経路」）
│   │   ├── failure.py               # Runner例外からerror_code/retryableを導出（14.2節）
│   │   ├── store.py                 # status.json永続化・CaseStatus集約（3.5節・9章）
│   │   ├── integrity.py             # ツリーハッシュの定義とファイル単位の整合性表（3.3節）。`core/case.py`の下位（葉）モジュール
│   │   ├── manifest_lock.py         # ケース定義の書き込みロック`manifest.lock`（7章「ケース定義の書き込みロック」）。`core/case.py`の下位（葉）モジュール
│   │   ├── host_values.py           # ホスト共通の値の構築と`_host_values.json`の書き込み（SOFTWAREハイブをyarpで読む。7章「ホスト共通の値の構築」）
│   │   ├── orphan_cleanup.py        # 設定から外れたSourceの行の削除（8章「Runner構成変更時のクリーンアップ規約」）
│   │   ├── adhoc_jobs.py            # アドホックジョブのディレクトリ・ロック・状態・削除（7章「アドホックジョブ」）
│   │   ├── adhoc_cancel.py          # 実行中のアドホックジョブへの中断要求（`cancel_analysis`とCLIの`cancel --operation-id`で共有。7章「アドホックジョブのキャンセル」）
│   │   ├── adhoc_launch.py          # アドホックジョブのワーカーの起動と開始の監視、開始しなかったジョブの放棄（`docs/mcp/06-evidence-access.md`「受理の条件」）
│   │   ├── child_lifetime.py        # タスクの子プロセスを親の寿命に結び付ける。ジョブオブジェクトの定義は`runners/tool_exec.py`と共有する（7章「並列化の方針」、ADR-0280）
│   │   ├── spawn.py                 # バックグラウンドのワーカーを起動する側の共通部: 操作IDの採番と、コンソールからの切り離し（7章「ワーカーの生存境界」）
│   │   ├── secrets_file.py          # `run --secrets`・`reanalyze --secrets`の秘密ファイルの読み込み（ADR-0120）
│   │   ├── browser_decryption.py    # ブラウザ復号素材の構築（7章「ブラウザ復号素材の構築」）
│   │   ├── windows_dpapi.py         # `windows_dpapi_dir`からのDPAPIのマスターキー・Chromiumの鍵の導出（ADR-0120）
│   │   ├── firefox_nss.py           # Firefoxの`key4.db`の鍵の導出とNSSの値の復号（ADR-0120）
│   │   ├── dump_promotion.py        # 派生のジョブの出力を`derived_files`として昇格する（ロックの内側の読み直し・採番・移動・登録。`docs/mcp/06-evidence-access.md`「昇格」）
│   │   └── operation_log.py         # operations_log.sqlite（3.6節）
│   ├── extract/
│   │   ├── image_source.py          # ImageSource（dissectバックエンド）・VolumeRef・FileRef（15.2節）
│   │   ├── profile.py               # 抽出プロファイルの読み込み・検証（15.4節）
│   │   ├── extractor.py             # コピー型/生成型ターゲットのmaterialize
│   │   ├── unallocated.py           # 生成型ターゲット`unallocated_strings`: `$Bitmap`の未使用区間・pstringsへの区間の表と入力・TSVの検証（15.4節「未確保領域の文字列」）
│   │   ├── request.py               # 抽出要求の検証とad-hocパターン演算（15.9節）
│   │   ├── reconcile.py             # マニフェスト/case.yaml定義/実体の整合とno-op判定（15.9節・15.10節）
│   │   ├── publication.py           # extractの公開機構（staging→backup→入れ替え・復旧）と抽出マニフェストの書き出し
│   │   └── manifest.py              # extract_manifest.jsonの生成・読み込み（15.6節）
│   ├── mcp/                         # MCPサーバ（docs/mcp/）。起動口は`cli/mcp_command.py`。`mcp/`は`cli/`のコマンド実装とケース識別子・操作者名の規則（`core/`）を使い、`cli/`のパッケージ初期化は`mcp/`を読み込まない（依存の向きは`mcp/`→`cli/`のみ。どのモジュールを最初に読み込んでも循環しない）
│   │   ├── server.py                # ツール列挙・呼び出しの振り分け・結果表現（structuredContentとTextContent）
│   │   ├── tools.py                 # ToolSpec・ツール一覧の順序・入力検証の境界（`docs/mcp/03-error-model.md`）
│   │   ├── context.py               # 起動時の設定読み込みと検証（V1〜V3・V5・V6。11.4節）
│   │   ├── errors.py                # エラー語彙とToolFailure（`docs/mcp/03-error-model.md`）
│   │   ├── paging.py                # 不透明カーソルの符号化と位置指定
│   │   ├── catalog.py               # case.yamlの読み取り（ケース集合・ホスト・アーティファクトの目録）
│   │   ├── query_records.py         # query_records（検証・読み取り区間の観測・結果形状・監査記録の内容）
│   │   ├── query_by_intent.py       # query_by_intent（intent解決と、Capabilityを先頭キーにした横断取得）
│   │   ├── summarize_records.py     # summarize_records（ストアごとのGROUP BYと併合、グループ数の上限）
│   │   ├── record_sql.py            # ストアごとのSQL・keyset述語・整列併合（ADR-0025）
│   │   ├── read_scope.py            # 書き込みスコープの観測と参加ストアの世代指紋（`docs/mcp/02-query-contract.md`）
│   │   ├── access_log.py            # access_log.sqlite（3.7節）
│   │   ├── evidence_text.py         # テキスト/バイナリ判定・取得範囲の切り下げ（`docs/mcp/06-evidence-access.md`）
│   │   ├── evidence_target.py       # 証拠の対象解決・パス規約・閉包・完全性検証
│   │   ├── evidence_common.py       # 証拠参照ツール共通の提供可否ガードとaccess_log記録の組み立て
│   │   ├── evidence_files.py        # list_evidence_files
│   │   ├── evidence_dump.py         # `derived_files`のダンプのマニフェストの読み取りと、list_evidence_filesが返す`dump`（`docs/mcp/06-evidence-access.md`「ダンプ由来」）
│   │   ├── evidence_read.py         # read_evidence_file
│   │   ├── search_strings.py        # search_strings（対象の解決・ファイルごとの読み方・ページング・期限。照合はripgrep。`docs/mcp/06-evidence-access.md`）
│   │   ├── search_text.py           # テキストのファイルの行の位置（行頭・行番号・前後の行）とripgrepの出力の読み取り。`search_strings`が使う（`docs/mcp/06-evidence-access.md`「テキストのファイル」）
│   │   ├── search_binary.py         # バイナリの直接走査: リテラルのバイト列（UTF-8・UTF-16LE・CP932）の組み立てと、一致の前後のテキストの復号（同「バイナリの直接走査」）
│   │   ├── adhoc_registry.py        # query_registry_adhoc（RECmdをハイブごとに起動する。ADR-0040）
│   │   ├── adhoc_tools.py           # list_adhoc_tools（カタログの宣言と設定から、ツールの可否・入力・選択肢を返す。ADR-0171）
│   │   ├── adhoc_catalog.py         # アドホックジョブのツールカタログ（ツール名・ジョブの種類・対象・引数・実行条件・上限の宣言。ADR-0164）
│   │   ├── adhoc_memory.py          # start_adhoc_analysis（アドホックジョブの受理。ADR-0084・ADR-0164）
│   │   ├── adhoc_result.py          # get_adhoc_result / list_adhoc_jobs（アドホックジョブの結果と一覧）
│   │   ├── adhoc_derivation.py      # start_adhoc_derivation（派生のジョブの受理。Volatilityのダンプと`carve.range`。受理の共通部は`adhoc_memory.py`。ADR-0092・ADR-0168）
│   │   ├── discovery.py             # list_cases / list_hosts / list_artifacts / list_capabilities / list_intents
│   │   ├── case_status.py           # get_case_status（status.jsonの集約。content_trust付き）
│   │   ├── operation_status.py      # get_operation_status（操作ログとケース実行ロックからの状態導出。`docs/mcp/07-tool-catalog.md`「状態の導出」）
│   │   ├── operations.py            # start_analysis / start_extraction / cancel_analysis（CLIの`--background`経路を呼ぶ。サーバは操作ログの独自ライタにならない）
│   │   ├── envelopes.py             # 結果エンベロープ部品（`docs/mcp/07-tool-catalog.md`）
│   │   └── query_profile.py         # Capabilityクエリプロファイル（`docs/mcp/08-capability-query-profile.md`）
│   ├── indicators/                  # IOCの一括検索（`docs/mcp/06-evidence-access.md`「IOCの一括検索」、ADR-0282）
│   ├── report/                      # 保存した調査記録の報告をHTMLへ書き出す（`export-report`、ADR-0313）
│   ├── runners/
│   │   ├── base.py                  # BaseRunner / ChildTableRunner（RunContext.partitionに基づく_partition付与を含む）
│   │   ├── common.py                # Runner共通のdatetimeユーティリティ
│   │   ├── capability_spec.py       # 1つのCapabilityの宣言（CapabilitySpec。物理スキーマ・時刻軸・MCPの読み取り。ADR-0141）
│   │   ├── capabilities.py          # 全Capabilityの宣言の集合（8章「Capability追加時の読み取り側実装ポイント」）
│   │   ├── catalog_specs.py         # カタログ（Memory・SRUM・ブラウザ・UAL・Amcache）から作る宣言
│   │   ├── schema.py                # 宣言の集合から作るスキーマ・プロファイルの表（読み取り専用のビュー）
│   │   ├── child_table.py           # パターンB（親子テーブル）の物理配置（10章「パターンB」）
│   │   ├── source_files.py          # ツールが出したパスをアーティファクト内の相対パスへ直す（10章「共通規約」、ADR-0134）
│   │   ├── ez_tools.py              # ディレクトリを走査するEZ Tools（LECmd・JLECmd・RECmd）のRunnerの共通部
│   │   ├── regional_format.py       # EZ Toolsを起動するときの日付の書式と、Windowsの暦の確認（ADR-0033）
│   │   ├── file_lock.py             # ファイルによるプロセス間の排他ロック（保持者の終了でOSが解放する）
│   │   ├── tool_exec.py             # 外部ツール起動・プロセス木の停止（7章「キャンセル完了条件」）
│   │   ├── evtx/
│   │   │   ├── common.py            # EvtxRunner（両Runnerの共通基底）
│   │   │   ├── dimensions.py        # (channel, event_id)別の正規化ディメンション（10章）
│   │   │   ├── hayabusa.py          # HayabusaRunner
│   │   │   └── evtx_dump.py         # EvtxDumpRunner
│   │   ├── registry/
│   │   │   ├── recmd.py             # RECmdRunner
│   │   │   ├── amcache_parser.py    # AmcacheParserRunner
│   │   │   ├── amcache_catalog.py   # Amcacheの各CapabilityがAmcacheParserのCSVから格納する列（10.3節、ADR-0135）
│   │   │   ├── hive_state.py        # ツールへ渡すハイブを解析できるかの判定（ADR-0015）
│   │   │   ├── clsid_names.py       # CLSIDの名前の規則（ホスト共通の値・ShellBagRunner・参照表の生成で共通。10章「CLSIDの名前」）
│   │   │   ├── shell_folder_names/  # ShellBagRunnerの参照表`names.json`・手書きの`manual.json`と、`names.json`を作る`generate.py`（保守用。10.5節「GUIDの名前」）
│   │   │   └── shellbags.py         # ShellBagRunner（yarp・libfwsiでハイブを読む。外部ツールを使わない）
│   │   ├── wmi/
│   │   │   ├── _cim_reader.py       # CIMリポジトリの読み取り
│   │   │   ├── dissect_cim.py       # wmi_subscriptions
│   │   │   └── ccm_rua.py           # ccm_recently_used_apps
│   │   ├── recycle_bin/recycle_bin.py  # $I・INFO2の読み取りとRecycleBinRunner（外部ツールを使わない）
│   │   ├── appcompat/recentfilecache.py  # RecentFileCache.bcfの読み取りとRecentFileCacheRunner（外部ツールを使わない）
│   │   ├── srum/srum.py  # SRUDB.datの読み取りとSrumRunner・SrumChildTableRunner（外部ツールを使わない）。catalog.yamlがテーブルカタログ
│   │   ├── ual/ual.py    # UALの.mdbの読み取りとUalRunner・UalChildTableRunner（外部ツールを使わない）
│   │   ├── browser/browser.py  # ブラウザのSQLite・JSONの読み取りとBrowserRunner・BrowserChildTableRunner（外部ツールを使わない）。catalog.yamlがカタログ
│   │   ├── ese.py        # ESEのデータベースを開き、状態を確かめ、行を読む（SRUM・UALで共通）
│   │   ├── ese_replay/   # dirtyなESEのデータベースのコピーへトランザクションログを適用する（8章。外部ツールを使わない）
│   │   ├── memory/
│   │   │   ├── inputs.py            # memory_dir内の構成ファイル解決（3.1.2節）
│   │   │   ├── volatility.py        # VolatilityRunner（全Memory系Capability。主イメージ解決・ウォームアップ・プラグイン実行）
│   │   │   ├── convert.py           # typedjsonlの出力をレコードへ変換（10.1節の規則・見出し行の照合）
│   │   │   ├── adhoc.py             # アドホック実行の許可リスト・argv・行の変換（`start_adhoc_analysis`と`start_adhoc_derivation`で共有）
│   │   │   ├── adhoc_worker.py      # アドホックジョブのワーカー（別プロセス）。ロック・開始・終了の記録は全ジョブ共通で、本体はVolatilityの解析・ダンプ・ファイルを対象にする解析・ファイルの範囲の切り出しの4つ
│   │   │   ├── dump_job.py          # ダンプのジョブの実行（出力の上限の監視・出力の形の検査・ダンプのマニフェスト）
│   │   │   ├── unsupported.py       # Volatilityが対応していないプラグインと失敗の区別（8章「対応していないプラグイン」）
│   │   │   ├── memprocfs.py         # MemProcFSRunner（全MemProcFS系Capability。フォレンジックモードの共有と、CSVの変換。8章）
│   │   │   ├── memprocfs_regions.py # memprocfs.vad_dump・memprocfs.pe_headersの引数・列・駆動スクリプトのargvと出力の変換（ADR-0218）
│   │   │   ├── memprocfs_driver/    # memprocfsのvenv内で動く（本体を読み込まない）
│   │   │   │   └── driver.py        # memprocfsのvenvのPythonで動く駆動スクリプト（フォレンジックモードのCSVの写し、memprocfs.yaraの走査、memprocfs.string_ownerのPFNの引き、memprocfs.vad_dump・memprocfs.pe_headersの領域の読み）
│   │   │   ├── tool_shared/         # 道具のvenvで動くコードがパスで読む、どの道具にも属さないモジュール
│   │   │   │   └── pe_parse.py      # PEのヘッダーの判定と置かれ方の判定（純粋な関数。pe_headers.pyと駆動スクリプトがパスで読む。ADR-0218）
│   │   │   ├── memprocfs_catalog.yaml # 手書き。CSVごとのCapability・列・型（10.12節）
│   │   │   ├── catalog/             # プラグインカタログ（10.1節）
│   │   │   │   ├── capabilities.yaml  # 手書き。Capabilityとプラグイン
│   │   │   │   ├── columns.json     # 生成。プラグインが宣言する列
│   │   │   │   ├── model.py         # カタログの読み込み・検証・列の変換規則
│   │   │   │   └── generate.py      # columns.jsonの生成（保守用）
│   │   │   └── volatility_plugins/  # Volatilityへ-pで渡す（Volatility環境内で動く）
│   │   │       ├── typedjsonl.py    # レンダラ
│   │   │       ├── paging_files.py  # ページファイルの表を読むプラグイン
│   │   │       ├── string_mappings.py  # 文字列のファイル上のオフセットを、そのページを張るすべての物理アドレス・プロセスへ引くプラグイン（アドホック実行用。MemProcFS版の代替）
│   │   │       └── pe_headers.py    # プロセスのメモリ領域にあるPEのヘッダーを探し、置かれ方を判定するプラグイン（アドホック実行用。ADR-0166）
│   │   ├── files/                   # 1つのファイルを対象にするアドホックジョブのツール（docs/mcp/06「ファイルを対象にする解析」。ADR-0167）
│   │   │   ├── yara_x.py            # `yara_x.scan`の引数表・`include`の拒否・`yr`のargv・ndjsonから行への変換（純粋な部分）
│   │   │   ├── yara_rule_sets.py    # `yara_x.scan`の`rule_set`の名前から規則のファイルへの解決とそのsha256、ディレクトリの走査の対象の列挙（純粋な部分。ADR-0170）
│   │   │   ├── pe_info.py           # `yara_x.pe_*`の列の宣言と、`yr dump`の出力から各表の行への変換（純粋な部分。ADR-0169）
│   │   │   ├── die.py               # `die.scan`・`die.entropy`の列の宣言・`diec`のargv・出力から行への変換（同上）
│   │   │   ├── capa.py              # `capa.scan`の引数表・列の宣言・`capa`のargv・出力から行への変換（同上）
│   │   │   ├── floss.py             # `floss.strings`の引数表・列の宣言・`floss`のargv・出力から行への変換（同上）
│   │   │   ├── evtx.py              # `evtx_dump.records`の列の宣言・`evtx_dump`のargv・出力から行への変換・チャンクの走査と`coverage`（同上。ADR-0185）
│   │   │   ├── prefetch.py          # `prefetch.*`の列の宣言と、自前のパーサの結果から各表の行への変換（同上。外部ツールを起動しない）
│   │   │   └── file_job.py          # ジョブの本体（ファイルの完全性の検証・`yr compile`と`yr scan`の実行・行の保存）。ワーカーが呼ぶ
│   │   ├── strings/
│   │   │   ├── pstrings.py          # PstringsRunner（binary_strings。pstringsのTSVを検証し、ファイルごとの行を書く。10.10節）
│   │   │   └── tsv.py               # TSVの形の検証と、オフセットの二分探索・行の読み取り（Runnerと`search_strings`が共有する）
│   │   ├── prefetch/
│   │   │   ├── _full_path.py        # 実行ファイルのフルパスの決定（10章）
│   │   │   ├── _scca_reader.py      # .pfの読み取り（ctypesの構造体とMAM展開。読めた範囲を保持）
│   │   │   └── scca.py              # SccaPrefetchRunner（外部ツールを使わない）
│   │   ├── lnk/lecmd.py             # LECmdRunner
│   │   ├── jumplist/jlecmd.py       # JLECmdRunner
│   │   ├── juntei/                  # Junteiで読むRunner（タスクの定義ほか。10章10.13・10.16・10.17・10.19・10.21・10.22節）
│   │   ├── bits/                    # BITSのキューを読むBitsJobsRunner（10.15節）
│   │   ├── onedrive/                # OneDriveの同期データベースと動作ログを読むRunner（10.14節）
│   │   ├── office/                  # OfficeのVBAを読むOfficeVbaRunner（10.18節）
│   │   ├── notifications/           # Windowsの通知のデータベースを読むRunner（10.20節）
│   │   └── disk/
│   │       ├── ntfs_files.py        # ntfs_metadata_dir内の構成ファイル解決（3.1.1節）
│   │       ├── mftecmd.py           # MFTECmdRunner
│   │       ├── sds.py               # $Secure:$SDSの読み取りとSdsDescriptorRunner / SdsAceRunner（外部ツールを使わない）
│   │       ├── mft_reader.py        # $MFTの最小限の読み取り（FILEレコード・$FILE_NAME・使用中フラグ。外部ツールを使わない）
│   │       ├── usn_record.py        # USNレコード（V2/V3）のデコードと、収集した$Jの読み取り
│   │       ├── usn_journal.py       # USNレコードのフラグの語彙・usn_journalの行とUsnJournalRunner（外部ツールを使わない）
│   │       ├── ntfs_logfile/        # NTFSの$LogFileの読み取り（外部ツールを使わない。10.6節）
│   │       │   ├── lfs.py           # LFSのページ・ログレコード（版判定・fixup・ページまたぎ・循環）
│   │       │   ├── records.py       # Open Attribute Table・対象ファイルとシーケンス番号の決定
│   │       │   ├── layout.py        # FILEレコードの写しからの配置の復元（0x05/0x06の当てはめ）
│   │       │   ├── events.py        # トランザクションからのイベント組み立てと時刻の推定
│   │       │   ├── usn.py           # redoに含まれるUSNレコードの取り出し（デコードはusn_record.py）
│   │       │   └── runners.py       # LogFileRecordsRunner / LogFileEventsRunner / LogFileUsnRunner
│   │       ├── boot_sector.py       # $Bootのクラスタジオメトリ・ボリュームシリアル（10.6節）
│   │       ├── usn_rewind.py        # $UsnJrnl:$Jの逆走による削除済み親パス復元（10章）
│   │       └── bodyfile_timeline.py # BodyfileTimelineRunner
│   └── tool_setup/                  # setup-toolsによる外部ツール取得・配置
│       ├── orchestrator.py
│       ├── settings.py
│       ├── base.py
│       ├── _download.py             # 配布物のダウンロード・展開
│       ├── signature.py             # EZ Toolsの実行ファイルのAuthenticode署名検証（signify。5章「EZ Toolsの署名検証」）
│       ├── trust/                   # 署名検証が信頼するルート証明書（パッケージデータ、PEM 2枚）
│       └── handlers/                # hayabusa / eztools / evtx_dump / volatility3 / memprocfs
└── tests/
```

### 未実装モジュール

設計上定義済みで実装が存在しないものを次に示す。上の構成図には現に存在するモジュールのみを載せ、実装時にここから移す。CLIサブコマンド単位の実装状態は11.1節「コマンド一覧と実装状態」を正本とする。

| 予定モジュール                | 内容                                                             | 参照                         |
| ----------------------------- | ---------------------------------------------------------------- | ---------------------------- |
| `server.py`                   | FastAPI（ケース管理API）                                         | 11.2節                       |
| `watcher.py`                  | watchdogによるディレクトリ監視。実装は見合わせ中                 | 11.3節・12章                 |
| `runners/memory/`のmquire     | MquireRunner。対応するCapabilityは未定義                         | `docs/mcp/05-open-issues.md` |

`mcp/`パッケージは実在し、`mcp/query_profile.py`がCapabilityクエリプロファイルの実行時宣言を保持する（`docs/mcp/08-capability-query-profile.md`）。プロファイルを設計書だけに置くとwheelへ含まれず、インストール済み配布物から到達できないためである。サーバ骨格・2つのトランスポート（stdio / Streamable HTTP）は実装済みで、`tools/list`は`TOOL_ORDER`（`atoami/mcp/tools.py`）が宣言する全ツールを`docs/mcp/07-tool-catalog.md`の表の順に返す。ツールが揃うまで「未実装を受理したように見せない」ためにパーサーへ登録しなかった`mcp`（11.1節）は、揃った時点で`cli/mcp_command.py`が登録する。

batch系4コマンド（`add-host-batch` / `delete-host-batch` / `add-artifact-batch` / `delete-artifact-batch`）は`host_commands.py`・`artifact_commands.py`へ追加する予定であり、新規モジュールを要さない（12章「CLI/APIの未着手機能」）。世代間ハードリンク共有は`extract/extractor.py`へ追加する予定であり、同様に新規モジュールを要さない（12章「extractステージの未実装機能」）。
