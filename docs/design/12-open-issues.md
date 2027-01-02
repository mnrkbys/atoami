# 12. 未決定事項

実装時に決定する事項を「課題 / 論点 / 現状 / 再検討条件」で記録する。確定した仕様は各章が正本であり、本章には残さない。

- **`metadata.user_map`によるユーザー相関の適用範囲**
  - 課題: 4.3節で`registry_dir`向けに追加した`user_map`規約（配列、`username`+`folder`/`file`）の適用対象
  - 論点: `lnk_dir`にも同一規約を適用するか。同名ファイルがサブフォルダ分離もリネームもなく並ぶ収集構成は`file`/`folder`のいずれでも一意指定できず対応不可であり、この限界を注記に留めるか登録時に警告を出すか
  - 現状: 解決はMCPクエリ時のみ行い`normalized.sqlite`へは書き込まない。マッチ結果（一致・不一致・競合）の表現方法は`docs/mcp/05-open-issues.md`で扱う

- **`DriveBinaries.csv`/`DriverBinaries.csv`ファイル名互換の解消時期**
  - 課題: 10章「ファイル名の互換性」で両ファイル名を受理する暫定規約を置いている
  - 論点: 修正済みバイナリへの移行完了後に旧名`DriveBinaries.csv`の受理を廃止する条件と時期
  - 現状: 当面は両方を受理する

- **`ProgramEntries.csv`・`ShortCuts.csv`の取り込み要否**
  - 課題: `AmcacheParser`が出力する`ProgramEntries.csv`（インストール済みプログラム一覧）・`ShortCuts.csv`を、Amcacheの別のCapabilityとして取り込むか
  - 現状: 取り込み対象外とする（10章）

- **Watcherの実装優先度**
  - 課題: `add-artifact`は解析を開始しないため（4.3節）、Watcherが提供する「ファイル配置による自動解析開始」は調査者の対話的運用と価値が重なる
  - 現状: 仕様（11.3節）は非対話・自動化経路（KAPE等の生ファイル収集パイプライン、SOAR/オーケストレーションツール）向けとして維持し、実装着手は見合わせる。CLI/API（11.1・11.2節）および3.3節の検証規約に影響はない
  - 再開条件: 具体的な自動化パイプライン要件（収集ツール側の`case.request.yaml`出力形式、共有フォルダ運用の可否、投入元システムの具体像）が固まった段階

- **CLI/APIの未着手機能（batch系・追加系`--dry-run`）**
  - 課題: 11.1節が定義するサブコマンドのうち、batch系4コマンド（`add-host-batch` / `delete-host-batch` / `add-artifact-batch` / `delete-artifact-batch`）、および`add-host` / `add-artifact`の`--dry-run`が未実装
  - 現状: 仕様（11.1・11.2節、4.2節「一括追加の扱い」）は維持し、実装着手は見合わせる。いずれも操作効率と事前確認の改善が目的であり、単体の追加・削除・差し替えで代替できる
  - 依存する仕様: 追加系`--dry-run`は11.2節「dry-runレスポンス要素」と13.2節AID-008（採番予定IDの一貫表示）が前提にしている。batch系は4.2節の項目別成否返却と、11.2節dry-runの`items[]`必須規約が前提にしている
  - 再開条件: batch系は1ケースあたりの登録件数が手作業で扱えない規模になった段階、追加系`--dry-run`は採番予定IDの事前確認が必要になった段階

- **Webの画面でのケースの管理（FastAPI）**
  - 課題: 11.2節のFastAPIは未実装である
  - 現状: 将来、Webの画面でケースを管理するのに使う可能性があるため、設計を残す（ユーザー、2027-01-02）

- **解析・抽出の実行中の`add-host` / `add-artifact`**
  - 課題: `case.yaml`の書き込みはケース定義の書き込みロック（7章）で排他するが、`add-host` / `add-artifact`は実行と直列にするためケース実行ロックも取る。このため`run`（M規模で60分）や`extract`の実行中はアーティファクトを登録できず、`E_STATE_CONFLICT_RUNNING`で拒否される
  - 現状: 許容する。MCPは登録系ツールを公開しないため（`docs/mcp/01-api-overview.md`の非対象）`add-*`を実行するのは調査者本人に限られ、同時実行の圧力が小さい。ケース実行ロックを持たずに`case.yaml`を書くのはダンプの昇格だけとした（ADR-0092）
  - 解消方針（採用する場合）: `add-*`をケース実行ロックの対象から外し、ケース定義の書き込みロックだけを取らせる。`run`は開始時に読んだ`case.yaml`で実行対象を決めるため、実行中に加えたアーティファクトは次の`run`が処理する。`case.yaml`を書く者がロックの内側で読み直して差分だけを適用する構造は、ADR-0092で全ての書く者に入れてある
  - 再検討条件: 長時間実行中のアーティファクト登録待ちが実運用の障害として現れた段階

- **`capabilities.*.artifact_types`の廃止（Runner宣言からの導出）**
  - 課題: 5章の`capabilities.<capability>.artifact_types`は、当該Capabilityの全Runnerが宣言する`supported_artifact_types`（8章）の和集合と、同梱のconfig.yamlではすべてのCapability（200）で一致する。Runnerの追加・削除のたびに人が書き続ける義務が残る。V4（5章「Capability割り当ての整合性検証」）は、各型を有効なRunnerが受理すること（V4a）と、有効な各Runnerが少なくとも1つの型を受理すること（V4b）を`validate-config`で検査するが、和集合との一致は検査しない（型を絞った設定も通る）
  - 解消済み: Resolverが絞ったRunnerの受理型を見なかった欠陥（`(windows, bodyfile)`と`(linux, ntfs_metadata_dir)`で必ず失敗するタスクを生成していた）は解消した。Resolverは受理型の写像を入力データとして受け取り、OSと受理型の双方でRunnerを絞る（6章「Runnerの受理型による絞り込み」）。当該2組み合わせは`E_NO_ENABLED_RUNNER`のskipになった。残る課題は`artifact_types`を設定に持ち続けるかどうかのみである
  - 論点: 上の2つは同一の依存問題であった。受理型の写像は既にResolverへ渡っているため、`artifact_types`を導出値へ置き換える障壁は残りの論点だけになっている
  - 論点: 6章はResolverの入力をconfig.yamlのデータと定め、dispatch tableに関する知識（`E_CONFIG_RUNNER_NOT_IMPLEMENTED`）を**Scheduler側の責務として名指しで分離**している。実装上も`core.scheduler`が`core.resolver`をimportしているため、Resolverから`RUNNER_DISPATCH_TABLE`は引けない（循環）。この制約は受理型を呼び出し側が構築して渡すことで既に解決している（6章）
  - 論点: `class:`値の打ち間違いは、現在は`E_CONFIG_RUNNER_NOT_IMPLEMENTED`となるが、素朴に導出すると受理型が引けずCapabilityが一致せず、**タスク0件で静かに終わる**。導出の構築側で検出する手当てが要る（絞り込みの側では、写像に無いRunner名を「不明」として除外しないことで既に手当てしてある）
  - 論点: config.yamlを単体で読んで「このCapabilityが何を入力に取るか」が答えられなくなる。Runnerクラス側の宣言は継承で共有されているため、`usn_journal`・`ntfs_security_descriptors`のように**config.yamlに現れないクラス**（`_NtfsMetadataRunner`）に答えが載る場合がある
  - 現状: 維持する。`artifact_types`はconfig.yamlに残し、V4が上記の到達可能性を検査する（5章）
  - 解消方針（採用する場合）: `resolve_case_tasks()`へ`Mapping[runner FQCN, frozenset[ArtifactType]]`を引数として渡し、Scheduler側が`RUNNER_DISPATCH_TABLE`から構築する。Resolverはクラスではなくデータを受け取るためimportは軽いまま、`E_CONFIG_RUNNER_NOT_IMPLEMENTED`も構築側（Scheduler責務）に留まり、6章の責務分担を保てる。Resolverは`artifact_types`の代わりに導出値で照合し、Runnerの絞り込みに受理型の条件を加える。導出は`enabled`を問わず全宣言Runnerから行う（`enabled: false`だけを見ると`E_NO_ENABLED_RUNNER`が生成されなくなる）。config.yamlの可読性低下は`validate-config`へ導出写像の出力を追加して補う。写像を渡す部分は実装済みであり、残るのは`artifact_types`を導出値へ置き換える部分だけである。置き換えれば`artifact_types`の記述義務とV4の検証はいずれも不要になる
  - 論点: MCPの`list_capabilities`（`docs/mcp/07-tool-catalog.md`）は実装したが、Capabilityが受理するアーティファクトの型を返さない。config.yamlから`artifact_types`を外すなら、受理型をどこで示すか（`list_capabilities`の応答に加えるなら公開の契約の変更になる）を合わせて決める
  - 再検討条件: config.yamlの`artifact_types`の保守が実際の負担になったとき。`list_capabilities`で受理する型を示す要求が出たとき

- **`$I30`（ディレクトリインデックス）の扱い**
  - 課題: `$I30`のスラック領域はMFTエントリ再利用後も削除済みファイル名を残すため価値が高いが、独立した`$I30`ストリームを解析するにはボリュームイメージ全体が必要であり（`ntfs_parser --indx`はraw imageとボリュームオフセットを要求する）、コピー型ターゲットである`ntfs_metadata_dir`（15.4節）では扱えない
  - 現状: Capabilityを設けない。`$Extend\$ObjId`・`$Extend\$Reparse`は同等の情報が`mft_entries`の`object_id`・`reparse_target`として`$MFT`から得られるため、対象としない（10.6節）
  - 再検討条件: 下記のdfir_ntfs評価を参照。`$MFT`単体から得られる範囲のINDXレコード（レジデントな`$I30`エントリとFILEレコードスラック）は`ntfs_parser --mft`が取得できるため、`$I30`対応の一部はイメージ全体を必要としない

- **`mft_entries`に残るパス未解決レコード**
  - 課題: UsnJrnl Rewind（10.6節）導入後も、`mft_entries`のプレースホルダは実測で13,816行中2,384行（17.3%）しか解消しない。`usn_journal`側が100%解消するのと対照的である
  - 原因: `$MFT`に残る削除済みエントリの親ディレクトリは、`$J`の保持期間より前に削除されていることが多い。ジャーナルは循環バッファであり、`$MFT`の削除済みエントリより保持期間が短い
  - 論点: `$LogFile`にも削除されたディレクトリの名前が残る。`logfile_records`のインデックスエントリの行は子ファイルと親の`(エントリ番号, シーケンス番号)`を持つため（10.6節）、対応表へ合流させることはできる。ただし`$LogFile`の保持期間は`$J`よりさらに短い
  - 現状: 解消できない行は`path_source = unresolved`として記録し、`parent_mft_entry`・`parent_sequence`を手がかりとして残す
  - 再検討条件: `$I30`スラックを取り込む場合。`$LogFile`からの合流は、保持期間が`$J`より短いため解消率をほとんど改善しない見込みである

- **`$J`・`$LogFile`以外に残るUSNレコードのカービング**
  - 課題: `$J`の保持期間を過ぎて消えたUSNレコードは、ボリュームの未割り当て領域や`pagefile.sys`等に残ることがある。`usn_journal`へ出すのは、`$J`から読むレコードと`$LogFile`に残るレコードだけである（10.6節「usn_journal」）
  - 現状: 対象外とする。`ntfs_metadata_dir`はコピー型のターゲット（15.4節）であり、未割り当て領域を持たない
  - 再検討条件: `$J`の保持期間より前の変更履歴を要する調査があり、ボリュームイメージを入力とする手段を用意する段階

- **dfir_ntfsの位置づけ（評価済み・`$MFT`はMFTECmdを維持）**
  - 経緯: [dfir_ntfs](https://github.com/msuhanov/dfir_ntfs) 1.1.20（`ntfs_parser`）をMFTECmd・NTFS Log Trackerの代替として評価した（同一サンプル、`$MFT` 754 MB）。その後、`$LogFile`・`$SDS`・`$J`は自前の読み取りへ移し（ADR-0052・ADR-0061・ADR-0064）、NTFS Log Trackerは廃止した（ADR-0056）。比較が今も判断に関わるのは`$MFT`だけである

    | 観点                 | MFTECmd                                    | dfir_ntfs `ntfs_parser --mft`                                                  |
    | -------------------- | ------------------------------------------ | ------------------------------------------------------------------------------ |
    | 行数と一意性         | 788,693行、10.6節のキーで衝突0             | 1,621,547行、`(参照番号, パス)`で243,417衝突（属性IDを持たず分離不能）         |
    | 付加情報             | timestomp判定・MotW・SecurityId・reparse等 | INDXレコード（230,874）とスラック（109,840）を追加取得。左のフラグ類はなし     |
    | ライセンス           | MIT                                        | **GPL-3.0**                                                                    |

  - 判断: `$MFT`はMFTECmdを維持する。行を一意にできず、MFTECmdの付加情報を失うため
  - 追加Runnerとしての将来性: `--mft`のINDX・スラックのレコードはMFTECmdが持たない情報であり（上の「`$I30`の扱い」）、`_source`を分ければ既存Capabilityへ共存できる（`event_timeline`のHayabusa・evtx_dumpと同型）。採用する場合は次を前提とする
    - GPL-3.0のため、Pythonライブラリとして`import`せず**必ず別プロセスとして起動**する（`pyproject.toml`の`dependencies`へ追加しない）
    - PyPI未公開のため`setup-tools`はGitHubアーカイブ（`https://github.com/msuhanov/dfir_ntfs/archive/<version>.tar.gz`）を取得する。コンソールスクリプトはWindowsで`.exe`ラッパーを持たないため`python <path>/ntfs_parser`形式で起動する

- **extractステージ（15章）の残課題**
  - MFTECmdの二重実行: `mft_entries`と`file_timeline`は同一Runnerが同一入力から生成するため、7章のタスク粒度では同じ`$MFT`に対してMFTECmdが2回実行される。`ntfs_metadata_dir`の導入により同一アーティファクトのCapability数が6へ増えたため、`$MFT`を読むMFTECmd起動は引き続き2回（`mft_entries`・`file_timeline`）となる。既定では許容する
    - 再検討条件: 15.10節の実測で問題化した場合。`raw/`出力のCapability間共有（11章の`raw/`事前削除規約の変更を伴う）、または1実行で複数Capabilityを埋める複合タスクの容認（タスク粒度の例外）を検討する
  - `bodyfile`の表現限界: 将来Linux側に`mft_entries`相当を設ける場合、bodyfile形式（`MD5|name|inode|mode|UID|GID|size|atime|mtime|ctime|crtime`）は削除フラグを`name`内の`(deleted)`文字列でしか表現できず、inode generationも保持できないため、別の中間形式が必要になる

- **extractステージの未実装機能**
  - 課題: 15章と11章が最終仕様として定義する機能のうち、VSS/LVMスナップショット列挙、`--snapshots`、世代間ハードリンク共有、FDE鍵入力（`--ask-key` / `--key-file` / `ATOAMI_FDE_KEY*`）、および5章のextract設定（`partition_selection` / `include_indexes` / `snapshots` / `bodyfile_backend` / `profiles_dir`）は未実装である。`VolumeRef.snapshot`・`encrypted`・`unlocked`とマニフェストの`link_target`は将来契約の型だけが存在する
  - Linuxを解析対象に加えるときは、ext4・XFSの未確保領域の文字列も抽出する（12章「ディスクイメージの未確保領域の文字列の残り」）。スナップショットの列挙を設計するときは、スナップショットのボリュームを未確保領域の文字列の対象にするかも決める
  - 生成型ターゲット（15.4節「ターゲット種別」の`generate`）は`unallocated_strings`だけを実装した。Linuxの`bodyfile`は未実装であり、抽出は`E_EXTRACT_PROFILE_INVALID`で止まる。このため同梱の`config/extract_profiles/linux-default.yaml`は、15.4節の例のうち`browser_dir`のターゲットだけを持つ
  - 現状: 最終仕様は維持するが、現行のWindowsライブボリューム向けコピー型抽出の是正を優先し、実装着手を見合わせる。未実装オプションをCLIが受理したように見せないことと、dry-runで未取得値を実測値として表示しないことを実装上の要件とする
  - 再開条件: スナップショットを含む実イメージ、BitLocker/LUKSで暗号化された実イメージ、または設定による既定値変更を必要とする運用要件を用意し、dissectの対象APIと期待結果を結合テストで固定できる段階。ハードリンク共有はスナップショット列挙の実装と同時に再開する

- **リテラルのパスに一致したファイルの名前の大文字小文字が解析ホストで変わる**
  - 課題: プロファイルのglobを含まない要素（`/Users/{username}/NTUSER.DAT.LOG1`）に一致したNTFSのファイルの`files[].source_path`と出力名が、Linuxではパターンの綴り（`NTUSER.DAT.LOG1`）、Windowsではボリュームの上の綴り（`ntuser.dat.LOG1`）になる。同じイメージの抽出物が解析ホストによって異なる名前を持ち、`source_path`がボリュームの上の名前を表すとは限らない
  - 実例（2026-11-11）: `Lenovo ThinkPad.E01`の既定の抽出をLinux（ext4）とWindowsで比べると、全18,078ファイルの中身は一致し、3ユーザーの`ntuser.dat.LOG1`・`.LOG2`の6ファイルだけ名前の大文字小文字が違った。ハイブ本体（ボリュームの上も`NTUSER.DAT`）は同じだった
  - 影響: RECmd・AmcacheParserは大文字小文字を区別せずにトランザクションログを探す（8章「トランザクションログの名前（RECmd・AmcacheParser）」）ため、解析の結果は変わらない。名前の違いはディレクトリツリーハッシュ（3.3節）を変えるため、同じケースを別のOSで再抽出すると記録と一致しない
  - 原因（未確認）: `ImageSource.iter_files`はdissectのパスの`glob`を使う。globを含まない要素の扱い（ディレクトリを列挙して実際の名前を返すか、パターンの綴りをそのまま連結するか）が解析ホストのOSで異なる可能性がある
  - 論点: 一致したファイルの名前を常にボリュームの上の綴りにそろえるか（`source_path`の意味に合う）、今のままにするか
  - 再検討条件: 別のOSでの再抽出・照合が必要になったとき、または名前の大文字小文字を区別するツールが加わったとき

- **サービスのログの場所と書式を、イメージの中の設定から決める（2026-12-02追加）**
  - 課題: Webサーバ・SSH・メール・Proxy・DNS等のサービスのログは、置き場所・ファイル名・書式を設定で自由に変えられる。Linuxではログが`/var/log`の下に集まるとは限らず（ソースから入れたサービスは`/usr/local`・`/opt`の下に置く等）、バーチャルホストごとにディレクトリを分けることもある。IISもサイトごとに`W3SVC<n>`のディレクトリへ分かれ、置き場所とフィールドを`applicationHost.config`で変えられる。抽出プロファイル（15.4節）の固定のパスでは取りこぼし、広いglobでは関係のないファイルまで拾う。書式（`LogFormat`・`log_format`等）もファイルごとに違いうるため、ファイル名だけでは解析の仕方が決まらない。ローテーションで名前が変わり（`access.log.1`、日付付きの名前）、圧縮される（`.gz`・`.bz2`・`.xz`・`.zst`）こともある
  - 方向: 複数のディレクトリはCapabilityではなく抽出の側で扱い、1つのアーティファクトに集める（今のコピー型でも、`paths`に複数のパターンを並べ、`preserve_paths: true`で元のパスを保てる）。そのうえで次のように分ける
    - 抽出を2段に分ける。1段目でイメージの中のサービスの設定（`Include`の先を含む）を読み、収集の候補（ログのファイルのパスと、ファイルごとの属性: バーチャルホスト、書式の文字列、どの設定のどの行から決めたか）を導く。2段目で、候補のうち実在するファイルをコピーする。今の15.4節では、生成型のターゲット（`generate`）とコピー型の`paths`・`preserve_paths`は同時に指定できない（別の契約である）ため、1段目を生成型の拡張にするか、別の仕組みにするかは、実装するときに決める。属性は`metadata.user_map`と同じ要領でアーティファクトのmetadataに書く
    - 中身の解析はRunnerが書式ごとに行う。圧縮の展開と、どのファイルから出た行か（`source_file`）の記録もRunnerが持つ
    - 自分のファイルを持たず、syslog・journaldへ書くサービス（sshd・Postfix・sudo・cron等）は、サービスごとではなく、振り分け役（rsyslog・syslog-ng・journald）の設定を読めば場所が決まる。個別の設定の読み手が要るのは、自分のファイルに書くサービス（Webサーバ・Proxy・DNSのクエリログ・一部のメール等）である
    - 設定がローカルのファイルを指すとは限らない。journaldは`Storage=volatile`・`none`でディスクに残さないことがあり、nginxは`access_log off`、syslogへの転送、変数を含むパスにできる。このため設定から分かることを次のように区別して記録する。どの設定から決めたかは抽出マニフェストに残す
      - ディスクに残さない設定、外部へ転送する設定: 収集の候補にしない。そう設定されていたことを記録する（イメージに無いことを削除の手がかりと読まないため）
      - 変数を含むパス等、設定だけでは決まらない場所: 既定のglobに戻して候補を探し、警告する
      - 設定を読めない、`Include`の先が無い等で解決できないとき: 同じく既定のglobに戻して警告する
      - ローカルのファイルを指すと確かめられたのに、イメージに無いもの: 警告する（消された可能性があり、それ自体が調査の手がかりになる）
  - 論点: 対応するサービス・実装の範囲と順序（Webサーバとsyslog系を先にする等）。設定の読み手を自前で書くか、既存のパーサ（Augeas等。多くの設定の書式を読めるがCのライブラリで、Windowsで動かすのは難しい）を使うか。手で集めたログを`add-artifact`で登録するときに、ファイルごとの属性をどう渡すか（設定ファイルも一緒に置く、登録時にYAMLで渡す等）
  - 調査（Augeas、2026-12-02）: 1.15.0（2026-09）のリポジトリの`lenses/`に設定の書式の定義（lens）が232個ある。部品（`util`・`rx`・`sep`等）、汎用の書式（`inifile`・`json`・`xml`・`yaml`・`toml`等）、1つのツールの複数の定義（Postfixは7個）を含むため、対応するツール・サービスは200前後で、ほとんどがLinux・UNIXの設定である
    - ログの場所に関係するもので定義があるもの: Web・Proxyの`httpd`（Apache）・`nginx`・`squid`・`thttpd`、振り分け役の`rsyslog`・`syslog`・`logrotate`、SSHの`sshd`、メールのPostfix・`dovecot`・`cyrus_imapd`、DNSの`dnsmasq`・`dns_zone`（ゾーンファイル）、ほかに`vsftpd`・`samba`・`mysql`・`postgresql`等
    - 定義が無いもの: lighttpd・HAProxy・Caddy・IIS、syslog-ng、journald.conf専用の定義（ini形式の汎用の定義で読めるかは未確認）、BINDの`named.conf`、Exim・Sendmail
    - Augeasが行うのは設定ファイルを構文の木にするところまでで、`Include`の先をたどる、`LogFormat`の名前を引く、変数を解く、設定に書かれていないときのサービスの既定値を補う、はこちらで実装する。取り出したファイルの木を`--root`で読ませることはできる。定義の想定に合わない書き方の設定は読めない。Windowsで動くかは確かめていない
  - 利点: サービス・実装の数は多いが、設定の書式はあまり変わらないため、一度作れば保守は新しい実装の追加と展開規則（`Include`・テンプレート等）の修正が主になる。利用者がサービスごとにログの場所を調べて指定する手間が無くなる
  - 再検討条件: Linuxを解析対象に加えるとき、またはWebサーバ等のサービスのログを扱うCapabilityを設けるとき

- **`extract_manifest.json`の肥大と部分読み出し不可**
  - 課題: 単一JSONのため部分読み出しができない。冪等性判定（15.10節）は`source_sha256`・プロファイルsha256・`materialized`・`adhoc_patterns[]`しか必要としないのに全体のパースを強いられる
  - 規模: `files[]`は1エントリ約430 B。現行プロファイル（`config/extract_profiles/windows-default.yaml`）のWindowsライブボリューム1本は数千件＝1〜4 MB。10万件で43 MB・全体パース0.6秒・Pydanticモデル常駐100 MB超、50万件で216 MB・3.2秒・500 MB超となり、`--snapshots`有効時は世代数×パーティション数に比例してこの領域へ入る（15.3節）
  - 課題: パース時間そのものは全抽出ファイルのsha256計算（15.9節）に対して誤差であり、問題は常駐メモリ量である。マージは既存マニフェストを比較基準として保持したまま新レコードを構築するため、ピークは上記の約2倍になる
  - 論点: サマリ（冪等性判定に必要な項目）と`files[]`の分離、`files[]`のSQLite化。肥大するのは`files[]`のみで、サマリ・`volumes[]`・`adhoc_patterns[]`・`warnings[]`はボリューム数に比例する有界な量であり、かつ`prune-extracted`後も残る恒久記録の中核であるため、分割点をここへ置く
  - 論点: 移行する場合に決める規約。`prune-extracted`がルート直下から`extract_manifest.json`以外を全削除するため（15.9節）、2ファイル目を保持対象へ加える必要がある。加えてWAL/ジャーナルのサイドカーを公開前にチェックポイントする扱いと、「読めないマニフェストを黙って無視せず拒否する」判定（15.6節）をSQLiteでどう表現するか（部分的に読めてしまうため`PRAGMA integrity_check`相当が要る）
  - 現状: `files[]`は`extract`の実行時と再抽出時のsha256照合（15.9節）に加え、MCPの`list_evidence_files`が呼ばれるたびに読む（`origin`・`source`を返すため。`docs/mcp/06-evidence-access.md`）。上の規模の見積もり（数千件・1〜4 MB）は小さなサンプルでの実測であり、実際の環境のボリュームではもっと大きくなりうる。応答時間はまだ測っていない
  - 再検討条件: `--snapshots`の実装に着手する段階（後からの移行より安いため同時に行う）、または`list_evidence_files`の応答時間が問題になったとき

- **収集フォルダーからの抽出の残り（15.13節）**
  - 対応していないもの: KAPEの出力（実物で形を確かめていない）、ZIP（展開してから登録する）・VHDX・E01の出力、VSSの世代、ドライブ文字の無いボリュームの`$MFT`等、収集の記録が持つファイルの時刻
  - 現状: Kumadeの展開済みのフォルダーだけを扱う（ADR-0292）
  - 再検討条件: 対応していない形の実物の標本が手に入ったとき

- **Junteiで読む対象の残り（10.13節）**
  - Defenderの検出履歴（`DetectionHistory`）と隔離: 記録の形がログと違うため別のCapabilityになる。標本が無く、値を確かめられないため扱わない
  - PowerShellのトランスクリプト: 保存場所が設定で決まるため抽出プロファイルに入れない。`extract --path "/**/PowerShell_transcript.*.txt"`で`file_collection`に取り出し、テキストとして読む・探す
  - 再検討条件: 実物の標本が手に入ったとき。トランスクリプトを行の形で調べる必要が出たとき

- **OneDriveの読み残しと、確かめていない値（2026-12-29追加）**
  - 現状: 旧形式の`<UserCid>.dat`は読まない（`W_ONEDRIVE_DAT_NOT_READ`）。公開の試料では23.216版（2023年）まで現れ、更新されていない端末ではファイルの一覧がこれだけになる。読むには版ごとに異なるレコードの配置を扱う必要があり、参考の実装は約1,100行ある。このほか、ログの数値・構造体の引数と、`ListSync`のデータベースは読まない
  - `fileStatus`の8以外の値、`SafeDelete.db`の行、仕事用（Business）のアカウントの同期データベースは、試料が無く確かめていない
  - 再検討条件: `.dat`しか無い事案が出たとき、クラウドだけのファイルや削除の記録を含む試料が得られたとき
- **レジストリ以外の永続化の場所**
  - 現状: レジストリの場所は`registry_entries`が持つ（`persistence.reb`は05章）。それ以外の見え方は次のとおり。`$MFT`にレコードが残り読めたファイルは、`mft_entries`で名前と時刻を確かめられる（行が無いことは、ファイルが無かったことを示さない）。中身は、実体を取得できた場合に、`read_evidence_file`でテキストかバイトとして読むか、対応する形式ならアドホックの解析を当てる

    | 場所 | 定型の解析 |
    | --- | --- |
    | スタートアップフォルダーの`.lnk` | `lnk_access` |
    | スタートアップフォルダーの`.lnk`以外（実行ファイル、スクリプト） | 無い。ファイルは`file_collection`に取り出す（15.4節） |
    | WMIのイベント購読 | `wmi_subscriptions` |
    | タスク | TaskCache（レジストリ）とイベントログ。定義のXMLと`.job`（コマンド、引数、トリガー）は`scheduled_tasks`（10.13節） |
    | PowerShellのプロファイル | 無い。`file_collection`に取り出す |
    | Officeのアドイン・テンプレート・XLSTART、Outlookの`VbaProject.OTM` | VBAを持つOfficeのファイルは`office_vba_modules`（10.18節）がVBAを読む。ネイティブの`.wll`・`.xll`は定型の解析が無い（アドインの登録と起動・マクロの設定は`registry_entries`の行になる） |
    | BITSのジョブ（`qmgr.db`） | `bits_jobs`（10.15節）。先頭が上書きされたジョブは読める項目だけになる |
    | Windows Terminalの`settings.json` | 無い。`file_collection`に取り出す |
    | グループポリシーのスクリプトのファイル | 無い。`file_collection`に取り出す（レジストリの登録は行になる） |
    | ブラウザの拡張 | ブラウザの拡張のCapability |
    | DLLの検索順を使って置かれたDLL | 読まない（署名やcapaで個別に確かめる） |

  - 再検討条件: これらの場所を使う検体や事案で、中身の定型の解析が要るとき

- **休止状態の主イメージの残り**
  - 現状: 他に主イメージが無い`hiberfil.sys`はMemProcFSで解析し、Volatilityは飛ばす（3.1.2節、ADR-0228）
  - 確かめた限界（Digital Corpora「2019 Owl」、署名`WAKE`）: PFNデータベースがすべて空に読め、文字列の持ち主は引けない。`net`・`eventlog`・`prefetch`・`amcache`・`tasks`のCSVが0行だった（休止状態ファイルのためか、この試料のためかは分からない。圧縮の展開とシンボルのライブラリを置いた状態でも同じで、`netdns`は0行から1810行になった。ADR-0230）
  - 実物で確かめていないもの: 署名が`HIBR`のファイル、他の版のWindows
  - 残り: Volatilityでの解析（コミュニティ実装のレイヤ、raw への変換）、休止状態の主イメージの文字列の持ち主（仮想から物理への対応を逆に引く等）、他に主イメージがある`memory_dir`の`hiberfil.sys`の解析
  - 再検討条件: 休止状態の端末の調査で、これらが必要になった段階

- **Windows 8・8.1のページファイルの表（Memory系）**
  - 課題: Windows 7〜8.1の表は大域の配列`MmPagingFile[16]`から読む（3.1.2節、8章「ページファイルの表」。ADR-0078）。確かめたのはWindows 7 SP1 x86の標本だけで、Windows 8・8.1（`swapfile.sys`が加わった版）とWindows 7 x64は標本で確かめていない
  - 現状: `MmPagingFile`のシンボルがあれば同じ規則で読む。無ければ表を読めないものとして既定順序で渡し、`W_MEMORY_SWAP_TABLE_UNREADABLE`を記録する
  - 再検討条件: Windows 8・8.1の検証用メモリイメージが手に入った段階

- **`windows.desktops.Desktops`がデスクトップの名前を読めないイメージで失敗する（Memory系、2026-11-17追加）**
  - 課題: Volatility 3 2.28.2の`windows.desktops.Desktops`は、デスクトップの名前を読めないと名前を`None`のまま行として返し、`Desktop`列の型（`str`）の検査で`TypeError`になって終了コード1で終わる。`vol_windows_desktops`は`E_TOOL_EXEC_FAILED`（`retryable`）で失敗するが、同じ入力では再試行しても同じく失敗する。Volatility標準のレンダラでも同じく落ちるため、自前のレンダラ（`typedjsonl`）の欠陥ではない
  - 観察: 公開の標本（DFIR Madness Case 001の`DESKTOP-SDN1RPT.mem`、Windows 10、VMware）で起きた。同じケースの他のMemory系Capabilityは完走した。欠陥は2つで、症状が違う。(1) `symbols/windows/extensions/gui.py`の`tagWINDOWSTATION.desktops()`がループのたびに`rpdeskList`（最初のデスクトップ）を読み直し、`rpdeskNext`へ進まない。各ウィンドウステーションの最初のデスクトップしか返らず、標本では`WinSta0`の`Disconnect`・`Winlogon`が欠け、同じ関数を使う`windows.windows.Windows`の行も欠けた（417行。直すと420行）。(2) 名前を読めないデスクトップの名前が`None`のまま渡り、`Desktop`列の型の検査で`TypeError`になる（上の課題）。標本では名前の無い実在のデスクトップと、走査で見つかった壊れたウィンドウステーションのデスクトップで起きた
  - 現状: 手当てをしない。Runnerは出力をあるがままに扱い、Volatilityの行を補ったり捨てたりしない。上流へPR #2107を出した（2026-11-18。(1)は`rpdeskNext`をたどり、(2)は名前の無いデスクトップを`NotAvailableValue`で出す）
  - 再検討条件: 上流で直った版を取り込むとき（`vol_windows_desktops`と、同じ関数を使う`vol_windows_windows`の再実行と`columns.json`の確認）。調査でデスクトップの一覧が必要になり、上流の修正を待てないとき

- **Volatilityの層が、無効な（遷移の）ページディレクトリの項目を大きいページとして読む（Memory系、2026-11-18追加）**
  - 課題: Volatility 3 2.28.2の`framework/layers/intel.py`の`_translate_entry`は、各段の項目を読んだ後、ハードウェア上で有効か（ビット0）を見ずにビット7で大きいページと判定する。Windowsの層は遷移の項目（ビット11が1、ビット10が0）も有効として扱うが、遷移の項目ではビット5〜9が保護属性なので、ビット7が立つことがある。そのページディレクトリの項目の下の範囲は、無関係な物理メモリとして読まれる。さらに大きいページの中の位置の計算が`_translate`と`mapping`で違い、1ページずつ読むときと、まとめて読むとき（`windows.vadyarascan.VadYaraScan`・`windows.vadregexscan.VadRegExScan`・`windows.vadinfo.VadInfo`の書き出し等）とで違う中身が返る
  - 観察: 公開の標本（DFIR Madness Case 001の`DESKTOP-SDN1RPT.mem`）で、dllhost.exe（PID 2952）のVAD `0x7e8200000`（1 MiB）のページディレクトリの項目が`0x2000230d4880`（ビット0が0、ビット7と11が1）。`VadYaraScan`・`VadRegExScan`が別のプロセスの通信先のバイト列に`0x7e82b1a18`で一致したと報告し、同じ位置を読み直すと`0xff`が並んだ（GUIDE-006の調査役は未確認として報告した）。本来のページテーブルのページ（物理`0x230d4000`）はPTEの形をしておらず、この範囲の中身はイメージから読めない。メモリの走査の一致、書き出した領域の中身、Memory系Capabilityの行の一部が、無関係な物理メモリに由来しうる
  - 現状: 手当てをしない（Runnerは出力をあるがままに扱う）。上流では、同じ欠陥を直すPR #2043（issue #518）が2026-12-03に取り込まれた。2.28.2には入っていないので、次の版を待つ。同じ標本での影響の大きさは、#2043に別の人が報告している
  - 再検討条件: #2043を含む版が出て、それに上げるとき（Memory系の行・アドホックの結果が変わるので、`vol_*`のCapabilityを再解析する）

- **`windows.svcscan.SvcScan`が同じサービスの行を何度も返す（Memory系、2026-11-18追加）**
  - 課題: Volatility 3 2.28.2の`svcscan`は、`serH`のタグが見つかるたびにサービスの一覧をたどり、見たことのある行に当たったら止める（`seen`）。その比べ方が、出力する値の組（タプル）どうしの比較である。値が無いことを表すオブジェクト（`UnreadableValue`・`NotApplicableValue`）は、別に作ったものどうしでは等しくならない。たどり直すたびに新しく作られる値の無い欄（`NotApplicableValue`）を含む行は、すでに出した行と判定されず、別の`serH`からたどるたびに再び出力されることがある（止まるのは、すでに出した行と値の組の全体が一致したときだけである）。`vol_windows_svcscan`の行が膨らみ、件数を数えにくい
  - 観察: 公開の標本（DFIR Madness Case 001の`DESKTOP-SDN1RPT.mem`）で、生の出力は43,221行、異なる行は727だった。異なる行はすべて値の無い欄を含んでいた（同じ行が最大110回）。上流に同じ報告は無い（2026-11-18に確認）
  - 現状: 手当てをしない（Runnerは出力をあるがままに扱い、行を捨てない）。上流へPR #2108を出した（2026-11-18。比べる対象をレコードのアドレスにする。標本で行数が43,221から727になり、直す前の異なる行の集合と直した後の行の集合が一致した）
  - 再検討条件: 上流で直った版を取り込むとき（`vol_windows_svcscan`の再解析）

- **書き出した領域の中の、メモリに無かったページを示す（Memory系、2026-11-18追加）**
  - 課題: `windows.vadinfo.VadInfo`等の書き出しは、メモリにもページファイルにも無いページを黙ってゼロで埋める。書き出したファイルのゼロの範囲が、ページが無かったためか、本当にゼロだったためかを区別できない。GUIDE-006の調査役は、スレッドの開始位置の1ページが全部ゼロだったときに判断に迷った
  - 論点: 区別するには、書き出す範囲のページごとに変換できたかを記録する必要がある。Volatilityの書き出しはそれを出力しない。自前のプラグインで書き出す（`pe_headers.PEHeaders`と同じく）か、書き出した後に同じ範囲のページの変換を別に調べて`list_evidence_files`の`dump`に読めなかったページの範囲を足すか
  - 決定済み（2026-11-27、ユーザー。ADR-0217）: `windows.vadinfo.VadInfo`の書き出しについて、書き出した後に自前のプラグイン`vad_absent.VadAbsent`で同じ領域のマッピングを1度調べ、`list_evidence_files`の`items[].absent_pages`・`absent_ranges`・`present_zero_pages`で、マッピングが読めると示さなかったページと、読めると示されたのに0が書かれたページを分けて返す（`memmap`は0、`pedump`・`dumpfiles`・派生は`null`）。`zero_pages`（ADR-0189）はそのまま残る。実装済み
  - 残る論点: `windows.pedump.PEDump`（再構成した配置）と`windows.dumpfiles.DumpFiles`（ファイルキャッシュのページ）は、ファイルのページがプロセスの層のページと1対1でないため`null`である。ページの対応を定義できるときに加える。`process_strings`の網羅は別（ADR-0212）
  - 再検討条件: `pedump`・`dumpfiles`のページの対応を定義できるとき、無かったページの連なりが64件を超えて困る例が出たとき。MemProcFSでの領域の書き出し（`memprocfs.vad_dump`、ADR-0218）は、同じ読み取りで欠けたページを数える

- **接続とプロセスの紐付け（Memory系、2026-11-19追加）**
  - 課題: `vol_windows_connections`（`netscan`・`netstat`）の行は、所有するプロセス（`pid`・所有者）がnullのものが多く、GUIDE-006のIRの5回の調査で、外部のC2への接続をプロセスに結び付けられなかった
  - 候補: 通信先のアドレス・ポートを、メモリ上の文字列やプロセスの領域（`windows.vadregexscan.VadRegExScan`）と照らして所有者を推定する手順をガイドに足す。接続の行に、同じ接続の別の行（`netscan`と`netstat`）から所有者を補う列の付与（`docs/mcp/05-open-issues.md`の「関連するCapabilityの列の付与（`query_records`の結合）」の候補）
  - 論点: 結び付ける根拠が無い行の所有者を、サーバが推定して付けてよいか（行を判定せずに返す方針との関係）。補う側の行も所有者がnullのとき
  - 現状: 未着手（記録のみ、2026-11-19）。結合の項目は採らない決定のまま（上記の項目の現状）
  - 再検討条件: 上記の結合の項目の再検討条件（同じ組の結合のための連続した呼び出しが繰り返し現れたとき）、または接続の所有者が結論を左右する例が実際の調査で繰り返し出たとき

- **`string_mappings.StringMappings`（旧`process_strings.ProcessStrings`）の所要時間（Memory系、2026-11-19追加、2026-11-24原因調査）**
  - 課題: `string_mappings.StringMappings`（当時の名前は`process_strings.ProcessStrings`）が、`pid`を絞らないと数分から30分かかる（IR03の2 GiBのイメージで約3.5〜6分、IR01の4 GiBのクラッシュダンプで約30分）。報告までに終わらなかった調査が複数あった
  - 原因（2026-11-24、実測）: 固有の計算量ではない。プラグインが、カーネルと全プロセスの層に対して、Volatilityの`layer.mapping()`を仮想アドレス空間の全域で回している。`mapping()`はページごとにPythonで4段のページテーブルをたどり直し（IR03で約4,230万回、うち約3,400万回が不在のページの例外）、カーネル側の共有のテーブルを全プロセスで繰り返したどる。実行時間の99.9%がこの走査で、シンボル・`pslist`・出力は合わせて約1秒。所要時間は`strings`の数にもページファイルの有無にもよらない（1件でも5分37秒、ページファイル無しでも5分40秒）。プロセスの数と割り当てたページの数に比例する。実際に読む必要があるのは、異なるページテーブルのページ10,861枚（約42 MB）だけである。`pid`を渡しても、カーネルの層は常に全域を走査する（1件で12秒）
  - 候補: ページテーブルのページ単位で走査する（依頼の物理ページ番号だけを探し、同じテーブルのページを1回しか読まない）。試作でIR03が348秒から1.5秒、IR01が約30分から16秒になり、出力は行の順序まで一致した。同じ結果にするには、Windowsの有効判定（transitionを含む）・`_maxphyaddr`（45）のマスク・同じエントリだけのテーブルの無効扱い・大ページの扱い・ページファイルを指すエントリを数えないこと、をVolatilityの`_translate`に合わせる
  - 32ビットの層（2026-11-28、実測）: 同じ走査は実装しない（ユーザー）。`mapping()`のままで、Windows 7 SP1 x86（1 GiB、`WindowsIntelPAE`、VMwareのスナップショット）が64秒、Windows Server 2003 RTM（1 GiB、`WindowsIntel`、NISTの標本）が28秒で、最大のメモリは90 MB以下だった（`strings`は20件と7件、Volatilityの起動・`pslist`を含む）。この2標本は、ADR-0202の前の64ビットの全域の走査の計測（IR03の348秒、IR01の約30分）より短い。1分前後のために、2段・3段のページテーブルの規則と`mapping()`との突き合わせのテストを持つ負担には見合わない
  - 現状: 64ビットの層（`WindowsIntel32e`）は、ページテーブルを直接読む形にした（ADR-0202、2026-11-24）。IR03は348秒から約1.4秒、IR01は約30分から8秒になり、出力は変更前と一致した。32ビットの層は`mapping()`で全域を走査する（上の実測）
  - 2026-11-26: 持ち主を引く通常の手段は`memprocfs.string_owner`（PFNデータベース。IR03で開くのに約0.5秒）に移した（ADR-0213）。`string_mappings.StringMappings`は、MemProcFSが`unmapped`にした形式のWindowsのイメージと、ページを張るすべての対応が要る場合のために残す（Windowsのカーネルと`pslist`を前提にするため、Linuxのイメージは今は引けない。Linuxは将来、同じ役割の別の実装が要る）。この項は残る側の所要時間である
  - 再検討条件: 32ビットのイメージで所要時間が問題になったとき

- **`string_mappings.StringMappings`（旧`process_strings.ProcessStrings`）の大ページの見かけの対応（Memory系、2026-11-24追加）**
  - 課題: Volatilityの`mapping()`は、ページテーブルの上位の段（PDPT等）のエントリでPS（ページサイズ）のビットが立ったものを、1 GiB・2 MiBの大ページの対応として返す。その中には、実際の大ページではないエントリ（例: IR03のRuntimeBroker（PID 5408）のPDPTのエントリ`0xefff`）も含まれ、同じ物理ページがそのプロセスの174〜351か所に対応して見える。IR03で4件の文字列を引いた733行の大半がこれである。プラグインは、これを通常の対応と区別せずに`owner`・`virtual_address`の行として出す
  - 論点: 見かけの対応を行として返すか、外すか、区別する列を付けるか。外すなら、本物の大ページ（カーネルの大ページ等）と見分ける規則が要る。どれも行の意味を変える
  - 現状（2026-11-26）: 持ち主を引く通常の手段を`memprocfs.string_owner`に移した（ADR-0213）。PFNデータベースはフレームごとに持ち主を1つだけ返し、IR03の7ページ（上の733行を返したジョブと、1442行を返したジョブの物理ページ）で、見かけの対応に惑わされずに5ページに1つの持ち主（4ページは仮想アドレスを物理アドレスへ戻して確認）、2ページは持ち主なし（Standby）を返した。`string_mappings.StringMappings`は`mapping()`が返すとおりに出す（変えない）
  - 2026-11-26: 行の外し方・読み替えは決めずに、行に`page_size`（その行の仮想アドレスの変換が使ったページの大きさ。4 KiB・2 MiB・1 GiB、32ビットの非PAEは4 MiB）の列を足した（ADR-0213）。大ページとして報告された対応を、読み手が見分けられる。残り: 本物の大ページと見かけの対応を見分ける規則（見かけの対応を外す・印を付ける）は決めていない
  - 再検討条件: `string_mappings.StringMappings`の見かけの対応が、このプラグインを使い続ける調査（MemProcFSが`unmapped`にしたWindowsのイメージ、ページを張るすべての対応が要る場合）の判断を誤らせた例が出たとき、またはその走査を作り直すとき（Linuxは、同じ役割の別の実装を作るときに改めて決める）

- **`windows.vadyarascan.VadYaraScan`にサーバ側の規則を渡せない（2026-11-19追加）**
  - 課題: `yara_x.scan`は`rule_set`でサーバ側の規則の集合を名前で選べる（ADR-0170）が、`windows.vadyarascan.VadYaraScan`は規則を依頼に含める形だけで、`rule_set`を取らない。ADR-0170の範囲はファイルに対する`yara_x.scan`だけである
  - 候補: `VadYaraScan`にも`rule_set`（名前）を取らせ、サーバが規則のファイルを解決して渡す
  - 論点: 規則の形式（Volatilityの`yarascan`はYARAで、YARA-Xの規則と互換か）、規則の集合の版・ダイジェストの記録
  - 現状: 未着手（記録のみ、2026-11-19）
  - 再検討条件: メモリの走査に規則の集合を使う調査が繰り返し必要になったとき

- **`windows.vadyarascan.VadYaraScan`の`max_size`を受け付けない（2026-11-27追加）**
  - 課題: Volatility 3 2.28.2は`max_size`を`YaraScan`のオプションとして宣言するが、どのプラグインも読まない。`vadyarascan`は1 GiBを超えるVADを固定値の確認（`vadyarascan.py`の`sanity_check`）で走査しないため、引数に効果が無い。効かない引数を受け付けると、呼び出し側が上限を変えられたと誤解する
  - 現状: 許可リストから外し、渡すと他の未知の引数と同じく`E_ADHOC_PARAM_INVALID`（`field`は`max_size`）で拒否する。1 GiBを超えるVADを走査しないことは06章に書く
  - 再検討条件: Volatilityが`max_size`を実際に使うようになったとき（上流の課題 https://github.com/volatilityfoundation/volatility3/issues/2114 。`vadyarascan`とLinuxの`vmayarascan`が1 GBを固定している）。そのときは引数として戻す

- **Volatilityの出力をあるがままに返すことの読みにくさ（Memory系、2026-11-19追加）**
  - 課題: 行をVolatilityの出力のまま返す方針（ADR-0066）のため、次のものが読みにくい。接続が複数のオフセットで重複する、`dlllist`の名前が読めないページで文字化けする、`privileges`の属性が読めない
  - 候補: 重複の畳み込み・文字化けの印・属性の名前付けを、行を捨てずに列として足す
  - 論点: 方針（行を捨てず、判定しない）を保ったまま、表示の補助をどこまで足すか。ADR-0048（`Offset(V)`だけが違う行の併合）との関係
  - 現状: 未着手（記録のみ、2026-11-19）。まず、表示の補助が調査で必要かどうかを記録する
  - 再検討条件: 読みにくさのために、調査役が行を誤って読んだ例が繰り返し出たとき

- **メモリから書き出したDLLで、FLOSSの`kinds`の指定が結果を変えなかった（2026-11-19追加）**
  - 観察: GUIDE-006の調査役の報告で、メモリから書き出したDLLに`floss.strings`を当て、`kinds`で抽出の種類を選んでも、結果が変わらなかった。入力のファイルと指定した引数、観測した結果の詳細は、報告以上には確認していない
  - 前提: `floss.strings`は、Volatilityの行とは別の、ファイルを対象にする解析のジョブである。`kinds`は`floss`の`--only`で抽出の種類を指定し、結果の列`kind`とは別のものである（`docs/mcp/06-evidence-access.md`「FLOSS（`floss.strings`）」）
  - 候補: 書き出したファイルで、種類の選択が効かない理由を再現して確かめる。入力のファイルの配置（メモリ上の配置のままか、ファイルの配置か）とPEとして読めるかは、再現のときに確かめる（`floss`の判定の問題か、入力の形か）
  - 現状: 未着手（記録のみ、2026-11-19）
  - 再検討条件: 書き出したファイルへのFLOSSが調査で繰り返し必要になったとき

- **MemProcFSによるメモリイメージの解析（Memory系、2026-11-20追加。2026-11-25に設計した。ADR-0208）**
  - 課題: Memory系はVolatility 3だけで解析している。MemProcFS（ufrisk/MemProcFS）は、Volatility 3に無い機能を持つ。メモリイメージの中のVMwareやWSLの仮想マシンを解析でき、Windows 10以降の圧縮メモリ（64ビットは1607から24H2以降まで、ビルドごとに構造の位置を持つ）を読める。Volatilityで失敗するイメージを、MemProcFSでは解析できる例がある（利用者）。両方で解析すれば、片方の欠陥や対応の無さを補える
  - 観察: IR03（DFIR Madness Case 001のデスクトップ、Windows 10 19041）で、Volatilityが`cmdline`の引数を`Unreadable`とした13のプロセスは、MemProcFS 5.19.4（Linux版、カーネルのシンボルあり・なし）でも読めなかった。両方で読めた2つは同じ値だった。この標本では、MemProcFSで新たに読めた引数はなかった（原因は特定していない）
  - 観察（通信の持ち主）: 同じIR03で、`windows.netscan.NetScan`は115行のうち25行、`windows.netstat.NetStat`は77行のうち16行の`pid`・`owner`を読めなかった（`details.absent`が`Unreadable`）。C2（`203.78.103.109:443`）への2本の接続もそれに含まれ、作成時刻も無かった。MemProcFS 5.19.4（Linux版、カーネルのシンボルあり、同じページファイルを渡した）の通信の表（`vmm.maps.net()`、84行）は、2本のPIDと時刻を返した（TCPのオブジェクトのアドレスはVolatilityの行と一致した）。送信元のポート50972はPID 3316（05:08:44）、50875はPID 8324（03:40:49）である。プロセスの名前はMemProcFSのプロセス（`vmm.process(pid).fullname`。`name`は最大14文字に切られた名前で、8324は`coreupdater.ex`）で、PID 3316は`powershell.exe`、8324は`coreupdater.exe`だった。Volatilityの`pstree`では、3316は05:08:43に作成され、8324は03:40:49に作成され03:43:10（UTC）に終了している。ダンプの時刻は05:10:39（UTC）で、その時点のメモリに、終了済みのプロセス8324に対応するTCPのレコードが`ESTABLISHED`の状態で残っていた（終了の後に通信が続いていたことを示すものではない）。Volatilityで読めず、MemProcFSで読めた例である。調査役が決められなかった接続の持ち主と、`coreupdater.exe`の接続先が、これで分かる。MemProcFSでも11行は`pid`が0だった（うち6行はアドレスもポートも無い）。読めた理由（圧縮メモリか、持ち主の引き方の違いか）は特定していない
  - 決めたこと（ADR-0208）: フォレンジックモードのCSV（5.19.4では38）をCSVごとのCapability（`mpfs_*`、10.12節）とし、専用のvenvの`memprocfs`を別プロセスで動かす（8章「MEMORY_DIRの処理方針（MemProcFS Runner）」）。ライセンスは、本パッケージがAGPL-3.0-or-laterのため組み合わせられる。FindEvilのElastic License 2.0の内蔵規則は`config.yaml`で同意したときだけ使う（5章）。アドホックの`memprocfs.yara`でメモリをYARAで走査する（`docs/mcp/06-evidence-access.md`）。アドホックの`memprocfs.string_owner`で、`search_strings`の文字列の物理ページの持ち主をPFNデータベースから1つ引く（ADR-0213）
  - 残り: 検出した仮想マシンの中の解析（`-vm`は検出だけ）。フォレンジックモードのJSON（`general.json`・`registry.json`）にだけある型（レジストリのキーと値、VAD、ヒープ、証明書、`module-versioninfo`等）は格納しない。Linux aarch64は、リリースに配布物はあるが確かめていないため対象外。WindowsでのMemProcFSの導入と実行（配布物からの導入、`leechcore.dll`の`ctypes`の呼び出し。ADR-0231）は未確認（14章MPF-029）。シンボルはMicrosoftのシンボルサーバから取り、オフラインでは読める値が減る。フォレンジックモードのSQLiteはメモリ上に置く（`-forensic 1`）ため、大きいイメージでの使用量はMPF-020で測ってから見直す
  - 現状: 実装済み（2026-11-26、ADR-0208・ADR-0209）

- **解析（`run`）でのメモリのYARA走査（Memory系、2026-11-25追加）**
  - 課題: Volatility Runner・MemProcFS Runnerはどちらも、解析では外部のYARAの規則（YARA Forge・運用者の規則）による走査をしない（10.1節「対象とするプラグイン」、8章「MEMORY_DIRの処理方針（MemProcFS Runner）」）。外部の規則によるメモリのYARA走査は、調査役がアドホックで頼むとき（`windows.vadyarascan.VadYaraScan`・`memprocfs.yara`）だけである。例外はMemProcFSのFindEvilの内蔵のElastic License 2.0の規則で、利用者が同意すれば解析で走り、一致が`findevil`の`YR_*`と`mpfs_yara`に入る（5章）。Volatilityで外したのは規則という必須の引数があったためで、解析で走らせないと決めたからではない。当時はサーバ側の規則の集まり（ADR-0170）が無く、渡せる規則が無かった
  - 論点: `config.yaml`で規則の集まり（YARA Forge・運用者の規則）を名指ししたとき、解析でも走査するか。走査するなら、MemProcFSは`-forensic-yara-rules`で`yara.csv`を作れ、Volatilityは`windows.vadyarascan.VadYaraScan`（`yara_file`）を解析のCapabilityにすることになる。解析の時間（メモリ全体の走査）、誤検知の量（`forge-full`）、既定の規則の集まりを決める。Volatility側とMemProcFS側を合わせて決める（ユーザー、2026-11-25）
  - 現状: 未着手（記録のみ、2026-11-25）
  - 再検討条件: Volatility・MemProcFSの解析で、アドホックのYARA走査が調査で繰り返し必要になったとき（利用者が判断する）

- **MemProcFSのプロセスごとのCPU時間（`/sys/proc/cpu`、Memory系、2026-11-28追加）**
  - 課題: MemProcFS 5.19で、仮想ファイルシステムに`/sys/proc/cpu`が加わった（リリースノート「process CPU usage, current and total」）。表は`cpu.txt`（PID順）と`cpu-time.txt`（累積の実行時間順）で、プロセスごとにPID・名前・`Kernel(s)`・`User(s)`・`Total(s)`・`CPU%`・`Delta(s)`・スレッド数・状態（`ok`・`exited`）を並べる（上流のwiki「FS_Sys_Cpu」の例の見出し。`cpu-time.txt`の列は書かれていない）。`cpu-usage.txt`（その時点の活動順）はライブの解析でだけ現れ、メモリイメージには無い。マイニングや暗号化のようにCPUを長く使ったプロセスの手がかりになる。今のMemProcFS Runnerはフォレンジックモードの`/forensic/csv/`だけを読み（8章「MEMORY_DIRの処理方針（MemProcFS Runner）」）、setup-toolsが入れたバイナリ（`vmm.so`）の文字列にこの表のCSVの名前は見つからなかったので、格納していない
  - 論点: 格納するなら、driverが`cpu.txt`か`cpu-time.txt`を読み、`mpfs_*`のCapabilityにする（10.12節はCSVごとの宣言なので、CSVでない入力の扱いを決める）。メモリイメージから読む値は`Kernel(s)`・`User(s)`・`Total(s)`（プロセスの累計）で、`CPU%`・`Delta(s)`はライブの対象で更新の間を測る値と見込む（wikiは2つを定義していない。未確認）。Volatilityの`pslist`・`pstree`には同じ値の列が無い
  - 現状: 未着手（記録のみ、2026-11-28）
  - 再検討条件: CPU時間でプロセスを絞りたい調査が出たとき、またはMemProcFSがこの表をフォレンジックモードのCSVに出すようになったとき

- **エミュレーションによるシェルコードとマルウェアの接続先の取り出し（2026-11-20追加）**
  - 課題: エンコードされたペイロードから接続先（IPアドレス・ポート・URL）を取り出す手段が無い。IR03（ir03-guide8）の調査役は、PowerShellに注入されたシェルコードの接続先を、`cyberchef.bake`で一部を読み解いて得た（`203.78.103.109:443`）。一方、msfvenomで作られた`coreupdater.exe`の接続先は取り出せなかった。FLOSSの`decoded`（vivisectのエミュレーション）にも何も出なかった。動かして見るには、WindowsのAPIを再現するエミュレーターが要る
  - 候補: speakeasy（mandiant/speakeasy）。Unicornの上にWindowsのユーザー・カーネルのAPIを再現し、PE（exe・DLL・ドライバー）と生のシェルコード（`--raw --arch x86|x64`）を動かす。APIの呼び出しを引数付きでJSONの報告に書くため、`connect`・`InternetConnectA`等の引数から接続先がそのまま読める。対応はx86・x64、Windowsだけである。MIT（依存するUnicornはGPL-2.0）。Python 3.10以上。v2.1.0（2026-11-19）で、保守は活発（2026-11-20に確認）
  - 他の候補（2026-11-20に確認）: Binary Refinery（BSD 3-Clause。`vstack`等のエミュレーションの裏にUnicorn・speakeasy・Icicleを選べる）、Qiling（GPL-2.0。WindowsとLinux等のOSを再現する。PyPIは2023年の1.4.6のまま）、mwemu（Apache-2.0、Rust。x86・x64・AArch64。Windowsが主で、LinuxのELFとシステムコールにも対応を広げている）、radare2・rizin（LGPL-3.0。手で読む用途。エミュレーション（ESIL）はWindowsのAPIを再現しない）。scdbg（libemu）はx86の32ビットだけで、保守が止まっているため除く
  - 論点: 組み込み方（`capa.scan`・`floss.strings`と同じく、1つのファイルを対象にするアドホックの解析のツールにし、報告のAPIのイベント1件を1行とし、呼び出しの回数も残す形が素直。speakeasyの報告は、直前の3件のどれかとAPI・位置・戻り先・引数・戻り値が同じ呼び出しを、新しいイベントにせず、そのイベントの`calls`を1増やす。残る引数の位置と値は最初の呼び出しのものである）。シェルコードの開始位置（`vadinfo`等で書き出したファイルは領域の先頭から末尾までで、シェルコードは途中から始まりうる。生のシェルコードとして動かすときは開始位置（`--raw-offset`）を指定するか、`carve.range`で開始位置から切り出したファイルを入力にする）。解析の対象以外へのアクセスの制限（speakeasyは、ホストのパスからPEを読むと、既定で同じディレクトリのファイルをすべてゲストへ見せる。`--no-auto-mount`で止めないと、対象外の証拠がゲストから読め、結果に混ざりうる）。止める条件（タイムアウトと命令数の上限）。ライセンス（Unicornに依存するため、本体のプロセスでimportせず、別のvenvの外部ツールとして起動する）。Linuxを解析対象のOSに加えるときは、ELFとLinuxのシステムコールを再現する道具（Qiling・mwemu等）を別に選ぶ必要がある（speakeasyはWindowsだけ）
  - 現状: speakeasyを、ファイルを対象にするアドホックの解析・派生のツール`speakeasy.emulate`として組み込む（利用者、2026-11-24。ADR-0200、`docs/mcp/06-evidence-access.md`「エミュレーション」）。IR03の`coreupdater.exe`と4104のシェルコードのどちらからも、約8秒で`203.78.103.109:443`を得た。残りは、Linuxの標本のエミュレーション（speakeasyはWindowsだけ）と、エミュレーターの中のホストを証拠のホストに似せること（ホスト名・利用者・ファイル）
  - x86・x64以外のコード（2026-11-26追加）: speakeasyはUnicorn（venvでは2.1.4）の上にWindowsのAPIを再現するもので、対応はx86・x64だけである。ARM・ARM64等のシェルコードやバイナリは、動かして接続先を見る手段が無い。命令に直して読むことは、`cyberchef.bake`の`Disassemble ARM`（ARM 32ビット・Thumb・ARM64）でできる（`Disassemble x86`と同じく、ガイド`adhoc`に書いた）。MIPS・PowerPC・RISC-Vは逆アセンブルもできない
    - Unicornだけを組み込んでも足りない。UnicornはCPUの命令だけを実行し（ARM・ARM64・M68K・MIPS・PowerPC・RISC-V・SPARC・S390X・TriCore・x86。GPL-2.0）、OSのサービスやAPIの呼び出しを解釈・記録する機能を持たない（x86-64の`syscall`もフックが無ければ何もせず次の命令へ進む。2.1.4で確認）。呼び出しを観測するには、フックとOSの側の実装が要る。接続先を報告できるのは、speakeasyがその上にOSの層を再現しているためである
    - 候補はOSの層を持つもの: Qiling（Unicornの上。CPUは8086・x86・x86-64・ARM・ARM64・MIPS・RISC-V・PowerPC、OSはWindows・macOS・Linux・Android・BSD・UEFI・DOS・MBR。GPL-2.0以降。READMEはWindowsとARM64を別々に挙げ、ARM64のWindowsに対応するとは書いていない。2026-11-26に確認）、mwemu（上記。AArch64を扱う）。どちらもspeakeasyと同じく、別のvenvの外部ツールとして起動する
    - Linuxの候補の比較（2026-11-26に確認）:
      - Qiling: ELFとシェルコードを動かし、Linuxのシステムコールを再現・記録する。動的リンクのELFには、対象のアーキテクチャのルートファイルシステム（ローダーとライブラリ）を用意する必要があり、導入の負荷が大きい。上流が配る構築済みのものを`setup-tools`で版を固定して取得すれば軽くできる見込み（未確認）
      - mwemu（Apache-2.0。Pythonの`pymwemu`はPyPIに0.11.6まで）: 以下は上流のコミット`bd88c034ab79`（2026-11-25）のソースで確かめたもので、公開されたパッケージ（`pymwemu` 0.11.6等）での挙動は確かめていない。Linuxはx86の32・64ビットとAArch64を扱い、ELFのローダーと、x86_64・AArch64の最小の`libc.so.6`を同梱する（ルートファイルシステムは要らない）。x86_64の`connect`は、宛先のアドレスとポートを記録し、実際には接続せずに成功を返す（32ビットは`socketcall`）。AArch64が扱うシステムコールは37（ファイル・メモリ・プロセス・時刻等）で、`socket`・`connect`を含まず、扱わないものは`ENOSYS`を返す。そのため、ARM64の通信するコードの接続先は、そのコミットでは記録できない。WindowsでもLinuxでも主な対象はWindowsで、Linuxは対応を広げている段階である
      - QEMUのユーザーモード（`qemu-<arch>`。`-strace`でシステムコールを記録できる）は除く。システムコールを再現せずホストで実行するため、`connect`は実際に外へつながり、ファイルの操作もホストに及ぶ
      - Zelos（Linuxのバイナリのエミュレーション）は、保守の状況とライセンスを確かめていない
    - 着手する条件: ARM64のWindows（Snapdragonを積んだ端末等）の証拠を扱うとき、解析対象のOSにLinuxを加えるとき、x86・x64以外のシェルコードに実際の証拠で出会ったとき。ARM64のWindowsでは、候補がそのAPIを再現できるかを、着手時に標本で確かめる
  - 再検討条件: Linuxを解析対象に加えるとき。調査で、エミュレーターの中のホストが証拠のホストと違うために標本が途中で終わる例が繰り返し見えたとき

- **`ccm_recently_used_apps`の実データ未検証**
  - 課題: 10.7節の`CCM_RecentlyUsedApps`正規化は、クラス定義と既存の解析ツールが列挙するフィールド一覧のみを根拠にしており、Configuration Managerクライアントを導入したホストの実リポジトリで検証していない（参照Windows 10イメージはクライアント未導入）
  - 論点:
    - `LastUsedTime`のオフセット部が実データでどう書かれるか（ADR-0011の前提）。常に`+000`でありながらローカル時刻である場合、UTC変換の向きが逆になる
    - `TimeZoneOffset`を独立したプロパティとして持つ実装があるか。持つ場合も現行規約では`details`へ入るため取りこぼしはないが、`LastUsedTime`との整合を見る必要がある
    - インスタンスのキープロパティ構成（`instance_key`がUNIQUEキーとして十分か）
  - 現状: 合成入力によるテストのみで実装を進める。未知の形は`W_WMI_TIMESTAMP_UNPARSED`または`details`側へ落ちる設計としており、取りこぼしても記録は残る
  - 再検討条件: SCCM管理下ホストのCIMリポジトリが入手できた段階

- **LinuxのMemory系Capability**
  - 課題: プラグインカタログ（10.1節）はWindowsのプラグインだけを持つ。`columns.json`は参照イメージでプラグインを実行して作るため、Linuxのメモリイメージとそのカーネルに合うISFが無いと作れない。変換規則・Capabilityの単位と名前・Runnerの処理はOSに依らず、Linuxにもそのまま適用する
  - 現状: Linuxの`memory_dir`には、実行するMemory系Capabilityが無い（resolverが`E_NO_ENABLED_RUNNER`でskipする。6章）
  - 再検討条件: 参照用のLinuxメモリイメージとISFが用意できた段階。カタログへ`os: linux`の項目を加え、`columns.json`を作り直す

- **文字列の抽出の符号化の指定**
  - 課題: `binary_strings`（10.10節）は`ascii`と`utf16le-ascii`だけを抽出する。日本語の環境ではUTF-16LEの日本語・CP932も混じり、調査者は符号化を指定して探したい。`Windows_RAM.mem`（8.73GiB）で`utf16le`（日本語の文字に限定）・`utf8`・`cp932`を加えると、出力は2.74GBから13.9GBに、時間は89秒から6分34秒になり、CP932の1億9,000万行のほぼすべてがx86のコードのノイズ、UTF-8の大半がASCIIと重複した（ADR-0085）
  - 方針（ユーザー了承）: 既定の抽出には加えない。調査者が対象と符号化を指定するアドホックな抽出のジョブとし、結果は期限付きで保持する（ADR-0084と同じ仕組み）。`file_collection`・抽出したファイル・将来の`dumpfiles`の出力も同じジョブの対象とする
  - 論点: ジョブの結果の検索（`search_strings`で引けるようにするか）、符号化とフィルタの指定の形。広い設定の計測中に解析ホストのWSLが2回落ちた件（原因未特定、ADR-0085）の切り分け。符号化を加えるときはTSVを符号化ごとのファイルに分け（後から足す符号化だけを抽出できるように）、`binary_strings`の`runner_version`を上げる（ADR-0153）
  - 現状: 対象外とする。メモリイメージで`search_strings`のリテラルがASCII以外の文字を含むと、TSVでは見つからず`W_EVIDENCE_SEARCH_MEMORY_ASCII_ONLY`を返す。メモリイメージ以外のバイナリは、`search_strings`が検索語をUTF-8・UTF-16LE・CP932のバイト列に直して直接走査するため、抽出を要しない（`docs/mcp/06-evidence-access.md`「`search_strings`」）

- **文字列の索引（SQLite＋FTS5）**
  - 課題: `search_strings`はTSVを検索のたびにripgrepで読む（ADR-0087）。Snapshot38（TSV 3.58GiB）で1回0.2〜1.1秒、32GBのイメージ（TSV 10〜13GB）では1〜4秒の見込みで、解析ホストのディスクの速さとページキャッシュに左右される
  - 候補: 文字列を`normalized.sqlite`の子の行とし、FTS5（trigram）の索引で引く（ADR-0086の形）。Snapshot38で検索は数ms〜数十ms、オフセットの範囲は1ms未満。代わりにストアが約8GB（1行あたり85.5バイト）、書き込みの間に同じ大きさのWAL、書き込みに7分26秒が加わる。WALは、別のファイルに作ってから差し替える形で初回の解析の分を省ける
  - 論点: 完全に切り替えるか、設定で選べるようにするか（ユーザー、2026-10-23）
  - 再検討条件: 検索の待ち時間が実際の調査で問題になった段階

- **ディスクイメージの未確保領域の文字列の残り**
  - 現状: NTFSの未使用のクラスタの文字列（`ascii`・`utf16le-ascii`）は、extractの生成型ターゲット`unallocated_strings`が作り、`search_strings`が読む（15.4節「未確保領域の文字列」、ADR-0156）。プロファイルが一致しないNTFSボリューム（データ専用等）は、プロファイルで`unmatched_volumes: true`にした場合だけ対象になる（ADR-0226）
  - 範囲の決定（2026-12-03、ユーザー）:
    - 扱わない: ファイルスラック（ファイルごとの範囲の計算が要り、区間が大きく増える）、パーティションの外（オフセットがディスク上の位置になり、ボリューム単位の出力に収まらない）、FDEのボリューム（鍵入力が未実装。15.8節）
    - ext4・XFS: 今は扱わず、Linuxを解析対象に加えるときに未確保領域の文字列も抽出する（12章「extractステージの未実装機能」）
    - FAT・exFAT: 扱う（未設計）。USBメモリ・SDカードのイメージで出る。手元のdissectには`dissect.fat`（`fat.py`・`exfat.py`）があるが、未使用のクラスタを求められるかは確かめていない
    - ReFS: 設計に足りる仕様が公開されていれば検討するとしたが、扱わない。Microsoftはディスク上の形式を公開しておらず、資料はリバースエンジニアリングによるもの（Prade・Groß・Dewaldの版3.4の解析（DFRWS EU 2020）、libfsrefs、個人の参照サイトFOREFST）だけである。FOREFSTの`refsanalysis.py`は、Medium・Container・Smallの割り当て表のビットマップを読んで範囲を出す（ライブラリとしての使いやすさ、対応する版、検証の十分さは評価していない）。dissectにもReFSのモジュールは無い。再検討条件: Microsoftが形式を公開したとき、または保守されたライブラリがReFSの割り当て表を読むようになったとき
    - ボリュームシャドウコピー: スナップショットの列挙（12章「extractステージの未実装機能」）を設計するときに、スナップショットのボリュームを対象にするかを決める
  - 一致の前後の生のバイトを読む手段（決定、2026-12-03、ユーザー。未設計）: 抽出の側で、ボリュームのバイト範囲を派生アーティファクト`derived_files`に書き出す（`start_extraction`に範囲の指定を足す）。書き出したファイルは`read_evidence_file`の`hexdump`やファイルを対象にする解析で読める。「イメージを開くのはextractだけ」の境界を保つためである。ケース実行ロックを取らないアドホックの派生のツールにする案は、この境界を広げるため採らない。解析の最中に調べることはほぼ無いというのがユーザーの見込みである（実測は、解析を済ませたケースを渡した通し確認の41回の記録で、`start_extraction`の58件にロックで断られたものが無かったことだけで、解析と調査が重なる頻度は測っていない）。一度に書き出す長さの上限は設計で決める
  - 対象外の機能: `ascii`・`utf16le-ascii`以外の符号化（12章「文字列の抽出の符号化の指定」。TSVは符号化ごとのファイルなので、足す符号化だけを抽出できる）、TSVの索引（12章「文字列の索引」）
  - 再検討条件: 調査でこれらの範囲・機能が必要になったとき。`search_strings`が未確保領域のTSVで期限に頻繁に当たるとき

- **圧縮されたメモリイメージの文字列の残り**
  - 現状: kdump（zlib・LZO）・AVML・ハイバネーションを展開して走査する（8章「圧縮されたメモリイメージの展開」、ADR-0227）。QEMUのsavevm・migrateの出力は対象にしない。圧縮の印が付くのは1バイトの繰り返しのページだけで、他のページはそのままなので、直接の走査で文字列が見える（オフセットはファイル上の位置）
  - 限界: `hiberfil.sys`のデータの無いページはゼロとして読まれ、ゼロのページと区別できず、数も出せない。境目の文字列は実際と違いうる（8章）
  - 実物で確かめたもの: Digital Corpora「2019 Owl」のWindows 10 Proの`hiberfil.sys`（署名は`WAKE`、8.46GB、物理アドレス空間11.8GB。14章BST-034）。読み取りの失敗は無かった。AVML 0.21.0の`--compress`の出力（WSL2、展開後31.4GB）は、展開した中身が基準のLiMEと全バイト一致し、無作為に選んだ文字列1万行の物理アドレスも一致した
  - 実物で確かめていないもの: 署名が`HIBR`の`hiberfil.sys`、データの無いページ・読めないページの返し方、kdumpのLZO、Windowsのゲストのkdump。自作の試料と代用の子プロセスで確かめた
  - 残り: 展開するファイルの文字列の持ち主（今は`unmapped`）、kdumpのsnappy・zstd・分割
- **圧縮メモリのストアの文字列の残り**（ADR-0232）
  - 取れないもの: どのプロセスのページテーブルにも現れないストアのページ（量は未測定）、MemProcFSがVADの一覧を作れないプロセス（試した4試料のうち、CLIENT-02の`explorer.exe`とOwlの休止状態ファイルの`GoogleCrashHan`。CLIENT-02の`explorer.exe`は`vad`・`vad_ex`が失敗し、`pte`の一覧は取れる。MemProcFS 5.19.5）、展開できないページ
  - Windows 11 22000の試料（1つ）はストア行きのページを1つも展開できなかった。ほかのWindows 11の版と、19041以外のWindows 10は試料が無く未確認
  - 持ち主の全件はページの番号ごとに引く。持ち主のプロセスで絞る手段は無い
  - 再検討条件: 実物の試料が手に入った段階、これらの形式の解析や持ち主の逆引きが必要になった段階

- **派生アーティファクトのファイルの文字列を正規表現と範囲で探す（2026-11-17追加）**
  - 課題（ADR-0188の実装前）: `search_strings`は、メモリイメージと未確保領域では抽出済みの文字列（TSV）を探すが、`derived_files`（書き出したメモリの領域・切り出したPE）は「その他のバイナリ」として扱う。そのため`regex: true`では探さず（`W_EVIDENCE_SEARCH_BINARY_SKIPPED`。ADR-0153）、`offset_from`・`offset_to`で範囲の文字列を読むこともできない。調査ガイドの通し確認（GUIDE-006）では、調査役が2回とも書き出した注入領域にURL・IPの正規表現を当てて結果を得られず、リテラルで探し直した。範囲の文字列を読めないため、hexで読んで手で解いてもいる
  - 決定済み・実装済み（2026-11-19、ADR-0188。ユーザー決定のC1〜C5を含む）: `regex: true`のとき、TSVの無いバイナリを、`pattern`をファイルのバイト列に対する正規表現としてそのまま直接走査する（リテラルの直接走査と同じ区切り・検証・範囲・ページング・期限。何も抽出せず保存しない）。方言はテキスト・TSVと同じ（Unicodeを有効のまま）で、UTF-16LEは文字の間に`\x00`を書いて探し、バイトは`(?-u:\xNN)`で書く。項目の`encoding`は一致したバイト列の読み方（`utf16le`か`utf8`）。照合の単位は行（ripgrepの行モード、`--encoding none`）で、区切りは行の境目で終わり、一致は改行をまたがず8MiBまで（区切り・ページ・カーソルによらず結果が同じ）。範囲の文字列は、既存の`offset_from`・`offset_to`に`[ -~]{6,}`等を当てて読む。`W_EVIDENCE_SEARCH_BINARY_SKIPPED`・`skipped_binary`は、未公開のため互換を持たず、コードとキーごと削除する。リテラルの直接走査にも`--encoding none`を付ける（BOMの自動変換で位置がずれる不具合の修正）。通し確認（GUIDE-006）の2回に加え、盲検17回のうち12回で、調査役が書き出したバイナリに正規表現を当てて何も得られなかった
  - 決定済み（2026-11-19、ユーザー。ADR-0188）: 一致の`encoding`は一致したバイト列から`utf16le`・`utf8`と推定する（C1）、UTF-16LEは呼び出し側が`\x00`を書いて探す（C2）、`W_EVIDENCE_SEARCH_BINARY_SKIPPED`・`skipped_binary`は削除する。予約も旧カーソルの扱いも置かない（C3）、方言はテキスト・TSVと同じ（C4）、照合の単位は行で、8MiBを超える行は8MiBごとに切り、一致は改行も切り口もまたがない（C5）
  - 採らなかった案: `derived_files`を登録するとき（ダンプ・切り出しのジョブの終わり）に、メモリイメージと同じくpstringsで文字列を抽出してTSVを置く案。抽出の時間と置き場所（1件が数GBになりうる）を、探すかどうかによらず全件で払い、TSVはASCIIだけで、符号化を足すたびに全件を読み直す。ADR-0153がすべてのバイナリの抽出を採らなかったのと同じ理由である
  - 採らない案: バイナリへの正規表現を、UTF-8だけで黙って受け付ける（ADR-0153でユーザーが、符号化ごとに黙って見落とす形を避けて採らなかった。ここでは見落としを説明と章に書き、UTF-16LEは`\x00`で書ける点が違う）。現状のまま`floss.strings`の結果を`where`の`contains`で絞る（正規表現・範囲の代わりにならない）
  - 現状: 実装済み（ADR-0188）
  - 再検討条件（ADR-0188の前の条件。満たしたので実装した）: 通し確認や実際の調査で、書き出したファイルを正規表現・範囲で探す必要が繰り返し見えたとき

- **派生アーティファクトのファイルに対するアドホックな解析と、メモリからの取り出しの拡張**
  - 課題: ダンプした`derived_files`（特に`pedump`のPE）と、ディスクイメージからアドホックに抽出したファイル（`file_collection`等）に、ハッシュでの比較、Detect It Easy（パッカー・コンパイラの判定）、FLOSS（難読化された文字列の復元）、必要ならIATの修復を行いたい（ユーザー、2026-10-26）
  - 方針（ユーザー）: これらは調査中に対象を選んで行うものであり、Runnerではなくアドホックなジョブとして呼ぶ。ダンプと抽出のどちらのファイルにも同じツールを使える
  - 前提: `pedump`の出力はメモリ上の配置のままで、Volatilityがセクションヘッダーを書き換える（`PointerToRawData`を`VirtualAddress`に）ためPEとして読める。`ImageBase`は読み込まれたアドレスに直り、IATには解決済みのアドレスが入る。`dumpfiles`の`.img`はメモリ上の配置でIATはディスク上のまま、`.dat`はディスクと同じ配置。いずれもメモリに無いページは0で埋まり、ファイル全体のハッシュはディスク上のファイルとまず一致しない
  - 決定済み（2026-11-14、ADR-0164・ADR-0165）: アドホックジョブをツールカタログで一般化し、MCPのツールを`start_adhoc_analysis`（行を保存）・`start_adhoc_derivation`（派生アーティファクトを登録）・`get_adhoc_result`・`list_adhoc_jobs`にした。結果は保持期限で消えず、`delete-adhoc-job`で削除する。依頼の根拠にした行を`basis`として記録する。`run`の結果に外部ツールの版を記録する。同期の`query_registry_adhoc`はジョブへ移さない。現行のカタログはVolatility 3のプラグインだけである
  - 決定済み（2026-11-15、ADR-0167）: ファイルを対象にする解析のジョブ（`artifact_id`と`path`で1つのファイルを指す）と、最初のツール`yara_x.scan`（規則の本文を引数で受け、文字列`include`を含む規則を拒否する）を加えた
  - 決定済み（2026-11-15、ADR-0169）: PEの情報（`yara_x.pe_*`の7つ）、Detect It Easy（`die.scan`・`die.entropy`）、capa（`capa.scan`）、FLOSS（`floss.strings`）を加えた。入れ子の結果は、表ごとに別の`tool`、項目1つを1行とする
  - 決定済み（2026-12-02、ADR-0233）: Richヘッダー（`yara_x.pe_rich_signature`）、データディレクトリ（`yara_x.pe_data_directories`。PEの定数による`name`付き）、署名の証明書と副署名（`yara_x.pe_certificates`・`yara_x.pe_countersignatures`）を加えた。Detect It Easyは、これらの構造から判定したコンパイラ・リンカ・署名の種類を返すが、構造そのもの（Richヘッダーの記録、データディレクトリ、証明書）は返さない（`diec` 4.0.0の`-i`・`-w`・`-d -u -b`で確かめた）。Richヘッダーのバイト列は返さず、`offset`・`length`から読む
  - 決定済み（2026-11-16、ADR-0170）: `yara_x.scan`に、サーバに置いた規則の集まりを名前で選ぶ`rule_set`（YARA Forgeの3パッケージと、運用者が設定した規則）と、ディレクトリ・アーティファクト全体の走査を加えた。行に`path`と`meta`を加えた。使えるツールと`rule_set`の名前は`list_adhoc_tools`で一覧できる（ADR-0171）
  - 残り1: ホスト全体（複数のアーティファクト）を1つのジョブで走査すること（ジョブの入力が1つのアーティファクトであることを前提にした排他・完全性の検証・結果の持ち方を作り直す必要がある）、コンパイルした規則の使い回し、`yara_x.scan`・`evtx_dump.records`・`prefetch.*`（ADR-0185）以外のツールのディレクトリの走査。加えたツールで返していないもの: .NETのモジュールの情報（`yr dump --module dotnet`。役に立つ部分を返すには、モジュール・参照するアセンブリ・クラス・メソッド・リソース・ユーザー文字列の6つ前後の表が要り、ADR-0173で小さくした一覧の応答が長くなるため見送った。.NETの標本の調べで、アセンブリ・クラス・ユーザー文字列が要り、文字列のツールでは得られない例が出たら再検討する。ADR-0233）、capaの一致の根拠の木、capa・FLOSSへの独自の規則・シグネチャの指定、FLOSSの言語の指定。Detect It EasyのLinux版を`setup-tools`が導入する手段も無い（配布がdeb・rpm・AppImageで、debはzstd圧縮、AppImageはコマンドライン版の`diec`を含まない）。対象は`artifact_id`とアーティファクト内の`path`（`docs/mcp/06-evidence-access.md`「アドレッシング規約」）で指し、読むファイルだけの完全性を確かめる（ADR-0041）。ツールと確認済みの事項（2026-11-13〜14）:
    - YARA-X（`yr` 1.23.0、BSD-3-Clause、Linux・Windowsとも単体の実行ファイル、`--output-format ndjson`）。従来のYARAは保守のみで配布物はWindows版だけのため採らない。規則の`include`は絶対パスの任意のファイルを読み、その先頭をエラーの文面に出す。無効にするオプションは無いため、`include`を含む規則は起動前に拒否する（`vadyarascan`の`yara_string`と同じ考え方）。正規表現の扱いが従来より厳しく、古い規則は`--relaxed-re-syntax`を要することがある
    - PEの情報はYARA-Xのモジュールの出力（`yr dump -m pe -m dotnet -o json`）で取る。ヘッダー・セクション・インポート・リソース・Richヘッダー・.NETのモジュール名とクラス数が得られ、pefile・LIEFを足さずに済む。ELFのモジュールもある
    - capa（10.0.0、Apache-2.0、規則も同じ、単体の実行ファイルで規則とシグネチャを内蔵、`-j`）。800KB前後のネイティブのPEで80〜105秒・1.2〜1.3GB、.NETは4秒以下
    - FLOSS（3.2.0、Apache-2.0、単体の実行ファイル、`-j`）。同じ大きさのPEで100〜155秒・2.4〜2.6GB。16MBを超えるファイルは`-L`が要る。.NETでは静的な文字列しか出ない
    - Detect It Easy（`diec` 4.0.0、MIT、`-j`。エントロピーは`-e`で別の出力）。1ファイル10ミリ秒前後。Linuxの配布はdeb・rpm・AppImageで、`diec`はQt5（`libQt5Core`・`libQt5Script`）を要する。判定の規則をQtのスクリプトエンジンで実行するためで、GUIを外してビルドしても依存は残る。OSのQt5（Ubuntuでは`libqt5script5`）を前提とし、無ければ`setup-tools`が`E_SETUP_DIE_NOT_FOUND`・`E_SETUP_DIE_NOT_RUNNABLE`で止める扱いにする（ICUを要するEZ Toolsと同じ。ADR-0028・ADR-0211）
    - capa・FLOSSの出力は1ファイルにつき1つの入れ子のJSON（33〜548KB）で、何を1行にするか（capaは規則1件、FLOSSは文字列1件等）をツールごとに決める
    - 外部のサービスへ問い合わせるもの（VirusTotal等）、総合的な解析ツールとしての逆アセンブラ（Ghidra・IDA Pro・radare2等）、UPXは対象にしない（ユーザー判断。前2つは別のMCPサーバの役割で、UPXは実際のマルウェアでの利用が少ない）。指定した範囲だけの逆アセンブルは別に扱う（本章「短いコード片の逆アセンブルと、命令列のアセンブル」）
  - 残り2: メモリからの取り出しを広げる。7つのメモリイメージ（Windows 7 x86が1つ、Windows 10・11 x64が6つ）での実測（2026-11-13〜14）による:
    - `pedump`でインポートが読めなくなる原因は、IATが解決済みのアドレスになることではなく、インポートの表のページがプロセスのメモリに残っていないことである。`dumpfiles`の`.img`（共有のセクションのキャッシュ）は書き換え前のページを持ち、プロセスが書き換えたページ（IAT等）を持たない。両者は補い合う
    - 67プロセスの実行ファイル本体での結果: `pedump`だけでインポートがすべて読めた49（73%）、`.img`とページ単位で合成すると読めた13（19%）、`pedump`が失敗し`.img`だけ使えた4（6%）、どちらも使えない1。合成が片方より悪くなった例は無い。同じ実行ファイルでもプロセスごとに結果が違い、事前に見分けられない。ページファイルを付けても変わらない（書き換えられていないページはページファイルに書かれない）
    - 合成後のファイルでcapa・FLOSSは`.img`と同じ結果を返した（`spoolsv.exe`でcapa 41規則、`pedump`単独では1規則）
    - ファイルに由来しないモジュールは置かれ方が3通りあり、向く方法が違う。メモリ上の配置に展開されたもの（自分を展開するDLL）は`pedump`で読める。ファイルと同じ配置のまま置かれたもの（バイト列から読み込んだ.NETのアセンブリ）は`pedump`が壊し、領域をそのまま書き出す（`vadinfo`の`--dump`と`--address`）と読める。領域の途中に埋め込まれたもの（起動用のコードの後ろのDLL）は、位置を指定して切り出すと読める。1つのプロセスに3通りが同時にあった例がある
    - 決定済み（2026-11-14、ADR-0166）: ファイルに対応しない領域を含むPEのヘッダーの探索（`pe_headers.PEHeaders`、自前のVolatilityプラグイン）と、領域を指定した書き出し（`windows.vadinfo.VadInfo`の`--dump`）をカタログへ加えた
    - 決定済み（2026-11-26、ADR-0212）: `pe_headers`の結果に、プロセスごとのメモリにあったページの数を示す`coverage`を加える（行の無いプロセスも1件持つ。数えるのはファイルの無い実行可能な領域に限る）。IR03の盲検の実行（Opus high）で、10行しか返らなかった理由を、PEが無いのか、ヘッダーのページがメモリに無いのかで区別できなかったことによる。同じ曖昧さは`process_strings`（読めなかったページの文字列）と`vadinfo`の書き出し（0で埋まるページ、ADR-0189の`zero_pages`が部分的に補う）にもあり、ここでは実装しない。同じ形の`coverage`を足すかは、盲検の実行で調査者がこれらの結果の欠けで迷うかを見て決める
    - 方向（2026-11-26、ユーザー）: 長い目で見て、メモリの解析はMemProcFSへ寄せる。ユーザーの経験では、MemProcFSはVolatilityが解析できないイメージを解析できることが多く、圧縮されたメモリも扱える。ただしVolatilityは捨てない。Volatilityのほうが得やすい情報があるためである。この作業（ADR-0212）の`pe_headers`の`coverage`はVolatilityのままにするが、値の意味と形はエンジンに依らない（メモリにあるページの数）ため、後でMemProcFSで実装しても同じ要約を返せる
      - 自前のプラグイン（`pe_headers`・`process_strings`・`paging_files`）を移すときに要ること: `pe_headers`の列は`vadinfo`（Volatility）の値と等しく定義され、ガイドがそれで結合しているため、移すとその結合が変わる（列の値の一致を保つか、結合の側を直す）。`process_strings`の速さは、ADR-0202の後で1.35秒、32ビットは未解決。`paging_files`はページファイルの番号の付け方（ADR-0077・0078）をMemProcFSで再現できるか
      - 見ておくこと: MemProcFSの安定性（5.19.4は一部のYARAの規則でクラッシュする）とLinuxのホストへの依存（libusb・libcrypto等。ADR-0210）。確かめたAPI（5.19.4）: `vmm.maps.pfn`・`process.maps.pte`・`process.maps.vad`・`process.maps.vad_ex`・`memory.read_scatter`・`FLAG_ZEROPAD_ON_FAIL`
      - 残りの手順: 移す対象の優先（圧縮されたメモリが結論を変えた実際の試料、または32ビットの`process_strings`の速さ）を決める。VolatilityとMemProcFSの値の一致を、IR03で確かめる。ガイドの結合の書き方を、エンジンに依らない形に直す
      - 決定済み（2026-11-27、ADR-0218）: `pe_headers`と領域の書き出しをMemProcFSへ移す第一歩として、`memprocfs.pe_headers`（解析）と`memprocfs.vad_dump`（派生）を加えた。Volatilityの`pe_headers.PEHeaders`・`windows.vadinfo.VadInfo`は名前も動作もそのまま残す。`memprocfs.pe_headers`の列は`protection`をMemProcFSの文字、`vad_type`を新設し、`file`・`private_memory`を持たない（`vol_windows_vadinfo`へ`pid`・`region_start`で結ぶ）。メモリに無いページは`read_scatter`の`f`で、書き出しと同じ処理で数える。IR03のpid 2188・3316・8128のPEヘッダーはMemProcFSが81・57・77（最初の調べの簡易な走査では79・55・76）、Volatilityが4・4・2（共有のプロトタイプのページをMemProcFSが読む）。圧縮されたページの展開はまれ（IR03の標本で0〜16ページ、Snapshot38で0）で、結論を変えた試料は見つかっていない。`vad_ex`の種類`C`が圧縮を指すことはMemProcFSのソースで確かめていない推定である
      - 残り（ADR-0218）: `windows.memmap.Memmap`相当のダンプ（`memprocfs.memmap_dump`）は、必要が出るまで加えない。`pedump`・`dumpfiles`相当はMemProcFSに無い。`memprocfs.vad_dump`が列挙する領域のページ数は、VADが255ページと列挙して256ページ目が読めない例がある（IR03）。未確認のこと: 保護の文字の読み方（`x`は5文字目）は、`PAGE_EXECUTE_*`の領域との照合を数件で確かめただけである
    - 決定済み（2026-11-15、ADR-0168）: ファイルの範囲の切り出し（`carve.range`）を加え、派生のジョブが登録する型を`derived_files`の1つにした（`memory_dump`を改名。派生の連鎖を認め、削除は下流ごと）。`pe_headers`にファイルの配置での大きさ（`file_layout_size`）を加えた
    - 残りの加えるもの: `pedump`と`.img`の合成（合成は依頼で明示し、土台の2つを同じアーティファクトに残し、ページ範囲ごとの出どころをマニフェストに記録し、`list_evidence_files`がファイルの種別を返す。片方しか取れなければ合成物を作らず、取れなかった側を書き出せなかった対象として返す）
    - ~~切り出しの入力の残り: 抽出による派生アーティファクト~~ **決定済み（2026-11-24、ADR-0201）**: 派生のジョブも抽出による派生アーティファクトを入力にできる。解析のジョブと同じく`extract`・`prune-extracted`と排他し、上流の定義が消えれば下流の`derived_files`を消し、定義が残れば残す（`docs/design/07-job-scheduler.md`「入力を消す・置き換える操作」）
    - 切り出しの長さの残り: PE以外の形式（ZIP等）の大きさを教える手段は無い。位置は`yara_x.scan`の`offset`等から取れるが、長さは依頼する側が決める
      - 候補の試し（2026-11-28）: binwalk v3（3.1.0、MIT。署名は、試した3.1.0の`--list`で85種（取り出せるもの57種）、wikiの一覧（2025-07更新、後の版）では111種で、ファームウェアの形式が多く、SQLite・EVTX・レジストリのハイブ・LNK・Prefetch・OLEは一覧に無い）は、署名の一致ごとに`offset`・`size`をJSONで返す。IR03のディスクのZIP 4つを前後に100,000バイトを付けて切り出し、中央ディレクトリから求めた位置と長さと比べた。46,792・70,902・961,291バイトの3つは一致した。27,453,423バイトの1つ（860項目。ある項目のデータの中に別のZIPのバイト列がある）は、既定の走査で内側のZIPの終端の記録までの8,173,856バイトを返した。`--search-all`では、外側のZIP（開始位置100,000）を返さず、内側のZIP（開始位置7,312,565、長さ961,291）を返した。先頭の近くにS-recordの誤検知（約6 MB）が出ており、S-recordだけを除いた走査では外側を既定と同じ8,173,856バイトで返した。正しさは外側の中央ディレクトリの860項目すべてのローカルファイルヘッダーが記録の位置にあることで確かめた
      - binwalkのELF（2026-12-02、3.1.0の`src/signatures/elf.rs`・`src/binwalk.rs`と実物）: `elf`の署名はヘッダーの先頭（クラス・種類・CPU等）を読んで説明文にするだけで、`size`を決めない。大きさの無い一致は、後ろにある確度が中以上の別の一致の位置か、無ければファイルの終わりまでとされる。前後に乱数を付けた11,807,104バイトのELFでは、`size`が後ろの乱数を含む11,907,104バイトになった（後ろにgzipを置いても同じで、gzipの始まりまで）。ELFの中に確度が中以上の一致（埋め込まれたgzip等）があればそこで切れて短くもなるため、どちらの方向にも誤りうる。`carve.range`の長さには使えない
      - 論点: binwalkの`size`は、入れ子のZIPのように短く切れても気づけない形で誤るため、そのまま`carve.range`の長さには使えない。足すなら`size`を「binwalkの判断した長さ」として返し、正しさを保証しないと説明に書く。主な形式（ZIP等）は、外側の構造が合うか（中央ディレクトリと各項目のヘッダー）を自前で確かめる案もある
      - 候補の調べ（2026-12-02、ソースを読んだだけで実行していない）: bulk_extractor（2.2.1-dev、`e8638394`。GPL-3.0-or-later。NPS時代の元のコードはパブリックドメイン、`scan_elf.cpp`はLGPL-2.1）。入力はEWF・raw（分割を含む）・ディレクトリ（`-R`）のパスだけで、標準入力は読めない。EWF・rawは位置を指定して既定で16 MiBの単位と余白4 MiBずつ読み、`-Y <start>[-end]`で走査の始めと終わりを指定できるが、終わりは単位の先頭と比べるだけで単位を切り詰めないため、厳密なバイトの範囲にはならない。ディレクトリでは各ファイルを丸ごと読む。切り出す（`carve`を呼ぶ）スキャナは15で、長さを構造や終端の印から決めるものに、SQLite（ページの大きさ×ページ数）・JPEG・EVTX・PE（セクションと署名の末尾のうち最も遠いところ）・KML・vCard等がある。RARは、ヘッダーを暗号化したアーカイブだけを推定した長さで切り出し、それ以外は展開した項目を切り出す。ZIPもアーカイブを切り出さず、deflateの項目を展開したもの（展開の上限は既定で256 MiB、設定で変えられる）を切り出す。どちらもアーカイブの長さは得られず、入れ子のZIPの外側の長さという上の論点は解けない。ELFは切り出さず、ヘッダーの解析結果を特徴として記録するだけである。単位をまたぐものの切り出しは確かめていない
      - 方向（2026-12-02、ユーザー。設計には入っていない）: 調べたツール（binwalk・bulk_extractor）はどちらも形式ごとの長さの決め方が中途半端なため、埋め込まれたファイルの位置と長さを構造から決めるツールを自前で作る。AtoAmiとは別のプロジェクトとし、Rustで書く。最初はZIP・PE・ELFの3つを扱い、SQLite・EVTX・OLE・JPEG・PNG・gzipを拡張の候補とする。ZIPのヘッダーの探索もこのツールに任せ、AtoAmiには作らない（2026-12-17、ユーザー）
      - 設計のときに検討する案（leaderの案で、決めていない）: 構造の整合を確かめられたときだけ長さを返し、どう確かめたかを結果に添える（次の一致やファイルの終わりまでとする推定はしない）。ZIPは中央ディレクトリの全項目のヘッダーが記録の位置にあることで外側の長さを確かめる。入力はファイルのパスに加えて範囲の指定と標準入力も読む。LinuxとWindowsに単体の実行ファイルで配り、AtoAmiには`setup-tools`で版とSHA-256を固定して導入し、JSONの出力を行にするアドホックの解析のツールとして組み込む。どれを切り出すかは調査役が選び、`carve.range`へ自動で連鎖させない
      - 再検討条件（設計の着手）: PE以外の埋め込まれたファイルの長さが分からず、調査役が切り出しに迷う例が通し確認で出たとき
  - 残り3（2026-11-16追加）: メモリに残っているファイル・ハイブを、その形式の読み手でその場で読む。メモリイメージだけを渡した通し確認（ADR-0173「Context」）で、終了済みのプロセス（`mshta.exe`・`cmd.exe`）の引数と、HKCUの`Run`の値を、正規化レコードから得られなかった
    - 実装済み（2026-11-18、ADR-0185。決定済み）: EVTXは`evtx_dump.records`（1レコード1行）、Prefetchは自前のパーサの`prefetch.*`の5つの表、レジストリは`windows.registry.printkey.PrintKey`（`key`・`offset`・`recurse`）をカタログへ加える。書き出したファイルは、メモリに無いページが0で埋まる。実測（2026-11-18）では、0で埋めたページでどちらの読み手もクラッシュせず、値を作らない。ただし`evtx_dump`は、先頭のページが0なら何も返さず（終了コード1）、途中のページ・チャンクが0なら終了コード0で黙ってレコードを落とす（9,729件→ページ1つで9,681件、64KiBのチャンク1つで9,649件）。自前のPrefetchのパーサは、MAMのヘッダーか圧縮されたページが0なら`PrefetchReadError`、末尾が0なら読めた範囲の結果と`incomplete`・`errors`を返す。これを受けて、EVTXは、`evtx_dump`が読む物理的な位置のチャンクの署名と、レコード番号の範囲・隙間で欠けを数えて`coverage`に返し、Prefetchは`status`・`incomplete_fields`・`errors`・`zero_pages`を5つのすべてのツールの`coverage`に返す（`docs/mcp/06-evidence-access.md`「結果の網羅性」「Prefetch」）
    - 決定済み（2026-11-18、ユーザー。ADR-0185）: `evtx_dump.records`と`prefetch.*`は、1つのファイルのほか、ディレクトリ・アーティファクト全体も1つのジョブで読む（`yara_x.scan`の「ディレクトリの走査」と同じ。ファイルは名前で選び、すべての行に`source_file`を付け、網羅性はファイルごとに`coverage.files[]`で返す）
    - 決定済み（2026-11-18、ユーザー。ADR-0185）: EVTXの`EventData`・`UserData`はJSON文字列の列で1レコード1行、欠けの報告はレコード番号の連続まで、ヘッダーが読めないEVTXは`E_ADHOC_INPUT_UNPARSEABLE`、Prefetchは5つのツール、読めないPrefetchは`coverage.status: unreadable`で完了、`PrintKey`の`recurse`は`key`か`offset`が要る、`prefetch.header`は展開後の全バイトが0のページの数`zero_pages`を観測値として返す
    - LNK・Jump List等のEZ Toolsで読む形式は、Linuxで.NETを要する等の条件があるため後に回す
    - Volatility 3のWindowsのプラグイン（2.28.2、105個）で、解析パイプラインのカタログにもアドホックのカタログにも無いのは、標本待ちの`windows.crashinfo.Crashinfo`（本章）と、古い名前の別名・自前のプラグインで置き換えた`windows.strings.Strings`だけである（2026-11-16）。MFTの3つ（`windows.mftscan.*`）は所要時間のため`config/config.yaml`で無効にして出荷し、アドホックでは実行できる
  - 行わないと決めたもの:
    - ディスク上のファイルとメモリのダンプの合成。同じホストのディスクイメージにファイルがあれば、取り出してそのまま解析する方が完全であり、既存のアドホックな抽出で足りる。メモリからの取り出しが要るのは、ディスクイメージが無い・ファイルがディスクに無い（自己削除、ファイルを介さない読み込み）・版が違う・プロセスが書き換えた内容を見たい場合である
    - 派生したファイルの型を判定して解析を自動で連鎖させること。ダンプするのは調査で疑わしいと分かったものだけであり（ADR-0092）、次の一手は調査者が選ぶ
  - 未決:
    - **ディスク上のファイルとメモリのダンプの比較（2026-11-14追加）。** 両者を突き合わせ、コードの違うページを報告すれば、実行中に書き換えられた箇所（フック、正規のプロセスの中身の入れ替え）を見つけられる。IATを元の値へ戻し再配置を巻き戻すと、`.text`と`.rdata`はディスク上の状態と1バイトも違わなくなることを確かめた（`SlingshotDLL.dll`、84ページ中の食い違いが16から4へ。残りはヘッダーの31バイトと`.data`の3ページ）。したがって、それでも残る差は意味のある差である。決めること: 同じホストのディスクイメージのファイルとの対応の取り方（版の一致の確かめ方）、結果の形（ページ単位か範囲か）、`.data`の扱い
    - IATをディスク上の値へ戻す処理。インポートの表の控え（`OriginalFirstThunk`）をIATへ写せば戻せる。capa・FLOSS・YARA-X・Detect It Easyは控えの側から関数名を読むため、戻しても結果は変わらなかった。要るのは上の比較と、セクション単位のハッシュでの照合である
    - インポートの表の再構築。表が消されている・最初から無いPEで、IATの実アドレスを同じプロセスのDLLのエクスポートと照らして関数名へ戻し、表を組み直す（Volatilityの`pe_symbols`の仕組み。生きたプロセスを前提とするScylla・ImpREC・pe-sieveは使えない）。エクスポートのページがメモリに無ければ戻せない関数が残る。7つのイメージで、これを要する標本には当たっていない。対応表（アドレスからDLL名・関数名）を行として返すだけの形を先に作る案がある
    - ジョブの結果と正規化レコードの横断検索。読み取り側の土台（ストアごとの問い合わせの併合、列の宣言から問い合わせの設定を導く規則、型の変換規則の共有）はある。足りないのは、同じツール・同じ入力・違う引数の結果を区別するストアの鍵、ツール名とCapability名の名前空間、共通カラムである。ツールの宣言に出力の列を任意で書けるようにし、宣言のあるツールの結果だけを検索の対象に入れる案がある
    - 正規化レコードの行を`basis`にすること。再解析で行が入れ替わるため、行を指す安定した番号が要る
    - ケースを横断するハッシュの比較（imphashの同じダンプ、同じハッシュのファイルが他のホストにあるか）。ファイル全体のSHA-256は整合性表（3.3節）に永続しているので、これをMCPから引けるようにするか、上の横断検索に含めるか
  - 現状: ジョブの一般化と結果の保持は決定済み。残り1は未着手。残り2は一部を実装した（ADR-0166・ADR-0168・ADR-0212・ADR-0218。残りは`pedump`と`.img`の合成と、PE以外の形式の長さ）。残り3は実装済み（ADR-0185。LNK・Jump List等は後に回す）

- **メモリのDNSクライアントのキャッシュを読む（Memory系、2026-11-17追加）**
  - 課題: メモリイメージだけの通し確認（GUIDE-006）で、調査役は`vol_windows_connections`の外部のIP（注入されたプロセスの接続）と、注入されたDLLの設定から復元したC2のドメインを結びつけられず、C2のIPを確定できなかった。名前とIPの対応は、DNSクライアントのキャッシュ（`ipconfig /displaydns`で見える内容）にある。このキャッシュはDNS Clientサービス（`dnsrslvr.dll`）を動かす`svchost.exe`のメモリにあるが、Volatility 3（2.28.2）に読むプラグインは無い。Volatility 2向けの第三者のプラグイン（mnemonic-no/dnscache）はあるが、2017年から更新されていない
  - 候補: 自前のVolatility 3のプラグイン（ADR-0166の`pe_headers.PEHeaders`と同じ置き方）で、キャッシュの記録1件（名前・記録の型・値・TTL等）を1行として返す
  - 論点: キャッシュの構造は公開の仕様が無く、Windowsの版ごとに違いうる。`dnsrslvr.dll`のシンボルを使えるか、構造を探索で見つけるか。手元のメモリイメージ（Windows 7 x86、Windows 10・11 x64）で版ごとに確かめる必要がある。解析パイプラインのCapabilityにするか、アドホックのツールにするか
  - 現状: 未着手（ユーザー判断で記録のみ）。それまでは、ドメイン名を`search_strings`や`windows.vadregexscan.VadRegExScan`（DNS Clientサービスの`svchost.exe`の`pid`）で探し、前後の文字列を読む
  - 再検討条件: ディスクの調査ガイドとメモリに残っているファイルを読む候補（本章「派生アーティファクトのファイルに対するアドホックな解析と、メモリからの取り出しの拡張」の残り3）の後、または通し確認や実際の調査で名前とIPの対応が繰り返し必要になったとき

- **短いコード片の逆アセンブルと、命令列のアセンブル（2026-11-17追加）**
  - 課題: 調査の途中で見つかった不審なPE・ELFの一部や、シェルコードの短い範囲を逆アセンブルしたい。GUIDE-006では、調査役が書き出した領域の機械語を`read_evidence_file`のhexから自分で読み、キーボードのフックの設定を確かめた。逆に、命令列をバイト列にして`search_strings`・YARAで探す使い方もある（頻度は高くない）
  - 範囲（ユーザー判断）: Ghidra・IDA Proのようなマルウェア解析の総合的なツールは、それぞれのMCPサーバの役割で対象外のまま（本章「派生アーティファクトのファイルに対するアドホックな解析と、メモリからの取り出しの拡張」）。ここで扱うのは、指定した範囲の命令の変換だけである
  - 候補: 逆アセンブルはCapstone（BSD-3-Clause。x86・x64・ARM等）。入力はファイルを対象にする解析と同じく`artifact_id`と`path`で1つのファイルを指し、`carve.range`と同じ`offset`・`length`で範囲を選び、命令1つを1行とする。アセンブルはKeystoneが知られているが、最後のリリース（0.9.2）が2020年で保守が止まっており、ライセンスと配布物も確かめる必要がある
  - 論点: アーキテクチャ・モード・基点のアドレスの指定（PEならヘッダーから決められるか）、1回に変換する長さの上限。アセンブルは証拠を読まず、入力は依頼の文字列だけなので、ジョブにするか同期のツールにするか
  - 現状: 逆アセンブルは`cyberchef.bake`の`Disassemble x86`・`Disassemble ARM`で行い、Capstoneは入れない（ユーザー判断、2026-11-29）。範囲は`args.offset`・`args.length`で選ぶ（ガイド`adhoc`）。x86・x64の8つの短いコード片（621バイト以下）で、16進だけを渡す場合と逆アセンブルの結果を渡す場合を、Opus 5.5・GPT-6.2 Solに各3回ずつ問うて比べた。逆アセンブルの結果を渡した回では、採点した値に誤答は無かった（Opusは、手で計算するハッシュの値を6回中1回書かなかった）。16進だけを渡した回では、そのハッシュの値の誤答がOpusで6回中2回、Solで6回中1回あり、ほかにOpusが2回、答えを断った。`Disassemble x86`は新しい命令（`endbr64`等）を知らず、命令の開始位置がobjdumpと合わない箇所がある。比べた8つのコード片では、objdumpの開始位置410のうち11（約2.7%）がCyberChef側に無く、そのうち8件は4〜6バイトで開始位置が再び一致した（残る3件はコード片の末尾）。x64の1.67 MBのコードでは、objdumpの開始位置392,406のうち420（約0.1%）がCyberChef側に無く、再び一致するまで最長37バイト（420件中290件は8バイト以内）だった。Bit modeを誤っても誤りとは示さない。アセンブルは未着手（記録のみ）
  - 再検討条件: 通し確認や実際の調査で、`Disassemble x86`の知らない命令、またはx86・x64・ARM以外のアーキテクチャのコードを読む必要が繰り返し出たとき。アセンブルは、命令列をバイト列にして探す必要が繰り返し出たとき

- **アーカイブの展開ツールの残り（2026-11-29追加）**
  - 課題: `sevenzip.list`・`sevenzip.extract`（`docs/mcp/06-evidence-access.md`「7-Zip」、ADR-0224）は次を扱わない。分割したアーカイブ（`.7z.001`・`.part1.rar`・`.z01`等。1つのファイルを対象にするジョブで、残りの分割を完全性を検証して読む形が無い）。UTF-8でない名前の文字コードの自動判定（呼び出し側が`name_encoding`で指定する）。Windowsでは、`path_hex`と`name_encoding`はtarに効き、ZIPは`name_encoding`だけが効く。ほかの形式の名前の制限は06章「名前の文字コード」
  - 候補: 分割は、同じディレクトリの分割をまとめて検証して`sevenzip-input/`に置く
  - 再検討条件: 実際の調査で分割したアーカイブを読む必要が出たとき

- **アドホックジョブのホスト全体の同時実行数（2026-11-19追加）**
  - 課題: Volatilityのジョブ（`mcp.adhoc.memory.max_concurrent`、既定2）とファイルを対象にするジョブ（`mcp.adhoc.files.max_concurrent`、既定4。2026-11-18の通し確認の時点では2）は別々に数えるため、1 GBを超えるジョブ（`VadRegExScan`・FLOSS・capa等）とメモリイメージの検証が同じホストで重なりうる。2026-11-18のIR01の通し確認（15.9 GBのWSL2）では、約10 GBを使った時点で証拠の検証の読み込みが`ENOMEM`になった（ADR-0186で`E_RESOURCE_EXHAUSTED`として返すようにした）
  - 候補: 両方を合わせたホスト全体の上限、またはジョブの種類ごとのメモリの見積もりによる受理の判断
  - 論点: ケースをまたぐ数え方、待たせるか拒否するか
  - 現状: 未着手（記録のみ）
  - 再検討条件: `E_RESOURCE_EXHAUSTED`が通し確認や実際の調査で繰り返し出たとき

- **アドホックジョブのディレクトリの配置と一覧の速さ（2026-11-24追加）**
  - 課題: ジョブのディレクトリはケースの直下の`adhoc/<operation_id>/`にあり、ホストで分けていない（9章「`adhoc/`」、ADR-0084）。分けない理由は決定として記録されていない。ジョブは`case_id`と`operation_id`だけで引かれ（`get_operation_status`・`get_adhoc_result`・`cancel_analysis`）、受付の排他（`adhoc/accept.lock`）と同時実行数はケースの単位であり、ホストは`job.json`の`host_id`が持つ。一方、解析結果・`extracted/`・`dumped/`は`<host_id>/`の下にあり、配置が揃っていない。`delete-host`は、そのホストのジョブを探すために`adhoc/`の下のすべての`job.json`を読む
  - 一覧の費用: `list_adhoc_jobs`は、ページごとにケースのすべてのジョブのディレクトリを列挙し、すべての`job.json`を読んで絞り込み・並べ替えをしてから、先頭から状態を導いて`limit`件を返す（`atoami/mcp/adhoc_result.py`の`_list_adhoc_jobs`）。1ページの費用は、全件の読み取りに加えて候補を並べ替えるため、少なくともケースのジョブの総数に比例し、`host_id`で絞っても変わらない。ページングは今もキーセット（`accepted_at`・`operation_id`）であり、カーソルは位置を持つが、毎回全件を読んでから位置を当てる。小さい`job.json`を1つ読むのはページキャッシュに乗っていれば数十µsで、数千〜数万のジョブでは1ページに0.数秒〜1秒程度、キャッシュに乗っていなければその数倍になる見込みである（測っていない）。2026-11の通し確認では1ケースのジョブは十数〜百件程度で、問題になっていない
  - 候補: (a) 索引。受理時にジョブの`operation_id`・ホスト・アーティファクト・受理の時刻・ツールを表に書き（`operations_log.sqlite`の受理・終了の記録を使えるかを先に確かめる）、今のキーセットを永続の索引で引いて、全件の読み取りと並べ替えを避ける。索引で処理できる条件（ホスト・アーティファクト・ツール・受理の時刻）だけなら、1ページの費用は返す件数に近づき、`job.json`は返すページの分だけ読む。`operation_id`から引く処理は今のまま速い。ただし`state`での絞り込みは、候補ごとにロックと記録から状態を導く（`job_state_and_error`）ため、次の1件が見つかるまで多数の候補を読みうる。この場合の費用は確定していない(b) ホストで分ける（`<host_id>/adhoc/<operation_id>/`）。ホストで絞った一覧はそのホストのジョブの数に比例するが、絞らない一覧は変わらず、`operation_id`から引く処理はホストを探すぶん遅くなる。速さより、ケースのディレクトリの見通しと`delete-host`の扱いやすさのための変更である。`accept.lock`はケースに1つのまま残す
  - 論点: 索引で処理できる条件と、動的に導く状態（`state`）の照合をどう組み合わせるか（終了の記録を索引に持てば終わった状態は索引で引けるが、実行中・開始待ちはロックを見る必要がある）。索引と`job.json`の食い違いをどちらが正本として解くか。(b)を採る場合の、`operation_id`からホストを引く方法（ホストのディレクトリを順に探すか、索引を引くか）。既存のケースのジョブの移し方（リリース前のため移行の層は作らない前提）
  - 現状: 未着手（記録のみ。利用者、2026-11-24）
  - 再検討条件: 1つのケースのジョブが数千を超える、または`list_adhoc_jobs`の待ち時間が調査で問題になったとき。ホストの数が多いケースを扱うとき

- **`windows.crashinfo.Crashinfo`の検証**
  - 課題: Windowsのクラッシュダンプ（`DumpType`が`0x1`のフルダンプか`0x5`のビットマップダンプ）のヘッダを読むプラグインであり、参照イメージ（VMwareの`.vmem`）では動かない。`columns.json`を作れないため、カタログの対象外である。クラッシュダンプは`memory_dir`の主イメージとして登録できる（`.dmp`。3.1.2節）
  - サンプルの作り方: 使い捨てのWindows VMで、`samples/windows/crash_dump/make_crash_dump.ps1`（リポジトリ外）を管理者で実行する
    1. `-Configure`で完全メモリダンプ（`-DumpKind Kernel`でカーネルメモリダンプ）を`%SystemRoot%\MEMORY.DMP`へ書く設定にし、システムドライブのページファイルを物理メモリ＋257MB以上に固定し、右Ctrl＋Scroll Lock 2回でのクラッシュを有効にする。再起動する
    2. Sysinternalsの`notmyfault64.exe /accepteula /crash`か、右Ctrl＋Scroll Lock 2回でクラッシュさせる
    3. 再起動後に`-Collect -Destination <memory_dir>`で`MEMORY.DMP`を`memory_dir`へ写す。ヘッダの署名（`PAGEDU64`）・`DumpType`・SHA-256を`memory_dir`の隣の`crash_dump_info.json`へ書く
    4. VMはスナップショットへ戻す（クラッシュ設定とページファイルを変えるため）
  - 再検討条件: サンプルが用意できた段階。`windows.crashinfo.Crashinfo`をカタログへ加えて`columns.json`を作り直し、同じダンプで他のCapabilityも完走するかを確かめる

- **参照専用アーティファクトの整合性表**
  - 課題: Runnerが割り当てられない`file_collection`は`run`・`reanalyze`の検証対象にならない。整合性表（3.3節）を書く契機は`add-artifact`・`replace-artifact`・`extract`・`run`/`reanalyze`の検証に限るため、表が導入される前に登録した旧ケースの`file_collection`は表を持たず、MCPの読み出しは毎回アーティファクト全体を検証する（遅いが正しい）
  - 論点: 表を作る契機を足すか（`run`の前処理で解析対象外の全ディレクトリ型も検証すると`run`が全証拠の全ハッシュになる。専用コマンドはユーザー決定で採らない）。`replace-artifact`は登録ミス修正用の破壊的操作で、表作りの手段にはしない
  - 現状: 旧ケースの参照専用アーティファクトは全体検証が続く。導入後に`add-artifact`で登録したものは表を持つ
  - 再検討条件: 参照専用アーティファクトの全体検証の遅さが実運用で問題になったとき

- **MCPで大きなファイルを読むたびの完全性の検証の費用**
  - 課題: MCPの証拠の読み出しは、読む直前に、読むファイル全体のSHA-256を毎回計算する（ADR-0002・ADR-0041。前回の検証の結果は覚えていない）。`read_evidence_file`は1 MiBを読む場合でもファイル全体を計算するため、大きなファイル（`memory_dir`の主イメージ・ページファイル、大きな`derived_files`、大きなハイブ）を少しずつ読むと、呼び出しのたびに読む量の数千倍を計算する
  - 見積もり（2026-11-10、WSL。MCPの呼び出しでは測っていない）: SHA-256の計算は約3.2 GB/s（`sha_ni`あり）、ext4のキャッシュ済みのファイルで約1.36 GB/s、`/mnt/c`のファイルで約207 MB/s（読み出しが上限）。19 GBのメモリイメージなら1回あたりext4で約15秒、`/mnt/c`で約95秒になる見込み。`run`・`extract`の全体の検証は解析そのものより小さく、`search_strings`の走査するファイルの検証（`browser_dir`の2 GBで約0.7秒）も問題にならない
  - 論点: 検証を省く条件を設けるか（例: 前回の検証の後で大きさ・更新時刻・inodeが変わっていなければ計算しない）。更新時刻は書き換えられるため、「読む直前に必ず確かめる」（ADR-0002）より保証が弱くなる。省けるのはどの操作か、検証の結果をどこに持つか（MCPのプロセスの中だけか、ケースに残すか）
  - 再検討条件: 大きなファイルを`read_evidence_file`で読む時間を実際に測り、調査の妨げになると分かったとき

- **Windowsでリアルタイム保護が検査する場合の`search_strings`の遅さ**
  - 課題: Windowsで`cases_dir`をMicrosoft Defenderの検査から除外しないと、ファイルを開くたびの検査が`search_strings`の時間の大半を占める（14章 MCP-003）。2026-11-10に`33eb2ba`で除外なしに2回測ると、直前に同じファイルを開いていなければ、30秒のページで150〜450 MBしか読めず、`browser_dir`（約2.1 GB、17,325ファイル）を一致の無いリテラルで探すと9〜10ページ・約250〜270秒かかった。続けて同じファイルを探すと3ページ・約53秒になり、直前に何を読んだかで時間が4〜5倍変わる
  - 内訳（2026-11-10、`cProfile`、`browser_dir`の最初のページ30秒）: ファイルを開く処理が6,523回で約19秒（うちテキストかバイナリかの判定の分が3,254回）、ripgrepの起動と終了が378回で約10秒、中身を読む処理は約1.8秒。1つのファイルを判定・完全性の検証・ripgrepの3回開いている。ディスクから読む時間と検査の時間は分けて測っていない
  - 試していない打ち手: (1) テキストとバイナリが混ざっていても1回のripgrepにまとめる（ripgrepの起動と終了を減らす。まとめ方の設計し直しが要る）、(2) 判定と完全性の検証を1回の読み込みで済ませ、ファイルを開く回数を減らす（検証と判定の順序と責務が変わる）。どちらも、初めて開くときの検査そのものは減らせない
  - 現状: 除外の指針（4章 4.1節「Windowsでのケースディレクトリの置き場所」）で扱う。ページは期限で切れて続きのカーソルを返すため、結果は欠けない
  - 再検討条件: 除外を設けられない環境で`search_strings`の遅さが調査の妨げになったとき。検討するときは、まず検査の時間とディスクから読む時間を分けて測る

- **Windows向け外部ツールの署名**
  - 課題: EZ ToolsはAuthenticode署名で検証する（5章「EZ Toolsの署名検証」、ADR-0046）。Hayabusa・evtx_dumpのWindows向けの実行ファイル（2026-10-09に確認）は署名を持たない
  - 論点: いずれかが署名を始めたら、SHA-256に加えて検証するか。署名者と信頼するルートが別になるため、EZ Toolsの検証（署名者名とルートをコードで固定する）を共有できず、ツールごとの方針を持つことになる
  - 現状: lockのSHA-256のみで検証する
  - 再検討条件: Hayabusa・evtx_dumpのいずれかが署名を始めたとき

- **サードパーティのソフトが使うレジストリキー（2026-11-19追加）**
  - 課題: `registry_entries`がサードパーティのソフトの痕跡として取るのは、RECmdの`DFIRBatch.reb`にある項目だけである。7-Zip（`NTUSER`の`Software\7-Zip\Compression`の`ArcHistory`）やSysinternals（`SOFTWARE\Sysinternals\*`の`EulaAccepted`）はキーと値の項目として入っているが、RECmdのプラグイン集の`7-ZipHistory`は2026-11-18のIR03の出力に現れず、ほかのソフト（リモート操作・ファイル転送・圧縮等）のキーがどこまで入っているかは確かめていない
  - 方針（ユーザー、2026-11-19）: 実装するときは、RECmdのプラグインが扱わないものを中心にする（プラグインのあるものは、RECmdのバッチに項目を足すか、プラグインの出力を使う）
  - 候補: 本プロジェクトのバッチ（`config/recmd_batches/`。`wmi-persistence.reb`と同じ置き方）にキーと値の項目を足す。どのソフトがどのキーを使うかの参考にはRegRipperのプラグインの一覧が使える
  - 論点:
    - RegRipperのライセンス。4.0は商用で使えないため参照しない。3.0も、参照する前にライセンスを確かめる。参照しても、使うのはソフトとキーの対応という事実だけとし、プラグインのコードや説明文は写さない
    - 対象とするソフトの選び方（調査で出会う頻度、RECmdのプラグイン・`DFIRBatch.reb`との重なり）と、項目の時刻（キーの最終書き込み時刻だけか、値の中の時刻を読むか。ADR-0187）
  - 現状: 未着手（ユーザー判断で記録のみ）
  - 再検討条件: 通し確認や実際の調査で、`registry_entries`に無いサードパーティのソフトのキーが必要になったとき

- **`registry_hive`（単一ハイブ型）の廃止**
  - 課題: `registry_hive`の用途は、ハイブと`.LOG1`/`.LOG2`を入れたディレクトリを`registry_dir`として登録することで、ほぼ置き換えられる。ADR-0043以降、単一ハイブ（`registry_hive`と、`Amcache.hve`単体のパスで登録された`amcache_dir`）はそのファイルだけが入力で、隣のトランザクションログを使わない。汚れたハイブは`W_REGISTRY_DIRTY_HIVE_NO_LOGS`（入力内のハイブがすべてそうなら`E_INPUT_DIRTY_HIVE_NO_LOGS`）となり、メッセージは、ハイブとログを入れたディレクトリでの登録（RECmdの入力は`registry_dir`、AmcacheParserの入力は`amcache_dir`）を案内する。型が2つあることで、次の保守と取り違えが残る
    - 「登録した型によってログが使われない」取り違え。登録時に`type`とパス構造の一致は検証されない（8章「単一ファイル型と対のディレクトリ型を両方受理する場合」）ため、型ではなく実際のパスが挙動を決める
    - `hive_state.tool_input`の単一ファイル経路（ハイブを一時ディレクトリへリンクまたはコピーして1ファイルだけを渡す処理）と、`RECmdRunner`が`-f`と`-d`を実際のパスで切り替える規則（8章）
    - `query_registry_adhoc`の`path`の扱いが、宣言された型ではなく実際の入力のパスで決まること。アーティファクトのパスがファイルなら`path`は`E_ADHOC_PARAM_INVALID`で、ディレクトリなら受理される（`mcp/adhoc_registry.py`の`_hives`、`docs/mcp/06-evidence-access.md`）。登録時に型と構造を検証しないため、型を廃止しても、宣言と実際のパスが食い違う入力の非対称は残る
  - 論点:
    - **置き換えは同値ではない。** `registry_dir`としてディレクトリに入れると、RECmdは`-d`でハイブを探し、見つけるのは14種のファイル名の型に一致するものだけである。`-f`なら解析できる、改名されたハイブがディレクトリの中では飛ばされうる（8章「RECmdが解析しなかったハイブ」。アドホッククエリが常に`-f`を使う理由は`docs/mcp/06-evidence-access.md`）。宣言の型だけを`registry_dir`へ変えて、ファイルのパスのまま登録した場合は、実際のパスがファイルなので単一ファイル経路を通り続ける
    - **既存ケースに登録済みの`registry_hive`の扱い。** `ArtifactType`は`case.yaml`へ保存される型であり（3.1節）、列挙から外すと既存ケースが読めなくなる。(a) 読み続け、新規登録だけを拒否する、(b) `registry_dir`へ移行する手段を作る、(c) 再解析・再実行で拒否する、のいずれか。(b)は、`replace-artifact`が型を変えず（11.1節）、差し替え時の構造検証が`registry_hive`をファイル型として扱う（`cli/artifact_commands.py`）ため、ハイブを入れるディレクトリの作成、`artifact_id`（13章。`registry_hive-001`のようにprefixは型の値）、整合性表（3.3節）、`raw/`の既存結果との対応に加えて、前項の改名されたハイブの取りこぼしの確認を要する
    - **影響箇所**（`registry_hive`を生成・受理・特別扱いしている箇所。コードは変更しない調査）:
      - 型の定義: `atoami/vocabulary.py`の`ArtifactType`、3.1節
      - 登録: `add-artifact`・各batch追加系・`case.request.yaml`（11.1節の例が`registry_hive`）、`replace-artifact`のファイル型判定
      - Capabilityのマッピング: `config/config.yaml`と5章の`registry_entries.artifact_types: [registry_hive, registry_dir]`、Resolver（6章。Capabilityの`artifact_types`とRunnerの`supported_artifact_types`の両方に一致して初めてタスクになる）
      - Runner: `RECmdRunner.supported_artifact_types`、8章とADR-0043の単一ファイル入力の規則（`hive_state`）、14章の`W_REGISTRY_DIRTY_HIVE_NO_LOGS`の対象の記述
      - MCP: `query_registry_adhoc`の対象型（`mcp/adhoc_registry.py`）、`E_EVIDENCE_BINARY_NOT_READABLE`の`details.suggested_adhoc`（`mcp/evidence_read.py`）、`docs/mcp/06-evidence-access.md`・`07-tool-catalog.md`、`docs/mcp/05-open-issues.md`が既に「`registry_hive`単体型（将来廃止検討中）」を対象外として挙げている
      - extractステージ: 同梱のプロファイル（`config/extract_profiles/windows-default.yaml`）は`registry_dir`・`amcache_dir`を作り、`registry_hive`を作らない（15章）。ただし`ExtractTarget.artifact_type`は任意の`ArtifactType`を受理し、抽出した結果はその型の派生アーティファクトとして登録される（`extract/publication.py`）。`--as-artifact-type`も`registry_hive`を拒否しない（拒否するのは`disk_image`・`memory_dir`・`bodyfile`。11.1節）。したがって、`registry_hive`を指定した独自のプロファイルとアドホック抽出、およびそれが保存した派生アーティファクトは、列挙から型を外すと壊れる。独自プロファイルの互換性も論点に含める
      - テスト: `tests/test_hive_state.py`・`test_recmd_runner.py`・`test_mcp_adhoc_registry.py`・`test_config.py`・`test_cli.py`・`test_windows_real.py`
    - **`amcache_dir`の素のパス登録を同じ扱いにするか。** `amcache_dir`は型として残るディレクトリ型だが、`Amcache.hve`単体のパスで登録する使い方（ADR-0014、ADR-0043）も単一ハイブ経路を通る。これを拒否すると、登録時に型とパス構造を検証しない現状を変える
    - 型とパス構造の検証を登録時に導入するか。廃止後に`registry_dir`へファイルが渡されたときの案内を含む
    - 廃止の告知と版の区切り。警告を出す期間を置くか、警告コードをどうするか、後方互換を作らない方針と、ケースに保存された型の読み込みをどう両立させるか
  - 現状: 維持する。単一ハイブはADR-0043の規則（そのファイルだけが入力）で運用し、廃止はまだ決定していない
  - 再検討条件: ユーザーが廃止を判断するとき。例として、ケースの型を整理する大きな変更の機会、または「単一ハイブにはログが使われない」ことを知らずに登録して`W_REGISTRY_DIRTY_HIVE_NO_LOGS`・`E_INPUT_DIRTY_HIVE_NO_LOGS`に当たる取り違えが運用で繰り返されたとき

- **Linuxのaarch64でAmcacheParserがSQLiteを読めない**
  - 課題: 2026.10のAmcacheParserは、Windows 11 26H1以降の`Inventory*.db`を読むためにSQLiteのネイティブライブラリを同梱するが、Linux用は`libe_sqlite3.so`（x64）だけである（5章「EZ Toolsの署名検証」）。`setup-tools`はLinuxのaarch64にも`.NET`ランタイムとAmcacheParserを導入するため、aarch64ではSQLiteを読む段で失敗しうる。`Amcache.hve`だけを読む間は使われない
  - 論点: AmcacheParserで`Inventory*.db`を読む対応（Amcacheの次の作業）を入れるとき、aarch64で何が起きるかを確かめ、Runnerの選択（5章「実行環境による選択（`run_on`）」）で外すか、別の手段を設けるかを決める
  - 現状: aarch64での動作は確かめていない。x64ではSQLiteのライブラリが読み込まれることを確かめた
  - 再検討条件: `Inventory*.db`の対応を設計するとき、またはEZ Toolsがaarch64のライブラリを同梱したとき

- **ShellBagsのどこにも名前の無いGUIDとコントロールパネルのカテゴリ番号**
  - 課題: `shellbag_access`の`guid_name`は、行のハイブ・SOFTWAREハイブ・参照表・`dissect.target`の表の順に引く（10.5節「GUIDの名前」、ADR-0076）。どこにも名前の無いGUIDはGUIDのまま残る。Windows 11 Homeの根`{f874310e-b6b7-47dc-bc84-b9e6b38f5903}`は、レジストリに名前が無いことを確かめたうえで、手で書いた参照表の項目で補った（10.5節「GUIDの名前」、ADR-0083）。コントロールパネルのカテゴリ番号は名前にしていない
  - 論点:
    - **どこにも名前の無いGUID。** 新たに見つかったものを、Homeと同じく手で書いた項目にするか（キーとOSの表示名の両方で確かめられるものに限る）、`dissect.target`等の更新に任せるか
    - **カテゴリ番号の名前。** Microsoftが番号と名前の表を公開しているが、同じ番号の名前がXP・Vista・7で異なる。名前を付けるにはOSの版が要るが、解析時にWindowsの版を知る手段が無い（SOFTWAREの`Microsoft\Windows NT\CurrentVersion`をホスト共通の値に加える案がある。7章「ホスト共通の値の構築」）
    - **参照表の版。** 参照表はWindows 11 25H2から作った。SOFTWAREハイブの無いケースでは、後の版で加わった・名前の変わったシェルフォルダが古い名前か名前なしになる
  - 現状: 名前の無いGUIDは`guid_name`がnullで、`named_path`ではGUIDのまま残す
  - 再検討条件: 名前の無いGUIDが調査で繰り返し問題になったとき、または解析時にOSの版を知る手段を設計するとき

- **ESEのログの適用で扱わない記録の種類**
  - 課題: ESEのトランザクションログの自前の適用（8章「ESEのトランザクションログの適用（SRUM・UAL・IEのWebCache）」、ADR-0074）は、ESEの回復の仕様をすべて実装したものではない。ページを書き換える記録の種類のうち、`esent.dll`で作った検証用のデータベースで`esentutl /r`の結果との一致を確かめた種類だけを適用する。それ以外の種類を含むログは適用せず、データベースをそのまま読んで`W_ESE_DATABASE_DIRTY`（`reason`に種類の番号）を記録する。この場合、ログにだけ残る記録は失われる
  - 対象: 検証用のデータベースを作れていない種類。ページの移動（データベース内部の縮小処理）、旧形式のページの分割・結合、既存のノードへの`FlagInsert`、木を空にする`EmptyTree`（48）。ほかに、ESEのソースが定める種類のうち実装の時点で確かめられなかったもの。種類ごとの区分の一覧は14.18節の検証用データベースとともに置く
  - 論点: それぞれの種類を出させる`esent.dll`の操作を見つけて検証用のデータベースを作るか。作れない種類を、ソースだけを根拠に適用するか
  - 現状: 扱わない種類に当たったら適用をやめ、そのまま読む
  - 実データで止まった例: `Windows 10 x64 Malware Analysis.E01`のIEの`WebCacheV01.dat`（dirty）は、ログに`EmptyTree`が1件あり、適用せずそのまま読む（2026-11-12。ユーザー判断で今回は対応しない）
  - 再検討条件: 実データの適用が扱わない種類で止まったとき。`EmptyTree`はWindowsで検証用のシナリオ（表を空にする操作）を作れるとき

- **SRUMのインターフェースの種類**
  - 課題: `srum_network_*`の`interface_luid`の上位16ビットはインターフェースの種類（IANAのifType。6が有線、71が無線）である。他のアーティファクトなしで分かるが、値の解釈になるためカラムにしていない（10.8節「Wi-Fiのプロファイル名」）
  - 論点: 種類の名前のカラムを足すか。足すならIANAの表のどこまでを持つか
  - 現状: `interface_luid`は数値のまま格納する
  - 再検討条件: 有線と無線を分けて集計する要求が調査で出たとき

- **ホスト共通の値としてのタイムゾーンと、現地時刻の値のUTCへの変換**
  - 課題: 現地時刻で書かれ、時差を持たない値がある。今はUTCにせず、時差を付けない文字列だけを格納する（IEの`MSHist01…`のコンテナの`ModifiedTime`と日・週の履歴の`index.dat`の副の時刻（`secondary_time`の位置）、`index.dat`のFATの日時。10.11節「Internet ExplorerのWebCacheとindex.dat」、ADR-0160）。UTCにするには、値を書いた時点の時差が要る。ホスト共通の値（ADR-0075）はタイムゾーンを持たない
  - 時差が時点で変わる理由:
    - **夏時間。** 同じタイムゾーンでも時期で時差が変わる（米国中部は標準時UTC−6、夏時間UTC−5）。切り替えの規則は年によっても変わる（レジストリの`Time Zones`の`Dynamic DST`）。夏時間の終わりの1時間は同じ現地時刻が2回あり、現地時刻だけでは決まらない
    - **ホストのタイムゾーンを途中で変える。** 取得時点のレジストリの設定は、それより前の値の時差を示さない。実例: `Lenovo ThinkPad.E01`は、取得時点の`TimeZoneKeyName`が`Central Standard Time`（`Bias`360、`ActiveTimeBias`300）である。しかし`System.evtx`のKernel-GeneralのID 22（`2024-08-10T22:29:27Z`、`OldBias`240・`NewBias`300）は、この時点で米国東部の夏時間から中部の夏時間へ変えたことを示す。`MSHist01…`の行の`AccessedTime`（UTC）と`ModifiedTime`（現地）の差は、これより前の行（7件）で4時間、後の行（49件）で5時間であり、取得時点の設定だけで変換すると前の7件が1時間ずれる
  - 材料:
    - SYSTEMハイブの`CurrentControlSet\Control\TimeZoneInformation`（`TimeZoneKeyName`・`Bias`・`ActiveTimeBias`・`StandardBias`・`DaylightBias`・`StandardStart`・`DaylightStart`・`DynamicDaylightTimeDisabled`）とSOFTWAREハイブの`Time Zones`。取得時点（ハイブの時点）の設定と夏時間の規則である。シャドウコピーごとのハイブは、その時点の設定を示す
    - `System.evtx`のMicrosoft-Windows-Kernel-General: ID 22（タイムゾーンの時差の変更。`OldBias`・`NewBias`、分、`UTC = 現地 + Bias`）、ID 24（タイムゾーンの情報の更新。起動のたび等に`CurrentBias`と`CurrentTimeZoneID`（0は夏時間なし、1は標準時、2は夏時間）を記録する。`Lenovo ThinkPad.E01`の起動時は`CurrentBias`240・`CurrentTimeZoneID`2、`Windows 10 x64 Malware Analysis.E01`は`CurrentBias`−540・0）。時計そのものの変更はID 1（`OldTime`・`NewTime`・`Reason`）とSecurityの4616で、タイムゾーンの変更とは別である
    - `System.evtx`は大きさの上限で古い記録から消えるため、記録の無い期間の時差は分からない
  - 論点:
    - ホスト共通の値に「時差の時系列」（時点ごとの`Bias`と出所）を持つか。持つなら、ハイブの設定（夏時間の規則）とイベントログ（実際に適用された時差の変化）をどう組み合わせ、食い違いをどう扱うか（本章「ホスト共通の値の出所が食い違うとき」）。`evtx_dump`で読むEVTXを、ホスト共通の値の構築（7章）の前に読む順序が要る
    - 現地時刻の値をUTCにするときも、**元が現地時刻であったことを残す**（ユーザーの要望、2026-11-12）。例: 時差を付けない元の文字列の列（`local_modified_time`等）はそのまま残し、変換したUTCの時刻を子の時刻に加え、`details`等に、元が現地時刻であったこと・使った時差・その出所（ハイブかイベントログのどの記録か）を付ける。時刻軸の上で、変換した時刻を変換していない時刻と区別できる形（`time_kind`の名前か、行の印か）をどうするか
    - 時差が決まらない値（記録の無い期間、夏時間の終わりの重なる1時間、イベントログの無いホスト）を変換しないでおくか、取得時点の設定で変換して「推定」と印を付けるか
    - FATの日時（`index.dat`）は現地時刻かUTCかもまだ分からない（本章「IE・旧Edge・Safariのブラウザのアーティファクトの残り」）。変換の対象にする前に確かめる
  - 現状: 現地時刻の値は変換しない。タイムゾーンをホスト共通の値に持たない
  - 再検討条件: 現地時刻の値を時刻軸に載せる要求が調査で出たとき。他のアーティファクトにも現地時刻の値が見つかったとき

- **ホスト共通の値の出所が食い違うとき**
  - 課題: ホスト共通の値は、そのキーを持つすべての出所の値が一致するときだけ使い、食い違えば名前をnullにする（10章「ホスト共通の値による名前」、ADR-0075）。時点の異なる出所（シャドウコピーごとの抽出等）で、Wi-Fiのプロファイルの番号の使い回しやプロバイダのDLLの更新があると、どの時点の行にも名前が付かない
  - 論点: 行の時刻に近い時点の出所を選ぶ規則（SRUMの行の時刻と、シャドウコピーの作成時刻・ハイブの最終書き込み時刻の比較）を持つか。持つなら、出所の時点を何で決めるか
  - 現状: 食い違ったキーは`_host_values.json`の`conflicts`に記録し、Runnerは`W_HOST_VALUE_CONFLICT`を記録する
  - 再検討条件: 食い違いが実データで繰り返し起きたとき

- **IE・旧Edge・Safariのブラウザのアーティファクトの残り**
  - 現状: Internet Explorerの`WebCacheV*.dat`（ESE。旧EdgeとWinINetを使うアプリの行を含む）の`Containers`・`Container_<番号>`・`CookieEntryEx_<番号>`・`HstsEntryEx_<番号>`と、`index.dat`（MSIECF）のハッシュの表からたどれる`URL `・`REDR`・`LEAK`は格納する（10.11節「Internet ExplorerのWebCacheとindex.dat」、ADR-0160）
  - 格納しないもの:
    - `WebCacheV*.dat`の`AppCacheEntry*`・`AppCache*`（アプリのキャッシュ）、`DependencyEntry*`、`BlobEntry*`、`LeakFiles`、`Partitions`・`PartitionsEx`（`CookieEntryEx`・`HstsEntryEx`の番号とパーティションの対応は確かめていない）。`iedownload`の`ResponseHeaders`の固定長の頭の意味。`ResponseHeaders`の`iedownload`以外の中身（履歴のプロパティの集まり、互換性の設定等）の解読
    - `index.dat`のうちハッシュの表のどの項目からもたどれないレコード（削除されて未使用のブロックに残るもの）。libmsiecfは未使用のブロックからもレコードを拾う。ハッシュの項目からたどれるレコードは、割当ビットマップが解放していても格納し、`allocation_state`で区別する（ADR-0184）
    - IEのCookieのテキストのファイル（`INetCookies`・`Cookies`の`*.txt`）、タブの復元のファイル（`Internet Explorer/Recovery`の`*.dat`、OLEの複合文書）、お気に入り（`Favorites`の`*.url`）、旧Edgeの`Spartan.edb`（お気に入り等、ESE）と`Packages/Microsoft.MicrosoftEdge_8wekyb3d8bbwe`の下の他のファイル（2026-11-12、ユーザーが次の候補として記録を依頼）
    - Safari（macOSのアーティファクトであり、macOSはサポート対象外）
  - FATの日時の時差: `index.dat`の`last_checked_time_fat`等は、現地時刻かUTCかを資料が示さず、時差を付けない文字列だけを持つ。実物の`index.dat`の値と、同じエントリの他の時刻・ファイルシステムの時刻との比較で決められるかもしれない
  - 抽出: Windows XPのユーザーのホーム（`Documents and Settings`）は抽出プロファイルが展開しない。XPの`index.dat`は、集めたディレクトリを`browser_dir`として登録すれば読める（2026-11-12、ユーザー判断で今回は対象外）
  - 標本: `index.dat`はplasoのテストデータ（4ファイル、どれも版`5.2`）だけで、版`4.7`は形式の資料と合成のファイルで確かめた。`WebCacheV*.dat`の`MSHist01…`の`ModifiedTime`が現地時刻であることは、1つのホスト（`Lenovo ThinkPad.E01`）の値で確かめた
  - 再検討条件: 上の格納しないものが調査で要るとき。版`4.7`の`index.dat`の実物が手に入ったとき。macOSをサポート対象に加えたとき

- **ブラウザのバイナリ形式のアーティファクト**
  - 課題: ブラウザのアーティファクトのうち、SQLiteとJSONのファイル（履歴・ダウンロード・Cookie・ログイン・オートフィル・ブックマーク・設定・拡張・Firefoxのセッション）、Chromiumのセッションのファイル（SNSS、ADR-0094）、Local Storage・Session Storage（LevelDB、ADR-0096）、IndexedDB（LevelDBとV8・Blinkの直列化、ADR-0097）、拡張の保存領域・Service Worker・通知（LevelDB、ADR-0098）、拡張の状態・規則・スクリプト・サイトの特徴・GCM（LevelDB、ADR-0099）、同期データ（LevelDB、ADR-0100・ADR-0123。`device_info`・`sessions`・`preferences`・`extensions`・`search_engines`・`web_apps`・`saved_tab_group`等の標本のある型と同期のメタデータを解読し、他の型の値は16進）、HTTPのキャッシュ（blockfile、ADR-0101。simple形式とService Workerの`ScriptCache`、ADR-0119）、コードキャッシュ・Cache Storage（simple形式、ADR-0119）、Firefoxのキャッシュ（`cache2`、ADR-0102）、FirefoxのIndexedDB（SQLiteと構造化複製、ADR-0103）、File System（LevelDB、ADR-0116）は自前のRunnerで解析する。残りの独自のバイナリ形式のもの、すなわち`shared_proto_db`の`DownloadDB`・`DownloadService`・`FeatureEngagement`以外の機能の値（機械学習の信号・動画とWebRTCの統計・最適化のヒント等。ADR-0125）と、同期データの標本の無い型（`reading_list`・`send_tab_to_self`・`history_delete_directives`・`shared_tab_group_data`・`security_events`・`dictionary`・`app_settings`・`webauthn_credential`・`incoming_password_sharing_invitation`等。`.proto`はあるが、値を書いた実物で確かめられない）とEdgeの独自の型（`edge_hub_app_usage`・`edge_workspace`・`edge_e_drop`等。公開の`.proto`が無い）の値の解読、シェーダのキャッシュ（`GPUCache`・`Dawn*`・`ShaderCache`。コンパイルしたシェーダであり利用者の操作を示さない）は、まだ解析しない
  - 手段の候補: `shared_proto_db`の他の機能と同期データの型の値は、既存のLevelDBの読み取り（10.11節「LevelDBの読み方」）と、`.proto`の定義からのprotobufの解読（ADR-0123・ADR-0125）を広げて読める
  - 現状: 上に挙げた残りは格納しない（`shared_proto_db`のそれ以外の機能と同期データの標本の無い型の値は16進で残す）。Hindsightを呼び出す案は採らない（ADR-0093）。形式ごとに順に設計する（ユーザー判断、2026-10-27）
  - 再検討条件: 残りの形式の値が調査で要るとき。同期データの標本の無い型・Edgeの独自の型の、値を書いた実物が手に入ったとき

- **SQLiteに移ったDOM Storage**
  - 課題: ChromiumはLocal Storage・Session StorageをSQLiteに移す仕組み（`kDomStorageSqlite`・`kDomStorageSqliteMigration`・`kDomStorageSqliteNewDatabases`。commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`の`components/services/storage/dom_storage/sqlite/`）を持つ。既定では無効で、ディスクにはLevelDBを書く。フィールドトライアルで有効になったプロファイルや、既定が変わった後のプロファイルでは、`chromium_local_storage`・`chromium_session_storage`は古いLevelDBの行しか持たない（10.11節「LevelDBの読み方」、ADR-0096）
  - 論点: SQLiteの表（`map_entries`等）をLevelDBの行と同じCapabilityに入れるか
  - 現状: 読まない
  - 再検討条件: Chromiumが既定でSQLiteを使うようになったとき。実データでSQLiteのDOM Storageを見つけたとき

- **SQLiteに移ったIndexedDB**
  - 課題: ChromiumはIndexedDBをSQLiteに置く仕組み（`kIdbSqliteBackingStore`・`kIdbSqliteOnDiskRollout`。commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`の`content/browser/indexed_db/instance/sqlite/`）を持つ。既定では無効で、ディスクにはLevelDBを書く（Chrome・Edge 156の標本はすべてLevelDB、2026-10）。有効になったプロファイルでは、`chromium_indexeddb`は古いLevelDBの行しか持たない（10.11節「ChromiumのIndexedDB」、ADR-0097）
  - 現状: 読まない
  - 再検討条件: Chromiumが既定でSQLiteを使うようになったとき。実データでSQLiteのIndexedDBを見つけたとき

- **収集物の証拠のファイルの元の時刻**
  - 課題: `add-artifact`で登録した収集物は抽出マニフェストを持たないため、`list_evidence_files`は元の場所（`source`）を返さず、`filesystem_metadata`は`same_host_unverified`の候補だけを示す（`docs/mcp/06-evidence-access.md`「ファイルシステムのタイムスタンプ」、ADR-0117）。呼び出し側がパス等で`mft_entries`と突き合わせる。手元のファイルの番号（inode）は解析するホストのものであり、元のMFTの番号ではない
  - 手段の候補: 収集ツールが元のファイルの時刻を自分で記録したものを読む。KAPEの`*_CopyLog.csv`は、ファイルごとに元のパス・作成・更新・アクセスの時刻・SHA-1を持つ。形はツールごとに違う
  - 論点: `same_host_unverified`は、収集物と`$MFT`が同じドライブから集めたものだという記録が`case.yaml`に無いことによる。ドライブ文字とボリュームの対応（SYSTEMハイブの`MountedDevices`）が分かっても、それぞれのアーティファクトがどのドライブから来たかは分からないため解消しない。解消するなら、登録のときに調査者が元のドライブを`metadata`で宣言する。宣言しても収集物は元のMFTの番号を持たないため、突き合わせはパスで行う。ホストの`$MFT`がふつうは1つで候補がほぼ1件であるため、今は必要としない
  - 現状: 読まない（ユーザー判断、2026-10-30）
  - 再検討条件: 収集物の証拠のファイルの元の時刻が調査で要るとき。収集ツールの記録の実物の標本が手に入ったとき

- **SNSSのページの状態（`page_state`）の残り**
  - 課題: `page_state`の版11〜33と、フォームの状態のシグネチャの版9・10を解く（10.11節「Chromiumのセッションのページの状態」、ADR-0124）。版10より前（版8以前の`WebKit serialized form state`）・版11より前の`page_state`と、Android版の版11の独自の値は、標本が無く解かない。`navigation_api_state`は直列化した値の文字列のまま格納し、解かない
  - 現状: 解かない
  - 再検討条件: 解かない版の標本が手に入ったとき。Blinkが`page_state`またはフォームの状態の版を上げたとき

- **Edgeのセッションのコマンドのうち意味が分からないもの**
  - 課題: EdgeのSNSSのうち、セッションの39・40・44・50・131・132は意味が分からず、知らない番号として`payload`だけを残す。ナビゲーションの後ろの8バイトも`details.unparsed_payload`に残る。名前を付けたEdgeのコマンドも、Edge 156で操作を比べて推した意味である（10.11節「Chromiumのセッション」、ADR-0095）
  - 論点: どの設定・操作で値が変わるかを確かめる追加の実験（サイドバー・インストールしたアプリ等。Edge 156の実験では項目が見つからず行えなかった）
  - 現状: 知らない番号のまま
  - 再検討条件: Edgeのセッションの形式が公開されたとき。調査で知らない番号の意味が要るとき

- **ブラウザのSQLite・JSONのうち格納しないもの**
  - 課題: 10.11節のCapabilityは、調査でよく使う表とファイルに限っている。次は格納しない（`read_evidence_file`で読める）
    - Chromium: `Preferences`のうち拡張とコンテンツ設定・許可の操作以外（ADR-0158）、`Network Action Predictor`の`resource_prefetch_predictor_*`・`lcp_critical_path_predictor*`（副リソースの先読みのprotobuf）
    - Firefox: Firefox 3.0以前のログインのファイル（`signons*.txt`）と、Firefox 2以前のダウンロードの記録（`downloads.rdf`）。`signons.sqlite`の暗号文は`key3.db`の鍵によるもので、`firefox_signons`は復号しない（`key3.db`は「ブラウザ復号の追加範囲」の対象外）
  - 論点: どれを、どの順で加えるか。Capabilityを加えるのはカタログの項目（SQLite）か、行の作り方のコード（JSON）である。Chromiumの`Shortcuts`・`Top Sites`・`Favicons`、Firefoxの`favicons.sqlite`とタブの`userTypedValue`・`formdata`・`storage`は加えた（ADR-0104）。`Network Action Predictor`・`DIPS`・`Web Data`の`keywords`と版134以降の住所・`Bookmarks.bak`、Firefoxの`permissions.sqlite`・`webappsstore.sqlite`・`storage/ls-archive.sqlite`・LSNGの`ls/data.sqlite`・sessionstoreの`session`、Opera・Linuxの`/root`は加えた（ADR-0122）。`Web Data`の版133以前の住所・Google Paymentsの住所・Edgeの`edge_server_addresses`と、`TransportSecurity`は加えた（ADR-0144・ADR-0145）。`Preferences`の`profile.content_settings`は加えた（ADR-0158）。版3以前の`Top Sites`の`thumbnails`、Firefoxの`logins.json`の`disabledHosts`・`permissions.sqlite`の`moz_hosts`・`downloads.sqlite`・`signons.sqlite`は加えた（ADR-0159）。Operaのキャッシュ、暗号化したブックマークとアカウントのブックマーク、Edgeの`autofill_profile_edge_extended`は加えた（ADR-0146・ADR-0147・ADR-0148）
  - 現状: 格納しない
  - 再検討条件: 調査で要る事例が出たとき

- **ブラウザのURLのクエリ文字列の分解**
  - 課題: 検索エンジン・サイト内検索のURLから検索語を取り出すことは、別のCapability（`chromium_url_search_terms`・`firefox_url_search_terms`。10.11節「URLから取り出した検索語」、ADR-0126）で行う。それ以外のURLのクエリ文字列は分解しない（URLはそのまま格納する）。検索語の規則に無いサイト、POSTで検索するサイト、`#`の後ろに検索語を置くサイトの検索、SNSS・同期データ・キャッシュ等の訪問以外の行のURLからは取り出さない
  - 現状: 行わない
  - 再検討条件: 規則に無いサイトの検索語や、訪問以外の行のURLの検索語が調査で要るとき

- **プロファイルの外のChromiumのキャッシュの確認の残り**
  - 課題: Chromiumのローカルのプロファイル（10.11節「プロファイルとブラウザ」、ADR-0146）は、LinuxはChromiumのソース、WindowsのOperaはフォーラムの報告に基づく。実物の標本では確かめていない。Opera GXのサイドプロファイル（`_side_profiles/<id>`）がローカルのキャッシュを持つかは分からない。Windowsで`DiskCacheDir`のポリシー・`--disk-cache-dir`で移したキャッシュと、Googleのsnap版のChromeのキャッシュ（プロファイルが`XDG_CONFIG_HOME`の外にあるため、ソースの規則ではプロファイルの中に残るはずだが未確認）は場所の表に無い
  - 現状: 場所の表に挙げた場所だけを読む
  - 再検討条件: Opera・LinuxのChromium系の実物の標本が手に入ったとき。移したキャッシュの事例が出たとき

- **Edgeの住所の拡張の列の意味**
  - 課題: `chromium_address_edge_extended`の`source`・`source_id`・`digital_id_category`は、公開の説明が無く、手元に値を書いた標本も無い（ADR-0148。公開の書き出しの3行はいずれも`source`0・`source_id`空・`digital_id_category`1）。表を加えたEdgeの版も分からない
  - 現状: 数値・文字列のまま格納し、名前を付けない
  - 再検討条件: Edgeが表を説明したとき。値の違う標本が手に入ったとき

- **HSTSの記録のホスト名**
  - 課題: `chromium_transport_security`の`host`は、同じプロファイルの`History`のURLと`Cookies`のホストのハッシュが一致したものだけを示す（10.11節「ChromiumのHSTSの記録」、ADR-0145）。手元の標本（Lenovo・Windows 10のイメージ、249件）では61件だった。残りはページの中で読み込んだ別のホスト等で、ハッシュだけが残る
  - 手段の候補: キャッシュのURL・同期データ等の他の出所のホストもハッシュする。MCPで、与えたホスト名のハッシュを求める（または`host_hash`で絞り込む）手段を設ける
  - 現状: 同じプロファイルの`History`・`Cookies`だけで求める
  - 再検討条件: プロファイルが示さないホストの名前が調査で要るとき

- **版133以前の住所の実データでの確認**
  - 課題: `chromium_autofill_profiles`・`chromium_server_addresses`と、`chromium_addresses`・`chromium_address_tokens`の版107〜133の表は、Chromiumのソースの表の定義から作った合成のファイルだけで確かめている（ADR-0144）。手元の版128の標本（Lenovoのイメージ）は住所の表がすべて0行である。Edgeの`edge_server_addresses`は意味が公開されておらず、行のある標本も無い
  - 現状: 未確認
  - 再検討条件: 住所の行を持つ版133以前の`Web Data`、または行のある`edge_server_addresses`が手に入ったとき

- **ブラウザ復号の追加範囲**
  - 現状: ChromiumのWindows `v10`・App-Bound `v20`（ElevationServiceのflag 1・2・3と、Microsoft Edgeのflagを持たない32バイトの鍵。ADR-0121）、版5のSNSS、Firefoxの`key4.db`を復号する。秘密はケース外のJSONから実行ごとに受け、鍵は永続化せず、元の暗号文と復号した列を両方持つ（7章・10.11節・11章、ADR-0120）。パスワードに加えて、メモリイメージ等から外部ツールで取り出したDPAPIのマスターキー（ユーザー・SYSTEM）とブラウザ鍵（Chromiumの`v10`・`v20`の鍵、FirefoxのNSSの鍵）を受ける（ADR-0128）。与えたマスターキーは使うときにDPAPIのブロブの署名で、Chromiumのブラウザ鍵は値ごとのAES-GCMのtagで確かめるだけで、取り出した鍵が正しいかを事前に確かめる手段は無い。FirefoxのNSSの鍵は値にMACが無く、プロファイルの空でない値がすべてパディングとUTF-8を通ることで確かめるため、値の少ない、または暗号文の重複の多いプロファイルでは誤った鍵を排除しきれず、その確率の上限は保証しない。直接与えたNSSの鍵で復号した行は、`decrypted_with_unverified_key`=1で印を付ける
  - 対象外: Windows 7以前の値ごとのDPAPI暗号文、ChromiumのLinux Secret Service/KWallet・macOS Keychain、Firefoxの`key3.db`、WindowsドメインのDPAPIバックアップ鍵、CREDHISTからの過去パスワードの探索、未知のApp-Bound flag。ドメインのアカウントのマスターキー（NTハッシュとそのPBKDF2の形。ADR-0127）は合成のベクトルだけで確かめ、ドメインに参加した機の実データでは確かめていない
  - 再検討条件: 対象外の方式の標本と調査上の要求が得られたとき。ChromiumがApp-BoundのflagまたはKSPの形を変えたとき

- **メモリイメージからのDPAPIマスターキーの取り出し**
  - 現状: 調査者が`scripts/lsass_master_keys/`の手順（Volatility 3のプラグイン1つがpypykatzを`packages=['dpapi']`に絞ってライブラリとして呼び、DPAPI以外の認証情報（NTハッシュ・平文のパスワード等）を一切取り出さずに、`memory_dir`からDPAPIマスターキーのGUID→鍵の組だけを一覧する。小さな変換スクリプトは、その出力のうち`credtype`がDPAPIの行だけを秘密ファイルの`dpapi_master_keys`の形に直す）で、実行の外で一度だけ行う（ADR-0129）。`run`・`reanalyze`・MCPには組み込まない。手順はこのプロジェクトの外のpypykatzの非公開の入口（`go_volatility3`）に依る実験的なもので、pypykatzまたはVolatility 3の更新で動かなくなりうる
  - 所有者の特定: `packages=['dpapi']`ではpypykatz自身のログオンセッションごとのまとめ（`msv`の抽出だけが作る）が空のままで、取り出したGUID→鍵の組は、どのユーザー・SYSTEMのものかを名乗らない。マスターキーのファイル名はそのGUIDなので、調査者は対の`windows_dpapi_dir`のProtectツリー（各ユーザーの`AppData/Roaming/Microsoft/Protect/<SID>/`とSYSTEMの`Windows/System32/Microsoft/Protect/S-1-5-18/`）で同じ名前のファイルを探し、見つかった1か所にだけ鍵を置く。どこにも無い・2か所にあるGUIDは秘密ファイルに置かない（名乗らないことをSYSTEMの意味に取らない）
  - 対象外: このプロジェクト自身によるLSASSからの自動抽出、CLI・MCPへの新しいサブコマンド・ツールの追加（別途ユーザー判断が必要）。LSA Protection（RunAsPPL）はライブプロセスへのアクセスを妨げる機能であり、取得済みのメモリイメージの解析自体には関係しない（取得の時点でPPLが取得ツールを妨げたかは、取得ツール側の性質であり本項の対象外）
  - 未確認: Credential Guard（LSAIso）が有効なホストでこの手順が取り出せるかどうか。Microsoftの文書はCredential Guardが隔離するものをNTLMハッシュとKerberosのTGTとして挙げ、ローカル・Microsoftアカウントはそもそも保護の対象外と明記するが、DPAPIマスターキー一般を隔離するとは書いていない。本プロジェクトはこの点を検証しておらず、「取れない」と決めつけない
  - 実データでの確認（BRW-065）は未達: `Windows 10 x64 Malware Analysis-Snapshot38`（Windows 10 x64、ビルド19041、VMwareのスナップショット）では、pypykatz 0.6.13（Volatility 3 2.28.2）がLSASSの中のLSAの鍵を見つけられず（`LSA signature not found`）、手順が終了コード1で終わってマスターキーを1つも出さなかった。ページファイル・スワップファイルを渡しても同じだった。Volatility 3は`lsasrv.dll`をモジュールとして認識したが、pypykatzがそのモジュールを探しても固定のバイト列は見つからなかった（そのページを読めたかは確かめていない）。同じビルド・同じエラーの報告が上流にあり（`skelsec/pypykatz#154`、closed）、メンテナはスメアリングを原因とし、pypykatz側で手当てをしないと答えている
  - 原因（2026-11-28、IR03で実測）: IR03（Windows 10 x64、ビルド19041、`DESKTOP-SDN1RPT.mem`）でも同じエラーで終わった。同じホストのE01の`lsasrv.dll`には、pypykatzがこのビルドに使う固定のバイト列が1か所ある（`.text`のRVA 0x49399）。MemProcFSでLSASSの`lsasrv.dll`を読むと、その仮想ページは読めず、`.text`は303ページのうち79、`.rdata`は75のうち28、`.data`は10のうち8だけが読めた。検索の失敗は、この仮想ページが読めないことで説明がつく。ページが読めない理由（物理メモリに無かったのか、取得時のスメアリング等で変換が壊れたのか）は確定していない。ディスクの版でバイト列が見つかったことは、メモリ上の内容が同じであることを示さない。Snapshot38は同じビルド・同じエラーだが、そのページを読めたかは確かめていない
  - 代わりの経路: SYSTEMのマスターキーは、同じホストのディスクのSYSTEM・SECURITYのハイブ（LSAの`DPAPI_SYSTEM`）から秘密なしで導ける。ユーザーのマスターキーは、秘密ファイルのパスワード・SHA-1・NTハッシュから導ける（ADR-0120・ADR-0127）。この手順だけが補うのは、パスワードの分からないユーザーのマスターキーである
  - 案（未実装、2026-11-28、ユーザー判断で見送り）: 固定のバイト列を読めないページの代わりに同じ版の`lsasrv.dll`（同じホストのディスク、またはPEヘッダーの時刻と大きさで引くMicrosoftのシンボルサーバ）で探し、鍵の構造へのポインタの位置を求め、指す先の大域のデータだけをメモリから読む。pypykatzの非公開の入口のさらに内側に依るため、今は作らない。手順はこのままとする
  - 再検討条件: パスワードの分からないユーザーのマスターキーが調査で要り、この手順が対象のページを読めずに失敗したとき（上の案）。pypykatzまたはVolatility 3の更新でこの手順が壊れ、生のプロセスメモリをミニダンプの形に組み立て直す代案を作る価値が出たとき。本機能をCLI・MCPの一部にする判断が出たとき。pypykatzが公式のVolatility 3プラグインまたは文書化された入口を持ったとき

- **DPAPIのマスターキーとユーザーのパスワードのハッシュをホスト共通の値として保存すること**
  - 提案（ユーザー、2026-11-12）: 復号に使う秘密から導いたもの（DPAPIのマスターキーのGUID→鍵、ユーザーのパスワードのSHA-1・NTハッシュ）を、ホスト共通の値（ADR-0075）のようにケースへ保存し、次の実行で`--secrets`を渡さずに使う
  - 今の方針: 秘密はケース外の秘密ファイル（`--secrets`）から実行ごとに受け、導いたマスターキー・ブラウザの鍵・KSPの鍵・パスワードは`_host_values.json`・`_meta.json`・`status.json`・正規化の結果・操作の記録・警告のどこにも書かない。毎回導き直す（7章「ブラウザ復号素材の構築」、ADR-0120）。`--secrets`を指定した実行では、復号する列を持つブラウザのCapabilityを完了済みでも再実行する。秘密やそのダイジェストを永続化して同一性を判定しないためである。メモリイメージから取り出したマスターキー（ADR-0129）も、調査者が秘密ファイルに書いて渡す
  - 保存したときの利点: 実行のたびに秘密ファイルを用意しなくてよい。秘密ファイルを指定しない実行でも復号した列が保たれ、`--secrets`の無い強制の実行で復号した列がnullに戻ることが無くなる。復号するCapabilityを毎回再実行しなくてよくなる（保存した値の版で差分の判定ができる）。メモリから取り出したマスターキーを、どのホストのものかとともにケースに残せる
  - 論点:
    - **ケースの中の秘密の扱い。** 保存すると、ケースのディレクトリを読める者は誰でもブラウザの値を復号できる。SHA-1・NTハッシュはパスワードのオフラインの推測に使え、NTハッシュはそのままWindowsの認証（pass-the-hash）にも使える。マスターキーは、ブラウザ以外の同じアカウントのDPAPIの値（資格情報マネージャー等）も開ける。ケースの複製・バックアップ・持ち出しで一緒に広がる。証拠そのものより強い秘密を、証拠と同じ扱いの場所に置くことになる
    - **何を保存するか。** 平文のパスワードは保存しないとして、マスターキー（最小限で、そのアカウントの値だけを開く）か、パスワードのハッシュ（そのアカウントのすべてのマスターキーを導けるうえ、他のシステムへの認証にも使える）か。ブラウザの鍵（`v10`・`v20`の鍵、NSSの鍵）まで保存するか
    - **置き場所と保護。** `_host_values.json`（MCPのツールが読む）とは分けるか。ファイルの権限、保存時の暗号化（鍵をどこに置くかで意味が変わる）、Windowsでの扱い
    - **MCPとの境界。** MCPのツール・エラー・警告に決して出さないことを、どこで保証するか（`docs/mcp/`の書き込み操作の境界）。保存したことを示すだけの情報（どのユーザーのマスターキーを持つか）を見せるか
    - **消し方と期限。** 調査の終わり・アーティファクトの差し替え・ホストの削除で消すか、保持の期限を持つか。保存を選ぶ操作（例: `run --secrets <path> --keep-secrets`）と消す操作を明示の指示にするか
    - **正しさの確認。** 保存した値が今の証拠（`windows_dpapi_dir`）と合うか（マスターキーのGUIDとファイル、ハッシュから導いた鍵でマスターキーが開くか）を実行のたびに確かめるか
    - ADR-0120の「秘密とそのダイジェストを永続化しない」決定を覆すことになるため、採るなら新しいADRで、上の論点の答えと却下した側の理由を残す
  - 現状: 保存しない（ADR-0120）
  - 再検討条件: 同じケースで秘密ファイルを繰り返し渡す運用の負担が問題になったとき。ケースの保管の環境（暗号化した保存先、アクセスの制限）が決まり、秘密を置いてよい場所が定まったとき

- **ブラウザ復号の実データでの確認の残り（BRW-054）**
  - 課題: 実データ2枚（Windows 10 x64のVMのE01、Lenovo ThinkPadのE01）では、次の3点を確かめられなかった。いずれも合成ベクトルで正しさを固めており、実データでは未確認である
    - ElevationServiceのflag 1・2の、タグの位置（暗号文の前か後か。ADR-0120は2つの出典の食い違いから両方を試す）
    - flag 3の定数と復号の手順（KSP鍵を要する）
    - Firefoxの`logins.json`の値の形式（ASN.1のAES-CBC・3DESか、タグを検証できないAES-GCMか）
  - 確認できたこと: Cookiesの`host_key`のハッシュの検査（版24以上）は、Win10のVMのEdgeの`v20`のCookies 25件（版24）で、25件とも認証でき、先頭32バイトが`host_key`のSHA-256と一致し、残りがUTF-8だった（ADR-0121）。SYSTEMとユーザーの鍵導出は、Win10のVMでSYSTEM 17件・ユーザー6件のマスターキーが開き、ChromeとEdgeの`v10`鍵が導けた
  - 論点: Win10のVMのChromeは、Cookiesが全て`v20`でflag 3を使い、EdgeはflagのないApp-Boundの鍵（ADR-0121）を使う。どちらも`v10`の値を持たない。LenovoのCookiesは`v10`だけで、`v20`を持たず、そのパスワードは未知である。Firefoxのプロファイルは2枚とも無い。`v10`の値そのものを開くことは、`v10`の値とそのパスワードの両方を持つ標本が無いため確かめていない
  - 現状: 実データでの確認に、flag 1・2を使うChrome、KSP鍵が証拠に残ったflag 3のChrome、Firefoxのプロファイル、`v10`の値とそのパスワードを持つイメージを要する。それまでは未確認として扱う
  - 再検討条件: 上のいずれかを持つイメージが得られたとき

- **ChromeのApp-Bound flag 3で、KSP鍵が証拠に無いとき**
  - 現状: Win10のVMのChromeは、封筒から取り出した内容（flagと本体）が93バイト（1＋32＋12＋32＋16）のflag 3で、構造はADR-0120どおりである。SYSTEMとユーザーの2層は開くが、flag 3が要するKSP鍵が証拠に無い。Local Serviceの`Crypto/Keys`にある鍵ファイルは1件で、鍵名が`Microsoft Connected Devices Platform device certificate`のECC P-256のデバイス証明書鍵（復号結果は`ECS2`のBCrypt鍵）である。`ProgramData/Microsoft/Crypto`にはほかに`RSA/MachineKeys`が1件、`SystemKeys`が2件あるが、ChromeのElevation Serviceが作る鍵に当たるものは、イメージ全体に無い。復号は失敗側に倒れ、値は格納せず暗号文を残し、`W_BROWSER_DECRYPTION_KEY_UNAVAILABLE`（`reason=no_ksp_key`）を記録する。読み方は鍵名では選ばず、3つのCNG鍵のストアの全ファイルを候補とし、flag 3のGCM認証で合う鍵を決める（10.11節「ChromiumのCookie・ログイン・オートフィル・カード」、ADR-0149）。このイメージには`KDBM`の鍵になる、Chromeの鍵に当たるファイルが無い。なお、ユーザーのWindows 11のホストのChrome 156では、鍵（`Google Chromekey1`）は`ProgramData/Microsoft/Crypto/SystemKeys`にあり、復号できた（BRW-072）
  - 論点: このVMでChromeがKSP鍵を作らない（またはディスクに残さない）理由は分からない（VMの構成か、Chromeの版か）
  - 再検討条件: KSP鍵が証拠に残るイメージで、3つのストアを探す今の読み方では見つからない、または復号できないと分かったとき

- **evtx_dumpの`--recover-records`で切り出したレコード**
  - 課題: evtx_dump 0.13.0の`--recover-records`は、チャンクの使われていない領域と最後のレコードの後ろからレコードを切り出し、`"recovered": true`を付けて出す。`EvtxDumpRunner`はこれを付けずに起動し、切り出したレコードは`event_timeline`に入らない。削除・上書きされたイベントの痕跡を含みうる
  - 論点: 参照イメージ（Lenovo ThinkPadのE01、EVTX 163ファイル）で、出力を`\n`だけで区切って1行1レコードとして数えた。付けない場合の85,525件（すべて正しいJSON）に対し、切り出したレコードが1,229件増えた。そのまま取り込めない理由は次のとおり
    - 76件は、文字列の中に制御文字をそのまま含み、JSONとして正しくない（要素の名前が意味の無いバイト列になっている）。改行の扱いを`\n`に限らない読み方（`\r`も区切りとみなす等）では、1件が複数の行に割れる
    - 正しいJSONの1,153件のうち994件は、同じアーティファクトの通常のレコードと`(channel, record_id)`が衝突する。`recovered`を除いて中身を比べると、647件は同じで347件は異なる（同じファイルの中に限ると758件が衝突し、530件が同じ、228件が異なる）。`event_timeline`は`(channel, record_id)`で1行を定める（10章）ため、同じものと異なるものの両方の扱いを決める必要がある
    - 1件は`System`を持たない。ファイルと別のチャネルを名乗るものもある（例: WPDのファイルからGroupPolicyのレコード）
    - 取り込むなら、別のCapabilityにするか、衝突の扱い・正しくない断片の記録・由来の示し方を決める必要がある
  - 上の数は0.13.0で測った。0.15.0で次の2つが変わったので、取り込みを検討するときは測り直す
    - 付けない通常の出力: 壊れたレコードの見出しの後も、レコードIDがチャンクの見出しの範囲にある次のレコードへ読み進め、生きているレコードとして出す（それより前はそのチャンクの残りを出さなかった）。これは`event_timeline`に入る
    - 付けた場合に加わる切り出し: 読み進めで飛ばしたレコード（ログが同じチャンクを前に使ったときのもの等）を、切り出したものとして出す。テンプレートが上書きされた断片は出さない
  - EvtxECmd 2026.11の`--rr`（チャンクの空きとクリアされたログから取り戻し、生きているレコードの写しを除き、末尾の`Recovered`列で由来を示す）も候補になる（ADR-0108の再検討条件）
  - 現状: `--recover-records`を付けない（evtx_dump 0.17.0）
  - 再検討条件: 削除・上書きされたイベントログの痕跡が調査で要る事例が出たとき

- **Amcacheのデータベースの記録の格納**
  - 課題: Windows 11 26H1以降は、Amcacheの記録がハイブの`Root\Inventory*`のキーではなく`Inventory*.db`に書かれる（3.1.5節）。抽出は取り出し、AmcacheParserは`_Databases`のCSVに書くが、Runnerは格納せず`W_AMCACHE_CSV_NOT_STORED`を記録するだけである（8章「AmcacheParserのデータベースと古い形式」）。26H1以降のホストでは、Amcacheの3つのCapabilityがほとんど空になりうる。Windows 8から上げたハイブの古い形式（`_OldFormat`）も同じく格納しない
  - 論点: `_Databases`のCSVの列をAmcacheのどのCapabilityのどの列へ写すか、ハイブの行とデータベースの行の両方があるときにどう区別・重複させるか、ほかのデータベース（`InventoryInstaller*`・`Mare`・`DeviceCensus`等）と`Metadata`の表を格納するか。AmcacheParserの公開の試験は合成のデータベースだけで、実物の標本は見つかっていない（2026-10-29）
  - 現状: 抽出して保存し、CSVはraw出力に残す。行は格納しない
  - 再検討条件: Windows 11 26H1以降の実物の`C:\Windows\AppCompat\Programs\`（VSSから写したもの）が手に入ったとき。収集のスクリプトはそのときに用意する

- **ShellBagsの「最初に開いた時刻」「最後に開いた時刻」**
  - 課題: SBECmd 2026.10は`FirstInteracted`・`LastInteracted`を出す。`shellbag_access`はこれを持たない。鍵の最終書き込み時刻（`timestamp`・`subkey_last_write`）とMRUの順位をそのまま格納し、解釈は読む側に任せている（10.5節「shellbag_access」）
  - 論点: 参照イメージ（Lenovo ThinkPadのE01、ShellBag 79件）では、`LastInteracted`はMRUの先頭の項目にだけ付き、43件のうち20件は格納している`timestamp`と同じ値だった。`FirstInteracted`は子を持たない項目にだけ付き、格納している時刻と一致しないものもある（39件のうち22件）。SBECmdがどの鍵のどの時刻から推定しているかは確かめていない
  - 現状: 格納しない。読む側は`timestamp`・`subkey_last_write`・`mru_position`から同じ種類の推定ができる
  - 再検討条件: 調査でこれらの推定値が要る事例が出たとき。そのときにSBECmdの推定の規則を確かめる

- **NTDS.ditの解析と、ADTimeline相当のタイムライン（2026-11-25追加）**
  - 課題: ドメインコントローラーのNTDS.ditを解析しない。利用者は、NTDS.ditからADTimeline（ANSSI-FR/ADTimeline、GPL-3.0）と同等の出力を出す計画を持つ（2026-11-25。今は着手しない）
  - ADTimelineの作り（READMEによる）: タイムラインの元はオブジェクトのレプリケーションのメタデータで、属性ごとに最後の変更の時刻（`ftimeLastOriginatingChange`、UTC）・版（`dwVersion`、変更のたびに増える）・変更元のDCとUSNを持つ。グループの`member`は、メンバーごとの追加・削除の時刻を持つ。出力の`timeline_<ドメインのFQDN>.csv`（区切りは`;`）の列は`Name`・`pszAttributeName`・`dwVersion`・`DN`・`WhenCreated`・`ObjectClass`・`ObjectCategory`・`SamAccountName`・`SID`・`usnOriginatingChange`・`pszLastOriginatingDsaDN`・`uuidLastOriginatingDsaInvocationID`・`usnLocalChange`・`Member`・`ftimeCreated`・`ftimeDeleted`（後の3つは`member`だけ）。各属性の最後の変更だけで、履歴の全体ではない。対象はAdminSDHolder、`AdminCount=1`のアカウント、GPO、信頼関係、DC、委任、SPN、Exchange・PKIの関係等に絞ったオブジェクトである。オフラインでは、Windows ServerにAD LDSを入れ、`dsamain.exe`でNTDS.ditをLDAPとして開いて読む（取得元と同じ版のサーバーが要る）
  - 今使えるもの: ESEの32 KiBのページ（Windows Server 2025のNTDS.dit。`itagState`の下位12ビットがタグ数、上位4ビットが予約）は、dissect.database（1.1）と`ese_replay`の両方が扱い、WebCacheの32 KiBのページで試験している（14章 ESE-007）。dissect.databaseの`ese.ntds`はオブジェクト・スキーマ・PEK・セキュリティ記述子を読むが、レプリケーションのメタデータ（`replPropertyMetaData`）とリンクの値のメタデータを解く処理は、ソースを検索した範囲では見当たらない（2026-11-25）
  - 論点: アーティファクトの型と抽出（NTDS.ditとトランザクションログ、PEKを解くためのSYSTEMハイブ）。レプリケーションのメタデータとリンクの値のメタデータを自前で解くか。Capabilityの持ち方（属性の変更の1件を1行とし、オブジェクトの属性を別のCapabilityにするか）。ADTimelineの対象の絞り込みに倣うか、すべてのオブジェクトを出して読む側（調査ガイド）で絞るか（Runnerはデータをあるがままに出す方針）。資格情報（PEKで解くハッシュ等）を出すか（出せるものはすべて出す方針との関係）。Windows Server 2025のNTDS.ditで報告された、リーフページの鎖の中の0で埋めたページ（Zennの記事「Rust製 NTDS.dit オフラインフォレンジックツール「Poneglyph」を作った」、2026-02-21）を、dissect.databaseが同じく困るか。ADTimelineのコードは借りず、出力の形だけを合わせる（GPL-3.0）。SplunkのアプリSA-ADTimelineのダッシュボードの観点（ACLの変更、DCShadowの検知等）は、調査ガイドの題材になる
  - 既存のツールの機能（Poneglyphの記事の「既存ツールとの比較」の表。記事の筆者の調べで、2026-02-21の公開時点。Poneglyph・Impacketの`secretsdump`・DSInternals・SharpHoundの順に対応を書く）:
    - 言語: Rust・Python・C#（.NET）・C#（.NET）。外部依存: なし・Python 3・PowerShell 5以上・.NET 4以上
    - オフライン解析: 対応・対応・対応・非対応
    - Windows Server 2025（32 KiBのページ）: 対応・非対応・非対応・該当なし
    - ハッシュの復号: 対応・対応・対応・非対応（PoneglyphはSYSTEMハイブのブートキーからPEKを解き、NT・LMのハッシュをhashcat・john・pwdumpの形で出す）
    - BloodHoundの出力: CE v5・非対応・非対応・CE v5（PoneglyphはオフラインのNTDS.ditから`users.json`・`groups.json`・`computers.json`・`domains.json`を作る）
    - 削除したオブジェクトの復元: 対応・非対応・一部・非対応（Poneglyphは`isDeleted`が真のオブジェクトを`groupType`・`userAccountControl`・`sAMAccountType`で分類し、名前の`DEL:`の接尾辞を除く）
    - 異常の検知: 14の規則・非対応・一部・非対応（PoneglyphはAS-REP Roast・Kerberoastの対象、制約なしの委任、DCSyncの権利を持つ管理者でないアカウント、SID History、Shadow Credentials等を、MITRE ATT&CKの対応付きで出す）
    - DCSyncの権利の検知（ACL）: 対応・非対応・非対応・対応
    - MCP: 対応・非対応・非対応・非対応（Poneglyphは`ntds_info`・`ntds_users`・`ntds_hashes`・`ntds_objects`・`ntds_forensics`の5つのツール）
    - タイムライン: plaso互換・非対応・非対応・非対応
    - 本ツールの方針に照らすと、ハッシュの復号・削除したオブジェクト・属性と記述子は行として出せるものにあたり、異常の検知・DCSyncの権利の検知は判定にあたるため調査ガイドの側に置く候補である。BloodHoundの形式への書き出しは、他のツールへ渡す出力として別に扱う
  - 加える機能の候補（利用者、2026-11-25。Poneglyphの記事が今後の予定に挙げるもの）。どれもNTDS.ditの属性から得る。仕組みは着手するときに確かめる:
    - gMSAのパスワードの取り出し: gMSAのパスワードは`msDS-ManagedPassword`（構築属性で、NTDS.ditには保存されない）として返され、KDSのルートキー（`msKds-ProvRootKey`のオブジェクト）とアカウントの`msDS-ManagedPasswordId`から導出される。オフラインでは、この2つからパスワードを計算することになる
    - LAPSの復号: 旧LAPSの`ms-Mcs-AdmPwd`は平文の属性である。Windows LAPSは平文の`msLAPS-Password`か、暗号化した`msLAPS-EncryptedPassword`（DPAPI-NGで、承認されたグループのSIDに宛てて暗号化。DSRMのパスワードは`msLAPS-EncryptedDSRMPassword`）に書く。暗号化した値をオフラインで解くには、KDSのルートキーから鍵を導出する
    - ADCSの脆弱性の検出: 構成のパーティションにある証明書のテンプレート（`pKICertificateTemplate`。`msPKI-Certificate-Name-Flag`・`msPKI-Enrollment-Flag`・`pKIExtendedKeyUsage`・セキュリティ記述子）と、発行の設定（`pKIEnrollmentService`・`NTAuthCertificates`）から、ESC1等の誤った設定を見つける。CAのサーバーのレジストリにある設定（`EditFlags`等）はNTDS.ditに無く、それを要する種類は判定できない。検出は、ツールは行をあるがままに返してどれが不審かを判定せず、行の読み方は調査ガイドに置く方針（利用者、2026-11-15）とぶつかるため、属性と記述子を行として出し、誤った設定の見つけ方は調査ガイドに置く形が候補になる。そのときは、何を出すか（テンプレートの全属性、CAの登録の権利）を、判定を置く場所とあわせてユーザーと決める
    - gMSAとLAPSは資格情報を出す。出せるものはすべて出す方針に沿うが、KDSのルートキーからの導出をケースの外で行うか（ADR-0129のメモリイメージからの取り出しと同じ形）、Runnerの中で行うかを決める
  - 現状: 着手しない
  - 再検討条件: 着手するとき（利用者が判断する）。NTDS.ditの標本（Windows Server 2025を含む）を用意する

- **MCPサーバの一時ディレクトリを設定で変えられるようにする**
  - 現状: サーバはOSの一時ディレクトリ（`tempfile.gettempdir()`。SQLiteの一時領域は`SQLITE_TMPDIR`が設定されていればそこ）を使う。`query_registry_adhoc`はRECmdの出力先とハイブの入力用ディレクトリを、`summarize_records`は集約の一時領域をそこへ置く。小さい`/tmp`（tmpfs）が満杯になると、これらは`E_DISK_FULL`（`details.location=temp`）で失敗する。運用者はOSの`TMPDIR`でサーバを起動すれば一時ディレクトリを移せるが、サーバの設定には現れない（ADR-0214）
  - 論点: `mcp.temp_dir`のような設定項目にするか。設けるなら、RECmdの出力先・ハイブの入力用ディレクトリ・SQLiteの一時領域・子プロセスの環境変数のどこまでを動かすか、起動時に書けることと空きを確かめるか、を決める
  - 再検討条件: 一時ディレクトリの容量不足による`E_DISK_FULL`が運用で繰り返し現れる、または運用者が`TMPDIR`の指定を漏らす事故が続く段階

- **`details`の中の値による絞り込みと集計（2026-11-27追加）**
  - 課題: `event_timeline`の`details`（イベントの`EventData`等のJSON）の中の値は、`query_records`の`where`にも`summarize_records`の`group_by`にも使えない。`ir03-qwen1`（OpenCode＋Qwen）は、4624の`LogonType`ごとの集計を軸として作れなかったと報告した。今は、`event_id`等の列で絞ったうえで行を読み、`details`を読み手が見て数えるしかない
  - 論点: `details`の中の値をJSON Pointer等で`where`・`group_by`に書けるようにするか、よく使う値（`LogonType`・`TargetUserName`・`IpAddress`等）を列として正規化するか。前者はCapabilityごとの`details`の形に依らず使えるが、SQLiteのJSONの関数での絞り込みは索引が効かず遅くなりうる。後者は10章の列を増やし、イベントの種類ごとの対応表が要る。どちらも`filterable`・`summarizable_fields`（08章）の宣言の仕方に及ぶ
  - 現状: キーを指定しない値への部分一致（`contains`・`not_contains`）だけを`query_records`で受け付ける（`docs/mcp/02-query-contract.md`「`details`の値への部分一致」、ADR-0265）。項目を指定する条件と集約は対応しない
  - 再検討条件: 通し確認や運用で、`details`の特定の項目での絞り込み・集計の要望が繰り返し出たとき

- **`start_extraction`の`indeterminate`（2026-11-27追加）**
  - 観察: `ir03-guide16`（2026-11-25、別の環境）で、最初の`start_extraction`が、受理の後に初めて状態を確かめた時点（21秒後）で`indeterminate`（`started_at`・`completed_at`が無く、`W_OPERATION_LOG_WRITE_FAILED`と`E_OPERATION_RECORD_INCOMPLETE`）になり、抽出したファイルは登録されなかった。`dry_run`の後に同じ依頼をやり直すと完了した。同じ時刻にアドホックのジョブが4本動いていた
  - 原因: 確かめられていない。この応答が示すのは、開始・終了の記録も、実行中・予約中の状態も見つからなかったことだけである（`W_OPERATION_LOG_WRITE_FAILED`は`indeterminate`と判定した状態に付く）。ワーカーの起動の失敗・ログの喪失と、同時に動いていたジョブとの書き込みの競合は、どちらも仮説で、順位は付けられない。当時のサーバのログは残らず、ケースも作り直した。その環境の`/tmp`は16 GBで、2026-11-26に別の環境で起きた`/tmp`の満杯とは別の出来事である
  - 現状: 様子を見る。サーバのログはプロセスごとのファイルに残るようになった（ADR-0214）ので、次に起きたときはそのログで原因を確かめる
  - 再検討条件: 再び起きたとき

- **条件が格納値の形に当たらないときの警告（2026-12-06追加）**
  - 観察: IR04の通し確認（2026-12-05）で、`usn_journal`の`update_reasons`に、格納値の`FileCreate`ではなく`FILE_CREATE`・`RENAME_NEW`を渡して0件となり、警告も無かった（1回）。拡張子の列の点の有無による同じ空振りは、格納値を点なしにして解き（ADR-0239）、点付きの値を渡した0件には列を限った警告を付けた（ADR-0243）
  - 論点: 結果が0件のとき、値の種類の少ない列（`summarizable_fields`）の条件を1つずつ確かめ、どの格納値にも当たらない条件の列を警告で示し、`summarize_records`で格納値を見るよう促すか。0件の結果ごとに条件の数だけ問い合わせが増える。設けるなら、特定のCapabilityの列ではなく、どのCapabilityにも効く一般の仕組みとする
  - 現状: 対応しない。値の形は、調査ガイドのとおり少ない行で確かめる
  - 再検討条件: 通し確認や運用で、格納値の形に当たらない条件による空振りが繰り返し出たとき

- **SuperFetch（SysMain）のデータベース`Ag*.db`を自前で読む設計の調査（2026-12-07追加）**
  - 観察: IR05（Windows 7 SP1 x64）は`C:\Windows\Prefetch`に`.pf`が0件で、`Ag*.db`だけがある（`.db`の9本: `AgAppLaunch.db`・`AgRobust.db`・`AgCx_SC1.db`・`AgCx_SC4.db`・`AgGlFaultHistory.db`・`AgGlFgAppHistory.db`・`AgGlGlobalHistory.db`・`AgGlUAD_<SID>.db`・`AgGlUAD_P_<SID>.db`と、`.trx`の1本`AgCx_SC1.db.trx`）。ブラインド調査の3回は`prefetch_execution`が0件で、実行の裏付けを得られなかった。今の抽出プロファイル（`windows-default`）は`/Windows/Prefetch/*.pf`だけを`prefetch_dir`へ取り、`Ag*.db`は取らない
  - 資料と置き方: 形式は libagdb の文書「Windows SuperFetch (DB) format」（Joachim Metz。GNU FDL 1.3）が正本。SysMainView（MIT。README・サンプル）は、ヘッダーと圧縮の裏付けに読む。rewolf-superfetch-dumper はライセンスの記載が無く、README とブログ（Win7までの部分仕様）を読むだけにする。libagdb のコード（LGPL）は持ち込まない。ハッシュ関数・構造の寸法は文書から書き起こす
  - 実物との照合（IR05のディスクの`Ag*.db`の`.db` 9本と`.trx` 1本。ケースには取れていないので、ディスクから直接読んだ）:
    - 展開: `MEM0`（8バイトのヘッダー、64 KiBごとのブロック、各ブロックの先頭に圧縮サイズ4バイト）の7本（`AgCx_SC1`・`AgCx_SC4`・`AgGlFaultHistory`・`AgGlFgAppHistory`・`AgGlGlobalHistory`・`AgGlUAD_P_<SID>`・`AgGlUAD_<SID>`）は、ADR-0030の`_lzxpress_huffman_decompress`で全て展開でき、展開後の大きさがヘッダーの値とちょうど一致した（0.65〜10.8 MB）。`AgAppLaunch.db`・`AgRobust.db`の2本は圧縮されていない。`.trx`は試していない。Windows 10の`MAM\x84`（12バイトのヘッダー、全体が1本のストリーム）は、SysMainViewのサンプル`AgCx_SC4.db`（143 KB→593 KB）を、ヘッダーの後ろから同じ展開器で展開でき、大きさとヘッダーの値が一致した。ヘッダーの3つ目の4バイト（チェックサムとされる）は確かめていない。Vista（`MEMO`、LZNT1）とWindows 8.0（`MEM\xb0`）は試料が無く、試していない
    - 構造（`AgAppLaunch.db`を除く`.db` 8本）: 展開後のファイルは、ファイルヘッダー（12バイト）、データベースのヘッダー（種類・9つの寸法・ボリューム数・ファイル数・ソース数）、ボリューム、ファイル（パス・名前のハッシュ・下位のエントリ数）の順で、寸法はlibagdbの表（Win7 64ビット）と一致した。種類1の4本（`AgGlFaultHistory`・`AgGlFgAppHistory`・`AgGlGlobalHistory`・`AgGlUAD_<SID>`。ファイルごとに24バイトの下位のエントリが`n`個）は、ボリュームとファイルを文書どおりに歩くとファイルの終わりにちょうど着く。種類11の3本のうち、ソースを持つ`AgCx_SC1`（41件）・`AgGlUAD_P_<SID>`（37件）は、ファイルの後ろのソース（88バイトの固定部の後ろに、24バイトの下位のエントリが`n`個）を歩いてちょうど着き、ソースの無い`AgCx_SC4`はファイルを歩いて着く。種類14の`AgRobust`は、ファイルのエントリの下位が全て0個（5,842件）で、その後ろに144バイトの固定部のソース234件が下位のエントリなしで並び、ちょうど着く。つまり、構造の外枠は、IR05の8本（`AgAppLaunch.db`を除く）について全て読める
    - `AgAppLaunch.db`は別の形式で、文書の対象外（文書も「別の形式か」と書く）。66件の48バイトのエントリ（実行ファイル名は11文字で切れる、プリフェッチのハッシュ、リストの前後を指す値）を持つが、334 KBの大半は0で、残りの区画の意味は分からない
  - どこまで読めるか（IR05の実測）:
    - パスの一覧: `AgGlFgAppHistory.db`（5,153ファイル）・`AgGlGlobalHistory.db`（10,072）・`AgGlFaultHistory.db`（5,714）・`AgGlUAD_<SID>.db`（8,192）・`AgRobust.db`（5,842）は、大文字のボリューム相対パスの一覧になる。`\WINDOWS\PREFETCH\CMD.EXE-4A81B364.PF`・`\WINDOWS\SYSTEM32\WSCRIPT.EXE`・Chromeの一時ファイル等が載る。`.pf`のパスが載るのにディスクに`.pf`が0件であることは、Prefetchが消された（または別の経路で無くなった）手掛かりになる。下位のエントリ（`AgRobust`を除くIR05のデータベースで、ファイルごとに1〜80件。`AgRobust`は0件）は、ファイルの中の位置と思われる値（`0x…80`刻み）と識別子で、時刻ではない
    - 実行ファイル: `AgRobust.db`のソース234件（重複を除くと189の実行ファイル名。15文字で切れる）と、プリフェッチのハッシュ（`CMD.EXE`の`0x4a81b364`は上のパスの`CMD.EXE-4A81B364.PF`と一致した）。`WSCRIPT.EXE`・`POWERSHELL.EXE`・`CMD.EXE`・`TASKMGR.EXE`・`SCHTASKS.EXE`・`BITSADMIN.EXE`・`NETSH.EXE`・`WEVTUTIL.EXE`が載り、`mimikatz`・`7.exe`・`aylmao`・`KBXHyK.vbs`は載らない（ShimCacheに載る実行ファイルが、ここに無いことは「実行していない」の根拠にならない）。`AgAppLaunch.db`にも同じ種類の名前（`POWERSHELL`・`CMD.EXE`・`TASKMGR.EXE`・`NOTEPAD++.EXE`等）が載る
    - 時刻と回数: 文書に実行時刻・実行回数の定義は無い。`AgRobust.db`のソースの`+104`・`+108`は件数らしい値、`+116`・`+120`は5.58〜5.61億の値で、単位は不明。秒と仮定し、最大値（`POWERSHELL.EXE`・`CSRSS.EXE`の約5.614億）を`AgRobust.db`の最終書き込み（2019-03-21 17:16:54 UTC）に置いたところ（この置き方は仮定で、独立の一致ではない）、最小値（約5.580億）は約39日前（2019-02-10頃）になり、このVMの使用期間（2019-01-26〜03-22）に収まった。エポックは不明で、単位・置き方とも確かめていない推測。ボリュームの作成時刻（FILETIME。IR05は2019-01-26 19:26:02 UTC）と、Windows 10のデータベースのヘッダーにあるFILETIME15個（サンプルの`AgCx_SC4.db`は2019-09〜2020-07）は読める。SANSは、時刻が実行の時刻として当てにならないと書く（SuperFetchがメモリ管理のために、起動・追跡のまとまりで記録するため）。実行の時刻・回数の裏付けには使えない
    - 版: Win7の`AgGl*`・`AgCx_SC#`・`AgGlUAD_P_`・`AgRobust`は、libagdbの64ビットのWin7の表に一致した。Windows 8以降は寸法の表が違う（libagdbの64ビットの表で、種類11は ボリューム96・ファイル56・ソース80、種類21（`AgGl*`）は96・80・88、`AgRobust`は種類14のまま。32ビットは別の値）。Windows 8.1以降は圧縮が単一ストリームの`MAM`で（ブロック長は`MEM\xb0`（Windows 8.0）の値で、`MAM`には当てはまらない）、SysMainViewは、`AgAppLaunch.db`・`AgRobust.db`・`dynrespri.7db`・`cadrespri.7db`のほかは圧縮されると書く。Windows 10のサンプルで確かめたのは展開と先頭のヘッダーまでで、ボリューム・ファイルの歩きは試していない。Windows 11の試料は手元に無い。Windows Serverは既定でSysMainが動かず、IR04のDCにも`Ag*.db`は無かった（Windows 10の試料にも`*.7db`（`dynrespri`・`cadrespri`）だけで`Ag*.db`は無く、197個の`.pf`があった）
  - 形式が不明な部分: 各構造の多くの項目（libagdbも「不明」とする）、`AgAppLaunch.db`の全体、ソースの時刻らしい値の意味とエポック、下位のエントリの中身、`.trx`、Windows 8以降のファイルとソースの項目、チェックサム
  - 設計の案（作らない場合の推奨を含む）:
    - 作るなら、1つの Capability にまとめず、行の粒度で分ける。(1) `superfetch_files`: データベース・ボリューム・ファイルごと1行（`database`・`volume_path`・`path`・`name_hash`・`entry_count`・`flags`）。調査では「そのパスにアクセスした痕跡がある」ことだけを言える（`path`・`database`で絞る）。(2) `superfetch_sources`: `AgRobust.db`・`AgCx_SC#`・`AgGlUAD_P_`のソースごと1行（`executable_name`・`prefetch_hash`・`database`・`unparsed`の生の値）。「その名前の実行の痕跡がある」ことを言える。実行回数・時刻の列は持たない
    - 実装は読み取り専用の自前のパーサ（`runners/prefetch/`と同じ ctypes と `_lzxpress_huffman_decompress`。ADR-0038・ADR-0030）で、外部ツールは要らない。Runnerは、`MEM0`・`MAM`・無圧縮を見分けて展開し、種類ごとの寸法の表に従って歩く。寸法が表に無い・歩きがファイルの終わりに着かないファイルは、読めたところまで残して`incomplete`・`errors`を返す（`prefetch.*`の「読めたところまで残す」と同じ）。不明な項目は、列を作らず`details`に書かれたままの値（符号なしの整数）で入れる（ADR-0150の方針）。時刻らしい値は、意味が確かめられるまで`details`に生の値で残す
    - 抽出は、`windows-default`に`/Windows/Prefetch/Ag*.db`だけを持つ新しい型（例: `superfetch_dir`）を足す。`.pf`の`prefetch_dir`と混ぜない（Runnerの入力型が違い、ADR-0136系の「1アーティファクト・1Runner系」を保つため）。`.trx`・`*.7db`（`dynrespri`・`cadrespri`。形式を確かめていない）は意味が不明なので取らない。ファイルは最大でも1本数MBで、`file_collection`のように追加の対象を足す必要は無い
    - 作るべきか: 作るなら、(1)・(2)の最小範囲（パスの一覧とソースの名前・ハッシュ）に限る。IR05のようにPrefetchが無く、実行の裏付けが要るホストで、名前と痕跡の有無という弱い証拠が得られる。実行時刻・回数が得られない点は変わらず、Prefetchの代わりにはならない。Windows 10・11の実物（版ごとの寸法、`MAM`の歩き）が手元に無いので、Windows 7（Vista・8.0の`MEM`系を含めて試料が無い）だけを対象にした最初の版は、別の版では`unparsed`・`E_`で返す形にする。優先度は低〜中
  - 現状: 実装しない。調査の結果として残す
  - 再検討条件: Prefetchが無いホスト（IRの試料・Windows 7）で、実行の裏付けが繰り返し要るとき。Windows 10・11の`Ag*.db`の試料が手に入り、`AgAppLaunch.db`・ソースの時刻の意味を確かめられるとき
- **ディスクイメージ以外の付随ファイル、VHDの親、E01の複数セグメントの固定データ（2026-12-11追加）**
  - 現状: `disk_image`の登録値は、リーダーが開くすべてのファイルを覆う（3.3節、ADR-0248）。次は覆わない・確かめていない
  - メモリイメージの付随ファイル（`.vmem`の`.vmss`・`.vmsn`、休止ファイルなど）をVolatilityやMemProcFSが読むか。`memory_dir`はディレクトリ型で、置かれたすべてのファイルが登録値に入るため、同じディレクトリに置いてあれば覆われる。ディレクトリの外から読むものがあるかは未確認
  - `.vhd`の差分ディスクの親: dissectは親を辿らないので、親があるVHDは親なしで読まれる。ギャップではないが、読めていないことを利用者に知らせる手段が無い
  - E01の複数セグメントを持つ小さな固定データがテストに無い（実イメージは数GB）。E01の集合の取得は手元の実イメージで確かめた（分割E01は`.E01`と`.E02`の両方を開く）が、CIでは確かめない
  - 再検討条件: dissectがリーダーの構築後に遅延してファイルを開くようになったとき、または他のリーダーを`disk_image`に使うとき
- **検証結果の再利用の保存先と期間（2026-12-11追加）**
  - 現状: ctime・inode・deviceが信頼できる保存先だけを再利用の対象にし（3.3節「検証結果の再利用」、ADR-0249）、WSLのdrvfsも含める。この環境で、drvfsでも内容を書き換えてmtimeを戻すとctimeが動くこと、inodeが安定していること、deviceが同じ起動の間は変わらないことを確かめた
  - 確かめていないこと: WSLの再起動（`wsl --shutdown`）を挟んで、drvfsのdeviceが変わるか。変わるなら、再起動のたびに1回、大きなファイルを読み直す（安全側。見逃しにはならない）。ネットワーク共有は対象外なので確かめていない
  - Windowsは再利用の対象外（CPythonの`st_ctime_ns`が作成時刻のため）。NTFS・ReFSの変更時刻をWindowsのAPI（`GetFileInformationByHandleEx`の`FileBasicInfo.ChangeTime`）で読めば対象にできる。実装していない
  - 再検討条件: Windowsで再利用したいとき、deviceが再起動で変わると分かったとき（deviceの代わりにマウントのsourceとinodeを使う）、保存先が不変のオブジェクト識別を持つとき、見逃しが報告されたとき

## Volatilityの固定を更新するときに確かめること

版を上げるときに、次の上流の変更が入ったかを確かめ、入っていれば対応する。

| 上流 | 確かめること |
| ---- | ------------ |
| [PR #2057](https://github.com/volatilityfoundation/volatility3/pull/2057)（`VadRegExScan`が`maxsize`を使う） | 引数`maxsize`を戻すか（ADR-0287） |
| [PR #2043](https://github.com/volatilityfoundation/volatility3/pull/2043)（偽の大きいページ。取り込み済みで未リリース） | メモリのプラグインの引数の説明の「値が検索語に合わない一致」の注意を外せるか。`vol_*`の再解析（本章「Volatilityの層が、無効な…」） |
| [Issue #2065](https://github.com/volatilityfoundation/volatility3/issues/2065)・[PR #2073](https://github.com/volatilityfoundation/volatility3/pull/2073)（`windows.statistics`の数え方と所要時間） | `vol_windows_statistics`の扱い |
| [PR #2125](https://github.com/volatilityfoundation/volatility3/pull/2125)（タスクの作成と最終実行の時刻の入れ替わり） | ADR-0252の時刻の意味の注記とテストを直す（新しいADR） |
| [PR #2131](https://github.com/volatilityfoundation/volatility3/pull/2131)（終了していないスレッドの終了時刻） | 1601年より前を欠けた値とする変換（ADR-0275）がこの列に要らなくなるか |
| [Issue #2114](https://github.com/volatilityfoundation/volatility3/issues/2114)（`max_size`が使われない） | `VadYaraScan`の引数`max_size`を戻すか（本章の該当の項） |

