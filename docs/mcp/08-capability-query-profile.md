# 08. Capability Query Profile

## 目的

Capabilityクエリプロファイル（以下プロファイル）は、MCPの取得系ツールがCapabilityを扱うために必要な
読み取り側メタデータの**唯一の宣言元**である。

**実行時の宣言元は、パッケージ内のCapabilityの宣言（`CapabilitySpec`。`docs/design/08-runner-contract.md`「Capability追加時の読み取り側実装ポイント」）とする。`atoami/mcp/query_profile.py`は宣言からプロファイルを組み立てる。本章はその設計根拠であり、唯一のデータ源ではない。**

| 置き場所                                    | 役割                                                             |
| ------------------------------------------- | ---------------------------------------------------------------- |
| Capabilityの宣言（`CapabilitySpec`）        | 実行時にサーバが読み込む宣言。配布物に含まれる。`query_profile.py`の表（`CAPABILITY_DEFAULT_FIELDS`等）は宣言から作るビュー。ソース単位の`SOURCE_COVERAGE`だけは`query_profile.py`が持つ |
| 本章                                        | スロットの意味、導出規則、値を選んだ理由。人間向けの設計根拠     |
| `docs/design/14-quality-and-ops.md` 14.8節  | 両者が一致することの検証観点（CQP-001〜CQP-010）                 |

本章だけをデータ源にできないのは、**`docs/`がwheelに含まれないため**である。`pyproject.toml`の
パッケージ指定は`atoami*`であり、インストール済み配布物にMarkdownは存在しない。
「`list_capabilities`と入力検証はプロファイルから導出する」という規約は、そのプロファイルが
実行時に到達できて初めて成立する。

値を実装側だけに置かないのは、選定理由（なぜそのカラムを既定で返すか）が設計判断であり、
コードのリテラルとして置くと理由が失われるためである。両者はテストで突き合わせ、
どちらか一方だけの更新は失敗させる。

`list_capabilities`の結果、`query_records` / `summarize_records` / `query_by_intent`の入力検証、既定射影、
フィルタ受理判定は、すべてプロファイルから導出する。ツール実装側にCapability個別の分岐を置かない。

これがない状態では、Capabilityを1つ増やすたびに「どのカラムを既定で返すか」「どの軸で集約できるか」
「どの条件で絞り込めるか」が実装のどこかへ暗黙に書かれる。`docs/design/05-configuration.md`
「Runner・Capabilityの追加/切り替え手順」が約束する「ツール定義の変更不要」は、その宣言先が
1箇所に定まっていて初めて成立する。

## 正本の分割

プロファイルは既存の正本を**参照する**ものであり、複製しない。

| 内容                                       | 正本                                                           |
| ------------------------------------------ | -------------------------------------------------------------- |
| カラム名・型・null許容・単位・意味         | `docs/design/10-normalized-schema.md`                          |
| 物理レイアウト（パターンA / パターンB）    | `docs/design/10-normalized-schema.md`・`08-runner-contract.md` |
| UNIQUE制約（レコード同一性）               | `docs/design/10-normalized-schema.md`                          |
| 既定ソース（`primary_source`）             | `config/mcp.yaml`・`docs/design/05-configuration.md`           |
| intent解決タグ                             | `config/mcp.yaml`・`docs/mcp/02-query-contract.md`             |
| ツール名・入力スキーマ・説明文             | `docs/mcp/07-tool-catalog.md`                                  |
| クエリ意味論（AND結合・ケース境界・上限）  | `docs/mcp/02-query-contract.md`                                |
| **読み取り側メタデータ（実行時）**         | **`atoami/mcp/query_profile.py`**                  |
| **読み取り側メタデータ（設計根拠）**       | **本章**                                                       |

## プロファイルのスロット

| スロット               | 種別   | 導出/宣言                            | 用途                                                                |
| ---------------------- | ------ | ------------------------------------ | ------------------------------------------------------------------- |
| `fields`               | 導出   | 10章のカラム定義                     | `fields`指定の許可集合、`list_capabilities`                         |
| `field_types`          | 導出   | 10章のカラム型・null許容             | 演算子の受理判定、値の型検査                                        |
| `time_field`           | 宣言   | 本章                                 | `from` / `to`が作用するカラム                                       |
| `order_key`            | 導出   | 10章のUNIQUE制約 + provenanceカラム  | ページングの全順序（`docs/mcp/02-query-contract.md`「ソート契約」） |
| `default_fields`       | 宣言   | 本章                                 | `fields`省略時に返すコアカラム                                      |
| `summarizable_fields`  | 宣言   | 本章                                 | `summarize_records`の`group_by` / `where`                           |
| `coverage`             | 宣言   | 本章（ソース単位）                   | 網羅特性。値域は`docs/mcp/02-query-contract.md`                     |
| `filterable`           | 導出   | `field_types`                        | `where`が受理するフィールド/演算子の組                              |
| `evidence_derived`     | 宣言   | 本章                                 | 証拠由来の自由文字列を返しうるか                                    |
| `time_kinds`           | 宣言   | 本章（パターンBのみ）                | `time_kind`の値と、その時刻が何かの一行（`list_capabilities`）       |

「導出」は`atoami/mcp/query_profile.py`がCapabilityの宣言の物理スキーマ（パターンAのカラム、パターンBの`ChildTableSpec`）から
計算する。「宣言」はCapabilityの宣言が値そのものを持ち（ソース単位の値は`query_profile.py`）、本章の表がその根拠を持つ。両者の一致は
14.8節CQP-010で検証する。

導出スロットを宣言側へ書き写さないのは、カラム名を改名したときに古い写しが残らないようにするためである。
宣言スロットを本章から消さないのは、値の選定理由がコードのリテラルからは読めないためである。

## 導出規則

### `fields`

パターンAのCapabilityでは、10章「recordsテーブル共通フィールド」の`_host_id` / `_artifact_id` / `_source` /
`action`と、当該Capabilityの`records`カラム全量の和とする。`disk_image`由来の`_partition`（10章「条件付き共通カラム」）
も含める。

パターンBのCapabilityでは、親テーブルのデータカラム全量と、`records`側の`action` / `timestamp` /
`timestamp_unix_ms`（と`record_columns`。`time_kind`等）、および`_host_id` / `_artifact_id` / `_source`の和とする。子の無い親の行では`records`側のカラムがnullになる（`docs/mcp/02-query-contract.md`「パターンBの読み取り」）。親行の識別子（`id`）と
子テーブルの外部キー（`pf_file_id`等）は物理的な結合のための列であり、公開しない。

`_host_id` / `_artifact_id` / `_source`は`fields`指定に関わらず常に返す（`docs/mcp/02-query-contract.md`
「`query_records`の結果形状」）。したがって`fields`へ明示指定してもエラーとしないが、`default_fields`には
列挙しない。

### `field_types`

演算子の受理判定に用いる型クラスを、10章のカラム型と格納形式から次のとおり導出する。

| 型クラス    | 判定                                                              |
| ----------- | ----------------------------------------------------------------- |
| `json`      | JSON文字列を格納するカラム（`details`・`_partition`・配列カラム） |
| `timestamp` | ISO 8601 UTC文字列を格納するTEXTカラム、および`*_unix_ms`         |
| `boolean`   | 0/1のみを取ると10章が定めるINTEGERカラム                          |
| `integer`   | 上記以外のINTEGERカラム                                           |
| `address`   | Volatilityの`Hex`・`Bin`から変換したTEXTカラム（`0x`と16桁ゼロ埋めの小文字の16進。10.1節「列の変換規則」） |
| `text`      | 上記以外のカラム                                                  |

判定は上から順に行い、最初に一致した型クラスを採る。`address`のカラムは`schema.py`の`HEX_COLUMNS`である（本章「Memory系Capabilityのプロファイル」）。

**「どのTEXTがISO 8601か」「どのINTEGERが0/1か」は格納型から導けない。** 前者は`created`・`accessed`の
ように名前からも導けず、後者は`timestomped`・`usec_zeros`・`copied`のように`is_`／`has_`接頭辞を持たない。
この2つだけをCapabilityの宣言（`docs/design/08-runner-contract.md`「Capability追加時の読み取り側実装ポイント」）が
カラムの隣で宣言し（`schema.py`の`TIMESTAMP_TEXT_COLUMNS`・`BOOLEAN_COLUMNS`はそのビュー）、プロファイルはそれと格納型から`field_types`を導出する。
プロファイル側にカラム名の写しは持たない。

### `order_key`

**先頭に`_host_id` / `_artifact_id` / `_source`**、続いて当該CapabilityのUNIQUE制約カラム（provenanceと
重複する分を除く）、末尾に**常に**`records.id`（パターンBでは親行の`id`と`records.id`）を置く。

**全順序が成立すべき範囲は、1つのストアの中ではなく、クエリが束ねるストア全体である。**
`normalized.sqlite`はアーティファクトごとに独立したファイルであり、`id`はそれぞれのファイルで1から
振られる（`docs/design/09-result-store.md`）。したがって別々のアーティファクトが同じ`id`の行を持つのは
例外ではなく通常である。`id`で終わるだけのキーは、2つ目のストアが結果に加わった時点で重複し、
そのキーを載せたカーソルは**先に一致した行から再開する**。返していない行を飛ばし、返した行を
もう一度返すという形で現れる。

先頭のprovenance 3カラムがストアを識別し、末尾の`id`がストア内の行を識別する。この2つが揃って
初めてキーは全順序になる。パターンAのUNIQUE制約カラムは既にprovenanceで始まるため（10章）、
重複分は取り除いて連結する。

「UNIQUE制約カラムがnull許容の場合にだけ`id`を補う」としない。全順序が成立するかどうかが
Capabilityごとの判断になり、後からnull許容カラムが1つ加わった時点で、どこにも現れない形で崩れるためである。
無条件に補えば、ページングが必要とする性質（全順序）がCapabilityの構成と独立に保たれる。

### `filterable`

`where`が受理するフィールド/演算子の組は、`field_types`から機械的に決まる。Capabilityごとの
個別列挙は持たない。

| 型クラス    | 受理する演算子                                                        |
| ----------- | --------------------------------------------------------------------- |
| `timestamp` | `eq` `ne` `lt` `lte` `gt` `gte` `in` `not_in` `is_null` `is_not_null` |
| `integer`   | `eq` `ne` `lt` `lte` `gt` `gte` `in` `not_in` `is_null` `is_not_null` |
| `boolean`   | `eq` `ne` `is_null` `is_not_null`                                     |
| `address`   | `eq` `ne` `lt` `lte` `gt` `gte` `in` `not_in` `is_null` `is_not_null` |
| `text`      | `eq` `ne` `in` `not_in` `prefix` `not_prefix` `contains` `not_contains` `is_null` `is_not_null` |
| `json`      | なし（列単位の例外は表の下） |

例外は`details`の列だけで、`contains`・`not_contains`・`is_null`・`is_not_null`を受け付ける。

`json`のキーを指定する条件を受け付けないのは、`details`のキー集合が取得元ツールごとに異なり表記揺れも吸収されていないため
（10章「正規化ディメンション」）、`json_extract`相当の条件を受理すると「綴り違いが0件として静かに返る」
経路を作るためである。`details`の`contains`・`not_contains`はキーを指定せず値の全体を比べるので、この経路を作らない
（`docs/mcp/02-query-contract.md`「`details`の値への部分一致」、ADR-0265）。特定の項目の等値条件や集約軸が要る場合は、
当該フィールドをcanonicalカラムへ昇格させる。これは`summarize_records`の`group_by`が`details`を取らない規約
（`docs/mcp/07-tool-catalog.md`）と同一の判断である。`_partition`と配列カラムは、引く用途が無いので拒否のままとする。

### `evidence_derived`

`details`・`_partition`を除くcanonicalカラムのうち、攻撃者が内容を制御しうる自由文字列を含むものが
1つでもあれば`true`とする。`details`を明示射影した場合は、`evidence_derived`の値に関わらず常に証拠由来として扱う。

## 演算子の語彙

| 演算子        | 値の形           | 意味                                       |
| ------------- | ---------------- | ------------------------------------------ |
| `eq`          | スカラー         | 等値                                       |
| `ne`          | スカラー         | 非等値。nullの行は一致しない               |
| `lt` `lte`    | スカラー         | 未満 / 以下                                |
| `gt` `gte`    | スカラー         | 超過 / 以上                                |
| `in`          | 配列（1件以上）  | いずれかに一致                             |
| `not_in`      | 配列（1件以上）  | いずれにも一致しない。nullの行は一致しない |
| `prefix`      | 文字列か文字列の配列（1件以上） | いずれかに前方一致                  |
| `not_prefix`  | 文字列か文字列の配列（1件以上） | どの値にも前方一致しない。nullの行は一致しない |
| `contains`    | 文字列か文字列の配列（1件以上） | いずれかに部分一致                  |
| `not_contains` | 文字列か文字列の配列（1件以上） | どの値にも部分一致しない。nullの行は一致しない |
| `is_null`     | 値を取らない     | 値がnullである                             |
| `is_not_null` | 値を取らない     | 値がnullでない                             |

`ne` / `not_in` / `not_prefix` / `not_contains`がnullの行に一致しないのはSQLの三値論理そのままである。「その値ではない行」を
nullを含めて取りたい場合は`is_null`との併用ではなく、`is_null`を単独の条件として発行する。
DFIRでは「観測できなかった」と「別の値だった」は別の事実であり、暗黙に合流させない。

`boolean`の列の`eq` / `ne`（スカラーの省略形を含む）に与える値は、`true` / `false`か、`0` / `1`（結果の行がその列を返す表記）とする。どちらで書いても同じ条件になる（`query_records`・`get_adhoc_result`。`summarize_records`は、受け付けるスカラーの等値条件にだけ同じ規則を当てる）。`is_null` / `is_not_null`に与える`true`は演算子の指定であり、この規則の対象ではない。行は`0` / `1`で返るので、行の値を写した条件が拒否されないようにするためである（ADR-0193）。`0` / `1`以外の整数と、整数でない数は拒否する。

`integer`の列と`*_unix_ms`の列へ与える整数は、JSONとして受理されたものであれば、格納の範囲を超えることを理由に拒否しない（JSONの読み取り自体の桁数の上限は別である）。正規化レコードの整数は64ビット符号付き（SQLiteのINTEGER）に収まるので、この範囲の外の値を与えた条件は比較の結果のとおりになる。`eq` / `in`はその値ではどの行にも一致せず、`ne` / `not_in`はその値では行を除かない（nullの行は一致しない）。`lt`〜`gte`は向きに応じて、nullでない全行に一致するか、どの行にも一致しない。nullの行は`ne`を含むどの比較にも一致しない。ジョブの結果（`get_adhoc_result`）は範囲の外の整数を持ちうる（`evtx_dump.records`は2^64未満の整数を保つ）ので、値のとおりに比較する。どちらも同じ比較の規則であり、同じ値の行には、同じ条件が同じ答えを返す（ADR-0222）。

`prefix` / `not_prefix` / `contains` / `not_contains`の文字列比較は大文字小文字を区別しない（`docs/mcp/02-query-contract.md`「共通契約」）。この4つは、1つの文字列か、空でない文字列の配列を取る。`prefix` / `contains`の配列はいずれかの値に当たる行（OR）が一致し、`not_prefix` / `not_contains`の配列は各値の否定のANDで、どの値にも当たらない行だけが一致する。1つの列に「AもBも含む」は書けない（ADR-0176、ADR-0220）。カーソルは、1つの文字列とその1件の配列を同じ条件とし、配列の値の順序を問わない。

`timestamp`型クラスへ与える値はISO 8601 UTC文字列とし、形式不正は`E_QUERY_DATETIME_INVALID`とする。
オフセット（`Z`または`±hh:mm`）の無い値は形式不正として扱う。省かれたオフセットを推定すると、
意図と異なる時刻の証跡を黙って選ぶことになるためである。`from` / `to`も同じ。
`*_unix_ms`カラムへはepoch millisecondsの整数を与える。

`address`型クラスへ与える値は、0以上2^64未満の整数か、`0x`（`0X`も可）と1〜16桁の16進数字（大文字小文字を問わない）の文字列とし、比較の前に格納形式（`0x`と16桁ゼロ埋めの小文字）へ直す。`0x1c69d8d0000`・`0x000001C69D8D0000`・`1952558415872`は同じ値である。それ以外の値は`E_QUERY_INVALID_PARAM`とする。格納形式は桁数が一定なので、`lt`〜`gte`は数値の大小で比べた結果と一致する。ある仮想アドレスを含む領域は`{"start_vpn": {"lte": X}, "end_vpn": {"gte": X}}`で引ける。`prefix`・`contains`（と否定の`not_prefix`・`not_contains`）を受け付けないのは、桁数をそろえた文字列の部分一致がアドレスの意味を持たないためである。

## `where`の契約

`query_records`は任意の`where`オブジェクトを受け付ける。形は`summarize_records`の`where`（等値のみ）を
包含する上位互換とし、`summarize_records`側は`summarizable_fields`のallowlistに限定される点だけが異なる。

```json
{
  "where": {
    "event_id": 4624,
    "channel": { "in": ["Security", "System"] },
    "src_ip": { "prefix": "10.1." },
    "target_user": { "is_not_null": true },
    "timestamp_unix_ms": { "gte": 1705305600000 }
  }
}
```

- キーは`fields`に含まれるカラム名とする
- 値がスカラーまたは配列の場合、`eq`（配列は`in`）の省略形として解釈する
- 値がオブジェクトの場合、キーは演算子名とし、1カラムに複数演算子を指定できる（AND結合）
- `is_null` / `is_not_null`は値`true`を与える。`false`は受理しない（否定の二重表現を作らないため）
- 異なるカラム間はAND結合とする（`docs/mcp/02-query-contract.md`「共通契約」）

`fields`で射影しないカラムも`where`に指定できる。射影と絞り込みは別の関心であり、
「条件に使った列を必ず返す」規則を入れるとコンテキスト予算の制御が効かなくなる。

### 専用パラメータとの関係

`registry_entries`の`category` / `categories` / `category_mode`は専用パラメータとして残す
（`docs/mcp/02-query-contract.md`）。`where`で同じカラムを同時に指定した場合は
`E_QUERY_INVALID_PARAM`とする。同一の絞り込みに2つの経路があると、
どちらが効いているかを結果から判別できないためである。

`from` / `to`は当該Capabilityの`time_field`に対する`gte` / `lte`の省略形とする。
`time_field`が`—`のCapabilityへ指定した場合は`E_QUERY_FILTER_UNSUPPORTED`とし、
`details.time_field: null`と、`time_field`の表の`time_alternative`が示す代替Capability
（`mft_entries`に対する`file_timeline`）を`details.suggested_capability`として返す。`time_alternative`が`—`のCapabilityでは含めない。

### 拒否規則

| 条件                                          | エラーコード                 | `details`に必須で含めるもの           |
| --------------------------------------------- | ---------------------------- | ------------------------------------- |
| `where`のキーが`fields`にない                 | `E_QUERY_FIELD_UNKNOWN`      | `available_fields`・`suggested_fields` |
| 演算子名が語彙にない                          | `E_QUERY_INVALID_PARAM`      | `field` / `supported_operators`       |
| 当該フィールドが受理しない演算子              | `E_QUERY_FILTER_UNSUPPORTED` | `field` / `supported_operators`       |
| 値の型が演算子の要求と合わない                | `E_QUERY_INVALID_PARAM`      | `field` / `operator`                  |
| `in` / `not_in` / `prefix` / `contains` / `not_prefix` / `not_contains`に空配列 | `E_QUERY_INVALID_PARAM` | `field` / `operator`                  |
| 専用パラメータと`where`の重複指定             | `E_QUERY_INVALID_PARAM`      | `field`                               |
| `time_field`を持たないCapabilityへ`from`/`to` | `E_QUERY_FILTER_UNSUPPORTED` | `time_field` / `suggested_capability` |

空配列の`not_in`は、条件を置かないつもりで渡されることが多い（ADR-0176）。そのメッセージには、条件を外すこと、値があることを求めるなら`is_not_null`を使うことを書く。空配列の`in`のメッセージには、一致する行が無い条件であることを書く。空配列の`prefix` / `contains`は`in`と、`not_prefix` / `not_contains`は`not_in`と同じ扱いとする。

正規表現の演算子は無い。演算子名`regex`を拒否するメッセージには、`contains`・`prefix`・`in`・`eq`で書き直すことを固定の文で加える（ADR-0220）。

いずれも**呼び出し側が次の1手を機械可読に決められること**を条件とする。綴り違いや型違いを
0件の成功として返さない（`docs/mcp/03-error-model.md`）。

## Capabilityプロファイル

以下の表が全Capabilityのプロファイル宣言である。`Capability` enumの値集合と1対1で対応し、
過不足は`docs/design/14-quality-and-ops.md` 14.8節の静的検証で拒否する。

### `time_field`

`from` / `to`が作用するカラム。`*_unix_ms`が併記されているCapabilityでは、実装は索引の効く
`*_unix_ms`側を用いてよい。両者は同一のUTC値から導出されるため結果は変わらない（10章）。

| Capability               | `time_field`                        | `time_alternative` | 備考                                                    |
| ------------------------ | ----------------------------------- | ------------------ | ------------------------------------------------------- |
| Memory系（`vol_*`）      | 本章「Memory系Capabilityのプロファイル」 | —             | `datetime`の列の数で決まる                              |
| `event_timeline`         | `timestamp` / `timestamp_unix_ms`   | —                  |                                                         |
| `registry_entries`       | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側。`time_kind`が`key_last_write_timestamp`とプラグインの時刻（10.3節）。子の無い行は時系列クエリから外れる |
| `amcache_file_entries`   | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側。`time_kind`が`file_key_last_write_timestamp`・`link_date`（10.3節） |
| `amcache_driver_binaries` | `timestamp` / `timestamp_unix_ms`  | —                  | 子テーブル側。`time_kind`が`key_last_write_timestamp`・`driver_time_stamp`・`driver_last_write_time`（10.3節） |
| `amcache_device_containers` | `key_last_write_timestamp` / `key_last_write_timestamp_unix_ms` | — | null許容（10.3節） |
| `amcache_device_pnps`     | `key_last_write_timestamp` / `key_last_write_timestamp_unix_ms` | — | null許容（10.3節） |
| `amcache_driver_packages` | `timestamp` / `timestamp_unix_ms`  | —                  | 子テーブル側。`time_kind`が`key_last_write_timestamp`・`date`（10.3節） |
| `wmi_subscriptions`      | `timestamp` / `timestamp_unix_ms`   | —                  |                                                         |
| `ccm_recently_used_apps` | `timestamp` / `timestamp_unix_ms`   | —                  |                                                         |
| `prefetch_execution`     | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側の実行時刻。`time_kind`が`last_run`・`previous_run_0`〜`previous_run_6`（10.4節） |
| `lnk_access`             | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側。`time_kind`が`target_created`・`target_modified`・`target_accessed`・`tracker_created_on`（10.5節） |
| `jumplist_access`        | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側。`time_kind`が`lnk_access`の4つと`destlist_creation_time`・`destlist_last_modified`（10.5節） |
| `shellbag_access`        | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側。`time_kind`が`timestamp`（値を持つキーの最終書き込み）・`subkey_last_write`・`created`・`modified`・`accessed`（10.5節） |
| `recycle_bin_entries`    | `timestamp` / `timestamp_unix_ms`   | —                  | null許容。削除時刻が0の行は時系列クエリから外れる       |
| `scheduled_tasks`        | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側。`time_kind`が`registration_date`・`last_run_time`。時差の無い時刻は行にならない（10.13節） |
| `defender_log_entries`   | `timestamp` / `timestamp_unix_ms`   | —                  | null許容。時差が`UTC`でない行は時系列クエリから外れる（10.13節） |
| `powershell_history`     | —                                  | —                  | 実行の時刻が無い（10.13節） |
| `rdp_cache_tiles`        | —                                  | —                  | タイルは時刻を持たない（10.17節） |
| `rdp_cache_text`         | —                                  | —                  | OCRの行は時刻を持たない（10.19節） |
| `search_index_items` | `timestamp` / `timestamp_unix_ms` | — | 子テーブル側。`time_kind`は時刻の列名（10.16節） |
| `activity_timeline` | `timestamp` / `timestamp_unix_ms` | — | 子テーブル側。予定の時刻を含む（10.16節） |
| `cryptnet_url_cache` | `timestamp` / `timestamp_unix_ms` | — | 子テーブル側 |
| `remote_access_logs` | `timestamp` / `timestamp_unix_ms` | — | 子テーブル側 |
| `web_access_logs` | `timestamp` / `timestamp_unix_ms` | — | `time_kind`は`request` |
| `bits_jobs`              | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側。時刻の無い行は時系列クエリから外れる |
| `onedrive_items`         | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側。時刻の無い項目は時系列クエリから外れる |
| `onedrive_deletions`     | `timestamp` / `timestamp_unix_ms`   | —                  | null許容。秒として読む2表だけが持つ |
| `onedrive_logs`          | `timestamp` / `timestamp_unix_ms`   | —                  | null許容 |
| `recentfilecache_entries` | —                                  | —                  | 時刻を記録しない（10.4節）                              |
| `office_vba_modules`     | —                                   | —                  | マクロの時刻を記録しない（10.18節） |
| `windows_notifications`  | `timestamp` / `timestamp_unix_ms`   | —                  | null許容。通知の到着の時刻（10.20節） |
| `windows_notifications_removed`  | `timestamp` / `timestamp_unix_ms`   | —                  | null許容。通知の到着の時刻（10.20節） |
| `pca_entries`            | `timestamp` / `timestamp_unix_ms`   | —                  | null許容。`event_type`が`LastLaunch`の行は最後の起動、ほかはPCAが事象を記録した時刻（10.21節） |
| `outlook_items`          | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側。`time_kind`が`submit_time`・`delivery_time`・`creation_time`（10.23節） |
| `outlook_attachments`    | —                                   | —                  | 添付は時刻の列を持たない。`source_file`と`item_id`で項目に対応させる（10.23節） |
| `binary_strings`          | —                                  | —                  | 文字列は時刻を持たない（10.10節）。`capability_tags`に登録せず、時刻順の横断の対象にもしない（`docs/mcp/02-query-contract.md`「タグ解決メタデータ」） |
| `ual_client_access`      | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側。`time_kind`が`day`（UTC 0時。精度は日）・`insert_date`・`last_access`（10.9節） |
| `ual_role_access`        | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側。`time_kind`が`first_seen`・`last_seen`     |
| `ual_dns`                | `last_seen` / `last_seen_unix_ms`   | —                  |                                                         |
| `ual_virtual_machines`   | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側。`time_kind`が`creation_time`・`last_seen_active` |
| `ual_system_identity`    | `timestamp` / `timestamp_unix_ms`   | —                  | 子テーブル側。`time_kind`が`creation_time`・`os_last_boot_up_time` |
| `ual_chained_databases`  | —                                   | —                  | 時刻を記録しない（10.9節）                              |
| SRUM系（`srum_*`）       | `timestamp` / `timestamp_unix_ms`   | —                  | プロバイダが記録を書いた時刻（10.8節）であり、使った瞬間ではない。`srum_app_timeline`の`time_kind`が`end_time`の子は集計の区間の終わりである。`from` / `to`は、選んだこれらの時刻に対する条件として当たる（区間が範囲と重なるかは見ない）。パターンBの4つは子テーブル側で、`time_kind`が`timestamp`のほかFILETIMEの列名の時刻を含む。`srum_id_map`は`—`。`srum_other_records`はテーブルに`TimeStamp`が無い行がnull |
| ブラウザ系（`chromium_*`・`firefox_*`） | パターンAは時刻の列（`chromium_visits`は`visit_time` / `visit_time_unix_ms`等）。パターンBは`timestamp` / `timestamp_unix_ms` | — | 10.11節「Capabilityの一覧」。パターンBは子テーブル側で、`time_kind`が時刻の列名。`chromium_search_terms`・`firefox_input_history`は`—`（時刻を記録しない） |
| `file_timeline`          | `timestamp` / `timestamp_unix_ms`   | —                  |                                                         |
| `mft_entries`            | —                                   | `file_timeline`    | 4つの$SI時刻を持つエンティティ。時系列は`file_timeline` |
| `usn_journal`            | `timestamp` / `timestamp_unix_ms`   | —                  |                                                         |
| `logfile_transactions`   | `timestamp` / `timestamp_unix_ms`   | —                  | 推定値を含む。由来は`timestamp_source`（10.6節）        |
| `logfile_records`        | —                                   | `logfile_transactions` | ログレコードは時刻を持たない                        |
| `ntfs_security_descriptors`          | —                                   | —                  | SecurityId索引の参照テーブル                            |
| `ntfs_security_aces`     | —                                   | —                  | ACEの参照テーブル。`security_id`で`ntfs_security_descriptors`と結合  |
| `event_log_coverage`     | —                                   | —                  | ファイル1つの参照テーブル。期間で絞ってから抜けを計算させない |
| `volume_info`            | —                                   | —                  | ボリューム1件の参照テーブル                             |

`mft_entries`が`time_field`を持たないのは、どの時刻を「その行の時刻」とするかを設計が選べないためである。
$SIの4つと$FNの4つはいずれも独立した証跡であり、サーバが1つを代表として選ぶと残りが時系列クエリから
消える。時刻での絞り込みは`created` / `modified` / `accessed` / `mft_modified`を`where`で明示するか、
イベント指向の`file_timeline`を用いる。`query_by_intent`は`mft_entries`を返さない（`docs/mcp/02-query-contract.md`「タグ解決メタデータ」）。

### `time_kinds`

パターンBのCapabilityでは、1行が1つの記録の1つの時刻であり、どの時刻かを`time_kind`が示す。`time_kind`の名前は元の列・項目の名前を
snake_caseにしたもので、時刻が何であるかはほとんど語らない。たとえばShimCacheの`modified_time`はキャッシュが持つファイルの更新時刻で、
実行時刻ではない。`from` / `to`で`time_kind`を指定して引けても、その時刻でそのイベントが起きたとは限らない。そこで、`list_capabilities`は
`capability`を指定した呼び出しで、`time_kinds[]`にそのCapabilityが書きうる`time_kind`のすべてと意味を返す（ADR-0251）。

| フィールド  | 説明                                                                                                         |
| ----------- | ------------------------------------------------------------------------------------------------------------ |
| `time_kind` | `time_kind`の値                                                                                              |
| `meaning`   | その時刻が何かの一行。宣言が無いときは`null`                                                                 |
| `scope`     | `registry_entries`だけ。その時刻を書くRECmdのプラグイン（キーの最終書き込みは`null`）                        |
| `note`      | `meaning`が`null`のときの説明（意味は未宣言であり、名前から時刻の種類を推測しない）。それ以外は`null`        |

- **宣言は1か所にある。** `registry_entries`は`atoami/runners/registry/plugin_time_meanings.py`（プラグインと`time_kind`の組ごと。`plugin_times.py`が宣言する時刻の項目と同じ組）、時刻の名前をRunnerのコードで決めるCapabilityは`atoami/runners/time_kind_meanings.py`の`TIME_KIND_MEANINGS`にある。本章の下の表はそこから生成し、CQP-019が一致を見る。
- **意味は、その項目が何であるかだけを書く。** 判断の仕方（実行の証拠になるか、どう読むか）は書かない。確かめていない項目（プラグインが書く`Timestamp`のうち、元を読んで確かめていないもの）は、意味を宣言せず、表では「未宣言」とし、`list_capabilities`は`meaning`を`null`、`note`を付けて返す。
- **`registry_entries`の`scope`はプラグインであり、`sub_category`ではない。** `registry_items`はプラグインを持たず、`sub_category`はRECmdのバッチが書く`Description`である。どの`sub_category`にどの`time_kind`が出ているかは、`summarize_records`で`sub_category`と`time_kind`を軸にして調べる（宣言は書きうる値、集計は症例に出た値で、別のものである）。意味の行の先頭は成果物の通称（ShimCache、BAM/DAM等）で書く。
- **カタログから作るCapability（`vol_*`・`mpfs_*`・`chromium_*`・`firefox_*`・`ie_*`）は、`time_kind`をカタログの時刻の列から読み、意味はカタログが列ごとに持つ。** VolatilityのCapabilityは`capabilities.yaml`の`time_meanings`、MemProcFSのCapabilityは`memprocfs_catalog.yaml`の時刻の列の`meaning`、ブラウザのCapabilityは`catalog.yaml`の`time`を持つ列の`meaning`である（ADR-0252・ADR-0254）。意味はプラグイン・ブラウザのソースと、同じ事実を持つ別ツールの出力で確かめたものだけを書き、確かめられない列は宣言せず、`meaning`は`null`、`note`が未宣言を述べる。宣言の無い列を持つ一覧は`undeclared_capabilities()`が返し、CQP-019が数える。未宣言なのはInternet ExplorerのWebCache（`ie_webcache_entries`・`ie_webcache_cookies`・`ie_webcache_hsts`）の時刻だけである（列の意味を述べた資料が無い）。

| プラグイン | `time_kind` | 意味 |
| --- | --- | --- |
| `AppCompat` | `modified_time` | ShimCache（AppCompatCache）の項目が持つファイルの最終更新時刻。実行時刻でも、キャッシュに入った時刻でもない |
| `AppPaths` | `timestamp` | None |
| `BamDam` | `execution_time` | BAM/DAMが記録するプログラムの最終実行時刻 |
| `CIDSizeMRU` | `opened_on` | CIDSizeMRU（開く・保存するダイアログの履歴）の項目が開かれた時刻（`OpenedOn`）。時刻が付く項目だけである |
| `DeviceClasses` | `timestamp` | デバイスのクラスの項目（デバイスのサブキー）の最終書き込み時刻（`Timestamp`） |
| `JumplistData` | `executed_on` | JumplistDataの項目が実行された時刻（`ExecutedOn`） |
| `LastVisitedPidlMRU` | `opened_on` | LastVisitedPidlMRU（最後に使ったフォルダの履歴）の項目が開かれた時刻（`OpenedOn`）。時刻が付く項目だけである |
| `NetworkAdapters` | `timestamp` | None |
| `OfficeMRU` | `last_opened` | Office MRUの項目が最後に開かれた時刻（`LastOpened`） |
| `OpenSavePidlMRU` | `opened_on` | OpenSavePidlMRU（開く・保存するダイアログの履歴）の項目が開かれた時刻（`OpenedOn`）。時刻が付く項目だけである |
| `Products` | `timestamp` | None |
| `ProfileList` | `timestamp` | None |
| `ProfileList` | `last_logon_time` | プロファイルの前回のログオン時刻（`LastLogonTime`） |
| `ProfileList` | `last_logoff_time` | プロファイルの前回のログオフ時刻（`LastLogoffTime`） |
| `RADAR` | `last_detection_time` | RADARが記録した最後の検出時刻（`LastDetectionTime`） |
| `RecentDocs` | `opened_on` | RecentDocsの項目が開かれた時刻（`OpenedOn`）。時刻が付く項目だけである |
| `RecentDocs` | `extension_last_opened` | RecentDocsの拡張子ごとのキーの最終書き込み時刻（`ExtensionLastOpened`） |
| `SCSI` | `timestamp` | None |
| `SCSI` | `initial_timestamp` | None |
| `SCSI` | `installed` | SCSIデバイスのインストール時刻（`Installed`） |
| `SCSI` | `first_installed` | SCSIデバイスの最初のインストール時刻（`FirstInstalled`） |
| `SCSI` | `last_connected` | SCSIデバイスの最後の接続時刻（`LastConnected`） |
| `Services` | `name_key_last_write` | サービスのキーの最終書き込み時刻（`NameKeyLastWrite`） |
| `Services` | `parameters_key_last_write` | サービスの`Parameters`サブキーの最終書き込み時刻（`ParametersKeyLastWrite`） |
| `TaskCache` | `created_on` | TaskCacheが記録するタスクの作成時刻（`CreatedOn`） |
| `TaskCache` | `last_start` | TaskCacheが記録するタスクの最後の開始時刻（`LastStart`） |
| `TaskCache` | `last_stop` | TaskCacheが記録するタスクの最後の停止時刻（`LastStop`） |
| `UnInstall` | `timestamp` | None |
| `USB` | `installed` | USBデバイスのインストール時刻（`Installed`） |
| `USB` | `first_installed` | USBデバイスの最初のインストール時刻（`FirstInstalled`） |
| `USB` | `last_connected` | USBデバイスの最後の接続時刻（`LastConnected`） |
| `USBSTOR` | `timestamp` | None |
| `USBSTOR` | `installed` | USBストレージのインストール時刻（`Installed`） |
| `USBSTOR` | `first_installed` | USBストレージの最初のインストール時刻（`FirstInstalled`） |
| `USBSTOR` | `last_connected` | USBストレージの最後の接続時刻（`LastConnected`） |
| `UserAccounts` | `created_on` | アカウントの作成時刻（`CreatedOn`） |
| `UserAccounts` | `last_password_change` | アカウントのパスワードの最終変更時刻（`LastPasswordChange`） |
| `UserAccounts` | `last_login_time` | アカウントの最終ログオン時刻（`LastLoginTime`） |
| `UserAccounts` | `last_incorrect_password` | アカウントの最後の誤ったパスワードの入力時刻（`LastIncorrectPassword`） |
| `UserAssist` | `last_executed` | プログラムの最終実行時刻（`LastExecuted`）。最後の1回だけで、それ以前の実行は残らない。値が0のときは時刻なし |
| `VolumeInfoCache` | `timestamp` | None |
| `WindowsApp` | `install_time` | Windowsアプリのインストール時刻（`InstallTime`） |
| `WindowsPortableDevices` | `timestamp` | None |

| Capability | `time_kind` | 意味 |
| --- | --- | --- |
| `prefetch_execution` | `last_run` | Prefetchファイルが記録する実行時刻の1つ目（最終実行） |
| `prefetch_execution` | `previous_run_0` | Prefetchファイルが記録する実行時刻の2つ目（最終実行の1つ前の実行）。番号は記録の位置で、空の時刻の後ろを詰めない |
| `prefetch_execution` | `previous_run_1` | Prefetchファイルが記録する実行時刻の3つ目（previous_run_0の1つ前の実行）。番号は記録の位置で、空の時刻の後ろを詰めない |
| `prefetch_execution` | `previous_run_2` | Prefetchファイルが記録する実行時刻の4つ目（previous_run_1の1つ前の実行）。番号は記録の位置で、空の時刻の後ろを詰めない |
| `prefetch_execution` | `previous_run_3` | Prefetchファイルが記録する実行時刻の5つ目（previous_run_2の1つ前の実行）。番号は記録の位置で、空の時刻の後ろを詰めない |
| `prefetch_execution` | `previous_run_4` | Prefetchファイルが記録する実行時刻の6つ目（previous_run_3の1つ前の実行）。番号は記録の位置で、空の時刻の後ろを詰めない |
| `prefetch_execution` | `previous_run_5` | Prefetchファイルが記録する実行時刻の7つ目（previous_run_4の1つ前の実行）。番号は記録の位置で、空の時刻の後ろを詰めない |
| `prefetch_execution` | `previous_run_6` | Prefetchファイルが記録する実行時刻の8つ目（previous_run_5の1つ前の実行）。番号は記録の位置で、空の時刻の後ろを詰めない |
| `lnk_access` | `target_created` | ショートカットのターゲットのファイルの作成時刻（LNKに記録された値） |
| `lnk_access` | `target_modified` | ショートカットのターゲットのファイルの更新時刻（LNKに記録された値） |
| `lnk_access` | `target_accessed` | ショートカットのターゲットのファイルのアクセス時刻（LNKに記録された値） |
| `lnk_access` | `tracker_created_on` | TrackerDataBaseBlockが記録するショートカットの生成時刻 |
| `scheduled_tasks` | `registration_date` | タスクの定義に書かれた登録日時（RegistrationInfo/Date。時差のあるものだけ） |
| `scheduled_tasks` | `last_run_time` | .jobに記録された最後の実行時刻（時差のあるものだけ） |
| `outlook_items` | `submit_time` | 項目が送信された時刻（`PidTagClientSubmitTime`） |
| `outlook_items` | `delivery_time` | 項目がストアに届いた時刻（`PidTagMessageDeliveryTime`。利用者が読んだ時刻ではない） |
| `outlook_items` | `creation_time` | ストアで項目が作られた時刻（同期やコピーの時刻のことがある） |
| `search_index_items` | `date_created` | 索引が持つ項目の作成日時 |
| `search_index_items` | `date_modified` | 索引が持つ項目の更新日時 |
| `search_index_items` | `date_accessed` | 索引が持つ項目のアクセス日時 |
| `search_index_items` | `item_date` | 索引が持つ項目の代表の日時（種類により意味が違う） |
| `search_index_items` | `gather_time` | 索引が項目を集めた時刻（利用者の操作の時刻ではない） |
| `search_index_items` | `gather_last_modified` | 索引の収集が記録する項目の更新日時 |
| `search_index_items` | `date_visited` | 索引が持つ閲覧日時（閲覧の項目） |
| `search_index_items` | `activity_start_time` | 索引が持つ活動の開始時刻 |
| `search_index_items` | `activity_end_time` | 索引が持つ活動の終了時刻 |
| `activity_timeline` | `start_time` | 活動の開始時刻 |
| `activity_timeline` | `end_time` | 活動の終了時刻 |
| `activity_timeline` | `created_time` | 記録が作られた時刻 |
| `activity_timeline` | `last_modified_time` | 記録が最後に変更された時刻（同期を含む） |
| `activity_timeline` | `last_modified_on_client` | 端末で記録が最後に変更された時刻 |
| `activity_timeline` | `original_last_modified_on_client` | 元の記録が端末で最後に変更された時刻 |
| `activity_timeline` | `expiration_time` | 記録が消える予定の時刻（起きた出来事の時刻ではない） |
| `activity_timeline` | `local_expiration_time` | 端末で記録が消える予定の時刻（起きた出来事の時刻ではない） |
| `activity_timeline` | `operation_expiration_time` | 送信待ちの記録が消える予定の時刻（起きた出来事の時刻ではない） |
| `cryptnet_url_cache` | `last_sync_time` | CryptoAPIがそのURLを最後に取得した時刻（利用者がURLを開いた時刻とは限らない） |
| `cryptnet_url_cache` | `last_modified` | 取得元が返した更新日時（端末の出来事の時刻ではない） |
| `cryptnet_url_cache` | `this_update` | 取得した失効情報が持つ発行日時 |
| `cryptnet_url_cache` | `next_update` | 取得した失効情報が持つ次の発行の予定日時 |
| `cryptnet_url_cache` | `publish_time` | 取得した内容が持つ公開日時 |
| `cryptnet_url_cache` | `expire_time` | 控えの期限（起きた出来事の時刻ではない） |
| `remote_access_logs` | `time` | ツールがUTCか時差付きで書いた出来事の時刻 |
| `remote_access_logs` | `end_time` | TeamViewerの接続の一覧が記録した接続の終了 |
| `jumplist_access` | `target_created` | ジャンプリストの項目のターゲットのファイルの作成時刻（項目のLNKに記録された値） |
| `jumplist_access` | `target_modified` | ジャンプリストの項目のターゲットのファイルの更新時刻（項目のLNKに記録された値） |
| `jumplist_access` | `target_accessed` | ジャンプリストの項目のターゲットのファイルのアクセス時刻（項目のLNKに記録された値） |
| `jumplist_access` | `tracker_created_on` | TrackerDataBaseBlockが記録する項目のショートカットの生成時刻 |
| `jumplist_access` | `destlist_creation_time` | DestListの項目が作られた時刻（`CreationTime`）。Customのジャンプリストは持たない |
| `jumplist_access` | `destlist_last_modified` | DestListの項目が最後に開かれた時刻（`LastModified`）。Customのジャンプリストは持たない |
| `bits_jobs` | `created` | ジョブの作成時刻 |
| `bits_jobs` | `modified` | ジョブが最後に変更された時刻 |
| `bits_jobs` | `transfer_completed` | ジョブの転送が完了した時刻 |
| `bits_jobs` | `expiration` | ジョブが変更されなければBITSが削除する時刻（起きた出来事の時刻ではない） |
| `bits_jobs` | `remote_modified` | ファイルの記録が持つ取得元の更新時刻（端末の出来事の時刻ではない） |
| `onedrive_items` | `last_change` | 同期データベースが持つ項目の`lastChange` |
| `onedrive_items` | `disk_creation` | 同期データベースが持つ`diskCreationTime` |
| `onedrive_items` | `disk_last_access` | 同期データベースが持つ`diskLastAccessTime` |
| `onedrive_items` | `first_hydration` | `od_HydrationData`の`firstHydrationTime`（秒として読む。試料で確かめていない） |
| `onedrive_items` | `last_hydration` | `od_HydrationData`の`lastHydrationTime`（秒として読む。試料で確かめていない） |
| `onedrive_items` | `hydration_notification` | 古い版の`od_HydrationData`の`notificationTime`（秒として読む。試料で確かめていない） |
| `shellbag_access` | `timestamp` | 値を持つキー（`key_path`）の最終書き込み時刻。そのキーの値（子の項目・`MRUListEx`）のいずれかが最後に書かれた時刻 |
| `shellbag_access` | `subkey_last_write` | 項目のサブキー（`key_path\value_name`）の最終書き込み時刻。その項目の子が最後に書かれた時刻 |
| `shellbag_access` | `created` | 項目が記録されたときの、フォルダ自身の作成時刻（FAT形式で2秒単位。イベントの時刻ではない） |
| `shellbag_access` | `modified` | 項目が記録されたときの、ファイル項目の更新時刻（FAT形式で2秒単位。イベントの時刻ではない） |
| `shellbag_access` | `accessed` | 項目が記録されたときの、フォルダ自身のアクセス時刻（FAT形式で2秒単位。イベントの時刻ではない） |
| `amcache_file_entries` | `file_key_last_write_timestamp` | 項目のキーの最終書き込み時刻 |
| `amcache_file_entries` | `link_date` | 実行ファイルのPEヘッダに記録されているリンク日時 |
| `amcache_file_entries` | `volume_id_last_write_timestamp` | 旧形式のハイブの、ボリュームのキーの最終書き込み時刻 |
| `amcache_file_entries` | `last_modified` | 旧形式のハイブの値`11`。ファイルの更新時刻 |
| `amcache_file_entries` | `created` | 旧形式のハイブの値`12`。ファイルの作成時刻 |
| `amcache_file_entries` | `last_modified_store` | 旧形式のハイブの値`17`。Server 2012 R2の実物ではファイルの`$SI`の更新時刻と一致した |
| `amcache_driver_binaries` | `key_last_write_timestamp` | 項目のキーの最終書き込み時刻 |
| `amcache_driver_binaries` | `driver_time_stamp` | ドライバのPEヘッダに記録されているリンク日時 |
| `amcache_driver_binaries` | `driver_last_write_time` | ドライバのファイルの最終書き込み時刻 |
| `amcache_driver_packages` | `key_last_write_timestamp` | 項目のキーの最終書き込み時刻 |
| `amcache_driver_packages` | `date` | パッケージのドライバの日付（INFの`DriverVer`） |
| `ual_client_access` | `day` | アクセスがあった日（UTCの0時。精度は日で、0時にアクセスがあったことは意味しない） |
| `ual_client_access` | `insert_date` | その年に初めてアクセスした時刻（`InsertDate`） |
| `ual_client_access` | `last_access` | その年に最後にアクセスした時刻（`LastAccess`） |
| `ual_role_access` | `first_seen` | ロールが初めて確認された時刻（`FirstSeen`） |
| `ual_role_access` | `last_seen` | ロールが最後に確認された時刻（`LastSeen`）。年を越えることがある |
| `ual_virtual_machines` | `creation_time` | 仮想マシンの作成時刻（`CreationTime`） |
| `ual_virtual_machines` | `last_seen_active` | 仮想マシンが最後にアクティブだった時刻（`LastSeenActive`） |
| `ual_system_identity` | `creation_time` | 構成の行が作られた時刻（`CreationTime`） |
| `ual_system_identity` | `os_last_boot_up_time` | OSの最終起動時刻（`OSLastBootUpTime`をUTCに直した時刻） |
| `srum_network_connectivity` | `timestamp` | SRUMのプロバイダが記録を書いた時刻（`TimeStamp`） |
| `srum_network_connectivity` | `connect_start_time` | 接続の開始時刻（`ConnectStartTime`） |
| `srum_app_timeline` | `timestamp` | SRUMのプロバイダが記録を書いた時刻（`TimeStamp`） |
| `srum_app_timeline` | `end_time` | 区間の終了時刻（`EndTime`） |
| `srum_vfu` | `timestamp` | SRUMのプロバイダが記録を書いた時刻（`TimeStamp`） |
| `srum_vfu` | `start_time` | 区間の開始時刻（`StartTime`） |
| `srum_vfu` | `end_time` | 区間の終了時刻（`EndTime`） |
| `srum_energy_usage` | `timestamp` | SRUMのプロバイダが記録を書いた時刻（`TimeStamp`） |
| `srum_energy_usage` | `event_timestamp` | イベントの時刻（`EventTimestamp`） |

| カタログのCapability | `time_kind` | 意味 |
| --- | --- | --- |
| `vol_windows_mftscan_mft_scan` | `created` | 行の属性（`attribute_type`列。`STANDARD_INFORMATION`か`FILE_NAME`）が記録するファイルの作成時刻 |
| `vol_windows_mftscan_mft_scan` | `modified` | 同じ属性が記録するファイルの内容の更新時刻 |
| `vol_windows_mftscan_mft_scan` | `updated` | 同じ属性が記録するMFTレコードの変更時刻（`UpdatedTime`） |
| `vol_windows_mftscan_mft_scan` | `accessed` | 同じ属性が記録するファイルのアクセス時刻 |
| `vol_windows_orphan_kernel_threads` | `create_time` | スレッドの作成時刻（ETHREADの`CreateTime`） |
| `vol_windows_orphan_kernel_threads` | `exit_time` | スレッドの終了時刻（ETHREADの`ExitTime`）。終了していないスレッドは、同じ位置を使う`KeyedWaitChain`のカーネルアドレスが入るため時刻なし |
| `vol_windows_processes` | `create_time` | プロセスの作成時刻（EPROCESSの`CreateTime`） |
| `vol_windows_processes` | `exit_time` | プロセスの終了時刻（EPROCESSの`ExitTime`）。終了していないプロセスは0で、時刻なし |
| `vol_windows_pstree` | `create_time` | プロセスの作成時刻（EPROCESSの`CreateTime`） |
| `vol_windows_pstree` | `exit_time` | プロセスの終了時刻（EPROCESSの`ExitTime`）。終了していないプロセスは0で、時刻なし |
| `vol_windows_registry_amcache` | `last_modify_time` | 項目のキーの最終書き込み時刻。ただしWindows 8形式の`File`項目は値`11`（FILETIME） |
| `vol_windows_registry_amcache` | `last_modify_time2` | Windows 8形式の`File`項目の値`17`（FILETIME）。他の項目は持たない |
| `vol_windows_registry_amcache` | `install_time` | 項目の種類ごとに異なる。Windows 8形式の`File`は値`12`（FILETIME）、`Program`は値`a`（Unix時刻）、Windows 10形式の`InventoryApplication`は`InstallDate`の文字列 |
| `vol_windows_registry_amcache` | `compile_time` | 項目の種類ごとに異なる。Windows 8形式の`File`は値`f`（Unix時刻）、Windows 10形式の`InventoryApplicationFile`は`LinkDate`の文字列、`Driver`は`DriverTimeStamp`（Unix時刻） |
| `vol_windows_registry_scheduled_tasks` | `creation_time` | 名前は作成時刻だが、中身はタスクの最終実行時刻（DynamicInfoの2番目のFILETIME）。Volatility 3 2.28.2は`DynamicInfo`を作るとき作成時刻と最終実行時刻を入れ替えて渡す（同じタスクのMemProcFSの`TimeLastRun`と一致することを確認した） |
| `vol_windows_registry_scheduled_tasks` | `last_run_time` | 名前は最終実行時刻だが、中身はタスクの作成時刻（DynamicInfoの1番目のFILETIME）。Volatility 3 2.28.2の入れ替えによる（同じタスクのMemProcFSの`TimeCreate`と一致することを確認した） |
| `vol_windows_registry_scheduled_tasks` | `last_successful_run_time` | タスクの最後に成功した実行の時刻（DynamicInfoの`LastSuccessTime`。同じタスクのMemProcFSの`TimeCompleted`と一致する） |
| `vol_windows_registry_userassist` | `last_write_time` | その行を含む`Count`キーの最終書き込み時刻。同じキーの行はすべて同じ値を持ち、その行の値が書かれた時刻とは限らない |
| `vol_windows_registry_userassist` | `last_updated` | UserAssistの値のデータが持つ`LastUpdated`の時刻。値が0のときは時刻なし |
| `vol_windows_shimcachemem` | `last_modified` | ShimCacheの項目が持つファイルの最終更新時刻。実行時刻でも、キャッシュに入った時刻でもない |
| `vol_windows_shimcachemem` | `last_update` | ShimCacheの項目の`LastUpdate`。XP（SP2・SP3）の構造だけが持ち、他のWindowsでは値がない |
| `vol_windows_thrdscan` | `create_time` | スレッドの作成時刻（ETHREADの`CreateTime`） |
| `vol_windows_thrdscan` | `exit_time` | スレッドの終了時刻（ETHREADの`ExitTime`）。終了していないスレッドは、同じ位置を使う`KeyedWaitChain`のカーネルアドレスが入るため時刻なし |
| `vol_windows_threads` | `create_time` | スレッドの作成時刻（ETHREADの`CreateTime`） |
| `vol_windows_threads` | `exit_time` | スレッドの終了時刻（ETHREADの`ExitTime`）。終了していないスレッドは、同じ位置を使う`KeyedWaitChain`のカーネルアドレスが入るため時刻なし |
| `mpfs_amcache_driver_binaries` | `key_last_write` | 項目のキーの最終書き込み時刻 |
| `mpfs_amcache_driver_binaries` | `driver_last_write_time` | ドライバのファイルの最終書き込み時刻（Amcacheの`DriverLastWriteTime`） |
| `mpfs_amcache_files` | `key_last_write` | 項目のキーの最終書き込み時刻 |
| `mpfs_amcache_files` | `link_date` | 実行ファイルのPEヘッダに記録されているリンク日時（Amcacheの`LinkDate`）。1970-01-01は時刻なし |
| `mpfs_eventlog` | `time_created` | イベントのXMLの`System/TimeCreated`の`SystemTime` |
| `mpfs_eventlog` | `record_time` | EVTXのレコードヘッダが持つ時刻 |
| `mpfs_eventlog_summary` | `first_time` | そのログで解析できたイベントのうち最も古い時刻（`TimeCreated`、無ければレコードヘッダの時刻） |
| `mpfs_eventlog_summary` | `last_time` | そのログで解析できたイベントのうち最も新しい時刻（`TimeCreated`、無ければレコードヘッダの時刻） |
| `mpfs_prefetch` | `run_time1` | Prefetchファイルが記録する実行時刻の配列の1番目（最大8個）。範囲外の値は時刻なし |
| `mpfs_prefetch` | `run_time2` | Prefetchファイルが記録する実行時刻の配列の2番目（最大8個）。範囲外の値は時刻なし |
| `mpfs_prefetch` | `run_time3` | Prefetchファイルが記録する実行時刻の配列の3番目（最大8個）。範囲外の値は時刻なし |
| `mpfs_prefetch` | `run_time4` | Prefetchファイルが記録する実行時刻の配列の4番目（最大8個）。範囲外の値は時刻なし |
| `mpfs_prefetch` | `run_time5` | Prefetchファイルが記録する実行時刻の配列の5番目（最大8個）。範囲外の値は時刻なし |
| `mpfs_prefetch` | `run_time6` | Prefetchファイルが記録する実行時刻の配列の6番目（最大8個）。範囲外の値は時刻なし |
| `mpfs_prefetch` | `run_time7` | Prefetchファイルが記録する実行時刻の配列の7番目（最大8個）。範囲外の値は時刻なし |
| `mpfs_prefetch` | `run_tim8` | Prefetchファイルが記録する実行時刻の配列の8番目（最大8個）。範囲外の値は時刻なし |
| `mpfs_process` | `create_time` | プロセスの作成時刻（EPROCESSの`CreateTime`） |
| `mpfs_process` | `exit_time` | プロセスの終了時刻（EPROCESSの`ExitTime`）。終了していないプロセスは0で、時刻なし |
| `mpfs_tasks` | `time_most_recent` | `TimeReg`・`TimeCreate`・`TimeLastRun`・`TimeCompleted`のうち最も新しい時刻。MemProcFSが求めた値で、タスクが記録した時刻ではない |
| `mpfs_tasks` | `time_reg` | タスクのキーの最終書き込み時刻。通常は`TaskCache\Tree`のタスクのキーのもの。同じタスクを指すキーが複数あるときは新しい方で、Treeに無いタスクは`TaskCache\Tasks\{GUID}`のキーのもの。タスクの実行や`TaskCache\Tasks\{GUID}`の値の書き込みの時刻とは限らない |
| `mpfs_tasks` | `time_create` | タスクの作成時刻（DynamicInfoの1番目のFILETIME） |
| `mpfs_tasks` | `time_last_run` | タスクの最終実行時刻（DynamicInfoの2番目のFILETIME） |
| `mpfs_tasks` | `time_completed` | タスクの最後に完了した実行の時刻（DynamicInfoの`LastSuccessTime`の位置の値） |
| `mpfs_threads` | `create_time` | スレッドの作成時刻（ETHREADの`CreateTime`） |
| `mpfs_threads` | `exit_time` | スレッドの終了時刻（ETHREADの`ExitTime`）。終了していないスレッドは0で、時刻なし |
| `chromium_downloads` | `start_time` | ダウンロードを開始した時刻（`start_time`）。後から変わらない |
| `chromium_downloads` | `end_time` | ダウンロードが完了とされた時刻（`end_time`）。完了していなければ0で、時刻なし |
| `chromium_downloads` | `last_access_time` | ダウンロードしたファイルを最後に開いた時刻（`last_access_time`）。一度も開いていなければ0で、時刻なし。古い版のファイルには列がない |
| `chromium_cookies` | `creation_utc` | Cookieを作った時刻（`creation_utc`）。更新しても引き継がれる |
| `chromium_cookies` | `expires_utc` | Cookieの有効期限（`expires_utc`）。出来事の時刻ではない。セッションCookieは0で、保存時に最大400日先へ丸められる |
| `chromium_cookies` | `last_access_utc` | Cookieを最後に使った時刻（`last_access_utc`）。更新は最短60秒の間隔 |
| `chromium_cookies` | `last_update_utc` | Cookieの値を最後に更新した時刻（`last_update_utc`）。0は未更新。版18以降の列 |
| `chromium_logins` | `date_created` | ログインをChromeが保存した時刻（`date_created`） |
| `chromium_logins` | `date_last_used` | ログインを最後に使った時刻（`date_last_used`）。フォームの送信に成功した後に更新され、既定は`date_created` |
| `chromium_logins` | `date_password_modified` | パスワードの値を最後に変えた時刻（`date_password_modified`）。古い資格情報では未設定のことがある |
| `chromium_logins` | `date_received` | 共有機能で他の利用者からパスワードを受け取った時刻（`date_received`）。共有されたもの以外は空 |
| `chromium_logins` | `date_last_filled` | ログインをサイトのフォームへ入力した時刻（`date_last_filled`）。送信の成否は問わない。版42以降の列 |
| `chromium_autofill` | `date_created` | その入力値を利用者が最初に入力した日時（`date_created`） |
| `chromium_autofill` | `date_last_used` | その入力値を利用者が最後に入力した日時（`date_last_used`） |
| `chromium_credit_cards` | `date_modified` | カードの項目を最後に変更した時刻（`date_modified`） |
| `chromium_credit_cards` | `use_date` | カードをフォームの入力に最後に使った時刻（`use_date`）。版61以降の列 |
| `chromium_bookmarks` | `date_added` | ノード（ブックマークまたはフォルダ）を追加した時刻（`date_added`） |
| `chromium_bookmarks` | `date_last_used` | ブックマークを最後に開いた時刻（`date_last_used`）。URLだけが対象で、フォルダは0で時刻なし |
| `chromium_bookmarks` | `date_modified` | フォルダの中身を最後に変えた時刻（`date_modified`）。フォルダにだけある |
| `chromium_extensions` | `install_time` | 拡張機能を導入した時刻（`install_time`）。古い版のChromiumだけが書き、導入・更新のたびに書き直される。新しい版は書かない |
| `chromium_extensions` | `first_install_time` | 拡張機能を最初に導入した時刻（`first_install_time`）。更新では書き換わらず、削除すると消える |
| `chromium_extensions` | `last_update_time` | 拡張機能を最後に導入・更新した時刻（`last_update_time`） |
| `chromium_top_sites_thumbnails` | `last_updated` | サムネイルを最後に更新（撮影）した時刻（`last_updated`） |
| `chromium_top_sites_thumbnails` | `last_forced` | 強制サムネイルを最後に強制した時刻（`last_forced`）。強制でない行は0で、時刻なし |
| `chromium_favicon_bitmaps` | `last_updated` | アイコンをテーブルへ入れた（取得した）時刻（`last_updated`）。0は期限切れの扱いで、ON_DEMANDの画像は常に0 |
| `chromium_favicon_bitmaps` | `last_requested` | アイコンを最後に要求した時刻（`last_requested`）。ON_DEMANDの画像だけが持ち、ほかは0 |
| `chromium_dips_bounces` | `first_site_storage_time` | サイトがストレージ（Cookie等）へ書いた最初の時刻。版9まで |
| `chromium_dips_bounces` | `last_site_storage_time` | サイトがストレージ（Cookie等）へ書いた最後の時刻。版9まで |
| `chromium_dips_bounces` | `first_user_interaction_time` | そのサイトで利用者が操作した最初の時刻。後の版では`first_user_activation_time`に改名された |
| `chromium_dips_bounces` | `last_user_interaction_time` | そのサイトで利用者が操作した最後の時刻。後の版では`last_user_activation_time`に改名された |
| `chromium_dips_bounces` | `first_user_activation_time` | そのサイトで利用者が操作（ユーザーアクティベーション）した最初の時刻 |
| `chromium_dips_bounces` | `last_user_activation_time` | そのサイトで利用者が操作（ユーザーアクティベーション）した最後の時刻 |
| `chromium_dips_bounces` | `first_stateful_bounce_time` | そのサイトを経由する転送のうち、そのサイトがストレージへ書いていたものの最初の時刻。版9まで |
| `chromium_dips_bounces` | `last_stateful_bounce_time` | そのサイトを経由する転送のうち、そのサイトがストレージへ書いていたものの最後の時刻。版9まで |
| `chromium_dips_bounces` | `first_stateless_bounce_time` | ストレージへ書かない転送の最初の時刻。版1のみで、版2への移行で全転送の時刻に置き換わる |
| `chromium_dips_bounces` | `last_stateless_bounce_time` | ストレージへ書かない転送の最後の時刻。版1のみで、版2への移行で全転送の時刻に置き換わる |
| `chromium_dips_bounces` | `first_bounce_time` | そのサイトを経由する転送（ストレージへ書いたものも書かないものも）の最初の時刻 |
| `chromium_dips_bounces` | `last_bounce_time` | そのサイトを経由する転送（ストレージへ書いたものも書かないものも）の最後の時刻 |
| `chromium_dips_bounces` | `first_web_authn_assertion_time` | そのサイトでWebAuthnの認証（assertion）が成功した最初の時刻。失敗は数えない |
| `chromium_dips_bounces` | `last_web_authn_assertion_time` | そのサイトでWebAuthnの認証（assertion）が成功した最後の時刻。失敗は数えない |
| `chromium_keywords` | `date_created` | 検索エンジンの項目を作った日時（`date_created`）。追跡を始める前の項目は0で、時刻なし |
| `chromium_keywords` | `last_modified` | 利用者が作成後に項目を最後に変更した日時（`last_modified`）。0のことがある |
| `chromium_keywords` | `last_visited` | その検索エンジンを最後に使った（訪れた）日時（`last_visited`）。一度も使っていなければ0で、時刻なし |
| `chromium_addresses` | `use_date` | 住所をフォームの入力に最後に使った時刻（`use_date`） |
| `chromium_addresses` | `date_modified` | 住所を最後に変更した時刻（`date_modified`） |
| `chromium_addresses` | `use_date2` | 住所の2番目に新しい使用時刻（`use_date2`）。版132から144のファイルだけが持ち、使用が1回なら空 |
| `chromium_addresses` | `use_date3` | 住所の3番目に新しい使用時刻（`use_date3`）。版132から144のファイルだけが持ち、使用が2回以下なら空 |
| `chromium_autofill_profiles` | `use_date` | 住所プロファイルをフォームの入力に最後に使った時刻（`use_date`）。版61以降の列 |
| `chromium_autofill_profiles` | `date_modified` | 住所プロファイルを最後に変更した時刻（`date_modified`）。版30以降の列 |
| `chromium_transport_security` | `sts_observed` | そのホストのHSTSの状態を最後に観測した（ヘッダーを受け取った）時刻（`sts_observed`）。ヘッダーを受け取るたびに書き直される |
| `chromium_transport_security` | `expiry` | HSTSの有効期限（`expiry`）。出来事の時刻ではない |
| `chromium_transport_security` | `pkp_observed` | 公開鍵ピンの状態を最後に観測した時刻（`pkp_observed`）。版1のみ（Chrome 71以前） |
| `chromium_transport_security` | `dynamic_spki_hashes_expiry` | 公開鍵ピンの有効期限（`dynamic_spki_hashes_expiry`）。出来事の時刻ではない。版1のみ |
| `chromium_transport_security` | `expect_ct_observed` | そのホストのExpect-CTの状態を最後に観測した時刻（`expect_ct_observed`）。Chrome 85から109 |
| `chromium_transport_security` | `expect_ct_expiry` | Expect-CTの有効期限（`expect_ct_expiry`）。出来事の時刻ではない |
| `chromium_content_settings` | `last_modified` | その設定を最後に書き込んだ時刻（`last_modified`）。0のときは書かれない |
| `chromium_content_settings` | `expiration` | その設定の有効期限（`expiration`）。出来事の時刻ではない。期限が過ぎた設定は次の読み込みで消える |
| `chromium_content_settings` | `last_used` | 許可を最後に使った時刻（`last_used`）。設定の確認や変更は使用に含まれない。24時間より古い値は読み込み時に消される |
| `chromium_content_settings` | `last_visit` | そのサイトを最後に訪れた時刻（`last_visit`）。自動失効の追跡を有効にした設定だけが持つ |
| `chromium_content_settings` | `last_engagement_time` | サイトのエンゲージメントの得点を最後に更新した時刻（`site_engagement`の`lastEngagementTime`） |
| `chromium_content_settings` | `last_shortcut_launch_time` | インストール済みのショートカットからそのサイトを最後に起動した時刻（`site_engagement`の`lastShortcutLaunchTime`） |
| `chromium_content_settings` | `last_media_playback_time` | そのサイトでメディアを最後に再生した時刻（`media_engagement`の`lastMediaPlaybackTime`） |
| `firefox_downloads` | `date_added` | 保存先の注釈（`downloads/destinationFileURI`）の行を書いた時刻（`moz_annos.dateAdded`）。ダウンロードの開始時刻そのものではない |
| `firefox_downloads` | `end_time` | ダウンロードが終了・失敗・取消しで止まった時刻（`downloads/metaData`の`endTime`） |
| `firefox_legacy_downloads` | `start_time` | ダウンロードを始めた時刻（`startTime`） |
| `firefox_legacy_downloads` | `end_time` | ダウンロードの行を最後に更新したときの時刻（`mLastUpdate`）。完了時に現在時刻が入り、途中は進捗の通知の時刻で、最初の挿入時は開始時刻と同じ |
| `firefox_bookmarks` | `date_added` | 項目を追加した時刻（`dateAdded`） |
| `firefox_bookmarks` | `last_modified` | 項目を最後に変更した時刻（`lastModified`）。フォルダは子が変わったときにも動く |
| `firefox_cookies` | `expiry` | Cookieの有効期限（`expiry`）。出来事の時刻ではない。セッションCookieも値を持つ |
| `firefox_cookies` | `last_accessed` | Cookieを最後に作成・変更・サーバーへ送信した時刻（`lastAccessed`）。概算のことがある |
| `firefox_cookies` | `creation_time` | Cookieを最初に作った時刻（`creationTime`） |
| `firefox_cookies` | `update_time` | Cookieを最後に更新（置き換え）した時刻（`updateTime`）。新規なら`creation_time`と同じ。スキーマ17へ移行した時点で既にあった行は、すべて移行した時刻 |
| `firefox_form_history` | `first_used` | 入力値の項目を最初に作った時刻（`firstUsed`） |
| `firefox_form_history` | `last_used` | 入力値を最後に使った時刻（`lastUsed`） |
| `firefox_logins` | `time_created` | ログインを最初に作った時刻（`timeCreated`） |
| `firefox_logins` | `time_last_used` | ログインをフォームの送信またはHTTP認証の開始に最後に使った時刻（`timeLastUsed`） |
| `firefox_logins` | `time_password_changed` | ログインを最後に変更した時刻（`timePasswordChanged`）。名前に反し、パスワードだけでなくユーザー名の変更でも動く |
| `firefox_signons` | `time_created` | ログインを作った時刻（`timeCreated`）。追加時に現在時刻が入る |
| `firefox_signons` | `time_last_used` | ログインを最後に使った時刻（`timeLastUsed`）。追加時に現在時刻が入る |
| `firefox_signons` | `time_password_changed` | パスワードを最後に変えた時刻（`timePasswordChanged`）。追加時に現在時刻が入り、パスワードが変わるときに更新される |
| `firefox_extensions` | `install_date` | アドオンを最初にインストールした時刻（`installDate`）。更新しても変わらない。プロファイルが見つけただけのアドオンはファイルの更新時刻 |
| `firefox_extensions` | `update_date` | アドオンを最後にインストール・更新した時刻（`updateDate`）。初回は`install_date`と同じで、見つけただけのものはファイルの更新時刻 |
| `firefox_permissions` | `expire_time` | 許可の有効期限（`expireTime`）。期限付きの許可だけが持ち、0は期限なし |
| `firefox_permissions` | `modification_time` | 許可を最後に書き込んだ時刻（`modificationTime`）。列を足したスキーマ変更の前からある行は0 |
| `firefox_host_permissions` | `expire_time` | 許可の有効期限（`expireTime`）。期限付きの許可だけが持ち、0は期限なし |
| `firefox_host_permissions` | `modification_time` | 許可を最後に書き込んだ時刻（`modificationTime`）。列を足したスキーマ変更の前からある行は0 |
| `firefox_sessions` | `last_accessed` | タブを最後に選択した時刻（`lastAccessed`） |
| `firefox_sessions` | `closed_at` | タブ（閉じたウィンドウのタブはウィンドウ）を閉じた時刻（`closedAt`） |
| `firefox_session_files` | `start_time` | セッションの開始時刻（`session.startTime`）。セッションを復元したときは前のセッションの値を引き継ぐので、1回のブラウザ起動の時刻とは限らない |
| `firefox_session_files` | `last_update` | Firefoxがこのセッションの状態を組み立てて書いた時刻（`session.lastUpdate`） |
| `chromium_local_storage` | `last_modified` | そのオリジンのLocal Storageへ最後に書き込んだ時刻（`META:`レコードの`last_modified`）。キーや値を書くたびに更新される |
| `chromium_local_storage` | `last_accessed` | そのオリジンのLocal Storageを最後に読み込んだ（開いた）時刻（`METAACCESS:`レコードの`last_accessed`）。1回のマップの読み込みにつき1回記録される |
| `chromium_service_workers` | `last_update_check_time` | Service Workerの更新を最後に確かめた時刻（`last_update_check_time`） |
| `chromium_service_workers` | `script_response_time` | ブラウザがService Workerのメインスクリプトを受け取った時刻（`script_response_time`）。古い記録には無い |
| `chromium_notifications` | `creation_time` | 通知を最初に表示するよう要求された時刻（`creation_time_millis`）。名前はミリ秒だが、値は1601年からのマイクロ秒 |
| `chromium_notifications` | `notification_time` | 通知に保存されたタイムスタンプ（`NotificationOptions.timestamp`）。サイトが指定でき、指定が無いときはChromiumが通知を作った時刻を入れる。通知を表示した時刻ではない |
| `chromium_notifications` | `show_trigger_time` | 通知を表示する予定の時刻（`show_trigger_timestamp`）。時刻を指定した通知だけが持つ |
| `chromium_site_characteristics` | `last_loaded` | そのサイト（ホストのMD5）が最後に読み込み済みの状態だった時刻（`last_loaded`） |
| `chromium_site_characteristics` | `updates_favicon_in_background_time` | サイトがバックグラウンドでファビコンを更新するのを最後に観察した時刻（`use_timestamp`）。0は未観察 |
| `chromium_site_characteristics` | `updates_title_in_background_time` | サイトがバックグラウンドでタイトルを更新するのを最後に観察した時刻（`use_timestamp`）。0は未観察 |
| `chromium_site_characteristics` | `uses_audio_in_background_time` | サイトがバックグラウンドで音声を出すのを最後に観察した時刻（`use_timestamp`）。0は未観察 |
| `chromium_site_characteristics` | `uses_notifications_in_background_time` | サイトがバックグラウンドで通知を使うのを最後に観察した時刻（`use_timestamp`）。この項目は廃止済みで、新しい版は書かない。0は未観察 |
| `chromium_shared_proto_db` | `download_start_time` | ダウンロードを最初に開始した時刻（DownloadDBの`start_time`）。-1は時刻なし |
| `chromium_shared_proto_db` | `download_end_time` | ダウンロードが完了状態になった時刻（DownloadDBの`end_time`）。-1は時刻なし |
| `chromium_shared_proto_db` | `entry_create_time` | ダウンロードサービス（バックグラウンドダウンロード）が記録を作った時刻（`create_time`） |
| `chromium_shared_proto_db` | `entry_completion_time` | ダウンロードサービスの記録が完了になった時刻（`completion_time`）。完了前は0で、時刻なし |
| `chromium_gcm_store` | `last_validated` | 登録（registration）またはInstance IDトークンを最後に検証した時刻。キーの値の`#`の後にある。`#`が無い古い形では無い |
| `chromium_gcm_store` | `expiration_time` | 受信した未確認メッセージの保持期限（`incoming-`レコードの`<persistent id>|<期限>`）。受信時刻に7日を足した値で、出来事の時刻ではない |
| `chromium_gcm_store` | `last_checkin_time` | GCMへ最後にチェックインした時刻（`last_checkin_time`キー） |
| `chromium_gcm_store` | `last_token_fetch_time` | Chromeがトークンを最後に取得した時刻（廃止された`last_token_fetch_time`キー）。新しい版は書かず、古いプロファイルにだけ残る |
| `chromium_sync_data` | `creation_time` | 同期エンティティをクライアントが作成した時刻（メタデータの`creation_time`） |
| `chromium_sync_data` | `modification_time` | 同期エンティティをクライアントが最後に変更した時刻（メタデータの`modification_time`） |
| `chromium_sync_data` | `last_updated_time` | その端末のデバイス情報を最後に更新した時刻（`DeviceInfoSpecifics.last_updated_timestamp`）。定期的に現在時刻へ更新され、ほかの項目が変わるたびにも更新される |
| `chromium_sync_data` | `session_start_time` | その端末で同期のセッションを始めた（サインインした、またはセッションの型を有効にした）時刻。M130より前に始めたセッションには無い |
| `chromium_sync_data` | `last_active_time` | そのタブを最後にアクティブにした時刻（セッションのタブの`last_active_time_unix_epoch_millis`） |
| `chromium_sync_data` | `date_created` | 検索エンジンの項目を作った時刻（検索エンジンの同期データの`date_created`） |
| `chromium_sync_data` | `last_modified` | 検索エンジンの項目を利用者が最後に変更した時刻（検索エンジンの同期データの`last_modified`） |
| `chromium_sync_data` | `first_install_time` | Webアプリを最初に導入した時刻（`WebApp.first_install_time`） |
| `chromium_sync_data` | `latest_install_time` | フルインストールの一部としてWebアプリを更新した時刻（`WebApp.latest_install_time`。例: ポリシーが既に入っているアプリを上書きしたとき） |
| `chromium_sync_data` | `last_launch_time` | Webアプリを最後に起動した時刻（`WebApp.last_launch_time`） |
| `chromium_sync_data` | `last_badging_time` | WebアプリがBadging APIを最後に使った時刻（`WebApp.last_badging_time`） |
| `chromium_sync_data` | `manifest_update_time` | Webアプリのマニフェストを更新した時刻（`WebApp.manifest_update_time`） |
| `chromium_sync_data` | `tab_group_creation_time` | 保存したタブグループ（またはそのタブ）の項目を作った時刻（`creation_time_windows_epoch_micros`） |
| `chromium_sync_data` | `tab_group_update_time` | 保存したタブグループ（またはそのタブ）の項目を最後に更新した時刻（`update_time_windows_epoch_micros`） |
| `chromium_sync_data` | `client_consent_time` | 利用者が同意した時刻（`client_consent_time_usec`）。クライアントが測った値で、オフライン中の同意があるので端末の時計の値 |
| `chromium_sync_data` | `event_time` | ユーザーイベントが起きた時刻（`event_time_usec`）。クライアントが測った値 |
| `chromium_storage_buckets` | `last_accessed` | バケットを最後に使った（開いた）時刻。使うたびに`use_count`も増える |
| `chromium_storage_buckets` | `last_modified` | バケットのデータを最後に変更した時刻。保存の仕組みを問わず、バケット全体の値 |
| `chromium_storage_buckets` | `expiration` | バケットの有効期限（Storage Buckets APIで指定した値）。出来事の時刻ではない。0は期限なしで、期限を過ぎたバケットは更新されない |
| `chromium_cache` | `creation_time` | キャッシュのエントリを作った時刻。blockfile形式だけが持ち、simple形式は持たない |
| `chromium_cache` | `last_used` | エントリを最後に使った時刻。blockfileはランキングノードの値、simpleは索引の値。0は時刻なし |
| `chromium_cache` | `no_longer_used_last_modified` | ランキングノードの2つ目の時刻。名前は最後に変更した時刻だが、現行のChromiumは`last_used`と同じ値を書く |
| `chromium_cache` | `request_time` | このキャッシュ応答を得た要求を出した時刻。キャッシュから返した応答では最後に再検証した時刻 |
| `chromium_cache` | `response_time` | 応答ヘッダーを受け取った時刻。キャッシュから返した応答では最後に再検証した時刻 |
| `chromium_cache` | `original_response_time` | 再検証を除いた、元の応答ヘッダーを受け取った時刻 |
| `chromium_code_cache` | `response_time` | コードを作ったときのスクリプトの応答の時刻（エントリの頭に書かれた値） |
| `chromium_code_cache` | `last_used` | エントリを最後に使った時刻（simple形式の索引の値）。版9の索引には無い |
| `chromium_cache_storage` | `response_time` | 保存した応答のヘッダーを受け取った時刻（`CacheResponse.response_time`） |
| `chromium_cache_storage` | `entry_time` | エントリ（Cacheへの書き込み）を作った時刻（`CacheMetadata.entry_time`） |
| `chromium_cache_storage` | `last_used` | エントリを最後に使った時刻（simple形式の索引の値）。版9の索引には無い |
| `firefox_cache` | `last_fetched` | エントリを最後に開いた（取得した）時刻。ファイルに書かれた値は古いことがある |
| `firefox_cache` | `last_modified` | エントリを最後に書き換えた時刻。HTTPの`Last-Modified`ではない |
| `firefox_cache` | `expiration_time` | キャッシュが有効と見なせる期限。出来事の時刻ではない。0xFFFFFFFFは期限なし |
| `firefox_cache` | `index_last_fetched` | `cache2/index`（と`index.log`）に記録された、エントリを最後に取得した時刻 |
| `firefox_indexeddb` | `last_vacuum_time` | データベースを作った時刻、またはFirefoxが最後にVACUUMした時刻。`database`表にFirefox自身が書く値で、SQLiteの保守の時刻ではない |
| `firefox_indexeddb` | `last_analyze_time` | `database`表の予約列（`last_analyze_time`）。Firefoxは値を書かず、0のままである |
| `firefox_local_storage` | `last_vacuum_time` | `database`表にFirefoxが書く時刻（`last_vacuum_time`）。データベースを新しく作ったときの時刻で、既存のデータベースのVACUUMでは更新されない |
| `firefox_local_storage` | `last_analyze_time` | `database`表の予約列（`last_analyze_time`）。Firefoxは値を書かず、0のままである |
| `ie_index_dat` | `primary_time` | レコードの主の時刻。ファイルの種類で意味が変わる: キャッシュは最後に使った時刻、履歴（全体・日ごと）は最後に訪れた時刻、週ごとの履歴は`index.dat`の作成時刻、Cookieは最後に使った時刻 |
| `ie_index_dat` | `secondary_time` | レコードの副の時刻。ファイルの種類で意味が変わる: キャッシュはサーバー上の更新時刻、履歴（全体）は最後に訪れた時刻、Cookieは更新時刻。日ごと・週ごとの履歴の副の時刻は現地時刻で、この時刻としては格納せず`local_secondary_time`列に入る |
| `ie_index_dat` | `expiration_time` | キャッシュ項目の有効期限（版4.7のレコードだけが持つ）。出来事の時刻ではない。0は未設定 |

### `default_fields`

`fields`省略時に返すコアカラム。`details`・`_partition`・大容量のJSON配列カラムは含めない
（`docs/mcp/02-query-contract.md`「フィールドの射影」）。

| Capability               | `default_fields`                                                                                                                                 |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| Memory系（`vol_*`）      | 本章「Memory系Capabilityのプロファイル」                                                                                                        |
| `event_timeline`         | `timestamp` `level` `channel` `event_id` `computer` `rule_title` `subject_user` `target_user` `src_ip` `src_host` `dst_ip` `dst_host` `target_resource` |
| `registry_entries`       | `timestamp` `time_kind` `category` `sub_category` `hive_type` `key_path` `value_name`                                                            |
| `amcache_file_entries`   | `timestamp` `time_kind` `is_associated` `full_path` `sha1` `product_name` `version` `is_os_component` |
| `amcache_driver_binaries` | `timestamp` `time_kind` `key_name` `driver_name` `driver_company` `driver_signed` `product` `driver_version` |
| `amcache_device_containers` | `key_last_write_timestamp` `key_name` `friendly_name` `manufacturer` `model_name` `primary_category` |
| `amcache_device_pnps`     | `key_last_write_timestamp` `description` `bus_reported_description` `manufacturer` `model` `enumerator` `container_id` `first_install_date` `install_date` |
| `amcache_driver_packages` | `timestamp` `time_kind` `key_name` `inf` `provider` `class` `version` `driver_in_box` |
| `wmi_subscriptions`      | `timestamp` `record_type` `namespace` `class_name` `filter_name` `filter_query` `consumer_name` `command_line_template` `script_text` `is_bound` |
| `ccm_recently_used_apps` | `timestamp` `path` `last_user_name` `launch_count` `original_file_name` `product_name` `company_name` `action`                                   |
| `prefetch_execution`     | `timestamp` `time_kind` `executable_name` `detected_full_path` `run_count` `size`                                                                            |
| `lnk_access`             | `timestamp` `time_kind` `action` `local_path` `target_id_path` `relative_path` `environment_variables` `arguments` `working_directory` `anomalies` `machine_id` `source_file` |
| `jumplist_access`        | `timestamp` `time_kind` `action` `app_id` `app_id_description` `entry_type` `entry_name` `local_path` `target_id_path` `arguments` `source_file`             |
| `shellbag_access`        | `timestamp` `time_kind` `named_path` `item_type` `mru_position` `source_file`                                                                    |
| `recycle_bin_entries`    | `timestamp` `action` `original_path` `size` `format` `sid` `content_name` `source_file`                                                           |
| `scheduled_tasks`        | `timestamp` `time_kind` `task_name` `enabled` `action_type` `command` `args` `com_class_id` `user` `registration_date` `registration_time_zone` `source_file` |
| `defender_log_entries`   | `timestamp` `time` `time_zone` `entry_type` `threat_name` `process` `path` `source_file` `line` |
| `powershell_history`     | `command` `user` `source_file` `line_number` `entry_start_line` |
| `rdp_cache_tiles`        | `source_file` `tile_index` `sheet` `sheet_cell` `single_color` |
| `rdp_cache_text`         | `text` `confidence_mean` `source_file` `sheet_index` `order` `left` `top` |
| `search_index_items` | `timestamp` `time_kind` `item_path` `name` `item_type` `size` `file_owner` `title` `target_url` `source_file` |
| `activity_timeline` | `timestamp` `time_kind` `record_type` `status` `activity_type_name` `app_display_name` `display_text` `content_uri` `activity_id` `source_file` |
| `cryptnet_url_cache` | `timestamp` `time_kind` `url` `content_size` `sha256` `content_kind` `profile` `source_file` |
| `remote_access_logs` | `timestamp` `time_kind` `tool` `event_type` `direction` `remote_id` `remote_address` `file` `time` `source_file` |
| `web_access_logs` | `timestamp` `log_type` `client_ip` `method` `host_header` `uri_stem` `uri_query` `status` `source_file` |
| `bits_jobs`              | `timestamp` `time_kind` `job_name` `state` `owner_sid` `url` `local_path` `notify_program` `notify_arguments` `record_origin` |
| `onedrive_items`         | `timestamp` `time_kind` `item_type` `account` `path` `name` `size` `file_status` `last_known_pin_state` `source_file` |
| `onedrive_deletions`     | `timestamp` `deletion_table` `name` `path` `process` `notification_time` `source_file` |
| `onedrive_logs`          | `timestamp` `code_file` `function` `params` `account` `source_file` |
| `recentfilecache_entries` | `path` `entry_index` `source_file`                                                                                                              |
| `office_vba_modules` | `source_file` `container_member` `module_name` `module_type` `code_chars` `code` |
| `windows_notifications` | `timestamp` `user` `app_id` `notification_type` `texts` `source_file` |
| `windows_notifications_removed` | `timestamp` `user` `app_id` `notification_type` `texts` `source_file` |
| `pca_entries` | `timestamp` `event_type` `path` `exit_code` `message` `source_file` `line` |
| `outlook_items` | `timestamp` `time_kind` `item_type` `folder_path` `sender_address` `to` `subject` `attachment_count` `source_file` `item_id` |
| `outlook_attachments` | `filename` `size` `sha256` `method` `source_file` `item_id` `attachment_index` |
| `binary_strings`          | `file` `string_count` `raw_size` `offset_space` `container`                                                                                     |
| `ual_client_access`      | `timestamp` `time_kind` `accesses` `address` `authenticated_user_name` `role_name` `total_accesses`                                           |
| `ual_role_access`        | `timestamp` `time_kind` `role_name`                                                                                                              |
| `ual_dns`                | `last_seen` `address` `host_name`                                                                                                                |
| `ual_virtual_machines`   | `timestamp` `time_kind` `action` `vm_guid` `serial_number`                                                                                       |
| `ual_system_identity`    | `timestamp` `time_kind` `system_dns_host_name` `system_domain_name` `os_build_number` `os_product_type` `os_current_time_zone`                  |
| `ual_chained_databases`  | `year` `file_name`                                                                                                                               |
| SRUM系（`srum_*`）       | `timestamp` `app_name` `app_id_type` `user_sid`と、テーブルカタログの`default_fields`（10.8節「既定射影」）。`srum_id_map`は`id_index` `id_type` `value`。`srum_other_records`は`table_name` `provider_name` `timestamp` `app_name` `user_sid`（`details`はJSONカラムのため既定射影に含めない） |
| ブラウザ系（`chromium_*`・`firefox_*`） | `browser` `profile`と、カタログの`default_fields`（10.11節「既定射影」） |
| `file_timeline`          | `timestamp` `time_kind` `action` `path` `path_source` `size` `is_dir`                                                                       |
| `mft_entries`            | `mft_entry` `sequence` `path` `path_source` `file_name` `extension` `size` `is_dir` `is_deleted` `created` `modified` `accessed` `mft_modified`  |
| `usn_journal`            | `timestamp` `action` `name` `path` `path_source` `update_reasons` `is_dir`                                                                       |
| `logfile_transactions`   | `timestamp` `timestamp_source` `action` `event` `anomaly` `lsn` `file_name` `path` `mft_entry` `sequence`                                       |
| `logfile_records`        | `lsn` `transaction_id` `redo_operation` `undo_operation` `attribute_type` `attribute_name` `mft_entry` `sequence` `file_name`                    |
| `ntfs_security_descriptors`          | `security_id` `owner_sid` `group_sid` `dacl_ace_count` `dacl_ace_types`                                                                          |
| `ntfs_security_aces`     | `security_id` `acl` `ace_index` `ace_type` `ace_flags` `access_rights` `sid`                                                                     |
| `event_log_coverage`     | `channel` `channel_from` `status` `record_count` `zero_chunk_count` `time_unknown_count` `time_min` `time_max` `computer_count` `record_id_comparable` `first_record_id` `last_record_id` `missing_record_id_count` `cross_computer_gap_count` `time_reversal_over_1s_count` `header_time_gap_count` `longest_interval_ms` `longest_interval_start` `longest_interval_end` `source_file` |
| `volume_info`            | `file_system` `cluster_size` `total_sectors` `volume_serial`                                                                                     |

選定にあたっての規約を次に示す。

- **そのCapabilityを引く目的そのものになるカラムは、容量が大きくても含める。** `wmi_subscriptions`の
  `filter_query` / `command_line_template` / `script_text`は「どのWQLで発火し何が実行されるか」であり、
  これを省くと必ず`fields`を指定した2回目の呼び出しが要る
- **同一実体の同定に使う二次情報は含めない。** `ccm_recently_used_apps`の`size` / `file_version` /
  `product_version` / `file_description`、`amcache_file_entries`の`long_path_hash`等
- **連結済みのカラムがある場合は連結後のみを含める。** `ccm_recently_used_apps`の`path`に対する
  `folder_path` / `file_name`
- **キープロパティの連結表記は含めない。** `wmi_subscriptions` / `ccm_recently_used_apps`の`instance_key`は
  一覧では冗長であり、`path`や`filter_name`が実質的な識別子として読める

`registry_entries`の値データ（`ValueData` / `ValueData2` / `ValueData3`）と、プラグインの時刻の元の文字列は`details`に格納されるため
（10.3節）、既定射影には現れない。値そのものを見るには`fields`へ`details`を明示指定する。
この非対称は10章のスキーマに由来し、本章では変更しない。ただし、プラグインの行がプログラム・ファイル・サービス等を名指す1項目は`main_name`として昇格してあり、`filterable`の列として`where`で引ける（10.3節「主な名前」、ADR-0250）。`main_name`は既定射影に入れない。古い解析のストアはこの列を持たず、指定すると`E_QUERY_STORE_OUTDATED`になる（`docs/mcp/03-error-model.md`）。`W_QUERY_FIELDS_OMITTED`
（`docs/mcp/03-error-model.md`）がこの省略を呼び出し側へ明示する。

### `summarizable_fields`

`summarize_records`の`group_by` / `where`に指定できるカラム。`fields`の部分集合であり、
事実上ほぼ全レコードで異なる値を取るカラム（`timestamp`・識別子・オフセット等）と
JSONカラムを除外する（`docs/mcp/07-tool-catalog.md`）。

| Capability               | `summarizable_fields`                                                                                                                                  |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Memory系（`vol_*`）      | 本章「Memory系Capabilityのプロファイル」                                                                                                              |
| `event_timeline`         | `level` `channel` `event_id` `computer` `rule_title` `subject_user` `target_user` `src_ip` `src_host` `dst_ip` `dst_host` `target_resource`              |
| `registry_entries`       | `time_kind` `category` `sub_category` `hive_type` `hive_path` `key_path` `value_name` `value_type` `is_deleted` `batch` `main_name`                                                                  |
| `amcache_file_entries`   | `time_kind` `is_associated` `application_name` `binary_type` `product_name` `version` `is_os_component` |
| `amcache_driver_binaries` | `time_kind` `driver_company` `driver_signed` `driver_in_box` `driver_type` `product` |
| `amcache_device_containers` | `manufacturer` `model_name` `primary_category` `discovery_method` `is_connected` |
| `amcache_device_pnps`     | `class` `enumerator` `manufacturer` `model` `provider` `service` `driver_name` |
| `amcache_driver_packages` | `time_kind` `class` `provider` `driver_in_box` `is_active` |
| `wmi_subscriptions`      | `record_type` `namespace` `class_name` `consumer_name` `creator_sid` `is_bound` `key_status`                                                           |
| `ccm_recently_used_apps` | `folder_path` `file_name` `original_file_name` `last_user_name` `product_name` `company_name` `file_description`                                       |
| `prefetch_execution`     | `time_kind` `executable_name` `detected_full_path`                                                                                                                 |
| `lnk_access`             | `time_kind` `local_path` `working_directory` `volume_serial` `volume_label` `machine_id` `mac_addr` `show_window`                                                  |
| `jumplist_access`        | `time_kind` `app_id` `app_id_description` `entry_type` `pin_status` `machine_id` `mac_addr` `destlist_hostname` `destlist_mac_addr` `volume_serial` `volume_label` |
| `shellbag_access`        | `source_file` `time_kind` `item_type` `name` `guid_name` `guid_name_source` `mru_position`                                                             |
| `recycle_bin_entries`    | `source_file` `sid` `format`                                                                                                                           |
| `scheduled_tasks`        | `action_type` `user` `logon_type` `run_level` `author` `task_name` |
| `defender_log_entries`   | `entry_type` `log` `threat_name` `process` `path` `source_file` |
| `powershell_history`     | `user` `shell_host` `source_file` `command` |
| `rdp_cache_tiles`        | `user` `source_file` `sheet` `single_color` |
| `rdp_cache_text`         | `source_file` `order` `language` |
| `search_index_items` | `item_type` `kind` `store` `file_owner` `comp_name` `source_file` |
| `activity_timeline` | `record_type` `status` `activity_id` `parent_activity_id` `activity_type_name` `app` `platform_device_id` `source_file` |
| `cryptnet_url_cache` | `host` `profile` `object_type` `content_kind` `sha256` `source_file` |
| `remote_access_logs` | `tool` `event_type` `direction` `remote_id` `remote_name` `remote_address` `authentication` `source_file` |
| `web_access_logs` | `log_type` `client_ip` `method` `uri_stem` `status` `user_agent` `user` `source_file` |
| `bits_jobs`              | `time_kind` `job_name` `job_type` `state` `owner_sid` `record_origin` `source_file` |
| `onedrive_items`         | `time_kind` `item_type` `account` `file_status` `last_known_pin_state` `source_file` |
| `onedrive_deletions`     | `deletion_table` `account` `process` `source_file` |
| `onedrive_logs`          | `code_file` `function` `log_type` `account` `key_state` `source_file` |
| `recentfilecache_entries` | `source_file` `path`                                                                                                                                  |
| `office_vba_modules` | `source_file` `module_name` `module_type` |
| `windows_notifications` | `user` `app_id` `notification_type` `handler_type` `source_file` |
| `windows_notifications_removed` | `user` `app_id` `notification_type` `handler_type` `source_file` |
| `pca_entries` | `event_type` `log` `path` `path_user` `exit_code` `source_file` |
| `outlook_items` | `item_type` `message_class` `folder_path` `sender_address` `source_file` |
| `outlook_attachments` | `extension` `mime_type` `sha256` `filename` `source_file` |
| `binary_strings`          | `file`                                                                                                                                                |
| `ual_client_access`      | `source_file` `time_kind` `year` `role_name` `tenant_id` `address` `authenticated_user_name` `client_name`                                             |
| `ual_role_access`        | `source_file` `time_kind` `role_name`                                                                                                                  |
| `ual_dns`                | `source_file` `address` `host_name`                                                                                                                    |
| `ual_virtual_machines`   | `source_file` `time_kind` `vm_guid` `serial_number`                                                                                                    |
| `ual_system_identity`    | `source_file` `time_kind` `system_dns_host_name` `system_domain_name` `os_build_number` `os_product_type` `os_current_time_zone`                       |
| `ual_chained_databases`  | `source_file` `year`                                                                                                                                   |
| SRUM系（`srum_*`）       | `source_file` `app_name` `app_id_type` `user_sid`（パターンBではさらに`time_kind`）。`srum_id_map`は`source_file` `id_type`。`srum_other_records`は`source_file` `table_name` `provider_name` `app_name` `user_sid`。`l2_profile_ssid`を持つ`srum_network_usage`・`srum_network_connectivity`はさらに`l2_profile_ssid` |
| ブラウザ系（`chromium_*`・`firefox_*`） | `browser` `profile` `source_file`（パターンBではさらに`time_kind`）と、カタログの`summarizable_fields`（10.11節「集約軸」） |
| `file_timeline`          | `time_kind` `action` `path_source` `is_dir`                                                                                                       |
| `mft_entries`            | `extension` `path_source` `is_dir` `is_deleted` `is_ads` `has_ads` `timestomped` `security_id` `name_type`                                             |
| `usn_journal`            | `action` `extension` `path_source` `update_reasons` `file_attributes` `is_dir`                                                                         |
| `logfile_transactions`   | `action` `event` `anomaly` `timestamp_source` `path_source` `mft_entry_source` `sequence_source` `is_dir` `stream_name` `reparse_tag`                 |
| `logfile_records`        | `record_type` `redo_operation` `undo_operation` `attribute_type` `attribute_name` `mft_entry_source` `sequence_source`                                 |
| `ntfs_security_descriptors`          | `owner_sid` `group_sid` `control_flags` `dacl_ace_types` `sacl_ace_types`                                                                              |
| `ntfs_security_aces`     | `acl` `ace_type` `ace_flags` `access_rights` `sid`                                                                                                     |
| `event_log_coverage`     | `channel` `status` |
| `volume_info`            | `file_system` `cluster_size`                                                                                                                           |

パターンBのCapabilityの件数（`COUNT(*)`）は子の行、つまり時刻を数え、子の無い親は1件と数える（`docs/mcp/02-query-contract.md`「パターンBの読み取り」）。`time_kind`を持つパターンBでは1つの記録がその時刻の数だけ数えられる（`srum_vfu`の1記録は最大3件、`vol_windows_processes`の終了したプロセスは2件）。記録の数を数えるときは`time_kind`を1つに絞り、時刻の無い行も含めるなら`time_kind`の`is_null`を加える（`docs/design/10-normalized-schema.md`「パターンB」、ADR-0073・ADR-0082）。

### `sources[]`（`coverage`とソース単位の絞り込み）

`coverage`はRunnerの正規化範囲そのものであり、Runnerを追加・切り替えたときに同時に更新する。
値域は`docs/mcp/02-query-contract.md`「`list_capabilities`の結果契約」を正本とする。

現在はどのソースも絞り込まず、Capability単位の集合を用いる。

`defender_log_entries`が`class_scoped`なのは、JunteiがMPLog・MPDetectionのうち知っている種類の項目だけを行にするためである。行が無いことは、ログに記録が無いことを示さない（`docs/design/10-normalized-schema.md` 10.13節）。

`remote_access_logs`が`class_scoped`なのは、Junteiがログのうち接続・認証・ファイル転送等の知っている出来事と、ScreenConnectの`user.config`の2つの設定だけを行にするためである（`docs/design/10-normalized-schema.md` 10.22節）。

`binary_strings`を`class_scoped`とするのは、行が指すTSVの文字列について、抽出する符号化（`ascii`と`utf16le-ascii`）と最短の長さ（4文字）をRunnerが固定し、設定では広げられないためである（`docs/design/10-normalized-schema.md` 10.10節）。他の符号化の文字列が無いことは、そこに文字列が無かったことを意味しない。

**`coverage`に既定値を持たせない。** `(Capability, source)`の組は`config/config.yaml`が割り当てた
全組を明示宣言し、宣言の無い組に対して`source_coverage()`は`KeyError`を送出する。Memory系の組は
プラグインカタログの`coverage`（必須）が宣言する（本章「Memory系Capabilityのプロファイル」）。

| Capability               | source                                                  | `coverage`           | `summarizable_fields`の絞り込み                      |
| ------------------------ | ------------------------------------------------------- | -------------------- | ---------------------------------------------------- |
| Memory系（`vol_*`）      | `...memory.volatility.VolatilityRunner`                 | カタログの`coverage` | 絞り込みなし                                         |
| `event_timeline`         | `...evtx.hayabusa.HayabusaRunner`                       | `detection_filtered` | 絞り込みなし                                         |
| `event_timeline`         | `...evtx.evtx_dump.EvtxDumpRunner`                      | `full`               | 絞り込みなし                                         |
| `registry_entries`       | `...registry.recmd.RECmdRunner`                         | `config_scoped`      | 絞り込みなし                                         |
| `amcache_file_entries`・`amcache_driver_binaries`・`amcache_driver_packages` | `...registry.amcache_parser.AmcacheParserChildTableRunner`        | `full`               | 絞り込みなし                                         |
| `amcache_device_containers`・`amcache_device_pnps` | `...registry.amcache_parser.AmcacheParserRunner`        | `full`               | 絞り込みなし                                         |
| `prefetch_execution`     | `...prefetch.scca.SccaPrefetchRunner`                   | `full`               | 絞り込みなし                                         |
| `lnk_access`             | `...lnk.lecmd.LECmdRunner`                              | `full`               | 絞り込みなし                                         |
| `jumplist_access`        | `...jumplist.jlecmd.JLECmdRunner`                       | `full`               | 絞り込みなし                                         |
| `shellbag_access`        | `...registry.shellbags.ShellBagRunner`                  | `full`               | 絞り込みなし                                         |
| `recycle_bin_entries`    | `...recycle_bin.recycle_bin.RecycleBinRunner`           | `full`               | 絞り込みなし                                         |
| `scheduled_tasks`        | `...juntei.juntei.ScheduledTasksRunner`                 | `full`               | 絞り込みなし                                         |
| `defender_log_entries`   | `...juntei.juntei.DefenderLogsRunner`                   | `class_scoped`       | 絞り込みなし                                         |
| `powershell_history`     | `...juntei.juntei.PowerShellHistoryRunner`              | `full`               | 絞り込みなし                                         |
| `rdp_cache_tiles`        | `...juntei.rdp_cache.RdpCacheTilesRunner`               | `full`               | 絞り込みなし                                         |
| `rdp_cache_text`         | `...juntei.rdp_ocr.RdpCacheTextRunner`                  | `full`               | 絞り込みなし                                         |
| `search_index_items` | `...juntei.juntei.SearchIndexRunner` | `full` | 絞り込みなし |
| `activity_timeline` | `...juntei.juntei.ActivityTimelineRunner` | `full` | 絞り込みなし |
| `cryptnet_url_cache` | `...juntei.juntei.CryptnetUrlCacheRunner` | `full` | 絞り込みなし |
| `remote_access_logs` | `...juntei.remote_access.RemoteAccessLogsRunner` | `class_scoped` | 絞り込みなし |
| `web_access_logs` | `...juntei.juntei.WebAccessLogsRunner` | `full` | 絞り込みなし |
| `bits_jobs`              | `...bits.bits.BitsJobsRunner`                           | `full`               | 絞り込みなし                                         |
| `onedrive_items`         | `...onedrive.sync.OneDriveItemsRunner`                  | `full`               | 絞り込みなし                                         |
| `onedrive_deletions`     | `...onedrive.sync.OneDriveDeletionsRunner`              | `full`               | 絞り込みなし                                         |
| `onedrive_logs`          | `...onedrive.logs.OneDriveLogsRunner`                   | `full`               | 絞り込みなし                                         |
| `recentfilecache_entries` | `...appcompat.recentfilecache.RecentFileCacheRunner`   | `full`               | 絞り込みなし                                         |
| `office_vba_modules` | `...office.vba.OfficeVbaRunner` | `class_scoped` | ソースの形で残るVBAだけ。p-codeだけのマクロとXLMは入らない（10.18節） |
| `windows_notifications` | `...notifications.wpn.WindowsNotificationsRunner` | `class_scoped` | データベースに残る通知だけ。消えた通知は入らない（10.20節） |
| `windows_notifications_removed` | `...notifications.wpn.WindowsRemovedNotificationsRunner` | `class_scoped` | -walの適用で無くなる通知。チェックポイントの後は本体にも残らない（10.20節） |
| `pca_entries` | `...juntei.juntei.PcaRunner` | `class_scoped` | PCAが記録した起動と事象だけ。行が無くても実行されていないことは示さない（10.21節） |
| `outlook_items` | `...juntei.outlook.OutlookItemsRunner` | `class_scoped` | 読めたストアに残る項目だけ。行が無くても送受信していないことは示さない（10.23節） |
| `outlook_attachments` | `...juntei.outlook.OutlookAttachmentsRunner` | `class_scoped` | 読めたストアに残る添付だけ（10.23節） |
| `binary_strings`          | `...strings.pstrings.PstringsRunner`                   | `class_scoped`       | 絞り込みなし                                         |
| SRUM系（`srum_*`）       | `...srum.srum.SrumRunner`・`...srum.srum.SrumChildTableRunner`（10.8節の分担） | `full` | 絞り込みなし                                 |
| ブラウザ系（`chromium_*`・`firefox_*`） | `...browser.browser.BrowserRunner`・`...browser.browser.BrowserChildTableRunner`（10.11節の分担） | `full` | 絞り込みなし |
| `ual_dns`・`ual_chained_databases` | `...ual.ual.UalRunner`                       | `full`               | 絞り込みなし                                         |
| UAL系（上記以外の`ual_*`） | `...ual.ual.UalChildTableRunner`                     | `full`               | 絞り込みなし                                         |
| `mft_entries`            | `...disk.mftecmd.MFTECmdRunner`                         | `full`               | 絞り込みなし                                         |
| `file_timeline`          | `...disk.mftecmd.MFTECmdRunner`                         | `full`               | 絞り込みなし                                         |
| `file_timeline`          | `...disk.bodyfile_timeline.BodyfileTimelineRunner`      | `full`               | 絞り込みなし                                         |
| `usn_journal`            | `...disk.usn_journal.UsnJournalRunner`                  | `full`               | 絞り込みなし                                         |
| `usn_journal`            | `...disk.ntfs_logfile.runners.LogFileUsnRunner`              | `class_scoped`       | 絞り込みなし                                         |
| `logfile_records`        | `...disk.ntfs_logfile.runners.LogFileRecordsRunner`          | `full`               | 絞り込みなし                                         |
| `logfile_transactions`   | `...disk.ntfs_logfile.runners.LogFileEventsRunner`           | `detection_filtered` | 絞り込みなし                                         |
| `ntfs_security_descriptors`          | `...disk.sds.SdsDescriptorRunner`                         | `full`               | 絞り込みなし                                         |
| `ntfs_security_aces`     | `...disk.sds.SdsAceRunner`                              | `full`               | 絞り込みなし                                         |
| `event_log_coverage`     | `...evtx.log_coverage.EvtxLogCoverageRunner`            | `full`               | 絞り込みなし                                         |
| `volume_info`            | `...disk.boot_sector.VolumeInfoRunner`                  | `full`               | 絞り込みなし                                         |
| `wmi_subscriptions`      | `...wmi.dissect_cim.DissectCimRunner`                   | `class_scoped`       | 絞り込みなし                                         |
| `ccm_recently_used_apps` | `...wmi.ccm_rua.CcmRecentlyUsedAppsRunner`              | `full`               | 絞り込みなし                                         |

既定値を`full`に置かないのは、**`full`が呼び出し側の結論を最も強く左右する値**だからである。
`full`は「入力が持っていたものはすべてここにある」を意味し、そこから「無いものは起きていない」が導かれる。
検知フィルタ型・設定スコープ型のRunnerを追加して宣言を忘れた場合、既定値があると
その主張が自動的に付与され、実行時には何の兆候も出ない。答えないことは回復できるが、
誤った`full`は回復できない。

`vol_windows_malware_malfind`が`detection_filtered`なのは、Malfindが注入痕跡のヒューリスティクスに一致した領域を
報告するツールであり、全メモリ領域を列挙しないためである。ここでの不在は「一致しなかった」であって
「存在しなかった」ではない。

`wmi_subscriptions`が`class_scoped`なのは、実行を伴う2つのconsumerクラスと`__EventFilter`・
`__FilterToConsumerBinding`のみを取り込み対象とするためである（10章）。`NTEventLogEventConsumer`への
bindingは対象外であって欠落ではなく、この範囲は設定では広げられない。`config_scoped`と分けるのは、
調査者が設定を変えれば範囲が広がるかどうかという、対処の可否が異なるためである。

### Memory系Capabilityのプロファイル

Memory系Capability（`vol_*`）は数十あり、列はプラグインカタログ（`docs/design/10-normalized-schema.md` 10.1節）から
機械的に決まる。プロファイルもCapabilityごとに手で宣言せず、カタログと列の型から次の規則で導く。
`query_profile.py`は規則を実装し、Capabilityごとの値を持たない。

| スロット              | 規則                                                                                                                                          |
| --------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `time_field`          | `datetime`の列が1つならその列とその`*_unix_ms`。2つ以上（パターンB）なら子の`timestamp` / `timestamp_unix_ms`。無ければ`—`。`time_alternative`は常に`—`     |
| `default_fields`      | `source_plugin`と、変換した列のすべて（列の順）。`*_unix_ms`・`details`・`row_index`・`tree_depth`・`parent_row_index`は含めない。パターンBでは`datetime`の列の代わりに先頭へ`timestamp`・`time_kind`を置く |
| `summarizable_fields` | `source_plugin`と、変換した列のうち型クラスが`text`・`boolean`・`integer`のもの（`*_unix_ms`と、`summarize_records`の結果の項目と同じ名前（`count`・`first_seen`・`last_seen`・`by_source`）の列を除く）。パターンBではさらに`time_kind`  |
| `coverage`            | カタログの`coverage`。ソースは`VolatilityRunner`の1つだけで、絞り込みは無い                                                                   |
| `evidence_derived`    | 変換した列に型クラス`text`のものが1つでもあれば`true`                                                                                         |

`fields`・`field_types`・`order_key`・`filterable`は他のCapabilityと同じ導出規則による。`field_types`の
`timestamp`・`boolean`・`address`は、`schema.py`がカタログから導く`TIMESTAMP_TEXT_COLUMNS`・`BOOLEAN_COLUMNS`・`HEX_COLUMNS`
（`datetime`列とその`*_unix_ms`、`bool`列、`Hex`・`Bin`列）で決まる。

- **`default_fields`は列を絞らない。** Volatilityのプラグインは列が少なく（参照イメージで試した12プラグインは
  3〜13列）、どの列も観測そのものである。どれを省くかを選ぶ規則が無いまま省けば、プラグインごとの判断を
  手で持つことになる。`details`は欠けた値の種類だけを持つため既定では返さない
- **`Hex`由来の列は型クラス`address`とする。** TEXT（`0x`と16桁ゼロ埋め）に格納するが、アドレス・オフセット・ハンドル値であり、自由文字列ではない。型クラスを分けることで、`where`の値の正規化と大小比較（本章「演算子の語彙」）が導出規則に乗り、`summarizable_fields`（ほぼ全行で値が異なり集約の軸にならない）と`evidence_derived`（証拠由来の自由文字列ではない）からも型クラスだけで外れる。名前はカタログと列の型から導け、`schema.py`が`HEX_COLUMNS`として集合で持つ
- **`summarizable_fields`は整数の列を含め、アドレスの列は含めない。** PID・ポート番号・セッションIDの列ごとの件数は調べる軸になる（malfindの行をPIDで、通信をポートで数える）。どの整数の列が軸になるかは型から導けないが、軸にならない列で集約してもグループの数の上限（`E_QUERY_TOO_MANY_GROUPS`、ADR-0026）で止まり、応答は大きくならない。アドレス・オフセット・ハンドル値の列は型クラス`address`で、ほぼ全行で値が違い軸にならないので含めない。時刻の`*_unix_ms`も含めない。`summarize_records`の結果は軸の値と集計の値（`count`・`first_seen`・`last_seen`・`by_source`）を同じ階層に置くため、同じ名前の列（`vol_windows_registry_userassist`の`count`等）は軸にすると値が集計の値で隠れるので含めない（ADR-0180）
- **時刻が複数あればすべてタイムラインに出る。** プロセスの`create_time`と`exit_time`のように`datetime`の列が
  2つ以上あるCapabilityはパターンBであり（`docs/design/10-normalized-schema.md` 10.1節「時刻を2つ以上持つCapability」）、
  どの時刻にも`from` / `to`と時刻順が効く。どの時刻かは`time_kind`で分かる

### MemProcFS系Capabilityのプロファイル

MemProcFS系Capability（`mpfs_*`。`docs/design/10-normalized-schema.md` 10.12節）のプロファイルも、カタログと列の型から規則で導き、Capabilityごとに手で宣言しない。規則は本章「Memory系Capabilityのプロファイル」と同じで、次だけが違う。

- `default_fields`・`summarizable_fields`に`source_plugin`は無い。`tree_depth`・`parent_row_index`も持たない（MemProcFSのCSVは木を持たない）
- `coverage`はカタログの`coverage`で、ソースは`MemProcFSRunner`の1つだけである
- 列の型クラスはカタログが宣言した型（`text`・`integer`・`hex_integer`・`address`・`datetime`・`boolean`。`hex_integer`は`integer`と同じ型クラス）による
- `query_by_intent`のタグ（`capability_tags`）は付けない。Volatility系の同じ対象と行が重なり、intentの結果を倍にするためである。MemProcFS系は`query_records`で読む

### `evidence_derived`

| Capability             | `evidence_derived` | 代表的な証拠由来カラム                                                |
| ---------------------- | ------------------ | --------------------------------------------------------------------- |
| `ntfs_security_descriptors`        | `false`            | canonicalカラムはSIDとACEの構造化値のみ                               |
| `ntfs_security_aces`   | `false`            | 同上。条件式等のバイト列は`details`にのみ置く                         |
| `volume_info`          | `false`            | canonicalカラムはボリュームジオメトリのみ                             |
| 上記以外の全Capability | `true`             | パス・コマンドライン・WQL・スクリプト本文・ファイル名・PEメタデータ等 |

`false`のCapabilityでも`details`を明示射影した場合は証拠由来として扱う（本章「導出規則」）。
このスロットが何を義務づけるか（レスポンス単位のマーキング、説明文の規約）は
`docs/mcp/01-api-overview.md`および`docs/mcp/06-evidence-access.md`を正本とする。
カラム単位のマーキングは`docs/mcp/05-open-issues.md`の検討課題として残る。

## 新規Capability追加時の手順

`docs/design/05-configuration.md`「Runner・Capabilityの追加/切り替え手順」の
「`list_capabilities`の`fields` / `default_fields`定義」は、本章のプロファイル宣言を指す。

1. `Capability` enumへ値を追加する
2. `normalized.sqlite`のスキーマを10章へ定義する
3. Runnerクラスを実装し、`config/config.yaml`へエントリを追加する
4. **当該Capabilityの宣言（`CapabilitySpec`）を1つ書く**（`docs/design/08-runner-contract.md`「Capability追加時の
   読み取り側実装ポイント」）。時刻軸（`time_field`・`time_alternative`）・`default_fields`・`summarizable_fields`・
   `evidence_derived`と、`field_types`の導出に要る型の補足をここに書く。`query_profile.py`の表へ個別に登録しない
5. **`atoami/mcp/query_profile.py`の`SOURCE_COVERAGE`へ、割り当てたRunnerごとに1行を追加する**（省略できない）
6. **本章の対応する表へ同じ値と、その選定理由を追加する**。パターンBのCapabilityは、`time_kind`の値ごとの意味も宣言する（本章「`time_kinds`」）
7. `config/mcp.yaml`の`capability_tags`へタグを追加する（intent解決の対象とする場合）

MCPのツール定義（ツール名・入力スキーマ）は変更しない。`query_records`はCapability名を引数に取るため、
新規Capabilityはツールを増やさずに到達できる。

4のCapabilityの宣言は`default_fields`・`summarizable_fields`を必須とし、欠けた宣言は読み込みで失敗する。空のプロファイルへ縮退させないのは、
「既定射影も集約軸も持たないCapability」が呼び出し側からは「何も記録が無いCapability」と
区別できないためである。5を省いた場合は`source_coverage()`が`KeyError`を送出する。
6を省いた場合は14.8節CQP-010が失敗する。

## 検証

検証観点は`docs/design/14-quality-and-ops.md` 14.8節を正本とする。本章の宣言が満たすべき不変条件は次のとおり。

- 全Capabilityを列挙するスロット（`time_field`・`default_fields`・`summarizable_fields`・
  `field_types`・`order_key`・`filterable`）のキー集合が`Capability` enumの値集合と一致する
- `field_types`・`filterable`のキー集合が、当該Capabilityの`fields`と過不足なく一致する
- `order_key`が全Capabilityで`_host_id` / `_artifact_id` / `_source`で始まり、`records.id`
  （パターンBでは`r.id`）を末尾に持つ
- 同じ`id`を持つ行を複数ストアに置いても、`order_key`の射影が重複しない
- `SOURCE_COVERAGE`が`config/config.yaml`の`(Capability, Runner)`組を漏れなく宣言し、
  宣言の無い組で`source_coverage()`が`KeyError`を送出する
- 既定行を持つスロット（`evidence_derived`）の明示行が、実在のCapabilityを指す
- `default_fields`・`summarizable_fields`・ソース単位の絞り込みが、いずれも当該Capabilityの`fields`の部分集合である
- `default_fields`に`details`・`_partition`・JSON配列カラムが含まれない
- `summarizable_fields`に`json`型クラスのカラムが含まれない
- `time_field`が`—`でないCapabilityでは、宣言されたカラムが当該Capabilityの`fields`に存在する
- 本章の全表が`atoami/mcp/query_profile.py`の宣言と一致する
- パターンBのすべてのCapabilityが`time_kinds`を持ち、意味を宣言したものの組が各Runnerの`time_kind`の集合と一致し、本章「`time_kinds`」の表が宣言から生成した表と一致する（CQP-019）
- 宣言の無いCapabilityに対して`query_profile()`が`KeyError`を送出する（空のプロファイルを返さない）
