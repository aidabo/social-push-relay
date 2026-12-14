# Push Relay architecture — コンポーネント・責務・信頼境界

- status: Proposed（2026-12-14、`sns-relay-architecture`）
- 対象 plan: `plan-interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608`
- 決定の理由: [ADR-0001](adr/0001-push-relay-boundaries.md)
- channel の扱い: [channel-go-no-go.md](channel-go-no-go.md)

## 1. 全体図

```mermaid
flowchart LR
  subgraph CONSUMERS["consumer 側（既存システム）"]
    J["jichitai<br/>Host / Ghost 画面・原稿・承認依頼"]
    E["estate<br/>Host 画面・原稿・承認依頼"]
    O["他のシステム<br/>versioned Push API の利用者"]
  end

  subgraph RELAY["Push Relay（独立リポジトリ・単一ノード Compose）"]
    API["Push API / Control Plane<br/>認証・tenant 境界・RBAC・承認・audit"]
    DSP["Outbox dispatcher<br/>未配送 outbox を Queue へ"]
    DB[("Push DB<br/>bundle snapshot・approval・account/secret 参照<br/>parent/child job・audit・outbox")]
    Q[("Queue<br/>配送の合図だけ。秘密値なし")]
    RUN["Push Job Runner<br/>state machine・retry・timeout・DLQ<br/>unknown / reconciliation"]
    AD1["公式 adapter<br/>Instagram Graph / Facebook Page / RED"]
    AD2["OpenClaw optional adapter<br/>隔離プロファイル・disabled 既定"]
  end

  subgraph EXT["外部 provider"]
    IG["Instagram Graph API"]
    FB["Facebook Page API"]
    RED["RED API"]
    OC["OpenClaw<br/>ブラウザ操作（人間承認）"]
  end

  J -->|"Push API（tenant-scoped credential）"| API
  E -->|"Push API（tenant-scoped credential）"| API
  O -->|"Push API（tenant-scoped credential）"| API
  API <-->|"同一トランザクション<br/>job + outbox"| DB
  DSP -->|"未配送の outbox を配送（再試行）"| Q
  DSP <-->|"outbox の読み取り・配送済み印"| DB
  Q -->|"job の wake-up（秘密値なし）"| RUN
  RUN <-->|"状態遷移・結果・audit"| DB
  RUN -->|"credential 参照を解決して呼ぶ"| AD1
  RUN -.->|"条件を満たしたときだけ"| AD2
  AD1 --> IG
  AD1 --> FB
  AD1 --> RED
  AD2 --> OC
```

- consumer は **Push API だけ**を使う。Relay から tenant DB（Ghost の DB など）へは
  アクセスしない（矢印は consumer → Relay の一方向）。
- OpenClaw は公式 API を持たない／人間承認付きブラウザ操作が必要な channel の
  **任意 adapter** で、既定は disabled（ADR D2）。
- API は job 作成と outbox 記録を同じトランザクションで書き、**Outbox dispatcher** が
  未配送の outbox を Queue へ配送する。Queue が止まっていても API の成功応答（Tx commit 後）は
  保たれ、再起動後に未配送分が再送される。

## 2. 責務の分担

| コンポーネント | 持つ責務 | 持たない責務 |
|---|---|---|
| **Host / Ghost（jichitai・estate）** | スタッフのログイン・原稿作成・承認待ち登録・結果表示。tenant の利用者 identity を Relay に渡す | SNS 認証情報の保持、投稿実行、再試行、承認の最終判定（Relay の Control Plane が行う） |
| **Relay Push API / Control Plane** | client credential と staff/admin identity の検証、tenant 境界、RBAC、最終承認、ContentBundle snapshot の検証と不変化、account / secret 参照の管理、job 作成、status API、audit 記録 | 原稿の編集画面、provider への実投稿、tenant DB へのアクセス |
| **Outbox dispatcher**（API と同じサービス内の worker） | DB の未配送 outbox を Queue へ配送し、配送済みの印を付ける。Queue 停止中は再試行し、API の成功応答（Tx commit 後）を壊さない | 承認・job 作成の判定。配送で秘密値を扱うこと |
| **Push DB** | snapshot・承認・account/secret 参照・parent/child job・audit・outbox の正本 | 秘密値の平文、provider への直接通信 |
| **Queue** | job 配送の wake-up／work item。tenant_id と job id だけを持ち、秘密値は持たない | 正本の状態管理（状態は DB）、cross-tenant の job 配信 |
| **Runner** | job の claim、state machine（pending/running/succeeded/failed/expired/canceled/unknown）、channel 別 retry/timeout/DLQ/circuit breaker、結果記録、unknown の自動再投稿禁止 | 承認の代行、秘密値の保存・ログ出力、tenant 外 job の実行 |
| **公式 adapter** | provider API との境界。共通 adapter interface（credential 参照・external result contract）。外部 ID／URL／error を返す | DB・Queue への直接アクセス、承認判定 |
| **OpenClaw optional adapter** | 人間承認付きブラウザ操作の隔離実行。sandbox・credential custody・証跡・停止再開を満たすときだけ有効 | 公式 API adapter の代替必須化、DB・Queue・tenant DB への直接アクセス |
| **外部 provider** | Instagram Graph / Facebook Page / RED / OpenClaw の実際の投稿先 | Relay の状態管理 |

## 3. 配備境界 — 公開は API だけ

```mermaid
flowchart TB
  ALB["ALB / リバースプロキシ<br/>（tenant の認証境界の内側）"]
  subgraph NODE["単一ノード（Docker Compose）"]
    subgraph PUB["公開ネットワーク"]
      API["api（Push API）"]
    end
    subgraph PRIV["非公開ネットワーク（ホストポートを公開しない）"]
      DB[("db")]
      Q[("queue")]
      RUN["runner"]
      AD["adapters"]
      OC["openclaw adapter<br/>任意 profile・既定 disabled"]
    end
    SEC[("secret store / Docker secrets")]
  end

  ALB -->|"HTTPS: Push API のみ"| API
  API --> DB
  API --> Q
  Q --> RUN
  RUN --> AD
  RUN -.-> OC
  API -.-> SEC
  RUN -.->|"参照を解決し、呼び出しの間だけ渡す"| SEC
```

- 公開するのは `api` の Push API だけ。DB・Queue・Runner・adapter は外部から到達できない
  （ホストポートを割り当てない。同一 Compose ネットワーク内だけ）。
- 秘密値は secret store または Docker secrets に置き、DB・Compose ファイル・image・Git には
  参照（名前）だけを置く。API 応答・画面・ログ・audit・ContentBundle に値を出さない。
  解決するのは **Runner** で、adapter 呼び出しの間だけメモリで渡す（adapter は secret store を
  直接読まない。ADR D5・B6）。
- OpenClaw adapter は任意 profile で、有効化条件（sandbox・credential custody・人間承認・
  証跡・停止再開）を満たすまで起動しない。OpenClaw が停止しても公式 adapter は動き続ける。

## 4. 信頼境界と tenant_id の強制

`tenant_id` は **認証結果から導出**し、リクエスト本文・ヘッダの `tenant_id` / `actor_id` は
信頼しない（改変されても使わない）。同じ原則を API から audit まで貫く。

| # | 境界 | 何を検証するか | 越境・不正時の扱い |
|---|---|---|---|
| B1 | **consumer → Push API** | tenant-scoped client credential（短命 token または署名付き credential）の有効性・期限・tenant。body の tenant/actor は無視 | 認証なし・期限切れ 401、他 tenant の資源は **404**（存在を明かさない） |
| B2 | **staff/admin → Control API** | 検証済み identity の tenant membership と role。Owner / Administrator / Super Editor だけが同一 tenant の account・secret 参照を管理し最終承認できる。原稿作成者本人の自己承認は拒否 | 権限不足 403、actor_id の改変は無視（認証済み identity を使う）、自己承認 403 |
| B3 | **API → Push DB** | すべての SELECT/UPDATE/INSERT に tenant_id 条件。複合キー／一意制約も tenant_id を含める | 他 tenant の行は取得・更新できない（**404** として扱う）。DB は外部公開しない |
| B4 | **API → Queue** | job 作成と outbox 記録を同一トランザクションで行い、tenant_id と job id だけを配送。秘密値は載せない | tenant 外の job は作らせない。outbox の再配送は同じ tenant の job に限る |
| B5 | **Queue → Runner** | Runner は job を tenant_id + job id で引き、状態遷移の許可を DB で再確認 | 他 tenant の job は claim できない。tenant_id 不一致は拒否して audit |
| B6 | **Runner → adapter** | adapter に渡す宛先 account が同じ tenant に属すること、credential 参照が tenant/account に紐づくこと。**Runner が secret store から参照を解決し、adapter 呼び出しの間だけメモリで渡す**（adapter は secret store を直接読まない）。秘密値はログ・DB・queue に出さない | account 不一致は拒否。credential 解決失敗は失敗として記録（値は出さない） |
| B7 | **adapter → provider** | provider の応答（外部 ID・URL・error）。timeout や応答不明は `unknown` の材料として返す | 自動再投稿しない。照会または手動解決へ |
| B8 | **全層 → audit** | actor（検証済み identity）・tenant・request_id・bundle/snapshot hash・approval・account・parent/child job・外部 ID・結果・時刻 | audit は tenant 単位で参照権限を分離し、改ざん検知と保持期間を適用（Phase 0 で確定） |

### 4.1 クロステナント拒否点（明示）

- **入口**: B1/B2 で credential と identity を検証し、tenant_id を確定する。未認証・期限切れ・
  tenant 不一致の要求は資源の存在も明かさず **404** で拒否する（403 にしない）。
- **エラーコードの原則**: 他 tenant の資源は 404 に統一し、403 は同一 tenant 内の権限不足・
  自己承認に使う。正式なコードと本文は `sns-relay-contract` が OpenAPI で確定する
  （AC-03 の「404/403」はこの原則に従って 404 を越境の既定とする）。
- **API ハンドラ**: 取得・更新・承認・status 参照のすべてを `tenant_id` で絞る。
  `tenant_id` を body から受け取らない。`actor_id` も検証済み identity 以外は使わない。
- **承認**: 承認者と原稿作成者が同一なら拒否。承認は tenant・actor・snapshot hash・
  media bytes hash・宛先 account ID に束縛し、変更時は fresh approval を要求する（AC-18/19）。
- **Queue / Runner**: メッセージの tenant_id と DB の job の tenant_id を照合する。
- **adapter / account**: 宛先 account が別 tenant のものなら呼ばない。credential は
  tenant/account 単位に分離し、共有 key に統合しない。
- **audit**: 記録・参照の両方を tenant_id で分離する。

### 4.2 idempotency key の規則

idempotency key は **tenant 単位で一意**（`tenant_id + idempotency_key`）。同じ key の再送は
内容（snapshot hash・channel・宛先 account・media bytes hash）を比較する。

| 同じ key の再送 | 応答 |
|---|---|
| 同じ内容・処理中 | 既存 job を返す（新規作成しない） |
| 同じ内容・成功／失敗済み | 既存 job の結果を返す（再実行しない） |
| 同じ内容・unknown | 既存 job の `unknown` を返す。自動再送しない |
| 内容違い（snapshot・media・宛先・channel） | 409 Conflict。新しい key と fresh approval が必要 |

child job は **`(tenant_id, approval_id, channel)`** でも一意にし、**同じ承認**から同じ channel の
job を 2 つ作らない（ADR D4）。新しい承認には新しい `approval_id` が付くので、unknown や失敗の
後に新しい承認を得て同じ snapshot・channel へ再送することはできる（新しい idempotency key と
parent/child job を作る）。応答コードの詳細は `sns-relay-contract` が確定する。

## 5. job の流れ（責務の境界）

```mermaid
sequenceDiagram
  participant Staff as staff（consumer 画面）
  participant Approver as Owner/Admin/Super Editor
  participant API as Push API / Control Plane
  participant DB as Push DB
  participant DSP as Outbox dispatcher
  participant Q as Queue
  participant Run as Runner
  participant AD as Adapter
  Staff->>API: ContentBundle 登録（snapshot 候補）
  API->>DB: snapshot 保存（tenant_id で分離）
  Approver->>API: 最終承認（検証済み identity。snapshot hash・media hash・宛先 account を束縛）
  API->>DB: 同一トランザクションで parent job・channel 別 child job・outbox
  DSP->>DB: 未配送の outbox を読む
  DSP->>Q: 配送（tenant_id・job id のみ）
  Q->>Run: child job の wake-up
  Run->>DB: claim・状態遷移（running）
  Run->>AD: channel ごとに実行（credential 参照を解決）
  AD-->>Run: 外部 ID / URL / error、timeout は unknown
  Run->>DB: 結果・retry 回数・audit を記録
  Note over Run,DB: 不明は自動再投稿しない。照会または許された運用者が手動解決
```

- 1 つの channel の失敗・unknown は、他の channel の成功を取り消さない（部分成功を保持）。
- jichitai の Instagram 経路と estate の fan-out、RED が No-Go のときの扱いは
  [channel-go-no-go.md](channel-go-no-go.md) を見る。

## 6. この task で決めないこと

- DB・Queue の具体的な製品とスキーマ（`sns-relay-control-plane`・`sns-relay-compose`）
- Push API の OpenAPI・ContentBundle schema（`sns-relay-contract`）
- 状態遷移・retry の数値・DLQ・alert（`sns-relay-runner`・`sns-relay-operations`）
- provider ごとの Go/No-Go の確定値（`sns-relay-phase0` が `docs/provider-feasibility.md` に記録）
