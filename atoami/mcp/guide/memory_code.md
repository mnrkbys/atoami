# メモリイメージの注入されたコードの調べ方（memory_code）

`topic="memory"`で対象のプロセスを選んだ後に、注入されたコードを探し、取り出し、文字列から結び付ける。メモリイメージ（`memory_dir`）を調べるときは`memory`を先に読む。下の順は出発点であり、見つけたものに合わせて入れ替えてよい。

## 1. 注入されたコードを探す

- `vol_windows_malware_malfind`（注入が疑われる領域）と`vol_windows_malware_suspicious_threads`（疑わしいスレッド）が入口になる。どちらも`detection_filtered`で、0件は「無い」ではない。`malfind`が候補にするのは、実行と書き込みができる領域（RWX）と、書き込めない実行可能な領域のうち書き換えられたページ（dirty）を持つものである。書き込めるだけの領域（RW）は報告しない。行は候補であり、結論の前に領域の中身を読む。`vol_windows_malware_hollowprocesses`・`vol_windows_malware_processghosting`・`vol_windows_malware_pebmasquerade`も同じ観点
- `mpfs_findevil`はMemProcFSの検出の候補（`type`が`PE_INJECT`・`PRIVATE_RWX`・`PROC_PARENT`等）で、`pid`・`address`・`description`を見る。これも`detection_filtered`で、行は候補である。プロセスのメモリを指す検出は、同じホスト・アーティファクト・`pid`の`malfind`の`start_vpn`〜`end_vpn`か、そのプロセスの領域（VAD）に`address`が含まれるかで照らす（`address`は領域の途中のページのことがある）。その領域の行は書き出さずに読める。`vol_windows_vadinfo`を同じホスト・アーティファクト・`pid`で引き、`where`の`start_vpn`に`address`を`lte`、`end_vpn`に`address`を`gte`で入れる（値は`address`と同じ`0x...`の16進文字列）。`file`を持ち`private_memory`が0の行はファイルを裏付けに持つ領域で、データとしてマップされた`.mui`のようなものが`PE_INJECT`として出ることがある。`file`の無い`PRIVATE_RWX`は注入されたコードの候補である。中身は領域の先頭を`vadinfo`に渡して1・2の手順で読む。親子関係の検出（`PROC_PARENT`）の`address`はメモリの位置ではなく（0）、親の名前とPIDは`description`にあるので、`topic="memory"`の「1.」の`pstree`で確かめる
- `vol_windows_malware_ldrmodules`は、ローダーの3つのリストに載っているかをモジュールごとに示す。リストに無いのに領域があるものは、ローダーを通さずに置かれた可能性がある
- 対象のプロセスが決まったら、アドホックの`pe_headers.PEHeaders`（`pid`を1〜16件）で、そのプロセスの全領域にあるPEのヘッダーを列挙する。行の読み方:
  - `file`が欠けた行は、ファイルに対応しない領域にあるPE。普通に読み込まれたDLLは`file`を持つ
  - `layout`が`image`の行は、ヘッダーの後ろがメモリ上の配置らしいもの（判定はヘッダーの直後の一部がゼロかどうかだけ）。`file`が無ければ、ファイルを介さずに展開されたモジュールの可能性がある。同じ`size_of_image`・`time_date_stamp`で`layout`が`file`の行が同じプロセスにあれば、展開前の元のデータの候補になる（値の一致は同一の証明ではない。取り出して中身を比べて確かめる）
  - `header_offset`が0でない行は、領域の途中に埋め込まれたPE（起動用のコードの後ろ、ヒープの中のバイト列）
  - `is_dotnet`はCLRのヘッダーを指すディレクトリが空でないことだけを表す。`file`が無ければ、バイト列から読み込まれた.NETのアセンブリの可能性がある。正規のプログラムもこれを行う（依存ライブラリをリソースに埋め込むもの等）
  - `time_date_stamp`が未来の日付の行は珍しくない。近年のビルドは日時の代わりにハッシュを入れることがあり、それだけでは不審の根拠にならない
  - 結果の`coverage`は、指定したプロセスごとに、メモリにあったページの数を返す（行の無いプロセスも1件ある。見つからない`pid`は`pids_not_found`）。`unbacked_executable`は、ファイルが無く実行可能な領域だけを数える。**`first_page_absent`が`regions`に近い、または`pages_present`が小さいとき、行が無いことはPEが無かった証拠にならない。**`malfind`・`mpfs_findevil`・`suspicious_threads`・領域の書き出しで調べる。網羅性が高くても、注入されたコードが無いことは示さない（ヘッダーが消されたもの、PEでないシェルコードは行にならず、正規のヘッダーを残したまま上書きされたモジュールはふつうの行になる）。数は走査したページではなく、メモリにあるとされたページである
  - どれもサーバが由来を確かめた値ではなく、単独では決め手にならない。`private_memory`・`protection`・プロセスの素性と合わせて読み、取り出した中身で確かめる
  - `memprocfs.pe_headers`は圧縮・共有のページも読み、行が多い（列は`vad_type`で、`file`は無い。`pid`・`region_start`で`vol_windows_vadinfo`へ結ぶ）。`adhoc`の節
- 結果は`get_adhoc_result`で`where`・`fields`を付けて絞る（例: `file`が`is_null`の行だけ）

## 2. 取り出して調べる

- `file`が欠けたPEの行の中身は、領域を書き出して確かめる。書き出しの単位は領域で、行ではない（`header_offset`が0でない行は領域の途中のPEで、複数の行が同じ領域を指しうる）。書き出しが失敗したかは`get_operation_status`の結果で分かる。書き出したファイルの`absent_pages`等は、分かった欠けだけを数える。0や`null`は欠けが無いことを示さない（下記）
- 領域ごと: `start_adhoc_derivation`の`windows.vadinfo.VadInfo`（`pid`と、領域の先頭の`address`）。`address`は`"0x..."`の16進文字列でも渡せる
- `layout`が`image`のモジュール: `windows.pedump.PEDump`（`base`と配列の`pid`）。読めないものは`windows.dumpfiles.DumpFiles`で取れることがある
- 領域の途中のPE: 領域を`vadinfo`で書き出した後、`carve.range`で切り出す。`offset`は`header_offset`、`length`は`layout`が`file`なら`file_layout_size`、`image`なら`size_of_image`
- 書き出したモジュールの中のXORされた設定ブロックや、シェルコードのステージャーの文字列は、`cyberchef.bake`（ファイルの範囲を入力にする。`topic="adhoc"`）で復号する
- 書き出したファイル（`derived_files`）には、ファイルを対象にする解析（YARA・PEの情報・Detect It Easy・capa・FLOSS）を当てる。詳しくは`topic="adhoc"`。PEの情報（`yara_x.pe_*`）はファイルの配置を前提にするので、`vadinfo`で書き出したメモリ上の配置のままの領域ではインポート・エクスポートが0行になりうる（0行は「無い」根拠にならない）
- `vadinfo`の書き出しは読めないページを0で埋める。`list_evidence_files`の`absent_pages`はマッピングが示さなかったページ数（データが無いとは限らない）、`present_zero_pages`は残る0のページ数。`pedump`等は`null`
- 書き出しは派生アーティファクトとしてケースに残り、MCPからは消せない。`address`・`base`を確かめてから依頼する

## 3. 文字列から結びつける

- `search_strings`はメモリイメージから抽出した文字列（ASCIIのみ）を探す。結果の`offset`はファイル上の位置で、物理アドレスでもプロセスのアドレスでもない
- 文字列がどのプロセスのものかは、候補のPIDが分かっていれば`windows.vadregexscan.VadRegExScan`（`pattern`と`pid`）が速い。PIDが分からないときは、アドホックの`memprocfs.string_owner`（`search_strings`の項目の`path`・`offset`を、`strings`の要素`{"file": <path>, "file_offset": <offset>}`として渡す）が、その物理ページを今張っているプロセスと仮想アドレスを文字列ごとに1つ返す。`owner`が`none`は、PFNに所有プロセスの記録が無いという意味だけで、持ち主の根拠にならない。`verified`が偽・欠けた持ち主は確かめられていない。`owner`が`process`でも共有されていないとは限らない（共有数もファイル名も返らない）。確かめるには、`string_mappings.StringMappings`（ページを張るすべての仮想アドレスを行にする。`page_size`が4096より大きい行は別に確かめる。大きいイメージでは数十分かかる）を使うか、ファイルが分かっていれば`vol_windows_dlllist`・`mpfs_modules`・`vol_windows_vadinfo`でそれを読み込んだプロセスを探す。ページファイルの文字列は引けない。rawのイメージは確認で平らと判断するため、未知の形式を取り違えて誤る恐れが残る。問題になるときは`string_mappings.StringMappings`と突き合わせる。`unmapped`のWindowsのイメージも同じツールで引く（Linuxは引けない）
- 前後の文字列は`search_strings`の`offset_from`・`offset_to`で読む
- YARAの規則で探すなら、アドホックの`memprocfs.yara`（`pid`を渡せばそのプロセスの仮想メモリ、省けば物理メモリ全体。規則は`rules`か`rule_set`。`list_adhoc_tools`で使えるかを確かめる）。圧縮されたページを展開して読むのは`pid`を渡したときだけで、物理メモリで一致しないことは無いことの根拠にならない
