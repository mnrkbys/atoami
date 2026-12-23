# 13. artifact_id自動採番仕様（確定）

## 13.1 採番規約

artifact_id自動採番は次の規約で固定する。この規約は`case.request.yaml`、CLI `add-artifact`、API `POST /case/{case_id}/artifacts`、各batch追加系、`extract`ステージが生成する派生アーティファクト（15章）、および派生のジョブの昇格が生成する`derived_files`（`docs/mcp/06-evidence-access.md`「昇格」）に共通適用する。派生のジョブの昇格はケース定義の書き込みロック（7章）の内側で読み直した`case.yaml`に対して採番する。

- スコープ: 同一`host_id`内で`type`ごとに独立した連番を採用する
- 形式: `<prefix>-<seq>`（例: `memory_dir-001`, `evtx_dir-001`, `registry_hive-001`）
- `prefix`: `ArtifactType`の値をそのまま使用する（略記は行わない）。実装は`core/case.py`の`_artifact_id_prefix()`が`artifact_type.value`を返す
- `seq`桁数: 最小3桁のゼロ埋め（`001`開始）。`1000`以上は桁拡張して継続する
- 採番アルゴリズム:
  1. 対象`host_id`配下で同一`type`（同一`prefix`）の既存`artifact_id`を収集する
  2. `^<prefix>-(\d+)$`に一致する`seq`の最大値を求め、`max + 1`を候補とする
  3. 候補が既存`artifact_id`と衝突する場合は`seq += 1`で再試行する
- 空き番号の非再利用: 途中の`seq`が欠番であっても再利用せず、常に`max + 1`から採番する。`memory_dir-001`と`memory_dir-003`が存在する場合の次候補は`memory_dir-004`であり、`memory_dir-002`ではない。削除済み`artifact_id`が別の証拠へ再割り当てされると、`operations_log.sqlite`の過去エントリ・`raw/`および`normalized.sqlite`の解析結果・報告書中の参照が別の実体を指すことになり、証跡としての一意性が失われるためである
- 最大値判定の対象: `^<prefix>-(\d+)$`に一致する`artifact_id`のみを対象とし、`memory_dir-temp`のような非一致IDは最大値判定から除外する。ただし衝突チェックは`host_id`配下の全`artifact_id`に対して行う
- 衝突時リトライ: 最大1000回。上限超過時は受理を拒否し、`E_INPUT_ARTIFACT_ID_EXHAUSTED`を返す
- 監査記録: 自動採番値、衝突回数、最終決定値を`operations_log.sqlite`に記録する

`host_id`の自動採番（4.2節）も、`prefix`を`{os}-host`に読み替えた同一のアルゴリズムを用いる。

## 13.2 テスト観点（artifact_id自動採番）

回帰を防ぐため、次の観点をCIで検証する。対象エントリーポイントはCLI（`add-artifact` / `add-artifact-batch` / `extract`）、API（`POST /case` / `POST /case/{case_id}/artifacts` / `POST /case/{case_id}/artifacts:batch`）、Watcher（`case.request.yaml`投入）とする。

必須テストマトリクス:

| ケースID | 条件                                                              | 期待結果                                           |
| -------- | ----------------------------------------------------------------- | -------------------------------------------------- |
| AID-001  | 同一`host_id`で`memory_dir`を2件連続登録                          | `memory_dir-001`、`memory_dir-002`の順で採番される |
| AID-002  | 同一`host_id`で`memory_dir`と`evtx_dir`を登録                     | `memory_dir-001`と`evtx_dir-001`が独立に採番される |
| AID-003  | 別`host_id`で同一`type`を登録                                     | 各`host_id`で`001`開始となる                       |
| AID-004  | `artifact_id`手動指定（例: `memory_dir-010`）後に自動採番         | 次候補が`memory_dir-011`になる                     |
| AID-005  | 既存IDと衝突する候補が発生                                        | `seq += 1`で再試行し、重複しないIDで受理される     |
| AID-006  | 1000回リトライ上限を超える衝突を擬似生成                          | `E_INPUT_ARTIFACT_ID_EXHAUSTED`で拒否される        |
| AID-007  | 既存IDに`<prefix>-<数字>`以外が混在（例: `memory_dir-temp`）      | 正規表現一致IDのみを最大値判定対象にする           |
| AID-008  | `dry-run`付き追加操作                                             | 実データ未更新のまま採番予定IDが一貫して表示される |
| AID-009  | `memory_dir-002`を削除した直後に同一`host_id`へ`memory_dir`を追加 | 欠番`002`を再利用せず`memory_dir-003`が採番される  |

監査・ログ観点:

- 自動採番時に採番値・衝突回数・最終決定値が`operations_log.sqlite`へ記録されること
- 失敗時に`error_code`が欠落しないこと（上限超過時は`E_INPUT_ARTIFACT_ID_EXHAUSTED`）
