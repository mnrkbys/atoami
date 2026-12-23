# 02. Query Contract

## 目的

本章は正規化レコード取得系ツール（`query_records` / `query_by_intent`）と発見系ツールの意味論を定義する。
ツール名・入力スキーマの列挙は`docs/mcp/07-tool-catalog.md`を正本とし、本章は各パラメータが何を意味するかを定める。

Capabilityごとの読み取り側メタデータ（利用可能フィールド、既定射影、集約軸、時刻軸、網羅特性、
フィルタが受理するフィールド/演算子の組）は`docs/mcp/08-capability-query-profile.md`を正本とする。
本章はそのプロファイルを**どう使うか**を定め、Capability個別の値は持たない。

## 共通契約

- フィルタ評価はAND結合
- 同一フィールドの複数値指定はOR結合
- 大文字小文字は区別しない（文字列比較）
- 未知のパラメータ名は`E_QUERY_INVALID_PARAM`で拒否する
- 時刻はすべてUTCで扱い、ISO 8601形式で受け渡す

## ケーススコープ規約

- **ケース内のデータを返すツールは`case_id`を必須とする。** ツールごとの必須／任意／不可は`docs/mcp/07-tool-catalog.md`「ツール契約マトリクス」を正本とする
- 必須のツールは`case_id`を入力スキーマの`required`に含める。欠落はサーバの共通層が生成するプロトコルエラーとなり、サーバのハンドラへは届かない（`docs/mcp/03-error-model.md`「どちらになるかを決める境界」）
- 指定`case_id`が存在しない場合は`E_QUERY_CASE_NOT_FOUND`。**存在しないことはスキーマに書けないため、これはツールエラーである**
- `case_id`を取らないツール（`list_cases` / `list_intents`）へ指定した場合は、未知のパラメータとして`E_QUERY_INVALID_PARAM`
- ケース境界を跨ぐ取得は受け付けない。サーバは全ケース横断で起動するため、この制約がケース間の混入を防ぐ唯一の仕組みとなる

「すべてのツールで必須」ではなく「ケース内のデータを返すツールで必須」とするのは、`list_cases`が
ケースを発見するためのツールであり、`list_intents`が設定由来のintent定義を返すためである。いずれも
ケース内のデータを返さないため、必須にすると呼び出せないか、無意味な値を要求することになる。
ケース境界の担保はこの定式化でも失われない。

## コンテキスト予算

ツール結果はモデルのコンテキストへ直接載る。RESTクライアントであれば1000件取得してプログラムで処理できたが、
MCPではそのままトークン消費になる。次を契約とする。

### 件数の上限

- `limit`は既定20、上限100
- 上限を超える指定は`E_QUERY_INVALID_PARAM`
- `docs/design/11-entrypoints.md`のCLI/API契約（既定100・上限1000）とは意図的に異なる値とする

### フィールドの射影

- `fields`（文字列配列）で返すカラムを明示指定する
- 省略時はCapabilityごとに定義された`default_fields`（コアカラム）を返す。値の正本は`docs/mcp/08-capability-query-profile.md`。ただしパターンBのCapabilityでは`default_fields`が含まない`timestamp`・`time_kind`を、パターンAのCapabilityでは含まない行を識別する列を、後ろに加えて返す（下記と本章「行を識別する列」「パターンBの読み取り」）
- **`details`列は`default_fields`に含めない。** JSONを内包し容量が大きいため、必要時に`fields`で明示指定する
- **`prefetch_execution`の`files_loaded`列も`default_fields`に含めない。** 同じ理由による。明示指定した場合の絞り込みは本章「`prefetch_execution`の`files_loaded`射影」で定める
- 指定可能なカラム名は、`capability`を指定した`list_capabilities`の`fields[]`で取得する
- `_host_id`・`_artifact_id`・`_source`は列であり、`fields`に挙げられる（`applied_fields`にも現れる。`docs/mcp/08-capability-query-profile.md`「`fields`」）。列でないサーバの項目`_ref`も、`fields`に挙げてもエラーにせず、何も変えない（`applied_fields`には現れない）。`_ref`だけを挙げた場合、`applied_fields`はサーバが加える列（パターンBのCapabilityでは`timestamp`・`time_kind`、パターンAのCapabilityでは行を識別する列）だけになる。`where`に`_ref`は指定できない
- 未知のカラム名を指定した場合は`E_QUERY_FIELD_UNKNOWN`とし、`details.available_fields`に有効な一覧を、`details.suggested_fields`に指定した名前に近い候補（`docs/mcp/03-error-model.md`）を含めて呼び出し側が自己修正できるようにする
- **省略時の既定列のうち、ストアに無い列は、そのストアの行に含めない。** 列を既定射影に足しても、列を指定しない`query_records`・`query_by_intent`は、古い版で解析したストアをこれまでどおり読める（値が無いことを示す`null`とは区別し、キー自体を返さない。下の`applied_fields`と行のキーの規則の例外である）。`fields`・`where`・`group_by`で指定した列がストアに無ければ`E_QUERY_STORE_OUTDATED`とする（`docs/mcp/03-error-model.md`、ADR-0268）
- 結果には、射影した`fields`を`applied_fields`として含める。`applied_fields`は結果全体で1つで、参加するストアの新旧によらず同じ値である（古いストアの行が持たない既定列も載る）。省略された列があることを呼び出し側が認識できるようにするため
- パターンBのCapabilityでは、`fields`に`timestamp`・`time_kind`が無くても、この2つを加えて返す（本章「パターンBの読み取り」、ADR-0187）
- パターンAのCapabilityでは、`fields`に行を識別する列が無くても、その列を加えて返す（本章「行を識別する列」、ADR-0263）

`query_by_intent`は`fields`を受け付けない。異種Capabilityが混在し、共通のカラム指定が成立しないためである。

### 件数のみの取得

- `count_only: true`を指定した場合、`items[]`は空とし、総件数と内訳のみ返す
- 内訳は`_source`別、`registry_entries`では加えて`category`別とする
- 探索範囲の見積もりに用い、無用な本文取得を避けるための手段とする
- `page.next_cursor`に**先頭カーソル**を返す。件数が0でも返す。先頭カーソルは通常のカーソルと
  同じものを束縛し（本章「カーソルが束縛するもの」）、keyset位置だけを持たない。結果集合の先頭から読む
- 本文を同じ世代で読むには、先頭カーソルを`cursor`へ渡す。束縛した世代からストアが変化していれば
  `E_QUERY_STORE_CHANGED`となり、古い世代の件数に新しい世代の本文が続くことはない
- 参加ストアが実行中の操作の書き込みスコープと交差する間は数えず、`E_QUERY_STORE_BUSY`とする
  （本章「書き込みスコープとの交差」）。返した件数は常に単一世代の確定値である

```json
{
  "content_trust": "untrusted_evidence",
  "items": [],
  "count": 1842,
  "breakdown": {
    "by_source": {
      "atoami.runners.evtx.hayabusa.HayabusaRunner": 312,
      "atoami.runners.evtx.evtx_dump.EvtxDumpRunner": 1530
    },
    "by_category": null
  },
  "page": { "limit": 20, "next_cursor": "eyJ2IjoxLCJ..." },
  "warnings": []
}
```

`count_only`は`limit`・`fields`と同じく結果集合を変えないため、カーソルは束縛しない。応答の先頭カーソルは
`count_only`を外して本文を読むために渡す。`count_only: true`は先頭カーソルとも継続カーソルとも併用できず、
`E_QUERY_INVALID_PARAM`となる（本章「カーソルの種類と受理」）。数え直すにはカーソルなしで呼び直す。

### 値の長さ

行数だけでは応答の大きさが決まらない。イベント4104のスクリプトブロックを持つ`details`、Volatilityの行の16進のバイト列、ブラウザのストレージの値のように、1つの値が数万文字になりうるためである。そこで`query_records`・`query_by_intent`・`get_adhoc_result`は、返す各文字列を`value_offset`文字目から`max_value_chars`文字だけ返す（ADR-0192。`query_registry_adhoc`の規則（ADR-0191）にそろえる）。

- 対象は、行が返す文字列の値すべてである。列の値に加え、JSONの列（`details`・`files_loaded`等）の中にある文字列（オブジェクトの値、配列の要素。入れ子を含む）も切る。オブジェクトのキー、数値・真偽値・`null`は切らない。JSONとして解釈できずに文字列で返す値は、その文字列を切る。サーバが加える項目（`_host_id`・`_artifact_id`・`_source`・`_ref`・`_row`、`query_by_intent`の`capability`）は切らない
- 文字数はUnicodeのコードポイントで数える。`max_value_chars`は既定`mcp.query.default_value_chars`（1024）、上限`mcp.query.max_value_chars`（65,536）。`value_offset`は0以上で既定0。値の長さ以上なら空文字列を返す。範囲の外の指定（`max_value_chars`が1から上限の外、`value_offset`が負）は`E_QUERY_INVALID_PARAM`とし、`details`に`field`と、`max_value_chars`では上限を含める
- 切った値がある行は`_truncated`を持つ。切った値の場所をJSON Pointer（RFC 6901。行を根とし、`/details/ScriptBlockText`、`/files_loaded/3`のように書く。キーの`~`は`~0`、`/`は`~1`）で表すキーと、その値の元の文字数（整数）の対応である。返した部分が値の全体でない値（先頭を飛ばした値を含む）を載せる。切った値の無い行は`_truncated`を持たない。`query_by_intent`では`record`の中に置き、場所は`record`を根とする
- 1行でも`_truncated`を持てば、応答の`warnings`へ`W_QUERY_VALUE_TRUNCATED`を1回だけ含める
- 切った値は断片である。型と形式の約束（時刻はISO 8601、アドレスは`0x`の16進で、そのまま次の依頼へ渡せる等）は値の全体に対するものであり、`_truncated`に載る値（`value_offset`で先頭を飛ばした値を含む）には当てはまらない。比較や次のツールの引数に使う前に、全体を読む
- `where`・並べ替え・`count_only`・`summarize_records`は、保存された元の値に対して働く。切るのは返すときだけである
- 2つの引数は結果の集合を変えないため、カーソルに束縛しない（本章「カーソルが束縛するもの」）
- 値の全体は、そのページを同じ引数で取り直して読む。そのページを返した呼び出しの引数と`limit`をそのまま使い、`max_value_chars`・`value_offset`（と`fields`）だけを変える。そのページを返した呼び出しが`cursor`（`count_only`の先頭カーソルを含む）を渡していたなら、同じ`cursor`を渡す。これらは結果の集合も並びも変えないため、同じ行が同じ位置から返る（`get_adhoc_result`は同じ`_row`）。ただし、応答の大きさの上限があるため、取り直したページの終わりは元のページと同じとは限らない（本章「応答の大きさ」）。値を長く返せば先に終わりうる一方、切った値が無くなれば`_truncated`と警告が消えて後まで続くこともある。始まりと並びは同じであり、元のページの行で返らなかったものは、取り直した応答の`next_cursor`で読み進める。ストアがその間に変わっていれば、カーソルの規則どおり`E_QUERY_STORE_CHANGED`になる。`cursor`を渡さずに得たページの取り直しは、同じ世代であることを照合しないため、ストアが変われば同じ位置に別の行が返りうる。`query_records`で同じ世代を保つには、先に`count_only`で先頭カーソルを得て、それで最初のページを読む（本章「件数のみの取得」）。`query_by_intent`は`count_only`を持たないため、カーソルなしで得た最初のページの値を世代を保って読むには、`query_records`で最初からやり直す。一意キーの列が同じでも、ストアが変われば同じ行の値が変わりうるため、キーの一致は世代を保つことの代わりにならない。同じ世代と保証できない断片は、つながない。`get_adhoc_result`の結果は完了後に変わらないため、`cursor`の有無によらず同じ行が返る。行を一意に絞れる列があれば、`where`で1行に絞って読んでもよい（`query_records`の一意キーの列。`get_adhoc_result`では列の値がすべて同じ行がありうるため、ページの取り直しを使う）
- 1回で読めるかは、`_truncated`の各値の長さと`max_value_chars`の上限（設定による）から決まる。上限より長い値は`value_offset`を進めて分けて読む
- `query_by_intent`は`fields`を受け付けない。同じページを`max_value_chars`を上げて取り直すか、`query_records`で読む
- この規則は1つの値の長さを抑えるが、ページの大きさは抑えない。ページの大きさは本章「応答の大きさ」で抑える

**配列の要素の数（ADR-0205）。** 値の長さを抑えても、要素の多い配列は1行を大きくする（`prefetch_execution`の`files_loaded`は、`user_writable`で絞った後も457件・約88,000文字になった例がある。IR03、ブラウザのキャッシュのパス）。そこで3つのツールは、返す配列（配列の中の配列を除く）を`array_offset`番目の要素から`max_array_items`個だけ返す。

- 対象は、祖先に配列を持たない配列である。配列の列（`files_loaded`・`directories`）と、JSONの列（`details`等）の中の配列（オブジェクトの中の配列を含む）を、それぞれ別に抑える。配列の要素である配列（配列の中の配列）は抑えず、そのまま返す（中の文字列は上の規則で切る）。外側の配列を`array_offset`で進めても内側の配列の要素が欠けず、どの要素も読めるようにするためである。その代わり、配列の中の長い配列は`array_offset`で分けて読めず、その行は応答の大きさの上限（本章「応答の大きさ」）を超えて1行だけで返ることがある。オブジェクトのキーの数は抑えない。文字列で返すJSON（解釈できなかったJSONの列、`evtx_dump.records`の`event_data`）は文字列として切る（上の規則）。サーバが加える項目は抑えない
- `max_array_items`は既定`mcp.query.default_array_items`（100）、上限`mcp.query.max_array_items`（10,000）。`max_array_items`は0以上で、0は上の対象の配列をどれも空にして返す（サーバが加える項目の配列は変わらない。空でない配列は`_truncated`に元の要素の数が載る。配列の数だけを見て行を軽く読むためである。ADR-0220）。`array_offset`は0以上で既定0。配列の長さ以上なら空の配列を返す。範囲の外の指定は`E_QUERY_INVALID_PARAM`とし、`details`に`field`と、`max_array_items`では上限を含める
- 抑えた配列は、切った文字列と同じく`_truncated`に、その配列のJSON Pointerと元の要素の数で載る（文字列なら元の文字数）。警告も同じ`W_QUERY_VALUE_TRUNCATED`である
- `_truncated`のJSON Pointerが指すのは、配列を抑える前・文字列を切る前の、射影した行（`files_loaded_filter`で絞った後の行。`query_by_intent`では`record`）である。要素の番号はその配列の全体での番号で書く（`array_offset: 150`で返した最初の要素は`/files_loaded/150`）。読み方によらず、同じ要素の中の切った文字列が同じ場所で表されるためである。返した配列の中の位置ではない
- この番号は、保存された列の番号と一致するとは限らない。`files_loaded_filter: user_writable`（既定）で絞った`files_loaded`の番号は、絞った後の番号である。`input_ref`の`record`の`pointer`は、`field`の保存された列の値を根とする（`docs/mcp/06-evidence-access.md`「入力の参照（`input_ref`）」）。`_truncated`のキーは行を根とするので書き方が違い、`_truncated`の`/files_loaded/3`の要素は`field: files_loaded`・`pointer: /3`で渡す。さらに、`files_loaded`の要素を渡すときは、`files_loaded_filter: all`で読んだ番号を使う
- 先に配列を抑え、返す要素の中の文字列をその後に切る。返す前の絞り込み（`files_loaded_filter`）はその前に行う。`files_loaded`の元の要素の数は絞り込みの後の数であり、`files_loaded_total`は従来どおり絞り込みの前の数を返す
- 2つの引数は結果の集合を変えないため、カーソルに束縛しない。配列の全体は、上の値の全体の読み方と同じく、そのページを`array_offset`（と`max_array_items`）を変えて取り直して読む。`array_offset`は抑える対象のすべての配列に同じように当たる

**`cursor`を渡さない本文取得は、先行する`count_only`の結果と対応しない。** 両者は独立した取得であり、
それぞれの読み取り区間で世代を確認するだけである。件数と本文の一致が必要な場面では先頭カーソルを渡す。
件数だけを返す応答に位置を持たないカーソルを添えるのは、件数と本文を同じ世代に結ぶものが
ほかに無いためである。`count_only`の応答は`items[]`が常に空であり、`next_cursor`が
「この結果で全件である」ことを表す機会は無い。したがって`next_cursor`を本文の入口として使っても、
ページングを持つツールの`next_cursor`の意味と衝突しない（`docs/adr/0024-reject-queries-by-lock-write-scope.md`）。

### 応答の大きさ

行の幅はCapability・列・値で決まり、`limit`と`max_value_chars`だけでは応答の大きさが決まらない。`query_by_intent`の`program_execution`を`limit: 100`・`max_value_chars: 200`で引いた応答は、1つの値が長くなくても約6万文字になり、クライアントが1つの結果として読める量を超えた（IR03、平均617文字の行が100行）。そこで`query_records`・`query_by_intent`・`get_adhoc_result`は、応答が`mcp.query.max_response_chars`文字（既定40,000）を超える前にページを終える（ADR-0203）。

- 大きさは、サーバが返す成功の応答の全体のJSONの文字列（`structuredContent`と同じJSONを載せるTextContent）の文字数で、Unicodeのコードポイントで数える。`items[]`のほか`warnings[]`・`page`・`incomplete_sources[]`等を含む
- アクセスログに書けなかった呼び出しは、行数を決めた後で`warnings`に`W_ACCESS_LOG_WRITE_FAILED`が加わる（`docs/mcp/03-error-model.md`）。そのため、上限からこの警告の分（`"W_ACCESS_LOG_WRITE_FAILED"`とその前の区切り`, `、29文字）を先に引いた大きさで行数を決める。警告が加わっても、応答は上限を超えない（ADR-0238。`query_registry_adhoc`も同じ）
- 上限が無ければそのページに返す行（候補。`limit`件まで。`get_adhoc_result`では、1回の呼び出しが読む保存した行の範囲で条件に一致した行）のうち、先頭から順に、応答が上限に収まる最大の行数を返す。各行数の応答は、その行数で返すときの形で測る（候補を残せば`next_cursor`と`W_QUERY_PAGE_SIZE_LIMITED`が加わるため、行の少ない応答の方が長いことがある）。候補が1行以上あり、どの行数の応答も上限に収まらない場合（行が長い場合も、`warnings`・`incomplete_sources[]`・`coverage`のような行以外の部分が長い場合も）は、1行を返し、応答は上限を超える。ページングが進むことを保つためである。候補が0行の応答（結果が空、`get_adhoc_result`で読んだ範囲に一致が無い）は、上限によらずそのまま返す
- 上限のために候補を1行以上返さなかったページは、`warnings`に`W_QUERY_PAGE_SIZE_LIMITED`を含め、返した最後の行の次を指す`next_cursor`を持つ（`limit`で終えたページと同じ形）。したがって`limit`件に満たないページにも続きがありうる。全件を返したことを表すのは`next_cursor: null`だけである。候補をすべて返したページ（上限を超える1行だけの候補を返した場合を含む）は、上限が無い場合と同じ応答であり、警告を付けない。`page.limit`は要求した`limit`を返す
- 上限は結果の集合も並びも変えないため、カーソルに束縛しない（`limit`・`max_value_chars`と同じ）
- 1ページに多くの行を収めるには、行を細くする。`fields`で列を絞り、長い値が多ければ`max_value_chars`を下げる（`query_by_intent`は`fields`を受け付けないため、Capabilityを決めて`query_records`で読む）
- `count_only`の応答とエラーには適用しない

## `list_capabilities`の結果契約

Capabilityごとに、取得元・網羅特性・利用可能フィールドを返す。`query_records`を呼ぶ前に、
どのCapabilityとどのソースを見るべきかを判断するための情報である。

**結果は`docs/mcp/08-capability-query-profile.md`のプロファイルから導出する。** 本ツールがCapability個別の
知識を持つことはなく、返す値の正本は同章の宣言スロットである。

**`capability`を指定しない呼び出しはCapabilityの名前だけを返す**（ADR-0235）。各要素は名前の接頭辞（`prefix`）と、
その接頭辞を持つCapability名の`capabilities[]`である（形は`docs/mcp/07-tool-catalog.md`「`list_capabilities`」）。
`sources[]`・`time_field`・`evidence_derived`・`schema_version`・`fields`・`default_fields`・`filterable`・`time_kinds`・`adhoc`は、
`capability`を指定した呼び出しだけが返す。Capabilityの数は解析の種類とともに増え、名前のほかの項目を全Capabilityについて
1回で返すと、クライアントが1つの結果として読める量を超えるためである。

次の例は`capability`を指定した呼び出しの1要素である。

```json
{
  "items": [
    {
      "capability": "event_timeline",
      "schema_version": "1.0",
      "time_field": "timestamp",
      "evidence_derived": true,
      "sources": [
        {
          "source": "atoami.runners.evtx.hayabusa.HayabusaRunner",
          "coverage": "detection_filtered",
          "primary": true,
          "summarizable_fields": [
            "level",
            "channel",
            "event_id",
            "computer",
            "rule_title",
            "subject_user",
            "target_user",
            "src_ip",
            "src_host",
            "dst_ip",
            "dst_host",
            "target_resource"
          ]
        },
        {
          "source": "atoami.runners.evtx.evtx_dump.EvtxDumpRunner",
          "coverage": "full",
          "primary": false,
          "summarizable_fields": [
            "level",
            "channel",
            "event_id",
            "computer",
            "rule_title",
            "subject_user",
            "target_user",
            "src_ip",
            "src_host",
            "dst_ip",
            "dst_host",
            "target_resource"
          ]
        }
      ],
      "fields": [
        "_host_id",
        "_artifact_id",
        "_source",
        "action",
        "_partition",
        "timestamp",
        "timestamp_unix_ms",
        "level",
        "channel",
        "event_id",
        "record_id",
        "source_file",
        "rule_title",
        "rule_id",
        "computer",
        "process_id",
        "subject_user",
        "target_user",
        "src_ip",
        "src_host",
        "dst_ip",
        "dst_host",
        "target_resource",
        "details"
      ],
      "default_fields": [
        "timestamp",
        "level",
        "channel",
        "event_id",
        "computer",
        "rule_title",
        "subject_user",
        "target_user",
        "src_ip",
        "src_host",
        "dst_ip",
        "dst_host",
        "target_resource"
      ],
      "filterable": {
        "timestamp": ["eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "is_null", "is_not_null"],
        "event_id": ["eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "is_null", "is_not_null"],
        "channel": ["eq", "ne", "in", "not_in", "prefix", "not_prefix", "contains", "not_contains", "is_null", "is_not_null"],
        "details": ["contains", "not_contains", "is_null", "is_not_null"]
      },
      "time_kinds": [],
      "adhoc": null
    }
  ],
  "warnings": []
}
```

`filterable`は`where`が受理するフィールドと演算子の組であり、カラムの型クラスから機械的に導出する
（`docs/mcp/08-capability-query-profile.md`「`filterable`」）。上の例は紙面の都合で`filterable`の
一部のカラムのみを示す。実装は`fields`の全カラム分を返す。空配列は「このカラムでは絞り込めない」ことを表す。
`filterable`以外の値は省略せず、プロファイルから導出した値をそのまま示す（`docs/mcp/07-tool-catalog.md`
「結果エンベロープ」の結果例の規約）。

`time_field`は`from` / `to`が作用するカラムであり、時刻軸を持たないCapabilityでは`null`とする。
`time_kinds`は、時刻ごとに行が分かれるCapability（パターンB）が`time_kind`に書く値と、その時刻が何であるかの一行である（`docs/mcp/08-capability-query-profile.md`「`time_kinds`」）。
パターンAのCapabilityでは空配列とする。例の`event_timeline`は時刻を1つだけ持つので空配列である。
`evidence_derived`は当該Capabilityが証拠由来の自由文字列を返しうるかを示す。

`coverage`の値域は次のとおり固定する。

| 値                   | 意味                                                                                                    |
| -------------------- | ------------------------------------------------------------------------------------------------------- |
| `full`               | 入力アーティファクトの全エントリを正規化する                                                            |
| `detection_filtered` | 検知ルール・ヒューリスティクスに一致したものだけを正規化する（例: Hayabusa、Malfind）                   |
| `config_scoped`      | 設定で指定した範囲だけを正規化する（例: RECmdの`maps`・`include_categories`）                           |
| `class_scoped`       | 取り込む対象をコードが固定した集合に限定する（例: WMIの実行を伴うconsumerクラス）。設定では広げられない |

`config_scoped`と`class_scoped`を分けるのは、**調査者が対処できるかどうかが異なる**ためである。前者は
設定を変えれば範囲が広がる。後者は設計上の取り込み対象そのものであり、範囲外を見るには
アドホッククエリ（`docs/mcp/06-evidence-access.md`）へ移るしかない。

`full`以外はいずれも「ここに無いこと」が「起きなかったこと」を意味しない。値域の判定と各ソースの
宣言は`docs/mcp/08-capability-query-profile.md`「`sources[]`」を正本とし、**既定値を持たない**。

`adhoc`は、当該Capabilityの網羅範囲外へ到達するためのアドホッククエリツール（`docs/mcp/06-evidence-access.md`）を示す。
提供しないCapabilityでは`null`を返す（`registry_entries`だけが`query_registry_adhoc`を持つ）。提供するCapabilityでは`{ "tool": "query_registry_adhoc", "available": true|false }`を返し、`available`は`mcp.adhoc.registry.enabled`が真で、解析時のRECmdと同じ実行条件（`tools.recmd`が設定済みで、`.dll`なら`tools.dotnet`もある）を満たすときだけ`true`とする。OSでは判定しない。EZ ToolsはLinuxでも動く（ADR-0028）。

`schema_version`は正規化スキーマのバージョンであり、トランスポート非依存な伝達手段として本ツールの結果に含める。

## 既定ソース規約

同一Capabilityに複数のRunnerが割り当てられている場合、`normalized.sqlite`には`_source`が異なる
複数系統のレコードが同居する（`docs/design/08-runner-contract.md`・`docs/design/09-result-store.md`）。
代表例は`event_timeline`で、`HayabusaRunner`（検知ルール一致分のみ）と`EvtxDumpRunner`（全イベント）が
同時に有効化されている（`docs/design/05-configuration.md`）。Hayabusaが検知したイベントは必ず
evtx_dump側にも存在するため、両者を無条件にマージすると同一イベントが二重に返る。

- `source`未指定時は、`mcp.primary_source.<capability>`で指定された既定ソースのレコードのみを返す
- 既定ソースが未設定のCapability（Runnerが1つしかないCapabilityを含む）は、全ソースを返す
- `source=<runner>`を明示指定した場合は当該ソースのみを返す
- `source=all`を明示指定した場合は全ソースを返す。この場合、呼び出し側は同一事象が複数ソースに重複して現れることを前提に扱う
- `source`にそのCapabilityの宣言済みソース（`list_capabilities`の`sources[]`）でも`all`でもない値を指定した場合は`E_QUERY_INVALID_PARAM`とし、`details.available_sources`へ有効な値を含める
- 本規約は`query_records`・`query_by_intent`・`summarize_records`・将来のタイムライン取得に共通で適用する
- ただし`summarize_records`のみ、既定ソースの解決を`mcp.summarize.primary_source.<capability>` → `mcp.primary_source.<capability>` → 全ソースの順で行う。取得に適したソースと集約に適したソースは一致しない（`docs/design/05-configuration.md`）

サーバ側で「主ソースに存在しなければ副ソースを見る」といった自動フォールバックは**行わない**。
検知ルールで絞られた集合と全件集合が無自覚に混ざると件数が意味を失うためである。
どのソースを見るべきかの判断材料は`list_capabilities`の`coverage`として提供し、選択は呼び出し側が明示的に行う。

## 最後の実行が完了していないソース

`query_records`・`query_by_intent`・`summarize_records`は、**読むソースの最後の実行が完了していない**場合に
`W_QUERY_SOURCE_NOT_COMPLETED`を返し、どのソースかを`incomplete_sources[]`で示す。行は消さない。

- **単位はソース（Runner、`_source`）である。** ストア単位にしない。`event_timeline`のように1つのストアに
  複数のRunnerが同居し、片方だけが中断されうるためである
- **対象は、その問い合わせが実際に読むソースだけである。** 本章「既定ソース規約」の解決後の集合（`source=all`は
  宣言済みの全ソース）に含まれないソースが中断していても、警告しない
- **条件は、問い合わせのスコープ（`host_id`・`artifact_id`で絞った登録済みのホスト・アーティファクト）の
  `<host_id>/<artifact_id>/<capability>/_meta.json`の`runners[]`で、読むソースの`status`が
  `canceled`・`failed`・`running`・`skipped`であること。** 参加ストアの集合（本章「複数ストアの併合」）とは別に判定し、
  `normalized.sqlite`が無くても警告する。Runnerはストアを実行の最後に初めて書くため、ストアのコミットより前に失敗・キャンセルで
  終わった初回の実行にはストアが無く、行は0件のまま警告だけが付く（コミットの後に失敗した実行は、その行を残す。本節「意味」）。そのソースのentryが無い場合（`_meta.json`が無い場合を含む）は何も返さない。
  実行を始めたRunnerは完了・未完了のいずれでもentryを残すため（`docs/design/07-job-scheduler.md`「部分出力の扱い」）、
  entryが無いのは解析が一度も始まっていないソースである。
  `running`は、書き込みスコープに含まれるホストでは先に`E_QUERY_STORE_BUSY`で拒否されるため（本章「書き込みスコープとの交差」）、
  実際に警告になるのは、`running`のまま最終の`status`が書かれなかった場合、すなわち操作が終了を記録せずに終わった（異常終了した）場合と、
  `_meta.json`の同期の失敗（`E_META_SYNC_FAILED`、容量不足なら`E_DISK_FULL`）で最終の`status`を書けなかった場合である（`docs/design/07-job-scheduler.md`「差分実行」）
- **`count_only`でも、ページ送りの各ページでも、0件でも返す。** 主目的は、行が無いことが「該当なし」と読まれるのを
  防ぐことである。`count_only`の件数も、そのソースについて同じ意味しか持たない

`warnings[]`には`W_QUERY_SOURCE_NOT_COMPLETED`だけを入れ、詳細は同じ階層のトップレベルキー`incomplete_sources[]`へ置く
（`W_QUERY_FILES_LOADED_FILTERED`と`files_loaded_total`の関係に倣う）。警告を返すときだけ`incomplete_sources[]`を持ち、
返さないときはキーごと省く。要素は次のとおり。

| キー          | 内容                                                                    |
| ------------- | ----------------------------------------------------------------------- |
| `host_id`     | ストアのホスト                                                          |
| `artifact_id` | ストアのアーティファクト                                                |
| `capability`  | ストアのCapability。`query_by_intent`が複数Capabilityを読むため、常に含める |
| `source`      | 未完了のRunner（`_source`と同じ値）                                     |
| `status`      | `canceled` / `failed` / `running` / `skipped`                           |

並びは`(host_id, artifact_id, capability, source)`の昇順とし、ページや呼び出しによらず決定的にする。

```text
"warnings": ["W_QUERY_SOURCE_NOT_COMPLETED"],
"incomplete_sources": [
  {
    "host_id": "DC01",
    "artifact_id": "memory_dir-001",
    "capability": "vol_windows_processes",
    "source": "atoami.runners.memory.volatility.VolatilityRunner",
    "status": "canceled"
  }
]
```

**意味。** そのソースの行は、最後にコミットされた行か、行が無いかのいずれかであり、完了した結果とは限らない。
Runnerは自分の`_source`の行を実行の最後に1トランザクションで差し替えるため（`docs/design/08-runner-contract.md`）、
途中までの行がストアに入ることはない。最後にコミットされた行は、前回の完了時の行であるのが通常だが、
完了しなかった実行がコミットの後に失敗した場合（JSONエクスポートの失敗、`_meta.json`の同期の失敗）は、その実行の行である。
いずれも現在の`raw/`出力と対応するとは限らない。影響を受ける行は各行の`_host_id`・`_artifact_id`・`_source`で特定できる。
受けた側は`get_case_status`で原因を確かめ、失敗・中断なら`start_analysis`で再実行してから読み直す。`skipped`は、Runnerが入力を扱えないと分かった結末であり（`docs/design/08-runner-contract.md`「対応していないプラグイン」）、同じ版のツールのままでは再実行しても変わらない（差分実行は`skipped`を毎回判定し直すため、ツールを更新すれば次の`run`で解析される）。この場合も行は無いか前回の行であり、「該当なし」とは読めないため警告する。

**参加ストアの集合と指紋は変えない。** 警告は行の出所を変えず、ストアを読む区間の観測（本章「読み取り区間の観測プロトコル」）に
追加の条件を持ち込まないためである。ストアを持つソースについては、`_meta.json`の`runners[].status`を変える書き込みが
常に`updated_at`を更新するため（`docs/design/09-result-store.md`「\_meta.jsonスキーマ」）、本章「参加ストアの世代指紋」の
`updated_at`に既に現れ、警告の有無が指紋を動かさずに変わる経路は無い。ストアを持たないソースの`status`は指紋に載らない。
読み取り区間の内側で始まって終わった初回の実行は、行が増えないかぎり検出されず、警告の有無は次の呼び出しで変わる。経緯と退けた案は`docs/adr/0050-warn-on-sources-whose-last-run-did-not-complete.md`。

## 行を1件も出さなかったソース

`query_records`・`query_by_intent`・`summarize_records`は、**読むソースの実行がすべて完了し、どれも行を1件も出さなかった**場合に
`W_QUERY_SOURCE_EMPTY`を返す。0件が「条件に合う行が無い」のではなく「解析は完了したが、そのソースは何も出さなかった」ことを示す。

- **条件は次の2つをともに満たすこと。** `query_by_intent`は読むすべてのCapabilityを合わせて判定する
  - 本章「最後の実行が完了していないソース」と同じスコープ・同じソースの`_meta.json`の`runners[]`のentryが少なくとも1つあり、
    そのすべてが`status: completed`、`record_count: 0`で、`parent_record_count`が`0`か`null`である。
    パターンBの`record_count`は時刻の行の数で、時刻を持たない親行があっても0になりうるため、`parent_record_count`も見る（`docs/design/09-result-store.md`「\_meta.jsonスキーマ」）
  - 参加ストア（本章「複数ストアの併合」）に、読むソースの行（パターンBでは親の行）が1行も無い。`where`・`from` / `to`を当てずに確かめる。
    entryが無いのに行が残るストア（`_meta.json`やentryが欠けた状態。`docs/design/07-job-scheduler.md`「障害時の扱い」）の行も問い合わせは返すため、
    `_meta.json`だけで判定すると、その行に当たる条件でも0件のままだと誤って案内する
- **`where`・`from` / `to`によらない。** 条件に合う行の数ではなくソースが出した行の数で決めるため、条件を変えても0件のままである
- **`W_QUERY_SOURCE_NOT_COMPLETED`とは同時に返らない。** 完了していないentryが1つでもあれば、この警告の条件を満たさない
- **entryの無いホスト・アーティファクトは、行が無ければ数えない。** 解析が一度も始まっていないソースは、これまでどおりどちらの警告も返さない。entryが無くても行が残っていれば、上の2つ目の条件で警告しない
- **`count_only`でも、ページ送りの各ページでも返す。** 詳細のキーは持たない。条件を満たすのは読んだすべてのソースであり、内訳は`get_case_status`の各タスクの`record_count`（パターンBでは`parent_record_count`も。`docs/mcp/07-tool-catalog.md`「`get_case_status`」）で分かる

**意味。** 解析ツールがこの入力から何も出さなかった。入力に対象のデータが無いほか、ツールがデータを見つけられないこともある。
メモリから読むCapability（`vol_`・`mpfs_`）は、メモリに残っていないファイル・レジストリのキーを出さない（例: SOFTWAREハイブの`TaskCache\Tree`がメモリに無いと`mpfs_tasks`は0件になる）。
受けた側は、同じ情報をディスクのアーティファクト（ハイブへの`query_registry_adhoc`、`registry_entries`、`event_timeline`等）で確かめる。

**参加ストアの集合と指紋は変えない。** 本章「最後の実行が完了していないソース」と同じ理由による。経緯と退けた案は`docs/adr/0236-warn-when-every-source-read-completed-without-rows.md`。

## 型のアーティファクトが無いソース

`query_records`・`query_by_intent`・`summarize_records`は、読むCapabilityの**型のアーティファクトが範囲に1つも登録されていない**場合に
`W_QUERY_ARTIFACT_NOT_FOUND`か`W_QUERY_ARTIFACT_NOT_REGISTERED`を返す。解析は始まっておらず、`_meta.json`もストアも無いため、
`W_QUERY_SOURCE_EMPTY`の対象にならない。0件が「そのホストに該当のデータが無い」のか「解析されていない」のかを区別するための警告である。

- **型は`config.yaml`のCapabilityの`artifact_types`である。** ホストが「型を持たない」とは、登録済みのアーティファクトのどれもその型でないこと。`host_id`で絞ったときは、そのホストで数える
- **返すのは、範囲のすべてのホストが型を持たないときだけ。** `query_by_intent`は読むすべてのCapabilityについてそうであるときだけ返す。範囲に`_meta.json`のentryが1つでもあるとき、参加ストアが1つでもあるとき（解析は走っており、`_meta.json`やentryを失った、または`config.yaml`の型を後から変えた。`where`・`source`で行が除かれる場合も同じ）、`artifact_id`を指定したとき、Capabilityが`config.yaml`に無いときは返さない
- **`W_QUERY_ARTIFACT_NOT_FOUND`は、ホストのディスクイメージにプロファイルを適用して抽出済みで、型が抽出の作るものである場合。** 抽出済みとは、ホストに`disk_image`が1つ以上あり、そのすべての`extract_manifest.json`が、プロファイルを適用したボリューム（`profile_name`があり`profile_sha256`が空でない）を1つ以上持つこと。パス指定だけの抽出（`--path`）は型を探索しないので数えない。抽出がその型のアーティファクトを登録しなかったことだけを示し、プロファイルがその型を対象にしているか、イメージにファイルが無いかは確かめていない
- **`W_QUERY_ARTIFACT_NOT_REGISTERED`は、それ以外のホスト。** ディスクイメージを抽出していない、プロファイルを適用しない抽出（`--path`のみ。抽出済みのディスクでも返る）である、手で登録したアーティファクトだけである、または型が抽出の作らないもの（`memory_dir`）である。範囲に両方のホストがあれば、両方のコードを返す
- **`W_QUERY_SOURCE_NOT_COMPLETED`・`W_QUERY_SOURCE_EMPTY`とは同時に返らない。** それらはentryがあるときの警告である
- **`count_only`でも、ページ送りの各ページでも返す。** 詳細のキーは持たない。確かめるには`get_case_status`・`list_artifacts`（`derived_from`）を使い、見つからなかったのなら別の資料（メモリ、イベントログ等）で補う

経緯と退けた案は`docs/adr/0243-explain-an-empty-result.md`。

## 点を付けた拡張子の条件

拡張子の列（`usn_journal.extension`・`mft_entries.extension`・`amcache_file_entries.file_extension`）は先頭の点なし（`exe`）で格納する（ADR-0239）。
`query_records`・`summarize_records`は、**結果が0件で、これらの列への`eq`・`ne`・`in`・`not_in`の条件が`.`で始まる値を含む**とき`W_QUERY_EXTENSION_DOT`を返す。

- 格納値は`.`で始まらないので、`.`で始まる値の完全一致は何にも当たらない。点を外して問い直す
- 条件は書き換えず、拒否もしない。`contains`・`prefix`は点そのものを意味しうる。ADR-0239より前の実行のままのストアは点付きの値を持ち、拒否するとその正しい条件を拒む
- 警告は0件の結果と入力形式の組み合わせを示す注意で、0件の原因を断定しない。`eq`・`in`は点を外して問い直す。`ne`・`not_in`は、点なしで格納した行では点を外すと除外される行が増え、ADR-0239より前の実行のままの点付きの行では逆になるので、`summarize_records`で格納値の形を確かめてから決める
- 行が返るときは返さない（`in`の別の要素が当たった場合を含む）。続きのページ（`cursor`）の空のページにも付けない
- 対象の列は`query_profile.py`の`DOTLESS_FIELDS`が持つ。ほかの列の条件は判定しない

## `details`の値への部分一致

`query_records`の`where`は、`details`に`contains`・`not_contains`を受け付ける。指標の語（ファイル名・アドレス・ドメイン名）が、どのイベントのどの項目にあるかを知らずに探すためである（ADR-0265）。

- JSONとして解釈できる`details`は、**値**だけを比べる。オブジェクトのキーには当たらない。入れ子のオブジェクトと配列の中の値もすべて比べる
- 文字列は復号した値を比べる。Windowsのパスは`C:\Windows`のとおりに書けば当たる（保存したJSONの`\\`の二重化は影響しない）。数値と真偽値はJSONの表記（`3`・`true`）を比べ、`null`の値には当てない
- 大文字小文字は区別しない。値は文字列か、空でない文字列の配列で、`contains`はいずれかの語がいずれかの値にある行、`not_contains`はどの語もどの値にも無い行である。1つの語が2つの値にまたがって当たることはない
- 列がSQLのNULLの行は、`contains`にも`not_contains`にも一致しない（他の列と同じ）。`is_null`が選ぶのも、`null_excluded`が数えるのも、この行だけである
- `details`が空のオブジェクト・空の配列・JSONの`null`の行は、比べる値を持たない行である。`contains`に一致せず、`not_contains`に一致する。JSONの`null`の行は、応答では`null`と表示されるが`is_null`に一致せず、`null_excluded`にも数えない
- JSONとして解釈できない`details`は、解析していない文字列全体を1つの値として比べる。この行に限り、キーに当たる形の語も一致する
- 索引は使えず、ほかの条件で絞った行の`details`を1行ずつ読む。IR04の`event_timeline`（86,616行、約12MB）の全行で約0.3秒だった。行数の多いストアでは、`channel`・`event_id`・`from` / `to`を併せて指定する
- `summarize_records`の`where`（完全一致の等値だけ）と`group_by`は、`details`を受け付けない

## nullの行が外れた0件

列がnullの行は値を比べる条件に一致しない（本章「レコード述語（`where`）」）ため、0件の結果は「該当する記録が無い」ことを意味しないことがある。
`query_records`（`count_only`を含む）と`summarize_records`は、**結果が0件で、`where`のある列の条件を外すと残りの条件に合い、その列がnullの行がある**とき、
`W_QUERY_NULL_EXCLUDED`と`null_excluded[]`を返す。

応答の形は、`warnings`の`W_QUERY_NULL_EXCLUDED`と、トップレベルの`null_excluded: [{"field": "src_ip", "rows": 107}]`である。

- **列ごとに数える。** `rows`は、その列の条件（同じ列の複数の演算子はまとめて）だけを外し、ほかの`where`・`from` / `to`・`category`・`source`・スコープはそのままで、その列がnullの行の数である。`rows`が0の列は載せず、載せる列が無ければ警告もキーも返さない。並びは`where`のキーの順とする
- **対象は`where`の条件の列である。** `is_null` / `is_not_null`を持つ列は、null の扱いを呼び出し側が指定しているので数えない。`from` / `to`が時刻の無い行を選ばないことは本章「パターンBの読み取り」のとおりで、数えない。`category`はすべての行が値を持つので数えない
- **`rows`は条件に合うはずの行の数ではない。** 値が無いので、その列の条件に合うかは分からない。中身は、その列の条件を`is_null`に置き換えて問い直して読む
- **値を比べる条件を持つ2つの列がともにnullの行は数えない。** どちらの列の条件を外しても、もう一方の比較で外れる。そのような行だけがある0件には、警告が付かない。一方の列の条件が`is_null`なら、その行は残りの条件を満たすので、もう一方の列の`rows`に入る
- **0件のときだけ返す。** 行が返る結果でも、nullの行は条件から外れている（本章「レコード述語（`where`）」の一般則による）。`summarize_records`は、条件に合う行が無いときに返し、`min_count`で全グループが除かれただけのときは返さない
- 位置を持つ継続カーソルで読んだ空のページには付けない。`count_only`が返す先頭カーソルを`cursor`に渡して本文を読み、0件なら付ける
- **問い直し方。** `query_records`は、その列の条件を`{"is_null": true}`に置き換えて問い直す。`summarize_records`の`where`はスカラーの等値だけで`is_null`を受け付けないため、`source`を明示して集約した同じ範囲（`host_id`・`artifact_id`・`source`・`from` / `to`・ほかの`where`）を`query_records`に移し、その列の条件だけを`is_null`に置き換える（`source`の既定は2ツールで違うことがある。本章「自動フォールバックは行わない」）
- `query_by_intent`は`where`を受け付けないので対象外である。`get_adhoc_result`はジョブの結果の絞り込みであり、対象外とする
- 件数は、行を読むのと同じ観測の区間（本章「読み取り区間の観測プロトコル」）で数える

経緯と退けた案は`docs/adr/0264-report-the-rows-dropped-for-being-null-when-a-result-is-empty.md`。

## 正規化レコードの信頼性表明

**正規化レコードを返す結果には`content_trust: "untrusted_evidence"`を必須で付与する。**
対象は`query_records`・`query_by_intent`・`summarize_records`であり、`docs/mcp/07-tool-catalog.md`
「証拠由来の値を返すツール」を正本とする。

正規化は形式を整えるだけであり、**値の出所を変えない**。次はいずれも攻撃者が完全に制御できる。

| Capability                    | 攻撃者が制御しうるカラム                                               |
| ----------------------------- | ---------------------------------------------------------------------- |
| `registry_entries`            | `key_path`・`value_name`・`details`の値データ                          |
| Memory系（`vol_*`）           | 文字列の列（`vol_windows_cmdline`の`args`、`image_file_name`・`path`等） |
| `wmi_subscriptions`           | `filter_query`・`command_line_template`・`script_text`                 |
| `event_timeline`              | `details`のイベントデータ、`rule_title`が引用する値                    |
| `ccm_recently_used_apps`      | `product_name`・`company_name`・`file_description`（PEバージョン情報） |
| `mft_entries` / `usn_journal` | `file_name`・`path`                                                    |
| `shellbag_access`             | `path`・`named_path`・`name`・`guid_name`（`UsrClass.dat`・SOFTWAREハイブの`CLSID`の値）・`short_name`・`long_name`・`details`の値 |
| `recycle_bin_entries`         | `original_path`・`content_name`・`details.ansi_path`                   |
| `recentfilecache_entries`     | `path`                                                                 |
| `binary_strings`              | `string`（バイナリの中の任意の文字列）                                 |
| UAL系（`ual_*`）              | `authenticated_user_name`・`client_name`（クライアントが名乗った値）、`ual_dns`の`host_name`、`ual_system_identity`の文字列の列 |
| SRUM系（`srum_*`）            | `app_name`（アプリのパス・名前は実行したファイルの名前そのもの）、`srum_id_map.value`、`srum_other_records`の`details`の値・`provider_name`・`provider_dll`（SOFTWAREハイブの値）、`l2_profile_ssid`（アクセスポイントが名乗ったSSID）、テキスト型の列（`srum_tagged_energy.tag`等） |
| ブラウザ系（`chromium_*`・`firefox_*`） | 文字列の列のすべて。URL・タイトル・Cookieの名前と値・フォームの入力値・ユーザー名・拡張とアドオンの名前と説明・ブックマークの名前・プロファイルの表示名・ダウンロードのパスは、Webサイト・拡張・利用者が決めた値である。`details`の値も同じ |

`summarize_records`も同様に扱う。集約キーは証拠由来の文字列そのものであり、件数へ畳んでも
文字列は残る。「集計値だから安全」という区別は成立しない。

サーバは値を要約・整形・解釈せず、そのまま返す（`docs/mcp/06-evidence-access.md`と同一方針）。
無害化ではなく**表明**で扱うのは、加工すれば証拠が変わるためである。

カラム単位のマーキングは`docs/mcp/05-open-issues.md`の検討課題として残る。レスポンス単位の付与は
その決定を待たない。

## `query_records`の結果形状

指定Capabilityの正規化レコードを`items[]`へ返す。`_host_id`・`_artifact_id`・`_source`・`_ref`は
`fields`指定に関わらず常に含める。provenanceを失わないため、また行を参照で渡せるようにするためである（`_ref`は本章「行の参照（`_ref`）」）。レコードのキーは
`_host_id`・`_artifact_id`・`_source`・`_ref`と`applied_fields`の和（`fields`を省略した場合は、その行のストアに無い既定列を除く）であり、`applied_fields`は当該Capabilityの
`fields`（`docs/mcp/08-capability-query-profile.md`）の部分集合である。JSONカラム（`details`・`files_loaded`等）は、
格納された文字列ではなく、それが表すJSONの値（オブジェクト・配列）として返す。JSONとして解釈できない値は
格納されたまま文字列で返し、証拠を加工しない。次は`fields`を省略した
`prefetch_execution`の結果で、`applied_fields`は同章の`default_fields`に一致する。

```json
{
  "content_trust": "untrusted_evidence",
  "items": [
    {
      "_host_id": "DC01",
      "_artifact_id": "prefetch-001",
      "_source": "atoami.runners.prefetch.scca.SccaPrefetchRunner",
      "_ref": "r2:IR-2024-001/DC01/prefetch-001/prefetch_execution/SccaPrefetchRunner/1/1/97be2696633e",
      "timestamp": "2024-01-15T09:00:00Z",
      "time_kind": "last_run",
      "executable_name": "POWERSHELL.EXE",
      "detected_full_path": "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
      "run_count": 12,
      "size": 51234
    }
  ],
  "applied_fields": ["timestamp", "time_kind", "executable_name", "detected_full_path", "run_count", "size"],
  "page": { "limit": 20, "next_cursor": null },
  "warnings": ["W_QUERY_FIELDS_OMITTED"]
}
```

### 行を識別する列

パターンAのCapabilityで、公開する一意キー（`_`で始まる内部の列を除く）のうち、`source_file`・`source_plugin`・`source_table`・`table_name`・`rule_id`・`parent_mft_entry`・`other_attribute_id`を除いた列を、**行を識別する列**という（`record_id`・`row_index`・`row_id`・`usn`など）。観測の引用でモデルが書く列である（`docs/mcp/07-tool-catalog.md`「観測の`locator`」）。一意キーの宣言（`CapabilitySpec`）から導き、Capabilityごとに別の一覧は持たない。

- **行を返す照会は、この列を常に返す。** `query_records`は、`fields`や`default_fields`が含まなくても射影へ加える（要求した列の後ろに、一意キーの順。要求に含まれていれば要求の位置のまま）。加えた列も`applied_fields`に載る。`query_by_intent`は`record`の既定射影の後ろに加える。`summarize_records`と`count_only`は行を返さないので変わらない。
- **結果の集合・総件数・順序と、カーソルの解釈は変わらない。** 足した列は応答の大きさの上限（本章「応答の大きさ」）に数えるので、上限で終わるページは、載る行数と終わる位置が変わりうる。
- 文字列の列の値は、ほかの列と同じく`max_value_chars`で切る。切った値（`_truncated`にある）を引用するときは、本章「値の長さ」の読み方で、値の全体を読む（一度に読めなければ、同じ世代で`value_offset`を進めてつなぐ）。
- パターンBのCapability（行を識別する列を持たず、`_ref`が子の行を指す）と、公開する一意キーの無い`volume_info`には、加える列が無い。

### パターンBの読み取り

親子テーブルのCapability（`docs/design/10-normalized-schema.md`「パターンB」）は、子`records`1行を結果の1行とし、親のカラムを並べて返す。**子を1つも持たない親は、子のカラム（`timestamp`・`timestamp_unix_ms`・`action`・`time_kind`等）をnullとした1行として返す**（親から子への外部結合）。時刻を1つも記録しない行（`vol_windows_shimcachemem`のLast Modifiedの無い項目等）も、ほかの行と同じく取得・件数・集約に現れる。

- **`timestamp`と`time_kind`は常に返す。** `query_records`は、`fields`がこの2つを含まなくても、パターンBのCapabilityではこの2つを射影へ加える（要求した列の後ろに`timestamp`、`time_kind`の順。要求に含まれていれば要求の位置のまま）。加えた列も`applied_fields`に載る。結果の行数は変わらない（1行は子1行である）。子の行が1つの時刻であり、どの時刻かを`time_kind`が示すため、これらを省くと時刻の行が時刻の無い行に見える（ADR-0187）。`fields`を省いたときも同じで、既定射影がこの2つを含まない`firefox_indexeddb`・`firefox_local_storage`には、既定の列の後ろに加える（ほかのパターンBの既定射影は初めから含む）。パターンAのCapabilityには適用しない（時刻は親の列であり、`fields`で選べる）。`query_by_intent`は`fields`を取らず、`summarize_records`は射影を持たないので、変わらない
- `from` / `to`は時刻の無い行を選ばない。`order=time` / `time_desc`では時刻がnullの行の規則（本章「ソート契約」）で並ぶ
- `count_only`・`summarize_records`は子の無い親を1件と数える。子を持つ親は子の数だけ数える（`docs/mcp/08-capability-query-profile.md`「`summarizable_fields`」）
- `where`で`time_kind`に`is_null`を指定すると、時刻を1つも持たない行だけを選べる

## レコード述語（`where`）

`query_records`は`where`でレコード単位の絞り込みを受け付ける。ケース/ホスト/アーティファクト/ソース/時刻/
カテゴリだけでは、イベントID・PID・パス・ユーザー名・IPアドレス・ハッシュ・null有無といった調査で
日常的に使う条件を表現できず、該当レコードへ到達するために全ページを取得するほかなくなるためである。
全件取得はそのままモデルのコンテキストを消費し、取りこぼしを招く。

受理するフィールドと演算子の組、値の形、拒否時のエラーコードと`details`は
`docs/mcp/08-capability-query-profile.md`「`where`の契約」を正本とする。要点は次のとおり。

- キーは当該Capabilityの`fields`に含まれるカラム名とする。未知のカラムは`E_QUERY_FIELD_UNKNOWN`
- 演算子は`eq` / `ne` / `lt` / `lte` / `gt` / `gte` / `in` / `not_in` / `prefix` / `not_prefix` / `contains` / `not_contains` /
  `is_null` / `is_not_null`の固定語彙とする
- カラムの型クラスが受理しない演算子は`E_QUERY_FILTER_UNSUPPORTED`とし、`details.supported_operators`へ
  有効な一覧を含める
- `details`は`contains` / `not_contains` / `is_null` / `is_not_null`だけを受け付ける（本章「`details`の値への部分一致」）。ほかのJSONカラム（`_partition`・配列カラム）はすべての演算子を拒否する。`eq`や`group_by`で引きたい`details`の項目は正規のカラムへ昇格する。`registry_entries`の`main_name`（プラグインの出力のうち、行が何についての行かを名指す宣言済みの項目の値。10章10.3節、ADR-0250）は通常のTEXTのカラムで、他のTEXTと同じ演算子を受ける。`main_name`を持たない古いストアに、`where`・`fields`・`group_by`でこのカラムを指定したときは、0行ではなく`E_QUERY_STORE_OUTDATED`で失敗する
- 異なるカラム間はAND結合とする（「共通契約」）
- 元の資料に値が無い列はnullになり、nullの行は値を比べる条件（`ne`・`not_in`等の否定を含む）に一致しない。条件の列の値が無い行は、その列の条件を`is_null`に置き換えて確かめる（本章「nullの行が外れた0件」）
- `from` / `to`は当該Capabilityの`time_field`に対する`gte` / `lte`の省略形である
- 64ビット符号付きの範囲の外の整数も、その範囲を理由には拒否せず、比較の結果を返す（`docs/mcp/08`「演算子の語彙」）
- `where`の大きさは`mcp.query.max_where_bytes`（既定1,048,576）までとする（本節の下の段落）

**`where`の大きさの上限（ADR-0223）。** `where`を受け付けるツール（`query_records`・`summarize_records`・`get_adhoc_result`）は、`where`の大きさが`mcp.query.max_where_bytes`を超える呼び出しを`E_QUERY_INVALID_PARAM`で拒否する。大きさは、受け取った`where`を正規化・検証する前の値のまま、区切りに空白を入れず、非ASCII文字をエスケープしないJSON（対のないサロゲートは3バイトと数える）に書き直したUTF-8のバイト数である。呼び出し側のJSONの空白やエスケープの書き方には左右されない。`details`は`field: "where"`・`max_where_bytes`（上限）・`where_bytes`（実際の大きさ）とし、`message`に次の手（`in`の値を分けて複数回に問い合わせて結果を合わせる、少ない値で選べる条件にする）を示す。値の数の上限は設けない。この上限はサーバが処理し、カーソルが束縛する条件を抑えるもので、要求を受け取る層が読む大きさの上限ではない。

**綴り違い・型違い・非対応演算子を0件の成功として返さない。** これがフィルタ拡張の必須条件である。
`registry_entries`の`category`のように専用パラメータを持つカラムを`where`でも指定した場合は
`E_QUERY_INVALID_PARAM`とする。

`query_by_intent`は`where`を受け付けない。異種Capabilityが混在し、共通のカラム指定が成立しないためである
（`fields`と同じ理由）。

`summarize_records`の`where`は集約軸のallowlist（`summarizable_fields`）に限定した等値条件であり、
本節の`where`の部分集合である。値は1つのスカラーで、`null`・配列・演算子オブジェクトは受け付けない。文字列の
比較は「共通契約」どおり大文字小文字を区別しないため、同じ条件を`query_records`の`where`へ与えれば
同じ行が選ばれる。集約結果から一致レコードへ戻る場合は、同じ条件を`query_records`の
`where`へ与える。

## `registry_entries`の`category`フィルタ仕様（確定）

- `category`指定: 単一カテゴリ一致
- `categories`指定: 複数カテゴリの配列。空要素は無効（`E_QUERY_INVALID_PARAM`）
- `category_mode=any`（既定）: 指定カテゴリの和集合を返す
- `category_mode=exclude`: 指定カテゴリを除外して返す
- `category`と`categories`の同時指定: `E_QUERY_INVALID_PARAM`（曖昧指定を禁止）
- `category_mode`は`category`または`categories`と併せてのみ指定できる。単独指定は`E_QUERY_INVALID_PARAM`
- 未指定時の既定: カテゴリで絞り込まない（全カテゴリ対象）

`query_by_intent`では、タグ解決結果に基づいて`category`条件が内部適用される。

## 既知カテゴリ集合

`docs/design/05-configuration.md`「RECmd標準マップセット」の`maps[].category`全量に一致させる。

- `system_info`
- `device_history`
- `network`
- `user_accounts`
- `execution`
- `persistence`
- `user_activity`
- `software_inventory`
- `cloud_storage`
- `services_config`
- `event_log_config`
- `office_config`
- `exchange_config`
- `browser_history`
- `installed_software`
- `volume_shadow_copy`
- `security_config`
- `unknown`（`docs/design/05-configuration.md`「未知カテゴリ時のcategory格納値（確定: B案）」で定義するセンチネル値。`category=unknown`を明示指定すれば取得できるが、`query_by_intent`のタグ解決経由では到達しない）

上記以外のカテゴリ値を受け取った場合は`E_QUERY_CATEGORY_INVALID`とする。
この一覧は`config/config.yaml`の`recmd.maps[].category`実装値と同期を維持する（新カテゴリ追加時は本章と5章を同時更新する）。

`include_categories`で除外されているカテゴリも本集合には含める。除外は「そのケースにレコードが存在しない」
ことを意味するに過ぎず、クエリ自体は正当なためエラーとせず0件を返す。

## `prefetch_execution`の`files_loaded`射影

`files_loaded`はPFファイル1件あたり数百エントリに達するため、`fields`で明示指定した場合にのみ返す
（「フィールドの射影」）。明示指定した場合の絞り込みを`files_loaded_filter`で制御する。絞り込んだ後の要素の数は、本章「値の長さ」の配列の要素の数の規則で抑える。

| 値              | 内容                                                     |
| --------------- | -------------------------------------------------------- |
| `user_writable` | 非特権ユーザーが書き込めるパスのエントリのみ返す（既定） |
| `all`           | 全エントリを返す                                         |

`prefetch_execution`以外のCapabilityへ指定した場合は`E_QUERY_FILTER_UNSUPPORTED`とする。
`query_by_intent`は`fields`を受け付けず`default_fields`固定のため、本パラメータを持たない。

絞り込みは読み出し側の射影であり、`normalized.sqlite`は常に全エントリを保持する
（`docs/design/10-normalized-schema.md`）。除外方針を変更しても再解析を要さない。

### `user_writable`の判定規則

`mcp.query.files_loaded`の設定（`docs/design/05-configuration.md`）を用いて次の順に判定する。
文字列比較は大文字小文字を区別しない（「共通契約」）。

1. 先頭のボリューム表現（`C:`等のドライブレター、または`\VOLUME{GUID}`）を除去し、`\`始まりのパスへ正規化する
2. `include_prefixes`のいずれかに前方一致するエントリは**残す**
3. `exclude_prefixes`のいずれかに前方一致するエントリは**除外する**
4. いずれにも一致しないエントリは残す

`include_prefixes`が`exclude_prefixes`に優先する。`C:\Windows\Temp`のようにシステムフォルダ配下でありながら
非特権ユーザーが書き込める場所が存在し、そこが攻撃者の設置先として最も重要だからである。`\Windows\`を
単純に除外すると、最も見たい証跡が消える。判定軸は「システムフォルダか否か」ではなく
「非特権ユーザーが書き込めるか否か」とする。

ボリューム表現の正規化を規則へ含めるのは、Prefetchの`files_loaded`が`\VOLUME{GUID}\WINDOWS\...`形式を
とるためである。ドライブレターのみを前提にすると前方一致が全件不成立となり、絞り込みが無効化される。

### 判定の限界

Prefetchは`FilesLoaded`にACL情報を持たない。本判定は被疑ホストでの実際の書き込み可否ではなく、
**Windowsの既定ACLに基づく推定**である。次の場合に精度が落ちる。

- 被疑ホストでACLが変更されている場合
- サードパーティ製ソフトが緩いACLのディレクトリを作成している場合
- Windows XP / Server 2003世代。`C:\Windows`・`C:\Program Files`自体が書き込み可能な運用が珍しくなく、
  「システムフォルダは書き込めない」という前提が成立しない

推定を確定と誤読させないため、絞り込み時は件数と警告を必ず返す（次節）。確証が必要な場面では
`files_loaded_filter=all`を用いる。

### 欠落の可視化

- `files_loaded`を射影した場合、モードに関わらず各レコードへ`files_loaded_total`（フィルタ前の総件数）を含める
- `user_writable`で1件以上除外した場合、`W_QUERY_FILES_LOADED_FILTERED`を`warnings[]`へ返す

`files_loaded_total`は派生値でありカラムではないため、`list_capabilities`の`fields[]`には含めない。
200件中190件を黙って落とすと「他に何も読み込んでいない」と誤読されるため、件数は常に返す。

## `query_by_intent`の契約

### タグ解決メタデータ

intent解決は、Capabilityおよび`registry_entries`カテゴリに付与された`tags`を用いて行う。

- `tags`は配列として定義する（複数タグを許容）
- 文字列比較はcase-insensitive
- 同一エンティティの`tags`は集合として扱い、順序に意味を持たない

`registry_entries`はカテゴリごとに`tags`を持つ。マッチしたカテゴリはサーバ側で`category`条件として内部適用する。

例（概念）:

```yaml
capability_tags:
  prefetch_execution: [execution, endpoint_evidence]
  lnk_access: [user_activity]
  jumplist_access: [user_activity]
  shellbag_access: [user_activity, file_access]
  recycle_bin_entries: [user_activity, file_access]
  srum_app_resource_usage: [user_activity]
  srum_network_usage: [network]
  ual_client_access: [network, user_activity]
  usn_journal: [file_access, defense_evasion]
  logfile_transactions: [file_access, defense_evasion]
  file_timeline: [file_access]
  chromium_visits: [user_activity, web_activity]
  firefox_visits: [user_activity, web_activity]

registry_category_tags:
  execution: [execution, persistence]
  browser_history: [user_activity, file_access, web_activity]
```

Capabilityごとに、`capability_tags`へ登録するか、どのタグを付けるかの理由を次に示す。登録しないCapabilityの行も`query_records`で引ける。

**NTFSメタデータ系**

- `usn_journal`・`logfile_transactions`に`defense_evasion`を付与するのは、ファイルの削除・リネームという痕跡消去の直接証跡を持つのがこの2つのみであるためである（`action`の`DELETE` / `RENAME`。`docs/design/10-normalized-schema.md` 10.6節）
- `recycle_bin_entries`も`DELETE`を持つが、ごみ箱へ移すことは元に戻せる操作であり痕跡消去とは限らないため、`defense_evasion`は付与しない
- `mft_entries`は登録しない。$SI・$FNの8つの時刻は、イベントである`file_timeline`の行が既に持つ時刻と重なり、エンティティの行をイベントと並べて返すと`limit`を使い切って、イベントが次ページへ押し出される。タイムスタンプは`file_timeline`から取り、メタ情報（サイズ・`is_deleted`・`timestomped`等）が要るときは`query_records`で`mft_entries`を別に引く
  - `file_timeline.inode`は既定の射影に含まれないため、`fields`で指定する。Windowsでは`<mft_entry>-<sequence>`である
  - `mft_entry`と`sequence`はホスト・ボリュームをまたぐと一意でないので、行の`_host_id`・`_artifact_id`ごとに、その`host_id`・`artifact_id`を指定して`mft_entries`を`where`の`in`で一括して引き、同じ`sequence`の行を選ぶ
- `ntfs_security_descriptors`は時刻軸を持たない参照テーブルであり`query_by_intent`の対象としないため、登録しない
- `logfile_records`も同じ理由で登録しない（ログレコードは`logfile_transactions`のイベントの約26倍あり、時刻も持たない。10.6節）

**その他のWindowsのアーティファクト**

- `recentfilecache_entries`は時刻軸を持たないため登録しない
- SRUM系は、アプリの実行と利用の量を示す`srum_app_resource_usage`・`srum_app_timeline`、通信量と接続を示す`srum_network_usage`・`srum_network_connectivity`、通知を示す`srum_push_notifications`だけを登録する（`docs/design/05-configuration.md`）。電源・バッテリーの記録（`srum_energy_*`・`srum_tagged_energy`）、意味が公開されていない`srum_vfu`、時刻軸を持たない`srum_id_map`、テーブルの性質が分からない`srum_other_records`は登録しない
- SRUM系はどれも`execution`に登録しない（ADR-0195）。時刻はプロバイダが集計の記録を書いた時刻（`srum_app_timeline`の`end_time`は区間の終わり）であり、実行した時点ではない。多数のアプリの行が同じ時刻に集まるため、`program_execution`の時刻順のページを埋め、Prefetch等の行を次ページへ押し出す（上記の`mft_entries`と同じ理由）。実行の痕跡としてのSRUMは、`query_records`で`srum_app_resource_usage`・`srum_app_timeline`を直接引く。`program_execution`が空でも、SRUMに実行の痕跡が無いことにはならない
- `binary_strings`は登録しない。時刻軸を持たず、行は走査したファイルであり、文字列は`search_strings`で引く（`docs/mcp/06-evidence-access.md`「`search_strings`」）

**ブラウザ系**

- 訪問・ダウンロード・Cookie・保存したログインと入力値・ローカルのカード・ブックマーク・拡張・プロファイル・Firefoxのセッション・Chromiumのセッションのナビゲーション（`chromium_session_navigations`）を`web_activity`で登録する（`docs/design/05-configuration.md`）。保存したログインとカードは`credential_access`にも登録する。復号したパスワード・Cookie・カード番号はdefault_fieldsと集約軸にせず、明示した`fields`でだけ返す
- Chromiumのセッションのフォームの部品（`chromium_session_form_controls`）は`user_activity`と`web_activity`で登録する。時刻はそのページへ移った時刻（`navigation_time`）であり、入力した時刻ではない。フレーム（`chromium_session_frames`）は登録しない。時刻はナビゲーションの行と同じで、並べて返すと同じナビゲーションが繰り返し現れる
- URLから取り出した検索語（`chromium_url_search_terms`・`firefox_url_search_terms`）は`user_activity`と`web_activity`で登録する。行は訪問の行と同じ訪問であり、時刻も同じである。検索語は元のデータに無い解釈で、`engine`はどの規則に合ったかを示す（10.11節「URLから取り出した検索語」）
- URLの行（`chromium_urls`・`firefox_places`）は登録しない。`last_visit_time`は訪問の行が既に持つ時刻であり、並べて返すと同じ訪問が2回現れる。時刻軸を持たない`chromium_search_terms`・`firefox_input_history`も登録しない
- Chromiumのセッションのナビゲーション以外のコマンド（`chromium_session_commands`）は登録しない。大半の行（タブとウィンドウの対応、タブの位置等）は時刻を持たず、時刻を持つのはタブ・ウィンドウ・タブのグループ・分割したタブを閉じた時刻と、タブが最後にアクティブになった時刻だけであり、それらは`query_records`で`command`を指定して引く
- Local Storage・Session Storage（`chromium_local_storage`・`chromium_session_storage`）は登録しない。行はサイトが保存したキーと値であり、時刻を持つのはストレージキーごとの最後に書いた・開いた時刻（`chromium_local_storage`の`write_meta`・`access_meta`の行）だけである
- IndexedDB（`chromium_indexeddb`・`firefox_indexeddb`）と、拡張の保存領域と状態（`chromium_extension_storage`）は時刻軸を持たず、登録しない（`firefox_indexeddb`の時刻はデータベースの保守（バキューム）の時刻だけである）
- Service Worker（`chromium_service_workers`）は`web_activity`と`persistence`で登録する。Service Workerの登録はサイトがブラウザに残すバックグラウンドの仕組みであり、最後に更新を確かめた時刻はそのスコープへの訪問で進む
- 通知（`chromium_notifications`）は`user_activity`と`web_activity`で登録する。通知の`creation_time`は、Chromiumが通知を記録した時刻であり、ユーザーに表示した時刻とは限らない（表示を予約した通知は、`has_triggered`が0のあいだ表示されていない。10.11節「Chromiumの通知」）
- サイトの特徴（`chromium_site_characteristics`）は`web_activity`で登録する。`last_loaded`はそのホストのサイトが読み込まれた状態にあったことを最後に記録した時刻であり、訪問の痕跡になる。タブを閉じた時刻とは限らない（行はホスト名のMD5しか持たない）
- GCMの保存領域（`chromium_gcm_store`）は登録しない。時刻は登録の確認・有効期限・チェックインというブラウザの内部の動作であり、ユーザーやサイトの行為の時刻ではない
- 同期データのナビゲーション（`chromium_sync_navigations`）は`user_activity`と`web_activity`で登録する。`session_tag`が示す端末のタブの閲覧の記録であり、その端末はこの端末自身のことも同期した別の端末のこともある（時刻はその端末の時計による）
- 同期データのレコード（`chromium_sync_data`）は登録しない。大半の時刻は同期の記録を作った・変えた時刻であり、端末とタブの時刻、Webアプリの起動・インストールの時刻、検索エンジン・タブグループの時刻は`query_records`で`data_type`を指定して引く
- 共有protoデータベース（`chromium_shared_proto_db`）は`user_activity`・`web_activity`・`file_access`で登録する。`download_start_time`・`download_end_time`はダウンロードの開始・終了の時刻で、`History`から消えたダウンロードのものが残ることがある。`entry_create_time`・`entry_completion_time`はChromium自身が裏で行うダウンロードの時刻である（`client`で区別する）
- HTTPのキャッシュ（`chromium_cache`）は`web_activity`で登録する。エントリはブラウザが取得したリソースであり、要求・応答の時刻はその取得の時刻である（ページを開いた時刻とは限らず、画像・スクリプト等の副リソースを含む）
- コードキャッシュ（`chromium_code_cache`）とCache Storage（`chromium_cache_storage`）は`web_activity`で登録する。コードキャッシュの`response_time`はスクリプトを取得した応答の時刻、`last_used`はキャッシュを最後に使った時刻で、`origin_lock`のサイトがそのスクリプトを読み込んだ痕跡になる。Cache Storageの`entry_time`はサイトが`Cache` APIで応答を保存した時刻である（ユーザーの操作とは限らず、Service Workerが訪問の後で取得することもある）
- File Systemのフォルダとファイル（`chromium_file_system_entries`）は`web_activity`で登録する。時刻を持つのはフォルダだけで、サイトがその中でファイル・フォルダを作る・写す・移す・消した最後の時刻である（ファイルの行は時刻を持たない）。サイトの記録（`chromium_file_system_origins`）は時刻を持たず、登録しない
- ストレージのバケット（`chromium_storage_buckets`）は`web_activity`で登録する。`last_accessed`・`last_modified`はサイトがそのバケットの保存領域を使った時刻であり、どの保存の仕組みかは分からない
- アドレスバーのショートカット（`chromium_shortcuts`）は`user_activity`と`web_activity`で登録する。`last_access_time`は、ユーザーがアドレスバーに打った文字列の候補からそのURLを最後に選んだ時刻である
- ファビコンの画像（`chromium_favicon_bitmaps`）は`web_activity`で登録する。`last_updated`は、訪問で取得したアイコン（`ON_VISIT`）を書いた時刻であり、`last_requested`は訪問なしに必要なときに取得したアイコン（`ON_DEMAND`）を最後に使った時刻である。行が持つ`icon_url`は画像の場所で、CDN等の別のホストのこともあり、訪問したページではない。ページは`chromium_favicons`を`icon_id`で引くが、対応は訪問を意味するとは限らない（10.11節「Chromiumのファビコン」）
- DIPSのサイト（`chromium_dips_bounces`）は`user_activity`と`web_activity`で登録する。`*_user_activation_time`（古い版は`*_user_interaction_time`）は、そのサイトのページで利用者が操作した最初と最後の時刻である。DIPSのポップアップ（`chromium_dips_popups`）は`web_activity`で登録する
- 検索エンジン（`chromium_keywords`）は`web_activity`で登録する。`last_visited`はその検索エンジンを最後に使った時刻、`date_created`・`last_modified`は登録・変更の時刻である
- 住所（`chromium_addresses`・版112以前の`chromium_autofill_profiles`・版120以前のGoogle Paymentsの`chromium_server_addresses`）は`user_activity`と`web_activity`で登録する。`use_date`はフォームへ入力した時刻、`date_modified`は住所を保存・変更した時刻である（`chromium_addresses`の項目の値は`chromium_address_tokens`を`guid`で引く。`chromium_autofill_profiles`は氏名・メール・電話を行に持つ）。`chromium_server_addresses`は`date_modified`を持たない
- HSTSの記録（`chromium_transport_security`）は`web_activity`で登録する。`sts_observed`は、そのホストからHTTPSの応答で`Strict-Transport-Security`ヘッダーを最後に受け取った時刻（ファイルを書いた最後の時点まで）で、ページの中で読み込んだ別のホストを含む。`expiry`は期限であり行為の時刻ではない。`host`がnullの行は`host_hash`だけを持つ
- コンテンツ設定（`chromium_content_settings`）は`web_activity`、許可の操作（`chromium_permission_actions`）は`user_activity`と`web_activity`で登録する。`last_modified`は項目を最後に書いた時刻で、エンゲージメントやメタデータの種類はブラウザが自分で更新する。使用の時刻は`last_engagement_time`・`last_shortcut_launch_time`・`last_media_playback_time`（`setting`の中の値から取る）で、`expiration`は期限、`lifetime`は期間であり行為の時刻ではない。`setting`はJSONの文字列である。許可の操作の`permission_action`・`prompt_disposition`は番号のままで、名前は10.11節にある。許可の操作にサイトは無い
- アドレスバーの予測（`chromium_network_action_predictor`）・住所の項目（`chromium_address_tokens`）・Edgeの住所の拡張（`chromium_address_edge_extended`）・LSNGより前のFirefoxのLocal Storage（`firefox_webappsstore`）は時刻軸を持たず、登録しない。FirefoxのLocal Storage（`firefox_local_storage`）は登録しない。時刻はデータベースを整理した時刻だけである
- 版3以前のよく見るページ（`chromium_top_sites_thumbnails`）は`web_activity`で登録する。`last_updated`はChromiumがサムネイルの撮影の記録として書いた時刻、`last_forced`は固定したページを最後に固定した時刻である。`thumbnail`はJPEGの16進である（10.11節「Chromiumの版3以前のよく見るページ」）
- ページとアイコンの対応（`chromium_favicons`）・よく見るページ（`chromium_top_sites`）は時刻軸を持たず、登録しない。Firefoxのファビコン（`firefox_favicons`・`firefox_favicon_icons`）は登録しない。時刻はアイコンの有効期限（`expire_ms`）だけで、行為の時刻ではない
- Firefoxのセッションのファイル（`firefox_session_files`）は`user_activity`と`web_activity`で登録する。`start_time`はブラウザを起動してセッションが始まった時刻、`last_update`はFirefoxがそのファイルを書いた時刻（ブラウザが動いていた時刻）である
- Firefoxの許可（`firefox_permissions`）は`web_activity`で登録する。`modification_time`は許可を書いた時刻で、利用者が選んだもののほかFirefoxが自動で書いたものを含む。オリジンの操作（`firefox_origin_interactions`）は`user_activity`と`web_activity`で登録する。版13へ上げた時刻を書いた行は操作の時刻ではない（10.11節「Firefoxの許可」）
- 版7より前のFirefoxの許可（`firefox_host_permissions`）は`web_activity`で登録する。`host`はホスト名でありオリジンではない。版7・版8のファイルの行は、版7へ上げた時点の写しである（10.11節「Firefoxの版7より前の許可」）
- Firefox 25以前のダウンロード（`firefox_legacy_downloads`）は`user_activity`・`web_activity`・`file_access`で登録する。`start_time`・`end_time`はダウンロードの開始と終了の時刻である
- Firefox 3.5〜31のログイン（`firefox_signons`）は`firefox_logins`と同じく`web_activity`と`credential_access`で登録し、復号した列を持たない。削除したログイン（`firefox_signons_deleted_logins`）は`user_activity`と`credential_access`で登録する。`time_deleted`はログインを削除した時刻である。パスワードを保存しないサイト（`firefox_disabled_hosts`・`firefox_signons_disabled_hosts`）は時刻軸を持たず、登録しない
- Internet Explorerの`WebCacheV*.dat`のエントリ（`ie_webcache_entries`）と`index.dat`（`ie_index_dat`）は`user_activity`・`web_activity`・`file_access`で登録する。どちらも履歴・キャッシュ・ダウンロード・Cookieの索引の行が1つのCapabilityに混ざり、`container_name`（WebCache）・`source_file`（`index.dat`の場所）で区別する。`ie_webcache_entries`の`accessed_time`は最後に訪れた・使った時刻、`expiry_time`は期限である。`MSHist01…`のコンテナの`ModifiedTime`と日・週の履歴の`index.dat`の副の時刻は現地時刻で、時刻軸に載せず`local_modified_time`・`local_secondary_time`の文字列だけを持つ。`index.dat`のFATの日時（`*_fat`）も時差が分からず時刻軸に載らない。WebCacheの行の`browser`はnullで、IE・旧Edge・アプリの区別は`container_directory`・`partition_id`による。ダウンロードは`iedownload`のコンテナの行の`download_url`・`download_target_path`である
- IEのCookie（`ie_webcache_cookies`）・HSTS（`ie_webcache_hsts`）は`web_activity`で登録する。`rdomain`はドメインを逆順にした形（`com.bing.www`）であり、そのまま比べる。HSTSの`:version`の行は時刻を持たない
- FirefoxのHTTPのキャッシュ（`firefox_cache`）も同じ理由で`web_activity`で登録する。エントリのファイルの`last_fetched`は、ファイルに最後に書いた時点の値で、その後の取得（キャッシュから使ったこと）を含まないことがある。最新の値は索引の`index_last_fetched`である（`entries/`のファイルだけ。10.11節「Firefoxのキャッシュ」）

### タグ設定の整合性に関する注意

`registry_category_tags`（`config/mcp.yaml`）は`recmd.maps[].category`（`config/config.yaml`）で
実際に出力されうる`category`値をすべて網羅している必要がある。`docs/design/05-configuration.md`の
`recmd.maps`に定義された`category`が`registry_category_tags`側のキーとして存在しない場合、当該カテゴリの
レコードは`query_by_intent`のタグ解決から漏れる（`query_records`で`category`を直接指定すれば取得は可能だが、
intent経由では到達不能になる）。

この2つは別ファイルに置かれるため、`mcp-serve`起動時に両者の差分を検証し、不一致は
`E_CONFIG_CATEGORY_TAGS_MISMATCH`としてサーバを起動せず拒否する（警告に留めない）。検証規約は
`docs/design/05-configuration.md`「カテゴリ語彙の整合性検証」、検証観点は
`docs/design/14-quality-and-ops.md` 14.5節`RCM-008`を正本とする。`mcp-serve`を起動せずに確認する場合は
`validate-config`コマンドを用いる。

また、`registry_entries.category`にはセンチネル値`unknown`が格納される場合がある。`unknown`は
`registry_category_tags`に意図的にエントリを設けない（=どのintentからも解決されない）運用とする。
存在に気づくための可視化用途であり、intent経由の通常検索対象には含めない。

### intent定義

intentは`config/mcp.yaml`の`intents`で定義する（`docs/design/05-configuration.md`「タグメタデータ例」）。
`list_intents`はこの定義を`intent` / `description` / `required_tags`としてそのまま返し、
`query_by_intent`は`intent`の値で定義を引く。未知の値は`E_QUERY_INTENT_NOT_FOUND`。

```yaml
intents:
  program_execution:
    description: プログラム実行の痕跡。Prefetch・Amcache・レジストリの実行系カテゴリ等を横断する。SRUMは時刻が集計の記録の時刻か集計の区間の終わりであり、実行した時点ではないので含めない。Prefetchが無効・欠けたホストでも、query_recordsでsrum_app_resource_usage・srum_app_timelineを直接確かめられる
    required_tags: [execution]
```

`required_tags`は1つ以上とし、そのすべてを持つCapabilityまたは`registry_entries`カテゴリが少なくとも
1つ存在しなければならない。判定は下記の解決規則と同じであり、タグが別々のエンティティに散らばっている
だけの定義は通らない。どのエンティティにも解決されないintentは常に0件を返す定義であり、
起動時に`E_CONFIG_MCP_INVALID`で拒否する（同章「カテゴリ語彙の整合性検証」V7）。

### 解決アルゴリズム

1. `capability_tags`のうち、タグ集合が`required_tags`をすべて含むCapabilityを対象にする
2. `registry_category_tags`のうち、同じ条件を満たすカテゴリを対象にし、`registry_entries`へ
   `category`条件として内部適用する
3. 対象を`capability`単位でマージして返す

`required_tags`が複数ある場合はすべてを持つエンティティだけが一致する（AND）。1つでも持てば一致とする
読み方は、タグを足すほど対象が広がる定義になり、`required`の名に反する。

呼び出し側は`registry_entries`の`category`を指定しなくてよい。

### 時刻条件と`source`

`from` / `to`は、intentが解決した各Capabilityへ次のとおり適用する。

| Capability                                    | 扱い                                                                                                                                       |
| --------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| 時刻軸を持つ（`docs/mcp/08`「`time_field`」） | `time_field`に対する`gte` / `lte`として適用する                                                                                            |
| 時刻軸を持たない（`vol_windows_malware_malfind`等） | 時刻条件なしで含める。そのページにその行を含めた場合だけ`W_QUERY_TIME_FILTER_NOT_APPLIED`を`warnings[]`へ1回返す                                           |

この規則は`query_by_intent`に限る。`query_records`は時刻軸を持たないCapabilityへの`from` / `to`を
`E_QUERY_FILTER_UNSUPPORTED`で拒否し、`mft_entries`には代替として`file_timeline`を示す（`docs/mcp/08`
「専用パラメータとの関係」）。

intentは複数のCapabilityを束ねるため、一部が時刻軸を持たないだけで呼び出し全体を拒否すれば、
`program_execution`（`vol_windows_malware_malfind`を含む）に時刻範囲を付ける呼び出しが成立しない。逆に、時刻軸を持たない
Capabilityを黙って除外すれば、その証跡が範囲指定の結果から消える。そこで条件を持てるものには適用し、
持てないものは条件なしで返したことを警告で明示する。

`order=time` / `time_desc`でも、時刻軸を持たないCapabilityは時刻NULLとして扱い
（昇順で末尾・降順で先頭）、拒否しない。

`source`は、省略時はCapabilityごとの既定ソース（`mcp.primary_source`。未設定なら全ソース）、`all`は全ソース、
ソース名はそのソースを持つCapabilityにだけ適用する（持たないCapabilityは結果に現れない）。解決対象のどの
Capabilityにも存在しない名前は`E_QUERY_INVALID_PARAM`とし、`details.available_sources`へ有効な値を含める。

### 結果形状

異種Capabilityを返すため、各要素に`capability`を必須で含める。レコード本体は`record`へ格納する。
`record`のキーは`_host_id`・`_artifact_id`・`_source`・`_ref`と当該Capabilityの`default_fields`
（`docs/mcp/08-capability-query-profile.md`）と、パターンAのCapabilityではその行を識別する列（本章「行を識別する列」）の和であり、`fields`を受け付けないため常にこの射影である。行のストアに無い既定列はキーごと除く（本章「フィールドの射影」）。
`registry_entries`の値データは`details`にあり既定射影に含まれないため、`query_records`で
`fields`に`details`を明示指定して取得する。

```json
{
  "content_trust": "untrusted_evidence",
  "items": [
    {
      "capability": "prefetch_execution",
      "record": {
        "_host_id": "DC01",
        "_artifact_id": "prefetch-001",
        "_source": "atoami.runners.prefetch.scca.SccaPrefetchRunner",
        "_ref": "r2:IR-2024-001/DC01/prefetch-001/prefetch_execution/SccaPrefetchRunner/1/1/97be2696633e",
        "timestamp": "2024-01-15T09:00:00Z",
        "time_kind": "last_run",
        "executable_name": "POWERSHELL.EXE",
        "detected_full_path": "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
        "run_count": 12,
        "size": 51234
      }
    },
    {
      "capability": "registry_entries",
      "record": {
        "_host_id": "DC01",
        "_artifact_id": "reg-001",
        "_source": "atoami.runners.registry.recmd.RECmdRunner",
        "_ref": "r2:IR-2024-001/DC01/reg-001/registry_entries/RECmdRunner/1/-/97be2696633e",
        "timestamp": "2024-01-15T09:01:00Z",
        "time_kind": "key_last_write_timestamp",
        "category": "execution",
        "sub_category": "Run",
        "hive_type": "Software",
        "key_path": "Microsoft/Windows/CurrentVersion/Run",
        "value_name": "PowerShellProfile"
      }
    }
  ],
  "page": { "limit": 20, "next_cursor": null },
  "warnings": ["W_QUERY_FIELDS_OMITTED"]
}
```

## ソート契約

**取得系ツールの並び順は常に全順序でなければならない。** 同順のレコードが存在すると、
ページ境界でどちらを先に返すかがSQLiteの実行計画次第になり、`limit`で切ったときに
同一レコードの重複と欠落が同時に発生する。DFIRの取得経路では、この欠落が
「その痕跡は存在しなかった」という結論になる。

### 全順序キー

Capabilityごとの全順序キーを次の規則で導出する。

1. `_host_id`、`_artifact_id`、`_source`（provenance。この3つで参照先ストアと系統が一意に決まる）
2. 当該CapabilityのUNIQUE制約カラムのうち、1に現れないもの（`docs/design/10-normalized-schema.md`）
3. `records.id`（パターンBでは親テーブルの`id`、続いて`records.id`。子の無い親の行では`records.id`がnullで、親1つにつき1行だけなので親の`id`で順序が決まる）

3を無条件に付けるのは、2だけでは全順序にならないCapabilityが実在するためである。UNIQUE制約を
持たないCapabilityがあり、制約を持つCapabilityでもnull許容カラムを含むものは
SQLiteがUNIQUEインデックス上のnullを互いに異なる値として扱うため（10章）、同じキー値の行が複数存在しうる。
`registry_entries`の`timestamp`がnullのレコードがその例である。

`id`はストア内で一意なサロゲートキーである。1が参照先ストアを確定させるため、`id`の比較は
常に同一ストア内で閉じ、ケース全体でも全順序が成立する。

全順序キーに現れるnull許容カラムは、昇順ではnullを先頭に置く（SQLiteの既定）。`time` / `time_desc`の時刻だけは
次節のとおり逆になる。

`registry_entries`に`category`昇順を追加する旧規約は廃止する。`category`はUNIQUEキーに含まれず
同順を解消しないため、全順序キーとしては働かない。カテゴリでまとめて読みたい場合は
`category`フィルタで絞り込む。

### 順序の選択

| 値                   | 並び順                                                          |
| -------------------- | --------------------------------------------------------------- |
| `provenance`（既定） | 全順序キーをそのまま昇順                                        |
| `time`               | 当該Capabilityの時刻カラム、続いて全順序キー                    |
| `time_desc`          | 同上を降順                                                      |

`time` / `time_desc`は時刻カラムを持つCapabilityでのみ受理する。`mft_entries`のように独立した
時刻カラムを複数持ち、どれを代表とするか設計が選べないCapabilityも受理しない。
持たないCapabilityへ指定した場合は`E_QUERY_FILTER_UNSUPPORTED`とする。時刻がnullのレコードは
昇順で末尾、降順で先頭に置く（NULLS LAST / NULLS FIRST）。時刻の欠損は「古い」ことを意味しないため、
nullを最小値として扱わない。

`query_by_intent`は異種Capabilityを混在させるため、全順序キーの先頭に`capability`を置く。

`summarize_records`は集約行を返すため、`order_by`（`count` / `first_seen` / `last_seen`）に続けて
`group_by`のカラム順で昇順のタイブレークを行う。`group_by`の組はグループごとに一意であるため
これで全順序となる。nullを含む軸は昇順で末尾に置く。

### 複数ストアの併合

`query_records` / `query_by_intent` / `summarize_records`は、参加ストア（`<host_id>/<artifact_id>/<capability>/normalized.sqlite`）
ごとに同じ条件のSQLを発行し、結果をサーバ側で併合する。ストアを`ATTACH`で1つの接続へ束ねる方式も、
第2のクエリエンジンも用いない（`docs/adr/0025-merge-per-store-queries-in-python.md`）。

| 取得                                        | ストアごとに発行するSQL                                                                                                     | 併合                                                                                                                                                   |
| ------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 本文（`query_records` / `query_by_intent`） | 同じ`where`・`from` / `to`・`source`条件、全順序キーによる`ORDER BY`、カーソル位置より後を選ぶkeyset述語、`LIMIT limit + 1` | 全順序キーで整列併合し、先頭`limit`行を返す。併合列に`limit + 1`行目があれば継続カーソルを発行し、無ければ`null`。keyset位置は返した最終行の全順序キー |
| `count_only`                                | `COUNT(*)`と`_source`別（`registry_entries`は`category`別も）の件数                                                         | 合計。内訳はキーごとに合算                                                                                                                             |
| `summarize_records`                         | `group_by`の組ごとの`COUNT(*)`・`MIN(time_field)`・`MAX(time_field)`                                                        | 組ごとに件数を合算し、`first_seen`は最小、`last_seen`は最大を取る。`by_source`も同様。併合後に「ソート契約」の順序で並べ、keysetでページを切る         |

`order=provenance`では全順序キーの先頭が`_host_id`・`_artifact_id`であるため、併合はストアを
その順に読み切る形へ退化する。`order=time` / `time_desc`ではストア間で行が交互に現れ、各ストアの
時刻索引（`docs/design/10-normalized-schema.md`「共通規約」）によってストアごとのSQLは
カーソル位置からの範囲走査になり、時刻が同値の行だけを後続のキーで並べ替える。1ページで読む行数は
高々`(limit + 1) × 参加ストア数`、併合が消費する行数は高々`limit + 1 + 参加ストア数`である。

時刻がnullの行（`registry_entries`等）は、時刻を持つ行とは別のSQL（`IS NULL`で選び、残りのキーで並べる）で
取り、昇順では末尾、降順では先頭に付ける。1文の`ORDER BY ... NULLS LAST`はSQLiteが時刻索引を使わず
全行を並べ替えるためである。

**`query_by_intent`の横断時刻順（`order=time` / `time_desc`）は、全Capabilityをエポックミリ秒で比較する。**
時刻軸を持つCapabilityはすべて`*_unix_ms`を併記するため、その列（`records_time_<capability>`が索引する列。10章「共通規約」）で
そのまま並べ、各ストアは時刻索引から範囲走査し、同時刻の行だけを並べ替える。

各ストアが`limit + 1`行を取るのは、続きの有無を判定するためである。`limit`行ちょうどで切ると、
併合後に`limit`行返した時点で「次がある」か「これで全件」かを決められず、追加の問い合わせを要する。

`summarize_records`だけは、並び順が併合後にしか決まらないため、当該条件の全グループをリクエストごとに
実体化する。`summarizable_fields`は`timestamp`・識別子・オフセット等を除外するが
（`docs/mcp/08-capability-query-profile.md`）、`src_ip`・`key_path`・`detected_full_path`のように
実ケースでレコード数に近い種類を取りうる軸は残り、複数軸の組み合わせではさらに増える。そこで
併合後のグループ数に`mcp.summarize.max_groups`（`docs/design/05-configuration.md`）の上限を置き、
超過した場合は`E_QUERY_TOO_MANY_GROUPS`で拒否する（`docs/adr/0026-bound-summarize-by-group-cap-and-per-process-serialization.md`）。
`details`には`max_groups`と、`where`・`from` / `to`で絞るか`group_by`の軸を減らす旨を含める。
上位だけを返して切り詰める扱いは採らない。
残りのグループが黙って消え、集計として読まれるためである。`min_count`は併合後にしか適用できない
（あるストアで閾値未満のグループが併合後に超えうる）ため、上限の回避には使えない。

**`max_groups`が抑えるのはサーバが保持し、並べ替え、返す量であり、各ストアの`GROUP BY`の費用ではない。**
SQLiteは`GROUP BY`の最初の行を返す前に、条件に一致する行をすべて走査して集約キー順の一時B-treeへ
入れる。その時点でサーバはまだグループ数を知らないため、超過は集約が終わってから分かる。一時B-treeの
大きさはグループ数ではなく**一致した行数**に比例し、`max_groups`では抑えられない。

この一時領域に対する上限は次のとおり定める。

- **1つのサーバプロセスが同時に実行する集約SQLは常に1つとする。** ストア間だけでなくリクエスト間でも
  直列化し、同じプロセスに同時に届いた`summarize_records`は順に処理する。したがってプロセス1つあたりの
  一時領域の同時使用量は、最大でも1ストアの一致行の射影（集約キーと時刻列）を超えない。ストアは既に
  ディスク上にある以上、この量はケースの解析結果より大きくならない
- プロセス間は直列化しない。stdioはクライアントごとに1プロセスであり（`docs/mcp/01-api-overview.md`
  「トランスポート」）、システム全体の同時使用量は**最大ストアの一致行の射影 × 同時に稼働する
  サーバプロセス数**まで増える。プロセス間の相互排他にはロックファイルが要り、読み手にロックを持たせない
  という参照系の原則（本章「読み取り区間の観測プロトコル」）と、残留ロックの回収という新しい
  失敗モードを読み取り経路へ持ち込む。集約の同時数を制限する価値がその複雑さに見合わないため、
  上限はプロセス数に比例する運用制約として置く
- 読み取り接続は`PRAGMA temp_store = FILE`を明示し、一時B-treeをメモリではなくOSの一時ディレクトリへ
  置く。ビルド既定（`SQLITE_TEMP_STORE`）に委ねると、環境によってはRAMへ置かれる
- 一時ディレクトリの容量は運用上の制約であり、最大のストアの`records`に同時に稼働させるサーバプロセス数を
  掛けた大きさを要する（`docs/design/05-configuration.md`「MCPサーバー設定」）。容量不足はSQLiteの
  書き込み失敗（`SQLITE_FULL`）として現れ、当該リクエストと、満杯の間に一時領域を要した他のリクエストが
  `E_DISK_FULL`（`details.location`は`temp`）で失敗する（`docs/mcp/03-error-model.md`「資源」）。ストアは損なわない

走査そのものは索引の無い`where`を伴う`query_records`や`count_only`が各ストアで行う全走査と同じ費用の
階級であり、読み取り系に実行時間の上限を置かない方針はこの費用にも適用する。1ストアの一致行を
上回らない一時領域の消費を避けるには、集約をサーバ側で1行ずつ行いグループ数の超過で即座に打ち切る
方式が要るが、初版では採らない（`docs/mcp/05-open-issues.md`「集約の早期打ち切り」）。

`ATTACH`を用いないのは、SQLiteが1接続に束ねられるデータベース数をコンパイル時の既定で10に制限し、
Python同梱のSQLiteではこれを引き上げられないためである。1ケースのアーティファクト数は容易にこれを超える。

## ページング契約

- `limit`件を上限として返す。`query_records`・`query_by_intent`・`get_adhoc_result`は、応答の大きさの上限でそれより前にページを終えることがある（本章「応答の大きさ」）
- 本文の取得では、追加データがある場合のみ`page.next_cursor`に**継続カーソル**を返す。
  `null`は「この結果で全件である」ことを表す
- `query_records`の`count_only: true`は本文を返さず、全件を表明する機会が無い。この応答の
  `page.next_cursor`は続きではなく入口であり、件数によらず常に**先頭カーソル**を返す
  （本章「件数のみの取得」）。`next_cursor: null`を「全件」と読んでよいのは本文の取得だけである
- `cursor`が復号できない、または正規化済みクエリ・`schema_version`と一致しない場合は
  `E_QUERY_CURSOR_INVALID`。`details`でどちらかと、食い違った引数を示す（本章「カーソルが束縛するもの」）。カーソルに有効期限は無い。使えなくなる条件は束縛したストアの世代が
  変わったことだけであり、それは`E_QUERY_STORE_CHANGED`として現れる。時刻を基準にした失効は、
  変化していないストアのカーソルを捨てさせるか、変化したストアのカーソルを期限内として通すかの
  どちらかにしかならない。例外はサーバが発行しない形になったカーソルで、長い引数の値をそのまま持つ旧い形（本章「カーソルが束縛するもの」）は、ストアと引数が同じでも`undecodable`になる
- カーソルは不透明な文字列として扱い、呼び出し側が内容を解釈しない。署名は付けない。カーソルが運ぶのは
  呼び出し側が自分で指定できる条件と、指紋の照合値だけである。改変して得られるのは別の正当な要求か、
  `E_QUERY_CURSOR_INVALID` / `E_QUERY_STORE_CHANGED`のいずれかであり、認証を持たないstdio・
  ループバック限定のサーバ（`docs/mcp/01-api-overview.md`「トランスポート」）で守るべきものが無い
- カーソルはkeyset方式とする。全順序キーの最終行の値を保持し、OFFSETは用いない。
  2種類のカーソルと受理する組み合わせは本章「カーソルの種類と受理」に定める

### カーソルが束縛するもの

**カーソルは行位置だけでなく、その位置を意味あるものにしている前提すべてを束縛する。**
`normalized.sqlite`はアーティファクト×Capability単位に分かれた独立ファイルであり
（`docs/design/09-result-store.md`）、MCPの1回の取得は複数のストアを個別に開いて束ねる。
WALが与える読み取りスナップショットは1接続1トランザクション内でしか成立せず、
**複数ストアにまたがるスナップショットも、ツール呼び出しをまたぐスナップショットも存在しない。**
解析・抽出・差し替えは`run`中も進行するため、ページ間でストアが書き換わりうる。

カーソルへ次を含める。

| 要素                     | 内容                                                                                                                                         |
| ------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------- |
| 正規化済みクエリ         | Capability、ケース/ホスト/アーティファクト、`source`選択、`from`/`to`、カテゴリ条件、その他のフィルタ、`order`。結果集合を決めるすべての入力 |
| `schema_version`         | 正規化スキーマのバージョン（`list_capabilities`が返す値）                                                                                    |
| 参加ストアの世代指紋     | 次節                                                                                                                                         |
| keyset位置               | 直前のページ最終行の全順序キー値。`count_only`が返す先頭カーソルは持たない（結果集合の先頭）                                                 |

`fields`・`limit`・`count_only`・`max_value_chars`・`value_offset`・`max_array_items`・`array_offset`は結果集合を変えないため束縛しない。ページごとに射影や件数・値の長さを変えられ、
先頭カーソルで本文を読める。`count_only`を束縛しないことは、
カーソルと併用できることを意味しない。受理する組は次節が定める。

正規化済みクエリが一致しないカーソルは`E_QUERY_CURSOR_INVALID`とする。カーソルだけを持ち回って
条件を変えると、別の結果集合の途中位置から読み出すことになる。

正規化済みクエリは、束縛する引数の名前ごとに、その引数を正規化した値で持つ。`from` / `to`・カテゴリ条件は`where`とは別の引数として持つ。正規化で同じになる違い（`where`の条件の順序、大文字小文字を区別しない値の綴り、整数に等しい小数（`6.0`・`1e20`）と整数の違い等）は一致とみなす。数の違いは照合とハッシュでそろえる（下の段落）。

**長い値はハッシュで束縛する（ADR-0223）。** 引数ごとに、正規化した値をJSON（区切りに空白を入れず、非ASCII文字をエスケープせず、オブジェクトのキーを並べ替え、対のないサロゲートは3バイトにする）のUTF-8にした大きさが256バイトを超えれば、カーソルは値の代わりにそのバイト列のSHA-256（パディングの無いbase64url）を持つ。256バイト以下の値はそのまま持つ。値は`query`に、ハッシュは`query`とは別の`digests`に、どちらも引数の名前をキーにして置くので、ハッシュと同じ形の値をハッシュと取り違えない。`digests`は中身があるときだけ持つ。照合は引数ごとに行い、カーソルが値を持つ引数は今の呼び出しの値と、ハッシュを持つ引数は今の値のハッシュと比べる（今の値の長さは問わない）。比べる前にもハッシュを取る前にも、整数に等しい小数は整数にし、`where`の配列の値はその後で並べ直す。大きさの判定とカーソルが持つ値には、この変換をしない。`query`に256バイトを超える値を持つカーソルはサーバが発行しない形なので`undecodable`とする（この規則より前に発行した、長い値を持つカーソルを含む）。この判定は復号の一部であり、ジョブの状態など、ほかの確認より先に返す。カーソルを返すすべてのツールで共通とする。

`E_QUERY_CURSOR_INVALID`の`details`には、呼び出し側が次の1手を決められるよう次を含める。カーソルを返すすべてのツール（`query_records`・`query_by_intent`・`summarize_records`・`search_strings`・`list_*`・`get_adhoc_result`）で共通とする（ADR-0177）。

| `details.reason` | 意味 | 併せて含めるもの |
| --- | --- | --- |
| `undecodable` | 復号できない、または形が不正（改変されたものを含む） | なし |
| `other_tool` | 別のツールが発行したカーソル | なし |
| `schema_version` | 正規化スキーマの版が違う | なし |
| `case_generation` | 調査記録（`get_investigation_record`）のカーソルが、削除して作り直す前のケースの世代のもの | なし（`details.reason`だけ） |
| `arguments_differ` | 同じツールの、別の問い合わせのカーソル | `mismatched_arguments`: 発行したときと正規化した値が違う引数の名前（片方にだけある引数を含む）。昇順の配列 |

`mismatched_arguments`は名前だけを返し、値は返さない。呼び出し側は自分の前の呼び出しを知っている。メッセージは、カーソルが発行した呼び出しの続きを読むものであること、同じ引数で呼び直すか、カーソルを外して新しく始めることを書く。束縛しない引数（`fields`・`limit`・`count_only`・`max_value_chars`・`value_offset`・`max_array_items`・`array_offset`）は照合しないので、ここには現れない。

### カーソルの種類と受理

カーソルは2種類あり、どちらも前節の束縛を持つ。違いはkeyset位置の有無だけである。

| 種類         | keyset位置 | 発行する取得                       | 読み始める位置   |
| ------------ | ---------- | ---------------------------------- | ---------------- |
| 継続カーソル | 持つ       | 本文の取得。追加データがある場合   | 直前のページの次 |
| 先頭カーソル | 持たない   | `count_only: true`。件数0でも      | 結果集合の先頭   |

`query_records`の1回の呼び出しは、`cursor`の種類と`count_only`の組で次のいずれか1つになる。
表に無い遷移は存在しない。

| `cursor`     | `count_only` | 動作                                                               | `page.next_cursor`                             |
| ------------ | ------------ | ------------------------------------------------------------------ | ---------------------------------------------- |
| なし         | `false`      | 独立した本文の取得。先頭から読む                                   | 追加データがあれば継続カーソル。無ければ`null` |
| なし         | `true`       | 独立した数え上げ                                                   | 先頭カーソル                                   |
| 先頭カーソル | `false`      | 束縛した世代で本文を先頭から読む                                   | 追加データがあれば継続カーソル。無ければ`null` |
| 先頭カーソル | `true`       | **`E_QUERY_INVALID_PARAM`**                                        | —                                              |
| 継続カーソル | `false`      | 束縛した世代で続きを読む                                           | 追加データがあれば継続カーソル。無ければ`null` |
| 継続カーソル | `true`       | **`E_QUERY_INVALID_PARAM`**                                        | —                                              |

`count_only: true`とカーソルの組は種類によらず受理しない。継続カーソルは途中位置からの件数を定義しない。
位置を無視して全体を数えれば`cursor`が黙って捨てられ、位置から先だけを数えれば同じ`count`が
呼び出しごとに別の量を表す（`docs/adr/0023-reject-continuation-cursor-with-count-only.md`）。
先頭カーソルは、数え直しを受理すると、応答の`next_cursor`を`count_only`のまま渡し続ける呼び出しが
同じ応答を返し続けて終わらない（`docs/adr/0245-reject-a-start-cursor-with-count-only.md`）。
件数が要るなら`cursor`を外し、本文が要るなら`count_only`を外して読む。エラーの`details`には
`field: "count_only"`と、カーソルの種類として`cursor_kind: "start"`または`"continuation"`を含め、
呼び出し側がどちらを外すかを選べるようにする（`docs/mcp/03-error-model.md`）。

カーソルを伴う取得の検証は次の順で行い、最初に失敗した段階のエラーを返す。

1. 復号と、正規化済みクエリ・`schema_version`の一致: `E_QUERY_CURSOR_INVALID`
2. 種類と`count_only`の組: `E_QUERY_INVALID_PARAM`
3. 書き込みスコープとの交差: `E_QUERY_LOCK_UNREADABLE` / `E_QUERY_STORE_BUSY`
4. 読み取り区間の観測と、束縛した世代指紋との一致: `E_QUERY_STORE_CHANGED`

**`registry_entries`のパターンB化（ADR-0187）と継続カーソル。** `registry_entries`の全順序キーの位置が変わる（出所の順序の7要素から、パターンBの5要素へ）。正規化スキーマの版（`schema_version`）は上げない。位置の形が合わない変更前のカーソル（`query_records`の`registry_entries`の継続カーソル等）は、ほかの不正なカーソルと同じく`E_QUERY_CURSOR_INVALID`で拒否される。位置の形が変わらないカーソル（`summarize_records`の継続カーソル等）は通常のカーソルの検査に従う。呼び出し側は先頭から取り直す。旧い配置のストアの扱いは本章では定めない（アップグレードの後、ケースを再解析してから読む。ADR-0187）。M2だけの変更（射影）は位置を変えないので、継続カーソルをそのまま受け付ける。

1と2は要求だけで決まり、ストアを開く前に返す。ストアが変化していても、組み合わせの誤りは
組み合わせの誤りとして報告する。3と4は本章「読み取り区間の観測プロトコル」の手順そのものであり、
先頭カーソルにも継続カーソルにも同じ規則を適用する。

**`E_QUERY_STORE_BUSY`はカーソルを無効にしない。** 交差が消えた後に同じカーソルで再開でき、
その時点でストアが実際に変わっていれば4で`E_QUERY_STORE_CHANGED`になる。したがって
`E_QUERY_STORE_CHANGED`の意味は「ストアが変わった」だけであり、実行中であることを表さない。

### 書き込みが起こりうる間はカーソルを発行しない

**カーソルの安全性は、指紋が変化を検出できることではなく、跨ぐ区間に書き込みが起こりえないことで担保する。**

`normalized.sqlite`への書き込みは、必ずケース実行ロック（`run.lock`）の保持下で起こる。
ケースの状態を変更する操作は開始前にロックを取得し、完了時に解放する
（`docs/design/07-job-scheduler.md`「ケース実行ロック」）。`run`・`reanalyze`・`extract`・
`replace-artifact`・`delete-*`のいずれも例外ではない。ロックはさらに、保持者が書きうるホストの集合を
`write_hosts`として公開し、保持者はその外側のストアを書かない。書く前にホストを載せ、最後の書き込みの
後に外す（同章「書き込みスコープ」）。したがって次が成立する。

> **ロックが保持されていない区間には、正規化ストアへの書き込みは1件も起こらない。ロックが保持されて
> いても、その`write_hosts`に含まれないホストのストアへの書き込みは1件も起こらない。**

### 書き込みスコープとの交差

`query_records` / `query_by_intent` / `summarize_records`は、取得の前後でロックを観測し、
参加ストアが保持者の`write_hosts`と交差する場合は`E_QUERY_STORE_BUSY`で拒否する。
ロックが保持されているとき、次のいずれかが真なら交差とする。ロックが無ければ交差しない。

- `write_hosts`が欠落している
- `write_hosts`が空でなく、クエリが`host_id`を持たない（ケース全体を参加ストアとする）
- クエリの`host_id`が`write_hosts`に含まれる

`details`には`operation_id`・`operation`・`write_hosts`・`retry_after_operation: true`を含める。
`write_hosts`を返すのは、`host_id`を持たない取得を絞り込ませるためである。
`restart_from_first_page`は含めない。カーソルは無効になっておらず、交差が消えた後に同じカーソルで再開できる
（本章「カーソルの種類と受理」）。

**ロックが存在するが読めない場合は`E_QUERY_LOCK_UNREADABLE`とする。** 書き込みスコープを判定できないため
取得は拒否するが、`E_QUERY_STORE_BUSY`にはしない。保持者を復元できない以上、`operation_id`・`operation`・
`write_hosts`を返せず、その操作が現に走っているのか、異常終了で残留したロックなのかも分からないため、
「操作の完了を待て」という`retry_after_operation`が成り立たない。`details`には`case_id`と
`required_operation: "operator_intervention"`を含める。`unlock`を指示しないのは、`unlock`が
「保持者が停止済みであることを確認した後」にだけ使える操作であり（`docs/design/11-entrypoints.md` 11.1節）、
読めないロックではその確認に要る保持者情報が得られないためである。稼働中の書き手が居るかどうかは
解析ホスト上で調査者が確かめる（`status`、プロセスの有無）ほかなく、居ないと確かめた後の解除手段が
`unlock`である。MCPは`unlock`を公開せず、判断も代行しない。読めないロックを保持中として扱う規則自体は
7章と同じであり、異なるのは呼び出し側へ返す次の一手だけである。

拒否は`limit`によらず無条件とする。1ページだけ返して`next_cursor: null`とすると、呼び出し側には
それが全件なのか打ち切りなのか区別できず、「証拠が無かった」という誤読を生む。1ページに収まる結果を
「確定していない」と表明して返す扱いも採らない。確定していない件数や本文は調査の根拠にならず、
確定した結果は交差が消えれば同じ呼び出しで得られる。

対象は正規化ストアを読むツールに限る。`list_cases` / `list_hosts` / `list_artifacts`はそれぞれ
可視ケース集合の世代・`case.yaml`の`updated_at`を束縛し（本章「ケース発見のページング」・
`docs/mcp/07-tool-catalog.md`「ケース目録のページング」）、`get_case_status` / `get_operation_status`と
証拠参照系は正規化ストアを読まない。拒否はケース単位であり、他ケースへの取得は影響を受けない。

ホストa・b・cを登録した直後のケース全体の`run`で、aの解析が先に終わった場合の挙動は次のとおり。

| 時点                                                         | `host_id=a`              | `host_id`なし                                       |
| ------------------------------------------------------------ | ------------------------ | --------------------------------------------------- |
| `run`の予約からスキップ判定の完了まで（`write_hosts`未公開） | `E_QUERY_STORE_BUSY`     | `E_QUERY_STORE_BUSY`                                |
| 判定完了からaの最後のタスクの反映まで                        | `E_QUERY_STORE_BUSY`     | `E_QUERY_STORE_BUSY`                                |
| aの最後のタスクを`_meta.json`・`status.json`へ反映した後     | 通す。カーソルも発行する | `E_QUERY_STORE_BUSY`（`details.write_hosts`はb・c） |
| `run`の終了後                                                | 通す                     | 通す                                                |
| bに対する`extract`の実行中                                   | 通す                     | 通す                                                |

`extract`・`add-host`・`add-artifact`・`prune-extracted`・`verify-artifact`は`write_hosts: []`で保持し、予約の時点から`[]`を公開する
（`docs/design/07-job-scheduler.md`「書き込みスコープ」、ADR-0270）。数十分に及ぶ抽出の最中も、ワーカーの起動から引き継ぎまでの間も、
ケース全体を調べられる。`replace-artifact`・`delete-host`・`delete-artifact`は
対象ホストだけを載せる。

### 読み取り区間の観測プロトコル

**MCPの参照系はケース実行ロックを取得しない。** 60分規模の`run`と読み取りが相互に待つ状態を作らない
ためである。したがって「取得時点で交差していない」という**1回の観測**は、
読み取りの前後を通じて書き込みが起こらなかったことを意味しない。

さらに、**1回の取得が複数ストアを読む場合、その読み取りは原子的ではない。** `query_records`は
`host_id`・`artifact_id`を省略できるため、1回の呼び出しが`<host_id>/<artifact_id>/<capability>/`
単位のSQLiteファイルを順に開く。WALのスナップショットが一貫を保証するのは1ファイルの中だけであり、
ストアAを読み終えてからストアBを開くまでの間に書き込みが起こりうる。

そこで、**ロックの観測と完全な指紋の採取を読み取りの前後で行い、いずれも変化していないことを確認する**。
指紋の構成は次節に定める。

1. ロックを観測する。読めなければ`E_QUERY_LOCK_UNREADABLE`、交差していれば`E_QUERY_STORE_BUSY`
2. 参加ストア集合を確定し、指紋F₁を取る。カーソルを伴う取得では、F₁が束縛した指紋と一致しなければ
   `E_QUERY_STORE_CHANGED`（`detected_at: page_boundary`）
3. 全ストアを読む
4. ロックを観測する。読めなければ`E_QUERY_LOCK_UNREADABLE`、交差していれば`E_QUERY_STORE_BUSY`。読み取り中に開始した操作をここで捕まえる
5. 同じ集合について指紋F₂を取る。F₂ ≠ F₁なら`E_QUERY_STORE_CHANGED`（`detected_at: read_interval`）
6. 結果を返す。超過時は継続カーソルを、`count_only`なら先頭カーソルを発行する

両端で交差せず、F₁ = F₂である根拠は次のとおり。コミット済みのストア書き込みは、それを可視にした
コミットと同じコミットでストア世代カウンタを進める（次節）ため、行が変わってカウンタだけが据え置かれる
経路は無い。**完了マーカーが動いたかどうかは根拠にしない。** `_meta.json`の同期に失敗した操作
（`E_META_SYNC_FAILED`）はマーカーを動かさずに終わるが、その書き込みもカウンタには現れる。
完了状態の遷移は`_meta.json`と`runners[]`に、ストアの増減は参加ストア集合に現れる。いずれの痕跡も
無い以上、この区間に書き込みは1件も起こっていない。ページは単一世代であり、カーソルを跨がせても安全である。

F₁ ≠ F₂は、区間内で操作が**始まって終わった**ことを表す。読み取りの前半と後半が異なる世代を見ている
可能性があり、**そのページ自体が混ざっている**。カーソルを発行しないだけでは足りず、ページを返さない。
手順4で交差を観測した場合も同じくページを返さない。読み終えた後に始まった操作であればページ自体は
単一世代だが、その続きを読むカーソルは発行できず、`next_cursor: null`は全件を意味してしまう。

**「読み取り前に1回だけ確認する」では足りない理由がここにある。** 読み取りを始めた時点で
交差していなくても、その直後に開始した操作は、読み終える頃には完了しているかもしれない。
そのとき最後に取った指紋だけをカーソルへ束縛すると、**混ざったページを、変化後の世代の正しい
続きであるかのように束縛する**ことになる。継続ページは指紋一致で通り、1ページ目の欠落は
どこにも現れない。

ロックの観測を指紋の比較より前に置くのは、指紋が実行中の操作の内部で進む書き込みを1件ずつ追跡する
手段ではないためである（次節）。交差する区間については指紋の一致を根拠にせず、比較に進まない。

`count_only`にも同じプロトコルを適用する。件数だけを返す場合も複数ストアを合算するため、
合算の途中で世代が変われば「実際には存在しない合計」を返すことになる。数えた件数には常に
先頭カーソルを添え、本文がその世代を読むための入口とする（本章「件数のみの取得」）。

### 行の参照（`_ref`）

`query_records`・`query_by_intent`の各行は`_ref`を持つ。行を、ファイルを読むアドホックのツールの入力として渡すための不透明な文字列である（形は`r2:<case>/<host>/<artifact>/<capability>/<ソースのクラス名>/<行のid>/<子のid、無ければ->/<世代指紋>`。項目の`%`と`/`は`%25`・`%2F`にする。呼び出し側は解釈しない）（`docs/mcp/06-evidence-access.md`「入力の参照（`input_ref`）」、ADR-0201）。

- `_ref`は、行のケース・ホスト・アーティファクト・Capability・ソース・行の`id`（パターンBでは親の`id`と子の`records.id`）と、その行を読んだときの当該ストアの世代指紋（次節）を持つ。世代指紋はケースを識別する値を含まないため、ケースは`_ref`が自ら持つ
- 呼び出し側は内容を解釈しない。署名は付けない（カーソルと同じ理由。本章「カーソル」）。改変して得られるのは、呼び出し側が自分で問い合わせられた別の行か、解決できない参照である
- 解決するとき（`input_ref`の受理とジョブの実行）に、そのストアの今の世代指紋と照合する。違えば、再解析等で行が入れ替わりうるため解決せず、`E_ADHOC_REF_INVALID`（`details.reason: stale`）とする。呼び出し側は問い合わせ直して新しい`_ref`を得る
- ジョブの実行で値を読むときは、`query_records`と同じ読み取り区間の観測（本章「読み取り区間の観測プロトコル」）の中で読む。読み取りの前後でロックの状態と世代指紋を確かめ、`_ref`の世代と一致し続けた読み取りの値だけを使う。途中で変わっていれば、読んだバイト列を書かずに`stale`で終える。照合と読み取りの間に`run`・`reanalyze`が同じ`id`を別の行にすることがあるためである
- `_ref`は、依頼の`case_id`・`host_id`に束縛して解決する。`_ref`のケースが依頼の`case_id`と、ホストが依頼の`host_id`と違えば`not_found`とする。別のケース・ホストが同じアーティファクトのIDと行の`id`を持ちうるためである。`field`は、そのCapabilityの公開した列（`docs/mcp/08-capability-query-profile.md`の`fields`）に限る
- ソースは、そのCapabilityに宣言したソース（`docs/mcp/08-capability-query-profile.md`）なら、`_source`の値（Runnerのクラスの完全な名前）の最後の`.`の後ろ（クラス名。`RECmdRunner`等）で書く（ADR-0204）。宣言に無いソース（宣言から外れた後も、指定によってストアに残した行のソース。ADR-0058）は、`_source`の値をそのまま書く。クラス名は`.`を含まず、完全な名前は含むため、どちらで書いたかは項目から決まる。解決するときは、`.`を含まない項目を、そのCapabilityに宣言したソースの中からクラス名が一致するものの完全な名前に戻し、一致するものが無ければ`E_ADHOC_REF_INVALID`（`details.reason: not_found`）とする。`.`を含む項目はそのままソースとして読む（ストアにそのソースの行が無ければ`not_found`）。宣言したソースを完全な名前で書いた`_ref`は、サーバが書く形でないため`undecodable`とする。宣言したすべてのソースの間でクラス名は重複してはならず、サーバは重複があれば起動しない。解決の後（ストアの読み取り、参照ログ、`job.json`、`metadata.derived_from`）は完全な名前を使う。形の接頭辞が`r1:`の`_ref`（以前の形）は解決せず、`undecodable`とする
- `_ref`は区切り文字（`/`）で項目を並べた平文で、長さは80文字ほどである。base64にしないのは、同じ項目を書き下したほうがトークンが少ないためである。値の長さの制限（本章「値の長さ」）の対象外で、切らない

### 参加ストアの世代指紋

指紋は**読み取り区間の内側（前節）とページ間**の両方で用いる。前者は1回の取得が単一世代を見たことを、
後者はページを跨いでも同じ世代を読み続けていることを確認する。指紋は、当該クエリが参照する各
`<host_id>/<artifact_id>/<capability>/`について次を並べたものとする。

- **`normalized.sqlite`のストア世代カウンタ（下記）**
- `_meta.json`の`updated_at`
- `runners[]`の`runner`・`record_count`・`parent_record_count`

ロックの保持状態は指紋に含めない。交差の観測は読み取りの両端で指紋に先立って行う前提条件であり
（前節）、束縛の対象ではない。

#### ストア世代カウンタ

**`_meta.json`は「行が変わっていない」ことの根拠にならない。** 7章「障害時の扱い」は、
`normalized.sqlite`の更新が成功した後で`_meta.json`の更新が失敗する経路を明示的に認めている
（`E_META_SYNC_FAILED`）。その場合、行は差し替わったまま完了マーカーは据え置かれ、
操作はロックを解放して終わる。**読み取りの前後どちらもロック非保持・完了マーカーも同一で、
それでも行は変わっている。** 前節の表の第1行はこれを「区間に書き込みなし」と読んでしまう。

そこで、各`normalized.sqlite`が**自身の世代カウンタ**を持つ。

- 実体は当該ストアの`PRAGMA user_version`とする
- Runnerは行を書き込むトランザクションの内側でカウンタを進める。**行を可視にするコミットと
  カウンタを進めるコミットは同一である**（`docs/design/08-runner-contract.md`）
- 一度も書かれていないストアは0を返す
- 読み手はストアごとに1回のpragmaで取得する

コミットが同一である以上、`_meta.json`の同期が失敗しようとプロセスが落ちようと、
**行だけが変わってカウンタが据え置かれる順序は存在しない**。ロールバックされたマージは
行もカウンタも残さない。

`_meta.json`と`runners[]`の件数を指紋から外さないのは、これらがCapabilityディレクトリ単位の
完了と件数を表し、ストア世代とは別の変化（ストアの追加・削除、完了状態の遷移）を捉えるためである。

**指紋は実行中の書き込みを1件ずつ追跡する手段ではない。** カウンタはマージ単位で進むため、
1つの操作の内部で起きる複数回のコミットは複数回進むが、**その途中の各時点で読んだ行が
互いに整合しているかは別問題である**。したがって、**参加ストアが書き込みスコープと交差する
区間については指紋の一致を根拠にせず、比較に進まない**（前節の手順1・4）。指紋が意味を持つのは、
両端で交差していなかった区間に限られる。

参加ストアの集合自体も指紋の一部とする。ページング中に新しいアーティファクトの解析が完了して
ストアが増えた場合、途中位置から読み続けると新しいストアの前半が丸ごと欠落する。集合は
読み取り前後の両方で確定し、**読み取り中に増減した場合もF₁≠F₂として扱う**。

### 世代が変わった場合

読み取り区間の前後で指紋が一致しない場合、およびカーソルを伴う取得（継続ページ、先頭カーソルによる
本文取得・数え直し）でカーソルの束縛と一致しない場合、`E_QUERY_STORE_CHANGED`を返す。
`details`に変化したストアの`host_id` / `artifact_id` / `capability`と、
先頭から取り直すべきである旨を機械可読に含める。

**古い世代の続きを黙って返さない。** 途中で再解析されたストアを跨いで読み続けると、
同一レコードの重複、未読レコードの欠落、`count_only`で得た件数と実際に返る件数の不一致が起きる。
いずれも呼び出し側からは区別できず、「証拠が無かった」という結論に化ける。

ツール呼び出しをまたぐ明示的スナップショット（長寿命の読み取りトランザクション）は採らない。
60分規模の`run`の最中に保持されると、WALのチェックポイントを妨げてサイドカーファイルが
肥大し続けるうえ、解析側の書き込みと競合する。読み取り側は、跨がないことと検出することの
両方で担保する。

## ケース発見のページング

`list_cases`は`limit`・`cursor`を受け取る。**ページを跨ぐ以上、順序と、跨いだ区間に集合が
変わっていないことの両方を定めなければ成立しない。** ここはケースを見つけるための最初の呼び出しであり、
以降のすべてのクエリは見つかった`case_id`で範囲を決める。**1件落ちることは、その調査対象が
存在すること自体をエージェントが知らないまま調査が進むことを意味する。**

### 順序

`case_id`の昇順を全順序とする。`case_id`はケースの識別子であり重複しないため、タイブレークを要しない。

登録時刻・表示名（`name`）で並べない。前者は同一時刻の登録で同順になり、後者は改名で順序が変わる。
どちらもカーソルの位置が別の要素を指す原因になる。

### ケース集合の世代

カーソルには**可視ケース集合の世代**を束縛する。世代は、可視な全ケースについて
`case_id`昇順に並べた`(case_id, name, creation_operation_id)`の並びから決定的に導出した値とする。

- ケースの実在は`case.yaml`の存在で表す（`docs/design/04-case-artifact-management.md` 4.1節）。
  可視ケース集合とは、`cases_dir`直下で`case.yaml`を持つディレクトリの集合を指す。ただし予約名
  （`.creating-`・`.deleting-`で始まる名前、`_audit_archive`。4.1節）は含めない。公開前のステージングと
  撤去後のツリーはどちらも`case.yaml`を持つが、どの`case_id`にも解決されない
- `creation_operation_id`は**そのケースを作成した操作の`operation_id`**であり、`case.yaml`が持つ
  （`docs/design/03-data-model.md` 3.3節「`creation_operation_id`の規約」）。公開前にステージング
  ディレクトリの中で書かれ（4.1節手順3）、ケースが可視である限り必ず存在し、以後どの操作でも変わらない
- 世代の材料は3つとも`case.yaml`1ファイルから取る（後述「各ケースの標本」）。ケース内の他のファイルを
  材料にしない
- `list_cases`が返す値（`case_id`・`name`）を材料に含めるため、**返る内容が変われば世代も変わる**

**`(case_id, name)`だけでは世代にならない。** `case_id`は削除して再利用できる（4.1節・4.7節）。
削除と、同じ`case_id`・同じ`name`での再作成は、集合の要素を1つ減らしてから1つ増やす変化であり、
**別のケースが同じ名前で現れた**状態である。並びだけを材料にすると削除前と区別できず、削除前に
発行したカーソルが新しいケースの上で継続を通る。作成操作の`operation_id`は`uuid4`であり、
削除して作り直したケースが同じ値を持つことはない。

`case.yaml`の`created_at`も`updated_at`も用いない。前者は時刻であって識別子ではなく、
マイクロ秒まで書かれても値の分解能は時計に依存し、ミリ秒級の環境では削除・再作成が同じ値に
収まりうる。4.7節が監査アーカイブの世代名を時刻だけで決めないのと同じ理由である。
後者は1ケース内の定義の更新時刻であり、**ケースが増えたか減ったかを表さない**。
ホスト・アーティファクトの増減に対する世代束縛は別の関心事として`list_hosts` / `list_artifacts`が扱う。

### 各ケースの標本

世代の材料となる`(case_id, name, creation_operation_id)`は、**`case.yaml`を1回開いて読んだ内容**から組む。
`name`と`creation_operation_id`は同じファイルにあり、`case.yaml`は一時ファイルへ書いてからrenameで
置き換えられるため、開いたファイルの内容は常に、**1つの実体が1つの時点で持っていた完全な定義**である。
標本の内側で撤去・再公開や更新を跨ぐことはない。

同じ理由で、ケース内の別のファイルを標本の材料にしない。2つのファイルを別々に読むと、その間に
ディレクトリごと入れ替わりうる。公開も撤去もディレクトリ単位のatomicなrenameであり
（4.1節手順4・4.7節手順3）、ケース名の下にある実体は読み取りのたびに別のものでありうる。
旧実体の一方と新実体の他方から組んだ組は、どのケースにも存在しなかった値である。

読み取りは**そのつどパスで開き、読み取りごとに閉じる**。開いたままのハンドルを使い回すと、
ディレクトリがrenameで名前から外れた後も同じ実体を読み続け、名前の下の実体が入れ替わったことを
観測できない。

**読み取りの結果は次の2つのどちらかであり、それ以外はない。** 撤去と壊れたケースは同じ形では現れない。

1. `{cases_dir}/{case_id}/case.yaml`が無い（ディレクトリごと無い場合を含む）: その時点でそのケースは
   可視でない。列挙のあとで撤去された（4.7節手順3）。**そのケースは今回の世代に含めない。**
   撤去は正常系であり、これ自体を失敗として扱わない。撤去が世代の比較に現れるかどうかは
   次項「変化の検出」が決める
2. `case.yaml`は開けたが内容が使えない（読めない、`name`または`creation_operation_id`が無い、`case_id`が
   所有ディレクトリと一致しない、その他3.3節の検証を通らない）: 開いたファイルは、開いた時点でケース名の
   下にあった実体の完全な定義である。撤去も公開もこの状態を作らない（renameの前後で観測できるのは
   完全なケースか何も無いことだけである。4.1節・4.7節）。したがってこれは**可視のまま壊れたケース**であり、
   そのケースを黙って省かない。世代を確定できない以上**そのページを返さず**、`E_INTERNAL`とし
   `details`に当該`case_id`を含める

分類に再試行も再確認も要らない。撤去は「無い」としてしか現れず、壊れたケースは「開けたが使えない」と
してしか現れないため、1回の読み取りの結果がそのままどちらかを決める。撤去のあとに別のケースが同じ名前で
公開されていても、この分類は変わらない。「無い」は撤去の時点の観測であり、「開けたが使えない」は
開いた実体の観測であって、どちらも後から名前の下に来た実体の状態に依らない。

「無い」を`E_INTERNAL`にする実装は、正常な並行削除を障害として伝え、`restart_from_first_page`も付けない。
「開けたが使えない」を集合の変化として扱う実装は、呼び出し側に取り直しを繰り返させて同じ結果を得させ、
原因のケースを知らせない。

### 変化の検出

1. 可視ケース集合を列挙し、各ケースの標本を取り（前項）、世代G₁を求める
2. 当該ページを構成する
3. 再度列挙・標本採取して世代G₂を求める
4. G₁ ≠ G₂ の場合、**そのページを返さず**`E_QUERY_CASE_SET_CHANGED`とする
5. 継続ページでは、カーソルが束縛した世代と現在の世代が一致することも要求する。
   一致しなければ同じく`E_QUERY_CASE_SET_CHANGED`

G₁ = G₂ が成立する根拠: 同じ`creation_operation_id`を持つ標本が2回の採取の両方に現れたなら、その間ずっと
同じ実体がケース名の下にあった。撤去は一方向のrenameであり（4.7節）、名前から外れた実体が同じ名前へ戻る
ことはなく、`creation_operation_id`は`uuid4`であって別の実体が同じ値を持つこともない。したがって
G₁ = G₂ なら、G₁のすべてのケースはG₁の採取からG₂の採取まで可視であり続け、その間に公開されたケースは
G₂の列挙に現れてG₁と一致しなくなる。

**列挙の最中の変化も検出対象とする。** ケースの作成・削除は列挙と並行して完了しうる
（4.1節・4.7節）。1ページ目であっても、列挙の途中で増減があれば、そのページは
存在しなかった集合を映していることになる。列挙のあとの撤去は、G₁の標本より後に起きればG₂での欠落として
比較に現れ、G₁の標本より前に起きればどちらの世代にも含まれない（前項1。そのケースはページが映す区間の
全体で存在しない）。列挙のあとの作成・再公開は、2回目の列挙・標本にだけ現れる差として比較に現れる。
標本は1ファイルの1回の読み取りであり、その内側で跨ぐ変化はない。

**古い位置から読み続けない。** `case_id`昇順の途中位置から再開すると、読み終えた範囲へ入る
`case_id`で作成されたケースは一度も現れず、削除があれば残りが前へ詰まって未読のケースが飛ぶ。
**どちらも「そのケースは存在しない」と読める。** 取り直しを促すほうが、気づかれない欠落より安全である。
