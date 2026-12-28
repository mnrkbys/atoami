# ディスク由来のアーティファクトの調べ方（windows_artifacts）

ディスクイメージから抽出したもの・収集したファイル（`evtx_dir`・`registry_dir`・`prefetch_dir`・`ntfs_metadata_dir`等）を、解析済みのCapabilityから調べる。下の順は出発点であり、見つけたものに合わせて入れ替えてよい。ディスクイメージに固有のこと（抽出の範囲、抽出しなかったファイル、未確保領域）は`topic="disk_image"`、メモリイメージもあるときは`topic="memory_and_disk"`を読む。

## 0. どのCapabilityがあるか

- `get_case_status`の行数で、どのCapabilityに行があるかを見る。0行は、そのソースが行を得なかったことであり、元のファイルが無いことではない（`detection_filtered`のソースは規則に当たらなければ0行、`registry_entries`はバッチの範囲の外を持たない）。状態・警告・`coverage`と合わせて読む
- `list_intents` → `query_by_intent`は、実行の痕跡（`program_execution`）・ブラウザの操作（`web_activity`）を複数のCapabilityにまたがって1回で引く。intentに入らないCapability（LNK・Jump List・NTFSのメタデータ・SRUM等）は個別に読む。個別に読むときは`list_capabilities`に`capability`を付けて列を確かめる。同じ意味の列でもCapabilityごとに名前が違う（例: ファイル名は`usn_journal`では`name`、`mft_entries`では`file_name`）

## 1. イベントログの読み方（ログオンとセッション）

ディスクの行は数が多い。行は`from`・`to`・`where`で、列は`fields`で絞って読む。どの時間帯を読むかは、調べる問いと、既に分かっている時刻から決める。

- `event_timeline`は2つのソースを持つ。Hayabusa（`detection_filtered`。規則に当たったイベントだけで、`level`・`rule_title`を持つ）と、evtx_dump（`full`。全イベントで、`level`・`rule_title`はnull）。`source`に渡す値は、`list_capabilities`の`sources[].source`の値（Runnerの完全修飾名。短縮名は`E_QUERY_INVALID_PARAM`になる）。`sources[].primary`は`query_records`の既定だけを表し、`summarize_records`の既定は出荷時の設定ではevtx_dumpである。どちらを読むか集計するかは、`source`を明示して決める
- イベントログは、`event_timeline`を1ページずつ読む前に、`summarize_records`で集約して全体を見る。全イベントを概観するならevtx_dumpのソースを`channel`・`event_id`で、検出規則を見るならHayabusaのソースを`level`・`rule_title`で集約する（evtx_dumpでは`rule_title`は常にnull。`channel`を省くと別のチャネルの同じ番号が混ざる）。規則に当たらないイベントは、evtx_dumpのソースを`channel`・`event_id`で引く。`source: all`では同じイベントが両方のソースから返り、件数が重なる
- Hayabusaは、1つのイベントに当たった規則の数だけ、同じイベントの行を返す。4104のスクリプトブロックのように`details`が長いイベントは、一覧を`fields`から`details`を外し`source_file`・`record_id`を残して引き、本文はHayabusaの行の`_host_id`・`_artifact_id`を`host_id`・`artifact_id`に渡して、evtx_dumpのソースから`source_file`と`record_id`で1行だけ引く（現行のログとアーカイブで`record_id`が重なることがある）
- `event_id`はイベントの種類の番号で、別のチャネルでも同じ番号が使われる。`channel`と組で絞る
- ログオンは`Security`の4624・4625・4634等、リモートデスクトップは`TerminalServices-*`のチャネル。アカウントは`subject_user`・`target_user`、接続元は`src_ip`・`src_host`、接続先は`dst_ip`・`dst_host`の列（アドレスと端末名の対。サービス名・共有名は`target_resource`）、ログオンの種類等のイベント固有の値は`details`にある。これらの列はHayabusaの行にも入るが、Hayabusaの行は規則に当たったイベントだけで、1つのイベントが当たった規則の数だけ重なる。アカウント・接続元で数える・全件を探すときは`source`にevtx_dumpを指定する
- ログオンの記録が無い操作（サービス・タスクからの実行、ログの消去の後）もある。ログオンの時刻の外にも、同じCapabilityの行がある

### 記録が無い期間（event_log_coverage）

「その期間に無かった」と言う前に、そのログがその期間の記録を持つかを確かめる。`event_log_coverage`は`.evtx` 1ファイルにつき1行で、読めたか、番号の抜けと重複、時刻の逆行、記録の間隔を持つ。上書き・消去・改ざん・途切れの判定はしない。

- 資料（`artifact_id`）ごとに一度、`channel`の条件を付けずに`source_file`・`channel`・`channel_from`・`status`・`zero_chunk_count`・`time_unknown_count`を全ページ読み、以後はそれを使う（`channel`で絞ると、複数のチャネルを持つファイル（`channel`がnull）と、空・読めない退避ファイル（`Archive-…`）を落とす）。行の有無とは別に、`event_log_coverage`と`event_timeline`（`source`にevtx_dump）の`incomplete_sources`を確かめる
- 空と言えるのは`status`が`empty`の行だけである。`read`でも欠けが無いとは限らない。`zero_chunk_count`（未使用か取り出せなかったページ）か`time_unknown_count`が1以上なら、「読めて時刻の分かる記録の中には無かった」までしか言えない
- 期間の件数と前後の時刻は`event_timeline`で読む。ファイルごとの件数は`query_records`の`count_only`に`source_file`と期間を指定し、チャネルごとには`summarize_records`で集約する。1つの資料に複数のPCの記録がありうるので、PCごとの判断には`computer`を加える
- **番号の抜けと重複を先に確かめる。** 間隔の統計は、原記録を開く区間を選ぶために使う
- **番号の抜けが無いことは、改ざんが無いことを示さない。** 記録の機能だけを止める手法では、書かれないレコードに番号も付かず、抜けが出ない。番号を振り直す手法もありうる。逆に、抜けは調べる価値が高い。`EventRecordID`はログを消去しても1に戻らないので、最初の番号が1より大きいことは、それより前の記録がファイルに無いことだけを示す
- **99%点を超えた区間というだけで欠損とみなさない。** 長い間隔は、電源断・スリープ・使っていないだけでも出る。`event_timeline`の電源の記録と照らす（Kernel-General 12/13、EventLog 6005/6006/6008、User32 1074、Kernel-Power 41、42/107、506/507（モダンスタンバイ）、Power-Troubleshooter 1）。停止の記録が無く起動だけがある長い空白のように（仮想マシンの一時停止等がありうる）、記録で説明できないものもあるので、断定しない
- **統計の役立ち方はログで違う。** Securityのように常に書かれるログでは長い間隔が目立つので、その区間の電源の記録と原記録を見る。使ったときだけ書かれるログやSystem・Applicationは普段から数時間空くので、間隔ではなく、期間内の件数、電源の記録、同じ時間帯の別のチャネル（Security等）の記録と照らす。時刻を読めたレコードが100件以下のログは99%点が最大値と同じになるので、統計は当てにしない
- 監査方針の変更（4719）、ログの消去（1102・104）、イベントログのサービスの停止（1100）は、`event_timeline`で別に調べる
- ログの最大サイズと上書きの方式（`MaxSize`・`Retention`）が必要なら`query_registry_adhoc`で読む。Security・System・ApplicationはSYSTEMの`ControlSet001\Services\EventLog\<ログ>`、ほかのチャネルはSOFTWAREの`Microsoft\Windows\CurrentVersion\WINEVT\Channels\<チャネル>`にある。`registry_entries`にあるのはチャネルが有効かどうかだけである

## 2. 何が実行されたか

- `prefetch_execution`（実行の回数と、最終の実行時刻と以前の最大7回の実行時刻。時刻ごとに別の行になり、どの時刻かは`time_kind`が示す。保持された中で最も古い時刻も初回の実行とは限らない）、`amcache_file_entries`（ファイルのハッシュとパス）、`srum_app_resource_usage`・`srum_app_timeline`（アプリケーションごとの使用量。SRUMは1時間程度ごとの集計で、時刻は使った瞬間ではない。`srum_app_resource_usage`は子を持たず、`srum_app_timeline`の子の時刻は`time_kind`で区別する（`timestamp`はプロバイダが記録を書いた時刻、`end_time`は区間の終わり）。値が得られた行では、`user_sid`が使用をアカウントに結び付ける）
- `files_loaded`は`fields`に指定して読む（数百個になり、既定は先頭100個）。`_truncated`の`/files_loaded`が総数で、`array_offset`で最後まで読む。DLL名から`.pf`を探すのは、`prefetch.files_loaded`（`topic="adhoc"`）の結果の`where.path`
- `event_timeline`のサービスの登録・プロセスの生成・PowerShellのスクリプトブロックのイベント（記録されていれば）。スクリプトの本文は`details`にある
- 実行ファイルの中身を調べるときは、ファイルを取り出してアドホックの解析（YARA・PEの情報・Detect It Easy・capa・FLOSS）を当てる（`topic="adhoc"`。抽出していないファイルは`topic="disk_image"`）

## 3. 残されたもの（永続化）

- `registry_entries`はRECmdのバッチが選んだキー・値だけを持つ。行が無いことは、キーが無いことの根拠にならない。キー・値の行は、読めた時刻ごとに行が分かれる。時刻は、キーの最終書込時刻（`time_kind`が`key_last_write_timestamp`）と、宣言済みのプラグインが書く時刻（例: `UserAssist`の最終実行は`last_executed`、`BamDam`は`execution_time`）のうち読めたものだけで、どのキー・値にも両方があるとは限らない。`from`・`to`は該当する時刻で行を選び、`order=time`は時刻の順に並べる。アップグレードの前に解析したケースは、`start_analysis`で再解析してから読む。値の中身や、バッチの外のキーは`query_registry_adhoc`で読む（`topic="evidence_access"`）。`RegDword`・`RegQword`の値（`details.ValueData`・`value_data`）は10進数で、`1298`は`0x512`である。フラグは16進に直して読む
- ディスクの`registry_entries`の`UserAssist`の行（`sub_category`が`UserAssist`）は、`value_name`がハイブに書かれたとおりのROT13の名前（ドライブ文字も`C:`が`P:`になる）である。プラグインの詳細を読めた行では、復号した名前が`details.ProgramName`にあり（実行回数も`details`）、読めなかった行は`details.ValueData`・`ValueData2`・`ValueData3`だけになる。`ProgramName`にはプログラムのほか、制御用の項目（`UEME_CTLSESSION`等。最終実行は`null`）も入る。**復号した名前は`main_name`の列にあり、`where`で引ける**（`main_name`の`eq`・`contains`・`prefix`。`list_capabilities`の`registry_entries`の`filterable`に出る）。`main_name`に当たっても実行の根拠にはならない（制御項目も入る）ので、同じ行の`RunCounter`（`details`）・`last_executed`の時刻・利用者のハイブ（`hive_path`）と合わせて読む。**`main_name`を持たない古い解析のストアに`main_name`を指定すると`E_QUERY_STORE_OUTDATED`で失敗する（0行にはならない）。`start_analysis`の`mode=force`で再解析するか、次の手順で読む。** **`details`は`fields`で取れるが、`where`の条件にできない。** `value_name`に復号した名前を書くと、書かれているROT13の文字列との比較になり、狙った行に当たらない（0行になりうる）ので、実行が無い根拠にならない。調べるときは、`sub_category`を`UserAssist`に絞り、`fields`に`value_name`・`details`・`hive_path`を指定して、ROT13の値名と復号済みの`details.ProgramName`を同じ行で読み、`hive_path`で利用者のハイブを区別する（1つの`registry_dir`に複数の`NTUSER.DAT`がありうる）。既知のプログラム名があるときは、その名前をROT13に変換して`value_name`の`contains`に書いてもよい（文字だけが変わり、`:`・`\`・`.`は変わらない。変わらない部分が別の名前に当たることもあるので、返った行の`ProgramName`で確かめる）。実行時刻は`time_kind`が`last_executed`の行の値で読む（`key_last_write_timestamp`はキーの最終書込時刻で、実行時刻ではない）。0行のときは、同じ利用者・資料で既知の行があるものを取って、列と表記を確かめる。メモリの`vol_windows_registry_userassist`では、値の行の`name`が復号済みで、これを`where`で絞る（ディスクの`main_name`に当たる）（`topic="memory"`）
- 名前が分からず時間帯から探すときは、`registry_entries`を`sub_category`・`time_kind`・`from`・`to`（UTC）で引き、`fields`に`timestamp`・`hive_path`・`value_name`・`details`を入れて、該当する利用者のハイブと`details`を読む。実行なら`sub_category`が`UserAssist`で`time_kind`が`last_executed`（見えるのは、その期間に最終実行が記録された項目だけである）、文書を開いた記録なら`Microsoft Office MRU`の`last_opened`。`sub_category`はRECmdの`Description`で、`time_kind`の意味は行の種類ごとに違う。どの`sub_category`にどの`time_kind`があるかは、`summarize_records`で`sub_category`と`time_kind`を`group_by`して確かめる。各`time_kind`が何の時刻かは`list_capabilities`の`time_kinds`で確かめる。`scope`はRECmdのプラグインで、行の`sub_category`はバッチの`Description`なので、`opened_on`・`timestamp`のようにプラグインをまたいで同じ名前の`time_kind`は、行からプラグインを特定できないとき意味を確定しない（`meaning`が`null`のものも同じ）（例: `AppCompatCache`の`modified_time`は、キャッシュが持つファイルの更新時刻で、実行時刻ではない）
- サービスはSYSTEMハイブのサービスのキーと、`event_timeline`のサービスの登録のイベントの両方で見る。WMIの永続化は`wmi_subscriptions`
- 値が別のキー・値を読んで実行する形（エンコードしたスクリプトを別の場所に置く等）は珍しくない。参照先も読む
- イベント4104のスクリプトブロックや、レジストリの値にあるエンコードされた文字列（Base64・gzip・UTF-16LE等）は、手で読み解かず`cyberchef.bake`に渡す（`topic="adhoc"`）

## 4. どのファイルが触られたか

ファイルの作成・変更・名前の変更・削除と、開かれたファイルは、次のCapabilityにある。

- `usn_journal`: ファイルの作成・名前の変更・削除の記録。`update_reasons`に理由が`|`区切りで入る（`FileCreate`・`RenameOldName`・`RenameNewName`・`FileDelete`等）。名前の変更は`RenameOldName`と`RenameNewName`の2行で、前後の名前が分かる。消えたファイルの名前もここに残る
- `lnk_access`・`jumplist_access`: ユーザーが開いたファイルとその元のパス。どのユーザーのプロファイルにあるかで、誰が開いたかが分かる
- `shellbag_access`: ユーザーが開いたフォルダ。`recycle_bin_entries`: ごみ箱へ移したファイルの元のパスと時刻。中身（`$R…`）は既定では取り出していない。中身は`$I`と同じボリュームの`/$Recycle.Bin/<sid>/<content_name>`にある。取り出すには、行の`_artifact_id`を`list_artifacts`で引き、その`derived_from`の`artifact_id`と`partition_key`を`start_extraction`の`artifact_id`と`partition`に渡す（`topic="disk_image"`）。中身がファイルなら`paths`にそのパスを、フォルダを削除した場合（中身がディレクトリ）は`/$Recycle.Bin/<sid>/<content_name>/**/*`を渡す（ディレクトリのパスだけでは何も取り出さない）。完了後、`derived_artifact_ids`の`file_collection`を`artifact_id`にして、`list_evidence_files`でファイルを確かめる。`read_evidence_file`の`path`には、中身がファイルなら先頭の`/`を付けない相対パス（`$Recycle.Bin/<sid>/<content_name>`）を、フォルダなら`list_evidence_files`が返した配下の各ファイルの`items[].path`を渡す（ディレクトリは読めない）
- `mft_entries`: ファイルのメタ情報と、削除済みのエントリ。`file_timeline`はMFTの時刻ごとの行で非常に多い。必ず時刻の範囲と`fields`で絞る
- 圧縮ファイル・別のユーザーの文書・共有フォルダへの操作は、収集と持ち出しの手がかりになる。中身が消えていても、名前と時刻は上の行に残る

## 5. どこと通信したか

- `srum_network_usage`: アプリケーションごとの送受信量（集計の区切りごと）
- ブラウザ: `ie_webcache_entries`・`chromium_*`・`firefox_*`。IE・旧Edgeのダウンロードは、`ie_webcache_entries`の`container_name`が`iedownload`の行で、元のURLは`download_url`、保存先は`download_target_path`にある（`url`の列は`iedownload:{GUID}`の形で、URLを持たない）。ダウンロードの記録が行に無いブラウザもある。行に無い値は、ブラウザのデータベースのファイルを`search_strings`で探す
- `event_timeline`のネットワーク・共有へのアクセスのイベント

## 読むときの注意

- 時刻はすべてUTC。ディスク上の時刻は書き換えられることがある（`mft_entries`の`timestomped`等）。複数の行の時刻を突き合わせる
- 量の多いCapability（`file_timeline`・`usn_journal`・`logfile_records`）は、最初に`count_only`か`summarize_records`で量を見てから読む
- 警告（読めなかったページ・ファイル）は、そのCapabilityで見えない範囲を示す。`get_case_status`で確かめる
