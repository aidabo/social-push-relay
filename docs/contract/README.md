# Push Relay v1 contract（ContentBundle / Push API）

- status: Proposed（2026-12-15、`sns-relay-contract`）
- 対象 plan: `plan-interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608`
- 関連: [architecture.md](../architecture.md)・[ADR-0001](../adr/0001-push-relay-boundaries.md)・[verification-matrix.md](../verification-matrix.md)

このフォルダは、他システム（jichitai・estate・その他の consumer）が利用できる
**versioned ContentBundle と Push API の契約**を定める。ここでは実装を持たず、
JSON Schema・OpenAPI・エラーコード表・サイズ上限・決めごとの文書と、それを検査する
contract tests（正本の判定 vector と一致することを確かめる試験）を置く。

## ファイル

| ファイル | 役割 |
|---|---|
| [content-bundle.v1.schema.json](content-bundle.v1.schema.json) | ContentBundle schema v1（JSON Schema Draft 2020-12） |
| [openapi.v1.yaml](openapi.v1.yaml) | Push API v1 の OpenAPI 3.1（認証・media・bundle/snapshot・job・error 応答） |
| [limits.v1.json](limits.v1.json) | サイズ上限・ID 形式・TTL の機械可読な正本 |
| [errors.v1.json](errors.v1.json) | エラーコードの正本（HTTP status・retryable・scope・意味） |
| [content-bundle-v1.md](content-bundle-v1.md) | ContentBundle の項目・上限・cross-field 規則・版の扱い |
| [auth.md](auth.md) | tenant-scoped client credential、bearer token、認証失敗の拒否表 |
| [media.md](media.md) | 画像・動画の upload / 取得 / media auth / 上限 |
| [snapshot-approval.md](snapshot-approval.md) | 承認済み snapshot hash の不変性・正規化・変更時の再承認 |
| [idempotency.md](idempotency.md) | 同一 key の再送・payload 違い・処理中・失敗後・unknown の規則 |
| [job-status.md](job-status.md) | child の 7 状態と、parent job の状態集約（`partially_succeeded` を含む） |
| [errors.md](errors.md) | エラー envelope・コード表・秘密値と越境情報の非露出 |
| `tests/contract/` | 契約の検査テストと test vector（実行方法は下） |

## 版（versioning）

- API のパスは `/v1/...`。ContentBundle は `schema_version: "1.0"`（v1 のサーバーが受け付けるのは
  `1.0` だけ。未知の版は **422 `unsupported_schema_version`**）。
- 互換性を壊す変更（必須項目・意味・上限・エラーコード・ハッシュ入力の変更）は
  `/v2` と ContentBundle の major 更新で行う。v1 の間は、意味を変えずに既存の
  フィールド・エラーコードを削除／改名しない。
- エラーコードの正本は [errors.v1.json](errors.v1.json)、上限の正本は
  [limits.v1.json](limits.v1.json)。OpenAPI の説明・例・`x-error-codes` と
  JSON Schema の制約は、テストでこの 2 つと一致していることを確かめる。

## 受入基準との対応（`sns-relay-contract`）

| 受入基準 | 契約の置き場所 | 試験 |
|---|---|---|
| 本文・画像・動画・locale・link・channel override・schema version・サイズ制限・media auth が定義される（AC-02 / CT-BUNDLE-01〜04） | [content-bundle.v1.schema.json](content-bundle.v1.schema.json)・[content-bundle-v1.md](content-bundle-v1.md)・[media.md](media.md)・[limits.v1.json](limits.v1.json) | `test_content_bundle_schema.py`・`test_media_contract.py` |
| 承認済み snapshot hash が不変で、変更時に再承認へ戻る（AC-02・AC-19 の契約側） | [snapshot-approval.md](snapshot-approval.md)・`snapshot_hash_vectors.json` | `test_snapshot_approval.py` |
| tenant-scoped client credential、認証なし／越境／未承認アクセスの拒否を OpenAPI とテストで示す（AC-03 / CT-AUTH-01〜03・AC-16 / CT-NEG-01〜04） | [openapi.v1.yaml](openapi.v1.yaml)・[auth.md](auth.md)・[errors.md](errors.md) | `test_auth_rejections.py`・`test_openapi_contract.py` |
| 同一 key の payload 違い・処理中・失敗後・外部状態不明時の idempotency 規則が定義される（AC-07 の契約側） | [idempotency.md](idempotency.md)・OpenAPI `createJob` | `test_idempotency.py` |
| 部分成功が parent に記録される（AC-06 の API 契約側） | [job-status.md](job-status.md)・OpenAPI `JobStatus` / `ChildJobStatus` | `test_idempotency.py`・`test_openapi_contract.py` |

`verification-matrix.md` の evidence 欄は、契約 task が持つ行（AC-02・AC-03・AC-16）に
この task の成果物を記録する。実装 task（control-plane・runner・adapters など）は、
実装の試験でこの契約の vector と拒否表を満たすことを確かめる。

## テストの実行

契約テストは Python の `unittest` + `jsonschema` + `PyYAML` で動く（実装言語は縛らない）。

```bash
# 初回だけ（この環境には既に入っている場合あり）
#   pip install -r requirements-dev.txt
python3 -m unittest discover -s tests -t . -v
```

- 試験は schema の妥当性、上限と OpenAPI の一致、全 OpenAPI example の schema 検証、
  エラーコードと HTTP status の一致、認証／越境／未承認の拒否表、snapshot hash の
  vector、承認・改訂・idempotency の判定を確かめる。
- snapshot hash の vector は Python の `json.dumps` と Node の `JSON.stringify`
  （キーを再帰的にソート）の両方で同じ canonical bytes と hash になることを確認済み。
- `tests/contract/contract_model.py` は契約の判定を実行可能にした参照モデル。
  製品コードではなく、文書・OpenAPI・Schema・vector の食い違いを見つけるためのもの。
