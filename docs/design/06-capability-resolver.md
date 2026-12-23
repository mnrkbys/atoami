# 6. Capability Resolver

`ArtifactType × OS × 実行環境 → [RunnerFQCN]`の解決を担う。config.yamlを起動時に読み込み、アーティファクトとホストのOS、およびAtoAmi自身が動作する実行環境に対応するRunnerリストを返す。

```text
CaseManifest（host.os + artifact.type）
    ↓
Capability Resolver
    ↓ config.yamlを参照
対象Capabilityのうち、
  - artifact_typesに合致
  - osに合致
  - 当該Runnerがそのartifact_typeを受理する
  - enabled: true
  - run_onが実行環境を含む（省略時は常に合致）
のRunner完全修飾名リストを返す
```

## Runnerの受理型による絞り込み

`capabilities.<capability>.artifact_types`はOS横断の和集合である（5章「Capability割り当ての整合性検証」）。`file_timeline`はWindowsで`ntfs_metadata_dir`、Linuxで`bodyfile`を読むため、Capabilityの一致とOSの一致だけでRunnerを選ぶと、各ホストへもう一方のOS向けRunnerが割り当てられる。生成されるタスクはRunner起動直後に`E_INPUT_UNSUPPORTED_TYPE`（8章）で必ず失敗する。したがってRunnerの選択条件にはOSと当該Runnerの`supported_artifact_types`（8章）の双方を含める。

受理型の写像（`RunnerFQCN → {ArtifactType}`）はResolverの入力データとして呼び出し側が与える。Resolverがdispatch tableを直接参照しない理由は2つある。dispatch tableに関する知識は本章がSchedulerの責務として分離しており、Resolverの入力はconfig.yaml由来のデータに揃えるためである。またdispatch tableは`core.resolver`をimportするモジュール群から到達するため、参照すると循環になる。

写像に存在しないRunner名は「受理しない」ではなく「不明」として扱い、絞り込みで除外しない。dispatch table未登録の`class:`値は`E_CONFIG_RUNNER_NOT_IMPLEMENTED`（Scheduler責務、本章末尾）で報告すべき設定エラーであり、ここで静かに除外すると綴り誤りがタスク0件として現れ、原因を指し示すものが何も残らない。

写像は`enabled`を問わず全登録Runnerから構築する。`enabled: false`のRunnerを写像から落とすと、全Runnerが無効なCapabilityで`E_NO_ENABLED_RUNNER`が生成されなくなる。

Resolverは実行時タスク解決のみを責務とし、CLI入力補助（例: `add-artifact --type list`のタイプ一覧表示）は責務外とする。CLIのタイプ一覧はArtifactType enumを正として表示し、Resolver経由で`config/config.yaml`の`capabilities`を参照しない。

解決結果が空（有効Runnerなし）の場合は、該当`host_id`・`artifact_id`・`capability`に対して`TaskResult.status=skipped`を生成し、`error_code=E_NO_ENABLED_RUNNER`と`error=no_enabled_runner`を設定する。`status.json`および`operations_log.sqlite`へ必ず記録する。ただし空になった原因が`run_on`だけである場合は、次節の`E_NO_RUNNER_FOR_PLATFORM`とする。

`E_NO_ENABLED_RUNNER`と`E_NO_RUNNER_FOR_PLATFORM`はresolver責務のskip理由として扱う。`enabled=true`で解決されたrunnerがSchedulerのdispatch tableに未登録である場合の設定エラー（`E_CONFIG_RUNNER_NOT_IMPLEMENTED`）は、resolverではなくScheduler側の責務とする。

## 休止状態の主イメージによるVolatilityのskip

`memory_dir`の主イメージが休止状態の主イメージ（3.1.2節）なら、resolverは`VolatilityRunner`のタスクを実行対象にせず、`TaskResult.status=skipped`を生成する。`error_code=E_TOOL_PLUGIN_UNSUPPORTED`、`error`はVolatility 3がハイバネーションファイルを読めないことと、`mpfs_*`のCapabilityが解析することを書く文とする。判断の経緯はADR-0228。

- Runnerの中でなくresolverで決める。実行対象に入ると、Runnerを起動する前に`tools.volatility3`を必須とし（`run`・`reanalyze`）、ツールの版を取得してVolatilityを起動するためである。このskipだけになる実行は`tools.volatility3`が無くても通り、Volatilityを起動しない
- 判定は`memory_dir`ごとに行う。他の主イメージを持つ`memory_dir`が同じ実行にあれば、その分の`vol_*`は今までどおり実行し、`tools.volatility3`を必須とする
- 主イメージを決められない`memory_dir`（ディレクトリが無い、候補が無い・複数）はskipにせず、今までどおりRunnerが失敗させる
- resolverが読むのは主イメージの決定に要るファイル名と、選んだファイルの先頭4バイトだけである。完全性の検証は、実行する他のタスクのために今までどおり行う

## 実行環境による絞り込み（`run_on`）

Resolverは、Runnerエントリの`run_on`（5章「実行環境による選択（`run_on`）」）が実行環境を含まないRunnerを選ばない。実行環境は、受理型の写像と同じくResolverの入力データとして呼び出し側が与える。値は`sys.platform`から5章の対応で決める。Resolver自身がプロセスの環境を読まないのは、入力をデータに揃え、試験で任意の実行環境を与えられるようにするためである。

ある`host_id`・`artifact_id`・`capability`について、`enabled: true`でOSと受理型も合うRunnerが存在し、それらが**すべて`run_on`によって外れた**場合は、`TaskResult.status=skipped`を生成する。`error_code=E_NO_RUNNER_FOR_PLATFORM`、`error=no_runner_for_platform`を設定し、`runner_name`には`run_on`で外れたRunnerのうち設定上の先頭を入れる。記録先は`E_NO_ENABLED_RUNNER`と同じである。

`E_NO_ENABLED_RUNNER`と区別するのは、原因と利用者が取るべき操作が異なるためである。

| コード                     | 状態                                                                   | 利用者の操作                                                        |
| -------------------------- | ---------------------------------------------------------------------- | ------------------------------------------------------------------- |
| `E_NO_ENABLED_RUNNER`      | 有効でOSと受理型の合うRunnerが設定に1つも無い                          | `config/config.yaml`を直す                                          |
| `E_NO_RUNNER_FOR_PLATFORM` | そうしたRunnerは設定されているが、いずれも現在の実行環境を対象としない | 対象の実行環境で`run`する、または当該実行環境向けのRunnerを設定する |

後者を`E_NO_ENABLED_RUNNER`へ含めると、正しい設定を設定不備として報告することになる。

判定の順序は次のとおりである。`enabled`・OS・受理型で絞った時点で空なら`E_NO_ENABLED_RUNNER`、`run_on`で絞った後に空なら`E_NO_RUNNER_FOR_PLATFORM`とする。`run_on`で一部のRunnerが外れても、残るRunnerがあればタスクを通常どおり生成し、外れたRunnerについてはskipを記録しない（`enabled: false`のRunnerと同じ扱い）。ただし結果の後片付けでは、`enabled: false`と異なり有効なRunnerとして扱う（8章「Runner構成変更時のクリーンアップ規約」）。

## Runnerを持たないArtifactTypeの扱い

`disk_image`（15章）・`file_collection`・`windows_dpapi_dir`（3.1節）はどのCapabilityの`artifact_types`にも列挙されない。1つ目はextractステージが派生アーティファクトへ展開してから解析対象になるため、2つ目はMCPの証拠ファイル参照だけを目的とするため、3つ目は`--secrets`を指定した同じホストの`browser_dir`へ復号素材を供給する補助入力であるためである。

Resolverは両者を共通して次のとおり扱う。

- **タスクを1件も生成しない**。「Runnerが解決できなかった異常」ではなく「解析対象ではない正常な型」として扱う
- `E_NO_ENABLED_RUNNER`の`skipped`タスクを生成しない。同コードはconfig設定不備を表すため、適用すると設定ミスと誤認させる
- これら以外に解決可能なアーティファクトが存在する場合は、それらのタスクを通常どおり実行する

後続ステージの有無により、次の点が異なる。

| 型                | 単独で登録されている場合の`run`                                                                                                                                       | 他に解決可能なartifactがある場合                                                                 |
| ----------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `disk_image`      | 未抽出（`metadata.derived_from`で当該`disk_image`を参照する派生アーティファクトが皆無）なら開始前チェックで`E_ARTIFACT_REQUIRES_EXTRACT`を返し、`extract`の実行を促す | run全体は失敗させず、warning code `W_ARTIFACT_REQUIRES_EXTRACT`を`CaseStatus.warnings`へ記録する |
| `file_collection` | `E_NO_SUPPORTED_ARTIFACT`で失敗する。`details`に「参照専用の型のみが登録されている」ことを含め、設定不備と区別できるようにする                                        | warningは記録しない（利用者が取るべき後続操作が存在しないため）                                  |
| `windows_dpapi_dir` | `E_NO_SUPPORTED_ARTIFACT`で失敗する。復号対象の`browser_dir`と併用する補助型であることを`details`に含める | `--secrets`を指定した同じホストのブラウザタスクが素材として読み、Resolver自身はタスクもwarningも作らない |

`W_ARTIFACT_REQUIRES_EXTRACT`の記録は**全タスクの実行完了後**に行う。`CaseStatus`が終端状態へ遷移する際にケースレベル`warnings`はクリアされるため、実行前に追記しても破棄される（実装は`core/store.py`の`_recompute_case_status_fields`）。

`E_NO_SUPPORTED_ARTIFACT`（7章）は「解決可能なartifactが1件もない」ケースで返すが、その原因が未抽出の`disk_image`のみである場合は`E_ARTIFACT_REQUIRES_EXTRACT`を優先して返す。利用者が次に取るべき操作（`extract`の実行）を判別できるようにするためである。
