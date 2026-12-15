# idempotency 契約 — Push API v1

- 関連: [openapi.v1.yaml](openapi.v1.yaml) の `createJob`・[snapshot-approval.md](snapshot-approval.md)・[errors.md](errors.md)
- 正本の規則: architecture §4.2・ADR D4。この文書が応答の詳細を確定する。

## 1. key と payload の同一性

- `POST /v1/jobs` は `Idempotency-Key` ヘッダを必須にする。長さ 1〜128、文字は
  `[A-Za-z0-9._:-]`（`limits.v1.json` の `idempotency_key`）。無い・不正なら
  **422 `validation_error`**（`details.field = "Idempotency-Key"`）。
- key は **tenant 単位で一意**: 一意制約は `(tenant_id, idempotency_key)`。
  別 tenant の同じ文字列の key は無関係（互いに影響しない）。
- 同じ key の payload が同じかは **fingerprint = `snapshot_hash`** で比べる。
  `snapshot_hash` は ContentBundle の内容・media bytes の digest・宛先 targets をすべて束縛する
  （[snapshot-approval.md](snapshot-approval.md)）。`createJob` の本文は `snapshot_id` と
  `snapshot_hash` だけなので、payload 違い = `snapshot_hash` 違い（本文・media・宛先 channel/account）である。
- key と fingerprint・job は **同じ DB トランザクション**で保存する（job・child・outbox と
  原子的）。commit 後に応答が届かなくても、同じ key の再送で既存 job を見つけられる。
- 同時に同じ key が届いても、一意制約で 1 本だけが job を作る。負けた側は同じ fingerprint なら
  既存 job を返し、違えば 409 `idempotency_key_conflict` を返す。

## 2. 同じ key の再送の規則（表）

| 同じ key の再送 | 結果 |
|---|---|
| 同じ payload（同じ `snapshot_hash`）・処理中（job が `pending` / `running`） | 新規作成しない。**既存 job を現在の状態のまま返す**（202・`Idempotency-Replayed: true`）。child・outbox を増やさない |
| 同じ payload・成功済み（`succeeded`） | 既存 job の結果を返す。**再実行しない** |
| 同じ payload・失敗後（`failed`） | 既存 job の失敗結果を返す。**自動で再試行しない**。同じ key では常に既存 job のまま |
| 同じ payload・外部状態不明（`unknown`） | 既存 job の `unknown` を返す。**自動再投稿しない**。解決は provider 照会か許可された運用者の手動解決（`sns-relay-runner`・`verification-matrix.md` AC-20/21） |
| 同じ payload・期限切れ／キャンセル（`expired` / `canceled`） | 既存 job を返す。再実行しない |
| 違う payload（`snapshot_hash` が違う = 本文・media bytes・宛先のいずれかが違う） | **409 `idempotency_key_conflict`**。新しい job を作らない。既存 key の記録は変えない。別内容を送るには新しい key と fresh approval（新しい `approval_id`）が要る |
| 別 tenant で同じ key | 無関係。その tenant の key として独立に扱う |

- 応答は 202 `Job`。新規作成のとき `Idempotency-Replayed: false`、既存 job の再送のとき
  `Idempotency-Replayed: true`。本文は既存 job の **現在** の状態・結果（child の状態、
  外部 ID/URL、error、attempts を含む）。parent の `status` の集約（`partially_succeeded`・
  `unknown` を含む）は [job-status.md](job-status.md)。
- **一度受理した job の key は、その後の承認状態に左右されず既存 job を返す**。たとえば job を
  作った後に bundle を改訂して snapshot が `superseded` になっても、同じ key・同じ payload の
  再送は既存 job を返す（新規 job は作らない）。新しい revision を使うには新しい key が要る。

## 3. 失敗・unknown のあとの再送

- 同じ key を何度送っても、job は 1 つで状態は変わらない（処理は Runner の責務）。
- 失敗・unknown のあとに **利用者として再送したい** 場合は、同じ承認を再利用できない:
  child job は `(tenant_id, approval_id, channel)` で一意のため、新しい key でも同じ
  `approval_id` なら **409 `approval_already_used`**。
- 再送するには:
  1. 新しい承認を得る（同じ snapshot に対して新しい `approval_id` を発行。または内容を変えるなら
     revision を作り fresh approval を得る）
  2. 新しい `Idempotency-Key` で `POST /v1/jobs`
  → 新しい parent/child job が作られ、すべて audit に残る。`unknown` でも「自動再投稿」はせず、
  この明示的な新しい承認＋新しい key の操作として行う。
- 失敗した job の内部 retry は Runner が同じ child job の中で行う（`sns-relay-runner`）。
  `POST /v1/jobs` の再送は Runner の retry ではない。

## 4. 失敗したリクエストと key の予約

- 認証 401・検証 422・404・413・snapshot hash 不一致 409・idempotency conflict 409 などで
  **job を作らなかったリクエストは key を予約しない**。修正した payload で同じ key を使ってよい
  （既に同じ key で受理済みの job がある場合は table のとおり既存 job を返す／違う payload なら 409）。
- 空の key・不正な文字・長すぎる key は 422 で、key として記録しない。
- 429 `rate_limited`・500/503 は受理前の失敗なので、`Retry-After` や待機のあと同じ key・
  同じ payload で再送してよい（受理済みなら既存 job、未受理なら新規作成）。

## 5. 実装への要求（契約として）

- `idempotency` の一意制約 `(tenant_id, idempotency_key)` と、job・child・outbox・
  idempotency 記録の同一トランザクション書き込み。
- 比較は保存した fingerprint（`snapshot_hash`）と現在のリクエストの `snapshot_hash`。
  違えば 409 `idempotency_key_conflict` を返し、既存 job の状態・audit を変えない。
- 既存 job を返すとき、新しい child job・outbox・Runner への配送を作らない。
- 応答に秘密値・他 tenant の情報を入れない（`errors.md`）。

## 6. 試験

`tests/contract/test_idempotency.py` が次を確かめる。

- key 欠落・空・長すぎ・不正文字 → 422 `validation_error`
- 処理中（pending / running）の同じ key 再送 → 同じ job id・現在の状態・child 増えず・
  `replayed: true`
- `succeeded` / `failed` / `unknown` の後の再送 → 同じ job id・状態・attempts のまま・
  再実行も新 job も作らない（`unknown` は自動再投稿しない）
- 同じ承認のまま新しい key → 409 `approval_already_used`。新しい `approval_id` + 新しい key で新規 job
- 同じ key で本文・宛先 account・media digest を変えた場合 → 409 `idempotency_key_conflict`、
  job は増えない
- hash 不一致・検証エラーで失敗した key は予約されず、修正後の正しいリクエストで使える
- `(tenant_id, key)` が tenant 単位で独立で、他 tenant の snapshot/job は 404 `not_found`
- commit 後に応答を失った想定の再送 → 同じ job id・`replayed: true`・job は 1 件
- 部分成功（ある channel は `succeeded`、別は `unknown`）が既存 job の再送で保持されること
