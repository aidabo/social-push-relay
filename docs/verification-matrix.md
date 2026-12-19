# Verification matrix（設計版）— SNS Push Relay

plan: `plan-interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608`。2026-12-13 ユーザーの決め（おすすめ A）: **plan の承認の前にそろえるのはこの設計版**。`evidence path` は実装の task で埋める（G0〜G3では空欄は「未実装」を表す。G-preだけはplan承認時の人間レビュー記録で埋める）。各 task の受入では、自分の行の evidence が埋まっていることを release gate で確かめる。

- level: U=unit・I=integration・E=E2E・F=障害注入・O=observability・D=文書の判定
- gate: G-pre=plan 承認前・G0=Phase 0 の判定（承認後の最初の task）・G1=Relay core の release・G2=jichitai の consumer・G3=estate の production fan-out
- fixture の秘密の値は使わない（fake adapter・sandbox account・参照だけの secret）
- `docs/provider-feasibility.md`・`docs/security-decision.md`・`docs/rbac-matrix.md`・`docs/operations-slo.md` は承認済みplanのG0成果物として作成した。G0で確認した一次資料URLは [`docs/references.md`](references.md) に集約する。
- plan承認前の人間レビューに使う成果物はこの設計版だけとする、という2026-12-13の決定は維持する。今回のG0 docsはplan承認後に作成した。

| AC | test id | level | fixture | expected result | owner task | gate | evidence path |
|---|---|---|---|---|---|---|---|
| AC-01 | PH0-PROVIDER-01 | D | provider ごとの公式文書・規約・審査の記録 | Instagram Graph・Facebook Page・RED・OpenClaw の Go/No-Go と理由・token lifecycle・rate limit が `docs/provider-feasibility.md` に 1 表で記録され、`docs/security-decision.md` に認証・secret custody・脅威判断が記録される | sns-relay-phase0 | G0 | docs/provider-feasibility.md; docs/security-decision.md; docs/rbac-matrix.md; docs/operations-slo.md |
| AC-02 | CT-BUNDLE-01〜04 | U | 本文・画像・動画・locale・override の bundle、上限ちょうど・超え | schema version 付きで検証、上限超えは 413、承認後の snapshot hash は変わらない | sns-relay-contract | G1 | docs/contract/content-bundle.v1.schema.json; docs/contract/limits.v1.json; docs/contract/content-bundle-v1.md; docs/contract/snapshot-approval.md; tests/contract/test_content_bundle_schema.py; tests/contract/test_media_contract.py; tests/contract/test_snapshot_approval.py |
| AC-03 | CT-AUTH-01〜03 | I | tenant A・B の client credential、期限切れ token | 認証なし 401、別 tenant の資源は 404/403、API〜audit の各境界で tenant_id 不一致を拒否 | sns-relay-contract | G1 | docs/contract/openapi.v1.yaml; docs/contract/auth.md; docs/contract/errors.v1.json; tests/contract/fixtures/auth_cases.json; tests/contract/test_auth_rejections.py; tests/contract/test_openapi_contract.py |
| AC-04 | CP-RBAC-01〜04 | I | Owner・Administrator・Super Editor・staff・別 tenant の利用者 | account・secret 参照の管理と最終承認は 3 role の同一 tenant だけ。自己承認・越境は拒否 | sns-relay-control-plane | G1 | |
| AC-05 | CP-STAFF-01〜02 | I | staff の session | 原稿作成・承認待ち・履歴は可、secret・credential は応答に出ない（403 か伏せ字） | sns-relay-control-plane | G1 | |
| AC-06 | RN-STATE-01〜07 | U | parent 1・child 3、遷移表 | 7 状態の許された遷移だけ通る。部分成功が parent に記録される | sns-relay-runner | G1 | docs/runner-state-machine.md; tests/runner/runner_model.py; tests/runner/test_runner_state.py |
| AC-07 | RN-IDEM-01〜03 | I | 同じ tenant・snapshot・channel・key の二重投入、timeout | 一意制約で 2 本目は既存 job を返す。timeout 後の不明は unknown へ、自動再投稿しない | sns-relay-runner | G1 | docs/runner-state-machine.md; docs/contract/job-status.md; tests/runner/runner_model.py; tests/runner/test_runner_idempotency.py; tests/runner/test_runner_unknown.py |
| AC-08 | RN-RETRY-01〜05 | F | fake adapter（失敗・429・遅延） | backoff・上限・DLQ・circuit breaker が働き、再試行で二重投稿しない | sns-relay-runner | G1 | docs/runner-state-machine.md; tests/runner/runner_model.py; tests/runner/test_runner_retry.py |
| AC-09 | RN-RESULT-01 | E | 3 channel のうち 1 つ失敗 | channel ごとの結果・外部 ID・URL・error・回数が見え、失敗が他の成功を消さない | sns-relay-runner | G1 | docs/runner-state-machine.md; tests/runner/runner_model.py; tests/runner/test_runner_result.py |
| AC-10 | CP-AUDIT-01〜03 | I | 承認〜結果の一連 | 必須の欄がそろう、改ざん検知、`docs/security-decision.md`でPhase 0に決めた保持期間と参照権限 | sns-relay-control-plane | G1 | |
| AC-11 | CP-SECRET-01〜04 | I | Docker secrets の参照、rotation・失効 | 値が API・画面・ログ・audit・bundle・image・Git に出ない（grep 試験）。rotation 後に古い値で失敗 | sns-relay-control-plane | G1 | |
| AC-12 | CO-COMPOSE-01〜06 | E | 単一ノードの compose | API だけ公開、DB・Queue・Runner は外から届かない。healthcheck・migration・backup/restore・upgrade/rollback・limit | sns-relay-compose | G1 | |
| AC-13 | CN-JICHI-01〜02 | E | Instagram の sandbox か検証 account | Relay 経由で投稿でき、rollback で前の投稿経路に戻せる | sns-relay-consumer | G2 | |
| AC-14 | CN-ESTATE-01〜02 | E | Go 判定の channel、RED No-Go のとき | parent 1 件から Go の channel へ fan-out。RED は別 gate（人の承認 adapter か手動） | sns-relay-consumer | G3 | |
| AC-15 | AD-OPENCLAW-01〜02 | F | OpenClaw を止める | 公式 adapter は動き続ける。OpenClaw adapter は条件を満たすまで disabled | sns-relay-adapters | G1 | |
| AC-16 | CT-NEG-01〜04 | I | 他システムの client | versioned API を使え、認証なし・越境・未承認・秘密の取得が失敗する | sns-relay-contract | G1 | docs/contract/openapi.v1.yaml; docs/contract/errors.v1.json; docs/contract/idempotency.md; tests/contract/fixtures/auth_cases.json; tests/contract/test_auth_rejections.py; tests/contract/test_idempotency.py |
| AC-17 | VF-MATRIX-01 | D | この表 | すべての AC に test id・level・owner・gate があり、release 前に evidence がそろう | sns-relay-verification | G1 | |
| AC-18 | VF-ACTOR-01〜02 | I | author・approver の fixture、actor_id を書き換えた要求 | 認証された identity で承認し、actor_id の改変では承認できない | sns-relay-verification | G1 | |
| AC-19 | VF-BIND-01〜02 | I | 同じ URL・同じ key で media bytes か宛先を変える | fresh approval を求める | sns-relay-verification | G1 | |
| AC-20 | VF-CRASH-01〜02 | F | queue commit 後の未配送・provider 受理後の未記録 | 前者は再配送、後者は unknown・reconciliation、自動再投稿しない | sns-relay-verification | G1 | |
| AC-21 | VF-UNKNOWN-01〜02 | I | unknown の job | 同一 tenant の許された運用者だけが照会・証跡で解決、再送は新しい承認と監査 | sns-relay-verification | G1 | |
| AC-22 | VF-DEFER-01 | D | Phase 0 で No-Go の channel | 該当 consumer の milestone を deferred にし、Go の channel だけで判定 | sns-relay-verification | G0・G2・G3 | |
| AC-23 | VF-FANOUT-01 | D | Go 判定の channel の数 | Go が 2 つそろうまで estate の production fan-out を完了にしない。fake adapter は数えない | sns-relay-verification | G3 | |
| AC-24 | VF-MATRIX-02 | D | この表 | AC-01〜AC-23 が 1 行ずつ対応している | sns-relay-verification | G-pre | |
