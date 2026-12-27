# CI/CD 設定與交付邊界

本文件依本 repository 的設定產生（`verification_mode_public: hosted`、`release_ownership: verification-only`、`lifecycle: issues, milestones`），只描述目前啟用的檢查、合併與發版規則。操作總覽見 [`csarc.md`](csarc.md)。

## 審查與合併資格

本文件是審查、required checks、合併資格與故障路線的唯一規範來源，其他文件只連到這裡。一張 PR 只有同時符合下列條件才可合併：

- 不是 Draft，並走下方「現行交付路徑」的一條。
- 目前 head 有有效授權：符合下方「合併規則」。新 push 讓舊授權失效。
- required `title`、`verify`、`review` 在 exact head 成功，且 `## Requirement evidence` 完整。

開工不需要核准，Issue 與 tracker 上的核准留言不影響合併。runner、方案或權限限制都不是略過檢查的理由。
### 合併規則

角色見 [`docs/repository-roles.md`](../../docs/repository-roles.md)；base 是 `dev/m<N>-<slug>` 時用第一列，其他 base 用 `main` 的列。

| 合併 | developers | testers | admins |
| --- | --- | --- | --- |
| Milestone work PR 進 `dev/m*`（任何變更級別、任何 release intent） | 自己合併 | 自己合併 | 自己合併 |
| standalone 文件級或只改測試的變更進 `main`（低風險路徑） | 自己合併 | 第二人 | 自己合併 |
| standalone 一般級變更進 `main`，只發 patch 或不發版（低風險路徑） | 自己合併 | 第二人 | 自己合併 |
| Dependabot 依賴 minor、patch 進 `main`（沒有 Issue，不分變更級別） | 自己合併 | 第二人 | 自己合併 |
| standalone minor 發版進 `main`（低風險路徑） | 自己合併 | 第二人 | 自己合併 |
| 高風險或未知路徑進 `main`（workflow、runner、release、安全檔、合併規則本身，以及其他任何路徑） | admins 第二人 | admins 第二人 | 自己授權 |
| standalone major 發版進 `main` | 第二人 | 第二人 | 自己授權 |
| Milestone promotion（`dev/m*` 進 `main`） | 第二人；含治理級內容時是 admins | 第二人；含治理級內容時是 admins | 自己授權 |
| 治理級變更進 `main` | admins 第二人 | admins 第二人 | 自己授權 |
| Dependabot 依賴 major 進 `main` | 第二人 | 第二人 | 自己授權 |

進 `main` 的「自己合併」只給低風險變更：文件級、只改測試、patch 與 minor，以及人開的 Dependabot minor、patch 更新，而且每個改動路徑都要已知且低風險（文件、測試、`src/`、`site/`；Dependabot 另含相依檔）。major、promotion、release head、治理級、workflow、runner、release 檔、安全檔、合併規則本身與任何未知路徑都走「高風險或未知路徑」那一列；判斷不確定時一律當成高風險。

自己合併不需要核准；第二人是作者與最後 push 者以外的 admins、developers 或 testers，對 exact head 的 `APPROVED`；自己授權限作者與合併者都是 admins，用合併者本人在 lease 內的 exact-head 授權留言。release intent 取標題與每個 commit 中最高者；Dependabot 的 `update-type` 讀不到時當成 major。users 與讀不到角色的帳號不能合併。`review` check 只檢查結構，只供參考；Dependabot 自動合併 workflow 讀不到團隊，會停在 lifecycle 檢查，改由 admins 或 developers 自己合併。

### Work item 規則

- 合併時強制（`title`）：PR 的 label 對應 linked Issue 的原生 Type 或 label、assignee 含作者、Milestone 與 Issue 相同；`pr-policy-writes.yml` 自動補上這三項，無法判定時留言。
- 自動、合併時不檢查：`work-item-lifecycle.yml` 依 Issue form 設定 Issue 的原生 Type 並指派作者。
- 只警告：PR 與 Issue 都沒有 Milestone，而 repository 恰有一個 open Milestone 時，PR 會收到提醒留言。

## 現行交付路徑

`main` 是唯一永久整合 branch。Issue 以 `.csarc/scripts/gh-issue-develop <Issue> --base <base> --name type/<Issue>-<slug>` 建立分支；名稱與 Issue 編號不符時工具拒絕。PR 開啟後不要改名或刪除 head branch，GitHub 會關閉 PR。

```text
獨立 Issue ───────────── topic PR ─────────→ main
Milestone Issue ─ topic PR → dev/m* ─ 交付 PR ─→ main
緊急修正 ───────────── hotfix PR ──────────→ main
```

- **獨立工作**：從最新 `main` 開分支，PR 直接回 `main`，channel 為 `stable`、驗證下限為 full；self-hosted 下文件級為 fast。
- **Milestone 工作**：有共同期限、相依或整批驗收時使用 `dev/m<編號>-<簡稱>`；每張 Issue 的 PR 進入該 branch（下限 fast），最後一張交付 PR 回 `main`（`stable`、full）。工作中發現的新問題預設留在同一個 Milestone。
- **Hotfix**：只用於須立即修正 `main` 的缺陷。沒有 Milestone 的 Bug Issue 標 `hotfix`，分支 `fix/<Issue>-<slug>`，PR 標題 `fix(scope): summary`，一律 full 驗證，合併方式依「合併規則」。
- **Release recovery**：`main` 缺少應有的發版時，以 `fix/<Issue>-<slug>`、`release-recovery` label 直接對 `main` 提出修正，比照 hotfix 一律 full。
- **Dependabot**：沒有自動合併，成員經 lifecycle 合併，見「合併規則」。
- **新增依賴**：標準函式庫或既有依賴做得到就不新增；新增時選維護中、授權相容、使用者多、沒有已知漏洞的套件。理由寫在 PR 說明，由審查者決定。根目錄 `pyproject.toml`、`package.json`、`go.mod`、`Cargo.toml` 新增的套件，`verify` 逐一查 PyPI、npm、Go module proxy 或 crates.io；不存在或 registry 無法連線都會失敗，git、path 與私有 registry 來源列出後略過。OSV 掃描另外檢查已知漏洞。
- **變更級別**：`csarc update`、改 `.csarc/` 或放寬治理設定（例如關閉 CodeQL、降低 coverage 門檻）的 PR 是治理級，規則見 `.csarc/policies/change-levels.json`。稽核報告 `merge_trace.py report` 只讀，例外規則在其 `audit_exceptions`。

## Milestone 掛勾與持續同步

PR 從唯一的 linked Issue 繼承 Milestone；Issue 改掛 Milestone 時 `work-item-lifecycle.yml` 同步所有 linked open PR。PR 指向多張 Issue、或 Issue 與 PR 的 Milestone 不一致時 fail closed。`promote/m<N>-*` PR 用 `Closes #<tracker>`，由 `pr_lifecycle.py create` 掛 Milestone，tracker 標題或 Milestone 不符 `<N>` 時不建立 PR。

Milestone 關閉後補掛不能用 `gh issue edit --milestone <名稱>`，改以 number 指定：

```bash
gh api repos/{owner}/{repo}/issues/{n} --method PATCH -f milestone=<number>
```

## Milestone promotion 的 ADR 與文件對齊

Milestone promotion PR 的 body 必須有獨立的 `## ADR 與文件對齊` 段落，以 `Status`、`Reviewed head`、`Reason` 記錄 tracker 決定、擁有者決定、新增或修改的 ADR，以及刻意不寫成 ADR 的決定與理由。內容正確性由 agent 比對；gate 只接受 exact-head 的 `aligned` 或有具體理由的 `not-applicable`，並阻擋 `drift`、`inconclusive`、缺段落與 head 不符。這項規則只套用 Milestone promotion route，`check-route` 與正式 preflight 共用同一驗證器。

## 交付分支同步

`main` 只經 sync PR 併入 `dev/m*`，並需要一張執行者本人開立、仍 open 的同 repo 請求 PR：`promotion` 是帶 `promotion` label、從 `dev/m*` 或 `promote/m*` 回 `main` 的 PR；`explicit-dependency` 是以該 `dev/m*` 為 base、body 的 `- Dependencies / non-parallel work:` 不是 `None` 的 PR。請求 PR 的作者在本 repo clone 內執行（先列計畫，`--apply` 才建立）：

```bash
csarc sync request --base <dev/m*> --reason <promotion|explicit-dependency> --request-pr <PR> --apply
```

交付分支的讀取程式讀不懂 `main` 的設定時，指令會停下並列出做法，含 `--main-ref <main 祖先 SHA>`。
## PR lifecycle single-writer

Agent 以 `.csarc/scripts/pr_lifecycle.py create` 從已 push、乾淨的 exact head 直接建立 Draft PR，並指派 linked Issue 的 assignee。之後的 Ready／Draft、授權、metadata 與合併寫入，都先取得 remote lease，再經 `.csarc/scripts/pr_lifecycle.py`；`.csarc/scripts/verify` 會拒絕另一套寫入者。開工不需要核准，Issue body 可以直接編輯；`.csarc/scripts/gh-issue-edit` 只把參數轉給 `gh issue edit`。

- **第二人的核准**：review 的 `commit_id` 須是目前 head，且晚於 head 的伺服器 push 時間；讀不到 push 時間或最後 push 者時要重新核准。
- **Lease 續租**：lease 預設也最多兩小時，取得、續租與釋放都不發公開留言；工具以 GitHub 記錄的 push 帳號確認 lease 屬於 actor。要保住既有授權時以 `acquire --renew <舊 lease.json>` 延續同一條 lease 鏈，舊 lease 已過期或釋放也可以，但 head、owner、actor 與 base 必須相同；不帶 `--renew` 的 acquire 會讓舊授權失效。遺失證據檔時，同一個 owner 以 `recover` 先盤點，再加 `--apply` 刪除自己的 lease ref；owner、actor、PR 或 head 不符時拒絕。
- **Copilot 審核**：依 `review_gate.py status` 列出的意見修正、push、resolve，直到狀態為 `clean`。Copilot 的審查不能當第二人，但留下未解決的意見時不能合併；沒有授權或額度時 Copilot 不會審核。Copilot 沒有意見不代表沒有缺陷。

- **合併 blocker**：文字標記（含 `COMMENTED`、`APPROVED` review 內文）與 `CHANGES_REQUESTED` 狀態都會擋合併；`DISMISSED` 不算。

合併時 lifecycle 依序：確認 lease 的 base 是 head 的祖先（head 落後時先合併最新 base 並重新取得證據）、確認 head tree 等於證據綁定的 tree、把 canonical 證據與交付紀錄（`delivery_record`：head、tree、base、驗證 run、tier、scopes、路線、變更級別、授權、審查者、lease 鏈與需求追溯）寫進 PR 唯一的 summary 留言（`csarc-merge-evidence: v2`；`merge_trace.py` 也讀舊的 v1）、squash 合併並保留完整 `BREAKING CHANGE:` footer，加上 `CSARC-Evidence`、`CSARC-Evidence-SHA256`、`CSARC-Trust` 等 trailer。tree 或 trailer 不符時 summary 標成 mismatch 並以非 0 結束。

依 base branch 的 effective rules，lifecycle 只選一條 route：

| 狀態 | route | 說明 |
| --- | --- | --- |
| Ruleset 完整讀回且形狀相符 | allowed | `server_enforcement=ruleset` |
| 沒有 Ruleset（含 Free private 的「方案不支援」403），合併方式符合「合併規則」 | allowed | `server_enforcement=none`；protection 是 `lifecycle` |
| 沒有 Ruleset，同 repo 的 `docs-sync/<folder>/<tag>` 進預設 branch，base 有登記檔且同步檢查全過，執行者至少 `write` | allowed | 不需核准，留 trace |
| 不符合「合併規則」（缺第二人、授權或角色） | blocked | 補上第二人或 admins 自己授權；改在網頁合併會記為 `untraced` |
| 讀取失敗（「方案不支援」以外的 403、404、5xx）、分頁不完整或角色不明 | manual-only | 判為 `inconclusive`／`unknown` |
| Ruleset 不符或 `mergeable_state` 不是 `clean`（`unstable` 只驗 required checks，其他失敗警告並記錄） | blocked | 先修正條件 |

GitHub UI 合併與 `gh pr merge --admin` 不是合法 route，沒有 trailer。

## 本機與 hosted 驗證模式

模式依可見性分兩個設定：private 用 `verification_mode_private`（`self-hosted`、`local`、`hosted`），public 用 `verification_mode_public`（`hosted`、`local`）。`self-hosted` 在 csarc-devops 登記的 VM 上驗證，只限 private；`local` 在操作者電腦自我證明；`hosted` 由 GitHub-hosted runner 驗證。GitHub Free 的 private repository 沒有 Ruleset，`local` 與 `self-hosted` 的合併規則只由 lifecycle 執行。改模式以 `csarc update --data` 走 governance-switch PR。

本專案使用 `hosted`。required `verify` 由 `ci.yml` 以 `pull_request_target` 從 trusted base 準備 router 與 verifier，對 exact candidate 執行一次 fast 或 full；證據綁定 repository、head／tree、base、tier、scopes、command、toolchain、runner 與結果，24 小時內有效。Draft 略過，`ready_for_review` 與新 head 重新判斷。`title` 由 `pr-policy.yml` 驗證 Issue、route、label、Milestone 與 checklist，`review` 由 `pr-review.yml` 發布，`governance-comment.yml` 指派 reviewer 並說明核准。

`./.csarc/scripts/verify-fast` 只是可選診斷。`./.csarc/scripts/check-trusted-verification <head-sha> --github-repo <owner/repo>` 讀回 hosted 證據。Workflow YAML 只管事件、權限與呼叫；第三方 Actions 固定在完整 commit SHA。

**WARNING：`pull_request_target` 要放行。**GitHub 從 2026-12-02 起，在 public repository 預設封鎖 `pull_request_target`。本專案的 `ci.yml`、`pr-policy.yml`、`pr-review.yml`、`governance-comment.yml` 與 `dependabot-auto-merge.yml` 都用這個事件，被封鎖時 workflow 啟動失敗，`verify`、`title`、`review` 一直沒有結果，PR 無法合併。過渡期由 repository 管理員在 Settings > Actions > Policies 新增一條「Restrict events」policy，只對這 5 個檔放行 `pull_request_target`；不要放行整個 repository，也不要放行其他事件。這條 policy 只是過渡：模板改用 `pull_request` 的遷移版本發布、`csarc update` 合併之後，拿掉它。private repository 與 `self-hosted`、`local` 模式不受影響。`csarc init`、`csarc adopt` 與 `csarc update` 在 public 的 `hosted` 專案都印出同一則 `WARNING:`；它不讀 policy，所以已經放行時也會印。

合併與驗證在每種模式都只依 trusted base 的政策決定：gate、router、設定 reader 與 PR policy 都取自 base。hosted CI 先從 trusted base 複製 `.csarc/scripts/` 與 `.csarc/config.yml`；candidate 的測試、lint 設定、相依與 project verification hook 仍會執行，放寬它們要靠審查發現。ShellCheck、actionlint、zizmor 與 OSV-Scanner 只用 base 的 `.shellcheckrc`、`.github/actionlint.yaml`、`zizmor.yml` 與 `osv-scanner.toml`，candidate 新增的 `shellcheck disable` 與 `zizmor: ignore` 列成 warning；改變 `release_ownership` 走 governance-switch route。每一步執行前重新比對可信檔案的 digest，被改寫就失敗；打包 step 改比對 step output 裡的 digest；runner 使用者有 sudo 或寫入 `$GITHUB_ENV` 時這不是 sandbox。本機 `./.csarc/scripts/verify-fast` 由 candidate 檢查自己。

## 驗證分級

正式組合只有 `fast` 與 `full`。最後要求取發布通道下限與 `.csarc/scripts/ci_tier.py` 路徑分類中較強者：`dev/m*` 的工作 PR 下限為 fast，指向 `main` 的 standalone、hotfix 與 release recovery 下限為 full。

- **fast**：`./.csarc/scripts/verify-fast` 從 `branch.<name>.gh-merge-base`（或 `CSARC_CI_BASE`）找出 base，對變更路徑跑 diff hygiene、衝突標記、secret 掃描、新增或修改訊息的句型與受影響的 owner；base 無法判定時 fail closed。`product` scope（`.csarc/` 與 dot 路徑以外）跑產品 hook，沒有 hook 時印 `NOTICE:`；`release` scope 跑 `verify release`，`workflow`、`shell`、`template` scope 跑 zizmor。`pyproject.toml`、`uv.lock` 與 `lower_bound_paths` 樣式的變更另跑相依下限測試，模型與資料檔要列入。
- **一律 full**：`FULL_PATHS`（發版設定、provenance、`.csarc/.ignore`、`.gitattributes`、`LICENSE`）與未分類的 `unknown` 路徑，原因寫在輸出。
- **full**：`./.csarc/scripts/verify` 執行共同基線、已選語言的完整品質與原生建置、SAST（`verify sast`，`ERROR` 擋下，例外寫在 `.csarc/sast-exceptions.json`），以及已啟用的容器與產品 hook（`project_verification_hook` 或 `scripts/verify-product`）。

`CSARC_CI_TIER`、`CSARC_CI_SCOPES` 只能增加 suite 或 scope，不能移除自動算出的要求。產品 test discovery 與 coverage 不收集 `.csarc/`，generated verify 不執行模板自測。

### Requirement evidence

每張 work Issue 的「補充」帶 `#### 風險與控制` 區塊（`| ID | 類別 | 等級 | 風險 | 控制 | 預計證據 | Owner |`），「完成條件」的頂層 checkbox 依序是 AC1…ACn。PR body 只有一節 `## Requirement evidence`：`Issue: #N`、`Coverage: sha256:…` 與 `| ID | 證據 |` 表。證據只接受 exact head 上的 `path` 或 `path::name`、`check:<name>`、`manual: <https URL> <理由>`、只限風險的 `accepted: <理由>`，以及只限 `R0` 的 `scope:docs`。

- 不完整時 PR 不能離開 Draft：Ready 預檢、base 的 PR policy 與合併 snapshot 共用 `.csarc/scripts/risk_controls.py`，沒有寬限期。
- `R0` 只在全部變更都是文件，且沒有改到 `AGENTS.md`、`SECURITY.md`、`.github/SECURITY.md` 或本文件時有效。`R0` 與 `accepted:` 在 Ready 與合併輸出各列一行；單人維護者可以自行接受 `high`，但永遠可見。
- `pr_lifecycle.py create` 與 Ready 會寫入 `Coverage:`；Issue 的 AC 或風險改變時合併會被擋下，依錯誤訊息的新 digest 重新對應。
- release、sync、Dependabot 與 promotion PR 不檢查本節。

### Acceptance-checklist 驗證時機

只檢查 Issue 的 checklist；Draft PR 不檢查是否全勾，轉為 Ready 時對當下 head 完整檢查，之後每次 push 或 edit 重新檢查。

## 版本、發版、交付與部署矩陣

本專案是 `verification-only`：CSARC 只提供驗證與交付治理，不寫 tag 或 Release；發版依擁有者記錄的決定，見 [`agent-workflow.md`](agent-workflow.md) 第 11 步。

合併到 `main` 是 repository delivery，不等於 Release；deployment 由有真實 runtime target 的產品流程定義。

## Failure 與 fallback

- skipped 或 zero-step 不算成功證據。
- Hosted Actions 中斷時改走 governance-switch 路線，「審查與合併資格」的限制照常適用。
- 清理是預設：合併時刪來源 branch 與 `promote/m*`（`delete_branch_on_merge`）；本機 worktree 依 [`agent-workflow.md`](agent-workflow.md) 第 13 步清理。
- `stale_branch_detection.py` 在 Milestone 與 release preflight 列出 30 天以上沒有 open PR 的 branch，只提示、不刪除。
- `scheduled_checks` 的 `template-update` 未啟用；以 `csarc update --check --json` 查看新 Release。`governance-drift` 已啟用：每週比對 repository 設定，drift 只開立或更新提醒 Issue。
- 沒有真實成品、owner、權限或 live run 時，狀態保持 manual、blocked 或 not applicable，不以歷史成功補足。
