# 認証・tenant 境界・拒否の表 — Push API v1

- 関連: [openapi.v1.yaml](openapi.v1.yaml)・[errors.md](errors.md)・[architecture.md §4](../architecture.md#4-信頼境界と-tenant_id-の強制)

## 1. tenant-scoped client credential

- consumer（jichitai・estate・他システム）は **tenant ごとの client credential**
  （`client_id` + `client_secret`）を持つ。1 つの共有 key を複数 tenant で使わない
  （ADR D3）。
- `client_secret` は Relay の secret store（または安全な環境設定）に **hash で保存**し、
  画面・API 応答・ログ・audit・ContentBundle・Git に出さない。値の出力は名前と有無だけにする。
- credential は tenant に紐づき、`tenant_id` は **認証結果から導出**する。リクエスト本文・
  クエリ・ヘッダの `tenant_id` は使わない。本文に `tenant_id` / `actor_id` があれば
  **422 `identity_field_forbidden`** で拒否する。
- rotation・失効・削除: 新しい `client_secret` を発行して短い期間だけ新旧併存させ、
  古い secret を失効させる。無効化・削除した client の token 発行は **401 `invalid_client`**、
  すでに発行した access token は期限（最大 900 秒）までで失効する。緊急時は token を
  revoke できる（revoke 済み token は **401 `unauthenticated`**）。

## 2. access token の発行と提示

`POST /v1/auth/token`（この 1 つだけが認証なしで呼べる。TLS 必須）

```json
{ "client_id": "jichitai-prod", "client_secret": "..." }
```

```json
{ "access_token": "eyJ...", "token_type": "Bearer", "expires_in": 900 }
```

- `expires_in` は 1〜900 秒（`limits.v1.json` の `auth.access_token_max_ttl_seconds`）。
- token は署名付き JWT。claim に `iss`・`aud`（Push API）・`sub`（client_id）・
  `tid`（tenant。認証結果から設定）・`scope`・`iat`・`exp`・`jti` を持つ。
- 保護されたすべてのエンドポイントは `Authorization: Bearer <access_token>` を要求する
  （OpenAPI の `securitySchemes.clientCredential`・全体の `security`）。
- 認証なし・形式不正・署名不正・期限切れ・失効・audience 違いは **401 `unauthenticated`**。
- token 発行の失敗は **401 `invalid_client`**（client の存在・無効を区別して明かさない）。

## 3. 越境の拒否（404 に統一）

- 他 tenant の資源（media・bundle・snapshot・job）への取得・改訂・承認・status 参照・
  push は、存在しない資源と同じ **404 `not_found`** で拒否する。403 にしない
  （存在を明かさない。architecture §4.1）。
- 例: tenant B の token で tenant A の `media_id` を `GET /v1/media/{media_id}` すると 404。
  tenant B の bundle が tenant A の `media_id` を参照すると `POST /v1/bundles` が 404。
- tenant の判定は API の入口から DB・Queue・Runner・audit まで同じ `tenant_id` を使う
  （architecture B3〜B8）。テストは OpenAPI の 404 と参照モデルの 404 を確かめる。

## 4. upload token（media の PUT だけ）

- `PUT /v1/media/uploads/{upload_id}` は client access token ではなく、
  `POST /v1/media/uploads` が返す **単回・短命の upload token** を Bearer で使う
  （OpenAPI `securitySchemes.uploadToken`）。
- upload token は tenant・`upload_id`・`media_id`・`kind`・`content_type`・`byte_size`・
  `sha256` に束縛し、TTL は最大 600 秒（`auth.upload_token_max_ttl_seconds`）・1 回だけ。
- 他の `upload_id` に使うと **404 `not_found`**、期限切れ・不正は **401 `unauthenticated`**、
  使用済みの再送は **409 `upload_already_completed`**。upload session 自体の期限切れは
  **410 `upload_expired`**。詳細は [media.md](media.md)。

## 5. 拒否の表

| 状況 | HTTP | code | テストケース |
|---|---|---|---|
| Authorization なし・形式不正 | 401 | `unauthenticated` | CT-AUTH-01a / 01b |
| access token 期限切れ・失効・不正 | 401 | `unauthenticated` | CT-AUTH-01c |
| client secret 違い・無効 client | 401 | `invalid_client` | CT-AUTH-01d |
| 他 tenant の media metadata / content | 404 | `not_found` | CT-AUTH-02a / 02b |
| 他 tenant の bundle / revision / snapshot / job | 404 | `not_found` | CT-AUTH-02c〜02f |
| bundle が他 tenant の media を参照 | 404 | `not_found` | CT-AUTH-02g |
| 本文の `tenant_id` / `actor_id`（なりすまし） | 422 | `identity_field_forbidden` | CT-AUTH-03a / 03b |
| 未承認 snapshot で push | 409 | `approval_required` | CT-NEG-01 |
| 改訂で superseded になった snapshot で push | 409 | `snapshot_superseded` | CT-NEG-02 |
| `snapshot_hash` が保存値と違う | 409 | `snapshot_hash_mismatch` | CT-NEG-03 |
| upload token を別 upload に使用 | 404 | `not_found` | CT-NEG-04 |
| upload token 期限切れ | 401 | `unauthenticated` | CT-NEG-05 |
| upload 使用済みの再送 | 409 | `upload_already_completed` | CT-NEG-06 |
| 同じ承認で別 channel/再送（子 job 一意制約） | 409 | `approval_already_used` | `test_idempotency.py` |
| 同一 tenant の権限不足・自己承認（Control API） | 403 | `forbidden_role` / `self_approval_forbidden` | Control API（`sns-relay-control-plane`）。Push API の OpenAPI には 403 を置かない |

- **403 は同一 tenant 内の権限不足・自己承認（Control API）専用**。越境は 404 に統一する。
- 秘密値の取得を目的にしたエンドポイントは無い。応答 schema と audit に秘密値・他 tenant の
  内容を出さない（`test_openapi_contract.py`・`test_auth_rejections.py`）。

## 6. 試験

- `tests/contract/test_auth_rejections.py`: `auth_cases.json` の全ケースが OpenAPI の
  operation と応答 status・`x-error-codes`・エラーコード表に存在すること、参照モデル
  （`AuthModel`・`BundleStore`・`JobService`）が 401 / 404 / 409 / 422 を返すこと、
  なりすまし identity を拒否することを確かめる。
- `tests/contract/test_openapi_contract.py`: 認証スキーム、全 operation の security、
  403 を Push API に置かないこと、404 が他 tenant と区別できない説明を持つことを確かめる。
