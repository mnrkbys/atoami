# 8. BaseRunner

全Runnerが継承する基底クラス。以下の責務を持つ。

- テンプレートメソッドパターンによるエラー処理・ステータス管理の共通化
- raw出力の保存（ツールの生出力を`raw/<runner>/`サブディレクトリに保存）
- `normalized.sqlite`の生成（Capabilityスキーマへ変換して保存。必要に応じて後段コンバートでJSONエクスポートもサポート）
- `RunContext.partition`に基づく`_partition`の一律付与（本章「DISK_IMAGEの処理方針」）

Runnerは`normalized.sqlite`のみを更新対象とし、`_meta.json`および`status.json`は更新しない。タスク完了メタ情報の確定はScheduler親プロセスが一元的に行う。

## 実行エントリポイント

Schedulerは全Runnerを同一シグネチャで起動する。ツール実行ファイルとアーティファクトの呼称はRunnerごとに異なるが、Scheduler側にRunner別のアダプタは置かない。

- `BaseRunner.run(*, context, tool_path, artifact_path)`が唯一のエントリポイント（引数はすべてキーワード専用）
- 受理する`ArtifactType`はクラス属性`supported_artifact_types`で宣言する。範囲外は`E_INPUT_UNSUPPORTED_TYPE`で拒否する
- 認識はするが未実装の`ArtifactType`（現状の`disk_image`）はクラス属性`pending_artifact_types`に理由文字列付きで宣言し、エラーメッセージへ付記する
- 型検証を通過した実行は`BaseRunner._run(context, tool_path, artifact_path)`に委譲する。各Runnerはここでツール固有の引数名へ束ねる
- **失敗は例外で通知し、そのメッセージは`E_<CATEGORY>_<DETAIL>: 詳細`の形式で始める。** Runnerは`TaskResult`を組み立てないため（本章冒頭）、`error_code`と`retryable`はこの接頭辞からWorkerが導出する（14.2節「失敗分類の導出」）。接頭辞を欠いた例外は「Runnerが想定していない失敗」として`E_TOOL_EXEC_FAILED`・`retryable=true`に丸められる

### 外部ツールの起動

外部ツールの起動は`runners/tool_exec.py`の`run_tool()`・`run_tool_to_file()`が一元的に担う。Runnerはツールのパスを先頭に置いたargvを組み立てて渡す。

- 先頭のパスが`.dll`（大文字小文字を区別しない）であれば、`tool_exec`が`tools.dotnet`を前置して`[dotnet, <.dll>, 引数...]`で起動する。`.dll`をネイティブの実行ファイルとして起動できる環境は無いためである（5章「EZ ToolsのLinuxでの実行」）
- `tools.dotnet`はSchedulerが`RunContext`で渡し、`BaseRunner.run()`が`_run()`の実行中だけ`tool_exec`へ有効にする。Runnerごとに`.dll`の分岐を持たない
- `.dll`で`tools.dotnet`が渡されていない場合は`E_CONFIG_TOOL_DOTNET_REQUIRED`、`tools.dotnet`のパスが存在しない場合は`E_TOOL_NOT_FOUND`とする。前者は`run`の開始前に5章「run時のtools必須条件」が捕らえるため、ここでの判定は防波堤である
- `.dll`を起動するときは、親の環境変数に`LC_ALL=C.UTF-8`を上書きして渡す（本章「.NETツールのカルチャ」）。それ以外のツールには親の環境変数をそのまま渡す

### EZ Toolsの終了コード

EZ Toolsは2026.10から、失敗したときに終了コード1を返す。失敗には、引数の誤り・入力が無い・出力を書けないことに加え、**入力のうち読めない（開けない）ファイルやフォルダがあったこと**を含む。RECmd（`--nl`無し）とAmcacheParserでは、ログの無いdirtyなハイブも失敗になる。壊れたファイル・空のファイル・形式の違うファイルは報告するだけで、0で終わる。読めないものがあっても、ツールは残りを処理して出力を書く（2026.10で確かめた）。

ディレクトリを走査するツール（LECmd・JLECmd・RECmd）のRunnerは、終了コード1を部分的な成功として扱う（ADR-0106）。

- 終了コード0と1は、どちらもツールの出力を読む。それ以外の終了コードは従来どおり`E_TOOL_EXEC_FAILED`とする
- 終了コード1で、Runnerが読む出力が無い場合は、タスクを`E_TOOL_OUTPUT_MISSING`で失敗させる。入力をすべて読めなかった場合と、出力を書けなかった場合がこれにあたる。0で出力が無い場合の扱いには従わない。JLECmdはジャンプリストの無い入力では0で何も書かず、それは失敗ではないが、1で何も書かないのは読めたものが1つも無いことだからである。バッチごとに起動するRECmdでは、出力の有無をバッチごとに見て、出力の無いバッチは0の場合と同じく`W_RECMD_BATCH_NO_RESULTS`とし、全バッチが空のときだけタスクを失敗させる（14章「warning code定義（RECmd Runner）」）。読めないものがあっても、どのキーにも一致しなかったバッチは出力を書かずに1で終わるためである
- 終了コード1で出力がある場合は、タスクを`completed`とし、`W_EZTOOLS_INCOMPLETE`を記録する。ツール自身が「読めなかったものがある」と判断したことの記録である。何を読めなかったかは各Runnerのwarning（`W_LECMD_ERROR`・`W_JLECMD_ERROR`・`W_RECMD_HIVE_SKIPPED`）が示す（14章「warning code定義（EZ Toolsの終了コード）」）
- 出力を書いている途中で書けなくなり、途中までの出力を残して1で終わった場合も、この規則では部分的な成功になる。出力の形からは切れ目を判定できない（本章「外部ツールの出力と空き容量」）。容量不足はWorkerの空きの確認が失敗にする
- 1つのファイルを受け取るツール（MFTECmd・AmcacheParser）のRunnerは、0以外をすべて`E_TOOL_EXEC_FAILED`とする。1はその入力を読めなかったか、出力を書けなかったことであり、部分的な結果は無い
- JLECmdRunnerは`--withDir`を付けた2回目の起動をする。2回目の失敗は`W_JLECMD_ERROR`のwarningで、タスクは1回目の結果で決まる（10章「jumplist_access」、ADR-0291）
- ツールは標準出力の写しを`<日時>_<Tool>_<版>_ConsoleLog.txt`として出力先のディレクトリ（`raw/`の下）にも書く（既定で有効な`--co`）。Runnerはこれを読まない。各Runnerが読む出力のファイル名の型には当たらず、`raw/`の他の出力と同じく残る。`W_EZTOOLS_INCOMPLETE`はこのファイルを示す

### evtx_dumpの終了コード

`evtx_dump`は0.16から、**読めなかったレコードやチャンクがあるファイル**で終了コード3を返す。読めたレコードは先に書き終えている（1は失敗、2は引数の誤り。0.15.1は同じ状況でも0だった）。EVTXのRunner（`EvtxDumpRunner`）とad-hocの`evtx_dump.records`は、3を部分的な読み取りとして扱う（ADR-0256）。

- 終了コード0と3は、どちらも出力を読む。1・2・その他は従来どおり`E_TOOL_EXEC_FAILED`とする
- Runnerは、3で終わったファイルごとに`W_EVTX_RECORDS_UNREADABLE`を1件記録し（14.2節「warning code定義（EvtxDumpRunner）」）、ツールが標準エラーへ書いた内容を`<capability>/raw/evtx_dump/<ファイル名>.jsonl.stderr.txt`（出力と同じディレクトリ）に残す。タスクは`completed`のままで、読めたレコードは他のファイルのものと一緒に格納する
- ad-hocのジョブは、3のファイルを失敗にせず、読めた行を格納する。読めなかった数はファイルのチャンクとの突き合わせ（`records.missing`）が示す（終了コードから作らない）。そのファイルは問題のあるファイルとして数え（`coverage.summary.with_problems`、`W_ADHOC_INPUT_INCOMPLETE`）、ファイルの`tool_exit_code`は`3`で、`tool_messages[]`の先頭が`evtx_dump exited with code 3: some records or chunks could not be read`、続けてツール自身の行になる
- `EvtxDumpRunner.runner_version`は6である。6は`event_timeline`の送信元・宛先の列と`target_resource`である（ADR-0267）。5では、完全なログの行は変わらないが、壊れたログは0.15より多くのレコードを返す（切り詰めたSecurity.evtxで615→653）ので、再実行で揃える（ADR-0060）

### event_log_coverage（EvtxLogCoverageRunner）

`atoami.runners.evtx.log_coverage.EvtxLogCoverageRunner`が、`evtx_dir`の`.evtx`（`EvtxDumpRunner`と同じ集め方）を1ファイルずつ読み、10.2節`event_log_coverage`の行を作る。外部ツールは`evtx_dump`で、`event_timeline`と同じ`tools.evtx_dump`を使う。

- ファイルごとに、チャンクの走査と件数の突き合わせ（`runners/files/evtx.py`の`scan`・`RecordCounter`。ad-hocの`evtx_dump.records`と共有する）と、`evtx_dump -o json --no-indent`の出力の読み取りを行う。出力は逐次に読み、レコードごとのヘッダーの番号（`Record`の行）・チャネル・番号・時刻・`Computer`だけを、ファイルごとの一時SQLite（`raw/`の下。そのファイルの行を作ったら消す）へ入れ、索引の順に読んで比べる。行はファイルを読むたびに統合へ渡す。メモリには書き込みの1バッチ分と、各列の明細の上限（100件）までを持つ（本章「ツール出力の逐次処理とメモリ」の例外を増やさない）。所要時間は本節の末尾の実測値を参照する
- ヘッダーの時刻は、件数の走査の後に署名のあるチャンクをもう一度読んでレコードヘッダーの番号と時刻を取り、一時SQLiteへ入れてヘッダーの番号で突き合わせる（10.2節「ヘッダーの時刻との比較」）。全件の時刻はメモリに持たない
- `runner_version`は2である。2はヘッダーの時刻との比較の4列を足した。1で完了したタスクは、次の`run`で作り直す（ADR-0060）
- 間隔の統計は、一時SQLiteの正規化した時刻（小数6桁の固定幅）を昇順に読む問い合わせで差を作り、百分位と最大を取る。間隔の一覧はメモリに持たない
- 1つのファイルの失敗（終了コード1・2・その他、ヘッダーが無い）は、その行の`unreadable`とし、ほかのファイルを続ける。終了コード3は`partial`とする。`unreadable`と`partial`のファイルには、1件ずつ`W_EVTX_RECORDS_UNREADABLE`を記録する（形式と標準エラーの所在は14.2節「warning code定義（EvtxDumpRunner）」）
- `evtx_dump`の出力は`event_timeline`の生出力と同じ内容なので、行を作ったら消し、終了コードが0でないときの標準エラーだけを残す。起動できないツールは、すべてのファイルを`unreadable`にせずタスクの失敗とするため、最初に`--version`を1回走らせる
- 出力を消すと空きが戻り、下記「外部ツールの出力と空き容量」のWorkerの確かめを通り抜ける。ツールが戻るたびに、出力を消す前に同じ閾値で空きを確かめ、下回ればタスクを`E_DISK_FULL`で失敗させる
- `event_timeline`の行からは作らない。空のファイルと読めないファイルが行に現れず、Capabilityの間に順序の依存ができるためである。`evtx_dump`をもう1回走らせる費用は、IR04の266ファイル（101 MB、126,259件）で集計を含めて4.3秒である（試作は1.7秒。ヘッダーの時刻との比較を足す前の値）。比較を足した後は2台の合計で4.3〜4.5秒で、足す前との差は測定の揺れの範囲である

### 外部ツールの出力と空き容量

外部ツールは書き込めなくなっても終了コード0で終わることがある（MFTECmdで確認）。JSON Lines・CSV・TSVには終わりの印が無く、行の境目で切れた出力は書式からは完全な出力と区別できない。そこでWorkerは、Runnerが戻った後（成功・失敗とも）にCapabilityディレクトリのあるファイルシステムの空きを確かめ、16 MiB未満ならタスクを`E_DISK_FULL`で失敗させる（14.2節「容量不足の判定」、ADR-0089）。Runnerは分岐を持たない。例外は`EvtxLogCoverageRunner`で、ファイルごとに出力を消すため、消す前に自分でも確かめる（本章「event_log_coverage（EvtxLogCoverageRunner）」）。

- 成功として戻ったRunnerがコミットした行は残るが、タスクは失敗として記録され、完了マーカーは`failed`になる。読み手は`W_QUERY_SOURCE_NOT_COMPLETED`を受け、次の差分実行が再実行する
- 空きがほとんど無い状態では、出力が完全でも失敗になる。空きを作って再実行すれば解消する
- 戻る前に自分の一時ファイルを消すRunner（pstrings）では空きが戻り、見逃しうる。容量不足で止まったツールの多くは0以外で終わるため、その場合はタスクが失敗する

実行前の`raw/`出力の除去（11.1節「`run`実行時の前提」）に失敗した場合、Workerはタスクを`E_RAW_WRITE_FAILED`（容量不足なら`E_DISK_FULL`）で失敗させ、Runnerを起動しない。

### .NETツールのカルチャ

EZ Tools（.NET）は、日時の列を実行時のカルチャで書く。`yyyy-MM-dd HH:mm:ss.fffffff`のように書式を固定した列でも、年はカルチャの暦で数え、`:`はカルチャの時刻の区切りに置き換わる。タイ語では`2569-07-05 23:30:22…`（仏暦）、フィンランド語では`2026-07-05 23.30.22…`になる。前者は別の年として解釈できてしまうため、誤った時刻が正規化結果に入る。後者は解釈できず、時刻を持たない行としてRunnerが捨てる。どちらも警告なしに起こるため、時刻の区切りは書式で、暦は実行環境で固定する。

- **書式**: EZ Tools（RECmd・LECmd・JLECmd・MFTECmd・AmcacheParser）は`--dt "yyyy-MM-dd HH':'mm':'ss.fffffffK"`を付けて起動し、`--mp`は付けない。引用符で囲んだ`:`は、カルチャの区切りに置き換わらず文字としてそのまま出る。`--mp`は`--dt`を無視してツール自身の書式（引用符の無い`HH:mm:ss.fffffff`）を使うため、付けると区切りが再びカルチャに従う。秒未満は`--mp`と同じ7桁が出る
  - 末尾の`K`は、値が持つオフセットをそのまま書く（例: `2026-07-14 00:36:26.2774180+00:00`）。値がUTCであることが出力から分かり、Runnerの時刻の正規化はオフセットを解釈してUTCへそろえる。値に関係なく文字の`Z`を書き足す書式は採らない。現地時刻の値があった場合に、それをUTCと偽って表示するためである（ADR-0033）
  - 効くのは、日時をこの書式で文字列にする出力である。JLECmd・AmcacheParserのCSVの全時刻列、RECmdの`LastWriteTimestamp`とプラグインの解析結果の日時の項目（どちらもInvariantカルチャで書かれる）、RECmdが自ら値を日時へ変換した`ValueData`がこれに当たる
  - LECmdのJSONは`o`（ラウンドトリップ）書式、MFTECmdのJSONはISO 8601で書かれ、`--dt`は効かない。どちらもカルチャの影響を受けない。規則をツールごとに分けないために同じ引数を渡す
  - RECmdのプラグインが自ら文字列にする値（ETWの`LastWriteTimestamp`、PidlMRUの`Details`等）と、`ValueData`〜`ValueData3`の自由文に含まれる日時（`Created on:`・`Timestamp:`等）には`--dt`が効かず、時刻の区切りもカルチャに従う。Runnerはこれらを解釈しない（10章「registry_entries」）
- **暦（Linux）**: `--dt`は暦を変えない（`yyyy`はカルチャの暦で数える）。`.dll`の起動時に`LC_ALL=C.UTF-8`を渡す。Linuxの.NETは`LC_ALL`・`LC_MESSAGES`・`LANG`の順にカルチャを決める（`LC_TIME`は読まない）。`C.UTF-8`はInvariantカルチャ（西暦・`:`区切り）に対応する。ICUは有効なままであり、5章「EZ ToolsのLinuxでの実行」が使わないとしたICU無しのモードとは別物である
- **暦（Windows）**: .NETはカルチャを環境変数ではなく、Windowsユーザーの地域設定から決める。ユーザーが変更した書式と暦もこれに含まれる。外から固定する手段は無い。そこでSchedulerは、EZ Toolsのタスク（ツールのキーが`recmd`・`lecmd`・`jlecmd`・`mftecmd`・`amcache_parser`のいずれか）を含む`run`の開始前に、ユーザー既定のロケールの暦を調べ、西暦でなければ`E_SYSTEM_REGIONAL_FORMAT_UNSUPPORTED`で止める（7章「設定整合エラー（fail-fast）」）。EZ Toolsのタスクが無い`run`や、Windows以外では調べない
  - 西暦とするのは、`GetLocaleInfoEx`で読んだ`LOCALE_ICALENDARTYPE`が6種（`CAL_GREGORIAN`・`CAL_GREGORIAN_US`・`CAL_GREGORIAN_ME_FRENCH`・`CAL_GREGORIAN_ARABIC`・`CAL_GREGORIAN_XLIT_ENGLISH`・`CAL_GREGORIAN_XLIT_FRENCH`）のいずれかの場合である。.NETはこの6種に対して`GregorianCalendar`を作り、年の数え方は同じで名称の言語だけが異なる。和暦を選んだja-JP（`CAL_JAPAN`）も止める
  - ユーザーが変更した値をそのまま読む。.NETがカルチャに反映する値と同じである。ロケール名か暦を読めなかった場合も、同じコードで止める
  - メッセージには、ロケール名、暦の種類、直し方（Windowsの地域設定で暦を西暦にする）を含める
  - 時刻の区切りは調べない。上記の書式で固定されるため、`HH.mm.ss`のような地域設定でも`run`は止まらずに最後まで進む
  - 再現元は.NET 10.0.14（`dotnet/runtime`のタグ`v10.0.14`）の`src/libraries/System.Private.CoreLib/src/System/Globalization/`である。ロケール名は`CultureInfo.Windows.cs`の`GetUserDefaultLocaleName`（`LOCALE_NAME_USER_DEFAULT`の`LOCALE_SNAME`）。ユーザー設定の採用は`CultureData.Windows.cs`の`_bUseOverrides`。暦は`CalendarData.Windows.cs`の`GetCalendarsCore`と`CultureInfo.cs`の`GetCalendarInstanceRare`。.NETのこれらの実装が変わった場合は見直す（ADR-0033）。9.0.20から10.0.14への間に変わったのは`CultureInfo.cs`のカルチャ名の表への登録（`TryAdd`）だけで、暦の判定は変わらない（ADR-0105）
- 日付の区切り（`/`）・小数点・数字の字形は、Runnerが読む列に影響しない。書式では日付の区切りに`-`を、秒の後に`.`を文字としてそのまま使い、.NETは数字をネイティブの字形に置き換えない
- カルチャの書式で書かれたまま保持する文字列は、Windowsでは地域設定によって書き方が変わる（10章「registry_entries」）

## 正規化出力の永続化パターン

`BaseRunner._merge_and_export()`がCapabilityディレクトリの解決・`normalized.sqlite`への書き込み・互換JSONエクスポートを一括で担う。Runnerが差し替えるのは書き込み本体（`_merge_records()`）のみとする。選択基準の詳細は10章「Capability実装パターン」を正本とする。

- **パターンA（フラット`records`）**: 既定実装が`merge_normalized_records()`を呼ぶ。Runner側の実装は不要
- **パターンB（親子テーブル）**: `ChildTableRunner`を継承し、親テーブルの物理定義をCapabilityごとの`ChildTableSpec`として`schema.py`の`CHILD_TABLE_SPECS`に宣言する（1つのRunnerが複数のCapabilityを担ってよい）。DDL生成（`_ensure_tables()`）・1親行の書き込み（`_upsert_record()`）・接続・PRAGMA・`_source`単位削除・重複警告・スキーマ変更時のテーブル再作成・SQLite失敗のerror_codeへの変換は基底が共通化し、Runnerはいずれもオーバーライドしない

## 出力規約

各Runnerは以下の出力を生成する。`normalized.sqlite`は常に必須であり、raw出力の要否は本章「外部プロセスを持たないRunnerのraw出力規約」で定める。

| 出力              | 場所                                         | 用途                       |
| ----------------- | -------------------------------------------- | -------------------------- |
| raw出力           | `raw/<runner>/`                              | 証拠保全・将来の再パース用 |
| normalized.sqlite | `<host_id>/<artifact_id>/<capability>/` 直下 | MCPサーバーが参照する      |

- ツールがJSON出力をサポートしていない場合、Runner内部でパースして`normalized.sqlite`を生成する。後段（MCPサーバー・LLMエージェント）は生フォーマットを意識しない
- 同一Capabilityに複数Runnerを割り当てる場合、rawはRunnerごとのサブディレクトリへ出力する（例: `raw/hayabusa/`、`raw/evtx_dump/`）。この場合も出力先は当該Artifact配下の共通`normalized.sqlite`とし、各Runnerは自身の`_source`に属する行のみを更新する
- `normalized.json`は互換エクスポートとしてのみ扱い、正規成果物ではない。生成する場合も`normalized.sqlite`の生成完了後に後段コンバートで出力する。有無は実行設定（Runner実行コンテキストまたはCLIオプション）で切り替える

### Runner自身の版

各Runnerは、自身の版`runner_version`（1から始まる整数）をクラス属性として宣言する。これはRunner自身のコード・出力の版であり、同じ入力からどの行をどの値で出すかを決めるRunner側の処理すべて（ツール出力の解釈、正規化、自前の解析）を指す。外部ツールの版は含まない。**外部から読む規則ファイルの内容（次節「外部ルールのダイジェスト」の`rules_digest`）とは別物であり、混同しないこと。** `runner_version`はRunnerのコードを変えた開発者が手で上げるもの、`rules_digest`はコードを変えずに外部ファイルだけが更新されたときにSchedulerが自動で計算するものである（ADR-0131）。

- 同じ入力に対して出す行・値が変わる変更をしたときは、同じ変更で`runner_version`を1上げる。行の内容を変えない変更（性能改善、リファクタリング、警告の文言）では上げない
- Schedulerは完了時の版を`_meta.json.runners[].runner_version`へ記録し（9章「\_meta.jsonスキーマ」）、差分実行は版の異なる完了をスキップしない（7章「差分実行」）。版を上げたRunnerだけが、既存のケースの次の`run`で再実行される

### 外部ルールのダイジェスト

パッケージの外から読む規則ファイル（Runner自身のコードではなく、外部ツールの実行ファイルの隣や、このリポジトリの設定配下に置かれたファイル）を持つRunnerは、クラスメソッド`current_rules_digest(cls, *, tool_path, runner_config)`を実装へ合わせて上書きする。既定実装は常に`None`を返す。これは「Runner自身の版」の`runner_version`（Runnerのコードの版。開発者が変更のたびに手で上げる）とは別の仕組みである。`rules_digest`はRunnerのコードを変えずに外部の規則ファイルだけが更新されたときに変わるもので、Schedulerが実行のたびに自動で計算する。両者を混同しないこと。

- 戻り値は、その規則ファイル群の内容から決まる文字列（ダイジェストまたはそれに相当する識別子）か、次のいずれかで`None`とする: 宣言すべき外部ルールを持たない（既定の挙動）、または現在の値を決められない（例: gitリポジトリでない`rules/`）
- `tool_path`はこのRunnerの外部ツールの解決済みパス（外部ツールを持たないRunnerでは`Path()`）、`runner_config`は`RunContext.runner_config`と同じものを渡す
- Schedulerは`current_rules_digest()`を2つの別々の時点で呼ぶ。両者は別の呼び出しであり、同じ値を返す保証はない
  1. 差分実行のスキップ判定の中で、候補の全タスクへ一括で適用する時点（7章「差分実行」冒頭）。戻り値は記録済みの`_meta.json.runners[].rules_digest`（9章「\_meta.jsonスキーマ」）と比較するためだけに使い、この値自体を記録することはない。一致しない完了は**スキップしたうえで**警告する（7章「差分実行」「`rules_digest`の食い違い」）。`runner_version`・`host_value_digests`・`swap_files`と異なり、この食い違いは再実行を強制しない
  2. タスクが実際に実行される回では、worker自身がRunnerを呼び出す**直前**。この戻り値が、完了時に`_meta.json`へ書く`rules_digest`になる。タスクが実行を終えてからではなく、呼び出し直前の観測であることが重要である。外部ツールが規則ファイルを読んでいる最中に`update-rules`やバッチ編集が割り込んでも、worker観測の後・ツールの読み取り中という窓は検出できない残存限界であり（7章「`rules_digest`の食い違い」、ADR-0130）、タスクを終えてから改めて呼ぶ設計（投入前の値を使い回す、または完了後に読み直す）はどちらも、このRunnerの呼び出しが実際に読んだ値と異なる値を記録しうるため採らない
- `HayabusaRunner`は、`update-rules`が`rules/`を置いた場所のgitコミット（`read_rules_commit`、`atoami/runners/evtx/hayabusa.py`）をそのまま返す。コミットを読めない場合（`.git`が無い等）は`None`
- `RECmdRunner`は、設定された各バッチファイル（`DEFAULT_RECMD_BATCH`と`RunnerConfig.recmd.batches`。`resolve_batch_file`が解決する実体）の内容のSHA-256（小文字の16進）を、設定の順に「解決したファイル名」「NUL区切り」「ファイルの内容」を連ねたバイト列に対して計算する（9章「`_host_values.json`」のダイジェストと同じ、正規化してから1つのハッシュにする方式）。1つでも解決できなければ`None`

### 外部ツールの版

外部ツールを起動するRunnerは、そのツールの版を返す取得（`tool_version`）を宣言する。外部ツールを持たないRunnerは宣言しない。

- Schedulerは`run` / `reanalyze`の開始時、実行するタスクが1つ以上あるRunnerクラスごとに1回だけ版を取得し、そのRunnerのタスクすべてに同じ値を渡す。タスクごとに取得しないのは、同じツールを数十回起動するRunner（`VolatilityRunner`）で起動の時間が積み上がるためである
- 取得の方法（`--version`等の呼び方と出力の読み方）はRunnerが持つ。アドホックの問い合わせとジョブが版を取っているツール（RECmd・Volatility 3）は、同じ取得を使う
- 取得は外部ツールの起動であり、本章「timeout契約」のタスクの上限ではなく30秒の上限で止める。取得できなかった（起動できない・上限を超えた・出力を読めない）場合は`None`とし、タスクは実行する。版が分からないことはタスクの失敗の理由にしない
- 値は`status.json`の`TaskResult.tool_version`（3.4節）と、`_meta.json`の`runners[].tool_version`（9章）に記録する。差分実行の判定には使わない。ツールの版だけが変わっても再実行しないのは、同じ入力から出る行が変わるかどうかを版の文字列からは決められないためである（Runnerの出力が変わる変更は`runner_version`で表す。本章「Runner自身の版」）
- 選定の経緯はADR-0165

### ホスト共通の値

同じホストの別のアーティファクト（SOFTWAREハイブ）にある値を要するRunnerは、使うグループをクラス属性`host_value_groups`（グループ名の並び）で宣言する。Schedulerは実行前に作った`_host_values.json`（7章「ホスト共通の値の構築」、9章）から、宣言したグループだけを`RunContext.host_values`で渡す。Runnerはこのファイルも、他のアーティファクトも読まない。判断の経緯はADR-0075。

- `RunContext.host_values`は、グループ名から`entries`（キー→値）と`conflicts`（食い違いで外したキーの集合）への対応である。キーと値の形は10章「ホスト共通の値による名前」が定める
- Runnerは値から得た名前を元の識別子の隣の別のカラムに書き、元の値は変えない（10章「ホスト共通の値による名前」）
- 引いたキーが`conflicts`にあれば、そのキーは無いものとして扱い、`W_HOST_VALUE_CONFLICT`を記録する（14.2節「warning code定義（ホスト共通の値）」）。キーが`entries`にも`conflicts`にも無いことはwarningにしない
- Schedulerは完了時に、渡したグループのダイジェストを`_meta.json.runners[].host_value_digests`へ記録する（9章「\_meta.jsonスキーマ」）。差分実行はダイジェストの異なる完了をスキップしない（7章「差分実行」）。値が変わったホストでは、そのグループを宣言したRunnerだけが次の`run`で再実行される。値の変化は判定規則の変更ではないため、`runner_version`は上げない
- `host_value_groups`を変える変更は行の値を変えるため、同じ変更で`runner_version`を上げる

| Runner                 | `host_value_groups`                |
| ---------------------- | ---------------------------------- |
| `SrumRunner`           | `srum_extensions`・`wlan_profiles` |
| `SrumChildTableRunner` | `wlan_profiles`                    |
| `ShellBagRunner`       | `shell_folders`・`known_folders`   |

### 内製Runnerのキャンセル検出

外部ツールを待たない内製Runner（`required_tool_key`が`None`のRunner）は、7章「検出経路」のツール待機中の検出点を通らない。キャンセル要求を観測するため、次の検出点を設ける（ADR-0163）。いずれも`current_operation_canceled()`（要求の有無を、時間の下限を設けて確認する）を使い、検出したら`E_CANCELED_BY_USER: cancellation requested while <処理>`のメッセージで`RuntimeError`を送出する。ワーカーは`E_CANCELED_`で始まるメッセージを`canceled`のタスク結果にする（既存の写像）ため、新しいコードは設けない。

- **共通の検出点（`BaseRunner`・`ChildTableRunner`）**: `run`が`_run`を呼ぶ直前（最初の行の前）、パターンAのマージとパターンBのマージの行ごと、各マージのコミットの直前。取り込む行を引く側のループにあるため、行を遅延して作るRunner（generatorを`incoming`に渡すもの）は、それだけで行の間の処理1つ分ごとに止まる。マージの途中で検出すると、トランザクションが巻き戻り、前回の行はそのまま残り、`_meta.json`の完了マーカーは書かれない（7章「部分出力の扱い」）
- **内製パーサの境界**: 最初の行が出るまでに長い処理を持つ、または入力を1つずつ読む処理は、共通のヘルパー`raise_if_canceled(処理)`（`core/operation_control.py`）を、その処理の単位の先頭で呼ぶ。ESEのログ適用はコピーを作る途中でこれを送出するため、適用の途中のコピーを消してから送出し直す（完成した結果と取り違えないため）。次のRunnerと境界を置く
  - `SccaPrefetchRunner`: `.pf`ファイルごと
  - `RecycleBinRunner`・`RecentFileCacheRunner`: 管理ファイルごと
  - `BrowserRunner`・`BrowserChildTableRunner`: 読むファイル（データベース・JSON・LevelDB・キャッシュ）ごと
  - `ShellBagRunner`: ハイブごと
  - `DissectCimRunner`・`CcmRecentlyUsedAppsRunner`: リポジトリの名前空間ごと（1つの名前空間の失敗を警告にして続ける処理の外）
  - `UsnJournalRunner`・`LogFileUsnRunner`・`LogFileEventsRunner`: `$MFT`からディレクトリの表を作る走査の、読み込みブロックごと。`$J`を読む処理（上の表の構築と`usn_journal`の行）の、読み込みブロックごと
  - `LogFileRecordsRunner`・`LogFileEventsRunner`・`LogFileUsnRunner`: `$LogFile`のレコードの索引を作る走査の、ページごと
  - `SrumRunner`・`SrumChildTableRunner`・`UalRunner`・`UalChildTableRunner`・ブラウザのWebCache: ESEのトランザクションログの適用（本章「ESEのトランザクションログの適用」）の、候補のログファイルを読むごと（次のファイルを読む前）、世代ごとの完全性の検査ごと（次の世代の検査の前）、データベースのコピーを作る前、およびログの適用の途中。適用の結果を共有の記録（`replay.json`）に書く前にも確かめ、要求のあとに下した判断（適用の断念を含む）は記録せず、コピーがあれば消してから送出する。ブラウザのWebCacheは、開く処理から出るキャンセルを読み取り不能の警告に変えず、そのまま送出する
- 上のうち共通の検出点だけで足りるRunner（`SdsDescriptorRunner`・`SdsAceRunner`・`BodyfileTimelineRunner`・`VolumeInfoRunner`）は、境界を置かない。行をgeneratorで1つずつ作り、最初の行の前の処理が短いためである
- 検出点は`try/except Exception`の中に置かない。1件の失敗を警告にして続ける処理が、キャンセルを飲み込むためである
- 外部ツールを持つRunnerの、ツールの出力を読んで行にする処理も、共通の検出点で止まる
- Runnerの実行に時間の上限は設けず、強制終了もしない。検出点の間の処理が戻らないRunnerは、このキャンセルでは止まらない（ADR-0163）

### 外部プロセスを持たないRunnerのraw出力規約

raw出力の目的は「そのRunnerが無くなっても、証跡から同じ情報へ到達できる状態を保つ」ことにある。外部ツールを起動するRunnerではツールの生出力がそれを担うが、ライブラリ呼び出しやファイルの直接読み出しで完結するRunnerには保存すべき生出力が存在しない。この場合の要否は次の基準で判定する。

**判定基準: 入力アーティファクトだけを見て、Runnerが取り出したのと同じ情報へ到達できるか。**

| 到達できるか | raw出力 | 該当Runner                                                            | 理由                                                           |
| ------------ | ------- | --------------------------------------------------------------------- | -------------------------------------------------------------- |
| できる       | 不要    | `VolumeInfoRunner`（`$Boot`）・`SdsDescriptorRunner`・`SdsAceRunner`（`$SDS`）・`BodyfileTimelineRunner`・`ShellBagRunner`（ハイブとログ）・`RecycleBinRunner`（`$I`・`INFO2`）・`RecentFileCacheRunner`（`.bcf`）・`SrumRunner`・`SrumChildTableRunner`（`SRUDB.dat`）・`UalRunner`・`UalChildTableRunner`（UALの`.mdb`）・`BrowserRunner`・`BrowserChildTableRunner`（ブラウザのSQLite・JSON・SNSS） | raw出力は入力の複製にしかならず、証拠保全の価値を持たない      |
| できない     | 必須    | `DissectCimRunner`（CIMリポジトリ）・`SccaPrefetchRunner`（`.pf`）    | パースを経なければ内容へ到達できず、パース結果が唯一の可読形式 |

「必須」側のRunnerは、パース結果を中立形式で`raw/<パーサ名>/`へ自ら書き出す。この出力は外部ツールの生出力の代替であり、次を満たす。

- **正規化で捨てた情報を含め、パースで得た全項目を保持する。** raw出力だけから`normalized.sqlite`を再構築できることを保証の基準とする。正規化カラムへ昇格させた値の元表現（バイト列のSID、FILETIMEの生値等）も残す
- 1レコード1行のJSONLとする。走査しながら書き出せ、部分的に破損しても残りが読めるためである
- パーサライブラリのオブジェクトをそのまま埋め込まない。中立なdict・リスト・スカラーへ変換してから書き出し、ライブラリのバージョン差がraw出力の形へ波及しないようにする
- 解析対象が0件の場合も空ファイルとして生成する。ファイルの不在を「Runnerが走らなかった」と読み違えさせないためである

書き込み失敗は`E_RAW_WRITE_FAILED`とする（14.2節`STORE`カテゴリ）。

パーサライブラリへの依存は1モジュールへ閉じ、正規化ロジック側にライブラリのimportを置かない。中立形式への変換点がそのまま差し替え境界となり、正規化の単体テストが実アーティファクトなしで書けるようになる。

## timeout契約

Runnerのtimeoutは共通の一律動作ではなく、Runner別の契約として定義する。

- `timeout_seconds`はRunner/ツール別の上限値として扱う
- Schedulerは期限管理と中断要求の起点を持つが、子プロセス停止と後始末の責務はRunnerに委譲する
- timeout到達時、Runnerは起動済み子プロセスへ終了要求を送り、部分出力の扱いをRunner固有規約に従って決定する
- timeout失敗は原則として`E_TOOL_TIMEOUT`系の再試行可能失敗として扱う

## normalized.sqliteへの書き込み

**前提（フルパース方式）**: 本節の方式は、各Runnerが実行のたびに担当データを毎回最初からフルパースする（増分・差分パースを行わない）ことを前提とする。EZ Tools（LECmd/JLECmd/RECmd/AmcacheParser）はすべてこの前提を満たす。増分解析に対応したツールを組み込む場合は本方式をそのまま適用できないため個別に検討する（12章）。

### 書き込み方式（WAL + トランザクション）

`normalized.sqlite`は`journal_mode=WAL`で運用する。Runnerによる更新は、tmpファイル経由のatomic renameではなく単一のSQLiteトランザクション内で完結させる。

1. `normalized.sqlite`に接続し、`PRAGMA journal_mode=WAL`（未設定の場合）と`PRAGMA busy_timeout=5000`（既定5秒、調整可）を設定する
2. トランザクションを開始する（`BEGIN IMMEDIATE`）。既定のdeferredトランザクションは読み取りで開始して最初の書き込みで昇格するため、WALではこの昇格が競合したときに`SQLITE_BUSY_SNAPSHOT`となりbusy handlerが呼ばれない。すなわち本節「契約違反の検出」が定める`busy_timeout`超過という判定条件が成立しない。`BEGIN IMMEDIATE`は最初から書き込みロックを取得するため、`busy_timeout`が規定どおりに働く。スキーマ確認とテーブル再作成（本節「スキーマ変更時のテーブル再作成」）も同一トランザクションに含め、マージが失敗したときにスキーマ移行だけが確定して残らないようにする
3. 自身の`_source`に属する既存行を削除する（例: `DELETE FROM records WHERE _source = ?`。親子構造の場合は後述のカスケード削除手順に従う）
4. ツール出力から得た新規レコードを挿入する（`INSERT`。UNIQUE制約の扱いは次項）
5. **ストア世代カウンタを進める**（後述）
6. コミットする（`COMMIT`）

### ストア世代カウンタ

各`normalized.sqlite`は自身の世代カウンタを`PRAGMA user_version`として保持する。Runnerは
**手順5として同一トランザクション内で**これを1つ進める。一度も書かれていないストアは0を返す。

**行を可視にするコミットと、カウンタを進めるコミットは同一である。** これが唯一の要件であり、
トランザクションの外で進めてはならない。外に置くと、コミットとカウンタ更新の間で中断した実行が
「新しい行を古い世代のまま公開する」状態を残し、読み手はカウンタの一致を「何も変わっていない」
証拠として受け取る。

必要な理由は読み取り側にある。MCPの参照系は複数ストアを束ねて読み、その前後で変化が無いことを
確認する（`docs/mcp/02-query-contract.md`「参加ストアの世代指紋」）。**`_meta.json`はその確認に使えない。**
7章「障害時の扱い」は`normalized.sqlite`の更新成功後に`_meta.json`の更新が失敗する経路を認めており
（`E_META_SYNC_FAILED`）、その場合は行だけが差し替わって完了マーカーは動かない。
ストアの内側にカウンタを置けば、マーカーの同期がどう失敗しようと行の変化は観測できる。

テーブルではなく`PRAGMA user_version`を用いるのは、カウンタの役目が**行の並びを変えずに行の変化を
述べること**だからである。テーブルを足すとストアのページ構成が変わり、ページ単位の破損検証
（7章「完了マーカーの検証」）が対象とする領域も動く。

`synchronous`は`NORMAL`を採用する。`normalized.sqlite`は`raw/`（一次証跡）から常に再構築可能な副次成果物であり、クラッシュ時に直近コミットを失っても当該Runnerタスクの再実行で復旧できるため、`FULL`より高速な`NORMAL`を許容する。

**同一Capabilityグループ内の直列実行への依存**: 上記手順はアプリケーション側の排他ロック（旧`normalized.lock`）を用いず、7章「並列化の方針」の直列実行契約に依存する。契約が守られている限り同一ファイルへの複数プロセスからの同時書き込みは発生せず、SQLiteのトランザクションのみで整合性が保たれる。

**契約違反の検出**: `PRAGMA busy_timeout`を超えてロック取得できない場合（＝理論上発生しないはずの同時書き込み）は、直列実行契約が破られた想定外障害として`error_code=E_STORE_SERIALIZATION_CONTRACT_VIOLATION`・`retryable=false`で当該タスクを失敗させる（14.2節。`STORE`カテゴリの例外的コード）。

**その他のSQLite失敗の分類**: ロック以外の`sqlite3.DatabaseError`（DBファイル破損・I/O失敗等）は`E_NORMALIZED_WRITE_FAILED`（14.2節`STORE`カテゴリ）へ変換する。接頭辞を欠いたまま送出すると`E_TOOL_EXEC_FAILED`へ丸められ、ストア側の障害を外部ツールの実行失敗として記録してしまうためである。変換は`normalized_db_connection()`が一括で行い、Runner側に分岐を持たせない。

**スキーマ変更時のテーブル再作成**: `CREATE TABLE IF NOT EXISTS`・`CREATE UNIQUE INDEX IF NOT EXISTS`は既存オブジェクトに対して何もしない。このためスキーマ変更前に作成された`normalized.sqlite`は古い定義のまま残り、カラム追加であれば以降のマージが存在しないカラムを指定して失敗し、UNIQUEキーの変更であれば旧キーのインデックスが新キーで分離したはずの行を黙って潰す。したがって各マージは書き込み前に現行スキーマとの一致を確認し、不一致であればテーブルを再作成する。

- パターンA: `records`を正準カラム順で再構築し、既存行を引き継ぐ（他Runnerの`_source`行が同居しうるため）。UNIQUEインデックスはキーが変わっていれば張り直す。改名・追加したカラムは、引き継いだ行では`NULL`になり、旧名のカラムの値は落ちる（`details`の生値は残る）。引き継がれた行のRunnerが版違いのまま再実行されていない間、ストアは新しいカラムを持つため`E_QUERY_STORE_OUTDATED`にならない（`event_timeline`の例はADR-0267）。行の出所のカラム（`_host_id`・`_artifact_id`・`_source`）を欠く`records`は、出所の分からない行として引き継ぐことになるので、何も変えずに`E_NORMALIZED_WRITE_FAILED`で失敗する
- パターンB: 親テーブルと`records`を、他の`_source`の行を引き継いで再構築する（ADR-0162）。判定には`sqlite_master`が保持する実DDLを用い、`_ensure_tables()`をスクラッチDBへ適用して得た現行DDLと照合する。カラム追加・UNIQUEキーの変更のいずれもこの1つの比較で検出できる。照合の結果が一致しなければ、次の順で再構築する。すべて、マージのトランザクション（`BEGIN IMMEDIATE`）の中で行う
  1. 2つのテーブルのインデックスをすべて外す（インデックス名はデータベース全体で一意で、名前の変更では移らない。残すと、同じ名前の`CREATE INDEX IF NOT EXISTS`が何もせず、新しいテーブルにインデックスが付かない）
  2. 親テーブルを`<親テーブル>_rebuild_src`、`records`を`records_rebuild_src`へ名前を変更し、`_ensure_tables()`で新しい定義のテーブルとインデックスを作る
  3. 親行を、旧と新の両方にあるカラムについて引き継ぐ。`id`は変えない（子の`records`のリンクを張り直さないため）。旧にだけあるカラムは捨て、新にだけあるカラムは`NULL`とする（観測していない値を、宣言の`absent`で作らない）。子の`records`も同じ規則で引き継ぎ、親行が引き継がれた子だけを移す
  4. 旧テーブルを`records`、親の順に破棄する
  - **実行中のRunner自身の`_source`の行は引き継がない。** この実行が書き直すためである
  - **新しいUNIQUEキーに違反する親行は引き継がない。** `id`の順に`INSERT OR IGNORE`し、先に入った行が残る。引き継がれなかった親行の子も移さない。キーを狭めたときにだけ起こる。同梱のUNIQUEインデックスはすべて`_source`を含むため、`_source`をまたいで衝突することはなく、衝突は同じ`_source`の中の行同士に限られる。引き継がれなかった行は`_source`ごとに数え、`W_STORE_ROWS_NOT_CARRIED`を1件ずつ記録する（14.2節）
  - テーブルは、置き換えの行を書き終えるまで破棄しない。途中の失敗は、マージのトランザクションごと巻き戻り、元のストアは変わらない。各Runnerの`_meta.json`のマーカーは再構築では変えない。引き継がれなかった行があるソースは、次の`run`の差分判定で`source_record_count`が合わなくなり、再実行される（7章「差分実行」）。カラムが加わった場合は、必要なカラムが無いストアを差分判定が検出し（本節・7章）、同じ実行のうちに他のRunnerも再実行される
  - 型の変更は、SQLiteの型親和性による変換に任せる。`NOT NULL`・`CHECK`・外部キーの追加は宣言に無い（`ChildTableSpec`は生成しない）ため、扱わない

**WALサイドカーファイルの扱い**: WALモードでは`normalized.sqlite`に加えて`normalized.sqlite-wal`・`normalized.sqlite-shm`が一時的に併存し得る。アーティファクト差し替え（4.4節）・ケース削除（4.7節）等で`normalized.sqlite`をファイル単位で移動・削除する操作の前には、`PRAGMA wal_checkpoint(TRUNCATE)`を実行してWAL内容をメインファイルへ統合する（9章・4章）。

### normalized.sqliteマージ規約

`normalized.sqlite`への書き込みは以下のルールで決定的に行い、再実行時の再現性とRunner単位のprovenanceを両立させる。

**基本方針（`_source`単位のdelete&insert）**: 各Runnerは実行のたびに自身の`_source`に属する既存行を全削除してから、当該実行で得られた全レコードを挿入し直す。ツールの出力全体をそのまま置き換えるだけでよく、差分更新・部分upsertのマージロジックは不要になる。

**UNIQUE制約の位置づけ（品質アサーション）**: UNIQUE制約は重複排除のマージ機構ではなく、「同一Runner・同一実行内で本来ありえないはずの重複」を検知する品質アサーションとして維持する。

- 制約違反となる重複行が生じた場合は`INSERT OR REPLACE`で処理を継続し、タスクは失敗させず`completed`のまま扱う
- 重複検知時はwarning code `W_STORE_DUPLICATE_RECORDS`を`TaskResult.warnings`・`operations_log.sqlite`へ記録する（該当`capability`・`_source`・重複件数を含める）。ツールのバグによる異常を可視化しつつ調査自体をブロックしないことを優先する（14.2節）
- UNIQUE制約を定義しないCapability（パターンBの各`records`）はRunner側の重複排除ロジックで検知し、同じwarningを記録する。意味的な一意キーの定義が難しいためDBレベル制約を設けていないが、挙動（継続する・可視化する）は統一する
- これらへ新たにDBレベル制約を追加するかどうかは別の検討事項として扱う（12章）
- **UNIQUEキーにNULLを含む行は重複として計上しない**。SQLiteはUNIQUEインデックス内のNULLを互いに異なる値として扱うため、`INSERT OR REPLACE`でも既存行を置換せず両方が保持される。行が失われていないにもかかわらず警告を出すと、`W_STORE_DUPLICATE_RECORDS`が「レコードが潰れた」というシグナルとして機能しなくなる。Runner側の重複排除ロジック（パターンBの親行照合を含む）もこの規則に合わせる
- 一意キーは「どの入力レコードを、どの観点で観測したか」を表す識別子のみで構成し、属性値をキーに含めない。属性値をキーにすると、値がたまたま一致した別レコードが`INSERT OR REPLACE`で失われる

**異なるRunner間の衝突**: `_source`（Runner完全修飾名）が異なる場合は別レコードとして共存させ、上書きしない。あるRunnerのdelete&insertは他Runnerの`_source`に属する行に一切影響しない。親子構造のCapability（`prefetch_execution`・`lnk_access`・`jumplist_access`）は親テーブル側の`_source`でRunner単位のprovenanceを管理する。

**マルチテーブル（親子構造）でのカスケード削除**: `PRAGMA foreign_keys`の設定漏れという環境依存リスクを避けるため、FK制約の`ON DELETE CASCADE`には依存せず、同一トランザクション内で子→親の順に明示的にDELETEを実行する。

- 例: `DELETE FROM records WHERE pf_file_id IN (SELECT id FROM pf_files WHERE _source = ?)`の後に`DELETE FROM pf_files WHERE _source = ?`
- このDELETE文はRunner個別実装ではなく、`ChildTableRunner`が`ChildTableSpec`の`parent_table`・`link_column`から生成する（10章）

**出力順**: Capabilityごとのスキーマに応じて決定する。標準`records`構造では`_source`昇順・`id`昇順を基本とし、親子構造では親の識別子と時刻列を併用した決定的順序でSELECTできる状態を保つ。

各Capabilityの物理構造（親テーブル・UNIQUE制約の有無等）は10章を正本とする。

### ツール出力の逐次処理とメモリ（全Runner）

`mft_entries`・`file_timeline`・`usn_journal`は1アーティファクトから数十万〜数百万行を生成する（実測値は10.6節）。`event_timeline`（`EvtxDumpRunner`は全イベントを出す）・`registry_entries`・`amcache_file_entries`等も、大きな入力では同じ規模になる。ツール出力を丸ごとメモリへ読むと、ピークメモリは出力の数倍（JSONをdictへ展開した分と、正規化したレコードの分が重なる）になり、同時に動くタスクの数だけ積み上がる。このため**すべてのRunner**は、ツール出力を1レコードずつ読んで変換し、1レコードずつ`_merge_and_export()`へ流す。ピークメモリは入力の大きさに比例させず、書き込みの1バッチ分と、下記「全件を要する例外」が持つものだけにする。

- `_merge_and_export()`の入力は**レコードのイテラブル**とし、ジェネレータでよい。全レコードをリストへ展開しない
- 削除対象の`_source`は`self.source_name`から決定する。全Runnerは自身が生成する全レコードの`_source`へ`source_name`のみを設定するため、削除対象を知るために`incoming`を事前走査する必要がない（他の`_source`を持つレコードが現れた場合は、その最初の挿入前に遅延削除する）
- `records`への挿入はバッチ（`executemany`）で行い、1レコードごとの`execute`を避ける。`INSERT OR REPLACE`が解決しない制約違反（`IntegrityError`）は、行を捨てて続けず、タスクを`E_NORMALIZED_WRITE_FAILED`で失敗させる（`normalized.sqlite`は変わらない）。パターンAの`records`はUNIQUE以外の制約を持たないので、起きればRunnerかスキーマの欠陥である
- Runner実行経路（`_merge_records()`）はマージ結果を読み戻さない。戻り値を使用しないため、数百万行をdictのリストとして再構築するコストは不要である
- `W_STORE_DUPLICATE_RECORDS`の件数は「挿入試行数 − 保存後の実行数」で算出する。Python側で一意キーの集合を保持すると数百万件分のメモリを要するうえ、この差分は「`INSERT OR REPLACE`で実際に潰れた行数」そのものであり、UNIQUEキーにNULLを含む行（潰れない）は両辺で相殺されるため、8章の重複判定規約とも一致する
- **ツール出力は逐次に読む。** JSONの出力は、行の切れ目にかかわらず、JSONの値の並びとして読み、保持するのは読み込みの単位（数十KB）と、いま復号している値だけである。1行1オブジェクト（JSON Lines）・1行に並んだ複数のオブジェクト・複数行に整形された1つのオブジェクト・単一のJSON配列（要素を1つずつ。区切りはJSONの文法どおり）を読む。出力全体が1行に収まっていても（詰めた配列など）、保持量は変わらない。読み込みの端で数値・リテラル・文字列が切れても、短い値として確定させず、続きを読んでから復号する（ただし、トークンの長さを超える文字の連なりは、続きを待たず文字列として扱う）。出力全体を文字列やリストとして保持しない（標準ライブラリの増分デコードで足り、新しい依存は要らない）。JSONでない文字列を許す呼び出し（RECmd）は、その開始行を実ファイルの行番号で記録して次の行から読み続け、完全なオブジェクトは、その行を診断と見なす前に認識する（壊れたレコードが失うのはそのレコードの行だけで、後ろの正しい行は失わない）。許さない呼び出しでは、JSONでない文字列・文法に合わない配列（要素の欠落・先頭・末尾・重複のカンマ）・閉じない配列は`JSONDecodeError`であり、タスクは失敗して`normalized.sqlite`は変わらない。CSVは開いたファイルから1行ずつ読む
- **走査の終わりにしか決まらない値**（捨てた行の数、JSONでない行の番号、種別ごとの件数）は、走査の途中で数え、**変換のジェネレータの末尾で**警告にする。ジェネレータが尽きるのは`_merge_records()`が重複警告を出すより前なので、警告の並びは全件を読んでから変換していたときと変わらない。ジェネレータは1回だけ消費される
- **互換JSON（`normalized.json`）も逐次に書く。** `normalized.sqlite`をカーソルで1行ずつ読み、同じディレクトリの一時ファイルへ1件ずつ書き、書き終えてから1回のrenameで置き換える（途中の失敗は一時ファイルを残さず、既存の`normalized.json`を変えない）。内容と書式は、全件をリストにして`json.dump(…, indent=2)`で書いたものとバイト単位で同じである（空の場合は`[]`）。パターンBは親から子へ外部結合して読み、子の無い親（時刻を記録しない行）も時刻のカラムをnullにした1件として書く。件数の上限・拒否は設けない
- **全件を要する例外。** 次は、変換より前にほかの出力の全体を引き当てに使うため、必要な値だけを保持する。保持量は出力全体ではなく、引き当てに使う値に比例する。
  - MFTECmdの`DirectoryMap`: `$MFT`の出力とジャーナルのディレクトリ行を前処理で走査し、保持するのはディレクトリだけである（ジャーナルの約2%）。本体の変換は逐次である
  - `dissect_cim`の束縛解決: CIMリポジトリから取り出した、対象クラスのインスタンス全体を引き当てに使う。入力はリポジトリ1つに限られ、対象クラスのインスタンスだけを持つ
  - パターンB（親子テーブル）のマージ（`LECmd`・`JLECmd`・`scca`）: 親行のUNIQUEキーとイベントごとに、繰り返しを数えるための16バイトのダイジェストを持つ。保持量は1行あたり約100バイトで、行そのものやキーの文字列は持たない
  - RECmdの`PluginDetailFile`: 「(plugin)」行は、プラグイン詳細ファイルの次の1行を取る。ファイルは行を全部読んでキャッシュせず、開いたまま1行ずつ進める（保持するのは開いているファイルの数であり、種類の数で有界）。途中で読めなくなったファイル（デコードできない・開けない）は、その行から先の「(plugin)」行を`ValueData`による代替で出す。それまでに読めた行は使う
- **対象外（入力が有界）。** `boot_sector`（1レコード）、`scca`（`.pf`を1件ずつ読み、1ディレクトリの件数が小さい）、`ccm_rua`（上記と同じCIMのインスタンス）は、出力が入力の大きさに比例して増えないため、現行のままでよい。新しいRunnerがこの区分に入るかは、出力が証拠の大きさに比例して増えるかで判断する

並列度は、これらの規約によってタスク1件のピークメモリが入力の大きさに依らなくなるため、メモリの見積もりでは決めない（7章、ADR-0047）。

いずれもフルパース方式（本節冒頭）と`_source`単位delete&insertの前提を変えるものではなく、同じ書き込み手順をストリーミングで実行するための規約である。

### Runner構成変更時のクリーンアップ規約

Runnerの有効/無効の切り替えや差し替え（廃止を含む）の後に、旧Runnerの行が新しいRunnerの行と並んで残らないよう、`run`・`reanalyze`は開始時に**孤立したソース**を片付ける。孤立したソースとは、Capabilityストアに行または`_meta.json.runners[]`の要素を持ちながら、現在の設定でそのCapabilityの有効なRunnerではないソースである。

- **有効なRunner**は、`config.yaml`でそのCapabilityに割り当てられ`enabled: true`のRunnerとする。`run_on`（5章）で現在の実行環境から外れるRunnerも含める。別の実行環境で得た結果を、設定を変えていない再解析で消さないためである。この結果、実行環境を変えて再解析したCapabilityには両Runnerの行が並存しうる（ADR-0027）
- **対象**は、`--host-id` / `--artifact-id`のスコープ（11.1節）に入るアーティファクトの、`config.yaml`に現れるCapabilityのストアとする。そのCapabilityのRunnerが今回実行されるかスキップされるかに依らない。`config.yaml`から消えたCapabilityのストアは対象としない
- **時点**は、差分実行のスキップ判定と同じく、最初のタスクを投入する前とする（7章「差分実行」）。`write_hosts`がまだケース全体を表している間に行うため、書き込みスコープの公開手順（7章「書き込みスコープ」）を変えない
- **消すもの**は、孤立したソースの`_source`を持つ行（パターンBでは親テーブルの行も）、`_meta.json.runners[]`の当該要素、その要素の`raw_output_paths[]`が指すファイル、`status.json`の当該Runnerのタスク結果である。`_source`単位のdelete&insertと同じ削除を、ストアごとに1トランザクションで行い、`_meta.json.record_count`をその後の`normalized.sqlite`の実件数で更新する。有効なRunnerが1つも無いCapabilityでは、ストアの行がすべて消える
  - `raw_output_paths[]`は、当該Capabilityディレクトリの`raw/`から、`..`を含まないパスの要素を1つずつたどり、`raw/`自身と途中のどの要素もシンボリックリンクでなく、最後が通常ファイルである要素だけを削除する。各要素は空でなく、`.`・`..`でなく、`/`・`\`・`:`（ドライブ指定と代替データストリーム）を含まない名前とする。組み立てた削除先が当該`raw/`の下にあることを、解決（シンボリックリンクの追跡）をせずに実行環境のパスの規則で確かめる。完了マーカーの検証（7章）が許すCapabilityディレクトリ直下の`normalized.sqlite`・`_meta.json`やディレクトリそのものを指す要素、`raw/`の外を指す要素、実在しない要素は削除せず、`runner_cleanup_orphan_sources`の`details`に記録する。`_meta.json`は検証を経ずに残りうる局所メタデータであり、そこに書かれたパスをそのまま削除するとケースの外のファイルを消しうるためである
  - `normalized.json`（互換エクスポート）が存在する場合は、片付けた`normalized.sqlite`から書き直す（本章「互換JSON（`normalized.json`）も逐次に書く」と同じ手順）。そのCapabilityのRunnerが今回すべてスキップされると、他に書き直す機会が無いためである
  - `status.json`の当該Runnerのタスク結果は、`_meta.json`からの再構築（7章「差分実行」）と同じ書き込みで取り除く。残すと、`get_case_status`が設定に無いRunnerの結果を返し続ける
- **順序**: 開始前に受け付けたキャンセル要求（7章「キャンセル」）を最初に確かめ、キャンセルされた`run`では何も消さない。ストアごとに次の順で行う。①`normalized.json`があれば削除する、②`status.json`の当該Runnerのタスク結果を除く、③行を削除する、④①で削除した場合は`normalized.json`を書き直す、⑤`raw/`のファイルを削除する、⑥最後に`_meta.json.runners[]`の要素を除く。孤立したソースは行・`_meta.json`のいずれかに残っている間は次の`run`で見つかるため、③より前の失敗は次の`run`がやり直す。③の後に失敗しても、古い内容の`normalized.json`や`status.json`は残らない（`normalized.json`は互換エクスポートであり、無い状態は誤りではない）。`raw/`のファイルは`_meta.json`の要素からしか辿れず、要素は⑥まで残る
- **記録**: 片付けたストアごとに`runner_cleanup_orphan_sources`を`operations_log.sqlite`へ記録する（9章）。`host_id`・`artifact_id`・`capability`列に対象のストアを、`details`にソースごとの削除行数を持つ
- **保持**: `run`・`reanalyze`の`--keep-orphan-sources <理由>`（11章。MCPの`start_analysis`では`keep_orphan_sources`。`docs/mcp/07-tool-catalog.md`）を指定した実行では消さない。片付けはMCPから起動した解析でも行う。孤立したソースがあったストアごとに、同じイベントを`details.kept_reason`（指定した理由）とソースごとの行数とともに記録する。理由の無い保持は受け付けない
- **失敗**: 片付けに失敗したストアがあれば、`E_NORMALIZED_WRITE_FAILED`（14章）でタスクを1件も投入せずに`run`を失敗させ、当該ストアの`runner_cleanup_orphan_sources`を`result_status=failed`で記録する。片付けは開始時にしか行われず、続行すると旧Runnerの行が今回の結果と並んだまま残るためである

## Capability追加時の読み取り側実装ポイント

3.2.1節の`Capability` enumへの登録は、`config.yaml`の書き込み経路（Resolver・Scheduler・Runner実行）を通すための契約にすぎない。新しいCapabilityの`normalized.sqlite`を書き、MCPで読めるようにするには、そのCapabilityの宣言（`CapabilitySpec`）を1つ置く。宣言はCapabilityごとに1か所であり、次をすべて持つ（判断の経緯はADR-0141）。

| 項目 | 内容 |
| ---- | ---- |
| 物理スキーマ | パターンAはカラム（名前→SQL型、定義順がDDLの順）・UNIQUEキー・JSON文字列のカラム。パターンBは`ChildTableSpec`（10章「パターンB」、ADR-0008） |
| 値の型の補足 | ISO 8601の時刻を持つTEXTのカラム、0/1の真偽値を持つINTEGERのカラム、Memory系の`Hex`由来のカラム（`docs/mcp/08-capability-query-profile.md`「`field_types`」） |
| 時刻軸 | 時刻のカラム（`time_field`）と、時刻を代わりに持つ別のCapability（`time_alternative`）。時刻索引`records_time_<capability>`はここから導く（10章「共通規約」） |
| MCPの読み取り | 既定射影（`default_fields`）・集約軸（`summarizable_fields`）・証拠由来の値を持つか（`evidence_derived`） |

`schema.py`の`CAPABILITY_COLUMNS`・`CAPABILITY_UNIQUE_COLUMNS`・`JSON_COLUMNS`・`TIMESTAMP_TEXT_COLUMNS`・`BOOLEAN_COLUMNS`・`HEX_COLUMNS`・`TIME_INDEX_COLUMNS`・`CHILD_TABLE_SPECS`と、`mcp/query_profile.py`の`CAPABILITY_TIME_FIELDS`・`CAPABILITY_TIME_ALTERNATIVES`・`CAPABILITY_DEFAULT_FIELDS`・`CAPABILITY_SUMMARIZABLE_FIELDS`・`NON_EVIDENCE_DERIVED_CAPABILITIES`は、すべての宣言から作る読み取り専用のビューである。Capabilityを各表へ個別に登録することはしない。

- **宣言は欠けない。** パターンAの宣言はUNIQUEキーを必須とする。以前は表ごとの登録漏れの現れ方が違い、UNIQUEキーの登録漏れだけは何も起きずに重複検知が効かなくなっていた。宣言を1つにすると、この登録漏れは起こらない
- **宣言は自分の中で食い違わない。** UNIQUEキー・JSONのカラム・型の補足・時刻のカラム・既定射影・集約軸がすべて自分のカラムに含まれること（パターンBは親と子`records`のカラム）を、宣言を作るときに確かめる。食い違う宣言はモジュールの読み込みで失敗する
- **手で書く宣言と、カタログから作る宣言は同じ型である。** Memory系・SRUM系・ブラウザ系・UAL系・Amcacheの宣言はそれぞれのカタログから作り（10.1節・10.8節・10.9節・10.11節・10.3節）、手で書くCapabilityの宣言と同じ集合に入る
- Runnerごとの網羅特性（`SOURCE_COVERAGE`）はCapabilityではなくRunnerの性質であり、宣言に含めず`mcp/query_profile.py`に置く（`docs/mcp/08-capability-query-profile.md`）

親子テーブル構造のCapabilityは`BaseRunner`側に分岐を追加しない。`ChildTableRunner`は宣言の`ChildTableSpec`からDDL・UPSERT・JOIN文を生成する（10章「パターンB」、ADR-0008）。物理スキーマの知識はRunner側に閉じる。

## DISK_IMAGEの処理方針

**Runnerは`ArtifactType.DISK_IMAGE`を受理しない。** ディスクイメージからのファイル抽出はextractステージの責務であり、Runnerはextractが生成した派生アーティファクト（`evtx_dir`・`registry_dir`・`ntfs_metadata_dir`・`bodyfile`等）のみを処理する。詳細は15章を正本とする。

- `capabilities.*.artifact_types`に`disk_image`を列挙しない（5章）
- `disk_image`を受け取った場合は`E_INPUT_UNSUPPORTED_TYPE`で拒否する（`supported_artifact_types`に含めない。理由文字列は`pending_artifact_types`で付記する）
- Runner内部にイメージ読み出し・パーティション列挙・TSK `icat`/`fls`呼び出しを実装しない。これらは`ImageSource`（15.2節）へ集約し、Runnerごとの重複実装を防ぐ

Case ManagerとSchedulerは、派生アーティファクトと直接登録されたアーティファクトの違いを意識しない。両者は`case.yaml`上の通常のアーティファクトとして等価に扱われる。

### `_partition`の付与

`disk_image`由来のレコードに必要な`_partition`（10章）は、Runner個別実装ではなく`BaseRunner`が一律に付与する。

- 派生アーティファクトの`metadata.partition`（15.7節）をSchedulerが`RunContext.partition`へ設定する
- `BaseRunner`は`RunContext.partition`が非nullの場合、当該実行で生成した全レコードの`_partition`へその値をJSON文字列として書き込む
- パターンB（10章）では親行の`_partition`へ書き込む。子`records`は持たない
- nullの場合（`disk_image`を経由せず直接登録されたアーティファクト）は`_partition`を付与しない
- Runnerは`_partition`を自力で導出しない

パーティション選択ポリシーとパーティション単位の失敗継続規約はextractステージ側の規約とし、15章を正本とする。

## ディレクトリ系ArtifactTypeの処理方針

ツールがディレクトリ入力をサポートしている場合（`evtx_dir`・`prefetch_dir`・`lnk_dir`・`registry_dir`）はディレクトリをそのままツールへ渡す（`registry_dir`の例外は下記「トランザクションログの名前（RECmd・AmcacheParser）」）。ファイル単位での処理が必要なツールでは、Runner内部でディレクトリを走査して個別ファイルに分解する。

### 単一ファイル型と対のディレクトリ型を両方受理する場合

`registry_hive`（単一ハイブ）と`registry_dir`（複数ハイブのディレクトリ）のように、同一Capabilityの入力が単一ファイル型とディレクトリ型に分かれる場合、Runnerは**両方を`supported_artifact_types`へ宣言し、渡されたパスの種別で外部ツールの入力スイッチを切り替える**。単一ファイル型のためだけに別Runnerを立てない。ツール呼び出し以外の処理（バッチ選択・出力の読み出し・正規化・マージ）は完全に共通であり、分けても重複が増えるだけだからである。

- `RECmdRunner`は`registry_hive`に`-f <hive>`、`registry_dir`に`-d <dir>`を渡す。それ以外の引数構成は同一である
- `RECmdRunner`は`registry_entries`をパターンBで書く（`ChildTableRunner`を継承する。10.3節、ADR-0187）。RECmdが書いた1行が親、キーの`LastWriteTimestamp`と、`atoami/runners/registry/plugin_times.py`が宣言するプラグインの時刻が子になる。この変更で`runner_version`を上げ、既存のケースはアップグレードの後に再解析する（ADR-0131、ADR-0162）
- スイッチの選択は宣言された`ArtifactType`ではなく**実際のパスがファイルかディレクトリか**で行う。アーティファクト登録時に`type`とパス構造の一致は検証されない（構造検証は差し替え時のみ。4.4節）ため、宣言を信じて`-d`に単一ファイルを渡すとツール側で不可解に失敗する。実体で判定すれば、宣言と実体の食い違いは`E_INPUT_NOT_FOUND`として入口で現れる
- 入力の不在は、ファイル・ディレクトリのいずれの場合も`E_INPUT_NOT_FOUND`とする
- **単一ファイルの入力は、そのハイブ1ファイルだけである。** 実際のアーティファクトのパスがファイルであれば（`registry_hive`、およびハイブ単体のパスで登録された`amcache_dir`）、同じディレクトリに置かれた`<ハイブ名>.LOG1` / `.LOG2`はそのアーティファクトのログではない（登録したのはハイブだけであり、ログは`sha256`の対象にも整合性表にも入らない）。Runnerはツールにそのハイブだけを入れた一時ディレクトリを渡し、ログが隣にあってもツールには見えない。トランザクションログを使いたい場合は、ハイブとログを含むディレクトリ型（`registry_dir`・`amcache_dir`）として登録する。ログを使うかどうかは、宣言された`ArtifactType`ではなく実際のパスがディレクトリかで決める（`docs/adr/0043-a-single-registry-hive-is-its-whole-input.md`）

単一ハイブを受理することは、収集キットが`SYSTEM`のみを持ち帰った場合に`registry_entries`が空振りせず動くことを意味する。`capabilities.registry_entries.artifact_types`がこの2型を併記していながらRunnerが片方しか受理しないと、タスクは生成されるが必ず`E_INPUT_UNSUPPORTED_TYPE`で失敗する。

### ハイブを自前で読むRunner（ShellBagRunner）

`ShellBagRunner`（`shellbag_access`）は外部ツールを起動せず、yarpでハイブを読む（10.5節「shellbag_access」、ADR-0067）。入力の規則は前節と同じである。

- 実際のパスがディレクトリなら、その中のハイブ（ハイブ署名`regf`を持つファイル）をすべて読み、各ハイブと同じディレクトリのトランザクションログを、大文字小文字を区別せずに見つけて適用する
- 実際のパスがファイルなら、そのハイブだけを読み、ログは使わない
- ログの適用はメモリ上で行い、アーティファクトのファイルへは書き込まない
- `source_file`はアーティファクト内の元のパスとする
- `guid_name`のために同じハイブの`CLSID`を引く。SOFTWAREハイブの値は自分では読まず、本章「ホスト共通の値」で受け取る（10.5節「GUIDの名前」）

### OneDriveの読み取り（onedrive_items・onedrive_deletions・onedrive_logs）

10.14節。外部のツールは起動しない。

- SQLiteはブラウザ系と同じく作業用のコピー（`-wal`・`-journal`を含む）を読み、証拠のファイルは開かない
- 入力は`onedrive_dir`の下を再帰的に走査し、ファイル名（大文字小文字を区別しない）で選ぶ。`account`は`settings`・`logs`より下のフォルダーの相対パスで、どちらも含まないパスでは親フォルダーの名前にする
- 対象のファイルが無ければ0件で`completed`とする。ログだけがあってデータベースの無い利用者は珍しくない。対象があるのに1つも読めなければ`E_PARSE_ONEDRIVE_INVALID`とする
- 鍵と対応表の中身は、行・警告・ログに書き出さない

### Windowsの通知の読み取り（windows_notifications）

10.20節。外部のツールは起動しない。

- `windows_notification_dir`の下を再帰的に走査し、`wpndatabase.db`を読む。アーティファクトの外を指すリンクは読まない
- SQLiteはブラウザ系と同じく作業用のコピー（`-wal`・`-journal`を含む）を読み、証拠のファイルは開かない
- 通知の本文は、行のほかの場所（警告・ログ）に書き出さない
- `windows_notifications_removed`は、本体だけの作業用コピーも`mode=ro&immutable=1`で読み、適用後の状態に無い行を出す（10.20節）

### PCAのログの読み取り（pca_entries）

10.21節。`juntei parse-file pca -d <pca_dir>`を実行し、JSON Linesを行にする。版・引数・終了コード・警告の扱いは他のJunteiのRunnerと同じである（10.13節）。対象のファイルが無ければJunteiを起動せず0件で`completed`とする。

### Outlookのメールの読み取り（outlook_items・outlook_attachments）

10.23節。`juntei parse-file outlook -d <outlook_dir> -t jsonl`を実行する。添付の書き出し（`--extract-attachments`）と全プロパティ（`--properties`）は指定しない。出力は表の名前（`Table`）を持つ1つのJSON Linesで、Capabilityごとに必要な表を読む。版の確認と未知の項目の扱いは他のJunteiのRunnerと同じである（10.13節）。終了コード1は読めるファイルが無いことを示すので、タスクを失敗にする。対象の拡張子のファイルが無ければJunteiを起動せず0件で`completed`とする。

### AmcacheParserのデータベースと古い形式

AmcacheParser 2026.10は、ハイブと同じディレクトリの`Inventory*.db`（Windows 11 26H1以降。3.1.5節）とほかの`*.db`も読み、ハイブの記録とは別のCSVに書く。`--csvf acp_output.csv`のときの名前は次のとおりである。

- ハイブの記録: `acp_output_<種類>.csv`（`UnassociatedFileEntries`等）。Runnerが読むのはこれだけで、名前の完全一致で選ぶ
- データベースの記録: `acp_output_Databases_<種類>.csv`。ハイブと同じ種類の列に、データベースの全列を加えたもの
- ほかのデータベースの表と、その`Metadata`の表: `acp_output_Databases_<表の名前>.csv`
- Windows 8から上げたハイブに残る古い形式のキー（`Root\File`・`Root\Programs`）: `acp_output_OldFormat_<種類>.csv`

古い形式のキーだけを持つハイブ（Server 2012 R2等）の出力は`_OldFormat`ではなく通常の名前のCSVになり、これは格納する（10章10.3節「旧形式のCSVの列」）。

RunnerはデータベースとOldFormatのCSVを格納しない。実物のデータベースで列と行の対応を確かめていないためである（12章）。

- 黙って捨てないよう、行のあるCSVごとに`W_AMCACHE_CSV_NOT_STORED`を記録する（14章「warning code定義（AmcacheParser Runner）」）。CSVはraw出力として残る。AmcacheParserはAmcacheの3つのCapabilityのタスクごとに実行されるが、この警告は`amcache_file_entries`のタスクだけが記録する（同じCSVを3回数えないため）
- AmcacheParserはデータベースを一時的な写し（`-wal`・`-journal`を含む）から読み、証拠の隣には書かない。写しの置き場所は`--temp`でCapabilityディレクトリの`_tmp/amcache_parser/`とし、起動の前に空で作り、終了後に（失敗・キャンセルでも）削除する。既定ではAmcacheParserの隣のフォルダに作り、そこに書き込めないと終了コード1で止まるためである
- 単一ファイルの入力（ハイブ単体の`amcache_dir`）は、ハイブだけを置いた一時ディレクトリを介して渡す（次節）ため、データベースは読まれない

### トランザクションログの名前（RECmd・AmcacheParser）

RECmdとAmcacheParserは、dirtyなハイブのトランザクションログを、ハイブと同じディレクトリで`<ハイブのファイル名>.LOG1` / `.LOG2`という名前で探す（15.4節「レジストリのトランザクションログ」）。2026.10からは、Windows以外の実行環境でも大文字小文字を区別せずに探す（`SYSTEM`に対する`system.log1`、`Amcache.hve`に対する`amcache.hve.log1`を見つけて適用することを確かめた）。WindowsはNTUSER.DATのログを`ntuser.dat.LOG1`と小文字で作るが、そのまま渡してよい。

このためRunnerは、ディレクトリである入力（`registry_dir`・`amcache_dir`）をそのまま渡す。事前確認（14章「warning code定義（レジストリ系Runner）」）は大文字小文字を区別せずにログを数えるため、事前確認が「ログあり」としたログはツールにも見つかる。旧版のツールのためにログをツールの探す名前でリンクしていた経緯と、それをやめた理由はADR-0032・ADR-0107。

単一ファイルの入力（`registry_hive`、ハイブ単体の`amcache_dir`）は例外で、Windowsを含めて常に一時ディレクトリへ置いて渡す。隣のログを見せないためである（前節）。置き方はリンクで、ファイルシステムがリンクを作らせない場合（Windowsで権限が無いとき）はハイブをコピーする。この場合も格納する`hive_path`はアーティファクト内の元のパスとする。

### RECmdが解析しなかったハイブ

RECmdは、ハイブを1つ解析できなくても次のハイブへ進む。読めないハイブやログの無いdirtyなハイブでは終了コード1（本章「EZ Toolsの終了コード」）、ほかのプロセスが使用中、ハイブでないファイル、dirtyなのにログが空、といった経路では0で終わる。何も出力しない経路もあるため、Runnerが検出しなければ「そのハイブに痕跡が無かった」と区別できない。そこで`RECmdRunner`は、RECmdのログから、解析を終えたハイブを確かめる。

- RECmdは`--debug`を付けて起動し、`--dedupe`は付けない。同じ内容のハイブが入力に複数あれば、それぞれを解析し、それぞれの`hive_path`で行を作る
- ディレクトリの入力は、リンクと`..`を解決した絶対パスにして渡す。RECmdは相対パスで渡されてもログに絶対パスを書くため、相対パス（既定のケース置き場`cases`）のままでは下の照合がすべて外れる。字面で`..`を畳むと、リンクをまたぐ指定で検証した入力と別の場所を指すので使わない。単一ファイルの入力は一時ディレクトリの絶対パスで渡るので、元のパスを変えない
- Runnerは標準出力をバッチごとに`raw/recmd/<バッチ名の拡張子なし>.log`へ保存し、これを読む。RECmd 2026.10は同じ内容をConsoleLog（本章「EZ Toolsの終了コード」）にも書くが、Runnerは読まない。`raw/recmd`は`RECmdRunner`のraw出力であり、実行前に削除され、`raw_output_paths`に載る
- ログは`[<日時> <レベル>] <本文>`の形の行だけを読み、ほかの行（スタックトレース、空行、見出し）は読まない。日時の部分は見ない。書式がカルチャで変わるためである
- ログはUTF-8として読み、UTF-8として読めなければ、WindowsではOEMコードページで読む。.NETはリダイレクトされた出力をコンソールのコードページで書くことがあり、非ASCIIを含むパスがハイブと一致しなくなるためである
- `Processing hive <パス>`から次の`Processing hive`までを、そのハイブの区間とする。ただし`<パス>`が、Runnerが渡した入力の下のファイル（一時ディレクトリを介した実行ではそのパス）に一致し、その後に行の終わりが続くときに限る（ADR-0242）。キーの名前やハイブのファイル名は改行を含みうるため、パスは行ごとではなくログの本文で照合し、区間はパスの後から始める。複数の既知のパスがその位置に合えば、長いほうとする。1回の実行で区間が2つ以上あるハイブは、すべての区間が解析を終えたと示すときだけ解析されたとする（ほかのハイブの絶対パスを綴るキーの名前が区間を偽っても、本物の区間が解析されなかったことを隠さない。本物の区間がまったく無いハイブに対する偽の区間は見分けられず、解析されたとして扱う。ADR-0242の残る制約）。`Could not access all files in <ディレクトリ>`・`Unable to read folder <ディレクトリ>: <理由>`も、`<ディレクトリ>`が入力のディレクトリそのものかその下のディレクトリのときだけ読む。区間に`Hive processing complete!`が無いか、`There was an error: `・`There was an error processing <パス>: `（2026.10の文言）がある場合、そのハイブは解析されなかったとする。後者は、解析の後の処理で失敗し、行が欠けている場合を含む
- Runner自身が見つけたハイブ（ハイブ署名`regf`を持つファイル。ADR-0015）のうち、どのバッチのログにも`Processing hive`が無いものも、解析されなかったとする。RECmdはディレクトリの中を、14種の名前の型（`*SYSTEM`・`*USER.DAT`等）に合うファイルだけで探すため、名前の合わないハイブは黙って読まれない
- 解析されなかったハイブは、ハイブごとに1件の`W_RECMD_HIVE_SKIPPED`とする。理由の決め方と、warningにしない文言は14章「warning code定義（RECmd Runner）」を正本とする
- ハイブの突き合わせはパスで行い、RECmdの処理順には依存させない。RECmdはファイルの列挙を並列に行い、処理順は実行ごとに変わる。warningはハイブのパスの順に並べる
- 一時ディレクトリを介した実行（本章「トランザクションログの名前（RECmd・AmcacheParser）」の単一ファイルの入力）では、ログの`Processing hive`は一時ディレクトリのパスを書く。突き合わせの前に、`hive_path`と同じ対応でアーティファクト内の元のパスへ戻す。戻さなければ、すべてのハイブが`not_found`になり、理由も元のハイブに結び付かない
- `W_RECMD_BATCH_NO_RESULTS`と`E_TOOL_OUTPUT_MISSING`は、標準出力の本文ではなく保存したログの場所を示す。`--debug`の出力は大きく（サンプルで約770KB）、メッセージに埋め込めないためである。失敗したタスクのwarningは残らないため、`E_TOOL_OUTPUT_MISSING`には解析されなかったハイブの一覧（パスと理由）を添える。RECmdが0・1以外の終了コードで終わった場合も同じ理由で、`E_TOOL_EXEC_FAILED`にログの場所と、ログにあるRECmdのエラー（ERR・FTLの本文、最大5件）を添える。RECmdはエラーを標準エラーではなく標準出力に書くためである
- 判定はRECmdとそのレジストリライブラリの文言に依存する。これらの文言が版の更新で変わると、すべてのハイブが`W_RECMD_HIVE_SKIPPED`になる。黙って見逃す側には倒れない（ADR-0034）

### ESEのトランザクションログの適用（SRUM・UAL・IEのWebCache）

`SrumRunner`・`SrumChildTableRunner`・`UalRunner`・`UalChildTableRunner`（10.8節・10.9節）と、IEの`WebCacheV*.dat`を読む`BrowserChildTableRunner`（10.11節「Internet ExplorerのWebCacheとindex.dat」）は、dirtyなESEのデータベース（ヘッダの状態がclean shutdown以外）を読む前に、同じディレクトリのトランザクションログを自前で適用する（ADR-0074）。Windows・Linuxで同じ実装を使い、`esentutl`等の外部ツールを起動しない。**ESEの回復の仕様をすべて実装したものではない**。下記「適用する記録の種類」に限り、それ以外の記録を含むログは適用せずにそのまま読む。扱わない記録の種類は12章「ESEのログの適用で扱わない記録の種類」に置く。ログの形式と適用の手順は、MicrosoftがMITライセンスで公開したESEのソース（`microsoft/Extensible-Storage-Engine`）を仕様として読み、コードはPythonで書く。実装は`runners/ese_replay/`に置き、`runners/ese.py`がデータベースを開く前に呼ぶ。

- **証拠を書き換えない。** データベースをアーティファクト単位の`_ese/`（9章）へコピーし、コピーへ適用して、コピーを読む。途中で適用をやめたコピーは読まず、残さない。`source_file`はアーティファクト内の元のパスとする
- **cleanなデータベースには適用しない。** ログがあっても、そのまま読む
- **使うログ。** データベースと同じディレクトリの`*.log`のうち、ヘッダのログの署名（`signLog`）がデータベースのヘッダの`signLog`と一致するものを、ヘッダの世代番号の順に使う。ファイル名（`SRU`・`Svc`等の基底名、番号の無い現在のログ、`*tmp.log`）では選ばない。ヘッダが読めない`.log`（チェックサムが合わない、またはヘッダの宣言する寸法が実在しない。セクタの大きさが512〜4096バイトの2の累乗でない、ヘッダのセクタ数で4096バイトのヘッダを含められない、ファイルの大きさがヘッダのセクタ数以下）、予約ログ（`*.jrs`）、チェックポイント（`*.chk`）は使わない。アーティファクトがデータベース1ファイルを指す場合は、隣にログがあっても入力に含まれないため使わない
- **適用の範囲。** データベースのヘッダの`lGenMinRequired`の世代から、世代が連続する最後のログまでとする。`lGenMinRequired`から`lGenMaxRequired`までの世代が1つでも欠けていれば適用しない（最初の欠けた世代を理由に書き、そこで確認を止める。確認する量と使うメモリは、ヘッダが宣言する世代の幅によらず、実在するログの数に収まる）。`lGenMaxRequired`より後で世代が欠けていれば、欠けた手前で止め、それより後のログは使わない（`W_ESE_LOGS_UNUSED`）。ログの末尾の、まだ書かれていない領域とチェックサムの合わない領域は、ログの終わりとする。ESEは書きかけのセグメントを次のセクタへもう1度書くので、セグメントのセクタが検証に失敗したときは、次の物理セクタを、失敗したセグメントの番号と位置で検証し、通ればそのセグメントとして使う（通らなければそこがログの終わり）。ただしそれを認めるのは、続く世代が無い最後のログだけである。続く世代があるのに、ヘッダが記すログの大きさ（最後の1セクタを除く）まで書かれていないログは、記録が欠けている。`lGenMaxRequired`までの世代にあれば適用しない。それより後なら、そのログで止め、続く世代は使わない（`W_ESE_LOGS_UNUSED`）
- **どのデータベースの記録か。** 1つのログの列に複数のデータベースの記録が入る（UALの`Current.mdb`と`SystemIdentity.mdb`）。ログの`AttachDB`・`CreateDB`の記録がデータベースの署名（`signDb`）と番号（`dbid`）を結び付けるので、対象のデータベースのヘッダの`signDb`と一致する番号の記録だけを適用する。パスでは結び付けない
- **ページごとの判定。** ページを書き換える記録は、ページの`dbtime`が記録の変更後の`dbtime`以上なら適用済みとして飛ばし、変更前の`dbtime`と等しければ適用する。どちらでもなければ、ログとデータベースが食い違っているとして適用をやめる
- **新しく作るページのフラグ。** ログの記録から新しく作るページ（木の根・領域の木・分割の新しいページ・`NewPage`）のフラグは、記録のフラグに`NewRecordFormat`（0x800）を必ず加えたものとする（ESEの`CPAGE::ConsumePreInitPage`）。ログのフラグが0でも加える。他のページのフラグから推測しない。ESEは書き出すときに`NewChecksumFormat`（0x2000）も付ける（`esentutl /r`の結果の新しいページはすべて持つ）ので、適用の結果の新しいページにも付け、チェックサムをその形式で求める。**書いたページはすべて、そのページが持つ形式のチェックサムを持つ**（新しい形式は上位32 bitが誤り訂正符号、下位32 bitがワードのXORとページ番号）。8 KiBを超えるページは4分の1ごとの4つを持ち、先頭の4分の1の分はヘッダ（先頭8バイト）、残りの3つは第2ヘッダの`rgChecksum`（オフセット40）に置く（実装の根拠は、Windowsのエンジンが書いた4 KiBと32 KiBのページのすべてを再現できること）。適用の最後に、データベースのヘッダの状態を`clean shutdown`にしてチェックサムを求め直し、その控え（第2ページ）をそのヘッダの写しにする（元の控えが壊れていても、2つは一致し、どちらも読める）。コピーの内容が変わったため、適用の版を上げた
- **確定していないトランザクションは取り消す。** ログの終わりで`Commit`に至っていないトランザクションの変更は、`esentutl /r`と同じく取り消す。取り消しに使う変更前の値は、ESEと同じく、記録を適用する直前のページから取り、適用済みで飛ばした記録についてはログの`UndoInfo`（ページを書き出したときに記録される変更前の値）から取る。結果は、同じデータベースとログを`esentutl /r`で回復したデータベースと同じ行になる
- **適用する記録の種類。** ページを書き換える種類のうち、検証用のデータベース（14.18節）で`esentutl /r`の結果との一致を確かめた種類だけを適用する。ページを書き換えない種類（トランザクションの区切りを除く、バックアップ・復元・チェックポイントの印等）は読み飛ばす。それ以外の種類に当たったら適用をやめる
- **適用しないとき・適用をやめたとき。** 証拠のデータベースをそのまま読み、`W_ESE_DATABASE_DIRTY`を記録する。`reason`に理由（ログが無い、データベースのヘッダが自分のチェックサムと合わない、またはエンジンの使わないページの大きさ（2〜32 KiBの2の累乗以外）を宣言している、必要な世代が欠けている、`dbtime`が食い違う、扱わない記録の種類とその番号等）を書く。ログを最後まで適用できたときは`W_ESE_DATABASE_DIRTY`を記録しない
- **適用はデータベースごとに1回とし、Capabilityの間と実行の間で共有する。** 1回の実行は1つのCapabilityを担う（7章）が、同じデータベースを読むCapability（SRUMは12、UALは6、WebCacheは3）は同じ適用の結果を使う（ADR-0080）
  - 適用の結果は`_ese/`にデータベースごとに置く。最後まで適用できたときは適用したコピー、適用しなかった・適用をやめたときはその理由（`W_ESE_DATABASE_DIRTY`の`reason`）、使わなかったログ（`W_ESE_LOGS_UNUSED`）を記録に残す。適用しなかった場合も、その判定を共有する。ただしファイルの読み書きの失敗（容量不足等）は入力で決まる判定ではないため記録せず、次のタスクが適用し直す
  - 記録には、データベースと同じディレクトリのすべての`*.log`のパス・サイズ・更新時刻、データベースのそれ、適用の実装の版を書く。どれかが一致しなければ適用し直す。実装の版は、同じ入力から得る行または判定が変わる変更をしたときに1上げる
  - 並列に動くタスクの間の排他は、データベースごとのロックファイルに対するOSのファイルロック（Linux・macOSは`flock`、Windowsは`msvcrt.locking`）で行う。最初にロックを取ったタスクが適用し、他のタスクはロックを待ってから記録を読む。OSのロックはプロセスの終了で外れるため、強制終了されたタスクがあっても後続のタスクは待ち続けない
  - 適用したコピーは実行の後も残し、次の実行で再利用する。アーティファクトの差し替え・削除で`<artifact_id>/`とともに消える（9章）

### ブラウザのプロファイルの読み取り（BrowserRunner）

`BrowserRunner`・`BrowserChildTableRunner`（10.11節）は、`browser_dir`のSQLite・JSON・SNSS・LevelDBのファイルを自前で読む（ADR-0093・ADR-0094・ADR-0096・ADR-0097・ADR-0098・ADR-0099・ADR-0100・ADR-0101・ADR-0102・ADR-0103・ADR-0104・ADR-0119・ADR-0120・ADR-0122・ADR-0123・ADR-0124・ADR-0125・ADR-0126・ADR-0144・ADR-0145・ADR-0146・ADR-0147・ADR-0148）。外部ツールを起動せず、Windows・Linuxで同じ実装を使う。2つのクラスは同じ読み取りの処理を共有し、パターンA・Bの格納だけが異なる。どのCapabilityがどちらかは、カタログの時刻の列の数で決まる（10.11節「Capabilityの一覧」）。

- **1回の実行は1つのCapabilityを担う**（7章）。プロファイルを見つけ（10.11節「プロファイルとブラウザ」）、カタログの`engine`が一致するプロファイルごとに、カタログの`files`のうち存在するファイルを読む。`scope: root`のCapability（`chromium_profiles`）は、プロファイルではなくブラウザのルートごとに1回読む。同じ`History`を読む3つのCapabilityは、それぞれ自分でファイルを写して読む（写すのは数MB程度であり、ESEのログの適用のような共有の仕組みは持たない）
- **SQLiteは作業用のコピーを読む。** データベースと、同じ名前の`-wal`・`-journal`をCapabilityディレクトリの`_tmp/`の、データベースごとの作業ディレクトリへ写し、写したものを`sqlite3`で開く。読むのはアーティファクトの中の実体に限り、リンクで外を指すデータベースは読まず、`-wal`・`-journal`は写さない（`W_BROWSER_DATABASE_UNREADABLE`）。証拠のファイルを`sqlite3`で開かない（読み取り専用で開いても、WALのあるデータベースでは`-shm`を作ろうとし、ホットジャーナルがあれば戻そうとする）。写したものは、そのファイルを読み終えたら消す。値はバイト列のまま受け取り（`text_factory=bytes`）、10.11節「列の変換規則」でTEXTに変える。Chromiumの`meta`表の値にもUTF-8として読めないものがある
- **複数の表を読むCapability**（カタログの`tables`）は、同じデータベースの表を宣言の順に読み、行に表の名前（`source_table`）を付ける。`chromium_autofill_profiles`（`autofill_profiles`）は、`autofill_profiles`と`guid`で結ぶ表を同じ作業用のコピーから読み、1つの`guid`の行をまとめる（10.11節「Chromiumの版112以前の住所」）
- **`chromium_content_settings`・`chromium_permission_actions`**は、`Preferences`のJSONの`profile.content_settings`だけを読む（10.11節「Chromiumのコンテンツ設定と許可の操作」）。`chromium_content_settings`はパターンBで`BrowserChildTableRunner`、`chromium_permission_actions`はパターンAで`BrowserRunner`が担う
- **Internet Explorer**（エンジン`ie`）は、プロファイルではなく`browser_dir`のユーザーのディレクトリごとに`files`を探す。`WebCacheV*.dat`はdirtyならログを適用したコピーを読み（本章「ESEのトランザクションログの適用（SRUM・UAL・IEのWebCache）」）、`dissect.database.ese`で表を読む。`index.dat`は証拠のファイルを読み取りで開き、ハッシュの表からレコードをたどる（作業用のコピーは作らない）。4つのCapabilityはどれもパターンBで`BrowserChildTableRunner`が担う
- **`chromium_transport_security`**は、`TransportSecurity`のJSONを読み、ハッシュしたホストに名前を付けるために同じプロファイルの`History`・`Network/Cookies`・`Cookies`も作業用のコピーで読む。それらが無い・読めないときも行は残す（10.11節「ChromiumのHSTSの記録」）
- **mozlz4**は、先頭8バイトの`mozLz40\0`、続く4バイト（リトルエンディアン）の展開後の大きさ、LZ4のブロックの順であり、`dissect.util.compression.lz4`で展開する
- **SNSS**は証拠のファイルを読み取りで開き、先頭から順にコマンドを読む（10.11節「Chromiumのセッション」）。作業用のコピーは作らない。`chromium_session_navigations`・`chromium_session_commands`は、それぞれ同じファイルを読み、自分の行だけを格納する
- **復号素材は実行中のメモリだけに置く。** `RunContext.browser_decryption`が持つDPAPI・KSP素材と秘密を使い、Chromiumの`Local State`とFirefoxの`key4.db`からプロファイルの鍵を導く（7章「ブラウザ復号素材の構築」、10.11節「ブラウザの暗号化された値」）。鍵・秘密をraw出力、`details`、警告、例外文、ログへ書かない。同じプロファイルを読む1タスクの中では導出した鍵を再利用し、タスクを越えるキャッシュをファイルへ作らない
- **暗号文は常に残す。** 復号できた値は暗号文の隣の`decrypted_*`列へ書き、元の列を置き換えない。認証・ホスト束縛・padding・UTF-8のいずれかを確認できなければ平文を一部も書かず、その列をnullとする。1件の失敗で同じファイルの他の行を止めない
- **LevelDB**は証拠のディレクトリの`*.log`・`*.ldb`・`*.sst`を読み取りで開き、ディレクトリの中のすべてのレコードを読んでから行を格納する（`is_latest`はディレクトリのすべてのレコードで決まる。10.11節「LevelDBの読み方」）。作業用のコピーは作らず、LevelDBのライブラリでデータベースとして開かない（開くとログを表へ書き出し、`LOCK`・`LOG`を書く）。`chromium_indexeddb`は、ブロブのファイルに移した値を、その`.indexeddb.blob`のファイルを読み取りで開いて読み、外部オブジェクトのファイルは有無だけを確かめる。アーティファクトの外を指すリンクのファイルは読まず、無いものとして扱う（10.11節「ChromiumのIndexedDB」）。`chromium_file_system_entries`は、サイトを求めるために`File System/Origins`のLevelDBと`WebStorage/QuotaManager`（SQLiteの作業用のコピー）も読み、データのファイルは有無と大きさだけを確かめる（10.11節「ChromiumのFile System」）
- **blockfile**（Chromiumのキャッシュ）は、証拠の`index`・`data_*`・`f_*`を読み取りで開き、`index`からたどれるエントリだけを読む（10.11節「Chromiumのキャッシュ」）。作業用のコピーは作らない。本体は格納せず、SHA-256を求めるために読む。アーティファクトの外を指すリンクのファイルは読まない
- **simple形式**（Chromiumのsimple形式のキャッシュ）は、証拠のキャッシュのディレクトリの`index`・`<ハッシュ>_0`・`_1`・`_s`・`index-dir/the-real-index`と、Cache Storageでは親の`index.txt`を読み取りで開き、`_0`のファイルを1つずつ読む（10.11節「Chromiumのsimple形式のキャッシュ」）。作業用のコピーは作らない。本体は格納せず、SHA-256を求めるために読む。アーティファクトの外を指すリンクのファイルは読まない
- **cache2**（Firefoxのキャッシュ）は、証拠の`cache2/entries/`・`doomed/`・`trash<番号>/`のファイルを読み取りで開き、1ファイルずつ読む。先に`cache2/index`・`index.log`を読み、`entries/`のファイルに索引の統計を加える（10.11節「Firefoxのキャッシュ」）。作業用のコピーは作らない。データは格納せず、SHA-256を求めるために読む。アーティファクトの外を指すリンクのファイルは読まない
- **FirefoxのIndexedDB**は、SQLiteのファイルを他のSQLiteと同じく作業用のコピーで読み（`-wal`・`-journal`も写す）、外部に置いた値と`.files`のファイルを証拠から読み取りで開く（10.11節「FirefoxのIndexedDB」）。アーティファクトの外を指すリンクのファイルは読まず、無いものとして扱う
- **FirefoxのLocal Storage**（`firefox_ls`）は、SQLiteのファイルを他のSQLiteと同じく作業用のコピーで読み、値をSnappyで展開して文字に直す（10.11節「FirefoxのLocal Storage」）
- **ファイル単位の失敗は、他のファイルの行を残す。** 開けないSQLite・読めないJSON・復号鍵の無い版5のSNSS、フッターが不正なLevelDBの表は、そのファイルから0件とする（`W_BROWSER_DATABASE_UNREADABLE`・`W_BROWSER_JSON_INVALID`・`W_BROWSER_SESSION_ENCRYPTED`・`W_BROWSER_LEVELDB_INVALID`）。版5のSNSSで1コマンドだけ復号できなければ、その長さで次へ進み、後ろのコマンドを残す（`W_BROWSER_DECRYPTION_FAILED`）。LevelDBのログの壊れたレコードと表の読めないブロックは、それを飛ばして残りを読む（`W_BROWSER_LEVELDB_INVALID`）。キャッシュの読めないブロックは、そのエントリか流れを飛ばして残りを読む（`W_BROWSER_CACHE_INVALID`）。simple形式の読めない`_0`は、そのエントリを飛ばして残りを読む（同）。Chromiumのキャッシュで`index`を読めなければ0件とする（同）。Firefoxの`cache2`の形の合わないファイルは、`other`の行として残す（同）。Firefoxの`cache2/index`を読めなければ索引の統計の列をnullとし、`index.log`を使えなければ`index`の値だけを使う。どちらでもエントリのファイルの行はすべて残す（同）。読めないIndexedDBの値は、ChromiumでもFirefoxでも値をnullとして行を残す（`W_BROWSER_INDEXEDDB_VALUE_UNPARSED`）。展開できないFirefoxのLocal Storageの値も、値をnullとして行を残す（`W_BROWSER_LOCAL_STORAGE_VALUE_UNPARSED`）。SNSSの途中で形を読めなくなった場合も、それまでのコマンドの行を残す（`W_BROWSER_SESSION_INVALID`）。SQLiteの表を読む途中で読めなくなった場合は、それまでに読んだ行を残す（`W_BROWSER_DATABASE_UNREADABLE`。10.11節「SQLiteのファイルの読み方」）。いずれもタスクは`completed`とし、`reason`に`source_file`と理由を書く
- **暗号化したブックマークのファイル**（`EncryptedBookmarks2`等）は、ファイル全体をプロファイルの鍵で復号してから`Bookmarks`と同じ規則で読む。復号できなければそのファイルから0件とし、`--secrets`なしは`W_BROWSER_BOOKMARKS_ENCRYPTED`、指定したときは復号の警告を記録する（10.11節「Chromiumのブックマーク」）
- 上記の版5の鍵不足は、`--secrets`を指定しない従来経路では`W_BROWSER_SESSION_ENCRYPTED`、指定したが鍵を導けない場合は`W_BROWSER_DECRYPTION_KEY_UNAVAILABLE`とする
- **プロファイルが1つも無いアーティファクトは`E_INPUT_NOT_FOUND`とする。** カタログの`engine`のプロファイルが無いだけ（Firefoxだけのディレクトリで`chromium_*`を実行する等）は、0件で`completed`とする
- raw出力は持たない（本章「外部プロセスを持たないRunnerのraw出力規約」）
- `runner_version`は1から始める（本章「Runner自身の版」）。カタログの列・規則を変えて行の値が変わる変更では上げる。カタログに列を加えて`details.undeclared_columns`の値がカラムへ移る変更も、行の値が変わるため上げる

### Hayabusaの起動（HayabusaRunner）

`HayabusaRunner`はHayabusa 4.6以上を前提とし、`evtx_dir`に対して次の形で起動する。

```text
hayabusa dfir-timeline -d <evtx_dir> -o raw/hayabusa/hayabusa_timeline.jsonl -t jsonl -O -p atoami -w -L -b
```

- `-t jsonl`: 検知1件を1行とするJSONLで書く
- `-O`: 時刻を元のISO 8601（UTC）のまま書く
- `-p atoami`: `setup-tools`が足す出力プロファイルを使う（下記「出力プロファイル」）
- `-w`: 対話のウィザードを省き、引数で選んだルールの絞り込みで走査する。ノイジーなルール等の除外と、読むEVTXのチャネルによるルールの絞り込みは、Hayabusaの既定のままとする
- `-L`: ファイル・レジストリの監査（SACL）が要るSigmaルールの、既定の除外を解除する。4.6.0からこれらは指定しなければ使われず、監査を有効にしたホストの検知が黙って落ちるためである（ADR-0281）
- `-b`: チャネル名を略記へ置き換えない（10章「channelとlevelの正規化」、ADR-0017）

**作業ディレクトリとエラーログ。** Hayabusaは読めなかったEVTXを標準出力・標準エラーでなく、起動時の作業ディレクトリの`logs/errorlog-<時刻>.log`へ書き、そのEVTXを除いたまま終了コード0で終わる。作業ディレクトリを指定しないと、ログは親プロセス（MCPサーバ等）の作業ディレクトリへ落ち、ケースのrawの保全・片付け・完了検証の外に残る。Runnerは次のとおり扱う（ADR-0161）。

- Hayabusaだけ、作業ディレクトリを`raw/hayabusa/`にして起動する。ログは`raw/hayabusa/logs/`に残る。他のツールの作業ディレクトリは変えない。ルール（`rules/`、`rules/config`）は実行ファイルの隣から解決されるため、作業ディレクトリを変えても読める。実行ファイル・`-d`・`-o`は絶対パスで渡す
- `-Q`（ログを書かない）は使わない。ログが読めなかったファイルを知らせる唯一の手段であるため
- 起動の後、`raw/hayabusa/logs/errorlog-*.log`を読み、`Failed to open evtx file: <パス>`の行（`<パス>`が`-d`で渡したディレクトリの下のファイルに一致し、その後に行の終わりが続くものに限る。ファイル名は改行を含みうるため、ログの本文で照合する。ADR-0242）ごとに`W_EVTX_FILE_UNREADABLE`を1件、ファイル単位で記録する（14.2節「warning code定義（HayabusaRunner）」）。タスクは`completed`のままとする。ログに他の種類の行があっても記録しない
- `raw_output_paths[]`には`raw/hayabusa`（ディレクトリ）と`raw/hayabusa/hayabusa_timeline.jsonl`を宣言する。実行の前の片付けは、ディレクトリを`logs/`ごと消すため、再実行が前回のログを残さず、前回のログの行が今回の警告になることもない。完了の検証（7章「完了マーカーの検証」）はどちらも要る。ディレクトリが残ってもタイムラインのJSONLが無ければ、完了マーカーでスキップせず再実行する。`logs/`は、読めないファイルが無い実行では作られないため宣言せず、検証もしない

**出力プロファイル。** `atoami`は、Hayabusaの`verbose`の欄に`AllFieldInfo`（イベントの全項目を元の名前で持つ）を加えたプロファイルである。`AllFieldInfo`は正規化ディメンションの材料にだけ使い、`details`には残さない（10章「正規化ディメンション」、ADR-0268）。Hayabusaはプロファイルを実行ファイルの隣の`config/profiles.yaml`から読み、場所は指定できないため、`setup-tools`が導入のたびに配布物へ書き足す（11章「Hayabusaの出力プロファイル」）。手で置いたHayabusaには、次の内容をこのファイルへ足す。

```yaml
atoami:
    Timestamp: "%Timestamp%"
    RuleTitle: "%RuleTitle%"
    Level: "%Level%"
    Computer: "%Computer%"
    Channel: "%Channel%"
    EventID: "%EventID%"
    MitreTactics: "%MitreTactics%"
    MitreTags: "%MitreTags%"
    OtherTags: "%OtherTags%"
    RecordID: "%RecordID%"
    Details: "%Details%"
    ExtraFieldInfo: "%ExtraFieldInfo%"
    AllFieldInfo: "%AllFieldInfo%"
    RuleFile: "%RuleFile%"
    RuleID: "%RuleID%"
    EvtxFile: "%EvtxFile%"
```

- プロファイルが無い・`config/profiles.yaml`が無い・壊れている場合、Hayabusaは理由を標準出力の`[ERROR]`の行に書き、出力を作らずに終了コード0で終わる。Runnerは`E_TOOL_OUTPUT_MISSING`とし、最初の`[ERROR]`の行と、`atoami setup-tools install --tool hayabusa`で入れ直せることを添える
- 出力の行に`AllFieldInfo`が無いか、オブジェクトでなければ`E_PARSE_FAILED`とし、同じ案内を添える。同じ名前で`AllFieldInfo`を持たないプロファイルがあると、正規化ディメンションが黙って`null`になるためである
- どちらもタスクの失敗とし、`verbose`へ切り替えない

Hayabusa 3.xには`dfir-timeline`が無く（3.xのJSONL出力は`json-timeline -L`）、4.0〜4.5には`dfir-timeline`の`-L`が無い。これらで起動すると、Hayabusaは標準エラーに`unrecognized subcommand 'dfir-timeline'`または`unexpected argument '-L'`と書いて0以外の終了コードで終わる。Runnerはこれを`E_TOOL_EXEC_FAILED`とし、いずれかの文言があるときに限り、Hayabusa 4.6以上が必要であることと、`atoami setup-tools update --tool hayabusa`で更新できることを添える。新しいエラーコードは設けない。版を調べて旧い版のコマンドへ切り替えることもしない（ADR-0037、ADR-0281）。4.0で変わった出力の値は10章「event_timeline」を正本とする。

### NTFS_METADATA_DIRにおける構成ファイルの解決

`ntfs_metadata_dir`は`$MFT`・`$J`・`$LogFile`・`$SDS`・`$Boot`を含むディレクトリであり、Runnerはディレクトリ全体ではなく自身が担当するファイルをツールへ渡す（3.1.1節）。次を規約とする。

- 別名解決（`$UsnJrnl%3A$J` → `$J`等）は共通ヘルパーに集約し、Runnerごとに重複実装しない。ADSのファイル名表現は収集ツールごとに異なるため、対応表の更新点を1箇所に保つ
- `$J`・`$LogFile`を扱うRunnerは、同一ディレクトリ内の`$MFT`をパス解決用の副入力として読む。副入力はRunnerが自身のアーティファクト内から解決するものに限り、他アーティファクトを参照しない
- 担当ファイルが存在しない場合は`E_INPUT_NOT_FOUND`で失敗させず、`W_INPUT_OPTIONAL_FILE_MISSING`を記録して0件で`completed`とする。`$MFT`のみが必須であり、その他は収集されていないことが正常系として頻出する。0件で完了する場合も、ディスパッチ表が宣言する`raw/`ディレクトリは空で残す。完了マーカーが`raw_output_paths`としてそれを列挙し、差分実行はその実在を検証するため（7章「完了マーカーの検証」）、残さないと当該タスクが差分実行のたびに再実行される
- 副入力の`$MFT`が存在しない場合も失敗させない。パス解決を行わずに実行し、Capability固有のwarning（`usn_journal`では`W_USN_PARENT_PATH_UNRESOLVED`）を記録する

複数Runnerが同一アーティファクトの異なるファイルを読むが、出力先Capabilityが異なるため`normalized.sqlite`は共有しない。7章の直列実行契約は`host × artifact × capability`単位であり、本構成でも並列実行の制約は増えない。

### REGISTRY_DIR / LNK_DIRにおけるユーザー単位ディレクトリ構成（推奨規約）

`registry_dir`・`lnk_dir`は複数ユーザー分のファイル（NTUSER.DAT/UsrClass.dat、LNK/JumpList等）を一括収集したディレクトリを対象とすることが多い。収集元でユーザー単位のサブフォルダ構成（例: `<root>/<username>/NTUSER.DAT`、抽出ステージの`lnk_dir`なら`Users/<username>/…`）を維持しておくと、後段のMCPクエリ側でユーザー相関を得やすくなる。

- 本構成は**推奨規約であり強制ではない**。フラットな収集構成（サブフォルダ分離なし、ファイル名リネームあり/なし）も受理する
- `registry_entries.hive_path`・`lnk_files.source_file`・`jumplist_files.source_file`はアーティファクト内の相対パスであり（上記「トランザクションログの名前」の一時ディレクトリを介した場合も元のファイルを指す）、収集時のサブフォルダ構成（`<username>/…`）がそのまま現れる（10章「共通規約」）
- ユーザー単位の対応情報は`_meta.json`や`normalized.sqlite`側には一切持たせない。`case.yaml`の`metadata.user_map`（4.3節）として保持し、解決はMCPクエリ時に行う
- サブフォルダ構成が守られておらず`metadata.user_map`も未設定の場合、ユーザー相関は得られない（NULL）。これはエラーではなく、正規化レコード自体は通常どおり生成される

### MEMORY_DIRの処理方針（Volatility Runner）

`memory_dir`（3.1.2節）はディレクトリ全体をツールへ渡せない。Runnerは主イメージ1つとcompanion（pagefile等）を解決し、Volatility 3のCLIオプションへ束ねる。

#### 1つのRunnerクラスがすべてのMemory系Capabilityを担う

Memory系Capabilityはすべて`atoami.runners.memory.volatility.VolatilityRunner`が担う。Runnerは`RunContext`のCapabilityとホストOSから、実行するプラグインの並びをプラグインカタログ（10.1節）で引く。Capabilityごとの変換コードは持たず、すべてのプラグインの出力を10.1節の規則で同じように変換する。判断の経緯はADR-0066。

- `_source`はどのCapabilityでも`atoami.runners.memory.volatility.VolatilityRunner`である。ストアはCapabilityごとに別のため（9章）、同じ値でも行の出どころは区別できる
- 1つのCapabilityに複数のプラグインが並ぶ場合（10.1節「Capabilityの単位と名前」）も、1回のタスクで並ぶプラグインをすべて実行する。プラグインごとにRunnerを分けると、7章の**同一Capabilityグループ直列実行契約**により並列化の余地が消える
- プラグイン間の並列度はRunner内部で制御する（本節「並列度とtimeout」）。Capability間の並列度はSchedulerの`concurrency.max_workers`が決める
- 実行するプラグインは`config.yaml`では指定しない。カタログが決める（5章）
- `datetime`の列を2つ以上持つCapabilityでは親子テーブル（10.1節「時刻を2つ以上持つCapability」）へ、それ以外ではフラットな`records`へ書く。どちらかは`CHILD_TABLE_SPECS`に当該Capabilityの宣言があるかで決まり、その宣言はカタログから導く（SRUM系と同じ）

#### 実行フェーズ

Volatilityはシンボル（Windows ISF）をMicrosoftシンボルサーバから自動取得し、取得結果をパッケージ配下の`symbols/`と`%APPDATA%\volatility3`（`identifier.cache`・`data_<hash>.cache`）へ保存する。後者の書き込みはアトミックではなく、コールドスタート時に複数プロセスが同一シンボルを同時取得すると競合する。これを避けるため実行を2フェーズに分ける。

| フェーズ | 対象                      | 内容                                                                                                  |
| -------- | ------------------------- | ----------------------------------------------------------------------------------------------------- |
| A        | アーティファクト単位で1回 | `windows.info.Info`（Linuxは`linux.boottime.Boottime`）を実行し、シンボル取得と解析可否判定を済ませる。Windowsでは続けてページファイルの表を読む（本節「ページファイルの表」）。スワップ層は渡さない |
| B        | プラグイン単位            | 各プラグインを起動する。フェーズAが完了しているためシンボル取得は発生せず、並列実行できる             |

フェーズAは同一アーティファクトに対して1回に限る。同一`artifact_id`の異なるCapabilityタスクはScheduler上で並列実行されるため（7章「グループ間は並列実行してよい」）、排他はRunner側で行う。

- 排他はアーティファクト単位のロックファイル（`_volatility/warmup.lock`、9章）に対するOSのファイルロックで行う。ESEのログの適用と同じ方式であり（本章「ESEのトランザクションログの適用（SRUM・UAL・IEのWebCache）」、ADR-0080）、ロックはプロセスの終了で外れる。ロックを待ったタスクは、取得した後に完了マーカーを確かめ、一致すればフェーズAを実行せずに続行する。強制終了されたタスクが残したロックを待ち続けることはない。ロックが守るのはワーカーの寿命で、起動済みのVolatility本体はワーカーの終了で止まる（7章「外部ツールの停止」、ADR-0081）
- 完了マーカー（`_volatility/warmup.json`）には主イメージのパス・サイズ・更新時刻、フェーズAで実行するプラグインの一覧、ページファイルの表の読み方の版を記録し、一致しない場合はフェーズAを再実行する。アーティファクト差し替え（4.4節）後に古い判定を再利用しないため、また表の読み方を変えたとき（本節「ページファイルの表」）に古い読み方で失敗した結果を再利用しないためである。表の読み方の版は、プラグインが表を読む方法を変えたときに1上げる
- フェーズAが失敗した場合、当該アーティファクトの全プラグイン実行を試みずタスクを失敗させる。シンボルが解決できない状態で個々のプラグインを起動しても同じ失敗をプラグイン数だけ繰り返すだけである
- ページファイルの表を読めないことはフェーズAの失敗としない。既定順序に戻して続ける（3.1.2節）
- Linuxで失敗した場合に限り`banners.Banners`を追加実行し、検出したカーネルバナーを`E_TOOL_MEMORY_SYMBOLS_NOT_FOUND`の詳細へ含める。LinuxのISFは自動取得の対象外であり、どのシンボルを用意すべきかを提示しないと調査員が次の操作を決められない。`banners`は物理レイヤ全体を走査するため、失敗時以外は実行しない

#### ページファイルの表

スワップ層に渡すページファイルの番号は、メモリイメージのカーネルのページファイルの表から決める（3.1.2節。ADR-0077・ADR-0078）。表は自前のVolatilityプラグイン`paging_files.PagingFiles`で読む。

- プラグインはレンダラと同じディレクトリに置き（本節「型付きJSON Lines」）、`-p`で読み込ませる。Volatilityと標準ライブラリだけを使う
- 表の配列は、`MiSystemPartition`のシンボルがあればそこから作る`_MI_PARTITION`の`Vp.PagingFile[0..15]`（Windows 10以降）、無ければ`MmPagingFile`のシンボルの`_MMPAGING_FILE`へのポインタ16個の配列（Windows 7〜8.1）とする。Windowsの版では分けず、シンボルの有無で決める。配列のうちNULLでない要素の`_MMPAGING_FILE`ごとに1行を出す。列は`Number`（`PageFileNumber`）・`Name`（`PageFileName`。名前が無ければ空文字列）・`Size`（ページ数）とする
- どちらのシンボルも無い、または要素を読めない場合はプラグインを失敗させる。部分的に読めた表で番号を決めると、読めなかった要素の番号のファイルを取り違えうるためである。Runnerは失敗を「表を読めない」として扱う
- フェーズAでスワップ層なしに`-r typedjsonl`で実行し、出力を`_volatility/paging_files.PagingFiles.jsonl`へ保存する。warm-upを共有する全Capabilityのタスクはこの出力から同じ対応を作る
- 表の要素とファイルの対応・警告は3.1.2節の規則に従う。警告は対応を作った各タスクが記録する

#### 起動オプション

```text
vol -q -p <自前プラグインのディレクトリ> -r typedjsonl [--single-swap-locations <0番のファイル> <1番のファイル> ...] -f <主イメージ> <プラグイン完全修飾名>
```

- **保存済み設定の再利用（`--save-config` / `-c`）は行わない。** スワップ層を含む設定を`-c`で読み込むと、プールスキャン系プラグイン（`psscan`・`netscan`）が`Scan Failure: 'swap_layers0'`で走査を中断し、**エラーを返さないまま0件になる**。フォレンジックにおいて「静かに0件」は許容できない失敗形態であるため、上流が想定する直接起動のみを用いる
- `--single-swap-locations`は可変長引数であり、直後にプラグイン名を置くとプラグイン名がスワップファイルとして解釈される。**必ず`-f`等の別オプションを間に挟む**
- `--single-swap-locations`の位置がページファイル番号になる。対応するファイルの無い番号には空文字列を置く。Volatilityは空文字列の位置に層を作らず、番号だけを進める（2.28.2で確認）。対応するファイルの最大の番号より後ろは置かない。対応するファイルが1つも無ければオプション自体を付けない
- プラグインへ引数は渡さない。ダンプ等の任意オプションも指定しない（10.1節「対象とするプラグイン」）
- Volatility自身の`--parallelism`は既定の`off`のままとする。孫プロセスが生じるとキャンセル時のプロセスツリー停止（7章）が煩雑になる
- 標準出力は直接rawファイルへ書き出す。rawはプラグインごとに`raw/volatility/<プラグイン完全修飾名>.jsonl`へ保存する
- フェーズAの出力（`windows.info.Info`・`paging_files.PagingFiles`）はアーティファクト単位の情報であり、Capability配下ではなく`_volatility/`へ保存する（9章）

#### 型付きJSON Lines

出力には本プロジェクトのレンダラ`typedjsonl`を用いる。レンダラは`atoami/runners/memory/volatility_plugins/`に置くVolatilityのプラグインファイルであり、`-p`でそのディレクトリを渡すとVolatilityのCLIが読み込む。ページファイルの表を読むプラグイン（本節「ページファイルの表」）も同じディレクトリに置く。どちらもVolatilityの環境（venv）の中で動くため、Volatilityと標準ライブラリだけを使い、`atoami`を読み込まない。

Volatility同梱の`json`・`jsonl`レンダラは列の型を出さず、欠けた値も型によって`null`と`"N/A"`に分かれる。10.1節の変換規則は列の型と欠け方の種類に依るため、両方を出すレンダラを持つ。

| 行       | 形                                                              | 内容                                                                     |
| -------- | --------------------------------------------------------------- | ------------------------------------------------------------------------ |
| 1行目    | `{"columns": [{"name": <列名>, "type": <型名>}, ...]}`          | プラグインが宣言した列。型名はモジュールを含む完全名（`builtins.int`等） |
| 2行目〜  | `{"depth": <深さ>, "values": [<値>, ...]}`                      | 1行に1ノード。ツリーは深さ優先の出力順。深さは最上位が1                  |

Volatilityの`conversion.wintime_to_datetime`は実行するOSで結果が変わる（Windowsは1970年より前を変換できない）。`typedjsonl`は読み込まれた時にこの関数を差し替え、OSに依らず同じ日時を返す（ADR-0275）。

値はJSONの値（数値・文字列・真偽値）か、欠けた値を表す`{"absent": "<型名>"}`（`UnreadableValue`等）である。`datetime`はタイムゾーン付きのISO 8601文字列、バイト列は16進文字列で出す。見出し行は行を出す前に出すため、0行のプラグインも見出し行だけを出す。

#### 見出し行の照合

Runnerは各プラグインの見出し行を、カタログの`columns.json`が記録する当該プラグインの列（名前・型・並び）と照合する。一致しなければ当該プラグインを`E_TOOL_OUTPUT_SCHEMA_MISMATCH`で失敗させ、行を1つも格納しない。固定しているVolatilityの版とカタログを生成した版が食い違うと、列の増減がスキーマとずれたまま格納されるためである。見出し行が無い出力（プラグインが列を宣言する前に止まった）も同じエラーとする。対処はカタログの作り直しである（10.1節「プラグインカタログ」）。

#### 並列度とtimeout

- Runner内のプラグイン並列度は`plugin_workers`（既定2）で制限する。Scheduler側の`max_workers`と積算されるため、無制限にすると総プロセス数が制御不能になる
- timeoutはプラグイン単位で適用する。1プラグインのtimeoutは当該プラグインのみを失敗させ、他プラグインの結果は保存する
- 一部のプラグインだけが失敗した場合は`W_MEMORY_PLUGIN_FAILED`を記録して`completed`とする
- 対応していないプラグイン（本節「対応していないプラグイン」）は失敗に数えない
- **Capabilityのプラグインがすべて失敗した場合はタスクを失敗させる。** 行を生成できる入力が1つも無いため、0件で`completed`とすると「メモリ上に該当が無かった」と区別できなくなる。見出し行を出して0行で終わったプラグインは失敗ではない（そのプラグインが該当を見つけなかった）
- キャンセル（`E_CANCELED_DURING_TOOL_RUN`）は部分失敗に含めない。残りのプラグインの結果で`completed`とせず、タスクを`canceled`で終える（`docs/design/07-job-scheduler.md`「部分出力の扱い」）。記号取得（ウォームアップ）中のキャンセルも、記号が無いという失敗に読み替えない
- Capabilityに当該OSのプラグインが無い場合（カタログの`os`とホストOSが合わない）は、resolverが選ばないため起動されない（6章）

#### 対応していないプラグイン

Volatilityのプラグインには、イメージのWindowsの版やアーキテクチャを扱わないものがある（x64だけに対応するもの、特定の版の構造を知らないもの）。再試行しても結果は変わらないため、失敗ではなく対象外として記録する。判断の経緯はADR-0079。

- 次のいずれかで終わったプラグインを、対応していないものとする
  - Volatilityの標準エラーに出たトレースバックの最後の例外が`NotImplementedError`である。Volatilityのプラグインは、扱わない版・アーキテクチャをこの例外で示す
  - 要件の検証に失敗し（`Unable to validate the plugin requirements`）、満たせなかった要件がすべて`kernel`の下の項目であり、かつ同じイメージのフェーズAで`windows.info.Info`が成功している。シンボルの不足やイメージの破損では`windows.info.Info`も失敗するため、プラグインのアーキテクチャの要件だけが合わない場合に限られる
- 判定は例外の型名と要件の名前で行い、例外の文言には依存しない
- Capabilityのプラグインがすべて対応していない場合は、タスクを`skipped`とし、`error_code`を`E_TOOL_PLUGIN_UNSUPPORTED`、`error`に各プラグインの名前とVolatilityの例外の文言を記録する（3.4節）。行は格納しない
- 一部のプラグインだけが対応していない場合は、残りのプラグインの結果で通常どおり扱い、`W_MEMORY_PLUGIN_UNSUPPORTED`を記録する。残りのプラグインがすべて失敗した場合は、本節「並列度とtimeout」のとおりタスクの失敗とする
- `skipped`は差分実行でスキップされず、次の`run`で判定し直す（7章「差分実行」）。Volatilityを更新して扱えるようになれば、そのまま解析される

#### 出力

- 各プラグインのrawファイルを1行ずつ読み、10.1節の規則で変換して逐次に`_merge_and_export()`へ流す（本章「ツール出力の逐次処理とメモリ（全Runner）」）。プラグイン間の引き当ては行わない
- ツリーの`parent_row_index`は、深さごとに直近の行の`row_index`を持つスタックで決める。保持量はツリーの深さに比例する
- 複数のプラグインが並ぶCapabilityでは、カタログの並びの順にプラグインの行を流す

#### Runner自身の版

`VolatilityRunner`の`runner_version`（本章「Runner自身の版」）は、10.1節の変換規則を変えたとき、カタログ（`capabilities.yaml`・`columns.json`）を変えたとき、およびページファイルの番号の決め方（3.1.2節）を変えたときに1上げる。番号の決め方はスワップ層から読む内容を変えるため、出力の変更である。カタログの変更はMemory系Capabilityの列や対象を変えるため、出力の変更である。版はすべてのMemory系Capabilityで共通であり、上げると既存のケースの全Memory系Capabilityが次の差分実行で再実行される。

### 休止状態の主イメージ

主イメージが休止状態の主イメージ（3.1.2節）の`memory_dir`では、`VolatilityRunner`のタスクを実行せず`skipped`（`E_TOOL_PLUGIN_UNSUPPORTED`）とする。Volatilityを起動せず、ウォームアップもしない。判定はresolverが行う（6章「休止状態の主イメージによるVolatilityのskip」）。起動して失敗させないのは、原因がシンボルの不足と区別できない失敗になるためである。

### MEMORY_DIRの処理方針（MemProcFS Runner）

MemProcFS（ufrisk/MemProcFS）のフォレンジックモードが書くCSVを、CSVごとのCapability（`mpfs_*`。10.12節）として格納する。Volatility 3と並ぶ2つ目のメモリ解析であり、Volatilityが読めない値（通信の持ち主等。12章）や、Volatilityに無い機能（圧縮メモリの展開、仮想マシンの検出）を補う。判断の経緯はADR-0208。

#### 1つのRunnerクラスがすべてのMemProcFS系Capabilityを担う

MemProcFS系Capabilityはすべて`atoami.runners.memory.memprocfs.MemProcFSRunner`が担う。対象は`memory_dir`（Windows）だけである。Volatility Runnerと同じく、Capabilityごとの変換コードは持たず、カタログ（10.12節）の宣言に従って同じ規則で変換する。

#### フォレンジックモードの共有

フォレンジックモードはイメージ全体を1回読み、すべてのCSV（10.12節）をまとめて作る。Capabilityごとに走らせるとイメージをCSVの数だけ読むため、**アーティファクトごとに1回だけ走らせ、そのCSVをすべてのMemProcFS系Capabilityのタスクで共有する**。ESEのログの適用（本章「ESEのトランザクションログの適用（SRUM・UAL・IEのWebCache）」、ADR-0080）と同じ形である。

- 結果は`<artifact_id>/_memprocfs/`（9章）に置き、`forensic.json`に入力の同一性（主イメージのパス・サイズ・更新時刻、MemProcFSに渡したページファイルのパス・サイズ・更新時刻、MemProcFSのパッケージの版、ELv2の内蔵規則の有無、`vmm.so`の隣の実行時のライブラリ（11章「MemProcFSの導入」）のうちあるものすべての名前とSHA-256（Linuxは`libMSCompression.so`・`libpdbcrust.so`・`libpdbcrust2.so`・`vmmyara.so`・`vmmyara2.so`、Windowsは`vmmyara.dll`）、本節の手順の版`FORENSIC_VERSION`）を記録する。ライブラリを含めるのは、有無や中身でCSVが変わるためである（圧縮の展開、PDBシンボル、`yara.csv`と同意したときの`findevil`の`YR_*`）。足す・消す・差し替えると共有のCSVは作り直す（足した後に、無いときの結果を使い回さない）
- タスクは、`forensic.json`が現在の入力と一致し、かつ`forensic.json`の一覧のCSVが`csv/`にすべて記録した大きさで残っていれば、`csv/`をそのまま読む。一覧のCSVが欠けている・大きさが違う場合（部分的な復元等）は一致しないものとして作り直す（固定した版が出さなかった`optional`のCSVは一覧に無いので、この判定に関わらない）。一致しなければ`forensic.lock`のOSのファイルロックを取り、もう一度確かめてから次の順で作り直す。同時に走るほかのMemProcFS系のタスクはロックで待ち、待った後の再確認で結果を読む
  1. `forensic.json`を消す（古い記録を、古い`csv/`に触れる前に無効にする）。続けて`attempt.json`に、入力の同一性と`run`の操作の`operation_id`を書く（駆動スクリプトを起動する前）
  2. 新しいCSVを`csv.new/`へ書く。駆動スクリプトは`/forensic/csv/`を列挙し、カタログで省かれうる（`optional`）と宣言していないCSVが無い、または写せなかった場合は失敗する
  3. 古い`csv/`を消し、`csv.new/`を`csv/`へ名前を変える
  4. `forensic.json`（写したCSVの名前と大きさの一覧を含む）を最後に書く（一時ファイルから置き換える）
- 作り直しが失敗したら`forensic.json`を書かない（`csv.new/`は消す）。`attempt.json`に失敗の分類を加える。成功したら`attempt.json`を消す
- **同じ`run`の操作のほかのMemProcFS系のタスクは、ロックを取った後に`forensic.json`が無く、`attempt.json`が同じ入力と同じ操作を記録していれば、走らせずに失敗する。** 分類は`attempt.json`の失敗の分類で、それが無ければ（作り直していたワーカー自身が強制終了され、分類を書けなかった場合）`E_TOOL_EXEC_FAILED`とする。同じ入力で毎回止まるイメージが、タスクの数（CSVの数）だけタイムアウトを重ねないため、また壊れたワーカーの後に同じ`run`で何度も起動しないためである。次の`run`（別の操作）は`attempt.json`を無視して走らせ直す
- `run`のキャンセルで止まった作り直しも、同じ操作の残りのタスクは走らせない（キャンセルで止まるため）。次の`run`で走らせ直す
- 結果は実行をまたいで残し、アーティファクトの差し替え・削除で`<artifact_id>/`ごと消える（9章）。`runner_version`は共有によって変わらない

#### 起動

MemProcFSは本体のプロセスに読み込まない。`setup-tools`が専用のvenvに置いた`memprocfs`パッケージ（11章「MemProcFSの導入」）を、そのvenvのPythonで自前の駆動スクリプト（`runners/memory/memprocfs_driver/driver.py`）として`-I`で起動する。ネイティブのコードの異常終了・停止が本体のワーカーやMCPサーバに及ばず、タイムアウトとキャンセルでプロセスごと止められるためである（ADR-0081）。駆動スクリプトは`memprocfs.Vmm(...)`をマウントせずに開き、フォレンジックモードの終了（`/forensic/progress_percent.txt`が100）を待ち、`/forensic/csv/`のCSVをすべて作業ディレクトリへ写して終わる。CSVは1 MiBずつ読む（5.19.4の`vfs.read()`は、IR03の20 MBの`timeline_all.csv`を16 MiBずつ読むと失敗した）。

**Windows以外では、駆動スクリプトは5.19.8より前のMemProcFSで解析・走査をしない。** 5.19.7までのLinux版は時刻を現地時刻として変換し、終了したプロセス（`PEB`・`EPROCESS`が0の行）の作成・終了時刻が解析するPCのタイムゾーンの分だけずれ、出力からは分からないためである。`setup-tools`で入れ直すよう示して失敗する（終了コード1）。解析とアドホックのどの起動にも効く。版を問う`--version`には答える。Windows版はWin32 APIで変換するので、版を見ない（ADR-0283）。

MemProcFSへ渡す引数は次で固定する。

| 引数 | 値 |
| ---- | -- |
| `-device` | 主イメージのパス。休止状態の主イメージ（3.1.2節）は`hibr://file=<パス>` |
| `-pagefile0`・`-pagefile1` | `metadata.swap_files`が`pagefile.sys`・`swapfile.sys`と名指すファイル（3.1.2節）。MemProcFSはページファイルの番号をファイルの種類で決めるため、この2つだけを渡す。どちらでもないページファイルは渡さず、`W_MEMPROCFS_SWAP_FILE_SKIPPED`を付ける |
| `-forensic` | `1`（SQLiteのデータベースをメモリ上に置き、ディスクに書かない） |
| `-disable-python` | MemProcFSのPythonプラグインの仕組みを読み込まない |
| `-waitinitialize` | 初期化を終えてから応答する |
| `-vm` | 仮想マシンを検出する（`virtualmachines.csv`）。検出した仮想マシンの中は解析しない |
| `-license-accept-elastic-license-2-0` | `config.yaml`の`memprocfs.accept_elastic_license_2_0`が`true`のときだけ（5章） |

- **外部のYARAの規則は渡さない**（`-forensic-yara-rules`を使わない）。Volatility Runnerと同じく、解析では外部の規則による走査をしない（10.1節「対象とするプラグイン」）。MemProcFSの内蔵のELv2の規則による走査だけは、利用者が同意したときに解析で走り、その一致を`yara.csv`に書く（下記）。同意していなければ`yara.csv`は書かれない（YARAのライブラリが無い）か見出し行だけ（ある）で、そのCapabilityは0行で完了する。行があれば他のCSVと同じく格納する（10.12節）。外部の規則によるメモリのYARA走査はアドホックの`memprocfs.yara`と`windows.vadyarascan.VadYaraScan`で行う（`docs/mcp/06-evidence-access.md`）。解析で外部の規則を渡すかは12章の未決事項である
- **ELv2の内蔵規則は既定で使わない。** FindEvilの`YR_*`の検出はElastic License 2.0の規則を使い、同意の引数が無いと動かない。利用者が`config.yaml`で同意したときだけ渡す。同意しなくても、FindEvilのYARAでない検出（`PE_INJECT`・`PROC_PARENT`・`PRIVATE_RWX`等）は動く
- **休止状態の主イメージ**（3.1.2節）は、`-device`に`hibr://file=<パス>`を渡す。固定しているMemProcFSは素のパスでも休止状態ファイルと判別するが（実物で確かめた）、判別できないファイルは生のダンプとして読みうるので明示する。パスに`,`・`;`・`=`があれば指定の区切りになるため、`E_INPUT_INVALID`でタスク（アドホックはジョブ）を失敗させる。`hibr://file=<パス>`がUTF-8で260バイト以上の場合も同じく`E_INPUT_INVALID`とする。MemProcFSは`-device`の値を260バイト（`MAX_PATH`）の欄へ写すためで、切り詰めた指定を渡さないよう、渡す前に長さを理由にして失敗させる。解析（`mpfs_*`）のタスクは`W_MEMORY_HIBERNATION_PARTIAL`を記録する。データの無いページがゼロで読まれ（本章「圧縮されたメモリイメージの展開」）、署名が`WAKE`のファイルは直近の休止状態の時点の内容で、行が0件でも「無い」の根拠にならないためである。この指定のために`runner_version`は上げない（本節「Runner自身の版」の例外）。警告はタスクを実行したときに記録する。この指定より前に完了したタスク（別の名前の休止状態ファイルは素のパスでも解析できた）は差分実行がそのまま使うので、警告を付けるには`reanalyze`する
- **YARAのライブラリが無ければ警告する。** MemProcFSはYARAの走査に、`memprocfs`パッケージのディレクトリのYARAのライブラリ（11章「MemProcFSの導入」）を実行時に読む。無ければ同意しても`YR_*`の検出と`yara.csv`は空になり、MemProcFSはそれを知らせない。同意したのに駆動スクリプトの`--version`がライブラリの無いことを返したら、`mpfs_findevil`・`mpfs_yara`のタスクは完了し（他の行は格納する）、`W_MEMPROCFS_YARA_UNAVAILABLE`を付ける。`setup-tools`で導入した構成では起きない（ADR-0209）
- シンボルはMemProcFSの既定に従い、Microsoftのシンボルサーバから取る（Volatilityと同じ。本章「実行フェーズ」）。取れないときは内蔵の情報で動き、読める値が減る

#### 出力

- タスクは`forensic.json`の一覧にある自分のCapabilityのCSVを、自分のCapabilityディレクトリの`raw/memprocfs/<名前>.csv`へ写してから読み、見出し行をカタログの列と照合する（本章「見出し行の照合」と同じく、一致しなければ`E_TOOL_OUTPUT_SCHEMA_MISMATCH`）。一覧に無いCSVは、カタログが`optional`と宣言したもの（10.12節。旧Windowsで書かれない`amcache_*`・`prefetch`等、YARAのライブラリが無いときの`yara.csv`。書かない条件を確かめたものに限る）なら0行で完了し、それ以外は`E_TOOL_EXEC_FAILED`で失敗する
- 行は10.12節の規則で変換して逐次に`_merge_and_export()`へ流す。MemProcFSの行をVolatilityの行と引き当てない
- `TaskResult.raw_output_paths`は、写した`raw/memprocfs/<名前>.csv`である（他のRunnerと同じくCapabilityディレクトリの中。完了の記録の検証（7章）はこれを確かめる）。`_memprocfs/`は解析の入力側の共有の生成物であり、`raw_output_paths`に載せない
- `tool_version`は駆動スクリプトが報告する`memprocfs`パッケージの版である（本章「外部ツールの版」）

#### 並列度とtimeout

フォレンジックモードは1つのアーティファクトに1つしか走らない（前節のロック）。`config.yaml`の`memprocfs.timeout_seconds`（既定3600）を超えたらプロセスを止め、そのタスクを`E_TOOL_TIMEOUT`で失敗させる。待っていた同じ`run`の他のタスクは、前節の`attempt.json`により走らせずに同じ分類で失敗する。1つの`run`で1つのアーティファクトのフォレンジックモードが走るのは、成功・失敗を問わず1回までである。

#### Runner自身の版

`MemProcFSRunner`の`runner_version`は、10.12節の変換規則やカタログを変えたとき、および本節のMemProcFSへの引数を変えたときに1上げる。版はすべてのMemProcFS系Capabilityで共通である。POSIXで`TZ=UTC0`にする変更でも上げた（版3。UTC以外のPCで解析した行の時刻が変わるため。ADR-0279）。このとき共有の記録の`forensic_version`（前節の入力の同一性）も上げたので、それより前の`_memprocfs/`は使い回さない。5.19.8に固定して`TZ=UTC0`をやめたときはどちらも上げない。同じ入力のCSVが同じ行になることを確かめたためである（ADR-0283）。Linuxの`setup-tools`が置くライブラリを増やしたとき（ADR-0230）も上げる（版2）。圧縮メモリの展開とPDBシンボルの有無で、同じ入力のCSVが変わるためである。ライブラリを入れ直す前に完了した解析は、版では区別できないので`reanalyze`する。ただし休止状態の主イメージの`hibr://file=`の指定（ADR-0228）では上げない。他のイメージの引数は変わらず、上げると全ケースのMemProcFSの解析がやり直しになるためである。PyPIのwheelから配布物への導入の切り替え（ADR-0231）でも上げない。Linuxで同じ入力のCSVが同じ行になることを確かめたためである（Windowsは未確認で、違いがあれば`reanalyze`する）。`memprocfs`の版の固定を変えたときは上げない（外部ツールの版は`tool_version`で記録する。本章「外部ツールの版」）。ただしCSVの見出し行が変わる版ではカタログを変えるため、上げることになる。

## バイナリの文字列の抽出（PstringsRunner）

`binary_strings`（10.10節）は`atoami.runners.strings.pstrings.PstringsRunner`（パターンA）が担う。外部ツールpstrings（https://github.com/mnrkbys/pstrings 。https://github.com/herosi/pstrings のフォーク、ADR-0151。`tools.pstrings`）でファイルを走査し、その出力（TSV）をrawとして残す。**文字列はTSVにだけ置き、`normalized.sqlite`には走査したファイルごとの1行だけを書く。** 文字列の検索とオフセットの範囲の取得は、MCPの`search_strings`がTSVを直接読んで行う（`docs/mcp/06-evidence-access.md`「`search_strings`」）。判断の経緯はADR-0085・ADR-0087。

### 入力

- 受理する型は`memory_dir`だけである
- 走査するファイルは、3.1.2節の規則で決めた主イメージと、`memory_dir`のページファイル（`pagefile.sys`・`swapfile.sys`と、`metadata.swap_files`の値に挙げたファイル）と、あれば`hiberfil.sys`である。`.vmsn`・`.vmss`は走査しない。`metadata.swap_files`の値が`hiberfil.sys`を挙げる場合は、利用者の指定を優先してページファイルとして扱う（そのまま1回だけ走査し、展開しない。持ち主の逆引きも同じ扱い）。圧縮された形式の主イメージと`hiberfil.sys`は展開して走査する（本節「圧縮されたメモリイメージの展開」）。ページファイルの表は読まない（番号は文字列の位置に関係しない）
- 主イメージが決まらない場合は、`VolatilityRunner`と同じく`E_INPUT_NOT_FOUND` / `E_INPUT_AMBIGUOUS_MEMORY_IMAGE`とする
- ファイルごとに、走査の前に完全性を検証する（ADR-0041と同じく、読むファイルに限る）

### 起動

```text
pstrings -e ascii,utf16le-ascii --line-ending lf -j <jobs> --temp-dir <一時ディレクトリ> -o <rawファイル> <ファイル>
```

- ファイルごとに1回起動し、主イメージ、続いてページファイルをパスの順に、最後に`hiberfil.sys`を走査する
- 展開して走査するファイルは、`<ファイル>`の代わりに`- --segments <区間の表>`を渡し、展開したバイト列を標準入力へ書く
- 符号化と最短の長さは固定する（10.10節）。`config.yaml`では変えられない
- `-j`は`pstrings.jobs`（5章「`pstrings`設定ブロック」）とする。Scheduler側の`concurrency.max_workers`と積算される
- 一時ディレクトリはCapabilityディレクトリの`_tmp/`とし、起動の前に空で作り、終了後に（失敗・キャンセルでも）削除する。システムの一時ディレクトリは使わない。Linuxの`/tmp`はメモリを使うtmpfsであることが多く、数GBの一時ファイルが解析ホストのメモリを圧迫するためである
- 標準出力は使わず、`-o`で`_tmp/`の中のファイルへ書かせる。rawの場所へ直接は書かない（本節「rawの公開」）
- timeoutは`pstrings.timeout_seconds`でファイル1つごとに適用する。超えたら`E_TOOL_TIMEOUT`でタスクを失敗させ、行を1つも格納しない（`_source`単位のdelete&insertの前に失敗するため、前回の行は残る）

### 圧縮されたメモリイメージの展開

ファイルをそのまま走査すると圧縮されたページの文字列が見えないため、次の形式は展開しながらpstringsの標準入力へ流す。展開した内容はファイルに書かない。判断の経緯はADR-0227。

| `container` | 判定 | 展開 |
| ----------- | ---- | ---- |
| `kdump` | 主イメージの先頭が`makedumpfile`（flattened形式）か`KDUMP   ` | 自前の読み取り。ページの圧縮はzlib・LZO・非圧縮だけを扱う |
| `avml` | 主イメージの先頭が`AVML` | 自前の読み取り。版2のsnappyのフレーム形式。ストリームの識別子、チャンクの展開後の上限（64 KiB）、CRC-32Cを確かめる |
| `hibernation` | 主イメージの先頭4バイトが`HIBR`か`WAKE`（LeechCoreが受け付ける署名）。`hiberfil.sys`は名前でこの形式とする | `tools.memprocfs`のPythonで駆動スクリプトを子プロセスとして起動し、`memprocfs`パッケージのディレクトリの`leechcore`のライブラリを`ctypes`で呼んで（`LcCreate`・`LcRead`）、`hibr://file=<パス>`を開いて物理メモリを読む |

- 判定は署名だけで決め、版やヘッダーの検査は判定の後に行う。署名に当たって扱えない版・途中で切れたヘッダーは展開の失敗であり、そのままの走査をしない
- 判定は主イメージと`hiberfil.sys`だけに行う。ページファイルは調べない。上の署名に当たらない主イメージは、そのまま走査する（`.lime.compressed`という名前でも署名で決める）
- LZO・snappyの展開は`dissect.util`、zlibは標準ライブラリを使う。OSのライブラリは使わない
- **展開の前に物理ページの地図を作る。** 物理アドレスの昇順の、重ならない区間の並びである。連続した区間1つをpstringsの`--segments`の1行（`base_offset`は物理アドレス、`owned_length`は区間の長さ、`extension_length`は0）とし、区間の順にバイトを書く。区間をまたぐ文字列は作らない
- したがって展開して走査したファイルのTSVのオフセットは**物理アドレス**である（10.10節`offset_space`）。ダンプが除いたページ（kdumpのページの除外等）は区間に無く、その文字列は出ない
- **展開できないときに、そのままの走査へ戻らない。** 次のどれかは失敗である: 地図が空・区間が重なる・昇順でない、扱わない変種（kdumpのsnappy・zstd・分割・未完了の印）、途中で切れている・展開した長さが宣言と違う、LeechCoreが開けない・読めないと返した、`hiberfil.sys`の署名が上の表に無い、パスに`,`・`;`・`=`がある（`hibr://`の指定の区切りになる）、`hibr://file=<パス>`がUTF-8で260バイト以上（LeechCoreの`LC_CONFIG.szDevice`の長さ。収まらない指定は切り詰めず、長さを理由に失敗させる）。読み取り・展開の失敗をゼロで埋めて進めない（`hibernation`のデータの無いページは下記）
- **LeechCoreのCの公開インターフェースを直接使う（ADR-0231）。** MemProcFSの本体（`memprocfs.Vmm`）はWindowsとして解析できないファイルを開けないが、LeechCoreはOSの解析をせずに物理メモリを読む。構造体`LC_CONFIG`（`dwVersion`は`0xc0fd0002`）と`LcCreate`・`LcGetOption`（`LC_OPT_CORE_ADDR_MAX`）・`LcRead`・`LcClose`だけを使い、定義は配布物の`leechcore.h`に合わせる（版を上げるときの確認は11章「MemProcFSの導入」）
- **`hibr://`の指定を使う。** 固定している版は素のパスでも休止状態ファイルと判別する（実物で確かめた）が、判別できないファイルは生のダンプとして開き、ファイル上の位置を物理アドレスと偽る。署名を先に確かめるのも同じ理由である
- **`hibernation`の限界。** LeechCoreが示す物理の地図は0から最大アドレスまでの1区間で、どのページのデータがあるかは分からない。区間の表はこの1区間である。ファイルにデータの無いページは、成功としてすべて0で返る。そのページの文字列は出ない。オフセットはずれないが、ページの境目の文字列は実際と違いうる。続きが切れるほか、直前のページがUTF-16LEの文字の1バイト目で終わると、代わりのゼロが2バイト目となって1文字多く出る（pstrings 2026.11.1で確かめた）。またゼロのページとデータの無いページは区別できず、無いページの数も出せない。このゼロはLeechCoreが成功として返すものであり、読み取りの失敗とは別である。失敗は失敗として受け取る。`LcRead`は読めないページがあれば失敗を返し、ゼロで埋めた結果を成功にしない（LeechCoreのソースで確かめた。固定している版そのもののソースではなく、データの無いページを含むと分かる実物でも未確認）
- 主イメージの失敗はタスクの失敗とし、行を1つも格納しない。`E_PARSE_FAILED`（メッセージに形式と理由）。`hibernation`の主イメージで`tools.memprocfs`が無ければ`E_CONFIG_TOOL_MEMPROCFS_REQUIRED`
- `hiberfil.sys`の失敗（`tools.memprocfs`が無い場合を含む）は、そのファイルの行を作らず`W_MEMORY_HIBERFIL_NOT_SCANNED`（形式と理由）を記録し、他のファイルは走査して格納する。以前は走査しなかったファイルのために、主イメージとページファイルの結果を失わせないためである。キャンセル・容量不足・pstringsの失敗とtimeoutは、他のファイルと同じくタスクの失敗とする
- `pstrings.timeout_seconds`は展開の時間を含めて、ファイル1つごとに適用する。地図を作る時間、LeechCoreへの問い合わせ、pstringsの実行は同じ1つの期限を分け合う
- LeechCoreを起動できない（実行の権限が無い等）のも展開の失敗である
- 実物で確かめていない範囲は12章「圧縮されたメモリイメージの文字列の残り」

### 圧縮メモリのストア（Windows 10以降）

Windows 10以降は使われていないページを圧縮してMemCompressionのストアに置くため、主イメージを走査してもその文字列は見えない。MemProcFSはそのページを展開して読めるので、主イメージについて、ほかの走査の後にストア行きのページの文字列を取り出す。判断の経緯はADR-0232。

- **対象:** 主イメージだけである。休止状態の主イメージは`hibr://file=<パス>`で開く。ページファイルは`MemProcFSRunner`と同じ規則で`-pagefile0`・`-pagefile1`に渡す
- **読み方:** `tools.memprocfs`のPythonで駆動スクリプトの`store-pages`を子プロセスとして起動する。MemProcFSは`-disable-python`・`-waitinitialize`で開き、フォレンジックモードは使わない。全プロセスの`vad_ex`の項目から、圧縮ストア行きのページ（`tp`か`proto-tp`が`C`）を選び、そのプロセスの仮想メモリとして4096バイトを読む
  - ストアそのものを持つ`MemCompression`（System（pid 4）の子の最小プロセス）は一覧しない。そのメモリは圧縮された塊で、持ち主ではない（MemProcFSが一覧できない試料もある）
  - 同じ内容のページは1つにまとめ、そのページを持つ(pid, プロセス名, 仮想アドレス)をすべて記録する。共有のセクションを複数のプロセスが指す場合と、別々のページが同じ内容の場合は区別しない（どちらもそのアドレスにその内容があった）
  - 読めないページと、すべて0が返ったページは捨て、どちらも「読めなかったページ」と数える。Windowsは0だけのページを圧縮ストアに置かない（要求ゼロにする）ので、0は展開できていないとみなす
- **出力:** 駆動スクリプトは、内容ごとのページを最初に現れた順に1つのファイル（`_tmp/`の中）へ書き、持ち主の表を別のファイルへ書く。pstringsは、1ページを1区間とする`--segments`（`base_offset`は`ページの番号×4096`、`owned_length`は4096）でそのファイルを標準入力から読む。ページをまたぐ文字列は作らない。TSVのオフセットは**ストアのページの並びの中の位置**で、物理アドレスでもファイル上の位置でもない（10.10節`offset_space`の`compressed_store`）
- **持ち主の表:** `<オフセット>\t<pid>\t<仮想アドレス>\t<プロセス名>`の行で、オフセットはページの先頭（10進20桁のゼロ詰め）、仮想アドレスはそのページの先頭（10進）である。オフセット、pid、仮想アドレスの順に並ぶ。プロセス名の制御文字は空白に置き換える。TSVと組で公開し、組で消す
- **公開の前の確認:** TSVと持ち主の表は駆動スクリプトとpstringsが別々に作るので、書いたページの数（ページのファイルの大きさ÷4096）と突き合わせる。持ち主の表は形と並びに加え、オフセットが4096の倍数でページの数の内側にあること、すべてのページに持ち主が1件以上あること、(オフセット, pid, アドレス)の重複が無いこと、アドレスが4096の倍数で64ビットに収まることを確かめる。TSVは本節「rawの検証」に加え、オフセットがページの数の内側にあることを確かめる。崩れていれば公開せず、この行を扱えなかったものとする（`W_MEMORY_COMPRESSED_STORE_NOT_SCANNED`）
- **行:** 主イメージの`file`で、`offset_space`が`compressed_store`の行を1つ足す（10.10節）。ストア行きのページが1つも無く、全プロセスを一覧できたイメージ（Windows 7等）は行を作らず、警告も付けない
- **扱えないときは、この行だけを作らず**`W_MEMORY_COMPRESSED_STORE_NOT_SCANNED`（理由）を記録する。`tools.memprocfs`が無い・起動できない、MemProcFSがWindowsのメモリとして開けない（Linuxのイメージ等）、パスの指定を渡せない（`,`・`;`・`=`、休止状態の主イメージの260バイト以上）、どのプロセスも一覧できない、ストア行きのページがあるのに1つも読めない、駆動スクリプトの失敗、公開の前の確認の失敗、のいずれかである。主イメージとページファイルの行はそのまま格納する
- **一部が取れないとき:** 読めなかったページがある、または一覧できないプロセスがあれば、`W_MEMORY_COMPRESSED_STORE_PARTIAL`に、読めなかったページの数（全体の数とともに）と、一覧できないプロセスの名前とpidを記録する。一覧の途中で失敗したプロセスは、それまでのページを使い、一覧できないプロセスに数える。`vad_ex`がVADの示すページ数に届く前に空を返すのも、途中の失敗とする。ストア行きのページが見つからず、一覧できないプロセスがあるときも、行は作らずこの警告を付ける（無かったことは分からないため）。実物では数%のページが読めないので、この警告はほとんどのイメージに付く（CLIENT-02では`explorer.exe`が一覧できない）。行に文字列が無いことは、そのメモリに無かった根拠にならない
- キャンセル・容量不足・timeoutはほかのファイルと同じくタスクの失敗とする。`pstrings.timeout_seconds`は読み出しと走査を合わせて適用する
- **限界:** どのプロセスのページテーブルにも現れないストアのページ（カーネルのページ等）は取れない。展開できないページは残り、ビルドによっては1つも展開できない（12章）
- `PstringsRunner`の`runner_version`を上げる（版5）。以前の解析にはこの行が無い

### rawの検証

rawファイルは1行に1つの文字列を、`<オフセット>\t<符号化>\t<文字列>`の形（オフセットは10進20桁のゼロ詰め、文字列はUTF-8、改行は`\n`。この変更より前にWindowsで書いたrawは`\r\n`）で持つ。`search_strings`はこの形と並びを前提に読む（二分探索でオフセットの位置を引く）ため、Runnerは書き込みの前にrawを1行ずつ読んで確かめる。

- 行は先頭の2つのタブで分ける。文字列はタブを含みうる（`ascii`の文字にタブが含まれる）
- 行末の`\n`と、その直前の`\r`1つを外してから確かめる。pstringsは`--line-ending lf`でどのOSでも`\n`で書く（ADR-0157）。それより前のWindows版は`\r\n`で書いていた（ADR-0090）。2つの符号化の文字は印字可能なASCIIとタブだけなので、文字列が`\r`で終わることは無く、直前の`\r`は必ず行末である。rawは書き直さず、pstringsが書いたまま公開する
- 次のいずれかに当たれば`E_PARSE_FAILED`でタスクを失敗させ、メッセージにrawファイルと行番号を含める。行を捨てて隠さない
  - オフセットが20桁の10進の数字でない、タブが2つ無い、符号化が`ASCII` / `UTF16LE`でない
  - UTF-8として復号できない
  - オフセットが前の行より小さい（同じオフセットは符号化が違えば許す）。pstringsはオフセットの順に出す（Snapshot38の3ファイル・1億38万行で乱れは0）。並びが崩れた出力を格納すると、`search_strings`の範囲の取得が黙って行を落とす
- 読み取りは逐次で、保持するのは行数と直前のオフセットだけである

### rawの公開

`search_strings`は、コミット済みの`records`の行が指すTSVを読む（`docs/mcp/06-evidence-access.md`「`search_strings`」）。読み手が検証の済んでいないTSVを読まないよう、**行が指すTSVは、検証が済んでから公開し、公開した後は書き換えない。**

- 公開する名前は`raw/pstrings/<NN>-<ファイル名>.<実行の印>.tsv`とする。`NN`は走査の順の2桁の番号、実行の印はタスクごとに一意な値（タスクの開始時刻のUTCとプロセスIDの組等）である。同じ名前を2度使わない
- **圧縮ストアの持ち主の表**は、そのストアのTSVと同じ番号・名前・実行の印を持つ`raw/pstrings/<NN>-<ファイル名>.<実行の印>.owners.tsv`とする（`<NN>`はほかの走査に続く番号、`<ファイル名>`は主イメージの名前）。行が無くても名前の形で持ち主の表と分かる。**以下の公開と削除の規則は、TSVと持ち主の表の両方に当てる。** 公開は2つの名前の変更で、どちらかが失敗すれば移した方を消す。行は`raw_file`と`owners_file`でこの2つを指し、`raw_output_paths[]`には両方を載せる
- `_tmp/`のTSVをすべて検証し終えてから、`normalized.sqlite`へのコミットの直前に、同じファイルシステムの上の名前の変更（rename）でrawの場所へ移す。行の`raw_file`はこの名前を指す。コミットより前の失敗（検証・timeout・キャンセル・コミットそのもの）では、移したTSVを消し、前回の行と前回のTSVはそのまま残る
- **コミットした後は、新しいTSVを消さない。** コミットの後に互換JSONや`_meta.json`の同期が失敗してタスクが失敗しても（7章「障害時の扱い」）、コミット済みの行は新しいTSVを指しており、読み手はそれを読む
- 前回のTSVは、コミットが済んでから消す。7章「部分出力の扱い」の「前回の`raw/`出力を除去する」は、このRunnerではコミットの後に行う。前回の行が指すTSVを、実行の初めに消すと、失敗した再実行の後に行が指すTSVが無くなるためである
- コミットの後、TSVを消す前に異常終了すると、どの行も指さないTSVが残る。Runnerは実行の初めに、`raw/pstrings/`のうち現在の行の`raw_file`・`owners_file`が指さないTSVと持ち主の表を消す。`raw_output_paths[]`は公開したTSVと持ち主の表を載せる
- **孤立したソースの片付け（本章「Runner構成変更時のクリーンアップ規約」）で`PstringsRunner`の行を消すときは、`raw/pstrings/`の直下にある公開名の形（`<NN>-<ファイル名>.<実行の印>.tsv`と`<NN>-<ファイル名>.<実行の印>.owners.tsv`）の通常ファイルをすべて消す。** 持ち主の表はプロセス名と仮想アドレスを持つので、行の無い表を残さない。行の`raw_file`・`owners_file`や`raw_output_paths[]`の参照からは集めない。`_meta.json`の書き込みが失敗し続けた後には参照が前の実行のTSVを指していることがあり、行を消した後に中断すると、新しいTSVへの参照がどこにも残らないためである。`raw/pstrings/`はこのRunnerだけが使う。`_meta.json`の要素は最後に除くため（同節「順序」）、途中で中断しても次の`run`が同じソースを孤立したものとして見つけ、残ったTSVを消す
- 失敗・キャンセルで終わった再実行の後も、読み手は最後にコミットされた行と、それが指す検証済みのTSVを読む。コミットより前に失敗した再実行では前回の行とTSV、コミットの後に失敗した再実行ではその実行の行とTSVである。どちらも行が完了した結果でないことは`W_QUERY_SOURCE_NOT_COMPLETED`が知らせる（`docs/mcp/02-query-contract.md`「最後の実行が完了していないソース」）

### 出力

- 走査したファイル1つを`records`の1行とする。`file`（相対パス）・`raw_file`（Capabilityディレクトリからのrawの相対パス）・`raw_size`（バイト数）・`string_count`（rawの行数）を入れる（10.10節）
- 行数はファイルの数であり、互換JSON（`normalized.json`）も他のCapabilityと同じく書く

### ディスクの使用量

残るのはrawだけである。大きさは入力の中の文字列の数に比例し、Snapshot38（8GB）で約3.8GB（1行あたり約38バイト、入力の約0.45倍）だった。

- 一時的なものは`_tmp/`のTSVとpstringsの一時ファイルで、走査の間と公開までだけ存在する。両方を合わせたピークは出力の約2倍以下と見込む（BST-019で測る）。通常のメモリイメージでは入力の1倍以下で、14.1節の一時ディスク使用量の上限（入力の1.5倍）に収まる
- **短い文字列が詰まった入力では上限を超える。** `ABCD`とNULの繰り返し（5バイトに1つの文字列）では、TSVの1行が32バイトになり、出力だけで入力の6.4倍になる。上限は入力によって守れない。この場合も走査は止めず、走査の前に空き容量を確かめることもしない（14.1節）。走査の後の確認は本章「外部ツールの出力と空き容量」に従う

### Runner自身の版

`PstringsRunner`の`runner_version`は1から始める（現在は4。圧縮されたメモリイメージと`hiberfil.sys`を展開して走査し、`offset_space`・`container`の列を加えたため。ADR-0227）。符号化・最短の長さ・走査するファイルの選び方・rawの形・行の変換を変えたときに上げる。pstringsの版の変更は外部ツールの版であり、上げない（本章「Runner自身の版」）。
