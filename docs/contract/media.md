# media の upload・取得・認証 — Push API v1

- 関連: [openapi.v1.yaml](openapi.v1.yaml)・[limits.v1.json](limits.v1.json)・[errors.md](errors.md)・[snapshot-approval.md](snapshot-approval.md)

## 1. 考え方

- ContentBundle の画像・動画は **tenant が upload した media の `media_id`** だけで参照する。
  外部 URL は受け付けない（Relay が任意の URL を取りに行かない = SSRF 防止・media auth の回避防止）。
- media の bytes は **tenant ごとに分離**し、公開 URL や恒久的な署名 URL を発行しない。
  取得は認証された API だけで行う。media の digest は snapshot hash に含まれ、bytes が
  変わると新しい snapshot・再承認が必要になる（[snapshot-approval.md](snapshot-approval.md)）。
- media の bytes / metadata は同じ tenant の中だけで参照できる。他 tenant の `media_id` は
  存在しないものと同じ **404 `not_found`**。

## 2. 流れ

```mermaid
sequenceDiagram
  participant C as consumer
  participant API as Push API
  C->>API: POST /v1/media/uploads {kind, content_type, byte_size, sha256}（clientCredential）
  API-->>C: 201 {media_id, upload_id, upload_url, upload_token, expires_at, status: pending_upload}
  C->>API: PUT /v1/media/uploads/{upload_id}（uploadToken・Content-Type・Content-Length・bytes）
  API->>API: content_type・bytes・sha256 を宣言と照合
  API-->>C: 200 MediaObject {status: ready, ...}
  C->>API: POST /v1/bundles {bundle: {media: [{media_id, kind}]}, targets}
  API-->>C: 201 Snapshot（解決した media の sha256 / byte_size を含む）
  C->>API: GET /v1/media/{media_id}/content（clientCredential）で同じ tenant の bytes を取得（consumer / 承認者用）
```

### 2.1 upload session の宣言 — `POST /v1/media/uploads`

- 認証: `clientCredential`（tenant の access token）。
- 本文: `{ "kind": "image" | "video", "content_type": "...", "byte_size": N, "sha256": "sha256:<64hex>" }`。
- `content_type` は kind に合うものだけ（下の表）。違えば **422 `unsupported_media_type`**。
- `byte_size` が kind の上限を超えれば **413 `media_too_large`**（`details.limit` = `media.image.max_bytes` など）。
- 応答（201）: `media_id`・`upload_id`・`upload_url`・`upload_token`・`expires_at`・
  `status: pending_upload`・宣言値。upload session の TTL は最大 **600 秒**
  （`auth.upload_token_max_ttl_seconds`）。expire 後は **410 `upload_expired`**。

### 2.2 bytes の送信 — `PUT /v1/media/uploads/{upload_id}`

- 認証: `uploadToken`（`Authorization: Bearer <upload_token>`）。client access token ではない。
  upload token は tenant・`upload_id`・`media_id`・`kind`・`content_type`・`byte_size`・`sha256`・
  `expires_at` に束縛された単回の capability。ログに出さない。
- `Content-Type` と `Content-Length` は必須で、宣言と一致しなければならない。
- 検証とエラー:
  - `Content-Type` が宣言・kind と違う → **422 `unsupported_media_type`**
  - 実際の bytes が kind の上限超え → **413 `media_too_large`**
  - 実際の bytes が宣言 `byte_size` と違う → **422 `media_size_mismatch`**
  - 実際の bytes の sha256 が宣言と違う → **422 `media_digest_mismatch`**
  - 使用済みの upload に再送 → **409 `upload_already_completed`**
  - upload token の期限切れ・不正 → **401 `unauthenticated`**、別 `upload_id` に使う → **404 `not_found`**
  - session の期限切れ → **410 `upload_expired`**
- 成功（200）で status が `ready` になり、bundle から参照できる。width / height / duration_ms は
  分かれば返す（任意）。

### 2.3 metadata と bytes の取得

- `GET /v1/media/{media_id}`（`clientCredential`）: metadata（kind・content_type・byte_size・sha256・
  status・任意の width/height/duration_ms・created_at）。他 tenant は 404。
- `GET /v1/media/{media_id}/content`（`clientCredential`）: bytes を返す。応答は
  `Cache-Control: private, no-store`・`X-Content-Type-Options: nosniff`・`ETag`（media の sha256）を
  付け、公開キャッシュさせない。他 tenant は 404。公開・恒久 URL は発行しない。
- adapter が provider に渡すときの取得は Relay の内部経路（Runner → adapter）で行い、
  外部公開の URL を経由しない。

## 3. 上限と種類

正本は [limits.v1.json](limits.v1.json) の `media`・`content_bundle`。JSON Schema / OpenAPI の
enum と maximum はこの値と一致する（テストで照合）。

| kind | content_type | 1 件の上限 |
|---|---|---:|
| image | `image/jpeg`・`image/png`・`image/webp` | 10 MiB（10,485,760 bytes） |
| video | `video/mp4`・`video/webm` | 100 MiB（104,857,600 bytes） |

bundle 側の制限: media 最大 10 件・動画最大 4 件・bundle の media 合計最大 120 MiB・
`alt_text` 500 文字・`caption` 1,000 文字。詳細は [content-bundle-v1.md](content-bundle-v1.md)。

## 4. media auth のまとめ

| 操作 | 認証 | 越境・不正時 |
|---|---|---|
| upload session 作成・media metadata・media bytes 取得 | `clientCredential`（tenant の短命 token） | 認証なし 401 `unauthenticated`、他 tenant の media は 404 `not_found` |
| upload bytes の PUT | `uploadToken`（単回・最大 600 秒・宣言値に束縛） | 不正・期限切れ 401、別 upload 404、再送 409 `upload_already_completed` |
| bundle からの media 参照 | `clientCredential`（bundle 作成時） | 他 tenant／不存在 404、not ready 422 `media_not_ready` |
| bytes の変更 | media は不変。bytes が変われば新しい media と新しい snapshot hash | 同じ承認では再送できない（再承認が必要） |

## 5. 試験

- `tests/contract/test_media_contract.py`: upload 宣言・bytes 検証・上限・content type・
  upload token（単回・期限・別 upload）・取得応答の headers・外部 URL を受け付けないこと・
  OpenAPI の security と TTL の記述を確かめる。
- `tests/contract/test_content_bundle_schema.py`: media の参照（他 tenant 404・not ready 422・
  kind 不一致・件数・合計 bytes・重複・外部 URL 項目の拒否）。
- `tests/contract/test_snapshot_approval.py`: media bytes の変更が snapshot hash を変え、
  再承認を要求することを確かめる。
