# 5. Configuration Files

設定ファイルは `config/` 配下に配置する。

- `config/config.yaml`: 解析パイプライン設定（`outputs`、`concurrency`、`capabilities`、`extract`）
- `config/mcp.yaml`: MCPサーバ設定（`mcp`、`capability_tags`、`registry_category_tags`）
- `config/tools.yaml`: ツール実行パス（`tools.*`）。環境ごとの生成ファイルで、リポジトリでは管理しない（本章「ツール実行パス」）
- `config/setup-tools.yaml`: setup-tools の配布元設定（`setup-tools pin`が最新版を解決する元）
- `config/setup-tools.lock.yaml`: setup-tools が導入する版・URL・SHA-256の固定（`setup-tools pin`が生成する。本章「`setup-tools.lock.yaml`」）
- `config/volatility3-requirements.txt`: Volatility 3のvenvへ導入するPythonパッケージの版とハッシュの固定（`setup-tools pin --tool volatility3`が生成する。本章「`volatility3-requirements.txt`」）
- `config/speakeasy-requirements.txt`: speakeasyのvenvへ導入するPythonパッケージの版とハッシュの固定（`setup-tools pin --tool speakeasy`が生成する。本章「`speakeasy-requirements.txt`」）
- `config/extract_profiles/*.yaml`: ディスクイメージ抽出プロファイル（15.4節が正本）

既存Runner間の有効/無効切り替えや優先順変更は`config/config.yaml`の変更のみで完結する。新規Runnerクラスの導入はコード実装を伴う。

## config.yamlとmcp.yamlの分割基準

書き込み側（`run`・`extract`が消費し、変更すると再解析を要する設定）を`config/config.yaml`、読み出し側（`mcp`のみが消費し、変更しても再解析を要さない設定）を`config/mcp.yaml`に置く。

|                | `config/config.yaml`            | `config/mcp.yaml`                                    |
| -------------- | ------------------------------- | ---------------------------------------------------- |
| 消費プロセス   | `run` / `reanalyze` / `extract` | `mcp`                                                |
| 変更時の再解析 | 必要                            | 不要                                                 |
| 主な変更契機   | Runner追加・Capability追加      | 運用チューニング（件数上限・タイムアウト・除外パス） |

`capability_tags`・`registry_category_tags`は`query_by_intent`のタグ解決インデックス、`intents`はそのインデックスを引くintent定義であり、いずれも解析パイプラインは参照しないため`config/mcp.yaml`に置く。

`mcp`は両ファイルを読み込む。`capabilities`（coverage算出とCapability→Runner解決）は`config/config.yaml`側にあるため、プロセス単位で完全に分離されるわけではなく、「基盤定義（config.yaml）＋サーバ挙動（mcp.yaml）」の層分離である。

`recmd`ブロックは`capabilities.registry_entries.runners[].recmd`としてRunnerエントリ内にネストしており、Schedulerが`runner_config`としてRunnerへ引き渡す構造（7章）と一体である。別ファイルへは切り出さない。

## 設定ファイルの読み込みエラー

`config/config.yaml`・`config/mcp.yaml`・`config/tools.yaml`・setup-tools設定・setup-toolsのlockのいずれについても、読み込みは次の3層でエラーを分類する。パーサーや検証ライブラリの例外をそのまま外へ出さない（4.9節と同じ方針）。

| 層             | 条件                                                | コード                                                      |
| -------------- | --------------------------------------------------- | ----------------------------------------------------------- |
| 存在           | ファイルが存在しない                                | `E_CONFIG_FILE_NOT_FOUND` / `E_SETUP_CONFIG_NOT_FOUND`      |
| 読み込み・構文 | YAML構文エラー、UTF-8以外の文字コード、非マッピング | `E_CONFIG_FILE_INVALID` / `E_SETUP_CONFIG_INVALID`          |
| スキーマ       | 構文は妥当だが定義内容が不正                        | `E_CONFIG_CAPABILITIES_INVALID` / `E_CONFIG_MCP_INVALID` 他 |

空ファイルは「設定なし」として既定値で扱う。一方、内容がマッピング以外（リストやスカラー）の場合は既定値へ縮退させずエラーとする。設定ミスを既定値で沈黙させると、意図しない設定で解析が完走してしまうためである。

`allow_missing`を指定する読み込み（`config/tools.yaml`など）で既定値へ縮退するのは、ファイルが存在しない場合に限る。

Runnerエントリー内の任意ブロック（`volatility`・`recmd`・`mftecmd`）もスキーマ層の検証対象とし、`config.yaml`の読み込み時に型と値域を検査する。Runnerの実行時に読み解いて不正値を既定値へ縮退させると、上と同じ「設定ミスの沈黙」となり、誤った設定のまま解析が完走してしまう。

### 未知キーの扱い

**設定スキーマは未知キーを拒否する。** `config/config.yaml`・`config/mcp.yaml`・setup-tools設定・setup-toolsのlock・抽出プロファイルの全モデル、およびそれらの入れ子（Runnerエントリ、Runner任意ブロック、`mcp`配下の各セクション）に適用し、階層の深さによる例外を設けない。違反は当該ファイルのスキーマ層エラー（`E_CONFIG_CAPABILITIES_INVALID` / `E_CONFIG_MCP_INVALID` / `E_SETUP_CONFIG_INVALID` / `E_EXTRACT_PROFILE_INVALID`）とする。

消費側は宣言済みフィールドのみを読むため、未知キーを保持して先へ進めることは「受理したが読まない」に等しい。`mftecmd.recover_slack`の綴り誤りは検証を通過し、当該Runnerは既定値で実行される。この結果、利用者が要求したより狭い範囲の解析が完走し、**取得されなかった証跡が「その証跡が存在しなかった」という調査結果として提示される**。フォレンジックの成果物としてこれは誤りであり、設定ミスとして失敗させるほうが安全である。

前方互換のための「何でも受け入れる」名前空間は設けない。将来そうした拡張が必要になった場合も、明示的に宣言したバージョン付きキーの内側に限定し、スキーマ全体の緩和では実現しない。緩和は上記の沈黙をあらゆる階層へ戻すためである。

エラーメッセージには**拒否したフィールドの完全なパス**を含める（例: `capabilities.mft_entries.runners.0.mftecmd.recover_slak`）。未知キーは他の設定エラーと違い、利用者がメッセージから場所を推測できない唯一の種類である。CLIは送出された例外の文字列のみを表示するため、パスを検証ライブラリの例外内部に残してはならない。

`extract`セクション（本章「extractステージ設定」）は最終仕様として定義済みだが未実装であり（12章）、現行スキーマは宣言していない。したがって`config/config.yaml`へ記述すると未知キーとして拒否される。未実装の設定を受理して黙って無視すれば、`snapshots: true`が反映されないままVSS世代を取り落とすことになり、上と同じ沈黙になる（12章「extractステージの未実装機能」が実装上の要件として掲げる「未実装オプションをCLIが受理したように見せない」に対応する）。

## バージョン番号表

プロダクトversionの単一正本はリポジトリルートの`VERSION`ファイルとし、CLI `version`コマンドはこの値を表示する。形式はCalVer `YYYY.MM.MICRO`（ゼロフィルなし、`MICRO`は`0`スタートの月内リリース連番）とし、プレリリースだけ末尾に`aN`（アルファ）・`bN`（ベータ）・`rcN`（リリース候補）を付けられる（`N`は1以上でゼロフィルなし。例: `2026.12.0a1`、`2026.12.0b1`）。`VERSION`にも`pip`のメタデータにもPEP 440の正規形をそのまま書き、`v`は付けない。`yyyymmdd`、`yyyymmdd.postN`、`YYYY.MM.MICRO.postN`、`.devN`、ローカル版（`+...`）、`-alpha`のようなハイフン表記は採用しない。

| AtoAmi version | schema_version compatibility |
| -------------------------- | ---------------------------- |
| `2027.1.0a1`               | `1.x`を受理、`2.x`以降は拒否 |

## ツール実行パス

`config/tools.yaml`は`tools`マッピングのみを持つ。並列実行設定は`config/config.yaml`側であり（本章「並列実行設定」）、このファイルには置かない。

`config/tools.yaml`は、その環境のどこにツールを置いたかを記録する環境ごとのファイルであり、リポジトリでは管理しない（`.gitignore`の対象）。`setup-tools install`・`update`が記録し、ファイルが無ければ作る（11章「`setup-tools`仕様」）。手で書く場合は下の例にならう。ファイルが無いまま`run`・`reanalyze`を実行すると、`E_CONFIG_FILE_NOT_FOUND`で止まり、メッセージで`setup-tools install`を案内する。MCPのアドホッククエリは従来どおり、そのツールを使えないものとして扱う（`docs/mcp/06-evidence-access.md`の可用性。`E_ADHOC_TOOL_UNAVAILABLE`）。ファイルはあるが要るキーが無い場合は、本章「run時のtools必須条件」のエラーになる（両者は別のエラーである）。設定を書いて試すときは`--tools-config`で別のファイルを渡せる。

```yaml
tools:
  volatility3: C:/Tools/volatility3/venv/Scripts/vol.exe
  hayabusa: C:/Tools/Hayabusa/hayabusa.exe
  evtx_dump: C:/Tools/evtx/evtx_dump.exe
  recmd: C:/Tools/RECmd/RECmd.exe
  amcache_parser: C:/Tools/AmcacheParser/AmcacheParser.exe
  lecmd: C:/Tools/LECmd/LECmd.exe
  jlecmd: C:/Tools/JLECmd/JLECmd.exe
  juntei: C:/Tools/juntei/juntei.exe
  mftecmd: C:/Tools/MFTECmd/MFTECmd.exe
  pstrings: C:/Tools/pstrings/2026.11.1/pstrings.exe
  memprocfs: C:/Tools/MemProcFS/venv/Scripts/python.exe
```

上の例は、同梱`config/config.yaml`が`enabled: true`とする全Runnerが要求するキーを網羅する。キー名の正本はRunnerレジストリの`required_tool_key`（`atoami/runners/catalog.py`）であり、本例はこれに一致させる。任意のキーの`tools.tesseract`（実行ファイル）と`tools.tessdata`（言語データのディレクトリ）は、`setup-tools`が記録するか利用者が指定するTesseractの場所で、無くても`run`は止まらない（10章10.19）。必須判定はRunner単位であるため（本章「run時のtools必須条件」）、あるRunnerを`enabled: false`にすれば対応するキーは不要になる。

既定構成では要求されないキーを次に示す。要求される条件を満たさない限り、記述しても参照されない。

| キー                    | 要求される条件                                                                              |
| ----------------------- | ------------------------------------------------------------------------------------------- |
| `tsk_fls`               | `extract.bodyfile_backend: tsk`を明示指定した場合（本章「extractステージが要求するtools」） |
| `tsk_icat` / `tsk_mmls` | 既定構成では不要（同節）                                                                    |
| `mquire`                | MquireRunnerが未実装（2章「未実装モジュール」）                                                                 |
| `dotnet`                | 実行対象Runnerのツールのパスが`.dll`の場合（本章「EZ ToolsのLinuxでの実行」）               |
| `rg`                    | MCPの`search_strings`が`pattern`で検索する場合（`docs/mcp/06-evidence-access.md`「`search_strings`」）。`run`は要求しない |
| `yara_x` / `die` / `capa` / `floss` | MCPのファイルを対象にする解析（`docs/mcp/06-evidence-access.md`「ファイルを対象にする解析」）がそのツールを実行する場合。`run`は要求しない。`die`はDetect It Easyのコマンドライン版`diec`のパスである |
| `node` / `cyberchef`    | MCPの`cyberchef.bake`（`docs/mcp/06-evidence-access.md`「CyberChef」）を実行する場合。`node`はNode.jsの実行ファイル、`cyberchef`はCyberChefのパッケージを導入したディレクトリ（`node_modules`を持つ）。`run`は要求しない |
| `speakeasy`             | MCPの`speakeasy.emulate`（`docs/mcp/06-evidence-access.md`「エミュレーション」）を実行する場合。値はspeakeasyのvenvの`speakeasy`の実行ファイルである。`run`は要求しない |
| `sevenzip`              | MCPの`sevenzip.list`・`sevenzip.extract`（`docs/mcp/06-evidence-access.md`「7-Zip」）を実行する場合。値は7-Zipのコマンドライン版（Linuxは`7zz`、Windowsは`7z.exe`。同じ場所に`7z.dll`を置く）。`run`は要求しない |
| `yara_forge`            | `yara_x.scan`の`rule_set`に`forge-core`・`forge-extended`・`forge-full`を使う場合。値は実行ファイルではなく、3つの規則のファイル（`yara-rules-<パッケージ>.yar`）を置いたディレクトリのパスである。`run`は要求しない |

キー名はOSに依らず共通で、値のみがホストOSに応じた絶対パスとなる（Linux例: `volatility3: /opt/volatility3/venv/bin/vol`、`hayabusa: /opt/hayabusa/hayabusa`）。

`tools.hayabusa`に手で置いたHayabusaを指定する場合は、`config/profiles.yaml`へ`atoami`プロファイルを足す（本文は8章「Hayabusaの起動（HayabusaRunner）」）。`setup-tools`で導入したHayabusaには足してあるが、足す前の版で導入した環境は`install`か`update`の再実行が必要である（11章「Hayabusaの出力プロファイル」、ADR-0268）。

LinuxではEZ Toolsの`tools.*`に`.dll`のパスを書き、`tools.dotnet`を併記する（本章「EZ ToolsのLinuxでの実行」）。

### EZ ToolsのLinuxでの実行

EZ ToolsのうちRunnerが用いるRECmd・LECmd・JLECmd・MFTECmd・AmcacheParserは、.NET 10ランタイム上でLinuxでも動く。配布物の`<Tool>.dll`を`dotnet`で起動する。

- `tools.<key>`には`.dll`のパスを、`tools.dotnet`には`dotnet`本体のパスを書く（Linux例: `recmd: /opt/atoami/tools/eztools/net/RECmd/RECmd.dll`、`dotnet: /opt/atoami/tools/eztools/dotnet/dotnet`）
- ツールのパスが`.dll`（大文字小文字を区別しない）であれば、`[tools.dotnet, <.dllのパス>, 引数...]`で起動する。判定はパスだけで行い、実行環境では分けない（8章「外部ツールの起動」）
- `tools.dotnet`を必須とするのは、実行対象Runnerのツールのパスに`.dll`がある場合に限る（本章「run時のtools必須条件」）
- .NETはICU（`libicu`）を必須とする。ICUを使わないモード（`DOTNET_SYSTEM_GLOBALIZATION_INVARIANT`）へは切り替えない。ICUは利用者がOSのパッケージとして導入する（Ubuntu 26.04では`libicu78`）。無い場合は`setup-tools`が取得を始める前に止める（11章）。導入後に取り除かれた場合は、.NET自身が起動時に中止し、そのメッセージを伴う`E_TOOL_EXEC_FAILED`となる
- カルチャは`LC_ALL=C.UTF-8`で固定して起動する。利用者のシェルのロケールに出力を左右させないためである（8章「.NETツールのカルチャ」）
- PECmdは取得も使用もしない。Prefetchは両方の実行環境で自前の`SccaPrefetchRunner`が読む（10.4節、ADR-0274）
- AmcacheParserは、Linuxではx64でだけSQLiteを使える。2026.10が`Inventory*.db`を読むために同梱するSQLiteのネイティブライブラリが、Linux用はx64（`libe_sqlite3.so`）だけのためである（本章「EZ Toolsの署名検証」）。ほかのEZ Toolsはマネージドコードだけで、.NETランタイムのあるアーキテクチャならどれでも動く。aarch64で、`Amcache.hve`だけを読む場合に動くか、SQLiteを読む段で失敗するかは確かめていない（12章）
- Windowsの.NETランタイム（.NET 10）は利用者が導入する。`setup-tools`は導入しないが、見つからなければ`E_SETUP_DOTNET_NOT_FOUND`で入手先を示して止まり、配置と記録を取り消す（11章「EZ Toolsの導入」、ADR-0118・ADR-0211）。導入しないまま`run`すると、EZ Toolsを使うタスクは.NETのホストの出力を伴う`E_TOOL_EXEC_FAILED`となる。Linuxで`setup-tools`が導入したランタイムがツールの求める版を満たさない場合も、同じエラーで`dotnet_releases_url`と`pin`による更新を案内する（11章「EZ Toolsの導入」）
- ランタイムとICUの用意の仕方、および`tools.yaml`の書き方で却下した代替案はADR-0028。ランタイムは版を固定したtarballを直接取得して照合する（本章「`setup-tools.lock.yaml`」、ADR-0045）

`config/setup-tools.yaml`の`eztools`は次のキーを持つ。どちらも`setup-tools pin`だけが読み、`install`・`update`は読まない。

| キー                  | 既定値                                                                          | 用途                                                                                                                              |
| --------------------- | ------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `download_base_url`   | `https://download.ericzimmermanstools.com/net/`                                  | `<Tool>.zip`の取得元。末尾に`<Tool>.zip`を連結する。WindowsとLinuxで同じ配布物を取得する                                          |
| `dotnet_releases_url` | `https://builds.dotnet.microsoft.com/dotnet/release-metadata/10.0/releases.json` | Linux: .NETランタイムの最新版、tarballのURL、Microsoftが公開するSHA-512を解決する元。EZ Toolsの配布物が対象とする.NETの主版（各`<Tool>.runtimeconfig.json`の`tfm`。現在は`net10.0`）に合わせる |

配布元の一覧ページ（`https://tools.ericzimmermanstools.com`）は読まない。ツールごとのURLが`download_base_url`と名前から決まるためである。EZ Toolsの`<Tool>.zip`は版を含まないURLで配られ、配布元の更新で中身が変わる。このためSHA-256では固定せず、展開した`.exe`・`.dll`のAuthenticode署名で検証する（本章「EZ Toolsの署名検証」、ADR-0046）。署名を持たないネイティブライブラリだけは、lockにSHA-256を固定する（同節、ADR-0105）。ランタイムのtarballは版を持つため、SHA-256で固定する。

`config/setup-tools.yaml`の`tesseract`は、Windowsの`release_url`、Linuxの`appimage_release_url`、言語データの`tessdata_url`と`tessdata_ref`（`4.1.0`）を持つ。どれも`setup-tools pin`だけが読む。

`config/setup-tools.yaml`の`cyberchef`は次のキーを持つ。配布物の解決には`setup-tools pin`が使い、実際の`install`・`update`の取得先・版・ハッシュはlockが決める（`--dry-run`は`node_dist_url`を取得元として表示する。11章「CyberChefの導入」）。

| キー             | 既定値                       | 用途 |
| ---------------- | ---------------------------- | ---- |
| `node_dist_url`  | `https://nodejs.org/dist/`   | Node.jsの配布元。`<node_dist_url>index.json`から版を、その版の`SHASUMS256.txt`から各取得物のSHA-256を得る |
| `node_major`     | `26`                         | 固定するNode.jsのメジャー版。そのメジャー版のLTSの最新を選ぶ。CyberChefが対応する範囲（11.6.0は24以上27未満）にする |

### ホストのOSパッケージ

`setup-tools`が管理するツールのうち、OSが提供する共有ライブラリやランタイムを要するものは次のとおりである。利用者がOSのパッケージとして導入し、`setup-tools`は導入しない。調べ方は、導入した実バイナリの`readelf -d`の`NEEDED`と、Windowsの配布物のPEのインポート表である（ADR-0210）。

| ツール | 実行環境 | 要るもの（Ubuntuのパッケージ） | 無いとき |
| ------ | -------- | ------------------------------ | -------- |
| `memprocfs` | Linux x86_64 | `libusb-1.0.so.0`（`libusb-1.0-0`）と`libcrypto.so.3`・`libssl.so.3`（OpenSSL 3。Ubuntu 24.04以降は`libssl3t64`、22.04は`libssl3`）をローダが読み込めること。前者は`leechcore.so`が、後者は`vmmyara.so`と`libpdbcrust.so`が読む | `setup-tools`は何も取得せず、それぞれ`E_SETUP_LIBUSB_NOT_FOUND`・`E_SETUP_LIBCRYPTO_NOT_FOUND`で止まる。導入後に取り除かれた場合の`run`は、libusbなら`mpfs_*`が`E_TOOL_EXEC_FAILED`となってメッセージが`libusb-1.0.so.0`を示し、libcryptoなら`vmmyara.so`が読み込めなくなり、YARAは代わりの`vmmyara2.so`（`libcrypto.so.1.1`を要する）に頼る。どちらも読めなければ、MemProcFSの他の機能は動いたままYARAだけが使えない（下記、11章「MemProcFSの導入」） |
| `eztools` | Linux | `libicuuc`（`libicu<版>`。Ubuntu 26.04では`libicu78`） | `setup-tools`は何も取得せず`E_SETUP_ICU_NOT_FOUND`で止まる（本章「EZ ToolsのLinuxでの実行」） |
| `eztools` | Windows | .NET 10ランタイム | `RECmd.exe --sync`が.NETのホストの終了コードで終わり、`E_SETUP_DOTNET_NOT_FOUND`で止まる。配置は取り消される（同上） |
| `die` | Linux | `diec`（OSのパッケージ）と、そのQt5のスクリプト（`libqt5script5`） | `E_SETUP_DIE_NOT_FOUND`・`E_SETUP_DIE_NOT_RUNNABLE`で止まる（11章「Detect It Easyの導入」） |
| `cyberchef` | Linux x86_64 | `libatomic.so.1`（`libatomic1`）をローダが読み込めること。lockの`node`が読む | `setup-tools`は何も取得せず`E_SETUP_LIBATOMIC_NOT_FOUND`で止まる |
| `evtx_dump`・`pstrings` | Windows | Microsoft Visual C++ 再頒布可能パッケージ 2015-2022（x64。`vcruntime140.dll`） | `--version`が動かず、`E_SETUP_INSTALL_FAILED`でVC++の再頒布可能パッケージを示して止まる |

- **要るパッケージやランタイムが無ければ止める。** ツールがそれ無しには期待どおりに動かないため、`setup-tools`は`E_SETUP_*`で止める。`install`・`update`は、何かを取得する前に、**対象にしたすべてのツール**（`--all`なら全部、`--tool`ならその指定）の、取得せずに確かめられるもの（ICU・libusb・libcrypto・libatomic・`diec`の有無と起動）を調べ、足りないものを**1つのエラーにすべて挙げて**、何も導入せずに止まる。報告されたものをすべて満たせば、この事前確認は通る（lockの確認など、後ろの確認は別に行う）。取得と配置の後でないと分からないもの（`--version`の起動確認、`RECmd --sync`の終了コード）は、そのツールの失敗として止まり、そのツールの配置と記録を取り消す（11章「冪等性と安全性」「部分失敗」、ADR-0210・ADR-0211）
- 上に無いツールは、Debian・Ubuntuに標準で入る共有ライブラリ（glibc・`libgcc_s`・`libstdc++`・`libz`）だけを使うか、静的にリンクされている（`rg`・`yara_x`）か、必要なものを同梱している（`volatility3`・`speakeasy`のvenv、Windowsの`capa`・`floss`・`die`・`memprocfs`、Windowsの`hayabusa`はWindows 10以降のUCRTだけ、Windowsの`node`はCRTに依存しない）
- `memprocfs`のLinuxの`libpdbcrust.so`は`libssl.so.3`と`libcrypto.so.3`を読む。読めないとPDBシンボルを使えず、MemProcFSは内蔵の情報で動く（`libpdbcrust2.so`はOpenSSL 1.1の代わり）。
- `memprocfs`のLinuxの`vmmyara.so`は`libcrypto.so.3`を読む。これも**確認する**。読めなくなると、`vmmyara.so`は読み込めず、MemProcFSは代わりの`vmmyara2.so`を試す。それも読めなければ（`libcrypto.so.1.1`が無いのが普通）、YARAは使えなくなるが、`vmmyara.so`のファイルは有るため`--version`の判定（ファイルの有無。11章「MemProcFSの導入」）は「ライブラリあり」のままで、`W_MEMPROCFS_YARA_UNAVAILABLE`も出ず、走査は結果を返さないか、アドホックの駆動スクリプトが規則を読めなかったと報告する。これはADR-0209が避けようとした失敗である。`memprocfs.yara`は導入したツールが提供する機能のため、無ければ止める（ADR-0210）。`vmmyara2.so`の`libcrypto.so.1.1`は、`vmmyara.so`が読めないときの代わりで、最近の配布物には無いのが普通のため要るものに数えず、確認しない
- Windowsの`evtx_dump`・`pstrings`のVC++再頒布可能パッケージは、取得の前には確かめない。`setup-tools`を動かすPython自身が`vcruntime140.dll`を持ち、読み込みを試すと、再頒布可能パッケージの無い環境でも成功してしまうためである。導入の途中の起動確認が`0xC0000135`で終わることで分かる（11章「実行環境による制約」）
## `setup-tools.lock.yaml`

`config/setup-tools.lock.yaml`は、`setup-tools`が導入する取得物の版・URL・SHA-256を、ツールごと・実行環境ごとに固定する。EZ Toolsの`<Tool>.zip`だけは署名で検証するため、URLだけを持つ（SHA-256を持たない）。リポジトリへコミットする生成ファイルであり、`setup-tools pin`だけが書く（11章）。人が書き、コメントを持つ`setup-tools.yaml`とは別にするのは、コメントを持つ設定ファイルをプログラムで書き換えないためである。判断の経緯はADR-0045。

- `setup-tools.yaml`は取得元（どこから最新を解決するか）を、lockは導入する取得物（何を入れるか）を定める。lockの対象のツールの`install`・`update`は`setup-tools.yaml`の取得元を読まず、lockの取得物だけを導入する
- 先頭に「生成ファイルであり、手で編集せず`setup-tools pin`で更新する」旨のコメントを置く。`pin`は書き込みのたびにこの先頭コメントを含めて全体を作り直す
- 並びはツールを11章の固定順、各ツール内の取得物を下表の順とする。同じ内容からは同じファイルになる（差分レビューのため）

```yaml
tools:
  hayabusa:
    windows-x64:
      version: 4.1.0
      url: https://github.com/Yamato-Security/hayabusa/releases/download/v4.1.0/hayabusa-4.1.0-win-x64.zip
      sha256: 4d304cc5baaa750ed08cc24b7b89c58ea058740c7e344502d7b82554637543a8
    linux-x86_64:
      ...
  eztools:
    RECmd:
      url: https://download.ericzimmermanstools.com/net/RECmd.zip
    AmcacheParser:
      url: https://download.ericzimmermanstools.com/net/AmcacheParser.zip
      unsigned_files:
        e_sqlite3.dll: b7385d722c83fb52142a00477a726723745916d22a555711ee89834c1111fb2e
        libe_sqlite3.dylib: 09fe20a6c050912a7944b2f2f2981debe31679f7919f523c87251ae8cf0f2daa
        libe_sqlite3.so: b0f5c48026fedcf9f05cf31c6fadf9e1e001ca59cd85aa68b8b6814e52c18a07
    dotnet-linux-x86_64:
      version: 10.0.14
      url: https://builds.dotnet.microsoft.com/dotnet/Runtime/10.0.14/dotnet-runtime-10.0.14-linux-x64.tar.gz
      sha256: ...
```

| ツール             | 取得物のキー                                                                                                         |
| ------------------ | -------------------------------------------------------------------------------------------------------------------- |
| `hayabusa`         | `windows-x64` / `linux-x86_64` / `linux-aarch64`                                                                     |
| `evtx_dump`        | 同上                                                                                                                 |
| `pstrings`         | 同上                                                                                                                 |
| `yara_x`           | 同上                                                                                                                 |
| `yara_forge`       | lockの対象外。常に最新のリリースを導入する（11章「YARA Forgeの導入」、ADR-0225） |
| `capa`             | 同上（`windows-x64` / `linux-x86_64` / `linux-aarch64`）                                                             |
| `floss`            | `windows-x64` / `linux-x86_64`（上流がLinuxのaarch64版を配布していない）                                             |
| `die`              | `windows-x64`だけ（Linuxでは取得しない。11章「Detect It Easyの導入」）                                               |
| `cyberchef`        | `windows-x64` / `linux-x86_64` / `linux-aarch64`。値はNode.jsの公式の配布物（`version`はNode.jsの版）。CyberChefとその依存のnpmのパッケージはlockに無く、本リポジトリの`config/cyberchef/package-lock.json`が版と完全性のハッシュを固定する（11章「CyberChefの導入」） |
| `rg`               | `windows-x64` / `linux-x86_64` / `linux-aarch64`                                                                     |
| `sevenzip`         | `windows-x64`（公式のMSI） / `linux-x86_64`（公式のtar.xz）。Linuxのaarch64は対象にしない（ADR-0224） |
| `tesseract`        | `windows-x64`（開発元のインストーラー） / `linux-x86_64`（AppImage）と、言語データの`tessdata-eng`・`tessdata-jpn`（実行環境を問わない。`version`は`tessdata_fast`のタグ）。11章「Tesseractの導入」 |
| `eztools`          | `RECmd` / `LECmd` / `JLECmd` / `MFTECmd` / `AmcacheParser`（実行環境を問わない配布物）、`dotnet-linux-x86_64` / `dotnet-linux-aarch64` |
| `volatility3`      | lockの対象外。固定値は別のファイル`config/volatility3-requirements.txt`（本章「`volatility3-requirements.txt`」） |
| `speakeasy`        | lockの対象外。固定値は別のファイル`config/speakeasy-requirements.txt`（本章「`speakeasy-requirements.txt`」） |
| `memprocfs`        | `windows-x64` / `linux-x86_64`。値はMemProcFSのGitHubリリースの配布物（zip・tar.gz。`version`はそのMemProcFSの版で、2つは同じ版）で、必要なファイルだけを取り出す（11章「MemProcFSの導入」、ADR-0231） |

- 各取得物は`url`・`sha256`を必須とし、上流が版を持つ場合に限り`version`を持つ。ただし`eztools`の`<Tool>.zip`は`url`だけを持ち、`sha256`も`version`も持たない（`sha256`があれば未知キーとして拒否する）。署名を持たない実行コードを含む`<Tool>.zip`だけは、加えて`unsigned_files`（zip内のパスからSHA-256への対応。空にはしない）を持つ（本章「EZ Toolsの署名検証」）。そのパスは`/`区切りの相対パスで、空・`.`・`..`の要素、`\\`、絶対パスを含む値は不正なlockとして拒否する`version`は版付き配置のディレクトリ名（11章）と、結果の出力に使う
- `version`は版付き配置のディレクトリ名になり、`hayabusa`・`evtx_dump`は`url`の末尾のファイル名で、`pstrings`・`rg`・`yara_x`はアーカイブの中の実行ファイルの名前（`yara_x`は`yr`）で配置される。どちらも1つの普通のパス要素でなければならず、空・`.`・`..`・`/`や`\\`を含む値・`:`を含む値・絶対パスは不正なlockとして拒否する。拒否はlockの読み込みと`pin`が生成した内容の検証の両方で行い、検証に通らない内容は導入にも書き込みにも進まない（公開が配置先を丸ごと置き換えるため、`tools_root`の外や既存の配置の根を指す値を許さない）
- `url`は`https`とする。`sha256`（`<Tool>.zip`以外）は64桁の小文字16進とする。キーの集合はツールごとに上表で定まり、それ以外のキーは本章「設定スキーマは未知キーを拒否する」により拒否する。不正なlockは`E_SETUP_CONFIG_INVALID`とし、3層のエラー分類（本章「設定ファイルの読み込みエラー」）に従う
- Linuxのアーキテクチャのキーは、11章「実行環境に応じた取得物」の判定（`x86_64`・`aarch64`）に従う。Windowsはx64のみで、アーキテクチャは判定しない
- lockが無い場合、またはこの実行環境で必要な取得物が欠けている場合、`install`・`update`は取得の前に`E_SETUP_NOT_PINNED`で止まり、`setup-tools pin`を案内する。Linuxの`die`だけは例外で、lockを読まず、取得物も要さない（導入済みの`diec`を探すだけである。11章「Detect It Easyの導入」）
- `pin`はlockの特定のツールの欄だけを置き換え、他のツールの欄は読み込んだ内容のまま書き戻す。lockが無ければ新規に作る

## EZ Toolsの署名検証

EZ Toolsの`<Tool>.zip`は、lockのSHA-256ではなく、展開した実行ファイルのAuthenticode署名で検証する。検証の手順と失敗時の扱いは11章「EZ Toolsの導入」、選定の経緯はADR-0046を正本とする。本章は信頼するものを定める。

- **対象。** 展開した全ディレクトリ（`RECmd/Plugins/`を含む）の実行コード、すなわち拡張子が`.exe`・`.dll`・`.so`・`.dylib`（大文字小文字を区別しない）の全ファイル。`.runtimeconfig.json`・`.reb`・マップ等のデータファイルは対象外である
- **署名を持たない実行コード。** `.exe`・`.dll`は署名で検証する。署名の無い`.dll`（失敗の種類が署名なしのもの）と、Authenticodeの署名を持てない`.so`・`.dylib`は、lockの`unsigned_files`に固定したSHA-256と一致する場合に限り受理する。2026.10のAmcacheParserが同梱するSQLiteのネイティブライブラリ（`e_sqlite3.dll`・`libe_sqlite3.so`・`libe_sqlite3.dylib`。NuGetの`SQLitePCLRaw.lib.e_sqlite3`と同じファイル）がこれにあたる。次の場合は固定があっても受理しない
  - 署名はあるが受理できない（署名不正・署名者の不一致・チェーンやタイムスタンプが受理されない）。固定は署名の無いものの代わりであり、検証に落ちた署名の代わりではない
  - `<Tool>.exe`・`<Tool>.dll`自身。各ツールの本体は常に署名を要する
  - lockの`unsigned_files`と、zipが持つ署名の無い実行コードの集合が一致しない。固定に無い署名の無いファイルは署名なしとして、固定にあってzipに無いファイルは固定との不一致として拒否する（11章「EZ Toolsの導入」）
- **信頼するもの。** 次の3つをすべて満たす署名だけを受理する。信頼の範囲を広げる設定キーは設けない
  1. チェーンが、下記の固定ルート2枚のいずれかに至る。リーフ・中間は署名に同梱されたものを用い、拇印・発行者名は固定しない
  2. リーフの`commonName`が`ZimTech LLC`であり、拡張鍵用途がコード署名を許す
  3. 署名と、ファイルのダイジェストが一致する
- **時刻。** 証明書の有効期間は、署名のタイムスタンプ（RFC 3161）が示す署名時刻で判定する。タイムスタンプのチェーンも、下記のタイムスタンプ用ルートに至らなければならない。タイムスタンプを持たない署名は、検証時の時刻で判定する
- **複数の署名を持つファイル。** 埋め込まれた署名のすべてが上の条件を満たさなければならず、解析できない署名が1つでもあればファイルを拒否する（読み飛ばさない）。失敗の診断は、失敗した署名について行う。署名時刻は、検証を通った署名のうちタイムスタンプを持つものの最も早い時刻とする
- **失効は確認しない。** 失効の確認はネットワークを要するため、取得のあとの検証はオフラインで動かす
- **方針はコード定数とする。** 署名者名とルートの一覧は設定ファイルにもlockにも置かない。`install`・`update`がlockだけを読む原則（11章）を保ち、信頼の変更を設定ではなくレビューされるコードの変更にするためである
- **検証にはPythonのライブラリ`signify`を用いる。** Windows・Linuxで同じ経路になる。依存に加え、`signify`が署名の検証に使う`oscrypto`は、PyPIの1.3.0がOpenSSLの版（3.0.10以降の2桁の部分を持つもの。Ubuntu 24.04の3.0.13など）を読めないため、修正を含むgitのコミットに固定する。上流が修正を含む版をPyPIへ出したらPyPIへ戻す（ADR-0046）。`signify`の既定の信頼ストア（Microsoftの証明書信頼リスト）は用いず、下記2枚だけのストアを渡す

信頼するルートは、次の自己署名の2枚で、パッケージデータとして`atoami/tool_setup/trust/`に置く。表のSHA-256は証明書のDERバイト列（PEMをデコードしたもの。ファイルのバイト列ではない）のSHA-256で、Microsoftの信頼ルートプログラムとの照合も、テスト（STL-051）も同じ値で行う。

| ファイル                                    | 証明書                                | SHA-256                                                                                           | 期限       |
| ------------------------------------------- | ------------------------------------- | ------------------------------------------------------------------------------------------------- | ---------- |
| `sectigo-public-code-signing-root-r46.pem`  | Sectigo Public Code Signing Root R46  | `7E:76:26:0A:E6:9A:55:D3:F0:60:B0:FD:18:B2:A8:C0:14:43:C8:7B:60:79:10:30:C9:FA:0B:05:85:10:1A:38` | 2046-03-21 |
| `sectigo-public-time-stamping-root-r46.pem` | Sectigo Public Time Stamping Root R46 | `49:41:B0:01:B8:A9:7E:96:1B:78:17:C9:D9:E9:60:EC:4B:05:6B:FC:91:5A:8C:1A:AB:F6:EF:6B:3A:C0:46:A5` | 2046-03-21 |

- 取得元は`http://crt.sectigo.com/SectigoPublicCodeSigningRootR46.crt`・`http://crt.sectigo.com/SectigoPublicTimeStampingRootR46.crt`である。配布が`http`のため、取得経路を信頼の根拠にせず、上のSHA-256がMicrosoftの信頼ルートプログラムの同じ証明書（`mscerts`が持つ内容）と一致することで確かめる
- **署名に同梱される`AAA Certificate Services`発行のR46（期限2028-12-31）は相互証明書であり、固定しない。** 固定すると期限の2028年末に止まる
- 2枚とも必要である。署名のタイムスタンプはコード署名のルートとは別のルート（Time Stamping Root R46）に連なるため、コード署名のルートだけでは全ファイルの副署名の検証が失敗する
- ルートの追加・更新（SectigoのE46（ECC）への移行を含む）の手順は14章「EZ Toolsの信頼ルートの更新手順」。署名者名やルートの発行元（認証局）が変わる場合は信頼方針の変更であり、ADRを起こす

## `volatility3-requirements.txt`

`config/volatility3-requirements.txt`は、`volatility3`のvenvへ導入するPythonパッケージの版とハッシュを固定する。pipの標準の要件ファイル形式（`<名前>==<版>`と、そのwheelごとの`--hash=sha256:<64桁の小文字16進>`）で、リポジトリへコミットする生成ファイルであり、`setup-tools pin --tool volatility3`だけが書く（11章）。先頭に「生成ファイルであり、手で編集せず`setup-tools pin`で更新する」旨のコメントを置く。lockとは別のファイルにするのは、パッケージが取得物の`url`・`sha256`の形に合わず、pipとuvがそのまま読めるファイルが固定の正本として最も単純なためである。判断の経緯はADR-0045。

- 入力は`setup-tools.yaml`の`volatility3.pip_package`と`extra_pip_packages`である。`pin`はこれらとその依存のすべてを版つきで解決し、全パッケージを`--hash`付きで書く。`linux_symbols_url`は用いない（シンボルは取得しない）
- 1つのファイルが、Windows x64・Linux x86_64・Linux aarch64と、Python 3.13（`pyproject.toml`の`requires-python`が許す版）のすべてで導入できなければならない。環境によって版が異なるパッケージは環境マーカー（`; sys_platform == ...`）で分けて書く
- 導入は**wheelだけ**で行う。ソース配布物は導入時にビルドのコードを実行するため用いない。wheelが無い環境があれば`pin`は失敗する（11章「`setup-tools pin`」）
- `install`・`update`は、要件ファイルが無ければ`E_SETUP_NOT_PINNED`、次のいずれかに当たれば`E_SETUP_CONFIG_INVALID`とする。`==`で版を固定していない要件／`--hash=sha256:`を持たない要件／要件以外の行（`-r`・`--index-url`・`--find-links`・URL・パスなどのオプションと参照）／64桁の小文字16進でない`sha256`。判定は導入の前に行い、venvと`config/tools.yaml`は変化しない。`# via ...`などのコメントは読み捨てる
- パスは`--volatility3-requirements`（既定`config/volatility3-requirements.txt`）で変えられる

## `speakeasy-requirements.txt`

`config/speakeasy-requirements.txt`は、`speakeasy`のvenvへ導入するPythonパッケージの版とハッシュを固定する。形・生成・検証・`install`・`update`の規則は`volatility3-requirements.txt`と同じで、次だけが違う（ADR-0200）。

- 入力は`setup-tools.yaml`の`speakeasy.pip_package`（`speakeasy-emulator`）である
- **`lznt1`だけはソース配布物を許す。** `lznt1`（speakeasyの依存。LZNT1の展開。0.2は`setup.py`と1つのモジュールだけのsetuptoolsの配布物）はwheelを配布していないため、そのソース配布物をハッシュで固定し、導入ではこのパッケージだけのビルドを許す。**ビルドの依存も固定する。** `pin`はビルドに使う`setuptools`をwheelとして要件ファイルに版とハッシュで書き、導入はビルドの隔離をせず（隔離したビルドは、ビルドの依存を固定されていない版で別に取得するため）、要件ファイルで導入したvenvの`setuptools`でビルドする。要件ファイルに無いビルドの依存を要するソース配布物は、`pin`が失敗し、`install`・`update`は受け付けない。**`pin`もビルドをしない。** ソース配布物の例外は、レビューした特定の配布物に結び付ける。`setup-tools.yaml`の`speakeasy.sdist_packages`は、パッケージの名前・版・ソース配布物のsha256の組を持つ（固定した版では`lznt1`・`0.2`・`fdc59b57d462003038d572b17e165aa3c8f91a33df68948a344969a2896bc2ea`。0.2の`setup.py`は依存を宣言していないことをレビューで確かめた。`PKG-INFO`はMetadata-Version 1.0で、メタデータからは依存が静的に空だと判断できないため、メタデータではなくこのレビューを根拠にする）。`pin`は次の順で解決する: (1) 他のパッケージをwheelだけで解決する。そのとき、許したパッケージを依存の解決から外す上書き（uvの`--override`で、その要件を満たさない環境マーカーを付けたもの）を渡し、ビルドを伴う解決をしない。(2) 解決した各パッケージの、要件ファイルに書くwheel（ソース配布物のハッシュは除く。パッケージ索引の一覧でハッシュを突き合わせ、そのファイルのメタデータ文書、無ければwheelそのものを、ハッシュを確かめて読む）の`Requires-Dist`のうち、`pin`が対象にする環境（Windows x64・Linux x86_64・Linux aarch64、Python 3.13）の少なくとも1つでマーカーが成り立つものが許したパッケージを要求していれば、その版の指定が`sdist_packages`の版を受け入れることを確かめる（speakeasy 2.1.0は`lznt1>=0.2`）。受け入れなければ失敗する。(3) 許したパッケージを、`sdist_packages`の版とsha256で要件ファイルに書く。取得したソース配布物のsha256が`sdist_packages`と違えば失敗する。名前・版・sha256のどれかが違うソース配布物は、`pin`も`install`・`update`も受け付けない（`E_SETUP_CONFIG_INVALID`）
- 1つのファイルが、Windows x64・Linux x86_64と、Python 3.13で導入できなければならない。Linux aarch64は、Unicornのwheelが`pin`で解決できる場合に限る（解決できなければ、その環境を要件ファイルの見出しの行`# Unsupported environments: <環境>`に記し、その環境での`install`は何も変えずに`E_SETUP_UNSUPPORTED_PLATFORM`とする。他の環境が解決できなければ`pin`は失敗する）
- パスは`--speakeasy-requirements`（既定`config/speakeasy-requirements.txt`）で変えられる
- speakeasyとUnicorn（GPL-2.0）は本パッケージのプロセスへimportしない。MCPのワーカーがvenvの`speakeasy`をargvリストで起動する

### uvの前提

`volatility3`・`speakeasy`の`pin`と`install`・`update`、`memprocfs`の`install`・`update`（venvの作成だけ）は`uv`を用いる。`uv`はこのプロジェクトのPython依存に加えない。バイナリ版とパッケージ版が二重になり、版がずれるためである。利用者が導入しておく。

- 探す順序は、環境変数`UV`（`uv run`は自身のパスを渡す。実在するファイルを指さなければ無視する）、`PATH`上の`uv`である。どちらにも無ければ、何も取得も変更もせず`E_SETUP_UV_NOT_FOUND`で止まり、メッセージに`uv`の導入先（https://docs.astral.sh/uv/）を含める
- `uv`は設定ファイルを探さず（`--no-config`）、導入先のPythonを明示して起動する。作業ディレクトリの`pyproject.toml`や`uv.toml`で挙動が変わらないようにするためである
- `uv`を用いるのは`volatility3`だけである。他のツールの`install`・`update`は`uv`が無くても動く

## 出力互換エクスポート

`normalized.sqlite`を正規成果物とし、`normalized.json`は必要時のみ生成する互換エクスポートとする。

- 互換JSONは常に`normalized.sqlite`生成完了後の後段コンバートで出力する。件数の大小によらず、カーソルで読んだ行を一時ファイルへ1件ずつ書き、書き終えてからrenameする（メモリは件数に比例しない。出力は従来と同じ内容・書式）。大規模ケースでの上限や拒否は設けない（ADR-0047）
- 当面、`normalized.json`の廃止時期は定めない
- 出力有無は`config/config.yaml`の`outputs.export_normalized_json`で制御する

## 並列実行設定

`concurrency.max_workers`の既定値は`auto`とする。`concurrency`セクション自体がない場合も同じ扱いとし、実行時に`min(max(1, os.cpu_count() - 1), 8)`を解決する。

- `auto`: ローカルCPU数から1コア分の余裕を残しつつ、同時実行上限は8に制限する
- 明示整数: 1以上の整数を受け付けるが、実行時には`os.cpu_count()`を上限にclampする。設定ミスによる過大なプロセス起動（Windows上のメモリ圧迫やI/O競合）を防ぐためであり、より高い並列度が必要な場合はホスト資源とツール特性をSLOと合わせて見直す
- `os.cpu_count()`が`None`の場合: 1 workerにフォールバックする

## run時のtools必須条件

`run`はresolverで解決された実行対象Runnerに応じて、`config/tools.yaml`の必要な`tools.*`のみを必須とする。

- 必須判定は「artifact typeの固定表」ではなく「runnableに展開されたrunnerが要求するtool key」で行う
- `enabled: false`、OS不一致、または`run_on`の不一致（本章「実行環境による選択（`run_on`）」）で選ばれないrunnerに対応する`tools.*`は必須にしない。Linux上の`run`は、`run_on: [windows]`のRunnerのためにそのツールの`tools.*`を要求しない
- `tools.dotnet`は、runnableに展開されたrunnerのツールのパスに`.dll`が1つでもある場合に必須とする。欠落は`E_CONFIG_TOOL_DOTNET_REQUIRED`とする（本章「EZ ToolsのLinuxでの実行」）
- 解決可能なartifactが1件もない場合は`E_NO_SUPPORTED_ARTIFACT`で失敗する

例として、`evtx_dir`を含むcaseで`event_timeline`が`HayabusaRunner`と`EvtxDumpRunner`の両方にrunnable展開された場合、`tools.hayabusa`と`tools.evtx_dump`の両方が必須となる。同じ`evtx_dir`でも、`tools.evtx_dump`を使う`EvtxDumpRunner`と`EvtxLogCoverageRunner`（`event_log_coverage`）がどちらも`enabled: false`であれば、`tools.evtx_dump`は必須にならない。

実装では、CLIがresolverの`runnable`タスクからrunner集合を抽出し、Scheduler dispatch tableの`required_tool_key`を基準に`tool_paths`（`tool key -> path`）を構築して`run_case_schedule()`へ一括で渡す。新規ツール追加時にScheduler APIの引数を増やさず拡張できる。

## Capabilityマッピング例

```yaml
capabilities:
  vol_windows_processes:
    artifact_types: [memory_dir]
    runners:
      - class: atoami.runners.memory.volatility.VolatilityRunner
        os: [windows]
        volatility:
          plugin_workers: 2
          timeout_seconds: 3600
        enabled: true

  vol_windows_svcscan:
    artifact_types: [memory_dir]
    runners:
      - class: atoami.runners.memory.volatility.VolatilityRunner
        os: [windows]
        enabled: true

  binary_strings:
    artifact_types: [memory_dir]
    runners:
      - class: atoami.runners.strings.pstrings.PstringsRunner
        os: [windows, linux]
        pstrings:
          jobs: 4
          timeout_seconds: 3600
        enabled: true

  event_timeline:
    artifact_types: [evtx_dir]
    runners:
      - class: atoami.runners.evtx.hayabusa.HayabusaRunner
        os: [windows]
        enabled: true
      - class: atoami.runners.evtx.evtx_dump.EvtxDumpRunner
        os: [windows]
        enabled: true

  event_log_coverage:
    artifact_types: [evtx_dir]
    runners:
      - class: atoami.runners.evtx.log_coverage.EvtxLogCoverageRunner
        os: [windows]
        enabled: true

  registry_entries:
    artifact_types: [registry_hive, registry_dir]
    runners:
      - class: atoami.runners.registry.recmd.RECmdRunner
        os: [windows]
        enabled: true
        recmd:
          batches: [DFIRBatch.reb, wmi-persistence.reb, persistence.reb, host-config.reb]
          # include_categories と maps の全量は本章「RECmd標準マップセット」を正本とする
          include_categories: [...]
          maps: [...]

  # amcache_driver_binaries・amcache_driver_packagesも同じ形。amcache_device_containers・amcache_device_pnpsはAmcacheParserRunner（10.3節）
  amcache_file_entries:
    artifact_types: [amcache_dir]
    runners:
      - class: atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner
        os: [windows]
        enabled: true

  wmi_subscriptions:
    artifact_types: [wmi_repository_dir]
    runners:
      # dissect.cimでCIMリポジトリをインプロセス解析する。外部ツールを起動しない
      - class: atoami.runners.wmi.dissect_cim.DissectCimRunner
        os: [windows]
        enabled: true

  ccm_recently_used_apps:
    artifact_types: [wmi_repository_dir]
    runners:
      # 同じCIMリポジトリをCCM_RecentlyUsedApps側の視点で解析する。外部ツールを起動しない
      - class: atoami.runners.wmi.ccm_rua.CcmRecentlyUsedAppsRunner
        os: [windows]
        enabled: true

  prefetch_execution:
    artifact_types: [prefetch_dir]
    runners:
      - class: atoami.runners.prefetch.scca.SccaPrefetchRunner
        os: [windows]
        enabled: true

  recentfilecache_entries:
    artifact_types: [recentfilecache_dir]
    runners:
      # RecentFileCache.bcfをインプロセスで読む。外部ツールを起動しない（ADR-0068）
      - class: atoami.runners.appcompat.recentfilecache.RecentFileCacheRunner
        os: [windows]
        enabled: true

  # SRUM系はテーブルカタログ（10.8節）の全Capabilityと srum_id_map・srum_other_records を同じ形で並べる
  srum_app_resource_usage:
    artifact_types: [srum_dir]
    runners:
      # SRUDB.datをdissect.database.eseでインプロセスで読む。外部ツールを起動しない（ADR-0071）
      - class: atoami.runners.srum.srum.SrumRunner
        os: [windows]
        enabled: true

  # 時刻を2つ以上持つテーブル（カタログで filetime_columns を宣言したもの）は SrumChildTableRunner を載せる（ADR-0073）
  srum_app_timeline:
    artifact_types: [srum_dir]
    runners:
      - class: atoami.runners.srum.srum.SrumChildTableRunner
        os: [windows]
        enabled: true

  ual_client_access:
    artifact_types: [ual_dir]
    runners:
      # UALの.mdbをdissect.database.eseでインプロセスで読む（ADR-0072）。親子テーブルのためRunnerが分かれる（ADR-0073）
      - class: atoami.runners.ual.ual.UalChildTableRunner
        os: [windows]
        enabled: true

  # ual_role_access・ual_virtual_machines・ual_system_identity も UalChildTableRunner を、
  # ual_dns・ual_chained_databases は UalRunner を同じ形で載せる
  ual_dns:
    artifact_types: [ual_dir]
    runners:
      - class: atoami.runners.ual.ual.UalRunner
        os: [windows]
        enabled: true

  # ブラウザ系はカタログ（10.11節）の全Capabilityを同じ形で並べる。SQLite・JSON・SNSSをインプロセスで読む（ADR-0093・ADR-0094）
  chromium_visits:
    artifact_types: [browser_dir]
    runners:
      - class: atoami.runners.browser.browser.BrowserRunner
        os: [windows, linux]
        enabled: true

  # 時刻を2つ以上持つもの（カタログで time を2列以上に宣言したもの）は BrowserChildTableRunner を載せる
  chromium_downloads:
    artifact_types: [browser_dir]
    runners:
      - class: atoami.runners.browser.browser.BrowserChildTableRunner
        os: [windows, linux]
        enabled: true

  lnk_access:
    artifact_types: [lnk_dir]
    runners:
      - class: atoami.runners.lnk.lecmd.LECmdRunner
        os: [windows]
        enabled: true

  jumplist_access:
    artifact_types: [lnk_dir]
    runners:
      - class: atoami.runners.jumplist.jlecmd.JLECmdRunner
        os: [windows]
        enabled: true

  shellbag_access:
    artifact_types: [registry_hive, registry_dir]
    runners:
      # yarp・libfwsiでハイブをインプロセスで読む。外部ツールを起動しない（ADR-0067）
      - class: atoami.runners.registry.shellbags.ShellBagRunner
        os: [windows]
        enabled: true

  scheduled_tasks:
    artifact_types: [scheduled_tasks_dir]
    runners:
      - class: atoami.runners.juntei.juntei.ScheduledTasksRunner
        os: [windows]
        enabled: true
  defender_log_entries:
    artifact_types: [defender_log_dir]
    runners:
      - class: atoami.runners.juntei.juntei.DefenderLogsRunner
        os: [windows]
        enabled: true
  powershell_history:
    artifact_types: [powershell_history_dir]
    runners:
      - class: atoami.runners.juntei.juntei.PowerShellHistoryRunner
        os: [windows]
        enabled: true

  search_index_items:
    artifact_types: [windows_search_dir]
    runners:
      - class: atoami.runners.juntei.juntei.SearchIndexRunner
        os: [windows]
        enabled: true

  activity_timeline:
    artifact_types: [activity_timeline_dir]
    runners:
      - class: atoami.runners.juntei.juntei.ActivityTimelineRunner
        os: [windows]
        enabled: true

  rdp_cache_tiles:
    artifact_types: [rdp_cache_dir]
    runners:
      - class: atoami.runners.juntei.rdp_cache.RdpCacheTilesRunner
        os: [windows]
        enabled: true

  cryptnet_url_cache:
    artifact_types: [cryptnet_url_cache_dir]
    runners:
      - class: atoami.runners.juntei.juntei.CryptnetUrlCacheRunner
        os: [windows]
        enabled: true

  web_access_logs:
    artifact_types: [web_log_dir]
    runners:
      - class: atoami.runners.juntei.juntei.WebAccessLogsRunner
        os: [windows]
        enabled: true

  onedrive_items:
    artifact_types: [onedrive_dir]
    runners:
      # 外部ツールを起動しない（ADR-0295）
      - class: atoami.runners.onedrive.sync.OneDriveItemsRunner
        os: [windows]
        enabled: true

  onedrive_deletions:
    artifact_types: [onedrive_dir]
    runners:
      # 外部ツールを起動しない（ADR-0295）
      - class: atoami.runners.onedrive.sync.OneDriveDeletionsRunner
        os: [windows]
        enabled: true

  onedrive_logs:
    artifact_types: [onedrive_dir]
    runners:
      # 外部ツールを起動しない（ADR-0295）
      - class: atoami.runners.onedrive.logs.OneDriveLogsRunner
        os: [windows]
        enabled: true

  windows_notifications:
    artifact_types: [windows_notification_dir]
    runners:
      - class: atoami.runners.notifications.wpn.WindowsNotificationsRunner
        os: [windows]
        enabled: true

  windows_notifications_removed:
    artifact_types: [windows_notification_dir]
    runners:
      - class: atoami.runners.notifications.wpn.WindowsRemovedNotificationsRunner
        os: [windows]
        enabled: true

  pca_entries:
    artifact_types: [pca_dir]
    runners:
      - class: atoami.runners.juntei.juntei.PcaRunner
        os: [windows]
        enabled: true

  outlook_items:
    artifact_types: [outlook_dir]
    runners:
      - class: atoami.runners.juntei.outlook.OutlookItemsRunner
        os: [windows]
        enabled: true

  outlook_attachments:
    artifact_types: [outlook_dir]
    runners:
      - class: atoami.runners.juntei.outlook.OutlookAttachmentsRunner
        os: [windows]
        enabled: true

  recycle_bin_entries:
    artifact_types: [recycle_bin_dir]
    runners:
      # $I・INFO2をインプロセスで読む。外部ツールを起動しない（ADR-0068）
      - class: atoami.runners.recycle_bin.recycle_bin.RecycleBinRunner
        os: [windows]
        enabled: true

  mft_entries:
    artifact_types: [ntfs_metadata_dir]
    runners:
      - class: atoami.runners.disk.mftecmd.MFTECmdRunner
        os: [windows]
        enabled: true
        mftecmd:
          recover_slack: false # --rs
          dos_names: false # --sn

  file_timeline:
    artifact_types: [ntfs_metadata_dir, bodyfile]
    runners:
      - class: atoami.runners.disk.mftecmd.MFTECmdRunner
        os: [windows]
        enabled: true
      - class: atoami.runners.disk.bodyfile_timeline.BodyfileTimelineRunner
        os: [linux]
        enabled: true

  usn_journal:
    artifact_types: [ntfs_metadata_dir]
    runners:
      - class: atoami.runners.disk.usn_journal.UsnJournalRunner
        os: [windows]
        enabled: true
      - class: atoami.runners.disk.ntfs_logfile.runners.LogFileUsnRunner
        os: [windows]
        enabled: true

  logfile_records:
    artifact_types: [ntfs_metadata_dir]
    runners:
      - class: atoami.runners.disk.ntfs_logfile.runners.LogFileRecordsRunner
        os: [windows]
        enabled: true

  logfile_transactions:
    artifact_types: [ntfs_metadata_dir]
    runners:
      - class: atoami.runners.disk.ntfs_logfile.runners.LogFileEventsRunner
        os: [windows]
        enabled: true

  ntfs_security_descriptors:
    artifact_types: [ntfs_metadata_dir]
    runners:
      - class: atoami.runners.disk.sds.SdsDescriptorRunner
        os: [windows]
        enabled: true

  ntfs_security_aces:
    artifact_types: [ntfs_metadata_dir]
    runners:
      - class: atoami.runners.disk.sds.SdsAceRunner
        os: [windows]
        enabled: true

  volume_info:
    artifact_types: [ntfs_metadata_dir]
    runners:
      - class: atoami.runners.disk.boot_sector.VolumeInfoRunner
        os: [windows]
        enabled: true
```

### 実行環境による選択（`run_on`）

`run_on`は、そのRunnerを選んでよい**実行環境**（AtoAmi自身が動作するOS）の一覧である。`os`は解析対象ホストのOSであり、両者は独立した軸となる。`os: [windows]`かつ`run_on: [linux]`は「Windowsホストの証跡をLinux上で解析する」Runnerを表す。

- 値は`windows` / `linux`とし、`os`と同じ`HostOS`の語彙を用いる（3章）
- 省略した場合は、どの実行環境でも選択対象とする
- 空リストと未知の値はスキーマ層のエラー（`E_CONFIG_CAPABILITIES_INVALID`）とする。`run`・`reanalyze`・`validate-config`はいずれも起動時に拒否する
- 実行環境は`sys.platform`から決める。`win32`は`windows`、`linux`は`linux`に対応する。それ以外のプラットフォームはどの値にも一致しないため、`run_on`を持つRunnerは選ばれず、持たないRunnerだけが選ばれる

同一Capability・同一入力型に対して、実行環境ごとに別のRunnerを割り当てるために用いる。Windowsの実行ファイルだけを配布するツールのRunnerにも付け、動かない実行環境では選ばれないようにする。付けずにおくと、Linux上の`run`は動かせないRunnerのためにそのツールの`tools.*`を要求して開始できない。

選択の規則と、`run_on`によってRunnerが1つも残らない場合のskip理由は6章が正本である。

### Memory系Capabilityの設定

Memory系Capability（`vol_*`）の集合と、各Capabilityが実行するプラグインはプラグインカタログが決める（10.1節）。`config.yaml`はプラグインを指定せず、Capabilityごとに`VolatilityRunner`のエントリを置いて有効・無効と`volatility`ブロックだけを決める。

- 同梱の`config.yaml`はカタログの全Capabilityを載せる。カタログに加えたCapabilityを同梱設定に載せ忘れると実行されないため、両者の一致を静的に検証する（14章）
- 利用者が`config.yaml`からMemory系Capabilityのエントリを除けば、そのCapabilityは実行されない。`enabled: false`でも同じである
- 所要時間が長い`vol_windows_mftscan_ads`・`vol_windows_mftscan_mft_scan`・`vol_windows_mftscan_resident_data`は、同梱設定で`enabled: false`にしてある（参照イメージで1本あたり480〜935秒かかり、14.1節の規模Sに収まらないため）。カタログには残してあり、有効にすれば実行される。`vol_windows_statistics`も同梱設定で`enabled: false`にしてある。Volatility 3 2.28.2の`windows.statistics`は、数を誤り（有効ページが0になる）、イメージによって10分ほどかかり、調査で使う情報を持たないためである（ADR-0288）。カタログの全Capabilityを載せるという上の検証は、`enabled`の値を問わない
- カタログに無い`vol_*`のCapability名は、他の未知のCapability名と同じくスキーマ層のエラー（`E_CONFIG_CAPABILITIES_INVALID`）とする
- Runnerエントリの`os`は、カタログが当該Capabilityに宣言する`os`と一致させる。一致しないエントリは`E_CONFIG_CAPABILITIES_INVALID`とする。Linux用のCapabilityは`vol_linux_*`として別に並ぶ（10.1節）

### MemProcFS系Capabilityの設定

MemProcFS系Capability（`mpfs_*`）の集合はカタログが決める（10.12節）。同梱の`config.yaml`はカタログの全Capabilityを`MemProcFSRunner`のエントリ（`os: [windows]`、`run_on: [windows, linux]`）で載せ、両者の一致を静的に検証する（14章）。**同梱のエントリはすべて`enabled: true`とする（ADR-0215）。** Volatilityと同じく、有効なタスクの要る外部ツールが無ければ`run`は始まらない（7章「設定整合エラー（fail-fast）」）。したがって`memprocfs`を導入していない環境は`setup-tools install`（`--tool memprocfs`を含む）を先に実行する。MemProcFSはLinux aarch64用のホイールを持たないため、その環境では利用者が同梱のエントリを除くか`enabled: false`にする（そのための特別な仕組みは設けない）。どのエントリも`memprocfs`ブロックを持てるが、フォレンジックモードはアーティファクトに1回だけ走るため、値は全エントリで同じでなければならない。異なる値を持つ設定は`E_CONFIG_CAPABILITIES_INVALID`とする。

### SRUM系Capabilityの設定

SRUM系Capability（`srum_*`）の集合はテーブルカタログが決める（10.8節）。同梱の`config.yaml`はカタログの全Capabilityと`srum_id_map`・`srum_other_records`を載せ、両者の一致を静的に検証する（14章）。Runnerは、カタログで`filetime_columns`を宣言したテーブルのCapabilityが`SrumChildTableRunner`、他が`SrumRunner`である（10.8節）。どちらも設定項目を持たない。

### ブラウザ系Capabilityの設定

ブラウザ系Capability（`chromium_*`・`firefox_*`）の集合はカタログが決める（10.11節）。同梱の`config.yaml`はカタログの全Capabilityを載せ、両者の一致を静的に検証する（14章）。Runnerは、カタログで時刻の列を2つ以上宣言したCapabilityが`BrowserChildTableRunner`、他が`BrowserRunner`である。どちらも設定項目を持たない。Runnerエントリの`os`は`[windows, linux]`とする（解析対象のホストのOSを問わない）。

### `volatility`設定ブロック

| キー              | 既定 | 説明                                                                                |
| ----------------- | ---- | ----------------------------------------------------------------------------------- |
| `plugin_workers`  | 2    | Runner内で同時に起動するVolatilityプロセス数。`concurrency.max_workers`と積算される |
| `timeout_seconds` | 3600 | プラグイン1本あたりの上限。超過した当該プラグインのみを失敗させる（8章）            |

ページファイルの番号はメモリイメージのカーネルの表が決める。名前を変えて収集したページファイルの対応はアーティファクト側の性質であり、解析設定ではなく`case.yaml`の`metadata.swap_files`で表現する（3.1.2節）。

### `memprocfs`設定ブロック

| キー                              | 既定    | 説明 |
| --------------------------------- | ------- | ---- |
| `timeout_seconds`                 | 3600    | フォレンジックモード1回あたりの上限。超えたらMemProcFSのプロセスを止め、そのタスクを失敗させる（8章） |
| `accept_elastic_license_2_0`      | `false` | `true`にすると、MemProcFSに`-license-accept-elastic-license-2-0`を渡し、FindEvilがElastic License 2.0の内蔵のYARA規則を使う（`findevil`の`YR_*`の検出）。**利用者がElastic License 2.0に同意することを意味する。** 既定では渡さない。同意しなくても、FindEvilのYARAでない検出は動く |

`accept_elastic_license_2_0`を変えると`findevil`の行が変わるため、`_memprocfs/forensic.json`の入力の同一性に含め、次の解析でフォレンジックモードを走らせ直す（8章「フォレンジックモードの共有」）。差分実行（7章）は`runner_version`等で判定し、この設定の変更だけではMemProcFS系のタスクを再実行しない。変更を結果に反映するには、`run --force`（`--artifact-id`で当該`memory_dir`に絞れる）で解析し直す。

### `pstrings`設定ブロック

`PstringsRunner`（`binary_strings`。8章「バイナリの文字列の抽出（PstringsRunner）」）のエントリに置く。

| キー              | 既定 | 説明                                                                                                   |
| ----------------- | ---- | ------------------------------------------------------------------------------------------------------ |
| `jobs`            | 4    | pstringsの走査スレッド数（`-j`）。`concurrency.max_workers`と積算される。1以上の整数                    |
| `timeout_seconds` | 3600 | 走査するファイル1つあたりの上限。超えたらタスクを失敗させる（8章）                                      |

符号化・最短の長さ・一時ディレクトリは設定にしない（8章）。`jobs`の既定を4に抑えるのは、pstringsが数GB/分の速さで出力を書き、並列度を上げるほど解析ホストのディスクとページキャッシュを圧迫するためである（ADR-0085）。

### MFTECmdの任意オプション

`mftecmd`ブロックは`capabilities.mft_entries.runners[].mftecmd`としてRunnerエントリ内にネストし、Schedulerが`runner_config`として引き渡す（`recmd`ブロックと同じ構造）。いずれも既定`false`とする。

| キー             | MFTECmdオプション | 有効化した場合                                                                                               |
| ---------------- | ----------------- | ------------------------------------------------------------------------------------------------------------ |
| `recover_slack`  | `--rs`            | FILEレコードのスラックから削除済みエントリを復元する。削除ファイルの証跡が増える一方、破損レコードも混入する |
| `dos_names`      | `--sn`            | DOS 8.3名の行を追加する。`mft_entries`のUNIQUEキーは`file_name`を含むため衝突しない（10.6節）                |

0x30のタイムスタンプを常に出力させる`--at`は設定項目にせず、Runnerが常に付ける。`mft_entries`の`fn_*`に$FILE_NAMEの実際の値を入れるためである（10.6節「mft_entries」、ADR-0139）。`file_timeline`の行数は変わらない。`file_timeline`は$SIと同値の$FNイベントを記録しないためである（10.6節「$FILE_NAMEタイムスタンプの記録規約」）。

#### 出力ファイル名を固定しない

MFTECmdは`<実行時刻>_MFTECmd_<入力ファイル>_Output.<拡張子>`という名前で、**解析した入力ごとに1ファイル**を出力する。`--jsonf` / `--csvf`でファイル名を固定してはならない。1回の起動に複数入力を与える（例: `-f $J -m $MFT`）と各ストリームの出力が同一ファイルへ交互に書き込まれ、レコードが途中で切れた不正なJSONになる（MFTECmd 2026.5.0で確認）。

Runnerは`--json` / `--csv`にディレクトリのみを渡し、出力を接尾辞（`*_MFTECmd_$MFT_Output.json`等）で解決する。`raw/`は実行前に削除されるため（11章）一意に定まる。

#### パス復元のための起動と$Jの読み取り

`mft_entries`・`file_timeline`のMFTECmd起動はレコード生成の1回のみ（`-f $MFT --json <raw>`）。UsnJrnl Rewindのディレクトリ学習は外部ツールを使わず、Runnerが収集済み`$J`を自分で読んで対応表を育てる（10.6節「UsnJrnl Rewindによるパス復元」、ADR-0064）。`usn_journal`も外部ツールを使わず、`$J`をプロセス内で読む（10.6節「usn_journal」）。

パス解決のためだけにツールから得る出力は無いので、解析後に削除する副産物JSONも無い。

### `office_vba`設定ブロック

`capabilities.office_vba_modules.runners[].office_vba`に置き、Officeのファイル1つを読む子プロセスの上限を指定する（10.18節）。

| キー              | 既定 | 下限 | 意味                 |
| ----------------- | ---- | ---- | -------------------- |
| `max_memory_mb`   | 1024 | 256  | メモリの上限（MiB）  |
| `timeout_seconds` | 60   | 1    | 時間の上限（秒）     |

## `disk_image` / `file_collection`とCapabilityマッピングの関係

`capabilities.*.artifact_types`に`disk_image`と`file_collection`は現れない。

- `disk_image`は他のArtifactTypeを内包する容器として扱い、`extract`ステージが派生アーティファクト（`evtx_dir`・`registry_dir`・`ntfs_metadata_dir`・`bodyfile`等）へ展開してからRunnerが処理する（15章が正本）。Runnerは`disk_image`を受理せず、受け取った場合は`E_INPUT_UNSUPPORTED_TYPE`で拒否する
- `file_collection`（3.1節）はRunnerを持たない参照専用の型で、MCPの証拠ファイル参照（`docs/mcp/06-evidence-access.md`）のみを目的とする。`disk_image`と異なり後続の解析ステージを持たない（6章）

`file_timeline`はOSによって入力となる派生アーティファクトが異なる。

| ホストOS | 入力ArtifactType    | Runner                   | 生成元                        |
| -------- | ------------------- | ------------------------ | ----------------------------- |
| windows  | `ntfs_metadata_dir` | `MFTECmdRunner`          | extractが`$MFT`等をコピー抽出 |
| linux    | `bodyfile`          | `BodyfileTimelineRunner` | extractが全FSウォークで生成   |

`mft_entries`は`ntfs_metadata_dir`のみを入力とするWindows専用Capabilityであり、`file_timeline`とは統合しない（エンティティ指向とイベント指向の差。10.6節参照）。

`ntfs_metadata_dir`は1つのアーティファクトから8つのCapability（`mft_entries`・`file_timeline`・`usn_journal`・`logfile_records`・`logfile_transactions`・`ntfs_security_descriptors`・`ntfs_security_aces`・`volume_info`）を生成する。各Capabilityが必要とする構成ファイルは3.1.1節を正本とし、`$MFT`以外は任意であるため、収集されていないファイルに対応するRunnerは0件で`completed`となる。

Runner単位の`disk.partition_selection`は廃止し、`extract`ステージの`--partition`オプションおよび`extract.partition_selection`設定へ移動する。

## extractステージ設定

`config/config.yaml`の`extract`セクションで抽出ステージの既定値を定義する。CLIオプション（`--partition`・`--snapshots`等）が指定された場合はそちらを優先する。セクション自体が存在しない場合は下表の既定値を適用する。

本セクションは未実装である（12章）。現行スキーマは`extract`を宣言していないため、記述すると本章「未知キーの扱い」により拒否される。実装時に本仕様のままスキーマへ追加する。

```yaml
extract:
  profiles_dir: config/extract_profiles
  partition_selection: all # all | include_indexes
  include_indexes: [] # partition_selection=include_indexes のときのみ参照
  snapshots: false # VSS/LVMスナップショットを抽出対象に含めるか（オプトイン）
  bodyfile_backend: dissect # dissect | tsk
```

| キー                  | 既定値                    | 説明                                                                       |
| --------------------- | ------------------------- | -------------------------------------------------------------------------- |
| `profiles_dir`        | `config/extract_profiles` | 抽出プロファイルの探索ディレクトリ                                         |
| `partition_selection` | `all`                     | パーティション選択ポリシー                                                 |
| `include_indexes`     | `[]`                      | `partition_selection=include_indexes`時に処理するパーティションindexの配列 |
| `snapshots`           | `false`                   | VSS/LVMスナップショットをボリュームとして列挙するか（15.3節）              |
| `bodyfile_backend`    | `dissect`                 | `bodyfile`生成のバックエンド選択（15.10節）                                |

VSSとLVMは同一ボリューム上に共存しないため、設定・CLIフラグは種別ごとに分けず`snapshots`へ統合する。

### extractステージが要求するtools

extractステージは既定でdissect（Pythonライブラリ）を使用するため`tools.*`を要求しない。`bodyfile_backend: tsk`を明示的に選択した場合のみ`tools.tsk_fls`を必須とする。

`tools.tsk_icat`・`tools.tsk_mmls`は、`$MFT`抽出とパーティション列挙がextractステージ（dissect）へ移動したため要求されない。キー名は本章「ツール実行パス」の任意キーとして受理するが、同梱`config/tools.yaml`には置かない。

## MCPサーバー設定

`config/mcp.yaml`の`mcp`セクションでMCPサーバーの既定値を定義する。契約の正本は`docs/mcp/`配下とし、本節では設定項目のみを定義する。`mcp`セクション自体が存在しない場合は下表の既定値を適用する。

`config/mcp.yaml`はリポジトリに同梱する必須ファイルとする。`mcp`セクションは省略可能だが、同じファイルが`registry_category_tags`（intent解決の必須インデックス）を保持するため、ファイル自体の欠落は`E_CONFIG_FILE_NOT_FOUND`で拒否する。

```yaml
mcp:
  transport: stdio # stdio | http
  http:
    host: 127.0.0.1
    port: 8765
    allowed_origins:
      - http://127.0.0.1:8765
      - http://localhost:8765
    allowed_hosts:
      - 127.0.0.1:8765
      - localhost:8765
  cases_dir: cases/
  query:
    default_limit: 20
    max_limit: 100
    default_value_chars: 1024
    max_value_chars: 65536
    default_array_items: 100
    max_array_items: 10000
    max_response_chars: 40000
    max_where_bytes: 1048576
  primary_source:
    event_timeline: atoami.runners.evtx.hayabusa.HayabusaRunner
  summarize:
    primary_source:
      event_timeline: atoami.runners.evtx.evtx_dump.EvtxDumpRunner
    max_groups: 10000
  evidence_access:
    enabled: true
    max_read_bytes: 1048576 # 1 MiB
    max_hex_bytes: 65536 # 64 KiB
    max_hexdump_bytes: 16384 # 16 KiB; a hexdump line is about 78 characters per 16 bytes
    search:
      max_scan_bytes: 1073741824 # 1 GiB
      max_matches: 200
      max_pattern_length: 256
      timeout_seconds: 30
  adhoc:
    registry:
      enabled: true
      timeout_seconds: 120
      default_rows: 100
      max_rows: 1000
      default_value_chars: 256
      max_value_chars: 65536
    memory:
      enabled: true
      timeout_seconds: 3600
      max_rows: 1000000
      max_concurrent: 2
      dump_max_bytes: 4294967296 # 4 GiB
    files:
      max_concurrent: 4
    carve:
      enabled: true
      max_bytes: 4294967296 # 4 GiB
    yara:
      enabled: true
      timeout_seconds: 600
      max_rows: 100000
      rule_sets: # 名前 -> 規則のファイルかディレクトリのパス（config/からの相対パス可）
        sample: yara-rules/sample.yar
    die:
      enabled: true
      timeout_seconds: 120
      max_rows: 10000
    capa:
      enabled: true
      timeout_seconds: 1800
      max_rows: 100000
    floss:
      enabled: true
      timeout_seconds: 1800
      max_rows: 1000000
    cyberchef:
      enabled: true
      timeout_seconds: 120
      max_rows: 100000
      max_input_bytes: 65536 # 64 KiB; a value passed in the request
      max_file_bytes: 268435456 # 256 MiB; a range of an evidence file
      max_output_bytes: 268435456 # 256 MiB; the output of one job (analysis and derivation)
      max_recipe_bytes: 16384 # 16 KiB; the recipe as JSON
      max_output_files: 10000 # files of one output that is a list of files (Unzip, Untar, ...)
      max_memory_mb: 4096 # the Node.js process (Linux RLIMIT_DATA, Windows job object); the V8 heap gets half; at least 1024
  access_log:
    level: evidence # off | evidence | all
    max_bytes: 268435456 # 256 MiB
```

| キー                                     | 既定値               | 説明                                                                                        |
| ---------------------------------------- | -------------------- | ------------------------------------------------------------------------------------------- |
| `transport`                              | `stdio`              | 起動時のトランスポート。CLIオプションが優先する                                             |
| `http.host` / `http.port`                | `127.0.0.1` / `8765` | `transport: http`時のバインド先。`host`はループバックのみ受理する                           |
| `http.allowed_origins`                   | 下記                 | Streamable HTTPのOrigin許可リスト。空・ワイルドカード・非ループバックは拒否する             |
| `http.allowed_hosts`                     | 下記                 | Hostヘッダの許可リスト。同じ規則で検証する                                                  |
| `cases_dir`                              | `cases/`             | 参照対象のケースディレクトリ。全ケース横断で起動する                                        |
| `query.default_limit`                    | `20`                 | 取得系ツールの既定件数                                                                      |
| `query.max_limit`                        | `100`                | 取得系ツールの上限件数                                                                      |
| `query.default_value_chars` | `1024`（`max_value_chars`がそれより小さければ`max_value_chars`） | `query_records`・`query_by_intent`・`get_adhoc_result`の`max_value_chars`を省略したときに、各文字列を返す文字数。明示するなら1以上`max_value_chars`以下 |
| `query.max_value_chars` | `65536` | 上記の`max_value_chars`の上限。1以上 |
| `query.default_array_items` | `100`（`max_array_items`がそれより小さければ`max_array_items`） | `query_records`・`query_by_intent`・`get_adhoc_result`の`max_array_items`を省略したときに、各配列を返す要素の数。明示するなら1以上`max_array_items`以下 |
| `query.max_array_items` | `10000` | 上記の`max_array_items`の上限。1以上 |
| `query.max_response_chars` | `40000` | `query_records`・`query_by_intent`・`get_adhoc_result`・`query_registry_adhoc`の1回の応答の文字数の上限。超える前にページ（`query_registry_adhoc`は行）を終える（`docs/mcp/02-query-contract.md`「応答の大きさ」。`query_registry_adhoc`の打ち切りと続きの読み方は`docs/mcp/06-evidence-access.md`「アドホッククエリ」）。1以上 |
| `query.max_where_bytes` | `1048576` | `query_records`・`summarize_records`・`get_adhoc_result`が受け付ける`where`の大きさ（JSONのUTF-8のバイト数）の上限。超過は`E_QUERY_INVALID_PARAM`（`docs/mcp/02-query-contract.md`「レコード述語（`where`）」）。1以上 |
| `primary_source.<capability>`            | （未設定）           | 同一Capabilityに複数Runnerが存在する場合に`source`未指定で返す既定ソース                    |
| `summarize.primary_source.<capability>`  | （未設定）           | `summarize_records`のみに適用する既定ソース。未設定時は`primary_source`へフォールバック     |
| `summarize.max_groups`                   | `10000`              | `summarize_records`が併合後に保持・返却するグループ数の上限。超過は`E_QUERY_TOO_MANY_GROUPS` |
| `evidence_access.enabled`                | `true`               | 証拠ファイル参照ツール（`list_evidence_files` / `read_evidence_file` / `search_strings`）の提供可否。`false`のとき`tools/list`には載せたまま（一覧は静的）、呼び出しを`E_EVIDENCE_ACCESS_DISABLED`で拒否し、`access_log.sqlite`へ`failure_phase=access_denied`で記録する |
| `evidence_access.max_read_bytes`         | `1048576`            | 1回の読み出しで返す最大バイト数                                                             |
| `evidence_access.max_hex_bytes`          | `65536`              | `encoding=hex`で返す最大バイト数                                                            |
| `evidence_access.search.max_scan_bytes`  | `1073741824`         | `search_strings`の1ページで走査する最大バイト数。メモリイメージのTSVには適用しない（`docs/mcp/06-evidence-access.md`「`search_strings`」） |
| `evidence_access.search.max_matches`     | `200`                | `search_strings`の`limit`の上限                                                             |
| `evidence_access.search.max_pattern_length` | `256`             | `search_strings`の`pattern`の最大文字数                                                     |
| `evidence_access.search.timeout_seconds` | `30`                 | `search_strings`の1回の呼び出しの期限                                                       |
| `adhoc.registry.enabled`                 | `true`               | RECmdによるアドホッククエリの提供可否                                                       |
| `adhoc.registry.timeout_seconds`         | `120`                | 外部ツール実行のタイムアウト                                                                |
| `adhoc.registry.default_rows` | `100`（`max_rows`がそれより小さければ`max_rows`） | `query_registry_adhoc`の`limit`を省略したときに返す行数。明示するなら1以上`max_rows`以下 |
| `adhoc.registry.max_rows`                | `1000`               | 返却する最大行数                                                                            |
| `adhoc.registry.default_value_chars` | `256`（`max_value_chars`がそれより小さければ`max_value_chars`） | `query_registry_adhoc`の`max_value_chars`を省略したときに、各行の`value_data`を返す文字数。明示するなら1以上`max_value_chars`以下 |
| `adhoc.registry.max_value_chars` | `65536` | `query_registry_adhoc`の`max_value_chars`の上限。1以上 |
| `adhoc.memory.enabled`                   | `true`               | Volatilityのアドホック実行（`start_adhoc_analysis`・`start_adhoc_derivation`）の提供可否          |
| `adhoc.memory.timeout_seconds`           | `3600`               | 1ジョブのVolatilityの実行時間の上限。超えたらプロセスを止めて`E_ADHOC_TIMEOUT`で終える     |
| `adhoc.memory.max_rows`                  | `1000000`            | 1ジョブが保存する最大行数。達したら止めて`truncated: true`で完了する                       |
| `adhoc.memory.max_concurrent`            | `2`                  | ケースごとの実行中・開始待ちのジョブ数の上限。1以上                                         |
| `adhoc.memory.dump_max_bytes`            | `4294967296`（4 GiB） | ダンプの1ジョブが書き出してよい合計のバイト数の既定と上限。要求の`max_bytes`はこれ以下に限る。超えたら出力を削除して`E_ADHOC_DUMP_TOO_LARGE`で終える。1以上 |
| `adhoc.refs.max_bytes`                   | `67108864`           | `start_adhoc_analysis`・`start_adhoc_derivation`の`input_ref`が指す値の大きさの上限（`docs/mcp/06-evidence-access.md`「入力の参照（`input_ref`）」）。1以上 |
| `adhoc.files.max_concurrent`             | `4`                  | ケースごとの、ファイルを対象にするジョブ（`docs/mcp/06-evidence-access.md`「ファイルを対象にする解析」「ファイルの範囲の切り出し」）の実行中・開始待ちの数の上限。Volatilityのジョブとは別に数える。1以上。重いもの（capa・FLOSS）は1つで約1〜1.3GBを使うので、4つで約5GBになる |
| `adhoc.carve.enabled`                    | `true`               | `carve.range`（`docs/mcp/06-evidence-access.md`「ファイルの範囲の切り出し」）の提供可否。外部ツールを要さない |
| `adhoc.carve.max_bytes`                  | `4294967296`（4 GiB） | 切り出しの1ジョブが書き出してよいバイト数の既定と上限。要求の`max_bytes`はこれ以下に限り、`length`がそれを超える依頼は受理しない。1以上 |
| `adhoc.yara.enabled`                     | `true`               | `yara_x.scan`と`yara_x.pe_*`の提供可否                                                      |
| `adhoc.yara.timeout_seconds`             | `600`                | 1ジョブの`yr`の実行時間の上限。超えたらプロセスを止めて`E_ADHOC_TIMEOUT`で終える。1以上     |
| `adhoc.yara.max_rows`                    | `100000`             | 1ジョブが保存する最大行数。達したら止めて`truncated: true`で完了する。1以上                 |
| `adhoc.yara.rule_sets`                   | `{sample: yara-rules/sample.yar}` | `yara_x.scan`の`rule_set`で選べる、運用者の規則の集まり。キーは名前（`[a-z0-9][a-z0-9_-]{0,63}`。`forge-`で始まる名前は書けない）、値は規則のファイルかディレクトリのパス（絶対パス、または`config/mcp.yaml`のあるディレクトリからの相対パス）。形が不正なら`E_CONFIG_MCP_INVALID`。パスの実在は起動時に確かめず、使う時点で確かめる。既定の`sample`は同梱のサンプルの規則（本章「YARAの規則の置き場所」） |
| `adhoc.evtx.enabled` / `timeout_seconds` / `max_rows` | `true` / `600` / `100000` | `evtx_dump.records`の提供可否・ジョブ全体の実行時間の上限（ディレクトリの入力では完全性の検証の開始から数え、ファイルごとの`evtx_dump`は残りの時間で起動する）・ジョブ全体の最大行数。意味は`adhoc.yara`の同名のキーと同じ |
| `adhoc.prefetch.enabled` / `timeout_seconds` / `max_rows` | `true` / `600` / `100000` | `prefetch.*`の提供可否・1ジョブの実行時間の上限（ディレクトリの入力では完全性の検証の開始から数える。超えたら`E_ADHOC_TIMEOUT`）・ジョブ全体の最大行数。外部ツールは無い（`docs/mcp/06-evidence-access.md`「Prefetch」「ディレクトリの入力」） |
| `adhoc.die.enabled` / `timeout_seconds` / `max_rows` | `true` / `120` / `10000` | `die.scan`・`die.entropy`の提供可否・`diec`の実行時間の上限・最大行数。意味は`adhoc.yara`の同名のキーと同じ |
| `adhoc.capa.enabled` / `timeout_seconds` / `max_rows` | `true` / `1800` / `100000` | `capa.scan`の提供可否・`capa`の実行時間の上限・最大行数。同上 |
| `adhoc.floss.enabled` / `timeout_seconds` / `max_rows` | `true` / `1800` / `1000000` | `floss.strings`の提供可否・`floss`の実行時間の上限・最大行数。同上 |
| `adhoc.cyberchef.enabled` / `timeout_seconds` / `max_rows` | `true` / `120` / `100000` | `cyberchef.bake`（`docs/mcp/06-evidence-access.md`「CyberChef」）の提供可否・1ジョブの実行時間の上限・解析の最大行数。同上 |
| `adhoc.cyberchef.max_input_bytes` / `max_file_bytes` / `max_output_bytes` / `max_recipe_bytes` | `65536` / `268435456` / `268435456` / `16384` | 依頼に含めた値の大きさ・証拠のファイルの範囲の大きさ・1ジョブの出力の大きさ（解析・派生とも。派生の`max_bytes`の既定と上限）・レシピをJSONにした大きさの上限。1以上 |
| `adhoc.speakeasy.enabled` / `timeout_seconds` / `emulation_seconds` / `max_rows` | `true` / `300` / `120` / `100000` | `speakeasy.emulate`（`docs/mcp/06-evidence-access.md`「エミュレーション」）の提供可否・1ジョブのプロセスの実行時間の上限・speakeasyのエミュレーションの上限（`--limits-total-time`。`timeout_seconds`より小さくなければ設定の検証で拒否する）・解析の最大行数。1以上 |
| `adhoc.speakeasy.max_memory_mb` / `max_output_bytes` / `max_report_bytes` / `max_output_files` | `4096` / `268435456` / `268435456` / `10000` | speakeasyのプロセスのメモリの上限（Linux `RLIMIT_DATA`、Windowsのジョブオブジェクト。Linuxは3072以上、その他は512以上。Unicornが変換のバッファに大きな書き込み可の領域を予約し、Linuxの`RLIMIT_DATA`は触れていない予約も数えるため、Linuxでは2048で起動できない（speakeasy 2.2.0で再測定: 2048は失敗、2304以上は起動する。下限3072は余裕を保つ）。実メモリは約150 MB。Windowsはコミット量の上限であり、実測が無いので一般の下限とする。ADR-0200）・派生で展開し読む大きさの合計の上限（1つの予算。派生の`max_bytes`の既定と上限）・読む報告とzipの中央ディレクトリとマニフェストの大きさの上限・開くzipの項目の数の上限。1以上 |
| `adhoc.cyberchef.max_output_files` | `10000` | 出力がファイルの並び（`Unzip`・`Untar`等）になる派生のジョブで、書き出すファイルの数の上限。1以上 |
| `adhoc.cyberchef.max_memory_mb` | `4096` | Node.jsのプロセスのメモリの上限（MiB）。LinuxはRLIMIT_DATA、Windowsはジョブオブジェクトのプロセスのメモリの上限で付け、V8のヒープの上限はその半分。設定できなければジョブは実行しない。1024以上（設定の検証の下限であり、Node.jsが起動できる最小値ではない）。これより十分小さいと、V8がコード領域を予約できずNode.jsが起動しない（Linuxで測った起動の限界: Node.js v26.15.0は560 MiBで失敗し576 MiBで起動する。2026-12-14。ADR-0183の実装時はv26.13.1で約570 MiB未満） |
| `adhoc.sevenzip.enabled` / `timeout_seconds` / `max_rows` | `true` / `1800` / `100000` | `sevenzip.list`・`sevenzip.extract`（`docs/mcp/06-evidence-access.md`「7-Zip」）の提供可否・1ジョブの実行時間の上限・一覧の最大行数。`tools.sevenzip`が設定済みのときだけ有効。1以上 |
| `adhoc.sevenzip.max_output_files` / `max_output_bytes` / `max_memory_mb` | `10000` / `4294967296` / `4096` | 展開する項目の数の上限・展開の合計の大きさの上限（派生の`max_bytes`の既定と上限）・7-Zipのプロセスのメモリの上限（MiB。付け方は`adhoc.cyberchef.max_memory_mb`と同じ）。1以上。メモリは64以上 |
| `adhoc.outlook.enabled` / `timeout_seconds` / `max_output_bytes` | `true` / `1800` / `4294967296` | `outlook.attachment`（`docs/mcp/06-evidence-access.md`「Outlookの添付の書き出し」）の提供可否・1ジョブの実行時間の上限・ファイルの全添付を書き出す合計の大きさの上限（派生の`max_bytes`の既定と上限）。`tools.juntei`が設定済みのときだけ有効。1以上 |
| `access_log.level`                       | `evidence`           | 参照操作ログの記録レベル（`off` / `evidence` / `all`）                                      |
| `access_log.max_bytes`                   | `268435456`          | `access_log.sqlite`の世代切り出し閾値                                                       |

`primary_source`の既定値として`event_timeline`に`HayabusaRunner`を設定する。`event_timeline`は`HayabusaRunner`（検知ルール一致分のみ）と`EvtxDumpRunner`（全イベント）が同時に有効化されており、Hayabusaが検知したイベントは必ずevtx_dump側にも存在するため、`source`未指定で両者を返すと同一イベントが二重に現れる。既定ソースを固定し、全件側は`source`の明示指定で取得する（`docs/mcp/02-query-contract.md`「既定ソース規約」）。

`summarize.primary_source`は`summarize_records`にのみ適用し、`event_timeline`には`EvtxDumpRunner`を設定する。取得と集約で適切なソースが逆になるためである。個々のレコードを読むときは検知ルールで絞られたHayabusa側が有用だが、件数を数えるときは母数が全件でなければ意味を持たない。正規化ディメンションはHayabusaの行にもあるが、規則に当たったイベントだけで、1レコードが当たった規則の数だけ重なる（10章「正規化ディメンション」）。

`summarize.max_groups`は、`summarize_records`が並び順を決めるために併合後の全グループを保持することに対する、サーバ側の保持量と応答規模の上限である（`docs/mcp/02-query-contract.md`「複数ストアの併合」）。各ストアの`GROUP BY`の走査費用は抑えない。超過は切り詰めず`E_QUERY_TOO_MANY_GROUPS`で拒否する。切り詰めれば上位以外のグループが黙って消え、集計結果として読まれる。

各ストアの`GROUP BY`が使うSQLiteの一時領域は`max_groups`の対象外である。1つのサーバプロセスは集約SQLを常に1つずつ実行するため（ストア間もリクエスト間も直列）、プロセス1つあたりの同時使用量は最大でも1ストアの一致行の射影に留まるが、プロセス間は直列化しないため、システム全体ではその量に同時に稼働するサーバプロセス数（stdioはクライアントごとに1プロセス、HTTPは1プロセス）を掛けた量になる。サーバは読み取り接続で`PRAGMA temp_store = FILE`を明示するため、この領域はOSの一時ディレクトリ（Windowsでは`TEMP`、それ以外では`SQLITE_TMPDIR` / `TMPDIR`）に置かれる。**運用上の制約: 一時ディレクトリには、ケース内で最大の`normalized.sqlite`の容量に、同時に稼働させるMCPサーバプロセス数を掛けた空き容量を確保する。** 不足はSQLiteの書き込み失敗（`SQLITE_FULL`）として、当該リクエストと満杯の間に一時領域を要した他のリクエストの`E_DISK_FULL`（`details.location`は`temp`）になる（`docs/mcp/03-error-model.md`「資源」）。ストアは損なわない（`docs/mcp/02-query-contract.md`「複数ストアの併合」、ADR-0026）。

解決順序は`summarize.primary_source.<capability>` → `primary_source.<capability>` → 全ソースとする。`coverage`から機械的に導出する規則（`docs/mcp/05-open-issues.md`「`mcp.primary_source`の適用範囲」）は導入せず、設定で明示する。

`adhoc.registry`は、解析時の`RECmdRunner`と同じ実行条件（`tools.recmd`が設定済みで、`.dll`なら`tools.dotnet`もある）を満たすときだけ有効となり、OSでは判定しない（EZ ToolsはLinuxでも動く。ADR-0028）。満たさない場合、`enabled: true`であっても`list_capabilities`の`adhoc`は`available: false`を返し、`query_registry_adhoc`は`E_ADHOC_TOOL_UNAVAILABLE`となる。`enabled: false`も同じ扱いである。

`adhoc.yara`は、`tools.yara_x`（YARA-Xの`yr`。`setup-tools install --tool yara_x`が記録する）が設定済みのときだけ有効となる。満たさない場合と`enabled: false`の場合、`yara_x.scan`と`yara_x.pe_*`は`E_ADHOC_TOOL_UNAVAILABLE`となる。`adhoc.die`・`adhoc.capa`・`adhoc.floss`も同じく、それぞれ`tools.die`・`tools.capa`・`tools.floss`が設定済みのときだけ有効となり、満たさなければそのツールだけが`E_ADHOC_TOOL_UNAVAILABLE`となる。`adhoc.cyberchef`は、`tools.node`と`tools.cyberchef`の両方が設定済みのときだけ有効となる（`setup-tools install --tool cyberchef`が記録する）。capaとFLOSSは1ジョブで1GBを超えるメモリを使うため、同時実行数（`adhoc.files.max_concurrent`）はホストのメモリに合わせて決める。`tools.yara_x`はどのRunnerも要求しないキーであり、未設定でも`run`には影響しない。

### YARAの規則の置き場所

運用者の規則（`adhoc.yara.rule_sets`）は、`config/yara-rules/`に置くことを推奨する。値は`config/mcp.yaml`のあるディレクトリからの相対パスで書ける（`yara-rules/<ファイル>`）。

- `config/yara-rules/`の中身はリポジトリで管理しない（`.gitignore`の対象）。組織の規則を公開のリポジトリへ入れないためである。例外は同梱のサンプル`config/yara-rules/sample.yar`だけで、これは管理する
- サンプルは調査でそのまま使える小さな規則の集まりで、既定の設定の`sample`として使える。ファイルの途中から始まるPE、UPXで圧縮されたPE、Base64で符号化したPEの先頭、符号化したコマンドを渡すPowerShellのコマンド行を見つける。どれも何が見つかったかを述べる規則であり、悪性の判定ではない。各規則の`meta`に説明・次の一手（`hint`）・参照先を書き、運用者が規則を書くときの見本を兼ねる
- 規則の名前を足す・消すには`config/mcp.yaml`を編集してサーバを再起動する。規則の中身の変更は、次のジョブから効く（ジョブごとにコンパイルする）
- `config/yara-rules/`の外（共有の保存先等）の規則も、絶対パスで指定できる

`adhoc.evtx`は、解析時の`EvtxDumpRunner`と同じく`tools.evtx_dump`が設定済みのときだけ有効となる。満たさない場合と`enabled: false`の場合、`evtx_dump.records`だけが`E_ADHOC_TOOL_UNAVAILABLE`となる。`adhoc.prefetch`は外部ツールを要さず、`enabled`だけで決まる。ファイルを対象にするジョブとして、同時実行数は`adhoc.files.max_concurrent`に含める。

`adhoc.memory`は、解析時の`VolatilityRunner`と同じく`tools.volatility3`が設定済みのときだけ有効となる。満たさない場合と`enabled: false`の場合、`start_adhoc_analysis`・`start_adhoc_derivation`は`E_ADHOC_TOOL_UNAVAILABLE`となる。ジョブのワーカーは、サーバが起動時に読み込んだ`config.yaml`・`tools.yaml`で実行する（`start_analysis`と同じ）。`max_concurrent`はケースごとの上限で、`start_adhoc_analysis`と`start_adhoc_derivation`のジョブを合わせて数える。解析のVolatilityタスク（8章「MEMORY_DIRの処理方針（Volatility Runner）」）とは別に数える。同時に走るVolatilityの総数は、解析の並列度にこの値を足したものになる。ジョブの結果に保持期限の設定は無い。結果は`delete-adhoc-job`で削除するまで残り（`docs/mcp/06-evidence-access.md`「保持と削除」）、量は`max_rows`・`dump_max_bytes`で1ジョブごとに抑える。

`access_log.level: evidence`（既定）は証拠ファイル参照とアドホッククエリのみを記録し、`normalized.sqlite`への通常クエリは記録しない（3.7節）。

`query.default_limit` / `query.max_limit`が11章のCLI/API契約（既定100・上限1000）より小さいのは、ツール結果がモデルのコンテキストへ直接載るためである（`docs/mcp/02-query-contract.md`「コンテキスト予算」）。`adhoc.registry.default_rows`・`default_value_chars`も同じ理由で小さく、行数と値の長さの両方で応答の大きさを抑える（ADR-0191）。`query.default_value_chars`も同じく、`limit`と合わせて応答の大きさを抑える（ADR-0192）。`query.default_array_items`は配列の要素の数を抑える（ADR-0205）。それでも行の幅はCapability・列・値で決まり、行数と値の長さだけでは応答の大きさが決まらないため、`query.max_response_chars`で応答の全体を抑える（ADR-0203）。契約は文字数で、クライアントのトークン数を保証しない。既定の40,000文字は、Claude Codeの既定の上限（25,000トークン）を超えた1つの応答（IR03、59,241文字）の比から見積もった値で、通し確認で読めることを確かめて調整する。省略したときの既定値は上限（`max_rows`・`max_value_chars`）を超えない。既存の設定が上限だけを小さくしていても、読み込みで失敗させないためである。

`transport: stdio`ではクライアントごとに別プロセスが起動する。`access_log.sqlite`への同時追記が発生するため、WALと`busy_timeout`を前提とする（3.7節）。

### HTTPバインドの検証（V6）

`http.host`は`127.0.0.1` / `::1` / `localhost`のいずれかでなければならず、それ以外は`config/mcp.yaml`の読み込み時に`E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN`で拒否する。`0.0.0.0`と`::`はワイルドカードでありループバックではないため、同じく拒否する。

`http.allowed_origins`・`http.allowed_hosts`は、空である場合に加えて**各要素の構文と到達可能性**を検証し、違反を同じコードで拒否する。

| 対象                   | 受理する形                                                            |
| ---------------------- | --------------------------------------------------------------------- |
| `http.allowed_origins` | `http://` または `https://` + ループバックホスト + 任意のポート       |
| `http.allowed_hosts`   | ループバックホスト + 任意のポート                                     |

ループバックホストは`127.0.0.1` / `::1` / `localhost`とし、IPv6はブラケット形式（`[::1]`）で書く。大文字小文字は区別しない。パス・クエリ・フラグメント・userinfoを含む値、`*`・`null`・ワイルドカードを含む値、スキームを欠く値は受理しない。

**非空であることは安全であることを意味しない。** `*`と`null`は非空のまま全Originを許可し、`https://evil.example.com`は非空のまま何にも一致しない。前者は誰でも通し、後者は「規則を設定した」という誤解だけを残す。どちらも空チェックだけでは検出できないため、要素単位で検証する。

`mcp`の`--host` / `--port`が設定を上書きする場合、実効の待受けから導いたループバックの項目（`<host>:<port>`と`localhost:<port>`、およびOriginの`http://`形式）を許可リストへ常に加える。上書きした待受けが、設定の許可リストに無い正規のクライアントを拒否しないようにするためで、攻撃者のドメインはこれらに一致しない。加えた後の値にもV6を実行する（`docs/design/11-entrypoints.md` 11.4節）。

V1〜V5と異なり、V6は`config/mcp.yaml`のみで判定できるため読み込み関数の内側で実行する。`mcp`と`validate-config`のどちらから読んでも同じ検証を通り、検証の呼び出しを忘れる経路が存在しない。

この検証を設定層に置くのは、HTTPの公開面が証拠ファイルの読み出し・検索、外部ツールによるアドホック解析、強制再解析、抽出、キャンセルを含み、HTTP認証が未実装だからである（`docs/mcp/01-api-overview.md`「HTTPのセキュリティ境界」）。リモート対応の解禁条件は同章「リモート対応の前提条件」を正本とする。

`allowed_origins`の空を「全許可」と読まないのは、空が運用者にとって「まだ設定していない」を意味する値だからである。全許可として扱うと、最も設定が進んでいない状態が最も危険な挙動になる。

## Runner・Capabilityの追加/切り替え手順

| 作業                 | 手順                                                                                                                                                                                                                |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 既存Runnerの切り替え | `config/config.yaml`の該当Capabilityで使用するRunnerを`enabled: true`、停止するRunnerを`enabled: false`（またはエントリ削除）にし、必要に応じて定義順序を調整する。実行環境ごとに使い分ける場合は`run_on`を設定する |
| 新規Runnerの導入     | `runners/`にRunnerクラスを実装し、該当Capabilityへエントリを追加して`enabled: true`にする                                                                                                                           |
| 新規Capabilityの追加 | `Capability` enumへの値追加 → `normalized.sqlite`のスキーマ定義（10章） → Runnerクラス実装 → `config/config.yaml`へエントリ追加 → Capabilityの宣言（`CapabilitySpec`。8章）                                       |

いずれの場合もMCPサーバーのツール定義は変更不要である。`query_records`はCapability名を引数に取るため、新規Capabilityはツールを増やさずに到達できる。必要なのはCapabilityの宣言（8章「Capability追加時の読み取り側実装ポイント」）に`docs/mcp/08-capability-query-profile.md`の宣言スロット（`time_field` / `default_fields` / `summarizable_fields` / `evidence_derived`）を書き、Runnerごとの`coverage`を`SOURCE_COVERAGE`に書くことのみであり、`fields`と受理可能なフィルタは10章のカラム定義から導出される。

調査ガイド（`get_investigation_guide`。`docs/mcp/07-tool-catalog.md`「支援ツール」）の`topic`はCapabilityごとに置かないため、Capabilityを追加・改名・削除しても列挙値は変わらない。ただし本文（`atoami/mcp/guide/<topic>.md`）はCapability名を挙げて調べる順と行の読み方を書くため、改名・削除したCapabilityを本文が挙げていないか、追加したCapabilityが既存の`topic`の手順に入るか（例: メモリの新しいCapabilityを`memory`の順のどこで読むか）を見直す。本文を変えたら同章の公開の手順に従う。

宣言を欠いたCapabilityは`list_capabilities`に現れながら既定射影も集約軸も持たない状態になる。実行時まで症状が出ないため、`docs/design/14-quality-and-ops.md` 14.8節の静的検証で拒否する。

## RECmdのマルチカテゴリ出力を扱う規約

RECmd（特に`DFIRBatch.reb`）は1回の実行で複数種別のレジストリ情報を生成し得るが、Capabilityは`registry_entries`のまま維持する。これによりSchedulerのタスク粒度（`host × artifact × capability × runner`）を維持しつつ、RECmdの多様な出力を後段で選別できる。

- RECmdのバッチ内マップごとにCapabilityを増やさず、`registry_entries`レコードの`category`で種別を表現する
- ShimCache（AppCompatCache）もこの方針に含める。`DFIRBatch.reb`で解析できるため専用Capability・専用Runnerは設けず、`registry_entries`の`category=execution`として取得する。デコード後の個別フィールド（キャッシュ位置・実行フラグ等）は`registry_entries`共通形に収まらないため、10章の規約どおり`details`へ保持する
- 必要なマップ有効化やカテゴリ絞り込みは`recmd.maps`および`recmd.include_categories`で制御する
- MCPサーバーは`capability=registry_entries`を前提に`category`で絞り込む

## リポジトリ所有のRECmdバッチ

`recmd.batches`は実行するバッチファイルを順に並べたリストとする。RECmdの`--bn`は1回の起動につき1バッチしか受け付けないため、**エントリ1件ごとに同じハイブ群を再走査する別プロセスが起動する**。実行コストはエントリ数に比例するため、無条件に増やさない。

| キー            | 既定              | 説明                                                 |
| --------------- | ----------------- | ---------------------------------------------------- |
| `recmd.batches` | `[DFIRBatch.reb]` | 実行するバッチファイル名の配列。順序は指定どおり保つ |

バッチ名は重複を許さない。raw出力は`raw/recmd/<バッチ名の拡張子なし>.json`（とRECmdの標準出力`.log`。8章「RECmdが解析しなかったハイブ」）へバッチごとに分けて保存するため、同名を2度指定すると後の実行が先の出力を上書きし、結果が黙って欠ける。重複は`E_CONFIG_CAPABILITIES_INVALID`で拒否する。

### バッチファイルの解決順序

1. `config/recmd_batches/<name>` — 本リポジトリが所有するバッチ
2. `<RECmdのディレクトリ>/BatchExamples/<name>` — RECmd同梱のバッチ。`tools.recmd`が指す`RECmd.exe`または`RECmd.dll`の親ディレクトリ

いずれにも存在しない場合は`E_BATCH_NOT_FOUND`で失敗させる。

リポジトリ側を先に探すのは、**RECmd同梱の`BatchExamples/`が`tools/`配下にあり、`.gitignore`対象かつ`setup-tools`が再取得時に上書きする領域だから**である。DFIRBatch.rebへ直接キーを追記してもバージョン管理されず、ツール更新で消える。本プロジェクトが維持すべきバッチは`config/recmd_batches/`に置く。

### バッチが1件も一致しなかった場合

RECmdは、バッチ内のどのキーもハイブに存在しない場合、**終了コード0のまま出力ファイルを一切書かない**。狭い範囲を狙うバッチではこれが正常系として頻出するため、当該バッチをスキップしてwarning code `W_RECMD_BATCH_NO_RESULTS`を記録し、他のバッチの結果で処理を続ける。

**全バッチが空だった場合はタスクを失敗させる**（`E_TOOL_OUTPUT_MISSING`）。0件で`completed`とすると「該当する痕跡が無かったホスト」と区別できなくなるためであり、`W_MEMORY_PLUGIN_FAILED`の全プラグイン失敗時と同じ判断である（14章）。

### `wmi-persistence.reb`（同梱）

DFIRBatch.rebは`SOFTWARE\Microsoft\Wbem`配下を一切対象にしない。WMI永続化の痕跡のうち、CIMリポジトリではなくレジストリ側に残るものを拾うため、本リポジトリで次のバッチを維持する。

| `Description`                | KeyPath（SOFTWARE）    | ValueName                    | 意味                                                  |
| ---------------------------- | ---------------------- | ---------------------------- | ----------------------------------------------------- |
| `Autorecover MOFs`           | `Microsoft\Wbem\CIMOM` | `Autorecover MOFs`           | CIMリポジトリ再構築時にWMIが再コンパイルするMOFの一覧 |
| `MOF Self-Install Directory` | `Microsoft\Wbem\CIMOM` | `MOF Self-Install Directory` | 配置したMOFが自動コンパイルされるディレクトリ         |

`Autorecover MOFs`は`REG_MULTI_SZ`で、実測（Windows 10）で約54KBの生データに300件超のパスを含む。リポジトリを削除しても**この一覧に載ったMOFは再コンパイルされる**ため、`%SystemRoot%`外を指すパスは永続化の強い指標となる。`wmi_subscriptions`（10.7節）がCIMリポジトリの現在値を見るのに対し、こちらは「リポジトリが消えても復活する定義」を見る点で補完関係にある。

`Category`は`WMI`とし、`recmd.maps`で`persistence`へ変換する（本章「RECmd標準マップセット」）。RECmd同梱バッチの語彙（`Autoruns`等）を借りないのは、上流が改名した際に本リポジトリのバッチが巻き込まれることを避けるためである。

**バッチファイルへのキー追加は`recmd.maps`の変更と同じ承認フローを要する**（本章「RECmdマップ更新承認フロー」）。新しい`Category`を導入する場合は`recmd.maps`と`include_categories`、`config/mcp.yaml`の`registry_category_tags`を同時に更新する。

### `persistence.reb`（同梱）

DFIRBatch.rebに無い、永続化に使われるレジストリの場所を維持するバッチ（ADR-0293）。場所の一覧はバッチファイルを正本とする。`Category`は`Persistence`（`recmd.maps`で`persistence`へ変換する）、`Description`（`sub_category`）は場所の種類（`LSA Packages`・`Print Monitors`・`Per-User COM Servers`など）である。

- DFIRBatch.rebが扱う場所（Run系のキー、サービス、Winlogonの`Shell`・`Userinit`、IFEOの`Debugger`、`SilentProcessExit`、App Pathsなど）は重ねない
- 値はそのまま出力し、良し悪しを判定しない
- COMの`InprocServer32`・`LocalServer32`とTypeLibは、利用者の`UsrClass.dat`だけを読む。`SOFTWARE`の全件はIR04の2台で4,414行と6,560行になり、ほとんどがWindowsの部品の登録だからである
- Officeは、アドインの登録（利用者・マシン・32ビット側・Click-to-Run）、Excelの`Options`キー全体（`OPEN`等の名前は番号が付き、値の名前を前もって指定できない）、Wordの`STARTUP-PATH`・`GlobalDotName`、Outlookのホームページの`URL`とマクロの`Level`、`VBAWarnings`・`AccessVBOM`・`blockcontentexecutionfrominternet`と信頼できる場所を読む。利用者とマシンの両方で、Excelの`Options`、Wordの起動の値、Outlookのホームページと`Level`、マクロと保護の設定、信頼できる場所はPoliciesの下も読む。アドインの登録はPoliciesの下を読まず、管理者が有効・無効を固定するポリシーは出力に無いので、登録の行だけではアドインが読み込まれるかは分からない。Officeが入った実物のハイブは無く人工のハイブでだけ確かめ、`Outlook\Today`の`Url`と`Outlook\Security`の`Level`は公式の文書で確かめていない。`TrustRecords`はDFIRBatch.rebが扱う。COMアドインの登録はProgIDで、DLLは出力の行からは決まらない
- ファイルの関連付けは、実行に使う拡張子と`search-ms`のコマンドだけを読み、全拡張子は読まない
- RECmdは値の無いキーを行にしないため、サブキーの名前だけで登録される拡張（既定の値の無いContext Menu Handlerなど）は出ない。`HKCU`と`HKLM`の登録の突き合わせ（COMの上書きの判定）もバッチでは表せない

`config/recmd_batches/persistence.reb`の全項目は、項目ごとの値を置いたハイブを実際のRECmdで読む試験で確かめる（キーの書き誤りはエラーにも行にもならないため）。

### `host-config.reb`（同梱）

端末が何を防ぎ、何を記録していたかを決める設定を維持するバッチ（ADR-0300）。LSAとNTLM、監査ポリシーの場所、イベントログ、クラッシュダンプ、PowerShellのログのポリシー、コード整合性、セーフモード、SIPと信頼プロバイダー、Security Centerの登録などである。場所の一覧はバッチファイルを正本とする。新しい`Category`は作らず、記録の設定は`Event Logs`（`event_log_config`）、ほかは`Threat Hunting`（`security_config`）とする。

- DFIRBatch.rebと`persistence.reb`が扱う場所は重ねない
- 値はそのまま出力し、良し悪しを判定しない。ただしRECmdのバッチ出力はバイナリの値を`(Binary data)`とするので、監査ポリシー（`PolAdtEv`）の行で分かるのはキーの場所と最終書き込み時刻までで、設定の中身は出ない。キーや値が無いことは行にならない。行が無いことは、既定の動作であることも、設定が消されたことも示し得る
- `WINEVT\Channels`の`ChannelAccess`は読まない（IR04の2台で770行と1,135行になり、ほとんどがWindowsの既定である）。BFEの永続フィルターは読まない（バイナリの値で、RECmdの出力は`(Binary data)`だけである）。どちらもアドホックのレジストリ検索で調べる
- `SafeBoot`・SIP・信頼プロバイダーはWindowsの部品の登録が大半で、IR04の2台で1台あたり約500行から600行になる。第三者の登録が紛れる場所なので読む

## RECmd標準マップセット

`recmd.maps`は`recmd.batches`が挙げる全バッチ（`DFIRBatch.reb`および本章「リポジトリ所有のRECmdバッチ」）の全マップを対象とし、既定ですべて有効化する。本節が`config/config.yaml`の`recmd`設定の正本であり、Capabilityマッピング例の`registry_entries`ブロックは本節を参照する。

```yaml
recmd:
  batches:
    - DFIRBatch.reb
    - wmi-persistence.reb
    - persistence.reb
    - host-config.reb
  include_categories:
    [
      system_info,
      device_history,
      network,
      user_accounts,
      execution,
      persistence,
      user_activity,
      software_inventory,
      cloud_storage,
      services_config,
      event_log_config,
      office_config,
      exchange_config,
      browser_history,
      installed_software,
      volume_shadow_copy,
      security_config,
    ]
  maps:
    - name: "System Info"
      category: system_info
    - name: "Devices"
      category: device_history
    - name: "Network Shares"
      category: network
    - name: "User Accounts"
      category: user_accounts
    - name: "Program Execution"
      category: execution
    - name: "Autoruns"
      category: persistence
    - name: "User Activity"
      category: user_activity
    - name: "Third Party Applications"
      category: software_inventory
    - name: "Cloud Storage"
      category: cloud_storage
    - name: "Services"
      category: services_config
    - name: "Event Logs"
      category: event_log_config
    - name: "Microsoft Office"
      category: office_config
    - name: "Microsoft Exchange"
      category: exchange_config
    - name: "Web Browsers"
      category: browser_history
    - name: "Installed Software"
      category: installed_software
    - name: "Volume Shadow Copies"
      category: volume_shadow_copy
    - name: "Threat Hunting"
      category: security_config
    - name: "WMI"
      category: persistence
    - name: "Persistence"
      category: persistence
```

`include_categories`は`maps[].category`の全量と一致させる。ずれるとマップが出力したレコードが取り込み時に破棄される（または取り込んだカテゴリを絞り込めない）ため、変更時は必ず同時に更新する。

ノイズ量が案件要件に見合わないカテゴリは`include_categories`から除外して運用する。`maps`の定義は残すため、再度含める場合は`include_categories`への追記のみで足りる。

## RECmdマップ更新承認フロー

`recmd.maps`または`recmd.include_categories`を変更する場合は以下を必須とする。

1. 変更提案PRに、追加/削除対象マップ名・対応`category`・想定ユースケースを記載する
2. 代表ケース（最小1件）で差分実行し、`normalized.sqlite`の件数変化と`category`内訳を添付する
3. MCPクエリ互換性（既存`category`指定が壊れないこと）を確認する
4. 設計ドキュメント（本章および必要に応じて10章・14章）を同時更新する
5. レビュー承認者を最低2名（フォレンジック観点1名、プラットフォーム観点1名）とする

既存`category`への既定マップ変更はマイナー更新で行い、`category`削除や意味変更はメジャー変更相当として扱う。

## `recmd.maps`によるcategory変換規約

RECmdRunnerは、RECmd生出力の`Category`フィールドを`registry_entries.category`へ格納する際、値を透過させず`recmd.maps`の`name -> category`対応表で変換する。これによりRECmdバッチファイルの命名規則が変わっても、`category`固定語彙とMCPクエリ契約（`registry_category_tags`含む）への影響を切り離せる。

- 変換ロジック: RECmd出力の`Category`値と`recmd.maps[].name`を突き合わせ、一致したマップの`recmd.maps[].category`を格納する
- `name`はRECmd/バッチファイルが出力する人間可読な分類文字列（例: `"Program Execution"`）
- `category`はシステム全体で一貫した固定語彙（例: `execution`, `browser_history`）であり、MCPクエリやintent解決（`registry_category_tags`）はこの変換後の値を前提とする
- いずれの`name`とも一致しない場合は「未知のカテゴリ」としてエラーを記録し処理を続行する（格納値は後述）

### 変換例

| RECmd `Category`（生値） | `recmd.maps[].name`一致  | 格納される`category` |
| ------------------------ | ------------------------ | -------------------- |
| `Program Execution`      | `"Program Execution"`    | `execution`          |
| `Autoruns`               | `"Autoruns"`             | `persistence`        |
| `User Activity`          | `"User Activity"`        | `user_activity`      |
| `Event Logs`             | `"Event Logs"`           | `event_log_config`   |
| `Threat Hunting`         | `"Threat Hunting"`       | `security_config`    |
| `Volume Shadow Copies`   | `"Volume Shadow Copies"` | `volume_shadow_copy` |
| `Devices`                | `"Devices"`              | `device_history`     |
| `Cloud Storage`          | `"Cloud Storage"`        | `cloud_storage`      |

`Event Logs`・`Threat Hunting`はRECmdの生カテゴリ名をそのまま採用しない例である。実データ上、`Event Logs`はETW Autologgerプロバイダの有効/無効設定（ログ収集機構自体の無効化検知に関わるためアンチフォレンジック観点を持つ）、`Threat Hunting`はRDP受理設定・NLA必須化・WDigest設定など「攻撃者に悪用されやすいセキュリティ設定の現在値」であって検知結果（アラート）ではない。名称をそのまま`category`にすると意味を誤解させるため、内容に即して`event_log_config`・`security_config`へ改名して格納する。

### 未知カテゴリ時のcategory格納値

RECmd出力の`Category`が`recmd.maps[].name`のいずれとも一致しない場合、`registry_entries.category`には固定センチネル値`"unknown"`を格納する。これによりRECmdのカテゴリ種別が増えても即座にエラー・欠損とはならず、「気づいたら`recmd.maps`にレビューを通して追記する」運用フローに乗せられる。

- レコード自体は破棄せずに保存する（生値は`details.raw_category`等に保持することを推奨）
- `operations_log.sqlite`へ未知カテゴリの検知を記録する（`name`、件数）
- `category="unknown"`のレコードは`registry_category_tags`に`unknown`が未定義のため、通常のintent経由ではヒットしない。存在に気づくための可視化目的のセンチネルであり、検索性を担保するものではない

## タグメタデータ例（intent解決用）

MCPサーバの`query-intent`は、Capabilityと`registry_entries`カテゴリに付与された`tags`を用いて解決する。タグは`intent`仕様に対する解決インデックスとして扱い、`intent -> Capability/category`の固定列挙は最小化する。定義先は`config/mcp.yaml`とする（本章「config.yamlとmcp.yamlの分割基準」）。

- `tags`は複数指定可能（配列）で、1つのCapability/カテゴリに複数の検索観点を付与してよい
- `registry_entries`はカテゴリ単位で`tags`を管理する
- `tags`には性質の異なる2系統が混在してよい: (1)証跡種別観点（`execution`/`user_activity`/`file_access`/`network`/`system_info`等）、(2)攻撃者行動観点（`defense_evasion`/`lateral_movement`/`credential_access`等、MITRE ATT&CK的な着眼点）。後者は`security_config`・`event_log_config`・`volume_shadow_copy`のように「証跡そのもの」ではなく「悪用/改ざんされ得る設定値」を表すカテゴリで用いる

```yaml
capability_tags:
  vol_windows_processes: [execution, endpoint_evidence]
  vol_windows_connections: [network]
  vol_windows_malware_malfind: [defense_evasion, execution]
  prefetch_execution: [execution, endpoint_evidence]
  lnk_access: [user_activity]
  jumplist_access: [user_activity]
  shellbag_access: [user_activity, file_access]
  recycle_bin_entries: [user_activity, file_access]
  scheduled_tasks: [persistence]
  defender_log_entries: [detection]
  powershell_history: [execution, user_activity]
  search_index_items: [file_access, user_activity]
  activity_timeline: [execution, user_activity]
  cryptnet_url_cache: [network]
  rdp_cache_tiles: [user_activity]
  web_access_logs: [network]
  onedrive_items: [file_access]
  onedrive_deletions: [user_activity, file_access]
  onedrive_logs: [user_activity, file_access]
  windows_notifications: [user_activity, detection]
  windows_notifications_removed: [user_activity, detection]
  pca_entries: [execution]
  outlook_items: [user_activity]
  outlook_attachments: [user_activity, file_access]
  amcache_file_entries: [execution, software_inventory]
  amcache_driver_binaries: [execution, software_inventory]
  amcache_device_containers: [system_info]
  amcache_device_pnps: [system_info]
  amcache_driver_packages: [software_inventory]
  srum_app_resource_usage: [user_activity]
  srum_app_timeline: [user_activity]
  srum_network_usage: [network]
  srum_network_connectivity: [network]
  srum_push_notifications: [user_activity]
  ual_client_access: [network, user_activity]
  ual_role_access: [network]
  ual_dns: [network]
  ual_system_identity: [system_info]
  ual_virtual_machines: [system_info]
  chromium_visits: [user_activity, web_activity]
  chromium_downloads: [user_activity, web_activity, file_access]
  chromium_cookies: [web_activity]
  chromium_logins: [web_activity, credential_access]
  chromium_autofill: [user_activity, web_activity]
  chromium_credit_cards: [web_activity, credential_access]
  chromium_bookmarks: [user_activity, web_activity]
  chromium_extensions: [web_activity, software_inventory, persistence]
  chromium_profiles: [user_activity, web_activity]
  chromium_shortcuts: [user_activity, web_activity]
  chromium_url_search_terms: [user_activity, web_activity]
  firefox_url_search_terms: [user_activity, web_activity]
  chromium_favicon_bitmaps: [web_activity]
  chromium_top_sites_thumbnails: [web_activity]
  chromium_dips_bounces: [user_activity, web_activity]
  chromium_dips_popups: [web_activity]
  chromium_keywords: [web_activity]
  chromium_addresses: [user_activity, web_activity]
  chromium_autofill_profiles: [user_activity, web_activity]
  chromium_server_addresses: [user_activity, web_activity]
  chromium_transport_security: [web_activity]
  chromium_content_settings: [web_activity]
  chromium_permission_actions: [user_activity, web_activity]
  firefox_visits: [user_activity, web_activity]
  firefox_downloads: [user_activity, web_activity, file_access]
  firefox_legacy_downloads: [user_activity, web_activity, file_access]
  firefox_cookies: [web_activity]
  firefox_logins: [web_activity, credential_access]
  firefox_signons: [web_activity, credential_access]
  firefox_signons_deleted_logins: [user_activity, credential_access]
  firefox_form_history: [user_activity, web_activity]
  firefox_bookmarks: [user_activity, web_activity]
  firefox_extensions: [web_activity, software_inventory, persistence]
  firefox_sessions: [user_activity, web_activity]
  firefox_session_files: [user_activity, web_activity]
  firefox_permissions: [web_activity]
  firefox_host_permissions: [web_activity]
  firefox_origin_interactions: [user_activity, web_activity]
  ie_webcache_entries: [user_activity, web_activity, file_access]
  ie_webcache_cookies: [web_activity]
  ie_webcache_hsts: [web_activity]
  ie_index_dat: [user_activity, web_activity, file_access]
  chromium_session_navigations: [user_activity, web_activity]
  chromium_session_form_controls: [user_activity, web_activity]
  chromium_service_workers: [web_activity, persistence]
  chromium_notifications: [user_activity, web_activity]
  chromium_site_characteristics: [web_activity]
  chromium_sync_navigations: [user_activity, web_activity]
  chromium_shared_proto_db: [user_activity, web_activity, file_access]
  chromium_cache: [web_activity]
  chromium_code_cache: [web_activity]
  chromium_cache_storage: [web_activity]
  firefox_cache: [web_activity]
  chromium_file_system_entries: [web_activity]
  chromium_storage_buckets: [web_activity]

registry_category_tags:
  system_info: [system_info]
  device_history: [user_activity]
  network: [network]
  user_accounts: [user_activity]
  execution: [execution, persistence]
  persistence: [persistence]
  user_activity: [user_activity]
  software_inventory: [software_inventory]
  cloud_storage: [file_access, user_activity]
  services_config: [system_info, persistence]
  event_log_config: [system_info, defense_evasion]
  office_config: [user_activity]
  exchange_config: [system_info]
  browser_history: [user_activity, file_access, web_activity]
  installed_software: [software_inventory, system_info]
  volume_shadow_copy: [defense_evasion]
  security_config: [lateral_movement, credential_access]
```

`registry_category_tags`のキー集合は「RECmd標準マップセット」の`maps[].category`と一致させる。不足があると当該カテゴリのレコードが`query-intent`のタグ解決から漏れる（`docs/mcp/02-query-contract.md`「タグ設定の整合性に関する注意」）。センチネル値`unknown`は意図的にエントリを設けない。

intentは同じファイルの`intents`で定義する。`description`は`list_intents`がそのまま返す説明文、`required_tags`は当該intentが対象とするCapability・カテゴリの条件で、タグ集合が`required_tags`をすべて含むエンティティが対象になる（`docs/mcp/02-query-contract.md`「intent定義」）。

```yaml
intents:
  program_execution:
    description: プログラム実行の痕跡。Prefetch・Amcache・レジストリの実行系カテゴリ等を横断する。SRUMは時刻が集計の記録の時刻か集計の区間の終わりであり、実行した時点ではないので含めない。Prefetchが無効・欠けたホストでも、query_recordsでsrum_app_resource_usage・srum_app_timelineを直接確かめられる
    required_tags: [execution]
  web_activity:
    description: Webブラウザの閲覧・ダウンロード・保存した情報・拡張。Chromium系とFirefoxのCapabilityと、レジストリのbrowser_historyカテゴリを横断する
    required_tags: [web_activity]
```

`required_tags`をすべて持つCapabilityまたはカテゴリが少なくとも1つ存在しなければならない（本章「カテゴリ語彙の整合性検証」V7）。

## カテゴリ語彙の整合性検証

RECmdのカテゴリ語彙は3箇所で同期を要し、いずれのずれも設定時ではなく実行時・クエリ時に静かな欠損として現れる。ファイル隣接ではこれを担保できないため、コードによる検証を必須とする。

| ID  | 検証対象                                                                   | 定義場所                                 | 破れたときの症状                                                        |
| --- | -------------------------------------------------------------------------- | ---------------------------------------- | ----------------------------------------------------------------------- |
| V1  | `recmd.include_categories` ⊆ `recmd.maps[].category`                       | ともに`config/config.yaml`               | どのマップも出力しないカテゴリを指定した死に設定になる                  |
| V2  | `recmd.maps[].category` = `registry_category_tags`のキー集合               | `config/config.yaml` / `config/mcp.yaml` | 当該カテゴリが`query_by_intent`から到達不能になる                       |
| V3  | `capability_tags`のキー = `Capability` enumの値                            | `config/mcp.yaml`                        | 存在しないCapabilityへのタグが無視される                                |
| V7  | `intents.*.required_tags`をすべて持つCapabilityまたはカテゴリが1つ以上ある | `config/mcp.yaml`                        | どのCapability・カテゴリにも解決されないintentが公開され、常に0件を返す |

- **V1**は`config/config.yaml`単独で完結するため、`load_runtime_config()`の実行時に検証し、違反を`E_CONFIG_RECMD_CATEGORIES_MISMATCH`で拒否する。`run`・`reanalyze`の起動時に必ず通る。等号ではなく包含で判定するのは、ノイズ抑制のために`include_categories`を`maps`より狭く運用することが正当な状態であるため（本章「RECmd標準マップセット」）。逆向きの余剰（どのマップも出力しないカテゴリの指定）のみを違反とする
- **V2**は両ファイルを要するため、両方を読み込む経路（`mcp`起動時、および`validate-config`コマンド）で実行し、不一致を`E_CONFIG_CATEGORY_TAGS_MISMATCH`で拒否する
- **V3**は`config/mcp.yaml`単独で完結するため、`load_mcp_config()`のPydantic検証時に実行し、不一致を`E_CONFIG_MCP_INVALID`で拒否する
- **V7**も`config/mcp.yaml`単独で完結するため、V3と同じ経路で実行し、`E_CONFIG_MCP_INVALID`で拒否する。判定は解決規則と同じAND条件で行う。各タグが別々のエンティティに散在していても、すべてを1つのエンティティが持たなければそのintentは0件しか返さないため、タグごとの存在確認では足りない。`required_tags`が空のintentも同じく拒否する。いずれも「綴り違いが0件として静かに返る」設定であり、起動時にしか検出できない
- センチネル値`unknown`はいずれの検証でも比較集合から除外する（`registry_category_tags`に意図的に定義しないため）

`run`は`config/mcp.yaml`を読まないためV2を検証しない。書き込み側の実行を読み出し側の設定不備で止めないためであり、V2の検出は`mcp`起動時と`validate-config`が担う。

「RECmdマップ更新承認フロー」の手順3（MCPクエリ互換性の確認）は`validate-config`の実行結果をもって代える（11章）。

## Capability割り当ての整合性検証

`capabilities.<capability>.artifact_types`は設定側の宣言であり、その型を実際に読めるかどうかはRunner側のクラス属性`supported_artifact_types`（8章）が決める。両者は独立に編集できるため、どのRunnerも受理しない型を`artifact_types`へ書いてもPydantic検証は通る。この状態はタスクを生成し、Runner起動直後に`E_INPUT_UNSUPPORTED_TYPE`で必ず失敗する。成功しうるタスクが1件もないにもかかわらず、利用者には解析失敗として提示される。

| ID  | 検証対象                                                                  | 定義場所                                  | 破れたときの症状                     |
| --- | ------------------------------------------------------------------------- | ----------------------------------------- | ------------------------------------ |
| V4a | `artifact_types`の各値が有効Runnerの`supported_artifact_types`に含まれる  | `config/config.yaml` / Runnerのクラス属性 | 当該型のタスクが1件も生成されない    |
| V4b | 有効Runnerの各々が当該Capabilityの`artifact_types`を少なくとも1つ受理する | `config/config.yaml` / Runnerのクラス属性 | 当該Runnerが一度も選択されずに終わる |

- **V4**は`config/config.yaml`とRunner実装の双方を要するため、両方に到達できる経路（`validate-config`コマンド）で実行し、違反を`E_CONFIG_ARTIFACT_TYPE_UNREACHABLE`で拒否する。V4aとV4bは同一の写像に対する双方向の検査であり、1つの検証項目として報告する
- Runnerがすべて無効なCapability（同梱設定のmftscan 3つと`vol_windows_statistics`。5章「Memory系Capabilityの設定」）はタスクが生成されないため、V4aの判定対象にしない
- 判定はOSを問わない和集合で行う。`file_timeline`のようにOSごとに別Runner・別入力型を持つCapabilityでは、`artifact_types`はOS横断の和集合として正しく、特定のOSで一部の型が読めないことは設定の誤りではない。あるホストのOSに対して読めるRunnerが1つも無い場合は既存の`E_NO_ENABLED_RUNNER`（6章）が担当する。OS別の組み合わせをV4の合否条件にしてはならない。`file_timeline`のWindows側Runnerは`bodyfile`を読まず、Linux側Runnerは`ntfs_metadata_dir`を読まないが、いずれも正しい設定である
- 同じ理由で、実行環境（`run_on`）も判定に用いない。V4は`validate-config`を実行した環境に依存せず同じ結果を返す。ある実行環境で選べるRunnerが1つも無い場合は、実行時に`E_NO_RUNNER_FOR_PLATFORM`（6章）となる
- **V4b**は、Resolverが受理型でもRunnerを絞り込む（6章「Runnerの受理型による絞り込み」）ようになったことで必要になった。当該Capabilityの型を1つも読まないRunnerは選択されないため、実行時には失敗タスクも警告も残さない。設定の検証で捕らえる以外に現れる場所がない
- 判定に用いる受理型の写像はResolverも`run`・`reanalyze`の実行時に必要とするため、全Runner実装のimportはこれらの経路でも発生する。検証の実装を`validate-config`側に置くのは、V2と同じく複数の設定ソースにまたがる判定だからである（レジストリのキー集合だけで判定できるV5とはこの点で異なる）
- `disk_image`はどのCapabilityの`artifact_types`にも列挙しないため（8章「DISK_IMAGEの処理方針」）、`pending_artifact_types`はV4の判定集合に含めない。「認識はするが未実装」は受理可能を意味しない

`artifact_types`を設定に持たずRunner宣言から導出する案（V4自体が不要になる）は別の検討事項として扱う（12章）。

## Runnerレジストリとの整合性検証

`capabilities.<capability>.runners[].class`は完全修飾クラス名の文字列であり、その名前が実行可能かどうかはRunnerレジストリ（`atoami/runners/catalog.py`）が決める。レジストリはRunnerごとに「クラス、必要な`tools.*`キー、所有する生出力パス」を1箇所に持ち、Schedulerはこのレジストリを介してタスクをdispatchする（7章）。未登録の名前を書いてもPydantic検証は通り、resolverはタスクへ展開する。

| ID | 検証対象                                            | 定義場所                                                       | 破れたときの症状                                     |
| -- | --------------------------------------------------- | -------------------------------------------------------------- | ---------------------------------------------------- |
| V5 | `runners[].class`の各値がレジストリに登録済みである | `config/config.yaml` / `atoami/runners/catalog.py` | ケースをロックし整合性検証を終えた後に実行が中断する |

- **V5**はレジストリのキー集合だけで判定できるためRunner実装のimportを要さない。`load_runtime_config()`の実行時に検証し、違反を`E_CONFIG_RUNNER_NOT_IMPLEMENTED`で拒否する。`run`・`reanalyze`・`validate-config`の起動時に必ず通る
- `enabled: false`のrunnerも検証対象とする。`enabled`は「実行しない」の宣言であって「実装が存在しない」の宣言ではなく、`class:`の綴り誤りは有効・無効を問わず設定の誤りである
- 同名のScheduler側fail-fast（7章「設定整合エラー（fail-fast）」）は残す。`load_runtime_config()`を経由せず`CapabilityMappingConfig`を直接構築して`run_case_schedule()`を呼ぶ経路に対する最後の防波堤である
