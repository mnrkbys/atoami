# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF001 -- the texts are the catalog's own Japanese strings
"""What each ad-hoc tool takes and how its result is read (docs/mcp/07-tool-catalog.md, ADR-0312).

A reader gets one tool's text alone, so each is complete on its own and refers to no other tool's text. The catalog
declarations (:mod:`atoami.mcp.adhoc_catalog`) hand these out; nothing else reads them.
"""

from __future__ import annotations

#: Argument texts two tools share.
_STRINGS = "strings*（1〜10000件のオブジェクト配列。各要素は {file, file_offset} で、`search_strings` の結果の項目の path を file に、offset を file_offset に入れる。file は当該 memory_dir の主イメージかページファイルの相対パス、file_offset は非負の整数（0〜9223372036854775807）。文字列そのものは渡さない）"
_NAME_ENCODING = "name_encoding（string、UTF-8でない名前を読む文字コード。cp437 / cp850 / cp852 / cp866 / cp874 / cp932 / cp936 / cp949 / cp950 / cp1250〜cp1258 / euc_jp / gb18030 / iso-8859-1）"

#: ``args`` and the input of each analysis tool.
ANALYSIS_USAGE: dict[str, str] = {
    "windows.memmap.Memmap": (
        "windows.memmap.Memmap: pid*（integer、0〜4294967295）。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID"
    ),
    "windows.pe_symbols.PESymbols": (
        "windows.pe_symbols.PESymbols: source*（string、`kernel` または `processes`）、module*（string、空でなく256バイト以下）、symbols（string[]、1〜64件、要素は空でなく256バイト以下で `-` 始まり不可）と addresses（integer[]、1〜256件、0〜18446744073709551615）のちょうど一方を必須。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID"
    ),
    "string_mappings.StringMappings": (
        f"string_mappings.StringMappings: {_STRINGS}、pid（integer[]、1〜256件、0〜4294967295）。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID"
    ),
    "windows.vadregexscan.VadRegExScan": (
        "windows.vadregexscan.VadRegExScan: pattern*（string、1024バイト以下）、pid（integer[]、1〜256件、0〜4294967295）。pattern はバイト列の正規表現で、文字列をUTF-8のバイト列にして照合する。UTF-16LEのうちASCIIの文字列は、文字の間に `\\x00` を入れる（`h\\x00t\\x00t\\x00p\\x00`。NUL文字そのものは渡せないので、バックスラッシュ・x・0・0の4文字で書く）か、windows.vadyarascan.VadYaraScan の wide（true）とテキストの yara_string を使う（wide もASCII以外の文字は変換しない）。ASCII以外のUTF-16LEの文字列は、そのバイトを `\\xNN` で並べるか、16進文字列の yara_string で探す。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID"
    ),
    "windows.vadyarascan.VadYaraScan": (
        'windows.vadyarascan.VadYaraScan: yara_string*（string、4096バイト以下、改行不可。先頭文字で書式が決まる: `{` は16進文字列、`/` は正規表現、その他はテキストで `"` と `\\` を含めない。これらを含む値は16進文字列で渡す）、pid（integer[]、1〜256件、0〜4294967295）、insensitive（boolean）、wide（boolean）。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID'
    ),
    "windows.mftscan.ADS": (
        "windows.mftscan.ADS: 引数なし（args は省略する）。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID"
    ),
    "windows.mftscan.MFTScan": (
        "windows.mftscan.MFTScan: 引数なし（args は省略する）。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID"
    ),
    "windows.mftscan.ResidentData": (
        "windows.mftscan.ResidentData: 引数なし（args は省略する）。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID"
    ),
    "pe_headers.PEHeaders": (
        "pe_headers.PEHeaders: pid*（integer[]、1〜16件、0〜4294967295）。全プロセスの走査は受け付けない。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID"
    ),
    "windows.registry.printkey.PrintKey": (
        "windows.registry.printkey.PrintKey: key（string、ハイブの根からの `\\` 区切りのパス、1〜1024バイト、改行不可）、offset（integer、`vol_windows_registry_hivelist` の `offset`）、recurse（boolean、省略時 false）。recurse が true のときは key か offset が必要。省略した offset は全ハイブを読む。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID"
    ),
    "memprocfs.yara": (
        "memprocfs.yara（メモリイメージをMemProcFSでYARAの規則により走査する）: rules（string、YARAの規則のソース、1〜262144バイト。`include` という文字列を含められない）とrule_set（string、サーバに置かれた規則の集まりの名前（使える名前は `list_adhoc_tools` で `tool` に `yara_x.scan` を指定すると `rule_sets` に返る）。`include` を含む規則のファイルを持つ集まりは使えない）のちょうど一方、pid（integer、0〜4294967295。そのプロセスの仮想メモリを走査する。省略時は物理メモリ全体）、address_min・address_max（integer、`pid` があれば仮想・無ければ物理のアドレスの範囲。`address_min` ≤ `address_max`。両端を含み、それを持つページ（0x1000）全体を走査する）"
    ),
    "memprocfs.string_owner": (f"memprocfs.string_owner（文字列の物理ページの持ち主をPFNデータベースで引く）: {_STRINGS}。pid は取らない"),
    "memprocfs.pe_headers": (
        "memprocfs.pe_headers（プロセスのメモリにあるPEのヘッダーをMemProcFSで探す）: pid*（integer[]、1〜16件、0〜4294967295）。全プロセスの走査は受け付けない"
    ),
    "yara_x.scan": (
        "yara_x.scan（`path` で指す1つのファイルを走査する。`path` にディレクトリを指定するか省略すると、配下のファイルをすべて走査する）: rules（string、YARAの規則のソース、1〜262144バイト。`include` という文字列を含められない）とrule_set（string、サーバに置かれた規則の集まりの名前。YARA Forgeの `forge-core` / `forge-extended` / `forge-full` と運用者が設定した名前。使える名前は誤った名前への応答の `list_adhoc_tools` の `rule_sets` と `details.available_rule_sets` にある）のちょうど一方、relaxed_re_syntax（boolean、古い規則の正規表現をYARA-Xで通すとき true）"
    ),
    "yara_x.pe_header": (
        "yara_x.pe_header（`path` で指す1つのファイルのPEの情報）: 引数なし（args は省略する）。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる"
    ),
    "yara_x.pe_sections": (
        "yara_x.pe_sections（`path` で指す1つのファイルのPEの情報）: 引数なし（args は省略する）。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる"
    ),
    "yara_x.pe_imports": (
        "yara_x.pe_imports（`path` で指す1つのファイルのPEの情報）: 引数なし（args は省略する）。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる"
    ),
    "yara_x.pe_exports": (
        "yara_x.pe_exports（`path` で指す1つのファイルのPEの情報）: 引数なし（args は省略する）。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる"
    ),
    "yara_x.pe_resources": (
        "yara_x.pe_resources（`path` で指す1つのファイルのPEの情報）: 引数なし（args は省略する）。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる"
    ),
    "yara_x.pe_signatures": (
        "yara_x.pe_signatures（`path` で指す1つのファイルのPEの情報）: 引数なし（args は省略する）。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる"
    ),
    "yara_x.pe_version_info": (
        "yara_x.pe_version_info（`path` で指す1つのファイルのPEの情報）: 引数なし（args は省略する）。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる"
    ),
    "yara_x.pe_rich_signature": (
        "yara_x.pe_rich_signature（`path` で指す1つのファイルのPEの情報）: 引数なし（args は省略する）。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる"
    ),
    "yara_x.pe_data_directories": (
        "yara_x.pe_data_directories（`path` で指す1つのファイルのPEの情報）: 引数なし（args は省略する）。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる"
    ),
    "yara_x.pe_certificates": (
        "yara_x.pe_certificates（`path` で指す1つのファイルのPEの情報）: 引数なし（args は省略する）。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる"
    ),
    "yara_x.pe_countersignatures": (
        "yara_x.pe_countersignatures（`path` で指す1つのファイルのPEの情報）: 引数なし（args は省略する）。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる"
    ),
    "cyberchef.bake": (
        "cyberchef.bake（CyberChefのレシピでデータを変換し、結果をテキストの行で返す）: recipe*（object[]、1〜32件。`{op, args}`。CyberChefの操作名と引数。`HTTP request`・`DNS over HTTPS`とNode APIに無い操作は使えない。選択肢から選ぶ引数は選択肢の文字列で渡す。`SHA2`の`Size`は、数の256でなく文字列の256）と、入力のどれか1つ: ファイルの範囲（offset（integer、0以上、省略時0）・length（integer、1以上、省略時はファイルの終わりまで）。`path` が要る）、または依頼に含めた値（input（string。行の値を写したもの）・input_encoding（string、`utf8`（既定。文字列をそのまま渡すときはこれ）/ `hex` / `base64`）。`path` は渡さない）、または `input_ref`。`input_ref` で値を渡すときは `artifact_id`・`path`・`args.input`・`args.offset`・`args.length` を渡さない"
    ),
    "evtx_dump.records": (
        "evtx_dump.records: 引数なし（args は省略する）。`path` にディレクトリを指定するか省略すると、配下の `.evtx`（`dumpfiles` が付ける `.dat` / `.img` / `.vacb` を含む名前）をすべて読み、各行に `source_file` を付ける"
    ),
    "prefetch.header": (
        "prefetch.header: 引数なし（args は省略する）。`path` にディレクトリを指定するか省略すると、配下の `.pf`（`dumpfiles` が付ける `.dat` / `.img` / `.vacb` を含む名前）をすべて読み、各行に `source_file` を付ける"
    ),
    "prefetch.runs": (
        "prefetch.runs: 引数なし（args は省略する）。`path` にディレクトリを指定するか省略すると、配下の `.pf`（`dumpfiles` が付ける `.dat` / `.img` / `.vacb` を含む名前）をすべて読み、各行に `source_file` を付ける"
    ),
    "prefetch.volumes": (
        "prefetch.volumes: 引数なし（args は省略する）。`path` にディレクトリを指定するか省略すると、配下の `.pf`（`dumpfiles` が付ける `.dat` / `.img` / `.vacb` を含む名前）をすべて読み、各行に `source_file` を付ける"
    ),
    "prefetch.files_loaded": (
        "prefetch.files_loaded: 引数なし（args は省略する）。`path` にディレクトリを指定するか省略すると、配下の `.pf`（`dumpfiles` が付ける `.dat` / `.img` / `.vacb` を含む名前）をすべて読み、各行に `source_file` を付ける"
    ),
    "prefetch.directories": (
        "prefetch.directories: 引数なし（args は省略する）。`path` にディレクトリを指定するか省略すると、配下の `.pf`（`dumpfiles` が付ける `.dat` / `.img` / `.vacb` を含む名前）をすべて読み、各行に `source_file` を付ける"
    ),
    "sevenzip.list": (
        f"sevenzip.list（`path` で指すアーカイブ（zip・7z・tar・gzip・RAR・CAB等）を7-Zipで一覧する）: password（string、1〜1024文字、改行とNULを含まない。要るときだけ渡す。記録には渡したことだけが残る）、{_NAME_ENCODING}"
    ),
    "speakeasy.emulate": (
        "speakeasy.emulate（`path` で指す1つのファイルをエミュレーターで動かす）: format（string、`pe` / `shellcode`。省略時 `pe`）、arch（string、`x86` / `x64`。`shellcode` では必須、`pe` では渡せない）、offset（integer、0以上でファイルの大きさ未満。`shellcode` で、シェルコードが始まるファイルの中の位置。省略時0）、entry_point（integer、0以上。`pe` で、エントリーポイントの代わりに実行を始めるRVA。省略時はPEのエントリーポイント）"
    ),
    "die.scan": ("die.scan（`path` で指す1つのファイル）: 引数なし（args は省略する）"),
    "die.entropy": ("die.entropy（`path` で指す1つのファイル）: 引数なし（args は省略する）"),
    "capa.scan": (
        "capa.scan（`path` で指す1つのファイルの機能を判定する。1つのファイルに数分かかる）: format（string、`auto` / `pe` / `dotnet` / `elf` / `sc32` / `sc64`。省略時 `auto`）、os（string、`auto` / `windows` / `linux` / `macos`。省略時 `auto`）"
    ),
    "floss.strings": (
        "floss.strings（`path` で指す1つのファイルの文字列を取り出す。1つのファイルに数分かかる）: kinds（string[]、1〜4件、重複なし。`static` / `stack` / `tight` / `decoded`。省略時はすべての種類）、min_length（integer、2〜1024）、format（string、`auto` / `pe` / `sc32` / `sc64`。省略時 `auto`）"
    ),
}

#: ``args`` and the input of each derivation tool.
DERIVATION_USAGE: dict[str, str] = {
    "outlook.attachment": (
        "outlook.attachment（`path` で指すPST・OST・MSGから添付1件を書き出す）: sha256*（string、64桁の16進。outlook_attachments の sha256）。path は同じ行の source_file。Junteiは添付を選べないので、そのファイルの全添付をいったんジョブの中に書き出して1件だけを残す。その合計が max_bytes を超えると何も登録せずに失敗する"
    ),
    "windows.dumpfiles.DumpFiles": (
        "windows.dumpfiles.DumpFiles: pid・virtaddr・physaddr・filter の少なくとも1つ。pid（integer、0〜4294967295）、virtaddr / physaddr（integer[]、1〜256件、0〜18446744073709551615）、filter（string、1024バイト以下、正規表現）、ignore_case（boolean、filter があるときだけ）。filter と pid は virtaddr / physaddr と併用できない。virtaddr は _FILE_OBJECT のカーネルの仮想アドレス、physaddr は物理アドレス。vol_windows_filescan の offset がどちらかはWindowsの版で決まり、Windows 10以降は virtaddr、それ以前（7〜8.1等）はおそらく physaddr。違う方に渡すと読めない。書き出せなかったアドレスについて、Volatility が出した診断の一部が get_operation_status の dump_failures.tool_messages に返る（20行まで、出力の順。アドレスとの対応付けはしない）。理由が見えなければ、そのアドレスだけに絞って依頼し直す。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID"
    ),
    "windows.pedump.PEDump": (
        'windows.pedump.PEDump: base*（integer、0〜18446744073709551615）と、pid（integer[]、1〜256件。1つのプロセスでも配列で、例 `{"pid": [4]}`）か kernel_module（boolean、true のみ）のちょうど一方。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID'
    ),
    "windows.memmap.Memmap": (
        "windows.memmap.Memmap: pid*（integer、0〜4294967295）。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID"
    ),
    "windows.vadinfo.VadInfo": (
        "windows.vadinfo.VadInfo: pid*（integer、0〜4294967295。配列でなく整数1つ）、address*（integer、0〜18446744073709551615）。address を含む領域を1つ書き出す（領域ごとに1回依頼する）。起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID"
    ),
    "memprocfs.vad_dump": (
        "memprocfs.vad_dump: pid*（integer、0〜4294967295）、address*（integer、0〜18446744073709551615）。pid は配列でなく整数1つ（memprocfs.pe_headers の pid の配列とは違う）。address を含む領域を1つ書き出す（領域ごとに1回依頼する）"
    ),
    "sevenzip.extract": (
        f"sevenzip.extract（`path` で指すアーカイブを7-Zipで展開する）: password（string、1〜1024文字、改行とNULを含まない。記録には渡したことだけが残る）、{_NAME_ENCODING}、paths（string[]、1〜100件、合計16 KiBまで。sevenzip.list の path と完全一致。区切りは /。省略時は全項目）。項目の数か合計の大きさが上限（max_bytes）を超えるジョブは何も登録せずに失敗する"
    ),
    "speakeasy.emulate": (
        "speakeasy.emulate（`path` で指す1つのファイルをエミュレーターで動かし、標本が動的に作って実行したコードの領域と、書いたファイルを書き出す）: format（string、`pe` / `shellcode`。省略時 `pe`）、arch（string、`x86` / `x64`。`shellcode` では必須、`pe` では渡せない）、offset（integer、0以上でファイルの大きさ未満。`shellcode` で、シェルコードが始まる位置。省略時0）、entry_point（integer、0以上。`pe` で、エントリーポイントの代わりに実行を始めるRVA）。読んで展開する大きさの合計が max_bytes を超えるジョブは何も登録せずに失敗する"
    ),
    "cyberchef.bake": (
        "cyberchef.bake（CyberChefのレシピの出力のバイト列を書き出す）: recipe*（object[]、1〜32件。`{op, args}`。CyberChefの操作名と引数。`HTTP request`・`DNS over HTTPS`とNode APIに無い操作は使えない。選択肢から選ぶ引数は選択肢の文字列で渡す。`SHA2`の`Size`は、数の256でなく文字列の256）と、入力のどちらか一方: ファイルの範囲（offset（integer、0以上、省略時0）・length（integer、1以上、省略時はファイルの終わりまで）。`path` が要る）、または依頼に含めた値（input（string）・input_encoding（string、`utf8`（既定。文字列をそのまま渡すときはこれ）/ `hex` / `base64`）。`path` は渡さない）、または `input_ref`（offset・length は渡さない）。出力が max_bytes を超えるジョブは何も登録せずに失敗する"
    ),
    "carve.range": (
        "carve.range: offset*（integer、0以上）、length*（integer、1以上）。path のファイルの offset から length バイトを書き出す。offset + length がファイルの大きさを超える依頼と、length が max_bytes を超える依頼は E_ADHOC_PARAM_INVALID"
    ),
}

#: How to read what an analysis tool returned; a tool with nothing to add has no entry.
ANALYSIS_NOTES: dict[str, str] = {
    "string_mappings.StringMappings": ("行の `page_size` が4096より大きい対応は、大ページとして報告されたもので、実際の大ページでないものを含む。"),
    "windows.registry.printkey.PrintKey": ("キーが無いことと読めなかったことは区別できない。行が無いことはキーが無かった証拠にならない。"),
    "pe_headers.PEHeaders": (
        "行は、ファイルに対応しない領域にある実行ファイルを見つけ、`layout` から取り出し方（`image` は `pedump`、`file` は `vadinfo`。領域の途中にあるものは、書き出したファイルから `carve.range` で切り出す）を選ぶのに使う。結果は、プロセスごとにメモリにあったページの数を示す `coverage` を持つ。**網羅性が低いとき（ファイルの無い実行可能な領域の `first_page_absent` が `regions` に近い、`pages_present` が小さい）、行が無いことはPEが無かった証拠にならない。** `malfind`・`mpfs_findevil`・`suspicious_threads`・領域の書き出しで調べる。網羅性が高くても、ページがメモリに無かったことを軽くするだけで、注入されたコードが無いことは示さない（ヘッダーが消されたもの、PEでないシェルコードは行にならず、正規のヘッダーを残したまま上書きされたモジュールはふつうの行になる）。"
    ),
    "memprocfs.yara": (
        "物理メモリの走査は圧縮されたページを展開しないため、一致しないことを無いことの根拠にしない。休止状態の主イメージ（`hiberfil.sys` 等）では、データの無いページをゼロとして読めたことにするので、一致や領域が無いことは根拠にならない（`absent_pages` はそのページを数えない）。"
    ),
    "memprocfs.string_owner": (
        "`search_strings` の結果の文字列（`path`・`offset`）の物理ページをPFNデータベースで引き、いまそのページを張っているプロセスと仮想アドレスを文字列ごとに1行で返す。`owner` は `process`・`kernel`・`none`（PFNに所有プロセスの記録が無い。プロセスに張られていないことやメモリの種類は言えず、持ち主の根拠にならない）・`pagefile`（ページファイルの文字列は引けない）・`unmapped`（物理アドレスに変換できなかった）。`verified` が偽の持ち主は確かめられていない。共有されたページの、記録された1つ以外の持ち主は返らない。`owner` が `process` でも、ページが共有されていないことの証拠にならない（PFNのエントリが持つPTEのアドレスは1つで、共有数も、共有のイメージのページが指すプロトタイプのPTEとファイル名も返らない）。共有されているか、どのプロセスが共有しているかは、この行から分からない。確かめるには `string_mappings.StringMappings`（すべての対応を行にする。`page_size` が4096より大きい行は、実際の大ページと見かけの対応を区別できないため、別に確かめる）を使うか、ファイルが分かっていればそのファイルを読み込んだプロセスを `vol_windows_dlllist`・`mpfs_modules`・`vol_windows_vadinfo` で探す。rawのイメージは、大きさと標本のページの確認で平らと判断するため、認識できない形式のイメージを取り違えて誤った持ち主を返すことが残りうる（取り違えが問題になるときは `string_mappings.StringMappings` と突き合わせる）。"
    ),
    "memprocfs.pe_headers": (
        "ファイルに対応するイメージのページ（共有のページ）と圧縮されたページも読める。列は `protection`（MemProcFSの文字。`p-rwx-` 等）と `vad_type`（`private`・`File`・`Image`・`Pf`）を持ち、`file` と `private_memory` は返さない（ファイル名と `PAGE_*` の保護は、`vol_windows_vadinfo` の行へ `pid` と `region_start` で結んで読む）。`coverage` は `pe_headers` と同じ形である。休止状態の主イメージ（`hiberfil.sys` 等）では、データの無いページをゼロとして読めたことにするので、一致や領域が無いことは根拠にならない（`absent_pages` はそのページを数えない）。"
    ),
    "sevenzip.list": (
        "アーカイブ（zip・7z・tar・gzip・RAR・CAB等）の1項目を1行にする（大きさ・時刻・属性・CRC・暗号化の有無）。結果の `archive` は形式・solid・ヘッダーの暗号化を示す。時刻の列（UTC）が欠けて `modified_local` だけがある項目は、タイムゾーンの分からない時刻である。`E_ADHOC_PASSWORD_REQUIRED` はパスワードが無いか誤り。置換文字を含む名前は `path_hex` を持ち、`args.name_encoding` で読み直せる。入れ子は1段ずつ開き、分割したアーカイブは扱わない。"
    ),
    "speakeasy.emulate": (
        "APIの呼び出しと通信のイベントを1件1行で返す。接続先は `where` の `event` を `net_traffic` にして引く（`connect` 等の `args` にも出る）。標本はホストで実行されず、エミュレーターの中のホストは証拠のホストではない。受信データはエミュレーターの擬似の応答で、証拠ではない。"
    ),
    "windows.vadregexscan.VadRegExScan": (
        "値は16進の文字列で、`Offset` から128バイトを読み直してパターンが一致すれば一致した部分、一致しなければ（128バイトを超える一致、後読み等）128バイト全体である（一致より後の内容も含む）。検索語に合わない一致は、Volatility 2.28.2の不具合で無関係な場所を読んだ可能性があるので、そのまま根拠にせず、`memprocfs.yara`（pid を渡す）など別の方法で確かめる。一致より先は `start_adhoc_derivation` の `windows.vadinfo.VadInfo` で領域を書き出して見る。ヒット0件は、走査できたバイトに一致が無かったことだけを表す（ページの無い範囲は走査されない。UTF-16LEの探し方は`usage`）。"
    ),
    "windows.vadyarascan.VadYaraScan": (
        "値は16進の文字列で、検索語に合わない一致は、Volatility 2.28.2の不具合で無関係な場所を読んだ可能性があるので、そのまま根拠にせず、`memprocfs.yara`（pid を渡す）など別の方法で確かめる。1 GiBを超えるVADは走査しない（固定値で、引数では変えられない）。上限内のVADは、読めない部分を0で埋めて走査するため、一致がそれに左右されうる。ヒット0件は、一致が存在しないことの証明ではない。"
    ),
    "yara_x.pe_header": (
        "`yr` はファイルの配置のPEを読むので、`windows.vadinfo.VadInfo` で書き出したメモリ上の配置のままの領域は、インポート・エクスポート・リソースが0行になりうる。0行は「無い」ことの根拠にならない。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる。"
    ),
    "yara_x.pe_sections": (
        "`yr` はファイルの配置のPEを読むので、`windows.vadinfo.VadInfo` で書き出したメモリ上の配置のままの領域は、インポート・エクスポート・リソースが0行になりうる。0行は「無い」ことの根拠にならない。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる。"
    ),
    "yara_x.pe_imports": (
        "`yr` はファイルの配置のPEを読むので、`windows.vadinfo.VadInfo` で書き出したメモリ上の配置のままの領域は、インポート・エクスポート・リソースが0行になりうる。0行は「無い」ことの根拠にならない。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる。"
    ),
    "yara_x.pe_exports": (
        "`yr` はファイルの配置のPEを読むので、`windows.vadinfo.VadInfo` で書き出したメモリ上の配置のままの領域は、インポート・エクスポート・リソースが0行になりうる。0行は「無い」ことの根拠にならない。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる。"
    ),
    "yara_x.pe_resources": (
        "`yr` はファイルの配置のPEを読むので、`windows.vadinfo.VadInfo` で書き出したメモリ上の配置のままの領域は、インポート・エクスポート・リソースが0行になりうる。0行は「無い」ことの根拠にならない。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる。"
    ),
    "yara_x.pe_signatures": (
        "`yr` はファイルの配置のPEを読むので、`windows.vadinfo.VadInfo` で書き出したメモリ上の配置のままの領域は、インポート・エクスポート・リソースが0行になりうる。0行は「無い」ことの根拠にならない。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる。"
    ),
    "yara_x.pe_version_info": (
        "`yr` はファイルの配置のPEを読むので、`windows.vadinfo.VadInfo` で書き出したメモリ上の配置のままの領域は、インポート・エクスポート・リソースが0行になりうる。0行は「無い」ことの根拠にならない。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる。"
    ),
    "yara_x.pe_rich_signature": (
        "`yr` はファイルの配置のPEを読むので、`windows.vadinfo.VadInfo` で書き出したメモリ上の配置のままの領域は、インポート・エクスポート・リソースが0行になりうる。0行は「無い」ことの根拠にならない。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる。"
    ),
    "yara_x.pe_data_directories": (
        "`yr` はファイルの配置のPEを読むので、`windows.vadinfo.VadInfo` で書き出したメモリ上の配置のままの領域は、インポート・エクスポート・リソースが0行になりうる。0行は「無い」ことの根拠にならない。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる。"
    ),
    "yara_x.pe_certificates": (
        "`yr` はファイルの配置のPEを読むので、`windows.vadinfo.VadInfo` で書き出したメモリ上の配置のままの領域は、インポート・エクスポート・リソースが0行になりうる。0行は「無い」ことの根拠にならない。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる。"
    ),
    "yara_x.pe_countersignatures": (
        "`yr` はファイルの配置のPEを読むので、`windows.vadinfo.VadInfo` で書き出したメモリ上の配置のままの領域は、インポート・エクスポート・リソースが0行になりうる。0行は「無い」ことの根拠にならない。`pe_headers.PEHeaders` の `layout` が `image` の行は、`windows.pedump.PEDump` で書き出したファイルに当てる。"
    ),
    "evtx_dump.records": (
        "メモリからダンプした `.evtx` と `.pf` は、メモリに無いページが0で埋まり、欠けた部分は黙って読み飛ばされる。行の数は「ファイルにあった数」の下限である。すべての結果が `coverage`（読めなかったチャンク・欠けたレコード数、`status`・`incomplete_fields`・`zero_pages`）を持つので、欠けを確かめる。`prefetch` の `status` が `complete` でも、欠けが無いことは保証しない。"
    ),
    "prefetch.header": (
        "メモリからダンプした `.evtx` と `.pf` は、メモリに無いページが0で埋まり、欠けた部分は黙って読み飛ばされる。行の数は「ファイルにあった数」の下限である。すべての結果が `coverage`（読めなかったチャンク・欠けたレコード数、`status`・`incomplete_fields`・`zero_pages`）を持つので、欠けを確かめる。`prefetch` の `status` が `complete` でも、欠けが無いことは保証しない。"
    ),
    "prefetch.runs": (
        "メモリからダンプした `.evtx` と `.pf` は、メモリに無いページが0で埋まり、欠けた部分は黙って読み飛ばされる。行の数は「ファイルにあった数」の下限である。すべての結果が `coverage`（読めなかったチャンク・欠けたレコード数、`status`・`incomplete_fields`・`zero_pages`）を持つので、欠けを確かめる。`prefetch` の `status` が `complete` でも、欠けが無いことは保証しない。"
    ),
    "prefetch.volumes": (
        "メモリからダンプした `.evtx` と `.pf` は、メモリに無いページが0で埋まり、欠けた部分は黙って読み飛ばされる。行の数は「ファイルにあった数」の下限である。すべての結果が `coverage`（読めなかったチャンク・欠けたレコード数、`status`・`incomplete_fields`・`zero_pages`）を持つので、欠けを確かめる。`prefetch` の `status` が `complete` でも、欠けが無いことは保証しない。"
    ),
    "prefetch.files_loaded": (
        "メモリからダンプした `.evtx` と `.pf` は、メモリに無いページが0で埋まり、欠けた部分は黙って読み飛ばされる。行の数は「ファイルにあった数」の下限である。すべての結果が `coverage`（読めなかったチャンク・欠けたレコード数、`status`・`incomplete_fields`・`zero_pages`）を持つので、欠けを確かめる。`prefetch` の `status` が `complete` でも、欠けが無いことは保証しない。"
    ),
    "prefetch.directories": (
        "メモリからダンプした `.evtx` と `.pf` は、メモリに無いページが0で埋まり、欠けた部分は黙って読み飛ばされる。行の数は「ファイルにあった数」の下限である。すべての結果が `coverage`（読めなかったチャンク・欠けたレコード数、`status`・`incomplete_fields`・`zero_pages`）を持つので、欠けを確かめる。`prefetch` の `status` が `complete` でも、欠けが無いことは保証しない。"
    ),
}

#: How to read what a derivation tool wrote.
DERIVATION_NOTES: dict[str, str] = {
    "outlook.attachment": (
        "添付はマルウェアのことがある。開かず、実行しない。同じ内容の添付が複数あっても書き出すのは1件で、行の item_id・filename はその最初のもの（件数は occurrences）。添付されたメール（埋め込みの項目）は sha256 を持たず書き出せない。"
    ),
    "windows.dumpfiles.DumpFiles": ("メモリにあるページだけが書かれ、欠けたページは0のままになるが、失敗として報告されない。"),
    "windows.vadinfo.VadInfo": ("メモリに無いページは0で埋まる（`absent_pages`）。データがもともと無かったことは意味しない。"),
    "memprocfs.vad_dump": (
        "メモリに無いページは0で埋まる（`absent_pages`）。データがもともと無かったことは意味しない。休止状態の主イメージ（`hiberfil.sys` 等）では、データの無いページをゼロとして読めたことにするので、一致や領域が無いことは根拠にならない（`absent_pages` はそのページを数えない）。"
    ),
    "speakeasy.emulate": ("受信データはエミュレーターの擬似の応答で、証拠ではない。書き出すものが無いことは、標本が何もしないことを示さない。"),
}
