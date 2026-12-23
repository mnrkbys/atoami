# メモリイメージの調べ方（memory）

Windowsのメモリイメージ（`memory_dir`）を、解析済みのCapabilityから調べる。`vol_windows_*`はVolatility 3のプラグインの行、`mpfs_*`はMemProcFSのフォレンジックモードのCSVの行で、同じイメージを別のツールが読んだものである（`mpfs_*`は同梱の設定で既定の有効で解析したときにできる。ケースにあるかは`case_id`を付けた`list_capabilities`で確かめる。付けないと次の解析の設定の答えになる）。2つの行はサーバが突き合わせていない。下の順は出発点であり、見つけたものに合わせて入れ替えてよい。注入されたコードの探し方・取り出し・文字列は`topic="memory_code"`にある。対象のプロセスをここで選んでから読む。

## エンジンの使い分け

どちらのエンジンも、相手が読めなかった値を読めることがある。欠けた値・0件は、もう片方で引くまで「無い」としない。両方で引いても、読めたページが少ないなら、行が無いことは無かった証拠にならない。下は先に引く側の目安で、片方で足りたと決めない。

- **MemProcFSを先に**: ユーザーのDLLの一覧（`mpfs_modules`。イメージによっては、Volatilityの`vol_windows_dlllist`が読めたプロセスの数がMemProcFSより大きく少ない。原因は分けていないので、`vol_windows_dlllist`も引く）、終了したプロセス（`mpfs_process`。VolatilityのPsScanにだけある終了したプロセスもあり、互いに全部は含まない。両方を引いて和を取る）、通信の所有プロセス（`mpfs_net`）、アンロードされたモジュール（`mpfs_unloaded_modules`）、メモリ上のイベントログ（`mpfs_eventlog`・`mpfs_eventlog_data`・`mpfs_eventlog_summary`）、メモリ上の出来事の時系列（`mpfs_timeline_*`。`mpfs_timeline_all`が全種類。Volatility側に相当するものは無い）、Amcache（`mpfs_amcache_*`の7つの表）、検出の候補（`mpfs_findevil`）
- **Volatilityを先に**: スケジュールされたタスクとレジストリ（`vol_windows_registry_*`。MemProcFSはタスクが少なく、ハイブを直接引けない）、領域の詳細（`vol_windows_vadinfo`・`vol_windows_vadwalk`）、環境変数・特権・SID・セッション（`vol_windows_envars`・`vol_windows_privileges`・`vol_windows_getsids`・`vol_windows_sessions`）、コンソールのコマンド（`vol_windows_cmdscan`・`vol_windows_consoles`）、注入・隠蔽の検出（`vol_windows_malware_*`）
- **両方を読んで比べる**: コマンドライン・サービス・スレッド・ドライバ・ハンドルは同程度に読めるので、片方が欠けた行だけ補う。接続の行数はVolatilityが多いが、プールの走査の重複を含む。所有するPIDはMemProcFSの方が読めることが多い。検出の候補（`vol_windows_malware_*`と`mpfs_findevil`）は互いに補い合うので、どちらかの0件で打ち切らない。ファイルの一覧（`vol_windows_filescan`と`mpfs_files`）は一致しない。MemProcFSはパスを切り詰めることがある
- 行数の多さは情報の多さではない（Volatilityの行にはプールの走査の重複が含まれる）。比べるときはPID・名前・サービス名などのキーで数える

## 1. 何が動いていたか

- `vol_windows_pstree`で親子関係を見る。初回は`fields`を`pid`・`ppid`・`image_file_name`・`timestamp`・`time_kind`程度に絞る。同じPIDが2行あるのは、`create_time`と`exit_time`の行である（終了したプロセス）
- 親子関係の不自然さから対象を選ぶ。例: 常駐のアプリケーションやOfficeがシェル（`cmd.exe`・`powershell.exe`）や`mshta.exe`・`rundll32.exe`を起動している、システムのプロセスの親が本来のものと違う、ユーザーのディレクトリから動いている
- `vol_windows_cmdline`で引数を見る（`where`で`pid`を`in`に）。終了したプロセスの引数は残っていないことが多い。動いているプロセスでも`args`がnullのことがある。`fields`に`details`を含めて`details.absent.args`が`Unreadable`なら、Volatilityが引数を読めなかったことを示す（原因の一例は、引数を持つページがメモリにもページファイルにも無いこと）。引数はプロセス作成のイベント（4688）やPowerShellのスクリプトブロック（4104）で補う。Prefetchは実行の裏付けにとどまり、引数は分からない。引数が無かったとは書かない
- `vol_windows_processes`はPsListとPsScanの行を持つ。PsScanにだけあるプロセスは、終了したか、リストから外されたものである。`mpfs_process`は終了したプロセスの行も持ち、PsScanに無いものが載ることがある（終了を表す列は`list_capabilities`で確かめる）。両方を引く。`vol_windows_malware_psxview`は複数の列挙方法での見え方を並べる
- 通信は`vol_windows_connections`（NetScan・NetStat）と`mpfs_net`の両方を引く。所有するPIDは`mpfs_net`の方が読めることが多いので、持ち主は`mpfs_net`を先に見て、`vol_windows_connections`の行で補う（行数はNetScanが多い）。外部のアドレス・ポートを見る。PID・所有者・作成時刻が読めない行もある。読める値（ポート・通信先）は、プロセスや注入されたコードの中の文字列と照らす手がかりになる。結び付ける根拠が無ければ、所有者は不明とする
- `vol_windows_connections`でPID・所有者が読めない接続は、`mpfs_net`で同じ通信先（`dst_addr`・`dst_port`）と送信元のポート（`src_port`）の行を引き、`pid`・`process`・`time`を見る。Volatilityが読めなかった持ち主をMemProcFSが読めることがある。プロセスの一覧と時刻は`mpfs_process`にもある

## 2. 永続化と実行の痕跡

メモリの中のレジストリ・タスク等も行になっている: `vol_windows_registry_scheduled_tasks`・`vol_windows_svcscan`・`vol_windows_registry_userassist`・`vol_windows_shimcachemem`・`vol_windows_registry_amcache`。`vol_windows_registry_printkey`は各ハイブのルートの直下だけを持つ（`class_scoped`）ため、それより深いキーが無いことの根拠にはならない。深いキー（`Software\Microsoft\Windows\CurrentVersion\Run`等）を見たいときは、アドホックの`windows.registry.printkey.PrintKey`を使う。`key`はハイブの根からのパスで、`offset`（`vol_windows_registry_hivelist`の`offset`）を渡せばそのハイブだけを読み、省略すれば全ハイブを読む。`recurse`は`key`か`offset`と一緒に渡す。**キーが無かったことと、ハイブのページがメモリに無く読めなかったことは、同じ形の行（`key`が`<ハイブ>\<key>`で他の列が欠けた行）になる。** 値を持つ行が無いことは、キーや値が無かった証拠にならない。

`vol_windows_registry_userassist`の行は、`type`でキーの行（`Key`。`name`は空）と値の行（`Value`。1項目）を区別する（`Subkey`の行や、読めなかった行もありうる）。**値の行の`name`は、復号した値の名前である。プログラム（実行ファイルのパス、アプリケーションの識別名）が多いが、制御用の項目（`UEME_CTLSESSION`等）も同じ列に入る。`path`は、その値を含むレジストリのキーのパス（`ntuser.dat\Software\Microsoft\Windows\CurrentVersion\Explorer\UserAssist\{GUID}\Count`の形）である。** プログラムで絞るときは`name`に条件を書く。`path`に条件を書くと、キーのパスを探すことになり、プログラムの名前ではない部分に当たりうる。`hive_name`は読んだハイブのファイル（利用者の`ntuser.dat`）を示す。

行になっていない変更も探せる。プロセスの中で動いたコード（スクリプトのホスト、注入されたコード）が行ったレジストリの書き込み・タスクの登録・ファイルの作成は、そのプロセスのメモリにコマンドや実行結果の文字列として残ることがある。`search_strings`でメモリイメージを、書き出した領域ならそのファイルを探す。`printkey`で見えない深いキーも、キーのパスや値の名前の一部を文字列として探せる。

`search_strings`の`offset_space`が`compressed_store`の項目は、圧縮メモリ（イメージを直接走査しても見えないページ）の文字列で、そのページを持つプロセスと仮想アドレスが`owners`に付く。`owners_total`が`owners`の件数より多ければ`list_compressed_store_owners`で残りを引く（項目の`suggested_tool`がそのまま呼べる形である）。`pid`は`memprocfs.vad_dump`・`memprocfs.yara`の`pid`（整数1つ）や`memprocfs.pe_headers`の`pid`（配列に入れる）に渡せる。`virtual_address`は`memprocfs.vad_dump`の`address`に渡すと、その領域を書き出せる。この`offset`は`memprocfs.string_owner`には渡さない。圧縮メモリのすべてが読めるわけではないので、見つからないことは否定の根拠にならない。

## 3. 資格情報を狙った動き

`lsass.exe`のメモリを読む動きは、注入されたコードの中でも行われる。次の行を突き合わせ、当てはまるプロセスを`topic="memory_code"`の手順で調べる。どれも正規のプログラム（セキュリティ製品、システムのプロセス）に現れることがあるので、プロセスの素性と合わせて読む。

- `vol_windows_handles`: `type`が`Process`で`name`が`lsass.exe`を指すハンドルと、その`granted_access`（読み取りの権限を含むか）。持ち主のPIDを見る
- `vol_windows_dlllist`・`mpfs_modules`: デバッガ・障害報告のプロセスでないのに`dbghelp.dll`・`dbgcore.dll`を読み込んでいるプロセス
- `vol_windows_privileges`: `privilege`が`SeDebugPrivilege`で、`attributes`が有効を示すプロセス
- `vol_windows_filescan`・`search_strings`: 拡張子が`.dmp`のファイルの名前・パス

メモリイメージは取得の瞬間の状態である。読み終えたハンドルは閉じられ、書き出したファイルは消されていることがある。ハンドル・特権・ファイルが見つからないことは、否定の根拠にならない。上の行のどれかに当たるプロセスに`file`の無いコードがあれば、それを`topic="memory_code"`の「2. 取り出して調べる」で確かめる。

## 読むときの注意

- スレッド・プロセスの時刻に1600年代の値が出るのは、時刻が設定されていないことを表す（例: 実行中のスレッドの終了時刻）
- 同時に動かせるVolatilityのアドホックジョブの数には、解析と書き出しを合わせてケースごとの上限がある（既定2）。`E_ADHOC_JOB_LIMIT`なら、先のジョブの完了を`get_operation_status`で待つ
- アドレスの列（`start_vpn`・`end_vpn`等）は`where`で数値として比べられる。`start_vpn`が`lte` X かつ`end_vpn`が`gte` X で、アドレスXを含む領域を引ける
- `failed`のCapability（`get_case_status`）は、そのイメージで失敗したもの（VolatilityのプラグインもMemProcFSのCSVもある）。どのRunnerのタスクかは、`get_case_status`の`results`をホスト・アーティファクト・Capability・Runnerの順にたどって見分け、そのタスクの`error_code`・`retryable`を読む。`retryable`が偽なら、再試行する前に原因を調べる（ツールの設定を直した後などは、同じ入力でも通ることがある）
