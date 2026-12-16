# job の状態と parent の集約 — Push API v1

- 関連: [openapi.v1.yaml](openapi.v1.yaml) の `JobStatus` / `ChildJobStatus` / `Job` / `ChildJob`・[snapshot-approval.md](snapshot-approval.md)・[idempotency.md](idempotency.md)
- 状態遷移の詳細（retry・timeout・DLQ・reconciliation）は `sns-relay-runner` が定める（[../runner-state-machine.md](../runner-state-machine.md)）。ここでは
  API 応答の `status` の意味と、channel ごとの child から parent を決める規則を定める。

## 1. child job の状態（7 状態）

`ChildJob.status` は channel ごとの実行状態で、次の 7 つ。

| status | 意味 |
|---|---|
| `pending` | まだ実行されていない |
| `running` | 実行中 |
| `succeeded` | provider が受理し、外部 ID/URL を記録した |
| `failed` | 実行が失敗した（provider の拒否・retry 上限など） |
| `expired` | 期限切れで実行されなかった／完了しなかった |
| `canceled` | キャンセルされた（他の channel の失敗ではキャンセルしない） |
| `unknown` | timeout などで外部の状態が不明。**自動再投稿しない**。provider 照会か許可された運用者の手動解決へ |

- 1 つの channel の失敗・unknown は他の channel をキャンセルせず、成功を取り消さない。
  部分成功は child ごとの状態と結果（`external_id`・`external_url`・`error`・`unknown_reason`・
  `attempts`）に残る。
- `partially_succeeded` は child では使わない（parent 専用）。

## 2. parent job の状態（8 状態。`partially_succeeded` は parent 専用）

`Job.status` は child の状態から決定的に決まる。`JobStatus` の enum は
`pending`・`running`・`succeeded`・`partially_succeeded`・`failed`・`expired`・`canceled`・`unknown`。

集約規則（child の状態の並びに対して上から評価する）:

1. **すべての child が同じ状態** → その状態（例: 全部 `pending` → `pending`、全部 `succeeded` → `succeeded`）
2. それ以外で、**child に `pending` か `running` がある** → `running`
   （まだ終わっている child と待っている child が混ざるときも処理中として `running`）
3. それ以外 = **すべての child が終了状態**（`pending`/`running` なし）で、状態が混ざっている:
   1. どれかが `unknown` → **`unknown`**（照会・手動解決が必要。成功した channel の結果は消さない）
   2. どれかが `succeeded` → **`partially_succeeded`**（例: 1 つ `succeeded`・1 つ `failed`／`expired`／`canceled`）
   3. どれかが `failed` → **`failed`**
   4. どれかが `canceled` → **`canceled`**
   5. それ以外 → **`expired`**

例:

| children | parent |
|---|---|
| `succeeded`, `succeeded` | `succeeded` |
| `succeeded`, `failed` | `partially_succeeded` |
| `succeeded`, `expired` | `partially_succeeded` |
| `succeeded`, `unknown` | `unknown`（成功した channel の結果は child に残る） |
| `failed`, `unknown` | `unknown` |
| `failed`, `expired` | `failed` |
| `expired`, `canceled` | `canceled` |
| `succeeded`, `running` | `running` |
| `succeeded`, `pending` | `running` |
| `pending`, `pending` | `pending` |

- `partially_succeeded` は「一部は成功し、一部は成功しなかった（unknown ではない）」を parent の
  `status` だけでも判断できるようにするための親専用状態（AC-06「部分成功が parent に記録される」）。
- `unknown` が 1 つでもある間は parent は `unknown`（自動再投稿しない・人が解決する）。child の
  `succeeded` はそのまま保持する。
- `GET /v1/jobs` の `status` フィルタは parent の状態（8 状態）で絞る。
- `POST /v1/jobs` の idempotency replay は、既存 job の現在の child とこの規則で集約した
  parent status を返す。

## 3. 試験

- `tests/contract/test_idempotency.py`:
  - `test_parent_status_aggregation_for_partial_success` が上の組み合わせをすべて確かめる。
  - `test_partial_success_preserved_on_read` が `succeeded` + `unknown` のとき parent が
    `unknown` になり、child の成功が消えないこと、replay で状態が変わらないことを確かめる。
- `tests/contract/test_openapi_contract.py`:
  - `ChildJobStatus` が 7 状態、`JobStatus` が `partially_succeeded` を含む 8 状態であること、
    parent の集約規則が `JobStatus` の説明にあること、`listJobs` の `status` フィルタが
    parent の 8 状態を取ることを確かめる。
