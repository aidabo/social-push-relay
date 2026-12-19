# channel の Go/No-Go と consumer の配信経路

- status: Phase 0 proposed decision（2026-12-19）
- 対象 plan: `plan-interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608`
- 関連: [architecture.md](architecture.md)・[verification-matrix.md](verification-matrix.md)
- 参照資料: [references.md](references.md)

この文書は「Go ならこう動く／No-Go ならこう扱う」を定め、Phase 0の提案判定を反映する。
判定根拠と残る実環境チェックは [`provider-feasibility.md`](provider-feasibility.md) に記録する。
documentation researchだけでproduction Goとはせず、必要な権限とsandbox publishの確認を別途要求する。

## 1. channel の判定表

| channel | consumer | 経路 | Phase 0 判定（現在） | 初期 release の扱い | No-Go のとき | gate |
|---|---|---|---|---|---|---|
| **Instagram** | jichitai（単独配信） | 公式 Instagram Graph API adapter | **条件付き Go**（専用 professional account、必要権限/app review、sandbox publish smoke test 完了が条件） | 条件を満たす場合だけ jichitai の受入（AC-13）へ進む | 条件未達なら jichitai consumer milestone を **deferred** にし、既存の直接投稿経路を残す | G0 → G2 |
| **Facebook Page** | estate（複数 SNS fan-out） | 公式 Facebook Page API adapter | **条件付き Go**（`CREATE_CONTENT` 権限の Page、必要 permission/access level、sandbox publish smoke test 完了が条件） | 条件を満たす場合だけ estate fan-out の 1 channel にする | 条件未達なら deferred。Go 済み channel だけで判定（AC-22） | G0 → G3 |
| **RED（小紅書）** | estate（複数 SNS fan-out） | 公式／正式連携の可否を Phase 0 で確認。Go なら公式 adapter | **No-Go（初期 release）**。公開情報では接入停止、`write_notes` は内測中・特定承認のみ | **初期 release の必須 AC にしない**。公開APIの一般利用可能性と正式な承認が確認できるまで adapter を有効化しない | deferred。必要なら **OpenClaw 人間承認 adapter** か手動経路を**別 gate** として扱う。RED を理由に estate の他の channel を止めない（AC-14） | G0 → G3 |
| **OpenClaw 経由の channel** | 公式 API が無い／人間承認付きブラウザ操作が要る channel | OpenClaw optional adapter（隔離・既定 disabled） | 対象 channel ごとに Phase 0 で確認 | 下の条件を満たすまで disabled | adapter を有効化しない。OpenClaw が停止しても公式 adapter は継続（AC-15） | 別 gate |

共通の注意:

- **fake adapter は試験専用**で、production の Go channel と数えない。estate の production
  fan-out は Go 判定済み channel が **2 つそろうまで完了扱いにしない**（AC-23）。
- No-Go の channel は、phase0 の判定記録に理由と token lifecycle / rate limit / 審査の状態を残す。
- Phase 0 の提案判定と根拠は [`provider-feasibility.md`](provider-feasibility.md) に記録する。これは documentation research による提案であり、アカウント権限・sandbox publish・運用者承認が完了した production Go を意味しない。

## 2. OpenClaw optional adapter を有効にする条件

OpenClaw adapter は次のすべてを満たすまで有効化しない（`sns-relay-adapters`・AC-15）。

- 公式 API が無い、または人間承認付きのブラウザ操作が必要だと Phase 0 で記録されている
- sandbox または検証用 account で操作が確認できる
- credential custody（秘密値の受け渡し・保存・ログ非露出）が確認できる
- 投稿ごとに人間の承認があり、誰が承認したかを audit に記録できる
- 開始・停止・再開の手順と証跡がある
- OpenClaw が停止しても、公式 API adapter の投稿が継続することを試験で確認している

## 3. jichitai — Instagram 単独配信

```mermaid
sequenceDiagram
  participant Staff as jichitai staff
  participant Approver as Owner/Admin/Super Editor
  participant Relay as Push API / Control Plane
  participant Run as Runner
  participant IG as Instagram Graph adapter
  Staff->>Relay: Instagram 向け ContentBundle を承認待ちで登録
  Approver->>Relay: 最終承認（自己承認は不可。snapshot・media・宛先 account を束縛）
  Relay->>Run: parent job + Instagram child job
  Run->>IG: 投稿（tenant の credential 参照・宛先 account）
  IG-->>Run: 外部 ID / URL または error / unknown
  Run->>Relay: 結果を記録・表示
```

- jichitai は **Relay 経由の Instagram 公式 adapter** で sandbox または検証用 account に
  投稿できる（AC-13、G2）。
- Instagram が No-Go なら jichitai のこの milestone は deferred。Relay core は他 tenant の
  Go channel で判定する。
- consumer 側の変更で問題があれば、既存の Instagram 直接投稿の経路へ戻せるようにする
  （rollback 手順は `sns-relay-consumer`）。Relay が停止しても既存の直接経路は壊さない。

## 4. estate — Go 判定済み channel への fan-out

```mermaid
flowchart LR
  A["1 回の承認<br/>（snapshot・media・宛先 account を束縛）"] --> P["parent job 1 件"]
  P --> C1["child: Facebook Page"]
  P -.-> C2["child: RED（Go 判定時のみ）"]
  P --> CN["child: 他の Go channel"]
  C1 --> R1["成功 / 失敗 / unknown を channel 別に表示"]
  C2 -.-> R2["成功 / 失敗 / unknown を channel 別に表示"]
  CN --> RN["成功 / 失敗 / unknown を channel 別に表示"]
```

- estate は parent job 1 件から、Phase 0 で **Go 判定された channel** へ一操作で fan-out する
  （AC-14、G3）。
- channel ごとに独立した child job と状態を持ち、1 つの channel の失敗・unknown が他の
  channel の成功を取り消さない（部分成功）。
- **RED が未判定または No-Go のとき**:
  - RED の child job を作らない（deferred）。Facebook Page など Go 済み channel だけで配信する。
  - RED をどうしても使いたい場合は、公式 adapter ではなく **OpenClaw 人間承認 adapter** か
    手動経路を別 gate として扱う。このときも estate の production fan-out 完了条件は
    「Go 判定済み channel が 2 つ」であり、OpenClaw 経由や fake adapter は数えない。
- estate の production fan-out は、Phase 0 で Go 判定された 2 channel が揃うまで完了扱いに
  しない（AC-23）。1 channel だけなら Relay core のみをリリースする。

## 4.1 利用者が使える条件と画面の状態（consumer 向け）

| 状態 | いつ | 画面・API に見せるもの |
|---|---|---|
| 利用不可（未判定・No-Go） | Phase 0 が Go を出していない、または No-Go | その channel を選択肢に出さない／「準備中（提供前）」と表示。deferred は理由コードを返す |
| アカウント未設定 | channel は Go だが、tenant に有効な account・secret 参照がない | 「アカウント未設定」と表示し、Owner / Administrator / Super Editor の設定へ案内。投稿は 422 |
| 承認待ち | Go・account あり・未承認 | 承認者（同一 tenant の Owner / Administrator / Super Editor。作成者本人は不可）にだけ承認操作を出す |
| 実行中・成功・失敗 | 承認後 | channel ごとの状態、外部 ID・URL・error・retry 回数を表示。他 channel の結果と混ぜない |
| unknown（確認待ち） | provider の timeout・応答不明 | 自動再投稿せず「確認待ち」と表示。許可された運用者の照会・手動解決だけを出す |
| RED の代替経路 | RED が未判定・No-Go で OpenClaw か手動を使う場合 | 公式 channel と混ぜず、別 gate／別の操作として表示し、Relay の自動投稿として数えない |

## 5. 他のシステム

- versioned Push API を使い、tenant-scoped client credential で自分の tenant の
  ContentBundle・job・結果だけを扱う（AC-16）。
- channel の利用可否は、その tenant に紐づく account と Phase 0 の Go 判定に従う。
  認証なし・tenant 越境・未承認・秘密取得は失敗する。
