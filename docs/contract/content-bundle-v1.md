# ContentBundle v1 — 項目・上限・検証

- schema の正本: [content-bundle.v1.schema.json](content-bundle.v1.schema.json)（JSON Schema Draft 2020-12）
- 上限の正本: [limits.v1.json](limits.v1.json) の `content_bundle`・`media`・`targets`
- 関連: [media.md](media.md)・[snapshot-approval.md](snapshot-approval.md)・[errors.md](errors.md)

## 1. 形

```json
{
  "schema_version": "1.0",
  "locale": "ja",
  "title": "任意の見出し",
  "body": "本文",
  "links": [{ "url": "https://example.org/notice", "label": "詳細" }],
  "media": [
    { "media_id": "med_image_0001", "kind": "image", "alt_text": "会場の写真" }
  ],
  "channel_overrides": {
    "instagram": { "body": "短い案内", "media_ids": ["med_image_0001"] }
  }
}
```

- 未知の項目は許可しない（`additionalProperties: false`）。`tenant_id` / `actor_id` などの
  identity 項目は受け付けず、送られたら **422 `identity_field_forbidden`**。
- 任意項目は省略する。`null` は使わない。

| 項目 | 必須 | 内容 |
|---|---|---|
| `schema_version` | ○ | `"1.0"` 固定。未知の版は **422 `unsupported_schema_version`** |
| `locale` | ○ | BCP 47 の言語タグ（language + 任意の script / region / variant / singleton extension / private use）。最大 35 文字。例: 受け付ける `ja`・`en`・`zh-CN`・`zh-Hans-CN`・`en-u-ca-gregory`・`ja-JP-u-ca-japanese`・`de-CH-1996`・`es-419`・`x-private`、拒否する `日本語`・`en_US`・`a`・`en-`・`en-u`（extension singleton に子タグなし）。grandfathered の不規則タグは対象外 |
| `title` | | 任意の見出し。1〜200 文字、空白だけは不可 |
| `body` | ○ | 本文。1〜5,000 文字（Unicode コードポイント数）。空白だけは不可 |
| `links` | | HTTPS のリンク配列（最大 5 件・順序を保つ）。`url` は `https://` 必須・最大 2,048 文字、`label` は任意で最大 100 文字 |
| `media` | | 画像・動画の参照配列（最大 10 件・順序を保つ）。詳細は下と [media.md](media.md) |
| `channel_overrides` | | channel ごとの上書き。キーは `instagram`・`facebook_page`・`red` の 3 つだけ |

### `media[]`

- `media_id`（必須）: 先に upload して `ready` になった、**同じ tenant の** media を参照する。
  `kind` は `image` または `video`（必須）。`alt_text`（最大 500 文字）・`caption`（最大 1,000 文字）は任意。
- **外部 URL（`url` / `source_url` など）は受け付けない。** Relay が任意の URL を取得しない
  （SSRF と media auth の回避を防ぐ）。media の取得・認証は [media.md](media.md)。
- `media_id` の重複は 422 `validation_error`。存在しない／他 tenant の `media_id` は
  **404 `not_found`**（区別しない）、同じ tenant でも `ready` でなければ
  **422 `media_not_ready`**。`kind` が media の実体と違えば 422 `validation_error`。

### `channel_overrides.<channel>`

- 指定できるのは `body`（1〜5,000 文字）・`title`（1〜200 文字）・`links`（最大 5 件）・
  `media_ids`（bundle の `media_id` から選び直す配列、最大 10 件・重複不可・空配列で media なし）。
- `media_ids` は `bundle.media` にある `media_id` の部分集合でなければならない（外れたら
  422 `validation_error`）。override で新しい media や外部 URL を足すことはできない。
- override は本文・見出し・リンク・media の選択と順序だけを変える。media の bytes・locale・
  targets は変えられない（それらを変えるときは新しい revision と再承認）。

## 2. サイズ上限

機械可読な正本は [limits.v1.json](limits.v1.json)。JSON Schema の `maxLength` /
`maxItems` / `maximum` はこの値と一致し、テストで照合する。上限超過は **413**
（`bundle_limit_exceeded` / `media_too_large` / `request_too_large`）で、`details` に
`limit`・`max`・`actual` を入れる（秘密値・他 tenant の情報は入れない）。

| 対象 | 上限 |
|---|---|
| HTTP リクエスト本文（JSON） | 256 KiB（262,144 bytes、media の bytes を除く） |
| `body` / override `body` | 5,000 文字 |
| `title` / override `title` | 200 文字 |
| `links` / override `links` | 5 件、URL 2,048 文字、label 100 文字 |
| `media` | 10 件（画像 10 件まで、動画 4 件まで） |
| `alt_text` / `caption` | 500 文字 / 1,000 文字 |
| 画像 1 件 | 10 MiB（10,485,760 bytes）、`image/jpeg`・`image/png`・`image/webp` |
| 動画 1 件 | 100 MiB（104,857,600 bytes）、`video/mp4`・`video/webm` |
| bundle の media 合計 | 120 MiB（125,829,120 bytes） |
| `targets` | 1〜3 件、同じ channel は 1 件まで（重複は 422 `validation_error`） |

## 3. JSON Schema で表せない規則（サーバーが検証する）

1. 画像・動画の件数（画像 ≤ 10・動画 ≤ 4）と合計 bytes（≤ 120 MiB）→ 413 `bundle_limit_exceeded`。
   `locale` は BCP 47 の拡張（`en-u-ca-gregory` のような 1 文字の singleton + 2〜8 文字の拡張子タグ）と
   private use（`x-...`）を含めて検証する。
2. `media_id` の重複 → 422 `validation_error`。
3. `media_id` の所有 tenant・存在 → 404 `not_found`、`status != ready` → 422 `media_not_ready`、
   `kind` の不一致 → 422 `validation_error`、許可されない `content_type` → 422 `unsupported_media_type`。
4. `channel_overrides.*.media_ids` が `bundle.media` の部分集合 → 422 `validation_error`。
5. `targets` で同じ channel が 2 つ以上 → 422 `validation_error`。
6. `tenant_id` / `actor_id`（入れ子を含む）→ 422 `identity_field_forbidden`。

schema 違反の status の割り当て: `maxLength`・`maxItems`・`maximum`（上限）→ **413**、
`schema_version` の不一致 → **422 `unsupported_schema_version`**、それ以外 → **422 `validation_error`**。
`MAX` 超過の詳細は `details.limit`（例: `content_bundle.body_max_chars`）で対象を返す。

## 4. 版と互換性

- v1 は `schema_version: "1.0"`。`/v1` のサーバーは `1.0` だけを受け付け、`1.1` や `2.0` は
  422 `unsupported_schema_version` にする（v1 の意味を変えないため）。
- 意味を変える変更は `/v2` と major の更新で行う。v1 の既存項目・エラーコード・上限は
  削除・改名しない。新しい channel や項目は、互換性を保てる場合だけ新しい minor として
  定義し、サーバーの対応状況を明記する。

## 5. 例と試験

- 正常例: `tests/contract/fixtures/valid_bundles.json`（日本語 Instagram・estate の複数 channel と override・
  英語の動画とリンク）。
- 拒否例: `tests/contract/fixtures/invalid_bundles.json` と `test_content_bundle_schema.py`
  （上限ちょうど／超過・blank・HTTP リンク・外部 URL の media・override の外れた media・
  重複 media・重複 target・他 tenant の media・not ready・版違い）。
- 上限と OpenAPI / JSON Schema の値が一致することは `test_limits_match_schema_and_openapi` で確かめる。
