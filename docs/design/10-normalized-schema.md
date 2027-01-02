# 10. normalized.sqliteスキーマ

## recordsテーブル共通フィールド（全Capabilityのレコードが必ず持つ）

| カラム名       | 型   | 説明                                   |
| -------------- | ---- | -------------------------------------- |
| `_source`      | TEXT | 生成したRunner完全修飾名（provenance） |
| `_artifact_id` | TEXT | 元アーティファクトのID                 |
| `_host_id`     | TEXT | 対象ホストID                           |
| `action`       | TEXT | イベントの種類（null許容）             |

`_source`により、複数Runnerの補完結果をマージした場合でもレコード単位でprovenanceを追跡できる。

`action`はタイムラインイベントの種類（EXECUTE / CREATE / MODIFY / ACCESS / CHANGE / DELETE / RENAME）を記録する。状態を表すイベントや、同様の内容を表す別カラム（Hayabusaの`RuleTitle`、イベントID、RECmdの`Category`等）がある場合はnullを許容する。

DELETE / RENAMEはNTFSの変更ジャーナル（`usn_journal`）とトランザクションログ（`logfile_transactions`）が観測するイベント種別である。ファイルシステムのメタデータが「そのファイルが消えた／名前が変わった」を記録するためである。DELETEは、ごみ箱（`recycle_bin_entries`）も用いる。ごみ箱の管理ファイルは、ファイルがごみ箱へ移されたこと自体の記録だからである（10.5節）。それ以外のCapabilityでは使用しない。1レコードが複数の操作種別を同時に持つ場合の`action`決定規則は10.6節を正本とする。

`records`はサロゲートキー`id`（INTEGER PRIMARY KEY）を持つ。意味的な一意性はCapabilityごとのUNIQUE制約で表現し、UNIQUE制約を定義しないCapabilityではRunner側で重複排除を行う。

## 条件付き共通カラム（disk_image由来）

本章の「`disk_image`由来」は、`extract`の派生アーティファクト（抽出元が`disk_image`か`collection_dir`）を指す。`collection_dir`由来の`index`は15.13節の順序の値で、パーティション番号ではない。

`disk_image`から抽出された派生アーティファクト（15章）を入力とするレコードは、全Capability共通で`_partition`を必須とする。`disk_image`を経由せず直接登録されたアーティファクト（収集キットで取得した`evtx_dir`、`registry_hive`、`ntfs_metadata_dir`等）を入力とするレコードでは省略してよい。

`disk_image`自体はRunnerへ渡らない（15.1節）。`_partition`の値は派生アーティファクトの`metadata.partition`（15.7節）をスケジューラが`RunContext.partition`へ渡し、`BaseRunner`が全レコードへ一律に付与する。Runner個別実装は導出しない。

| カラム名     | 型   | 説明                                                                   |
| ------------ | ---- | ---------------------------------------------------------------------- |
| `_partition` | TEXT | ディスクイメージ内のどのボリューム由来かを示すprovenance（JSON文字列） |

`_partition`のJSONオブジェクトは以下のフィールドを持つ。

| フィールド            | 型      | 備考                                                    |
| --------------------- | ------- | ------------------------------------------------------- |
| `index`               | INTEGER | 0始まりのパーティションインデックス（`collection_dir`由来はボリュームの順序） |
| `start_sector`        | INTEGER | null許容（観測不能）                                    |
| `end_sector`          | INTEGER | null許容（観測不能）                                    |
| `fs_type`             | TEXT    | null許容（観測不能）                                    |
| `label`               | TEXT    | null許容（観測不能）                                    |
| `mount_hint`          | TEXT    | null許容（観測不能）。既知なら`C:`や`/mnt/data`等を格納 |
| `snapshot`            | OBJECT  | null許容。null = ライブボリューム                       |
| `snapshot.kind`       | TEXT    | `vss` / `lvm`                                           |
| `snapshot.generation` | INTEGER | 作成時刻の新しい順に1始まり                             |
| `snapshot.created_at` | TEXT    | ISO 8601 UTC。null許容                                  |
| `snapshot.identifier` | TEXT    | VSS Store ID等。null許容                                |

`snapshot`はスナップショット由来のレコードをライブボリューム由来と区別する。同一パスの同一ファイルが世代ごとに複数レコードを生成するため、これがないと区別できない。正本は15.3節。

## 共通規約（DB設計・運用）

- `normalized.sqlite`への書き込みは`_source`（Runner）単位のdelete&insert方式を前提とする。各Runnerは実行のたびに自身の`_source`に属する既存行を削除し、当該実行の全結果を挿入し直す（差分マージは行わない）。この前提はRunnerが担当データを毎回フルパースすることに依存する。詳細は8章「normalized.sqliteマージ規約」
- UNIQUE制約を持たないCapabilityでは重複排除をRunnerに委ねる。重複を検知した場合はwarning code `W_STORE_DUPLICATE_RECORDS`を記録し、処理は継続する（8章）
- `records`は列ベース正規化を正とし、レコード全体を`record_json`等の単一JSONカラムへ格納する方式は採用しない
- 可変構造を持つ項目のみ、個別カラム（`details`、`_partition`）にJSON文字列として保持する
- 未リリースのため、旧`record_json`レイアウトとの互換読み取りは提供しない
- **datetimeはすべてUTC固定**（`2024-01-15T09:00:00.123456Z`形式）
- 入力datetimeがローカル時刻またはオフセット付きの場合、入力オフセットを優先してUTCへ正規化する
- 入力datetimeはRFC 3339 / ISO 8601を前提とし、次の変位を受理する（例: `2024-01-15T09:00:00+09:00`、`2024-01-15 09:00:00.123456`）
  - 日付と時刻の区切りは`T`または半角スペース
  - タイムゾーンは`Z` / `±hh:mm` / 省略のいずれか
  - 小数部（マイクロ秒）は省略可。7桁以上ある場合は第7位以下を切り捨てる（`...09:00:00.123456789Z` → `...09:00:00.123456Z`）
- 入力datetimeがオフセット欠落（naive）かつ発生元タイムゾーンを特定できない場合は推定補完せず、当該レコードを`E_PARSE_DATETIME_TZ_UNKNOWN`で失敗扱いにする。ただし解析ツールの仕様からUTCまたはローカル時刻と分かっている場合はRunner側で対処してよい
- 時系列クエリ最適化のため、必要に応じて`*_unix_ms`（UNIX epoch milliseconds）をINTEGERで併記してよい。値はUTC正規化済みISO 8601値から導出したもののみを保持し（独立入力を禁止）、1970年以前を表現するため負値を許容する
- 時刻軸を持つCapability（`docs/mcp/08-capability-query-profile.md`「`time_field`」）の`records`には、時刻カラムと`id`の複合索引`records_time_<capability>`を置く。索引するカラムは時刻カラムに併記した`*_unix_ms`とし、`schema.py`の`TIME_INDEX_COLUMNS`が宣言する（Memory系はプラグインカタログから導く。10.1節）。パターンBでは`records(timestamp_unix_ms, id)`に置く。MCPの`order=time`は各ストアで「カーソル位置より後の最初の`limit`行」を取るため（`docs/mcp/02-query-contract.md`「ソート契約」）、索引が無いとページごとに全行の並べ替えになる。索引が担うのは並び順の先頭項（時刻）による範囲走査までであり、時刻が同値の行の間の順序（`_source`・UNIQUEキー・`id`）はSQLiteが同値グループごとに並べ替える。全順序キーをそのまま索引にすると各ストアのUNIQUE索引を二重に持つことになり、パターンBでは結合先の親テーブル列を含む順序キーを1つの索引で覆えないため、時刻と`id`に留める。時刻軸を持たないCapabilityには置かない
- nullableなスカラー値カラムは、表の備考に`null許容`と明記した場合のみ`null`を許容する。記載がないカラムは必須かつnon-null
- `null許容（観測不能）`は「値が空であること」ではなく「取得元ツール/入力制約で観測不能だったこと」を表す
- `list[...]`および`object`型カラムは`null`を使用せず、値がない場合は空配列`[]`または空object`{}`を設定したJSON文字列とする
- 行を読んだ証拠のファイルを指すカラム（`source_file`等）は、アーティファクト内の相対パス（`/`区切り）とする。`read_evidence_file`の`path`にそのまま渡せ、解析したホストやRunnerによらず同じ値になる。外部ツールが絶対パスを出力する場合は、Runnerがアーティファクトのルート（Windowsの`\\?\`接頭辞を除いて）を外して直す。ルートの下に置けないパスはツールの値のまま格納し、件数を`W_SOURCE_FILE_OUTSIDE_ARTIFACT`として記録する（14章）

### detailsカラムの共通仕様

`details`はCapability固有スキーマに収まらない追加フィールドを保持する共通カラムである。格納形式は本節で一元的に定義し、個別Capability側では「どのフィールドを格納するか」のみを定義する。

- 型: TEXT（厳密なJSON文字列）
- 用途: 取得元ツールの出力フィールドのうち、canonicalカラムとして個別定義しない項目を保持する。`records`のカラム定義自体は拡張しない
- 格納フォーマット: `{"Key1": Value1, "Key2": Value2, ...}`形式のJSONオブジェクト
  - SQLiteの`json_extract()` / `->` / `->>`で安全に参照できるよう、厳密にJSONとしてパース可能な文字列とする（クォート・カンマ・コロン等を含む値も標準のJSONエスケープ規則に従う）
  - 文字列値は`"..."`で囲み、数値はJSON数値型として格納する（型は元データに従う）
  - キー名は元ツールのフィールド名をそのまま用いる。ネストしたフィールドは展開せずJSONオブジェクトのまま保持してよい
- ツール・Capabilityが異なれば含まれるキー集合は異なってよい
- 各Capabilityの定義箇所で「`details`に格納する元フィールド一覧」を明記する。デフォルトの集約ルールと異なる例外的な格納ロジック（例: `registry_entries`のプラグイン読み込み）がある場合はCapability側に明記する

### IPアドレス値の正規化

IPアドレスを保持するカラム（`event_timeline`の`src_ip`）には、Runnerが以下を適用してから格納する。読み出し側での表記の吸収は行わない。

| 規則                     | 内容                                                                                                 |
| ------------------------ | ---------------------------------------------------------------------------------------------------- |
| IPv4射影IPv6の解除       | `::ffff:<IPv4>`はIPv4部分へ変換する（`::ffff:10.1.1.1` → `10.1.1.1`）                                |
| ループバックの保持       | `::1`と`127.0.0.1`は同一視せず、いずれもそのまま保持する                                             |
| 解釈不能値の保持         | IPアドレスとして解釈できない値（ホスト名等）はそのまま保持する。判定不能を理由に破棄しない           |
| プレースホルダの畳み込み | 接続先が存在しないことを表すツール固有のプレースホルダはnullとする。対象の値は各Capabilityで定義する |

射影を解除するのは、同一アドレスが2通りの表記で格納されると`GROUP BY`が同一実体を別グループへ分けるためである。`GROUP BY`は格納値でグループを作るため、等値フィルタと違い読み出し側の値展開では畳めない（`docs/mcp/07-tool-catalog.md`「`summarize_records`」）。表記を揃えられるのは書き込み時だけである。

ループバックを同一視しないのは、`::1`と`127.0.0.1`が表記揺れではなく、異なるアドレスファミリの異なるアドレスだからである。ローカルからの認証であること自体が調査上の情報を持つため、いずれも破棄しない。

正規化前の生値は`details`へ保持する。どのフィールドを残すかは各Capabilityの定義箇所で明記する。

Memory系Capability（10.1節）には本規則を適用しない。Volatilityが出したアドレスの文字列をそのまま格納する（ADR-0066）。

### ホスト共通の値による名前

識別子の名前が同じホストのSOFTWAREハイブにある場合、Runnerは解析時に名前を引き、**元の識別子の隣の別のカラム**に書く。元の値は変えずに残す。名前は、Schedulerが実行前に集めたホスト共通の値（7章「ホスト共通の値の構築」、9章「`_host_values.json`」）から引き、Runnerは他のアーティファクトを読まない（8章「ホスト共通の値」）。判断の経緯はADR-0075。

これは、相関をMCPクエリ時に行い、書き込み時にJOIN済みの派生カラムを作らない規則（10.6節「相関キー」）の例外である。例外は本節の名前に限る。名前は数値やGUIDの代わりに調査者が読むものであり、`summarize_records`でSSIDごとに集計するにはカラムである必要がある。MCPはストアごとの問い合わせをPythonで併合するだけで、ストアをまたぐ結合を持たない（ADR-0025）。

#### グループ

ホスト共通の値は次のグループからなる。キーのGUIDは、レジストリのキーの名前（`{…}`）を小文字にしたものとする。引くときの照合は大文字小文字を区別しない。文字列の値は末尾のNULを除いて使う。

| グループ          | キー                             | 値                                                              | 読むキー（SOFTWAREハイブ内のパス）                                                                                     | 出所の`value_name` |
| ----------------- | -------------------------------- | --------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- | ------------------ |
| `srum_extensions` | プロバイダのGUID                 | `name`（既定値）・`dll_name`（`DllName`）                        | `Microsoft\Windows NT\CurrentVersion\SRUM\Extensions\{GUID}`                                                           | 空文字（既定値）   |
| `wlan_profiles`   | `ProfileIndex`（10進の文字列）   | `ssid`・`interface_guid`・`profile_guid`                         | `Microsoft\WlanSvc\Interfaces\{インターフェース}\Profiles\{プロファイル}`の`ProfileIndex`と、その下の`MetaData`の`Channel Hints` | `Channel Hints`    |
| `known_folders`   | 既知フォルダのGUID               | `name`（`Name`）                                                | `Microsoft\Windows\CurrentVersion\Explorer\FolderDescriptions\{GUID}`                                                  | `Name`             |
| `shell_folders`   | CLSID                            | `name`                                                          | `Classes\CLSID\{GUID}`に下記「CLSIDの名前」を当てた結果                                                                | 名前を取った値     |

- `srum_extensions`: 既定値と`DllName`のどちらも無いキーは項目にしない。片方が無ければそのフィールドをnullとする
- `wlan_profiles`: `Channel Hints`は、先頭4バイトがSSIDの長さ（リトルエンディアンの符号なし32ビット）、続く32バイトがSSIDの領域である。長さぶんのバイト列がSSIDであり、UTF-8として正しければその文字列、正しくなければ小文字の16進（区切りなし）とする。SSIDはバイト列であって文字列とは限らないためである。`ProfileIndex`か`Channel Hints`が無い、値が36バイトに満たない、長さが32を超えるプロファイルは項目にしない。`interface_guid`・`profile_guid`はキーの名前のGUIDである。Windows 10 22H2の標本で、SRUMの`l2_profile_id` 268435457が、`Channel Hints`のSSIDが`Skynet`であるプロファイルの`ProfileIndex`と一致することを確かめた
- `known_folders`: `Name`が名前でない文字列（下記）のキーは項目にしない
- `shell_folders`: `Classes\CLSID`の、名前が`{…}`のサブキーすべてに下記の規則を当て、名前が得られたものを項目にする

#### CLSIDの名前

CLSIDの名前は、次の順で最初に得られた、名前である文字列とする。`Explorer`はSOFTWAREハイブの`Microsoft\Windows\CurrentVersion\Explorer`である。`shell_folders`のほか、`shellbag_access`が`UsrClass.dat`の`CLSID`を引くとき（10.5節「GUIDの名前」）と、`ShellBagRunner`の参照表を作るときにも同じ規則を使う。

1. `CLSID\{GUID}`の既定値
2. `CLSID\{GUID}\Instance\InitPropertyBag`の`TargetKnownFolder`が指す既知フォルダの`Explorer\FolderDescriptions\{既知フォルダ}`の`Name`
3. GUID自身が既知フォルダのとき、`Explorer\FolderDescriptions\{GUID}`の`Name`
4. `Explorer\Desktop\NameSpace\{GUID}`または`Explorer\MyComputer\NameSpace\{GUID}`の既定値

次の文字列は名前ではない。

- 空の文字列
- `@`で始まるもの（`@shell32.dll,-21798`等、DLLの文字列リソースの参照）
- `CLSID_`で始まるもの（`CLSID_SearchFolder`等の内部名）
- `{…}`の形のGUIDの文字列

名前はレジストリの文字列をそのまま使う。既知フォルダは`Personal`・`My Video`・`MyComputerFolder`のような正規の名前になり、エクスプローラーの表示名（`LocalizedName`等の文字列リソース）へ読み替えない。

#### 出所が複数ある場合

1つのホストは、時点の異なる複数のレジストリのアーティファクトを持ちうる（稼働中の収集、ディスクイメージのパーティション・シャドウコピーからの抽出、単一ハイブの登録）。すべてのSOFTWAREハイブを読み、キーごとに、そのキーを持つすべての出所の値が一致するときだけ項目にする。

- 値は`value`のすべてのフィールドで比べる。キーを持たない出所は比べない。ある時点のハイブにだけあるプロファイルは、そのまま項目になる
- 1つのハイブに同じキーが2つ以上ある場合（2つのインターフェースの下の同じ`ProfileIndex`）も、それぞれを出所として比べる
- 一致しないキーは項目にせず、値ごとの出所とともに`conflicts`に記録する（9章「`_host_values.json`」）
- 新しい方を選ぶことはしない。時点の新旧は出所の間で定まらず（キーの最終書き込み時刻はキーごとの、証拠の時計による値である）、誤った名前は名前が無いより悪いためである

#### Runnerでの使い方

| Capability                                       | 元のカラム      | 名前のカラム                                                  | グループ                          |
| ------------------------------------------------ | --------------- | ------------------------------------------------------------- | --------------------------------- |
| `srum_other_records`                             | `table_name`    | `provider_name`・`provider_dll`                               | `srum_extensions`                 |
| `srum_network_usage`・`srum_network_connectivity` | `l2_profile_id` | `l2_profile_ssid`                                             | `wlan_profiles`                   |
| `shellbag_access`                                | `name`          | `guid_name`（`guid_name_source`が`user_classes`・`software`） | `known_folders`・`shell_folders`  |

- キーが無い場合、名前のカラムはnullとする（`shellbag_access`は次の引き先へ進む。10.5節「GUIDの名前」）
- 食い違いで外れたキーも無いものとして扱い、Runnerは`W_HOST_VALUE_CONFLICT`を記録する（14.2節「warning code定義（ホスト共通の値）」）
- 名前は行の数・`action`・時刻を変えない
- 次は名前にしない（12章）。コントロールパネルのカテゴリ番号（OSの版ごとの表が要る）、`interface_luid`の上位16ビットが示すインターフェースの種類（値の解釈であり、突き合わせを要さない）

---

## Capability実装パターン（Runner作者向け）

Capabilityには2つの実装パターンがあり、どちらに属するかで`BaseRunner`の使用法とSchema定義が異なる。新規Runner追加時に本節を参照する。

**選択ガイドライン**: レコードが単純な行（1レコード = 1エントリ）ならパターンA（推奨デフォルト）。1エントリが複数時刻/状態を持つ、または親メタデータと子イベントを分離すべきならパターンB。

### パターンA: フラットテーブル（Single-table）

単一の`records`テーブルで完結するCapability（`event_timeline`、`amcache_device_containers`）。`BaseRunner`の既定実装をそのまま使用でき、Runner側にマージ実装を書かない。

1. Capabilityの宣言（`CapabilitySpec`。8章「Capability追加時の読み取り側実装ポイント」）にカラム・UNIQUEキー・JSON文字列のカラム等を書く
2. Runner内で`self._merge_and_export(context=context, incoming=records_list)`を呼び出す。これだけでよい
3. 既定の`_merge_records()`が`merge_normalized_records()`へ委譲し、宣言（`CAPABILITY_COLUMNS[context.capability]`は宣言から作るビュー）からのスキーマ取得、テーブル未作成時の`CREATE TABLE records (..., UNIQUE制約)`、`_source`単位のdelete&insert後の`INSERT OR REPLACE`マージ、`RunContext.partition`からの`_partition`一律付与（8章）を自動で行う
4. `_merge_and_export()`が続けて互換JSONエクスポート（`normalized.json`）の要否を判定し出力する

**禁止事項**: パターンAのRunnerが`sqlite3.connect()`・PRAGMA設定・INSERT文を直接書かないこと。`_partition`の付与漏れとロック時のエラーコード不整合の原因になる。

### パターンB: マルチテーブル（Multi-table）

1つのCapabilityが親テーブル + 子`records`テーブルを保持する場合。親にメタデータ（パス、ハッシュ等）、子に時系列イベント（`action`、`timestamp`）を分離し、共通フィールド（`_host_id`、`_artifact_id`、`_source`）と`_partition`は親テーブル側にのみ格納する。`_partition`はパターンAと同じく条件付き（`disk_image`由来でなければNULL）で、`ChildTableRunner`が`RunContext.partition`から親行へ付与する（8章「`_partition`の付与」）。

| Capability           | 親テーブル       | 子テーブル | 概要                                    |
| -------------------- | ---------------- | ---------- | --------------------------------------- |
| `prefetch_execution` | `pf_files`       | `records`  | Prefetchファイル情報＋実行時刻イベント  |
| `jumplist_access`    | `jumplist_files` | `records`  | Jump Listエントリ＋アクセス時刻イベント |
| `lnk_access`         | `lnk_files`      | `records`  | LNKファイル情報＋操作時刻イベント       |
| `ual_client_access`  | `ual_clients`    | `records`  | UALのクライアント＋日ごとのアクセス回数・初回と最後のアクセス |
| `ual_role_access`・`ual_virtual_machines`・`ual_system_identity` | `ual_roles`・`ual_virtual_machines`・`ual_system_identities` | `records` | UALの行＋その行の時刻（10.9節） |
| `srum_network_connectivity`・`srum_app_timeline`・`srum_vfu`・`srum_energy_usage` | `srum_rows` | `records` | SRUMの記録＋その記録の時刻（10.8節） |
| `amcache_file_entries`・`amcache_driver_binaries`・`amcache_driver_packages` | 同名 | `records` | AmcacheParserのCSVの行＋その行の時刻（10.3節） |
| `shellbag_access`    | `shellbag_items` | `records`  | `BagMRU`の値＋その値の時刻（10.5節）     |
| `registry_entries` | `registry_items` | `records` | RECmdの行＋その行の時刻（キーの最終書き込みと、プラグインが書く時刻。10.3節） |
| Memory系のうち`datetime`の列を2つ以上持つもの | `mem_rows` | `records` | プラグインの行＋その行の時刻（10.1節） |
| ブラウザ系のうち時刻を2つ以上持つもの（`chromium_downloads`・`chromium_cookies`等） | `browser_rows` | `records` | ブラウザのファイルの行＋その行の時刻（10.11節） |

**1つの行が時刻を2つ以上持つCapabilityは、パターンBとする**（ADR-0073、ADR-0082。`prefetch_execution`・`lnk_access`・`jumplist_access`の`time_kind`はADR-0133）。元の行を親、空でない時刻1つを子1行とし、子の`time_kind`にその時刻の列名（変換後の名前。`end_time`・`first_seen`等）を入れる。時刻は子にだけ持ち、親のカラムには重ねない。時刻を1つも持たない行も親として格納する。MCPは親子を外部結合で読み、子の無い親を時刻がnullの1行として返す（`docs/mcp/02-query-contract.md`「パターンBの読み取り」）。時刻が1つ以下のCapabilityはパターンAのままとする。対象は`prefetch_execution`（10.4節）、`lnk_access`・`jumplist_access`（10.5節）、SRUM系・UAL系の各節、`amcache_file_entries`・`amcache_driver_binaries`・`amcache_driver_packages`（10.3節）、`shellbag_access`（10.5節）、`registry_entries`（10.3節）、Memory系（10.1節。`datetime`の列の数で決まる）、ブラウザ系（10.11節）である。

次の2つは時刻を2つ以上持つが、パターンAのままとする。

- `mft_entries`: 時刻ごとの行を`file_timeline`が持つ（`time_alternative`）
- `logfile_transactions`: `attr_*`は出来事の時刻ではなくログが記録した属性の値であり、`timestamp_max`は`timestamp`の推定の幅である（10.6節）

`merge_normalized_records()`は使用せず`ChildTableRunner`を継承する。これらのCapabilityは`CAPABILITY_COLUMNS` / `JSON_COLUMNS`にエントリを持たない（これらの辞書はフラットテーブル用）。

**物理スキーマの宣言は`ChildTableSpec`1箇所に限る**（ADR-0008）。DDL・型変換・UNIQUE照合キー・JSONデコード対象はすべてこの宣言から生成され、Runnerはカラム名を二度書かない。パターンAが`CAPABILITY_COLUMNS`でカラムをデータとして宣言するのと同じ原則を、親テーブルに適用したものである。

1. `ChildTableSpec`はCapabilityごとに1つ定義し、`schema.py`のCapability → `ChildTableSpec`の対応表`CHILD_TABLE_SPECS`に載せる。Runner・Scheduler・孤立したソースの片付け・MCPの読み取りは、この表から当該Capabilityの宣言を引く。1つのRunnerクラスが複数のパターンBのCapabilityを担ってよい（`SrumChildTableRunner`・`UalChildTableRunner`）。SRUM系の宣言はテーブルカタログから導く
   - `parent_table` / `link_column`: 親テーブル名と子`records`側のFKカラム名
   - `parent_columns`: カラム名 → `ParentColumn`（SQL型と格納方針の組）の順序付きマッピング。ここでの定義順がDDLのカラム順であり、`normalized.json`のキー順でもある。`id`と共通フィールド（`_host_id`・`_artifact_id`・`_source`）は全Capability共通のため宣言しない。`_partition`はどの宣言でも先頭に`NULLABLE_JSON_OBJECT`で宣言する
   - `unique_indexes`: `UniqueIndex`の並び
   - `record_columns`: 子`records`が`action`・`timestamp`・`timestamp_unix_ms`に加えて持つカラム（カラム名 → `ParentColumn`）。既定は空。パターンBの各Capabilityの`time_kind`と、`ual_client_access`の`accesses`（その日の回数）がこれに当たる。値は`events`の各イベントが持つ
2. 格納方針は**SQL型から推論せず**カラムごとに宣言する。`pf_files.size`は欠損時に`0`となるINTEGERだが`jumplist_files.mru`は`NULL`のまま残るINTEGERであり、型は同じでも方針が異なる。UNIQUEキー構成カラムでは特に重要で、`NULL`を含むキーはSQLiteの規則により行を別物として扱う（8章「normalized.sqliteマージ規約」）

   | 定数               | SQL型     | 欠損時 | 用途                                              |
   | ------------------ | --------- | ------ | ------------------------------------------------- |
   | `TEXT`             | `TEXT`    | `""`   | 空文字を「値なし」として扱うテキスト              |
   | `NULLABLE_TEXT`    | `TEXT`    | `NULL` | 観測不能とアプリ由来の空文字を区別するテキスト    |
   | `INTEGER`          | `INTEGER` | `0`    | 件数・サイズ等、欠損を0とみなせる整数             |
   | `NULLABLE_INTEGER` | `INTEGER` | `NULL` | 観測不能がありうる整数（MFT参照・MRU順位等）      |
   | `JSON_OBJECT`      | `TEXT`    | `{}`   | dictをJSON文字列として格納するカラム（`details`） |
   | `NULLABLE_JSON_OBJECT` | `TEXT` | `NULL` | dictをJSON文字列として格納し、欠損時はNULLのままのカラム（`_partition`） |
   | `JSON_ARRAY`       | `TEXT`    | `[]`   | listをJSON文字列として格納するカラム              |

3. 時刻イベントの所在は`events`（`EventSource`）で宣言する。`key`はレコード内のキー名、`action`は`EXECUTE`固定のように全イベントで`action`が同一の場合に指定する（省略時、`key`は`(action, timestamp)`の並びを保持しているとみなす）。`record_columns`を宣言したCapabilityでは、各イベントがそのカラムの値も持つ。子のイベントの同一性は`(親行, action, timestamp, record_columnsの値)`であり、`time_kind`の異なる同じ時刻は別のイベントとして両方を格納する。すべてが同じイベントだけを重複として数える。Runnerは`_build_*_record()`で正規化レコードのdictを組み立てるだけでよい
4. 親行のUPSERT・子イベントの挿入・接続・PRAGMA・`_source`単位のカスケード削除・重複件数の集計と`W_STORE_DUPLICATE_RECORDS`警告・SQLite失敗のerror_code変換（`E_STORE_SERIALIZATION_CONTRACT_VIOLATION` / `E_NORMALIZED_WRITE_FAILED`）は`ChildTableRunner`が持つ。Runner側に書かない。`_ensure_tables()`と`_upsert_record()`は基底クラスの実装であり、**Runnerはこれらをオーバーライドしない**
5. スキーマ変更への追随も`ChildTableRunner`が持つ。マージ前に`sqlite_master`の実DDLを`_ensure_tables()`が生成するDDLと照合し、不一致であれば親テーブルと`records`を、他の`_source`の行を引き継いで再構築する（8章「スキーマ変更時のテーブル再作成」、ADR-0162）。現行DDLは`_ensure_tables()`をスクラッチDBへ適用して読み戻すため、照合対象のカラム一覧がどこにも二重化しない

`_source`単位削除のカスケード手順（`ChildTableRunner`が`ChildTableSpec`から自動生成する）:

```sql
DELETE FROM records WHERE <link_column> IN (SELECT id FROM <parent_table> WHERE _source = ?);
DELETE FROM <parent_table> WHERE _source = ?;
```

考慮点:

- **一意性保証**: 親テーブルは`unique_indexes`で一意性を保証する。UPSERT時の照合キーは同じ宣言から導出される。宣言が1箇所であるため、インデックスと照合キーが食い違うことは起こりえない
- **FK整合性**: 子レコード削除時に親テーブルのFK参照先へ影響が出ないよう注意する（通常は親→子の片方向参照）
- **MCPクエリ**: 親子を外部結合し（子の無い親は時刻がnullの1行）、`_host_id`・`_artifact_id`・`_source`をプロパゲーションする
- 子`records`には必ず`action`と`timestamp`を備え、MCPタイムラインクエリで結合可能にする。`record_columns`のカラムは、親のカラムと同じく結合した結果の列として読める

### Capabilityの宣言の出所

Capabilityごとに宣言（`CapabilitySpec`）が1つあり、物理スキーマ・値の型の補足・時刻軸・MCPの読み取りの宣言をまとめて持つ（8章「Capability追加時の読み取り側実装ポイント」、ADR-0141）。`schema.py`の`CAPABILITY_COLUMNS`・`CHILD_TABLE_SPECS`等の表は、すべての宣言から作るビューである。宣言は手で書くか、カタログから作る。

| Capability | パターン | 宣言の出所 |
| ---------- | -------- | ---------- |
| Memory系（`vol_*`） | `datetime`の列を2つ以上持つものはB、他はA | プラグインカタログ（10.1節） |
| MemProcFS系（`mpfs_*`） | `datetime`の列を2つ以上持つものはB、他はA | カタログ（10.12節） |
| SRUM系（`srum_*`） | `filetime_columns`を宣言したテーブルはB、他はA | テーブルカタログ（10.8節） |
| UAL系（`ual_*`） | `ual_dns`・`ual_chained_databases`はA、他はB | UALのテーブルの宣言（10.9節） |
| ブラウザ系（`chromium_*`・`firefox_*`） | 時刻を2つ以上持つものはB、他はA | カタログ（10.11節） |
| Amcache（`amcache_*`） | `amcache_device_containers`・`amcache_device_pnps`はA、他はB | AmcacheParserのCSVの列の宣言（10.3節） |
| `prefetch_execution`・`lnk_access`・`jumplist_access`・`shellbag_access`・`registry_entries` | B | 手で書く |
| `event_timeline`・`mft_entries`・`file_timeline`・`usn_journal`・`logfile_transactions`・`logfile_records`・`ntfs_security_descriptors`・`ntfs_security_aces`・`volume_info`・`wmi_subscriptions`・`ccm_recently_used_apps`・`recentfilecache_entries`・`recycle_bin_entries`・`binary_strings` | A | 手で書く |

NTFSメタデータ系の8CapabilityがいずれもパターンAとなるのは、1レコードが1エントリまたは1イベントに対応し、「1エントリが複数時刻を持つ」構造を取らないためである。`mft_entries`は4つのタイムスタンプを並列カラムとして保持するが、これらは親子分離すべき別イベントではなく1エントリの属性である（10.6節）。`logfile_transactions`の1イベントは複数のログレコードから組み立てられるが、ログレコードは時刻を持たない部品であり、パターンBの「親1：時刻を持つ子N」に当たらない。イベントとログレコードは別のCapability（`logfile_records`）として並べる（ADR-0052）。`ntfs_security_aces`のACEも時刻を持たないため、`ntfs_security_descriptors`の子テーブルにしない（ADR-0061）。

---

## 10.1 Memory系

Volatility 3のプラグインの出力を、プラグインが宣言する列のまま格納する。`datetime`の列を2つ以上持つCapabilityはパターンB、それ以外はパターンA（フラット`records`）である（本節「時刻を2つ以上持つCapability」）。1つのRunnerクラス`atoami.runners.memory.volatility.VolatilityRunner`がすべてのMemory系Capabilityを担う（8章「MEMORY_DIRの処理方針（Volatility Runner）」）。Capabilityごとのカラムは手で書かず、本節の変換規則をプラグインカタログへ機械的に適用して決める。判断の経緯はADR-0066。

### プラグインカタログ

Memory系Capabilityの集合、各Capabilityのプラグイン、各プラグインの列はプラグインカタログが正本である。カタログは`atoami/runners/memory/catalog/`に置く2つのファイルからなる。

| ファイル                   | 作成     | 内容                                                                                                        |
| -------------------------- | -------- | ----------------------------------------------------------------------------------------------------------- |
| `capabilities.yaml`        | 手で書く | Capabilityごとの名前・OS・プラグイン完全修飾名の並び・導出できない宣言（下記「Capabilityの宣言」）          |
| `columns.json`             | 生成     | プラグインごとの列（Volatilityが宣言する列名と型の並び）と、生成に用いたVolatilityの版                      |

`columns.json`は、参照イメージで`capabilities.yaml`の全プラグインを本プロジェクトのレンダラ（8章「型付きJSON Lines」）で実行し、見出し行を写したものである。生成は保守用のスクリプト（`python -m atoami.runners.memory.catalog.generate`）だけが行い、手で編集しない。Volatilityの列の並びは実行時に組み立てるプラグインがあり（Windowsの`pslist`・`psscan`・`pstree`等）、ソースからは読み取れないためである。固定しているVolatilityの版（5章「`volatility3-requirements.txt`」）を変えたら作り直す。

`columns.json`は変換前の列（Volatilityの列名と型名）をそのまま持つ。カラム名・SQL型・`*_unix_ms`の併記・除外する列は、読み込み時に本節の規則で導く。規則を変えたときに生成し直す必要が無く、生成物が観測の記録にとどまるためである。

`capabilities.yaml`の全プラグインが`columns.json`に列を持つこと、1つのCapabilityに並ぶプラグインの列（名前と型）がすべて一致すること、変換後のカラム名が衝突しないことは静的に検証する（14章）。

### 対象とするプラグイン

カタログに載せるのは、次をすべて満たすプラグインである。

- 必須の引数を取らない（`yarascan`・`printkey`の対象キー指定等を要しない）
- ファイルを書き出さない（`dumpfiles`・`memmap --dump`等。ダンプを選べるだけのプラグインはダンプを指定せずに実行する）
- 参照イメージで完走する（他のプラグインの出力を集約する`timeliner`は対象外とする）
- 引数なしで、行がどの対象のものか分かる出力を返す（`windows.memmap.Memmap`は`pid`を指定しないと全プロセスのページを区別なく出すため対象外とする）
- 互換のためだけに残る旧名前空間のモジュール（`windows.malfind`等、現行の名前空間へ移ったもの）ではない

対象外のうち、引数を要するもの・`pid`を指定する`memmap`は、所要時間の長い`mftscan`の3本とともに、MCPからVolatilityのアドホック実行として実行できる（`docs/mcp/06-evidence-access.md`「Volatilityのアドホック実行」）。その結果は正規化レコードではなく、本節の変換規則だけを共有する。ファイルを書き出すものは対象外のままである（12章）。

Linuxのプラグインは、参照用のLinuxメモリイメージとそのISFが用意できた時点でカタログへ加える。変換規則とCapabilityの宣言はOSに依らない。macOSは対象外である（1章）。

### Capabilityの単位と名前

1つのCapabilityは1種類の観測対象を表し、既定では1プラグインが1Capabilityである。

**同じ実体を別の手法で列挙し、列（名前と型）がすべて一致するプラグインは、1つのCapabilityにまとめる。** `windows.pslist.PsList`（`_EPROCESS`のリンクリスト走査）と`windows.psscan.PsScan`（プールスキャン）はどちらもプロセスを列挙し、両者の差分がリンク解除された隠蔽プロセス・終了済みプロセスの検出そのものになる。同じテーブルに並べれば`source_plugin`を条件とする1つのクエリで差分が取れる。列が1つでも違うプラグインはまとめない（`windows.pstree.PsTree`は`Audit`・`Cmd`・`Path`を加えて持つため別のCapabilityとする）。

| Capability                | プラグイン                                            |
| ------------------------- | ----------------------------------------------------- |
| `vol_windows_processes`   | `windows.pslist.PsList` / `windows.psscan.PsScan`     |
| `vol_windows_connections` | `windows.netscan.NetScan` / `windows.netstat.NetStat` |

Capability名は`vol_<os>_<モジュールパス>`とする。モジュールパスはプラグイン完全修飾名からOS名前空間とクラス名を除き、`.`を`_`に置き換えたものである（`windows.svcscan.SvcScan` → `vol_windows_svcscan`、`windows.malware.malfind.Malfind` → `vol_windows_malware_malfind`）。1モジュールに複数のプラグインがある場合はクラス名のsnake_caseを末尾に加える（`windows.mftscan.ADS` → `vol_windows_mftscan_ads`）。まとめたCapabilityの名前はカタログで宣言する。同じモジュールに別のプラグインがあるかどうかはカタログから導けないため、兄弟を持つモジュールの項目は`name`を書く（カタログに兄弟が並ぶ項目で`name`が無ければ検証で拒否する）。接頭辞`vol_`はVolatilityの出力であることを表し、同じ対象を扱うディスク由来・MemProcFS由来（`mpfs_*`）のCapabilityと区別する（`vol_windows_registry_amcache`と`amcache_file_entries`）。

Volatilityのプラグイン名は常に完全修飾名で扱う。CLIは短縮形も受理するが、それは登録名に対する部分文字列一致であり、1モジュールに複数プラグインが存在する場合に解決へ失敗する（5章）。

### Capabilityの宣言

`capabilities.yaml`の1項目は次のキーを持つ。

| キー         | 必須 | 内容                                                                                                                      |
| ------------ | ---- | ------------------------------------------------------------------------------------------------------------------------- |
| `os`         | ○    | `windows` / `linux`                                                                                                       |
| `plugins`    | ○    | プラグイン完全修飾名の並び。2つ以上なら`name`が必須                                                                       |
| `name`       |      | Capability名。省略時は上記の規則で導く                                                                                    |
| `coverage`   | ○    | 網羅特性（`docs/mcp/02-query-contract.md`）。既定値を持たない（`docs/mcp/08-capability-query-profile.md`「`sources[]`」）。検知の条件に合うものだけを返すプラグイン（`malfind`等）は`detection_filtered`                  |

これ以外の性質（カラム・型・UNIQUEキー・既定射影・集約できる列）は列から導く（`docs/mcp/08-capability-query-profile.md`「Memory系Capabilityのプロファイル」）。

### 列の変換規則

列はVolatilityが宣言した順に、次の規則でカラムにする。規則は列の型だけで決まり、プラグインを見て変えない。

**カラム名:** 列名をsnake_caseにする。英数字以外の並びを`_`に置き換え、小文字と大文字の境目・連続する大文字の後に小文字が続く境目に`_`を入れ、すべて小文字にし、前後の`_`を除く（`ImageFileName` → `image_file_name`、`Offset(V)` → `offset_v`、`Binary (Registry)` → `binary_registry`、`PID` → `pid`）。変換した名前が共通カラム・予約カラム（`id`・`action`・`_host_id`・`_artifact_id`・`_source`・`_partition`・`source_plugin`・`row_index`・`tree_depth`・`parent_row_index`・`details`）と重なる列は、その列だけ接頭辞`vol_`を付ける（`Action` → `vol_action`、`ID` → `vol_id`。`datetime`の`*_unix_ms`も`vol_`付きの名前から作る）。`vol_`を付けても他の列や予約カラムと重なる場合は、そのプラグインをカタログに載せられない（静的検証で拒否する）。

**型:**

| Volatilityの型                                               | カラム                                                     |
| ------------------------------------------------------------ | ---------------------------------------------------------- |
| `int`                                                        | INTEGER                                                    |
| `format_hints.Hex`・`format_hints.Bin`                       | TEXT（`0x`と16桁ゼロ埋めの小文字の16進。例: `0xffffd0012345a000`） |
| `bool`                                                       | INTEGER（0/1）                                             |
| `float`                                                      | REAL                                                       |
| `str`                                                        | TEXT                                                       |
| `datetime.datetime`                                          | TEXT（UTC固定のISO 8601）と、`<カラム名>_unix_ms`（INTEGER） |
| `bytes`・`format_hints.HexBytes`・`renderers.LayerData`      | TEXT（小文字の16進。区切りなし）。`LayerData`は、その範囲（前後のバイトを付けない）を層から読み、読めないページは0で埋める。Volatility 2.28.2のテキスト表示（`LayerDataRenderer.render_bytes`）は範囲のページがどれも対応を持たないと`StopIteration`で止まるため、通さない（ADR-0190） |
| `renderers.Disassembly`・`format_hints.MultiTypeData`        | TEXT（Volatilityのテキスト表示と同じ文字列）               |

表に無い型の列を持つプラグインはカタログに載せられない（静的検証で拒否する）。新しい型を受け入れるときは本表に規則を加える。

- `Hex`・`Bin`はアドレス・オフセット・ハンドル値等であり、Volatilityは符号なし64ビットで返す。SQLiteのINTEGERは符号付き64ビットでカーネルアドレス（`0xffffd0012345a000`等）が入らないため、`0x`と16桁ゼロ埋めの小文字で格納する。桁数が一定のため文字列の順序が符号なしの数値順と一致し、表記揺れ（大文字小文字・桁数）も生じない。Volatilityの表示や他のツールの表記とそのまま照合できる。0以上2^64未満に収まらない値は変換できない
- `int`の列は符号付き64ビットに収まる値だけを格納する。収まらない値（2^63以上、または-2^63未満）が現れたら、当該プラグインは`E_PARSE_FAILED`（列名つき）で失敗する
- `datetime`はVolatilityがタイムゾーン付き（UTC）で返す。共通規約どおりUTCへ正規化し（`+00:00`は`Z`の形式にする）、タイムゾーンを持たない値は`E_PARSE_DATETIME_TZ_UNKNOWN`とする
- 文字列の値（`"N/A"`・`"-"`等、プラグインが文字列として返すもの）は、そのまま格納する

**欠けた値:** Volatilityは値の欠け方を4種類の型で区別し、理由を示さない欠けには基底クラスそのものを使うプラグインがある（`windows.modscan`）。カラムはnullとし、種類を`details.absent`に列ごとに残す。

| Volatilityの値       | `details.absent`の値 | 意味                                     |
| -------------------- | -------------------- | ---------------------------------------- |
| `UnreadableValue`    | `Unreadable`         | メモリを読めなかった（ページアウト等）   |
| `UnparsableValue`    | `Unparsable`         | 読めたが解釈できなかった                 |
| `NotApplicableValue` | `NotApplicable`      | その行には当てはまらない                 |
| `NotAvailableValue`  | `NotAvailable`       | 取得できなかった                         |
| `BaseAbsentValue`    | `BaseAbsent`         | 理由を示さずに欠けとした（基底クラスそのもの） |

```text
{"absent": {"exit_time": "NotApplicable", "file_output": "Unreadable"}}
```

nullだけでは「読めなかった」と「当てはまらない」（実行中のプロセスの終了時刻等）を区別できず、前者はスメアやページアウトの手がかりになる。欠けた値が無い行の`details`は`{}`とする。`*_unix_ms`は元のカラムがnullならnullとし、`details.absent`には元のカラムだけを記録する。

**除く列:** `File output`だけを除く。ダンプを指定せずに実行するため常に`Disabled`であり、証拠から観測した値ではない。ファイルを書き出すダンプのジョブだけは除かない（`docs/design/09-result-store.md`「`dumped/`」）。他の列は、値が常に同じでも除かない。

### 共通カラムと一意性

変換した列の前に、次のカラムを置く。

| カラム名           | 型      | 内容                                                                                                    |
| ------------------ | ------- | ------------------------------------------------------------------------------------------------------- |
| `source_plugin`    | TEXT    | 行を出したプラグインの完全修飾名                                                                        |
| `row_index`        | INTEGER | プラグインの出力での位置（0始まり。ツリーは深さ優先の出力順）                                           |
| `tree_depth`       | INTEGER | ツリーの深さ（最上位が0）。ツリーを出さないプラグインでは常に0                                          |
| `parent_row_index` | INTEGER | 親の行の`row_index`。null許容（最上位の行）                                                             |
| `details`          | TEXT    | `{"absent": {...}}`。JSONオブジェクト文字列（上記「欠けた値」）                                         |

`UNIQUE(_host_id, _artifact_id, _source, source_plugin, row_index)`。

一意性をプラグインと出力での位置で決めるのは、プラグインの列から行の同一性を機械的に導けないためである。Runnerは実行のたびに自身の行をすべて入れ替えるため（8章「normalized.sqliteマージ規約」）、位置が実行ごとに変わっても行は失われない。同じ値の行が2つあっても潰れない。`psscan`は同じ物理ページが2つの仮想アドレスへ張られていると同じ`_EPROCESS`を2回見つけ、`offset_v`だけが違う2行を返す。どちらの行も残す。

共通カラム・予約カラムと重なる列名は「列の変換規則」の接頭辞`vol_`で避ける。`vol_`を付けても重なるプラグインはカタログに載せられない（静的検証で拒否する）。

`action`は常にnullとする。プラグインの出力はイベントの種類を示さず、列の意味からイベントを推測しない。

`datetime`の列を1つだけ持つCapabilityはその列が時刻軸であり、その`*_unix_ms`に時刻索引`records_time_<capability>`を置く（本章「共通規約」）。`datetime`の列が無いCapabilityは時刻軸を持たない。

### 時刻を2つ以上持つCapability

**`datetime`の列を2つ以上持つCapabilityはパターンBとする**（本章「パターンB」、ADR-0082）。判定は列の型だけで行い、カタログに宣言を書かない。プラグインの行を親`mem_rows`の1行とし、空でない`datetime`の値1つを子`records`の1行とする。

- 親`mem_rows`のカラムは上記の共通カラムと変換した列から、`datetime`の列とその`*_unix_ms`を除いたものである。一意性は`UNIQUE(_host_id, _artifact_id, _source, source_plugin, row_index)`で変わらない
- 子は`action`（null）・`timestamp`・`timestamp_unix_ms`・`time_kind`を持つ。`time_kind`は列の変換後の名前（`create_time`・`exit_time`等）である
- nullの値（欠けた値を含む）は子にしない。欠けた値の種類は親の`details.absent`に、列の変換後の名前で残る
- 値はプラグインが返したまま子にする。ただし1601年より前の日時は欠けた値（`unparsable`）とする（ADR-0275）。FILETIMEは1601年からの符号なしの値で、それより前は時刻ではないためである。`windows.threads`と`windows.thrdscan`は、終了していないスレッドの`ExitTime`を1600年の日時にする。`_ETHREAD`の`ExitTime`は`KeyedWaitChain`と同じ位置を共有し、終了前はそのカーネルアドレス（最上位ビットが立つ）が入るためである。元の値はRAWの出力に残る
- Volatilityの`wintime_to_datetime`は、Windowsでは1970年より前を変換できない。`typedjsonl`はこの関数を差し替え、どのOSでも1970年より前を同じ日時にする（ADR-0275）
- どの時刻も持たない行は親だけを格納する。参照イメージの`windows.shimcachemem.ShimcacheMem`は1,024行中264行、`windows.registry.scheduled_tasks.ScheduledTasks`は176行中7行がそうである

参照イメージ（Snapshot38）で該当するのは次の10である。

| Capability                              | 子になる時刻（`time_kind`）                                        |
| --------------------------------------- | ------------------------------------------------------------------ |
| `vol_windows_processes`                 | `create_time`・`exit_time`                                         |
| `vol_windows_pstree`                    | `create_time`・`exit_time`                                         |
| `vol_windows_threads`                   | `create_time`・`exit_time`                                         |
| `vol_windows_thrdscan`                  | `create_time`・`exit_time`                                         |
| `vol_windows_orphan_kernel_threads`     | `create_time`・`exit_time`                                         |
| `vol_windows_registry_amcache`          | `last_modify_time`・`last_modify_time2`・`install_time`・`compile_time` |
| `vol_windows_registry_scheduled_tasks`  | `creation_time`・`last_run_time`・`last_successful_run_time`       |
| `vol_windows_registry_userassist`       | `last_write_time`・`last_updated`                                  |
| `vol_windows_shimcachemem`              | `last_modified`・`last_update`                                     |
| `vol_windows_mftscan_mft_scan`          | `created`・`modified`・`updated`・`accessed`                       |

各`time_kind`が何の時刻かは、カタログが時刻の列ごとに持つ（`capabilities.yaml`の`time_meanings`。MemProcFSは`memprocfs_catalog.yaml`の時刻の列の`meaning`、10.12節）。`list_capabilities`が返し、`docs/mcp/08`「`time_kinds`」に表がある（ADR-0251）。`windows.registry.scheduled_tasks.ScheduledTasks`は、Volatility 3 2.28.2が`creation_time`と`last_run_time`を取り違えて出力する（`creation_time`の中身が最終実行時刻、`last_run_time`の中身が作成時刻）。値は出力のまま格納し、意味の宣言がそれを述べる。

表は列から導かれる結果の記録であり、正本はカタログである。Volatilityの版を変えて`columns.json`を作り直すと、`datetime`の列の数が変わったCapabilityはパターンが変わる。

### 変換例

参照イメージの`windows.pslist.PsList`の先頭行（Volatilityの出力は`[4, 0, "System", 169917373022272, 113, UnreadableValue, NotApplicableValue, false, 2026-08-19T01:39:20+00:00, NotApplicableValue, "Disabled"]`）は次のようになる。

| カラム                | 値                                                                                                   |
| --------------------- | ---------------------------------------------------------------------------------------------------- |
| `source_plugin`       | `windows.pslist.PsList`                                                                              |
| `row_index`           | `0`                                                                                                  |
| `tree_depth`          | `0`                                                                                                  |
| `parent_row_index`    | null                                                                                                 |
| `pid`                 | `4`                                                                                                  |
| `ppid`                | `0`                                                                                                  |
| `image_file_name`     | `System`                                                                                             |
| `offset_v`            | `0x00009a89f8a90040`                                                                                 |
| `threads`             | `113`                                                                                                |
| `handles`             | null                                                                                                 |
| `session_id`          | null                                                                                                 |
| `wow64`               | `0`                                                                                                  |
| `details`             | `{"absent": {"handles": "Unreadable", "session_id": "NotApplicable", "exit_time": "NotApplicable"}}` |

`File output`列は除かれる。`vol_windows_processes`は`datetime`の列（`CreateTime`・`ExitTime`）を2つ持つためパターンBであり、上表は親`mem_rows`の行である。子は`create_time`の1行（`timestamp`が`2026-08-19T01:39:20.000000Z`、`timestamp_unix_ms`が`1787103560000`、`time_kind`が`create_time`、`action`がnull）だけで、`exit_time`は欠けているため子にならない。

---

## 10.2 EventLog系

### event_timeline

Hayabusaの出力を基準に定義する。行の同一性・`source_file`・`rule_id`・`level`の扱いの判断の経緯はADR-0137。同一Capabilityに複数Runnerを割り当てる場合、ツールごとにJSONフィールド名が異なってもRunner側アダプタで本スキーマのcanonicalカラムへ正規化する。未対応・余剰の入力フィールドは`details`へ保持し、`records`のカラム定義は拡張しない。

| カラム名            | 型      | 備考                                                                                                                                                                                      |
| ------------------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `timestamp`         | TEXT    | ISO 8601 datetime                                                                                                                                                                         |
| `timestamp_unix_ms` | INTEGER | `timestamp`から導出したepoch milliseconds                                                                                                                                                 |
| `action`            | TEXT    | null許容（ルール型イベントは通常null）                                                                                                                                                    |
| `level`             | TEXT    | critical / high / medium / low / info / unknown。検知ルールの重大度。null許容（evtx_dump由来、すなわち検知ルールの評価を経ないレコード）。ツール表記からの写像は「channelとlevelの正規化」節を正本とする |
| `channel`           | TEXT    | EVTXのチャネル名。Windowsが記録する完全名を格納する（`Security`、`Microsoft-Windows-TerminalServices-RDPClient/Operational`等）。同節を正本とする |
| `event_id`          | INTEGER |                                                                                                    |
| `record_id`         | INTEGER | EVTXレコード番号（`EventRecordID`）。null許容（観測不能）                                          |
| `source_file`       | TEXT    | レコードを読んだEVTXファイルのパス（アーティファクト内の相対パス。本章「共通規約」）                |
| `rule_title`        | TEXT    | 検知ルール名, null許容                                                                             |
| `rule_id`           | TEXT    | 検知ルールのID（Hayabusaの`RuleID`）。null許容（evtx_dump由来）                                    |
| `computer`          | TEXT    |                                                                                                    |
| `process_id`        | INTEGER | 10進の数と、`0x`で始まる16進の文字列（Security 4624の`ProcessId`の`0x1f4`等）を同じ整数にする（`0x1f4`→500）。null許容（記録が無い、または整数として読めない） |
| `subject_user`      | TEXT    | 操作を行った主体アカウント。「正規化ディメンション」節を正本とする                                 |
| `target_user`       | TEXT    | 操作の対象となったアカウント。同上                                                                 |
| `src_ip`            | TEXT    | 送信元IPアドレス。同上                                                                             |
| `src_host`          | TEXT    | 送信元の端末名。同上                                                                               |
| `dst_ip`            | TEXT    | 宛先IPアドレス。同上                                                                               |
| `dst_host`          | TEXT    | 宛先の端末名。同上                                                                                 |
| `target_resource`   | TEXT    | アクセス先のサービス・共有など。同上                                                               |
| `details`           | TEXT    | 共通仕様に従う。格納する元フィールドは下表                                                                                                                                                |

`UNIQUE(_host_id, _artifact_id, _source, source_file, record_id, rule_id)`。

1行の同一性は「どのEVTXレコードを、どの観点で観測したか」で決まる。`(source_file, record_id)`がEVTXレコード自身を指し、`rule_id`が同一レコードに対する複数の検知ルール一致を分離する。Hayabusaは検知ルール1件につき1行を出力するため、同一レコードが複数ルールに一致すると`rule_title`・`rule_id`・`level`のみが異なる複数行になる。

レコードを`channel`ではなく`source_file`で区別するのは、同じチャネルのEVTXファイルが1つのアーティファクトに複数ありうるためである（`Security.evtx`とアーカイブの`Archive-Security-*.evtx`等）。`record_id`はファイルをまたいで一意とは限らない（同じログの写しや切り出し、別のPCから集めたログ）。`channel`で区別すると、番号が重なる一方が重複として失われる。windows-2025の2つの消去方法では、消去の後も番号が続いた（`event_log_coverage`の節）。ほかの版やログの作り直しは確かめていないので、番号がファイル間で重ならないことは前提にしない。検知ルールを`rule_title`ではなく`rule_id`で区別するのは、題名の同じ別のルールがありうるためである。

`timestamp`・`event_id`・`computer`・`channel`はレコードの属性であって識別子ではないため、キーに含めない。Windowsは同一の100ns刻みに複数レコードを書き込むことがあり（例: `4624`と`4672`の対、連続する`4648`）、これらをキーとすると別レコードが誤って1行へ潰れる。

`rule_id`がnullとなるevtx_dump由来のレコードでは、SQLiteがUNIQUEインデックス内のNULLを互いに異なる値として扱うため本制約は発火しない。evtx_dumpは1レコードにつき1行のみを出力し`(source_file, record_id)`が一意であることが保証されるため、分離すべき重複がそもそも存在しない。この非対称性は許容し、`rule_id`へ合成値を詰めることはしない（`level`と同じく、検知ルール評価を経ていないことをnullで表す）。

### 解析結果フィールド名とカラムの対応

| カラム名            | Hayabusa                                          | evtx_dump                                                                       |
| ------------------- | ------------------------------------------------- | ------------------------------------------------------------------------------- |
| `timestamp`         | Timestamp                                         | SystemTime                                                                      |
| `timestamp_unix_ms` |                                                   |                                                                                 |
| `action`            | null                                              | null                                                                            |
| `level`             | Level（略記を含む。「channelとlevelの正規化」節） | null                                                                            |
| `channel`           | Channel（`-b`付与により完全名。同節）             | Channel                                                                         |
| `event_id`          | EventID                                           | EventID                                                                         |
| `record_id`         | RecordID                                          | System.EventRecordID                                                            |
| `source_file`       | EvtxFile                                          | 読んだEVTXファイル                                                              |
| `rule_title`        | RuleTitle                                         | null                                                                            |
| `rule_id`           | RuleID                                            | null                                                                            |
| `computer`          | Computer                                          | Computer                                                                        |
| `process_id`        | null                                              | ProcessId                                                                       |
| `subject_user`      | 「正規化ディメンション」節（`AllFieldInfo`） | 「正規化ディメンション」節                                                      |
| `target_user`       | 同上 | 同上                                                                            |
| `src_ip`            | 同上 | 同上                                                                            |
| `src_host`          | 同上 | 同上                                                                            |
| `dst_ip`            | 同上 | 同上                                                                            |
| `dst_host`          | 同上 | 同上                                                                            |
| `target_resource`   | 同上 | 同上                                                                            |
| `details`           | Details, ExtraFieldInfo, MitreTactics, OtherTags  | EventData, UserData, Level（`raw_event_level`として保持。表記ルールは下記参照） |

Hayabusa側の`details`は、元フィールド名をそのままキーとし、値は元のJSON型（オブジェクト・配列・文字列）を保ったまま格納する。取得できなかったキーは含めない。

```text
{"Details": {"User": "alice"}, "ExtraFieldInfo": {"LogonType": 3}, "MitreTactics": ["Execution"], "OtherTags": ["TagA"]}
```

値の中の改行・タブは、Hayabusa 4.0以上（8章「Hayabusaの起動（HayabusaRunner）」）の出力どおり、本物の改行（CR・LF）・タブとして格納する。Hayabusaは`Details`の値の先頭と末尾の改行を取り除く。Hayabusa 3.xは、これらを`\r\n`・`\t`という見える文字の並び（バックスラッシュと英字）で書いており、先頭と末尾の改行も残していた。3.xで解析したケースを再解析すると、同じ記録でも`details`の値が変わる。再解析は`HayabusaRunner`の行をすべて入れ替える（8章「normalized.sqliteマージ規約」）ため、3.xと4.xの値が混ざることはない。一意キーを構成するカラムは変わらないため、どの記録をどのルールで観測した行かという対応は、再解析の前後で保たれる。

`level`はHayabusaの検知ルール重大度を表す軸であり、ルール評価を行わないevtx_dumpは対応するフィールドを持たない。evtx_dump由来のレコードの`level`はnullとする。ETWログ自体の重大度（ログの属性）と検知ルールの重大度（評価結果）という意味の異なる2軸を`level`で混同しないための措置であり、evtx_dumpの生`Level`（ETW標準の0-255の整数値）は`details`へ`raw_event_level`キーとして保持する。

`raw_event_level`の値表記は以下で固定する。

- `winmeta.xml`で標準定義されている`0`-`5`: `"<値> (<標準名>)"`形式（例: `4 (Information)`）。`0`=LogAlways, `1`=Critical, `2`=Error, `3`=Warning, `4`=Information, `5`=Verbose（<https://github.com/microsoft/perfview/blob/main/src/related/EventRegister/winmeta.xml>）
- `6`以上: 標準名を持たないため数値のみ（例: `10`）。provider独自のカスタムレベルである可能性があり、`Undefined`等の固定ラベルは付与しない
- 値の型: 範囲に関わらず常にJSON文字列型（`"4 (Information)"`、`"10"`）。数値として比較する場合はMCPサーバー側で`CAST(json_extract(details, '$.raw_event_level') AS INTEGER)`等により先頭の数値部分を抽出する

```text
{"raw_event_level": "4 (Information)", "EventData": {"SubjectUserSid": "S-1-5-18", "SubjectUserName": "LAPTOP01$"}}
{"raw_event_level": "10", "EventData": {"SubjectUserSid": "S-1-5-18", "SubjectUserName": "LAPTOP01$"}}
```

`EventData`と`UserData`はイベント定義によって排他的に現れる。`Security` 1102（監査ログのクリア）、`System` 104（ログのクリア）、RDP関連チャネルの各イベントは`UserData`側に値を持つため、`EventData`のみを取り込むと実行者・接続元が失われる。`EvtxDumpRunner`は両方を取り込み、`details.EventData` / `details.UserData`として元の入れ子構造のまま保持する。存在しない側のキーは作らない。

`UserData`内のラッパー要素（`LogFileCleared`、`EventXML`等）は展開せずそのまま保持する。要素名はイベント定義ごとに異なり、除去すると元のXML構造との対応が失われるためである。

evtx_dumpはWindowsのメッセージテーブル解決を行わないため、`details.EventData`の値に`msobjs.dll`由来の`%%NNNN`参照コードが生のまま残ることがある（例: `"ImpersonationLevel": "%%1833"`）。`EvtxDumpRunner`は`EventData`内の文字列値（ネストしたオブジェクト・配列を含む）を再帰的に走査し、検証済みの既知コードのみを`"<文字列> (%%NNNN)"`形式（例: `"Impersonation (%%1833)"`）へ展開する。未知のコードは生の`%%NNNN`のまま残す。対応表は網羅的ではなく、Microsoft公式ドキュメントおよび`msobjs.dll`抽出情報で値が一致した検証済みの部分集合のみを保持する（実装: `atoami/runners/evtx/common.py`の`EVTX_PERCENT_CODE_TABLE`）。

#### channelとlevelの正規化

`channel`と`level`はツール非依存の固定語彙であり、Runnerが書き込み時に写像する。読み出し側での表記の吸収は行わない（「IPアドレス値の正規化」と同じ理由）。

`channel`はWindowsが記録する完全なチャネル名を格納する。Hayabusaは既定で`rules/config/channel_abbreviations.txt`の略記（`Security` → `Sec`、`Microsoft-Windows-TerminalServices-RDPClient/Operational` → `RDP-Cli`）へ置き換えるため、`HayabusaRunner`は必ず`-b`（`--disable-abbreviations`）を付与して実行する。2つのRunnerが同一のチャネルへ別の表記を書くと、`summarize_records`の`GROUP BY channel`が同一チャネルを2グループへ分け、Runnerをまたいだ照合もできなくなる。理由と却下した代替案はADR-0017。

`level`は下表で写像する。Hayabusaは`-b`の有無で綴りが変わるため、Runnerは両方の綴りを受理する。これにより`-b`の有無は`channel`にのみ現れ、`level`はどちらでも正しい値を持つ。表にない値は`unknown`とする。`unknown`はHayabusaが表に無い重大度を出力したことだけを表す。

| `level`    | Hayabusa（略記） | Hayabusa（`-b`） |
| ---------- | ---------------- | ---------------- |
| `critical` | `crit`           | `critical`       |
| `high`     | `high`           | `high`           |
| `medium`   | `med`            | `medium`         |
| `low`      | `low`            | `low`            |
| `info`     | `info`           | `informational`  |


### 正規化ディメンション（subject_user / target_user / src_ip / src_host / dst_ip / dst_host / target_resource）

イベントログ調査では「誰が」「どのアカウントに」「どこから」「どこへ」（それぞれアドレス・端末名）「どのサービス・共有へ」を軸に件数を見たい。これらの値は`EventData`または`UserData`内に存在するが、フィールド名がイベントごとに異なり、表記揺れとセンチネル値を含むため、生値のままでは集計できない。そこでRunnerが書き込み時に一度だけ正規化し、canonicalカラムとして保持する。

集約結果は永続化しない。集約はMCPの`summarize_records`（`docs/mcp/07-tool-catalog.md`）が本カラムに対して実行時にGROUP BYする。集約軸ごとにCapabilityを増やさないための設計であり、事前集約Capabilityを設けない理由でもある（本章「イベント件数の集約」）。

これらのカラムは`event_timeline`のUNIQUE制約に含めない。値が欠けるレコードが常態であり、SQLiteはUNIQUEインデックス内のNULLを互いに異なる値として扱うため、キーに含めると重複排除が機能しなくなる。

#### 抽出元フィールド

`(channel, event_id)`の組で抽出元を決定する。Event IDはチャネル内でのみ一意であり、フィールド名だけで判定すると誤った値を拾うためである（例: `ServiceName`はSecurityチャネルの4769では対象サービスだが、Systemチャネルの7045ではWindowsサービス名を指す）。

本表はEvtxDumpRunnerが`details.EventData`または`details.UserData`から抽出する場合の対応を定める。HayabusaRunnerは同じ対応表と下記の規則を、出力の`AllFieldInfo`（元の項目名を持つ平らなオブジェクト。`EventData`と`UserData`を区別しない）に適用する（ADR-0268）。`AllFieldInfo`は`details`に残さない。集計（`count`・`correlation`）ルールの行は`AllFieldInfo`が`{"": ""}`で、これらのカラムはすべて`null`となる。Hayabusaの行は規則に当たったイベントだけで、1レコードに当たった規則の数だけ同じ値の行になるため、件数の母数にはevtx_dumpの行を使う。

「取得元」列は`details`配下のどちらの入れ子を参照するかを示す。`subject_user`と`target_user`の割り当ては本節末尾の「主体と対象の割り当て規則」に従う。

##### 認証・ログオン

| channel  | event_id | 内容                          | 取得元    | `subject_user`    | `target_user`      | `src_ip`    | `target_resource`    |
| -------- | -------- | ----------------------------- | --------- | ----------------- | ------------------ | ----------- | ------------------ |
| Security | 4624     | ログオン成功                  | EventData | `SubjectUserName` | `TargetUserName`   | `IpAddress` | null               |
| Security | 4625     | ログオン失敗                  | EventData | `SubjectUserName` | `TargetUserName`   | `IpAddress` | null               |
| Security | 4634     | ログオフ                      | EventData | null              | `TargetUserName`   | null        | null               |
| Security | 4647     | ユーザー起点のログオフ        | EventData | null              | `SubjectUserName`※ | null        | null               |
| Security | 4648     | 明示的資格情報でのログオン    | EventData | `SubjectUserName` | `TargetUserName`   | `IpAddress`§ | null               |
| Security | 4672     | 特権割り当て                  | EventData | null              | `SubjectUserName`※ | null        | null               |
| Security | 4768     | Kerberos TGT要求              | EventData | null              | `TargetUserName`   | `IpAddress` | null               |
| Security | 4769     | Kerberos サービスチケット要求 | EventData | null              | `TargetUserName`   | `IpAddress` | `ServiceName`      |
| Security | 4771     | Kerberos 事前認証失敗         | EventData | null              | `TargetUserName`   | `IpAddress` | null               |
| Security | 4776     | NTLM 資格情報検証             | EventData | null              | `TargetUserName`   | null        | null               |

4647は`TargetUserName`を持たず`SubjectUserName`のみを記録する。自分自身に対する操作であり、ログオン／ログオフを同一の軸で追えるようにするため`target_user`へ採る。4672も同様に、特権を割り当てられたアカウント自身が`SubjectUserName`に入る。

##### 横展開（RDP・共有アクセス）

| channel                                                                | event_id | 内容                                 | 取得元    | `subject_user`    | `target_user` | `src_ip`        | `target_resource` |
| ---------------------------------------------------------------------- | -------- | ------------------------------------ | --------- | ----------------- | ------------- | --------------- | --------------- |
| Security                                                               | 4778     | セッション再接続                     | EventData | null              | `AccountName` | `ClientAddress` | null            |
| Security                                                               | 4779     | セッション切断                       | EventData | null              | `AccountName` | `ClientAddress` | null            |
| Security                                                               | 5140     | ネットワーク共有アクセス             | EventData | `SubjectUserName` | null          | `IpAddress`     | `ShareName`     |
| Security                                                               | 5145     | 共有オブジェクトへのアクセスチェック | EventData | `SubjectUserName` | null          | `IpAddress`     | `ShareName`     |
| Microsoft-Windows-TerminalServices-RemoteConnectionManager/Operational | 1149     | RDP ユーザー認証成功                 | UserData  | null              | `Param1`      | `Param3`        | null            |
| Microsoft-Windows-TerminalServices-LocalSessionManager/Operational     | 21       | RDP セッションログオン成功           | UserData  | null              | `User`        | `Address`       | null            |
| Microsoft-Windows-TerminalServices-LocalSessionManager/Operational     | 24       | RDP セッション切断                   | UserData  | null              | `User`        | `Address`       | null            |
| Microsoft-Windows-TerminalServices-LocalSessionManager/Operational     | 25       | RDP セッション再接続                 | UserData  | null              | `User`        | `Address`       | null            |
| Microsoft-Windows-RemoteDesktopServices-RdpCoreTS/Operational          | 131      | RDP の接続の受け付け                 | EventData | null              | null          | `ClientIP`‡     | null            |
| Microsoft-Windows-RemoteDesktopServices-RdpCoreTS/Operational          | 139      | RDP のセキュリティ層のエラーでの切断 | EventData | null              | null          | `IPString`      | null            |

‡ 131の`ClientIP`は`192.0.2.1:39550`・`[192.0.2.1]:63121`のように接続元のポートを含む。「値の正規化」の規則でポートと角括弧を外してアドレスだけを`src_ip`へ採る。ポートを含む生値は`details`に残る。

共有アクセス（5140 / 5145）は`subject_user`が共有へアクセスした主体、`target_resource`がアクセス先の共有を表す。対象となるアカウントは存在しないため`target_user`は`null`とする。

RDP関連イベントの`Param1`（1149）と`User`（21 / 24 / 25）は`DOMAIN\user`形式または`user`単独で現れる。「値の正規化」節の`DOMAIN\user`規則をそのまま適用する。1149の`Param2`（ドメイン）は正規化カラムへ昇格させず`details`に残す。

##### サービス

| channel  | event_id | 内容                           | 取得元    | `subject_user`    | `target_user`    | `src_ip` | `target_resource` |
| -------- | -------- | ------------------------------ | --------- | ----------------- | ---------------- | -------- | --------------- |
| Security | 4697     | サービスのインストール（監査） | EventData | `SubjectUserName` | `ServiceAccount` | null     | null            |
| System   | 7045     | サービスのインストール         | EventData | null              | `AccountName`    | null     | null            |

`target_user`にはサービスの実行アカウントを採る。7045はインストールを実行した主体を記録しないため`subject_user`は`null`となる。実行主体まで追う場合は監査が有効なホストの4697を用いる。

`ServiceName`（4697 / 7045）と`ImagePath`・`ServiceFileName`は`target_resource`へ採らない。この列は「アクセス先のサービス・共有」を表す軸であり、ローカルに登録されたWindowsサービス名は別の概念である。生値は`details`に残る。これは`(channel, event_id)`をキーとする理由そのものでもある（Security 4769の`ServiceName`は`target_resource`へ採る）。

サービスの削除に対応する標準イベントはWindowsに存在しない。レジストリ監査（`registry_entries`）で追う領域とし、本表では扱わない。

##### アカウント・グループ管理

| channel  | event_id | 内容                                   | 取得元    | `subject_user`    | `target_user`    | `src_ip` | `target_resource` |
| -------- | -------- | -------------------------------------- | --------- | ----------------- | ---------------- | -------- | --------------- |
| Security | 4720     | ユーザーアカウント作成                 | EventData | `SubjectUserName` | `TargetUserName` | null     | null            |
| Security | 4722     | ユーザーアカウント有効化               | EventData | `SubjectUserName` | `TargetUserName` | null     | null            |
| Security | 4725     | ユーザーアカウント無効化               | EventData | `SubjectUserName` | `TargetUserName` | null     | null            |
| Security | 4726     | ユーザーアカウント削除                 | EventData | `SubjectUserName` | `TargetUserName` | null     | null            |
| Security | 4738     | ユーザーアカウント変更                 | EventData | `SubjectUserName` | `TargetUserName` | null     | null            |
| Security | 4767     | ユーザーアカウントのロック解除         | EventData | `SubjectUserName` | `TargetUserName` | null     | null            |
| Security | 4728     | グローバルグループへのメンバー追加     | EventData | `SubjectUserName` | `MemberName`†    | null     | null            |
| Security | 4729     | グローバルグループからのメンバー削除   | EventData | `SubjectUserName` | `MemberName`†    | null     | null            |
| Security | 4732     | ローカルグループへのメンバー追加       | EventData | `SubjectUserName` | `MemberName`†    | null     | null            |
| Security | 4733     | ローカルグループからのメンバー削除     | EventData | `SubjectUserName` | `MemberName`†    | null     | null            |
| Security | 4756     | ユニバーサルグループへのメンバー追加   | EventData | `SubjectUserName` | `MemberName`†    | null     | null            |
| Security | 4757     | ユニバーサルグループからのメンバー削除 | EventData | `SubjectUserName` | `MemberName`†    | null     | null            |

† グループメンバー操作では`TargetUserName`が**グループ名**を指し、追加・削除された対象は`MemberName`に入る。`target_user`には`MemberName`を採り、`MemberName`が空でSIDのみが`MemberSid`に入る場合は`MemberSid`へフォールバックする。グループ名は正規化カラムへ昇格させず`details`に残す。

##### ログ操作

| channel  | event_id | 内容                 | 取得元   | `subject_user`    | `target_user` | `src_ip` | `target_resource` |
| -------- | -------- | -------------------- | -------- | ----------------- | ------------- | -------- | --------------- |
| Security | 1102     | 監査ログのクリア     | UserData | `SubjectUserName` | null          | null     | null            |
| System   | 104      | イベントログのクリア | UserData | `SubjectUserName` | null          | null     | null            |

104の`Channel`フィールド（クリアされたログの名前）は正規化カラムへ昇格させず`details`に残す。`records.channel`はイベント自身が記録されたチャネル（`System`）であり、両者を混同しない。

##### WMI

| channel                                    | event_id | 内容                            | 取得元   | `subject_user` | `target_user` | `src_ip`        | `target_resource` |
| ------------------------------------------ | -------- | ------------------------------- | -------- | -------------- | ------------- | --------------- | --------------- |
| Microsoft-Windows-WMI-Activity/Operational | 5858     | WMI操作の失敗                   | UserData | `User`         | null          | null            | null            |
| Microsoft-Windows-WMI-Activity/Operational | 5859     | 永続サブスクリプションのESS起動 | UserData | `User`         | null          | null            | null            |
| Microsoft-Windows-WMI-Activity/Operational | 5860     | 一時サブスクリプションの登録    | UserData | `User`         | null          | null            | null            |

`User`は当該WMI操作を実行したアカウントであり、割り当て規則3（単一アカウント・操作主体）により`subject_user`へ採る。操作の対象となるアカウントは存在しないため`target_user`は`null`とする。

`ClientMachine`はWMIクライアントが動作したホスト名であり、`src_host`へ採る（下記「送信元の端末名と宛先」）。リモートWMIは横展開の常套手段であり、この値が本ログで唯一の発信元情報である。ローカル実行では自ホスト名が入るが、これはSecurity 4624の`IpAddress`にループバックが入るのと同じ扱いとし、畳まない。

`5859`の`User`は実データでSID文字列（`S-1-5-32-544`）で記録される場合がある。`DOMAIN\user`規則は区切り文字がないため適用されず、SIDがそのまま格納される。アカウント名とSIDが同一カラムに混在するため、集計時は両方の表記を想定する。

**5857（プロバイダ起動）と5861（永続サブスクリプションのバインド）は本表に含めない。** 5857は`ProviderName` / `HostProcess` / `ProviderPath`のみ、5861は`Namespace` / `ESS` / `CONSUMER` / `PossibleCause`のみを記録し、アカウントもクライアントも持たないため、行を設けてもこれらのカラムはすべて`null`になる既定と変わらない。両イベント自体は他のイベントと同様に`event_timeline`のレコードとして取り込まれ、上記フィールドは`details.UserData`に保持される。

5861の`CONSUMER`（`NTEventLogEventConsumer="SCM Event Log Consumer"`形式）を`target_resource`へ採らないのは、System 7045の`ServiceName`と同じ理由による。この列は「アクセス先のサービス・共有」を表す軸であり、ローカルに登録されたWMIコンシューマは別の概念である。

`Microsoft-Windows-WMI-Activity/Operational`の`UserData`はイベントごとに異なるラッパー要素（`Operation_ClientFailure`・`Operation_EssStarted`・`Operation_TemporaryEssStarted`等）を持つ。抽出はラッパー名を前提とせず1段降りて照合する（本節冒頭の「取得元」列の規約）。

本チャネルはWMI永続化の登録時点を記録するが、CIMリポジトリを解析する`wmi_subscriptions`（10.7節）とは網羅範囲が異なる。ログはローテートで失われる一方、リポジトリには現存するサブスクリプションのみが残るため、両者は補完関係にある。

##### 送信元の端末名と宛先（src_host / dst_ip / dst_host）

送信元と宛先は、アドレスと端末名の対（`src_ip`・`src_host`・`dst_ip`・`dst_host`）で表す。`src_host`・`dst_ip`・`dst_host`は次の表と、その下に書くSecurity 5156・5157のイベントから採り、ほかのイベントでは`null`である。`target_resource`には、この4つに入らないサービス名・共有名を残す。アドレスを記録しないログオン（NTLMの4625・4776等）は、`src_host`で発信元を集計できる。

| channel                                                  | event_id | 内容                       | 取得元    | `src_host`        | `dst_ip`             | `dst_host`           |
| -------------------------------------------------------- | -------- | -------------------------- | --------- | ----------------- | -------------------- | -------------------- |
| Security                                                 | 4624     | ログオン成功               | EventData | `WorkstationName` | null                 | null                 |
| Security                                                 | 4625     | ログオン失敗               | EventData | `WorkstationName` | null                 | null                 |
| Security                                                 | 4648     | 明示的資格情報でのログオン | EventData | null              | `IpAddress`§         | `TargetServerName`   |
| Security                                                 | 4776     | NTLM 資格情報検証          | EventData | `Workstation`     | null                 | null                 |
| Security                                                 | 4778     | セッション再接続           | EventData | `ClientName`      | null                 | null                 |
| Security                                                 | 4779     | セッション切断             | EventData | `ClientName`      | null                 | null                 |
| Security                                                 | 4797     | 空のパスワードの有無の照会 | EventData | `Workstation`     | null                 | null                 |
| Microsoft-Windows-WMI-Activity/Operational               | 5858     | WMI操作の失敗              | UserData  | `ClientMachine`   | null                 | null                 |
| Microsoft-Windows-WMI-Activity/Operational               | 5860     | 一時サブスクリプションの登録 | UserData  | `ClientMachine`   | null                 | null                 |
| Microsoft-Windows-TerminalServices-RDPClient/Operational | 1024     | RDPクライアントの接続の開始 | EventData | null              | `Value`¶             | `Value`¶             |
| Microsoft-Windows-TerminalServices-RDPClient/Operational | 1102     | RDPクライアントの接続先    | EventData | null              | `Value`¶             | null                 |

§ 4648の`IpAddress`の意味は`TargetServerName`で変わる。`localhost`（大文字小文字を区別しない）の行では接続元のアドレスであり`src_ip`へ採る。別の名前の行では接続先のアドレスであり`dst_ip`へ採る。`TargetServerName`が無い・空・`-`の行は、どちらか分からないため`src_ip`にも`dst_ip`にも採らない（値は`details`に残る）。`IpPort`は`details`に残す。`dst_host`は`localhost`を含めて`TargetServerName`の値を採る。`TargetInfo`はどの列にも採らない。

¶ 1024は`Name`が`Server Name`の行だけを対象とし、`Value`がIPアドレスとして解釈できれば`dst_ip`、できなければ`dst_host`へ採る。1102は`Name`が`ServerAddress`の行の`Value`を`dst_ip`へ採る（解釈できない値も「解釈不能値の保持」で残す）。

Security 5156（接続の許可）・5157（接続の遮断）は、`SourceAddress`を`src_ip`、`DestAddress`を`dst_ip`へ採り、ほかの正規化カラムは`null`とする。`Direction`を使わず、イベントの欄をそのまま対応させる。実機で確かめたTCPの2例（2026-12-17。受信の5157と外向きの5156）では、Sourceが接続を始めた側だった。ほかの場合にそう読めるかは確かめていない。ポートは`details`に残る。

4797は本表にだけあり、ほかの正規化カラムは`null`のままとする。ローカルの操作では自ホストの名前が入るが、`src_ip`のループバックと同じ扱いとし、畳まない。Sysmon 3も送信元と宛先を持つが、実物で確かめていないため採らない。

##### 主体と対象の割り当て規則

`subject_user`は操作を行った主体、`target_user`は操作の対象となったアカウントを表す。フィールド名ではなくイベントの意味で割り当てる。

1. 主体と対象の双方を記録するイベントは、それぞれを両カラムへ採る（4720、4697 等）
2. 単一のアカウントしか記録せず、そのアカウントが**操作の対象**であるイベントは`target_user`へ採る。フィールド名が`SubjectUserName`であっても同様とする（4647、4672。表中の※）
3. 単一のアカウントしか記録せず、そのアカウントが**操作を行った主体**であるイベントは`subject_user`へ採る（1102、104、5140、5145）
4. 主体を記録しないイベントの`subject_user`は`null`とする（7045、RDP関連、Kerberos関連）

規則2と3を分ける基準は「そのアカウントに何かが起きたのか、そのアカウントが何かをしたのか」である。この区別により、`group_by=["subject_user"]`は「侵害されたアカウントがどの操作を実行したか」を、`group_by=["target_user"]`は「どのアカウントが標的になったか」を、それぞれ一貫した意味で返す。

表に無い`(channel, event_id)`では、これらのカラムはすべて`null`とする。表の網羅性は要求しない。新しいイベント種別への対応は本表への追記で行い、対応前も生値は`details`に残るため情報は失われない。

#### 値の正規化

抽出した生値には以下を順に適用する。

| 対象                           | 規則                                                                                             |
| ------------------------------ | ------------------------------------------------------------------------------------------------ |
| 全カラム共通                   | 前後の空白を除去する。`-`（EVTXの「値なし」センチネル）および空文字は`null`とする                |
| `src_ip` / `dst_ip`            | 共通規約「IPアドレス値の正規化」に従う                                                           |
| `src_ip`（RdpCoreTS 131）      | 共通規約の前に、`[<アドレス>]:<ポート>`と`<IPv4>:<ポート>`からアドレスを取り出す。取り出すのは、アドレスがIPアドレスとして解釈でき、ポートが0〜65535の数字の場合だけで、ほかは元の値を保持する |
| `src_host` / `dst_host`        | 全カラム共通の規則だけを適用する。大文字小文字・ドメイン部は元の表記を保持する                   |
| `subject_user` / `target_user` | `DOMAIN\user`形式はユーザー名部分のみを採り、ドメインは`details`の生値に委ねる                   |
| `subject_user` / `target_user` | 大文字小文字は元の表記を保持する。照合はMCP側で行う                                              |
| `target_resource`                | 末尾の`$`を含むコンピューターアカウント名、SPN形式（`cifs/DC01.corp.local`）ともに生値を保持する |

`target_user`の大文字小文字を畳まないのは、Windowsのアカウント名照合は大文字小文字を区別しない一方、正規化して保存すると元の表記が失われ証拠性が落ちるためである。SQLiteの`COLLATE NOCASE`で照合できるため、保存側で畳む必要がない。

### event_log_coverage

`evtx_dir`の`.evtx` 1ファイルにつき1行。**そのホストのそのチャネルで、対象のUTCの区間を調べられるか**を呼び出し側が判断するための事実と、機械的な比較の結果だけを持つ。レコードが0件のファイルも、読めなかったファイルも1行にする。「古い記録が残っていない」「上書きされた」「監査が止まった」「連続している」「疑わしい」等の判断は持たない（ADR-0284）。パターンAで、時刻軸（`time_field`）は持たない。期間で絞ってから抜けを計算させないためである。

名前の`coverage`は、ログのファイルがどの期間と番号の記録を持つかを指す。`list_capabilities`の`coverage`（ソースが何を返すか）や、ad-hocの結果の`coverage`（ツールが入力をどこまで読めたか）とは別のものである。欠けを調べる主な手がかりは番号の抜けと重複で、間隔の統計は原記録を開く区間を選ぶために使う。どちらからも改ざんや途切れとは判定しない。

| カラム名 | 型 | 備考 |
| --- | --- | --- |
| `source_file` | TEXT | アーティファクト内の相対パス。`event_timeline`の`source_file`と同じ値で、`query_records`の条件にそのまま使える |
| `channel` | TEXT | レコードの`Channel`。レコードが無ければファイル名から作る（`.evtx`を除き`%4`を`/`に戻す）。複数のチャネルのレコードを持つファイルはnull |
| `channel_from` | TEXT | `records` / `file_name` |
| `channel_count` | INTEGER | レコードの`Channel`の種類の数 |
| `status` | TEXT | `empty`・`read`・`partial`・`unreadable`（下の表） |
| `file_size` | INTEGER | バイト数 |
| `header_dirty` / `header_full` | INTEGER | ファイルヘッダーのフラグ（真偽）。ヘッダーの次のレコード番号は、閉じていないログでは実際より古いので持たない |
| `record_count` | INTEGER | 出力できたレコードの数 |
| `computer_count` / `computers` | INTEGER / TEXT(JSON) | レコードの`Computer`の種類の数と、名前ごとの`{computer, count, first_record_id, last_record_id}`を100件まで |
| `time_min` / `time_min_unix_ms` / `time_max` / `time_max_unix_ms` | TEXT / INTEGER | `TimeCreated`の最小と最大 |
| `time_unknown_count` | INTEGER | 時刻の読めないレコードの数 |
| `interval_median_ms` / `interval_p95_ms` / `interval_p99_ms` | INTEGER | 時刻順（番号順ではない）に並べた隣り合うレコードの間隔の、中央値・95%点・99%点（ミリ秒）。下の「間隔の統計」 |
| `longest_interval_ms` | INTEGER | その間隔の最大（ミリ秒） |
| `longest_interval_start` / `longest_interval_end` | TEXT | 最長の区間の前後のレコードの時刻 |
| `record_id_comparable` | INTEGER | 番号の比較を行ったか（真偽）。偽は、同じ番号を異なる`Computer`が持つので比べなかったことを示す。真はその衝突が無いので比べたことだけを示し、番号が1つの系列であることは確認していない。下の「番号を比べる単位」 |
| `first_record_id` / `first_record_time` | INTEGER / TEXT | `EventRecordID`が最小の番号と、その番号の最も早い時刻 |
| `last_record_id` / `last_record_time` | INTEGER / TEXT | 最大の番号と、その番号の最も遅い時刻。番号順の両端の時刻は、`time_min`・`time_max`と一致するとは限らない（時計の変更） |
| `record_id_unknown_count` | INTEGER | 番号の読めないレコードの数。0以上2^63未満でない番号（負の値と、列に入らない大きな値）を持つレコードも数え、番号の比較から除く |
| `duplicate_record_id_count` | INTEGER | 同じ番号の2件目以降の数 |
| `missing_record_id_count` / `record_id_gap_count` | INTEGER | 両側が同じ`Computer`のレコードである抜けの、無い番号の数と範囲の数。複数のチャネルの番号の数の合計が列に入らなければ、番号の数だけをnullとする（範囲の数は入り、`record_id_comparable`は真。0件でも、比べていないのでもない） |
| `cross_computer_gap_count` | INTEGER | 両側の`Computer`が異なる抜けの範囲の数。上の2列に含めない |
| `record_id_gaps` | TEXT(JSON) | 両方の抜けを番号順に100件まで。`{channel, after_record_id, after_time, after_computer, before_record_id, before_time, before_computer, missing}` |
| `time_reversal_over_1s_count` | INTEGER | 番号順で、直前の番号より時刻が1秒（1000ミリ秒）を超えて戻る箇所の数。1秒以下の戻りは数えない |
| `max_time_reversal_ms` | INTEGER | その戻り幅の最大（ミリ秒）。無ければnull |
| `time_reversals` | TEXT(JSON) | 番号順に100件まで。`{channel, record_id, time, computer, previous_record_id, previous_time, previous_computer, milliseconds}` |
| `header_time_compared_count` | INTEGER | レコードヘッダーの時刻と`TimeCreated`を比べたレコードの数。下の「ヘッダーの時刻との比較」。`unreadable`では、この4列はすべてnull |
| `header_time_gap_count` | INTEGER | そのうち、2つの時刻が1秒（1000ミリ秒）以上違うレコードの数。1件も比べていなければnull |
| `max_header_time_gap_ms` | INTEGER | その差の絶対値の最大（ミリ秒）。無ければnull |
| `header_time_gaps` | TEXT(JSON) | ヘッダーの番号順に100件まで。`{header_record_id, record_id, time, header_time, milliseconds}`。`milliseconds`はヘッダー−`TimeCreated`で符号を持つ |
| `chunk_count` / `damaged_chunk_count` / `zero_chunk_count` | INTEGER | レコードの署名を持つ64 KiBの位置の数、署名が無く0でもない位置の数、全部0の位置の数（未使用か、取り出せなかったページ） |
| `unreadable_record_count` | INTEGER | チャンクのヘッダーが示す数に対して出力されなかったレコードの数。数えられなければnull。`zero_chunk_count`が1以上なら下限である（`evtx_dump.records`の`coverage.records`と同じ突き合わせ。`docs/mcp/06-evidence-access.md`「結果の網羅性」）。ただしレコードは`EventRecordID`ではなくヘッダーの番号でチャンクに割り当てる（下の「チャンクの番号の範囲」） |

`status`は上から順に当てる。

| 値 | 条件 |
| --- | --- |
| `unreadable` | EVTXのファイルヘッダーが無い、または`evtx_dump`が失敗した。件数と番号の列はnull |
| `partial` | `evtx_dump`が終了コード3、壊れた・途中で切れたチャンクがある、または`unreadable_record_count`が1以上か数えられない |
| `empty` | レコードが0件で、64 KiBの位置が1つ以上あり、そのすべてがレコードの署名を持ち、どれもレコードを持たない |
| `partial` | レコードが0件で、上の`empty`の条件を満たさない（全部0の位置がある、位置が無い） |
| `read` | それ以外 |

- **番号の抜けは、時間帯の欠けとは限らない。** 読めなかったチャンクでも抜けになる。`status`と併せて読む
- **`empty`が示すのは、このファイルにレコードが無いことだけである。** 期間に何も起きなかったことではない
- **ログを消去した後も`EventRecordID`が続く例がある**（windows-2025で、`wevtutil cl`と`EventLogSession.ClearLog`の後と、循環の上書きの後を確かめた）。消去の後も上書きの後も「1より後から始まり、途中の抜けは無い」という同じ形になる。最初の番号が1より大きいことが示すのは、それより前の番号のレコードがこのファイルに無いことだけである。消去の判断には1102・104等の別の記録が要る。自動で退避したログ（`Archive-<チャネル>-<日時>.evtx`）の後の番号は確かめていない。列の定義はこれに依存せず、退避したファイルは同じチャネルの別のファイルとして1行になる

#### チャンクの番号の範囲

チャンクのヘッダーが示す番号の範囲は、レコードヘッダーの番号の範囲である。`wevtutil epl`で書き出したログや加工したログはヘッダーの番号を1から振り直すので、`EventRecordID`で割り当てると欠けの無いファイルが数えられない（公開の試料で2つの番号が違う586ファイルのうち585）。そこで`Record`の行の番号で割り当てる。番号の抜け・重複・逆行は、これまでどおり`EventRecordID`で比べる（ヘッダーの番号は書き出しで振り直される）

#### 番号を比べる単位

- **比べる単位はファイルの中のチャネルである。** `Computer`では分けない。コンピューター名の変更（セットアップ時の名前、ドメイン参加の前後）で1つのログに複数の名前が並び、番号は変更をまたいで続くためである。参加の前後で2つの名前が交互に現れるログもある（IR04のApplication）
- **同じチャネルで、`Computer`の異なるレコードが同じ番号を持つファイルは、番号を比べない**（`record_id_comparable`が偽）。複数のPCから集めたログの番号は、PCごとの系列である。番号順に由来する列（`first_record_id`から`time_reversals`まで。`record_id_unknown_count`を除く）はnullとする
- 複数のPCの番号が重ならないログは、機械的には区別できず、`record_id_comparable`は真になる。`computer_count`が2以上の行の抜けや逆行は、1つの系列のものとは限らない。両側の`Computer`が異なる抜けを別に数え（`cross_computer_gap_count`）、抜けと逆行の明細に`Computer`を持たせて、呼び出し側が読めるようにする
- `channel_count`が2以上のファイルは、チャネルごとに比べて件数を足す。`Channel`の無いレコードも1つの系列として比べる。番号を持つレコードの系列が2つ以上あるファイル（`channel_count`が1でも、`Channel`の無いレコードが混じるもの）は、番号順の両端の4列をnullとする
- 番号順の比較は次のとおりとする。番号の読めないレコードは比べない。時刻の読めないレコードは時刻の比較に使わず、時刻を持つ前後の番号を比べる。同じ番号のレコードは1つにまとめ、直前の番号の最も遅い時刻と、次の番号の最も早い時刻を比べる（同じ番号の中の順序は決めない）。時刻はミリ秒（`*_unix_ms`と同じ）にしてから差を取る

#### ヘッダーの時刻との比較

各レコードは、本文の`TimeCreated`とは別に、レコードヘッダーに書き込みの時刻（FILETIME）を持つ。片方だけを書き換えた記録は、2つが食い違う。

- **組はヘッダーの番号で作る。** `evtx_dump -o json --no-indent`はレコードの前の行に`Record <ヘッダーの番号>`を出し、レコードは1行のJSONである。`Record`の行の番号は直後の1行のレコードだけに当てる。JSONの行は`{`で始まるので、本文の値と取り違えない。ヘッダーの番号は`EventRecordID`と一致するとは限らない（`wevtutil epl`で書き出したログでは全件が違った）
- **ヘッダーの時刻はチャンクを走査して読む。** 署名のあるチャンクを、位置512から空き領域の先頭（ヘッダーの48バイト目）まで順に読む。ファイルが途中で切れたチャンクは、残っているバイトまでを範囲とする。空き領域の先頭が512未満か65536を超えるチャンクは読まない
- **時刻を使うレコードは、次をすべて満たすものだけとする。** レコードの署名があり、大きさが28バイト以上で、全体が上の範囲に収まり、末尾の大きさの写しが先頭の大きさと一致する。満たさないレコードに当たったら、そのチャンクの走査を打ち切る。読めなかったレコードは比べないだけで、行の解析は続ける
- **次のレコードは比べない。** ヘッダーの番号に対応する時刻が無いもの、ヘッダーの番号が2^63以上のもの、同じヘッダーの番号が2回以上現れるか2つ以上のチャンクの番号の範囲に入るもの、`TimeCreated`が読めないもの、どちらかの時刻が1970年より前（0に近い値を含む）か表せる範囲の外のもの。数は`header_time_compared_count`と`record_count`の差で分かる
- **差はマイクロ秒で取り、絶対値が1,000,000以上を数える。** 999.999ミリ秒は数えない。`milliseconds`と`max_header_time_gap_ms`はミリ秒未満を0の方向へ切り捨てる
- `max_header_time_gap_ms`と`header_time_gaps`は、数えた（1秒以上違う）レコードだけから作る。比べたが1件も数えないときは、件数0・最大null・一覧`[]`とする。1件も比べていないときは、比べた数0・件数null・最大null・一覧nullとする
- 件数は全件のもので、`header_time_gaps`の100件の上限に依らない
- **改ざんとは判定しない。** 収集や加工の方法によって多数のレコードがずれるログがある。逆に、0件でも時刻が正しいことは示さない。差が1秒未満の書き換え、両方を同じように書き換えた記録、時計を変えて書かせた記録では出ないことがある
- 比較は`status`と`unreadable_record_count`に影響しない

#### 間隔の統計

- **時刻の読めるレコードすべてを時刻順に並べ、隣り合う差を間隔とする。** 番号の有無・重複・`record_id_comparable`・チャネル・`Computer`によらない。並べる順は正規化した時刻（マイクロ秒まで）で決め、隣り合う2件の時刻をそれぞれミリ秒（`*_unix_ms`と同じ）にしてから差を取る。同じミリ秒の中でも順は変わらず、最長の区間の両端は実際に隣り合うレコードになる。時刻の読めないレコードは除く
- **百分位は最近順位法で、補間しない。** 間隔がm個なら、昇順の⌈p×m/100⌉番目（1始まり。p=50・95・99）を取る。中央値も同じで、偶数個なら小さい方になる。同じ値は別々の要素として数える。mが1なら3つとも同じ値で、mが100未満なら99%点は最大値になる
- 最長の区間が同じ長さで複数あれば、開始が最も早いものを返す
- 時刻の読めるレコードが0件か1件なら、6列はnullとする。`unreadable`もnullである。`partial`は読めた分だけから計算するので、長い区間は読めなかったレコードの区間のこともある
- **ファイル単位で出し、チャネルや`Computer`では分けない。** 問うのは、このファイルに記録の無い区間である。分けると、コンピューター名の変更で1つのログが分かれ、区間が実際より長く出る。その代わり、`computer_count`や`channel_count`が2以上の行では、ある1台・1チャネルの空白を別の記録が埋める。そのときは`event_timeline`を`computer`・`channel`で絞って読む
- 基準を超えた件数、長い順の一覧、異常の印は持たない（ADR-0284）

読み取り側の宣言（実装で`docs/mcp/08-capability-query-profile.md`の表へ足す）: `time_field`は持たない。`default_fields`は`channel`・`channel_from`・`status`・`record_count`・`zero_chunk_count`・`time_unknown_count`・`time_min`・`time_max`・`computer_count`・`record_id_comparable`・`first_record_id`・`last_record_id`・`missing_record_id_count`・`cross_computer_gap_count`・`time_reversal_over_1s_count`・`header_time_gap_count`・`longest_interval_ms`・`longest_interval_start`・`longest_interval_end`・`source_file`。`summarizable_fields`は`channel`・`status`。ソース単位の絞り込みは無く、網羅特性は`full`。

#### 呼び出し側の読み方

1. 重要な否定や初回の判断の前に、資料（`artifact_id`）の単位で一度、`event_log_coverage`を**`channel`の条件を付けずに**`source_file`・`channel`・`channel_from`・`status`・`record_count`・`zero_chunk_count`・`time_unknown_count`の射影で全ページ読み、以後はそれを使い回す。`channel`で絞った結果だけを読むと、複数のチャネルを持つ行（`channel`がnull）と、空・読めない退避ファイルでファイル名から作った名前が`Archive-…`になる行を落とす。同じチャネルの通常のファイルが1件当たると、落としたことに気付けない。対応に疑問があるときだけ`list_evidence_files`の相対パスと突き合わせる（`vss`は除く）。一覧にあって行が無ければ、未解析か対応不明である。`channel`がnullの行の中身は`event_timeline`で確かめる
   - 対象のファイルは`source_file`で引き直し、`time_min`・`time_max`・`record_id_comparable`を射影する。番号を比べた行では`missing_record_id_count`・`duplicate_record_id_count`・`cross_computer_gap_count`も、間隔を見るときは`interval_p99_ms`と最長区間の長さ・両端も射影する。比べていないときのnullを0と読まない
2. 解析が完了しているかは、行の有無にかかわらず、`event_log_coverage`と`event_timeline`（`source`に`EvtxDumpRunner`を明示）の`incomplete_sources`を別々に確かめる。2つは独立に実行されるので、本Capabilityが`read`でも`event_timeline`は未解析になりうる。`incomplete_sources`は失敗とキャンセル等を示すもので、一度も実行していないソースは何も返さない（`docs/mcp/02-query-contract.md`「最後の実行が完了していないソース」）。失敗した実行は、以前の行を残したまま警告になりうる。**空と確定できる根拠は、対象ファイルの行の`status=empty`だけである。** `partial`で出力0件、集計に行が無いこと、警告が無いことは、代わりにならない
   - **`status=read`でも、欠けが無いとは限らない。** 期間に無かったという判断の根拠を確かめるときは、対象ファイルの行の`zero_chunk_count`と`time_unknown_count`も読む。全部0の位置は、未使用か取り出せなかったページかを区別できず、`unreadable_record_count`が0でも欠けの下限にすぎない。時刻の読めないレコードは、期間の条件で数えられない。どちらかが1以上なら、言えるのは「読めて時刻の分かる記録の中には無かった」までで、その数を添える。未使用の位置は正常なログにもあるので、`status`は`partial`にしない
3. 対象期間の件数と前後の時刻は、`event_timeline`を`source`に`EvtxDumpRunner`を明示して読む。ファイルごとの期間内の件数は、`query_records`の`count_only`に`host_id`・`artifact_id`・`source_file`の条件・期間を指定して1回で数える。チャネルごとには`summarize_records`で期間内の件数を集約する。対象の開始より前の`last_seen`と、対象の終了より後の`first_seen`は、開始ちょうど・終了ちょうどの行を含めない条件（開始の1ミリ秒前までを`to`、終了の1ミリ秒後からを`from`）で集約する。件数0のチャネルは集計に出ないので、本Capabilityの行と突き合わせる。1つのホストの資料に複数のPCの記録がありうるので、PCごとの判断には`computer`を`group_by`に加える
4. 原行へは`query_records`の`event_timeline`で`source_file`と`record_id`を指定する。`query_records`の既定のソースはHayabusa、集計の既定はEvtxDumpRunner（`config/mcp.yaml`）なので、`source`を明示する

この読み方と照会の例、および次の項目は、実装で調査ガイドの`event_logs`（`atoami/mcp/guide/event_logs.md`。`get_investigation_guide`が返す）に置き、`windows_artifacts`と`overview`には読む条件を1行で書く。調査スキルには置かず、調査役がMCPから読めるようにする。

- **番号の抜けと重複を先に確かめる。** 間隔の統計は、原記録を開く区間を選ぶために使う
- **番号の抜けが無いことは、改ざんが無いことを示さない。** ログの記録機能だけを止める手法では、書かれないレコードに番号も付かず、抜けが出ない。番号を振り直す手法もありうる。逆に、抜けは調べる価値が高い
- **99%点を超えた区間というだけで欠損とみなさない。** 長い間隔は、電源断・スリープ・使っていないだけでも出る。`event_timeline`の電源の記録と照らす（Kernel-General 12/13、EventLog 6005/6006/6008、User32 1074、Kernel-Power 41、42/107、506/507（モダンスタンバイ）、Power-Troubleshooter 1）。記録で説明できない空白もある（実測では、停止の記録が無く起動だけがある約16時間の空白があった。仮想マシンの一時停止等がありうる）ので、断定しない
- **統計の役立ち方はログで違う。** 普段から記録の頻度が高いログ（例: Security）では長い間隔が目立つので、その区間の電源の記録と原記録を見る。使ったときだけ書かれるログやSystem・Applicationは普段から数時間空くので、間隔ではなく、期間内の件数、電源の記録、同じ時間帯の別のチャネル（Security等）の記録と照らす。時刻を読めたレコードが2〜100件（間隔が100個未満）のログは99%点が最大値と同じになり（0〜1件ではnull）、統計は当てにしない。間隔はファイル全体のもので、別の`Computer`やチャネルのレコードが空白を埋めうる。`partial`の行の統計は読めた分だけのものである
- 監査方針の変更（4719）、消去（1102・104）、サービスの停止（1100）は、`event_timeline`で別に調べる

**限界。** 同じアーティファクトに同じチャネルのファイルが複数あると、`source_file`は`summarize_records`の`where`・`group_by`に使えないため、3の集約（件数と前後の時刻）では混ざる。件数は`count_only`でファイルごとに数えられる。`vss`配下のファイルは`event_timeline`と同じく対象にしない。消去の記録（Security 1102、System 104）は本Capabilityに持たない。`event_timeline`で読む。IOCの一括検索の「無かった」は資料の中の有無であり、その期間の記録があったことは本Capabilityで別に確かめる。最初の版はイベントログだけで、USNジャーナルとテキストのログは対象外である。

### イベント件数の集約

「どのEvent IDが何件出たか」を保持する事前集約Capabilityは設けない。集約はMCPの`summarize_records`が`event_timeline`に対して実行時にGROUP BYして返す（`docs/mcp/07-tool-catalog.md`）。

- 事前集約は集約軸が書き込み時に固定され、軸を変えるにはスキーマ変更と**再解析**を要する。`summarize_records`は読み出し側のため、軸をクエリごとに変えても再解析を要さない
- `target_user` / `src_ip` / `src_host` / `dst_ip` / `dst_host` / `target_resource`のような正規化ディメンションを軸にするには事前集約テーブルへ列を追加する必要があり、軸の組み合わせごとに列とCapabilityが増える
- EVTX系Capabilityは`HayabusaRunner`（検知ルール一致分のみ）と`EvtxDumpRunner`（全イベント）が併存するため、事前集約の`count`はソース次第で「発生回数」とも「ルール一致回数」とも読める。読み出し時に`source`を明示して集約すれば、母数がどちらかは呼び出し側で確定する

`group_by=[channel, event_id, rule_title, level]`がEvent ID別の件数集計に相当し、`computer`軸・`where`・`min_count`を併用できる。

---

## 10.3 Registry系

### registry_entries

レジストリはプログラム実行履歴・ファイル/フォルダアクセス履歴・ネットワーク接続履歴等、多種の情報を格納する。種別を`category`・出所を`hive_path`で記録し、種別依存の追加情報は`details`へ格納する。`RECmd`の`DFIRBatch.reb`の実行結果を基準に定義する。

**パターンBとする**（ADR-0187。本章「パターンB」）。親`registry_items`はRECmdが書いた1行（キーまたは値）、子`records`はその行が持つ時刻1つで、キーの`LastWriteTimestamp`と、`(plugin)`行のプラグインが書く時刻（下記「プラグインが書く時刻」）が子になる。`from` / `to`・`order=time`・`query_by_intent`は子の時刻で行を選ぶ。以下の表の列は親のものである（`timestamp`・`timestamp_unix_ms`・`time_kind`・`action`は子）。

| カラム名              | 型      | 備考                                                                                                                                                                                                                                                            |
| --------------------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `hive_path`           | TEXT    | ハイブのパス（アーティファクト内の相対パス。本章「共通規約」）                                                                                                                                                                                                  |
| `batch`               | TEXT    | その行を出力したバッチのファイル名（`recmd.batches`の要素。例: `DFIRBatch.reb`、`wmi-persistence.reb`、`persistence.reb`）。null許容（どのバッチの行か分からない場合。下記）                                                                                                       |
| `row_index`           | INTEGER | そのハイブがそのバッチの出力に書いた行の中での0始まりの順番（下記）                                                                                                                                                                                             |
| `hive_type`           | TEXT    | `System` / `Software` / `NtUser` / `UsrClass`等                                                                                                                                                                                                                 |
| `category`            | TEXT    | `execution` / `user_activity` / `persistence` / `browser_history` / `event_log_config` / `security_config` / `volume_shadow_copy` / `device_history` / `cloud_storage`等（`recmd.maps[].category`で定義された値。固定語彙の正本は5章「RECmd標準マップセット」） |
| `sub_category`        | TEXT    | `MountPoints2` / `Sysinternals` / `JumplistData` / `RunMRU` / `AppCompatFlags`等                                                                                                                                                                                |
| `key_path`            | TEXT    |                                                                                                                                                                                                                                                                 |
| `value_name`          | TEXT    | RECmdが値の名前を読めなかったときは`null`（下記）。値の名前が無いときは空文字                                                                                                                                                                                   |
| `value_type`          | TEXT    | RECmdの`ValueType`（`RegSz`・`RegDword`・`RegBinary`・`(plugin)`等）。書かれたまま格納する。null許容（RECmdが書かない場合）                                                                                                                                       |
| `is_deleted`          | INTEGER | bool（0/1）。RECmdの`Deleted`。ハイブの未割り当て領域から復元された削除済みのキー・値の行は1。null許容（RECmdが書かない場合）                                                                                                                                  |
| `comment`             | TEXT    | null許容                                                                                                                                                                                                                                                        |
| `main_name`           | TEXT    | プラグインの出力のうち、その行が何についての行かを名指す宣言済みの項目の値（UserAssistの`ProgramName`、サービスの`Name`等。本節「主な名前」）。宣言の無いプラグインの行・値が無い行は`null`。`where`で絞れる（`eq`・`in`・`contains`・`prefix`等）。プラグインが書いた値をそのまま写し、`details`・`value_name`は変えない |
| `details`             | TEXT    | 共通仕様に従う。格納する元フィールドは下記                                                                                                                                                                                                                      |

#### 解析結果フィールド名とカラムの対応(registry_entries)

| カラム名            | RECmd                                                                                                                             |
| ------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| 子の`timestamp`（`time_kind`は`key_last_write_timestamp`） | LastWriteTimestamp |
| 子の`timestamp`（プラグインの時刻。`time_kind`は下記の表） | プラグインファイルの日時の項目（下記「プラグインが書く時刻」） |
| `hive_path`         | HivePath。アーティファクト内の相対パスに直す（本章「共通規約」）。8章「トランザクションログの名前（RECmd・AmcacheParser）」の一時ディレクトリを介して解析した場合は、一時ディレクトリではなくアーティファクト内の元のパス |
| `batch`             | 行を読んだ出力ファイルのバッチ                                                                                                    |
| `row_index`         | 行の順番（下記）                                                                                                                  |
| `hive_type`         | HiveType                                                                                                                          |
| `category`          | Category（`recmd.maps[].name`一致による変換後の値。未一致時は`"unknown"`。詳細は5章「`recmd.maps`によるcategory変換規約」を参照） |
| `sub_category`      | Description                                                                                                                       |
| `key_path`          | KeyPath                                                                                                                           |
| `value_name`        | ValueName。RECmdが`(Unable to determine name)`と書いたときは`null`（下記）                                                       |
| `value_type`        | ValueType                                                                                                                         |
| `is_deleted`        | Deleted                                                                                                                           |
| `comment`           | Comment                                                                                                                           |
| `main_name`         | プラグインの出力の、プラグインごとに宣言した1つの項目（本節「主な名前」）。`(plugin)`の行だけ。それ以外は`null` |
| `details`           |                                                                                                                                   |

#### 主な名前（`main_name`）

`(plugin)`行の`details`は、項目を指定しては絞り込めない（MCP 02。値への部分一致だけを受ける）。ところが、調査者が探すもの（プログラム・ファイル・サービス・タスク・規則）は、行の`value_name`ではなく、プラグインの出力の1項目にある。`value_name`が定数（`AppCompatCache`・`DynamicInfo`）・位置の番号（MRUの`0`〜`30`）・符号化された名前（UserAssistはROT13）のためである。このため、プラグインごとに「その行が何についての行か」を名指す項目を1つ宣言し（`atoami/runners/registry/plugin_names.py`の`PLUGIN_MAIN_NAME_FIELDS`。ADR-0250）、その値を`main_name`に写す。

- 写すのは、プラグインが書いた文字列そのままである。Runnerは変換しない（ADR-0150）。UserAssistの`ProgramName`は、RECmdのプラグインがハイブのROT13を戻した後の値である。`value_name`と`details`は変えない。行の同一性は`(hive_path, batch, row_index)`のまま（ADR-0138）
- プラグインは、詳細ファイルの名前`<jsonfの語幹>_<Plugin>.json`の`<Plugin>`で決める（`sub_category`はバッチの`Description`で、プラグインの名前ではない）。宣言の無いプラグインの行、プラグインを読めなかった行（`ValueData`にフォールバックした行）、宣言した項目が無い・空・文字列でない行は`null`とし、値を推測しない
- 宣言（RECmdの項目名）。IR05（`DFIRBatch.reb`）の生の出力で、各プラグインの行がこの項目を文字列で持つことを確かめた（`UnInstall`は48行中24行が`null`）:

| プラグイン | 項目 | プラグイン | 項目 |
| --- | --- | --- | --- |
| `UserAssist` | `ProgramName` | `RecentDocs` | `TargetName` |
| `AppCompat`（ShimCache） | `ProgramName` | `OpenSavePidlMRU` | `AbsolutePath` |
| `AppCompatFlags2` | `Path` | `OfficeMRU` | `FileName` |
| `AppPaths` | `FileName` | `SevenZip` | `ArchiveName` |
| `RADAR` | `Filename` | `Adobe` | `FullPath` |
| `RunMRU`・`CIDSizeMRU`・`FirstFolder`・`LastVisitedPidlMRU`・`Taskband` | `Executable` | `FileExts` | `Extension` |
| `UnInstall`・`Products` | `DisplayName` | `Services` | `Name` |
| `TaskCache` | `Path` | `FirewallRules` | `Name` |
| `TypedURLs` | `Url` | `WordWheelQuery` | `SearchTerm` |

- 1行に1つの項目だけを持つ。サービスの`ImagePath`・`ServiceDLL`、タスクの`Command`・`Arguments`、規則の`App`は`details`に残り、`query_registry_adhoc`や`fields`で読む。ハードウェア・アカウント・ネットワークのプラグイン（`USB`・`SCSI`・`ProfileList`等）は宣言しない
- `main_name`に当たっても、その行のプログラムが実行された根拠にはならない。UserAssistの制御項目（`UEME_CTLSESSION`）も入る。実行は、同じ行の`RunCounter`・子の`last_executed`・対象の利用者のハイブと合わせて読む
- `RECmdRunner`の`runner_version`は5（`main_name`の追加）。それ以前に解析したストアは`main_name`の列を持たない。その列を`where`・`fields`・`group_by`に指定したクエリは`E_QUERY_STORE_OUTDATED`で失敗し（0行の成功にしない）、`start_analysis`の`mode=force`で再解析する（MCP 03）。列を指定しないクエリは古いストアでもこれまでどおり読める

`details`は既定では`DFIRBatch.reb`の実行結果の`ValueData`, `ValueData2`, `ValueData3`を`{"ValueData": ..., "ValueData2": ..., "ValueData3": ...}`形式で格納する。ただし`"ValueType":"(plugin)"`かつ`PluginDetailFile`が非nullの場合は、`PluginDetailFile`で示されたプラグインの解析結果JSONをそのまま格納する（冗長な`BatchKeyPath`・`BatchValueName`は除外）。`PluginDetailFile`がnullの場合、または該当行の読み取りに失敗した場合は既定動作へフォールバックする。`ValueName`は判定条件に含めない（`"Multiple"`となるのは一部のプラグインのみで、`ValueName`の値によらず`(plugin)`型の全行がプラグインファイルの1行を消費する）。`PluginDetailFile`はRECmdが書いた文字列のまま開く。`--json`が相対ならパスも相対（`<--json>/<yyyyMMddHHmmss>/<jsonfの名前>_<プラグイン>.json`）で、RECmdを起動したディレクトリ（Runnerのプロセスの作業ディレクトリ）を基準に解釈し、絶対ならそのまま使う。このファイルはツールの生のJSONと同じく`raw/recmd`に属し、別の場所を探さない。

`ValueType`が`RegDword`・`RegQword`の`ValueData`は、RECmdが日時に変換した値を除き、符号なしの10進数の文字列である（`GlobalFlag`の`0x512`は`"1298"`）。基数を示す項目は持たず、フラグは読む側が16進に直す（ADR-0243）。

プラグインの値は、プラグインが書いた文字列のまま格納し、Runnerは変換しない（ADR-0150）。生のバイナリを文字列にした値は制御文字（NULを含む）を含むことがあるが、`details`は標準のJSONエスケープ（`\u0000`等）で書くため、厳密なJSONのままである。例として`MountedDevices`プラグインの`DeviceData`は、値の形で次のように書かれる。

- `DMIO:ID:`で始まる値（GPTのパーティション）: `Partition: GPT DMIO:ID: `に続けて、末尾16バイトを`-`区切りの16進で書く
- 先頭のバイトが`{`・`\`・`_`の値（機器のパス。例: `\??\USBSTOR#Disk&…`）: UTF-16LEとして読んだ文字列
- それ以外（MBRのディスクシグネチャ4バイトとパーティションのオフセット8バイト等）: 1バイトを1文字としてCP1252で読んだ文字列。CP1252に定義の無い5バイト（0x81・0x8D・0x8F・0x90・0x9D）は同じ値の文字（U+0081等）になるため、どの値も元のバイト列に戻せる。シグネチャとオフセットは数値として書かれないため、読むときは文字列をこの対応でバイト列に戻す

UTF-16LEとして読めない部分（対にならないサロゲート、奇数長の末尾）は.NETが`U+FFFD`に置き換えるため、元のバイト列に戻せない。`SCSI`・`USB`プラグインの`DeviceName`のように、REG_SZの終端のNULが末尾に残る値もある。SQLiteの`length()`はNULの手前までの文字数を返すため、NULを含みうる値の長さには使わない。`json_extract`の値どうしの完全一致の比較と`instr()`は、NULの後ろも含めて扱う。ただし古いSQLiteは、JSONの文字列から取り出した値（`json_extract`・`json_each`）をNULの手前で切る（3.43.1で切れ、3.46.1と3.53.1では切れないことを確かめた）。MCPサーバは、NULを含む値をJSONの文字列としてSQLへ渡さない。

キーの`LastWriteTimestamp`が欠落または解釈不能で`key_last_write_timestamp`の子ができない行では、RECmdが出力した`LastWriteTimestamp`の生値を`details.LastWriteTimestamp`へ追加で保持する。キーパス・値名・値データは`LastWriteTimestamp`と独立した証跡であるため、時刻の欠損を理由にレコードを破棄しない（14章「warning code定義（RECmd Runner）」）。子を1つも持たない行は、時刻がnullの1行として返り、時系列クエリからは外れるが、キーパス指定の検索では引き続き到達できる。

#### プラグインが書く時刻

各時刻が何であるかの一行は、`atoami/runners/registry/plugin_time_meanings.py`が宣言する。`list_capabilities`が返し、`docs/mcp/08-capability-query-profile.md`「`time_kinds`」の表に生成する（ADR-0251）。

`(plugin)`行のプラグインファイルが書く日時の項目のうち、次の表で宣言したものを、その行の子にする（ADR-0187）。プラグインは、詳細ファイルの名前（`<jsonfの名前>_<プラグイン>.json`）で決める。jsonfの名前（バッチの出力の名前）の直後の語が宣言したプラグインであるときだけ採り、バッチの名前に別のプラグインの名前が入っていても取り違えない。宣言のないプラグインの時刻は子にならない。`time_kind`は、RECmdの項目名をスネークケースにした名前とする（キーの`LastWriteTimestamp`の子は`key_last_write_timestamp`）。宣言は`atoami/runners/registry/plugin_times.py`の表1つに限り、Runnerは項目名を二度書かない。

| プラグイン | 項目（`time_kind`） |
| --- | --- |
| `AppCompat` | `ModifiedTime`（`modified_time`） |
| `AppPaths`・`DeviceClasses`・`NetworkAdapters`・`Products`・`UnInstall`・`VolumeInfoCache`・`WindowsPortableDevices` | `Timestamp`（`timestamp`） |
| `BamDam` | `ExecutionTime`（`execution_time`） |
| `CIDSizeMRU`・`LastVisitedPidlMRU`・`OpenSavePidlMRU` | `OpenedOn`（`opened_on`） |
| `JumplistData` | `ExecutedOn`（`executed_on`） |
| `OfficeMRU` | `LastOpened`（`last_opened`） |
| `ProfileList` | `Timestamp`（`timestamp`）・`LastLogonTime`（`last_logon_time`）・`LastLogoffTime`（`last_logoff_time`） |
| `RADAR` | `LastDetectionTime`（`last_detection_time`） |
| `RecentDocs` | `OpenedOn`（`opened_on`）・`ExtensionLastOpened`（`extension_last_opened`） |
| `SCSI` | `Timestamp`（`timestamp`）・`InitialTimestamp`（`initial_timestamp`）・`Installed`（`installed`）・`FirstInstalled`（`first_installed`）・`LastConnected`（`last_connected`） |
| `Services` | `NameKeyLastWrite`（`name_key_last_write`）・`ParametersKeyLastWrite`（`parameters_key_last_write`） |
| `TaskCache` | `CreatedOn`（`created_on`）・`LastStart`（`last_start`）・`LastStop`（`last_stop`） |
| `USB` | `Installed`・`FirstInstalled`・`LastConnected`（`installed`・`first_installed`・`last_connected`） |
| `USBSTOR` | `Timestamp`・`Installed`・`FirstInstalled`・`LastConnected`（`timestamp`・`installed`・`first_installed`・`last_connected`） |
| `UserAccounts` | `CreatedOn`（`created_on`）・`LastPasswordChange`（`last_password_change`）・`LastLoginTime`（`last_login_time`）・`LastIncorrectPassword`（`last_incorrect_password`） |
| `UserAssist` | `LastExecuted`（`last_executed`。最終実行。値が0のときRECmdは`null`と書く） |
| `WindowsApp` | `InstallTime`（`install_time`） |

- **解釈。** 宣言した項目のうち、**明示した`Z`または数値のオフセット（`+00:00`・`+09:00`等）を持つ日時だけ**を子にする。RECmdが書く日時の2つの形（`2024-06-20T06:32:01.8255201Z`、`2024-06-20 06:32:01.8255201+00:00`。8章「.NETツールのカルチャ」）がこれに当たる。UTCへ換算した`timestamp`（ISO 8601、小数は6桁。7桁目以降は切り捨てる）と`timestamp_unix_ms`にする。オフセットも`Z`も無い日時と、日付だけの値は、宣言した項目でも子にしない（時刻帯を推測しない）。`null`の項目、読めない値（オフセットの書式が壊れているものを含む）、FILETIMEのゼロ値（`1601-01-01T00:00:00`。RECmdの「書かれていない」）も子にしない。換算は、他のRunnerが時刻を読む関数と同じものを使い、`timestamp_unix_ms`もその値である。プラグインが書いた文字列は`details`にそのまま残る（ADR-0150）。`1619-01-28T…`のように、RECmdが書いた値が実在しえない時刻でも、そのまま子にする（「値はあるがまま」。Memory系の1601年より前の日時を時刻なしにする規則（10.1節、ADR-0275）は、ここには適用しない）
- **宣言しない項目。** 時刻がUTCではない・日付だけ・書式が一定でないものは、時刻の軸に載せない。宣言しない項目は、値が`Z`付きの日時に見えても名前で決まり、子にしない。ホストのローカル時刻でRECmdが書く`KnownNetworks`の`FirstConnectLOCAL`・`LastConnectedLOCAL`、日付だけの`Products`・`UnInstall`の`InstallDate`（`20240810`の形）、カルチャの書式の文字列である`ETW`の`LastWriteTimestamp`と、自由文の中の日時（上記）、まだ値を観測していない`UserAccounts`の`ExpiresOn`である。これらは`details`に残る
- **同じ時刻の別の項目は別の子とする。** 例として`RecentDocs`の`OpenedOn`が行のキーの`LastWriteTimestamp`に等しいとき、`opened_on`と`key_last_write_timestamp`の2つの子を持つ（本章「パターンB」3）
- **新しい項目の見落としを防ぐ。** 宣言の表（`plugin_times.py`）は、表の項目のほかに、日時の形をしているが時刻の軸に載せないと決めた項目（上の「宣言しない項目」）と、時刻ではないと分かっている項目（`DriverDate`・`InstallLocation`等）の2つの短い一覧を持つ。14章のテストは、リポジトリ内の合成の入力で、これらのどれにも無い日時の形の項目を名前を示して失敗させる。標本のある環境では、実際のRECmdの出力でも同じ検証を行う（14.39節）

**旧い配置のケース。** パターンAだった旧い`registry_entries`のストアは、サポートしない。アップグレードの後、ケースを再解析する（`RECmdRunner`の`runner_version`が変わるので、`run`は再実行し、ストアを新しい配置へ作り直す。ADR-0187）。

プラグインが書く時刻の子は、同じ親の`hive_path`・`batch`・`row_index`の行に付く。親の一意キー（下記）は変わらず、子の同一性は本章「パターンB」3のとおり`(親行, action, timestamp, time_kind)`である。

RECmdが文字列として書く値の一部は、解析したホストのカルチャで書式が決まる。Runnerはこれらを変換せず、書かれたまま`details`へ格納する。

- ETWプラグイン（`EventLog Providers`）の`LastWriteTimestamp`: プロバイダのサブキーの最終書込時刻である。行の`timestamp`（親キーの`LastWriteTimestamp`）とは別の値になる。RECmdはカルチャの標準の日時書式で、秒まで書く
- 自由文の値: `LastVisitedPidlMRU`・`OpenSavePidlMRU`プラグインの`Details`と、同じ内容を含む`ValueData3`（`MRU: n Details: …`）の日時・数値の桁区切り、`ValueData`〜`ValueData3`の文中の日時（`Created on:`・`Timestamp:`等。時刻の区切りを含む）、`ValueData`に入る負の数の符号（`TimeZoneInformation`の`Bias`等）

Linuxでは8章「.NETツールのカルチャ」によって、常にInvariantカルチャの書式になる（例: `04/14/2026 05:10:08 +00:00`、`188,156`）。Windowsでは地域設定に従うため、同じ証拠でも解析したホストによって文字列が異なる（例: ja-JPでは`2026/04/14 5:10:08 +00:00`、en-USでは`4/14/2026 5:10:08 AM +00:00`）。時刻の比較や絞り込みには`timestamp`を用いる。

これに対し、プラグインの解析結果の日時の項目と、RECmdが値を日時へ変換した`ValueData`は、8章「.NETツールのカルチャ」の書式で書かれ、OSや地域設定によらず同じになる。末尾には値のオフセット（`+00:00`、またはUTCの値として`Z`）が付き、`details`にもそのまま入る（例: `2026-06-08 15:34:38.7896370+00:00`）。

例として、`DFIRBatch.reb`の実行結果とプラグインファイルが以下の場合を示す。

```text
# DFIRBatch.rebの実行結果（1行目。以降はKeyPathのGUIDとLastWriteTimestampのみが異なる）
{"HivePath":"C:\\Users\\username\\NTUSER.DAT","HiveType":"NtUser","Description":"UserAssist","Category":"Program Execution","KeyPath":"ROOT\\...\\UserAssist\\{9E04CAB2-CC14-11DF-BB8C-A2F1DED72085}\\Count","ValueName":"HRZR_PGYFRFFVBA","ValueType":"(plugin)","ValueData":"UEME_CTLSESSION","ValueData2":"Last executed: ","ValueData3":"Run count: 0","Comment":"GUI-based programs launched from the desktop","Recursive":false,"Deleted":false,"LastWriteTimestamp":"2026-04-14 23:35:33.8609858","PluginDetailFile":".\\hoge\\20260415012930\\20260415012930_UserAssist_NTUSER.DAT.json"}

# 20260415012930_UserAssist_NTUSER.DAT.json（1行目）
{"BatchKeyPath":"ROOT\\...\\UserAssist\\{9E04CAB2-CC14-11DF-BB8C-A2F1DED72085}\\Count","BatchValueName":"HRZR_PGYFRFFVBA","ProgramName":"UEME_CTLSESSION","RunCounter":0,"FocusCount":0,"FocusTime":"0d, 0h, 00m, 00s","LastExecuted":null}
```

このとき`DFIRBatch.reb`の実行結果のn行目に対し、プラグインファイルのn行目を`details`へ格納する。

**プラグインファイルの行がその行のものかを確かめる。** 対応付けは「RECmdは実行結果の`(plugin)`行と、プラグインファイルの行を同じ順で書く」ことに依る。RECmdはハイブを並列に列挙するため（ADR-0035）、この順が食い違うと別の行のプラグインの値を格納してしまう。Runnerは、割り当てたプラグインファイルの行に空でない`BatchKeyPath`があれば、それが実行結果の行の`KeyPath`と同じか、その下のサブキー（`KeyPath`に`\`と続く名前を足したもの）であることを、大文字小文字を区別せずに確かめる。どちらでもなければその行のプラグインの値は使わず、`ValueData`〜`ValueData3`による既定の動作とし、`W_RECMD_PLUGIN_LINE_MISMATCH`を記録する（14章「warning code定義（RECmd Runner）」）。割り当てた行はプラグインファイルの読み取り位置を1つ進めたものとして扱い、後続の行の対応付けは変えない。`BatchKeyPath`を書かないプラグイン（`TaskCache`・`MountedDevices`等）の行は確かめられず、そのまま格納する。同じキーのパスを持つハイブどうし（複数のユーザーの`NTUSER.DAT`）の入れ替わりは、プラグインファイルの行がハイブを示さないため検出できない（判断の経緯はADR-0140）。

RECmdのバッチ実行を`registry_entries`へ正規化する場合の必須規約を次に示す。これによりCapabilityを増やさずにRECmdのマルチ種別出力を扱う。

- `category`は必須。`config.yaml`の`recmd.maps[].category`に従って付与する。未知のカテゴリが現れた場合はエラーを記録して処理続行
- 同一Runner・同一artifact内で異なるマップ由来のレコードが混在してよい
- 同じ内容のハイブが入力に複数ある場合も、それぞれの`hive_path`で行を持つ（RECmdの`--dedupe`は使わない。8章「RECmdが解析しなかったハイブ」）
- マップ由来の識別情報は`details.map_name`（必須）に保持する。RECmdが`Recursive`を書いた行は`details.Recursive`にも保持する
- `batch`には、その行を出力したバッチのファイル名を格納する。RECmdはバッチごとに別の実行で別の出力ファイルへ書くため、行を読んだファイルがバッチを示す。どのバッチの行か分からない場合は、推測で埋めず`batch`をnullとする
- MCPサーバーの取得時は`capability=registry_entries`に対して`category`条件で絞り込む（`config/mcp.yaml`の`registry_category_tags`に従う）

`UNIQUE(_host_id, _artifact_id, _source, hive_path, batch, row_index)`。1行の同一性は「どのハイブの、どのバッチの出力の、何番目の行か」で決まる。`row_index`は、そのハイブがそのバッチの出力ファイルに書いた行の中での0始まりの順番であり、ファイル上の行番号ではない。RECmdはハイブを並列に列挙するため、複数のハイブの行が混ざる出力ファイルでは各ハイブの行が始まる位置が実行ごとに変わるが、1つのハイブの中での行の順序は変わらない（ADR-0035）。Runnerは実行のたびに自身の行をすべて入れ替える（8章「normalized.sqliteマージ規約」）ため、位置をキーにしても行は失われない。`key_path`・`value_name`・`sub_category`・`timestamp`は行の属性であり、キーに含めない（判断の経緯はADR-0138）

**RECmdが読めない値の名前（`value_name`が`null`になる場合）。** RECmd（Registryライブラリ）は、値の名前を読めないとき、`ValueName`に`(Unable to determine name)`と書く（キー名とデータは読める）。この文字列は値の名前ではない。RECmd 2026.11.0はASCIIでない値の名前（UTF-16で記録された名前）を読める（実測: Linux）が、古いRECmdは読めない（実測: RECmd 2026.5.0、Windows）。Runnerは、`ValueName`がこの文字列のとき`value_name`を`null`として格納し、`W_RECMD_VALUE_NAME_UNREADABLE`を記録する（14章「warning code定義（RECmd Runner）」）。行は破棄しない。空文字は従来どおり「`ValueName`が無い」ことを表し、`null`と混ざらない。該当の行は`value_name IS NULL`で列挙できる。ツールの出力（`raw/recmd/`）はこの文字列を含んだまま残す（判断の記録は`docs/adr/0044-store-an-unreadable-recmd-value-name-as-null.md`と`docs/adr/0277-keep-the-unreadable-value-name-handling-after-the-upstream-fix.md`）。

`(plugin)`行とプラグインファイルの行の対応付けは、`row_index`とは別に、プラグインファイルごとに先頭から順に行う（上記）。


`sub_category`（RECmdの`Description`）は一致したマップエントリを表す。`DFIRBatch.reb`は同一のレジストリ値に一致するマップエントリを複数持ち、RECmdはマップごとに1行を出力する（例: `ConsentStore\webcam\...`の`LastUsedTimeStart`が`Devices`/`Webcam`と`User Activity`/`ConsentStore (Global)`の両方から出力される）。これらは`row_index`の異なる別の行である。

### Amcache（amcache_file_entries・amcache_driver_binaries・amcache_device_containers・amcache_device_pnps・amcache_driver_packages）

`Amcache.hve`は`DFIRBatch.reb`の対象外であり、`AmcacheParser`はJSON出力をサポートしないためCSVからSQLiteへ取り込む。AmcacheParserが書くCSVの種類ごとにCapabilityを分け、各CSVの列をそのまま持つ（ADR-0135）。

| Capability                  | CSV                                                                 | 1行             | 時刻（`time_kind`）                                              | パターン |
| --------------------------- | ------------------------------------------------------------------- | --------------- | ---------------------------------------------------------------- | -------- |
| `amcache_file_entries`      | `UnassociatedFileEntries.csv`・`AssociatedFileEntries.csv`（`-i`）  | ファイルの項目  | `file_key_last_write_timestamp`・`link_date`                     | B        |
| `amcache_driver_binaries`   | `DriverBinaries.csv`（旧名`DriveBinaries.csv`）                     | ドライバ        | `key_last_write_timestamp`・`driver_time_stamp`・`driver_last_write_time` | B |
| `amcache_device_containers` | `DeviceContainers.csv`                                              | デバイスコンテナ | `key_last_write_timestamp`（時刻軸）                            | A        |
| `amcache_device_pnps`       | `DevicePnps.csv`                                                    | PnPデバイス     | `key_last_write_timestamp`（時刻軸）                            | A        |
| `amcache_driver_packages`   | `DriverPackages.csv`                                                | ドライバパッケージ | `key_last_write_timestamp`・`date`                            | B        |

パターンBの`amcache_file_entries`・`amcache_driver_binaries`・`amcache_driver_packages`は`AmcacheParserChildTableRunner`（`ChildTableRunner`）が、パターンAの`amcache_device_containers`・`amcache_device_pnps`は`AmcacheParserRunner`が担う（SRUM系・UAL系と同じ分け方）。どちらもCapabilityのタスクごとに`AmcacheParser`を1回実行し、そのCapabilityのCSVだけを読む。AmcacheParserの起動とCSVの読み取りは2つのクラスで共有する。常に`-i`を付ける（`AssociatedFileEntries.csv`を出させるため。設定項目にはしない）。

- Windows 8・8.1・Server 2012 R2の形式（`Root\File`のキー）だけを持つハイブでは、同じ名前の`UnassociatedFileEntries.csv`・`AssociatedFileEntries.csv`が、別の列の並びで書かれる。この列も`amcache_file_entries`に入れる（下記「旧形式のCSVの列」、ADR-0266）。古い形式のキーと新しい形式のキーを併せ持つハイブの`_OldFormat_*`のCSVは、下のとおり格納しない
- `AssociatedFileEntries.csv`は`ProgramId`によってインストール済みプログラムに紐づけられたファイルの項目で、列は`UnassociatedFileEntries.csv`と同じである。紐づけの有無は実行の正当性とは無関係であり、どちらも`amcache_file_entries`に入れ、`is_associated`で区別する
- `ProgramEntries.csv`・`ShortCuts.csv`は取り込まない（12章）
- **ファイル名の互換性**: 古い`AmcacheParser`は`DriverBinaries.csv`を誤字の`DriveBinaries.csv`として出力する。Runnerは両方のファイル名を同じCSVとして受理する。両方が同時に出力された場合は`DriverBinaries.csv`を読む
- データベース（`_Databases_*`）と古い形式（`_OldFormat_*`）のCSVは格納しない（8章「AmcacheParserのデータベースと古い形式」）。`W_AMCACHE_CSV_NOT_STORED`は`amcache_file_entries`のタスクだけが記録する（14章）

#### 共通カラム

| カラム名      | 型      | 内容                                                                                                   |
| ------------- | ------- | ------------------------------------------------------------------------------------------------------ |
| `source_file` | TEXT    | ハイブのパス（アーティファクト内の相対パス。入力がファイルならそのファイル名。本章「共通規約」）        |
| `row_index`   | INTEGER | CSVの中での行の位置（0始まり。見出しの行は数えない）                                                    |
| （CSVの列）   |         | 下記の各表。列名を10.1節「列の変換規則」と同じ規則でsnake_caseにしたもの                                |
| `details`     | TEXT    | 共通仕様に従う。`undeclared_columns`・`unconvertible_columns`（下記）                                   |

`amcache_file_entries`の親は`UNIQUE(_host_id, _artifact_id, _source, source_file, is_associated, row_index)`、ほかの4つ（パターンBは親）は`UNIQUE(_host_id, _artifact_id, _source, source_file, row_index)`とする。Runnerは実行のたびに自身の行をすべて入れ替える（8章「normalized.sqliteマージ規約」）ため、位置をキーにしても行は失われない。

#### 列の変換規則(Amcache)

値はCSVの文字列を、各表の型で変換する。

| 型        | 変換                                                                                                                         |
| --------- | ---------------------------------------------------------------------------------------------------------------------------- |
| TEXT      | 前後の空白を除いた文字列。空のセルはnull                                                                                     |
| INTEGER   | 10進の整数。空のセルはnull                                                                                                   |
| bool      | INTEGER（0/1）。`True`→1、`False`→0、空のセルはnull                                                                          |
| 時刻      | 本章「共通規約」のdatetimeの規則でUTCのISO 8601にする。空のセルは時刻なし                                                    |
| 日付      | TEXT。AmcacheParserがレジストリの値のまま書く`MM-DD-YYYY`を`YYYY-MM-DD`にする。空のセルはnull。時刻もタイムゾーンも持たないため時刻（子・時刻軸）にはしない |

- `amcache_file_entries`の`file_extension`だけは、TEXTの規則の後で先頭の`.`を1つ外す（ADR-0239）
- 型どおりに変換できない値（INTEGERの列の`abc`、boolの列の`Yes`、解釈できない時刻）はnullとし、元の文字列を`details.unconvertible_columns`（列名→値）に残す。値の形から型を推測して読み替えない
- 表に無い列がCSVにあれば、`details.undeclared_columns`に`{列名: 文字列}`で残し、`W_AMCACHE_UNDECLARED_COLUMN`を記録する（14章）。表の列がCSVに無ければそのカラムはnull
- `action`は常にnullとする。記録はイベントの種類を示さない
- **行を捨てない。** 時刻やパスが空の行も格納する（実測: Lenovo ThinkPadの標本の`UnassociatedFileEntries`の835行のうち56行が、`FullPath`・`Name`・`SHA1`とも空で、キーの時刻だけを持っていた）。パターンBで時刻を1つも持たない行は親だけを、パターンAでは時刻がnullの行を格納する

#### amcache_file_entries

親`amcache_file_entries`の1行がCSVの1行である。

| カラム名              | 型      | CSVの列                     | 内容                                                                    |
| --------------------- | ------- | --------------------------- | ----------------------------------------------------------------------- |
| `is_associated`       | INTEGER | —                           | bool。`AssociatedFileEntries.csv`の行は1、`UnassociatedFileEntries.csv`の行は0 |
| `application_name`    | TEXT    | `ApplicationName`           | `UnassociatedFileEntries.csv`では`Unassociated`。書かれたまま格納する    |
| `program_id`          | TEXT    | `ProgramId`                 |                                                                         |
| `sha1`                | TEXT    | `SHA1`                      |                                                                         |
| `is_os_component`     | INTEGER | `IsOsComponent`             | bool                                                                    |
| `full_path`           | TEXT    | `FullPath`                  |                                                                         |
| `name`                | TEXT    | `Name`                      |                                                                         |
| `file_extension`      | TEXT    | `FileExtension`             | 点なし（`exe`）。書かれたままにしない例外で、先頭の`.`を1つ外し、空になればnull（ADR-0239） |
| `product_name`        | TEXT    | `ProductName`               |                                                                         |
| `size`                | INTEGER | `Size`                      |                                                                         |
| `version`             | TEXT    | `Version`                   |                                                                         |
| `product_version`     | TEXT    | `ProductVersion`            |                                                                         |
| `long_path_hash`      | TEXT    | `LongPathHash`              |                                                                         |
| `binary_type`         | TEXT    | `BinaryType`                |                                                                         |
| `is_pe_file`          | INTEGER | `IsPeFile`                  | bool                                                                    |
| `bin_file_version`    | TEXT    | `BinFileVersion`            |                                                                         |
| `bin_product_version` | TEXT    | `BinProductVersion`         |                                                                         |
| `usn`                 | INTEGER | `Usn`                       | `usn_journal`・`mft_entries`との相関キー                                |
| `language`            | INTEGER | `Language`                  |                                                                         |
| `description`         | TEXT    | `Description`               |                                                                         |
| `original_file_name`  | TEXT    | `OriginalFileName`          |                                                                         |
| `publisher`           | TEXT    | `Publisher`                 |                                                                         |
| `sha256`              | TEXT    | `Sha256`                    |                                                                         |
| `key_name`            | TEXT    | `KeyName`                   | 項目のキーの名前                                                        |
| `appx_package_full_name` | TEXT | `AppxPackageFullName`       |                                                                         |
| `appx_package_relative_id` | TEXT | `AppxPackageRelativeId`   |                                                                         |

| `time_kind`                     | CSVの列                     | 内容                                   |
| ------------------------------- | --------------------------- | -------------------------------------- |
| `file_key_last_write_timestamp` | `FileKeyLastWriteTimestamp` | 項目のキーの最終書き込み時刻           |
| `link_date`                     | `LinkDate`                  | PEヘッダに記録されているリンク日時（UTC） |

##### 旧形式のCSVの列

**判定:** CSVの見出しに`FileIDLastWriteTimestamp`があれば旧形式として、なければ新形式として読む。判定はCSVのファイルごとで、列の順は問わない。`BinaryType`・`BinFileVersion`・`BinProductVersion`は両方の形式に同じ名前であるため、この判定で入れるカラムとゼロの扱いを決める。

旧形式のレジストリの値の名前は16進の番号で、CSVの列名はAmcacheParserが付けたものである（括弧内は値の番号）。新形式と同じ意味の列は同じカラムに入れ、ほかは別のカラムにする（ADR-0266）。`SHA1`・`FullPath`・`FileExtension`・`ProductName`（`0`）・`LinkDate`（`f`）は列名も同じで、上の表のとおりである。

| 旧形式のCSVの列             | カラム名                | 型      | 内容                                                              |
| --------------------------- | ----------------------- | ------- | ----------------------------------------------------------------- |
| `ProgramName`               | `application_name`      | TEXT    | `Root\Programs`から引いた名前。無ければ`Unassociated`（新形式と同じ作り） |
| `ProgramID`（`100`）        | `program_id`            | TEXT    |                                                                   |
| `FileID`                    | `key_name`              | TEXT    | 項目のキーの名前                                                  |
| `FileSize`（`6`）           | `size`                  | INTEGER |                                                                   |
| `CompanyName`（`1`）        | `publisher`             | TEXT    | 新形式は小文字化した値が入り、旧形式は書かれたまま                |
| `FileVersionString`（`5`）  | `version`               | TEXT    |                                                                   |
| `FileDescription`（`c`）    | `description`           | TEXT    |                                                                   |
| `LanguageID`（`3`）         | `language`              | INTEGER |                                                                   |
| `VolumeID`                  | `volume_id`             | TEXT    | ボリュームのキーの名前（GUID）                                    |
| `MFTEntryNumber`            | `mft_entry_number`      | INTEGER | AmcacheParserがキーの名前から作る値。`mft_entries.mft_entry`と結べる |
| `MFTSequenceNumber`         | `mft_sequence_number`   | INTEGER | 同上。**16の倍数のシーケンス番号は誤る**（下記）                  |
| `FileVersionNumber`（`2`）  | `file_version_number`   | TEXT    |                                                                   |
| `SwitchBackContext`（`4`）  | `switch_back_context`   | TEXT    |                                                                   |
| `SizeOfImage`（`7`）        | `size_of_image`         | INTEGER |                                                                   |
| `PEHeaderHash`（`8`）       | `pe_header_hash`        | TEXT    |                                                                   |
| `PEHeaderChecksum`（`9`）   | `pe_header_checksum`    | INTEGER |                                                                   |
| `LinkerVersion`（`d`）      | `linker_version`        | INTEGER | `0`はnull                                                         |
| `BinaryType`（`10`）        | `old_binary_type`       | INTEGER | 数値のコード。新形式の`binary_type`（語）とは別の語彙。`0`はnull  |
| `BinFileVersion`（`b`）     | `old_bin_file_version`  | TEXT    | 64ビット整数の10進表記。新形式の点区切りの版とは別の形。`0`はnull |
| `BinProductVersion`（`a`）  | `old_bin_product_version` | TEXT  | 同上                                                              |
| `IsLocal`（`16`）           | `is_local`              | INTEGER | 値が無い場合も`0`（下記）                                         |
| `GuessProgramID`            | `guess_program_id`      | INTEGER | 値が無い場合も`0`（下記）                                         |

| `time_kind`                      | 旧形式のCSVの列            | 内容                                        |
| -------------------------------- | -------------------------- | ------------------------------------------- |
| `file_key_last_write_timestamp`  | `FileIDLastWriteTimestamp` | 項目のキーの最終書き込み時刻（新形式と同じ） |
| `volume_id_last_write_timestamp` | `VolumeIDLastWriteTimestamp` | ボリュームのキーの最終書き込み時刻        |
| `last_modified`                  | `LastModified`（`11`）     | ファイルの更新時刻                          |
| `created`                        | `Created`（`12`）          | ファイルの作成時刻                          |
| `last_modified_store`            | `LastModifiedStore`（`17`） | 値`17`の時刻。Server 2012 R2の実物では136件すべてがファイルの`$SI`の更新時刻と一致した（差2秒以内） |

- **AmcacheParserは値が無い項目を`0`と書くことがある。** `BinaryType`・`BinFileVersion`・`BinProductVersion`・`LinkerVersion`の`0`は、実在しない値なのでnullにする。`IsLocal`・`GuessProgramID`の`0`は値が無いのか`0`なのかを区別できないため、そのまま格納する
- **シーケンス番号:** AmcacheParserはキーの名前の先頭4文字から末尾の`0`を除いて作るため、番号が16の倍数（16・32等）だと誤る（コードの読みによる。実例は未確認）。Runnerは値を作り直さず、そのまま格納する。`mft_entries`と結ぶときは、エントリ番号はボリュームの中の番号なので、先に対象のボリューム（`volume_id`・`full_path`のドライブ）が`mft_entries`のパーティションと対応することを確かめ、エントリ番号とパスの両方で照合する

#### amcache_driver_binaries

親`amcache_driver_binaries`の1行がCSVの1行である。

| カラム名                     | 型      | CSVの列                  |
| ---------------------------- | ------- | ------------------------ |
| `key_name`                   | TEXT    | `KeyName`                |
| `driver_name`                | TEXT    | `DriverName`             |
| `driver_in_box`              | INTEGER | `DriverInBox`（bool）    |
| `driver_is_kernel_mode`      | INTEGER | `DriverIsKernelMode`（bool） |
| `driver_signed`              | INTEGER | `DriverSigned`（bool）   |
| `driver_check_sum`           | INTEGER | `DriverCheckSum`         |
| `driver_company`             | TEXT    | `DriverCompany`          |
| `driver_id`                  | TEXT    | `DriverId`               |
| `driver_package_strong_name` | TEXT    | `DriverPackageStrongName` |
| `driver_type`                | TEXT    | `DriverType`             |
| `driver_version`             | TEXT    | `DriverVersion`          |
| `image_size`                 | INTEGER | `ImageSize`              |
| `inf`                        | TEXT    | `Inf`                    |
| `product`                    | TEXT    | `Product`                |
| `product_version`            | TEXT    | `ProductVersion`         |
| `service`                    | TEXT    | `Service`                |
| `wdf_version`                | TEXT    | `WdfVersion`             |

| `time_kind`                | CSVの列                 | 内容                                       |
| -------------------------- | ----------------------- | ------------------------------------------ |
| `key_last_write_timestamp` | `KeyLastWriteTimestamp` | 項目のキーの最終書き込み時刻               |
| `driver_time_stamp`        | `DriverTimeStamp`       | ドライバのPEヘッダのリンク日時（UTC）      |
| `driver_last_write_time`   | `DriverLastWriteTime`   | ドライバのファイルの最終書き込み時刻（UTC） |

`driver_type`は数値として書かれうるが、AmcacheParserがレジストリの値を文字列のまま出力するため、文字列のまま格納する。`driver_check_sum`はAmcacheParserが10進の整数として読んで出力する。

#### amcache_device_containers

1行がCSVの1行である（パターンA）。

| カラム名                                         | 型               | CSVの列                    |
| ------------------------------------------------ | ---------------- | -------------------------- |
| `key_name`                                       | TEXT             | `KeyName`                  |
| `key_last_write_timestamp`・`key_last_write_timestamp_unix_ms` | TEXT・INTEGER | `KeyLastWriteTimestamp`。時刻軸 |
| `categories`                                     | TEXT             | `Categories`               |
| `discovery_method`                               | TEXT             | `DiscoveryMethod`          |
| `friendly_name`                                  | TEXT             | `FriendlyName`             |
| `icon`                                           | TEXT             | `Icon`                     |
| `is_active`                                      | INTEGER          | `IsActive`（bool）         |
| `is_connected`                                   | INTEGER          | `IsConnected`（bool）      |
| `is_machine_container`                           | INTEGER          | `IsMachineContainer`（bool） |
| `is_networked`                                   | INTEGER          | `IsNetworked`（bool）      |
| `is_paired`                                      | INTEGER          | `IsPaired`（bool）         |
| `manufacturer`                                   | TEXT             | `Manufacturer`             |
| `model_id`                                       | TEXT             | `ModelId`                  |
| `model_name`                                     | TEXT             | `ModelName`                |
| `model_number`                                   | TEXT             | `ModelNumber`              |
| `primary_category`                               | TEXT             | `PrimaryCategory`          |
| `state`                                          | TEXT             | `State`                    |

#### amcache_device_pnps

1行がCSVの1行である（パターンA）。`Root\InventoryDevicePnp`のキーの記録であり、OSが把握したPnPデバイス（USBの記憶装置・電話・入力装置等）ごとに1行がある。

| カラム名                    | 型      | CSVの列                  |
| --------------------------- | ------- | ------------------------ |
| `key_name`                  | TEXT    | `KeyName`                |
| `key_last_write_timestamp`・`key_last_write_timestamp_unix_ms` | TEXT・INTEGER | `KeyLastWriteTimestamp`。時刻軸 |
| `bus_reported_description`  | TEXT    | `BusReportedDescription` |
| `class`                     | TEXT    | `Class`                  |
| `class_guid`                | TEXT    | `ClassGuid`              |
| `compid`                    | TEXT    | `Compid`                 |
| `container_id`              | TEXT    | `ContainerId`。`amcache_device_containers`の`key_name`と結べる |
| `description`               | TEXT    | `Description`            |
| `driver_id`                 | TEXT    | `DriverId`               |
| `driver_package_strong_name` | TEXT   | `DriverPackageStrongName`。`amcache_driver_packages`の`key_name`と結べる |
| `driver_name`               | TEXT    | `DriverName`             |
| `driver_ver_date`           | TEXT    | `DriverVerDate`（日付）  |
| `driver_ver_version`        | TEXT    | `DriverVerVersion`       |
| `enumerator`                | TEXT    | `Enumerator`             |
| `hwid`                      | TEXT    | `HWID`                   |
| `inf`                       | TEXT    | `Inf`                    |
| `install_state`             | INTEGER | `InstallState`           |
| `manufacturer`              | TEXT    | `Manufacturer`           |
| `matching_id`               | TEXT    | `MatchingId`             |
| `model`                     | TEXT    | `Model`                  |
| `parent_id`                 | TEXT    | `ParentId`               |
| `problem_code`              | INTEGER | `ProblemCode`            |
| `provider`                  | TEXT    | `Provider`               |
| `service`                   | TEXT    | `Service`                |
| `stackid`                   | TEXT    | `Stackid`                |
| `device_state`              | INTEGER | `DeviceState`            |
| `install_date`              | TEXT    | `InstallDate`（日付）    |
| `first_install_date`        | TEXT    | `FirstInstallDate`（日付） |
| `extended_infs`             | TEXT    | `ExtendedInfs`           |
| `upper_class_filters`       | TEXT    | `UpperClassFilters`      |
| `lower_class_filters`       | TEXT    | `LowerClassFilters`      |
| `upper_filters`             | TEXT    | `UpperFilters`           |
| `lower_filters`             | TEXT    | `LowerFilters`           |
| `device_interface_classes`  | TEXT    | `DeviceInterfaceClasses` |
| `location_paths`            | TEXT    | `LocationPaths`          |

`install_date`・`first_install_date`・`driver_ver_date`は日付であり、時刻軸にしない。AmcacheParserはこの3つをレジストリの値のまま`MM-DD-YYYY`で書く（Windows 11の標本の148行で、2つ目の数が12を超える行が138行あり、1つ目が12を超える行は無かった）。日付の基準のタイムゾーンは記録されないため、UTCの時刻にしない。

#### amcache_driver_packages

親`amcache_driver_packages`の1行がCSVの1行である。`Root\InventoryDriverPackage`のキーの記録であり、ドライバストアのパッケージごとに1行がある。

| カラム名                     | 型      | CSVの列                   |
| ---------------------------- | ------- | ------------------------- |
| `key_name`                   | TEXT    | `KeyName`。`amcache_driver_binaries`・`amcache_device_pnps`の`driver_package_strong_name`と結べる |
| `class`                      | TEXT    | `Class`                   |
| `directory`                  | TEXT    | `Directory`               |
| `driver_in_box`              | INTEGER | `DriverInBox`（bool）     |
| `hwids`                      | TEXT    | `Hwids`                   |
| `inf`                        | TEXT    | `Inf`                     |
| `provider`                   | TEXT    | `Provider`                |
| `submission_id`              | TEXT    | `SubmissionId`            |
| `sysfile`                    | TEXT    | `SYSFILE`                 |
| `version`                    | TEXT    | `Version`                 |
| `class_guid`                 | TEXT    | `ClassGuid`               |
| `driver_package_strong_name` | TEXT    | `DriverPackageStrongName` |
| `flight_ids`                 | TEXT    | `FlightIds`               |
| `recovery_ids`               | TEXT    | `RecoveryIds`             |
| `is_active`                  | INTEGER | `IsActive`                |

| `time_kind`                | CSVの列                 | 内容                                     |
| -------------------------- | ----------------------- | ---------------------------------------- |
| `key_last_write_timestamp` | `KeyLastWriteTimestamp` | 項目のキーの最終書き込み時刻             |
| `date`                     | `Date`                  | パッケージのドライバの日付（INFの`DriverVer`） |

`is_active`はAmcacheParserが`0`・`1`の数で書くため、bool（`True`・`False`）ではなくINTEGERとする。

Windows 11の標本では39行すべてが`DriverInBox`=`False`であり、OSに同梱のドライバのパッケージはこの表に現れなかった。`amcache_driver_binaries`・`amcache_device_pnps`の`driver_package_strong_name`のうち、この表に`key_name`があるのは同梱でないドライバのものに限られる（標本ではドライバ55件中9件、PnPデバイス142件中28件）。

---

## 10.4 Execution系

### prefetch_execution

1つのエントリーが`LastRun`, `PreviousRun[0-6]`と複数の実行時刻を持つため、これらを展開して別々の正規化エントリーにする（実行回数によっては`PreviousRun6`まで存在しない）。どの実行時刻かは子の`time_kind`が示す（本節「records table」）。`SourceCreate`, `SourceModified`, `SourceAccessed`はファイルシステムの値なので無視する。`FilesLoaded`は有益だが長いため正規化し、タイムラインを返す時に付加する。

`files_loaded`は**常に全エントリを格納する**。読み出し側も絞り込まず、大きさは配列の要素の数の上限とページで抑える（`docs/mcp/02-query-contract.md`「`prefetch_execution`の`files_loaded`射影」）。絞り込み済みの派生カラムを設けないのは、除外方針を取り込み時点で凍結すると方針変更のたびに全ケースの再解析が必要になるうえ、Runnerが「疑わしい」という判定を下したことになり証跡の中立性を損なうためである。

`directories`（`Directories`）はPrefetchが記録するディレクトリ参照の一覧であり、`files_loaded`と同じ規約で全エントリをJSON配列として格納する。`files_loaded`が「どのファイルを読んだか」を示すのに対し、`directories`は「どのフォルダを参照したか」を示す。実行体が個々のファイルを開かずにディレクトリだけを列挙した場合、痕跡は`directories`にしか残らない。実測（549件）で1件あたり平均32エントリ、合計1.76 MBであり、`files_loaded`（5.67 MB）の約31%にあたる。

`files_loaded`・`directories`とも、パスにはボリュームデバイス名が前置される（`\VOLUME{01dcea16f3c49a73-cef3d9c2}\WINDOWS\...`）。`mft_entries.path`との突合には接頭辞の除去が必要である（10.6節「他アーティファクトとの突合」）。

`detected_full_path`の決定（後述の前方一致）には、絞り込み前の全エントリを用いる。システムディレクトリに存在する実行体を引けなくなるためである。

`pf_files`（PFファイル1件）を親、`records`（実行時刻イベント）を子とする（パターンB）。

列は`SccaPrefetchRunner`（外部ツールを使わず`.pf`を直接読むRunner。両方の実行環境で使う。ADR-0274）が埋める。各列の取得元は後述の「SccaPrefetchRunner」に示す。

#### pf_files table

| カラム名             | 型                  | 備考                                                                                                       |
| -------------------- | ------------------- | ---------------------------------------------------------------------------------------------------------- |
| `id`                 | INTEGER PRIMARY KEY |                                                                                                            |
| `_host_id`           | TEXT                |                                                                                                            |
| `_artifact_id`       | TEXT                |                                                                                                            |
| `_source`            | TEXT                |                                                                                                            |
| `_partition` | TEXT | 共通仕様に従う（本章「条件付き共通カラム」）。`disk_image`由来でなければNULL |
| `executable_name`    | TEXT                |                                                                                                            |
| `detected_full_path` | TEXT                | null許容（観測不能、または前方一致で複数候補がヒットし一意に確定できない場合）                             |
| `pf_hash`            | TEXT                |                                                                                                            |
| `size`               | INTEGER             |                                                                                                            |
| `run_count`          | INTEGER             |                                                                                                            |
| `volumes`            | TEXT                | 参照ボリュームのJSON配列。下記「参照ボリューム」                                                           |
| `source_file`        | TEXT                | `.pf`のパス（アーティファクト内の相対パス。本章「共通規約」）                                              |
| `files_loaded`       | TEXT                |                                                                                                            |
| `directories`        | TEXT                |                                                                                                            |
| `details`            | TEXT                | 共通仕様に従う。格納するキーは下記「SccaPrefetchRunner」 |

`ExecutableName`はPrefetchの仕様上30文字までしか記録されず長いファイル名は途中で切れるため、`ExecutableName`を`FilesLoaded`内の各エントリに対する前方一致で検索して`detected_full_path`を決定する。前段として`FilesLoaded`のエントリに拡張子フィルタを適用し、候補を`.exe` / `.scr` / `.com`（大文字小文字を区別しない）に限定する。`.dll`等の関連モジュールや、`rundll32.exe`/`mmc.exe`等のホストプロセス経由で実行される`.cpl`/`.msc`等は`ExecutableName`として記録されることが原則ないため、誤マッチを避けて除外する。

候補が見つかったら、各候補についてWindowsがPrefetchのファイル名とヘッダのハッシュ（`pf_hash`）に使うハッシュを計算し直し、`pf_hash`と一致するかを確かめる（本節「パスのハッシュによる確認」）。

| 一致候補（フィルタ適用後） | ハッシュが一致する候補 | `detected_full_path` | `details.full_path_validated` | `details.path_match_candidates`                    |
| -------------------------- | ---------------------- | -------------------- | ----------------------------- | -------------------------------------------------- |
| 0件                        | —                      | NULL（観測不能）     | 設定しない                    | 設定しない                                         |
| 1件                        | その候補               | その値               | `true`                        | 設定しない                                         |
| 1件                        | 無し                   | その値               | `false`                       | 設定しない                                         |
| 2件以上                    | ちょうど1件            | 一致した候補         | `true`                        | ヒットした全候補パスを昇順ソートしたJSON配列で格納 |
| 2件以上                    | 無し、または2件以上    | NULL                 | 設定しない                    | ヒットした全候補パスを昇順ソートしたJSON配列で格納 |

曖昧性を握り潰さず可視化することを優先する。ハッシュで1件に決まった場合も、候補の一覧は残す。`full_path_validated`が`false`の値は、名前の一致だけで決めたものである。ホストプロセス（`svchost.exe`・`dllhost.exe`等）や`/prefetch:N`で起動されたものは、Windowsがコマンドラインの一部もハッシュに含めるため、正しいパスでも一致しない。

#### パスのハッシュによる確認

WindowsはPrefetchのハッシュを、実行ファイルのNTのデバイスのパス（`\DEVICE\HARDDISKVOLUME2\WINDOWS\SYSTEM32\CMD.EXE`の形）を大文字にしたUTF-16LEの各文字から計算する。各文字の下位バイト、上位バイトの順に、32ビットの符号なし整数として次のとおり畳み込む。

- フォーマットの版17（Windows XP・Server 2003）: `h = 0`から始め、各バイト`b`について`h = h × 37 + b`。最後に`h = h × 314159269`とし、`h`が`0x80000000`を超えれば`h = −h`（2の補数）、`h mod 1000000007`を値とする
- 版23以降（Vista以降）: `h = 314159`から始め、各バイト`b`について`h = h × 37 + b`。その`h`を値とする

計算はすべて32ビットで桁あふれさせる。

- 記録されたパスは、Windowsが自身の大文字の表ですでに大文字にしたものである（参照イメージの47,136件のパスに、ボリュームのGUIDを除いて小文字は無かった）。そこでUnicodeの大文字の変換はせず、ASCIIの`a`〜`z`だけを大文字にして、ほかの文字は記録のまま計算する。Unicodeの表の版（Pythonや.NETの版で変わる）に結果を左右させないためである
- PECmd（.NETの`ToUpperInvariant`で全体を大文字にする）が確かめる結果とは、ASCII以外の小文字が記録に残っている場合にだけ結果が違いうる

- Windows 10以降のPrefetchはパスを`\VOLUME{…}\…`の形で記録し、ハッシュの元になったデバイスの番号を残さない。そこで、パスそのものに加え、`\VOLUME{…}`を`\DEVICE\HARDDISKVOLUME1`〜`\DEVICE\HARDDISKVOLUME255`に置き換えたパスを順に試し、いずれかが一致すれば一致とする
- フォーマットの版はヘッダから決める
- 方法はPECmd 2026.10（`ExecutablePathResolver`と、Prefetchライブラリの`PrefetchHash`）と同じである（大文字の扱いを除く。上記）。参照イメージ（Lenovo ThinkPadのE01、版30の492ファイル）では、名前だけでは2件以上の候補が残った18ファイルのパスが決まる

候補は**昇順ソートして格納する**。`_source`単位のdelete&insertは同じ入力から同じ行を書き直すことを前提としており（8章「normalized.sqliteマージ規約」）、格納順が実行ごとに変わるとJSON文字列そのものが変化して、再解析のたびに無関係な差分が生じる。

```text
{"path_match_candidates": ["C:\\Program Files\\App\\SOME_VERY_LONG_APPLICATION_NAME.EXE", "C:\\Program Files\\App\\SOME_VERY_LONG_APPLICATION_NAME_HELPER.EXE"]}
```

#### 参照ボリューム

`volumes`はPrefetchファイルが参照するボリュームを、ファイル内の順のJSON配列で全件保持する。参照が無い場合は空配列`[]`とする。

| フィールド | 備考                                                     |
| ---------- | -------------------------------------------------------- |
| `serial`   | 32ビットボリュームシリアル（`CEF3D9C2`形式）             |
| `name`     | ボリュームデバイス名。`files_loaded`のパス接頭辞と同じ値 |
| `created`  | ISO 8601 UTC。null許容（FILETIMEが0の場合）              |

```json
[{"serial": "B6F1C893", "name": "\\VOLUME{0000000000000000-b6f1c893}", "created": null},
 {"serial": "CEF3D9C2", "name": "\\VOLUME{01dcea16f3c49a73-cef3d9c2}", "created": "2026-05-22T18:15:21.420043Z"}]
```

**先頭要素を主ボリュームとみなしてはならない。** 配列の順はファイル内の順であり、実行元ボリュームでも収集済みボリュームでもない。実測では`BITLOCKERWIZARDELEV.EXE`の1つ目が未収集ボリューム、2つ目が`$Boot`の示す収集済みボリュームであった。突合（10.6節「他アーティファクトとの突合」）は配列の全要素に対して行う。

`UNIQUE(_host_id, _artifact_id, _source, source_file)`。1つの`.pf`が1行であり、`source_file`だけで行が決まる。

#### SccaPrefetchRunner

`prefetch_dir`配下の`*.pf`（拡張子の大文字小文字を区別しない）を、サブディレクトリも含めて読む。Windows 10以降の圧縮形式（先頭`MAM`、LZXPRESS Huffman）は、MS-XCAの手順に従い、MAMヘッダが記録する展開後のサイズに達するまで展開してから読む（ADR-0030）。MAMヘッダが宣言する展開後のサイズが64 MiB（67,108,864バイト）を超えるファイルは、展開を始めずに展開の失敗として扱う。宣言は最大4 GiBまで書けるため、細工されたファイル1件でワーカーのメモリを使い切らせないための上限であり、実測（Windows 11の512件）の最大は920 KBであった。上限は設定項目にせず、Runnerの定数とする。対応するフォーマットのバージョンは17・23・26・30・31である。各フィールドの位置は、libsccaのフォーマット解説とPECmdの読み方が一致するところはそのとおりとし、一致しない実行回数の位置はlibsccaの記述に従う（ファイルの構造で位置を決める。実測のバージョン31の512件では両者が一致した）。

| カラム                | 取得元（SCCA構造）                                                                                                                                                                                                       |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `executable_name`     | ヘッダの実行ファイル名（UTF-16LE。最大30文字、最初のNULまで）                                                                                                                                                            |
| `pf_hash`             | ヘッダのパスハッシュ。ゼロ埋めしない大文字16進                                                                                                                                                |
| `size`                | ヘッダのファイルサイズ。圧縮形式ではヘッダが記録する展開後のサイズ                                                                                                                                |
| `run_count`           | ファイル情報ブロックの実行回数。ブロック先頭からの位置は、バージョン17が60、23が68、26が124、31が116。30はファイルメトリクス配列の開始位置でレイアウトを判別し、`0x130`（variant 1）なら124、`0x128`（variant 2）なら116 |
| `volumes`             | ボリューム情報の全エントリをファイル内の順で。`serial`はゼロ埋めしない大文字16進、`name`はデバイスパス、`created`はFILETIMEをUTCへ変換（0は`null`）                                                                      |
| `source_file`         | Runnerが列挙した`.pf`の、アーティファクト内の相対パス                                                                                                                                                                    |
| `files_loaded`        | ファイル名文字列領域をNUL区切りで分割した全エントリ（空要素を除く）。ファイル内の順                                                                                                                                      |
| `directories`         | 全ボリュームのディレクトリ文字列を、ボリュームの順、各ボリューム内の順で連結した配列                                                                                                                                     |
| `detected_full_path`  | 上述の候補の選び方と、パスのハッシュによる確認（版はヘッダから決める）                                                                                                                                                                                |
| 実行時刻（`records`） | ファイル情報ブロックの最終実行時刻のうち0でないもの。バージョン17・23は1個、26・30・31は最大8個。ファイル内の順の1つ目が`last_run`、2つ目以降が`previous_run_0`〜`previous_run_6`（本節「records table」） |

`details`に格納するのは次の4つである。

| キー                    | 格納する条件         | 値                                                                                                                                   |
| ----------------------- | -------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `Version`               | 常に                 | フォーマットのバージョンを表す名前（下表。PECmdと同じ語彙）                                                                              |
| `path_match_candidates` | 本節の表のとおり     | ヒットした全候補パスの昇順のJSON配列                                                                                                  |
| `full_path_validated`   | 本節の表のとおり     | 真偽値（本節「パスのハッシュによる確認」）                                                                                            |
| `incomplete_fields`     | 読み切れない列がある | 読み切れなかった`pf_files`の列名を昇順に並べたJSON配列。値域は`files_loaded`・`volumes`・`directories`。下記「読めたところまで残す」 |

| バージョン | `Version`                                              |
| ---------- | ------------------------------------------------------ |
| 17         | `Windows XP or Windows Server 2003`                    |
| 23         | `Windows Vista or Windows 7`                           |
| 26         | `Windows 8.0, Windows 8.1, or Windows Server 2012(R2)` |
| 30         | `Windows 10 or Windows 11`                             |
| 31         | `Windows 11`                                           |

解析が途中で止まったことは`incomplete_fields`で表す。

##### 読めたところまで残す

途中で壊れた`.pf`も、読めた範囲で行にする。行を作る下限は、**ヘッダとファイル情報ブロックが読めること**である。すなわち署名が`SCCA`で、バージョンが上記のいずれかであり、`executable_name`・`pf_hash`・`size`・`run_count`・実行時刻が得られること。バージョン30でファイルメトリクス配列の開始位置が`0x130`・`0x128`のいずれでもないファイルは、ファイル情報ブロックのレイアウトが定まらず`run_count`の位置がわからないため、下限を満たさない（libsccaもこのファイルを開かない）。圧縮形式の展開に失敗した場合（展開後のサイズに達する前に圧縮データが尽きた場合と、宣言された展開後のサイズが上限を超える場合を含む）と、下限を満たさない場合は行を作らない。ファイル情報ブロックを下限に含めるのは、実行時刻と実行回数がこのCapabilityの中心であり、それらを欠いた行はタイムラインに現れず、実行の事実も示さないためである。

下限を超えた部分は、ファイル名文字列領域（`files_loaded`）とボリューム情報（`volumes`・`directories`）を互いに独立に読む。一方が壊れていても他方は読む。各領域の途中で読めなくなった場合は、そこまでに読めた要素を残し、当該の列名を`incomplete_fields`へ入れる。ボリューム情報は固定長のエントリの配列であり、各エントリがデバイスパスとディレクトリ文字列の位置を個別に持つ。あるエントリ（デバイスパスを含む）が読めない場合は、そのボリュームを要素にせず、`volumes`と`directories`の両方を入れて次のエントリへ進む。エントリは読めてディレクトリ文字列だけが途中で読めない場合は、そのボリュームで読めたディレクトリを残し、`directories`を入れて次のエントリへ進む。いずれの領域でも、文字列の途中で領域が終わった場合、その文字列は要素にしない。`detected_full_path`は読めた`files_loaded`から決める。`files_loaded`が不完全な行では、本来の候補が欠けているために`null`となりうる。

`incomplete_fields`が無い行は、全領域を読み切った行である。`files_loaded`が空配列でも、`incomplete_fields`に`files_loaded`が無ければ「ファイル名文字列が記録されていなかった」ことを意味し、読めなかったこととは区別できる。

タスク単位の扱い（warningと失敗）は14.2節「warning code定義（SccaPrefetchRunner）」が正本である。

raw出力は8章「外部プロセスを持たないRunnerのraw出力規約」に従い、`raw/scca/`へ`.pf`1件につき1行のJSONLとして書き出す。正規化で変換する前の値（FILETIMEとシリアルの整数値、圧縮の有無）を残し、行にならなかった`.pf`と部分行の`.pf`についても、読めなかった領域と例外種別を記録する。

#### records table

| カラム名            | 型                  | 備考 / 対応JSONフィールド                         |
| ------------------- | ------------------- | ------------------------------------------------- |
| `id`                | INTEGER PRIMARY KEY |                                                   |
| `pf_file_id`        | INTEGER             | `pf_files.id` への FK                             |
| `action`            | TEXT                | `EXECUTE` 固定                                    |
| `timestamp`         | TEXT                | ISO 8601 datetime / `LastRun`, `PreviousRun[0-6]` |
| `timestamp_unix_ms` | INTEGER             | `timestamp` を unix_ms に変換                     |
| `time_kind`         | TEXT                | 下表                                              |

| `time_kind`                        | 取得元                       |
| ---------------------------------- | ---------------------------- |
| `last_run`                         | 最終実行時刻の並びの1つ目   |
| `previous_run_0`〜`previous_run_6` | 同じ並びの2つ目〜8つ目      |

- 番号は記録の位置であり、0の時刻は子にしないが、後ろの番号を詰めない。`PreviousRun1`が空で`PreviousRun2`がある行では、`previous_run_2`の子があり`previous_run_1`の子は無い
- 同じ値の実行時刻が2つの位置にあっても、それぞれを子にする。`time_kind`が異なるため重複ではない（本章「パターンB」）
- `action`はすべて`EXECUTE`とする

UNIQUE制約なし（重複排除はRunner側。共通規約）。

### recentfilecache_entries

`RecentFileCache.bcf`（3.1.7節）が記録するパスを、1パス1行として格納する。パターンA。`RecentFileCacheRunner`がファイルを自前で読む（ADR-0068）。

このファイルは、互換性ライブラリが6.1系のWindows 7・Server 2008 R2で、実行されたPEのうちAeLookupSvcが互換性の確認を行ったもののパスと、その依存ファイルのパスを記録する。毎晩のProgramDataUpdaterタスクが空にするため、前回の実行より後の分だけが残る。すべての実行が記録されるわけではなく（USB・ネットワーク共有からの実行は記録されず、置き場所やファイルが置かれてからの時間でも変わる）、並びは時系列とは限らない。**時刻は記録されない。** このCapabilityは時刻軸を持たず、`action`はnullとする。ファイルがいつ書かれたかは、`$MFT`を収集していれば`mft_entries`で同じファイルの時刻を見る。

#### ファイルの読み取り

| 位置   | 長さ | 内容                                                                                       |
| ------ | ---- | ------------------------------------------------------------------------------------------ |
| `0x00` | 16   | 固定値`FE FF EE FF 11 22 00 00 03 00 00 00 01 00 00 00`                                     |
| `0x10` | 4    | 意味の分からない値（ファイル全体の単純なCRC32ではない）                                    |
| `0x14` | 可変 | エントリの並び。各エントリは`[文字数(4)][UTF-16LEのパス(文字数×2)][終端の0(2)]`。ファイルの終わりまで続き、件数はどこにも無い |

- 先頭16バイトが固定値と一致しないファイルは読まず、`W_RECENTFILECACHE_UNREADABLE`とする
- エントリの途中でファイルが終わる（文字数がファイルの残りを超える）場合は、それより前のエントリを格納し、残りの長さを添えて`W_RECENTFILECACHE_UNREADABLE`とする
- 読んだファイルがすべてこのどちらかで1行にもならない場合は`E_PARSE_RECENTFILECACHE_INVALID`とする（14章）。パスが1つも無い正しい形式のファイル（ヘッダだけ）は0件で`completed`とする

#### カラム定義(recentfilecache_entries)

| カラム名      | 型      | 備考                                                                                 |
| ------------- | ------- | ------------------------------------------------------------------------------------ |
| `path`        | TEXT    | 記録されたパス。ファイルのとおり（小文字）に格納し、大文字小文字を変えない           |
| `entry_index` | INTEGER | ファイル内でのエントリの位置（0始まり）                                              |
| `source_file` | TEXT    | `.bcf`のパス（アーティファクト内の相対パス。入力がファイルならそのファイル名）       |
| `details`     | TEXT    | 共通仕様に従う。`header_unknown`（`0x10`の4バイトをリトルエンディアンの整数として`0x`と8桁の16進で） |

`UNIQUE(_host_id, _artifact_id, _source, source_file, entry_index)`。

---

## 10.5 アクセス履歴系 (Access History)

LNKファイルとJump Listは「プロセスが実行された」という直接証跡ではなく、「ユーザーがそのパスにアクセスした」という操作履歴を表す。`action`語彙もCREATE/MODIFY/ACCESS（EXECUTEではない）でありExecution系とは性質が異なるため、別グループに分類する。

ShellBags（`shellbag_access`）は「ユーザーがそのフォルダを表示した」、ごみ箱（`recycle_bin_entries`）は「ユーザーがそのファイルをごみ箱へ移した」という操作履歴であり、同じグループに置く。

`lnk_access`・`jumplist_access`は1エントリが複数の時刻を持つため、親テーブル（エントリ情報）と子テーブル（`records`、時刻イベント）の2層構造を採用する（パターンB）。ターゲットファイルが削除された後もタイムラインを再構成できることが主な目的である。`shellbag_access`もパターンBである（10.5節）。`recycle_bin_entries`はパターンAである。

**パスフィールドのエンコーディング（`lnk_access`・`jumplist_access`共通）**: LNK形式の`VolumeInfo.VolumeLabel`および`LinkInfo.LocalBasePath`はANSIバイト列として格納されており、日本語等の非ASCII文字を含む場合に出力で文字化けが発生することがある（LNKフォーマットの構造上の制限）。Runnerは生値をそのまま格納しエンコーディング変換は行わない。MCPクエリでは文字化けの影響を受けない`target_id_path`（Shell ID List由来、Unicode正確）を優先的に使用すること。

### lnk_access

`TargetCreated`, `TargetModified`, `TargetAccessed`, `TrackerCreatedOn`を展開して別々の正規化エントリにする。`SourceCreated`, `SourceModified`, `SourceAccessed`はファイルシステムの値なので無視する。

LECmdは、読めなかったショートカットや書けなかった出力を標準出力の「`Error …`」「`Unable to …`」の行で知らせる。開けないファイルやフォルダがあれば終了コード1、壊れたファイルだけなら0で終わり、どちらでもRunnerは出力を読む（8章「EZ Toolsの終了コード」）。これらのショートカットはJSONに現れないため、Runnerは`W_LECMD_ERROR`として記録する（14章「warning code定義（LECmd Runner）」）。すべてのショートカットが読めずJSONが作られない場合は`E_TOOL_OUTPUT_MISSING`とし、LECmdのエラーを添える。

LinkInfoもシェルアイテムも持たないショートカットは`local_path`と`target_id_path`がnullで、実行先は`relative_path`と`environment_variables`にだけある。`environment_variables`・`icon_location`・`show_window`・`anomalies`はLECmdが書いた値のままで、悪性の判定はしない。パスの検索と`show_window`の集約をするため、`details`ではなくカラムにする（ADR-0291）。

#### lnk_files table

| カラム名              | 型                  | 備考 / 対応JSONフィールド                                                                                                                                                                                                |
| --------------------- | ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `id`                  | INTEGER PRIMARY KEY |                                                                                                                                                                                                                          |
| `_host_id`            | TEXT                |                                                                                                                                                                                                                          |
| `_artifact_id`        | TEXT                |                                                                                                                                                                                                                          |
| `_source`             | TEXT                |                                                                                                                                                                                                                          |
| `_partition` | TEXT | 共通仕様に従う（本章「条件付き共通カラム」）。`disk_image`由来でなければNULL |
| `local_path`          | TEXT                | LNK LinkInfoのパスフィールド（`LocalPath`）。null許容（SMB等ネットワークパスではnull）。文字化けの可能性あり（本節冒頭）                                                                                                 |
| `target_id_path`      | TEXT                | Shell ID List由来の再構成パス（`TargetIDAbsolutePath`）。Unicode正確。null許容（Shell ID Listが存在しない場合）。論理プレフィックスを含む（例：`This PC\C:\...`、`Internet Folder\https://...`、`ControlPanelHome\...`） |
| `arguments`           | TEXT                | 引数なしの場合は空文字 / `Arguments`                                                                                                                                                                                     |
| `size`                | INTEGER             | `FileSize`                                                                                                                                                                                                               |
| `relative_path`       | TEXT                | `RelativePath`                                                                                                                                                                                                           |
| `working_directory`   | TEXT                | `WorkingDirectory`                                                                                                                                                                                                       |
| `volume_serial`       | TEXT                | `VolumeSerialNumber`                                                                                                                                                                                                     |
| `volume_label`        | TEXT                | `VolumeLabel`。文字化けの可能性あり（本節冒頭）                                                                                                                                                                          |
| `machine_id`          | TEXT                | `MachineID`                                                                                                                                                                                                              |
| `mac_addr`            | TEXT                | `MachineMACAddress`                                                                                                                                                                                                      |
| `target_mft_entry`    | INTEGER             | `TargetMFTEntryNumber`（16進文字列を整数へ変換）。null許容。下記「ターゲットのMFT参照」                                                                                                                                  |
| `target_mft_sequence` | INTEGER             | `TargetMFTSequenceNumber`（同上）。null許容                                                                                                                                                                              |
| `drive_type`          | TEXT                | `DriveType`。null許容（LinkInfoのボリューム情報が無い場合）                                                                                                                                                              |
| `environment_variables` | TEXT              | `EnvironmentVariables`（EnvironmentVariableDataBlockの実行先）。無ければnull |
| `icon_location`       | TEXT                | `IconLocation`。無ければnull |
| `show_window`         | TEXT                | `ShowWindow`（`SwShowminnoactive`等）。無ければnull |
| `anomalies`           | TEXT                | `Anomalies`。LECmdがそのショートカットについて挙げた問題を`\|`でつないだ文。無ければnull |
| `source_file`         | TEXT                | LNKファイルのパス（アーティファクト内の相対パス。本章「共通規約」）/ `SourceFile`                                                                                                                                       |
| `details`             | TEXT                | 共通仕様に従う。格納する元フィールド: `FileAttributes`, `HeaderFlags`, `MACVendor`, `ExtraBlocksPresent`                                                                                                                  |

`UNIQUE(_host_id, _artifact_id, _source, source_file)`。LECmdは1つのLNKファイルを1行で出力するため、`source_file`だけで行が決まる。

#### ターゲットのMFT参照

LNKのシェルアイテムはターゲットの**MFTエントリ番号とシーケンス番号**を保持しており、LECmd / JLECmdは`0x3DD44`のような16進文字列として出力する。Runnerはこれを整数へ変換して専用カラムへ格納する。`details`のJSON内に文字列のまま残すと結合に使えないためである。

`mft_entries`との結合には**必ず`(target_mft_entry, target_mft_sequence)`の両方を用いる**。エントリ番号だけで結合すると、削除後に再利用されたエントリで無関係なファイルと誤って結合する。実測（同一ホストのLNK 4件）を次に示す。

| LNK                 | 参照           | 収集時点の`mft_entries`                |
| ------------------- | -------------- | -------------------------------------- |
| `GitHubDesktop.exe` | 451754 / seq 5 | 一致（同一パスの実行ファイル）         |
| `Evernote.exe`      | 253252 / seq 5 | seq 22の別ファイルが占有（再利用済み） |

シーケンス番号を含めた結合で「一致なし」となるのは、**ショートカットが指していたファイルが削除され、そのMFTエントリが再利用された**ことを示す所見であり、誤りではない。ブラウザや常駐アプリの自動更新でも日常的に発生する（実測では4件中3件）。

パスによる結合（`lnk_access.local_path` ↔ `mft_entries.path`）はリネーム・移動で成立しなくなるため、MFT参照を持つ行ではそちらを優先する。

#### records table

| カラム名            | 型                  | 備考 / 対応JSONフィールド                                                                   |
| ------------------- | ------------------- | ------------------------------------------------------------------------------------------- |
| `id`                | INTEGER PRIMARY KEY |                                                                                             |
| `lnk_file_id`       | INTEGER             | `lnk_files.id` への FK                                                                      |
| `action`            | TEXT                | CREATE / MODIFY / ACCESS                                                                    |
| `timestamp`         | TEXT                | ISO 8601 datetime / `TargetCreated`, `TargetModified`, `TargetAccessed`, `TrackerCreatedOn` |
| `timestamp_unix_ms` | INTEGER             | `timestamp` を unix_ms に変換                                                               |
| `time_kind`         | TEXT                | 下表                                                                                        |

| `time_kind`          | LECmdのフィールド  | `action` |
| -------------------- | ------------------ | -------- |
| `target_created`     | `TargetCreated`    | `CREATE` |
| `target_modified`    | `TargetModified`   | `MODIFY` |
| `target_accessed`    | `TargetAccessed`   | `ACCESS` |
| `tracker_created_on` | `TrackerCreatedOn` | `CREATE` |

`action`は2つのフィールドを`CREATE`へ写像するため、どの時刻かは`time_kind`で区別する。`TargetCreated`はターゲットのファイルの作成時刻、`TrackerCreatedOn`はTrackerDataBaseBlockが記録するLNKの生成時刻であり、別物である。空のフィールドは子にしない。

UNIQUE制約なし（重複排除はRunner側。共通規約）。

### jumplist_access

JLECmdの出力（AutomaticDestinations CSV / CustomDestinations CSV）を基準に定義する。Runnerは`TargetIDAbsolutePath`が計算済みで提供されるCSVフォーマットを使用する。

1エントリが複数の時刻（`TargetCreated` / `TargetModified` / `TargetAccessed` / `TrackerCreatedOn` / DestList `LastModified`）を持つため、`jumplist_files`を親、`records`を子とする。

JLECmdは、読めなかったジャンプリストや書けなかったCSVを標準出力の「`Error …`」「`Unable to …`」の行で知らせる。開けないファイルやフォルダがあれば終了コード1、壊れたファイルだけなら0で終わり、どちらでもRunnerは出力を読む（8章「EZ Toolsの終了コード」）。これらの行はCSVに現れないため、Runnerは`W_JLECMD_ERROR`として記録する（14章「warning code定義（JLECmd Runner）」）。中身の無いCustomDestinations（JLECmdが`Empty custom destinations jump list`と出すもの）と、DestListが空のAutomaticDestinationsは、行を持たない正常なファイルでありwarningにしない。

#### ジャンプリストのファイル構造

`jumplist_files`のカラムは2つの異なる構造体から供給される。どちらの由来かでカバー範囲も意味も異なるため、形式を先に示す。

`.automaticDestinations-ms`は**OLE複合ファイル**であり、内部に2種類のストリームを持つ。

```text
xxxxxxxxxxxxxxxx.automaticDestinations-ms   (OLE Compound File)
├─ "DestList" ストリーム                     → JLECmd JSON: DestListEntries[]
│    ジャンプリスト自身の索引。1エントリ = 最近使った項目1件
│    EntryNumber / MRUPosition / InteractionCount / Pinned / Path
│    Hostname / MacAddress / CreatedOn / LastModified
│
└─ 番号付きストリーム × エントリ数            → JLECmd JSON: DestListEntries[].Lnk
     それぞれが完全なLNKファイル
     ├─ TargetIDs    (Shell Itemリスト)      → target_id_path
     ├─ LinkInfo     (LocalPath / VolumeSerialNumber 等)
     └─ ExtraBlocks[] (LNK形式のExtraDataセクション)
          ├─ TrackerDataBaseBlock : MachineId / MacAddress / CreationTime / droid GUID
          ├─ PropertyStoreDataBlock
          ├─ IconEnvironmentDataBlock
          └─ ...
```

**`.customDestinations-ms`は複合ファイルではなく、LNKを連結しただけの形式でDestListを持たない。** Custom側でDestList由来のカラム（`destlist_path`、`destlist_hostname`、`destlist_mac_addr`、`mru`、`interaction_count`、`pin_status`、`entry_number`）が常にnullとなるのはこのためである。

記録主体が異なる点が重要である。

| 構造体                 | 記録主体                                           | 意味                                             |
| ---------------------- | -------------------------------------------------- | ------------------------------------------------ |
| DestList               | **そのマシンのシェル**                             | 「このアプリのジャンプリストにこの項目を載せた」 |
| `TrackerDataBaseBlock` | **Distributed Link Trackingサービス**（LNK生成時） | 「このリンクオブジェクトはマシンXで生成された」  |

TrackerDataBlockはLNKと一緒に移動する。ショートカットや文書が別マシンからコピーされた場合、あるいはプロファイルがローミングした場合、TrackerDataBlockには元のマシンが残り、DestListには表示したマシンが記録される。両者が食い違う行はこの状況を示す所見である。

JLECmdのCSV列と構造体の対応を次に示す。JSON出力では`CreationTime`という名前のフィールドが2箇所（`DestListEntries[].CreatedOn`とTrackerDataBlockの`CreationTime`）に現れるため、CSVの列名で区別する。

| CSV列                                                 | JSONパス                                                           | 由来             |
| ----------------------------------------------------- | ------------------------------------------------------------------ | ---------------- |
| `Hostname` / `MacAddress`                             | `DestListEntries[].Hostname` / `.MacAddress`                       | DestList         |
| `CreationTime`                                        | `DestListEntries[].CreatedOn`                                      | DestList         |
| `LastModified`                                        | `DestListEntries[].LastModified`                                   | DestList         |
| `Path`                                                | `DestListEntries[].Path`                                           | DestList         |
| `MachineID` / `MachineMACAddress`                     | `…Lnk.ExtraBlocks[TrackerDataBaseBlock].MachineId` / `.MacAddress` | LNK              |
| `TrackerCreatedOn`                                    | `…Lnk.ExtraBlocks[TrackerDataBaseBlock].CreationTime`              | LNK              |
| `TargetCreated` / `TargetModified` / `TargetAccessed` | `…Lnk`のヘッダ                                                     | LNK              |
| `SourceCreated` / `SourceModified` / `SourceAccessed` | ジャンプリストファイル自身のMACB                                   | ファイルシステム |

参照ホストの実測（全ジャンプリストファイル）では、ExtraBlocksの内訳は`PropertyStoreDataBlock` 253、`TrackerDataBaseBlock` 201、`IconEnvironmentDataBlock` 50、`VistaAndAboveIdListDataBlock` 1、`EnvironmentVariableDataBlock` 1であった。**TrackerDataBlockを持たないLNKが存在する**ため、LNK由来のカラムは常に埋まるとは限らない。

**DestListに無い項目**: JLECmdは`--withDir`を付けると、AutomaticDestinationsの中にあってDestListに無い項目も出力する（CSVの`Notes`が`Found in Directory, not DestList`）。Runnerは通常の起動の後に`--withDir`を付けてもう一度起動し、2回目の出力からはこの行だけを足す（ADR-0291）。2回に分けるのは、`--withDir`ではDestListに無い項目が1つ読めないだけでそのファイル全体が失敗し、DestListにある項目まで失われるためである。足した行は`details.Notes`で区別でき、DestList由来のカラムはnullのままである。`entry_index`は同じファイルの他の行の後に続く。DestListに無い理由（破損・削除・上書き等）はこの出力からは分からない。

#### jumplist_files table

| カラム名              | 型                  | 備考 / 対応CSVフィールド                                                                                                                                                                                                           |
| --------------------- | ------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `id`                  | INTEGER PRIMARY KEY |                                                                                                                                                                                                                                    |
| `_host_id`            | TEXT                |                                                                                                                                                                                                                                    |
| `_artifact_id`        | TEXT                |                                                                                                                                                                                                                                    |
| `_source`             | TEXT                |                                                                                                                                                                                                                                    |
| `_partition` | TEXT | 共通仕様に従う（本章「条件付き共通カラム」）。`disk_image`由来でなければNULL |
| `source_file`         | TEXT                | ジャンプリストのファイルのパス（アーティファクト内の相対パス。本章「共通規約」）/ `SourceFile`                                                                                                                                    |
| `app_id`              | TEXT                | `AppId`                                                                                                                                                                                                                            |
| `app_id_description`  | TEXT                | `AppIdDescription`。null許容（未解決AppIdの場合）                                                                                                                                                                                  |
| `entry_type`          | TEXT                | `automatic` / `custom`                                                                                                                                                                                                             |
| `entry_index`         | INTEGER             | Runnerが採番する、同一`source_file`内でのCSV出現順（0始まり）                                                                                                                           |
| `entry_number`        | INTEGER             | DestListエントリ番号（`EntryNumber`）。JLECmdのCSVは16進（大文字、`0x`なし。例: `7C`）で書くため、16進として整数へ変換する（`7C`→124）。null許容（Customは常にnull。16進として読めない値もnull） |
| `mru`                 | INTEGER             | MRU順位（`MRU`）。null許容（Customはnull）                                                                                                                                                                                         |
| `interaction_count`   | INTEGER             | 操作回数（`InteractionCount`）。null許容（Customはnull）                                                                                                                                                                           |
| `pin_status`          | INTEGER             | ピン留め状態（`PinStatus`）。bool（0/1）。`True`→1、`False`→0、それ以外（空セルを含む）はnull。null許容（Customはnull）                                                                                                              |
| `entry_name`          | TEXT                | Customのカテゴリラベル（`EntryName`）。null許容（Automaticはnull）。Tasks相当の無名カテゴリは空文字。アプリおよびOSロケール依存の自由文字列（例：`最近閉じた項目`）                                                                |
| `destlist_path`       | TEXT                | DestList直接記録のパスフィールド（`Path`）。UTF-16LE由来のため常にUnicode正確。null許容（Customはnull）。ファイルパス・UNCパス・GUIDパス（例：`::{GUID}\\...`）・URLなどアプリ依存の値が入る                                       |
| `local_path`          | TEXT                | LNK LinkInfoのパスフィールド（`LocalPath`）。null許容（SMB等ネットワークパスではnull）。文字化けの可能性あり（本節冒頭）                                                                                                           |
| `target_id_path`      | TEXT                | Shell ID List由来の再構成パス（`TargetIDAbsolutePath`）。Unicode正確。null許容（Shell ID Listが存在しない場合）。論理プレフィックスを含む                                                                                          |
| `arguments`           | TEXT                | 引数なしの場合は空文字 / `Arguments`                                                                                                                                                                                               |
| `relative_path`       | TEXT                | `RelativePath`。無い場合は空文字（`lnk_access`と同じ）                                                                                                                                                                             |
| `working_directory`   | TEXT                | `WorkingDirectory`。無い場合は空文字（`lnk_access`と同じ）                                                                                                                                                                         |
| `drive_type`          | TEXT                | `DriveType`。null許容（観測不能）                                                                                                                                                                                                  |
| `size`                | INTEGER             | `FileSize`。null許容（観測不能）                                                                                                                                                                                                   |
| `machine_id`          | TEXT                | `MachineID`（LNKのTrackerDataBlock）。null許容（観測不能）                                                                                                                                                                         |
| `mac_addr`            | TEXT                | `MachineMACAddress`（LNKのTrackerDataBlock）。null許容（観測不能）                                                                                                                                                                 |
| `destlist_hostname`   | TEXT                | `Hostname`（DestListエントリ）。null許容。Customは常にnull                                                                                                                                                                         |
| `destlist_mac_addr`   | TEXT                | `MacAddress`（DestListエントリ）。null許容。Customは常にnull                                                                                                                                                                       |
| `volume_serial`       | TEXT                | `VolumeSerialNumber`。null許容（観測不能）                                                                                                                                                                                         |
| `volume_label`        | TEXT                | `VolumeLabel`。null許容（観測不能）。文字化けの可能性あり（本節冒頭）                                                                                                                                                              |
| `target_mft_entry`    | INTEGER             | `TargetMFTEntryNumber`（16進文字列を整数へ変換）。null許容。`lnk_access`と同じ扱い                                                                                                                                                 |
| `target_mft_sequence` | INTEGER             | `TargetMFTSequenceNumber`（同上）。null許容                                                                                                                                                                                        |
| `details`             | TEXT                | 共通仕様に従う。格納する元フィールド：`CommonPath`、`Notes`、`FileBirthDroid`、`FileDroid`、`VolumeBirthDroid`、`VolumeDroid`、`DestListVersion`、`LastUsedEntryNumber`、`HasSps` |

`UNIQUE(_host_id, _artifact_id, _source, source_file, entry_index)`。AutomaticとCustomは別のファイルであり、どちらも1つのファイルの中のCSVの出現順で行が決まる。

CustomDestinationsは自然キーを持たない。`entry_name`は空文字となることが多く、同一の`local_path`・`arguments`を持つ別エントリが同一ファイル内に共存しうる（例: PowerShellのJump Listは`powershell_ise.exe`に対し、`HeaderFlags`の`RunAsUser`の有無だけが異なる「管理者として実行」用と通常用の2エントリを持つ）。CSV出現順のみが安定した識別子であるため`entry_index`を採番して用いる。Automaticの`entry_number`は識別子に使える値だが、Customに無いため一意キーを2つに分けることになる。Runnerは実行のたびに自身の行をすべて入れ替える（8章「normalized.sqliteマージ規約」）ため、出現順をキーにしても行は失われない。

#### フィールドマッピング

| カラム名             | AutomaticDestinations CSV               | CustomDestinations CSV                  |
| -------------------- | --------------------------------------- | --------------------------------------- |
| `source_file`        | `SourceFile`                            | `SourceFile`                            |
| `app_id`             | `AppId`                                 | `AppId`                                 |
| `app_id_description` | `AppIdDescription`                      | `AppIdDescription`                      |
| `entry_type`         | `automatic` 固定                        | `custom` 固定                           |
| `entry_index`        | CSV出現順（Runner採番）                 | CSV出現順（Runner採番）                 |
| `entry_number`       | `EntryNumber`（16進）                   | null                                    |
| `mru`                | `MRU`                                   | null                                    |
| `interaction_count`  | `InteractionCount`                      | null                                    |
| `pin_status`         | `PinStatus`                             | null                                    |
| `entry_name`         | null                                    | `EntryName`（空セル → 空文字）          |
| `destlist_path`      | `Path`                                  | null                                    |
| `local_path`         | `LocalPath`（空セル → null）            | `LocalPath`（空セル → null）            |
| `target_id_path`     | `TargetIDAbsolutePath`（空セル → null） | `TargetIDAbsolutePath`（空セル → null） |
| `arguments`          | `Arguments`（空セル → 空文字）          | `Arguments`（空セル → 空文字）          |
| `relative_path`      | `RelativePath`（空セル → 空文字）       | `RelativePath`（空セル → 空文字）       |
| `working_directory`  | `WorkingDirectory`（空セル → 空文字）   | `WorkingDirectory`（空セル → 空文字）   |
| `drive_type`         | `DriveType`（空セル → null）            | `DriveType`（空セル → null）            |
| `machine_id`         | `MachineID`（空セル → null）            | `MachineID`（空セル → null）            |
| `mac_addr`           | `MachineMACAddress`（空セル → null）    | `MachineMACAddress`（空セル → null）    |
| `destlist_hostname`  | `Hostname`（空セル → null）             | null（DestListを持たない）              |
| `destlist_mac_addr`  | `MacAddress`（空セル → null）           | null（DestListを持たない）              |
| `volume_serial`      | `VolumeSerialNumber`（空セル → null）   | `VolumeSerialNumber`（空セル → null）   |
| `volume_label`       | `VolumeLabel`（空セル → null）          | `VolumeLabel`（空セル → null）          |

#### records table

| カラム名            | 型                  | 備考                        |
| ------------------- | ------------------- | --------------------------- |
| `id`                | INTEGER PRIMARY KEY |                             |
| `jumplist_file_id`  | INTEGER             | `jumplist_files.id` へのFK  |
| `action`            | TEXT                | CREATE / MODIFY / ACCESS    |
| `timestamp`         | TEXT                | ISO 8601 datetime           |
| `timestamp_unix_ms` | INTEGER             | `timestamp` をunix_msに変換 |
| `time_kind`         | TEXT                | 下記「recordsのtimestampマッピング」 |

UNIQUE制約なし（重複排除はRunner側。共通規約）。

#### 2つのマシン識別情報

JLECmdは出所の異なる2組のマシン識別情報を出力する。片方だけを残すと、もう片方しか持たないエントリの情報が失われる。詳細と却下した代替案はADR-0019。

| カラム                                    | 出所                          | 存在するエントリ              |
| ----------------------------------------- | ----------------------------- | ----------------------------- |
| `machine_id` / `mac_addr`                 | 埋め込みLNKのTrackerDataBlock | AutomaticとCustomの両方       |
| `destlist_hostname` / `destlist_mac_addr` | DestListエントリ自身          | Automaticのみ（Customはnull） |

`machine_id` / `mac_addr`は`lnk_access`の同名カラムと同一の意味（LNKのTrackerDataBlock）であり、2つのCapabilityはこの組で結合できる。

**CustomDestinationsはDestListを持たない。** Custom側でDestList由来の値を期待してはならない。

実測（Automatic 170エントリ）では、両方を持つ143件のうちホスト名は142/142一致、MACは142/143一致であった。不一致の1件は「エントリを記録したマシンとショートカットを作成したマシンが異なる」ことを示す所見であり、`destlist_mac_addr <> mac_addr`で抽出できる。

#### recordsのtimestampマッピング

| `time_kind`              | `action` | Automatic                                  | Custom                 |
| ------------------------ | -------- | ------------------------------------------ | ---------------------- |
| `target_created`         | `CREATE` | `TargetCreated`                            | `TargetCreated`        |
| `target_modified`        | `MODIFY` | `TargetModified`                           | `TargetModified`       |
| `target_accessed`        | `ACCESS` | `TargetAccessed`                           | `TargetAccessed`       |
| `tracker_created_on`     | `CREATE` | `TrackerCreatedOn`                         | `TrackerCreatedOn`     |
| `destlist_creation_time` | `CREATE` | `CreationTime`（DestListのentry生成）      | —（Customは持たない）  |
| `destlist_last_modified` | `ACCESS` | `LastModified`（DestListのlast_opened。常に非null） | —（Customは持たない）  |

空セルの時刻は子にしない。`time_kind`はCSVの列名をsnake_caseにしたものであり、DestList由来の2つには、同じ由来の親のカラム（`destlist_path`等）と同じ接頭辞`destlist_`を付ける。`CreationTime`・`LastModified`のままでは、ターゲットやLNKの時刻と取り違えるためである。

`TrackerCreatedOn`はTrackerDataBaseBlockのLNK生成時刻であり、`action=CREATE`を付与する（`lnk_access`の`records`と統一）。`TargetCreated`（ターゲットファイルの作成時刻）とは意味が異なり、`action`ではなく`time_kind`で区別する。

`CreationTime`はDestListエントリが作成された時刻であり、そのアプリケーションがそのターゲットを**最初に開いた**時刻にあたる。`LastModified`（最後に開いた時刻）と対になる。

**ファイルシステム由来の時刻ではない。** JLECmdのJSON出力では`DestListEntries[].CreatedOn`に現れ、DestListエントリ構造体が保持する値である。`.automaticDestinations-ms`ファイル自体のMACBは`SourceCreated` / `SourceModified` / `SourceAccessed`として別に出力されており、本Capabilityはこれらを取り込まない（10.5節冒頭）。Automaticのジャンプリストは1ファイルに多数のエントリを格納する形式であるため、「LNKファイルが作成された時刻」という単位そのものが存在しない。

実測（Automatic 170エントリ、JSON）:

| 観測                                                                             | 件数 |
| -------------------------------------------------------------------------------- | ---- |
| `CreatedOn`が`1601-01-01`（FILETIMEのゼロ値。JLECmdはCSVで空セルとして出力する） | 27   |
| `CreatedOn <= LastModified`                                                      | 143  |
| `CreatedOn > LastModified`                                                       | 0    |

CSV 180件のうち152件が値を持ち、その全件が`TargetCreated`（ターゲットファイルの作成時刻）とは異なる値であった。両者は別物である。

`action`は`TrackerCreatedOn`と同じく`CREATE`とする。いずれも「その追跡レコードが生成された時刻」であり、`action`ではこれ以上区別せず、`time_kind`で区別する。

上表のとおり1エントリの複数フィールドが同一`action`へ写像される。`TargetAccessed`と`LastModified`、`TargetCreated`・`CreationTime`・`TrackerCreatedOn`のいずれかが同値でも、`time_kind`が異なるためそれぞれを子にし、集約しない（本章「パターンB」）。同じ`(親行, action, timestamp, time_kind)`が生じた場合だけを重複として計上する。

時刻を1つも持たないエントリも親として格納する（本章「パターンB」）。MCPは時刻がnullの1行として返す。

MCPクエリでパスを参照する場合は`target_id_path`を優先する（Unicode正確、SMBおよび日本語パスを含む全ケースに対応）。`destlist_path`はAutomatic限定の補助参照、`local_path`はツールが観測した生値として証拠保全目的で用いる。

---

### shellbag_access

ShellBagsは、エクスプローラー等がフォルダを表示したときに、そのフォルダを指すシェルアイテムをユーザーのハイブへ記録したものである。フォルダを開いた痕跡であり、フォルダが削除された後や、外部媒体・ネットワーク上のフォルダでも残る。`ShellBagRunner`がハイブを自前で読み、`BagMRU`の値1つを親`shellbag_items`の1行とし、その値の時刻を子`records`とする（パターンB、ADR-0082）。判断の経緯はADR-0067。

#### 読み取る範囲

入力は`registry_hive`・`registry_dir`である。ハイブはファイル名ではなくハイブ署名で見つけ（`registry_entries`と同じ。ADR-0015）、すべてのハイブで次の4つのキーを探す。無いキーは読まない。

| キー（ハイブ内のパス）                                            | 主なハイブ                     |
| ----------------------------------------------------------------- | ------------------------------ |
| `Local Settings\Software\Microsoft\Windows\Shell\BagMRU`          | UsrClass.dat（Windows 7以降）  |
| `Wow6432Node\Local Settings\Software\Microsoft\Windows\Shell\BagMRU` | UsrClass.dat（64ビット版）  |
| `Software\Microsoft\Windows\Shell\BagMRU`                         | NTUSER.DAT                     |
| `Software\Microsoft\Windows\ShellNoRoam\BagMRU`                   | NTUSER.DAT（Windows XP）       |

`BagMRU`は木であり、キーの名前が数字の値（`0`・`1`…）がそれぞれ1つのシェルアイテムを持つ。値`N`の項目の子は、同じキーの下のサブキー`N`にある。キーの`MRUListEx`は子の値の名前を新しい順に並べたもの（4バイト整数の並び、`0xFFFFFFFF`で終わる）、サブキーの`NodeSlot`は`Bags\<NodeSlot>`（フォルダの表示設定）の番号である。値の名前が数字でない値（`MRUListEx`・`NodeSlot`等）は行にしない。

ハイブの読み取りとトランザクションログの適用はyarp、シェルアイテムの解析はlibfwsi（`pyfwsi`）、プロパティストアの解析はlibfwps（`pyfwps`）で行う。

- **ログはメモリ上で適用し、証跡を書き換えない。** 入力がディレクトリなら、ハイブと同じディレクトリのログ（`<ハイブ名>.LOG`・`.LOG1`・`.LOG2`。大文字小文字を区別しない）を渡す。ログはyarpの`recover_auto`に`.LOG`・`.LOG1`・`.LOG2`を渡して適用する（dirtyかどうかもyarpが判定し、ヘッダのチェックサムが不正なハイブもdirtyとする。番号付きのログが読めなければ`.LOG`を試す）。`recover_auto`は、dirtyなハイブで`.LOG1`・`.LOG2`の片方だけがあると適用を拒否するため、その場合だけ、その1本を`recover_new`で（新しい形式でなければ`recover_old`で）適用し、それも失敗して`.LOG`があれば、ハイブを元のバイト列から開き直してから`.LOG`だけを`recover_auto`で適用する（途中で失敗した適用はyarpのハイブの状態を変えたまま残しうるため。ADR-0199）。yarpはログ自身のシーケンス番号で適用の順を決め、ハッシュやシーケンス番号が合わないエントリで適用を止める
- **入力がファイルなら、隣にログがあっても使わない**（8章「単一ファイル型と対のディレクトリ型を両方受理する場合」、ADR-0043）
- **dirtyでログが無いハイブも読む。** ハイブ本体をそのまま読み、`W_REGISTRY_DIRTY_HIVE_NO_LOGS`を記録する。RECmdと違い解析を中止しないため、`E_INPUT_DIRTY_HIVE_NO_LOGS`にはならない。ログにしか無い最新の変更は欠ける（実測: Windows 10のUsrClass.datで、ログなし294件、ログあり301件）
- ログの適用に失敗した場合（ログが壊れている等）は、ハイブ本体をそのまま読み、`W_SHELLBAG_LOG_RECOVERY_FAILED`を記録する
- ハイブとして開けないファイル（ハイブ署名はあるが壊れている）は読まず、`W_SHELLBAG_HIVE_UNREADABLE`を記録する。開けたが`BagMRU`の走査の途中で壊れた箇所に当たったハイブは、それまでの行を残して同じ警告を記録する。入力のハイブがすべて開けない場合は`E_PARSE_SHELLBAG_HIVE_INVALID`とする。ハイブが1つも無い入力は`E_INPUT_NOT_FOUND`とする。ハイブはあるが`BagMRU`が無い場合は0件で`completed`とする（SYSTEM等のハイブだけの`registry_dir`）

#### 項目の種類と名前

シェルアイテムの種類（`item_type`）は、libfwsiが判別する種類をそのまま次の語彙で表す。各項目の名前（`name`）は、種類ごとに次の値を使う。`name`のGUIDを既知のフォルダ名へ置き換えることはしない（`{20d04fe0-3aea-1069-a2d8-08002b30309d}`は`{20d04fe0-…}`のまま）。名前は別のカラムに置く（下記「GUIDの名前」）。

| `item_type`              | 内容                                   | `name`                                                                                  |
| ------------------------ | -------------------------------------- | --------------------------------------------------------------------------------------- |
| `root_folder`            | デスクトップ直下のシェルフォルダ       | シェルフォルダのGUIDを`{`・`}`で囲んだもの                                              |
| `volume`                 | ドライブ                               | ボリューム名（`C:\`）。無ければシェルフォルダのGUID、それも無ければ項目のGUID（`{…}`）    |
| `file_entry`             | ファイル・フォルダ                     | 長い名前（拡張ブロック`0xBEEF0004`）。無ければ主名（8.3形式等）                         |
| `network_location`       | ネットワーク上の場所                   | 場所（`\\server\share`等）                                                              |
| `compressed_folder`      | ZIP等の圧縮フォルダの中                | 名前                                                                                    |
| `users_property_view`    | ユーザーのフォルダ・検索結果等         | 既知フォルダのGUID、無ければデリゲートフォルダのGUID（`{…}`）。どちらも無ければプロパティストアの表示名（`System.ItemNameDisplay`、形式GUID`b725f130-47ef-101a-a5f1-02608c9eebac`の10）。それも無ければ`?`                           |
| `control_panel_category` | コントロールパネルのカテゴリ           | カテゴリの番号（10進）                                                                  |
| `control_panel_item`     | コントロールパネルの項目               | 項目のGUID（`{…}`）                                                                     |
| `unknown`                | libfwsiが種類を判別しない項目          | デリゲートフォルダのGUID（`{…}`）。無ければ`?`                                          |
| `unparsed`               | libfwsiが解析に失敗した項目            | `?`                                                                                     |

`path`は、`BagMRU`の根から当該項目までの各項目の`name`を`\`で連結したものとする。前の名前が`\`で終わる場合（`C:\`）は区切りを足さない（`{20d04fe0-…}\C:\Tools\die`）。`?`はWindowsのパスに使えない文字であり、名前を得られなかった項目であることを示す。

#### GUIDの名前

`guid_name`は、`name`がGUID（`{…}`）のときの、そのGUIDの名前である。次の順に引き、最初に得た名前とする。`guid_name_source`は、どこで得たかを示す。照合は大文字小文字を区別しない。判断の経緯はADR-0076。

| 順 | 引き先                                                                                                                                                                      | `guid_name_source` |
| -- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------ |
| 1  | 行のハイブの根の`CLSID\{GUID}`（`UsrClass.dat`）。本章「CLSIDの名前」の1・2を当て、`TargetKnownFolder`の名前はホスト共通の値の`known_folders`から引く                         | `user_classes`     |
| 2  | ホスト共通の値の`shell_folders`、次に`known_folders`（GUID自身が既知フォルダのとき）。本章「ホスト共通の値による名前」                                                        | `software`         |
| 3  | Runnerに同梱する参照表（下記）                                                                                                                                              | `reference`        |
| 4  | `dissect.target`の`helpers.shell_folder_ids.DESCRIPTIONS`（ADR-0069）                                                                                                       | `dissect`          |

- 1は、ユーザー単位で登録されたシェルフォルダ（OneDriveの`{04271989-c4d2-f06b-a5a5-996d313c0c98}`等）を名前にする。`ShellBagRunner`が読んでいるハイブそのものであり、同じアーティファクトの中で完結する。キーがあっても名前を得られなければ2へ進む。行が`NTUSER.DAT`のものなら、根に`CLSID`を持たないため2へ進む
- 行のハイブの`CLSID`やその下の値が壊れて読めないときは1を引き飛ばして2へ進み、ハイブごとに`W_SHELLBAG_CLSID_UNREADABLE`を1件記録する。名前付けは行の読み取りとは別の証拠であり、行の件数はその成否で変わらない
- 2で食い違いにより外れたGUIDは、無いものとして3へ進み、`W_HOST_VALUE_CONFLICT`を記録する
- `name`がGUIDでない場合と、どこにも名前が無いGUIDは、`guid_name`・`guid_name_source`ともnullとする

**参照表**は`atoami/runners/registry/shell_folder_names/names.json`に置く。Windows 11 25H2（ビルド26200.8875）のSOFTWAREハイブに本章「CLSIDの名前」を当てて作った、GUIDから名前への280項目であり、元にした製品とビルドを併せて持つ。作ったスクリプト（`generate.py`、保守用）を同じ場所に置く。対象は次の和集合のうち名前が得られたものである。元のハイブは利用者のPCのシャドウコピーから取ったもので、名前の対以外は残していない。

- `dissect.target`の表のGUID
- `Explorer\FolderDescriptions`のすべての既知フォルダ
- `Explorer\Desktop\NameSpace`・`Explorer\MyComputer\NameSpace`の項目のうち、`InprocServer32`が`%SystemRoot%`の下にあるもの（OSの部品。インストールしたアプリの拡張は除く）

名前はレジストリの文字列をそのまま使い、OSの表示言語の名前には読み替えない（`{20d04fe0-…}`は`This PC`）。コントロールパネルのカテゴリ番号は名前にしない（同じ番号の名前がXP・Vista・7で異なる。12章）。

**レジストリに名前が無いOSの部品は、手で書いた項目で補う**（ADR-0083）。同じ場所の`manual.json`に、GUID・名前・根拠を1項目ずつ書く。`generate.py`は`manual.json`を読まず書かず、作り直しても項目は残る。参照表を引くときは`names.json`と`manual.json`を1つの表として引き、`guid_name_source`は`reference`とする。同じGUIDを両方に置かない（`names.json`に名前が現れたら`manual.json`から外す）。項目にするのは、GUIDのキーそのものと、OSが返す表示名の両方で確かめられたものに限る。

| GUID                                     | 名前   | 根拠                                                                                                                                         |
| ---------------------------------------- | ------ | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `{f874310e-b6b7-47dc-bc84-b9e6b38f5903}` | `Home` | Windows 11のナビゲーションペインの「ホーム」の根。`Desktop\NameSpace`の既定値は内部名`CLSID_MSGraphHomeFolder`で、`CLSID`のキーは名前を持たず`System.Home.PropList.Sort`・`System.IsPinnedToNameSpaceTree`を持つ。`Shell.Application`の表示名はja-JPで「ホーム」。英語のUIでの名前は、MicrosoftのFile Explorerの説明（Quick accessを改めた「Home」）による |

`named_path`は、`path`の各項目のうち`guid_name`のあるものをその名前に置き換えて連結したものとする（`This PC\C:\Tools\die`）。連結の規則は`path`と同じである。

`unparsed`の項目も行にし、値のバイト列を`details.data`に残す。その件数をハイブごとに`W_SHELLBAG_ITEM_UNPARSED`として記録する。子の項目は通常どおり読む。

#### 時刻

| カラム              | 出所                                                                 | 意味                                                                 |
| ------------------- | -------------------------------------------------------------------- | -------------------------------------------------------------------- |
| `timestamp`         | 値を持つキー（`key_path`）の最終書き込み時刻                         | そのキーの値（子の項目・`MRUListEx`）のいずれかが最後に書かれた時刻   |
| `subkey_last_write` | サブキー（`key_path\value_name`）の最終書き込み時刻                  | 当該項目の子が最後に書かれた時刻                                     |
| `created`・`accessed` | 拡張ブロック`0xBEEF0004`の作成・アクセス時刻                       | 項目が記録されたときのフォルダ自身の時刻                             |
| `modified`          | ファイル項目の更新時刻                                               | 同上                                                                 |

`created`・`modified`・`accessed`はFAT形式（2秒単位）のUTCである（libfwsiの形式文書）。値が0の時刻はnullとする。行のイベントではなく記録時点のフォルダの属性であるため、`action`には写像しない。`action`は常にnullとする。

上表の空でない時刻を1つずつ子`records`の1行とし、`time_kind`に上表のカラム名（`timestamp`・`subkey_last_write`・`created`・`modified`・`accessed`）を入れる。子は`action`（null）・`timestamp`・`timestamp_unix_ms`・`time_kind`を持つ。LNKがターゲットの作成・更新・アクセスの時刻を子に持つのと同じく、記録時点のフォルダの時刻もタイムラインに並ぶ。

キーの最終書き込み時刻は、そのキーの子のうち**最も新しく書かれた1つ**の時刻である。`mru_position`が0の行では、その項目が最後に記録された時刻と読めるが、それ以外の行の`timestamp`は兄弟の項目が書かれた時刻である。SBECmdの`FirstInteracted`・`LastInteracted`のような、この読み替えを済ませた値はRunnerでは作らない（ADR-0067）。

#### カラム定義(shellbag_access)

親`shellbag_items`のカラムは次のとおりである。時刻（`timestamp`・`subkey_last_write`・`created`・`modified`・`accessed`とそれぞれの`*_unix_ms`）は親に持たず、子`records`の`timestamp`・`timestamp_unix_ms`と`time_kind`に入る（上記「時刻」）。

| カラム名                    | 型      | 備考                                                                                                   |
| --------------------------- | ------- | ------------------------------------------------------------------------------------------------------ |
| `source_file`               | TEXT    | ハイブのパス（アーティファクト内の相対パス。入力がファイルならそのファイル名）。ユーザーとの対応は`metadata.user_map`で解決する（8章「REGISTRY_DIR / LNK_DIRにおけるユーザー単位ディレクトリ構成」） |
| `key_path`                  | TEXT    | 値を持つキーのハイブ内のパス（`Local Settings\Software\Microsoft\Windows\Shell\BagMRU\1\0`）           |
| `value_name`                | TEXT    | 値の名前（`0`・`1`…）                                                                                  |
| `mru_position`              | INTEGER | null許容。`key_path`の`MRUListEx`での位置（0が最も新しい）。`MRUListEx`が無いか、この値を含まない場合はnull |
| `node_slot`                 | INTEGER | null許容。サブキーの`NodeSlot`                                                                         |
| `path`                      | TEXT    | 上記「項目の種類と名前」                                                                               |
| `name`                      | TEXT    | 同上                                                                                                   |
| `item_type`                 | TEXT    | 同上                                                                                                   |
| `guid_name`                 | TEXT    | null許容。上記「GUIDの名前」                                                                           |
| `guid_name_source`          | TEXT    | null許容。`guid_name`を得た引き先（`user_classes`・`software`・`reference`・`dissect`）。`guid_name`がnullならnull |
| `named_path`                | TEXT    | 同上                                                                                                   |
| `class_type`                | INTEGER | null許容。シェルアイテムのclass type（値のバイト列の3バイト目）。値が3バイトに満たなければnull          |
| `short_name`                | TEXT    | null許容。`file_entry`の主名                                                                           |
| `long_name`                 | TEXT    | null許容。`0xBEEF0004`の長い名前                                                                       |
| `file_size`                 | INTEGER | null許容。`file_entry`のサイズ（32ビット。フォルダは0）                                                |
| `file_attributes`           | TEXT    | null許容。`file_entry`の属性。`usn_journal.file_attributes`と同じ語彙（10.6節）。0はnull               |
| `mft_entry`                 | INTEGER | null許容。`0xBEEF0004`のファイル参照の下位48ビット。ファイル参照が0ならnull                           |
| `mft_sequence`              | INTEGER | null許容。同じく上位16ビット                                                                           |
| `details`                   | TEXT    | 共通仕様に従う。下表                                                                                   |

`mft_entries`との結合は`lnk_access`と同じく`(mft_entry, mft_sequence)`の両方で行う（10.5節「ターゲットのMFT参照」）。

`details`に格納する値（値があるものだけ）:

| キー                         | 内容                                                                                   |
| ---------------------------- | -------------------------------------------------------------------------------------- |
| `shell_folder_identifier`    | シェルフォルダのGUID                                                                   |
| `delegate_folder_identifier` | デリゲートフォルダのGUID                                                               |
| `known_folder_identifier`    | 既知フォルダのGUID                                                                     |
| `identifier`                 | コントロールパネルの項目・カテゴリ、ボリュームの識別子                                 |
| `network_description`・`network_comments` | `network_location`の説明・コメント                                         |
| `localized_name`             | `0xBEEF0004`のローカライズ名                                                           |
| `extension_blocks`           | 拡張ブロックの署名の配列（`0xbeef0004`の形の小文字16進）                               |
| `property_store`             | プロパティストアの値。`{"<形式GUID>/<名前または番号>": 値}`。文字列と整数はそのまま、それ以外はバイト列の16進。ストアを読めない場合は省く |
| `data`                       | `unknown`・`unparsed`の項目の値のバイト列（16進）                                      |

親`shellbag_items`は`UNIQUE(_host_id, _artifact_id, _source, source_file, key_path, value_name)`。

### recycle_bin_entries

ごみ箱の管理ファイル（3.1.6節）が記録する削除を、1件1行として格納する。パターンA。`RecycleBinRunner`がファイルを自前で読む（ADR-0068）。`action`は`DELETE`、`timestamp`はごみ箱へ移された時刻である。

#### `$I`ファイル

| 位置   | 長さ | 版1（Vista〜8.1）                    | 版2（Windows 10以降）                              |
| ------ | ---- | ------------------------------------ | -------------------------------------------------- |
| `0x00` | 8    | 版（1）                              | 版（2）                                            |
| `0x08` | 8    | 元のサイズ                           | 元のサイズ                                         |
| `0x10` | 8    | 削除時刻（FILETIME）                 | 削除時刻（FILETIME）                               |
| `0x18` | 520 / 4 | パス（UTF-16LE、0で終わる。520バイト固定） | パスの文字数（終端の0を含む）                |
| `0x1C` | 可変 | —                                    | パス（UTF-16LE、文字数×2バイト）                   |

- 版が1・2以外、または長さが足りないファイルは読まず、`W_RECYCLE_BIN_UNREADABLE`とする
- パスは最初の0の文字の前までとする

#### `INFO2`ファイル

ヘッダの`0x0C`にレコード長（4バイト）があり、`0x14`からレコードが並ぶ。レコードはファイルの終わりまで続く。レコード長800（Windows NT・2000・XP）のレコードを次のとおり読む。

| レコード内の位置 | 長さ | 内容                                                     |
| ---------------- | ---- | -------------------------------------------------------- |
| `0x000`          | 260  | パス（ANSI、0で終わる）                                  |
| `0x104`          | 4    | レコード番号（中身のファイル名の番号）                   |
| `0x108`          | 4    | ドライブ番号（0がA:、2がC:）                             |
| `0x10C`          | 8    | 削除時刻（FILETIME）                                     |
| `0x114`          | 4    | ディスク上の割当サイズ（クラスタ単位に切り上げたサイズ） |
| `0x118`          | 520  | パス（UTF-16LE、0で終わる）                              |

- レコード長が800以外のファイルは読まず、レコード長を添えて`W_RECYCLE_BIN_UNREADABLE`とする（ADR-0068 Revisit When）
- 最後のレコードが途中で終わる場合は、それより前のレコードを格納し、`W_RECYCLE_BIN_UNREADABLE`とする
- ANSIのパスは符号化が分からないため、バイト列のまま`details.ansi_path`に16進で残す。ANSIのパスの先頭バイトが0のレコードもそのまま行にし、`details.ansi_path_cleared`を`true`とする

`$I`・`INFO2`とも、管理ファイルがすべて読めず1行にもならない場合は`E_PARSE_RECYCLE_BIN_INVALID`とする（14章）。管理ファイルが無い入力は0件で`completed`とする（3.1.6節）。

#### カラム定義(recycle_bin_entries)

| カラム名            | 型      | 備考                                                                                                       |
| ------------------- | ------- | ---------------------------------------------------------------------------------------------------------- |
| `timestamp`         | TEXT    | null許容。削除時刻（UTC）。FILETIMEが0ならnull                                                             |
| `timestamp_unix_ms` | INTEGER | null許容                                                                                                   |
| `action`            | TEXT    | `DELETE`                                                                                                   |
| `original_path`     | TEXT    | 元のパス（UTF-16LEのパス）                                                                                 |
| `size`              | INTEGER | `$I`は元のサイズ、`INFO2`はディスク上の割当サイズ。意味が違うため`format`と併せて読む                       |
| `format`            | TEXT    | `$I v1` / `$I v2` / `INFO2`                                                                                |
| `sid`               | TEXT    | null許容。管理ファイルの親ディレクトリ名がSIDの形のときその名前（3.1.6節）                                 |
| `content_name`      | TEXT    | 中身のファイルの名前。`$I`は名前の先頭の`$I`を`$R`に置き換えたもの。`INFO2`は`D`＋ドライブ文字（大文字）＋レコード番号＋`original_path`の拡張子（`DC1.TXT`） |
| `record_index`      | INTEGER | null許容。`INFO2`のレコード番号。`$I`はnull                                                                |
| `drive_number`      | INTEGER | null許容。`INFO2`のドライブ番号。`$I`はnull                                                                |
| `record_offset`     | INTEGER | 管理ファイル内のレコードの位置。`$I`は0                                                                    |
| `source_file`       | TEXT    | 管理ファイルのパス（アーティファクト内の相対パス。入力がファイルならそのファイル名）                       |
| `details`           | TEXT    | 共通仕様に従う。`INFO2`の`ansi_path`・`ansi_path_cleared`                                                  |

`content_name`は、中身を取り出すときの名前である。ディスクイメージから取り出した場合、中身は同じボリュームの`/$Recycle.Bin/<sid>/<content_name>`（`INFO2`は`/Recycler/<sid>/`）にあり、`extract --path`（MCPでは`start_extraction`の`paths`。ボリュームは、行の`_artifact_id`の`derived_from`の`artifact_id`と`partition_key`で指す）でアドホックに取り出せる（15.4節）。中身はファイルのこともディレクトリのこともある（フォルダを削除した場合）。ディレクトリの場合は、パスだけでは何も取り出さないため、`<content_name>/**/*`のように配下を指定する。

`UNIQUE(_host_id, _artifact_id, _source, source_file, record_offset)`。

ごみ箱を空にした後は`$I`のファイルが無く、本Capabilityの行にならない。その`$I`が`$MFT`の空きレコードに常駐データとして残っていれば、`mft_entries`の`resident_data_decoded`が中身を持つ（10.6節「mft_entries」）。

---

## 10.6 Disk / Filesystem系

Disk / Filesystem系Capabilityは`disk_image`を直接入力としない。`disk_image`はextractステージが派生アーティファクトへ展開し、Runnerはその派生アーティファクトを処理する（15章）。

| Capability             | ホストOS | 入力ArtifactType    | 入力ファイル        | Runner                   |
| ---------------------- | -------- | ------------------- | ------------------- | ------------------------ |
| `mft_entries`          | windows  | `ntfs_metadata_dir` | `$MFT`              | `MFTECmdRunner`          |
| `file_timeline`        | windows  | `ntfs_metadata_dir` | `$MFT`              | `MFTECmdRunner`          |
| `file_timeline`        | linux    | `bodyfile`          | —                   | `BodyfileTimelineRunner` |
| `usn_journal`          | windows  | `ntfs_metadata_dir` | `$J` + `$MFT`       | `UsnJournalRunner`       |
| `usn_journal`          | windows  | `ntfs_metadata_dir` | `$LogFile` + `$J` + `$MFT` | `LogFileUsnRunner` |
| `logfile_records`      | windows  | `ntfs_metadata_dir` | `$LogFile` + `$MFT` + `$Boot` | `LogFileRecordsRunner` |
| `logfile_transactions` | windows  | `ntfs_metadata_dir` | `$LogFile` + `$MFT` + `$J` + `$Boot` | `LogFileEventsRunner` |
| `ntfs_security_descriptors`        | windows  | `ntfs_metadata_dir` | `$SDS`              | `SdsDescriptorRunner`      |
| `ntfs_security_aces`   | windows  | `ntfs_metadata_dir` | `$SDS`              | `SdsAceRunner`           |

`$MFT`はMFTECmd、`$J`・`$LogFile`・`$SDS`は本プロジェクトのRunner（10.6節「$Jの読み取り」「$LogFileの読み取り」「$SDSの読み取り」）という担当分けとする（ADR-0052、ADR-0061、ADR-0064）。`usn_journal`の`LogFileUsnRunner`は`$J`を解析せず、`$LogFile`にだけ残るUSNレコードを補う（本節「$LogFileに残るUSNレコード」）。

`ntfs_metadata_dir`はディスクイメージからの抽出物に限らず、Windowsファストフォレンジックで収集した場合も同じ入力として扱う（この場合`_partition`は付与されない）。構成ファイルと別名解決は3.1.1節を正本とする。

`$J`と`$LogFile`を`$MFT`と同一アーティファクトに置くのは、両者が親ディレクトリを`(MFTエントリ番号, シーケンス番号)`でしか記録せず、パス文字列への解決に同一ボリュームの`$MFT`を要するためである。Runnerタスクが受け取る`artifact_path`は1つに限られるため（8章）、別アーティファクトにするとRunnerから`$MFT`へ到達できない。

ext4/XFSはNTFSと異なりファイルシステムのメタデータが単一ファイルとして実在しない（inodeがブロックグループ／アロケーショングループへ分散する）ため、Linuxでは`$MFT`相当をコピー抽出できない。extractステージがボリュームを走査してTSK bodyfile形式の中間ファイルを生成し、Runnerはそれをパースする。

`mft_entries`はWindows専用であり`file_timeline`とは統合しない。両者は同じ`$MFT`から生成されるが、`mft_entries`はエンティティ指向（1行 = 1 MFTエントリ、タイムスタンプ4カラム並列）、`file_timeline`はイベント指向（1行 = 1タイムスタンプ、`time_kind`で展開）であり、`is_deleted`・`mft_entry`・`sequence`はエンティティ属性（`usn_journal`・`logfile_transactions`・INDXとの相関キー）のためイベント指向スキーマへ移すと1エントリあたり最大4行へ重複する。

### 相関キー

NTFSメタデータ系Capabilityは、`mft_entries`を中心として次のキーで相互に結合できる。相関はMCPクエリ時に行い、書き込み時にJOIN済みの派生カラムを作らない。この規則の例外は、同じホストのSOFTWAREハイブから引く名前である（本章「ホスト共通の値による名前」）。

| 結合                                   | キー                                                                                             |
| -------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `mft_entries` ↔ `usn_journal`          | `(mft_entry, sequence)` および `mft_entries.usn` ↔ `usn_journal.usn`                             |
| `mft_entries` ↔ `logfile_transactions` | `(mft_entry, sequence)`、`mft_entries.logfile_sequence_number` ↔ `lsn`、および`path`             |
| `usn_journal` ↔ `logfile_transactions` | `(mft_entry, sequence)`、無い場合は`path`                                                        |
| `logfile_transactions` ↔ `logfile_records` | `transaction_id`かつ`lsn_first`〜`lsn_last`の範囲                                            |
| `mft_entries` ↔ `logfile_records`      | `(mft_entry, sequence)`、`mft_entries.logfile_sequence_number` ↔ `lsn`                           |
| `mft_entries` ↔ `ntfs_security_descriptors`        | `security_id`                                                                                    |
| `ntfs_security_descriptors` ↔ `ntfs_security_aces` | `security_id`                                                                                    |
| `usn_journal` ↔ `ntfs_security_descriptors`        | `security_id`（USNレコードを書いた時点の記述子）                                                 |
| `logfile_transactions` ↔ `ntfs_security_descriptors` | `security_id`・`old_security_id`（`SECURITY_CHANGE`の変更後・変更前の記述子）                  |
| `mft_entries` ↔ `volume_info`          | `_artifact_id`（同一アーティファクト内で1対多）                                                  |
| `volume_info` ↔ `lnk_access`           | `volume_serial_32` ↔ `lnk_access.volume_serial`（`prefetch_execution`・`jumplist_access`も同様） |
| `mft_entries` ↔ `lnk_access`           | `(mft_entry, sequence)` ↔ `(target_mft_entry, target_mft_sequence)`（`jumplist_access`も同様）   |
| `mft_entries` ↔ `jumplist_access`      | `mft_entries.object_id` ↔ `jumplist_access.details.FileDroid`                                    |

`logfile_records`・`logfile_transactions`の`mft_entry`・`sequence`はログ自体と収集した`$MFT`から求める（本節「このレコードが関わるファイル」「シーケンス番号の復元」）。FILEレコードを対象とするログレコードのエントリ番号は`$Boot`のクラスタジオメトリから換算するため、`$Boot`が収集されていない場合はnullとなりうる。

Droid GUID（分散リンク追跡のオブジェクトID）による結合はジャンプリストのみで成立する。**LECmdは`FileDroid`等のDroidフィールドを一切出力しない**（LECmd 2026.5.0の全出力キーで確認）。JLECmdは`DestListEntries[]`に出力するが、分散リンク追跡が有効でない環境では全ゼロとなるため、結合できるとは限らない。

### 大規模Capabilityの扱い

`mft_entries`・`file_timeline`・`usn_journal`は他Capabilityと桁が異なる。実測値（`$MFT` 754 MB・`$J` 41 MBのボリューム1本、MFTECmd 2026.5.0）を次に示す。

| Capability      | レコード数 | 備考                                       |
| --------------- | ---------- | ------------------------------------------ |
| `mft_entries`   | 788,693    | MFTECmdのraw JSONは815 MB                  |
| `file_timeline` | 5,006,541  | 1エントリ×$SI 4値 + 差分のある$FN 値を展開 |
| `usn_journal`   | 371,277    | MFTECmdのraw JSONは203 MB                  |
| `logfile_records` | 406,049  | `$LogFile` 67 MB（LFS 2.0）                |

このため次を規約とする。

- Runnerはツール出力をイテレータとして逐次変換し、全レコードをメモリ上のリストへ展開しない（8章「ツール出力の逐次処理とメモリ（全Runner）」。これらのCapabilityに限らず全Runnerの規約である）
- `outputs.export_normalized_json`をこれらのCapabilityで有効化することは実用外とする。互換JSONは逐次に書くためメモリは一定だが、`file_timeline`では数GBのJSONが生成される

ディスク消費は上記サンプル（`$MFT` 754 MB / `$J` 41 MB / `$LogFile` 67 MB / `$SDS` 4.4 MB のボリューム1本）に対する実測で次のとおり。`ntfs_metadata_dir` 1件あたり合計約5.5 GBを見込む（9章）。

| Capability             | `raw/` | `normalized.sqlite` |
| ---------------------- | ------ | ------------------- |
| `mft_entries`          | 815 MB | 632 MB              |
| `file_timeline`        | 815 MB | 2.7 GB              |
| `usn_journal`          | 203 MB | 228 MB              |
| `logfile_transactions` | 22 MB  | 13 MB               |
| `ntfs_security_descriptors`        | —      | 2 MB                |
| `ntfs_security_aces`   | —      | 19 MB               |

`raw/`が`$MFT`サイズの約2倍になるのは、`mft_entries`と`file_timeline`が別タスクとして同一の`$MFT`をそれぞれ解析し、各Capability配下に同じJSONを保存するためである（12章「MFTECmdの二重実行」）。

### パスの復元と由来（path_source / unresolved_path）

`mft_entries`・`file_timeline`・`usn_journal`・`logfile_transactions`はいずれも`path`を持ち、その値が**観測されたものか導出されたものか**で証拠としての強さが異なる。これらのCapabilityは共通して`path_source`を持ち、行ごとに由来を明示する。`unresolved_path`は`logfile_transactions`以外の3つが持つ。

| カラム名          | 型   | 備考                                                                 |
| ----------------- | ---- | -------------------------------------------------------------------- |
| `path_source`     | TEXT | `path`の由来。下表の4値のいずれか。NULLにならない                    |
| `unresolved_path` | TEXT | 解析ツールが親を解決できなかった場合のプレースホルダ文字列。null許容 |

| `path_source` | `path`   | 意味                                                                  |
| ------------- | -------- | --------------------------------------------------------------------- |
| `mft`         | 完全パス | 取得時点の`$MFT`に親ディレクトリが生存しており、MFTECmdまたはRunner自身が解決した |
| `usn_rewind`  | 完全パス | 親ディレクトリが削除済みで、`$UsnJrnl:$J`の逆走により復元した（下記） |
| `unresolved`  | **null** | 親を解決できない。`parent_mft_entry`・`parent_sequence`のみが手がかり |
| `bodyfile`    | 完全パス | Linux。bodyfileの`name`列をそのまま用いた（`BodyfileTimelineRunner`） |

`unresolved_path`にはMFTECmdの出力（`.\PathUnknown\Directory with ID 0x0002A89C-00000031\9e1b….tmp`）を原文のまま格納する。`path_source`が`usn_rewind`の行にも残すため、**ツールが観測した値と本プロジェクトが導出した値を常に対比できる**。プレースホルダ内の16進IDは`parent_mft_entry`・`parent_sequence`と同一の情報だが、正規化後のDBだけで生の観測値まで遡れる状態を保つために保持する。

`path_source`が`unresolved`の行では`path`をnullとし、プレースホルダ文字列を`path`へ入れない。`\PathUnknown\…`は実在しないパスであり、`path`へ格納すると`WHERE path LIKE '\Users\%'`のような絞り込みから静かに漏れるうえ、`path`列が確定値であるかのように見えるためである。この結果`file_timeline`のUNIQUEキーに含まれる`path`がnullを取り得るが、8章「UNIQUEキーにNULLを含む行は重複として計上しない」規約の範囲であり、同キー内の`inode`が識別子として機能するため行は失われない。

#### UsnJrnl Rewindによるパス復元

親ディレクトリが削除されMFTエントリが再利用されると、`$MFT`だけではパスを再構築できない。`$UsnJrnl:$J`を**新しい順に逆走**すると、削除されたディレクトリ自身のレコード（自分の名前と親参照を持つ）が、そのディレクトリ配下のファイルのレコードより先に現れる。これを利用してディレクトリの`(エントリ番号, シーケンス番号)`→フルパスの対応表を育て、`$MFT`だけでは解決できなかった親を解決する。CyberCXが[NTFS UsnJrnl Rewind](https://cybercx.com.au/blog/ntfs-usnjrnl-rewind/)として公表した技法（実装: [usnjrnl_rewind](https://github.com/CyberCX-DFIR/usnjrnl_rewind)、MIT）に基づく。

本プロジェクトは同ツールを起動せず、アルゴリズムをRunner内に実装する。同ツールの入力がMFTECmdの**CSV**であるのに対し本プロジェクトはJSONを用いており、採用するとCSVの再生成（`$MFT`分だけで800 MB超）と出力CSVの再パースが加わるためである。

手順を次に示す。

1. `$MFT`の全行から、`IsDirectory`かつ`IsAds`でない行のうち`ParentPath`にプレースホルダを含まないものを`(エントリ番号, シーケンス番号)`→フルパスの対応表へ登録する（生存ツリー）。ルート`(5, 5)`は`\`とする
2. `$J`の`Directory`属性を持つレコードのみを保持し、USN降順で走査して、親が対応表にあるものを対応表へ追加する
3. 対応表が完成してから、`$MFT`および`$J`の各行の`(parent_mft_entry, parent_sequence)`を引いて`path`を確定する

手順2の`$J`は、どのRunnerも収集した`$J`を自分で読む（本節「$Jの読み取り」）。

`UsnJournalRunner`・`LogFileEventsRunner`・`LogFileUsnRunner`はMFTECmdを使わず、`$MFT`も自分で読んで同じ対応表を作る（本節「パスの復元」）。その場合は手順1・3を次のように行う。

- 手順1: `$MFT`のディレクトリのFILEレコードから、親参照のseqが親のレコードと一致するときだけ親をたどって生存ツリーを組み立てる。ルート`(5, 5)`は`\`とする。**解放済みのディレクトリは`(エントリ番号, seq − 1)`で登録する。** 解放（`0x03`）でseqが1増えるため、解放済みのレコードのseqは子が記録した親のseqより1大きい（実測: 解放済みの親を持つため照合に漏れた238件が、すべてこの差であった）
- 手順2の後: 親が`$J`からしか分からなかった`$MFT`側のディレクトリを、手順2で学習した親につなぐ。何も増えなくなるまで繰り返す

サンプルでは、この対応表とMFTECmdのJSONから作る対応表は、パスが一致しないキーを持たない（`$MFT` 754 MB・`$J` 41 MBで5.1秒、最大RSS 127 MB）。キーの数が8件少ないのは、MFTECmd由来の表が同じ解放済みディレクトリを`$MFT`由来（解放後のseq）と`$J`由来（解放前のseq）の2つのキーで持つためである。

**`IsAds`の除外は必須である。** ディレクトリのADS（`Windows:CM_be7995…`）は基底レコードと同じ`(エントリ番号, シーケンス番号)`を持つため、除外しないと対応表が上書きされ`\Windows`配下が`\Windows:CM_…`配下として復元される（実測で13行が誤る）。

**対応表を完成させてから解決する2パス構成とする。** 逆走しながら同時に解決すると、親ディレクトリを学習する前に通過したレコードが取り残される（実測で8行）。

実測値（`$MFT` 754 MB・`$J` 41 MB）を次に示す。

| 指標                              | 値                      |
| --------------------------------- | ----------------------- |
| 生存ディレクトリ（`$MFT`由来）    | 139,544                 |
| `$J`から学習したディレクトリ      | 2,064（→ 141,608）      |
| 逆走のために保持する`$J`レコード  | 7,431（全体の2.0%）     |
| `usn_journal`のプレースホルダ解消 | 39,628 / 39,628（100%） |
| `mft_entries`のプレースホルダ解消 | 2,384 / 13,816（17.3%） |
| MFTECmdが解決済みの行との一致     | 331,649一致 / 0不一致   |
| 追加所要時間                      | 5.3秒                   |

`mft_entries`側の解消率が低いのは、削除済みエントリの親がジャーナルの保持期間より前に削除されている場合が多いためである。`$J`が大きいボリュームほど解消率は上がる。

MFTECmdが解決済みの行に対しては復元結果が完全に一致するため、`mft_entries`・`file_timeline`ではこの対応表を「MFTECmdの解決を置き換えるもの」ではなく「解決できなかった行を埋めるもの」として扱い、`path_source`で区別する。`usn_journal`は対応表だけで解決する（本節「usn_journal」）。両サンプルの`$J`では全行の親が解決し、Windows 10の内訳（`mft` 331,649・`usn_rewind` 39,628）は上表と一致した。

### file_timeline

| カラム名            | 型      | 備考                                                        |
| ------------------- | ------- | ----------------------------------------------------------- |
| `timestamp`         | TEXT    | ISO 8601 datetime                                           |
| `timestamp_unix_ms` | INTEGER | `timestamp`から導出したepoch milliseconds                   |
| `time_kind`         | TEXT    | 下表の8値                                                   |
| `path`              | TEXT    | null許容。本節「パスの復元と由来」を参照                    |
| `path_source`       | TEXT    | 同上                                                        |
| `unresolved_path`   | TEXT    | 同上。null許容                                              |
| `size`              | INTEGER |                                                             |
| `is_dir`            | INTEGER | bool（0/1）                                                 |
| `inode`             | TEXT    | Windowsは`<mft_entry>-<sequence>`、Linuxはbodyfileのinode列 |
| `source_file`       | TEXT    | 読んだ`$MFT`またはbodyfileのパス（アーティファクト内の相対パス。本章「共通規約」） |
| `row_index`         | INTEGER | 時刻を取り出した元の行の、0始まりの位置。`MFTECmdRunner`はMFTECmdの出力の行、`BodyfileTimelineRunner`はbodyfileの行（読めずに捨てた行も1つ数える） |

`UNIQUE(_host_id, _artifact_id, _source, source_file, row_index, time_kind)`。

1行の同一性は「どの元の行の、どの時刻か」で決まる。MFTECmdの出力は`$MFT`のエントリの順に、bodyfileは行の順に並び、同じ入力からは同じ順になる。Runnerは実行のたびに自身の行をすべて入れ替える（8章「normalized.sqliteマージ規約」）ため、位置をキーにしても行は失われない。`timestamp`・`path`（null許容）・`inode`は行の属性であり、キーに含めない。削除済みのエントリと生存しているエントリが同じパスと時刻を持っても、元の行が違うため潰れない（判断の経緯はADR-0139）。`row_index`はそのRunnerが読んだ出力の中の位置であり、`mft_entries`の行とは`inode`（`<mft_entry>-<sequence>`）で結ぶ

`time_kind`は`records`の`action`と役割が異なる。`action`はMACBの4値へ対応付けられないため（CREATE以外はMODIFY/ACCESS/CHANGEへ縮退する）、正本は`time_kind`とし`action`は次のとおり対応付ける。

| `time_kind`      | 属性                  | `action` | 対応JSONフィールド     |
| ---------------- | --------------------- | -------- | ---------------------- |
| `crtime`         | $STANDARD_INFORMATION | `CREATE` | `Created0x10`          |
| `mtime`          | 同上                  | `MODIFY` | `LastModified0x10`     |
| `ctime`          | 同上                  | `CHANGE` | `LastRecordChange0x10` |
| `atime`          | 同上                  | `ACCESS` | `LastAccess0x10`       |
| `fn_crtime`      | $FILE_NAME            | `CREATE` | `Created0x30`          |
| `fn_mtime`       | 同上                  | `MODIFY` | `LastModified0x30`     |
| `fn_ctime`       | 同上                  | `CHANGE` | `LastRecordChange0x30` |
| `fn_atime`       | 同上                  | `ACCESS` | `LastAccess0x30`       |

`fn_*`はWindows（`MFTECmdRunner`）のみが生成する。ext4/XFSに$FILE_NAME相当の第二のタイムスタンプ組は存在せず、`BodyfileTimelineRunner`は4値のみを出力する。

#### $FILE_NAMEタイムスタンプの記録規約

$SIはWin32 API（`SetFileTime`）で書き換えられるが$FNは書き換えられないため、両者の差分がタイムスタンプ改竄の主要な検知手段となる。`mft_entries`は両方を1行の別カラムとして保持するが、時系列走査で改竄痕跡を発見するにはイベント側にも$FNが必要であり、`file_timeline`は両方を展開する。

**$FNイベントは、対応する$SIと値が異なる場合にのみ記録する。** 一致する$FNは「同一イベントを2つの属性から観測した」だけであり、独立したイベントではない。`MFTECmdRunner`はMFTECmdを常に`--at`付きで実行し、全ての0x30を受け取るため、Runner側で値を比較して同値を捨てる。

実測（`$MFT` 754 MB・788,693エントリ）での内訳を次に示す。

| `time_kind`      | レコード数 |
| ---------------- | ---------- |
| `crtime`         | 788,693    |
| `mtime`          | 788,693    |
| `ctime`          | 788,693    |
| `atime`          | 788,693    |
| `fn_crtime`      | 168,546    |
| `fn_mtime`       | 500,582    |
| `fn_ctime`       | 603,212    |
| `fn_atime`       | 579,429    |
| 合計             | 5,006,541  |

### mft_entries

Windows専用。MFTECmdの`$MFT` JSON出力を基準に定義する。`action`は常にnull（エンティティ指向でありイベントではない）。

| カラム名                  | 型      | 対応JSONフィールド        | 備考                                                   |
| ------------------------- | ------- | ------------------------- | ------------------------------------------------------ |
| `mft_entry`               | INTEGER | `EntryNumber`             |                                                        |
| `sequence`                | INTEGER | `SequenceNumber`          |                                                        |
| `parent_mft_entry`        | INTEGER | `ParentEntryNumber`       | `usn_journal`との相関キー                              |
| `parent_sequence`         | INTEGER | `ParentSequenceNumber`    |                                                        |
| `file_name`               | TEXT    | `FileName`                | ADSは`name:stream`形式                                 |
| `path`                    | TEXT    | `ParentPath` + `FileName` | `ParentPath`先頭の`.`を除去して連結。null許容（下記）  |
| `path_source`             | TEXT    | —                         | 本節「パスの復元と由来」を参照                         |
| `unresolved_path`         | TEXT    | `ParentPath` + `FileName` | 同上。null許容                                         |
| `extension`               | TEXT    | `Extension`               | null許容。点なし（`txt`）。書かれたままにしない例外で、先頭の`.`を1つ外し、空になればnull（ADR-0239） |
| `size`                    | INTEGER | `FileSize`                |                                                        |
| `is_dir`                  | INTEGER | `IsDirectory`             | bool（0/1）                                            |
| `is_deleted`              | INTEGER | `InUse`の否定             | bool（0/1）                                            |
| `is_ads`                  | INTEGER | `IsAds`                   | bool（0/1）                                            |
| `has_ads`                 | INTEGER | `HasAds`                  | bool（0/1）                                            |
| `created`                 | TEXT    | `Created0x10`             | $STANDARD_INFORMATION                                  |
| `modified`                | TEXT    | `LastModified0x10`        | 同上                                                   |
| `accessed`                | TEXT    | `LastAccess0x10`          | 同上                                                   |
| `mft_modified`            | TEXT    | `LastRecordChange0x10`    | 同上                                                   |
| `fn_created`              | TEXT    | `Created0x30`             | $FILE_NAME。null許容（下記）     |
| `fn_modified`             | TEXT    | `LastModified0x30`        | 同上                                                   |
| `fn_accessed`             | TEXT    | `LastAccess0x30`          | 同上                                                   |
| `fn_mft_modified`         | TEXT    | `LastRecordChange0x30`    | 同上                                                   |
| `timestomped`             | INTEGER | `Timestomped`             | bool（0/1）。0x10が0x30より古い                        |
| `usec_zeros`              | INTEGER | `uSecZeros`               | bool（0/1）。秒未満がゼロ                              |
| `copied`                  | INTEGER | `Copied`                  | bool（0/1）                                            |
| `security_id`             | INTEGER | `SecurityId`              | `ntfs_security_descriptors`・`ntfs_security_aces`との相関キー      |
| `usn`                     | INTEGER | `UpdateSequenceNumber`    | `usn_journal`との相関キー                              |
| `logfile_sequence_number` | INTEGER | `LogfileSequenceNumber`   | `logfile_transactions`との相関キー                     |
| `reference_count`         | INTEGER | `ReferenceCount`          | ハードリンク数                                         |
| `name_type`               | INTEGER | `NameType`                | 0=POSIX / 1=Win32 / 2=DOS / 3=Win32&DOS                |
| `fn_attribute_id`         | INTEGER | `FnAttributeId`           | UNIQUEキーの構成要素                                   |
| `other_attribute_id`      | INTEGER | `OtherAttributeId`        | 同上                                                   |
| `si_flags`                | INTEGER | `SiFlags`                 |                                                        |
| `reparse_target`          | TEXT    | `ReparseTarget`           | null許容。シンボリックリンク／ジャンクションの参照先   |
| `object_id`               | TEXT    | `ObjectIdFileDroid`       | null許容。`lnk_access`のDroid GUIDと突合できる         |
| `zone_id_contents`        | TEXT    | `ZoneIdContents`          | null許容。Mark-of-the-Web（ダウンロード元URL等）       |
| `resident_data_decoded`   | TEXT    | `ResidentDataDecoded`     | null許容。ごみ箱の`$I`の中身（下記）                   |
| `source_file`             | TEXT    | `SourceFile`              | 読んだ`$MFT`のパス（アーティファクト内の相対パス。本章「共通規約」） |
| `details`                 | TEXT    | 共通仕様に従う            | 格納する元フィールド: `LoggedUtilStream`・`ParseErrors`（MFTECmdがそのレコードで解析できなかった内容。行はある） |

`UNIQUE(_host_id, _artifact_id, _source, mft_entry, sequence, parent_mft_entry, file_name, other_attribute_id)`。

1行の同一性は「どのMFTエントリを、どのディレクトリからのどの名前で、どのデータストリームとして観測したか」で決まる。MFTECmdは「MFTエントリ × $FILE_NAME属性 × データストリーム」ごとに1行を出力するため、`(mft_entry, sequence)`のみをキーとすると次の2つが1行へ潰れる。

- **ハードリンク**: 1エントリが複数の$FILE_NAME属性を持ち、それぞれ異なる親ディレクトリと名前を指す（`ReferenceCount` > 1）
- **ADS**: `$Secure`と`$Secure:$SDS`のように、同一エントリの別データストリームが別行として出力される

`file_name`はここでは属性値ではなくハードリンクの識別子そのものであり、「一意キーは識別子のみで構成する」規約（8章）に反しない。実測では、`(mft_entry, sequence)`のみでは788,693行中69,525行が失われ、`file_name`を外すと同一ディレクトリ内の同一`fn_attribute_id`を持つハードリンク114行が失われる。上記キーでの衝突は0件である。

`timestomped`（MFTECmdの`SI<FN`）・`usec_zeros`・`fn_*`の各カラムはタイムスタンプ改竄の検知を目的とする。Runnerはこれらから改竄の有無を判定せず、観測値をそのまま格納する。判定は読み出し側の関心事であり、取り込み時点で凍結すると方針変更のたびに再解析が必要になる（`prefetch_execution`の`files_loaded`と同じ考え方）。

**`fn_*`は$FILE_NAMEの時刻の実際の値である。** `MFTECmdRunner`はMFTECmdを常に`--at`（0x30の時刻を、0x10と同値でも出力する）付きで実行する。`--at`を付けないMFTECmdは0x10と異なる0x30だけを出力し、nullが「値が無い」と「0x10と同値」の両方を意味してしまうためである（実測: 788,693エントリ中、`--at`なしで`Created0x30`が出力されたのは168,546件）。nullは、MFTECmdがその行に0x30の時刻を出力しない場合（$FILE_NAME属性を持たない行）だけを表す。$SIと$FNを比べるときに`COALESCE`は要らない（判断の経緯はADR-0139）

**`resident_data_decoded`は、MFTECmdがFILEレコードの常駐の`$DATA`から読んだごみ箱の`$I`ファイル（`recycle_bin_entries`「`$I`ファイル」）である。** 値はMFTECmdが書いたまま格納し、分解しない（形: `Version: 2 | Path: C:\Users\alice\Downloads\setup.exe | Size: 1048576 | Deleted: 2026-07-10 02:46:30.9960000+00:00`。`Deleted`は`--dt`の書式）。使用中のレコードに加え、ごみ箱を空にした後に残った空きレコード（`is_deleted`が1）も値を持つ。後者は`$I`のファイルとしてはもう無く、`recycle_bin_entries`には現れない。`MFTECmdRunner`は`--ir`を付けないため、`$I`以外の常駐データ（`--ir`で加わるUTF-16の文字列）は入らない。値の無い行はnullである（ADR-0194）

### usn_journal

Windows専用。収集した`$J`のUSNレコード（本節「$Jの読み取り」）を基準に定義する。1レコード = 1 USNレコード = 1イベントである。`UsnJournalRunner`が`$J`の全レコードを、`LogFileUsnRunner`が`$LogFile`にだけ残るレコードを出す（本節「$LogFileに残るUSNレコード」）。両者は同じ規則で行を作る。範囲追跡のレコード（V4）も1行とし、V4に無いフィールドのカラムはnullとする（本節「V4のレコード」）。

| カラム名            | 型      | USNレコードのフィールド | 備考                                                   |
| ------------------- | ------- | ----------------------- | ------------------------------------------------------ |
| `timestamp`         | TEXT    | `TimeStamp`             | ISO 8601 datetime（UTC）。FILETIMEが0ならnull          |
| `timestamp_unix_ms` | INTEGER | —                       | `timestamp`から導出したepoch milliseconds              |
| `usn`               | INTEGER | `Usn`                   | ジャーナル内オフセット。レコードの一意識別子           |
| `name`              | TEXT    | `FileName`              |                                                        |
| `extension`         | TEXT    | `FileName`              | null許容。点なし（ADR-0239）。.NETの`Path.GetExtension`の値から点を外したもの（`a.txt`は`txt`、`.bashrc`は`bashrc`、`a.`と点の無い名前はnull） |
| `path`              | TEXT    | `ParentFileReferenceNumber` + `FileName` | null許容。本節「パスの復元と由来」を参照 |
| `path_source`       | TEXT    | —                       | 同上                                                   |
| `unresolved_path`   | TEXT    | —                       | 常にnull（プレースホルダを書くツールが無い）           |
| `mft_entry`         | INTEGER | `FileReferenceNumber`   | `mft_entries`との相関キー                              |
| `sequence`          | INTEGER | `FileReferenceNumber`   | 同上                                                   |
| `parent_mft_entry`  | INTEGER | `ParentFileReferenceNumber` | 同上                                               |
| `parent_sequence`   | INTEGER | `ParentFileReferenceNumber` | 同上                                               |
| `update_reasons`    | TEXT    | `Reason`                | null許容。名前の連結（本節「USNレコードのフラグの語彙」） |
| `file_attributes`   | TEXT    | `FileAttributes`        | null許容。同上                                         |
| `is_dir`            | INTEGER | `FileAttributes`        | bool（0/1）。`Directory`のビットを持つか               |
| `security_id`       | INTEGER | `SecurityId`            | null許容（本節「USNレコードのセキュリティID」）        |
| `details`           | TEXT    | 共通仕様に従う          | `UsnJournalRunner`は`offset`（収集した`$J`内のレコードの位置）、`LogFileUsnRunner`は`lsn`。両者とも`SourceInfo`が0でなければ`source_info`（名前の連結）。V4は`extents`・`remaining_extents`（本節「V4のレコード」） |

`UNIQUE(_host_id, _artifact_id, _source, usn)`。

USNはジャーナルファイル内のバイトオフセットであり、1つの`$J`内で厳密に一意である。異なるボリュームまたは異なるスナップショット由来のレコードは別の派生アーティファクトとなるため`_artifact_id`で分離される。収集した`$J`は先頭の疎な領域を含まないことがあるため、`details.offset`は`usn`と一致するとは限らない。

#### $Jの読み取り

`UsnJournalRunner`は外部ツールを使わず、収集した`$J`をプロセス内で読む（ADR-0064）。`MFTECmdRunner`の逆走（本節「UsnJrnl Rewindによるパス復元」）、`LogFileEventsRunner`・`LogFileUsnRunner`の対応表も同じ読み取りを使う。

- 読むのはUSN_RECORD_V2・V3・V4である。V2・V3とみなす条件（長さ・版・名前の位置）は本節「$LogFileに残るUSNレコード」と、V4とみなす条件は本節「V4のレコード」と同じとする
- 収集した`$J`は割り当て済みの部分であり、4 KiBごとの末尾のゼロ埋めと、先頭の疎な領域を含みうる。レコードとして読めない位置からは8バイト進めて読み直す。壊れたレコードの後のレコードも失わない
- `$MFT`が無い場合は失敗させず、`path`をnull・`path_source`を`unresolved`として`W_USN_PARENT_PATH_UNRESOLVED`を記録して続行する。`mft_entry`・`parent_mft_entry`は取得できるため、後から`$MFT`を追加登録すれば相関は回復する
- `path`は`LogFileEventsRunner`と同じ対応表（本節「パスの復元」）で、レコードの`(parent_mft_entry, parent_sequence)`を引いて解決する。親のエントリが再利用されていても、seqが一致しない別のディレクトリの名前は付かない

#### USNレコードのフラグの語彙

`update_reasons`・`file_attributes`・`details.source_info`は、Windowsの定数名から接頭辞（`USN_REASON_`・`FILE_ATTRIBUTE_`・`USN_SOURCE_`）を外したPascalCaseの名前を、ビットの小さい順に`|`で連結する。表に無いビットは、残りのビットをまとめて8桁の16進（`0x00000008`）にし、末尾に連結する（`ntfs_security_descriptors`の語彙と同じ規則）。値が0ならnullとする。

| フィールド       | ビット: 名前 |
| ---------------- | ------------ |
| `Reason`         | 0x1 `DataOverwrite`、0x2 `DataExtend`、0x4 `DataTruncation`、0x10 `NamedDataOverwrite`、0x20 `NamedDataExtend`、0x40 `NamedDataTruncation`、0x100 `FileCreate`、0x200 `FileDelete`、0x400 `EaChange`、0x800 `SecurityChange`、0x1000 `RenameOldName`、0x2000 `RenameNewName`、0x4000 `IndexableChange`、0x8000 `BasicInfoChange`、0x10000 `HardLinkChange`、0x20000 `CompressionChange`、0x40000 `EncryptionChange`、0x80000 `ObjectIdChange`、0x100000 `ReparsePointChange`、0x200000 `StreamChange`、0x400000 `TransactedChange`、0x800000 `IntegrityChange`、0x1000000 `DesiredStorageClassChange`、0x80000000 `Close` |
| `FileAttributes` | 0x1 `ReadOnly`、0x2 `Hidden`、0x4 `System`、0x10 `Directory`、0x20 `Archive`、0x40 `Device`、0x80 `Normal`、0x100 `Temporary`、0x200 `SparseFile`、0x400 `ReparsePoint`、0x800 `Compressed`、0x1000 `Offline`、0x2000 `NotContentIndexed`、0x4000 `Encrypted`、0x8000 `IntegrityStream`、0x10000 `Virtual`、0x20000 `NoScrubData`、0x40000 `RecallOnOpen`、0x80000 `Pinned`、0x100000 `Unpinned`、0x400000 `RecallOnDataAccess`、0x20000000 `StrictlySequential` |
| `SourceInfo`     | 0x1 `DataManagement`、0x2 `AuxiliaryData`、0x4 `ReplicationManagement`、0x8 `ClientReplicationManagement` |

`FILE_ATTRIBUTE_EA`と`FILE_ATTRIBUTE_RECALL_ON_OPEN`は同じ0x40000であり、ファイル属性の定数の一覧が載せる`RecallOnOpen`を用いる。

#### actionの導出

`update_reasons`はビットフラグの組み合わせであり、1レコードが複数の操作種別を同時に持つ。集計可能な単一値として`action`を別途導出する（`event_timeline`の`level`と`details.raw_event_level`と同じ構成）。

`action`は次の優先順で最初に一致したものを採用する。

| 優先 | `action` | `update_reasons`に含まれるフラグ                                                                                                                                                               |
| ---- | -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1    | `DELETE` | `FileDelete`                                                                                                                                                                                   |
| 2    | `RENAME` | `RenameOldName` / `RenameNewName`                                                                                                                                                              |
| 3    | `CREATE` | `FileCreate`                                                                                                                                                                                   |
| 4    | `MODIFY` | `DataOverwrite` / `DataExtend` / `DataTruncation` / `NamedDataOverwrite` / `NamedDataExtend` / `NamedDataTruncation`                                                                           |
| 5    | `CHANGE` | `BasicInfoChange` / `SecurityChange` / `EaChange` / `ReparsePointChange` / `StreamChange` / `ObjectIdChange` / `IndexableChange` / `CompressionChange` / `EncryptionChange` / `HardLinkChange` |
| —    | null     | 上記のいずれにも該当しない（`Close`のみ、`TransactedChange`等の表に無い理由のみ、または名前の無いビットのみ）                                                                                  |

`DELETE`を最上位に置くのは、`FileCreate|FileDelete|Close`のように生成と削除が1レコードへ畳まれる場合、調査上意味を持つ終端状態が「削除」であるためである。優先順で落ちた操作種別は`update_reasons`に残るため情報は失われない。`TransactedChange`は他の変更がトランザクションの中で行われたことを示す修飾であり、それ自体は操作ではないため表に置かない。

#### USNレコードのセキュリティID

USNレコード（V2・V3）は、書き込んだ時点のファイルの`SecurityId`を持つ。`update_reasons`に`SecurityChange`を含む行では変更後の記述子であり、`ntfs_security_descriptors`・`ntfs_security_aces`と結合すると変更後のACLが分かる（ADR-0061）。V4はセキュリティIDを持たないため、V4の行ではnullである。

#### V4のレコード

USN_RECORD_V4は、範囲追跡（`fsutil usn enablerangetracking`）が有効なボリュームで、大きさが閾値以上のファイルのデータが変わったときに書かれる。V4はファイル参照・親参照・USN・理由・`SourceInfo`と、書き換えられたファイル内の範囲（エクステント）を持ち、時刻・名前・ファイル属性・セキュリティIDを持たない。範囲追跡を有効にしたテストボリューム（`tests/fixtures/usn_v4/`）での実測は次のとおりである。

- ディスク上の`$J`では、1つ以上のV4の直後に、同じファイル参照・同じ理由（`Close`を含む）のV2が1件続く。APIの`FSCTL_READ_USN_JOURNAL`はこのV2をV3として返すが、ディスク上はV2である
- 範囲は書き込んだバイトそのものではなく、チャンク（`fsutil usn queryjournal`の「チャンク サイズ」）単位に広げたものであり、隣り合う範囲はつながる
- 範囲が多いとV4は複数に分かれ、`RemainingExtents`がその後のV4に残る範囲の数を示す（最後のV4は0）。1件のV4は4 KiBの境界をまたがない
- 作成・上書き・追記はV4を書き、切り詰めと閾値未満のファイルはV4を書かない
- V4も`$LogFile`の`0x08`のredoに残る

V4の行のカラムは次のとおりとする。

| カラム | 値 |
| ------ | -- |
| `usn`・`mft_entry`・`sequence`・`parent_mft_entry`・`parent_sequence`・`update_reasons` | V2・V3と同じ規則 |
| `timestamp`・`timestamp_unix_ms`・`name`・`extension`・`file_attributes`・`is_dir`・`security_id` | null（V4に無い） |
| `path`・`path_source` | null。名前を持たないためパスを作らない |
| `action` | null。直後のV2が同じ理由を持ち、そちらの行が`action`を持つため、同じ操作を2回数えない |
| `details` | `extents`（`[{"offset": …, "length": …}, …]`。ファイル内のバイト位置と長さをレコードの順に）、`remaining_extents`（`RemainingExtents`）。`offset`または`lsn`と、0でなければ`source_info`はV2・V3と同じ |

V4の行の時刻と名前は、直後のUSNの行（同じ`mft_entry`・`sequence`で`Close`を持つV2）で分かる。Runnerは両者を結び付けず、レコードのとおりに出す。

- V4とみなすのは、版が4.0、`ExtentSize`が16、`NumberOfExtents`が1以上で、レコード長が64＋`NumberOfExtents`×16に等しく4 KiB以下のものに限る。V2・V3の長さの上限はV4に適用しない
- V4は`(エントリ番号, シーケンス番号)`→パスの対応表（本節「パスの復元」）の構築に用いない

#### $LogFileに残るUSNレコード

USNレコードは`$J`へ書かれる際に`$LogFile`の`0x08`（`UpdateNonresidentValue`）のredoとしても記録される。収集した`$J`がその後の書き込みを含まない場合（`$J`を先に複製した、ディスクへの反映前に複製した等）や、`$J`の古いレコードが解放された場合には、`$LogFile`にだけ残るUSNレコードがある。実測では`$LogFile`内の19,085件のうち395件が収集した`$J`に無く、いずれも`$J`の最大のUSNの直後から続く、収集直前の約52秒分であった。

`LogFileUsnRunner`は`$LogFile`（本節「$LogFileの読み取り」）の`0x08`のredoからUSN_RECORD_V2・V3を取り出し、**アーティファクト内の`$J`に同じUSNが無いものだけ**を出力する。`$J`が無い場合は全件を出力する。両方にあるものを出力すると、同じ操作が`UsnJournalRunner`の行と重複して見えるためである（ADR-0052）。

- 取り出すのは、レコード長が8の倍数、版が2.0または3.0、名前の位置が版の規定どおり（V2は60、V3は76）で、レコード長が版ごとの範囲（V2は64〜576バイト、V3は80〜592バイト。255文字の名前を8バイト境界へ揃えた長さが上限）に収まるもの、および本節「V4のレコード」の条件に合うV4に限る。`$J`に同じUSNがあるかは、`$J`のV4も含めて判定する
- `$LogFile`内で同じUSNが複数回現れた場合はLSNが最も大きいものを採る
- カラムは`UsnJournalRunner`と同じ規則で埋める（`details`だけが異なり、`offset`の代わりにそのUSNレコードを含むログレコードのLSN（`lsn`）を格納する）
- `$MFT`が無い場合は`W_INPUT_OPTIONAL_FILE_MISSING`を記録し、`path`をnullとする

### $LogFileの読み取り

`logfile_records`・`logfile_transactions`の`LogFileRecordsRunner`・`LogFileEventsRunner`、および`usn_journal`の`LogFileUsnRunner`は、外部ツールを使わず`$LogFile`をプロセス内で読む（ADR-0052）。3つのRunnerは同じ読み取り処理を共有するが、それぞれが`$LogFile`を自分で読み、他のCapabilityの出力を入力にしない（本節「解析順序を要求しない」）。

`$LogFile`はLFS（Log File Service）の循環ログである。読み取りの規約を次に示す。

- **版はrestart page（`RSTR`）で判定する。** 対応するのはLFS 1.1（Windows 7以前）と2.0（Windows 8以降）である。Windows 10でも1.1形式のログが現れることがあるため、OSから版を推定しない。2枚のrestart pageがどちらも読めない、または未対応の版の場合は`E_PARSE_LOGFILE_INVALID`（`retryable=false`。14章）で失敗させる
- ログ領域の先頭は版で異なる。1.1は2枚のtail pageの後（0x4000）、2.0は2枚のrestart pageと32枚のfast pageの後（ページ0x22）から始まる。fast page・tail pageはログ領域のページのコピーであり、前の周回の古いコピーが残る。コピーではLSNが指す位置がコピー先と一致しないため、**ページ内の同じオフセット**を手がかりにヘッダを探す。**同じLSNは1回だけ出力する**
- 各ページ（`RCRD`）は512バイトごとのfixupを適用してから読む。fixupが一致しないページは破れたページとして捨て、前後のページのバイトを継ぎ合わせない
- ファイル内の位置は`(LSN & (2^(64 − SeqNumberBits) − 1)) × 8`で求まる。ログレコードのヘッダは自分のLSNを持つため、**ヘッダのLSNが自分の位置を指すことを確かめてからレコードとして扱う**
- ページをまたぐレコードは次のページのデータ領域へ続き、ログ領域の終わりでは先頭へ戻る。ヘッダ（0x30バイト）自体がページ末尾をまたぐこともある。続きのページが同じ周回のものであることを確かめ、確かめられないレコードは捨てる。**続きのリングのページが前の周回のままなら、そのページの最新のコピーを補助ページ（fast page・tail page）から探して続きに使う。** 書き込み中のログの末尾のページは、リングへ書き戻される前に補助ページにだけ置かれるためである（IR03では末尾から2件目のレコードの続きがfast pageにだけあった）。使うのは、そのリングのページのコピーで、レコードと同じ周回（折り返した後は次の周回）に属する補助ページとし、複数あれば周回の新しいものとする。周回が合わないコピーは使わない。そうした補助ページが無いレコードは捨てる（最も古い周回の、続きが上書きされたレコードがこれに当たる）
  - コピー先のリングのページは、補助ページのヘッダが持つファイル内のバイト位置で決める。2.0のfast pageは`0x3C`の4バイト、1.1のtail pageは`0x08`の8バイトである。周回は、2.0では最後のLSN（`0x08`）、1.1では`0x20`の最後に終わったレコードのLSNで判定する。最後のLSNが指す位置はコピー先を示さない（続きだけを載せるページでは手前のページのレコードを指す）
  - ページの周回は、上のLSNの周回とする。ただし、ページの位置（補助ページではコピー先）がそのLSNの指すページより手前なら、LSNの周回に1を足す。リングの終わりをまたぐレコードの続きだけを載せる先頭のページは、最後のLSNが前の周回のレコードのままだからである（ntfs3の`base_lsn`と同じ規則）。リングのページと補助ページの両方に適用する
  - 根拠はLinuxの`fs/ntfs3`の読み方（`hdr_file_off`）と、IR03の2.0の実物で、fast pageの32ページすべての`0x3C`の位置が最後のLSNの指すページと一致したことである。**1.1は実物で確かめていない**
- ヘッダのフラグ`0x2`・`0x4`を持つレコード（Windows 10以降の大きな書き込み）は、redo/undoの長さを宣言するがデータをログに持たない。ヘッダは読み、宣言された長さは`redo_length`・`undo_length`に残し、データは空として扱う
- 循環して上書きされていない前の周回のレコードも読める範囲で出力する。読み取りに失敗したページの件数と、続きが読めずに捨てたレコードの件数は`W_LOGFILE_PAGES_UNREADABLE`に記録して続行する（14章）

ログレコードはNTFSのヘッダ（redo/undoのオペコード、対象属性、`TargetVCN`、`ClusterBlockOffset`、`RecordOffset`、`AttributeOffset`）を持つ。`TargetVCN`は8バイトとして読む。

### logfile_records

Windows専用。`$LogFile`のログレコードを1件1行で保持する（ADR-0052）。1レコード = 1ログレコード（1 LSN）である。`action`は常にnull（ログレコードはファイル操作の部品であってイベントではない）。

| カラム名               | 型      | 備考                                                                                    |
| ---------------------- | ------- | --------------------------------------------------------------------------------------- |
| `lsn`                  | INTEGER | ログレコードのLSN。一意識別子                                                           |
| `previous_lsn`         | INTEGER | 同じクライアントの直前のレコード（`ClientPreviousLSN`）。null許容                       |
| `undo_next_lsn`        | INTEGER | `ClientUndoNextLSN`。null許容                                                           |
| `transaction_id`       | INTEGER | トランザクション表のスロット。再利用される（本節「イベントとログレコードの結び付け」）  |
| `record_type`          | TEXT    | `update` / `checkpoint`                                                                 |
| `redo_operation`       | TEXT    | redoのオペコード名（下記）。チェックポイントではnull                                    |
| `undo_operation`       | TEXT    | undoのオペコード名。同上                                                                |
| `redo_length`          | INTEGER | redoデータのバイト数                                                                    |
| `undo_length`          | INTEGER | undoデータのバイト数                                                                    |
| `target_attribute`     | INTEGER | Open Attribute Table内のオフセット                                                      |
| `target_vcn`           | INTEGER | 対象属性内のVCN。SQLiteの符号付き64ビットに収まらない値はnull                           |
| `cluster_block_offset` | INTEGER | クラスタ内の512バイト単位の位置                                                         |
| `record_offset`        | INTEGER | FILEレコード内の属性の位置                                                              |
| `attribute_offset`     | INTEGER | 属性内の値の位置                                                                        |
| `attribute_type`       | TEXT    | 対象属性の型（`$DATA`・`$INDEX_ALLOCATION`等）。Open Attribute Tableで引けなければnull  |
| `attribute_name`       | TEXT    | 対象属性の名前（`$J`・`$I30`等）。null許容                                              |
| `mft_entry`            | INTEGER | このレコードが関わるファイル（下記）。null許容                                          |
| `mft_entry_source`     | TEXT    | `mft_entry`の由来。NULLにならない（下記）                                               |
| `sequence`             | INTEGER | `mft_entry`のシーケンス番号。null許容（本節「シーケンス番号の復元」）                   |
| `sequence_source`      | TEXT    | `sequence`の由来。NULLにならない（同上）                                                |
| `file_name`            | TEXT    | レコードが`$FILE_NAME`を運ぶ場合（02・03のFILEレコード、0C〜0Fのインデックスエントリ等）の名前。null許容 |
| `parent_mft_entry`     | INTEGER | 同じ`$FILE_NAME`の親参照。null許容                                                      |
| `parent_sequence`      | INTEGER | 同上                                                                                    |
| `file_offset`          | INTEGER | ログレコードのヘッダの`$LogFile`内のバイト位置                                          |
| `details`              | TEXT    | 共通仕様に従う。格納する元フィールド: `client_data_length`, `flags`, `lcns`             |

`UNIQUE(_host_id, _artifact_id, _source, lsn)`。

redo/undoのデータそのものは格納しない。必要な場合は`file_offset`から`$LogFile`の該当位置を読む（`docs/mcp/06-evidence-access.md`）。

オペコード名は次の表の名前を用いる。表にない値は`0x26`のような16進表記とする。

| 値     | 名前                                 | 値     | 名前                           |
| ------ | ------------------------------------ | ------ | ------------------------------ |
| `0x00` | `Noop`                               | `0x13` | `UpdateFileNameRoot`           |
| `0x01` | `CompensationLogRecord`              | `0x14` | `UpdateFileNameAllocation`     |
| `0x02` | `InitializeFileRecordSegment`        | `0x15` | `SetBitsInNonresidentBitMap`   |
| `0x03` | `DeallocateFileRecordSegment`        | `0x16` | `ClearBitsInNonresidentBitMap` |
| `0x04` | `WriteEndOfFileRecordSegment`        | `0x17` | `HotFix`                       |
| `0x05` | `CreateAttribute`                    | `0x18` | `EndTopLevelAction`            |
| `0x06` | `DeleteAttribute`                    | `0x19` | `PrepareTransaction`           |
| `0x07` | `UpdateResidentValue`                | `0x1A` | `CommitTransaction`            |
| `0x08` | `UpdateNonresidentValue`             | `0x1B` | `ForgetTransaction`            |
| `0x09` | `UpdateMappingPairs`                 | `0x1C` | `OpenNonresidentAttribute`     |
| `0x0A` | `DeleteDirtyClusters`                | `0x1D` | `OpenAttributeTableDump`       |
| `0x0B` | `SetNewAttributeSizes`               | `0x1E` | `AttributeNamesDump`           |
| `0x0C` | `AddIndexEntryRoot`                  | `0x1F` | `DirtyPageTableDump`           |
| `0x0D` | `DeleteIndexEntryRoot`               | `0x20` | `TransactionTableDump`         |
| `0x0E` | `AddIndexEntryAllocation`            | `0x21` | `UpdateRecordDataRoot`         |
| `0x0F` | `DeleteIndexEntryAllocation`         | `0x22` | `UpdateRecordDataAllocation`   |
| `0x10` | `WriteEndOfIndexBuffer`              | `0x23` | `UpdateRelativeDataInIndex`    |
| `0x11` | `SetIndexEntryVcnRoot`               | `0x24` | `UpdateRelativeDataInIndex2`   |
| `0x12` | `SetIndexEntryVcnAllocation`         | `0x25` | `ZeroEndOfFileRecord`          |

`0x23`〜`0x25`の名前はMicrosoftの資料ではなく第三者の実装の命名に従う（ADR-0052）。

#### このレコードが関わるファイル

`mft_entry`は、ログレコードの対象がどこにあるかで決まる。

| 対象                                     | 主なオペコード                                 | `mft_entry`                               | `mft_entry_source`  |
| ---------------------------------------- | ---------------------------------------------- | ----------------------------------------- | ------------------- |
| インデックスエントリの追加・削除         | `0x0C`〜`0x0F`                                 | エントリが指す子ファイル                  | `index_entry`       |
| `$MFT::$DATA`上のFILEレコード            | `0x02`〜`0x07`・`0x09`・`0x0B`・`0x13`・`0x25`等 | `TargetVCN`と`$Boot`のジオメトリから換算 | `boot_geometry`     |
| 上記以外の属性（`$J`・`$I30`・`$BITMAP`等） | `0x08`・`0x14`〜`0x16`等                    | Open Attribute Tableが示す属性の所有ファイル | `attribute_table` |
| 対象を持たない制御レコード               | `0x00`/`0x00`・`0x1B`・`0x01`、チェックポイント | null                                     | `unresolved`        |
| 判定できない                             | 表に無い属性                                   | null                                      | `unresolved`        |

対象が`$MFT::$DATA`かどうかはOpen Attribute Tableで判定する（所有ファイルがエントリ0で、属性が無名の`$DATA`）。ただし次の2つは表に依らない。

- redo・undoとも`0x00`（`Noop`）のレコードは対象を持たない。`TargetAttribute`がスロット0（`$MFT::$DATA`）を指していても`$MFT`のエントリ0に結び付けない（サンプルで5,109件）。redoが`0x00`でundoが`0x03`のレコード（作成のトランザクションの前触れ。同1,906件）はFILEレコードを対象とする
- `0x02`・`0x03`は必ず`$MFT`のFILEレコードを書くため、エントリ番号を常にジオメトリから求める。FILEヘッダの+0x2C（NTFS 3.1）が持つエントリ番号と食い違う場合、その割り当て・解放はseqの読めない世代の境界として扱う（本節「シーケンス番号の復元」）

Open Attribute Tableのエントリには、64ビット形式（0x28バイト。LFS 2.0）と32ビット形式（0x2Cバイト。LFS 1.1で実測）があり、`0x1C`のredoの長さとダンプ先頭のエントリサイズで区別する。Open Attribute Tableは`0x1C`のレコードと、チェックポイントが指す`0x1D`のダンプから組み立て、エントリの再利用に備えて**そのLSNより前の最新の対応**を引く。前に対応が無い場合（ログの先頭から最初の`0x1D`のダンプまで）は、そのスロットの後方の最初の対応が`0x1D`のダンプで、間に`0x1C`が無ければ、それを用いる。スロットは`0x1C`でしか入れ替わらないため、ダンプが示す対応はそれより前から開いていた属性である。エントリ番号は次の式で換算する。`ClusterBlockOffset`は**セクタサイズに依らず512バイト単位**である（4Knのボリュームでも変わらない）。

```text
mft_entry = (target_vcn × cluster_size + cluster_block_offset × 512) ÷ mft_entry_size
```

`$Boot`が無い場合は`boot_geometry`の行を`unresolved`とする。

`0x15`（`$MFT:$BITMAP`へのビット設定）が新たに割り当てたエントリ番号はredoの先頭に入っているが、このレコードの`mft_entry`は所有ファイル（`$MFT`）とし、割り当てたエントリはイベント側（`FILE_CREATE`）で扱う。

#### シーケンス番号の復元

`index_entry`・`attribute_table`の行は、参照そのものが`(エントリ番号, シーケンス番号)`を持つため、その値を用いる（`sequence_source = file_reference`）。`boot_geometry`の行は次の順で決める。

| 順 | 手がかり                                                                                   | `sequence_source` |
| -- | ------------------------------------------------------------------------------------------ | ----------------- |
| 1  | レコード自身が`0x02`ならそのredo、`0x03`ならそのundoのFILEヘッダのseq                       | `file_record`     |
| 2  | そのエントリについてLSNより後にある**最初の**`0x02`/`0x03`が同じトランザクション内にあれば、その`0x02`のredo、または`0x03`のundoのseq | `file_record` |
| 3  | そのエントリについてLSNより前にある直近の`0x02`のredo、または`0x03`のundoのFILEヘッダのseq | `file_record`     |
| 4  | 前に無い場合、LSNより後にある最初の`0x02`/`0x03`が`0x03`なら、そのundoのseq               | `file_record`     |
| 5  | ログ内にそのエントリの割り当て・解放が無い場合、収集した`$MFT`の同エントリのseq            | `mft`             |
| —  | いずれも得られない（`$MFT`が無い、後方の最初が別のトランザクションの`0x02`、手がかりにした`0x02`/`0x03`のseqが読めない等） | `unresolved` |

FILEヘッダは+0x10にseqを持つ。FILEヘッダが読めない`0x02`/`0x03`（データがログに無い、エントリ番号の検算が合わない等）も世代の境界であり、手がかり1〜4ではそれを「seqの読めない手がかり」として扱う。それを越えて別の手がかりを探さず、収集した`$MFT`のseqも借りない。NTFS 3.1のFILEヘッダは+0x2Cに自分のエントリ番号を持つため、換算したエントリ番号の検算に用いる。

解放（`0x03`）でseqは1増える（実測1,793件すべて）。`0x03`を採るときはundo側、すなわち**削除されたファイルのseq**を用いる。手がかり2を3より先に見るのは、作成のトランザクションでは`0x02`より前に同じエントリへのレコード（`0x00`/`0x03`等）が書かれるためである。それらは新しい世代に属し、前にある解放の`0x03`のseq（前の世代）を採ると別のファイルへ結び付く。後方は最初の1つしか見ない。途中の割り当てを越えて別の世代のseqを採らないためである。後方の最初が別のトランザクションの`0x02`なら、そのレコードは割り当てより前の世代に属するが、その世代のseqはログに無い。手がかり5は、ログの期間中にそのエントリが割り当ても解放もされていないため、seqが収集時点と同じであることに基づく。ライブ収集では`$MFT`が`$LogFile`より先にコピーされることがあるが（実測で`$MFT`側の最終LSNがログレコードより古いエントリが667件）、seqは変わっていないため結論は変わらない。

実測（`$LogFile` 67 MB、NTFS Log Trackerのイベント15,445行のLSNについて）を次に示す。

| 手がかり                 | 行数  | 割合  |
| ------------------------ | ----- | ----- |
| 自身または前にある`0x02`/`0x03`（試作の規則。手がかり1〜3に当たる） | 7,439 | 48.2% |
| 後にある`0x03`（手がかり4）      | 321   | 2.1%  |
| 収集した`$MFT`（手がかり5）      | 7,644 | 49.5% |

### logfile_transactions

Windows専用。`$LogFile`のトランザクションから組み立てたファイル操作のイベントを1件1行で保持する（ADR-0052）。1つのログレコードから2つのイベントが導かれる場合は2行となる。

担当するRunnerは`LogFileEventsRunner`であり、`$LogFile`を自分で読んでイベントを組み立てる。

| カラム名             | 型      | 備考                                                                                         |
| -------------------- | ------- | -------------------------------------------------------------------------------------------- |
| `timestamp`          | TEXT    | ISO 8601 datetime。推定値を含む。null許容（本節「イベントの時刻」）                          |
| `timestamp_unix_ms`  | INTEGER | `timestamp`から導出。`timestamp`がnullならnull                                               |
| `timestamp_max`      | TEXT    | イベント時刻の上限。null許容（同上）                                                         |
| `timestamp_source`   | TEXT    | `timestamp`の由来。NULLにならない（同上）                                                    |
| `lsn`                | INTEGER | イベントを決めたログレコードのLSN（下記）                                                    |
| `lsn_first`          | INTEGER | イベントを含むトランザクションの最初のLSN。null許容                                          |
| `lsn_last`           | INTEGER | 同じく最後のLSN。null許容                                                                    |
| `transaction_id`     | INTEGER | null許容。`logfile_records`との結び付けに用いる                                              |
| `event`              | TEXT    | 本節「eventの語彙」の値。NULLにならない                                                      |
| `anomaly`            | TEXT    | 不審な操作の検知（本節「anomaly」）。null許容                                                |
| `file_name`          | TEXT    | null許容。RENAME・MOVEでは新しい名前                                                         |
| `old_file_name`      | TEXT    | RENAME・MOVEの前の名前。それ以外はnull                                                       |
| `path`               | TEXT    | null許容。本節「パスの復元と由来」を参照                                                     |
| `path_source`        | TEXT    | 同上                                                                                         |
| `old_path`           | TEXT    | RENAME・MOVEの前のパス。null許容                                                             |
| `is_dir`             | INTEGER | bool（0/1）。null許容                                                                        |
| `mft_entry`          | INTEGER | null許容（本節「MFTエントリとの相関」）                                                      |
| `mft_entry_source`   | TEXT    | `mft_entry`の由来。NULLにならない（同上）                                                    |
| `sequence`           | INTEGER | null許容（本節「シーケンス番号の復元」）                                                     |
| `sequence_source`    | TEXT    | `sequence`の由来。NULLにならない（同上）                                                     |
| `parent_mft_entry`   | INTEGER | null許容。RENAME・MOVEでは新しい親                                                           |
| `parent_sequence`    | INTEGER | 同上                                                                                         |
| `attr_created`       | TEXT    | イベントが書き込む`$STANDARD_INFORMATION`の時刻値。null許容                                  |
| `attr_modified`      | TEXT    | 同上                                                                                         |
| `attr_mft_modified`  | TEXT    | 同上                                                                                         |
| `attr_accessed`      | TEXT    | 同上                                                                                         |
| `security_id`        | INTEGER | `SECURITY_CHANGE`が書き込むセキュリティID。それ以外のイベントはnull                           |
| `old_security_id`    | INTEGER | `SECURITY_CHANGE`で書き換えられる前のセキュリティID（undoから）。それ以外のイベントはnull     |
| `stream_name`        | TEXT    | `STREAM_*`の名前付きストリームの名前（`Zone.Identifier`等）。それ以外のイベントはnull          |
| `reparse_tag`        | TEXT    | `REPARSE_POINT_*`のリパースタグ（本節「リパースタグの語彙」）。読めなければnull。それ以外のイベントはnull |
| `size`               | INTEGER | `DATA_TRUNCATE`の切り詰めた後のデータサイズ（バイト）。それ以外のイベントはnull                 |
| `old_size`           | INTEGER | `DATA_TRUNCATE`の切り詰める前のデータサイズ（バイト）。それ以外のイベントはnull                 |
| `details`            | TEXT    | 共通仕様に従う。格納する元フィールド: `SourceFile`、推定しなかった括りの`bracket_min`・`bracket_max`（本節「イベントの時刻」）、`EA_*`の`ea_names`・`packed_ea_size`・`need_ea_count`・`unpacked_ea_size`、`REPARSE_POINT_*`の`substitute_name`・`print_name`、`OBJECT_ID_CREATE`の`object_id`、`HARD_LINK_*`の`fn_created`・`fn_modified`・`fn_mft_modified`・`fn_accessed`（本節「属性の作成と削除」） |

`UNIQUE(_host_id, _artifact_id, _source, lsn, event)`。

`lsn`はイベントを決めたログレコードを指す。`FILE_CREATE`・`EXTENSION_RECORD_CREATE`は`0x02`、`FILE_DELETE`・`EXTENSION_RECORD_DELETE`は`0x03`、`RENAME`・`MOVE`は新しい名前の`0x05`、`DATA_WRITE`・`STREAM_WRITE`は`0x09`または`0x07`、`SI_TIME_UPDATE`・`FILE_ATTRIBUTE_CHANGE`・`SECURITY_CHANGE`は`0x07`、`DATA_TRUNCATE`は`0x0B`、属性の作成と削除のイベント（`STREAM_CREATE`等）は`0x05`または`0x06`である。NTFS Log Trackerも同じレコードにイベントを付けるため、その出力とはLSNで突き合わせられる。

`attr_*`の4カラムは**イベント発生時刻ではなく、イベントが書き込む時刻属性の値**である。タイムスタンプの改竄ではこの値が改竄後の値となる。`timestamp`と混同しない。

#### eventの語彙

`event`は1行1値の列挙語彙であり、`action`（全Capability共通の語彙）より細かい。値と`action`の対応、および`LogFileEventsRunner`が判定に用いる操作を次に示す。

| `event`                 | `action` | 判定に用いる操作（同一トランザクション内）                                                     |
| ----------------------- | -------- | ---------------------------------------------------------------------------------------------- |
| `FILE_CREATE`           | `CREATE` | `0x02`で使用中の基底レコード（FILEヘッダの+0x20が0）を書く。`$INDEX_ROOT`を持てば`is_dir = 1`   |
| `FILE_DELETE`           | `DELETE` | `0x03`でFILEレコードを解放する。名前は`0x0F`/`0x0D`のundoから（`0x03`のundoはFILEヘッダの先頭24バイトだけで、`$FILE_NAME`を持たない） |
| `EXTENSION_RECORD_CREATE` | `CHANGE` | `0x02`で、FILEヘッダの+0x20が基底レコードを指すFILEレコード（拡張レコード）を書く。イベントは基底レコードのファイルに付く |
| `EXTENSION_RECORD_DELETE` | `CHANGE` | `0x03`で拡張レコードを解放する。同じ世代の写しの+0x20で拡張レコードと確かめられるものに限る                  |
| `RENAME`                | `RENAME` | 同じレコードの`$FILE_NAME`を`0x06`で消し`0x05`で作る。親が同じ                                 |
| `MOVE`                  | `RENAME` | 同上で、親が異なる                                                                             |
| `DATA_WRITE`            | `MODIFY` | 無名`$DATA`の`0x09`（データランの更新）、または常駐の無名`$DATA`への`0x07`                     |
| `SI_TIME_UPDATE`        | `CHANGE` | `$STANDARD_INFORMATION`の時刻（先頭32バイト）への`0x07`                                        |
| `FILE_ATTRIBUTE_CHANGE` | `CHANGE` | `$STANDARD_INFORMATION`のファイル属性（+32の4バイト）への`0x07`                                |
| `SECURITY_CHANGE`       | `CHANGE` | `$STANDARD_INFORMATION`のセキュリティID（+52の4バイト）への`0x07`                                |
| `DATA_TRUNCATE`         | `MODIFY` | 無名`$DATA`の`0x0B`（`SetNewAttributeSizes`）で、データサイズが書き換え前より小さくなる                |
| `STREAM_CREATE`         | `CHANGE` | 名前付き`$DATA`（代替データストリーム）を`0x05`で作る                                          |
| `STREAM_DELETE`         | `CHANGE` | 名前付き`$DATA`を`0x06`で消す                                                                  |
| `STREAM_WRITE`          | `MODIFY` | 名前付き`$DATA`の`0x09`、または常駐の名前付き`$DATA`への`0x07`                                  |
| `HARD_LINK_CREATE`      | `CHANGE` | DOS名でない`$FILE_NAME`を`0x05`で作り、同じレコードの`$FILE_NAME`を`0x06`で消さない            |
| `HARD_LINK_DELETE`      | `CHANGE` | DOS名でない`$FILE_NAME`を`0x06`で消し、同じレコードの`$FILE_NAME`を`0x05`で作らない            |
| `EA_CREATE`             | `CHANGE` | `$EA`（拡張属性）を`0x05`で作る                                                                |
| `EA_DELETE`             | `CHANGE` | `$EA`を`0x06`で消す                                                                            |
| `REPARSE_POINT_SET`     | `CHANGE` | `$REPARSE_POINT`を`0x05`で作る                                                                 |
| `REPARSE_POINT_DELETE`  | `CHANGE` | `$REPARSE_POINT`を`0x06`で消す                                                                 |
| `OBJECT_ID_CREATE`      | `CHANGE` | `$OBJECT_ID`を`0x05`で作る                                                                     |
| `TXF_DATA_CREATE`       | `CHANGE` | 名前が`$TXF_DATA`の`$LOGGED_UTILITY_STREAM`（トランザクショナルNTFSの管理情報）を`0x05`で作る |
| `STORAGE_CLASS_SET`     | `CHANGE` | 名前が`$DSC`の`$LOGGED_UTILITY_STREAM`（望ましいストレージクラス）を`0x05`で作る               |

`0x07`・`0x09`が書き換える属性の種類は、`record_offset`の位置にある属性ヘッダで判定する。判定に使うFILEレコードの配置は、**そのLSNの時点の配置だと確かめられるもの**に限る（ADR-0053、ADR-0057、ADR-0059）。

配置は**FILEレコードの写し**から求める。FILEレコードの写しとは、ある時点のFILEレコード全体（ヘッダとすべての属性）のバイト列であり、次の2つがこれに当たる。いずれも、書き込みと同じseq（同じ世代）のものに限る。

- `0x02`（`InitializeFileRecordSegment`）のredo。ファイルの作成時にFILEレコード全体をログに書いたもの
- 収集した`$MFT`のそのエントリのレコード。FILEヘッダの+0x08にあるLSN（そのレコードを最後に書いた操作）の時点の写しとする。`$MFT`はライブボリュームからログより先に複写されるため、ログの末尾より前の状態でありうる

`0x03`（`DeallocateFileRecordSegment`）のundoはFILEヘッダの先頭24バイトだけであり（実測: 両サンプルの全件）、属性を含まないため写しではない。

- **FILEレコードの写しからの配置の復元。** 写しとそのLSNの間にあるそのエントリへの操作のうち、属性の位置を動かすものを当てはめて、そのLSNの時点の配置を求める。`0x02`の写しからは前へ進める。`$MFT`の写しからは、書き込みがそのレコードのLSNより前なら間の操作を逆順に戻し、後なら前へ進める。同じseqの範囲には`0x02`・`0x03`は入らない（入ればseqが変わる）。当てはめる操作と、前へ進めるときの当てはめ方は次のとおり。戻すときはその逆をする（`0x07`・`0x09`はundoの長さで伸縮する）

  | 操作                                                     | 前へ進めるときの当てはめ方                                                                 |
  | -------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
  | `0x05`（`CreateAttribute`）                              | redoの属性を`record_offset`へ挿入する                                                      |
  | `0x06`（`DeleteAttribute`）                              | undoの属性（`record_offset`の属性と同じ型）を取り除く                                      |
  | `0x07`（`UpdateResidentValue`）。redoとundoの長さが異なるもの | `record_offset`の常駐属性の値が、書いたバイトの直後（`attribute_offset`＋redoの長さ）で終わるように属性を伸縮する |
  | `0x09`（`UpdateMappingPairs`）。redoとundoの長さが異なるもの  | `record_offset`の非常駐属性が、書いたデータランの直後で終わるように属性を伸縮する          |

  `0x05`・`0x06`は属性全体を挿入・削除するため、そのデータがログに無い場合（ヘッダのフラグ`0x2`・`0x4`等）は配置を確かめられない。伸縮に要るのはヘッダが宣言する長さだけであり、データがログに無くても当てはめる（実測: Windows 10のサンプルでデータの無い`0x07` 1,443件はすべて長さを変える）。`0x0B`（`SetNewAttributeSizes`）は属性の長さを変えない（実測: 両サンプルの全件）。`0x0C`（`AddIndexEntryRoot`）・`0x0D`（`DeleteIndexEntryRoot`）はディレクトリの`$INDEX_ROOT`を伸縮するが、当てはめない。ディレクトリは無名`$DATA`を持たず、`$INDEX_ROOT`より後ろの属性で判定するイベントが無いためである。`record_offset`が属性の先頭でない、または属性の型や常駐・非常駐が操作と合わない場合は、配置を確かめられない。復元した配置で、最初の属性から属性の長さをたどって到達する属性ヘッダのいずれかに`record_offset`が一致し、その型が判定する属性（`0x07`なら常駐、`0x09`なら非常駐の無名`$DATA`）でなければイベントにしない。属性の値の中にヘッダと同じ形のバイトがあっても、たどって到達しない位置は属性の先頭ではない。可変長の`$FILE_NAME`の作り直し（リネーム、作成直後の短い名前の追加）や、常駐の値・データランの伸縮で後続の属性の位置が動くため、配置を当てはめずに写しをそのまま使わない

  復元するのは属性の位置・型・常駐か非常駐かと、FILEヘッダのフラグ（ディレクトリか否か）だけであり、常駐の値の中身は戻さない。そのため、`$MFT`の写しから復元したレコードの常駐データは、書き込みのredoと一致しないことがある。実測では、`$MFT`の写しで配置を確かめた常駐データの`DATA_WRITE`のうち、Windows 7のサンプルで174件が一致しなかった（Windows 10のサンプルは0件）。150件は、空の`$DATA`を作り直した直後に値を伸ばす`0x07`であり、undoが空でredoが全部ゼロである。NTFSは常駐のユーザーデータの中身をログに書かず、伸ばした長さだけをゼロで記録する。残る24件は、同じ位置への長さの変わらない`0x07`が`$MFT`の時点までに続くものであり、その中身を戻さないため`$MFT`の値が残る（それらのundoを当てはめると全件がredoと一致した）。いずれも配置の判定には影響しない
- **`$STANDARD_INFORMATION`。** 常に基底レコードの最初の属性であり、後の属性の作成・削除で位置が変わらない。同じseqのFILEレコードの写しがあれば、`record_offset`がFILEヘッダの最初の属性の位置（+0x14）に等しく、その属性の型が`0x10`であれば`$STANDARD_INFORMATION`とする。写しが無い場合は、同じseqの`0x03`のundo（FILEヘッダの先頭24バイト）が持つ最初の属性の位置を用いる。ただしこのヘッダは基底レコードの参照（+0x20）を含まず、拡張レコード（最初の属性が`$STANDARD_INFORMATION`でない）と見分けられないため、同じ`(エントリ, seq)`を子として指す`$I30`（ファイル名の索引）のインデックスエントリ（`0x0C`〜`0x0F`）がログにあり、基底レコードだと確かめられる場合に限る
  - インデックスエントリが`$I30`であることは、インデックスバッファへの操作（`0x0E`・`0x0F`）ではOpen Attribute Tableが示す対象属性の名前（`logfile_records.attribute_name`と同じ解決）で、FILEレコード内のインデックスルートへの操作（`0x0C`・`0x0D`）では、キーの`$FILE_NAME`が持つ親参照が、書き込み先のFILEレコードの`(エントリ, seq)`（本節「シーケンス番号の復元」）に一致することで確かめる。`$FILE_NAME`をキーとする索引は`$I30`だけであり、ディレクトリの`$I30`のエントリの親はそのディレクトリ自身である（実測: 両サンプルの全件）。`$Secure`の`$SII`・`$SDH`等の他の索引のエントリはキーが`$FILE_NAME`として読めないため、証拠にならない。ディレクトリのFILEレコードの写しは要らない

配置を確かめられない`0x07`・`0x09`はイベントにしない。実測（Windows 10 / Windows 7のサンプル）では230件 / 668件あり、うち105件 / 369件はディレクトリの属性（`$INDEX_ROOT`・`$INDEX_ALLOCATION`・`$BITMAP`）への書き込みで、配置が分かってもイベントにならない（`0x0C`・`0x0D`を当てはめないため、`$INDEX_ROOT`を削除する`0x06`の長さが写しに収まらず再生が止まるものを含む）。残りの大半は、ログより前に作られ追記されるファイル（`.log`・`.rbs`）の同じseqの写しが無い`0x09`であり、同じトランザクションに同じ`(エントリ, seq)`の無名データの変更（`DATA_EXTEND`等。`NAMED_DATA_*`は0件）を理由とするUSNレコードがある（106件 / 283件）。その変更は`usn_journal`に残るため、USNレコードの理由を配置の代わりの根拠にはしない。アクセス時刻だけの更新やファイルを伸ばさないデータランの更新も、判定できればイベントとする。

1つの`0x07`が時刻・ファイル属性・セキュリティIDのうち複数を書き換える場合は、書き換えたものごとに1行となる。`SECURITY_CHANGE`の`security_id`・`old_security_id`を`ntfs_security_aces`と結合すると、変更後と変更前のACLが分かる（ADR-0061）。実測では、両サンプルの全件で変更前・変更後の記述子がともに収集した`$SDS`にあった。同じトランザクションで`FILE_CREATE`となったファイルへの`0x07`・`0x09`は、作成の一部としてイベントにしない。抑止はファイル（エントリとseq）ごとに行い、同じトランザクションで書かれた他のファイルへの`0x07`・`0x09`はイベントにする。拡張レコードへの書き込みは基底レコードのファイルで判定するため、既存のファイルに同じトランザクションで割り当てた拡張レコード（`EXTENSION_RECORD_CREATE`）への書き込みは抑止しない。

上表で判定できない操作の並びはイベントにしない。ログレコードは`logfile_records`に残るため、情報は失われない。

#### 切り詰めと名前付きストリームへの書き込み

- **`DATA_TRUNCATE`。** `0x0B`のredoとundoは、どちらも先頭に割り当てサイズ・データサイズ・初期化済みサイズ（各8バイト）を持つ。redoのデータサイズ（+8）がundoのものより小さい`0x0B`を、切り詰めとする。`size`・`old_size`はこの2つの値である。書き換える属性が非常駐の無名`$DATA`であることは、`0x09`と同じくFILEレコードの写しから復元した配置で確かめる（上記）。undoが24バイトに満たないものはイベントにしない。名前付き`$DATA`の切り詰めはイベントにしない。実測では、データサイズが小さくなる`0x0B`（Windows 10のサンプルで648件、Windows 7で340件）のうち645件・332件で配置を確かめられた。配置を確かめられないものを含めて、0バイトへの切り詰めは621件・252件で、ログの中で後から削除されたファイルは2件・3件だけであり、削除の前触れではない
- **`STREAM_WRITE`。** `DATA_WRITE`と同じ規則で配置を確かめ、属性が名前付きの`$DATA`であるものとする。`stream_name`は復元した配置の属性ヘッダが持つ名前である
- 同じトランザクションで`FILE_CREATE`となったファイルへの`0x0B`は、`0x07`・`0x09`と同じく作成の一部としてイベントにしない

#### 属性の作成と削除

`0x05`（`CreateAttribute`）のredoと`0x06`（`DeleteAttribute`）のundoは属性全体（ヘッダと、常駐なら値）を持つ。属性の型と名前はこのデータから読むため、配置の復元を要しない。データがログに無いもの（ヘッダのフラグ`0x2`・`0x4`）はイベントにしない。

| 属性                                    | 作る（`0x05`）      | 消す（`0x06`）         | 付ける値                                                                                     |
| --------------------------------------- | ------------------- | ---------------------- | -------------------------------------------------------------------------------------------- |
| 名前付き`$DATA`                         | `STREAM_CREATE`     | `STREAM_DELETE`        | `stream_name`                                                                                |
| `$EA`                                   | `EA_CREATE`         | `EA_DELETE`            | 常駐の値に並ぶFILE_FULL_EA_INFORMATIONの名前を`details.ea_names`（配列）へ。非常駐なら付けない。同じトランザクションで同じファイルの`$EA_INFORMATION`を作る（消す）なら、その値を`details`の`packed_ea_size`・`need_ea_count`・`unpacked_ea_size`へ |
| `$REPARSE_POINT`                        | `REPARSE_POINT_SET` | `REPARSE_POINT_DELETE` | 常駐の値の先頭4バイトを`reparse_tag`へ。`Symlink`・`MountPoint`は置換名・表示名を`details`へ  |
| `$OBJECT_ID`                            | `OBJECT_ID_CREATE`  | —                      | 値の先頭16バイトのGUIDを`details.object_id`へ                                                 |
| `$LOGGED_UTILITY_STREAM`（`$TXF_DATA`） | `TXF_DATA_CREATE`   | —                      | —                                                                                            |
| `$LOGGED_UTILITY_STREAM`（`$DSC`）      | `STORAGE_CLASS_SET` | —                      | —                                                                                            |

- **NTFSが自ら書くストリームだけを対象としない。** 次のファイルとストリーム名の組に限る。`$Secure`（エントリ9）の`$SDS`、`$BadClus`（エントリ8）の`$Bad`、`$Bitmap`（エントリ6）の`$SRAT`（予約済み記憶域の割り当て表）、`$Extend`（エントリ11）直下の`$UsnJrnl`の`$J`・`$Max`。`$UsnJrnl`であることは、そのLSNの時点のファイル名と親で確かめ、確かめられなければ対象とする。この組以外（`$UsnJrnl`に足された別の名前のストリーム、`$Extend`の下の他のファイルのストリーム、利用者のファイルの`$`で始まる名前のストリーム）はすべて対象とする。`STREAM_WRITE`も同じである。実測では、名前付き`$DATA`への書き込みは、`$UsnJrnl`の`$J`と`$Secure`の`$SDS`（Windows 10のサンプルで19,571件、Windows 7で46,635件）、`$Bitmap`の`$SRAT`（Windows 10で232件）、名前を確かめられないファイル（エントリ213813）の`$J`（Windows 10で4件）、利用者のストリーム（同1件）であった
- `$EA_INFORMATION`（`$EA`の要約。パックしたEAの合計サイズ、NEED_EAフラグを持つEAの数、展開したEAの合計サイズ）は、`$EA`と常に対で作られ消える（実測: Windows 10のサンプルで作成30件・削除12件がすべて対）。別のイベントにはせず、その値を対の`EA_*`の`details`に入れる。対の`$EA`が無いもの（`$EA_INFORMATION`だけの作成・削除）は、値を`details`に持つ`EA_CREATE`・`EA_DELETE`とする
- **ファイルを作成したトランザクションの中の`0x05`もイベントにする。** `0x07`・`0x09`・`0x0B`と異なり、`FILE_CREATE`の行はこれらの属性を表さないためである。実測では`$DSC`（Windows 10のサンプルで4件）と`$TXF_DATA`（Windows 7で7件）はすべて、`$REPARSE_POINT`は3件中1件が、作成と同じトランザクションにあった。`0x02`が書くFILEレコードに初めから含まれる属性は、`0x05`を経ないためイベントにならない
- ファイルを削除したトランザクションの`0x06`もイベントにする。NTFSはファイルの削除で属性を1つずつ消さず、`0x03`でFILEレコードごと解放する（実測: 両サンプルとも、削除したトランザクションに同じファイルの属性を消す`0x06`は0件）。解放されたレコードが持っていた属性（名前付き`$DATA`等）は、ログに操作が無いためイベントにしない
- 同じトランザクションで同じファイルの同じ型・名前の属性を消して作り直すもの（常駐から非常駐への移動等）も、消す側と作る側の2件とする。消す側のundoが作り直す前の内容（前のリンク先、前のEA名等）を持つためである。実測では両サンプルとも0件であった
- 書き込み先が拡張レコードなら、イベントは基底レコードのファイルに付く（本節「MFTエントリとの相関」）

`HARD_LINK_CREATE`・`HARD_LINK_DELETE`は、`RENAME`と同じく同じトランザクション・同じFILEレコードの`$FILE_NAME`の`0x05`・`0x06`から判定する。DOS名（名前空間2）は数えない。作る側だけがあれば作成、消す側だけがあれば削除とし、両方あれば`RENAME`・`MOVE`（上記）である。ファイルを作成・削除したトランザクションのものも除かない（実測: 両サンプルとも、作成・削除したトランザクションに`$FILE_NAME`の`0x05`・`0x06`は0件。作成では名前が`0x02`のFILEレコードの中にあり、削除ではディレクトリのインデックスエントリ（`0x0D`・`0x0F`）から名前が消える）。`file_name`・`parent_mft_entry`・`parent_sequence`・`path`は、作った、または消した名前である。その`$FILE_NAME`が持つ4つの時刻を`details`の`fn_created`・`fn_modified`・`fn_mft_modified`・`fn_accessed`（ISO 8601、UTC）へ入れる。`HARD_LINK_DELETE`は名前を消すイベントであり、`File System Tunneling`の判定（本節「anomaly」）で`FILE_DELETE`と同じく扱う。実測では、Windows 7のサンプルで作成58件・削除58件の候補があり、作成の58件はすべて`$J`に同じファイルの`HardLinkChange`のUSNレコードがあった。

#### リパースタグの語彙

`reparse_tag`は[MS-FSCC] 2.1.2.1のタグ名から`IO_REPARSE_TAG_`を外し、PascalCaseとした名前とする。表に無いタグは`0x9000001A`のような8桁の16進とする。

| 値           | 名前              | 値           | 名前              | 値           | 名前              |
| ------------ | ----------------- | ------------ | ----------------- | ------------ | ----------------- |
| `0xA0000003` | `MountPoint`      | `0x80000013` | `Dedup`           | `0x9000001C` | `Projfs`          |
| `0xC0000004` | `Hsm`             | `0x80000014` | `Nfs`             | `0xA000001D` | `LxSymlink`       |
| `0x80000006` | `Hsm2`            | `0x80000015` | `FilePlaceholder` | `0x8000001E` | `StorageSync`     |
| `0x80000007` | `Sis`             | `0x80000017` | `Wof`             | `0xA000001F` | `WciTombstone`    |
| `0x80000008` | `Wim`             | `0x80000018` | `Wci`             | `0x80000020` | `Unhandled`       |
| `0x80000009` | `Csv`             | `0xA0000019` | `GlobalReparse`   | `0x80000021` | `Onedrive`        |
| `0x8000000A` | `Dfs`             | `0x9000001A` | `Cloud`           | `0xA0000022` | `ProjfsTombstone` |
| `0xA000000C` | `Symlink`         | `0x8000001B` | `AppExecLink`     | `0x80000023` | `AfUnix`          |
| `0x80000012` | `Dfsr`            | `0xA0000027` | `WciLink`         | `0x80000024`〜`0x80000026` | `LxFifo`・`LxChr`・`LxBlk` |

`Cloud`は`0x9000101A`〜`0x9000F01A`（`0x9000x01A`）も同じ名前とする。実測ではWindows 10のサンプルに`Symlink` 2件・`AfUnix` 1件があった。

#### anomaly

`anomaly`は、イベントのうちタイムスタンプの改竄やトンネリングを疑わせるものに付ける。名前はNTFS Log Trackerの名前を用いるが、判定は本プロジェクトの規則による（ADR-0052）。

| `anomaly`                   | 付ける`event`    | 条件                                                                          |
| --------------------------- | ---------------- | ----------------------------------------------------------------------------- |
| `CreationTime Update Event` | `SI_TIME_UPDATE` | 既存ファイルの作成時刻を、undoが持つ書き換え前の値より新しい値に書き換える    |
| `Time Reversal Event`       | `SI_TIME_UPDATE` | 書き込む時刻のいずれかが、undoが持つ書き換え前の値より古い                    |
| `File System Tunneling`     | `FILE_CREATE`    | 直前に同じ親ディレクトリから同じ名前が消えており、書き込む`$STANDARD_INFORMATION`の作成時刻がそのイベントの`timestamp`より古い（下記） |

1行に複数の条件が当たる場合は、上表の上にあるものを採る。作成時刻を古い値へ戻す書き換えは、インストーラーやコピーが作成直後に元の時刻を復元する際に大量に生じるため`Time Reversal Event`として扱い、新しい値への書き換えだけを`CreationTime Update Event`とする（ADR-0055）。新しい値への書き換えは少なく（実測: Windows 7のサンプルで20件、Windows 10で216件）、時刻の巻き戻しより先に採る（ADR-0054）。

`0x07`はフィールドの境界ではなく、変わったバイトの範囲だけを書く。作成時刻の最下位バイトが変わらなければ、書き込みはそのフィールドの途中から始まる（実測: Windows 7のサンプルで`attribute_offset = 25`、`redo_length = 71`）。書き込みが一部だけを覆うフィールドも、覆われた部分のredoとundoが異なれば変わったフィールドとして判定する。覆われない部分は書き換えの前後で等しいため、覆われた部分の大小がそのまま時刻の大小となる。一部だけを覆われたフィールドの`attr_*`と`security_id`・`old_security_id`はnullとする（セキュリティIDへの書き込みは、実測で両サンプルの全件（Windows 10で349件、Windows 7で776件）が+52から始まり4バイトを覆う）。FILEレコードの写しは配置が同じであることを確かめられても、写しとそのLSNの間の`0x07`で覆われない部分が変わっていることがあり、その時点の値を確かめられないためである。

`File System Tunneling`は、Windowsがディレクトリから消えた名前の作成時刻を保持し、同じ場所に同じ名前のファイルが作られると引き継ぐ仕組み（既定15秒、`MaximumTunnelEntryAgeInSeconds`）を捉える（ADR-0053）。作成時刻が古いだけでは、作成とUSNレコードの書き込みの順序による1秒未満の差と区別できないため、次をすべて満たす`FILE_CREATE`に限る。

- それより前のLSNに、同じ親ディレクトリ（`parent_mft_entry`・`parent_sequence`）から同じ名前（大文字と小文字を区別しない）を消すイベントがある。消すイベントは、その名前の`FILE_DELETE`・`HARD_LINK_DELETE`、またはその名前を前の名前とする`RENAME`・`MOVE`である。複数あれば作成に最も近いものを用いる。保持された作成時刻は1回の作成で消費されず、期限まで同じ名前の作成すべてに渡されるため、間に同じ名前の`FILE_CREATE`があっても判定する
- 消したイベントが作成の15秒前より後でありうる。すなわち、作成の`timestamp`から消したイベントの`timestamp_max`を引いた値が15秒以下である。どちらかの時刻がnullなら、この条件は確かめずにLSNの順序だけで判定する
- 書き込む`$STANDARD_INFORMATION`の作成時刻が、作成の`timestamp`より古い

消えたファイルの作成時刻と等しいことは条件にしない。`0x02`が書く作成時刻を古い値にするのは引き継ぎだけであり（作成後に時刻を設定する操作は別のトランザクションの`0x07`となる）、改名で消えた側の作成時刻はログに残らないことが多いためである。実測では363件に付き、NTFS Log Trackerの95件をすべて含んだ。残りの大半はSQLiteのジャーナルや一時ファイルを作り直す動きで、消えてから作られるまでの差は中央値3ミリ秒であった。

`action`へ専用の値を足さないのは、これらがヒューリスティックであり他のCapabilityへ横断して当てはめられないためである。

#### イベントの時刻

ログレコードは時刻を持たない。`LogFileEventsRunner`は、`$J`への書き込み（`0x08`）としてログに残るUSNレコードの時刻（100ns精度）を手がかりに、イベントの時刻を決める。手がかりにするのは、Open Attribute Tableで書き込み先が`$UsnJrnl:$J`と判定できる`0x08`に限る（最初の`0x1D`のダンプより前の書き込みは、本節「このレコードが関わるファイル」の後方の対応で判定する）。`$I30`等の他の書き込み先にUSNレコードの形で読めるバイトがあっても、それはジャーナルの記録ではないため用いない。

| `timestamp_source` | `timestamp`                                              | `timestamp_max`              |
| ------------------ | -------------------------------------------------------- | ---------------------------- |
| `usn_record`       | 同じトランザクションで同じファイルについて書かれたUSNレコードの時刻（最初のもの） | `timestamp`と同じ |
| `lsn_bracket`      | **推定値。** LSNの前で最も近いUSNレコードの時刻（下限） | LSNの後で最も近いUSNレコードの時刻（上限） |
| `none`             | null                                                     | null                         |

`lsn_bracket`の`timestamp`に下限を入れるのは、イベントがその原因となった確定事象より前に並ばないためである（ADR-0052）。前後のどちらかにUSNレコードが無い場合は`none`とする。

**括りの幅が1時間を超える場合は推定しない（`none`）。** USNレコードの間隔が開いた所（電源が切られていた期間等）では幅が数か月に達し、下限を入れると時系列で実際より大きく前に並ぶためである（実測: Windows 7のサンプルで最大約127日。中央値0.016秒、99パーセンタイル51秒）。前後のUSNレコードの時刻は`details`の`bracket_min`・`bracket_max`に残す（ADR-0054）。

**USNレコードの時刻がLSN順に減少する区間では推定しない（`none`）。** システム時刻を戻された区間であり、推定するとその痕跡を覆い隠すためである。

`$STANDARD_INFORMATION`の時刻値はイベントの時刻として用いない。タイムスタンプの改竄ではその値が改竄後の値となり、トンネリングでは前のファイルの作成時刻となるためである。これらは`attr_*`に残す。

実測（`$LogFile` 67 MB）では、USNレコード19,053件の時刻はLSN順に非減少であった。`LogFileEventsRunner`の66,378行の`timestamp_source`は`lsn_bracket` 56,985行・`usn_record` 9,361行・`none` 32行（すべて`DATA_WRITE`）であった。`lsn_bracket`の幅は中央値0.575秒、90パーセンタイル1.26秒、99パーセンタイル4.18秒、最大13.0秒で、77.2%が1秒未満であった。NTFS Log Trackerがイベントを付けたLSNにある6,316行に限ると中央値0.003秒、90パーセンタイル2.46秒であった。

MCPの既定射影は`timestamp_source`を含み、推定値であることが読み手に必ず見える（`docs/mcp/08-capability-query-profile.md`）。

#### MFTエントリとの相関

`LogFileEventsRunner`は`mft_entry`・`sequence`を、イベントを決めたログレコードについて`logfile_records`と同じ規則で求める（本節「このレコードが関わるファイル」「シーケンス番号の復元」）。`FILE_DELETE`の`sequence`は削除されたファイルのseqである。

| `mft_entry_source` | `mft_entry` | 意味                                                                    |
| ------------------ | ----------- | ----------------------------------------------------------------------- |
| `boot_geometry`    | 整数        | `$Boot`のジオメトリから換算した                                         |
| `index_entry`      | 整数        | インデックスエントリが持つ子ファイルの参照から得た                      |
| `attribute_table`  | 整数        | Open Attribute Tableの所有ファイルの参照から得た                        |
| `base_record`      | 整数        | 書き込み先が拡張レコードであり、その基底レコードの参照から得た（下記）  |
| `unresolved`       | null        | `$Boot`が無い、または対象を判定できない                                 |

**拡張レコードへの書き込みは、基底レコードのファイルのイベントとする。** 属性が1つのFILEレコードに収まらないファイル（断片化した大きなファイル、`$UsnJrnl`等）は、属性の一部を拡張レコードに置く。拡張レコードはFILEヘッダの+0x20に基底レコードの参照（エントリ番号とseq）を持ち、`$FILE_NAME`を持たない。書き込み先のFILEレコードの、同じ世代の写し（本節「eventの語彙」の下の説明）の+0x20が0でなければ、イベントの`mft_entry`・`sequence`はその参照の値とし、`mft_entry_source = base_record`・`sequence_source = file_reference`とする。書き込み先の拡張レコードは`details`の`extension_entry`・`extension_sequence`に残す。名前・パス・`is_dir`は基底レコードのファイルのものとなり、NTFSが自ら書くストリームの判定（本節「属性の作成と削除」）も基底レコードのファイルで行う。写しが無く拡張レコードかどうかを確かめられない書き込みは、書き込み先の`(エントリ, seq)`のままとする。実測では、拡張レコードへの書き込みから作ったイベントは、Windows 10のサンプルで30,527件（大半は断片化した1つのモデルファイルへの`DATA_WRITE`）、Windows 7で268件あり、すべて名前とパスが無かった

ログが記録した時点の占有者と、収集時点の`$MFT`の占有者が異なることがある（**MFTエントリの再利用**。実例: エントリ502は`$LogFile`では`recovery.baklz4`、`$MFT`では`recovery.jsonlz4`）。この差自体が調査対象であるため、Runnerはログが示すエントリとseqをそのまま格納し、現在の`$MFT`と一致するかどうかの判定は読み出し側に委ねる。`sequence`を持つ行は`(mft_entry, sequence)`で`mft_entries`と結合すれば、再利用された別ファイルの行は混ざらない。

`mft_entries.logfile_sequence_number`（`$MFT`各エントリが保持する最終更新LSN）と`lsn`の比較は`$Boot`の有無に依らず可能であり、これは物理位置を介さない直接の相関である。

#### ファイル名

`$FILE_NAME`を運ばないイベント（`DATA_WRITE`・`SI_TIME_UPDATE`等）の`file_name`・`parent_mft_entry`・`parent_sequence`は、そのLSNの時点のファイル（エントリとseq）の名前とし、次の順に最初に得られたものを用いる。DOS名は用いない。

1. ログでそのLSN以前に現れた、そのファイルの名前のうち最新のもの（作成の`0x02`、リネームの`0x05`・`0x06`、インデックスエントリ等で現れたもの）
2. **そのLSNより後で、そのファイルの名前を最初に消す操作が消した名前。** `$FILE_NAME`の`0x06`のundo（リネーム、ハードリンクの削除）と、そのファイルを子とする`$I30`のインデックスエントリを消す`0x0D`・`0x0F`のundo（削除、リネーム）が持つ名前である。消す直前まで在った名前であるため、そのLSNから消す操作までの間にそのファイルの名前を作る操作（`$FILE_NAME`の`0x05`）が無ければ、そのLSNの時点の名前である。ログ全体を先に読んで集めておくため、イベントを組み立てる順序に依らない
3. ログでそのLSNより後に初めて現れた、そのファイルの名前
4. 同じ世代の解放（`0x03`）より前のFILEレコードの写しが持つ名前
5. 収集した`$MFT`のそのエントリの名前。seqが一致し、そのLSNより後にそのファイルの名前を変える操作がログに無い場合に限る

NTFSが自ら書くストリームの判定（本節「属性の作成と削除」）のように、そのLSNで確かな名前を要する用途は、1（最新のものが名前を消す操作でないとき）・2・5だけを用いる。実測では、Windows 10のサンプルの断片化したモデルファイル（ダウンロード中の名前からログの後半でリネームされた）の29,864件のイベントが、2が無いために名前を持たなかった。1〜5のいずれからも名前を得られないイベントは、実測でWindows 10のサンプルが193件、Windows 7のサンプルが132件であり、すべて`DATA_WRITE`である。ログのそのLSNの前にも後にも、そのファイルの名前を示す記録が無い。

#### パスの復元

`LogFileEventsRunner`は、イベントの`$FILE_NAME`が持つ親参照`(parent_mft_entry, parent_sequence)`を、`(エントリ番号, シーケンス番号)`→フルパスの対応表で引いて`path`・`old_path`を確定する。対応表は、収集した`$MFT`を自分で読んで生存ツリーを作り、アーティファクト内の`$J`でUsnJrnl Rewindを行って育てる（本節「UsnJrnl Rewindによるパス復元」）。`$MFT`の読み取りはFILEレコード・fixup・`$FILE_NAME`の名前と親参照（Win32 > POSIX > DOSの順に名前を選ぶ）・使用中フラグ・ディレクトリフラグに限る最小限のものであり、MFTECmdを起動しない。拡張レコードにある`$FILE_NAME`は、拡張レコード自身が持つ基底レコードの参照で基底へ寄せ、基底のseqが一致するものだけを用いる。`$ATTRIBUTE_LIST`は読まない。

`path_source`は`mft`（生存ツリーで解決）・`usn_rewind`・`unresolved`のいずれかである。

#### イベントとログレコードの結び付け

イベントは、それを含むトランザクションのログレコードと`(transaction_id, lsn_first, lsn_last)`で結び付く。**トランザクションIDはトランザクション表のスロットであり再利用される**ため、`transaction_id`だけで結合しない。`logfile_records`側を`lsn BETWEEN lsn_first AND lsn_last`で絞る。

トランザクションは、同じ`transaction_id`を持つレコードのうち、直前の終端（`0x1B` `ForgetTransaction`）の後から次の終端までとする。

`logfile_records`はイベントを組み立てる中間生成物ではなく、利用者が読む並行した視点である。両Capabilityはそれぞれ`$LogFile`から組み立てるため、イベントの判定規則を変えて`logfile_transactions`だけを再解析しても、両者が食い違うことはない。

#### actionの導出

`LogFileEventsRunner`は`event`から本節「eventの語彙」の表で`action`を導出する。

### volume_info

Windows専用。`$Boot`（NTFSブートセクタのBPB）を1アーティファクトあたり1行の参照テーブルとして保持する。時刻を持たないため`timestamp`および`action`は持たない。

| カラム名              | 型      | 対応CSVフィールド             | 備考                                                                                     |
| --------------------- | ------- | ----------------------------- | ---------------------------------------------------------------------------------------- |
| `file_system`         | TEXT    | `Signature`                   | OEM ID。NTFSでは`NTFS    `（末尾空白込み）                                               |
| `bytes_per_sector`    | INTEGER | `BytesPerSector`              | MFTエントリ番号の換算に必要                                                              |
| `sectors_per_cluster` | INTEGER | `SectorsPerCluster`           | 同上                                                                                     |
| `cluster_size`        | INTEGER | `ClusterSize`                 | 同上。`bytes_per_sector × sectors_per_cluster`                                           |
| `mft_entry_size`      | INTEGER | `MftEntrySize`                | 同上。負値は`2^(-値)`バイトを意味する（下記）                                            |
| `index_entry_size`    | INTEGER | `IndexEntrySize`              | 同上の規則が適用される                                                                   |
| `total_sectors`       | INTEGER | `TotalSectors`                | ボリュームサイズ = `total_sectors × bytes_per_sector`                                    |
| `mft_cluster`         | INTEGER | `MftClusterBlockNumber`       | `$MFT`の開始LCN                                                                          |
| `mft_mirror_cluster`  | INTEGER | `MftMirrClusterBlockNumber`   | `$MFTMirr`の開始LCN                                                                      |
| `volume_serial`       | TEXT    | `VolumeSerialNumberRaw`       | 64ビットシリアルの16進表記                                                               |
| `volume_serial_32`    | TEXT    | `VolumeSerialNumber32Reverse` | 空白を除いた8桁16進。他アーティファクトとの突合キー（下記）                              |
| `details`             | TEXT    | —                             | 共通仕様に従う。格納する元フィールド: `EntryPoint`, `SectorSignature`, `ReservedSectors` |

`UNIQUE(_host_id, _artifact_id, _source)`。1アーティファクト = 1ボリュームであり、行は常に1件である。

`mft_entry_size`・`index_entry_size`はBPB上は符号付き1バイトで、**正ならクラスタ数、負なら`2^(-値)`バイト**を表すNTFSの仕様がある。Runnerはこれを解決した実バイト数を格納する（サンプルでは`mft_entry_size = 1024`、`index_entry_size = 4096`）。

#### 他アーティファクトとの突合

`volume_serial_32`はLNK・Prefetch・ジャンプリストが記録する32ビットボリュームシリアルと同一の値であり、**その記録が本当に収集済みのボリュームの話かを判定できる**。実測（同一ホスト）を次に示す。

| Capability           | 一致      | 他ボリュームを指す記録                                  |
| -------------------- | --------- | ------------------------------------------------------- |
| `lnk_access`         | 4 / 4     | —                                                       |
| `prefetch_execution` | 549 / 549 | `2A59F263` / `B6F1C893` / `8612E502`を併記する記録が5件 |

Prefetchの突合は`volumes`の**全要素**に対して行う。先頭要素だけを見ると一致は545件となり、残る4件を「未収集ボリューム上の実行」と誤判定する（ADR-0018）。

一致しない記録は、収集していないボリューム（外付けメディア・別パーティション）上のファイルを指す。この区別がないと「`mft_entries`に存在しない実行ファイル」を痕跡消去と誤認しうる。

この突合は**MCPクエリ時に行う**。LNK等のRunnerは`ntfs_metadata_dir`アーティファクトへ到達できず、取り込み時には解決できないためである（8章のタスク独立性）。

Prefetchの`files_loaded`・`directories`のパスは`\VOLUME{01dcea16f3c49a73-cef3d9c2}\WINDOWS\...`という形式でボリュームデバイス名が前置される。`mft_entries.path`と突合するには接頭辞の除去が必要であり、除去先のボリュームを確定するのが`volume_serial_32`である。

#### 解析順序を要求しない

`volume_info`は他Capabilityの**前提ではなく出力**である。`logfile_transactions`は`mft_entry`の換算に必要なジオメトリを、`volume_info`のレコードではなく**アーティファクト内の`$Boot`から自分で読む**。

タスクの単位は`host × artifact × capability × runner`でありタスク間に順序関係を持たない（7章）。`volume_info`を前提にすると解析順序の制御が必要になり、差分実行・強制再解析の単位も崩れる。`$Boot`は8 KBでBPBの読み取りは固定オフセットの数十バイトであるため、Runner間で重複して読んでも実測可能なコストにならない。これは`mft_entries`がUsnJrnl Rewindのために`$J`を自分で読むのと同じ構造である。

### ntfs_security_descriptors

Windows専用。`$Secure:$SDS`のセキュリティ記述子を、`SecurityId`をキーとする参照テーブルとして1記述子1行で保持する。時刻を持たないため`timestamp`および`action`は持たない。個々のACEは`ntfs_security_aces`に置く（ADR-0061）。

担当するRunnerは`SdsDescriptorRunner`であり、`$SDS`を自分で読む（本節「$SDSの読み取り」）。

| カラム名         | 型      | 備考                                                                                   |
| ---------------- | ------- | -------------------------------------------------------------------------------------- |
| `security_id`    | INTEGER | `mft_entries`・`usn_journal`・`logfile_transactions`の`security_id`との相関キー         |
| `owner_sid`      | TEXT    | null許容（記述子が所有者を持たない）。SIDの表記は本節「SIDの表記」                      |
| `group_sid`      | TEXT    | null許容                                                                               |
| `control_flags`  | TEXT    | 記述子のControl。`DaclPresent\|SelfRelative`のような名前の連結（本節「語彙」）       |
| `dacl_ace_count` | INTEGER | DACLのACE数。DACLが無い場合はnull（下記）                                               |
| `dacl_ace_types` | TEXT    | DACLが含むACEの種類の集合。`AccessAllowed\|AccessDenied`のような連結。ACEが無ければnull |
| `sacl_ace_count` | INTEGER | SACLのACE数。SACLが無い場合はnull                                                       |
| `sacl_ace_types` | TEXT    | SACLが含むACEの種類の集合。ACEが無ければnull                                            |
| `details`        | TEXT    | 共通仕様に従う。格納する元フィールド: `hash`（記述子のハッシュ。8桁の16進）、`offset`（`$SDS`内の位置）、ミラーから読んだ場合だけ`mirror: true` |

`UNIQUE(_host_id, _artifact_id, _source, security_id)`。

DACLが無い（`DaclPresent`が無い、またはDACLの位置が0）記述子は、すべてのアクセスを許す。ACEが0件のDACLは、すべてのアクセスを拒む。この2つを取り違えないよう、DACLが無い場合の`dacl_ace_count`は0ではなくnullとする。SACLも同じ規則とする。

行数はボリューム上の一意なセキュリティ記述子の数に等しい（実測: Windows 10のサンプルで6,942件、Windows 7で544件）。`mft_entries`と`security_id`で結合すると、そのファイルの所有者が分かる。

### ntfs_security_aces

Windows専用。`$SDS`のセキュリティ記述子が持つACE（DACLとSACLの各エントリ）を1件1行で保持する。時刻を持たない参照テーブルであり、`timestamp`および`action`は持たない。担当するRunnerは`SdsAceRunner`であり、`ntfs_security_descriptors`の`SdsDescriptorRunner`と同じ読み取り処理で`$SDS`を自分で読む。

ACEを`ntfs_security_descriptors`の子テーブル（パターンB）にしないのは、パターンBが「親1：時刻を持つ子N」を表すためである。MCPは子1行を結果の1行とするため、記述子についての問い（所有者ごとの集計等）がACEの数だけ重なって返る。JSON列にもしない。MCPの`where`はJSONカラムの演算子をすべて拒否するため、「このSIDに書き込み権限を与えているACE」を問えなくなる（ADR-0061）。

| カラム名        | 型      | 備考                                                                                              |
| --------------- | ------- | ------------------------------------------------------------------------------------------------- |
| `security_id`   | INTEGER | `ntfs_security_descriptors`との結合キー                                                                        |
| `acl`           | TEXT    | `DACL`・`SACL`                                                                                     |
| `ace_index`     | INTEGER | ACL内の順番（0から）。DACLは先頭から順に評価されるため、順番は意味を持つ                           |
| `ace_type`      | TEXT    | ACEの種類（本節「語彙」）                                                                           |
| `ace_flags`     | TEXT    | ACEのフラグの名前の連結（本節「語彙」）。フラグが無ければnull                                       |
| `access_mask`   | INTEGER | アクセスマスクの生値                                                                                |
| `access_rights` | TEXT    | アクセスマスクの各ビットの名前の連結（本節「語彙」）。マスクが0ならnull                              |
| `sid`           | TEXT    | ACEのSID。SIDの表記は本節「SIDの表記」                                                              |
| `details`       | TEXT    | 共通仕様に従う。オブジェクトACEの`object_type`・`inherited_object_type`（GUIDの文字列）、SIDの後ろに続くバイト列（コールバックACEの条件式、リソース属性等）の`application_data`（16進）。無いキーは作らない |

`UNIQUE(_host_id, _artifact_id, _source, security_id, acl, ace_index)`。

1ファイルのACLは、`mft_entries.security_id`で`ntfs_security_aces`を引けば得られる。継承されたACEも、継承済みのフラグ（`Inherited`）付きでそのファイルの記述子に書かれているため、親ディレクトリをたどる必要はない。ACLが表すのは権限の宣言であり、実際にアクセスできたかは、SIDが属するグループや特権など記述子の外の情報にもよる。SIDをアカウント名へ解決することは本Capabilityの範囲外とする。

行数は実測でWindows 10のサンプルが54,942件、Windows 7が2,972件であり、1記述子のACEは最大で73件であった。

#### 語彙

`ntfs_security_descriptors`と`ntfs_security_aces`の名前は次の表に従う（[MS-DTYP] 2.4.4〜2.4.6）。複数の値は`|`でビットの小さい順（ACEの種類は値の小さい順）に連結する。表に無い値は、ACEの種類なら`0x16`のような16進とする。フラグ・Control・マスクの表に無いビットは、残りのビットをまとめて値の幅の桁数の16進（ACEのフラグは`0x20`、マスクは`0x00000200`のよう）にし、末尾に連結する。

| 対象                                    | 値と名前                                                                                                                                                                                                                                                                                                                                                                                       |
| --------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| ACEの種類                               | 0x00 `AccessAllowed`・0x01 `AccessDenied`・0x02 `SystemAudit`・0x03 `SystemAlarm`・0x04 `AccessAllowedCompound`・0x05 `AccessAllowedObject`・0x06 `AccessDeniedObject`・0x07 `SystemAuditObject`・0x08 `SystemAlarmObject`・0x09 `AccessAllowedCallback`・0x0A `AccessDeniedCallback`・0x0B `AccessAllowedCallbackObject`・0x0C `AccessDeniedCallbackObject`・0x0D `SystemAuditCallback`・0x0E `SystemAlarmCallback`・0x0F `SystemAuditCallbackObject`・0x10 `SystemAlarmCallbackObject`・0x11 `SystemMandatoryLabel`・0x12 `SystemResourceAttribute`・0x13 `SystemScopedPolicyId`・0x14 `SystemProcessTrustLabel`・0x15 `SystemAccessFilter` |
| ACEのフラグ                             | 0x01 `ObjectInherit`・0x02 `ContainerInherit`・0x04 `NoPropagateInherit`・0x08 `InheritOnly`・0x10 `Inherited`・0x40 `SuccessfulAccess`・0x80 `FailedAccess`                                                                                                                                                                                                                                       |
| 記述子のControl                         | 0x0001 `OwnerDefaulted`・0x0002 `GroupDefaulted`・0x0004 `DaclPresent`・0x0008 `DaclDefaulted`・0x0010 `SaclPresent`・0x0020 `SaclDefaulted`・0x0040 `DaclTrusted`・0x0080 `ServerSecurity`・0x0100 `DaclComputedInheritanceRequired`・0x0200 `SaclComputedInheritanceRequired`・0x0400 `DaclAutoInherited`・0x0800 `SaclAutoInherited`・0x1000 `DaclProtected`・0x2000 `SaclProtected`・0x4000 `RmControlValid`・0x8000 `SelfRelative` |
| アクセスマスク                          | 0x00000001 `ReadData`・0x00000002 `WriteData`・0x00000004 `AppendData`・0x00000008 `ReadEa`・0x00000010 `WriteEa`・0x00000020 `Execute`・0x00000040 `DeleteChild`・0x00000080 `ReadAttributes`・0x00000100 `WriteAttributes`・0x00010000 `Delete`・0x00020000 `ReadControl`・0x00040000 `WriteDac`・0x00080000 `WriteOwner`・0x00100000 `Synchronize`・0x01000000 `AccessSystemSecurity`・0x02000000 `MaximumAllowed`・0x10000000 `GenericAll`・0x20000000 `GenericExecute`・0x40000000 `GenericWrite`・0x80000000 `GenericRead` |
| アクセスマスク（`SystemMandatoryLabel`） | 0x1 `NoWriteUp`・0x2 `NoReadUp`・0x4 `NoExecuteUp`                                                                                                                                                                                                                                                                                                                                                |

アクセスマスクの名前はファイルの権限名とする。ディレクトリでは同じビットが別の意味になる（`ReadData`は一覧、`WriteData`はファイルの追加、`AppendData`はサブディレクトリの追加、`Execute`は走査）が、記述子はファイルとディレクトリで共有されうるため名前は分けない。`FullControl`（0x001F01FF）のような複合名は使わず、常にビットへ分解する。`access_rights`の`contains`で`WriteData`を探したときに、フルコントロールのACEが漏れないようにするためである。複合値での絞り込みは`access_mask`で行う。

#### SIDの表記

SIDは`S-1-5-32-544`の形の文字列とする。識別子機関（6バイト）が2^32未満なら10進、以上なら`0x`付きの12桁の16進とする（[MS-DTYP] 2.4.2.1）。整合性レベルを表す`SystemMandatoryLabel`のSIDは`S-1-16-12288`（High）のようになる。

#### $SDSの読み取り

`SdsDescriptorRunner`・`SdsAceRunner`は外部ツールを使わず`$SDS`をプロセス内で読む。2つのRunnerは同じ読み取り処理を共有するが、それぞれが`$SDS`を自分で読み、互いの出力を入力にしない（本節「解析順序を要求しない」）。

- `$SDS`は256 KiB（0x40000）ごとの区画が、主と、その直後のミラーとで対になって並ぶ。各エントリは20バイトのヘッダ（ハッシュ・`SecurityId`・`$SDS`内の位置・長さ）とself-relative形式の記述子からなり、16バイト境界に置かれ、区画をまたがない
- **16バイト境界ごとに、ヘッダの位置が自分の位置を指すものをエントリとする。** 主の区画ではヘッダの位置そのもの、ミラーの区画では0x40000後ろである。長さが記述子のヘッダ（20バイト）を収められないもの、ファイルの終わりを越えるものはエントリとしない
- **記述子が読めることを確かめる。** ハッシュ（記述子の4バイトごとに、値を3ビット左へ回転してから加える）がヘッダと一致し、版が1で、所有者・グループ・SACL・DACLの位置とACLの中のACEが記述子の長さに収まるものを読めたとする
- **同じ位置のエントリは1行とする。** 主を用い、主が読めない場合だけミラーを用いる（`details.mirror`）。両方読めないものは数え、`W_SDS_DESCRIPTORS_UNREADABLE`（14章）に記録して続行する。異なる位置に同じ`SecurityId`があれば両方を出し、既存の`W_STORE_DUPLICATE_RECORDS`で表面化させる
- 実測（Windows 10・Windows 7のサンプル）では、全エントリのハッシュが一致し、ミラーはすべて主と同じであった

`$SDS`はファイルとして事例に残り、他のツールでも読める構造であるため、raw出力は持たない（8章「外部プロセスを持たないRunnerのraw出力規約」）。

---

## 10.7 WMI系

### wmi_subscriptions

CIMリポジトリ（`wmi_repository_dir`、3.1.4節）から、WMI永続化イベントサブスクリプションを構成するオブジェクトを取り出す。パターンA（フラット`records`）とし、**1インスタンス = 1レコード**とする。1エントリが複数時刻のイベントを持つ構造ではないためである。

`DissectCimRunner`は全名前空間を走査し、次の3種のクラスをレコード化する。

| `record_type` | 対象クラス                                               | 意味                         |
| ------------- | -------------------------------------------------------- | ---------------------------- |
| `binding`     | `__FilterToConsumerBinding`                              | filterとconsumerを結び付ける |
| `filter`      | `__EventFilter`                                          | 発火条件を表すWQLクエリ      |
| `consumer`    | `ActiveScriptEventConsumer` / `CommandLineEventConsumer` | 発火時に実行される内容       |

consumerは**コードを実行する2クラスのみ**を対象とする。`NTEventLogEventConsumer`・`SMTPEventConsumer`・`LogFileEventConsumer`は書き出すだけであり、実行の証跡にならない（12章）。

**bindingから到達できないfilter / consumerも必ず出力する。** bindingのみを出力すると、片側だけが残った永続化の残骸（削除途中・作成失敗）が見えなくなる。攻撃者が痕跡を消しかけた状態や、作成に失敗した状態はいずれもこの形で残るため、証跡として落とさない。

### カラム定義(wmi_subscriptions)

| カラム名                | 型      | 備考                                                                   |
| ----------------------- | ------- | ---------------------------------------------------------------------- |
| `timestamp`             | TEXT    | ISO 8601 UTC。`ClassInstance.ts1`由来。null許容（観測不能）            |
| `timestamp_unix_ms`     | INTEGER | `timestamp`から導出したepoch milliseconds。null許容                    |
| `record_type`           | TEXT    | `binding` / `filter` / `consumer`                                      |
| `namespace`             | TEXT    | 例: `root\subscription`                                                |
| `class_name`            | TEXT    | インスタンスのCIMクラス名（上表の対象クラス）                          |
| `instance_key`          | TEXT    | インスタンス識別子。本節「`instance_key`と`key_status`」を参照         |
| `key_status`            | TEXT    | `instance_key`の由来。`resolved` / `absent` / `unresolved`             |
| `filter_name`           | TEXT    | null許容。`filter`は自身の`Name`、`binding`は参照先から解決した名前    |
| `filter_query`          | TEXT    | null許容。WQL。`record_type=filter`のみ                                |
| `consumer_name`         | TEXT    | null許容。`consumer`は自身の`Name`、`binding`は参照先から解決した名前  |
| `command_line_template` | TEXT    | null許容。`CommandLineEventConsumer`のみ                               |
| `script_text`           | TEXT    | null許容。`ActiveScriptEventConsumer`のみ                              |
| `creator_sid`           | TEXT    | null許容。`CreatorSID`のバイト列を`S-1-5-...`表記へ解決した値          |
| `is_bound`              | INTEGER | binding経由で対向を解決できたか（0/1）。`record_type=binding`では常に1 |
| `details`               | TEXT    | 共通仕様に従う。格納する元フィールドは下表                             |

`action`は**全レコードでnull**とする。サブスクリプションは持続する状態であってタイムラインイベントではなく、`ts1`/`ts2`のいずれも作成イベントであると断定できない（本節「時刻の扱い」）。

`command_line_template`と`script_text`を1カラムへ統合しない。consumer種別ごとに別の実行機構であり、`script_text IS NOT NULL`での絞り込み自体が調査上の意味を持つためである。

### `details`に格納する元フィールド(wmi_subscriptions)

| フィールド                | 内容                                                               |
| ------------------------- | ------------------------------------------------------------------ |
| `ts1_raw` / `ts2_raw`     | `ts1` / `ts2`のFILETIME生値                                        |
| `ts2`                     | `ts2`をISO 8601 UTCへ正規化した値                                  |
| `instance_key_properties` | `instance_key`を構成するキープロパティのdict                       |
| `Filter` / `Consumer`     | bindingの参照文字列そのもの（名前空間付きのオブジェクトパス）      |
| 上記以外の全プロパティ    | 正規化カラムへ昇格しなかったプロパティをツールのフィールド名のまま |

`FilterQueryLanguage`・`ExecutablePath`・`WorkingDirectory`・`ScriptFileName`・`ScriptingEngine`・`MachineName`・`MaximumQueueSize`は最後の規則により`details`へ入る。カラムへ昇格したプロパティ（`Name`・`Query`・`CommandLineTemplate`・`ScriptText`・`CreatorSID`）は`details`へ重複させない。

bindingの`Filter` / `Consumer`は例外的に`details`へも残す。カラム側は参照先の名前だけを保持するのに対し、生の参照文字列は参照先の名前空間を含んでおり、別名前空間を指すbindingを見分けられるのはこちらだけであるためである。

### 時刻の扱い(wmi_subscriptions)

**`ts1` / `ts2`の意味は公式仕様に存在しない。** 作成時刻・更新時刻と推測されているが未確定である。`timestamp`へは`ts1`を暫定的に載せ、**両方の生値を必ず`details`に残す**。解釈が後から変わっても再パースなしに読み替えられるようにするためであり、証拠不変性の観点でも生値を捨てない。

FILETIMEが0のインスタンスは「書かれていない」を意味するため、`timestamp`・`timestamp_unix_ms`をnullとする。1601-01-01を時刻として記録しない。

### binding解決と`is_bound`

bindingの`Filter` / `Consumer`プロパティはオブジェクトパス文字列であり、`__EventFilter.Name="X"`と`\.\root\subscription:__EventFilter.Name="X"`の両形式がありうる。Runnerは最初の`=`以降を取り出し、両端の`"`を剥がして`\"`をアンエスケープする。クラス名は`=`より前の部分から末尾のキープロパティ名と名前空間プレフィックスを除いて得る。

`is_bound`は「サブスクリプションの連鎖が途切れていないか」を表す。

- `binding`: 常に1
- `filter` / `consumer`: 自身を参照するbindingが存在し、**そのbindingの対向側が壊れていない**場合に1

ここでの「壊れている」は、対向の参照が**取り込み対象クラス**（本節冒頭の表）を指しているにもかかわらず、その名前のインスタンスがリポジトリ内に存在しない状態のみを指す。対向が取り込み対象外のconsumerクラス（`NTEventLogEventConsumer`等）である場合は「対象外」であって「欠落」ではないため、連鎖は途切れていないものとして`is_bound=1`とする。

対向の状態まで見るのは、片側を失ったbindingが残っているときに、生き残った側を「正常に稼働している永続化」と読ませないためである。逆に取り込み対象外を欠落と同一視すると、標準のWindowsが必ず持つ`SCM Event Log Filter`が`is_bound=0`となり、「片側を失った永続化」の指標として使えなくなる（参照Windows 10イメージで実測）。

bindingが1件も参照していない孤立したfilter / consumerも`is_bound=0`となるが、これは`W_WMI_BINDING_UNRESOLVED`の対象にはならない。参照している側が存在しない以上、参照の解決に失敗したわけではないためである（14.2節）。

`UNIQUE(_host_id, _artifact_id, _source, namespace, class_name, instance_key)`。

`instance_key`を識別子に用いるのは、`__FilterToConsumerBinding`が`Name`プロパティを持たないためである。名前ベースのキーにするとbinding行のキーがNULLを含み、SQLiteがUNIQUEインデックス内のNULLを互いに異なる値として扱う結果、**重複検知が機能しなくなる**（3.2節・8章に同種の議論がある）。`instance_key`は全インスタンスで観測でき、次節の規則によりnullにも定数にもならないため、値の捏造なしにnon-nullを保てる。

### `instance_key`と`key_status`

`instance_key`と`key_status`は`wmi_subscriptions`・`ccm_recently_used_apps`の両テーブルで同一の規則に従う。いずれもnon-nullであり、`key_status`は`instance_key`をどう得たかを表す。

| `key_status` | `instance_key`の値              | 意味                                             |
| ------------ | ------------------------------- | ------------------------------------------------ |
| `resolved`   | `key1=value1;key2=value2`       | キープロパティを読めた                           |
| `absent`     | `default`                       | クラスがキープロパティを定義していない           |
| `unresolved` | `unresolved:<sha256の16進64桁>` | キープロパティを復号できず、暫定識別子で代替した |

**キー復号に失敗したインスタンスを`default`へ縮退させない。** `default`は定数であり、UNIQUEキーが`instance_key`を含む以上、同一名前空間で復号に失敗した2件目のインスタンスが1件目の行を上書きし、別の証拠が1エンティティへ融合する。暫定識別子はそのインスタンスがOBJECTS.DATA上に保持しているレコード本体のSHA-256であり、キー復号より前に読める値であるため、キーを失った状況でも得られ、再実行しても同じ値になる。同じ暫定識別子を持つ2件はストア上のバイト列が完全に一致しており、リポジトリ内の他の情報でも区別できない（ADR-0020）。

`unresolved:`の`:`は`key1=value1;key2=value2`表記に現れないため、両者の値空間は混ざらない。`resolved`の場合のみ`details.instance_key_properties`がキープロパティのdictを保持し、それ以外では空dictとなる。

復号できなかったインスタンスが1件でもあれば、実行単位で集約した`W_WMI_INSTANCE_KEY_UNRESOLVED`を記録する（14.2節）。

### ccm_recently_used_apps

同じCIMリポジトリ（`wmi_repository_dir`、3.1.4節）から、Configuration Manager（SCCM / MECM）クライアントのソフトウェアメータリングが記録した`CCM_RecentlyUsedApps`インスタンスを取り出す。パターンA（フラット`records`）とし、**1インスタンス = 1レコード**とする。

`wmi_subscriptions`と同一のアーティファクトを入力としながら別Capabilityとするのは、両者が別種の証跡だからである。サブスクリプションは持続する状態であり`action`を持たないのに対し、本Capabilityは実行イベント（`action`は`EXECUTE`固定）であり、カラム集合も重複しない。1テーブルへ畳むと、どちらの行でも常に他方のカラムがNULLになる。

`CcmRecentlyUsedAppsRunner`は`DissectCimRunner`と同じく全名前空間を走査し、`CCM_RecentlyUsedApps`のインスタンスのみをレコード化する。実装上の既知の所在は`root\ccm\SoftwareMeteringAgent`だが名前空間を決め打ちせず、観測した名前空間を`namespace`カラムへ残す。クライアントのバージョン差で所在が変わった場合に、取りこぼしではなく格納値の違いとして現れるようにするためである。

Configuration Managerクライアントを導入していないホストではクラス自体が存在せず、**0件で`completed`となるのが正常系**である。これをwarningとしないのは、大半のホストで発火する警告がシグナルとして機能しないためである（14.2節、`W_WMI_BINDING_UNRESOLVED`と同じ判断）。

### カラム定義(ccm_recently_used_apps)

| カラム名             | 型      | 対応プロパティ                    | 備考                                                           |
| -------------------- | ------- | --------------------------------- | -------------------------------------------------------------- |
| `timestamp`          | TEXT    | `LastUsedTime`                    | ISO 8601 UTC。null許容（観測不能）                             |
| `timestamp_unix_ms`  | INTEGER |                                   | `timestamp`から導出したepoch milliseconds。null許容            |
| `namespace`          | TEXT    |                                   | 例: `root\ccm\SoftwareMeteringAgent`                           |
| `instance_key`       | TEXT    |                                   | インスタンス識別子。本節「`instance_key`と`key_status`」を参照 |
| `key_status`         | TEXT    |                                   | `instance_key`の由来。`resolved` / `absent` / `unresolved`     |
| `path`               | TEXT    | `FolderPath` + `ExplorerFileName` | null許容。導出規則は本節「`path`の導出」                       |
| `folder_path`        | TEXT    | `FolderPath`                      | null許容（観測不能）                                           |
| `file_name`          | TEXT    | `ExplorerFileName`                | null許容（観測不能）                                           |
| `original_file_name` | TEXT    | `OriginalFileName`                | null許容（観測不能）                                           |
| `last_user_name`     | TEXT    | `LastUserName`                    | null許容。`DOMAIN\user`形式                                    |
| `launch_count`       | INTEGER | `LaunchCount`                     | null許容（観測不能）                                           |
| `size`               | INTEGER | `FileSize`                        | null許容（観測不能）                                           |
| `file_version`       | TEXT    | `FileVersion`                     | null許容（観測不能）                                           |
| `product_name`       | TEXT    | `ProductName`                     | null許容（観測不能）                                           |
| `product_version`    | TEXT    | `ProductVersion`                  | null許容（観測不能）                                           |
| `company_name`       | TEXT    | `CompanyName`                     | null許容（観測不能）                                           |
| `file_description`   | TEXT    | `FileDescription`                 | null許容（観測不能）                                           |
| `details`            | TEXT    |                                   | 共通仕様に従う。格納する元フィールドは下表                     |

`LaunchCount`が累計値である一方、`LastUsedTime`と`LastUserName`は**最後の1回だけ**を表す。この非対称を隠さないため、ユーザ名のカラムは`user_name`ではなく`last_user_name`とする。`event_timeline`の`subject_user`を用いないのは、あちらが1イベントの操作主体を表す正規化ディメンションであるのに対し、こちらは累計レコードの属性であり、同じ軸として集計すると意味が変わるためである。

### `path`の導出(ccm_recently_used_apps)

`FolderPath`末尾の`\`を1つだけ取り除き、`\`と`ExplorerFileName`を連結する。**両者のいずれかが欠けている場合は`null`とする**（片側だけからパスを組み立てない）。生値は`folder_path`・`file_name`へそのまま残す。

導出カラムを設けるのは、`amcache_file_entries`の`full_path`・`prefetch_execution`の`detected_full_path`とフルパスで突合できるようにするためである。`GROUP BY`は格納値でグループを作るため、読み出し側での連結では代替できない（共通規約「IPアドレス値の正規化」と同じ理由）。

### `details`に格納する元フィールド(ccm_recently_used_apps)

| フィールド                | 内容                                                                                                                                                                                                                               |
| ------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `LastUsedTime`            | CIM datetime文字列の生値。`timestamp`がnullでも解釈をやり直せるようにする                                                                                                                                                          |
| `ts1_raw` / `ts2_raw`     | インスタンスの`ts1` / `ts2`のFILETIME生値                                                                                                                                                                                          |
| `ts1` / `ts2`             | `ts1` / `ts2`をISO 8601 UTCへ正規化した値。本Capabilityの`timestamp`は`LastUsedTime`由来のため、いずれもカラムへは昇格しない                                                                                                       |
| `instance_key_properties` | `instance_key`を構成するキープロパティのdict                                                                                                                                                                                       |
| 上記以外の全プロパティ    | 正規化カラムへ昇格しなかったプロパティをツールのフィールド名のまま（`ProductCode`・`ProductLanguage`・`AdditionalProductCodes`・`msiVersion`・`msiDisplayName`・`msiPublisher`・`SoftwarePropertiesHash`・`FilePropertiesHash`等） |

カラムへ昇格したプロパティは`details`へ重複させない。`LastUsedTime`のみ例外とするのは、カラム側がUTC正規化後の値を持つのに対し、生値だけが元のオフセット表記を保持するためである。

### 時刻の扱い(ccm_recently_used_apps)

`LastUsedTime`はCIM datetime形式の文字列（`yyyymmddHHMMSS.ffffff±UUU`、`UUU`はUTCからのオフセット分数）である。`dissect.cim`は`datetime`型プロパティを文字列のまま返すため、Runnerが末尾のオフセットを解釈してUTCへ正規化する（共通規約「入力オフセットを優先してUTCへ正規化する」）。

UTCへ解決できない値は`timestamp`・`timestamp_unix_ms`をnullとする。理由によってwarningの有無が異なる。

| 状態                                                                    | `timestamp` | `W_WMI_TIMESTAMP_UNPARSED` |
| ----------------------------------------------------------------------- | ----------- | -------------------------- |
| プロパティ自体が未初期化                                                | null        | 記録しない                 |
| 全ゼロ（`00000000000000.000000+000`）                                   | null        | 記録しない                 |
| オフセット部が数値でない（CIM datetimeは未指定フィールドを`*`で埋める） | null        | 記録する                   |
| 日付・時刻部が数値でない、または実在しない日時を表す                    | null        | 記録する                   |

未初期化と全ゼロを警告しないのは、いずれも「書かれていない」を意味し、`wmi_subscriptions`がFILETIME 0を無警告でnullとするのと同じ状態だからである。1601年でも1970年でもない。警告するのは「値は書かれているが読めない」場合に限る。

いずれの場合も生値は`details.LastUsedTime`に残す。読めない値を`E_PARSE_DATETIME_TZ_UNKNOWN`で失敗させない理由はADR-0011に記す。

`UNIQUE(_host_id, _artifact_id, _source, namespace, instance_key)`。

`instance_key`を識別子に用いる理由は`wmi_subscriptions`と同じで、クラスのキープロパティ構成に依存せず、かつ全インスタンスでnon-nullを保てるためである。`class_name`をキーへ含めないのは、本Capabilityが単一クラスのみを対象とし、常に同じ値を取るためである。

## 10.8 SRUM系

System Resource Usage Monitor（SRUM）が`C:\Windows\System32\sru\SRUDB.dat`（ESEデータベース）に残すアプリ・ユーザーごとの資源使用の記録を、テーブルの列のまま格納する。`filetime_columns`を宣言したテーブル（`TimeStamp`のほかに時刻を持つ）のCapabilityはパターンB、他はパターンAである（下記「時刻を2つ以上持つ記録」、ADR-0073）。`atoami/runners/srum/srum.py`の`SrumRunner`がパターンAの、`SrumChildTableRunner`（`ChildTableRunner`）がパターンBのCapabilityを担う。外部ツールは使わず、`dissect.database.ese`で読む（ADR-0071）。

### テーブルカタログ

SRUM系Capabilityの集合と各テーブルの列は、`atoami/runners/srum/catalog.yaml`（手で書く）が正本である。SRUMはデータを提供するプロバイダごとに、プロバイダのGUIDを名前とするテーブルを1つ持つ。プロバイダの名前は`SOFTWARE\Microsoft\Windows NT\CurrentVersion\SRUM\Extensions\{GUID}`の既定値である。カタログの列は、Windows 10（2026-08）とWindows 11（ビルド26200、2026-10）の2つの標本が持つ列の和である。

| テーブル（ESE）                                | プロバイダ                                   | Capability                    | FILETIMEの列                    |
| ---------------------------------------------- | -------------------------------------------- | ----------------------------- | ------------------------------- |
| `{D10CA2FE-6FCF-4F6D-848E-B2E99266FA89}`       | Application Resource Usage Provider          | `srum_app_resource_usage`     | —                               |
| `{973F5D5C-1D90-4944-BE8E-24B94231A174}`       | Windows Network Data Usage Monitor           | `srum_network_usage`          | —                               |
| `{DD6636C4-8929-4683-974E-22C046A43763}`       | Windows Network Connectivity Usage Monitor   | `srum_network_connectivity`   | `ConnectStartTime`              |
| `{5C8CF1C7-7257-4F13-B223-970EF5939312}`       | App Timeline Provider                        | `srum_app_timeline`           | `EndTime`                       |
| `{D10CA2FE-6FCF-4F6D-848E-B2E99266FA86}`       | WPN SRUM Provider                            | `srum_push_notifications`     | —                               |
| `{7ACBBAA3-D029-4BE4-9A7A-0885927F1D8F}`       | vfuprov                                      | `srum_vfu`                    | `StartTime`・`EndTime`          |
| `{FEE4E14F-02A9-4550-B5CE-5FA2DA202E37}`       | Energy Usage Provider                        | `srum_energy_usage`           | `EventTimestamp`                |
| `{FEE4E14F-02A9-4550-B5CE-5FA2DA202E37}LT`     | 同上（長期の集計）                           | `srum_energy_usage_long_term` | —                               |
| `{B6D82AF1-F780-4E17-8077-6CB9AD8A6FC4}`       | Tagged Energy Provider                       | `srum_tagged_energy`          | —                               |
| `{DA73FB89-2BEA-4DDC-86B8-6E048C6DA477}`       | Energy Estimation Provider                   | `srum_energy_estimation`      | —                               |

カタログにないテーブル（`MSys*`・`SruDbIdMapTable`・`SruDbCheckpointTable`以外）は`srum_other_records`へ、`SruDbIdMapTable`は`srum_id_map`へ格納する（下記）。`SruDbCheckpointTable`はSRUM自身の書き込み位置の管理であり、格納しない。

カタログのテーブルのプロバイダはカタログの値であり、SOFTWAREハイブからは引かない。カタログに無いテーブルのプロバイダは、`srum_other_records`の`provider_name`・`provider_dll`に書く（下記）。

カタログの1項目は次のキーを持つ。

| キー               | 必須 | 内容                                                                                                   |
| ------------------ | ---- | ------------------------------------------------------------------------------------------------------ |
| `table`            | ○    | ESEのテーブル名（GUIDの綴りはデータベースのとおり。照合は大文字小文字を区別しない）                     |
| `provider`         | ○    | プロバイダの名前（`SRUM\Extensions`の既定値）。表示と文書のためだけに持つ                              |
| `capability`       | ○    | Capability名（`srum_`で始まる）                                                                        |
| `columns`          | ○    | 列名とESEの型の並び。この順がカラムの順である                                                          |
| `filetime_columns` |      | LongLongの列のうちFILETIMEであるもの。ESEの型からはカウンタと区別できないため宣言する                  |
| `utf16_columns`    |      | `Text`・`LongText`の列のうち、列のコードページがUnicodeでないのに値をUTF-16LEで書いているもの。宣言する |
| `default_fields`   | ○    | MCPの既定射影に共通カラムへ加える列（変換後の名前）                                                    |

Capability名とカタログの一致、変換後のカラム名が衝突しないこと、`default_fields`がカラムに含まれることは静的に検証する（14章）。`vocabulary.py`はMemory系と同じく、カタログのCapability名から`Capability`のメンバーを加える（3.2.1節）。

### 列の変換規則

列名は10.1節「列の変換規則」と同じ規則でsnake_caseにする（`TimeStamp` → `timestamp`、`BytesRecvd` → `bytes_recvd`、`DurationMS` → `duration_ms`、`Energy Data` → `energy_data`）。値はESEの型で変換し、テーブルを見て変えない。

| ESEの型                                                         | カラム                                                              |
| --------------------------------------------------------------- | ------------------------------------------------------------------- |
| `Bit`                                                           | INTEGER（0/1）                                                      |
| `UnsignedByte`・`Short`・`UnsignedShort`・`Long`・`UnsignedLong`・`LongLong`・`Currency` | INTEGER                                     |
| `LongLong`のうち`filetime_columns`に挙げた列                    | TEXT（UTC固定のISO 8601）と`<カラム名>_unix_ms`。0はnull            |
| `DateTime`                                                      | 同上。値はOLEオートメーション日付（1899-12-30からの日数を表す倍精度浮動小数）であり、UTCである |
| `IEEESingle`・`IEEEDouble`                                      | REAL                                                                |
| `Text`・`LongText`                                              | TEXT                                                                |
| `Text`・`LongText`のうち`utf16_columns`に挙げた列              | TEXT。値のバイト列を列のコードページによらずUTF-16LEとして読み、末尾のNULを除く。UTF-16LEとして読めない値はnullとし、バイト列を小文字の16進で`details.undecodable_columns`（列名→値）に入れる |
| `Binary`・`LongBinary`                                          | TEXT（小文字の16進。区切りなし）                                    |
| `GUID`                                                          | TEXT（小文字。括弧なし）                                            |

- `TimeStamp`がUTCであることは、日本時間のWindows 11の標本で、最後の記録の`TimeStamp`（10:48）がファイルの更新時刻（19:48 JST）と一致したことで確かめた
- `utf16_columns`はWindows 11の標本のTagged Energy Providerの`Tag`による。列のコードページはWestern（1252）だが、91件すべてが1文字おきにNULのUTF-16LE（`{00000000-0000-0000-0000-000000000000}:nv`等）だった。値の形から推測して読み替えることはしない
- `UnsignedLongLong`等、符号付き64ビットに収まらない値が現れたら、当該Capabilityは`E_PARSE_FAILED`（列名つき）で失敗する
- 表に無い型の列はカタログに載せられない（静的検証で拒否する）

### 共通カラムと参照の解決

プロバイダのテーブルはすべて`AutoIncId`・`TimeStamp`・`AppId`・`UserId`で始まる。これらは共通カラムとし、`AppId`・`UserId`は`SruDbIdMapTable`で解決した値を別のカラムに並べる。インデックスの値自体も残す。

| カラム名         | 型      | 内容                                                                                                    |
| ---------------- | ------- | ------------------------------------------------------------------------------------------------------- |
| `source_file`    | TEXT    | データベースのパス（アーティファクト内の相対パス。入力がファイルならそのファイル名）                    |
| `timestamp`      | TEXT    | `TimeStamp`。時刻軸（プロバイダが記録を書いた時刻）                                                     |
| `timestamp_unix_ms` | INTEGER | 同上                                                                                                 |
| `auto_inc_id`    | INTEGER | `AutoIncId`                                                                                             |
| `app_id`         | INTEGER | `AppId`                                                                                                 |
| `app_name`       | TEXT    | null許容。`AppId`が指す`IdBlob`の値（下表）                                                             |
| `app_id_type`    | TEXT    | null許容。`AppId`が指す`IdType`（下表の語彙）                                                           |
| `user_id`        | INTEGER | `UserId`                                                                                                |
| `user_sid`       | TEXT    | null許容。`UserId`が指す`IdBlob`が`IdType` 3のとき、そのSID（`S-1-5-18`の形）                           |
| （テーブルの列） |         | カタログの`columns`のうち上記以外。上記「列の変換規則」                                                 |
| `details`        | TEXT    | 共通仕様に従う。下記                                                                                    |

| `IdType` | `app_id_type` | `IdBlob`の値                                                            |
| -------- | ------------- | ----------------------------------------------------------------------- |
| 0        | `application` | UTF-16LE（最初のNULまで）。パス、または`!!csrss.exe!2025/11/01:19:32:5…`の形の文字列 |
| 1        | `service`     | UTF-16LE。サービス名（`Dnscache`等）                                    |
| 2        | `package`     | UTF-16LE。パッケージ名（`Microsoft.AAD.BrokerPlugin_…`等）              |
| 3        | `sid`         | バイナリのSID                                                           |
| その他   | 数値の10進    | `app_name`はnull。`details.unresolved_app_id_blob`に16進で残す          |

- 値は解釈しない。`!!…!日付`の形の文字列やパスを分解しない
- `IdBlob`が空の項目は`app_name`をnullとする。`AppId`・`UserId`に対応する項目が`SruDbIdMapTable`に無い場合は解決のカラムをnullとし、件数をCapabilityごとに`W_SRUM_ID_UNRESOLVED`として記録する
- `UserId`がSID以外を指す場合も`user_sid`はnullとする

`action`は常にnullとする。記録は集計値であり、イベントの種類を示さない。

`UNIQUE(_host_id, _artifact_id, _source, source_file, auto_inc_id)`。

### Wi-Fiのプロファイル名

カタログの列に`L2ProfileId`を持つテーブル（`srum_network_usage`・`srum_network_connectivity`）は、`l2_profile_id`の直後に`l2_profile_ssid`を持つ。`l2_profile_id`の値をホスト共通の値の`wlan_profiles`のキー（`ProfileIndex`）で引いたSSIDである（本章「ホスト共通の値による名前」。ADR-0075）。`l2_profile_id`は変えずに残す。

| カラム名          | 型   | 内容                                                                                                              |
| ----------------- | ---- | ----------------------------------------------------------------------------------------------------------------- |
| `l2_profile_ssid` | TEXT | null許容。`l2_profile_id`が0（プロファイルを持たない有線等の接続）か、キーが無い・食い違いで外れた場合はnull |

- 食い違いで外れたキーに当たった場合は`W_HOST_VALUE_CONFLICT`を記録する
- パターンBの`srum_network_connectivity`では、`l2_profile_id`と同じく親`srum_rows`に置く
- `interface_luid`は数値のまま格納する。上位16ビットはインターフェースの種類（IANAのifType。6が有線、71が無線）だが、値の解釈になるためカラムにしない（12章）

### 時刻を2つ以上持つ記録

`filetime_columns`を宣言したテーブルの記録は、`TimeStamp`とFILETIMEの列の2つ以上の時刻を持つ。これらのCapabilityはパターンB（10章「パターンB」）とし、記録を親`srum_rows`、空でない時刻1つを子`records`1行とする。

| Capability                  | 子になる時刻（`time_kind`）                  |
| --------------------------- | -------------------------------------------- |
| `srum_network_connectivity` | `timestamp`・`connect_start_time`            |
| `srum_app_timeline`         | `timestamp`・`end_time`                      |
| `srum_vfu`                  | `timestamp`・`start_time`・`end_time`        |
| `srum_energy_usage`         | `timestamp`・`event_timestamp`               |

- 親`srum_rows`のカラムは上記の共通カラムとテーブルの列から、`timestamp`とFILETIMEの列（それぞれの`*_unix_ms`を含む）を除いたものである。`UNIQUE(_host_id, _artifact_id, _source, source_file, auto_inc_id)`
- 子は`action`（null）・`timestamp`・`timestamp_unix_ms`・`time_kind`を持つ。`time_kind`は時刻の列の変換後の名前であり、`TimeStamp`の子は`timestamp`である
- 時刻の値の変換は上記「列の変換規則」と同じである。nullの時刻（FILETIMEの0を含む）は子にしない
- 時刻を1つも持たない記録は親だけを格納する（MCPは時刻がnullの1行として返す）
- カタログにない列・テーブルの扱い（下記）は変わらない。カタログにない列にFILETIMEがあっても型からは分からず、子にはならない

### カタログと実際のテーブルの違い

SRUMのテーブルの列はWindowsの版で変わる（Windows 11の標本ではネットワークのテーブルに`WakeCount`が加わっている）。カタログと実際のテーブルが違っても、テーブルの行は読む。

| 違い                                         | 扱い                                                                                                    |
| -------------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| カタログの列がテーブルに無い                 | そのカラムはnull                                                                                        |
| カタログに無い列がテーブルにある             | `details.undeclared_columns`に`{列名: 値}`（値は上記の規則で変換）で残し、`W_SRUM_UNDECLARED_COLUMN`を記録する |
| 列の型がカタログと違う                       | カタログに無い列と同じに扱う                                                                            |
| カタログのテーブルがデータベースに無い       | 0件で`completed`とし、`W_SRUM_TABLE_ABSENT`を記録する（その版のWindowsが作らないテーブルと、収集の誤りを区別できるように） |

`W_SRUM_UNDECLARED_COLUMN`は「カタログが実データに追いついていない」ことを示す。カタログへ列を加えると、その値がカラムへ移る。

### srum_id_map

`SruDbIdMapTable`の全項目を1項目1行で格納する。参照されなくなった項目も残す。時刻軸を持たない。

| カラム名      | 型      | 内容                                                       |
| ------------- | ------- | ---------------------------------------------------------- |
| `source_file` | TEXT    | 上記と同じ                                                 |
| `id_index`    | INTEGER | `IdIndex`                                                  |
| `id_type`     | TEXT    | `IdType`（上記の語彙）                                     |
| `value`       | TEXT    | null許容。`IdBlob`を上表のとおり読んだもの                 |
| `id_blob`     | TEXT    | `IdBlob`の16進                                             |

`UNIQUE(_host_id, _artifact_id, _source, source_file, id_index)`。

### srum_other_records

カタログに無いテーブルの行を、1行1レコードで格納する。新しいWindowsが加えたプロバイダのテーブルを、カタログの更新を待たずに失わないためである。テーブルごとに`W_SRUM_UNDECLARED_TABLE`を記録する。

| カラム名            | 型      | 内容                                                                                        |
| ------------------- | ------- | ------------------------------------------------------------------------------------------- |
| `source_file`       | TEXT    | 上記と同じ                                                                                  |
| `table_name`        | TEXT    | ESEのテーブル名                                                                             |
| `provider_name`     | TEXT    | null許容。`table_name`の先頭の`{…}`（`{…}LT`のような長期の集計のテーブルを含む）を、ホスト共通の値の`srum_extensions`で引いたプロバイダの名前（`SRUM\Extensions\{GUID}`の既定値）。`{…}`で始まらない名前、キーが無い・食い違いで外れた場合はnull（食い違いでは`W_HOST_VALUE_CONFLICT`。本章「ホスト共通の値による名前」） |
| `provider_dll`      | TEXT    | null許容。同じ項目の`DllName`                                                               |
| `row_index`         | INTEGER | テーブルを読んだ順の位置（0始まり）                                                         |
| `timestamp`・`timestamp_unix_ms`・`auto_inc_id`・`app_id`・`app_name`・`app_id_type`・`user_id`・`user_sid` |  | テーブルにその列があれば上記の共通カラムと同じ。無ければnull |
| `details`           | TEXT    | `{"columns": {列名: 値}}`。共通カラムにした列以外のすべての列（値は上記の規則で変換）        |

`UNIQUE(_host_id, _artifact_id, _source, source_file, table_name, row_index)`。

### 入力とデータベースの状態

- `srum_dir`（3.1.8節）がディレクトリなら、`SRUDB.dat`という名前のファイルを再帰的に探して読む（大文字小文字を区別しない）。複数あればそれぞれを読み、`source_file`で区別する。ファイルを指す場合は名前によらずそれを読む。対象が無ければ`E_INPUT_NOT_FOUND`
- データベースのヘッダの状態（オフセット`0x34`）が`3`（clean shutdown）以外なら、同じディレクトリのトランザクションログをコピーへ適用してから読む（8章「ESEのトランザクションログの適用（SRUM・UAL・IEのWebCache）」）。適用できなければそのまま読み、`W_ESE_DATABASE_DIRTY`を記録する。この場合、ログに残り、データベースへまだ書かれていない記録は失われる。証拠のファイルは書き換えない
- ESEのデータベースとして開けないファイルは`E_PARSE_SRUM_DATABASE_INVALID`とする（すべてのデータベースが開けない場合。一部なら警告`W_SRUM_DATABASE_UNREADABLE`）
- テーブルの途中で読めなくなった場合は、それまでの行を残して`W_SRUM_TABLE_UNREADABLE`を記録する

### 既定射影

MCPの既定射影（`docs/mcp/08-capability-query-profile.md`）は、`timestamp`・`app_name`・`app_id_type`・`user_sid`（パターンBではさらに`time_kind`）に、カタログの`default_fields`を加えたものである。パターンBの`default_fields`はFILETIMEの列を含まない（子の`timestamp`に入るため）。

| Capability                    | `default_fields`                                                                                                 |
| ----------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `srum_app_resource_usage`     | `foreground_cycle_time` `background_cycle_time` `face_time` `foreground_bytes_read` `foreground_bytes_written` `background_bytes_read` `background_bytes_written` |
| `srum_network_usage`          | `interface_luid` `l2_profile_id` `l2_profile_ssid` `bytes_sent` `bytes_recvd`                                    |
| `srum_network_connectivity`   | `interface_luid` `l2_profile_id` `l2_profile_ssid` `connected_time`                                              |
| `srum_app_timeline`           | `duration_ms` `in_focus_s` `user_input_s`                                                                        |
| `srum_push_notifications`     | `notification_type` `payload_size` `network_type`                                                                |
| `srum_vfu`                    | `flags`                                                                                                          |
| `srum_energy_usage`           | `state_transition` `charge_level` `designed_capacity` `full_charged_capacity`                  |
| `srum_energy_usage_long_term` | `active_ac_time` `active_dc_time` `cs_ac_time` `cs_dc_time`                                                      |
| `srum_tagged_energy`          | `tag` `metadata`                                                                                                 |
| `srum_energy_estimation`      | （なし）                                                                                                         |

## 10.9 UAL系

User Access Logging（UAL）がWindows Serverの`C:\Windows\System32\LogFiles\Sum\`（ESEのデータベース）に残す、どのクライアントがどの役割（ファイルサーバー・Active Directoryドメインサービス等）をどの日に使ったかの記録を格納する。`atoami/runners/ual/ual.py`の2つのRunnerクラスが担う。`UalChildTableRunner`（`ChildTableRunner`）がパターンBの4つを、`UalRunner`がパターンAの2つを担う。パターンBの書き込みは`ChildTableRunner`が持ち、パターンAとクラスを分けるためである。1つの行が時刻を2つ以上持つCapabilityをパターンBとする（10章「パターンB」、ADR-0073）。外部ツールは使わず、`dissect.database.ese`で読む（ADR-0072）。データベースを開いて状態を確かめ、行を読む処理は`SrumRunner`と共通の`atoami/runners/ese.py`に置き、ファイルの分類・役割の名前の解決・列の変換は2つのRunnerで共通の関数とする。

### データベースとテーブル

| ファイル                       | テーブル            | Capability              | パターン |
| ------------------------------ | ------------------- | ----------------------- | -------- |
| `Current.mdb`（今年）・`{GUID}.mdb`（過去の年） | `CLIENTS`        | `ual_client_access`     | B        |
| 同上                           | `ROLE_ACCESS`       | `ual_role_access`       | B        |
| 同上                           | `DNS`               | `ual_dns`               | A        |
| 同上                           | `VIRTUALMACHINES`   | `ual_virtual_machines`  | B        |
| `SystemIdentity.mdb`           | `SYSTEM_IDENTITY`   | `ual_system_identity`   | B        |
| 同上                           | `CHAINED_DATABASES` | `ual_chained_databases` | A        |
| 同上                           | `ROLE_IDS`          | （役割の名前の解決に使う。格納しない） | — |

- ファイルの種類は名前ではなくテーブルで決める。`CLIENTS`を持つデータベースが年のデータベース、`SYSTEM_IDENTITY`を持つデータベースが`SystemIdentity.mdb`である。どちらも持たないデータベースは読まず、`W_UAL_DATABASE_UNREADABLE`を記録する
- 年のデータベースは年が明けると`Current.mdb`から`{GUID}.mdb`へ改名され、新しい`Current.mdb`が始まる。年の切り替わりはUTCである（下記「日と年」）
- `CHAINED_DATABASES`は過去の年だけでなく今年も載せる。今年の行のファイル名は、`Current.mdb`が年明けに改名されるときの名前である
- `MSys*`と上表以外のテーブルは読まず、テーブルごとに`W_UAL_UNDECLARED_TABLE`を記録する。UALのテーブルは、標本のWindows Server 2019（ビルド17763）と2025（ビルド26100）で同じである

### 列の変換規則

列名は10.1節「列の変換規則」と同じ規則でsnake_caseにする（`AuthenticatedUserName` → `authenticated_user_name`、`OSBuildNumber` → `os_build_number`）。

| ESEの型                                        | カラム                                                                                     |
| ---------------------------------------------- | ------------------------------------------------------------------------------------------ |
| `Bit`                                          | INTEGER（0/1）                                                                             |
| `UnsignedByte`・`UnsignedShort`・`UnsignedLong`・`LongLong` | INTEGER。`OSCurrentTimeZone`だけは符号付き16ビットとして読む（下記）           |
| `DateTime`                                     | FILETIME（UTC）として、TEXT（UTC固定のISO 8601）と`<カラム名>_unix_ms`。0はnull             |
| `Text`・`LongText`                             | TEXT                                                                                       |
| `GUID`                                         | TEXT（小文字。括弧なし）                                                                   |
| `Binary`（`CLIENTS.Address`）                  | 下記「アドレス」                                                                           |

- UALの`DateTime`の列は、SRUMの同じ型の列（OLEオートメーション日付）と違い、FILETIMEを持つ。Windows Server 2025の検証用VMで、アクセスした時刻と`InsertDate`が一致した
- `OSCurrentTimeZone`はUTCからの差（分）であり、符号付きの値を符号なし16ビットの列に入れている（UTC-7のホストで`65116`、同じ行の`OSLastBootUpTime`は`-420`で終わる）。`32767`を超える値は`65536`を引いて格納する
- `OSLastBootUpTime`はWMIの日時の文字列（`20210605044708.644043-420`。末尾がUTCからの差の分）である。末尾の差でUTCへ直し、`ual_system_identity`の子（`time_kind`が`os_last_boot_up_time`）の時刻とする。元の文字列は`details.raw_os_last_boot_up_time`に残す。形が違う値は子にせず、元の文字列だけを残す

### アドレス

`CLIENTS.Address`はバイナリで、4バイトならIPv4、16バイトならIPv6のアドレスである。これを文字列にし、10章「IPアドレス値の正規化」を適用して`address`に格納する（`0a00000a` → `10.0.0.10`、`000…0001` → `::1`）。それ以外の長さの値は小文字の16進のまま格納する。正規化で表記が変わった値（IPv4射影IPv6の解除）だけ、元のバイト列を小文字の16進で`details.raw_address`に残す。`DNS.Address`は文字列であり、同じ正規化を適用する。表記が変わった値だけ、元の文字列を`details.raw_address`に残す。

### 日と年

`CLIENTS`の`Day1`〜`Day366`は、その年の1月1日を`Day1`とする日ごとのアクセス回数である。日と年の区切りはUTCである。Windows Server 2025の検証用VM（タイムゾーンを東京にし、時刻の同期を止めた）で次を確かめた。

| アクセスした時刻（JST） | UTC | 数えられた列 |
| ----------------------- | --- | ------------ |
| 2026-10-20 08:30 | 2026-10-19 23:30 | `Day292`（10-19） |
| 2026-10-20 09:30 | 2026-10-20 00:30 | `Day293`（10-20） |
| 2026-10-21 00:30 | 2026-10-20 15:30 | `Day293`（10-20） |
| 2027-01-01 08:30 | 2026-12-31 23:30 | 2026年のデータベースの`Day365` |
| 2027-01-01 09:30 | 2027-01-01 00:30 | 新しい`Current.mdb`の`Day1`（2026年のデータベースは`{GUID}.mdb`へ改名された） |

`Day`の列の年は、その行の`LastAccess`のUTCの年とする（`LastAccess`が無ければ`InsertDate`のUTCの年）。1つの行は1つの年に属する。新しい年の最初のアクセスは、新しいデータベースに新しい行を作るためである。すべての標本で、行の`InsertDate`と`LastAccess`は同じUTCの年にあり、0でない`Day`の値はその年に置くとすべて両者の間にあった。

年が決まらない行（`LastAccess`も`InsertDate`も無い）と、その年に無い日（平年の`Day366`）は日に置けない。これらの値は`details.unplaced_days`に`{"Day12": 3}`の形で残し、件数を`W_UAL_DAY_UNPLACED`として記録する。

### ual_client_access

`ual_clients`（`CLIENTS`の1行）を親とし、0でない`Day`の値1つと、空でない`InsertDate`・`LastAccess`のそれぞれを子`records`1行とする（パターンB）。

#### ual_clients table

| カラム名                    | 型                  | 内容                                                                                       |
| --------------------------- | ------------------- | ------------------------------------------------------------------------------------------ |
| `id`                        | INTEGER PRIMARY KEY |                                                                                            |
| `_host_id`・`_artifact_id`・`_source` | TEXT      |                                                                                            |
| `_partition` | TEXT | 共通仕様に従う（本章「条件付き共通カラム」）。`disk_image`由来でなければNULL |
| `source_file`               | TEXT                | データベースのパス（アーティファクト内の相対パス。入力がファイルならそのファイル名）       |
| `row_index`                 | INTEGER             | テーブルを読んだ順の位置（0始まり）                                                        |
| `year`                      | INTEGER             | null許容。`Day`の列を置いた年（上記「日と年」）                                            |
| `role_guid`                 | TEXT                | `RoleGuid`                                                                                 |
| `role_name`                 | TEXT                | null許容。`RoleGuid`が指す`ROLE_IDS.RoleName`（下記「役割の名前」）                        |
| `product_name`              | TEXT                | null許容。同じく`ROLE_IDS.ProductName`                                                     |
| `tenant_id`                 | TEXT                | `TenantId`                                                                                 |
| `total_accesses`            | INTEGER             | `TotalAccesses`。その年の回数の合計                                                        |
| `address`                   | TEXT                | `Address`（上記「アドレス」）                                                              |
| `authenticated_user_name`   | TEXT                | null許容。`AuthenticatedUserName`                                                          |
| `client_name`               | TEXT                | null許容。`ClientName`                                                                     |
| `details`                   | TEXT                | 共通仕様に従う。`raw_address`・`unplaced_days`・`undeclared_columns`（下記）               |

`UNIQUE(_host_id, _artifact_id, _source, source_file, row_index)`。`ESE`の索引が示す（`Address`・`AuthenticatedUserName`・`RoleGuid`・`TenantId`）の組は、`address`・`authenticated_user_name`がnullになりうるため一意性に使わない。

#### records table

| カラム名            | 型                  | 内容                                                         |
| ------------------- | ------------------- | ------------------------------------------------------------ |
| `id`                | INTEGER PRIMARY KEY |                                                              |
| `ual_client_id`     | INTEGER             | `ual_clients.id`へのFK                                       |
| `action`            | TEXT                | `ACCESS`固定                                                 |
| `timestamp`         | TEXT                | 下表。時刻軸                                                 |
| `timestamp_unix_ms` | INTEGER             | 同上                                                         |
| `time_kind`         | TEXT                | 下表                                                         |
| `accesses`          | INTEGER             | null許容。`time_kind`が`day`のときその日の回数（`Day`の値）、他はnull |

| `time_kind`   | `timestamp`                                       |
| ------------- | ------------------------------------------------- |
| `day`         | その日のUTC 0時（ISO 8601）                       |
| `insert_date` | `InsertDate`。その年に初めてアクセスした時刻      |
| `last_access` | `LastAccess`。その年に最後にアクセスした時刻      |

`day`の`timestamp`は「その日（UTC）のいずれかの時刻にアクセスがあった」ことを表す。時刻の精度は日であり、0時にアクセスがあったことを意味しない。期間の端が日の途中にある問い合わせは、その日を0時で含めるか外すかが決まる。

UNIQUE制約なし（親の行ごとに入れ直す。パターンBの共通規約）。

### 役割の名前

`RoleGuid`は、同じアーティファクトの`SystemIdentity.mdb`の`ROLE_IDS`で`role_name`・`product_name`に解決する。GUID自体も`role_guid`に残す。`SystemIdentity.mdb`が無い、または`ROLE_IDS`に無いGUIDは解決のカラムをnullとし、件数をCapabilityごとに`W_UAL_ROLE_UNRESOLVED`として記録する。`SystemIdentity.mdb`が複数ある場合は`source_file`の順に引き、先に見つかった名前を使う。標本では`ROLE_IDS`が13〜14の役割を持ち、使われたGUIDはすべて解決した。

### ual_role_access

`ROLE_ACCESS`の1行を親`ual_roles`、空でない`FirstSeen`・`LastSeen`のそれぞれを子`records`1行とする（パターンB）。役割ごとに、その年に初めて・最後に使われた時刻である。

| 親`ual_roles`のカラム                | 型            | 内容                                   |
| ------------------------------------ | ------------- | -------------------------------------- |
| `_partition` | TEXT | `ual_clients`と同じ |
| `source_file`・`row_index`           | TEXT・INTEGER | `ual_clients`と同じ                    |
| `role_guid`・`role_name`・`product_name` | TEXT      | `ual_clients`と同じ                    |
| `details`                            | TEXT          | 共通仕様に従う。`undeclared_columns`   |

| `time_kind`  | `timestamp`  | `action` |
| ------------ | ------------ | -------- |
| `first_seen` | `FirstSeen`  | `ACCESS` |
| `last_seen`  | `LastSeen`   | `ACCESS` |

`LastSeen`は年を越えることがある（検証用VMで、2026年のデータベースの行の`LastSeen`が2027-01-01 00:30 UTCだった）。値はそのまま格納する。

### ual_dns

`DNS`の1行を1レコードとする。サーバーが応答した名前とアドレスである。

| カラム名                           | 型            | 内容                                        |
| ---------------------------------- | ------------- | ------------------------------------------- |
| `source_file`・`row_index`         | TEXT・INTEGER | `ual_clients`と同じ                         |
| `last_seen`・`last_seen_unix_ms`   | TEXT・INTEGER | `LastSeen`。時刻軸                          |
| `address`                          | TEXT          | `Address`（上記「アドレス」の正規化）       |
| `host_name`                        | TEXT          | `HostName`                                  |
| `details`                          | TEXT          | 共通仕様に従う。`raw_address`（正規化で表記が変わった値の元の文字列）・`undeclared_columns` |

### ual_virtual_machines

`VIRTUALMACHINES`の1行を親`ual_virtual_machines`、空でない`CreationTime`・`LastSeenActive`のそれぞれを子`records`1行とする（パターンB）。標本には行が無い。

| 親`ual_virtual_machines`のカラム             | 型            | 内容                                   |
| -------------------------------------------- | ------------- | -------------------------------------- |
| `_partition` | TEXT | `ual_clients`と同じ |
| `source_file`・`row_index`                   | TEXT・INTEGER | `ual_clients`と同じ                    |
| `vm_guid`・`bios_guid`                       | TEXT          | `VmGuid`・`BIOSGuid`                   |
| `serial_number`                              | TEXT          | `SerialNumber`                         |
| `details`                                    | TEXT          | 共通仕様に従う。`undeclared_columns`   |

| `time_kind`        | `timestamp`       | `action` |
| ------------------ | ----------------- | -------- |
| `creation_time`    | `CreationTime`    | `CREATE` |
| `last_seen_active` | `LastSeenActive`  | null     |

### ual_system_identity

`SYSTEM_IDENTITY`の1行を親`ual_system_identities`、空でない`CreationTime`・`OSLastBootUpTime`のそれぞれを子`records`1行とする（パターンB）。サーバーの構成（OS・ハードウェア・ホスト名・ドメイン等）が変わるたびに行が加わる。親のカラムは`SYSTEM_IDENTITY`の24列から2つの時刻を除いた22列を、上記「列の変換規則」でカラムにしたものに、`_partition`・`source_file`・`row_index`・`details`を加える。

| `time_kind`            | `timestamp`                                   | `action` |
| ---------------------- | --------------------------------------------- | -------- |
| `creation_time`        | `CreationTime`。構成の行が作られた時刻        | null     |
| `os_last_boot_up_time` | `OSLastBootUpTime`をUTCへ直した時刻（上記）   | null     |

`details`には`raw_os_last_boot_up_time`（上記）と`undeclared_columns`を入れる。

### ual_chained_databases

`CHAINED_DATABASES`の1行を1レコードとする。時刻軸を持たない。

| カラム名                   | 型            | 内容                                                                     |
| -------------------------- | ------------- | ------------------------------------------------------------------------ |
| `source_file`・`row_index` | TEXT・INTEGER | `ual_clients`と同じ                                                      |
| `year`                     | INTEGER       | `Year`                                                                   |
| `file_name`                | TEXT          | `FileName`。その年のデータベースのファイル名（今年は改名後の名前）       |
| `details`                  | TEXT          | 共通仕様に従う。`undeclared_columns`                                     |

収集に無い年のファイル（消された過去の年のデータベース）も、この表には残る。

### UAL系の共通事項

- **一意性**: パターンAの2つと、パターンBの4つの親は`UNIQUE(_host_id, _artifact_id, _source, source_file, row_index)`とする
- **`action`**: パターンBの子は上記の各表のとおり、パターンAの2つはnullとする
- **時刻の無い行**: パターンBの4つで時刻を1つも持たない行は親だけを格納する（MCPは時刻がnullの1行として返す）
- **列の違い**: 上表に無い列は`details.undeclared_columns`に`{列名: 値}`（値は上記の規則で変換）で残し、`W_UAL_UNDECLARED_COLUMN`を記録する。上表の列がテーブルに無ければそのカラムはnull。`CLIENTS`の`Day1`〜`Day366`は宣言された列として扱う
- **入力**: `ual_dir`（3.1.9節）がディレクトリなら、拡張子が`.mdb`のファイルを再帰的に探して読む（大文字小文字を区別しない）。ファイルを指す場合は名前によらずそれを読む。対象が無ければ`E_INPUT_NOT_FOUND`
- **データベースの状態**: 10.8節「入力とデータベースの状態」と同じ。dirtyならログを適用してから読み、適用できなければそのまま読んで`W_ESE_DATABASE_DIRTY`、すべて開けなければ`E_PARSE_UAL_DATABASE_INVALID`、一部なら`W_UAL_DATABASE_UNREADABLE`、テーブルの途中で読めなくなれば`W_UAL_TABLE_UNREADABLE`。稼働中のサーバーからコピーした`Current.mdb`は通常dirtyである（KStrikeの標本の2ホストとも`Current.mdb`がdirty、改名された過去の年のファイルはclean）
- **同じ内容のファイル**: 同じ年の行が2つのファイルにある場合（`Current.mdb`と、その写しの`{GUID}.mdb`）も、それぞれを`source_file`で区別して格納する

## 10.10 バイナリの文字列

### binary_strings

メモリイメージ等のバイナリのファイルに含まれる文字列を扱う。`atoami.runners.strings.pstrings.PstringsRunner`がpstringsで抽出する（8章「バイナリの文字列の抽出（PstringsRunner）」）。判断の経緯はADR-0085・ADR-0087。対象の型は`memory_dir`（3.1.2節）であり、主イメージ・ページファイル・`hiberfil.sys`を走査する。時刻軸を持たない。

**文字列そのものは`records`に持たず、pstringsの出力（rawのTSV）に置く。** `records`は走査したファイルごとの1行である。1つのメモリイメージで1億行前後になる文字列を行として格納すると、索引を含めて8GBのイメージで約8GBのストアと、書き込みの間の同じ大きさのWALが要る（ADR-0087）。検索は`search_strings`がTSVをripgrepで読み、オフセットの範囲はTSVを二分探索して引く（`docs/mcp/06-evidence-access.md`「`search_strings`」）。

| カラム名       | 型      | 内容                                                                                                     |
| -------------- | ------- | -------------------------------------------------------------------------------------------------------- |
| `file`         | TEXT    | 走査したファイルの、アーティファクトのルートからの相対パス（`/`区切り）。`read_evidence_file`の`path`にそのまま渡せる |
| `raw_file`     | TEXT    | そのファイルのTSVの、Capabilityディレクトリからの相対パス（`raw/pstrings/<NN>-<ファイル名>.<実行の印>.tsv`。8章「rawの公開」） |
| `raw_size`     | INTEGER | TSVのバイト数。`search_strings`は読む前にTSVの大きさと照合し、違えば読まない                             |
| `string_count` | INTEGER | TSVの行数（文字列の数）                                                                                  |
| `offset_space` | TEXT    | TSVのオフセットの意味。`file`（ファイル上の位置）、`physical`（物理アドレス。展開して走査したファイル）、`compressed_store`（圧縮メモリのストアのページの並びの中の位置） |
| `container`    | TEXT    | 展開した形式。`kdump` / `avml` / `hibernation`。展開していなければnull（8章「圧縮されたメモリイメージの展開」） |
| `owners_file`  | TEXT    | `compressed_store`の行の持ち主の表の、Capabilityディレクトリからの相対パス。ほかの行はnull（8章「圧縮メモリのストア」） |
| `owners_size`  | INTEGER | 持ち主の表のバイト数。`raw_size`と同じく、読む前に照合する。ほかの行はnull |

`UNIQUE(_host_id, _artifact_id, _source, file, offset_space)`。圧縮ストアの行は主イメージの行と`file`が同じためである。`action`は常にnullとする。

TSVの1行は1つの文字列で、`<オフセット>\t<符号化>\t<文字列>`の形である。行末は`\n`（pstringsの`--line-ending lf`。ADR-0157）か、それより前にWindowsで書いたTSVの`\r\n`で、読み手は`\n`とその直前の`\r`1つを行末として外す（ADR-0090）。

| 項目       | 内容                                                                                                     |
| ---------- | -------------------------------------------------------------------------------------------------------- |
| オフセット | 文字列の先頭の位置。行の`offset_space`が`file`ならファイルの先頭からのバイトオフセット、`physical`なら物理アドレス、`compressed_store`ならストアのページの並びの中の位置。10進20桁のゼロ詰め。行はオフセットの昇順に並ぶ |
| 符号化     | pstringsが付けた符号化の名前（`ASCII` / `UTF16LE`）。変換しない                                           |
| 文字列     | pstringsが復号した値をそのまま（UTF-8）。タブを含みうる                                                  |

- **`offset_space`が`file`のオフセットはファイル上の位置であり、物理アドレスではない。** VMwareの`.vmem`・LiME・ELFのコア・クラッシュダンプでは、ファイル上のオフセットと物理アドレスが一部または全体で食い違う（ADR-0085）。物理アドレスへの変換と、どのプロセスのアドレスかの逆引きは、Volatilityのアドホック実行の`process_strings.ProcessStrings`が行う（`docs/mcp/06-evidence-access.md`「対象とするプラグインと引数」）
- ページファイル（`pagefile.sys`・`swapfile.sys`）の行のオフセットは物理アドレスの空間に属さない。プロセスへは引けず、`read_evidence_file`で前後を読むのに使う
- 圧縮された形式の主イメージ（kdump・AVML・ハイバネーション）と`hiberfil.sys`は展開して走査し、`offset_space`を`physical`とする（8章「圧縮されたメモリイメージの展開」）。`read_evidence_file`はファイルのバイト列を返すので、この位置の前後は読めない。前後の文字列は`search_strings`の`pattern`の省略とオフセットの範囲で読む
- `compressed_store`のオフセットは、`search_strings`の持ち主（`owners`）と`list_compressed_store_owners`でプロセスの仮想アドレスに引く。`memprocfs.string_owner`・`process_strings.ProcessStrings`には渡さない（どちらもファイル上の位置か物理アドレスを引く）
- 抽出する符号化は`ascii`と`utf16le-ascii`（UTF-16LEで書かれたASCIIの文字）に固定し、最短の長さはpstringsの既定（4文字）とする。他の符号化（日本語のUTF-16LE、CP932、UTF-8等）は対象外とする（12章「文字列の抽出の符号化の指定」）
- TSVの形と並びはRunnerが書き込みの前に確かめる（8章「rawの検証」）

## 10.11 ブラウザ系

Chromium系（Chrome・Edge・Brave・Vivaldi等）とFirefoxのプロファイルのうち、SQLiteとJSONのファイルを元の表・キーのまま、Chromiumのセッションのファイル（SNSS）を書かれたコマンドのまま、Local Storage・Session Storage・IndexedDB・File System・拡張の保存領域と状態・Service Worker・通知・サイトの特徴・GCMの保存領域・同期データ（LevelDB）を書かれたレコードのまま、ChromiumのHTTPのキャッシュ（blockfile）を索引からたどれるエントリのまま、FirefoxのHTTPのキャッシュ（`cache2`）をエントリのファイルのまま、FirefoxのIndexedDB（SQLite）を表の行のまま値を解読して格納する。Internet Explorerの`WebCacheV01.dat`（ESE）を表のレコードのまま、`index.dat`（MSIECF）を索引からたどれるレコードのまま格納する。Capabilityはエンジンと元の表ごとに分け（`chromium_*`・`firefox_*`・`ie_*`）、同じ意味の列だけ名前をそろえる。外部ツールは使わない。`atoami/runners/browser/`の`BrowserRunner`がパターンAの、`BrowserChildTableRunner`（`ChildTableRunner`）がパターンBのCapabilityを担う（8章「ブラウザのプロファイルの読み取り」）。判断の経緯はADR-0093（SNSSはADR-0094、EdgeのコマンドはADR-0095、LevelDBはADR-0096、IndexedDBはADR-0097、拡張の保存領域・Service Worker・通知はADR-0098、拡張の状態・サイトの特徴・GCMはADR-0099、同期データはADR-0100、キャッシュはADR-0101、FirefoxのキャッシュはADR-0102、FirefoxのIndexedDBはADR-0103、アドレスバーのショートカット・よく見るページ・ファビコンとFirefoxのタブの入力はADR-0104、File SystemとストレージのバケットはADR-0116、アドレスバーの予測・DIPS・検索エンジン・住所・Firefoxの許可とLocal Storage・セッションのファイル・OperaとLinuxの`/root`はADR-0122、セッションのページの状態はADR-0124、共有protoデータベースはADR-0125、URLから取り出した検索語はADR-0126、版133以前の住所はADR-0144、HSTSの記録はADR-0145、プロファイルの外のキャッシュはADR-0146、暗号化したブックマークとアカウントのブックマークはADR-0147、Edgeの住所の拡張はADR-0148、コンテンツ設定と許可の操作はADR-0158）。対象の型は`browser_dir`（3.1.11節）である。それ以外の独自のバイナリ形式（上記以外のLevelDB、simple形式のキャッシュ）は対象外とする（12章「ブラウザのバイナリ形式のアーティファクト」）。

### カタログ

Capabilityの集合、元のファイル・表、列と時刻の形式は、`atoami/runners/browser/catalog.yaml`（手で書く）が正本である。列は、Chrome 124〜133・Edge 125〜127（Windows 10の標本、2026-10）、Chrome 155・Edge 156・Firefox 158（Windows 11のホストの構造の書き出し、2026-10）とFirefox（places.sqliteの版41、2018年の標本）が持つ列の和とする。カタログの1項目は次のキーを持つ。

| キー                  | 必須 | 内容                                                                                                   |
| --------------------- | ---- | ------------------------------------------------------------------------------------------------------ |
| `capability`          | ○    | Capability名（`chromium_`・`firefox_`・`ie_`のどれかで始まる）                                                        |
| `engine`              | ○    | `chromium` / `firefox` / `ie`。どのプロファイルから読むか（下記「プロファイルとブラウザ」。`ie`はユーザーのディレクトリ）                    |
| `files`               | ○    | プロファイルからの相対パスの並び（`*`を含むものはglob）。存在するものをすべて読む（Chromiumの`Network/Cookies`と、Chrome 96より前の`Cookies`等）。`leveldb`ではLevelDBのディレクトリ |
| `scope`               |      | `profile`（既定）/ `root`。`root`の`files`はブラウザのルートからの相対パスであり、ブラウザのルートごとに1回だけ読む（`chromium_profiles`の`Local State`） |
| `format`              | ○    | `sqlite` / `json` / `mozlz4`（Firefoxの`mozLz40\0`形式のLZ4で圧縮したJSON） / `autofill_profiles`（版112以前の`Web Data`の住所。下記「Chromiumの版112以前の住所」） / `snss`（Chromiumのセッションのファイル。下記「Chromiumのセッション」） / `leveldb`（LevelDBのディレクトリ。下記「LevelDBの読み方」） / `blockfile`（Chromiumのblockfile形式のキャッシュのディレクトリ。下記「Chromiumのキャッシュ」） / `cache2`（Firefoxの`cache2`のディレクトリ。下記「Firefoxのキャッシュ」） / `firefox_idb`（FirefoxのIndexedDBのSQLiteのファイル。下記「FirefoxのIndexedDB」） / `firefox_ls`（FirefoxのLocal StorageのSQLiteのファイル。下記「FirefoxのLocal Storage」） / `url_search`（訪問の表から検索エンジンのURLに合う行を読む。下記「URLから取り出した検索語」） / `webcache`（IEの`WebCacheV*.dat`のESEのデータベース。下記「Internet ExplorerのWebCacheとindex.dat」） / `msiecf`（IEの`index.dat`。同） |
| `table`               | `sqlite`のとき○（`tables`と排他） | 読む表。`joins`で他の表の列を加える                                        |
| `tables`              |      | 同じ形の複数の表を、この順にすべて読む（`table`の代わり。`joins`とは併用しない）。行は共通カラム`source_table`に表の名前を持つ（下記「共通カラム」）。列は表の列の和であり、表に無い列はnullとする |
| `table_optional`      |      | `true`なら、表（`tables`ではどの表も）が無いファイルを警告せずに0件とする。表の有無が版ではなくブラウザで決まるもの（Edgeだけの表）に使う |
| `table_versions`      |      | その表（`tables`ではどれか）を持つ`db_version`の範囲（`{since: N}`・`{before: M}`、両方も可）。範囲の外の版のファイルが表を持たなければ、警告せずに0件とする。範囲の中の版と、`db_version`が数でないファイルでは、表が無ければ`W_BROWSER_TABLE_ABSENT`とする |
| `joins`               |      | 同じデータベースの別の表から加える列（下記の各節）                                                     |
| `columns`             | ○    | 列の並び。各列は元の名前（`source`）・カラム名（`name`、省略時は元の名前をsnake_caseにしたもの）・型（`INTEGER`・`REAL`・`TEXT`・`BLOB`）・時刻の形式（`time`、下記）・JSONの列かどうか（`json`）を持つ。`time`を持つ列は、その時刻が何かの一行（`meaning`。ADR-0254）を持てる。版で時刻の形式が変わった列は、`time_before`（`{version: N, time: <形式>}`）で、`db_version`がNより小さいファイルの形式を宣言する（`db_version`がnullのファイルは`time`による）。この順がカラムの順である |
| `default_fields`      | ○    | MCPの既定射影に共通カラムへ加える列                                                                    |
| `summarizable_fields` | ○    | MCPの集約軸にできる列                                                                                  |

JSONの項目（`format`が`json`・`mozlz4`）は、`columns`の`source`がJSONのキーのパス（`.`区切り）を表す。どの値を1行とするかは各節に定め、Runnerのコードが持つ。`snss`・`leveldb`の項目の列は`source`を持たず、値はRunnerのコードが読む（下記「Chromiumのセッション」「LevelDBの読み方」）。

Capability名とカタログの一致、カラム名が共通カラム・予約カラム（`id`・`action`・`_host_id`・`_artifact_id`・`_source`・`_partition`・`browser`・`profile`・`source_file`・`source_table`・`db_version`・`row_id`・`details`・`time_kind`・`timestamp`）と重ならないこと、`default_fields`・`summarizable_fields`がカラムに含まれることは静的に検証する（14章）。元の名前が`id`の列は、カタログで別の名前（`visit_id`等）を与える。`vocabulary.py`はSRUM系と同じく、カタログのCapability名から`Capability`のメンバーを加える（3.2.1節）。

### Capabilityの一覧

| Capability              | 元のファイル                                   | 1行                                         | 時刻（`time_kind`）                                                      | パターン |
| ----------------------- | ---------------------------------------------- | ------------------------------------------- | ------------------------------------------------------------------------ | -------- |
| `chromium_visits`       | `History`（`visits`）                          | 1訪問                                       | `visit_time`                                                             | A        |
| `chromium_urls`         | `History`（`urls`）                            | 1 URL                                       | `last_visit_time`                                                        | A        |
| `chromium_downloads`    | `History`（`downloads`）                       | 1ダウンロード                               | `start_time`・`end_time`・`last_access_time`                             | B        |
| `chromium_search_terms` | `History`（`keyword_search_terms`）            | 1検索語                                     | —                                                                        | A        |
| `chromium_url_search_terms` | `History`（`visits`・`urls`）              | 1訪問（検索エンジンのURLに合うもの）        | `visit_time`                                                             | A        |
| `firefox_url_search_terms` | `places.sqlite`（`moz_historyvisits`・`moz_places`） | 1訪問（検索エンジンのURLに合うもの） | `visit_date`                                                         | A        |
| `chromium_cookies`      | `Network/Cookies`・`Cookies`・`Extension Cookies`（`cookies`） | 1 Cookie                                    | `creation_utc`・`expires_utc`・`last_access_utc`・`last_update_utc`      | B        |
| `chromium_logins`       | `Login Data`・`Login Data For Account`（`logins`） | 1保存したログイン                       | `date_created`・`date_last_used`・`date_password_modified`・`date_received`・`date_last_filled` | B     |
| `chromium_autofill`     | `Web Data`（`autofill`）                       | 1入力値                                     | `date_created`・`date_last_used`                                         | B        |
| `chromium_credit_cards` | `Web Data`（`credit_cards`）                   | 1ローカルのカード                           | `date_modified`・`use_date`                                              | B        |
| `chromium_bookmarks`    | `Bookmarks`・`AccountBookmarks`・`EncryptedBookmarks2`等（JSON。下記） | 1ノード（ブックマーク・フォルダ） | `date_added`・`date_last_used`・`date_modified`                          | B        |
| `chromium_extensions`   | `Secure Preferences`・`Preferences`（JSON）    | 1拡張（ファイルごと）                       | `install_time`・`first_install_time`・`last_update_time`                  | B        |
| `chromium_profiles`     | `Local State`（JSON）                          | 1プロファイル                               | `active_time`                                                            | A        |
| `chromium_shortcuts`    | `Shortcuts`（`omni_box_shortcuts`）            | 1ショートカット（打った文字列と選んだURL）  | `last_access_time`                                                       | A        |
| `chromium_top_sites`    | `Top Sites`（`top_sites`）                     | 1ページ                                     | —                                                                        | A        |
| `chromium_top_sites_thumbnails` | `Top Sites`（版3以前の`thumbnails`）     | 1ページ                                     | `last_updated`・`last_forced`                                            | B        |
| `chromium_favicons`     | `Favicons`（`icon_mapping`）                   | 1ページとアイコンの組                       | —                                                                        | A        |
| `chromium_favicon_bitmaps` | `Favicons`（`favicon_bitmaps`）             | 1ビットマップ（アイコンの1つの大きさ）      | `last_updated`・`last_requested`                                         | B        |
| `chromium_network_action_predictor` | `Network Action Predictor`（`network_action_predictor`） | 1組（打った文字列と候補のURL）   | —                                                                        | A        |
| `chromium_dips_bounces` | `DIPS`（`bounces`）                            | 1サイト                                     | `first_user_activation_time`・`last_user_activation_time`・`first_bounce_time`・`last_bounce_time`ほか（下記） | B |
| `chromium_dips_popups`  | `DIPS`（`popups`）                             | 1組（開いたサイトとポップアップのサイト）   | `last_popup_time`                                                        | A        |
| `chromium_keywords`     | `Web Data`（`keywords`）                       | 1検索エンジン                               | `date_created`・`last_modified`・`last_visited`                          | B        |
| `chromium_addresses`    | `Web Data`（`addresses`・`local_addresses`・`contact_info`・`edge_server_addresses`） | 1住所                 | `use_date`・`date_modified`・`use_date2`・`use_date3`                    | B        |
| `chromium_address_tokens` | `Web Data`（`address_type_tokens`と、上記の表ごとの`*_type_tokens`） | 1住所の1項目                   | —                                                                        | A        |
| `chromium_autofill_profiles` | `Web Data`（版112以前の`autofill_profiles`と`guid`で結ぶ表） | 1住所                              | `use_date`・`date_modified`                                              | B        |
| `chromium_address_edge_extended` | `Web Data`（Edgeの`autofill_profile_edge_extended`） | 1住所の拡張（生年月日等）           | —                                                                        | A        |
| `chromium_server_addresses` | `Web Data`（版120以前の`server_addresses`） | 1住所（Google Paymentsの住所）              | `use_date`                                                               | A        |
| `chromium_transport_security` | `Network/TransportSecurity`・`TransportSecurity`（JSON） | 1ホストの記録（HSTS・Expect-CT・公開鍵の固定） | `sts_observed`・`expiry`ほか（下記）                           | B        |
| `chromium_content_settings` | `Preferences`（JSON、`profile.content_settings.exceptions`） | 1サイトの1種類の設定 | `last_modified`・`expiration`ほか（下記）                 | B        |
| `chromium_permission_actions` | `Preferences`（JSON、`profile.content_settings.permission_actions`） | 1回の許可の操作（サイトは無い） | `time`                                                     | A        |
| `firefox_visits`        | `places.sqlite`（`moz_historyvisits`）         | 1訪問                                       | `visit_date`                                                             | A        |
| `firefox_places`        | `places.sqlite`（`moz_places`）                | 1 URL                                       | `last_visit_date`                                                        | A        |
| `firefox_downloads`     | `places.sqlite`（`moz_annos`）                 | 1ダウンロード                               | `date_added`・`end_time`                                                 | B        |
| `firefox_legacy_downloads` | `downloads.sqlite`（`moz_downloads`、Firefox 25以前） | 1ダウンロード                    | `start_time`・`end_time`                                                 | B        |
| `firefox_input_history` | `places.sqlite`（`moz_inputhistory`）          | 1入力文字列とURLの組                        | —                                                                        | A        |
| `firefox_bookmarks`     | `places.sqlite`（`moz_bookmarks`）             | 1ノード                                     | `date_added`・`last_modified`                                            | B        |
| `firefox_cookies`       | `cookies.sqlite`（`moz_cookies`）              | 1 Cookie                                    | `creation_time`・`expiry`・`last_accessed`・`update_time`                | B        |
| `firefox_form_history`  | `formhistory.sqlite`（`moz_formhistory`）      | 1入力値                                     | `first_used`・`last_used`                                                | B        |
| `firefox_logins`        | `logins.json`（JSON）・同じプロファイルの`key4.db` | 1保存したログイン                        | `time_created`・`time_last_used`・`time_password_changed`                | B        |
| `firefox_disabled_hosts` | `logins.json`（JSON、`disabledHosts`、Firefox 50以前） | 1サイト（パスワードを保存しない） | —                                                                     | A        |
| `firefox_signons`       | `signons.sqlite`（`moz_logins`、Firefox 3.5〜31） | 1保存したログイン                         | `time_created`・`time_last_used`・`time_password_changed`                | B        |
| `firefox_signons_disabled_hosts` | `signons.sqlite`（`moz_disabledHosts`） | 1サイト（パスワードを保存しない）            | —                                                                        | A        |
| `firefox_signons_deleted_logins` | `signons.sqlite`（`moz_deleted_logins`） | 1削除したログイン                          | `time_deleted`                                                           | A        |
| `firefox_extensions`    | `extensions.json`（JSON）                      | 1アドオン                                   | `install_date`・`update_date`                                            | B        |
| `firefox_favicons`      | `favicons.sqlite`（`moz_icons_to_pages`）      | 1ページとアイコンの組                       | `expire_ms`                                                              | A        |
| `firefox_favicon_icons` | `favicons.sqlite`（`moz_icons`）               | 1アイコン                                   | `expire_ms`                                                              | A        |
| `firefox_sessions`      | `sessionstore.jsonlz4`・`sessionstore-backups/*.jsonlz4`・`*.baklz4`（mozlz4） | 1タブ（開いているもの・閉じたもの） | `last_accessed`・`closed_at`                                  | B        |
| `firefox_session_files` | 同上                                           | 1ファイル                                   | `start_time`・`last_update`                                              | B        |
| `firefox_permissions`   | `permissions.sqlite`（`moz_perms`）            | 1許可                                       | `expire_time`・`modification_time`                                       | B        |
| `firefox_host_permissions` | `permissions.sqlite`（`moz_hosts`、版7より前の表） | 1許可                                 | `expire_time`・`modification_time`                                       | B        |
| `firefox_origin_interactions` | `permissions.sqlite`（`moz_origin_interactions`） | 1オリジン                           | `last_interaction_time`                                                  | A        |
| `firefox_webappsstore`  | `webappsstore.sqlite`・`storage/ls-archive.sqlite`（`webappsstore2`） | 1キー（LSNGより前のLocal Storage） | —                                                                        | A        |
| `firefox_local_storage` | `storage/default/*/ls/data.sqlite`            | 1キー                                       | `last_vacuum_time`・`last_analyze_time`                                  | B        |
| `chromium_session_navigations` | `Sessions/`・`Sessions_Encrypted/`の`Session_*`・`Apps_*`・`Tabs_*`、`Current Session`・`Last Session`・`Current Tabs`・`Last Tabs`（SNSS） | 1ナビゲーションのコマンド | `navigation_time`                                          | A        |
| `chromium_session_commands` | 同上                                       | ナビゲーション以外の1コマンド               | `command_time`                                                           | A        |
| `chromium_session_frames` | 同上（ナビゲーションの`page_state`）        | 1フレームの状態                             | `navigation_time`                                                        | A        |
| `chromium_session_form_controls` | 同上（フレームの`document_state`）   | 1フォームの部品の状態                       | `navigation_time`                                                        | A        |
| `chromium_local_storage` | `Local Storage/leveldb`（LevelDB）         | 1レコード（書き込み・削除）                 | `last_modified`・`last_accessed`                                         | B        |
| `chromium_session_storage` | `Session Storage`（LevelDB）             | 1レコード（書き込み・削除）                 | —                                                                        | A        |
| `chromium_indexeddb`    | `IndexedDB/*.indexeddb.leveldb`・`WebStorage/*/IndexedDB/indexeddb.leveldb`（LevelDB） | 1レコード（書き込み・削除） | —                                               | A        |
| `chromium_extension_storage` | `Local Extension Settings/*`・`Sync Extension Settings/*`・`Managed Extension Settings/*`・`Local App Settings/*`・`Sync App Settings/*`・`Extension State`・`Extension Rules`・`Extension Scripts`（LevelDB） | 1レコード（書き込み・削除） | — | A |
| `chromium_service_workers` | `Service Worker/Database`（LevelDB）       | 1レコード（書き込み・削除）                 | `last_update_check_time`・`script_response_time`                         | B        |
| `chromium_notifications` | `Platform Notifications`（LevelDB）         | 1レコード（書き込み・削除）                 | `creation_time`・`notification_time`・`show_trigger_time`                | B        |
| `chromium_site_characteristics` | `Site Characteristics Database`（LevelDB） | 1レコード（書き込み・削除） | `last_loaded`と4つの`*_in_background_time`                     | B        |
| `chromium_gcm_store`    | `GCM Store`・`GCM Store/Encryption`（LevelDB） | 1レコード（書き込み・削除）             | `last_validated`・`expiration_time`・`last_checkin_time`・`last_token_fetch_time` | B |
| `chromium_sync_data`    | `Sync Data/LevelDB`（LevelDB）              | 1レコード（書き込み・削除）                 | `creation_time`・`modification_time`・`last_updated_time`・`session_start_time`・`last_active_time` | B |
| `chromium_sync_navigations` | 同上（`sessions`のタブのレコード）       | 1ナビゲーション                             | `navigation_time`                                                        | A        |
| `chromium_shared_proto_db` | `shared_proto_db`・`shared_proto_db/metadata`（LevelDB） | 1レコード（書き込み・削除） | `download_start_time`・`download_end_time`・`entry_create_time`・`entry_completion_time` | B |
| `chromium_file_system_origins` | `File System/Origins`（LevelDB）       | 1レコード（書き込み・削除）                 | —                                                                        | A        |
| `chromium_file_system_entries` | `File System/*/*/Paths`・`WebStorage/*/FileSystem/*/Paths`（LevelDB） | 1レコード（書き込み・削除） | `modification_time`                                 | A        |
| `chromium_storage_buckets` | `WebStorage/QuotaManager`（`buckets`）    | 1バケット                                   | `last_accessed`・`last_modified`・`expiration`                           | B        |
| `chromium_cache`        | `Cache/Cache_Data`・`Cache`（blockfile・simple）、`Service Worker/ScriptCache`（simple）    | 1エントリ                                   | `creation_time`・`last_used`・`no_longer_used_last_modified`・`request_time`・`response_time`・`original_response_time` | B |
| `chromium_code_cache`   | `Code Cache/js`・`Code Cache/wasm`・`Code Cache/webui_js`（simple） | 1エントリ                | `response_time`・`last_used`                                             | B        |
| `chromium_cache_storage` | `Service Worker/CacheStorage/*/*`・`WebStorage/*/CacheStorage/*`（simple） | 1エントリ              | `response_time`・`entry_time`・`last_used`                                          | B        |
| `firefox_cache`         | `cache2`（ローカルのプロファイル）          | 1エントリのファイル                         | `last_fetched`・`last_modified`・`expiration_time`・`index_last_fetched` | B        |
| `firefox_indexeddb`     | `storage/*/*/idb/*.sqlite`                  | 1行（データベース・ストア・索引の定義、データ、索引の項目） | `last_vacuum_time`・`last_analyze_time`                    | B        |
| `ie_webcache_entries`   | `WebCacheV*.dat`（ESE、`Containers`と`Container_<番号>`） | 1エントリ（履歴・キャッシュ・ダウンロード等のコンテナの行） | `sync_time`・`creation_time`・`expiry_time`・`modified_time`・`accessed_time`・`post_check_time` | B |
| `ie_webcache_cookies`   | `WebCacheV*.dat`（ESE、`CookieEntryEx_<番号>`） | 1 Cookie                               | `expires`・`last_modified`                                               | B        |
| `ie_webcache_hsts`      | `WebCacheV*.dat`（ESE、`HstsEntryEx_<番号>`） | 1ホスト                                  | `expires`・`last_time_used`                                              | B        |
| `ie_index_dat`          | `index.dat`（MSIECF）                       | 1レコード（`URL `・`REDR`・`LEAK`）         | `primary_time`・`secondary_time`・`expiration_time`                      | B        |

時刻を2つ以上持つCapabilityはパターンBとする（本章「パターンB」、ADR-0082）。親テーブルは`browser_rows`、子`records`の`record_columns`は`time_kind`である。時刻の値は子にだけ持ち、親のカラムには重ねない。時刻を1つも持たない行も親として格納する。パターンAで時刻を1つ持つCapabilityは、その列が時刻軸である。

`action`は常にnullとする。行は閲覧・保存の記録であり、カラムの値（`transition`・`visit_type`・`state`等）がイベントの種類を表す。

### プロファイルとブラウザ

`browser_dir`の中から、次の規則でプロファイルを見つける。

| エンジン   | プロファイル                                         | ブラウザのルート                                         |
| ---------- | ---------------------------------------------------- | -------------------------------------------------------- |
| `chromium` | `Preferences`というファイルを持つディレクトリ。`Cache`か`Code Cache`を持つディレクトリ（ローカルのプロファイル。下の「Chromiumのローカルの場所」の下にあるときだけ） | プロファイル自身とその祖先のうち`Local State`を持つ最も近いもの。無ければプロファイルの親。ローカルのプロファイルではそのローカルの場所 |
| `firefox`  | `prefs.js`または`places.sqlite`を持つディレクトリ。`cache2`を持つディレクトリ（ローカルのプロファイル。下の表のFirefoxのローカルの場所にあるときだけ） | `profiles.ini`を持つ祖先。無ければプロファイルの親（Windowsでは`Profiles`の親） |
| `ie`       | `browser_dir`のユーザーのディレクトリ（最初の階層）。`files`はそこからの相対パス（下記「Internet ExplorerのWebCacheとindex.dat」） | —（`profile`はnull） |

- `profile`はプロファイルの、ブラウザのルートからの相対パス（`/`区切り）である。Chromiumは`Default`・`Profile 1`・`Guest Profile`・`System Profile`等、Firefoxは`Profiles/dbwuvf2f.default`（Windows）・`dbwuvf2f.default-release`（Linux）等になる
- Operaは、1つのディレクトリ（`Opera Stable`等）が`Preferences`と`Local State`を両方持ち、プロファイルがブラウザのルートそのものである。このとき`profile`はそのディレクトリの名前（`Opera Stable`）とする。`chromium_profiles`と復号（下記「ChromiumのCookie・ログイン・オートフィル・カード」）は、このディレクトリの`Local State`を読む
- Chromiumのローカルのプロファイル（ADR-0146）は、HTTPのキャッシュ（`Cache/Cache_Data`）と`Code Cache`をプロファイルの外に置くブラウザの、それらを持つディレクトリである。Linuxでは、`~/.config`の下のプロファイルのキャッシュを`~/.cache`の下の同じ相対パスに置く（`~/.config/google-chrome/Default`のキャッシュは`~/.cache/google-chrome/Default/Cache/Cache_Data`）。WindowsのOperaは`AppData/Local/Opera Software/Opera Stable`の下に置く（今の形は`Default/`、古い形は`Opera Stable`の直下）。`profile`はローカルの場所からの相対パスで、対応するプロファイルと同じ名前（`Default`）になる。ローカルの場所そのものがローカルのプロファイルのときは、Operaのプロファイルと同じくそのディレクトリの名前（`Opera Stable`）とする。ローカルのプロファイルからは`chromium_cache`・`chromium_code_cache`だけが行を作る（`GPUCache`・`Service Worker`・IndexedDB等はプロファイルに残る）。Windowsの他のChromium系はキャッシュをプロファイルの中に置く
- Firefoxのローカルのプロファイル（`cache2`を持つディレクトリ）は、ローミングのプロファイル（`prefs.js`等を持つ）と別のブラウザのルートの下にあり、同じ名前を持つ（`Profiles/dbwuvf2f.default`）。両者の行は`profile`で結べる。ローカルのプロファイルからは`firefox_cache`だけが行を作る（他のCapabilityのファイルは無く0件になる）
- `browser`は、ブラウザのルートの、`browser_dir`のユーザーのディレクトリ（`<username>/`）からの相対パスを次の表で引く。どれにも当たらなければnull（エンジンは分かるがどのブラウザか分からない）とする。照合は大文字小文字を区別しない

| `browser`  | Windows（ホームからの相対パス）                    | Linux（ホームからの相対パス）                                                                  |
| ---------- | -------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| `chrome`   | `AppData/Local/Google/Chrome/User Data`            | `.config/google-chrome`・`.var/app/com.google.Chrome/config/google-chrome`                      |
| `chromium` | `AppData/Local/Chromium/User Data`                 | `.config/chromium`・`snap/chromium/common/chromium`・`.var/app/org.chromium.Chromium/config/chromium` |
| `edge`     | `AppData/Local/Microsoft/Edge/User Data`           | `.config/microsoft-edge`・`.var/app/com.microsoft.Edge/config/microsoft-edge`                   |
| `brave`    | `AppData/Local/BraveSoftware/Brave-Browser/User Data` | `.config/BraveSoftware/Brave-Browser`・`.var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser` |
| `vivaldi`  | `AppData/Local/Vivaldi/User Data`                  | `.config/vivaldi`                                                                              |
| `opera`    | `AppData/Roaming/Opera Software/Opera Stable`      | `.config/opera`                                                                                |
| `opera_gx` | `AppData/Roaming/Opera Software/Opera GX Stable`   | —                                                                                              |
| `firefox`  | `AppData/Roaming/Mozilla/Firefox`・`AppData/Local/Mozilla/Firefox` | `.mozilla/firefox`・`snap/firefox/common/.mozilla/firefox`・`.var/app/org.mozilla.firefox/.mozilla/firefox`・`.cache/mozilla/firefox`・`snap/firefox/common/.cache/mozilla/firefox`・`.var/app/org.mozilla.firefox/cache/mozilla/firefox` |

**Chromiumのローカルの場所**（ADR-0146）:

| `browser`  | Windows（ホームからの相対パス）                 | Linux（ホームからの相対パス）                                                                 |
| ---------- | ----------------------------------------------- | --------------------------------------------------------------------------------------------- |
| `chrome`   | —                                               | `.cache/google-chrome`・`.var/app/com.google.Chrome/cache/google-chrome`                       |
| `chromium` | —                                               | `.cache/chromium`・`snap/chromium/common/.cache/chromium`・`.var/app/org.chromium.Chromium/cache/chromium` |
| `edge`     | —                                               | `.cache/microsoft-edge`・`.var/app/com.microsoft.Edge/cache/microsoft-edge`                    |
| `brave`    | —                                               | `.cache/BraveSoftware/Brave-Browser`・`.var/app/com.brave.Browser/cache/BraveSoftware/Brave-Browser` |
| `vivaldi`  | —                                               | `.cache/vivaldi`                                                                              |
| `opera`    | `AppData/Local/Opera Software/Opera Stable`     | `.cache/opera`                                                                                |
| `opera_gx` | `AppData/Local/Opera Software/Opera GX Stable`  | —                                                                                             |

表は抽出プロファイルの`per_user_trees`（15.4節）と同じ場所を挙げる。収集キットで集めたディレクトリを`add-artifact`で登録した場合も、ユーザーのホームからの相対パスを保っていれば同じ規則で引ける。ブラウザの種類をファイルの中身（`Preferences`の値等）から推測することはしない。

### 共通カラム

| カラム名      | 型      | 内容                                                                                                   |
| ------------- | ------- | ------------------------------------------------------------------------------------------------------ |
| `browser`     | TEXT    | null許容。上記「プロファイルとブラウザ」                                                              |
| `profile`     | TEXT    | プロファイルの、ブラウザのルートからの相対パス。`chromium_profiles`では`Local State`の`profile.info_cache`のキー。エンジン`ie`ではnull |
| `source_file` | TEXT    | 読んだファイルの、アーティファクトのルートからの相対パス（`/`区切り）。`read_evidence_file`の`path`にそのまま渡せる |
| `db_version`  | TEXT    | null許容。SQLiteのファイルの版。Chromiumは`meta`表の`version`、Firefoxは`PRAGMA user_version`の10進。SNSSはヘッダの版の10進。`index.dat`はヘッダの版の文字列（`5.2`等）。JSONのファイルと`WebCacheV*.dat`はnull |
| `source_table` | TEXT   | 複数の表を読むCapability（カタログの`tables`）と`chromium_autofill_profiles`、`ie_webcache_*`だけが持つ。行を読んだ表の名前 |
| `row_id`      | INTEGER | SQLiteの行の`rowid`。`WITHOUT ROWID`の表（`moz_icons_to_pages`）では、主キーの順に読んだ行の0始まりの番号。JSONのファイルでは、ファイルの中で行を作った順の0始まりの番号。SNSSではファイルの中のコマンドの0始まりの位置 |
| （カタログの列） |      | 下記「列の変換規則」                                                                                   |
| `details`     | TEXT    | 共通仕様に従う。下記                                                                                   |

`UNIQUE(_host_id, _artifact_id, _source, source_file, row_id)`。`source_table`を持つCapabilityは、1つのファイルの表どうしで`rowid`が重なるため`UNIQUE(_host_id, _artifact_id, _source, source_file, source_table, row_id)`とする。パターンBでは親`browser_rows`の一意性である。

### 列の変換規則

値はSQLiteの値の格納クラス（JSONでは値の型）で変換し、表を見て変えない。

| 元の値                              | カラム                                                                                             |
| ----------------------------------- | -------------------------------------------------------------------------------------------------- |
| SQLiteのINTEGER・JSONの整数・真偽値 | INTEGER（真偽値は0/1）                                                                             |
| SQLiteのREAL・JSONの小数            | REAL                                                                                               |
| SQLiteのTEXT・JSONの文字列          | TEXT。SQLiteのTEXTはUTF-8として読み、読めない値はnullとし、バイト列を小文字の16進で`details.undecodable_columns`（列名→値）に入れる。JSONの文字列に対になっていないサロゲート（`\ud800`等。UTF-8で書けない）があれば、同じくnullとし、文字列をUTF-16BEにした（サロゲートもそのままの）バイト列を小文字の16進で`details.undecodable_columns`に入れる。これは文字列から作った表現であり、ファイルのバイト列ではない |
| SQLiteのBLOB                        | TEXT（小文字の16進。区切りなし）。暗号化された値（`encrypted_value`・`password_value`・`card_number_encrypted`）の元の列もこの形を保ち、復号に成功した値は別の`decrypted_*`列へ書く（本節「ChromiumのCookie・ログイン・オートフィル・カード」、ADR-0120） |
| JSONのオブジェクト・配列            | TEXT（JSON文字列。キーの順は元のまま）。中の対になっていないサロゲートは`\uXXXX`のエスケープで残し、nullにしない。`details`と`normalized.json`でも同じ |
| `time`を宣言した列                  | TEXT（UTC固定のISO 8601）と`<カラム名>_unix_ms`。下表。パターンBでは子の`timestamp`・`timestamp_unix_ms` |

| `time`      | 元の値                                                     | 使う列の例                                                                 |
| ----------- | ---------------------------------------------------------- | -------------------------------------------------------------------------- |
| `webkit_us` | 1601-01-01 UTCからのマイクロ秒（整数、または整数の10進の文字列） | Chromiumの大半（`visit_time`・`creation_utc`・`Bookmarks`の`date_added`等） |
| `unix_us`   | 1970-01-01 UTCからのマイクロ秒（FirefoxのPRTime）           | `visit_date`・`dateAdded`・`creationTime`・`lastAccessed`・`firstUsed`・`updateTime`     |
| `unix_ms`   | 1970-01-01 UTCからのミリ秒                                  | `logins.json`の`timeCreated`、`extensions.json`の`installDate`、sessionstoreの`lastAccessed`・`closedAt`、`cookies.sqlite`の`expiry`（版16以降） |
| `webkit_ms` | 1601-01-01 UTCからのミリ秒                                  | ChromiumのDownloadDB（`shared_proto_db`）の`start_time`・`end_time` |
| `filetime`  | 1601-01-01 UTCからの100ナノ秒（WindowsのFILETIME）           | IEの`WebCacheV*.dat`・`index.dat`の時刻 |
| `unix_s`    | 1970-01-01 UTCからの秒（整数、または小数）                  | Chromiumの`autofill`の`date_created`・`date_last_used`、`Local State`の`active_time`、Firefoxの`expiry`（版15以前のファイル） |

- **変換は整数で行う。** 元の値を浮動小数を経ずに起点からのマイクロ秒にして、`datetime`に加える（Hindsightは浮動小数を経て最大2 µsずれる。ADR-0093）。`unix_s`の小数（`active_time`の`1718829478.123`等）は、JSONの数値の10進の表記をそのまま読んでマイクロ秒に丸める（7桁目以下は切り捨て）。SQLiteのREALで格納された秒は、その倍精度の値から同じく求める
- 値が0の時刻はnullとする（Chromiumは「無い」を0で書く）。負の値と、`datetime`で表せない値（9999年より後、無限大、桁が溢れる値等）もnullとし、元の値を`details.unconvertible_times`（列名→元の値）に残す
- **値の桁数から形式を推測しない。** 形式はカタログの宣言（`time`と、`db_version`による`time_before`）だけで決まる
- 列挙・ビットの列（`transition`・`visit_type`・`state`・`danger_type`・`samesite`等）は数値のまま格納し、名前に変えない
- URLは分解しない。例外は、検索エンジンのURLから検索語を取り出す`chromium_url_search_terms`・`firefox_url_search_terms`だけである（本節「URLから取り出した検索語」）。他のクエリ文字列は分解しない（12章「ブラウザのURLのクエリ文字列の分解」）

### カタログと実際のファイルの違い

ブラウザの版で表の列は変わる（Edgeの`cookies`には`is_edgelegacycookie`・`browser_provenance`があり、Chromeには無い）。カタログと実際のファイルが違っても、行は読む。

| 違い                                     | 扱い                                                                                                    |
| ---------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| カタログの列が表に無い                   | そのカラムはnull                                                                                        |
| カタログに無い列が表にある               | `details.undeclared_columns`に`{列名: 値}`（値は上記の規則で変換）で残し、`W_BROWSER_UNDECLARED_COLUMN`を記録する |
| 値の格納クラスがカタログの型と違う       | カラムはnullとし、値を`details.mismatched_columns`（列名→上記の規則で変換した値）に残し、`W_BROWSER_VALUE_TYPE_MISMATCH`を記録する |
| カタログの表がデータベースに無い         | そのファイルから0件とし、`W_BROWSER_TABLE_ABSENT`を記録する。`tables`では、どの表も無いときだけ0件で記録する（ある表だけを読む）。`table_versions`の範囲の外の版のファイルと、`table_optional`の項目では記録しない |
| カタログのファイルがプロファイルに無い   | 0件とする。警告しない（プロファイルが使わない機能のファイルは作られない）                               |
| JSONのファイルにカタログに無いキーがある | 各節に定める（設定のJSONは多数のキーを持つため、行の元のオブジェクトの残りを`details`に入れる）           |

`W_BROWSER_UNDECLARED_COLUMN`は「カタログが実データに追いついていない」ことを示す。カタログへ列を加えると、その値がカラムへ移る。

### SQLiteのファイルの読み方

- 読むのはアーティファクトの中の実体のファイルだけである。リンクで外を指すデータベースは読まない。`-wal`・`-journal`がリンクで外を指すときはそれを写さず、`W_BROWSER_DATABASE_UNREADABLE`を記録して、データベース本体は読む（解析するホストのファイルを証拠として適用しないため）
- データベースを、同じ名前の`-wal`・`-journal`とともにCapabilityディレクトリの`_tmp/`の、データベースごとの作業ディレクトリへ写し、写したものを通常どおり開いて読む。SQLiteはWALの確定したフレームを適用し、書きかけのロールバックジャーナルを戻すため、読むのはSQLiteが返す確定した状態である。証拠のファイルは書き込みのために開かない。写したものは読み終えたら消す
- 空きページ・未使用の領域に残った削除済みの行は復元しない
- SQLiteのデータベースとして開けない・読めないファイル（壊れたファイル、暗号化されたファイル等）は読まずに`W_BROWSER_DATABASE_UNREADABLE`を記録し、他のファイルを読む。表の途中で読めなくなった場合は、それまでの行を残して`W_BROWSER_DATABASE_UNREADABLE`を記録する

JSONのファイルが読めない（JSONとして不正、mozlz4のヘッダや展開の失敗）場合も、そのファイルを読まずに`W_BROWSER_JSON_INVALID`を記録する。

### Chromiumの履歴（chromium_visits・chromium_urls・chromium_search_terms）

`chromium_visits`は`visits`の1行を1行とし、`urls`を`visits.url = urls.id`で外部結合して`url`・`title`を、`visit_source`を`visits.id = visit_source.id`で外部結合して`visit_source`（数値。無ければnull）を加える。`visits.id`は`visit_id`、`visits.url`は`url_id`とする。`visit_duration`はマイクロ秒の長さで、数値のまま格納する。

`chromium_urls`は`urls`の1行を1行とする（`id`は`url_id`）。訪問の行が期限で消えても`urls`に残る行があるため、`chromium_visits`とは別に持つ。

`chromium_search_terms`は`keyword_search_terms`の1行を1行とし、`urls`を`url_id`で外部結合して`url`・`title`を加える。`keyword_id`は`Web Data`の`keywords`（検索エンジン）を指すが、別のファイルのため引かない。時刻軸を持たない。

### URLから取り出した検索語（chromium_url_search_terms・firefox_url_search_terms）

訪問のURLのうち、検索エンジン・サイト内検索の結果のページのURLに合うものから、検索語を取り出して1行とする（ADR-0126）。これは元のデータに無い解釈であり、どのURLを検索とみなすかは下記の規則（`atoami/runners/browser/search_engines.yaml`。手で書く）だけで決まる。Chromiumが自分で記録した検索語は`chromium_search_terms`である。これはプロファイルに登録された検索エンジン（`Web Data`の`keywords`）に合うURLごとの記録で、訪問の時刻を持たない。こちらは登録によらず同じ規則で、訪問ごとに、Firefoxでも取り出す。

- `chromium_url_search_terms`は`History`の`visits`と`urls`を`chromium_visits`と同じく結合して読み、`firefox_url_search_terms`は`places.sqlite`の`moz_historyvisits`と`moz_places`を`firefox_visits`と同じく結合して読む。どちらも規則に合う訪問だけを行にする（カタログの`format`は`url_search`。結合と列は`chromium_visits`・`firefox_visits`と同じ）
- 行は、元の訪問の列のうち`visit_id`・`url`・`title`と、Chromiumは`visit_time`（時刻軸、`webkit_us`）・`transition`、Firefoxは`visit_date`（時刻軸、`unix_us`）・`visit_type`を持ち、次の列を加える。`row_id`は元の訪問の行の`rowid`で、同じ`source_file`の`chromium_visits`・`firefox_visits`の行と同じ値になる

| カラム名 | 内容 |
| --- | --- |
| `engine` | TEXT。合った規則の名前（`google`・`bing`・`youtube`等） |
| `search_parameter` | TEXT。検索語を取り出したクエリのパラメータの名前 |
| `search_term` | TEXT。null許容。取り出した検索語（下記） |

**規則:** 1つの規則は、名前・ホスト・パス・パラメータの名前の並びを持つ。URLのスキームが`http`か`https`で、ホスト（小文字にしたもの）がホストの並びのどれかと完全に一致し、パスがパスの並びのどれかと一致するとき、その規則に合う。ホストにワイルドカードは使わず、検索エンジンの国別のドメインはすべて並べる（ブランドの文字列の後に別のドメインが続くホスト（`www.google.com.example.test`）を拾わないため）。クエリ（`?`の後ろ、`#`の前）を`&`で区切り、パラメータの並びの順に、最初に現れた名前の値を検索語とする。どの名前も無い、または値が空のURLは行にしない。

| 名前 | ホスト | パス | パラメータ |
| --- | --- | --- | --- |
| `google` | Googleが公開する国別ドメインの一覧（`https://www.google.com/supported_domains`。2026-11-01時点で187）の各ドメインと、その`www.`付き | `/search` | `q` |
| `bing` | `bing.com`・`www.bing.com`・`cn.bing.com` | `/search` | `q` |
| `yahoo` | `search.yahoo.com`・`search.yahoo.co.jp` | `/search` | `p` |
| `duckduckgo` | `duckduckgo.com`・`html.duckduckgo.com` | `/`・`/html`・`/html/` | `q` |
| `baidu` | `baidu.com`・`www.baidu.com` | `/s` | `wd`・`word` |
| `yandex` | `yandex.ru`・`yandex.com`・`yandex.com.tr`・`yandex.by`・`yandex.kz`・`yandex.uz`・`ya.ru` | `/search`・`/search/` | `text` |
| `ecosia` | `www.ecosia.org` | `/search` | `q` |
| `naver` | `search.naver.com` | `/search.naver` | `query` |
| `brave` | `search.brave.com` | `/search` | `q` |
| `startpage` | `www.startpage.com` | `/do/search`・`/sp/search` | `query`・`q` |
| `youtube` | `www.youtube.com`・`m.youtube.com` | `/results` | `search_query` |
| `amazon` | `amazon.`と`www.amazon.`に、`com`・`co.jp`・`co.uk`・`de`・`fr`・`it`・`es`・`nl`・`se`・`pl`・`com.tr`・`ae`・`sa`・`eg`・`in`・`sg`・`com.au`・`ca`・`com.mx`・`com.br`・`com.be`・`cn`を続けたもの | `/s` | `k` |

- 値は`application/x-www-form-urlencoded`として読む。`+`を空白にし、`%XX`をバイトに直して、UTF-8として読む。UTF-8として読めない値は`search_term`をnullとし、元の値（`%`のまま）を`details.undecodable_columns`に入れる
- 規則を変えると行が変わるため、規則を変えたらRunnerの`runner_version`を上げる
- POSTで検索するサイトと、URLの`#`の後ろに検索語を置くサイトからは取り出せない

### Chromiumのダウンロード（chromium_downloads）

`downloads`の1行を1行とする（`id`は`download_id`）。`downloads_url_chains`の同じ`id`の行を`chain_index`の順に並べたURLの配列を`url_chain`（JSON配列）に入れる。表を読めた上で該当の行が無いダウンロードの`url_chain`は`[]`である。表が無い、または読めなかった（途中で読めなくなった場合を含む）ときは、`url_chain`を読めなかったダウンロードについてnullとする（配列を空とする共通の規約の例外。空と区別するため）。読めなかったときは`W_BROWSER_DATABASE_UNREADABLE`を記録し、ダウンロードの行は残す。`current_path`・`target_path`はダウンロードした端末のパスのまま格納する。

### ChromiumのCookie・ログイン・オートフィル・カード（chromium_cookies・chromium_logins・chromium_autofill・chromium_credit_cards）

各表の1行を1行とする。`cookies.value`（多くは空）と`encrypted_value`（16進）を両方格納する。`logins`の`password_value`・`form_data`・`possible_username_pairs`は16進で格納する。`blacklisted_by_user`が1の行は「保存しない」を選んだサイトの記録であり、ユーザー名もパスワードも空である。`autofill`と`credit_cards`の時刻は秒（`unix_s`）である。`Extension Cookies`は拡張が設定したCookieを持つ、`Cookies`と同じ`cookies`表のファイルであり、`source_file`で区別する。`logins`の`date_last_filled`（自動入力した時刻）は`date_last_used`と別の時刻であり、`time_kind`に加える。

復号しても元の列は変えず、次の列を加える（ADR-0120）。鍵を得られない・復号またはUTF-8の確認に失敗した行はnullである。

| Capability | 暗号文 | 復号した列 |
| --- | --- | --- |
| `chromium_cookies` | `encrypted_value` | `decrypted_value`（TEXT。null許容） |
| `chromium_logins` | `password_value` | `decrypted_password`（TEXT。null許容） |
| `chromium_credit_cards` | `card_number_encrypted` | `decrypted_card_number`（TEXT。null許容） |

`chromium_credit_cards`はローカルカードの`credit_cards`表を読み、`guid`・`name_on_card`・`expiration_month`・`expiration_year`・`card_number_encrypted`・`date_modified`・`origin`・`is_user_confirmed`・`use_count`・`use_date`・`billing_address_id`・`nickname`を格納する。古い版に無い列はnullとする。`Web Data`の版153で、Chromiumは`origin`（カードを取り込んだフォームのURLか`Chrome settings`）を`is_user_confirmed`（設定画面で保存したカードなら1）に置き換えた。移行は`origin`が`Chrome settings`の行を1とし、`origin`を消した。そのため版152以前の行は`origin`を、版153以降の行は`is_user_confirmed`を持つ（`payments_autofill_table.cc`の`MigrateToVersion153ReplaceOriginWithIsUserConfirmed`）。同期したマスク済みカードと`unmasked_credit_cards`は別の表であり、このCapabilityでは読まない。

**Chromiumの復号:** ブラウザの根の`Local State`から、`v10`は`os_crypt.encrypted_key`、`v20`は`os_crypt.app_bound_encrypted_key`を読む。前者は`DPAPI`、後者は`APPB`の前置きを必須とする。DPAPI・ElevationServiceのflag 1・2・3とCNG KSPの読み方はADR-0120を正本とする。flag 1・2は鍵の包みのtagの位置が出典により異なるため、両方の配置を試して認証できた方を採る（ADR-0120）。flag 3のKSP鍵は、`windows_dpapi_dir`の3つのCNG鍵のストア（Local Serviceの`Crypto/Keys`、`ProgramData/Microsoft/Crypto/Keys`、`ProgramData/Microsoft/Crypto/SystemKeys`の順、それぞれファイル名の順）の、SYSTEMのマスターキーとKSP用のエントロピーで開いて`KDBM`の鍵になるものを候補とし、flag 3の内容のGCM認証が通るものを使う。鍵の名前では選ばない（ADR-0149）。行の暗号文は、`v10`・`v20`、12バイトのnonce、暗号文、16バイトのAES-GCM tagである。知らない前置きは`W_BROWSER_DECRYPTION_UNSUPPORTED`、鍵を導けない場合は`W_BROWSER_DECRYPTION_KEY_UNAVAILABLE`、GCM・padding・形式・UTF-8の失敗は`W_BROWSER_DECRYPTION_FAILED`とし、暗号文を残す。`reason`は有限の分類であり、秘密・鍵・暗号文・平文を含まない。`KEY_UNAVAILABLE`は`no_dpapi_artifact`・`ambiguous_dpapi_artifact`・`no_user_secret`・`no_profile_secret`・`no_master_key`・`no_local_state_key`（`Local State`の鍵の包みを開けない）・`no_ksp_key`（包みは開きflag 3の内容を得たが、認証の通るKSP鍵が無い）、`FAILED`は`authentication`・`host_hash`・`not_utf8`、`UNSUPPORTED`は`unsupported_prefix`・`unsupported_flag`・`unsupported_format`である。認証できたApp-Boundの封筒の内容がちょうど32バイトであれば、flagを持たないMicrosoft Edgeの鍵そのものとして読み、それ以外の長さはflagで読む（ADR-0121）。DPAPIのブロブは、署名の終わりより後ろのバイト（Edgeが付けるゼロの詰め物）を無視する。flagで読んで知らないflagを持つ場合は`unsupported_flag`とする。warningは`capability`・`user`（プロファイルの持ち主）・`browser`・`profile`・`reason`ごとに集約し、秘密ファイルに載っていないユーザーも別々に数える。`Local State`・`key4.db`・鍵素材のファイルは、アーティファクトの外を指すリンクなら読まず、鍵を得られないものとして扱う。

Cookiesの`meta.version`が24以上では、復号した値の先頭32バイトをSHA-256(`host_key`)と照合し、一致した場合だけ取り除く。不一致は`W_BROWSER_DECRYPTION_FAILED`であり、値を格納しない。版24未満はこの前置きを持たない。

### Chromiumのブックマーク（chromium_bookmarks）

次のブックマークのファイルの`roots`の下の各オブジェクト（`bookmark_bar`・`other`・`synced`等）を根とし、`children`をたどって、根を含むすべてのノードを1行とする。ファイルの行は`source_file`で区別する（ADR-0122・ADR-0147）。

| ファイル | 内容 |
| --- | --- |
| `Bookmarks` | 端末のブックマーク |
| `AccountBookmarks` | ログインしたアカウントのブックマーク |
| `EncryptedBookmarks2`・`EncryptedAccountBookmarks2` | 上の2つと同じJSONを暗号化したもの（Chrome 152以降の名前。Chrome 155から既定で書く） |
| `EncryptedBookmarks`・`EncryptedAccountBookmarks` | Chrome 147〜152の試験期の名前。Chrome 152以降は読み込み時に消す |
| `Bookmarks.bak`・`EncryptedBookmarks2.bak`・`EncryptedBookmarks.bak` | ブラウザの起動からブックマークを初めて保存する前に写したもの（`components/bookmarks/browser/bookmark_storage.cc`）。その起動で変える前の状態を持つ。アカウントのブックマークは写さない |
| `Bookmarks.msbak` | Edgeだけが書く、平文の`Bookmarks`と同じ形のJSON（Edge 156の実物で確認）。書く時点はEdgeのソースが無く分からない |

Chromiumは既定では平文と暗号化したファイルを同じJSONから両方書く（暗号化したものは別の処理で書くため、途中で止まれば食い違いうる）。設定によっては暗号化したファイルだけを書き、暗号化したファイルを読めた後に`Bookmarks`・`Bookmarks.bak`を消す。両方あれば両方を読む。

**暗号化したファイル:** ファイル全体が1つの暗号文（`v10`・`v20`の前置き、12バイトのnonce、暗号文、16バイトのtag）であり、ほかのヘッダーを持たない。本節「ChromiumのCookie・ログイン・オートフィル・カード」の鍵と規則で復号し、平文のJSONを`Bookmarks`と同じ規則で読む（Cookieの版24の`host_key`の前置きは無い）。復号できないファイルは0件とする。`--secrets`なしは`W_BROWSER_BOOKMARKS_ENCRYPTED`、指定したときは`W_BROWSER_DECRYPTION_KEY_UNAVAILABLE`・`W_BROWSER_DECRYPTION_FAILED`・`W_BROWSER_DECRYPTION_UNSUPPORTED`（同節の分類）を記録する。復号したJSONは行のほかに書き出さない。復号できたJSONが読めなければ`W_BROWSER_JSON_INVALID`とする。

| カラム名        | 元のキー                  | 内容                                                       |
| --------------- | ------------------------- | ---------------------------------------------------------- |
| `node_id`       | `id`                      | TEXT。ノードの番号（文字列のまま）                         |
| `parent_id`     | —                         | TEXT。null許容。親のノードの`id`。根はnull                 |
| `root`          | —                         | TEXT。`roots`の下のキー                                    |
| `position`      | —                         | INTEGER。親の`children`の中の0始まりの位置                 |
| `type`          | `type`                    | TEXT（`url` / `folder`）                                   |
| `name`          | `name`                    | TEXT                                                       |
| `url`           | `url`                     | TEXT。null許容（フォルダ）                                 |
| `guid`          | `guid`                    | TEXT。null許容                                             |
| `meta_info`     | `meta_info`               | TEXT（JSON object）。無ければ`{}`                          |
| 時刻            | `date_added`・`date_last_used`・`date_modified` | `webkit_us`の文字列                    |

ノードのその他のキーは`details.undeclared_keys`に残す。

### Chromiumの拡張（chromium_extensions）

`Secure Preferences`と`Preferences`の`extensions.settings`の各キー（拡張のID）を、ファイルごとに1行とする。Chromeは版によって拡張の設定を一方または両方に置くため、両方を読み、`source_file`で区別する。

| カラム名              | 元のキー                       | 内容                                                                     |
| --------------------- | ------------------------------ | ------------------------------------------------------------------------ |
| `extension_id`        | （キー）                       | TEXT                                                                     |
| `name`・`version`・`description` | `manifest.name`等      | TEXT。null許容。設定が`manifest`を持たなければ、`path`が指すプロファイルの`Extensions/<path>/manifest.json`から読む（下記）。`__MSG_…__`の地域化した名前は引かない |
| `manifest_source`     | —                              | TEXT。null許容。`settings`（設定の中の`manifest`）/ `file`（`manifest.json`）。どちらも無ければnull |
| `location`            | `location`                     | INTEGER。null許容（インストールの経路の番号）                           |
| `state`               | `state`                        | INTEGER。null許容                                                        |
| `disable_reasons`     | `disable_reasons`              | TEXT（JSON）。null許容                                                   |
| `from_webstore`・`was_installed_by_default`・`was_installed_by_oem` | 同名 | INTEGER。null許容                                       |
| `path`                | `path`                         | TEXT。null許容（プロファイルの`Extensions/`からの相対パス、または拡張の絶対パス） |
| `permissions`         | `active_permissions`・`granted_permissions` | TEXT（JSON object）。`{"active": …, "granted": …}`。無ければ`{}` |
| 時刻                  | `install_time`・`first_install_time`・`last_update_time` | `webkit_us`の文字列。`install_time`は古い版（2018年のChrome等）の導入時刻であり、新しい版は`first_install_time`を持つ |

設定のその他のキーは`details.settings`に元のまま残す（`manifest`を除く）。読んだ`manifest.json`の全体は格納しない（`read_evidence_file`で読める）。

`manifest.json`は、アーティファクトの中のファイルだけから読む。`path`が絶対パス（`C:\…`・`/…`）である、`..`の要素を含む、または解決した先（シンボリックリンクをたどった先を含む）がそのプロファイルの`Extensions/`の外になる場合は読まず、`name`・`version`・`description`・`manifest_source`をnullとする。`path`の値はそのまま格納する。解析するホストのファイルを読むと、収集したホストの拡張ではなく、解析するホストの拡張の値が行に入るためである。

### Chromiumのプロファイル（chromium_profiles）

ブラウザのルートの`Local State`を、ルートごとに1回だけ読み（カタログの`scope: root`）、`profile.info_cache`の各キーを1行とする。`profile`はキー（プロファイルのディレクトリの名前）であり、`source_file`はその`Local State`、`row_id`はその中のキーの順の0始まりの番号である。プロファイルのディレクトリがあっても`info_cache`に無いもの（`Guest Profile`等）は行にならない。`Local State`の無いルートからは0件とする。

| カラム名                       | 元のキー                       | 内容                                       |
| ------------------------------ | ------------------------------ | ------------------------------------------ |
| `name`                         | `name`                         | TEXT。null許容。プロファイルの表示名       |
| `user_name`                    | `user_name`                    | TEXT。null許容。サインインしたアカウント   |
| `gaia_name`・`gaia_given_name`・`gaia_id` | 同名                | TEXT。null許容                              |
| `hosted_domain`                | `hosted_domain`                | TEXT。null許容                             |
| `is_using_default_name`・`is_ephemeral`・`is_consented_primary_account` | 同名 | INTEGER。null許容             |
| `is_last_used`                 | `profile.last_used`            | INTEGER（0/1）。キーが`profile.last_used`と一致すれば1 |
| `active_time`                  | `active_time`                  | 時刻（`unix_s`）。時刻軸                   |

項目のその他のキーは`details.undeclared_keys`に残す。`os_crypt`（暗号鍵）は読まない。

### Chromiumのアドレスバーのショートカット（chromium_shortcuts）

`Shortcuts`の`omni_box_shortcuts`の1行を1行とする（`id`はGUIDの文字列で、`shortcut_id`とする）。行は、アドレスバーに打った文字列（`text`）と、その候補から選んだURL（`url`）の組である。同じ組を選び直すと`number_of_hits`が増え、`last_access_time`（`webkit_us`、時刻軸）が進む。`fill_into_edit`・`contents`・`description`は候補の表示の文字列、`contents_class`・`description_class`はその書式（位置と書式の組の並びの文字列）、`transition`・`type`・`document_type`は数値のまま格納する。`document_type`は版2の列で、版1のファイルではnullである。

### Chromiumのよく見るページ（chromium_top_sites）

`Top Sites`の`top_sites`の1行を1行とする（`url`・`url_rank`・`title`）。新しいタブのページに並べるページであり、時刻軸を持たない。表は版4（Chrome 73以降）からで、`table_versions`は`{since: 4}`とする。版3以前のファイルは表が`thumbnails`であり、`chromium_top_sites_thumbnails`が読む。

### Chromiumの版3以前のよく見るページ（chromium_top_sites_thumbnails）

版3以前（Chrome 72以前）の`Top Sites`は、ページのサムネイルを持つ`thumbnails`の表である。版4へ上げるときにChromiumは`url`・`url_rank`・`title`・`redirects`を`top_sites`へ写し、`thumbnails`を消して、`url_rank`が-1の行も消す（`components/history/core/browser/top_sites_database.cc`）。`thumbnails`の1行を1行とし、`table_versions`は`{before: 4}`とする。

| カラム名         | 元               | 内容                                                                 |
| ---------------- | ---------------- | -------------------------------------------------------------------- |
| `url`・`title`   | 同名             | TEXT                                                                 |
| `url_rank`       | 同名             | INTEGER。0始まりの並び。-1は固定したページ（`last_forced`を持つ）    |
| `thumbnail`      | 同名             | BLOB（JPEG）。他のBLOBと同じく16進で格納する。null許容               |
| `redirects`      | 同名             | TEXT。このURLへ転送されたURLの空白区切りの並び（書かれたまま）       |
| `boring_score`   | 同名             | REAL。サムネイルの単調さ（1.0が最も単調）                            |
| `good_clipping`・`at_top`・`load_completed` | 同名 | INTEGER（0/1）。サムネイルを撮ったときの状態              |
| `last_updated`   | 同名             | 時刻（`webkit_us`）。サムネイルを撮った時刻                          |
| `last_forced`    | 同名             | 時刻（`webkit_us`）。固定したページを最後に固定した時刻。固定していなければ0でnull |

`last_forced`は版3で加えた列で、版2以前のファイルではnullである。版2以前のファイルは、Chromiumが開くと消して作り直す。時刻はパターンBとする。`last_updated`は、Chromiumがサムネイルの撮影の記録（`ThumbnailScore`の`time_at_snapshot`）として書く時刻である。サムネイルを持たない行（Chromiumが最初から並べるページ等）にも値があり、その意味はソースで確かめていない。

### Chromiumのファビコン（chromium_favicons・chromium_favicon_bitmaps）

`Favicons`は、ページからアイコンへの対応（`icon_mapping`）、アイコン（`favicons`）、アイコンの大きさごとの画像（`favicon_bitmaps`）の3つの表を持つ。ページからアイコン、アイコンから画像はそれぞれ1対多であり、結合を1段に保つため、対応と画像を別のCapabilityとする。両者は`icon_id`で結べる。履歴を消しても`Favicons`の行は残ることがあり、`page_url`は履歴に無いページを示すことがある。ただし対応は訪問を意味するとは限らない。訪問で取得したアイコン（Chromiumの`ON_VISIT`）のほか、訪問なしに必要なときに取得したアイコン（`ON_DEMAND`）の対応もある。`icon_url`はアイコンの画像の場所であり、CDN等の別のホストのこともあるので、アイコンのホストへの訪問を示さない。

`chromium_favicons`は`icon_mapping`の1行を1行とし、`favicons`を`icon_id = favicons.id`で外部結合して`url`を`icon_url`、`icon_type`を加える（`id`は`mapping_id`）。`page_url_type`は版9（2025年）の列で、それより前のファイルではnullである。時刻軸を持たない。

`chromium_favicon_bitmaps`は`favicon_bitmaps`の1行を1行とし、同じく`favicons`から`icon_url`・`icon_type`を加える（`id`は`bitmap_id`）。`image_data`（PNG）は他のBLOBと同じく16進で格納する。時刻は`last_updated`と`last_requested`で、パターンBとする。`ON_VISIT`の画像は`last_updated`に取得して書いた時刻を持ち、`last_requested`は0である。`ON_DEMAND`の画像は`last_updated`が常に0で、`last_requested`に最後に使った時刻を持つ。`ON_VISIT`の画像を期限切れにしたときも`last_updated`は0になる。0はnullになる（本節「列の変換規則」）。

### Chromiumのアドレスバーの予測（chromium_network_action_predictor）

`Network Action Predictor`の`network_action_predictor`の1行を1行とする（`id`はGUIDの文字列で、`predictor_id`とする）。行は、アドレスバーに打った文字列（`user_text`）と、そのとき候補に出したURL（`url`）の組である。打つ途中の文字列（`g`・`go`・`goo`等）ごとに行ができる。Chromiumは、ページを開いたときに、その候補が開いたURLなら`number_of_hits`を、そうでなければ`number_of_misses`を増やし、次の先読みの判断に使う（`chrome/browser/predictors/autocomplete_action_predictor.cc`）。`url`は候補であり、開いたとは限らない。時刻軸を持たない。このファイルは`meta`表を持たず、`db_version`はnullである。同じファイルの他の表（`resource_prefetch_predictor_*`・`lcp_critical_path_predictor*`）は、ページの副リソースの先読みのためのprotobufであり、読まない（12章）。

### ChromiumのDIPS（chromium_dips_bounces・chromium_dips_popups）

`DIPS`は、Chromiumがバウンスによる追跡を抑える（Bounce Tracking Mitigations）ために、サイト（登録可能なドメイン）ごとに記録するデータベースである（`content/browser/btm/btm_database.cc`）。時刻はすべて`webkit_us`である。

`chromium_dips_bounces`は`bounces`の1行を1行とする（`site`）。時刻の列は版で変わり、カタログは版1〜11の列の和を持つ。

| 列 | 内容 | 版 |
| --- | --- | --- |
| `first_user_activation_time`・`last_user_activation_time` | そのサイトのページで利用者が最初・最後に操作した（クリック・キー入力等）時刻 | 版9以降（版8までは`first_user_interaction_time`・`last_user_interaction_time`の名前） |
| `first_bounce_time`・`last_bounce_time` | そのサイトを経由する転送（バウンス）を最初・最後に見た時刻 | 版2以降（版1は`first_stateless_bounce_time`・`last_stateless_bounce_time`の名前） |
| `first_stateful_bounce_time`・`last_stateful_bounce_time` | ストレージに書いたバウンスの時刻 | 版9まで |
| `first_site_storage_time`・`last_site_storage_time` | そのサイトがストレージに書いた時刻 | 版9まで |
| `first_web_authn_assertion_time`・`last_web_authn_assertion_time` | そのサイトでWebAuthnの認証をした時刻 | 版3以降 |

`chromium_dips_popups`は`popups`の1行を1行とする（版4以降）。ページ（`opener_site`）がポップアップのサイト（`popup_site`）を開いた組であり、`last_popup_time`（時刻軸）・`access_id`・`is_current_interaction`・`is_authentication_interaction`を数値のまま格納する。

### Chromiumの検索エンジン（chromium_keywords）

`Web Data`の`keywords`の1行を1行とする（`id`は`keyword_id`）。行は、アドレスバーで使える検索エンジンとサイト内検索（`@ブックマーク`等の組み込みを含む）である。`chromium_search_terms`の`keyword_id`はこの`keyword_id`を指し、同じ`profile`の行で結べる。時刻は`date_created`・`last_modified`・`last_visited`で、パターンBとする。版77以降は`webkit_us`、版76以前は`unix_s`である（Chromiumは版77への移行でUnixの秒をWindows起点のマイクロ秒に直した。`components/search_engines/keyword_table.cc`の`MigrateToVersion77IncreaseTimePrecision`）。カタログはこの3列に`time_before: {version: 77, time: unix_s}`を宣言する。組み込みの検索エンジンは`date_created`が0（null）のことがある。`url_hash`（版の新しいファイルの列）は他のBLOBと同じく16進で格納する。`prepopulate_id`・`starter_pack_id`・`is_active`等は数値のまま格納する。

### Chromiumの住所（chromium_addresses・chromium_address_tokens）

`Web Data`は、オートフィルの住所を版ごとに次の表に持つ。

| 版        | 表                                                                                                   | Capability |
| --------- | ---------------------------------------------------------------------------------------------------- | ---------- |
| 112以前   | `autofill_profiles`と、`guid`で結ぶ`autofill_profile_names`・`_emails`・`_phones`・`_addresses`・`_birthdates`・`autofill_profiles_trash`（下記「Chromiumの版112以前の住所」） | `chromium_autofill_profiles` |
| 120以前   | `server_addresses`と`server_address_metadata`（Google Paymentsの住所。下記「ChromiumのGoogle Paymentsの住所」） | `chromium_server_addresses` |
| 107〜133  | `contact_info`（アカウントの住所）・`local_addresses`（端末の住所、版113から）と、それぞれの`*_type_tokens` | 本節 |
| 134以降   | `addresses`と`address_type_tokens`                                                                   | 本節 |

版113でChromiumは`autofill_profiles`の行を`local_addresses`へ写して古い表を空にし、版114で消した。版134では`contact_info`を`addresses`に改名し、`local_addresses`の行を写して消した。1つの住所は1つの表にだけある（同じ住所を2つの表に重ねて持たない）。Edgeの`Web Data`は、さらに`edge_server_addresses`・`edge_server_addresses_type_tokens`を持つ（版132の`contact_info`と同じ列。意味は公開されておらず、手元の標本はすべて0行）。

`chromium_addresses`は`addresses`・`local_addresses`・`contact_info`・`edge_server_addresses`（カタログの`tables`、`table_versions`は`{since: 107}`）の1行を1行とし、`source_table`に表の名前を持つ。時刻は`use_date`・`date_modified`（`unix_s`）と、版132〜144のファイルだけが持つ`use_date2`・`use_date3`（2番目・3番目に新しい使用の時刻。機能が有効なときだけ値を持つ）で、パターンBとする。`record_type`（ローカルかアカウントの住所か）・`initial_creator_id`・`last_modifier_id`（版110〜148）は数値のまま格納する。`record_type`は版134以降の`addresses`だけが持ち、それより前の表の行ではnullとする（Chromiumは版134の移行で`contact_info`の行を1、`local_addresses`の行を0としたが、ファイルに無い値を表の名前から作らない。どちらの表かは`source_table`で分かる）。

`chromium_address_tokens`は`address_type_tokens`・`local_addresses_type_tokens`・`contact_info_type_tokens`・`edge_server_addresses_type_tokens`（`table_versions`は`{since: 107}`）の1行を1行とし、`source_table`に表の名前を持つ。`type`はChromiumの`FieldType`の番号（氏名・番地・郵便番号・電話番号等）で、数値のまま格納する。`value`はその項目の値、`verification_status`は数値、`observations`（BLOB、版117以降）は16進で格納する。時刻軸を持たない。住所の行とは`guid`で結べる（同じファイルの、対応する表の行）。

### Chromiumの版112以前の住所（chromium_autofill_profiles）

版112以前の`Web Data`の`autofill_profiles`の1行を1行とする（カタログの`format: autofill_profiles`、`table_versions`は`{before: 114}`）。列は`autofill_profiles`の各版の列の和（`guid`・`company_name`・`street_address`・`dependent_locality`・`city`・`state`・`zipcode`・`sorting_code`・`country_code`・`origin`・`language_code`・`use_count`・`label`（版93以降）・`disallow_settings_visible_updates`（版96以降）・`validity_bitfield`・`is_client_validity_states_updated`（版99以前））である。時刻は`use_date`・`date_modified`（`unix_s`）で、パターンBとする。`origin`はその住所を取り込んだフォームのURLか`Chrome settings`である。

`guid`で結ぶ表の行は、次のJSONの列に、その`guid`の行の配列（`rowid`の順）として入れる。配列の要素は、その表の`guid`以外の列を元の名前のまま持つオブジェクトであり、値は「列の変換規則」で変換する。表がファイルに無ければnull、表はあるがその`guid`の行が無ければ`[]`とする。

| カラム               | 表                            | 版                                                         |
| -------------------- | ----------------------------- | ---------------------------------------------------------- |
| `names`              | `autofill_profile_names`      | 全版（列は版88・92で増えた）                               |
| `emails`             | `autofill_profile_emails`     | 全版                                                       |
| `phones`             | `autofill_profile_phones`     | 全版                                                       |
| `structured_address` | `autofill_profile_addresses`  | Chrome 86ごろ以降（番地・建物・部屋等の項目と、項目ごとの`*_status`。列は版90・91で増えた） |
| `birthdates`         | `autofill_profile_birthdates` | 版102以降                                                  |

これらの表は主キーを持たず、1つの住所に複数の行（複数のメールアドレス等）を持てる。Chromium自身は先頭の行だけを使うが、すべての行を入れる。

`in_trash`は、`guid`が`autofill_profiles_trash`（版98以前。端末で消したが同期に反映していない住所）にあれば1、表はあるが無ければ0、表が無ければnullとする。

`autofill_profiles`に無い`guid`が`autofill_profiles_trash`や上記の表にあれば、その`guid`も1行とする。`guid`はその値を持ち、`autofill_profiles`の他の列はnullとする。このとき`source_table`・`row_id`は、`autofill_profiles_trash`・`autofill_profile_names`・`_emails`・`_phones`・`_addresses`・`_birthdates`の順で最初にその`guid`がある表の名前と、その表での最初の`rowid`とする。`autofill_profiles`の行の`source_table`は`autofill_profiles`である。`autofill_profiles_trash`・上記の表の行で、`guid`が文字列として読める値でない（BLOB・数値・UTF-8として読めないTEXT・null）ものは住所に結べないため、その行だけで1行とする。`guid`はnullとし、元の値は「列の変換規則」どおり`details`に残す。その行の値はその表のJSONの列（`autofill_profiles_trash`では`in_trash`の1）に入れ、`source_table`・`row_id`はその表と`rowid`とする。

版113のファイルは`autofill_profiles`を持つが、行は`local_addresses`へ移されて空である。

### Edgeの住所の拡張（chromium_address_edge_extended）

Edgeの`Web Data`の`autofill_profile_edge_extended`の1行を1行とする（ADR-0148）。Chromeのファイルは表を持たないため、カタログの`table_optional`で、表の無いファイルを警告せずに0件とする。列は`guid`・`date_of_birth_day`・`date_of_birth_month`・`date_of_birth_year`（いずれも文字列。一部だけ値を持つことがある）・`source`・`source_id`・`digital_id_category`で、書かれたまま格納する。`guid`で`chromium_addresses`の住所と1対1で結べる。時刻軸を持たない。`source`・`source_id`・`digital_id_category`の意味は公開されていない（12章）。

### ChromiumのGoogle Paymentsの住所（chromium_server_addresses）

版120以前の`Web Data`の`server_addresses`の1行を1行とし、`server_address_metadata`を`server_addresses.id = server_address_metadata.id`で外部結合して`use_count`・`use_date`・`has_converted`を加える（`table_versions`は`{before: 121}`）。`id`は`address_id`とする。列は`company_name`・`street_address`・`address_1`〜`address_4`・`postal_code`・`sorting_code`・`country_code`・`language_code`・`recipient_name`・`phone_number`である。時刻は`use_date`で、他の住所の時刻（秒）と違い、1601-01-01からのマイクロ秒（`webkit_us`）である。パターンAとする。

### ChromiumのHSTSの記録（chromium_transport_security）

`TransportSecurity`（JSON）は、HTTPSの応答で`Strict-Transport-Security`ヘッダーを送ったホストの記録である。履歴に残らない、ページの中で読み込んだ別のホストも記録される。場所はWindowsのChrome 98以降が`Network/TransportSecurity`、それより前と他のOSが`TransportSecurity`で、両方を読む。

ファイルの形は2つある。

| 形   | 書いた版            | 内容                                                                                                   |
| ---- | ------------------- | ------------------------------------------------------------------------------------------------------ |
| 版2  | Chrome 85以降       | `{"version": 2, "sts": [...], "expect_ct": [...]}`。`sts`の項目は`host`・`sts_include_subdomains`・`sts_observed`・`expiry`・`mode`。`expect_ct`の項目（Chrome 85〜109）は`host`・`expect_ct_observed`・`expect_ct_expiry`・`expect_ct_enforce`・`expect_ct_report_uri`とネットワークの分離キー（`nik`、Chrome 108ごろから`nak`） |
| 版1  | Chrome 84以前       | `version`を持たず、ハッシュしたホストをキーとするオブジェクト。値はSTSの項目と、Chrome 71以前は公開鍵の固定（`pkp_include_subdomains`・`pkp_observed`・`dynamic_spki_hashes_expiry`・`dynamic_spki_hashes`・`report-uri`）、2017年以降は`expect_ct`のオブジェクト（版2の`expect_ct`の項目と同じ名前の値） |

1つの項目を1行とする。`row_id`はファイルの中で行を作った順の0始まりの番号である。

- 版2: `sts`の各項目（`record_kind`は`sts`）、続いて`expect_ct`の各項目（`expect_ct`）を1行とする
- 版1: 各キーを1行（`legacy`）とし、STS・公開鍵の固定・Expect-CTの値を1行に持つ
- `version`が2以外の数のファイルは読まず、`W_BROWSER_JSON_INVALID`とする

| カラム                       | 型      | 内容                                                                                   |
| ---------------------------- | ------- | -------------------------------------------------------------------------------------- |
| `record_kind`                | TEXT    | `sts` / `expect_ct` / `legacy`（上記）                                                   |
| `host_hash`                  | TEXT    | 版2の項目の`host`、版1のキー（書かれたまま）                                           |
| `host`                       | TEXT    | null許容。`host_hash`に一致したホスト名（下記）                                       |
| `mode`                       | TEXT    | `force-https`・`default`                                                               |
| `sts_include_subdomains`     | INTEGER | 0/1                                                                                    |
| `sts_observed`               | 時刻    | `unix_s`。そのホストからヘッダーを受け取った最後の時刻                                 |
| `expiry`                     | 時刻    | `unix_s`。STSの期限                                                                     |
| `pkp_include_subdomains`     | INTEGER | 0/1（版1）                                                                             |
| `pkp_observed`               | 時刻    | `unix_s`（版1）                                                                        |
| `dynamic_spki_hashes_expiry` | 時刻    | `unix_s`（版1）                                                                        |
| `dynamic_spki_hashes`        | TEXT    | JSONの配列（版1）                                                                      |
| `report_uri`                 | TEXT    | 版1の`report-uri`                                                                      |
| `expect_ct_observed`         | 時刻    | `unix_s`                                                                               |
| `expect_ct_expiry`           | 時刻    | `unix_s`                                                                               |
| `expect_ct_enforce`          | INTEGER | 0/1                                                                                    |
| `expect_ct_report_uri`       | TEXT    |                                                                                        |
| `network_anonymization_key`  | TEXT    | 版2の`expect_ct`の項目の`nik`・`nak`の値（JSON）                                       |

時刻を2つ以上持つためパターンBとする。列に無いキー（版1の古い別名`include_subdomains`・`created`等）は`details.undeclared_keys`に入れる。

**`host`の求め方:** `host_hash`は、小文字にしたホスト名をDNSのワイヤ形式（ラベルごとに長さの1バイトと文字、最後に0の1バイト）にしたバイト列のSHA-256を、パディング付きの標準のbase64にしたものである（`www.google.com`は`5EdUoB7YUY9zZV+2DkgVXgho8WUvp+D+6KpeUOhNQIM=`）。元に戻せないため、同じプロファイルの`History`の`urls.url`のホストと、`Network/Cookies`・`Cookies`の`host_key`（先頭の`.`を除く）を同じ方法でハッシュし、一致したものを`host`とする。一致しなければnullとする。候補は小文字にし、末尾の`.`を1つだけ除いてからハッシュする（Chromiumも末尾の`.`が1つの名前を同じバイト列にする）。Chromiumがハッシュしない名前（`.`で区切ったラベルが空か63文字を超える、全体が254文字を超える、英小文字・数字・`-`・`_`以外を含む、ラベルが英数字・`-`・`_`以外で始まる、最後のラベルが英数字で始まらない）は候補にしない。データベースは他のSQLiteと同じく作業用のコピーで読む。読めないデータベースは`W_BROWSER_DATABASE_UNREADABLE`を記録して候補を出さず、読めた他のデータベースの候補で`host`を求める（行は残す）。

Chromiumは、ヘッダーを受け取るたびに`sts_observed`と`expiry`を更新し、ファイルは最大10分ごとと終了時に書く。`max-age=0`のヘッダーを受け取った項目は消える。期限の切れた項目は、次に参照されるまでファイルに残る。STSの記録はネットワークで分離されない（`network_anonymization_key`は`expect_ct`の項目だけが持つ）。

### Chromiumのコンテンツ設定と許可の操作（chromium_content_settings・chromium_permission_actions）

`Preferences`（JSON）の`profile.content_settings`は、サイトごとの設定とカウンターを持つ。`Secure Preferences`には無い（標本のすべて）ため、`Preferences`だけを読む。

**`chromium_content_settings`** は`profile.content_settings.exceptions.<種類>.<"primary,secondary">`の値（オブジェクト）の1つを1行とする。種類は版とEdgeで増える（約130あり、1つのプロファイルで値を持つのは20種類ほど）ため、名前で絞らずすべて読む。`row_id`は、種類、続いてキーの、ファイルの中の順の0始まりの番号である。

- キーは最初の`,`で分けて`primary_pattern`・`secondary_pattern`とする（Chromiumは`primary + "," + secondary`と書き、`,`で分けて読む）。`,`が無ければキー全体を`primary_pattern`とし、`secondary_pattern`はnullとする
- `exceptions`の下の値のうちオブジェクトでないもの（`has_migrated_local_network_access: true`等の移行の印）は種類ではないので行にしない。種類の下の値がオブジェクトでないものも行にしない。どちらも警告しない。`exceptions`がオブジェクトでなければ、このCapabilityではファイルを読まず`W_BROWSER_JSON_INVALID`とする
- `exceptions`と`permission_actions`以外の`content_settings`のキー（`pref_version`・`enable_quiet_permission_ui`等）は格納しない

| カラム              | 型      | 内容                                                                                                           |
| ------------------- | ------- | -------------------------------------------------------------------------------------------------------------- |
| `content_type`      | TEXT    | 種類（`site_engagement`・`notifications`・`edge_…`等。書かれたまま）                                           |
| `primary_pattern`   | TEXT    | キーの`,`より前                                                                                                |
| `secondary_pattern` | TEXT    | null許容。キーの最初の`,`より後                                                                                |
| `setting`           | TEXT    | `setting`のJSON（10.11「列の変換規則」のJSON列）。許可の種類は整数（`1`）、エンゲージメントやメタデータの種類はオブジェクト。数値は書かれた桁のまま |
| `lifetime`          | INTEGER | null許容。設定の有効な長さ（マイクロ秒の整数。時刻ではなく期間）。ファイルは10進の文字列で持ち、桁から整数にする |
| `model`             | INTEGER | null許容。セッションのモデル（番号のまま）                                                                    |
| 時刻                | 時刻    | `last_modified`・`expiration`・`last_used`・`last_visit`（`webkit_us`の10進の文字列）と、`setting`の中の3つ（下記） |

`setting`の中の時刻は、`site_engagement`の`lastEngagementTime`・`lastShortcutLaunchTime`（列は`last_engagement_time`・`last_shortcut_launch_time`）と、`media_engagement`の`lastMediaPlaybackTime`（`last_media_playback_time`）である。`base::Time::ToInternalValue()`の値を持つJSONの浮動小数（`1.3363300264170952e+16`・`13363300264170952.0`の形）で、`webkit_us`として扱う。「変換は整数で行う」の規則に従い、数値の10進表記の桁からマイクロ秒の整数にして（`Decimal`で読み、マイクロ秒より下は捨てる）、浮動小数を経ない。0は「時刻なし」である。他の種類の`setting`の中の値は、JSONに残すだけである。

時刻を2つ以上持つためパターンBとする。列にないキー（`decided_by_related_website_sets`・`autorevocation_bypassed_by_user`等）は`details.undeclared_keys`に入れる。`last_modified`は項目を最後に書いた時刻であり、エンゲージメントやメタデータの種類ではブラウザが自分で更新するため、利用者の判断の時刻とは限らない。`setting`の中の3つの時刻が使用の時刻である。`last_used`・`last_visit`・`model`は標本のすべてに無く、合成のファイルで確かめる。

**`chromium_permission_actions`** は`profile.content_settings.permission_actions.<種類>`の配列の1項目を1行とする。サイトは記録されない。Chromiumは、ある種類へ新しい操作を記録するときに、その種類の配列から90日より古い項目を捨てる（他の種類の配列は整理しない）ため、90日より古い行も残り得る。読み取りでは年齢で除外しない。`row_id`は、種類、続いて配列の順の0始まりの番号である。オブジェクトでない項目と、配列でない種類は行にしない。

| カラム               | 型      | 内容                                                                                   |
| -------------------- | ------- | -------------------------------------------------------------------------------------- |
| `content_type`       | TEXT    | 種類（`notifications`・`camera_stream`・`mic_stream`・`local_network`等）              |
| `permission_action`  | INTEGER | 利用者の操作（`PermissionAction`の番号のまま、下記。共通の列名`action`は予約されているため、この名前にする）                                   |
| `prompt_disposition` | INTEGER | null許容。確認の出し方（`PermissionPromptDisposition`の番号のまま、下記）。M96で加わり、それより前はnull |
| `time`               | 時刻    | `webkit_us`の10進の文字列。操作の時刻                                                  |

時刻は1つなのでパターンAとする。番号は`components/permissions/permission_uma_util.h`・`permission_uma_constants.h`の定義であり、格納は番号のまま、名前に変えない（10.11「列の変換規則」）。

`permission_action`の番号:

| 番号 | 名前 |
| ---- | ---- |
| 0 | GRANTED |
| 1 | DENIED |
| 2 | DISMISSED |
| 3 | IGNORED |
| 4 | REVOKED |
| 5 | GRANTED_ONCE |

`prompt_disposition`の番号（14は欠番）:

| 番号 | 名前 |
| ---- | ---- |
| 0 | NOT_APPLICABLE |
| 1 | ANCHORED_BUBBLE |
| 2 | LOCATION_BAR_RIGHT_STATIC_ICON |
| 3 | LOCATION_BAR_RIGHT_ANIMATED_ICON |
| 4 | MODAL_DIALOG |
| 5 | MINI_INFOBAR |
| 6 | LOCATION_BAR_LEFT_CHIP |
| 7 | NONE_VISIBLE |
| 8 | CUSTOM_MODAL_DIALOG |
| 9 | LOCATION_BAR_LEFT_QUIET_CHIP |
| 10 | MESSAGE_UI |
| 11 | LOCATION_BAR_LEFT_QUIET_ABUSIVE_CHIP |
| 12 | LOCATION_BAR_LEFT_CHIP_AUTO_BUBBLE |
| 13 | ELEMENT_ANCHORED_BUBBLE |
| 15 | MESSAGE_UI_LOUD |
| 16 | LOCATION_BAR_LEFT_QUIET_ICON |

### Firefoxの履歴（firefox_visits・firefox_places・firefox_input_history）

`firefox_visits`は`moz_historyvisits`の1行を1行とし、`moz_places`を`place_id`で外部結合して`url`・`title`を加える（`id`は`visit_id`）。`firefox_places`は`moz_places`の1行を1行とする（`id`は`place_id`）。`firefox_input_history`は`moz_inputhistory`の1行を1行とし、`moz_places`から`url`・`title`を加える。`moz_inputhistory`はアドレスバーに打った文字列（`input`）と、選んだURLの組である。時刻軸を持たない。

### Firefoxのダウンロード（firefox_downloads）

Firefox 26以降は、ダウンロードを`places.sqlite`の`moz_annos`（ページの注釈）に記録する。`moz_anno_attributes.name`が`downloads/destinationFileURI`の注釈を1行とし、同じ`place_id`の`downloads/metaData`の注釈を加える。`moz_places`から`url`・`title`を加える。

| カラム名               | 元                                         | 内容                                                         |
| ---------------------- | ------------------------------------------ | ------------------------------------------------------------ |
| `place_id`             | `moz_annos.place_id`                       | INTEGER                                                      |
| `url`・`title`         | `moz_places`                               | TEXT。null許容                                               |
| `destination_file_uri` | `destinationFileURI`の`content`            | TEXT（`file:///`のURIのまま）                                |
| `meta_data`            | `metaData`の`content`                      | TEXT（JSON object。`state`・`endTime`・`fileSize`等）。null許容。JSONとして読めなければnullとし、元の文字列を`details.meta_data_raw`に残す |
| `date_added`           | `destinationFileURI`の`dateAdded`          | 時刻（`unix_us`）                                            |
| `end_time`             | `metaData`の`content`の`endTime`           | 時刻（`unix_ms`）                                            |

`row_id`は`destinationFileURI`の注釈の`rowid`である。Firefox 25以前の`downloads.sqlite`は`firefox_legacy_downloads`が読む。

### Firefox 25以前のダウンロード（firefox_legacy_downloads）

Firefox 25以前は、ダウンロードを`downloads.sqlite`の`moz_downloads`に記録する。1行を1行とする（`id`は`download_id`）。`db_version`は`PRAGMA user_version`（Firefox 25では9）である。

| カラム名                | 元                     | 内容                                                         |
| ----------------------- | ---------------------- | ------------------------------------------------------------ |
| `download_id`           | `id`                   | INTEGER                                                      |
| `name`                  | 同名                   | TEXT。保存したファイルの名前                                 |
| `source`・`referrer`    | 同名                   | TEXT。取得元のURLと参照元のURL                               |
| `target`・`temp_path`   | `target`・`tempPath`   | TEXT。保存先（`file:///`のURIのまま）と作業中のファイルのパス |
| `state`                 | 同名                   | INTEGER（数値のまま。1が完了等）                             |
| `entity_id`             | `entityID`             | TEXT。再開のための識別子                                     |
| `curr_bytes`・`max_bytes` | `currBytes`・`maxBytes` | INTEGER。受け取った量と全体の大きさ（-1は不明）            |
| `mime_type`・`preferred_application`・`preferred_action` | `mimeType`・`preferredApplication`・`preferredAction` | TEXT・TEXT・INTEGER。開き方の設定 |
| `auto_resume`           | `autoResume`           | INTEGER                                                      |
| `guid`                  | 同名                   | TEXT                                                         |
| `start_time`・`end_time` | `startTime`・`endTime` | 時刻（`unix_us`、PRTime）                                   |

版を上げるたびに列を加えたので、古い版のファイルに無い列はnullとする（`referrer`は版3、`entityID`は版4、`tempPath`は版5、`currBytes`・`maxBytes`は版6、`mimeType`等は版7、`autoResume`は版8、`guid`は版9から。`toolkit/components/downloads/nsDownloadManager.cpp`）。時刻はパターンBとする。表が無いファイルは`W_BROWSER_TABLE_ABSENT`とする。

### Firefoxのブックマーク・Cookie・フォーム履歴（firefox_bookmarks・firefox_cookies・firefox_form_history）

各表の1行を1行とする。`moz_bookmarks`は`fk`で`moz_places`を外部結合して`url`を加え、`id`は`bookmark_id`、`fk`は`place_id`、`parent`は`parent_id`とする。`type`（1がブックマーク、2がフォルダ、3が区切り）は数値のまま格納する。`moz_cookies`の`id`は`cookie_id`、`moz_formhistory`の`id`は`entry_id`とする。`moz_cookies`の`expiry`は、`PRAGMA user_version`が16以上のファイルではミリ秒（`unix_ms`）、15以下では秒（`unix_s`）である（Firefoxは版15から16への移行で`UPDATE moz_cookies SET expiry = expiry * 1000`を実行する。`netwerk/cookie/CookiePersistentStorage.cpp`）。カタログは`time: unix_ms`に`time_before: {version: 16, time: unix_s}`を宣言する。`updateTime`はPRTime（`unix_us`）である。

### Firefoxのログイン（firefox_logins）

`logins.json`の`logins`の各要素を1行とする（`id`は`login_id`）。`encryptedUsername`・`encryptedPassword`は`key4.db`の鍵で暗号化されたBase64の文字列であり、そのまま格納する。隣に`decrypted_username`・`decrypted_password`（TEXT。null許容）を加える。`--secrets`はこのプロファイルに`primary_password`（空文字も有効）か`nss_key`のどちらかを与える（11章）。`primary_password`の場合は、同じプロファイルの`key4.db`で`password-check`を確認し、NSSの秘密鍵を解いてから各値のASN.1が示す3DES/AESを使う。`nss_key`の場合は`key4.db`を読まず、与えられた鍵を同じ方法で使う。鍵が無い・パスワードが合わない場合と、値ごとの復号失敗はChromiumと同じ3つのwarningに従い、暗号文を残す。タグを検証できないAES-GCM形式（`v10`の前置き、またはIVが12バイトの値）は開かず、`unsupported_format`とする。`--secrets`を指定しなければ復号を試みず、3つのwarningも記録しない。

`decrypted_with_unverified_key`（INTEGER。null許容）は、復号した値の鍵が確かめられたものかを示す。`primary_password`から導いた鍵（`password-check`で確かめたもの）で復号した値を持つ行は0、秘密ファイルが直接与えた`nss_key`で復号した値を持つ行は1、復号した値が無い行はnullである。NSSの値（3DES・AESのCBC）にはMACが無く、直接与えた鍵が正しいかをパディングだけでは確かめられないため（誤った鍵でも約1/256の値は有効なパディングになる）、1の行の復号した値は、正しい鍵で開いたものとは限らない。直接与えた鍵は、プロファイルの`logins.json`の、開ける形（ASN.1のCBC。下記のAES-GCM形式を除く）の空でない値がすべてパディングとUTF-8を通ったときだけ使う。1つでも通らなければ、そのプロファイルのどの値も復号しない（7章「ブラウザ復号素材の構築」、ADR-0128）。これは確認であって認証ではない。

カタログに無いキーは`details.undeclared_keys`に残す。`disabledHosts`（保存しないサイトの一覧）は`logins`の外にあり、`firefox_disabled_hosts`が読む。

### Firefox 50以前のパスワードを保存しないサイト（firefox_disabled_hosts）

`logins.json`の`disabledHosts`の配列の1要素を1行とし、`hostname`（TEXT）に値を格納する。パスワードの保存を尋ねられて「このサイトでは保存しない」を選んだサイトである。時刻を持たない。`row_id`は配列の0始まりの番号である。文字列でない要素は行にせず、警告しない。キーが無ければ0件とし、配列でなければ`logins`と同じく、このCapabilityではファイルを読まず`W_BROWSER_JSON_INVALID`とする。Firefox 51（Bug 1058438）で許可の`login-saving`へ移り（本節「Firefoxの許可」）、移す処理はFirefox 67で除かれた（Bug 1287137）。それ以降の`logins.json`も空の`disabledHosts`を持つことがある。

### Firefox 3.5〜31のログイン（firefox_signons・firefox_signons_disabled_hosts・firefox_signons_deleted_logins）

Firefox 3.5〜31は、保存したログインを`signons.sqlite`に記録する。Firefox 32で`logins.json`へ移り、`signons.sqlite`はプロファイルに残ることがある。`db_version`は`PRAGMA user_version`（Firefox 31では5）である。

- **`firefox_signons`** は`moz_logins`の1行を1行とする（`id`は`login_id`）。列の名前と変換は`firefox_logins`と同じで（`hostname`・`http_realm`・`form_submit_url`・`username_field`・`password_field`・`encrypted_username`・`encrypted_password`・`guid`・`enc_type`・`times_used`、時刻は`time_created`・`time_last_used`・`time_password_changed`の`unix_ms`のパターンB）、`decrypted_*`の列は持たない。`guid`は版2、`encType`は版3、時刻と`timesUsed`は版4から加えた列で、それより前の版のファイルではnullである。暗号文は`key3.db`の鍵によるもので、復号しない（12章）
- **`firefox_signons_disabled_hosts`** は`moz_disabledHosts`の1行を1行とする（`id`は`host_id`、`hostname`）。`firefox_disabled_hosts`と同じく、パスワードを保存しないサイトである。時刻を持たない
- **`firefox_signons_deleted_logins`** は`moz_deleted_logins`の1行を1行とする（`id`は`deleted_id`、`guid`、`time_deleted`（`unix_ms`、時刻軸））。ログインを削除した時刻を、削除したログインの`guid`とともに記録する（同期のための表）。表は版5から

表が無いファイルは、`moz_logins`・`moz_disabledHosts`では`W_BROWSER_TABLE_ABSENT`とする。`moz_deleted_logins`は`table_versions`を`{since: 5}`とする。

### Firefoxのアドオン（firefox_extensions）

`extensions.json`の`addons`の各要素を1行とする（`id`は`addon_id`）。`name`・`description`・`creator`は`defaultLocale`の値である。`type`（`extension`・`theme`・`locale`・`dictionary`等）でアドオンの種類を区別する。カタログに無いキーは`details.undeclared_keys`に残す。

### Firefoxのファビコン（firefox_favicons・firefox_favicon_icons）

`favicons.sqlite`は、アイコンのあるページ（`moz_pages_w_icons`）、アイコン（`moz_icons`。画像を1つ持つ）、両者の対応（`moz_icons_to_pages`）の3つの表を持つ。Chromiumと同じく、対応とアイコンを別のCapabilityとし、`icon_id`で結べる。

`firefox_favicons`は`moz_icons_to_pages`の1行を1行とし、`moz_pages_w_icons`を`page_id`で外部結合して`page_url`を、`moz_icons`を`icon_id`で外部結合して`icon_url`を加える。表は`WITHOUT ROWID`であり、`row_id`は主キー（`page_id`・`icon_id`）の順の0始まりの番号である（本節「共通カラム」）。時刻は`expire_ms`（`unix_ms`。対応の有効期限）で、古い版のファイルはこの列を持たずnullになる。

`firefox_favicon_icons`は`moz_icons`の1行を1行とする（`id`は`icon_id`）。`data`（画像）は16進で格納する。`width`がSVGの印の65535のものもそのまま格納する。時刻は`expire_ms`（アイコンの有効期限）である。`flags`は新しい版の列で、古い版のファイルではnullになる。

### Firefoxのセッション（firefox_sessions）

`sessionstore.jsonlz4`と、`sessionstore-backups/`の`recovery.jsonlz4`・`recovery.baklz4`・`previous.jsonlz4`・`upgrade.jsonlz4-*`を読む。各ファイルの、開いているウィンドウ（`windows`）と閉じたウィンドウ（`_closedWindows`）の各タブ（`tabs`）と、各ウィンドウの閉じたタブ（`_closedTabs`の`state`）を1行とする。

| カラム名        | 内容                                                                                   |
| --------------- | -------------------------------------------------------------------------------------- |
| `window_index`  | INTEGER。ファイルの中のウィンドウの0始まりの位置（`windows`、続けて`_closedWindows`の順） |
| `window_closed` | INTEGER（0/1）。閉じたウィンドウのタブなら1                                           |
| `tab_index`     | INTEGER。ウィンドウの`tabs`または`_closedTabs`の中の0始まりの位置                    |
| `tab_closed`    | INTEGER（0/1）。`_closedTabs`のタブなら1                                              |
| `url`・`title`  | TEXT。null許容。タブが表示していた項目（`entries`の`index`番目。`index`は1始まり）の値 |
| `entries`       | TEXT（JSON配列）。`entries`の各項目の`url`・`title`（戻る・進むの履歴）。元の順        |
| `pinned`・`hidden` | INTEGER（0/1）。null許容                                                            |
| `user_context_id` | INTEGER。null許容（コンテナのタブの番号）                                            |
| `user_typed_value` | TEXT。null許容。タブの`userTypedValue`。アドレスバーに打った文字列か、読み込むURIを指定して開いた新しいタブのURI |
| `user_typed_clear` | INTEGER。null許容。タブの`userTypedClear`。`userTypedValue`が設定された後に読み込みが始まっていれば1、始まっていなければ0 |
| `formdata`      | TEXT（JSON object）。null許容。タブの`formdata`（表示していたページのフォームの入力。`id`・`xpath`ごとの値と、フレームの`children`）。元の形のまま |
| `storage`       | TEXT（JSON object）。null許容。タブの`storage`（表示していたページのセッションストレージ。オリジンごとのキーと値。Firefoxはオリジンごとに既定で2048バイトまで保存する） |
| `last_accessed` | 時刻（`unix_ms`）。タブの`lastAccessed`                                                |
| `closed_at`     | 時刻（`unix_ms`）。閉じたタブの`closedAt`、閉じたウィンドウのタブはウィンドウの`closedAt` |

閉じたタブの1つの`closedAt`を戻る・進むの各項目に重ねない（1つのタブを閉じたことは1つの出来事である）。フォームの入力は、Firefox 28以前は`entries`の各項目に、Firefox 29以降はタブにある。読むファイル（`.jsonlz4`・`.baklz4`）はFirefox 56以降が書くものであり、タブの値だけを読む。ファイル全体の`session.startTime`・`session.lastUpdate`は`firefox_session_files`に格納する（タブの行に重ねない）。

### Firefoxのセッションのファイル（firefox_session_files）

`firefox_sessions`と同じファイルを読み、1つのファイルを1行とする（`row_id`は0）。値はファイル全体の`session`の値である。

| カラム名         | 元のキー               | 内容                                                         |
| ---------------- | ---------------------- | ------------------------------------------------------------ |
| `start_time`     | `session.startTime`    | 時刻（`unix_ms`）。そのセッション（ブラウザの起動）が始まった時刻 |
| `last_update`    | `session.lastUpdate`   | 時刻（`unix_ms`）。Firefoxがこのファイルの状態を書いた時刻   |
| `recent_crashes` | `session.recentCrashes` | INTEGER。null許容。続けて異常終了した回数                    |

`session`のその他のキーは`details.undeclared_keys`に残す。`session`を持たないファイルも、値をnullとして1行を作る。

### Firefoxの許可（firefox_permissions・firefox_origin_interactions）

`permissions.sqlite`は、サイトごとの許可（`moz_perms`）と、オリジンごとの最後の利用者の操作の時刻（`moz_origin_interactions`、版13以降）を持つ。`db_version`は`PRAGMA user_version`である。`moz_hosts`は版7（オリジンごとの`moz_perms`へ移した版）より前の表であり、`firefox_host_permissions`が読む（本節「Firefoxの版7より前の許可」）。

`firefox_permissions`は`moz_perms`の1行を1行とする（`id`は`permission_id`）。表は版7から（`table_versions`は`{since: 7}`）で、それより前のファイルは`moz_hosts`だけを持つ。`type`（`desktop-notification`・`camera`・`cookie`・`storageAccessAPI`等）は文字列、`permission`（1が許可、2が拒否等）・`expire_type`は数値のまま格納する。時刻は`expire_time`（期限）と`modification_time`（許可を書いた時刻）で、どちらも`unix_ms`のパターンBとする。`expire_time`が0（期限なし）はnullになる。利用者が許可・拒否を選んだもののほか、Firefoxが自動で書く許可（`storageAccessAPI`・拡張の`WebExtensions-unlimitedStorage`等）も含む。パスワードを「保存しない」を選んだサイトは、`type`が`login-saving`で`permission`が2の行である（Firefox 51以降。それより前は`logins.json`の`disabledHosts`（`firefox_disabled_hosts`）、Firefox 31以前は`signons.sqlite`の`moz_disabledHosts`（`firefox_signons_disabled_hosts`）。本節「Firefox 50以前のパスワードを保存しないサイト」）。

`firefox_origin_interactions`は`moz_origin_interactions`の1行を1行とし（`table_versions`は`{since: 13}`）、`origin`と`last_interaction_time`（`unix_ms`、時刻軸）を格納する。Firefoxは、ページで利用者が最初に操作した（クリック・キー入力等）ときに、そのオリジンの時刻を書き換える。プライベートブラウジングの操作は書かない。`origin`は書かれた文字列のまま格納し、属性の接尾辞（`^userContextId=1`等）を外したりまとめたりしない。Firefoxが属性を外して書くかは設定（`permissions.isolateBy.userContext`等）によるため、コンテナごとの行と属性の無い行が並ぶことがある（`GetOriginAttributesStripFlags`）。許可の無いオリジンの行は日に1回消すため、`moz_perms`に許可を持つオリジンの行だけが残る。版13へ上げたときに、その時点の`moz_perms`のすべてのオリジンへ、上げた時刻を書いている（`extensions/permissions/PermissionManager.cpp`）。多くのオリジンが同じ値を持つ場合、その値は操作の時刻ではなく版を上げた時刻である。

### Firefoxの版7より前の許可（firefox_host_permissions）

`moz_hosts`は、版7より前のホストごとの許可の表である（Firefox 41以前は版4。版5・版6はFirefox 42の開発中の版）。`moz_hosts`の1行を1行とする（`id`は`permission_id`）。

| カラム名                 | 元                     | 内容                                                         |
| ------------------------ | ---------------------- | ------------------------------------------------------------ |
| `permission_id`          | `id`                   | INTEGER                                                      |
| `host`                   | 同名                   | TEXT。ホスト名（オリジンではない）                           |
| `type`                   | 同名                   | TEXT。`firefox_permissions`と同じ                            |
| `permission`・`expire_type` | `permission`・`expireType` | INTEGER（数値のまま）                                  |
| `app_id`・`is_in_browser_element` | `appId`・`isInBrowserElement` | INTEGER。null許容                              |
| `expire_time`・`modification_time` | `expireTime`・`modificationTime` | 時刻（`unix_ms`）。0はnull                   |

古い版のファイルに無い列はnullとする（`expireType`・`expireTime`は版2、`appId`・`isInBrowserElement`は版3、`modificationTime`は版4から。版3から版4へ上げたときに既存の行の`modificationTime`は0になる）。時刻はパターンBとする。

行を持つのは次の2つである（`extensions/permissions/PermissionManager.cpp`）。

- 版4以前のファイル: `moz_hosts`がその時点の許可である
- 版7・版8のファイル: 版7へ上げるときにFirefoxは`moz_hosts`の行を`moz_perms`へ写し、古いFirefoxへ戻すために`moz_hosts`を残して印の表`moz_hosts_is_backup`を作る。`moz_hosts`の行は、版7へ上げた時点の写しである。版9へ上げるときに`moz_hosts`の行を消す

版9以降のファイルの`moz_hosts`は空であり（Firefoxは新しいファイルにも空の`moz_hosts`を作る）、0件となる。版5・版6のファイルは扱いを定めない（開発中の版だけが作った）。表が無いファイルは`W_BROWSER_TABLE_ABSENT`とする。

### FirefoxのLSNGより前のLocal Storage（firefox_webappsstore）

`webappsstore.sqlite`と`storage/ls-archive.sqlite`の`webappsstore2`の1行を1行とする。前者はFirefoxの古いLocal Storageのデータベースである。後者は、新しいLocal Storage（LSNG、下記「FirefoxのLocal Storage」）が初めて動いたときに前者の内容を写したもので、オリジンのデータをLSNGのデータベースへ移すたびにその行を消す。残っている行は、LSNGへ移していない古いデータである（`dom/localstorage/ActorsParent.cpp`）。

| カラム名            | 元の列             | 内容                                                       |
| ------------------- | ------------------ | ---------------------------------------------------------- |
| `origin_attributes` | `originAttributes` | TEXT。オリジンの属性（`^userContextId=1`等。無ければ空）   |
| `origin_key`        | `originKey`        | TEXT。オリジンを表すキー。ホスト名を1文字ずつ逆順にし、`.`・スキーム・ポートを`:`で続けた形（`moc.elpmaxe.:https:443`）のまま格納し、URLに直さない |
| `scope`             | `scope`            | TEXT。null許容                                             |
| `key`・`value`      | `key`・`value`     | TEXT。スクリプトのキーと値                                 |

時刻軸を持たない。

### FirefoxのLocal Storage（firefox_local_storage）

`storage/default/*/ls/data.sqlite`（オリジンごとのLSNGのデータベース）の`data`の1行を1行とする。データベースを写して開く手順は本節「SQLiteのファイルの読み方」と同じである。`db_version`は`PRAGMA user_version`（Firefoxの版の値。版5.0は80）である。

| カラム名            | 元                       | 内容                                                       |
| ------------------- | ------------------------ | ---------------------------------------------------------- |
| `origin`            | `database.origin`        | TEXT。null許容。オリジン（属性があれば`^`以降を含む）       |
| `key`               | `data.key`               | TEXT。スクリプトのキー                                     |
| `value`             | `data.value`             | TEXT。null許容。下記の手順で解いたスクリプトの値           |
| `utf16_length`      | `data.utf16_length`      | INTEGER。値のUTF-16の長さ                                  |
| `conversion_type`・`compression_type` | 同名   | INTEGER。値の形（下記）                                    |
| `last_access_time`  | `data.last_access_time`  | INTEGER。今のFirefoxは書かない列（版5.0へ上げたときに古い表の値を写す）で、元の値のまま格納する |
| `usage`・`last_vacuum_size` | `database`の同名  | INTEGER。null許容                                          |
| `last_vacuum_time`・`last_analyze_time` | `database`の同名 | 時刻（`unix_us`）。null許容。データベースを整理した時刻 |

- `value`は、`compression_type`が1ならSnappyで展開し、続けて`conversion_type`が1ならUTF-8、0ならUTF-16LE（スクリプトの文字列がUTF-16として正しくないときにFirefoxが選ぶ形）として読む（`dom/localstorage/LSValue.cpp`）。`compression_type`が0なら展開しない
- 展開できない値と、知らない`conversion_type`・`compression_type`の値はnullとし、格納された値の16進を`details.unparsed_value`に入れ、`W_BROWSER_LOCAL_STORAGE_VALUE_UNPARSED`を記録する。他の行は読む
- 展開した値が、宣言した形の文字として読めない（UTF-8として不正、対になっていないサロゲートを含むUTF-16）ときは、nullとし、展開したバイト列の16進を`details.undecodable_columns`に入れる（本節「列の変換規則」のTEXTと同じ扱い）
- `database`は1行を持つ。無い・空のときは`origin`以下の`database`の列をnullとする
- オリジンのディレクトリの名前（`https+++example.com`）は読まず、`database.origin`を使う

### Chromiumのセッション（chromium_session_navigations・chromium_session_commands）

ChromiumのSNSSのファイルを自前で読み、書かれたコマンドを1つずつ行にする（ADR-0094）。コマンドを再生してウィンドウ・タブの状態を組み立てることはしない。閉じたタブ・切り詰めた履歴のコマンドも、同じナビゲーションを書き直したコマンドも、そのまま行になる。形式の正本はChromiumのソース（`components/sessions/core/`の`command_storage_backend.cc`・`session_service_commands.cc`・`tab_restore_service_impl.cc`・`base_session_service_commands.cc`・`serialized_navigation_entry.cc`と`base/pickle.cc`。commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`）である。

読むファイルと種類（`file_kind`）は名前で決まる。

| ファイル（プロファイルからの相対パス）                          | `file_kind`   | コマンドの番号の体系 |
| --------------------------------------------------------------- | ------------- | -------------------- |
| `Sessions/Session_*`・`Sessions_Encrypted/Session_*`・`Current Session`・`Last Session` | `session`     | セッション           |
| `Sessions/Apps_*`・`Sessions_Encrypted/Apps_*`                  | `app`         | セッション           |
| `Sessions/Tabs_*`・`Sessions_Encrypted/Tabs_*`・`Current Tabs`・`Last Tabs` | `tab_restore` | 最近閉じたタブ       |

**ファイルの形:**

- 先頭8バイトは署名`SNSS`と版（32ビット、リトルエンディアン）である。版1・3・5を読み、`db_version`に版の10進を入れる。署名が違う・8バイトに満たない・他の版のファイルは読まずに`W_BROWSER_SESSION_INVALID`を記録する。0バイトのファイルは0件とし、警告しない
- 版1・3は、1つのコマンドが大きさ（16ビット。番号と中身の合計）、番号（8ビット）、中身である。大きさが0、または終わりを越えるコマンドに当たったらそこでやめ、それまでの行を残して`W_BROWSER_SESSION_INVALID`（`reason`にオフセット）を記録する。後ろのバイトから行を探さない
- 版5は、暗号文の大きさ（32ビット、リトルエンディアン）と、その長さのOSCrypt暗号文を並べる。プロファイルの`v10`・`v20`鍵で復号した先頭1バイトが番号、残りが版3と同じ中身である。`--secrets`なしはファイルから0件で`W_BROWSER_SESSION_ENCRYPTED`、指定したが鍵が無ければ0件で`W_BROWSER_DECRYPTION_KEY_UNAVAILABLE`、大きさが終わりを越えれば`W_BROWSER_SESSION_INVALID`とする。1つの暗号文の認証だけに失敗した場合は`W_BROWSER_DECRYPTION_FAILED`を記録し、その長さで次の暗号文へ進む
- 番号255は版3のマーカーで、行にしない。ファイルを開いた時点の状態を書いたコマンドの後に置かれ、その後ろに変更が追記される。マーカーより前のコマンドは`in_initial_state`を1、後ろは0とする。マーカーの無いファイル（版1、マーカーを書く前に途切れた版3）ではnullとする
- 中身は、固定の構造体（Cの構造体の配置。x86-64・arm64のアラインメント）か、`base::Pickle`（32ビットの長さの後に、4バイト境界にそろえた値が続く。文字列は32ビットの長さとUTF-8のバイト列、16ビットの文字列はUTF-16の単位数とUTF-16LEのバイト列）である。構造体の長さが合わない、Pickleの値が途中で尽きる等で、知っている番号のコマンドの必須の値を読めないときは、行を残してその値をnullとし、`W_BROWSER_SESSION_COMMAND_UNPARSED`を記録する

**共通の列:** 両Capabilityの行は、共通カラムに加えて次を持つ。`row_id`は、ファイルの中のコマンドの0始まりの位置（マーカーを含めて数える）である。2つのCapabilityの行は同じ番号の空間を持ち、`source_file`と`row_id`でファイルの中の順に並べ直せる。

| カラム名           | 内容                                                                                   |
| ------------------ | -------------------------------------------------------------------------------------- |
| `file_kind`        | TEXT。`session` / `app` / `tab_restore`                                                |
| `command_offset`   | INTEGER。コマンドの大きさの欄の、ファイルの先頭からのオフセット。`read_evidence_file`の`offset`に渡せる |
| `in_initial_state` | INTEGER（0/1）。null許容。上記                                                         |

**chromium_session_navigations:** ナビゲーションのコマンド（セッションの番号6・最近閉じたタブの番号1。中身は同じPickle）を1行とする。列はPickleの値の順で、Chromiumが読まずに捨てる値も格納する。古いChromiumが書かなかった後ろの値は、無ければnullとする。

| カラム名                   | 内容                                                                                  |
| -------------------------- | ------------------------------------------------------------------------------------- |
| `tab_id`                   | INTEGER。タブの番号（`SessionID`。ブラウザの起動ごとの値であり、同じファイルの中でだけ意味を持つ）。最近閉じたタブでは閉じたタブの番号 |
| `nav_index`                | INTEGER。タブの戻る・進むの履歴の中の位置                                             |
| `url`                      | TEXT。仮想URL（アドレスバーに出るURL）                                                 |
| `title`                    | TEXT。ページのタイトル                                                                |
| `page_state`               | TEXT（小文字の16進）。Blinkが直列化したページの状態（フォームの入力値・スクロール位置等を含む）。解いた値は`chromium_session_frames`・`chromium_session_form_controls`（下記「Chromiumのセッションのページの状態」） |
| `transition`               | INTEGER。遷移の種類とビット（`ui::PageTransition`）。数値のまま                       |
| `type_mask`                | INTEGER。ビット1がPOSTのデータを持つこと。数値のまま                                 |
| `referrer_url`             | TEXT                                                                                  |
| `obsolete_referrer_policy` | INTEGER。Chromiumが読まずに捨てる値                                                   |
| `original_request_url`     | TEXT                                                                                  |
| `is_overriding_user_agent` | INTEGER（0/1）                                                                        |
| `navigation_time`          | 時刻（`webkit_us`）。ナビゲーションの時刻                                              |
| `search_terms`             | TEXT。廃止された値（今のChromiumは空を書く）                                          |
| `http_status_code`         | INTEGER                                                                               |
| `referrer_policy`          | INTEGER。数値のまま                                                                   |
| `extended_info`            | TEXT（JSONオブジェクト。キー→値、元の順）                                             |
| `task_id`・`parent_task_id`・`root_task_id` | INTEGER                                                              |
| `children_task_ids`        | TEXT（JSON配列）。古いChromiumが書いた子のタスクの番号。今のChromiumは空を書く        |

Pickleの値の後ろに読み残したバイトがあれば、`details.unparsed_payload`（小文字の16進）に残す。UTF-8・UTF-16として読めない文字列は、本節「列の変換規則」のTEXTと同じく、nullとして`details.undecodable_columns`に入れる。

**chromium_session_commands:** ナビゲーションとマーカー以外のコマンドを1行とする。

| カラム名        | 内容                                                                                          |
| --------------- | --------------------------------------------------------------------------------------------- |
| `command_id`    | INTEGER。コマンドの番号                                                                       |
| `command`       | TEXT。null許容。Chromiumの定数名から`kCommand`を外した名前（`TabClosed`・`LastActiveTime`等）。番号の体系は`file_kind`で決まる。知らない番号はnull |
| `tab_id`        | INTEGER。null許容。コマンドが対象とするタブの番号                                             |
| `window_id`     | INTEGER。null許容。コマンドが対象とするウィンドウの番号                                       |
| `command_time`  | 時刻（`webkit_us`）。null許容。下表のコマンドだけが持つ                                       |
| `fields`        | TEXT（JSONオブジェクト）。null許容。中身を読んだ値。キーはChromiumの構造体のメンバー・変数の名前のsnake_caseで、読む順に並べる。トークン（タブのグループ・分割の番号）は32桁の小文字の16進、文字列の対応表はJSONオブジェクト |
| `payload`       | TEXT（小文字の16進）。中身のバイト列のすべて                                                  |

どの番号をどの名前で読み、どの値を`tab_id`・`window_id`・`command_time`に入れるかは、Runnerのコードのコマンドの表（`atoami/runners/browser/snss.py`）が正本である。時刻を持つのは次のコマンドである。

| `file_kind`              | コマンド                                   | `command_time`                         |
| ------------------------ | ------------------------------------------ | -------------------------------------- |
| `session`・`app`         | `TabClosed`（16）・`WindowClosed`（17）    | 閉じた時刻（`close_time`）             |
| `session`・`app`         | `LastActiveTime`（21）                     | タブが最後にアクティブになった時刻     |
| `tab_restore`            | `SelectedNavigationInTab`（4）             | タブを閉じた時刻（古い形の中身には無く、null） |
| `tab_restore`            | `Window`（9）・`WindowDeprecated`（3）     | ウィンドウを閉じた時刻（`WindowDeprecated`の古い形には無く、null） |
| `tab_restore`            | `CreateGroup`（13）・`CreateSplit`（15）   | タブのグループ・分割したタブを閉じた時刻 |

- 知らない番号（Edgeのセッションの39・40・44・50・131・132等）のコマンドは、`command`・`fields`をnullとして行を残し、`W_BROWSER_SESSION_UNKNOWN_COMMAND`（`reason`に`file_kind`と番号）を記録する。Chromiumが廃止して読まなくなった番号のうち名前の分かるもの（セッションの`SetWindowBounds`（1）・`SetWindowWorkspace`（22）・`SetTabGroupMetadata`（26））は、`command`に名前を入れ、`fields`はnullとし、警告しない
- 値の名前（ウィンドウの表示状態・種類、グループの色等）は数値のまま格納する

**Edgeのコマンド:** 行の`browser`が`edge`のファイルでは、次の番号をChromiumの表より先にEdgeの表で読む（ADR-0095）。Edgeのソースは公開されていないため、名前と値の意味は、Edge 156（156.0.4314.42）で操作を1つずつ行い、追記されたコマンドを比べた結果から付けたものである。名前は`Edge`で始め、Chromiumの定数名と区別する。Edgeの表に無い番号はChromiumの表で読む。

| `file_kind`      | 番号 | `command`                     | 中身と`fields`                                                                                         |
| ---------------- | ---- | ----------------------------- | ------------------------------------------------------------------------------------------------------ |
| `session`・`app` | 34   | `EdgeSetWindowTabOrientation` | 構造体`{int32 window_id; int32 tab_orientation}`。`tab_orientation`は数値のまま（観察では1が横、2が縦のタブ） |
| `session`・`app` | 136  | `EdgeSetSplitTab`             | Chromiumの`SetSplitTab`（36）と同じ構造体。`tab_id`・`split`・`has_split`                               |
| `session`・`app` | 137  | `EdgeSetSplitTabData`         | Chromiumの`SetSplitTabData`（37）と同じPickle。`split`・`split_ratio`・`split_layout`（文字列。観察では`Vertical`） |
| `tab_restore`    | 10   | `SetTabGroupData`             | Chromiumの`SetTabGroupData`の`color`の後ろに、Edgeの値（文字列1つと32ビットの整数2つ）が入った形。`group`・`title`・`color`・`edge_value1`・`edge_value2`・`edge_value3`・`is_saved`・`saved_id`・`is_collapsed` |
| `tab_restore`    | 116  | `EdgeSetTabSplitData`         | Chromiumの`SetTabSplitData`（16）と同じPickle。`split`・`split_ratio`・`split_layout`                    |

Edgeのナビゲーションは、Pickleの値の後ろに8バイトを持つ。意味が分からないため、他の読み残しと同じく`details.unparsed_payload`に残す。

### Chromiumのセッションのページの状態（chromium_session_frames・chromium_session_form_controls）

`chromium_session_navigations`と同じファイルを読み、各ナビゲーションの`page_state`を解いて行にする（ADR-0124）。`page_state`は、Blinkがそのページの状態を直列化したものである（`third_party/blink/common/page_state/page_state_serialization.cc`、commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`）。

**`page_state`の形:** Pickle（32ビットの中身の大きさの後に、4バイトにそろえた値）で、先頭の整数が版である。

| 版 | 中身 |
| --- | --- |
| -1 | URLの文字列だけ |
| 11〜25 | Pickleの値の並び。版14以降は先頭に参照したファイルの並び、続けて最上位のフレームの値と子のフレーム（再帰）。版ごとに値の有無が変わる（`ReadLegacyFrameState`）。UTF-16の文字列は、長さ（バイト数。負ならnull）と中身である |
| 26〜33 | Pickleのデータ1つの中に、mojoで直列化した`PageState`（`third_party/blink/public/mojom/page_state/page_state.mojom`）。構造体の項目の位置はmojoの詰め方（`mojo/public/tools/mojom/mojom/generate/pack.py`。項目の番号の順に、合う最初の隙間へ置く）で決まり、構造体の先頭の版より新しい`[MinVersion]`の項目は無い |

これ以外の版・読めない値は行にせず、`W_BROWSER_PAGE_STATE_UNPARSED`を記録する（ナビゲーションの行の`page_state`は16進のまま残る）。空の`page_state`は行にしない。

**chromium_session_frames:** 1つの`page_state`の最上位のフレームと子のフレームを、前順（親の後に子を元の順で）にたどって1フレームを1行とする。

| カラム名 | 内容 |
| --- | --- |
| `file_kind` `command_offset` `tab_id` `nav_index` `navigation_time` | ナビゲーションのコマンドの値（`navigation_time`は時刻（`webkit_us`）で、この行の時刻軸） |
| `nav_row_id` | INTEGER。そのナビゲーションの`chromium_session_navigations`の`row_id` |
| `page_state_version` | INTEGER。`page_state`の版 |
| `frame_index` `parent_frame_index` `depth` | INTEGER。前順の0始まりの位置、親の`frame_index`（最上位はnull）、深さ（最上位は0） |
| `url` `referrer` `target` | TEXT。null許容。`url_string`・`referrer`・`target` |
| `initiator_origin` `initiator_base_url` | TEXT。null許容。版26以降の`initiator_origin`・`initiator_base_url_string` |
| `referrer_policy` `scroll_restoration_type` | INTEGER。null許容。数のまま |
| `item_sequence_number` `document_sequence_number` | INTEGER。null許容 |
| `scroll_x` `scroll_y` | INTEGER。null許容。スクロールの位置 |
| `visual_viewport_x` `visual_viewport_y` `page_scale_factor` | REAL。null許容 |
| `scroll_anchor_selector` | TEXT。null許容。版26以降の`view_state`の`scroll_anchor_selector`（`scroll_anchor_offset`・`scroll_anchor_simhash`は`fields`） |
| `navigation_api_key` `navigation_api_id` | TEXT。null許容 |
| `navigation_api_state` | TEXT。null許容。Navigation APIの状態（直列化した値の文字列のまま） |
| `state_object` | TEXT（JSON）。null許容。`history.pushState`等で保存した値を、IndexedDBの値と同じ規則でJSONにしたもの（下記） |
| `http_content_type` | TEXT。null許容。POSTのContent-Type |
| `http_body` | TEXT（JSON）。null許容。POSTの本文（下記） |
| `contains_passwords` | INTEGER（0/1）。null許容。Chromiumが本文にパスワードを含むと印を付けたか |
| `referenced_files` | TEXT（JSON配列）。null許容。ページのフォームが参照したファイルのパス。最上位のフレームの行にだけ置く |
| `form_control_count` | INTEGER。このフレームの`chromium_session_form_controls`の行の数 |
| `fields` | TEXT（JSON）。null許容。上の列に入れない項目（`protect_url_in_navigation_api`・`scroll_anchor_offset`・`scroll_anchor_simhash`・`contains_sensitive_info`等。本文の`identifier`は`http_body`に置く） |

- `state_object`は、Blinkが`SerializedScriptValue`のバイト列をそのままUTF-16の文字列に詰めたもの（`ToWireString`）である。そのバイト列を、本節「ChromiumのIndexedDB」の値と同じ規則（Blinkの包みとV8の直列化、ADR-0097）でJSONにする。読めない値はnullとし、バイト列の16進を`details.unparsed_state_object`に入れ、`W_BROWSER_PAGE_STATE_UNPARSED`を記録する
- `http_body`は`{"elements":[…],"identifier":…}`である。要素は、データなら`{"bytes":"<16進>","text":"<UTF-8として読めれば文字列、読めなければnull>"}`、ファイルなら`{"file":{"path":…,"offset":…,"length":…,"modification_time":…}}`（時刻は書かれた値のまま。版25以前は秒の小数、版26以降は1601-01-01 UTCからのマイクロ秒）、Blobなら`{"blob_uuid":…}`とする。版26以降の知らない種類の要素は`{"unsupported_element":<種類の番号>}`とする。版25以前の知らない種類の要素は、Blinkの`ReadResourceRequestBody`と同じく何も読まずに飛ばし、要素にしない。本文はパスワードを含むことがあり、そのまま格納する
- 版24以前の`target`は書かれたまま格納する（Blinkは読むときに名前を今の形へ直すが、その変換は行わない）。版13以前は`referenced_files`を持たないため、Blinkと同じく、POSTの本文のファイルと`file`の部品の値から導く
- `row_id`は、ファイルの中で作った順のフレームの0始まりの番号である（ナビゲーションの順、その中は前順）
- 時刻はナビゲーションの`navigation_time`だけで、パターンAとする。フレーム自身は時刻を持たない

**chromium_session_form_controls:** フレームの`document_state`（Blinkのフォームの状態。`third_party/blink/renderer/core/html/forms/form_controller.cc`）を解き、フォームの部品の1つの状態を1行とする。

`document_state`は文字列の並びで、シグネチャ、続けてフォームごとに「フォームのキー、部品の数、部品ごとに（名前、種類、値の数、値…）」である。シグネチャが`\n\r?% Blink serialized form state version 9 \n\r=&`・`… version 10 …`のものを解く。それ以外のシグネチャと、並びが合わない`document_state`は解かず、文字列の並びをJSONにして、フレームの行の`details.unparsed_document_state`に入れる。

| カラム名 | 内容 |
| --- | --- |
| `file_kind` `tab_id` `nav_index` `navigation_time` `nav_row_id` | フレームの行と同じ（`navigation_time`はこの行の時刻軸） |
| `frame_index` | INTEGER。フレームの行の`frame_index` |
| `frame_url` | TEXT。null許容。フレームの`url_string` |
| `form_key` | TEXT。Blinkがフォームに付けたキー（クエリを除いた`action`のURLと部品の構造に` #`と番号を続けたもの。フォームに属さない部品は`No owner`） |
| `control_index` | INTEGER。そのフレームの`document_state`の中の部品の0始まりの位置 |
| `name` `type` | TEXT。部品の`name`と種類（`text`・`password`・`checkbox`・`file`・`select-one`等） |
| `value` | TEXT。null許容。値の最初の1つ |
| `values` | TEXT（JSON配列）。値のすべて（`checkbox`・`radio`は選んだ状態、`select`は選んだ項目、`file`はファイルごとにパス・名前・相対パスの3つ） |

- `row_id`は、ファイルの中で作った順の部品の0始まりの番号である
- 時刻はナビゲーションの`navigation_time`だけで、パターンAとする。入力した時刻ではなく、そのページへ移った時刻である
- 値は保存されたまま格納する（パスワードの部品の値も、Blinkが保存していればそのまま）

### LevelDBの読み方

Local Storage・Session Storage・IndexedDB・File System・拡張の保存領域と状態・Service Worker・通知・サイトの特徴・GCMの保存領域・同期データ・共有protoデータベースはChromiumがLevelDBに書く。LevelDBは自前で読み（ADR-0096）、ディレクトリの中の書き込みのログ（`*.log`）と表（`*.ldb`・古い名前の`*.sst`）にあるレコードを、書き込み（put）も削除（delete）も、同じキーの古い値も、1つずつ行にする。`MANIFEST-*`・`CURRENT`・`LOCK`と、LevelDBのテキストの記録（`LOG`・`LOG.old`）は読まない。形式の正本はLevelDBの`doc/log_format.md`・`doc/table_format.md`・`db/write_batch.cc`・`db/dbformat.h`・`table/format.cc`・`table/block.cc`である。

- **ログ**は32 KiBのブロックの並びで、各物理レコードは、CRC32C（マスクしたもの。4バイト）・長さ（2バイト）・種類（1バイト。`FULL`=1・`FIRST`=2・`MIDDLE`=3・`LAST`=4）・中身である。ブロックの残りが7バイトに満たなければ0で埋められる。`FULL`、または`FIRST`〜`LAST`をつないだものが論理レコードで、書き込みの一括（WriteBatch）である。一括は、シーケンス番号（8バイト）・件数（4バイト）の後に、件数だけ、種類（1バイト。1=put・0=delete）・キー（varintの長さとバイト列）・putなら値（同じ形）が続く。i番目（0始まり）のレコードのシーケンス番号は一括の番号+iである
- ログのCRCが合わない物理レコードは、長さの欄も壊れているかもしれないため、LevelDBの復旧（`log_reader.cc`の`ReadPhysicalRecord`）と同じくブロックの残りをすべて捨て、つなぎかけの論理レコードも捨てて、次のブロックの先頭から読み直す。知らない種類、つながらない`MIDDLE`・`LAST`は、その物理レコードとつなぎかけの論理レコードを捨てて読み続ける。件数のとおりに読めない一括は捨てる。いずれも`W_BROWSER_LEVELDB_INVALID`（`reason`にファイルとオフセット）を記録する。種類と長さが0の物理レコード（あらかじめ確保した0の領域）は、ブロックの残りとして飛ばす。ファイルの終わりで途切れた最後の論理レコードは、LevelDBと同じくログの終わりとみなし、警告しない
- **表**は末尾48バイトのフッター（索引のブロックの場所。マジックナンバー`0xdb4775248b80fb57`）から索引のブロックを読み、索引が指すデータのブロックを順に読む。ブロックの直後の1バイトが圧縮の種類で、0（無圧縮）と1（Snappy。`dissect.util.compression.snappy`で展開する）を読む。ブロックの中のエントリは前のキーとの共有部分を省いた形で、内部キーの末尾8バイト（リトルエンディアン）が`シーケンス番号<<8 | 種類`である。ブロックのCRCは、LevelDBの読み取りの既定と同じく確かめない
- フッターが不正な表は読まない。他の圧縮の種類のブロックと、展開できないか形の合わないブロックは飛ばす。いずれも`W_BROWSER_LEVELDB_INVALID`（`reason`にファイルとオフセット）を記録し、読めたブロックの行は残す
- **最新の印:** ディレクトリの中で読めたすべてのレコードのうち、キーごとにシーケンス番号が最も大きいものの`is_latest`を1、それ以外を0とする。ディレクトリにあるファイルだけで決め、`MANIFEST`が既に外した古い表が残っていればそれも読む。そのため`is_latest`は、LevelDBがそのキーについて今返す値と一致するとは限らない。古い表に残ったputは、それを消したdeleteが圧縮で消えた後も`is_latest`が1になりうる（LevelDBは値を返さない）。読めずに飛ばしたレコードがあれば、それより古いレコードが`is_latest`になりうる
- 未確保の領域や、ファイルの中の使われていない部分から、レコードを探さない

**共通の列:** LevelDBのCapabilityの行は、共通カラムに加えて次を持つ。`source_file`はレコードのあるファイル、`row_id`はそのファイルの中のレコードの0始まりの位置（ログは一括の順とその中の順、表はブロックの順とその中の順）、`db_version`はnullである。

| カラム名         | 内容                                                                                   |
| ---------------- | -------------------------------------------------------------------------------------- |
| `record_offset`  | INTEGER。ログでは一括の最初の物理レコードの、表ではデータのブロックの、ファイルの先頭からのオフセット。`read_evidence_file`の`offset`に渡せる |
| `sequence`       | INTEGER。LevelDBのシーケンス番号                                                       |
| `operation`      | TEXT。`put` / `delete`                                                                 |
| `is_latest`      | INTEGER（0/1）。上記                                                                   |
| `record_kind`    | TEXT。キーの形による種類（各節）。どの形にも合わないキーは`other`                      |
| `raw_key`        | TEXT（小文字の16進）。null許容。`record_kind`が`other`のときだけ、キーのバイト列       |

Local Storage・Session Storageのキーの中のストレージキー（Blinkの`storage_key.cc`の`StorageKey::Serialize`）は、`storage_key`にそのまま入れ、さらに次の2つの列に分ける。サードパーティの文脈で保存したもの（パーティションしたもの）は、オリジンの後ろに`/^0`とトップレベルのサイトが続く。`^1`〜`^6`（nonce・祖先のチェーンのビット・不透明なトップレベルのサイト）は`storage_key`にだけ残す。

| カラム名         | 内容                                                                                   |
| ---------------- | -------------------------------------------------------------------------------------- |
| `storage_key`    | TEXT。null許容。ストレージキー（キーの中のそのまま）                                     |
| `origin`         | TEXT。null許容。`storage_key`のうち最初の`/^`の前。`^`を含まなければ`storage_key`と同じ |
| `top_level_site` | TEXT。null許容。`^0`の後ろ（次の`^`まで）。無ければnull                                  |

UTF-8・UTF-16として読めない文字列は、本節「列の変換規則」のTEXTと同じく、nullとして`details.undecodable_columns`に入れる。deleteの行は、キーから分かる列だけを持ち、値から読む列はnullとする。

### ChromiumのLocal Storage（chromium_local_storage）

`Local Storage/leveldb`のレコードを1行とする。キーの形はChromiumの`components/services/storage/dom_storage/leveldb/local_storage_leveldb.h`（commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`）による。

| `record_kind`  | キー                                                  | 値                                                                                |
| -------------- | ----------------------------------------------------- | --------------------------------------------------------------------------------- |
| `data`         | `_` + ストレージキー + `\x00` + スクリプトのキー      | スクリプトの値                                                                    |
| `write_meta`   | `META:` + ストレージキー                              | protobufの`LocalStorageAreaWriteMetaData`（1: `last_modified`、2: `size_bytes`）    |
| `access_meta`  | `METAACCESS:` + ストレージキー                        | protobufの`LocalStorageAreaAccessMetaData`（1: `last_accessed`）                    |
| `version`      | `VERSION`                                             | スキーマの版（10進の文字列）                                                      |

| カラム名        | 内容                                                                                          |
| --------------- | --------------------------------------------------------------------------------------------- |
| `key`           | TEXT。null許容。`data`のスクリプトのキー                                                       |
| `value`         | TEXT。null許容。`data`のスクリプトの値。`version`では版の文字列                                |
| `size_bytes`    | INTEGER。null許容。`write_meta`の、そのストレージキーの値の合計の大きさ                        |
| `last_modified` | 時刻（`webkit_us`）。null許容。`write_meta`の、そのストレージキーに最後に書いた時刻            |
| `last_accessed` | 時刻（`webkit_us`）。null許容。`access_meta`の、そのストレージキーを最後に開いた時刻           |

- スクリプトのキーと値は、先頭の1バイトが形を表す（Blinkの`cached_storage_area.cc`）。0はUTF-16LE、1はLatin-1である。他の値、空のバイト列、長さが奇数のUTF-16は読めない文字列とする
- protobufの値はvarintのフィールドだけを読み、番号が1・2以外のフィールドは飛ばす。読めない値と、`size_bytes`が64ビットの符号付き整数に収まらない値はnullとし、`details.unparsed_value`に値の16進を入れる

### ChromiumのSession Storage（chromium_session_storage）

`Session Storage`のレコードを1行とする。キーの形はChromiumの`components/services/storage/dom_storage/leveldb/session_storage_leveldb.h`による。

| `record_kind`  | キー                                                          | 値                                         |
| -------------- | ------------------------------------------------------------- | ------------------------------------------ |
| `namespace`    | `namespace-` + 名前空間の番号（36文字） + `-` + ストレージキー | マップの番号（10進の文字列）               |
| `map`          | `map-` + マップの番号 + `-` + スクリプトのキー                | スクリプトの値                             |
| `next_map_id`  | `next-map-id`                                                 | 次のマップの番号（10進の文字列）           |
| `version`      | `version`                                                     | スキーマの版（10進の文字列）               |

| カラム名        | 内容                                                                                          |
| --------------- | --------------------------------------------------------------------------------------------- |
| `namespace_id`  | TEXT。null許容。`namespace`の名前空間の番号（キーのまま。`_`区切り）。SNSSの`SessionStorageAssociated`の`session_storage_persistent_id`と同じ値で、タブと結べる |
| `map_id`        | INTEGER。null許容。`namespace`では値の、`map`ではキーのマップの番号。`next_map_id`では値       |
| `key`           | TEXT。null許容。`map`のスクリプトのキー（UTF-8）                                               |
| `value`         | TEXT。null許容。`map`のスクリプトの値（UTF-16LE）。`version`では版の文字列                     |

- 複数の名前空間が同じマップを指すことがある（タブを複製したとき）。名前空間とマップは別の行のまま格納し、`map_id`で結ぶ
- 古いChromium（2018年の標本）は、スクリプトのキーが空の`map-<番号>-`に1桁の数を書いた。この行は`key`を空文字列とし、`value`はUTF-16として読めないので読めない文字列になる
- 古いChromiumは、ストレージキーも値も空の`namespace-<番号>-`を名前空間の印として書いた。この行は`record_kind`を`namespace`とし、`storage_key`・`origin`・`top_level_site`・`map_id`をnullとする（`details`に何も加えない）
- マップの番号（`namespace`・`next_map_id`の値）が10進でないか64ビットの符号付き整数に収まらないときは、`map_id`をnullとし、`details.unparsed_value`に値の16進を入れる。キーの中のマップの番号が64ビットの符号付き整数に収まらない`map-`のキーは`other`とする

### ChromiumのIndexedDB（chromium_indexeddb）

オリジンごとのLevelDBのディレクトリのレコードを1行とする（ADR-0097）。ファーストパーティの文脈の既定のバケットは`IndexedDB/<オリジンの識別子>.indexeddb.leveldb`、それ以外（サードパーティの文脈で保存したもの・名前を付けたバケット）は`WebStorage/<バケットの番号>/IndexedDB/indexeddb.leveldb`に置かれる（Chromiumの`content/browser/indexed_db/file_path_util.cc`）。キーと値の形はChromiumの`content/browser/indexed_db/docs/leveldb_coding_scheme.md`・`indexed_db_leveldb_coding.cc`・`instance/leveldb/backing_store.cc`、値の直列化はBlinkの`third_party/blink/renderer/modules/indexeddb/idb_value_wrapping.cc`・`bindings/core/v8/serialization/`・`bindings/modules/v8/serialization/`（いずれもcommit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`）とV8の`src/objects/value-serializer.cc`（commit `0bae090e3fe117f1e4a5bc4a2ca2bc2a3ceaac4f`）による。ChromiumのSQLiteのIndexedDB（既定では無効）は読まない（12章）。

**キー:** 先頭の1バイトが続く3つの番号の長さ（上位3ビットがデータベースの番号の長さ−1、次の3ビットがオブジェクトストアの番号の長さ−1、下位2ビットが索引の番号の長さ−1）を表し、データベース・オブジェクトストア・索引の番号（リトルエンディアン）が続く。その後ろの形で`record_kind`が決まる。Intは1〜8バイトのリトルエンディアンの整数で、値の残りすべてを読む（Chromiumの`EncodeInt`は上位の0のバイトを書かないので、5は`05`、256は`00 01`）。VarIntはLevelDBと同じvarint、Boolは1バイト（0以外が真）、文字列はvarintの長さ（UTF-16の単位の数）とUTF-16BE、長さを前に持たない文字列はキー・値の残りすべてである。

| 番号（DB・ストア・索引） | 続くもの                                                   | `record_kind`              | 値                                         |
| ------------------------ | ---------------------------------------------------------- | -------------------------- | ------------------------------------------ |
| 0・0・0                  | 0                                                          | `schema_version`           | Int                                        |
| 0・0・0                  | 1                                                          | `max_database_id`          | Int                                        |
| 0・0・0                  | 2                                                          | `data_version`             | Int（上位32ビットがV8、下位32ビットがBlinkの直列化の版） |
| 0・0・0                  | 3 / 4                                                      | `recovery_blob_journal` / `active_blob_journal` | データベースの番号とブロブの番号（各VarInt）の組の並び |
| 0・0・0                  | 5 / 6                                                      | `earliest_sweep` / `earliest_compaction` | Int                         |
| 0・0・0                  | 50 + 残り                                                  | `scopes`（廃止されたLevelDB scopesの記録） | 読まない                     |
| 0・0・0                  | 100 + データベースの番号（VarInt）                          | `database_free_list`       | 空                                         |
| 0・0・0                  | 201 + オリジンの識別子 + データベースの名前（いずれも長さ付きの文字列） | `database_name` | Int（データベースの番号）               |
| DB・0・0                 | 0〜5                                                       | `database_meta`            | 0: オリジン・1: 名前・2: 文字列の版（いずれも文字列）、3: オブジェクトストアの番号の最大（Int）、4: 版・5: ブロブの番号の生成器（いずれもVarInt） |
| DB・0・0                 | 50 + ストアの番号（VarInt） + 0〜7                          | `object_store_meta`        | 0: 名前（文字列）、1: キーのパス、2: 自動採番・3: 退避可・6: キーのパスの有無（いずれもBool）、4: 最後のデータの版・5: 索引の番号の最大・7: キーの生成器の現在の値（いずれもInt） |
| DB・0・0                 | 100 + ストアの番号 + 索引の番号（各VarInt） + 0〜3           | `index_meta`               | 0: 名前（文字列）、1: 一意・3: 複数項目（いずれもBool）、2: キーのパス |
| DB・0・0                 | 150 + ストアの番号 / 151 + ストアと索引の番号               | `object_store_free_list` / `index_free_list` | 空                     |
| DB・0・0                 | 200 + ストアの名前 / 201 + ストアの番号 + 索引の名前         | `object_store_name` / `index_name` | Int（ストア・索引の番号）       |
| DB・ストア・1            | 主キー（IDBKey）                                           | `data`                     | データの版（VarInt）と、直列化した値（下記） |
| DB・ストア・2            | 主キー                                                     | `exists`                   | データの版（Int）                          |
| DB・ストア・3            | 主キー                                                     | `external_object`          | 外部オブジェクトの並び（下記）             |
| DB・ストア・30以上       | 索引のキー（IDBKey）、廃止された番号（VarInt）、主キー（後ろの2つは無いことがある） | `index` | データの版（VarInt）と主キー                |

- **IDBKey**は先頭の1バイトが種類で、1: 文字列（長さ付き）、2: 日付・3: 数（いずれも8バイトのdouble）、4: 配列（要素の数のVarIntとIDBKeyの並び）、6: バイナリ（varintの長さとバイト列）である。**キーのパス**は、先頭が`00 00`で3バイト以上なら3バイト目が0: null・1: 文字列（長さ付き）・2: 配列（数と長さ付きの文字列の並び）、そうでなければ値全体が長さを持たない文字列である
- 上の形に合わないキー（番号の長さが足りない、種類の知らないバイト、余りのあるキー等）は`other`とする。`scopes`と`other`は`raw_key`にキーの16進を入れ、値は読まない
- `database_name`・`object_store_name`・`index_name`は、値の番号を`database_id`・`object_store_id`・`index_id`に、キーの中の名前を同じ名前の列に入れる。`database_free_list`はキーの中の番号を`database_id`に入れる

| カラム名            | 内容                                                                                          |
| ------------------- | --------------------------------------------------------------------------------------------- |
| `bucket_id`         | INTEGER。null許容。`WebStorage/<番号>/IndexedDB/`のディレクトリの番号。`IndexedDB/`ではnull。`chromium_storage_buckets`の`bucket_id`と結べ、そのストレージキーがトップレベルのサイトを持つ |
| `origin`            | TEXT。null許容。ディレクトリの`database_name`のレコードのオリジンの識別子（`https_example.com_0@1`。`@`以降を除く）を、最初の`_`で方式、最後の`_`でポート（0は既定のポートで省く）に分けたオリジン（`https://example.com`）。`database_name`のレコードが無いか識別子が2つ以上あれば、`IndexedDB/`のディレクトリの名前（`.indexeddb.leveldb`の前）から同じく求め、それも無ければnull。トップレベルのサイトはIndexedDBに記録されない（`bucket_id`で`chromium_storage_buckets`を引く） |
| `database_id`       | INTEGER。null許容。キーのデータベースの番号（グローバルのレコードではnull。`database_name`・`database_free_list`では上記） |
| `database_name`     | TEXT。null許容。`database_id`の名前。ディレクトリの`database_name`のレコードから引く                      |
| `object_store_id`   | INTEGER。null許容。キーのオブジェクトストアの番号（`object_store_meta`等ではキーの中の番号）          |
| `object_store_name` | TEXT。null許容。`object_store_id`の名前。`object_store_meta`の0から引く                         |
| `index_id`          | INTEGER。null許容。`index`・`index_meta`・`index_free_list`・`index_name`の索引の番号            |
| `index_name`        | TEXT。null許容。`index_id`の名前。`index_meta`の0から引く                                        |
| `meta_field`        | TEXT。null許容。`database_meta`・`object_store_meta`・`index_meta`の項目（`origin_name`・`database_name`・`string_version`・`max_object_store_id`・`version`・`blob_number_generator`、`name`・`key_path`・`auto_increment`・`evictable`・`last_version`・`max_index_id`・`has_key_path`・`key_generator_current_number`、`name`・`unique`・`key_path`・`multi_entry`）。知らない番号は`other` |
| `primary_key`       | TEXT（JSON）。null許容。`data`・`exists`・`external_object`・`index`の主キー（`index`ではキーに無ければnull）。下記「JSONの形」 |
| `index_key`         | TEXT（JSON）。null許容。`index`の索引のキー                                                     |
| `record_version`    | INTEGER。null許容。`data`・`index`の値の先頭のデータの版（VarInt）、`exists`の値のデータの版（Int） |
| `value`             | TEXT（JSON）。null許容。`data`では直列化した値、`external_object`では外部オブジェクトの並び、メタデータでは上表の値（Int・VarIntは数、Boolは真偽値、文字列は文字列、キーのパスはnull・文字列・文字列の配列、ジャーナルは`[データベースの番号, ブロブの番号]`の配列、空の値はnull）。`index`ではnull（主キーは`primary_key`） |
| `blink_version`     | INTEGER。null許容。`data`の値のBlinkの直列化の版（外側の封筒が無い古い値ではV8の版と同じ）            |
| `v8_version`        | INTEGER。null許容。`data`の値のV8の直列化の版                                                   |
| `wrapping`          | TEXT。null許容。`data`の値の包み方。`snappy`（Snappyで圧縮）・`blob`（ブロブのファイルに移した）・`blob_snappy`（圧縮してから移した）。包んでいなければnull |
| `blob_path`         | TEXT。null許容。`wrapping`が`blob`・`blob_snappy`の値を読んだ（読もうとした）ファイルの、アーティファクトのルートからの相対パス |

- `primary_key`・`index_key`・`value`はJSONの文字列を入れたTEXTであり、カタログの`json`を付けない。MCPでは`text`の型クラスとして`eq`・`contains`等で絞り込め（`docs/mcp/08-capability-query-profile.md`「`field_types`」）、既定射影に含められる。値は文字列のまま返り、利用側がJSONとして読む（文字列のキーは`"abc"`のように引用符を含む）
- 名前は、同じディレクトリのレコードのうち、そのキー（`database_name`はデータベースの番号、ストア・索引は番号の組）の名前を持つputで、シーケンス番号が最も大きいものから引く。名前のレコードが無ければnullとする
- メタデータの値が上表の形に合わないとき（Intが空か8バイトを超える、Boolが1バイトでない等）は、`value`をnullとし、`details.unparsed_value`に値の16進を入れる。警告しない（LevelDBの他のCapabilityと同じ）

**値の読み方（`data`）:** 値の先頭のデータの版（VarInt）の後ろを、Blinkの包み（`idb_value_wrapping.cc`）、Blinkの封筒、V8の直列化の順に読む。

- 先頭が`FF 11 02`ならその後ろをSnappyで展開する。`FF 11 01`なら、ブロブの大きさ・外部オブジェクトの並びの中の位置（いずれもvarint）が続き、値はそのブロブのファイルにある。外部オブジェクトの並びは、同じデータベース・オブジェクトストア・主キーの`external_object`のputのうち、この`data`のputよりシーケンス番号が大きく、同じキーの次の`data`のputより小さい最初のものとする（Chromiumは同じトランザクションで書く）。ファイルの中身は、先頭が`FF 11 02`なら展開してから同じく読む。並びが見つからないか、ファイルが無い（アーティファクトの外を指すリンクを含む）なら、`value`をnullとし、`details.blob_absent`をtrueとする（警告しない。上書きした古い値のファイルはChromiumが消す）。ファイルを確かめる・開く・読むときにファイルシステムが失敗したら、無いとはせず、下記の読めない値とする
- 長さが偶数で、先頭が`FF`でないか、2バイト目がBlinkの版0のタグ（`#@DINRSU[bfl{`）である値は、2017年より前の、2バイトずつ入れ替えた形として戻す（`serialized_script_value.cc`）
- 先頭が`FF`と16以上の版（varint）ならBlinkの封筒で、版が21以上なら後ろに13バイト（終わりの記録の位置と大きさ）が続く。その後ろに`FF`とV8の版（varint。16以下）が続く。版0の値（2011年）は読まない。V8の値を1つ読み、その後ろは0の埋め草か、Blinkの版21以上の終わりの記録（読まない）である
- V8の値はV8の`ValueDeserializer`の形を読み、Blinkの物（ホストオブジェクト。タグ`\`の後ろ、V8の版13未満では知らないタグ）はBlinkの`V8ScriptValueDeserializer`（`ReadDOMObject`）と`V8ScriptValueDeserializerForModules`の形を読む。読むBlinkの物は、Blob・File・FileList（とその索引の形）、ImageData、DOMPoint・DOMRect・DOMQuad・DOMMatrix（読み取り専用を含む）、DOMException、QuotaExceededError、CryptoKey、DOMFileSystem、FileSystemFileHandle・FileSystemDirectoryHandle、RTCCertificateである。転送だけに使う物（MessagePort・ストリーム・映像のフレーム等）はIndexedDBに保存されない
- 読めない値（知らないタグ、版0、V8の版が16より大きい、途中で終わる、数が合わない、展開できない等）は、`value`をnullとし、`details.unparsed_value`に値（データの版の後ろ）の16進を入れ、`W_BROWSER_INDEXEDDB_VALUE_UNPARSED`（`reason`にファイルとオフセットと理由）を記録する

**JSONの形:** JSONで表せる値はそのまま、表せないものは`$type`を持つオブジェクトにする。オブジェクトのキーの順と配列の順は元のまま。

| 値                                   | JSON                                                                                     |
| ------------------------------------ | ---------------------------------------------------------------------------------------- |
| null・真偽値・文字列                  | そのまま。対になっていないサロゲートは`\uXXXX`のエスケープで残す                                |
| 数                                   | 整数で表せて絶対値が2^53未満なら整数、それ以外は小数。NaN・±無限大は`{"$type":"number","value":"NaN"}`（`Infinity`・`-Infinity`） |
| `undefined`                          | `{"$type":"undefined"}`                                                                   |
| BigInt                               | `{"$type":"bigint","value":"<10進>"}`                                                     |
| オブジェクト                          | JSONのオブジェクト（数のキーは10進の文字列）。キーに`$type`か`$ref`を持つオブジェクトだけは`{"$type":"object","properties":{…}}`とし、下の表の形と区別する |
| 配列（密）                            | JSONの配列。穴は`{"$type":"hole"}`。添字以外のプロパティがあれば`{"$type":"array","items":[…],"properties":{…}}` |
| 配列（疎）                            | `{"$type":"sparse_array","length":n,"properties":{…}}`                                    |
| Date                                 | `{"$type":"date","value":"<UTC固定のISO 8601（ミリ秒）>"}`。表せない日付はvalueがnull          |
| Boolean・Number・String・BigIntの包み | `{"$type":"Boolean","value":…}`等                                                         |
| RegExp                               | `{"$type":"regexp","pattern":…,"flags":<V8のフラグのビットの数>}`                          |
| Map・Set                             | `{"$type":"map","entries":[[キー,値],…]}`・`{"$type":"set","values":[…]}`                  |
| ArrayBuffer                          | `{"$type":"ArrayBuffer","base64":…}`                                                      |
| 型付き配列・DataView                  | `{"$type":"Uint8Array","buffer":<ArrayBuffer>,"byte_offset":o,"byte_length":n}`等（V8の型の名前）。`buffer`は直前に書かれたArrayBufferで、前に現れたものなら`{"$ref":n}`。バッファ全体を残すので、同じバッファへの後の参照は`buffer`を指す |
| Error                                | `{"$type":"error","prototype":"RangeError"等,"message":…,"stack":…,"cause":…}`（無い項目は省く） |
| 前に現れたオブジェクトへの参照         | `{"$ref":n}`。nは値の中でオブジェクト（Date・包み・RegExp・ArrayBuffer・ビュー・Error・Blinkの物を含む）が現れた順の0始まりの番号（V8の`next_id_`）。JSONの入れ物（`$type`のオブジェクト・`properties`等）の数とは関係しない |
| Blinkの物                            | `{"$type":"Blob","index":…,"type":…,"size":…}`、`{"$type":"File",…}`等。項目はBlinkが書いた順と名前（ソースの変数名のsnake_case）。`index`は外部オブジェクトの並びの中の位置。CryptoKeyの算法・用途等の数は名前に変えない。バイト列（画像の画素・鍵の値）はbase64 |
| IDBKeyの日付・バイナリ                 | `{"$type":"date","value":…}`・`{"$type":"binary","base64":…}`。数・文字列・配列はそのまま     |

**外部オブジェクト（`external_object`）:** 値は種類（1バイト。0: Blob・1: File・2: File System Accessのハンドル）ごとの並びで、Blob・Fileはブロブの番号（VarInt）・MIMEの型（長さ付きの文字列）・大きさ（VarInt）、Fileはさらにファイルの名前（長さ付きの文字列）・更新時刻（VarInt。1601-01-01 UTCからのマイクロ秒）、ハンドルは長さ付きのバイト列を持つ。スキーマの版（ディレクトリの`schema_version`のputのうち最も新しいもの）が4より小さいディレクトリは、Chromiumの`DecodeV3ExternalObjects`の古い形（Fileかどうか1バイト・番号・型、Fileは名前、Blobは大きさ）で読む。`value`は並びをJSONの配列にしたもので、各項目は`object_type`・`blob_number`・`type`・`size`・`file_name`・`last_modified`（UTC固定のISO 8601。0はnull）・`token`（ハンドルの16進）と、Blob・Fileでは`path`（ファイルの、アーティファクトのルートからの相対パス）と`exists`（そのファイルがアーティファクトの中にあるか。外を指すリンクと、確かめられないものはfalse）を持つ。ファイルは`<ディレクトリの名前の.leveldbを.blobに変えたもの>/<データベースの番号の16進>/<ブロブの番号のビット8〜15の2桁の16進>/<ブロブの番号の16進>`である。ファイルの中身は格納しない（`read_evidence_file`で読む）。読めない並びは`value`をnullとし、`details.unparsed_value`に16進を入れ、`W_BROWSER_INDEXEDDB_VALUE_UNPARSED`を記録する

### ChromiumのFile System（chromium_file_system_origins・chromium_file_system_entries）

サイトがFile System API（`webkitRequestFileSystem`と、Origin Private File Systemの`navigator.storage.getDirectory`）で保存したフォルダとファイルの記録である（ADR-0116）。ファーストパーティの文脈のものは`File System/`に置かれる。`File System/Origins`（LevelDB）がサイトとフォルダの番号（`000`等）を結び、`File System/<番号>/<種類>/Paths`（LevelDB）がそのサイトのフォルダとファイルの木を持つ。ファイルの中身は`File System/<番号>/<種類>/`の下のデータのファイル（`00/00000000`等）にある。サードパーティの文脈で保存したもの（他のサイトに埋め込まれたサイトのもの）は`WebStorage/<バケットの番号>/FileSystem/<種類>/`に同じ形で置かれ、サイトはバケットのストレージキー（下記「Chromiumのストレージのバケット」）で分かる。種類は`t`（一時）・`p`（永続）・`s`（同期）である。形はChromiumの`storage/browser/file_system/sandbox_origin_database.cc`・`sandbox_directory_database.cc`・`sandbox_file_system_backend_delegate.cc`・`obfuscated_file_util.cc`（commit `c8e8eff86298c26d9fdff82cc766f91c484959e1`）による。`<種類>/`の`.usage`のファイルは読まない。

**chromium_file_system_origins:** `File System/Origins`のレコードを1行とする。

| `record_kind` | キー                              | 値                                                                   |
| ------------- | --------------------------------- | -------------------------------------------------------------------- |
| `origin`      | `ORIGIN:` + オリジンの識別子      | フォルダの番号（3桁以上の10進の文字列）                              |
| `last_path`   | `LAST_PATH`                       | 最後に割り当てたフォルダの番号（10進の文字列。まだ無ければ`-1`）     |

| カラム名           | 内容                                                                                          |
| ------------------ | --------------------------------------------------------------------------------------------- |
| `origin`           | TEXT。null許容。キーのオリジンの識別子（`https_example.com_0`）を、`chromium_indexeddb`と同じ規則でオリジンにしたもの |
| `folder`           | TEXT。null許容。`origin`のputの値（`000`）                                                    |
| `last_path_number` | INTEGER。null許容。`last_path`の値                                                            |
| `folder_present`   | INTEGER（0/1）。null許容。`origin`のputで、`File System/<folder>`のディレクトリがアーティファクトの中にあるか。外を指すリンクは0 |

- `origin`のputは、サイトがこの保存領域を開いたことを示し、何かを保存したことは示さない。保存したものは`chromium_file_system_entries`で確かめる
- `File System/Origins`は時刻を持たない
- 閲覧履歴を消しても、サイトのレコードとフォルダは残る。サイトのデータを消すと、Chromiumはフォルダを消し、`origin`のdeleteを書く。deleteの行はキーからサイトが分かり、LevelDBの圧縮までファイルに残る

**chromium_file_system_entries:** `Paths`のレコードを1行とする。

| `record_kind`  | キー                                          | 値                                                                  |
| -------------- | --------------------------------------------- | ------------------------------------------------------------------- |
| `entry`        | 番号（10進）                                  | Pickle（下記）                                                      |
| `child_of`     | `CHILD_OF:` + 親の番号（10進） + `:` + 名前   | 番号（10進の文字列）                                                |
| `last_file_id` | `LAST_FILE_ID`                                | 最後に割り当てた番号（10進の文字列）                                |
| `last_integer` | `LAST_INTEGER`                                | 最後に割り当てたデータのファイルの番号（10進の文字列。初めは`-1`）  |

`entry`の値はChromiumの`base::Pickle`で、中身の長さ（4バイト）の後に、親の番号（8バイト）・データのパス・名前（いずれも長さ（4バイト）とUTF-8のバイト列。4バイトの境界まで埋める）・時刻（8バイト。1601-01-01 UTCからのマイクロ秒）が続く（いずれもリトルエンディアン）。番号0はルートのフォルダで、親は0、名前は空である。データのパスが空のものはフォルダ、空でないものはファイルである。番号が64ビットの符号付き整数に収まらないキーは`other`とする。

| カラム名            | 内容                                                                                          |
| ------------------- | --------------------------------------------------------------------------------------------- |
| `storage_type`      | TEXT。null許容。`Paths`の親のディレクトリの名前から、`t`は`temporary`、`p`は`persistent`、`s`は`syncable`。他の名前はnull |
| `folder`            | TEXT。null許容。`File System/<番号>/`の番号。`WebStorage/`ではnull                             |
| `bucket_id`         | INTEGER。null許容。`WebStorage/<番号>/`の番号。`File System/`ではnull。`chromium_storage_buckets`の`bucket_id`と結べる |
| `origin`            | TEXT。null許容。`File System/`では、`File System/Origins`の`origin`のputのうち`is_latest`が1で値が`folder`のものの`origin`。同じレコードが複数のファイル（ログと表等）に残っていれば1つと数え、異なる`origin`が2つ以上あればnull。`WebStorage/`では、`WebStorage/QuotaManager`の`buckets`表の`id`が`bucket_id`の行のストレージキーの`origin`（本節「LevelDBの読み方」の規則） |
| `top_level_site`    | TEXT。null許容。`WebStorage/`で、同じ行のストレージキーの`top_level_site`。`File System/`ではnull |
| `file_id`           | INTEGER。null許容。`entry`のキー、`child_of`の値                                               |
| `parent_id`         | INTEGER。null許容。`entry`の親の番号、`child_of`のキーの親の番号                               |
| `name`              | TEXT。null許容。`entry`の名前、`child_of`のキーの名前                                          |
| `is_directory`      | INTEGER（0/1）。null許容。`entry`で、データのパスが空なら1                                     |
| `data_path`         | TEXT。null許容。`entry`のデータのパス（書かれたまま。Windowsでは`\`区切り）。フォルダではnull |
| `modification_time` | 時刻（`webkit_us`）。null許容。`entry`の時刻                                                   |
| `path`              | TEXT。null許容。木の中のパス（下記）                                                           |
| `data_file`         | TEXT。null許容。ファイルの`entry`のデータのファイルの、アーティファクトのルートからの相対パス（`/`区切り）。`read_evidence_file`の`path`に渡せる。`<種類>/`のディレクトリにデータのパス（`\`と`/`を区切りとする）を加えたもの。データのパスが絶対パスか`..`を含めばnull |
| `data_file_exists`  | INTEGER（0/1）。null許容。`data_file`がアーティファクトの中にあるか。外を指すリンクは0          |
| `data_file_size`    | INTEGER。null許容。`data_file_exists`が1のときのファイルの大きさ                               |
| `counter`           | INTEGER。null許容。`last_file_id`・`last_integer`の値                                         |

- **時刻はフォルダだけが持つ。** Chromiumは、フォルダの中でファイル・フォルダを作る・写す・移す・消すたびにそのフォルダの時刻を書き換え、秒に切り捨てて格納する。ファイルの時刻はデータのファイルの時刻を使うため、ファイルの`entry`は0を書き、`modification_time`はnullになる。データのファイルのファイルシステムの時刻は読まない。抽出（15章）は時刻を保たずに写すため、抽出したファイルの時刻は元の時刻ではない。元の時刻は`list_evidence_files`の`source`で`mft_entries`から引く（`docs/mcp/06-evidence-access.md`「ファイルシステムのタイムスタンプ」）
- **`path`**は、同じ`Paths`の`entry`のputのうち`is_latest`が1のものを親の番号でルートまでたどって作る（`/`区切り。ルートは`/`）。`entry`の行は自分の名前に親のパスを、`child_of`の行はキーの名前にキーの親のパスを付ける。親が見つからないか、たどる途中で同じ番号に戻ればnullとする。消えた名前（`child_of`のdelete）も、親が残っていればパスが分かる
- `child_of`のdeleteは、そのフォルダから名前が消えたこと（削除・名前の変更・移動）を示し、それ以上は示さない。`entry`のdeleteはキーの番号だけを持つ
- 読めない`entry`の値と10進でない値は、値から読む列をnullとし、`details.unparsed_value`に値の16進を入れる
- ファイルの中身は格納しない（`read_evidence_file`で`data_file`を読む）。`origin`を求めるため、`File System/Origins`の全レコードと、`WebStorage/QuotaManager`（本節「SQLiteのファイルの読み方」）を読む。読めなければ`origin`・`top_level_site`をnullとし、行は残す

### Chromiumのストレージのバケット（chromium_storage_buckets）

`WebStorage/QuotaManager`（SQLite）の`buckets`表の1行を1行とする（ADR-0116）。Chromiumは、サイトの保存領域（IndexedDB・File System・Cache Storage等）をストレージキーと名前ごとのバケットにまとめ、ファーストパーティの文脈の既定のバケット以外の中身を`WebStorage/<バケットの番号>/`に置く。表の形はChromiumの`storage/browser/quota/quota_database.cc`（commit `c8e8eff86298c26d9fdff82cc766f91c484959e1`）による。

| カラム名          | 内容                                                                                          |
| ----------------- | --------------------------------------------------------------------------------------------- |
| `bucket_id`       | INTEGER。`id`。`WebStorage/<番号>/`の番号であり、`chromium_indexeddb`・`chromium_file_system_entries`の`bucket_id`と結べる |
| `storage_key`     | TEXT。ストレージキー（`StorageKey::Serialize`）                                               |
| `origin`・`top_level_site` | TEXT。null許容。`storage_key`を本節「LevelDBの読み方」の規則で分けたもの             |
| `host`・`name`・`use_count`・`quota`・`persistent`・`durability` | 表の列のまま                                 |
| `last_accessed`・`last_modified`・`expiration` | 時刻（`webkit_us`）。子の`time_kind`                            |
| `folder_present`  | INTEGER（0/1）。`WebStorage/<bucket_id>`のディレクトリがアーティファクトの中にあるか。外を指すリンクは0 |

- `origin`・`top_level_site`・`folder_present`はカタログに`source`を持たない列として宣言し、Runnerが加える
- `last_accessed`・`last_modified`はバケット全体の時刻であり、どの保存の仕組みを使っても進む。File Systemに書いた時刻とは限らない
- 行はバケットがあることを示し、ディスクに何かを置いたことは示さない（標本では行の多くが`folder_present`=0）。サイトのデータを消すと、Chromiumは行とディレクトリを消す。消えた行は復元しない（本節「SQLiteのファイルの読み方」）

### Chromiumの拡張の保存領域（chromium_extension_storage）

拡張機能が`chrome.storage`の`local`・`sync`・`managed`に保存した値のレコードを1行とする（ADR-0098）。拡張機能ごとのLevelDBのディレクトリ（ディレクトリの名前が拡張機能のID）が、次の場所にある（Chromiumの`extensions/browser/api/storage/value_store_util.cc`。commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`）。キーはUTF-8の設定の名前、値は`base::JSONWriter`が書いたJSONの文字列である（`components/value_store/leveldb_value_store.cc`）。`chrome.storage.session`はメモリにだけ置かれ、ディスクに無い。拡張機能の内部の状態・規則・スクリプトを置く`extensions::StateStore`（`extensions/browser/state_store.cc`）も同じ形のLevelDBで、プロファイルに1つずつあり、キーが`<拡張機能のID>.<名前>`である（ADR-0099）。

| ディレクトリ                       | `area`      |
| ---------------------------------- | ----------- |
| `Local Extension Settings/<ID>`    | `local`     |
| `Sync Extension Settings/<ID>`     | `sync`      |
| `Managed Extension Settings/<ID>`  | `managed`   |
| `Local App Settings/<ID>`          | `local_app` |
| `Sync App Settings/<ID>`           | `sync_app`  |
| `Extension State`                  | `state`     |
| `Extension Rules`                  | `rules`     |
| `Extension Scripts`                | `scripts`   |

| カラム名        | 内容                                                                                          |
| --------------- | --------------------------------------------------------------------------------------------- |
| `area`          | TEXT。上表                                                                                     |
| `extension_id`  | TEXT。null許容。`chrome.storage`の領域ではディレクトリの名前、`state`・`rules`・`scripts`ではキーの最初の`.`の前 |
| `key`           | TEXT。null許容。設定の名前。`state`・`rules`・`scripts`ではキーの最初の`.`の後（`alarms`・`context_menus`・`declarative_rules.…`・`dynamic_scripts`等） |
| `value`         | TEXT。null許容。値のJSONの文字列（書かれたまま。解析し直さない）。deleteではnull                 |

- `record_kind`は、キーがUTF-8として読めれば`setting`、読めなければ`other`（`raw_key`にキーの16進）とする。`state`・`rules`・`scripts`で、キーが32文字の`a`〜`p`と`.`で始まらないものも`other`とし、`extension_id`をnullとする。値がUTF-8として読めなければ、本節「列の変換規則」のTEXTと同じくnullとして`details.undecodable_columns`に入れる
- `key`・`value`はMCPでは`text`の型クラスとして絞り込める（`chromium_indexeddb`と同じく、カタログの`json`を付けない）

### ChromiumのService Worker（chromium_service_workers）

`Service Worker/Database`のレコードを1行とする（ADR-0098）。キーと値の形はChromiumの`components/services/storage/service_worker/service_worker_database.cc`の冒頭の記述と`service_worker_database.proto`による。数（`<番号>`）は10進の文字列、区切りは`\x00`である。

| `record_kind`           | キー                                                       | 値                                         |
| ----------------------- | ---------------------------------------------------------- | ------------------------------------------ |
| `db_version`            | `INITDATA_DB_VERSION`                                      | 版（10進の文字列）                          |
| `next_registration_id` / `next_resource_id` / `next_version_id` | `INITDATA_NEXT_REGISTRATION_ID` / `INITDATA_NEXT_RESOURCE_ID` / `INITDATA_NEXT_VERSION_ID` | 次の番号（10進の文字列） |
| `unique_origin`         | `INITDATA_UNIQUE_ORIGIN:` + ストレージキー                  | 空                                         |
| `registration`          | `REG:` + ストレージキー + `\x00` + 登録の番号               | protobufの`ServiceWorkerRegistrationData`  |
| `registration_origin`   | `REGID_TO_ORIGIN:` + 登録の番号                             | ストレージキー                              |
| `resource`              | `RES:` + 版の番号 + `\x00` + リソースの番号                  | protobufの`ServiceWorkerResourceRecord`    |
| `user_data`             | `REG_USER_DATA:` + 登録の番号 + `\x00` + データの名前        | データ（バイト列）                          |
| `has_user_data`         | `REG_HAS_USER_DATA:` + データの名前 + `\x00` + 登録の番号    | 空                                         |
| `uncommitted_resource` / `purgeable_resource` | `URES:` / `PRES:` + リソースの番号          | 空                                         |

ストレージキーは`storage_key`に入れ、`origin`・`top_level_site`に分ける（本節「LevelDBの読み方」のLocal Storage・Session Storageと同じ規則）。上の形に合わないキー（廃止された`INITDATA_DISKCACHE_MIGRATION_NOT_NEEDED`等を含む）と、数が10進でないか64ビットの符号付き整数に収まらないキーは`other`とする。

| カラム名                     | 内容                                                                                   |
| ---------------------------- | -------------------------------------------------------------------------------------- |
| `storage_key` `origin` `top_level_site` | TEXT。null許容。上記                                                          |
| `registration_id`            | INTEGER。null許容。キーの登録の番号                                                     |
| `version_id`                 | INTEGER。null許容。`registration`の値の版の番号、`resource`のキーの版の番号             |
| `resource_id`                | INTEGER。null許容。`resource`・`uncommitted_resource`・`purgeable_resource`のリソースの番号 |
| `scope_url`                  | TEXT。null許容。`registration`のスコープ（2）                                           |
| `script_url`                 | TEXT。null許容。`registration`のスクリプト（3）                                         |
| `is_active`                  | INTEGER（0/1）。null許容。`registration`の5                                             |
| `has_fetch_handler`          | INTEGER（0/1）。null許容。`registration`の6                                             |
| `last_update_check_time`     | 時刻（`webkit_us`）。null許容。`registration`の7。最後に更新を確かめた時刻              |
| `script_response_time`       | 時刻（`webkit_us`）。null許容。`registration`の16。ブラウザがスクリプトを受け取った時刻   |
| `resources_total_size_bytes` | INTEGER。null許容。`registration`の8                                                   |
| `url`                        | TEXT。null許容。`resource`のURL（2）                                                   |
| `size_bytes`                 | INTEGER。null許容。`resource`の大きさ（3）                                             |
| `sha256_checksum`            | TEXT。null許容。`resource`の4（書かれた文字列のまま）                                   |
| `user_data_name`             | TEXT。null許容。`user_data`・`has_user_data`のデータの名前                              |
| `value`                      | TEXT。null許容。`db_version`・`next_*`の値（10進の文字列のまま）、`registration_origin`のストレージキー、`user_data`のデータ（小文字の16進。中身は機能ごとに違う） |
| `fields`                     | TEXT（JSON）。null許容。`registration`の、上の列に入れない項目（下記）                    |

- `fields`は、`registration`の次の項目を、protobufの項目名をキーとし、書かれているものだけ持つJSONのオブジェクトである。列挙と数は数のまま、真偽値は真偽値、文字列は文字列とする。`fetch_handler_skippable_type`（22）・`origin_trial_tokens`（11。`[{"name":…,"tokens":[…]}]`）・`navigation_preload_state`（12。`{"enabled":…,"header":…}`）・`used_features`（13。数の配列）・`update_via_cache`（14）・`script_type`（15）・`cross_origin_embedder_policy_value`（17）・`cross_origin_embedder_policy_reporting_endpoint`（18）・`cross_origin_embedder_policy_report_only_value`（19）・`cross_origin_embedder_policy_report_only_reporting_endpoint`（20）・`ancestor_frame_type`（21）・`policy_container_policies`（23。`{"referrer_policy":…,"sandbox_flags":…,"ip_address_space":…}`）・`router_rules`（24。入れ子が深いので、メッセージのバイト列の小文字の16進）・`has_hid_event_handlers`（25）・`has_usb_event_handlers`（26）
- protobufは、知らない番号の項目を飛ばし、その番号と値（varintは数、それ以外は小文字の16進）を`details.unknown_fields`（番号→値の配列）に残す。入れ子のメッセージの中の知らない番号は、根のメッセージからの番号を`.`でつないだ名前（`12.99`は項目12の中の99、`11.1.77`は項目11の中の1の中の77）で残す。同じ番号の項目が2回以上現れたら、protobufの規則どおり、埋め込みのメッセージはつないで1つとして読み（後のスカラーが勝ち、repeatedは足す）、単数のスカラー・文字列・bytesは最後の値をとり、repeatedの数はpackedでもunpackedでも読む。protobufとして読めない値（途中で終わる、知らない形式の種類、期待した形式の種類と違う等。`required`の項目が無いだけなら読めた項目を残し、無い項目の列はnull）は、値から読む列をnullとし、`details.unparsed_value`に16進を入れる。警告しない（Local Storageの`write_meta`・`access_meta`と同じ）
- 値が10進であるべき`db_version`・`next_*`の値も、`value`に書かれたまま入れる（変換しない）
- `last_update_check_time`・`script_response_time`は1601-01-01 UTCからのマイクロ秒（`Time::FromDeltaSinceWindowsEpoch`）であり、パターンBの子とする

### Chromiumの通知（chromium_notifications）

`Platform Notifications`のレコードを1行とする（ADR-0098）。キーと値の形はChromiumの`content/browser/notifications/notification_database.cc`・`notification_database_data.proto`・`notification_database_resources.proto`・`notification_database_conversions.cc`による。

| `record_kind` | キー                                                       | 値                                              |
| ------------- | ---------------------------------------------------------- | ----------------------------------------------- |
| `data`        | `DATA:` + オリジンの識別子 + `\x00` + 通知の番号           | protobufの`NotificationDatabaseDataProto`       |
| `resources`   | `RESOURCES:` + オリジンの識別子 + `\x00` + 通知の番号      | protobufの`NotificationDatabaseResourcesProto`  |

オリジンの識別子（`https_example.com_0`）は、`chromium_indexeddb`と同じ規則でオリジンにして`origin`に入れる。上の形に合わないキーは`other`とする。

| カラム名                          | 内容                                                                          |
| --------------------------------- | ----------------------------------------------------------------------------- |
| `origin`                          | TEXT。null許容。キーのオリジンの識別子から                                      |
| `notification_id`                 | TEXT。null許容。キーの通知の番号                                                |
| `persistent_notification_id`      | INTEGER。null許容。`data`の1（古い番号）                                        |
| `service_worker_registration_id`  | INTEGER。null許容。`data`の3。`chromium_service_workers`の`registration_id`と結べる |
| `replaced_existing_notification`  | INTEGER（0/1）。null許容。`data`の6                                             |
| `num_clicks`                      | INTEGER。null許容。`data`の7                                                   |
| `num_action_button_clicks`        | INTEGER。null許容。`data`の8                                                   |
| `creation_time`                   | 時刻（`webkit_us`）。null許容。`data`の9（`creation_time_millis`。名前に反してChromiumは1601-01-01 UTCからのマイクロ秒で書く）。Chromiumが通知を記録した時刻 |
| `time_until_first_click_millis` / `time_until_last_click_millis` / `time_until_close_millis` | INTEGER。null許容。`data`の10・11・12（作ってからのミリ秒。時刻に直さない） |
| `closed_reason`                   | INTEGER。null許容。`data`の13（0: USER・1: DEVELOPER・2: UNKNOWN）              |
| `title` `body` `lang` `tag`       | TEXT。null許容。`data`の`notification_data`（4）の1・4・3・5                    |
| `direction`                       | INTEGER。null許容。同2                                                         |
| `image` `icon` `badge`            | TEXT。null許容。同15・6・14（URL）                                             |
| `notification_time`               | 時刻（`webkit_us`）。null許容。同12（`timestamp`。通知に保存されたタイムスタンプ。サイトが指定でき、指定が無いときはChromiumが通知を作った時刻を入れる。表示した時刻ではない） |
| `show_trigger_time`               | 時刻（`webkit_us`）。null許容。同16。サイトが表示を求めた時刻（予約した通知）       |
| `renotify` `silent` `require_interaction` | INTEGER（0/1）。null許容。同13・7・11                                   |
| `vibration_pattern`               | TEXT（JSON）。null許容。同9（数の配列）                                         |
| `actions`                         | TEXT（JSON）。null許容。同10。`[{"action":…,"title":…,"icon":…,"type":…,"placeholder":…}]`（書かれた項目だけ） |
| `data`                            | TEXT。null許容。同8。Blinkで直列化した値で、`chromium_indexeddb`の「値の読み方」のBlinkの封筒・V8の直列化（包みは無い）を読み、同節「JSONの形」のJSONにする |
| `has_triggered` `is_shown_by_browser` | INTEGER（0/1）。null許容。`data`の14・15                                  |
| `serialized_metadata`             | TEXT（JSON）。null許容。`data`の16（文字列から文字列への対応のオブジェクト）    |
| `resource_image` `resource_icon` `resource_badge` | TEXT（小文字の16進）。null許容。`resources`の1・2・3（画像のバイト列） |
| `resource_action_icons`           | TEXT（JSON）。null許容。`resources`の4（16進の文字列の配列）                    |

- 時刻（`creation_time`・`notification_time`・`show_trigger_time`）はパターンBの子とする。0はnullとする（本節「列の変換規則」）
- どれもユーザーに表示した時刻ではない。`show_trigger_time`を持ち`has_triggered`が0の通知は、まだ表示されていない（Chromiumの`platform_notification_context_impl.cc`の`CanTrigger`・`IsVisibleNotification`）。表示した時刻は記録されておらず、求めない
- protobufの読み方（知らない番号、読めない値）は`chromium_service_workers`と同じである。`data`の値を読めないときは、`data`をnullとし、`details.unparsed_data`に16進を入れる（行の他の列は残す。警告しない）
- `data`は`chromium_indexeddb`の`value`と同じく、JSONの文字列を入れたTEXTであり、カタログの`json`を付けない

### Chromiumのサイトの特徴（chromium_site_characteristics）

`Site Characteristics Database`のレコードを1行とする（ADR-0099）。タブがバックグラウンドにあるときにサイトが何をしたかを、Chromiumがホストごとに記録する。キーと値の形はChromiumの`components/performance_manager/persistence/site_data/leveldb_site_data_store.cc`・`site_data.proto`・`site_data_impl.h`（commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`）による。

| `record_kind` | キー                                       | 値                                  |
| ------------- | ------------------------------------------ | ----------------------------------- |
| `site`        | ホスト名のMD5の小文字の16進（32文字）      | protobufの`SiteDataProto`           |
| `db_version`  | `database_metadata`                        | 版（10進の文字列）                   |

キーはホスト名を復元できない。ホスト名から同じMD5を求めれば、他のCapabilityの行と結べる。上の形に合わないキーは`other`とする。

| カラム名                    | 内容                                                                                    |
| --------------------------- | --------------------------------------------------------------------------------------- |
| `host_md5`                  | TEXT。null許容。`site`のキー                                                              |
| `last_loaded`               | 時刻（`unix_s`）。null許容。1。サイトが読み込まれた状態にあったことを最後に記録した時刻（`site_data_impl.cc`は、最初に読み込んだときと、読み込まれていた最後のものが読み込まれなくなったときに更新する）。タブを閉じた時刻とは限らない（別のサイトへ移っても更新される） |
| `updates_favicon_in_background_time` / `updates_title_in_background_time` / `uses_audio_in_background_time` / `uses_notifications_in_background_time` | 時刻（`unix_s`）。null許容。2・3・4・5の`use_timestamp`（2）。バックグラウンドでファビコン・タイトルを変えた、音を出した、通知を使った（5は廃止）ことを最後に観察した時刻 |
| `updates_favicon_in_background_observed_s` / `updates_title_in_background_observed_s` / `uses_audio_in_background_observed_s` / `uses_notifications_in_background_observed_s` | INTEGER。null許容。同じ項目の`observation_duration`（1。秒） |
| `load_time_estimates`       | TEXT（JSON）。null許容。6。`{"avg_cpu_usage_us":…,"avg_footprint_kb":…,"avg_load_duration_us":…}`（floatは小数、書かれた項目だけ）。NaN・無限大の項目だけ、JSONにできないので文字列`"NaN"`・`"Infinity"`・`"-Infinity"`にし、レコードは読めたものとして残す |
| `value`                     | TEXT。null許容。`db_version`の値（書かれたまま）                                         |

- 時刻はパターンBの子とする。protobufの読み方は「ChromiumのService Worker」と同じである（知らない番号は`details.unknown_fields`、読めない値は`details.unparsed_value`で警告しない）

### ChromiumのGCMの保存領域（chromium_gcm_store）

`GCM Store`と`GCM Store/Encryption`のレコードを1行とする（ADR-0099）。GCM（Firebase Cloud Messaging）は、ブラウザがプッシュのメッセージを受ける仕組みであり、Web Pushの購読・同期・共有等の登録をここに置く。キーと値の形はChromiumの`google_apis/gcm/engine/gcm_store_impl.cc`・`components/gcm_driver/registration_info.cc`・`components/gcm_driver/crypto/gcm_key_store.cc`による。時刻（`<時刻>`）は1601-01-01 UTCからのマイクロ秒の10進である。

| `record_kind`              | キー                                                   | 値                                                            |
| -------------------------- | ------------------------------------------------------ | ------------------------------------------------------------- |
| `device_android_id`        | `device_aid_key`                                       | この端末の番号（10進）                                         |
| `device_security_token`    | `device_token_key`                                     | 暗号化したトークン                                             |
| `registration`             | `reg1-` + アプリのID（`iid-`で始まらない）              | 送信者のID（`,`区切り）+ `=` + 登録の番号、続けて省けるもの`#` + `<時刻>` |
| `instance_id_token`        | `reg1-iid-` + アプリのID + `,` + 許可した相手 + `,` + 範囲 | トークン、続けて省けるもの`#` + `<時刻>`                    |
| `instance_id`              | `iid1-` + アプリのID                                    | Instance IDのデータ（文字列）                                  |
| `incoming_message`         | `incoming1-` + メッセージの番号                          | メッセージの番号 + `|` + 有効期限の`<時刻>`（中身は残らない）     |
| `outgoing_message`         | `outgoing1-` + メッセージの番号                          | 種類の1バイトとprotobuf                                        |
| `gservice_setting`         | `gservice1-` + 設定の名前                               | 値（文字列）                                                   |
| `gservices_digest`         | `gservices_digest`                                     | 文字列                                                        |
| `last_checkin_time`        | `last_checkin_time`                                    | `<時刻>`                                                      |
| `heartbeat`                | `heartbeat1-` + 範囲                                    | 間隔のミリ秒（10進）                                           |
| `last_checkin_accounts_count` / `last_token_fetch_time` / `account` | `last_checkin_accounts_count` / `last_token_fetch_time` / `account1-` + アカウント（いずれも廃止） | 10進 / `<時刻>` / 文字列 |
| `encryption_key`           | （`GCM Store/Encryption`）アプリのID、または アプリのID + `,` + 許可した相手 | protobufの`EncryptionData`（鍵の対と認証の秘密）  |

上の形に合わないキーは`other`とする。

| カラム名              | 内容                                                                                        |
| --------------------- | ------------------------------------------------------------------------------------------- |
| `app_id`              | TEXT。null許容。`registration`・`instance_id_token`・`instance_id`・`encryption_key`のアプリのID（Web Pushでは`wp:<オリジン>#<番号>`等） |
| `authorized_entity`   | TEXT。null許容。`instance_id_token`・`encryption_key`の許可した相手                        |
| `scope`               | TEXT。null許容。`instance_id_token`の範囲、`heartbeat`の範囲                                |
| `sender_ids`          | TEXT。null許容。`registration`の送信者のID（書かれたまま。`,`区切り）                      |
| `registration_id`     | TEXT。null許容。`registration`の登録の番号、`instance_id_token`のトークン                   |
| `persistent_id`       | TEXT。null許容。`incoming_message`・`outgoing_message`のメッセージの番号                   |
| `name`                | TEXT。null許容。`gservice_setting`の設定の名前、`account`のアカウント                       |
| `value`               | TEXT。null許容。値（UTF-8として読める値は文字列のまま。`device_security_token`・`outgoing_message`・`encryption_key`と、UTF-8として読めない値は小文字の16進）。`registration`・`instance_id_token`・`incoming_message`でも、分けた列に加えて書かれたままの値を入れる |
| `last_validated`      | 時刻（`webkit_us`）。null許容。`registration`・`instance_id_token`の`#`の後。`#`が無い古い形ではnull（`registration_info.cc`の`Deserialize`はこの形も受け付ける） |
| `expiration_time`     | 時刻（`webkit_us`）。null許容。`incoming_message`の`|`の後（受け取った時刻にChromiumの保持期間を足したもの。受け取った時刻は求めない） |
| `last_checkin_time`   | 時刻（`webkit_us`）。null許容。`last_checkin_time`の値。Chromiumは`Time::ToInternalValue`で書く |
| `last_token_fetch_time` | 時刻（`webkit_us`）。null許容。`last_token_fetch_time`の値                                 |

- 時刻はパターンBの子とする。`registration`の`=`、`incoming_message`の`|`が無い値と、時刻が10進でないか64ビットの符号付き整数に収まらない値は、分けた列（時刻が読めないときはその時刻だけ）をnullとし、`value`は書かれたまま残す（警告しない）。`#`が無いのは正しい形であり、`last_validated`だけがnullになる
- `encryption_key`の秘密鍵・`device_security_token`も、ほかのBLOBと同じく復号も伏せもせずに16進で格納する（本節「列の変換規則」）

### Chromiumの同期データ（chromium_sync_data・chromium_sync_navigations）

`Sync Data/LevelDB`のレコードを読む（ADR-0100。`device_info`・`sessions`以外の型はADR-0123）。Chromeの同期（Chrome Sync。Edgeは同じ仕組みで自社のサーバへ同期する）が、データの型ごとに手元に置いた写しと、その同期の状態である。キーと値の形はChromiumの`components/sync/model/blocking_data_type_store_impl.cc`・`data_type_store_backend.cc`と`components/sync/protocol/`の`.proto`（commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`）による。

| `record_kind`      | キー                                                         | 値                                                           |
| ------------------ | ------------------------------------------------------------ | ------------------------------------------------------------ |
| `data`             | [`A-`] + 型の名前 + `-dt-` + ストレージキー                   | 型ごとのprotobuf（`device_info`は`DeviceInfoSpecifics`、`sessions`は`SessionSpecifics`等） |
| `metadata`         | [`A-`] + 型の名前 + `-md-` + ストレージキー                   | protobufの`EntityMetadata`                                    |
| `global_metadata`  | [`A-`] + 型の名前 + `-GlobalMetadata`                         | protobufの`DataTypeState`                                     |
| `schema_descriptor` | `_mts_schema_descriptor`                                    | protobuf（版）                                                |

`A-`はアカウントに結び付けた保存（`account_storage`が1）を表す。型の名前はChromiumの`data_type.cc`の名前（`device_info`・`sessions`・`preferences`等）で、Edgeは独自の型（`edge_hub_app_usage`等）も書く。型の名前は知らないものも書かれたまま入れる。上の形に合わないキーは`other`とする。

**`chromium_sync_data`:** レコードを1行とする。

| カラム名                | 内容                                                                                    |
| ----------------------- | --------------------------------------------------------------------------------------- |
| `data_type`             | TEXT。null許容。型の名前                                                                  |
| `account_storage`       | INTEGER（0/1）。null許容。キーが`A-`で始まるか                                            |
| `storage_key`           | TEXT。null許容。ストレージキーがUTF-8として読め、制御文字を含まなければその文字列           |
| `raw_storage_key`       | TEXT（小文字の16進）。null許容。`storage_key`にできないストレージキー（`sessions`のキーはPickleで、こちらになる） |
| `value`                 | TEXT（小文字の16進）。null許容。解読しない`data`・`global_metadata`と`schema_descriptor`の値 |
| `client_tag_hash` `server_id` `specifics_hash` | TEXT。null許容。`metadata`の1・2・9                              |
| `is_deleted`            | INTEGER（0/1）。null許容。`metadata`の3                                                  |
| `sequence_number` `acked_sequence_number` `server_version` | INTEGER。null許容。`metadata`の4・5・6                  |
| `creation_time` `modification_time` | 時刻（`unix_ms`）。null許容。`metadata`の7・8                                 |
| `cache_guid` `client_name` `sync_user_agent` `chrome_version` `signin_scoped_device_id` `model` `manufacturer` `full_hardware_class` | TEXT。null許容。`device_info`の1・2・4・5・7・11・12・16 |
| `device_type` `os_type` `device_form_factor` | INTEGER。null許容。`device_info`の3・19・20（数のまま）              |
| `last_updated_time`     | 時刻（`unix_ms`）。null許容。`device_info`の8                                              |
| `session_tag`           | TEXT。null許容。`sessions`の1                                                            |
| `tab_node_id`           | INTEGER。null許容。`sessions`の4                                                         |
| `session_start_time`    | 時刻（`unix_ms`）。null許容。`sessions`のヘッダ（2）の6。その端末で同期のセッションを始めた（サインインした、または`sessions`の型を有効にした）時刻。ブラウザの起動時刻ではない。M130より前に始めたセッションには無い |
| `tab_id` `window_id`    | INTEGER。null許容。`sessions`のタブ（3）の1・2                                            |
| `last_active_time`      | 時刻（`unix_ms`）。null許容。`sessions`のタブの14                                          |
| `pref_name` `pref_value` `extension_id` `setting_key` `setting_value` `title` `url` | TEXT。null許容。他の型の値（下記） |
| `date_created` `last_modified` `first_install_time` `latest_install_time` `last_launch_time` `last_badging_time` `manifest_update_time` `tab_group_creation_time` `tab_group_update_time` `client_consent_time` `event_time` | 時刻。null許容。他の型の値。形式（`webkit_us`・`unix_ms`）は下記の型ごとの表による |
| `fields`                | TEXT（JSON）。null許容。上の列に入れない解読した項目（下記）                               |

- `fields`は、`device_info`・`sessions`・`metadata`の、上の列に入れない項目を、protobufの項目名をキーとしたJSONにする。`device_info`の`feature_fields`等の入れ子のメッセージ、`sessions`のヘッダの`client_name`・`device_form_factor`・`device_type`・`window`（`[{"window_id":…,"selected_tab_index":…,"browser_type":…,"tab":[…]}]`）、タブの`tab_visual_index`・`current_navigation_index`・`pinned`・`extension_app_id`・`browser_type`、`metadata`の`base_specifics_hash`・`deleted_by_version`等である。`bytes`は小文字の16進。タブの`navigation`は`fields`に入れず、`chromium_sync_navigations`の行にする。`metadata`の`possibly_trimmed_base_specifics`（13）・`unique_position`（11）等の入れ子は16進で`fields`に入れる
- protobufの読み方は「ChromiumのService Worker」と同じである（知らない番号は`details.unknown_fields`。Edgeは`EntityMetadata`の1000・1014、`TabNavigation`の1001等を書く。読めない値は`details.unparsed_value`で警告しない）
- `metadata`・`device_info`・`sessions`の時刻の列（`creation_time`・`modification_time`・`last_updated_time`・`session_start_time`・`last_active_time`）は、いずれも1970-01-01 UTCからのミリ秒で、パターンBの子とする。他の型の時刻の列の形式は、下記の型ごとの表による。`fields`に残す項目の時刻（`device_info`の`deprecated_backup_timestamp`（6）、`feature_fields`の`auto_sign_out_last_signin_timestamp_windows_epoch_micros`（1601-01-01 UTCからのマイクロ秒）等）は、書かれた整数のまま残し、時刻に直さない

**`device_info`・`sessions`以外の型:** 次の型の`data`の値と、すべての型の`global_metadata`の値を解読する（ADR-0123）。値の形は型ごとに違う。多くの型は`PersistedEntityData`（8: `name`、21: `EntitySpecifics`）に包んだ型ごとのメッセージを書き、いくつかの型は型ごとのメッセージをそのまま書く。

| 型 | 値 | 列 | 時刻の列 |
| --- | --- | --- | --- |
| `preferences` | `PersistedEntityData`の`PreferenceSpecifics` | `pref_name`（1）・`pref_value`（2。設定の値のJSONの文字列のまま） | — |
| `priority_preferences` | `PersistedEntityData`の`PriorityPreferenceSpecifics`の`preference`（1） | 同上 | — |
| `extensions` | `PersistedEntityData`の`ExtensionSpecifics` | `extension_id`（1） | — |
| `apps` | `PersistedEntityData`の`AppSpecifics` | `extension_id`（`extension`（1）の1） | — |
| `extension_settings` | `PersistedEntityData`の`ExtensionSettingSpecifics` | `extension_id`（1）・`setting_key`（2）・`setting_value`（3。JSONの文字列のまま） | — |
| `themes` | `PersistedEntityData`の`ThemeSpecifics` | — | — |
| `search_engines` | `PersistedEntityData`の`SearchEngineSpecifics` | `title`（1: `short_name`）・`url`（4） | `date_created`（7）・`last_modified`（17）。`webkit_us` |
| `web_apps` | ChromiumのWebアプリの記録（`chrome/browser/web_applications/proto/web_app.proto`の`WebApp`。同期の値`WebAppSpecifics`を1に持つ） | `title`（2: `name`）・`url`（1の`start_url`（1）） | `first_install_time`（16）・`latest_install_time`（64）・`last_launch_time`（15）・`last_badging_time`（31）・`manifest_update_time`（39）。`unix_ms` |
| `saved_tab_group` | `SavedTabGroupData`（`components/saved_tab_groups/proto/saved_tab_group_data.proto`）の`specifics`（2）の`SavedTabGroupSpecifics` | `title`（グループの4の2、またはタブの5の4）・`url`（タブの5の3） | `tab_group_creation_time`（2）・`tab_group_update_time`（3）。`webkit_us` |
| `user_consent` | `UserConsentSpecifics`（そのまま） | — | `client_consent_time`（12）。`webkit_us` |
| `user_events` | `UserEventSpecifics`（そのまま） | — | `event_time`（1）。`webkit_us` |
| `account_setting` | `AccountSettingSpecifics`（そのまま） | `pref_name`（1） | — |
| （すべての型の`global_metadata`） | `DataTypeState` | — | — |

- 時刻の列は、上の列と同じくパターンBの子とする。`webkit_us`は1601-01-01 UTCからのマイクロ秒、`unix_ms`は1970-01-01 UTCからのミリ秒である（どちらもChromiumの`.proto`の注記と、値を書くコードによる）。`web_apps`の`origin_association_last_validation_check_time`（83）等、関連の確認の時刻は`fields`に整数のまま残す
- `web_apps`の記録は、Chromiumが手元のWebアプリ（PWA）ごとに持つ記録であり、同期しないアプリも含む。`last_launch_time`はそのアプリを最後に起動した時刻である
- 上の列に入れない項目は、protobufの項目名をキーとして`fields`に入れる（`PersistedEntityData`の`name`は`entity_name`、`SavedTabGroupData`の`version`（1）は`SavedTabGroupSpecifics`の`version`（7）と区別して`data_version`）。項目名を付けるのは、上の表のメッセージと、その中の`WebAppSpecifics`・`ExtensionSpecifics`（`apps`の1）・`PreferenceSpecifics`（`priority_preferences`の1）・`SavedTabGroup`・`SavedTabGroupTab`だけである。それ以外の入れ子のメッセージ（`WebApp`の`manifest_icons`・`sources`、`DataTypeState`の`progress_marker`等）は16進で`fields`に入れる。数の列挙（`launch_type`・`is_active`・`color`・`initial_sync_state`等）は数のまま入れる
- 知らない番号・読めない値の扱いは、`device_info`・`sessions`と同じである（`details.unknown_fields`・`details.unparsed_value`。警告しない）
- 解読した`data`・`global_metadata`の`value`はnullとする。上の表に無い型（標本の無いChromiumの型と、Edgeの独自の型）は、これまでどおり`value`に16進で残す（12章）

**`chromium_sync_navigations`:** `sessions`の`data`のputのうちタブ（3）を持つものの、`navigation`（7）の1つを1行とする。`session_tag`が示す端末のタブの閲覧の記録であり、その端末はこの端末自身のこともあれば、同期した別の端末のこともある（Chromiumの`SessionSyncBridge`は、この端末のセッションも同じ保存領域に書く）。どの端末かは、同じ`session_tag`のヘッダの`fields`の`client_name`で分かる

| カラム名              | 内容                                                                             |
| --------------------- | -------------------------------------------------------------------------------- |
| `record_offset` `sequence` `is_latest` | タブのレコードのもの。LevelDBの共通の列のうち、この3つだけを持つ（`operation`は常にput、`record_kind`・`raw_key`は持たない）。`source_file`はタブのレコードのファイル |
| `nav_index`           | INTEGER。タブの中のナビゲーションの0始まりの位置                                  |
| `session_tag` `tab_node_id` `tab_id` `window_id` | タブのレコードの値                                   |
| `url`                 | TEXT。null許容。2（`virtual_url`）                                                |
| `referrer`            | TEXT。null許容。3                                                                 |
| `title`               | TEXT。null許容。4                                                                 |
| `transition`          | INTEGER。null許容。6（数のまま）                                                   |
| `redirect_type`       | INTEGER。null許容。7                                                              |
| `unique_id` `global_id` | INTEGER。null許容。8・15                                                        |
| `navigation_time`     | 時刻（`unix_ms`）。null許容。9（`timestamp_msec`。戻る・進むで更新されうる）        |
| `http_status_code`    | INTEGER。null許容。20                                                             |
| `favicon_url`         | TEXT。null許容。17                                                                |
| `fields`              | TEXT（JSON）。null許容。上の列に入れない項目（`navigation_forward_back`・`navigation_from_address_bar`・`navigation_home_page`・`correct_referrer_policy`・`password_state`・廃止された項目等） |

- `row_id`は、ファイルの中で読んだ順のナビゲーションの0始まりの番号とする（`chromium_sync_data`の行とは別の番号）。パターンAで、時刻は`navigation_time`だけである
- 同じタブのレコードは、上書きと削除の前のものも行になる（`is_latest`はタブのレコードのもの）。同じナビゲーションが、タブのレコードの数だけ繰り返し現れる
- deleteのレコードと、タブを持たない`sessions`のレコードは行にしない（`chromium_sync_data`の行として残る）

### Chromiumの共有protoデータベース（chromium_shared_proto_db）

`shared_proto_db`と`shared_proto_db/metadata`のレコードを1行とする（ADR-0125）。Chromiumの複数の機能（クライアント）が、1つのLevelDBに機能ごとのprotobufを書く（`components/leveldb_proto/`）。キーの先頭の番号が機能を表す（`components/leveldb_proto/public/shared_proto_database_client_list.h`の`ProtoDbType`、commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`）。

| `record_kind`     | ディレクトリ | キー | 値 |
| ----------------- | ------------ | ---- | -- |
| `data`            | `shared_proto_db` | 機能の番号（10進）+ `_` + 機能のキー | 機能ごとのprotobuf |
| `metadata`        | `shared_proto_db/metadata` | 機能の番号 + `_` | `SharedDBMetadataProto`（その機能の移行の状態） |
| `global_metadata` | `shared_proto_db/metadata` | `__global` | `SharedDBMetadataProto` |

| カラム名 | 内容 |
| --- | --- |
| `client_id` | INTEGER。null許容。機能の番号 |
| `client` | TEXT。null許容。機能の名前（`shared_proto_database_client_list.cc`の`ProtoDbTypeToString`の名前。`DownloadDB`・`DownloadService`・`FeatureEngagementTrackerEventStore`等）。知らない番号はnull |
| `entry_key` | TEXT。null許容。機能のキー（番号と`_`の後ろ） |
| `value` | TEXT（小文字の16進）。null許容。解読しない値 |
| `download_guid` `url` `url_chain` `referrer_url` `tab_url` `tab_referrer_url` `mime_type` `original_mime_type` `current_path` `target_path` | TEXT。null許容。ダウンロードの値（下記。`url_chain`はJSON配列、`url`はその最後） |
| `download_id` `total_bytes` `received_bytes` `state` `danger_type` `interrupt_reason` | INTEGER。null許容。DownloadDBの値（数のまま） |
| `feature_name` | TEXT。null許容。FeatureEngagementの機能・イベントの名前 |
| `download_start_time` `download_end_time` | 時刻（`webkit_ms`）。null許容。DownloadDBの開始・終了の時刻 |
| `entry_create_time` `entry_completion_time` | 時刻（`webkit_us`）。null許容。DownloadServiceの記録を作った・終えた時刻 |
| `fields` | TEXT（JSON）。null許容。上の列に入れない解読した項目 |

次の機能の`data`の値と、すべての`metadata`・`global_metadata`の値を解読する。他の機能（機械学習の信号・動画とWebRTCの統計・最適化のヒント等）の値は`value`に16進で残す（12章）。

| 番号 | 機能 | 値 | 列 |
| --- | --- | --- | --- |
| 21 | `DownloadDB` | `DownloadDBEntry`（`components/download/database/proto/download_entry.proto`）の`download_info`（1） | `download_guid`（1）・`download_id`（2）と、`in_progress_info`（4）の`url_chain`（1）・`referrer_url`（2）・`tab_url`（4）・`tab_referrer_url`（5）・`total_bytes`（10）・`mime_type`（11）・`original_mime_type`（12）・`current_path`（13）・`target_path`（14）・`received_bytes`（15）・`start_time`（16）・`end_time`（17）・`state`（21）・`danger_type`（22）・`interrupt_reason`（23） |
| 9 | `DownloadService` | `Entry`（`components/download/internal/background_service/proto/entry.proto`） | `download_guid`（2）・`url_chain`（16）と`url`（その最後。無ければ`request_params`（4）の`url`（1））・`target_path`（6: `target_file_path`）・`create_time`（7）・`completion_time`（8） |
| 3 | `FeatureEngagementTrackerEventStore` | `Event`（`components/feature_engagement/internal/proto/feature_event.proto`） | `feature_name`（1） |
| 4 | `FeatureEngagementTrackerAvailabilityStore` | `Availability`（`availability.proto`） | `feature_name`（1） |

- DownloadDBは、Chromiumがダウンロードの進み具合を保存する記録である（履歴の`History`の`downloads`とは別）。終わったダウンロードの記録はChromiumが消すが、LevelDBの古いレコードに値が残ることがあり、それも行になる（`is_latest`が0の行）
- DownloadDBの時刻は1601-01-01 UTCからのミリ秒（`download_db_conversions.cc`の`FromTimeToMilliseconds`）で、時刻の無いことを-1で書く。-1はnullとし、`details.unconvertible_times`に入れない。DownloadServiceの時刻は`base::Time`の内部値（1601-01-01 UTCからのマイクロ秒）である
- `current_path`・`target_path`はPickleにした`base::FilePath`である（`base/files/file_path.cc`の`WriteToPickle`）。Windowsは長さを文字数とするUTF-16LE、Linuxは長さをバイト数とするバイト列（UTF-8として読む）を書く。Pickleは4バイトにそろえるため、短いパスでは両方の形が中身の大きさに合うことがある（Linuxの`/a`）。そこで、中身の大きさに合う形をそれぞれ文字として読み、読めないものとNULを含むもの（`FilePath`はNULを含まない）を候補から外す。候補が1つだけ残ればそれとし、2つ残っても同じ文字列（空のパス）ならそれとする。残らない値と、違う文字列が2つ残る値はnullとして、16進を`details.undecodable_columns`に入れる
- DownloadServiceは、Chromium自身が裏で行うダウンロード（最適化のモデル・Background Fetch等）の記録であり、`name_space`（どの機能のダウンロードか）・`state`は`fields`に数のまま入れる。`state`はDownloadDBの`state`と意味が違うため列に入れない
- FeatureEngagementの`Event`は、機能の案内（IPH）等のイベントの日ごとの回数（`events`の`day`・`count`・`snooze_count`）を、`Availability`はその機能が使えるようになった日（`day`）を持つ。日は1970-01-01 UTCからの日数（`system_time_provider.cc`）で、`fields`に整数のまま入れ、時刻に直さない
- 上の列に入れない項目は、protobufの項目名をキーとして`fields`に入れる。項目名を付けるのは上の表のメッセージと、その中の`InProgressInfo`・`UkmInfo`・`ReceivedSlice`・`HttpRequestHeader`・`RequestParams`・`RequestHeader`・`CustomData`・`Event`の`Count`だけで、他の入れ子のメッセージは16進で入れる。`hash`（DownloadDBのSHA-256。バイト列の文字列）は小文字の16進で入れる
- 知らない番号・読めない値の扱いは、本節「Chromiumの同期データ」と同じである（`details.unknown_fields`・`details.unparsed_value`。警告しない）。解読した値の`value`はnullとする
- 時刻を2つ以上持つため、パターンBとする

### Chromiumのキャッシュ（chromium_cache）

HTTPのキャッシュ（`Cache/Cache_Data`、古いChromiumは`Cache`）と、Service Workerのスクリプトのキャッシュ（`Service Worker/ScriptCache`）のエントリを1行とする（ADR-0101・ADR-0119）。HTTPのキャッシュは、プロファイルの中にあるもののほか、ローカルのプロファイル（LinuxとWindowsのOpera。本節「プロファイルとブラウザ」、ADR-0146）のものも読む。HTTPのキャッシュは、Windowsではblockfile形式（`index`・`data_0`〜`data_3`・`f_*`）、Linux・Androidではsimple形式であり、どちらも読む。`ScriptCache`はsimple形式である。形式はディレクトリの`index`の先頭で見分ける（blockfileは`0xC103CAC3`、simpleは本節「Chromiumのsimple形式のキャッシュ」のマジックナンバー）。以下のエントリのたどり方・アドレス・ランキングのノードはblockfileのものであり、simple形式のエントリの読み方は同節による。形式の正本はChromiumの`net/disk_cache/blockfile/disk_format.h`・`disk_format_base.h`・`addr.h`と、エントリの0番の流れについては`net/http/http_response_info.cc`（`InitFromPickle`）・`http_cache.cc`・`net/cert/x509_certificate.cc`・`signed_certificate_timestamp.cc`・`net/http/http_vary_data.cc`・`net/base/proxy_chain.cc`・`base/pickle.cc`（commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`）である。`Code Cache`は`chromium_code_cache`、`Service Worker/CacheStorage`は`chromium_cache_storage`で読む。シェーダのキャッシュ（`GPUCache`・`Dawn*`・`ShaderCache`）は読まない（12章）。

**エントリのたどり方:**

- `index`は、ヘッダ（マジックナンバー`0xC103CAC3`、版2.0・2.1・3.0）と、ハッシュの表（`table_len`個。0なら0x10000個）のアドレスの並びである。表のアドレスから、エントリの`next`の連鎖をたどる。同じアドレスに2回来たら連鎖を止める。たどれないエントリ（`data_1`等の確保した・していないブロック、表から外れたもの）は探さない
- アドレス（`CacheAddr`、32ビット）は、最上位ビットが初期化済み、次の3ビットがファイルの種類（0: 外部ファイル`f_<下位28ビットの6桁の16進>`、1: ランキング36バイト、2: 256バイト、3: 1 KiB、4: 4 KiBのブロック）、ブロックのファイルではブロック数−1（2ビット）・ファイルの番号（`data_<番号>`。8ビット）・先頭のブロックの番号（16ビット）である。ブロックの位置はファイルの先頭から8192バイト（ヘッダ。マジックナンバー`0xC104CAC3`）+ ブロックの番号×ブロックの大きさ
- エントリ（`EntryStore`、256バイトのブロック1〜4個）は、キーのハッシュ・`next`・ランキングのノードのアドレス・再利用と再取得の回数・状態・作った時刻・キーの長さ・長いキーのアドレス・4つの流れの大きさとアドレス・フラグと、キー（96バイト目から。長ければ続くブロックへ、さらに長ければ`long_key`のアドレス）を持つ。`self_hash`は確かめない
- ランキングのノード（36バイト）は、最後に使った時刻と、2つ目の時刻（`no_longer_used_last_modified`）を持つ。2つ目は、名前のとおり以前は最後に変えた時刻だったが、現行のChromiumは`EntryImpl::SetTimes`等で最後に使った時刻と同じ値を書く。リソースを変えた証拠として扱わない
- 読めないブロック（ファイルが無い、範囲の外、初期化されていないアドレス）は、そのエントリ（または流れ）を飛ばし、`W_BROWSER_CACHE_INVALID`（`reason`にファイルとアドレス）を記録する

**キー:** HTTPのキャッシュのキーは、前置き、[`_dk_` + [`s_`] + [`cn_`] + 分離のキー + ` `]、URLの順である（`http_cache.cc`の`GenerateCacheKey`・`GetResourceURLFromHttpCacheKey`）。前置きは`<10進>/`が0〜2個である（現行は資格情報の印とアップロードの番号の2つ、2018年のChromiumはPOSTの応答にアップロードの番号だけの1つ、それより前はURLだけで0個）。URLは最後の` `の後ろ（`_dk_`が無ければ前置きの後ろ全体）とする。`http`とするのは、前置きと`_dk_`の部分を除いたURLが方式（`scheme:`）で始まるものだけで、ブロックファイルが疎なデータの子に付ける`Range_`で始まるキーなど、それ以外は`other`とする（`url`・`isolation_key`はnull）。`quicserverinfo:`で始まるキーはQUICのサーバの情報で、0番の流れを読まない。

| `record_kind`       | キー                                      |
| ------------------- | ----------------------------------------- |
| `http`              | 上記のHTTPのキャッシュのキー              |
| `quic_server_info`  | `quicserverinfo:` + オリジン               |
| `service_worker_script` | `ScriptCache`のエントリ。キーはService Workerのリソースの番号（10進）。0番の流れは`http`と同じ応答の情報 |
| `other`             | いずれでもないもの（UTF-8として読めないキーを含む） |

**0番の流れ（応答の情報）:** `http`のエントリの0番の流れは、`base::Pickle`（4バイトの中身の長さの後ろに、4バイトに揃えた値の並び）に書いた`HttpResponseInfo`である。`InitFromPickle`の順に、フラグ（int。下位8ビットが版で3だけを読む）、フラグの31ビット目が立っていれば追加のフラグ、要求と応答の時刻（int64。1601-01-01 UTCからのマイクロ秒）、追加のフラグの2ビット目なら元の応答の時刻、ヘッダ（文字列。行の区切りは`\0`）、以下フラグに応じて証明書の連鎖（数とDERの文字列）、証明書の状態、セキュリティのビット、SSLの接続の状態、SCT（数と各SCT・状態）、Varyのデータ、接続先のホストとポート、ALPN、接続の種類、鍵交換のグループ、古さの期限、署名の算法、DNSの別名、実行の番号、プロキシの連鎖、符号化した本体の大きさ、zstdを展開した大きさを読む。

- Varyのデータは、ハッシュの種類（int。0: MD5・1: SHA-256）と値である。2018年のChromiumは種類を書かずMD5の16バイトだけを書いた。種類として読んで続きが読めなければ、16バイトだけの形として読み直す（現行のChromiumは古い形を応答の情報の途中では読めず、そのエントリを捨てる）
- 途中で読めなくなったら、そこまでに読めた列を残し、`details.unparsed_response_info`に流れの16進を入れる（警告しない）

| カラム名                   | 内容                                                                                   |
| -------------------------- | -------------------------------------------------------------------------------------- |
| `cache_key`                | TEXT。null許容。キー（UTF-8として読めなければnullで`raw_key`に16進）                   |
| `raw_key`                  | TEXT（小文字の16進）。null許容。上記                                                   |
| `url`                      | TEXT。null許容。`http`のキーのURL、`quic_server_info`の`quicserverinfo:`の後ろ          |
| `isolation_key`            | TEXT。null許容。`_dk_`の後ろからURLの前の` `まで（`s_`・`cn_`を含めて書かれたまま）       |
| `cache_format`             | TEXT。`blockfile`・`simple`                                                             |
| `entry_address`            | INTEGER。null許容。blockfileのエントリのアドレス（simpleはnull）                         |
| `entry_hash`               | TEXT。null許容。simpleのエントリのハッシュ（ファイル名の16桁の小文字の16進。blockfileはnull） |
| `service_worker_resource_id` | INTEGER。null許容。`service_worker_script`のキーの番号。`chromium_service_workers`の`resource`の行の`resource_id`と結べ、スクリプトのURLはそちらにある |
| `key_hash`                 | INTEGER。エントリのキーのハッシュ（blockfileはエントリの値、simpleはファイルのヘッダの値）  |
| `reuse_count` `refetch_count` `entry_state` `entry_flags` | INTEGER。null許容。blockfileのエントリの値（数のまま。simpleはnull） |
| `creation_time`            | 時刻（`webkit_us`）。null許容。blockfileのエントリを作った時刻（simpleはnull）            |
| `last_used`                | 時刻（`webkit_us`）。null許容。blockfileはランキングのノードの最後に使った時刻、simpleは索引の最後に使った時刻（版9の索引の`ScriptCache`はnull。本節「Chromiumのsimple形式のキャッシュ」） |
| `no_longer_used_last_modified` | 時刻（`webkit_us`）。null許容。ランキングのノードの2つ目の時刻（上記。版によって意味が違い、現行では`last_used`と同じ値） |
| `request_time` `response_time` `original_response_time` | 時刻（`webkit_us`）。null許容。応答の情報                          |
| `response_info_flags`      | INTEGER。null許容。応答の情報のフラグ（数のまま。版・切り詰め・SPDY等のビット）         |
| `http_status_code`         | INTEGER。null許容。ヘッダの最初の行の2つ目の語                                          |
| `response_headers`         | TEXT。null許容。ヘッダ（`\0`を改行に換えたもの）                                        |
| `content_type` `content_encoding` `content_length` | TEXT。null許容。ヘッダの同じ名前（大文字小文字を区別しない）の最初の値 |
| `socket_address` `socket_port` | TEXT・INTEGER。null許容。接続先（書かれたまま。プロキシ経由ならプロキシ）            |
| `alpn_protocol`            | TEXT。null許容                                                                          |
| `connection_info`          | INTEGER。null許容。接続の種類（数のまま）                                               |
| `cert_status` `ssl_connection_status` | INTEGER。null許容                                                            |
| `certificate_sha256`       | TEXT（JSON）。null許容。証明書の連鎖の各DERのSHA-256（小文字の16進の配列。葉から順に）    |
| `dns_aliases`              | TEXT（JSON）。null許容。文字列の配列                                                    |
| `streams`                  | TEXT（JSON）。null許容。エントリの4つの流れのうち大きさが1以上のものの配列。各項目は`stream`（blockfileは0〜3、simpleは0〜2。0: 応答の情報、1: 本体、2: 付随データ）・`size`・`file`（流れのあるファイルの、アーティファクトのルートからの相対パス）・`offset`（その中のオフセット。`f_*`では0）・`sha256`（`size`バイトのSHA-256。読めなければnull）。`file`・`offset`は`read_evidence_file`の`path`・`offset`に渡せる |
| `body_size`                | INTEGER。null許容。1番の流れ（本体）の大きさ（`streams`と同じ値。絞り込みのための列）     |
| `body_sha256`              | TEXT。null許容。本体のSHA-256（`streams`と同じ値。ハッシュで照合するための列）              |

- 時刻はパターンBの子とする。値が0の時刻はnullとする（本節「列の変換規則」）
- 流れの中身は格納しない（0番の応答の情報は上の列に解読する）。`f_*`が無いときはその流れの`sha256`をnullとし、`details.missing_files`にファイルの名前を入れる（警告しない。Chromiumは古いエントリのファイルを先に消すことがある）
- 証明書・SCT・プロキシの連鎖は、上の列の他は読み飛ばす

### Chromiumのsimple形式のキャッシュ

`chromium_cache`（simple形式のHTTPのキャッシュと`ScriptCache`）・`chromium_code_cache`・`chromium_cache_storage`が共通に使う読み方である（ADR-0119）。形式の正本はChromiumの`net/disk_cache/simple/simple_entry_format.h`・`simple_backend_version.h`・`simple_synchronous_entry.cc`・`simple_util.cc`・`simple_index.cc`・`simple_index_file.cc`・`simple_version_upgrade.h`（commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`）である。

- **キャッシュのディレクトリ:** `index`（`FakeIndexData`）の先頭8バイトがマジックナンバー`0xfcfb6d1ba7725c30`（リトルエンディアン）であるディレクトリ。`index`が無い、または先頭が違うディレクトリはキャッシュとして読まない（警告しない）
- **エントリ:** ディレクトリ直下の`<16桁の小文字の16進>_0`のファイル1つを1エントリとする。16進は`entry_hash`である。`_1`（2番の流れ）と`_s`（疎なデータ）は同じハッシュの付随ファイルで、`_0`の無い`_1`・`_s`は読まない。索引（`index-dir/the-real-index`）に無いエントリも読む（Chromiumは索引が古ければファイルから作り直すため、索引はエントリの一覧として扱わない）
- **`_0`の形:** 先頭のヘッダ（24バイト。マジックナンバー`0xfcfb6d1ba7725c30`・版（uint32。`5`だけを読む）・キーの長さ・キーのハッシュ（uint32）・詰め物）、キー、1番の流れ、1番の流れのEOF（24バイト。マジックナンバー`0xf4fa6f45970d41d8`・フラグ・CRC32・大きさ・詰め物）、0番の流れ、フラグの2ビット目（`FLAG_HAS_KEY_SHA256`）が立っていればキーのSHA-256（32バイト）、0番の流れのEOFの順である。0番の流れの大きさは末尾のEOFの`stream_size`、1番の流れの大きさはファイルの大きさから残りを引いたものである
- **`_1`の形:** ヘッダ、キー、2番の流れ、EOF。`_1`が無ければ2番の流れは空である
- **`_s`:** 疎なデータ（範囲ごとのヘッダとデータ）。中身は読まず、`streams`に`stream`を`sparse`としてファイル全体の大きさとSHA-256を入れる
- **CRC32とキーのハッシュは確かめない。** 読めない`_0`（マジックナンバー・版の不一致、大きさが合わない、EOFのマジックナンバーの不一致）は、そのエントリを飛ばし`W_BROWSER_CACHE_INVALID`（`reason`にファイルと理由）を記録する
- **索引の時刻:** 索引は`base::Pickle`（4バイトの中身の長さ・4バイトのCRC32の後ろに値の並び）で、マジックナンバー`0x656e74657220796f`・版（uint32。8・9を読む）・エントリの数・キャッシュの大きさ・書いた理由（uint32）、エントリごとにハッシュ（uint64）・時刻か先読みの大きさ（int64）・大きさとメモリの印（uint64）の順である。2つ目の値は、1601-01-01 UTCからのマイクロ秒（`webkit_us`。秒に丸めた値）の最後に使った時刻で、エントリの`last_used`とする。ただし版9の`APP_CACHE`（`Service Worker/ScriptCache`・Cache Storage）の索引は、そこに時刻ではなく先読みの大きさを書くため読まない（`last_used`はnull）。版8はどの型でも時刻を書く（2018年のChromeの標本の`ScriptCache`・Cache Storageの索引は版8で時刻を持つ）。索引が無い・読めない、または索引にエントリが無いときは時刻をnullとし、警告しない

### Chromiumのコードキャッシュ（chromium_code_cache）

V8がスクリプト・WebAssemblyをコンパイルした結果のキャッシュ（`Code Cache/js`・`Code Cache/wasm`・`Code Cache/webui_js`）のエントリを1行とする（ADR-0119）。ローカルのプロファイル（ADR-0146）の`Code Cache`も読む。simple形式である（本節「Chromiumのsimple形式のキャッシュ」）。形式の正本は`content/browser/code_cache/generated_code_cache.cc`と`third_party/blink/public/common/loader/code_cache_util.h`（同じcommit）である。どのページがどのスクリプトを読み込んだかの記録となる。

**キー:**

| `record_kind` | キー                                                                                   |
| ------------- | -------------------------------------------------------------------------------------- |
| `resource`    | `_key` + スクリプトのURL + ` \n` + 文脈のキー。文脈のキーはオリジンのロック（読み込んだサイト）で、分離のキーを使う設定では` \n` + 分離のキーが続く |
| `checksum`    | 64桁の大文字の16進（重複を除いたデータのSHA-256）。`resource`のエントリが`data_kind`=`checksum`で指す |
| `digest`      | `_digest` + スクリプトのハッシュ（バイト列）                                              |
| `other`       | いずれでもないもの（UTF-8として読めないキーを含む）                                    |

**0番の流れ:** 先頭12バイトが、応答の時刻（int64。1601-01-01 UTCからのマイクロ秒）とデータの大きさ（uint32）である。残りは、データの大きさが4096バイト以下ならデータそのもの（`inline`）、64バイトならデータを持つエントリのキー（`checksum`）、0バイトなら1番の流れにデータを持つ（`dedicated`）。`checksum`のエントリの0番の流れは空である。

| カラム名           | 内容                                                                                     |
| ------------------ | ---------------------------------------------------------------------------------------- |
| `cache_type`       | TEXT。`js`・`wasm`・`webui_js`（キャッシュのディレクトリの名前。他の名前はそのまま）      |
| `record_kind`      | TEXT。上表                                                                                |
| `cache_key`        | TEXT。null許容。キー（UTF-8として読めなければnullで`raw_key`に16進）                      |
| `raw_key`          | TEXT（小文字の16進）。null許容。上記と、`digest`のキー全体                                |
| `url`              | TEXT。null許容。`resource`のスクリプトのURL                                               |
| `origin_lock`      | TEXT。null許容。`resource`の文脈のキーの最初の部分                                        |
| `isolation_key`    | TEXT。null許容。`resource`の文脈のキーの2つ目の部分（書かれたまま）                        |
| `entry_hash`       | TEXT。エントリのハッシュ（16桁の小文字の16進）                                            |
| `key_hash`         | INTEGER。ファイルのヘッダのキーのハッシュ                                                 |
| `response_time`    | 時刻（`webkit_us`）。null許容。0番の流れの応答の時刻                                      |
| `last_used`        | 時刻（`webkit_us`）。null許容。索引の最後に使った時刻                                     |
| `data_size`        | INTEGER。null許容。0番の流れのデータの大きさ                                              |
| `data_kind`        | TEXT。null許容。`inline`・`dedicated`・`checksum`                                         |
| `data_checksum`    | TEXT。null許容。`checksum`のときの指す先のキー                                            |
| `streams`          | TEXT（JSON）。null許容。`chromium_cache`の`streams`と同じ形                               |

- 時刻はパターンBの子とする。値が0の時刻はnullとする
- 0番の流れが12バイトに満たない、または残りの長さが上の3つのどれにも合わないときは、`data_size`・`data_kind`・`data_checksum`をnullとし（`response_time`は先頭12バイトがあれば読む。`streams`はsimple形式の流れの位置であり残す）、`details.unparsed_header`に流れの先頭12バイト（12バイトに満たなければ全体）の16進と、`details.stream0_size`に流れの大きさを入れる（警告しない）。12バイトより後ろはバイトコードでありうるため`details`にも入れない
- データ（バイトコード）は格納しない。`streams`の場所と`read_evidence_file`で読む

### ChromiumのCache Storage（chromium_cache_storage）

Cache API（Service Worker・ページが`caches.open()`で明示的に保存した要求と応答）のエントリを1行とする（ADR-0119）。場所は、既定のバケットでは`Service Worker/CacheStorage/<オリジンのSHA-1>/<キャッシュのディレクトリ>/`、それ以外のバケットでは`WebStorage/<バケットの番号>/CacheStorage/<キャッシュのディレクトリ>/`である（`content/browser/cache_storage/cache_storage_manager.cc`の`ConstructBucketPath`）。各キャッシュはsimple形式である（本節「Chromiumのsimple形式のキャッシュ」）。形式の正本は`content/browser/cache_storage/cache_storage.proto`・`cache_storage_cache.cc`・`cache_storage.cc`（同じcommit）である。

- **キャッシュの名前:** キャッシュのディレクトリの親の`index.txt`（protobufの`CacheStorageIndex`）の`cache`（`name`・`cache_dir`・`u16string_name`）から、`cache_dir`がディレクトリの名前と同じものを引く。名前は`u16string_name`（UTF-16LE）があればそれ、無ければ`name`とする。同じ`index.txt`の`storage_key`（無ければ`origin`）・`bucket_id`を行に付ける。`index.txt`が無い・読めない、または当たる`cache`が無ければ、これらをnullとする（警告しない）
- **キー:** 要求のURL
- **0番の流れ:** protobufの`CacheMetadata`（`request`・`response`・`entry_time`）。読めなければ要求・応答の列をnullとし、`details.unparsed_metadata`に流れの16進を入れる（警告しない）
- **1番・2番の流れ:** 応答の本体と付随データ（コードキャッシュ等）。格納しない

| カラム名                   | 内容                                                                                     |
| -------------------------- | ---------------------------------------------------------------------------------------- |
| `storage_key`              | TEXT。null許容。`index.txt`の`storage_key`（古い`index.txt`は`origin`）                   |
| `bucket_id`                | INTEGER。null許容。`index.txt`の`bucket_id`                                              |
| `cache_name`               | TEXT。null許容。キャッシュの名前                                                          |
| `cache_dir`                | TEXT。キャッシュのディレクトリの名前                                                      |
| `url`                      | TEXT。null許容。キー（要求のURL。UTF-8として読めなければnullで`raw_key`に16進）            |
| `raw_key`                  | TEXT（小文字の16進）。null許容                                                            |
| `entry_hash` `key_hash`    | `chromium_code_cache`と同じ                                                               |
| `request_method`           | TEXT。null許容                                                                            |
| `request_headers`          | TEXT（JSON）。null許容。`[名前, 値]`の配列（書かれた順）                                  |
| `response_status_code`     | INTEGER。null許容                                                                         |
| `response_status_text`     | TEXT。null許容                                                                            |
| `response_type`            | INTEGER。null許容。`ResponseType`（数のまま）                                             |
| `response_headers`         | TEXT（JSON）。null許容。`[名前, 値]`の配列                                                |
| `response_url_list`        | TEXT（JSON）。null許容。`url_list`（リダイレクトをたどったURLの並び）                      |
| `mime_type`                | TEXT。null許容                                                                            |
| `response_time`            | 時刻（`webkit_us`）。null許容。応答の時刻                                                 |
| `entry_time`               | 時刻（`webkit_us`）。null許容。エントリを書いた時刻                                       |
| `last_used`                | 時刻（`webkit_us`）。null許容。索引の最後に使った時刻（版9の索引ではnull）                |
| `connection_info`          | INTEGER。null許容                                                                         |
| `alpn_protocol`            | TEXT。null許容                                                                            |
| `padding`                  | INTEGER。null許容。不透明な応答の大きさを隠す詰め物の大きさ                                |
| `streams`                  | TEXT（JSON）。null許容。`chromium_cache`の`streams`と同じ形                               |
| `body_size` `body_sha256`  | `chromium_cache`と同じ（1番の流れ）                                                       |

- 時刻はパターンBの子とする。値が0の時刻はnullとする
- `CacheMetadata`のうち上に無いフィールド（`fragment`・`cors_exposed_header_names`・`side_data_padding`等）は`details`に入れる

### Firefoxのキャッシュ（firefox_cache）

FirefoxのHTTPのキャッシュ（`cache2`）の、エントリのファイル1つを1行とする（ADR-0102）。`cache2`はプロファイルとは別の、ローカルのプロファイル（Windowsは`AppData/Local/Mozilla/Firefox/Profiles/<名前>`、Linuxは`.cache/mozilla/firefox/<名前>`等）にある（本節「プロファイルとブラウザ」）。形式の正本はFirefoxの`netwerk/cache2/CacheFileMetadata.h`・`CacheFileMetadata.cpp`・`CacheFileUtils.cpp`（`KeyParser`）・`CacheFileChunk.h`（mozilla-firefox/firefox commit `89415c1695a2dce8bac4ede24d1e095ec49a725d`）である。

- 読むのは`cache2/entries/`・`cache2/doomed/`（破棄が決まり、まだ消していないエントリ）・`cache2/trash<番号>/`（キャッシュを消すときに移したディレクトリ。その下のファイルも）のファイルである。ファイルの中で使われていない部分や、消されたファイルは探さない。`entries/`と`trash<番号>/`のファイルの名前はキーのSHA-1の大文字の16進だが、`doomed/`のファイルは破棄のときに乱数の10進の名前に変えられる（`CacheFileIOManager.cpp`の`GetDoomedFile`）
- **索引:** `cache2/index`は、エントリごとの最新の統計（最後に取得した時刻・取得の回数・frecency・内容の種類・フラグ）を持つ。現行のFirefoxは、取得したときにエントリのファイルのこれらの値をメモリの上だけで更新し、ファイルには書き戻さない（`CacheFileMetadata::OnFetched`。`CacheFile`は開くときに索引の値で戻す）。そのため、索引を次のとおり読み、`entries/`のファイルの行にだけ`index_*`の列として加える。`doomed/`・`trash<番号>/`のファイルは、同じキーの今のエントリと別の世代なので結び付けない
  - `index`の先頭4バイト（ビッグエンディアン）が版0x0Dのときだけ読む。ヘッダ（版・時刻・汚れの印・書いた量・暗号化の印。各4バイト）の後ろに、45バイトの記録（キーのSHA-1の20バイト・frecency・オリジンの属性のハッシュ（8バイト）・最後に取得した時刻・取得の回数・内容の種類（1バイト）・フラグ）が、末尾のハッシュ（4バイト）の前まで並ぶ。他の版と、ヘッダの暗号化の印が立った索引は読まない
  - `index.log`（索引を書いた後の変更）は、`index`のヘッダの汚れの印が0（きれいに閉じた）のときだけ読む。汚れの印が0でない索引では、Firefoxと同じく`index.log`を使わない（`CacheIndex::ParseRecords`。古い記録が新しい統計を上書きしないように）。読むときは、同じ45バイトの記録を末尾の4バイトの前まで読み、同じハッシュの`index`の記録を置き換える（`CacheIndex::ParseJournal`）。フラグの削除の印（0x20000000）が立った記録は、そのエントリに統計が無いものとする。大きさが4バイト+45バイトの倍数でないか、汚れ（0x10000000）か新しい（0x08000000）の印が立った記録を含む`index.log`は、Firefoxと同じく全体を使わない
  - `index`が無いか、版が0x0Dでない（Firefoxは作り直す）か、暗号化の印が立っていれば、`index_*`をすべてnullとする（警告しない）。`index`の大きさが20バイト+4バイト+45バイトの倍数でないか読めないときは、`index_*`をすべてnullとし、`W_BROWSER_CACHE_INVALID`を記録する。使えない`index.log`は`index`の値だけを使い、`W_BROWSER_CACHE_INVALID`を記録する。いずれもエントリのファイルの行はすべて残す
  - 記録のハッシュ（大文字の16進）がファイルの名前と同じものを結ぶ。ハッシュは確かめない
- **ファイルの形:** 本体（データ）の後ろにメタデータが続き、ファイルの末尾が開始位置を示す。末尾の4バイト（ビッグエンディアン）の直前の4バイトが知っている版（1〜4）なら、末尾の2語がトレーラー（版と、最上位ビットが暗号化の印・残りがデータの大きさ）である。そうでなければ、末尾の4バイトだけがメタデータの開始位置（古い形）である
- **メタデータ:** 先頭からハッシュ（4バイト）、データの256 KiBごとのハッシュ（2バイト×塊の数）、ヘッダ（版・取得の回数・最後に取得した時刻・最後に変えた時刻・frecency・有効期限・キーの長さ・フラグ。各4バイト、ビッグエンディアン。版1はフラグが無い）、キー（キーの長さ+終端の0）、要素（`名前\0値\0`の並び）の順である。ハッシュは確かめない
- 暗号化の印が立ったエントリ（`browser.cache.disk.encryption.enabled`。既定では無効、鍵はプロファイルのキーストアにある）は、メタデータを読まず、`record_kind`を`encrypted`、`data_size`だけを持つ行とする
- トレーラー・ヘッダ・キー・要素が範囲の外にあるか形が合わないファイルは、`record_kind`を`other`とし、`W_BROWSER_CACHE_INVALID`（`reason`にファイルと理由）を記録する

**キー:** 印（1文字）と値と`,`の並びが文字の順に続き、`:`の後ろがURLである（`KeyParser`）。値の中の`,`は`,,`と書く。`a`は匿名（資格情報を送らない）、`p`はプライベートブラウジング、`O`はオリジンの属性の接尾辞（`^partitionKey=…`・`^firstPartyDomain=…`・`^userContextId=…`等）、`~`は区別のための値（POSTの番号、`FETCH`、`predictor-origin`等）、`b`・`i`は古い形の印である。

| カラム名              | 内容                                                                                         |
| --------------------- | -------------------------------------------------------------------------------------------- |
| `record_kind`         | TEXT。`entry`（ふつうのエントリ）/ `encrypted`（暗号化の印が立ったエントリ）/ `other`（形の合わないファイル）                  |
| `location`            | TEXT。`entries` / `doomed` / `trash<番号>`（ファイルのある`cache2`の下のディレクトリの名前）  |
| `entry_hash`          | TEXT。null許容。ファイルの名前が40文字の16進のとき、その名前（キーのSHA-1の大文字の16進）。`doomed/`の10進の名前ではnull（ファイルの名前は`source_file`にある） |
| `cache_key`           | TEXT。null許容。キー（UTF-8として読めなければnullで`raw_key`に16進）                          |
| `raw_key`             | TEXT（小文字の16進）。null許容。上記                                                           |
| `url`                 | TEXT。null許容。キーの`:`の後ろ                                                               |
| `anonymous` `private_browsing` | INTEGER（0/1）。null許容。キーの`a`・`p`の有無                                      |
| `origin_attributes`   | TEXT。null許容。キーの`O`の値（書かれたまま）                                                 |
| `id_enhance`          | TEXT。null許容。キーの`~`の値                                                                 |
| `cache_version`       | INTEGER。null許容。ヘッダの版                                                                 |
| `fetch_count` `frecency` `entry_flags` | INTEGER。null許容。ヘッダの値（数のまま）。`fetch_count`はファイルに最後に書いた値で、現行のFirefoxでは古いことがある（上記「索引」） |
| `last_fetched`        | 時刻（`unix_s`）。null許容。ヘッダ。ファイルに最後に書いた値で、その後の取得を含まないことがある（同） |
| `last_modified`       | 時刻（`unix_s`）。null許容。ヘッダ                                                            |
| `expiration_time`     | 時刻（`unix_s`）。null許容。ヘッダ。0xFFFFFFFF（期限なし）はnull                               |
| `request_method`      | TEXT。null許容。要素`request-method`                                                          |
| `http_status_code`    | INTEGER。null許容。要素`response-head`の最初の行の2つ目の語                                    |
| `response_head`       | TEXT。null許容。要素`response-head`（書かれたまま。行の区切りは`\r\n`）                        |
| `content_type` `content_encoding` `content_length` | TEXT。null許容。`response-head`の同じ名前（大文字小文字を区別しない）の最初の値 |
| `elements`            | TEXT（JSON）。null許容。全要素の名前→値のオブジェクト（書かれた順。値はUTF-8として読めなければ小文字の16進） |
| `data_size`           | INTEGER。null許容。データ（本体と、あれば別の形のデータ）の大きさ                              |
| `data_sha256`         | TEXT。null許容。データ（`data_size`バイト）のSHA-256。暗号化したエントリではnull                |
| `index_last_fetched`  | 時刻（`unix_s`）。null許容。索引の最後に取得した時刻（`entries/`のファイルだけ。上記「索引」） |
| `index_fetch_count` `index_frecency` `index_content_type` `index_flags` | INTEGER。null許容。索引の同じ値（数のまま。`index_flags`の下位23ビット（`kFileSizeMask`、0x007FFFFF）はファイルの大きさのKiB） |

- データは格納しない。ファイルの先頭から`data_size`バイトであり、`read_evidence_file`の`path`に`source_file`、`offset`に0を渡して読める。別の形のデータ（`alt-data`の要素。JavaScriptのバイトコード等）は、その要素の値が示す位置から後ろである
- 時刻はパターンBの子とする。0の時刻はnullとする（本節「列の変換規則」）
- `elements`の`net-response-time-onstart`・`net-response-time-onstop`（要求からのミリ秒）等は時刻に直さない

### FirefoxのIndexedDB（firefox_indexeddb）

FirefoxのIndexedDBの、データベースごとのSQLiteのファイル（`storage/<default・permanent・temporary>/<オリジンのディレクトリ>/idb/<ハッシュと名前>.sqlite`）の、表の行を1行とする（ADR-0103）。形式の正本はFirefoxの`dom/indexedDB/`（`ActorsParent.cpp`・`ActorsParentCommon.cpp`・`Key.cpp`・`DBSchema.cpp`）と`js/src/vm/StructuredClone.cpp`・`dom/base/StructuredCloneTags.h`・`dom/base/StructuredCloneHolder.cpp`（mozilla-firefox/firefox commit `89415c1695a2dce8bac4ede24d1e095ec49a725d`）である。

- SQLiteのファイルは、他のFirefoxのファイルと同じく作業用のコピーで読む（本節「SQLiteのファイルの読み方」）。残っている行だけを読み、消された行を探さない。表は`WITHOUT ROWID`でrowidを持たないため、`row_id`はファイルの中の行の0始まりの通し番号（下表の表の順、表の中は主キーの順）とする
- 大きな値とBlob・Fileは、同じディレクトリの`<同じ名前>.files/<番号>`のファイルにある

| `record_kind`  | 表                    | 1行                                                    |
| -------------- | --------------------- | ------------------------------------------------------ |
| `database`     | `database`            | データベース（名前・オリジン・版・バキュームの時刻と大きさ） |
| `object_store` | `object_store`        | オブジェクトストア（番号・名前・キーのパス・自動採番）   |
| `index_meta`   | `object_store_index`  | 索引（番号・ストアの番号・名前・キーのパス・一意・複数項目・ロケール） |
| `data`         | `object_data`         | データ（ストアの番号・主キー・値・`file_ids`）          |
| `index`        | `index_data`・`unique_index_data` | 索引の項目（索引の番号・索引のキー・主キー。`unique_index_data`の行は`unique_index`が1） |

**キー:** `object_data.key`・`index_data.value`等はFirefoxのキーの符号化（`Key.cpp`の冒頭の記述と`DecodeJSValInternal`）である。先頭の型の1バイトが、0x10: 数・0x20: 日付（いずれも8バイトのビッグエンディアンの符号なし整数。省かれた末尾の0を8バイトまで補う。最上位ビットが立っていればそれを除いた値、立っていなければ2^64を法として符号を反転した値（`0 - n`）が、倍精度のビットである。`Key::DecodeNumber`）、0x30: 文字列・0x40: バイナリ（可変長の符号。0x00で終わる）、0x50: 配列（最初の要素の型の1バイトに0x50を3回まで足す。0x00で終わる）である。JSONの形は`chromium_indexeddb`のIDBKeyと同じとする（数・文字列・配列はそのまま、日付は`{"$type":"date","value":…}`、バイナリは`{"$type":"binary","base64":…}`）。読めないキーはnullとし、`details.unparsed_key`に16進を入れる（警告しない）。

**値（`data`）:** `object_data.data`がBLOBなら、SnappyのRawな圧縮（枠なし）を展開した構造化複製（structured clone）である。INTEGERなら、値は外部のファイルにあり、その下位32ビットが`file_ids`の並びの中の位置で、その項目（`.`で始まるもの）のファイルが、Snappyの枠付きの形（`SnappyCompressOutputStream`）で圧縮した構造化複製である（`GetStructuredCloneReadInfoFromExternalBlob`）。

- `file_ids`は空白で区切った項目の並びで、項目の先頭の文字が種類を表す。無し: Blob・File、`-`: 古いMutableFile、`.`: 外部に置いた値、`/`: WebAssemblyのバイトコード、`\`: コンパイルしたWebAssembly。続く10進が`.files`の下のファイルの番号である
- 外部のファイルが無ければ`value`をnullとし、`details.blob_absent`をtrueとする（警告しない）。ファイルシステムが失敗したら読めない値とする。プライベートブラウジングの暗号化したファイル（`DecryptingInputStream`）は読めない値とする
- 構造化複製は、8バイト（リトルエンディアン）の組（上位32ビットがタグ、下位32ビットがデータ）の並びである。先頭の`SCTAG_HEADER`（0xFFF10000）の組は読み飛ばす。タグが0xFFF00000以下の組はその8バイトが倍精度の数である。文字列はデータの最上位ビットがLatin-1の印、下位30ビットが文字の数で、文字（Latin-1は1バイト、それ以外はUTF-16LEの2バイト）が8バイトに揃えて続く。オブジェクト・配列・Map・Setは、中身（オブジェクトと配列はキーと値の組、Mapはキーと値、Setは値）が`SCTAG_END_OF_KEYS`まで続く。日付・数の包みは次の組が倍精度、RegExpはデータがフラグで次に文字列、BigIntはデータが長さと符号で64ビットの桁が続く。ArrayBufferは大きさと8バイトに揃えたバイト列、型付き配列は要素の数・ArrayBuffer（または参照）・オフセット、DataViewは同様である。`SCTAG_BACK_REFERENCE_OBJECT`のデータは、前に現れたオブジェクトの番号である
- 0xFFFF8000以上のタグはDOMの物（`StructuredCloneTags.h`）である。Blob・File・FileList（`file_ids`の並びの中の位置）・ImageData・DOMPoint・DOMRect・DOMQuad・DOMMatrix・DOMException・CryptoKey・URLSearchParamsを`StructuredCloneHolder.cpp`等の読み方で読む
- JSONの形は`chromium_indexeddb`の「JSONの形」と同じとする（`$type`の名前も同じ）。RegExpの`flags`は、SpiderMonkeyのフラグ（`js/public/RegExpFlags.h`。i=0x01・g=0x02・m=0x04・y=0x08・u=0x10・s=0x20・d=0x40・v=0x80）を、フラグの文字ごとにV8のビット（g=0x01・i=0x02・m=0x04・y=0x08・u=0x10・s=0x20・d=0x80・v=0x100）に置き換えた数とする（両方のCapabilityで同じ意味にするため）。`{"$ref":n}`のnは、SpiderMonkeyが読んだオブジェクトを`allObjs`に加えた順の0始まりの番号である（型付き配列とDOMの物は、中身より先に番号を取る）。Blob・File・FileListの`index`は`file_ids`の並びの中の位置である
- 外部のファイルの枠付きのSnappyは、Firefoxの`xpcom/io/SnappyFrameUtils.cpp`のとおり、先頭がストリームの印のチャンク（0xFF）で、データのチャンクは圧縮したもの（種類0x00）だけを受け付ける。ストリームの印のチャンクは途中にあってもよい（つないだストリーム）。0x01（圧縮しないもの）・埋め草・予約の種類は読めない値とし、1つのチャンクの展開後は64 KiB以内である。チャンクのCRCは、初期値0xFFFFFFFFで最後に反転しないCRC-32Cをマスクしたもので、確かめる
- `file_ids`に、Firefoxが読めない項目（種類の文字の後ろが10進でない等）があれば、その行の値を読めない値とする（Firefoxはその行の読み取りを失敗させる）。INTEGERの値の位置が`file_ids`の項目の数を超えるか、`.`以外の項目を指すときも同じ
- 配列は、添字のキー（文字列の`"1"`も含む）を要素、それ以外をプロパティとする。長さは、書かれた長さと最大の添字+1の大きいほうである。長さが構造化複製の組の数より大きい配列は`{"$type":"sparse_array","length":…,"properties":{…}}`（すべてのキー）とする。キーがnullの組は古い形の終わりの印として扱う
- Errorは、SpiderMonkeyの構造化複製が受け付ける種類（`StructuredClone.cpp`の`readErrorHeader`。`JSExnType`の`Error`・`AggregateError`・`EvalError`・`RangeError`・`ReferenceError`・`SyntaxError`・`TypeError`・`URIError`）だけを読み、`prototype`を`chromium_indexeddb`と同じ名前（`AggregateError`はその名前）とする。他の種類（`InternalError`・`SuppressedError`等）は読めない値とする。Errorは`message`・`file_name`・`line_number`・`column_number`・`cause`・`errors`（AggregateError）・`stack`を持つ。`stack`は`{"$type":"SavedFrame","frames":[…]}`（親の連鎖を平らにした配列。最後が`{"$ref":n}`のことがある）とする
- DOMの物の項目の名前はFirefoxのソースの読み方による。DOMExceptionは`name`・`message`・`code`・`result`、QuotaExceededErrorは`message`・`result`・`quota`・`requested`、ImageDataは`width`・`height`・`color_space`・`data`（Uint8ClampedArray）、DOMMatrixは`values`、Blob・Fileは`index`・`size`・`type`・`name`・`last_modified_ms`、WebAssemblyのモジュールは`bytecode_index`・`compiled_index`、URLSearchParamsは`params`、RTCCertificateは`auth_type`・`expires`・`private_key`・`certificate`、CryptoKeyは`attributes`・`symmetric_key`・`private_key`・`public_key`・`algorithm`、FileSystemのハンドルは`entry_id`・`name`・`storage_key`である。RTCCertificateは期限切れでも読む（Firefoxは拒否するが、証拠として残す）。鍵のバイト列（CryptoKeyの鍵、RTCCertificateの証明書のDER）は伏せずにbase64で格納する。RTCCertificateの`private_key`は、Firefoxが書いたJWKの文字列のまま格納する
- 型付き配列・DataView・DOMの物は、中身より先に番号を取り、読み終えるまでその番号への参照は読めない値とする。Errorの`stack`・`errors`、SavedFrameの親への参照は、参照先の種類（SavedFrame・配列）を確かめる
- 読めない値（知らないタグ、途中で終わる、展開できない、数が合わない、RegExpのフラグに文字の無いビットがある等）は、`value`をnullとし、`W_BROWSER_INDEXEDDB_VALUE_UNPARSED`（`reason`にファイルと`row_id`と理由）を記録する。`details.unparsed_value`には、値がBLOBならそのバイト列（圧縮したまま）の小文字の16進を、外部のファイルなら`details.unparsed_file`にそのファイルの、アーティファクトのルートからの相対パスを入れる

| カラム名            | 内容                                                                                  |
| ------------------- | ------------------------------------------------------------------------------------- |
| `storage`           | TEXT。`default` / `permanent` / `temporary`（`storage`の下のディレクトリ）              |
| `origin`            | TEXT。null許容。`database`の表の`origin`（すべての行に、同じファイルの値を入れる）       |
| `database_name`     | TEXT。null許容。`database`の表の`name`（同）                                           |
| `object_store_id` `object_store_name` | INTEGER・TEXT。null許容。行のストアの番号と、`object_store`の表から引いた名前 |
| `index_id` `index_name` | INTEGER・TEXT。null許容。`index_meta`・`index`の索引の番号と名前                    |
| `primary_key`       | TEXT（JSONの文字列）。null許容。`data`・`index`の主キー                                  |
| `index_key`         | TEXT（JSONの文字列）。null許容。`index`の索引のキー                                      |
| `value`             | TEXT（JSONの文字列）。null許容。`data`の値                                               |
| `key_path`          | TEXT。null許容。`object_store`・`index_meta`のキーのパス（書かれたまま）                 |
| `auto_increment` `unique_index` `multi_entry` | INTEGER。null許容。各表の値                                     |
| `locale`            | TEXT。null許容。`index_meta`のロケール                                                  |
| `database_version`  | INTEGER。null許容。`database`の版                                                       |
| `last_vacuum_time` `last_analyze_time` | 時刻（`unix_us`）。null許容。`database`の値                                  |
| `last_vacuum_size`  | INTEGER。null許容                                                                       |
| `file_ids`          | TEXT。null許容。`data`の`file_ids`（書かれたまま）                                       |
| `value_storage`     | TEXT。null許容。`data`の値の置き場所。`inline`（BLOB）/ `file`（外部のファイル）          |
| `files`             | TEXT（JSON）。null許容。`file_ids`の各項目の`{"kind":"blob" 等,"id":…,"path":<アーティファクトのルートからの相対パス>,"exists":…}`の配列 |

- `primary_key`・`index_key`・`value`は`chromium_indexeddb`と同じく、カタログの`json`を付けないTEXTとする
- 時刻はパターンBの子とする（`database`の行だけが持つ）

### Internet ExplorerのWebCacheとindex.dat（ie_webcache_entries・ie_webcache_cookies・ie_webcache_hsts・ie_index_dat）

Internet Explorer 4〜9は、履歴・キャッシュ・Cookieの索引を`index.dat`（MSIE Cache File、MSIECF）に記録する。IE 10・11は`WebCacheV01.dat`（ESEのデータベース。plasoは`WebCacheV24.dat`の名前も挙げる）に記録する。`WebCacheV01.dat`はIEだけのものではなく、旧Edge（EdgeHTML）とWinINetを使うWindowsのアプリも同じデータベースに書く。どれの行かは、コンテナのディレクトリ（`container_directory`。`…\Packages\Microsoft.MicrosoftEdge_8wekyb3d8bbwe\AC\…`等）とパーティション（`partition_id`。アプリのコンテナはそのSID）で分かる。外部ツールは使わない（ADR-0160）。

IEには、Chromium・Firefoxの意味のプロファイルが無い。エンジン`ie`のCapabilityは、`browser_dir`のユーザーのディレクトリ（最初の階層、`<username>/`）ごとに、カタログの`files`（ユーザーのディレクトリからの相対パスのglob）に合うファイルを読む。`profile`はnullとする。`browser`は、`index.dat`の行では`internet_explorer`、`WebCacheV*.dat`の行では、IE・旧Edge・アプリの区別をファイルの場所で決められないためnullとする。

#### WebCacheの読み方

- `files`は`AppData/Local/Microsoft/Windows/WebCache/WebCacheV*.dat`である
- dirtyなデータベース（ヘッダの状態がclean shutdown以外）は、SRUM・UALと同じく、同じディレクトリのトランザクションログ（`V01*.log`）を自前で適用したコピーを読む（8章「ESEのトランザクションログの適用（SRUM・UAL・IEのWebCache）」、ADR-0074）。適用はデータベースごとに1回とし、`ie_webcache_entries`・`ie_webcache_cookies`・`ie_webcache_hsts`の間と実行の間で、アーティファクトの`_ese/`（9章）を共有する（ADR-0080）。適用できなければ、そのまま読み`W_ESE_DATABASE_DIRTY`を記録する
- 読めないデータベースは`W_BROWSER_DATABASE_UNREADABLE`とする。表の途中で読めなくなれば、それまでの行を残して同じ警告を記録する。ページの木が環になっている表（子のページが祖先を指す、2つの親が同じページを指す）も、読めなくなった表として同じに扱い、他の表と他のファイルは読む。ページの走査は通ったページを覚え、もう1度着いたページで止めるため、環の前に読めた葉の行は1度ずつ残り、繰り返されない（SRUM・UALの表の途中の失敗も同じ規則である）
- 行は表の1レコードとし、`source_table`に表の名前（`Container_3`等）、`row_id`に表の中で読んだ順の0始まりの番号を持つ（ESEの表には`rowid`が無い）。一意性は`(source_file, source_table, row_id)`である。`db_version`はnullとする
- ESEの値は次の規則で変える。`Text`・`LongText`はTEXT、`Binary`・`LongBinary`はBLOB（小文字の16進）、整数の型はINTEGERとする。宣言の時刻の形式は`filetime`（1601-01-01 UTCからの100ナノ秒）である。0・負の値・表せない値の扱いは本節「列の変換規則」に従う。宣言の列が表に無ければnull、宣言に無い列は`details.undeclared_columns`と`W_BROWSER_UNDECLARED_COLUMN`とする（本節「カタログと実際のファイルの違い」）
- 次の表は読まない（12章）: `AppCacheEntry*`・`AppCache*`、`DependencyEntry*`、`BlobEntry*`、`LeakFiles`、`Partitions`・`PartitionsEx`

#### WebCacheのエントリ（ie_webcache_entries）

`Containers`の行（コンテナ）ごとに、その`ContainerId`の`Container_<ContainerId>`の表の1レコードを1行とする。コンテナは用途ごとにあり、名前（`container_name`）で分かる: `History`（履歴）、`MSHist01<開始日><終了日>`（日・週ごとの履歴）、`Content`（キャッシュ）、`Cookies`、`iedownload`（ダウンロード）、`DOMStore`（DOMストレージの索引）、`iecompat`・`iecompatua`・`feedplat`・`BackgroundTransferApi`、旧Edgeの`MicrosoftEdge_*`等。名前で行を選り分けず、すべてのコンテナの行を格納する。`Containers`にあっても表の無いコンテナは行を作らず、警告しない（実物では、旧Edgeの`MicrosoftEdge_DNTException`・`MicrosoftEdge_Emie*`と、新しいCookieの表へ移った後の`Cookies`に見られる）。`Containers`の表が無ければ、このファイルから0件で`W_BROWSER_TABLE_ABSENT`とする。

| カラム名                | 元                                   | 内容                                                         |
| ----------------------- | ------------------------------------ | ------------------------------------------------------------ |
| `container_id`          | `Containers.ContainerId`             | INTEGER                                                      |
| `container_name`        | `Containers.Name`                    | TEXT                                                         |
| `container_directory`   | `Containers.Directory`               | TEXT。キャッシュのファイル等を置くディレクトリ（Windowsのパスのまま） |
| `partition_id`          | `Containers.PartitionId`             | TEXT                                                         |
| `entry_id`・`cache_id`・`url_hash`・`secure_directory`・`file_size`・`type`・`flags`・`access_count`・`sync_count`・`exemption_delta` | `EntryId`・`CacheId`・`UrlHash`・`SecureDirectory`・`FileSize`・`Type`・`Flags`・`AccessCount`・`SyncCount`・`ExemptionDelta` | INTEGER（数値のまま） |
| `url`・`filename`・`file_extension`・`redirect_url` | `Url`・`Filename`・`FileExtension`・`RedirectUrl` | TEXT。`url`は書かれたまま（下記） |
| `request_headers`・`response_headers`・`group`・`extra_data` | `RequestHeaders`・`ResponseHeaders`・`Group`・`ExtraData` | BLOB（16進） |
| `download_referrer`・`download_mime_type`・`download_publisher`・`download_temp_path`・`download_url`・`download_target_path` | `ResponseHeaders`（`iedownload`のコンテナだけ。下記） | TEXT。null許容 |
| `sync_time`・`creation_time`・`expiry_time`・`modified_time`・`accessed_time`・`post_check_time` | `SyncTime`・`CreationTime`・`ExpiryTime`・`ModifiedTime`・`AccessedTime`・`PostCheckTime` | 時刻（`filetime`） |
| `local_modified_time`   | `ModifiedTime`（`MSHist01`で始まるコンテナだけ） | TEXT。null許容。下記 |

- `url`はコンテナで形が違い、分解しない。`History`は`Visited: <ユーザー名>@<URL>`、`MSHist01…`は`:<開始日><終了日>: <ユーザー名>@<URL>`、`iedownload`は`iedownload:{<GUID>}`、`Content`はURLそのものである
- **`MSHist01`で始まるコンテナの`ModifiedTime`は現地時刻である。** 実物（Windows 10、`Lenovo ThinkPad.E01`）では、同じ行の`AccessedTime`・`SyncTime`（UTC）と、その時点のホストの時差だけずれていた（取得時点のタイムゾーンは`Central Standard Time`。`System.evtx`のKernel-GeneralのID 22が記録する2024-08-10の東部から中部への変更の前の行は4時間、後の行は5時間。12章「ホスト共通の値としてのタイムゾーンと、現地時刻の値のUTCへの変換」）。`index.dat`の日・週の履歴の副の時刻（レコードの+8）と同じ性質である（下記「index.datのエントリ」）。この値はUTCの時刻にせず、時刻の子の行も作らない。`local_modified_time`に、FILETIMEをそのまま暦の日時にした文字列（`2024-08-10T18:19:15.348000`。時差を付けない）を格納する。他のコンテナの`ModifiedTime`は`modified_time`である
- 時刻はパターンBとする。`History`・`MSHist01…`の`AccessedTime`は最後に訪れた時刻、`Content`の`CreationTime`・`AccessedTime`はキャッシュに書いた時刻と最後に使った時刻、`ExpiryTime`は期限であり行為の時刻ではない
- **`iedownload`のダウンロード。** `ResponseHeaders`は、固定長の頭の後にNULで終わるUTF-16LEの文字列が並ぶ値である。公開された形式の資料は無い。値の先頭からUTF-16LEとして読み（奇数の長さなら最後の1バイトを除く）、NULで区切った並びの末尾の空の要素を除き、後ろから5つを使う。後ろの3つは`download_target_path`（保存先）・`download_url`（取得元）・`download_temp_path`（作業中のファイル）で、IEと旧Edgeで同じである。手前の2つ（後ろから4つ目と5つ目）は、ブラウザと版で並びが違う。IE 11と旧Edgeの一部の版（標本ではWindows 10 19041、2020年）は4つ目がMIMEの型、5つ目が参照元である。旧Edgeの別の版（plasoの標本）は4つ目が参照元、5つ目がファイルの発行元（空のことがある）である。版を示す値は見つかっていないので、コンテナの場所ではなく、4つ目の値の形で決める（ADR-0179）。

  - 4つ目がMIMEの型の形（`<type>/<subtype>`。どちらも英数字で始まり、英数字と`!#$&^_.+-`だけから成る。後ろに`;`で始まる引数が続いてもよい）なら、4つ目を`download_mime_type`、5つ目を`download_referrer`とし、`download_publisher`はnull
  - 4つ目がURLの形（`<scheme>://`で始まる。`scheme`は英字で始まり、英数字と`+.-`だけから成る）なら、4つ目を`download_referrer`、5つ目を`download_publisher`とし、`download_mime_type`はnull
  - 4つ目が空の文字列で、5つ目がURLの形なら、5つ目を`download_referrer`とし、`download_mime_type`・`download_publisher`はnull（MIMEの型が空のIEの並び）
  - それ以外は、この3つの列をnullとする（`response_headers`から読み直せる）

  比べるのは形だけで、値を変えない（空の文字列は空のまま入れる）。要素が5つより少なければ6つの列はすべてnullとする。どの場合も`response_headers`に元の値を残す。`iedownload`以外のコンテナでは6つの列はnullである

#### WebCacheのCookie（ie_webcache_cookies）

新しい版のWebCache（標本ではWindows 10のIE 11・旧Edgeのもの）は、Cookieを`CookieEntryEx_<番号>`の表に書く。その表すべての1レコードを1行とする（`source_table`で表を区別する）。それより古い版では、Cookieの本体がテキストのファイル（`INetCookies`・`Cookies`の`*.txt`）で、`Cookies`のコンテナがその索引である（テキストのファイルは12章）。

| カラム名                   | 元                        | 内容                                                         |
| -------------------------- | ------------------------- | ------------------------------------------------------------ |
| `entry_id`・`flags`        | `EntryId`・`Flags`        | INTEGER                                                      |
| `rdomain`・`path`          | `RDomain`・`Path`         | TEXT。`rdomain`はドメインを逆順にした形のまま（`com.bing.www`） |
| `name`・`value`            | `Name`・`Value`           | TEXT。元はNULで終わるバイト列で、最後のNUL 1つを除いてUTF-8として読む。読めなければnullとし、`details.undecodable_columns`に元の16進を入れる |
| `cookie_hash`・`reserved`  | `CookieHash`・`Reserved`  | BLOB（16進）・INTEGER                                        |
| `minimized_rdomain_hash`・`minimized_rdomain_length` | `MinimizedRDomainHash`・`MinimizedRDomainLength` | INTEGER |
| `expires`・`last_modified` | `Expires`・`LastModified` | 時刻（`filetime`）。パターンB                                |

#### WebCacheのHSTS（ie_webcache_hsts）

`HstsEntryEx_<番号>`の表すべての1レコードを1行とする（`source_table`で表を区別する）。列は`entry_id`・`rdomain`（逆順のドメイン）・`include_subdomains`・`minimized_rdomain_hash`・`minimized_rdomain_length`と、時刻の`expires`・`last_time_used`（`filetime`、パターンB）である。どの表も先頭に`rdomain`が`:version`の行を持ち、その時刻は表せる値の最大（`0x7fffffffffffffff`）である。この行も格納し、時刻は本節「列の変換規則」によりnullとして`details.unconvertible_times`に残す。

#### index.datの読み方

- `files`は`**/index.dat`（ユーザーのディレクトリの下のすべての`index.dat`）である。`History/History.IE5`・`History/History.IE5/MSHist01…`・`Temporary Internet Files/Content.IE5`・`Cookies`・`UserData`・`DOMStore`・`IECompatCache`・`PrivacIE`・`IETldCache`、XPの`Local Settings`の下の同じ名前の場所、それぞれの`Low`（保護モード）の下に置かれる。先頭が`Client UrlCache MMF Ver `でないファイルは、IEの索引ではないとして読まず、警告しない
- 形式は先頭の版の文字列で決まり、`db_version`にその文字列を入れる。`4.7`と`5.2`だけを、それぞれの配置で読む。他の版の文字列（壊れたものを含む）のファイルは0件とし、`W_BROWSER_INDEX_DAT_INVALID`（`reason`にファイルと版の文字列）を記録する
- **ハッシュの表からたどれるレコードだけを読む。** ヘッダ（オフセット32）が指すハッシュの表から、次の表への参照を順にたどる。各項目のうち、レコードを指すもの（オフセットが128の倍数で0x4000以上、ファイルの中にあり、項目のハッシュの値がオフセットと等しくない）について、そのオフセットのレコードを読む。署名が`URL `・`REDR`・`LEAK`のものを1行とし、他は飛ばす。同じレコードを2度以上指す項目は1行とし、そのレコードの項目は、指す項目のどれかが使用中なら使用中とする（下記「割当の状態」）。ハッシュの表の署名（`HASH`）が合わない、表の参照が範囲の外を指す、表（4096バイト）の全体がファイルの中に無い、表が環になる場合は、そこでたどるのをやめてそれまでの行を残し、`W_BROWSER_INDEX_DAT_INVALID`（`reason`にファイルと理由）を記録する。レコードが宣言したブロック数（レコードの+4。0を含む）の範囲がファイルに収まらない、または固定の項目を持つのに足りないときは、そのレコードだけを行にせず、同じ警告を記録して次の項目へ進む。ハッシュの表から外れたレコード（削除されて未使用のブロックに残るもの）は読まない（12章）
- `row_id`は、たどった順の0始まりの番号である
- 文字列（場所・ファイル名）はNULで終わるバイト列で、UTF-8として読む。読めなければnullとし、`details.undecodable_columns`に16進で残す。場所の文字列のURLエンコードは解かない
- **文字列の位置と終端を確かめる。** 文字列の位置は、レコードの固定の項目の後ろ（可変領域。`URL `と`LEAK`は+104（両方の版）、`REDR`は+16）から、レコードの宣言した範囲の終わりの手前までになければならず、その範囲の中にNULの終端がなければならない。位置が0なら文字列は無い（null、診断なし）。位置が可変領域の外（固定の項目の中、範囲の終わり以降）のもの、範囲の終わりまでNULが無いものは、そのレコードの持つ文字列ではないとして、その列をnullにし、`details.invalid_columns`（列名→`{offset, reason}`。終端が無いものは`raw`にレコードの終わりまでのバイトを16進で加える）に残し、`W_BROWSER_INDEX_DAT_INVALID`（`reason`にファイル、レコードの位置、列、理由）を記録する。そのレコードの他の列と他のレコードの行は変わらず格納する

#### index.datのエントリ（ie_index_dat）

| カラム名            | 元（`5.2`の配置。`4.7`は形式の資料のとおり）       | 内容                                                         |
| ------------------- | -------------------------------------------------- | ------------------------------------------------------------ |
| `record_type`       | 署名                                               | TEXT（`URL`・`REDR`・`LEAK`）                                |
| `allocation_state`  | ヘッダの割当ビットマップとハッシュの項目のフラグ   | TEXT。下記「割当の状態」。ビットマップが届かないレコードはnull |
| `location`          | 場所の文字列（`URL `・`REDR`）                     | TEXT。履歴は`Visited: <ユーザー名>@<URL>`等、`index.dat`の種類で形が違う（分解しない） |
| `filename`          | ファイル名の文字列（`URL `・`LEAK`）               | TEXT。キャッシュのディレクトリの中のファイルの名前           |
| `cache_directory`   | キャッシュのディレクトリの番号をヘッダの表で引いた名前 | TEXT（8文字の名前）。番号が表の外ならnullとし、番号を`details.cache_directory_index`に残す |
| `cached_file_size`  | キャッシュしたファイルの大きさ                     | INTEGER。`5.2`の低位・高位の32 bitは符号なしの数に結合する。2^63以上はINTEGERに入らないためnullとし、下記のとおり残す |
| `hit_count`・`cache_entry_flags` | 同名                                  | INTEGER（`URL `だけ）                                        |
| `data`              | データの領域（オフセットと大きさ）                 | BLOB（16進）。履歴ではページの題名（UTF-16LE）等を含む。領域がレコードの宣言した範囲を超えるときはnull |
| `primary_time`・`secondary_time` | レコードの+16・+8のFILETIME（主・副の時刻。どちらの版も同じ位置） | 時刻（`filetime`）。パターンB。下記         |
| `expiration_time`   | 期限（`4.7`はFILETIME）                            | 時刻（`filetime`）。`5.2`ではnull                            |
| `local_secondary_time` | +8のFILETIME（副の時刻。日・週の履歴だけ）      | TEXT。null許容。下記                                         |
| `expiration_time_fat`・`last_checked_time_fat`・`last_sync_time_fat` | 期限（`5.2`）・最後に確かめた時刻・最後に同期した時刻（FATの日時） | TEXT（`YYYY-MM-DDTHH:MM:SS`、時差を付けない）。null許容。下記 |

- **割当の状態（`allocation_state`）。** ヘッダのオフセット592から0x4000までの割当ビットマップは、0x4000から128バイトごとのブロックに1ビットずつ（最下位ビットが先）対応する。レコードの宣言したブロックのすべてが割当済みのときだけ、ビットマップは割り当てている（一部だけなら割り当てていない）。ハッシュの項目は、ハッシュの値の最下位ビット（フラグ「未使用」）が0なら使用中、1なら未使用とする（値`0x00000001`は未使用で、レコードの位置が残り得る）。2つを次の4つの値にする。`allocated`（ビットマップが割り当て、項目は使用中）・`deallocated`（割り当てず、項目は未使用。削除されたレコード）・`allocated_entry_unused`（割り当てているが、項目は未使用）・`deallocated_entry_in_use`（割り当てていないが、項目は使用中）。ビットマップが最後のブロックまで届かないとき（ファイルがビットマップの終わりより短い、または126,336ブロックの外）はnullとする。**割当済みでなくても、ハッシュの表からたどれるレコードはすべて格納する**（削除されたレコードも証拠である）。ビットマップと項目が食い違う2つの値は警告にしない（実ファイルにも残るため。13件の標本では割当済みで項目が未使用のレコードが3件あった）。値そのものが診断である。読み方の理由はADR-0184
- **INTEGERに入らない大きさ。** `5.2`のファイルの大きさは低位・高位を結合した符号なしの数で、2^63以上になり得る。`cached_file_size`はnullとし、元の数を`details.mismatched_columns.cached_file_size`に残し、`W_BROWSER_VALUE_TYPE_MISMATCH`（`reason`に`column=cached_file_size`）を記録する（本節「カタログと実際のファイルの違い」の格納クラスの違いと同じ扱い）。そのレコードの他のカラムと、他のレコードの行は変わらず格納する。2^63-1以下はそのまま格納する
- **主・副の時刻の意味は`index.dat`の種類で違う**（形式の資料。libmsiecfの`MSIE Cache File (index.dat) format`）。主の時刻（`primary_time`）はレコードの+16、副の時刻（`secondary_time`）は+8にあり、ファイルの中の順と名前の順は逆である。キャッシュ（`Content.IE5`）は主が最後に使った時刻、副がサーバーでの更新時刻、履歴（`History.IE5`の直下）はどちらも最後に訪れた時刻、日ごとの履歴は主が最後に訪れた時刻、週ごとの履歴は主が`index.dat`を作った時刻、Cookieは主が最後に使った時刻、副が更新時刻である。どれもUTCとする
- **日・週の履歴（親のディレクトリの名前が`MSHist01`で始まる`index.dat`。大文字小文字は区別しない）の副の時刻（+8）は現地時刻である。** UTCの時刻にせず、時刻の子の行も作らない。`local_secondary_time`に、そのFILETIMEをそのまま暦の日時にした文字列（時差を付けない）を格納し、`secondary_time`はnullとする
- **FATの日時は時差の分からない日時である。** 現地時刻かUTCかを資料もソースも示さないため、時刻軸にせず、暦の日時の文字列だけを格納する。0（未設定）と、日付として正しくない値はnullとする
- `REDR`の行は`location`だけを持ち、他の列はnullである。`LEAK`の行は`filename`・`cache_directory`・`cached_file_size`・`last_sync_time_fat`を持つ

### 既定射影

| Capability              | `default_fields`（共通カラム`browser`・`profile`と、持つCapabilityでは`source_table`に加える） |
| ----------------------- | --------------------------------------------------------------------------------------------- |
| `chromium_visits`       | `visit_time` `url` `title` `transition` `from_visit` `visit_duration`                        |
| `chromium_urls`         | `last_visit_time` `url` `title` `visit_count` `typed_count`                                  |
| `chromium_downloads`    | `timestamp` `time_kind` `target_path` `tab_url` `total_bytes` `state` `danger_type` |
| `chromium_search_terms` | `term` `url`                                                                                  |
| `chromium_url_search_terms` | `visit_time` `engine` `search_term` `url`                                                 |
| `firefox_url_search_terms` | `visit_date` `engine` `search_term` `url`                                                  |
| `chromium_cookies`      | `timestamp` `time_kind` `host_key` `name` `path`                                              |
| `chromium_logins`       | `timestamp` `time_kind` `origin_url` `username_value` `times_used` `blacklisted_by_user`     |
| `chromium_autofill`     | `timestamp` `time_kind` `name` `value` `count`                                                |
| `chromium_credit_cards` | `timestamp` `time_kind` `name_on_card` `expiration_month` `expiration_year` `origin` `is_user_confirmed` |
| `chromium_bookmarks`    | `timestamp` `time_kind` `type` `name` `url` `root`                                            |
| `chromium_extensions`   | `timestamp` `time_kind` `extension_id` `name` `version` `location` `state` `from_webstore`   |
| `chromium_profiles`     | `active_time` `name` `user_name` `gaia_name` `is_last_used`                                  |
| `chromium_shortcuts`    | `last_access_time` `text` `url` `contents` `number_of_hits`                                  |
| `chromium_top_sites`    | `url_rank` `url` `title`                                                                      |
| `chromium_top_sites_thumbnails` | `timestamp` `time_kind` `url_rank` `url` `title`                                      |
| `chromium_favicons`     | `page_url` `icon_url` `icon_type`                                                             |
| `chromium_favicon_bitmaps` | `timestamp` `time_kind` `icon_url` `width` `height`                                       |
| `chromium_network_action_predictor` | `user_text` `url` `number_of_hits` `number_of_misses`                            |
| `chromium_dips_bounces` | `timestamp` `time_kind` `site`                                                               |
| `chromium_dips_popups`  | `last_popup_time` `opener_site` `popup_site` `is_authentication_interaction`                 |
| `chromium_keywords`     | `timestamp` `time_kind` `short_name` `keyword` `url` `usage_count`                           |
| `chromium_addresses`    | `timestamp` `time_kind` `guid` `use_count` `record_type`                                     |
| `chromium_address_tokens` | `guid` `type` `value` `verification_status`                                                |
| `chromium_autofill_profiles` | `timestamp` `time_kind` `guid` `company_name` `street_address` `city` `zipcode` `country_code` `use_count` `in_trash` |
| `chromium_address_edge_extended` | `guid` `date_of_birth_year` `date_of_birth_month` `date_of_birth_day` `source` `digital_id_category` |
| `chromium_server_addresses` | `use_date` `recipient_name` `street_address` `postal_code` `country_code` `phone_number` `use_count` |
| `chromium_transport_security` | `timestamp` `time_kind` `host` `host_hash` `record_kind` `sts_include_subdomains`     |
| `chromium_content_settings` | `timestamp` `time_kind` `content_type` `primary_pattern` `secondary_pattern`           |
| `chromium_permission_actions` | `time` `content_type` `permission_action` `prompt_disposition`                                  |
| `firefox_visits`        | `visit_date` `url` `title` `visit_type` `from_visit`                                          |
| `firefox_places`        | `last_visit_date` `url` `title` `visit_count` `typed`                                         |
| `firefox_downloads`     | `timestamp` `time_kind` `destination_file_uri` `url`                                          |
| `firefox_legacy_downloads` | `timestamp` `time_kind` `name` `source` `target` `state`                                   |
| `firefox_input_history` | `input` `url` `use_count`                                                                     |
| `firefox_bookmarks`     | `timestamp` `time_kind` `type` `title` `url`                                                  |
| `firefox_cookies`       | `timestamp` `time_kind` `host` `name` `path`                                                  |
| `firefox_form_history`  | `timestamp` `time_kind` `fieldname` `value` `times_used`                                      |
| `firefox_logins`        | `timestamp` `time_kind` `hostname` `form_submit_url` `times_used`                             |
| `firefox_disabled_hosts` | `hostname`                                                                                   |
| `firefox_signons`       | `timestamp` `time_kind` `hostname` `form_submit_url` `times_used`                             |
| `firefox_signons_disabled_hosts` | `hostname`                                                                           |
| `firefox_signons_deleted_logins` | `time_deleted` `guid`                                                                |
| `firefox_extensions`    | `timestamp` `time_kind` `addon_id` `name` `version` `type` `active`                           |
| `firefox_favicons`      | `expire_ms` `page_url` `icon_url`                                                             |
| `firefox_favicon_icons` | `expire_ms` `icon_url` `width` `root`                                                         |
| `firefox_sessions`      | `timestamp` `time_kind` `url` `title` `tab_closed` `window_closed`                            |
| `firefox_session_files` | `timestamp` `time_kind` `recent_crashes`                                                      |
| `firefox_permissions`   | `timestamp` `time_kind` `origin` `type` `permission`                                          |
| `firefox_host_permissions` | `timestamp` `time_kind` `host` `type` `permission`                                         |
| `firefox_origin_interactions` | `last_interaction_time` `origin`                                                        |
| `ie_webcache_entries`   | `timestamp` `time_kind` `container_name` `url` `access_count` `download_url` `download_target_path` |
| `ie_webcache_cookies`   | `timestamp` `time_kind` `rdomain` `name` `path`                                               |
| `ie_webcache_hsts`      | `timestamp` `time_kind` `rdomain` `include_subdomains`                                        |
| `ie_index_dat`          | `timestamp` `time_kind` `record_type` `location` `hit_count`                                  |
| `firefox_webappsstore`  | `origin_key` `key` `value`                                                                    |
| `firefox_local_storage` | `origin` `key` `value`                                                                        |
| `chromium_session_navigations` | `navigation_time` `file_kind` `tab_id` `url` `title` `transition`                      |
| `chromium_session_commands` | `command_time` `file_kind` `command` `tab_id` `window_id`                                  |
| `chromium_session_frames` | `navigation_time` `tab_id` `depth` `url` `http_content_type` `form_control_count`           |
| `chromium_session_form_controls` | `navigation_time` `frame_url` `name` `type` `value`                                  |
| `chromium_local_storage` | `timestamp` `time_kind` `record_kind` `origin` `key` `value` `is_latest`                       |
| `chromium_session_storage` | `record_kind` `namespace_id` `origin` `map_id` `key` `value` `is_latest`                     |
| `chromium_indexeddb`    | `record_kind` `origin` `database_name` `object_store_name` `primary_key` `value` `is_latest`  |
| `chromium_file_system_origins` | `record_kind` `origin` `folder` `folder_present` `is_latest`                            |
| `chromium_file_system_entries` | `modification_time` `record_kind` `origin` `path` `is_directory` `data_file_size` `is_latest` |
| `chromium_storage_buckets` | `timestamp` `time_kind` `origin` `top_level_site` `name` `use_count` `folder_present`     |
| `chromium_extension_storage` | `area` `extension_id` `key` `value` `is_latest`                                         |
| `chromium_service_workers` | `timestamp` `time_kind` `record_kind` `origin` `scope_url` `script_url` `is_latest`      |
| `chromium_notifications` | `timestamp` `time_kind` `record_kind` `origin` `title` `body` `num_clicks` `is_latest`      |
| `chromium_site_characteristics` | `timestamp` `time_kind` `record_kind` `host_md5` `is_latest`                       |
| `chromium_gcm_store`    | `timestamp` `time_kind` `record_kind` `app_id` `authorized_entity` `persistent_id` `is_latest` |
| `chromium_sync_data`    | `timestamp` `time_kind` `record_kind` `data_type` `client_name` `session_tag` `is_latest`    |
| `chromium_sync_navigations` | `navigation_time` `session_tag` `tab_id` `url` `title` `transition` `is_latest`            |
| `chromium_shared_proto_db` | `timestamp` `time_kind` `record_kind` `client` `entry_key` `url` `target_path` `is_latest` |
| `chromium_cache`        | `timestamp` `time_kind` `url` `http_status_code` `content_type` `body_size`                  |
| `chromium_code_cache`   | `timestamp` `time_kind` `cache_type` `url` `origin_lock` `data_size`                         |
| `chromium_cache_storage` | `timestamp` `time_kind` `storage_key` `cache_name` `url` `response_status_code` `mime_type` `body_size` |
| `firefox_cache`         | `timestamp` `time_kind` `url` `http_status_code` `content_type` `data_size` `location`       |
| `firefox_indexeddb`     | `record_kind` `origin` `database_name` `object_store_name` `primary_key` `value`              |

正本はカタログの`default_fields`であり、上表はその内容である（`docs/mcp/08-capability-query-profile.md`）。

### 集約軸

`summarize_records`の集約軸は、共通カラム`browser`・`profile`・`source_file`（`source_table`を持つCapabilityではさらに`source_table`、パターンBではさらに`time_kind`）と、カタログの`summarizable_fields`である。

| Capability              | `summarizable_fields`                          |
| ----------------------- | ---------------------------------------------- |
| `chromium_visits`       | `transition` `visit_source`                    |
| `chromium_urls`         | `hidden`                                       |
| `chromium_downloads`    | `state` `danger_type` `interrupt_reason` `mime_type` `by_ext_id` |
| `chromium_search_terms` | `keyword_id`                                   |
| `chromium_url_search_terms` | `engine` `search_term`                     |
| `firefox_url_search_terms` | `engine` `search_term`                      |
| `chromium_cookies`      | `host_key` `is_secure` `is_httponly` `samesite` `source_scheme` |
| `chromium_logins`       | `signon_realm` `scheme` `password_type` `blacklisted_by_user` |
| `chromium_autofill`     | `name`                                         |
| `chromium_credit_cards` | `origin` `is_user_confirmed` `expiration_year` |
| `chromium_bookmarks`    | `root` `type`                                  |
| `chromium_extensions`   | `location` `state` `from_webstore` `manifest_source` |
| `chromium_profiles`     | `is_last_used` `is_ephemeral`                  |
| `chromium_shortcuts`    | `transition` `type` `keyword`                  |
| `chromium_top_sites`    | —                                              |
| `chromium_top_sites_thumbnails` | —                                      |
| `chromium_favicons`     | `icon_type` `page_url_type`                    |
| `chromium_favicon_bitmaps` | `icon_type` `width`                         |
| `chromium_network_action_predictor` | `user_text` `url`                  |
| `chromium_dips_bounces` | `site`                                         |
| `chromium_dips_popups`  | `opener_site` `popup_site` `is_authentication_interaction` |
| `chromium_keywords`     | `prepopulate_id` `created_by_policy` `is_active` `starter_pack_id` |
| `chromium_addresses`    | `record_type`                                  |
| `chromium_address_tokens` | `type` `verification_status`                 |
| `chromium_autofill_profiles` | `country_code` `in_trash`                 |
| `chromium_address_edge_extended` | `source` `digital_id_category`        |
| `chromium_server_addresses` | `country_code`                             |
| `chromium_transport_security` | `host` `record_kind` `mode`              |
| `chromium_content_settings` | `content_type` `primary_pattern` |
| `chromium_permission_actions` | `content_type` `permission_action` `prompt_disposition` |
| `firefox_visits`        | `visit_type`                                   |
| `firefox_places`        | `hidden` `typed`                               |
| `firefox_downloads`     | —                                              |
| `firefox_legacy_downloads` | `state` `mime_type`                         |
| `firefox_input_history` | —                                              |
| `firefox_bookmarks`     | `type` `parent_id`                             |
| `firefox_cookies`       | `host` `is_secure` `is_http_only` `same_site`  |
| `firefox_form_history`  | `fieldname`                                    |
| `firefox_logins`        | `hostname` `enc_type`                          |
| `firefox_disabled_hosts` | —                                             |
| `firefox_signons`       | `hostname` `enc_type`                          |
| `firefox_signons_disabled_hosts` | —                                     |
| `firefox_signons_deleted_logins` | —                                     |
| `firefox_extensions`    | `type` `location` `active` `user_disabled` `signed_state` |
| `firefox_favicons`      | —                                              |
| `firefox_favicon_icons` | `root` `width`                                 |
| `firefox_sessions`      | `tab_closed` `window_closed`                   |
| `firefox_session_files` | —                                              |
| `firefox_permissions`   | `origin` `type` `permission` `expire_type`     |
| `firefox_host_permissions` | `host` `type` `permission` `expire_type`    |
| `firefox_origin_interactions` | —                                        |
| `ie_webcache_entries`   | `container_name` `partition_id` `type`         |
| `ie_webcache_cookies`   | `rdomain`                                      |
| `ie_webcache_hsts`      | `include_subdomains`                           |
| `ie_index_dat`          | `record_type` `allocation_state` `cache_directory` |
| `firefox_webappsstore`  | `origin_key` `origin_attributes`               |
| `firefox_local_storage` | `origin` `conversion_type` `compression_type`  |
| `chromium_session_navigations` | `file_kind` `transition` `http_status_code` `in_initial_state` |
| `chromium_session_commands` | `file_kind` `command` `command_id` `in_initial_state` |
| `chromium_session_frames` | `file_kind` `page_state_version` `depth` `contains_passwords` |
| `chromium_session_form_controls` | `file_kind` `type` `name` `form_key` |
| `chromium_local_storage` | `record_kind` `operation` `is_latest` `origin` `top_level_site` |
| `chromium_session_storage` | `record_kind` `operation` `is_latest` `origin` `top_level_site` |
| `chromium_indexeddb`    | `record_kind` `operation` `is_latest` `origin` `database_name` `object_store_name` `wrapping` |
| `chromium_file_system_origins` | `record_kind` `operation` `is_latest` `origin` `folder_present` |
| `chromium_file_system_entries` | `record_kind` `operation` `is_latest` `storage_type` `origin` `top_level_site` `is_directory` |
| `chromium_storage_buckets` | `origin` `top_level_site` `name` `persistent` `durability` `folder_present` |
| `chromium_extension_storage` | `area` `extension_id` `record_kind` `operation` `is_latest` |
| `chromium_service_workers` | `record_kind` `operation` `is_latest` `origin` `top_level_site` `is_active` |
| `chromium_notifications` | `record_kind` `operation` `is_latest` `origin` `closed_reason` |
| `chromium_site_characteristics` | `record_kind` `operation` `is_latest` |
| `chromium_gcm_store`    | `record_kind` `operation` `is_latest` `app_id` `authorized_entity` |
| `chromium_sync_data`    | `record_kind` `operation` `is_latest` `data_type` `account_storage` |
| `chromium_shared_proto_db` | `record_kind` `operation` `is_latest` `client` `state` `danger_type` |
| `chromium_sync_navigations` | `is_latest` `session_tag` `transition` `http_status_code` |
| `chromium_cache`        | `record_kind` `cache_format` `http_status_code` `content_type` `socket_address` `alpn_protocol` |
| `chromium_code_cache`   | `cache_type` `record_kind` `origin_lock` `data_kind` |
| `chromium_cache_storage` | `storage_key` `cache_name` `request_method` `response_status_code` `mime_type` |
| `firefox_cache`         | `record_kind` `location` `http_status_code` `content_type` `request_method` |
| `firefox_indexeddb`     | `record_kind` `storage` `origin` `database_name` `object_store_name` `value_storage` |

## 10.12 MemProcFS系

MemProcFSのフォレンジックモードが`/forensic/csv/`に書くCSV（8章「MEMORY_DIRの処理方針（MemProcFS Runner）」）を、**CSV 1つをCapability 1つ**とし、列はCSVのままで格納する。Volatility系（10.1節）のCapabilityとは別であり、同じ対象（プロセス・通信等）でも互いの行を引き当てない。両者の値が食い違うことは、どちらかが読めなかった・読み違えたことを示す材料であり、読み手が比べる（ADR-0208）。

### カタログ

`atoami/runners/memory/memprocfs_catalog.yaml`が、CSVごとにCapability名・`coverage`・見出し行の列とその型・省かれうるか（`optional`。固定した版が条件によって書かないCSV）を宣言する。CSVは型を持たないため、列の型は手で宣言する。宣言は、固定した版の`memprocfs`をIR03等の標本で走らせて得たCSVの見出しと値から作り、版の固定を変えたときに見直す。

- 対象は固定した版のフォレンジックモードが書くCSVすべてである。5.19.4では次の38である。IR03では既定の設定（ELv2の内蔵規則に同意しない）で、YARAのライブラリ（11章「MemProcFSの導入」）があれば38（`yara`は見出し行だけ）、無ければ`yara`を除く37が書かれた（MPF-022）: `amcache_applications` `amcache_device_containers` `amcache_devices_pnp` `amcache_driver_binaries` `amcache_driver_packages` `amcache_files` `amcache_shortcuts` `devices` `drivers` `eventlog` `eventlog_data` `eventlog_summary` `files` `findevil` `handles` `modules` `net` `netdns` `prefetch` `process` `services` `tasks` `threads` `timeline_all` `timeline_amcache` `timeline_eventlog` `timeline_kernelobject` `timeline_net` `timeline_ntfs` `timeline_prefetch` `timeline_process` `timeline_registry` `timeline_task` `timeline_thread` `timeline_web` `unloaded_modules` `virtualmachines` `yara`
- `optional`は、MemProcFSのソース（モジュールの初期化の条件）で書かない条件を確かめた次の20である。それ以外のCSVは、該当する行が無くても見出し行だけで書かれる（`virtualmachines`・`netdns`等）
  - Windowsのbuild 6000未満: `eventlog`・`eventlog_data`・`eventlog_summary`・`timeline_eventlog`
  - build 7600未満: `drivers`・`devices`・`timeline_kernelobject`
  - build 9200未満: `tasks`・`timeline_task`・`prefetch`・`timeline_prefetch`
  - build 10240未満: `amcache_*`の7つと`timeline_amcache`
  - `yara`: YARAのライブラリが無ければ書かれない。ライブラリがあれば、規則が無くても見出し行だけで書かれる（IR03で確かめた）。解析では`-forensic-yara-rules`を渡さないため、Elastic License 2.0の内蔵規則に同意していなければ0行で、同意していれば内蔵規則の一致を書く（8章「MEMORY_DIRの処理方針（MemProcFS Runner）」）。書かれたときは他のCSVと同じく扱う
- 版の固定を変えてCSVが増減したら、カタログを同じ規則で直す（`runner_version`を上げる。8章「Runner自身の版」）
- Capability名は`mpfs_<CSVのファイル名から拡張子を除いたもの>`である（`mpfs_process`・`mpfs_timeline_all`）。OSはWindowsだけである
- `timeline_all`は他の`timeline_*`を合わせたものであり、行が重なる。CSVのまま格納するため除かない

### 列の変換規則

- **カラム名:** 見出しを10.1節「列の変換規則」の**カラム名**と同じ規則でsnake_caseにする。共通カラム・予約カラム（10.1節と同じ一覧）と重なる列は、その列だけ接頭辞`mpfs_`を付ける。付けても重なるCSVはカタログに載せられない（静的検証で拒否する）
- **型:** カタログが列ごとに`text`・`integer`・`hex_integer`・`address`・`datetime`・`boolean`のいずれかを宣言する。`hex_integer`は、MemProcFSが`0x`を付けずに16進で書く、アドレスでない数（`threads`の`BasePriority`・`Priority`・`ExitStatus`等）で、16進として読みINTEGERで格納する。`address`は16進のアドレス・オフセットで、10.1節の`format_hints.Hex`と同じ形（`0x`と16桁ゼロ埋めの小文字の16進）に直してTEXTで格納する。Volatility系の同じアドレスと文字列のまま比べられ、MCPのアドレスの型クラスで比べられる。`datetime`はUTCの時刻で、ISO 8601（`Z`）に直し、`*_unix_ms`を併記する（10.1節と同じ）。CSVの時刻の書き方は列によって違うため、カタログが`datetime`の列ごとに書き方を宣言する（MemProcFSが書く`YYYY-MM-DD hh:mm:ss`と、それに` UTC`の付いたもの、Amcacheの値をそのまま写した`MM/DD/YYYY hh:mm:ss`）。Amcacheの文字列の時刻のうち`datetime`とするのは、UTCであることを確かめた`amcache_files`の`LinkDate`（PEヘッダの`TimeDateStamp`と一致）と`amcache_driver_binaries`の`DriverLastWriteTime`（ドライバのファイルの最終書き込み時刻と一致）だけである。`LinkDate`の`01/01/1970 00:00:00`はPEヘッダの`TimeDateStamp`が0であることを表し、時刻が無い値としてカタログが宣言する（IR01で`IsPeFile`が0の行にあった）（UTC+9のホストで照合した。ディスク側の`amcache_file_entries`・`amcache_driver_binaries`と同じ扱い）。`amcache_applications`の`InstallDate`・`InstallDateMsi`・`InstallDateFromLinkFile`は、日付だけの値（時刻が`00:00:00`）と時刻付きの値が混ざり、UTCであることも確かめられないため`text`とする。日付だけの`DriverVerDate`・`Date`も`text`である
- **欠けた値:** 空の値、および時刻の列でMemProcFSが「時刻が無い」ことを表す値（カタログが列ごとに宣言する）はNULLとする。宣言した型として読めない値は、その列をNULLにし、元の文字列を`details.unparsed.<列名>`に残す
- 時刻の列が2つ以上あるCSVはパターンB（親テーブル`mpfs_rows`、子`records`の`time_kind`に列名）、それ以外はパターンAとする（本章「パターンB」）。時刻の列が1つのCapabilityの`time_field`はその列である
- 共通カラム（`_host_id`・`_artifact_id`・`_source`）、`row_index`（CSVの中の0から始まる行の番号）はVolatility系と同じ（10.1節「共通カラムと一意性」）。UNIQUEキーは`_source`・`row_index`である（CSVは行の識別子を持たない）

### Capabilityの宣言

`CapabilitySpec`はカタログから導く（本章「Capabilityの宣言の出所」、ADR-0141）。MCPの読み取りの宣言は`docs/mcp/08-capability-query-profile.md`「MemProcFS系Capabilityのプロファイル」が定める規則でカタログから導き、手で書かない。

## 10.13 Juntei系（タスクの定義・Defenderのログ・PowerShellの履歴）

[Juntei](https://github.com/Yamato-Security/juntei)の`parse-file`を呼び、出力の値をそのまま格納する（ADR-0294）。判定や推測の行は足さない。各行は`source_file`（アーティファクト内の相対パス）と、Junteiがその行に挙げた問題`problems`（無ければnull）を持つ。以下のほかに共通カラムを持つ。

3つとも`action`は常にnullである。定義や履歴の行は、実行されたことの記録ではない。

`row_index`は、同じ`source_file`の中でのJunteiの出力の順序（0始まり）で、Runnerが付ける。どのCapabilityも一意キーは`(_host_id, _artifact_id, _source, source_file, row_index)`とする。Junteiが出した行は、内容が同じでもすべて残る。

| Capability             | 呼ぶサブコマンド                | 対象の型                 |
| ---------------------- | ------------------------------- | ------------------------ |
| `scheduled_tasks`      | `parse-file scheduled-tasks`    | `scheduled_tasks_dir`    |
| `defender_log_entries` | `parse-file defender-logs`      | `defender_log_dir`       |
| `powershell_history`   | `parse-file powershell-history` | `powershell_history_dir` |

- 出力はJSON Linesで受け取り、列名はsnake_caseにする（`COM-ClassID`は`com_class_id`）。配列とオブジェクトはJSON文字列にする
- `problems`のある行が1つでもあれば、件数と先頭の内容を`W_JUNTEI_PROBLEMS`に入れる
- 入力のファイルのうち、出力の行が1つも無いものは`W_JUNTEI_NO_RECORDS`で名指しする。ジョブの定義でない`SA.DAT`のように対象でないファイルは、抽出プロファイルで取り出さない
- Junteiは版ごとに列を変えることがある。固定した版がすべての行に出すキーが欠けていれば`E_TOOL_OUTPUT_INVALID`とする。知らないキーは列にせず`details`に残し、`W_JUNTEI_UNKNOWN_FIELDS`を出す
- 入力を読んでも記録が1件も無いとき、Junteiは出力を作らず終了コード1で終わり、その旨の文を出す。この文があるときだけ、0行と`W_JUNTEI_NO_RECORDS`にする（PowerShellの履歴は0行でも終了コード0である）
- Junteiは入力を決まった構成で探す。タスクは`Windows/System32/Tasks`・`Windows/Tasks`、履歴は`PSReadLine`フォルダーの下である。抽出した派生アーティファクトはこの構成になる。構成の違うフォルダーを登録したときは、次の項の失敗になる
- それ以外でJunteiが0以外で終われば`E_TOOL_EXEC_FAILED`とする。壊れた入力は終了コード0で`problems`に現れる（1.5.1で、途中で切れたタスクのXMLを確かめた）

### scheduled_tasks（パターンB）

Junteiの出力の1件が親の1行。アクションの無い定義（壊れたもの等）も1行になり、`action_index`はnullである。

親のカラム: `task_name`・`enabled`・`hidden`・`action_index`・`action_count`・`action_type`・`command`・`args`・`working_directory`・`com_class_id`・`action_data`・`user`・`user_source`・`logon_type`・`run_level`・`triggers`・`registration_date`・`registration_time_zone`・`last_run_time`・`last_run_time_zone`・`exit_code`・`status`・`author`・`description`・`uri`・`path_matches_uri`・`security_descriptor`・`format`・`problems`・`source_file`・`row_index`。残りの項目は`details`に入れる。

親の`registration_date`・`last_run_time`はJunteiが出した文字列のままで、正規化した時刻ではない。

時刻は、時差の分かるものだけを子の行にする（`time_kind`は`registration_date`・`last_run_time`。`timestamp`・`timestamp_unix_ms`はUTCに変換した値で、`action`はnull）。時差の無い時刻（`registration_time_zone`が`Local`）は、親の列に元の文字列のまま残し、子の行を作らない。どの時間帯かを推測しない。`last_run_time`は`.job`だけが持つ。

### defender_log_entries（パターンA）

カラム: `time`・`time_zone`・`log`・`entry_type`・`threat_name`・`process`・`process_id`・`path`・`command_line`・`sha1`・`sha256`・`defender_action`（Junteiの`Action`）・`entry_details`（同`Details`）・`line`（Junteiが示す元の行番号）・`problems`・`source_file`・`row_index`・`timestamp`・`timestamp_unix_ms`。

**MPLog・MPDetectionの全行ではない。** Junteiは知っている種類の項目だけを出し、出さなかった行を知らせない。たとえば`Internal signature match:subtype=Lowfi, ... resource="<パス>"`の行は1つも出ないので、この行にだけ現れるファイルは結果に現れない。行が無いことは記録が無いことを示さない。元のログは抽出したファイルで読める。Runnerが自分で行を補うことはしない。

`time_zone`が`UTC`の行だけが`timestamp`・`timestamp_unix_ms`を持つ。`Unknown`（時差を付けずに書かれた行）と時刻の無い行ではnullで、`time`は元の値のままである。

### powershell_history（パターンA）

カラム: `line_number`・`entry_start_line`・`command`・`shell_host`・`user`（Junteiがパスから得た値。得られなければnull）・`encoding`・`problems`・`source_file`・`row_index`・`timestamp`・`timestamp_unix_ms`。`details`は知らないキーが無ければ空のオブジェクトである。複数行の入力は行ごとに1行で、`entry_start_line`が同じ行が1つの入力である。空行はJunteiが出力しない。

**実行の時刻は無い。** `timestamp`・`timestamp_unix_ms`は常にnullである。Junteiが出すファイルの更新時刻と大きさは格納しない（抽出したファイルの更新時刻は抽出の時刻であり、実行の時刻でもない）。

利用者を知る手がかりは、各行の`user`と`source_file`である。`user`はプロファイルのパスから推定した値で、確かめた本人確認の結果ではない。`user_map`はほかの型と同じく`case.yaml`のメタデータにとどまり、MCPの相関には使わない（`docs/mcp/05-open-issues.md`）。

### 確かめていない形式

タスクのXMLとDefenderのログは実物で確かめた。`.job`とPSReadLineの履歴は実物の標本で確かめていない。

## 10.14 OneDrive（同期の記録と動作ログ）

`onedrive_dir`を自前で読む（ADR-0295）。値は記録のまま格納し、判定や推測の行は足さない。

| Capability            | 読むもの                                        | 行                                   |
| --------------------- | ----------------------------------------------- | ------------------------------------ |
| `onedrive_items`      | `settings`の下の`SyncEngineDatabase.db`         | スコープ・フォルダー・ファイル1件    |
| `onedrive_deletions`  | `settings`の下の`SafeDelete.db`                 | 削除に関する記録1件                  |
| `onedrive_logs`       | `logs`の下の`.odl`・`.odlgz`・`.odlsent`・`.aodl` | 動作ログの記録1件                    |

3つとも共通カラムと、`account`（`settings`・`logs`の下のフォルダー。`Personal`・`Business1`・`ListSync/Business1`等）、`source_file`（アーティファクト内の相対パス）を持つ。`action`は常にnullである。状態の一覧やログの行は、利用者の操作の記録とは限らない。

### onedrive_items（パターンB）

親のカラム: `account`・`item_type`（`scope`・`folder`・`file`）・`resource_id`・`parent_resource_id`・`parent_scope_id`・`name`・`path`・`size`・`file_status`・`folder_status`・`last_known_pin_state`・`disk_creation_time`・`local_hash_algorithm`・`local_hash_digest`・`server_hash_algorithm`・`server_hash_digest`・`volume_id`・`item_index`・`shared_item`・`etag`・`created_by`・`modified_by`・`hydration_count`・`last_hydration_type`・`web_url`・`library_type`・`source_file`・`details`。

| 行の`item_type` | 表                      | 結び付ける表（`resourceID`）              |
| --------------- | ----------------------- | ------------------------------------------ |
| `scope`         | `od_ScopeInfo_Records`  | なし（`resource_id`は`scopeID`）           |
| `folder`        | `od_ClientFolder_Records` | なし                                     |
| `file`          | `od_ClientFile_Records` | `od_GraphMetadata_Records`・`od_HydrationData` |

IDが欠けた行は、どの行とも結び付けず、パスの引き当てにも使わない。結び付ける表の`resourceID`が無い行は行にならず、`W_ONEDRIVE_TABLE_NOT_READ`にする。

- `-wal`・`-journal`は、本体の名前に接尾辞を加えた名前を大文字小文字を区別せずに探す。候補が複数あれば綴りが一致するものを読み、無ければ読まず、どちらも`W_ONEDRIVE_DATABASE_UNREADABLE`にする
- 上の列に無い列は、結び付けた表のものも含めて`details`に元の列名で入れる。版で列が増えても落とさないためである。バイト列は16進の文字列にする
- `local_hash_*`は`localHashAlgorithm`・`localHashDigest`、`server_hash_*`は`serverHashAlgorithm`・`serverHashDigest`である。2つの方式は同じとは限らない。`disk_creation_time`は`diskCreationTime`の元の値である
- `path`は、親の`folderName`をスコープまでたどり、末尾に項目自身の名前を加えた、スコープからの相対パスである（区切りは`/`。スコープ直下の項目は名前だけ、スコープの行はnull）。スコープに届かなければ（親が無い、循環）、またはたどる途中に読めない名前があればnullにし、`parent_resource_id`はそのまま残す
- 子の行の`time_kind`は`last_change`（`lastChange`）・`disk_creation`（`diskCreationTime`）・`disk_last_access`（`diskLastAccessTime`）・`first_hydration`・`last_hydration`・`hydration_notification`（古い版の`od_HydrationData.notificationTime`）で、Unix時刻の秒として読む。`lastChange`・`diskCreationTime`・`diskLastAccessTime`は試料の値で秒と分かる。`od_HydrationData`は試料に行が無く、参考の実装（OneDriveExplorer）の扱いによる。値が無いか0の列は行にしない
- 一意キーは`(_host_id, _artifact_id, _source, source_file, item_type, resource_id)`とする

**端末にあるか、クラウドだけかは判定しない。** `file_status`・`last_known_pin_state`・`disk_creation_time`の元の値を残す。公開の試料（282版、6,934件）は`fileStatus`がすべて8、`lastKnownPinState`がすべてnullで、値の意味を確かめていない。MCPの調査ガイドにもそう書く。

`od_ScopeInfo_Records`・`od_ClientFolder_Records`・`od_ClientFile_Records`は必須で、無ければ`W_ONEDRIVE_SCHEMA_UNSUPPORTED`にする。`od_GraphMetadata_Records`・`od_HydrationData`は任意で、無い版があり、警告しない。管理用の`__oddbm_schema`・`od_GraphMetadata_LastWrite`は行があっても読まず、警告しない。

次の表は読まない。行があれば`W_ONEDRIVE_TABLE_NOT_READ`に表の名前と行数を入れる（試料ではすべて0行）: `od_*PostponedChange_Records`・`od_UnrealizedFile_Records`・`od_SelectiveSync_Records`・`odc_*`・`od_ArchiveData_Records`・`od_CreateAddedFolderFailures`、および上のどれにも当たらない知らない名前の表。

### onedrive_deletions（パターンA）

カラム: `account`・`deletion_table`（元の表の名前）・`row_index`・`name`・`path`・`resource_id`・`parent_resource_id`・`volume_id`・`file_id`・`process`・`notification_time`・`source_file`・`details`・`timestamp`・`timestamp_unix_ms`。

対象の表は`items_moved_to_recycle_bin`・`filter_delete_info`・`unvalidated_deletes_displayed_in_ux`・`placeholder_deletes_info`・`deletes_last_touched_by_sync_engine`。`name`は`itemName`か`originalFileName`、`notification_time`は`notificationTime`の元の値である。`timestamp`・`timestamp_unix_ms`は、参考の実装が秒として扱う`items_moved_to_recycle_bin`と`filter_delete_info`だけUnix時刻の秒として読み、ほかの3表はnullにする。一意キーは`(_host_id, _artifact_id, _source, source_file, deletion_table, row_index)`。

試料（294版）ではどの表も0行で、列はスキーマから分かるが、値の形（秒として読む2表の時刻の単位を含む）は実物で確かめていない。`__oddbm_schema`は読まず、警告しない。ほかの知らない名前の表に行があれば`W_ONEDRIVE_TABLE_NOT_READ`にする。

### onedrive_logs（パターンA）

カラム: `account`・`log_type`（ファイル名の最初の`-`より前）・`record_index`・`timestamp`・`timestamp_unix_ms`・`code_file`・`function`・`params`・`params_raw`・`key_state`・`onedrive_version`・`windows_version`・`source_file`・`details`。一意キーは`(_host_id, _artifact_id, _source, source_file, record_index)`。

- 形式は、256バイトのヘッダー（版2・3）の後に、記録の並びがそのまま、またはgzipで続く。`timestamp`はUnix時刻のミリ秒（UTC）
- `params`は、記録の引数の部分を走査して見つけた長さ付きの文字列（1バイト以上）をJSON配列にしたものである。UTF-8として読み、ASCII以外の文字も末尾の改行も残す。引数の部分には型の情報が無いので、文字列の区切りは推定であり、数値の並びが短い文字列に読めることがある。文字列でない引数（数値・構造体）は復号しない
- 記録は1件ずつ読む。gzipは後ろに続くメンバーも順に読む
- すべての記録を行にする。呼び出し元の関数で行を選ばない
- ログの難読化は、同じフォルダーの`general.keystore`（AES-CBC）で戻す。`ObfuscationStringMap.txt`は、同じフォルダーに無ければ同じ利用者の他のログのフォルダーのものを使う。1つの語に複数の値があれば、異なる値を`|`で連結する
- 語を置き換えた行は、元の文字列の配列を`params_raw`に持つ（置き換えが無ければnull）。`key_state`はそのフォルダーで使えたもの（`keystore`・`map`・`keystore+map`・`none`）である。`none`の行と、戻せなかった語は、記録のままである
- 一意な版や関数の組ごとの引数の意味づけはしない。版ごとの定義を保守し続ける必要があるためである

量の目安: 試料の1利用者・約18分の動作で約1.1万行、IR04の4利用者は3,149〜7,215行。圧縮されたログ1KBあたり約10行で、100MBのログなら約100万行になる見込みである（実測の外挿）。

### 旧形式の`<UserCid>.dat`

読まない。`SyncEngineDatabase.db`の無いフォルダーに`.dat`があれば`W_ONEDRIVE_DAT_NOT_READ`で名指しする（12章）。

## 10.15 BITS（`bits_jobs`）

BITSのジョブを`bits_dir`（`%ProgramData%\Microsoft\Network\Downloader`の一式）から自前で読む（ADR-0297）。値は記録のまま格納し、判定はしない。

### 読むもの

| ファイル                    | 版                 | 有効な行                                                                 | 残った領域からの復元 |
| --------------------------- | ------------------ | ------------------------------------------------------------------------ | -------------------- |
| `qmgr.db`                   | Windows 10以降     | ESEの`Jobs`・`Files`表の`Blob`。ジョブは`Files`の`Id`でファイルを挙げる | する                 |
| `edb*.log`・`*.jrs`         | Windows 10以降     | なし                                                                     | する                 |
| `qmgr0.dat`・`qmgr1.dat`    | Windows 8.1まで    | 先頭のジョブの一覧                                                       | する（一覧より後）   |

- `qmgr.db`は、ダーティーなら作業用コピーにトランザクションログを再生して有効な行を読む（8章「ESEのトランザクションログの適用」と同じ`_ese/`）。再生できなければそのまま読み、`W_ESE_DATABASE_DIRTY`にする
- 復元は、再生前の`qmgr.db`と各ログ・`.dat`のバイト列を直接調べる。ページやログのレコードの構造はたどらない。ESEで削除済みになった行も、ログにだけ残る版も、同じ方法で拾うためである
- ジョブは、ジョブの区切りの目印（BITSの版ごとのGUID）の後ろから、型・優先度・状態が定義された値で、名前・説明・起動プログラム・引数・所有者の文字列と、ファイルの目印、時刻まで読めたものを拾う
- 先頭が上書きされたジョブは、ファイルの目印の後ろの時刻が妥当なら、目印より前を後ろ向きに読めるところまで読む（所有者・引数・起動プログラム・説明・名前・型と状態とID）。読めない項目はnullにする
- `qmgr.db`の系統では、ファイルの記録をファイルの目印の後ろからも拾う。ファイルのIDは、目印の手前に`Files`表の行の見出しが残っていて確かめられる場合にだけ読み、ほかはnullにする

**ジョブとファイルの結び付け（`qmgr.db`の系統）。** ジョブが挙げる`file_id`ごとに、次の順で結ぶ。`.dat`はジョブの中にファイルがあるので結び付けは要らない。

1. 有効なジョブは、有効な`Files`の行と結ぶ
2. 復元したジョブは、ジョブの出所（下記「版違いと重複」の`sources`）のどれかを共有する、同じIDのファイルの版が1つだけならそれと結ぶ。共有する版が無ければ、全体で1つだけならそれと結ぶ
3. 版が複数あるか1つも無ければ結ばない。ジョブの行は`file_id`だけを持ち、ファイルの列はnullにする。結ばなかった版は、ジョブの列がnullの行として`file_id`付きで残す

IDを確かめられないファイルは結ばず、ジョブの列がnullの行にする。

起動プログラムを設定したジョブの試料は無く、その値は人工の入力でだけ確かめる。Windows 7より前の版の`.dat`も試料が無い。

### 行と列（パターンB）

ジョブとそのファイルの組を1行にする。ファイルの無いジョブは、ファイルの列がnullの1行、どのジョブにも付かないファイルは、ジョブの列がnullの1行にする。

親のカラム: `job_id`・`job_name`・`description`・`job_type`・`priority`・`state`・`owner_sid`・`notify_program`・`notify_arguments`・`notify_flags`・`error_count`・`transient_error_count`・`retry_delay`・`no_progress_timeout`・`file_count`・`file_id`・`url`・`local_path`・`temp_path`・`bytes_transferred`・`bytes_total`・`drive`・`volume`・`volume_serial`・`record_origin`・`source_file`・`source_offset`・`file_record_origin`・`file_source_file`・`file_source_offset`・`details`。

- `job_type`・`priority`・`state`は`BG_JOB_TYPE`・`BG_JOB_PRIORITY`・`BG_JOB_STATE`の名前（小文字）にし、定義に無い値は数値の文字列にする
- `record_origin`は`live`（`qmgr.db`の有効な行、`.dat`の一覧）か`recovered`（残った領域から）である。`recovered`のジョブは削除されたとは限らず、書き換え前の版のこともある
- `record_origin`・`source_file`・`source_offset`はジョブの記録の出所、`file_`を付けた3列はファイルの記録の出所である。ジョブの無い行はジョブの側を、ファイルの列の無い行はファイルの側をnullにする
- `source_offset`・`file_source_offset`はファイル内の位置で、ESEの行から読んだ`live`はnullにする
- `bytes_total`が全ビット1（サイズがまだ分からない。`BG_SIZE_UNKNOWN`）ならnullにし、`details`の`bytes_total_unknown`を真にする。0は0のまま格納する。ほかに符号付き64ビットに入らない値があれば、列はnullにして`details`に10進の文字列で持つ
- 子の行の`time_kind`は`created`・`modified`・`transfer_completed`・`expiration`（ジョブ）と`remote_modified`（ファイル）。値の無い時刻は行にしない

**版違いと重複。** ジョブの記録どうし、ファイルの記録どうしで、出所の3列を除く全項目が同じものは1行にまとめ、`details`の`copies`に件数を持つ。残すのは`live`、次に`qmgr.db`、次にログの順である。状態や時刻が違う版は別の行として残す。どれが最新かは判定しない。

まとめるのはジョブ・ファイルの記録ごとに結び付けの前で行い、まとめた版は代表の出所の列とは別に、現れたすべての`source_file`を`sources`として持つ。版の数と出所の共有はこの`sources`で判定するので、代表に選ばれなかった出所の版も数える。複数のファイルに現れた版は、`details`の`job_sources`・`file_sources`に一覧を持つ。一意キーは`(_host_id, _artifact_id, _source, source_file, source_offset, record_origin, file_source_file, file_source_offset, file_record_origin, job_id, file_id)`とする。

### 警告

- `W_BITS_FILE_UNREADABLE`: ファイルを読めない、または`qmgr.db`・`.dat`の構造が読めない
- `W_BITS_RECORD_UNREADABLE`: 空でない有効な行の`Blob`や`.dat`の一覧のジョブが読めない（目印が壊れている・知らない版である場合を含む）。理由を分けて件数を示す。空の`Blob`は警告せず、行にもしない
- 読むファイルがあり、1つも読めなければ`E_PARSE_BITS_INVALID`

### 抽出

標準のプロファイルで`/ProgramData/Microsoft/Network/Downloader/*`を`bits_dir`に取り出す（`optional_paths`。15章）。

### 形式の出典

`.dat`のキューの目印は16バイト目にあり、Windows Server 2012 R2の試料では24バイト目にある。両方を読む。

エラーを持つジョブの記録には一時エラー回数を持たない形があり、記録の時刻がすべて妥当になる並びで読む（持たないときは`transient_error_count`がnull）。どちらとも決まらないときは回数（`error_count`を除く）と時刻をnullにし、`details`の`metadata_ambiguous`を真にする。

形式の知識は[Sootmark/bits](https://github.com/Sootmark/bits)（MITかApache-2.0）と、エラーを持つジョブの並びについて[KotlaAvinash/qmgr_bits_parser](https://github.com/KotlaAvinash/qmgr_bits_parser)（MIT）による。コードは移植せず、同じ目印と並びを読む。`THIRD_PARTY_NOTICES.md`に出典を載せる。

## 10.16 Juntei系（検索の索引・タイムライン・CryptnetUrlCache・Webのログ）

10.13と同じく、Junteiの出力の値をそのまま格納する（ADR-0298）。共通カラム、`source_file`・`problems`・`row_index`と一意キー、列名の付け方、知らないキーと欠けたキーの扱いは10.13のとおりである。`action`は常にnullである。

| Capability           | 呼ぶサブコマンド                                                | 対象の型                   |
| -------------------- | --------------------------------------------------------------- | -------------------------- |
| `search_index_items` | `parse-ese windows-search`・`parse-sqlite windows-search`       | `windows_search_dir`       |
| `activity_timeline`  | `parse-sqlite activities-cache`                                 | `activity_timeline_dir`    |
| `cryptnet_url_cache` | `parse-file cryptnet-url-cache`                                 | `cryptnet_url_cache_dir`   |
| `web_access_logs`    | `parse-file iis`                                                | `web_log_dir`              |

時刻は、時差の分かるものだけを子の行（`timestamp`・`timestamp_unix_ms`・`time_kind`）にする。`time_kind`は元の列名である。時刻の列が1つの`web_access_logs`は子を持たない（パターンA）。ほかはパターンBである。

ブラウザーの履歴（10.11）とは分ける。検索の索引とタイムラインにもURLや開いた項目が入るが、書く仕組みも意味も違い、同じ閲覧が両方に現れうる。件数を足し合わせない。

### search_index_items

索引の1項目が親の1行。親のカラム: `document_id`・`in_tables`・`item_path`・`item_url`・`name`・`item_type`・`kind`・`store`・`is_folder`・`is_deleted`・`size`・`file_owner`・`comp_name`・`title`・`author`・`auto_summary`・`target_url`・`activity_app`・`activity_text`・`activity_content_uri`・`user`・`problems`・`source_file`・`row_index`。`properties`・`gather`を含むほかの項目は`details`に入れる。子の`time_kind`は`date_created`・`date_modified`・`date_accessed`・`item_date`・`gather_time`・`gather_last_modified`・`date_visited`・`activity_start_time`・`activity_end_time`である。

- **索引は端末のファイルの一覧ではない。** 索引の対象の場所だけが入る。行が無いことは、ファイルが無かったことを示さない
- `name`は表示名で、ファイル名と違うことがある（`Public Desktop`等）
- `Windows.edb`（Windows 11 21H2以前）は、Junteiが隣のトランザクションログを使ってメモリ上で再生する。AtoAmiのESEの再生（8章）は使わず、入力も書き換えない
- **ログが無い・壊れているとき、Junteiは終了コード0のまま古い内容を読み、画面の文章だけがそれを伝える。** `problems`の列には出ない。Runnerは標準出力の`<パス>: dirty shutdown:`で始まる行と`<パス>: log replay refused:`で始まる行を拾い、`W_ESE_DATABASE_DIRTY`にファイルと理由を入れる。部分的な結果として扱う。文言は固定した版（1.5.1）のもので、実物を使うテストで変化に気付けるようにする
- `Windows.db`（22H2以降）は`Windows-gather.db`と組で、それぞれの`-wal`と一緒に読む。片方だけでも読めるが、欠けた側の列は無くなる
- 1つの`windows_search_dir`に両方があれば、両方を読む。`document_id`は`source_file`ごとの値である

量の目安: 16MBの`Windows.edb`で1,674行、出力9MB。大きな端末の索引は数GBになりうる。

### SQLiteの読み残し（search_index_items・activity_timeline）

Junteiは`-wal`が無くても、一部のフレームを捨てても、終了コード0で読めた分だけを出す。試料の`Windows.db`の組は、`-wal`ごとなら881行、外すと776行だった。Runnerは標準出力の次の知らせを拾い、ファイル名と理由を警告にする（文言は1.5.1。実物を使うテストで確かめる）。

| 知らせ                                                        | 警告                           |
| ------------------------------------------------------------- | ------------------------------ |
| `-wal: ...`、`WAL ignored`、`no -wal file beside it`、`could not read its -wal file` | `W_JUNTEI_DATABASE_INCOMPLETE` |
| `no gatherer database`、およびRunnerが見つけた組の片方の欠け | `W_JUNTEI_DATABASE_INCOMPLETE` |
| `Not read as`（1行も出ないファイル。表がすべて`-wal`にあり失われたものを含む）、`Could not read <ファイル>` | `W_JUNTEI_DATABASE_UNREADABLE` |

`-wal`が無いのは、チェックポイントの後なら正常なこともある。どちらかは区別できないので、常に知らせる。読む本体が1つ以上あって、すべて読めなければ`E_TOOL_EXEC_FAILED`とする。下位フォルダーのDBは、知らせによって`フォルダー: ファイル名`の形で現れるので、どちらの形も読む。

Junteiはファイルについての知らせを先頭の10件しか出さない。省いた件数（`N more messages were not printed`）は`W_JUNTEI_DATABASE_INCOMPLETE`で知らせ、読めなかったDBの数は要約の行（`Not Windows ...: N`と`Could not read: N`の和）から取る。終了コード1は、要約が「読んだDBは0」で書き込みの失敗（`Could not write`等）が無いときだけ、読めないDBについての答えとして扱う。

これらの警告とWebのログの読み残しの警告は、`get_case_status`の`TaskResult.warnings`で見える。問い合わせの`incomplete_sources[]`はタスクの完了だけを見るので、含まない。MCPの調査ガイドに、0件を「無い」と読む前にタスクの警告を確かめると書く。

### activity_timeline

Junteiの出力の1件（`Activity`・`ActivityOperation`の行と、空き領域からの復元）が親の1行。親のカラム: `record_type`・`status`・`activity_id`（`ID`）・`parent_activity_id`・`app_activity_id`・`group`・`platform_device_id`・`account_folder`・`is_local_only`・`operation_type_name`・`activity_type`・`activity_type_name`・`app`・`app_display_name`・`app_path`・`display_text`・`description`・`content_uri`・`payload_type`・`activity_status`・`active_duration_seconds`・`user_timezone`・`recovered_from`・`confidence`・`problems`・`source_file`・`row_index`。`payload`を含むほかの項目は`details`に入れる。同じ活動の生きた行・復元した行・送信待ちの行は`activity_id`でまとめる。

子の`time_kind`は次に限る: `start_time`・`end_time`・`created_time`・`last_modified_time`・`last_modified_on_client`・`original_last_modified_on_client`・`expiration_time`・`local_expiration_time`・`operation_expiration_time`。

- `expiration`を含む3つは消える予定の時刻で、操作があった時刻ではない
- `platform_device_id`・`account_folder`・`is_local_only`は、別の端末から同期された行を見分ける手がかりである。行があるだけでは、この端末で操作したことにならない
- `record_type`が`ActivityOperation`の行は、クラウドへの送信を待つ記録である

`status`が`Deleted`の行は空き領域から復元した値で、同じ活動の古い版のこともある。`confidence`と`recovered_from`をそのまま出し、`Live`の行と足し合わせない。

### cryptnet_url_cache

`MetaData`の1ファイルが親の1行。親のカラム: `url`・`host`・`profile`・`package`・`object_type`・`content_kind`・`content_size`・`md5`・`sha1`・`sha256`・`etag`・`response_type`・`content_file`・`problems`・`source_file`・`row_index`。残りは`details`に入れる。子の`time_kind`は`last_sync_time`・`last_modified`・`this_update`・`next_update`・`publish_time`・`expire_time`である。

**利用者がURLを開いた記録ではない。** CryptoAPIが取得したもの（証明書の失効の確認、ルート証明書の更新、`certutil -urlcache`の取得など）の控えである。`Content`のファイルが無い行は、そのまま`problems`に現れる。

### web_access_logs

IIS（W3C形式）とHTTPERRの1要求を1行にする。Apache・プロキシのログは今は読まず、足すときは同じCapabilityに`log_type`を増やす。

カラム: `log_type`・`timestamp`・`timestamp_unix_ms`・`time_kind`（`request`）・`site`・`server_computer`・`client_ip`・`client_port`・`server_ip`・`server_port`・`host_header`・`method`・`uri_stem`・`uri_query`・`status`・`substatus`・`win32_status`・`bytes_sent`・`bytes_received`・`time_taken`・`user`・`user_agent`・`referer`・`error_reason`・`source_line`・`source_file`・`row_index`。元の行の項目は`details.fields`に入れる。

- **圧縮されたローテーション:** Junteiは`.gz`を読まない。Runnerは`.gz`を1つずつ、番号を付けた専用の作業フォルダー`_tmp/<番号>/`に`.gz`を除いた名前で展開して渡す。同じフォルダーの`foo.log`と`foo.log.gz`はぶつからず、別の`source_file`（元の名前）と`row_index`を持つ。内容が重なる行は両方残る。展開後の大きさは1ファイル4GiBまでとし、超えた・壊れたファイルは`W_WEB_LOG_UNREADABLE`で名指しする。展開先への書き込みの失敗はこの警告にせず、タスクを失敗させる（容量不足は`E_DISK_FULL`）。作業フォルダーは、失敗と打ち切りを含めて消す
- **読まなかった行とファイル:** Junteiが数えるのは壊れた行だけで、対応する`#Fields:`より前の行、対応しない`#Fields:`の区間、`#Fields:`の無いファイル、UTF-16のファイルは知らせずに飛ばす。Runnerはファイルごとに、空でなく`#`で始まらない行を数え、出力の行の方が少なければ`W_WEB_LOG_ROWS_SKIPPED`にファイル名と差を入れる。UTF-16（BOM）のファイルは`W_WEB_LOG_UNREADABLE`にする。元の行は抽出したファイルで読む
- HTTPERRの`uri_stem`・`uri_query`はJunteiがURIを分けた値で、分け方は確実でない。記録のままのURIは`details.fields`にある
- 時刻はW3Cの定めによりUTCである
- 値はログの文字列のままで、URLのエンコードは戻さない。`host_header`と`uri_stem`は別の列なので、URLの形の値の一括検索には当たらない。MCPの調査ガイドに書く
- 文字コードはJunteiの既定（UTF-8でない行は1252）に従う
- 同じログを二重に数えないよう、抽出プロファイルはWebのログを`file_collection`に入れない

確かめた実物はHTTPERRだけである。IISのW3Cは自作の行でだけ確かめた。

## 10.17 RDPのビットマップキャッシュ（`rdp_cache_tiles`）

`parse-file rdp-cache`（Juntei）で、RDPクライアントに残った画面の断片（タイル）を読む。対象の型は`rdp_cache_dir`である（ADR-0301）。共通カラム、`source_file`・`problems`・`row_index`の扱いは10.13のとおりである。

1タイルを1行とする（パターンA）。カラム: `user`・`tile_index`・`width`・`height`・`single_color`・`key`・`format`・`format_version`・`bits_per_pixel`・`compressed`・`flags`・`offset`・`sheet`・`sheet_cell`・`sheet_rtl_sha256`・`sheet_ltr_sha256`・`problems`・`source_file`・`row_index`・`timestamp`・`timestamp_unix_ms`。

**タイルは時刻も接続先も持たない。** `timestamp`・`timestamp_unix_ms`・`action`は常にnullである。`user`はキャッシュがあったプロファイルで、接続した利用者の確認ではない。タイルの順序は画面上の位置を示さない。

### 画像（シート）

画像はタイルごとのファイルではなく、256枚を16列に並べたPNG（1024×1024ピクセル、以下シート）にして、Capabilityの`raw/juntei/`に置く。

- シートはキャッシュファイルごとに分け、Junteiの`tile_index`で区切る（`tile_index // 256`が区切り、`tile_index % 256`が`sheet_cell`）。同じ区切りを、各行を右から左へ並べた`rtl`と、左から右へ並べた`ltr`の2枚にする。行は上から下へ並べる
- `sheet`は区切りの識別子（Rawディレクトリからの相対パスで向きと拡張子を除いたもの）、`sheet_cell`はシート内のタイルの順番（0〜255）である。行は`sheet_cell // 16`、列は`ltr`が`sheet_cell % 16`、`rtl`が`15 - sheet_cell % 16`。ファイルは`<sheet>.rtl.png`と`<sheet>.ltr.png`、行のハッシュは`sheet_rtl_sha256`と`sheet_ltr_sha256`である
- 64×64に満たないタイルはセルの左上に置き、残りは透明にする。64×64を超える画像は`E_TOOL_OUTPUT_INVALID`とする
- **画像の無いタイル:** 壊れた・展開できないタイルは、Junteiが画像を書かず（`TileImage`が空）`problems`を付ける。その行は残し、`sheet`・`sheet_cell`・2つのハッシュをnullにする。セルは透明のままで詰めないので、ほかのタイルの位置は変わらない。画像が1枚も無い区切りのシートは作らない。`TileImage`が指すファイルが無いときは`E_TOOL_OUTPUT_INVALID`とする
- シートはJunteiのBMPの画素を、拡大・縮小・色の補正をせずに写す。単色のタイルも残す
- RunnerはJunteiが書き出したBMPからシートを作り、BMPとコラージュは消す。Junteiが小さいタイルの下に前の内容の残り（`RemnantImage`）を出した行は、`details`に`remnant: true`を入れるだけで、その画素は残さない。PNGは標準ライブラリ（`zlib`）で書く。大きさはDC-01の87 MBのキャッシュで2枚の向きの合計が約13 MB
- 元のデータは、抽出したキャッシュファイルの`offset`から始まるタイルのレコードでたどれる。`offset`はレコードのヘッダーの先頭で、画素の先頭ではない
- **色の限界:** 8 bppの`.bmc`は接続時のパレットを保存しないため、Junteiは既定のパレットで描く。シートの色は画面の色と違いうる（`bits_per_pixel`が8の行）。`.bmc`は実物で確かめていない

### シートの公開と読み取り

行が指すシートは、`binary_strings`のTSVと同じ扱いにする（8章「rawの公開」）。

- ファイルは実行ごとの新しいディレクトリ`raw/juntei/sheets-<実行の印>/`に置く。同じ名前を2度使わず、公開した後は書き換えない
- すべてのシートを作り終えてから、`normalized.sqlite`へのコミットの直前にrenameで公開する。コミットより前の失敗・中断では新しいディレクトリを消し、前回の行と前回のシートが残る
- 前回のディレクトリはコミットの後に消す。どの行も指さないディレクトリは次の実行の初めに消し、孤立したソースの片付けでは`sheets-*`をすべて消す
- `read_rdp_cache_sheet`は`capability=rdp_cache_tiles`の`query_records`と同じ観測の契約（`docs/mcp/02-query-contract.md`「読み取り区間の観測プロトコル」）で、コミット済みの行が指すシートだけを読む

### 向き

既定は`rtl`である。画面はまとめて描かれた部分が右から左の順に保存されている箇所が多く、続けて読める。入力した文字のように少しずつ描かれた部分は`ltr`の方が読める。これはDC-01の1台の観察である。並びはキャッシュに保存された順であり、画面上の位置ではない。隣り合うタイルが画面で隣り合っていたとは限らない。

### 並べ直し

画面の形への並べ直しは推定であり、このCapabilityでは行わない。文字の読み取りは10.19で扱う。

## 10.18 OfficeのVBAマクロ（`office_vba_modules`）

Officeの起動時のファイルにあるVBAのソースを、oletools（`olevba`のライブラリ、0.60.2）で取り出す（ADR-0302）。取り出すのはモジュール名とソースだけで、ツールの判定（自動実行・不審な語・難読化など）は出さない。

| Capability           | 対象の型           | パターン |
| -------------------- | ------------------ | -------- |
| `office_vba_modules` | `office_macro_dir` | A        |

### 読むファイル

拡張子では選ばない（名前を変えたファイルも読む）。先頭のバイト列がOLE（`D0 CF 11 E0 A1 B1 1A E1`）かZIP（`PK 03 04`）のファイルを読む。どちらでもないファイルは読まない。`olevba`はOfficeでないファイルをVBAの本文として返すので、この確認を通さずに渡さない。先頭が違うのに拡張子がOfficeの文書・テンプレート・アドインのもの（`.doc`・`.dot*`・`.doc?`・`.xl*`・`.pp*`・`.pot*`・`.otm`）は`W_OFFICE_NOT_OFFICE_FILE`にする。`.wll`・`.xll`（PEのアドイン）は対象外である。

型には起動時のファイルのほかに、Outlookがメールの編集に使うテンプレート`NormalEmail.dotm`も入る。今のOutlookで、中のVBAが自動で動くかは確認できていない。このファイルの行は、自動実行の場所にあるマクロとしては扱わない。

### 行と列

1モジュールが1行。`source_file`（型のルートからの相対パス）・`container_member`・`project_root`（OLEの中のVBAプロジェクトのストレージ）・`module_stream`・`module_name`・`module_type`（`olevba`が付ける拡張子。`bas`・`cls`・`frm`）・`code`・`code_chars`・`row_index`。一意キーは`_artifact_id`・`source_file`・`row_index`である。時刻の列は持たない（ファイルの時刻はNTFSのメタデータで見る）。

- 対象は、OLEのファイルそのもの、ZIPの中のOLEのメンバーすべて（`vbaProject.bin`という名前に限らない。名前は変えられる）、旧形式のPowerPointに埋め込まれたOLEである。`container_member`は`olevba`が返すメンバーの名前で、OLEのファイルそのものは空にする。旧形式のPowerPointの埋め込みは、意味のある名前が無いので、埋め込みのOLEごとの解析器（`ole_subfiles`）の順の番号にする
- `code`は`olevba`が返す文字列をそのまま全文で格納する。`Attribute`行も残す。壊れたファイルで`olevba`がプロジェクトの外のストリームから拾ったソースも行にする（`project_root`は空、`module_name`はストリーム名）
- 既定射影は`source_file`・`container_member`・`module_name`・`module_type`・`code_chars`・`code`とする。`code`は他の文字列と同じく、既定で先頭の`mcp.query.default_value_chars`文字（既定1024）を返す。全文は`max_value_chars`を上限`mcp.query.max_value_chars`（既定65,536）まで上げて読み、超える分は、同じページを同じ引数と`cursor`で取り直しながら`value_offset`を進める（`docs/mcp/02-query-contract.md`「値の長さ」）。応答の形は変えない
- UserFormはコードだけで、フォームの部品が持つ文字列は出さない

### マクロの無いファイルと読めないファイル

読めないファイルと、一部しか読めないと分かったファイルは、行の有無にかかわらず、ファイルごとの警告にする（1タスク50件まで。残りは件数だけ）。警告と省いた件数は`get_case_status`で見る。

0行は「ソースを取り出せなかった」ことだけを示し、マクロが無いことは示さない。警告が無くても同じである。名前が省かれた警告、対象にしなかったファイル、検出できない欠け（下記「読めないもの」）に加え、`olevba`は、構造が欠けたプロジェクトを`PROJECT`との照合の前に飛ばすことがあり、壊れたストリームから拾えなかった分をERRORにしないことがある。

| 警告                        | 条件                                                                                             |
| --------------------------- | ------------------------------------------------------------------------------------------------ |
| `W_OFFICE_ENCRYPTED`        | 文書が暗号化されている（`msoffcrypto`で判定）。パスワードは試さず、行も出さず、読めた数にも数えない |
| `W_OFFICE_UNREADABLE`       | 開けない、例外で終わる、時間・メモリの上限に達した                                               |
| `W_OFFICE_PARTIALLY_READ`   | `olevba`がERRORを記録した、ZIPの中のOLEのメンバーに開かれないものがある、またはプロジェクトの`PROJECT`ストリームが挙げるモジュールに取り出せないものがある    |
| `W_OFFICE_NOT_OFFICE_FILE`  | 上記「読むファイル」                                                                             |

`olevba`は壊れたプロジェクトでも終了コード0で一部だけを返し、欠けたモジュールの名前を示さないことがある。`PROJECT`との照合はこのためで、コンテナのメンバーとVBAプロジェクトごとに行う（別のプロジェクトの同じ名前のモジュールが、欠けを隠さないようにする）。`olevba`の寛容な解析は、開けないZIPのメンバーをINFOの記録だけで飛ばすので、RunnerはOLEの先頭バイトを持つメンバーを自分で数え、開かれたものと照らす。

暗号化の確認は`msoffcrypto`で行い、同じ子プロセスの中で、同じ上限の下で実行する。パスワードは試さない。暗号化されていると判定できた時だけ`W_OFFICE_ENCRYPTED`にする。`msoffcrypto`が形式を扱えないこと（単独のVBAプロジェクトのOLE、`VbaProject.OTM`の形など）は暗号化の根拠にせず、そのまま`olevba`で読む。

警告には例外の種類とメッセージの1行目だけを入れ、tracebackは入れない。1行目にも解析するサーバの絶対パスが入りうるので、入力と作業ディレクトリのパスは`source_file`の相対パスに置き換えるか除く。

対象が1つも無い、またはVBAが無い場合は、0行で成功する。対象があって、すべて読めなければ`E_TOOL_EXEC_FAILED`とする。失敗したタスクの警告は`get_case_status`に残らないので、エラーの文に先頭5件の理由と相対パス、残りの件数を入れる。

同じ名前のメンバーを持つZIPは`W_OFFICE_UNREADABLE`にして読まない。`olevba`は名前でメンバーを開くので、どれを読んだか区別できない。子プロセスが出力を書けない時は入力の失敗にせず、errnoを親へ返してタスクを失敗させる（ディスクが満杯なら`E_DISK_FULL`）。入力がディレクトリでなければ`E_INPUT_NOT_FOUND`とする。

### 読めないもの

- **p-codeだけのマクロ（VBA stomping）:** `olevba`はメモリ上のファイル（ZIPの中の`vbaProject.bin`）では検出できない。ソースが空や無害でも、マクロが無いことや無害であることを示さない
- OLEのファイルで`olevba`が返すp-codeの逆アセンブル（疑似モジュール`VBA_P-code`）は行に混ぜない（Microsoft製の正常なアドインでも出たことを確かめている）
- Excel 4.0マクロ（XLM）は取り出さない

取り出しの呼び方は`VBA_Parser(..., disable_pcode=True)`の`extract_macros()`だけにする。ZIPと旧形式のPowerPointでは、外側の解析器の`extract_macros()`は埋め込みの区別を失うので呼ばず、`ole_subfiles`の解析器ごとに呼ぶ。番号・`container_member`・`PROJECT`との照合は、同じ解析器から得て、その解析器のモジュールの行すべてに使う。`detect_macros`・`detect_xlm_macros`は呼ばない（既定でXLMも調べ、後の`extract_macros`が合成したXLMのモジュールを返すため）。任意のパッケージが入っていても、XLMとp-codeの疑似モジュールは行にしない。
- 暗号化した文書の中のマクロ

`VbaProject.OTM`はOutlookが作った実物で確かめていない。暗号化した文書も実物で確かめていない。

### 実行と上限

`olevba`は1ファイルごとに別のプロセスで実行し、子プロセスは1モジュール1行を一時ファイルへ書く。親は、子が正常に終わったファイルの分だけを1行ずつ既存の保存の経路へ渡し、ソースをまとめてメモリに持たない。診断は件数と長さを区切って別に受け取る。子プロセスにはアドホックの7-Zipと同じ仕組みでメモリの上限（Linuxは`RLIMIT_DATA`、Windowsはジョブオブジェクト）と時間の上限を付ける。既定は1ファイル1024MiB・60秒で、Runnerの設定で変えられる。確かめた試料（Microsoft製の9ファイル、最大42モジュール・約34万文字）は0.25秒以下・40MB以下だった。ネットワークは使わない。oletoolsは純粋なPythonで、Windowsでの動作は実装のときに確かめる。

### 依存

`oletools>=0.60.2,<0.61`を通常の依存にする。新しく入るのは`oletools`・`olefile`・`pyparsing`・`msoffcrypto-tool`・`easygui`・`colorclass`・`pcodedmp`の7つである。`pcodedmp`はGPLv3で、AtoAmiのAGPLv3と一緒に使える。どれもリポジトリに同梱しないので、`THIRD_PARTY_NOTICES.md`は変えない。

## 10.19 RDPのビットマップキャッシュの文字（`rdp_cache_text`）

10.17のシートをTesseractで読み、行の文字列にする（ADR-0303）。対象の型は`rdp_cache_dir`である。結果は**検索の手がかり**で、推定である。値の根拠はシートの画像であり、`read_rdp_cache_sheet`で確かめる。

### Tesseractの導入と場所

Tesseractは任意の機能である。`setup-tools`で導入する（Windows x64とLinux x86_64。11章「Tesseractの導入」、ADR-0310）か、利用者がエンジンと言語データを入れる（ディストリビューションのパッケージなど。細工した画像の脆弱性の修正が続いているため、5.5.6以降を勧める）。

- 実行ファイルは`config/tools.yaml`の`tools.tesseract`、言語データのディレクトリは`tools.tessdata`で指定する（5章）。どちらも省略できる
- `tools.tesseract`が無ければ`PATH`の絶対パスの項目だけから`tesseract`を探し、カレントディレクトリは使わない。`tools.tessdata`が無ければTesseractの既定の場所を使う
- 対象の`rdp_cache_dir`があれば、Tesseractの有無にかかわらず実行対象になる。止めるには`config/config.yaml`でこのRunnerを`enabled: false`にする
- `run`の開始前の必須条件（5章「run時のtools必須条件」）には含めない。Tesseractが見つからなければ、行を書かずに成功とし、`W_OCR_TOOL_NOT_FOUND`でOCRを行わなかったことを示す。`tools.tesseract`が指すファイルが無いときも同じで（`PATH`は探さない）、警告に指定したパスを含める
- 見つかったTesseractの実行や出力の読み取りの失敗、時間切れはこのCapabilityの失敗とする。`rdp_cache_tiles`の結果は影響を受けない
- 完了した結果は通常の`run`では作り直さない（7章「差分実行」）。Tesseractや言語データを後から入れた、外した、更新した場合に反映するには、`reanalyze --capability rdp_cache_text`を実行する。行が無いまま完了した場合も同じである

### 入力と読み方

- Runnerは`rdp_cache_tiles`の出力を読まず、自分でJunteiを実行して10.17と同じシートを一時領域に作り、終わったら消す。Capability間の実行順の依存を持たない
- 各シートを`rtl`と`ltr`の両方で読む。まとめて描かれた画面は`rtl`、入力した文字のように少しずつ描かれた部分は`ltr`で続いて読める（10.17「向き」）
- 前処理は、透明を白にしたグレースケールをbicubicで2倍にするだけである。標準ライブラリで行い、PGMでTesseractへ渡す
- `--psm 11`、二値化はTesseractの既定とする
- 言語は`eng`と`jpn`で、言語データがあるものだけを使う。無い言語は`W_OCR_LANGUAGE_MISSING`を出して続ける。どれも無ければ行を書かず、同じ警告でOCRを行わなかったことを示す
- 1枚ずつ順に実行し、Tesseractのスレッドは1とする。1枚の時間の上限は60秒とする（実測は約1.5秒）。メモリの上限は置かない（拡大は約74 MB、Tesseractは大きい画像の試用で約400 MB）

### 行

OCRが1行と認識した文字列を1行とする（パターンA）。

| カラム | 内容 |
| --- | --- |
| `text` | 行の語を空白1つでつないだもの |
| `text_compact` | `text`から空白をすべて除いたもの。日本語は1文字ずつの語に分かれるため、日本語の検索はこちらを使う |
| `confidence_mean`・`confidence_min` | 語の信頼度（0〜100）の平均と最小 |
| `source_file` | キャッシュファイル |
| `sheet_index`・`order`・`sheet_sha256` | 読んだシート。`sheet_index`は`tile_index // 256`、`order`は`rtl`か`ltr`、`sheet_sha256`は`rdp_cache_tiles`の行の同じ向きのハッシュと一致する |
| `left`・`top`・`width`・`height` | 行を囲む範囲。シート（1024×1024）のピクセル |
| `engine_version`・`language` | 読んだエンジンの版と指定した言語（`eng+jpn`など） |
| `line_index` | シートと向きの中の行の順番 |
| `timestamp`・`timestamp_unix_ms`・`action` | 常にnull |

`details`には`inferred: true`と、語ごとの文字列・信頼度・範囲、使った言語データのSHA-256（`language_data_sha256`、言語ごと）を持つ。一覧にディレクトリを示さない版（4系）で`tools.tessdata`も無いときは、SHA-256は空になる。信頼度が低い語も捨てない。しきい値はRunnerに持たせず、利用者が`confidence_mean`・`confidence_min`で絞る。

`left`・`top`からタイルは、行が`top // 64`、列が`left // 64`のセルである。`sheet_cell`は`ltr`では`行×16＋列`、`rtl`では`行×16＋15−列`である。

実行し直すと、その実行の結果で行を置き換える。OCRを行わなかった実行は行を残さない。

### シートを開く

OCRの行はシート名を持たない。画像は、同じホストとアーティファクトの`rdp_cache_tiles`の行から次の手順で引く。

1. `source_file`が同じで、`tile_index`が`sheet_index×256`以上`sheet_index×256＋255`以下、`sheet`がnullでない行を引く
2. その行の`sheet_<order>_sha256`がOCRの行の`sheet_sha256`と一致することを確かめ、その行の`sheet`と`order`を`read_rdp_cache_sheet`へ渡す

シート単位の照合なので、行が複数のセルにまたがっていても、左上のセルに画像が無くてもよい。該当する行が無いかハッシュが違う場合（`rdp_cache_tiles`が未実行か失敗、または別の版で実行し直した）は、そのシートを示さず、両方のCapabilityを`reanalyze`で揃える。

検索は`query_records`で行う。IOCの一括検索の対象にはしない。RDPキャッシュ以外の画像は読まない。

### 限界

- 信頼度が低い語の多くは画面に無い文字列である。信頼度が高くても誤読はある（`.`の脱落や`,`への置き換わりなど）。一致が無いことは、画面に無かったことを示さない
- 日本語の認識は弱い。自作の画面（3書体、12・16px）で描いた行を空白を除いて完全に読めたのは、行の位置で数えて60行中9行だった。日本語の実物の画面では確かめていない
- 英語も背景の色によって行を読み落とす。実物での確認はDC-01の1台だけである（正解26個中、`rtl`のシートで23個）
- 時間はDC-01（1向きシート21枚）の両方向で約2分である（ほぼ空いた状態の通しの1回の測定で128秒。混んだ状態では220〜276秒）。最大メモリはRunnerが約71 MB、起動したツールが約97 MBだった

## 10.20 Windowsの通知（`windows_notifications`・`windows_notifications_removed`）

利用者ごとの通知のデータベース`wpndatabase.db`を自前で読む（ADR-0304）。対象の型は`windows_notification_dir`である。値はデータベースのまま格納し、判定は付けない。パターンAである。

1行は`Notification`表の1行で、`NotificationHandler`表を`HandlerId = RecordId`で外部結合する。

| カラム名 | 内容 |
| --- | --- |
| `user` | TEXT。null許容。ファイルがある、アーティファクト直下のフォルダー名（`<username>/`）。直下に置いたファイルはnull |
| `notification_order` | INTEGER。`Order` |
| `notification_id` | INTEGER。`Id` |
| `app_id` | TEXT。null許容。ハンドラーの`PrimaryId` |
| `handler_type` | TEXT。null許容。`HandlerType` |
| `handler_created_time`・`handler_modified_time` | TEXT。null許容。ハンドラーの`CreatedTime`・`ModifiedTime`の文字列のまま |
| `notification_type` | TEXT。null許容。`Type`（`toast`・`tile`・`badge`等） |
| `payload_type` | TEXT。null許容。`PayloadType` |
| `tag`・`group_name` | TEXT。null許容。`Tag`・`Group` |
| `texts` | JSON。null許容。本文のXMLの`text`要素の文字列を、文書の順に並べた配列（下記） |
| `payload` | TEXT。null許容。`Payload`をUTF-8として読んだ全体 |
| `payload_size` | INTEGER。null許容。`Payload`のバイト数 |
| `expires_on_reboot` | INTEGER。null許容。`ExpiresOnReboot` |
| `expiry_time`・`boot_time` | TEXT。null許容。`ExpiryTime`・`BootId` |
| `source_file` | TEXT。アーティファクト内の相対パス |

このほかに共通カラムと`details`・`timestamp`・`timestamp_unix_ms`を持つ。`action`は常にnullである。一意キーは`(_host_id, _artifact_id, _source, source_file, notification_order)`とする。既定射影は`timestamp`・`user`・`app_id`・`notification_type`・`texts`・`source_file`とする。

- **時刻:** `ArrivalTime`・`ExpiryTime`・`BootId`はFILETIME（1601年からの100ナノ秒、UTC）として読む。`timestamp`・`timestamp_unix_ms`は`ArrivalTime`である。値が無い・0の列はnullにする。整数でない値と、日時にできない値はnullにし、元の値を`details.mismatched_columns`に残す。`BootId`が起動の時刻であることはPlasoの扱いによる
- ハンドラーの2つの時刻の文字列は変換しない。タイムゾーンは確かめていない
- **本文:** `texts`はXMLを解析して作る。`text`要素の中の文字列（子要素の中を含む）を、空のものも含めて順に並べる。`text`要素の中に`text`要素がある本文は、解析できないものとする（子要素の文字列を深さの分だけ繰り返して出力が膨らむため）。属性の文字列（`header`の`title`、ボタンの`content`、起動の引数等）は`texts`に入れず、`payload`で読む
- **XMLは信頼しない入力である。** 標準ライブラリの`expat`で読み、`DOCTYPE`があれば解析をやめる（実体の定義も外部の参照も扱わない）。解析できない本文は`texts`をnullにし、`W_WPN_PAYLOAD_NOT_PARSED`にする。空の本文は`texts`をnullにし、警告しない
- **大きさ:** `Payload`が1 MiBを超える行は、`payload`・`texts`をnullにし、`payload_size`だけを残して`W_WPN_PAYLOAD_NOT_PARSED`にする（試料の最大は約4 KB）。行は残す
- UTF-8として読めないバイトは置き換え文字にし、元のバイト列を`details.payload_base64`に残す
- **読み方:** 10.11節「SQLiteのファイルの読み方」と同じく、`-wal`・`-journal`を含む作業用のコピーを読み、証拠のファイルは開かない。`-shm`はSQLiteが作り直すので写さない。`-wal`・`-journal`の名前の探し方は10.14節と同じで、大文字小文字を区別しない
- 対象は、名前が`wpndatabase.db`（大文字小文字を区別しない）のファイルである。無ければ0件で`completed`とする。開けない、または`Notification`表か必要な列が無いファイルは`W_WPN_DATABASE_UNREADABLE`にする。最初の行（行が無ければ表の終わり）まで読めたファイルを読めたものと数え、途中で読めなくなればそれまでの行を残す。対象があって1つも読めなければ`E_PARSE_NOTIFICATION_INVALID`とする。写しの入出力の失敗（SQLiteの`SQLITE_IOERR`・`SQLITE_CANTOPEN`・`SQLITE_NOMEM`を含む）が理由のときはこのコードにせず、元の失敗を返す。容量不足は読めたファイルがあっても失敗にする

**通知の本文には個人の情報が入りうる。** `windows_notifications`は`-wal`を適用した状態だけで、そこに無い通知は含まない。通知の無いアプリの登録、`WNSPushChannel`・`HandlerSettings`等のほかの表は読まない。Windows 8の`appdatabase.xml`・`appdb.dat`は対象外である。

確かめた実物は、Windows 10と11の公開の試料（各8件、`-wal`なし）と、Windows 10の公開の演習イメージ（4利用者）である。演習イメージの1利用者では、`-wal`を適用すると8件が14件になり、本体だけにある行のうち6件は消えていた。`badge`の通知は実物で確かめていない。

### `-wal`の適用で無くなる通知（`windows_notifications_removed`）

`-wal`を適用すると無くなる`Notification`の行を出す（ADR-0311）。型・列・一意キー・既定射影・本文の扱い・警告とエラーのコードは`windows_notifications`と同じである。今の状態の行と混ざらないように、表を分ける。

- 対象は、`-wal`がある`wpndatabase.db`だけである。`-wal`が無ければ何も出さない。`-journal`だけがある場合も出さない（巻き戻される内容は確定していない）
- 本体だけの作業用コピーを`mode=ro&immutable=1`で読み、本体と`-wal`のコピーの状態と比べる。比較用のコピーにはどちらも`-journal`を入れない。`Order`・`HandlerId`・`Id`の3つが同じ行が後者にあれば、同じ通知として出さない。中身が書き換えられた通知の古い版は出さない
- `Id`の列も必須とし、無ければ別の通知を区別できないので比べない（`W_WPN_DATABASE_UNREADABLE`）。値がNULLの行どうしは同じ`Id`とする
- ハンドラーは本体だけの状態のものを結合する
- `-wal`を含む状態の比較用のキーは、全件を読み終えてから使う。開けないか途中で読めなくなったデータベースは、1行も出さず`W_WPN_DATABASE_UNREADABLE`にする（読んでいない行を、無くなったと数えないため）。本体側が途中で読めなくなった場合は、比べ終えた行を残して同じ警告にする。`-wal`がある対象のどれも比べられなければ`E_PARSE_NOTIFICATION_INVALID`とする
- 結果は、採取した本体で読める行と、`-wal`を適用して読める行の差である。チェックポイントはページごとに本体へ写し、途中で止まることがあるので、本体だけの内容は、ある時点の確定した状態とは限らない（[SQLiteの仕様](https://sqlite.org/fileformat2.html#checkpoint_algorithm)）。過去の状態や、消えた経緯を復元したものではない
- `timestamp`は`ArrivalTime`（届いた時刻）である。**いつ、何によって無くなったかは分からない。** 期限切れ、利用者の操作、アプリやシステムの整理を区別できないので、利用者が消したとは読まない
- チェックポイントが走ると本体からも消える。0件は、消えた通知が無かったことを示さない
- ログの途中の状態だけにある行、`-wal`の有効な範囲より後ろのフレーム、空きページは読まない

## 10.21 Program Compatibility Assistantのログ（`pca_entries`）

Windows 11 22H2以降の`%SystemRoot%\appcompat\pca`のログをJunteiの`parse-file pca`で読む（ADR-0306）。対象の型は`pca_dir`である。値はJunteiの出力のまま格納し、判定は付けない。パターンAである。

| カラム名 | 内容 |
| --- | --- |
| `log` | TEXT。Junteiの出力のまま。`PcaAppLaunchDic`か`PcaGeneralDb<番号>`（番号は0・1等） |
| `event_type` | TEXT。Junteiの分類。`LastLaunch`・`InstallerFailed`・`DriverBlocked`・`AbnormalExit`・`PcaResolve`・`Other` |
| `record_type` | TEXT。null許容。`PcaGeneralDb`の種類の番号。`PcaAppLaunchDic`の行はnull |
| `path` | TEXT。null許容。記録のパス。`%programfiles%`・`%USERPROFILE%`等の環境変数の表記は展開しない |
| `path_user` | TEXT。null許容。Junteiが`path`の`\Users\<name>\`から取った名前。実行した利用者を示すものではない |
| `description`・`vendor`・`version`・`program_id` | TEXT。null許容。`PcaGeneralDb`の値。`program_id`はAmcacheの`ProgramId`と同じ形の値である |
| `exit_code`・`message` | TEXT。null許容。`PcaGeneralDb`の値の文字列のまま |
| `time`・`time_zone` | TEXT。null許容。Junteiの出力 |
| `line` | INTEGER。ファイル内の行番号 |
| `problems` | JSON。null許容 |
| `source_file` | TEXT。アーティファクト内の相対パス |

このほかに共通カラム、`row_index`、`details`・`timestamp`・`timestamp_unix_ms`を持つ。`action`は常にnullである。一意キーは`(_host_id, _artifact_id, _source, source_file, row_index)`とする。既定射影は`timestamp`・`event_type`・`path`・`exit_code`・`message`・`source_file`・`line`とする。

- **時刻:** `timestamp`は、`time_zone`が`UTC`の行の`time`である（10.13節）。どちらのログもUTCで書かれる
- **時刻の意味:** `LastLaunch`はそのパスの最後の起動としてPCAが記録した時刻で、前の起動は残らない。ほかの行はPCAがその事象を記録した時刻である。PCAはすべての起動を記録するわけではないので、行が無いことは実行されていないことを示さない。`DriverBlocked`はドライバの読み込みが止められた記録であり、実行の記録ではない
- **利用者:** ログはシステム全体で1つであり、利用者ごとではない
- **ファイルの扱い:** 対象は`PcaAppLaunchDic.txt`と`PcaGeneralDb<番号>.txt`である。改行はCRLFとLFの両方を読む。行の無いファイルは`W_JUNTEI_NO_RECORDS`にする
- **実行の痕跡:** `capability_tags`に`execution`を付け、`program_execution`の対象にする。行は数百件程度で、時刻順のページを埋めない

確かめた実物は、Windows 11の公開の試料（231行）である。試料の改行はLFで、CRLFは自作の試料で確かめた。

## 10.22 リモート操作ツールのログ（`remote_access_logs`）

`parse-file remote-access`（Juntei）で、AnyDesk・TeamViewer・Splashtop・RustDesk・Atera・ScreenConnectがその端末に書いた記録を読む（ADR-0307）。対象の型は`remote_access_dir`である。共通カラム、`source_file`・`problems`・`row_index`と一意キー、知らないキーと欠けたキーの扱いは10.13のとおりである。値はJunteiのまま格納し、正規の利用か攻撃かの判定は付けない。`action`は常にnullである。

### 入力

| ツール        | 読むファイル                                                                  |
| ------------- | ----------------------------------------------------------------------------- |
| AnyDesk       | `connection_trace.txt`、`file_transfer_trace.txt`、`*.trace`（`.old`を含む） |
| TeamViewer    | `Connections_incoming.txt`、`Connections.txt`、`TeamViewer*_Logfile.log`・`_OLD.log` |
| Splashtop     | `SPLog*.txt`、`FTCLog*.txt`                                                   |
| RustDesk      | `RustDesk`のフォルダーの中の`*.log`                                           |
| Atera         | `Packages/AgentPackage*/log.txt`                                              |
| ScreenConnect | `ScreenConnect Client (<id>)/user.config`                                     |

Junteiは名前と親フォルダーでツールを見分けるため、取り出しはボリューム上の配置を保つ（`preserve_paths`）。`Connections.txt`と`Connections_incoming.txt`は`TeamViewer`、`*.log`は`RustDesk`、`log.txt`は`Packages/AgentPackage*`、`user.config`は`ScreenConnect Client (<id>)`のフォルダーの中のものだけを入力とする。Atera の`log.txt`はパッケージのフォルダーの直下、ほかは下位のフォルダーにあってもよい（Junteiが受け付ける範囲と同じ）。

既定の取り出しは次の場所だけを起点とする（下位のフォルダーを含む）。どれも無いのが普通なので、アーティファクトが無いことは警告しない。

| ツール        | 端末全体の場所                                                                                                           | 利用者ごと（`/Users/{username}/`）   |
| ------------- | ------------------------------------------------------------------------------------------------------------------------ | ------------------------------------ |
| AnyDesk       | `/ProgramData/AnyDesk`                                                                                                   | `AppData/Roaming/AnyDesk`            |
| TeamViewer    | `/Program Files/TeamViewer`、`/Program Files (x86)/TeamViewer`                                                           | `AppData/Roaming/TeamViewer`         |
| Splashtop     | `/Program Files/Splashtop/Splashtop Remote/Server/log`、同`(x86)`                                                        |                                      |
| RustDesk      | `/Windows/ServiceProfiles/LocalService/AppData/Roaming/RustDesk/log`                                                     | `AppData/Roaming/RustDesk/log`       |
| Atera         | `/Program Files/ATERA Networks/AteraAgent/Packages/AgentPackage*`、同`(x86)`（`log.txt`だけ）                            |                                      |
| ScreenConnect | `/ProgramData/ScreenConnect Client (*)`、`/Windows/System32/config/systemprofile/AppData/Local/ScreenConnect Client (*)`、同`SysWOW64`（`user.config`だけ） | `AppData/Local/ScreenConnect Client (*)` |

取り出すのは上の表のログと設定だけで、AnyDeskの`*.conf`（パスワードのハッシュ等を持つ）は取り出さない。表に無い場所（インストール先を変えたもの、任意のフォルダーのポータブル版、RustDeskのサービス版以外のシステムのプロファイル等）は自動では取り出さない。`extract --path`で`remote_access_dir`として取り出せる。

ScreenConnectのクライアントは、接続・コマンド・ファイル転送をファイルではなくApplicationのイベントログに書く。それらは`event_timeline`で読む。

### 行

1件の出来事を親の1行とする（パターンB）。親のカラム: `tool`・`log`・`event_type`・`direction`・`remote_id`・`remote_name`・`remote_address`・`local_id`・`local_address`・`local_user`・`profile_user`・`authentication`・`connection_type`・`connection_id`・`file`・`file_action`・`time`・`end_time`・`time_written`・`time_zone`・`detail`・`message`・`line`・`problems`・`source_file`・`row_index`。

- **時刻:** 親の`time`・`end_time`はJunteiの文字列をそのまま持つ。現地時刻の値は子にできないため親に残す（共通のパターンBと違い、親にも時刻の文字列がある）。期間の絞り込みと時系列は子の行を使う。子の行（`time_kind`は`time`・`end_time`）にするのは、値がUTCの形（末尾`Z`）のときだけである。Junteiは、ツールがUTCで書くか時差を書くログの時刻をUTCにする（`time_zone`は`UTC`か`+09:00`等）。`time_zone`が`Local`の時刻は端末の現地時刻で、時差が分からないので変換せず、`time`の列にだけ残す。`Local (no year)`（Splashtopの`SPLog.txt`）は年が無く`time`は空で、`time_written`に書かれた文字列が残る。ScreenConnectの`user.config`に時刻は無い
- 時刻の無い行は子を持たない。期間で絞ると現れないので、期間を指定せずにも引く
- TeamViewerのログの時差は直前の`Start:`の行のもので、実行中に夏時間が切り替わると次の`Start:`まで1時間ずれる。Ateraの日付は端末の地域の形式で、日と月の順が決まらないファイルでは`time`が空になる（`problems`）
- **期間:** `end_time`を持つのはTeamViewerの接続の一覧だけである。ほかは`SessionEnd`の行が別にあり、Runnerは組にしない
- **向き:** `direction`はログを書いた側から見た`Incoming`・`Outgoing`で、ログが示すときだけ入る。AnyDeskの`file_transfer_trace.txt`の`download`はこの端末へ、`upload`はこの端末からである
- **ファイル転送:** `file`と`file_action`は書かれたままで、大きさや方式は`detail`にある
- **相手の値:** `remote_address`はポートを含めて書かれたままである。IDはインストールを指し、人を指さない。AnyDeskの`Logged in from`の値（`detail`に`relay`）は中継を通して来た元のアドレス、`local_address`はこの端末の公開アドレスである。TeamViewerの`Participant`にはこの端末自身も含まれる
- 同じ接続が、一覧と詳細のログの両方に行を持つ。行数を接続の回数とみなさない

### 秘密の値

Junteiの`--all-lines`は使わない。出る行は接続・認証・アドレス・ファイル転送・コマンド等に限られ、ScreenConnectの`user.config`からは`HostToAddressMap`と`SendFilesDirectory`だけが出る（自作の設定で、ほかの項目が出ないことを1.5.1で確かめた）。取り出した`user.config`そのものは証拠として全体が残る。

`detail`・`message`のコマンド（AnyDeskの起動の引数、Ateraのコマンドと出力）は、パスワード等を含みうる。PowerShellの履歴と同じく、書かれたまま格納する。

### 警告

- 形式に合う行が1つも無いファイルをJunteiは`Not read: <ファイル>`と知らせる（空のファイルを含む）。`W_REMOTE_ACCESS_LOG_UNREAD`にファイルと理由を入れる。表示されなかった分（`N more messages were not printed`）も知らせる
- 読めたログが1つも無いとき、Junteiは終了コード1と空の出力で終わる。要約が`Logs parsed: 0`なら失敗にせず、行を書かず同じ警告を出す
- ログを読めて出来事が無い場合は警告しない

### 確かめた範囲

実物の試料があるのはAnyDesk（9.8.3と抜粋）とTeamViewer（15.50.5）である。Splashtopは公開の抜粋、RustDesk・Atera・ScreenConnectは自作の試料だけで確かめた。ツールの版が変わると文言が変わり、行が出なくなりうる。行が無いことは、接続が無かったことを示さない。行にならなかった内容は、元のファイルを`search_strings`で一致を探すか、`read_evidence_file`で読む。

## 10.23 Outlookのメール（`outlook_items`・`outlook_attachments`）

OutlookのPST・OST・MSG・OFTをJuntei 1.5.1の`outlook`で読む（ADR-0309）。値は出力のまま持ち、判定は付けない。添付の中身は解析で取り出さず、頼まれたときに派生で1件を書き出す（「添付の中身」）。

### 対象と取り出し

- 型は`outlook_dir`（型の名前の変更（ADR-0308）をするときは`outlook_files`にする）
- ディスクイメージからは、利用者ごとの`AppData/Local/Microsoft/Outlook/*.{ost,pst}`と`Documents/Outlook Files/*.pst`を取り出す。取り出しは`preserve_paths`でボリュームからの相対パスを保つ（同じ利用者の2つのフォルダーに同じ名前のPSTがあっても衝突しない）。ほかの場所のPSTと単独の`.msg`は、`extract --path`に`--as-artifact-type outlook_dir`（改名後は`outlook_files`）を付けて取り出すか、登録する（型を付けないと`file_collection`になり、このRunnerに届かない）
- Thunderbirdは対象外とする

### 行

1つのアーティファクトは複数のストアを持つ。項目のIDはストアの中だけで一意なので、両方のCapabilityの全行に元のファイルの相対パス（`source_file`）と`item_id`を持ち、この組で対応させる。宛先は同じ組で項目の行へまとめる。

| Capability | 1行 | 主な列 |
| --- | --- | --- |
| `outlook_items` | 項目1件の時刻1つ | `source_file`・`item_id`・`folder_path`・`item_type`・`message_class`・`subject`・`sender_name`・`sender_address`・`to`・`cc`・`bcc`・`internet_message_id`・`in_reply_to`・`size`・`attachment_count`・`body_preview`・`time_kind` |
| `outlook_attachments` | 添付1件 | `source_file`・`item_id`・添付の番号・ファイル名・大きさ・SHA-256 |

- 項目は種類を選ばず全部を行にする（メール・会議の依頼・予定・連絡先・タスク・設定の項目）。絞り込みは問い合わせで行う
- 時刻は`SubmitTime`（送信）・`DeliveryTime`（受信）・`CreationTime`（作成）を1行ずつにし、`time_kind`で区別する（パターンB）。時刻はUTCのまま持つ。時差の無い日付（タスクの期限など）は時刻の列にしない
- 宛先は`Recipients`の表を種類ごとに項目の行へまとめる。`to`・`cc`・`bcc`は`名前 <アドレス>`を`; `でつないだ文字列で、アドレスはSMTPアドレスがあればそれを使う。Junteiが項目に出す表示用の宛先は`details`の`display_to`などに残す。`sender_address`もSMTPアドレスを優先する
- 種類に固有の値（Junteiの`Calendar`・`Contacts`・`Tasks`の表）は、`details`の`calendar`・`contact`・`task`に持つ
- `hidden`はフォルダーの付随情報（利用者の画面に出ない設定の項目）を示す
- `source_file`ごとの連番`row_index`を持つ。コードページの指定の無い非Unicodeの文字列は、Junteiの既定（1252）で読まれる
- 本文は`body_preview`（先頭256文字）だけを持つ。全文は格納しない
- `body_preview`はプレーンテキストの本文がある項目にしか入らない。NISTのOSTでは、`IPM.Note`の14件のうち値があるのは1件である。本文はHTML（`PidTagHtml`、0x1013）に10件、圧縮RTF（0x1009）に3件、プレーンテキスト（0x1000）に1件ある。今のOutlookの既定はHTMLなので、**本文はほぼ得られない**。実装のときは、MCPのガイドにもこのことを書き、本文の検索や、空の`body_preview`を「本文が無い」と読まないようにする。Junteiは`--properties`でHTMLをバイト列のまま出し、文字にしない（4,096バイトで切れる）

### 添付の中身

解析では取り出さない。調べる添付は、アドホックの派生ジョブでストア（`source_file`）とSHA-256を指定して`derived_files`に書き出し、既存の解析（YARA・Detect It Easy・capaなど）に渡す。添付はマルウェアのことがある。

Juntei 1.5.1の`--extract-attachments`はSHA-256を指定できず、全添付を書き出す。ジョブは指定のストア1つだけを、ジョブ専用の一時ディレクトリへ書き出させ、SHA-256が指定と一致することを確かめたファイルだけを公開する。ほかの添付と、失敗したときの一時出力は消す。

### 本文と添付の扱い

HTMLの本文は描画も格納もせず、文字だけを扱う。文字の中に`<script>`のような文字列が残ることはあるので、値はデータとして扱い、表示する側がエスケープする。添付とリンクは開かない。

### 警告と限界

- Junteiは一部のファイルが読めなくても終了コード0で終わる。読まれなかったファイルは`W_JUNTEI_FILE_UNREADABLE`（理由は画面の`Could not parse`）、`Files`の表の`Problems`は`W_JUNTEI_PROBLEMS`にする
- 読めるファイルが1件も無いと、終了コード1で出力が無い。ヘッダーだけのファイルは`Could not parse`、中身が認識できないファイルは`No Outlook files`になる。対象の拡張子（`.pst`・`.ost`・`.msg`・`.oft`）のファイルがあればタスクを失敗にし、無ければ起動せず0行にする
- 中身が認識できないファイルは、ほかに読めるファイルがあると`Files`の表にも出ない。入力の対象の拡張子のファイルと`Files`の表を突き合わせ、無いものを警告にする
- 削除済みアイテムのフォルダーの項目は行になる。どのフォルダーにも無い削除済みの項目と、未使用領域の内容は出ない
- HTMLの本文などのバイナリの値は先頭4,096バイトで切れる
- Webメールの送受信、相手が受け取ったか・読んだかは分からない。行が無いことは、送っていないことを示さない

### 確かめた範囲

NIST CFReDS Data Leakage CaseのOST（16.8 MB、Outlook 2013）で、公式の解答のメール12件のうち11件が件名・フォルダー・時刻とも一致した。残る1件は未使用領域からの復元である。項目は45件、宛先は14件で、解析は1秒未満だった。宛先・添付・予定の表は自作のMSGで確かめた。PST、実物の添付・予定・連絡先・タスク、暗号化したファイル、壊れた実物のストア、大きいファイルは確かめていない。
