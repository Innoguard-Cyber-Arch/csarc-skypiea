# CSARC 操作指南

本指南依這個 repository 的設定產生；設定改變後由 `csarc update` 重新產生，不手動修改。
產品政策、使用者承諾與限制以[所安裝 Release 的技術手冊](https://github.com/Innoguard-Cyber-Arch/csarc-repo-template/blob/ca950759711c62a03e05b9819f4c74b506f7cccb/docs/handbook/handbook.md)為準；手冊標示為規劃中的能力，在對應 stable Release 發布前不代表已提供。

產品用途、安裝與使用方式以專案自己的 `README.md` 為準，深入內容在 `docs/`。

## 本專案設定

| 項目 | 本專案 | 代表什麼 |
| --- | --- | --- |
| 驗證 | `hosted` | required `title`、`verify`、`review` 由 GitHub-hosted runner 在 exact head 執行，作為合併證據 |
| 合併授權 | `copilot_review: allowed` | 合併者的團隊角色決定能不能自己合併；admins 可以用自己對 exact head 的授權合併；Copilot 對 exact head 的乾淨審核也可滿足 review，但不是必要條件 |
| 發版 | `verification-only` | CSARC 只負責驗證，不寫 Release；發版依擁有者記錄的決定 |
| 工作項目自動化 | `issues`、`milestones` | Issue 分類由 workflow 自動維護；Milestone tracker 同步與結案，開工不需要核准（見 [`milestone-description.md`](milestone-description.md)） |
| 排程檢查 | `governance-drift`、`dependency-scan` | 每週比對 repository 設定，管理員欄位要由管理員每週執行 `csarc status` 比對；結果只開立或更新提醒 Issue |

## 工作流程

- 修改前先讀 root `AGENTS.md` 與 [`agent-workflow.md`](agent-workflow.md)。
- 每項可寫入工作先有一張 Issue：單一 Type、負責人、可判定的「完成條件」，以及「補充」中的 `#### 風險與控制` 區塊。以 `.csarc/scripts/gh-issue-develop` 建立 `type/<Issue>-<slug>` 分支，PR 以 `Closes #<Issue>` 連回 Issue。
- 能獨立交付的 Issue 從 `main` 開分支並回到 `main`；需要共同交付時，Milestone 內每張 Issue 以自己的 PR 進入同一條 `dev/m<Milestone>-<slug>`，最後以一張交付 PR 回到 `main`。

## 驗證與合併

實作中只跑變更 owner 的 focused checks。required `verify` 由 trusted base 選出 fast 或 full，在 exact candidate 執行一次；本機不必為了證據重跑。合併只經 `.csarc/scripts/pr_lifecycle.py merge`：它取得 remote lease，重驗 exact-head 授權、required checks、head 包含 base 與驗證過的 tree，再以 squash 合併並寫入 durable summary 與 trailer。

GitHub UI 或 `gh pr merge --admin` 合併會略過 lifecycle，`csarc status` 把它列為 `untraced`。細節見 [`ci-policy.md`](ci-policy.md#審查與合併資格)。
admins 以授權留言合併時，先取得 lifecycle lease，再由執行合併的 admins 成員本人在 PR 貼出下列留言（`pr_lifecycle.py authorization-template` 印出同一段），把 `<PR>`、`<head SHA>` 換成實際值，合併時以 `--authorization-url <留言 URL>` 帶入。留言只對該 head 有效；head 改變或早於目前 lease 時要重貼。

```text
PR lifecycle merge authorization

`{"head_sha":"<head SHA>","pull_request":<PR>,"repository":"Innoguard-Cyber-Arch/csarc-skypiea"}`

I authorize this exact pull request head for one merge attempt.
```

## Requirement evidence

每個 AC 與風險 ID 都有 exact-head 證據，PR 才能離開 Draft；規則見 [`ci-policy.md`](ci-policy.md#requirement-evidence)。

## 公版更新

1. `csarc update --check --json` 驗證 provenance、列出候選 Release 與完整 SHA，並在 repository 外寫出 stage-1 plan（`csarc-update-plan.json`）。
2. 有衝突時逐檔決定：`csarc update --finalize-plan --decision <path>=keep-current|take-new|custom:<file>`；有 Action pin 漂移時先提交產品修正並加上 `--pin-commit <full SHA>`。結果是不可變的 `csarc-update-final-plan.json`。
3. `csarc update --apply-plan <final plan>` 只套用 plan 記錄的內容；repository、權限、工具版本或 target 狀態與 plan 不同時停止，不改任何檔案。

更新後檢查 diff、執行 `./.csarc/scripts/verify-fast`，再以一般分支與 PR 交付；這張 PR 是治理級。base 沒有 `.csarc/scripts/pr_lifecycle.py` 時，PR 不能經 lifecycle 驗證或合併：擁有者審查後在 exact head 跑這個驗證，在 PR 留言記錄 head SHA、結果與授權，再執行 `gh pr merge <N> --squash --match-head-commit <SHA>`；這次合併是 governance baseline。更新不會自行套用 repository settings、push 或合併。不要直接執行 `copier update`。

## 故障與恢復

- 驗證失敗或證據過期：修正後在新的 exact head 重跑，不沿用舊結果。
- `csarc update` 失敗時 target 維持原狀；以同一份 final plan 重跑，已套用的 plan 不會重複修改。
- `.csarc/provenance.json` 被手改時，`csarc status` 與 `csarc update` 在寫入前停止。
