# Delivery Milestone description

Milestone 只代表有真實 due date 的 delivery／release，不要把它當 label。下列內文以繁體中文示範，實際 description 使用團隊慣用語言，但保留英文 H2 標題供自動化辨識。

## 建立與預檢

同一批交付的工作還沒有 due date 時，先以選擇題請擁有者決定，再建立 Milestone 與 Issue，不得改開 standalone Issue 迴避。standalone 只用於 `agent-workflow.md` 步驟 4 列出的獨立工作，缺 due date 不是理由。

建立 GitHub Milestone 時填入真實 due date，再以 `.github/ISSUE_TEMPLATE/milestone-tracker.yml` 建立一張生命週期 tracker Issue，標題固定為 `Milestone <編號>: <里程碑名稱>`，冒號後的文字與 Milestone 名稱完全相同。指派工作前先執行：

```bash
python3 .csarc/scripts/sync_milestone_state.py preflight --repo <owner/repo> --milestone <N>
```

它確認 due date、tracker 標題與 `Lifecycle Issue: #N` 連結一致，並確認 Milestone 內的 sub-issue 都有同一 Milestone 的 parent Issue。

## Tracker

tracker 本文依序有 `Proposal`、`Completion evidence`、`Early termination`、`Promotion` 四段，H2（`##`）或表單產生的 H3（`###`）都接受，同名時以 H2 為準，段落到下一個同級或更高標題為止；Release level 固定是 `stable`。只有 repository collaborator 建立的 tracker 會被信任。

開工不需要核准。work Issue body 可加逐字獨立一行的 `Tracker scope: expanded` 標示超出 tracker 的範圍，不需核准，於 promotion 與 closure reconciliation 檢視。

## Description 格式

GitHub Milestone 物件的 `description` 使用下列七段，不與 tracker 表單共用骨架：

```markdown
## Problem

用一小段話交代這次 delivery 要收斂的問題；先描述問題，不先指定解法。

## Outcome

完成後可觀察的價值，並連回對應的主 Issue 或 spec。

## Acceptance criteria

- [ ] 2–5 項 story-level、可獨立驗證的結果，不抄寫 implementation tasks。

## Plan

1. #<main-issue> — 第一張可獨立交付的主 Issue 與目的。

## Out of scope

看似相關、但刻意排除的工作。

## Verification

maintainer 如何端到端驗證 outcome。

## References

- #<issue> — 沿用、取代或駁回的既有決策與理由；沒有候選時記錄 bounded search 範圍。
```

結構固定為一張 tracker、多張主 Issue（不設 Feature parent），必要時才在主 Issue 下開 sub-Issue；主 Issue、sub-Issue 與 PR 都掛入 Milestone。

## 收尾

- 關閉最後一張 Issue 前，勾選所有已驗證的 acceptance items；否則 lifecycle 讓未完成的 story 保持開啟。
- promotion 前勾好 description 的 `Acceptance criteria` 與 tracker 的 `Promotion`，PR policy 合併前會列出未勾項目。
- 背景 reconcile 只在 tracker、Milestone 事件與 Issue 改掛 Milestone 時同步狀態；PR 的 `Milestone approval` check 只驗 tracker 格式。
- promotion PR 先依 [CI/CD 規範](ci-policy.md#milestone-promotion-的-adr-與文件對齊) 完成整批 ADR 與文件對齊紀錄，並綁定 exact head。
- `Promotion` 段落只寫合併前可驗證的條件。tracker 與 Milestone 依下表關閉，檢查沒通過就不關閉：

  | `release_ownership` | PR 寫法 | 收尾 |
  | --- | --- | --- |
  | `csarc-owned` | `Refs #<tracker>` | 發版後由 `complete-release` 回填 `Completion evidence` 並關閉 |
  | `verification-only`、`product-owned` | `Closes #<tracker>`；可另寫 `Refs #<tracker>` | 合併前填好 `Completion evidence`；hosted 由 reconcile、其他模式由 `pr_lifecycle.py merge` 關閉，用其他方式合併時，手動執行 `sync_milestone_state.py close-milestone` |

- Promotion 的 sync 與 bridge：`main..head` 之間只有 PR head 可以不屬於已合併 PR；它是 bridge，以交付分支 tip 與 current `main` 為 parent 的 merge commit。合併前 `main` 每前進一次就重建：
  1. 交付分支不含 current `main` 時，以 `csarc sync request --reason promotion` 請求並合併 `sync/main-to-<交付分支去掉 dev/>-<main 前 12 碼 SHA>` PR（見 [CI/CD 規範](ci-policy.md#交付分支同步)）。
  2. 重建 bridge，訊息用 `feat: promote Milestone <編號> delivery`：stable 從可達的最新 tag 依其後最高的 commit 類型再升一級（只有 `chore:` 這類就不發版）；這個 `feat:` 讓它升 minor（`!` 只在 formal 專案升 major）。需要版本時重跑 `prepare-candidate` 並 amend 進 bridge，再以 `verify-promotion-version --source-sha <bridge^1> --head-sha <bridge> --phase stable` 確認。
  3. 以 `git push --force-with-lease` 更新 `promote/m<編號>-<簡稱>`。

  bridge 上不另疊 commit（版本或新的併 `main`），否則會被擋下。重建換掉 head，舊 head 的核准與驗證都要重做。
- 交付分支從 `main` 切出；從未 promote 的交付分支切出時，先 promote 它。早於 Milestone 或 self-hosted 設定的分支，依 `csarc update` 提示重切。
- 以 `completed` 收尾前執行 `python3 .csarc/scripts/sync_milestone_state.py regenerate-reconciliation --repo <owner/repo> --milestone <N>`。它在 tracker 產生 `Reconciliation` 段落，逐列標示每張 Issue 的交付狀態。tracker 其他段落之後被編輯會讓段落過期；任一列不是已交付或不在計畫內時，拒絕以 `completed` 收尾。以 `not_planned` 提前終止不受這項檢查限制。
