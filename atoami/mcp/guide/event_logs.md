# イベントログの記録が無い期間（event_logs）

「その期間に無かった」と言う前に、そのログがその期間の記録を持つかを確かめる。`event_log_coverage`は`.evtx` 1ファイルにつき1行で、読めたか、番号の抜けと重複、時刻の逆行、記録の間隔、レコードヘッダーの時刻とのずれを持つ。上書き・消去・改ざん・途切れの判定はしない。

下の`event_timeline`の照会・集計・`count_only`には、どれも`list_capabilities`のevtx_dumpの`sources[].source`の値`source="atoami.runners.evtx.evtx_dump.EvtxDumpRunner"`（全イベント）を渡す。省くと`query_records`はHayabusa（規則に当たったイベントだけ）を数える。

- 資料（`artifact_id`）ごとに一度、`channel`の条件を付けずに`source_file`・`channel`・`channel_from`・`status`・`record_count`・`zero_chunk_count`・`time_unknown_count`を全ページ読み、以後はそれを使う（`channel`で絞ると、複数のチャネルを持つファイル（`channel`がnull）と、空・読めない退避ファイル（`Archive-…`）を落とす）。行の有無とは別に、`event_log_coverage`と`event_timeline`の`incomplete_sources`を別々に確かめる
- **2つの解析は別々に実行される。** 一度も実行していない解析は`incomplete_sources`に出ず、失敗した再実行は前の行を残しうる。0件や警告が無いことは根拠にしない。期間を指定せずに`source_file`で数え、`record_count`が1以上なのに0件なら、`event_timeline`は読めていない（`get_case_status`も確かめる）。`incomplete_sources`に出るのは実行して不完全だったものだけなので、未実行が疑わしければ`list_evidence_files`と突き合わせる
- 対象のファイルは`source_file`で引き直し、`fields`に`time_min`・`time_max`・`record_id_comparable`を入れる。番号を比べられる（`record_id_comparable`が真の）行では`missing_record_id_count`・`duplicate_record_id_count`・`cross_computer_gap_count`も、間隔を見るときは`interval_p99_ms`・`longest_interval_ms`・`longest_interval_start`・`longest_interval_end`も入れる。比べていないときのnullを0と読まない
- 空と言えるのは`status`が`empty`の行だけである。`read`でも欠けが無いとは限らない。`zero_chunk_count`（未使用か取り出せなかったページ）か`time_unknown_count`が1以上なら、「読めて時刻の分かる記録の中には無かった」までしか言えない
- 期間の件数と前後の時刻は`event_timeline`で読む。ファイルごとの件数は`query_records`に`capability="event_timeline"`・上の`source`・`host_id`・`artifact_id`・`where={"source_file": {"eq": …}}`・`from`・`to`・`count_only=true`を指定する。チャネルごとには`summarize_records`で集約する（同じチャネルのファイルが退避ファイルを含めて混ざるので、前後の時刻は1ファイルのものとは読めない）。1つの資料に複数のPCの記録がありうるので、PCごとの判断には`computer`を加える
- **番号の抜けと重複を先に確かめる。** 間隔の統計は、原記録を開く区間を選ぶために使う
- **番号の抜けが無いことは、改ざんが無いことを示さない。** 記録の機能だけを止める手法では、書かれないレコードに番号も付かず、抜けが出ない。番号を振り直す手法もありうる。逆に、抜けは調べる価値が高い。ログを消去した後も`EventRecordID`が続く例があるので、最初の番号が1より大きいことは、それより前の記録がファイルに無いことだけを示し、消去と上書きは区別できない
- **`header_time_gap_count`は、時刻の書き換えを調べる手がかりである。** レコードヘッダーの時刻と`TimeCreated`が1秒以上違うレコードの数で、片方だけの書き換えでも生じうる。0件でも時刻が正しいことを示さない（1秒未満の差、両方の書き換え、時計の変更では出ない）。1件以上でも改ざんと判断しない（収集や加工の方法で多数がずれるログがある）。時刻を検証するときは`fields`に`record_count`・`header_time_compared_count`・`header_time_gap_count`・`header_time_gaps`を加え、比べた数を全件数と照らす。件数がnullなら比べていない。`header_time_gaps`はヘッダーの番号順の先頭100件までで、`milliseconds`はヘッダー−`TimeCreated`である。向きと大きさがそろっているかは一覧の範囲のこととして述べる。少数だけがずれていれば原記録を開く。`event_timeline`を同じ`host_id`・`artifact_id`・`source_file`と一覧の`record_id`で引き、時刻が`time`と同じ行を使う。`record_id`がnullなら時刻で絞る。1件に決まらなければ、特定できないと書く（`header_record_id`は`event_timeline`の`record_id`とは限らない）
- **99%点を超えた区間というだけで欠損とみなさない。** 長い間隔は、電源断・スリープ・使っていないだけでも出る。`event_timeline`の電源の記録と照らす（Kernel-General 12/13、EventLog 6005/6006/6008、User32 1074、Kernel-Power 41、42/107、506/507（モダンスタンバイ）、Power-Troubleshooter 1）。停止の記録が無く起動だけがある長い空白のように（仮想マシンの一時停止等がありうる）、記録で説明できないものもあるので、断定しない
- **統計の役立ち方はログで違う。** 普段から記録の頻度が高いログでは長い間隔が目立つので、その区間の電源の記録と原記録を見る。使ったときだけ書かれるログやSystem・Applicationは普段から数時間空くので、間隔ではなく、期間内の件数、電源の記録、同じ時間帯の別のチャネル（Security等）の記録と照らす。時刻を読めたレコードが2〜100件のログは99%点が最大値と同じになり（0〜1件ではnull）、統計は当てにしない。間隔はファイル全体のもので、別のPCやチャネルの記録が空白を埋めうる。`partial`の行の統計は読めた分だけのものである
- 監査方針の変更（4719）、ログの消去（1102・104）、イベントログのサービスの停止（1100）は、`event_timeline`で別に調べる
- ログの最大サイズと上書きの方式（`MaxSize`・`Retention`）が必要なら`query_registry_adhoc`で読む。Security・System・ApplicationはSYSTEMの`ControlSet00N\Services\EventLog\<ログ>`（`N`は先に`Select`キーの`Current`を読んで決める）、ほかのチャネルはSOFTWAREの`Microsoft\Windows\CurrentVersion\WINEVT\Channels\<チャネル>`にある。`registry_entries`にあるのはチャネルが有効かどうかだけである
