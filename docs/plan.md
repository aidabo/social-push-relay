# Workflow summary: Tenant共通・疎結合SNS Push Relay architecture (revised)

- requirement: `interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608` (clarified)
- plan: `plan-interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608` (approved)

## 仕様

- 背景: jichitaiではInstagram専用のSNS投稿を共有部品で実装している。一方、estateなど他tenant・他システムでは、1回の承認から複数SNSへ一斉配信したい。SNS投稿処理は本体システムやOpenClawに強く依存せず、tenant共通・他システム再利用可能な基盤にしたい。
- 問題: tenantごとのSNS接続、認証情報、承認、複数SNS配信、失敗・再試行・監査の責務が分離されておらず、OpenClawを本線にすると本体との結合とprovider依存が強くなる。
- 期待結果: ContentBundle、Push API/Control Plane、Push DB、Queue、Runner Container、channel adapterからなる独立Push RelayをDocker Composeで配布し、jichitaiのInstagram単独配信とestateの複数SNS一斉配信を共通基盤で安全に実行する。
- リスク: high

### 対象

- ContentBundle契約
- Push API/Control Plane
- Push DBと監査
- QueueとPush Job Runner
- 公式SNS API adapter
- OpenClaw任意adapter
- tenant/channel/account管理
- Owner/Administrator/Super Editorの認証情報管理と最終承認
- staffの原稿作成・承認待ち登録・履歴閲覧
- Docker Compose配布

### 対象外

- OpenClawを必須実行基盤にすること
- staffへSNS認証情報を見せること
- jichitaiに複数SNShubを強制すること
- SNS認証情報を一つの共有keyに統合すること
- OpenClawやPush Relayからtenant DBへ直接アクセスすること

### 制約

- jichitaiは当面Instagramのみで公式Graph APIを直接利用する
- estateの初期対象はFacebook Pageと小紅書（RED）
- 1回の承認・操作からSNSごとの子jobへfan-outし、結果はSNS別に成功・失敗表示する
- tenantとchannel accountを分離し、認証情報はtenant/channel/account単位で管理する
- Owner/Administrator/Super EditorだけがSNS account・API key・tokenを管理し、最終承認できる
- 一般staffは原稿作成、push承認待ち登録、履歴・結果・一覧確認ができる
- 承認前投稿禁止、snapshot検証、冪等性、再試行、timeout、監査が必要
- 秘密値はsecret storeまたは安全な環境設定に置き、画面・ログ・git・ContentBundleに出さない
- Push APIだけを外部公開し、DB・Queue・Runnerは直接公開しない
- OpenClawは公式APIがない、または人間承認付きブラウザ操作が必要なchannelの任意adapterとする
- 他システムは共通Push APIを利用できる

### 完了条件

- staffがContentBundle相当の原稿を作成しpush承認待ちへ登録できる
- Owner/Administrator/Super EditorだけがSNS accountを登録・更新・削除できる
- Owner/Administrator/Super Editorだけがpushを最終承認できる
- 承認済みparent jobからchannel別child jobが作成される
- 一つのchannel失敗が他channelの成功を取り消さない
- channelごとにpending/running/succeeded/failed/expired/canceled/unknownと外部ID/URL/エラーを確認できる。unknownは自動再投稿せず手動解決できる
- 同一idempotency keyの二重投稿が拒否される
- snapshot変更時に再承認へ戻る
- jichitaiはOpenClawなしでInstagram Graph APIへ投稿できる設計になっている
- estateはPhase 0でGo判定された初期channel（Facebook Page、REDがGoならRED）へ一つの操作で配信でき、No-Go channelは別gateへdeferredできる
- Push API、DB、Queue、Runner、adapterをDocker Composeで起動できる
- OpenClaw停止時も公式API adapterの投稿は継続できる
- 他システムがtenant-scoped ContentBundleをPush APIへ送信できる
- tenant外のデータ、認証情報、未承認jobが実行されない

## Task

### 1. `sns-relay-control-plane` — Control plane persistence, RBAC and audit

- goal: draft、approval、account、job、auditを安全に管理する
- next action: DB schema、permission matrix、secret reference、approval state、audit policyを設計する
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- Owner/Administrator/Super Editorのtenant-scoped account管理と最終承認、staffの権限がnegative testで確認できる
- 自己承認、tenant越境、未承認job、secret取得が拒否される
- auditにactor/tenant/request_id/snapshot/approval/account/job/external result/timeが記録され改ざん防止・保持・参照権限が定義される
- secret値がAPI/画面/ログ/audit/ContentBundle/image/Gitに出ず、rotation/失効/削除を検証できる

### 2. `sns-relay-architecture` — Push Relay architecture and ADR

- goal: 独立repositoryでtenant共通Push Relayの境界と責務を確定する
- next action: social-push-relayにADR、component diagram、trust boundary、Go/No-Go channel matrixを作成する
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- Host/Ghost/OpenClaw/Relay/Runnerの責務とDB・Queue・Runner非公開境界が図示される
- tenant_idがAPIからauditまで強制され、クロステナント拒否点が明記される
- jichitai Relay経由Instagramとestate Go判定channel fan-out、RED未確定時の代替を説明できる

### 3. `sns-relay-contract` — ContentBundle and Push API contract

- goal: 他システムが利用できるversioned ContentBundleとPush APIを定義する
- next action: schema v1、OpenAPI、error contract、media取得、snapshot/idempotency契約を作成する
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- 本文・画像・動画・locale・link・channel override・schema version・サイズ制限・media authが定義される
- 承認済みsnapshot hashが不変で、変更時に再承認へ戻る
- tenant-scoped client credential、認証なし/越境/未承認アクセスの拒否をOpenAPIとテストで示す
- 同一keyのpayload違い、処理中、失敗後、外部状態不明時のidempotency規則が定義される

### 4. `sns-relay-runner` — Queue and Push Job Runner

- goal: 承認済みjobをchannel別に実行し結果を記録する
- next action: queue、worker、state machine、retry、timeout、unknown recovery、DLQ、observabilityを設計する
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- parent/childのpending/running/succeeded/failed/expired/canceled/unknown遷移と部分成功が定義される
- channel別timeout、指数backoff、上限回数、rate limit、circuit breaker、DLQ、alertが再現試験できる
- timeout後に外部状態不明なら自動再投稿せずprovider照会または手動解決へ遷移する
- 同一channelの再試行で二重投稿せず、別channel成功を維持する

### 5. `sns-relay-adapters` — Official and OpenClaw channel adapters

- goal: 公式APIとOpenClawを疎結合なadapterとして接続する
- next action: Go判定済み公式adapterと隔離されたOpenClaw optional profileを設計する
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- Instagram/Facebook等の公式adapterが共通interface、credential reference、external result contractに収まる
- REDはPhase 0 Go判定なしに実行有効化されず、No-Go時はOpenClaw人間承認または手動経路を別adapterとして扱う
- OpenClaw停止時も公式API adapterが動作し、OpenClaw adapterはsandbox・承認・証跡・停止再開を満たすまでdisabledである

### 6. `sns-relay-compose` — Docker Compose distribution and operations

- goal: Push Relay一式を再現可能に配布・運用できる
- next action: api、db、queue、runner、adapterのcompose、image version、health、backup/rollbackを設計する
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- secretをimage/Gitに含めずsecret referenceだけでComposeを起動できる
- APIのみ公開されDB/Queue/Runnerは非公開networkで、認証なしアクセスが拒否される
- migration、healthcheck、永続化、再起動復旧、backup/restore、upgrade/rollback、resource limitを検証できる
- single-node配布のSLO/RPO/RTOとproduction HAを別計画にする境界が明記される

### 7. `sns-relay-phase0` — Provider feasibility and security gate

- goal: 実装前にprovider可否、認証、tenant境界、secret、運用責任のGo/No-Goを決定する
- next action: provider-feasibility.md、security-decision.md、RBAC matrix、運用SLOを作成し、未決channelを実行対象から除外する
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- Instagram Graph APIとFacebook Pageの権限・審査・token lifecycle・rate limitを調査記録する
- REDの公式/正式連携可否を確認し、No-Goなら初期ACから外しOpenClaw人間承認または手動経路を別gateにする
- tenant identity、client credential、role mapping、自己承認、MFA/CSRF/API authの境界を決定する
- secret store、rotation、失効、削除、ログ/backup非露出と監査保持期間を決定する
- Compose単一ノードのSLO/RPO/RTO、backup/restore、運用責任者、障害通知を決定する

### 8. `sns-relay-consumer` — Jichitai and estate consumer integration

- goal: 既存consumerからRelayを安全に呼び出し、利用者向け操作と結果表示を受入する
- next action: jichitai Instagramとestate fan-outのcontract/E2E/rollbackを定義する
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- jichitaiはRelayのInstagram公式adapterでsandboxまたは検証accountへ投稿E2Eできる
- estateはparent job一件からGo判定済み複数channelへ一操作fan-outし、channel別結果を表示できる
- staffの原稿作成/承認待ち/履歴確認と管理者のaccount管理/最終承認の責務とUI/API境界が明記される
- consumer変更失敗時に既存投稿経路へrollbackできる

### 9. `sns-relay-operations` — Observability and failure drills

- goal: 実運用で異常・長時間・部分失敗の原因を特定できる
- next action: metrics、structured logs、trace/request_id、alerts、障害注入シナリオを作成する
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- queue滞留、provider rate limit、timeout、DLQ、unknown、secret access拒否を監視できる
- parent/childとchannelごとの状態・外部ID・error・retryを追跡できる
- tenant越境、未承認実行、重複投稿、DB/Queue再起動、provider停止のE2E結果を保存できる

### 10. `sns-relay-verification` — Acceptance verification matrix and release gates

- goal: 各ACを再現可能な試験と証跡に結び付け、provider/consumerのGo-No-Goをrelease gateとして運用する
- next action: AC-01からAC-24のtest id、fixture、expected result、evidence path、owner、release gateをverification-matrix.mdに記録する
- agent: 未割当
- status: docs / idle / ready
- acceptance criteria:
- 全acceptance criterionがunit/integration/E2E/障害注入/observabilityのtest idと期待結果・証跡pathに一対一で対応する
- 検証済みauthor/approver identity、tenant membership、roleをfixtureで固定し、request actor_idの改変が拒否される
- media bytesとdestination account IDの変更が同一URL・同一keyでもfresh approvalを要求する
- queue commit後未配送とprovider受理後runner未記録のcrash recoveryが再現され、自動再投稿せずreconciliationへ遷移する
- Instagramまたはestate channelがNo-Goのとき、該当consumer milestoneをdeferredとし、Go channelだけでrelease判定できる
- estateのproduction fan-outはPhase 0でGo判定された2 channelが揃うまで完了扱いにせず、fake adapterはRelay fan-out試験専用と明記する
- unknown outcomeの解決者、provider照会または証跡、再送許可、監査記録を定義する
