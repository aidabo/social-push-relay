# ADR-0001: Push Relay の境界と責務

- status: Proposed（2026-12-14、`sns-relay-architecture`）
- 対象 plan: `plan-interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608`
- 関連: [architecture.md](../architecture.md)・[channel-go-no-go.md](../channel-go-no-go.md)・[verification-matrix.md](../verification-matrix.md)

## 背景

自治会（jichitai）は Instagram 専用の投稿を共有部品で持っている。一方、estate など他の
tenant・他システムでは、1 回の承認から複数 SNS へ一斉配信したい。SNS の認証情報、
承認、複数 SNS の fan-out、失敗・再試行・監査の責務が consumer 側に散らばると、
OpenClaw を本線にしたとき本体との結合と provider 依存が強くなる。

## 決定

### D1. 独立した Push Relay を置き、consumer は Push API だけで呼ぶ

- Push Relay は `aidabo/social-push-relay` の独立サービス（Push API / Control Plane、Push DB、
  Queue、Runner、channel adapter）として Docker Compose で配布する。
- consumer（jichitai・estate・他システム）は **versioned Push API** だけを使う。
- Relay は tenant DB（Ghost の DB など）へ直接アクセスしない。consumer の画面・認証・
  原稿作成は consumer 側に残す。

### D2. 公式 API adapter を先にし、OpenClaw は隔離した任意 adapter にする

- Instagram Graph API・Facebook Page・RED（Go 判定時）は公式 API adapter で実行する。
- OpenClaw は公式 API が無い、または人間承認付きのブラウザ操作が要る channel の
  **任意 adapter** とし、別の隔離されたプロファイル／コンテナで動かす。
- OpenClaw adapter は sandbox・credential custody・人間承認・証跡・停止再開の条件を
  満たすまで disabled。OpenClaw が止まっても公式 API adapter は継続する。

### D3. tenant-scoped client credential と、検証済み identity だけを信頼する

- Relay 向け client credential は tenant 単位で発行し、tenant_id は **認証結果から導出**する。
  リクエスト本文の `tenant_id`・`actor_id` は信頼しない。
- 承認・account 管理は Owner / Administrator / Super Editor が同一 tenant の範囲だけで行う。
  Super Editor も所属 tenant を越えない。原稿作成者本人の自己承認は初期 release では禁止。
- 承認は actor・tenant・ContentBundle snapshot hash・media bytes の hash・宛先 account ID に
  束縛する（同じ URL・同じ idempotency key でも media か宛先が変われば fresh approval）。

### D4. DB を唯一の正とし、Queue は配送の合図に使う

- Push DB が bundle snapshot・承認・account/secret 参照・parent/child job・audit の正本。
- Queue は job 配送のための wake-up／work item で、秘密値を持たない。enqueue と job 作成は
  **transactional outbox** で同じ DB トランザクションに記録する（queue commit 後の未配送でも
  再配送できる）。
- Runner は DB の状態機械に従い、channel ごとの timeout・backoff・上限・DLQ・circuit breaker を
  持つ。timeout 後に外部状態が不明なら **自動再投稿せず** `unknown` へ遷移し、provider 照会か
  手動解決（同一 tenant の許可された運用者）を要求する。再送は新しい承認と監査記録を要する。
- **idempotency key は tenant 単位で一意**（`tenant_id + idempotency_key` の一意制約）。
  同じ key の再送は内容（snapshot hash・channel・宛先 account・media bytes hash）を比較し、
  同じなら既存 job を返す。内容が違えば **409 Conflict** で拒否し、自動で別 job を作らない。
  別内容を送るには新しい key と fresh approval が要る。応答の詳細表は
  [architecture.md §4.2](../architecture.md#42-idempotency-key-の規則) を正本とする。
- child は **`(tenant_id, approval_id, channel)`** で一意にし、**同じ承認**から同じ channel の
  job を 2 つ作らない。新しい承認（fresh approval）には新しい `approval_id` が付くので、
  unknown や失敗の後に新しい承認を得て同じ snapshot・channel へ再送することはできる
  （新しい parent job と child job を、新しい idempotency key で作る）。

### D5. 単一ノード Compose と非公開ネットワーク

- 単一ノードの Docker Compose を対象とし、production HA は別計画にする。
- **外部公開は Push API だけ**。DB・Queue・Runner・adapter は非公開ネットワークに置き、
  ホストポートを公開しない。healthcheck・migration・永続化・backup/restore・upgrade/rollback・
  resource limit を定義する。
- 秘密値は secret manager または Docker secrets の **参照だけ**を保存し、API 応答・画面・
  ログ・監査・ContentBundle・image・Git に出さない。rotation・失効・削除を検証する。
- 秘密値の解決は **Runner** が行い、secret store から参照を解決して adapter 呼び出しの間だけ
  メモリで渡す。adapter は secret store を直接読まない（ADR B6）。

### D6. Phase 0 の Go 判定で release 範囲を決める

- Launch 前に `sns-relay-phase0` が provider ごとの Go/No-Go（`docs/provider-feasibility.md`）と
  セキュリティ判断（`docs/security-decision.md`）を記録する。
- No-Go の channel は consumer milestone を deferred にし、Go 判定済み channel だけで残りを
  判定する（AC-22）。estate の production fan-out は Go 判定済み channel が 2 つそろうまで
  完了にしない（AC-23）。fake adapter は試験専用で、production channel と数えない。

## 決定と受入基準の対応

| 決定 | 主な AC | gate |
|---|---|---|
| D1 独立 Relay・Push API | AC-03・AC-16 | G1 |
| D2 公式 adapter 優先・OpenClaw 任意 | AC-13・AC-14・AC-15 | G1・G2・G3 |
| D3 tenant credential・identity・承認 | AC-03・AC-04・AC-05・AC-18・AC-19 | G1 |
| D4 DB 正本・outbox・state machine・unknown | AC-06・AC-07・AC-08・AC-09・AC-20・AC-21 | G1 |
| D5 Compose・非公開ネットワーク・secret | AC-10・AC-11・AC-12 | G1 |
| D6 Phase 0 の Go/No-Go | AC-01・AC-13・AC-14・AC-22・AC-23 | G0・G2・G3 |

## 結果

- consumer は SNS 認証情報・承認・再試行・監査を持たず、Relay の共通基盤を使える。
- provider 依存は adapter の内側に閉じ、OpenClaw は必須基盤ではなく任意の隔離 adapter になる。
- 代わりに、tenant 境界・承認の束縛・unknown の扱いを各層で強制し、検証する必要がある
  （[architecture.md](../architecture.md) の信頼境界と [verification-matrix.md](../verification-matrix.md)）。

## 検討した代替案

| 案 | 却下・保留の理由 |
|---|---|
| consumer がそれぞれ SNS API を直接呼ぶ | 認証情報・承認・再試行・監査が重複し、tenant ごとに実装が揺れる |
| OpenClaw を本線の実行基盤にする | 本体との結合と provider 依存が強く、公式 API adapter の継続性を保てない |
| 1 つの共有 SNS 認証情報を全 tenant で使う | tenant 越境と監査不能。非目標（共有 key に統合しない） |
| 複数ノード HA を初期から作る | 初期 release は単一ノードで足りる。HA は別計画 |
