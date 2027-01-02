# 3. データモデル

## 3.1 ArtifactType

`atoami/vocabulary.py`の`ArtifactType` enumとして実装済み（3.2.1節）。CLIの`add-artifact --type`・`case.yaml`・`case.request.yaml`はこのenumを正として検証される。

```python
class ArtifactType(StrEnum):
    MEMORY_DIR = "memory_dir"  # メモリイメージ本体とpagefile等をまとめたディレクトリ（3.1.2節）
    DISK_IMAGE = "disk_image"
    COLLECTION_DIR = "collection_dir"  # 収集ツールの出力フォルダー（extractの入力。3.1.14節）
    NTFS_METADATA_DIR = "ntfs_metadata_dir"  # $MFT・$J・$LogFile等をまとめたディレクトリ（3.1.1節）
    BODYFILE = "bodyfile"  # extractステージが生成するTSK bodyfile形式の中間ファイル（15.4節）
    EVTX_DIR = "evtx_dir"
    REGISTRY_HIVE = "registry_hive"  # 単一ハイブファイル（SYSTEM, NTUSER.DAT等）
    REGISTRY_DIR = "registry_dir"  # 複数ハイブをまとめて収集したディレクトリ
    PREFETCH_DIR = "prefetch_dir"
    LNK_DIR = "lnk_dir"
    JUMPLIST_DIR = "jumplist_dir"  # AutomaticDestinations / CustomDestinations を含むディレクトリ
    AMCACHE_DIR = "amcache_dir"  # Amcacheハイブ一式（3.1.5節）
    WMI_REPOSITORY_DIR = "wmi_repository_dir"  # CIMリポジトリ一式（3.1.4節）
    RECYCLE_BIN_DIR = "recycle_bin_dir"  # ごみ箱の$I・INFO2（3.1.6節）
    ONEDRIVE_DIR = "onedrive_dir"  # OneDriveのsettingsとlogs（3.1.16節）
    BITS_DIR = "bits_dir"  # BITSのキューとESEのログ（3.1.17節）
    OFFICE_MACRO_DIR = "office_macro_dir"  # Officeの起動時のファイル（3.1.18節）
    WINDOWS_NOTIFICATION_DIR = "windows_notification_dir"  # Windowsの通知のデータベース（3.1.19節）
    PCA_DIR = "pca_dir"  # Program Compatibility Assistantのログ（3.1.20節）
    OUTLOOK_DIR = "outlook_dir"  # OutlookのPST・OST・MSG・OFT（3.1.21節）
    RECENTFILECACHE_DIR = "recentfilecache_dir"  # RecentFileCache.bcf（3.1.7節）
    SCHEDULED_TASKS_DIR = "scheduled_tasks_dir"  # タスクの定義ファイル（3.1.15節）
    DEFENDER_LOG_DIR = "defender_log_dir"  # MPLog・MPDetection（3.1.15節）
    POWERSHELL_HISTORY_DIR = "powershell_history_dir"  # PSReadLineの履歴（3.1.15節）
    WINDOWS_SEARCH_DIR = "windows_search_dir"  # Windows Searchの索引（3.1.15節）
    ACTIVITY_TIMELINE_DIR = "activity_timeline_dir"  # ActivitiesCache.db
    CRYPTNET_URL_CACHE_DIR = "cryptnet_url_cache_dir"
    WEB_LOG_DIR = "web_log_dir"  # IIS・HTTPERRのログ
    RDP_CACHE_DIR = "rdp_cache_dir"  # RDPクライアントのビットマップキャッシュ
    REMOTE_ACCESS_DIR = "remote_access_dir"  # リモート操作ツールのログ
    SRUM_DIR = "srum_dir"  # SRUDB.dat とそのトランザクションログ（3.1.8節）
    UAL_DIR = "ual_dir"  # UAL の Sum ディレクトリ（3.1.9節）
    FILE_COLLECTION = "file_collection"  # Runnerを持たない任意ファイル群（参照専用。6章・docs/mcp/06-evidence-access.md）
    DERIVED_FILES = "derived_files"  # アドホックの派生のジョブが書き出したファイル群（参照専用。3.1.10節）
    BROWSER_DIR = "browser_dir"  # ユーザーのブラウザのディレクトリ（Chromium系のUser Data・Firefox・Internet Explorer。3.1.11節）
    WINDOWS_DPAPI_DIR = "windows_dpapi_dir"  # ブラウザ復号のDPAPI・CNG鍵素材（補助入力。3.1.12節）
    UNALLOCATED_STRINGS = "unallocated_strings"  # NTFSの未使用のクラスタの文字列のTSV（参照専用。3.1.13節）
```

### 3.1.1 `ntfs_metadata_dir`（NTFSメタデータ一式）

`$MFT`・`$UsnJrnl:$J`・`$LogFile`・`$Secure:$SDS`・`$Boot`を1つのディレクトリにまとめた型とする。`$MFT`単体を収集した場合も、そのファイルを含むディレクトリを登録する（単一ファイル型の`mft_file`は設けない）。

ディレクトリ型とする理由は、**`$J`と`$LogFile`のフルパス再構築が`$MFT`を必要とする**ためである。USNレコードとログレコードは親ディレクトリを`(MFTエントリ番号, シーケンス番号)`でしか持たず、パス文字列へ解決するには同一ボリュームの`$MFT`が要る。一方でRunnerタスクの単位は`host × artifact × capability × runner`であり、`RunContext`が渡す`artifact_path`は1つに限られる（7章・8章）。`$J`を独立したアーティファクトとして登録すると、Runnerから`$MFT`へ到達する経路が構造的に存在しない。

| 役割       | 必須 | 供給するCapability              | 補助的に用いるCapability        |
| ---------- | ---- | ------------------------------- | ------------------------------- |
| `$MFT`     | ●    | `mft_entries` / `file_timeline` | `usn_journal` / `logfile_records` / `logfile_transactions`（パス・シーケンス番号の解決） |
| `$J`       |      | `usn_journal`                   | `mft_entries` / `file_timeline` / `logfile_transactions` |
| `$LogFile` |      | `logfile_records` / `logfile_transactions` | `usn_journal`（`$J`に無いUSNレコード） |
| `$SDS`     |      | `ntfs_security_descriptors` / `ntfs_security_aces` |                          |
| `$Boot`    |      | `volume_info`                   | `logfile_records` / `logfile_transactions` |

「補助的に用いる」列は、そのCapabilityの主入力ではないが、存在すれば解決できる情報が増えるファイルを示す。いずれも欠けていても失敗させず、解決できなかったことを由来カラムへ記録する。

- `mft_entries`・`file_timeline`は`$J`があればUsnJrnl Rewindにより削除済みディレクトリ配下のパスを復元する。無い場合は`path_source = unresolved`とする（10.6節）
- `logfile_records`・`logfile_transactions`は`$Boot`があればクラスタジオメトリからMFTエントリ番号を換算する。無い場合、FILEレコードを対象とするログレコードは`mft_entry_source = unresolved`とする（同）
- `logfile_records`・`logfile_transactions`は`$MFT`があれば、ログ内で割り当ても解放もされていないエントリのシーケンス番号を`$MFT`から取る。`logfile_transactions`と`usn_journal`の`LogFileUsnRunner`は`$MFT`と`$J`でパスを解決する（同）

補助入力はRunnerが**自分で読む**。Capability間に解析順序の依存を作らないためである（7章のタスク独立性。10.6節「解析順序を要求しない」）。

代替データストリーム（ADS）のファイル名表現は収集ツールごとに異なるため、Runnerは次の別名解決を共有ヘルパーとして持ち、個別Runnerへ重複実装しない。照合は大文字小文字を区別しない。

```text
$MFT      : $MFT
$J        : $J | $UsnJrnl$J | $UsnJrnl%3A$J | $UsnJrnl_$J | $Extend.$UsnJrnl_$J
$LogFile  : $LogFile
$SDS      : $SDS | $Secure$SDS | $Secure%3A$SDS | $Secure_$SDS
$Boot     : $Boot
```

`$MFT`以外は任意である。担当ファイルが存在しないRunnerは`E_INPUT_NOT_FOUND`で失敗させず、`W_INPUT_OPTIONAL_FILE_MISSING`を記録して0件で`completed`とする。ファイルが収集されていないことと解析が失敗したことを`status.json`上で区別するためである。

### 3.1.2 `memory_dir`（メモリイメージ一式）

メモリイメージ本体と、その解析に必要な同時収集ファイル（pagefile.sys等）を1つのディレクトリにまとめた型とする。イメージ単体を収集した場合も、そのファイルを含むディレクトリを登録する（単一ファイル型の`memory_image`は設けない）。

ディレクトリ型とする理由は`ntfs_metadata_dir`（3.1.1節）と同一である。**ページアウトされた領域の解決にはpagefile.sysが、VMwareスナップショットの解釈には`.vmsn`/`.vmss`が必要**であるが、Runnerタスクの`RunContext`が渡す`artifact_path`は1つに限られる（7章・8章）。これらを独立したアーティファクトとして登録すると、Runnerから到達する経路が構造的に存在しない。

| 役割              | 必須 | 内容                                                                    |
| ----------------- | ---- | ----------------------------------------------------------------------- |
| 主イメージ        | ●    | 物理メモリのダンプ。1ディレクトリにつき1つ                              |
| `.vmsn` / `.vmss` |      | VMwareスナップショットのメタデータ。主イメージが`.vmem`の場合は実質必須 |
| `pagefile.sys`    |      | ページファイル。スワップ層として解決に用いる                            |
| `swapfile.sys`    |      | 第2ページファイル（UWPアプリのスワップ）                                |
| `hiberfil.sys`    |      | ハイバネーションファイル。他に主イメージの候補が無ければ主イメージ（後述） |

#### 主イメージの決定規則

イメージ形式の判別自体はVolatility 3のstackerがマジックバイトで行うため（LiMEは`0x4C694D45`、VMwareは専用ヘッダ等）、拡張子は**ディレクトリ内のどのファイルを主イメージとして渡すか**の選択にのみ用いる。

1. companion（上表の`.vmsn` / `.vmss` / `pagefile.sys` / `swapfile.sys` / `hiberfil.sys`）を候補から除外する
2. 残る候補を次の優先度で層に分ける

   | 優先 | 拡張子                                                                                |
   | ---- | ------------------------------------------------------------------------------------- |
   | 1    | `.raw`                                                                                |
   | 2    | `.lime` / `.lime.compressed` / `.vmem`                                                |
   | 3    | `.mem` / `.bin` / `.dd` / `.img` / `.dmp` / `.dump` / `.core` / `.crash` / 拡張子なし |

3. 最上位の非空の層を採り、その層の候補がちょうど1件なら主イメージとする
4. どの層にも候補が無く、`metadata.swap_files`が挙げていない`hiberfil.sys`（名前は大文字小文字を区別しない）がちょうど1件あれば、それを主イメージとする（後述）。2件以上（Linuxでは`hiberfil.sys`と`HIBERFIL.SYS`が並びうる）なら`E_INPUT_AMBIGUOUS_MEMORY_IMAGE`とする
5. それ以外で0件なら`E_INPUT_NOT_FOUND`、2件以上なら`E_INPUT_AMBIGUOUS_MEMORY_IMAGE`とする。**優先度で暗黙に1件へ絞り込まない**。同一層に複数のイメージが同居する状態は収集ミスか複数投入のいずれかであり、黙って一方を選ぶと調査結果を誤らせる

AVML（microsoft/avml）はLiME形式で出力し`.avml`拡張子を用いないため、優先度2の`.lime`で受ける。

`--compress`付きで取得した`.lime.compressed`は名前に反してLiMEではなく**AVML独自形式（Snappy圧縮）**であり、Volatilityは専用の`AVMLLayer`で読む。ただしこのレイヤはsnappyの共有ライブラリをctypesで読み込むため、**解析ホストにsnappyが存在しない場合は解析できない**。Windowsには既定で存在せず、その場合Volatilityはレイヤ構成を諦めて生イメージとして解釈しようとし、最終的にシンボル解決の失敗として現れる（実測: `AVML file detected, but snappy library could not be found`をwarningとして出力した後、`Unsatisfied requirement ... symbol_table_name`で終了コード1）。

- 選択規則としては優先度2に残す。候補から外すと、圧縮イメージのみを含む`memory_dir`が`E_INPUT_NOT_FOUND`（イメージが見つからない）となり、実際の原因である「この環境では読めない形式」と区別できなくなる
- 文字列の抽出（`binary_strings`）はVolatilityを使わず自前で展開するので、snappyのライブラリが無くても読める（8章「圧縮されたメモリイメージの展開」）
- Volatilityのwarningは標準エラー出力に現れ、Runnerが失敗時のエラーメッセージへ含めるため、原因は利用者に伝わる
- 運用上は圧縮なしで取得するか、解析ホストのVolatility環境へsnappyを配置する

#### ページファイルのスワップ層順序

Volatility 3はPTEの`PageFileNumber`（4ビット）で参照先スワップ層を選ぶため、渡す順序がそのままページファイル番号になる。順序を誤ってもエラーにならず、**別ファイルの内容を読んで静かに誤った結果を返す**。

番号の正本はメモリイメージ自身の、カーネルのページファイルの表である。Windows 10 1507〜Windows 11 25H2では`MiSystemPartition.Vp.PagingFile[16]`（`_MI_VISIBLE_PARTITION`）の各要素が`_MMPAGING_FILE`を指し、`PageFileName`（`\??\C:\pagefile.sys`の形のフルパス）・4ビットの`PageFileNumber`・`Size`（ページ数）を持つ。Windows 7〜8.1には区画（partition）が無く、大域の配列`MmPagingFile[16]`の各要素が同じ`_MMPAGING_FILE`を指す（Windows 7 SP1 x86の標本で確認。Windows 8・8.1は未確認）。表は常駐する領域にあり、スワップ層なしで読める。2つのWindows 10の標本では、0が`\??\C:\pagefile.sys`、1が`\??\C:\swapfile.sys`（`WsSwapPagefile=1`）、2が名前の無い仮想ストア（`VirtualStorePagefile=1`。ファイルを持たない）だった。Windows 7の標本では0が`\??\C:\pagefile.sys`だけだった。レジストリの`PagingFiles`・`ExistingPageFiles`は`swapfile.sys`を挙げず、番号の出所にならない。判断の経緯はADR-0077・ADR-0078。

Runnerは表を読んだうえで、表の各要素を`memory_dir`のファイルへ次の規則で対応させる（表の読み方は8章「ページファイルの表」）。

1. `metadata.swap_files`（本章「metadata予約キー」）に要素のパスがあれば、そのファイルとする
2. 無ければ、パスのファイル名部分と同じ名前のファイル（大文字小文字を区別しない）とする。ただし同じファイル名の要素が表に2つ以上ある場合（`C:\pagefile.sys`と`D:\pagefile.sys`等）は、どれがどのファイルか決められないため対応させない
3. 名前の無い要素（仮想ストア）は対応させない

対応したファイルを番号の位置に置いてVolatilityへ渡す。対応するファイルの無い番号には空の位置を置き、後ろの番号をずらさない（8章「起動オプション」）。`swapfile.sys`だけを収集した場合も、表があれば1番として使える。

| 状況 | 扱い |
| ---- | ---- |
| 表に要素があるが、対応するファイルが無い | 空の位置を置く。収集していないことは失敗ではないため警告しない |
| `memory_dir`のページファイル（`pagefile.sys`・`swapfile.sys`と、`metadata.swap_files`に挙げたファイル）が、どの要素にも対応しない | 渡さずに`W_MEMORY_SWAP_FILE_UNMATCHED`を記録する。表のファイル名の重複で決められなかった場合も含む |
| `metadata.swap_files`のパスが表に無い、または値のファイルが`memory_dir`に無い | その対応を使わず、`W_MEMORY_SWAP_FILE_UNMATCHED`を記録する |
| 表を読めない（`MiSystemPartition`も`MmPagingFile`も無いシンボル、Windows XP・Vista等の対象外の版、壊れたイメージ） | 既定順序（`pagefile.sys`を0、`swapfile.sys`を1）で渡し、`W_MEMORY_SWAP_TABLE_UNREADABLE`を記録する。`pagefile.sys`が無く`swapfile.sys`だけの場合は番号を決められないため、スワップ層を構成せず`W_MEMORY_SWAP_INDEX_UNKNOWN`を記録する。`metadata.swap_files`は使わない |

`W_MEMORY_SWAP_FILE_UNMATCHED`の`details`には、表の全要素（番号・パス・サイズ）と対応しなかったファイル（名前・サイズ）を載せる。利用者はこれを見て`metadata.swap_files`を書く。

複数のドライブに同じ名前のページファイルを置くホストでは、`memory_dir`に同じ名前のファイルを並べられないため、収集時に名前を変える。このときは`metadata.swap_files`で表のパスとファイル名を対応させる。

```text
add-artifact --case-id IR-2024-001 --host-id WS01 --type memory_dir \
  --path D:/evidence/WS01/memory/ \
  --metadata '{"swap_files": {"C:\\pagefile.sys": "pagefile.sys", "D:\\pagefile.sys": "pagefile_d.sys"}}'
```

#### `hiberfil.sys`と休止状態の主イメージ

主イメージが次のどちらかなら、その`memory_dir`の主イメージは**休止状態の主イメージ**である。判断の経緯はADR-0228。

- 上の規則4で主イメージになった`hiberfil.sys`（署名の無いものも含む）
- 規則3で選んだファイルで、先頭4バイトが`HIBR`か`WAKE`のもの（`saved.dmp`のように別の名前を付けた休止状態ファイル）

| 解析 | 休止状態の主イメージの扱い |
| ---- | -------------------------- |
| MemProcFS（`mpfs_*`、`memprocfs.*`のアドホックのツール） | `hibr://file=<パス>`で開いて解析する（8章「MEMORY_DIRの処理方針（MemProcFS Runner）」） |
| Volatility（`vol_*`） | Volatility 3にハイバネーションファイルを解釈する層が無いので起動せず、タスクを`skipped`とする（8章「休止状態の主イメージ」） |
| Volatilityのアドホックのツール | 受理しない（`docs/mcp/06-evidence-access.md`「受理の条件」） |
| 文字列の抽出（`binary_strings`） | 展開して走査する。展開できなければタスクの失敗（8章「圧縮されたメモリイメージの展開」） |

他に主イメージがある`memory_dir`の`hiberfil.sys`は、companionのままである。Volatilityは解析せず`W_INPUT_UNSUPPORTED_COMPANION`を記録し、文字列の抽出だけが読む。両方を解析するには、`hiberfil.sys`を別の`memory_dir`として登録する。

### 3.1.3 `file_collection`（参照専用のファイル群）

`file_collection`は、Runnerが解析対象としないファイル群（攻撃者が残したスクリプト、Runner未対応のテキストログ等）をケースへ登録し、MCPの証拠ファイル参照の対象にするための型である。ディレクトリを指すものとし、単一ファイルを対象にする場合はそのファイルを含むディレクトリを登録する。

登録経路は次の2つがある。主たる用途は(a)であり、(b)はディスクイメージを取得しない収集運用のために設ける。

| 経路 | 生成方法                                                              | 想定シナリオ                                                             |
| ---- | --------------------------------------------------------------------- | ------------------------------------------------------------------------ |
| (a)  | `extract --path <glob>`（`--as-artifact-type`省略時の既定型。15.4節） | `disk_image`から、抽出プロファイルの対象外にあるファイルを個別に取り出す |
| (b)  | `add-artifact --type file_collection --path <dir>`（4.3節）           | ディスクイメージが存在しない収集（KAPE等）でのRunner未対応ファイル       |

(a)は`metadata.derived_from`を持ちどの`disk_image`のどのボリューム由来かを追跡できるが（15.7節）、(b)は持たない。この差は、MCPの証拠ファイル参照においてファイルシステムのタイムスタンプの正本（`mft_entries` / `file_timeline`）へ到達できるかどうかの差として現れる（`docs/mcp/06-evidence-access.md`）。

- どのCapabilityの`artifact_types`にも列挙せず、タスクを1件も生成しない（6章）
- `disk_image`と同じく「解析対象ではない正常な型」として扱い、`E_NO_ENABLED_RUNNER`を生成しない
- 登録・削除・差し替え・sha256計算・`operations_log.sqlite`記録は他の型と同一に扱う

### 3.1.4 `wmi_repository_dir`（CIMリポジトリ一式）

`C:\Windows\System32\wbem\Repository`配下の`OBJECTS.DATA`・`INDEX.BTR`・`MAPPING<n>.MAP`を1つのディレクトリにまとめた型とする。

ディレクトリ型とする理由は`ntfs_metadata_dir`（3.1.1節）と同一である。**3種のファイルは揃って初めて解析が成立し、単体ファイル型では成立しない**。RunnerタスクがRunContextへ渡す`artifact_path`は1つに限られるため（7章・8章）、`OBJECTS.DATA`だけを独立したアーティファクトとして登録すると、Runnerから索引と写像へ到達する経路が構造的に存在しない。

| 役割             | 必須 | 内容                                                            |
| ---------------- | ---- | --------------------------------------------------------------- |
| `OBJECTS.DATA`   | ●    | クラス定義とインスタンスの実体                                  |
| `INDEX.BTR`      | ●    | オブジェクトを名前空間・クラス・インスタンスで引くためのB木索引 |
| `MAPPING<n>.MAP` | ●    | 論理ページ番号を`OBJECTS.DATA`内の物理ページへ変換する写像      |

`ntfs_metadata_dir`と異なり**全ファイルが必須**であり、欠落は`W_INPUT_OPTIONAL_FILE_MISSING`ではなく`E_INPUT_NOT_FOUND`で失敗させる。索引は写像を経由してのみオブジェクト本体へ到達するため、1種でも欠けると1件のインスタンスも読み出せない。0件で`completed`とすると「WMI永続化が存在しなかった」と区別できなくなる。

本型は`wmi_subscriptions`と`ccm_recently_used_apps`の2Capabilityの入力となる（10.7節）。同一リポジトリの別名前空間・別クラスを見るものであり、どちらか一方の0件は他方の成否と関係しない。

`MAPPING<n>.MAP`の本数は固定しない。Windows Vista以降は`MAPPING1.MAP`〜`MAPPING3.MAP`の3本だが、XP世代は`MAPPING1.MAP`・`MAPPING2.MAP`と`MAPPING.VER`の構成であり3本目を持たない。Runnerはディレクトリを走査して`MAPPING<n>.MAP`に一致するファイルを番号順に集め、本数を前提に置かない。どれを使うかはファイル内のバージョン値で決まるため、Runner側で選別しない。

ファイル名の照合は大文字小文字を区別しない。収集ツールによっては小文字で保存されるため、case-sensitiveなファイルシステム上で大文字固定の名前を前提にすると確実に失敗する。

### 3.1.5 `amcache_dir`（Amcacheハイブ一式）

`C:\Windows\AppCompat\Programs\Amcache.hve`と、そのトランザクションログ`Amcache.hve.LOG1` / `.LOG2`を1つのディレクトリにまとめた型とする。Windows 11 26H1以降のホストでは、同じディレクトリのSQLiteデータベース（`Inventory*.db`ほかの`*.db`と、それぞれの`-wal`・`-journal`）も含む。26H1以降は、ハイブの`Root\Inventory*`のキーに代わってこれらのデータベースに記録される

ディレクトリ型とする理由は`ntfs_metadata_dir`（3.1.1節）と同一である。Amcacheハイブは稼働中のホストで更新され続けるためdirtyな状態で採取されやすく、**最後にフラッシュされて以降の変更はハイブ本体ではなくトランザクションログにのみ存在する**。AmcacheParserはハイブと同一ディレクトリにあるログを既定でリプレイするが（15.4節「レジストリのトランザクションログ」）、RunnerタスクがRunContextへ渡す`artifact_path`は1つに限られるため（7章・8章）、ハイブ単体を型とするとログをRunnerへ届ける経路が構造的に存在しない。

- ハイブ本体`Amcache.hve`は必須とし、存在しない場合は`E_INPUT_NOT_FOUND`で失敗させる。Runnerはディレクトリ内を**名前で**解決し、「ディレクトリ内の唯一のファイル」を前提としない。ファイル名の照合は`wmi_repository_dir`（3.1.4節）と同じく大文字小文字を区別しない
- トランザクションログは任意とし、欠落は`E_INPUT_NOT_FOUND`としない。クリーンなハイブはログなしで完全に解析できるためである。dirtyなハイブにログが無い場合はAmcacheParserが解析を中止するため、Runnerがハイブヘッダから判定して`W_REGISTRY_DIRTY_HIVE_NO_LOGS`を記録し、解析可能なハイブが1つも残らない場合は`E_INPUT_DIRTY_HIVE_NO_LOGS`で失敗させる（14章「warning code定義（レジストリ系Runner）」）
- データベースは任意とする。26H1より前のホストには無い。AmcacheParserはハイブと同じディレクトリのデータベースも読む。Runnerがその出力をどこまで格納するかは8章「AmcacheParserのデータベースと古い形式」
- `artifact_path`がファイルを指す場合は、それ自体をハイブとして扱う。トリアージ収集ではハイブ単体で提供されることがあり、登録時に構造を検証するのは差し替え時のみ（4.4節）であるため、Runnerは受け取ったパスの実体に従う

### 3.1.6 `recycle_bin_dir`（ごみ箱の管理ファイル）

ごみ箱へ移されたファイルの元のパス・サイズ・削除時刻を記録した管理ファイルを集めた型とする。対象は次の2形式である（10.5節「recycle_bin_entries」）。

| 形式    | Windows                          | 所在                                                                 |
| ------- | -------------------------------- | -------------------------------------------------------------------- |
| `$I`    | Vista以降                        | `\$Recycle.Bin\<SID>\$I<6文字><元の拡張子>`。削除1件ごとに1ファイル |
| `INFO2` | NT・2000・XP（NTFS）、95・98・ME（FAT32） | `\Recycler\<SID>\INFO2`、`\Recycled\INFO2`。ごみ箱1つに1ファイル   |

中身のファイル（`$R…`、`INFO2`形式では`D<ドライブ文字><番号><元の拡張子>`）は本型に含めない。Runnerは管理ファイルだけを読み、中身が要る場合はアドホックに取り出す（15.4節）。

- ディレクトリを指すほか、管理ファイル1つを指してもよい（`amcache_dir`と同じく、Runnerは渡されたパスの実体に従う）。1つのファイルは、名前が`INFO2`（大文字小文字を区別しない）なら`INFO2`形式、それ以外の名前なら`$I`形式として読む
- Runnerは入力を再帰的に走査し、名前が`$I`で始まるファイルと`INFO2`という名前のファイルを読む。照合は大文字小文字を区別しない。それ以外のファイル（`$R…`・`desktop.ini`等）は読まない
- **SIDは管理ファイルの親ディレクトリ名から取る。** 親ディレクトリ名がSIDの形（`S-1-`に続いて数字と`-`だけからなる）のときだけそれを使い、そうでなければnullとする。extractは`<SID>/$I…`の構成で出力する（15.4節）。ファイル単位で収集されて親ディレクトリがSIDでない場合も、解析はそのまま行う
- 管理ファイルが1つも無い入力は`E_INPUT_NOT_FOUND`としない。ごみ箱が空であることは正常であり、0件で`completed`とする

### 3.1.7 `recentfilecache_dir`（RecentFileCache）

`C:\Windows\AppCompat\Programs\RecentFileCache.bcf`を収めた型とする。互換性ライブラリ（`ae*.dll`）が6.1系のWindows 7・Server 2008 R2だけが作るファイルであり、Windows 8以降とKB2952664を適用したWindows 7では`Amcache.hve`に置き換わる（10.4節「recentfilecache_entries」）。

- ディレクトリを指すほか、ファイル1つを指してもよい。ファイルを指す場合は名前によらずそれを読む
- ディレクトリの場合は再帰的に走査し、拡張子が`.bcf`のファイルを読む（大文字小文字を区別しない）
- 対象のファイルが1つも無いディレクトリは`E_INPUT_NOT_FOUND`とする。`recycle_bin_dir`と違い、この型を登録したのに読むものが無いことは収集の誤りである

### 3.1.8 `srum_dir`（SRUM）

`C:\Windows\System32\sru\`の中身（`SRUDB.dat`と、そのトランザクションログ`SRU*.log`・`SRUtmp.log`、チェックポイント`SRU.chk`、予約ログ`SRUres*.jrs`、`SRUDB.jfm`）をまとめた型とする（10.8節）。ログの適用には同じ時点のデータベースとログが揃っている必要があるため、ディレクトリ単位で収集する。

- ディレクトリを指すほか、`SRUDB.dat`1つを指してもよい。ファイルを指す場合は名前によらずそれを読み、ログは使わない（8章「ESEのトランザクションログの適用（SRUM・UAL・IEのWebCache）」）
- ディレクトリの場合は再帰的に走査し、`SRUDB.dat`という名前のファイルを読む（大文字小文字を区別しない）
- 対象のファイルが1つも無いディレクトリは`E_INPUT_NOT_FOUND`とする

### 3.1.9 `ual_dir`（UAL）

Windows Serverの`C:\Windows\System32\LogFiles\Sum\`の中身（年ごとのデータベース`Current.mdb`・`{GUID}.mdb`、`SystemIdentity.mdb`と、それらのトランザクションログ`Svc*.log`・チェックポイント`Svc.chk`・予約ログ`Svcres*.jrs`・`*.jfm`）をまとめた型とする（10.9節）。役割の名前の解決に`SystemIdentity.mdb`が要り、ログの適用には同じ時点のデータベースとログが要るため、ディレクトリ単位で収集する。

- ディレクトリを指すほか、`.mdb`1つを指してもよい。ファイルを指す場合は名前によらずそれを読み、ログは使わない（8章「ESEのトランザクションログの適用（SRUM・UAL・IEのWebCache）」）
- ディレクトリの場合は再帰的に走査し、拡張子が`.mdb`のファイルを読む（大文字小文字を区別しない）。各ファイルの種類はテーブルで決める（10.9節「データベースとテーブル」）
- 対象のファイルが1つも無いディレクトリは`E_INPUT_NOT_FOUND`とする

### 3.1.10 `derived_files`（派生のジョブが書き出したファイル群）

MCPの`start_adhoc_derivation`のジョブが、登録済みのアーティファクトから書き出したファイルを登録する派生型である（`docs/mcp/06-evidence-access.md`「Volatilityによるファイルのダンプ」「ファイルの範囲の切り出し」、ADR-0092・ADR-0168）。何から何を書き出したかは型ではなく`derived_from`が表す。

| 入力のアーティファクト                         | 書き出すもの                                                                 |
| ---------------------------------------------- | ---------------------------------------------------------------------------- |
| `memory_dir`                                   | Volatilityが書き出したファイル（`dumpfiles`のファイル、`pedump`のPE、`vadinfo`の領域、`memmap`のプロセスのメモリ） |
| `disk_image`と`memory_dir`を除く型（抽出による派生アーティファクトを含む） | その中の1つのファイルの、指定した範囲のバイト列（`carve.range`）             |

- 表はファイルを直接指すジョブの入力の例である。`input_ref`のジョブでは入力のアーティファクトは値の出所であり、型の制限を当てない（`docs/mcp/06-evidence-access.md`「入力の参照（`input_ref`）」）
- 派生のジョブ1回が1件になる。ディレクトリを指し、直下にそのジョブが書き出したファイルだけを持つ。登録した後は変わらない
- 生成経路は派生のジョブだけで、`add-artifact`では登録できない（4.8節）
- `metadata.path_base: case_root`と、`derived_from`（入力のアーティファクトの`artifact_id`・`operation_id`・`tool`・`args`。ファイルを入力にしたジョブは`path`も）を持つ。`partition`は持たない
- `derived_from.artifact_id`は同じホストのアーティファクトを指す。`derived_files`を入力にした`derived_files`を作れる（派生の連鎖）。入力を削除・差し替えすると、そこから派生したものは連鎖の先まで削除する（4.8節）
- `file_collection`と同じく、どのCapabilityの`artifact_types`にも列挙せず、タスクを生成せず、`E_NO_ENABLED_RUNNER`を生成しない。MCPの証拠ファイル参照の対象になる
- ツールが出した行（元のファイル名・プロセスとダンプしたファイルの対応、切り出した範囲）は、アーティファクトの外のダンプのマニフェストに置く（9章「`dumped/`」）

### 3.1.11 `browser_dir`（ブラウザのディレクトリ）

ユーザーのブラウザのディレクトリ（Chromium系の`User Data`、Operaの`Opera Stable`等、Firefoxの`Firefox`のディレクトリ。Firefoxはローミングとローカルの2つ。プロファイルの外にキャッシュを置くChromium系（WindowsのOpera、Linuxの`~/.cache`）はそのディレクトリも。Internet Explorerの`WebCache`・`History`・`Temporary Internet Files`・`Cookies`のディレクトリ）を、ユーザーのホームからの相対パスを保ってまとめた型とする（10.11節）。抽出では、ユーザーごとに`<username>/`の下へ、ホームからの相対パスのまま木ごと複製する（15.4節「木の複製（per_user_trees）」）。

```text
browser_dir/
├── Leroy Jenkins/
│   └── AppData/
│       ├── Local/Google/Chrome/User Data/
│       │   ├── Local State
│       │   ├── Default/History …
│       │   └── Profile 1/History …
│       ├── Local/Mozilla/Firefox/
│       │   └── Profiles/dbwuvf2f.default/cache2/…   （ローカルのプロファイル）
│       └── Roaming/Mozilla/Firefox/
│           ├── profiles.ini
│           └── Profiles/dbwuvf2f.default/places.sqlite …
└── alice/
    └── .mozilla/firefox/…              （Linux）
```

- ディレクトリを指す。再帰的に走査し、Chromiumのプロファイル（`Preferences`を持つディレクトリ）とFirefoxのプロファイル（`prefs.js`または`places.sqlite`を持つディレクトリ）と、それぞれのローカルのプロファイル（キャッシュだけを持つディレクトリ）を見つける（10.11節「プロファイルとブラウザ」）
- ブラウザの種類（Chrome・Edge等）は、ユーザーのディレクトリからの相対パスで決める。収集キットで集めたディレクトリを`add-artifact`で登録する場合は、`<username>/`の下にホームからの相対パスを保った形で置く。他の形でも読めるが、`browser`はnullになる
- Internet Explorerのファイル（`WebCacheV*.dat`・`index.dat`）は、プロファイルではなくユーザーのディレクトリ（最初の階層）からの相対パスで探す（10.11節「Internet ExplorerのWebCacheとindex.dat」）
- プロファイルが1つも無く、Internet Explorerのファイルも無いディレクトリは`E_INPUT_NOT_FOUND`とする
- キャッシュ・LevelDB等、Runnerが読まないファイルも含めて持つ。MCPの証拠ファイル参照の対象になる

### 3.1.12 `windows_dpapi_dir`（WindowsのDPAPI・CNG鍵素材）

同じホスト・同じ取得時点の`browser_dir`を復号するときに使う、WindowsのDPAPIとChromeのCNG KSPのファイルを、元の絶対パスからドライブ文字を除いた構成のまま1つにまとめた補助型である（ADR-0120）。1ボリューム・スナップショットにつき1件とし、extract由来では`metadata.derived_from`のdisk imageとpartitionで対応する`browser_dir`を決める。次を持つ。

```text
windows_dpapi_dir/
├── Windows/System32/config/{SYSTEM,SECURITY}[.LOG1/.LOG2]
├── Windows/System32/Microsoft/Protect/S-1-5-18/…
├── Windows/ServiceProfiles/LocalService/AppData/Roaming/Microsoft/Crypto/Keys/…
├── ProgramData/Microsoft/Crypto/{Keys,SystemKeys}/…
└── Users/<username>/AppData/Roaming/Microsoft/Protect/<SID>/…
```

- ディレクトリを指す。SYSTEM・SECURITYとそのログ、SYSTEM・ユーザーのProtect、3つのCNG鍵ストアは、存在するものを読む。古いWindowsやApp-Bound Encryptionを使わないホストでは一部が無いことが正常であり、個々の欠落だけでは登録・抽出を失敗させない
- ユーザーのProtectは`Users/<username>/`とSIDのディレクトリをともに保つ。extractは`metadata.user_map`を生成し、秘密ファイルのユーザー名、`browser_dir`の先頭のユーザーディレクトリ、SIDを対応させる（15章）
- Capabilityの入力ではなく、Runnerタスクを生成しない。`disk_image`・`file_collection`・`derived_files`と同じく、対応Runnerが無いことを`E_NO_ENABLED_RUNNER`としない。`--secrets`を指定したときだけ、Schedulerが同じホストのブラウザ復号の補助入力として完全性を検証して読む（7章）
- 復号したDPAPIマスターキー・CNG鍵・ブラウザ鍵をこのアーティファクトやケースへ書き戻さない。アーティファクトのファイルはMCPの証拠ファイル参照の対象になる

### 3.1.13 `unallocated_strings`（未確保領域の文字列）

`disk_image`のNTFSのボリュームの未使用のクラスタから、extractの生成型ターゲット`generate: unallocated_strings`が取り出した文字列のTSVを持つ派生型である（15.4節「未確保領域の文字列」、ADR-0156）。

- ボリュームごとに1件。ディレクトリを指し、直下に`strings-ascii.tsv`・`strings-utf16le-ascii.tsv`（行の形は10.10節と同じで、オフセットはボリューム上のバイト位置）と、走査した区間の表`segments.tsv`を持つ
- 生成経路は`extract`だけで、`add-artifact`では登録できない（4.8節）
- `file_collection`・`derived_files`と同じく、どのCapabilityの`artifact_types`にも列挙せず、タスクを生成せず、`E_NO_ENABLED_RUNNER`を生成しない。MCPの証拠ファイル参照の対象になり、`search_strings`は2つのTSVを文字列のTSVとして読む（`docs/mcp/06-evidence-access.md`「`search_strings`」）

### 3.1.14 `collection_dir`（収集ツールの出力）

収集ツールが集めたファイルを、ドライブごとのフォルダーに元のパスのまま置いた出力（収集レイアウトは15.13節）である。ディスクイメージと同じく**容器**であり、`extract`が派生アーティファクトを作る。どのCapabilityの`artifact_types`にも列挙せず、タスクを生成せず、`E_NO_ENABLED_RUNNER`を生成しない。`sha256`と整合性表はほかのディレクトリ型と同じである。`disk_image`と違い、MCPの証拠ファイル参照の対象になる。

### 3.1.15 `scheduled_tasks_dir`・`defender_log_dir`・`powershell_history_dir`

Juntei（ADR-0294）が読むファイルの型である。いずれもディレクトリを指し、ボリュームのルートからの相対パスを保って置く。

| 型                       | 中身                                                                                             |
| ------------------------ | ------------------------------------------------------------------------------------------------ |
| `scheduled_tasks_dir`    | タスクの定義。`Windows/System32/Tasks`のXML、`Windows/Tasks`の`.job`             |
| `defender_log_dir`       | Microsoft Defenderの`Support`フォルダーの`MPLog-*.log`・`MPDetection-*.log`                      |
| `powershell_history_dir` | 各利用者のPSReadLineの履歴（`*_history.txt`）                                                    |

`windows_search_dir`・`activity_timeline_dir`・`cryptnet_url_cache_dir`・`web_log_dir`もJunteiが読む型である（ADR-0298）。同じくボリュームのルートからの相対パスを保って置く。

| 型                       | 中身                                                                                  |
| ------------------------ | ------------------------------------------------------------------------------------- |
| `windows_search_dir`     | `ProgramData/Microsoft/Search/Data/Applications/Windows`の`Windows.edb`とログ、または`Windows.db`・`Windows-gather.db` |
| `activity_timeline_dir`  | 各利用者の`ActivitiesCache.db`と`-wal`・`-shm`                                       |
| `cryptnet_url_cache_dir` | `CryptnetUrlCache`の`MetaData`と`Content`                                             |
| `web_log_dir`            | IISのログ（W3C、HTTPERR）。ローテーションで`.gz`にしたものを含む                       |

`rdp_cache_dir`もJunteiが読む型である（ADR-0301）。同じくボリュームのルートからの相対パスを保って置く。中身は各利用者の`Terminal Server Client/Cache`の`Cache????.bin`と`bcache*.bmc`である。

`remote_access_dir`もJunteiが読む型である（ADR-0307）。同じくボリュームのルートからの相対パスを保って置く。中身はリモート操作ツールのログとScreenConnectの`user.config`で、場所は10章10.22節のとおりである。

### 3.1.16 `onedrive_dir`（OneDriveの同期の記録と動作ログ）

各利用者の`AppData/Local/Microsoft/OneDrive`の`settings`と`logs`を、利用者のホームからの相対パスを保って置いた型である（10.14節、ADR-0295）。ディレクトリを指す。OneDriveのフォルダー1つを指してもよい。

Capabilityは`onedrive_items`・`onedrive_deletions`・`onedrive_logs`である。

- `SyncEngineDatabase.db`・`SafeDelete.db`は`-wal`・`-journal`とともに置く
- `general.keystore`・`ObfuscationStringMap.txt`はログの難読化を戻すための鍵と対応表で、ログと同じ場所に置く

### 3.1.17 `bits_dir`（BITSのキュー）

`%ProgramData%\Microsoft\Network\Downloader`のファイル（`qmgr.db`とESEのログ、または`qmgr0.dat`・`qmgr1.dat`）を置くディレクトリである（10.15節、ADR-0297）。Capabilityは`bits_jobs`である。

### 3.1.18 `office_macro_dir`（Officeの起動時のファイル）

Wordの`STARTUP`と`Normal.dotm`、Excelの`XLSTART`、`AddIns`、Outlookの`VbaProject.OTM`を、ボリュームのルートからの相対パスを保って置くディレクトリである（10.18節、ADR-0302）。Outlookがメールの編集に使う`Templates/NormalEmail.dotm`も置く。これは中のVBAが自動で動くかを確認できていないので、起動時のファイル（`file_collection`に取る永続化のファイル）には含めない。調べたい他のOfficeの文書を置いてもよい。Capabilityは`office_vba_modules`である。

### 3.1.19 `windows_notification_dir`（Windowsの通知のデータベース）

利用者ごとの`%LocalAppData%\Microsoft\Windows\Notifications`の`wpndatabase.db`を、`-wal`・`-shm`・`-journal`とともに`<username>/`に置くディレクトリである（10.20節、ADR-0304）。Capabilityは`windows_notifications`と`windows_notifications_removed`である。

### 3.1.20 `pca_dir`（Program Compatibility Assistantのログ）

Windows 11 22H2以降の`%SystemRoot%\appcompat\pca`の`PcaAppLaunchDic.txt`と`PcaGeneralDb*.txt`を置くディレクトリである（10.21節、ADR-0306）。Capabilityは`pca_entries`である。

### 3.1.21 `outlook_dir`（Outlookのメール）

OutlookのPST・OSTを置くディレクトリである。ディスクイメージから取り出したものはボリュームからの相対パスを保つ。単独のMSG・OFTも登録できる（10.23節、ADR-0309）。Capabilityは`outlook_items`と`outlook_attachments`である。

## 3.2 Capability

「何の情報を取り出すか」を表す中間抽象。ArtifactTypeとは独立して定義する。`atoami/vocabulary.py`の`Capability` enumとして実装済みであり（3.2.1節）、config.yamlのcapabilityキーはPydanticで自動検証される。

```python
class Capability(StrEnum):
    # Memory: プラグインカタログ（10.1節）の全Capability（vol_*）を、カタログの順でここに加える
    # SRUM: テーブルカタログ（10.8節）の全Capability（srum_*）をカタログの順に加え、続けて SRUM_ID_MAP = "srum_id_map"・SRUM_OTHER_RECORDS = "srum_other_records" を加える
    # Browser: カタログ（10.11節）の全Capability（chromium_*・firefox_*）をカタログの順に加える
    # MemProcFS: カタログ（10.12節）の全Capability（mpfs_*）をカタログの順に加える
    # EventLog
    EVENT_TIMELINE = "event_timeline"
    EVENT_LOG_COVERAGE = "event_log_coverage"  # .evtx 1ファイルごとの読めた範囲と番号・時刻の比較
    # Registry
    REGISTRY_ENTRIES = "registry_entries"  # RECmdによる多種情報（category別）。ShimCacheを含む
    AMCACHE_FILE_ENTRIES = "amcache_file_entries"  # AmcacheParserのファイルの項目（10.3節）
    AMCACHE_DRIVER_BINARIES = "amcache_driver_binaries"
    AMCACHE_DEVICE_CONTAINERS = "amcache_device_containers"
    AMCACHE_DEVICE_PNPS = "amcache_device_pnps"
    AMCACHE_DRIVER_PACKAGES = "amcache_driver_packages"
    # WMI
    WMI_SUBSCRIPTIONS = "wmi_subscriptions"  # CIMリポジトリのWMI永続化イベントサブスクリプション
    CCM_RECENTLY_USED_APPS = "ccm_recently_used_apps"  # 同リポジトリのSCCMソフトウェアメータリング実行痕跡
    # Execution
    PREFETCH_EXECUTION = "prefetch_execution"
    RECENTFILECACHE_ENTRIES = "recentfilecache_entries"  # RecentFileCache.bcf のパス（1パス1行）
    # Access
    LNK_ACCESS = "lnk_access"
    JUMPLIST_ACCESS = "jumplist_access"
    SHELLBAG_ACCESS = "shellbag_access"  # NTUSER.DAT / UsrClass.dat の BagMRU（1値1行）
    RECYCLE_BIN_ENTRIES = "recycle_bin_entries"  # ごみ箱の$I・INFO2（1削除1行）
    SCHEDULED_TASKS = "scheduled_tasks"  # タスクの定義ファイル（10.13節）
    DEFENDER_LOG_ENTRIES = "defender_log_entries"  # MPLog・MPDetectionの記録（10.13節）
    POWERSHELL_HISTORY = "powershell_history"  # PSReadLineの履歴（10.13節）
    ONEDRIVE_ITEMS = "onedrive_items"  # OneDriveの同期データベースの項目（10.14節）
    ONEDRIVE_DELETIONS = "onedrive_deletions"  # SafeDelete.dbの削除の記録
    ONEDRIVE_LOGS = "onedrive_logs"  # OneDriveの動作ログ（ODL）
    BITS_JOBS = "bits_jobs"  # BITSのジョブ（10.15節）
    OFFICE_VBA_MODULES = "office_vba_modules"  # OfficeのVBAのモジュール（10.18節）
    WINDOWS_NOTIFICATIONS = "windows_notifications"  # Windowsの通知（10.20節）
    WINDOWS_NOTIFICATIONS_REMOVED = "windows_notifications_removed"  # -walの適用で無くなる通知（10.20節）
    PCA_ENTRIES = "pca_entries"  # PCAのログの記録（10.21節）
    OUTLOOK_ITEMS = "outlook_items"  # Outlookの項目（10.23節）
    OUTLOOK_ATTACHMENTS = "outlook_attachments"  # Outlookの添付の一覧
    SEARCH_INDEX_ITEMS = "search_index_items"  # Windows Searchの索引の項目（10.16節）
    ACTIVITY_TIMELINE = "activity_timeline"  # Windowsタイムラインの活動
    CRYPTNET_URL_CACHE = "cryptnet_url_cache"  # CryptoAPIのURLキャッシュ
    WEB_ACCESS_LOGS = "web_access_logs"  # IIS・HTTPERRの要求
    RDP_CACHE_TILES = "rdp_cache_tiles"  # RDPのビットマップキャッシュのタイル
    RDP_CACHE_TEXT = "rdp_cache_text"  # そのタイルからOCRで読んだ行
    REMOTE_ACCESS_LOGS = "remote_access_logs"  # リモート操作ツールの接続・転送・コマンドの記録（10.22節）
    # Disk / Filesystem
    FILE_TIMELINE = "file_timeline"
    MFT_ENTRIES = "mft_entries"
    USN_JOURNAL = "usn_journal"  # $UsnJrnl:$J の変更ジャーナル
    LOGFILE_TRANSACTIONS = "logfile_transactions"  # $LogFile から組み立てたファイル操作のイベント
    LOGFILE_RECORDS = "logfile_records"  # $LogFile のログレコード（1 LSN 1行）
    NTFS_SECURITY_DESCRIPTORS = "ntfs_security_descriptors"  # $Secure:$SDS のセキュリティ記述子
    NTFS_SECURITY_ACES = "ntfs_security_aces"  # 同記述子のACE（1 ACE 1行）
    VOLUME_INFO = "volume_info"  # $Boot のジオメトリ・ボリュームシリアル
    # UAL（10.9節）
    UAL_CLIENT_ACCESS = "ual_client_access"  # CLIENTS（親）と日ごとのアクセス回数（子）
    UAL_ROLE_ACCESS = "ual_role_access"
    UAL_DNS = "ual_dns"
    UAL_VIRTUAL_MACHINES = "ual_virtual_machines"
    UAL_SYSTEM_IDENTITY = "ual_system_identity"
    UAL_CHAINED_DATABASES = "ual_chained_databases"
    # Strings（10.10節）
    BINARY_STRINGS = "binary_strings"  # バイナリのファイルの文字列（1文字列1行）。pstringsで抽出
```

`usn_journal`・`logfile_transactions`は、いずれも「ファイルシステムに何が起きたか」を記録するイベント指向Capabilityであるが統合しない。両者の識別子はそれぞれUSN（ジャーナル内オフセット）とLSN（ログシーケンス番号）であり、単一テーブルに畳むとどちらか一方が必ずNULLになる。SQLiteはUNIQUEインデックス内のNULLを互いに異なる値として扱うため（8章）、統合すると**両Capabilityの重複検知が同時に機能しなくなる**。横断的な取得はMCPの`query_by_intent`がタグ解決で対象Capabilityを選び、Capability単位のレコードをまとめて返す（`docs/mcp/02-query-contract.md`）。**単一の時刻順シーケンスへマージするクロスアーティファクトタイムラインは未確定であり、ツールとして存在しない**（同章「クロスアーティファクトタイムライン（未確定）」・`docs/mcp/05-open-issues.md`）。両Capabilityの時系列を突き合わせる必要がある場合は、呼び出し側が`query_by_intent`または個別の`query_records`の結果を時刻で並べる。

### 3.2.1 語彙enumの単一定義（`vocabulary.py`）

`ArtifactType`（3.1節）・`Capability`（3.2節）・`HostOS`は、`atoami/vocabulary.py`に**それぞれ1回だけ**定義する。同じ値集合を表す`Literal`や素の`str`を他のモジュールへ置いてはならない。`config.yaml`・抽出プロファイル（15.4節）・`mcp.yaml`のPydantic検証は、いずれもこのenumを型として用いる。Runnerエントリの`run_on`（実行環境、5章）は解析対象ホストのOSとは別の概念だが、値集合が同じであるため`HostOS`を型として用いる。

`core/case.py`ではなく独立したモジュールに置く理由は、語彙の利用者が`core/case.py`を必要としないためである。`config.py`・`extract/profile.py`・`runners/schema.py`はいずれも語彙だけを必要とし、case manifestのYAML入出力・sha256計算・正規化を引く筋合いがない。とりわけ`runners/schema.py`は`core`を一切importしない宣言専用モジュールであり、ここへ`core.case`依存を持ち込むとRunnerのimport規約（8章）の境界が曖昧になる。`vocabulary.py`はパッケージ内の何もimportしないため、どこから引いても循環が発生しない（`atomic_io.py`と同じ理由づけである）。

**Memory系Capability（`vol_*`）のメンバーは、プラグインカタログの`capabilities.yaml`（10.1節）から生成する。** 数十あるCapability名をenumとカタログの2か所へ書くと、片方だけの更新で食い違うためである。`vocabulary.py`は、パッケージ内のPythonモジュールをimportしない規約を保ったまま、同じパッケージのデータファイルであるカタログを読み、Memory系以外のメンバーとカタログのCapability名から`Capability`を組み立てる。メンバーの名前は値を大文字にしたものとする（`vol_windows_processes` → `VOL_WINDOWS_PROCESSES`）。Memory系のメンバーを名前で参照するコードは持たない（`VolatilityRunner`はCapabilityを値として扱う）。

**SRUM系Capability（`srum_*`）のメンバーも、同じ方法でテーブルカタログ（`atoami/runners/srum/catalog.yaml`、10.8節）から加える。** カタログに載らない`srum_id_map`・`srum_other_records`は、カタログのCapabilityの後に固定で加える。

**ブラウザ系Capability（`chromium_*`・`firefox_*`）のメンバーも、同じ方法でカタログ（`atoami/runners/browser/catalog.yaml`、10.11節）から加える。**

**MemProcFS系Capability（`mpfs_*`）のメンバーも、同じ方法でカタログ（`atoami/runners/memory/memprocfs_catalog.yaml`、10.12節）から加える。**

本章3.1節・3.2節のコードブロックと実装の一致は、名前・値・順序までテストで検証する（14章）。Memory系はカタログとの一致を検証する。片方だけを更新するとテストが落ちるため、値集合の齟齬が黙って通ることはない。設計書が正本であり、テストは実装が正本へ追従していることを確かめる向きに読む。

新しいCapabilityを追加する場合は、`08-runner-contract.md`「Capability追加時の読み取り側実装ポイント」も併せて確認すること（`normalized.sqlite`読み取り側のルックアップテーブル・分岐登録が別途必要）。

## 3.3 CaseManifest

アーティファクトとホストは`Case → Host → Artifact`の階層で管理する。アーティファクトは必ずいずれかの`host_id`に属し、`host_id`と`artifact_id`の組み合わせで一意に識別される。

CaseManifestの入力元は固定しない。CLI、API、Watcherから受け取った入力をCase Managerが正規化し、共通の検証フローを通して生成する。生成されたmanifestはcanonical case.yamlとしてケースディレクトリに保存し、以降の解析処理はこのcanonical manifestのみを参照する。

```python
class ArtifactEntry(BaseModel):
    artifact_id: str
    type: ArtifactType
    path: Path
    sha256: str  # 登録時にCase Managerが計算・記録する
    registered_at: datetime
    metadata: dict = Field(default_factory=dict)


class HostOS(str, Enum):
    WINDOWS = "windows"
    LINUX = "linux"


class HostEntry(BaseModel):
    host_id: str
    hostname: Optional[str] = None
    os: HostOS
    artifacts: list[ArtifactEntry] = Field(default_factory=list)


class CaseManifest(BaseModel):
    schema_version: str = "1.0"
    case_id: str
    name: str
    creation_operation_id: str  # ケースを作成したoperationのID。以後変更しない
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    description: Optional[str] = None
    hosts: list[HostEntry] = Field(default_factory=list)
```

### case.yaml（canonical）正式フォーマット

`case.yaml`はCase Managerが保存する正規化済みmanifestであり、再実行・監査・差分判定の基準とする。

| パス                                | 型                      | 必須 | 説明                                                                                     |
| ----------------------------------- | ----------------------- | ---- | ---------------------------------------------------------------------------------------- |
| `schema_version`                    | string                  | 必須 | スキーマバージョン（例: `1.0`）                                                          |
| `case_id`                           | string                  | 必須 | ケース識別子                                                                             |
| `name`                              | string                  | 必須 | ケース名                                                                                 |
| `creation_operation_id`             | string                  | 必須 | ケースを作成したoperationの`operation_id`。作成時に一度だけ付与し、以後変更しない        |
| `created_at`                        | datetime(UTC)           | 必須 | ケース作成時刻                                                                           |
| `updated_at`                        | datetime(UTC)           | 必須 | ケース定義の最終更新時刻                                                                 |
| `description`                       | string/null             | 任意 | ケース説明                                                                               |
| `hosts`                             | list[object]            | 必須 | ホスト配列                                                                               |
| `hosts[].host_id`                   | string                  | 必須 | ホスト識別子（ケース内一意）                                                             |
| `hosts[].hostname`                  | string/null             | 任意 | ホスト名                                                                                 |
| `hosts[].os`                        | enum(`windows`,`linux`) | 必須 | 対象OS                                                                                   |
| `hosts[].artifacts`                 | list[object]            | 必須 | アーティファクト配列                                                                     |
| `hosts[].artifacts[].artifact_id`   | string                  | 必須 | アーティファクト識別子（`host_id`内一意）                                                |
| `hosts[].artifacts[].type`          | ArtifactType            | 必須 | アーティファクト種別                                                                     |
| `hosts[].artifacts[].path`          | string                  | 必須 | 入力パス（既定は絶対パス。`metadata.path_base=case_root`のときはケースディレクトリ相対） |
| `hosts[].artifacts[].sha256`        | string                  | 必須 | 完全性検証用ハッシュ                                                                     |
| `hosts[].artifacts[].registered_at` | datetime(UTC)           | 必須 | 登録時刻                                                                                 |
| `hosts[].artifacts[].metadata`      | object                  | 任意 | 補助メタデータ（未指定時は空object）                                                     |

`case_id`の読み出し規約:

- 読み出し時に`case_id`が当該`case.yaml`を含むディレクトリ名と一致することを検証し、不一致は`E_CASE_SCHEMA_INVALID`（4.9節）で拒否する。ケースの所在は`{cases_dir}/{case_id}/`であり（4.1節）、各コマンドは要求された`case_id`からディレクトリを解決する。別の`case_id`を名乗るマニフェストはコピーまたは手編集でしか生じず、読み込めば別調査のhost・artifact・sha256を当該ケースの定義として提示する一方、隣に書かれる結果・`status.json`・監査ログはディレクトリ側の識別子を保ち続ける
- `case_id`が欠けている場合はディレクトリ名で補う。補完値は上記の照合と定義上一致するため、これは不一致とは別の正常系である
- 照合は記録された値そのものに対して行い、正規化してから比較しない。たとえば前後の空白を落としてから比較すると、読み込みは成功する一方で返される`case_id`はどのディレクトリ名とも一致せず、本規約が確立しようとしている不変条件（読み込まれた識別子が所有ディレクトリそのものであること）が成立しない。識別子の形式そのものに対する検証は4章「識別子の形式」を正本とする

`creation_operation_id`の規約:

- ケースを作成したoperationの`operation_id`であり、4.1節手順2で`case_create`として記録する値と同一とする。ステージング中にcanonical `case.yaml`へ書き込み、以後のどの管理操作でも書き換えない
- 用途は**同じ`case_id`の下に現れた別のケースを見分けること**である。`case_id`は削除して再利用でき（4.1節・4.7節）、同じ`name`で作り直せば`case.yaml`の他の値は削除前と一致しうる。`created_at`は時刻であって識別子ではなく、マイクロ秒まで書かれても値の分解能は時計に依存するため、この用途には使わない。`operation_id`は`uuid4`であり、別の作成操作が同じ値を持つことはない（決定経緯はADR-0021）
- 読み出し時に欠けている場合は補わない。`E_CASE_SCHEMA_INVALID`（4.9節）で拒否する。読むたびに新しい値を補えば、同じケースが読むたびに別のケースに見える
- 定義の同一性判定には用いない。定義ハッシュの算出対象からは除外する（11章「定義ハッシュの適用境界」）。同じ定義の再投入は、それを作成した操作が違っても同じ定義である
- 参照側の規約は`docs/mcp/02-query-contract.md`「ケース集合の世代」を正本とする

`updated_at`の更新規約:

- ケース作成時は`created_at`と同一値を設定する
- host/artifactの追加・削除・差し替えでケース定義を書き換えたときに現在時刻（UTC）へ更新する
- ケース定義を書き換えない操作では更新しない。no-op判定となったアーティファクト追加（4.3節）、`run`/`reanalyze`/`cancel`、`status`が該当する
- 定義の同一性判定には用いない。定義ハッシュの算出対象からは除外する（11章「定義ハッシュの適用境界」）

```yaml
schema_version: "1.0"
case_id: IR-2024-001
name: Initial Investigation
creation_operation_id: 3f9d2c1e8b7a4d6c9e0f1a2b3c4d5e6f
created_at: 2024-01-15T09:00:00Z
updated_at: 2024-01-15T09:02:31Z
description: Domain controller compromise investigation
hosts:
  - host_id: DC01
    hostname: dc01.corp.local
    os: windows
    artifacts:
      - artifact_id: memory_dir-001
        type: memory_dir
        path: D:/evidence/DC01/memory/
        sha256: 8b6a4f4e6b5f8d8d5e7c9b0b81db0b7f2f3a7741d3017fd6d8c8f1736e0c1a90
        registered_at: 2024-01-15T09:02:31Z
        metadata:
          source: triage-kit
```

### metadata予約キー

`hosts[].artifacts[].metadata`は任意の補助情報を保持できるが、以下のキーは予約とし、Case Manager・Scheduler・Runnerが解釈する。利用者が任意の意味で使用してはならない。

| キー           | 型     | 設定者         | 説明                                |
| -------------- | ------ | -------------- | ----------------------------------- |
| `user_map`     | list   | 利用者/extract | ユーザー相関ヒント（4.3節・15.4節） |
| `path_base`    | string | Case Manager   | `path`の解決基準（15.7節）          |
| `derived_from` | object | extract/派生のジョブ | 抽出元・入力のprovenance（15.7節・3.1.10節） |
| `partition`    | object | extract        | ボリュームprovenance（15.3節）      |
| `swap_files`   | object | 利用者         | ページファイルの対応（3.1.2節）     |

- `user_map`: extractステージは抽出プロファイルの`per_user_paths`展開結果から自動生成する
- `path_base`: `case_root`のとき`path`をケースディレクトリ相対として解決する。未設定時は絶対パスとして解決する。外部証拠（収集キットの出力、ディスクイメージ等）は絶対パスのままとし、ケースディレクトリ配下に生成された派生アーティファクトのみが`path_base: case_root`を持つ
- `derived_from`: `extract`の派生アーティファクトは抽出元の`{artifact_id, partition_key}`、`derived_files`は`{artifact_id, operation_id, tool, args}`と、ファイルを入力にしたジョブでは`path`（入力のアーティファクト内の相対パス）、依頼に根拠の行があれば`basis`（`docs/mcp/06-evidence-access.md`「根拠の記録」）を保持する
- `partition`: Schedulerが`RunContext.partition`へ渡し、`BaseRunner`が全レコードの`_partition`へ付与する（8章・10章）
- `swap_files`: `memory_dir`だけが持つ。カーネルのページファイルの表のパスから、`memory_dir`のファイル名への対応（例: `{"D:\\pagefile.sys": "pagefile_d.sys"}`）。番号は表が決め、この対応はどのファイルがどの要素かだけを示す（3.1.2節）。ファイル名を変えずに収集した標準の構成では要らない。キーは`X:\`で始まるパス（表の`\??\`は付けない）で、大文字小文字を区別せずに一意とする。値は`memory_dir`の直下に存在するファイル名で、互いに一意とする。`add-artifact`は登録時にこれを検証し、満たさなければ`E_CASE_SCHEMA_INVALID`で拒否する（4.3節）。手で編集した値も通るよう、`case.yaml`の読み込み時にもファイルの存在を除いて同じ形を検証する（4.3節「`case.yaml`の手編集」）。ファイルの存在と表との照合は解析時に行う

### case.request.yaml（input）正式フォーマット

CLI/API/Watcherで受け付ける入力フォーマットであり、`case.yaml`から次の差分を持つサブセットとして定義する。

- `creation_operation_id`・`created_at`・`updated_at`・`hosts[].artifacts[].sha256`・`hosts[].artifacts[].registered_at`を受け付けない（Case Managerが検証・計算・補完してcanonical `case.yaml`へ書き込む）
- `hosts[].artifacts`は任意（省略時は空配列）
- `hosts[].artifacts[].artifact_id`は任意（未指定時はCase Managerが`host_id`内のtype別連番で自動採番）

上記以外のパス・型・必須性は`case.yaml`と同一とする。

```yaml
schema_version: "1.0"
case_id: IR-2024-001
name: Initial Investigation
description: Domain controller compromise investigation
hosts:
  - host_id: DC01
    os: windows
    hostname: dc01.corp.local
    artifacts:
      - type: memory_dir
        path: D:/evidence/DC01/memory/
        metadata:
          source: triage-kit
      - artifact_id: evtx-001
        type: evtx_dir
        path: D:/evidence/DC01/evtx
  - host_id: FS01
    os: linux
```

### 正規化ルール（case.request.yaml → case.yaml）

| 項目                    | ルール                                        |
| ----------------------- | --------------------------------------------- |
| `schema_version`        | 対応外メジャーバージョンは拒否                |
| `creation_operation_id` | 作成operationの`operation_id`を付与           |
| `created_at`            | 受付時刻をUTCで付与                           |
| `updated_at`            | 受付時刻をUTCで付与（`created_at`と同一値）   |
| `artifact_id`           | 未指定時は`host_id`内の`type`別連番で自動採番 |
| `sha256`                | `path`実体から計算して付与                    |
| `registered_at`         | 各アーティファクト登録時刻をUTCで付与         |
| `metadata`              | 未指定時は空objectを設定                      |
| `hosts[].artifacts`     | 未指定時は空配列を設定                        |
| 重複チェック            | 4.1節の規約を適用（例外は差し替えのみ）       |

### 投入時の再検証

`case.request.yaml`を受理する場合、Case Managerは入力値をそのまま信頼せず、次を再計算・再付与した上でcanonical `case.yaml`として保存する。

- `sha256`は`path`実体から計算して付与する（入力値としては受け付けない）
- `registered_at`は受付時刻（UTC）で付与する
- `created_at`は新規ケース作成時に受付時刻（UTC）を付与する
- `creation_operation_id`は新規ケース作成時に当該操作の`operation_id`を付与する（入力値としては受け付けない）
- 既存ケースへの再投入時は、再計算後のcanonical定義に対して定義ハッシュ判定を行う（判定結果の扱いは4.1節「既存`case_id`への再投入」）
- `path`実体が存在しない、またはハッシュ計算に失敗した場合は受理を拒否する

canonical `case.yaml`はCase Managerの生成物であり、投入経路としては受け付けない。外部で編集した`case.yaml`を直接投入する経路はCLI・API・Watcherのいずれにも設けず、ケース定義の変更は`add-host`・`add-artifact`・`delete-*`・`replace-artifact`等の管理操作（4章）で行う。

### ディスクイメージの登録値

`disk_image`は1つのパスで登録するが、リーダーはそのファイルだけを開くとは限らない（E01の`.E02`以降、分割rawの`.002`以降、VMDKのエクステントと親、qcow2のバッキングファイル）。`sha256`は**リーダーが開くすべてのファイル**を覆う（決定経緯はADR-0248。ADR-0002の登録の決定を補う）。

- ファイル集合は、イメージを開く間にリーダーが読み取りで開いたファイルを記録して得る。形式ごとの命名規則を持たない（リーダーとの食い違いが覆う範囲を静かに狭めるため）。記録は呼び出したスレッドだけで、import中に読まれたファイル（呼び出し元がimportの途中であるものだけ。置き場所では除かない）は除く。登録したパスが含まれなければ登録しない
- 登録したパスが、リンクを経由していて（シンボリックリンク、リンクされたディレクトリの中）、リーダーがそれを解決した名前で同じファイルを開き直したときだけ、その2つの名前を1つのメンバーとして数える（名前は登録したパス）。フォーマットの判定のための最初のopenと、読むためのopenが別の名前になる場合である。それ以外は統合しない: 同じファイルへの2つのセグメント名（ハードリンク、別のセグメントへのシンボリックリンク）は別のメンバーである（リーダーは両方を読んで連結する）。登録したパスがリンク経由で、解決後の同じファイルを指す名前が2つ以上あって区別できないときは、`E_IMAGE_OPEN_FAILED`で拒否する（実パスで登録し直す）。照合（検証した集合とリーダーが開く集合）も、同じ規則で両側のメンバーを出して行う
- 集合が登録したパス1つだけなら、`sha256`はそのファイルのsha256である（従来と同じ値。再登録は要らない）。複数なら、各ファイルのsha256を畳み込んだ値である: `sha256("IMG\0" + 各ファイルについてキー + "\0FILE\0" + そのファイルのsha256)`。キーの昇順
- キーは、登録したパスのあるディレクトリの中なら、そこからの相対パス（`/`区切り）、外なら開かれたとおりの絶対パス（`/`区切り）である。`..`は畳まず、リンクも解決しない（OSはリンクを先に解決してから`..`を辿るので、先に畳むと別のファイルを指しうる）。`..`を通る名前は相対のキーにしない。同じディレクトリの分割ファイルはディレクトリを動かしても変わらない。外のファイルを持つイメージを動かすと、見つからないか不一致になり、再登録が要る
- 登録時に`open_image`が開けないイメージ（`E_IMAGE_UNSUPPORTED_CONTAINER`・`E_IMAGE_OPEN_FAILED`）は登録しない。先頭のパスだけで登録すると、登録値がリーダーの読む範囲より狭いままになる。読めないファイルは`E_INPUT_UNREADABLE`（ADR-0109）
- 複数ファイルのイメージは、ファイルごとのハッシュを表（下記）に書く。`add-artifact`・`replace-artifact`は登録のための測定から（イメージを二度読まない）、検証は一致したときに書く。表の`fold`は`image`で、`entries[]`は上の畳み込みで記録値に戻る。ケース投入（`create-case`）で登録したイメージは、最初の検証が書くまで表を持たない
- 検証（`extract`）は、表が記録値に戻るならその一覧を、なければリーダーに集合を尋ねて、全ファイルを再計算する。不一致のファイルは`E_INPUT_HASH_MISMATCH`のメッセージに入れ、ファイルが無ければ`E_INPUT_NOT_FOUND`で名指しする（どちらも表があるときだけ。表が無いと、メンバーの欠落は不一致または`E_IMAGE_OPEN_FAILED`になる）。検証に失敗しても表は残す（次の検証がファイルを名指しできるように）。検証したあと、抽出器が`open_image`で実際に開いたファイルが検証した集合と違えば（検証のあとに足されたセグメントも、消えたセグメントも）、`E_INPUT_HASH_MISMATCH`で止める。プレビュー（`dry_run`。MCPもCLIの`--dry-run`も）は表を書かない。検証した範囲と読む範囲がそろうのは、読む時点である
- ADR-0248より前に登録した複数ファイルのイメージは、先頭のパスだけの値を持つので検証が一致しない。再登録する（互換層は置かない）

### 保存済みアーティファクトの完全性再検証

保存済みcanonical `case.yaml`の読み込みは、スキーマ・識別子・パス形式を検証するが、全アーティファクトのsha256を一律には再計算しない。ディスクイメージ等の大容量証拠を`status`や定義編集のたびに読み直すと、証拠内容を消費しない操作までI/O量が証拠サイズに比例するためである（決定経緯はADR-0002）。

sha256の再計算は、証拠内容を消費する次の操作の開始直前に行い、`case.yaml`の記録値と一致しなければ`E_INPUT_HASH_MISMATCH`で拒否する。

- `run` / `reanalyze`: 実行対象となるアーティファクトと、ホスト共通の値を読むレジストリのアーティファクト（7章「ホスト共通の値の構築」）。派生アーティファクトを含む
- `extract`: 抽出元の`disk_image`（リーダーが開くすべてのファイル。上記「ディスクイメージの登録値」）。`--dry-run`（MCPの`dry_run`）は検証せず、存在だけを確かめる（ADR-0247）
- MCP/APIの証拠内容読み出し: 読み出し対象となるアーティファクト。整合性表（下記）があるディレクトリ型は、読み出すファイルのみ（ADR-0041）

`add-artifact`とケース投入では登録値を作るためにsha256を計算し、`replace-artifact`では新旧を切り替える前に新しい入力のsha256を計算する。`status`、host追加、削除のdry-run等、証拠内容を消費しない操作では再計算しない。ファイルの存在確認は操作に必要な範囲で行うが、存在確認を完全性検証の代用とはしない。

**読めない入力は拒否する。** sha256の計算（上記の登録時と再検証）で、アーティファクトの中のファイルを読めない、またはディレクトリの中を列挙できない場合（権限が無い、他のプロセスがロックしている、I/Oエラー）は、`E_INPUT_UNREADABLE`で拒否する。メッセージには、読めなかったパスとOSが返した理由を含める。

- 列挙できないディレクトリを飛ばしてsha256を計算しない。飛ばすと、そのディレクトリの中身を含まない値になり、登録では中身の欠けたアーティファクトを黙って受け入れ、再検証では読めるようになった後に`E_INPUT_HASH_MISMATCH`と取り違える
- `run`・`reanalyze`・`extract`は、`E_INPUT_HASH_MISMATCH`と同じく、どのタスク・抽出も始めずに止まる。登録・差し替えは`case.yaml`を変えない
- 容量不足は従来どおり`E_DISK_FULL`とする（14.2節「容量不足の判定」）
- MCPの証拠の読み出しは、同じ場合を`E_EVIDENCE_UNREADABLE`で答える（`docs/mcp/06-evidence-access.md`「対象範囲とパス閉包」）

### ファイル単位の整合性表

ディレクトリ型アーティファクトの`sha256`は全ファイルのハッシュを畳み込んだ値であり、1ファイルを読むために全体を再計算する必要がある。MCPの証拠内容読み出しの検証粒度を「読むファイル」へ狭めるため、ファイル単位のハッシュを`case.yaml`の外の表に持つ（決定経緯はADR-0041。ADR-0002の「読み出し対象となるアーティファクト」を、表があるアーティファクトについて狭める）。`case.yaml`の`sha256`は正本のまま変えない。

- 置き場所: `<case_dir>/integrity/<host_id>/<artifact_id>.json`（9章）。単一ファイルのアーティファクトの表は、大きなファイル（下記「検証結果の再利用」）にだけあり、`fold: "file"`・要素1つである。複数ファイルの`disk_image`は表を持ち、`fold: "image"`を書く（上記「ディスクイメージの登録値」。ディレクトリ型の表は`fold`を持たず、`tree`として扱う）
- 形式: `{schema_version, artifact_sha256, fold?, entries[]}`。`entries[]`は相対パスの昇順で、`{path, kind, sha256, size, verified?}`（`kind`は`file`・`dir`・`other`。`sha256`・`size`・`verified`は`file`のみ。`verified`は下記「検証結果の再利用」）。`path`は`/`区切り。`schema_version`は現行`1.0`で、未知の値の表は存在しないものとして扱う
- 書き込み規則は1つだけ: **アーティファクト全体のハッシュを計算し、`case.yaml`の記録値と一致したとき、その走査で得たファイル単位の値で表を書く（更新する）**。一致しなければ書かない。書く契機は次のとおりで、表のない既存ケースの**解析対象になるアーティファクト**は、次の`run`・`reanalyze`で表を持つ。Runnerが割り当てられない参照専用の`file_collection`（3.1節）は検証対象にならない。`windows_dpapi_dir`はRunnerを持たないが、`--secrets`を指定したブラウザ解析では補助入力として検証し、同じ規則で表を書く（ADR-0120）
  - `add-artifact`・`replace-artifact`（登録値と同じ走査で書く。`replace-artifact`は旧表を消してから書く）
  - `extract`が派生アーティファクトを登録・更新したとき（15章）
  - ダンプの昇格が`derived_files`を登録したとき（`docs/mcp/06-evidence-access.md`「昇格」。登録値と同じ走査で書く）
  - `run`・`reanalyze`の実行前検証（本節冒頭）
- 書き込みの失敗は、検証の成否を変えない（表が無いことは次回の全体再計算を意味するだけである）。MCPの読み取り経路は表を作らず、既存の信頼できる表の1要素の`verified`を更新するだけである（下記「検証結果の再利用」、ADR-0253）
- 表の読み書き・削除は、解決後のパスがケースディレクトリ内にあるものだけに行う。`integrity/`またはホストのディレクトリがケース外へのリンクなら（解決できない循環リンクも同じ扱い）、書かず・削除せず、読み出しでは表が無いものとして全体検証にする（ケース外のファイルを変更しない）
- 削除: `delete-artifact`は当該アーティファクトの表を、`delete-host`は当該ホストの表を、`delete-case`はケースごと表を削除する。`delete-artifact`が連鎖して削除する派生アーティファクトの表も削除する。`prune-extracted`は実体のみを削除し、表を残す

表を使う検証（MCPの読み出し）は次の3点を、ファイルの内容を読まずに確かめてから、**読むファイルだけ**を実際にハッシュして表の値と照合する。

1. 表の`entries[]`から3.3節の規則で全体ハッシュを再計算し、`case.yaml`の記録値と一致する（表が記録時のものから書き換えられていない）
2. アーティファクト配下のエントリ一覧（名前と種別のみ）が、表の`entries[]`と一致する（ファイルの追加・削除・種別の変更の検出）
3. 読むファイルのハッシュが表の値と一致する

1・2のいずれかを満たさない、アーティファクトのルートまでの経路のどこか（ルート自身を含む）または配下のエントリにシンボリックリンク・ジャンクションが1つでもある（経路の判定は、書かれたパスを成分ごとに（`..`を畳まず・解決せずに）接頭辞のすべてについてリンクかどうかを調べて行い、パスの書き方（相対・`..`・リンクの後の`..`・リンクを通って元の場所へ戻る`..`）に依存しない。ケースディレクトリより上にリンクがある環境（cases ディレクトリ自体がリンク等）では全アーティファクトが全体検証になるが、遅いだけで正しい。リンクが指す先のバイト列は、表のどのエントリも変えずに変わりうる。リンク経由の名前と表の行の対応を個別に扱うより、全体検証のほうが単純で確実である）、または表が存在しない・読めない・形が不正（パスが文字列でない、ファイルのハッシュがSHA-256の16進小文字64桁でない、等）な場合は、表を使わずアーティファクト全体を再計算する（ADR-0002どおり）。表は検証を速くするためだけにあり、検証を弱めることも、表があることを理由に検証を失敗させることもない。読んでいないファイルの変更は、この検証では検出しない（ADR-0041）。ファイル単位の不一致は`E_INPUT_HASH_MISMATCH`とし、`details`に不一致の`path`を含める。

### 検証結果の再利用

大きなファイルの全体ハッシュは、検証のたびに読み直すと時間の大半を占める（24.4 GBのVMDKで約95秒、5 GiBのメモリイメージで約11秒。決定経緯はADR-0249。ADR-0002の代替案C「サイズと更新時刻の信用」を、下の条件で部分的に置き換える）。**ファイル1本のハッシュ**は、次のすべてを満たすとき、整合性表に記録した値で代えてよい。バイトは読まない。

1. 表が信頼できる: 表の`entries[]`が3.3節の規則で`case.yaml`の記録値に戻る（`fold`が`tree`・`image`・`file`のいずれか）。ディレクトリ型は、検証の走査が一覧と各ファイルを見るので、ファイルの追加・削除・差し替えは従来どおり記録値との不一致になる
2. そのファイルの要素に`verified`があり、現在の属性（サイズ・mtime・ctime・inode・device）が**すべて**記録と等しい
3. `verified.at`から24時間未満で、未来でない（`at`はUTCの時刻。そうでない値は再利用しない）。年齢は**ファイルごとの再利用の判断のたびに**測る（検証の開始時に一度測らない。先のファイルの読み取りに時間がかかっても、後のファイルは24時間を超えて再利用されない）。再利用は`at`を延ばさない
4. ファイルが1 GiB以上（未満はハッシュのほうが安いので、常に読む）
5. 保存先が適格: Linuxだけで、ローカルのファイルシステム（ext2/3/4・xfs・btrfs・f2fs・zfs・tmpfs・ntfs3）と、WSLのdrvfs（`9p`でドライブ文字のマウント）。パスは、カーネルが辿るのと同じに、ルートのマウントから1成分ずつ、`mountinfo`のマウントIDと親IDで見えているマウントを求めて判定する（同じ場所に重ねたマウントは、その上に何も重ならないものが見える。上位のディレクトリへ後から重ねたマウントは、下位のマウントを隠す）。行の順序は作られた順を表さないので使わない。ルートは、`/`のマウントで親IDが一覧に無いもの、または自分自身を親とするもの（`proc_pid_mountinfo(5)`はどちらも許す）で、1つに決まらない・同じ親と場所の候補が2つある場合は、再利用しない。NFS・SMB・FUSE・その他と、判定できないものも除く。**Windowsは対象外**: CPython 3.13の`st_ctime_ns`は変更時刻ではなく作成時刻なので、内容を書き換えてmtimeを戻した書き込みを検出できない（NTFS・ReFSの変更時刻をWindowsのAPIで読む実装は行わない）
6. そのファイルもその経路のどのディレクトリもリンク・ジャンクションでない

この規則は**ファイルごと**で、ディレクトリの属性を使わない。ディレクトリ型の大きなファイル（メモリイメージ）、`disk_image`の各ファイル、単一ファイルのアーティファクトに同じように働く。条件を1つでも欠けば、従来どおり全体ハッシュを読む。

**記録**: 表の要素に任意の`verified`を持つ: `{at, size, mtime_ns, ctime_ns, ino, dev, fs}`。書くのは、全体ハッシュを読み、**読む前と読んだ後の属性が等しく**、記録値に一致した大きなファイルだけである（読んでいる間に変わったファイルは記録しない）。属性が取れない・保存先が不適格なファイルには書かない。単一ファイルのアーティファクトの表は`fold: "file"`で、要素は1つ（`artifact_sha256`はその要素の`sha256`）。大きなファイルを持たないものは書かない。表はこれまでどおり誰でも編集できる入力として扱い、`verified`の形が不正なら、その要素は再利用しない（表そのものは使う）。`disk_image`の表は、登録したイメージ自身のキーを持たなければ使わない（別のイメージの表や書き換えられた表は、リーダーに集合を尋ねる）。属性は、ファイルが1 GiB以上のときにだけ取る（小さなファイルのためにマウント表を読まない）。

**無効にする**: 条件のどれかが崩れたとき（属性の変化、24時間の経過、リンク、保存先）は読み直す。検証が`E_INPUT_HASH_MISMATCH`で失敗したら、その成果物の表から`verified`をすべて消す（プレビューは何も書かない。失敗しても表を変えない）（要素は残す。次の検証が変わったファイルを名指しできるように）。MCPの証拠の読み取り（`read_evidence_file`・`search_strings`・`query_registry_adhoc`。ディレクトリ型の大きなファイルと、`fold: file`の表を持つ1ファイルのアーティファクトの両方）とad-hocジョブ（Volatility・MemProcFS・ファイルツール。読むファイルの検証）も、この規則で大きなファイルの全体ハッシュを省く。ただしこれらが書くのは、**大きなファイルの全体ハッシュを読み直し、表の要素のハッシュと一致し、読む前と読んだ後の属性が等しかったとき、その要素の`verified`を今の時刻で更新する**ことだけである（ADR-0253。ADR-0249の「表を書かない」を置き換える）。不一致・途中で止まった読み取り・読めなかったファイル・読んでいる間に属性が動いたファイルでは更新せず、表が無い・信頼できない（記録値に戻らない・要素が無い）ときは表を作らない。更新は、表の読み込みと置き換えを**ケースの整合性表のロック**（`<case_dir>/integrity/.tables.lock`。ケースに1つ）の下で1つの手順として行う。ロックは表を書く・消す・`verified`を無効にする操作が待って取り、証拠の読み取りの間は持たない（ケースロックは取らない。ad-hocジョブはその外で動く。ADR-0084）。更新（読み取り側）だけは待たずに試み、他が持っていれば更新を見送る（呼び出し側の期限・停止要求を超えて待たないため。次の読み取りが読み直す）。ロックのファイルは一度作ったら消さない（開いている、またはこれから開く相手がいる間に消すと、別のファイルのロックを持つ2者ができて排他にならず、Windowsはロック中のファイルを消せない。ケースのディレクトリと一緒に消える）。表の隣にロックは置かない。更新はロックを取った後、パスが取ったファイルを指したままであること（ケースを消して同じIDで作り直した間に、古いケースのロックを取らない）を確かめ、ロックの下で表を読み直し、記録値に戻る表の中にそのファイルの要素が測った値であることと、`case.yaml`を読み直して、同じケース（`creation_operation_id`）で、そのアーティファクトが同じハッシュで登録されたままであることを確かめてから書く（違う・読めないときは何も書かず、成功した証拠の検証は保つ）。更新の途中に届いた表の削除・差し替え・無効化は更新の後に実行され、消えた表が戻ることも、無効にしたものが元に戻ることもない。`delete-case`は、ケースのディレクトリをケース名から外すrename（4.7節）を同じロックの下で行う（Windowsを除く）。ロックのファイルはケースの中に限り、リンクや外にあるものは使わない（表も書かない）。ディレクトリが無ければ作らず、何も書かない（削除済みのホスト・ケースを作り直さない）。再利用は更新しない（24時間を延ばさない）。長い調査の最初に`verify-artifact`を呼ぶと全ファイルの記録が揃い、呼ばなくても、最初に読み直した読み取りが次の24時間分を更新する。

**出どころ**: 検証の結果は、確かめ方`integrity_status`（`verified_now`・`reused`）と、その検証の時刻`integrity_verified_at`（再利用したファイルのうち最も古い検証の時刻）で報告する。抽出の終了記録・プレビュー・`get_operation_status`が同じ2項目を使う（11章・15章・MCP 07章）。`verify-artifact`の各行は、`status`（`verified_now`・`not_materialized`・`failed`）と`integrity_verified_at`を返す。`verify-artifact`は再利用せずに全ファイルを読み、`disk_image`はリーダーが開くファイルの集合を改めて求めて記録と比べる。

**リンクの警告**: 条件6だけのために使い回せない大きなファイル（指す先は1 GiB以上で保存先が適格だが、ファイル自身か途中のディレクトリがリンク）があるアーティファクトは、`W_VERIFY_REUSE_BLOCKED_BY_LINK`で知らせる（ADR-0259）。文面は、該当ファイルのパスと実パス、毎回すべて読むこと、同じ入力一式をリンクを通らずに参照できる配置で登録すれば使い回しの対象になることを示す（中のファイルやイメージの構成ファイル自体がリンクのときは、登録パスを実パスにするだけでは直らない）。出すのは、登録（`add-artifact`・`replace-artifact`）、`extract`の抽出元（プレビューを含む）、`verify-artifact`の各行である（11章）。1つのアーティファクト（操作）につき1件で、該当するファイルのうち最初の1つを挙げる。警告だけで、検証の結果・終了コード・記録（`verified`）の書き方は変えない。MCPの証拠の読み取りとad-hocジョブの応答には出さない。判定のためのファイル一覧や属性が読めないときは警告を出さず、操作の成否は変えない。`extract_manifest.json`には残さない。

**脅威の範囲**: 偶発の変更・切り詰め・差し替えと、mtimeだけを戻した書き換え（ctimeが動く）を捕まえる。ctimeまで揃える故意の改ざん（システム時計の巻き戻し、ブロックデバイスへの直接書き込み、スナップショットの復元）と、書き込みを伴わないビット腐敗は、24時間の間は見逃す。全体検証（`verify-artifact`）がこの期間を締める。

### `schema_version`互換規則

`schema_version`は`<major>.<minor>`（例: `1.0`）形式の文字列とする。パース不能な値（`v1`、`1`、`1.0.0`等）と、サポート対象外の`major`は拒否する。`major`が一致し`minor`のみ異なる場合は受理する。現行仕様は`major=1`のみをサポートするため`1.x`を受理し`2.x`を拒否する。

`minor`更新で許可される変更は後方互換を維持する加法的変更（新しい任意フィールド、新しい任意オブジェクト配下の追加）に限定し、既存必須フィールドの削除・名称変更、既存フィールドの型変更・意味変更は禁止する。将来`1.y`の入力に未知フィールドが含まれる場合、Case Managerは既知フィールドのみを検証対象とし、未知フィールドは解析ロジックに影響させない。

判定の適用タイミングは投入時に限定しない。Case Managerが`schema_version`を含む定義を読み込むすべての経路で適用し、拒否時は`error_code=E_INPUT_SCHEMA_VERSION_INVALID`とする。

- 投入経路: `case.request.yaml`の受理時（CLI・API・Watcher）
- 読込経路: 保存済みcanonical `case.yaml`の読み込み時。`add-host`・`add-artifact`・`delete-*`・`replace-artifact`・`extract`・`run`・`reanalyze`・`status`など、ケース定義を参照するすべてのサブコマンドとAPIエンドポイントを含む
- 拒否したケースに対しては、定義を書き換える操作も参照する操作も実行しない。非対応`major`の`case.yaml`を書き換えて保存し直してはならない

判定が将来変更で崩れないことを保証するため、互換性テスト方針は14.3節に従う。

`sha256`の算出ルールは以下とする。これにより同一内容のディレクトリは収集順や実行環境に依存せず同一の`sha256`になる。

- ファイル: バイナリ内容に対するSHA-256
- ディレクトリ: 決定的ツリーハッシュ
  - 走査対象: 配下の全エントリ（再帰）。ファイルとディレクトリを含み、どちらでもないエントリ（壊れたリンク等）は名前のみ数える
  - 正規化: 相対パス区切りは`/`に統一
  - 並び順: 相対パスの辞書順（昇順）
  - 葉ハッシュ: 各ファイルのSHA-256（16進小文字）
  - 連結形式: 先頭に`"DIR\0"`を置き、続けてエントリごとに相対パス（UTF-8）と、ファイルなら`"\0FILE\0"`＋葉ハッシュ、ディレクトリなら`"\0DIR\0"`を順に連結
  - ルートハッシュ: 連結バイト列のSHA-256

## 3.4 TaskStatus / TaskResult

```python
class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"
    SKIPPED = "skipped"


class TaskResult(BaseModel):
    task_id: str  # "{host_id}-{artifact_id}-{capability}-{runner_fqcn}"
    runner: str
    capability: Capability
    artifact_id: str
    host_id: str
    status: TaskStatus
    path_base: str  # "case_root"（raw_output_paths/normalized_output_pathの基準）
    started_at: Optional[datetime] = None  # 最新実行の開始時刻（再実行のたびに更新）
    completed_at: Optional[datetime] = None  # 最新実行の終了時刻
    raw_output_paths: list[Path] = Field(default_factory=list)  # ツール生出力（証拠保全・再パース用）
    normalized_output_path: Optional[Path] = None  # Capabilityスキーマ準拠DB（primaryはnormalized.sqlite）
    error_code: Optional[str] = None  # 失敗分類コード（例: E_META_SYNC_FAILED）
    error: Optional[str] = None
    retryable: Optional[bool] = None  # 自動再試行可否（失敗時のみ設定）
    warnings: list[str] = Field(default_factory=list)  # warning_code（例: W_OPERATION_LOG_WRITE_FAILED）
    tool_version: Optional[str] = None
    record_count: Optional[int] = None  # 当該Runnerの`_source`に属する行数（Capability合計ではない）
```

各フィールドの意味論を以下に定める。いずれもScheduler親プロセスが`status.json`へ書き込む（7章）。

- `started_at`・`completed_at`は最新実行の実行窓を表す。再実行時は前回値を保持せず上書きする。前回値を残すと差分が実行時間を表さなくなるためである。実行しなかった`skipped`・`canceled`のタスク（投入前のキャンセルを含む）には測定した窓が無いため、判定した時刻を`started_at`・`completed_at`の両方に記録する（幅0。判定のたびに打ち直す）。実行した結果として対象外と分かった`skipped`（本節の遷移表の`RUNNING`→`SKIPPED`）は、測定した窓を記録する。実行中に中断された`canceled`は、測定した窓を保持する
- `retryable`は`status=failed`のときのみ設定し、それ以外は`None`とする。同一タスクについて`operations_log.sqlite`へ記録する値と一致させる
- `record_count`は当該Runnerが書き込んだ`_source`に属する`records`行数とする。`_meta.json`の`record_count`はCapability配下の合計件数であり（9章）、同一Capabilityに複数Runnerが割り当てられる場合は両者が一致しない
- `tool_version`は、当該Runnerの現在の結果を作った実行が使った外部ツールの版である（8章「外部ツールの版」）。外部ツールを持たないRunner、版を取得できなかった実行では`None`とする。差分実行でスキップしたタスクでは、`_meta.json`の`runners[].tool_version`（結果を作ったときの版）を写す。今回の`run`で観測した版ではないのは、この値が「保存されている行をどの版が作ったか」を表すためである
- `error`は**証拠由来の自由文字列**である。値域を持たず（14.2節）、生成元の外部ツールは攻撃者が作成した証拠を読んでいるため、証拠内の文字列がそのまま現れうる。この`TaskResult`を`CaseStatus`経由で外部へ返す経路には、証拠由来であることの表明が必要になる（`docs/mcp/07-tool-catalog.md`「状態を返すツールの文字列フィールド」）。機械可読な失敗分類は`error_code`（固定語彙）を用い、`error`の内容で分岐しない

## 3.5 CaseStatus

```python
class CaseStatus(BaseModel):
    case_id: str
    status: TaskStatus
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    # TaskStatusごとの件数（`results`全体から都度集約して保持）
    status_counts: dict[str, int] = Field(
        default_factory=lambda: {
            "pending": 0,
            "running": 0,
            "completed": 0,
            "failed": 0,
            "canceled": 0,
            "skipped": 0,
        }
    )
    warnings: list[str] = Field(default_factory=list)  # 導出値: case_warnings + results全体の集約
    case_warnings: list[str] = Field(default_factory=list)  # タスクに紐づかないケースレベルwarning_code
    # host_id -> artifact_id -> capability -> runner_fqcn -> TaskResult
    results: dict[str, dict[str, dict[str, dict[str, TaskResult]]]] = Field(default_factory=dict)
```

### ステータス遷移

```text
PENDING → RUNNING ──┬→ COMPLETED ─┐
   │                ├→ FAILED ────┤
   │                └→ CANCELED ──┤
   └──→ CANCELED / SKIPPED ───────┤
                                  └→ 追加投入・再解析・差し替えでRUNNINGへ再遷移
```

`PENDING`は投入受理後まだ実行開始していない状態、`RUNNING`は実行開始通知を受けた状態を表す。`COMPLETED`は終端状態ではなく、追加投入・再解析・アーティファクト差し替えを受け付けた時点で`RUNNING`へ再遷移する。この再遷移は`COMPLETED`に限らず、`FAILED`・`CANCELED`・`SKIPPED`からも同様に起こる（7章「差分実行」「キャンセル後の再実行」）。

`TaskResult.status`が取る遷移を次に定める。`PENDING`以外を初期状態とする遷移は無い。

| 遷移元                                          | 遷移先      | 契機                                                             |
| ----------------------------------------------- | ----------- | ---------------------------------------------------------------- |
| `PENDING`                                       | `RUNNING`   | Schedulerがタスクを投入した                                      |
| `PENDING`                                       | `CANCELED`  | 投入前にキャンセル要求を検出した（7章「検出経路」）              |
| `PENDING`                                       | `SKIPPED`   | 有効Runnerが無い等で実行対象から外れた（6章）。`RUNNING`を経ない |
| `RUNNING`                                       | `COMPLETED` | Runnerが正常終了し結果を書き終えた                               |
| `RUNNING`                                       | `FAILED`    | Runnerが失敗した（`error_code`・`retryable`必須。3.4節）         |
| `RUNNING`                                       | `CANCELED`  | 実行中に中断要求を受けて停止した（7章「キャンセル」）            |
| `RUNNING`                                       | `SKIPPED`   | 外部ツールが入力を扱えないと示して終わった（`error_code`必須。8章「対応していないプラグイン」） |
| `COMPLETED` / `FAILED` / `CANCELED` / `SKIPPED` | `RUNNING`   | 追加投入・再解析・アーティファクト差し替えにより再実行した       |

### CaseStatus集約規則

`CaseStatus.status`は`results`配下の全`TaskResult.status`を集約して決定する。判定順は以下で固定する。

1. `FAILED`が1件でもあれば`failed`
2. `RUNNING`が1件でもあり`FAILED`がない場合は`running`
3. `CANCELED`が1件でもあり`FAILED`・`RUNNING`がない場合は`canceled`（`PENDING`の有無は問わない）
4. `PENDING`が1件でもあり`RUNNING`・`FAILED`・`CANCELED`がない場合は`pending`
5. 上記に該当せず`COMPLETED`または`SKIPPED`のみで構成される場合は`completed`
6. タスクが1件も存在しない場合は`pending`

判定順は「残っている作業」ではなく「最も重い結末」を表す。`FAILED`が`RUNNING`より上位であるのと同じ理由で、`CANCELED`は`PENDING`より上位とする。`canceled`と`pending`が混在するのは、直前の操作が停止した後に別の投入で新しいタスクが積まれた場合であり（キャンセル完了時は未投入タスクも`canceled`として確定するため。7章「検出経路」）、このケースを`pending`と報告すると停止の事実が単一ステータスから消える。停止したのか進行中なのかは利用者の次の操作が変わる区別であるため、上位を`CANCELED`とする。

`GET /case/{case_id}/status`はこの規則で算出したケース状態を返す。加えて運用上の可観測性のため各ステータスの件数を併記し、単一ステータスだけでは見えない部分失敗を判別可能にする。残作業の有無は`status_counts`と`completed_at`（未完了タスクがある間は`null`）で判別する。

`status_counts`は`results`から毎回再集計して更新する。両者が不整合な場合は`results`を正として再構築する。

`warnings`も導出値であり直接追記せず毎回再計算する。

- 構成は「`case_warnings` + `results`配下の各`TaskResult.warnings`の集約」とし、重複を除いた順序付き一覧として保持する
- `results`から再構築する方式のため、再実行したRunnerが警告を出さなくなれば当該warningは自然に消える（追記方式では消えない）
- 終端状態（`completed`/`failed`/`canceled`）への遷移時に`warnings`をクリアしてはならない。証跡が失われる

`case_warnings`はタスクに紐づかないケース単位のwarning（例: `W_OPERATION_LOG_WRITE_FAILED`、`W_ARTIFACT_REQUIRES_EXTRACT`）を保持する。`results`から再構築できないため独立に保持し、再計算時に`warnings`へマージする。「今回のrunに関する警告」であるためrun開始時にクリアするが、Runner由来のwarningは`results`側にあるためこのクリアの影響を受けない。

### status.json最小保持項目

`/cases/<case_id>/status.json`は少なくとも`case_id`・`status`・`started_at`・`completed_at`・`status_counts`・`warnings`・`case_warnings`・`results`を保持する。

## 3.6 OperationLogEntry（ケース操作ログ）

ケース単位の操作ログは`/cases/<case_id>/operations_log.sqlite`に保存し、`actor.username`を必須記録して「誰が何をしたか」を追跡する。

対象は**ケース状態を変えた操作**に限る。状態を変えない参照操作は3.7節の`access_log.sqlite`へ分離して記録し、二重に記録する監査ログは設けない。Volatilityのアドホックジョブ（`docs/mcp/06-evidence-access.md`「Volatilityのアドホック実行」）は結果をケースディレクトリへ保存し、`operation_id`で状態を問われるため、受理・開始・終了をここへ記録する。

```python
class OperationResultStatus(str, Enum):
    SUCCESS = "success"
    FAILED = "failed"
    REJECTED = "rejected"


# OperationEventTypeの値集合は9章「enum規約」を正本とし、本節では重複定義しない


class ActorOrigin(str, Enum):
    CLI = "cli"
    API = "api"
    MCP_STDIO = "mcp_stdio"
    MCP_HTTP = "mcp_http"


class ActorInfo(BaseModel):
    username: str
    origin: ActorOrigin
    client: Optional[str] = None


class OperationLogEntry(BaseModel):
    timestamp: datetime
    case_id: str
    event_type: OperationEventType
    result_status: OperationResultStatus
    actor: ActorInfo
    operation_id: str
    request_id: Optional[str] = None
    host_id: Optional[str] = None
    artifact_id: Optional[str] = None
    capability: Optional[Capability] = None
    runner: Optional[str] = None
    task_id: Optional[str] = None
    error_code: Optional[str] = None
    error: Optional[str] = None
    retryable: Optional[bool] = None
    message: Optional[str] = None
    details: dict = Field(default_factory=dict)
```

条件付き必須ルール:

- `result_status=failed|rejected`時は`error_code`必須、`result_status=failed`時は`retryable`必須
- `event_type`がhost/artifact対象の場合は`host_id`必須、artifact対象では`artifact_id`必須
- `event_type`の値集合は9章「enum規約」を正本とする。本節と9章で二重定義しない
- `actor.username`は常に必須
- `actor.origin`は常に必須。CLI操作とMCP経由のエージェント操作を区別するために用いる
- `actor.client`はMCPクライアント名等の自己申告値。検証しないため識別の根拠にはしない

`operation_id`は、API/MCPが返したハンドルとログを突き合わせる唯一のキーである（11.2節「`operation_id`相関規約」）。MCPの`get_operation_status`はこのキーで当該操作のエントリを引き、ケース実行ロックと併せて操作単位の状態を導出する（`docs/mcp/07-tool-catalog.md`）。`CaseStatus`（3.5節）は`operation_id`を持たないケース集約であり、これは意図した設計である。「いまケースがどうなっているか」と「私が投入した操作がどうなったか」は別の問いであり、後者はログ側のキーで答える。

**唯一の例外は受理記録である。** `operation_accepted`は、呼び出し元へ`operation_id`を返す**前**に同期的に書き込み、書けない場合は操作を受理しない（`E_OPERATION_NOT_ACCEPTED`）。返したハンドルで後から状態を問える保証は、この記録が永続していることに全面的に依存する。best-effortにすると、記録が落ちた実行は「存在しない`operation_id`」と区別できなくなり、`get_operation_status`は受理済みの操作に対して`E_OPERATION_NOT_FOUND`を返す（`docs/mcp/07-tool-catalog.md`）。**果たせないハンドルを返さない**ことを優先し、受理そのものを失敗させる。

例外はこの1件に限る。開始・完了・タスク単位の記録は従来どおりbest-effortとし、欠落した場合の状態導出は`docs/mcp/07-tool-catalog.md`「状態の導出」が定める。

運用規約: `operations_log.sqlite`への書き込み失敗は`W_OPERATION_LOG_WRITE_FAILED`として`TaskResult.warnings`と`CaseStatus.warnings`へ集約し、状態変更操作自体は失敗にしない。集約先はイベントの単位に従い、Runnerタスクのイベントは当該`TaskResult.warnings`へ、それ以外のケース単位イベントは`case_warnings`へ追加する。`run`・`extract`はバックグラウンド実行時に標準エラー出力がログファイルへ向くため、集約は端末への出力とは独立に行う。

唯一の例外は`case_delete`の成功記録である。記録先が監査アーカイブであり（4.7節）、その時点でケースディレクトリは削除済みで集約先の`status.json`が存在しないため、書き込み失敗はプロセスのログ出力にのみ現れる。

## 3.7 AccessLogEntry（参照操作ログ）

MCPサーバによる参照操作は`/cases/<case_id>/access_log.sqlite`に記録する。契約の正本は`docs/mcp/06-evidence-access.md`とし、本節ではデータモデルを定義する。

`operations_log.sqlite`と分離するのは、ライタが別プロセスであること（`run`実行中にも並行して発生する参照のために3つ目のライタを追加するとロック競合の設計が必要になる）、保持ポリシーが異なること（操作ログは恒久保持、参照ログはサイズ上限による世代切り出し）、意味論が異なること（操作ログは状態変更を`operation_id`でAPIレスポンスと相関するが、参照は状態を変えず`operation_id`を持たない）による。

MCPサーバは投入系ツール（`start_analysis` / `start_extraction` / `cancel_analysis`）も公開するが、これらは
状態を変えるため`operations_log.sqlite`へ記録される。記録は既存のCase Manager経路で行われ、MCPサーバが
独自のライタとして加わるわけではない。したがって上記の分離理由はそのまま維持される。

```python
class AccessEventType(str, Enum):
    EVIDENCE_TREE = "evidence_tree"
    EVIDENCE_READ = "evidence_read"
    EVIDENCE_SEARCH = "evidence_search"
    ADHOC_QUERY = "adhoc_query"
    ADHOC_RESULT = "adhoc_result"  # Volatilityのアドホックジョブの結果の取得
    QUERY = "query"  # 記録レベル all のときのみ


class AccessResultStatus(str, Enum):
    SUCCESS = "success"
    DENIED = "denied"
    ERROR = "error"


class AccessFailurePhase(str, Enum):
    """どこまで到達して失敗したか。必須項目の条件はこの値で決まる。"""

    INPUT_INVALID = "input_invalid"  # パス規約違反等。対象を解決する前
    TARGET_NOT_FOUND = "target_not_found"  # artifact_id/パスが解決できない
    NOT_MATERIALIZED = "not_materialized"  # 実体が削除済み
    ACCESS_DENIED = "access_denied"  # 閉包検証・権限で拒否
    INTEGRITY_FAILED = "integrity_failed"  # ハッシュ検証で不一致
    TOOL_UNAVAILABLE = "tool_unavailable"  # 外部ツールが解析時と同じ条件で起動できない
    EXECUTION_FAILED = "execution_failed"  # 起動失敗・タイムアウト
    READ_FAILED = "read_failed"  # 対象は確定したが読み出しに失敗


class AccessRequestScope(str, Enum):
    """呼び出し側が要求した対象の広さ。要求値がnullである理由を確定させる。"""

    ARTIFACT = "artifact"  # artifact_idを指定した
    HOST = "host"  # host_idのみを指定し、配下の全アーティファクトを対象とした
    CASE = "case"  # ケース全体を対象とした


class AccessLogEntry(BaseModel):
    access_id: str
    timestamp: datetime
    case_id: str
    event_type: AccessEventType
    result_status: AccessResultStatus
    failure_phase: Optional[AccessFailurePhase] = None
    requested_scope: AccessRequestScope
    actor: ActorInfo
    request_id: Optional[str] = None
    host_id: Optional[str] = None
    artifact_id: Optional[str] = None
    requested_host_id: Optional[str] = None
    requested_artifact_id: Optional[str] = None
    relative_path: Optional[str] = None
    byte_range: Optional[str] = None
    sha256: Optional[str] = None
    capability: Optional[Capability] = None
    tool: Optional[str] = None
    tool_version: Optional[str] = None
    args: dict = Field(default_factory=dict)
    result_count: Optional[int] = None
    error_code: Optional[str] = None
    message: Optional[str] = None
```

**要求された値と検証済みの値を分ける。** 失敗した参照ほど記録が必要であるにもかかわらず、失敗の時点では検証済みの値が揃わない。両者を同じフィールドに載せると、「必須項目を満たせないので記録しない」か「値をでっち上げる」かのどちらかになる。

| フィールド              | 意味                                                                                         |
| ----------------------- | -------------------------------------------------------------------------------------------- |
| `requested_host_id`     | 呼び出し側が指定した`host_id`の生値。実在を検証していない                                    |
| `requested_artifact_id` | 呼び出し側が指定した`artifact_id`の生値。実在を検証していない                                |
| `requested_scope`       | 呼び出し側が要求した対象の広さ（下記）                                                       |
| `host_id`               | `case.yaml`で解決できた`host_id`。解決前に失敗した場合は`null`                               |
| `artifact_id`           | `case.yaml`で解決できた`artifact_id`。解決前に失敗した場合は`null`                           |
| `relative_path`         | 要求された相対パス。規約違反で拒否した場合も**要求文字列をそのまま記録する**（下記の上限内） |
| `sha256`                | 完全性検証を通過して得た値。検証前・検証失敗時は`null`                                       |

**要求値はすべて呼び出し側が与えた未検証の文字列である。** `relative_path`だけでなく`requested_host_id`・`requested_artifact_id`も同様であり、解決に失敗した識別子は任意の文字列でありうる。**そもそも解決できなかった理由が、その中身であることが多い。** 3つとも同じ規則で保持する。

- **1024バイトで切り詰める**
- 制御文字をエスケープする
- 切り詰め・エスケープを理由に記録自体を落とさない

「拒否された参照が何を指していたか」は監査の核心であり、記録しないという選択は取らない。

### 要求された対象の広さ（`requested_scope`）

`requested_scope`は`result_status`を問わず常に必須とする。**要求値がnullであることの意味を、記録の側で確定させる**ためである。

`search_strings`は`artifact_id`を省略した host 単位の走査を正当な使い方として認めている（`docs/mcp/06-evidence-access.md`）。この呼び出しが失敗した場合、`requested_artifact_id`はnullになる。`requested_scope`が無ければ、そのnullは「ホスト全体を走査した」と「何を要求されたか記録できなかった」の両方に読め、監査者はどちらか判別できない。これは本節が防ごうとしている**沈黙した欠落そのもの**である。

- `requested_scope=artifact`は`requested_artifact_id`が非nullであることを要求する。両立しないエントリは**規約違反**であり、書かない
- `requested_scope=host`は`requested_host_id`が非null、`requested_artifact_id`がnullであることを意味する
- `requested_scope=case`は`host_id`・`artifact_id`のいずれも指定されなかったことを意味する。記録レベル`all`の`event_type=query`（ケース全体を対象とした取得系クエリ）がこれにあたる

条件付き必須ルール:

- `timestamp`は常にUTC、`actor.username`と`actor.origin`は常に必須。参照元がCLIかMCPかを区別する（クライアント名は`actor.client`）
- `result_status=denied|error`時は`error_code`・`failure_phase`必須
- `result_status=success`時は`failure_phase`を`null`とする

**要求値の必須条件は、そのツールの入力形状が決める。** 呼び出し側が渡していない値を必須にすると、正当な呼び出しがログスキーマを満たせなくなる。規則は次の1つとする。

> **入力スキーマで必須のパラメータに対応する要求値は常に必須。任意のパラメータに対応する要求値は、呼び出し側が指定した場合に必須。**

入力スキーマの正本は`docs/mcp/07-tool-catalog.md`とする。本節の記録要件は、そこで定義された各ツールの必須／任意に従属する。

| `event_type`      | 対応ツール             | 常に必須の要求値                                              | 指定時のみ必須                               | `requested_scope`      |
| ----------------- | ---------------------- | ------------------------------------------------------------- | -------------------------------------------- | ---------------------- |
| `evidence_tree`   | `list_evidence_files`  | `requested_host_id`・`requested_artifact_id`                  | `relative_path`                              | `artifact`             |
| `evidence_read`   | `read_evidence_file`   | `requested_host_id`・`requested_artifact_id`・`relative_path` | —                                            | `artifact`             |
| `evidence_search` | `search_strings`       | `requested_host_id`                                           | `requested_artifact_id`・`relative_path`     | `artifact`または`host` |
| `adhoc_query`     | `query_registry_adhoc` | `requested_host_id`・`requested_artifact_id`・`tool`          | `relative_path`                              | `artifact`             |
| `adhoc_query`     | `start_adhoc_analysis`  | `requested_host_id`・`requested_artifact_id`・`tool`          | —                                            | `artifact`             |
| `adhoc_query`     | `start_adhoc_derivation`    | `requested_host_id`・`requested_artifact_id`・`tool`          | —                                            | `artifact`             |
| `adhoc_query`     | `start_indicator_search` | `tool`                                                      | —                                            | `case`                 |
| `adhoc_result`    | `get_adhoc_result` | `tool`                                                    | —                                            | `case`                 |
| `query`           | 取得系ツール           | —                                                             | `requested_host_id`・`requested_artifact_id` | 指定に応じて3値        |

`adhoc_result`の`requested_scope`を`case`とするのは、`get_adhoc_result`が`host_id`・`artifact_id`を入力に持たず、`operation_id`でジョブを指すためである。要求値は`null`のまま、ジョブの受理記録から解決できた`host_id`・`artifact_id`を検証済みの項目として記録する。

`event_type`ごとの検証済み項目の必須条件は`result_status`と`failure_phase`に依存する。

| `event_type`      | `result_status=success`時の必須                                               | 失敗時の必須                                                                                                                   |
| ----------------- | ----------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `evidence_tree`   | `artifact_id`                                                                 | —（要求値のみ）                                                                                                                |
| `evidence_read`   | `artifact_id`・`relative_path`・`sha256`                                      | `artifact_id`は解決できた場合のみ。`sha256`は`failure_phase=integrity_failed`のとき実測値を記録し、それ以外は`null`            |
| `evidence_search` | `artifact_id`（`requested_scope=host`の走査では`null`）・`result_count`       | `result_count`は打ち切り前に得た件数があれば記録する                                                                           |
| `adhoc_result`    | `artifact_id`（一括検索のジョブは`null`）・`tool`・`args`・`result_count`     | `artifact_id`はジョブの受理記録から解決できた場合のみ                                                                          |
| `adhoc_query`     | `tool`・`tool_version`・`args`・`result_count`（`start_adhoc_analysis` / `start_adhoc_derivation`の受理では`result_count`・`tool_version`は`null`。結果はジョブの終了記録に残る） | `tool_version`は`failure_phase`が`tool_unavailable`以外のとき、取得できていれば必須（`--version`自体が時間切れになった場合は取得できておらず`null`とする）。`result_count`は`execution_failed`で部分結果を得た場合のみ  |

`evidence_search`の`requested_artifact_id`を「指定時のみ必須」とするのは、`search_strings`が`artifact_id`を任意としてホスト全体の走査を認めているためである。**その走査がタイムアウトや読み出し失敗で終わったとき、要求値を必須にすると値をでっち上げるしか記録の手段がなくなる。** これは本Findingが解消しようとしている状況そのものであるため、成功時と同じ扱いへ揃える。ホスト全体を対象としたことは`requested_scope=host`が表す。

`evidence_read`の`sha256`を成功時のみ必須とするのは、パス不正・不在・未materialize・閉包拒否・完全性検証失敗のいずれもハッシュを得る前に終わるためである。`integrity_failed`だけが例外で、**そこでは実測したハッシュこそが記録すべき事実**である（期待値との不一致がその内容）。

`adhoc_query`の`tool`を失敗時も必須とするのは、どのツールを起動しようとしたかが分からない記録は監査として役に立たないためである。一方`tool_version`はツールを解決して初めて得られるため、`tool_unavailable`では要求できない。`--version`の取得そのものが時間切れになった場合も、得られていない値を作らず`null`とする（`failure_phase=execution_failed`）。

**記録する設定（`evidence`・`all`。本節「運用規約」）では、失敗した参照を記録しない・記録できないという状態を作らない。** 拒否された参照は「誰が何へ到達しようとしたか」を示す唯一の記録であり、成功した参照よりも監査上の価値が高い場合がある。検証を満たせないことを理由に記録を落とすと、access_logは「成功した参照だけの一覧」になり、本節が担う目的を果たさない。

`args`は**allowlist方式**とし、記録するキーを明示列挙する。アドホッククエリの再現性を担保する目的に必要な値のみを保持し、それ以外は構造的に到達しないようにする（15.8節の`details`と同じ方式）。

失敗時も同じallowlistを適用する。**失敗を理由にallowlistを緩めない。** 引数不正で失敗した呼び出しほど「何を渡そうとしたか」を残したくなるが、列挙外のキーを通す例外を設ければ、そこが鍵素材や証拠内容の流入口になる。allowlist内のキーだけで拒否された試行を再構成できるよう、列挙の側を設計する。

`start_adhoc_analysis`の`adhoc_query`の`args`は`tool`・`args`（`memprocfs.string_owner`・`string_mappings`の`strings`の`file`・`file_offset`、`pattern`・`yara_string`を含む、プラグインの引数そのもの）・`operation_id`（受理時）に限る。`start_adhoc_derivation`はこれに`max_bytes`を加える。引数の文字列を記録するのは、同じ引数で再実行して結果を再現する目的に必要だからであり、`query_registry_adhoc`の`query`と同じ扱いである。`adhoc_result`の`args`は`operation_id`・`cursor`・`limit`に限る。

`evidence_search`（`search_strings`）の`args`は`regex`・`ignore_case`・`context`・`offset_from`・`offset_to`・`limit`と、カーソルを伴う呼び出しかどうか（`continued`）に限る。`pattern`・`glob`は記録しない。`where`の値と同じく、モデルが証拠から写した文字列でありうるためである。`path`は`relative_path`に記録する（`evidence_read`と同じ）。

`event_type=query`の`args`は、記録するキーを`capability` / `intent` / `group_by` / `min_count` / `order_by` / `source` / `order` / `from` / `to` / `category` / `categories` / `category_mode` / `count_only` / `limit` / `fields`に限り（`intent`・`group_by`・`min_count`・`order_by`は`query_by_intent` / `summarize_records`の入力で、取得系3ツールは同じ記録形式を共有する）、`where`は**カラム名と演算子名だけ**を記録する（`{"channel": ["eq"]}`）。`where`の値は呼び出し側が与えた文字列であり、モデルが証拠から写した文字列でありうるため、監査証跡へ流入させない。失敗の`failure_phase`は、入力の誤り（`E_QUERY_INVALID_PARAM` / `E_QUERY_FIELD_UNKNOWN` / `E_QUERY_FILTER_UNSUPPORTED` / `E_QUERY_CATEGORY_INVALID` / `E_QUERY_DATETIME_INVALID` / `E_QUERY_CURSOR_INVALID`）を`input_invalid`、対象が解決できない場合（`E_QUERY_CASE_NOT_FOUND` / `E_INPUT_NOT_FOUND` / `E_QUERY_CAPABILITY_NOT_FOUND`）を`target_not_found`、読み取りに到達して失敗した場合（`E_QUERY_STORE_BUSY` / `E_QUERY_STORE_CHANGED` / `E_QUERY_STORE_OUTDATED` / `E_QUERY_LOCK_UNREADABLE` / `E_INTERNAL`）を`read_failed`とする。実在しないケースへの呼び出しは、記録先が存在しないため記録しない。

運用規約:

- `access_log.sqlite`は最初の追記で作る。記録しない設定（`off`、および`query`を記録しない`evidence`で取得系ツールだけを使う運用）ではファイルを作らない
- 記録レベルは`mcp.access_log.level`（`off` / `evidence` / `all`）で制御する。既定は`evidence`とし、`normalized.sqlite`への通常クエリは記録しない。通常クエリの結果は`normalized.sqlite`から再現できるのに対し、証拠ファイルの参照は「誰がその内容を見たか」という復元不能な事実であるため
- `access_log.sqlite`への追記失敗は`W_ACCESS_LOG_WRITE_FAILED`として扱い、参照操作自体は成功させる
- append-only運用とし、既存行の更新・削除を禁止する（9章「ログ保全規約」と同一）
- **`journal_mode=WAL`と`busy_timeout`を前提とする。** MCPサーバをstdioトランスポートで運用する場合、クライアントごとに別プロセスが起動し、複数プロセスが同一ファイルへ同時に追記するためである（`docs/mcp/01-api-overview.md`）
- ケース削除時は`operations_log.sqlite`と同様にケース外アーカイブ領域へ退避する。「誰がケースを削除したか」だけが残り「誰が証拠を閲覧したか」が消える状態を作らないため
- サイズ上限（`mcp.access_log.max_bytes`）による世代切り出しを行う。切り出した古い世代の保持方針は未確定（`docs/mcp/05-open-issues.md`）

## 3.8 InvestigationRecord（調査記録）

調査役が書いた解釈を、ケースに属するサーバー上の1か所に残す。初稿、追質問への回答、判断の変更、報告の各版（マイルストーン）、判断の根拠と引用が、ここだけで全部そろう。別の会話・別のクライアント・別の調査役が、このレコードだけから、判断を落とさずに最新の報告までたどり、続きを書ける。契約の正本は`docs/mcp/07-tool-catalog.md`「`record_investigation`」「`get_investigation_record`」とし、本節はデータモデルを定める（ADR-0260）。

記録は証拠と解析結果から分ける。`normalized.sqlite`・`_meta.json`・`case.yaml`・参照ログには何も書かない。観測は、原資料の場所（`artifact_id`・原位置）と、観測を得た呼び出し（ツール・実引数）で証拠を指し、証拠の値は複写しない。任意の機能であり、記録が無くても他のツールは止まらない（2026-12-14の決定）。

### 保存先と世代

`/cases/<case_id>/investigation-<世代>.sqlite`。`<世代>`は`case.yaml`の`creation_operation_id`（ADR-0021）のSHA-256の先頭32桁（16進）で、ケースを削除して同じ`case_id`で作り直せば別の名前になる。

- 呼び出しは開始時に読んだ`creation_operation_id`から名前を決め、その名前のファイルにだけ書く。ファイルの`meta`表（`creation_operation_id`の全体と`schema_version`）と、そのときの`case.yaml`の値が、呼び出しの持つ値と等しいことを、追記のトランザクションの中で確かめる。一致しなければ行を書かず`E_QUERY_CASE_MANIFEST_CHANGED`とする。削除と再作成の後に遅れて書く古い呼び出しは、古い世代の名前のファイルを作るだけで、新しいケースの読み出しはそれを読まない
- 最初の追記で作る。ケースのディレクトリがあるときだけ作り、作り直さない（削除と並行した追記は失敗する）。ケースのディレクトリの中に一時名で、**ロールバックジャーナルのモード**で作り、`meta`とスキーマの版（`PRAGMA user_version`）をコミットし、**初期化の接続を閉じて**スキーマをメインのファイルだけが持つ状態にし、上書きしないリンクで世代の名前として公開する。競合に負けた作成者は一時ファイルを捨て、公開されたファイルを開く。公開した後に**書き手が**開いて`journal_mode=WAL`にする（stdioでは複数のサーバプロセスが書く。3.7節と同じ）。**読み手は`journal_mode`を変えない**（`busy_timeout`だけを設定し、`query_only`で開く）。公開直後・最初の追記の前に読んでも、ファイルは公開されたままである
- 読み手は現在の世代のファイルだけを開く。**無ければ「調査はまだ無い」（空）**とし、エラーにしない。あるのに開けない・`meta`が読めない・`meta`が名前と合わない・未知の版・壊れているときは`E_RECORD_UNAVAILABLE`とする
- **ケースと運命を共にする。** ケース削除（4.7節）はケースのディレクトリごと消し、退避しない。参照ログ（3.7節）は誰が証拠を見たかの監査で退避するが、この記録は存在しないケースの作業の状態である

### 版と書き込みの規則

1つのケース世代に複数の調査（`investigation_id`）を持てる。同じケースを繰り返す訓練でも別の調査の結論は混ざらない。調査ごとに、**更新番号**（1から始まる単調増加の整数）で全部の追記を並べる。

- 呼び出しの成功は更新1つ（番号を1つ進める）。呼び出しの中の操作は順に適用され、**同じ更新に属する**。追記だけで、既存の行の更新・削除をトリガーで拒む（`staging`を除く）
- 実体（観測・所見・候補・範囲）は**版**を持つ。変更は新しい版の追記、撤回は`withdrawn`の版の追記で、前の版は消えない。「現在の状態」は、更新番号がその時点以下の最新の版から求める。**実体の版を追記する操作と、判断を変えない回答が依拠した版を記録する操作（`keep_finding`）のたびに、変更の記録（`change`）を1件残す**（観測・所見・候補・範囲のすべて）。`keep_finding`は版を増やさない`unchanged`の記録で、同じ版に別々の質問から複数の記録がつきうる。変更前後の本文は版の本文を引く
- 書き手は最後に見た更新番号（`base`）を渡す。**`base`が調査の最新の更新番号でなければ、書き込み全体を拒否**する（`E_RECORD_CONFLICT`）。実体ごとの競合の判定や役割・リースは置かない（ローカルのstdioと調査役1人が前提）
- **再送の規則。** 呼び出しの処理は、トランザクションの中で次の順に行う。呼び出し自身の項目（`update_id`・`kind`・`base`・`ops`の件数と大きさ）は先に読むが、**各操作の中身は、(1)(2)を通った後に初めて読み、検証する**。(1) `update_id`が同じ調査に既にあるか。あれば内容のダイジェストを比べ、同じなら**保存した最初の結果を、操作の検証・`base`の照合・`staging`の存在確認のいずれもせず**`replayed: true`で返し、違えば`E_RECORD_INVALID`。(2) `base`の照合。(3) 操作の検証。(4) 追記。`update`表は`update_id`・内容のダイジェスト・最初の結果（`applied`・`new_versions`・`report_no`のJSON）を持つので、応答が失われた後の再送（`publish_report`で`staging`が消えた後を含む）も同じ形で答える。`update_id`の範囲は調査ごとで、再送の識別だけに使う。

### 表

| 表 | 内容 |
| --- | --- |
| `meta` | `creation_operation_id`、`schema_version` |
| `investigation` | `investigation_id`、題名、作成の更新番号 |
| `update` | `(investigation_id, update_no)`、`update_id`、内容のダイジェスト、最初の結果、`kind`（`checkpoint`・`draft`・`followup`・`correction`・`consolidation`）、`base`、記録時刻（UTC）、`actor`（`ActorInfo`の写し。3.6節）、`declared_label`（自己申告。認証ではない）、`server_version`（この更新を書いたサーバーの版。`VERSION`） |
| `entity_version` | `(investigation_id, kind, entity_id, version)`、`update_no`、本文JSON、`withdrawn`、`reason` |
| `question` | `(investigation_id, question_id)`、`update_no`、質問の本文、回答の本文、`report_no`（この質問が続きを読んだ報告。省くと、質問を記録した時点の最新の報告） |
| `change` | 版を追記する操作と`keep_finding`ごとに1件: `update_no`、`question_id`（あれば。同じ更新の質問か以前の質問。同じ更新に質問が1件なら省いた`change`はその質問に付く）、`entity_kind`、`entity_id`、変更前の版（新規は`null`）・変更後の版（`unchanged`は依拠した版）、`change_kind`（`new`・`strengthen`・`correct`・`weaken`・`withdraw`・`hold`・`resolve`・`unchanged`）、理由、根拠の観測ID、影響する節ID |
| `report` | `(investigation_id, report_no)`、`update_no`（この更新で保存した）、`label`（任意） |
| `report_section` | `(investigation_id, report_no, section_id)`、位置、見出し、本文（表・脚注を含む）、本文のSHA-256 |
| `report_ref` | 節が引いた所見・候補と版、`role`（`assert`＝現行の判断として引く、`note`＝撤回・訂正の説明として引く） |
| `report_cite` | 節が引いた観測 |
| `report_rows` | 節が`[row:<mark>]`で指す行（`mark`・`_ref`・`where`。ADR-0318）。`staging_rows`は途中の節の同じもの |
| `staging` | 分けて送る報告の途中の節（本文と引用を持つ）。公開または破棄まで読み出しに現れず、公開または破棄で消える（唯一の更新・削除できる表） |

`entity_version.kind`と本文:

| 種類 | 本文の項目 |
| --- | --- |
| `observation` | `host_id`、`utc`（`YYYY-MM-DDTHH:MM:SS.fffffffffZ`または`null`）、`time_meaning`、`fact`（500文字以内）、`tool`（引用した結果を返したツール）・`arguments`（その呼び出し）、`artifact_id`、`locator`（**引用した項目の識別**。`row`以外は、保存した`arguments`の結果の中の項目を指す。形は`docs/mcp/07-tool-catalog.md`「観測の`locator`」。`arguments`はツールの入力検証に通して保存し、呼び出しは実行しない）、`transcribed`（モデルが転記した値。常に`true`。`locator`のうちサーバーが補う値は`docs/mcp/07-tool-catalog.md`「観測の`locator`」）、`pinned`（サーバーが書く、引用した結果の固定。`summarize_records`は読むストアの世代の指紋、証拠ファイルを読むツールは記録されたファイルのダイジェスト（無ければ`null`）。読み出しで今のものと比べ、実行はしない。`docs/mcp/07-tool-catalog.md`「固定」）。一意の組は`(host_id, artifact_id, tool, arguments, locator, time_meaning)`（`arguments`・`locator`はオブジェクトの内容で比べる。ただし`row`の`locator`は`where`を除いて比べる。行は`ref`が指すためである。`docs/mcp/07-tool-catalog.md`「観測の`locator`」の「同じ原位置の判定」）で、同じ原位置でも時刻の意味が違えば別の観測（例: 同じ行の`last_updated`と`last_write_time`）。転記の誤りは新しい版（訂正）か撤回で直す |
| `finding` | `question`（問い）、`target`・`period`、`statement`（500文字以内）、`confidence`（`observed`・`supported`・`hypothesis`）、`alternative`、`observation_ids[]`、`hosts[]`。1つの判断は1つの所見にする（設定の存在・起動・取得の成功は別々） |
| `candidate` | 片側の観測・保留。`observation_ids[]`、相手の候補、片側のままの理由、次に調べる資料と条件、`resolved_by`（所見ID・除外の理由） |
| `coverage` | `host_id`、`viewpoint`（八観点）、`scope`、`state`（`pending`・`partial`・`hit`・`no_hit`・`unavailable`）、`result`、`next_check`、`reason`、`searches[]`（実際の照会の資料・期間・条件・除外・結果）。範囲の差分は、新しい版かつ追加する`searches`で表す |

`reason`・`result`・`next_check`・`fact`・`statement`は各500文字以内、ID（調査・実体・質問・節・報告のラベル）は128文字以内。上限を超える入力は切らず`E_RECORD_LIMIT`とする。機密値は書かず、値のある場所だけを書く規約をツールの説明に置く。

### 報告の版（マイルストーン）

1回の`publish_report`が報告の版を1つ作り、初稿も最初の報告の版である。**最終かどうかの印は持たない**。最新の報告が現在の報告で、追加の調査の後は、その報告から続ける。

- 各報告の版は、**すべての節**の本文と順序を持つ（変更の無い節も複製する。報告1つが16,000〜19,000文字で、1調査に10版でも約0.5 MB）。節ごとに引いた所見・候補と版と`role`（`report_ref`）、引いた観測（`report_cite`）を持つ
- **報告が突き合わせる記録の状態は、その報告を保存した更新（`update_no`）**で、同じ更新の中で`publish_report`より前に追記した実体を含む。`publish_report`は更新の最後の操作でなければならない。検査・「その報告より後の変更」・再開の起点は、すべてこの更新番号で、別の基準版は持たない
- 報告は**全部そろって初めて公開される**。1回に収まらない報告は、`stage_section`で節を本文と引用ごと送り、`publish_report`が**予定の節の一覧**（節IDを順に並べたもの）を渡して、`staging`の節がその一覧と過不足なく一致したときだけ1つの版になる。末尾の欠落・余分な節・位置の欠けは`E_RECORD_INVALID`で、何も公開されない
- 節の参照の`role`: 現行の判断として引くものは`assert`、撤回・訂正を説明するために引くもの（撤回済みの版、または差し替えられた版を指す）は`note`。`check`は`role`だけで機械的に判定し、本文の意味は読まない

### 読み出しの時点（`as_of`・`from_report`）

`as_of=V`（調査の更新番号）の読み出しは、次を返す。

- 実体は、更新番号がV以下の最新の版
- 報告は、更新番号がV以下の最新の報告M。変更は、`M`の更新番号より**後**でV以下のもの。復元（Vの時点の状態）と、過去の報告Mから現在までを読む操作（`from_report=M`。`M`の更新番号より後の変更）は別の指定とする。報告と同じ更新の変更はその報告に含まれ、二重に適用しない
- `from_report=M`と`as_of=V`は併用でき、Mの更新番号より後でV以下の更新を返す（`V`がMの更新番号より前なら不正）。再開では、最初に決めた最新の更新番号をすべての呼び出しの`as_of`に渡し、実体と差分を同じ時点にそろえる
- 例: 更新1に初稿（報告1）、2に補強、3に統合稿（報告2）、4に撤回があるとき、`as_of=2`は報告1と更新2、`as_of=3`は報告2、`as_of=4`は報告2と更新4。`from_report=1`は報告1から現在までで、更新3（報告2）も参照できる。`from_report=1&as_of=3`は更新2と3
- 報告に引かれない所見・候補・範囲、所見が引く観測の原位置・転記、質問・回答の全文は、報告からは復元できない。**復元は、報告と、実体の状態（`findings`・`candidates`・`coverage`・`observations`）と、質問（`questions`）と、報告より後の変更を、同じ`as_of`で続けて読む**（`docs/mcp/07-tool-catalog.md`の再開の手順）。まだ報告を保存していない調査は、更新1からの変更と実体で復元する
- ページ送りは、最初に決まったVに固定する（途中で追記されても最初のVの状態を最後まで返す）。**カーソルは、ケースの世代・調査・`view`・絞り込み・Vを束縛し**、ケースを削除して作り直した同じ`investigation_id`の旧いカーソルは`E_QUERY_CURSOR_INVALID`（`details.reason`は`case_generation`）で拒む。過去から再開しても、続きの書き込みは調査の最新の更新番号を`base`に要する

### 引用の再オープン

読み出しは、観測ごとに`reopen`を返す。引用した場所を読み直す呼び出し（`{tool, arguments}`。`row`以外は、保存した`arguments`のままに、項目を選ぶ`select`を加える）を返す。作れない・もう同じものを読まないときは、`{available: false, reason, written_by_version}`を返し、**記録の読み出しは失敗しない**。理由は、`tool_unknown`（そのツールはもう引用できる結果を返すツールではない）、`locator_shape_mismatch`（保存した形が、今のサーバーがそのツールに取る形と合わない）、`store_generation_changed`（引用した行の`_ref`が持つ世代、集約の`pinned`、または圧縮ストアのヒットの`store_id`が、今のストアと違う。再解析等）、`artifact_changed`（証拠ファイルの登録されたダイジェストが引用時と違う、またはファイルが無い）、`adhoc_result_deleted`（アドホックジョブの結果が削除された）。`written_by_version`はその観測を書いた更新の`server_version`。名前の対応表（改名・別名）は持たず、後方互換の層も作らない。

### 検査

保存済みの報告の検査は、**その報告の更新番号の時点の記録**で判定する。後日の撤回で過去の報告が`stale`にならない。本文の変更が申告されたかは、前の報告の更新番号より後から、この報告の更新番号まで（保存前の案は`as_of`まで）の間の`change`が節を挙げているかで判定する。最新の記録との差は、別の一覧（`later_changes`）で示す。項目は`docs/mcp/07-tool-catalog.md`「`get_investigation_record`」の`check`に従う。検査が見るのは書かれたものと節の参照の`role`だけで、記録に無い所見、節の本文と所見IDの意味の食い違いは検出できない。

### 容量

1つの項目の長さ（500文字・IDは128文字など）、1つの節32 KiB、1つの報告256 KiB（指す行は1,000件）、1回の呼び出し1 MiB・操作100件。**調査全体の大きさには上限を置かない**（報告をすべて保存するので記録は版の数に比例して増え、上限で調査を止めることは目的に反する。ディスクが満杯になれば`E_DISK_FULL`）。上限を超える入力は切り捨てず`E_RECORD_LIMIT`とする。報告1つ約16,000〜19,000文字（IR05の最終報告）、観測250件・所見50件の調査で、記録は数MBに収まる見立て。一覧の件数に固定の上限は置かず、すべての一覧はページ送りで最後まで読める（`docs/mcp/07-tool-catalog.md`）。
