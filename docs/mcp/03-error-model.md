# 03. Error Model

## 2層構造

MCPには性質の異なる2つの失敗経路がある。どちらを使うかを取り違えると、モデルが自己修正できなくなる。

| 層                                 | 使う場面                                                     | 表現                                              |
| ---------------------------------- | ------------------------------------------------------------ | ------------------------------------------------- |
| プロトコルエラー（JSON-RPC error） | 存在しないツール名、スキーマ違反のパラメータ、サーバ内部障害 | JSON-RPCのerrorで返す。呼び出しが成立しなかったことを示す |
| ツールエラー（`isError: true`）    | ツールは正しく呼ばれたが、業務上の理由で結果を返せない       | 結果コンテンツ（TextContent）に構造化エラーを格納する |

**本サーバの失敗はほぼすべてツールエラーとする。** モデルに見えるのは結果コンテンツであり、
そこに理由と次の手を含めることで自己修正が可能になるためである。プロトコルエラーは、入力スキーマの検証・
存在しないツール名・SDKが検出する障害に留め、ハンドラの内側からは投げない。

### どちらになるかを決める境界

「スキーマ違反はプロトコルエラー」「未知のクエリパラメータは`E_QUERY_INVALID_PARAM`」は、
**入力スキーマがどこまでを宣言するかを決めなければ両立しない**。次を境界とする。

> **入力スキーマが表現する制約はサーバの共通層が検証してプロトコルエラーになり、表現しない制約は
> ツールが検証してツールエラーになる。ツールの入力スキーマは`additionalProperties: false`を宣言しない。**

境界は**制約がどこに書かれているか**の1点で決まる。宣言済みプロパティの型・列挙値・`required`は
スキーマに書けるため共通層の検証で終わり、ハンドラは動かない。未知のプロパティ名・設定由来の値域・
パラメータの組み合わせはスキーマに書けないため、サーバが再試行に必要な情報を添えて返す。
**本章の他の記述および`docs/mcp/07-tool-catalog.md`「ツール契約マトリクス」は、この1文へ従属する。**
個別のツールや個別のパラメータについて、これと異なる層を宣言しない。

**スキーマの検証はサーバの共通層が行う。** ハンドラの前に、`tools/list`が公開する入力スキーマそのものに
対して検証し、違反をJSON-RPCの`INVALID_PARAMS`で返す。公式SDK（`mcp` 2.x）は`tools/call`の引数を
入力スキーマで検証しないため、SDKへ委ねると境界が成立しない（`docs/adr/0039-validate-tool-input-in-the-server-layer.md`）。

| 入力の誤り                                   | 検出箇所           | 応答                         |
| -------------------------------------------- | ------------------ | ---------------------------- |
| 宣言済みプロパティの型違い（`limit: "20"`）  | 共通層のスキーマ検証 | プロトコルエラー             |
| 列挙値の違反（`order: "sideways"`）          | 共通層のスキーマ検証 | プロトコルエラー             |
| 必須プロパティの欠落（`case_id`なし）        | 共通層のスキーマ検証 | プロトコルエラー             |
| `case_id`を取らないツールへの`case_id`指定   | サーバ             | `E_QUERY_INVALID_PARAM`      |
| 未知のプロパティ名（`capabilty`の綴り誤り）  | サーバ             | `E_QUERY_INVALID_PARAM`      |
| 値域の違反（`limit: 500`）                   | サーバ             | `E_QUERY_INVALID_PARAM`      |
| パラメータの組み合わせ違反                   | サーバ             | `E_QUERY_INVALID_PARAM`      |
| 当該Capabilityで未対応のフィールド・演算子   | サーバ             | `E_QUERY_FILTER_UNSUPPORTED` |

未知のプロパティ名をサーバ側で受けるのは、**綴り誤りこそモデルが自己修正すべき失敗だから**である。
プロトコルエラーは結果コンテンツを持たず`details`へ有効な一覧を載せられないため、モデルには
「呼び出しが成立しなかった」としか見えない。`E_QUERY_INVALID_PARAM`であれば、拒否したキー名と
有効なパラメータ一覧を返して次の呼び出しを正せる。

`limit`の値域をスキーマの`maximum`ではなくサーバで検証するのも同じ理由である。上限は設定
（`mcp.query.max_limit`）由来であり、静的スキーマに焼き込むと設定変更との乖離も生じる。

**必須プロパティの欠落だけをサーバ側へ寄せる、という選択は採らない。** `required`に含めた時点で
共通層がハンドラの前で弾くため、サーバ側の分岐は到達不能なコードになる。逆に`required`から外して
サーバで検証すると、モデルがツールを選ぶ時点で「何が必要か」をスキーマから読めなくなり、
呼び出しの成立率が下がる。**欠落は宣言で防ぎ、綴り誤りは応答で直す**という役割分担が、
それぞれの誤りに対して機能する側を選んだ結果である。

## ツールエラーの形

`isError: true` とし、次のJSONを1つのTextContentへ直列化して返す。**エラーの結果には`structuredContent`を
付けない**（`docs/mcp/07-tool-catalog.md`「結果の表現」）。`outputSchema`は成功結果のみを記述しており、
クライアントは`structuredContent`をそのスキーマで検証してよい。MCPのTypeScript SDKは`isError`の結果でも
`structuredContent`があれば検証し、合わなければ結果ごとプロトコルエラーに置き換えるため、エラーオブジェクトを
`structuredContent`に載せるとモデルには`error_code`も次の手も届かない。エラーオブジェクトの形は本章が正本であり、
契約テストで検証する。

```json
{
  "error_code": "E_QUERY_INVALID_PARAM",
  "message": "category and categories cannot be specified together",
  "details": {
    "field": "category"
  }
}
```

- `error_code`は機械可読契約として安定管理する固定語彙
- `message`は人間およびモデル向けの説明で、変更可能
- `details`は追加キーを許容する。**次に取るべき操作を機械可読で含める**ことを推奨する

HTTPステータスコードは使用しない。トランスポート非依存であり、stdioにはそもそも存在しないためである。

## エラーコード一覧

### クエリ系

| コード                          | 意味                                                         |
| ------------------------------- | ------------------------------------------------------------ |
| `E_QUERY_INVALID_PARAM`         | パラメータの組み合わせ・値が不正                             |
| `E_QUERY_CASE_NOT_FOUND`        | 指定`case_id`が存在しない                                    |
| `E_QUERY_CAPABILITY_NOT_FOUND`  | 指定Capabilityが存在しない                                   |
| `E_QUERY_INTENT_NOT_FOUND`      | 未知のintent                                                 |
| `E_QUERY_CATEGORY_INVALID`      | 既知カテゴリ集合にない`category`値                           |
| `E_QUERY_FIELD_UNKNOWN`         | `fields`に未知のカラム名                                     |
| `E_QUERY_CURSOR_INVALID`        | カーソルが復号できない、またはクエリ条件と不一致。`details.reason`・`details.mismatched_arguments`（`docs/mcp/02-query-contract.md`「カーソルが束縛するもの」） |
| `E_QUERY_STORE_CHANGED`         | 読み取り区間中、またはページ間でストアが変化した             |
| `E_QUERY_STORE_OUTDATED`        | 参加ストアが、クエリの指定したカラムを持たない（古い版のRunnerが解析した）。`details`に`host_id` / `artifact_id` / `capability` / `column` / `remedy` / `remedy_arguments` |
| `E_QUERY_CASE_MANIFEST_CHANGED` | ページング中に`case.yaml`が変化した                          |
| `E_QUERY_CASE_SET_CHANGED`      | ページング中に可視ケース集合が変化した                       |
| `E_QUERY_STORE_BUSY`            | 参加ストアを書き込みスコープに含む操作が実行中               |
| `E_QUERY_LOCK_UNREADABLE`       | `run.lock`が存在するが読めず、書き込みスコープを判定できない |
| `E_QUERY_DATETIME_INVALID`      | `from`/`to`の形式不正（`query_registry_adhoc`の`from`/`to`を含む） |
| `E_QUERY_TOOL_UNAVAILABLE`      | `search_strings`が`pattern`の照合に使う外部ツール（ripgrep）が無い。`details.tool` |
| `E_QUERY_FILTER_UNSUPPORTED`    | 当該Capability・カラムが対応しないフィルタ                   |
| `E_QUERY_TOO_MANY_GROUPS`       | `summarize_records`のグループ数が上限を超えた                |

`E_QUERY_FIELD_UNKNOWN`と`E_QUERY_CATEGORY_INVALID`は、`details`に有効な一覧
（`available_fields` / `available_categories`）を必ず含める。モデルが一覧を得て再試行できるようにするためである。
`E_QUERY_FIELD_UNKNOWN`は、`details.suggested_fields`に、`available_fields`のうち指定した名前に近いものを最大5つ返す。指定した名前を部分に含むもの（大文字小文字を区別しない。`available_fields`の順）を先に、残りを綴りの近さ（Pythonの`difflib.get_close_matches`、`cutoff=0.6`）の順に並べ、重複は除く。無ければ空の配列とする。推測した列名（`path`に対する`full_path`）を一覧の全体から探させないためで、候補は手がかりにとどまり、正しい列名であることは保証しない

`E_QUERY_FILTER_UNSUPPORTED`も同じ目的を持つ。`where`のフィールド/演算子の組を拒否する場合は
`details.field`と`details.supported_operators`を、時刻軸を持たないCapabilityへ`from` / `to`が
指定された場合は`details.time_field: null`と`details.suggested_capability`を必ず含める
（`docs/mcp/08-capability-query-profile.md`「拒否規則」）。非対応の条件を0件の成功として返すと、
モデルは「該当する証跡が無かった」と結論する。

`E_QUERY_STORE_OUTDATED`は、カラムが無いストアを0行の成功にしないためのコードである。「該当する行が無い」と「そのカラムを持たない版で解析した」は、呼び出し側から区別できない。`details.remedy`は`start_analysis`、`details.remedy_arguments`は`{mode: "force", capabilities: [<capability>]}`で、再解析すると列が作られる（`RECmdRunner`の`runner_version`を上げた版。ADR-0250）。他のストアが読めても、1つのストアに無ければその呼び出しは失敗する（読めたストアの結果だけを返さない）。

`E_QUERY_STORE_CHANGED`は、`details`に変化したストアの`host_id` / `artifact_id` / `capability`（複数なら先頭の1件。全件は`changed_stores[]`）と
`restart_from_first_page: true`を必ず含める（`docs/mcp/02-query-contract.md`「世代が変わった場合」）。
継続を古い世代のまま黙って返すと、同一レコードの重複と未読レコードの欠落が同時に起き、
呼び出し側からは区別できない。取り直しを促すのはページングの誤りを可視化する唯一の手段である。

**このコードは継続ページ専用ではない。** 1回の取得が複数ストアを順に読む間に操作が始まって終わった
場合、そのページ自体が異なる世代を混ぜている（同章「読み取り区間の観測プロトコル」）。
`details.detected_at`に`read_interval`（読み取り区間の前後で不一致）と`page_boundary`
（カーソルの束縛と不一致）のどちらであるかを含める。前者は1ページ目でも起こり、
**混ざったページを返さずにこのコードで拒否する**。

`where`の大きさが`mcp.query.max_where_bytes`を超える呼び出しも`E_QUERY_INVALID_PARAM`で、`details`は`field: "where"`・`max_where_bytes`・`where_bytes`である（`docs/mcp/02-query-contract.md`「レコード述語（`where`）」）。

`E_QUERY_INVALID_PARAM`は、`count_only: true`に`cursor`を併せた場合にも返し、`details`に
`field: "count_only"`と、カーソルの種類として`cursor_kind: "start"`（`count_only`の応答が返した先頭カーソル）
または`"continuation"`（本文のページが返した継続カーソル）を必ず含める
（`docs/mcp/02-query-contract.md`「カーソルの種類と受理」）。カーソル自体は有効であるため
`E_QUERY_CURSOR_INVALID`としない。取り直しを促すと、続きを読める有効なカーソルを捨てさせる。
呼び出し側は`count_only`を外してカーソルで読むか、`cursor`を外して数える。この判定は
ストアを開く前に行い、ストアが変化していても`E_QUERY_STORE_CHANGED`より先に返す。

`E_QUERY_TOO_MANY_GROUPS`は、`details`に`max_groups`と`narrow_by: ["where", "from", "to", "group_by"]`を
必ず含める。`summarize_records`は並び順を決めるために併合後の全グループを保持するため
（`docs/mcp/02-query-contract.md`「複数ストアの併合」）、`limit`に関係なくグループ数がサーバの保持量と
応答の規模を決める。上位だけを返して切り詰めると残りが黙って消えるので、拒否して絞り込ませる。
各ストアの`GROUP BY`が済んだ後に判定されるため、ストア側の走査費用を抑えるものではない。

`E_QUERY_STORE_BUSY`は、`details`に実行中の`operation_id`・`operation`・`write_hosts`と
`retry_after_operation: true`を必ず含める。参加ストアを書き込みスコープに含む操作の実行中は
ストアが書き換わりうるため、ページもカーソルも返さない（同章「書き込みスコープとの交差」）。
**1ページだけ返して打ち切る扱いは採らない。** 呼び出し側にはそれが全件なのか打ち切りなのか
区別できず、「該当する証跡はこれだけだった」という誤読を生むためである。`write_hosts`に
含まれないホストへ`host_id`で絞り込むか、操作の完了を`get_operation_status`で確認してから
取り直す。`restart_from_first_page`は含めない。カーソルは無効になっておらず、交差が消えた後に
同じカーソルで再開できる。

`message`は、ページ送りの途中で出たときに終端と読まれないよう、「ページ送りが止まったのなら結果の終わり
ではない。取得済みの行は読んだ時点のもので、操作の完了後に同じカーソルで取り直す。その間にストアが変わっていれば
`E_QUERY_STORE_CHANGED`が先頭からの読み直しを示す」と書く（続けられるとは限らない）。IR04の実走で、ページ送りの
途中の`E_QUERY_STORE_BUSY`を終端と読み、取得件数が`count_only`より少ないと報告した例が2本あった
（`restart_from_first_page`が無いことだけでは、続けられると読み取れない）。

`E_QUERY_LOCK_UNREADABLE`は、`details`に`case_id`と`required_operation: "operator_intervention"`を
必ず含める。読めないロックからは`operation_id`も`write_hosts`も取れず、稼働中の操作か残留ロックかも
判別できないため、`E_QUERY_STORE_BUSY`の`details`を組み立てられず、`retry_after_operation`も
成り立たない（`docs/mcp/02-query-contract.md`「書き込みスコープとの交差」）。`unlock`を機械可読の指示に
しないのは、`unlock`が保持者の停止を確認してから使う操作であり、その確認は解析ホスト上の調査者にしか
できないためである（`docs/design/11-entrypoints.md` 11.1節）。呼び出し側は調査者へ依頼し、`unlock`は
書き手が居ないと確かめた後の候補として`message`で示す。

`E_QUERY_CASE_MANIFEST_CHANGED`は、`list_hosts` / `list_artifacts`のページング中に`case.yaml`が
更新された場合に返し、`details`に`case_id`と`restart_from_first_page: true`を含める
（`docs/mcp/07-tool-catalog.md`「ケース目録のページング」）。古い目録の続きを黙って返すと、
ページ間に登録されたホストは一覧に現れず、削除があれば未読分が飛ぶ。**どちらも
「そのホストは登録されていない」と読める。** 目録は調査の起点であり、ここでの欠落は
以降のすべての取得の対象範囲を狭める。正規化ストアの世代とは別の概念であり、束縛する対象も
`case.yaml`の`updated_at`である。

`E_QUERY_CASE_SET_CHANGED`は、`list_cases`のページング中にケースが作成・削除された場合（同じ`case_id`・`name`での
削除・再作成を含む）に返し、`details`に`restart_from_first_page: true`を含める
（`docs/mcp/02-query-contract.md`「ケース発見のページング」）。列挙の後に撤去されたケースは世代から落ち、
列挙の後に公開されたケースは2回目の列挙にだけ現れるため、どちらも世代の比較で本コードになる。
古い位置から読み続けると、読み終えた範囲へ入る`case_id`で作成されたケースは一度も現れず、
削除があれば残りが前へ詰まって未読のケースが飛ぶ。**どちらも「そのケースは存在しない」と読める。**
ケース発見は調査の最初の呼び出しであり、以降のすべてのクエリは見つかった`case_id`で範囲を決めるため、
ここでの欠落は**その調査対象が存在することをエージェントが知らないまま終わる**ことを意味する。

`list_cases`が`E_INTERNAL`を返すのは、`case.yaml`を開けたがその内容が使えない（`name`または
`creation_operation_id`を得られない）ケースがある場合に限り、`details`に当該`case_id`を含める
（同「各ケースの標本」）。列挙中の削除は`case.yaml`が無いとしてしか現れず、正常系であり、`E_INTERNAL`にしない。

### 証拠参照系

契約の正本は`docs/mcp/06-evidence-access.md`とする。

| コード                           | 意味                                   | `details`に含めるもの                                       |
| -------------------------------- | -------------------------------------- | ----------------------------------------------------------- |
| `E_EVIDENCE_ACCESS_DISABLED`     | `mcp.evidence_access.enabled: false`により証拠参照を提供していない | —                                       |
| `E_EVIDENCE_NOT_FOUND`           | 指定パスのファイルが存在しない         | 対象`artifact_id`と、指定された`path`。同じ`host_id`の別のアーティファクトに同じ相対パスが実在すれば、その`artifact_id`の配列`found_in`（ADR-0269。登録済みの証拠が記録された場所に無い場合など、パスを指さないものは`artifact_id`のみ） |
| `E_EVIDENCE_PATH_INVALID`        | 相対パス規約違反、ルート外への脱出     | —                                                           |
| `E_EVIDENCE_NOT_MATERIALIZED`    | `prune-extracted`済みで実体がない      | `required_operation: "start_extraction"`と対象`artifact_id` |
| `E_EVIDENCE_UNREADABLE`          | 証拠のファイルを読めない、またはディレクトリを列挙できない（権限・ロック・I/O） | 対象`artifact_id`、読めなかった`path`（アーティファクト内の相対パス）、`reason`（OSが返した理由） |
| `E_INPUT_HASH_MISMATCH`          | 読み出し前の完全性検証で不一致         | 期待した`sha256`と実測した`sha256`、対象`artifact_id`。ファイル単位の不一致では不一致の`path`を含み、`sha256`はそのファイルの値 |
| `E_EVIDENCE_BINARY_NOT_READABLE` | バイナリを既定モードで取得しようとした | `parsed_by[]` / `suggested_tool` / `suggested_adhoc`        |
| `E_EVIDENCE_TOO_LARGE`           | 明示指定した取得範囲が上限を超える     | 上限値                                                      |
| `E_EVIDENCE_DECODE_FAILED`       | 取得範囲に不正な符号単位がある         | 不正が始まるバイトオフセット / `suggested_encoding: "hex"`  |
| `E_EVIDENCE_SEARCH_TIMEOUT`      | `search_strings`が読み終えた区切りの無いまま期限を超えた | 読み終えたバイト数・見つけた件数                            |

`E_INPUT_HASH_MISMATCH`は、アーティファクト完全性検証（ADR-0002）がMCPの読み出し前に検出する失敗である。
コードは`docs/design/14-quality-and-ops.md` 14.2節の`INPUT`カテゴリと共有し、MCP側で別名を作らない。
**この経路を証拠参照系の分類から落とさない。** 「登録時と内容が変わっている証拠を読もうとした」ことは
呼び出し側が知るべき事実であり、`E_EVIDENCE_NOT_FOUND`等へ丸めると「証拠が無い」と読まれる。

`E_EVIDENCE_UNREADABLE`も同じ理由で`E_EVIDENCE_NOT_FOUND`・`E_INTERNAL`へ丸めない。ただし、読めなかった原因がホストのメモリ不足（`ENOMEM`・`MemoryError`）のときは、証拠の性質ではないので`E_RESOURCE_EXHAUSTED`とする（「資源」）。読み出しそのものだけでなく、読み出し前の完全性検証が読めないものに当たった場合もこのコードとする（CLIの`E_INPUT_UNREADABLE`と同じ扱い。`docs/design/03-data-model.md`「保存済みアーティファクトの完全性再検証」）。

### アドホッククエリ系

| コード                     | 意味                              |
| -------------------------- | --------------------------------- |
| `E_ADHOC_TOOL_UNAVAILABLE` | 対象の`memory_dir`の主イメージが休止状態の主イメージで、Volatilityのツールを依頼した。または、解析時のRECmdと同じ実行条件を満たさない（`tools.recmd`未設定、`.dll`で`tools.dotnet`未設定）、または`mcp.adhoc.registry.enabled: false`。Volatilityでは`tools.volatility3`未設定、または`mcp.adhoc.memory.enabled: false`。YARA-Xでは`tools.yara_x`未設定、または`mcp.adhoc.yara.enabled: false` |
| `E_ADHOC_PARAM_INVALID`    | `mode`と`query`の組み合わせ、または`tool`・`args`・`basis`が不正（カタログに無いツール、許可リスト外の引数、書式違反、完了した解析のジョブの行を指さない`basis`、`carve.range`の入力にできないアーティファクト（`details.field`は`artifact_id`）、`yara_x.scan`の使えない`rule_set`（`details.available_rule_sets`）、ファイルの大きさを超える範囲（`details.file_size`）、`query_registry_adhoc`の`mode=written_keys`への`query`の指定と`from`・`to`の欠落を含む。`docs/mcp/06-evidence-access.md`「対象とするプラグインと引数」） |
| `E_ADHOC_REF_INVALID`      | `start_adhoc_analysis`・`start_adhoc_derivation`の`input_ref`を解決できない（受理時、またはジョブの実行時の終了記録の`error_code`）。`details.reason`は`undecodable`（`_ref`の形が不正）・`stale`（`_ref`を返した後にストアが変わった）・`not_found`（ジョブ・行・列・JSON Pointer・キー・値が無い）・`not_completed`（ジョブが`accepted`・`running`で、まだ`completed`でない。完了を待つ）・`no_result`（ジョブが`failed`・`canceled`・`indeterminate`で、結果を持たずに終わった。待っても結果はできない。`details.state`に`get_operation_status`と同じ状態を含める。`get_operation_status`で状態と、あれば`error_code`（`canceled`では`null`）を確かめ、結果が要るならジョブをやり直す）・`not_text`（値が文字列でない）・`unreadable`（yarpがハイブを開けない・ログを適用できない）・`too_large`（`mcp.adhoc.refs.max_bytes`を超える）。参照は依頼の`case_id`・`host_id`に束縛し、別のケース・ホストのものは`not_found`。`stale`では問い合わせ直して新しい`_ref`を使う（`docs/mcp/06-evidence-access.md`「入力の参照（`input_ref`）」） |
| `E_ADHOC_TIMEOUT`          | 実行時間超過（Volatilityのジョブでは終了記録の`error_code`） |
| `E_ADHOC_RESULT_TOO_LARGE` | 結果行数（`limit`）、`query_registry_adhoc`の値の文字数（`max_value_chars`）が1から上限の外にある明示指定 |
| `E_ADHOC_MEMORY_NOT_ANALYZED` | 対象の`memory_dir`の解析のwarm-upが現行でない。`start_analysis`で当該アーティファクトを解析してから再度投入する |
| `E_ADHOC_JOB_LIMIT`        | ケース内の実行中・開始待ちのジョブが上限に達している。Volatilityのジョブは`mcp.adhoc.memory.max_concurrent`、ファイルを対象にするジョブは`mcp.adhoc.files.max_concurrent`で、別々に数える。`details.running_operation_ids`に実行中のジョブを含める。`message`は、そのジョブを`get_operation_status`で待ってから再投入するよう示す |
| `E_ADHOC_RULES_INVALID`    | `yara_x.scan`の`rules`か`rule_set`の規則をYARA-Xがコンパイルできなかった（終了記録の`error_code`）。`rules`では`get_operation_status`の`message`に`yr`の診断があり、直して呼び直す。`rule_set`では診断を載せず（サーバのパスを含むため）、運用者がサーバの操作ログで確かめて直す |
| `E_TOOL_EXEC_FAILED`（アドホックジョブ） | ファイルを対象にする解析のツール（`yr`・`diec`・`capa`・`floss`・`evtx_dump`）が0以外で終了した、またはCyberChefがレシピを実行できなかった（終了記録の`error_code`）。対応していない形式のファイルを渡した場合を含む。ファイルを対象にする解析のツールでは、`get_operation_status`の`message`にツールの標準エラーの先頭がある（`docs/mcp/06-evidence-access.md`「ツールの出力を行にする規則」）。CyberChefでは、`message`は操作の名前と誤りの種類だけで、CyberChefの誤りの文面は`get_operation_status`の`tool_error`にある（同「CyberChef」） |
| `E_ADHOC_INPUT_UNPARSEABLE` | ファイルを対象にする解析で、入力のファイルを、そのツールの形式として読み始められない（終了記録の`error_code`）。`evtx_dump.records`が、直接指した1つのファイルの先頭に`ElfFile\0`の署名を見つけられない場合（メモリからダンプしたファイルの先頭のページが0のとき等）と、ディレクトリ・アーティファクト全体の入力で、選んだファイルがすべてそうだった場合。ツールを起動する前にサーバが確かめる。`get_operation_status`の`message`に理由を残す（機械可読な欄は設けない）。再実行しても変わらない。ファイルを取り直す（別の方法でダンプする、ディスクから抽出する）。ディレクトリの入力で一部のファイルだけが読めないときは失敗にせず、`coverage`の`status: unparseable`で返す。`prefetch.*`は読めないファイルを失敗にせず、`coverage`の`status: unreadable`で返す（`docs/mcp/06-evidence-access.md`「ディレクトリの入力」「結果の網羅性」）。`sevenzip.list`・`sevenzip.extract`では、7-Zipが失敗した場合（壊れた・読めない形式・未対応の方式・CRCの不一致等。パスワードを除く）と、展開の流れを項目に切り分けられない場合も同じコードで、この場合は読み始めた後の失敗を含む。`tool_error`に7-Zipの行がある。`sevenzip.extract`で読めない項目を特定できれば、`get_operation_status`の`dump_failures`に返す（理由`unreadable`） |
| `E_ADHOC_PASSWORD_REQUIRED` | `sevenzip.list`・`sevenzip.extract`が、パスワードが無いか合わずに失敗した（終了記録の`error_code`）。終了記録の`details.reason`は、`password`の無い依頼では`missing`、ある依頼では`wrong`である。`get_operation_status`は失敗の`details`を返さないため、`message`（サーバの固定の文）が理由と次の手を示す。暗号化した7z・RARでは、壊れたデータと誤ったパスワードを区別できない（`docs/mcp/06-evidence-access.md`「7-Zip」）。`sevenzip.extract`の`wrong`で項目を特定できれば、`get_operation_status`の`dump_failures`に返す（理由`unreadable`。暗号化した項目の壊れでもこのコードになる） |
| `E_ADHOC_RESULT_NOT_READY` | ジョブが`accepted`・`running`で、まだ結果が無い。`details.state`に`get_operation_status`と同じ状態を含める。`details.error_code`は持たない。完了を待って取り直す |
| `E_ADHOC_RESULT_UNAVAILABLE` | ジョブが`failed`・`canceled`・`indeterminate`で、結果を持たずに終わった。待っても結果はできない。`details.state`に同じく状態を含める。`details.error_code`を含める。値は、終了記録（終端として扱う`operation_aborted`を含む）があればその`error_code`（`canceled`では`E_CANCELED_*`）、無ければ`null`である。状態から導出したコード（終了記録の無い`failed`・`indeterminate`のもの）は含めず、`get_operation_status`の`error_code`で確かめる。`message`は、理由を`get_operation_status`（`message`・`tool_error`。無いこともある）で確かめるよう示し、`docs/mcp/06-evidence-access.md`「結果の取得（`get_adhoc_result`）」の表のコードではサーバが書く固定の次の手を加える。終了記録の`message`・`tool_error`は含めない（外部ツールの標準エラー等、証拠由来の文字列を含みうるが、エラーの応答は`content_trust`を持たないため） |
| `E_ADHOC_RESULT_DELETED`   | ジョブは受理されたが、結果は`delete-adhoc-job`または対象の削除により削除済み |
| `E_ADHOC_DUMP_TOO_LARGE`  | ダンプのジョブが書き出した合計が`max_bytes`を超えた（終了記録の`error_code`）。出力は削除済みで何も登録しない。`details`に`max_bytes`・`written_bytes`を含める。`cyberchef.bake`の出力がファイルの並びで、ファイルの数が`mcp.adhoc.cyberchef.max_output_files`を超えた場合も同じで、`details`に`max_files`・`file_count`を含める。絞り込みを強めて呼び直す。`sevenzip.extract`では、選んだ項目の数が`mcp.adhoc.sevenzip.max_output_files`を超えた場合（`max_files`・`file_count`）と、申告か実際の大きさが`max_bytes`を超えた場合も同じ |
| `E_ADHOC_DUMP_NOTHING_WRITTEN` | ダンプのジョブが、ファイルを1つも書き出せず、書き出せなかった対象（明示した対象のうち書けなかったものを含む。`docs/mcp/06-evidence-access.md`「書き出せなかった対象」）がある（終了記録の`error_code`）。何も登録しない。`get_operation_status`の`dump_failures`に書けなかった対象とVolatilityのメッセージを返す。`pedump`なら`dumpfiles`で取れる場合がある |
| `E_ADHOC_DUMP_OUTPUT_INVALID` | ダンプの出力ディレクトリに通常のファイル以外（サブディレクトリ・リンク等）があった（終了記録の`error_code`）。出力は削除済みで何も登録しない |
| `E_ADHOC_OUTPUT_NOT_TEXT` | `cyberchef.bake`の解析のジョブで、レシピの出力がテキストでなかった（終了記録の`error_code`）。終了記録の`message`が、出力が1つのバイト列のときは、中身が文字なら`Decode text`、バイナリとして解析するなら派生のジョブ（`start_adhoc_derivation`）、のぞくだけなら`To Hex`・`To Hexdump`を示す。出力がファイルの並びのときは派生のジョブだけを示す（`docs/mcp/06-evidence-access.md`「CyberChef」） |
| `E_ADHOC_OUTPUT_TOO_LARGE` | `cyberchef.bake`の解析のジョブで、レシピの出力が`mcp.adhoc.cyberchef.max_output_bytes`を超えた。または`speakeasy.emulate`の解析のジョブで、speakeasyの報告が`mcp.adhoc.speakeasy.max_report_bytes`を超えた（終了記録の`error_code`）。何も保存しない。cyberchefでは派生のジョブも同じ上限なので、入力の範囲を狭めるか、レシピで出力を絞る。speakeasyでは`emulation_seconds`を下げるか入力を絞る（終了記録の`message`もそう示す） |

### 投入系

| コード                                   | 意味                                                              |
| ---------------------------------------- | ----------------------------------------------------------------- |
| `E_TOOL_PARAM_UNSUPPORTED`               | 公開していないパラメータの指定（例: `start_extraction`の`force`） |
| `E_STATE_CONFLICT_RUNNING`               | 実行中のリソースに対する競合操作。`start_analysis` / `start_extraction`（`dry_run`を除く） / `start_verification`が、別の操作が持つケース実行ロックに拒否された場合は、`details.current_operation_id`（保持者を読めなければ`null`）を含める（ケース実行ロックを取る操作は同時に1つしか動かない）。`message`は、保持者に受理記録があり`get_operation_status`で状態を引けるときは、その`current_operation_id`を`state`が終端で`is_current`が`false`になるまで待ってから投げ直すよう示す。予約の直後や、CLIだけで走る削除・`prune-extracted`の保持者は受理記録が無く、`get_operation_status`は`E_OPERATION_NOT_FOUND`を返すため、その場合は`get_operation_status`を指さず、終わるのを待って投げ直すよう示す。アドホックジョブの受付が、削除・抽出の実行ロックに拒否された場合は、`details.running_operation_id`を含め、`message`が待ってから再試行するよう示す。`get_operation_status`で待つよう示すのは、その操作に受理記録がある場合だけである（予約の直後や、CLIだけで走る削除・`prune-extracted`には無い）。ロックの保持者（pid・ホスト名・実行者）は返さない |
| `E_STATE_NOT_RUNNING`                    | 中断対象の実行が存在しない                                        |
| `E_OPERATION_NOT_FOUND`                  | 指定`operation_id`の受理記録が存在しない。`get_operation_status`では`details.operation_ids`に受理記録の無いものを返す |
| `E_OPERATION_NOT_CURRENT`                | 指定`operation_id`が現在の実行ではない                            |
| `E_OPERATION_NOT_ACCEPTED`               | 受理記録を永続化できず、操作を受理しなかった                      |
| `E_OPERATION_RECORD_INCOMPLETE`          | 結末の記録が残らず、実行されたかどうかを確定できない              |
| `E_OPERATION_WORKER_SPAWN_FAILED`        | 受理後、ワーカープロセスを生成できなかった                        |
| `E_OPERATION_WORKER_EXITED_BEFORE_START` | 生成したプロセスが実行を開始せずに終了した                        |
| `E_INPUT_NOT_FOUND`                      | `host_id`/`artifact_id`が存在しない（`list_artifacts`・取得系ツールが未登録の識別子を受けた場合を含む）。`artifact_id`が未登録で`extract`が実行中なら、`message`が待ってから`list_artifacts`を呼ぶよう示す。その抽出に受理記録があれば`details.running_operation_id`を含め、`get_operation_status`で待つよう示す（抽出は終了時にアーティファクトを登録する。どれを登録するかは分からない） |
| `E_NO_SUPPORTED_ARTIFACT`                | 解析可能なアーティファクトが1件もない                             |
| `E_ARTIFACT_REQUIRES_EXTRACT`            | 未抽出の`disk_image`のみが登録されている                          |
| `E_SECRETS_FILE_UNREADABLE`              | `start_analysis.secrets_path`のファイルを開けない・読み切れない   |
| `E_SECRETS_FILE_INVALID`                 | 秘密ファイルがJSON版1のスキーマ・対象ケースに合わない             |
| `E_IMAGE_OPEN_FAILED`                    | `start_extraction`の`dry_run`で、ディスクイメージを開けない（壊れている、読めない、形式が名前と合わない等） |
| `E_IMAGE_UNSUPPORTED_CONTAINER`          | `start_extraction`の`dry_run`で、ディスクイメージのコンテナ形式に対応していない |
| `E_EXTRACT_PROFILE_INVALID`              | `start_extraction`の`dry_run`で、抽出プロファイルを使えない（未知の`profile`、定義の不備） |
| `E_COLLECTION_LAYOUT_UNKNOWN`            | `start_extraction`の`dry_run`で、収集フォルダーが1つの収集レイアウトに合わないか、記録を読めない |
| `E_COLLECTION_UNSAFE_ENTRY`              | `start_extraction`の`dry_run`で、収集フォルダーにリンク・特殊ファイル・大文字小文字だけが違う名前がある |
| `E_EXTRACT_LAYOUT_CHANGED`               | `start_extraction`の`dry_run`で、収集レイアウトの指紋が抽出の記録と違う                   |
| `E_EXTRACT_IO_FAILED`                    | `start_extraction`の`dry_run`で、計画中のI/Oに失敗した（イメージの中身か以前の抽出の記録`extract_manifest.json`を読めない、ケースディレクトリで出力の名前を確かめる準備ができない） |

`E_OPERATION_NOT_CURRENT`は、`details`に現在の実行の`current_operation_id`（保持者が無い場合は`null`）を
必ず含める。呼び出し側が「自分の操作は既に終わっており、いま走っているのは別の操作である」と判別できる
ようにするためである。**この拒否は現在の操作に一切影響を与えない。** 中断要求も作らない。
古いハンドルで無関係な実行を停止させることは取り返しがつかないのに対し、拒否は再問い合わせで回復できる。

`E_OPERATION_NOT_FOUND`は`E_STATE_NOT_RUNNING`と区別する。前者は「そのような操作は記録に無い」、
後者は「操作は実在するが、いま実行中の対象が無い」であり、呼び出し側が取るべき次の手が異なる。

**`E_OPERATION_NOT_FOUND`が「受理されていない」を意味できるのは、受理記録が必須だからである。**
受理記録は`operation_id`を返す前に同期的に書き込み、書けない場合は`E_OPERATION_NOT_ACCEPTED`として
**ハンドルを返さずに失敗させる**（`docs/design/03-data-model.md` 3.7節）。果たせないハンドルを返さない
ことを優先する。best-effortのままなら、記録が落ちた実行と存在しない`operation_id`が同じ応答になり、
受理された操作に対して「そんな操作は無い」と返ることになる。

`E_OPERATION_RECORD_INCOMPLETE`は失敗ではなく**結末不明**を表し、`get_operation_status`が
`state: indeterminate`とともに返す。終了記録はbest-effortであるため欠落しうる。`running`のままにすれば
呼び出し側は永久に待ち、`completed`や`failed`を返せば記録の無い結末を断定することになる。
証拠の無い結論を出さないという原則をここでも適用する。

**開始前に終わった操作は`indeterminate`ではない。** ワーカーの生成失敗・ロック取得前の失敗・
引き継ぎも解除もせず終了したプロセスの予約回収は、いずれも解除する側が生存している時点であり、
予約を解除する前に`operation_aborted`を記録する（`docs/design/09-result-store.md`「enum規約」）。
`get_operation_status`はこれを`state: failed`として返し、上の2コードで**なぜ始まらなかったか**を示す。
再投入すれば解消しうる失敗と、成果物を確認しなければ何も言えない結末不明とを、同じ状態に
まとめない。`operation_aborted`の追記自体が失敗した場合にのみ`indeterminate`となる。

`start_extraction`の`dry_run`は、抽出を実行せずに計画するだけなので、失敗をその場で`error_code`に返す。上の4コードと`E_INPUT_NOT_FOUND`（ケースに登録した入力が登録したパスに無い。指定したイメージのほか、同じケースの別の入力でも返る）を返し、
`details`に`host_id`と`artifact_id`を含める。この2つは依頼した抽出の対象を示し、失敗した入力を示すとは限らない。`message`はコードごとの固定の文で、サーバのパスを含めない。原因はサーバのログに残す。
容量不足は「資源」の`E_DISK_FULL`とする。これら以外の失敗は`E_INTERNAL`とする。本抽出の失敗は`get_operation_status`が返す（ADR-0286）。

投入系は`docs/design/14-quality-and-ops.md` 14.2節の`TaskResult.error_code`分類とコードを共有するが、
`retryable`の概念は持ち込まない。再試行の判断は解析パイプライン内部の責務であり、ツール呼び出し側の
判断材料ではないためである。

### 資源

| コード        | 意味                                                         |
| ------------- | ------------------------------------------------------------ |
| `E_DISK_FULL` | サーバが書き込む場所（ケースのあるファイルシステム、サーバの一時ディレクトリ）の空きが無く、呼び出しを終えられなかった |
| `E_RESOURCE_EXHAUSTED` | ホストのメモリが足りず、証拠を読めなかった（`ENOMEM`・`MemoryError`）。証拠の性質ではなく、他の処理が終われば同じ呼び出しが通りうる |

`E_DISK_FULL`は、サーバが書き込む場所の空きが無くて呼び出しが終わらなかったときに返す。調査者の依頼にも証拠にも原因は無く、空きを作れるのはサーバの運用者だけである（ADR-0214）。`details`は`location`・`free_bytes`・`required_free_bytes`で、サーバのパスを含めない。

- `location`は場所の種類で、`case`（ケースのあるファイルシステム）か`temp`（サーバの一時ディレクトリ。書き手ごとに実際に選ばれた1つで、SQLiteの一時領域とPythonの`tempfile`は選び方が違う。下の「一時ディレクトリの場所」）である。サーバが書く場所はこの2つしかない
- `free_bytes`は`location`の場所で測った、非特権ユーザーが使える空き（測れなければ`-1`）、`required_free_bytes`は判定の閾値（16 MiB）である
- `message`は、サーバが書き込む`location`の場所が満杯であること、依頼にも証拠にも原因は無いこと、サーバの運用者が空きを作る必要があること、空きができれば同じ呼び出しが通ることを示す
- 実際のパス・マウントポイント・空きは、サーバのログに残る（ログのファイル`mcp-server-<pid>.log`の場所は`docs/design/11-entrypoints.md` 11.4節）

どの場所かは、例外の連鎖の`ENOSPC`・`EDQUOT`の`OSError`が持つファイル名がどちらの場所の下かで決め、ファイル名が無い・どちらでもない`ENOSPC`の`OSError`は、選ばれた場所のうち空きが16 MiB未満のもの、それも無ければ呼び出しが書いていた場所とし、明示的な`SQLITE_FULL`は呼び出し箇所の場所とする（下の「一時ディレクトリの場所」）。外部ツールが書き込めずに0以外で終わったときは、ツールの文面を読まず、ツールが書いていたディレクトリのあるファイルシステムの空きが16 MiB未満であれば`E_DISK_FULL`とする（`docs/design/14-quality-and-ops.md` 14.2節「容量不足の判定」、ADR-0089、ADR-0214）。

- 取得系では、ストアを開く・読むのに失敗し、その時点で`case`か`temp`の空きが16 MiB未満、または例外自体が容量不足を示す場合に返す。WALのストアは読み取り専用で開いても`-shm`を作る必要があり、空きが無いと完了済みのストアも読めない。SQLiteはこの失敗を一定のコードで返さないため、空き容量で見分ける。`summarize_records`と並べ替えの一時領域（`docs/mcp/02-query-contract.md`「複数ストアの併合」）の不足は`temp`である
- `query_registry_adhoc`は、RECmdの出力先とハイブの入力用ディレクトリを一時ディレクトリへ置く。RECmdが書き込めずに失敗した場合は`temp`の`E_DISK_FULL`であり、`E_INTERNAL`ではない
- ハンドラが書き込みに失敗した例外のうち、ストアにも上のツールにも結び付かないものも、同じ判定で`E_DISK_FULL`にする
- **一時ディレクトリの場所**: SQLiteは`SQLITE_TMPDIR`、`TMPDIR`、`/var/tmp`、`/usr/tmp`、`/tmp`（Unix。WindowsはWin32 VFSの`TMP`、`TEMP`、`USERPROFILE`の順で、Pythonの`TMPDIR`・`TEMP`・`TMP`とは別）のうち、存在して書ける最初のものを使い、Pythonの`tempfile`は`gettempdir()`を使う。サーバは書き手ごとにこの選択を適用し、存在しない・使えない指定は飛ばす。環境変数の値だけでは場所を決めず、どの書き手も選んでいないディレクトリの空きが少なくても原因にしない（使われていない`/tmp`が満杯でも、無関係な失敗を`E_DISK_FULL`にしない）。SQLiteの明示的な`SQLITE_FULL`はファイル名を持たないため、呼び出し箇所の場所（ストアを開く・最初の読み取りで作る`-shm`は`case`、文の実行で`GROUP BY`・`ORDER BY`が書く一時領域は`temp`）で答え、他の候補の空きで付け替えない（集約の一時領域で、測れる一時ディレクトリが見つからないときも`temp`とし、`free_bytes`は`-1`、ケースの空きは判断に使わない）。ファイル名を持つ`ENOSPC`は、そのファイルを最も具体的に含む場所（一時ディレクトリがケースの中にあればその一時ディレクトリ）で決め、報告する空きとログのパスもそのファイルのもの（なければ最も近い親）とする。ファイル名の無い`ENOSPC`の`OSError`は、選ばれた候補のうち空きが16 MiB未満の側、なければ呼び出しが書いていた側とする
- `capa.scan`・`floss.strings`は、起動のたびに自分自身を一時ディレクトリへ展開する（PyInstallerの単一ファイル形式）。0以外で終了し（バージョンの取得でも解析でも。ツールの文面と終了コードは読まない）、PyInstallerの起動プログラムが選ぶ一時ディレクトリ（Linuxは`TMPDIR`、`TEMP`、`TMP`、OSの既定の順、WindowsはWin32の`TMP`、`TEMP`、`USERPROFILE`の順で、`_MEI`のディレクトリを作れるもの（理由を問わず作れない・存在しないものは飛ばし、残りが無ければ不明として一時ディレクトリを疑わない。名前のある`ENOSPC`は、起動プログラムが試しうるどの一時ディレクトリの下のファイルでも、その場所と決める）。サーバのPythonの一時ディレクトリとは別でありうる）の空きが16 MiB未満のときは、`E_TOOL_EXEC_FAILED`ではなく`E_DISK_FULL`（`location`は`temp`）とする（ADR-0216）。ケースと一時ディレクトリの両方が16 MiB未満でファイル名も無ければ`temp`を答える（これらは展開してから動くため）。判定は終了後に行うので、展開に失敗した後に空きが戻れば`E_TOOL_EXEC_FAILED`のままになる
- アドホックジョブは、ジョブのログディレクトリを作れないとき（`E_OPERATION_WORKER_SPAWN_FAILED`にしない）も、ワーカーの実行や終了項目の書き込みが容量不足で失敗したときも、同じコードと`location`で終える。`message`にパスを含めない。`location`は終了記録の`details`に残り、`get_operation_status`に公開項目は足さない
- それ以外の読み取りの失敗は従来どおり`E_INTERNAL`である

`E_RESOURCE_EXHAUSTED`は、証拠を読む操作（読み出し前の完全性検証を含む。「証拠参照系」）が、ホストのメモリ不足（OSの`ENOMEM`、実行系の`MemoryError`。例外の連鎖をたどって判定する）で読めなかったときに返す。`E_EVIDENCE_UNREADABLE`にしないのは、読めなかった原因が証拠ではないからである（ADR-0186）。`details`は`resource`（`memory`）・`artifact_id`・`reason`（OSが返した理由）で、サーバのパスを含めない。`message`は、証拠は変わっていないこと、他の処理が終わってから同じ呼び出しを送り直せることを示す。アドホックジョブの終了記録も同じコードと文面で終える。再投入してよいことは`message`と`details.resource`で示し、ツールの契約に`retryable`は持ち込まない。

### 調査記録系

| コード | 意味 |
| ------ | ---- |
| `E_RECORD_CONFLICT` | `base`が調査の最新の更新番号でない。何も書かれない。`details`は`latest_update_no`・`latest_report_no`。最新を読んで書き直す |
| `E_RECORD_INVALID` | 入力が規約に合わない（理由の無い撤回、参照先の無い参照、重複した原位置の観測、語彙外の値、同じ`update_id`の別の内容、`from_report`の報告の更新番号が`as_of`より後ほか）。`details`は`op`の位置・項目と、重複した観測の`existing_id`。`locator`の形の誤りは`field: "locator"`・`locator_field`・取りうる`valid_tools`・`valid_kinds`・`required_fields`。報告の`rows`の誤りは、呼び出し全体の分をまとめて`field: "rows"`・`row_errors`・`row_errors_total`・`row_errors_omitted`・`failed_marks`で返す。`row_errors`は先頭の50件で、各件は`op`（`check`には無い）・`section_id`・`mark`（読めなければnull）・`row`（節の`rows`の0始まりの位置。`rows`全体の誤りはnull）・`code`（`shape`・`repeated_mark`・`other_case`・`ref_stale`・`row_missing`・`not_readable`・`column_missing`・`where_mismatch`）・`reason`（最長500文字。行の値は含めない）。`failed_marks`は節IDから誤った`mark`の配列への対応で、上限なくすべて挙げる |
| `E_RECORD_LIMIT` | 容量の上限（項目の長さ・節・報告・呼び出し・操作の数）を超える。切り捨てず、何も書かれない。`details`は上限の名前と値 |
| `E_RECORD_NOT_FOUND` | `investigation_id`・報告の番号・`as_of`の更新番号が無い、または調査がまだ無い |
| `E_RECORD_UNAVAILABLE` | 現在の世代の記録のファイルがあるのに開けない・`meta`が読めない・`meta`が名前と合わない・未知の版・壊れている、または書き込めない。ファイルがまだ無いのは「調査はまだ無い」で、エラーではない。容量不足は`E_DISK_FULL` |

調査記録系のエラーは、証拠にも依頼の内容にも依らない。`details`は、サーバのパスを含めない（`docs/design/03-data-model.md` 3.8節）。

### 内部障害

| コード       | 意味         |
| ------------ | ------------ |
| `E_INTERNAL` | 想定外の障害 |

## 警告コード

失敗ではないが呼び出し側が認識すべき事象は、結果エンベロープの`warnings[]`へ返す。

| コード                            | 意味                                                                                                                          |
| --------------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `W_EVIDENCE_TRUNCATED`            | 読み出し上限により内容を切り詰めた                                                                                            |
| `W_EVIDENCE_RANGE_ADJUSTED`       | 符号単位境界に合わせて取得範囲を切り下げた                                                                                    |
| `W_EVIDENCE_ODD_LENGTH_TAIL`      | UTF-16と判定したファイルが奇数長で、末尾1バイトがテキストとして返せない                                                       |
| `W_EVIDENCE_SEARCH_MEMORY_ASCII_ONLY` | `search_strings`のリテラルがASCII以外の文字を含み、ASCIIの文字列だけを持つメモリイメージのTSVを読んだ（そこでは見つからない） |
| `W_EVIDENCE_DUMP_MANIFEST_UNREADABLE` | `derived_files`のダンプのマニフェストを読めない・形が不正で、`list_evidence_files`が`dump`を`null`として列挙した（`docs/design/09-result-store.md`「`dumped/`」） |
| `W_ADHOC_DUMP_PARTIAL` | ダンプのジョブが一部の対象を書き出せないまま、書き出せた分を登録した（`get_operation_status`の`warnings[]`）。`dump_failures`に書けなかった対象を返す |
| `W_ACCESS_LOG_WRITE_FAILED`       | `access_log.sqlite`への追記に失敗した（参照自体は成功）                                                                       |
| `W_ADHOC_INPUT_INCOMPLETE` | ファイルを対象にする解析が、欠けた部分のある入力を読み、行の数が「ファイルにあった数」の下限である（`get_adhoc_result`の`warnings[]`）。`evtx_dump.records`と`prefetch.*`は`coverage`で、読めなかったチャンクと欠けたレコード数（EVTX）、`status`・`incomplete_fields`・`errors`・`zero_pages`（Prefetch）を返す（`docs/mcp/06-evidence-access.md`「結果の網羅性」「Prefetch」） |
| `W_ADHOC_SEARCH_STALE` | IOCの一括検索の後に、走査の対象のストア・抽出済みの文字列・テキストのファイルが増えた・変わった・消えた（`get_adhoc_result`の`warnings[]`と`stale`） |
| `W_ADHOC_ROW_UNPARSED`            | `query_registry_adhoc`の検索結果に、一意に分割できず生の行（`raw`）で返した行がある                                           |
| `W_ADHOC_VALUE_TRUNCATED` | `query_registry_adhoc`の結果に、`value_data`（生の行では`raw`）の一部だけを返した行がある（`value_data_truncated: true`）。値の全体は`mode=key`でその`key_path`を指し、生の行（`key_path`を持たない）の全体は同じ検索条件で、`max_value_chars`・`value_offset`を指定して読む |
| `W_REGISTRY_DIRTY_HIVE_NO_LOGS`   | `query_registry_adhoc`が、ダーティで`.LOG1` / `.LOG2`の無いハイブをRECmdへ渡さずに飛ばした                                    |
| `W_RECMD_HITS_AMBIGUOUS`          | `query_registry_adhoc`の検索で、RECmdの出力から当たりを確定できないハイブがあった（当たりの数と当たりの行の数が違う、または出力が読めなかったハイブと同じ形の行で終わる）。そのハイブは結果の`ambiguous_hives`に挙げ、当たりの行は分割せず`raw`で返した（`from` / `to`があれば返らない）。そのハイブの行がすべてそろっているとは限らない |
| `W_RECMD_VALUE_NAME_UNREADABLE`   | `query_registry_adhoc`の結果に、RECmdが値の名前を読めず（`(Unable to determine name)`）、`value_name`を`null`で返した行がある |
| `W_REGISTRY_HIVE_UNREADABLE`      | `query_registry_adhoc`の`mode=key`・検索モードで、RECmdがハイブの中身を読めなかった（`hive(s) could not be processed`）。そのハイブは結果の`unread_hives`に挙げ、行が無いことはキーや値が無い証拠にならない |
| `W_REGISTRY_KEY_NOT_FOUND`        | `query_registry_adhoc`の`mode=key`で、RECmdが読めたハイブのどれにもキーが無かった（読めたハイブが1つ以上ある）。パスの綴りと形（ルートの名前から始めるか省く）を確かめる |
| `W_REGISTRY_KEY_TIMES_UNREADABLE` | `query_registry_adhoc`が、一致があった検索・`written_keys`で、yarpがハイブを開けない、トランザクションログを適用できない、またはキーの名前を拒み（ADR-0241）、そのハイブのキーの時刻を返さなかった。そのハイブは結果の`key_times_unread_hives` |
| `W_QUERY_FIELDS_OMITTED`          | `fields`省略により既定射影を適用し、一部の列を返していない                                                                    |
| `W_QUERY_SOURCE_NOT_COMPLETED`    | 読むソースの最後の実行が完了していない（`canceled` / `failed` / `running` / `skipped`）。詳細は`incomplete_sources[]`                     |
| `W_QUERY_SOURCE_EMPTY` | 読むソースの実行がすべて完了し、どれも行を1件も出さなかった。条件によらず0件である（`docs/mcp/02-query-contract.md`「行を1件も出さなかったソース」） |
| `W_QUERY_ARTIFACT_NOT_FOUND` | 読むCapabilityの型のアーティファクトが範囲のどのホストにも無く、ホストのディスクイメージにプロファイルを適用して抽出済みである。抽出が型のアーティファクトを登録せず、解析は始まっていない（イメージにファイルが無いとは限らない）（`docs/mcp/02-query-contract.md`「型のアーティファクトが無いソース」） |
| `W_QUERY_ARTIFACT_NOT_REGISTERED` | 読むCapabilityの型のアーティファクトが範囲のどのホストにも登録されていない。ディスクイメージを抽出していない、プロファイルを適用しない抽出（`--path`のみ）である、手で登録したものだけ、または型が抽出の作らないもの（`memory_dir`）である |
| `W_QUERY_EXTENSION_DOT` | 拡張子の列（点なしで格納）への`eq`・`ne`・`in`・`not_in`が`.`で始まる値を含み、結果が0件である。0件の原因とは限らない入力形式の注意で、`eq`・`in`は点を外して問い直し、`ne`・`not_in`は格納値の形を確かめて決める（`docs/mcp/02-query-contract.md`「点を付けた拡張子の条件」） |
| `W_QUERY_NULL_EXCLUDED` | `query_records`・`summarize_records`の結果が0件で、`where`のある列がnullであるために外れた行がある（`null_excluded[]`に列と行数）。`rows`は条件に合うはずの行の数ではない。その列の条件を`is_null`に置き換えて`query_records`で問い直す（`summarize_records`の`where`は`is_null`を受け付けないので、同じ範囲と`source`で`query_records`に移す。`docs/mcp/02-query-contract.md`「nullの行が外れた0件」） |
| `W_QUERY_VALUE_TRUNCATED` | `query_records`・`query_by_intent`・`get_adhoc_result`の結果に、文字列の値の一部か、配列の要素の一部だけを返した行がある（行の`_truncated`に場所と、元の文字数か要素の数）。全体は、そのページを同じ引数（`cursor`・`limit`を含む）で`max_value_chars`・`value_offset`（配列なら`max_array_items`・`array_offset`）だけを変えて取り直して読む（`docs/mcp/02-query-contract.md`「値の長さ」） |
| `W_QUERY_PAGE_SIZE_LIMITED` | `query_records`・`query_by_intent`・`get_adhoc_result`・`get_investigation_record`が、応答の大きさの上限（`mcp.query.max_response_chars`）のために、そのページに返せた行の一部を返さずに残した。続きは`next_cursor`で読む。1ページに多くの行を収めるには、`fields`で列を絞り、長い値が多ければ`max_value_chars`を下げる（`docs/mcp/02-query-contract.md`「応答の大きさ」）。`query_registry_adhoc`も同じ上限で行を残し、`truncated: true`とともに返す。カーソルは無く、続きは条件を変えて読む（`docs/mcp/06-evidence-access.md`「アドホッククエリ」） |
| `W_QUERY_TIME_FILTER_NOT_APPLIED` | `query_by_intent`が、時刻軸を持たないCapabilityの行を時刻条件なしでそのページに返した                                                         |
| `W_SUMMARIZE_DIMENSION_NULL`      | `group_by`の軸が対象ソースで全件nullだった                                                                                    |

`W_EVIDENCE_RANGE_ADJUSTED`は、UTF-16等のマルチバイト符号化で要求範囲を符号単位境界へ切り下げた場合に返す
（`docs/mcp/06-evidence-access.md`「マルチバイト符号化での取得範囲」）。要求範囲と実際の範囲が黙って
食い違うと、オフセットを進めながら読む呼び出し側が境界のたびに1文字ずつ取りこぼす。`range`と併せて使う。

`W_EVIDENCE_ODD_LENGTH_TAIL`は**ファイルの性質**を表し、要求した範囲に依存しない。UTF-16と判定した
ファイルの`size`が奇数のとき、`content_kind`・`charset`を返す全レスポンスで返す（同章「奇数長ファイルの
末尾バイト」）。当該バイトはテキストとしてはどの範囲にも現れず、`encoding=hex`・`hexdump`でのみ到達できる。
切り詰められた収集物を「読めないバイナリ」に落とさずに扱うための表明であり、欠けを黙って埋めない。

`W_QUERY_FIELDS_OMITTED`は、`details`等の大きな列が既定で省かれていることをモデルへ明示するために返す。
省略に気づかないまま「情報が存在しない」と結論されることを防ぐ目的であり、`applied_fields`と併せて使う。

`W_QUERY_SOURCE_NOT_COMPLETED`も同じ目的を持つ。最後の実行がキャンセル・失敗・異常終了で終わったソースの行は、
最後にコミットされた行（前回の完了時の行、またはコミットの後に失敗した実行の行）か、行が無いかのいずれかである。
後者が「該当なし」と読まれることと、前者が完了した解析結果として扱われることを防ぐため、行は消さずに返し、ソースを`incomplete_sources[]`で示す。受けた側は`get_case_status`で
原因を確かめ、`start_analysis`で再実行する（`docs/mcp/02-query-contract.md`「最後の実行が完了していないソース」）。

`W_QUERY_SOURCE_EMPTY`も同じ目的を持つ。解析は完了したがソースが行を1件も出さなかったことを示し、0件が「条件に合う行が無い」と読まれて
条件を変えた問い直しが繰り返されるのを防ぐ。データが無いのか、ツールが見つけられないのか（メモリに残っていないキー等）はこの警告では分からないため、
受けた側はディスクのアーティファクトで同じ情報を確かめる（`docs/mcp/02-query-contract.md`「行を1件も出さなかったソース」）。

`W_QUERY_ARTIFACT_NOT_FOUND`・`W_QUERY_ARTIFACT_NOT_REGISTERED`は、アーティファクトが無いために`_meta.json`もストアも無い0件を、「解析が空だった」場合から分ける。
前者はディスクイメージを抽出して見つからなかった、後者は抽出していない・登録していないことを示し、受けた側が`start_extraction`を呼ぶか、別の資料で確かめるかを選べる。
`W_QUERY_EXTENSION_DOT`は、点なしで格納する拡張子に点付きの値を渡した0件を、「該当なし」と読ませない（ADR-0243）。

`W_SUMMARIZE_DIMENSION_NULL`も同じ目的を持つ。集約の対象の行が軸の値を1つも持たない場合
（`event_timeline`で接続元を記録しないイベントに絞った`group_by=["src_ip"]`等）は、「null 1グループ」が
返る。これを「送信元IPの記録が無い」と解釈されることを防ぐため、警告を1回返し（どの軸かは、全グループでその軸が
nullであることから`items[]`で読める）、値を持つ
ソースを、`capability`を指定した`list_capabilities`の`sources[].summarizable_fields`で確認するよう促す。

`W_QUERY_TIME_FILTER_NOT_APPLIED`は、`query_by_intent`に`from` / `to`を与えたとき、intentが解決した
Capabilityのうち時刻軸を持たないもの（`vol_windows_malware_malfind`等）の行を、時刻条件なしでそのページに返した場合に返す。範囲指定の
結果に範囲外の行が混じる理由を、呼び出し側が結果だけから読めるようにするためである
（`docs/mcp/02-query-contract.md`「時刻条件と`source`」）。警告はページごとに判断し、そうしたCapabilityが読む対象に含まれていても、そのページに行が無ければ返さない。範囲内の行だけのページに警告があると、範囲外の行が混じったと読まれるためである。

## 互換性方針

- `error_code`は機械可読契約として安定管理する
- `message`は人間向けのため変更可能
- `details`は追加キーを許容する
- コードの削除および意味変更は破壊的変更として扱う
