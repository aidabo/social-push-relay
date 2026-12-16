# snapshot hash・承認・再承認 — Push API v1

- 関連: [openapi.v1.yaml](openapi.v1.yaml)・[content-bundle-v1.md](content-bundle-v1.md)・[media.md](media.md)・[errors.md](errors.md)
- 正本の test vector: `tests/contract/fixtures/snapshot_hash_vectors.json`

## 1. snapshot とは

`POST /v1/bundles`（初回・revision 1）と `POST /v1/bundles/{bundle_id}/revisions`
（revision 2 以降）は、検証済みの ContentBundle と `targets` から **変更できない snapshot** を
作る。snapshot は次を持つ（OpenAPI `components.schemas.Snapshot`）。

| 項目 | 意味 |
|---|---|
| `snapshot_id` | snapshot の ID（`snp_*`） |
| `bundle_id` | 論理 bundle の ID（`bdl_*`）。revision を重ねる単位 |
| `revision` | 1 から始まる改訂番号 |
| `snapshot_hash` | 下のアルゴリズムで計算する `sha256:<64hex>`。**snapshot の間は不変** |
| `snapshot_schema_version` | `"1.0"`（ハッシュ文書の版） |
| `approval_status` | `pending` / `approved` / `rejected` / `superseded` |
| `approval_id` | 承認が発行されたときの ID（`apr_*`）。承認済みなら付く |
| `targets` | channel と宛先 account（`{channel, account_id}`）。1 channel 1 件まで |
| `media` | 同じ tenant の media を解決した `{media_id, kind, content_type, byte_size, sha256}`（`media_id` 順） |
| `bundle` | 検証・正規化した ContentBundle |
| `created_at` | 作成時刻 |

## 2. snapshot hash のアルゴリズム（規範）

```
snapshot_document = {
  "snapshot_schema_version": "1.0",
  "bundle": <ContentBundle v1（検証済みのまま）>,
  "media": [ {media_id, kind, content_type, byte_size, sha256}, ... ],  // media_id の昇順
  "targets": [ {channel, account_id}, ... ]                            // (channel, account_id) の昇順
}

snapshot_hash = "sha256:" + hex(
  SHA-256( UTF8("social-push-relay/snapshot/v1\n") || UTF8(canonical_json(snapshot_document)) )
)
```

- `canonical_json`: JSON の正規化（RFC 8785 JCS のサブセット）。オブジェクトのキーを
  コードポイント順に並べ、空白を入れず、UTF-8 で表現する（`ensure_ascii` しない）。
  v1 のハッシュ対象に浮動小数は現れない。**オブジェクトのキーは ASCII に限る**
  （スキーマの `additionalProperties: false` により非 ASCII のキーは検証で拒否される。
  実装が直接ハッシュを計算する場合も、非 ASCII のキーがあればハッシュを作らず
  422 `validation_error` にする。Python のコードポイント順と JS の UTF-16 順が BMP 外で
  ずれる余地を残さないため）。
- 文字列は **そのまま** 使う（trim・Unicode 正規化をしない）。改行者が同じ文字列を送れば同じ。
- 配列の順序は保つ（`bundle.media`・`links`・`channel_overrides.*.media_ids` の順序は意味を持つ）。
  `targets` と解決済み `media` はハッシュ前に上のように整列する（入力順に依存しない）。
- **ハッシュに含めないもの**: `snapshot_id`・`bundle_id`・`revision`・`created_at`・
  `approval_status`・`approval_id`。サーバーが付ける ID や時刻、承認状態は含めないので、
  同じ内容・media bytes・宛先なら同じ hash になる（同じ内容の revision は hash が同じだが、
  後述のとおり承認はやり直し）。
- ハッシュ対象（= 承認が束縛するもの）:
  - ContentBundle の本文・title・locale・links・media の参照と順序・alt/caption・channel override
  - 解決した media の **bytes の sha256**・byte_size・content_type・kind
  - 宛先の channel と account_id
- test vector（`snapshot_hash_vectors.json`）は、bundle・targets・resolved media と期待 hash、
  期待 canonical JSON を持つ。`test_snapshot_approval.py` が同じ値を再現し、どの束縛項目を
  変えても hash が変わること、オブジェクトのキー順や targets の入力順では変わらないこと、
  サーバー ID・時刻が hash に含まれないことを確かめる。vector の hash は Python の
  `json.dumps` と Node の `JSON.stringify`（キーを再帰的にソート）の両方で一致を確認済み。

## 3. 承認状態と不変性

### 3.1 状態

- `pending`: 作成・改訂した直後。まだ承認されていない。
- `approved`: Control Plane（Owner / Administrator / Super Editor。同一 tenant。作成者本人の
  自己承認は不可・403 `self_approval_forbidden` は Control API のコード）が承認した。承認は
  `approval_id`・actor・tenant・`snapshot_hash`（media bytes と宛先 account を含む）に束縛される。
  承認の操作・RBAC の詳細は `sns-relay-control-plane` が定める。
- `rejected`: Control Plane が `pending` の snapshot を拒否した。拒否された snapshot では
  job を作れない（**409 `approval_required`**、`details.approval_status = "rejected"`）。
  Control Plane は同じ snapshot に対して新しい `approval_id` で fresh approval を
  出し直すことも、新しい revision を作ることもできる（fresh approval は `pending`・
  `rejected`・`approved` の snapshot に出せる。`superseded` には出せない）。
- `superseded`: 同じ bundle の新しい revision が作られ、置き換えられた。新しい job には使えない。
  内容と `snapshot_hash` は変わらないまま、状態だけが `superseded` になる。

### 3.2 承認済み snapshot の不変性

- snapshot の内容（`bundle`・`media`・`targets`）と `snapshot_hash` は、承認後も pending の間も
  変わらない。**直接の変更は受け付けない**: `PATCH /v1/snapshots/{snapshot_id}` は常に
  **409 `snapshot_immutable`**（同じ bytes を送っても拒否）。
- 内容を変えるには `POST /v1/bundles/{bundle_id}/revisions` で **新しい revision** を作る。
  - 新しい `snapshot_id`・`snapshot_hash`（内容・media bytes・宛先が変われば必ず変わる）・
    `revision + 1` が作られ、`approval_status` は **`pending`** に戻る。以前の承認は引き継がない。
  - 以前の snapshot のうち `approved` / `pending` だったものは `superseded` になる
    （`snapshot_hash` と内容は不変のまま）。`superseded` の snapshot からの新しい job 作成は
    **409 `snapshot_superseded`**。
  - 同じ内容の revision は `snapshot_hash` が同じになるが、状態は `pending` なので
    **再承認が必要**（新しい `approval_id`）。
- **media bytes の変更**: media は不変で、bytes が変われば新しい media の digest になる。
  bundle が参照する media の sha256 が変われば `snapshot_hash` が変わり、revision は
  `pending`・再承認になる。同じ URL・同じ key でも fresh approval なしには実行できない。
- **宛先 account の変更**: `targets` は `snapshot_hash` に含まれるので、宛先を変えると
  hash が変わり revision は `pending`・再承認になる。

### 3.3 承認と job 作成の結び付き

- `POST /v1/jobs` は `snapshot_id` と `snapshot_hash` だけを受け取る（宛先は snapshot/承認に
  束縛済み。本文で targets や media を差し替えない）。
- 作成時の検査（順序）:
  1. `snapshot_id` が同じ tenant に存在しない／他 tenant → **404 `not_found`**
  2. 提示した `snapshot_hash` が保存値と違う → **409 `snapshot_hash_mismatch`**
  3. 同じ `Idempotency-Key` が既にある → 同一 payload なら既存 job を返す。違うなら
     **409 `idempotency_key_conflict`**（[idempotency.md](idempotency.md)）
  4. `superseded` → **409 `snapshot_superseded`**
  5. `approved` でない（`pending` / `rejected`）・`approval_id` なし → **409 `approval_required`**
  6. 同じ `(tenant_id, approval_id, channel)` の child job が既にある → **409 `approval_already_used`**
  7. parent job と channel ごとの child job を作る（同じ DB トランザクションで outbox も記録）
- child job は `(tenant_id, approval_id, channel)` で一意（ADR D4）。**同じ承認から同じ channel の
  job を 2 つ作らない**。失敗・unknown のあとに再送するときは、新しい `approval_id`（fresh approval）
  と新しい `Idempotency-Key` が必要。新しい承認は同じ snapshot に対しても発行でき、その場合
  新しい `approval_id` で子 job を作れる（古い child は結果を保持したまま）。
- 1 つの channel の失敗・unknown は他の channel の成功を取り消さない（child ごとに状態を持つ）。
  parent job の `status` の集約規則（`partially_succeeded` を含む）は
  [job-status.md](job-status.md) が定める。`unknown` は自動再投稿しない
  （[idempotency.md](idempotency.md)・`sns-relay-runner`）。

## 4. 試験

- `tests/contract/test_snapshot_approval.py`:
  - `snapshot_hash_vectors.json` の再現と canonical 性（キー順・targets 順・ID/時刻を含めない）
  - 束縛項目（body・locale・override・link・media の順序・media の digest/bytes・宛先 account・
    target 集合）を変えると hash が変わること
  - 承認済み snapshot の hash 不変・PATCH が 409 `snapshot_immutable`・未承認の push が
    409 `approval_required`・rejected の snapshot は push 不可で fresh approval を出し直せること・
    revision で旧 snapshot が `superseded`（hash 不変）になり新 snapshot が `pending` で
    再承認が必要なこと・`snapshot_superseded`・media bytes 変更／宛先変更で再承認になること・
    自己承認 403・非 ASCII キーの拒否
- `tests/contract/test_openapi_contract.py`: Snapshot / revision / PATCH の応答と説明、
  `snapshot_schema_version` の固定、`approval_already_used` 等のエラーコード。
