# ドキュメント索引

各章は分割設計書 `design/NN-*.md` が正本

設計書は日本語版が正本である。The Japanese design documents are authoritative.

| #   | 章                          | 同期必須 |
| --- | --------------------------- | -------- |
| 01  | overview.md                 |          |
| 02  | architecture.md             |          |
| 03  | data-model.md               | ●        |
| 04  | case-artifact-management.md |          |
| 05  | configuration.md            |          |
| 06  | capability-resolver.md      |          |
| 07  | job-scheduler.md            | ●        |
| 08  | runner-contract.md          | ●        |
| 09  | result-store.md             | ●        |
| 10  | normalized-schema.md        | ●        |
| 11  | entrypoints.md              | ●        |
| 12  | open-issues.md              |          |
| 13  | artifact-id-numbering.md    |          |
| 14  | quality-and-ops.md          | ●        |
| 15  | disk-image-extraction.md    | ●        |

リンク先はすべて `design/` 配下（例: `design/01-overview.md`）。

## 利用者向け

[対応する資料とCapability（英語）](supported-artifacts.md)。入力の型・取り出しの対象・Capability・Runner・アドホックツールの一覧で、登録する型の表以外の表は設定とコードから生成する。

## フォレンジック調査

[複数ホストのフォレンジック調査](forensic-triage/investigation-flow.md)・[Windows の永続化・ドメイン・証明書](forensic-triage/windows-identity.md)・[調査スキルの構成と検証](forensic-triage.md)・[調査報告の書式](forensic-triage/report.md)

[調査記録の保存と再開](forensic-triage.md#調査の分担と保存)

## MCP API

`mcp/NN-*.md`（01-api-overview, 02-query-contract, 03-error-model, 04-examples, 05-open-issues, 06-evidence-access, 07-tool-catalog, 08-capability-query-profile）

- 目的: 解析パイプライン本体（`design/`）とMCPサーバの契約を分離し、ツール定義/クエリ/エラー/レスポンス形状を安定管理する。MCP準拠のクライアントおよび自作AIエージェントの互換性判断を容易にする。
- プロトコル: Model Context Protocol（JSON-RPC 2.0）。RESTのHTTPエンドポイントは提供しない。
- 07-tool-catalog: ツール名・入力スキーマ・説明文・アノテーションの正本。公開する書き込み操作の境界（`--confirm`を要求する操作は非公開）を定義する。
- 06-evidence-access: Runnerが解析対象としないファイルの参照と、外部ツールによるアドホッククエリの正本。`design/15`（extractステージ）との責務境界を定義する。
- 08-capability-query-profile: Capabilityごとの読み取り側メタデータ（既定射影・集約軸・時刻軸・網羅特性・フィルタ受理規則）の正本。Capability追加時にツール定義を変更せずに済むための宣言先を1箇所に定める。

## ADR

決定の記録（ADR）の一覧と書き方の規約は [adr/README.md](adr/README.md) にある。ADRを起こす・探すときに読む。

## 文書中のコミットID

アルファ版2026.12.0a1の公開より前に書いた文書（ADR・設計書・サンプル報告など）にある本プロジェクトのコミットIDは、公開前の非公開リポジトリの履歴のものであり、公開リポジトリには無い。当時の記録なので書き換えない。

## レビュー手順（変更時のみ参照）

1. 変更章でCapability/Runner分離・UTC固定・schema_version互換への影響を確認する
2. 上表「同期必須」列が●の章を確認し、入出力/ステータス契約の矛盾がないことを確認する
3. entrypoints.mdとquality-and-ops.mdで検証観点の欠落がないことを確認する
