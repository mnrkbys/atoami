# イベントログの記録が無い期間（event_logs）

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
