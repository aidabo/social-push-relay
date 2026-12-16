# Queue と Push Job Runner — 状態遷移・retry・timeout・DLQ

- status: Proposed（2026-12-16、`sns-relay-runner`）
- 対象 plan: `plan-interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608`
- 関連: [architecture.md](architecture.md)・[job-status.md](contract/job-status.md)・
  [idempotency.md](contract/idempotency.md)・[errors.md](contract/errors.md)・
  [verification-matrix.md](verification-matrix.md)・[channel-go-no-go.md](channel-go-no-go.md)
- 参照実装・試験: `tests/runner/`（下の §9）

## 1. 責務と境界

Runner は、承認済み parent job の channel 別 child job を **Queue の wake-up をきっかけに**
実行し、結果を Push DB に記録する。Queue のメッセージは合図であり、状態の正本は DB。

| Runner が行う | Runner が行わない |
|---|---|
| Queue の wake-up を受けて DB から child job を claim する | 承認・snapshot 検証・job 作成（Push API / Control Plane の責務） |
| child job の状態遷移（§3）と parent の集約（`job-status.md`） | parent の状態を child と無関係に直接決める |
| channel 別 timeout・retry・backoff・rate limit・circuit breaker・DLQ | 期限切れの承認や未承認 job の実行 |
| secret store の参照を解決し、adapter 呼び出しの間だけメモリで渡す（ADR D5・B6） | 秘密値の保存・ログ出力・Queue／DB への記録 |
| 結果（外部 ID/URL・error・attempts・unknown_reason）と audit の記録 | 同じ child の自動再投稿（unknown のときは特に禁止） |
| provider 照会・手動解決の結果適用（許可された role のみ） | 再送の承認（新しい承認と新しい job は Control Plane / Push API が作る） |

- Queue のメッセージは `tenant_id` と `job_id` だけを持つ（秘密値なし。architecture B4）。
  `child_job_id` を含めてもよいが、**実行対象は必ず DB の状態から決める**（メッセージを信じない）。
- Queue は at-least-once で同じメッセージが複数回届きうる。claim は DB の条件付き UPDATE
  （lease の取得）で行い、二重実行しない（§2・§6）。
- tenant_id はメッセージと DB の job を照合し、不一致・tenant 外は実行せず audit に残す
  （architecture B5・AC-03）。
- adapter へは宛先 account が同じ tenant に属し、credential 参照が tenant/account に紐づくことを
  確かめてから渡す（B6）。credential 解決に失敗したら `failed`（値は出さない）。

## 2. Queue と worker

### 2.1 配送と起床

1. API は job・child・outbox を**同一トランザクション**で書き、Outbox dispatcher が未配送の
   outbox を Queue へ配送する（architecture §1・§4 B4）。
2. Queue が止まっていても API の成功応答は保たれ、再起動後に未配送分が再配送される
   （queue commit 後に child が未配送のクラッシュは再配送で回復する。AC-20 前者）。
3. worker は wake-up を受けたら `tenant_id` + `job_id` で DB の job と child を読む。
   実行対象は `status` が `pending`、または `running` で retry 待ち（`next_attempt_at <= now`）の
   child で、lease が空いているものだけ。

### 2.2 claim と lease

- claim は DB の条件付き UPDATE（compare-and-set）:
  `WHERE tenant_id = ? AND child_job_id = ? AND lease_owner IS NULL`（または lease 期限切れ）で
  `lease_owner`・`lease_expires_at` を立てる。取れた worker だけが実行する。
- worker は実行中に lease を heartbeat で延長する。lease の既定は
  `lease_seconds = response_timeout_seconds + 30`（§4 の表）で、channel ごとに設定できる。
- worker が落ちて lease が期限切れになったときは、**provider へ送った記録（dispatch 開始の
  印）があるか**で扱いを分ける（§5.2・§7）:
  - dispatch の印が無い → 外部に投稿していないので claim を解放して再実行してよい。
  - dispatch の印がある → 外部の状態が不明なので **`unknown`**。自動再投稿しない。
- 同じ child に対して同時に走れる worker は 1 つだけ（lease と条件付き UPDATE）。
  attempts と `attempt_id` は DB で採番し、実行前に dispatch 記録をコミットしてから adapter を呼ぶ。

### 2.3 wake-up の重複・順序

- 同じ wake-up が複数回届いても、claim に負けた worker は何もしない。状態変化は 1 回だけ。
- outbox の順序は保証しない。child は独立に実行でき、parent の状態は child の状態から決まる。
- Queue の停止・遅延は job の状態を変えない（child は `pending` のまま。deadline 超過は §4.1）。

## 3. child job の状態遷移

状態は `pending`・`running`・`succeeded`・`failed`・`expired`・`canceled`・`unknown` の 7 つ
（`job-status.md` §1）。`partially_succeeded` は parent 専用で child では使わない。

### 3.1 遷移表

| from | to | 条件 | 主な記録 |
|---|---|---|---|
| `pending` | `running` | worker が claim し、実行の順番が来た（retry も `running` のまま §3.2） | `attempts` を実行開始時に +1、`attempt_id`、dispatch 印 |
| `pending` | `canceled` | 実行前（provider へ未送信）にキャンセルされた | 操作者・理由・時刻 |
| `pending` | `expired` | 実行前に job の期限（§4.1）を過ぎた | `expired_at` |
| `running` | `succeeded` | provider が受理し、外部 ID/URL を記録できた | `external_id`・`external_url`・`attempts` |
| `running` | `failed` | provider の恒久的な拒否、または retry 上限超過 | `error`（安全な code・message）、`attempts`、DLQ |
| `running` | `unknown` | 送信後に結果が確定できない（timeout・切断・曖昧な応答・クラッシュ） | `unknown_reason`、`attempts` |
| `running` | `running` | retry 可能な失敗で backoff 待ちに入る（§3.2） | `next_attempt_at`、`error`、`attempts`（状態は in-progress のまま） |
| `running` | `canceled` | **provider へ未送信**（retry の待機中など）に限る | 操作者・理由・時刻 |
| `running` | `expired` | **provider へ未送信**で期限を過ぎた（retry 待ちのまま期限切れ） | `expired_at` |
| `unknown` | `succeeded` | provider 照会で投稿を確認できた（許可された運用者・証跡付き） | `external_id`・`external_url`、resolver・時刻 |
| `unknown` | `failed` | provider 照会／証跡で「投稿されていない」と確定した | `error`、resolver・時刻 |

- **終端状態**は `succeeded`・`failed`・`expired`・`canceled`。`unknown` は terminal しない
  （照会・手動解決で `succeeded`/`failed` にだけ移る）。
- `succeeded` から他状態へ、`failed`・`expired`・`canceled` から他状態へは自動でも手動でも
  移らない。再送は new approval + new idempotency key の**新しい job** で行う
  （`idempotency.md` §3）。
- 状態遷移と結果記録は同じ DB トランザクションで行い、**child が終端・unknown になった瞬間に
  parent の状態を再集約**して保存する（§3.3）。1 つの channel の失敗・unknown は他の channel の
  成功を消さず、他の channel をキャンセルしない（AC-06・AC-09）。
- `unknown` から `running`/`pending` への遷移は**存在しない**（自動再投稿の禁止。AC-07）。

### 3.2 retry 中の状態

- retry は同じ child job の中で行う（`idempotency.md` §3）。child は `running` のまま
  `next_attempt_at` を持ち、時刻が来たら worker が再び claim して実行する。
  `pending` に戻さないので、parent は `running` のまま（retry 待ちを「未実行」と区別する）。
- `attempts` は **provider への実行を始めた回数**（dispatch 印を付けた回数）。失敗の分類は §4.2。
- retry は「provider に受理されていないことが確定した失敗」だけに限る（§6）。

### 3.3 parent の集約

parent の状態は child の状態から `job-status.md` §2 の規則で**決定的に**決まる（Runner が
写しを保存し、状態変更の同じトランザクションで再計算する）。Runner は集約規則を独自に
変えない。例: `succeeded` + `unknown` → parent は `unknown`（成功した child の結果は残る）、
`succeeded` + `failed` → `partially_succeeded`。

## 4. retry・timeout・rate limit・circuit breaker・DLQ

### 4.1 timeout と期限

| 設定 | 既定 | 意味 |
|---|---|---|
| `connect_timeout_seconds` | 5 | provider への接続確立・TLS・リクエスト送信開始まで。失敗しても未受理なので retry 可能 |
| `response_timeout_seconds` | 30（channel 別に設定可） | 送信後に応答を待つ上限。過ぎたら **`unknown`**（§5） |
| `deadline_seconds`（job の期限） | 1800 | parent/child を作った時刻からの期限。**未送信**の child は期限到来で `expired`。送信済みの attempt は応答待ちの timeout を優先する |
| `lease_seconds` | `response_timeout_seconds + 30` | claim の有効期限。worker の heartbeat で延長 |

- 期限が近い child は、`now + response_timeout_seconds > deadline` なら provider へ送らず
  `expired` にする（期限をまたいで実行中の attempt を作らない）。
- 応答待ちの timeout は provider の受理・不受理を確定できないため、retry せず **`unknown`**。
  接続失敗（`connect_timeout_seconds` 内で送信が始まっていない）は未受理が確定しているので
  retry 対象（§4.2）。

### 4.2 失敗の分類

| 分類 | 例 | 扱い |
|---|---|---|
| **retryable（未受理が確定）** | connect timeout・名前解決失敗・接続拒否、HTTP 429（`Retry-After` を尊重）、明示的な一時的失敗 503 で「未受理」が本文で確定しているもの | backoff 後に同じ child で retry（上限まで） |
| **permanent（未受理が確定）** | HTTP 400/401/403/404/422 など provider の恒久的拒否、宛先・credential 誤り、ContentBundle 検証不整合 | `failed`（retry しない）。DLQ に記録 |
| **ambiguous（受理不明）** | response timeout、送信後の接続切断・reset、応答が不正／途中、受理・拒否が判別できない 5xx、dispatch 印の後に worker が落ちた | **`unknown`**（retry しない。§5） |

- `Retry-After`（秒または HTTP-date）がある場合は `max(backoff, Retry-After)` を待つ
  （`max_retry_after_seconds` 既定 3600 で上限。それでも期限を過ぎるなら期限で `expired`）。
- 429 の `Retry-After` に従っている間も child は `running` のまま `next_attempt_at` を持つ。

### 4.3 指数 backoff・上限

- `max_attempts`（既定 5、channel 別に設定可。初回を含む）。
- attempt `n`（1 始まり）の失敗後の待ち時間は
  `min(max_backoff_seconds, base_backoff_seconds * 2^(n-1))` に full jitter（`[0, 待ち時間]`、
  乱数は差し替え可能）を掛けたもの。既定 `base_backoff_seconds=2`・`max_backoff_seconds=300`。
- `attempts >= max_attempts` で retry 可能な失敗が残ったら **`failed`**（**retry 上限**）にして
  DLQ に記録する。上限超過後に自動で再投稿しない。
- 別 channel の child には影響しない（1 channel の retry 上限・失敗で他の channel を止めない）。

### 4.4 rate limit

- provider の rate limit とは別に、Runner は **tenant × channel × account** 単位のトークン
  バケットで送信間隔を抑える（既定 `capacity=10`・`refill_per_second=1`、設定可）。
- トークンが無ければ provider を呼ばず、補充時刻を `next_attempt_at` にして待つ（attempt を
  消費しない）。429 を受けたら `Retry-After` を同じバケットの冷却として共有し、同じ account の
  別 child も待たせる。
- rate limit 待ちで期限を過ぎたら、未送信なので `expired`。

### 4.5 circuit breaker

- 単位は **tenant × channel × account**。連続した「一時的失敗」の数が
  `breaker_failure_threshold`（既定 5）に達したら **open** にし、`breaker_open_seconds`（既定 60）
  は新しい attempt を送らない。open 中の due な child は `next_attempt_at = open_until` に
  延ばして待つ（attempt を消費しない）。
- `open_until` を過ぎたら **half-open** で probe を 1 つだけ通す。成功で closed、失敗（一時的失敗・
  ambiguous）で再び open。permanent の拒否は breaker に数えない。
- open の間に期限を過ぎた未送信 child は `expired`。breaker の状態変化は audit とログに残す。

### 4.6 DLQ

- DLQ（dead letter）は **retry 上限超過の `failed`** と **permanent 拒否の `failed`** を
  operator が確認できる記録。主体は child job の失敗結果で、別の実行キューではない。
  DLQ からの自動再実行はしない。
- レコード: `tenant_id`・`parent_job_id`・`child_job_id`・`channel`・`account_id`・`attempts`・
  `last_error_code`・`last_error_message`（秘密値なし）・`failed_at`・`reason`
  （`retry_exhausted` / `permanent_error`）。
- 再送したい場合は、新しい承認（新しい `approval_id`）と新しい `Idempotency-Key` で新しい job を
  作る（`idempotency.md` §3）。同じ child・同じ承認の再実行ではない。
- `unknown` は DLQ にせず、reconciliation 待ち（§5）にする。

## 5. unknown と reconciliation

### 5.1 `unknown` になる条件

provider へ送信した（dispatch 印を付けた）後で、投稿されたかどうかを確定できないとき:

- `response_timeout_seconds` を過ぎても応答が無い
- 送信後に接続が切れた・reset された・応答が途中で壊れた
- provider が受理／拒否を判別できない 5xx や応答を返した
- dispatch 印を付けた後に worker が落ち、lease が期限切れになった（§5.2）

`unknown` では `unknown_reason` を残し、**自動再投稿しない**。retry の対象にもしない
（backoff も取らない）。`attempts` と、それまでの結果（他 channel を含む）は保持する。

### 5.2 crash recovery

- **queue commit 後・未配送**: Outbox dispatcher が outbox の未配送分を再配送する
  （API は変わらない）。child は `pending` のまま。
- **claim 後・dispatch 印の前**（未送信）: lease 期限切れで claim を解放し、再実行してよい
  （外部に何も送っていない）。
- **dispatch 印の後・結果記録の前**（送信済み）: lease 期限切れを検知したら **`unknown`** に
  する。再投稿しない。provider 照会・手動解決へ（AC-20 後者）。

### 5.3 照会・手動解決

- 解決できるのは **同一 tenant の Owner / Administrator / Super Editor** だけ（AC-21。一般 staff は
  不可）。解決操作は audit に actor・tenant・result・時刻を記録する。
- 方法:
  1. **provider 照会**: adapter の `lookup` で投稿の有無を確認する。見つかれば `succeeded`
     （`external_id`・`external_url` を記録）。無いと確定できれば `failed`。
  2. **手動解決**: 証跡（provider の画面・ログ・外部 ID）を確認した許可された運用者が
     `succeeded` または `failed` に確定する。理由を必須にする。
- 照会が「見つからない・確定できない」なら `unknown` のまま。推測で `failed` にしない。
- `unknown` → `failed` にした後も**自動再投稿しない**。再送は新しい承認と新しい
  `Idempotency-Key` の新しい job（`idempotency.md` §3）。同じ承認の child は
  `(tenant_id, approval_id, channel)` で一意なので再利用できない。

## 6. 二重投稿の防止

- child は `(tenant_id, approval_id, channel)` で一意（ADR D4）。同じ承認から同じ channel の
  child は 1 つだけ。
- **retry してよいのは、provider が受理していないことが確定した失敗だけ**（§4.2）。
  送信後に結果が曖昧なら retry ではなく `unknown` にする。
- 各 attempt は dispatch 前に `attempt_id` を DB にコミットし、adapter に渡す。
  provider が idempotency key を受け付ける場合は `child_job_id` を基準にした安定した key を
  渡す（同じ child の retry で provider 側にも二重が残らないようにする。値は秘密ではない）。
- 同じ child は lease で 1 worker だけが実行する。wake-up の重複では claim に負けた側が
  何もしない。
- channel ごとに子 job・retry 状態・breaker・rate limit を分ける。1 channel の失敗・unknown・
  retry は他の channel の成功を消さない（AC-09）。

## 7. observability

- 秘密値・credential・provider の生応答本文は、ログ・audit・metrics のラベルに出さない
  （参照名・ID・code だけ）。
- **audit イベント**（tenant_id・actor または runner・request_id・job/child・channel・account・
  attempt・時刻・結果）: `child.claimed`・`attempt.dispatched`・`attempt.succeeded`・
  `attempt.failed`・`retry.scheduled`・`child.unknown`・`child.resolved`・`dlq.recorded`・
  `breaker.opened`・`breaker.closed`・`rate_limited.deferred`・`tenant_mismatch.rejected`。
- **metrics**（ラベルは tenant・channel・status・error code など有限の値だけ）:
  - queue lag / 最古の pending の経過秒、dispatch から結果までの時間
  - child 状態別の件数（`runner_child_jobs{status,channel}`）、attempt 数、retry 回数
  - `unknown` 件数と最古の未解決の経過秒、DLQ 件数
  - 429 受信数、rate limit 待ち時間、breaker の状態、credential 解決失敗数
- **alerts**（しきい値は `sns-relay-operations` が確定。Runner は材料を出す）:
  - DLQ の増加、`unknown` の未解決滞留、queue lag／最古 pending の閾値超過、breaker open、
    連続する credential 解決失敗、429 の急増。
- ログは JSON 1 行に上記の相関 ID を入れ、tenant_id で分離する。

## 8. 設定の既定値（channel 別に上書き可能）

| key | 既定 | 備考 |
|---|---|---|
| `connect_timeout_seconds` | 5 | 未受理が確定する timeout |
| `response_timeout_seconds` | 30 | 過ぎたら `unknown`（channel ごとに上書き） |
| `deadline_seconds` | 1800 | job 作成からの期限 |
| `lease_seconds` | `response_timeout_seconds + 30` | heartbeat で延長 |
| `max_attempts` | 5 | 初回を含む。超過で `failed` + DLQ |
| `base_backoff_seconds` / `max_backoff_seconds` | 2 / 300 | 指数 backoff + full jitter |
| `max_retry_after_seconds` | 3600 | `Retry-After` の上限 |
| `rate_limit.capacity` / `refill_per_second` | 10 / 1 | tenant × channel × account |
| `breaker_failure_threshold` / `breaker_open_seconds` | 5 / 60 | half-open は probe 1 つ |

数値は既定値であり、provider の Phase 0 結果（`docs/provider-feasibility.md`）と
`sns-relay-operations` の運用設定で channel ごとに調整する。上限を緩めるときも §6 の
「受理不明は retry しない」は変えない。

## 9. 参照実装と試験

`tests/runner/runner_model.py` は上の規則（状態遷移・retry/backoff/上限・rate limit・
circuit breaker・DLQ・unknown/reconciliation・crash recovery）を決定論的に再現する小さな参照
モデルで、`tests/runner/test_*.py` が検証マトリクスの RN-* を確かめる。

| test id | 試験ファイル | 何を確かめるか |
|---|---|---|
| RN-STATE-01〜07 | `tests/runner/test_runner_state.py` | 7 状態と許可された遷移だけ（禁止遷移は拒否）。parent の集約（`partially_succeeded`・`unknown` を含む）。別 channel の成功を消さない |
| RN-IDEM-01〜03 | `tests/runner/test_runner_idempotency.py` | 同じ承認・同じ channel の child は 1 つ。retry は同じ child の中。未知は自動再投稿せず、再送は新しい承認 + 新しい job |
| RN-RETRY-01〜05 | `tests/runner/test_runner_retry.py` | 指数 backoff・上限・DLQ、429 の `Retry-After` と rate limit、circuit breaker（open/half-open/closed）。retry で二重投稿しない |
| RN-RESULT-01 | `tests/runner/test_runner_result.py` | 3 channel の 1 つ失敗で、channel ごとの結果・外部 ID/URL・error・attempts が見え、他の channel の成功が残る |
| RN-UNKNOWN / crash | `tests/runner/test_runner_unknown.py` | timeout・切断・曖昧 5xx・dispatch 後クラッシュで `unknown`、自動再投稿なし。照会・手動解決は同一 tenant の許可 role だけ。resolve 後も自動再投稿しない |

実行: `python3 -m unittest discover -s tests -t . -v`

参照モデルが確かめるのは状態遷移・retry/backoff・rate limit・breaker・DLQ・unknown の
判定規則までで、実 DB のトランザクション、lease の同時 claim、Queue の配送、tenant 境界の
実運用は確かめない（実装 task と E2E の試験で確かめる）。

## 10. この task で決めないこと

- DB・Queue の製品とスキーマ（`sns-relay-control-plane`・`sns-relay-compose`）
- provider ごとの実際の timeout・rate limit・Go/No-Go（`sns-relay-phase0`）
- alert の通知先・しきい値運用（`sns-relay-operations`）
- adapter の認証・lookup の実装詳細（`sns-relay-adapters`）
