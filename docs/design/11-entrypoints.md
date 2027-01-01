# 11. エントリーポイント

## 11.1 CLI（argparse）

- `create-case`（`--case-id <id>` / `--name <name>` / `--description <text>`）: ケースメタ情報を検証し、host/artifact未登録のcanonical case.yamlを生成する。`--case-id`は必須、`--name`省略時は`case_id`を既定値とする。ケース定義の生成のみを担い、解析開始は`run`で行う
- `run`（`--case-id <id>` / `--host-id` / `--artifact-id` / `--force` / `--keep-orphan-sources <reason>` / `--secrets <path>` / `--background`）: 既存ケースを指定して解析を開始する。既定は差分実行。`--host-id`指定時は対象ホストに絞り、両方を指定時は当該アーティファクトに絞り込む。`--artifact-id`の単独指定はエラーとし、`--host-id`との併用が必須（`reanalyze`と同じスコープ規則。MCPの`start_analysis`はどちらのモードでも同じ`host_id` / `artifact_id`を受ける）。`--force`時は完了済みタスクも再実行し、対象Capabilityの`normalized.sqlite`/`normalized.json`を再生成する。`--keep-orphan-sources <reason>`は、現在の設定で有効なRunnerではないソースの行を消さずに残し、理由を操作ログへ記録する（8章「Runner構成変更時のクリーンアップ規約」）。`--secrets`は本節「ブラウザ復号の秘密ファイル」のJSONをこの実行だけに渡す。`--background`時は操作を予約してワーカーを起動し、`operation_id`・ワーカーPID・ログ保存先を表示して直ちに終了する。スコープ、`--keep-orphan-sources`、`--secrets`はworkerへ保持する。表示するPIDの定義と、確定しない場合に省略する規約は7章を正本とする。実行と状態更新の規約も7章に従う
- `reanalyze`（`--case-id <id>` / `--host-id` / `--artifact-id` / `--capability`（複数回指定可） / `--keep-orphan-sources <reason>` / `--secrets <path>` / `--background`）: 完了済みを含む対象タスクを強制再解析する。`--keep-orphan-sources`・`--secrets`は`run`と同じ。`--host-id`指定時は対象ホストに絞り、両方を指定時は当該アーティファクトに絞り込む。`--artifact-id`の単独指定はエラーとし、`--host-id`との併用が必須。`--capability`はこのスコープをさらにCapability名で絞り、`--host-id`・`--artifact-id`と独立に併用できる（例: ケース全体で`registry_entries`だけを作り直す）。未知のCapability名は`host_id`が見つからない場合と同じ`E_INPUT_NOT_FOUND`でどのタスクも始めずに失敗する（CLIには`query_records`のような専用コードが無く、未登録の識別子は既存の`host_id`/`artifact_id`と同じ`E_INPUT_NOT_FOUND`の系列を使う。MCPの`start_analysis`はMCP自身の既存の慣例に合わせて`E_QUERY_CAPABILITY_NOT_FOUND`を返し、両者の違いはそれぞれの面の既存の語彙に従った結果であって見落としではない）。省略時は従来どおり全Capabilityが対象（`rules_digest`の食い違いを示す警告からこのオプションを指す。7章「`rules_digest`の食い違い」）。`--background`時もhost/artifact/capabilityスコープと秘密ファイルのパスを保持して内部ワーカーを起動し、7章の実行・キャンセル規約に従う
- `status`（`--case-id <id>` / `--table` / `--json` / `--config <path>`）: 処理進捗を表示する。既定は人間向けの整形テキストで、`--table`はその明示指定とする。`--json`は`CaseStatus`（3.5節）をJSONで出力し、最上位に`adhoc_jobs`（本節「`status`表示仕様」）を足す。`--table`と`--json`は排他とし、同時指定はエラーとする。表示内容は本節「`status`表示仕様」に従う
- `version`: プロダクトversionを標準出力へプレーン文字列1行で表示する
- `cancel`（`--case-id <id>` / `--operation-id <id>`）: 実行中ジョブをキャンセルする。`--operation-id`を省くと`run.lock`の保持者を止め、指定するとその操作だけを対象にする。アドホックジョブ（受理記録の`details.operation`が`adhoc_analysis`・`adhoc_derivation`・`indicator_search`）はジョブだけを止め、待機と結果の表示は7章「アドホックジョブのキャンセル」による。それ以外は`run.lock`の保持者がその操作であるときだけ止め、拒否のコードは`docs/mcp/07-tool-catalog.md`「`cancel_analysis`」と同じとする（保持者なしは`E_STATE_NOT_RUNNING`、別の操作は`E_OPERATION_NOT_CURRENT`、中断できない操作は`E_STATE_CONFLICT_RUNNING`）。`run.lock`の操作では、中断要求の受理時点では成功とせず、対象ケースの実行中タスクがすべて停止し状態ファイルへの反映が完了した時点で成功を返す。`cancel`はロックを解除せず、7章のキャンセル要求を作成してワーカーの完了を待機する。待機は既定300秒で打ち切り、`E_STATE_CANCEL_TIMEOUT`と保持者情報を返す（7章「キャンセル完了条件」）。フォアグラウンド実行とバックグラウンド実行を区別しない
- `unlock`（`--case-id <id>` / `--confirm`）: 異常終了で残留した`run.lock`（7章「ケース実行ロック」）を解除する。保持者情報（`pid`・`hostname`・`operation`・`acquired_at`）を表示し、`--confirm`なしでは解除しない。稼働中プロセスのロックを奪うと同一ケースへの二重書き込みを招くため、保持者が停止済みであることの確認は利用者の責任とする。保持者が停止しても、タスクの子プロセスが終わるまでに通常1秒未満、例外ではそれ以上かかりうる（7章「並列化の方針」）ため、子プロセスと外部ツールも残っていないことを確かめるのが確実である。CLIのみで提供し、APIおよびMCPでは公開しない。ロックはプロセスとホストに紐づく事実であり、その生死の確認は当該マシン上の操作を要するためである
- `add-host`（`--case-id <id>` / `--host-id <id>` / `--os <windows|linux>` / `--hostname <name>` / `--dry-run`）: 単一ホストを追加する。ホスト定義のみを`case.yaml`へ追記し、解析は開始しない
- `add-host-batch`（`--case-id <id>` / `--file <hosts.yaml>` / `--dry-run`）: バッチ定義YAMLを読み込んで複数ホストを追加する
- `purge-withdrawn`（`--operation-id <id>` / `--cases-dir <dir>` / `--dry-run` / `--confirm`）: 撤去は成立したが物理削除が完了しなかった削除（4.7節）を完了させる。対象は`operation_id`で指定し、撤去時に永続化された記録に裏づけられる場合のみ実行する（記録が無い、読めない、内容が不足・不正、または名指された退避先が存在しない場合は`E_STATE_WITHDRAWN_UNRECORDED`）。退避先は指定された`--cases-dir`と記録の世代名から解決する。完了時は当該アーカイブへ`case_delete`を追記し、そのうえで記録を削除する。追記できない場合は記録を残す。撤去先が既に無い場合は記録の`phase`に従い、`withdrawn`なら未記録の完了だけを条件付きで追記して記録を削除し、`withdrawing`なら記録だけを削除してアーカイブへは追記しない。同じ撤去を複数の`purge-withdrawn`が同時に回復しても、完了はちょうど1件になる。回収自体が失敗した場合は`E_STATE_CASE_PURGE_INCOMPLETE`を返し、撤去先と記録をそのまま残す。`unlock`と同様、異常終了が残したものを利用者が明示的に回収するための操作であり、CLIのみで提供し、APIおよびMCPでは公開しない
- `delete-host`（`--case-id <id>` / `--host-id <id>` / `--dry-run` / `--confirm`）: 単一ホストを削除する。ホスト定義と、配下の全アーティファクトに紐づく解析結果・ステータスを削除する（整合性表を含む）
- `delete-host-batch`（`--case-id <id>` / `--file <hosts.yaml>` / `--dry-run` / `--confirm`）: バッチ定義YAMLを読み込んで複数ホストを削除する
- `add-artifact`（`--case-id <id>` / `--host-id <id>` / `--type <artifact_type>` / `--path <path>` / `--artifact-id <id>` / `--metadata <json>` / `--dry-run`）: 既存ホストに単一アーティファクトを追加して`case.yaml`に登録する。`--type list`指定時は登録処理を行わず、指定可能なartifact type一覧を標準出力へ1行1値で表示して終了する。解析は`run`で明示的に行う
- `add-artifact-batch`（`--case-id <id>` / `--file <artifacts.yaml>` / `--dry-run`）: バッチ定義YAMLを読み込んで複数アーティファクトを追加する
- `delete-artifact`（`--case-id <id>` / `--host-id <id>` / `--artifact-id <id>` / `--dry-run` / `--confirm`）: 単一アーティファクトを削除する。`case.yaml`上の定義と、該当アーティファクトに紐づく解析結果・ステータスを削除する。対象が派生アーティファクトの場合は`extract_manifest.json`の当該エントリと`extracted/`配下の実体も削除する（15.9節）。対象が`derived_files`の場合は`dumped/`配下の実体とマニフェストを削除する。対象の型によらず、対象を入力にした`derived_files`を連鎖の先まですべて削除する（4.8節「派生のジョブが書き出した派生アーティファクト」）。ディレクトリ型の整合性表（3.3節）は削除する（`replace-artifact`は新しい入力から書き直す）
- `delete-artifact-batch`（`--case-id <id>` / `--file <artifacts.yaml>` / `--dry-run` / `--confirm`）: バッチ定義YAMLを読み込んで複数アーティファクトを削除する
- `delete-adhoc-job`（`--case-id <id>` / `--operation-id <id>`（複数可） / `--dry-run` / `--confirm`）: アドホックジョブ（MCPの`start_adhoc_analysis`・`start_adhoc_derivation`が受理したもの）のジョブディレクトリを削除する。解析のジョブでは保存した行が消える。派生のジョブでは要求と終了の記録だけが消え、登録済みの派生アーティファクトは消えない（その削除は`delete-artifact`）。活動中のジョブと、登録済みのアーティファクトの`derived_from.basis`が指すジョブは`E_STATE_CONFLICT_RUNNING`で拒否する（7章「アドホックジョブ」）。ジョブディレクトリが無い`operation_id`は`E_INPUT_NOT_FOUND`とする。複数を指定した場合は、1つでも拒否されるものがあれば何も削除しない。ケース実行ロックを取らないため、解析・抽出の実行中でも使える
- `replace-artifact`（`--case-id <id>` / `--host-id <id>` / `--artifact-id <id>` / `--path <new_path>` / `--dry-run` / `--confirm`）: 登録ミスの修正のため、既存アーティファクトを新しい入力へ差し替える。旧解析結果を削除し、`status.json`の当該エントリを削除する。再解析は`run`で行う。sha256相違を重複チェックの例外として受け付ける（4.4節）。対象が派生アーティファクトの場合は`extract_manifest.json`の当該エントリと`extracted/`配下の実体も削除する（15.9節）。`derived_files`と、対象を入力にした`derived_files`の連鎖は`delete-artifact`と同じく扱う（4.8節）。ディレクトリ型の整合性表（3.3節）は削除する（`replace-artifact`は新しい入力から書き直す）
- `extract`（`--case-id <id>` / `--host-id <id>` / `--artifact-id <disk_image_id>` / `--partition <key>` / `--snapshots` / `--profile <name>` / `--path <glob>` / `--as-artifact-type <type>` / `--profiles-dir <dir>` / `--drop-adhoc` / `--drop-path <glob>` / `--list-adhoc` / `--ask-key` / `--key-file <path>` / `--tools-config` / `--force` / `--dry-run` / `--confirm` / `--background`）: 登録済み`disk_image`からアーティファクトファイルを抽出し、派生アーティファクトとして`case.yaml`へ登録する。`--path`指定時は抽出プロファイルによらず指定パスを抽出し、記録済みのアドホック集合へ追加する（アドホック抽出）。`--drop-adhoc`は既存のアドホック記録と実体を全撤回し、`--drop-path`は指定した記録済みパターンのみを撤回する（15.9節）。`--list-adhoc`は抽出を行わず記録済みパターンを一覧表示して終了する。`--tools-config`（既定`config/tools.yaml`）は、生成型ターゲット`unallocated_strings`が使う`tools.pstrings`を読む設定であり（15.4節「未確保領域の文字列」）、`--background`ではworkerへ保持する。`--background`時の起動と状態管理は7章、原子的な抽出物の公開は15章に従う。解析は`run`で明示的に行う
- `prune-extracted`（`--case-id <id>` / `--host-id <id>` / `--artifact-id <disk_image_id>` / `--dry-run` / `--confirm`）: `extracted/`配下の実体のみを削除する。`case.yaml`の派生アーティファクト定義と`extract_manifest.json`は保持する
- `verify-artifact`（`--case-id <id>` / `--host-id <id>` / `--artifact-id <id>` / `--background`）: ケースのアーティファクト（`--host-id`・`--artifact-id`で絞る。`--artifact-id`は`--host-id`が要る）のすべてのファイルを読み、記録されたハッシュと照合する。他の操作の検証と違い、24時間以内の検証の再利用（3.3節「検証結果の再利用」）を**しない**。成功したら、再利用の記録を書き直す。最終報告の前に、再利用の期間を締めるために使う。ケース実行ロックを取る（`run`・`extract`が動いている間は拒否する）
- `delete-case`（`--case-id <id>` / `--dry-run` / `--confirm`）: ケースを削除する。`case.yaml`・`status.json`・全ホスト配下の解析結果を含むケースディレクトリ一式を削除する。削除前に`operations_log.sqlite`・`access_log.sqlite`を監査アーカイブ領域へ退避し、`case_delete`は退避先へ記録する（4.7節）
- `validate-config`（`--config <path>` / `--mcp-config <path>`）: `config/config.yaml`と`config/mcp.yaml`を読み込み、5章「カテゴリ語彙の整合性検証」のV1〜V3、「Capability割り当ての整合性検証」のV4、「Runnerレジストリとの整合性検証」のV5、「HTTPバインドの検証」のV6を検証する。ケース指定は不要。設定ファイルのみを対象とし、解析結果や`case.yaml`は参照しない
- `export-report`（`--case-id <id>` / `--investigation-id <id>` / `--report <n>` / `--output <path>` / `--without-records`）: 調査記録に保存した報告を、出典の付録を持つ1つのHTMLに書き出す。契約は本節「`export-report`仕様」を正本とする
- `setup-tools`（`list` / `install` / `update` / `update-rules` / `pin`）: 外部解析ツールの取得・更新と、導入する版の固定を行う。ケース指定は不要。契約は本節「`setup-tools`仕様」を正本とする

`delete-artifact` / `replace-artifact` / `delete-host` / `delete-case`は、対象にMCPの`start_adhoc_analysis`・`start_adhoc_derivation`が受理したアドホックジョブがあれば、その結果も削除する。活動中のジョブ（実行中・開始待ち）があれば`E_STATE_CONFLICT_RUNNING`で拒否し、`--dry-run`も同じ条件で拒否する（7章「アドホックジョブ」）。拒否のメッセージには活動中のジョブの`operation_id`を含める。ジョブの結果は保持期限で消えず、不要になったものは`delete-adhoc-job`で削除する。IOCの一括検索（`start_indicator_search`）の結果は、走査したアーティファクトのどれかを削除・差し替えすると削除し、削除の確認と`--dry-run`は消える件数を示す。`status`は、一括検索のジョブのツールを`indicator_search`、ホストとアーティファクトを`-`（`--json`では`null`）で示す。CLIにジョブを投入するコマンドは無い。活動中のジョブは`status`で一覧し、`cancel --operation-id`かMCPの`cancel_analysis`で止める。ジョブのワーカーはCLIのサブコマンドではなく、内部モジュールとして起動する（本節のコマンド一覧には現れない）。派生のジョブは、解析・抽出の実行中でも`case.yaml`へ`derived_files`を加える（7章「ケース定義の書き込みロック」）。`case.yaml`を書くコマンドは、書き戻しの直前に同じロックの内側で`case.yaml`を読み直し、自分の変更だけを適用する。

ケース識別子はケースを対象とする全サブコマンドで`--case-id`オプションとして受け取り、位置引数では受け取らない。`version`・`validate-config`・`setup-tools`・`mcp`（11.4節）はケースを対象としないため`--case-id`を持たない。`purge-withdrawn`は撤去済みで`case.yaml`が既に存在しないケースを対象とするため、`--case-id`ではなく`--operation-id`で対象を指定する（4.7節）。

### コマンド一覧と実装状態

本節が定義するサブコマンドを次に列挙する。各コマンドはこの表に1回だけ現れ、CLIパーサーの実装がこの表と一致していることをテストで検証する（14.9節）。

| コマンド                | 状態             | 備考                                           |
| ----------------------- | ---------------- | ---------------------------------------------- |
| `create-case`           | 実装済み         |                                                |
| `add-host`              | 実装済み         | `--dry-run`は未実装（12章）                    |
| `add-host-batch`        | 設計済み・未実装 | 12章「CLI/APIの未着手機能」                    |
| `add-artifact`          | 実装済み         | `--dry-run`は未実装（12章）                    |
| `add-artifact-batch`    | 設計済み・未実装 | 12章「CLI/APIの未着手機能」                    |
| `delete-host`           | 実装済み         |                                                |
| `delete-host-batch`     | 設計済み・未実装 | 12章「CLI/APIの未着手機能」                    |
| `delete-artifact`       | 実装済み         |                                                |
| `delete-artifact-batch` | 設計済み・未実装 | 12章「CLI/APIの未着手機能」                    |
| `delete-adhoc-job`      | 実装済み         |                                                |
| `replace-artifact`      | 実装済み         |                                                |
| `extract`               | 実装済み         | `--snapshots`とFDE鍵オプションは未実装（12章） |
| `prune-extracted`       | 実装済み         |                                                |
| `verify-artifact`       | 実装済み         |                                                |
| `run`                   | 実装済み         |                                                |
| `reanalyze`             | 実装済み         |                                                |
| `cancel`                | 実装済み         |                                                |
| `status`                | 実装済み         |                                                |
| `unlock`                | 実装済み         | CLI専用。APIおよびMCPでは公開しない            |
| `purge-withdrawn`       | 実装済み         | CLI専用。`--operation-id`で対象を指定する      |
| `delete-case`           | 実装済み         |                                                |
| `version`               | 実装済み         |                                                |
| `validate-config`       | 実装済み         |                                                |
| `setup-tools`           | 実装済み         | サブコマンド`list` / `install` / `update` / `update-rules` / `pin` |
| `mcp`                   | 実装済み         | 11.4節。`--transport stdio` / `http`           |
| `export-report`         | 実装済み         |                                                |

「設計済み・未実装」のコマンドは仕様を最終形として維持し、パーサーには登録しない。未実装のコマンドやオプションを受理したように見せないことを実装上の要件とする（12章「extractステージの未実装機能」と同じ方針）。

`version`が表示する値の正本はリポジトリルートの`VERSION`ファイルとし、形式は5章「バージョン番号表」に従う（CalVer `YYYY.MM.MICRO`にプレリリースの`aN`・`bN`・`rcN`を付けられる。例: `2026.5.0`、`2026.12.0a1`）。

### `export-report`仕様

調査記録（MCP 07章`record_investigation`）の報告を、人が読むための1つのHTMLファイルにする（ADR-0313）。調査記録とケースのデータは読むだけで、外部ツールは起動しない。MCPのツールにはしない（HTML全体が応答に載り、会話の文脈を使うため）。

- 対象: `--report`を省くと最新の版。調査記録・版が無ければ失敗する。保存していない報告は扱わない
- 出力: `--output`のファイル1つ。ファイルは`0600`で作る（POSIX。Windowsは出力先フォルダーの権限を継ぐ）。既にあるファイルは上書きしない。ケースディレクトリの下は指定できない
- 構成: 左に目次（節と末尾の見出し）。本体の先頭に注意書き・ケース・調査・版の番号・保存した時刻・書き出した時刻（UTC）・AtoAmiの版。続けて節を順に並べ、最後に「所見と根拠」を置く。節の本文の前には、その節が引く所見・候補・直接の観測の一覧（末尾への内部リンク）を置き、末尾の所見・候補は引く節へ戻るリンクを持つ。末尾の所見・候補は、見出しの下にID（と版の表示）を書き、項目は表にする。引く節へのリンクは表の上の方に置く（所見は対象・期間・節・ホスト・別の説明・問い、候補は節・ホスト・理由・次の確認の順）。直接引いた観測は、観測の上の1行に節へのリンクを持つ。直接の観測の区分には、節が直接引き、この報告が引くどの所見・候補も支えにしていない事実であることを1文で添える（区分が無ければ出さない）。版の番号は、直した記録（版が2以上）には `revised, version 2`、現在の判断でない版と撤回した版にはその旨と番号を書き、版が1つだけの記録には書かない。畳む部分には常に版の番号を書く。所見の文・別の説明・事実など調査者が書いた文は、エスケープと隠れた文字の表示をしたうえで普通の文字で出し、等幅のcodeは原位置の値と畳んだ中の値に使う
- 節の出典: 節が直接引く観測（`observation_ids`）と、節の`finding_refs`・`candidate_refs`が指す版の観測の両方。最新の版ではなく、指された版を読む（`role: note`で引く古い版・撤回の版も同じ）。観測は、報告を保存した更新の時点の版を書く
- 引用の無い報告: どの節も所見・候補・観測を引かない報告（スキルの「報告だけ」の保存）では、節の一覧・末尾の章・目次の項目・印の説明を出さず、記録した所見や観測を引かないこと、出典は本文にあるものだけであることを1文で書く。先頭と標準エラーの注意書きは、本文だけを含むと書く。引用の無い節には、節の一覧の箱を出さない
- 末尾のまとめ方: 次の順に、空の区分は省いて置く。(1)`role: assert`で引いた所見（最初に引く節の順）、(2)`role: assert`で引いた候補、(3)`role: note`で引いた古い版・撤回の版の所見と候補（現在の判断ではないと示す。添える観測は「その版が支えにしていた観測」と書き、撤回・置き換えの根拠と読めないようにする。撤回の理由と根拠は変更の記録にあり、ここには書かない）、(4)(1)〜(3)のどれにも含まれない、節が直接引く観測。所見は、所見の文・根拠の印・問い・対象・期間・ホスト・別の説明と、支える観測を書く。候補は、相手（`counterpart`）・理由・次の確認と観測を書く。観測は時刻の順（時刻が無いものは後ろ）に並べる
- 観測: 全体は最初に置く場所へ1回だけ書き、ほかの所見・候補では時刻と事実の1行とそこへのリンクにする。表に出すのは、時刻と時刻の意味、事実、ホスト、原位置の順。撤回された観測は、1行の抜粋でもそう示す。時刻は秒より下の末尾の0を省き、保存した値は畳む部分に書く
- 原位置の短い形: 値は`locator`から取る。`row`は、Capabilityの一意キーの宣言のうち`source_file`と、行を識別する列（`record_id`等）を、`locator.where`の値で`Security.evtx · record_id 7495`のように書く。一意キーの列が無いCapability（パターンB）は`where`の等値の条件を書く。`hit`は`path`と`offset`、`evidence_entry`は`path`、`memory_region`は`region_id`、`adhoc_row`はツールと`_row`、`group`はまとめた値、`call`は引数の`path`。作れないときは`locator`をそのまま書く。1つの値は200文字で切る。Capabilityごとの表示の規則は持たない
- 畳む部分: 観測ID・版・アーティファクト・ツールと引数・`locator`と、`row`と`adhoc_row`の引用では引いた行の項目は、`<details>`に畳む。行の項目のうち値が`null`のものは出さず、省いた数を書く（`Not shown: 11 columns without a value.`）。ほかの種類は呼び出しと位置だけを書き、呼び出しは実行しない。`--without-records`は行の項目を書かない
- 根拠の印: 所見の`confidence`は、`Basis: observed`・`Basis: supported`・`Basis: hypothesis`と文字で書き、無彩色の濃淡と枠線で分ける（赤・緑・青は使わない）。意味は調査の手引きの定義（元の行やバイトが直接示す内容・独立した証拠で結んだ推定・競合する説明が残る）とし、危険や安全の度合いではないことと、本文に書く確度（高・中・低）とは別のものであることを添える。所見の印は、本文の語からは付けない
- 本文の表の確度: 見出しのセルが`確度`か`Confidence`の列で、セル全体が段階の語1つ（`高`・`中`・`低`、`High`・`Medium`・`Low`、`高（High）`・`中（Medium）`・`低（Low）`。太字・斜体は問わない）のときだけ、語を囲む紫1色の濃淡の印で示す（セル全体は塗らない。高=濃い塗り、中=薄い塗り、低=破線の枠）。語は文字のまま残す。ほかの列、文の中の語、語に何か足したセル、ほかの言語には付けない。濃さは報告本文で示した判断の確度（所見の`Basis`とは別）で、危険や安全の印ではないことを1文で書く。固定の`class`を選ぶだけで、本文の文字列は`class`や属性に入れない
- 画面と印刷: 狭い画面では目次を本体の上に置く。長い連続する文字は見出し・本文でも折り返し、表は表の中で横に送る。印刷では目次を出さない。`<details>`は画面で開いたものだけが印刷される（行は大きくなりうるため、すべてを開いて印刷しない）。そのことをページに書く
- 行の特定: `row`は`locator.ref`（`_ref`）が指す1行だけを読む（ストアの世代と行の識別子。`where`に合う行は複数ありうるので使わない）。`adhoc_row`は`arguments.operation_id`の保存した結果の`_row`の1行だけを読む。世代が違う、ストアが書き込み中、読む間に世代が変わった、結果を削除した、指す行が無いときは、ほかの行で代えず、行の代わりに理由を書く
- 大きさ: 1つの値は4,000文字で切り、切ったことと元の文字数を示す。付録の行の合計が20 MiBを超えた後の引用は、行を書かずにその旨を書く
- 言語: 調査の題・節の見出し・本文にかな（ひらがな・カタカナ）があるときだけ`<html lang="ja">`を付ける（漢字が中国語の字形で表示されないようにする）。ほかは`lang`を付けない
- 本文の変換: Markdownの見出し・段落・表・箇条書き・強調・コード・水平線だけをHTMLにする。生のHTML・画像・リンク・自動リンクは、書かれた文字のまま表示する
- 本文の観測番号: 本文の地の文の`[obs:<観測ID>]`を、末尾のその観測の出典へのリンクにする（ADR-0315）。`obs:`と観測IDは記録のとおりで、大文字と小文字を区別する。IDの文字は記録の規則（`[A-Za-z0-9_.:@+-]`、128文字まで）。複数は`[obs:o2] [obs:o3]`と並べる（`[obs:o2, o3]`は扱わない）
  - 位置: 段落・表のセル・箇条書き・強調の中の文字。コード（インライン・ブロック）と本文の中の見出しでは文字のままにする。証拠から取った値はコードで書く決まりなので、値の中の同じ形はリンクにならない。Markdownが強調と読むID（`__x__`など）は文字のままになる
  - 対象: その節の引用に含まれる、記録済みの観測だけ。節の`observation_ids`と、節の`finding_refs`・`candidate_refs`が指す版（`role: note`の古い版・撤回の版を含む）の`observation_ids`の和である。同じ所見の指していない版だけが持つ観測、ほかの節だけが引く観測、記録の無いIDは、文字のままにする。撤回された観測はリンクにし、後ろに` (withdrawn)`を添える
  - 本文の「Security 7495」のような文字から記録を推測してつながない。番号の無い報告は、そのまま出す
  - 文字はそのまま残してリンクにする。`href`はサーバが振った観測の通し番号だけで作り、本文の文字列を属性に入れない
  - 文字のままになった番号は、書き出しを止めず、節の見出しと観測IDを標準エラーに出す
- 本文の行の印（ADR-0318）: 節の`rows`に`mark`・`ref`（`_ref`）・`where`を持たせ、本文の`[row:<mark>]`をその行へのリンクにする。`mark`は節の中で一意で、文字の規則と印の位置は観測番号と同じ。指した行は末尾に「本文が指す行」として節ごとに書く（行の大きさの上限は観測の行と合算）。行は観測ではなく、`fact`を持たず、所見の根拠にならない。`--without-records`でも印はリンクにし、リンク先には`mark`・行の指し先（ホスト・Artifact・Capability・source・行番号・パターンBの子の番号・世代）と、節の印ごとの`where`を残して、行の値は読まず出さない（`where`の値は観測の`locator`と同じく残る）
- 無害化: 調査記録と解析結果から来る文字列は、すべてHTMLとしてエスケープする。制御文字と、表示の向きを変える文字（U+202A〜U+202E・U+2066〜U+2069等）は`\u202E`の形の目に見える表記にする
- 固定の文字: 見出し・項目名・注意書きは英語
- 読み込みの禁止: スクリプト・フォーム・外部への参照を出力しない。`<meta http-equiv="Content-Security-Policy">`に`default-src 'none'`と、埋め込むスタイルのハッシュだけを許す`style-src`を書く。リンクは同じファイル内の見出し・観測の出典・本文が指す行へのものだけとする
- 秘密の値: 保存する報告と観測は秘密の値を書かない決まりだが（MCP 07章）、解析結果の行はコマンドラインや設定値に秘密を含みうる。サーバは見分けられない。`--without-records`でも、事実の文章・ツールの引数（検索した値）・`locator.where`（引いた行の値）は残る。どちらの場合も、含まれるものと、渡す前に中身を確かめることを、標準エラーとファイルの先頭に示す

### `status`表示仕様

`status`は「進捗確認」「失敗調査」「網羅性確認」「成果物確認」の4用途を単一コマンドで満たす。整形テキストは以下のブロックで構成し、該当が無いブロックは出力しない。

| ブロック     | 内容                                                                                                          | 出力条件                 |
| ------------ | ------------------------------------------------------------------------------------------------------------- | ------------------------ |
| ケースヘッダ | `case_id`、ケース全体の`status`、開始・完了時刻、所要時間、`status_counts`                                    | 常時                     |
| Active ad-hoc jobs | 活動中のアドホックジョブを1件1行で表示し、表の下に`cancel --operation-id`の使い方を1行で示す              | 活動中のジョブがある場合 |
| ホスト別進捗 | `host_id`ごとに artifact / capability / runner / status / `record_count` / 所要時間を、1 Runner 1行で表示する | `results`が空でない場合  |
| Failures     | `failed`タスクの`error_code`・`retryable`・`error`と、再実行に用いる`reanalyze`コマンド                       | `failed`が1件以上        |
| Not analyzed | `case.yaml`に登録済みで`results`にタスクを持たないアーティファクト                                            | 該当が1件以上            |
| Warnings     | `CaseStatus.warnings`                                                                                         | `warnings`が空でない場合 |

- Runner名は既定でクラス名のみを表示する。完全修飾名は`--json`出力にのみ含める
- `config.yaml`のCapabilityマッピングに存在しないCapabilityの結果（Capability廃止後に残存したもの）は警告マークを付けて表示し、削除は行わない。この突合のために`--config`を受け取る
- 「Not analyzed」は「解析されなかった」と「解析して結果が無かった」を区別するための表示であり、7章「タスク失敗時のケース実行継続」が要求する判別可能性に対応する
- 所要時間は`TaskResult.started_at`と`completed_at`の差から算出する（3.4節）

アドホックジョブは、活動中（開始待ち・実行中。7章「アドホックジョブ」）のものだけを、受理の古い順に表示する。終わったジョブは出さない。`job.json`に`finished_at`か`abandoned_at`があるジョブは、ワーカーがジョブロックを外す前でも終わったものとする。判定に使うのは`job.json`とジョブロックだけである。通常はどちらの項目も終了記録（`adhoc_analysis_finish`・`adhoc_derivation_finish`・`operation_aborted`）より先に書くが、容量不足などで終了の項目を保存できなかったジョブは、ロックが外れるまで表示されうる（その間`get_operation_status`は終了を答えうる）。`status`は操作ログを開かない。SQLiteは読み取りでも`-wal`・`-shm`のファイルを作りうるためである。列は`OPERATION ID`（省略しない）・`STATE`（`get_operation_status`と同じ語の`accepted`・`running`）・`HOST`・`ARTIFACT`・`TOOL`・`ACCEPTED`・`ELAPSED`（受理からの経過時間）とする。

```
Active ad-hoc jobs (2)
  OPERATION ID                      STATE     HOST   ARTIFACT  TOOL                     ACCEPTED              ELAPSED
  70af39a5d8bf4114a9a1d0791e6d4911  running   mem01  mem       windows.mftscan.MFTScan  2026-12-25T10:54:40Z   3m 12s
  9b72fe54f6be4957a11b13e08c5c3268  accepted  mem01  mem       yara_x.scan              2026-12-25T10:57:50Z     2.0s
  Stop one with: atoami cancel --case-id m --operation-id <OPERATION ID>
```

`--json`の`adhoc_jobs`は同じジョブを同じ順に並べた配列で、要素は`operation_id`・`operation`・`tool`・`host_id`・`artifact_id`・`state`・`accepted_at`とする。活動中のジョブが無ければ空の配列にする。`CaseStatus`と`status.json`には含めない。

`status`は読むだけの操作である。`adhoc/`か受付ロックのファイル（`adhoc/accept.lock`）が無いケースはジョブが無いものとして扱い、何も作らず、警告も出さない。状態の判定は7章と同じくジョブ受付ロックの内側で行う。受付ロックとジョブロックは、ディレクトリもファイルも作らずに、既にあるファイルだけを開く。確認の後、開く前にファイルが消えた場合（ケースの削除や作り直し）も作らず、そのジョブ（受付ロックなら全ジョブ）を無いものとする。

判定できない場合は標準エラーへ警告を出し、終了コードは0とする。`--json`の空の配列だけでは「活動中のジョブが無い」と「確かめられない」を区別できないため、区別はこの警告による。

- 受付ロックかジョブロックのファイルを開けない場合（読み取り専用のケース等）: 節を出さず（`--json`は空の配列）、`warning: active ad-hoc jobs could not be checked: <理由>`を1行出す
- `job.json`が壊れていて読めないジョブ: その件を一覧から除き、`warning: ad-hoc job <operation_id> could not be checked: <理由>`を出して、ほかのジョブは表示する。`job.json`の無いディレクトリ（削除の残り）は数えず、警告しない

### `validate-config`仕様

`run`が検証しないV2（`recmd.maps[].category`と`registry_category_tags`の一致）を、`mcp`を起動せずに確認するためのコマンド。RECmdマップ更新承認フロー（5章）の手順3に対応する。

- 全検証に成功した場合は終了コード`0`とし、検証したファイルパスと項目数を標準出力へ表示する
- 検証に失敗した場合は終了コード`1`とし、該当する`E_CONFIG_*`コードと差分（不足キー・余剰キー）を表示する
- 2つの設定ファイルを独立に読み込み、片方の検証に失敗しても他方の結果を表示する。両ファイルの読み込みに成功した場合のみV2を実行し、失敗した場合はV2を「未実行」として明示する
- `config/config.yaml`または`config/mcp.yaml`が存在しない場合は`E_CONFIG_FILE_NOT_FOUND`、存在するがYAMLとして読めない場合は`E_CONFIG_FILE_INVALID`で終了コード`1`とする（5章「設定ファイルの読み込みエラー」）
- 検証項目ごとに1行を出力し、V1とV5はいずれも`load_runtime_config()`が担うため1行として報告する。ある検証を前提ファイルの読み込み失敗で実行できなかった場合は「未実行」として出力し、終了コードは`1`とする。実行しなかった検証を成功として数えない

### `setup-tools`仕様

外部解析ツール（`config/tools.yaml`の`tools.*`が指す実行ファイル）を取得・更新し、配置先を`config/tools.yaml`へ記録するコマンド。導入する版・URL・SHA-256は`config/setup-tools.lock.yaml`が固定し、`pin`だけがそれを動かす（規則のデータのYARA Forgeは固定せず、最新のリリースを導入する。本節「YARA Forgeの導入」）。ケースを対象としないため`--case-id`を持たず、ケースディレクトリにも`operations_log.sqlite`にも書き込まない。

対象ツールと配布元設定の正本は`config/setup-tools.yaml`、導入する取得物の正本は`config/setup-tools.lock.yaml`（いずれも5章）とする。対象は`hayabusa`・`evtx_dump`・`pstrings`・`rg`・`juntei`・`yara_x`・`yara_forge`・`capa`・`floss`・`die`・`cyberchef`・`eztools`・`volatility3`・`speakeasy`・`memprocfs`・`sevenzip`・`tesseract`の17で、この列挙順を固定実行順とする。`yara_x`はYARA-Xの`yr`で、MCPの`yara_x.scan`と`yara_x.pe_*`が使う（`docs/mcp/06-evidence-access.md`「YARA-X」「PEの情報」）。配置と固定の仕方は`pstrings`・`rg`と同じである。`yara_forge`はYARA Forgeの規則のパッケージで、`yara_x.scan`の`rule_set`が使う（本節「YARA Forgeの導入」）。`capa`・`floss`・`die`は、MCPのファイルを対象にする解析が使う（同「capa」「FLOSS」「Detect It Easy」）。どのRunnerも要求せず、導入しなくても`run`には影響しない。`capa`・`floss`の配置と固定の仕方は`yara_x`と同じで、`die`は本節「Detect It Easyの導入」による。`cyberchef`はNode.jsとCyberChefで、MCPの`cyberchef.bake`が使う（本節「CyberChefの導入」）。`speakeasy`はWindowsのエミュレーターで、MCPの`speakeasy.emulate`が使う（本節「speakeasyの導入」）。`memprocfs`はMemProcFSで、`MemProcFSRunner`とMCPの`memprocfs.yara`が使う（本節「MemProcFSの導入」）。`sevenzip`は7-Zipのコマンドライン版で、MCPの`sevenzip.list`・`sevenzip.extract`が使う（本節「7-Zipの導入」）。

| サブコマンド | 引数                                                                                                                                                                 | 動作                                                                                 |
| ------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------ |
| `list`       | `--setup-config <path>` / `--setup-lock <path>` / `--volatility3-requirements <path>`                                                                               | 対象ツールと配布元、この実行環境の固定値、導入できないツールを表示する。取得は行わない |
| `install`    | `--tool <name>`（繰り返し可） / `--all` / `--setup-config` / `--setup-lock` / `--volatility3-requirements` / `--tools-config` / `--tools-root` / `--dry-run` / `--verbose-setup-logs` | lockの版（`volatility3`は要件ファイル）を取得・照合して配置し、`tools.*`へ記録する |
| `update`     | 同上                                                                                                                                                                 | `install`と同一の取得・照合・配置を行う                                              |
| `update-rules` | `--tool <name>`（繰り返し可。`hayabusa`・`eztools`・`yara_forge`のみ） / `--all` / `--setup-config` / `--setup-lock` / `--volatility3-requirements` / `--tools-config` / `--dry-run` / `--verbose-setup-logs` | 既に導入済みのツールの規則データだけを更新する（`hayabusa`・`eztools`は上流の付属コマンドで行い、取得・配置・`tools.*`の記録をしない。`yara_forge`は最新のリリースを取得する。下記「`setup-tools update-rules`」） |
| `pin`        | `--tool <name>`（繰り返し可） / `--all` / `--setup-config` / `--setup-lock` / `--volatility3-requirements` / `--check` / `--verbose-setup-logs`                      | 最新版を解決して取得物のSHA-256を計算し、lockを置き換える（`volatility3`は要件ファイルを生成する）。導入は行わない（下記「`setup-tools pin`」） |

- `--tool`と`--all`は**ちょうど一方**を必須とする。両方を省略した場合も、両方を指定した場合も`E_INPUT_INVALID`で拒否する。対象を明示しない一括実行を既定にせず、かつ「1つ指定したのに12入る」取り違えも起こさないためである
- `--tool`に未対応のツール名を与えた場合は`E_INPUT_INVALID`とし、対応ツール名を併記する。argparseの`choices`による汎用エラー（終了コード`2`）では上記のコード契約を満たさないため、受理可能な値の検証はハンドラ側で行う。内部で解決できないツール名は`E_SETUP_TOOL_UNSUPPORTED`とする。`pin`も同じ名前を受理する（`yara_forge`を除く。下記「`setup-tools pin`」）
- `--all`は上記の固定順で実行する。`--tool`を複数指定した場合は指定順で実行する
- `--tools-config`（既定`config/tools.yaml`）の`tools.<key>`へ配置後の実行ファイルパスを記録する。ファイルが無ければ作る。`config/tools.yaml`は環境ごとのファイルで、リポジトリでは管理しない（5章「ツール実行パス」）。`--setup-lock`（既定`config/setup-tools.lock.yaml`）はlockのパス、`--volatility3-requirements`（既定`config/volatility3-requirements.txt`）は`volatility3`の要件ファイル（5章）のパスである
- **lockの対象は`hayabusa`・`evtx_dump`・`pstrings`・`rg`・`juntei`・`yara_x`・`capa`・`floss`・`die`・`cyberchef`・`eztools`・`memprocfs`・`sevenzip`・`tesseract`の14である。** `yara_forge`はlockを持たず、`pin`の対象でもない（下記「YARA Forgeの導入」）。 lockの`cyberchef`は、実行環境のキー（`windows-x64`・`linux-x86_64`・`linux-aarch64`）ごとにNode.jsの取得物を持ち、CyberChefとその依存のnpmのパッケージは本リポジトリの`config/cyberchef/package-lock.json`が固定する（本節「CyberChefの導入」）。 `volatility3`・`speakeasy`はlockを持たず、別の要件ファイル（5章「`volatility3-requirements.txt`」「`speakeasy-requirements.txt`」）で固定する。以下のlockに関する規則（lockの版の導入、SHA-256の照合）は`volatility3`に適用せず、`volatility3`の導入は下記「Volatility 3の導入」に定める。`die`のlockはWindowsの取得物だけを持つ。Linuxでの`die`の`install`・`update`にも以下のlockに関する規則を適用せず、lockを読まない（lockが無くても、`die`の欄が無くても止まらない）。下記「Detect It Easyの導入」に定める
- **lockの対象のツールの`install`と`update`は、lockが定める版だけを導入する。** 最新版を探さず、`setup-tools.yaml`の取得元も読まない。両者を分けるのは利用者の意図を出力へ残すためであり、取得対象がlockの版であることは共通である。導入に成功すると古い版のディレクトリを削除する（下記「古い版の削除」。`yara_forge`は異なる。下記「YARA Forgeの導入」）
- **取得物は、展開・実行・公開の前にlockのSHA-256と照合する。** ただしEZ Toolsの`<Tool>.zip`はSHA-256を持たず、展開後の署名で検証する（下記「EZ Toolsの導入」、5章「EZ Toolsの署名検証」）。また`memprocfs`の固定した配布物がHTTP 404で代わりのファイルを使うときは、lockの値ではなくGitHubのAPIの`digest`と、同じく展開の前に照合する（下記「MemProcFSの導入」の「差し替えられた配布物」）。1回の実行で取得する全取得物を照合し終えてから、最初の展開を行う。照合は取得したファイルそのものに対して行い、そのファイルを展開する（照合のあとで取り直さない）。一致しなければ`E_SETUP_DIGEST_MISMATCH`とし、メッセージに期待値・実際の値・URLと、`setup-tools pin --tool <name>`で固定し直せることを含める。lockが無い、またはこの実行環境で必要な取得物が欠けている場合は、取得の前に`E_SETUP_NOT_PINNED`で止まる（5章「`setup-tools.lock.yaml`」）。どちらも下記「冪等性と安全性」のコミット境界の内側で起こり、既存の配置と`config/tools.yaml`は変化しない
- 版はlockで固定されるが、Runnerが前提とする版の下限は変わらない。`HayabusaRunner`はHayabusa 4.6以上を前提とする（8章「Hayabusaの起動（HayabusaRunner）」）。`tools.hayabusa`に4.6より前の版を記録した環境は、lockが4.6以上を指していれば`update --tool hayabusa`で更新できる
- 固定しないものが3つある。Hayabusaのルールは`update-rules`が常に最新を入れる。RECmdの`--sync`が取得するバッチファイルも固定せず上流に従う（下記「EZ Toolsの導入」）。YARA Forgeの規則は常に最新のリリースを入れる（下記「YARA Forgeの導入」）
- **取得の失敗は`E_SETUP_DOWNLOAD_FAILED`とする。** `pin`・`install`・`update`・`update-rules`（`yara_forge`）が配布物やメタデータ（GitHubのリリースのAPI、配布物、.NETの`releases.json`）を取得するときの、HTTPのエラー応答・接続の失敗・タイムアウトが対象である。メッセージには取得先のURLと、HTTPの応答であればそのステータスを含め、スタックトレースは出さない。取得したものを書き込む先の容量不足は`E_DISK_FULL`のまま（14.2節「容量不足の判定」）。どちらも下記「冪等性と安全性」のコミット境界の内側で起きるため、lock・配置・`config/tools.yaml`は変わらない
- **lockが固定した配布物がHTTP 404のときは、次にすることを添える。** 配布元はリリースのファイルを差し替えることがある。AtoAmiを更新してやり直し、直らなければ`setup-tools pin --tool <ツール>`で最新のリリースを固定して入れ直すよう案内する。`pin`で固定する版はAtoAmiが試していない版でありうることと、lockを書き換えるので後でAtoAmiを更新する前にlockを元へ戻すことも示す。`--setup-lock`・`--setup-config`を指定して実行した場合は、`pin`とやり直しにも同じ指定を使うよう示す（指定が無ければ`pin`は既定のlockを書き換え、失敗した取得元は変わらない）。`pin`自身の取得と、lockに無い取得（YARA Forge）には添えない。`memprocfs`は、この案内の前に同じ版の差し替えを探し、使えるものが無いときに案内する（下記「MemProcFSの導入」の「差し替えられた配布物」）
- **GitHubのAPIの回数制限。** GitHubのAPIを呼ぶのは`pin`と、`yara_forge`の`install`・`update`・`update-rules`、および`memprocfs`の固定した配布物がHTTP 404のときの`install`・`update`だけである。ほかはlockのURLから直接取得する。認証のない呼び出しは、IPアドレスごとに1時間あたり60回に制限される。応答が回数制限による拒否（403または429で、`X-RateLimit-Remaining`が`0`）であれば、メッセージに制限が解ける時刻（`X-RateLimit-Reset`をUTCで）と、下記のトークンを設定するよう案内を加える
- **GitHubのトークン。** 環境変数`ATOAMI_GITHUB_TOKEN`が空でなければ、GitHubのAPIを呼ぶコマンドは`https://api.github.com/`への要求にだけ`Authorization: Bearer <トークン>`を付ける。認証した呼び出しの上限は1時間あたり5,000回である。無ければ認証なしで呼ぶ
  - 配布物の取得と、ほかのホストへの要求には付けない。転送（リダイレクト）で`api.github.com`以外へ向かう場合も付けない
  - 値はメッセージ・出力・ログのいずれにも出さない。トークンが受理されなかった場合（401）は、その旨と環境変数の名前だけを示す
  - 値の前後の空白・改行は取り除く（コピーで付いたもの。トークンは空白を含まない）。取り除いた後に表示可能なASCII以外（制御文字・空白・非ASCII）が残れば、何も送らずに`E_SETUP_CONFIG_INVALID`で止める。メッセージは環境変数の名前だけを示す。ヘッダーを組み立てる段階のライブラリの例外は値を含むため、その例外のメッセージを表示しない
  - 公開リポジトリのリリースを読むだけなので、読み取り専用のFine-grained token（Public repositoriesの読み取りのみ、権限の追加なし）で足りる
  - `GITHUB_TOKEN`など汎用の名前は読まない。ほかのツールのために書き込みのできるトークンが入っていることが多く、それを意図せず使わないためである

#### 配置とバージョン

配置形態はツールの配布方式で2種に分かれる。版ごとの取得物を新しいディレクトリへ展開するツールと、版を持たない1つのルートを同じパスのまま更新するツールで、後者を前者に揃えることはできない。

| 区分           | 対象                                          | `--tools-root`配下の配置                                  |
| -------------- | --------------------------------------------- | --------------------------------------------------------- |
| 版付き配置     | `hayabusa` / `evtx_dump` / `pstrings` / `rg`ほか（下記「古い版の削除」） | `<tool>/<version>/`。ディレクトリ名はツール名と一致させる |
| 自己管理ルート | `eztools` / `volatility3`                     | `<tool>/`。版を含まず、同じパスのまま更新する             |

- 版付き配置のディレクトリ名は`tools.*`のキーと同一とする。取得物側の呼称（例: `evtx`）は用いない。ツール名とディレクトリ名が違うと、`tools.*`のキーから配置先を辿れなくなる
- 自己管理ルートにバージョンを含めないのは、`eztools`の`<Tool>.zip`が版を持たず（版を持つ.NETランタイムも`dotnet/`へ同じパスで更新する）、`volatility3`が`<tool>/venv/`のvenvへ、要件ファイルどおりに`uv`で導入されるためである。導入した取得物の版・URL・SHA-256は`results[].artifacts`に現れる
- venvは自身の絶対パスを`pyvenv.cfg`とスクリプトへ埋め込むため、別の場所に作って移動することはできない。この制約が自己管理ルートを別区分とする理由の一つである
- `eztools`は、WindowsもLinuxも`<tools_root>/eztools/`の下に`net/`（配布元のパスの名前）を置き、Linuxはさらに.NETランタイム（`dotnet/`）を置く。展開はこのプロジェクトが行うが、既存のファイルを取り除き、または上へ重ねて展開するため、ルート全体を複製して守る（下記「EZ Toolsの導入」）

#### 古い版の削除

版付き配置のツールは、導入に成功すると古い版のディレクトリを削除し、今回の版だけを残す（ADR-0258）。

- **対象は版のディレクトリを作るツールである。** `hayabusa`・`evtx_dump`・`pstrings`・`rg`・`juntei`・`yara_x`・`capa`・`floss`・`sevenzip`・`tesseract`とWindowsの`die`の`<tool>/`、`cyberchef`の`node/`と`cyberchef/`。`eztools`・`volatility3`・`speakeasy`・`memprocfs`は同じパスのまま更新し、版のディレクトリが増えないため対象外とする。Linuxの`die`は何も置かない。`yara_forge`は2つ残す別の規則に従う（下記「YARA Forgeの導入」）
- **公開と記録が済んだ後で、`<tools_root>/<tool>/`の直下の版のディレクトリのうち、今回置いたもの以外を削除する。** 版のディレクトリとみなすのは、名前が数字を`.`で区切った並び（`4.5.2`・`26.06`・`2026.11.1`）の実体のディレクトリだけである。シンボリックリンク、ジャンクション、ファイル、ほかの名前のものには触れない。作った者は調べないため、直下に手で置いた同じ形の名前のディレクトリも削除する
- **削除するのは、直前の記録が同じ`<tools_root>/<tool>/`の版のディレクトリの中（またはそのディレクトリ自体）を指していた場合だけである。** この判定は公開の前に行う。記録は、書かれたパスだけでなく、リンクや`..`をたどった解決先もその版のディレクトリの中になければならない。記録が通る版のディレクトリが、その時点で上の条件を満たす実体として存在しなければならない（存在しない版を指す記録や、版の名前のリンク・ジャンクションを通る記録では、今回の公開でそのパスができても削除しない）。版は今回と同じでもよい。初回の導入、別の`--tools-root`への導入、`tools.<key>`に手で外のパスを書いていた場合は、何も削除しない。`node/`は`tools.node`、`cyberchef/`は`tools.cyberchef`の直前の記録でそれぞれ判定する
- そのツールの取得・照合・確認・公開・記録のいずれかが失敗した場合は、何も削除しない。削除は公開と記録に続けて行い、`--all`で後のツールが失敗しても取り消さない（本節「部分失敗」のツールごとのコミット）。削除できないディレクトリ（Windowsで実行中のファイルがある等）は警告を標準エラー出力へ書いて残し、成功は変えない。削除が途中で失敗したディレクトリは一部のファイルが欠けて残り、次に条件を満たす`install`・`update`が削除する
- **`run`やアドホックジョブが動いていない時に実行し、1つの`<tools_root>`を書き換える`setup-tools`は同時に1つだけとする。** 排他はしない。動いている処理が古い版のファイルを後から読むと失敗しうる。`<tools_root>`は1つの`tools.yaml`が使う前提で、別の`tools.yaml`が指す版も削除されうる

#### EZ Toolsの導入

WindowsもLinuxも、lockが指す`<Tool>.zip`を直接取得し、作業ディレクトリのstagingへ展開して署名を検証したうえで、`<tools_root>/eztools/net/`へ配置する。`<Tool>.zip`はSHA-256で固定しない（ADR-0046）。Windowsで`Get-ZimmermanTools`（PowerShell）を実行することはない。取得するのは、Runnerが用いるRECmd・LECmd・JLECmd・MFTECmd・AmcacheParserである。WindowsとLinuxの`<Tool>.zip`は同じファイルで、`<Tool>.exe`と`<Tool>.dll`を併せて持つ。展開すると`net/LECmd.exe`・`net/RECmd/RECmd.exe`のように、`tools.*`が指す配置になる。Windowsの.NETランタイム（.NET 10）は利用者が導入したものを使う。`setup-tools`は導入しないが、RECmdのバッチ同期で起動できるかを確かめ、.NETが見つからなければ止めて入手先を示す（下記の手順5、ADR-0118・ADR-0211）。Linuxでも同じ同期で、導入したランタイムがツールの求める版を満たすかを確かめる（下記の手順6）。設定キーは5章「EZ ToolsのLinuxでの実行」を正本とする。

Windowsは次の順に処理する。

1. **lockの確認。** 6つの`<Tool>.zip`のlockを読む。欠けていれば`E_SETUP_NOT_PINNED`で止まる
2. **取得と署名の検証。** 6つの`<Tool>.zip`を作業ディレクトリへ取得し、「署名の検証」（下記）を行う。1つでも失敗すれば`E_SETUP_SIGNATURE_INVALID`（署名の無いファイルの固定との不一致は`E_SETUP_DIGEST_MISMATCH`）で止まり、`net/`には何も置かない
3. **展開。** `net/RECmd/`が既にあれば取り除き（失敗すればここで止まる）、そのうえで検証済みのstagingの内容を`net/`へ配置する
4. **検証。** 6つの`<Tool>.exe`が存在すること
5. **RECmdのバッチ同期と.NETの確認。** `RECmd.exe --sync`を実行する。.NETのホスト（`RECmd.exe`自身）が、.NETが見つからない（終了コード`0x80008083`）または対応する版のランタイムが無い（`0x80008096`）として終了した場合は、`E_SETUP_DOTNET_NOT_FOUND`で止まる（ADR-0211）。終了コードは32ビットの値として比べる。メッセージには、`RECmd/RECmd.runtimeconfig.json`の`framework`の名前と版（現在は`Microsoft.NETCore.App` 10.0.0）、入手先`https://dotnet.microsoft.com/download/dotnet/<主版>.0`、導入した後に`setup-tools install --tool eztools`（または`update`）をもう一度実行すること、および.NETのホストの出力を含める。止まるときは、配置したツールと`config/tools.yaml`を実行前へ戻す（初回なら何も残さない）。それ以外の0でない終了は`E_SETUP_RECMD_SYNC_FAILED`で止まり、同じく戻す
6. **記録。** `tools.recmd`・`tools.lecmd`・`tools.jlecmd`・`tools.mftecmd`・`tools.amcache_parser`（各`.exe`）を1回の更新で記録する

Linuxは次の順に処理する。

1. **ICUの確認。** 共有ライブラリ`libicuuc`が動的リンカから見えなければ、何も取得せず`E_SETUP_ICU_NOT_FOUND`で止める。メッセージには導入すべきパッケージ（Ubuntu 26.04では`libicu78`）と、他の配布物での名前の調べ方を含める。ICUを使わないモードへは切り替えない。この確認は、他のツールのOS要件と一緒に、コマンドの先頭で、lockの確認（`E_SETUP_NOT_PINNED`）より前に行う（本節「部分失敗」の「OS要件の事前確認」）
2. **取得と照合・署名の検証。** lockが固定したランタイムのtarball（`dotnet-linux-<アーキテクチャ>`）と、RECmd・LECmd・JLECmd・MFTECmd・AmcacheParserの`<Tool>.zip`を作業ディレクトリへ取得する。tarballはSHA-256を照合し、一致しなければ`E_SETUP_DIGEST_MISMATCH`で止まる。`<Tool>.zip`は「署名の検証」（下記）を行い、1つでも失敗すれば`E_SETUP_SIGNATURE_INVALID`（署名の無いファイルの固定との不一致は`E_SETUP_DIGEST_MISMATCH`）で止まる。どちらの場合もルートには何も置かない。`dotnet-install.sh`は実行しない
3. **ランタイムの展開。** 何かを展開する前に、既存の`<tools_root>/eztools/dotnet/`と`net/RECmd/`を取り除き（失敗すればここで止まる）、そのうえで照合したtarballを展開する。上へ重ねない。重ねると旧版の`host/fxr/<版>`と`shared/Microsoft.NETCore.App/<版>`が残り、`dotnet`は最も新しいものを選ぶため、lockより新しい（または照合していない）ランタイムが動きうる。展開は、絶対パス・`..`を含むパス・展開先の外を指すリンクを持つ取得物を拒否する。`sudo`は使わない
4. **ツールの配置。** 検証済みのstagingの内容（5つの`<Tool>.zip`の中身）を`<tools_root>/eztools/net/`へ配置する
5. **検証。** 5つの`<Tool>.dll`と`dotnet/dotnet`が存在し、`dotnet/shared/Microsoft.NETCore.App/`の版がlockの`version`だけであること
6. **RECmdのバッチ同期と.NETの確認。** `[dotnet, RECmd.dll, --sync]`を実行する。.NETのホストが、ホストの部品が無い（終了コード131）または対応する版のランタイムが無い（150）として終了した場合は、Windowsの手順5と同じく`E_SETUP_DOTNET_NOT_FOUND`で止め、配置と記録を戻す。131・150は`0x80008083`・`0x80008096`の下位8ビットであり、Linuxの終了コードは8ビットのため下位8ビットで比べる。手順5で版を確かめたlockのランタイムが、ツールの求める版を満たさないことを意味する（EZ Toolsが.NETの主版を上げたのにlockのランタイムが古い場合）。メッセージには、`RECmd/RECmd.runtimeconfig.json`の`framework`の名前と版、導入したランタイムの版、`config/setup-tools.yaml`の`eztools.dotnet_releases_url`をその主版の`releases.json`へ移し`setup-tools pin --tool eztools`でlockを更新したうえで`setup-tools update --tool eztools`を実行すること、および.NETのホストの出力を含める。それ以外の0でない終了は`E_SETUP_RECMD_SYNC_FAILED`で止まる
7. **記録。** `tools.recmd`・`tools.lecmd`・`tools.jlecmd`・`tools.mftecmd`・`tools.amcache_parser`（各`.dll`）と`tools.dotnet`を1回の更新で記録する

**署名の検証。** 取得した`<Tool>.zip`は、作業ディレクトリの空の新規ディレクトリ（staging）へ、`<Tool>.zip`ごとに展開する。ランタイムのtarballと同じく、絶対パス・`..`を含むパス・展開先の外を指すリンクを持つ取得物は拒否する。信頼するもの（署名者・ルート・時刻の扱い）は5章「EZ Toolsの署名検証」を正本とする。

- stagingの全ディレクトリ（`RECmd/Plugins/`を含む）の実行コード（`.exe`・`.dll`・`.so`・`.dylib`）のすべてを検証する。署名が不正、署名者が`ZimTech LLC`でない、チェーンが固定ルートに至らない場合は止まる。署名の無い実行コードは、lockのその`<Tool>.zip`の`unsigned_files`が固定したSHA-256と照合し（受理の条件は5章「EZ Toolsの署名検証」）、固定に無ければ署名なしとして`E_SETUP_SIGNATURE_INVALID`、SHA-256が異なる、または固定にあってzipに無ければ`E_SETUP_DIGEST_MISMATCH`で止まる。後者のメッセージには、zip内のパス、固定の値と計算値（無ければ無い旨）、`setup-tools pin --tool eztools`で固定し直す案内を含める。データファイルは検証せず、そのまま配置する
- 各`<Tool>.zip`は、自身の`<Tool>.exe`と`<Tool>.dll`を含まなければならない。含まなければ、検証できる実行ファイルが無いまま通ってしまうため、`E_SETUP_SIGNATURE_INVALID`とする
- **配置するのは検証したファイルそのものである。** 検証のあとに`<Tool>.zip`から展開し直さず、検証済みのstagingの内容を`net/`へ移す。検証のあとで取得したファイルを差し替えても、配置される内容は変わらない
- `E_SETUP_SIGNATURE_INVALID`のメッセージには、`<Tool>.zip`の名前・失敗したファイルのzip内のパス・失敗の種類（署名なし・署名不正・署名者の不一致・署名のチェーンが受理されない・タイムスタンプが受理されない）・期待する署名者を含める。チェーンとタイムスタンプの失敗には、検証ライブラリが示す理由（固定ルートに至らない・有効期間・拡張鍵用途のいずれか）を`Detail`として付ける。**信頼するルートに至らない場合は、さらに、至らなかったチェーンが署名のものかタイムスタンプのものか、そのチェーンの最上位の証明書の`subject`・`issuer`・DERのSHA-256・自己署名か否かを含める。** 最上位とは、署名に同梱された証明書から組める範囲の最上位であり、自己署名のルートとは限らない（相互証明書が最上位になることも、同梱が途中までで終わることもある）。ルートの更新（14章「EZ Toolsの信頼ルートの更新手順」）で、どのルートを公式から取得して照合すればよいかの手がかりを、失敗の報告から得られるようにするためである。最上位が相互証明書なら、その`subject`がルートの名前である。同梱が途中までなら、最上位は中間やリーフであり、`issuer`が、同梱されなかった次の証明書の名前になる。どちらかは報告からは判定せず、手順で人が判断する。メッセージの生成はネットワークを使わない。名前とSHA-256を足すだけで、信頼の範囲は広げない（ルートを自動で取り込む手段は設けない）。署名者かルートが変わった可能性を述べ、`pin`で固定し直しても解決しないこと（`<Tool>.zip`にはlockに固定する値が無い）と、ルートの更新は開発側の変更でありリリースを待つこと（14章「EZ Toolsの信頼ルートの更新手順」）を案内する。利用者が自分で信頼を広げる手段は設けない
- stagingは成功しても失敗しても作業ディレクトリごと削除し、`<tools_root>`には残さない。失敗は`net/`・`dotnet/`・`tools.*`のいずれも変えない
- 署名の検証はWindowsもLinuxも同じ実装で行う。ネットワークは使わない

いずれの実行環境でも、取得・照合・署名の検証・展開・検証・バッチ同期・記録は下記「冪等性と安全性」のコミット境界の内側にあり、同節の規則を適用する。いずれかが失敗すれば、`<tools_root>/eztools/`全体（Linuxはランタイムを含む）が実行前の内容へ戻り、`tools.*`は1つも記録されない。Linuxの1と、lockが無い場合の止まり方はルートに触れる前に行うため、止まっても戻すものは無い。

`net/`は、`RECmd/`を除き、既存の配置の上へ重ねて配置するため、更新で配布物から消えたファイルは残る。署名の検証は、配置する今回のstagingの内容だけを対象にし、残っている旧いファイルは検証しない。`RECmd/`を取り除くのは、`RECmd`が`Plugins/`の中のDLLをすべて読み込むためである。`dotnet/`と`RECmd/`の除去に失敗した場合（使用中・読み取り専用のファイルが残るなど）は、旧いファイルが新しいものの中に残ったまま成功を報告しないよう、展開の前に`E_SETUP_INSTALL_FAILED`で止まり、上記のとおり実行前の内容へ戻る。Windowsでは、従来`Get-ZimmermanTools`が配置した他のツールも残るが、`setup-tools`はそれらを更新しない。`RECmd --sync`が取得するバッチファイル（上流のGitHubの`BatchExamples`）は、Hayabusaのルールと同じく固定せず、同期のたびに上流の最新へ従う（ADR-0045）。`RECmd`は同期した版を出力しないため、`results[]`にはその版を記録しない（同期に失敗すれば、`E_SETUP_DOTNET_NOT_FOUND`か`E_SETUP_RECMD_SYNC_FAILED`（手順5・6の分け方）で止まり、コミット境界の外へは出ない）。

#### Volatility 3の導入

`volatility3`は`<tools_root>/volatility3/venv/`のvenvへ、`config/volatility3-requirements.txt`（5章）の内容どおりに導入する。lockの対象ではなく、pipは用いない。`uv`が必要である（5章「uvの前提」）。

1. **uvの確認。** 見つからなければ`E_SETUP_UV_NOT_FOUND`で止まる。何も変更しない
2. **要件ファイルの確認。** 無ければ`E_SETUP_NOT_PINNED`、不正なら`E_SETUP_CONFIG_INVALID`（5章）で止まる。venvには触れない
3. **venvの用意。** `venv/`が無ければ、実行中のPythonで`uv venv`を使って作る。あれば再利用し、毎回は作り直さない。ただし、土台のPython（venvを作ったときのPython）が消えて起動できないvenvは、消してから作り直す。判定はvenvを実行せず、ファイルで行う。`pyvenv.cfg`があり、Windowsでは`Scripts/python.exe`があるのに`pyvenv.cfg`の`home`に`python.exe`が無い、Linuxでは`bin/python`のリンク先が無い場合である。起動の失敗を見ないのは、ウイルス対策ソフトが止めた等の一時的な失敗で作り直さないためである。土台が残っていれば、古い版のPythonのvenvも再利用する。解析がvenvのPythonの起動で失敗し、土台が無いと分かる文のときは、メッセージに`setup-tools install`のやり直しの案内を添える。対象は`No Python at`と、uvが管理するPythonが土台のときの`uv trampoline failed to spawn Python child process`のうちOSのエラーが2か3（ファイル・パスが無い）のものである。アクセス拒否などのほかのエラーには添えない
4. **同期。** `uv pip sync --reinstall --require-hashes --only-binary :all:`で、venvの中身を要件ファイルとちょうど同じにする。要件に無いパッケージは取り除かれ、すべてのパッケージをハッシュ付きのwheelから入れ直す。同じ版が既に入っていても信用しない（以前の未検証の導入が残るのを防ぐ）。`uv`へは、2で検証したバイト列そのものを標準入力で渡す。検証のあとにファイルが差し替えられても、導入されるのは検証したものである。ハッシュが一致しなければ`E_SETUP_DIGEST_MISMATCH`とし、メッセージに`setup-tools pin --tool volatility3`を含める。`uv`の出力からハッシュの不一致と判定できない失敗は`E_SETUP_INSTALL_FAILED`とする
5. **記録。** `uv pip freeze`でvenvに入ったパッケージを読み、`vol`の実行ファイルを`tools.volatility3`へ記録する

3から5は下記「冪等性と安全性」のコミット境界の内側にあり、失敗すればvenvは実行前の内容へ戻り、`tools.volatility3`は記録されない。`install`と`update`は同一である。

#### speakeasyの導入

`speakeasy`は`<tools_root>/speakeasy/venv/`のvenvへ、`config/speakeasy-requirements.txt`（5章）の内容どおりに導入する。手順は「Volatility 3の導入」と同じで、次だけが違う（ADR-0200）。

- 同期は2段で行う。まず、ソース配布物を許すパッケージ（`setup-tools.yaml`の`speakeasy.sdist_packages`。`lznt1`）を除いた要件を、`uv pip sync --reinstall --require-hashes --only-binary :all:`でwheelだけから入れる（ビルドに使う`setuptools`もここで入る）。次に、そのパッケージを、要件ファイルの版とハッシュのソース配布物から、ビルドの隔離をせずにvenvの`setuptools`でビルドして入れる（`--require-hashes`、他のパッケージはwheelだけ、ビルドの隔離なし）。uvは、同じソース配布物から以前に作ったwheelをキャッシュから使いうる（別のビルド環境で作られたものでも）ため、この段だけは、その導入のたびに作る空のキャッシュのディレクトリ（`--cache-dir`。終われば消す）を使い、既存のキャッシュを読まない。最後に、`uv pip check`でvenvの各パッケージの宣言する依存が揃っていることと、`uv pip freeze`でvenvの中身が要件ファイルとちょうど同じであること（環境マーカーは、ビルドしたvenv自身のインタープリターで評価する）を確かめ、どちらかが違えば`E_SETUP_INSTALL_FAILED`とする（コミット境界の内側なので、venvは実行前へ戻る）。この手順が要するuvの機能（ビルドの隔離を外すパッケージの指定と、ソース配布物へのハッシュの照合）が使えないuvでは、何も変えずに`E_SETUP_INSTALL_FAILED`とし、メッセージに必要なuvの版を含める（`--no-build-isolation-package`と`--no-binary`を併せて指定し、ハッシュを照合するソース配布物のビルドを、uv 0.13.5で確かめた。それより古いuvが受け付けなければ、そのuvの出力を添える）
- 記録するのは、venvの`speakeasy`の実行ファイルを`tools.speakeasy`へ

#### MemProcFSの導入

`memprocfs`は、MemProcFSのGitHubのリリースの配布物（Windows x64はzip、Linux x86_64はtar.gz）から必要なファイルだけを取り出し、`<tools_root>/memprocfs/venv/`のvenvの`memprocfs`パッケージとして置く（ADR-0231）。PyPIのパッケージは使わない。Linuxのwheelは実行時のライブラリを欠き、欠けてもエラーにならずに読める値が減るためである（ADR-0209・ADR-0230の経緯）。

- 記録するのは、venvのPythonの実行ファイル（Windowsは`Scripts/python.exe`、Linuxは`bin/python`）を`tools.memprocfs`へ。MemProcFSは実行ファイルを持たず、Runnerとワーカーがこのpythonで駆動スクリプトを起動するためである
- Linux aarch64では`E_SETUP_NOT_IMPLEMENTED`で止まる（5章）。リリースにはaarch64の配布物もあるが、確かめていないので対象にしない
- `pin`は`ufrisk/MemProcFS`の最新のリリースから、同じ版の`MemProcFS_files_and_binaries_v<版>-win_x64-<日付>.zip`と`MemProcFS_files_and_binaries_v<版>-linux_x64-<日付>.tar.gz`を選び、lockの`memprocfs.windows-x64`・`memprocfs.linux-x86_64`に`version`・`url`・`sha256`を書く（5章）。版を持たない名前の複製（`-latest.zip`）は選ばない。`setup-tools.yaml`の`memprocfs.release_url`が取得元である。上流はリリースの配布物を置き換えるため、固定したURLは消えることがある。版が同じで日付だけが違う差し替えは下記「差し替えられた配布物」で扱い、ほかは`install`が`E_SETUP_DOWNLOAD_FAILED`で止まり、`pin`し直す
- `install`・`update`は次の順で行う。lockの欄が無ければ`E_SETUP_NOT_PINNED`、`uv`が無ければ`E_SETUP_UV_NOT_FOUND`で、venvに触れない
  1. `venv/`の隣の作業用のディレクトリに、実行中のPythonで`uv venv`を使って新しいvenvを作る。パッケージは入れない（以前の導入のパッケージを残さないため、`venv/`を再利用しない。MemProcFSがダウンロードしたPDBは入れ替えで消え、次の解析で取り直す）。以下の2〜6はこの作業用のvenvに対して行い、その間、以前の導入はそのまま使える
  2. 配布物を取得してSHA-256を照合し、展開する。展開の拒否の規則は「実行環境に応じた取得物」と同じで、Windowsのzipは項目名の`\`を`/`として扱ってから検査する
  3. 次の表のファイルだけを、venvのsite-packagesの`memprocfs/`へ置く。どれかが無い、または実行コードの先頭が形式の識別子（`.so`はELF、`.dll`・`.pyd`は`MZ`）でなければ`E_SETUP_INSTALL_FAILED`とする。ほかのファイル（実行ファイル、ヘッダ、例、`plugins/`、`leechcore_device_*`、WinPMemのドライバ等）は置かない。プラグインは`-disable-python`で使わず、デバイス用のライブラリはファイルの解析に要らない
  4. 同じ場所に空の`Symbols/`を作る。MemProcFSはダウンロードしたPDBをここへ置き、無いか書けなければ`/tmp`へ置くためである
  5. `memprocfs/__init__.py`（`from .memprocfs import *`の1行）と、`memprocfs-<版>.dist-info/METADATA`（名前と版）を書く。駆動スクリプトは版をこのメタデータから読む
  6. **読み込めることを確かめる。** ファイルがそろい先頭が正しくても、このPythonとこのホストで読み込めるとは限らず、駆動スクリプトの`--version`はメタデータとファイルの有無しか読まない。venvのPythonを`-I`の子プロセスで起動し、(a) `leechcore`のライブラリを`ctypes`で読み込んで`LcCreate`・`LcGetOption`・`LcRead`・`LcClose`があること、(b) `import memprocfs`が通り`memprocfs.Vmm`があること（束縛と`vmm`のライブラリが読み込める）を確かめる。失敗すれば`E_SETUP_INSTALL_FAILED`（メッセージに子プロセスのエラー）とする。イメージは開かない

| 種類 | Windows x64 | Linux x86_64 |
| --- | --- | --- |
| 本体とPythonの束縛 | `vmm.dll`・`leechcore.dll`・`vmmpyc.pyd`・`memprocfs.py` | `vmm.so`・`leechcore.so`・`vmmpyc.so`・`memprocfs.py` |
| データ | `info.db` | `info.db` |
| 圧縮メモリの展開・PDBシンボル | `dbghelp.dll`・`symsrv.dll`・`tinylz4.dll`（圧縮の展開はWindows自身の機能を使う） | `libMSCompression.so`・`libpdbcrust.so`・`libpdbcrust2.so` |
| YARA | `vmmyara.dll` | `vmmyara.so`・`vmmyara2.so` |
| ランタイム | `vcruntime140.dll` | なし |
| ライセンス | `LICENSE.txt`・`license_info_all.txt`・`license_dbghelp.txt`・`license_lz4.txt`・`license_vmmyara.txt`・`redist_dbghelp.txt`・`redist_vcruntime.txt` | `LICENSE.txt`・`license_info_all.txt`・`license_libmscompression.txt`・`license_libpdbcrust.txt`・`license_lz4.txt`・`license_vmmyara.txt` |

- 6まで通れば、作業用のvenvを`venv/`と入れ替え、最終の場所でもう一度6の確認をしてから`tools.memprocfs`を記録する（パッケージを持たないvenvは移しても動くが、記録するのは確かめた場所にする）。取得・照合・展開・確認のどこで失敗しても以前の導入は触れられておらず、入れ替えの後の失敗（最終の場所の確認、記録）では以前の導入へ戻る（下記「冪等性と安全性」）。`install`と`update`は同一である
- **差し替えられた配布物（ADR-0285）。** 上流は、版を変えずに、ファイル名の日付だけが違う配布物へ置き換えることがある。lockが固定したURLがHTTP 404のときに限り、`install`・`update`は次の条件をすべて満たすファイルを代わりに使う
  - 固定したURLが`https://github.com/<owner>/<repo>/releases/download/<タグ>/<ファイル名>`の形で、同じリポジトリの同じタグのリリース（GitHubのAPIの`releases/tags/<タグ>`）にある
  - 固定したファイル名が、lockの版と欄（プラットフォーム）のMemProcFSの配布物の名前である
  - ファイル名が、固定した名前と8桁の日付だけが違う（版とプラットフォームが同じ）。日付は固定した名前より新しい
  - 条件に合うファイルが1つだけである
  - APIがそのファイルの`digest`（`sha256:`と64桁の16進数）を示し、取得したファイルが一致する。一致しなければ`E_SETUP_DIGEST_MISMATCH`とし、ほかの候補は試さない
- 使えるファイルが無い（候補が0件か2件以上、`digest`が無い）場合と、APIの呼び出し・代わりのファイルの取得が`E_SETUP_DOWNLOAD_FAILED`になる（回数制限、接続の失敗を含む）場合は、固定したURLの`E_SETUP_DOWNLOAD_FAILED`と案内（上記「取得の失敗」）で止まる。探せなかった理由はメッセージの末尾に加える（回数制限なら解ける時刻とトークンの案内を含む）。取得したファイルを書き込む先の容量不足（`E_DISK_FULL`）など、ほかのエラーは置き換えずにそのまま返す。固定したURLが取得できて中身がlockと違う場合は、従来どおり`E_SETUP_DIGEST_MISMATCH`で、代わりを探さない
- 代わりのファイルを使ったときは、次を行う。lockは書き換えない
  - 標準エラー出力へ`W_SETUP_PINNED_FILE_REPLACED: memprocfs: <固定したファイル名> is gone; installed <使ったファイル名> (SHA-256 <値>), which AtoAmi has not been tested with`を出す
  - `results[].artifacts[]`の`url`・`sha256`は実際に使った値とし、`replaces`（固定していた`url`・`sha256`）を加える
  - 新しいvenvに`atoami-replaced-pin.json`（`artifacts[]`のその要素と同じ内容）を置く。導入後に、入っているものがlockと違うことはこのファイルで分かる。固定どおりに導入したvenvには無い
- **対象は`memprocfs`だけである。** ほかの固定した配布物はファイル名が版で決まり、同じ版の差し替えを別の名前で見分けられない（同じURLの中身が変われば`E_SETUP_DIGEST_MISMATCH`のままである）。`--dry-run`は何も取得しないので、固定した値を示すだけである
- MemProcFS（AGPL-3.0）と`libMSCompression.so`（GPLv3）は、本パッケージのプロセスへ読み込まない。Runnerとワーカーがvenvの駆動スクリプトをargvリストで起動する（8章「MEMORY_DIRの処理方針（MemProcFS Runner）」）。本パッケージもAGPL-3.0-or-laterであり、ライセンスの上では組み合わせられる。分けるのは異常終了と停止を本体に及ぼさないためである
- 束縛は版に依存しないPythonのABIを使う（Windowsは`python3.dll`を読む。LinuxはPython 3.13で確かめた）
- Linuxは、5.19.5の配布物だけの構成が、以前の構成（5.19.4のwheelに5.19.5のライブラリを足したもの）とCLIENT-02のフォレンジックモードの全CSVで同じ行を出すことを確かめた。Windowsは、導入と実行が完了することを確かめた（14章MPF-029）。5.19.6への更新（2026-12-14）も同じ確認をした: 5.19.5と5.19.6のCLIENT-02の38のCSVのうち36が行の多重集合で一致し、残る2つ（`timeline_all`・`timeline_ntfs`）は、5.19.6が孤立ディレクトリ（`$_ORPHAN\$<番号>`）に付ける番号と、その86行のボリューム番号だけが違う。5.19.6を2回走らせると全CSVが一致する（14章MPF-028）。5.19.8への更新（2026-12-27）では、CLIENT-02の38のCSVがすべて5.19.7（`TZ=UTC0`）と一致し、`TZ`をAsia/Tokyo・America/New_Yorkにしても変わらなかった。上流は同じリリースの配布物を差し替えるので、固定した版より古い配布物は取得できなくなることがある
- **以前の構成（PyPIのパッケージ）からの更新。** `setup-tools.yaml`の`memprocfs.pip_package`は廃止した。`--setup-config`で指定する自分の設定ファイルにこのキーが残っていれば、未知キーとして`E_SETUP_CONFIG_INVALID`になるので消す。`--memprocfs-requirements`オプションと`config/memprocfs-requirements.txt`も無くなった。そのうえで、lockに`memprocfs`の2つの欄がある状態で`setup-tools update --tool memprocfs`を実行する
- **版を上げるときの確認。** `pin`で版が変わったら、(1) 配布物の`leechcore.h`の`LC_CONFIG_VERSION`と`MAX_PATH`が駆動スクリプトの値（`0xc0fd0002`、260）と同じことを確かめる。違えば駆動スクリプトの構造体を合わせる（合わせないままでは`LcCreate`が失敗し、休止状態ファイルの読み出しが失敗する）。(2) 上の表のファイルがそろい、実物で動くことを確かめる（14章MPF-023・MPF-028・MPF-029）
- 駆動スクリプトの`--version`は、版に加えてYARAのライブラリが`memprocfs`パッケージのディレクトリにあるかを返す（Linuxは`vmmyara.so`か`vmmyara2.so`のどちらか、Windowsは`vmmyara.dll`）。Linuxで2つとも見るのは、MemProcFSが`vmmyara.so`を読み込めなければ`vmmyara2.so`を読むためである（MemProcFSの`vmm/vmmyarawrap.c`の読み込みの順。2つは依存するOpenSSLが3と1.1で違う）。無い構成は、`memprocfs.yara`を使えないものとし（`docs/mcp/06-evidence-access.md`）、同意したときの解析では警告する（8章）
- **Linux x86_64では、`libusb-1.0.so.0`をローダが読み込めなければ、何も取得せず`E_SETUP_LIBUSB_NOT_FOUND`で止める（ADR-0210）。** `leechcore.so`が`libusb-1.0.so.0`（Ubuntuでは`libusb-1.0-0`）を読み、これが無いとMemProcFSは起動しない。確認は、他のツールの分と一緒に、コマンドの先頭で行う（本節「部分失敗」の「OS要件の事前確認」。lockの確認より前）。検出は、SONAME `libusb-1.0.so.0`を、セットアップのプロセスで実際に`dlopen`して行う（`ctypes.CDLL`。読めなければ`OSError`）。`find_library`のような探索の推測は用いない。`LD_LIBRARY_PATH`にあるSONAMEだけのファイルは読め、壊れたファイルを先に見つけたときは読めないという、ローダの結果と食い違わないためである。venvでのimportは試さない
  - メッセージには、導入すべきパッケージ（Ubuntuでは`libusb-1.0-0`）と、無ければ`mpfs_*`が動かないことを含める。Windowsは確認しない
  - **OpenSSL 3の`libcrypto.so.3`と`libssl.so.3`も同じく、事前確認でどちらかを読み込めなければ`E_SETUP_LIBCRYPTO_NOT_FOUND`で止める（ADR-0210・ADR-0230）。** 2つは同じパッケージ（Ubuntu 24.04以降は`libssl3t64`、22.04は`libssl3`）が持つので、足りないものは「OpenSSL 3」の1つと数え、メッセージは読み込めなかったSONAMEを名指す（`libssl.so.3`だけのこともある）
    - `libpdbcrust.so`は両方を読む。どちらかが無いとPDBシンボルを使えず、MemProcFSは内蔵の情報で動く（代わりの`libpdbcrust2.so`はOpenSSL 1.1を読む）
    - `vmmyara.so`は`libcrypto.so.3`だけを読む。これが無いと`vmmyara.so`は読み込めず、MemProcFSは代わりの`vmmyara2.so`を試す。それも読めなければ（`libcrypto.so.1.1`が無いのが普通）、YARAは使えないが、`vmmyara.so`のファイルが有るために駆動スクリプトの`--version`は「ライブラリあり」を返し、警告も出ない。`libssl.so.3`だけが無い場合、YARAは影響を受けない
    - 検出は`libusb`と同じSONAMEの読み込みで行う。`vmmyara2.so`と`libpdbcrust2.so`のOpenSSL 1.1は代わりのため確認しない
  - 導入後にパッケージが取り除かれた状態で`run`すると、`mpfs_*`のタスクは`E_TOOL_EXEC_FAILED`となる。駆動スクリプトは`memprocfs`より先に`leechcore`のライブラリを`ctypes`で読み込むため、メッセージは`libusb-1.0.so.0`を示す。`memprocfs`の束縛は読み込みの失敗を握りつぶし、`vmmpyc`が無いとしか言わないので、駆動スクリプトが自分で読み込んで原因を取り出す

#### 実行環境に応じた取得物（`hayabusa`・`evtx_dump`・`pstrings`・`rg`）

`pin`は、GitHubリリースの配布物から、実行環境ごとに動くものを選んでlockへ書く。`install`・`update`は、実行環境に対応するlockの取得物を取得する。Windowsは従来どおりx64版を選ぶ。

| 実行環境      | `hayabusa`                                                               | `evtx_dump`                                 | `pstrings`                                             | `rg`                                              |
| ------------- | ------------------------------------------------------------------------ | ------------------------------------------- | ------------------------------------------------------ | ------------------------------------------------- |
| Windows       | `hayabusa-<版>-win-x64.zip`（通常版が無い場合のみ`-live-response`版）    | `evtx_dump-v<版>.exe`                       | `pstrings-v<版>-x86_64-pc-windows-msvc.zip`            | `ripgrep-<版>-x86_64-pc-windows-msvc.zip`         |
| Linux x86_64  | `hayabusa-<版>-lin-x64-gnu.zip`                                          | `evtx_dump-v<版>-x86_64-unknown-linux-gnu`  | `pstrings-v<版>-x86_64-unknown-linux-gnu.tar.gz`       | `ripgrep-<版>-x86_64-unknown-linux-musl.tar.gz`   |
| Linux aarch64 | `hayabusa-<版>-lin-aarch64-gnu.zip`                                      | `evtx_dump-v<版>-aarch64-unknown-linux-gnu` | `pstrings-v<版>-aarch64-unknown-linux-gnu.tar.gz`      | `ripgrep-<版>-aarch64-unknown-linux-musl.tar.gz`  |

- `install`・`update`は、実行環境を`sys.platform`で、Linuxのアーキテクチャを`platform.machine()`で判定し、lockの取得物のキー（`windows-x64`・`linux-x86_64`・`linux-aarch64`）を決める。`x86_64`・`amd64`をx86_64、`aarch64`・`arm64`をaarch64とみなす（大文字小文字を区別しない）。それ以外のアーキテクチャと、WindowsとLinux以外の実行環境は、lockを読む前に`E_SETUP_NOT_IMPLEMENTED`とする。Windowsのアーキテクチャは判定しない。`pin`は導入先を判定せず、3つのキーすべての取得物を解決する
- Linuxではmusl版ではなくgnu版を選ぶ。理由と却下した代替案はADR-0029。`rg`だけは、x86_64のgnu版が配布されていないため、静的にリンクされたmusl版を選ぶ（ADR-0042・ADR-0087）
- 該当する配布物がリリースに無い場合は、`pin`が`E_SETUP_DOWNLOAD_FAILED`とする
- **Linuxでは取得した実行ファイルに実行権限を付ける。** Pythonの`zipfile`は実行ビットを復元せず、`hayabusa`のLinux版zipは実行ファイル自体を`0644`で格納している。`evtx_dump`は単体のファイルとして取得するため、やはり実行ビットを持たない
- `juntei`はx86_64・aarch64とも静的にリンクされたmusl版を選ぶ。zipの中の1つのファイル（配布物と同じ名前）を`juntei/<版>/juntei`（Windowsは`juntei.exe`）に置き、Linuxでは`--version`で起動を確かめる。RPL-1.5のツールを別のプログラムとして呼び出し、再配布もコードや定義の取り込みもしない
- **実行ファイルを検証する。** Linuxでは、先頭がELFの識別子（`\x7fELF`）であること、および実際に起動できることを確かめる。起動の確認は、`hayabusa`では従来の後処理`update-rules`が兼ね、`evtx_dump`・`pstrings`・`rg`では`--version`を実行する。gnu版は配布元のビルド環境より新しいglibcを要するため、古いglibcの環境は`run`ではなく`setup-tools`の時点で失敗する。いずれの検証も下記「冪等性と安全性」のstagingの内側で行い、失敗すれば既存の配置と記録は変化しない。Windowsの検証は従来どおりとする
- 実行ファイルの名前は配布物の名前から決める。`hayabusa`はzip名から`.zip`を除いた名前（Windowsは`.exe`付き）、`evtx_dump`は配布物の名前そのものである。`pstrings`はアーカイブの中の`pstrings-v<版>-<ターゲット>/pstrings`（Windowsは`pstrings.exe`）を`pstrings/<版>/`の直下へ置き、その名前とする。`rg`も同じく、アーカイブの中の`ripgrep-<版>-<ターゲット>/rg`（Windowsは`rg.exe`）を`rg/<版>/`の直下へ置く。`yara_x`は、アーカイブの根にある`yr`（Windowsは`yr.exe`）を`yara_x/<版>/`の直下へ置く（上流のアーカイブは根に実行ファイルだけを持つ）。アーカイブの展開は、絶対パス・`..`を含むパス・展開先の外を指すリンクを持つものを拒否する（EZ Toolsと同じ）
- `capa`と`floss`は、zipの根にある実行ファイル`capa`・`floss`（Windowsは`.exe`付き）を`capa/<版>/`・`floss/<版>/`の直下へ置く（上流のzipは根に実行ファイルだけを持つ）。取得物は、`capa`が`capa-v<版>-windows.zip` / `capa-v<版>-linux.zip` / `capa-v<版>-linux-arm64.zip`、`floss`が`floss-v<版>-windows.zip` / `floss-v<版>-linux.zip`である。起動の確認は`--version`で行う
- `pstrings`は版の固定を上流の`SHA256SUMS-<ターゲット>.txt`に頼らない。`pin`は他のツールと同じく取得物のSHA-256を自ら計算してlockへ書く

#### Hayabusaの出力プロファイル

`install`・`update`は、展開した配布物の`config/profiles.yaml`（実行ファイルの隣）の末尾に、`HayabusaRunner`が使う`atoami`プロファイル（8章「Hayabusaの起動（HayabusaRunner）」）を、公開前のstagingで足す。毎回ハッシュを照合した配布物を展開し直すため、何度実行しても1回分である。改行コードは元のファイルに合わせる（配布物は末尾に改行が無い）。ファイルが無ければ`E_SETUP_INSTALL_FAILED`とし、既存の配置を残す。`update-rules`はこのファイルに触れない。このプロファイルを足す前の版で導入した環境は、`install`か`update`の再実行が必要で、それまで`HayabusaRunner`は失敗する（ADR-0268）。

#### YARA Forgeの導入

YARA Forge（`YARAHQ/yara-forge`）は、公開されているYARAの規則を集めて品質で選別した3つのパッケージ（`core`・`extended`・`full`）を、日付をタグとするリリースで配布する。実行ファイルではなく規則のデータであり、実行環境を問わない（ADR-0170）。

- **版は固定しない（ADR-0225）。** lockに欄を持たず、`pin`の対象でもない。`install`・`update`・`update-rules`は、`setup-tools.yaml`の`yara_forge.release_url`が示すリポジトリの最新のリリース（GitHubのAPIの`releases/latest`）を導入する。APIの呼び方（トークン、回数制限、`E_SETUP_DOWNLOAD_FAILED`）は本節「`setup-tools`仕様」の規則に従う。lockに`yara_forge`の欄が残っていれば、lockを読むコマンドは未知のツールとして不正なlock（`E_SETUP_CONFIG_INVALID`）とする。`yara_forge`だけの`install`・`update`・`update-rules`はlockを読まないため、止まらない
- リリースのタグは8桁の数字（日付）とし、3つのzip（`yara-forge-rules-<パッケージ>.zip`）がそのリリースに揃い、それぞれにAPIの`digest`（`sha256:…`）があることを要する。満たさなければ何も取得せず`E_SETUP_DOWNLOAD_FAILED`とする。取得したファイルは`digest`と照合し、一致しなければ`E_SETUP_DIGEST_MISMATCH`（期待値・実際の値・URLを示す。`pin`の案内は含まない）とする
- 3つを取得して照合し、それぞれの中の規則のファイル`packages/<パッケージ>/yara-rules-<パッケージ>.yar`を`yara_forge/<タグ>/`の直下へ置き、そのディレクトリを`tools.yara_forge`へ記録する。zipの中のそれ以外のファイルは置かない
- **`tools.yara_forge`の記録が配置先の`yara_forge/<最新のタグ>/`で、3つの規則のファイルが揃っていれば、何も取得せず、コンパイルもせず、配置と記録を変えずに成功する。** ファイルが欠けていれば取得して置き直す
- **`tools.yara_x`が設定済みなら、公開の前に、3つの規則のファイルをそれぞれ`yr compile`でコンパイルできることを確かめる。** できなければ`E_SETUP_INSTALL_FAILED`とし、既存の配置と記録は変えない。`yr`で読めない規則を配置して、誤りを走査の時点まで先送りしないためである。`tools.yara_x`が未設定なら確かめない（`--all`の固定順では`yara_x`が先に導入される）
- **残すのは、新しいリリースと直前のリリースの2つである。** 公開と記録が済んだ後で、同じ`yara_forge/`の直下にある、名前が8桁の数字のディレクトリ（シンボリックリンクとジャンクションは除く）を、新しいものと、実行の直前に`tools.yara_forge`が指していたものを残して削除する。直前の記録がその`yara_forge/`の直下の別のディレクトリを指していなかった場合（初回、別の`--tools-root`、同じタグの置き直し）と、`yara_forge`の取得・照合・確認・公開・記録のいずれかが失敗した場合は、何も削除しない。削除は`yara_forge`の公開と記録に続けて行い、`--all`で後のツールが失敗しても取り消さない（本節「部分失敗」のツールごとのコミット）。削除できないディレクトリ（Windowsで`yr`が開いている等）は警告を標準エラー出力へ書いて残し、成功は変えない。次に置き換える回で削除する
- **1つの`yara_forge/`を書き換える`setup-tools`は、同時に1つだけ実行する。** `yara_forge/`は1つの`tools.yaml`が使う前提である。削除は実行している側の記録だけを基に決め、排他はしない。並行した実行や、同じ`yara_forge/`を指す別の`tools.yaml`があると、そちらの記録が指す版が削除されうる
- 受理済みのジョブは受理時の規則のファイルの絶対パスを持つ。削除されたリリースを指すジョブの扱いは、運用者の規則のファイルが無くなった場合と同じである（`docs/mcp/06-evidence-access.md`「規則の集まり」）
- **配置とみなすのは、名前がタグの実体のディレクトリだけである。** シンボリックリンクとジャンクションは、名前や指す先によらず配置とみなさない。記録がそれを指していれば、同じ版の判定にも、古いリリースを削除する条件の「直前の記録」にも当たらず、`update-rules`は`E_SETUP_TOOL_NOT_INSTALLED`で止まる。`yara_forge/`やその上の階層がリンクであること、記録が相対パスであることは妨げない
- 実行環境による制約は無い（WindowsとLinuxで同じ取得物を使う）

#### Detect It Easyの導入

Detect It Easyのコマンドライン版`diec`は、判定の規則をQtのスクリプトエンジンで実行するため、Qt5（`libQt5Core`・`libQt5Script`）を要する。Linuxの配布物はdeb・rpm・AppImageで、単体の実行ファイルは無い（ADR-0169）。

- **Windows:** lockが固定した`die_win64_<版>.zip`を取得して照合し、`die/<版>/`へ展開して、`diec.exe`を`tools.die`へ記録する。zipはQtのDLLとシグネチャのデータベースを同梱する。起動の確認は`diec.exe --version`で行う
- **Linux:** 取得も配置もせず、lockも読まない（上記「lockの対象」の例外）。`E_SETUP_NOT_PINNED`にはならない。利用者がOSのパッケージ（上流のdeb・rpm、または配布物のパッケージ）として導入する。`setup-tools install --tool die`・`update`は、`PATH`上の`diec`を探し、`diec --version`が動くことを確かめて、その絶対パスを`tools.die`へ記録する
  - `diec`が見つからなければ、`E_SETUP_DIE_NOT_FOUND`で止まり、入手先（上流のリリース）を示す。`tools.die`は書かない（既にあれば残す）
  - `diec`は見つかったが`--version`が動かなければ（Qt5の共有ライブラリが無い等）、`E_SETUP_DIE_NOT_RUNNABLE`で止まり、`diec`の出力の先頭と、要るパッケージ（Ubuntuでは`libqt5script5`）を示す。`tools.die`は書かない
  - どちらのエラーでも、Linuxでは何も取得も配置もしていないため、戻すものは無い（ADR-0211）。`--all`では、他のツールの不足と一緒に挙げられ、どのツールも導入されない（固定順で`die`より前のツールも含む）。Detect It Easyを入れない利用者は`--tool`で対象を指定する
  - 版とSHA-256は固定できない。実行した版は、ジョブの結果の`tool.version`に記録される
- `tools.die`を手で書いてもよい（`diec`を`PATH`の外に置いた場合）。`setup-tools`は、手で書かれた値を、`PATH`上に`diec`が見つかったときだけ置き換える

#### CyberChefの導入

CyberChefはJavaScriptで書かれ、Node.jsから使うAPIを持つ（npmのパッケージ`cyberchef`。Node.js 24以上27未満を要する）。依存のnpmのパッケージが多い（約100）ため、単体の実行ファイルの形では配らない（ADR-0183）。

- **Node.js:** lockの`cyberchef`の、実行環境のキーの取得物が固定した公式の配布物（Linuxは`node-v<版>-linux-<arch>.tar.xz`、Windowsは`node-v<版>-win-x64.zip`）を取得してSHA-256を照合し、`node/<版>/`へ展開して、実行ファイル（Linuxは`bin/node`、Windowsは`node.exe`）を`tools.node`へ記録する。版はCyberChefが対応する範囲のLTSを固定する（2026-11時点で26系）
- **CyberChef:** 本リポジトリの`config/cyberchef/package.json`・`package-lock.json`（`cyberchef`の版と、依存を含むすべてのパッケージの版・取得元・完全性のハッシュ。`cyberchef`が読み込むのに開発用の依存としか宣言していない`terser`も、直接の依存として固定する）を`cyberchef/<版>/`へ写し、導入したNode.jsに同梱の`npm`で`npm ci --omit=dev --ignore-scripts`を実行する。npmが各パッケージを完全性のハッシュと照合し、一致しなければ失敗する。導入したディレクトリ（`node_modules`を持つ）を`tools.cyberchef`へ記録する
  - npmのパッケージは、lockのSHA-256の照合（上記「取得物は、展開・実行・公開の前にlockのSHA-256と照合する」）の対象外である。Node.jsの取得物を照合して展開した後に、npmがステージングのディレクトリの中で各パッケージを`package-lock.json`の完全性のハッシュと照合する。照合と導入が終わるまで`tools.node`・`tools.cyberchef`を記録せず、失敗すればステージングを捨てて既存の配置と記録を変えない
  - `--ignore-scripts`で、どのパッケージの導入時のスクリプトも動かさない。`cyberchef`の導入時のスクリプト（`npx grunt`で2つの書き換えをする）は、開発用の依存の`grunt`をlockの外から取得するため動かさない。代わりに、`npm ci`の後に、`cyberchef`に同梱の`src/core/config/scripts/fixCryptoApiImports.mjs`（`crypto-api`のimportに拡張子`.mjs`を足す書き換え）だけを、導入したNode.jsでステージングの中で実行する。照合済みのパッケージの中のファイルを書き換えるだけで、通信しない。もう1つの書き換え（`fixSnackBarMarkup.mjs`）はブラウザの表示のためのもので、Node APIでは要らないので行わない
  - 版を上げるのは、`package.json`の版を変えて`package-lock.json`を作り直すリポジトリの変更として行う（`setup-tools pin`の対象にしない）。上げるときは、Node APIの操作の一覧を作り直し、増えた操作が外部へ通信しないかを見直して、`THIRD_PARTY_NOTICES.md`の版も合わせる。テスト（`tests/test_cyberchef_operations.py`）は見直した操作名の一覧のSHA-256を持ち、操作名が変わると、見直して記録し直すまで失敗する。操作名が変わらない版ではこのテストは失敗しないので、見直しの要否をテストの成否で判断しない（`docs/mcp/06-evidence-access.md`「CyberChef」）
- npmは起動行が`#!/usr/bin/env node`なので、導入したNode.jsの`bin`を`PATH`の先頭に置いて実行する
- 起動の確認は、同梱の起動スクリプトにCyberChefの版を出させて行う。確かめられなければ`E_SETUP_INSTALL_FAILED`とし、既存の配置と記録は変えない
- `install`・`update`はnpmのレジストリ（`registry.npmjs.org`）へ接続する。接続できなければ`E_SETUP_DOWNLOAD_FAILED`とする

#### 7-Zipの導入

`sevenzip`は、7-Zipの公式のリリース（GitHubの`ip7z/7zip`）をlockの版とSHA-256で固定して導入する（ADR-0224）。

- Linux x86_64は`7z<版>-linux-x64.tar.xz`を展開し、`7zz`と`License.txt`を`sevenzip/<版>/`へ置き、`7zz`を`tools.sevenzip`へ記録する
- Windows x64は`7z<版>-x64.msi`を、`msiexec /a <msi> /qn TARGETDIR=<ステージング>`（管理用の展開。インストールせず、管理者の権限を要さない）で展開し、`7z.exe`・`7z.dll`・`License.txt`を`sevenzip/<版>/`へ置き、`7z.exe`を`tools.sevenzip`へ記録する。`7za.exe`はRARを読めないため使わない
- Linuxのaarch64とその他の実行環境では導入しない（`E_SETUP_NOT_IMPLEMENTED`）
- 起動の確認は、`7zz i`（Windowsは`7z.exe i`）が終了コード0で終わり、形式の一覧に`Rar5`があることで行う。確かめられなければ`E_SETUP_INSTALL_FAILED`とし、既存の配置と記録は変えない
- 7-ZipはGNU LGPLで、RARの展開のコードにはunRARの制限がある（`License.txt`）。本パッケージは7-Zipを同梱せず、リンクもせず、別のプロセスとして起動する

#### Tesseractの導入

`tesseract`は、OCR（10章10.19）に使うTesseractと、英語・日本語の言語データ（`tessdata_fast`のタグ4.1.0、Apache-2.0）を、lockの版とSHA-256で固定して導入する（ADR-0310）。任意のツールで、無くても`run`は止まらない。

| 実行環境      | 取得物                                                                                           |
| ------------- | ------------------------------------------------------------------------------------------------ |
| Windows x64   | 開発元（`tesseract-ocr/tesseract`）のGitHubリリースのインストーラー（署名は無い）                |
| Linux x86_64  | `AlexanderP/tesseract-appimage`のAppImage。**開発元の配布ではなく、開発元の導入の文書が案内する個人の配布**である。glibcとローダーを同梱し、配布元にライセンスの表示は無い |

- **インストールもマウントもせず、取得物を実行せずに展開する。** AppImageは、ELFのセクションヘッダーの表の直後から始まるSquashFSを、依存にある`dissect.squashfs`で読む。Windowsのインストーラー（NSIS）は、lockの`sevenzip`のMSIを一時ディレクトリーへ取得して「7-Zipの導入」と同じ手順で展開した`7z.exe`で展開する。`tools.sevenzip`は使わず、ほかのツールの導入の順番に依存しない
- 置くものは`tesseract/<版>/`の次のものだけとする。学習用のプログラムは置かない
  - Linux: `AppRun`・`ld-linux-x86-64.so.2`・`usr/bin/tesseract`・`usr/lib/`（同じディレクトリー内を指すシンボリックリンクを含む）・`usr/share/doc/tesseract-ocr/`のライセンスと著者
  - Windows: `tesseract.exe`・`*.dll`・`doc/`のライセンス・著者・SBOM
  - `tessdata/`: 取得した`eng.traineddata`と`jpn.traineddata`。配布物に入っている言語データは置かない
- AppImageの中の名前は、1つの普通のパス要素の連なりだけを受け付ける。上の一覧の外を指すリンク、特殊ファイル、展開後の合計が512 MiBを超える内容は`E_SETUP_INSTALL_FAILED`とする。Windowsのインストーラーは7-Zipで展開し、展開後の大きさは調べない（内容はlockのSHA-256で固定する）。取得物はそれぞれ別の一時ディレクトリーに保存する
- Windowsは、lockの`sevenzip`の取得物も何かを取得する前に確かめる（無ければ`E_SETUP_NOT_PINNED`）。`list`・`--dry-run`・`results[].artifacts`には`sevenzip-windows-x64`として示す
- `tools.tesseract`にはLinuxは`AppRun`（同梱のローダーで本体を起動する`/bin/sh`のスクリプト）、Windowsは`tesseract.exe`を記録し、`tools.tessdata`には`tessdata/`を記録する。2つは1回の置き換えで記録する。利用者が書いた値は、ほかのツールと同じく置き換える
- 起動の確認は、`--version`がlockの版を示し、`--list-langs --tessdata-dir <tessdata>`に`eng`と`jpn`があることで行う。確かめられなければ`E_SETUP_INSTALL_FAILED`とし、既存の配置と記録は変えない
- 配置は版のディレクトリーで、`update`と古い版の削除はほかの版付きのツールと同じである。言語データだけを差し替える`pin`の後の`update`も、同じ版のディレクトリーを作り直す
- 5.5.4以前には、細工した画像などによるメモリーの不正な読み書きや終わらない処理の勧告があり、5.5.6でも同種の修正が続いた。利用者が自分で入れるTesseractは5.5.6以降を勧める
- `pin`は両OSの最新のリリースと`setup-tools.yaml`の`tesseract.tessdata_ref`の言語データを解決し、GitHubが取得物のダイジェストを示すものは照合する

#### 実行環境による制約

ツールによって、導入できる実行環境が決まっている。実行環境（`sys.platform`）とLinuxのアーキテクチャ（`platform.machine()`）が次に当たる場合、`install`・`update`は、lockを読む前、何も取得する前に`E_SETUP_NOT_IMPLEMENTED`で失敗する。`pin`は導入先を判定しないため、この制約を受けない（Linuxの上でWindows用の固定値を作れる）。既存の配置と`tools.*`の記録は変化しない。取得してから失敗させないのは、動かない実行ファイルを配置して記録すると、誤りが`run`の時点まで先送りされるためである。

| ツール             | 導入できない実行環境                                                                                              |
| ------------------ | ----------------------------------------------------------------------------------------------------------------- |
| `hayabusa`         | WindowsとLinux以外、およびLinuxのx86_64・aarch64以外（本節「実行環境に応じた取得物（`hayabusa`・`evtx_dump`・`pstrings`・`rg`）」） |
| `evtx_dump`        | 同上                                                                                                              |
| `pstrings`         | 同上                                                                                                              |
| `rg`               | 同上                                                                                                              |
| `juntei`           | 同上                                                                                                              |
| `yara_x`・`capa`   | 同上                                                                                                              |
| `floss`            | 同上、およびLinuxのaarch64（上流が配布していない）                                                                |
| `die`              | WindowsとLinux以外（Linuxはアーキテクチャを問わない。取得せず、導入済みのものを探すため）                          |
| `eztools`          | 同上（本節「EZ Toolsの導入」）                                                                                    |
| `cyberchef`        | 本プロジェクトが対象とする組（`windows-x64`・`linux-x86_64`・`linux-aarch64`）以外                               |
| `sevenzip`         | Windows x64とLinux x86_64以外                                                                                     |
| `tesseract`        | 同上                                                                                                              |

OSのパッケージを要るツールとその欠け方は、5章「ホストのOSパッケージ」の表を正本とする。Windowsで、導入の途中の起動確認（`run_setup_step`で起動するすべてのツール）が、「必要なDLLが見つからない」終了コード`0xC0000135`で、出力なしに終わったときは、`E_SETUP_INSTALL_FAILED`のメッセージに、必要なDLLが見つからなかったことと、`vcruntime140.dll`が見つからないのであればMicrosoft Visual C++ 再頒布可能パッケージ（x64）を入れることを示す（ADR-0210）。終了コードはどのDLLかを示さないため、再頒布可能パッケージは条件付きの案内にとどめる。出力があるときは、その出力を示す従来のままにする。CyberChefの`node`は別の起動経路を持ち、この案内の対象に含めない（`node`はCRTに依存しない）。
判定は各ツールのハンドラの`unavailable_reason()`が行い、`install`・`update`・`list`・`--dry-run`は同じ判定と同じメッセージを用いる。`list`と`--dry-run`は、導入できないことを取得を行わずに示す（本節「出力」）。`eztools`のLinuxのアーキテクチャの判定は、`hayabusa`・`evtx_dump`と同じとする（本節「実行環境に応じた取得物（`hayabusa`・`evtx_dump`・`pstrings`・`rg`）」）。EZ Toolsの`net`の配布物はCPUを問わないマネージドコードであり、CPUの制約は.NETランタイムの側にある。例外はAmcacheParserが同梱するSQLiteのネイティブライブラリで、Linux用はx64だけである（aarch64への影響は12章）。Microsoftが配布するLinux用の.NET 10ランタイムはx64・arm64・arm（32ビット）の3つで、それ以外のアーキテクチャのランタイムは無い。armはランタイムとしては存在するが、他のツールにそろえて対象としない。

#### 冪等性と安全性

- **照合は、コミット境界の内側で、公開より前に行う。** SHA-256が一致しない取得物は、展開も実行も公開もされない。署名が検証できない`<Tool>.zip`は、作業ディレクトリのstagingへ展開されるが、検証を通るまで実行も公開もされない。したがって`E_SETUP_DIGEST_MISMATCH`・`E_SETUP_SIGNATURE_INVALID`・`E_SETUP_NOT_PINNED`は、既存の配置と`config/tools.yaml`を1バイトも変えない。`pin`は配置にも`config/tools.yaml`にも触れない
- **`--confirm`を要求しない。** 破壊の範囲が、これから配置するツール1つ（とその古い版のディレクトリ）に閉じているためである。他ツール、ケースデータには触れない
- **ツールごとにコミット境界を1つ定める。** 1ツールの実行は「新しい配置の公開」と「`tools.<key>`への記録」が**両方**成功した時点でコミットとする。取得・展開・検証・公開・記録・インストーラー実行・後処理のいずれが失敗しても、当該ツールはコミット前の配置へ戻る。パスの記録をコミット境界の外に置くと、失敗を報告しながら新しい配置だけが残り、報告と実体が食い違う
- **「コミット前の配置」には「配置が無い」状態を含む。** 初回導入がコミットに失敗した場合、公開済みの配置を取り除いて実行前の状態へ戻す。旧配置の復元だけを巻き戻しとみなすと、初回導入だけが失敗報告後も残る
- **1回のツール実行が生む`tools.*`記録は、全体で1つの更新とする。** EZToolsのように1実行で複数キーを記録するツールでも、途中まで書けた状態は作らない。キー単位に書くと、後段の失敗で巻き戻した配置に対する記録だけが残る
- **記録の原子性境界は`config/tools.yaml`の置き換えそのものとする。** 更新後の内容を全キー分メモリ上で組み立て、一時ファイルへ書いてから1回のrenameで可視化する。したがって記録の失敗は「可視化前」にのみ起こり、失敗時の`config/tools.yaml`は更新前と1バイトも変わらない。可視化後に設定を巻き戻す経路は設けない。設ける必要が無いのは、記録がツール実行の最後の可謬ステップだからである
- **記録に失敗した場合、書きかけの一時ファイルは削除する。ただし削除できないことがある。** 削除自体が失敗した場合は、元の失敗を差し替えず、削除できなかった旨と残った一時ファイルの場所をエラーへ付記して元の失敗をそのまま送出する。一時ファイルはその場に残す。利用者へ報告すべきは記録が失敗した理由であり、後片付けの失敗でそれを置き換えると原因が失われる。配置の巻き戻しが失敗した場合（本節の複製・初回導入の項）と同じ扱いである
- **失敗は既存の配置を壊さない。** 区分ごとに次の方式で保証する。旧配置を削除してから新配置を置く順序は、いずれの区分でも採らない（15章「キャンセル時の公開境界」と同じ規則）
  - 版付き配置: 取得・展開・実行ファイルの検証・配置後に実行する後処理（Hayabusaの`update-rules`等）を、配置先の隣のstagingディレクトリで完結させる。検証を通ってからstagingを配置先へrenameで差し替え、続けて`tools.<key>`を記録する。既存の配置はrenameが成功する瞬間まで残り、記録が失敗した場合は差し替えを巻き戻す
  - 自己管理ルート: 上流インストーラーを走らせる前に現行ツリーを複製し、インストーラー・検証・記録のいずれかが失敗した場合は複製を元のパスへ戻す。実行中は1本分の複製が余分に必要になるが、その場で更新する上流インストールを取り消せる手段はこれ以外にない
- **巻き戻し自体が失敗した場合、退避した複製を削除しない。** 復元できなかった旨と複製の場所をエラーへ付記して終了する。復元に失敗したうえで最後の複製まで消すと、回復可能な失敗が配置の喪失になる。付記された場所からの復旧は利用者の手作業とする。初回導入の取り除きが失敗した場合も同様に、残った配置の場所を付記する
- `config/tools.yaml`の更新は一時ファイル経由の置き換えとする。書きかけの`config/tools.yaml`はコミットでも巻き戻しでもないためである
- 同一バージョンに対する再実行はno-opではなく、同じ配置を再構築して同じパスを記録する。結果は収束するが、取得は毎回発生する。`yara_forge`だけは、記録が最新のリリースを指していれば何も取得しない（本節「YARA Forgeの導入」）
- `--dry-run`は取得を行わず、ツールごとの`tool`・`action`・`summary`・`source`を`steps[]`として返す

#### 部分失敗

- **OS要件の事前確認。** `install`・`update`は、何かを取得する前に、対象にしたすべてのツールの、取得せずに確かめられるOS要件を調べる（ADR-0210）。対象は`--all`なら全ツール、`--tool`ならその指定で、この実行環境で導入できないツール（`E_SETUP_NOT_IMPLEMENTED`）は含めない。確かめるのは、Linuxの`eztools`のICU（`E_SETUP_ICU_NOT_FOUND`）、Linux x86_64の`memprocfs`のlibusbとOpenSSL 3（`libcrypto.so.3`・`libssl.so.3`を1つの要件とする。`E_SETUP_LIBUSB_NOT_FOUND`・`E_SETUP_LIBCRYPTO_NOT_FOUND`）、Linux x86_64の`cyberchef`のlibatomic（`E_SETUP_LIBATOMIC_NOT_FOUND`）、Linuxの`die`の`diec`の有無と起動（`E_SETUP_DIE_NOT_FOUND`・`E_SETUP_DIE_NOT_RUNNABLE`）である。`--dry-run`・`list`・`update-rules`では行わない（`update-rules`は自前のICUの確認を持つ）
  - **足りないものは、ツールを重複して数えず、種類ごとに1つと数える。** 同じツールが`--tool`に複数回指定されても（CLIは指定の繰り返しをそのまま通す）、足りないものは1回だけ数え、実行の順序は変えない。1つなら、そのエラーのコードで、2つ以上なら`E_SETUP_OS_PACKAGES_MISSING`で止まる。後者のメッセージは、足りないものの数と、その1つずつを「コード: メッセージ」の形で挙げる。どちらも何も取得せず、何も配置せず、何も記録せず、`results[]`に何も現れない。固定順の前のツールも導入されない。報告されたものをすべて満たせば、この事前確認は通る。lockの確認など、後ろの確認は別に行うため、コマンド全体が成功するとは限らない
  - 取得と配置の後でないと分からないもの（`--version`の起動確認、`RECmd --sync`の終了コード。Windowsの`.NET`とVC++の再頒布可能パッケージを含む）はここに含めず、下の規則に従う
- 固定順に1ツールずつ処理し、**最初の失敗で中断する**。以降のツールは実行しない
- 失敗したツール自身の配置と`tools.*`記録は、上記のコミット境界により失敗前の状態へ戻る。ツールをまたぐロールバックは行わず、コミットまで到達したツールの配置と記録はそのまま残す。取得済みの正しいツールを巻き戻す利点がなく、再実行が残りを進めるためである
- 中断時の終了コードは`1`とし、該当する`E_SETUP_*`コードを表示する。成功したツールの結果は失われるため、`--verbose-setup-logs`が進捗を標準エラー出力へ残す
- 対象の実行環境で導入できないツールは`E_SETUP_NOT_IMPLEMENTED`とする（本節「実行環境による制約」）

#### 出力

標準出力にはJSONドキュメント1件のみを出力し、進捗・警告は標準エラー出力へ書く。

`action`は`list`が`setup-tools-list`、`install`が`setup-tools-install`、`update`が`setup-tools-update`、`pin`が`setup-tools-pin`をとる。

| モード      | 主要フィールド                                                                                                    |
| ----------- | ----------------------------------------------------------------------------------------------------------------- |
| `list`      | `action` / `setup_config` / `setup_lock` / `supported_tools[]` / `sources` / `pinned` / `unavailable`             |
| `--dry-run` | `mode`（`dry-run`） / `action` / `setup_config` / `setup_lock` / `steps[]`                                        |
| 実行        | `mode`（`apply`） / `action` / `setup_config` / `setup_lock` / `tools_config` / `tools_root` / `results[]`        |
| `pin`       | 下記「`setup-tools pin`」                                                                                         |

`results[]`の各要素は`tool`・`action`・`status`・`installed_path`・`details`・`artifacts[]`を持つ。`status`は成功のみを表す。失敗したツールは`results[]`へ現れず、コマンド自体が上記の`E_SETUP_*`で終了する。

`artifacts[]`は、照合して導入した取得物を列挙する。各要素は`name`（lockの取得物のキー。5章。`yara_forge`は`core`・`extended`・`full`）・`url`・`sha256`と、lockが`version`を持つ場合の`version`を持つ。EZ Toolsの`<Tool>.zip`の`sha256`は、取得したファイルから計算した値で、照合には使わない（導入した内容を後から特定するための記録である）。差し替えられた配布物を使った`memprocfs`の要素は`replaces`を加えて持つ（上記「MemProcFSの導入」）。EZ Toolsの要素は`signature`を加えて持つ。`signature`は、`signer`（検証した署名者名）・`files`（検証したファイルの数）・`timestamped`（そのうち、タイムスタンプを持つファイルの数。複数の署名を持つファイルは、検証を通った署名の1つでもタイムスタンプを持てば数える）・`signed_at`（タイムスタンプが示す署名時刻の最小と最大を、UTCのISO 8601で`{"earliest": …, "latest": …}`としたもの）を持つ。`signed_at`はタイムスタンプを持つファイルだけから求め、1つも持たなければ`null`とする（署名を持つがタイムスタンプを持たないファイルは、検証時の時刻で期限を判定して受理され（5章）、検証時の時刻を署名時刻として報告しない）。タイムスタンプを持つファイルと持たないファイルが混在する場合は、`timestamped`が`files`より小さくなる。署名時刻は、URLに版を持たない`<Tool>.zip`の、導入した版を示す唯一の手がかりである。`volatility3`は空配列とし、代わりに`sources`へ要件ファイルのパス（`requirements`）・そのSHA-256（`requirements_sha256`）・用いた`uv`のパス（`uv`）を示す（`results[]`で`sources`を持つのは`volatility3`のみ）。`details`には、venvに実際に入ったパッケージを（要件ファイルの全マーカー分ではなく、`uv pip freeze`が示すもの）`packages=<名前>==<版>,…`で、`linux_symbols=deferred:<URL>`（シンボルは取得しない）を並べる。`hayabusa`の`details`には、`update-rules`が入れたルールのコミット（`rules_commit=<コミットID>`）を加える。コミットを読み取れない場合は`rules_commit`を省き、警告を標準エラー出力へ書く。`yara_forge`の`details`は`version_before=<タグ>;version_after=<タグ>`（実行の前に記録が無ければ`version_before`を省く）で、何も取得しなかった実行の`artifacts[]`は空である。`eztools`の`details`は、記録したキー（`updated_tools=<キー>,…`）を持ち、Linuxはさらに導入したランタイムの版（`dotnet=<版>`）を持つ（本節「EZ Toolsの導入」）。

`list`の`sources`と`--dry-run`の`steps[]`の`source`は、`setup-tools.yaml`の取得元、つまり`pin`（`yara_forge`は`install`・`update`・`update-rules`）が最新版を解決する元を示す。`yara_forge`は固定の対象でないため、`list`の`pinned`にキーが無く、`--dry-run`の`yara_forge`の要素は`pinned`を持たない（固定の対象で欄が無いツールの`null`とは区別する）。`list`の`pinned`は、ツール名をキーに、この実行環境で`install`・`update`が取得するlockの取得物（`artifacts[]`の要素と同じ形の配列。lockが持たない`sha256`と、導入のときに初めて決まる`signature`は持たない）を示す。lockに欄が無いツールと、この実行環境に導入できないツールは`null`とする。`volatility3`は、要件ファイルのパス・SHA-256・パッケージ（ファイルが固定する全マーカー分の`<名前>==<版>`の配列）を持つオブジェクト`{"requirements": …, "sha256": …, "packages": […]}`とし、要件ファイルが無ければ`null`とする。`memprocfs`は、他のlockの対象のツールと同じく、この実行環境の配布物（本節「MemProcFSの導入」）の`artifacts[]`の形の配列で、lockが無ければ`null`とする。`list`の`sources.memprocfs`は`{"release_url": …}`とする。`steps[]`の固定の対象のツールの要素にも同じ形の`pinned`を加える。

`list`の`sources.eztools`は、`download_base_url`と、この実行環境で取得するツール名の配列`tools`（両方の実行環境で`RECmd`・`LECmd`・`JLECmd`・`MFTECmd`・`AmcacheParser`の5つ）を持つオブジェクトとする。Linuxはさらに`dotnet_releases_url`を持つ。`hayabusa`・`evtx_dump`・`volatility3`の`sources`の形は変えない。

実行環境の判定は`install`・`update`と同じものを用いる。WindowsとLinux以外、およびLinuxのx86_64・aarch64以外では`install`・`update`が`E_SETUP_NOT_IMPLEMENTED`となる（本節「実行環境による制約」）。`list`と`--dry-run`は取得を行わないため失敗させない。`--dry-run`の`steps[]`の`summary`は、導入できないことを`install`と同じ`E_SETUP_NOT_IMPLEMENTED`の理由で述べる。lockが無い、またはこの実行環境で必要な取得物が欠けているツールの`summary`は、`install`と同じ`E_SETUP_NOT_PINNED`の理由で述べる。いずれも`--dry-run`自体は失敗させない。取得を行わないプレビューであり、`--all`で他のツールの計画まで失わせないためである。固定済みの取得物の`summary`は、導入する版（`version`が無い取得物は`sha256`の先頭。EZ Toolsの`<Tool>.zip`は、署名を検証する旨と`ZimTech LLC`）を述べる。古い版を削除するツール（本節「古い版の削除」）の`summary`は、`install`・`update`とも、条件を満たせば古い版を削除することを述べる（削除する対象は列挙しない）。Linuxで選ぶ配布物の名前（例: `lin-x64-gnu`、`x86_64-unknown-linux-gnu`）は、`pinned`のURLに現れる。

`list`の`unavailable`は、この実行環境で`install`・`update`が取得の前に`E_SETUP_NOT_IMPLEMENTED`となるツールを、ツール名をキー、`install`が出すメッセージを値とするオブジェクトで示す（例: `{"hayabusa": "E_SETUP_NOT_IMPLEMENTED: ..."}`）。すべて導入できる環境では`{}`とする。`supported_tools[]`と`sources`は実行環境によらない（`sources.eztools`の`tools`と`dotnet_releases_url`を除く）。

#### `setup-tools update-rules`

導入済みのツールが上流から配る規則データだけを更新するサブコマンド。実行ファイルは取得せず、lockも読まず、`config/tools.yaml`の実行ファイルパスも変えない。対象は`hayabusa`（`rules/`、`update-rules`実行ファイル自身の付属コマンド）、`eztools`（RECmdが`--sync`で同期する`BatchExamples/`）、`yara_forge`（最新のリリースの取得）の3つに限る。他のツールは規則データを持たないため、`--tool`に与えると`E_INPUT_INVALID`とする。`--all`はこの3つを固定順（`hayabusa`・`eztools`・`yara_forge`）で実行する。

`yara_forge`は付属コマンドを持たないため、本節「YARA Forgeの導入」の手順で最新のリリースを取得する。配置先（`--tools-root`）の引数は持たず、記録されたディレクトリの隣（同じ`yara_forge/`の直下）へ置き、`tools.yara_forge`を新しいディレクトリに書き換える。

- **既に導入済みであることが前提である。** `--tools-config`（既定`config/tools.yaml`）の`tools.hayabusa`（`eztools`では`tools.recmd`、Linuxはさらに`tools.dotnet`）が記録されていない、または記録されたパスにファイルが無い場合は、取得の前に`E_SETUP_TOOL_NOT_INSTALLED`で止まる。メッセージは欠けている`tools.*`キーと、`setup-tools install --tool <name>`で導入できることを示す。`yara_forge`は、`tools.yara_forge`が記録されていない、記録されたディレクトリが無い、または記録が`setup-tools`の配置の形（`…/yara_forge/<8桁の数字>`）でない場合に、同じコードで止まる
- **実行ファイル自身は変えない。** 付属コマンドを使う2つのうち、`hayabusa`は記録された実行ファイルで`<実行ファイル> update-rules`を、`eztools`は記録された`RECmd`で`RECmd --sync`（Linuxは記録された`dotnet`経由。「EZ Toolsの導入」の「RECmdのバッチ同期と.NETの確認」と同じ規則。.NETが見つからない場合は`install`・`update`と同じ`E_SETUP_DOTNET_NOT_FOUND`で止まり、`BatchExamples/`は実行前のままとする）を実行する。どちらも`install`・`update`の中で既に使っている手順の再利用であり、新しい動作を増やさない
- **`hayabusa`と`eztools`は、自己管理ルート（下記「冪等性と安全性」）と同じ考え方で、更新する規則データのディレクトリだけを複製してから上流のコマンドを走らせ、失敗すれば複製で戻す。** `hayabusa`は`rules/`、`eztools`は`BatchExamples/`に限って複製・復元の対象とし、同じ実行ファイルの他の内容やインストールの他の部分には触れない。複製できなかった場合の報告規則は「冪等性と安全性」の自己管理ルートと同じである
- **`config/recmd_batches/`はこのコマンドの対象外である。** リポジトリがgitで管理する固定のバッチファイルであり、上流の`--sync`はRECmd自身が持つ`BatchExamples/`だけを書き換える（5章「リポジトリ所有のRECmdバッチ」、ADR-0130）
- **このコマンドはケースに触れない。** 規則データが変わった後、既存ケースの完了済み結果が古い規則のままであることは、次の`run`・`reanalyze`の差分実行が`rules_digest`の食い違いとして気づき、`W_RULES_DIGEST_STALE`で警告する（7章「`rules_digest`の食い違い」、ADR-0130）。このコマンド自身は結果を作り直さず、`reanalyze --capability`は利用者が別途行う。`yara_forge`の規則は`run`が使わないため、これに当たらない
- `--dry-run`は何も実行せず（GitHubのAPIも呼ばない）、`tools.*`の記録だけを確かめて`steps[]`（`tool`・`action`・`summary`）を返す。記録が欠けていれば、適用時と同じ`E_SETUP_TOOL_NOT_INSTALLED`で止まる
- 固定順に1ツールずつ処理し、最初の失敗で中断する（本節「部分失敗」と同じ規則）。終了コードは`1`とし、該当する`E_SETUP_*`を表示する

標準出力は次のJSONドキュメントとする。`--dry-run`は何も実行しないため、実行結果を要する項目（`status`・`installed_path`・`details`）を持たない別の形になる。

| モード      | 主要フィールド                                                                                                                                     |
| ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--dry-run` | `mode`（`dry-run`） / `action`（`setup-tools-update-rules`） / `setup_config` / `setup_lock` / `volatility3_requirements` / `speakeasy_requirements` / `tools_config` / `steps[]` |
| 実行        | `mode`（`apply`） / `action`（`setup-tools-update-rules`） / `setup_config` / `setup_lock` / `volatility3_requirements` / `speakeasy_requirements` / `tools_config` / `results[]` |

`setup_config`・`setup_lock`・`volatility3_requirements`・`speakeasy_requirements`・`tools_config`は、読み込んだ設定・lock・要件ファイル・`tools.yaml`のパスである（`setup_lock`・`volatility3_requirements`・`speakeasy_requirements`は読まないが、他のサブコマンドと形を揃えるために含める）。

`steps[]`はツールごとに1要素で、`tool`・`action`（`update-rules`）・`summary`（何を実行する予定か。`tools.*`の記録が欠けている場合はそれ自体を述べ、適用時と同じ`E_SETUP_TOOL_NOT_INSTALLED`で止まる）を持つ。実行していないため`rules_commit_after`等の結果は計算できず、`status`・`installed_path`・`details`は持たない。

`results[]`はツールごとに1要素で、`tool`・`action`（`update-rules`）・`status`（成功だけを表す）・`installed_path`（記録された実行ファイルのパス。変わらない。`yara_forge`は下記）・`details`を持つ。`details`は、`hayabusa`では`rules_commit_before=<コミットID>;rules_commit_after=<コミットID>`（`rules/`のgitコミットを`update-rules`実行の前後で読む。読めない場合はその側を省き、警告を標準エラー出力へ書く。`install`・`update`の`rules_commit`と同じ読み方）、`eztools`では空とする（`.NET`が見つからず同期できなければ、`E_SETUP_DOTNET_NOT_FOUND`で止まる）。`yara_forge`では`version_before=<タグ>;version_after=<タグ>`（取得しなかった場合は同じ値）とし、`installed_path`は実行後に記録されているディレクトリである。`artifacts[]`は持たない。取得した版は`details`が示し、取得しない2つのツールと形を揃える。

#### `setup-tools pin`

導入する版を決めてlock（`volatility3`は要件ファイル）へ書くサブコマンド。取得物を実行せず、配置（`--tools-root`）と`config/tools.yaml`には触れない。展開するのは、EZ Toolsの`<Tool>.zip`の署名を検証するための、一時ディレクトリへのstagingだけで、終われば削除する（取得物の一時ディレクトリと同じ）。導入先の実行環境を判定せず、ツールが持つ実行環境すべての取得物を解決する。このため、Linuxの上でWindows用の固定値も作れる。

- 対象は`yara_forge`を除くすべてのツールで、`--tool`と`--all`の扱いは上記の仕様に従う。`pin --tool yara_forge`は`E_INPUT_INVALID`とする。`pin --tool cyberchef`はlockの`cyberchef`の各実行環境のNode.jsの取得物だけを解決する（`setup-tools.yaml`の`cyberchef`の`node_dist_url`・`node_major`で、そのメジャー版のLTSの最新を選び、`SHASUMS256.txt`の値と自ら計算したSHA-256を突き合わせる。5章）。npmのパッケージの固定（`config/cyberchef/package-lock.json`）は`pin`の対象にしない（本節「CyberChefの導入」）
- ツールごとに、`setup-tools.yaml`の取得元から最新版を解決し、本節「実行環境に応じた取得物（`hayabusa`・`evtx_dump`・`pstrings`・`rg`）」・「EZ Toolsの導入」の規則で各実行環境の取得物を選び、取得して、SHA-256を計算する。`eztools`は6つの`<Tool>.zip`と、Linuxのランタイム（`dotnet_releases_url`が示す最新の版）を解決する。ランタイムのtarballは、その版の`runtime.files`から名前が`dotnet-runtime-linux-<x64|arm64>.tar.gz`のものを選ぶ。同じridにapphost packのtarball（`dotnet-apphost-pack-…`）も並ぶため、ridだけでは選ばない。`<Tool>.zip`はSHA-256を計算せず、取得して署名を検証し（「EZ Toolsの導入」の「署名の検証」と同じ規則）、lockへは`url`を書く。署名の無い実行コード（5章「EZ Toolsの署名検証」）はSHA-256を計算し、zip内のパスとともに`unsigned_files`へ書く。署名の無いものが無い`<Tool>.zip`は`unsigned_files`を持たない。`<Tool>.exe`・`<Tool>.dll`自身に署名が無い場合は固定せず、`E_SETUP_SIGNATURE_INVALID`で止まる。ランタイムは従来どおりSHA-256を計算して書く。署名の検証に失敗した`<Tool>.zip`が1つでもあれば`E_SETUP_SIGNATURE_INVALID`で止まり、lockを変えない。取得物は一時ディレクトリへ置き、終われば削除する
- **上流が自身の値を公開している場合は、計算した値と突き合わせる。** GitHubの配布物はその`digest`（SHA-256）と、.NETランタイムはMicrosoftが公開するSHA-512と一致しなければ、`E_SETUP_DIGEST_MISMATCH`で止まる。公開値が無い配布物は突き合わせない。EZ Toolsの`<Tool>.zip`はSHA-256を持たないため突き合わせの対象外で、署名の検証がその役割を担う。突き合わせは取得の破損や差し替えを見つけるためのもので、固定の根拠そのものではない（ADR-0045）
- 選んだ配布物がリリースに無い場合は`E_SETUP_DOWNLOAD_FAILED`とする
- **`volatility3`の`pin`は要件ファイルを書く。** `uv pip compile --universal --generate-hashes --only-binary :all:`で、`setup-tools.yaml`の`pip_package`と`extra_pip_packages`から全依存を1つのファイルへ解決する。続けて、Windows x64・Linux x86_64・Linux aarch64（`x86_64-pc-windows-msvc`・`x86_64-unknown-linux-gnu`・`aarch64-unknown-linux-gnu`）とPython 3.13（`pyproject.toml`の`requires-python`が許す版）の3通りのすべてで、生成した内容を`uv pip sync --dry-run --reinstall --require-hashes --only-binary :all:`で確かめる（`--reinstall`により、確かめる環境に既に入っているパッケージが、対象の環境に無いwheelの代わりにならない）。wheelだけで導入できない組み合わせが1つでもあれば、`E_SETUP_DOWNLOAD_FAILED`で止まりファイルを変えない。`uv`が無ければ、`--all`でも何かを取得する前に`E_SETUP_UV_NOT_FOUND`で止まる（5章「uvの前提」）
- lockと要件ファイルは、それぞれ**1回の置き換え**で更新する。指定した全ツールの解決・取得・突き合わせ・確認が終わってから、lock、続けて要件ファイルを、一時ファイルへ書いてrenameで可視化する。途中で失敗した場合、どちらも1バイトも変わらず、書きかけの一時ファイルも残さない。最初の失敗で中断し、以降のツールは実行しない。lockは指定したツールの欄だけを置き換え、他のツールの欄は読み込んだ内容のまま書き戻す。lockが無ければ新規に作る。lockを書いたあとに要件ファイルの書き込みが失敗した場合は、lockだけが新しいまま残る（どちらも単独で有効な内容である）
- `--check`は、lockも要件ファイルも書かず、新規にも作らずに、書き込んだ場合の差分だけを示す。差分があることは失敗ではなく、終了コードは`0`とする。ただし`eztools`の署名の検証は`--check`でも行い、失敗すれば`E_SETUP_SIGNATURE_INVALID`で終了コード`1`とする。差分ではなく失敗であり、ベンダーが署名者やルートを変えたことを、利用者に届く前に開発側が知る手段である（14章「EZ Toolsの信頼ルートの更新手順」）

標準出力は次のJSONドキュメントとする。

| フィールド    | 内容                                                                                                                                                                                                               |
| ------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `mode`        | `apply`または`check`                                                                                                                                                                                               |
| `action`      | `setup-tools-pin`                                                                                                                                                                                                  |
| `setup_config` / `setup_lock` / `volatility3_requirements` / `speakeasy_requirements` | 読み込んだ設定・lock・要件ファイルのパス                                                                                                                                                                         |
| `changed`     | 差分が1つでもあれば`true`                                                                                                                                                                                          |
| `written`     | lockか要件ファイルを書いたとき`true`。`--check`と、差分が無い場合は`false`                                                                                                                                         |
| `results[]`   | ツール・取得物ごとに1要素。`tool`・`artifact`（lockのキー）・`status`（`added` / `updated` / `unchanged` / `removed`）・`from`（旧値。`added`では`null`）・`to`（`version`・`url`・`sha256`。`version`はlockが持つ場合のみ、`sha256`は`<Tool>.zip`では持たない。`<Tool>.zip`はlockが持つ場合の`unsigned_files`も示す。`removed`では`null`）。`<Tool>.zip`は加えて`signature`（`signer`・`files`・`timestamped`・`signed_at`。形は上記`artifacts[]`と同じ）を持つ |

`from`は旧値の`version`と`sha256`を示し、旧版から新版への移り変わりが出力で読める。`version`を持たない取得物は`sha256`の変化が移り変わりを示す。`<Tool>.zip`はlockの内容（`url`と`unsigned_files`）が変わらなければ`unchanged`で、`signature`の`signed_at`が、ベンダーが差し替えたことを示す。`volatility3`は要件ファイルのパッケージごとに1要素とし、`artifact`にパッケージ名を、`from`・`to`に`version`と`hashes`（`--hash`の数）を示す。依存が増減すれば`added`・`removed`になる。

### `run`実行時の前提

- 必要な`tools.*`の判定規約は5章「run時のtools必須条件」を正本とする
- Runnerを持たない`file_collection`・`windows_dpapi_dir`（3.1節）は判定の母数に含めない。これらだけのケースへの`run`は`E_NO_SUPPORTED_ARTIFACT`で失敗するが、設定不備ではなく、前者は証拠参照、後者は同じホストの`browser_dir`と併用する補助入力であることを示す（6章）
- Runnerは、外部ツールの上書き可否差異を吸収するため、対応する`raw/`出力ファイルを実行前に事前削除してから再生成する
- `run`・`reanalyze`は実行対象のアーティファクトを全体として検証する（3.3節）。ディレクトリ型で記録値と一致したものは、その走査からファイル単位の整合性表を書く（書き込み失敗は結果を変えない）。表のない既存ケースでも、解析対象になるアーティファクトはこの検証で表を持つ（Runnerが割り当てられない参照専用の`file_collection`は対象外で、12章に残す）
- `run`・`reanalyze`は、タスクを投入する前にスコープ内のホストのホスト共通の値（`<host_id>/_host_values.json`）を作り直す（7章「ホスト共通の値の構築」）。`--artifact-id`で絞った場合も、そのホストのレジストリのアーティファクトをすべて読み、上記の検証の対象に含める
- `run`・`reanalyze`は任意の`--secrets <path>`を受ける。ブラウザ復号の秘密を持つケース外のJSONであり、`case.yaml`・ケースの結果・操作ログへ内容もパスも書かない。指定した実行では復号対象のブラウザタスクを完了済みでも再実行する（7章「ブラウザ復号素材の構築」、ADR-0120）
- `run`の成功応答は`operations_log.sqlite`追記成功を待たない。ログ追記失敗は`warnings`として状態へ集約し、再送可能な`operation_id`を保持する

### ブラウザ復号の秘密ファイル

`--secrets`はUTF-8のJSON objectで、次の版1だけを受ける。追加のキーは`E_SECRETS_FILE_INVALID`とし、秘密の取り違えを黙って無視しない。

```json
{
  "version": 1,
  "hosts": {
    "WS01": {
      "windows_users": {
        "alice": {"password": "account password"},
        "bob": {"password_sha1": "40 hexadecimal digits"},
        "carol": {"password_nt_hash": "32 hexadecimal digits"},
        "dave": {"dpapi_master_keys": {"master key GUID": "128 or 40 hexadecimal digits"}}
      },
      "windows_system": {
        "dpapi_master_keys": {"master key GUID": "128 or 40 hexadecimal digits"}
      },
      "chromium_browsers": {
        "alice/AppData/Local/Google/Chrome/User Data": {"v10_key": "64 hexadecimal digits", "v20_key": "64 hexadecimal digits"}
      },
      "firefox_profiles": {
        "alice/AppData/Roaming/Mozilla/Firefox/Profiles/abcd.default-release": {"primary_password": ""},
        "alice/AppData/Roaming/Mozilla/Firefox/Profiles/efgh.default": {"nss_key": "48 or 64 hexadecimal digits"}
      }
    }
  }
}
```

- `hosts`のキーはケースの`host_id`、`windows_users`のキーは`browser_dir`・`windows_dpapi_dir`の先頭にある抽出時のユーザー名、`chromium_browsers`のキーは`browser_dir`からChromiumのブラウザの根（`Local State`を持つディレクトリ）までの、`firefox_profiles`のキーは`browser_dir`からプロファイルのディレクトリまでの、相対パス（`/`区切り）である
- Windowsの1ユーザーは、`password`（文字列）・`password_sha1`（UTF-16LEのパスワードのSHA-1、40桁の16進）・`password_nt_hash`（UTF-16LEのパスワードのMD4、すなわちNTハッシュ。32桁の16進）のうち高々1つと、任意の`dpapi_master_keys`を持ち、全体で少なくとも1つ（パスワードの秘密か、空でない`dpapi_master_keys`）を持つ。マスターキーだけを持つユーザーも有効である
- `dpapi_master_keys`は、DPAPIのマスターキーのGUIDから鍵への対応である。鍵は、復号したマスターキー（64バイト、128桁の16進）か、そのSHA-1（20バイト、40桁の16進）で書く（DPAPIのブロブはマスターキーのSHA-1で開くため、どちらでも開く。ADR-0128）。GUIDは`{}`の有無・大文字小文字を問わず、小文字で`{}`を除いた形に直す。正規化して同じGUIDが2つあれば不正である。Windowsのユーザーごとの`windows_users.<name>.dpapi_master_keys`と、ホストに1つのSYSTEMの`windows_system.dpapi_master_keys`がある
- `chromium_browsers.<根>`は、`v10_key`（`Local State`の`os_crypt.encrypted_key`を開いて得る、`v10`の値のAES鍵。32バイト、64桁の16進）・`v20_key`（`os_crypt.app_bound_encrypted_key`を開いて得る、`v20`の値のAES鍵。同じ形）の少なくとも1つを持つ。Firefoxは`primary_password`（文字列。空文字も有効）か`nss_key`（`key4.db`を開いて得るNSSの鍵。24または32バイト、48または64桁の16進。値で確かめる。7章）のちょうど1つを持つ。CNG KSP鍵・DPAPIのバックアップ鍵を与える欄は持たない
- JSONとして読めない、同じキーを2つ持つオブジェクトがある、版が違う、型・必須キー・相互排他・16進・長さ・GUIDの形（`{}`は対で付けるか両方付けない）と重複・ケースのhostとの対応が不正、または解決したパスがケースディレクトリの中（リンク経由を含む）なら`E_SECRETS_FILE_INVALID`で、開けない・読み切れないなら`E_SECRETS_FILE_UNREADABLE`で、タスクを始めずにrunを失敗させる。メッセージはパスと不正なフィールドのJSON Pointerまでとし、値を含めない
- 相対パスはコマンドを起動した作業ディレクトリから解決し、workerには絶対パスを渡す。MCPの`secrets_path`はMCPサーバのファイルシステムのパスであり、同じ規則で`--secrets`へ渡す。パスはworkerのコマンドラインには現れるが、受理・開始・完了の操作ログには記録しない
- `windows_users.<name>.dpapi_master_keys`・`windows_system.dpapi_master_keys`の値は、調査者が証拠のメモリイメージ（`memory_dir`）から`scripts/lsass_master_keys/`の手順（手で一度だけ動かす。`run`・`reanalyze`・MCPのどの機能も使わない）で取り出し、秘密ファイルへ書く（ADR-0129）。この手順の対象や限界は12章「メモリイメージからのDPAPIマスターキーの取り出し」による
- メモリイメージとディスクイメージ（ケースの`windows_dpapi_dir`・`browser_dir`の元）が同じホスト（`host_id`）であることは、同じ時点で取得されたことを意味しない。別々に取得すれば、取り出したマスターキーがそのブラウザの値を開かない、または既に失効していることがあり、これは技術的に検出できない。両方を近い時点で取得したことは調査者が別途確かめる（ADR-0129）

### 容量不足の表示

どのサブコマンドも、容量不足（14.2節「容量不足の判定」）で失敗した場合はトレースバックを出さず、標準エラー出力に`ERROR: E_DISK_FULL: <元のメッセージ>`と、空きを作って同じコマンドを再実行するよう促す1行を出し、終了コード`1`で終える（ADR-0089）。`run`には、完了済みのタスクを飛ばして続きから実行されることを添える。最上位のハンドラが`OSError`・`sqlite3.Error`も受け、容量不足のものをこの形にする。容量不足でない`OSError`の扱いは変えない。ケースを対象とするサブコマンドが`sqlite3.Error`（例外の連鎖の中を含む）で失敗し、例外が容量不足を示さないときは、ケースのディレクトリの空きで判定する（14.2節「容量不足の判定」、ADR-0091）。

`case.yaml`の書き込みが失敗した場合、元の`case.yaml`は変わらず、一時ファイルも残らない。

### `replace-artifact`仕様

既存アーティファクトを新しい入力へ差し替え、旧解析結果を削除し、`status.json`から当該`artifact_id`のエントリを削除する（4.4節）。

- `--host-id`・`--artifact-id`・`--path`を必須とする。`--artifact-id`単独では対象を特定しない（`host_id`との組み合わせで一意。4.6節）
- `--type`は受け付けない。既存`case.yaml`定義の`type`をそのまま維持する
- 新しい入力のパスが既存`artifact_id`の登録済み`type`が要求する構造（ファイル/ディレクトリの別）と一致しない場合はエラーで拒否する。内容に基づく厳密なtype判定は保証しない（type変更は差し替えの対象外。4.4節）
- `--dry-run`単独指定時は実データを変更せず、プレビューを返して終了する
- `--dry-run`なしで実行する場合は`--confirm`を必須とする（誤操作防止）
- 対象`case_id`が`run.lock`保持中の場合は`E_STATE_CONFLICT_RUNNING`で拒否し、先に`cancel`で停止してから再試行させる（7章）

#### `--dry-run`出力要素

11.2節「dry-runレスポンス要素」に準拠し、少なくとも以下を含める。

- `mode`: 常に`"dry-run"` / `action`: 常に`"replace-artifact"`
- `case_id` / `host_id` / `artifact_id`
- `current`: 現行登録情報（`path`, `sha256`, `registered_at`, `type`）
- `incoming`: 新規入力情報（`path`, `sha256`）
- `impact`: 削除対象となる旧解析結果（`raw/`・`normalized.sqlite`・`_meta.json`）の有無。`irreproducible_artifact_ids`には、再現不能化する派生アーティファクトの一覧を下流の連鎖の先まで含める（対象の型を問わない。無ければ空。4.8節）。対象が派生アーティファクトの場合は`would_drop_extract_entry_count`を含める（15.9節）
- `requires_confirm`: 常に`true`

### `extract`仕様

`disk_image`と`collection_dir`を派生アーティファクトへ展開する。仕様の正本は15章（収集フォルダーは15.13節）とし、本節ではCLI契約のみを定義する。

- `--host-id`・`--artifact-id`を必須とする。`--artifact-id`は`disk_image`型か`collection_dir`型を指す必要があり、他の型はエラーで拒否する
- `--partition`は`partition_key`（例: `p2`、`p2-vss3`）を指定する。省略時は`extract.partition_selection`（既定`all`）に従う
- `--snapshots`はVSS/LVMスナップショットを抽出対象に含める。省略時は`extract.snapshots`（既定`false`）に従う
- `--profile`は適用する抽出プロファイル名を明示する。省略時は各ボリュームの`detect.require_paths`による自動選択とする
- `--force`指定時は冪等性判定（15.10節）をスキップして再抽出する。省略時、抽出元sha256・プロファイルsha256・ボリューム選択がすべて既存の`extract_manifest.json`と一致し`materialized=true`であればno-opとする
- `--force`は既存の`extracted/`を上書き再生成し、自動生成された`metadata.user_map`への手動補正も失われるため`--confirm`を必須とする（`--dry-run`併用時は不要）。`--force`なしのextractは既存データを破壊しないため`--confirm`を要求しない
- 対象`case_id`が`run.lock`保持中の場合は`E_STATE_CONFLICT_RUNNING`で拒否する（7章）
- `extract`は解析を開始しない（4.3節の`add-artifact`と同じ扱い）
- 抽出元が3.3節の`W_VERIFY_REUSE_BLOCKED_BY_LINK`に当たるときは、標準エラーに1行出し、終了記録の`details.warnings`と`--dry-run`の`warnings[]`に含める
- `--dry-run`と`--background`は併用不可とする。dry-runは標準出力のJSONを呼び出し元が直接受け取る操作であり、バックグラウンドログへ出力するとプレビューとして機能しないためである

#### アドホック抽出（`--path`）

抽出プロファイルの対象外にあるファイルを個別に取り出すモード。MCPの証拠ファイル参照は**materialize済みのファイルのみ**を対象とするため（`docs/mcp/06-evidence-access.md`）、イメージ内にあるがプロファイルが拾っていないファイルへ到達する唯一の手段となる。

- `--path`はボリュームルートからの絶対パス（glob可、区切りは`/`）を複数回指定できる
- `--path`は記録済みのアドホック集合へ**追加**する。1回で複数の`--path`を並べても、複数回の実行に分けても結果は同じであり、`volumes[].adhoc_patterns[]`はその和集合になる。既存の抽出物を壊さないため`--confirm`を要求しない（15.4節）
- 記録を撤回する場合は`--drop-adhoc`（全撤回）または`--drop-path`（指定パターンのみ）を用いる（次項）
- `--path`指定時は`detect.require_paths`によるプロファイル選択を行わず、指定パスのみを抽出する。`--profile`との併用はエラーで拒否する
- `--as-artifact-type`は生成する派生アーティファクトの型を指定する。省略時は`file_collection`（3.1節）。Runnerが解析可能な型（`evtx_dir`等）を明示指定すればそのまま`run`の対象にできる
- `--as-artifact-type`に指定できるのは、extractステージが複写で生成できる型に限る。`disk_image`・`memory_dir`・`bodyfile`は`E_INPUT_UNSUPPORTED_TYPE`で拒否する。`disk_image`は未抽出イメージとして誤検出され`run`が抽出を促し続ける、`bodyfile`は複写ではなく生成型ターゲット（15.2節）、`memory_dir`はディスクイメージの複写では成立しない、という理由による
- 出力先はプロファイル由来の抽出物と同じ`extracted/<disk_artifact_id>/<partition_key>/<artifact_type>/`とし、`extract_manifest.json`の`derived_artifacts[].files[].origin`で`profile`と`adhoc`を区別する（15.6節）。`--as-artifact-type`がプロファイル由来の型と一致する場合、両者は同一の派生アーティファクト1件へ統合される
- `--force`によるプロファイル再抽出はプロファイル由来のターゲットのみを再生成し、アドホック抽出物は削除しない
- 冪等性判定は「抽出元イメージのsha256 + ボリューム選択」に加え、指定した`--path`集合が対象ボリュームの`adhoc_patterns[]`に**含まれる**ことで行う（15.10節）。追加操作であるため、記録済みのパスだけを再指定した実行はno-opとなる
- 1件も一致しなかった場合は`W_EXTRACT_TARGET_MISSING`を記録し、派生アーティファクトを登録しない

#### アドホック記録の撤回（`--drop-adhoc` / `--drop-path`）

アドホック抽出の記録・実体・派生アーティファクト定義を撤回するモード。仕様の正本は15.9節「抽出記録の撤回」とする。

- `--drop-adhoc`は記録済みパターンをすべて撤回する。`--drop-path <glob>`は指定したパターンのみを撤回し、残りは有効なまま保つ。両者は排他とする
- `--drop-path`の値は`adhoc_patterns[]`のいずれかと完全一致しなければならない。一致しない場合は`E_INPUT_NOT_FOUND`で拒否する。撤回対象はパターンであってファイルではない（15.9節）
- いずれも`--profile`との併用はエラーで拒否する。`--path`とは併用でき、「撤回してから抽出する」意味になる。`--drop-adhoc --path`は記録集合の置き換え、`--drop-path --path`は撤回と追加の同時実行にあたる
- `origin=adhoc`のファイル記録と実体を削除する。`origin=profile`の記録には触れない
- `origin=adhoc`のファイルのみで構成されていた派生アーティファクトは、マニフェストのエントリと`case.yaml`定義ごと削除する
- 撤回範囲は`--partition`に従う。スコープ外のボリュームの記録はそのまま持ち越す
- 実体を削除するため`--dry-run`なしで実行する場合は`--confirm`を必須とする。撤回はすべてこの2フラグに集約されるため、`--confirm`のない`extract`が既存の抽出物を壊すことはない
- `--drop-adhoc`単独は`--partition`スコープ内に`origin=adhoc`の記録が存在しない場合をno-opとする。`--drop-adhoc --path`は指定パス集合が`adhoc_patterns[]`と完全一致する場合をno-opとする。`--drop-path`はno-opとしない（15.10節）

#### 記録済みパターンの一覧（`--list-adhoc`）

`--drop-path`は記録済みパターンとの完全一致を要求するため、その値を知る手段を同じコマンドに置く。

- 抽出を行わず、`volumes[].adhoc_patterns[]`を`<partition_key>`＋TAB＋パターンの1行1件で標準出力へ書いて終了する。`add-artifact --type list`と同じく、動作コマンドに一覧モードを持たせる形とする
- `--partition`で対象ボリュームを絞れる。他のオプション（`--profile` / `--path` / 撤回系 / `--as-artifact-type` / `--force` / `--dry-run` / `--background`）との併用は`E_INPUT_INVALID_ARGUMENT`で拒否する
- **イメージを開かない**。マニフェストだけを読むため、大容量イメージやFDE解除を要するケースでも安価に引ける
- 読み取り専用であり`case_run_lock`を取得しない。実行中の`extract`を待たずに引けること、および何も変更しないことによる
- `extract_manifest.json`が無い場合は「抽出記録なし」を、記録があってパターンが空の場合は「パターンなし」を表示し、いずれも終了コード`0`とする

#### FDE鍵オプション

暗号化ボリュームの解除鍵は`case.yaml`へ保存せず、**コマンドライン引数での平文指定も提供しない**（15.8節）。

| オプション          | 説明                                                                           |
| ------------------- | ------------------------------------------------------------------------------ |
| `--ask-key`         | 対話プロンプトで入力する（`getpass`、エコーバックなし）。TTYがあれば既定で有効 |
| `--key-file <path>` | BitLockerリカバリキー・BEK、LUKSキーファイル等を読み込む                       |
| （環境変数）        | `ATOAMI_FDE_KEY` / `ATOAMI_FDE_KEY_<PARTITION_KEY>`。自動化用途                        |

`operations_log.sqlite`へ記録する`details`はallowlist方式とし、鍵関連の値が構造的に到達しないようにする。ログには鍵の由来（`prompt` / `key_file` / `env`）と解除成否のみを記録する。

#### `extract`の`--dry-run`出力要素

11.2節「dry-runレスポンス要素」に準拠し、少なくとも以下を含める。

- `mode`: 常に`"dry-run"` / `action`: 常に`"extract"`
- `case_id` / `host_id` / `artifact_id`
- `integrity_status` / `integrity_verified_at`: 抽出元イメージの検証の出どころ。プレビューは抽出元イメージのsha256を再計算せず（存在だけを確かめる。ADR-0247）、表も書かない。プレビュー自身のリーダーが開いたファイルの集合が、記録のファイルと過不足なく一致し（検証のあとに足されたセグメントがあれば一致しない）、そのすべてのファイルに、24時間以内で属性が変わっていない検証の記録があれば`"reused"`（本実行も読まずに済む。`integrity_verified_at`は使う検証のうち最も古い時刻、UTC）、そうでなければ`"not_verified"`（`integrity_verified_at`は`null`）。本実行が検証する（3.3節「検証結果の再利用」、ADR-0249）
- `volumes[]`: 検出したボリューム（`partition_key`, `fs_type`, `label`, `mount_hint`, `snapshot`, `encrypted`, `unlocked`, 適用予定プロファイル名, `adhoc_patterns[]`）。`adhoc_patterns[]`は**現在記録されている**アドホック集合であり、本実行が抽出する集合ではない。`--drop-path`に渡せる値をプレビュー段階で確認できるようにするためである（15.9節）
- `impact`: 生成予定の派生アーティファクト一覧（`would_create_count`、各`artifact_id`（採番予定値）・`type`・推定ファイル数）。`unallocated_strings`の項目には、未使用のクラスタのバイト数`unallocated_bytes`（区間の後ろを続けて読む分は含まない）を併せて含める（15.4節「未確保領域の文字列」）。アドホック抽出では指定globに一致したボリューム内パス一覧`matched_paths[]`を併せて含める。撤回系フラグでは撤回対象を`would_drop_file_count`と、定義ごと消える派生アーティファクトの`would_drop_artifact_ids[]`として含める。`--drop-path`は撤回後に残りのパターンを再抽出するため、これらは差し引きの純減を示す。`artifact_id`は実抽出と同じ規則で決定する。すなわち同一の`(source_artifact_id, partition_key, type)`に既存の派生アーティファクトがあればその`artifact_id`を再利用し、無い場合のみ13章の規則で新規採番する。プレビュー値と実抽出の採番結果が食い違うと、dry-run出力を前提に組んだ自動化が存在しない`artifact_id`を対象にしてしまう
- `path_length`: 生成予定パスの最大長・超過有無・`LongPathsEnabled`の状態（Windowsのみ。15.5節）
- `warnings[]`: `W_EXTRACT_NO_MATCHING_PROFILE`・`W_EXTRACT_SNAPSHOTS_UNAVAILABLE`・`W_EXTRACT_LONG_PATH`等
- `requires_confirm`: `--force`・`--drop-adhoc`・`--drop-path`のいずれかの併用時は`true`、それ以外は`false`

`--dry-run`では生成予定パスが`MAX_PATH`を超え、かつ`LongPathsEnabled`が無効でも`E_EXTRACT_PATH_TOO_LONG`を送出しない。`path_length.exceeds_max_path=true`と警告を返して終了し、実抽出時にのみ拒否する。書き込み前にケース配置を修正するためのプレビューだからである。

### `prune-extracted`仕様

- `--host-id`を必須とし、`--artifact-id`省略時は当該ホストの全`disk_image`由来の`extracted/`実体を対象とする
- `--dry-run`なしで実行する場合は`--confirm`を必須とする
- 削除するのは`extracted/`配下の実体のみとし、`extract_manifest.json`・`case.yaml`の派生アーティファクト定義・整合性表（3.3節）・`normalized.sqlite`等の解析結果には触れない
- 削除後、`extract_manifest.json`の`materialized`を`false`に更新する
- `--dry-run`出力の`impact`には削除対象の合計バイト数と派生アーティファクト数を含める

### `verify-artifact`仕様

- 3.3節の`W_VERIFY_REUSE_BLOCKED_BY_LINK`に当たるアーティファクトの要素は、`warnings[]`にその1件を持つ（標準出力と`details.results[]`の両方。`status`と終了コードは変えない。`get_operation_status`は行を返さないので、MCPには出ない）
- 対象はケースの全ホストの全アーティファクト。`--host-id`で1ホスト、`--host-id`と`--artifact-id`で1つに絞る。`--artifact-id`だけは`E_INPUT_INVALID_ARGUMENT`。見つからないホスト・アーティファクトは`E_INPUT_NOT_FOUND`
- 各アーティファクトを3.3節の検証で**再利用なしに**読む（`disk_image`はリーダーが開く全ファイル。ディレクトリ型は全ファイル）。`prune-extracted`済みで実体の無い派生アーティファクトは`not_materialized`として報告し、失敗にしない
- 標準出力は`{case_id, results[]}`のJSON。各要素は`{host_id, artifact_id, type, status}`で、`status`は`verified_now`（`integrity_verified_at`つき。UTC）・`not_materialized`・`failed`（`error_code`・`message`つき）。`disk_image`は、リーダーが今開くファイルが登録・記録されたものと違えば（足されたセグメントなど）`failed`（`E_INPUT_HASH_MISMATCH`）にする。ケース定義は、登録された入力がディスクに無くても読み込み、無いものはその成果物の`failed`（`E_INPUT_NOT_FOUND`）の行にする（他の成果物と`--host-id`・`--artifact-id`の対象は止めない）。成功したアーティファクトは、再利用の記録（3.3節の`verified`）を書き直す。1つが失敗しても残りは続け、最後にまとめて報告する
- 終了コードは、`failed`が1つでもあれば1、それ以外は0。操作ログに`case_verify`を1件残す（`details.results[]`に同じ要素。失敗があれば`result_status: failed`と最初の失敗の`error_code`。`message`は読めた件数・失敗の件数・実体の無い件数を別々に数える）
- ケース実行ロックを取る。他の操作がロックを持っている間は拒否する（実行中の抽出が書いている派生アーティファクトを、不一致と誤って報告しないため）
- `--background`で別プロセスのワーカーに渡せる（`run`・`extract`と同じ受理・ロックの引き継ぎ）。MCPの`start_verification`はこの形で起動する。操作ログには、ロックを取った後の`case_verify_start`と、終わりの`case_verify`を残す。`case_verify`の`details`は`results[]`と、対象のすべてを読んで一致したとき（失敗も実体の無い行も無いとき）だけ`integrity_status`・`integrity_verified_at`（最も古い時刻）を持つ。`message`は件数と、最初の失敗のアーティファクトと理由を含む。定義を読めないなどアーティファクトに入る前の失敗も、`case_verify`を`failed`で残してから終わる。実行中の検証は`cancel`・`cancel_analysis`の対象にしない`get_operation_status`は、`operation`を`verify-artifact`として、この2項目を返す

### `disk_image`・`memory_dir`削除・差し替え時の`impact`

`delete-artifact` / `replace-artifact`の対象が`disk_image`・`memory_dir`である場合、`--dry-run`出力の`impact`に、当該アーティファクトに依存する派生アーティファクト（`metadata.derived_from.artifact_id`をたどって到達するもの。4.8節）の一覧を含める。これらは操作後に再生成不能となるため、利用者が不可逆性を認識できるようにする（4.8節）。

対象が**派生アーティファクト**である場合は、削除する`extract_manifest.json`エントリの件数を`would_drop_extract_entry_count`として含める（15.9節）。抽出記録が消えることは`case.yaml`定義の削除からは読み取れないため、dry-runで明示する。
`derived_files`は抽出記録を持たないため、この件数を含めない。

### CLIとAPIのケース投入挙動（共通仕様）

CLIとAPIはケース投入時の意味を揃える。CLIは`create-case`が定義生成のみで`run`が解析開始、APIは`POST /case`が定義生成のみで`POST /case/{case_id}/run`が解析開始とする。canonical `case.yaml`の正本規約（単一真実源、再検証、定義ハッシュ、`schema_version`互換判定）は3.3節を正本とし、CLI・API・Watcherで同一挙動を適用する。

- `add-host`では`--os`を必須とし、`windows`または`linux`のみ受理する
- `add-artifact`・`replace-artifact`は、登録する入力が3.3節の`W_VERIFY_REUSE_BLOCKED_BY_LINK`に当たるとき、登録したうえで標準エラーに1行出す（`replace-artifact --dry-run`は`warnings[]`に含める）
- `add-artifact`は既存ホストに対してのみ受け付ける。未登録`host_id`はエラーとし、先に`add-host`を実行する
- `add-artifact --type list`は一覧表示専用モードとして扱い、`--case-id`・`--host-id`・`--path`は不要とする。一覧の正はArtifactType enumとし、`config/config.yaml`の`capabilities`設定値は参照しない
- `add-artifact`で`--artifact-id`未指定時はCase Managerがhost_id内のtype別連番で自動採番する（13章）
- 削除系の安全策（`dry-run`/`confirm`/実行中リソース停止要件）は4.4〜4.6節を正本とし、本章はCLI引数・HTTP契約の定義に限定する

複数件の一括追加・削除はCLIオプションの繰り返し指定ではなく、構造化したバッチ定義YAMLを`--file`で読み込む。`add-host-batch`と`add-artifact-batch`は`case.request.yaml`を流用せず、操作スコープ別の独立した専用フォーマットを使用する（ホスト用ファイルにアーティファクト定義は含めない）。CLI引数の`--case-id`を唯一のケース識別子として扱い、バッチYAMLには`case_id`・`name`・`description`等のケースメタ情報を含めない。

```yaml
# add-host-batch
schema_version: "1.0"
items:
  - host_id: DC01
    os: windows
    hostname: dc01.corp.local
  - host_id: FS01
    os: linux
    hostname: fs01
```

```yaml
# add-artifact-batch
schema_version: "1.0"
items:
  - host_id: DC01
    type: evtx_dir
    path: D:/evidence/DC01/evtx
    artifact_id: evtx-001
    metadata:
      source: collected-by-ir-team
  - host_id: DC01
    type: registry_hive
    path: D:/evidence/DC01/SYSTEM
    artifact_id: reg-001
    metadata:
      hive_name: SYSTEM
```

## 11.2 FastAPI

- `POST /case`: ケース定義リクエスト（`case.request.yaml`相当）を受理し、検証後にcanonical case.yamlを生成する（投入のみ）。既存`case_id`が存在する場合は、定義ハッシュが一致するときのみ`200 OK`で冪等な成功を返し、一致しないときは`409 Conflict`（`E_CASE_ALREADY_EXISTS`）で拒否する。いずれの場合も既存の`case.yaml`は書き換えない（4.1節）
- `POST /case/{case_id}/run`: 既存ケースの解析を開始する。既定は差分実行、`force=true`で強制再解析
- `DELETE /case/{case_id}`: ケースを削除する。`case.yaml`・`status.json`・全ホスト配下の解析結果を含むケースディレクトリ一式を削除する
- `GET /case/{case_id}/status`: 処理進捗を返す
- `POST /case/{case_id}/cancel`: 実行中ジョブをキャンセルする
- `POST /case/{case_id}/hosts`: ホストを追加する
- `DELETE /case/{case_id}/hosts/{host_id}`: ホスト定義と配下の解析結果・ステータスを削除する
- `POST /case/{case_id}/artifacts`: 既存ホストにアーティファクトを追加して`case.yaml`に登録する。解析は`run`で行う
- `DELETE /case/{case_id}/hosts/{host_id}/artifacts/{artifact_id}`: アーティファクトと解析結果を削除する
- `PUT /case/{case_id}/hosts/{host_id}/artifacts/{artifact_id}`: アーティファクトを差し替える（重複チェックの例外）。`dry_run=true`はプレビューのみを返し実データを変更しない。`dry_run`未指定時は`confirm=true`を必須とし、`confirm=false|未指定`は`400 Bad Request`で拒否する
- `POST /case/{case_id}/hosts:batch` / `POST /case/{case_id}/artifacts:batch`: 複数ホスト／アーティファクトを一括追加する
- `POST /case/{case_id}/hosts:batch-delete` / `POST /case/{case_id}/artifacts:batch-delete`: 一括削除する。`items[]`はそれぞれ`host_id`、`host_id`+`artifact_id`を要素とする
- `POST /case/{case_id}/reanalyze`: 完了済みを含む全タスクを強制再解析する。任意の`capabilities[]`でCapability名に絞る（名前はMCPの`start_analysis`の`capabilities`に合わせる。CLIの`--capability`と同じ規則）
- `POST /case/{case_id}/hosts/{host_id}/artifacts/{artifact_id}/extract`: 登録済み`disk_image`から派生アーティファクトを抽出する。ボディに任意で`partition`・`vss`・`profile`・`force`・`paths[]`・`as_artifact_type`・`drop_adhoc`・`drop_paths[]`を含める。`paths[]`指定時はアドホック抽出として扱い、`profile`との併用は`400 Bad Request`で拒否する。`drop_adhoc: true`と`drop_paths[]`はアドホック記録の撤回として扱い（15.9節）、互いの併用および`profile`との併用は`400 Bad Request`で拒否する。`paths[]`とは併用できる。`force`・`drop_adhoc`・`drop_paths[]`は`dry_run`未指定時に`confirm=true`を必須とする。解析は`run`で行う
- `GET /case/{case_id}/hosts/{host_id}/artifacts/{artifact_id}/extract`: 記録済みの抽出状態を返す。`materialized`・`profiles[]`、および`volumes[]`ごとの`partition_key`・`profile_name`・`adhoc_patterns[]`・`derived_artifacts[].artifact_id`を含める。CLIの`--list-adhoc`に対応する読み取り経路であり、イメージを開かず`extract_manifest.json`のみを読む。`files[]`は返さない（12章「`extract_manifest.json`の肥大と部分読み出し不可」）。抽出記録が無い場合は`404 Not Found`とする
- `POST /case/{case_id}/hosts/{host_id}/artifacts/{artifact_id}/extract:prune`: `extracted/`配下の実体のみを削除する。`dry_run`未指定時は`confirm=true`を必須とする

更新系リクエストのボディには共通して`schema_version`を含める。バッチ系は`items[]`に単一操作のボディと同じ要素を並べる。

`extract`系エンドポイントのFDE鍵はリクエストボディで受け付けない。API経由の解除鍵入力は`ATOAMI_FDE_KEY` / `ATOAMI_FDE_KEY_<PARTITION_KEY>`環境変数、またはサーバー側に配置したキーファイルへの参照（`key_file`パス）に限定し、鍵素材そのものをHTTPボディへ載せる経路は提供しない（15.8節）。

### HTTPステータスとエラーコード規約

APIクライアント間の解釈差分を防ぐため、11.2節の全エンドポイントで以下を共通適用する。

| HTTP                        | 用途                                                                          | 代表`error_code`                                     |
| --------------------------- | ----------------------------------------------------------------------------- | ---------------------------------------------------- |
| `200 OK`                    | 参照・同期完了した更新系の成功                                                | なし                                                 |
| `202 Accepted`              | 非同期処理を受理（run/reanalyze/cancel/削除で非同期実行する場合）             | なし                                                 |
| `400 Bad Request`           | パラメータ不正・形式不正                                                      | `E_INPUT_SCHEMA_VERSION_INVALID` 等                  |
| `404 Not Found`             | `case_id`/`host_id`/`artifact_id`が存在しない                                 | `E_INPUT_NOT_FOUND`                                  |
| `409 Conflict`              | `run.lock`保持中のケースへの状態変更、既存`case_id`の再作成等、状態競合で拒否 | `E_STATE_CONFLICT_RUNNING` / `E_CASE_ALREADY_EXISTS` |
| `422 Unprocessable Entity`  | 入力整合性違反（hash不一致、重複、型は正しいが業務規約違反）                  | `E_INPUT_HASH_MISMATCH` 等                           |
| `500 Internal Server Error` | 想定外障害                                                                    | `E_INTERNAL`                                         |

ケース管理操作が返す個別コードとHTTPステータスの対応は4.9節を正本とする。

失敗レスポンスは最低限`error_code`・`message`・`case_id`（特定可能な場合）を返す。

### `operation_id`相関規約

更新系エンドポイントは`operation_id`を採番し、`operations_log.sqlite`へ同じ値を記録する。これによりAPIレスポンスとケース単位ログを同一IDで追跡できる。

- 同期成功（`200`）・非同期受理（`202`）時: レスポンス本文に`operation_id`を含める
- 失敗時（`4xx`/`5xx`）: 返却可能な場合は`operation_id`を含める
- `operations_log.sqlite`への追記失敗はレスポンス失敗理由にはせず、`GET /case/{case_id}/status`で参照できる`warnings`に反映する

### `force`クエリパラメータの適用境界

`force=true`を受け付けるのは`POST /case/{case_id}/run`（完了済みを含め再投入）と`POST /case/{case_id}/reanalyze`（全タスク強制再解析）に限定する。それ以外のエンドポイントで指定された場合は`400 Bad Request`で拒否する。

### DELETEメソッド運用規約

DELETE採用エンドポイント（`/case`、`/hosts/{host_id}`、`/artifacts/{artifact_id}`）は次の規約で統一する。`PUT /case/{case_id}/hosts/{host_id}/artifacts/{artifact_id}`（差し替え）にも同一の`dry_run`/`confirm`規約を適用する（4.4節）。

| `dry_run` / `confirm`           | 挙動                                                                          |
| ------------------------------- | ----------------------------------------------------------------------------- |
| `dry_run=true`（`confirm`不問） | 実データは更新せず、削除対象プレビューを`200 OK`で返す                        |
| `confirm=true`                  | 同期削除完了時は`200 OK`。非同期削除の実装では`202 Accepted` + `operation_id` |
| `dry_run`なし・`confirm`なし    | 誤削除防止のため`400 Bad Request`で拒否する                                   |

DELETEの冪等性は次で固定する。

- 初回削除が成功した同一対象への再DELETEは`404 Not Found`を返す
- ただし`dry_run=true`では`404`時も対象未存在を明示するレスポンス本文を返し、クライアントが再試行判定できるようにする

実行中ケース/ホスト/アーティファクトへのDELETEは`409 Conflict`で拒否し、`POST /case/{case_id}/cancel`後の再試行を促す。

### `GET /case/{case_id}/status` レスポンス例

```json
{
  "case_id": "IR-2024-001",
  "status": "failed",
  "started_at": "2024-01-15T09:00:00Z",
  "completed_at": null,
  "warnings": ["W_OPERATION_LOG_WRITE_FAILED"],
  "status_counts": {
    "pending": 2,
    "running": 1,
    "completed": 7,
    "failed": 1,
    "canceled": 0,
    "skipped": 3
  },
  "results": {
    "DC01": {
      "mem-001": {
        "vol_windows_processes": {
          "VolatilityRunner": {
            "status": "completed"
          }
        }
      }
    }
  }
}
```

`status`は3.5節のCaseStatus集約規則で算出し、`status_counts`は同一時点の`results`集計値と一致していなければならない。`warnings`は3.5節の`CaseStatus.warnings`を返却する。CaseStatusの規約本文（優先順位、再集計規則、status.json最小保持項目）は3.5節を正本とし、本章ではAPIレスポンス形状のみを定義する。

### host/artifact追加リクエストボディ例

```json
// POST /case/{case_id}/hosts
{
  "schema_version": "1.0",
  "host_id": "DC01",
  "os": "windows",
  "hostname": "dc01.corp.local"
}
```

```json
// POST /case/{case_id}/artifacts
{
  "schema_version": "1.0",
  "host_id": "DC01",
  "type": "evtx_dir",
  "path": "D:/evidence/DC01/evtx",
  "artifact_id": "evtx-001"
}
```

バッチ版（`:batch`）は`schema_version`と`items[]`を持ち、`items[]`の各要素が上記から`schema_version`を除いた形をとる。

### 差分実行と強制再解析

- `POST /case/{case_id}/run`・`POST /case/{case_id}/artifacts`は既定で差分実行（完了済みタスクをスキップ）
- `POST /case/{case_id}/reanalyze`は`force=true`相当の強制再解析
- `POST /case/{case_id}/cancel`後の再実行では、`canceled`状態のタスクを未完了扱いとして再投入する
- `POST /case`は同一定義の再送に対して冪等に処理する。同一`case_id`かつ同一定義ハッシュの再投入はno-opとし、明示的な差し替え・追加操作がない限り既存ケースを破壊しない
- バッチ追加・バッチ削除は項目単位で検証し、項目ごとの成否とエラー理由を返す
- `POST /case`および追加系（`/hosts`・`/artifacts`とそれぞれの`:batch`）は`dry_run=true`指定時に追加予定内容のみを返し、実データを更新しない

### 定義ハッシュの適用境界

定義ハッシュはケース定義全体の同一性判定にのみ使用し、`POST /case`とWatcher経由の`case.request.yaml`投入に適用する。用途は既存`case_id`への再投入が同一定義か否かの判定であり、一致時は冪等な成功、不一致時は`E_CASE_ALREADY_EXISTS`とする（4.1節「既存`case_id`への再投入」）。CLI `create-case`は適用対象外とする。

host/artifactの追加・削除・差し替え（`:batch`系・`DELETE`系・`PUT`を含む）および`run`/`reanalyze`/`cancel`は非適用とし、識別子一意性、重複チェック、存在チェック、差分実行規約で成否を決定する。

算出ルール:

- 対象: Case Managerが生成したcanonical case定義
- 除外フィールド: `creation_operation_id`、`created_at`、`updated_at`、`hosts[].artifacts[].registered_at`
- 含めるフィールド: `schema_version`、`case_id`、`name`、`description`、`hosts[].host_id`、`hosts[].hostname`、`hosts[].os`、`hosts[].artifacts[].artifact_id`、`type`、`path`、`sha256`、`metadata`
- 正規化: objectキーは辞書順、`hosts`は`host_id`昇順、`artifacts`は`artifact_id`昇順。JSONは空白なし（minified）でUTF-8（BOMなし）にエンコードする
- ハッシュ: 正規化後バイト列のSHA-256を16進小文字文字列で表す

### 削除操作の安全策

削除操作の業務規約（削除対象、停止要件、安全策）は4.4〜4.6節を正本とする。本章ではAPI契約として、`dry_run`・`confirm`・`POST ...:batch-delete`の受理形式とHTTP応答規約（本節「DELETEメソッド運用規約」）を定義する。

### dry-runレスポンス要素

`dry_run=true`のレスポンスは、少なくとも以下の要素を返す。

- `mode`: 常に`"dry-run"`
- `action`: 対象操作名（例: `add-host`, `delete-artifact`, `replace-artifact`）
- `case_id`: 対象ケースID
- `host_id` / `artifact_id`: 単一操作では対象を特定できるよう、当該操作が受け取る識別子を含める
- `summary`: `requested_count` / `valid_count` / `invalid_count` / `would_change`。バッチ操作では必須、単一操作では省略してよい
- `impact`: 単一操作・バッチ操作のいずれでも必須とする。操作種別ごとに内容が異なり、追加・削除・差し替え・バッチ系では`would_create_count` / `would_update_count` / `would_delete_count` / `would_skip_count`を用いる（定義は該当操作のセクションを正本とする）。`replace-artifact`は定義を書き換える操作であり`would_update_count`とする（再解析は`run`が担うため実行カウントは持たない）。単一操作でも`would_delete: true`のような真偽値ではなくカウンタで表す
- `items[]`: 項目別結果（`status`=`would_apply|would_skip|invalid`、`planned_action`、`reason`、任意で`error_code`）。バッチ操作では必須、単一操作では省略してよい
- `warnings[]`: 非ブロッキング警告一覧
- `requires_confirm`: 実削除に確認が必要かどうか

### 認証

初期実装はローカルホスト限定（バインドアドレスを`127.0.0.1`に限定）とし、アプリケーションコード側には認証ロジックを設けない。

APIキー認証への移行を考慮し、全エンドポイントに`Depends()`を介した認証関数のプレースホルダーを最初から組み込む。移行時は認証関数の差し替えのみで完結し、エンドポイントのシグネチャへの変更は不要とする。

## 11.3 Watcher（watchdog）

指定ディレクトリを監視し、`case.request.yaml`が配置されたことを検知して解析を自動開始する。

**実装優先度**: 仕様は維持しつつ実装着手は見合わせる（12章）。

### 位置づけ（想定利用者）

Watcherは調査者による手動CLI操作の代替経路ではなく、人間が対話的にCLI/APIを操作しない**非対話・自動化パイプライン**からの投入経路として位置づける。想定シナリオ:

- KAPE等の収集ツール、またはVelociraptorを生ファイル収集モード（`Windows.KapeFiles.Targets`等のアップロード系artifact）で使う運用のポストプロセススクリプトが`case.request.yaml`を自動生成し、所定フォルダへ書き出す
  - Velociraptorはエンドポイント上でVQL artifactがパース済みの構造化データを返すのがネイティブな使い方であり、その場合はAtoAmiが前提とする「生アーティファクトファイルをRunnerでパースする」入力形態と噛み合わない。本項は生ファイルを収集する運用に限定される
- CLI/APIへの直接アクセス権を持たない環境（収集端末とAtoAmiホストが分離し、共有フォルダ経由でしか連携できない環境）からの投入
- SOAR/オーケストレーションツール等、APIクライアントを持たずファイル配置のみが可能な外部システムからの投入

この位置づけ上、対話的な誤操作からの回復導線よりも非対話パイプラインでの安全性・冪等性を優先する。

### 投入規約

`case.request.yaml`の検証・正規化規約は3.3節を正本とする。canonical `case.yaml`は投入対象とせず、監視ディレクトリに配置されても取り込まない（3.3節「投入時の再検証」）。Watcher固有規約として、同一ファイルの再発火に備え、既存`case_id`への再投入は定義ハッシュ判定に従う（4.1節「既存`case_id`への再投入」）。同一定義なら冪等な成功として扱い、異なる定義なら`E_CASE_ALREADY_EXISTS`で拒否する。

起動トリガーは以下の優先順で扱う。

1. 利用可能な環境では`on_closed`（またはIN_CLOSE_WRITE相当）を使用する
2. `on_closed`が利用できない環境（例: 一部Windowsバックエンド）では`on_created`/`on_modified`を受信後に「書き込み完了判定」を行う

書き込み完了判定は、監視イベントのOS差異に依存せず途中書き込みファイルの誤読込を防ぐため、次の手順を必須とする。

- 対象ファイル名が`case.request.yaml`であることを確認する
- `stable_window_seconds`（既定2秒）間隔でファイルサイズと最終更新時刻を2回連続で観測し、不変であることを確認する
- 上記が満たされるまで待機し、`ready_timeout_seconds`（既定60秒）を超えた場合は取り込みを中止して操作ログへ警告を記録する

---

## 11.4 MCPサーバ（mcp）

MCP準拠のクライアント、および利用者が実装するAIエージェントへ解析結果と証拠を提供するサーバ。
契約の正本は`docs/mcp/`配下とし、本節ではCLI契約のみを定義する。
AtoAmiのMCPの操作はサーバの起動だけなので、コマンド名は動詞を付けず短い`mcp`とする。

プロトコルリビジョン・SDKバージョン範囲・結果表現の互換性ターゲットは
`docs/mcp/01-api-overview.md`「互換性ターゲット」を正本とし、依存の宣言は`pyproject.toml`を正本とする。

- `mcp`（`--transport <stdio|http>` / `--host <addr>` / `--port <n>` / `--cases-dir <path>` / `--config <path>` / `--mcp-config <path>` / `--tools-config <path>`）: MCPサーバを起動する

### 起動仕様

- `--transport`は`stdio`（既定）または`http`（Streamable HTTP）。省略時は`config/mcp.yaml`の`mcp.transport`に従う
- `--config`は`config/config.yaml`（既定）、`--mcp-config`は`config/mcp.yaml`（既定）。両方を読み込む理由と分割基準は5章「config.yamlとmcp.yamlの分割基準」を正本とする
- 起動時に5章「カテゴリ語彙の整合性検証」のV1〜V3と「Runnerレジストリとの整合性検証」のV5を実行し、いずれかに失敗した場合はサーバを起動せず終了する。タグ解決の欠損はクエリ時まで顕在化しないため、起動時に確定させる。V1とV5は`config/config.yaml`の読み込みに含まれる。V4はRunner実装のimportを要するため`validate-config`のみが実行する（5章）
- `--host`・`--port`は`--transport http`時のみ有効とし、既定は`127.0.0.1:8765`。`stdio`との併用はエラーで拒否する
- **`--host`はループバック（`127.0.0.1` / `::1` / `localhost`）のみ受理する。** それ以外を指定した場合は`E_CONFIG_MCP_REMOTE_BIND_FORBIDDEN`で起動せずに終了する。`0.0.0.0`・`::`はワイルドカードでありループバックではないため同じく拒否する。判定は`mcp.http.host`と共通であり、CLIオプションが設定値を上書きしても検証を迂回しない（`docs/mcp/01-api-overview.md`「HTTPのセキュリティ境界」）
- Originの許可リスト（`mcp.http.allowed_origins`）とHostの許可リスト（`mcp.http.allowed_hosts`）の**両方**をHTTPアダプタで必須の検証とし、SDKが備えるHost/Origin保護を無効化しない。Originを持たないリクエストはHost検証だけが防ぐため、片方では足りない
- 許可リストが空、またはワイルドカード（`*` / `null`）・非ループバックホスト・構文不正な要素を含む場合は、設定不備として起動を拒否する（5章「HTTPバインドの検証（V6）」）
- プロトコルのネゴシエーションとバージョンヘッダ（Streamable HTTPの`MCP-Protocol-Version`を含む）はSDKへ委譲し、独自に分岐・無効化しない（`docs/mcp/01-api-overview.md`「互換性ターゲット」）
- `--tools-config`は`config/tools.yaml`（既定）。`query_registry_adhoc`がRECmdを起動する際の`tools.recmd`（`.dll`なら`tools.dotnet`）の解決に用い、`--config`とともに`start_analysis`が起動する`run` / `reanalyze`のワーカーへ渡す（設定を取らない`extract`のワーカーへは渡さない）（サーバが検証・提示した設定と、解析が実行される設定を一致させる）
- `--cases-dir`は参照対象のケースディレクトリ。省略時は`config/mcp.yaml`の`mcp.cases_dir`（既定`cases/`）を用いる
- HTTPは`/mcp`で受け付ける。**待受けとして決まった`<host>:<port>`と`localhost:<port>`を、Hostの許可リストへ（`http://<host>:<port>`と`http://localhost:<port>`をOriginの許可リストへ）常に加える。** `--port`だけを変えても、設定が`8765`を列挙している限り正規のクライアントが全拒否されることを避けるためである。DNS rebindingのページが持つHost・Originは攻撃者のドメイン名であり、加えた項目（待受けアドレス自身と`localhost`）には一致しない。設定の項目は削らず、加えた後の許可リスト全体を、設定ファイルと同じ検証（V6）に通す
- `stdio`ではプロセスの標準出力をプロトコル専用とする。診断・ログは標準エラー出力へ出し、起動から終了まで標準出力にはJSON-RPC以外を書かない。`stdio`は標準入力の終端で、`http`はSIGINT / SIGTERMで、いずれも正常終了（終了コード0）する。設定の検証に失敗した場合は標準エラー出力に`ERROR: E_…`を出して終了コード1で終了し、サーバは起動しない
- **サーバのログは標準エラー出力と、ケースに依らないユーザーごとのファイルの両方へ出す**（ADR-0214）。標準エラー出力はクライアントが受け取るだけで運用者が見つけられないため、`E_DISK_FULL`・`E_INTERNAL`の「原因はサーバのログにある」という案内が指す先を、運用者が決まった場所に持つようにする。設定項目は設けない
  - ファイルの場所: Linux・macOSは`$XDG_STATE_HOME/atoami/`（`XDG_STATE_HOME`が未設定または空、または絶対パスでなければ`~/.local/state/atoami/`）、Windowsは`%LOCALAPPDATA%\atoami\`（未設定なら`~\AppData\Local\atoami\`）の下の`mcp-server-<pid>.log`。ケースのファイルシステムが満杯でも書けるよう、ケースの下には置かない
  - プロセスごとに別のファイルとする。`stdio`はクライアントごとに別のサーバが起動し、`RotatingFileHandler`は複数のプロセスの回転を調整しないため、1つのファイルを共有すると回転のたびに行を失い、名前を変えられたファイルへ書き続けるプロセスが出る。プロセスごとなら回転は1プロセスの中で完結する。運用者は`mcp-server-*.log*`をまとめて検索する
  - 内容と回転: 標準エラー出力と同じ`WARNING`以上を、時刻を付けて追記する。1ファイル5 MiBで回転し、1世代（`.1`）を残す（1プロセスあたり最大10 MiB）
  - 古いファイルの整理: 起動時に、`mcp-server-*.log*`のうち、所有プロセスが終了していると示せるものを、更新時刻の新しい20個を残して消す。示せないものは消さない（Unixでは`kill(pid, 0)`の`ESRCH`だけを終了の証拠とし、`EPERM`は決め手にしない。pidが再利用されていれば死んだファイルが残るが、安全な側の誤りである。Windowsの`os.kill`はプロセスを終了させるため使わず、`ctypes`の`OpenProcess`・`GetExitCodeProcess`で終了を確かめる。開いているファイルの削除失敗には頼らない。`RotatingFileHandler`は回転中にファイルを閉じるため）。動いている待機中のプロセスのファイルを消すと、そのプロセスが消えたファイルへ書き続け、検索できるログが無くなるためである。20個は消せるファイルの保持数であり、ディレクトリ全体の上限ではない
  - アクセス: ディレクトリは`0700`、ファイルは`0600`で作る（POSIX。Windowsはユーザープロファイルの権限による）。ログはサーバのパスと、証拠由来の文字列を含みうる診断を記録するためである
  - 作れない・書けないときの扱い: ディレクトリやファイルを作れない、または起動後の書き込みが失敗すれば、標準エラー出力へ1度だけ警告して続ける。サーバは止めず、標準エラー出力には全行が出る。状態ディレクトリはケースと同じファイルシステムにありうる（既定の`cases/`と`~/.local/state`が同じホームのボリューム）ため、ケースのファイルシステムが満杯ならこのファイルも書けないことがある。保証するのはケースのディレクトリと一時ディレクトリの外にあることで、ディスクからの独立ではない
  - アドホックジョブのワーカーも同じログ設定を使う（ワーカーの標準出力・標準エラー出力はケースの中にあり、ケースが満杯ならパスを残せないため）
  - 容量不足のログ: `E_DISK_FULL`を返すとき、場所の種類（`case`・`temp`）・実際のパス・マウントポイント・空きを`ERROR`で残す（`docs/mcp/03-error-model.md`「資源」）
- **全ケース横断で起動する。** ケース単位の起動オプションは設けない。すべてのツールが`case_id`を必須とすることでケース境界を担保する
- `stdio`ではクライアントごとに別プロセスが起動する。`access_log.sqlite`への同時追記が発生するため、WALと`busy_timeout`を前提とする（3.7節）

### 公開する操作の範囲

MCPサーバが公開するのは参照系と、**本章11.1節で`--confirm`を要求しない投入系操作**に限る。

| CLIサブコマンド                                          | MCPツール                               | 公開   |
| -------------------------------------------------------- | --------------------------------------- | ------ |
| `run`                                                    | `start_analysis`（`mode=differential`） | 公開   |
| `reanalyze`                                              | `start_analysis`（`mode=force`）        | 公開   |
| `extract`（`--force`なし）                               | `start_extraction`                      | 公開   |
| `verify-artifact`                                        | `start_verification`                    | 公開   |
| `cancel`                                                 | `cancel_analysis`（`operation_id`必須） | 公開   |
| `status`                                                 | `get_case_status`                       | 公開   |
| —（CLI相当なし）                                         | `get_operation_status`                  | 公開   |
| `extract --force` / 撤回系 / `prune-extracted`           | —                                       | 非公開 |
| `replace-artifact` / `delete-*`                          | —                                       | 非公開 |
| `create-case` / `add-host` / `add-artifact`（batch含む） | —                                       | 非公開 |

`--confirm`は不可逆・破壊的な操作に課した安全策であり、そのまま公開境界として用いる。新しい分類体系は導入しない。
対象操作の一覧は`docs/mcp/07-tool-catalog.md`「公開する書き込み操作の境界」を正本とする。

投入系ツールは11.2節の非同期契約（受理時に`operation_id`を返す）をそのまま用いる。
解析はM規模で60分程度を要するため、ツール呼び出しで同期的に完了を待たない。

**完了確認と中断の宛先は操作とする。** 投入系ツールが返した`operation_id`を`get_operation_status`へ渡して当該操作の状態を得る。`cancel_analysis`も同じ`operation_id`を必須とし、ケース実行ロックの保持者が別の操作である場合は何も中断せずに`E_OPERATION_NOT_CURRENT`で拒否する。投入から完了確認までの間に別の操作が始まりうるため、`case_id`だけを宛先にすると古いハンドルが無関係な実行を観測・停止させる。

`get_operation_status`にCLI相当のコマンドは設けない。CLIの`run --background`は`operation_id`とワーカーPIDを表示し、操作者は`status`で全体を見るのが自然な流れであり、単一操作の状態だけを問うコマンドの需要が確認できていない。MCPで必要になるのは、呼び出し側が人間ではなく、投入と確認の間に文脈が切れるためである。

MCPの`cancel_analysis`は中断要求の受理のみを返し、停止完了を待たない。CLIの`cancel`が最大300秒待機する（11.1節）のと意図的に異なる。待機の主体が対話的な操作者かエージェントかで、待つことの意味が変わるためである。

### 認証

- `stdio`: 認証を行わない。プロセスを起動できる権限が境界そのものであり、同じ権限でCLIを直接実行できるため
- `http`: 認証を行わず、**ループバック限定であることを境界とする**。非ループバックへのバインドは起動時に拒否するため、認証されない呼び出し元が到達する経路が存在しない。リモート対応の解禁条件は`docs/mcp/01-api-overview.md`「リモート対応の前提条件」を正本とし、未確定事項は`docs/mcp/05-open-issues.md`に記録する

`http`が公開するのは証拠ファイルの読み出し・検索、外部ツールによるアドホック解析、強制再解析、抽出、キャンセルである。認証のプレースホルダを置いたまま任意のアドレスへバインドできる状態は、`--host`の1語でフォレンジック証拠を到達可能にする。11.2節のAPIと異なり、MCPの呼び出し元はLLMエージェントであり、到達可能なことと呼び出されることの距離が近い。

### 操作の記録

- 参照系ツールは`access_log.sqlite`へ記録する（3.7節）
- 投入系ツールは既存のCase Manager経路を通じて`operations_log.sqlite`へ記録される（3.6節）
- `ActorInfo.origin`は`mcp_stdio`または`mcp_http`となり、調査者のCLI操作と区別できる
