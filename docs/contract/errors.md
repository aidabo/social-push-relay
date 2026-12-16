# エラー契約 — Push API v1

- 正本（機械可読）: [errors.v1.json](errors.v1.json)
- OpenAPI のエラー応答: `openapi.v1.yaml` の `components.responses`（各応答に `x-error-codes`）
- envelope の schema: OpenAPI `components.schemas.ErrorEnvelope`

## 1. envelope

すべての 4xx / 5xx は同じ形の JSON を返す。

```json
{
  "error": {
    "code": "bundle_limit_exceeded",
    "message": "Content bundle exceeds a size or count limit.",
    "request_id": "req_01hxexample0007",
    "details": {
      "limit": "content_bundle.body_max_chars",
      "max": 5000,
      "actual": 5001
    }
  }
}
```

- `code`: 安定した機械可読コード（下の表・`errors.v1.json`）。クライアントは `message` ではなく
  `code` で分岐する。
- `message`: 人間向けの説明（最大 500 文字）。**秘密値・credential・provider token・provider の
  生の応答本文・他 tenant のデータを入れない。** 値を出さず、名前と有無だけにする。
- `request_id`: `req_*`。応答ヘッダ `X-Request-Id` と同じ値で、audit とログの相関に使う。
- `details`: 任意のオブジェクト。`field`・`limit`・`max`・`actual`・`approval_status`・
  `channel` などの安全な文脈だけを入れる。秘密値・他 tenant の情報は入れない。
- 未知の項目は使わない（`additionalProperties: false`）。内容タイプは `application/json`。

## 2. コード表（`errors.v1.json`）

scope: `push_api` は Push API の OpenAPI に現れる。`control_api` は `sns-relay-control-plane` の
Control API 用に予約（Push API には 403 を置かない）。`server` は 5xx の共通コード。

| code | HTTP | retryable | scope | 意味 |
|---|---:|---|---|---|
| `invalid_request` | 400 | × | push_api | JSON の構文が壊れているなど |
| `invalid_client` | 401 | × | push_api | token 交換の client_id / client_secret が不正・無効 |
| `unauthenticated` | 401 | × | push_api | Bearer なし・不正・期限切れ・失効・audience 違い |
| `self_approval_forbidden` | 403 | × | control_api | 承認者が作成者本人（Control API で拒否） |
| `forbidden_role` | 403 | × | control_api | 同一 tenant で必要なロールがない（Control API） |
| `not_found` | 404 | × | push_api | 存在しない、または他 tenant の資源（区別しない） |
| `upload_already_completed` | 409 | × | push_api | 単回の upload session を完了後に再送した |
| `idempotency_key_conflict` | 409 | × | push_api | 同じ tenant で同じ Idempotency-Key を別 payload に使った |
| `snapshot_hash_mismatch` | 409 | × | push_api | 提示した snapshot_hash が保存値と違う |
| `snapshot_immutable` | 409 | × | push_api | snapshot の直接変更は不可。revision を作る |
| `snapshot_superseded` | 409 | × | push_api | 新しい revision に置き換えられた snapshot |
| `approval_required` | 409 | × | push_api | snapshot が現在承認済みでない（pending / rejected） |
| `approval_already_used` | 409 | × | push_api | 同じ `(tenant_id, approval_id, channel)` の child が既にある |
| `upload_expired` | 410 | × | push_api | upload session が期限切れ |
| `request_too_large` | 413 | × | push_api | HTTP の本文が上限を超えた |
| `bundle_limit_exceeded` | 413 | × | push_api | ContentBundle の件数・文字数・media 合計 bytes 超過 |
| `media_too_large` | 413 | × | push_api | 画像・動画の宣言または実体の bytes が上限超過 |
| `validation_error` | 422 | × | push_api | schema・意味の検証失敗（Idempotency-Key 欠落・不正を含む） |
| `unsupported_schema_version` | 422 | × | push_api | ContentBundle の `schema_version` が非対応 |
| `unsupported_media_type` | 422 | × | push_api | kind に許されない `content_type`、または宣言と違う |
| `media_size_mismatch` | 422 | × | push_api | 送った bytes 数が宣言した `byte_size` と違う |
| `media_digest_mismatch` | 422 | × | push_api | 送った bytes の sha256 が宣言と違う |
| `media_not_ready` | 422 | × | push_api | ready でない同じ tenant の media を参照した |
| `identity_field_forbidden` | 422 | × | push_api | 本文に `tenant_id` / `actor_id` を入れた |
| `rate_limited` | 429 | ○ | push_api | rate limit。`Retry-After` に従い同じ key で再送 |
| `internal_error` | 500 | ○ | server | 予期しないサーバーエラー。request_id で追う |
| `service_unavailable` | 503 | ○ | server | 依存障害。同じ Idempotency-Key で再試行 |

## 3. 原則

- **越境は 404 に統一。** 他 tenant の資源は、存在しない資源と同じ `not_found` の本文・status を返し、
  存在や tenant を明かさない。403 は同一 tenant 内の権限不足・自己承認（Control API）だけ。
- **未承認は 409。** 承認されていない snapshot からの push は `approval_required`、改訂で
  置き換わった snapshot は `snapshot_superseded`、保存 hash と違えば `snapshot_hash_mismatch`。
- **上限超過は 413。** `details.limit`・`max`・`actual` を返す。対象の一覧は
  [limits.v1.json](limits.v1.json)。
- **検証失敗は key を消費しない。** 4xx で job を作らなかった Idempotency-Key は予約されない
  （[idempotency.md](idempotency.md)）。ただし、いったん受理した job の key は常に既存 job を返す。
- **秘密値を出さない。** `message`・`details`・audit・ログに secret・token・provider の生応答・
  他 tenant のデータを含めない。取得できる秘密のエンドポイントは無い。

## 4. OpenAPI との対応

- 各エラー応答（`components.responses.*`）は `x-error-codes` に取り得るコードを列挙し、
  `examples` の envelope はコード表の HTTP status と一致する。
- `test_openapi_contract.py` が、全ての example の schema 検証、`x-error-codes` と
  `errors.v1.json` の HTTP status の一致、`push_api` の全コードが OpenAPI のどこかに
  現れること、Push API に 403 が無いことを確かめる。
- `test_auth_rejections.py` が、全コードから作った envelope が schema に通ることと、
  `auth_cases.json` の拒否ケースが OpenAPI の操作・status・コードに対応することを確かめる。
